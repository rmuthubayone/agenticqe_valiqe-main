"""
NEW-247 part 2 in the Scenario Builder: a built test used only in scenarios gets its second pass there. A live
scenario run's test steps are kept as later runs of the project's built tests they ran (qeip/later_runs.py,
agent/src/second_pass.py: the one rule); a test that passed before and failed on its latest run is held back - a
live run using it is not started, by any way in (one scenario, several, the matrix, a rerun from a failure); a test
checked once goes ahead (its scenario run is its second pass). One run is one later run, whatever its data rows.
Another project's builds are never read or written. (A framework's own run: test_frameworks.)

    cd agent/intelligence/tests && python -m unittest discover -s . -p test_later_runs.py
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip import later_runs  # noqa: E402
from qeip.web import ApiError  # noqa: E402


class ScenarioRunsArePasses(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        work = Path(self._tmp.name)
        self.fw = work / "Web-Framework"
        helpers.write(self.fw / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
        helpers.write(self.fw / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
        helpers.write(self.fw / "Tests" / "b.robot", "*** Test Cases ***\nB\n    No Operation\n")
        self.folder = work / "E2E"
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"}}})
        steps = [{"id": "s1", "framework": "Web", "test": "Tests/a.robot"},
                 {"id": "s2", "framework": "Web", "test": "Tests/b.robot"}]
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": steps})
        helpers.write(self.folder / "Scenarios" / "Other.json", {"name": "Other", "steps": steps[1:]})
        helpers.write(self.folder / "config.json", {"TEST_DATA_FORMAT": "json"})
        self._was = e2e.config.PROJECT
        e2e.config.use_project(self.folder)
        self.builder = helpers.BuilderEdition(self.folder, serve=False)
        self.bridge = self.builder.platform.e2e
        self.generated = self.builder.platform.paths.generated
        self.t1 = self.built("t1", self.fw / "Tests" / "a.robot")
        self.second_pass = later_runs.second_pass()

    def tearDown(self):
        self.builder.close()
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def built(self, name, published):
        out = self.generated / name
        helpers.write(out / "generated_test.parts.json", {"locators": [{"name": "A"}]})
        helpers.write(out / "run_report.json", {"out": str(out), "outputs": {
            "suite": str(out / "generated_test"), "final_suite": str(published)}})
        return out

    def finish(self, status, mode="run", keyword=None):
        run = self.folder / "Results" / f"Flow-{status}"
        step = {"id": "s1", "framework": "Web", "title": "A", "status": status}
        if keyword:
            step["error"] = {"test": "A", "keyword": keyword, "message": "TimeoutError"}
        helpers.write(run / "run.json", {"scenario": "Flow", "failed_steps": int(status == "FAIL"), "rows": [
            {"row": 1, "steps": [step, {"id": "s2", "framework": "Web", "title": "B", "status": "SKIPPED"}]}]})
        with mock.patch.object(self.bridge, "store", mock.MagicMock()):
            return self.bridge.finish_run({"id": "j1", "title": "Run scenario Flow", "status": "DONE",
                                           "params": {"e2e_scenario": "Flow", "mode": mode, "results": str(run)}})

    def studio(self):
        with e2e.config.within_project(self.folder):
            return self.bridge.studio()

    def refused(self, names):
        with e2e.config.within_project(self.folder):
            try:
                self.bridge.refuse_not_ready(self.bridge.studio(), names)
            except ApiError as exc:
                return exc
        return None

    def test_a_scenario_run_is_the_second_pass_and_a_later_failure_holds_the_test_back(self):
        self.second_pass.record_run(self.t1, "PASS", by="build")             # the build's own pass: checked once
        self.assertIsNone(self.refused(["Flow"]))                           # checked once goes ahead
        summary = self.finish("PASS")
        self.assertEqual(summary["checked"], [{"test": "t1", "state": "checked twice", "ready": True,
                                               "held_back": False}])
        kept = json.loads((self.t1 / "passes.json").read_text(encoding="utf-8"))
        self.assertEqual([r.get("by") for r in kept["runs"]], ["build", "scenario Flow"])
        summary = self.finish("FAIL", keyword="Click Owner Account")
        self.assertEqual(summary["checked"][0]["state"], "failed on a later run")
        refused = self.refused(["Flow"])
        self.assertEqual(refused.status, 422)
        self.assertIn("t1 passed before and failed on a later run at Click Owner Account", refused.message)
        self.assertEqual([t["test"] for t in refused.detail["not_ready"]], ["t1"])
        self.assertIsNone(self.refused(["Other"]))                          # a scenario not using it goes ahead
        self.second_pass.record_run(self.t1, "PASS")                        # passed again on its own run
        self.assertIsNone(self.refused(["Flow"]))

    def test_two_data_rows_of_one_run_are_one_later_run_and_a_failure_in_either_is_its_result(self):
        self.second_pass.record_run(self.t1, "PASS")
        run = self.folder / "Results" / "Flow-rows"
        helpers.write(run / "run.json", {"scenario": "Flow", "failed_steps": 1, "rows": [
            {"row": 1, "steps": [{"id": "s1", "framework": "Web", "status": "PASS"}]},
            {"row": 2, "steps": [{"id": "s1", "framework": "Web", "status": "FAIL",
                                  "error": {"keyword": "Open It"}}]}]})
        with mock.patch.object(self.bridge, "store", mock.MagicMock()):
            summary = self.bridge.finish_run({"id": "j2", "title": "Run scenario Flow", "status": "DONE",
                                              "params": {"e2e_scenario": "Flow", "mode": "run", "results": str(run)}})
        self.assertEqual(summary["checked"], [{"test": "t1", "state": "failed on a later run", "ready": False,
                                               "held_back": True}])
        kept = json.loads((self.t1 / "passes.json").read_text(encoding="utf-8"))
        self.assertEqual([r["result"] for r in kept["runs"]], ["PASS", "FAIL"])

    def test_a_dry_run_a_partial_step_and_a_never_built_test_are_not_counted(self):
        self.assertNotIn("checked", self.finish("PASS", mode="dry"))
        self.assertFalse((self.t1 / "passes.json").exists())
        content = json.loads((self.folder / "Scenarios" / "Flow.json").read_text(encoding="utf-8"))
        content["steps"][0]["skip"] = {"A": [{"no": 1, "keyword": "Open It"}]}      # part of the test only
        helpers.write(self.folder / "Scenarios" / "Flow.json", content)
        self.assertNotIn("checked", self.finish("PASS"))
        self.assertFalse((self.t1 / "passes.json").exists())

    def outside_run(self, name, status, keyword=None, dry=False):
        """A run the portal never started (the project's run.ps1, the workbook): only its folder."""
        run = self.folder / "Results" / name
        step = {"id": "s1", "framework": "Web", "title": "A", "status": status}
        if keyword:
            step["error"] = {"test": "A", "keyword": keyword, "message": "TimeoutError"}
        helpers.write(run / "run.json", {"scenario": "Flow", "started": "2026-12-01T10:00:00",
                                         "finished": "2026-12-01T10:00:05", "failed_steps": int(status == "FAIL"),
                                         **({"dry": True} if dry else {}),
                                         "rows": [{"row": 1, "steps": [step]}]})
        return run

    def passes(self):
        return json.loads((self.t1 / "passes.json").read_text(encoding="utf-8"))["runs"]

    def test_a_run_started_outside_the_portal_is_kept_by_the_platforms_pass_and_only_once(self):
        self.second_pass.record_run(self.t1, "PASS", by="build")
        helpers.write(self.t1 / "step_plan.json", {"steps": [{"step": "1", "label": "1", "capability": "Open It"},
                                                             {"step": "2", "label": "2", "capability": "Click Owner"}]})
        self.outside_run("Flow-20261201-100000", "PASS")
        self.outside_run("Flow-20261201-100100", "PASS", dry=True)               # a dry run is no run of the test
        self.bridge.keep_finished_runs(force=True)
        self.bridge.keep_finished_runs(force=True)                                                       # looked at again: still one run
        self.assertEqual([r["result"] for r in self.passes()], ["PASS", "PASS"])
        self.assertEqual(self.second_pass.state(self.t1)["state"], "checked twice")
        run = self.outside_run("Flow-20261201-100200", "FAIL", keyword="Click Owner")
        self.bridge.keep_finished_runs(force=True)
        last = self.passes()[-1]
        self.assertEqual((last["result"], last["step"], last["keyword"]), ("FAIL", "2", "Click Owner"),
                         "the test's own step number shows in a scenario failure")
        self.assertIn("at step 2", self.second_pass.state(self.t1)["why"])
        with mock.patch.object(self.bridge, "store", mock.MagicMock()):         # the finish hook too: still once
            self.bridge.finish_run({"id": "j9", "title": "Run scenario Flow", "status": "DONE",
                                    "params": {"e2e_scenario": "Flow", "mode": "run", "results": str(run)}})
        self.bridge._kept_runs.clear()                                          # a restarted portal looks again
        self.bridge.keep_finished_runs(force=True)
        self.assertEqual([r["result"] for r in self.passes()], ["PASS", "PASS", "FAIL"])

    def test_a_read_of_the_runs_list_writes_nothing_and_the_pass_counts_it_without_anyone_reading(self):
        """NEW-262: a GET (any role) never writes passes.json; the platform's pass does, on its own."""
        self.second_pass.record_run(self.t1, "PASS", by="build")
        self.outside_run("Flow-20261201-110000", "PASS")
        before = (self.t1 / "passes.json").read_text(encoding="utf-8")
        for _ in range(2):
            self.bridge.runs()                                                   # what a view-only role can do
        self.assertEqual((self.t1 / "passes.json").read_text(encoding="utf-8"), before)
        self.assertEqual(self.bridge.keep_finished_runs(force=True), 1)
        self.assertEqual([r["result"] for r in self.passes()], ["PASS", "PASS"])

    def test_the_pass_is_throttled_and_a_run_beyond_the_newest_thirty_is_counted(self):
        self.second_pass.record_run(self.t1, "PASS", by="build")
        for n in range(35):
            self.outside_run(f"Flow-20261201-12{n:04d}", "PASS")
        self.assertEqual(self.bridge.keep_finished_runs(now=1000.0), 35)
        self.assertEqual(self.bridge.keep_finished_runs(now=1001.0), 0)           # within its interval: no look
        kept = json.loads((self.t1 / "passes.json").read_text(encoding="utf-8"))
        self.assertEqual(len(kept["seen"]), 35, "every run counted, the 5 oldest of them too")
        self.assertIn("Flow-20261201-120000", kept["seen"])

    def test_a_keyword_that_is_two_steps_names_no_step(self):
        self.second_pass.record_run(self.t1, "PASS", by="build")
        helpers.write(self.t1 / "step_plan.json", {"steps": [{"step": "1", "capability": "Open It"},
                                                             {"step": "2", "capability": "Open It"}]})
        self.outside_run("Flow-20261201-100300", "FAIL", keyword="Open It")
        self.bridge.keep_finished_runs(force=True)
        self.assertNotIn("step", self.passes()[-1])

    def test_a_read_of_another_projects_runs_keeps_nothing(self):
        self.second_pass.record_run(self.t1, "PASS", by="build")
        run = self.outside_run("Flow-20261201-100400", "FAIL", keyword="Open It")
        helpers.write(run / "job.json", {"id": "elsewhere", "project": "someone-else"})
        with mock.patch.object(self.bridge, "hidden_runs", return_value={run.name}):
            self.bridge.keep_finished_runs(force=True)
        self.assertEqual([r["result"] for r in self.passes()], ["PASS"])

    def test_every_way_in_to_a_live_run_is_refused_and_a_dry_run_is_not(self):
        self.second_pass.record_run(self.t1, "PASS")
        self.second_pass.record_run(self.t1, "FAIL")
        held = mock.patch("e2e.server.Studio.refuse_unchecked", return_value={})
        held.start()
        self.addCleanup(held.stop)
        submit = mock.patch.object(self.bridge.runner, "submit", side_effect=AssertionError("started"))
        submit.start()
        self.addCleanup(submit.stop)
        for start in (lambda: self.bridge.run("Flow", {"mode": "run"}),
                      lambda: self.bridge.run_many(["Flow", "Other"], {"mode": "run"})):
            with self.assertRaises(ApiError) as caught:
                start()
            self.assertIn("not_ready", caught.exception.detail or {}, caught.exception.message)
        matrix = self.bridge.run_matrix("Flow", {"mode": "run"})["matrix"]      # each combination: through run()
        self.assertTrue(matrix and all("t1 passed before and failed on a later run" in (e.get("error") or "")
                                       for e in matrix), matrix)
        run = self.folder / "Results" / "Flow-20261201-101010"            # a rerun from its failure: through run()
        helpers.write(run / "run.json", {"scenario": "Flow", "failed_steps": 1, "rows": [{"row": 1, "steps": [
            {"id": "s1", "framework": "Web", "title": "A", "status": "FAIL", "reason": "x"}]}]})
        with self.assertRaises(ApiError) as caught:
            self.bridge.rerun(run.name)
        self.assertIn("not_ready", caught.exception.detail or {}, caught.exception.message)
        with self.assertRaises(AssertionError):                            # a dry run reaches the queue
            self.bridge.run("Flow", {"mode": "dry"})

    def test_another_projects_builds_are_never_read_or_written(self):
        other = Path(self._tmp.name) / "other" / "generated"
        theirs = self.built_in(other, "t9", self.fw / "Tests" / "a.robot")
        self.second_pass.record_run(theirs, "PASS")
        self.second_pass.record_run(theirs, "FAIL")                         # held back there, not here
        with e2e.config.within_project(self.folder):
            steps = self.bridge._built_steps(self.bridge.studio(), "Flow")
        self.assertEqual(later_runs.not_ready(self.generated, later_runs.scenario_files(steps)), [])
        self.assertIsNone(self.refused(["Flow"]))
        before = (theirs / "passes.json").read_text(encoding="utf-8")
        self.finish("PASS")
        self.assertEqual((theirs / "passes.json").read_text(encoding="utf-8"), before)

    def built_in(self, generated, name, published):
        was, self.generated = self.generated, generated
        try:
            return self.built(name, published)
        finally:
            self.generated = was

    def test_a_framework_kept_in_another_place_is_matched_by_its_own_path(self):
        elsewhere = Path(self._tmp.name) / "mine" / "Web-Framework" / "Tests" / "a.robot"
        self.built("t1", elsewhere)
        with e2e.config.within_project(self.folder):
            steps = self.bridge._built_steps(self.bridge.studio(), "Flow")
        self.assertEqual({k: v.name for k, v in later_runs.built_tests(self.generated,
                                                                         later_runs.scenario_files(steps)).items()},
                         {"s1": "t1"})


if __name__ == "__main__":
    unittest.main()
