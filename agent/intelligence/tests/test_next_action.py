r"""
NEW-124: a failed run says what to do next - Rebuild, Rerun or Find and fix - with its reason, on the run result, in
the job notice and in the report. The portal reads the run's own decision (agent/src/run_outcome.py, the one table
run_outcomes.json) and decides it again with what only it knows: a test the failed one needs that has passed since,
pages on its route changed since its build. Rerun and Rebuild start the portal's own rerun (only that test) and build;
a rerun of a test that changes data asks first. The browser tests run on a loopback server and are skipped when
Playwright (with Chromium) is not installed.

Run (repo root):
    .venv\Scripts\python.exe -m unittest discover -s agent\intelligence\tests -p test_next_action.py -v
"""

import json
import time
import unittest
from pathlib import Path

import helpers
from test_page_scans import make_repo
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright

from qeip import ingest, job_outcome, rerun
from qeip.commands import load_pipeline_module

SRC = Path(__file__).resolve().parents[2] / "src"
OUTCOME = load_pipeline_module(SRC / "run_outcome.py")
NOTICE = "#jobNotices .jobnotice"


def facts(**over):
    base = {"step": "8", "result": "FAIL", "kind": "app", "words": "Text 'Pending' does not contain 'Done'",
            "keyword": "Verify Status", "setup": False, "sign_in": False, "pages_saved": [], "healed": 0,
            "repaired": 0, "needs": [], "warn": None}
    return {**base, **over}


def action(**over):
    return OUTCOME.decide(facts(**over))


def run_job(store, tests, ended=None, status="FAILED"):
    """A finished run job whose summary has these tests ({test, run, next_action})."""
    job = store.create_job("run", app="demo", title="Nightly run", command=["x"],
                           params={"tests": [t["test"] for t in tests], "app": "demo"})
    store.update_job(job, status=status, started_at=(ended or time.time()) - 5, ended_at=ended or time.time(),
                     summary={"tests": tests})
    return job


class Deciding(unittest.TestCase):

    def test_a_needed_test_that_passed_after_the_job_turns_find_and_fix_into_rerun(self):
        stored = json.loads(json.dumps(action(needs=["Approve_request"])))
        job = {"kind": "run", "status": "FAILED", "ended_at": 100,
               "summary": {"tests": [{"test": "Check_order", "run": "FAIL", "next_action": stored}]}}
        asked = []

        def runs_of(tests):
            asked.append(set(tests))
            return [{"test": "Approve_request", "result": "PASS", "at": 50},       # before the job: no help
                    {"test": "Unrelated", "result": "PASS", "at": 200}]
        self.assertEqual(job_outcome.run_next(job, OUTCOME, runs_of)["Check_order"]["outcome"], "find_and_fix")
        self.assertEqual(asked, [{"Approve_request"}], "only the needed tests' runs are asked for")
        later = lambda tests: [{"test": "Approve_request", "result": "PASS", "at": 150}]      # noqa: E731
        now = job_outcome.run_next(job, OUTCOME, later)["Check_order"]
        self.assertEqual((now["outcome"], now["action"]), ("rerun", "rerun"))
        failed = lambda tests: [{"test": "Approve_request", "result": "FAIL", "at": 150}]     # noqa: E731
        self.assertEqual(job_outcome.run_next(job, OUTCOME, failed)["Check_order"]["outcome"], "find_and_fix")

    def test_pages_changed_since_the_build_turn_it_into_a_rebuild(self):
        job = {"kind": "run", "status": "FAILED", "ended_at": 100, "summary": {"tests": [
            {"test": "Orders", "run": "FAIL", "next_action": action(kind=None, words="something")}]}}
        now = job_outcome.run_next(job, OUTCOME, None, {"Orders": [{"app": "demo", "page": "orders-list"}]})["Orders"]
        self.assertEqual((now["outcome"], now["evidence"]), ("rebuild", "pages_changed"))

    def test_a_running_job_or_another_kind_has_none(self):
        stored = action()
        self.assertEqual(job_outcome.run_next({"kind": "build", "summary": {"tests": [
            {"test": "a", "next_action": stored}]}}, OUTCOME), {})
        self.assertEqual(job_outcome.run_next({"kind": "run", "status": "RUNNING", "summary": {"tests": [
            {"test": "a", "next_action": stored}]}}, OUTCOME), {})

    def test_the_notice_words_and_the_summary_field(self):
        job = {"kind": "run", "status": "FAILED", "summary": {"tests": [
            {"test": "a", "next_action": action(pages_saved=["captured-x"], kind="step")}, {"test": "b"}]}}
        self.assertEqual(job_outcome.next_words(job, OUTCOME), "Next: Rebuild")
        self.assertEqual(job_outcome.next_words({**job, "status": "CANCELLED"}, OUTCOME), "", "a stopped job says none")
        summary = ingest.test_summary("a", {"run_result": {"result": "FAIL"}, "next_action": {"title": "Rerun"}})
        self.assertEqual(summary["next_action"], {"title": "Rerun"})

    def test_new_130_a_framework_suite_run_gets_the_action_a_pipeline_run_gets(self):
        message = "Text 'Pending' does not contain 'Done'"
        tests = [{"test": "fw:a", "run": "FAIL", "message": message}, {"test": "fw:b", "run": "PASS"}]
        job_outcome.add_next_actions(tests, [{"test": "fw:a", "step": "3", "message": message}], OUTCOME)
        piped = OUTCOME.next_action({"run_result": {"result": "FAIL", "failure": {"message": message, "step": "3"}}})
        self.assertEqual(tests[0]["next_action"]["outcome"], piped["outcome"])
        self.assertEqual(tests[0]["next_action"]["action"], piped["action"])
        self.assertNotIn("next_action", tests[1], "a passed test has none")
        job = {"kind": "suite", "status": "FAILED", "ended_at": 1, "summary": {"tests": tests}}
        self.assertEqual(job_outcome.run_next(job, OUTCOME), {"fw:a": OUTCOME.again(tests[0]["next_action"])})
        self.assertTrue(job_outcome.next_words(job, OUTCOME).startswith("Next: "))
        passed = {**job, "status": "DONE", "summary": {"tests": [tests[1]]}}
        self.assertEqual((job_outcome.run_next(passed, OUTCOME), job_outcome.next_words(passed, OUTCOME)), ({}, ""))

    def test_one_tests_rerun_narrows_the_failed_tests(self):
        job = {"kind": "run", "status": "FAILED", "app": "demo", "params": {"tests": ["a", "b", "c"]},
               "summary": {"tests": [{"test": "a", "run": "FAIL"}, {"test": "b", "run": "FAIL"},
                                     {"test": "c", "run": "PASS"}]}}
        self.assertEqual(rerun.request_of(job, True, ["b"])[1]["tests"], ["b"])
        self.assertEqual(rerun.request_of(job, True)[1]["tests"], ["a", "b"], "without it: every failed test")
        with self.assertRaises(ValueError):
            rerun.request_of(job, True, ["c"])        # a test that passed is not run again by its card


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class TheCard(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        test_ui_flows.setUpModule()
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        test_ui_flows.tearDownModule()

    def setUp(self):
        super().setUp()
        self.sent = []

        def keep(route, request):
            self.sent.append((request.url.split("/api/", 1)[1], json.loads(request.post_data or "{}")))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"jobs": []}))
        self.page.route("**/api/jobs/*/rerun", keep)
        self.page.route("**/api/build", keep)

    def job(self):
        return run_job(self.p.store, [
            {"test": "Close_day", "run": "FAIL", "status": "FAIL",
             "next_action": action(kind="step", pages_saved=["captured-close-day"])},
            {"test": "Day_report", "run": "FAIL", "status": "FAIL",
             "next_action": action(kind="flaky", words="net::ERR_CONNECTION_RESET",
                                   warn="This test changes data: running it again will do 'Close the shift' again.")},
            {"test": "Summaries", "run": "FAIL", "status": "FAIL", "next_action": action(kind="state")},
            {"test": "Passed_one", "run": "PASS", "status": "PASS"}])

    def test_each_failed_test_shows_its_next_action_with_its_button(self):
        self.open(f"#/exec/runs/{self.job()}")
        cards = self.page.locator("[data-next]")
        expect(cards).to_have_count(3)
        rebuild = self.page.locator('[data-next="Close_day"]')
        expect(rebuild.locator("[data-next-title]")).to_have_text("Rebuild")
        expect(rebuild).to_contain_text("captured-close-day")
        expect(rebuild.locator("[data-next-rebuild]")).to_be_visible()
        fix = self.page.locator('[data-next="Summaries"]')
        expect(fix.locator("[data-next-title]")).to_have_text("Find and fix")
        expect(fix.locator("button")).to_have_count(0)
        self.assertNotIn("test case", fix.inner_text().lower())
        rebuild.locator("[data-next-rebuild]").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(self.sent, [("build", {"tests": ["Close_day"], "app": "demo"})])
        self.no_script_errors()

    def test_a_rerun_of_a_test_that_changes_data_asks_first(self):
        self.open(f"#/exec/runs/{self.job()}")
        card = self.page.locator('[data-next="Day_report"]')
        expect(card.locator("[data-next-title]")).to_have_text("Rerun")
        expect(card).to_contain_text("will do 'Close the shift' again")
        card.locator("[data-next-rerun]").click()
        dialog = self.page.locator(".dialog, dialog, [role=dialog]").filter(has_text="Run it again?").last
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="Not now").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(self.sent, [], "nothing runs when the person says no")
        card.locator("[data-next-rerun]").click()
        self.page.locator(".dialog, dialog, [role=dialog]").filter(has_text="Run it again?").last \
            .get_by_role("button", name="Run it again").click()
        self.page.wait_for_timeout(300)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][0].endswith("/rerun"))
        self.assertEqual(self.sent[0][1], {"failed": True, "tests": ["Day_report"]}, "only this test, the job's own rerun")
        self.no_script_errors()

    def test_the_card_follows_a_needed_test_that_passed_since(self):
        store = self.p.store
        job = run_job(store, [{"test": "Check_order", "run": "FAIL", "status": "FAIL",
                               "next_action": action(needs=["Approve_request"])}], ended=time.time() - 60)
        self.open(f"#/exec/runs/{job}")
        expect(self.page.locator('[data-next="Check_order"] [data-next-title]')).to_have_text("Find and fix")
        run_job(store, [{"test": "Approve_request", "run": "PASS", "status": "PASS"}], status="DONE")
        self.open(f"#/exec/runs/{job}")
        card = self.page.locator('[data-next="Check_order"]')
        expect(card.locator("[data-next-title]")).to_have_text("Rerun")
        expect(card).to_contain_text("Approve_request, which this test needs")
        self.no_script_errors()

    def test_the_job_notice_says_what_to_do_next(self):
        self.open("#/cc/activity")
        self.page.evaluate("""() => document.dispatchEvent(new CustomEvent('qeip:live-jobs', { detail: {
            moved: true, active: [], ended: [{ id: 'j-next', status: 'FAILED', kind: 'run', title: 'Nightly run',
            mine: true, next: 'Next: Rebuild' }] } }))""")
        expect(self.page.locator(NOTICE)).to_contain_text("Nightly run failed. Next: Rebuild")
        self.no_script_errors()


if __name__ == "__main__":
    unittest.main()
