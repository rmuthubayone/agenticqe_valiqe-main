"""
Supervisor (agent/src/supervisor.py): Claude checks a stage's output and
fixes it where the evidence allows. Claude is a stand-in here: no call is
made, nothing of the plan's usage is spent.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_supervisor -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import supervisor  # noqa: E402
import model_backend  # noqa: E402


def element(key, tag="button", role="button", text="", name="", scans=(1,), **extra):
    return {
        "key": key, "tag": tag, "role": role, "text": text, "accessible_name": name or text,
        "placeholder": "", "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
        "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
        "scans": list(scans), "occurrences": [{"scan": s} for s in scans], **extra,
    }


PRICE = element("priceLink", "a", "link", "20,400.00", scans=(1,))
OPTION = element("rewardOption", "li", "option", "$20 (400 points)", scans=(2,))
APPLY = element("applyButton", text="Apply", scans=(2,))
STEPS = [
    {"step": 1, "label": "1", "action": "Type", "action_type": "INPUT",
     "description": 'Type "Secret#1" in the Password field', "data": "Secret#1"},
    {"step": 2, "label": "2", "action": "Click", "action_type": "CLICK",
     "description": "Click on $20 (400 points)", "element": "priceLink", "route_scan": 1},
    {"step": 3, "label": "3", "action": "Click", "action_type": "CLICK", "description": "Click on Apply"},
]


SCAN_1, SCAN_2 = "crawl/product/scans/1.scan.json", "crawl/checkout/scans/1.scan.json"
ROUTE = {
    "mode": "crawl", "library": "crawl", "scans": [SCAN_1, SCAN_2],
    "step_states": [
        {"step": 2, "page": "product", "label": "product", "n": 1, "scan": SCAN_1, "how": "current state"},
        {"step": 3, "closest": [{"page": "checkout", "n": 1, "scan": SCAN_2, "words": ["apply"]}]}],
    "crawl_bindings": [{"step": 2, "scan": SCAN_1, "key": "priceLink", "name": "20,400.00",
                        "element": {"tag": "a", "role": "link", "text": "20,400.00",
                                    "section": {"role": "main"}}}],
}


class Claude:
    """A stand-in for Claude: the findings to answer, and the prompts it was asked."""

    def __init__(self, *findings):
        self.findings = list(findings)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.findings, {"model": "claude-sonnet-5-5", "prompt_tokens": 1000, "output_tokens": 50,
                               "seconds": 1.0}


class Fixture(unittest.TestCase):
    """A test's generated folder: a price tied to a reward option's step, the option a candidate."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.out = Path(self.folder.name) / "test"
        self.out.mkdir()
        self.write("test_case.expanded.json", {"steps": STEPS})
        self.write("test_case.bound.json", {"steps": STEPS})
        self.write("test_case.data.json", {"steps": [{k: v for k, v in s.items() if k not in ("element", "route_scan")}
                                                     for s in STEPS]})
        self.write("route.json", ROUTE)
        self.write("merged_elements.json", {"metadata": {"sources": [
            {"scan": 1, "page": "product", "url": "https://shop.example/p"},
            {"scan": 2, "page": "checkout", "url": "https://shop.example/checkout"}]},
            "elements": [PRICE, OPTION, APPLY]})
        self.write("step_plan.json", {"steps": [
            {"step": 2, "label": "2", "action": "Click", "action_type": "CLICK",
             "description": "Click on $20 (400 points)", "status": "MATCH", "selected_key": "priceLink",
             "element": PRICE, "scan": 1,
             "pre_actions": [{"key": "applyButton", "method": "model", "scan": 1}],
             "rounds": [{"round": "prefilter", "candidates": ["priceLink", "rewardOption"]},
                        {"round": "fallback-1", "candidates": ["applyButton"]}]}]})
        self.write("capability_plan.json", {"pages": [{"name": "Checkout", "components": [{"name": "Checkout",
                   "capabilities": [{"name": "Click Thing", "action_type": "CLICK"}]}]}],
                   "test_mapping": [{"source_step": 2, "action_type": "CLICK", "capability": "Click Thing",
                                     "arguments": {}}]})
        self.write("generated_test.parts.json", {"steps": [], "keywords": [], "locators": [],
                                                 "data": {"PASSWORD": "Secret#1"}})
        self.modes = mock.patch.multiple(supervisor, **{f"SUPERVISE_{s.upper()}": "fix" for s in supervisor.STAGES})
        self.modes.start()
        self.claude = mock.patch.object(supervisor.model_backend, "find_claude", return_value="claude")
        self.claude.start()
        self.use = mock.patch.object(supervisor.model_backend, "activity", return_value={"use": "claude"})
        self.use.start()
        self.log = mock.patch.object(supervisor, "FINDINGS_LOG", Path(self.folder.name) / "findings.jsonl")
        self.log.start()
        # The corrections an applied fix keeps (learning_store.py) go to this test's folder, not the project's.
        self.store = Path(self.folder.name) / "learning"
        # The build has a framework chosen (no framework is a default: its action map is looked up, RUL-25).
        mock.patch.dict(os.environ, {"QE_LEARNING_DIR": str(self.store), "QE_BUILD_FRAMEWORK": "robot"}).start()

    def tearDown(self):
        mock.patch.stopall()
        self.folder.cleanup()

    def write(self, name, data):
        (self.out / name).write_text(json.dumps(data), encoding="utf-8")

    def read(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def check(self, stage, claude, build="b1", fresh=False):
        return supervisor.check(stage, self.out, build=build, fresh=fresh, asker=claude)


class Supervised(Fixture):

    # ---------------- what Claude is shown

    def test_secrets_are_masked_and_fallback_picks_are_no_candidates(self):
        claude = Claude()
        self.check("locate", claude)
        prompt = claude.prompts[0]
        self.assertNotIn("Secret#1", prompt)
        self.assertIn("other    rewardOption", prompt)
        self.assertNotIn("other    applyButton", prompt)          # a fallback round's pick passed no check
        self.assertIn("opens first (model) applyButton", prompt)

    # ---------------- fixes

    def test_the_route_check_shows_each_steps_place_and_tie(self):
        claude = Claude()
        self.check("route", claude)
        prompt = claude.prompts[0]
        self.assertIn("Route states in order (route state, page, its scan): 1 product 1, 2 checkout 1", prompt)
        self.assertIn("placed   route state 1: page product (its state 1), by current state", prompt)
        self.assertIn("tied to  priceLink: a link '20,400.00' in main; in route state 1", prompt)
        self.assertIn("placed   in no crawled state; closest: checkout state 1 (apply)", prompt)
        self.assertIn("placed   none: it runs where the test is", prompt)       # step 1 has no state
        self.assertNotIn("Secret#1", prompt)

    def test_a_value_typed_into_a_password_field_is_masked_by_the_field_not_the_words(self):
        # NEW-142: the field's own type decides, never the step's words
        typed = [{"description": 'Enter "Fake@123" in the access field', "data": "Fake@123",
                  "element": {"key": "accessInput", "type": "password"}}, {"description": 'Click on "Sign In"'}]
        self.assertIn("Fake@123", supervisor.secret_values(typed))
        worded = [{"description": 'Verify "Passcode sent" is shown', "expected_value": "Passcode sent",
                   "element": {"key": "notice", "type": ""}}]
        self.assertNotIn("Passcode sent", supervisor.secret_values(worded))

    def test_the_fix_type_is_an_enum_per_stage_kept_in_data_and_an_unknown_one_is_refused(self):
        import prompts
        for stage, types in prompts.fix_types()["stages"].items():
            enum = supervisor.schema_for(stage)["properties"]["findings"]["items"]["properties"]["fix"]["properties"]["type"]["enum"]
            self.assertEqual(enum, [*types, "none"])
            self.assertEqual(supervisor.FIXES[stage], tuple(types))
        self.assertEqual(supervisor.FIX_STAGE, prompts.fix_types()["changes"])
        unknown = Claude({"step": "2", "kind": "x", "problem": "y", "fix": {"type": "delete_everything"}})
        result = self.check("route", unknown)
        message = result["rejected"][0]["result"]
        self.assertIn("'delete_everything' is not a known fix type", message)
        self.assertIn("unbind, unplace, none", message)
        self.assertEqual(result["applied"], [])
        # the real asker sends the stage's schema
        sent = []
        with mock.patch.object(supervisor.model_backend, "claude_generate",
                               lambda prompt, schema, activity: sent.append(schema) or {"response": '{"findings": []}'}):
            supervisor.ask("p", "plan")
        self.assertEqual(sent[0]["properties"]["findings"]["items"]["properties"]["fix"]["properties"]["type"]["enum"],
                         ["rename", "use_capability", "none"])

    def test_a_cached_verdict_is_of_one_prompt_version_and_one_model(self):
        import prompts
        def key_with(model):
            with mock.patch.object(supervisor.model_backend, "activity", return_value={"use": "claude", "model": model}):
                return supervisor.cache_key("route", "the prompt")

        key = key_with("a-model")
        self.assertEqual(key, key_with("a-model"))
        self.assertNotEqual(key, key_with("another-model"))
        before = prompts.versions()["supervisor_rules"]
        prompts.versions()["supervisor_rules"] = before + 1
        try:
            self.assertNotEqual(key, key_with("a-model"))
        finally:
            prompts.versions()["supervisor_rules"] = before

    def test_a_wrong_tie_is_dropped_and_the_verdict_reused(self):
        claude = Claude({"step": "2", "kind": "wrong element sharing words", "problem": "a price, not the option",
                         "fix": {"type": "unbind"}})
        result = self.check("route", claude)
        self.assertEqual([f["result"] for f in result["applied"]], ["the crawl route's tie dropped"])
        self.assertEqual(self.read("route.json")["crawl_bindings"], [])
        self.assertEqual(self.read("route.json")["step_states"][0]["scan"], SCAN_1)   # its state is kept
        step = next(s for s in self.read("test_case.bound.json")["steps"] if s["label"] == "2")
        self.assertNotIn("element", step)
        self.assertIsNone(result["rerun_from"])                   # the stages after the route have not run yet
        self.assertEqual(result["call"]["prompt_tokens"], 1000)

        # BUG-75: the next build reuses the fixed route: the fixed route is checked (not the old verdict reported
        # again for it), then its own verdict is reused.
        quiet = Claude()
        again = self.check("route", quiet, build="b2")
        self.assertEqual((again["status"], again["findings"], len(quiet.prompts)), ("checked", [], 1))
        third = self.check("route", quiet, build="b3")
        self.assertEqual((third["status"], third["findings"], len(quiet.prompts)), ("reused", [], 1))
        self.assertEqual(len(claude.prompts), 1)

    def test_a_wrong_state_is_dropped_with_its_tie(self):
        claude = Claude({"step": "2", "kind": "wrong page", "problem": "the option is on checkout",
                         "fix": {"type": "unplace"}})
        result = self.check("route", claude)
        self.assertEqual([f["result"] for f in result["applied"]], ["the step's page state and tie dropped"])
        route = self.read("route.json")
        self.assertEqual(route["step_states"][0], {"step": 2, "unplaced": {
            "page": "product", "label": "product", "n": 1, "scan": SCAN_1, "how": "current state"}})
        self.assertEqual(route["crawl_bindings"], [])
        step = next(s for s in self.read("test_case.bound.json")["steps"] if s["label"] == "2")
        self.assertNotIn("route_scan", step)

        not_placed = Claude({"step": "3", "kind": "x", "problem": "y", "fix": {"type": "unplace"}})
        self.assertEqual(self.check("route", not_placed, fresh=True)["applied"][0]["result"], "already in no state")
        nowhere = Claude({"step": "9", "kind": "x", "problem": "y", "fix": {"type": "unplace"}})
        self.assertIn("no such step", self.check("route", nowhere, fresh=True)["rejected"][0]["result"])

    def test_a_run_fix_of_the_route_builds_again_from_merge(self):
        (self.out / "supervisor").mkdir(exist_ok=True)
        self.write("supervisor/run_result.json", {"result": "FAIL", "steps": [
            {"step": 2, "status": "FAIL", "keyword": "Click Thing", "message": "timeout"}]})
        claude = Claude({"step": "2", "kind": "wrong page", "problem": "the option is on checkout",
                         "fix": {"type": "unplace"}})
        result = self.check("run", claude)
        self.assertEqual((len(result["applied"]), result["rerun_from"]), (1, "merge"))     # merge binds the ties

    def test_an_unchanged_output_reuses_its_verdict(self):
        claude = Claude({"step": "2", "kind": "unrelated reveal", "problem": "Apply opens nothing",
                         "fix": {"type": "drop_pre_action", "key": "applyButton"}})
        self.check("locate", claude)
        # An unfixed output made again (locate ran again, same answer) reuses its verdict, nothing is asked.
        plan = self.read("step_plan.json")
        plan["steps"][0]["pre_actions"] = [{"key": "applyButton", "method": "model", "scan": 1}]
        self.write("step_plan.json", plan)
        again = self.check("locate", claude, build="b2")
        self.assertEqual((again["status"], len(claude.prompts)), ("reused", 1))
        logged = [json.loads(line) for line in supervisor.FINDINGS_LOG.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(logged), 1)                          # a reused verdict is not counted again

    def test_a_step_written_as_step_n_is_found(self):
        claude = Claude({"step": "step 2", "kind": "wrong element sharing words", "problem": "a price",
                         "fix": {"type": "unbind"}})
        result = self.check("route", claude)
        self.assertEqual((result["findings"][0]["step"], len(result["applied"])), ("2", 1))

    def test_only_a_checked_candidate_is_chosen(self):
        outside = Claude({"step": "2", "kind": "wrong element", "problem": "not the option",
                          "fix": {"type": "choose", "key": "applyButton"}})
        result = self.check("locate", outside)
        self.assertEqual(result["applied"], [])
        self.assertIn("not one of the step's candidates", result["rejected"][0]["result"])

        inside = Claude({"step": "2", "kind": "wrong element", "problem": "not the option",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        result = self.check("locate", inside, fresh=True)
        self.assertEqual(len(result["applied"]), 1)
        entry = self.read("step_plan.json")["steps"][0]
        self.assertEqual((entry["selected_key"], entry["scan"]), ("rewardOption", 2))
        self.assertNotIn("pre_actions", entry)                    # the earlier element's
        self.assertTrue(entry["reason"].startswith("chosen by the supervisor"))
        # BUG-84: the element checks' state is the step's only while it is chosen - none left for another test.
        import locator_agent
        self.assertEqual((locator_agent.PLACE_ELEMENTS, locator_agent.SCAN_PAGES, locator_agent.FILLED_FORMS),
                         ([], {}, set()))

    def test_report_mode_changes_nothing(self):
        supervisor.SUPERVISE_LOCATE = "report"
        claude = Claude({"step": "2", "kind": "unrelated reveal", "problem": "Apply opens nothing",
                         "fix": {"type": "drop_pre_action", "key": "applyButton"}})
        result = self.check("locate", claude)
        self.assertEqual((len(result["findings"]), result["applied"]), (1, []))
        self.assertIn("pre_actions", self.read("step_plan.json")["steps"][0])

    def test_a_generate_fix_runs_the_build_again_from_the_fixed_stage(self):
        claude = Claude({"step": "2", "kind": "wrong name", "problem": "it picks a reward",
                         "fix": {"type": "rename", "capability": "Click Thing", "name": "Select Reward Option"}})
        result = self.check("generate", claude)
        self.assertEqual(result["rerun_from"], "locate")          # the plan's mapping changed
        self.assertEqual(self.read("capability_plan.json")["test_mapping"][0]["capability"], "Select Reward Option")

        bad = Claude({"step": "2", "kind": "x", "problem": "y", "fix": {"type": "unbind"}})
        result = self.check("generate", bad, fresh=True)
        self.assertIn("not one the generate check may propose", result["rejected"][0]["result"])

    def test_a_fix_is_applied_again_when_its_stage_runs_again(self):
        claude = Claude({"step": "2", "kind": "unrelated reveal", "problem": "Apply opens nothing",
                         "fix": {"type": "drop_pre_action", "key": "applyButton"}})
        self.check("locate", claude)
        # locate runs again in the same build (a later fix round): its output comes back unfixed.
        plan = self.read("step_plan.json")
        plan["steps"][0]["pre_actions"] = [{"key": "applyButton", "method": "model", "scan": 1}]
        self.write("step_plan.json", plan)
        quiet = Claude()
        self.check("locate", quiet, fresh=True)
        self.assertNotIn("pre_actions", self.read("step_plan.json")["steps"][0])

    def test_a_fix_that_cannot_be_applied_again_is_reported(self):
        # BUG-17: an error re-applying an earlier fix was swallowed: the stage's output silently lacked it.
        claude = Claude({"step": "2", "kind": "unrelated reveal", "problem": "Apply opens nothing",
                         "fix": {"type": "drop_pre_action", "key": "applyButton"}})
        self.check("locate", claude)
        plan = self.read("step_plan.json")
        plan["steps"][0].update(step=3, label="3")    # the stage ran again and the step is no longer there
        self.write("step_plan.json", plan)
        result = self.check("locate", Claude(), fresh=True)
        self.assertEqual([f["result"] for f in result["not_reapplied"]], ["no such step"])
        self.assertIn("could not be applied again: step 2 drop_pre_action: no such step", result["warning"])
        self.assertEqual(self.read("supervisor/locate.json")["not_reapplied"][0]["fix"]["type"], "drop_pre_action")

        broken = mock.patch.dict(supervisor.APPLY, {"drop_pre_action": mock.Mock(side_effect=KeyError("steps"))})
        with broken:
            result = self.check("locate", Claude(), fresh=True)
        self.assertIn("KeyError", result["not_reapplied"][0]["result"])

    # ---------------- when Claude cannot check

    def test_off_and_unavailable_are_no_calls(self):
        supervisor.SUPERVISE_PLAN = "off"
        claude = Claude()
        self.assertEqual(self.check("plan", claude)["status"], "off")

        supervisor.model_backend.find_claude.return_value = None
        result = self.check("route", claude)
        self.assertEqual(result["status"], "skipped")
        self.assertIn("not supervised", result["warning"])
        self.assertEqual(claude.prompts, [])

        def limit(prompt):
            raise supervisor.model_backend.ClaudeError("usage limit reached")
        supervisor.model_backend.find_claude.return_value = "claude"
        result = self.check("route", limit)
        self.assertEqual(result["status"], "skipped")
        self.assertIn("usage limit reached", result["warning"])

    def test_a_passed_run_is_not_checked(self):
        (self.out / "supervisor").mkdir(exist_ok=True)
        self.write("supervisor/run_result.json", {"result": "PASS", "steps": []})
        claude = Claude()
        self.assertEqual(self.check("run", claude)["status"], "nothing to check")
        self.assertEqual(claude.prompts, [])


class Pages(Fixture):

    def setUp(self):
        super().setUp()
        self.write("capability_plan.json", {"pages": [
            {"name": "Checkout", "components": [{"name": "Use Your Insider Points",
                                                 "capabilities": [{"name": "Click Reward Option"}]}]},
            {"name": "Application", "components": [{"name": "Application",
                                                    "capabilities": [{"name": "Click Apply Below Pin"}]}]}],
            "test_mapping": [{"source_step": 3, "capability": "Click Apply Below Pin", "action_type": "CLICK"}]})
        plan = self.read("step_plan.json")
        plan["steps"].append({"step": 3, "label": "3", "action": "Click", "action_type": "CLICK",
                              "description": "Click on Apply below the Pin field", "status": "MATCH",
                              "capability": "Click Apply Below Pin", "selected_key": "applyButton",
                              "element": APPLY, "scan": 2, "page": "checkout_begin"})
        self.write("step_plan.json", plan)
        self.write("page_types.json", {"site_checkout_begin": "Checkout"})

    def test_a_keyword_is_moved_to_the_page_its_steps_run_on(self):
        claude = Claude({"step": "3", "kind": "keyword on another page", "problem": "its element is on Checkout",
                         "fix": {"type": "move_keyword", "capability": "Click Apply Below Pin", "name": "Checkout"}})
        result = self.check("pages", claude)
        self.assertIn("its element is on a 'Checkout' page", claude.prompts[0])
        self.assertEqual(result["applied"][0]["result"], "moved from 'Application' to 'Checkout'")
        pages = {page["name"]: page for page in self.read("capability_plan.json")["pages"]}
        self.assertNotIn("Application", pages, "an emptied page is left out")
        checkout = {c["name"]: [x["name"] for x in c["capabilities"]] for c in pages["Checkout"]["components"]}
        self.assertEqual(checkout["Checkout"], ["Click Apply Below Pin"])
        self.assertIsNone(result["rerun_from"], "generate comes next anyway")

    def test_a_fix_that_undoes_the_previous_rounds_fix_is_not_applied_and_the_step_is_unsettled(self):
        # NEW-143: round 1 moves step 3's keyword to Checkout; round 2 would move it back - not applied
        plan = self.read("capability_plan.json")
        plan["pages"][1]["components"][0]["capabilities"].append({"name": "Read Total"})
        self.write("capability_plan.json", plan)
        move = lambda page: Claude({"step": "3", "kind": "keyword on another page",       # noqa: E731
                                    "problem": f"its element is on {page}",
                                    "fix": {"type": "move_keyword", "capability": "Click Apply Below Pin",
                                            "name": page}})
        first = self.check("pages", move("Checkout"))
        self.assertEqual(first["applied"][0]["result"], "moved from 'Application' to 'Checkout'")
        moved = self.read("capability_plan.json")
        back = self.check("pages", move("Application"), fresh=True)
        self.assertEqual(back["applied"], [])
        self.assertTrue(back["rejected"][0]["unsettled"])
        self.assertIn("undoes the fix of an earlier round for step 3", back["rejected"][0]["result"])
        self.assertEqual(self.read("capability_plan.json"), moved, "the output is left as round 1 made it")
        fixes = self.read("supervisor/corrections.json")["fixes"]
        self.assertEqual([f["fix"]["name"] for f in fixes], ["Checkout"])
        # the build's supervision step (it reads the check's result) records it; the build report lists the step as
        # unsettled: proposed, not applied
        import argparse
        import build_supervision
        import build_report
        report = {}
        context = {"report": report, "out": str(self.out), "logs": Path(self.folder.name), "build": "b1",
                   "args": argparse.Namespace(suite="generated_test", fresh=False)}
        with mock.patch.object(build_supervision, "run_logged", return_value=0),                 contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(build_supervision.supervise(context, "pages"))
        self.assertEqual([(f["step"], f["fix"], f.get("unsettled")) for f in report["supervisor"]["not_applied"]],
                         [("3", "move_keyword", True)])
        build_report.add_step_summary(report, self.out / "step_plan.json")
        step = next(s for s in report["steps"] if s["label"] == "3")
        self.assertTrue(step["proposed"]["unsettled"])
        self.assertIn("unsettled", step["proposed"]["reason"])
        self.assertNotIn("proposed", next(s for s in report["steps"] if s["label"] == "2"))
        # a different move of the same step (not back to where it was) is applied as before
        third = self.check("pages", Claude({"step": "3", "kind": "k", "problem": "p", "fix": {
            "type": "move_keyword", "capability": "Read Total", "name": "Checkout"}}), fresh=True)
        self.assertEqual(len(third["applied"]), 1)

    def test_only_to_a_page_of_the_plan_and_from_generate_with_a_rebuild(self):
        nowhere = Claude({"step": "3", "kind": "x", "problem": "y",
                          "fix": {"type": "move_keyword", "capability": "Click Apply Below Pin", "name": "Payment"}})
        self.assertIn("not one of the plan's pages", self.check("pages", nowhere)["rejected"][0]["result"])
        moved = Claude({"step": "3", "kind": "x", "problem": "y",
                        "fix": {"type": "move_keyword", "capability": "Click Apply Below Pin", "name": "Checkout"}})
        self.assertEqual(self.check("generate", moved, fresh=True)["rerun_from"], "generate")


class NoElement(Fixture):
    """A step the locator left without an element: Claude can choose one of its candidates."""

    def setUp(self):
        super().setUp()
        plan = self.read("step_plan.json")
        entry = plan["steps"][0]
        for field in ("selected_key", "element", "scan", "pre_actions"):
            entry.pop(field)
        entry.update(status="NO_MATCH", reason="the model found none")
        self.write("step_plan.json", plan)
        self.write("generated_test.parts.json", {
            "steps": [{"step": 2, "action": "Click", "keyword": "Click Thing", "page": "Checkout", "arguments": []}],
            "keywords": [{"name": "Click Thing", "lines": ["Fail    No element located."]}], "locators": [],
            "data": {}})

    def test_locate_shows_it_and_chooses_a_candidate(self):
        claude = Claude({"step": "2", "kind": "missed element", "problem": "the option is listed",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        result = self.check("locate", claude)
        self.assertIn("chosen   none: the generated keyword only fails", claude.prompts[0])
        self.assertIn("other    rewardOption", claude.prompts[0])
        self.assertEqual(len(result["applied"]), 1)
        self.assertEqual(self.read("step_plan.json")["steps"][0]["selected_key"], "rewardOption")

    def test_generate_chooses_a_candidate_and_the_build_runs_again(self):
        claude = Claude({"step": "2", "kind": "no locator", "problem": "the option is listed",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        result = self.check("generate", claude)
        self.assertIn("other    rewardOption", claude.prompts[0])
        self.assertEqual((len(result["applied"]), result["rerun_from"]), (1, "pages"))

    def test_a_state_check_not_generated_gets_no_element(self):
        # BUG-02: the locator reports a state check with no generated check as not automated; choosing an
        # element for it would make it a visibility check again, passing whatever the state.
        plan = self.read("step_plan.json")
        plan["steps"][0].update(action="Verify", action_type="VERIFY", verify_kind="hidden", status="UNSUPPORTED",
                                description="Verify the $20 (400 points) option is not displayed",
                                state_element={"key": "priceLink", "scan": 1, "text": "20,400.00"})
        self.write("step_plan.json", plan)
        claude = Claude({"step": "2", "kind": "missed element", "problem": "the option is listed",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        import locator_agent
        with mock.patch.dict(locator_agent.VERIFY_STATES, generated=()):     # a catalog without the check (GAP-02)
            result = self.check("locate", claude)
        self.assertEqual(result["applied"], [])
        self.assertIn("is hidden is not generated yet", result["rejected"][0]["result"])
        entry = self.read("step_plan.json")["steps"][0]
        self.assertEqual(entry["status"], "UNSUPPORTED")
        self.assertNotIn("element", entry)

        with mock.patch.dict(locator_agent.VERIFY_STATES, generated=("hidden",)):
            result = self.check("locate", claude, fresh=True)
        self.assertEqual(len(result["applied"]), 1, "chosen once the state's check is generated")

    def test_a_negated_value_check_gets_no_element(self):
        # BUG-02: an element chosen for "the status is not ..." would be checked for showing the value.
        plan = self.read("step_plan.json")
        plan["steps"][0].update(action="Verify", action_type="VERIFY", verify_kind="negated", status="UNSUPPORTED",
                                description='Verify the $20 (400 points) option is not "Sold out"',
                                expected_value="Sold out")
        self.write("step_plan.json", plan)
        claude = Claude({"step": "2", "kind": "missed element", "problem": "the option is listed",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        import locator_agent
        with mock.patch.dict(locator_agent.VERIFY_STATES, generated=()):     # a catalog without the check (GAP-02)
            result = self.check("locate", claude)
        self.assertEqual(result["applied"], [])
        self.assertIn("a check that 'Sold out' is not shown is not generated yet", result["rejected"][0]["result"])
        entry = self.read("step_plan.json")["steps"][0]
        self.assertEqual(entry["status"], "UNSUPPORTED")
        self.assertNotIn("element", entry)

    def test_a_negated_value_check_is_not_judged_by_showing_the_value(self):
        # GAP-48: when the check is generated, the element is the one the step names, not one that shows the value.
        plan = self.read("step_plan.json")
        plan["steps"][0].update(action="Verify", action_type="VERIFY", verify_kind="negated", status="UNSUPPORTED",
                                description='Verify the $20 (400 points) option is not "Sold out"', expected_value="Sold out")
        self.write("step_plan.json", plan)
        claude = Claude({"step": "2", "kind": "missed element", "problem": "the option is listed",
                         "fix": {"type": "choose", "key": "rewardOption"}})
        import locator_agent
        with mock.patch.dict(locator_agent.VERIFY_STATES, generated=("negated", "hidden")):
            result = self.check("locate", claude)
        self.assertEqual(len(result["applied"]), 1, result)

    def test_no_match_on_it_changes_nothing_and_runs_nothing_again(self):
        claude = Claude({"step": "2", "kind": "no locator", "problem": "the keyword only fails",
                         "fix": {"type": "no_match"}})
        before = self.read("step_plan.json")
        result = self.check("generate", claude)
        self.assertIn("already without an element", result["applied"][0]["result"])
        self.assertIsNone(result["rerun_from"])
        self.assertEqual(self.read("step_plan.json"), before)


class Undo(Fixture):

    def test_an_undone_fix_is_not_applied_again_and_its_stage_is_made_again(self):
        plan = self.read("step_plan.json")
        plan["metadata"] = {"built_from": {"test_case_sha256": "x"}}
        self.write("step_plan.json", plan)
        claude = Claude({"step": "2", "kind": "unrelated reveal", "problem": "Apply opens nothing",
                         "fix": {"type": "drop_pre_action", "key": "applyButton"}})
        self.check("locate", claude)
        self.assertNotIn("pre_actions", self.read("step_plan.json")["steps"][0])

        undone = supervisor.undo(self.out, "2")
        self.assertEqual([f["fix"]["type"] for f in undone], ["drop_pre_action"])
        self.assertNotIn("built_from", self.read("step_plan.json")["metadata"], "the next build locates again")

        # The next build's step plan (made again) keeps the click: the reused verdict does not drop it.
        plan = self.read("step_plan.json")
        plan["steps"][0]["pre_actions"] = [{"key": "applyButton", "method": "model", "scan": 1}]
        self.write("step_plan.json", plan)
        result = self.check("locate", claude, build="b2", fresh=True)
        self.assertIn("pre_actions", self.read("step_plan.json")["steps"][0])
        self.assertIn("undone by you", result["rejected"][0]["result"])
        self.assertEqual(supervisor.undo(self.out, "99"), [])

    def test_choose_keeps_the_page_state_timeline(self):
        late = element("lateOption", "li", "option", "$20 (400 points)", scans=(1,))
        merged = self.read("merged_elements.json")
        merged["elements"].append(late)
        self.write("merged_elements.json", merged)
        plan = self.read("step_plan.json")
        plan["steps"].insert(0, {"step": 1, "label": "1", "action": "Click", "action_type": "CLICK",
                                 "description": "Click on Apply", "status": "MATCH", "selected_key": "applyButton",
                                 "element": APPLY, "scan": 2})
        plan["steps"][1]["rounds"][0]["candidates"].append("lateOption")
        self.write("step_plan.json", plan)
        claude = Claude({"step": "2", "kind": "wrong element", "problem": "not the option",
                         "fix": {"type": "choose", "key": "lateOption"}})
        result = self.check("locate", claude)
        self.assertEqual(result["applied"], [])
        self.assertIn("before page state 2", result["rejected"][0]["result"])


class Orchestrated(unittest.TestCase):
    """The orchestrator's supervise step: the real supervisor process, Claude not allowed (no call)."""

    def test_a_check_that_cannot_run_is_a_warning(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "out").mkdir()
            (folder / "logs").mkdir()
            (folder / "out" / "route.json").write_text(json.dumps(ROUTE), encoding="utf-8")
            (folder / "out" / "test_case.data.json").write_text(json.dumps({"steps": STEPS}), encoding="utf-8")
            (folder / "out" / "merged_elements.json").write_text(json.dumps({"elements": [PRICE]}), encoding="utf-8")
            (folder / "model.json").write_text(json.dumps({"activities": {"supervisor": {"use": "local"}}}),
                                               encoding="utf-8")
            (folder / "overrides.json").write_text(json.dumps({"supervisor.py": {"SUPERVISE_ROUTE": "fix"}}),
                                                   encoding="utf-8")
            args = mock.Mock(suite="generated_test", fresh=False)
            context = {"report": {"stages": {}}, "out": folder / "out", "logs": folder / "logs", "args": args,
                       "build": "b1"}
            env = {"QE_MODEL_CONFIG": str(folder / "model.json"), "QE_AGENT_OVERRIDES": str(folder / "overrides.json")}

            with mock.patch.dict(os.environ, env), mock.patch.object(supervisor, "SUPERVISE_ROUTE", "fix"),                     mock.patch("builtins.print") as said:
                self.assertIsNone(orchestrator.supervise(context, "route"))

            warnings = context["report"]["supervisor"]["warnings"]
            self.assertEqual(len(warnings), 1)
            self.assertIn("not set to Claude", warnings[0])
            self.assertTrue(any("[supervise] WARNING" in str(call) for call in said.call_args_list))

    def test_the_claude_usage_of_a_first_build_is_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            out, logs = Path(folder) / "Logged_in", Path(folder) / "Logged_in" / "logs"
            logs.mkdir(parents=True)                       # a first build: no logs/claude_usage folder yet
            orchestrator.save_claude_usage(out, logs, "b1", "build", {"calls": 1})
            kept = json.loads((logs / orchestrator.CLAUDE_USAGE_DIR / "b1.json").read_text(encoding="utf-8"))
            latest = json.loads((out / orchestrator.CLAUDE_USAGE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(kept, latest)
        self.assertEqual(kept, {"test": "Logged_in", "build": "b1", "kind": "build", "calls": 1})

    def test_a_parallel_run_is_said_not_supervised(self):
        context = {"report": {"stages": {"run": {"status": "DEFERRED"}}}, "out": Path("."), "args": mock.Mock()}
        with mock.patch.object(supervisor, "SUPERVISE_RUN", "fix"), mock.patch("builtins.print"):
            self.assertIsNone(orchestrator.supervise(context, "run"))
        self.assertIn("parallel run is not supervised", context["report"]["supervisor"]["warnings"][0])

    def test_the_log_lines_of_a_check(self):
        lines = orchestrator.supervision_lines({
            "stage": "locate", "mode": "fix", "status": "checked", "rerun_from": None,
            "call": {"prompt_tokens": 9000, "output_tokens": 1000, "seconds": 11.0},
            "findings": [{"step": "31", "kind": "field of another form", "problem": "gift card field",
                          "fix": {"type": "choose", "key": "cardNumber"}}],
            "applied": [{"step": "31", "kind": "field of another form", "result": "cardNumber chosen"}],
            "rejected": []})
        self.assertIn("1 finding(s), 1 fixed, Claude ~10000 tokens of plan-based usage", lines[0])
        self.assertIn("step 31 field of another form: gift card field -> choose cardNumber (fixed: cardNumber chosen)",
                      lines[1])


class FixRounds(unittest.TestCase):
    """The orchestrator runs again from a fixed stage at most MAX_FIX_ROUNDS times."""

    def test_the_cap(self):
        ran = []
        stages = tuple((name, (lambda n: lambda context: ran.append(n))(name)) for name in orchestrator.STAGE_NAMES)
        context = {"report": {"supervisor": {"rounds": 0, "warnings": []}}}
        back = {"generate": "locate"}

        with mock.patch.object(orchestrator, "STAGES", stages), \
                mock.patch.object(orchestrator, "supervise", side_effect=lambda c, name: back.get(name)), \
                mock.patch.object(supervisor, "MAX_FIX_ROUNDS", 2), mock.patch("builtins.print"):
            orchestrator.run_stages(context, ["locate", "pages", "generate"])

        self.assertEqual(ran, ["locate", "pages", "generate"] * 3)
        self.assertEqual(context["report"]["supervisor"]["rounds"], 2)
        self.assertIn("fix round(s) are used", context["report"]["supervisor"]["warnings"][0])

    def test_a_run_job_builds_again_before_it_runs_again(self):
        ran = []
        stages = tuple((name, (lambda n: lambda context: ran.append(n))(name)) for name in orchestrator.STAGE_NAMES)
        context = {"report": {"supervisor": {"rounds": 0, "warnings": []}}}
        answers = iter(["pages"])

        def supervise(context, name):
            return next(answers, None) if name == "run" else None

        with mock.patch.object(orchestrator, "STAGES", stages), \
                mock.patch.object(orchestrator, "supervise", side_effect=supervise), mock.patch("builtins.print"):
            orchestrator.run_stages(context, ["run"])

        self.assertEqual(ran, ["run", "pages", "generate", "publish", "run"])


class SecretMasking(unittest.TestCase):
    """NEW-142: only values from secrets files or secret columns are masked, whole values, in one shared function
    for the supervisor's prompts and the learning store - never a text whose words name a secret."""

    def setUp(self):
        import secret_values
        self.shared = secret_values
        self.saved = dict(secret_values.SECRETS), set(secret_values.PROMPT_VALUES)
        secret_values.SECRETS.clear()
        secret_values.PROMPT_VALUES.clear()
        self.addCleanup(lambda: (secret_values.SECRETS.clear(), secret_values.SECRETS.update(self.saved[0]),
                                 secret_values.PROMPT_VALUES.clear(), secret_values.PROMPT_VALUES.update(self.saved[1])))
        self.steps = [{"description": 'Verify "Passcode sent" is shown', "expected_value": "Passcode sent"},
                      {"description": 'Enter the passcode', "data": "${passcode}"}]
        self.data = {"passcode": "Kq7Zt91", "notes": "plain words"}

    def test_a_secret_column_value_is_masked_and_a_secret_sounding_check_is_not(self):
        secrets = supervisor.secret_values(self.steps, self.data)
        self.assertEqual(secrets, {"Kq7Zt91"})
        prompt = supervisor.redact('Step 1 checks "Passcode sent"; step 2 types "Kq7Zt91" into the passcode field', secrets)
        self.assertEqual(prompt, 'Step 1 checks "Passcode sent"; step 2 types "<secret>" into the passcode field')

    def test_a_secrets_file_value_is_masked(self):
        self.shared.remember("operator.password", "Wq4-Lm8x")
        secrets = supervisor.secret_values(self.steps, {})
        self.assertIn("Wq4-Lm8x", secrets)
        self.assertEqual(supervisor.redact("typed Wq4-Lm8x then saved", secrets), "typed <secret> then saved")

    def test_a_secret_inside_a_longer_word_is_left_and_a_whole_one_is_masked(self):
        # decided: a value is masked where it stands whole (spaces, quotes, punctuation, a URL's = and &), never as
        # part of a longer word - "Kq7Zt91x" is another value, and masking a part of it would show the rest
        secrets = {"Kq7Zt91"}
        self.assertEqual(supervisor.redact("id Kq7Zt91x and AKq7Zt91", secrets), "id Kq7Zt91x and AKq7Zt91")
        self.assertEqual(supervisor.redact("?code=Kq7Zt91&next=1 'Kq7Zt91'. Kq7Zt91", secrets),
                         "?code=<secret>&next=1 '<secret>'. <secret>")

    def test_the_learning_store_masks_the_same_way(self):
        import learning_store
        self.assertIs(learning_store.MASK, supervisor.MASK)
        secrets = supervisor.secret_values(self.steps, self.data)
        record = learning_store.hidden({"situation": {"step": 'Verify "Passcode sent" is shown'},
                                        "answer": "typed Kq7Zt91", "corrected": ["Kq7Zt91x", "Kq7Zt91"]}, secrets)
        self.assertEqual(record, {"situation": {"step": 'Verify "Passcode sent" is shown'},
                                  "answer": "typed <secret>", "corrected": ["Kq7Zt91x", "<secret>"]})
        # a secrets file's value is hidden in the store too (as its reference)
        self.shared.remember("operator.password", "Wq4-Lm8x")
        self.assertNotIn("Wq4-Lm8x", json.dumps(learning_store.hidden({"answer": "typed Wq4-Lm8x"})))


class SecretInAStepsWords(Fixture):
    """NEW-169: a secret written in a step's words, typed into a password-type field (no data field, no secret
    column), is hidden from the supervisor's prompt, from the findings it keeps and from the learning store."""

    SECRET = "Vb3!rq-88"

    def setUp(self):
        super().setUp()
        import secret_values
        saved = set(secret_values.PROMPT_VALUES)
        secret_values.PROMPT_VALUES.clear()
        self.addCleanup(lambda: (secret_values.PROMPT_VALUES.clear(), secret_values.PROMPT_VALUES.update(saved)))
        field = element("accessInput", "input", "textbox", "", name="Access", type="password")
        plan = self.read("step_plan.json")
        plan["steps"].insert(0, {"step": 1, "label": "1", "action": "Type", "action_type": "INPUT",
                                 "description": f'Type "{self.SECRET}" in the access field', "status": "MATCH",
                                 "selected_key": "accessInput", "element": field, "scan": 1})
        self.write("step_plan.json", plan)

    def test_the_prompt_and_the_kept_finding_hide_it_and_a_checked_notice_is_shown(self):
        claude = Claude({"step": "1", "kind": "wrong element",
                         "problem": f"step 1 types {self.SECRET} into a field; the 'Passcode sent' notice is fine",
                         "fix": {"type": "none"}})
        self.check("locate", claude)
        self.assertNotIn(self.SECRET, claude.prompts[0])
        kept = (self.out / "supervisor" / "locate.json").read_text(encoding="utf-8")
        self.assertNotIn(self.SECRET, kept)
        self.assertIn("Passcode sent", kept)
        self.assertIn("<secret>", kept)

    def test_the_learning_store_hides_it(self):
        import learning_store
        secrets = supervisor.step_secrets(supervisor.paths(self.out, "generated_test"))
        self.assertIn(self.SECRET, secrets)
        record = learning_store.hidden({"situation": {"step": f'Type "{self.SECRET}" in the access field'},
                                        "answer": "Passcode sent"}, secrets)
        self.assertNotIn(self.SECRET, json.dumps(record))
        self.assertIn("Passcode sent", json.dumps(record))


if __name__ == "__main__":
    unittest.main()
