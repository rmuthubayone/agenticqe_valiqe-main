"""
NEW-159: a grouped settings form shows an arrow on each group's title, and the arrow turns when the group opens.
The arrow was written in the stylesheet as a control character followed by "B8" (the backslash of \25B8 lost), so
no arrow showed. No portal CSS, script or page holds a control character.

Run (agent/intelligence/tests):
    python -m unittest test_ui_form_group_arrow -v
"""

import importlib.util
import re
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
PORTAL_FILES = [f for root in (UI, helpers.PLATFORM / "e2e") for f in root.rglob("*")
                if f.is_file() and f.suffix in (".css", ".js", ".html", ".mjs")]
_spec = importlib.util.spec_from_file_location("control_characters", helpers.PLATFORM.parent / "tests" / "control_characters.py")
control_characters = importlib.util.module_from_spec(_spec)         # the one rule, shared with the source check
_spec.loader.exec_module(control_characters)
CONTROL = control_characters.CONTROL
_pw = _browser = None


def setUpModule():
    global _pw, _browser
    if sync_playwright is not None:
        _pw = sync_playwright().start()
        _browser = _pw.chromium.launch()


def tearDownModule():
    if _browser:
        _browser.close()
    if _pw:
        _pw.stop()


class NoControlCharacters(unittest.TestCase):
    def test_no_portal_stylesheet_script_or_page_holds_a_control_character(self):
        self.assertGreater(len(PORTAL_FILES), 50, "the portal's files were found")
        found = control_characters.find(PORTAL_FILES)
        self.assertEqual(found, [], "a backslash escape lost its backslash (write \\25B8, not the control character)")

    def test_the_check_sees_the_old_text(self):
        self.assertTrue(CONTROL.search('summary::before{content:"' + chr(0x15) + 'B8"}'))
        self.assertIsNone(CONTROL.search('summary::before{content:"\\25B8"}\n\t'))


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class GroupedFormArrow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.p = Platform(cls.paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def test_a_group_shows_the_arrow_and_it_turns_on_open(self):
        context = _browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.goto(f"{self.base}#/admin/settings")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
            name = page.locator("#page details.form-group:not([open])").first.get_attribute("data-group")
            group = page.locator(f'#page details.form-group[data-group="{name}"]')
            summary = group.locator("> summary")
            expect(summary).to_be_visible()
            look = "(el) => { const s = getComputedStyle(el, '::before'); return [s.content, s.transform]; }"
            content, turned = summary.evaluate(look)
            self.assertEqual(content, '"\u25b8"', "the arrow, not a control character and B8")
            self.assertEqual(turned, "none")
            summary.click()
            expect(group).to_have_attribute("open", "")
            page.wait_for_function("(el) => getComputedStyle(el, '::before').transform.includes(', 1, -1, ')", arg=summary.element_handle())
            _, turned = summary.evaluate(look)
            numbers = [float(n) for n in turned[len("matrix("):-1].split(",")]
            self.assertTrue(turned.startswith("matrix(") and len(numbers) == 6, turned)
            # a quarter turn is matrix(0, 1, -1, 0, 0, 0); the browser may leave a tiny rounding error in the zeros
            for got, want in zip(numbers, (0, 1, -1, 0, 0, 0)):
                self.assertAlmostEqual(got, want, places=5, msg=f"turned a quarter: {turned}")
            self.assertEqual(errors, [])
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
