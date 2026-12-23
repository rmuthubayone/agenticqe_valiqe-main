"""
Tests for step_reading.py (how the build reads each step, and what stops
it) and framework_index.py (the published keywords the build reuses).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\tests -p "test_step_reading.py" -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import framework_index  # noqa: E402
import local_Agent as plan_agent  # noqa: E402
import step_reading  # noqa: E402


def step(number, action, description):
    return {"step": number, "action": action, "description": description}


# ============================================================
# Step reading
# ============================================================

class StepReadingTests(unittest.TestCase):
    def test_a_typing_step_reads_its_value_and_field_label(self):
        reading = step_reading.read_step(step(1, "Type", 'Type 7219 in the "Pin" field'))
        self.assertEqual((reading["action_type"], reading["value"], reading["labels"], reading["place"]),
                         ("INPUT", "7219", ["Pin"], ""))
        self.assertEqual(reading["target"], ["pin"])
        self.assertEqual(reading["status"], step_reading.READY)

    def test_a_marked_value_is_the_value_without_its_markers(self):
        reading = step_reading.read_step(step(1, "Type", 'Type ||me@example.com|| in the "Email" field'))
        self.assertEqual((reading["value"], reading["status"]), ("me@example.com", step_reading.READY))

    def test_a_typing_step_that_describes_its_value_needs_data(self):
        reading = step_reading.read_step(step(1, "Type", 'Type the email in the "Email" field'))
        self.assertEqual(reading["status"], step_reading.NEEDS_DATA)
        self.assertIn("the email", reading["reason"])

    def test_a_step_done_outside_the_browser_cannot_be_automated(self):
        reading = step_reading.read_step(step(1, "Verify", "Verify the code arrives by text message"))
        self.assertEqual(reading["status"], step_reading.CANT_AUTOMATE)
        self.assertEqual(reading["reason"], "it reads a text message on a phone")

    def test_an_unknown_action_word_or_a_click_on_nothing_is_unclear(self):
        self.assertEqual(step_reading.read_step(step(1, "Frobnicate", "Frobnicate the widget"))["status"],
                         step_reading.UNCLEAR)
        self.assertEqual(step_reading.read_step(step(2, "Click", "Click on it"))["status"], step_reading.UNCLEAR)
        self.assertEqual(step_reading.read_step(step(3, "Open", "Open the application"))["status"],
                         step_reading.READY)

    def test_every_question_of_a_test_is_listed_together(self):
        readings = step_reading.read_test_case({"steps": [
            step(1, "Open", "Open the application"),
            step(2, "Type", 'Type the email in the "Email" field'),
            step(3, "Type", 'Type the password in the "Password" field'),
            step(4, "Click", 'Click on "Sign In"'),
        ]})
        asked = step_reading.questions(readings)
        self.assertEqual([(q["step"], q["status"]) for q in asked],
                         [(2, step_reading.NEEDS_DATA), (3, step_reading.NEEDS_DATA)])
        self.assertEqual(step_reading.summary(readings), {"READY": 2, "NEEDS_DATA": 2})
        with tempfile.TemporaryDirectory() as tmp:
            saved = json.loads(step_reading.save_reading(tmp, readings).read_text(encoding="utf-8"))
        self.assertEqual(len(saved["steps"]), 4)
        self.assertEqual(len(saved["questions"]), 2)


# ============================================================
# Identify pages reads the step as Find elements does
# ============================================================

class RouteEvidenceTests(unittest.TestCase):
    def test_a_typing_steps_quoted_field_label_is_what_the_element_shows(self):
        evidence = crawl_scans.step_evidence(step(1, "Type", 'Type 7219 in the "Pin" field'))
        self.assertEqual(evidence["quoted"], ["pin"])
        self.assertNotIn("7219", evidence["target"])

    def test_a_quoted_typed_value_is_not_on_the_element(self):
        evidence = crawl_scans.step_evidence(step(1, "Type", 'Type "Western Boots" in the search box'))
        self.assertEqual(evidence["quoted"], [])
        self.assertNotIn("western", evidence["target"])
        self.assertIn("search", evidence["target"])


# ============================================================
# Framework index
# ============================================================

RESOURCE = """*** Settings ***
Library          Browser


*** Variables ***
${PRODUCT_ITEM}=    role=link[name="\\${product}"s] >> visible=true >> nth=0
${ADD_TO_BAG_BUTTON}=    #add-to-cart


*** Keywords ***
Click Product
    [Documentation]    Used by: one, two
    [Arguments]    ${product}
    ${item}=    Replace Variables    ${PRODUCT_ITEM}
    Click As User    ${item}

Click Add To Bag
    [Documentation]    Used by: one
    Click As User    ${ADD_TO_BAG_BUTTON}
"""


class FrameworkIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "pages").mkdir()
        (root / "pages" / "Product.resource").write_text(RESOURCE, encoding="utf-8")
        self.index = framework_index.load_index(root / "pages")
        self.scan = root / "1.scan.json"
        self.scan.write_text(json.dumps({"elements": [
            {"key": "bootLink", "element": {"selectors": [{"selector": 'role=link[name="Canyon Boot"s]'}]}},
            {"key": "addToBagButton", "element": {"selectors": [{"selector": "#add-to-cart"}]}},
            {"key": "otherButton", "element": {"selectors": [{"selector": "#other"}]}},
        ]}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_published_keywords_are_read_with_their_locators_and_tests(self):
        by_name = {e["name"]: e for e in self.index}
        self.assertEqual(set(by_name), {"Click Product", "Click Add To Bag"})
        self.assertEqual(by_name["Click Product"]["action_type"], "CLICK")
        self.assertEqual(by_name["Click Product"]["arguments"], ["product"])
        self.assertEqual(by_name["Click Product"]["tests"], ["one", "two"])

    def test_a_locator_with_an_argument_matches_only_for_a_step_passing_a_value(self):
        selectors = framework_index.element_selectors(self.scan, "bootLink")
        self.assertEqual(framework_index.published_for(selectors, self.index, "CLICK"), [],
                         "a template is not every link")
        self.assertEqual([e["name"] for e in framework_index.published_for(selectors, self.index, "CLICK", data=True)],
                         ["Click Product"])
        self.assertFalse(framework_index.is_published(self.scan, "bootLink", self.index))
        self.assertTrue(framework_index.is_published(self.scan, "addToBagButton", self.index))
        self.assertFalse(framework_index.is_published(self.scan, "otherButton", self.index))
        self.assertEqual(framework_index.published_for(selectors, self.index, "INPUT", data=True), [])

    def test_a_step_on_a_published_element_takes_the_published_name(self):
        plan = {
            "test_mapping": [
                {"source_step": 3, "action_type": "CLICK", "capability": "Click Boot Tile",
                 "arguments": {"product": "Canyon Boot"}},
                {"source_step": 4, "action_type": "CLICK", "capability": "Click Add Bag", "arguments": {}},
                {"source_step": 5, "action_type": "CLICK", "capability": "Click Other", "arguments": {}},
            ],
            "pages": [{"name": "P", "components": [{"name": "C", "capabilities": [
                {"name": "Click Boot Tile"}, {"name": "Click Add Bag"}, {"name": "Click Other"}]}]}],
        }
        bindings = [{"step": 3, "scan": str(self.scan), "key": "bootLink"},
                    {"step": 4, "scan": str(self.scan), "key": "addToBagButton"},
                    {"step": 5, "scan": str(self.scan), "key": "otherButton"}]
        texts = {"3": "Click on the product ||Canyon Boot||", "4": 'Click on "Add to Bag"', "5": "Click other"}
        renames = framework_index.reuse_names(plan, bindings, self.index, texts=texts)
        self.assertEqual([(r["step"], r["to"]) for r in renames], [(3, "Click Product"), (4, "Click Add To Bag")])
        self.assertEqual([m["capability"] for m in plan["test_mapping"]],
                         ["Click Product", "Click Add To Bag", "Click Other"])
        names = [c["name"] for c in plan["pages"][0]["components"][0]["capabilities"]]
        self.assertEqual(names, ["Click Product", "Click Add To Bag", "Click Other"])

    def test_a_keyword_shared_with_a_step_on_another_element_keeps_its_name(self):
        plan = {"test_mapping": [
            {"source_step": 1, "action_type": "CLICK", "capability": "Click Button", "arguments": {}},
            {"source_step": 2, "action_type": "CLICK", "capability": "Click Button", "arguments": {}},
        ], "pages": []}
        bindings = [{"step": 1, "scan": str(self.scan), "key": "addToBagButton"},
                    {"step": 2, "scan": str(self.scan), "key": "otherButton"}]
        self.assertEqual(framework_index.reuse_names(plan, bindings, self.index), [])
        self.assertEqual({m["capability"] for m in plan["test_mapping"]}, {"Click Button"})

    def test_each_step_is_offered_its_pages_keywords_of_its_action(self):
        pages, types = {"3": "shop_boots", "4": "shop_boots", "5": "shop_home"}, {"shop_boots": "Product"}
        actions = {"3": "CLICK", "4": "INPUT", "5": "CLICK"}
        offered = framework_index.offered_keywords(pages, types, actions, self.index)
        self.assertEqual({step: [e["name"] for e in entries] for step, entries in offered.items()},
                         {"3": ["Click Add To Bag"]}, "a keyword taking a value only for a step passing one")
        offered = framework_index.offered_keywords(pages, types, actions, self.index, data={"3"})
        self.assertEqual([e["name"] for e in offered["3"]], ["Click Product", "Click Add To Bag"])
        self.assertEqual([e["name"] for e in framework_index.offered_for(offered, [3, 4], limit=1)],
                         ["Click Product"])
        ranked = framework_index.offered_keywords({"3": "shop_boots"}, {"shop_boots": "Product"}, {"3": "CLICK"},
                                                  self.index, per_step=1, texts={"3": 'Click on "Add to Bag"'})
        self.assertEqual([e["name"] for e in ranked["3"]], ["Click Add To Bag"], "the closest wording first")

    def test_the_build_writes_what_is_offered(self):
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        (out / "route_pages.json").write_text(json.dumps({"2": "shop_boots"}), encoding="utf-8")
        (out / "page_types.json").write_text(json.dumps({"shop_boots": "Product"}), encoding="utf-8")
        case = out / "case.json"
        case.write_text(json.dumps({"steps": [{"step": 2, "action": "Click", "description": 'Click on "Add"'}]}),
                        encoding="utf-8")
        path = framework_index.write_offered(out, case, self.index)
        self.assertEqual([e["name"] for e in json.loads(path.read_text(encoding="utf-8"))["2"]], ["Click Add To Bag"])

    def test_qwen_is_shown_the_framework_keywords_and_may_use_their_names(self):
        prompt = plan_agent.build_prompt({"steps": [{"step": 1, "action": "Click", "description": "Click the boot"}]},
                                         existing=[{"name": "Click Product", "action_type": "CLICK", "page": "Product"}])
        self.assertIn(plan_agent.prompt_heading("framework"), prompt)
        self.assertIn("- Click Product (click; page Product)", prompt)
        self.assertNotIn(plan_agent.prompt_heading("framework"), plan_agent.build_prompt({"steps": []}))
        fact = plan_agent.build_step_facts(
            {"steps": [{"step": 1, "action": "Click", "description": "Click the boot"}]})[1]
        errors = []
        plan_agent.check_names(1, {"capability": "Click Product"}, fact, errors)
        self.assertTrue(errors, "a name sharing no word with the step is refused")
        errors = []
        plan_agent.check_names(1, {"capability": "Click Product"}, dict(fact, offered={"Click Product"}), errors)
        self.assertEqual(errors, [], "unless the framework offered it for the step")

    def test_the_plans_numbers_are_matched_to_the_routes_labels(self):
        # The plan numbers the steps with an added check (2.1) in: its step 4 is the test's step 3.
        plan = {"test_mapping": [{"source_step": 4, "action_type": "CLICK", "capability": "Click Bag",
                                  "arguments": {}}], "pages": []}
        bindings = [{"step": 3, "scan": str(self.scan), "key": "addToBagButton"},
                    {"step": 4, "scan": str(self.scan), "key": "otherButton"}]
        renames = framework_index.reuse_names(plan, bindings, self.index, labels={"4": "3"})
        self.assertEqual([r["to"] for r in renames], ["Click Add To Bag"])

    def test_a_name_saying_nothing_of_the_step_or_a_numbered_one_is_not_taken(self):
        plan = {"test_mapping": [{"source_step": 4, "action_type": "CLICK", "capability": "Click Basket",
                                  "arguments": {}}], "pages": []}
        bindings = [{"step": 4, "scan": str(self.scan), "key": "addToBagButton"}]
        self.assertEqual(framework_index.reuse_names(plan, bindings, self.index, texts={"4": "Click the basket"}),
                         [], "'Click Add To Bag' shares no word with the step")
        numbered = [dict(e, name="Click Add To Bag 2") for e in self.index]
        self.assertEqual(framework_index.reuse_names(plan, bindings, numbered, texts={"4": "Add to the bag"}), [])
        self.assertEqual(framework_index.offered_keywords({"4": "shop_boots"}, {"shop_boots": "Product"},
                                                          {"4": "CLICK"}, numbered, texts={"4": "Add to the bag"}), {})

    def test_no_framework_renames_nothing(self):
        plan = {"test_mapping": [{"source_step": 1, "action_type": "CLICK", "capability": "Click X"}]}
        self.assertEqual(framework_index.reuse_names(plan, [{"step": 1, "scan": "x", "key": "k"}], []), [])


if __name__ == "__main__":
    unittest.main()
