"""
Frameworks (4.7.7) and framework suite runs (4.5.8): a workspace with two
Robot frameworks; discovery, the active framework, a real robot run read
into the ledger, quarantine through the pre-run modifier, and the quality
screens seeing framework tests.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import subprocess
import unittest
from unittest import mock
from pathlib import Path

import helpers
from qeip.api import Platform

SUITE = """*** Test Cases ***
Passes
    No Operation
Fails
    Log    before
    Fail    boom 42
"""
APP_SUITE = """*** Test Cases ***
Demo Works
    [Tags]    smoke
    No Operation
"""


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        ws = self.paths.repo / "ws"
        helpers.write(ws / "shop" / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
        helpers.write(ws / "shop" / "Tests" / "Cart.robot", SUITE)
        helpers.write(ws / "shop" / "Apps" / "demo" / "Tests" / "Demo.robot", APP_SUITE)
        helpers.write(ws / "shop" / "run" / "smoke.args", "--include smoke\n")
        helpers.write(ws / "api" / "tests" / "Api.robot", "*** Test Cases ***\nPing\n    No Operation\n")
        helpers.write(ws / "api" / "robot.toml", "[tool.robot]\n")
        helpers.write(ws / "notes" / "readme.txt", "not a framework")
        self.p = Platform(self.paths, start_threads=False)
        self.p.settings.save({"frameworks.workspace": "ws"})
        self.p.frameworks.apply_active()

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_two_suite_runs_in_one_second_get_folders_named_by_time_never_a_counter(self):
        with mock.patch("time.strftime", return_value="20261201-101010"):
            first, second = self.p.frameworks.job_dir(), self.p.frameworks.job_dir()
        self.assertNotEqual(first, second)
        self.assertEqual(first.name, "20261201-101010")
        self.assertNotIn("~", second.name)
        self.assertRegex(second.name, r"^\d{8}-\d{6}-\d{3}$")

    def test_a_suite_run_of_an_empty_script_is_refused_naming_the_file(self):
        """NEW-283: a suite that is empty stops the run before it starts, naming it; nothing is run."""
        suite = self.paths.repo / "ws" / "shop" / "Tests" / "Cart.robot"
        suite.write_text("", encoding="utf-8")
        fw = self.p.frameworks
        with self.assertRaises(ValueError) as refused:
            fw.run_command({"framework": "shop", "suites": ["Tests/Cart.robot"]}, fw.job_dir(), [])
        self.assertIn("Cart.robot: it is empty", str(refused.exception))
        self.assertEqual(suite.read_text(encoding="utf-8"), "")

    def run_suite(self, req):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command(req, job_dir, list(self.p.flakiness.quarantined()))
        subprocess.run(argv, cwd=cwd, capture_output=True)
        job = self.p.store.create_job("suite", app=req.get("app"), title=title, command=argv, params=params)
        self.p.store.update_job(job, status="DONE")
        return self.p._finish_suite_run(self.p.store.get_job(job)), job

    def test_discovery_activation_and_suites(self):
        fws = {f["name"]: f for f in self.p.frameworks.list(refresh=True)}
        self.assertEqual(sorted(fws), ["api", "shop"], "a folder without Robot files is no framework")
        self.p.frameworks.activate("shop")
        self.assertEqual(self.p.paths.framework.name, "shop")
        cat = self.p.keyword_catalog.catalog()
        self.assertIn("Shop Step", [k["name"] for f in cat["files"] for k in f["keywords"]],
                      "the keyword catalog reads the active framework")
        s = self.p.frameworks.suites("shop")
        self.assertEqual({x["file"]: x["tests"] for x in s["suites"]},
                         {"Apps/demo/Tests/Demo.robot": ["Demo Works"], "Tests/Cart.robot": ["Passes", "Fails"]})
        self.assertEqual(s["args"], ["run/smoke.args"])
        # NEW-194: the Frameworks and Suite runs screens read what they say of it from the row (its family map)
        self.assertEqual(s["framework"]["screen"], {"label": "Robot Framework", "runs_with": "the platform's Python",
                                                    "argument_files": True, "variables": "BROWSER:chromium"})
        self.p.frameworks.remove("api")
        self.assertTrue(next(f for f in self.p.frameworks.list() if f["name"] == "api")["hidden"])
        with self.assertRaises(ValueError):
            self.p.frameworks.add(self.paths.repo / "ws" / "notes")
        with self.assertRaises(ValueError):
            self.p.frameworks.run_command({"framework": "shop", "suites": ["../../agent"]}, self.p.frameworks.job_dir())

    def test_hide_and_remove_are_refused_for_the_active_and_a_projects_main_framework(self):
        """FW-D: the server refuses, names the projects, audits it; showing a hidden one again stays allowed."""
        self.p.frameworks.activate("shop")
        with self.assertRaises(ValueError) as refused:
            self.p.frameworks.remove("shop")
        self.assertIn("platform's active framework", str(refused.exception))
        self.assertFalse(next(f for f in self.p.frameworks.list() if f["name"] == "shop")["hidden"])
        pid = self.p.projects.create("Team Api", workspace=False)
        pid = pid[0] if isinstance(pid, tuple) else pid
        pid = pid["id"] if isinstance(pid, dict) else pid
        self.p.projects.update(pid, settings={"frameworks.active": "api"})
        with self.assertRaises(ValueError) as refused:
            self.p.frameworks.remove("api")
        self.assertIn("Team Api", str(refused.exception), "the project is named")
        self.assertFalse(next(f for f in self.p.frameworks.list() if f["name"] == "api")["hidden"])
        audits = self.p.store.rows("audit", {"action": "framework_refused"})
        self.assertEqual(len(audits), 2)
        self.assertEqual(self.p.frameworks.in_use("api"), ["the main framework of project Team Api"])
        self.p.projects.update(pid, settings={})                   # no longer anybody's main framework: Hide works
        self.p.frameworks.remove("api")
        self.assertTrue(next(f for f in self.p.frameworks.list() if f["name"] == "api")["hidden"])
        from e2e import hidden
        self.assertTrue(self.p.frameworks.hidden.is_hidden(self.paths.repo / "ws" / "api"), "the Scenario Builder is told")
        self.assertFalse(hidden.is_hidden(self.paths.repo / "ws" / "api"), "the shared default is left to standalone use")
        self.p.e2e.project = lambda: "p"
        self.assertIs(self.p.e2e.studio().hidden, self.p.frameworks.hidden, "the platform's Studio has the platform's own")
        self.p.projects.update(pid, settings={"frameworks.active": "api"})
        self.p.frameworks.remove("api")                            # Show: allowed
        self.assertFalse(next(f for f in self.p.frameworks.list() if f["name"] == "api")["hidden"])

    def test_run_ledger_quarantine_and_quality(self):
        summary, job = self.run_suite({"framework": "shop", "suites": ["Tests", "Apps"]})
        res = {t["test"]: t for t in summary["tests"]}
        self.assertEqual({k: v["run"] for k, v in res.items()},
                         {"shop:Tests/Cart.robot::Passes": "PASS", "shop:Tests/Cart.robot::Fails": "FAIL",
                          "shop:Apps/demo/Tests/Demo.robot::Demo Works": "PASS"},
                         "named by suite file and test, whatever folders the run selected")
        demo = next(t for t in summary["tests"] if t["name"] == "Demo Works")
        self.assertEqual(demo["app"], "demo", "Apps/<app>/ names the application")
        fails = next(t for t in summary["tests"] if t["name"] == "Fails")
        self.assertIn("boom 42", fails["message"])
        failed = self.p.store.rows("step_outcomes", {"job_id": job, "result": "FAIL"})
        self.assertEqual([r["keyword"] for r in failed], ["Fail"])

        hist = self.p.run_history.runs(mode="live")
        self.assertEqual(len(hist), 3)
        self.assertEqual([r["test"] for r in self.p.run_history.runs(mode="live", app="demo")], [demo["test"]])
        rep = {r["test"]: r for r in self.p.flakiness.report()["tests"]}
        self.assertEqual(rep[fails["test"]]["fails"], 1)
        t = self.p.telemetry.trends(days=1)
        self.assertEqual(t["totals"]["tests"], 3)

        # quarantine a framework test: the next run leaves it out (pre-run modifier)
        self.p.flakiness.quarantine(fails["test"], "boom on CI")
        summary, _ = self.run_suite({"framework": "shop", "suites": ["Tests"]})
        self.assertEqual([t["name"] for t in summary["tests"]], ["Passes"])
        self.assertEqual(summary["excluded"], [fails["test"]])
        summary, _ = self.run_suite({"framework": "shop", "suites": ["Tests"], "include_quarantined": True, "dryrun": True})
        self.assertEqual(sorted(t["name"] for t in summary["tests"]), ["Fails", "Passes"])
        self.assertEqual(summary["mode"], "dry")

    def test_a_build_publishes_into_the_framework_it_names(self):
        # the pipeline's own layout reader (qe_common.publish_layout)
        helpers.write(self.paths.src / "qe_common.py", (helpers.PLATFORM.parent / "src" / "qe_common.py").read_text(encoding="utf-8"))
        helpers.write(self.paths.agent / "framework.json", {"framework_dir": "ws/shop", "publish": {
            "tests": "Tests/Generated", "pages": "Resources/pages", "state": ".agent"}})
        helpers.write(self.paths.repo / "ws" / "api" / ".agent" / "publish.json", {"tests": "tests/agents"})
        self.p.frameworks.activate("shop")
        targets = {t["name"]: t for t in self.p.publish_targets()}
        self.assertEqual(self.p.publish_targets()[0]["name"], "shop", "the active framework first")
        self.assertEqual(targets["shop"]["tests"], str(self.paths.repo / "ws" / "shop" / "Tests" / "Generated"))
        self.assertEqual(targets["api"]["tests"], str(self.paths.repo / "ws" / "api" / "tests" / "agents"),
                         "a framework's own .agent/publish.json says where its tests go")
        self.assertEqual((targets["shop"]["tests_exist"], targets["api"]["tests_exist"]), (False, False))

        def build(req):
            title, argv, env, params = self.p.commands.build(self.p._framework_req(dict(req, tests="all")))[0]
            return env["QE_FRAMEWORK_DIR"], params

        # nothing named: the active framework
        where, params = build({})
        self.assertEqual((where, params["publish_framework"]), (targets["shop"]["root"], "shop"))
        # named, by name or by folder: that one, whatever is active
        self.assertEqual(build({"publish_framework": "api"})[0], targets["api"]["root"])
        self.assertEqual(build({"publish_framework": targets["api"]["root"]})[1]["publish_framework"], "api")
        # never a folder the request gives itself
        self.assertEqual(build({"framework_root": str(self.paths.repo / "agent")})[0], targets["shop"]["root"])
        # the run after it runs from the same framework
        title, argv, env, params = self.p.commands.run(self.p._framework_req({"tests": "all", "publish_framework": "api"}))[0]
        self.assertEqual((env["QE_FRAMEWORK_DIR"], params["framework"]), (targets["api"]["root"],) * 2)
        # an unknown or hidden framework is refused
        with self.assertRaises(ValueError):
            self.p._framework_req({"publish_framework": "ghost"})
        self.p.frameworks.remove("api")
        with self.assertRaises(ValueError):
            self.p._framework_req({"publish_framework": "api"})

    def test_a_robot_run_is_read_through_the_registry_its_params_name(self):
        """NEW-63: the results file and format come from the framework's map into the job's params; the finish reads
        them through result_readers.READERS, with no framework name in the dispatch and no Robot default."""
        from qeip import frameworks, platform, result_readers
        fw = self.p.frameworks
        _, _, _, params, _ = fw.run_command({"framework": "shop", "suites": ["Tests"]}, fw.job_dir())
        run = frameworks.run_map(frameworks.ROBOT)
        self.assertEqual((params["results_file"], params["results_format"]), (run["results"], run["format"]))
        self.assertIn(params["results_format"], result_readers.READERS)
        self.assertIn("playwright-json", result_readers.READERS)
        summary, _ = self.run_suite({"framework": "shop", "suites": ["Tests"]})
        self.assertEqual((summary["kind"], len(summary["tests"])), ("robot", 2))
        # ARC-51: the finish path (_job_tests) lives in platform_operations.py; up to the next method
        src = (Path(platform.__file__).parent / "platform_operations.py").read_text(encoding="utf-8")
        start = src.index("def _job_tests")
        finish = src[start:src.index("\n    def ", start + 1)]
        for named in ('== "playwright"', "== 'playwright'", 'or "robot"', "or 'robot'", "'Playwright'"):
            self.assertNotIn(named, finish, "the finish path names no framework")

    def test_new247_a_framework_run_of_a_built_test_is_kept_as_its_later_run(self):
        """NEW-247: a framework's own run (a build's run when its family runs built tests so, the Run button) is kept
        as a run of the project's built test whose published file it ran: a pass after the build's makes it
        checked twice, its row says so; a dry run (a list) is no run; another project's builds are never written."""
        from qeip import later_runs
        published = self.paths.repo / "ws" / "shop" / "Apps" / "demo" / "Tests" / "Demo.robot"
        out = self.p.paths.generated / "Demo_Works"
        helpers.write(out / "generated_test.parts.json", {"locators": []})
        helpers.write(out / "run_report.json", {"out": str(out), "outputs": {"suite": str(out / "generated_test"),
                                                                            "final_suite": str(published)}})
        other = self.paths.repo / "other" / "generated" / "Demo_Works"     # another project's build of the same file
        helpers.write(other / "generated_test.parts.json", {"locators": []})
        helpers.write(other / "run_report.json", {"out": str(other), "outputs": {
            "suite": str(other / "generated_test"), "final_suite": str(published)}})
        later_runs.second_pass().record_run(out, "PASS", by="build")
        self.run_suite({"framework": "shop", "suites": ["Apps"], "dryrun": True})
        self.assertEqual(later_runs.second_pass().state(out)["state"], "checked once")
        summary, _ = self.run_suite({"framework": "shop", "suites": ["Apps"]})
        row = next(t for t in summary["tests"] if t.get("name") == "Demo Works")
        self.assertEqual((row["checked"]["state"], row["checked"]["ready"]), ("checked twice", True))
        self.assertFalse((other / "passes.json").exists())

    def test_a_job_without_a_results_format_says_so(self):
        params = {"framework": "shop", "kind": "robot", "root": str(self.p.paths.framework), "results": "x"}
        job = self.p.store.create_job("suite", title="old", command=["x"], params=params)
        self.assertIsNone(self.p._finish_suite_run(self.p.store.get_job(job)))
        self.assertEqual(self.p.store.get_job(job)["summary"]["note"], "results format not recorded for this job")

    def test_secret_files_are_never_shown(self):
        with self.assertRaises(PermissionError):
            self.p.files.read_file("agent/crawl_configs/demo.secrets.json")


if __name__ == "__main__":
    unittest.main()
