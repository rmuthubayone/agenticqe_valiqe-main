"""An error the crawl goes on past is named once in the crawl log, and the behaviour stays."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402


class BrokenPage:
    url = "http://localhost/"
    context = mock.Mock()

    def locator(self, selector):
        raise ValueError("invalid selector syntax")

    def wait_for_timeout(self, ms):
        pass


class IgnoredErrorTests(unittest.TestCase):
    def setUp(self):
        crawler._SWALLOWED.clear()

    def test_a_broken_signed_in_check_is_still_not_signed_in_but_says_why_once(self):
        with crawl_patch.object(crawler, "log") as log:
            self.assertFalse(crawler.signed_in(BrokenPage(), {"selector": "[[bad"}, timeout_ms=600))
        lines = [c.args[0] for c in log.call_args_list]
        self.assertEqual(len(lines), 1)
        self.assertIn("ValueError", lines[0])
        self.assertIn("signed-in check", lines[0])

    def test_a_session_storage_read_that_fails_is_named(self):
        page = mock.Mock()
        page.evaluate.side_effect = RuntimeError("page closed")
        with crawl_patch.object(crawler, "log") as log:
            crawler.note_ignored("reading a page's session storage", RuntimeError("page closed"))
            crawler.note_ignored("reading a page's session storage", RuntimeError("again"))
        self.assertEqual(log.call_count, 1)


if __name__ == "__main__":
    unittest.main()
