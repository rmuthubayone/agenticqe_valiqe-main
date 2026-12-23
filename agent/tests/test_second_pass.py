"""
NEW-247 part 2: a built test is accepted only after it has passed twice, the second time on other data. The build's
pass marks it "checked once"; a later live run of the same built test counts as the second pass ("checked twice",
ready for scenarios). A test that passed once and fails on a later run is reported with the step and the value that
varied there (the one rule of dated_values: the run's capture of the page against the build's recordings), and is not
ready. A test built again starts over. Whatever framework ran it: only the report's run entry is read.

    python -m unittest agent.tests.test_second_pass
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import build_report  # noqa: E402
import second_pass  # noqa: E402
from test_varying_recordings import account_link, write  # noqa: E402


class AcceptedAfterTwoPasses(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "t1"
        self.suite = self.out / "t1.robot"
        write(self.suite.with_suffix(".parts.json"), {"locators": [{"name": "A"}]})
        write(self.out / "merged_elements.json",
              {"metadata": {"sources": [{"scan": 1, "url": "http://h/owners/a", "page": "app_owner"}]},
               "elements": [account_link("41")]})
        write(self.out / "step_plan.json",
              {"steps": [{"step": 3, "label": "3", "element": account_link("41")}]})
        self.captures = self.out / "captures"

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, result="PASS", mode="live", failure=None):
        return {"out": str(self.out), "outputs": {"suite": str(self.suite), "merged": str(self.out / "merged_elements.json")},
                "run_result": {"mode": mode, "result": result, "failure": failure, "steps": []}}

    def test_one_pass_is_checked_once_and_not_ready(self):
        report = self.report()
        entry = second_pass.record_pass(report, self.captures)
        self.assertEqual((entry["state"], entry["ready"]), ("checked once", False))
        self.assertIn("its first scenario run - counts as the second pass", entry["why"])
        self.assertEqual(report["checked"], entry)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            build_report.print_test_summary({**report, "seconds": 1, "stages": {}, "steps": []})
        self.assertIn("Checked: checked once", printed.getvalue())

    def test_a_later_runs_pass_is_the_second_and_makes_it_ready(self):
        second_pass.record_pass(self.report(), self.captures)
        entry = second_pass.record_pass(self.report(), self.captures)
        self.assertEqual((entry["state"], entry["ready"], entry["passes"]), ("checked twice", True, 2))

    def test_a_parallel_live_run_counts_a_dry_run_and_a_partial_test_never(self):
        self.assertIsNone(second_pass.record_pass(self.report(mode="dryrun"), self.captures))
        self.assertIsNone(second_pass.record_pass({**self.report(), "partial": {"until_step": 2}}, self.captures))
        self.assertFalse((self.out / second_pass.PASSES_FILE).exists())
        self.assertEqual(second_pass.record_pass(self.report(mode="live (parallel)"), self.captures)["state"],
                         "checked once")

    def test_passed_then_failed_on_a_later_run_names_the_step_and_what_varied_and_is_not_ready(self):
        second_pass.record_pass(self.report(), self.captures)
        # the later run's capture of the page: another owner's account at the same place
        write(self.captures / "run" / "capture.json", {"url": "http://h/owners/b"})
        write(self.captures / "run" / "scan.json",
              {"meta": {"url": "http://h/owners/b"}, "elements": [account_link("42")]})
        failure = {"label": "3", "step": 3, "keyword": "Click Owner Account", "message": "TimeoutError"}
        entry = second_pass.record_pass(self.report("FAIL", failure=failure), self.captures)
        self.assertEqual((entry["state"], entry["ready"], entry["step"]), ("failed on a later run", False, "3"))
        self.assertEqual(entry["varying"], ["41"])
        self.assertTrue(entry["passed_before"])

    def test_a_first_failure_is_not_checked(self):
        entry = second_pass.record_pass(self.report("FAIL", failure={"label": "3"}), self.captures)
        self.assertEqual((entry["state"], entry["ready"]), ("not checked", False))
        self.assertNotIn("varying", entry)

    def test_a_test_built_again_starts_over(self):
        second_pass.record_pass(self.report(), self.captures)
        write(self.suite.with_suffix(".parts.json"), {"locators": [{"name": "B"}]})
        entry = second_pass.record_pass(self.report(), self.captures)
        self.assertEqual((entry["state"], entry["passes"]), ("checked once", 1))
        kept = json.loads((self.out / second_pass.PASSES_FILE).read_text(encoding="utf-8"))
        self.assertEqual(len(kept["runs"]), 1)

    def save_report(self):
        write(self.out / second_pass.REPORT_FILE, self.report())

    def test_a_scenario_runs_result_is_the_later_run_and_a_failure_after_a_pass_holds_the_test_back(self):
        self.assertIsNone(second_pass.state(self.out))          # no report: no build known there
        self.assertIsNone(second_pass.record_run(self.out, "PASS"))
        self.save_report()
        self.assertIsNone(second_pass.state(self.out))          # built, never run since: nothing kept
        second_pass.record_pass(self.report(), self.captures)   # the build's own pass
        once = second_pass.state(self.out)
        self.assertEqual(once["state"], "checked once")
        self.assertFalse(second_pass.held_back(once))           # its first scenario run is its second pass
        entry = second_pass.record_run(self.out, "PASS", by="scenario s1")
        self.assertEqual((entry["state"], entry["ready"]), ("checked twice", True))
        kept = json.loads((self.out / second_pass.PASSES_FILE).read_text(encoding="utf-8"))
        self.assertEqual(kept["runs"][-1]["by"], "scenario s1")
        failed = second_pass.record_run(self.out, "FAIL", keyword="Click Owner Account", by="scenario s1")
        self.assertEqual((failed["state"], failed["keyword"]), ("failed on a later run", "Click Owner Account"))
        self.assertTrue(second_pass.held_back(second_pass.state(self.out)))
        self.assertIsNone(second_pass.record_run(self.out, "STOPPED"))
        again = second_pass.record_run(self.out, "PASS")         # it passes again on its own run: ready
        self.assertFalse(second_pass.held_back(again))

    def test_never_passed_or_built_again_is_not_held_back(self):
        self.save_report()
        self.assertFalse(second_pass.held_back(second_pass.record_run(self.out, "FAIL")))   # may need a scenario's data
        second_pass.record_run(self.out, "PASS")
        second_pass.record_run(self.out, "FAIL")
        self.assertTrue(second_pass.held_back(second_pass.state(self.out)))
        write(self.suite.with_suffix(".parts.json"), {"locators": [{"name": "B"}]})        # built again
        self.assertIsNone(second_pass.state(self.out))


if __name__ == "__main__":
    unittest.main()
