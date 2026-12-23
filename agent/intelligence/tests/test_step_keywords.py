"""
RUN-A: after an added sub-step or check, the steps below it keep their own keyword in the step records (a step's
keyword is looked up by its step index; its label is only the fallback), so triage groups the failure under the
keyword that failed.

Run (agent/intelligence/tests):
    ..\..\..\.venv\Scripts\python.exe -m unittest test_step_keywords
"""

import unittest

import helpers  # noqa: F401  (puts the portal on the path)
from qeip.ingest import step_rows
from qeip.triage import Triage

PARTS = {"steps": [
    {"step": 1, "keyword": "Open Start Page"},
    {"step": 2, "keyword": "Enter Email"},
    {"step": 3, "keyword": None, "not_automated": "NOT_FOUND"},     # an added check that could not be built
    {"step": 4, "keyword": "Click Sign In"},
]}

# The added check is step 3, labelled "2.1": the next step is index 4 and label "3", and "3" is also an index.
REPORT = {"steps": [
    {"step": 1, "label": "1", "capability": "Open", "status": "LOCATED"},
    {"step": 2, "label": "2", "capability": "Enter", "status": "LOCATED"},
    {"step": 3, "label": "2.1", "capability": "Check", "status": "NOT_FOUND"},
    {"step": 4, "label": "3", "capability": "Click", "status": "LOCATED"},
]}


class StepKeywords(unittest.TestCase):
    def test_a_step_after_an_added_check_keeps_its_own_keyword(self):
        rows = {r["step_no"]: r for r in step_rows("j", "t", REPORT, PARTS, "r.json")}
        self.assertEqual(rows[4]["keyword"], "Click Sign In")
        self.assertIsNone(rows[3]["keyword"])          # not the keyword of label "3"
        self.assertEqual(rows[2]["keyword"], "Enter Email")

    def test_the_label_is_the_fallback_when_the_index_is_not_in_the_parts(self):
        report = {"steps": [{"step": "x", "label": "2", "status": "LOCATED"}]}
        self.assertEqual(step_rows("j", "t", report, PARTS, "r.json")[0]["keyword"], "Enter Email")

    def test_triage_groups_the_failure_under_the_keyword_that_failed(self):
        rows = step_rows("j", "t", REPORT, PARTS, "r.json")
        failing = dict(next(r for r in rows if r["step_no"] == 4), result="FAIL", message="timeout")
        groups = Triage.group(Triage.items_from_steps([failing]))
        self.assertEqual(groups[0]["keyword"], "Click Sign In")


if __name__ == "__main__":
    unittest.main()
