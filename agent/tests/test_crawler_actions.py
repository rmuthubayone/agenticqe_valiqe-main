r"""
Tests for M2 of the crawler: one action -> settle -> rescan -> transition.

Runs a headless Chromium against small local pages
(agent/tests/fixtures/pages) served by a local HTTP server, so fetch,
navigation and form submits behave as on a real site. The page scan is
the project's own scanner (agent/src/page_scanner.py).

Run with:
    .venv\Scripts\python.exe -m unittest discover -s agent\tests -v
"""

import json
import os
import sys
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from crawler import ActivityWatch, act, calibrate_noise, element_selector, locator_for, settle, state_id  # noqa: E402
from page_scanner import scan_page  # noqa: E402

PAGES = os.path.join(os.path.dirname(__file__), "fixtures", "pages")


# ---------------------------------------------------------------
# Local server: the fixture pages plus /slow?ms=N (a delayed JSON reply)
# ---------------------------------------------------------------

class FixtureHandler(SimpleHTTPRequestHandler):

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/slow":
            time.sleep(int(parse_qs(url.query).get("ms", ["500"])[0]) / 1000)
            body = json.dumps(["Late Item One", "Late Item Two"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


def start_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(FixtureHandler, directory=PAGES))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def scan(page):
    return scan_page(page, app="fixture", page_name="fixture", build="test")


class ActionTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        cls.server = start_server()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        self.page = self.context.new_page()

    def tearDown(self):
        self.context.close()

    def open(self, name):
        self.page.goto(f"{self.base}/{name}", wait_until="load")
        with ActivityWatch(self.page) as watch:
            settle(self.page, watch)
        return scan(self.page)

    def key_of(self, scanned, name):
        for entry in scanned["elements"]:
            element = entry["element"]
            if (element.get("accessibleName") or element.get("text") or "").strip() == name:
                return entry["key"]
        self.fail(f"no element named {name!r} in the scan")

    def element(self, scanned, name):
        key = self.key_of(scanned, name)
        return next(entry for entry in scanned["elements"] if entry["key"] == key)


# ---------------------------------------------------------------
# Transitions
# ---------------------------------------------------------------

class TestAct(ActionTestCase):

    def test_dialog_opens_new_state(self):
        before = self.open("dialog.html")

        after, t = act(self.page, before, {"type": "click", "target": {"role": "button", "name": "Open settings"}}, scan)

        self.assertEqual(t["status"], "ok")
        self.assertTrue(t["effects"]["dialog_opened"])
        self.assertIn(self.key_of(after, "Close settings"), t["effects"]["added"])
        self.assertNotEqual(t["from_state"], t["to_state"])
        self.assertFalse(t["effects"]["url_changed"])

    def test_dialog_close_returns_to_first_state(self):
        before = self.open("dialog.html")
        opened, t1 = act(self.page, before, {"type": "click", "target": {"text": "Open settings"}}, scan)

        _, t2 = act(self.page, opened, {"type": "click", "target": {"text": "Close settings"}}, scan)

        self.assertTrue(t2["effects"]["dialog_closed"])
        self.assertEqual(t2["to_state"], t1["from_state"])

    def test_button_that_does_nothing_is_no_change(self):
        before = self.open("dialog.html")

        _, t = act(self.page, before, {"type": "click", "target": {"text": "Do nothing"}}, scan)

        self.assertEqual(t["status"], "no_change")
        self.assertEqual(t["from_state"], t["to_state"])
        self.assertEqual(t["effects"]["added"], [])
        self.assertEqual(t["effects"]["removed"], [])

    def test_class_only_change_is_restyled_same_state(self):
        before = self.open("dialog.html")

        _, t = act(self.page, before, {"type": "click", "target": {"text": "Highlight"}}, scan)

        self.assertEqual(t["status"], "restyled")
        self.assertIn(self.key_of(before, "Open settings"), t["effects"]["restyled"])
        self.assertEqual(t["from_state"], t["to_state"])

    def test_resort_reports_items_in_and_out(self):
        before = self.open("list.html")

        after, t = act(self.page, before, {"type": "click", "target": {"text": "Sort Z-A"}}, scan)

        self.assertEqual(t["status"], "ok")
        self.assertIn(self.key_of(before, "Alpha Item"), t["effects"]["removed"])
        self.assertIn(self.key_of(after, "Foxtrot Item"), t["effects"]["added"])
        self.assertFalse(t["effects"]["url_changed"])

    def test_link_navigation_leaves_the_page(self):
        before = self.open("nav.html")

        after, t = act(self.page, before, {"type": "click", "target": {"text": "Go to second page"}}, scan)

        self.assertEqual(t["status"], "ok")
        self.assertTrue(t["effects"]["navigated"])
        self.assertTrue(t["effects"]["url_changed"])
        self.assertTrue(t["effects"]["left_page"])
        self.assertTrue(t["settle"]["loaded"])
        self.assertEqual(after["meta"]["title"], "Second")

    def test_form_submit_with_input_value(self):
        before = self.open("nav.html")
        _, fill = act(self.page, before, {"type": "fill", "target": {"css": "#q"}, "value": "${search}"}, scan,
                      inputs={"search": "gadgets"})

        _, t = act(self.page, before, {"type": "press", "target": {"css": "#q"}, "key": "Enter"}, scan)

        self.assertEqual(fill["action"]["value"], "gadgets")
        self.assertTrue(t["effects"]["navigated"])
        self.assertIn("q=gadgets", self.page.url)

    def test_slow_network_reply_is_waited_for(self):
        before = self.open("slow.html")

        after, t = act(self.page, before, {"type": "click", "target": {"text": "Load more"}}, scan)

        self.assertEqual(t["status"], "ok")
        self.assertTrue(t["settle"]["network_idle"])
        self.assertIn(self.key_of(after, "Late Item One"), t["effects"]["added"])
        self.assertGreaterEqual(t["settle"]["waited_ms"], 1000)

    def test_fill_changes_the_page(self):
        before = self.open("form.html")

        after, t = act(self.page, before, {"type": "fill", "target": {"css": "#name"}, "value": "Ada"}, scan)

        self.assertEqual(t["status"], "ok")
        self.assertIn(self.key_of(after, "Greet Ada"), t["effects"]["added"])

    def test_select_and_check(self):
        before = self.open("form.html")

        _, select = act(self.page, before, {"type": "select", "target": {"css": "#size"}, "value": "8"}, scan)
        _, check = act(self.page, before, {"type": "check", "target": {"css": "#news"}}, scan)

        self.assertEqual(self.page.locator("#size").input_value(), "8")
        self.assertTrue(self.page.locator("#news").is_checked())
        self.assertIn(select["status"], ("ok", "no_change"))
        self.assertIn(check["status"], ("ok", "no_change"))

    def test_scanned_element_as_target(self):
        before = self.open("dialog.html")
        target = self.element(before, "Open settings")

        _, t = act(self.page, before, {"type": "click", "target": {"element": target}}, scan)

        self.assertTrue(t["effects"]["dialog_opened"])
        self.assertEqual(t["action"]["element_key"], target["key"])
        self.assertEqual(t["action"]["selector"], element_selector(target))

    def test_missing_target_fails_without_raising(self):
        before = self.open("dialog.html")

        after, t = act(self.page, before, {"type": "click", "target": {"css": "#does-not-exist"}}, scan,
                       options={"action_timeout_ms": 1000})

        self.assertIsNone(after)
        self.assertEqual(t["status"], "failed")
        self.assertTrue(t["reason"])
        self.assertIsNone(t["to_state"])


# ---------------------------------------------------------------
# Noise: things that change while nobody acts
# ---------------------------------------------------------------

class TestNoise(ActionTestCase):

    def test_ticker_and_blinking_class_still_settle(self):
        self.page.goto(f"{self.base}/noisy.html", wait_until="load")

        with ActivityWatch(self.page) as watch:
            result = settle(self.page, watch)

        self.assertTrue(result["quiet"])
        self.assertLess(result["waited_ms"], 5000)

    def test_noise_is_ignored_when_judging_an_action(self):
        before = self.open("noisy.html")
        noise = calibrate_noise(self.page, before, scan)

        _, nothing = act(self.page, before, {"type": "click", "target": {"text": "Do nothing"}}, scan, noise=noise)
        before_open = scan(self.page)
        _, opened = act(self.page, before_open, {"type": "click", "target": {"text": "Open help"}}, scan, noise=noise)

        self.assertIn(self.key_of(before, "Spring promo"), noise)
        self.assertEqual(nothing["status"], "no_change")
        self.assertEqual(opened["status"], "ok")
        self.assertTrue(opened["effects"]["dialog_opened"])

    def test_state_id_is_stable_on_a_noisy_page(self):
        first = self.open("noisy.html")
        self.page.wait_for_timeout(700)
        second = scan(self.page)

        self.assertEqual(state_id(first), state_id(second))

    def test_role_selector_with_an_apostrophe_in_its_name_pattern(self):
        # The scan's role selector form; Playwright misparses it after ">> nth=0".
        self.page.set_content("<a href='#a'>Shop Team Gadgets</a> <a href='#b'>Shop Team Gadgets</a> "
                              "<button>Size (7.5) / wide</button>")

        link = locator_for(self.page, {"css": "role=link[name=/Shop Team Gadgets/i]"})
        button = locator_for(self.page, {"css": r"role=button[name=/Size \(7\.5\) \/ wide/i]"})

        self.assertEqual(link.get_attribute("href"), "#a")
        self.assertEqual(button.count(), 1)


if __name__ == "__main__":
    unittest.main()
