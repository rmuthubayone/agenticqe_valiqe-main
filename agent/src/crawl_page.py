"""PageCrawl: every state of one page, found by acting on it and rescanning (ARC-17: the navigating half is
crawl_navigate.py, the DOM-reading half crawl_read_dom.py)."""

import contextlib
import json
import time
from pathlib import Path
from urllib.parse import urljoin
from crawl_store import REPORT, STATES, TRANSITIONS, PageFiles
from page_identity import LANDED_PAGE, routes_setting, same_page
from page_names import added_words
from stable_selectors import data_rule_notes
from safe_files import file_lock, write_text as write_safely
from crawl_common import (_flatten, _progress, _slug, beyond_variants_share, DEPTH_LIMIT, limited_step, log,
                          PAGE_LIMITS, RestoreError, RUN, VALUE_VARIANT)
from crawl_compare import volatile_signatures
from crawl_downloads import FileDownload
from crawl_words import remember_words, words_of
from crawl_secrets import (MAX_SIGN_INS_PER_RUN, redact, secrets_available, session_expired, SESSION_MAX_HOURS,
                           SIGN_IN_LOCK_S, SIGNED_IN_WAIT_MS, use_credentials, write_session)
from crawl_perform import _action_label, _option, describe_action, SETTLE_DEFAULTS
from crawl_watch import MAX_GUARD_BLOCKED
from crawl_act import calibrate_noise
from crawl_run_state import (clean_page_scans, FRESH_SESSION_WAIT_MS, MAX_REPLAY_MISSES, new_run_state,
                             PARTIAL_WRITE_EVERY)
from crawl_dialogs import asked_questions
from crawl_frames import state_id
from crawl_signatures import (_jaccard, form_of, page_fingerprint, page_form, page_signature, page_structure,
                              signature_of, signature_parts, signature_parts_field)
from crawl_candidates import _action_identity, _opens, _prioritized, candidate_actions, paging_of, reveal_more
from crawl_identity import browser_storage, identity_config, run_login, session_file, signed_in
from crawl_journeys import stop_page_actions
from crawl_navigate import first_recorded_run, PageNavigation  # noqa: E402,F401
from crawl_read_dom import PageDomReading  # noqa: E402


class PageCrawl(PageNavigation, PageDomReading):
    """
    Crawls one page: every state reachable by acting on the page's own
    controls, breadth-first, within the limits. Writes into out_dir:
    states.json, transitions.json, scans/<n>.scan.json,
    screenshots/<n>.jpg (or .png), crawl_report.json.
    """

    def __init__(self, browser, config, page_config, out_dir, library_label=None, run_state=None, page_type=None):
        self.browser = browser
        self.page_type = page_type    # PageTypeJob (site mode): a look-alike page gets a light crawl
        self.signature = None
        self.signature_parts = signature_parts(config)    # what its signature's control kinds are made of
        self.structure = None         # page_structure of its first scan (the run summary's page-type flags)
        self.form = None              # page_form of its first scan: two different forms are not one type (NEW-90)
        self.scroll_rounds = None     # times the page grew when scrolled to its end on its first open (GAP-10)
        self.lazy_loading = None      # {"grows_on_scroll", "rounds"}: what that first open found
        self.paging = None            # paging_of its first scan: the list's other pages (GAP-10)
        self.show_more_selectors = set()   # controls that reveal more of a list (is_show_more)
        self.fingerprint = None       # page_fingerprint of its first state (a re-check compares it, ARC-21)
        self.previous_choice = None   # the page-type decision of an earlier pass (a page continued)
        self.type_name = None
        self.light = False
        self.run_state = run_state if run_state is not None else new_run_state()
        self.config = config
        self.page_config = page_config
        # Signed in as an identity (the page's, else the run's): its session,
        # its signed-in check, its own deny_actions.
        self.identity_name = page_config.get("identity", config.get("identity"))
        self.identity = identity_config(config, self.identity_name) if self.identity_name else None
        if self.identity and self.identity.get("deny_actions"):
            self.config = config = {**config, "deny_actions": list(dict.fromkeys(
                list(config.get("deny_actions") or []) + list(self.identity["deny_actions"])))}
        # '#' routes this run learned (learn_hash_routes) on an earlier page: its links to them are page links.
        learned = self.run_state.get("hash_routes")
        if learned and "_hash_routes" not in config and routes_setting(config) is None:
            self.config = config = {**config, "_hash_routes": learned}
        use_credentials(config)
        # The config's own words (paging, "Load more"), passed to what reads them; kept beside the crawl output.
        self.words = words_of(config)
        remember_words(Path(out_dir).parent, config)
        self.left_site = None        # GAP-62: the host the page's tab was on after its crawl, when not the site's
        self.blocked_off_site = []   # addresses of other sites this tab tried to load (GAP-43): refused, never loaded
        self.stop = bool(page_config.get("stop"))   # a journey's last checkpoint: nothing moves on
        self.same_as_direct = None   # a flow compared with its page opened directly (C4)
        self.out = Path(out_dir)
        # A page renamed after an earlier crawl (page_names.py) keeps its label.
        self.label = (library_label or page_config.get("label") or
                      f"{_slug(config.get('app'), 'app')}_{_slug(page_config.get('name'))}")
        self.inputs = config.get("inputs") or {}
        self.ignore = list(config.get("ignore_query_params") or []) + list(page_config.get("ignore_query_params") or [])
        # Page limits override the config's (a login flow may need more depth).
        self.limits = {**(config.get("limits") or {}), **(page_config.get("limits") or {})}
        self.first_visit = bool(page_config.get("first_visit"))
        self.dismiss = page_config.get("dismiss_popups", config.get("dismiss_popups", True)) and not self.first_visit
        # A page entry with "dismiss_popups": false keeps its popups: they
        # are crawled as states, from a fresh session each time. (Off in
        # the config only turns the popup handler off.)
        # A first visit ("first_visit": true) is the site as a new visitor
        # meets it: a fresh session, no pre_actions, its popups kept - the
        # ones the pre_actions' choice makes go away (a ship-to country
        # popup that shows until a country is chosen).
        self.keep_popups = page_config.get("dismiss_popups") is False or self.first_visit
        # A flow whose steps start in a popup (a link found while popups were
        # kept: the ship-to country popup's links) keeps them until its reach
        # steps are done, then closes them and is crawled as any other page.
        self.reach_with_popups = bool(page_config.get("reach_with_popups"))
        # A journey's checkpoint starts each open in a new session of its own,
        # as the person recording it did: the application keeps a cart or a
        # checkout per session, and what an earlier crawl of another
        # checkpoint did there (an email entered) would change the journey.
        self.own_session = self.keep_popups or self.reach_with_popups or bool(page_config.get("journey"))
        # A recorded journey's checkpoint runs its steps once (they may add to a bag, sign up, move a wizard
        # on); later opens start from the session and URL they left (_open_reached, SEC-87).
        self.reach_once = bool((page_config.get("journey") or {}).get("recorded")) and bool(page_config.get("reach"))
        self.reached = None
        # Its steps are a recording's, not the author's: they send their calls on their first run in a crawl only;
        # a retry in a new browser, a later round or another open replays them with writes blocked (SEC-87).
        self.recorded_replay = False
        self.recorded_notes = []          # for the build report: what stopped the steps from sending (SEC-87)
        self.runs_folder = self.out       # whose crawl's recorded_runs.json notes that run (a re-check: the page's)
        self.options = {k: v for k, v in self.limits.items() if k in SETTLE_DEFAULTS}
        # Exploring is read-only: an action's calls that may change data are
        # not sent, unless the config (or this page) sets "allow_write_requests".
        # Login, pre_actions and journey steps are the config's own: not blocked.
        self.allow_writes = bool(page_config.get("allow_write_requests", config.get("allow_write_requests", False)))
        # The whole browser context blocks them too, outside the author's steps (WriteGuard, SEC-68).
        self.write_guard = None
        self.writes_blocked = 0          # calls it refused in earlier contexts of this page
        self.writes_blocked_calls = []
        self.states = []          # state records (see _add_state)
        self.by_id = {}
        self.transitions = []
        self.skipped = {}
        self.limits_hit = []
        self.noise = frozenset()
        self.volatile = frozenset()
        self.context = None
        self.page = None
        self.current = None       # (state_id, scan) the page is in now, or None when unknown
        self.popups = []          # popups closed on page open (first open of each kind)
        self.popups_on_actions = []   # popups closed on top of an action's target
        self.acting = None            # the action being done (a popup capture says which it covered)
        self.popups_in_scan = {}  # id(scan) -> popups on the page when it was scanned
        self.popup_focus = {}     # id(scan) -> keys in the popup in front (kept popups; a dialog an action opened)
        self.questions = set()    # words of the questions found to ask a denied action (add_dialog_questions)
        self.near_matches = 0    # states reached again that differed only by tiny elements (near_match)
        self.timing = {}          # step -> seconds spent in it (its own time, without nested steps)
        self.undo = None          # {"from", "to", "action"}: how to undo the last action
        self.error_snapshot = None
        self.snapshots = 0        # error snapshots saved
        self.landed_url = None    # where the first open of the page ended up (a redirect shows here)
        self.path_links = {}      # link URL -> steps from the entry URL that reach it (site mode flows)
        self.path_authors = {}    # link URL -> how many of those steps come first from the author (SEC-84)
        self.downloads = {}       # link -> download_record: files this page offers (GAP-13)
        self.download = None      # the page's URL answered with a file: its download_record (no page)
        self._timer = []          # [step, started] of the steps running now
        # Coverage: what was gone through, what a limit left (crawl_report "coverage").
        self.explored = set()     # state ids whose actions were all gone through
        self.done_in = {}         # state id -> identities of the actions done / recorded there
        self.performed_in = {}    # state id -> actions performed there in this pass (max_actions_per_state)
        self.idle_clicks = None   # click identity -> state id: tried there, nothing new (_idle_click; NEW-101)
        self.not_tried = []       # [{"state", "action", "why"}]: actions a limit stopped
        self.opened_shared = {}   # state id -> the shared control that opened it (tried elsewhere only once explored)
        self.passes = 1           # crawls of this page so far (a later run continues one with gaps)
        self.replay_misses = {}   # state id -> replays that reached another state
        self.unreplayable = []    # n of states given up on: they do not replay the same way
        self.steps_broken = {}    # state_id -> the last restore step that could not run
        self.left_unreplayable = 0   # actions not tried in them
        self.fresh_sessions = []  # why the browser session was started afresh (blocked: 403 / 429)
        self.signed_in_again = []  # why the identity signed in again during this crawl (session ran out)
        self.page_language = None   # the lang attribute of the page's first scan
        self.closed_shadow_roots = 0   # most closed shadow roots a state had (their content cannot be read)
        self.opened_tabs = []     # [{"url", "from_state", "action"}]: same-site tabs an action opened (crawled in site mode)
        self.states_before = 0    # states of earlier passes (this pass has its own max_states_per_page)
        # NEW-93: value-only variants of a form and states at the depth limit use at most this share of
        # max_states_per_page (config "value_variants_share", crawl_configs/defaults.json; none: they count as any).
        self.variants_share = self._share(config.get("value_variants_share"))
        self.minor_states = 0     # such states added this pass (_outside_budget)
        self.pass_log = []        # the earlier passes' entries (crawl_report "pass_log")
        self.started_at = None    # wall-clock start of this pass
        self.work_before = None   # states not gone through + actions not tried when this pass started
        self.transitions_before = 0

    def _limit(self, name):
        return int(self.limits.get(name, PAGE_LIMITS[name]))

    @staticmethod
    def _share(value):
        """The config's value_variants_share as a number from 0 to 1, or None when the config has none."""

        if value is None:
            return None
        try:
            share = float(value)
        except (TypeError, ValueError):
            share = -1.0
        if not 0 <= share <= 1:
            raise ValueError(f"value_variants_share must be a number from 0 to 1, not {value!r}")
        return share

    def _shape(self, state):
        """The id of the state without the values entered in its form fields (state_id values=False)."""

        if "_shape" not in state:
            state["_shape"] = state_id(state.get("_scan") or {}, ignore_query_params=self.ignore,
                                       volatile=self.volatile, words=self.words, values=False)
        return state["_shape"]

    def _variants_allowed(self):
        """How many value-only variants and states at the depth limit count against this pass's state limit."""

        return int(self.variants_share * self._limit("max_states_per_page"))

    def _outside_budget(self, state):
        """
        NEW-93: a new state that is a value-only variant (it differs from another state of the page only in the
        values entered in the same form) or is at the depth limit (none of its actions is tried) uses the page's
        state budget only up to its share (_variants_allowed); one beyond the share is recorded, marked
        state["budget"], counts against no limit and is not gone through (beyond_variants_share), so the page's
        shallow actions are tried first. The page's actions stay bounded as before: only counted states are gone
        through, each with at most max_actions_per_state actions. Another step of a form (other fields), and any other state, count as before. Returns True for a
        state beyond the share.
        """

        if self.variants_share is None:
            return False
        kind = (DEPTH_LIMIT if state.get("depth", 0) >= self._limit("max_depth") else
                VALUE_VARIANT if any(other is not state and self._shape(other) == self._shape(state)
                                     for other in self.states) else None)
        if kind is None:
            return False
        self.minor_states += 1
        beyond = self.minor_states > self._variants_allowed()
        state["budget"] = {"kind": kind, "counted": not beyond}
        return beyond

    def _states_counted(self):
        """This pass's states counted against max_states_per_page: those beyond the variants' share are not."""

        added = len(self.states) - self.states_before
        if self.variants_share is None:
            return added
        return added - max(0, self.minor_states - self._variants_allowed())

    def _timed(self, step, function, *args, **kwargs):
        """Calls function, adding its time to self.timing[step] (nested steps count for themselves)."""

        now = time.monotonic()
        if self._timer:
            parent = self._timer[-1]
            self.timing[parent[0]] = self.timing.get(parent[0], 0.0) + now - parent[1]
        self._timer.append([step, now])
        try:
            return function(*args, **kwargs)
        finally:
            now = time.monotonic()
            name, started = self._timer.pop()
            self.timing[name] = self.timing.get(name, 0.0) + now - started
            if self._timer:
                self._timer[-1][1] = now

    # -------------------------------------------------------- browser

    def _author_reach(self):
        """
        How many of the page's reach steps the config's author wrote (they run as written; the others replay
        explored actions with writes blocked, SEC-84): a site-mode flow's count came with it ("author_steps",
        none when it did not); any other page's reach is the author's (config pages, journeys).
        """

        reach = self.page_config.get("reach") or []
        if self.recorded_replay:
            return 0
        count = self.page_config.get("author_steps")
        if count is None:
            count = 0 if self.page_config.get("target") else len(reach)
        return max(0, min(int(count), len(reach)))

    def _guard_report(self):
        """{"writes_blocked_outside_actions": {"count", "calls"}} when the WriteGuard refused any, else {}."""

        guard = self.write_guard
        count = self.writes_blocked + (guard.count if guard else 0)
        if not count:
            return {}
        calls = (self.writes_blocked_calls + (guard.blocked if guard else []))[:MAX_GUARD_BLOCKED]
        return {"writes_blocked_outside_actions": {"count": count, "calls": calls}}

    def _author_steps(self):
        """The block in which the config author's own steps send their page's calls (WriteGuard.opened)."""

        if self.write_guard is None:
            return contextlib.nullcontext()
        return self.write_guard.opened(self.page)

    def _fresh_session(self, why):
        """A new browser context without the run's saved session (the identity's, when signed in)."""

        _progress(f"  {why}: starting a fresh browser session")
        self.fresh_sessions.append(why)
        self._save_session(None)
        base = self._identity_session()
        self._timed("new browser context", self._new_context, base)
        self._timed("wait: fresh session", self.page.wait_for_timeout, FRESH_SESSION_WAIT_MS)
        return base

    def _saved_session(self):
        """The run's session after the pre_actions (per identity), or None."""

        if self.identity is None:
            return self.run_state.get("session")
        self._adopt_renewed_session()     # a copy made before another page signed in anew is dropped (BUG-93)
        return (self.run_state.get("identity_sessions") or {}).get(self.identity_name)

    def _save_session(self, storage):
        if self.identity is None:
            self.run_state["session"] = storage
        else:
            self.run_state.setdefault("identity_sessions", {})[self.identity_name] = storage

    def _session_stamp(self):
        """The identity's session file's time (ns), 0 when there is none."""

        try:
            return session_file(self.config, self.identity_name).stat().st_mtime_ns
        except OSError:
            return 0

    def _adopt_renewed_session(self):
        """
        True when another page or worker of the run signed the identity in
        anew since this run's copies were taken (its session file is newer):
        that session replaces them, so this page does not sign in again with
        the old one (BUG-93). Not a session that cannot be used.
        """

        if self.identity is None:
            return False
        seen = (self.run_state.get("session_stamps") or {}).get(self.identity_name)
        stamp = self._session_stamp()
        if seen is None or stamp <= seen:
            return False
        path = session_file(self.config, self.identity_name)
        try:
            storage = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if session_expired(storage, stamp / 1e9, self.identity.get("session_max_hours", SESSION_MAX_HOURS)):
            return False
        self.run_state.setdefault("signed_in", {})[self.identity_name] = storage
        (self.run_state.get("identity_sessions") or {}).pop(self.identity_name, None)
        self.run_state.setdefault("session_stamps", {})[self.identity_name] = stamp
        _progress(f"  the session of {self.identity_name} another page signed in anew is used")
        return True

    def _count_sign_in(self):
        """
        Counts a sign-in of the identity in this run (all workers: a file next
        to its session file); at the cap (identity "max_sign_ins_per_run",
        MAX_SIGN_INS_PER_RUN) RestoreError: the run signs in no more (BUG-93).
        """

        cap = int(self.identity.get("max_sign_ins_per_run", MAX_SIGN_INS_PER_RUN))
        path = session_file(self.config, self.identity_name).with_suffix(".sign_ins")
        run = self.run_state.get("run") or ""
        try:
            counted = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            counted = {}
        count = int(counted.get("count") or 0) if counted.get("run") == run else 0
        if count >= cap:
            raise RestoreError(
                f"signed in as {self.identity_name} {count} time{'' if count == 1 else 's'} in this run and the "
                f"session ended again: no more sign-ins (another user of this identity, or a short session "
                f"timeout) - check who else uses it, or raise max_sign_ins_per_run")
        write_safely(path, json.dumps({"run": run, "count": count + 1}))

    def _identity_session(self):
        """The identity's signed-in session (the run's copy, else its session file), or None."""

        if self.identity is None:
            return None
        self._adopt_renewed_session()
        signed = (self.run_state.get("signed_in") or {}).get(self.identity_name)
        if signed is not None:
            return signed
        path = session_file(self.config, self.identity_name)
        # The file these copies come from: a newer one is another page's sign-in (_adopt_renewed_session).
        self.run_state.setdefault("session_stamps", {})[self.identity_name] = self._session_stamp()
        if not path.exists():
            return None
        try:
            storage = json.loads(path.read_text(encoding="utf-8"))
            stamp = path.stat().st_mtime
        except (OSError, ValueError):
            _progress(f"  saved session of {self.identity_name} not readable: used as no session")
            return None
        why = session_expired(storage, stamp,
                              self.identity.get("session_max_hours", SESSION_MAX_HOURS))
        if why:
            # Not used: the page opens signed out and signs in again (_signed_in), or says to.
            _progress(f"  saved session of {self.identity_name} not used: {why}")
            return None
        return storage

    def _signed_out_page(self, url):
        """Whether the page shows the identity's sign-in page (its login_url) where `url`, another page, was asked."""

        login = self.identity.get("login_url")
        return bool(login) and not same_page(url, login, LANDED_PAGE) and same_page(self.page.url, login, LANDED_PAGE)

    def _signed_in(self, clean, relogged, signed_out=None):
        """
        True when the page shows the identity's signed-in check (and neither
        the sign-in page nor HTTP 401, `signed_out`, where the page was). Else,
        once, the login steps sign in again (the session file is saved anew)
        and False is returned: the page is opened again from that session. A
        session that cannot be renewed fails the page - never a loop.
        """

        identity = self.identity
        if not signed_out and self._signed_out_page(self.page_config.get("url") or self.config["start_url"]):
            signed_out = "the sign-in page showed"
        if not signed_out and signed_in(self.page, identity.get("signed_in"),
                                        int(identity.get("signed_in_wait_ms", SIGNED_IN_WAIT_MS))):
            return True
        if relogged:
            raise RestoreError(f"signed in as {self.identity_name}: not any more ("
                               f"{signed_out or 'session expired or never saved'}) - "
                               f"run crawler.py --config <config> --sign-in {self.identity_name}")
        self._sign_in_again(signed_out)
        return False

    def _sign_in_again(self, signed_out=None):
        """
        The identity signed in again with its login steps on this page (the
        session file saved anew), or the session another page of the run
        signed in anew taken (BUG-93): the caller opens the page again from
        it. A session that cannot be renewed raises RestoreError.
        """

        identity = self.identity
        expired = (f"signed in as {self.identity_name}: not any more ("
                   f"{signed_out or 'session expired or never saved'})")
        if not identity.get("login") or not secrets_available(identity.get("login")):
            raise RestoreError(f"{expired} - run crawler.py --config <config> --sign-in {self.identity_name}")
        path = session_file(self.config, self.identity_name)
        # One sign-in of an identity at a time across the run's workers (BUG-93): a page that waited while
        # another signed in uses that session instead of signing in once more.
        with self._sign_in_lock(path, expired):
            if self._adopt_renewed_session():
                return
            self._count_sign_in()
            _progress(f"  {expired}: signing in again")
            with self._author_steps():
                run_login(self.page, self.config, identity, self.options)
            if not signed_in(self.page, identity.get("signed_in"), SIGNED_IN_WAIT_MS * 2):
                raise RestoreError(f"{expired} and the login steps did not sign in - "
                                   f"run crawler.py --config <config> --sign-in {self.identity_name}")
            storage = browser_storage(self.context)
            self.run_state.setdefault("signed_in", {})[self.identity_name] = storage
            (self.run_state.get("identity_sessions") or {}).pop(self.identity_name, None)
            write_session(path, storage)
            self.run_state.setdefault("session_stamps", {})[self.identity_name] = self._session_stamp()
        self.signed_in_again.append(signed_out or "signed-in check not shown")

    @contextlib.contextmanager
    def _sign_in_lock(self, path, expired):
        """The sign-in lock of `path`; one held by another page past SIGN_IN_LOCK_S is a plain RestoreError (the
        page fails with a reason), not a TimeoutError escaping the page's crawl (NEW-12)."""

        held = contextlib.ExitStack()
        try:
            held.enter_context(file_lock(path, timeout=SIGN_IN_LOCK_S))
        except TimeoutError:
            raise RestoreError(f"{expired}: another page held the sign-in for {SIGN_IN_LOCK_S} s - "
                               f"run crawler.py --config <config> --sign-in {self.identity_name}") from None
        with held:
            yield

    def _signed_out_after_action(self, state, statuses):
        """
        Why the identity's session ended while an action ran (GAP-76), or
        None: the sign-in page shows where the state's page was, the page
        answered HTTP 401 (statuses: the main frame's page loads during the
        action), or the identity's signed-in check (its text, selector or
        cookie: a URL check names one page only) does not show within its
        wait. Not signed in (no identity): None.
        """

        if self.identity is None:
            return None
        try:
            if self._signed_out_page(state["url"]):
                return "the sign-in page showed after an action"
            if 401 in statuses:
                return "HTTP 401 after an action"
            check = {k: v for k, v in (self.identity.get("signed_in") or {}).items() if k != "url"}
            if (check and not signed_in(self.page, check, int(self.identity.get("signed_in_wait_ms",
                                                                                 SIGNED_IN_WAIT_MS)))
                    and self._session_gone()):
                return "the signed-in check not shown after an action"
        except Exception:
            return None       # a page that closed: the next restore opens it again
        return None

    def _session_gone(self):
        """
        Whether the server no longer takes the session: the page's address,
        asked with this browser's cookies (a read, no redirect followed),
        answers HTTP 401 or sends to the sign-in page. A signed-in check that
        some pages do not show is not a sign-out by itself.
        """

        url = self.page_config.get("url") or self.config["start_url"]
        response = self.context.request.get(url, max_redirects=0,
                                            timeout=_option(self.options, "action_timeout_ms"))
        if response.status == 401:
            return True
        login = self.identity.get("login_url")
        where = response.headers.get("location")
        return bool(300 <= response.status < 400 and login and where
                    and same_page(urljoin(url, where), login, LANDED_PAGE))


    # -------------------------------------------------------- states


    # -------------------------------------------------------- loop

    def run(self):
        started = time.monotonic()
        self.started_at = time.time()
        deadline = started + self._limit("max_minutes_per_page") * 60
        error = None

        def elapsed():
            return f"{time.monotonic() - started:.0f}s"

        try:
          if self.page_config.get("_continue"):
            queue = self._continue_previous()
            acting = True
            _progress(f"  pass {self.passes}: continuing {len(queue)} states not gone through "
                      f"({len(self.states)} states, {len(self.transitions)} transitions so far)")
          else:
              _progress(f"  opening the page (twice, to learn what changes on its own) ...")
              self.open_entry()
              first = self.scan(self.page)
              if not first.get("elements"):
                  raise RuntimeError(f"the page is empty (title {first['meta'].get('title')!r}): "
                                     "an error page or nothing loaded")
              self._learn_routes(first)
              self.signature = page_signature(first, self.signature_parts, self.words)
              self.structure = page_structure(first, self.words)
              self.form = page_form(first, self.words)
              self.paging = paging_of(first, self.page.url, self.words)
              if self.page_type is not None:
                  full, self.type_name = self._timed("wait: types of earlier pages", self.page_type.decide,
                                                     self.signature, self.label, self.structure, self.form)
                  self.light = not full
              if self.page_config.get("compare_to") is not None:
                  # A flow to a page also opened directly: crawled fully only
                  # when the steps make it another page (a full cart, not the
                  # empty one).
                  alike = _jaccard(set(self.signature), set(self.page_config["compare_to"])) \
                      >= float(self.page_config.get("flow_similarity", 0.7))
                  self.same_as_direct, self.light = alike, alike
                  if alike:
                      self.type_name = self.type_name or "same as the page opened directly"
              scan_only = bool(self.page_config.get("scan_only"))
              if scan_only:
                  # Asked for the page's scan only (crawl_url --scan-only): one
                  # state, with its screenshot, no actions.
                  self.light = True
                  self.type_name = self.type_name or self.page_config.get("page_type")
              if self.light:
                  # A page like ones crawled fully already: its scan and links
                  # only (no screenshot unless site.page_types.light_screenshots).
                  types = (self.config.get("site") or {}).get("page_types") or {}
                  root = self._add_state(first, depth=0, reached_by=None, path=[],
                                         screenshot=scan_only or bool(types.get("light_screenshots", False)))
                  self.current = (root["state_id"], first)
                  self.fingerprint = page_fingerprint(first, self.volatile, self.words)
                  if scan_only:
                      self.limits_hit.append("scan only (asked)")
                      _progress("  scan only (asked)")
                  else:
                      self.limits_hit.append(f"similar page (type {self.type_name}): scan and links only")
                      _progress(f"  a page like {self.type_name}: scan and links only")
                  acting = False
              else:
                  # A second load shows what changes between loads (ads, recommendations).
                  self.open_entry()
                  second = self.scan(self.page)
                  self.volatile = volatile_signatures(first, second)
                  first = second
                  root = self._add_state(first, depth=0, reached_by=None, path=[])
                  self.fingerprint = page_fingerprint(first, self.volatile, self.words)
                  self.noise = self._timed("learn what changes on its own", calibrate_noise, self.page, first, self.scan)
                  self.current = (root["state_id"], first)
                  _progress(f"  ready after {elapsed()}: {len(first.get('elements', []))} elements, "
                            f"{len(self.volatile)} changing on their own; time limit "
                            f"{self._limit('max_minutes_per_page')} min")
                  acting = True   # False once the page's time or state limit is reached
              queue = [root]
          performed = 0
          stop = None   # why acting stopped: "max_minutes_per_page" / "max_states_per_page"

          # The states are gone through in queue order; a state an action
          # opened (a search box, a menu, a dialog) is gone through right
          # away, then the state it came from carries on. Once a limit stops
          # the actions, the rest of the queue is still listed: its links are
          # recorded and its actions noted as not tried (coverage).
          while queue:
                self._refuse_off_site()
                state = queue.pop(0)
                sid = state["state_id"]
                if sid in self.explored:
                    continue
                first_visit = sid not in self.done_in
                done = self.done_in.setdefault(sid, set())
                candidates = _prioritized(self._timed(
                    "list the actions to try", candidate_actions, state["_scan"], self.config, state["url"],
                    self.volatile, self._limit("sample_repeated"), self.popup_focus.get(id(state["_scan"])),
                    state.get("_unseen")))
                candidates = self._show_more_bounded(candidates, state)
                if self.stop:
                    candidates = stop_page_actions(candidates)
                to_act = sum(1 for action, decision in candidates if decision == "act"
                             and _action_identity(describe_action(action, self.inputs)) not in done
                             and self.run_state["tried"].get(self._shared(action), self.label) == self.label)
                planned = min(to_act, self._limit("max_actions_per_state") - self.performed_in.get(sid, 0))
                if acting:
                    links = sum(1 for _, decision in candidates if decision == "link")
                    _progress(f"  state {state['n']} (depth {state['depth']}): trying {planned} of {to_act} actions, "
                              f"{links} links recorded, {len(candidates) - to_act - links} skipped"
                              if first_visit else f"  back to state {state['n']}: {to_act} actions left")
                not_tried_before = len(self.not_tried)
                interrupted = False

                for action, decision in candidates:
                    described = describe_action(action, self.inputs)
                    identity = _action_identity(described)
                    if identity in done:
                        continue
                    if decision != "act":
                        # Links and skips cost nothing: always recorded, so
                        # site mode sees every link even when a limit below
                        # stops the actions.
                        self._record_not_performed(state, action, decision)
                        done.add(identity)
                        continue
                    if acting and time.monotonic() > deadline:
                        self.limits_hit.append("max_minutes_per_page")
                        acting, stop = False, "max_minutes_per_page"
                        _progress(f"  time limit reached after {elapsed()}: no more actions on this page")
                    if not acting:
                        self.not_tried.append({"state": state["n"], "action": described, "why": stop})
                        continue
                    shared = self._shared(action)
                    if shared and self.run_state["tried"].get(shared, self.label) != self.label:
                        self._record_not_performed(state, action,
                                                   f"skip:shared (tried on {self.run_state['tried'][shared]})")
                        done.add(identity)
                        continue
                    idle = self._idle_click(sid, action, described)
                    if idle:
                        self._record_not_performed(state, action, idle)
                        done.add(identity)
                        continue
                    if self.performed_in.get(sid, 0) >= self._limit("max_actions_per_state"):
                        self.limits_hit.append(f"max_actions_per_state in state {state['n']}")
                        self.not_tried.append({"state": state["n"], "action": described, "why": "max_actions_per_state"})
                        continue
                    if self.replay_misses.get(sid, 0) >= MAX_REPLAY_MISSES and (
                            self.current is None or self.current[0] != sid):
                        # Its recorded steps reach another state each time:
                        # the rest of its actions are left (and said so).
                        if state["n"] not in self.unreplayable:
                            self.unreplayable.append(state["n"])
                            _progress(f"  state {state['n']} cannot be reached again ({self.replay_misses[sid]} restores "
                                      f"failed, last: {self.steps_broken[sid]}): its other actions are left"
                                      if sid in self.steps_broken else
                                      f"  state {state['n']} does not replay the same way "
                                      f"({self.replay_misses[sid]} replays reached another state): its other actions are left"
                                      if state.get("path") else
                                      f"  state {state['n']} is the page as it opened once (opened again, it is another "
                                      f"state): its other actions are left")
                        self.left_unreplayable += 1
                        done.add(identity)
                        continue
                    self.performed_in[sid] = self.performed_in.get(sid, 0) + 1
                    action_started = time.monotonic()
                    new_state = self._try(state, action)
                    last = self.transitions[-1]
                    done.add(identity)
                    self._note_click(last, new_state is not None)
                    if last.get("not_actionable"):
                        self.performed_in[sid] -= 1   # a ~1 s check, not one of the state's actions
                    if shared and not (last.get("reason") or "").startswith("restore"):
                        # Failed ones too: a hidden header control fails on every page.
                        self.run_state["tried"].setdefault(shared, self.label)
                    performed += 1
                    if performed % PARTIAL_WRITE_EVERY == 0:
                        self._write(started, "unfinished (partial write)", quiet=True)
                    outcome = f"NEW state {new_state['n']}" if new_state else (
                        f"state {self.by_id[last['to_state']]['n']}" if last.get("to_state") in self.by_id else "")
                    reason = f" ({last['reason'][:80]})" if last.get("reason") else ""
                    _progress(f"    [{self.performed_in[sid]}/{planned}] {_action_label(action, self.inputs)} -> "
                              f"{last['status']}{reason} {outcome}  restore {last.get('restore', '-')}, "
                              f"{time.monotonic() - action_started:.1f}s  (page {elapsed()})")
                    beyond = bool(new_state) and self._outside_budget(new_state)
                    if beyond:
                        if beyond_variants_share(new_state) and "value_variants_share" not in self.limits_hit:
                            self.limits_hit.append("value_variants_share")     # states left by the share
                        _progress(f"  state {new_state['n']} ({new_state['budget']['kind']}) is beyond the share of "
                                  f"such states ({self._variants_allowed()}): recorded, not counted, not gone through")
                    elif new_state and self._states_counted() >= self._limit("max_states_per_page"):
                        self.limits_hit.append("max_states_per_page")
                        acting, stop = False, "max_states_per_page"
                        _progress(f"  state limit reached ({self._states_counted()} states counted this pass, "
                                  f"{len(self.states)} in all): no more actions on this page")
                    elif new_state and not new_state["left_page"] and new_state["depth"] < self._limit("max_depth"):
                        if _opens(action, last):
                            # What it opened now, then the rest of this state.
                            if shared:
                                self.opened_shared[new_state["state_id"]] = shared
                            queue[:0] = [new_state, state]
                            interrupted = True
                            break
                        queue.append(new_state)
                if not interrupted and len(self.not_tried) == not_tried_before:
                    self.explored.add(sid)
          self._refuse_off_site()      # a redirect that came while the actions ran
          self._check_left_site()      # and one that came after them
        except FileDownload as exc:
            self.download = exc.info
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
            self.error_snapshot = self._snapshot("page-error")
            if self.page_type is not None and self.signature is None:
                self.page_type.decide(None, self.label)   # later pages need not wait for this one
        except KeyboardInterrupt:
            self._write(started, "interrupted", quiet=True)
            raise
        finally:
            if self.context is not None:
                try:
                    self.context.close()
                except Exception:
                    pass

        # A shared control (a header search) whose opened state was not gone
        # through: another page tries it again.
        for opened, shared in self.opened_shared.items():
            if opened not in self.explored and self.run_state["tried"].get(shared) == self.label:
                del self.run_state["tried"][shared]
        if self.download is not None:
            # Its URL is a file (GAP-13): no page folder; the site run records it on the page linking to it.
            if self.page_type is not None and self.signature is None:
                self.page_type.decide(None, self.label)
            log(f"  a file, not a page: {self.download['file_name']} ({self.download['type']}, "
                f"{self.download['size'] if self.download['size'] is not None else '?'} bytes)")
            return {"page": self.page_config.get("name"), "label": self.label,
                    "entry_url": self.page_config.get("url") or self.config.get("start_url"),
                    "finished": False, "error": None, "download": self.download, "states": 0, "transitions": 0,
                    "duration_s": round(time.monotonic() - started, 1)}
        return self._write(started, error)

    @staticmethod
    def _click_key(described):
        if described.get("type") != "click" or not described.get("selector"):
            return None
        return described.get("selector"), described.get("name"), json.dumps(described.get("frame"))

    def _note_click(self, transition, added):
        """Notes what a click did for _idle_click: in which state it was tried and found nothing new (it stayed
        in that very state), or that it once led anywhere else (a new state, another known state, a page)."""

        if self.idle_clicks is None:
            self._idle_clicks_so_far()
        key = self._click_key(transition.get("action") or {})
        if key is None or key in self.idle_clicks and self.idle_clicks[key] is None:
            return
        if transition.get("status") not in ("ok", "no_change"):
            return                              # failed: judged by a later try
        moved = transition.get("to_state") != transition.get("from_state")
        if added or moved or (transition.get("effects") or {}).get("left_page"):
            self.idle_clicks[key] = None       # it leads somewhere: tried in every state
        else:
            self.idle_clicks.setdefault(key, transition.get("from_state"))

    def _idle_clicks_so_far(self):
        """idle_clicks from the transitions of the page's earlier passes (a page continued)."""

        self.idle_clicks = {}
        reached = {s.get("reached_by") for s in self.states}
        for transition in self.transitions:
            if transition.get("status") in ("ok", "no_change", "failed"):
                self._note_click(transition, transition.get("id") in reached)

    def _idle_click(self, sid, action, described):
        """
        The skip decision for a click on a control outside a form that was
        tried in another state of this page and left it as it was (NEW-101:
        a theme switch, a refresh, a column sort or a Revert, clicked again in
        every state, adds no state - a third of a crawl's actions): not repeated
        in this state. A click in a form, a field, a choice, and a click that
        added a state anywhere on the page are tried in every state. Off with
        the config's "repeat_idle_clicks": true.
        """

        key = self._click_key(described)
        if key is None or self.config.get("repeat_idle_clicks") is True:
            return None
        if _flatten((action.get("target") or {}).get("element") or {}).get("form"):
            return None
        if self.idle_clicks is None:
            self._idle_clicks_so_far()
        tried = self.idle_clicks.get(key)
        if tried is None or tried == sid:
            return None
        return f"skip:tried before, nothing new (state {self.by_id[tried]['n'] if tried in self.by_id else '?'})"

    def _continue_previous(self):
        """
        A later run continues a page whose earlier crawl left gaps: its
        states, scans and transitions are read back, the actions already
        done are not done again, and the states not gone through are
        queued (this pass has its own time, state and per-state action
        limits: the states read back do not count against
        max_states_per_page).
        """

        report = PageFiles(self.out).load(REPORT)
        states = PageFiles(self.out).load(STATES)
        self.transitions = PageFiles(self.out).load(TRANSITIONS)
        self.noise = frozenset(report.get("noise_keys") or [])
        self.volatile = frozenset(report.get("volatile_signatures") or [])
        self.type_name = report.get("page_type")
        # Made with the parts of this run's config (a config whose site.page_types.signature changed since:
        # made again from the first state's scan).
        self.signature = signature_of(self.out, report, self.signature_parts, states, self.words)
        self.structure, self.previous_choice = report.get("page_structure"), report.get("page_type_choice")
        self.form = form_of(self.out, report, states, self.words)
        self.paging, self.lazy_loading = report.get("paging"), report.get("lazy_loading")
        self.fingerprint = report.get("page_fingerprint")
        self.popups = list(report.get("popups_closed") or [])
        self.popups_on_actions = list(report.get("popups_closed_on_actions") or [])
        self.skipped = dict(report.get("skipped") or {})
        self.landed_url = report.get("redirected_to") or report.get("entry_url")
        self.path_links = {link["target"]: link["reach"] for link in report.get("path_links") or []}
        # An older report has no count: none of its steps is taken for the author's.
        self.path_authors = {link["target"]: 0 if self.reach_once else int(link.get("author_steps") or 0)
                             for link in report.get("path_links") or []}
        self.downloads = {d["link"]: d for d in report.get("downloads") or [] if isinstance(d, dict) and d.get("link")}
        self.passes = int(report.get("passes") or 1) + 1
        self.pass_log = list(report.get("pass_log") or [])[-(MAX_PASS_LOG - 1):]
        self.work_before = work_left(report.get("coverage"))
        self.transitions_before = len(self.transitions)
        explored = set((report.get("coverage") or {}).get("states_explored") or [])
        for state in states:
            state["_scan"] = PageFiles(self.out).load(state["scan"])
            state["_quick"] = None   # checked by a full scan
            self.questions |= asked_questions(state["_scan"])
            self.states.append(state)
            self.by_id[state["state_id"]] = state
            if state["n"] in explored:
                self.explored.add(state["state_id"])
        self.states_before = len(self.states)
        for transition in self.transitions:
            self.done_in.setdefault(transition.get("from_state"), set()).add(
                _action_identity(transition.get("action") or {}))
        return [state for state in self.states if state["state_id"] not in self.explored
                and not state.get("left_page") and state.get("depth", 0) < self._limit("max_depth")
                and not beyond_variants_share(state)]

    def _coverage(self):
        """What the crawl of this page went through and what a limit left (crawl_report "coverage")."""

        if self.light:
            return {"complete": True, "scan_only": True, "states_explored": [], "states_not_explored": [],
                    "actions_not_tried": 0, "not_tried": [], "why": {}}
        max_depth = self._limit("max_depth")
        open_states = [s["n"] for s in self.states if s["state_id"] not in self.explored
                       and not s.get("left_page") and s.get("depth", 0) < max_depth and not beyond_variants_share(s)]
        why = {}
        for item in self.not_tried:
            why[item["why"]] = why.get(item["why"], 0) + 1
        return {
            "complete": not open_states and not self.not_tried,
            "states_explored": sorted(s["n"] for s in self.states if s["state_id"] in self.explored),
            "states_not_explored": open_states,
            "states_beyond_max_depth": sum(1 for s in self.states if s.get("depth", 0) >= max_depth
                                           and not s.get("left_page")),
            # NEW-93: value-only variants and states at the depth limit beyond value_variants_share (not counted).
            "states_beyond_variants_share": sum(1 for s in self.states
                                                if (s.get("budget") or {}).get("counted") is False),
            "actions_not_tried": len(self.not_tried),
            "why": why,
            "not_tried": self.not_tried[:100],
            # Given up on: replays reach another state (S4); not gaps a rerun can fill.
            "states_not_replayable": list(self.unreplayable),
            "actions_left_unreplayable": self.left_unreplayable,
        }

    def _pictures_allowed(self):
        """Whether this crawl may keep pictures of the page: not for an identity with "screenshots": false (a
        signed-in account's screens), whose page HTML is not kept either. Every screenshot of a crawl asks (SEC-90)."""

        return not (self.identity is not None and self.identity.get("screenshots") is False)

    def _timing_report(self, started, quiet=False):
        """Seconds per step, largest first; 'other' is bookkeeping between steps."""

        total = time.monotonic() - started
        steps = sorted(self.timing.items(), key=lambda item: -item[1])
        report = {step: round(seconds, 1) for step, seconds in steps}
        report["other"] = round(max(0.0, total - sum(self.timing.values())), 1)
        if RUN.verbose and not quiet:
            _progress("  time per step:")
            for step, seconds in report.items():
                if seconds >= 0.1:
                    _progress(f"    {seconds:7.1f}s {100 * seconds / max(total, 0.001):5.1f}%  {step}")
        return report

    def _finish_step(self, part, function, *args, fallback=None):
        """One part of writing the page's results, within the finish_step_seconds limit (limited_step, NEW-98):
        (its value, finished); its seconds go to self.finish_timing (crawl_report "finish_timing_s")."""

        limit = float(self.limits.get("finish_step_seconds", PAGE_LIMITS["finish_step_seconds"]))
        value, finished = limited_step(part, function, *args, limit_s=limit, fallback=fallback,
                                       timing=self.finish_timing)
        if not finished:
            self.finish_late.append(part)
        return value, finished

    def _write_states(self):
        self.out.mkdir(parents=True, exist_ok=True)
        states = redact([{k: v for k, v in s.items() if not k.startswith("_")} for s in self.states])
        PageFiles(self.out).write(STATES, json.dumps(states, indent=2, ensure_ascii=False))
        PageFiles(self.out).write(TRANSITIONS, json.dumps(redact(self.transitions), indent=2, ensure_ascii=False))

    def _write(self, started, error, quiet=False):
        # Each part has a time limit and its seconds (NEW-98): a part that hangs is named in the log, the page
        # still finishes - unfinished when its results could not be written.
        self.finish_timing, self.finish_late = {}, []
        finish_started = time.monotonic()
        _, states_written = self._finish_step("write the states", self._write_states)
        statuses = {}
        for t in self.transitions:
            statuses[t["status"]] = statuses.get(t["status"], 0) + 1
        coverage, timing = self._coverage(), self._timing_report(started, quiet)
        this_pass = {
            "pass": self.passes, "started_at": round(self.started_at or time.time(), 1),
            "ended_at": round(time.time(), 1), "seconds": round(time.monotonic() - started, 1),
            "states_added": len(self.states) - self.states_before,
            # This pass's transitions are those with an id above it (transitions.json keeps every pass's).
            "transitions_before": self.transitions_before,
            "work_left_before": self.work_before, "work_left": work_left(coverage),
            "timing_s": timing,
        }
        report = {
            "page": self.page_config.get("name"), "label": self.label,
            "identity": self.identity_name, "journey": self.page_config.get("journey"),
            # Where the identity's session is (generated tests open signed in from it).
            "session_file": str(session_file(self.config, self.identity_name)) if self.identity_name else None,
            "fresh_sessions": list(self.fresh_sessions),
            "signed_in_again": list(self.signed_in_again),
            # Calls that may change data the browser refused outside an action's own watch (WriteGuard, SEC-68):
            # a tab it opened, a late timer or save, a WebSocket message.
            **self._guard_report(),
            **({"recorded_journey_notes": list(self.recorded_notes)} if self.recorded_notes else {}),
            "language": self.page_language,
            **({"left_site_note": f"left the site after its crawl: {self.left_site}"} if self.left_site else {}),
            **({"closed_shadow_roots": self.closed_shadow_roots,
                "closed_shadow_note": f"{self.closed_shadow_roots} closed shadow root(s): what is inside them "
                                      "cannot be read, so it was not crawled"} if self.closed_shadow_roots else {}),
            # A flow compared with the page opened directly (C4): True = alike (scan only).
            "same_as_direct": self.same_as_direct,
            "entry_url": self.page_config.get("url") or self.config.get("start_url"),
            "finished": error is None, "error": error,
            "duration_s": round(time.monotonic() - started, 1),
            "states": len(self.states), "transitions": len(self.transitions), "statuses": statuses,
            "skipped": self.skipped, "limits_hit": sorted(set(self.limits_hit)), "near_matches": self.near_matches,
            "noise_keys": sorted(self.noise), "volatile_signatures": sorted(self.volatile),
            "popups_closed": self.popups,
            "popups_closed_on_actions": self.popups_on_actions,
            # Calls that may change data on the server (not GET), with the action that made them: what the
            # crawl caused on the application, for a reviewer.
            "write_requests": [{"state": t.get("from_state"), "action": t.get("action"),
                                **call} for t in self.transitions for call in t.get("write_requests") or []],
            "page_signature": self.signature,
            **signature_parts_field(self.signature_parts),
            # A finer look at the page (its controls' names and regions), and what the page-type grouping
            # decided for it and why: the run summary flags types whose pages differ (page_types.py).
            "page_structure": self.structure,
            "page_form": self.form,
            "page_fingerprint": self.fingerprint,
            "page_type_choice": getattr(self.page_type, "choice", None) or self.previous_choice,
            # More items of the page's list (GAP-10): loaded by scrolling to its end, on its other pages
            # (paging_of: next page, page 3), and behind a "Load more" (reveal_more).
            "lazy_loading": self.lazy_loading,
            "paging": self.paging,
            "reveal_more": self._finish_step("list the 'Load more' clicks", reveal_more, self.transitions,
                                             self.words, fallback=[])[0],
            # A data-value rule of the config's words that is not a valid pattern: skipped, named here (GAP-37).
            # (the word lists through a named local: "data_values" is part of "words", not a setting of its own)
            **({"data_value_notes": notes} if (notes := self._finish_step(
                "check the data-value rules", lambda: data_rule_notes(
                    (added := added_words(self.config)) and added.get("data_values") or None))[0]) else {}),
            "error_snapshot": self.error_snapshot,
            "page_type": self.type_name,
            "light": self.light,
            "passes": self.passes,
            "coverage": coverage,
            "timing_s": timing,
            # Each pass of the page, the last MAX_PASS_LOG: when it ran, what it added and left
            # (write_run_summary sums a run's passes; crawl_rounds reads whether the work left shrank).
            "pass_log": self.pass_log + [this_pass],
            # In page order (navigation first), each once: site mode follows them in this order.
            # Files the page offers (GAP-13): links to a file kind, files an action downloaded.
            "downloads": list(self.downloads.values()),
            "links": list(dict.fromkeys([t["effects"]["url"] for t in self.transitions
                                         if t["status"] == "link" or (t.get("effects") or {}).get("left_page")]
                                        + [tab["url"] for tab in self._opened_tabs()])),
            # Same-site tabs an action opened (a new window): site mode crawls each as a page of this crawl,
            # linked back here (its site entry's opened_from).
            "opened_tabs": self._opened_tabs(),
            # The page's URL did not stay: opened directly it went elsewhere
            # (login, empty cart, home) - it may need the steps that lead to it.
            "redirected_to": self._redirect(),
            # How each link was reached from this page's entry URL (site mode flows).
            "path_links": [{"target": url, "url": self.page_config.get("url") or self.config.get("start_url"),
                            "reach": steps, "author_steps": self.path_authors.get(url, 0)}
                           for url, steps in self.path_links.items()],
        }
        if self.finish_late:      # the states not written in time: the report does not say finished
            report.update(finished=False, error=f"not written in time: {', '.join(self.finish_late)}")
        hidden, done = self._finish_step("hide secrets in the report", redact, report)
        written = False
        if done:
            report = hidden
            report["finish_timing_s"] = self.finish_timing     # filled on: the report's own write and the scans
            _, written = self._finish_step("write the report", lambda: PageFiles(self.out).write(
                REPORT, json.dumps(report, indent=2, ensure_ascii=False)))
            if written:
                self._finish_step("check and clean the scans", clean_page_scans, self.out)
        if not written:
            # Its report not written in time: unfinished (a later round crawls it again), and only what needs
            # no hiding of secrets is passed on.
            report = {"page": report["page"], "label": report["label"], "states": len(self.states),
                      "transitions": len(self.transitions), "duration_s": report["duration_s"],
                      "finished": False, "error": f"not written in time: {', '.join(self.finish_late)}"}
        report["finish_s"] = round(time.monotonic() - finish_started, 1)
        if not quiet:
            _progress("  writing the results: " + ", ".join(f"{part} {seconds:.1f}s"
                                                            for part, seconds in self.finish_timing.items()))
        return report


MAX_PASS_LOG = 20   # passes kept in a page's crawl_report "pass_log"


def work_left(coverage):
    """States not gone through + actions not tried of a page's coverage (None: no coverage)."""

    if not coverage:
        return None
    return len(coverage.get("states_not_explored") or []) + int(coverage.get("actions_not_tried") or 0)
