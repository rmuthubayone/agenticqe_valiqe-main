"""PageNavigation: the navigating half of a page crawl - moving between the page's pages and states (opening it, restoring a state, clicking, recording transitions, tabs, downloads, leaving the site)."""

import contextlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse
from crawl_store import (RECORDED_RUNS, SCANS, SCREENSHOTS, CrawlStore, PageFiles, in_scans, scan_after_action,
                         shot_name)
from page_identity import LANDED_PAGE, same_page
from crawl_common import (_flatten, _name, _progress, log, NAVIGATION_ATTEMPTS, NAVIGATION_RETRY_WAIT_MS,
                          RestoreError, RUN)
from crawl_compare import _url_signature, compare_scans
from crawl_forms import CLOSED_SHADOW_SCRIPT
from crawl_frames import MAX_TAB_PAGES
from crawl_downloads import (_disposition_name, _keep_limit, _kept_name, _note_length, download_record,
                             file_response, FileDownload, keep_download_folder)
from crawl_guards import _allowed, on_site_url, refuse_typing_off_site
from crawl_secrets import MissingSecret, resolve_secrets
from crawl_perform import (_action_label, _option, _with_inputs, describe_action, locator_for, NAVIGATION_READY,
                           perform)
from crawl_watch import ActivityWatch, MAX_GUARD_BLOCKED, settle, WriteGuard
from crawl_act import act
from crawl_waits import load_on_scroll, STABLE_WAIT_KEPT_POPUPS_MS, undo_action, wait_until_stable
from crawl_run_state import (_retry_after, _Unavailable, FRESH_SESSION_AFTER_429, MAX_REPLAY_MISSES, OFFLINE_ERRORS,
                             OFFLINE_RETRY_MAX_S, OFFLINE_RETRY_S, PAGE_ERROR_ATTEMPTS, page_screenshot, SCAN_JSON,
                             screenshot_suffix, setup_storage, SITE_CHECK_TIMEOUT_MS)
from crawl_popups import _covered, dismiss_popups, popup_page_name, save_popup_page, uncover
from crawl_candidates import _replayable
from crawl_identity import browser_storage, split_session_storage
from crawl_journeys import expect_shown, OPTIONAL_STEP_TIMEOUT_MS, skipped_ahead
from crawl_pacing import _normal_url, browser_user_agent
from crawl_routes import hash_routes


def first_recorded_run(folder, run, key=None, notes=None):
    """
    Whether this is the first run, in the crawl run `run` (its _run_stamp), of the recorded journey steps that
    reach the page crawled into `folder`; the run is noted in the crawl output's recorded_runs.json, so a retry
    in a new browser and a later round (another PageCrawl, another process) see it. When it cannot be noted the
    answer is no: the steps are replayed with writes blocked (SEC-87). The entry is keyed by `key` (the page's
    crawl name, which the naming pass does not change; the folder name when none), and a recorded_runs.json that
    exists but cannot be read counts as "already run" (writes blocked, a line added to `notes`): a file that is
    missing is a new crawl output, whose first run it is.
    """

    folder = Path(folder)
    store = CrawlStore(folder.parent)
    try:
        store.root.mkdir(parents=True, exist_ok=True)
        with store.locked(RECORDED_RUNS):
            key = key or folder.name
            if (store.root / RECORDED_RUNS).exists():
                try:
                    runs = store.load_json(RECORDED_RUNS)
                except (OSError, ValueError):
                    runs = None
                if not isinstance(runs, dict):
                    note = "recorded journey steps replayed with writes blocked: recorded_runs.json could not be read"
                    log("  " + note)
                    if notes is not None and note not in notes:
                        notes.append(note)
                    return False
            else:
                runs = {}
            if runs.get(key) == run:
                return False
            runs[key] = run
            store.write_json(RECORDED_RUNS, runs)
            return True
    except Exception as error:
        log(f"  recorded journey steps replayed with writes blocked: their first run could not be noted ({error})")
        return False


class PageNavigation:
    """The navigating half of PageCrawl (crawl_page.py): opening the page, getting back into a state, performing an action and recording the transition, popups on the way, and what to do when the page leaves the site or answers with a file."""

    def _new_context(self, session=None):
        """
        A new browser context with the request blocking: empty, or holding
        the saved session (cookies, localStorage) - never the changes the
        crawl's own actions made.
        """

        if self.context is not None:
            try:
                self.context.close()
            except Exception:
                pass
        session, restore = split_session_storage(session)
        self.context = self.browser.new_context(
            viewport=self.config.get("viewport") or {"width": 1440, "height": 900},
            storage_state=session,
            user_agent=browser_user_agent(self.browser, self.config),
            service_workers="block",
        )
        if restore:
            self.context.add_init_script(restore)
        self.context.add_init_script(CLOSED_SHADOW_SCRIPT)
        blocked = [re.compile(p) for p in self.config.get("block_request_patterns") or []]
        types = set(self.config.get("block_resource_types") or [])
        if blocked or types:
            self.context.route("**/*", lambda route: route.abort()
                               if route.request.resource_type in types
                               or any(b.search(route.request.url) for b in blocked) else route.continue_())
        if self.page_config.get("opened_from"):
            # A tab an action opened: it may send itself to another site after it was recorded (GAP-43). Its
            # page-level navigations to other sites are refused here, so another site's page is never loaded.
            def keep_on_site(route):
                request = route.request
                if (request.is_navigation_request() and request.frame.parent_frame is None
                    and not _allowed(request.url, self.config)):
                    self.blocked_off_site.append(request.url)
                    route.abort()
                else:
                    route.fallback()
            self.context.route("**/*", keep_on_site)
        # Registered last, so it is asked first: a write is refused before any other route sends it (SEC-68).
        if self.write_guard is not None:
            self.writes_blocked += self.write_guard.count
            self.writes_blocked_calls = (self.writes_blocked_calls + self.write_guard.blocked)[:MAX_GUARD_BLOCKED]
        self.write_guard = None if self.allow_writes else WriteGuard(self.context)
        self.page = self.context.new_page()

    def _refuse_off_site(self):
        """A tab that tried to load another site (refused by keep_on_site) is dropped with that note (GAP-43)."""

        if self.blocked_off_site:
            raise RestoreError(f"the tab went to {urlparse(self.blocked_off_site[0]).hostname or 'another site'}, "
                               "outside allowed_domains: dropped, that site's page was not loaded")

    def _check_left_site(self):
        """
        GAP-62: the page's final address is checked once the crawl is over, by the rule that refused off-site
        pages during it (_allowed): a tab that sent itself to another site afterwards keeps nothing captured on
        that site (its states, scans and pictures), and its record says so.
        """

        try:
            url = str(self.page.url or "")
        except Exception:
            return
        if not url.startswith(("http://", "https://")) or _allowed(url, self.config):
            return
        self.left_site = urlparse(url).hostname or "another site"
        files = PageFiles(self.out)
        kept, gone = [], set()
        for state in self.states:
            if str(state.get("url") or "").startswith(("http://", "https://")) and not _allowed(state["url"], self.config):
                for path in files.state_files(state["n"]):
                    path.unlink(missing_ok=True)
                self.by_id.pop(state["state_id"], None)
                gone.add(state["state_id"])
            else:
                kept.append(state)
        self.states[:] = kept
        for transition in self.transitions:      # no transition names a state that is gone (as a link that left: None)
            if transition.get("to_state") in gone:
                transition["to_state"], transition["left_site"] = None, self.left_site
            if transition.get("from_state") in gone:
                transition["left_site"] = self.left_site
        _progress(f"  the page left the site after its crawl: {self.left_site}")

    def _site_answers(self, url):
        """Whether the config's start page answers below 500 (another address than url): the site is up."""

        start = self.config.get("start_url")
        if not start or _normal_url(start, []) == _normal_url(url, []):
            return False
        try:
            response = self.context.request.get(start, timeout=SITE_CHECK_TIMEOUT_MS, max_redirects=5)
            return response.status < 500
        except Exception:
            return False

    def _file_answer(self, url, response):
        """The download_record of a page URL that answered with a file (file_response); the file is kept only
        with site.keep_downloads."""

        headers = {k.lower(): v for k, v in (response.headers or {}).items()}
        record = download_record(url, _disposition_name(headers.get("content-disposition")),
                                 headers.get("content-type"), headers.get("content-length"), found_by="response")
        site = self.config.get("site") or {}
        known = record["size"]
        limit = _keep_limit(site)
        if site.get("keep_downloads", False) and known is not None and known <= limit:
            # Only a kept file is read into memory, and only when its answer gave a size within the limit: an
            # answer without a Content-Length (chunked) cannot be capped, so it is recorded with its size unknown.
            try:
                body = response.body()
                record["size"] = len(body)
                if len(body) <= limit:
                    target = _kept_name(keep_download_folder(self.out.parent), record["file_name"], self.out.name, url)
                    target.write_bytes(body)
                    record["kept"] = str(target)
            except Exception:
                pass
        return record

    def _settled(self):
        with ActivityWatch(self.page) as watch:
            return settle(self.page, watch, self.options)

    def _run(self, actions, required, timeout_ms=None, author_steps=None):
        # ${run} and ${unique} in a step's value (journey_values): the run's
        # start time; a new value each time these steps run (to the millisecond).
        # The first author_steps steps (all when None) are the config author's: they send their page's calls.
        # The others replay actions explored with their calls blocked (a state's path, an undo, a site-mode
        # flow's remembered steps): they are replayed blocked too, so a write never reaches the server (SEC-84).
        now = time.time()
        inputs = {**self.inputs, "run": self.config.get("_run_stamp") or time.strftime("%Y%m%d%H%M%S"),
                  "unique": time.strftime("%Y%m%d%H%M%S", time.localtime(now)) + f"{int(now * 1000) % 1000:03d}"}
        index = 0
        while index < len(actions):
            action = actions[index]
            index += 1
            where = (f"journey {action['_journey']} broke at step {action['_step']}"
                     if action.get("_journey") else "could not run")
            if "expect" in action:
                missing = expect_shown(self.page, action["expect"], timeout_ms or _option(self.options, "action_timeout_ms"))
                if missing:
                    ahead = skipped_ahead(self.page.url, actions, index)
                    if ahead is None:
                        raise RestoreError(f"{where}: {missing} not shown")
                    # The application went on by itself (a saved address: no
                    # shipping step) to where a later step expects it.
                    log(f"  {where.replace('broke at', 'skipped from')}: the application is already at "
                        f"step {actions[ahead - 1].get('_step')} ({self.page.url})")
                    index = ahead
                continue
            timeout = timeout_ms or _option(self.options, "action_timeout_ms")
            if action.get("type") == "goto":
                try:
                    on_site_url(resolve_secrets(_with_inputs(action.get("url"), inputs)), self.config, self.page)
                except ValueError as error:
                    if required or action.get("required"):
                        raise RestoreError(f"{where} {_action_label(action, inputs)}: {error}") from None
                    log(f"  step not done ({_action_label(action, inputs)}): {error}")
                    continue
            try:
                refuse_typing_off_site(self.page, action, self.config)
            except ValueError as error:
                raise RestoreError(f"{where} {_action_label(action, inputs)}: {error}") from None
            if action.get("optional"):
                timeout = min(timeout, OPTIONAL_STEP_TIMEOUT_MS)
            try:
                author = author_steps is None or index <= author_steps
                with (self._author_steps() if author else contextlib.nullcontext(),
                      ActivityWatch(self.page, block_writes=not (author or self.allow_writes)) as watch):
                    # A popup on top of the step's target (one it is not in) is
                    # closed: seen at once by a trial click, or when the step fails.
                    uncovers = bool(required or action.get("required")) and bool(action.get("target"))
                    if uncovers and action.get("type") in ("click", "check", "uncheck") \
                            and _covered(locator_for(self.page, action["target"])):
                        self._uncover(action)
                    try:
                        perform(self.page, action, inputs, timeout)
                    except Exception as error:
                        if not uncovers or "intercepts pointer events" not in str(error) or not self._uncover(action):
                            raise
                        perform(self.page, action, inputs, timeout)
                    settle(self.page, watch, self.options)
            except MissingSecret:
                raise
            except Exception as error:
                if action.get("optional"):
                    log(f"  optional step not done ({_action_label(action, inputs)}): "
                        f"{str(error).splitlines()[0][:150]}")
                elif required or action.get("required"):
                    raise RestoreError(f"{where} {_action_label(action, inputs)}: {str(error).splitlines()[0][:300]}")

    def _uncover(self, action):
        """Closes the popups on top of the step's target (crawler.uncover); what was closed."""

        closed = uncover(self.page, locator_for(self.page, action["target"]), self.config,
                         _option(self.options, "pre_action_wait_ms"))
        if closed:
            log(f"  closed {', '.join(repr(c['popup']) for c in closed)} on top of "
                f"{_action_label(action, self.inputs)}")
        return closed

    def _opened_tabs(self):
        """[{"url", "from_state", "action"}]: the same-site tabs this page's actions opened, each once, at most MAX_TAB_PAGES."""

        tabs = {}
        for t in self.transitions:
            for url in (t.get("effects") or {}).get("opened_tabs") or []:
                if len(tabs) < MAX_TAB_PAGES and url not in tabs and urlparse(url).scheme in ("http", "https") \
                        and _allowed(url, self.config):
                    tabs[url] = {"url": url, "from_state": t.get("from_state"), "action": t.get("action")}
        return list(tabs.values())

    def _close_popups(self, session):
        """
        Closes the popups on the page. The first open of a run waits for
        late popups; later opens start from the saved session, where they
        were closed already.
        """

        closed = self._timed("close popups", dismiss_popups, self.page, self.config,
                             wait_ms=0 if session else _option(self.options, "popup_wait_ms"),
                             timeout_ms=_option(self.options, "pre_action_wait_ms"),
                             before_close=self._capture_popup)
        for popup in closed:
            if popup not in self.popups:
                self.popups.append(popup)
                _progress(f"  closed popup '{popup['popup']}' with '{popup['control']}'")

    def open_entry(self, clean=False, relogged=False):
        """
        Fresh start in a new browser context (so a login or a cart change
        made by an earlier action cannot leak in): the page's URL (or
        start_url), pre_actions, then the reach steps.

        The first open of a run saves the session right after the
        pre_actions (config "reuse_session", default on); later opens start
        from it, and a pre_action whose target does not show within
        pre_action_wait_ms is skipped (the banner it closed stays closed).
        With "pre_actions_once" an open from the saved session runs no
        pre_actions: what they chose is in it. clean=True starts without
        the saved session.

        The first open also keeps the setup session (setup_storage: what the
        pre_actions set, without what closing the popups set; config
        "setup_session", default on, no identity): a clean open and a page
        that keeps its popups start from it instead of an empty browser, so
        with "pre_actions_once" they run no pre_actions either (a page that
        keeps its popups could not: the popups cover what they click).
        """

        if self.reached is not None:
            return self._open_reached()
        # A page that keeps its popups never uses the saved session (in
        # it the popups were closed already) and never saves one; nor does a
        # journey's checkpoint (own_session: its own cart) or a flow reached
        # with its popups (reach_with_popups). Signed in:
        # the identity's session is the start (a clean open goes back to it).
        # A first visit starts from no session at all.
        saved = self._saved_session()
        base = self._identity_session()
        setup = self.run_state.get("setup_session") if self.identity is None and self.config.get(
            "setup_session", True) else None
        session = base if clean or self.own_session else (saved or base)
        if setup is not None and not self.first_visit and (
                clean and not self.own_session or self.own_session and self.keep_popups
                and not self.reach_with_popups and not self.page_config.get("journey")):
            session = setup
        first_save = saved is None and not clean and not self.own_session and self.config.get("reuse_session", True)
        self._timed("new browser context", self._new_context, session)
        url = self.page_config.get("url") or self.config["start_url"]
        offline_until = None
        signed_out = None    # HTTP 401 for a signed-in page
        attempt = 0
        busy = 0             # HTTP 429 answers in a row
        fresh_tried = not self.config.get("fresh_session_when_blocked", True)
        started_downloads = []      # the browser downloaded the URL instead of showing a page (GAP-13)

        def on_download(download):
            started_downloads.append(download)
        self.page.on("download", on_download)
        download_sizes = {}         # url -> the answer's Content-Length (GAP-50), for this visit
        self.page.on("response", lambda response: _note_length(download_sizes, response))
        try:
            while True:
                attempt += 1
                try:
                    pause = RUN.pacer.wait_s() if RUN.pacer is not None else 0.0
                    if pause > 0.05:
                        self._timed("wait: pacing", self.page.wait_for_timeout, pause * 1000)
                    load_started = time.monotonic()
                    response = self._timed("load the page", self.page.goto, url, wait_until=NAVIGATION_READY,
                                           timeout=_option(self.options, "action_timeout_ms") * 2)
                    status = response.status if response is not None else 200
                    if RUN.pacer is not None:
                        RUN.pacer.record(status, time.monotonic() - load_started)
                    if status == 403 and not fresh_tried:
                        # Blocked: the session (cookies a bot check set) may be
                        # what is refused. Once, start afresh and try again.
                        fresh_tried = True
                        session = self._fresh_session(f"HTTP 403 for {url}")
                        saved = None
                        continue
                    if status == 429 or status >= 500:
                        raise _Unavailable(f"HTTP {status} for {url}", response)
                    if status == 401 and self.identity is not None:
                        signed_out = f"HTTP 401 for {url}"     # the session ran out: _signed_in signs in again, once
                        break
                    if status >= 400:
                        raise RestoreError(f"HTTP {status} for {url}" + (" (also from a fresh session)"
                                                                          if status == 403 and self.fresh_sessions else ""))
                    if file_response(response, self.config):
                        raise FileDownload(self._file_answer(url, response))
                    break
                except RestoreError:
                    raise
                except Exception as error:
                    if started_downloads or "Download is starting" in str(error):
                        if not started_downloads:
                            self.page.wait_for_timeout(500)
                        if started_downloads:
                            raise FileDownload(self._keep(started_downloads[0], download_record(
                                url, started_downloads[0].suggested_filename,
                                size=download_sizes.get(started_downloads[0].url), found_by="download")))
                    # Real sites drop connections now and then (blips): a few
                    # quick retries. No internet, or the server refusing
                    # (HTTP 429 too many requests, 5xx): wait, retrying, up to
                    # offline_wait_minutes - a long run survives an outage.
                    text = str(error)
                    unavailable = isinstance(error, _Unavailable) or any(code in text for code in OFFLINE_ERRORS)
                    busy = busy + 1 if "HTTP 429" in text else 0
                    if busy >= FRESH_SESSION_AFTER_429 and not fresh_tried:
                        fresh_tried = True
                        session = self._fresh_session(f"HTTP 429 {busy} times in a row for {url}")
                        saved = None
                    if not unavailable:
                        if attempt >= NAVIGATION_ATTEMPTS or "net::" not in text and "Timeout" not in text:
                            raise
                        self.page.wait_for_timeout(NAVIGATION_RETRY_WAIT_MS * attempt)
                        continue
                    if isinstance(error, _Unavailable) and "HTTP 429" not in text and attempt >= PAGE_ERROR_ATTEMPTS \
                            and self._site_answers(url):
                        # Not an outage: the start page answers, this page keeps failing.
                        raise RestoreError(f"{text.splitlines()[0][:200]} ({attempt} times; the site's start page "
                                           "answers: an error of this page)")
                    now = time.monotonic()
                    if offline_until is None:
                        offline_until = now + _option(self.options, "offline_wait_minutes") * 60
                    if now >= offline_until:
                        raise RestoreError(f"{text.splitlines()[0][:200]} (waited "
                                           f"{_option(self.options, 'offline_wait_minutes')} min)")
                    wait_s = _retry_after(error) or min(OFFLINE_RETRY_S * attempt, OFFLINE_RETRY_MAX_S)
                    _progress(f"  {text.splitlines()[0][:120]}: waiting {wait_s} s, then trying again")
                    self._timed("wait: offline / rate limited", self.page.wait_for_timeout, wait_s * 1000)
        finally:
            self.page.remove_listener("download", on_download)
        self._timed("wait for the page to settle", self._settled)
        self._refuse_off_site()
        if not _allowed(self.page.url, self.config):
            # Redirected off the site (a development page sending to the
            # live one): nothing there is crawled.
            raise RestoreError(f"the page went to {self.page.url}, outside allowed_domains: not crawled")
        if self.landed_url is None:
            self.landed_url = self.page.url
        # The first open keeps the storage before and after closing the popups (the setup session).
        snapshots = []
        if first_save and self.identity is None and self.config.get("setup_session", True):
            snapshots.append(self._timed("keep the setup session", self.context.storage_state))
        if self.dismiss and not self.reach_with_popups:
            self._close_popups(session)
        if snapshots:
            snapshots.append(self._timed("keep the setup session", self.context.storage_state))
        # Config "pre_actions_once": what they set lives in the saved session
        # (a ship-to country, a language): an open from it does not set it again.
        if not self.first_visit and not (self.config.get("pre_actions_once") and session is not None
                                         and (session is saved or session is setup)):
            self._timed("pre_actions", self._run, self.config.get("pre_actions") or [], required=False,
                        timeout_ms=_option(self.options, "pre_action_wait_ms") if session else None)
        if self.identity is not None and not self._timed("check signed in", self._signed_in, clean, relogged,
                                                         signed_out):
            return self.open_entry(clean=clean, relogged=True)   # signed in again: open from the new session
        if saved is None and not clean and not self.own_session and self.config.get("reuse_session", True):
            storage = browser_storage(self.context)
            self._save_session(storage)
            if snapshots:
                self.run_state["setup_session"] = setup_storage(snapshots[0], snapshots[1], storage)
        if self.page_config.get("reset"):
            # Undo what earlier opens left on the server (a bag), then start again.
            self._timed("reset steps", self._run, self.page_config["reset"], required=False)
            self._timed("load the page", self.page.goto, url, wait_until=NAVIGATION_READY,
                        timeout=_option(self.options, "action_timeout_ms") * 2)
            self._timed("wait for the page to settle", self._settled)
        if self.page_config.get("pre_actions"):
            # A journey's own (journey_pre_actions), after its reset: required, as its steps are.
            self._timed("pre_actions", self._run, self.page_config["pre_actions"], required=True)
        if self.reach_once:
            self.recorded_replay = self.recorded_replay or not first_recorded_run(
                self.runs_folder, self.config.get("_run_stamp") or "",
                key=self.page_config.get("name"), notes=self.recorded_notes)
        self._timed("reach steps", self._run, self.page_config.get("reach") or [], required=True,
                    author_steps=self._author_reach())
        if self.dismiss and self.reach_with_popups:
            self._close_popups(session)
        rounds = _option(self.options, "scroll_rounds") if self.scroll_rounds is None else self.scroll_rounds
        if rounds:
            grew = self._timed("load what scrolling loads", load_on_scroll, self.page, rounds,
                               _option(self.options, "scroll_wait_ms"))
            if self.scroll_rounds is None:
                # Later opens scroll as often (none: the page does not grow on scroll).
                self.scroll_rounds = grew
                self.lazy_loading = {"grows_on_scroll": grew > 0, "rounds": grew}
        stable_ms = self.limits.get("stable_wait_ms", STABLE_WAIT_KEPT_POPUPS_MS if self.keep_popups else 0)
        if stable_ms:
            self._timed("wait for a stable page", wait_until_stable, self.page, int(stable_ms))
        if self.reach_once and self.reached is None:
            self.reached = {"storage": self._timed("keep the reached session", browser_storage, self.context),
                            "url": self.page.url}

    def _open_reached(self):
        """
        A recorded journey's checkpoint opened again (a restore, a clean
        start): a new context from the session its steps left, at the URL
        they reached - the steps are not run again (SEC-87). A state that
        lived only in the page (a wizard step) is then not reached: the
        restore fails rather than repeat the journey's actions.
        """

        self._timed("new browser context", self._new_context, self.reached["storage"])
        self._timed("load the page", self.page.goto, self.reached["url"], wait_until=NAVIGATION_READY,
                    timeout=_option(self.options, "action_timeout_ms") * 2)
        self._timed("wait for the page to settle", self._settled)
        self._refuse_off_site()
        if not _allowed(self.page.url, self.config):
            raise RestoreError(f"the page went to {self.page.url}, outside allowed_domains: not crawled")
        if self.dismiss:
            self._close_popups(self.reached["storage"])
        if self.scroll_rounds:
            self._timed("load what scrolling loads", load_on_scroll, self.page, self.scroll_rounds,
                        _option(self.options, "scroll_wait_ms"))

    def restore(self, state):
        """Brings the page back into `state`; returns how ("none", "undo", "cheap", "replay")."""

        if self.current and self.current[0] == state["state_id"]:
            return "none"

        undo, self.undo = self.undo, None
        if self.current is not None and undo and undo["to"] == self.current[0] and undo["from"] == state["state_id"]:
            # The last action can be undone (tick again, previous option):
            # no reload. Checked like any return.
            try:
                with ActivityWatch(self.page, block_writes=not self.allow_writes) as watch:
                    self._timed("go back: undo", perform, self.page, undo["action"], self.inputs,
                                _option(self.options, "element_wait_ms"))
                    self._timed("wait for the page to settle", settle, self.page, watch, self.options)
                if self._arrived(state):
                    return "undo"
            except Exception:
                self.current = None

        if self.current is not None:
            same_url = (_url_signature(self.page.url, None, self.ignore)
                        == _url_signature(state["url"], None, self.ignore))
            difference = compare_scans(state["_scan"], self.current[1])
            # Escape closes what opened over the state (a dialog, a menu);
            # it cannot undo a change (a ticked box, a filled field).
            opened = same_url and (difference["dialog_opened"] or difference["added"])
            for attempt in ("escape", "back"):
                try:
                    if attempt == "escape":
                        if not opened:
                            continue
                        self._timed("go back: Escape", self.page.keyboard.press, "Escape")
                    elif _url_signature(self.page.url, None, self.ignore) != _url_signature(state["url"], None, self.ignore):
                        self._timed("go back: browser Back", self.page.go_back, wait_until=NAVIGATION_READY,
                                    timeout=_option(self.options, "action_timeout_ms"))
                    else:
                        continue
                    self._timed("wait for the page to settle", self._settled)
                    if self._arrived(state):
                        return "cheap"
                except Exception:
                    self.current = None

        # A replay from the saved session; if that does not reach the state
        # (the session changes the page), once more from a clean start (the
        # setup session when there is one, else an empty browser).
        attempts = (False, True) if self.run_state.get("session") else (True,)
        for clean in attempts:
            self.open_entry(clean=clean)
            self._timed("go back: replay recorded steps", self._run, state["path"], required=True, author_steps=0)
            if self._arrived(state):
                return "replay-clean" if clean and len(attempts) > 1 else "replay"
        raise RestoreError(f"replay reached state {self.current[0]}, expected {state['state_id']}")

    def _keep(self, download, record):
        """A downloaded file into the crawl output's downloads folder, only with site.keep_downloads (its size is
        recorded either way). download.path() waits for the whole file, so a large file would stall the page's crawl
        (GAP-50): the size is the answer's Content-Length when it gave one; a file is waited for only when it is to
        be kept (and not larger than the keep limit); one not kept is cancelled at once even when its size is unknown."""

        site = self.config.get("site") or {}
        keep = site.get("keep_downloads", False)
        try:
            known = record.get("size")
            limit = _keep_limit(site)
            if not keep or (known is not None and known > limit):
                # Not kept (any size, known or not) or too large: cancelled at once, no wait for the file; a size
                # the answer did not give stays unknown (BUG-98, DEC-27).
                download.cancel()
                return record
            path = download.path()
            record["size"] = os.path.getsize(path) if path else None
            if (record["size"] or 0) <= limit:
                target = _kept_name(keep_download_folder(self.out.parent), record["file_name"], self.out.name,
                                    record.get("link"))
                download.save_as(str(target))
                record["kept"] = str(target)
        except Exception as error:
            record["error"] = f"{type(error).__name__}: {str(error).splitlines()[0][:200]}"
        return record

    def _record(self, transition):
        for download, record in zip(transition.pop("_downloads", None) or [],
                                    (transition.get("effects") or {}).get("downloads") or []):
            self._keep(download, record)
            action = transition.get("action") or {}
            record.update({k: action[k] for k in ("name", "selector") if action.get(k)})
            self.downloads.setdefault(record["link"], record)
        transition["id"] = len(self.transitions) + 1
        self.transitions.append(transition)
        return transition

    def _remember_path(self, url, state, action):
        """
        The steps that reach `url` from this page's entry URL: the page's
        reach steps, the state's path, then the action (a link click, a
        button that navigates). Site mode opens a page this way when its
        URL alone does not work (it redirects: a checkout without a cart).
        """

        if url in self.path_links:
            return
        steps = list(self.page_config.get("reach") or []) + list(state["path"]) + [_replayable(action, self.inputs)]
        self.path_links[url] = steps
        # The page's reach steps the author wrote come first; a recording's are not the author's: a flow
        # through them replays them with writes blocked (SEC-87).
        self.path_authors[url] = 0 if self.reach_once else self._author_reach()

    def _record_not_performed(self, state, action, decision):
        described = describe_action(action, self.inputs)
        if decision == "link":
            self._remember_path(action["url"], state, action)
            self._record({"from_state": state["state_id"], "to_state": None, "action": described,
                          "status": "link", "reason": None, "effects": {"left_page": True, "url": action["url"]}})
            return
        reason = decision.split(":", 1)[1]
        if decision == "skip:download":
            # A link to a file: recorded as a download of the page, never opened (its size is not fetched).
            flat = _flatten((action.get("target") or {}).get("element") or {})
            attributes = flat.get("attributes") or {}
            link = urljoin(self.page.url or self.page_config.get("url") or "", str(attributes.get("href") or ""))
            self.downloads.setdefault(link, download_record(
                link, attributes.get("download") or "", name=_name(flat) or None))
        self.skipped[reason.split(" (")[0]] = self.skipped.get(reason.split(" (")[0], 0) + 1
        self._record({"from_state": state["state_id"], "to_state": None, "action": described,
                      "status": "skipped", "reason": reason, "effects": None})

    def _try(self, state, action, again=False):
        """
        Restore `state`, perform `action`, record the transition. Returns a
        new state or None. A signed-in crawl whose session ended while the
        action ran (_signed_out_after_action) records no transition to the
        sign-in page: it signs in again and does the action once more
        (again=True: what that does is recorded as it is) (GAP-76).
        """

        restore_started = time.monotonic()
        try:
            how = self.restore(state)
        except Exception as error:
            self.current = None
            if isinstance(error, RestoreError):
                sid = state["state_id"]
                reached_other = "replay reached state" in str(error)
                self.replay_misses[sid] = (MAX_REPLAY_MISSES if reached_other and not state.get("path")
                                           else self.replay_misses.get(sid, 0) + 1)
                if not reached_other:
                    self.steps_broken[sid] = str(error).splitlines()[0][:150]
            self._record({"from_state": state["state_id"], "to_state": None,
                          "action": describe_action(action, self.inputs), "status": "failed",
                          "reason": f"restore: {str(error).splitlines()[0][:300]}", "effects": None,
                          "restore_ms": int((time.monotonic() - restore_started) * 1000)})
            return None
        restore_ms = int((time.monotonic() - restore_started) * 1000)
        self.undo = None   # set again below when this action can be undone

        before = self.current[1]
        self.acting = action
        statuses = []

        def on_response(response):
            try:
                if response.request.resource_type == "document" and response.frame == self.page.main_frame:
                    statuses.append(response.status)
            except Exception:
                pass
        if self.identity is not None:
            self.page.on("response", on_response)
        try:
            after, transition = self._timed(
                "do the action and wait to settle", act, self.page, before, action, self.scan,
                inputs=self.inputs, noise=self.noise, options=self.options, ignore_query_params=self.ignore,
                volatile=self.volatile, popups=self.config if self.dismiss else None,
                popups_present=self.popups_in_scan.get(id(before)),
                skip_unchanged_scan=self.config.get("skip_unchanged_scan", True),
                before_close=self._capture_popup, allow_writes=self.allow_writes, routes=hash_routes(self.config),
                words=self.words)
        finally:
            if self.identity is not None:
                with contextlib.suppress(Exception):
                    self.page.remove_listener("response", on_response)
        self.acting = None
        if self.identity is not None and not transition.get("not_actionable"):
            why = self._signed_out_after_action(state, statuses)
            if why and not again:
                # The action's result is the sign-in page, not what the action does: not recorded (GAP-76).
                _progress(f"  {why}: not recorded; signing in again and doing it once more")
                self.current = None
                self._sign_in_again(why)
                return self._try(state, action, again=True)
            if why:
                transition["signed_out"] = why
        for popup in transition.get("popups_closed") or []:
            # Closed on top of an action's target: for the crawl's check that every popup was captured.
            if popup not in self.popups_on_actions:
                self.popups_on_actions.append(popup)
        transition["restore"] = how
        transition["restore_ms"] = restore_ms
        if after is not None and transition["status"] == "ok" and transition["to_state"] not in self.by_id:
            # A state already known but for tiny elements (a dialog closed: the page as before).
            known = next((other for other in self.states if self._near(other, after)), None)
            if known is not None:
                transition["to_state"], transition["near_match"] = known["state_id"], True
                if known["state_id"] == state["state_id"]:
                    transition["status"] = "no_change"
        if transition["status"] == "failed":
            transition["snapshot"] = self._snapshot(f"action-{len(self.transitions) + 1}")
        if (after is not None and transition["status"] == "ok" and transition["to_state"] == state["state_id"]
            and after is not before):
            # The content changed but not the state (a currency, a count):
            # the scan after the action is kept, for checks of that content.
            name = scan_after_action(len(self.transitions) + 1)
            PageFiles(self.out).make_dir(SCANS)
            PageFiles(self.out).write(in_scans(name), json.dumps(after, **SCAN_JSON))
            transition["scan"] = in_scans(name)
        self._record(transition)

        if transition.get("not_actionable"):
            # Hidden / covered / gone: nothing was done, the page is still in `state`.
            if transition["status"] == "skipped":
                self.skipped["not actionable"] = self.skipped.get("not actionable", 0) + 1
            self.current = (state["state_id"], before)
            return None
        if after is None:
            # Nothing was clicked when the target never became actionable (a
            # Playwright timeout): the page is still in `state`, no reopen.
            untouched = (transition.get("reason") or "").startswith("TimeoutError: Locator.") and \
                _url_signature(self.page.url, None, self.ignore) == _url_signature(state["url"], None, self.ignore)
            self.current = (state["state_id"], before) if untouched else None
            return None

        self.current = (transition["to_state"], after)
        effects = transition.get("effects") or {}
        if (transition["status"] in ("ok", "restyled") and not effects.get("url_changed")
            and self.config.get("undo", True)):
            back = undo_action(action)
            if back is not None:
                self.undo = {"from": state["state_id"], "to": transition["to_state"], "action": back}
        if (transition.get("effects") or {}).get("left_page"):
            self._remember_path(transition["effects"]["url"], state, action)
        if transition["status"] != "ok" or transition["to_state"] in self.by_id:
            return None
        if not _allowed(self.page.url, self.config):
            # The action took the browser off the site: recorded, not crawled.
            transition["status"], transition["to_state"] = "left_site", None
            transition["reason"] = f"went to {self.page.url}, outside allowed_domains"
            self.current = None
            return None

        left_page = bool(transition["effects"]["left_page"])
        return self._add_state(after, depth=state["depth"] + 1, reached_by=transition["id"],
                               path=state["path"] + [_replayable(action, self.inputs)], left_page=left_page)

    def _redirect(self):
        """The URL the page landed on when it is another page than the one asked for (no reach steps)."""

        asked = self.page_config.get("url") or self.config.get("start_url")
        if self.page_config.get("reach") or not self.landed_url or not asked:
            return None
        if same_page(self.landed_url, asked, LANDED_PAGE):      # host and path as the page (page_identity)
            return None
        return self.landed_url

    def _capture_popup(self, label):
        """
        dismiss_popups' before_close: a popup met for the first time in this
        crawl's output, saved as the page shows it before it is closed
        (save_popup_page, popup_page_name); once per popup - the folder is
        the claim. A capture that fails leaves no folder: the next meeting
        tries again. Config "capture_popups": false turns it off.
        """

        if not self.config.get("capture_popups", True):
            return
        folder = self.out.parent / popup_page_name(label)
        try:
            folder.mkdir()
        except OSError:
            return          # captured already: this run, another worker, or an earlier run
        try:
            scan = self.scan(self.page)
            shot = PageFiles(folder).path(shot_name(1, screenshot_suffix(self.config)))
            try:
                if not self._pictures_allowed():
                    raise PermissionError("the identity takes no screenshots")
                PageFiles(folder).make_dir(SCREENSHOTS, exist_ok=False, parents=False)
                self._timed("save screenshot", page_screenshot, self.page, self.config, path=str(shot))
            except Exception:
                shot = None
            save_popup_page(folder, scan, label, self.label, self.page.url, shot, self.identity_name,
                            describe_action(self.acting, self.inputs) if self.acting else None, words=self.words)
            _progress(f"  popup '{label}' saved before it is closed -> {folder.name}")
        except Exception as error:
            shutil.rmtree(folder, ignore_errors=True)
            _progress(f"  WARNING: popup '{label}' not saved ({type(error).__name__}: {str(error)[:150]})")
