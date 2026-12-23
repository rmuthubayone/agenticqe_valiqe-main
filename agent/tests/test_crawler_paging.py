"""
Lazy loading and paging (GAP-10): a list that loads more rows on scroll is scrolled while it grows (bounded,
limits.scroll_rounds turns it off); every page of a list (?page=3) is one page, its other pages recorded so a
test can go to the next page or to page 3; a "Load more" is recorded as a way to reveal more of the same list,
clicked a bounded number of times. The words are data (crawl_words.json, a config's "words" adds its own).

Local pages only (agent/tests/fixtures/pages/paging, served on 127.0.0.1); nothing outside is opened.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawler_paging -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
import page_names  # noqa: E402
from page_identity import page_identity, site_rules  # noqa: E402

PAGES = os.path.join(os.path.dirname(__file__), "fixtures", "pages")
BASE = "http://127.0.0.1:9/paging/list.html"


def link(key, text, href, **attributes):
    """A scanned link as the recorder writes it (nested under "element")."""

    return {"key": key, "element": {"tag": "a", "role": "link", "accessibleName": text, "text": text,
                                    "attributes": {"href": href, "id": key, **attributes}, "cssPath": f"#{key}"}}


def list_scan(*links):
    return {"meta": {"url": BASE}, "elements": [
        {"key": "h", "element": {"tag": "h1", "role": "heading", "accessibleName": "Records", "text": "Records",
                                 "attributes": {}, "cssPath": "#h"}}, *links]}


class TestOnePageForEveryPageOfAList(unittest.TestCase):

    def key(self, url, config=None):
        return page_identity(url, site_rules(config or {}))

    def test_every_page_of_a_list_is_the_lists_page(self):
        self.assertEqual(self.key(BASE + "?page=2"), self.key(BASE))
        self.assertEqual(self.key(BASE + "?page=3&offset=40"), self.key(BASE))
        self.assertEqual(self.key(BASE + "?Page=3"), self.key(BASE), "any letter case")
        self.assertEqual(crawler.page_key(BASE + "?page=2"), crawler.page_key(BASE))

    def test_also_when_query_values_count(self):
        config = {"site": {"similar_urls": False}}
        self.assertEqual(self.key(BASE + "?page=2", config), self.key(BASE, config))
        self.assertNotEqual(self.key(BASE + "?q=lamps", config), self.key(BASE, config))

    def test_a_page_parameter_naming_content_is_not_paging(self):
        self.assertNotEqual(self.key(BASE + "?page=about"), self.key(BASE))

    def test_a_config_adds_its_own_paging_parameter(self):
        config = {"words": {"paging_params": ["pagina"]}}
        self.assertNotEqual(self.key(BASE + "?pagina=2"), self.key(BASE))
        self.assertEqual(self.key(BASE + "?pagina=2", config), self.key(BASE, config))
        self.assertNotIn("pagina", page_names.word_lists()["paging_params"], "the defaults stay as they were")


class TestPagingOfAScan(unittest.TestCase):

    def scan(self):
        return list_scan(link("all", "All records", "list.html"),
                         link("p1", "1", "list.html"),
                         link("p2", "2", "list.html?page=2"),
                         link("p3", "3", "list.html?page=3"),
                         link("forward", "Next", "list.html?page=2"),
                         link("detail", "Record 1", "detail.html?id=1"),
                         link("other", "2", "other.html?page=2"))

    def test_the_other_pages_and_the_next_page_are_recorded(self):
        paging = crawler.paging_of(self.scan(), BASE)
        self.assertEqual(paging["param"], "page")
        self.assertIsNone(paging["current"], "the first page")
        self.assertEqual(paging["pages"], ["1", "2", "3"])
        self.assertEqual(paging["next"]["name"], "Next")
        self.assertTrue(paging["next"]["url"].endswith("list.html?page=2"))
        self.assertIsNone(paging["previous"])
        self.assertEqual({link["name"] for link in paging["links"]}, {"1", "2", "3", "Next"},
                         "a link away from the list, or to it under another name, is not a page of it")
        three = [link for link in paging["links"] if link["value"] == "3"][0]
        self.assertTrue(three["url"].endswith("?page=3") and three["selector"], three)

    def test_on_a_later_page_the_next_page_is_the_one_after_it(self):
        scan = list_scan(link("prev", "‹", "list.html?page=1"), link("p3", "3", "list.html?page=3"),
                         link("p4", "4", "list.html?page=4"))
        paging = crawler.paging_of(scan, BASE + "?page=2")
        self.assertEqual(paging["current"], "2")
        self.assertEqual(paging["previous"]["value"], "1")
        self.assertEqual(paging["next"]["value"], "3", "no link named Next: the number after this page's")

    def test_broad_names_page_a_list_only_beside_paging_controls(self):
        """ARC-46: ?start=10 / ?skip=5 / ?offset=40 / ?p=2 mean paging only when the page shows paging controls."""
        for query in ("start=10", "skip=5", "offset=40", "p=2"):
            alone = list_scan(link("more", "Older", f"list.html?{query}"))
            self.assertIsNone(crawler.paging_of(alone, BASE), f"{query}: no paging control on the page")
            beside = list_scan(link("more", "Older", f"list.html?{query}"), link("forward", "Next", "list.html?page=2"))
            found = crawler.paging_of(beside, BASE)
            self.assertIn(query.split("=")[1], found["pages"], f"{query}: a Next link is on the page")
        # a project can name its own broad word
        words = crawler.words_of({"words": {"paging_params": ["page", "cursor"], "paging_params_broad": ["cursor"]}})
        self.assertIsNone(crawler.paging_of(list_scan(link("c", "Older", "list.html?cursor=7")), BASE, words))

    def test_a_page_without_page_links_has_no_paging(self):
        self.assertIsNone(crawler.paging_of(list_scan(link("detail", "Record 1", "detail.html?id=1")), BASE))

    def test_next_words_are_data_a_config_extends(self):
        scan = list_scan(link("p2", "2", "list.html?page=2"), link("p3", "3", "list.html?page=3"),
                         link("fwd", "Siguiente", "list.html?page=3"))
        self.assertEqual(crawler.paging_of(scan, BASE)["next"]["value"], "2")
        words = crawler.words_of({"words": {"next_page": ["siguiente"]}})      # the call's config's (NEW-192)
        self.assertEqual(crawler.paging_of(scan, BASE, words)["next"]["name"], "Siguiente")

    def test_only_the_next_page_is_opened_and_only_from_the_first_page(self):
        config = {"start_url": BASE, "allowed_domains": ["127.0.0.1"]}
        first = {a["target"]["element"]["attributes"]["id"]: d
                 for a, d in crawler.candidate_actions(self.scan(), config, BASE)}
        self.assertEqual(first["forward"], "act")
        for key in ("p1", "p2", "p3"):
            self.assertEqual(first[key], "skip:another page of the list (recorded)", key)
        self.assertEqual(first["all"], "act", "not a page of the list")
        later = {a["target"]["element"]["attributes"]["id"]: d
                 for a, d in crawler.candidate_actions(self.scan(), config, BASE + "?page=2")}
        for key in ("p1", "p2", "p3", "forward"):
            self.assertEqual(later[key], "skip:another page of the list (recorded)", key)


class TestAProjectsWordsReachEveryUse(unittest.TestCase):
    """GAP-10: a crawl config's own "words" reach paging, "Load more" and page identity as they are passed, in any
    process (a worker, a page scanned alone, the page summary); no process keeps lists of its own (NEW-202)."""

    CONFIG = {"words": {"paging_params": ["pagina"], "next_page": ["siguiente"], "show_more": ["cargar más"]}}

    def test_paging_of_and_candidate_actions_take_the_configs_words(self):
        scan = list_scan(link("p2", "2", "list.html?pagina=2"), link("fwd", "Siguiente", "list.html?pagina=2"))
        self.assertIsNone(crawler.paging_of(scan, BASE), "the defaults know no 'pagina'")
        paging = crawler.paging_of(scan, BASE, crawler.words_of(self.CONFIG))
        self.assertEqual((paging["param"], paging["next"]["name"]), ("pagina", "Siguiente"))
        config = {**self.CONFIG, "start_url": BASE, "allowed_domains": ["127.0.0.1"]}
        decided = {a["target"]["element"]["attributes"]["id"]: d for a, d in crawler.candidate_actions(scan, config,
                                                                                                         BASE)}
        self.assertEqual(decided["p2"], "skip:another page of the list (recorded)")

    def test_show_more_and_reveal_more_take_the_configs_words(self):
        from types import SimpleNamespace
        words = crawler.words_of(self.CONFIG)
        self.assertFalse(crawler.is_show_more("Cargar más"))
        self.assertTrue(crawler.is_show_more("Cargar más", words))
        transitions = [{"from_state": "s1", "to_state": "s2", "status": "ok",
                        "action": {"type": "click", "name": "Cargar más", "selector": "#more"},
                        "effects": {"added": ["a"], "left_page": False}}]
        self.assertEqual(crawler.reveal_more(transitions), [])
        self.assertEqual(len(crawler.reveal_more(transitions, words)), 1)
        more = {"type": "click", "target": {"element": {"key": "m", "tag": "button", "accessibleName": "Cargar más",
                                                        "attributes": {"id": "more"}, "cssPath": "#more"}}}
        crawl = SimpleNamespace(show_more_selectors=set(), _limit=lambda name: 0, words=words)
        decided = crawler.PageCrawl._show_more_bounded(crawl, [(more, "act")], {"path": []})
        self.assertEqual(crawl.show_more_selectors, {crawler.element_selector(more["target"]["element"])},
                         "the project's 'Load more' is bounded as one")
        self.assertEqual(len(decided), 1)

    def test_page_key_and_the_page_summary_take_the_crawls_words(self):
        words = crawler.words_of(self.CONFIG)
        self.assertNotEqual(crawler.page_key(BASE + "?pagina=2"), crawler.page_key(BASE))
        self.assertEqual(crawler.page_key(BASE + "?pagina=2", words=words), crawler.page_key(BASE, words=words))
        out = Path(tempfile.mkdtemp())
        try:
            self.assertEqual(crawler.crawl_words(out)["paging_params"], crawler.words_of({})["paging_params"])
            crawler.remember_words(out, self.CONFIG)
            self.assertIn("pagina", crawler.crawl_words(out)["paging_params"],
                          "kept beside the crawl: a later process (a page scanned alone) reads them")
            (out / "site.json").write_text(json.dumps([{"folder": "list", "url": BASE, "status": "crawled"}]),
                                           encoding="utf-8")
            crawler._write_page_summary(out, {"detail": {"link_urls": [BASE + "?pagina=3"]}})
            summary = json.loads((out / "page_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["detail"]["links_to"], ["list"], "?pagina=3 is the list's page")
        finally:
            shutil.rmtree(out, ignore_errors=True)


class TestShowMore(unittest.TestCase):

    def test_show_more_names(self):
        for name in ("Load more", "Show more results", "load  MORE (24)", "View all results"):
            self.assertTrue(crawler.is_show_more(name), name)
        for name in ("Download more", "More", "Loading", "", None):
            self.assertFalse(crawler.is_show_more(name), name)

    def test_a_config_adds_its_own_words(self):
        config = {"words": {"show_more": ["cargar más"]}}
        self.assertFalse(crawler.is_show_more("Cargar más"))
        self.assertTrue(crawler.is_show_more("Cargar más", crawler.words_of(config)))
        self.assertFalse(crawler.is_show_more("Cargar más"), "NEW-192: a config read before is not a call's words")

    def test_a_load_more_that_added_items_is_recorded(self):
        transitions = [
            {"from_state": "s1", "to_state": "s2", "status": "ok",
             "action": {"type": "click", "name": "Load more", "selector": "#more"},
             "effects": {"added": ["a", "b"], "left_page": False}},
            {"from_state": "s1", "to_state": "s1", "status": "no_change",
             "action": {"type": "click", "name": "Show more", "selector": "#show"}, "effects": {"added": []}},
            {"from_state": "s1", "to_state": "s3", "status": "ok",
             "action": {"type": "click", "name": "Sort", "selector": "#sort"}, "effects": {"added": ["c"]}},
        ]
        self.assertEqual(crawler.reveal_more(transitions),
                         [{"from_state": "s1", "to_state": "s2", "control": "Load more", "selector": "#more",
                           "added": 2}])


    def test_load_more_is_clicked_again_a_bounded_number_of_times(self):
        from types import SimpleNamespace

        more = {"type": "click", "target": {"element": {"key": "m", "tag": "button", "accessibleName": "Load more",
                                                        "attributes": {"id": "more"}, "cssPath": "#more"}}}
        sort = {"type": "click", "target": {"element": {"key": "s", "tag": "button", "accessibleName": "Sort",
                                                        "attributes": {"id": "sort"}, "cssPath": "#sort"}}}
        crawl = SimpleNamespace(show_more_selectors=set(), _limit=lambda name: 2, words=crawler.words_of({}))
        css = crawler.element_selector(more["target"]["element"])
        bounded = crawler.PageCrawl._show_more_bounded

        def decisions(path):
            return [d for _, d in bounded(crawl, [(more, "act"), (sort, "act")], {"path": path})]

        click = {"type": "click", "target": {"css": css}}
        self.assertEqual(decisions([]), ["act", "act"])
        self.assertEqual(decisions([click]), ["act", "act"])
        self.assertEqual(decisions([click, click]), ["skip:shows more of the list again (recorded)", "act"])


class QuietHandler(SimpleHTTPRequestHandler):

    hits = []

    def do_GET(self):
        QuietHandler.hits.append(self.path)
        super().do_GET()

    def log_message(self, *args):
        pass


class BrowserCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=PAGES))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crawler_paging_"))
        QuietHandler.hits = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def open(self, page):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.addCleanup(context.close)
        tab = context.new_page()
        tab.goto(f"{self.base}/paging/{page}")
        return tab

    def crawl(self, page, **limits):
        config = {
            "app": "paging", "start_url": f"{self.base}/paging/{page}", "allowed_domains": ["127.0.0.1"],
            "viewport": {"width": 1280, "height": 800},
            "limits": {"max_states_per_page": 10, "max_actions_per_state": 12, "max_depth": 4,
                       "max_minutes_per_page": 3, "action_timeout_ms": 5000, **limits},
            "inputs": {}, "pages": [{"name": "page", "reach": []}],
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        reports = list((self.tmp / "run").rglob("crawl_report.json"))
        self.assertEqual(len(reports), 1, reports)
        folder = reports[0].parent
        return (json.loads(reports[0].read_text(encoding="utf-8")),
                json.loads((folder / "transitions.json").read_text(encoding="utf-8")))


class TestLoadOnScroll(BrowserCase):

    def entries(self, tab):
        return tab.locator("#feed a").count()

    def test_a_list_growing_on_scroll_is_scrolled_while_it_grows(self):
        tab = self.open("feed.html")
        self.assertEqual(self.entries(tab), 10)
        self.assertEqual(crawler.load_on_scroll(tab, 5, 1000), 3, "three more loads, then it stops growing")
        self.assertEqual(self.entries(tab), 40)
        self.assertEqual(tab.evaluate("scrollY"), 0, "back at the top")

    def test_the_rounds_are_bounded_and_zero_turns_it_off(self):
        tab = self.open("feed.html")
        self.assertEqual(crawler.load_on_scroll(tab, 2, 1000), 2)
        self.assertEqual(self.entries(tab), 30)
        tab = self.open("feed.html")
        self.assertEqual(crawler.load_on_scroll(tab, 0, 1000), 0)
        self.assertEqual(self.entries(tab), 10)

    def test_a_list_growing_inside_a_scroll_panel_is_scrolled_too(self):
        """ARC-46: the page itself does not scroll; the panel's list grows at its end, twice."""
        tab = self.open("panel.html")
        self.assertEqual(tab.locator("#panel a").count(), 10)
        self.assertEqual(crawler.load_on_scroll(tab, 5, 1000), 2)
        self.assertEqual(tab.locator("#panel a").count(), 30)
        self.assertEqual(tab.evaluate("document.getElementById('panel').scrollTop"), 0, "the panel is back at the top")

    def test_a_page_no_taller_than_its_window_is_not_scrolled(self):
        self.assertEqual(crawler.load_on_scroll(self.open("list.html"), 5, 1000), 0)

    def test_a_crawl_finds_the_rows_loaded_on_scroll(self):
        report, _ = self.crawl("feed.html")
        self.assertEqual(report["lazy_loading"], {"grows_on_scroll": True, "rounds": 3})
        self.assertIn(f"{self.base}/paging/entry.html?id=40", report["links"] or [],
                      "a row loaded on scroll is in the crawl")

    def test_the_setting_turns_it_off(self):
        report, _ = self.crawl("feed.html", scroll_rounds=0)
        self.assertIsNone(report["lazy_loading"])
        self.assertNotIn(f"{self.base}/paging/entry.html?id=40", report["links"] or [])


class TestPagingAndLoadMoreInACrawl(BrowserCase):

    def test_a_list_with_pages_and_load_more(self):
        report, transitions = self.crawl("list.html")
        paging = report["paging"]
        self.assertEqual(paging["param"], "page")
        self.assertEqual(paging["pages"], ["2", "3"])
        self.assertEqual(paging["next"]["name"], "Next")
        self.assertTrue(paging["next"]["url"].endswith("/paging/list.html?page=2"))
        self.assertEqual(report["lazy_loading"], {"grows_on_scroll": False, "rounds": 0})
        self.assertFalse([hit for hit in QuietHandler.hits if "page=3" in hit],
                         "page 3 is recorded, not opened")
        more = report["reveal_more"]
        self.assertTrue(more and more[0]["control"] == "Load more" and more[0]["added"] >= 5, more)
        clicks = [t for t in transitions if (t.get("action") or {}).get("name") == "Load more"]
        self.assertLessEqual(len(clicks), crawler.PAGE_LIMITS["max_show_more"] + 1,
                             "Load more is clicked a bounded number of times")
        skipped = report["skipped"]
        self.assertTrue(any("another page of the list" in key for key in skipped), skipped)


if __name__ == "__main__":
    unittest.main()
