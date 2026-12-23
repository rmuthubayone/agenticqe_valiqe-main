"""What the crawl reports: summaries, page summaries, the run summary and site entries."""

import atexit
import contextlib
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse
from crawl_store import (COVERAGE, PAGE_SUMMARY, PENDING, REPORT, RUN_SUMMARY, SITE, TRANSITIONS, CrawlStore,
                         PageFiles, with_pending)
from page_identity import hash_route
from page_types import TypeRules, at_own_url, type_summary
from crawl_common import _file_stamp, _flatten, _read_json, _report_view, log, page_template
from crawl_guards import is_download
from crawl_words import call_words, crawl_words, remember_words, words_of
from crawl_resources import parse_workers
from crawl_act import _path_of
from crawl_popups import popup_coverage
from crawl_candidates import _link_url
from crawl_pacing import page_key
from crawl_history import folder_entries, known_pages


def with_site_entries(out_dir, entries, flush=True):
    """
    Pages crawled into a site crawl's folder (a journey added later)
    join it: site.json gets their entries (by folder, replacing an
    earlier one) and the coverage covers the whole site. Without a
    site.json: the entries as they are. Saves waiting (ARC-19) are
    written first (flush False: the caller writes them).
    """

    store = CrawlStore(out_dir)
    if not store.exists(SITE):
        return entries
    if flush:
        flush_summaries(out_dir)
    with store.locked(SITE):           # the portal and a journey's crawl may add pages at once (ARC-04)
        site = site_list(out_dir)
        folders = {entry["folder"] for entry in entries}
        merged = [entry for entry in site if entry.get("folder") not in folders] + entries
        store.write_json(SITE, merged)
    return merged


def site_list(out_dir):
    """
    site.json's entries; a site.json cut off (a run stopped while writing
    it, before writes were atomic) or not a list: the entries its page
    folders' reports make (folder_entries) - a writer never writes the
    crawl's pages away (BUG-59).
    """

    store = CrawlStore(out_dir)
    site = store.read_json(SITE)
    if isinstance(site, list):
        return with_pending(site, store.pending_entries())    # saves not written yet too (ARC-19)
    log(f"site.json of {out_dir} unreadable: its pages listed from their folders")
    return folder_entries(out_dir)


# Why a page was not crawled -> what running the same command again does
# about it (crawl_site): only a run time limit leaves pages a rerun crawls.
NOT_CRAWLED_NEXT = {
    "run time limit": "{n} pages left by the run time limit are crawled",
    "max_pages reached": "{n} pages over site.max_pages stay uncrawled unless it is raised",
    "template limit": "{n} pages over site.max_pages_per_template stay uncrawled unless it is raised",
    "excluded": "{n} pages matching site.exclude_url_patterns are never crawled",
}


def next_run(gaps, failed, not_crawled):
    """What running the same command again does (coverage.json summary "next_run")."""

    done = []
    if gaps:
        done.append(f"{gaps} pages with gaps are continued (a new pass each, with its own limits)")
    if failed:
        done.append(f"{failed} failed pages are crawled again")
    if not_crawled.get("run time limit"):
        done.append(NOT_CRAWLED_NEXT["run time limit"].format(n=not_crawled["run time limit"]))
    kept = [NOT_CRAWLED_NEXT.get(reason, "{n} pages not crawled (" + reason + ") stay so").format(n=count)
            for reason, count in sorted(not_crawled.items()) if reason != "run time limit"]
    if not done:
        return "nothing left to fill" + (f"; {'; '.join(kept)}" if kept else "")
    return "run the same command again: " + "; ".join(done + kept)


def write_coverage(out_dir, entries, partial=None):
    """
    coverage.json: what the crawl captured and what it did not - pages
    complete, pages with gaps (states not gone through, actions not tried,
    and why), pages failed, pages not crawled (and why), actions skipped
    by reason. The next run of the same command fills the gaps.
    """

    out_dir = Path(out_dir)
    complete, gaps, scan_only, failed = [], [], [], []
    skipped_actions, not_crawled = {}, {}
    reports = []
    for entry in entries:
        if entry.get("status") == "skipped":
            reason = entry.get("reason") or "skipped"
            not_crawled[reason] = not_crawled.get(reason, 0) + 1
            continue
        if not entry.get("folder"):
            continue
        report = _report_view(CrawlStore(out_dir).page(entry["folder"]).path(REPORT))   # cut off: none (BUG-19)
        reports.append(report)
        for reason, count in (report.get("skipped") or {}).items():
            skipped_actions[reason] = skipped_actions.get(reason, 0) + count
        row = {"page": entry.get("name"), "url": entry.get("url"), "folder": entry.get("folder")}
        coverage = report.get("coverage") or {}
        if not report.get("finished"):
            failed.append({**row, "error": report.get("error") or entry.get("reason")})
        elif coverage.get("scan_only") or report.get("light"):
            scan_only.append(row)
        elif coverage and not coverage.get("complete"):
            gaps.append({**row, "passes": report.get("passes", 1), "limits_hit": report.get("limits_hit"),
                         "states_not_explored": coverage.get("states_not_explored"),
                         "actions_not_tried": coverage.get("actions_not_tried"), "why": coverage.get("why")})
        else:
            complete.append(row)
    # Every popup the crawl closed must have been saved first (popup-<label> pages).
    popups = popup_coverage(out_dir, reports)
    summary = {
        "pages_complete": len(complete), "pages_with_gaps": len(gaps), "pages_scan_only": len(scan_only),
        "pages_failed": len(failed), "pages_not_crawled": not_crawled,
        "actions_not_tried": sum(g["actions_not_tried"] or 0 for g in gaps),
        "popups_closed": len(popups["closed"]), "popups_not_captured": len(popups["not_captured"]),
        "next_run": next_run(len(gaps), len(failed), not_crawled),
    }
    data = {"summary": summary, "pages_with_gaps": gaps, "pages_failed": failed,
            "skipped_actions": dict(sorted(skipped_actions.items(), key=lambda kv: -kv[1])),
            "popups": popups, "pages_complete": complete, "pages_scan_only": scan_only}
    if partial:                      # the crawl ended on an error: what is here is not the whole crawl
        data["partial"], data["partial_error"] = True, partial
    store = CrawlStore(out_dir)
    with store.locked(COVERAGE):     # the portal's saves and a crawl write it (ARC-23)
        store.write_json(COVERAGE, data)
    log(f"coverage: {len(complete)} pages complete, {len(gaps)} with gaps "
        f"({summary['actions_not_tried']} actions not tried), {len(scan_only)} scan only (alike pages), "
        f"{len(failed)} failed, not crawled: {not_crawled or 0} -> {store.path(COVERAGE)}")
    if popups["not_captured"]:
        log(f"WARNING popups closed but never saved (coverage.json popups.not_captured): "
            f"{', '.join(popups['not_captured'])}")
    return data


# ------------------------------------------------------------
# The summaries of a page save (ARC-19): site.json, coverage.json, page_summary.json
# ------------------------------------------------------------
# Each save of a page (a scan saved, a state added, a page crawled again) changes three files that list every page.
# Written whole at each save, a save of a large crawl costs time in proportion to its pages. A crawl output of
# SUMMARY_DEFER_PAGES pages or more keeps a burst of saves in its pending list instead (crawl_store: one line per
# entry, appended) and writes the three files at least every SUMMARY_FLUSH_SAVES saves, at most
# SUMMARY_FLUSH_SECONDS after a save they leave out (a timer), when this process ends, and before any other writer
# or reader of them in this module (flush_summaries). A lone save (none waiting, the last write a while ago) is
# written at once, as before. Readers always find whole files of the same format; the crawler's own readers
# (site_list, known_pages, crawl_store.site_entries) see the pending saves too. A crash leaves the pending list:
# the next write (any process) puts its entries in.

SUMMARY_DEFER_PAGES = 300
SUMMARY_FLUSH_SAVES = 50
SUMMARY_FLUSH_SECONDS = 2.0
_SUMMARY_STATE = {}                    # out_dir -> {"pages", "written", "saves", "since", "timer", "out"}
_SUMMARY_GUARD = threading.RLock()     # one writer of a crawl output's summaries at a time in this process


def _summary_state(out_dir):
    key = os.path.normcase(str(Path(out_dir).resolve()))
    return _SUMMARY_STATE.setdefault(key, {"pages": 0, "written": None, "saves": 0, "since": None, "timer": None,
                                           "out": Path(out_dir)})


def _merge_entries(out_dir, written):
    """The written entries into site.json (by folder), the coverage and the page summary; without a site.json:
    coverage and page summary only. A large crawl output's saves wait for the next write of the three files
    (see above); returns the site's entries when they were written now, else None."""

    out_dir = Path(out_dir)
    with _SUMMARY_GUARD:
        state = _summary_state(out_dir)
        now = time.monotonic()
        idle = not state["saves"] and (state["written"] is None or now - state["written"] >= SUMMARY_FLUSH_SECONDS)
        if state["pages"] < SUMMARY_DEFER_PAGES or idle:
            return _write_summaries(out_dir, written)
        CrawlStore(out_dir).add_pending([entry for entry in written if entry.get("folder")])
        state["saves"] += 1
        state["since"] = state["since"] or now
        if state["saves"] >= SUMMARY_FLUSH_SAVES or now - state["since"] >= SUMMARY_FLUSH_SECONDS:
            return _write_summaries(out_dir)
        if state["timer"] is None:
            timer = threading.Timer(max(0.05, SUMMARY_FLUSH_SECONDS - (now - state["since"])), _timed_flush,
                                    (out_dir,))
            timer.daemon = True
            state["timer"] = timer
            timer.start()
        return None


def flush_summaries(out_dir):
    """The saves waiting in a crawl output's pending list written into site.json, the coverage and the page
    summary (any process's: a crash's too). Nothing waiting: nothing is done. Returns the site's entries, or None."""

    if not CrawlStore(out_dir).has_pending():
        return None
    with _SUMMARY_GUARD:
        return _write_summaries(Path(out_dir))


def _timed_flush(out_dir):
    try:
        with _SUMMARY_GUARD:
            _summary_state(out_dir)["timer"] = None
            flush_summaries(out_dir)
    except Exception as error:       # a timer never stops the crawl: the next write or the end of the run writes
        log(f"summaries of {out_dir}: not written now ({type(error).__name__}: {error})")


def _flush_all_summaries():
    """When this process ends: every crawl output's waiting saves written."""

    with _SUMMARY_GUARD:
        for state in list(_SUMMARY_STATE.values()):
            if state["timer"] is not None:
                state["timer"].cancel()
                state["timer"] = None
            if state["saves"]:
                try:
                    flush_summaries(state["out"])
                except Exception as error:
                    log(f"summaries of {state['out']}: not written ({type(error).__name__}: {error}); "
                        "the next write puts them in")


atexit.register(_flush_all_summaries)


def _write_summaries(out_dir, written=()):
    """site.json, coverage.json and page_summary.json with the pending saves and `written` (caller holds
    _SUMMARY_GUARD)."""

    store = CrawlStore(out_dir)
    state = _summary_state(out_dir)
    with store.locked(PENDING) if store.has_pending() else contextlib.nullcontext():
        saved = with_pending([], store.pending_entries() + [e for e in written if e.get("folder")])  # last of each
        if store.exists(SITE):
            merged = with_site_entries(out_dir, saved, flush=False)
        else:
            merged = known_pages(out_dir)
        write_coverage(out_dir, merged)
        update_page_summary(out_dir, [entry["folder"] for entry in saved])
        store.clear_pending()
    if state["timer"] is not None:
        state["timer"].cancel()
    state.update(pages=len(merged), written=time.monotonic(), saves=0, since=None, timer=None)
    return merged


# ============================================================
# Run summary (performance over all pages of an output folder)
# ============================================================

PERFORMED = ("ok", "restyled", "no_change", "failed")


def page_type_summary(reports, flag_below=None):
    """
    The site's page types (site mode): per type, its pages - the fully
    crawled ones (states and actions: the type's representatives for test
    generation) and the light ones (scan and links only) - with their
    entry URLs, most pages first; how many pages it absorbed, its URL
    templates, and its pages of clearly different structure (flagged:
    page_types.type_summary). Pages without a type are left out.
    """

    flag = TypeRules().flag_below if flag_below is None else float(flag_below)
    return type_summary(reports, page_template, flag)


PAGE_SUMMARY_FILE = PAGE_SUMMARY     # crawl_store's name (the portal reads crawler.PAGE_SUMMARY_FILE)


def page_summary_entry(report, transitions):
    """One page in page_summary.json: what was done on it, how it ended, the links it found."""

    actions, links, skipped = {}, 0, 0
    for t in transitions:
        status = t.get("status")
        if status == "link":
            links += 1
        elif status == "skipped":
            skipped += 1
        elif status:
            actions[status] = actions.get(status, 0) + 1
    coverage = report.get("coverage") or {}
    entry = {"actions": actions, "links": links, "skipped": skipped, "error": report.get("error"),
             "finished": bool(report.get("finished")), "light": bool(report.get("light")),
             "scan_only": bool(coverage.get("scan_only")), "complete": coverage.get("complete"),
             "source": report.get("source"), "identity": report.get("identity"),
             "link_urls": list(dict.fromkeys(report.get("links") or []))}
    captured = report.get("captured")
    if isinstance(captured, dict):
        # A page a test run captured (crawl_scans.save_captured): its links counted from its scan, and the page
        # the test was on before it - the run went from there to here, a link the crawl did not see.
        entry["links"] = len(entry["link_urls"])
        before = (captured.get("after") or {}).get("page")
        entry["reached_from"] = [before] if before else []
        entry["captured"] = {"test": captured.get("test"), "step": captured.get("step")}
    return entry


def scan_links(scan, page_url, routes=False, anchors=frozenset(), config=None):
    """
    The web links a page scan shows (a[href], role link), as a crawl
    records a page's links: absolute, on the page's own site, another path
    than the page's, without the #fragment; each once, in page order.
    routes (hash_routes): a '#/' route is kept, and a link to another
    route of the page's own path is a link too. config: the crawl's (its
    words tell a file link: is_download).
    """

    host = urlparse(page_url or "").netloc
    found = []
    for entry in (scan or {}).get("elements", []):
        flat = _flatten(entry)
        href = str((flat.get("attributes") or {}).get("href") or flat.get("href") or "").strip()
        route_link = bool(routes and href.startswith("#") and hash_route(href, routes) and href[1:] not in anchors)
        if flat.get("textPass") or not href or (href.startswith("#") and not route_link) \
                or href.startswith(("javascript:", "mailto:", "tel:")) \
                or is_download(href, flat.get("attributes") or {}, config):
            continue
        absolute = _link_url(urljoin(page_url or "", href), routes)
        parsed = urlparse(absolute)
        other = _path_of(absolute) != _path_of(page_url) or (
            routes and hash_route(absolute, routes) and hash_route(absolute, routes) != hash_route(page_url or "", routes)
            and parsed.fragment not in anchors)
        if parsed.scheme in ("http", "https") and parsed.netloc == host and other:
            found.append(absolute)
    return list(dict.fromkeys(found))


_PAGE_KEYS = {}   # site.json -> (its size and time, its _page_keys): read again only when it changed (ARC-19)


def _page_keys(out_dir, words=None):
    """{page_key: folder} of the crawl's pages opened at their URL (not a flow, a journey, a popups page)."""

    site_file = CrawlStore(out_dir).path(SITE)     # its stamp: read again only when it changed
    stamp = _file_stamp(site_file)
    paging = tuple((words or call_words(None)).get("paging_params") or ())
    cached = _PAGE_KEYS.get(str(site_file))
    if stamp is not None and cached is not None and cached[0] == (stamp, paging):
        return cached[1]
    by_key = _site_page_keys(_read_json(site_file, []) or [], words)
    if stamp is not None:
        _PAGE_KEYS[str(site_file)] = ((stamp, paging), by_key)
    return by_key


def _site_page_keys(site, words=None):
    by_key = {}
    for entry in site if isinstance(site, list) else []:
        if not isinstance(entry, dict):
            continue
        if not entry.get("folder") or entry.get("status") not in ("crawled", "failed") or not at_own_url(entry):
            continue
        by_key.setdefault(page_key(entry["url"], words=words), entry["folder"])
    return by_key


def _write_page_summary(out_dir, pages, words=None):
    """
    page_summary.json: {folder: page_summary_entry, its "links_to": the
    crawled pages its links open (by page_key, the site mode's identity of a
    URL)} - what the platform's application map lists without reading
    every report (1,500 reports take minutes on a synced drive). words: the
    crawl's word lists (words_of its config), else those kept with it.
    """

    out_dir = Path(out_dir)
    words = words or crawl_words(out_dir)
    by_key = _page_keys(out_dir, words)
    for folder, page in pages.items():
        urls = page.pop("link_urls")
        keys = {page_key(url, words=words) for url in urls}
        page["links_to"] = sorted({by_key[key] for key in keys if key in by_key} - {folder})
    store = CrawlStore(out_dir)
    with store.locked(PAGE_SUMMARY):   # update_page_summary changes it under the same lock (ARC-23)
        store.write_json(PAGE_SUMMARY, pages, indent=None)


def update_page_summary(out_dir, folders, words=None):
    """The page summary's entries of these folders read again (a page crawled or scanned alone); words: as
    _write_page_summary."""

    out_dir = Path(out_dir)
    words = words or crawl_words(out_dir)
    store = CrawlStore(out_dir)
    if not store.exists(PAGE_SUMMARY):
        return
    fresh = {}
    for folder in folders:
        report = store.page(folder).read(REPORT)
        if isinstance(report, dict):
            fresh[folder] = page_summary_entry(report, store.page(folder).read(TRANSITIONS, []) or [])
    by_key = _page_keys(out_dir, words)
    for folder, page in fresh.items():
        urls = page.pop("link_urls")
        keys = {page_key(url, words=words) for url in urls}
        page["links_to"] = sorted({by_key[key] for key in keys if key in by_key} - {folder})
    with store.locked(PAGE_SUMMARY):        # read, changed and written by one writer at a time (ARC-04)
        pages = store.read_json(PAGE_SUMMARY, {}) or {}
        pages.update(fresh)
        store.write_json(PAGE_SUMMARY, pages, indent=None)


def write_page_summary(out_dir):
    """page_summary.json alone, for a crawl output written before it existed (crawler.py --page-summary)."""

    out_dir = Path(out_dir)
    flush_summaries(out_dir)
    pages = {}
    store = CrawlStore(out_dir)
    for folder in store.page_folders():
        page = store.page(folder)
        pages[folder] = page_summary_entry(page.read(REPORT, {}) or {}, page.read(TRANSITIONS, []) or [])
    _write_page_summary(out_dir, pages)
    return pages


def _run_passes(report, since):
    """The page's passes that ran since `since` (wall clock; None: every pass, or the report itself)."""

    log_ = report.get("pass_log") or []
    if since is None:
        return log_ or [{"seconds": report.get("duration_s") or 0, "timing_s": report.get("timing_s") or {},
                         "transitions_before": 0}]
    return [p for p in log_ if (p.get("started_at") or 0) >= since]


def _busy_by_slot(passes, since, wall, slot_s=600):
    """Average number of pages being crawled in each slot_s of the run (from the passes' start and end)."""

    slots = [0.0] * max(1, int(-(-wall // slot_s)))
    for p in passes:
        start, end = max(p.get("started_at") or since, since), min(p.get("ended_at") or since, since + wall)
        for i in range(len(slots)):
            low, high = since + i * slot_s, since + (i + 1) * slot_s
            slots[i] += max(0.0, min(end, high) - max(start, low))
    return [round(busy / slot_s, 1) for busy in slots]


def write_run_summary(out_dir, wall_seconds=None, workers=1, since=None, config=None):
    """
    Sums the crawl reports under out_dir into run_summary.json. The crawl
    as a whole: pages, pages finished, states, page types (every page of
    the folder, also pages kept from earlier runs). This run (the passes
    that started since `since`, by default the run's start: now minus
    wall_seconds): pages crawled and kept, passes, actions, time per
    step, the slowest pages and actions, failures by reason, pages per
    hour, actions per minute, and how busy the workers were (workers
    busy by 10 minutes). Without wall_seconds or since: every report's
    last pass (as before the pass log). Returns the summary.
    """

    out_dir = Path(out_dir)
    flush_summaries(out_dir)      # saves waiting (ARC-19): the page summary below lists every page
    if since is None and wall_seconds:
        since = time.time() - wall_seconds - 1
    reports, steps, statuses, reasons, restores, slow_actions = [], {}, {}, {}, {}, []
    pages, run_reports, run_passes, kept = {}, [], [], 0
    for folder in CrawlStore(out_dir).all_pages():
        report = PageFiles(folder).read(REPORT)
        if not isinstance(report, dict):          # cut off mid-write by an earlier run (BUG-19): left out
            continue
        reports.append(report)
        transitions = PageFiles(folder).read(TRANSITIONS, []) or []
        if folder.parent == out_dir:
            pages[folder.name] = page_summary_entry(report, transitions)
        passes = _run_passes(report, since)
        if not passes:
            kept += 1          # reused from an earlier run: not this run's time
            continue
        run_reports.append({**report, "_seconds": sum(p.get("seconds") or 0 for p in passes)})
        run_passes.extend(passes)
        for p in passes:
            for step, seconds in (p.get("timing_s") or {}).items():
                steps[step] = steps.get(step, 0.0) + seconds
        first = min(p.get("transitions_before") or 0 for p in passes)
        for t in transitions[first:]:
            statuses[t["status"]] = statuses.get(t["status"], 0) + 1
            if t["status"] == "failed":
                reason = re.sub(r"\d+", "N", (t.get("reason") or "")[:90])
                reasons[reason] = reasons.get(reason, 0) + 1
            if t.get("restore"):
                restores[t["restore"]] = restores.get(t["restore"], 0) + 1
            if t["status"] in PERFORMED:
                ms = (t.get("duration_ms") or 0) + (t.get("restore_ms") or 0)
                slow_actions.append((ms, report.get("label"), (t.get("action") or {}).get("name")
                                     or (t.get("action") or {}).get("selector"), t["status"]))

    performed = sum(statuses.get(k, 0) for k in PERFORMED)
    page_seconds = sum(p.get("seconds") or 0 for p in run_passes)
    wall = wall_seconds or page_seconds
    count = parse_workers(workers)[0] if workers else 1
    timed = since is not None and wall_seconds
    summary = {
        "pages": len(reports),
        "pages_finished": sum(1 for r in reports if r.get("finished")),
        # This run: pages it crawled or continued, pages kept from earlier runs, passes.
        "pages_this_run": len(run_reports),
        "pages_kept": kept,
        "passes": len(run_passes),
        "workers": workers,
        "wall_minutes": round(wall / 60, 1),
        "page_minutes": round(page_seconds / 60, 1),
        # Page time over the time the workers had (workers x wall time), and pages being crawled per 10 minutes.
        "workers_busy_percent": round(100 * page_seconds / (count * wall), 1) if timed and count else None,
        "workers_busy_by_10_min": _busy_by_slot(run_passes, since, wall) if timed else None,
        "pages_per_hour": round(len(run_reports) / (wall / 3600), 1) if wall else None,
        "states": sum(r.get("states") or 0 for r in reports),
        "actions_performed": performed,
        "actions_per_minute": round(performed / (wall / 60), 1) if wall else None,
        "seconds_per_action": round(page_seconds / performed, 1) if performed else None,
        "statuses": statuses,
        "restores": restores,
        "time_per_step_minutes": {k: round(v / 60, 1) for k, v in sorted(steps.items(), key=lambda kv: -kv[1])},
        "slowest_pages": [{"page": r.get("label"), "minutes": round(r["_seconds"] / 60, 1),
                           "states": r.get("states"), "limits_hit": r.get("limits_hit")}
                          for r in sorted(run_reports, key=lambda r: -r["_seconds"])[:10]],
        "slowest_actions": [{"seconds": round(ms / 1000, 1), "page": page, "action": name, "status": status}
                            for ms, page, name, status in sorted(slow_actions, key=lambda a: -a[0])[:15]],
        "failure_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:15]),
        "unfinished_pages": [{"page": r.get("label"), "error": r.get("error")} for r in run_reports
                             if not r.get("finished")],
        "page_types": page_type_summary(reports, TypeRules.from_config(config).flag_below),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    store = CrawlStore(out_dir)
    with store.locked(RUN_SUMMARY):   # the naming pass changes it too (ARC-23)
        store.write_json(RUN_SUMMARY, summary)
    remember_words(out_dir, config)
    _write_page_summary(out_dir, pages, words_of(config))
    log(f"run:{summary['pages_this_run']} pages crawled ({summary['passes']} passes, {kept} kept from earlier runs; "
        f"{summary['pages']} in all, {summary['pages_finished']} finished) in {summary['wall_minutes']} min, "
        f"{summary['pages_per_hour']} pages/hour, {performed} actions ({summary['seconds_per_action']} s each)"
        + (f", workers busy {summary['workers_busy_percent']}%" if summary["workers_busy_percent"] is not None else "")
        + f" -> {store.path(RUN_SUMMARY)}")
    top = list(summary["time_per_step_minutes"].items())[:5]
    log("run: most time in " + ", ".join(f"{step} {minutes} min" for step, minutes in top))
    if summary["page_types"]:
        log(f"run: {len(summary['page_types'])} page types; largest: " + ", ".join(
            f"{kind['type']} ({kind['pages']} pages, {kind['absorbed']} absorbed)"
            for kind in summary["page_types"][:5]))
        flagged = [kind for kind in summary["page_types"] if kind.get("flagged")]
        if flagged:
            log(f"run: {len(flagged)} page types took in pages of clearly different structure (run_summary.json "
                f"page_types[].different; site.page_types.signature / same_template make types finer): "
                + ", ".join(f"{kind['type']} ({len(kind['different'])})" for kind in flagged[:5]))
    return summary
