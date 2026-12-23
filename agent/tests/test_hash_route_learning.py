"""GAP-49: learned '#' routes: a fragment seen only to scroll is never a page, and route learning goes on to the
next pages with '#' links while none has shown a route (no browser: the crawler's decisions)."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
from test_crawler_gaps import element  # noqa: E402

PAGE = "http://127.0.0.1:9/app.html"
BASE = {"start_url": PAGE, "allowed_domains": ["127.0.0.1"]}
SCAN = {"elements": [element("a1", "a", "Pricing", role="link", attributes={"href": "#pricing"}),
                     element("a2", "a", "Orders", role="link", attributes={"href": "#orders"})]}


class AnchorTests(unittest.TestCase):
    def test_a_fragment_learned_as_an_anchor_is_not_queued_as_a_page(self):
        learned = {"leads": [""], "routes": ["orders"], "anchors": ["pricing"], "probed": 2}
        config = {**BASE, "_hash_routes": learned}
        decisions = {a["target"]["element"]["key"]: d for a, d in crawler.candidate_actions(SCAN, config, PAGE)}
        self.assertEqual(decisions["a1"], "skip:in-page anchor")
        self.assertEqual(decisions["a2"], "link", "a real route still is a page")
        links = crawler.scan_links(SCAN, PAGE, routes=crawler.hash_routes(config),
                                   anchors=crawler.learned_anchors(config))
        self.assertEqual(links, [PAGE + "#orders"])


class LearnMoreThanOnePageTests(unittest.TestCase):
    def crawl(self, answers, cap=None):
        site = {} if cap is None else {"hash_route_pages": cap}
        state = {"run_state": {}, "config": {**BASE, "site": site}, "page_config": {}, "page": object(),
                 "allow_writes": False, "_timed": lambda name, fn, *a, **k: fn(*a, **k)}
        crawl = SimpleNamespace(**state)
        with crawl_patch.object(crawler, "learn_hash_routes", side_effect=answers):
            for _ in answers:
                crawler.PageCrawl._learn_routes(crawl, SCAN)
        return crawl

    def test_a_later_page_that_shows_a_route_is_learned_from(self):
        only_anchors = {"leads": [], "routes": [], "anchors": ["top"], "probed": 1}
        route = {"leads": [""], "routes": ["orders"], "anchors": [], "probed": 1}
        crawl = self.crawl([only_anchors, route])
        self.assertEqual(crawl.config["_hash_routes"]["leads"], [""])
        self.assertEqual(crawl.config["_hash_routes"]["anchors"], ["top"], "what the first page showed is kept")

    def test_probing_stops_at_the_cap(self):
        none = {"leads": [], "routes": [], "anchors": ["x"], "probed": 1}
        crawl = self.crawl([dict(none), dict(none)], cap=2)
        self.assertIsNotNone(crawl.run_state["hash_routes"], "after the cap it is decided: no routes")
        self.assertEqual(crawl.run_state["hash_route_pages"], 2)


if __name__ == "__main__":
    unittest.main()
