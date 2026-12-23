"""
Unit tests of run repair's small pieces (run_repair.py), beside test_run_repair.py: the failure kind
of a run's message, categories, step lookup, element look and place, the model pick over several
clients (fake clients; no model), popup controls and the repairs record.

    python -m unittest agent.tests.test_unit_run_repair -v
"""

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

import run_repair as rr  # noqa: E402


class FakeClient:
    def __init__(self, backend, answer):
        self.backend = backend
        self.answer = answer
        self.asked = 0

    def ask(self, *args, **kwargs):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Kinds(unittest.TestCase):
    def test_message_kind(self):
        cases = {
            "NO_MATCH - none (fix in test case: name the button)": "step",
            "No keyword with name 'Home.Click Save' found.": "code",
            "Variable '${TOTAL}' not found.": "code",
            "TypeError: page.clickSave is not a function": "code",
            "TimeoutError: waiting for locator('#save')": "gap",
            "strict mode violation: resolved to 2 elements": "gap",
            "'Saved' should be 'Done'": "app",
            "Expected 'a' but got 'b'": "app",
        }
        for message, kind in cases.items():
            self.assertEqual(rr.message_kind(message)[0], kind, message)
        self.assertEqual(rr.message_kind("something new"), (None, None))
        self.assertEqual(rr.message_kind(None), (None, None))

    def test_first_kind_wins(self):
        kind, words = rr.message_kind("No keyword with name 'X' found; element not found")
        self.assertEqual((kind, words), ("code", "No keyword with name"))

    def test_category_and_kind(self):
        self.assertEqual(rr.category(rr.DATA, "why", by="claude"),
                         {"category": 3, "name": "test data", "reason": "why", "by": "claude"})
        self.assertEqual(rr.of_kind("gap", "w")["category"], rr.LOCATOR)
        self.assertEqual(rr.of_kind("never-heard-of", "w")["category"], rr.OTHER)
        self.assertLessEqual(set(rr.KIND_CATEGORY.values()), set(rr.CATEGORIES))

    def test_classify_a_build_stopped_and_unknown_stage(self):
        self.assertEqual(rr.classify({"error": "the test would not run", "failure": {"stage": "locate"}})["category"],
                         rr.CODE)
        self.assertEqual(rr.classify({"error": "boom", "failure": {"stage": "elsewhere"}})["category"], rr.OTHER)
        self.assertEqual(rr.classify({"error": "boom"})["reason"], "boom")


class Lookups(unittest.TestCase):
    def test_plan_entry_by_label_or_number(self):
        plan = {"steps": [{"step": 1}, {"step": 2, "label": "2.1"}, {"step": 3}]}
        self.assertEqual(rr.plan_entry(plan, 1), {"step": 1})
        self.assertEqual(rr.plan_entry(plan, "2.1")["step"], 2)
        self.assertIsNone(rr.plan_entry(plan, 2), "a labelled step is found by its label")
        self.assertIsNone(rr.plan_entry({}, 1))

    def test_look_and_place(self):
        element = {"tag": "button", "role": "button", "accessible_name": "  Save  Draft ",
                   "attributes": {"data-test": "save", "data-qa": "other"},
                   "section": {"role": "dialog", "label": "Edit Item"}}
        self.assertEqual(rr.look(element), ("button", "button", "save draft", "save"))
        self.assertEqual(rr.look({}), ("", "", "", ""))
        self.assertEqual(rr.place(element), ("dialog", "edit item"))
        self.assertEqual(rr.place({}), ("", ""))

    def test_filled_forms_before_the_step(self):
        field = {"tag": "input", "grandparent": {"classes": ["login-form"]}}
        entry = {"action_type": "CLICK"}
        plan = {"steps": [{"action_type": "INPUT", "element": field}, {"action_type": "CLICK", "element": field},
                          entry, {"action_type": "INPUT", "element": {"grandparent": {"classes": ["later"]}}}]}
        self.assertEqual(rr.filled_forms(plan, entry), {("box", ("login-form",))})

    def test_same_element(self):
        element = {"key": "save", "tag": "button", "text": "Save", "selector": "#save"}
        self.assertTrue(rr.same_element({"element": dict(element)}, element))
        self.assertFalse(rr.same_element({}, element))
        self.assertEqual(rr.identity_of(element), rr.identity_of(dict(element)))


class ModelPick(unittest.TestCase):
    ENTRY = {"step": 1, "action": "Click", "action_type": "CLICK", "description": 'Click "Save"'}
    SAVE = {"key": "save", "tag": "button", "role": "button", "text": "Save", "selector": "#save", "scans": [1]}

    def test_the_next_client_after_an_error(self):
        clients = [FakeClient("local", ValueError("not JSON")),
                   FakeClient("claude", {"selected_key": "save", "reason": "the label"})]
        with mock.patch("builtins.print"):
            element, by, reason = rr.model_pick(self.ENTRY, [self.SAVE], clients)
        self.assertEqual((element["key"], by, reason), ("save", "claude", "the label"))

    def test_no_pick(self):
        clients = [FakeClient("local", {"selected_key": "NO_MATCH", "reason": "none"})]
        self.assertEqual(rr.model_pick(self.ENTRY, [self.SAVE], clients), (None, None, "no model picked an element"))
        self.assertEqual(rr.model_pick(self.ENTRY, [self.SAVE], []), (None, None, "no model picked an element"))

    def test_a_pick_failing_the_evidence_check_is_not_taken(self):
        other = dict(self.SAVE, key="help", text="Help", selector="#help")
        clients = [FakeClient("local", {"selected_key": "help", "reason": "?"})]
        self.assertEqual(rr.model_pick(self.ENTRY, [other], clients)[0], None)


class Files(unittest.TestCase):
    def test_popup_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(rr.popup_controls(tmp), set())
            (Path(tmp) / rr.POPUPS_FILE).write_text(json.dumps({"controls": [" Accept All ", "Close"]}),
                                                     encoding="utf-8")
            self.assertEqual(rr.popup_controls(tmp), {"accept all", "close"})
            (Path(tmp) / rr.POPUPS_FILE).write_text("{", encoding="utf-8")
            self.assertEqual(rr.popup_controls(tmp), set())

    def test_repairs_are_appended(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(rr.repairs(tmp), [])
            rr.record(tmp, {"label": "3", "round": 1})
            rr.record(tmp, {"label": "5", "round": 2})
            made = rr.repairs(tmp)
            self.assertEqual([r["label"] for r in made], ["3", "5"])
            self.assertTrue(all("at" in r for r in made))
            (Path(tmp) / rr.REPAIRS_FILE).write_text("not json", encoding="utf-8")
            self.assertEqual(rr.repairs(tmp), [])

    def test_save_makes_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            rr.save(Path(tmp) / "a" / "b.json", {"x": "é"})
            self.assertEqual(rr.load(Path(tmp) / "a" / "b.json"), {"x": "é"})


if __name__ == "__main__":
    unittest.main()
