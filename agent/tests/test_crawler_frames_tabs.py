"""
Frames, shadow content, new tabs and other languages (GAP-12): an iframe inside an iframe is scanned with a frame
path its actions use; a field in an open shadow root has its value read, closed shadow roots are counted and named
in the page report; a same-site tab an action opens is crawled in site mode as a page of the same crawl, linked from
where it opened; a config's languages add their word lists, and the page's lang attribute is recorded.

Local pages only (a loopback server in this module); nothing outside is opened.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawler_frames_tabs -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
import page_names  # noqa: E402
from crawl_store import SITE, CrawlStore  # noqa: E402

FRAME = "style='width:400px;height:200px'"
PAGES = {
    "/nested.html": f"<html><body><h1>Nested</h1><iframe id='outer' src='/outer.html' {FRAME}></iframe></body></html>",
    "/outer.html": f"<html><body><input id='a' aria-label='Outer field'>"
                   f"<iframe id='inner' src='/inner.html' {FRAME}></iframe></body></html>",
    "/inner.html": "<html><body><button id='deep' onclick=\"this.textContent='Pressed'\">Deep</button></body></html>",
    "/shadow.html": """<html lang="de-AT"><body><h1>Konto</h1><open-box></open-box><closed-box></closed-box><script>
customElements.define('open-box', class extends HTMLElement { constructor() { super();
  this.attachShadow({mode: 'open'}).innerHTML = "<label>Suche <input id='q' value='hallo'></label>"; } });
customElements.define('closed-box', class extends HTMLElement { constructor() { super();
  this.attachShadow({mode: 'closed'}).innerHTML = "<button>Geheim</button>"; } });
</script></body></html>""",
    # A tab opened by a script (no link to follow); the partner tab is another site (localhost is not 127.0.0.1).
    "/opener.html": "<html><body><h1>Start</h1><button onclick=\"window.open('/help.html')\">Open help</button>"
                    "<button onclick=\"window.open(location.href.replace('127.0.0.1', 'localhost')"
                    ".replace('opener', 'partner'))\">Partner</button></body></html>",
    "/partner.html": "<html><body><h1>Partner</h1></body></html>",
    "/help.html": "<html><body><h1>Help</h1><p>Answers</p></body></html>",
    # SEC-60: a same-site tab that sends itself on to another site once loaded (a redirect after the page showed).
    "/hopper.html": "<html><body><h1>Start</h1><button onclick=\"window.open('/hop.html')\">Open offer</button>"
                    "<button onclick=\"window.open('/help.html')\">Open help</button></body></html>",
    "/hop.html": "<html><body><h1>Wait</h1><script>addEventListener('load', () => setTimeout(() => "
                 "location.replace(location.href.replace('127.0.0.1', 'localhost').replace('hop', 'partner')), "
                 "300))</script></body></html>",
    # GAP-43: the same, but only after the settle wait of the tab's first look (more than 1 s).
    "/lateopener.html": "<html><body><h1>Start</h1><button onclick=\"window.open('/late.html')\">Open late</button>"
                        "</body></html>",
    "/late.html": "<html><body><h1>Later</h1><script>addEventListener('load', () => setTimeout(() => "
                  "location.replace(location.href.replace('127.0.0.1', 'localhost').replace('late', 'latepartner')), "
                  "1800))</script></body></html>",
    "/latepartner.html": "<html><body><h1>Late partner</h1></body></html>",
}


class Handler(BaseHTTPRequestHandler):
    asked = []      # (host, path) of every request

    def do_GET(self):
        Handler.asked.append((self.headers.get("Host", "").split(":")[0], self.path.split("?")[0]))
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "").encode("utf-8"))

    def log_message(self, *args):
        pass


class BrowserCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
        self.tmp = Path(tempfile.mkdtemp(prefix="frames_tabs_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def open(self, path):
        context = self.browser.new_context()
        context.add_init_script(crawler.CLOSED_SHADOW_SCRIPT)
        self.addCleanup(context.close)
        tab = context.new_page()
        tab.goto(self.base + path)
        tab.wait_for_load_state("load")
        tab.wait_for_timeout(300)
        return tab

    @staticmethod
    def scan(target):
        from page_scanner import scan_page
        return scan_page(target, app="t", page_name="t", build="crawler")


class TestNestedFrames(BrowserCase):

    def test_an_iframe_in_an_iframe_is_scanned_with_its_frame_path(self):
        tab = self.open("/nested.html")
        scan = crawler.add_frame_scans(tab, self.scan(tab), self.scan)
        frames = {e["element"].get("frame") for e in scan["elements"] if e["element"].get("frame")}
        self.assertEqual(frames, {"iframe#outer", "iframe#outer >>> iframe#inner"}, scan["meta"].get("frames"))
        deep = next(e for e in scan["elements"] if (e["element"].get("text") or "").strip() == "Deep")
        self.assertEqual(deep["element"]["frame"], "iframe#outer >>> iframe#inner")
        crawler.locator_for(tab, {"css": "#deep", "frame": deep["element"]["frame"]}).click()
        self.assertEqual(tab.frame_locator("iframe#outer").frame_locator("iframe#inner").locator("#deep").inner_text(),
                         "Pressed", "an action finds it through the frame path")

    def test_frames_deeper_than_the_limit_are_named_not_scanned(self):
        tab = self.open("/nested.html")
        scan = crawler.add_frame_scans(tab, self.scan(tab), self.scan, max_depth=1)
        self.assertFalse([e for e in scan["elements"] if ">>>" in str(e["element"].get("frame") or "")])
        skipped = scan["meta"].get("frames_skipped") or []
        self.assertEqual([s["selector"] for s in skipped], ["iframe#outer >>> iframe#inner"])
        self.assertIn("more than 1 frames deep", skipped[0]["reason"])


class TestShadowAndLanguage(BrowserCase):

    def test_a_field_in_an_open_shadow_root_has_its_value_read(self):
        tab = self.open("/shadow.html")
        scan = crawler.add_form_values(tab, self.scan(tab))
        field = [e for e in scan["elements"] if e["element"].get("inShadowDom")
                 and (e["element"].get("tag") or "").lower() == "input"]
        self.assertTrue(field, [e["element"].get("cssPath") for e in scan["elements"]])
        # Read through the shadow root: a text field says it is filled, never its text (SEC-89).
        self.assertEqual(field[0]["element"].get("formValue"), "filled")

    def test_closed_shadow_roots_and_the_page_language_are_recorded(self):
        tab = self.open("/shadow.html")
        scan = crawler.add_page_language(tab, self.scan(tab))
        self.assertEqual(scan["meta"]["lang"], "de-AT")
        self.assertEqual(scan["meta"]["closed_shadow_roots"], 1)

    def test_a_crawl_reports_the_language_and_the_closed_shadow_roots(self):
        config = {
            "app": "t", "start_url": self.base + "/shadow.html", "allowed_domains": ["127.0.0.1"],
            "limits": {"max_states_per_page": 2, "max_actions_per_state": 2, "max_depth": 0,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "pages": [{"name": "page", "reach": []}], "capture_popups": False,
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        report = crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)[0]
        self.assertTrue(report["finished"], report["error"])
        self.assertEqual(report["language"], "de-AT")
        self.assertEqual(report["closed_shadow_roots"], 1)
        self.assertIn("cannot be read", report["closed_shadow_note"])


class TestNewTabs(BrowserCase):

    def test_a_same_site_tab_is_crawled_as_a_page_linked_from_where_it_opened(self):
        config = {
            "app": "t", "start_url": self.base + "/opener.html", "allowed_domains": ["127.0.0.1"],
            "limits": {"max_states_per_page": 4, "max_actions_per_state": 4, "max_depth": 1,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "pages": [], "capture_popups": False, "respect_robots_txt": False,
            "site": {"max_pages": 3, "use_sitemap": False, "flows": False},
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        out = self.tmp / "site"
        crawler.crawl_site(config, out, browser=self.browser)
        site = CrawlStore(out).read_json(SITE)
        opener = next(e for e in site if e["url"].endswith("/opener.html"))
        report = CrawlStore(out).read_report(opener["folder"])
        self.assertEqual([t["url"] for t in report["opened_tabs"]], [self.base + "/help.html"],
                         "same-site only: the partner site's tab is not a page of the crawl")
        helped = [e for e in site if e["url"] == self.base + "/help.html"]
        self.assertEqual(len(helped), 1, site)
        self.assertEqual(helped[0]["status"], "crawled")
        self.assertEqual(helped[0]["opened_from"], opener["url"])


    def test_a_tab_that_goes_to_another_site_after_it_opened_is_not_crawled(self):
        # SEC-60: the tab's address is read once it has settled, so a redirect off the site is seen.
        config = {
            "app": "t", "start_url": self.base + "/hopper.html", "allowed_domains": ["127.0.0.1"],
            "limits": {"max_states_per_page": 4, "max_actions_per_state": 4, "max_depth": 1,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "pages": [], "capture_popups": False, "respect_robots_txt": False,
            "site": {"max_pages": 3, "use_sitemap": False, "flows": False},
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        out = self.tmp / "site"
        crawler.crawl_site(config, out, browser=self.browser)
        site = CrawlStore(out).read_json(SITE)
        opener = next(e for e in site if e["url"].endswith("/hopper.html"))
        report = CrawlStore(out).read_report(opener["folder"])
        self.assertEqual([t["url"] for t in report["opened_tabs"]], [self.base + "/help.html"], report["opened_tabs"])
        self.assertFalse([e for e in site if "hop.html" in e["url"] or "partner" in e["url"]], site)


    def test_a_tab_that_leaves_the_site_late_is_dropped_and_the_other_site_is_never_loaded(self):
        # GAP-43: the redirect comes after the tab's first look (TAB_SETTLE_MS), so the tab is listed as a page of
        # the site; when its turn comes the browser must not load the other site, and the page is dropped with a note.
        config = {
            "app": "t", "start_url": self.base + "/lateopener.html", "allowed_domains": ["127.0.0.1"],
            "limits": {"max_states_per_page": 4, "max_actions_per_state": 4, "max_depth": 1,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "pages": [], "capture_popups": False, "respect_robots_txt": False,
            "site": {"max_pages": 3, "use_sitemap": False, "flows": False},
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        Handler.asked.clear()
        out = self.tmp / "site"
        crawler.crawl_site(config, out, browser=self.browser)
        site = CrawlStore(out).read_json(SITE)
        late = [e for e in site if e["url"].endswith("/late.html")]
        self.assertTrue(late and late[0]["status"] != "crawled", site)
        self.assertIn("outside allowed_domains", json.dumps(late[0]), late)
        self.assertFalse([e for e in site if "latepartner" in e["url"]], site)
        self.assertFalse([a for a in Handler.asked if a[0] == "localhost"], Handler.asked)


class TestLeftAfterCrawl(BrowserCase):

    def crawl(self, path):
        config = {
            "app": "t", "start_url": self.base + path, "allowed_domains": ["127.0.0.1"],
            "limits": {"max_states_per_page": 2, "max_actions_per_state": 2, "max_depth": 0,
                       "max_minutes_per_page": 1, "action_timeout_ms": 5000},
            "inputs": {}, "capture_popups": False, "respect_robots_txt": False,
            "pages": [{"name": "page", "url": self.base + path, "reach": []}],
            "page_names": {"folders": False, "names": "code", "type_names": "code"},
        }
        return crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)[0]

    def test_a_page_that_is_on_another_site_when_its_crawl_ends_says_so_and_keeps_nothing_from_there(self):
        # GAP-62: the tab leaves after the crawl (here: just before its final address is checked).
        late_check = crawler.PageCrawl._check_left_site

        def after_the_redirect(crawl):
            crawl.page.goto(crawl.page.url.replace("127.0.0.1", "localhost").replace("help", "partner"))
            # What was captured from the other site's page.
            scan = json.loads(json.dumps(crawl.states[0]["_scan"]))
            scan["meta"]["url"] = crawl.page.url
            crawl._add_state(scan, 1, "late", [], screenshot=False)
            crawl._record({"from_state": crawl.states[0]["state_id"], "to_state": crawl.states[-1]["state_id"],
                           "action": {"kind": "click", "name": "late"}, "status": "ok", "reason": None, "effects": None})
            late_check(crawl)
        with mock.patch.object(crawler.PageCrawl, "_check_left_site", after_the_redirect):
            report = self.crawl("/help.html")
        self.assertEqual(report["left_site_note"], "left the site after its crawl: localhost", report)
        states = json.loads((self.tmp / "run" / "page" / "states.json").read_text(encoding="utf-8"))
        self.assertFalse([s for s in states if "localhost" in str(s.get("url"))], states)
        # The on-site state keeps its scan; the other site's state (n = 2) has none left.
        scans = sorted(p.name for p in (self.tmp / "run" / "page").rglob("*.scan.json"))
        self.assertIn("1.scan.json", scans)
        self.assertNotIn("2.scan.json", scans)
        # no transition names a state that is gone: the one into it reads as a link that left the site
        ids = {s["state_id"] for s in states}
        transitions = json.loads((self.tmp / "run" / "page" / "transitions.json").read_text(encoding="utf-8"))
        self.assertFalse([t for t in transitions if t.get("to_state") and t["to_state"] not in ids], transitions)
        late = [t for t in transitions if t.get("action", {}).get("name") == "late"]
        self.assertEqual([(t["to_state"], t["left_site"]) for t in late], [(None, "localhost")], transitions)

    def test_a_page_that_stays_on_the_site_has_no_such_note(self):
        self.assertNotIn("left_site_note", self.crawl("/help.html"))


class TestLanguages(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="words_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_a_config_naming_a_language_adds_that_languages_word_lists(self):
        (self.tmp / "crawl_words.de.json").write_text(json.dumps(
            {"//": "German", "count_words": ["Artikel"], "next_page": ["Weiter"]}), encoding="utf-8")
        config = {"languages": ["de-DE", "en"], "_config_dir": str(self.tmp), "words": {"count_words": ["Stueck"]}}
        self.assertEqual(set(page_names.language_files(config)), {"de"}, "English is the shipped lists")
        words = page_names.word_lists(config)
        english = page_names.word_lists()
        self.assertEqual(words["count_words"][:len(english["count_words"])], english["count_words"])
        self.assertIn("Artikel", words["count_words"])
        self.assertIn("Stueck", words["count_words"])
        self.assertIn("Weiter", words["next_page"])
        self.assertNotIn("Artikel", english["count_words"], "the shipped lists stay English")
        self.assertIn("Artikel", crawler.words_of(config)["count_words"], "every reader of a config's words")

    def test_the_language_words_are_kept_with_the_crawl_output(self):
        (self.tmp / "crawl_words.fr.json").write_text(json.dumps({"show_more": ["Voir plus"]}), encoding="utf-8")
        config = {"languages": ["fr"], "_config_dir": str(self.tmp)}
        out = self.tmp / "out"
        crawler.remember_words(out, config)
        self.assertIn("Voir plus", crawler.crawl_words(out)["show_more"])

    def test_a_language_without_word_lists_is_named(self):
        self.assertEqual(page_names.language_files({"languages": ["xq"], "_config_dir": str(self.tmp)}), {"xq": None})


if __name__ == "__main__":
    unittest.main()
