"""
NEW-111: a step that passed in a live run keeps its element and its keyword through every rebuild; a rebuild works
out only the steps that failed, never ran or are new.

    python -m unittest discover -s agent/tests -p test_proven_steps.py
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import run_repair  # noqa: E402
import stages_identify  # noqa: E402
import model_builder  # noqa: E402


def element(key, text, scan=1):
    return {"key": key, "tag": "button", "text": text, "selectors": [{"selector": f"#{key}", "unique": True}],
            "scans": [scan]}


SAVE, DRAFT = element("save", "Save"), element("draft", "Save draft")
NEXT, BACK = element("next", "Next"), element("back", "Back")
POOL = [SAVE, DRAFT, NEXT, BACK]


def write(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build(out, elements, pool=POOL):
    """A two-step build: step 1 'Click Save', step 2 'Click Next', on the given elements."""

    steps = [{"step": n, "label": str(n), "description": text, "action_type": "CLICK", "status": "MATCH",
              "element": e, "scan": 1} for n, text, e in ((1, "Click Save", elements[0]), (2, "Click Next", elements[1]))]
    write(out / "step_plan.json", {"steps": steps})
    write(out / "merged_elements.json", {"elements": pool})
    write(out / "capability_plan.json", {"test_mapping": [{"source_step": 1, "capability": "Click Save Button"},
                                                          {"source_step": 2, "capability": "Click Next Button"}]})


def keys(out):
    return [s["element"]["key"] for s in read(out / "step_plan.json")["steps"]]


def run(result, steps, failure=None):
    """A live run's report: steps [(label, status)] (the report's steps "run")."""

    return {"robot": {"mode": "live", "result": result, "failure": failure},
            "steps": [{"step": int(label), "label": label, "run": status} for label, status in steps]}


class ProofOfEveryPassedStep(unittest.TestCase):

    def test_a_failed_run_proves_the_steps_that_passed_before_it_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            report = run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2", "message": "no element"})
            self.assertEqual(orchestrator.record_proof(out, report), 1)
            proof = run_repair.live_proof(out)
            self.assertEqual(sorted(proof["steps"]), ["1"])
            self.assertEqual(proof["steps"]["1"]["keyword"], "Click Save Button")
            self.assertIn("2", proof["failed"])
            build(out, [DRAFT, BACK])                       # a rebuild from the route works both steps out again
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(keys(out), ["save", "back"])   # the passed step kept; the failed one worked out again

    def test_a_step_inside_a_task_that_failed_proves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            report = run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"})
            report["steps"][0]["run_inferred"] = True
            orchestrator.record_proof(out, report)
            self.assertEqual(run_repair.live_proof(out)["steps"], {})

    def test_the_proof_merges_and_ends_when_a_later_run_fails_on_the_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            orchestrator.record_proof(out, run("FAIL", [("1", "FAIL")], {"label": "1"}))   # step 2 did not run
            self.assertEqual(sorted(run_repair.live_proof(out)["steps"]), ["2"])

    def test_the_proof_ends_when_the_steps_text_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            plan = read(out / "step_plan.json")
            plan["steps"][0]["description"] = "Click Save draft"
            write(out / "step_plan.json", plan)
            orchestrator.record_proof(out, run("FAIL", [("2", "FAIL")], {"label": "2"}))
            self.assertEqual(run_repair.live_proof(out)["steps"], {})

    def test_the_proof_ends_when_a_new_crawl_of_the_page_lost_the_element(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            build(out, [DRAFT, NEXT], pool=[DRAFT, NEXT, BACK])
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(keys(out), ["draft", "next"])
            self.assertEqual(sorted(run_repair.live_proof(out)["steps"]), ["2"])

    def test_a_dry_run_still_proves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            report = run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"})
            report["robot"]["mode"] = "dry"
            self.assertEqual(orchestrator.record_proof(out, report), 0)
            self.assertIsNone(run_repair.live_proof(out))


class PointsBack(unittest.TestCase):
    """Safeguard 1: a finding saying the step's element sits on another page state ends its proof."""

    def finding(self, out, kind, problem):
        (out / "supervisor").mkdir(exist_ok=True)
        write(out / "supervisor" / "run.json", {"findings": [{"step": "1", "kind": kind, "problem": problem}]})

    def test_a_finding_of_this_build_pointing_back_keeps_the_step_unproven(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            started = time.time() - 5
            self.finding(out, "earlier page state", "step 1 clicked a control of the page that opens after the click")
            orchestrator.record_proof(out, run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"}), started)
            self.assertEqual(run_repair.live_proof(out)["steps"], {})

    def test_a_finding_of_another_kind_leaves_the_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            started = time.time() - 5
            self.finding(out, "wrong element sharing words", "the label says draft")
            orchestrator.record_proof(out, run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"}), started)
            self.assertEqual(sorted(run_repair.live_proof(out)["steps"]), ["1"])

    def test_a_later_finding_pointing_back_withdraws_the_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            proof = run_repair.live_proof(out)
            proof["steps"]["1"]["at"] = "2000-01-01T00:00:00"      # proved long before the finding
            write(out / run_repair.PROVEN_FILE, proof)
            self.finding(out, "later page state", "the element is on the state after the click")
            report = {}
            orchestrator.keep_proven({"out": out, "report": report})
            self.assertEqual(report["proof_withdrawn"], ["1"])

    def test_a_finding_saved_before_the_proof_is_not_a_correction(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            self.finding(out, "later page state", "the element is on the state after the click")
            old = time.time() - 3600
            os.utime(out / "supervisor" / "run.json", (old, old))
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            build(out, [DRAFT, NEXT])
            report = {}
            orchestrator.keep_proven({"out": out, "report": report})
            self.assertNotIn("proof_withdrawn", report)
            self.assertEqual(keys(out), ["save", "next"])


class PendingRepair(unittest.TestCase):
    """A repaired step no run has tried yet keeps its repair (its element's identity in run_repairs.json)."""

    def test_a_repair_not_yet_run_survives_a_rebuild_until_a_run_fails_on_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"}))
            time.sleep(1.1)                                  # the repair comes after the run (seconds in "at")
            build(out, [SAVE, BACK])                         # the discovery round's repair put Back on step 2
            run_repair.record(out, {"repair": "relocate", "label": "2", "text": "Click Next", "key": "back"})
            self.assertTrue(run_repair.repairs(out)[-1]["identity"])
            build(out, [DRAFT, NEXT])                        # a rebuild from the route
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(keys(out), ["save", "back"])
            time.sleep(1.1)
            orchestrator.record_proof(out, run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"}))
            build(out, [SAVE, NEXT])                         # the run failed on the repair: worked out again
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(keys(out), ["save", "next"])


    def test_the_search_is_given_only_proven_steps_no_repair_or_correction_holds(self):
        """NEW-133: Find elements gets the proven steps before its search; a repair not yet run, or a correction
        made after the proof, keeps the step out of that list (the repair's element wins after the search)."""

        import stages_plan
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            context = {"out": out, "report": {}}
            self.assertEqual(sorted(read(stages_plan.proven_for_search(context))), ["1", "2"])
            self.assertEqual(read(out / run_repair.PROVEN_SEARCH_FILE)["1"]["text"], "Click Save")
            time.sleep(1.1)
            build(out, [SAVE, BACK])                         # a repair after the proof put Back on step 2
            run_repair.record(out, {"repair": "relocate", "label": "2", "text": "Click Next", "key": "back"})
            self.assertEqual(sorted(read(stages_plan.proven_for_search(context))), ["1"])
            self.assertEqual(context["report"]["proof_withdrawn"], ["2"])

    def test_a_heal_written_back_is_kept_and_one_waiting_for_review_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, BACK])
            run_repair.record(out, {"repair": "heal", "label": "2", "status": "review"})
            run_repair.record(out, {"repair": "heal", "label": "2", "status": "applied"})
            self.assertNotIn("identity", run_repair.repairs(out)[0])
            self.assertIn("identity", run_repair.repairs(out)[1])
            build(out, [SAVE, NEXT])
            orchestrator.keep_proven({"out": out, "report": {}})
            self.assertEqual(keys(out), ["save", "back"])

    def test_a_partial_builds_run_proves_its_passed_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            report = run("PASS", [("1", "PASS")])
            report["partial"] = {"failed_step": 2, "until_step": 1}
            self.assertEqual(orchestrator.record_proof(out, report), 1)


class KeptPlan(unittest.TestCase):
    """A proven step keeps its keyword (its plan) when its page on the route or the offered keywords changed."""

    def test_a_proven_step_keeps_its_plan_when_its_view_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build(out, [SAVE, NEXT])
            orchestrator.record_proof(out, run("FAIL", [("1", "PASS"), ("2", "FAIL")], {"label": "2"}))
            plan = out / "capability_plan.json"
            inputs = {"code_sha256": "c", "settings_sha256": "s"}
            write(plan, {"pages": [{"name": "p", "components": [{"name": "c", "capabilities": [
                {"name": "Click Save Button"}, {"name": "Click Next Button"}]}]}],
                "test_mapping": [{"source_step": 1, "capability": "Click Save Button", "arguments": {}},
                                 {"source_step": 2, "capability": "Click Next Button", "arguments": {}}],
                "metadata": {"built_from": inputs, "step_views": [
                    {"model": 1, "expanded": 1, "view": "a"}, {"model": 2, "expanded": 2, "view": "b"}]}})
            views = [{"model": 1, "expanded": 1, "view": "a2", "text": "Click Save"},
                     {"model": 2, "expanded": 2, "view": "b2", "text": "Click Next"}]
            context = {"out": out, "args": SimpleNamespace(fresh=False), "report": {"stages": {"plan": {}}}}
            keep = orchestrator.keep_plan(context, plan, inputs, views)
            self.assertEqual([m["source_step"] for m in read(keep)["test_mapping"]], [1])
            self.assertEqual(context["report"]["stages"]["plan"]["proven_steps_kept"], [1])
            # Another text than the one proven: planned again.
            views[0]["text"] = "Click Save draft"
            self.assertIsNone(orchestrator.keep_plan(context, plan, inputs, views))


class KeptPages(unittest.TestCase):
    """Safeguard 3: the route keeps the page of every proven step."""

    def test_a_proven_steps_page_the_route_left_out_is_put_back_in_its_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            pages = [out / f"page{n}.scan.json" for n in (1, 2, 3)]
            for page in pages:
                page.write_text("{}", encoding="utf-8")
            write(out / "route.json", {"scans": [str(pages[0])]})
            build(out, [SAVE, NEXT])
            write(out / "route.json", {"scans": [str(pages[0]), str(pages[1])]})
            plan = read(out / "step_plan.json")
            plan["steps"][1]["scan"] = 2
            write(out / "step_plan.json", plan)
            orchestrator.record_proof(out, run("PASS", [("1", "PASS"), ("2", "PASS")]))
            self.assertEqual(run_repair.live_proof(out)["steps"]["2"]["scan_file"], str(pages[1]))
            # The crawl changed: the route made again puts step 2 elsewhere and leaves its page out.
            route = {"scans": [str(pages[0]), str(pages[2])],
                     "step_states": [{"step": 1, "scan": str(pages[0])}, {"step": 3, "scan": str(pages[2])}]}
            context = {"out": out, "paths": {"route": out / "route.json"}}
            self.assertEqual(stages_identify.with_kept_pages(context, route), [str(pages[1])])
            self.assertEqual(route["scans"], [str(pages[0]), str(pages[1]), str(pages[2])])
            self.assertEqual(read(out / "route.json")["scans"], route["scans"])
            self.assertEqual(stages_identify.with_kept_pages(context, route), [])   # once
            pages[1].unlink()                                # gone from the crawl: nothing to keep
            route["scans"] = [str(pages[0])]
            self.assertEqual(stages_identify.with_kept_pages(context, route), [])


class OwnKeyword(unittest.TestCase):
    """Safeguard 2: a passed step's keyword is never changed for another step."""

    def test_a_step_on_another_element_never_shares_a_proven_steps_keyword(self):
        shared = [{"selector": 'role=button[name="Continue"s]', "kind": "role", "unique": True}]
        first, second = {"key": "continue@1", "selectors": shared}, {"key": "continue@2", "selectors": shared}
        steps = [{"step": 1, "capability": "Click Continue", "status": model_builder.LOCATED,
                  "action_type": "CLICK", "element": second},
                 {"step": 2, "capability": "Click Continue", "status": model_builder.LOCATED,
                  "action_type": "CLICK", "element": first, "proven": True}]
        together = [dict(s, proven=False) for s in steps]
        model_builder.split_unshared(together, {}, {})
        self.assertEqual({s["capability"] for s in together}, {"Click Continue"})
        model_builder.split_unshared(steps, {}, {})
        self.assertEqual(steps[1]["capability"], "Click Continue")          # the proven step keeps its name
        self.assertNotEqual(steps[0]["capability"], "Click Continue")       # the other step gets its own


if __name__ == "__main__":
    unittest.main()
