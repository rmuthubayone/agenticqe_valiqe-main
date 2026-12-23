"""NEW-74: the Self-healing tick of a Scenario Builder run. A scenario run's framework steps heal with the standalone
selfheal as a Run job's do (e2e/selfheal.py, qeip/e2e_bridge.py), the result page's card reads and decides the heals
(/api/e2e/jobs/<id>/selfheal), and Accept writes a patch, never the tester's files.

    cd agent/intelligence/tests; SELFHEAL_REPO=<a selfheal checkout> ../../../.venv/Scripts/python.exe -m unittest test_e2e_selfheal -v

The real runs need Robot Framework with the Browser library (and its browsers) and the selfheal repository (SELFHEAL_REPO,
else beside this repository): they skip without. The page is a file on disk; nothing outside the machine is used.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402  (sets E2E_PROJECT and the import path)

import e2e.config  # noqa: E402
from e2e import families, selfheal  # noqa: E402
from qeip import selfheal_runs  # noqa: E402
from qeip.api import Platform  # noqa: E402
from qeip.web import ApiError  # noqa: E402

REAL_SELFHEAL = Path(os.environ["SELFHEAL_REPO"])      # helpers.py: a real checkout, else a marker fixture

PAGE = """<!doctype html><title>cart</title>
<button id="checkout" onclick="document.getElementById('done').textContent='checked out'">Checkout</button>
<div id="done"></div>"""

CHECKOUT = """*** Settings ***
Library          Browser
Suite Setup      New Browser    chromium    headless=True
Test Setup       Set Browser Timeout    1s
Test Teardown    Close Page

*** Variables ***
${CHECKOUT}      id=checkout-old

*** Test Cases ***
Checkout
    New Page    ${SITE}
    Click    ${CHECKOUT}
    Get Text    id=done    ==    checked out
"""


def snapshot(folder):
    """{relative file: hash} of a folder: a framework left as it was."""
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(folder).rglob("*")) if p.is_file()}

fake_selfheal = helpers.fake_selfheal      # the one fixture (agent/tests/selfheal_fixture.py)


class Real(unittest.TestCase):
    """Scenario runs started through the platform, Robot steps healed by the real selfheal."""

    @classmethod
    def setUpClass(cls):
        try:
            import Browser  # noqa: F401
            import robot  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("Robot Framework with the Browser library is not installed")
        if not (REAL_SELFHEAL / "selfheal" / "__main__.py").is_file():
            raise unittest.SkipTest("the selfheal repository is not beside (SELFHEAL_REPO)")
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-heal-"))
        if make_frameworks(cls.tmp) is None:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise unittest.SkipTest("no framework with the data layer (a framework of E2E_PROJECT)")
        for folder in ("Scenarios", "Test Data", "Results", "site"):
            (cls.tmp / folder).mkdir()
        (cls.tmp / "site" / "cart.html").write_text(PAGE, encoding="utf-8")
        alpha = cls.tmp / "Alpha-Framework"
        (alpha / "Tests" / "Shop" / "Checkout.robot").write_text(CHECKOUT, encoding="utf-8")
        cls.site = (cls.tmp / "site" / "cart.html").as_uri()
        cls.project = e2e.config.PROJECT
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.p = Platform(cls.paths, start_threads=False)
        config = cls.tmp / "selfheal.json"
        config.write_text(json.dumps({"wait_retry": "4s", "environment_stop_after": 0,
                                      "chain": [{"provider": "code"}]}), encoding="utf-8")
        cls.p.settings.save({"scenario.project": str(cls.tmp), "selfheal.folder": str(REAL_SELFHEAL),
                             "selfheal.config": str(config)})
        step = {"id": "checkout", "framework": "Alpha", "test": "Tests/Shop/Checkout.robot",
                "variables": {"SITE": cls.site}}
        (cls.tmp / "Scenarios" / "Checkout Flow.json").write_text(
            json.dumps({"name": "Checkout Flow", "data": {}, "steps": [step]}, indent=2), encoding="utf-8")
        (cls.tmp / "Scenarios" / "Checkout Again.json").write_text(
            json.dumps({"name": "Checkout Again", "data": {}, "steps": [step]}, indent=2), encoding="utf-8")
        (cls.tmp / "Scenarios" / "Waiting.json").write_text(
            json.dumps({"name": "Waiting", "data": {}, "steps": [{"id": "pause", "wait": 1}]}, indent=2), encoding="utf-8")
        cls.alpha = alpha
        cls.before = snapshot(alpha)

    @classmethod
    def tearDownClass(cls):
        cls.p.close()
        cls._repo.__exit__(None, None, None)
        e2e.config.use_project(cls.project)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def start(self, **body):
        started = self.p.e2e.run("Checkout Flow", {"mode": "run", "browser": "headless", **body})
        return started["job"], self.wait(started["job"])

    def wait(self, job_id):
        end = time.monotonic() + 240
        while time.monotonic() < end:
            job = self.p.e2e.job(job_id)
            if job["status"] != "RUNNING":
                return job
            time.sleep(0.5)
        self.fail("the run did not finish")

    def test_a_ticked_run_heals_a_moved_element_proposes_it_and_accept_writes_a_patch_only(self):
        job_id, job = self.start(selfheal=True)
        self.assertEqual(job["status"], "PASS", "\n".join(job["lines"][-30:]))
        self.assertEqual(job["selfheal"]["adapter"], "scenario")
        found = self.p.e2e.selfheal(job_id)
        self.assertTrue(found["on"])
        (report,) = [r for r in found["reports"] if r.get("written")]
        self.assertEqual(report["summary"]["healed"], 1, report)
        (proposal,) = report["proposals"]
        # DEC-35: what selfheal learns is VALIQE's, one area per project and framework
        state = self.p.commands.selfheal_state("Alpha")
        self.assertTrue(state.is_dir() and any(state.iterdir()), state)
        self.assertEqual(state.parent.parent.name, "selfheal_state")
        # Accept: a patch (the platform setting write_files is off), the framework's files as they were
        done = self.p.e2e.selfheal_decide(job_id, {"report": report["name"], "proposal": proposal["id"],
                                                   "decision": "accept"})
        self.assertTrue(done.get("ok"), done)
        self.assertEqual(snapshot(self.alpha), self.before, "the tester's framework is not edited")
        output = self.paths.resolve(job["selfheal"]["output"])
        self.assertTrue(any(p.suffix in (".patch", ".diff") or "patch" in p.name.lower() for p in output.rglob("*")
                            if p.is_file()), "Accept writes a patch")
        rows = self.p.store._db.execute("SELECT action, target FROM audit WHERE action = 'selfheal_accept'").fetchall()
        self.assertIn(("selfheal_accept", job_id), [tuple(r) for r in rows], "decisions are audited")

    def test_unticked_runs_without_healing_and_the_page_says_so(self):
        job_id, job = self.start(selfheal=False)
        self.assertEqual(job["status"], "FAIL", "the moved element is not healed")
        self.assertEqual(job["selfheal"], {"off": "not ticked for this run"})
        self.assertEqual(self.p.e2e.selfheal(job_id)["reports"], [])
        self.assertEqual(self.p.e2e.selfheal(job_id)["off"], "not ticked for this run")

    def test_not_installed_a_ticked_run_is_refused_in_plain_words_and_a_decision_is_too(self):
        """NEW-83: self-healing is required on the server: no quiet run without it."""
        job_id, _job = self.start(selfheal=True)
        self.p.settings.save({"selfheal.folder": "nowhere"})
        try:
            with self.assertRaises(ApiError) as refused:
                self.start(selfheal=True)
            self.assertEqual(refused.exception.status, 400)
            self.assertIn("Self-healing is not installed on this server", json.dumps(refused.exception.detail))
            with self.assertRaises(ApiError) as raised:
                self.p.e2e.selfheal_decide(job_id, {"report": "x", "proposal": "y", "decision": "accept"})
            self.assertEqual(raised.exception.status, 409)
            self.assertIn("Self-healing is not installed", raised.exception.message)
        finally:
            self.p.settings.save({"selfheal.folder": str(REAL_SELFHEAL)})

    def test_the_setting_is_the_ticks_default(self):
        self.p.settings.save({"selfheal.enabled": False})
        try:
            _id, off = self.start()                       # no tick sent: the setting decides
            self.assertIn("turned off", off["selfheal"]["off"])
            _id, on = self.start(selfheal=True)           # a person ticks it anyway
            self.assertEqual(on["status"], "PASS")
        finally:
            self.p.settings.save({"selfheal.enabled": True})
        _id, default = self.start()                       # on by default
        self.assertEqual(default["status"], "PASS")

    def several(self, **request):
        """A schedule's or a Teams request's several scenarios, as the platform starts them (kind "scenarios")."""
        (job_id,) = self.p.submit("scenarios", {"scenarios": ["Checkout Flow", "Checkout Again"], **request})
        return job_id, self.wait(job_id)

    def test_a_two_scenario_schedule_with_the_setting_on_heals_and_shows_the_card(self):
        # A fix a person accepted in an earlier test of this class is in the throwaway project's learning store, and
        # a step that passes with an accepted fix is settled (ARC-54: not shown as healed again). This test starts
        # without it.
        shutil.rmtree(self.paths.agent / "learning", ignore_errors=True)
        job_id, job = self.several()
        self.assertEqual(job["status"], "PASS", chr(10).join(job["lines"][-30:]))
        self.assertEqual(job["selfheal"]["adapter"], "scenario")
        found = self.p.e2e.selfheal(job_id)
        written = [r for r in found["reports"] if r.get("written")]
        self.assertEqual([r["summary"]["healed"] for r in written], [1, 1], found)
        self.assertEqual(len({r["name"] for r in written}), 2, "a folder of records for each scenario's step")

    def test_a_two_scenario_schedule_with_the_setting_off_shows_the_off_line_and_a_tick_still_heals(self):
        self.p.settings.save({"selfheal.enabled": False})
        try:
            _id, off = self.several()
            self.assertIn("turned off", off["selfheal"]["off"])
            self.assertEqual(off["status"], "FAIL")
            _id, ticked = self.several(selfheal=True)            # the request carries the tick
            self.assertEqual((ticked["status"], ticked["selfheal"]["adapter"]), ("PASS", "scenario"))
            _id, unticked = self.several(selfheal=False)
            self.assertEqual(unticked["selfheal"], {"off": "not ticked for this run"})
        finally:
            self.p.settings.save({"selfheal.enabled": True})

    def test_a_scenario_run_at_the_model_limit_runs_without_healing(self):
        from qeip.usage import QUOTA_OFF, QuotaReached

        def check(kind, project, now=None, uses_model=False, units=1):
            if uses_model:
                raise QuotaReached("default", "limit reached")
        with mock.patch.object(self.p.usage, "check", side_effect=check):
            _id, one = self.start(selfheal=True)
            _id, many = self.several()
        self.assertEqual((one["selfheal"], many["selfheal"]), ({"off": QUOTA_OFF}, {"off": QUOTA_OFF}))
        self.assertEqual((one["status"], many["status"]), ("FAIL", "FAIL"), "it ran (without healing)")

    def test_dec33_a_scenario_run_while_claudes_plan_limit_holds_runs_without_healing_and_says_so(self):
        wait = {"message": "Claude limit reached, resumes at 14:05", "since": time.time() - 60, "until": time.time() + 600}
        self.p.usage.claude_waits_hook = lambda: [wait]
        self.p.usage.needs_claude_hook = lambda kind: True
        try:
            _id, one = self.start(selfheal=True)
            _id, many = self.several()
            _id, plain = self.start(selfheal=False)          # a run that did not ask for healing: its own reason
        finally:
            self.p.usage.claude_waits_hook = self.p.model_routing.claude_waits
            self.p.usage.needs_claude_hook = self.p.model_routing.uses_claude
            from qeip.config import update_json
            update_json(self.p.usage.file, lambda data: data.pop("claude_limit", None), {})     # the platform's memory of it
        for job in (one, many):
            self.assertTrue(job["selfheal"]["off"].startswith("Claude's plan limit was reached at "), job["selfheal"])
            self.assertEqual(job["status"], "FAIL", "it ran (without healing)")
        self.assertEqual(plain["selfheal"], {"off": "not ticked for this run"})

    def test_a_run_again_of_a_run_that_was_off_for_another_reason_keeps_that_reason(self):
        self.p.settings.save({"selfheal.config": str(self.tmp / "missing.json")})
        try:
            _id, job = self.start(selfheal=True)
            self.assertIn("not set up", job["selfheal"]["off"])
            again = self.p.e2e.rerun(Path(job["results"]).name)
            self.assertIn("not set up", self.wait(again["job"])["selfheal"]["off"])
        finally:
            self.p.settings.save({"selfheal.config": str(self.tmp / "selfheal.json")})

    def test_selfheals_model_calls_of_a_scenario_run_reach_the_ledger(self):
        job_id, job = self.start(selfheal=True)
        output = self.paths.resolve(job["selfheal"]["output"])
        step = next(d for d in output.iterdir() if (d / "selfheal").is_dir())
        (step / "selfheal" / "records-9.jsonl").write_text(json.dumps({"id": "z1", "decision": {"usage": [
            {"provider": "claude", "model": "sonnet", "prompt_tokens": 9, "output_tokens": 1}]}}) + chr(10), encoding="utf-8")
        for _ in range(2):
            selfheal_runs.meter(self.p.store, self.paths, self.p.store.get_job(job_id))
        rows = self.p.store.rows("model_calls", {"job_id": job_id, "agent": "selfheal"}, limit=10)
        self.assertEqual([(r["model"], r["calls"]) for r in rows], [("sonnet", 1)])

    def test_a_dry_run_and_a_scenario_without_framework_steps_do_not_heal(self):
        started = self.p.e2e.run("Checkout Flow", {"mode": "dry", "selfheal": True})
        self.assertEqual(self.wait(started["job"])["selfheal"], {"off": "a dry run opens no page"})
        started = self.p.e2e.run("Waiting", {"mode": "run", "selfheal": True})
        self.assertIn("no framework steps", self.wait(started["job"])["selfheal"]["off"])

    def test_another_project_cannot_read_or_decide_it(self):
        from qeip.auth import PROJECT
        job_id, job = self.start(selfheal=True)
        found = self.p.e2e.selfheal(job_id)
        (report,) = [r for r in found["reports"] if r.get("written")]
        token = PROJECT.set("someone-else")
        try:
            with self.assertRaises(ApiError) as read:
                self.p.e2e.selfheal(job_id)
            with self.assertRaises(ApiError) as decide:
                self.p.e2e.selfheal_decide(job_id, {"report": report["name"], "proposal": "x", "decision": "accept"})
        finally:
            PROJECT.reset(token)
        self.assertEqual((read.exception.status, decide.exception.status), (404, 404))

    def test_misuse_a_tick_that_is_not_true_or_false_and_a_decision_on_nothing(self):
        with self.assertRaises(ApiError) as raised:
            self.p.e2e.run("Checkout Flow", {"mode": "run", "selfheal": "false"})
        self.assertEqual(raised.exception.status, 400)
        job_id, _job = self.start(selfheal=False)
        with self.assertRaises(ApiError) as raised:       # a run that has no selfheal results takes no decision
            self.p.e2e.selfheal_decide(job_id, {"report": "Run", "proposal": "r1", "decision": "accept"})
        self.assertIn(raised.exception.status, (400, 409))
        with self.assertRaises(ApiError) as raised:       # a run of a job that is no scenario run
            self.p.e2e.selfheal("no-such-job")
        self.assertEqual(raised.exception.status, 404)

    def test_a_run_that_heals_is_counted_as_model_use_and_one_that_does_not_is_not(self):
        with mock.patch.object(self.p.usage, "check", wraps=self.p.usage.check) as check:
            self.start(selfheal=False)
            self.assertFalse(any(c.kwargs.get("uses_model") for c in check.call_args_list))
            self.start(selfheal=True)
            self.assertTrue(any(c.args[0] == "e2e" and c.kwargs.get("uses_model") for c in check.call_args_list))

    def test_the_run_again_from_its_failed_step_keeps_the_tick(self):
        job_id, job = self.start(selfheal=False)
        run_dir = Path(job["results"])
        self.assertEqual(job["status"], "FAIL")
        again = self.p.e2e.rerun(run_dir.name)
        self.assertEqual(self.wait(again["job"])["selfheal"], {"off": "not ticked for this run"})


class Loading(unittest.TestCase):
    """e2e/selfheal.apply on its own: how each family loads selfheal, from its map."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-heal-units-"))
        self.folder = helpers.fake_selfheal(self.tmp / "selfheal-repo")
        self.said = []
        self.runner = SimpleNamespace(dryrun=False, say=self.said.append)
        self.asked = {"folder": str(self.folder), "python": sys.executable, "output": str(self.tmp / "out"),
                      "env": {"PYTHONPATH": str(self.folder), "SELFHEAL_WRITE_FILES": "0"},
                      "states": {"Web": str(self.tmp / "state" / "Web")}}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, kind, name="Web"):
        return SimpleNamespace(framework=SimpleNamespace(name=name, python=sys.executable, family=families.family(kind)))

    def apply(self, kind, command, env=None, **changes):
        with mock.patch.dict(os.environ, {selfheal.ENV: json.dumps({**self.asked, **changes})}):
            return selfheal.apply(self.runner, self.plan(kind), self.tmp / "run" / "01 step", command, dict(env or {}))

    def test_a_playwright_step_loads_the_adapter_and_its_memory_is_its_frameworks(self):
        command = ["node", "cli.js", "test", "--reporter=list,json", "--config", "c.ts"]
        loaded, env = self.apply("playwright", command)
        self.assertTrue(loaded[3].startswith("--reporter=list,json,") and loaded[3].endswith("reporter.js"))
        self.assertIn("register.js", env["NODE_OPTIONS"])
        self.assertEqual(env["SELFHEAL_OUTPUT"], str(self.tmp / "out" / "01 step"))
        self.assertEqual(env["SELFHEAL_STATE_DIR"], str(self.tmp / "state" / "Web"))
        self.assertEqual(env["SELFHEAL_WRITE_FILES"], "0")
        note = json.loads((self.tmp / "out" / "01 step" / selfheal.STATE_NOTE).read_text(encoding="utf-8"))
        self.assertEqual(note["state"], str(self.tmp / "state" / "Web"), "a decision uses the same memory")

    def test_a_robot_step_gets_the_listener_before_its_suite(self):
        command = [sys.executable, "-m", "robot", "--outputdir", "x", "suite.robot"]
        loaded, env = self.apply("robot", command)
        self.assertEqual(loaded[-1], "suite.robot")
        self.assertIn(f"selfheal.Listener;output={self.tmp / 'out' / '01 step'}", loaded[:-1])
        self.assertIn(str(self.folder), loaded[:-1], "its folder on Robot's Python path")
        self.assertEqual(env["SELFHEAL_STATE_DIR"], str(self.tmp / "state" / "Web"))

    def test_nothing_changes_without_the_tick_in_a_dry_run_or_for_a_family_without_selfheal(self):
        command = ["node", "cli.js", "test", "--reporter=list,json"]
        self.assertEqual(selfheal.apply(self.runner, self.plan("playwright"), self.tmp, list(command), {}),
                         (command, {}), "no tick: as it was")
        self.runner.dryrun = True
        self.assertEqual(self.apply("playwright", list(command))[0], command, "a dry run opens no page")
        self.runner.dryrun = False
        plan = self.plan("playwright")
        plan.framework.family = {k: v for k, v in plan.framework.family.items() if k != "selfheal_map"}
        with mock.patch.dict(os.environ, {selfheal.ENV: json.dumps(self.asked)}):
            self.assertEqual(selfheal.apply(self.runner, plan, self.tmp, list(command), {})[0], command)
        self.assertIn("off - this framework has no self-healing adapter", self.said[-1], "never silence")
        self.assertEqual(selfheal.lacking([plan.framework.family]), "this framework has no self-healing adapter")
        self.assertIsNone(selfheal.lacking([plan.framework.family, families.family("robot")]))

    def test_a_python_without_what_selfheal_needs_runs_the_step_without_it(self):
        command = ["py", "-m", "robot", "suite.robot"]
        plan = self.plan("robot")
        plan.framework.python = str(self.tmp / "no-such-python")
        with mock.patch.dict(os.environ, {selfheal.ENV: json.dumps(self.asked)}):
            loaded, _env = selfheal.apply(self.runner, plan, self.tmp / "run" / "01 step", list(command), {})
        self.assertEqual(loaded, command)
        self.assertTrue(any("cannot be imported" in line for line in self.said))

    def test_no_family_is_named_in_the_code(self):
        source = Path(selfheal.__file__).read_text(encoding="utf-8")
        for word in ("playwright\"", "'robot'", "\"robot\""):
            self.assertNotIn(f"== {word}", source)


if __name__ == "__main__":
    unittest.main()
