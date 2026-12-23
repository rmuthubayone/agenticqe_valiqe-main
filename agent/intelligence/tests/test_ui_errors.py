"""A failed call after an application or environment change is shown, not lost (BUG-86): source-text checks, as the
screen has no browser flow here."""
import re
import unittest
from pathlib import Path

APP = (Path(__file__).resolve().parents[1] / "ui" / "js" / "app.js").read_text(encoding="utf-8")


class FailedCallsAreShown(unittest.TestCase):
    def test_every_context_reload_followed_by_a_route_catches_its_failure(self):
        calls = re.findall(r"loadContext\(\)\.then\(\(\) => route\([^)]*\)\)([^;\n]*)", APP)
        self.assertGreaterEqual(len(calls), 4)
        for rest in calls:
            self.assertTrue(rest.lstrip().startswith((".catch(", ".finally(")), rest)
        self.assertEqual(len(re.findall(r"route\([^)]*\)\)\.catch\(failed\)", APP)), 3)

    def test_an_unhandled_rejection_shows_a_message(self):
        self.assertIn('addEventListener("unhandledrejection"', APP)
        self.assertIn('function failed(e) { toast(errorText(e), "bad")', APP)


if __name__ == "__main__":
    unittest.main()
