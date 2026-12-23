"""
Tests of writing a page's results after its crawl (NEW-98): each part has a
time limit and its seconds; a part that hangs is named in the log and the
page still finishes - unfinished when its results could not be written.

    python -m unittest discover -s agent\\tests -p "test_crawl_finish.py"
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_common  # noqa: E402
import crawl_page  # noqa: E402
import crawl_workers  # noqa: E402

LIMIT_S = 0.5


class FinishingAPage(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.release = threading.Event()        # lets the hanging parts end when the test is over
        self.addCleanup(self.release.set)
        self.lines = []
        patcher = mock.patch.object(crawl_common, "log", self.lines.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def crawl(self):
        config = {"app": "fixture", "start_url": "http://127.0.0.1:9/", "limits": {"finish_step_seconds": LIMIT_S}}
        crawl = crawl_page.PageCrawl(None, config, {"name": "entry"}, self.root / "fixture" / "entry")
        crawl.states = [{"n": 1, "state_id": "s1", "depth": 0}]
        return crawl

    def hang(self, *args, **kwargs):
        self.release.wait(30)

    def finish(self, crawl, error=None):
        started = time.monotonic()
        report = crawl._write(time.monotonic(), error)
        return report, time.monotonic() - started

    def test_every_part_is_timed(self):
        report, _ = self.finish(self.crawl())
        self.assertTrue(report["finished"])
        self.assertEqual({"write the states", "list the 'Load more' clicks", "check the data-value rules",
                          "hide secrets in the report", "write the report", "check and clean the scans"},
                         set(report["finish_timing_s"]))
        written = json.loads((self.root / "fixture" / "entry" / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertIn("finish_timing_s", written)
        self.assertEqual([], [line for line in self.lines if "not finished" in line])

    def test_a_hanging_scan_clean_up_is_named_and_the_page_finishes(self):
        with mock.patch.object(crawl_page, "clean_page_scans", self.hang):
            report, seconds = self.finish(self.crawl())
        self.assertLess(seconds, 10)
        self.assertTrue(report["finished"])         # the build cleans the scans itself
        self.assertTrue(any("check and clean the scans: not finished after" in line for line in self.lines),
                        self.lines)

    def test_a_hanging_report_write_leaves_the_page_unfinished(self):
        real = crawl_page.PageFiles.write

        def write(files, name, text):
            if name == crawl_page.REPORT:
                self.hang()
            return real(files, name, text)

        with mock.patch.object(crawl_page.PageFiles, "write", write):
            report, seconds = self.finish(self.crawl())
        self.assertLess(seconds, 10)
        self.assertFalse(report["finished"])      # a later round crawls it again
        self.assertIn("write the report", report["error"])
        self.assertTrue(any(line.strip().startswith("write the report: not finished") for line in self.lines))

    def test_hanging_secret_hiding_passes_nothing_unhidden_on(self):
        # Misuse: the report's own hiding of secrets hangs - nothing of the unhidden report goes on or is written.
        real = crawl_page.redact

        def redact(data):
            if isinstance(data, dict) and "page_signature" in data:
                self.hang()
            return real(data)

        crawl = self.crawl()
        crawl.transitions = [{"id": 1, "status": "link", "action": {"name": "Open"},
                              "effects": {"url": "http://127.0.0.1:9/next?token=hidden-value"}}]
        with mock.patch.object(crawl_page, "redact", redact):
            report, seconds = self.finish(crawl)
        self.assertLess(seconds, 10)
        self.assertEqual({"page", "label", "states", "transitions", "duration_s", "finished", "error", "finish_s"},
                         set(report))
        self.assertFalse(report["finished"])
        self.assertIn("hide secrets in the report", report["error"])
        self.assertFalse((self.root / "fixture" / "entry" / "crawl_report.json").exists())

    def test_hanging_states_write_does_not_report_finished(self):
        # Misuse: states.json not written in time - the report written says unfinished, so it is crawled again.
        with mock.patch.object(crawl_page.PageCrawl, "_write_states", lambda crawl: self.hang()):
            report, _ = self.finish(self.crawl())
        self.assertFalse(report["finished"])
        self.assertIn("write the states", report["error"])

    def test_a_partial_write_during_the_crawl_is_bounded_too(self):
        # Interaction: the partial writes during a long page (quiet) go through the same limits.
        with mock.patch.object(crawl_page, "clean_page_scans", self.hang):
            report, seconds = self.finish_quiet(self.crawl())
        self.assertLess(seconds, 10)
        self.assertEqual("unfinished (partial write)", report["error"])

    def finish_quiet(self, crawl):
        started = time.monotonic()
        report = crawl._write(time.monotonic(), "unfinished (partial write)", quiet=True)
        return report, time.monotonic() - started


class LimitedStep(unittest.TestCase):

    def test_value_error_and_slow_line(self):
        lines = []
        with mock.patch.object(crawl_common, "log", lines.append):
            self.assertEqual((3, True), crawl_common.limited_step("add", lambda a, b: a + b, 1, 2, limit_s=5))
            with self.assertRaises(ValueError):
                crawl_common.limited_step("fail", lambda: int("x"), limit_s=5)
            with mock.patch.object(crawl_common, "SLOW_STEP_S", 0.0):
                timing = {}
                crawl_common.limited_step("quick", lambda: None, limit_s=5, timing=timing)
        self.assertIn("quick", timing)
        self.assertTrue(any(line.strip().startswith("quick:") and "slow" in line for line in lines))

    def test_the_summary_line_names_slow_writing(self):
        self.assertTrue(crawl_workers.slow_finish({"finish_s": crawl_common.SLOW_STEP_S}))
        self.assertFalse(crawl_workers.slow_finish({"finish_s": 0.4}))
        self.assertFalse(crawl_workers.slow_finish({}))      # a file download's report has none


if __name__ == "__main__":
    unittest.main()
