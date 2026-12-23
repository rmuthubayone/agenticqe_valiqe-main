r"""
Tests for M3 (page loop), M4 (all pages, scan library, orchestrator crawl)
and M5 (site mode) of the crawler, against local pages
(agent/tests/fixtures/pages) served by a local HTTP server that logs the
requests it gets.

Run with:
    .venv\Scripts\python.exe -m unittest discover -s agent\tests -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from functools import partial
from unittest import mock
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402

PAGES = os.path.join(os.path.dirname(__file__), "fixtures", "pages")
DRIFT_WORDS = ["Apple", "Banana", "Cherry", "Damson", "Elder", "Fig", "Grape", "Hazel"]


class LoggingHandler(SimpleHTTPRequestHandler):
    """Serves the fixture pages; /clicked?... records a click the page reported."""

    hits = []
    busy = 0   # answer this many loads of /busy.html with 429 (Retry-After: 1)
    robots = None   # robots.txt text to serve (None: 404)
    drift = 0       # /drift-word requests so far

    def do_GET(self):
        LoggingHandler.hits.append(self.path)
        if self.path.startswith("/clicked"):
            self.send_response(204)
            self.end_headers()
            return
        if self.path in ("/shop/checkout.html", "/shop/payment.html") and "cart=1" not in (self.headers.get("Cookie") or ""):
            self.send_response(302)                               # no cart: like a real shop
            self.send_header("Location", "/shop/cart-empty.html")
            self.end_headers()
            return
        if self.path.startswith("/account/") and not self.path.startswith(("/account/login.html", "/account/signout.html"))                 and "auth=" not in (self.headers.get("Cookie") or ""):
            self.send_response(302)                               # not signed in: the login page
            self.send_header("Location", "/account/login.html")
            self.end_headers()
            return
        if self.path == "/drift-word":                          # another word on each request (S4)
            LoggingHandler.drift += 1
            self._send_text(DRIFT_WORDS[LoggingHandler.drift % len(DRIFT_WORDS)], "text/plain")
            return
        if self.path == "/opener-shown":                        # the opener until a panel button was clicked
            self._send_text("no" if any(h.startswith("/clicked?") for h in LoggingHandler.hits) else "yes", "text/plain")
            return
        if self.path == "/variant-word":                        # one name until the page is acted on, then another
            self._send_text("Summer sale" if any(h.startswith("/clicked?") for h in LoggingHandler.hits) else "Spring sale",
                            "text/plain")
            return
        if self.path == "/guard.html" and "flagged=1" in (self.headers.get("Cookie") or ""):
            self.send_response(403)                               # a bot check refusing the session (R2)
            self.end_headers()
            return
        if self.path == "/robots.txt" and LoggingHandler.robots is not None:
            self._send_text(LoggingHandler.robots, "text/plain")
            return
        if self.path == "/types/sitemap-pages.xml":
            text = Path(PAGES, "types", "sitemap-pages.xml").read_text(encoding="utf-8")
            self._send_text(text.replace("BASE", f"http://{self.headers.get('Host')}"), "application/xml")
            return
        if self.path == "/broken.html":                         # a page whose own server code fails, every time
            self.send_response(500)
            self.end_headers()
            return
        if self.path == "/busy.html":
            if LoggingHandler.busy > 0:
                LoggingHandler.busy -= 1
                self.send_response(429)
                self.send_header("Retry-After", "1")
                self.end_headers()
                return
            self.path = "/other.html"   # served once the server is no longer busy
        super().do_GET()

    def _send_text(self, text, content_type):
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CrawlTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(LoggingHandler, directory=PAGES))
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
        self.tmp = Path(tempfile.mkdtemp(prefix="crawl_test_"))
        LoggingHandler.hits = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def config(self, **extra):
        config = {
            "app": "fixture",
            "start_url": f"{self.base}/states.html",
            "allowed_domains": ["127.0.0.1"],
            "viewport": {"width": 1280, "height": 800},
            "limits": {"max_states_per_page": 20, "max_actions_per_state": 20, "max_depth": 1,
                       "max_minutes_per_page": 5, "action_timeout_ms": 8000},
            "deny_actions": ["delete"],
            "inputs": {},
            "pages": [{"name": "states", "reach": []}],
        }
        config.update(extra)
        return config

    def crawl_page(self, config, folder="run"):
        reports = crawler.crawl_pages(config, self.tmp / folder, browser=self.browser)
        page_dir = self.tmp / folder / crawler._slug(config["pages"][0]["name"])
        states = json.loads((page_dir / "states.json").read_text(encoding="utf-8"))
        transitions = json.loads((page_dir / "transitions.json").read_text(encoding="utf-8"))
        return reports[0], states, transitions, page_dir


# ---------------------------------------------------------------
# M3: the page loop
# ---------------------------------------------------------------

class TestPageLoop(CrawlTestCase):

    def test_states_and_transitions_of_one_page(self):
        report, states, transitions, page_dir = self.crawl_page(self.config())

        self.assertTrue(report["finished"], report["error"])
        # root, Details tab selected, box ticked, help dialog open
        self.assertEqual(len(states), 4, [s["title"] for s in states])
        self.assertEqual(len({s["state_id"] for s in states}), 4)
        by_name = {t["action"].get("name"): t for t in transitions if t["from_state"] == states[0]["state_id"]}
        self.assertEqual(by_name["Details"]["status"], "ok")
        self.assertTrue(by_name["Open help"]["effects"]["dialog_opened"])
        self.assertEqual(by_name["Overview"]["status"], "no_change")
        for state in states:
            self.assertTrue((page_dir / state["scan"]).exists())
            self.assertTrue((page_dir / state["screenshot"]).exists())

    def test_denied_action_is_never_performed(self):
        _, _, transitions, _ = self.crawl_page(self.config())

        denied = [t for t in transitions if t["status"] == "skipped" and t["reason"].startswith("denied")]
        self.assertTrue(denied)
        self.assertEqual({t["action"]["name"] for t in denied}, {"Delete account"})
        self.assertFalse([hit for hit in LoggingHandler.hits if hit.startswith("/clicked")])

    def test_links_external_and_other_pages(self):
        report, _, transitions, _ = self.crawl_page(self.config())

        external = [t for t in transitions if t["status"] == "skipped" and t["reason"] == "external"]
        links = [t for t in transitions if t["status"] == "link"]
        self.assertEqual({t["action"]["name"] for t in external}, {"Partner site"})
        self.assertEqual({t["effects"]["url"] for t in links}, {f"{self.base}/other.html"})
        self.assertIn(f"{self.base}/other.html", report["links"])
        self.assertFalse([hit for hit in LoggingHandler.hits if hit.startswith("/other.html")],
                         "a link to another page was clicked")

    def test_deeper_states_are_restored_and_explored(self):
        report, states, transitions, _ = self.crawl_page(self.config(limits={
            "max_states_per_page": 20, "max_actions_per_state": 20, "max_depth": 2,
            "max_minutes_per_page": 5, "action_timeout_ms": 8000}))

        known = {s["state_id"] for s in states}
        performed = [t for t in transitions if t["status"] in ("ok", "no_change", "restyled")]
        self.assertFalse([t for t in transitions if t["status"] == "failed"])
        self.assertTrue(all(t["from_state"] in known and t["to_state"] in known for t in performed))
        self.assertTrue({"cheap", "replay"} & {t.get("restore") for t in performed})
        # tab x checkbox combinations at least: 4, plus dialog states
        self.assertGreaterEqual(len(states), 6)
        self.assertTrue(all(s["depth"] <= 2 for s in states))

    def test_same_config_gives_the_same_states(self):
        _, first, _, _ = self.crawl_page(self.config(), folder="one")
        _, second, _, _ = self.crawl_page(self.config(), folder="two")

        self.assertEqual([s["state_id"] for s in first], [s["state_id"] for s in second])

    def test_missing_page_is_an_error(self):
        report, _, _, _ = self.crawl_page(self.config(start_url=f"{self.base}/missing.html"))

        self.assertFalse(report["finished"])
        self.assertIn("HTTP 404", report["error"])

    def test_empty_page_is_an_error(self):
        report, _, _, _ = self.crawl_page(self.config(start_url=f"{self.base}/blank.html"))

        self.assertFalse(report["finished"])
        self.assertIn("empty", report["error"])


# ---------------------------------------------------------------
# M4: several pages, scan library, orchestrator crawl stage
# ---------------------------------------------------------------

class TestPagesAndLibrary(CrawlTestCase):

    def test_pages_by_url_and_by_reach_steps(self):
        config = self.config(pages=[
            {"name": "states", "reach": []},
            {"name": "other", "url": f"{self.base}/other.html"},
            {"name": "other_by_click", "reach": [{"type": "click", "target": {"text": "Other page"}}]},
        ])

        reports = crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)

        self.assertEqual([r["finished"] for r in reports], [True, True, True])
        other = json.loads((self.tmp / "run" / "other_by_click" / "states.json").read_text(encoding="utf-8"))
        self.assertEqual(other[0]["title"], "Other")

    def test_export_library_layout(self):
        crawler.crawl_pages(self.config(), self.tmp / "run", browser=self.browser)

        written = crawler.export_library(self.tmp / "run", self.tmp / "library")

        self.assertTrue(written)
        self.assertEqual({p.parent.name for p in written}, {"fixture_states"})
        scan = json.loads(written[0].read_text(encoding="utf-8"))
        self.assertEqual(scan["meta"]["page"], "fixture_states")
        self.assertEqual(written[0].name, "1.scan.json")

    def test_orchestrator_crawl_then_prune_and_merge(self):
        import orchestrator

        config_file = self.tmp / "config.json"
        # Named by the code: a local model, when one is up, would name the page ("states-list") and the
        # assertion below would depend on its answer.
        config_file.write_text(json.dumps(self.config(page_names={"names": "code", "type_names": "code"})),
                               encoding="utf-8")
        test_dir = self.tmp / "tests" / "fixture_test"
        test_dir.mkdir(parents=True)
        (test_dir / "test_case.json").write_text(json.dumps({
            "objective": "Open the states page and open the help dialog.",
            "steps": [{"step": 1, "action": "Click", "description": "Click Open help.",
                       "page": "fixture_states"}],
            "expected_results": [],
        }), encoding="utf-8")

        code = orchestrator.main([
            "--test-case", str(test_dir / "test_case.json"), "--out", str(self.tmp / "generated" / "fixture_test"),
            "--output-dir", str(self.tmp / "output"), "--crawl-config", str(config_file),
            "--crawl-out", str(self.tmp / "crawl"), "--stop-after", "merge", "--run", "none", "--framework", "shop", "--framework-targets", "robot", "--apps-dir", str(self.tmp / "Apps"),
        ])

        report = json.loads((self.tmp / "generated" / "fixture_test" / "run_report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, 0, report.get("error"))
        self.assertTrue(report["scans"])
        # The crawl output itself (its state graph picks the scans): the states page's scans.
        self.assertTrue(all(Path(scan).parent.parent.name == "states" and str(self.tmp / "crawl") in scan
                            for scan in report["scans"]))
        self.assertEqual(set(report["stages"]), {"expand", "route", "prune", "merge"})
        self.assertTrue((self.tmp / "generated" / "fixture_test" / "merged_elements.json").exists())


# ---------------------------------------------------------------
# M5: site mode
# ---------------------------------------------------------------

class TestSiteMode(CrawlTestCase):

    def site_config(self, **site):
        return self.config(
            app="shop", start_url=f"{self.base}/site/index.html", pages=[],
            limits={"max_states_per_page": 5, "max_actions_per_state": 5, "max_depth": 1,
                    "max_minutes_per_page": 3, "action_timeout_ms": 8000},
            site={"max_pages": 5, "max_pages_per_template": 2, **site},
        )

    def test_templates(self):
        self.assertEqual(crawler.page_template("https://x.test/catalogue/a-book_1000/index.html"),
                         "/catalogue/*/")
        self.assertEqual(crawler.page_template("https://x.test/catalogue/page-2.html"), "/catalogue/*.html")
        self.assertEqual(crawler.page_template("https://x.test/item/9/detail.html"), "/item/*/detail.html")
        self.assertEqual(crawler.page_template("https://x.test/about.html"), "/about.html")
        self.assertEqual(crawler.page_template("https://x.test/index.html"), "/")
        self.assertEqual(crawler.page_template("https://x.test/shop/index.html"),
                         crawler.page_template("https://x.test/shop/"))

    def test_index_page_is_the_folder(self):
        self.assertEqual(crawler._normal_url("https://x.test/index.html", []), crawler._normal_url("https://x.test/", []))
        self.assertEqual(crawler._normal_url("https://x.test/a/index.htm#top", []),
                         crawler._normal_url("https://x.test/a/", []))
        self.assertNotEqual(crawler._normal_url("https://x.test/a/", []), crawler._normal_url("https://x.test/b/", []))

    def test_action_budget_does_not_hide_links(self):
        config = self.config(limits={"max_states_per_page": 20, "max_actions_per_state": 1, "max_depth": 1,
                                     "max_minutes_per_page": 5, "action_timeout_ms": 8000})

        report, _, transitions, _ = self.crawl_page(config)

        self.assertIn("max_actions_per_state in state 1", report["limits_hit"])
        self.assertEqual(len([t for t in transitions if t["status"] in ("ok", "no_change", "restyled")]), 1)
        self.assertIn(f"{self.base}/other.html", report["links"])
        self.assertTrue([t for t in transitions if t.get("reason") == "denied (delete)"])

    def test_two_addresses_of_one_path_get_a_folder_each(self):
        """BUG-18: results.html?q= and results.html?sort= are two pages (other parameter names); each is crawled
        into a folder of its own, named with the address's own words, not a counter."""
        config = self.site_config(max_pages_per_template=5)
        config["start_url"] = f"{self.base}/queries/index.html"
        entries = crawler.crawl_site(config, self.tmp / "queries", browser=self.browser)
        results = [e for e in entries if "results.html" in e["url"] and e.get("status") != "skipped"]
        self.assertEqual(len(results), 2, entries)
        folders = {e["folder"] for e in results}
        self.assertEqual(len(folders), 2, "one folder each")
        self.assertFalse(any(e.get("resumed") for e in results), "the second is crawled, not taken from the first")
        self.assertFalse(any(ch.isdigit() for f in folders for ch in f), folders)

    def test_a_cut_off_report_is_crawled_again_not_a_stop(self):
        """BUG-19: a crawl_report.json cut off mid-write (a crawl killed) no longer stops later crawls."""
        config = self.site_config(max_pages_per_template=5)
        config["start_url"] = f"{self.base}/queries/index.html"
        out = self.tmp / "cut"
        first = crawler.crawl_site(config, out, browser=self.browser)
        folder = next(e["folder"] for e in first if "index.html" in e["url"] or e["url"].endswith("/queries/"))
        report = out / folder / "crawl_report.json"
        report.write_text(report.read_text(encoding="utf-8")[:40], encoding="utf-8")       # cut off
        second = crawler.crawl_site(config, out, browser=self.browser)
        again = next(e for e in second if e.get("folder") == folder)
        self.assertFalse(again.get("resumed"), "crawled again, not taken from the broken report")
        self.assertIsInstance(json.loads(report.read_text(encoding="utf-8")), dict, "a whole report written again")
        self.assertEqual(list(out.rglob("*.tmp")), [], "no temporary file left")

    def test_site_crawl_respects_limits(self):
        entries = crawler.crawl_site(self.site_config(), self.tmp / "site", browser=self.browser)

        crawled = [e for e in entries if e["status"] == "crawled"]
        self.assertEqual(len(crawled), 5)
        templates = {}
        for entry in crawled:
            templates[entry["template"]] = templates.get(entry["template"], 0) + 1
        self.assertTrue(all(count <= 2 for count in templates.values()), templates)
        self.assertIn({"url": f"{self.base}/site/cat/c3.html", "reason": "template limit"},
                      [{"url": e["url"], "reason": e.get("reason")} for e in entries if e["status"] == "skipped"])
        self.assertFalse([e for e in entries if "example.org" in e["url"]])
        self.assertTrue((self.tmp / "site" / "site.json").exists())

    def test_excluded_pages(self):
        entries = crawler.crawl_site(self.site_config(exclude_url_patterns=["/about"]), self.tmp / "site",
                                     browser=self.browser)

        about = [e for e in entries if e["url"].endswith("/about.html")]
        self.assertEqual(about[0]["status"], "skipped")
        self.assertEqual(about[0]["reason"], "excluded")

    def test_resume_reuses_finished_pages(self):
        first = crawler.crawl_site(self.site_config(), self.tmp / "site", browser=self.browser)
        LoggingHandler.hits = []

        second = crawler.crawl_site(self.site_config(), self.tmp / "site", browser=self.browser)

        crawled = [e for e in second if e["status"] == "crawled"]
        self.assertTrue(crawled and all(e.get("resumed") for e in crawled))
        self.assertEqual([e["url"] for e in first if e["status"] == "crawled"], [e["url"] for e in crawled])
        self.assertFalse(LoggingHandler.hits, "a resumed site crawl loaded pages again")

    def test_pages_named_after_the_crawl_are_found_again(self):
        import page_names
        out = self.tmp / "site"
        first = crawler.crawl_site(self.site_config(), out, browser=self.browser)
        renamed = page_names.name_crawl(out, {"app": "shop", "page_names": {"names": "code", "type_names": "code"}},
                                        log=lambda *_: None)
        moved = {p["old"]: p["folder"] for p in renamed if p["old"] != p["folder"]}
        self.assertTrue(moved, "the fixture's pages are named after their titles")
        LoggingHandler.hits = []

        second = crawler.crawl_site(self.site_config(), out, browser=self.browser)

        crawled = [e for e in second if e["status"] == "crawled"]
        self.assertTrue(crawled and all(e.get("resumed") for e in crawled))
        self.assertFalse(LoggingHandler.hits, "a renamed page was crawled again")
        self.assertEqual(sorted(e["folder"] for e in crawled),
                         sorted(moved.get(e["folder"], e["folder"]) for e in first if e["status"] == "crawled"))
        for entry in crawled:
            report = json.loads((out / entry["folder"] / "crawl_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["label"], f"shop_{entry['folder']}")


# ---------------------------------------------------------------
# Speed: saved session, Escape only when needed, blocked resources,
# shared header / footer controls tried once
# ---------------------------------------------------------------

class TestSpeedups(CrawlTestCase):

    def promo_config(self, **extra):
        config = self.config(
            start_url=f"{self.base}/promo.html",
            pre_actions=[{"type": "click", "target": {"css": "#promo-close"}}],
            pages=[{"name": "promo", "url": f"{self.base}/promo.html"}],
            dismiss_popups=False,   # these tests close the popup with a pre_action
        )
        config.update(extra)
        return config

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")

    def test_saved_session_keeps_a_closed_popup_closed(self):
        # undo off: every return to a state reopens the page from the saved session.
        report, states, transitions, page_dir = self.crawl_page(self.promo_config(undo=False))

        self.assertTrue(report["finished"], report["error"])
        self.assertIn("replay", {t.get("restore") for t in transitions}, "the test needs replays")
        # Closed once by the pre_action; every later open starts from the saved session.
        self.assertEqual(self.hits("promo-shown"), 1)
        for state in states:
            scan = (page_dir / state["scan"]).read_text(encoding="utf-8")
            self.assertNotIn("Join us", scan, f"the popup is in state {state['n']}")

    def test_without_saved_session_the_popup_comes_back(self):
        report, states, _, _ = self.crawl_page(self.promo_config(reuse_session=False))

        self.assertTrue(report["finished"], report["error"])
        self.assertGreater(self.hits("promo-shown"), 1)

    def test_pre_action_without_target_waits_briefly_once_the_session_is_saved(self):
        import time

        config = self.promo_config(pre_actions=[{"type": "click", "target": {"css": "#not-on-the-page"}}])
        config["limits"].update({"action_timeout_ms": 3000, "pre_action_wait_ms": 300})
        page_crawl = crawler.PageCrawl(self.browser, config, config["pages"][0], self.tmp / "promo")
        try:
            started = time.monotonic()
            page_crawl.open_entry()
            first = time.monotonic() - started
            started = time.monotonic()
            page_crawl.open_entry()
            second = time.monotonic() - started
        finally:
            page_crawl.context.close()

        self.assertGreaterEqual(first, 3.0)   # the full action timeout before the session exists
        self.assertLess(second, 2.0)          # pre_action_wait_ms afterwards

    def test_pre_actions_once_are_not_run_again_from_the_saved_session(self):
        steps = [{"type": "click", "target": {"css": "#promo-close"}}, {"type": "click", "target": {"css": "#top"}}]
        # (pre_actions_once, setup_session): the runs of the pre_actions over two opens and a clean one
        for once, setup, runs in ((False, True, 3), (True, False, 2), (True, True, 1)):
            LoggingHandler.hits = []
            config = self.promo_config(pre_actions=steps, pre_actions_once=once, setup_session=setup)
            config["limits"].update({"pre_action_wait_ms": 300})
            page_crawl = crawler.PageCrawl(self.browser, config, config["pages"][0], self.tmp / f"once-{once}-{setup}")
            try:
                page_crawl.open_entry()
                page_crawl.open_entry()
                # No saved session: they run again, unless the clean open starts from the setup session.
                page_crawl.open_entry(clean=True)
            finally:
                page_crawl.context.close()
            self.assertEqual(self.hits("top"), runs, f"pre_actions_once={once}, setup_session={setup}")

    def test_a_page_keeping_its_popups_starts_from_the_setup_session(self):
        config = self.config(start_url=f"{self.base}/setup.html", pre_actions_once=True,
                             pre_actions=[{"type": "click", "target": {"css": "#ship-us"}}],
                             pages=[{"name": "setup", "url": f"{self.base}/setup.html"}])
        config["limits"].update({"pre_action_wait_ms": 300})
        run_state = crawler.new_run_state()
        LoggingHandler.hits = []
        first = crawler.PageCrawl(self.browser, config, config["pages"][0], self.tmp / "setup", run_state=run_state)
        try:
            first.open_entry()                       # the cookie banner closed, then the country chosen
            self.assertEqual(first.page.locator("#country").inner_text(), "Country: US")
        finally:
            first.context.close()
        cookies = {c["name"] for c in run_state["setup_session"]["cookies"]}
        self.assertIn("country", cookies, "what the pre_actions set")
        self.assertNotIn("cookies_ok", cookies, "not what closing the popup set")

        popups = crawler.PageCrawl(self.browser, config, {"name": "setup-popups", "url": f"{self.base}/setup.html",
                                                          "dismiss_popups": False},
                                   self.tmp / "setup-popups", run_state=run_state)
        try:
            popups.open_entry()
            self.assertEqual(popups.page.locator("#country").inner_text(), "Country: US", "as the pre_actions chose")
            self.assertTrue(popups.page.locator(".cookie-bar").is_visible(), "the first visit's popup is kept")
        finally:
            popups.context.close()
        self.assertEqual(self.hits("ship-us"), 1, "the pre_actions ran once, on the first open")

        first_visit = crawler.PageCrawl(self.browser, config, {"name": "setup-first-visit",
                                                               "url": f"{self.base}/setup.html", "first_visit": True},
                                        self.tmp / "setup-first-visit", run_state=run_state)
        try:
            first_visit.open_entry()
            self.assertEqual(first_visit.page.locator("#country").inner_text(), "Country: IN",
                             "a new visitor: no country chosen")
            self.assertTrue(first_visit.page.locator(".cookie-bar").is_visible(), "its popups kept")
        finally:
            first_visit.context.close()
        self.assertEqual(self.hits("ship-us"), 1, "a first visit runs no pre_actions")

    def test_a_dialog_an_action_opened_is_the_only_thing_tried(self):
        config = self.config(start_url=f"{self.base}/modal_dialog.html",
                             pages=[{"name": "dialog", "url": f"{self.base}/modal_dialog.html"}])
        config["limits"]["max_depth"] = 2          # the states the dialog and the flyout open are explored
        report, states, transitions, _ = self.crawl_page(config)
        self.assertTrue(report["finished"], report["error"])
        opened = {t["action"].get("name"): t["to_state"] for t in transitions if t["from_state"] == states[0]["state_id"]}
        tried = lambda state: {t["action"].get("name"): t for t in transitions if t["from_state"] == state}

        in_dialog = tried(opened["Choose country"])
        self.assertEqual(in_dialog["Alpha"]["reason"], "behind a popup", "the modal dialog blocks the page")
        # its own controls are not behind the popup; this dialog's only button confirms it, which exploring never
        # clicks (NEW-100), so it is judged by the dialog rule instead
        self.assertNotEqual(in_dialog["Save country"].get("reason"), "behind a popup", "its own controls are tried")
        self.assertEqual(in_dialog["Save country"].get("reason"), "denied (confirms a dialog)")
        flyout = tried(opened["Open cart"])
        self.assertNotEqual(flyout["Alpha"].get("reason"), "behind a popup", "a flyout does not block the page")

        _, _, transitions, _ = self.crawl_page({**config, "focus_dialogs": False}, folder="off")
        states = json.loads((self.tmp / "off" / "dialog" / "states.json").read_text(encoding="utf-8"))
        opened = {t["action"].get("name"): t["to_state"] for t in transitions if t["from_state"] == states[0]["state_id"]}
        self.assertNotEqual(tried(opened["Choose country"])["Alpha"].get("reason"), "behind a popup")

    def test_what_a_person_sees_is_measured_and_helpers_are_not_acted_on(self):
        config = self.config(start_url=f"{self.base}/visibility.html",
                             pages=[{"name": "visibility", "url": f"{self.base}/visibility.html"}])
        report, states, transitions, page_dir = self.crawl_page(config)
        self.assertTrue(report["finished"], report["error"])
        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        names = {e["key"]: (e["element"].get("accessibleName") or e["element"].get("text") or "").strip()
                 for e in scan["elements"]}
        seen = json.loads((page_dir / "scans" / "1.visibility.json").read_text(encoding="utf-8"))["elements"]
        by_name = {names[key]: facts["class"] for key, facts in seen.items() if key in names}
        expected = {"Save": "visible", "Skip to main content": "on focus", "Gadgets": "not displayed",
                    "1 of 2": "small", "Close": "small", "Cookies": "not displayed", "tmp-helper-input": "helper"}
        self.assertEqual({n: by_name.get(n) for n in expected}, expected)
        for name in ("Quantity 1", "Price reduced from"):      # when the scan keeps them (text, not controls)
            if name in by_name:
                self.assertEqual(by_name[name], "screen reader", name)

        tried = {t["action"].get("name"): t for t in transitions if t["from_state"] == states[0]["state_id"]}
        self.assertEqual(tried["tmp-helper-input"]["reason"], "not seen by a person")
        self.assertNotEqual(tried["Save"]["status"], "skipped")
        self.assertNotEqual(tried["1 of 2"].get("reason"), "not seen by a person", "a small control is tried")

        _, _, transitions, _ = self.crawl_page({**config, "skip_unseen": False}, folder="off")
        states = json.loads((self.tmp / "off" / "visibility" / "states.json").read_text(encoding="utf-8"))
        tried = {t["action"].get("name"): t for t in transitions if t["from_state"] == states[0]["state_id"]}
        self.assertNotEqual(tried["tmp-helper-input"].get("reason"), "not seen by a person")

    def test_escape_only_when_something_opened(self):
        _, states, transitions, page_dir = self.crawl_page(self.promo_config(shared_controls_once=False))

        # The menu opens its list (an added link); ticking a box only changes it.
        opened = {s["state_id"] for s in states
                  if "Second page" in (page_dir / s["scan"]).read_text(encoding="utf-8")}
        self.assertTrue(opened, "the test needs the open-menu state")
        self.assertGreater(len(states), len(opened) + 1, "the test needs checkbox states")

        # Escape is tried when the page is left in an open-menu state and
        # the next action starts from another state - and only then.
        expected, current = 0, None
        for t in transitions:
            if not t.get("restore"):
                continue
            # (an undo - the menu button clicked again - closes it without Escape)
            if current in opened and current != t["from_state"] and t["restore"] != "undo":
                expected += 1
            current = t["to_state"]
        self.assertEqual(self.hits("escape"), expected)
        # With undo off, the open menu is closed with Escape.
        LoggingHandler.hits = []
        _, states, transitions, page_dir = self.crawl_page(self.promo_config(shared_controls_once=False, undo=False),
                                                           folder="no_undo")
        self.assertGreater(self.hits("escape"), 0)

    def test_blocked_resource_types_are_not_loaded(self):
        self.crawl_page(self.promo_config(block_resource_types=["image"]), folder="blocked")
        self.assertNotIn("/img/dot.png", LoggingHandler.hits)

        LoggingHandler.hits = []
        self.crawl_page(self.promo_config(), folder="loaded")
        self.assertIn("/img/dot.png", LoggingHandler.hits)

    def test_shared_controls_are_tried_on_one_page_only(self):
        pages = [{"name": "promo", "url": f"{self.base}/promo.html"},
                 {"name": "second", "url": f"{self.base}/promo2.html"}]
        crawler.crawl_pages(self.promo_config(pages=pages), self.tmp / "shared", browser=self.browser)
        second = json.loads((self.tmp / "shared" / "second" / "transitions.json").read_text(encoding="utf-8"))
        by_name = {}
        for t in second:
            by_name.setdefault(t["action"].get("name"), []).append(t)

        for name in ("Menu", "Back to top"):
            self.assertTrue(all(t["status"] == "skipped" and t["reason"].startswith("shared (tried on fixture_promo")
                                for t in by_name[name]), by_name[name])
        self.assertEqual(by_name["Only"][0]["status"], "ok")   # page content is still tried

        crawler.crawl_pages(self.promo_config(pages=pages, shared_controls_once=False), self.tmp / "all",
                            browser=self.browser)
        second = json.loads((self.tmp / "all" / "second" / "transitions.json").read_text(encoding="utf-8"))
        self.assertIn("ok", {t["status"] for t in second if t["action"].get("name") == "Menu"})


# ---------------------------------------------------------------
# Popups and overlays closed without any site-specific config
# ---------------------------------------------------------------

class TestPopups(CrawlTestCase):

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")

    def page_config(self, page, **extra):
        config = self.config(start_url=f"{self.base}/{page}.html",
                             pages=[{"name": page, "url": f"{self.base}/{page}.html"}])
        config["limits"]["max_depth"] = 1
        config.update(extra)
        return config

    def test_cookie_banner_and_late_promo_closed_without_config(self):
        report, states, _, page_dir = self.crawl_page(self.page_config("popups"))

        self.assertTrue(report["finished"], report["error"])
        controls = [p["control"] for p in report["popups_closed"]]
        self.assertIn("accept all", controls)                 # accept, not "Cookie settings"
        self.assertEqual(len(controls), 2, report["popups_closed"])
        self.assertEqual(self.hits("settings"), 0)
        self.assertEqual(self.hits("signup"), 0)              # "Sign up" is never a close control
        self.assertEqual(self.hits("accepted"), 1)            # once: the saved session keeps it
        self.assertEqual(self.hits("promo-closed"), 1)
        for state in states:
            scan = (page_dir / state["scan"]).read_text(encoding="utf-8")
            self.assertNotIn("We use cookies", scan)
            self.assertNotIn("Ten percent off", scan)

    def test_popups_stay_when_the_handler_is_off(self):
        report, states, _, page_dir = self.crawl_page(self.page_config("popups", dismiss_popups=False))

        self.assertEqual(report["popups_closed"], [])
        self.assertIn("cookie", (page_dir / states[0]["scan"]).read_text(encoding="utf-8").lower())

    def test_loading_veil_waited_for_and_overlay_closed_on_its_backdrop(self):
        report, states, _, page_dir = self.crawl_page(self.page_config("overlay"))

        self.assertTrue(report["finished"], report["error"])
        self.assertEqual([p["control"] for p in report["popups_closed"]], ["backdrop"], report["popups_closed"])
        self.assertGreaterEqual(self.hits("backdrop"), 1)    # it comes back on every load: closed each time
        self.assertEqual(self.hits("terms"), 0)               # its link is not a close control
        self.assertNotIn("Welcome back", (page_dir / states[0]["scan"]).read_text(encoding="utf-8"))

    def setup_page(self, name, **extra):
        config = self.config(start_url=f"{self.base}/setup.html", **extra)
        config["limits"].update({"pre_action_wait_ms": 300})
        return crawler.PageCrawl(self.browser, config, {"name": name, "url": f"{self.base}/setup.html"},
                                 self.tmp / name)

    def test_a_popup_is_saved_as_the_page_shows_it_before_it_is_closed_once(self):
        first = self.setup_page("setup")
        try:
            first.open_entry()
            self.assertEqual(first.page.locator(".cookie-bar").count(), 0, "closed after it was saved")
        finally:
            first.context.close()

        folder = self.tmp / "popup-cookies"
        states = json.loads((folder / "states.json").read_text(encoding="utf-8"))
        self.assertEqual([s["n"] for s in states], [1])
        self.assertIn("We use cookies", (folder / states[0]["scan"]).read_text(encoding="utf-8"))
        self.assertTrue((folder / states[0]["screenshot"]).exists())
        self.assertTrue((folder / "scans" / "1.pruned.json").exists(), "cleaned for the build")
        report = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["popup"]["label"], report["popup"]["met_on"], report["popup"]["action"]),
                         ("cookies", first.label, None))
        self.assertTrue(report["popup"]["url"].endswith("/setup.html"))
        self.assertEqual([p["popup"] for p in first.popups], ["cookies"])

        second = self.setup_page("again")        # the same popup on another page: saved already
        try:
            second.open_entry()
        finally:
            second.context.close()
        self.assertEqual(json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))["popup"]["met_on"],
                         first.label, "not saved again where the second page met it")

    def test_popups_are_not_saved_when_the_setting_is_off(self):
        page_crawl = self.setup_page("setup", capture_popups=False)
        try:
            page_crawl.open_entry()
        finally:
            page_crawl.context.close()
        self.assertEqual([p["popup"] for p in page_crawl.popups], ["cookies"])
        self.assertFalse((self.tmp / "popup-cookies").exists())

    def act_on_overlay_page(self, popup_before_scan, precheck_ms=None, before_close=None):
        from page_scanner import scan_page

        config = self.page_config("overlay")
        context = self.browser.new_context(viewport=config["viewport"])
        page = context.new_page()
        try:
            page.goto(config["start_url"])
            crawler.dismiss_popups(page, config, wait_ms=1500)
            if popup_before_scan:
                page.evaluate("window.openLatePopup()")
            scan = lambda p: scan_page(p, page_name="overlay", build="test")
            before = scan(page)
            present = crawler.detect_popups(page, config)       # as the crawl notes it with each scan
            if not popup_before_scan:
                page.evaluate("window.openLatePopup()")       # shows up after the state was scanned
            action = {"type": "click", "target": {"css": "#pick"}}
            return crawler.act(page, before, action, scan, popups=config, popups_present=present,
                               options={"action_timeout_ms": 2000, "pre_action_wait_ms": 1000,
                                        **({} if precheck_ms is None else {"precheck_ms": precheck_ms})},
                               before_close=before_close)
        finally:
            context.close()

    def test_popup_that_shows_during_the_crawl_is_closed_and_the_action_retried(self):
        _, transition = self.act_on_overlay_page(popup_before_scan=False)

        self.assertEqual(transition["status"], "ok", transition["reason"])
        self.assertEqual(transition["popups_closed"][0]["control"], "no thanks")
        self.assertEqual(self.hits("late-closed"), 1)

    def test_a_popup_closed_on_top_of_an_action_is_offered_to_be_saved_first(self):
        offered = []
        _, transition = self.act_on_overlay_page(popup_before_scan=False, before_close=offered.append)

        self.assertEqual(transition["status"], "ok", transition["reason"])
        self.assertEqual(offered, [transition["popups_closed"][0]["popup"]])
        self.assertEqual(self.hits("late-closed"), 1, "closed once, after it was offered")

    def test_popup_that_is_part_of_the_state_is_not_closed(self):
        _, transition = self.act_on_overlay_page(popup_before_scan=True, precheck_ms=0)   # the path without the precheck

        self.assertEqual(transition["status"], "failed")
        self.assertIn("Timeout", transition["reason"])         # covered by the popup the state has
        self.assertEqual(self.hits("late-closed"), 0)

    def test_target_covered_by_the_states_popup_is_not_actionable(self):
        _, transition = self.act_on_overlay_page(popup_before_scan=True)

        self.assertEqual(transition["status"], "skipped")
        self.assertEqual(transition["reason"], "not actionable: covered")
        self.assertEqual(self.hits("late-closed"), 0)          # the state's popup stays


class TestPopupCoverage(unittest.TestCase):
    """coverage.json "popups": every popup the crawl closed was saved first, or is listed."""

    def test_a_popup_closed_but_never_saved_is_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            folder = out / crawler.popup_page_name("Cookies!")
            folder.mkdir()
            crawler.save_popup_page(folder, {"meta": {"url": "http://x/"}, "elements": []}, "cookies", "home",
                                    "http://x/")
            for name, report in (
                    ("home", {"label": "home", "finished": True,
                              "popups_closed": [{"popup": "cookies", "control": "accept all"},
                                                {"popup": "ship to", "control": "continue to shop"}]}),
                    ("bag", {"label": "bag", "finished": True,
                             "popups_closed_on_actions": [{"popup": "ship to", "control": "continue to shop"}]})):
                (out / name).mkdir()
                (out / name / "crawl_report.json").write_text(json.dumps(report), encoding="utf-8")

            with crawl_patch.object(crawler, "log"):
                data = crawler.write_coverage(out, [{"name": "home", "folder": "home"}, {"name": "bag", "folder": "bag"}])

        self.assertEqual(folder.name, "popup-cookies")
        self.assertEqual(data["popups"], {"closed": {"cookies": 1, "ship to": 2},
                                          "captured": {"cookies": "popup-cookies"}, "not_captured": ["ship to"]})
        self.assertEqual((data["summary"]["popups_closed"], data["summary"]["popups_not_captured"]), (2, 1))


# ---------------------------------------------------------------
# Parallel pages: the same result with one worker or several
# ---------------------------------------------------------------

class TestParallel(CrawlTestCase):

    def state_ids(self, folder):
        return {page.name: [s["state_id"] for s in json.loads((page / "states.json").read_text(encoding="utf-8"))]
                for page in sorted(Path(folder).iterdir()) if (page / "states.json").exists()}

    def test_pages_in_parallel_give_the_same_states(self):
        pages = [{"name": "promo", "url": f"{self.base}/promo.html"},     # first: it has the header / footer
                 {"name": "states", "url": f"{self.base}/states.html"},
                 {"name": "second", "url": f"{self.base}/promo2.html"}]
        config = self.config(pages=pages)

        one = crawler.crawl_pages(config, self.tmp / "one", browser=self.browser)
        two = crawler.crawl_pages(config, self.tmp / "two", workers=2)

        self.assertEqual([r["page"] for r in two], ["promo", "states", "second"])   # page order kept
        self.assertTrue(all(r["finished"] for r in one + two), [r["error"] for r in one + two])
        self.assertEqual(self.state_ids(self.tmp / "one"), self.state_ids(self.tmp / "two"))
        # No page crawled twice; the first page's header / footer controls are
        # skipped on the others in both runs (tried once, not once per worker).
        for folder in ("one", "two"):
            self.assertEqual(sorted(p.name for p in (self.tmp / folder).iterdir() if p.is_dir()),
                             ["promo", "second", "states"])
            self.assertTrue((self.tmp / folder / "coverage.json").exists())
            second = json.loads((self.tmp / folder / "second" / "transitions.json").read_text(encoding="utf-8"))
            shared = {t["action"]["name"] for t in second if t["status"] == "skipped"
                      and t["reason"] == "shared (tried on fixture_promo)"}
            self.assertEqual(shared, {"Menu", "Back to top"}, folder)

    def test_site_in_parallel_crawls_the_same_pages(self):
        config = self.config(
            app="shop", start_url=f"{self.base}/site/index.html", pages=[],
            limits={"max_states_per_page": 5, "max_actions_per_state": 5, "max_depth": 1,
                    "max_minutes_per_page": 3, "action_timeout_ms": 8000},
            site={"max_pages": 5, "max_pages_per_template": 2},
        )

        def summary(entries):
            return [(e["url"], e["status"], e.get("reason"), e.get("states")) for e in entries]

        one = crawler.crawl_site(config, self.tmp / "one", browser=self.browser)
        three = crawler.crawl_site(config, self.tmp / "three", workers=3)

        self.assertEqual(summary(one), summary(three))
        self.assertEqual(self.state_ids(self.tmp / "one"), self.state_ids(self.tmp / "three"))

    def test_busy_workers_crawl_the_same_pages_in_their_own_order(self):
        config = self.config(
            app="shop", start_url=f"{self.base}/site/index.html", pages=[],
            limits={"max_states_per_page": 5, "max_actions_per_state": 5, "max_depth": 1,
                    "max_minutes_per_page": 3, "action_timeout_ms": 8000},
            site={"max_pages": 50, "max_pages_per_template": 2, "fill_workers": True},
        )

        def summary(entries):
            return sorted((e["url"], e["status"], e.get("reason"), e.get("states")) for e in entries)

        one = crawler.crawl_site(config, self.tmp / "one", browser=self.browser)
        three = crawler.crawl_site(config, self.tmp / "three", workers=3)

        self.assertGreater(len([e for e in one if e["status"] == "crawled"]), 3)
        self.assertEqual(summary(one), summary(three), "every page is still crawled, once")
        self.assertEqual(self.state_ids(self.tmp / "one"), self.state_ids(self.tmp / "three"))


# ---------------------------------------------------------------
# Long runs: browser crash recovery, log file, run summary
# ---------------------------------------------------------------

class TestLongRuns(CrawlTestCase):

    def page(self):
        config = self.config(pages=[{"name": "states", "url": f"{self.base}/states.html"}])
        return config, config["pages"][0]

    def test_a_dead_browser_is_replaced_before_the_page(self):
        config, page = self.page()
        dead = self.playwright.chromium.launch(headless=True)
        dead.close()
        fresh = []

        def relaunch():
            fresh.append(self.playwright.chromium.launch(headless=True))
            return fresh[-1]

        try:
            result = crawler._crawl_page_job(config, page, self.tmp / "states", crawler.new_run_state(),
                                             browser=dead, relaunch=relaunch)
        finally:
            for browser in fresh:
                browser.close()
        self.assertTrue(result["report"]["finished"], result["report"]["error"])
        self.assertEqual(result["report"]["states"], 4)

    def test_a_page_whose_browser_dies_is_crawled_again(self):
        config, page = self.page()
        first = self.playwright.chromium.launch(headless=True)
        fresh = []
        original_run = crawler.PageCrawl.run

        def run_and_crash(page_crawl):
            if page_crawl.browser is first:
                first.close()   # the browser dies during the page
            return original_run(page_crawl)

        def relaunch():
            fresh.append(self.playwright.chromium.launch(headless=True))
            return fresh[-1]

        crawler.PageCrawl.run = run_and_crash
        try:
            result = crawler._crawl_page_job(config, page, self.tmp / "states", crawler.new_run_state(),
                                             browser=first, relaunch=relaunch)
        finally:
            crawler.PageCrawl.run = original_run
            for browser in fresh:
                browser.close()
        self.assertTrue(result["report"]["browser_restarted"])
        self.assertTrue(result["report"]["finished"], result["report"]["error"])
        self.assertEqual(result["report"]["states"], 4)

    def test_run_summary_and_timing(self):
        config, _ = self.page()
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        summary = crawler.write_run_summary(self.tmp / "run", 60, workers=1)

        self.assertEqual(summary["pages"], 1)
        self.assertEqual(summary["states"], 4)
        self.assertGreater(summary["actions_performed"], 0)
        self.assertIn("scan the page", summary["time_per_step_minutes"])
        self.assertTrue((self.tmp / "run" / "run_summary.json").exists())
        report = json.loads((self.tmp / "run" / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertIn("load the page", report["timing_s"])
        transitions = json.loads((self.tmp / "run" / "states" / "transitions.json").read_text(encoding="utf-8"))
        self.assertTrue(all("restore_ms" in t for t in transitions if t.get("restore")))

    def test_hidden_controls_cost_little(self):
        config = self.config(pages=[{"name": "hidden", "url": f"{self.base}/hidden.html"}])
        config["limits"]["max_depth"] = 1
        config["limits"]["precheck_ms"] = 0                    # the path without the precheck
        report, _, transitions, _ = self.crawl_page(config)

        by_name = {t["action"].get("name"): t for t in transitions if t["from_state"] == transitions[0]["from_state"]}
        self.assertEqual(by_name["Skip to main content"]["status"], "skipped")
        # Hidden until focused: skipped as not seen by a person (before the in-page anchor rule).
        self.assertEqual(by_name["Skip to main content"]["reason"], "not seen by a person")
        stuck = by_name["Covered button"]
        self.assertEqual(stuck["status"], "failed")
        self.assertLess(stuck["duration_ms"], 8000)            # element_wait_ms (5 s), not the 8 s action timeout
        after = next(t for t in transitions if t["id"] > stuck["id"] and t.get("restore"))
        self.assertEqual(after["restore"], "none")              # nothing was clicked: no reopen

    def test_unreachable_site_is_waited_for_then_fails(self):
        import socket
        import time

        with socket.socket() as probe:                          # a port nothing listens on
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        config = self.config(start_url=f"http://127.0.0.1:{port}/", pages=[{"name": "down", "reach": []}])
        config["limits"]["offline_wait_minutes"] = 0.1           # 6 s
        started = time.monotonic()
        report, _, _, _ = self.crawl_page(config)

        self.assertFalse(report["finished"])
        self.assertIn("waited", report["error"])
        self.assertGreaterEqual(time.monotonic() - started, 5)

    def test_a_page_answering_500_while_the_site_answers_fails_soon(self):
        import time
        config = self.config(pages=[{"name": "broken", "url": f"{self.base}/broken.html"}])
        config["limits"]["offline_wait_minutes"] = 1               # an outage would wait a minute
        before = LoggingHandler.hits.count("/broken.html")
        started = time.monotonic()
        report, _, _, _ = self.crawl_page(config)

        self.assertFalse(report["finished"])
        self.assertIn("HTTP 500", report["error"])
        self.assertIn("an error of this page", report["error"])
        self.assertLess(time.monotonic() - started, 45, "not the outage wait")
        self.assertEqual(LoggingHandler.hits.count("/broken.html") - before, crawler.PAGE_ERROR_ATTEMPTS)
        self.assertTrue(crawler.RETRYABLE_ERRORS.search(report["error"]), "tried once more at the end of a site run")

    def test_the_start_page_answering_500_is_an_outage_waited_for(self):
        import time
        config = self.config(start_url=f"{self.base}/broken.html", pages=[{"name": "down", "reach": []}])
        config["limits"]["offline_wait_minutes"] = 0.1             # 6 s
        started = time.monotonic()
        report, _, _, _ = self.crawl_page(config)

        self.assertFalse(report["finished"])
        self.assertIn("waited", report["error"])
        self.assertGreaterEqual(time.monotonic() - started, 5)

    def test_too_many_requests_is_waited_for(self):
        LoggingHandler.busy = 2                                   # the next 2 loads of /busy.html answer 429
        try:
            config = self.config(pages=[{"name": "busy", "url": f"{self.base}/busy.html"}])
            report, states, _, _ = self.crawl_page(config)
        finally:
            LoggingHandler.busy = 0
        self.assertTrue(report["finished"], report["error"])
        self.assertGreaterEqual(LoggingHandler.hits.count("/busy.html"), 3)

    def test_log_file_has_timestamped_lines(self):
        log_file = self.tmp / "crawl.log"
        crawler.RUN.log_file = str(log_file)
        try:
            crawler.log("hello")
        finally:
            crawler.RUN.log_file = None
        self.assertRegex(log_file.read_text(encoding="utf-8"), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d hello")


# ---------------------------------------------------------------
# Site mode flows: pages reached only through earlier steps
# ---------------------------------------------------------------

class TestFlows(CrawlTestCase):

    def shop_config(self, **site):
        return self.config(
            app="shop", start_url=f"{self.base}/shop/index.html", pages=[],
            limits={"max_states_per_page": 6, "max_actions_per_state": 6, "max_depth": 2,
                    "max_minutes_per_page": 3, "action_timeout_ms": 8000},
            deny_actions=["pay now"], inputs={"email": "qa@example.com"},
            site={"max_pages": 12, "max_pages_per_template": 2, **site},
        )

    def test_checkout_and_payment_are_reached_through_the_cart(self):
        entries = crawler.crawl_site(self.shop_config(), self.tmp / "shop", browser=self.browser)
        by_url = {}
        for e in entries:
            by_url.setdefault((e["url"].split("/shop/")[-1], bool(e.get("flow"))), e)

        # Opened directly, checkout redirects to the empty cart ...
        self.assertIn("cart-empty", by_url[("checkout.html", False)].get("redirected_to") or "")
        # ... so it is crawled again through product -> add to cart -> checkout.
        checkout = by_url[("checkout.html", True)]
        self.assertEqual(checkout["status"], "crawled", checkout)
        self.assertEqual(checkout["steps"], 2)
        states = json.loads((self.tmp / "shop" / checkout["folder"] / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("/shop/checkout.html"), states[0]["url"])
        # The payment step follows from the checkout flow (one step longer).
        payment = by_url[("payment.html", True)]
        self.assertEqual(payment["status"], "crawled", payment)
        self.assertEqual(payment["steps"], 3)
        states = json.loads((self.tmp / "shop" / payment["folder"] / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("/shop/payment.html"), states[0]["url"])
        self.assertEqual(self.hits("paid"), 0)                     # "Pay now" is denied

    def test_flow_whose_link_is_only_in_a_popup_is_reached_with_the_popups_kept(self):
        config = self.shop_config(max_pages=6)
        config["start_url"] = f"{self.base}/popupflow/index.html"
        entries = crawler.crawl_site(config, self.tmp / "popupflow", browser=self.browser)

        # Opened directly, the rates page sends back home; its link was found
        # on the home page crawled with its popup kept ...
        direct = next(e for e in entries if e["url"].endswith("/rates.html") and not e.get("flow"))
        self.assertIn("index.html", direct.get("redirected_to") or "", direct)
        # ... so its flow keeps the popup until the link is clicked, then closes popups.
        flow = next(e for e in entries if e["url"].endswith("/rates.html") and e.get("flow"))
        self.assertEqual(flow["status"], "crawled", flow)
        self.assertTrue(flow.get("reach_with_popups"), flow)
        states = json.loads((self.tmp / "popupflow" / flow["folder"] / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("/popupflow/rates.html"), states[0]["url"])

    def test_a_popup_on_top_of_a_steps_link_is_closed_not_the_one_it_is_in(self):
        config = self.config(start_url=f"{self.base}/popupflow/covered.html", pages=[{
            "name": "rates", "url": f"{self.base}/popupflow/covered.html", "reach_with_popups": True,
            "reach": [{"type": "click", "target": {"text": "Shipping rates"}}]}])
        config["limits"]["action_timeout_ms"] = 15000
        report, states, _, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        self.assertTrue(states[0]["url"].endswith("/popupflow/rates.html"), states[0]["url"])
        # Seen before the click (a trial click), not after the step's 15 s timeout.
        self.assertLess(report["timing_s"]["reach steps"], 15, report["timing_s"])

    def test_an_empty_scan_is_taken_again_not_kept(self):
        config = self.config(start_url=f"{self.base}/late.html", pages=[{"name": "late", "url": f"{self.base}/late.html"}])
        report, states, _, page_dir = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])               # not "the page is empty"
        for state in states:
            scan = json.loads((page_dir / state["scan"]).read_text(encoding="utf-8"))
            self.assertTrue(scan["elements"], state)                         # no empty state

    def test_flows_can_be_turned_off(self):
        entries = crawler.crawl_site(self.shop_config(follow_flows=False), self.tmp / "shop", browser=self.browser)
        self.assertFalse([e for e in entries if e.get("flow")])

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")


# ---------------------------------------------------------------
# Sitemap seeding, near-duplicate URLs, page types, pacing
# ---------------------------------------------------------------

class TestSiteHelpers(unittest.TestCase):

    def test_run_limits_over_the_config(self):
        config = {"app": "a", "limits": {"max_depth": 2, "max_minutes_per_page": 8, "max_states_per_page": 12},
                  "site": {"page_limits": {"max_depth": 3}}}
        run = crawler.with_run_limits(config, max_depth=10, max_minutes_per_page=None, max_states_per_page=50)
        self.assertEqual(run["limits"], {"max_depth": 10, "max_minutes_per_page": 8, "max_states_per_page": 50})
        self.assertEqual(run["site"]["page_limits"], {"max_depth": 10, "max_states_per_page": 50},
                         "the run's values win over site.page_limits")
        self.assertEqual(config["limits"]["max_depth"], 2, "the config itself is not changed")
        self.assertIs(crawler.with_run_limits(config, max_depth=None), config)
        site_config = dict(run, limits={**run["limits"], **run["site"]["page_limits"]})   # as site mode builds it
        self.assertEqual(site_config["limits"]["max_depth"], 10)

    def test_query_values_do_not_make_another_page(self):
        key = crawler.page_key
        self.assertEqual(key("https://x.test/p.html?color=RED"), key("https://x.test/p.html?color=BLUE"))
        self.assertEqual(key("https://x.test/p.html?color=RED&utm_source=a"), key("https://x.test/p.html?color=X"))
        self.assertNotEqual(key("https://x.test/p.html?color=RED"), key("https://x.test/p.html"))
        self.assertNotEqual(key("https://x.test/page?cid=a", keep=["cid"]), key("https://x.test/page?cid=b", keep=["cid"]))
        self.assertNotEqual(key("https://x.test/p?c=1", similar=False), key("https://x.test/p?c=2", similar=False))
        self.assertEqual(key("https://X.test/shop/index.html"), key("https://x.test/shop/"))

    def test_page_types_in_order(self):
        product = ["button|button|main", "checkbox|input|label", "combobox|select|label"]
        article = ["textbox|input|label"]
        registry = {0: {"sig": product, "name": "a"}, 1: {"sig": article, "name": "b"},
                    2: {"sig": product, "name": "c"}, 3: {"sig": product, "name": "d"},
                    4: {"sig": None, "name": "e"}}
        decide = crawler.page_type_decision
        self.assertEqual(decide(0, registry), (True, "a"))
        self.assertEqual(decide(2, registry), (True, "a"))       # 2nd of its type: full
        self.assertEqual(decide(3, registry), (False, "a"))      # 3rd: light
        self.assertEqual(decide(1, registry), (True, "b"))
        self.assertEqual(decide(4, registry), (True, None))      # failed before its scan
        self.assertEqual(decide(3, registry, full_pages=3), (True, "a"))

    def test_page_type_wait_leaves_out_a_stuck_earlier_page(self):
        product = ["button|button|main"]
        registry = {1: {"sig": product, "name": "b"}}            # page 0 never records its signature
        job = crawler.PageTypeJob(registry, 2, wait_s=0.5)
        started = time.monotonic()

        decision = job.decide(product, "c")

        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(decision, (True, "b"))
        self.assertEqual(crawler.PageTypeJob(registry, 3).wait_s, 120)

    def test_a_page_given_up_on_is_not_waited_on_again(self):
        product = ["button|button|main"]
        registry = {1: {"sig": product, "name": "b"}}            # page 0 is stuck (a long back-off)
        crawler.PageTypeJob(registry, 2, wait_s=0.5).decide(product, "c")
        self.assertTrue(registry.get("late:0"), "the first page that waited marks it late")
        started = time.monotonic()
        decision = crawler.PageTypeJob(registry, 3, wait_s=5).decide(product, "d")
        self.assertLess(time.monotonic() - started, 1, "not waited on again")
        self.assertEqual(decision, (False, "b"), "b and c are the 2 full pages of the type")
        registry[0] = {"sig": ["link|a|nav"], "name": "a"}        # it arrives later: it counts again
        self.assertEqual(crawler.page_type_decision(0, registry), (True, "a"))

    def test_sitemap_index_and_robots(self):
        texts = {
            "https://x.test/robots.txt": "User-agent: *\nSitemap: https://x.test/maps/index.xml\n",
            "https://x.test/maps/index.xml": "<sitemapindex><sitemap><loc>/maps/a.xml</loc></sitemap>"
                                             "<sitemap><loc>/maps/b.xml</loc></sitemap></sitemapindex>",
            "https://x.test/maps/a.xml": "<urlset><url><loc>https://x.test/one?a=1&amp;b=2</loc></url></urlset>",
            "https://x.test/maps/b.xml": "<urlset><url><loc>https://x.test/two</loc></url>"
                                         "<url><loc>https://x.test/one?a=1&amp;b=2</loc></url></urlset>",
        }
        urls = crawler.sitemap_urls("https://x.test/start", fetch=lambda url: texts.get(url))
        self.assertEqual(urls, ["https://x.test/one?a=1&b=2", "https://x.test/two"])
        self.assertEqual(crawler.sitemap_urls("https://x.test/", fetch=lambda url: texts.get(url), limit=1),
                         ["https://x.test/one?a=1&b=2"])
        self.assertEqual(crawler.sitemap_urls("https://none.test/", fetch=lambda url: None), [])

    def test_pacer_backs_off_and_recovers(self):
        pacer = crawler.Pacer()
        self.assertEqual(pacer.delay(), 0.0)
        pacer.record(429, 1.0)
        self.assertEqual(pacer.delay(), 2.0)
        pacer.record(503, 1.0)
        self.assertEqual(pacer.delay(), 4.0)
        pacer.record(200, 1.0)
        self.assertAlmostEqual(pacer.delay(), 3.2)
        pacer.record(200, 20.0)                                  # slow, but under slow_load_s (30 s): normal
        self.assertAlmostEqual(pacer.delay(), 2.56)
        pacer.record(200, 45.0)                                  # a very slow load counts like an error
        self.assertAlmostEqual(pacer.delay(), 5.12)
        for _ in range(60):
            pacer.record(200, 1.0)
        self.assertEqual(pacer.delay(), 0.0)

    def test_pacer_spaces_page_loads(self):
        pacer = crawler.Pacer(max_page_loads_per_minute=120)    # one every 0.5 s
        self.assertEqual(pacer.wait_s(), 0.0)
        self.assertGreater(pacer.wait_s(), 0.4)


class TestSiteCoverage(CrawlTestCase):

    def types_config(self, **site):
        return self.config(
            app="types", start_url=f"{self.base}/types/index.html", pages=[],
            limits={"max_states_per_page": 6, "max_actions_per_state": 6, "max_depth": 1,
                    "max_minutes_per_page": 3, "action_timeout_ms": 8000},
            site={"max_pages": 12, "max_pages_per_template": 5, **site},
        )

    def tearDown(self):
        LoggingHandler.robots = None
        super().tearDown()

    def test_sitemap_pages_are_crawled(self):
        LoggingHandler.robots = "User-agent: *\nSitemap: /types/sitemap_index.xml\n"
        entries = crawler.crawl_site(self.types_config(), self.tmp / "run", browser=self.browser)

        crawled = {e["url"].split("/types/")[-1] for e in entries if e["status"] == "crawled"}
        self.assertIn("only-in-sitemap.html", crawled)           # not linked from any page
        self.assertNotIn("outside.html", " ".join(e["url"] for e in entries))   # other domain: left out
        listed = json.loads((self.tmp / "run" / "sitemap_urls.json").read_text(encoding="utf-8"))
        self.assertEqual(len(listed), 2)

    def test_sitemap_run_is_the_same_with_workers(self):
        LoggingHandler.robots = "User-agent: *\nSitemap: /types/sitemap_index.xml\n"
        one = crawler.crawl_site(self.types_config(), self.tmp / "one", browser=self.browser)
        three = crawler.crawl_site(self.types_config(), self.tmp / "three", workers=3)

        def summary(entries):
            return [(e["url"], e["status"], e.get("reason"), e.get("light")) for e in entries]
        self.assertEqual(summary(one), summary(three))
        urls = [e["url"] for e in one if e["status"] == "crawled"]
        self.assertTrue(urls[-1].endswith("only-in-sitemap.html"), urls)   # after the pages links lead to

    def test_colour_variants_are_one_page(self):
        entries = crawler.crawl_site(self.types_config(use_sitemap=False), self.tmp / "run", browser=self.browser)
        alpha = [e for e in entries if "alpha.html" in e["url"] and e["status"] == "crawled"]
        self.assertEqual(len(alpha), 1, alpha)

    def products(self, entries):
        names = ("alpha.html", "beta.html", "gamma.html", "delta.html")
        return [e for e in entries if e["status"] == "crawled" and e["url"].split("/types/")[-1].split("?")[0] in names]

    def test_look_alike_pages_get_a_light_crawl(self):
        config = self.types_config(use_sitemap=False, page_types={"full_pages_per_type": 2})
        entries = crawler.crawl_site(config, self.tmp / "run", browser=self.browser)
        products = self.products(entries)

        self.assertEqual(len(products), 4)
        self.assertEqual([e["light"] for e in products], [False, False, True, True])
        self.assertEqual(len({e["page_type"] for e in products}), 1)       # one type
        light = products[2]
        report = json.loads((self.tmp / "run" / light["folder"] / "crawl_report.json").read_text(encoding="utf-8"))
        transitions = json.loads((self.tmp / "run" / light["folder"] / "transitions.json").read_text(encoding="utf-8"))
        self.assertEqual(report["states"], 1)
        self.assertFalse([t for t in transitions if t.get("restore")])     # no action performed
        self.assertTrue(any(link.endswith("/types/index.html") for link in report["links"]))   # links still recorded

    def test_page_types_are_the_same_with_workers(self):
        config = self.types_config(use_sitemap=False, page_types={"full_pages_per_type": 1})
        one = crawler.crawl_site(config, self.tmp / "one", browser=self.browser)
        three = crawler.crawl_site(config, self.tmp / "three", workers=3)

        def summary(entries):
            return [(e["url"], e["status"], e.get("light"), e.get("page_type"), e.get("states")) for e in entries]
        self.assertEqual(summary(one), summary(three))
        self.assertEqual([e["light"] for e in self.products(one)], [False, True, True, True])

    def test_pacing_slows_down_after_too_many_requests(self):
        LoggingHandler.busy = 1
        try:
            config = self.config(pages=[{"name": "busy", "url": f"{self.base}/busy.html"}])
            report, _, _, _ = self.crawl_page(config)
        finally:
            LoggingHandler.busy = 0
        self.assertTrue(report["finished"], report["error"])
        self.assertIn("wait: pacing", report["timing_s"])        # later loads waited after the 429


# ---------------------------------------------------------------
# Undo before replay, quick state check, error snapshots,
# run time limit, retry pass
# ---------------------------------------------------------------

class TestRound3(CrawlTestCase):

    def product_config(self, **extra):
        config = self.config(start_url=f"{self.base}/types/alpha.html",
                             pages=[{"name": "alpha", "url": f"{self.base}/types/alpha.html"}])
        config["limits"]["max_depth"] = 1
        config.update(extra)
        return config

    def test_undo_returns_without_reloading(self):
        report, states, transitions, _ = self.crawl_page(self.product_config())

        self.assertTrue(report["finished"], report["error"])
        restores = [t["restore"] for t in transitions if t.get("restore")]
        self.assertIn("undo", restores)                                   # gift wrap ticked again / size 7 again
        loads_with_undo = LoggingHandler.hits.count("/types/alpha.html")
        LoggingHandler.hits = []
        report2, states2, _, _ = self.crawl_page(self.product_config(undo=False), folder="no_undo")
        self.assertEqual([s["state_id"] for s in states], [s["state_id"] for s in states2])   # same states
        self.assertLess(loads_with_undo, LoggingHandler.hits.count("/types/alpha.html"))      # fewer page loads

    def test_undo_actions(self):
        undo = crawler.undo_action
        checkbox = {"type": "click", "target": {"element": {"tag": "input", "role": "checkbox", "cssPath": "#gift",
                    "attributes": {"type": "checkbox", "id": "gift"}, "selectors": [{"selector": "#gift", "kind": "id", "unique": True}]}}}
        self.assertEqual(undo(checkbox)["type"], "click")
        select = {"type": "select_other", "target": {"element": {"tag": "select", "role": "combobox", "formValue": "7",
                  "attributes": {"id": "size"}, "selectors": [{"selector": "#size", "kind": "id", "unique": True}]}}}
        self.assertEqual(undo(select), {"type": "select", "target": {"css": "#size"}, "value": "7"})
        add = {"type": "click", "target": {"element": {"tag": "button", "role": "button",
               "attributes": {"id": "add"}, "selectors": [{"selector": "#add", "kind": "id", "unique": True}]}}}
        self.assertIsNone(undo(add))                                      # "Add to cart" twice is not an undo
        search = {"type": "fill", "submit": True, "target": {"element": {"tag": "input", "role": "searchbox",
                  "formValue": "", "attributes": {"type": "search"}, "selectors": [{"selector": "#q", "kind": "id", "unique": True}]}}}
        self.assertIsNone(undo(search))

    def test_quick_check_confirms_returns(self):
        report, _, transitions, _ = self.crawl_page(self.product_config(undo=False))
        self.assertIn("check the state (quick)", report["timing_s"])
        self.assertTrue(any(t.get("restore") == "replay" for t in transitions))

    def test_failed_action_keeps_a_snapshot(self):
        config = self.config(pages=[{"name": "hidden", "url": f"{self.base}/hidden.html"}])
        config["limits"]["max_depth"] = 1
        config["limits"]["precheck_ms"] = 0                    # the covered button really fails
        _, _, transitions, page_dir = self.crawl_page(config)

        failed = [t for t in transitions if t["status"] == "failed"]
        self.assertTrue(failed)
        self.assertTrue((page_dir / (failed[0]["snapshot"] + crawler.screenshot_suffix(config))).exists())
        self.assertIn("Covered button", (page_dir / (failed[0]["snapshot"] + ".html")).read_text(encoding="utf-8"))

    def test_run_time_limit_stops_starting_pages(self):
        config = self.config(app="types", start_url=f"{self.base}/types/index.html", pages=[],
                             site={"max_pages": 10, "use_sitemap": False})
        entries = crawler.crawl_site(config, self.tmp / "run", browser=self.browser, max_hours=0.0001)

        self.assertEqual(len([e for e in entries if e["status"] == "crawled"]), 1)     # the first page only
        self.assertIn("run time limit", {e.get("reason") for e in entries})

    def test_failed_pages_are_retried_at_the_end(self):
        LoggingHandler.busy = 2                       # the first open of /busy.html fails (429 twice)
        try:
            config = self.config(app="busy", start_url=f"{self.base}/busy.html", pages=[],
                                 site={"max_pages": 3, "use_sitemap": False})
            config["limits"]["offline_wait_minutes"] = 0.01
            entries = crawler.crawl_site(config, self.tmp / "run", browser=self.browser)
        finally:
            LoggingHandler.busy = 0
        busy = next(e for e in entries if e["url"].endswith("/busy.html"))
        self.assertTrue(busy.get("retried"), busy)
        self.assertEqual(busy["status"], "crawled", busy)


# ---------------------------------------------------------------
# Unchanged actions without a scan, not-actionable controls, repeated
# controls, cheaper light pages, page-type summary, frames
# ---------------------------------------------------------------

class TestRound4(CrawlTestCase):

    def page(self, name, **extra):
        config = self.config(pages=[{"name": name, "url": f"{self.base}/{name}.html"}], **extra)
        config["limits"]["max_depth"] = 1
        return config

    def by_name(self, transitions):
        return {t["action"].get("name"): t for t in transitions if t["from_state"] == transitions[0]["from_state"]}

    def test_no_scan_after_an_action_that_changed_nothing(self):
        report, _, transitions, _ = self.crawl_page(self.page("unchanged"))
        self.assertTrue(report["finished"], report["error"])
        actions = self.by_name(transitions)

        self.assertEqual(actions["Nothing happens"]["status"], "no_change")
        self.assertTrue(actions["Nothing happens"].get("scan_skipped"))
        for name in ("Restyle me", "Write text", "Tick me"):              # a class, a text, a ticked box
            self.assertFalse(actions[name].get("scan_skipped"), name)
        self.assertEqual(actions["Restyle me"]["status"], "restyled")
        self.assertEqual(actions["Tick me"]["status"], "ok")

    def test_same_states_with_and_without_the_skip(self):
        _, states, transitions, _ = self.crawl_page(self.page("unchanged"))
        _, states2, transitions2, _ = self.crawl_page(self.page("unchanged", skip_unchanged_scan=False), folder="full")
        self.assertEqual([s["state_id"] for s in states], [s["state_id"] for s in states2])
        self.assertEqual([t["status"] for t in transitions], [t["status"] for t in transitions2])
        self.assertFalse(any(t.get("scan_skipped") for t in transitions2))

    def test_covered_control_is_not_actionable_quickly(self):
        report, _, transitions, page_dir = self.crawl_page(self.page("hidden"))
        stuck = self.by_name(transitions)["Covered button"]

        self.assertEqual(stuck["status"], "skipped")
        self.assertEqual(stuck["reason"], "not actionable: covered")
        self.assertLess(stuck["duration_ms"], 3000)                       # ~1 s check, not the 5 s wait
        self.assertNotIn("/clicked?stuck", LoggingHandler.hits)
        self.assertFalse((page_dir / "errors").exists())                  # not a failure: no snapshot
        self.assertEqual(report["skipped"].get("not actionable"), 1)
        self.assertEqual(self.by_name(transitions)["Works"]["restore"], "none")   # nothing was done: no reopen

    def test_hidden_slide_is_not_actionable(self):
        _, _, transitions, _ = self.crawl_page(self.page("gallery"))
        actions = self.by_name(transitions)

        self.assertEqual(actions["Zoom picture two"]["reason"], "not actionable: covered")   # by the current slide
        self.assertNotEqual(actions["Zoom picture one"]["status"], "skipped")
        self.assertIn("/clicked?one", LoggingHandler.hits)

    def test_repeated_controls_are_sampled_per_group(self):
        report, _, transitions, _ = self.crawl_page(self.page("repeated"))
        actions = self.by_name(transitions)

        acted = [n for n in ("Red", "Green", "Blue", "Black", "White", "Small", "Medium", "Large", "X-Large",
                             "XX-Large") if actions[n]["status"] != "skipped"]
        self.assertEqual(acted, ["Red", "Green", "Blue", "Small", "Medium", "Large"])   # 3 of each facet
        self.assertEqual(actions["White"]["reason"], "repeated (3 of 5 tried)")
        for name in ("Save", "Share", "Print"):                           # different buttons: all tried
            self.assertNotEqual(actions[name]["status"], "skipped", name)
        self.assertEqual(report["skipped"].get("repeated"), 4)

    def test_sampling_can_be_turned_off(self):
        config = self.page("repeated")
        config["limits"]["sample_repeated"] = 0
        _, _, transitions, _ = self.crawl_page(config)
        self.assertFalse([t for t in transitions if (t.get("reason") or "").startswith("repeated")])

    def test_light_pages_have_no_screenshot(self):
        config = self.config(app="types", start_url=f"{self.base}/types/index.html", pages=[],
                             site={"max_pages": 12, "max_pages_per_template": 5, "use_sitemap": False,
                                   "page_types": {"full_pages_per_type": 1}})
        entries = crawler.crawl_site(config, self.tmp / "run", browser=self.browser)

        light = [e for e in entries if e.get("light")]
        full = [e for e in entries if e["status"] == "crawled" and not e.get("light")]
        self.assertTrue(light and full)
        for entry in light:
            states = json.loads((self.tmp / "run" / entry["folder"] / "states.json").read_text(encoding="utf-8"))
            self.assertIsNone(states[0]["screenshot"])
            report = json.loads((self.tmp / "run" / entry["folder"] / "crawl_report.json").read_text(encoding="utf-8"))
            self.assertIn("wait: types of earlier pages", report["timing_s"])
        states = json.loads((self.tmp / "run" / full[0]["folder"] / "states.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(states[0]["screenshot"])

        summary = crawler.write_run_summary(self.tmp / "run")
        kinds = {kind["type"]: kind for kind in summary["page_types"]}
        product = next(kind for kind in kinds.values() if kind["light"])
        self.assertEqual(len(product["full"]), 1)
        self.assertEqual(product["pages"], len(product["full"]) + len(product["light"]))
        self.assertEqual(sum(kind["pages"] for kind in kinds.values()),
                         len([e for e in entries if e["status"] == "crawled"]))

    def test_page_type_summary(self):
        reports = [
            {"label": "a", "entry_url": "u/a", "page_type": "a", "light": False, "finished": True, "states": 3},
            {"label": "b", "entry_url": "u/b", "page_type": "a", "light": True, "finished": True, "states": 1},
            {"label": "c", "entry_url": "u/c", "page_type": "c", "light": False, "finished": True, "states": 2},
            {"label": "d", "entry_url": "u/d", "page_type": None, "light": False, "finished": False},
        ]
        summary = crawler.page_type_summary(reports)
        self.assertEqual([kind["type"] for kind in summary], ["a", "c"])
        self.assertEqual(summary[0]["full"], [{"page": "a", "url": "u/a", "finished": True, "states": 3}])
        self.assertEqual(summary[0]["light"], [{"page": "b", "url": "u/b", "finished": True}])

    def test_same_site_frame_is_scanned_and_crawled(self):
        config = self.page("frame")
        config["limits"]["max_depth"] = 2
        report, states, transitions, page_dir = self.crawl_page(config)
        self.assertTrue(report["finished"], report["error"])

        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        self.assertEqual([f["selector"] for f in scan["meta"]["frames"]], ["iframe#contact"])   # not the 1x1 one
        framed = [e for e in scan["elements"] if e["element"].get("frame")]
        self.assertTrue(framed and all(e["key"].startswith("frame1:") for e in framed))

        actions = self.by_name(transitions)
        self.assertEqual(actions["Send me the newsletter"]["status"], "ok")
        self.assertEqual(actions["Send me the newsletter"]["action"]["frame"], "iframe#contact")
        more = actions["More options"]
        self.assertEqual(more["status"], "ok")
        opened = next(s for s in states if s["reached_by"] == more["id"])
        # The new state's own action (inside the frame) is reached by replaying the frame click.
        call_back = [t for t in transitions if t["from_state"] == opened["state_id"]
                     and t["action"].get("name") == "Call me back"]
        self.assertTrue(call_back and call_back[0]["status"] != "failed", call_back)
        self.assertEqual(opened["path"][-1]["target"], {"css": more["action"]["selector"], "frame": "iframe#contact"})

    def test_frames_can_be_left_out(self):
        _, states, _, page_dir = self.crawl_page(self.page("frame", scan_frames=False))
        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        self.assertNotIn("frames", scan["meta"])


# ---------------------------------------------------------------
# Excluded frames, shared config defaults, read-only fields
# ---------------------------------------------------------------

class TestRound5(CrawlTestCase):

    def page(self, name, **extra):
        config = self.config(pages=[{"name": name, "url": f"{self.base}/{name}.html"}], **extra)
        config["limits"]["max_depth"] = 1
        return config

    def frames_scanned(self, config, folder):
        _, states, transitions, page_dir = self.crawl_page(config, folder=folder)
        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        return scan["meta"].get("frames"), transitions

    def test_excluded_frames_are_not_scanned(self):
        by_url, transitions = self.frames_scanned(self.page("frame", frame_exclude_patterns=["frame-form"]), "url")
        self.assertIsNone(by_url)
        self.assertFalse([t for t in transitions if t["action"].get("frame")])     # nor acted on
        by_selector, _ = self.frames_scanned(self.page("frame", frame_exclude_patterns=[r"iframe#contact"]), "sel")
        self.assertIsNone(by_selector)
        other, _ = self.frames_scanned(self.page("frame", frame_exclude_patterns=["nothing-like-this"]), "other")
        self.assertEqual([f["selector"] for f in other], ["iframe#contact"])

    def test_config_defaults_are_added(self):
        defaults = self.tmp / "defaults.json"
        defaults.write_text(json.dumps({"//": "note", "frame_exclude_patterns": ["toolbar"],
                                        "scan_frames": True}), encoding="utf-8")
        merged = crawler.with_defaults({"app": "a", "frame_exclude_patterns": ["own"], "scan_frames": False}, defaults)
        self.assertEqual(merged["frame_exclude_patterns"], ["toolbar", "own"])  # lists joined
        self.assertFalse(merged["scan_frames"])                                  # the config's own value wins
        self.assertNotIn("//", merged)
        self.assertNotIn("frame_exclude_patterns",
                         crawler.with_defaults({"app": "a", "use_defaults": False}, defaults))
        self.assertIn("__SYSTEM__Storefront", crawler.with_defaults({"app": "a"})["frame_exclude_patterns"])

    def test_read_only_field_is_not_actionable(self):
        _, _, transitions, _ = self.crawl_page(self.page("readonly", inputs={"search": "gadgets"}))
        actions = {t["action"].get("name"): t for t in transitions}

        # Not typed into: clicked (what opens a read-only search), which here opens nothing.
        locked = actions["Locked search"]
        self.assertEqual(locked["action"]["type"], "click")
        self.assertEqual(locked["status"], "no_change")
        self.assertFalse([t for t in transitions if t["action"].get("name") == "Locked search"
                          and t["action"]["type"] == "fill"])
        self.assertLess(locked["duration_ms"], 3000)                       # no 5 s wait
        self.assertNotEqual(actions["Open search"]["status"], "skipped")

    def test_frozen_page_fails_instead_of_hanging(self):
        config = self.page("frozen")
        config["limits"]["frozen_ms"] = 2000
        started = time.monotonic()

        report = crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)[0]

        self.assertFalse(report["finished"])
        self.assertIn("PageFrozen", report["error"])
        self.assertLess(time.monotonic() - started, 60)



class TestRound6(CrawlTestCase):

    def test_covered_and_read_only_controls(self):
        config = self.config(pages=[{"name": "covered", "url": f"{self.base}/covered.html"}],
                             inputs={"search": "gadgets"})
        config["limits"]["max_depth"] = 2
        _, states, transitions, _ = self.crawl_page(config)
        by_name = {}
        for t in transitions:
            by_name.setdefault(t["action"].get("name"), []).append(t)

        opened = by_name["Search products"][0]                    # read-only: clicked, not typed into
        self.assertEqual(opened["action"]["type"], "click")
        self.assertEqual(opened["status"], "ok")
        self.assertTrue(opened.get("clicked_spot"))                # the suggested term on top: its spot clicked
        typed = [t for t in by_name["Search products"] if t["action"]["type"] == "fill"]
        self.assertTrue(typed, transitions)                        # then typed into, in the opened state
        self.assertEqual(typed[0]["from_state"], opened["to_state"])
        self.assertEqual(typed[0]["action"]["value"], "gadgets")
        self.assertNotEqual(typed[0]["status"], "skipped")

        buy = by_name["Buy now"][0]                                # its own label on top
        self.assertEqual(buy["status"], "ok")
        blocked = by_name["Blocked"][0]                            # an unrelated banner on top: not clicked
        self.assertEqual(blocked["status"], "skipped")
        self.assertEqual(blocked["reason"], "not actionable: covered")

    def test_what_opens_is_explored_first(self):
        config = self.config(pages=[{"name": "covered", "url": f"{self.base}/covered.html"}],
                             inputs={"search": "gadgets"})
        config["limits"]["max_depth"] = 2
        _, _, transitions, page_dir = self.crawl_page(config)

        opened = next(t for t in transitions if t["action"].get("name") == "Search products" and t["action"]["type"] == "click")
        typed = next(t for t in transitions if t["action"]["type"] == "fill")
        performed = [t for t in transitions if t["status"] not in ("link", "skipped")]
        self.assertEqual(performed[performed.index(opened) + 1]["id"], typed["id"])   # straight after it opened
        report = json.loads((page_dir / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["coverage"]["complete"], report["coverage"])

    def test_alike_controls_last(self):
        def dot(n):
            return ({"type": "click", "target": {"element": {"key": f"d{n}", "tag": "button", "role": "button",
                                                             "cssPath": f"#dots > button:nth-of-type({n})"}}}, "act")
        single = ({"type": "click", "target": {"element": {"key": "menu", "tag": "button", "role": "button",
                                                           "cssPath": "#menu"}}}, "act")
        link = ({"type": "click", "target": {"element": {"key": "l"}}, "url": "x"}, "link")
        ordered = crawler._prioritized([dot(1), dot(2), dot(3), single, link])
        self.assertEqual([c[0]["target"]["element"]["key"] for c in ordered], ["l", "d1", "menu", "d2", "d3"])

    def test_coverage_and_the_next_run_fills_the_gaps(self):
        config = self.config(pages=[{"name": "states", "url": f"{self.base}/states.html"}],
                             site={"max_pages": 1, "use_sitemap": False})
        config["limits"]["max_actions_per_state"] = 1                       # gaps on purpose
        out = self.tmp / "site"

        crawler.crawl_site(config, out, browser=self.browser)
        first = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertFalse(first["coverage"]["complete"])
        self.assertEqual(first["coverage"]["why"].get("max_actions_per_state", 0), first["coverage"]["actions_not_tried"])
        summary = json.loads((out / "coverage.json").read_text(encoding="utf-8"))["summary"]
        self.assertEqual(summary["pages_with_gaps"], 1)

        entries = crawler.crawl_site(config, out, browser=self.browser)       # the same command again
        second = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertTrue(next(e for e in entries if e.get("folder") == "states").get("continued"))
        self.assertEqual(second["passes"], 2)
        self.assertGreater(second["transitions"], first["transitions"])
        self.assertLess(second["coverage"]["actions_not_tried"] + len(second["coverage"]["states_not_explored"]),
                        first["coverage"]["actions_not_tried"] + len(first["coverage"]["states_not_explored"]) + 1)
        transitions = json.loads((out / "states" / "transitions.json").read_text(encoding="utf-8"))
        done = [(t["from_state"], crawler._action_identity(t["action"])) for t in transitions
                if t["status"] not in ("link", "skipped")]
        self.assertEqual(len(done), len(set(done)))                          # nothing done twice

    def test_a_raised_max_depth_continues_a_complete_page(self):
        config = self.config(pages=[{"name": "states", "url": f"{self.base}/states.html"}],
                             site={"max_pages": 1, "use_sitemap": False})
        config["limits"]["max_depth"] = 1
        out = self.tmp / "site"
        crawler.crawl_site(config, out, browser=self.browser)
        first = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertTrue(first["coverage"]["complete"], first["coverage"])
        self.assertGreater(first["coverage"]["states_beyond_max_depth"], 0, "states stopped at depth 1")

        again = crawler.crawl_site(config, out, browser=self.browser)       # the same limit: reused
        self.assertTrue(next(e for e in again if e.get("folder") == "states").get("resumed"))

        config["limits"]["max_depth"] = 3                                     # raised since
        entries = crawler.crawl_site(config, out, browser=self.browser)
        entry = next(e for e in entries if e.get("folder") == "states")
        self.assertTrue(entry.get("continued"), entry)
        self.assertEqual(entry.get("deeper"), first["coverage"]["states_beyond_max_depth"])
        second = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(second["passes"], 2)
        self.assertGreater(second["transitions"], first["transitions"], "the deeper states were explored")
        explored = set(second["coverage"]["states_explored"])
        states = json.loads((out / "states" / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(any(s["depth"] == 1 and s["n"] in explored for s in states), "a depth-1 state explored now")
        transitions = json.loads((out / "states" / "transitions.json").read_text(encoding="utf-8"))
        done = [(t["from_state"], crawler._action_identity(t["action"])) for t in transitions
                if t["status"] not in ("link", "skipped")]
        self.assertEqual(len(done), len(set(done)), "nothing done twice")

        config["limits"]["max_depth"] = 1                                     # lowered: nothing to do
        lowered = crawler.crawl_site(config, out, browser=self.browser)
        self.assertTrue(next(e for e in lowered if e.get("folder") == "states").get("resumed"))

    def gap_config(self):
        config = self.config(pages=[{"name": "states", "url": f"{self.base}/states.html"}],
                             site={"max_pages": 1, "use_sitemap": False})
        config["limits"]["max_states_per_page"] = 2                          # the state limit, on purpose
        return config

    def test_a_continued_pass_has_its_own_state_budget(self):
        out = self.tmp / "site"
        crawler.crawl_site(self.gap_config(), out, browser=self.browser)
        first = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertIn("max_states_per_page", first["limits_hit"])
        self.assertEqual(first["states"], 2)

        crawler.crawl_site(self.gap_config(), out, browser=self.browser)      # the same command again
        second = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(second["passes"], 2)
        self.assertEqual(second["states"] - first["states"], 2)              # 2 new, not 1: its own budget

    def test_rounds_start_again_from_the_missing_pages(self):
        out = self.tmp / "site"
        entries, rounds = crawler.crawl_rounds(self.gap_config(), out, browser=self.browser)

        report = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertGreater(rounds, 1)
        self.assertTrue(report["coverage"]["complete"], report["coverage"])   # one command, no gaps left
        self.assertEqual(report["passes"], rounds)
        self.assertEqual(crawler.missing_pages(out, entries), {"gaps": [], "failed": []})
        summary = json.loads((out / "coverage.json").read_text(encoding="utf-8"))["summary"]
        self.assertEqual(summary["next_run"],                                 # other.html: over max_pages 1
                         "nothing left to fill; 1 pages over site.max_pages stay uncrawled unless it is raised")

        again, rounds = crawler.crawl_rounds(self.gap_config(), out, browser=self.browser)
        self.assertEqual(rounds, 1)                                           # nothing missing: one round
        self.assertTrue(all(e.get("resumed") for e in again if e["status"] == "crawled"))

    def test_a_run_summary_counts_this_run_only(self):
        config = self.gap_config()
        config["pages"].append({"name": "other", "url": f"{self.base}/other.html"})
        config["site"]["max_pages"] = 2
        out = self.tmp / "site"
        crawler.crawl_site(config, out, browser=self.browser)                  # an earlier run: both pages
        first = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))

        started = time.time()
        crawler.crawl_site(config, out, browser=self.browser)                  # this run: states continued, other kept
        summary = crawler.write_run_summary(out, time.time() - started, workers=1)

        report = json.loads((out / "states" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual([p["pass"] for p in report["pass_log"]], [1, 2])
        earlier, now = report["pass_log"]
        self.assertGreaterEqual(now["started_at"], earlier["ended_at"])
        self.assertEqual(now["work_left_before"], crawler.work_left(first["coverage"]))
        self.assertEqual(now["transitions_before"], first["transitions"])
        self.assertEqual((summary["pages"], summary["pages_this_run"], summary["pages_kept"], summary["passes"]),
                         (2, 1, 1, 1))
        self.assertAlmostEqual(summary["page_minutes"], round(now["seconds"] / 60, 1), places=1)
        self.assertEqual(summary["actions_performed"],
                         sum(1 for t in json.loads((out / "states" / "transitions.json").read_text(encoding="utf-8"))
                             [now["transitions_before"]:] if t["status"] in crawler.PERFORMED))
        self.assertIsNotNone(summary["workers_busy_percent"])
        self.assertEqual(len(summary["workers_busy_by_10_min"]), 1)
        self.assertEqual(sum(kind["pages"] for kind in summary["page_types"]), 2, "page types: the whole crawl")

    def test_rounds_hold_back_a_page_whose_work_grows(self):
        self.assertTrue(crawler.growing({"pass_log": [{"work_left_before": 5, "work_left": 7}]}))
        self.assertFalse(crawler.growing({"pass_log": [{"work_left_before": 9, "work_left": 7}]}))
        self.assertFalse(crawler.growing({"pass_log": [{"work_left_before": None, "work_left": 7}]}), "a first pass")
        self.assertFalse(crawler.growing({}), "a report from before the pass log")
        out = self.tmp / "site"
        crawler.crawl_site(self.gap_config(), out, browser=self.browser)
        held = crawler.crawl_site(self.gap_config(), out, browser=self.browser, hold=frozenset({"states"}))
        entry = next(e for e in held if e.get("folder") == "states")
        self.assertTrue(entry.get("resumed"), "reused as it is, not continued")
        self.assertFalse(entry.get("continued"))

    def test_rounds_stop_at_max_rounds_and_keep_pages_failed_for_good(self):
        config = self.gap_config()
        config["pages"].append({"name": "missing", "url": f"{self.base}/missing.html"})
        config["site"]["max_pages"] = 2
        out = self.tmp / "site"

        entries, rounds = crawler.crawl_rounds(config, out, browser=self.browser, max_rounds=1)

        self.assertEqual(rounds, 1)
        self.assertEqual(crawler.missing_pages(out, entries),                  # the gap is left for a next run;
                         {"gaps": ["states"], "failed": []})                   # HTTP 404: failed for good
        LoggingHandler.hits = []
        crawler.crawl_site(config, out, browser=self.browser, recrawl_failed=False)
        self.assertNotIn("/missing.html", LoggingHandler.hits)                 # not opened again

    def test_next_run_says_what_a_rerun_does(self):
        self.assertEqual(crawler.next_run(0, 0, {}), "nothing left to fill")
        self.assertEqual(crawler.next_run(0, 0, {"excluded": 4}),
                         "nothing left to fill; 4 pages matching site.exclude_url_patterns are never crawled")
        text = crawler.next_run(2, 1, {"run time limit": 3, "template limit": 5})
        self.assertTrue(text.startswith("run the same command again: 2 pages with gaps are continued"), text)
        self.assertIn("1 failed pages are crawled again", text)
        self.assertIn("3 pages left by the run time limit are crawled", text)
        self.assertIn("5 pages over site.max_pages_per_template stay uncrawled unless it is raised", text)

    def test_generated_click_as_user(self):
        import subprocess

        import robot_generator

        suite = self.tmp / "click.robot"
        suite.write_text("\n".join([
            "*** Settings ***",
            "Library    Browser",
            "",
            "*** Test Cases ***",
            "Covered Search Field Opens",
            f"    New Browser    chromium    headless=True    channel={robot_generator.DEFAULT_BROWSER_CHANNEL}",
            f"    New Page    {self.base}/covered.html",
            "    Click As User    input.search-field",           # under its placeholder: the spot
            "    Get Property    input.search-field    readOnly    ==    ${False}",
            "    Click As User    .cta button",                  # under its own label: the spot
            "    Wait For Elements State    id=done    visible    timeout=5s",
            "",
            "Covered Field After A Dialog Closes",                # looks again once the dialog is gone
            f"    New Page    {self.base}/covered_later.html",
            "    Click As User    input.search-field",
            "    Get Property    input.search-field    readOnly    ==    ${False}",
            "",
            "Banner On Top Is Not Clicked Through",
            "    New Page    " + f"{self.base}/covered.html",
            "    Set Browser Timeout    2s",
            "    Run Keyword And Expect Error    *    Click As User    id=blocked",
            "",
            "*** Keywords ***",
        ] + robot_generator.CLICK_AS_USER) + "\n", encoding="utf-8")

        # Plain utf-8: robot takes PYTHONIOENCODING as an encoding name (see orchestrator.child_env).
        result = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(self.tmp / "robot"), str(suite)],
                                capture_output=True, text=True, timeout=300,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stdout[-3000:])


# ---------------------------------------------------------------
# Signed-in crawls (identities, secrets) and journeys
# ---------------------------------------------------------------

class TestIdentities(CrawlTestCase):

    EMAIL = "qa.user@example.com"
    PASSWORD = "s3cret-Pass"

    def setUp(self):
        super().setUp()
        crawler._SECRETS.clear()
        self.credentials = self.tmp / "credentials.json"
        self.credentials.write_text(json.dumps({"user": self.EMAIL, "password": self.PASSWORD}), encoding="utf-8")

    def tearDown(self):
        crawler._SECRETS.clear()
        super().tearDown()

    def account_config(self, login=True, **extra):
        identity = {
            "login_url": f"{self.base}/account/login.html",
            "signed_in": {"text": "My Account"},
            "deny_actions": ["change password"],
        }
        if login:
            identity["login"] = [
                {"type": "fill", "target": {"css": "#email"}, "value": "${secret:user}"},
                {"type": "fill", "target": {"css": "#password"}, "value": "${secret:password}"},
                {"type": "click", "target": {"role": "button", "name": "Sign in"}},
            ]
        settings = dict(
            app="account", start_url=f"{self.base}/account/index.html",
            deny_actions=["sign out"], credentials_file=str(self.credentials),
            sessions_dir=str(self.tmp / "sessions"), identities={"registered": identity},
            pages=[{"name": "account", "url": f"{self.base}/account/index.html", "identity": "registered"}],
        )
        return self.config(**{**settings, **extra})

    def output_text(self, folder):
        return "\n".join(path.read_text(encoding="utf-8", errors="ignore")
                         for path in (self.tmp / folder).rglob("*") if path.suffix in (".json", ".html"))

    def test_sign_in_saves_the_session_and_the_page_is_crawled_signed_in(self):
        config = self.account_config()
        session = crawler.sign_in(config, "registered", headed=False, browser=self.browser)
        self.assertTrue(session.exists())
        self.assertIn("auth", session.read_text(encoding="utf-8"))
        hits_before_crawl = len(LoggingHandler.hits)

        report, states, transitions, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        self.assertEqual(report["identity"], "registered")
        self.assertEqual(states[0]["title"], "My Account")            # not redirected to the login page
        self.assertNotIn("/account/login.html", LoggingHandler.hits[hits_before_crawl:])   # the saved session was used
        self.assertTrue(any(t["action"].get("name") == "Show details" and t["status"] == "ok" for t in transitions))
        self.assertEqual(self.hits("password"), 0)                   # the identity's deny_actions
        self.assertEqual(self.hits("signout"), 0)                    # the config's deny_actions

    def test_no_secret_in_any_output_file(self):
        report, _, _, _ = self.crawl_page(self.account_config())     # no session yet: the page signs in itself

        self.assertTrue(report["finished"], report["error"])
        written = self.output_text("run")
        self.assertNotIn(self.EMAIL, written)                        # shown on the page: "Signed in as ..."
        self.assertNotIn(self.PASSWORD, written)
        self.assertIn("${secret:user}", written)
        self.assertTrue((self.tmp / "sessions" / "account_registered.json").exists())   # saved for the next pages

    def test_expired_session_is_signed_in_again(self):
        config = self.account_config()
        (self.tmp / "sessions").mkdir()
        (self.tmp / "sessions" / "account_registered.json").write_text(
            json.dumps({"cookies": [], "origins": []}), encoding="utf-8")

        report, states, _, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        self.assertEqual(states[0]["title"], "My Account")
        self.assertIn("auth", (self.tmp / "sessions" / "account_registered.json").read_text(encoding="utf-8"))

    def test_expired_session_without_login_steps_fails_the_page(self):
        report, _, _, _ = self.crawl_page(self.account_config(login=False))

        self.assertFalse(report["finished"])
        self.assertIn("--sign-in registered", report["error"])

    def test_identity_for_the_whole_run(self):
        config = self.account_config(identity="registered",
                                     pages=[{"name": "orders", "url": f"{self.base}/account/orders.html"}])

        report, states, _, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        self.assertEqual(report["identity"], "registered")
        self.assertEqual(states[0]["title"], "Order history")

    def test_credentials_file_must_be_git_ignored(self):
        tracked = Path(__file__).resolve()                           # a file git tracks
        with self.assertRaises(crawler.MissingSecret) as raised:
            crawler.use_credentials({"credentials_file": str(tracked)})
        self.assertIn("not git-ignored", str(raised.exception))

    def test_missing_secret_is_named_not_guessed(self):
        crawler._SECRETS.clear()
        with self.assertRaises(crawler.MissingSecret) as raised:
            crawler.resolve_secrets("${secret:nobody}")
        self.assertIn("nobody", str(raised.exception))
        self.assertEqual(crawler.resolve_secrets("plain ${search}"), "plain ${search}")   # inputs are not secrets

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")


class TestJourneys(CrawlTestCase):

    def journey_config(self, steps=None, **extra):
        steps = steps or [
            {"type": "click", "target": {"text": "Sample item"}},
            {"crawl": "product", "limits": {"max_depth": 0}},
            {"type": "click", "target": {"role": "button", "name": "Add to cart"}},
            {"expect": {"text": "1 item in your cart"}},
            {"type": "click", "target": {"role": "link", "name": "Checkout"}},
            {"expect": {"url": "/shop/checkout"}},
            {"crawl": "checkout", "limits": {"max_depth": 0}},
            {"type": "click", "target": {"text": "Continue to payment"}},
            {"crawl": "payment", "stop": True},
        ]
        settings = dict(
            app="shop", start_url=f"{self.base}/shop/index.html", pages=[], deny_actions=["delete"],
            inputs={"email": "qa@example.com"},
            journeys=[{"name": "checkout", "steps": steps,
                       "reset": [{"type": "goto", "url": f"{self.base}/clicked?reset"}]}],
        )
        return self.config(**{**settings, **extra})

    def test_checkpoints_are_crawled_through_the_journey(self):
        reports = crawler.crawl_pages(self.journey_config(), self.tmp / "run", browser=self.browser)

        self.assertEqual([r["page"] for r in reports], ["checkout_product", "checkout_checkout", "checkout_payment"])
        self.assertTrue(all(r["finished"] for r in reports), [r["error"] for r in reports])
        for report, url in zip(reports, ("product.html", "checkout.html", "payment.html")):
            states = json.loads((self.tmp / "run" / report["page"] / "states.json").read_text(encoding="utf-8"))
            self.assertTrue(states[0]["url"].endswith(url), states[0]["url"])   # not the empty cart
            self.assertEqual(report["journey"]["name"], "checkout")
        self.assertGreater(self.hits("reset"), 0)                    # reset steps before each open

    def test_stop_checkpoint_never_moves_on(self):
        # "Pay now" is not in deny_actions: the stop alone keeps it unclicked.
        reports = crawler.crawl_pages(self.journey_config(), self.tmp / "run", only="checkout_payment",
                                      browser=self.browser)

        self.assertTrue(reports[0]["finished"], reports[0]["error"])
        self.assertEqual(self.hits("paid"), 0)
        transitions = json.loads((self.tmp / "run" / "checkout_payment" / "transitions.json").read_text(encoding="utf-8"))
        statuses = {t["action"].get("name"): t["status"] for t in transitions}
        self.assertEqual(statuses.get("Save card"), "ok")            # other controls are still crawled
        self.assertGreaterEqual(reports[0]["skipped"].get("journey stop", 0), 1, reports[0]["skipped"])

    def test_journey_pre_actions_run_before_its_steps_only(self):
        to_checkout = [
            {"type": "click", "target": {"role": "link", "name": "Checkout"}},
            {"expect": {"url": "/shop/checkout"}},
            {"crawl": "checkout", "stop": True},
        ]
        # What the journey needs first (a bag with an item), not part of its steps.
        fill_bag = [{"type": "click", "target": {"text": "Sample item"}},
                    {"type": "click", "target": {"role": "button", "name": "Add to cart"}}]
        config = self.journey_config(to_checkout, journey_pre_actions=fill_bag,
                                     pages=[{"name": "home", "url": f"{self.base}/shop/index.html"}])

        pages = {p["name"]: p for p in crawler.with_journeys(config)["pages"]}
        self.assertEqual(pages["checkout_checkout"]["pre_actions"], fill_bag)
        self.assertNotIn("pre_actions", pages["home"])                  # the rest of the site goes without
        own = [{"type": "click", "target": {"text": "Other"}}]
        config["journeys"][0]["pre_actions"] = own                       # a journey's own win
        self.assertEqual(crawler.with_journeys(config)["pages"][-1]["pre_actions"], own)
        del config["journeys"][0]["pre_actions"]

        reports = crawler.crawl_pages(config, self.tmp / "run", only="checkout", browser=self.browser)
        self.assertTrue(reports[0]["finished"], reports[0]["error"])
        states = json.loads((self.tmp / "run" / "checkout_checkout" / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("checkout.html"), states[0]["url"])   # not the empty cart
        # Without them the journey breaks at once (no bag: no Checkout link).
        reports = crawler.crawl_pages({**config, "journey_pre_actions": []}, self.tmp / "without", only="checkout",
                                      browser=self.browser)
        self.assertIn("journey checkout broke at step 1", reports[0]["error"] or "")

    def test_broken_journey_fails_its_checkpoints(self):
        steps = [
            {"type": "click", "target": {"text": "Sample item"}},
            {"expect": {"text": "Sold out"}},
            {"crawl": "product"},
            {"crawl": "later"},
        ]
        reports = crawler.crawl_pages(self.journey_config(steps), self.tmp / "run", browser=self.browser)

        self.assertEqual([r["finished"] for r in reports], [False, False])
        for report in reports:
            self.assertIn("journey checkout broke at step 2", report["error"])
            self.assertEqual(report["states"], 0)                     # no wrong state recorded

    def test_optional_step_not_found_does_not_break_the_journey(self):
        steps = [
            {"type": "click", "target": {"css": "#no-such-banner"}, "optional": True},
            {"type": "click", "target": {"text": "Sample item"}},
            {"crawl": "product", "limits": {"max_depth": 0}},
        ]
        reports = crawler.crawl_pages(self.journey_config(steps), self.tmp / "run", browser=self.browser)

        self.assertTrue(reports[0]["finished"], reports[0]["error"])
        states = json.loads((self.tmp / "run" / "checkout_product" / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("product.html"), states[0]["url"])

    def test_a_journey_checkpoint_starts_in_a_session_of_its_own(self):
        # The run's saved session (an earlier page's cart, an entered email)
        # is not where a checkpoint starts, and it saves none for others.
        run_state = crawler.new_run_state()
        run_state["session"] = {"cookies": [{"name": "cart", "value": "earlier-crawl", "domain": "127.0.0.1",
                                             "path": "/", "expires": -1, "httpOnly": False, "secure": False,
                                             "sameSite": "Lax"}], "origins": []}
        config = crawler.with_journeys(self.journey_config())
        page = next(p for p in config["pages"] if p["name"] == "checkout_product")
        crawl = crawler.PageCrawl(self.browser, config, page, self.tmp / "own", run_state=run_state)
        try:
            crawl.open_entry()
            cookies = {c["name"] for c in crawl.context.cookies()}
        finally:
            crawl.context.close()
        self.assertNotIn("cart", cookies)
        self.assertEqual(run_state["session"]["cookies"][0]["value"], "earlier-crawl")   # not replaced either

    def test_a_step_whose_selector_finds_nothing_uses_a_fallback(self):
        steps = [
            {"type": "click", "target": {"css": 'role=link[name="Sample item (old name)"s]',
                                         "fallbacks": ["#no-such-link", "text=Sample item"]}},
            {"crawl": "product", "limits": {"max_depth": 0}},
        ]
        reports = crawler.crawl_pages(self.journey_config(steps), self.tmp / "run", browser=self.browser)

        self.assertTrue(reports[0]["finished"], reports[0]["error"])
        states = json.loads((self.tmp / "run" / "checkout_product" / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("product.html"), states[0]["url"])

    def test_the_journey_goes_on_where_the_application_skipped_ahead(self):
        # The application skips a step it does not need (a saved address):
        # the page is already where a later URL expectation says.
        steps = [
            {"type": "click", "target": {"text": "Sample item"}},
            {"expect": {"url": "/shop/shipping"}},
            {"type": "click", "target": {"css": "#shipping-only-control"}},
            {"expect": {"url": "/shop/product"}},
            {"crawl": "product", "limits": {"max_depth": 0}},
        ]
        reports = crawler.crawl_pages(self.journey_config(steps), self.tmp / "run", browser=self.browser)
        self.assertTrue(reports[0]["finished"], reports[0]["error"])

        # Not met by any later expectation: the journey breaks as before.
        self.assertIsNone(crawler.skipped_ahead("http://x/shop/cart", [{"expect": {"url": "/shop/payment"}}], 0))
        self.assertEqual(crawler.skipped_ahead("http://x/shop/payment#p", [{"type": "click"},
                                                                          {"expect": {"url": "/shop/payment"}}], 0), 2)

    def test_journey_step_on_a_denied_action_is_refused(self):
        steps = [{"type": "click", "target": {"text": "Pay now"}}, {"crawl": "paid"}]
        with self.assertRaises(ValueError) as raised:
            crawler.with_journeys(self.journey_config(steps, deny_actions=["pay now"]))
        self.assertIn("deny_actions", str(raised.exception))
        allowed = [{**steps[0], "allow_denied": True}, steps[1]]
        self.assertEqual(len(crawler.with_journeys(self.journey_config(allowed, deny_actions=["pay now"]))["pages"]), 1)

    def test_journeys_in_site_mode_are_listed_pages(self):
        config = self.journey_config(site={"max_pages": 6, "max_pages_per_template": 2, "use_sitemap": False,
                                           "follow_flows": False})
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)

        names = [e.get("name") for e in entries if e["status"] == "crawled"]
        self.assertEqual(names[:3], ["checkout_product", "checkout_checkout", "checkout_payment"])
        self.assertEqual(self.hits("paid"), 0)

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")


# ---------------------------------------------------------------
# Backlog S3, S4, C4, C5, R1, R2
# ---------------------------------------------------------------

class TestBacklog(CrawlTestCase):

    def hits(self, what):
        return sum(1 for hit in LoggingHandler.hits if hit == f"/clicked?{what}")

    def test_menu_item_shown_on_hover_is_clicked(self):
        # S3: the item is hidden until its menu is hovered; the crawler hovers it first.
        page = self.browser.new_page()
        try:
            page.goto(f"{self.base}/hovermenu.html")
            action = {"type": "click", "target": {"css": "#nf"}}
            self.assertIsNone(crawler.precheck(page, action, 2000))
            page.mouse.move(0, 0)                                   # a replay starts away from the menu
            crawler.perform(page, action, timeout_ms=3000)
            page.wait_for_timeout(300)
        finally:
            page.close()
        self.assertEqual(self.hits("featured"), 1)

    def test_state_that_replays_differently_is_given_up_on(self):
        # S4: each replay of "Open panel" shows another panel.
        config = self.config(start_url=f"{self.base}/drift.html", pages=[{"name": "drift", "reach": []}],
                             limits={"max_states_per_page": 20, "max_actions_per_state": 20, "max_depth": 2,
                                     "max_minutes_per_page": 5, "action_timeout_ms": 8000})

        report, states, transitions, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        coverage = report["coverage"]
        self.assertEqual(len(coverage["states_not_replayable"]), 1, coverage)
        self.assertGreaterEqual(coverage["actions_left_unreplayable"], 1, coverage)
        restores = [t for t in transitions if (t.get("reason") or "").startswith("restore: replay reached state")]
        self.assertEqual(len(restores), crawler.MAX_REPLAY_MISSES)   # then no more replays are wasted
        self.assertTrue(coverage["complete"], coverage)              # not a gap a rerun could fill

    def test_the_page_as_it_opened_once_is_given_up_after_one_reopen(self):
        # The banner changes once the page was acted on: the state it opened in never comes back.
        config = self.config(start_url=f"{self.base}/loadvariant.html", pages=[{"name": "variant", "reach": []}],
                             limits={"max_states_per_page": 20, "max_actions_per_state": 20, "max_depth": 1,
                                     "max_minutes_per_page": 5, "action_timeout_ms": 8000})

        report, states, transitions, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        opened = next(s for s in states if s["n"] == 1)
        self.assertEqual(opened["path"], [])
        misses = [t for t in transitions if t["from_state"] == opened["state_id"]
                  and (t.get("reason") or "").startswith("restore: replay reached state")]
        self.assertEqual(len(misses), 1, "a replay with no steps is only another reopen")
        self.assertIn(1, report["coverage"]["states_not_replayable"])
        self.assertGreaterEqual(report["coverage"]["actions_left_unreplayable"], 2, report["coverage"])

    def test_a_state_whose_steps_no_longer_run_is_given_up_on(self):
        # The panel's state is reached by "Open panel"; once a panel button was clicked the page no longer shows it.
        config = self.config(start_url=f"{self.base}/stepsgone.html", pages=[{"name": "gone", "reach": []}],
                             limits={"max_states_per_page": 20, "max_actions_per_state": 20, "max_depth": 2,
                                     "max_minutes_per_page": 5, "action_timeout_ms": 3000})

        report, states, transitions, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        panel = next(s for s in states if s["depth"] == 1)
        broken = [t for t in transitions if t["from_state"] == panel["state_id"]
                  and (t.get("reason") or "").startswith("restore: could not run")]
        self.assertEqual(len(broken), crawler.MAX_REPLAY_MISSES, "then its other actions are left, not each tried")
        self.assertIn(panel["n"], report["coverage"]["states_not_replayable"])
        self.assertGreaterEqual(report["coverage"]["actions_left_unreplayable"], 1, report["coverage"])

    def test_flow_to_a_page_that_differs_from_the_direct_one(self):
        # C4: cart.html opens directly without a redirect, but empty; through add to cart it is another page.
        config = self.config(app="flow2", start_url=f"{self.base}/flow2/index.html", pages=[],
                             limits={"max_states_per_page": 6, "max_actions_per_state": 6, "max_depth": 2,
                                     "max_minutes_per_page": 3, "action_timeout_ms": 8000},
                             site={"max_pages": 12, "max_pages_per_template": 3, "use_sitemap": False})

        entries = crawler.crawl_site(config, self.tmp / "flow2", browser=self.browser)

        def entry(page, flow):
            return next(e for e in entries if e["url"].endswith(f"/flow2/{page}") and bool(e.get("flow")) == flow)

        self.assertFalse(entry("cart.html", False).get("redirected_to"))
        cart_flow = entry("cart.html", True)
        self.assertEqual(cart_flow["status"], "crawled", cart_flow)
        self.assertIs(cart_flow["same_as_direct"], False)
        self.assertFalse(cart_flow.get("light"))                     # crawled fully
        states = json.loads((self.tmp / "flow2" / cart_flow["folder"] / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(states[0]["url"].endswith("/flow2/cart.html"))
        help_flow = entry("help.html", True)                           # the same page either way
        self.assertIs(help_flow["same_as_direct"], True)
        self.assertTrue(help_flow.get("light"))

    def test_ignored_page_parts_are_no_state(self):
        # C5: ignore_selectors leaves the promo bar out of the state id and of what changed.
        from page_scanner import scan_page
        page = self.browser.new_page()
        try:
            page.goto(f"{self.base}/promo-bar.html")
            scan = crawler.mark_ignored(page, scan_page(page, page_name="promo", build="test"), [".promo-bar"])
        finally:
            page.close()
        ignored = [e["element"].get("accessibleName") for e in scan["elements"] if e["element"].get("ignoredInState")]
        self.assertEqual(ignored, ["Free shipping today"])
        other = json.loads(json.dumps(scan))
        for entry in other["elements"]:
            if entry["element"].get("ignoredInState"):
                entry["element"]["accessibleName"] = entry["element"]["text"] = "Members get 20% off"
        self.assertEqual(crawler.state_id(scan), crawler.state_id(other))
        unmarked = json.loads(json.dumps(other))
        for entry in unmarked["elements"]:
            entry["element"].pop("ignoredInState", None)
        self.assertNotEqual(crawler.state_id(scan), crawler.state_id(unmarked))

    def test_blocked_session_is_started_afresh(self):
        # R2: the saved session carries the cookie the server refuses (403).
        config = self.config(start_url=f"{self.base}/guard.html", pages=[{"name": "guard", "reach": []}])

        report, states, _, _ = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        self.assertTrue(report["fresh_sessions"], report)
        self.assertIn("HTTP 403", report["fresh_sessions"][0])

        off, _, _, _ = self.crawl_page(dict(config, fresh_session_when_blocked=False), folder="off")
        self.assertFalse(off["finished"])
        self.assertIn("HTTP 403", off["error"])


class TestAutoWorkers(unittest.TestCase):
    # R1: pages start only while the machine has room.

    def test_workers_value(self):
        count, auto = crawler.parse_workers("auto")
        self.assertTrue(auto)
        self.assertTrue(1 <= count <= crawler.AUTO_MAX_WORKERS)
        self.assertEqual(crawler.parse_workers(4), (4, False))
        self.assertEqual(crawler.parse_workers("3"), (3, False))
        self.assertTrue(crawler.auto_workers({"workers": 4, "auto_workers": True}))
        self.assertFalse(crawler.auto_workers({"workers": 4}))

    def test_room_from_memory_and_cpu(self):
        per, reserve = crawler.AUTO_WORKER_MEMORY_MB, crawler.AUTO_RESERVE_MB
        self.assertEqual(crawler.room_for(2, 6, reserve + 3 * per, 20), 5)    # memory for three more
        self.assertEqual(crawler.room_for(2, 6, reserve + 10 * per, 20), 6)   # never above workers
        self.assertEqual(crawler.room_for(2, 6, reserve + 10 * per, 95), 2)   # CPU busy: none more
        self.assertEqual(crawler.room_for(0, 6, 100, 99), 1)                  # always one page
        self.assertEqual(crawler.room_for(3, 6, None, None), 6)               # nothing measured: workers

    def test_pool_capacity(self):
        self.assertEqual(crawler.PagePool(4).capacity(0), 4)                 # not auto-scaled
        pool = crawler.PagePool(4, auto=True)
        patch = crawl_patch.object(crawler, "free_memory_mb",
                                   lambda: crawler.AUTO_RESERVE_MB + crawler.AUTO_WORKER_MEMORY_MB)
        patch.start()
        try:
            pool._room = (0.0, 4)
            pool._cpu.percent = lambda: 10.0
            self.assertEqual(pool.capacity(1), 2)
        finally:
            patch.stop()
        self.assertIsNotNone(crawler.free_memory_mb())                       # readable on this machine


class TestTextPassAndSite(CrawlTestCase):
    """Plain text read for checks (text pass); nothing outside allowed_domains is crawled."""

    def test_plain_texts_are_added_to_the_scan(self):
        config = self.config(start_url=f"{self.base}/textpass.html", pages=[{"name": "textpass", "reach": []}])

        report, states, transitions, page_dir = self.crawl_page(config)

        self.assertTrue(report["finished"], report["error"])
        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        texts = {(e["element"].get("text") or "").strip() for e in scan["elements"] if e["element"].get("textPass")}
        self.assertIn("$36.00", texts)
        self.assertIn("1 item in your cart", texts)
        self.assertFalse(any("far too long" in t for t in texts))          # longer than one value
        self.assertNotIn("Add to Bag", texts)                              # a control: scanned already
        self.assertNotIn("Category", texts)
        keys = [e["key"] for e in scan["elements"]]
        self.assertEqual(len(keys), len(set(keys)))
        # The price changes when the button is clicked: no new state, and the text is never acted on.
        add = next(t for t in transitions if t["action"].get("name") == "Add to Bag")
        self.assertNotEqual(add["status"], "ok", add)
        self.assertEqual(len(states), 1)
        acted = {t["action"].get("name") for t in transitions}
        self.assertNotIn("$36.00", acted)

    def test_text_pass_can_be_turned_off(self):
        config = self.config(start_url=f"{self.base}/textpass.html", pages=[{"name": "textpass", "reach": []}],
                             text_pass=False)
        _, states, _, page_dir = self.crawl_page(config)
        scan = json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8"))
        self.assertFalse([e for e in scan["elements"] if e["element"].get("textPass")])

    def test_text_is_only_for_checks_in_the_pipeline(self):
        import dom_pruner
        import locator_agent
        element = dom_pruner.normalize_element({"key": "priceSales", "element": {
            "tag": "span", "role": "", "text": "$36.00", "textPass": True,
            "selectors": [{"selector": ".price-sales", "kind": "class", "unique": True}]}})
        self.assertTrue(element["text_pass"])
        click = {"step": 1, "action": "Click", "action_type": "CLICK", "description": "Click on $36.00"}
        accepted, reason = locator_agent.evaluate_action_evidence(click, element)
        self.assertFalse(accepted)
        self.assertIn("text pass", reason)
        verify = {"step": 2, "action": "Verify", "action_type": "VERIFY", "description": "Verify the price is \"$36.00\"",
                  "expected_value": "$36.00"}
        self.assertNotIn("text pass", locator_agent.evaluate_action_evidence(verify, element)[1])

    def test_a_page_that_leaves_the_site_is_not_crawled(self):
        config = self.config(start_url=f"{self.base}/offsite.html", allowed_domains=["127.0.0.1"],
                             pages=[{"name": "away", "url": f"http://localhost:{self.server.server_address[1]}/other.html"},
                                    {"name": "offsite", "url": f"{self.base}/offsite.html"}])

        reports = crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)

        self.assertFalse(reports[0]["finished"])
        self.assertIn("outside allowed_domains", reports[0]["error"])
        self.assertTrue(reports[1]["finished"], reports[1]["error"])
        states = json.loads((self.tmp / "run" / "offsite" / "states.json").read_text(encoding="utf-8"))
        self.assertTrue(all("127.0.0.1" in s["url"] for s in states))
        transitions = json.loads((self.tmp / "run" / "offsite" / "transitions.json").read_text(encoding="utf-8"))
        away = next(t for t in transitions if t["action"].get("name") == "Visit the live site")
        self.assertEqual(away["status"], "left_site", away)



# ---------------------------------------------------------------
# Frames of other sites: a payment provider's card fields (J6)
# ---------------------------------------------------------------

class TestProviderFrames(CrawlTestCase):
    """Cross-site iframes are scanned only when frame_allow_patterns names them."""

    def scan_of(self, **extra):
        config = self.config(start_url=f"{self.base}/payment-frame.html", pages=[{"name": "payment", "reach": []}],
                             **extra)
        report, states, transitions, page_dir = self.crawl_page(config)
        self.assertTrue(report["finished"], report["error"])
        return json.loads((page_dir / states[0]["scan"]).read_text(encoding="utf-8")), transitions

    def test_cross_site_frames_are_left_out_by_default(self):
        scan, _ = self.scan_of()
        self.assertNotIn("frames", scan["meta"])
        self.assertFalse([e for e in scan["elements"] if e["element"].get("frame")])

    def test_allowed_provider_frame_is_scanned(self):
        scan, transitions = self.scan_of(frame_allow_patterns=[r"/card-fields\.html"])
        self.assertEqual([f["selector"] for f in scan["meta"]["frames"]], ["iframe#card"])   # not the advert
        framed = {e["element"].get("id") or e["key"]: e for e in scan["elements"] if e["element"].get("frame")}
        card = next(e for e in scan["elements"] if e["element"].get("frame") and "cardNumber" in json.dumps(e))
        self.assertEqual(card["element"]["frame"], "iframe#card")
        self.assertIn("localhost", card["element"]["frameUrl"])
        self.assertTrue(framed)
        # A card number is never made up: nothing is typed into the provider's fields.
        typed = [t for t in transitions if t["action"].get("frame") and t["action"].get("value")]
        self.assertFalse(typed, typed)

    def test_frame_elements_are_found_through_their_iframe(self):
        import dom_pruner
        from qe_common import get_dom_selector
        scan, _ = self.scan_of(frame_allow_patterns=[r"/card-fields\.html"])
        raw = next(e for e in scan["elements"] if e["element"].get("frame") and "cardNumber" in json.dumps(e))
        element = dom_pruner.normalize_element(raw)
        self.assertEqual(element["frame"], "iframe#card")
        selector = get_dom_selector(element)
        self.assertTrue(selector.startswith("iframe#card >>> "), selector)
        # The selector finds the field from the page, as the generated tests use it.
        page = self.browser.new_page()
        try:
            page.goto(f"{self.base}/payment-frame.html")
            frame, inner = selector.split(" >>> ", 1)
            page.frame_locator(frame).locator(inner).fill("4111 1111 1111 1111")
            self.assertEqual(page.frame_locator(frame).locator("#cardNumber").input_value(), "4111 1111 1111 1111")
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
