"""
NEW-140: names never carry a number when a readable word tells two apart - a page method of two steps worded alike
(the element's region, the label next to it, the step's own words), a locator constant (never the pool key's number)
and a data variable (the words of its step). A number only when nothing readable exists, and the build notes say so.

    python -m unittest agent.tests.test_unit_named_apart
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

import model_builder  # noqa: E402


def read_step(number, element, description="Read the order total"):
    return {"step": number, "capability": "Read Order", "status": model_builder.LOCATED, "action_type": "READ",
            "description": description, "element": element}


def cell(key, nearby=None, heading=None):
    element = {"key": key, "text": "", "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}
    if nearby:
        element["nearby_text"] = nearby
    if heading:
        element["section"] = {"role": "region", "heading": heading}
    return element


class MethodNames(unittest.TestCase):
    def split(self, steps):
        numbered = []
        model_builder.split_unshared(steps, {}, {}, numbered)
        return [s["capability"] for s in steps], numbered

    def test_steps_worded_alike_are_told_apart_by_the_label_next_to_their_element(self):
        names, numbered = self.split([read_step(1, cell("totalA", "Basic")),
                                      read_step(2, cell("totalB", "Gold"))])
        self.assertEqual(names, ["Read Order", "Read Order Gold"])
        self.assertEqual(numbered, [])

    def test_by_the_region_heading_they_show_in(self):
        names, _ = self.split([read_step(1, cell("totalA", heading="Summary")),
                               read_step(2, cell("totalB", heading="Recent activity"))])
        self.assertEqual(names, ["Read Order", "Read Order Recent Activity"])

    def test_by_the_steps_own_words_when_the_elements_show_nothing_apart(self):
        names, numbered = self.split([read_step(1, cell("totalA")), read_step(2, cell("totalB"))])
        self.assertEqual(names, ["Read Order", "Read Order Total"])
        self.assertEqual(numbered, [])

    def test_a_clash_word_only_when_nothing_readable_exists_and_the_notes_say_so(self):
        names, numbered = self.split([read_step(1, cell("a1"), "Read"), read_step(2, cell("b2"), "Read")])
        self.assertEqual(names, ["Read Order", "Read Order Copy"])
        self.assertEqual(numbered, [("keyword", "Read Order Copy")])


class LocatorNames(unittest.TestCase):
    def test_the_pool_keys_number_is_no_part_of_a_constant(self):
        locators = model_builder.Locators()
        first = locators.variable({"key": "submitOrderLink5", "text": "Submit order"}, "#first")
        second = locators.variable({"key": "submitOrderLink7", "text": "Submit order",
                                    "nearby_text": "Quick actions"}, "#second")
        self.assertEqual(first, "SUBMIT_ORDER_LINK")
        self.assertNotRegex(second, r"\d", second)
        self.assertEqual(locators.numbered, [])

    def test_a_clash_word_only_when_no_word_differs_and_it_is_noted(self):
        locators = model_builder.Locators()
        locators.variable({"key": "item3"}, "#x")
        name = locators.variable({"key": "item4"}, "#x")      # the same selector: the same constant
        self.assertEqual(name, "ITEM")
        other = locators.variable({"key": "item5"}, "#y")     # nothing readable tells it from #x
        self.assertEqual((other, locators.numbered), ("ITEM_COPY", [("locator", "ITEM_COPY")]))

    def test_a_headings_tag_word_is_kept_whole(self):
        # NEW-178: 'h1'..'h6' is the element's tag, a word - not a number to strip: the heading's constant keeps it
        # rather than falling back to a generic name or a number.
        locators = model_builder.Locators()
        self.assertEqual(locators.variable({"key": "h1", "tag": "h1", "text": "Welcome"}, "#a"), "H1")
        self.assertEqual(locators.variable({"key": "orderConfirmedH2", "tag": "h2"}, "#b"), "ORDER_CONFIRMED_H2")
        self.assertEqual(locators.variable({"key": "summaryCard4", "tag": "div"}, "#c"), "SUMMARY_CARD")
        self.assertEqual(locators.numbered, [])


class DataNames(unittest.TestCase):
    def test_a_second_use_of_an_argument_takes_a_word_of_its_step(self):
        used, numbered, first = set(), [], {}
        names = [model_builder.data_variable("TEXT", words, used, {"TEXT"}, numbered, first)
                 for words in ((["shown"], ["request", "sent"]), (["shown"], ["waiting", "approval"]))]
        self.assertEqual(names, ["TEXT", "TEXT_WAITING"])
        self.assertEqual(numbered, [])

    def test_a_clash_word_only_when_the_step_has_no_word(self):
        used, numbered = set(), []
        names = [model_builder.data_variable("TEXT", ([], []), used, {"TEXT"}, numbered) for _ in range(2)]
        self.assertEqual((names, numbered), (["TEXT", "TEXT_COPY"], [("data", "TEXT_COPY")]))

    def test_never_another_arguments_name(self):
        used = {"TEXT"}
        self.assertEqual(model_builder.data_variable("TEXT", ([], ["status"]), used, {"TEXT", "TEXT_STATUS"}),
                         "TEXT_COPY")


def check(number, text, key, capability, **extra):
    return {"step": number, "action": "Verify", "action_type": "VERIFY", "description": f'Verify "{text}" is shown',
            "capability": capability, "expected_value": text, "status": model_builder.LOCATED,
            "element": {"key": key, "tag": "p", "text": text,
                        "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}, **extra}


class CheckDisplayNames(unittest.TestCase):
    """NEW-141: a check split from another's keyword (its own text on its own element) keeps the words that tell
    them apart in its display name - also on another page, in every framework."""

    STEPS = [check(1, "Request sent", "sent", "Verify Shown"),
             check(2, "Approved for Jane", "approved", "Verify Shown Approved Jane", split_from="Verify Shown"),
             {"step": 3, "action": "Enter", "action_type": "INPUT", "description": 'Enter "Jane" in the Name field',
              "capability": "Enter Name", "entered_value": "Jane", "status": model_builder.LOCATED,
              "element": {"key": "name", "tag": "input", "selectors": [{"selector": "#name", "kind": "id",
                                                                         "unique": True}]}}]
    PLAN = {"pages": [{"name": "Requests", "components": [{"name": "Main", "capabilities": [
                {"name": "Verify Shown", "arguments": ["text"]}, {"name": "Enter Name", "arguments": ["name"]}]}]},
                      {"name": "Approvals", "components": [{"name": "Main", "capabilities": [
                          {"name": "Verify Shown Approved Jane", "arguments": ["text"]}]}]}],
            "test_mapping": [{"source_step": 1, "capability": "Verify Shown", "arguments": {"text": "Request sent"}},
                             {"source_step": 2, "capability": "Verify Shown Approved Jane",
                              "arguments": {"text": "Approved for Jane"}},
                             {"source_step": 3, "capability": "Enter Name", "arguments": {"name": "Jane"}}]}

    def test_the_words_that_tell_it_apart_stay_and_no_entered_value(self):
        names = model_builder.keyword_names([dict(s) for s in self.STEPS], self.PLAN,
                                            {"verify shown": "Requests", "verify shown approved jane": "Approvals"})
        self.assertEqual(names["Verify Shown"], "Verify Shown")
        self.assertEqual(names["Verify Shown Approved Jane"], "Verify Shown Approved",
                         "the checked text's own word stays; the entered name is test data")

    def test_a_split_marked_check_keeps_its_words(self):
        steps = [check(1, "Payment sent", "sent", "Verify Shown"), check(2, "Request approved", "ok", "Verify Shown")]
        model_builder.split_unshared(steps, {}, {}, [], page_of_step=lambda s: "A" if s["step"] == 1 else "B")
        self.assertEqual(steps[1].get("split_from"), "Verify Shown")
        names = model_builder.keyword_names(steps, {"test_mapping": []}, {"verify shown": "A",
                                                                         steps[1]["capability"].lower(): "B"})
        self.assertEqual(sorted(names.values()), ["Verify Shown", "Verify Shown Request Approved"])

    def test_the_pages_stage_keeps_what_a_check_was_split_from_for_the_build(self):
        import local_Agent
        with tempfile.TemporaryDirectory() as tmp:
            plan_file = Path(tmp) / "step_plan.json"
            plan_file.write_text(json.dumps({"steps": [check(2, "Request approved", "ok", "Verify Shown")]}),
                                 encoding="utf-8")
            local_Agent.save_step_capabilities(plan_file, {"steps": [
                check(2, "Request approved", "ok", "Verify Shown Request Approved", split_from="Verify Shown")]})
            saved = json.loads(plan_file.read_text(encoding="utf-8"))["steps"][0]
        self.assertEqual((saved["capability"], saved["split_from"]), ("Verify Shown Request Approved", "Verify Shown"))

    def test_every_framework_publishes_the_told_apart_name(self):
        import publish_engine
        import robot_generator
        _, data, _, parts = robot_generator.build_suite({"name": "Checks", "objective": "https://app.example/"},
                                                        self.PLAN, {"steps": [dict(s) for s in self.STEPS]},
                                                        {"elements": []}, Path("checks.json"))
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            (generated / "checks").mkdir(parents=True)
            (generated / "checks" / "generated_test.parts.json").write_text(
                json.dumps({**parts, "test_case": "", "data": data}), encoding="utf-8")
            publish_engine.publish("app", "App", generated, apps, "generated_test", ["robot", "playwright-ts"])
            texts = {path.name: path.read_text(encoding="utf-8") for path in (apps / "app").rglob("*")
                     if path.is_file() and path.suffix in (".resource", ".ts", ".robot")}
        robot = "".join(t for n, t in texts.items() if n.endswith(".resource"))
        script = "".join(t for n, t in texts.items() if n.endswith(".ts"))
        self.assertIn("\nVerify Shown Approved\n", robot)
        self.assertNotIn("\nVerify Shown Approved Jane\n", robot, "the entered name is test data")
        self.assertIn("verifyShownApproved", script)


if __name__ == "__main__":
    unittest.main()
