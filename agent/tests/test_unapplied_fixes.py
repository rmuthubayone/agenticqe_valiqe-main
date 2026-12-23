"""
NEW-122: the report's step table, the portal's step list and the published code agree. A supervisor fix the build
did not write into the code (it needs the build to run again from an earlier stage, and the fix rounds are used) is
shown as proposed, not applied, with its reason - never as the step's state.

    python -m unittest discover -s agent/tests -p test_unapplied_fixes.py -v
"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import build_report  # noqa: E402
import build_supervision  # noqa: E402
import model_builder  # noqa: E402
import orchestrator  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "recorded_build"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class FixRoundsRunOut(unittest.TestCase):

    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.out, ignore_errors=True)
        for name in ("test_case.json", "capability_plan.json", "step_plan.json", "merged_elements.json"):
            shutil.copy(FIXTURE / name, self.out / name)
        self.step_plan = self.out / "step_plan.json"
        self.parts = self.out / "generated_test.parts.json"

    def build(self):
        """The generate stage: the model written from the step plan as it is now."""
        with contextlib.redirect_stdout(io.StringIO()):
            model_builder.build_files(read(self.out / "test_case.json"), read(self.out / "capability_plan.json"),
                                      read(self.step_plan), read(self.out / "merged_elements.json"),
                                      self.out / "generated_test.robot")

    def supervisor_fixes_after_the_code(self):
        """The generate check's fixes, written into the step plan after the code: step 11 gets an element, step 12
        loses its own (the job's steps 15 and 12)."""
        plan = read(self.step_plan)
        for step in plan["steps"]:
            if step["step"] == 11:
                step.update(status="MATCH", selected_key="trackOrderLink", reason="")
            if step["step"] == 12:
                step.update(status="NO_MATCH", selected_key=None, reason="the supervisor: not the element named")
        self.step_plan.write_text(json.dumps(plan), encoding="utf-8")
        return {"stage": "generate", "applied": [
            {"step": "11", "kind": "wrong element", "problem": "The listed track link is the one the step names.",
             "fix": {"type": "choose", "key": "trackOrderLink"}, "result": "trackOrderLink chosen"},
            {"step": "12", "kind": "repeats earlier check", "problem": "The check uses another step's element.",
             "fix": {"type": "no_match"}, "result": "no element"}], "rerun_from": "pages"}

    def run_out_of_rounds(self, check):
        """The orchestrator's fix rounds with every round used: generate's check asks to run again from pages."""
        report = {"stages": {}, "supervisor": {"checks": [], "rounds": 0, "warnings": []}}
        context = {"report": report}

        def supervise(context, name):
            if name != "generate":
                return None
            context["report"]["supervisor"]["checks"].append(check)
            return "pages"

        stages = (("pages", lambda c: None), ("generate", lambda c: None), ("publish", lambda c: None))
        with mock.patch.object(orchestrator, "STAGES", stages), \
                mock.patch.object(orchestrator, "STAGE_NAMES", ("pages", "generate", "publish")), \
                mock.patch.object(orchestrator, "supervise", supervise), \
                mock.patch.object(orchestrator, "print_plain_stage", lambda *a: None), \
                mock.patch.object(orchestrator.supervisor, "MAX_FIX_ROUNDS", 0), \
                contextlib.redirect_stdout(io.StringIO()):
            orchestrator.run_stages(context, ["pages", "generate", "publish"])
        return report

    def test_the_step_table_is_the_published_code_and_the_unapplied_fixes_are_proposed(self):
        self.build()
        built = {s["step"]: s["built"] for s in read(self.parts)["steps"]}
        self.assertEqual((built[11]["status"], built[12]["status"]), ("NO_MATCH", "MATCH"))
        report = self.run_out_of_rounds(self.supervisor_fixes_after_the_code())
        self.assertEqual([(f["step"], f["fix"]) for f in report["supervisor"]["not_applied"]],
                         [("11", "choose"), ("12", "no_match")])
        build_report.add_step_summary(report, self.step_plan, self.parts)
        steps = {s["step"]: s for s in report["steps"]}
        # The code: step 11 still fails (no element), step 12 still has its element.
        self.assertEqual((steps[11]["status"], steps[12]["status"]), ("NO_MATCH", "MATCH"))
        self.assertEqual(steps[11]["proposed"]["status"], "MATCH")
        self.assertEqual(steps[11]["proposed"]["element"], "trackOrderLink")
        self.assertIn("fix round", steps[11]["proposed"]["reason"])
        self.assertIn("another step's element", steps[12]["proposed"]["reason"])
        self.assertEqual([s for s, e in steps.items() if "proposed" in e], [11, 12])

    def test_the_model_publish_wrote_wins_over_the_builds_newer_one(self):
        self.build()
        published = self.parts.with_name("generated_test.published.json")
        model = read(self.parts)
        next(s for s in model["steps"] if s["step"] == 4)["built"]["status"] = "NO_MATCH"
        published.write_text(json.dumps(model), encoding="utf-8")       # written after the build's model
        self.assertEqual(build_report.published_states(self.parts)[4]["status"], "NO_MATCH")
        self.parts.touch()
        later = self.parts.stat().st_mtime + 5                          # a build after the publish: its own model
        import os
        os.utime(self.parts, (later, later))
        self.assertEqual(build_report.published_states(self.parts)[4]["status"], "MATCH")

    def test_a_build_without_late_fixes_shows_no_proposal_and_an_old_model_falls_back_to_the_step_plan(self):
        self.build()
        report = {}
        build_report.add_step_summary(report, self.step_plan, self.parts)
        self.assertFalse(any("proposed" in s for s in report["steps"]))
        self.parts.write_text(json.dumps({"steps": [{"step": 4, "keyword": "Click Sign In"}]}), encoding="utf-8")
        build_report.add_step_summary(report, self.step_plan, self.parts)     # a model built before NEW-122
        self.assertEqual({s["step"]: s["status"] for s in report["steps"]}[11], "NO_MATCH")

    def test_a_proposed_fix_is_not_verified_by_the_steps_passing_run(self):
        # Interaction with the learning store: a passing step whose fix is not in the code proves nothing of it.
        report = {"run_result": {"result": "FAIL", "mode": "live"}, "steps": [
            {"step": 11, "label": "11", "run": "PASS", "proposed": {"status": "MATCH"}},
            {"step": 12, "label": "12", "run": "PASS"}]}
        seen = {}

        def verify_fixes(out, proof, suite, step_results=None, inferred=(), published=None, app=None):
            seen.update(step_results)
            seen["app"] = app
            return []

        with mock.patch.object(build_supervision.supervisor, "verify_fixes", verify_fixes), \
                mock.patch.object(build_supervision, "PROOF_RUN", "live"):
            build_supervision.verify_learned(self.out, report, "b1", "generated_test", app="Shop")
        self.assertEqual(seen, {"12": "PASS", "app": "Shop"}, "NEW-322: only the build's application's are verified")


if __name__ == "__main__":
    unittest.main()
