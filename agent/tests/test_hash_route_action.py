"""GAP-49: a button that moves to another '#' route is leaving the page when routes are pages."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crawler import act  # noqa: E402
from test_crawler_actions import ActionTestCase, scan  # noqa: E402


class HashRouteActionTests(ActionTestCase):
    ACTION = {"type": "click", "target": {"text": "Show second"}}

    def test_a_button_to_another_route_leaves_the_page_when_routes_are_pages(self):
        before = self.open("hash_button.html")
        _, t = act(self.page, before, self.ACTION, scan, routes=("/",))
        self.assertTrue(t["effects"]["left_page"])

    def test_without_routes_it_stays_a_state(self):
        before = self.open("hash_button.html")
        _, t = act(self.page, before, self.ACTION, scan)
        self.assertFalse(t["effects"]["left_page"])


if __name__ == "__main__":
    unittest.main()
