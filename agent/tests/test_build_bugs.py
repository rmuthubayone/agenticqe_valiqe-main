"""
Build bug fixes outside the model stages: self-heal finds a suite of another name (BUG-13).

    python -m unittest agent.tests.test_build_bugs -v
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import run_heal  # noqa: E402


class SelfHealParts(unittest.TestCase):
    def test_the_parts_of_a_suite_of_another_name_are_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.assertEqual(run_heal.parts_file(out).name, "generated_test.parts.json", "none: the usual name")
            (out / "checkout_suite.parts.json").write_text(json.dumps({"locators": []}), encoding="utf-8")
            self.assertEqual(run_heal.parts_file(out).name, "checkout_suite.parts.json")
            time.sleep(0.05)
            (out / "generated_test.parts.json").write_text("{}", encoding="utf-8")
            self.assertEqual(run_heal.parts_file(out).name, "generated_test.parts.json", "the usual name first")


class ReuseWithSettings(unittest.TestCase):
    def test_other_agent_settings_are_not_the_same_inputs(self):
        """BUG-06: a model stage built with other agent settings is built again; with none, as before."""
        import orchestrator
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(orchestrator.OVERRIDES_ENV, None)
                self.assertEqual(orchestrator.settings_input(orchestrator.MODEL_STAGE_CODE), {}, "no settings: as before")
            path = Path(tmp) / "overrides.json"
            path.write_text(json.dumps({"orchestrator.py": {"RUN_TIMEOUT_S": 60}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {orchestrator.OVERRIDES_ENV: str(path)}):
                self.assertEqual(orchestrator.settings_input(orchestrator.MODEL_STAGE_CODE), {},
                                 "a setting of another file does not count")
                path.write_text(json.dumps({"locator_agent.py": {"MAX_ROUNDS": 3}}), encoding="utf-8")
                three = orchestrator.settings_input(orchestrator.MODEL_STAGE_CODE)
                path.write_text(json.dumps({"locator_agent.py": {"MAX_ROUNDS": 4}}), encoding="utf-8")
                four = orchestrator.settings_input(orchestrator.MODEL_STAGE_CODE)
            self.assertIn("settings_sha256", three)
            self.assertNotEqual(three, four)
            self.assertTrue(orchestrator.changed_inputs(three, four), "the stage runs again")


class UnexpectedError(unittest.TestCase):
    def test_an_unexpected_error_still_writes_the_build_report(self):
        """BUG-12: an error that is not a stage's own fails the test with its report (a batch goes on)."""
        import orchestrator
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            case = tmp / "t1.json"
            case.write_text(json.dumps({"objective": "o", "steps": [{"step": 1, "action": "Open the page"}]}),
                            encoding="utf-8")
            out = tmp / "generated" / "t1"
            args = mock.MagicMock(start_at="expand", run="none", suite="t1", fresh=False)
            with mock.patch.dict(os.environ, {"QE_APP_INDEX": "0"}), \
                    mock.patch.object(orchestrator, "run_stages", side_effect=RuntimeError("boom")):
                report = orchestrator.run_test(case, out, lambda source: ([], tmp / "crawl"), args)
            self.assertTrue(report["error"].startswith("unexpected error: "), report["error"])
            saved = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["error"], report["error"])
            self.assertIn("model_usage", saved)


class QuotaStageBoundary(unittest.TestCase):
    """GAP-68: a build whose project is past its monthly limit stops at the next stage boundary."""

    def run_with(self, reason):
        import orchestrator
        from unittest import mock
        ran = []
        stages = tuple((n, (lambda c, n=n: ran.append(n))) for n in ("expand", "route", "plan"))
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "x.quota"
            if reason:
                file.write_text(reason, encoding="utf-8")
            context = {"report": {"supervisor": {"warnings": []}}}
            error = None
            with mock.patch.dict(os.environ, {"QE_QUOTA_FILE": str(file)}),                     mock.patch.object(orchestrator, "STAGES", stages),                     mock.patch.object(orchestrator, "STAGE_NAMES", tuple(n for n, _ in stages)),                     mock.patch.object(orchestrator, "supervise", return_value=None),                     mock.patch.object(orchestrator, "print_plain_stage"):
                try:
                    orchestrator.run_stages(context, ["expand", "route", "plan"])
                except orchestrator.QuotaStop as e:
                    error = str(e)
        return ran, error, context

    def test_a_build_past_its_limit_stops_after_the_stage_that_was_running(self):
        ran, error, context = self.run_with("this month's model use of project p is at its limit")
        self.assertEqual(ran, ["expand"])
        self.assertIn("at its limit", error)
        self.assertEqual(context["report"]["quota_stop"]["after"], "expand")

    def test_a_build_under_its_limit_runs_every_stage(self):
        ran, error, _ = self.run_with("")
        self.assertEqual((ran, error), (["expand", "route", "plan"], None))

    def test_a_build_with_no_quota_file_at_all_runs_every_stage(self):
        import orchestrator
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("QE_QUOTA_FILE", None)
            self.assertIsNone(orchestrator.quota_stop_reason())


class ParallelRun(unittest.TestCase):
    def test_a_parallel_run_of_framework_tests_has_the_frameworks_paths(self):
        """BUG-14: the parallel (pabot) run gets the framework's folder and Libraries, as a single run does."""
        import orchestrator
        from types import SimpleNamespace
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            suite = tmp / "t1" / "final.robot"
            suite.parent.mkdir()
            suite.write_text("*** Test Cases ***\nT\n    No Operation\n", encoding="utf-8")
            reports = {"t1": {"stages": {"run": {"status": "DEFERRED"}}, "out": str(tmp / "t1"),
                              "outputs": {"final_suite": str(suite), "suite": str(suite)}}}
            args = SimpleNamespace(parallel=2, run="live", framework="Shop", apps_dir=str(tmp / "Fw" / "Apps"),
                                   targets=None, framework_targets="robot")
            seen = {}

            def fake_run(command, log, timeout=None, **kw):
                seen["command"] = [str(c) for c in command]
                return 1

            with mock.patch.object(orchestrator, "run_process", fake_run), \
                    mock.patch.object(orchestrator, "browser_variables", lambda a: []), \
                    mock.patch.object(orchestrator, "run_timeout", lambda a, n: 60), \
                    mock.patch.object(orchestrator, "playwright_target", lambda a: False), \
                    mock.patch.object(orchestrator, "add_run_results", lambda r: None), \
                    mock.patch.object(orchestrator, "robot_report", lambda *a, **k: {"result": "FAIL"}):
                orchestrator.run_in_parallel(reports, args, tmp)
            command = seen["command"]
            framework = str((tmp / "Fw").resolve())
            self.assertIn(framework, command)
            self.assertIn(str(Path(framework) / "Libraries"), command)


class DryRunIsNotProof(unittest.TestCase):
    """BUG-01: a dry run proves syntax only; a correction made after a proof is never undone by it."""

    GO = {"key": "a", "tag": "button", "text": "Save", "selectors": [{"selector": "#a", "unique": True}],
          "scans": [1]}
    OTHER = {"key": "b", "tag": "button", "text": "Save draft", "selectors": [{"selector": "#b", "unique": True}],
             "scans": [1]}

    def build(self, out, element, reason=None):
        entry = {"step": 1, "label": "1", "description": "Click Save", "status": "MATCH", "element": element,
                 "scan": 1}
        if reason:
            entry["reason"] = reason
        (out / "step_plan.json").write_text(json.dumps({"steps": [entry]}), encoding="utf-8")
        (out / "merged_elements.json").write_text(json.dumps({"elements": [self.GO, self.OTHER]}), encoding="utf-8")

    def element_of(self, out):
        return json.loads((out / "step_plan.json").read_text(encoding="utf-8"))["steps"][0]["element"]["key"]

    def test_a_dry_run_that_passed_records_no_proof(self):
        import orchestrator
        import run_repair
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            self.assertEqual(orchestrator.record_proof(out, {"robot": {"mode": "dry", "result": "PASS"}}), 0)
            self.assertFalse((out / run_repair.PROVEN_FILE).exists())
            self.assertEqual(orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}}), 1)
            self.assertIsNotNone(orchestrator.live_proof(out))

    def test_an_unstamped_proof_is_not_put_back(self):
        """A proof file from before this fix (a dry run may have written it) is not used."""
        import orchestrator
        import run_repair
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            run_repair.record_proven(out)
            older = json.loads((out / run_repair.PROVEN_FILE).read_text(encoding="utf-8"))
            (out / run_repair.PROVEN_FILE).write_text(json.dumps({"steps": older["steps"]}),  # as an older build wrote it
                                                      encoding="utf-8")
            self.build(out, self.OTHER)
            report = {}
            orchestrator.keep_proven({"out": out, "report": report})
            self.assertEqual(self.element_of(out), "b")
            self.assertTrue(report["warnings"])

    def test_a_live_proof_is_kept_over_an_uncorrected_change(self):
        import orchestrator
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}})
            self.build(out, self.OTHER)                       # the locator chose another one by itself
            report = {}
            orchestrator.keep_proven({"out": out, "report": report})
            self.assertEqual(self.element_of(out), "a")
            self.assertEqual(report["proven_kept"], ["1"])

    def test_a_repair_after_the_proof_is_not_undone(self):
        import orchestrator
        import run_repair
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}})
            self.build(out, self.OTHER)
            run_repair.record(out, {"repair": "relocate", "label": "1", "key": "b"})
            report = {}
            orchestrator.keep_proven({"out": out, "report": report})
            self.assertEqual(self.element_of(out), "b")
            self.assertEqual(report["proof_withdrawn"], ["1"])
            orchestrator.keep_proven({"out": out, "report": {}})  # and not on the next build either
            self.assertEqual(self.element_of(out), "b")

    def test_a_heal_waiting_for_review_is_not_a_correction(self):
        import orchestrator
        import run_repair
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}})
            self.build(out, self.OTHER)
            run_repair.record(out, {"repair": "heal", "label": "1", "status": "review"})
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(self.element_of(out), "a")

    def test_the_supervisors_choice_pointing_back_after_the_proof_is_not_undone(self):
        """NEW-111: only a choice saying the proven element sits on another page state ends the proof."""
        import orchestrator
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}})
            self.build(out, self.OTHER, reason=f"{orchestrator.SUPERVISOR_CHOICE}: it sits on the page that opens "
                                               f"after the click")
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(self.element_of(out), "b")

    def test_any_other_supervisors_choice_does_not_undo_a_proven_step(self):
        """NEW-111: a step that passed in a live run keeps its element through a rebuild."""
        import orchestrator
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            self.build(out, self.GO)
            orchestrator.record_proof(out, {"robot": {"mode": "live", "result": "PASS"}})
            self.build(out, self.OTHER, reason=f"{orchestrator.SUPERVISOR_CHOICE}: the label says draft")
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(self.element_of(out), "a")


if __name__ == "__main__":
    unittest.main()
