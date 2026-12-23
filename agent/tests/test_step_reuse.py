"""
Per-step reuse in element finding (GAP-08): when a test is built again, a step whose text and page scans are
unchanged takes the element found for it last time - no search, no model call; a changed step, or one whose page
scans changed, is found again. The build report says how many steps were reused.

    python -m unittest agent.tests.test_step_reuse
"""

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
for _path in (_SRC, os.path.dirname(__file__)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import locator_agent as la  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import step_reuse  # noqa: E402
from test_unit_locator_agent import el  # noqa: E402

SOURCES = [{"scan": 1, "source": "crawl/form/scan_1.json"}, {"scan": 2, "source": "crawl/done/scan_2.json"}]


def pool():
    return [el("nameInput", tag="input", role="textbox", name="Name", type="text", scans=(1,)),
            el("saveButton", text="Save", scans=(1,)),
            el("closeButton", text="Close", scans=(1, 2)),
            el("doneButton", text="Done", scans=(2,))]


def steps(last="Click the Done button"):
    return la.build_step_contexts({"steps": [
        {"step": 1, "action": "Enter", "description": 'Enter "Ann" in the Name field'},
        {"step": 2, "action": "Click", "description": "Click the Save button"},
        {"step": 3, "action": "Click", "description": last}]}, {})


class Answers:
    """A model that picks, among the candidates a prompt offers, the one the step names; counts its calls."""

    def __init__(self):
        self.calls = 0

    def ask(self, prompt, schema, max_output_tokens, purpose=None, steps=None):
        self.calls += 1
        keys = (schema.get("properties", {}).get("selected_key") or {}).get("enum") or []
        for word, key in (("Name", "nameInput"), ("Save", "saveButton"), ("Done", "doneButton")):
            if key in keys and word in prompt.split("STEP")[-1][:400]:
                return {"selected_key": key, "reason": "named"}
        return {"selected_key": keys[0] if keys else la.NO_MATCH, "reason": "first"}


class Reusing(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.file = self.folder / step_reuse.REUSE_FILE

    def build(self, the_steps, elements, key="settings-1", proven=None):
        reuse = step_reuse.Reuse(self.file, key, proven)
        model = Answers()
        with mock.patch("builtins.print"), crawl_patch.object(la, "evaluate_action_evidence",
                                                               wraps=la.evaluate_action_evidence) as checked:
            results = la.locate_steps(model, the_steps, elements, SOURCES, reuse=reuse)
        reuse.save(self.file)
        self.model_calls, self.checks = model.calls, checked.call_count
        return results, reuse

    def first(self):
        results, reuse = self.build(steps(), pool())
        self.assertEqual([r["status"] for r in results], ["MATCH"] * 3)
        self.assertEqual([r["selected_key"] for r in results], ["nameInput", "saveButton", "doneButton"])
        self.assertEqual(reuse.reused, [], "nothing to reuse in a first build")
        return results

    def test_an_unchanged_test_reuses_every_found_step(self):
        before = self.first()
        first_checks = self.checks
        results, reuse = self.build(steps(), pool())
        self.assertEqual(reuse.reused, [1, 2, 3])
        self.assertEqual(self.model_calls, 0, "no model call for a reused step")
        self.assertLess(self.checks, first_checks, "and no search beyond the up-front candidate pools")
        self.assertTrue(all(r.get("reused") for r in results))
        self.assertEqual([(r["selected_key"], r["scan"]) for r in results],
                         [(r["selected_key"], r["scan"]) for r in before])

    def test_one_changed_step_is_found_again_the_others_reused(self):
        self.first()
        results, reuse = self.build(steps(last="Click on the Done button"), pool())
        self.assertEqual(reuse.reused, [1, 2])
        self.assertNotIn("reused", results[2])
        self.assertEqual(results[2]["selected_key"], "doneButton")
        # The next build reuses the changed step too: its new record was kept.
        self.assertEqual(self.build(steps(last="Click on the Done button"), pool())[1].reused, [1, 2, 3])

    def test_a_step_whose_page_scans_changed_is_found_again(self):
        self.first()
        changed = pool()
        changed[3]["text"] = "Done!"          # scan 2 shows something else now
        results, reuse = self.build(steps(), changed)
        self.assertEqual(reuse.reused, [1, 2], "scan 1 is unchanged; scan 2 is not")
        self.assertNotIn("reused", results[2])
        changed[1]["text"] = "Save now"       # scan 1 too: the steps on it are found again
        results, reuse = self.build(steps(), changed)
        self.assertEqual(reuse.reused, [3], "step 3's scan is as last time, and it goes on from the same state")
        self.assertEqual([r["selected_key"] for r in results], ["nameInput", "saveButton", "doneButton"])

    def test_other_finding_settings_reuse_nothing(self):
        self.first()
        self.assertEqual(self.build(steps(), pool(), key="settings-2")[1].reused, [])
        self.assertEqual(step_reuse.Reuse(self.file, None).earlier, {}, "no key: reuse is off")

    def test_the_finding_key_holds_the_finding_code(self):
        self.assertEqual(step_reuse.finding_key("k"), step_reuse.finding_key("k"))
        self.assertNotEqual(step_reuse.finding_key("k"), step_reuse.finding_key("other settings"))
        with mock.patch.object(step_reuse, "FINDING_CODE", ("step_reuse.py",)):
            alone = step_reuse.finding_key("k")
        self.assertNotEqual(alone, step_reuse.finding_key("k"), "every finding module counts")

    def test_only_a_found_element_is_reused(self):
        self.first()
        record = step_reuse.record(steps()[0], {"status": "NO_MATCH", "step": 1}, None,
                                   step_reuse.scan_prints(pool(), SOURCES))
        self.assertIsNone(record)

    def test_scan_numbers_moved_by_a_new_scan_find_again(self):
        self.first()
        moved = copy.deepcopy(SOURCES) + [{"scan": 3, "source": "crawl/other/scan_3.json"}]
        moved[0]["scan"], moved[2]["scan"] = 3, 1    # the form's scan is number 3 now
        elements = pool()
        for element in elements:
            element["scans"] = [3 if s == 1 else s for s in element["scans"]]
        reuse = step_reuse.Reuse(self.file, "settings-1")
        with mock.patch("builtins.print"):
            results = la.locate_steps(Answers(), steps(), elements, moved, reuse=reuse)
        self.assertEqual(reuse.reused, [3], "the form's steps are found again: their scan has another number")
        self.assertEqual([r["scan"] for r in results], [3, 3, 2])


class ProvenBeforeTheSearch(Reusing):
    """NEW-133: a step a live run proved takes its element back before any search while the pool has it."""

    def proof(self, elements, *labels):
        texts = {str(s["step"]): s["description"] for s in steps()}
        by_text = {e["text"] or e["name"]: e for e in elements}
        names = {"1": "Name", "2": "Save", "3": "Done"}
        return {label: {"identity": step_reuse.identity_of(by_text[names[label]]), "text": texts[label]}
                for label in labels}

    def changed_first_page(self):
        changed = pool()
        changed.insert(2, el("helpLink", tag="a", role="link", text="Help", scans=(1,)))   # scan 1 changed
        return changed

    def test_proven_steps_on_a_changed_page_are_not_searched(self):
        self.first()
        changed = self.changed_first_page()
        results, reuse = self.build(steps(), changed, proven=self.proof(pool(), "1", "2"))
        self.assertEqual(reuse.restored, [1, 2])
        self.assertEqual(self.model_calls, 0, "no model call for a proven step whose element is still on its page")
        self.assertEqual([r["selected_key"] for r in results], ["nameInput", "saveButton", "doneButton"])
        self.assertEqual(reuse.reused, [3], "step 3 goes on from the same state as last time")

    def test_without_proof_the_same_change_searches_again(self):
        self.first()
        self.build(steps(), self.changed_first_page())
        self.assertGreater(self.model_calls, 0)

    def test_a_proven_element_no_longer_on_its_page_is_worked_out_again(self):
        self.first()
        proof = self.proof(pool(), "2")
        changed = self.changed_first_page()
        changed[1]["text"] = "Save draft"     # the proven element is gone: another Save control shows instead
        results, reuse = self.build(steps(), changed, proven=proof)
        self.assertEqual(reuse.restored, [])
        self.assertNotIn("reused", results[1])

    def test_a_step_whose_text_changed_since_its_proof_is_searched(self):
        self.first()
        proof = self.proof(pool(), "3")
        changed = pool()
        changed[3]["name"] = "Done (2 items)"   # scan 2 changed
        results, reuse = self.build(steps(last="Click on the Done button"), changed, proven=proof)
        self.assertEqual(reuse.restored, [])

    def test_a_restored_step_renumbers_its_scans_by_their_sources(self):
        self.first()
        sources = [{"scan": 1, "source": "crawl/extra/scan_0.json"}, {"scan": 2, "source": SOURCES[0]["source"]},
                   {"scan": 3, "source": SOURCES[1]["source"]}]
        moved = pool()
        for element in moved:
            element["scans"] = [scan + 1 for scan in element["scans"]]
        moved.append(el("otherButton", text="Other", scans=(1,)))
        reuse = step_reuse.Reuse(self.file, "settings-1", self.proof(pool(), "2"))
        prints = step_reuse.scan_prints(moved, sources)
        result = reuse.take_proven(steps()[1], prints, {e["key"]: e for e in moved},
                                   {step_reuse.identity_of(e): e for e in moved})
        self.assertEqual((result["selected_key"], result["scan"]), ("saveButton", 2))


class TheBuild(unittest.TestCase):

    def test_the_locate_stage_passes_the_record_and_reports_the_steps_reused(self):
        import orchestrator  # noqa: F401  (wires the build's parts: their folders and settings)
        import plain_log
        import stages_plan
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        step_plan = folder / "step_plan.json"
        step_plan.write_text('{"metadata": {"steps_reused": [1, 2]}, "steps": []}', encoding="utf-8")
        context = {"args": Namespace(fresh=False), "out": folder, "logs": folder,
                   "paths": {"plan": folder / "plan.json", "merged": folder / "merged.json", "step_plan": step_plan},
                   "report": {"stages": {"locate": {}}}}
        commands = []
        with mock.patch.object(stages_plan, "reused", return_value=False), \
                mock.patch.object(stages_plan, "settings_input", return_value={}), \
                mock.patch.object(stages_plan, "file_hash", return_value="h"), \
                mock.patch.object(stages_plan, "mapping_hash", return_value="m"), \
                mock.patch.object(stages_plan, "locate_test_case", return_value=folder / "case.json"), \
                mock.patch.object(stages_plan, "learned_input", return_value={}), \
                mock.patch.object(stages_plan, "reset_log"), \
                mock.patch.object(stages_plan, "record_built_from"), \
                mock.patch.object(stages_plan, "model_stage", side_effect=lambda c, s, cmd: commands.append(cmd)), \
                mock.patch("builtins.print"):
            stages_plan.stage_locate(context)
            command = [str(part) for part in commands[0]]
            self.assertIn("--reuse-file", command)
            self.assertEqual(command[command.index("--reuse-file") + 1], str(folder / step_reuse.REUSE_FILE))
            self.assertIn("--reuse-key", command)
            self.assertEqual(context["report"]["stages"]["locate"]["steps_reused"], 2)
            self.assertIn("--proven-file", command, "NEW-133: the proven steps reach the search")
            self.assertEqual(json.loads(Path(command[command.index("--proven-file") + 1]).read_text("utf-8")), {})

            context["args"].fresh = True
            commands.clear()
            stages_plan.stage_locate(context)
            self.assertNotIn("--reuse-file", [str(part) for part in commands[0]], "--fresh finds every step")

        facts = plain_log.locate_facts({"stages": {"locate": {"steps_reused": 2}}},
                                       {"step_plan": folder / "found.json"}, None, None)
        self.assertIsNone(facts, "no steps: nothing to say")
        (folder / "found.json").write_text('{"steps": [{"status": "MATCH"}, {"status": "MATCH"}]}', encoding="utf-8")
        facts = plain_log.locate_facts({"stages": {"locate": {"steps_reused": 2}}},
                                       {"step_plan": folder / "found.json"}, None, None)
        self.assertIn("2 reused from the last build", facts)


if __name__ == "__main__":
    unittest.main()
