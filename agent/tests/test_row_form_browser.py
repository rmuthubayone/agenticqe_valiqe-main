"""
NEW-261 (5): the row form of a record's locator (the framework maps' "row" pick: {row}:has(:text-is({label}))
:not(:has({row} :text-is({label}))), NEW-251) finds the right row in a real page: the inner row of a nested table
(never the outer row that holds the label through the nested table) and the row of a flat table. Chromium on a
loopback page; skipped when Playwright or its browser is not installed.

    python -m unittest agent.tests.test_row_form_browser
"""

import http.server
import sys
import threading
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
for _path in (str(_TESTS.parent / "src"), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import dated_values  # noqa: E402
import test_record_values as base  # noqa: E402

FLAT = ('<table><tbody><tr><td><a data-testid="record-link-5100000001">5100000001</a></td><td>Savings</td></tr>'
        '<tr><td><a data-testid="record-link-5200000002">5200000002</a></td><td>Checking</td></tr></tbody></table>')


class Pages(http.server.BaseHTTPRequestHandler):
    BODIES = {"/nested": "<html><body>" + base.ANestedRowIsNeverTheOuterRow.PAGE + "</body></html>",
              "/flat": "<html><body>" + FLAT + "</body></html>"}

    def do_GET(self):
        body = self.BODIES.get(self.path, "").encode("utf-8")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TheRowFormInARealPage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright is not installed")
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)       # loopback, a free port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as error:
            cls.server.shutdown()
            cls.playwright.stop()
            raise unittest.SkipTest(f"no browser: {error}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def numbers(self, path, selector):
        page = self.browser.new_page()
        try:
            page.goto(f"http://127.0.0.1:{self.server.server_address[1]}{path}")
            return page.locator(selector).all_inner_texts()
        finally:
            page.close()

    def test_the_inner_row_of_a_nested_table_and_the_outer_row_each_find_their_own_record(self):
        elements = base.ANestedRowIsNeverTheOuterRow().elements()
        for at, expected in ((0, "5100000001"), (1, "5200000002")):
            selector = dated_values.valueless_element(elements[at], [expected], elements)["selectors"][0]["selector"]
            self.assertEqual(self.numbers("/nested", selector), [expected], selector)

    def test_the_form_without_the_innermost_rule_finds_the_outer_row_for_the_inner_record(self):
        old = 'tr:has(:text-is("Checking")) >> [data-testid^="record-link-"] >> nth=0'
        self.assertEqual(self.numbers("/nested", old), ["5100000001"])

    def test_a_flat_table_row_is_found_by_its_label(self):
        page = base.labelled_rows([("5100000001", "Savings"), ("5200000002", "Checking")])
        selector = dated_values.valueless_element(page[2], ["5200000002"], page)["selectors"][0]["selector"]
        self.assertIn(":not(:has(", selector)                  # the maps' row form is what is run
        self.assertEqual(self.numbers("/flat", selector), ["5200000002"], selector)


if __name__ == "__main__":
    unittest.main()
