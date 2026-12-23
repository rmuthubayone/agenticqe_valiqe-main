"""
NEW-126: the data column a test reads each value from is named from the test case's own words for what the step
reads (model_builder.column_words / data_columns), never from the plan's argument name, a step number or a record
id - so a rebuild whose plan names the value otherwise still reads the same column. No browser, no model.

    python -m unittest discover -s agent/tests -p test_unit_data_columns.py
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import model_builder  # noqa: E402


def step(number, action, description, **values):
    action_type = {"Enter": "INPUT", "Click": "CLICK", "Verify": "VERIFY", "Select": "SELECT"}[action]
    return {"step": number, "action": action, "action_type": action_type, "description": description,
            "capability": f"{action} Thing {number}", "expected_value": "", "status": "NO_MATCH", **values}


STEPS = [
    step(1, "Enter", 'Enter "R-100" in the "Search" field', entered_value="R-100"),
    step(2, "Click", 'Click on the record "R-100"', data_value="R-100"),
    step(3, "Enter", 'Enter "R-200" in the "Search" field', entered_value="R-200"),
    step(4, "Select", 'Select "Gold" from the "Plan type" dropdown', expected_value="Gold"),
    step(5, "Verify", 'Verify "Request sent" is shown', expected_value="Request sent"),
    step(6, "Verify", 'Verify "Waiting for approval" is shown', expected_value="Waiting for approval"),
    step(7, "Enter", 'Enter "4411" in the "Last 4 of card number" field', entered_value="4411"),
]


def plan(arguments):
    return {"pages": [], "metadata": {},
            "test_mapping": [{"source_step": n, "capability": f"Thing {n}", "arguments": {a: v}}
                             for n, (a, v) in arguments.items()]}


FIRST = {1: ("search_term", "R-100"), 2: ("record_id", "R-100"), 3: ("search_term", "R-200"),
         4: ("plan_type", "Gold"), 5: ("section_not_located", "Request sent"),
         6: ("section_not_located", "Waiting for approval"), 7: ("last_digits", "4411")}
# The same test case planned again: the plan names every value otherwise.
LATER = {1: ("search_value", "R-100"), 2: ("record", "R-100"), 3: ("search_value", "R-200"),
         4: ("type", "Gold"), 5: ("text", "Request sent"), 6: ("text", "Waiting for approval"),
         7: ("card_number", "4411")}


def columns(arguments):
    data, notes, model = model_builder.build_model({"objective": "x", "steps": []}, plan(arguments),
                                                   {"steps": [dict(s) for s in STEPS]}, {"elements": {}})
    return data, notes, model


class DataColumns(unittest.TestCase):
    def test_columns_are_the_test_cases_words(self):
        data, notes, model = columns(FIRST)
        named = model["columns"]
        self.assertEqual(set(named), set(data) - {"APP_URL"}, "every data value has its column")
        self.assertEqual(named["RECORD_ID"], "Record", "the step's words for what it acts on")
        self.assertEqual(named["SEARCH_TERM"], "Search", "the quoted label, not the plan's 'search term'")
        self.assertEqual(named["PLAN_TYPE"], "Plan Type")
        self.assertEqual(named["LAST_DIGITS"], "Last 4 Of Card Number", "the test case's label as written")

    def test_no_step_number_record_id_or_status_word_in_a_column(self):
        _, notes, model = columns(FIRST)
        names = list(model["columns"].values())
        self.assertEqual(len({n.lower() for n in names}), len(names), "one column per value")
        for name in names:
            self.assertNotIn("Step", name.split())
            self.assertNotRegex(name, r"R-?\d|100|200")
            self.assertNotIn("Located", name)
        # Two checks of shown texts are told apart by the text each looks for (the test case's words).
        self.assertEqual(model["columns"]["SECTION_NOT_LOCATED"], "Shown")
        self.assertEqual(model["columns"]["SECTION_NOT_LOCATED_WAITING"], "Shown Waiting Approval")
        self.assertFalse([n for n in notes if "data column" in n], "no column needed a number")

    def test_a_rebuild_planned_otherwise_reads_the_same_columns(self):
        """The plan's argument names change from build to build; the columns stay, step by step."""
        first, _, first_model = columns(FIRST)
        later, _, later_model = columns(LATER)
        by_step = lambda data, model: sorted((data[v], c) for v, c in model["columns"].items())  # noqa: E731
        self.assertNotEqual(set(first) - {"APP_URL"}, set(later) - {"APP_URL"}, "the plan named them otherwise")
        self.assertEqual(by_step(first, first_model), by_step(later, later_model))

    def test_a_column_no_word_tells_apart_takes_a_clash_word_and_says_so(self):
        first = {"description": 'Click on the record "R-1"', "action": "Click", "action_type": "CLICK"}
        second = dict(first, description='Click on the record "R-2"')
        wanted = {"A": model_builder.column_words(first, "record", "R-1"),
                  "B": model_builder.column_words(second, "record", "R-2"),
                  "C": model_builder.column_words({"description": "Click Identifier", "action": "Click"},
                                                  "identifier", "x")}
        numbered = []
        # a clash word, never a counter (owner rule, NEW-237)
        self.assertEqual(model_builder.data_columns(wanted, numbered), {"A": "Record", "B": "Record Copy",
                                                                         "C": "Identifier Copy"})
        self.assertEqual(numbered, [("data column", "Record Copy"), ("data column", "Identifier Copy")],
                         "reported in the build notes; the data file's own Identifier column is never taken")

    def test_a_quoted_record_id_is_never_a_label(self):
        found, _ = model_builder.column_words({"description": 'Enter "B-7" in the "R-1" row', "action": "Enter"},
                                              "note", "B-7")
        self.assertNotIn("r", found)
        self.assertEqual(found, ["row"])

    def test_a_step_giving_several_values_names_each_by_its_argument(self):
        found, _ = model_builder.column_words({"description": 'Sign in as "ann" with "pw"', "action": "Sign"},
                                              "user_name", "ann", count=2)
        self.assertEqual(found, ["user", "name"])


if __name__ == "__main__":
    unittest.main()
