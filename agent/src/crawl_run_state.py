"""The state of one run: retry settings, screenshots, storage set-up and page scan hygiene."""

import json
import re
from pathlib import Path
from crawl_store import SCANS, PageFiles, in_scans
from crawl_common import _flatten, _name
from crawl_compare import _region
from crawl_perform import element_selector


# Page and action failures: a screenshot + the HTML are kept (at most this
# many per page) in the page's errors/ folder.
MAX_ERROR_SNAPSHOTS = 20


SCAN_JSON = {"ensure_ascii": False, "separators": (",", ":")}   # scans written compact: 38% smaller than indented


def screenshot_suffix(config=None):
    """The screenshot files' suffix: ".jpg" (crawl config "screenshot_format": "jpeg", the default) or ".png"."""

    return ".png" if str((config or {}).get("screenshot_format", "jpeg")).lower() == "png" else ".jpg"


def image_suffix(data):
    """The suffix of an image's bytes (a screenshot taken elsewhere: a tab scan, a recording)."""

    return ".jpg" if data[:3] == b"\xff\xd8\xff" else ".png"


def measure_visibility(page, scan):
    """
    {element key: {"class", facts}} of a scan's elements on the live page
    (element_visibility.measure / classify): visible, small, not displayed,
    on focus, screen reader or helper. Elements its css path does not find
    (a frame, a shadow root) are left out; {} when the page cannot be measured.
    """

    from element_visibility import classify, measure

    elements = {e.get("key"): e.get("element") or {} for e in scan.get("elements") or [] if isinstance(e, dict)}
    return {key: dict(facts, **{"class": classify(elements.get(key) or {}, facts)})
            for key, facts in measure(page, scan).items() if facts}


def page_screenshot(page, config=None, **options):
    """
    A screenshot of the page (JPEG bytes, or PNG with "screenshot_format":
    "png"; also the file at path= when given): the whole page, scrolled
    parts too - a crawled state, a scanned tab or recorded page, an error.
    JPEG at "screenshot_quality" (default 70) is about a third of the PNG's
    size. Crawl config "full_page_screenshots": false keeps the window
    only; a page that cannot be drawn whole (too tall for the browser)
    gets the window.
    """

    if screenshot_suffix(config) == ".jpg":
        options = {"type": "jpeg", "quality": int((config or {}).get("screenshot_quality", 70)), **options}
    if (config or {}).get("full_page_screenshots", True):
        try:
            return page.screenshot(full_page=True, **options)
        except Exception:
            pass
    return page.screenshot(**options)

MAX_REPLAY_MISSES = 2        # restores of a state that failed before it is given up on: its replay
                             # reached another state, or one of its recorded steps no longer runs (a
                             # field the page does not show any more: it redirects elsewhere now)
# A state with no recorded steps - the page as it opened once (rotating
# content, an A/B test) - is given up on after the first reopen that
# reaches another state: a replay is only another reopen.
FRESH_SESSION_AFTER_429 = 3  # HTTP 429 answers in a row before the session is started afresh
FRESH_SESSION_WAIT_MS = 5000

# A page that failed for one of these reasons is crawled once more at the
# end of a site run (network, server busy, browser gone).
RETRYABLE_ERRORS = re.compile(r"net::|HTTP (429|5\d\d)|\(waited|TargetClosed|has been closed|Page\.goto")


class _Unavailable(Exception):
    """The server answered 429 (too many requests) or 5xx."""

    def __init__(self, message, response=None):
        super().__init__(message)
        self.response = response


# Errors meaning "no internet / site unreachable now" (waited for, not failed).
OFFLINE_ERRORS = ("ERR_INTERNET_DISCONNECTED", "ERR_NETWORK_CHANGED", "ERR_NAME_NOT_RESOLVED",
                  "ERR_ADDRESS_UNREACHABLE", "ERR_NETWORK_ACCESS_DENIED", "ERR_CONNECTION_RESET",
                  "ERR_CONNECTION_REFUSED", "ERR_CONNECTION_TIMED_OUT", "ERR_TIMED_OUT", "ERR_PROXY_CONNECTION_FAILED")
OFFLINE_RETRY_S = 15        # first wait; grows with each attempt
OFFLINE_RETRY_MAX_S = 120
# A page answering 5xx this many times while the site's start page answers
# is broken itself (a form's action address, a server error of that page):
# it fails then, instead of waiting offline_wait_minutes for an outage.
PAGE_ERROR_ATTEMPTS = 2
SITE_CHECK_TIMEOUT_MS = 15000


def _retry_after(error):
    """Seconds from a 429 / 503 Retry-After header, if any (at most 10 minutes)."""

    response = getattr(error, "response", None)
    try:
        value = (response.headers or {}).get("retry-after") if response is not None else None
        return min(int(value), 600) if value and str(value).isdigit() else None
    except Exception:
        return None


# A page's files are also written every this many performed actions, so an
# interrupted run keeps its work (the report says finished: false).
PARTIAL_WRITE_EVERY = 10


# Landmarks that hold page structure repeated on every page (header,
# menus, footer, site search): their controls are tried on one page only.
SHARED_REGIONS = ("banner", "navigation", "contentinfo", "search")


def new_run_state():
    """
    What the pages of one crawl run share:
      session   the browser storage (cookies, localStorage) saved right
                after the first page's pre_actions: later pages and
                replays start from it, so consent banners and popups
                closed once stay closed
      tried     controls of SHARED_REGIONS performed on the first page
                crawled: identity -> its label; the other pages skip them
      identity_sessions  per identity, its session after the pre_actions
      signed_in          per identity, a session a page signed in anew
      session_stamps     per identity, the time (ns) of the session file
                         these copies came from: a newer file (another page
                         or worker signed in anew) is used instead (BUG-93)
      run                this run's id: sign-ins are counted per run
    """

    import uuid
    return {"session": None, "setup_session": None, "tried": {}, "identity_sessions": {}, "signed_in": {},
            "session_stamps": {}, "run": uuid.uuid4().hex}


def setup_storage(before_popups, popups_closed, after_setup):
    """
    A browser storage (Playwright storage_state) with what the pre_actions
    set and nothing that closing the popups set: before_popups (the page as
    it loaded) with the cookies and localStorage items the pre_actions added
    or changed (popups_closed -> after_setup), and without those they
    deleted. A page that keeps its popups starts from it: the site as the
    pre_actions chose it (a country), the popups of a first visit still shown.
    """

    def cookies(storage):
        return {(c.get("name"), c.get("domain"), c.get("path")): c for c in (storage or {}).get("cookies") or []}

    def items(storage):
        return {(o.get("origin"), i.get("name")): i.get("value")
                for o in (storage or {}).get("origins") or [] for i in o.get("localStorage") or []}

    base, mid, end = cookies(before_popups), cookies(popups_closed), cookies(after_setup)
    for key, cookie in end.items():
        if mid.get(key) != cookie:
            base[key] = cookie
    for key in set(mid) - set(end):
        base.pop(key, None)
    stored, mid_items, end_items = items(before_popups), items(popups_closed), items(after_setup)
    for key, value in end_items.items():
        if mid_items.get(key) != value:
            stored[key] = value
    for key in set(mid_items) - set(end_items):
        stored.pop(key, None)
    origins = {}
    for (origin, name), value in stored.items():
        origins.setdefault(origin, []).append({"name": name, "value": value})
    return {"cookies": list(base.values()),
            "origins": [{"origin": o, "localStorage": values} for o, values in origins.items()]}


def _shared_identity(action, element):
    """The identity of a header / menu / footer control, or None for page content."""

    flat = _flatten(element)
    if _region(flat) not in SHARED_REGIONS:
        return None
    return "|".join((action.get("type") or "", element_selector(element) or "", _name(flat) or ""))


def check_page_selectors(folder):
    """
    The derived selectors of a page's scans checked on every state of the
    page that has the element (stable_selectors.check_states): one that
    does not find exactly that element in another state is dropped; the
    scans are written again. Returns the check's stats, or None.
    """

    from stable_selectors import check_states

    files = PageFiles(folder)
    paths = files.scan_files()
    if len(paths) < 2:
        return None
    texts = [path.read_text(encoding="utf-8") for path in paths]
    scans = [json.loads(text) for text in texts]
    stats = check_states(scans)
    for path, text, scan in zip(paths, texts, scans):
        new = json.dumps(scan, **SCAN_JSON)
        if new != text:
            files.write(in_scans(path.name), new)
    return stats


def clean_page_scans(folder):
    """
    A page folder's scans cleaned for the build (dom_pruner.clean_scans:
    <n>.pruned.json next to each <n>.scan.json, code only); a failure is
    left to the build, which cleans a scan itself. First, the derived
    selectors are checked on every state of the page (check_page_selectors).
    """

    try:
        check_page_selectors(folder)
    except Exception as error:      # the scans stand as they are
        print(f"  WARNING: selectors of {Path(folder).name} not checked across its states "
              f"({type(error).__name__}: {error})")
    try:
        import dom_pruner
        dom_pruner.clean_scans(PageFiles(folder).path(SCANS))
    except Exception as error:      # the crawl's result stands; the build cleans
        print(f"  WARNING: scans of {Path(folder).name} not cleaned ({type(error).__name__}: {error})")
