"""
Re-crawl of only what changed (ARC-21): a site crawl with recheck opens each page crawled before and scans it
only; a page whose fingerprint (its controls with their words, counted) is the earlier one keeps its results, a
changed one is crawled again (its earlier results go to its history), new pages are crawled, and a page that no
longer opens is reported gone. recheck.json lists them.

A small site written to a temp folder, served on 127.0.0.1 (port 0); nothing outside is opened.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_recheck -v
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


def control(key, role, tag, name, region="main"):
    return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": name, "text": name,
                                    "attributes": {}, "parent": {"tag": "form"}, "region": region,
                                    "cssPath": f"#{key}"}}


class TestFingerprint(unittest.TestCase):

    def page(self, *controls):
        return {"meta": {"url": "https://example.com/a"}, "elements": list(controls)}

    def test_a_renamed_or_added_control_of_a_kind_the_page_has_changes_it(self):
        base = self.page(control("s", "button", "button", "Save"), control("q", "textbox", "input", "Name"))
        renamed = self.page(control("s", "button", "button", "Submit"), control("q", "textbox", "input", "Name"))
        added = self.page(control("s", "button", "button", "Save"), control("q", "textbox", "input", "Name"),
                          control("c", "button", "button", "Save"))
        self.assertEqual(crawler.page_signature(base), crawler.page_signature(renamed))
        self.assertEqual(crawler.page_signature(base), crawler.page_signature(added), "the kinds alone: alike")
        fingerprint = crawler.page_fingerprint(base)
        self.assertNotEqual(fingerprint, crawler.page_fingerprint(renamed))
        self.assertNotEqual(fingerprint, crawler.page_fingerprint(added))

    def test_prices_counts_shared_regions_and_changing_elements_do_not(self):
        base = self.page(control("s", "button", "button", "Cart (2)"), control("n", "link", "a", "Home", "navigation"))
        other = self.page(control("s", "button", "button", "Cart (5)"), control("n", "link", "a", "Shop", "navigation"))
        self.assertEqual(crawler.page_fingerprint(base), crawler.page_fingerprint(other))
        ad = control("ad", "button", "button", "Today's offer")
        volatile = frozenset({crawler.structural_signature(ad)})
        self.assertNotEqual(crawler.page_fingerprint(self.page(ad)), crawler.page_fingerprint(self.page()))
        self.assertEqual(crawler.page_fingerprint(self.page(ad), volatile), crawler.page_fingerprint(self.page()))


PAGE = """<!doctype html><html><head><title>{title}</title></head><body><main><h1>{title}</h1>
{body}</main></body></html>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class TestRecheckInBrowser(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.root = Path(tempfile.mkdtemp(prefix="recheck_site_"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(cls.root)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="recheck_out_")) / "crawl"
        self.addCleanup(shutil.rmtree, self.out.parent, True)

    def write(self, name, title, body):
        (self.root / name).write_text(PAGE.format(title=title, body=body), encoding="utf-8")

    def config(self):
        return {"app": "fixture", "start_url": f"{self.base}/index.html", "allowed_domains": ["127.0.0.1"],
                "pacing": {"enabled": False}, "own_test_environment": True,
                "limits": {"max_states_per_page": 3, "max_actions_per_state": 4, "max_depth": 1,
                           "max_minutes_per_page": 2, "action_timeout_ms": 3000},
                "page_names": {"folders": False, "names": "code", "type_names": "code"},
                "site": {"max_pages": 10, "max_pages_per_template": 10, "use_sitemap": False,
                         "page_types": {"enabled": False}, "retry_failed": False, "scan_popups": False}}

    def test_only_changed_and_new_pages_are_crawled_again(self):
        self.write("index.html", "Start", '<a href="a.html">A</a> <a href="b.html">B</a> <a href="c.html">C</a>')
        self.write("a.html", "Alpha", '<form><input aria-label="Name"><button type="button">Save</button></form>')
        self.write("b.html", "Beta", '<form><input aria-label="City"><button type="button">Find</button></form>')
        self.write("c.html", "Gamma", '<form><button type="button">Open</button></form>')
        crawler.crawl_site(self.config(), self.out, browser=self.browser)
        folders = {e["url"].rsplit("/", 1)[1]: e["folder"] for e in json.loads(
            (self.out / "site.json").read_text(encoding="utf-8")) if e.get("folder")}
        before = {page: (self.out / folder / "crawl_report.json").stat().st_mtime_ns for page, folder in folders.items()}

        # b renamed a control of a kind it had; c no longer opens; d is new; index and a are as they were.
        self.write("b.html", "Beta", '<form><input aria-label="Town"><button type="button">Find</button></form>')
        (self.root / "c.html").unlink()
        self.write("index.html", "Start", '<a href="a.html">A</a> <a href="b.html">B</a> <a href="c.html">C</a> '
                                          '<a href="d.html">D</a>')
        self.write("d.html", "Delta", '<form><button type="button">Go</button></form>')
        crawler.crawl_site(self.config(), self.out, browser=self.browser, recheck=True)

        recheck = json.loads((self.out / crawler.RECHECK_FILE).read_text(encoding="utf-8"))
        names = {key: sorted(row["url"].rsplit("/", 1)[1] for row in recheck[key])
                 for key in ("changed", "unchanged", "new", "gone")}
        self.assertEqual(names["changed"], ["b.html"])
        # The start page only links to one more page: unchanged, and the new page is found by its links.
        self.assertEqual(names["unchanged"], ["a.html", "index.html"])
        self.assertEqual(names["new"], ["d.html"])
        self.assertEqual(names["gone"], ["c.html"])
        self.assertEqual((self.out / folders["a.html"] / "crawl_report.json").stat().st_mtime_ns, before["a.html"],
                         "an unchanged page keeps its results")
        self.assertNotEqual((self.out / folders["b.html"] / "crawl_report.json").stat().st_mtime_ns, before["b.html"])
        history = crawler.page_history(self.out / folders["b.html"])
        self.assertEqual(len(history), 1)
        self.assertIn("changed since the last crawl", history[0]["reason"])
        self.assertTrue((self.out / folders["c.html"] / "crawl_report.json").exists(), "a gone page keeps its results")
        self.assertFalse(crawler.recheck_folder(self.out / "x").parent.exists(), "no re-check scans left behind")


if __name__ == "__main__":
    unittest.main()
