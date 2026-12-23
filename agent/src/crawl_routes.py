"""Hash routes: learning which fragments are pages of their own."""

import functools
import re
import time
from urllib.parse import urljoin, urlparse
from page_identity import SITE_PAGE, fragment_lead, route_leads
from crawl_common import _flatten, log
from crawl_compare import _region
from crawl_watch import ActivityWatch
from crawl_act import _path_of
from crawl_dialogs import _denied, dialog_confirms, dialog_questions, dialog_words


@functools.lru_cache(maxsize=64)
def _site_page_rules(ignore, keep, similar, routes, paging=()):
    rules = SITE_PAGE.but(ignore=ignore, keep=keep, routes=routes, paging=paging)
    return rules if similar else rules.but(query="values")


hash_routes = route_leads   # the leads of '#' routes that are pages of their own, () when none (page_identity)


# The text of a page's main content (its main region, else the body), as a '#' link is judged by: a route
# shows other content, an in-page anchor only scrolls.
_MAIN_TEXT_SCRIPT = r"""
() => {
  const main = document.querySelector("main, [role=main]") || document.body;
  return main ? (main.innerText || "").replace(/\s+/g, " ").trim().slice(0, 50000) : "";
}
"""
_NAMES_ANCHOR_SCRIPT = "(f) => !!(document.getElementById(f) || document.getElementsByName(f).length)"
HASH_ROUTE_SETTLE_MS = 2000     # a '#' link's content has this long to show (it is read until it stays the same)


def _main_text(page, settle_ms=0):
    """The page's main text (_MAIN_TEXT_SCRIPT); with settle_ms, read until two reads 200 ms apart agree."""

    deadline = time.monotonic() + settle_ms / 1000
    text = page.evaluate(_MAIN_TEXT_SCRIPT)
    while time.monotonic() < deadline:
        page.wait_for_timeout(200)
        again = page.evaluate(_MAIN_TEXT_SCRIPT)
        if again == text:
            break
        text = again
    return text


def _route_denied(fragment, config):
    """The deny_actions phrase a '#' route names in its own words ('#/account/close' names "close account",
    '#/signOut' "sign out"), or None: every word of the phrase among the route's, or the phrase run together."""

    words = [w for w in re.split(r"[^a-z0-9]+", str(fragment or "").lower()) if w]
    compact = "".join(words)
    for phrase in (config or {}).get("deny_actions") or []:
        parts = [w for w in re.split(r"[^a-z0-9]+", str(phrase).lower()) if w]
        if parts and (set(parts) <= set(words) or "".join(parts) in compact):
            return str(phrase)
    return None


def route_fragments(scan, page_url, config=None):
    """The '#' fragments a page's links name ('#orders', '#/orders', 'app.html#/x' of this same page), each once:
    what learn_hash_routes may open, the navigation's first, then in page order. '#' alone and '#!' name nothing.
    With the crawl config, a link a control would not be acted on for is left out (SEC-88): its name, text, link
    or title naming a deny_actions phrase, in a dialog asking one ("Sign out?"), or a route naming one."""

    found, navigation = [], []
    dialogs = dialog_questions(scan) if config else []
    confirms = dialog_confirms(scan, config, dialogs) if config else frozenset()
    for entry in (scan or {}).get("elements", []):
        flat = _flatten(entry)
        href = str((flat.get("attributes") or {}).get("href") or "").strip()
        if not href or "#" not in href or flat.get("textPass"):
            continue
        absolute = urljoin(page_url or "", href)
        if _path_of(absolute) != _path_of(page_url) or urlparse(absolute).netloc != urlparse(page_url or "").netloc:
            continue
        fragment = urlparse(absolute).fragment
        if not fragment.strip("/!"):
            continue
        if config is not None and (_denied(flat, config, dialog_words(flat, dialogs), confirms)
                                   or _route_denied(fragment, config)):
            continue
        (navigation if _region(flat) == "navigation" else found).append(fragment)
    return list(dict.fromkeys(navigation + found))


def learn_hash_routes(page, scan, probes=3, settle_ms=HASH_ROUTE_SETTLE_MS, block_writes=True, config=None):
    """
    Whether this application routes with '#' (GAP-09), learned from the
    page as opened (scanned as `scan`): up to `probes` of its '#' links
    (route_fragments; one of each lead first: '/', '!/', a bare word) are
    opened by setting the address's fragment - as a click on the link
    would - and the main content compared before and after. Content that
    changes: a route, a page of its own, and its lead is learned (a later
    '#/x' or '#!/x' link of that lead is a page link). Content that stays
    (it only scrolls) or a fragment naming an element of the page: an
    in-page anchor. Read-only: a call that may change data is not sent
    (block_writes), nor is a link the crawl would not click opened
    (route_fragments with the config: '#/logout'). The page is left at
    its first fragment.

    Returns {"leads", "routes", "anchors", "probed"} ("leads" empty: no
    '#' link showed other content); None when the page has no '#' link.
    """

    fragments = route_fragments(scan, page.url, config)
    if not fragments or probes <= 0:
        return None
    by_lead = {}
    for fragment in fragments:
        by_lead.setdefault(fragment_lead(fragment), []).append(fragment)
    order = [group[0] for group in by_lead.values()] + [f for group in by_lead.values() for f in group[1:]]
    start = urlparse(page.url).fragment
    leads, routes, anchors, probed = [], [], [], 0
    with ActivityWatch(page, block_writes=block_writes):
        before = _main_text(page)
        for fragment in order:
            if probed >= probes:
                break
            probed += 1
            if fragment == start or page.evaluate(_NAMES_ANCHOR_SCRIPT, fragment):
                anchors.append(fragment)
                continue
            page.evaluate("(f) => { location.hash = f; }", fragment)
            after = _main_text(page, settle_ms)
            if after != before:
                routes.append(fragment)
                if fragment_lead(fragment) not in leads:
                    leads.append(fragment_lead(fragment))
            else:
                anchors.append(fragment)
            if after != before or urlparse(page.url).fragment != start:
                page.evaluate("(f) => { location.hash = f; }", start)
                before = _main_text(page, settle_ms)
    log(f"'#' links: {len(routes)} of {probed} opened show other content"
        + (f" - routes ({', '.join(repr(l or 'a word') for l in leads)}) are pages of their own" if leads else ""))
    return {"leads": leads, "routes": routes, "anchors": anchors, "probed": probed}
