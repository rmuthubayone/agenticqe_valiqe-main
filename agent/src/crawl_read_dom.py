"""PageDomReading: the DOM-reading half of a page crawl - scanning the page's elements and states."""

import json
import secret_values
from crawl_store import SCANS, SCREENSHOTS, PageFiles, in_scans, error_ref, scan_name, shot_name, shot_ref
from page_identity import routes_setting
from page_names import added_words
from crawl_common import _name
from crawl_forms import add_form_values, add_page_language
from crawl_frames import add_frame_scans, near_match, state_id
from crawl_secrets import HASH_ROUTE_PAGES, redact
from crawl_perform import _option, add_text_pass, element_selector, mark_ignored
from crawl_waits import quick_fingerprint
from crawl_run_state import (_shared_identity, MAX_ERROR_SNAPSHOTS, measure_visibility, page_screenshot, SCAN_JSON,
                             screenshot_suffix)
from crawl_popups import detect_popups, EMPTY_SCAN_RETRIES, EMPTY_SCAN_WAIT_MS, popup_focus
from crawl_dialogs import add_dialog_questions
from crawl_candidates import is_show_more
from crawl_routes import learn_hash_routes


class PageDomReading:
    """The DOM-reading half of PageCrawl (crawl_page.py): scanning the page's elements, recognising a state, adding one, and reading the page's links, pictures and shared controls."""

    def _learn_routes(self, scan):
        """
        Once a run (run_state "hash_routes"), on the first page with '#'
        links: whether they are routes (learn_hash_routes). Learned routes
        are pages of their own from here on (this page's links to them
        too). Only when site.hash_routes is "learn" (the default), not
        "pages" or "states".
        """

        site = self.config.get("site") or {}
        if (routes_setting(self.config) is not None or self.run_state.get("hash_routes") is not None
            or self.page_config.get("reach")):
            return
        tried = int(self.run_state.get("hash_route_pages") or 0)
        cap = int(site.get("hash_route_pages", HASH_ROUTE_PAGES))
        learned = self._timed("learn whether '#' links are routes", learn_hash_routes, self.page, scan,
                              int(site.get("hash_route_probes", 3)), block_writes=not self.allow_writes,
                              config=self.config)
        if learned is None:
            return
        # A page whose '#' links only scrolled teaches nothing yet: the next pages with '#' links are probed too,
        # up to the cap, and what they showed is kept together (the anchors too).
        self.run_state["hash_route_pages"] = tried + 1
        before = self.run_state.get("hash_route_seen") or {"anchors": [], "probed": 0}
        learned = {**learned, "anchors": list(dict.fromkeys(before["anchors"] + learned["anchors"])),
                   "probed": before["probed"] + learned["probed"]}
        self.run_state["hash_route_seen"] = learned
        if learned["leads"] or tried + 1 >= cap:
            self.run_state["hash_routes"] = learned
        if learned["leads"]:
            self.config = {**self.config, "_hash_routes": learned}

    def _show_more_bounded(self, candidates, state):
        """
        A "Load more" (is_show_more) on a state that clicking one made is
        clicked again only while the state's path holds fewer than
        limits.max_show_more of them: the list grows a bounded number of
        times, never endlessly. The rest are recorded as skipped.
        """

        def more(action):
            return action.get("type") == "click" and is_show_more(
                _name((action.get("target") or {}).get("element")), self.words)

        for action, decision in candidates:
            if decision == "act" and more(action):
                self.show_more_selectors.add(element_selector(action["target"]["element"]))
        shown = sum(1 for step in state.get("path") or []
                    if step.get("type") == "click" and (step.get("target") or {}).get("css") in self.show_more_selectors)
        if shown < self._limit("max_show_more"):
            return candidates
        return [(action, "skip:shows more of the list again (recorded)" if decision == "act" and more(action)
                 else decision) for action, decision in candidates]

    def scan(self, page):
        from page_scanner import scan_page
        scan = self._timed("scan the page", scan_page, page, app=self.config.get("app", "app"),
                           page_name=self.label, build="crawler")
        for _ in range(EMPTY_SCAN_RETRIES):
            if scan.get("elements"):
                break
            # Nothing on the page: scanned between two loads (an action that
            # navigates). Scanned again once it has loaded, not kept as a state.
            try:
                page.wait_for_load_state("load", timeout=_option(self.options, "action_timeout_ms"))
            except Exception:
                pass
            self._timed("wait: empty scan", page.wait_for_timeout, EMPTY_SCAN_WAIT_MS)
            scan = self._timed("scan the page", scan_page, page, app=self.config.get("app", "app"),
                               page_name=self.label, build="crawler")
        if self.config.get("scan_frames", True):
            # Same-site iframes (a form, a widget) are part of the page, and
            # allowed ones of other sites (a payment provider's card fields).
            self._timed("scan frames", add_frame_scans, page, scan,
                        lambda frame: scan_page(frame, app=self.config.get("app", "app"),
                                                page_name=self.label, build="crawler"),
                        self.config.get("frame_exclude_patterns") or (),
                        self.config.get("frame_allow_patterns") or (),
                        max_depth=int(self.config.get("frame_max_depth", 3)), config=self.config)
        self._timed("read the page's language", add_page_language, page, scan)
        meta = scan.get("meta") or {}
        self.page_language = self.page_language if self.page_language is not None else meta.get("lang")
        self.closed_shadow_roots = max(self.closed_shadow_roots, meta.get("closed_shadow_roots") or 0)
        if self.dismiss:
            # The popups that are part of this state (act() leaves them open).
            self.popups_in_scan[id(scan)] = self._timed("check for popups", detect_popups, page, self.config)
            if self.config.get("focus_dialogs", True):
                # A dialog an action opened (a country selector) blocks the
                # page: while it is open, only its controls are tried.
                self.popup_focus[id(scan)] = self._timed("check for popups", popup_focus, page, scan,
                                                         self.config, modal=True)
        elif self.keep_popups:
            # Popups kept: while one is open, only its controls are tried.
            self.popup_focus[id(scan)] = self._timed("check for popups", popup_focus, page, scan, self.config)
        # What each dialog open now asks, read from the page (a control in it is judged with it: _denied).
        scan = self._timed("read the dialogs' questions", add_dialog_questions, page, scan, self.config,
                           self.questions)
        scan = self._timed("read form values", add_form_values, page, scan, self.config)
        scan = self._timed("text pass", add_text_pass, page, scan, self.config, self.config.get("app", "app"),
                           self.label)
        if self.config.get("ignore_selectors"):
            scan = self._timed("mark ignored parts", mark_ignored, page, scan, self.config["ignore_selectors"])
        if self.config.get("check_derived_selectors", True):
            # Stable selectors for the elements with only fragile ones,
            # checked on the open page (stable_selectors.check_live).
            # The data-value rules are a word list (the config's "words"), not a setting of their own.
            from stable_selectors import check_live
            words = added_words(self.config)
            self._timed("check derived selectors", check_live, page, scan, rules=words.get("data_values") or None)
        return redact(scan)

    def _add_state(self, scan, depth, reached_by, path, left_page=False, screenshot=True):
        n = len(self.states) + 1
        sid = state_id(scan, ignore_query_params=self.ignore, volatile=self.volatile, words=self.words)
        files = PageFiles(self.out)
        files.make_dir(SCANS)
        self._timed("save scan", files.write, scan_name(n), json.dumps(scan, **SCAN_JSON))
        unseen = set()
        if self.config.get("measure_visibility", True):
            # What a person sees of each element, while the page is in this state.
            seen = self._timed("measure what a person sees", measure_visibility, self.page, scan)
            if seen:
                from element_visibility import HIDDEN, VISIBILITY_FILE
                files.write(in_scans(VISIBILITY_FILE.format(n=n)), json.dumps(
                    {"//": f"What a person sees of the elements of {n}.scan.json (element_visibility.py)",
                     "elements": seen}, ensure_ascii=False))
                if self.config.get("skip_unseen", True):
                    unseen = {key for key, facts in seen.items() if facts["class"] in HIDDEN}
        screenshot = screenshot and self._pictures_allowed()
        shot = files.path(shot_name(n, screenshot_suffix(self.config))) if screenshot else None
        try:
            if shot is not None:
                files.make_dir(SCREENSHOTS)
                self._timed("save screenshot", page_screenshot, self.page, self.config, path=str(shot))
        except Exception:
            shot = None
        state = {
            "state_id": sid, "n": n, "url": scan["meta"].get("url"), "title": scan["meta"].get("title"),
            "depth": depth, "reached_by": reached_by, "left_page": left_page,
            "scan": scan_name(n), "screenshot": shot_ref(shot.name) if shot else None,
            "path": path, "_scan": scan, "_unseen": unseen,
            "_quick": self._timed("check the state (quick)", quick_fingerprint, self.page),
        }
        self.states.append(state)
        self.by_id[sid] = state
        return state

    def _arrived(self, state):
        """
        Whether the page is in `state` now; sets self.current. The quick
        fingerprint confirms it (config "quick_state_check", default on);
        otherwise a full scan decides.
        """

        if self.config.get("quick_state_check", True) and state.get("_quick"):
            if self._timed("check the state (quick)", quick_fingerprint, self.page) == state["_quick"]:
                self.current = (state["state_id"], state["_scan"])
                return True
        scan = self.scan(self.page)
        sid = state_id(scan, ignore_query_params=self.ignore, volatile=self.volatile, words=self.words)
        if sid != state["state_id"] and self._near(state, scan):
            sid = state["state_id"]
        self.current = (sid, scan)
        return sid == state["state_id"]

    def _near(self, state, scan):
        """near_match: `scan` is `state` but for tiny elements coming or going (counted in near_matches)."""

        if not self.config.get("near_state_match", True) or not isinstance(state.get("_scan"), dict):
            return False
        if near_match(state["_scan"], scan, self.ignore, self.volatile, self.words):
            self.near_matches += 1
            return True
        return False

    def _snapshot(self, name):
        """A screenshot + the HTML of the page now, in errors/ (at most MAX_ERROR_SNAPSHOTS per page); nothing for
        an identity that takes no screenshots (_pictures_allowed)."""

        if self.page is None or self.snapshots >= MAX_ERROR_SNAPSHOTS or not self._pictures_allowed():
            return None
        try:
            files = PageFiles(self.out)
            page_screenshot(self.page, self.config, path=str(files.error_file(name, screenshot_suffix(self.config))),
                            timeout=5000)
            # Hidden inputs (a CSRF token), password and secret-named fields blanked; known secrets hidden.
            files.error_file(name, ".html").write_text(redact(secret_values.clean_html(self.page.content())),
                                                       encoding="utf-8")
            self.snapshots += 1
            return error_ref(name)
        except Exception:
            return None

    def _shared(self, action):
        """The action's shared-control identity (SHARED_REGIONS), or None."""

        target = action.get("target") or {}
        if "element" not in target or not self.config.get("shared_controls_once", True):
            return None
        return _shared_identity(action, target["element"])
