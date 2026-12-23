r"""
NEW-157: Results has no separate list of every screenshot; a failed result shows its one failure screenshot (the run's
newest picture) beside the failure message, and a passed result shows none. Skipped when Playwright is not installed.
"""

import os
import time
import unittest

import helpers
from test_page_scans import make_repo
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright


def setUpModule():
    test_ui_flows.setUpModule()


def tearDownModule():
    test_ui_flows.tearDownModule()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class FailureScreenshot(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    def report(self, name, result, failure=None, pictures=()):
        results = self.paths.generated / name / "robot_results"
        robot = {"result": result, **({"failure": failure} if failure else {})}
        helpers.write(self.paths.generated / name / "run_report.json",
                      {"outputs": {"results": str(results)}, "robot": robot, "steps": []})
        helpers.write(results / "log.html", "<html>log</html>")
        (results / "shots").mkdir(parents=True, exist_ok=True)
        now = time.time()
        for i, pic in enumerate(pictures):
            (results / "shots" / pic).write_bytes(b"\x89PNG")
            os.utime(results / "shots" / pic, (now + i, now + i))

    def test_a_failed_result_shows_one_screenshot_beside_the_message_and_no_gallery(self):
        self.report("failing", "FAIL", {"step": 2, "at": "keyword", "keyword": "Click", "message": "no such button"},
                    ("old.png", "mid.png", "newest.png"))
        self.open("#/exec/results/failing")
        page = self.page
        expect(page.locator("[data-failure]")).to_contain_text("no such button")
        expect(page.locator("[data-failshot]")).to_have_count(1)
        expect(page.locator("[data-failure] [data-failshot] img")).to_have_attribute("src", "/api/results/failing/files/shots/newest.png")
        self.assertEqual(page.locator("[data-detail] img").count(), 1, "one picture, not every screenshot")
        self.assertNotIn("Screenshots (", page.locator("[data-detail]").inner_text())
        expect(page.locator("[data-detail]")).to_contain_text("Detailed log")        # the report links stay
        self.no_script_errors()

    def test_a_passed_result_shows_no_screenshot(self):
        self.report("passing", "PASS", None, ("a.png",))
        self.open("#/exec/results/passing")
        expect(page := self.page.locator("[data-detail]")).to_contain_text("passing")
        self.assertEqual(page.locator("img").count(), 0)
        self.no_script_errors()

    def test_the_screen_reads_the_failing_words_from_the_servers_one_list(self):
        # NEW-184/195: the screen counts as failed what /api/session's one list says (job_result.FAILED_RUNS)
        self.report("slow", "TIMEOUT", None, ("a.png",))
        self.open("#/exec/results/slow")
        ask = """(words) => Promise.all([import('/js/views/exec.js'), import('/js/failedwords.js'), fetch('/api/results/slow').then((r) => r.json())])
                   .then(([m, w, r]) => { if (words) w.setFailedResults(words); return m.isFailed(r); })"""
        self.assertTrue(self.page.evaluate(ask, None))
        self.assertFalse(self.page.evaluate(ask, ["FAIL"]), "TIMEOUT is no longer in the one list")


if __name__ == "__main__":
    unittest.main()
