"""TST-10: small unit tests of build-stage helpers no other test imports (stages_identify) or reaches directly
(stages_plan.keep_answer). Pure functions, no crawl, no model."""
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import stages_identify  # noqa: E402
import stages_plan  # noqa: E402


class IdentifyStage(unittest.TestCase):
    def test_stable_gives_the_same_value_for_the_same_settings_in_any_order(self):
        a = {"b": {3, 1}, "a": (1, {"y": 1, "x": 2})}
        b = {"a": [1, {"x": 2, "y": 1}], "b": {1, 3}}
        self.assertEqual(stages_identify.stable(a), stages_identify.stable(b))
        self.assertEqual(stages_identify.stable(a), {"a": [1, {"x": 2, "y": 1}], "b": ["1", "3"]})
        self.assertEqual(list(stages_identify.stable({"z": 1, "m": 2})), ["m", "z"])

    def test_data_summary_counts_what_is_data_and_what_is_a_label(self):
        decisions = [{"step": 1, "data": True, "value": "x", "reason": "typed"},
                     {"step": 2, "data": False, "value": "Save", "reason": "button"},
                     {"step": 3, "data": True, "value": "y", "reason": "typed"}]
        summary = stages_identify.data_summary(decisions)
        self.assertEqual(summary["data_counts"], [2, 1])
        self.assertEqual(summary["data"][1], "step 2: label 'Save' - button")


class PlanStage(unittest.TestCase):
    def test_keep_answer_renumbers_the_kept_steps_and_keeps_only_their_keywords(self):
        earlier = {"pages": [{"components": [{"capabilities": [{"name": "Save It"}, {"name": "Other"}]}]}],
                   "test_mapping": [{"source_step": 4, "capability": "Save It", "arguments": {"a": 1}},
                                    {"source_step": 5, "capability": "Other"}]}
        kept = {1: {"expanded": 4}}                    # the step that was 4 is 1 now; step 5 is not kept
        answer = stages_plan.keep_answer(earlier, [], kept)
        self.assertEqual(answer["test_mapping"], [{"source_step": 1, "capability": "Save It", "arguments": {"a": 1}}])
        names = [c["name"] for p in answer["pages"] for comp in p["components"] for c in comp["capabilities"]]
        self.assertEqual(names, ["Save It"])


if __name__ == "__main__":
    unittest.main()
