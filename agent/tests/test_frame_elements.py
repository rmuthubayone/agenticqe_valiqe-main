"""
Elements inside frames and open shadow roots in element finding (GAP-06): the crawler records an element's frame
path ("iframe#a >>> iframe#b") and open-shadow elements (GAP-12/14); the pruner keeps a frame's element beside the
page's look-alike, the locator shows which frame an element is in and reads the frame's words as its place, and the
published selector goes through the frame path - also a selector the build makes from the element's role, name or
text (a data value's template, a table's row, a list's option) - searched inside the frame, not on the page.

Local pages only (a loopback server in this module).

    python -m unittest agent.tests.test_frame_elements
"""

import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
for _path in (_SRC, os.path.join(_SRC, "script_support"), os.path.dirname(__file__)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import dom_pruner  # noqa: E402
import locator_agent as la  # noqa: E402
import model_builder  # noqa: E402
import qe_common  # noqa: E402


def framed_pay(frame="iframe#card"):
    return {"key": "frame1:payButton", "tag": "button", "role": "button", "text": "Pay", "accessible_name": "Pay",
            "css_path": "html > body > button", "frame": frame, "frame_url": "http://127.0.0.1:1/card.html",
            "selectors": [{"selector": f'{frame} >>> role=button[name="Pay"s]', "kind": "role", "unique": True}]}


class Pruning(unittest.TestCase):

    def test_a_frames_element_is_kept_beside_the_pages_look_alike(self):
        # Before: both had the signature (button, "Pay", "html > body > button") and the frame's was dropped.
        page = {"key": "payButton", "tag": "button", "role": "button", "text": "Pay", "accessible_name": "Pay",
                "css_path": "html > body > button", "selectors": []}
        unique, duplicates = dom_pruner.deduplicate([page, framed_pay()])
        self.assertEqual([e["key"] for e in unique], ["payButton", "frame1:payButton"])
        self.assertEqual(duplicates, [])

    def test_an_open_shadow_element_is_marked(self):
        raw = {"key": "searchButton", "element": {"tag": "button", "text": "Search", "inShadowDom": True,
                                                  "selectors": [{"selector": "button.go", "kind": "class"}]}}
        self.assertTrue(dom_pruner.normalize_element(raw).get("shadow"))
        self.assertNotIn("shadow", dom_pruner.normalize_element({"key": "a", "tag": "a"}))


class Finding(unittest.TestCase):

    def test_the_model_is_told_which_frame_an_element_is_in(self):
        evidence = la.build_element_evidence(framed_pay())
        self.assertEqual(evidence["frame"], "iframe#card (/card.html)")
        self.assertNotIn("frame", la.build_element_evidence({"key": "a", "tag": "a", "text": "A"}))

    def test_the_frames_words_are_the_elements_place(self):
        row = {**framed_pay(), "selectors": [{"selector": "xpath=//tr[td='Ann']", "kind": "anchored"}]}
        self.assertTrue({"card", "frame"} <= la.place_tokens(row), "a selector built without the frame still has it")
        self.assertFalse(qe_common.frame_tokens({"key": "a"}), "on the page: no frame words")


class Publishing(unittest.TestCase):

    def test_a_selector_built_for_the_element_goes_through_its_frame(self):
        self.assertEqual(qe_common.framed(framed_pay(), "text=Ann"), "iframe#card >>> text=Ann")
        self.assertEqual(qe_common.framed(framed_pay(), "iframe#card >>> #a"), "iframe#card >>> #a", "once")
        self.assertEqual(qe_common.framed({"key": "a"}, "#a"), "#a", "on the page: as it is")
        self.assertEqual(qe_common.scoped_in("css=dialog", "iframe#a >>> iframe#b >>> text=X"),
                         "iframe#a >>> iframe#b >>> css=dialog >> text=X")
        self.assertEqual(qe_common.scoped_in("css=dialog", "text=X"), "css=dialog >> text=X")

    def test_a_data_values_template_keeps_the_frame_path(self):
        # Before: role=button[name="${product}"s] - searched on the page, where the frame's button is not.
        step = {"element": framed_pay(), "data_value": "Pay", "status": "MATCH"}
        self.assertEqual(model_builder.data_template([step], "${product}"),
                         'iframe#card >>> role=button[name="${product}"s]')

    def test_a_row_or_option_built_without_the_frame_gets_it(self):
        row = {**framed_pay(), "selectors": [{"selector": "xpath=//tr[td='Ann']", "kind": "anchored", "unique": True}]}
        row.pop("selector", None)
        self.assertEqual(model_builder.get_dom_selector(row), "iframe#card >>> xpath=//tr[td='Ann']")
        self.assertEqual(list(model_builder.usable_selectors(row)), ["iframe#card >>> xpath=//tr[td='Ann']"])
        control = {**framed_pay(), "key": "sizeList", "text": "Small Large"}
        option = la.option_element({"description": 'Click "Large"', "action": "Click", "action_type": "CLICK",
                                    "data_value": "Large"}, control)
        self.assertEqual(option["frame"], "iframe#card", "the option is in its list's frame")


# ============================================================
# A real page: a frame, a look-alike outside it, an open shadow root
# ============================================================

PAGES = {
    "/pay.html": "<html><body><h1>Checkout</h1><button onclick=\"this.textContent='Paid outside'\">Pay</button>"
                 "<iframe id='card' src='/card.html' style='width:400px;height:200px'></iframe>"
                 "<open-box></open-box><p id=out></p><script>customElements.define('open-box', class extends "
                 "HTMLElement { constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML = "
                 "\"<button class='go' onclick=\\\"document.getElementById('out').textContent='Searched'\\\">Search"
                 "</button>\"; } });</script></body></html>",
    "/card.html": "<html><body><button onclick=\"this.textContent='Paid'\">Pay</button></body></html>",
}


class Handler(BaseHTTPRequestHandler):

    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0])
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "").encode("utf-8"))

    def log_message(self, *args):
        pass


def _playwright():
    import importlib.util
    return importlib.util.find_spec("playwright") is not None


@unittest.skipUnless(_playwright(), "needs Playwright for Python")
class LivePage(unittest.TestCase):

    def test_found_inside_the_frame_and_the_shadow_root_and_acted_on_there(self):
        from playwright.sync_api import sync_playwright

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                self.find_and_act(browser, server)
            finally:
                browser.close()

    def find_and_act(self, browser, server):
        import crawler
        from page_scanner import scan_page
        from test_unit_locator_agent import FakeClient
        from web_common import split_frames

        tab = browser.new_page()
        tab.goto(f"http://127.0.0.1:{server.server_address[1]}/pay.html")
        tab.wait_for_timeout(300)

        def scan(target):
            return scan_page(target, app="t", page_name="t", build="crawler")

        pruned, _ = dom_pruner.clean_scan(crawler.add_frame_scans(tab, scan(tab), scan), "scan.json")
        elements = [{**element, "scans": [1]} for element in pruned["elements"]]
        framed = [e for e in elements if e.get("frame")]
        self.assertEqual([e["text"] for e in framed], ["Pay"], "the frame's Pay is kept beside the page's")
        self.assertTrue(any(e.get("shadow") and e["text"] == "Search" for e in elements))

        for description, frame in (("Click the Pay button in the card frame", "iframe#card"),
                                   ("Click the Search button", "")):
            steps = la.build_step_contexts({"steps": [{"step": 1, "action": "Click",
                                                       "description": description}]}, {})
            pool = la.prefilter_pool(steps[0], elements)
            wanted = next((e for e in pool if (e.get("frame") or "") == frame), None)
            self.assertIsNotNone(wanted, f"{description}: " + str([
                (e["key"], la.evaluate_action_evidence(steps[0], e)) for e in elements]))
            with mock.patch("builtins.print"):
                result = la.locate_steps(FakeClient([{"selected_key": wanted["key"], "reason": "named"}] * 3),
                                         steps, elements)[0]
            self.assertEqual(result["status"], "MATCH", description)
            ops, _ = model_builder.keyword_ops("CLICK", [result], [], locators := model_builder.Locators(), [])
            selector = dict(locators.rows())[ops[-1]["args"][0]["loc"]]
            self.assertEqual(selector.startswith(frame + " >>> "), bool(frame), selector)
            frames, inner = split_frames(selector)
            scope = tab
            for hop in frames:
                scope = scope.frame_locator(hop)
            scope.locator(inner.replace(" >> visible=true", "")).click()
        self.assertEqual(tab.frame_locator("iframe#card").locator("button").inner_text(), "Paid")
        self.assertEqual(tab.locator("h1 + button").inner_text(), "Pay", "the page's own Pay was not clicked")
        self.assertEqual(tab.locator("#out").inner_text(), "Searched", "found through the open shadow root")


if __name__ == "__main__":
    unittest.main()
