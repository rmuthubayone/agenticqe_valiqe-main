"""Steps a persona does by hand (e2e/manual_steps.py) in a run: the run pauses before them, Continue (with the values
those steps produced) goes on with the next step, the values given are what the manual steps produced for the later
steps; no Continue in time stops the run (a stopped run, not a failure); a dry run asks no one; one Continue only, a
required value must be given. The framework steps run through the stand-in of test_e2e_flow (FakeRunner).

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_manual_steps -v
"""
import json
import threading
import time
import unittest

import test_e2e_flow
from e2e import manual_steps

FlowCase, FakeRunner, FakePlanner = test_e2e_flow.FlowCase, test_e2e_flow.FakeRunner, test_e2e_flow.FakePlanner
del test_e2e_flow       # else the runner finds its test classes here and runs them too


class SeeingPlanner(FakePlanner):
    """Keeps what each step could read of the steps before it when it was planned."""

    def __init__(self):
        self.seen = {}

    def plan(self, step, context, planning=False):
        self.seen[step.id] = {k: dict(v) for k, v in context.produced.items()}
        return super().plan(step, context, planning)


def manual(steps, values=(("Shipment Number", True),), within=10):
    return {"steps": list(steps), "values": [{"name": n, "required": r} for n, r in values], "within": within,
            "persona": "Warehouse user", "by": "sue"}


class ManualSteps(FlowCase):
    def steps(self):
        return [self.step("shop1"), self.step("erp1"), self.step("wms1"), self.step("wms2"),
                self.step("erp2", data={"Shipment": "{{wms2.Shipment Number}}"})]

    def press(self, folder, values, by="sue", step="wms1"):
        """What the portal's Continue does, from a thread once the run waits."""
        out = {}

        def respond():
            end = time.monotonic() + 15
            while time.monotonic() < end:
                if manual_steps.waiting(folder):
                    out["first"] = manual_steps.proceed(folder, step, by, values)
                    return
                time.sleep(0.05)
        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        return thread, out

    def run_manual(self, part, values=None, **kwargs):
        folder = self.tmp / "Results" / "run1"
        thread = self.press(folder, values)[0] if values is not None else None
        runner = FakeRunner(self.scenario(self.steps()), self.frameworks, {}, manual=part, **kwargs)
        runner.planner = SeeingPlanner()
        failed, run_dir = runner.run(folder)
        if thread:
            thread.join(5)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        return runner, failed, summary, summary["rows"][0]["steps"]

    def test_the_run_waits_for_continue_and_goes_on_with_the_next_step_using_the_values_given(self):
        runner, failed, summary, steps = self.run_manual(manual(["wms1", "wms2"]), {"Shipment Number": "SH-77"})
        self.assertEqual(failed, 0)
        self.assertEqual(runner.calls, ["shop1", "erp1", "erp2"], "the steps done by hand are not run")
        self.assertEqual([s["status"] for s in steps], ["PASS"] * 5)
        self.assertEqual(steps[2]["manual"]["by"], "sue")
        self.assertEqual((steps[3]["manual"]["values"], steps[3]["produced"]), (["Shipment Number"], {"Shipment Number": "SH-77"}))
        self.assertEqual(runner.planner.seen["erp2"]["wms2"], {"Shipment Number": "SH-77"},
                         "the next step reads the values given as what the manual steps produced")
        record = json.loads(next((self.tmp / "Results" / "run1").glob("*wms1/manual.json")).read_text())
        self.assertEqual((record["status"], record["continued_by"]), ("continued", "sue"))
        self.assertFalse(list((self.tmp / "Results" / "run1").glob("*/continue.json")), "the values are not left in a file")
        self.assertNotIn("stopped", summary)

    def test_no_continue_in_time_stops_the_run_not_a_failure_of_a_step(self):
        started = time.monotonic()
        runner, failed, summary, steps = self.run_manual(manual(["wms1", "wms2"], within=0.5))
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        self.assertEqual([s["status"] for s in steps], ["PASS", "PASS", "STOPPED", "NOT RUN", "NOT RUN"])
        self.assertEqual(steps[2]["reason"], manual_steps.TIMED_OUT)
        self.assertEqual((summary["stopped"], summary["stopped_because"]), (True, manual_steps.TIMED_OUT))
        self.assertEqual(runner.calls, ["shop1", "erp1"])

    def test_a_dry_run_asks_no_one(self):
        started = time.monotonic()
        runner, failed, summary, steps = self.run_manual(manual(["wms1"], within=60), dryrun=True)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(steps[2]["produced"], {"Shipment Number": "<Shipment Number>"})

    def test_a_stop_ends_the_wait(self):
        folder = self.tmp / "Results" / "run2"
        runner = FakeRunner(self.scenario(self.steps()), self.frameworks, {}, manual=manual(["wms1"], within=60))
        runner.stopped = lambda: bool(manual_steps.waiting(folder))      # stopped once it waits
        started = time.monotonic()
        runner.run(folder)
        self.assertLess(time.monotonic() - started, 5)
        steps = json.loads((folder / "run.json").read_text())["rows"][0]["steps"]
        self.assertEqual(steps[2]["status"], "STOPPED")
        self.assertIn("stopped while it waited", steps[2]["reason"])
        self.assertNotIn("stopped_because", json.loads((folder / "run.json").read_text()), "a stop, not the time limit")

    def test_continue_needs_the_required_values_and_counts_once(self):
        folder = self.tmp / "Results" / "run1"
        folder.joinpath("03 wms1").mkdir(parents=True)
        folder.joinpath("03 wms1", "manual.json").write_text(json.dumps({
            "step": "wms1", "status": "waiting", "values": [{"name": "Shipment Number", "required": True},
                                                            {"name": "Note", "required": False}]}))
        with self.assertRaisesRegex(manual_steps.ManualError, "give Shipment Number"):
            manual_steps.proceed(folder, "wms1", "sue", {"Shipment Number": "  ", "Note": "x"})
        with self.assertRaisesRegex(manual_steps.ManualError, "no step"):
            manual_steps.proceed(folder, "erp1", "sue", {})
        self.assertTrue(manual_steps.proceed(folder, "wms1", "sue", {"Shipment Number": "S1", "Other": "dropped"}))
        answer = json.loads((folder / "03 wms1" / "continue.json").read_text())
        self.assertEqual(answer["values"], {"Shipment Number": "S1"}, "only the values asked for")
        with self.assertRaisesRegex(manual_steps.ManualError, "no step"):
            manual_steps.proceed(folder, "wms1", "sue", {"Shipment Number": "S2"})

    def test_the_notices_of_a_wait_are_due_once_each(self):
        record = {"asked_at": 1000.0, "within": 7200, "folder": "03 wms1"}
        self.assertEqual(manual_steps.notices_due(record, 1001), ["asked"])
        self.assertEqual(manual_steps.notices_due(record, 1000 + 7200 - 900), ["asked", "soon"], "15 minutes before")
        self.assertEqual(manual_steps.notices_due({**record, "within": 600}, 1000 + 449), ["asked"])
        self.assertEqual(manual_steps.notices_due({**record, "within": 600}, 1000 + 451), ["asked", "soon"],
                         "a short wait: its last quarter")
        self.assertEqual(manual_steps.notices_due({"folder": "x"}, 1), [], "no time asked: nothing")
        folder = self.tmp / "Results" / "run3"
        (folder / "03 wms1").mkdir(parents=True)
        self.assertTrue(manual_steps.mark_notice(folder, record, "asked"))
        self.assertFalse(manual_steps.mark_notice(folder, record, "asked"), "one sender")
        self.assertTrue(manual_steps.mark_notice(folder, record, "soon"))
        self.assertFalse(manual_steps.mark_notice(self.tmp / "gone", record, "asked"), "a folder gone: the run ended")

    def test_the_settings_from_the_portal_are_checked(self):
        self.assertEqual(manual_steps.from_env({}), {})
        good = {"Flow": manual(["wms1"])}
        self.assertEqual(manual_steps.from_env({manual_steps.ENV: json.dumps(good)})["Flow"]["steps"], ["wms1"])
        for bad in ("nope", "[]", json.dumps({"Flow": {"steps": []}}), json.dumps({"Flow": {"steps": ["a"], "within": 0}}),
                    json.dumps({"Flow": {"steps": ["a"], "within": 5, "values": [{"name": ""}]}})):
            with self.assertRaises(manual_steps.ManualError):
                manual_steps.from_env({manual_steps.ENV: bad})


if __name__ == "__main__":
    unittest.main()
