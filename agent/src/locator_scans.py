"""The scan states a step can run in: addresses, evidence context and assigning a scan."""

import contextlib
import re
import threading
from urllib.parse import urljoin
from locator_actions import RULE_LINK_LANDING
from locator_gate import FILLED_FORMS, PLACE_ELEMENTS


# ============================================================
# Decide + verify
# ============================================================

# The page of each scan (its address without query or fragment), set
# by locate_steps from the merged scans' sources. Scan numbers are the
# order the scans were put together in, not the order a flow visits a
# page's states: a state of the page the test is on (a panel opened, a
# popup shown) may be recorded before or after the other states of
# that page. So the timeline moves forward between pages, and any
# recorded state of the current page is allowed.
SCAN_PAGES = {}
SCAN_URLS = {}           # {merged scan: its page's address as recorded}, to resolve a link's href against

# {merged scan: (its recording's folder, its state number there)}, from
# the sources' files (<folder>/scans/<n>.<kind>.json): a recording's own
# states are in its order; scans merged in between from other
# recordings are not changes on the way (on_the_way).
SCAN_STATES = {}
SCAN_FILE = re.compile(r"[\\/]scans[\\/](\d+)\.[^\\/]*$")
MAX_STATE_WALK = 50      # reachable_scans looks this many scans ahead at most


def page_address(url):
    """"https://shop.example/a/?x=1#y" -> "shop.example/a"; "" when not an address."""

    match = re.match(r"^[a-z][a-z0-9+.-]*://([^/?#]+)([^?#]*)", str(url or "").strip(), re.I)

    if not match:
        return ""

    return (match.group(1) + match.group(2)).rstrip("/").lower()


def set_scan_pages(sources):
    """SCAN_PAGES from the merged scans' sources ({"scan", "url"})."""

    SCAN_PAGES.clear()
    SCAN_URLS.clear()
    SCAN_STATES.clear()

    for source in sources or ():
        if not isinstance(source, dict) or source.get("scan") is None:
            continue

        address = page_address(source.get("url"))

        if address:
            SCAN_PAGES[int(source["scan"])] = address
            SCAN_URLS[int(source["scan"])] = str(source["url"]).strip()

        match = SCAN_FILE.search(str(source.get("source") or ""))

        if match:
            folder = re.split(r"[\\/]scans[\\/]", str(source["source"]))[0].lower()
            SCAN_STATES[int(source["scan"])] = (folder, int(match.group(1)))


# The element checks' module state above (SCAN_PAGES, SCAN_URLS, SCAN_STATES, PLACE_ELEMENTS, FILLED_FORMS) is one
# per process: a caller in a process building several tests at once (--overlap: one test's route check while
# another's run repair or supervisor check) sets and reads it inside evidence_context, never directly (BUG-84).
EVIDENCE_LOCK = threading.RLock()


@contextlib.contextmanager
def evidence_context(sources=(), elements=(), filled=()):
    """The element checks' state for one test's step while the block runs - its merged scans' sources, its element
    pool, the forms its steps so far filled - held against every other caller in the process, and what was there
    before put back after it (an empty state: a check of the step's own words alone)."""

    with EVIDENCE_LOCK:
        saved = (dict(SCAN_PAGES), dict(SCAN_URLS), dict(SCAN_STATES), list(PLACE_ELEMENTS), set(FILLED_FORMS))
        set_scan_pages(sources)
        PLACE_ELEMENTS[:] = list(elements or ())
        FILLED_FORMS.clear()
        FILLED_FORMS.update(filled or ())
        try:
            yield
        finally:
            for table, before in zip((SCAN_PAGES, SCAN_URLS, SCAN_STATES), saved[:3]):
                table.clear()
                table.update(before)
            PLACE_ELEMENTS[:] = saved[3]
            FILLED_FORMS.clear()
            FILLED_FORMS.update(saved[4])


def on_the_way(scan, previous_scan, target=None):
    """
    Whether a scan numbered between the previous step's scan and the
    target's is a page-state change on the way between them. Not when
    it is an earlier state of the previous scan's own recording (its
    folder: a scan merged in from before it), or a later state of the
    target's own recording. Without SCAN_STATES every scan between
    counts, as the numbers alone say.
    """

    here = SCAN_STATES.get(scan)

    if here is None:
        return True

    for other, earlier in ((previous_scan, True), (target, False)):
        known = SCAN_STATES.get(other)

        if known and known[0] == here[0] and (here[1] < known[1] if earlier else here[1] > known[1]):
            return False

    return True


def same_page_scans(element, previous_scan):
    """The element's scans before previous_scan that are states of previous_scan's page."""

    page = SCAN_PAGES.get(previous_scan)

    if not page:
        return []

    return [scan for scan in element.get("scans") or [] if scan < previous_scan and SCAN_PAGES.get(scan) == page]


def check_timeline(element, previous_scan):
    """
    Steps move forward through page states. An element only present
    in earlier scans cannot be the target of a later step - unless one
    of those scans is a state of the page the test is on (SCAN_PAGES).
    """

    if previous_scan and max(element.get("scans") or [0]) < previous_scan:
        if same_page_scans(element, previous_scan):
            return True, ""

        return False, (
            f"only present in scans {element.get('scans')}, "
            f"before page state {previous_scan}"
        )

    return True, ""


def link_landing(element, scan):
    """
    The page state a click on a link to another page lands in, when every recorded state of that page is before
    the click's own state (`scan`): the first of them - a link loads the page afresh. The test comes back to a page
    it was on before (a main navigation link), so the next steps go on from that page's first state and forward
    through its later ones (a control enabled only in a later state is taken there), not from states already
    passed. None when the link's page has a state from the click's on (the timeline moves forward to it, as for
    any step), when the element is no link to another recorded page, or the click's page is not known; None with
    RULE_LINK_LANDING off.
    """

    if not RULE_LINK_LANDING:
        return None

    href = str(element.get("href") or "").strip()
    base = SCAN_URLS.get(scan)

    if not href or not base or href.lower().startswith(("#", "javascript:", "mailto:", "tel:")):
        return None

    target = page_address(urljoin(base, href))

    if not target or target == SCAN_PAGES.get(scan):
        return None

    states = [state for state, page in SCAN_PAGES.items() if page == target]

    if not states or max(states) >= scan:
        return None

    return min(states)


def assign_scan(element, previous_scan, route_scan=None):
    """
    The scan a step's element is used in: the state the crawl route ran the step in when the element is in it
    and it is not before the previous step's (the step's own state, not the one the element was first recorded
    in); else a state of the page the test
    is on when the element is in one (the first from the previous
    step's scan on, else the latest before it) - an element on screen
    here is not looked for on another page; else the earliest scan not
    before the previous step's (the flow moves on to another page).
    """

    scans = sorted(element.get("scans") or [])

    if route_scan and route_scan in scans and route_scan >= (previous_scan or 0):
        return route_scan

    later = [scan for scan in scans if scan >= (previous_scan or 0)]
    page = SCAN_PAGES.get(previous_scan)
    here = [scan for scan in later if page and SCAN_PAGES.get(scan) == page]

    if here:
        return here[0]

    same_page = same_page_scans(element, previous_scan)

    if same_page:
        return max(same_page)

    return later[0] if later else (scans[-1] if scans else None)
