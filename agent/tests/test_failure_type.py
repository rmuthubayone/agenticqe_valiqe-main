"""Failure type: page not found vs locator issue vs data issue (failure_type.py), and how the log words them."""

import sys
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import re  # noqa: E402

import failure_type  # noqa: E402
import plain_log  # noqa: E402
import run_outcome  # noqa: E402
import run_repair  # noqa: E402

FUND = "Standard Basic ••••0005 — $20,000.00 available"
# A step plan as the locate stage writes it: the field found, its options without the value.
PLAN = {"steps": [
    {"label": "8", "status": "NO_MATCH", "expected_value": FUND,
     "near_misses": [{"key": "fundFromSelect", "shared_words": 5,
                      "text": "Select an item Gold ••••0001 — $75,000.00 available",
                      "gate": f"requested value '{FUND}' is not present on the element"}],
     "diagnosis": {"fix_in": "scan", "cause": "the option is on no recorded element",
                   "evidence": "x", "suggestion": "y"}},
    {"label": "3", "status": "NO_MATCH", "expected_value": "",
     "diagnosis": {"fix_in": "scan", "cause": "the page the step names is not in the recorded scans",
                   "evidence": "page words: payment", "suggestion": "record that page"}},
    {"label": "5", "status": "NO_MATCH",
     "diagnosis": {"fix_in": "scan", "cause": "the element is blocked (readonly / disabled) in every recorded page state",
                   "evidence": "continueButton: disabled", "suggestion": "record the enabled state"}},
    {"label": "6", "status": "NO_MATCH",
     "diagnosis": {"fix_in": "test case", "cause": "the step has no value", "evidence": "SELECT needs the data",
                   "suggestion": "give the value"}},
    {"label": "7", "status": "NO_MATCH",
     "diagnosis": {"fix_in": "test case", "cause": "likely typo in the element's name",
                   "evidence": "'contnue' ~ 'continue'", "suggestion": "write it as it reads"}},
]}


def run(label, message="No element located", located="NO_MATCH"):
    return {"robot": {"result": "FAIL", "failure": {"label": label, "message": message, "located": located}}}


class RunFailures(unittest.TestCase):

    def test_a_value_the_field_does_not_have_is_a_data_issue(self):
        found = failure_type.explain(run("8"), PLAN)
        self.assertEqual((found["type"], found["title"], found["step"]), ("data", "Data issue", "8"))
        self.assertIn("found 'fundFromSelect'", found["evidence"])
        self.assertIn("does not show 'Standard Basic", found["evidence"])
        self.assertIn("on no page recorded or captured so far", found["evidence"])
        self.assertIn("Look at the test data", found["next"])

    def test_the_live_page_confirms_it(self):
        live = "Select an item Gold ••••0001 — $75,000.00 available Basic ••••0001 — $5,000.00 available"
        self.assertIn("the page as the run saw it does not show it either",
                      failure_type.explain(run("8"), PLAN, live)["evidence"])

    def test_a_page_the_crawl_lacks_is_page_not_found(self):
        found = failure_type.explain(run("3"), PLAN)
        self.assertEqual((found["type"], found["title"]), ("page", "Page not found"))
        self.assertIn("payment", found["evidence"])

    def test_an_element_that_cannot_be_used_is_a_locator_issue(self):
        self.assertEqual(failure_type.explain(run("5"), PLAN)["type"], "locator")
        again = failure_type.explain(run("9", "TimeoutError: locator.waitFor: strict mode violation: resolved to 2 elements",
                                         located="MATCH"), PLAN)
        self.assertEqual((again["type"], again["title"]), ("locator", "Locator issue"))
        self.assertIn("two elements match", again["what"])

    def test_the_other_kinds(self):
        self.assertEqual(failure_type.explain(run("6"), PLAN)["type"], "data", "no value to select: the test data")
        self.assertEqual(failure_type.explain(run("7"), PLAN)["type"], "wording")
        self.assertEqual(failure_type.explain(run("2", "Variable '${X}' not found", "MATCH"), PLAN)["type"], "code")
        self.assertEqual(failure_type.explain(run("2", "'A' should be 'B'", "MATCH"), PLAN)["type"], "application")
        self.assertEqual(failure_type.explain(run("2", "something odd", "MATCH"), PLAN)["type"], "other")

    def test_a_step_on_a_page_not_recorded_yet_is_no_data_or_wording_issue(self):
        # NEW-104: 'Verify "Set up alerts" is shown' located nowhere, a near miss sharing two words: it was "Data issue
        # ... the test data does not match the application" (and the step's diagnosis "fix in test case")
        entry = {"label": "24", "status": "NO_MATCH", "expected_value": "Set up alerts",
                 "description": "Verify \"Set up alerts\" is shown",
                 "near_misses": [{"key": "alertsLink", "shared_words": 2, "text": "Shop alerts set",
                                  "gate": "requested value 'Set up alerts' is not present on the element"}],
                 "diagnosis": {"fix_in": "test case", "cause": "the step names no element on the page",
                               "evidence": "x", "suggestion": "y"}}
        plan = {"steps": [entry]}
        found = failure_type.explain(run("24"), plan, "Step 3 of 4 Set up alerts Continue")
        self.assertEqual(found["type"], "page")
        self.assertTrue(found["what"].startswith("Page not recorded yet"), found["what"])
        self.assertIn("saved for the next build", found["what"])
        self.assertNotIn("Change the test data", found["next"])
        # the page the run stopped on does not show it either: the data, as before
        self.assertEqual(failure_type.explain(run("24"), plan, "Step 3 of 4 Review Continue")["type"], "data")
        # the locate stage's new diagnosis, with no captured page: the page state not recorded, before the near miss
        entry["diagnosis"] = {"fix_in": "scan", "cause": "the value to verify is on no recorded element",
                              "evidence": "'Set up alerts' is in none of the scans", "suggestion": "record it"}
        self.assertEqual(failure_type.explain(run("24"), plan)["type"], "page")

    def test_a_disabled_control_is_the_pages_state(self):
        # NEW-118: the run found the button by its name, disabled - not a locator issue, never the test case
        found = failure_type.explain(run("4", "TimeoutError: locator.click: Timeout 30000ms exceeded. Call log: - "
                                              "locator resolved to <button disabled type=\"submit\">Save</button> - "
                                              "attempting click action", "MATCH"), PLAN)
        self.assertEqual((found["type"], found["title"]), ("state", "Page state"))
        self.assertIn("the control is there but disabled", found["what"].lower())
        self.assertIn("Check the data the test starts from", found["next"])
        self.assertNotIn("test case", found["what"])

    def test_a_pass_has_no_failure_type(self):
        self.assertIsNone(failure_type.explain({"robot": {"result": "PASS"}}, PLAN))


class BuildFailures(unittest.TestCase):

    def test_a_step_make_concrete_could_not_map_is_page_not_found(self):
        report = {"error": "abstract steps need a person's decision: 4", "failure": {"stage": "expand", "steps": [{
            "step": 6, "blocking": True, "cause": "abstract step 4 of the test case: Claude asks: which page takes the card?"}]}}
        found = failure_type.explain(report)
        self.assertEqual((found["type"], found["step"]), ("page", 6))
        self.assertIn("Make concrete could not map the step", found["what"])

    def test_test_data_wording_and_stage_failures(self):
        data = {"error": "e", "failure": {"stage": "expand", "steps": [
            {"step": 2, "blocking": True, "needs_data": True, "fix_in": "test data", "cause": "which email?"}]}}
        self.assertEqual(failure_type.explain(data)["type"], "data")
        wording = {"error": "e", "failure": {"stage": "plan", "steps": [
            {"step": 2, "blocking": True, "fix_in": "test case", "cause": "no action word"}]}}
        self.assertEqual(failure_type.explain(wording)["type"], "wording")
        self.assertEqual(failure_type.explain({"error": "x", "failure": {"stage": "locate", "steps": []}})["type"], "locator")
        self.assertEqual(failure_type.explain({"error": "x", "failure": {"stage": "generate", "steps": []}})["type"], "code")


class InTheLog(unittest.TestCase):

    def test_the_log_names_the_type_and_what_to_do(self):
        report = {"out": "x", "seconds": 3, "stages": {}, "claude_usage": {}, "model_usage": {},
                  "robot": {"result": "FAIL", "failure": {"label": "8"}},
                  "failure_type": failure_type.explain(run("8"), PLAN)}
        # One "failed" attention item: the type, what it means, the evidence and what to do.
        item = next(line for line in plain_log.test_lines(report, {}, "P4-F01") if line.startswith("!! failed"))
        self.assertTrue(item.startswith("!! failed [run] Data issue at step 8: The step's field was found, but"), item)
        self.assertIn("Evidence: found 'fundFromSelect'", item)
        self.assertIn("What to do: Look at the test data", item)

    def test_a_stopped_build_that_will_be_continued_says_so(self):
        report = {"out": "x", "seconds": 3, "stages": {}, "claude_usage": {}, "model_usage": {},
                  "error": "e", "partial": {"until_step": 5, "of": 11, "failed_step": 6, "suite": "s.robot", "run": "PASS"},
                  "failure_type": {"type": "page", "title": "Page not found", "step": 6, "what": "w", "evidence": "ev",
                                   "next": "n"}}
        self.assertIn("What to do: if a discovery run follows, let it capture the next page; otherwise crawl or record",
                      "\n".join(plain_log.test_lines(report, {}, "T")))


# Advice to change the step or the test case (the owner's rule: never advised). Not across a " - ": "Find and fix -
# Step 4: ..." is an outcome's title and its reason.
CHANGE_THE_TEST = re.compile(r"\b(?:re-?write|re-?word|rephrase|change|edit|correct|update|fix)\b[^.;-]{0,40}"
                             r"\b(?:step|test case)\b", re.I)
# How to write a step: a guide pointer, "write it as it reads", "name the element with ...", "quote ...", "use an
# action word ...", "give the value ...", "word the two steps ...".
WRITING_ADVICE = re.compile(r"TEST_CASE_GUIDE|\bwrite\b|\bword\b|re-?word|rephrase|\bquote\b|\bname (?:the|it|some)|"
                            r"say what|give the value|start the step|action word|as it reads|on-screen words|own text|"
                            r"accessible name|step's text", re.I)


class NextStepFromTheTable(unittest.TestCase):
    """NEW-129: every failure kind's stored next step is the outcome table's, and none advises changing the test."""

    def test_no_kind_advises_changing_the_step_or_the_test_case(self):
        for kind in failure_type.TITLES:
            then = failure_type.next_step(kind)
            self.assertEqual(then, run_outcome.table()["failure_types"][kind])
            self.assertIsNone(CHANGE_THE_TEST.search(then), (kind, then))

    def test_a_step_the_build_cannot_read_keeps_its_wording(self):
        wording = {"error": "e", "failure": {"stage": "plan", "steps": [
            {"step": 2, "blocking": True, "fix_in": "test case", "cause": "no action word"}]}}
        found = failure_type.explain(wording)
        self.assertEqual(found["next"], run_outcome.table()["failure_types"]["wording"])
        self.assertNotIn("Rewrite", found["next"])
        self.assertIn("the test case stays as it is", found["next"])

    def test_a_failed_runs_stored_next_step_is_its_next_action(self):
        disabled = ("TimeoutError: locator.click: Timeout 30000ms exceeded. Call log: - locator resolved to "
                    "<button disabled type=\"submit\">Save</button> - attempting click action")
        for message in (disabled, "Error: Text 'Done' does not contain 'Saved'", "No keyword with name 'Open It'"):
            report = run("4", message, "MATCH")
            report["failure_type"] = failure_type.explain(report, PLAN)
            report["next_action"] = run_outcome.next_action(report)
            failure_type.follow(report)
            self.assertEqual(report["failure_type"]["next"], run_outcome.action_words(report["next_action"]))
            self.assertTrue(report["failure_type"]["next"].startswith(report["next_action"]["title"] + " - "))
            self.assertIsNone(CHANGE_THE_TEST.search(report["failure_type"]["next"]), report["failure_type"]["next"])
            # the log says the same next step (plain_log reads the same words)
            item = next(line for line in plain_log.test_lines(dict(report, out="x", seconds=1, stages={},
                                                                         claude_usage={}, model_usage={}), {}, "T")
                        if line.startswith("!! failed"))
            self.assertIn("What to do: " + report["failure_type"]["next"][:60], item)

    def test_a_step_found_nowhere_says_the_tables_next_step_never_its_rewrite(self):
        # the plain log's grouped "no element" warnings: a test-case diagnosis keeps its hint in step_plan.json only
        report = {"steps": [{"label": "7", "status": "NO_MATCH", "diagnosis": PLAN["steps"][4]["diagnosis"]},
                            {"label": "3", "status": "NO_MATCH", "diagnosis": PLAN["steps"][1]["diagnosis"]}]}
        lines = plain_log.missing_step_items(report, {})
        self.assertIn("What to do: " + run_outcome.table()["failure_types"]["wording"], lines[0])
        self.assertNotIn("write it as it reads", lines[0])
        self.assertNotIn("(in the test case)", lines[0])
        self.assertIn("What to do (in the scan): record that page", lines[1])

    def test_the_builds_own_diagnoses_store_no_writing_advice(self):
        # step_plan.json's and the build report's suggestions: a step the build cannot read stores the table's next
        # step (locator_diagnose.make_diagnosis), the others say what the build or the crawl does - never how to
        # write the step (no guide pointer, no "write it as it reads on screen", no "name the element ...")
        import ast
        import orchestrator
        import local_Agent
        import locator_diagnose as ld
        wording = run_outcome.failure_next("wording")
        self.assertEqual(ld.make_diagnosis(ld.FIX_TEST_CASE, "c", "e", "write it as it reads on screen")["suggestion"],
                         wording)
        vocabulary = ld.ScanVocabulary([{"key": "submit", "text": "Submit order", "selectors": []}], [])
        typo = ld.diagnose_quoted_text("Submti order", vocabulary, "quoted text")
        self.assertEqual((typo["fix_in"], typo["suggestion"]), (ld.FIX_TEST_CASE, wording))
        self.assertIn("submit order", typo["evidence"].lower())          # the fact stays: what is recorded instead
        stopped = orchestrator.failure_report({"stages": {}}, {}, "test case: ...", [2])
        self.assertEqual(stopped["steps"][0]["suggestion"], wording)
        # a keyword name the model copied blocks as the pipeline's (code names it: local_Agent.misnamed_steps), so the
        # stopped build's failure type is not "Step wording", and its stored next step is the table's
        copied = local_Agent.plan_failure_report([(1, ['step 4: capability "Verify X" is the step text copied'])], 1)
        self.assertEqual((copied["steps"][0]["fix_in"], copied["steps"][0]["suggestion"]),
                         ("pipeline", local_Agent.NAMED_BY_CODE))
        kind = failure_type.explain({"error": "plan failed", "failure": {"stage": "plan", "steps": copied["steps"]}})
        self.assertEqual((kind["type"], kind["next"]), (failure_type.CODE, failure_type.next_step(failure_type.CODE)))
        suggestions = [entry[3] for entry in local_Agent.PLAN_ERROR_CAUSES]
        source = (Path(_SRC) / "locator_diagnose.py").read_text(encoding="utf-8")
        for call in ast.walk(ast.parse(source)):
            if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "make_diagnosis" and len(call.args) > 3:
                self.assertNotEqual(getattr(call.args[0], "id", ""), "FIX_TEST_CASE",
                                    ast.get_source_segment(source, call))
                suggestions += [node.value for node in ast.walk(call.args[3])
                                if isinstance(node, ast.Constant) and isinstance(node.value, str)]
        self.assertGreater(len(suggestions), 15)
        for text in suggestions:
            self.assertIsNone(WRITING_ADVICE.search(text), text)
            self.assertIsNone(CHANGE_THE_TEST.search(text), text)

    def test_a_stopped_build_keeps_its_kinds_next_step(self):
        report = {"error": "x", "failure": {"stage": "locate", "steps": []}}
        report["failure_type"] = failure_type.explain(report)
        report["next_action"] = None
        failure_type.follow(report)
        self.assertEqual(report["failure_type"]["next"], run_outcome.table()["failure_types"]["locator"])


def disabled_save(tag='<button disabled type="submit">'):
    return ("TimeoutError: locator.click: Timeout 30000ms exceeded. Call log: - waiting for locator('role=button') - "
            f"locator resolved to {tag}Save</button> - attempting click action")


# A run that typed a value into a field (step 3), then found Save disabled (step 5).
TYPED = {"steps": [
    {"label": "3", "status": "MATCH", "action_type": "INPUT",
     "element": {"key": "quantityInput", "tag": "input", "accessible_name": "Quantity",
                 "attributes": {"id": "quantity", "type": "text"}}},
    {"label": "4", "status": "MATCH", "action_type": "CLICK",
     "element": {"key": "notesTab", "tag": "button", "text": "Notes", "attributes": {"id": "notes"}}},
    {"label": "5", "status": "MATCH", "action_type": "CLICK",
     "element": {"key": "saveButton", "tag": "button", "text": "Save", "attributes": {"id": "save"}}},
]}


def live_page(invalid="true"):
    """The page the run stopped on, as the run captured it (the recorder's spelling)."""
    quantity = {"tag": "input", "accessibleName": "Quantity", "attributes": {"id": "quantity", "type": "text"}}
    if invalid is not None:
        quantity["attributes"]["aria-invalid"] = invalid
    return {"elements": [{"element": quantity},
                         {"element": {"tag": "button", "text": "Save", "attributes": {"id": "save", "disabled": ""}}}]}


class DisabledControls(unittest.TestCase):
    """NEW-136: a control is disabled by its own attribute, and a refused earlier value is named as the cause."""

    def test_only_the_elements_own_disabled_or_aria_disabled_attribute_counts(self):
        kind = lambda tag: run_repair.message_kind(disabled_save(tag))[0]      # noqa: E731
        self.assertEqual(kind('<button disabled type="submit">'), "state")
        self.assertEqual(kind('<button type="submit" disabled="">'), "state")
        self.assertEqual(kind('<div role="button" aria-disabled="true">'), "state")
        # a class word or another attribute's value is styling or text, not the control's state
        self.assertNotEqual(kind('<button class="btn disabled primary">'), "state")
        self.assertNotEqual(kind('<button class="btn disabled">'), "state")
        self.assertNotEqual(kind('<button title="Save stays disabled until valid">'), "state")
        self.assertNotEqual(kind('<button aria-disabled="false" class="disabled">'), "state")
        # a message clipped inside the tag: the attribute still counts, a class word still does not
        self.assertEqual(run_repair.message_kind("locator.click: x - locator resolved to <button disabled")[0], "state")
        self.assertIsNone(run_repair.message_kind('locator.click: x - locator resolved to <button class="btn disabled')[0])
        # Playwright's own words stay the state's
        self.assertEqual(run_repair.message_kind("Error: locator.fill: element is not editable")[0], "state")

    def test_a_value_the_page_refused_earlier_is_named_as_the_cause(self):
        found = failure_type.explain(run("5", disabled_save(), "MATCH"), TYPED, "", live_page())
        self.assertEqual((found["type"], found["step"]), ("state", "5"))
        self.assertIn("step 3", found["what"])
        self.assertIn("'Quantity'", found["what"])
        self.assertIn("step 3", found["next"])
        self.assertNotIn("Check the data the test starts from", found["next"])
        self.assertTrue(found["next"].startswith("Find and fix - "), found["next"])
        self.assertIsNone(CHANGE_THE_TEST.search(found["next"]), found["next"])

    def test_no_refused_field_keeps_the_starting_data_advice(self):
        for live in (live_page(None), live_page("false"), None):
            found = failure_type.explain(run("5", disabled_save(), "MATCH"), TYPED, "", live)
            self.assertEqual(found["next"], run_outcome.table()["failure_types"]["state"])
        # a field marked refused that no earlier step filled names no step
        other = live_page()
        other["elements"][0]["element"]["attributes"]["id"] = "elsewhere"
        self.assertIsNone(run_repair.refused_before(TYPED, other, "5"))
        # a field filled after the failing step is not its cause
        self.assertIsNone(run_repair.refused_before(TYPED, live_page(), "3"))

    def test_the_run_report_the_next_action_and_the_discovery_round_say_the_same(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            (out / "step_plan.json").write_text(json.dumps(TYPED), encoding="utf-8")
            (out / run_repair.LIVE_SCAN).parent.mkdir(parents=True)
            (out / run_repair.LIVE_SCAN).write_text(json.dumps(live_page()), encoding="utf-8")
            report = run("5", disabled_save(), "MATCH")
            report["failure_type"] = failure_type.explain(report, TYPED, "", live_page())
            report["next_action"] = run_outcome.next_action(report, out)
            self.assertEqual((report["next_action"]["outcome"], report["next_action"]["evidence"]),
                             ("find_and_fix", "refused"))
            self.assertEqual(report["failure_type"]["next"], run_outcome.action_words(report["next_action"]))
            failure_type.follow(report)
            self.assertIn("step 3", report["failure_type"]["next"])
            # a discovery round's reason (the plain log's round line) names it too
            self.assertIn("step 3 filled ('Quantity') as refused", run_repair.disabled_why(out, "5"))
            (out / run_repair.LIVE_SCAN).write_text(json.dumps(live_page(None)), encoding="utf-8")
            self.assertEqual(run_repair.disabled_why(out, "5"), run_repair.DISABLED_WHY)
            self.assertEqual(run_outcome.next_action(report, out)["evidence"], "kind:state")


if __name__ == "__main__":
    unittest.main()
