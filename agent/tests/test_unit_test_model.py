"""
Unit tests of the neutral test model (test_model.py): building ops and operands, reading the
locators a keyword uses, renaming them without touching the original, validation, and the
placeholder conversion between the model and Robot.

    python -m unittest agent.tests.test_unit_test_model -v
"""

import json
import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import test_model as m  # noqa: E402


class BuildingBlocks(unittest.TestCase):
    def test_operands(self):
        self.assertEqual(m.text(5), {"text": "5"})
        self.assertEqual(m.var("email"), {"var": "email"})
        self.assertEqual(m.loc("SAVE"), {"loc": "SAVE"})
        self.assertEqual(m.raw(m.text("text="), m.var("v")), {"raw": [{"text": "text="}, {"var": "v"}]})
        self.assertEqual(m.special("NONE"), {"special": "NONE"})

    def test_op_flags_only_when_set(self):
        self.assertEqual(m.op("click", m.loc("A")), {"op": "click", "args": [{"loc": "A"}]})
        full = m.op("select_option", m.loc("A"), m.var("v"), assign="x", by="label", disabled=True, incomplete=True)
        self.assertEqual(full, {"op": "select_option", "args": [{"loc": "A"}, {"var": "v"}], "assign": "x",
                                "by": "label", "disabled": True, "incomplete": True})

    def test_comment_on_one_line(self):
        self.assertEqual(m.comment("Click\n  the   Save"), {"op": "comment", "args": [{"text": "Click the Save"}]})

    def test_everything_is_json(self):
        ops = [m.op("fill", m.loc("EMAIL"), m.var("email")), m.comment("x")]
        self.assertEqual(json.loads(json.dumps(ops)), ops)

    def test_element_ops_are_ops(self):
        self.assertTrue(set(m.ELEMENT_OPS.values()) <= m.OPS)


class Reading(unittest.TestCase):
    def test_operand_kind(self):
        self.assertEqual(m.operand_kind({"var": "a"}), "var")
        self.assertEqual(m.operand_kind({"raw": []}), "raw")
        self.assertIsNone(m.operand_kind({"value": "a"}))

    def test_locators_in_first_use_order(self):
        ops = [
            m.op("click", m.loc("B")),
            m.op("fill", m.loc("A"), m.text("x")),
            m.op("click", m.raw(m.text("css="), m.loc("C"), m.loc("B"))),
            {"op": "go_back"},
        ]
        self.assertEqual(m.locators_of(ops), ["B", "A", "C"])
        self.assertEqual(m.locators_of(None), [])


class Renaming(unittest.TestCase):
    def test_renamed_copy(self):
        ops = [m.op("click", m.loc("OLD"), assign="x"), m.op("click", m.raw(m.loc("OLD"), m.text("t")))]
        before = json.loads(json.dumps(ops))
        result = m.renamed(ops, {"OLD": "NEW"})
        self.assertEqual(result[0], {"op": "click", "args": [{"loc": "NEW"}], "assign": "x"})
        self.assertEqual(result[1]["args"][0], {"raw": [{"loc": "NEW"}, {"text": "t"}]})
        self.assertEqual(ops, before, "the original is unchanged")

    def test_no_renames_is_a_deep_copy(self):
        ops = [m.op("click", m.loc("A"))]
        copy = m.renamed(ops, {})
        copy[0]["args"][0]["loc"] = "Z"
        self.assertEqual(ops[0]["args"][0]["loc"], "A")
        self.assertIsNone(m.renamed(None, {"A": "B"}))

    def test_other_locators_untouched(self):
        self.assertEqual(m.renamed([m.op("click", m.loc("KEEP"))], {"OLD": "NEW"})[0]["args"], [{"loc": "KEEP"}])


class Validation(unittest.TestCase):
    def test_problems(self):
        ops = [m.op("click", m.loc("A")), {"op": "teleport", "args": []}, m.op("fill", {"value": 1})]
        found = m.problems(ops)
        self.assertEqual(len(found), 2)
        self.assertIn("op 2: 'teleport' is not an op of the model", found[0])
        self.assertTrue(found[1].startswith("op 3 (fill): an operand of no kind"))
        self.assertEqual(m.problems([]), [])
        self.assertEqual(m.problems(None), [])

    def test_validate_parts(self):
        parts = {
            "keywords": [{"name": "Click Save", "ops": [m.op("click", m.loc("SAVE"))]},
                         {"name": "Broken"},
                         {"name": "Odd", "ops": [{"op": "nope"}]}],
            "steps": [{"step": 1, "keyword": "Click Save", "args": []},
                      {"step": 2, "keyword": "Odd"},
                      {"step": 3, "comment": "no keyword"}],
        }
        self.assertEqual(m.validate(parts), [
            "keyword 'Broken' has no ops",
            "keyword 'Odd': op 1: 'nope' is not an op of the model",
            "step 2 calls 'Odd' without args",
        ])
        self.assertEqual(m.validate({}), [])


class Placeholders(unittest.TestCase):
    def test_round_trip(self):
        robot = 'role=link[name="${product}"s] >> nth=${index}'
        neutral = m.neutral_selector(robot)
        self.assertEqual(neutral, 'role=link[name="{{product}}"s] >> nth={{index}}')
        self.assertEqual(m.robot_selector(neutral), robot)

    def test_empty_and_plain(self):
        self.assertEqual(m.neutral_selector(""), "")
        self.assertIsNone(m.robot_selector(None))
        self.assertEqual(m.robot_selector("#save"), "#save")
        self.assertEqual(m.neutral_selector("${not valid-name}"), "${not valid-name}")


if __name__ == "__main__":
    unittest.main()
