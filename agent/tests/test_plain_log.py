"""The plain log: the lines a test lead reads (plain_log.py), and that the orchestrator prints them."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import plain_log  # noqa: E402

TITLES = {"expand": "Enrich test cases", "route": "Identify pages", "plan": "Plan steps", "locate": "Find elements",
          "pages": "Assign pages", "generate": "Write code", "publish": "Publish", "run": "Run test"}


def write(folder, name, value):
    path = Path(folder) / name
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


class StageLines(unittest.TestCase):

    def test_a_stage_says_what_it_found_not_its_time_tokens_or_file(self):
        line = plain_log.stage_line(TITLES, "locate", {"seconds": 12.4, "status": "OK"},
                                    "elements found for 9 of 21 steps; 12 not found yet")
        self.assertEqual(line, "» Find elements: elements found for 9 of 21 steps; 12 not found yet")
        for word in ("12s", "tokens", ".json"):
            self.assertNotIn(word, line)

    def test_a_stage_with_nothing_to_say_and_a_reused_one_write_no_line(self):
        self.assertIsNone(plain_log.stage_line(TITLES, "prune", {"seconds": 0.1, "status": "OK"}, None))
        self.assertIsNone(plain_log.stage_line(TITLES, "plan", {"status": "OK", "note": "reused"}, "23 steps planned"))

    def test_a_failed_stage_and_one_run_again(self):
        self.assertEqual(plain_log.stage_line(TITLES, "plan", {"seconds": 75, "status": "FAILED"}), "» Plan steps failed")
        self.assertEqual(plain_log.stage_line(TITLES, "generate", {"status": "OK"}, "x", again=True),
                         "» Write code (again, after a correction): x")

    def test_a_pass_that_left_added_checks_unbuilt_says_so(self):
        steps = [{"step": 1, "label": "1", "status": "PASS"}, {"step": 2, "label": "1.1", "status": "NOT BUILT"}]
        said = plain_log.result_sentence({"robot": {"result": "PASS", "steps": steps}}, {})
        self.assertEqual(said, "PASSED, but 1 step not checked (1.1)")
        self.assertEqual(plain_log.result_sentence({"robot": {"result": "PASS", "steps": steps[:1]}}, {}), "PASSED")

    def test_step_lists_are_ranges(self):
        self.assertEqual(plain_log.step_list([12, 14, 15, 16, 17, "18.1"]), "steps 12, 14–17, 18.1")
        self.assertEqual(plain_log.step_list([4, 5]), "steps 4, 5")
        self.assertEqual(plain_log.step_list(["7"]), "step 7")


class StageFacts(unittest.TestCase):

    def test_each_stage_says_what_it_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {
                "checks": write(tmp, "checks.json", {"expected_result_checks": [{"added": True, "label": "18.1"}]}),
                "merged": write(tmp, "merged.json", {"elements": [{}] * 114, "metadata": {"sources": [{}] * 8}}),
                "plan": write(tmp, "plan.json", {
                    "test_mapping": [{"capability": "Enter Username"}, {"capability": "Click Sign In"},
                                     {"capability": "Click Sign In"}],
                    "pages": [{"name": "Sign In", "components": [{"capabilities": [{}, {}]}]},
                              {"name": "Plan Form", "components": [{"capabilities": [{}]}]}]}),
                "step_plan": write(tmp, "step_plan.json", {"steps": [
                    {"status": "NOT_REQUIRED"}, {"status": "MATCH"}, {"status": "PAGE_TEXT"}, {"status": "NO_MATCH"}]}),
                "suite": Path(tmp) / "generated_test.robot",
            }
            write(tmp, "generated_test.parts.json", {
                "keywords": [{"page": "Sign In"}, {"page": "Sign In"}, {"page": "Plan Form"}],
                "steps": [{"ops": []}, {"ops": [{"op": "comment", "args": [{"text": "not automated: NO_MATCH"}]}]}]})
            report = {"step_states": [{"page": "login-page"}, {"page": "login-page"}, {"page": "open-plan-page"}],
                      "steps_not_crawled": [12, 14, 15], "crawl_bound": ["step 2: a", "step 3: b"],
                      "robot": {"result": "FAIL", "failure": {"label": "5", "keyword": "Verify Page"}}}

            def facts(stage):
                return plain_log.stage_facts(stage, report, paths, tmp, "Playwright TypeScript")

            self.assertEqual(facts("expand"), "1 check added from the expected results (step 18.1)")
            self.assertEqual(facts("route"), "the test goes through 2 crawled pages: login page, open plan page; "
                                             "steps 12, 14, 15 are on no crawled page")
            self.assertEqual(facts("merge"), "114 elements from 8 page states; 2 steps already tied to their "
                                             "element by the crawl")
            self.assertEqual(facts("plan"), "3 steps planned as 2 page methods")
            self.assertEqual(facts("locate"), "elements found for 2 of 3 steps; 1 not found yet")
            self.assertEqual(facts("pages"), "methods on 2 pages: Sign In 2, Plan Form 1")
            self.assertEqual(facts("generate"), "written in Playwright TypeScript: 2 steps calling 3 methods on "
                                                "2 pages; 1 step left as a placeholder until its element is found")
            self.assertEqual(facts("run"), "failed at step 5 (Verify Page)")
            self.assertIsNone(facts("prune"))

    def test_a_run_that_did_not_run_says_nothing(self):
        self.assertIsNone(plain_log.stage_facts("run", {}, {}))

    def test_publish_counts_the_framework_files_and_keeps_its_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "publish.log").write_text("\n".join([
                "Framework Publisher", "=" * 40,
                r"  C:\fw\Apps\a\Pages\locators\SignIn.locators.json",
                r"  C:\fw\Apps\a\playwright-ts\pages\methods\SignIn.ts",
                r"  C:\fw\Apps\a\playwright-ts\tests\T.spec.ts",
                "WARNING: SignIn.ts was edited by hand: kept"]), encoding="utf-8")
            text = plain_log.stage_facts("publish", {}, {"final_suite": r"C:\fw\Apps\a\playwright-ts\tests\T.spec.ts"}, tmp)
            self.assertEqual(text, "1 test, 1 page file, 1 locator file written (the test: T.spec.ts)")
            self.assertEqual(plain_log.published_files(tmp)[1], ["SignIn.ts was edited by hand: kept"])


class Attention(unittest.TestCase):

    def test_supervisor_findings_are_fixed_or_left_for_a_person(self):
        result = {"stage": "pages", "findings": [
            {"step": 12, "kind": "catch-all page", "problem": "The review check is on the review page."},
            {"step": 5, "kind": "earlier page state", "problem": "Your orders shows after sign-in."}],
            "applied": [{"step": 12, "kind": "catch-all page", "result": "moved from 'Application' to 'Plan Landing'"}]}
        lines = plain_log.supervisor_items(result, TITLES)
        self.assertEqual(lines[0], "!! fixed [Assign pages] step 12: The review check is on the review page. "
                                   "→ moved from 'Application' to 'Plan Landing'")
        self.assertTrue(lines[1].startswith("!! warning [Assign pages] step 5: Your orders shows after sign-in."))
        self.assertIn("could not fix it", lines[1])

    def test_steps_without_their_element_are_grouped_by_cause(self):
        same = {"fix_in": "scan", "cause": "the quoted text is on no recorded element",
                "suggestion": "record the page state that shows it", "evidence": "'Send passcode' is in none of the scans"}
        report = {"steps": [{"label": "14", "status": "NO_MATCH", "diagnosis": same},
                            {"label": "15", "status": "NO_MATCH", "diagnosis": same},
                            {"label": "8", "status": "NO_MATCH", "diagnosis": dict(same, cause="the option is on no recorded element")},
                            {"label": "2", "status": "MATCH"}, {"label": "1", "status": "NOT_REQUIRED"}]}
        lines = plain_log.missing_step_items(report, TITLES)
        self.assertEqual(lines[0], "!! warning [Find elements] steps 14, 15: no element - the quoted text is on no "
                                   "recorded element. What to do (in the scan): record the page state that shows it")
        self.assertIn("step 8: no element - the option is on no recorded element ('Send passcode' is in none of the "
                      "scans)", lines[1])
        self.assertEqual(len(lines), 2)


class TestLines(unittest.TestCase):
    STOPPED = {
        "out": r"C:\generated\P1-F05", "seconds": 47.7,
        "error": "abstract steps need a person's decision: 4",
        "failure": {"stage": "expand", "steps": [{
            "step": 6, "blocking": True, "cause": "abstract step 4: Claude asks: which page takes the card?",
            "suggestion": "decide it in Test cases > Make concrete"}]},
        "partial": {"until_step": 8, "of": 14, "failed_step": 9, "suite": r"C:\output\tests\P1-F05.robot", "run": "PASS"},
        "stages": {"expand": {"seconds": 0.4}, "route": {"seconds": 0.3}, "plan": {"seconds": 0}},
        "claude_usage": {"calls": 1, "total_tokens": 6376, "by_stage": {"expand": {"total_tokens": 6376}}},
        "model_usage": {"calls": 0, "total_tokens": 0},
    }

    def test_one_summary_line_then_what_needs_attention(self):
        lines = plain_log.test_lines(self.STOPPED, TITLES, "P1-F05")
        self.assertEqual(lines[0], "» P1-F05: STOPPED - steps 1-8 of 14 were built and published, which ran: PASS; "
                                   "step 9 and later were left out - Claude 6,376 tokens · 48s · output P1-F05.robot")
        self.assertEqual(sum(1 for line in lines if line.startswith("» ")), 1)
        self.assertEqual(lines[1], "!! failed [Enrich test cases] abstract step 4: Claude asks: which page takes the "
                                   "card? What to do: if a discovery run follows, let it capture the next page; "
                                   "otherwise decide it in Test cases > Make concrete")

    def test_a_passed_test_counts_its_steps_corrections_and_heals(self):
        passed = {"out": r"C:\generated\T", "seconds": 5, "robot": {"result": "PASS"},
                  "steps": [{"status": "MATCH"}, {"status": "MATCH"}, {"status": "NOT_REQUIRED"}],
                  "supervisor": {"checks": [{"applied": [{}, {}]}, {"applied": [{}]}]},
                  "heals": {"heals": [{"label": "6", "old": "#a", "new": "#b", "why": "same text"}]},
                  "stages": {}, "claude_usage": {"calls": 0}, "model_usage": {"calls": 0},
                  "outputs": {"final_suite": r"C:\output\tests\T.robot"}}
        lines = plain_log.test_lines(passed, TITLES, "T")
        self.assertEqual(lines[0], "» T: PASSED - 3 steps: 2 with their element, 1 needs none · 3 corrections by the "
                                   "supervisor · 1 step healed in the run · no model asked · 5.0s · output T.robot")
        self.assertEqual(lines[1], "!! fixed [Run test] step 6 healed in the run: #a → #b (same text)")
        self.assertEqual(len(lines), 2)

    def test_the_local_model_is_counted_apart_from_claude(self):
        report = {"out": "x", "seconds": 3, "stages": {}, "robot": {"result": "PASS"},
                  "claude_usage": {"calls": 1, "total_tokens": 2859},
                  "model_usage": {"by_backend": {"claude": {"calls": 1, "total_tokens": 2859}}}}
        self.assertNotIn("local model", plain_log.test_lines(report, TITLES, "T")[0])
        report["model_usage"]["by_backend"]["local"] = {"calls": 2, "total_tokens": 500}
        self.assertIn("Claude 2,859 tokens · local model 500 tokens", plain_log.test_lines(report, TITLES, "T")[0])

    def test_a_failed_run_names_its_step_and_why(self):
        failed = {"out": "x", "seconds": 3, "robot": {"result": "FAIL", "failure": {"label": "5", "message": "timed out"}},
                  "stages": {}, "claude_usage": {}, "model_usage": {}}
        lines = plain_log.test_lines(failed, TITLES, "T")
        self.assertIn("T: FAILED at step 5", lines[0])
        self.assertEqual(lines[1], "!! failed [Run test] timed out")

    def test_a_discovery_round(self):
        line = plain_log.discovery_line({"round": 2, "result": "PASS", "label": "6", "next": None,
                                         "why": "still not built: a person is needed"})
        self.assertEqual(line, "» Discovery round 2 - step 6 passed: still not built: a person is needed (stopped)")


class InTheOrchestrator(unittest.TestCase):

    def test_the_stage_line_then_the_new_supervisor_items_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = write(tmp, "capability_plan.json", {"test_mapping": [{"capability": "A"}, {"capability": "B"}]})
            check = {"stage": "plan", "findings": [{"step": 2, "kind": "k", "problem": "p"}],
                     "applied": [{"step": 2, "kind": "k", "result": "renamed"}]}
            context = {"logs": Path(tmp), "build": "b1", "paths": {"plan": plan},
                       "args": orchestrator.argparse.Namespace(framework="shop", framework_targets="playwright-ts"),  # RUL-25
                       "report": {"stages": {"plan": {"seconds": 2.0, "status": "OK"}},
                                  "supervisor": {"checks": [check], "warnings": ["plan: 2 fix round(s) are used"]}}}
            out = io.StringIO()
            with redirect_stdout(out):
                orchestrator.print_plain_stage(context, "plan")
                orchestrator.print_plain_stage(context, "plan")
            lines = out.getvalue().strip().splitlines()
            self.assertEqual(lines[:3], ["» Plan steps: 2 steps planned as 2 page methods",
                                         "!! fixed [Plan steps] step 2: p → renamed",
                                         "!! warning [Plan steps] 2 fix round(s) are used"])
            # said once: the second call has only the stage line, as run again
            self.assertEqual(lines[3:], ["» Plan steps (again, after a correction): 2 steps planned as 2 page methods"])

    def test_new103_the_runs_summary_line_names_the_projects_framework_never_robot_for_playwright(self):
        # the framework is read from its map's title at the first stage line; a report without it says just "Run"
        run = {"mode": "live", "result": "FAIL", "step_counts": {"PASS": 2, "FAIL": 1}, "failure": None}
        for target, title in (("playwright-ts", "Playwright TypeScript"), ("robot", "Robot Framework")):
            context = {"logs": None, "build": "b1", "paths": {}, "report": {"stages": {}, "steps": [], "run_result": run, "seconds": 1, "out": "o"},
                       "args": orchestrator.argparse.Namespace(framework="shop", framework_targets=target)}
            with redirect_stdout(io.StringIO()):
                orchestrator.print_plain_stage(context, "run")
            out = io.StringIO()
            with redirect_stdout(out):
                orchestrator.print_test_summary(context["report"])
            self.assertIn(f"  {title} (live): FAIL - steps: 2 pass, 1 fail", out.getvalue())
            if target != "robot":
                self.assertNotIn("Robot", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            orchestrator.print_test_summary({"steps": [], "stages": {}, "run_result": run, "seconds": 1, "out": "o"})
        self.assertIn("  Run (live): FAIL", out.getvalue())

    def test_a_failing_plain_line_never_stops_a_build(self):
        out = io.StringIO()
        with redirect_stdout(out):
            orchestrator.print_plain_stage({}, "plan")
        self.assertIn("plain log:", out.getvalue())


if __name__ == "__main__":
    unittest.main()
