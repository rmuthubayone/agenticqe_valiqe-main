"""
Page identity (ARC-18): one function (page_identity.py) decides when two URLs are the same page, with one named
set of rules per use. Each set must give the identities the former code gave: the former functions are kept here,
frozen, and compared on a corpus of addresses (routes, anchors, index pages, case, trailing slashes, tracking and
kept parameters) and, when this machine has some, on every address of recorded crawl outputs (their site.json,
reports and states), read only.

Recorded outputs: the folder QE_RECORDED_CRAWLS names, else agent/output/crawl of this checkout or of the main
checkout of this repository (a worktree has none of its own); none: those tests are skipped.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_page_identity -v
"""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
import page_identity as pi  # noqa: E402
import recording_reader  # noqa: E402

AGENT = Path(__file__).resolve().parents[1]


# ============================================================
# The former definitions, frozen (as they were before page_identity.py)
# ============================================================

_OLD_TRACKING = ("gclid", "fbclid", "msclkid")
_OLD_STATE_TRACKING = {"gclid", "fbclid", "_ga", "mc_eid", "mc_cid"}
_OLD_INDEX = re.compile(r"(^|/)index\.html?$", flags=re.IGNORECASE)


def old_canonical(path):
    return _OLD_INDEX.sub(r"\1", path or "/") or "/"


def old_hash_route(url):
    fragment = urlparse(str(url or "")).fragment
    return fragment.rstrip("/") if fragment.startswith(("/", "!/")) and len(fragment.strip("/!")) else ""


def old_page_key(url, ignore=(), keep=(), similar=True, routes=False):
    parsed = urlparse(url)
    params = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
              if k not in ignore and not k.lower().startswith("utm_") and k.lower() not in _OLD_TRACKING]
    if similar:
        params = [(k, v if k in keep else "") for k, v in params]
    query = urlencode(sorted(set(params)))
    route = old_hash_route(url) if routes else ""
    return (f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{old_canonical(parsed.path)}"
            + (f"?{query}" if query else "") + (f"#{route}" if route else ""))


def old_url_signature(url, ignore=()):
    parsed = urlparse(url or "")
    query = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if re.match(r"^utm_", key) or key in _OLD_STATE_TRACKING or key in set(ignore):
            continue
        query.append((key, value))
    query.sort()
    base = parsed.scheme.lower() + "://" + parsed.netloc.lower() + parsed.path
    return base + ("?" + urlencode(query) if query else "")


def old_normal_url(url, ignore=()):
    parsed = urlparse(url)
    canonical = parsed._replace(path=old_canonical(parsed.path), fragment="").geturl()
    return old_url_signature(canonical, ignore)


def old_route_page(url):
    parts = urlparse(str(url or ""))
    return (parts.netloc.lower(), (parts.path or "/").rstrip("/").lower() or "/")


def old_recorded_page(url):
    parsed = urlparse(url or "")
    return parsed.path.rstrip("/") or "/", parsed.fragment


def old_landed_same(landed_url, asked):
    landed, wanted = urlparse(landed_url), urlparse(asked)
    return landed.netloc.lower() == wanted.netloc.lower() and \
        old_canonical(landed.path).rstrip("/").lower() == old_canonical(wanted.path).rstrip("/").lower()


def old_run_page(url):
    p = urlsplit(str(url or ""))
    return (p.netloc.lower(), (p.path or "/").rstrip("/"), p.query)


def old_routes(config):
    # BUG-58: routes are pages only when site.hash_routes says so (the default as before the option).
    return bool((config.get("site") or {}).get("hash_routes"))


def old_key_function(config):
    site = config.get("site") or {}
    ignore = list(config.get("ignore_query_params") or [])
    keep = list(site.get("keep_query_params") or [])
    similar = site.get("similar_urls", True)
    routes = old_routes(config)
    return lambda url: old_page_key(url, ignore, keep, similar, routes)


# ============================================================
# Addresses
# ============================================================

CORPUS = [
    "", "/", "https://example.com", "https://example.com/", "HTTPS://Example.COM/Shop/",
    "https://example.com/shop/index.html", "https://example.com/shop/INDEX.HTM", "https://example.com/index.html",
    "https://example.com/shop", "https://example.com/shop/", "https://example.com/Shop//",
    "https://example.com/a/b;matrix=1/c", "https://example.com/a;v=2",
    "https://example.com/list?page=2&sort=name", "https://example.com/list?sort=name&page=2",
    "https://example.com/list?page=3", "https://example.com/list?q=", "https://example.com/list?q",
    "https://example.com/list?a=1&a=1", "https://example.com/list?a=2&a=1",
    "https://example.com/p?utm_source=x&id=7", "https://example.com/p?UTM_Medium=y&id=7",
    "https://example.com/p?gclid=1", "https://example.com/p?GCLID=1", "https://example.com/p?msclkid=3",
    "https://example.com/p?_ga=2&mc_eid=3&mc_cid=4", "https://example.com/p?session=abc&id=7",
    "https://example.com/app#top", "https://example.com/app#/orders", "https://example.com/app#/orders/",
    "https://example.com/app#/orders/17", "https://example.com/app#!/orders", "https://example.com/app#/",
    "https://example.com/app#!/", "https://example.com/app/#/Orders?x=1", "https://example.com/app?x=1#/a",
    "https://user:pw@example.com:8080/x", "http://127.0.0.1:9/gaps/app.html#top", "mailto:a@example.com",
    "https://example.com/caf%C3%A9/men%C3%BC", "https://example.com/space%20here/?q=a+b",
    # Scheme-less addresses: no host, all path - another page than the same host and path with a scheme.
    "example.com/shop", "example.com/shop/", "http://example.com/shop", "//example.com/shop", "////example.com/shop",
    "example.com/shop?x=1", "Example.com/Shop#/a",
]

CONFIGS = [
    {"start_url": "https://example.com/"},
    {"start_url": "https://example.com/app#/home"},
    {"start_url": "https://example.com/", "site": {"hash_routes": True}},
    {"start_url": "https://example.com/app#/home", "site": {"hash_routes": False}},
    {"start_url": "https://example.com/", "ignore_query_params": ["session"], "site": {"keep_query_params": ["id"]}},
    {"start_url": "https://example.com/", "site": {"similar_urls": False}},
    {"start_url": "https://example.com/", "pages": [{"name": "o", "url": "https://example.com/app#!/orders"}]},
]


def without_paging(url):
    """url without its paging parameters (?page=3: crawl_words.json "paging_params", a number for a value).
    Since GAP-10 every page of a list is the list's site page; the other identities are as before."""

    parsed = urlparse(url)
    names = {n.lower() for n in crawler.word_lists()["paging_params"]}
    params = parse_qsl(parsed.query, keep_blank_values=True)
    kept = [(k, v) for k, v in params if not (k.lower() in names and v.strip().isdigit())]
    return url if len(kept) == len(params) else parsed._replace(query=urlencode(kept)).geturl()


def assert_same_as_before(test, urls):
    """Every former definition and its page_identity rules agree on `urls` (as equal / different pairs too)."""

    for url in urls:
        with test.subTest(url=url):
            site_url = without_paging(url)
            test.assertEqual(crawler.page_key(url), old_page_key(site_url))
            test.assertEqual(crawler.page_key(url, routes=True), old_page_key(site_url, routes=True))
            test.assertEqual(crawler.page_key(url, ["session"], ["id"], False, True),
                             old_page_key(site_url, ["session"], ["id"], False, True))
            test.assertEqual(crawler._url_signature(url, None, ["session"]), old_url_signature(url, ["session"]))
            test.assertEqual(crawler._url_signature(url, None, None), old_url_signature(url))
            test.assertEqual(crawler._normal_url(url, []), old_normal_url(url))
            test.assertEqual(crawler.hash_route(url), old_hash_route(url))
            for config in CONFIGS:
                test.assertEqual(crawler._key_function(config)(url), old_key_function(config)(site_url))
    # The route's and the recording's identities are compared as pairs: equal exactly when they were.
    for rules, old in ((pi.ROUTE_PAGE, old_route_page), (pi.RECORDED_PAGE, old_recorded_page),
                       (pi.RUN_PAGE, old_run_page)):
        new_ids = {url: pi.page_parts(url, rules) for url in urls}    # pages are compared by their parts
        old_ids = {url: old(url) for url in urls}
        groups_new = {}
        groups_old = {}
        for url in urls:
            groups_new.setdefault(new_ids[url], set()).add(url)
            groups_old.setdefault(old_ids[url], set()).add(url)
        test.assertEqual(sorted(map(sorted, groups_new.values())), sorted(map(sorted, groups_old.values())),
                         f"{rules} groups addresses differently")
    for url in urls:
        test.assertEqual(crawl_scans.page_url(url), old_route_page(url), url)      # the very values, as before
        test.assertEqual(recording_reader.page_key(url), old_recorded_page(url), url)
    sample = urls[:400]
    for first in sample:
        for second in sample[:60]:
            test.assertEqual(pi.same_page(first, second, pi.LANDED_PAGE), old_landed_same(first, second),
                             (first, second))


class TestSameAsBefore(unittest.TestCase):

    def test_every_rule_set_gives_the_former_identities(self):
        assert_same_as_before(self, CORPUS)

    def test_a_scheme_less_address_is_another_page_than_one_with_its_scheme(self):
        """A scheme-less 'host/path' is all path (no host): the former pairs kept it apart from 'http://host/path'
        (the text identity of a scheme-less rule set writes them alike: they are compared by their parts)."""

        for rules in (pi.ROUTE_PAGE, pi.LANDED_PAGE, pi.RUN_PAGE):
            with self.subTest(rules=rules):
                self.assertFalse(pi.same_page("example.com/shop", "http://example.com/shop", rules))
                self.assertTrue(pi.same_page("http://example.com/shop", "https://EXAMPLE.com/shop", rules))
        self.assertNotEqual(crawl_scans.page_url("example.com/shop"), crawl_scans.page_url("http://example.com/shop"))
        self.assertEqual(crawl_scans.page_url("example.com/shop/"), ("", "example.com/shop"))
        self.assertEqual(crawl_scans.page_url("http://Example.com/Shop/"), ("example.com", "/shop"))
        self.assertFalse(old_landed_same("example.com/shop", "http://example.com/shop"))

    def test_the_redirect_check_is_the_landed_rule(self):
        """PageCrawl._redirect: a page landed at its asked address (case, index page, trailing slash aside)
        is no redirect; another host or path, or a scheme-less asked address, is."""

        def redirect(landed, asked):
            crawl = crawler.PageCrawl.__new__(crawler.PageCrawl)
            crawl.page_config, crawl.config, crawl.landed_url = {"url": asked}, {}, landed
            return crawl._redirect()

        self.assertIsNone(redirect("https://example.com/Shop/index.html?x=1", "https://EXAMPLE.com/shop"))
        self.assertEqual(redirect("https://example.com/login", "https://example.com/shop"),
                         "https://example.com/login")
        self.assertEqual(redirect("https://example.com/shop", "example.com/shop"), "https://example.com/shop")
        for landed in CORPUS:
            for asked in CORPUS:
                self.assertEqual(redirect(landed, asked) is None, old_landed_same(landed, asked) if landed and asked
                                 else True, (landed, asked))

    def test_the_route_identity_parts(self):
        self.assertEqual(pi.page_parts("https://example.com/app/#/a/b/", pi.RECORDED_PAGE).fragment, "/a/b/")
        self.assertEqual(pi.page_parts("https://example.com/app/#/a/b/", pi.SITE_PAGE.but(routes=True)).fragment,
                         "/a/b")
        self.assertEqual(pi.page_parts("https://example.com/app/#top", pi.SITE_PAGE.but(routes=True)).fragment, "")

    def test_a_crawl_config_gives_its_rules(self):
        rules = pi.site_rules({"start_url": "https://example.com/app#/home", "ignore_query_params": ["s"],
                               "site": {"keep_query_params": ["id"], "similar_urls": False, "hash_routes": True}})
        # GAP-09: routes count by their leads ('#/', '#!/'; a crawl may learn a bare '#orders' too)
        self.assertEqual((rules.routes, rules.ignore, rules.keep, rules.query),
                         (("/", "!/"), ("s",), ("id",), "values"))
        # BUG-58: a route start URL alone does not make routes pages.
        self.assertFalse(pi.site_rules({"start_url": "https://example.com/app#/home"}).routes)


def recorded_outputs():
    """Crawl output folders (with a site.json) of this machine, or []."""

    roots = []
    if os.environ.get("QE_RECORDED_CRAWLS"):
        roots.append(Path(os.environ["QE_RECORDED_CRAWLS"]))
    roots.append(AGENT / "output" / "crawl")
    try:
        common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=AGENT, capture_output=True,
                                text=True, timeout=20).stdout.strip()
        if common:
            roots.append((AGENT / common).resolve().parent / "agent" / "output" / "crawl")
    except (OSError, subprocess.SubprocessError):
        pass
    for root in roots:
        if root.is_dir():
            found = [child for child in sorted(root.iterdir()) if (child / "site.json").is_file()]
            if found:
                return found
    return []


def recorded_urls(output, most=4000):
    """Addresses of one recorded crawl output: site.json, then its reports' entry URLs and links, its states."""

    urls = []
    try:
        site = json.loads((output / "site.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        site = []
    for entry in site if isinstance(site, list) else []:
        if isinstance(entry, dict):
            urls += [entry.get("url"), entry.get("from"), entry.get("redirected_to")]
    for folder in sorted(p for p in output.iterdir() if p.is_dir())[:300]:
        try:
            report = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))
            states = json.loads((folder / "states.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        urls += [report.get("entry_url")] + list(report.get("links") or [])[:40]
        urls += [s.get("url") for s in states[:20] if isinstance(s, dict)]
    return list(dict.fromkeys(u for u in urls if isinstance(u, str)))[:most]


class TestRecordedOutputs(unittest.TestCase):
    """On recorded crawl outputs (read only): the identities and the grouping of site.json do not change."""

    @classmethod
    def setUpClass(cls):
        cls.outputs = recorded_outputs()
        if not cls.outputs:
            raise unittest.SkipTest("no recorded crawl output on this machine (QE_RECORDED_CRAWLS)")

    def test_recorded_addresses_keep_their_identities(self):
        for output in self.outputs:
            urls = recorded_urls(output)
            self.assertTrue(urls or output, output)
            assert_same_as_before(self, urls)

    def test_recorded_outputs_under_their_own_configs(self):
        configs = AGENT / "crawl_configs"
        for output in self.outputs:
            config_file = configs / f"{output.name}.json"
            if not config_file.is_file():
                continue
            config = json.loads(config_file.read_text(encoding="utf-8"))
            new, old = crawler._key_function(config), old_key_function(config)
            for url in recorded_urls(output):
                self.assertEqual(new(url), old(url), (output.name, url))


# ============================================================
# The recording reader (recording_reader.page_key): RECORDED_PAGE
# ============================================================

def generated_addresses(count=20000, seed=18):
    """Many addresses made of parts that matter to a page identity: schemes (none, odd ones), hosts (case,
    ports, user info), paths (case, index pages, trailing and doubled slashes, matrix params, escapes, dots),
    queries and #parts (anchors, routes, empty). Every combination of a small set, then random ones."""

    import itertools
    import random

    schemes = ["https://", "HTTP://", "", "//", "file:///", "mailto:", "javascript:"]
    hosts = ["example.com", "Example.COM", "example.com:8080", "u:p@example.com", "127.0.0.1:9", ""]
    paths = ["", "/", "/shop", "/Shop/", "/shop//", "/shop/index.html", "/a/b;m=1/c", "/caf%C3%A9/",
             "/a/./b/../c", "/checkout/step-2", "/x.html", "//", "/a b/"]
    queries = ["", "?", "?a=1", "?a=1&b=2", "?utm_source=x", "?q=a+b#"]
    fragments = ["", "#", "#top", "#/orders", "#/orders/", "#!/a", "#/", "#shipping?x=1", "#%2Fa"]
    urls = ["".join(parts) for parts in itertools.product(schemes[:4], hosts[:3], paths, queries[:3], fragments)]
    rng = random.Random(seed)
    alphabet = "aAbB/.;:?#&=%_-~!@0123456789 "
    while len(urls) < count:
        pick = [rng.choice(schemes), rng.choice(hosts), rng.choice(paths), rng.choice(queries), rng.choice(fragments)]
        if rng.random() < 0.4:
            pick[rng.randrange(5)] += "".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 8)))
        urls.append("".join(pick))
    return list(dict.fromkeys(urls))


def recording_files():
    """*.recording.json of this machine: QE_RECORDINGS, else agent/input/Recording of this checkout or of the
    main checkout of this repository (read only), each folder with its sub-folders; none: []."""

    roots = []
    if os.environ.get("QE_RECORDINGS"):
        roots.append(Path(os.environ["QE_RECORDINGS"]))
    roots.append(AGENT / "input" / "Recording")
    try:
        common = subprocess.run(["git", "rev-parse", "--git-common-dir"], cwd=AGENT, capture_output=True,
                                text=True, timeout=20).stdout.strip()
        if common:
            roots.append((AGENT / common).resolve().parent / "agent" / "input" / "Recording")
    except (OSError, subprocess.SubprocessError):
        pass
    for root in roots:
        found = sorted(root.rglob(recording_reader.RECORDING_GLOB)) if root.is_dir() else []
        if found:
            return found
    return []


class TestRecordingReader(unittest.TestCase):
    """recording_reader.page_key is page_identity's RECORDED_PAGE: the same keys as the former code."""

    def test_the_recording_reader_keys_pages_by_the_recorded_rules(self):
        """The recording reader holds no URL rule of its own: changing RECORDED_PAGE changes its pages."""

        url = "https://example.com/Shop/#Shipping"
        self.assertEqual(recording_reader.page_key(url), ("/Shop", "Shipping"))
        lower = pi.RECORDED_PAGE.but(path_case="lower")
        from unittest import mock
        with mock.patch.object(pi, "RECORDED_PAGE", lower):
            self.assertEqual(recording_reader.page_key(url), ("/shop", "Shipping"))

    def test_generated_addresses_keep_their_keys(self):
        urls = generated_addresses()
        self.assertGreater(len(urls), 15000)
        different = [url for url in urls if recording_reader.page_key(url) != old_recorded_page(url)]
        self.assertEqual(different, [])
        self.assertEqual(recording_reader.page_key(None), old_recorded_page(None))

    def test_recorded_journeys_do_not_change(self):
        """Every recording of this machine (read only) gives the same keys for its events and the same journey
        with the former page_key in place of the new one."""

        files = recording_files()
        if not files:
            self.skipTest("no recording on this machine (QE_RECORDINGS)")
        from unittest import mock
        checked = 0
        for file in files:
            try:
                recording = recording_reader.read_recording(file)
            except (OSError, ValueError):
                continue
            if not recording_reader.is_recording(recording):
                continue
            events = recording.get("events") or []
            for event in events:
                self.assertEqual(recording_reader.page_key(event.get("url")), old_recorded_page(event.get("url")),
                                 (file.name, event.get("url")))
            start = recording_reader._start_event(recording)
            if not start or not start.get("url"):
                continue
            config = {"app": "app", "start_url": start["url"], "deny_actions": []}
            new = recording_reader.recording_journey(recording, config, "journey")      # the crawler's selectors
            with mock.patch.object(recording_reader, "page_key", old_recorded_page):
                old = recording_reader.recording_journey(recording, config, "journey")
            self.assertEqual(json.dumps(new, sort_keys=True, default=str), json.dumps(old, sort_keys=True, default=str),
                             file.name)
            checked += 1
        self.assertGreater(checked, 0)


if __name__ == "__main__":
    unittest.main()
