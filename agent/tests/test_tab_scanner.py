"""
Tab scanner (agent/src/tab_scanner.py): a tab open in a browser with a
debugging port is listed and scanned as it is - its state is not reloaded
and the browser stays open.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_tab_scanner -v
"""

import json
import re
import os
import sys
import tempfile
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import tab_scanner  # noqa: E402

PORT = 9339
PAGE = """<!doctype html><html><head><title>Checkout</title></head><body>
<h1>Checkout</h1><p>Order Number <span>2500022733</span></p><button id="pay" onclick="document.getElementById('card').hidden = false">Pay by card</button>
<form id="card" hidden><label>Card number <input name="card"></label><button>Place order</button></form>
<iframe title="Iframe for security code" src="{provider}/field.html" width="300" height="60"></iframe>
</body></html>"""
FIELD = """<!doctype html><html><body><label>Security code <input aria-label="Security code" name="cvc"></label></body></html>"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(tab_scanner.browser_path(), "no Chrome or Edge on this machine")
class TestTabScanner(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        root = Path(cls.folder.name)
        (root / "site").mkdir()
        (root / "provider").mkdir()
        (root / "provider" / "field.html").write_text(FIELD, encoding="utf-8")
        # Another origin (another port): the payment provider's card field.
        cls.provider = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(root / "provider")))
        threading.Thread(target=cls.provider.serve_forever, daemon=True).start()
        cls.provider_url = f"http://127.0.0.1:{cls.provider.server_address[1]}"
        (root / "site" / "checkout.html").write_text(PAGE.replace("{provider}", cls.provider_url), encoding="utf-8")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(root / "site")))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/checkout.html"
        cls.browser = tab_scanner.open_browser(root / "profile", PORT, cls.url, headless=True)
        deadline = time.time() + 30
        while time.time() < deadline and not any(t["title"] == "Checkout" for t in tab_scanner.list_tabs(PORT) or []):
            time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        import subprocess
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(cls.browser["pid"]), "/T", "/F"], capture_output=True)
        else:
            os.kill(cls.browser["pid"], 9)
        cls.server.shutdown()
        cls.provider.shutdown()
        time.sleep(1)
        cls.folder.cleanup()

    def test_a_tab_is_scanned_as_it_is_and_the_browser_stays_open(self):
        from playwright.sync_api import sync_playwright
        tab = next(t for t in tab_scanner.list_tabs(PORT) if t["url"] == self.url)
        self.assertEqual(tab["title"], "Checkout")

        # A person opens the card form: a state no address reaches.
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(tab_scanner.endpoint(PORT), timeout=30000)
            page = tab_scanner.find_tab(browser, tab["id"])
            page.click("#pay")
            page.fill("input[name=card]", "4111")
            browser.close()

        out = Path(self.folder.name) / "scan" / "page"
        report = tab_scanner.scan_tab(tab["id"], out, PORT, app="shop")
        self.assertEqual((report["entry_url"], report["source"], report["finished"]), (self.url, "tab", True))
        scan = json.loads((out / "scans" / "1.scan.json").read_text(encoding="utf-8"))
        names = {(e["element"].get("accessibleName") or e["element"].get("text") or "") for e in scan["elements"]}
        self.assertIn("Place order", names, "the opened form is in the scan")
        self.assertTrue((out / "screenshots" / "1.jpg").exists())

        # Not reloaded, still open: the typed value is still there.
        self.assertTrue(tab_scanner.list_tabs(PORT), "the browser is still open")
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(tab_scanner.endpoint(PORT), timeout=30000)
            page = tab_scanner.find_tab(browser, tab["id"])
            self.assertEqual(page.input_value("input[name=card]"), "4111")
            browser.close()

    def test_another_sites_frame_is_scanned_only_when_the_config_allows_it(self):
        tab = next(t for t in tab_scanner.list_tabs(PORT) if t["url"] == self.url)

        def frame_elements(config, folder):
            out = Path(self.folder.name) / folder / "page"
            tab_scanner.scan_tab(tab["id"], out, PORT, app="shop", config=config)
            scan = json.loads((out / "scans" / "1.scan.json").read_text(encoding="utf-8"))
            return [e for e in scan["elements"] if e["element"].get("frame")], scan["meta"].get("frames") or []

        elements, frames = frame_elements({}, "plain")
        self.assertEqual((elements, frames), ([], []), "another site's frame stays out by default")

        allow = {"frame_allow_patterns": ["^" + re.escape(self.provider_url) + "/"]}
        elements, frames = frame_elements(allow, "allowed")
        code = next(e for e in elements if e["element"].get("accessibleName") == "Security code")
        self.assertTrue(code["key"].startswith("frame1:"))
        self.assertEqual(code["element"]["frame"], frames[0]["selector"])
        self.assertIn("Iframe for security code", code["element"]["frame"], "found through its iframe")
        self.assertEqual(code["element"]["frameUrl"], self.provider_url + "/field.html")

    def test_plain_text_is_in_the_scan_as_a_crawl_adds_it(self):
        tab = next(t for t in tab_scanner.list_tabs(PORT) if t["url"] == self.url)
        out = Path(self.folder.name) / "text" / "page"
        tab_scanner.scan_tab(tab["id"], out, PORT, app="shop")
        scan = json.loads((out / "scans" / "1.scan.json").read_text(encoding="utf-8"))
        texts = {(e["element"].get("text") or "").strip() for e in scan["elements"] if e["element"].get("textPass")}
        self.assertIn("2500022733", texts, "the order number, plain text, is read by the text pass")

        tab_scanner.scan_tab(tab["id"], Path(self.folder.name) / "notext" / "page", PORT, app="shop",
                             config={"text_pass": False})
        scan = json.loads((Path(self.folder.name) / "notext" / "page" / "scans" / "1.scan.json").read_text(encoding="utf-8"))
        self.assertFalse([e for e in scan["elements"] if e["element"].get("textPass")], "text_pass false leaves it out")

    def test_a_closed_tab_is_named(self):
        with self.assertRaisesRegex(RuntimeError, "no open tab"):
            tab_scanner.scan_tab("NO-SUCH-TAB", Path(self.folder.name) / "x", PORT)

    def test_a_tab_scan_folder_carries_no_record_id(self):
        # NEW-173: the one rule a crawl's page folders follow (page_names.url_folder_name): a record's ID left out.
        self.assertEqual("items_history",
                         tab_scanner.page_name("https://x.test/items/3f2b8c1e-9a4d-4e7b-8c2f-1a2b3c4d5e6f/history?x=1"))
        self.assertEqual("orders", tab_scanner.page_name("https://x.test/orders/90011234"))
        self.assertEqual("home", tab_scanner.page_name("https://x.test/"))

    def test_no_browser_on_the_port(self):
        self.assertIsNone(tab_scanner.list_tabs(PORT + 1, timeout=0.5))


class TestSilentTab(unittest.TestCase):
    """A tab attached but sending no address (an earlier connection left it paused) is woken, then reconnected."""

    class Page:
        def __init__(self, url="", wakes=False):
            self._url, self.wakes, self.context = url, wakes, self

        @property
        def url(self):
            return self._url

        def new_cdp_session(self, page):          # the page is its own context and session here
            return self

        def send(self, method):
            if method == "Runtime.runIfWaitingForDebugger" and self.wakes:
                self._url = "https://shop.example.com/checkout"

        def detach(self):
            pass

    class Browser:
        def __init__(self, page):
            self.page, self.closed = page, False

        def close(self):
            self.closed = True

    def answer(self, first, second=None):
        connects = []

        def connect():
            connects.append(1)
            return self.Browser(second)
        browser = self.Browser(first)
        real, real_wait = tab_scanner.find_tab, tab_scanner.WAKE_WAIT_S
        tab_scanner.find_tab = lambda b, tab_id: b.page
        tab_scanner.WAKE_WAIT_S = 0.3
        try:
            return tab_scanner.answering(connect, browser, "T1", say=lambda text: None), browser, connects
        finally:
            tab_scanner.find_tab, tab_scanner.WAKE_WAIT_S = real, real_wait

    def test_a_tab_that_answers_is_used_as_it_is(self):
        page = self.Page("https://shop.example.com/")
        (browser, found), first, connects = self.answer(page)
        self.assertIs(found, page)
        self.assertEqual(connects, [])

    def test_a_paused_tab_is_told_to_run_on(self):
        page = self.Page(wakes=True)
        (browser, found), first, connects = self.answer(page)
        self.assertEqual((found.url, connects), ("https://shop.example.com/checkout", []))

    def test_still_silent_the_browser_is_connected_to_again(self):
        later = self.Page("https://shop.example.com/bag")
        (browser, found), first, connects = self.answer(self.Page(), later)
        self.assertIs(found, later)
        self.assertEqual(connects, [1])
        self.assertTrue(first.closed, "the first connection is closed (the browser stays open)")

    def test_a_tab_that_never_answers_says_to_reload_it(self):
        with self.assertRaisesRegex(RuntimeError, r"does not answer the debugging connection.*reload it \(F5\)"):
            self.answer(self.Page(), self.Page())


class TestStuckPages(unittest.TestCase):
    """A page or frame that stops answering is never waited on."""

    def test_a_frame_that_does_not_answer_is_left_out(self):
        import crawler
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import crawl_patch
        from unittest import mock

        class Silent:
            url = "https://pay.example/field.html"

            def wait_for_function(self, script, timeout):
                raise TimeoutError(f"Timeout {timeout}ms exceeded")

        scan, lines = {"elements": [], "meta": {}}, []
        with crawl_patch.object(crawler, "_same_site_frames", return_value=[(Silent(), "iframe[title='Pay']")]):
            crawler.add_frame_scans(None, scan, lambda frame: self.fail("a silent frame is not scanned"),
                                    progress=lines.append, ready_ms=50)

        self.assertEqual(scan["meta"]["frames_skipped"][0]["selector"], "iframe[title='Pay']")
        self.assertEqual(lines, ["frame 1 of 1: https://pay.example/field.html",
                                 "frame 1 of 1: no answer within 0 s - left out"])

    def test_a_scan_past_its_time_limit_stops_saying_where(self):
        from unittest import mock

        stopped = threading.Event()
        with mock.patch.object(tab_scanner.os, "_exit", side_effect=lambda code: stopped.set()) as exit_, \
                mock.patch("builtins.print") as said:
            timer = tab_scanner.watchdog(0.05, lambda: "frame 2 of 3: https://pay.example/")
            self.assertTrue(stopped.wait(5))
            timer.cancel()

        exit_.assert_called_once_with(tab_scanner.STOPPED)
        self.assertIn("last step: frame 2 of 3", said.call_args[0][0])
        self.assertIsNone(tab_scanner.watchdog(0, lambda: ""))


if __name__ == "__main__":
    unittest.main()
