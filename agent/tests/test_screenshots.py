"""
Screenshots of a crawled state, a scanned tab, a recorded page and an
error (crawler.page_screenshot): the whole page unless the crawl config
says otherwise, the window when the whole page cannot be drawn; JPEG at
quality 70 unless the config says PNG. No browser: a stand-in page
records what it was asked.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_screenshots -v
"""

import json
import os
import sys
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402


class Page:
    """A stand-in page: the screenshot calls it got; full_page fails when told to."""

    def __init__(self, whole_fails=False):
        self.calls = []
        self.whole_fails = whole_fails

    def screenshot(self, **options):
        self.calls.append(options)
        if options.get("full_page") and self.whole_fails:
            raise RuntimeError("page too tall")
        return b"png"


class PageScreenshot(unittest.TestCase):

    def test_the_whole_page_by_default(self):
        page = Page()
        self.assertEqual(crawler.page_screenshot(page, {}, path="1.jpg", timeout=5000), b"png")
        self.assertEqual(page.calls, [{"full_page": True, "type": "jpeg", "quality": 70, "path": "1.jpg", "timeout": 5000}])

    def test_the_window_when_the_config_says_so(self):
        page = Page()
        crawler.page_screenshot(page, {"full_page_screenshots": False})
        self.assertEqual(page.calls, [{"type": "jpeg", "quality": 70}])

    def test_the_window_when_the_whole_page_cannot_be_drawn(self):
        page = Page(whole_fails=True)
        self.assertEqual(crawler.page_screenshot(page, None, timeout=100), b"png")
        self.assertEqual(page.calls, [{"full_page": True, "type": "jpeg", "quality": 70, "timeout": 100},
                                      {"type": "jpeg", "quality": 70, "timeout": 100}])

    def test_png_or_another_quality_when_the_config_says_so(self):
        page = Page()
        crawler.page_screenshot(page, {"screenshot_format": "png"})
        crawler.page_screenshot(page, {"screenshot_quality": 50})
        self.assertEqual(page.calls, [{"full_page": True}, {"full_page": True, "type": "jpeg", "quality": 50}])
        self.assertEqual((crawler.screenshot_suffix({}), crawler.screenshot_suffix({"screenshot_format": "png"})),
                         (".jpg", ".png"))
        self.assertEqual((crawler.image_suffix(b"\xff\xd8\xff\xe0"), crawler.image_suffix(b"\x89PNG")), (".jpg", ".png"))

    def test_a_scan_is_written_compact(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            crawler.write_scan_page(Path(tmp), {"meta": {"url": "https://x.test/"}, "elements": [{"key": "a"}]},
                                    "https://x.test/", "page", "x_page", screenshot=b"\xff\xd8\xff\xe0jpeg")
            text = (Path(tmp) / "scans" / "1.scan.json").read_text(encoding="utf-8")
            self.assertNotIn("\n", text)
            self.assertIn('"elements":[{"key":"a"}]', text)
            states = json.loads((Path(tmp) / "states.json").read_text(encoding="utf-8"))
            self.assertEqual(states[0]["screenshot"], "screenshots/1.jpg", "a JPEG screenshot is saved as .jpg")

    def test_the_default_is_in_the_crawl_defaults(self):
        defaults = json.loads((Path(_SRC).parent / "crawl_configs" / "defaults.json").read_text(encoding="utf-8"))
        self.assertIs(defaults["full_page_screenshots"], True)
        self.assertEqual((defaults["screenshot_format"], defaults["screenshot_quality"]), ("jpeg", 70))


if __name__ == "__main__":
    unittest.main()
