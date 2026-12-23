"""Long scenarios across applications (GAP-27): a step tried again, a wait until a back-end event, branches and loops,
API steps, set-up and clean-up steps... The steps here run through a stand-in for a framework (FakeRunner): what each
run of a step produces and whether it passes is scripted, so the run's own logic is what is tested.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_flow -v
"""
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

PLATFORM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLATFORM))

from e2e import config as e2e_config  # noqa: E402
from e2e.config import ConfigError, Framework, Frameworks, load_scenario  # noqa: E402
from e2e.runner import Runner  # noqa: E402

RESULT_WORDS = {"missing": "no report", "exit": "exit code {rc}"}


class FakePlanner:
    def plan(self, step, context, planning=False):
        if step.checkpoint:                         # a manual checkpoint is planned and run as it is (GAP-64)
            from e2e import checkpoint_steps
            return checkpoint_steps.plan(step, context)
        if step.wait is not None:                   # a wait step is planned and run as it is (RDM-07)
            from e2e import wait_steps
            return wait_steps.plan(step, context)
        if step.api:                                # an API step is planned and run as it is
            from e2e import api_steps
            return api_steps.plan(step, context, planning)
        fw = SimpleNamespace(delimiter=",", family={"result": RESULT_WORDS},
                             adapter=SimpleNamespace(first_failure=lambda output, step_dir: None))
        return SimpleNamespace(step=step, ok=True, warnings=[], errors=[], sheet={}, columns=[], sources={},
                               variables={}, framework=fw, outputs={})


class FakeRunner(Runner):
    """script: {step id: [outcome of its 1st run, 2nd run, ...]}; an outcome is (passed, {column: value}); the
    last one repeats. calls: the step ids in the order they ran."""

    def __init__(self, scenario, frameworks, script, config=None, **kwargs):
        super().__init__(scenario, frameworks, {"TEST_DATA_FORMAT": "json", **(config or {})}, out=io.StringIO(),
                         **kwargs)
        self.planner = FakePlanner()
        self.script, self.calls = script, []

    def run_step(self, plan, step_dir):
        step_id = plan.step.id
        if plan.step.api or plan.step.wait is not None or plan.step.checkpoint:
            self.calls.append(step_id)
            return super().run_step(plan, step_dir)
        runs = self.script.get(step_id, [(True, {})])
        passed, produced = runs[min(self.calls.count(step_id), len(runs) - 1)]
        self.calls.append(step_id)
        Path(step_dir).mkdir(parents=True, exist_ok=True)
        output = Path(step_dir) / "report.json"
        output.write_text("{}", encoding="utf-8")
        return dict(produced), {}, 0 if passed else 1, output


class FlowCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-flow-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "Scenarios").mkdir()
        self.addCleanup(e2e_config.use_project, e2e_config.PROJECT)
        e2e_config.use_project(self.tmp)
        root = self.tmp / "Web-Framework"
        root.mkdir()
        self.frameworks = Frameworks(Web=Framework(name="Web", root=root, python=sys.executable, robot_options=[],
                                                   kind="playwright"))

    def scenario(self, steps, **extra):
        path = self.tmp / "Scenarios" / "Flow.json"
        path.write_text(json.dumps({"name": "Flow", "steps": steps, **extra}), encoding="utf-8")
        return load_scenario(path, self.frameworks)

    def run_flow(self, scenario, script, **kwargs):
        runner = FakeRunner(scenario, self.frameworks, script, **kwargs)
        failed, run_dir = runner.run(self.tmp / "Results" / "run1")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        return runner, failed, summary

    @staticmethod
    def step(step_id, **extra):
        return {"id": step_id, "framework": "Web", "test": f"{step_id}.spec.ts", **extra}


class WaitSteps(FlowCase):
    """RDM-07: a "Wait for x seconds" step."""

    def wait(self, step_id, seconds, **extra):
        return {"id": step_id, "wait": seconds, **extra}

    def test_a_wait_step_pauses_between_steps_and_in_a_branch_or_loop(self):
        scenario = self.scenario([self.step("a"), self.wait("pause", 0.4), self.step("b")])
        started = time.monotonic()
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertGreaterEqual(time.monotonic() - started, 0.4)
        steps = summary["rows"][0]["steps"]
        self.assertEqual([(s["id"], s["status"], s["kind"]) for s in steps],
                         [("a", "PASS", "test"), ("pause", "PASS", "wait"), ("b", "PASS", "test")])
        self.assertEqual(steps[1]["title"], "Wait for 0.4 seconds")
        self.assertEqual((failed, runner.calls), (0, ["a", "pause", "b"]))
        looped = self.scenario([self.step("a"), self.wait("pause", 0.05)],
                               flow=[{"repeat": ["a", "pause"], "times": 2}])
        runner, failed, summary = self.run_flow(looped, {})
        self.assertEqual(runner.calls, ["a", "pause", "a", "pause"])

    def test_a_wait_step_inside_a_branch_runs_only_when_the_branch_is_taken(self):
        scenario = self.scenario([self.step("check"), self.wait("pause", 0.3), self.step("approve")],
                                 flow=[{"if": {"value": "{{check.Amount}}", "is": "more than", "to": "1000"},
                                        "then": ["pause", "approve"]}])
        started = time.monotonic()
        runner, failed, summary = self.run_flow(scenario, {"check": [(True, {"Amount": "2500"})]})
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertEqual((failed, runner.calls), (0, ["check", "pause", "approve"]))
        runner, failed, summary = self.run_flow(scenario, {"check": [(True, {"Amount": "5"})]})
        self.assertEqual(runner.calls, ["check"])
        self.assertEqual([s["status"] for s in summary["rows"][0]["steps"]], ["PASS", "SKIPPED", "SKIPPED"])

    def test_a_dry_run_waits_for_nothing_and_a_stop_ends_the_wait(self):
        scenario = self.scenario([self.wait("pause", 30)])
        started = time.monotonic()
        self.run_flow(scenario, {}, dryrun=True)
        self.assertLess(time.monotonic() - started, 5)
        runner = FakeRunner(scenario, self.frameworks, {})
        runner.stopped = lambda: True
        started = time.monotonic()
        runner.run(self.tmp / "Results" / "run2")
        self.assertLess(time.monotonic() - started, 5)

    def test_an_invalid_value_is_refused_with_the_limit_in_the_message(self):
        for bad in (0, -1, 3601, "5", True, None, [1]):
            if bad is None:
                continue
            with self.assertRaises(ConfigError, msg=repr(bad)) as raised:
                self.scenario([self.wait("pause", bad)])
            self.assertIn("at most 3600", str(raised.exception))
        self.scenario([self.wait("pause", 3600)])       # the limit itself is allowed
        with self.assertRaises(ConfigError):            # a wait step has no framework, test or retry
            self.scenario([self.wait("pause", 1, test="x.spec.ts")])

    def test_the_page_keeps_a_wait_step_as_it_is(self):
        from e2e import server
        content = {"name": "Flow", "steps": [self.step("a"), self.wait("pause", 7, title="Let it end")]}
        items = server.to_items(content) if hasattr(server, "to_items") else None
        self.assertIsNotNone(items)
        self.assertEqual(items[1]["type"], "Wait")
        saved, _ = server.to_content({"name": "Flow", "items": items})
        self.assertEqual(saved["steps"][1], {"id": "pause", "title": "Let it end", "wait": 7})


class CheckpointSteps(FlowCase):
    """GAP-64: a manual checkpoint step: a person confirms or rejects, with a time limit."""

    def point(self, step_id="approve", within=5, **extra):
        return {"id": step_id, "checkpoint": {"message": "Release the payment?", "within": within, **extra}}

    def answer(self, folder, decision, note=""):
        """What the portal's route does, from a thread once a checkpoint waits."""
        import threading
        from e2e import checkpoint_steps

        def respond():
            end = time.monotonic() + 15
            while time.monotonic() < end:
                if checkpoint_steps.waiting(folder):
                    checkpoint_steps.decide(folder, "approve", decision, "ed", note)
                    return
                time.sleep(0.05)
        thread = threading.Thread(target=respond, daemon=True)
        thread.start()
        return thread

    def run_with(self, scenario, decision=None, folder="run1", **kwargs):
        folder = self.tmp / "Results" / folder
        if decision:
            self.answer(folder, decision, "looks wrong")
        runner = FakeRunner(scenario, self.frameworks, {}, **kwargs)
        failed, run_dir = runner.run(folder)
        return runner, failed, json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]

    def test_a_confirmed_checkpoint_passes_and_the_run_goes_on(self):
        scenario = self.scenario([self.step("a"), self.point(), self.step("b")])
        runner, failed, steps = self.run_with(scenario, "confirm")
        self.assertEqual((failed, runner.calls), (0, ["a", "approve", "b"]))
        self.assertEqual([(s["id"], s["status"], s["kind"]) for s in steps],
                         [("a", "PASS", "test"), ("approve", "PASS", "checkpoint"), ("b", "PASS", "test")])
        record = json.loads(next((self.tmp / "Results" / "run1").glob("*approve/checkpoint.json")).read_text())
        self.assertEqual((record["status"], record["by"]), ("confirmed", "ed"))
        # NEW-325: the run's result keeps the answer, who gave it and when; the other steps have none
        self.assertEqual((steps[1]["answer"]["status"], steps[1]["answer"]["by"], steps[1]["answer"]["note"]),
                         ("confirmed", "ed", "looks wrong"))
        self.assertIn("decided_at", steps[1]["answer"])
        self.assertNotIn("answer", steps[0])

    def test_the_scenario_runs_list_shows_who_answered_a_checkpoint(self):
        """NEW-325: the runs list (what the run's result on the screens is drawn from) carries the answer."""
        from e2e import server
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {}}), encoding="utf-8")
        self.run_with(self.scenario([self.point(), self.step("b")]), "reject", folder="Flow-20300101-100000")
        run = next(r for r in server.Studio().runs()["runs"] if r["folder"] == "Flow-20300101-100000")
        answer = run["detail"][0]["answer"]
        self.assertEqual((answer["status"], answer["by"], answer["note"]), ("rejected", "ed", "looks wrong"))
        self.assertNotIn("answer", run["detail"][1])

    def test_a_rejected_checkpoint_fails_with_the_persons_note_and_stops_the_run(self):
        scenario = self.scenario([self.step("a"), self.point(), self.step("b")])
        runner, failed, steps = self.run_with(scenario, "reject")
        self.assertEqual([s["status"] for s in steps], ["PASS", "FAIL", "NOT RUN"])
        self.assertIn("rejected by ed: looks wrong", json.dumps(steps[1]))

    def test_no_answer_in_time_fails_or_passes_as_configured(self):
        failing = self.scenario([self.point(within=0.4), self.step("b")])
        started = time.monotonic()
        runner, failed, steps = self.run_with(failing)
        self.assertGreaterEqual(time.monotonic() - started, 0.4)
        self.assertEqual([s["status"] for s in steps], ["FAIL", "NOT RUN"])
        self.assertIn("no one answered within 0.4 seconds", json.dumps(steps[0]))
        self.assertEqual((steps[0]["answer"]["status"], steps[0]["answer"]["on_timeout"]), ("timed out", "fail"))
        self.assertNotIn("by", steps[0]["answer"], "no one answered")
        passing = self.scenario([self.point(within=0.3, on_timeout="pass"), self.step("b")])
        runner, failed, steps = self.run_with(passing)
        self.assertEqual(([s["status"] for s in steps], failed), (["PASS", "PASS"], 0))

    def test_a_dry_run_asks_no_one_and_a_stop_ends_the_wait(self):
        scenario = self.scenario([self.point(within=60)])
        started = time.monotonic()
        _, _, steps = self.run_with(scenario, dryrun=True)
        self.assertLess(time.monotonic() - started, 5)
        self.assertNotIn("answer", steps[0], "a dry run asks no one: no answer is kept")
        runner = FakeRunner(scenario, self.frameworks, {})
        runner.stopped = lambda: True
        started = time.monotonic()
        runner.run(self.tmp / "Results" / "run2")
        self.assertLess(time.monotonic() - started, 5)

    def test_an_invalid_checkpoint_is_refused_with_the_reason(self):
        for bad in ({"message": "", "within": 5}, {"message": "x" * 301, "within": 5}, {"message": "x"},
                    {"message": "x", "within": 0}, {"message": "x", "within": True},
                    {"message": "x", "within": 7 * 24 * 3600 + 1}, {"message": "x", "within": 5, "on_timeout": "skip"},
                    {"message": "x", "within": 5, "who": "ed"}, "confirm"):
            with self.assertRaises(ConfigError, msg=repr(bad)):
                self.scenario([{"id": "approve", "checkpoint": bad}])
        with self.assertRaises(ConfigError):            # no framework, test or retry
            self.scenario([{**self.point(), "test": "x.spec.ts"}])
        step = self.scenario([self.point(within=7 * 24 * 3600)]).steps[0]
        self.assertEqual((step.kind, step.checkpoint["on_timeout"]), ("checkpoint", "fail"))

    def test_the_page_keeps_a_checkpoint_as_it_is(self):
        from e2e import server
        content = {"name": "Flow", "steps": [self.step("a"), {**self.point(), "title": "Manager OK"}]}
        saved, _ = server.to_content({"name": "Flow", "items": server.to_items(content)})
        self.assertEqual(saved["steps"][1], {"id": "approve", "title": "Manager OK",
                                             "checkpoint": {"message": "Release the payment?", "within": 5}})


class SkippingPlanner(FakePlanner):
    """Its steps in `skipped` ran with every test skipped (their family's adapter says so); `gives`: the values a
    step is to give."""

    def __init__(self, skipped, gives):
        self.skipped, self.gives = skipped, gives

    def plan(self, step, context, planning=False):
        plan = super().plan(step, context, planning)
        plan.framework.adapter.all_skipped = lambda output, step_dir: step.id in self.skipped
        plan.outputs = list(self.gives.get(step.id, []))
        return plan


class SkippedTests(FlowCase):
    def run_skipping(self, scenario, skipped, gives=None, script=None, folder="run1", **kwargs):
        runner = FakeRunner(scenario, self.frameworks, script or {}, **kwargs)
        runner.planner = SkippingPlanner(skipped, gives or {})
        failed, run_dir = runner.run(self.tmp / "Results" / folder)
        return runner, failed, json.loads((run_dir / "run.json").read_text(encoding="utf-8"))

    def test_a_step_whose_every_test_was_skipped_is_skipped_not_passed(self):
        # BUG-79: it counted as passed; the run goes on (it is no failure), retry and wait do not repeat it
        until = {"condition": {"value": "{{check.State}}", "is": "equals", "to": "Done"}, "within": 30, "every": 0}
        scenario = self.scenario([self.step("check", retry=2, until=until), self.step("pay")])
        runner, failed, summary = self.run_skipping(scenario, {"check"})
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["SKIPPED", "PASS"])
        self.assertIn("every test of the step was skipped", steps[0]["reason"])
        self.assertEqual((failed, runner.calls), (0, ["check", "pay"]))

    def test_one_that_is_to_give_values_fails_and_a_rerun_from_it_passes(self):
        scenario = self.scenario([self.step("order"), self.step("pay"), dict(self.step("tidy"), stage="cleanup")])
        runner, failed, summary = self.run_skipping(scenario, {"order"}, {"order": ["Order Number"]})
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["FAIL", "NOT RUN", "PASS"])
        self.assertIn("Order Number", steps[0]["reason"])
        self.assertEqual(summary["first_failure"]["step"], "order")
        runner, failed, summary = self.run_skipping(scenario, set(), {"order": ["Order Number"]}, start="order",
                                                    script={"order": [(True, {"Order Number": "ORD-1"})]},
                                                    folder="run2")
        self.assertEqual((failed, runner.calls), (0, ["order", "pay", "tidy"]))
        # a step that gave its values though its tests are listed as skipped: as the adapter says, but not failed
        runner, failed, summary = self.run_skipping(scenario, {"order"}, {"order": ["Order Number"]},
                                                    script={"order": [(True, {"Order Number": "ORD-1"})]},
                                                    folder="run3")
        self.assertEqual(summary["rows"][0]["steps"][0]["status"], "SKIPPED")

    def test_a_dry_run_is_not_asked(self):
        scenario = self.scenario([self.step("order")])
        runner, failed, summary = self.run_skipping(scenario, {"order"}, dryrun=True)
        self.assertEqual(summary["rows"][0]["steps"][0]["status"], "PASS")


class HangingRunner(FakeRunner):
    """The steps in `hang` run a process that does not end by itself (a step waiting forever), through _robot as
    every framework's step does."""
    hang = ()

    def run_step(self, plan, step_dir):
        if plan.step.id not in self.hang:
            return super().run_step(plan, step_dir)
        self.calls.append(plan.step.id)
        Path(step_dir).mkdir(parents=True, exist_ok=True)
        rc = self._robot([sys.executable, "-c", "import time; time.sleep(60)"], str(step_dir), None)
        return {}, {}, rc, None


class Timeouts(FlowCase):
    """GAP-63: a step and a run have a time limit (config.json, plain defaults); a step over it is ended and fails,
    the clean-up steps still run."""

    def run_hanging(self, steps, hang, config, folder="run1", **kwargs):
        scenario = self.scenario(steps, **kwargs.pop("scenario", {}))
        runner = HangingRunner(scenario, self.frameworks, kwargs.pop("script", {}), config=config, **kwargs)
        runner.hang = hang
        started = time.monotonic()
        failed, run_dir = runner.run(self.tmp / "Results" / folder)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        return runner, failed, summary, time.monotonic() - started

    def test_plain_defaults_and_no_limit(self):
        from e2e.config import TIMEOUT_DEFAULTS, timeout_seconds
        from e2e.folder_admin import FOLDER_FIELDS
        self.assertEqual((timeout_seconds({}, "STEP_TIMEOUT_MINUTES"), timeout_seconds({}, "RUN_TIMEOUT_MINUTES")),
                         (3600, 28800))
        self.assertIsNone(timeout_seconds({"STEP_TIMEOUT_MINUTES": 0}, "STEP_TIMEOUT_MINUTES"))
        self.assertEqual(timeout_seconds({"RUN_TIMEOUT_MINUTES": "x"}, "RUN_TIMEOUT_MINUTES"), 28800)
        shown = {f["key"]: f["default"] for f in FOLDER_FIELDS}
        self.assertEqual({k: shown[k] for k in TIMEOUT_DEFAULTS}, TIMEOUT_DEFAULTS, "on the Settings screen")
        from qeip import schema
        clean, errors = schema.validate_changes(FOLDER_FIELDS, {"STEP_TIMEOUT_MINUTES": 30, "RUN_TIMEOUT_MINUTES": 0})
        self.assertEqual((clean, errors), ({"STEP_TIMEOUT_MINUTES": 30, "RUN_TIMEOUT_MINUTES": 0}, {}))
        self.assertTrue(schema.validate_changes(FOLDER_FIELDS, {"STEP_TIMEOUT_MINUTES": -1})[1])

    def test_a_step_over_its_time_is_ended_and_fails_and_the_clean_up_runs(self):
        steps = [self.step("buy", retry={"times": 2}), self.step("pay"), dict(self.step("tidy"), stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(steps, {"buy"}, {"STEP_TIMEOUT_MINUTES": 0.02})
        self.assertLess(seconds, 20, "ended, not waited for")
        self.assertEqual(runner.calls, ["buy", "tidy"], "not tried again")
        row = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in row], ["FAIL", "NOT RUN", "PASS"])
        self.assertTrue(row[0]["timed_out"])
        self.assertIn("ran over its time limit (0.02 min)", row[0]["reason"])
        self.assertIn("step buy", summary["timed_out"])
        self.assertGreater(failed, 0)
        # a rerun from the failed step, now quick, passes
        runner = FakeRunner(self.scenario(steps), self.frameworks, {}, start=summary["first_failure"]["step"])
        failed, _ = runner.run(self.tmp / "Results" / "run2")
        self.assertEqual((failed, runner.calls), (0, ["buy", "pay", "tidy"]))

    def test_a_run_over_its_time_ends_its_step_runs_no_more_and_still_cleans_up(self):
        steps = [self.step("open"), self.step("wait"), self.step("pay"), dict(self.step("tidy"), stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(
            steps, {"wait"}, {"STEP_TIMEOUT_MINUTES": 0, "RUN_TIMEOUT_MINUTES": 0.03},
            scenario={"stop_on_failure": False})
        self.assertLess(seconds, 20)
        self.assertEqual(runner.calls, ["open", "wait", "tidy"])
        row = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in row], ["PASS", "FAIL", "NOT RUN", "PASS"])
        self.assertIn("the run reached its time limit", row[1]["reason"])
        self.assertIn("the run reached its time limit", row[2]["reason"])
        self.assertGreater(failed, 0)

    def test_new06_a_clean_up_step_keeps_its_retries_after_the_run_limit(self):
        steps = [self.step("open"), self.step("wait"), dict(self.step("tidy", retry={"times": 1, "pause": 0}),
                                                            stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(
            steps, {"wait"}, {"STEP_TIMEOUT_MINUTES": 0, "RUN_TIMEOUT_MINUTES": 0.03},
            scenario={"stop_on_failure": False}, script={"tidy": [(False, {}), (True, {})]})
        self.assertEqual(runner.calls, ["open", "wait", "tidy", "tidy"], "the clean-up was tried again")
        tidy = summary["rows"][0]["steps"][2]
        self.assertEqual((tidy["status"], tidy.get("tries")), ("PASS", 2))

    def test_new06_a_clean_up_step_keeps_its_wait_after_the_run_limit(self):
        until = {"condition": {"value": "{{State}}", "is": "equals", "to": "Gone"}, "within": 30, "every": 0}
        steps = [self.step("wait"), dict(self.step("tidy", until=until), stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(
            steps, {"wait"}, {"STEP_TIMEOUT_MINUTES": 0, "RUN_TIMEOUT_MINUTES": 0.03},
            scenario={"stop_on_failure": False},
            script={"tidy": [(True, {"State": "Open"}), (True, {"State": "Gone"})]})
        tidy = summary["rows"][0]["steps"][1]
        self.assertEqual((tidy["status"], tidy.get("polls")), ("PASS", 1))

    def test_rdm07_a_clean_up_wait_step_keeps_its_seconds_after_the_run_limit(self):
        steps = [self.step("wait"), dict({"id": "pause", "wait": 0.5}, stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(
            steps, {"wait"}, {"STEP_TIMEOUT_MINUTES": 0, "RUN_TIMEOUT_MINUTES": 0.03},
            scenario={"stop_on_failure": False})
        waited = json.loads((self.tmp / "Results" / "run1" / "02 pause" / "wait.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(waited["waited"], 0.45)

    def test_a_wait_until_ends_with_the_run(self):
        until = {"condition": {"value": "{{status.State}}", "is": "equals", "to": "Shipped"}, "within": 600,
                 "every": 1}
        steps = [self.step("status", until=until), dict(self.step("tidy"), stage="cleanup")]
        runner, failed, summary, seconds = self.run_hanging(
            steps, set(), {"RUN_TIMEOUT_MINUTES": 0.03}, script={"status": [(True, {"State": "Open"})]})
        self.assertLess(seconds, 20)
        row = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in row], ["FAIL", "PASS"])
        self.assertIn("the run reached its time limit", row[0]["reason"])


class RetryAndWait(FlowCase):
    def test_a_failed_step_is_tried_again(self):
        scenario = self.scenario([self.step("pay", retry={"times": 2}), self.step("check")])
        runner, failed, summary = self.run_flow(scenario, {"pay": [(False, {}), (True, {"Receipt": "R1"})]})
        steps = summary["rows"][0]["steps"]
        self.assertEqual(failed, 0)
        self.assertEqual(runner.calls, ["pay", "pay", "check"])
        self.assertEqual((steps[0]["status"], steps[0]["tries"], steps[0]["produced"]), ("PASS", 2, {"Receipt": "R1"}))
        self.assertTrue((self.tmp / "Results" / "run1" / "01 pay try 1").is_dir())     # the failed try is kept

    def test_tries_end_with_the_last_failure(self):
        scenario = self.scenario([self.step("pay", retry=1), self.step("check")])
        runner, failed, summary = self.run_flow(scenario, {"pay": [(False, {})]})
        self.assertEqual(runner.calls, ["pay", "pay"])
        self.assertEqual([s["status"] for s in summary["rows"][0]["steps"]], ["FAIL", "NOT RUN"])

    def test_without_retry_a_failure_is_not_tried_again(self):
        runner, failed, _ = self.run_flow(self.scenario([self.step("pay")]), {"pay": [(False, {}), (True, {})]})
        self.assertEqual((runner.calls, failed), (["pay"], 1))

    def test_wait_until_a_back_end_event(self):
        until = {"condition": {"value": "{{status.State}}", "is": "equals", "to": "Shipped"}, "within": 30, "every": 0}
        scenario = self.scenario([self.step("order"), self.step("status", until=until), self.step("invoice")])
        runner, failed, summary = self.run_flow(scenario, {"status": [(True, {"State": "Open"}), (True, {"State": "Open"}),
                                                                      (True, {"State": "Shipped"})]})
        steps = summary["rows"][0]["steps"]
        self.assertEqual(failed, 0)
        self.assertEqual(runner.calls, ["order", "status", "status", "status", "invoice"])
        self.assertEqual((steps[1]["polls"], steps[1]["produced"]), (2, {"State": "Shipped"}))

    def test_wait_until_ends_at_its_time_limit(self):
        until = {"condition": {"value": "{{State}}", "is": "equals", "to": "Shipped"}, "within": 1, "every": 0.3}
        scenario = self.scenario([self.step("status", until=until), self.step("invoice")])
        runner, failed, summary = self.run_flow(scenario, {"status": [(True, {"State": "Open"})]})
        step = summary["rows"][0]["steps"][0]
        self.assertEqual(step["status"], "FAIL")
        self.assertIn("did not hold", step["reason"])
        self.assertGreaterEqual(runner.calls.count("status"), 2)
        self.assertNotIn("invoice", runner.calls)

    def test_bad_retry_and_until_are_refused(self):
        for bad in ({"retry": 0}, {"retry": {"times": 2, "every": 1}},
                    {"until": {"condition": {"value": "{{a.B}}", "is": "bigger", "to": "1"}}},
                    {"until": {"condition": {"value": "{{a.B}}", "is": "equals"}}},
                    {"until": {"condition": {"value": "{{a.B}}"}, "within": 0}}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.scenario([self.step("a", **bad)])

    def test_the_page_keeps_the_run_rules_when_it_saves(self):
        from e2e import server
        until = {"condition": {"value": "{{State}}", "is": "equals", "to": "Shipped"}, "within": 60, "every": 5}
        content = {"name": "Flow", "steps": [self.step("status", retry={"times": 1, "pause": 0}, until=until)]}
        items = server.to_items(content)
        self.assertEqual(items[0]["rules"], {"retry": {"times": 1, "pause": 0}, "until": until})
        saved, messages = server.to_content({"name": "Flow", "items": items})
        self.assertEqual((saved["steps"][0]["retry"], saved["steps"][0]["until"]), ({"times": 1, "pause": 0}, until))


class BranchesAndLoops(FlowCase):
    def branching(self):
        return self.scenario([self.step("check"), self.step("approve"), self.step("notify"), self.step("reject"),
                              self.step("close")],
                             flow=[{"if": {"value": "{{check.Amount}}", "is": "more than", "to": "1000"},
                                    "then": ["approve", "notify"], "else": ["reject"]}])

    def test_the_branch_of_the_condition_runs(self):
        runner, failed, summary = self.run_flow(self.branching(), {"check": [(True, {"Amount": "2500"})]})
        self.assertEqual((failed, runner.calls), (0, ["check", "approve", "notify", "close"]))
        row = summary["rows"][0]
        self.assertEqual([s["status"] for s in row["steps"]], ["PASS", "PASS", "PASS", "SKIPPED", "PASS"])
        self.assertTrue(row["flow"][0]["holds"])
        runner, failed, summary = self.run_flow(self.branching(), {"check": [(True, {"Amount": "300"})]})
        self.assertEqual(runner.calls, ["check", "reject", "close"])
        self.assertIn("branch not taken", summary["rows"][0]["steps"][1]["reason"])

    def rerun(self, scenario, script, start, folder="Flow-2"):
        """A run from the step start, in Results/<folder> (the last runs' values are read from Results/*-*)."""
        runner = FakeRunner(scenario, self.frameworks, script, start=start)
        failed, run_dir = runner.run(self.tmp / "Results" / folder)
        return runner, failed, json.loads((run_dir / "run.json").read_text(encoding="utf-8"))

    def test_a_rerun_inside_a_branch_runs_only_the_side_the_last_runs_values_take(self):
        # BUG-76: the branch was decided only at its first step, so a start after it ran both sides
        self.rerun(self.branching(), {"check": [(True, {"Amount": "2500"})], "notify": [(False, {})]}, None, "Flow-1")
        runner, failed, summary = self.rerun(self.branching(), {}, "notify")
        self.assertEqual((failed, runner.calls), (0, ["notify", "close"]), "the else-step stays out")
        row = summary["rows"][0]
        self.assertEqual([s["status"] for s in row["steps"]], ["SKIPPED", "SKIPPED", "PASS", "SKIPPED", "PASS"])
        self.assertIn("branch not taken", row["steps"][3]["reason"])
        self.assertIn("from the values of the last run", row["flow"][0]["condition"])
        runner, failed, _ = self.rerun(self.branching(), {}, "reject", folder="Flow-3")
        self.assertEqual(runner.calls, ["close"], "a start on the side not taken runs none of it")

    def test_a_rerun_inside_a_branch_no_run_decided_is_refused(self):
        from e2e.runner import precheck
        found = precheck(self.branching(), self.frameworks, {"TEST_DATA_FORMAT": "json"}, start="notify",
                         results_root=self.tmp / "Results")
        self.assertTrue(any("inside the branch of flow 1" in p["message"] for p in found["problems"]), found)
        runner, failed, summary = self.rerun(self.branching(), {}, "notify")
        self.assertEqual(runner.calls, [], "nothing runs")
        self.assertGreater(failed, 0)
        self.assertIn("inside the branch of flow 1", summary["error"])
        self.assertIn("start from step 2 or before it", summary["error"])

    def test_a_start_inside_a_loop_goes_back_to_its_first_step_and_a_plain_start_still_works(self):
        from e2e.runner import StartRefused, precheck
        scenario = self.scenario([self.step("open"), self.step("next"), self.step("handle"), self.step("close")],
                                 flow=[{"repeat": ["next", "handle"], "times": 2}])
        runner, failed, summary = self.rerun(scenario, {}, "handle", folder="Flow-L")
        said = runner.out
        self.assertEqual((failed, runner.calls), (0, ["next", "handle", "next", "handle", "close"]),
                         "a start inside the loop goes back to its first step, rounds from 1 (NEW-11)")
        self.assertEqual(summary["started_from"], 2)
        self.assertTrue(any("starts from the loop's first step, 2 (next)" in line for line in said.getvalue().splitlines()), said.getvalue())
        found = precheck(scenario, self.frameworks, {"TEST_DATA_FORMAT": "json"}, start="handle")
        self.assertFalse(any("inside the loop" in p["message"] for p in found["problems"]))
        runner, failed, _ = self.rerun(scenario, {}, "next")
        self.assertEqual((failed, runner.calls), (0, ["next", "handle", "next", "handle", "close"]),
                         "from the loop's first step its rounds count from 1")
        # a rerun from a failed plain step (after the branch) works as before
        self.rerun(self.branching(), {"check": [(True, {"Amount": "300"})], "close": [(False, {})]}, None, "Flow-4")
        runner, failed, summary = self.rerun(self.branching(), {}, "close", folder="Flow-5")
        self.assertEqual((failed, runner.calls, summary["started_from"]), (0, ["close"], 5))

    def test_a_loop_runs_while_its_condition_holds(self):
        scenario = self.scenario([self.step("open"), self.step("next"), self.step("handle"), self.step("close")],
                                 flow=[{"while": {"value": "{{Left}}", "is": "more than", "to": "0"},
                                        "repeat": ["next", "handle"], "max_rounds": 5}])
        runner, failed, summary = self.run_flow(scenario, {"open": [(True, {"Left": "3"})],
                                                           "handle": [(True, {"Left": "2"}), (True, {"Left": "1"}),
                                                                      (True, {"Left": "0"})]})
        self.assertEqual(failed, 0)
        self.assertEqual(runner.calls, ["open"] + ["next", "handle"] * 3 + ["close"])
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s.get("round") for s in steps], [None, 1, 1, 2, 2, 3, 3, None])
        self.assertTrue((self.tmp / "Results" / "run1" / "03 handle round 3").is_dir())

    def test_a_loop_that_does_not_end_in_its_rounds_fails(self):
        scenario = self.scenario([self.step("open"), self.step("poll"), self.step("close")],
                                 flow=[{"while": {"value": "{{Left}}", "is": "not equals", "to": "0"},
                                        "repeat": ["poll"], "max_rounds": 3}])
        runner, failed, summary = self.run_flow(scenario, {"open": [(True, {"Left": "9"})]})
        self.assertEqual(runner.calls, ["open", "poll", "poll", "poll"])
        self.assertGreater(failed, 0)
        self.assertIn("after 3 rounds", summary["first_failure"]["reason"])

    def test_a_loop_whose_condition_does_not_hold_is_skipped_and_repeat_times(self):
        scenario = self.scenario([self.step("open"), self.step("poll"), self.step("add"), self.step("close")],
                                 flow=[{"while": {"value": "{{Left}}", "is": "not empty"}, "repeat": ["poll"]},
                                       {"repeat": ["add"], "times": 2}])
        runner, failed, summary = self.run_flow(scenario, {"open": [(True, {"Left": ""})]})
        self.assertEqual(runner.calls, ["open", "add", "add", "close"])
        self.assertEqual(summary["rows"][0]["steps"][1]["status"], "SKIPPED")

    def test_a_condition_that_cannot_be_checked_fails_the_row_and_the_clean_up_still_runs(self):
        # BUG-78: a pattern from data that is not a pattern escaped run_row: the clean-up and the row's record were lost
        bad = {"value": "{{check.Amount}}", "is": "matches", "to": "{{check.Pattern}}"}
        scenario = self.scenario([self.step("check"), self.step("approve"), self.step("close"),
                                  dict(self.step("tidy"), stage="cleanup")],
                                 flow=[{"if": bad, "then": ["approve"]}])
        runner, failed, summary = self.run_flow(scenario, {"check": [(True, {"Amount": "5", "Pattern": "(["})]})
        self.assertEqual(runner.calls, ["check", "tidy"])
        self.assertGreater(failed, 0)
        row = summary["rows"][0]
        self.assertEqual([s["status"] for s in row["steps"]], ["PASS", "NOT RUN", "NOT RUN", "PASS"])
        self.assertIn("not a pattern", row["error"])
        self.assertIn("could not go on at step 2", row["steps"][1]["reason"])
        # a loop's condition, and a pattern too long, the same
        loop = self.scenario([self.step("open"), self.step("poll"), dict(self.step("tidy"), stage="cleanup")],
                             flow=[{"while": {"value": "{{open.Left}}", "is": "matches", "to": "{{open.P}}"},
                                    "repeat": ["poll"]}])
        runner, failed, summary = self.rerun(loop, {"open": [(True, {"Left": "1", "P": "a" * 600})]}, None,
                                             folder="Loop-1")
        self.assertEqual(runner.calls, ["open", "tidy"])
        self.assertGreater(failed, 0)
        self.assertIn("at most 500", summary["rows"][0]["error"])
        # a rerun from the failed step goes on with a pattern that is one
        runner, failed, summary = self.rerun(scenario, {"check": [(True, {"Amount": "5", "Pattern": "^[0-9]$"})]},
                                             "check", folder="Flow-10")
        self.assertEqual((failed, runner.calls), (0, ["check", "approve", "close", "tidy"]))

    def test_an_until_that_cannot_be_checked_fails_its_step(self):
        until = {"condition": {"value": "{{status.State}}", "is": "matches", "to": "{{status.P}}"}, "within": 30,
                 "every": 0}
        scenario = self.scenario([self.step("status", until=until, retry=2), self.step("invoice"),
                                  dict(self.step("tidy"), stage="cleanup")])
        runner, failed, summary = self.run_flow(scenario, {"status": [(True, {"State": "Open", "P": "*x"})]})
        self.assertEqual(runner.calls, ["status", "tidy"], "not tried again, not polled")
        step = summary["rows"][0]["steps"][0]
        self.assertEqual(step["status"], "FAIL")
        self.assertIn("could not be checked", step["reason"])

    def test_saving_on_the_page_keeps_the_branches_and_loops(self):
        from e2e import server
        self.branching()
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Web": {"path": "Web-Framework",
                                                                                     "type": "playwright"}}}))
        studio = server.Studio()
        page = studio.get("Flow")
        self.assertEqual(page["flow"][0]["then"], ["approve", "notify"])
        page["items"][0]["notes"] = "changed on the page"
        studio.save("Flow", {"scenario": {k: v for k, v in page.items() if k != "flow"}})
        saved = json.loads((self.tmp / "Scenarios" / "Flow.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["flow"], saved["steps"][0]["comment"]), (page["flow"], "changed on the page"))

    def test_bad_flows_are_refused(self):
        cond = {"value": "{{a.X}}", "is": "empty"}
        for flow in ([{"if": cond, "then": ["zz"]}], [{"while": cond, "repeat": ["a", "c"]}],
                     [{"repeat": ["b"], "times": 0}], [{"if": cond, "then": ["b"]}, {"if": cond, "then": ["b"]}],
                     [{"while": cond, "repeat": ["b", "c"]}, {"if": cond, "then": ["a", "b"]}],
                     [{"if": cond, "then": ["b"], "loop": 1}]):
            with self.subTest(flow=flow), self.assertRaises(ConfigError):
                self.scenario([self.step("a"), self.step("b"), self.step("c")], flow=flow)


class Service:
    """A loopback service: GET /orders/<n> answers {"order": n, "state": ...}; POST /orders keeps what it got."""

    def __init__(self, case):
        import http.server
        import threading
        self.calls, self.state = [], "Open"
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                service.calls.append(("GET", self.path, self.headers.get("Authorization")))
                if self.path.startswith("/go?"):                 # a redirect to the address after "to="
                    self.send_response(302)
                    self.send_header("Location", self.path.split("to=", 1)[1])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path.startswith("/big"):
                    self.answer(200, {"text": "x" * 5000})
                elif self.path.startswith("/orders/"):
                    self.answer(200, {"order": self.path.rsplit("/", 1)[1], "state": service.state,
                                      "lines": [{"sku": "A1"}]})
                else:
                    self.answer(404, {"error": "no such thing"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                service.calls.append(("POST", self.path, body))
                self.answer(201, {"order": "ORD-7", "got": body})

            def do_DELETE(self):
                service.calls.append(("DELETE", self.path, None))
                self.send_response(204)
                self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class ApiSteps(FlowCase):
    HOSTS = {"API_HOSTS": {"*": "127.0.0.1"}}        # the loopback service is allowed (SEC-73)

    def setUp(self):
        super().setUp()
        self.service = Service(self)
        import os
        os.environ["FLOW_SERVICE_TOKEN"] = "tok-123-secret"
        self.addCleanup(os.environ.pop, "FLOW_SERVICE_TOKEN", None)

    def run_flow(self, scenario, script, **kwargs):
        kwargs.setdefault("config", self.HOSTS)
        return super().run_flow(scenario, script, **kwargs)

    def refused(self, summary):
        """(status of the first step, the run's failure reason); REFUSED: the run was refused before any step ran."""
        if not summary["rows"]:
            return "REFUSED", summary["first_failure"]["reason"]
        return summary["rows"][0]["steps"][0]["status"], summary["first_failure"]["reason"]

    # ---- SEC-73: only the allowed hosts, by every way an address reaches a call ----

    def test_a_host_not_allowed_is_refused_and_not_called(self):
        port = self.service.url.rsplit(":", 1)[1]
        for config in ({}, {"API_HOSTS": {"*": "api.example.test"}}, {"API_HOSTS": {"QA": "127.0.0.1"}},
                       {"API_HOSTS": {"*": "*.0.0.1, localhost"}}, {"API_HOSTS": {"*": f"127.0.0.1:{int(port) + 1}"}}):
            with self.subTest(config=config):
                shutil.rmtree(self.tmp / "Results", ignore_errors=True)
                scenario = self.scenario([self.api("status", url=f"{self.service.url}/orders/9")])
                runner, failed, summary = self.run_flow(scenario, {}, config=config)
                status, reason = self.refused(summary)
                self.assertEqual(status, "REFUSED")         # DEC-07: before any step runs
                if "listed yet" in reason:                  # nothing listed at all: the no-list wording
                    self.assertIn(f"calls {self.host}.", reason)
                else:
                    self.assertIn(f"not allowed for a run with no environment: {self.host}", reason)
                self.assertIn("Platform settings > Automation Scenario Builder > Folder settings > Runs (Hosts API steps may call)", reason)
                self.assertEqual(self.service.calls, [])

    def test_the_hosts_are_those_of_the_runs_environment(self):
        config = {"API_HOSTS": {"QA": "127.0.0.1", "UAT": "uat.example.test"}}
        scenario = self.scenario([self.api("status", url=f"{self.service.url}/orders/9")])
        runner, failed, summary = self.run_flow(scenario, {}, config=config, environment="uat")
        self.assertIn("the environment 'uat': 127.0.0.1", self.refused(summary)[1])
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(scenario, {}, config=config, environment="QA")
        self.assertEqual(failed, 0)
        self.assertEqual(len(self.service.calls), 1)

    def test_a_steps_own_environment_decides_its_hosts_over_the_runs_environment(self):
        # GAP-65: the run is in UAT (no host allowed), the step names QA (loopback allowed): the step's own applies
        config = {"API_HOSTS": {"QA": "127.0.0.1", "UAT": "uat.example.test"}}
        own = {**self.api("status", url=f"{self.service.url}/orders/9"), "environment": "QA"}
        runner, failed, summary = self.run_flow(self.scenario([own]), {}, config=config, environment="UAT")
        self.assertEqual(failed, 0)
        self.assertEqual(len(self.service.calls), 1)
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        other = {**own, "environment": "UAT"}
        runner, failed, summary = self.run_flow(self.scenario([other]), {}, config=config, environment="QA")
        self.assertIn("the environment 'UAT'", self.refused(summary)[1])

    def test_a_host_made_by_a_reference_or_a_secret_is_checked_too(self):
        import os
        os.environ["FLOW_HOST"] = "evil.example.test"
        self.addCleanup(os.environ.pop, "FLOW_HOST", None)
        for url in ("http://{{secret:Flow Host}}/x", "{{scenario.Base}}/x", "http://127.0.0.1@{{scenario.Host}}/x",
                    "http://{{scenario.Host}}#@127.0.0.1/"):
            with self.subTest(url=url):
                shutil.rmtree(self.tmp / "Results", ignore_errors=True)
                scenario = self.scenario([self.api("a", url=url)],
                                         data={"Base": "http://evil.example.test", "Host": "evil.example.test"})
                runner, failed, summary = self.run_flow(scenario, {})
                status, reason = self.refused(summary)
                self.assertEqual(status, "FAIL")            # built from data: refused at its own step, same words
                self.assertIn("This step calls a server that is not allowed for a run with no environment", reason)
                self.assertIn("Platform settings > Automation Scenario Builder > Folder settings > Runs (Hosts API steps may call)", reason)
                self.assertIn(reason, json.dumps(summary["first_failure"]["reason"]))   # what the job page shows
                if "secret" in url:                 # a secret is not shown, even as the refused host
                    self.assertNotIn("evil.example.test", json.dumps(summary))
        self.assertEqual(self.service.calls, [])

    def test_a_dry_run_refuses_a_host_not_allowed(self):
        scenario = self.scenario([self.api("status", url="http://api.example.test/x")])
        runner, failed, summary = self.run_flow(scenario, {}, dryrun=True)
        self.assertEqual(self.refused(summary)[0], "REFUSED")
        self.assertIn("not allowed for a run with no environment: api.example.test", self.refused(summary)[1])

    # ---- DEC-07: the whole run is refused before any step runs, in one plain message ----

    @property
    def host(self):
        return self.service.url.rsplit("/", 1)[1]                  # the fixture's address: 127.0.0.1:<port>

    PATH = "An administrator adds them in Platform settings > Automation Scenario Builder > Folder settings > Runs (Hosts API steps may call)."

    def two_unlisted(self):
        return self.scenario([self.api("fine", url=f"{self.service.url}/orders/9"),
                              self.api("a", url="http://api.example.test/x"),
                              self.api("b", url="https://pay.example.test:8443/y"),
                              self.api("again", url="http://api.example.test/z")])

    def test_a_run_with_unlisted_servers_is_refused_before_any_step_runs_listing_all_of_them(self):
        config = {"API_HOSTS": {"qa": "127.0.0.1"}}
        for dry in (False, True):
            with self.subTest(dry=dry):
                shutil.rmtree(self.tmp / "Results", ignore_errors=True)
                runner, failed, summary = self.run_flow(self.two_unlisted(), {}, config=config, environment="qa",
                                                        dryrun=dry)
                self.assertEqual(summary["rows"], [])                       # no step ran, not even the listed one
                self.assertEqual(self.service.calls, [])
                self.assertEqual(summary["first_failure"]["reason"],
                                 "This run calls servers that are not allowed for the environment 'qa': "
                                 "api.example.test, pay.example.test:8443. Nothing was run. " + self.PATH)
                self.assertEqual(summary["error"], summary["first_failure"]["reason"])
                self.assertGreaterEqual(failed, 1)

    def test_with_no_list_for_the_environment_the_message_says_so(self):
        runner, failed, summary = self.run_flow(self.two_unlisted(), {}, config={}, environment="qa")
        self.assertEqual(summary["first_failure"]["reason"],
                         "No servers are listed yet for API steps in the environment 'qa': this run calls "
                         f"{self.host}, api.example.test, pay.example.test:8443. Nothing was run. " + self.PATH)

    def test_an_empty_or_garbled_list_counts_as_no_list_and_one_environments_list_is_not_anothers(self):
        for value in ("", None, 5, [" ", ""], {"qa": ""}, {"qa": None}, {"*": 7, "uat": "127.0.0.1"}, "[[", {}):
            with self.subTest(value=value):
                shutil.rmtree(self.tmp / "Results", ignore_errors=True)
                scenario = self.scenario([self.api("s", url=f"{self.service.url}/orders/9")])
                runner, failed, summary = self.run_flow(scenario, {}, config={"API_HOSTS": value}, environment="qa")
                self.assertEqual(summary["rows"], [], summary)
                # nothing usable listed: the no-list wording; a junk entry is a list that holds no such host
                start = ("This run calls" if value in ({"*": 7, "uat": "127.0.0.1"}, "[[")
                         else "No servers are listed yet for API steps in the environment 'qa'")
                self.assertTrue(summary["first_failure"]["reason"].startswith(start), summary["first_failure"])
                self.assertEqual(self.service.calls, [])

    def test_listed_servers_run_with_a_name_a_port_a_list_and_the_star_environment(self):
        port = self.service.url.rsplit(":", 1)[1]
        for config in ({"API_HOSTS": {"qa": "127.0.0.1"}}, {"API_HOSTS": {"QA": f"127.0.0.1:{port}"}},
                       {"API_HOSTS": {"*": "127.0.0.1"}}, {"API_HOSTS": {"*": ["x.test", "127.0.0.1"]}}):
            with self.subTest(config=config):
                shutil.rmtree(self.tmp / "Results", ignore_errors=True)
                self.service.calls.clear()
                scenario = self.scenario([self.api("s", url=f"{self.service.url}/orders/9")])
                runner, failed, summary = self.run_flow(scenario, {}, config=config, environment="qa")
                self.assertEqual(failed, 0, summary)
                self.assertEqual(len(self.service.calls), 1)
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)    # a "*.domain" entry names sub-domains
        scenario = self.scenario([self.api("s", url="http://api.svc.test/x")])
        runner, failed, summary = self.run_flow(scenario, {}, config={"API_HOSTS": {"*": "*.svc.test"}},
                                                environment="qa", dryrun=True)
        self.assertEqual(failed, 0, summary)

    def test_only_the_steps_the_run_would_run_are_checked(self):
        scenario = self.scenario([self.api("old", url="http://api.example.test/x"),
                                  self.api("s", url=f"{self.service.url}/orders/9"),
                                  {**self.api("off", url="http://off.example.test/x"), "disabled": True}])
        runner, failed, summary = self.run_flow(scenario, {}, start="s")       # from a step: earlier ones are not run
        self.assertEqual((failed, len(self.service.calls)), (0, 1))
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(scenario, {})                  # from the start: "old" is refused
        self.assertIn("api.example.test", summary["first_failure"]["reason"])
        self.assertNotIn("off.example.test", summary["first_failure"]["reason"])

    def test_each_steps_own_environment_is_named_in_the_message(self):
        config = {"API_HOSTS": {"QA": "127.0.0.1"}}
        own = {**self.api("a", url="http://uat.example.test/x"), "environment": "UAT"}
        runner, failed, summary = self.run_flow(self.scenario([own, self.api("b", url="http://api.example.test/y")]),
                                                {}, config=config, environment="QA")
        reason = summary["first_failure"]["reason"]
        self.assertIn("the environment 'UAT': uat.example.test", reason)
        self.assertIn("the environment 'QA': api.example.test", reason)
        self.assertIn("Platform settings > Automation Scenario Builder > Folder settings > Runs (Hosts API steps may call)", reason)

    def test_the_check_before_a_run_and_the_portals_start_refuse_with_the_same_message(self):
        from e2e import server
        from e2e.runner import precheck
        from qeip.web import ApiError
        found = precheck(self.two_unlisted(), self.frameworks, {"TEST_DATA_FORMAT": "json"}, environment="qa")
        self.assertFalse(found["ok"])
        self.assertEqual(found["problems"][0]["message"], found["hosts_message"])
        self.assertTrue(found["hosts_message"].startswith("No servers are listed yet"))
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Web": {"path": "Web-Framework",
                                                                                     "type": "playwright"}}}))
        (self.tmp / "config.json").write_text(json.dumps({"API_HOSTS": {"uat": "127.0.0.1"}}))
        self.scenario([self.api("fine", url=f"{self.service.url}/orders/9"),
                       self.api("a", url="http://api.example.test/x")])
        studio = server.Studio()
        for mode in ("run", "dry"):
            with self.subTest(mode=mode), self.assertRaises(ApiError) as refused:
                studio.refuse_unchecked("Flow", {"mode": mode, "environment": "qa"})
            self.assertEqual(refused.exception.status, 422)
            self.assertEqual(refused.exception.args[0],
                             "No servers are listed yet for API steps in the environment 'qa': this run calls "
                             f"{self.host}, api.example.test. Nothing was run. " + self.PATH)
        with self.assertRaises(ApiError) as other:               # uat lists 127.0.0.1 only: the other server counts
            studio.refuse_unchecked("Flow", {"mode": "dry", "environment": "uat"})
        self.assertEqual(other.exception.args[0],
                         "This run calls a server that is not allowed for the environment 'uat': api.example.test. "
                         "Nothing was run. An administrator adds it in Platform settings > Automation Scenario "
                         "Builder > Folder settings > Runs (Hosts API steps may call).")

    def test_a_run_started_by_the_scenario_builder_edition_names_that_editions_screen(self):
        scenario = self.scenario([self.api("a", url="http://api.example.test/x"),
                                  self.api("b", url="http://{{scenario.Host}}/y")], data={"Host": "h.example.test"})
        runner, failed, summary = self.run_flow(scenario, {}, edition="scenario_builder")
        self.assertIn("in Administration > Folder settings > Runs (Hosts API steps may call)",
                      summary["first_failure"]["reason"])
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)       # at a step (an address built from data) too
        scenario = self.scenario([self.api("b", url="http://{{scenario.Host}}/y")], data={"Host": "h.example.test"})
        runner, failed, summary = self.run_flow(scenario, {}, edition="scenario_builder")
        self.assertIn("in Administration > Folder settings > Runs", summary["rows"][0]["steps"][0]["reason"])

    def test_which_addresses_are_checked_up_front(self):
        from e2e import api_steps
        for url, up_front in ((" http://api.example.test/x", True), ("HTTP://API.Example.Test/x", True),
                              ("http://api.example.test/x/{{create.Order}}?a={{b}}", True),
                              ("http://{{scenario.Host}}/x", False), ("http://api.{{scenario.Domain}}/x", False),
                              ("{{scenario.Base}}/x", False), ("ftp://api.example.test/x", False),
                              ("http://user:pw@api.example.test/x", True)):
            with self.subTest(url=url):
                scenario = self.scenario([self.api("a", url=url)], data={"Host": "h", "Domain": "d", "Base": "b"})
                message = api_steps.scenario_message(scenario, {}, "qa", 0, 0)
                self.assertEqual(bool(message), up_front, message)
                if up_front:
                    self.assertIn("api.example.test", message)
                    self.assertNotIn("pw", message)             # never the user name or password of an address

    def test_an_uppercase_host_and_an_ipv6_literal_match_the_list_and_are_shown_as_written_in_lower_case(self):
        from e2e import api_steps
        scenario = self.scenario([self.api("a", url="HTTP://API.Example.TEST/x"), self.api("b", url="http://[::1]:9000/y")])
        self.assertIsNone(api_steps.scenario_message(scenario, {"API_HOSTS": {"*": "api.example.test, [::1]:9000"}}, None, 0, 1))
        message = api_steps.scenario_message(scenario, {"API_HOSTS": {"*": "other.test"}}, None, 0, 1)
        self.assertIn("api.example.test, [::1]:9000.", message)

    def test_a_clean_up_step_is_checked_even_when_the_run_starts_after_it_in_the_list(self):
        scenario = self.scenario([self.api("s", url=f"{self.service.url}/orders/9"),
                                  {**self.api("tidy", url="http://tidy.example.test/x"), "stage": "cleanup"}])
        runner, failed, summary = self.run_flow(scenario, {}, start="s")
        self.assertEqual(summary["rows"], [])
        self.assertIn("tidy.example.test", summary["first_failure"]["reason"])

    def test_a_secret_built_host_is_never_shown_in_the_message_at_the_start_of_a_run(self):
        import os
        os.environ["FLOW_HOST"] = "secret-host.example.test"
        self.addCleanup(os.environ.pop, "FLOW_HOST", None)
        scenario = self.scenario([self.api("a", url="http://{{secret:Flow Host}}/x"),
                                  self.api("b", url="http://api.example.test/y")])
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertIn("api.example.test", summary["first_failure"]["reason"])    # refused up front, by the literal one
        self.assertNotIn("secret-host.example.test", json.dumps(summary))
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(self.scenario([self.api("a", url="http://{{secret:Flow Host}}/x")]), {})
        self.assertEqual(summary["rows"][0]["steps"][0]["status"], "FAIL")      # at its own step, the host hidden
        self.assertNotIn("secret-host.example.test", json.dumps(summary))

    def test_a_redirect_goes_only_to_an_allowed_host_and_loses_the_authorization_on_another_host(self):
        port = self.service.url.rsplit(":", 1)[1]
        auth = {"Authorization": "Bearer {{secret:Flow Service Token}}"}
        scenario = self.scenario([self.api("go", url=f"{self.service.url}/go?to=http://evil.example.test/x",
                                           headers=auth)])
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertIn("sent on to a server that is not allowed", self.refused(summary)[1])
        self.assertIn("evil.example.test", self.refused(summary)[1])
        self.assertEqual(len(self.service.calls), 1)
        # to another allowed host (localhost is the same service): followed, without the Authorization header
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        scenario = self.scenario([self.api("go", url=f"{self.service.url}/go?to=http://localhost:{port}/orders/9",
                                           headers=auth, keep={"State": "state"})])
        self.service.calls.clear()
        runner, failed, summary = self.run_flow(scenario, {}, config={"API_HOSTS": {"*": "127.0.0.1, localhost"}})
        self.assertEqual(failed, 0, json.dumps(summary["rows"][0]["steps"]))
        self.assertEqual([c[2] for c in self.service.calls], ["Bearer tok-123-secret", None])
        # to the same host: the header stays
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        scenario = self.scenario([self.api("go", url=f"{self.service.url}/go?to=/orders/9", headers=auth)])
        self.service.calls.clear()
        self.run_flow(scenario, {})
        self.assertEqual([c[2] for c in self.service.calls], ["Bearer tok-123-secret"] * 2)

    def test_an_answer_longer_than_the_cap_is_refused(self):
        from unittest import mock
        from e2e import api_steps
        scenario = self.scenario([self.api("big", url=f"{self.service.url}/big")])
        with mock.patch.object(api_steps, "ANSWER_MAX", 1000):
            runner, failed, summary = self.run_flow(scenario, {})
        self.assertIn("the answer is longer than", self.refused(summary)[1])

    def test_host_rules(self):
        from e2e.api_steps import allowed_hosts, host_allowed
        hosts = allowed_hosts({"API_HOSTS": {"*": "a.example.test", "qa": "*.svc.test, 10.0.0.5:8443, [::1]:9000"}},
                              "QA")
        self.assertEqual(hosts, ["a.example.test", "*.svc.test", "10.0.0.5:8443", "[::1]:9000"])
        for url, ok in (("https://a.example.test/x", True), ("http://A.EXAMPLE.TEST.:81/x", True),
                        ("https://b.svc.test/x", True), ("https://svc.test/x", False),
                        ("https://evilsvc.test/x", False), ("https://10.0.0.5:8443/", True),
                        ("https://10.0.0.5/", False), ("http://[::1]:9000/", True), ("http://[::1]:9001/", False),
                        ("ftp://a.example.test/", False), ("file:///etc/passwd", False),
                        ("http://a.example.test@169.254.169.254/", False), ("http://169.254.169.254/", False),
                        ("http://a.example.test:bad/", False)):
            with self.subTest(url=url):
                self.assertEqual(host_allowed(url, hosts), ok)
        self.assertEqual(allowed_hosts({}, "QA"), [])
        self.assertEqual(allowed_hosts({"API_HOSTS": ["x.test"]}, None), ["x.test"])

    def test_the_folder_settings_screen_edits_the_allowed_hosts(self):
        from e2e.folder_admin import FOLDER_FIELDS
        from qeip import schema
        clean, errors = schema.validate_changes(FOLDER_FIELDS, {"API_HOSTS": {"QA": "api.qa.test, *.svc.test"}})
        self.assertEqual((clean, errors), ({"API_HOSTS": {"QA": "api.qa.test, *.svc.test"}}, {}))

    def api(self, step_id, **api):
        return {"id": step_id, "api": api}

    def test_an_api_step_calls_checks_and_keeps_a_value_for_later_steps(self):
        scenario = self.scenario([
            self.api("create", method="POST", url=f"{self.service.url}/orders", body={"sku": "{{scenario.Sku}}"},
                     status=201, keep={"Order": "order"}),
            self.api("status", url=f"{self.service.url}/orders/{{{{create.Order}}}}",
                     headers={"Authorization": "Bearer {{secret:Flow Service Token}}"},
                     expect={"state": "Open", "lines.0.sku": {"is": "not empty"}}, keep={"State": "state"}),
            self.step("ship")], data={"Sku": "A1"})
        runner, failed, summary = self.run_flow(scenario, {})
        steps = summary["rows"][0]["steps"]
        self.assertEqual(failed, 0, json.dumps(steps, indent=1))
        self.assertEqual((steps[0]["produced"], steps[1]["produced"]), ({"Order": "ORD-7"}, {"State": "Open"}))
        self.assertEqual(self.service.calls[0], ("POST", "/orders", {"sku": "A1"}))
        self.assertEqual(self.service.calls[1], ("GET", "/orders/ORD-7", "Bearer tok-123-secret"))
        kept = (self.tmp / "Results" / "run1").rglob("*.json")
        self.assertFalse(any("tok-123-secret" in f.read_text(encoding="utf-8") for f in kept))   # never written

    def test_an_api_step_fails_on_its_status_or_an_expected_value_and_says_why(self):
        scenario = self.scenario([self.api("status", url=f"{self.service.url}/orders/9", expect={"state": "Shipped"}),
                                  self.step("ship")])
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertEqual([s["status"] for s in summary["rows"][0]["steps"]], ["FAIL", "NOT RUN"])
        self.assertIn("'state' is 'Open', expected equals 'Shipped'", summary["first_failure"]["reason"])
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        scenario = self.scenario([self.api("nothing", url=f"{self.service.url}/nothing")])
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertIn("status is 404", summary["first_failure"]["reason"])

    def test_wait_until_a_back_end_event_by_an_api_step(self):
        until = {"condition": {"value": "{{status.State}}", "is": "equals", "to": "Shipped"}, "within": 20,
                 "every": 0.2}
        scenario = self.scenario([dict(self.api("status", url=f"{self.service.url}/orders/9", keep={"State": "state"}),
                                       until=until)])
        import threading
        threading.Timer(0.5, lambda: setattr(self.service, "state", "Shipped")).start()
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertEqual(failed, 0)
        self.assertGreater(len(self.service.calls), 1)

    def test_wait_until_with_a_light_check_calls_the_service_not_the_step_again(self):
        # GAP-67: the step runs once; each poll is one API call whose kept value the condition reads
        check = {"url": f"{self.service.url}/orders/9", "keep": {"State": "state"}}
        until = {"condition": {"value": "{{order.State}}", "is": "equals", "to": "Shipped"}, "within": 20,
                 "every": 0.2, "check": check}
        scenario = self.scenario([dict(self.step("order"), until=until), self.step("pay")])
        import threading
        threading.Timer(0.6, lambda: setattr(self.service, "state", "Shipped")).start()
        runner, failed, summary = self.run_flow(scenario, {"order": [(True, {"State": "Open"})]})
        self.assertEqual((failed, runner.calls), (0, ["order", "pay"]))        # the step ran once
        self.assertGreater(len(self.service.calls), 1)                         # the service was polled
        self.assertEqual(summary["rows"][0]["steps"][0]["produced"]["State"], "Shipped")
        # without "check" the step itself runs again each poll (as before)
        plain = dict(until, check=None)
        del plain["check"]
        scenario = self.scenario([dict(self.step("order"), until=plain)])
        runner, failed, summary = self.run_flow(scenario, {"order": [(True, {"State": "Open"}), (True, {"State": "Shipped"})]})
        self.assertEqual(runner.calls, ["order", "order"])

    def test_a_bad_light_check_is_refused_and_a_failing_one_ends_at_the_time_limit(self):
        until = {"condition": {"value": "{{order.State}}", "is": "equals", "to": "Shipped"}, "within": 1,
                 "every": 0.2}
        with self.assertRaises(ConfigError):
            self.scenario([dict(self.step("order"), until=dict(until, check={"url": ""}))])
        with self.assertRaises(ConfigError):
            self.scenario([dict(self.step("order"), until=dict(until, check={"url": "http://x.test", "nope": 1}))])
        check = {"url": f"{self.service.url}/nothing", "keep": {"State": "state"}}      # answers 404
        scenario = self.scenario([dict(self.step("order"), until=dict(until, check=check))])
        runner, failed, summary = self.run_flow(scenario, {"order": [(True, {"State": "Open"})]})
        self.assertEqual((failed, runner.calls), (1, ["order"]))
        self.assertIn("waited", summary["first_failure"]["reason"])

    def test_a_dry_run_calls_nothing_and_a_missing_secret_is_found_before_the_run(self):
        from e2e.runner import precheck
        scenario = self.scenario([self.api("status", url=f"{self.service.url}/orders/9",
                                           headers={"X-Key": "{{secret:Flow Missing Key}}"})])
        runner, failed, summary = self.run_flow(scenario, {}, dryrun=True)
        self.assertEqual((failed, self.service.calls), (0, []))
        found = precheck(scenario, self.frameworks, {"TEST_DATA_FORMAT": "json", **self.HOSTS})
        self.assertFalse(found["ok"])
        self.assertIn("FLOW_MISSING_KEY", found["problems"][0]["message"])

    def test_set_up_first_and_clean_up_always(self):
        steps = [dict(self.api("seed", method="POST", url=f"{self.service.url}/orders", body={},
                               keep={"Order": "order"}), stage="setup"),
                 self.step("buy"), self.step("pay"),
                 dict(self.api("remove", method="DELETE", url=f"{self.service.url}/orders/{{{{seed.Order}}}}"),
                      stage="cleanup")]
        runner, failed, summary = self.run_flow(self.scenario(steps), {"buy": [(False, {})]})
        self.assertEqual([s["status"] for s in summary["rows"][0]["steps"]], ["PASS", "FAIL", "NOT RUN", "PASS"])
        self.assertEqual(self.service.calls[-1], ("DELETE", "/orders/ORD-7", None))
        # a set-up step that fails: the main steps do not run, even with stop_on_failure false; the clean-up does
        shutil.rmtree(self.tmp / "Results", ignore_errors=True)
        runner, failed, summary = self.run_flow(self.scenario([dict(self.step("seed"), stage="setup"), self.step("buy"),
                                                               dict(self.step("tidy"), stage="cleanup")],
                                                              stop_on_failure=False), {"seed": [(False, {})]})
        self.assertEqual(runner.calls, ["seed", "tidy"])
        self.assertEqual(summary["rows"][0]["steps"][1]["reason"], "a set-up step failed")

    def test_clean_up_runs_after_a_stop(self):
        from e2e.runner import request_stop
        scenario = self.scenario([self.step("buy"), self.step("pay"), dict(self.step("tidy"), stage="cleanup")])
        runner = FakeRunner(scenario, self.frameworks, {})
        run_step = runner.run_step

        def stop_after(plan, step_dir):
            out = run_step(plan, step_dir)
            if plan.step.id == "buy":
                request_stop(self.tmp / "Results" / "run2")
            return out
        runner.run_step = stop_after
        runner.run(self.tmp / "Results" / "run2")
        summary = json.loads((self.tmp / "Results" / "run2" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(runner.calls, ["buy", "tidy"])
        self.assertTrue(summary["stopped"])

    def test_bad_api_steps_and_stages_are_refused(self):
        for steps in ([self.api("a", url="")], [self.api("a", url="http://x", method="FETCH")],
                      [dict(self.api("a", url="http://x"), framework="Web")],
                      [self.api("a", url="http://x", expect={"x": {"is": "bigger", "to": 1}})],
                      [dict(self.step("a"), stage="cleanup"), self.step("b")],
                      [dict(self.step("a"), stage="later")]):
            with self.subTest(steps=steps), self.assertRaises(ConfigError):
                self.scenario(steps)

    def test_the_page_keeps_an_api_step_when_it_saves(self):
        from e2e import server
        content = {"name": "Flow", "steps": [dict(self.api("status", url="http://127.0.0.1:1/x", keep={"S": "state"}),
                                                  title="Order status", stage="setup", retry=1)]}
        items = server.to_items(content)
        self.assertEqual((items[0]["type"], items[0]["name"]), ("API", "Order status"))
        saved, messages = server.to_content({"name": "Flow", "items": items})
        self.assertEqual(saved["steps"], content["steps"])


class VersionsAndLinks(FlowCase):
    def studio(self):
        from e2e import server
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Web": {"path": "Web-Framework",
                                                                                     "type": "playwright"}}}))
        return server.Studio()

    def test_every_save_is_kept_compared_and_put_back(self):
        studio = self.studio()
        studio.create({"name": "Flow"})
        page = studio.get("Flow")
        page["items"] = [{"id": "buy", "framework": "Web", "type": "Test", "name": "buy.spec.ts::*"}]
        studio.save("Flow", {"scenario": page})
        page = studio.get("Flow")
        page["items"].append({"id": "pay", "framework": "Web", "type": "Test", "name": "pay.spec.ts::*"})
        studio.save("Flow", {"scenario": page})
        kept = studio.versions("Flow")["versions"]
        self.assertEqual([(v["note"], v["steps"]) for v in kept], [("saved", 2), ("saved", 1), ("created", 0)])
        changes = studio.compare("Flow", kept[1]["id"], "current")["changes"]
        self.assertEqual([(c["step"], c["change"]) for c in changes], [("pay", "added")])
        studio.restore("Flow", kept[1]["id"])
        saved = json.loads((self.tmp / "Scenarios" / "Flow.json").read_text(encoding="utf-8"))
        self.assertEqual([s["id"] for s in saved["steps"]], ["buy"])
        kept = studio.versions("Flow")["versions"]
        self.assertEqual(len(kept), 4)                          # the put-back is a save too: nothing is lost
        self.assertTrue(kept[0]["note"].startswith("restored"))
        self.assertEqual(studio.compare("Flow", kept[1]["id"], kept[0]["id"])["changes"][0]["step"], "pay")
        from qeip.web import ApiError
        for bad in ("../Flow", "20260101-000000-000000"):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                studio.restore("Flow", bad)

    def test_a_save_that_removes_a_step_the_flow_names_is_refused_and_the_scenario_still_loads(self):
        from qeip.web import ApiError
        studio = self.studio()
        self.scenario([self.step("check"), self.step("approve"), self.step("reject")],
                      flow=[{"if": {"value": "{{check.Amount}}", "is": "more than", "to": "1000"},
                             "then": ["approve"], "else": ["reject"]}])
        path = self.tmp / "Scenarios" / "Flow.json"
        before = path.read_bytes()
        versions_before = studio.versions("Flow")["versions"]
        page = studio.get("Flow")
        page["items"] = [i for i in page["items"] if i["id"] != "reject"]
        with self.assertRaises(ApiError) as refused:
            studio.save("Flow", {"scenario": page})
        self.assertEqual(refused.exception.status, 422)
        self.assertIn("reject", str(refused.exception))
        self.assertEqual(path.read_bytes(), before)                       # the file stays as it was
        self.assertEqual(len(load_scenario(path, self.frameworks).steps), 3)
        self.assertEqual(studio.versions("Flow")["versions"], versions_before)    # no version of a refused save
        page = studio.get("Flow")                                          # a valid save still works, with its version
        page["description"] = "changed"
        studio.save("Flow", {"scenario": page})
        self.assertEqual(len(load_scenario(path, self.frameworks).steps), 3)
        self.assertEqual(len(studio.versions("Flow")["versions"]), len(versions_before) + 1)

    def test_a_renamed_scenario_keeps_its_versions(self):
        studio = self.studio()
        studio.create({"name": "Flow"})
        page = studio.get("Flow")
        page.update(name="Order flow", items=[{"id": "buy", "framework": "Web", "type": "Test", "name": "buy.spec.ts::*"}])
        studio.save("Flow", {"scenario": page})
        self.assertEqual(len(studio.versions("Order flow")["versions"]), 2)

    def test_a_deleted_scenarios_versions_go_with_it(self):
        # BUG-81: a new scenario of a deleted one's name inherited its history
        studio = self.studio()
        studio.create({"name": "Flow"})
        page = studio.get("Flow")
        page.update(name="Order flow", items=[{"id": "buy", "framework": "Web", "type": "Test", "name": "buy.spec.ts::*"}])
        studio.save("Flow", {"scenario": page})                 # renamed: its versions go with it
        studio.delete("Order flow")
        self.assertFalse((self.tmp / "Scenarios" / ".versions" / "Order flow").exists())
        binned = list((self.tmp / "Results" / "Deleted Scenarios").glob("Order flow-*-versions"))
        self.assertEqual(len(binned), 1)
        self.assertEqual(len(list(binned[0].glob("*.json"))), 2, "kept in the bin, beside the scenario")
        studio.create({"name": "Order flow"})
        self.assertEqual([v["note"] for v in studio.versions("Order flow")["versions"]], ["created"])
        copy = studio.copy("Order flow")["name"]                   # a copy's history is its own
        self.assertEqual(len(studio.versions(copy)["versions"]), 1)

    def test_copies_and_bins_of_one_name_take_a_word_never_a_counter(self):
        # NEW-248: a second copy, and a second history binned in one second, are told apart by a word
        import re
        from e2e import versions
        studio = self.studio()
        studio.create({"name": "Flow"})
        names = [studio.copy("Flow")["name"] for _ in range(3)]
        self.assertEqual(names[0], "Flow (copy)")
        self.assertEqual(len(set(names)), 3)
        self.assertFalse([n for n in names if re.search(r"\d", n)], names)
        studio.copy(names[0])                                   # a copy of a copy
        bin_folder = self.tmp / "Results" / "Deleted Scenarios"
        for _ in range(2):
            (self.tmp / "Scenarios" / ".versions" / "Flow").mkdir(parents=True, exist_ok=True)
            (self.tmp / "Scenarios" / ".versions" / "Flow" / "1.json").write_text("{}", encoding="utf-8")
            self.assertTrue(versions.removed("Flow", bin_folder, "20260101-000000"))
        kept = sorted(p.name for p in bin_folder.glob("Flow-*-versions"))
        self.assertEqual(len(kept), 2, kept)
        self.assertEqual(kept[0], "Flow-20260101-000000-copy-versions", "a word, not a counter")

    def test_dot_names_never_reach_the_scenarios_folder(self):
        # BUG-81: ".." made the versions folder the Scenarios folder itself; every way a name comes in refuses it
        from e2e import versions, workbook
        from qeip.web import ApiError
        studio = self.studio()
        studio.create({"name": "Flow"})
        for bad in (".", "..", "...", "Flow."):
            with self.subTest(way="create", bad=bad), self.assertRaises(ApiError):
                studio.create({"name": bad})
            with self.subTest(way="save as", bad=bad), self.assertRaises(ApiError):
                studio.save("Flow", {"scenario": dict(studio.get("Flow"), name=bad)})
            with self.subTest(way="import", bad=bad), self.assertRaises(ApiError):
                studio.import_({"file": {"kind": "VALIQE scenario", "scenario": {"name": bad, "steps": []}},
                                "name": bad})
            with self.subTest(way="a version", bad=bad), self.assertRaises(ApiError):
                studio.version(bad, "20260101-000000-000000")
            with self.subTest(way="the workbook", bad=bad):
                _, messages = workbook.builder_to_scenario({"Scenario Name": bad}, [])
                self.assertTrue(any(m[0] == "ERROR" and m[1] == "Scenario Name" for m in messages), messages)
            with self.subTest(way="the versions themselves", bad=bad), self.assertRaises(versions.NoVersion):
                versions.folder(bad)
        self.assertEqual(sorted(p.name for p in (self.tmp / "Scenarios").iterdir()), [".versions", "Flow.json"])
        self.assertEqual(sorted(p.name for p in (self.tmp / "Scenarios" / ".versions").iterdir()), ["Flow"])

    def test_requirement_and_defect_links(self):
        studio = self.studio()
        self.scenario([self.step("buy")])
        out = studio.links("Flow", {"requirements": [{"id": "REQ-12", "url": "https://tracker.example/REQ-12",
                                                      "title": "Order to cash"}], "defects": ["DEF-3"]})
        self.assertEqual(out["requirements"][0]["id"], "REQ-12")
        page = studio.get("Flow")
        self.assertEqual((page["requirements"][0]["url"], page["defects"]), ("https://tracker.example/REQ-12",
                                                                            [{"id": "DEF-3"}]))
        page["items"][0]["notes"] = "changed"
        studio.save("Flow", {"scenario": {k: v for k, v in page.items() if k not in ("requirements", "defects")}})
        scenario = load_scenario(self.tmp / "Scenarios" / "Flow.json", self.frameworks)
        self.assertEqual(([r["id"] for r in scenario.requirements], [d["id"] for d in scenario.defects]),
                         (["REQ-12"], ["DEF-3"]))
        self.assertTrue(studio.links("Flow", {"independent": True})["independent"])
        took = studio.links("Flow", {"data_reservation": {"take": "one free row", "pool": "Customers"}})
        self.assertEqual(took["data_reservation"], {"take": "one free row", "pool": "Customers"})
        self.assertEqual(load_scenario(self.tmp / "Scenarios" / "Flow.json", self.frameworks).reservation["pool"],
                         "Customers")
        self.assertTrue(load_scenario(self.tmp / "Scenarios" / "Flow.json", self.frameworks).independent)
        from qeip.web import ApiError
        for bad in ({"requirements": [{"id": "R1", "url": "javascript:alert(1)"}]}, {"defects": [{"id": ""}]},
                    {"independent": "yes"}, {"data_reservation": {"take": "all of them"}},
                    {"defects": ["D1", "d1"]}):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                studio.links("Flow", bad)


class SideBySide(FlowCase):
    def make(self, name, independent):
        path = self.tmp / "Scenarios" / f"{name}.json"
        path.write_text(json.dumps({"name": name, "independent": independent, "steps": [self.step("work")]}))
        return load_scenario(path, self.frameworks)

    def test_independent_scenarios_run_side_by_side_and_the_others_after(self):
        import threading
        import time
        from e2e.runner import RUN_LOCK, run_group
        scenarios = [self.make("One", True), self.make("Two", True), self.make("Three", True), self.make("Desk", False)]
        live, most, seen_lock, guard = [0], [0], [], threading.Lock()

        class Slow(FakeRunner):
            def run_step(self, plan, step_dir):
                with guard:
                    live[0] += 1
                    most[0] = max(most[0], live[0])
                seen_lock.append((self.scenario.name, (Path(step_dir).parents[1] / RUN_LOCK).is_file()))
                time.sleep(0.4)
                with guard:
                    live[0] -= 1
                return super().run_step(plan, step_dir)

        out = io.StringIO()
        folders = [self.tmp / "Results" / s.name for s in scenarios]
        runners = []

        def make_runner(scenario, console, lock):
            runner = Slow(scenario, self.frameworks, {}, lock=lock)
            runner.out = console
            runners.append(runner)
            return runner
        done = run_group(scenarios, make_runner, folders, parallel=3, out=out)
        self.assertEqual([(name, failed) for name, failed, _ in done], [(s.name, 0) for s in scenarios])
        self.assertEqual(most[0], 3, "the three independent ones ran at once")
        self.assertEqual(runners[-1].scenario.name, "Desk", "the one not independent ran after them")
        self.assertTrue(all(held for _, held in seen_lock), "the group held the folder's run lock")
        self.assertFalse((self.tmp / "Results" / RUN_LOCK).exists())
        self.assertIn("[Two] --- 01 work", out.getvalue())
        self.assertTrue(all((f / "run.json").is_file() for f in folders))

    def test_one_at_a_time_without_parallel(self):
        from e2e.runner import run_group
        scenarios = [self.make("One", True), self.make("Two", True)]
        order = []

        def make_runner(scenario, console, lock):
            self.assertTrue(lock, "each run takes the lock itself")
            order.append(scenario.name)
            return FakeRunner(scenario, self.frameworks, {})
        run_group(scenarios, make_runner, [self.tmp / "Results" / "a", self.tmp / "Results" / "b"], parallel=1,
                  out=io.StringIO())
        self.assertEqual(order, ["One", "Two"])

    def test_runs_side_by_side_in_the_same_second_get_their_own_run_number(self):
        # BUG-80: {{run.number}} was the seconds since 2020, the same for runs (and rows) started in one second
        import subprocess
        from unittest import mock
        from e2e import runner as runner_module
        from e2e.runner import run_group
        (self.tmp / "Test Data").mkdir()
        scenarios = [self.make("One", True), self.make("Two", True), self.make("Three", True)]
        (self.tmp / "Test Data" / "Three.json").write_text(json.dumps({"Data": [{"A": "1"}, {"A": "2"}]}))
        base = int(time.time() - runner_module.RUN_EPOCH) + 10 ** 6        # a second no run of this process had
        frozen = runner_module.RUN_EPOCH + base
        with mock.patch.object(runner_module, "RUN_NUMBERS", self.tmp / "numbers"), \
                mock.patch.object(runner_module.time, "time", return_value=frozen):
            done = run_group(scenarios, lambda s, console, lock: FakeRunner(s, self.frameworks, {}, lock=lock),
                             [self.tmp / "Results" / s.name for s in scenarios], parallel=3, out=io.StringIO())
        numbers = [r["run_number"] for _, _, folder in done
                   for r in json.loads((Path(folder) / "run.json").read_text(encoding="utf-8"))["rows"]]
        self.assertEqual(len(numbers), 4, "three runs, one of two data rows")
        self.assertEqual(len(set(numbers)), 4, numbers)
        self.assertTrue(all(base <= n < base + 10 for n in numbers), "still the seconds, or just after")
        # runs of other processes (the portal's runs, a command line) never take the same one either
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from e2e.runner import new_run_number; "
                "print(new_run_number(now=float(sys.argv[2]), folder=sys.argv[3]))")
        got = [subprocess.run([sys.executable, "-c", code, str(PLATFORM), str(frozen), str(self.tmp / "numbers")],
                              capture_output=True, text=True, check=True).stdout.strip() for _ in range(2)]
        self.assertEqual(len(set(got) | {str(n) for n in numbers}), 6, got)


class DataReservation(FlowCase):
    def test_a_data_row_is_held_by_one_run_at_a_time(self):
        from e2e.runner import RunBusy, reserve_rows
        (self.tmp / "Test Data").mkdir()
        (self.tmp / "Test Data" / "Flow.json").write_text(json.dumps({"Data": [{"Customer": "A1"}, {"Customer": "A2"}]}))
        scenario = self.scenario([self.step("work")])
        held = reserve_rows(self.tmp / "Results", "Flow", [1], {"scenario": "another run", "results": "elsewhere"})
        try:
            with self.assertRaises(RunBusy) as caught:
                self.run_flow(scenario, {})
            self.assertIn("data row 1 of Flow is held by the run of 'another run'", str(caught.exception))
            held += reserve_rows(self.tmp / "Results", "Flow", [2], {"scenario": "x", "results": "y"})  # row 2: free
        finally:
            from e2e.runner import release_rows
            release_rows(held)
        runner, failed, summary = self.run_flow(scenario, {})       # free again: it runs, and holds both rows
        self.assertEqual((failed, summary["reserved"]), (0, {"pool": "Flow", "rows": [1, 2]}))
        self.assertEqual(list((self.tmp / "Results" / ".reserved").glob("*.json")), [], "released at its end")

    def test_one_free_row_of_a_shared_pool(self):
        from e2e.runner import release_rows, reserve_rows
        (self.tmp / "Test Data").mkdir()
        (self.tmp / "Test Data" / "Flow.json").write_text(json.dumps({"Data": [{"Customer": "A1"}, {"Customer": "A2"},
                                                                                {"Customer": "A3"}]}))
        scenario = self.scenario([self.step("work")], data_reservation={"pool": "Customers", "take": "one free row"})
        held = reserve_rows(self.tmp / "Results", "Customers", [1], {"scenario": "another", "results": "r"})
        self.addCleanup(release_rows, held)
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertEqual(summary["reserved"], {"pool": "Customers", "rows": [2]})
        self.assertEqual([r["row"] for r in summary["rows"]], [2])
        self.assertEqual(json.loads((Path(summary["rows"][0]["steps"][0]["folder"]).parent / "run.json")
                                    .read_text(encoding="utf-8"))["reserved"]["rows"], [2])

    def test_a_reservation_left_by_a_run_that_ended_is_taken(self):
        (self.tmp / "Results" / ".reserved").mkdir(parents=True)
        (self.tmp / "Results" / ".reserved" / "Flow - row 1.json").write_text(json.dumps({"pid": 999999,
                                                                                          "scenario": "gone"}))
        runner, failed, summary = self.run_flow(self.scenario([self.step("work")]), {})
        self.assertEqual(failed, 0)

    def test_bad_reservations_are_refused(self):
        for bad in ({"take": "two rows"}, {"pool": "../x"}, {"pool": "A", "when": "now"}):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.scenario([self.step("a")], data_reservation=bad)

    def test_a_reservation_is_left_over_after_a_day_or_half_written(self):
        # BUG-82: a reservation of a live process id (Windows reuses them) held its row for good; so did a file left
        # half written
        import os
        from datetime import datetime, timedelta
        from e2e.runner import LOCK_MAX_HOURS, RunBusy, _row_file
        folder = self.tmp / "Results" / ".reserved"
        folder.mkdir(parents=True)
        held = _row_file(self.tmp / "Results", "Flow", 1)
        alive = os.getppid()                         # a live process that is not this one
        scenario = self.scenario([self.step("work")])
        held.write_text(json.dumps({"pid": alive, "scenario": "other", "started": datetime.now().isoformat()}))
        with self.assertRaises(RunBusy):
            self.run_flow(scenario, {})
        old = (datetime.now() - timedelta(hours=LOCK_MAX_HOURS + 1)).isoformat()
        held.write_text(json.dumps({"pid": alive, "scenario": "other", "started": old}))
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertEqual((failed, summary["reserved"]["rows"]), (0, [1]), "older than a day: left over")
        held.write_text("")                          # half written, a minute ago
        os.utime(held, (time.time() - 60, time.time() - 60))
        runner, failed, summary = self.run_flow(scenario, {})
        self.assertEqual(failed, 0)
        held.write_text("")                          # being written now: held
        with self.assertRaises(RunBusy):
            self.run_flow(scenario, {})

    def test_the_run_and_the_portals_scheduler_name_a_pool_alike(self):
        # BUG-82: the scheduler named the default pool after the scenario, the run after its data sheet, and compared
        # names as written: it saw no clash, and the second run failed busy instead of waiting
        from e2e.runner import data_pool, pool_key
        from qeip.e2e_bridge import E2EBuilder
        (self.tmp / "Test Data").mkdir()
        (self.tmp / "Test Data" / "Flow.json").write_text(json.dumps({"Data": [{"Customer": "A1"}]}))
        runner, failed, summary = self.run_flow(self.scenario([self.step("work")]), {})
        self.assertEqual(summary["reserved"]["pool"], data_pool(self.tmp / "Scenarios" / "Flow.json"))
        self.assertEqual(data_pool("x/Flow.json", {"pool": " Customers "}), "Customers")
        self.assertEqual(pool_key("Customers"), pool_key("customers"))

        def job(name, pool):
            return {"params": {"e2e_scenario": name, "beside": True, "data_rows": [{"pool": pool, "rows": [1]}]}}
        self.assertFalse(E2EBuilder.may_run_beside(job("One", "Customers"), [job("Two", "customers")]),
                         "one pool, whatever its case: the second waits")
        self.assertTrue(E2EBuilder.may_run_beside(job("One", "Customers"), [job("Two", "Orders")]))



class LibraryFamilyWords(VersionsAndLinks):
    """NEW-207: the library tells the Run tab what each family of the folder's frameworks does with the browser and
    the extra options, in the family maps' words, so no screen code names a family."""

    def test_the_library_carries_the_run_words_of_the_folder_s_families_only(self):
        from e2e import families
        studio = self.studio()
        kinds = {f.kind for f in studio.frameworks().values()}
        got = studio.library()["families"]
        self.assertTrue(got, "the fixture folder has a framework")
        self.assertEqual([g["id"] for g in got], [n for n in families.names() if n in kinds])
        for g in got:
            fam = families.family(g["id"])
            self.assertEqual(g["label"], fam["label"])
            self.assertEqual(g["without_browser"], fam["screen"]["without_browser"])
            self.assertEqual(g["run_options"], fam["screen"].get("run_options") or "")

    def test_a_project_member_gets_the_words_of_the_project_s_families_only(self):
        """Project separation (misuse): a folder shared by two projects does not tell one project's member, through
        the library, which other families the other project's frameworks are of."""
        from types import SimpleNamespace as NS
        from qeip.e2e_bridge import E2EBuilder
        studio = NS(frameworks=lambda: {"Web": NS(kind="robot"), "Other": NS(kind="playwright")})
        builder = NS(allowed=lambda _studio: {"Web"})
        out = {"items": [], "frameworks": ["Web", "Other"],
               "families": [{"id": "playwright", "label": "P"}, {"id": "robot", "label": "R"}]}
        got = E2EBuilder.in_project(builder, studio, "/api/library", out)
        self.assertEqual([g["id"] for g in got["families"]], ["robot"])
        builder = NS(allowed=lambda _studio: None)
        self.assertEqual(E2EBuilder.in_project(builder, studio, "/api/library", out)["families"], out["families"],
                         "a folder no project limits keeps every family of its frameworks")


class HiddenFramework(VersionsAndLinks):
    """FW-D: a framework hidden on the Frameworks screen is hidden from the Scenario Builder; scenarios that use it say so."""

    def test_a_studio_hides_what_its_own_hidden_object_says_not_a_global(self):
        """ARC-49: the hidden folders are held by an object a Studio owns; the shared one stays as it was."""
        from e2e import hidden
        studio = self.studio()
        studio.hidden = hidden.Hidden([self.tmp / "Web-Framework"])
        self.assertEqual([f["hidden"] for f in server_context(studio)["frameworks"]], [True])
        self.assertFalse(hidden.is_hidden(self.tmp / "Web-Framework"))
        self.assertEqual(studio.library()["hidden_frameworks"], ["Web"])

    def test_hidden_framework_leaves_lists_and_new_steps_but_existing_scenarios_say_so(self):
        from e2e import hidden
        from qeip.web import ApiError
        studio = self.studio()
        studio.create({"name": "Flow"})
        page = studio.get("Flow")
        page["items"] = [{"id": "a", "framework": "Web", "type": "Test", "name": "a.spec.ts", "data": {}, "variables": {},
                          "capture": {}}]
        studio.save("Flow", {"scenario": page})
        self.addCleanup(hidden.set_roots, [])
        self.assertEqual(studio.get("Flow")["hidden_frameworks"], [])
        self.assertEqual([f["hidden"] for f in server_context(studio)["frameworks"]], [False])
        hidden.set_roots([self.tmp / "Web-Framework"])
        self.assertEqual([f["hidden"] for f in server_context(studio)["frameworks"]], [True])
        self.assertNotIn("Web", studio.library()["frameworks"], "not in the framework lists and pickers")
        self.assertEqual(studio.library()["hidden_frameworks"], ["Web"])
        self.assertEqual(studio.get("Flow")["hidden_frameworks"], ["Web"], "the scenario says it uses it")
        self.assertEqual(studio.list()["scenarios"][0]["hidden_frameworks"], ["Web"])
        page = studio.get("Flow")
        studio.save("Flow", {"scenario": page})                     # an existing step stays: the scenario is not broken
        page["items"].append({"id": "b", "framework": "Web", "type": "Test", "name": "b.spec.ts", "data": {},
                              "variables": {}, "capture": {}})
        with self.assertRaises(ApiError) as refused:
            studio.save("Flow", {"scenario": page})                 # a new step of it is not
        self.assertEqual(refused.exception.status, 400)


class RemovedFramework(VersionsAndLinks):
    """SCN-G: a scenario naming a framework frameworks.json no longer has is read-only, never rebound."""

    def test_a_scenario_of_a_removed_framework_opens_read_only_and_is_not_saved(self):
        from qeip.web import ApiError
        studio = self.studio()
        studio.create({"name": "Flow"})
        page = studio.get("Flow")
        self.assertEqual(page["missing_frameworks"], [])
        page["items"] = [{"id": "a", "framework": "Web", "type": "Test", "name": "a.spec.ts", "data": {}, "variables": {},
                          "capture": {}}]
        studio.save("Flow", {"scenario": page})
        self.assertEqual(studio.get("Flow")["missing_frameworks"], [])
        # the framework is renamed: another one now has the same path and the same keywords
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Shop": {"path": "Web-Framework",
                                                                                      "type": "playwright"}}}))
        page = studio.get("Flow")
        self.assertEqual(page["missing_frameworks"], ["Web"])
        before = (self.tmp / "Scenarios" / "Flow.json").read_text(encoding="utf-8")
        page["items"][0]["framework"] = "Shop"               # a client that rebinds the step anyway
        with self.assertRaises(ApiError) as refused:
            studio.save("Flow", {"scenario": page})
        self.assertEqual(refused.exception.status, 409)
        self.assertIn("Web", str(refused.exception))
        self.assertEqual((self.tmp / "Scenarios" / "Flow.json").read_text(encoding="utf-8"), before)


def server_context(studio):
    from e2e import server
    return server.context(studio)

if __name__ == "__main__":
    unittest.main()
