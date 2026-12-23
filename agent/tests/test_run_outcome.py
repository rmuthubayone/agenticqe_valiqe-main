"""
NEW-124: a failed run says what to do next - Rebuild, Rerun or Find and fix - with a one-line reason from the run's
own evidence. The mapping is one data table (run_outcomes.json) the run, the portal and the report read; evidence
that settles nothing is Find and fix with that evidence; a reason never advises changing the test case.

    python -m unittest discover -s agent/tests -p test_run_outcome.py
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402,F401 - wires discovery_rounds (its OBSERVING_ACTIONS)
import plain_log  # noqa: E402
import run_outcome  # noqa: E402
import run_repair  # noqa: E402


def report(message, label="9", result="FAIL", rounds=None, captured=(), repairs=(), heals=None, scans=(), steps=()):
    """A run's report as the orchestrator writes it (run_result, discovery, heals, the scans the build read)."""
    failure = {"label": label, "step": int(label) if label and label.isdigit() else label, "keyword": "Verify Shown",
               "message": message} if label is not None else {"keyword": "Open Application", "message": message}
    out = {"run_result": {"result": result, "failure": failure if result != "PASS" else None, "steps": list(steps)},
           "scans": list(scans)}
    if rounds is not None or captured or repairs:
        out["discovery"] = {"rounds": rounds or [], "captured": list(captured), "repairs": list(repairs)}
    if heals is not None:
        out["heals"] = heals
    return out


NO_MATCH = ("Error: No element located. step 9: NO_MATCH - no element passes the evidence check; 'DAY CLOSED' is on "
            "no recorded page (fix in test case: the step names no element on the page)")
DISABLED = ("TimeoutError: locator.click: Timeout 30000ms exceeded. Call log: - waiting for locator('role=button') - "
            "locator resolved to <button disabled type=\"submit\">Update limits</button> - attempting click action")
ANSWERED = "Error: Text 'Requires Review' does not contain 'Successful'"


class FromRecordedReports(unittest.TestCase):

    def decide(self, rep, **portal):
        return run_outcome.decide(run_outcome.facts_of(rep), **portal)

    def test_a_page_saved_with_no_heal_or_repair_is_a_rebuild(self):
        rep = report(NO_MATCH, captured=["C:/crawl/app/captured-close-the-day"], rounds=[
            {"round": 1, "label": "9", "result": "FAIL", "why": "the page it stopped on is saved"}],
            scans=["C:/crawl/app/home/scans/1.scan.json"])
        action = self.decide(rep)
        self.assertEqual((action["outcome"], action["action"]), ("rebuild", "rebuild"))
        self.assertIn("captured-close-the-day", action["reason"])
        self.assertNotIn("test case", action["reason"].lower(), "never advises changing the test case")

    def test_a_page_the_build_already_read_is_no_rebuild(self):
        rep = report(NO_MATCH, captured=["C:/crawl/app/captured-close-the-day"],
                     scans=["C:/crawl/app/captured-close-the-day/scans/1.scan.json"])
        action = self.decide(rep)
        self.assertEqual(action["outcome"], "find_and_fix", "the evidence settles nothing: no guess")
        self.assertIn("does not settle", action["reason"])
        self.assertNotIn("fix in test case", action["reason"])

    def test_a_repaired_or_healed_run_is_not_the_saved_page_rule(self):
        repaired = report(NO_MATCH, captured=["C:/crawl/app/captured-x"], repairs=[{"repair": "element"}])
        self.assertNotEqual(self.decide(repaired)["evidence"], "page_saved")
        healed = report(NO_MATCH, heals={"heals": [{"label": "9"}], "applied": [{"label": "9"}]})
        self.assertEqual((self.decide(healed)["outcome"], self.decide(healed)["evidence"]), ("rebuild", "healed"))

    def test_a_disabled_control_is_find_and_fix_whatever_the_round_said(self):
        rep = report(DISABLED, label="14", captured=["C:/crawl/app/captured-limits"],
                     rounds=[{"round": 1, "label": "14", "kind": "step", "result": "FAIL"}])
        action = self.decide(rep)
        self.assertEqual((action["outcome"], action["evidence"]), ("find_and_fix", "kind:state"))
        self.assertIn("reset it, or give the test another value", action["reason"])
        self.assertNotIn("Call log", action["reason"])

    def test_the_application_answering_differently_is_find_and_fix_until_a_needed_test_has_run(self):
        rep = report(ANSWERED, label="8")
        facts = run_outcome.facts_of(rep)
        facts["needs"] = ["F4_Approve_the_request", "F2_Open_the_order"]
        before = run_outcome.decide(facts)
        self.assertEqual(before["outcome"], "find_and_fix")
        self.assertIn("This test needs F4_Approve_the_request and F2_Open_the_order", before["reason"])
        after = run_outcome.decide(facts, ran_since=["F4_Approve_the_request", "Unrelated_test"])
        self.assertEqual((after["outcome"], after["action"], after["ran_since"]),
                         ("rerun", "rerun", ["F4_Approve_the_request"]), "only a test it needs counts")
        self.assertIn("F4_Approve_the_request, which this test needs", after["reason"])
        self.assertEqual(run_outcome.decide(facts, ran_since=["Unrelated_test"])["outcome"], "find_and_fix")

    def test_a_timeout_and_an_application_down_for_a_moment_are_reruns(self):
        self.assertEqual(self.decide(report("the run was stopped", result="TIMEOUT"))["outcome"], "rerun")
        down = self.decide(report("page.goto: net::ERR_CONNECTION_REFUSED at http://127.0.0.1:9/", label="1"))
        self.assertEqual((down["outcome"], down["evidence"]), ("rerun", "kind:flaky"))
        self.assertEqual(run_repair.message_kind("503 Service Unavailable")[0], "flaky")

    def test_sign_in_and_setup_failures_are_find_and_fix(self):
        rep = report(ANSWERED, label="4", steps=[{"step": 4, "keyword": None, "status": "FAIL", "in": "Sign In"}])
        self.assertEqual(self.decide(rep)["evidence"], "sign_in")
        setup = self.decide(report("Suite setup failed: browser could not start", label=None))
        self.assertEqual((setup["outcome"], setup["evidence"]), ("find_and_fix", "setup"))

    def test_pages_changed_since_the_build_is_a_rebuild_the_portal_knows(self):
        rep = report("Error: something new", label="3")
        self.assertEqual(self.decide(rep)["outcome"], "find_and_fix")
        action = self.decide(rep, pages_changed=["orders-list"])
        self.assertEqual((action["outcome"], action["evidence"]), ("rebuild", "pages_changed"))
        self.assertIn("orders-list", action["reason"])

    def test_a_passed_run_or_a_failed_build_has_none(self):
        self.assertIsNone(run_outcome.next_action(report("", result="PASS")))
        self.assertIsNone(run_outcome.next_action({**report(ANSWERED), "error": "plan: no steps"}))

    def test_a_stored_action_is_decided_again_from_its_facts(self):
        facts = run_outcome.facts_of(report(ANSWERED, label="8"))
        facts["needs"] = ["F4_Approve_the_request"]
        stored = json.loads(json.dumps(run_outcome.decide(facts)))       # as the summary keeps it
        self.assertEqual(run_outcome.again(stored, ran_since=["F4_Approve_the_request"])["outcome"], "rerun")
        self.assertEqual(run_outcome.again({"title": "Old"}), {"title": "Old"}, "an action without facts is kept")


class TheTable(unittest.TestCase):

    def test_every_rule_names_a_known_outcome_and_the_last_settles_anything(self):
        t = run_outcome.table()
        self.assertTrue(all(r["outcome"] in t["outcomes"] for r in t["rules"]))
        self.assertEqual(t["rules"][-1]["evidence"], "any")
        self.assertEqual({o["action"] for o in t["outcomes"].values()}, {"rebuild", "rerun", None})
        for rule in t["rules"]:
            for text in (rule["reason"], rule.get("reason_many") or ""):
                self.assertNotIn("test case to", text.lower())
                self.assertNotIn("rewrite", text.lower())

    def test_the_mapping_is_data(self):
        saved = run_outcome.table()["rules"]
        try:
            run_outcome.table()["rules"] = [{"evidence": "any", "outcome": "rerun", "reason": "always {step}"}]
            self.assertEqual(run_outcome.decide(run_outcome.facts_of(report(ANSWERED, label="2")))["reason"],
                             "always 2")
        finally:
            run_outcome.table()["rules"] = saved

    def test_the_notice_words(self):
        self.assertEqual(run_outcome.notice_line([{"title": "Rebuild"}]), "Next: Rebuild")
        self.assertEqual(run_outcome.notice_line([{"title": "Rerun"}, {"title": "Find and fix"}, {"title": "Rerun"}]),
                         "Next: Rerun 2, Find and fix 1")
        self.assertEqual(run_outcome.notice_line([None]), "")


class FromTheTestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="run_outcome_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def case(self, name, objective="", preconditions=(), steps=()):
        path = self.tmp / "cases" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": name, "objective": objective, "preconditions": list(preconditions),
                                    "steps": list(steps)}), encoding="utf-8")
        return path

    def test_the_tests_it_needs_are_only_those_its_own_preconditions_name(self):
        self.case("F2-A1_Open_the_order")
        self.case("F3-B4_Approve_the_request")
        self.case("F9-C1_Unrelated", steps=["mentions F2-A1"])
        mine = self.case("F2-A3_Check_the_order", objective="After the approval (F3-B4) the order shows.",
                         preconditions=["The reference is the one F2-A1 read."],
                         steps=["Open F9-C1 page"])
        facts = run_outcome.facts_of(report(ANSWERED, label="8"), test_case_file=mine)
        self.assertEqual(sorted(facts["needs"]), ["F2-A1_Open_the_order", "F3-B4_Approve_the_request"],
                         "its steps never name a dependency")

    def test_a_test_that_changes_data_warns_before_a_rerun(self):
        out = self.tmp / "out"
        out.mkdir()
        (out / "test_case.expanded.json").write_text(json.dumps({"steps": [
            {"step": 1, "action": "Click", "description": "Click on the \"Close the shift\" button"},
            {"step": 2, "action": "Verify", "description": "Verify \"Day closed\" is shown"}]}), encoding="utf-8")
        (out / "step_plan.json").write_text(json.dumps({"steps": []}), encoding="utf-8")
        import discovery_rounds
        saved = discovery_rounds.never_repeat_phrases
        discovery_rounds.never_repeat_phrases = lambda library: ["close the shift"]
        try:
            facts = run_outcome.facts_of(report("page.goto: net::ERR_CONNECTION_RESET", label="2"), out=out,
                                         library="C:/crawl/app")
        finally:
            discovery_rounds.never_repeat_phrases = saved
        action = run_outcome.decide(facts)
        self.assertEqual(action["outcome"], "rerun")
        self.assertEqual(action["warn"], "This test changes data: running it again will do 'close the shift' again.")
        self.assertIsNone(run_outcome.decide({**facts, "kind": "app"})["warn"], "only a Rerun warns")


class InTheReport(unittest.TestCase):

    def test_the_plain_log_says_the_next_action_never_the_test_cases_rewrite(self):
        rep = report(NO_MATCH, captured=["C:/crawl/app/captured-close-the-day"])
        rep["failure_type"] = {"type": "wording", "title": "Step wording", "step": "9", "what": "cannot be built",
                               "evidence": "", "next": "Rewrite the step as the evidence says."}
        rep["next_action"] = run_outcome.next_action(rep)
        line = plain_log.failure_item(rep, {"run": "Run"})
        self.assertIn("What to do: Rebuild - The run saved the page", line)
        self.assertNotIn("Rewrite the step", line)
        self.assertTrue(plain_log.next_line(rep["next_action"]).endswith(rep["next_action"]["reason"][:40]) or
                        "What to do next: Rebuild" in plain_log.next_line(rep["next_action"]))


if __name__ == "__main__":
    unittest.main()
