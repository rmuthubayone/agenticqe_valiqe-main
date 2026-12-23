"""
Page identity: when two URLs are "the same page" (ARC-18).

One function decides it for every part of BayOne VALIQE that compares page
addresses: page_identity(url, rules). What differs between its users - a
site crawl, the URL part of a state's identity, the route that matches a
test's steps to crawled pages, a recording, a run's health check - is not
another parser each but a named set of rules, here, side by side:

    SITE_PAGE      a page of a site crawl (crawler.page_key): scheme and host
                   in lower case, a folder's index.html is the folder, query
                   values do not count (names do; keep_query_params keep
                   theirs), tracking parameters dropped, a '#/' route counts
                   only when the crawl says so (routes=True)
    STATE_URL      the address part of a state's identity (crawler.state_id):
                   the path as it is, query values count (sorted), tracking
                   parameters dropped, no fragment
    ROUTE_PAGE     a page as the route stage matches steps to crawled pages
                   (crawl_scans.page_url): host and path in lower case, no
                   trailing slash, no query, no fragment
    RECORDED_PAGE  a page of a recording (recording_reader.page_key): the path
                   without its trailing slash and the whole #part (a checkout's
                   stage); no host, no query
    LANDED_PAGE    whether a page opened where it was asked to (crawler: a
                   redirect): host, the folder's index.html as the folder, path
                   in lower case without trailing slash; no query, no fragment
    RUN_PAGE       a page of a test run's health check (qeip health_check):
                   host, path without trailing slash, the raw query

The rules differ on purpose and each set is what its user did before this
module, so the identities of existing crawl outputs, routes and recordings
do not change (agent/tests/test_page_identity.py compares them with the
former code, also on recorded crawl outputs when there are some).

A rule set without the scheme (ROUTE_PAGE, LANDED_PAGE, RUN_PAGE) writes
host and path side by side in its text identity, so a scheme-less
'host/path' (no host: all path) and 'http://host/path' write alike. Such
pages are compared by their parts: same_page() does, and a user keeping
pages apart in a dict keys them by page_parts() (crawl_scans.page_url: host
and path, as before).

Usage:
    from page_identity import page_identity, SITE_PAGE
    page_identity("https://Example.com/shop/index.html?q=x&utm_source=y", SITE_PAGE)
        -> 'https://example.com/shop/?q='
    page_identity(url, SITE_PAGE.but(ignore=("session",), keep=("id",), routes=True))
"""

import re
from dataclasses import dataclass, replace
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit


# ============================================================
# Rules
# ============================================================

@dataclass(frozen=True)
class IdentityRules:
    """
    What makes two URLs one page. Fields:
      scheme          the scheme counts (lower case)
      host            the host counts (lower case)
      path_case       "keep" or "lower"
      index_page      a folder's index.html / index.htm is the folder (an empty path is "/")
      trailing_slash  "keep", "strip" ("/a/" -> "/a", "/" stays) or "strip_all" ("/" -> "")
      matrix          ";params" stay part of the path (urlsplit) instead of being dropped (urlparse)
      query           "none", "raw" (as written), "values" (sorted pairs) or "names" (values blank
                      unless the parameter is in `keep`)
      query_once      a parameter pair written twice counts once
      drop            parameter names never counted (tracking)
      drop_prefix     parameter-name prefix never counted ("utm_")
      drop_any_case   drop / drop_prefix compare in lower case
      ignore          parameter names this application says never count (ignore_query_params)
      keep            parameter names whose value counts under query "names" (keep_query_params)
      paging          parameter names (any letter case) that page through one list: with a number for a
                      value (?page=3) the parameter never counts - every page of the list is one page
      fragment        "none", "route" (a '#' route only: hash_route) or "all" (the whole #part)
      routes          under fragment "route": whether routes count at all (site.hash_routes), or the
                      leads a route starts with (route_leads: learned by the crawl)
      always_sep      "://" is written even without scheme and host (the former page_key format)
    """

    scheme: bool = True
    host: bool = True
    path_case: str = "keep"
    index_page: bool = False
    trailing_slash: str = "keep"
    matrix: bool = False
    query: str = "values"
    query_once: bool = False
    drop: tuple = ()
    drop_prefix: str = ""
    drop_any_case: bool = False
    ignore: tuple = ()
    keep: tuple = ()
    paging: tuple = ()
    fragment: str = "none"
    routes: object = False     # bool, or a tuple of route leads
    always_sep: bool = True

    def but(self, **changes):
        """These rules with some fields changed (lists become tuples)."""

        return replace(self, **{k: tuple(v) if isinstance(v, (list, set, frozenset)) else v
                                for k, v in changes.items()})


# Tracking parameters of the site crawl and of the state identity (as before: two lists).
SITE_TRACKING = ("gclid", "fbclid", "msclkid")
STATE_TRACKING = ("gclid", "fbclid", "_ga", "mc_eid", "mc_cid")

SITE_PAGE = IdentityRules(index_page=True, query="names", query_once=True, drop=SITE_TRACKING,
                          drop_prefix="utm_", drop_any_case=True, fragment="route")
STATE_URL = IdentityRules(query="values", drop=STATE_TRACKING, drop_prefix="utm_")
ROUTE_PAGE = IdentityRules(scheme=False, path_case="lower", trailing_slash="strip", query="none",
                           always_sep=False)
RECORDED_PAGE = IdentityRules(scheme=False, host=False, trailing_slash="strip", query="none", fragment="all",
                              always_sep=False)
LANDED_PAGE = IdentityRules(scheme=False, index_page=True, path_case="lower", trailing_slash="strip", query="none",
                            always_sep=False)
RUN_PAGE = IdentityRules(scheme=False, path_case="keep", trailing_slash="strip_all", matrix=True, query="raw",
                         always_sep=False)

RULES = {"site_page": SITE_PAGE, "state_url": STATE_URL, "route_page": ROUTE_PAGE,
         "recorded_page": RECORDED_PAGE, "landed_page": LANDED_PAGE, "run_page": RUN_PAGE}


# ============================================================
# Parts of an address
# ============================================================

_DIRECTORY_INDEX_RE = re.compile(r"(^|/)index\.html?$", flags=re.IGNORECASE)


def canonical_path(path):
    """/shop/index.html and /shop/ are the same page (the folder's index); an empty path is '/'."""

    return _DIRECTORY_INDEX_RE.sub(r"\1", path or "/") or "/"


# What a '#' route starts with when a config says routes are pages (site.hash_routes true). A crawl that
# learns which '#' links are routes (crawler.learn_hash_routes) counts the leads it saw change the main
# content instead - a bare word ('#orders': lead "") too.
ROUTE_LEADS = ("/", "!/")


def fragment_lead(fragment):
    """What a fragment starts with before its first letter or digit: '/orders' -> '/', '!/x' -> '!/', 'top' -> ''."""

    return re.match(r"[^\w]*", str(fragment or "")).group()


def route_leads_of(routes):
    """The leads a routes value counts: a list of leads (learned) as it is, any other true value ROUTE_LEADS."""

    return tuple(routes) if isinstance(routes, (tuple, list, set, frozenset)) else ROUTE_LEADS


def hash_route(url, routes=True):
    """
    The route a single-page application's URL names in its fragment ('#/orders/1', '#!/orders'), or ''.
    routes: the leads a route starts with (route_leads_of: a learned list, or ROUTE_LEADS); a fragment of
    another lead, or with no word after its lead, is no route.
    """

    fragment = urlparse(str(url or "")).fragment
    if not routes or not fragment.strip("/!"):
        return ""
    leads = route_leads_of(routes)
    marked = [lead for lead in leads if lead]
    route = (marked and fragment.startswith(tuple(marked))) or ("" in leads and fragment_lead(fragment) == "")
    return fragment.rstrip("/") if route else ""


@dataclass(frozen=True)
class PageParts:
    """An address cut to what its rules count ("" for a part that does not count)."""

    scheme: str
    host: str
    path: str
    query: str
    fragment: str


def page_parts(url, rules=SITE_PAGE):
    """The parts of url that count for `rules` (PageParts)."""

    text = str(url or "")
    parsed = urlsplit(text) if rules.matrix else urlparse(text)
    path = parsed.path
    if rules.index_page:
        path = canonical_path(path)
    if rules.path_case == "lower":
        path = path.lower()
    if rules.trailing_slash == "strip":
        path = path.rstrip("/") or "/"
    elif rules.trailing_slash == "strip_all":
        path = (path or "/").rstrip("/")

    if rules.query == "none":
        query = ""
    elif rules.query == "raw":
        query = parsed.query
    else:
        params = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
                  if not _dropped(k, rules) and not is_paging(k, v, rules.paging)]
        if rules.query == "names":
            params = [(k, v if k in rules.keep else "") for k, v in params]
        query = urlencode(sorted(set(params)) if rules.query_once else sorted(params))

    if rules.fragment == "route":
        fragment = hash_route(text, rules.routes) if rules.routes else ""
    elif rules.fragment == "all":
        fragment = parsed.fragment
    else:
        fragment = ""
    return PageParts(parsed.scheme.lower() if rules.scheme else "", parsed.netloc.lower() if rules.host else "",
                     path, query, fragment)


def _dropped(name, rules):
    if name in rules.ignore:
        return True
    key = name.lower() if rules.drop_any_case else name
    if rules.drop_prefix and key.startswith(rules.drop_prefix):
        return True
    return key in rules.drop


def is_paging(name, value, paging):
    """Whether name=value pages through a list: a paging parameter (any letter case) with a number."""

    return bool(paging) and str(name).lower() in {str(p).lower() for p in paging} \
        and str(value).strip().isdigit()


# ============================================================
# The identity
# ============================================================

def page_identity(url, rules=SITE_PAGE):
    """The identity of url as a page under `rules`: two URLs with equal identities are the same page."""

    parts = page_parts(url, rules)
    head = f"{parts.scheme}://{parts.host}" if rules.always_sep else parts.host
    return (head + parts.path + (f"?{parts.query}" if parts.query else "")
            + (f"#{parts.fragment}" if parts.fragment else ""))


def same_page(first, second, rules=SITE_PAGE):
    """Whether two URLs are one page under `rules`: their counted parts are equal (also when the text
    identities of a scheme-less rule set would write a 'host/path' and an 'http://host/path' alike)."""

    return page_parts(first, rules) == page_parts(second, rules)


def site_rules(config):
    """SITE_PAGE with a crawl config's settings: ignore_query_params, site.keep_query_params,
    site.similar_urls (false: query values count), '#/' routes (routes_of(config)) and the paging
    parameters (crawl_words.json "paging_params", a config's "words" adds its own): every page of a
    list (?page=3) is one page, also when query values count."""

    from page_names import word_lists      # page_names imports this module

    site = config.get("site") or {}
    rules = SITE_PAGE.but(ignore=tuple(config.get("ignore_query_params") or ()),
                          keep=tuple(site.get("keep_query_params") or ()), routes=route_leads(config),
                          paging=tuple(word_lists(config).get("paging_params") or ()))
    return rules if site.get("similar_urls", True) else rules.but(query="values")


def routes_setting(config):
    """What the config says of '#' routes (site.hash_routes): True ("pages", true), False ("states", false), or
    None ("learn", unset): the crawl learns it (crawler.learn_hash_routes)."""

    setting = (config.get("site") or {}).get("hash_routes")
    if setting is True or setting == "pages":
        return True
    if setting is False or setting == "states":
        return False
    return None


def routes_of(config):
    """
    Whether '#' routes are pages of their own. The config's site.hash_routes
    ("pages" / true, "states" / false: routes_setting) decides; without it
    ("learn"), what the crawl learned decides (config "_hash_routes",
    crawler.learn_hash_routes: a '#' link whose main content changed when
    opened is a route - an in-page anchor is not). A start_url or
    pages[].url that holds a '#/' route does not switch it on: until
    learned, a route link is a state of its page.
    """

    setting = routes_setting(config)
    if setting is not None:
        return setting
    return bool(((config.get("_hash_routes") or {}).get("leads")))


def route_leads(config):
    """The leads of the config's '#' routes (hash_route), () when routes are not pages: site.hash_routes "pages":
    ROUTE_LEADS (and any the crawl learned); learned only: the leads the crawl saw change the main content."""

    if not routes_of(config):
        return ()
    learned = tuple((config.get("_hash_routes") or {}).get("leads") or ())
    if routes_setting(config):
        return tuple(dict.fromkeys(ROUTE_LEADS + learned))
    return learned
