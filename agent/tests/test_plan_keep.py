"""
Plan steps plans only the steps that changed: a step whose wording and page are the same as when it was last
planned keeps its plan (orchestrator.keep_plan, local_Agent --keep); only the others are asked of the model.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import local_Agent as plan_agent  # noqa: E402
import orchestrator  # noqa: E402

STEPS = [
    {"step": 1, "action": "Open", "description": "Open the application."},
    {"step": 2, "action": "Click", "description": "Click on Change country."},
    {"step": 3, "action": "Verify", "description": 'Verify that the currency is "INR".'},
    {"step": 4, "action": "Select", "description": 'Select "Canada" from the country list.'},
    {"step": 5, "action": "Click", "description": "Click on Save."},
    {"step": 6, "action": "Click", "description": "Click on the search box."},
    {"step": 7, "action": "Click", "description": "Click on Help."},
    {"step": 8, "action": "Click", "description": "Click on the Cart."},
]
NAMES = {1: "Open Application", 2: "Click Change Country", 3: "Verify Currency", 4: "Select Country",
         5: "Click Save", 6: "Click Search", 7: "Click Help", 8: "Click Cart"}


def answer(numbers):
    return {"response": json.dumps({"pages": [], "test_mapping": [
        {"source_step": n, "step_text": STEPS[n - 1]["description"], "capability": NAMES[n], "arguments": {}}
        for n in numbers]})}


def kept_answer(numbers, names=None):
    names = names or NAMES
    return {"pages": [{"name": "kept", "components": [{"name": "kept", "capabilities": [
        {"name": names[n], "arguments": []} for n in numbers]}]}],
        "test_mapping": [{"source_step": n, "capability": names[n], "arguments": {}} for n in numbers]}


class ThePlanner(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.case = self.folder / "test_case.json"
        self.case.write_text(json.dumps({"steps": STEPS}), encoding="utf-8")
        self.output = self.folder / "capability_plan.json"
        self.asked = []
        self.original = plan_agent.call_llm

        def call_llm(prompt, schema=None, attempt=1, steps=None):
            self.asked.append(list(steps))
            return answer(steps)
        plan_agent.call_llm = call_llm

    def tearDown(self):
        plan_agent.call_llm = self.original

    def plan(self, keep=None):
        argv = [str(self.case), str(self.output)]
        if keep is not None:
            keep_file = self.folder / "keep.json"
            keep_file.write_text(json.dumps(keep), encoding="utf-8")
            argv += ["--keep", str(keep_file)]
        with redirect_stdout(io.StringIO()):
            plan_agent.main(argv)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_only_the_changed_steps_are_asked(self):
        plan = self.plan(kept_answer([1, 2, 3, 4, 5, 6, 7]))
        self.assertEqual(self.asked, [[8]], "one call, for the step that changed")
        self.assertEqual({m["source_step"]: m["capability"] for m in plan["test_mapping"]}, NAMES)
        self.assertEqual(plan["metadata"]["kept_steps"], [1, 2, 3, 4, 5, 6, 7])

    def test_the_changed_steps_see_the_kept_names(self):
        prompts = []
        plan_agent.call_llm = lambda prompt, schema=None, attempt=1, steps=None: (prompts.append(prompt), answer(steps))[1]
        self.plan(kept_answer([1, 2, 3, 4, 5, 6, 7]))
        self.assertIn(plan_agent.prompt_heading("earlier"), prompts[0])
        self.assertIn("- Click Change Country (click; for: Click on Change country.)", prompts[0])
        self.assertIn("Click on the Cart.", prompts[0])
        self.assertNotIn('"description": "Click on Help."', prompts[0], "a kept step is not asked again")

    def test_nothing_changed_asks_nothing(self):
        plan = self.plan(kept_answer(list(NAMES)))
        self.assertEqual(self.asked, [])
        self.assertEqual(len(plan["test_mapping"]), 8)
        self.assertEqual(plan["metadata"]["attempts"], 0)

    def test_a_kept_plan_that_no_longer_passes_is_planned_again(self):
        # Steps 2 and 7 kept under one name for two elements: rejected, every step is asked.
        wrong = {**NAMES, 7: "Click Change Country"}
        plan = self.plan(kept_answer([1, 2, 3, 4, 5, 6, 7], wrong))
        self.assertEqual(sorted(n for batch in self.asked for n in batch), list(range(1, 9)))
        self.assertEqual(plan["metadata"]["kept_steps"], [])

    def test_without_keep_every_step_is_asked(self):
        self.plan()
        self.assertEqual(self.asked, [[1, 2, 3, 4], [5, 6, 7, 8]])


class TheOrchestrator(unittest.TestCase):

    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.case = self.out / "test_case.expanded.json"

    def views(self, steps, pages=None):
        self.case.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        (self.out / orchestrator.ROUTE_PAGES_FILE).write_text(json.dumps(pages or {}), encoding="utf-8")
        return orchestrator.plan_step_views(self.case, self.out)

    def test_a_step_keeps_its_plan_while_its_wording_and_page_are_the_same(self):
        steps = [dict(s, label=str(s["step"])) for s in STEPS[:4]]
        before = self.views(steps, {"2": "home", "3": "home", "4": "settings"})
        # Step 2 reworded, step 4 now on another page, a step inserted before step 3 (it moves to 4).
        now = [steps[0], dict(steps[1], description="Click on Change the country."),
               {"step": 3, "action": "Click", "description": "Click on Close.", "label": "3"},
               dict(steps[2], step=4, label="4"), dict(steps[3], step=5, label="5")]
        after = self.views(now, {"2": "home", "4": "home", "5": "checkout"})
        kept = orchestrator.kept_steps(before, after)
        self.assertEqual({n: s["model"] for n, s in kept.items()}, {1: 1, 4: 3}, "the old step 3, now 4")

    def test_the_crawls_example_alone_changes_nothing_and_added_checks_are_not_planned(self):
        steps = [dict(s, label=str(s["step"])) for s in STEPS[:3]]
        before = self.views(steps)
        now = [steps[0], dict(steps[1], data_example="change country"), steps[2],
               {"step": 4, "action": "Verify", "description": "Verify the cart", "label": "3.1", "derived_from": 3}]
        after = self.views(now)
        self.assertEqual([v["model"] for v in after], [1, 2, 3], "the added check is named by code")
        self.assertEqual(sorted(orchestrator.kept_steps(before, after)), [1, 2, 3])

    def test_the_earlier_plan_renumbered_for_the_kept_steps(self):
        earlier = {"test_mapping": [{"source_step": 1, "capability": "Open Application", "arguments": {}},
                                    {"source_step": 3, "capability": "Verify Currency", "arguments": {"currency": "INR"}},
                                    {"source_step": 4, "capability": "Verify Currency", "arguments": {"currency": "INR"}}],
                   "pages": [{"name": "Home", "components": [{"name": "Home", "capabilities": [
                       {"name": "Open Application", "arguments": []}, {"name": "Verify Currency", "arguments": ["currency"]},
                       {"name": "Click Other", "arguments": []}]}]}]}
        previous = [{"model": 1, "expanded": 1, "view": "a"}, {"model": 3, "expanded": 3, "view": "c"}]
        kept = {1: previous[0], 4: previous[1]}           # the old step 3 is step 4 now
        keep = orchestrator.keep_answer(earlier, previous, kept)
        self.assertEqual(keep["test_mapping"], [
            {"source_step": 1, "capability": "Open Application", "arguments": {}},
            {"source_step": 4, "capability": "Verify Currency", "arguments": {"currency": "INR"}}])
        self.assertEqual([c["name"] for c in keep["pages"][0]["components"][0]["capabilities"]],
                         ["Open Application", "Verify Currency"], "only the kept steps' keywords")

    def test_no_plan_is_kept_when_the_planning_code_changed_or_fresh(self):
        plan = self.out / "capability_plan.json"
        steps = [dict(s, label=str(s["step"])) for s in STEPS[:2]]
        views = self.views(steps)
        plan.write_text(json.dumps({
            "test_mapping": [{"source_step": 1, "capability": "Open Application", "arguments": {}},
                             {"source_step": 2, "capability": "Click Change Country", "arguments": {}}],
            "pages": [], "metadata": {"built_from": {"code_sha256": {"local_Agent.py": "old"}},
                                      "step_views": views}}), encoding="utf-8")
        context = {"out": self.out, "args": SimpleNamespace(fresh=False), "report": {"stages": {"plan": {}}}}
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(orchestrator.keep_plan(context, plan, {"code_sha256": {"local_Agent.py": "new"}}, views))
            kept = orchestrator.keep_plan(context, plan, {"code_sha256": {"local_Agent.py": "old"}}, views)
            self.assertEqual(json.loads(Path(kept).read_text(encoding="utf-8"))["test_mapping"][1]["capability"],
                             "Click Change Country")
            self.assertEqual(context["report"]["stages"]["plan"]["kept_steps"], [1, 2])
            context["args"].fresh = True
            self.assertIsNone(orchestrator.keep_plan(context, plan, {"code_sha256": {"local_Agent.py": "old"}}, views))


if __name__ == "__main__":
    unittest.main()
