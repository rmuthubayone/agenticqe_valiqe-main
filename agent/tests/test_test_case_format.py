"""
Offline tests of the test case format (test_case_format.py): steps as
plain sentences, each step's action from the first action word it uses;
the older {"step", "action", "description"} form still read.

    python -m unittest discover -s agent\\tests -p "test_test_case_format.py"
"""

import glob
import json
import os
import sys
import tempfile
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from test_case_format import (  # noqa: E402
    conversion_conflicts, infer_action, main, normalize_test_case, problems, simple_test_case,
    steps_without_action,
)

TESTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "input", "test_cases"))


class InferActionTests(unittest.TestCase):
    def test_first_action_word_wins(self):
        self.assertEqual(infer_action("Open the application."), ("Open", "OPEN"))
        self.assertEqual(infer_action("Below size, Click 7"), ("Click", "CLICK"))
        self.assertEqual(infer_action("Press Enter in the search field"), ("Press", "PRESS"))
        self.assertEqual(infer_action("Type ||Boots|| and press Enter"), ("Type", "INPUT"))
        self.assertEqual(infer_action("Click on Save & Continue"), ("Click", "CLICK"))

    def test_a_step_the_catalog_names_by_what_it_says_has_an_action_word(self):
        """ARC-43: "Switch to the new tab" has no action word of its own; the catalog's browser tab words name it."""
        self.assertEqual(infer_action("Switch to the new tab"), ("Switch", "NEW_TAB"))
        self.assertEqual(infer_action("Switch to the Billing tab"), (None, None), "a tab of the page, not the browser's")

    def test_word_endings_and_longest_word(self):
        self.assertEqual(infer_action("The user clicks on Women"), ("Clicks", "CLICK"))
        self.assertEqual(infer_action("Double click the row"), ("Double click", "CLICK"))
        self.assertEqual(infer_action("Go back to the previous page"), ("Go back", "GO_BACK"))

    def test_values_are_not_actions(self):
        self.assertEqual(infer_action('Click on "Open" in the menu'), ("Click", "CLICK"))
        self.assertEqual(infer_action("The ||Save|| item is selected"), ("Selected", "SELECT"))
        self.assertEqual(infer_action('The "Open" link'), (None, None))
        self.assertEqual(infer_action("Checkout page"), (None, None), "checkout is not check")

    def test_check_that_verifies(self):
        self.assertEqual(infer_action("Check that the total is shown")[1], "VERIFY")
        self.assertEqual(infer_action("Check the Terms checkbox")[1], "CHECK")


class FormatTests(unittest.TestCase):
    def test_sentences_become_the_agents_form(self):
        normalized = normalize_test_case({"objective": "o", "steps": ["Open the site", "Below size, Click 7"],
                                          "expected_results": ["Shown"]})
        self.assertEqual(normalized["steps"], [
            {"step": 1, "action": "Open", "description": "Open the site"},
            {"step": 2, "action": "Click", "description": "Below size, Click 7"}])
        self.assertEqual(normalized["expected_results"], ["Shown"])

    def test_older_form_keeps_its_own_action(self):
        old = {"objective": "o", "steps": [{"step": 1, "action": "Verify", "description": "Check the total"}]}
        self.assertEqual(normalize_test_case(old), old)
        self.assertTrue(conversion_conflicts(old), "converting would change the step's action")

    def test_problems(self):
        self.assertEqual(problems({"objective": "o", "steps": ["Open it"]}), [])
        found = problems({"objective": "", "steps": ["Open it", "The total", ""]})
        self.assertEqual(len(found), 3, found)
        self.assertIn("step 2 has no action word", found[1])
        self.assertEqual(steps_without_action(normalize_test_case({"steps": ["The total"]}))[0][:6], "step 1")

    def test_existing_test_cases_convert_without_change(self):
        """Every test case in agent/input/test_cases reads the same in the sentence format."""
        files = glob.glob(os.path.join(TESTS_DIR, "*", "*.json"))
        if not files:
            self.skipTest("no test cases under agent/input/test_cases in this checkout (they are the user's own files)")
        for path in files:
            with open(path, encoding="utf-8") as file:
                case = json.load(file)
            if not isinstance(case.get("steps"), list):
                continue
            agents_form = normalize_test_case(case)
            self.assertEqual(normalize_test_case(simple_test_case(agents_form)), agents_form, path)

    def test_convert_command(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "t.json")
            with open(path, "w", encoding="utf-8") as file:
                json.dump({"objective": "o", "steps": [{"step": 1, "action": "Open", "description": "Open it"}],
                           "expected_results": []}, file)
            self.assertEqual(main([path, "--convert"]), 0)
            with open(path, encoding="utf-8") as file:
                self.assertEqual(json.load(file), {"objective": "o", "steps": ["Open it"], "expected_results": []})


if __name__ == "__main__":
    unittest.main()
