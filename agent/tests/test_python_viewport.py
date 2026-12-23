"""
The Python Playwright runtime's page size (script_support/web_common.py viewport_of, launch_args): the same rule as
settings.ts viewport() / launchArgs() - VIEWPORT "maximized" (Chromium: the page is the window; headless a
MAXIMIZED_SIZE window; other browsers MAXIMIZED_SIZE), a size, or none (1366 x 768).
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SUPPORT = Path(__file__).resolve().parent.parent / "src" / "script_support"
if str(_SUPPORT) not in sys.path:
    sys.path.insert(0, str(_SUPPORT))

import web_common as w  # noqa: E402


def with_settings(settings, headed=False):
    env = {w.BROWSER_ENV: "headed" if headed else "headless"}
    return mock.patch.multiple(w, framework_settings=lambda: settings), mock.patch.dict(os.environ, env)


class PythonViewport(unittest.TestCase):

    def check(self, settings, browser, size, args, headed=False):
        a, b = with_settings(settings, headed)
        with a, b:
            self.assertEqual(w.viewport_of(browser), size)
            self.assertEqual(w.launch_args(browser), args)

    def test_none_is_the_default_size(self):
        self.check({}, "chromium", {"width": 1366, "height": 768}, [])

    def test_a_size_is_used(self):
        self.check({"VIEWPORT": {"width": 1000, "height": 700}}, "firefox", {"width": 1000, "height": 700}, [])

    def test_a_broken_size_falls_back(self):
        self.check({"VIEWPORT": {"width": 0, "height": "x"}}, "chromium", {"width": 1366, "height": 768}, [])

    def test_maximized_headless_chromium_is_the_window(self):
        self.check({"VIEWPORT": "Maximized", "MAXIMIZED_SIZE": {"width": 1600, "height": 900}}, "chromium", None,
                   ["--window-size=1600,900"])
        self.check({"VIEWPORT": "maximized"}, "chromium", None, ["--window-size=1920,1080"])

    def test_maximized_headed_chromium_starts_maximized(self):
        self.check({"VIEWPORT": "maximized"}, "chromium", None, ["--start-maximized"], headed=True)

    def test_maximized_other_browsers_use_the_maximized_size(self):
        self.check({"VIEWPORT": "maximized", "MAXIMIZED_SIZE": {"width": 1600, "height": 900}}, "webkit",
                   {"width": 1600, "height": 900}, [])
        self.check({"VIEWPORT": "maximized"}, "firefox", {"width": 1920, "height": 1080}, [])

    def test_the_session_uses_the_resolver(self):
        text = (_SUPPORT / "playwright_support.py").read_text(encoding="utf-8")
        self.assertIn("viewport_of(name_of_browser)", text)
        self.assertIn("launch_args(name_of_browser)", text)
        self.assertNotIn("VIEWPORT", text.replace("viewport_of", ""))

    def test_no_second_default_is_exported(self):
        for name in ("ts/webCommon.ts", "js/webCommon.js"):
            self.assertNotIn("VIEWPORT", (_SUPPORT / name).read_text(encoding="utf-8"), name)
        self.assertFalse(hasattr(w, "VIEWPORT"))


class LoopbackBrowser(unittest.TestCase):

    def test_maximized_headless_page_is_the_window(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright is not installed")
        a, b = with_settings({"VIEWPORT": "maximized", "MAXIMIZED_SIZE": {"width": 1280, "height": 720}})
        with a, b, sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True, args=w.launch_args("chromium"))
            except Exception as error:
                self.skipTest(f"no browser: {error}")
            size = w.viewport_of("chromium")
            context = browser.new_context(**({"viewport": size} if size else {"no_viewport": True}))
            page = context.new_page()
            page.set_content("<p>x</p>")
            self.assertEqual(page.evaluate("[innerWidth, innerHeight]")[0], 1280)
            browser.close()


if __name__ == "__main__":
    unittest.main()
