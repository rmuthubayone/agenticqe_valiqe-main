"""Polite crawling: robots rules, sitemaps, page-load pacing, page keys."""

import re
import sys
import time
from urllib.parse import urljoin, urlparse
from page_identity import STATE_URL, page_identity
from crawl_common import log
from crawl_words import call_words
from crawl_secrets import RobotsDisallowed
from crawl_routes import _site_page_rules


def _normal_url(url, ignore):
    return page_identity(url, STATE_URL.but(index_page=True, ignore=tuple(ignore or ())))


# ------------------------------------------------------------
# Site helpers: sitemap seeding, near-duplicate URLs, page types,
# adaptive pacing (as in Katana, Scrapy AutoThrottle, Crawlee)
# ------------------------------------------------------------

SITEMAP_TIMEOUT_S = 20
SITEMAP_BATCH = 50    # sitemap URLs added to the queue at a time (site mode)
CRAWLER_NAME = "VALIQE-Crawler"     # the name robots.txt rules are read for, and the user agent ends with
SITEMAP_USER_AGENT = f"Mozilla/5.0 (compatible; {CRAWLER_NAME}/1.0; automated testing)"
DEFAULT_PAGE_LOADS_PER_MINUTE = 30
ROBOTS_TIMEOUT_S = 10
_SITEMAP_LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", flags=re.IGNORECASE | re.DOTALL)


def _fetch_text(url, timeout=SITEMAP_TIMEOUT_S):
    import gzip
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": SITEMAP_USER_AGENT, "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status >= 400:
            return None
        body = response.read()
    if body[:2] == b"\x1f\x8b":
        body = gzip.decompress(body)
    return body.decode("utf-8", errors="replace")


def browser_user_agent(browser, config):
    """The user agent the crawl's browser sends: the config's user_agent, else the browser's own with
    VALIQE-Crawler at the end, so a site's owner can tell the crawl apart (Chromium only; others keep theirs)."""

    if config.get("user_agent"):
        return str(config["user_agent"])
    try:
        if browser.browser_type.name != "chromium":
            return None
        version = browser.version
    except Exception:
        return None
    system = {"win32": "Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}.get(
        sys.platform, "X11; Linux x86_64")
    return (f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{version} Safari/537.36 "
            f"{CRAWLER_NAME}/1.0")


_ROBOTS = {}   # origin -> its robots.txt rules (read once per process)


def robots_rules(url, config, fetch=None):
    """The robots.txt rules of url's site, or None when the config says the site is the client's own test
    environment (own_test_environment: robots.txt is not consulted), or runs on this machine (localhost). A
    robots.txt that cannot be read allows everything."""

    import urllib.robotparser

    if config.get("own_test_environment") or not url:
        return None
    root = urlparse(url)
    if (root.hostname or "").lower() in ("localhost", "::1") or (root.hostname or "").startswith("127."):
        return None
    origin = f"{root.scheme}://{root.netloc}"
    if origin not in _ROBOTS:
        try:
            text = fetch(origin + "/robots.txt") if fetch else _fetch_text(origin + "/robots.txt", ROBOTS_TIMEOUT_S)
            text = text or ""
        except Exception:
            text = ""
        rules = urllib.robotparser.RobotFileParser()
        rules.parse(text.splitlines())
        _ROBOTS[origin] = rules
    return _ROBOTS[origin]


_ROBOTS_SKIPPED = []


def robots_allow(url, config, fetch=None):
    """Whether the site's robots.txt lets the crawl open url (always, for the client's own test environment).
    The first pages it forbids are logged."""

    rules = robots_rules(url, config, fetch)
    if rules is None or rules.can_fetch(CRAWLER_NAME, url):
        return True
    if len(_ROBOTS_SKIPPED) < 10:
        log(f"robots.txt: {url} is not allowed for crawlers, not crawled")
    _ROBOTS_SKIPPED.append(url)
    return False


def polite_pacing(config, fetch=None):
    """
    The pacing a crawl of config uses: the config's, with at most DEFAULT_PAGE_LOADS_PER_MINUTE page loads a
    minute unless it names its own rate, and never faster than the site's robots.txt Crawl-delay. Raises
    RobotsDisallowed when robots.txt forbids the start page (own_test_environment: robots.txt is not read).
    """

    pacing = dict(config.get("pacing") or {})
    start = config.get("start_url")
    rules = robots_rules(start, config, fetch)
    if rules is not None and not rules.can_fetch(CRAWLER_NAME, start):
        raise RobotsDisallowed(
            f"the site's robots.txt does not allow crawlers on {start}. Crawl only a site you may; if it is "
            f"your own test environment, set own_test_environment to true in its crawl config")
    if pacing.get("enabled", True) is not False:
        pacing["max_page_loads_per_minute"] = pacing.get("max_page_loads_per_minute",
                                                         DEFAULT_PAGE_LOADS_PER_MINUTE)
    delay = rules.crawl_delay(CRAWLER_NAME) if rules is not None else None
    if delay:
        most = 60.0 / float(delay)
        if pacing.get("enabled", True) is False or (pacing.get("max_page_loads_per_minute") or most) > most:
            log(f"robots.txt: Crawl-delay {delay} s, at most {most:g} page loads a minute")
            pacing["enabled"] = True
            pacing["max_page_loads_per_minute"] = most
    return pacing


def sitemap_urls(start_url, explicit=None, limit=50000, fetch=None):
    """
    The page URLs a site lists for crawlers: the sitemaps named in
    robots.txt (or /sitemap.xml, /sitemap_index.xml), sitemap indexes
    followed, .gz sitemaps read. `explicit` replaces the discovery. In
    file order, each once, at most `limit`. Unreachable sitemaps are
    skipped (an empty list is fine: links are still followed).
    """

    import html

    fetch = fetch or _fetch_text
    root = urlparse(start_url)
    base = f"{root.scheme}://{root.netloc}"
    sitemaps = list(explicit or [])
    if not sitemaps:
        try:
            robots = fetch(base + "/robots.txt") or ""
        except Exception:
            robots = ""
        sitemaps = [line.split(":", 1)[1].strip() for line in robots.splitlines()
                    if line.lower().startswith("sitemap:")]
        sitemaps = sitemaps or [base + "/sitemap.xml", base + "/sitemap_index.xml"]

    urls, done = [], set()
    while sitemaps and len(urls) < limit:
        sitemap = urljoin(base + "/", sitemaps.pop(0))
        if sitemap in done:
            continue
        done.add(sitemap)
        try:
            text = fetch(sitemap) or ""
        except Exception as error:
            log(f"sitemap {sitemap}: {type(error).__name__}")
            continue
        locations = [html.unescape(loc) for loc in _SITEMAP_LOC_RE.findall(text)]
        if "<sitemapindex" in text[:2000].lower():
            sitemaps.extend(locations)
        else:
            urls.extend(locations[:limit - len(urls)])
    return list(dict.fromkeys(urls))


def page_key(url, ignore=(), keep=(), similar=True, routes=False, words=None):
    """
    The identity of a page URL in site mode (page_identity.SITE_PAGE).
    similar=True: query values do not count (?color=BLACK and
    ?color=BROWN, ?q=lamps and ?q=desks are one page), except the
    parameters in `keep` (one whose value selects different content, e.g.
    a content page id). routes=True: a '#/' route is part of it
    ('#/orders' and '#/orders/1' are two pages); an in-page anchor ('#top')
    never is. Every page of a list (?page=3: crawl_words.json "paging_params", with the project's own: words,
    words_of(config)) is the list's page.
    """

    routes = tuple(routes) if isinstance(routes, (tuple, list)) else bool(routes)    # learned leads, or on / off
    return page_identity(url, _site_page_rules(tuple(ignore or ()), tuple(keep or ()), bool(similar), routes,
                                               tuple((words or call_words(None)).get("paging_params") or ())))


class Pacer:
    """
    The pause before each page load, shared by all workers of a run
    (Scrapy AutoThrottle / Crawlee max_tasks_per_minute): it doubles (at
    least 2 s) when the site answers 429 / 5xx or a load takes longer than
    slow_load_s (default 30: a busy site, not just a heavy page under
    several workers), shrinks by a fifth after each normal load, and is at
    least 60 / max_page_loads_per_minute. values = [delay_s, next_load_at]
    (a list, or a multiprocessing Array shared by worker processes).
    """

    def __init__(self, values=None, lock=None, max_page_loads_per_minute=None, max_delay_s=60.0, slow_load_s=30.0):
        import threading

        self.values = values if values is not None else [0.0, 0.0]
        self.lock = lock or threading.Lock()
        self.min_interval = 60.0 / max_page_loads_per_minute if max_page_loads_per_minute else 0.0
        self.max_delay = float(max_delay_s)
        self.slow_load_s = float(slow_load_s)

    def wait_s(self):
        """Seconds to wait before the next page load (and reserves its slot)."""

        with self.lock:
            now = time.time()
            start = max(now, self.values[1])
            self.values[1] = start + max(self.values[0], self.min_interval)
            return start - now

    def record(self, status, seconds):
        with self.lock:
            delay = self.values[0]
            if status == 429 or status >= 500 or seconds > self.slow_load_s:
                delay = min(self.max_delay, max(delay * 2, 2.0))
                # The next load (of any worker) waits the new delay from now.
                self.values[1] = max(self.values[1], time.time() + delay)
            else:
                delay = delay * 0.8 if delay > 0.1 else 0.0
            self.values[0] = delay

    def delay(self):
        return self.values[0]
