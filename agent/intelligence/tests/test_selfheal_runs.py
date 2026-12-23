"""
The standalone selfheal in Run jobs (commands.selfheal, frameworks.playwright_selfheal, selfheal_runs.py):
a run started from the Run button heals with it when it is on, a run a build queues never does; the job
keeps its folder, its page reads selfheal's report, and a decision on a proposal is made by selfheal.

    python -m unittest test_selfheal_runs -v      (from agent/intelligence/tests)
"""

import json
import os
import subprocess
import unittest
from unittest import mock
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.frameworks import playwright_selfheal
from qeip import selfheal_runs
from qeip.commands import load_pipeline_module  # noqa: F401

# The selfheal repository beside this one (SELFHEAL_REPO: elsewhere, as from a worktree).
REAL_SELFHEAL = Path(os.environ["SELFHEAL_REPO"])      # helpers.py: a real checkout, else a marker fixture

fake_selfheal = helpers.fake_selfheal      # the one fixture (agent/tests/selfheal_fixture.py)


class SelfhealRuns(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.heal_dir = fake_selfheal(self.paths.repo / "tools" / "selfheal")
        self.p = helpers.choose_framework(Platform(self.paths, start_threads=False))
        self.p.settings.save({"selfheal.folder": "tools/selfheal", "selfheal.enabled": True})

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def job(self, job_id):
        return self.p.store.get_job(job_id)

    def test_a_run_job_heals_and_the_run_a_build_queues_does_not(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        heal = self.job(run_id)["params"]["selfheal"]
        self.assertEqual(heal["adapter"], "robot")
        self.assertTrue(self.paths.resolve(heal["output"]).is_dir(), "the job's own folder for selfheal's records")
        (build_id,) = self.p.submit("build", {"tests": ["t1"]})     # NEW-176: its run is queued when it ends
        self.p.store.update_job(build_id, status="DONE", summary={"tests": [{"test": "t1", "status": "BUILT"}]})
        self.p._queue_follow_up(self.job(build_id))
        after_id = self.job(build_id)["params"]["follow_up"]["queued"]
        self.assertEqual(self.job(after_id)["params"]["after_build"], build_id)
        self.assertNotIn("selfheal", self.job(after_id)["params"], "a build's run is fixed by building again")

    def test_the_run_command_turns_the_orchestrators_listener_on(self):
        heal = self.p.commands.selfheal({})
        self.assertEqual(Path(heal["folder"]), self.heal_dir.resolve())
        title, argv, env, params = self.p.commands.run(self.p._framework_req({"tests": ["t1"]}), heal)[0]
        self.assertEqual(env["QE_SELFHEAL"], heal["folder"])
        self.assertEqual(Path(env["QE_SELFHEAL_OUTPUT"]), self.paths.resolve(params["selfheal"]["output"]).resolve())
        self.assertTrue(env["PYTHONPATH"].startswith(heal["folder"]))
        # without it: nothing set
        title, argv, env, params = self.p.commands.run(self.p._framework_req({"tests": ["t1"]}))[0]
        self.assertNotIn("QE_SELFHEAL", env)
        self.assertNotIn("selfheal", params)

    def test_off_when_unticked_turned_off_or_with_discovery_rounds(self):
        self.assertIsNone(self.p.commands.selfheal({"selfheal": False}))
        (run_id,) = self.p.submit("run", {"tests": ["t1"], "selfheal": False})
        self.assertEqual(self.job(run_id)["params"]["selfheal"], {"off": "not ticked for this run"},
                         "the run's page says plainly that it is off")
        title, argv, env, params = self.p.commands.run(
            self.p._framework_req({"tests": ["t1"], "discover": 1}), self.p.commands.selfheal({}))[0]
        self.assertIn("discovery", params["selfheal"]["off"])
        self.assertNotIn("QE_SELFHEAL", env)
        self.p.settings.save({"selfheal.enabled": False})
        self.assertIsNone(self.p.commands.selfheal({}))

    def test_self_healing_is_on_by_default_and_changing_the_testers_files_is_off_until_the_owner_turns_it_on(self):
        from qeip.config import SETTINGS_FIELDS as schema
        defaults = {s["key"]: s["default"] for s in schema}
        self.assertEqual((defaults["selfheal.enabled"], defaults["selfheal.write_files"]), (True, False))
        self.assertIs(self.p.settings.get("selfheal.write_files"), False)

    def test_accept_is_told_to_write_a_patch_unless_the_owner_allows_files(self):
        heal = self.p.commands.selfheal({})
        self.assertEqual(self.p.commands.selfheal_env(heal)["SELFHEAL_WRITE_FILES"], "0")
        # the run's listener gets the same variable, not only Accept
        title, argv, env, params = self.p.commands.run(self.p._framework_req({"tests": ["t1"]}), heal)[0]
        self.assertEqual(env.get("SELFHEAL_WRITE_FILES"), "0")
        self.p.settings.save({"selfheal.write_files": True})
        self.assertEqual(self.p.commands.selfheal_env(heal)["SELFHEAL_WRITE_FILES"], "1")

    # ---- DEC-35: what selfheal learns lives in VALIQE's data folder, one area per project and framework ----

    def state_of(self, project):
        with mock.patch("qeip.projects.current", return_value=project):
            heal = self.p.commands.selfheal({})
            title, argv, env, params = self.p.commands.run(self.p._framework_req({"tests": ["t1"]}), heal)[0]
        return env, params

    def test_the_run_keeps_what_it_learns_in_the_data_folder_per_project_and_framework(self):
        env, params = self.state_of("alpha")
        state = Path(env["SELFHEAL_STATE_DIR"])
        framework = params["publish_framework"]
        self.assertEqual(state, self.paths.data / "selfheal_state" / "alpha" / framework)
        self.assertEqual(self.paths.resolve(params["selfheal"]["state"]).resolve(), state.resolve(),
                         "the job records it, so a decision uses the same one")
        self.assertEqual(Path(self.state_of(None)[0]["SELFHEAL_STATE_DIR"]).parent.name, "_no-project",
                         "no project and no application: a bucket no project id can match")

    def state_for_app(self, project, app="shop"):
        self.p.commands.owner_hook = lambda name: "xproj" if name == app else "default"
        with mock.patch("qeip.projects.current", return_value=project):
            return Path(self.p.commands.selfheal_state("fw", app))

    def test_a_run_with_no_project_is_kept_under_the_project_that_owns_its_application(self):
        none, scheduled, real_default = (self.state_for_app(None), self.state_for_app("xproj"),
                                         self.state_for_app("default"))
        self.assertEqual(none, scheduled, "a schedule (which saves the project) and a button press share one memory")
        self.assertEqual(none, self.paths.data / "selfheal_state" / "xproj" / "fw")
        self.assertNotEqual(none, real_default, "a real project named default stays separate")
        self.assertEqual(real_default.parent.name, "default")

    def test_the_framework_name_never_leaves_the_projects_folder(self):
        base = (self.paths.data / "selfheal_state" / "alpha").resolve()
        for name in ("../../x", "a/b", "..", "a b", "", None, "C:/win", "..\\..\\x", " .. "):
            with mock.patch("qeip.projects.current", return_value="alpha"):
                folder = Path(self.p.commands.selfheal_state(name)).resolve()
            self.assertEqual(folder.parent, base, repr(name))
            self.assertNotIn("..", folder.name)

    def test_an_old_job_without_a_recorded_folder_still_decides_with_no_variable(self):
        seen = {}

        def fake_run(command, **kw):
            seen["env"] = kw["env"]
            return subprocess.CompletedProcess(command, 0, '{"ok": true, "message": "done"}\n', "")
        env, params = self.state_of("alpha")
        params = dict(params, selfheal={k: v for k, v in params["selfheal"].items() if k != "state"})
        job = {"id": "old", "params": params}       # a job from before: no recorded folder
        (self.paths.resolve(params["selfheal"]["output"]) / "t1" / "selfheal").mkdir(parents=True)
        with mock.patch.dict(os.environ), mock.patch.object(selfheal_runs.subprocess, "run", fake_run):
            os.environ.pop("SELFHEAL_STATE_DIR", None)
            done = selfheal_runs.decide(self.paths, job, self.p.commands.selfheal({}), {"PYTHONPATH": "x"},
                                        {"report": "t1", "proposal": "r1", "decision": "reject"})
        self.assertTrue(done["ok"])
        self.assertNotIn("SELFHEAL_STATE_DIR", seen["env"])

    def test_two_projects_never_share_a_state_folder(self):
        one, two = self.state_of("alpha")[0]["SELFHEAL_STATE_DIR"], self.state_of("beta")[0]["SELFHEAL_STATE_DIR"]
        self.assertNotEqual(one, two)
        self.assertFalse(Path(one) in Path(two).parents or Path(two) in Path(one).parents)

    def test_a_playwright_run_gets_the_same_kind_of_folder(self):
        heal = self.p.commands.selfheal({})
        with mock.patch("qeip.projects.current", return_value="alpha"):
            state = self.p.commands.selfheal_state("web-fw")
        job_dir = self.paths.data / "suite_runs" / "x"
        argv2, env, params2 = playwright_selfheal(
            ["node", "cli.js", "test", "--reporter=list", "--config", "c.ts"], {}, {"mode": "live", "results": "r"},
            heal, job_dir, self.p.commands.selfheal_env(heal, state), state)
        self.assertEqual(env["SELFHEAL_STATE_DIR"], str(self.paths.data / "selfheal_state" / "alpha" / "web-fw"))
        self.assertEqual(params2["selfheal"]["state"], str(state))

    def test_a_decision_is_given_the_folder_its_run_used(self):
        env, params = self.state_of("alpha")
        job = {"id": "j", "params": params}
        seen = {}

        def fake_run(command, **kw):
            seen["env"] = kw["env"]
            return subprocess.CompletedProcess(command, 0, '{"ok": true, "message": "done"}\n', "")
        (self.paths.resolve(params["selfheal"]["output"]) / "t1" / "selfheal").mkdir(parents=True)
        with mock.patch.object(selfheal_runs.subprocess, "run", fake_run):
            selfheal_runs.decide(self.paths, job, self.p.commands.selfheal({}), {"PYTHONPATH": "x"},
                                 {"report": "t1", "proposal": "r1", "decision": "reject"})
        self.assertEqual(seen["env"]["SELFHEAL_STATE_DIR"], env["SELFHEAL_STATE_DIR"])

    def test_accept_holds_the_publish_lock_and_leaves_the_script_whole_or_puts_it_back(self):
        """NEW-283: a decision that changes the framework's published file takes the folder's publish lock (a build
        waits for it) and a file it leaves empty is put back, said, and not learned."""
        import json
        import time
        import threading
        script = 'import { test } from "../support/fixtures";' + chr(10) * 2 + 'test("One", async ({ page }) => {' + chr(10) + '  await page.goto("/");' + chr(10) + '});' + chr(10)
        env, params = self.state_of("alpha")
        job = {"id": "j", "params": params}
        report = self.paths.resolve(params["selfheal"]["output"]) / "t1" / "selfheal"
        report.mkdir(parents=True)
        apps = self.paths.repo / "fw-published" / "Apps" / "app"
        spec = apps / "playwright-ts" / "tests" / "One.spec.ts"
        spec.parent.mkdir(parents=True)
        spec.write_text(script, encoding="utf-8")
        (apps / ".generated.json").write_text("{}", encoding="utf-8")       # a folder VALIQE published into
        (report / "report.json").write_text(json.dumps({"proposals": [{"id": "r1", "target": {"file": str(spec)}}]}),
                                            encoding="utf-8")
        from qeip.commands import load_pipeline_module
        engine = load_pipeline_module(self.paths.src / "publish_engine.py")
        seen = {}

        def fake_run(command, **kw):
            def publish():                                      # what a publish takes first
                with engine.publish_lock(apps):
                    seen["got"] = True
            seen["thread"] = threading.Thread(target=publish)
            seen["thread"].start()
            time.sleep(0.3)
            seen["still_waiting"] = "got" not in seen          # the publisher has not got the lock yet
            spec.write_text("", encoding="utf-8")               # selfheal leaves the file empty
            return subprocess.CompletedProcess(command, 0, '{"ok": true, "message": "done"}' + chr(10), "")
        with mock.patch.object(selfheal_runs.subprocess, "run", fake_run), \
                mock.patch.object(selfheal_runs, "learn_accepted") as learned:
            done = selfheal_runs.decide(self.paths, job, self.p.commands.selfheal({}), {"PYTHONPATH": "x"},
                                        {"report": "t1", "proposal": "r1", "decision": "accept"})
        seen["thread"].join(5)
        self.assertTrue(seen["got"], "the publisher got the lock once the decision ended")
        self.assertTrue(seen["still_waiting"], "a publish waits while the decision holds the lock")
        self.assertFalse(done["ok"])
        self.assertIn("One.spec.ts: it is empty", done["message"])
        self.assertEqual(spec.read_text(encoding="utf-8"), script, "put back as it was")
        learned.assert_not_called()

    def test_the_state_outlives_a_deleted_per_job_copy_of_a_git_framework(self):
        import shutil
        state = self.state_of("alpha")[0]["SELFHEAL_STATE_DIR"]
        copy = Path(self.p.frameworks._run_copies()) / "job-1" / "framework"
        copy.mkdir(parents=True)
        self.assertNotIn(copy.parent.resolve(), Path(state).resolve().parents, "the folder is outside every copy")
        Path(state).mkdir(parents=True)
        (Path(state) / "flows.json").write_text("{}", encoding="utf-8")
        shutil.rmtree(copy.parent)
        self.assertTrue((Path(state) / "flows.json").is_file())

    def test_housekeeping_lists_the_state_folder_but_never_ages_it_out(self):
        state = self.paths.data / "selfheal_state" / "alpha" / "fw"
        state.mkdir(parents=True)
        old = state / "heals.json"
        old.write_text("{}", encoding="utf-8")
        long_ago = old.stat().st_mtime - 400 * 86400
        os.utime(old, (long_ago, long_ago))
        self.assertIn("selfheal_state", [name for name, _ in self.p.housekeeping.areas()])
        self.p.housekeeping.clean()
        self.assertTrue(old.is_file())

    def test_a_decision_and_the_next_run_see_one_folder_not_the_frameworks_own(self):
        """Accept (selfheal itself, run for real) writes its undo log in the data folder's state, not in the framework."""
        if not (REAL_SELFHEAL / "selfheal" / "__main__.py").is_file():
            self.skipTest("the selfheal repository is not beside")
        self.p.settings.save({"selfheal.folder": str(REAL_SELFHEAL), "selfheal.write_files": True})
        project = self.paths.repo / "fw"
        helpers.write(project / "Pages" / "shop.locators.json", '{\n  "payButton": {"primary": "#pay-old"}\n}\n')
        with mock.patch("qeip.projects.current", return_value="alpha"):
            (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1"
        helpers.write(output / "selfheal" / "records-1.jsonl", json.dumps({
            "id": "r1", "suite": "shop", "test": "pays", "kind": "1b", "kind_name": "locator changed", "reason": "",
            "environment": False, "healed": True, "old": "#pay-old", "new": "#pay", "variable": "payButton",
            "message": "no element", "mode": "heal", "root": str(project), "adapter": "playwright-ts",
            "decision": {"by": "code"}}) + "\n")
        heal = self.p.commands.selfheal({"selfheal": True})
        done = selfheal_runs.decide(self.paths, job, heal, self.p.commands.selfheal_env(heal),
                                    {"report": "t1", "proposal": "r1", "decision": "accept"})
        self.assertTrue(done["ok"], done)
        state = self.paths.resolve(job["params"]["selfheal"]["state"])
        self.assertTrue((state / "accepted.json").is_file(), "the undo log is in the data folder")
        self.assertFalse((project / ".selfheal").exists(), "nothing is added to the framework's own folder")

    def test_a_run_that_asks_for_self_healing_is_refused_in_plain_words_where_it_is_not_installed(self):
        """NEW-83: self-healing is required on the server: no quiet run without it."""
        self.p.settings.save({"selfheal.folder": "nowhere"})
        for asked in ({}, {"selfheal": True}):
            with self.assertRaises(ValueError) as raised:
                self.p.commands.selfheal_or_why(asked)
            self.assertTrue(raised.exception.args[0]["selfheal"].startswith("Self-healing is not installed on this server"))
            with self.assertRaises(ValueError):
                self.p.submit("run", dict(asked, tests=["t1"]))
        self.assertIsNone(self.p.commands.selfheal({"selfheal": True}), "the read-only views stay answerable")
        self.assertEqual(self.p.commands.selfheal_or_why({"selfheal": False})[0], None, "an unticked run asks for nothing")
        self.p.settings.save({"selfheal.folder": "tools/selfheal", "selfheal.config": "missing.json"})
        self.assertIn("settings file", self.p.commands.selfheal_or_why({"selfheal": True})[1])

    def test_a_tick_that_is_not_true_or_false_is_refused_not_read_as_ticked(self):
        for bad in ("false", 0, "no"):
            with self.assertRaises(ValueError):
                self.p.submit("run", {"tests": ["t1"], "selfheal": bad})

    def test_the_setting_is_only_the_ticks_starting_state(self):
        self.p.settings.save({"selfheal.enabled": False})
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})                       # no tick sent: the default
        self.assertIn("turned off", self.job(run_id)["params"]["selfheal"]["off"])
        (run_id,) = self.p.submit("run", {"tests": ["t1"], "selfheal": True})     # a person ticks it
        self.assertEqual(self.job(run_id)["params"]["selfheal"]["adapter"], "robot")
        self.p.settings.save({"selfheal.enabled": True})
        (run_id,) = self.p.submit("run", {"tests": ["t1"], "selfheal": False})    # and unticks it
        self.assertNotIn("adapter", self.job(run_id)["params"]["selfheal"])

    def test_at_the_model_limit_a_run_that_would_heal_goes_ahead_without_healing(self):
        from qeip.usage import MODEL_KINDS, QUOTA_OFF, QuotaReached

        def check(kind, project, now=None, uses_model=False, units=1):
            if uses_model or kind in MODEL_KINDS:
                raise QuotaReached("default", "limit reached")
        with mock.patch.object(self.p.usage, "check", side_effect=check):
            (run_id,) = self.p.submit("run", {"tests": ["t1"]})              # ticked by default: not refused
            self.assertEqual(self.job(run_id)["params"]["selfheal"], {"off": QUOTA_OFF})
            self.assertEqual(QUOTA_OFF, "the project's model limit is reached")
            (run_id,) = self.p.submit("run", {"tests": ["t1"], "selfheal": False})   # nothing to refuse
            self.assertEqual(self.job(run_id)["params"]["selfheal"], {"off": "not ticked for this run"})
            with self.assertRaises(QuotaReached):                            # a build asks a model for itself: refused
                self.p.submit("build", {"tests": ["t1"]})

    def write_usage(self, output, name="t1"):
        lines = [json.dumps(r) for r in [
            {"id": "r1", "decision": {"by": "claude", "usage": [
                {"provider": "claude", "model": "sonnet", "prompt_tokens": 100, "output_tokens": 20, "seconds": 2.5},
                {"provider": "claude", "model": "sonnet", "prompt_tokens": 50, "output_tokens": 10}]}},
            {"id": "r2", "decision": {"by": "code", "usage": []}},
            {"id": "r3", "decision": {"usage": [{"provider": "local", "model": "qwen", "prompt_tokens": 7,
                                                  "output_tokens": 3}]}}]] + ["not json"]
        helpers.write(output / name / "selfheal" / "records-1.jsonl", chr(10).join(lines) + chr(10))

    def test_selfheals_model_calls_reach_the_ledger_once_however_often_it_is_read(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        self.write_usage(self.paths.resolve(job["params"]["selfheal"]["output"]))
        for _ in range(3):                                                    # a re-ingest, a later decision
            self.assertEqual(selfheal_runs.meter(self.p.store, self.paths, job), 2)
        rows = self.p.store.rows("model_calls", {"job_id": run_id}, limit=100)
        self.assertEqual(sorted((r["agent"], r["model"], r["calls"]) for r in rows),
                         [("selfheal", "qwen", 1), ("selfheal", "sonnet", 2)])
        claude = next(r for r in rows if r["model"] == "sonnet")
        self.assertEqual((claude["detail"]["backend"], claude["detail"]["provider"], claude["detail"]["prompt_tokens"],
                          claude["detail"]["output_tokens"]), ("claude", "claude", 150, 30))
        from qeip.usage import usage_rows
        self.assertEqual({r["backend"] for r in usage_rows(rows)}, {"claude", "local"}, "the Usage screen's reading")

    def test_a_note_that_is_not_a_dict_or_points_outside_the_memory_is_refused(self):
        folder = self.paths.data / "somewhere"
        helpers.write(folder / "valiqe-state.json", "[1, 2]")
        self.assertIsNone(selfheal_runs.state_noted(self.paths, folder))
        helpers.write(folder / "valiqe-state.json", json.dumps({"state": str(self.paths.repo / "fw")}))
        self.assertIsNone(selfheal_runs.state_noted(self.paths, folder), "outside data/selfheal_state")
        helpers.write(folder / "valiqe-state.json", json.dumps({"state": str(self.paths.data / "selfheal_state" / "a" / "fw" / ".." / ".." / ".." / "x")}))
        self.assertIsNone(selfheal_runs.state_noted(self.paths, folder), "a path that climbs out of it")
        inside = self.paths.data / "selfheal_state" / "p" / "fw"
        helpers.write(folder / "valiqe-state.json", json.dumps({"state": str(inside)}))
        self.assertEqual(Path(selfheal_runs.state_noted(self.paths, folder)).resolve(), inside.resolve())

    def test_a_dry_run_does_not_heal_and_says_why(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"], "mode": "dry"})
        self.assertIn("dry run", self.job(run_id)["params"]["selfheal"]["off"])
        self.assertNotIn("adapter", self.job(run_id)["params"]["selfheal"])
        heal = self.p.commands.selfheal({})
        _argv, _env, params = playwright_selfheal(["node", "--reporter=list"], {}, {"mode": "dry"}, heal, Path("x"), {})
        self.assertIn("dry run", params["selfheal"]["off"])

    def test_a_playwright_run_loads_the_adapter_and_its_reporter(self):
        heal = self.p.commands.selfheal({})
        job_dir = self.paths.data / "suite_runs" / "x"
        argv = ["node", "cli.js", "test", "--reporter=list,json,html", "--config", "c.ts"]
        params = {"mode": "live", "results": "data/suite_runs/x"}
        argv2, env, params2 = playwright_selfheal(argv, {"FORCE_COLOR": "0"}, params, heal, job_dir,
                                                  self.p.commands.selfheal_env(heal))
        self.assertTrue(argv2[3].startswith("--reporter=list,json,html,") and argv2[3].endswith("reporter.js"))
        self.assertIn("register.js", env["NODE_OPTIONS"])
        self.assertEqual((env["SELFHEAL_OUTPUT"], env["SELFHEAL_PYTHON"]),
                         (str(job_dir / "selfheal-output"), self.p.commands.python))
        self.assertEqual(params2["selfheal"], {"output": "data/suite_runs/x/selfheal-output", "adapter": "playwright"})
        self.assertEqual(playwright_selfheal(argv, {}, dict(params, mode="dry"), heal, job_dir, {})[0], argv,
                         "a dry run (--list) opens no page")

    def test_the_jobs_reports_are_read_with_their_decisions(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"])
        folder = output / "t1" / "selfheal"
        helpers.write(folder / "report.json", json.dumps({
            "generated": "now", "summary": {"healed": 1, "records": 1, "tests": 1},
            "records": [{"id": "r1", "test": "t1", "keyword": "Click", "message": "x" * 900,
                         "source": str(output / "Shop.resource")}],
            "proposals": [{"id": "r1", "action": "locator", "old": "#a", "new": "#b", "editable": True,
                           "target": {"file": str(output / "Shop.resource"), "line": 4, "name": "${BUY}"},
                           "records": ["r1"], "tests": ["t1"], "seen": 1}],
            "review": {"powershell": "Set-Location 'x'; & 'py' -m selfheal review 'y'"}}))
        helpers.write(folder / "decisions.json", json.dumps({"r1": {"decision": "accepted", "change": "c1"}}))
        found = selfheal_runs.reports(self.paths, job, self.p.commands.selfheal({}))
        (report,) = found["reports"]
        self.assertEqual((report["name"], report["summary"]["healed"]), ("t1", 1))
        (proposal,) = report["proposals"]
        self.assertEqual((proposal["decision"], proposal["where"]), ("accepted", {"file": "Shop.resource", "line": 4,
                                                                                   "name": "${BUY}"}))
        self.assertEqual(proposal["step"]["source"], "Shop.resource", "no folder of the platform's computer")
        self.assertEqual(len(proposal["step"]["message"]), selfheal_runs.MESSAGE_CHARS)
        self.assertTrue(report["review"].startswith("$env:PYTHONPATH="), "the full report's command needs selfheal")
        with self.assertRaises(ValueError):
            selfheal_runs.decide(self.paths, job, {}, {}, {"report": "t1", "proposal": "r1", "decision": "delete"})
        with self.assertRaises(ValueError):
            selfheal_runs.decide(self.paths, job, {}, {}, {"report": "other", "proposal": "r1", "decision": "accept"})
        # BUG-116: a check that does not finish is an answer in words, not a server error
        def too_slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
        with mock.patch.object(selfheal_runs.subprocess, "run", too_slow):
            slow = selfheal_runs.decide(self.paths, job, {"python": "py"}, {},
                                        {"report": "t1", "proposal": "r1", "decision": "accept"}, timeout=3)
        self.assertFalse(slow["ok"])
        self.assertIn("did not finish within 3 seconds", slow["message"])

    def test_an_accepted_element_change_is_kept_as_a_provisional_correction(self):
        """ARC-54 (b): accepting a proposal that puts another locator in a step is learned (one writer, by a person);
        a rejected one, a flow change and a failed accept are not."""
        import tempfile
        from qeip import commands
        real = commands.load_pipeline_module
        src = Path(__file__).resolve().parents[2] / "src"       # the real agent/src, not a copy (one shared secret rule)
        mock.patch.object(commands, "load_pipeline_module", lambda path: real(src / Path(path).name)).start()
        self.addCleanup(mock.patch.stopall)
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        folder = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1" / "selfheal"
        helpers.write(folder / "report.json", json.dumps({
            "generated": "now", "summary": {},
            "records": [{"id": "r1", "test": "pays", "keyword": "Click Pay"}, {"id": "f1", "test": "pays"}],
            "proposals": [{"id": "r1", "action": "locator", "old": "#pay-old", "new": "#pay", "records": ["r1"],
                           "kind_name": "locator changed"},
                          {"id": "f1", "action": "flow", "old": "x", "new": "y", "records": ["f1"]}]}))
        ok = mock.Mock(stdout='{"ok": true, "message": "done"}', stderr="")
        with (tempfile.TemporaryDirectory() as store, mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store}),
              mock.patch.object(selfheal_runs.subprocess, "run", return_value=ok)):
            heal = {"python": "py", "folder": "f"}
            for proposal, decision in (("r1", "reject"), ("f1", "accept")):
                selfheal_runs.decide(self.paths, job, heal, {}, {"report": "t1", "proposal": proposal,
                                                                 "decision": decision})
            learning = commands.load_pipeline_module(src / "learning_store.py")
            self.assertEqual(learning.records(), {}, "a rejection and a flow change are not element choices")
            with mock.patch.object(selfheal_runs.subprocess, "run",
                                   return_value=mock.Mock(stdout='{"ok": false}', stderr="")):
                selfheal_runs.decide(self.paths, job, heal, {}, {"report": "t1", "proposal": "r1",
                                                                 "decision": "accept"})
            self.assertEqual(learning.records(), {}, "an accept that failed changed nothing")
            selfheal_runs.decide(self.paths, job, heal, {}, {"report": "t1", "proposal": "r1", "decision": "accept"})
            (record,) = learning.records().values()
            self.assertEqual((record["status"], record["by"], record["stage"], record["test"]),
                             ("provisional", "person", "locate", "pays"))
            self.assertEqual((record["answer"], record["corrected"]), ({"locator": "#pay-old"}, {"locator": "#pay"}))
            self.assertEqual(record["situation"]["step"], "Click Pay")
            # NEW-322: learned in the application the run was given (its --framework APP), shown to it only
            self.assertEqual(record["app"], job["params"]["framework_app"])
            self.assertTrue(record["app"])
            # a run kept before jobs named it: the rule over the settings it ran with; neither known: no application
            older = {**job, "params": {k: v for k, v in job["params"].items() if k != "framework_app"}}
            self.assertEqual(commands.job_app(older), commands.framework_app(
                (job["params"].get("options") or {}).get("framework"), job.get("app")))
            nameless = {"id": job["id"], "app": None, "params": {"selfheal": job["params"]["selfheal"]}}
            self.assertEqual(commands.job_app(nameless), "")
            helpers.write(folder / "report.json", json.dumps({
                "generated": "now", "summary": {},
                "records": [{"id": "r2", "test": "pays", "keyword": "Click Pay"}],
                "proposals": [{"id": "r2", "action": "locator", "old": "#pay-old", "new": "#pay-2", "records": ["r2"],
                               "kind_name": "locator changed"}]}))
            selfheal_runs.decide(self.paths, nameless, heal, {}, {"report": "t1", "proposal": "r2",
                                                                  "decision": "accept"})
            (kept,) = [r for r in learning.records().values() if r["corrected"] == {"locator": "#pay-2"}]
            self.assertIsNone(kept["app"], "no application known: kept, shown to none")
            # review of NEW-322: the run's project is kept beside its application (Default: a run of no project)
            self.assertEqual(record["project"], "default")
            helpers.write(folder / "report.json", json.dumps({
                "generated": "now", "summary": {},
                "records": [{"id": "r3", "test": "pays", "keyword": "Click Pay"}],
                "proposals": [{"id": "r3", "action": "locator", "old": "#pay-old", "new": "#pay-3", "records": ["r3"],
                               "kind_name": "locator changed"}]}))
            selfheal_runs.decide(self.paths, {**job, "project": "beta"}, heal, {},
                                 {"report": "t1", "proposal": "r3", "decision": "accept"})
            (beta,) = [r for r in learning.records().values() if r["corrected"] == {"locator": "#pay-3"}]
            self.assertEqual((beta["project"], beta["app"]), ("beta", record["app"]))
            for r in (kept, record, beta):              # each verified by a passing run of its own scope
                learning.verify([r["id"]], {"build": "b"}, app=r["app"] or "", project=r["project"] or "")
            mock.patch.multiple(learning, LEARNING="on", MEANING="off").start()     # the words alone: no model asked
            for app in ("", "another"):
                self.assertEqual(learning.examples("locate", "Click Pay", app=app, project="default"), [], app)
            self.assertEqual([r["id"] for r in learning.examples("locate", "Click Pay", app=record["app"],
                                                                 project="default")], [record["id"]])
            self.assertEqual([r["id"] for r in learning.examples("locate", "Click Pay", app=record["app"],
                                                                 project="beta")], [beta["id"]])
            self.assertEqual(learning.examples("locate", "Click Pay", app=record["app"], project=""), [],
                             "a caller of no project: neither project's")

    def test_a_step_that_passes_with_an_accepted_fix_is_a_plain_pass(self):
        """ARC-54 (3): once a person accepted a fix, a later run in which that step passes shows it as a plain pass
        (no proposal, not counted as healed) and verifies the learning record quietly; a step that heals again with
        another element, in a test that failed, or a fix decided in this very run still shows as healed."""
        import tempfile
        from qeip import commands
        real = commands.load_pipeline_module
        src = Path(__file__).resolve().parents[2] / "src"
        mock.patch.object(commands, "load_pipeline_module", lambda path: real(src / Path(path).name)).start()
        self.addCleanup(mock.patch.stopall)

        def report(job, test_passed=True, new="#pay", decision=None):
            folder = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1" / "selfheal"
            helpers.write(folder / "report.json", json.dumps({
                "generated": "now", "summary": {"healed": 1, "records": 1, "tests": 1},
                "records": [{"id": "r1", "test": "pays", "keyword": "Click Pay", "healed": True}],
                "proposals": [{"id": "r1", "action": "locator", "old": "#pay-old", "new": new, "records": ["r1"],
                               "healed": True, "kind_name": "locator changed"}]}))
            helpers.write(folder / "tests-1.jsonl", json.dumps({"test": "pays", "failed": not test_passed}) + "\n")
            if decision:
                helpers.write(folder / "decisions.json", json.dumps({"r1": {"decision": decision}}))
            return folder

        ok = mock.Mock(stdout='{"ok": true, "message": "done"}', stderr="")
        with tempfile.TemporaryDirectory() as store, mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store}):
            learning = commands.load_pipeline_module(src / "learning_store.py")
            (first_id,) = self.p.submit("run", {"tests": ["t1"]})
            first = self.job(first_id)
            report(first)
            with mock.patch.object(selfheal_runs.subprocess, "run", return_value=ok):
                selfheal_runs.decide(self.paths, first, {"python": "py", "folder": "f"}, {},
                                     {"report": "t1", "proposal": "r1", "decision": "accept"})
            report(first, decision="accepted")
            (shown,) = selfheal_runs.reports(self.paths, first)["reports"][0]["proposals"]
            self.assertEqual(shown["decision"], "accepted", "the run where it was accepted still shows it")
            (record,) = learning.records().values()
            self.assertEqual(record["status"], "provisional")

            (later_id,) = self.p.submit("run", {"tests": ["t1"]})
            later = self.job(later_id)
            report(later, new="#pay-other")
            found = selfheal_runs.reports(self.paths, later)["reports"][0]
            self.assertEqual((len(found["proposals"]), found["summary"]["healed"]), (1, 1), "another heal is healed")
            report(later, test_passed=False)
            found = selfheal_runs.reports(self.paths, later)["reports"][0]
            self.assertEqual(len(found["proposals"]), 1, "a test that failed settles nothing")
            self.assertEqual(next(iter(learning.records().values()))["status"], "provisional")
            # a rerun with no self-healing output at all is unchanged
            (plain_id,) = self.p.submit("run", {"tests": ["t1"], "selfheal": False})
            self.assertFalse(selfheal_runs.reports(self.paths, self.job(plain_id))["on"])

            report(later)
            found = selfheal_runs.reports(self.paths, later)["reports"][0]
            self.assertEqual((found["proposals"], found["summary"]["healed"]), ([], 0), "a plain pass")
            (record,) = learning.records().values()
            self.assertEqual(record["status"], "verified", "verified quietly by that pass")
            self.assertEqual(record["proof"]["run"], later_id)

    def test_a_flow_change_shows_its_steps_and_code_and_a_missing_step_can_be_described(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"])
        folder = output / "t1" / "selfheal"
        helpers.write(folder / "report.json", json.dumps({
            "generated": "now", "summary": {},
            "records": [{"id": "f1", "test": "t1"}, {"id": "m1", "test": "t1"}, {"id": "l1", "test": "t1"}],
            "proposals": [
                {"id": "f1", "action": "flow", "editable": True, "records": ["f1"], "tests": ["t1"],
                 "answer": {"answer": "steps", "text": "Agree to the new terms", "name": "Agree To The Terms",
                            "steps": [{"action": "click", "selector": "id=agree", "name": "I agree"},
                                      {"action": "fill", "selector": "#pw", "name": "Password", "secret": True}]},
                 "target": {"file": str(output / "pay.spec.ts"), "line": 7, "call": "await pay.click();"},
                 "code": {"inline": True, "keyword": '  await page.locator("id=agree").click();',
                          "call": "  await pay.click();", "file": "pay.spec.ts", "line": 7}},
                {"id": "m1", "action": "review", "kind": "1b", "advice": "Fix it by hand", "records": ["m1"],
                 "tests": ["t1"], "describe": {"key": "k", "text": "", "error": "Claude could not find Accept"}},
                {"id": "l1", "action": "locator", "old": "#a", "new": "#b", "editable": True, "records": ["l1"],
                 "tests": ["t1"]}]}))
        helpers.write(folder / "decisions.json", json.dumps({
            "m1": {"decision": "described", "text": "Click Accept cookies"},
            "l1": {"decision": "left", "why": "found by claude, not one of accept.layers"}}))
        (report,) = selfheal_runs.reports(self.paths, job)["reports"]
        flow, missing, left = report["proposals"]
        self.assertEqual(flow["flow"]["text"], "Agree to the new terms")
        self.assertEqual([s["action"] for s in flow["flow"]["steps"]], ["click", "fill"])
        self.assertNotIn("value", flow["flow"]["steps"][1], "a secret's value is never kept or shown")
        self.assertEqual(flow["code"], ['  await page.locator("id=agree").click();'], "the code Accept writes")
        self.assertEqual(flow["where"], {"file": "pay.spec.ts", "line": 7, "name": None})
        self.assertEqual(missing["describe"], {"text": "Click Accept cookies", "error": "Claude could not find Accept"})
        self.assertEqual(missing["decision"], "described")
        self.assertEqual((left["decision"], left["left"]), (None, "found by claude, not one of accept.layers"),
                         "left by accept.auto: still a person's to decide")
        for text in (None, "x" * (selfheal_runs.MAX_TEXT + 1)):
            with self.assertRaises(ValueError):
                selfheal_runs.decide(self.paths, job, {}, {}, {"report": "t1", "proposal": "m1", "decision": "describe",
                                                               "text": text})

    def test_a_flow_change_in_a_new_tab_and_a_call_moved_are_shown(self):
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"])
        helpers.write(output / "t1" / "selfheal" / "report.json", json.dumps({
            "generated": "now", "summary": {}, "records": [{"id": "t", "test": "t1"}, {"id": "m", "test": "t1"}],
            "proposals": [
                {"id": "t", "action": "flow", "editable": True, "records": ["t"], "tests": ["t1"],
                 "answer": {"answer": "steps", "steps": [{"action": "click", "selector": "#terms"},
                                                         {"action": "tab", "to": "new", "selector": ""}]}},
                {"id": "m", "action": "flow", "editable": True, "records": ["m"], "tests": ["t1"],
                 "answer": {"answer": "steps", "steps": [{"action": "click", "selector": "#agree"}],
                            "reorder": {"after": 21, "lines": [21]}},
                 "target": {"file": str(output / "t.robot"), "line": 20, "call": "Click"},
                 "code": {"move": True, "call": "Click", "after": "Check Checkbox    id=agree", "after_line": 21}}]}))
        (report,) = selfheal_runs.reports(self.paths, job)["reports"]
        tab, moved = report["proposals"]
        self.assertEqual(tab["flow"]["steps"][1], {"action": "tab", "to": "new"})
        self.assertEqual((moved["flow"]["move_after"], moved["flow"]["call"]), (21, "Click"))
        self.assertEqual(moved["code"], ["moved after line 21:", "  Check Checkbox    id=agree", "  Click"])

    def test_a_folder_outside_the_data_folder_is_never_read(self):
        job = {"params": {"selfheal": {"output": str(self.paths.repo)}}}
        self.assertIsNone(selfheal_runs.output_of(self.paths, job))
        self.assertEqual(selfheal_runs.reports(self.paths, job)["reports"], [])

    @unittest.skipUnless((REAL_SELFHEAL / "selfheal" / "__main__.py").is_file(), "the selfheal repository is not beside")
    def test_accept_and_undo_are_made_by_selfheal(self):
        self.p.settings.save({"selfheal.folder": str(REAL_SELFHEAL), "selfheal.write_files": True})
        project = self.paths.repo / "fw"
        helpers.write(project / "Pages" / "shop.locators.json", '{\n  "payButton": {"primary": "#pay-old"}\n}\n')
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1"
        helpers.write(output / "selfheal" / "records-1.jsonl", json.dumps({
            "id": "r1", "suite": "shop", "test": "pays", "kind": "1b", "kind_name": "locator changed", "reason": "",
            "environment": False, "healed": True, "old": "#pay-old", "new": "#pay", "variable": "payButton",
            "message": "no element", "mode": "heal", "root": str(project), "adapter": "playwright-ts",
            "decision": {"by": "code"}}) + "\n")
        heal = self.p.commands.selfheal({"selfheal": True})
        env = self.p.commands.selfheal_env(heal)
        accepted = selfheal_runs.decide(self.paths, job, heal, env, {"report": "t1", "proposal": "r1", "decision": "accept"})
        self.assertTrue(accepted["ok"], accepted)
        self.assertIn('"#pay"', (project / "Pages" / "shop.locators.json").read_text(encoding="utf-8"))
        (report,) = selfheal_runs.reports(self.paths, job, heal)["reports"]
        self.assertEqual(report["proposals"][0]["decision"], "accepted")
        undone = selfheal_runs.decide(self.paths, job, heal, env, {"report": "t1", "proposal": "r1", "decision": "undo"})
        self.assertTrue(undone["ok"], undone)
        self.assertIn('"#pay-old"', (project / "Pages" / "shop.locators.json").read_text(encoding="utf-8"))

    @unittest.skipUnless((REAL_SELFHEAL / "selfheal" / "__main__.py").is_file(), "the selfheal repository is not beside")
    def test_accepting_a_heal_replaces_a_hand_edited_locator_and_undo_puts_it_back(self):
        """LOC-B: a person's hand-edited value that fails in a run is healed as usual; Accept replaces it (selfheal's
        editor, with undo), the choice is learned through the one writer, and undo restores the person's value."""
        import tempfile
        from qeip import commands
        self.p.settings.save({"selfheal.folder": str(REAL_SELFHEAL), "selfheal.write_files": True})
        project = self.paths.repo / "fw"
        file = project / "Pages" / "shop.locators.json"
        helpers.write(file, '{\n  "payButton": {"primary": "#built"}\n}\n')
        file.write_text(file.read_text(encoding="utf-8").replace("#built", "#hand"), encoding="utf-8")   # by hand
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        real = commands.load_pipeline_module
        src = Path(__file__).resolve().parents[2] / "src"       # the real agent/src, not a copy
        mock.patch.object(commands, "load_pipeline_module", lambda path: real(src / Path(path).name)).start()
        self.addCleanup(mock.patch.stopall)
        output = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1"
        helpers.write(output / "selfheal" / "records-1.jsonl", json.dumps({
            "id": "r1", "suite": "shop", "test": "pays", "kind": "1b", "kind_name": "locator changed", "reason": "",
            "environment": False, "healed": True, "old": "#hand", "new": "#pay", "variable": "payButton",
            "message": "no element", "mode": "heal", "root": str(project), "adapter": "playwright-ts",
            "decision": {"by": "code"}}) + "\n")
        heal = self.p.commands.selfheal({"selfheal": True})
        env = self.p.commands.selfheal_env(heal)
        with tempfile.TemporaryDirectory() as store, mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store}):
            learning = commands.load_pipeline_module(src / "learning_store.py")
            accepted = selfheal_runs.decide(self.paths, job, heal, env,
                                            {"report": "t1", "proposal": "r1", "decision": "accept"})
            self.assertTrue(accepted["ok"], accepted)
            self.assertIn('"#pay"', file.read_text(encoding="utf-8"))
            self.assertNotIn("#hand", file.read_text(encoding="utf-8"), "the hand-edited value is replaced")
            (record,) = learning.records().values()
            self.assertEqual((record["by"], record["stage"], record["test"], record["status"]),
                             ("person", "locate", "pays", "provisional"))
            self.assertEqual((record["answer"], record["corrected"]), ({"locator": "#hand"}, {"locator": "#pay"}))
            undone = selfheal_runs.decide(self.paths, job, heal, env,
                                          {"report": "t1", "proposal": "r1", "decision": "undo"})
            self.assertTrue(undone["ok"], undone)
            self.assertIn('"#hand"', file.read_text(encoding="utf-8"), "the person's own value is back")

    @unittest.skipUnless((REAL_SELFHEAL / "selfheal" / "terminal.py").is_file(), "a selfheal with describe is not beside")
    def test_a_missing_step_described_on_the_job_page_is_kept_by_selfheal(self):
        self.p.settings.save({"selfheal.folder": str(REAL_SELFHEAL)})
        project = self.paths.repo / "fw"
        project.mkdir(parents=True)
        (run_id,) = self.p.submit("run", {"tests": ["t1"]})
        job = self.job(run_id)
        output = self.paths.resolve(job["params"]["selfheal"]["output"]) / "t1"
        helpers.write(output / "selfheal" / "records-1.jsonl", json.dumps({
            "id": "m1", "suite": "shop", "test": "pays", "kind": "1b", "kind_name": "locator changed", "reason": "",
            "environment": False, "healed": False, "old": "#gift", "message": "no element", "mode": "heal",
            "root": str(project), "adapter": "playwright-ts", "page": {"url": "https://shop.example/gift"}}) + "\n")
        heal = self.p.commands.selfheal({"selfheal": True})
        env = self.p.commands.selfheal_env(heal)
        said = selfheal_runs.decide(self.paths, job, heal, env, {"report": "t1", "proposal": "m1",
                                                                 "decision": "describe", "text": "Click  Accept cookies"})
        self.assertTrue(said["ok"], said)
        (report,) = selfheal_runs.reports(self.paths, job, heal)["reports"]
        (missing,) = report["proposals"]
        self.assertEqual((missing["decision"], missing["describe"]["text"]), ("described", "Click Accept cookies"))


if __name__ == "__main__":
    unittest.main()
