r"""
NEW-156: a run of tests ends as Pass, Fail (with "n of m failed"), Error or Stopped, not Done; a build, crawl or scan
keeps Done / Failed. The mapping is one piece (qeip/job_result.py) read by every list, card and notice; a real browser
shows it in the job list, the job's page and the notice.
"""

import time
import unittest

import helpers
from test_page_scans import make_repo
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright
from qeip import job_result

NOTICE = "#jobNotices .jobnotice"


def setUpModule():
    test_ui_flows.setUpModule()


def tearDownModule():
    test_ui_flows.tearDownModule()


def job(kind="run", status="DONE", **summary):
    return {"kind": kind, "status": status, "summary": summary}


class Mapping(unittest.TestCase):
    def test_a_run_where_every_test_passed_is_pass(self):
        self.assertEqual(job_result.of(job(totals={"PASS": 3}))["word"], "Pass")

    def test_a_run_with_a_failed_test_is_fail_and_says_n_of_m(self):
        r = job_result.of(job(status="FAILED", totals={"PASS": 3, "FAIL": 2}))
        self.assertEqual((r["word"], r["detail"]), ("Fail", "2 of 5 failed"))

    def test_a_run_that_could_not_run_is_error(self):
        self.assertEqual(job_result.of(job(status="FAILED"))["word"], "Error")
        self.assertEqual(job_result.of(job(note="no results"))["word"], "Error")

    def test_a_stopped_run_is_stopped_and_a_running_or_queued_one_has_no_result(self):
        self.assertEqual(job_result.of(job(status="CANCELLED"))["word"], "Stopped")
        self.assertIsNone(job_result.of(job(status="RUNNING")))
        self.assertIsNone(job_result.of(job(status="QUEUED")))

    def test_a_scenario_run_reads_its_own_summary(self):
        self.assertEqual(job_result.of({"kind": "e2e", "status": "DONE", "summary": {"status": "PASS"}})["word"], "Pass")
        r = job_result.of({"kind": "e2e", "status": "DONE", "summary": {"status": "FAIL", "steps": 6, "failed_steps": 2}})
        self.assertEqual((r["word"], r["detail"]), ("Fail", "2 of 6 steps failed"))
        self.assertEqual(job_result.of({"kind": "e2e", "status": "DONE", "summary": {"status": "STOPPED"}})["word"], "Stopped")
        many = {"kind": "e2e", "status": "DONE", "summary": {"scenarios": [{"status": "PASS"}, {"status": "FAIL"}]}}
        self.assertEqual(job_result.of(many)["detail"], "1 of 2 failed")

    def test_other_kinds_keep_their_status(self):
        for kind in ("build", "crawl", "scan", "check"):
            self.assertIsNone(job_result.of(job(kind, totals={"FAIL": 1})))


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class InThePortal(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    def ended(self, kind, title, status, summary):
        store = self.p.store
        j = store.create_job(kind, app="demo", title=title, command=["x"], params={})
        store.update_job(j, status=status, started_at=time.time() - 5, ended_at=time.time(), exit_code=0, summary=summary)
        return j

    def test_a_passing_and_a_failing_run_say_pass_and_fail_and_a_build_still_says_done(self):
        good = self.ended("run", "Good run", "DONE", {"totals": {"PASS": 2}, "tests": []})
        bad = self.ended("run", "Bad run", "FAILED", {"totals": {"PASS": 1, "FAIL": 2}, "tests": []})
        built = self.ended("build", "A build", "DONE", {})
        self.open("#/cc/activity")
        page = self.page
        expect(page.locator("tr", has_text="Good run").locator(".st").first).to_have_text("Pass")
        expect(page.locator("tr", has_text="Bad run").locator(".st").first).to_have_text("Fail")
        expect(page.locator("tr", has_text="Bad run")).to_contain_text("2 of 3 failed")
        expect(page.locator("tr", has_text="A build").locator(".st").first).to_have_text("DONE")
        self.open(f"#/exec/runs/{bad}")
        expect(page.locator("#page [data-head] .st").first).to_have_text("Fail")
        self.open(f"#/exec/runs/{good}")
        expect(page.locator("#page [data-head] .st").first).to_have_text("Pass")
        self.no_script_errors()

    def test_the_notice_of_a_failing_run_says_it_failed(self):
        self.open("#/cc/activity")
        self.page.evaluate("""() => document.dispatchEvent(new CustomEvent('qeip:live-jobs', { detail: {
            moved: true, active: [], ended: [{ id: 'j-r', status: 'FAILED', kind: 'run', title: 'Nightly run', mine: true,
            result: { word: 'Fail', detail: '2 of 5 failed' } }] } }))""")
        expect(self.page.locator(NOTICE)).to_contain_text("Nightly run failed (2 of 5 failed)")
        self.no_script_errors()


if __name__ == "__main__":
    unittest.main()
