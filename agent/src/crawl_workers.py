"""Parallel workers and the page pool that hands pages to them."""

import copy
import shutil
import sys
import time
from pathlib import Path
from crawl_store import PageFiles, scan_name
from crawl_common import _progress, log, RUN, SLOW_STEP_S
from crawl_resources import AUTO_CHECK_S, CpuLoad, free_memory_mb, parse_workers, room_for
from crawl_signatures import form_of, known_fingerprint, page_fingerprint, signature_of
from crawl_words import call_words
from crawl_candidates import learned_anchors
from crawl_pacing import Pacer
from crawl_routes import hash_routes
from crawl_history import archive_page, recrawl_failed, restore_archived
from crawl_page import PageCrawl
from crawl_report import scan_links


# ------------------------------------------------------------
# Parallel pages: worker processes, each with its own browser
# ------------------------------------------------------------

_WORKER = {}   # in a worker process: its playwright, browser, prefix


def _worker_start(headed, verbose, log_file=None, pacer=None):
    from playwright.sync_api import sync_playwright

    RUN.verbose, RUN.log_file = verbose, log_file
    if pacer is not None:
        values, lock, settings = pacer
        RUN.pacer = Pacer(values, lock, **settings)
    _WORKER["playwright"] = sync_playwright().start()
    _WORKER["headed"] = headed
    _WORKER["browser"] = _WORKER["playwright"].chromium.launch(headless=not headed)
    _WORKER["prefixed"] = True


def _worker_relaunch():
    try:
        _WORKER["browser"].close()
    except Exception:
        pass
    _WORKER["browser"] = _WORKER["playwright"].chromium.launch(headless=not _WORKER["headed"])
    return _WORKER["browser"]


def _alive(browser):
    try:
        return browser.is_connected()
    except Exception:
        return False


def _crawl_page_job(config, page_config, folder, run_state, browser=None, relaunch=None, page_type=None,
                    recheck=None):
    """
    One page in this process (browser given) or a worker. When the browser
    died during the page (a crash, out of memory), it is started again and
    the page crawled once more. Returns {"report", "run_state"}.

    recheck (the page's earlier report): the page is first opened and
    scanned only; when its fingerprint is the earlier one, the earlier
    results are kept ("recheck": "unchanged"); when it changed, they move
    to the page's history and the page is crawled again ("changed"); when
    it no longer opens (an HTTP error) they are kept ("gone": the error).
    """

    name = page_config.get("name")
    RUN.prefix = f"[{name}] " if _WORKER.get("prefixed") else ""
    if browser is None:
        browser, relaunch = _WORKER["browser"], _worker_relaunch
    if not _alive(browser) and relaunch:
        log("the browser is gone: starting a new one")
        browser = relaunch()
    checked = None
    if recheck is not None:
        checked = recheck_page(browser, config, page_config, folder, run_state, recheck)
        if checked["recheck"] != "changed":
            if page_type is not None:      # later pages need its type: the earlier one
                page_type.registry[page_type.order] = page_type.record(
                    signature_of(folder, recheck, page_type.rules.parts, words=call_words(config)),
                    recheck.get("label"), recheck.get("page_structure"),
                    form_of(folder, recheck, words=call_words(config)))
            report = recheck
            if checked.get("links"):
                # The earlier results are kept; the links it shows now are followed (new pages are found).
                report = {**recheck, "links": list(dict.fromkeys(list(recheck.get("links") or []) + checked["links"]))}
            return {"report": report, "run_state": None, "recheck": checked["recheck"],
                    "recheck_reason": checked.get("reason")}
    original = copy.deepcopy(run_state)
    for attempt in (1, 2):
        log(f"crawl page {name} ..." + (" (again, in a new browser)" if attempt == 2 else ""))
        state = copy.deepcopy(original)
        report = PageCrawl(browser, config, page_config, folder, run_state=state, page_type=page_type).run()
        log(f"  {report['states']} states, {report['transitions']} transitions, {report['duration_s']} s"
            # writing its results after that (NEW-98): named when slow
            f"{', then ' + str(report['finish_s']) + ' s writing the results' if slow_finish(report) else ''}"
            f"{'' if report['finished'] or report.get('download') else ' - ERROR ' + str(report['error'])}")
        if _alive(browser) or relaunch is None or attempt == 2:
            break
        log("the browser closed during the page (crash / out of memory): starting a new one")
        browser = relaunch()
    report["browser_restarted"] = attempt == 2
    if checked is not None and recrawl_failed(report):
        # Changed, but its crawl again did not finish: the earlier results come back from its history (BUG-95).
        restored = restore_archived(folder, checked.get("version"))
        if restored is not None:
            log(f"  the crawl again did not finish ({report.get('error')}): earlier results kept")
            if page_type is not None:
                page_type.registry[page_type.order] = page_type.record(
                    signature_of(folder, recheck, page_type.rules.parts, words=call_words(config)),
                    recheck.get("label"), recheck.get("page_structure"),
                    form_of(folder, recheck, words=call_words(config)))
            return {"report": restored, "run_state": state, "recheck": "gone",
                    "recheck_reason": f"changed ({checked.get('reason')}), but the crawl again did not finish "
                                      f"({report.get('error')}): earlier results kept"}
    result = {"report": report, "run_state": state}
    if checked is not None:
        result.update(recheck="changed", recheck_reason=checked.get("reason"))
    return result


def slow_finish(report):
    """Whether writing a page's results took SLOW_STEP_S or more (its summary line says how long, NEW-98)."""

    return (report.get("finish_s") or 0) >= SLOW_STEP_S


def recheck_folder(folder):
    """Where a page's re-check scan is taken: <out>.recheck/<page> next to the crawl output (not a page of it)."""

    folder = Path(folder)
    return folder.parent.parent / f"{folder.parent.name}.recheck" / folder.name


def recheck_page(browser, config, page_config, folder, run_state, previous):
    """
    A known page opened and scanned only, its fingerprint compared with its
    earlier one (page_fingerprint): {"recheck": "unchanged" | "changed" |
    "gone", "reason"}. Changed: its earlier results move to its history.
    """

    staging = recheck_folder(folder)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        # Popups are not captured here: the re-check's folder is not the crawl output (a changed page's crawl
        # captures them).
        crawl = PageCrawl(browser, {**config, "capture_popups": False}, {**page_config, "scan_only": True}, staging,
                          run_state=copy.deepcopy(run_state))
        crawl.runs_folder = Path(folder)      # a recorded journey's first run in this crawl is the page's (SEC-87)
        report = crawl.run()
        if not report.get("finished"):
            return {"recheck": "gone", "reason": str(report.get("error") or "did not open")}
        scan = PageFiles(staging).read(scan_name(1), {}) or {}
        words = call_words(config)        # the config's words, never this process's (NEW-202)
        new = page_fingerprint(scan, frozenset(previous.get("volatile_signatures") or []), words)
        old = known_fingerprint(folder, previous, words)
        moved = report.get("redirected_to") and not previous.get("redirected_to")
        if new == old and not moved:
            log(f"  unchanged since the last crawl: earlier results kept")
            # Its links as it shows them now (a link to a new page is not a change of its controls).
            return {"recheck": "unchanged",
                    "links": scan_links(scan, (scan.get("meta") or {}).get("url") or previous.get("entry_url"),
                                        routes=hash_routes(config), anchors=learned_anchors(config),
                                        config=config)}
        reason = "opens elsewhere now" if moved else (
            "no fingerprint before" if old is None else "its controls changed")
        log(f"  changed since the last crawl ({reason}): crawled again, earlier results to its history")
        version = archive_page(folder, reason=f"changed since the last crawl ({reason})")
        return {"recheck": "changed", "reason": reason, "version": str(version) if version else None}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _hide_main_module():
    """Hides __main__'s spec / file from multiprocessing (so workers do not import it); returns what to restore."""

    main = sys.modules.get("__main__")
    saved = {name: getattr(main, name) for name in ("__spec__", "__file__") if hasattr(main, name)}
    if main is not None and getattr(main, "__name__", None) == "__main__" and main is not sys.modules.get(__name__):
        main.__spec__ = None
        if hasattr(main, "__file__"):
            del main.__file__
    return saved


def _restore_main_module(saved):
    main = sys.modules.get("__main__")
    for name, value in (saved or {}).items():
        setattr(main, name, value)


class _Done:
    """A finished result with the Future interface (pages run in this process)."""

    def __init__(self, value, error=None):
        self.value, self.error = value, error

    def result(self):
        if self.error is not None:
            raise self.error
        return self.value

    def done(self):
        return True


def _job_result(future):
    """A page job's result; an error that escaped the job (a locked file, a killed worker) is that page failed,
    not the end of the whole run (BUG-97)."""

    try:
        return future.result()
    except Exception as error:
        _progress(f"  a page job raised {type(error).__name__}: the page is recorded as failed")
        return {"report": {"finished": False, "error": f"{type(error).__name__}: {str(error)[:300]}"},
                "run_state": None}


class PagePool:
    """
    Runs page crawls. workers == 1: one after the other in this process
    (one browser). workers > 1: in worker processes, each with its own
    browser. Either way a job gets a copy of the run state it was
    submitted with (the first page's), so the result does not depend on
    the number of workers. submit() returns a Future-like object.

    Limits of parallel crawling, kept on purpose (ARC-23):
      one machine      workers are processes of this machine, each with its
                       own browser; their shared state (the page-type
                       registry, the pacing) lives in this run's manager and
                       shared memory, not on a network. A crawl too large
                       for one machine is split by its config (pages,
                       exclude_url_patterns) into crawls of their own.
      first page alone the first page crawled saves the session after the
                       pre_actions and tries the header / navigation /
                       footer controls once for the run (run_state): later
                       pages start from both. Pages reused from an earlier
                       run do not wait for it.
      oldest first     without site.fill_workers, a finished page's links
                       join the queue only after the pages started before
                       it (the same pages in the same order with any number
                       of workers); site.fill_workers takes each page in as
                       it ends (no page waits; the order depends on timing).
      page loads paced the Pacer spaces page loads (and backs off on 429 /
                       5xx); actions within a page are not paced - each
                       waits for the page to settle, and
                       limits.max_actions_per_state bounds them.
    Shared files of a crawl output (site.json, page_types.json,
    page_summary.json, coverage.json, run_summary.json, page_names.json,
    the page-type cache) are written under their file_lock, whole files
    by one rename (safe_files.py).
    """

    def __init__(self, workers=1, headed=False, browser=None, pacing=None, auto=False):
        self.workers, auto_value = parse_workers(workers)
        self.auto = (auto or auto_value) and self.workers > 1
        self._cpu = CpuLoad() if self.auto else None
        self._room = (0.0, self.workers)   # (checked at, pages allowed at once)
        self.headed = headed
        self.browser = browser
        self.pacing = pacing   # config "pacing" ({"enabled": false} turns it off)
        self._playwright = self._own_browser = self._executor = self._manager = None
        self._saved_pacer = None

    def _pacer_settings(self):
        pacing = self.pacing or {}
        if pacing.get("enabled", True) is False:
            return None
        return {"max_page_loads_per_minute": pacing.get("max_page_loads_per_minute"),
                "max_delay_s": pacing.get("max_delay_s", 60), "slow_load_s": pacing.get("slow_load_s", 30)}

    def capacity(self, running):
        """
        Pages allowed at once now: `workers`, or (auto-scaled) what the free
        memory and CPU leave room for, checked every AUTO_CHECK_S seconds.
        """

        if not self.auto:
            return self.workers
        checked, room = self._room
        if time.monotonic() - checked >= AUTO_CHECK_S:
            free, cpu = free_memory_mb(), self._cpu.percent()
            new = room_for(running, self.workers, free, cpu)
            if new != room:
                log(f"workers: {new} of {self.workers} at once ({'-' if free is None else free} MB free, "
                    f"CPU {'-' if cpu is None else round(cpu)}%)")
            self._room = (time.monotonic(), new)
            room = new
        return room

    def wait_for_room(self, futures):
        """Waits until fewer pages run than capacity() allows."""

        while True:
            running = [future for future in futures if not future.done()]
            if len(running) < self.capacity(len(running)):
                return
            from concurrent.futures import FIRST_COMPLETED, wait
            wait(running, timeout=AUTO_CHECK_S, return_when=FIRST_COMPLETED)

    def new_registry(self):
        """A page-type registry the jobs share (a manager dict across worker processes), named by its run (each
        process carries its page types from page to page: page_types.carried_groups)."""

        import uuid
        if self._executor is None:
            return {"run": uuid.uuid4().hex}
        if self._manager is None:
            import multiprocessing
            self._manager = multiprocessing.Manager()
        registry = self._manager.dict()
        registry["run"] = uuid.uuid4().hex
        return registry

    def _new_executor(self):
        from concurrent.futures import ProcessPoolExecutor
        settings = self._pacer_settings()
        pacer = None
        if settings is not None:
            import multiprocessing
            pacer = (multiprocessing.Array("d", 2), multiprocessing.Lock(), settings)
        return ProcessPoolExecutor(max_workers=self.workers, initializer=_worker_start,
                                   initargs=(self.headed, RUN.verbose, RUN.log_file, pacer))

    def __enter__(self):
        if self.workers > 1:
            # A new worker process (Windows: spawn) would run the starting
            # program's main module again - a test runner would rerun its
            # tests in every worker. Workers only need this module.
            self._main = _hide_main_module()
            self._executor = self._new_executor()
        else:
            settings = self._pacer_settings()
            self._saved_pacer, RUN.pacer = RUN.pacer, (Pacer(**settings) if settings is not None else None)
        if self.workers == 1 and self.browser is None:
            from playwright.sync_api import sync_playwright
            self._playwright = sync_playwright().start()
            self._own_browser = self._playwright.chromium.launch(headless=not self.headed)
        return self

    def submit(self, config, page_config, folder, run_state, page_type=None, recheck=None):
        if self._executor is not None:
            from concurrent.futures.process import BrokenProcessPool
            try:
                return self._executor.submit(_crawl_page_job, config, page_config, folder, run_state,
                                             page_type=page_type, recheck=recheck)
            except BrokenProcessPool:       # a worker was killed: the pool is made again (BUG-97)
                _progress("  the worker pool broke: starting a new one")
                self._executor.shutdown(wait=False, cancel_futures=True)
                self._executor = self._new_executor()
                return self._executor.submit(_crawl_page_job, config, page_config, folder, run_state,
                                             page_type=page_type, recheck=recheck)
        try:
            return _Done(_crawl_page_job(config, page_config, folder, run_state,
                                         browser=self.browser or self._own_browser,
                                         relaunch=self._relaunch if self.browser is None else None,
                                         page_type=page_type, recheck=recheck))
        except Exception as error:      # told at result(), where _job_result records the page as failed
            return _Done(None, error)

    def _relaunch(self):
        try:
            self._own_browser.close()
        except Exception:
            pass
        self._own_browser = self._playwright.chromium.launch(headless=not self.headed)
        return self._own_browser

    def __exit__(self, *exc):
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
            _restore_main_module(self._main)
        else:
            RUN.pacer = self._saved_pacer
        if self._manager is not None:
            self._manager.shutdown()
        if self._own_browser is not None:
            self._own_browser.close()
            self._playwright.stop()
        return False
