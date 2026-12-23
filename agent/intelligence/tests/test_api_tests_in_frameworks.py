"""
NEW-75 stage 2: an application's API tests are built into the project's framework (Build API tests, a job), run with
Run tests by the framework's own runner against the chosen environment's API address, and their results are in the
shared run history like any framework run. A real Robot run against a loopback fixture API; no outside network.

Run (agent/intelligence/tests):
    python -m unittest test_api_tests_in_frameworks -v
"""

import importlib
import json
import os
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import helpers
from qeip import permissions, rerun
from test_testcases import with_pipeline_code
from qeip.api import Platform

_SRC = Path(__file__).resolve().parents[2] / "src"
for folder in (_SRC, _SRC / "script_support" / "api"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import api_app_settings  # noqa: E402
import api_test_generator  # noqa: E402

SECRET = "pw-Secret-4711"
OPENAPI = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "/api/v1"}], "paths": {
    "/orders": {"get": {"summary": "List", "responses": {"200": {"description": "ok"}}},
                "post": {"summary": "Place", "responses": {"202": {"description": "ok"}}}}}}


def case(name, method, status, body=None, status_text="REVIEWED"):
    request = {"method": method, "path": "/orders", **({"body": body} if body else {})}
    return {"name": name, "type": "API", "status": status_text,
            "steps": [{"step": 1, "description": f"{method} the orders.", "request": request,
                       "expect": {"status": status}}]}


class Api(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def _answer(self, status):
        data = b"{}"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Api.seen.append(("GET", self.path))
        self._answer(200)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Api.seen.append(("POST", self.path))
        self._answer(202)


class ApiTestsInFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}/api/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Api.seen.clear()
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        ws = self.paths.repo / "ws"
        helpers.write(ws / "shop" / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
        helpers.write(ws / "shop" / "Tests" / "Cart.robot", "*** Test Cases ***\nPasses\n    No Operation\n")
        self.p = Platform(self.paths, start_threads=False)
        self.p.settings.save({"frameworks.workspace": "ws"})
        self.p.frameworks.apply_active()
        self.p.frameworks.activate("shop")
        self.fw = ws / "shop"
        self.workspace = Path(self.paths.workspace)
        helpers.write(self.workspace / "input" / "api" / "openapi.json", OPENAPI)
        cases = self.workspace / "input" / "test_cases" / "api" / "demo" / "orders"
        helpers.write(cases / "List_orders.json", case("List orders", "GET", 200))
        helpers.write(cases / "Place_order.json", case("Place order", "POST", 202, {"amount": 5}))
        helpers.write(cases / "Wrong_status.json", case("Wrong status", "GET", 500))
        helpers.write(cases / "Odd_case.json", case("Odd case", "GET", 200, status_text="NEEDS_REVIEW"))
        self.p.apps.save_config("demo", {"api.openapi": "api/openapi.json"})
        self.p.apps.save_environments("demo", [
            {"name": "default"},
            {"name": "qa", "start_url": "https://qa.demo.example.com/", "api_url": self.base, "api_writes": True},
            {"name": "prod", "start_url": "https://prod.demo.example.com/", "api_url": self.base, "api_writes": False}])
        helpers.write(self.p.apps.env_credentials_file("demo", "qa"), {"password": SECRET})
        self.config = Path(self.paths.repo) / "api_test_config.json"     # the installation's defaults: none until a test writes it
        self.jobs = self.p.api_case_jobs
        self.stub = _Runner()
        self.jobs.runner, self._runner = self.stub, self.jobs.runner

    def tearDown(self):
        self.jobs.runner = self._runner
        self.p.close()
        self._repo.__exit__(None, None, None)

    # ---------------- the build job ----------------

    def build(self, env="qa", **kw):
        """Queue Build API tests, then do what the job does: run its command (the generator's own entry, in this
        process, with the job's environment)."""
        job = self.jobs.start_build("demo", env, **kw)
        kind, argv, options = self.stub.jobs[-1]
        args = argv[2:]                                       # after the interpreter and the generator's file
        with mock.patch.dict(os.environ, {**options["env"], "QE_WORKSPACE": str(self.workspace)}), \
\
                mock.patch.object(importlib.import_module("api_app_settings"), "config_file", lambda: self.config):
            self.assertEqual(api_test_generator.main(args), 0)
        folder = Path(options["params"]["folder"])
        self.row = self.p.store.create_job("api_build", app="demo", title="t", command=["x"], params=options["params"])
        self.p.store.update_job(self.row, status="DONE")
        return job, argv, options, folder

    def test_build_api_tests_is_a_project_job_that_writes_into_the_framework_under_the_application(self):
        job, argv, options, folder = self.build()
        kind = self.stub.jobs[-1][0]
        self.assertEqual((job, kind), ("job1", "api_build"))
        self.assertEqual(folder, self.fw / "Apps" / "demo" / "api")
        self.assertEqual(options["env"]["QE_FRAMEWORK_DIR"], str(self.fw.resolve()))
        self.assertEqual(options["env"]["QE_ENVIRONMENTS_FILE"], str(self.p.apps.env_file_for("demo")),
                         "NEW-78: the generator reads the project's own environment settings file")
        self.assertEqual(options["app"], "demo")
        for part in ("--project", "--app", "demo", "--env", "qa", "--framework-map", "robot", "--environment-credentials"):
            self.assertIn(part, argv)
        self.assertEqual(sorted(p.name for p in (folder / "tests").rglob("*.robot")),
                         ["List_orders.robot", "Place_order.robot", "Wrong_status.robot"], "robot only; NEEDS_REVIEW left out")
        self.assertFalse(list(folder.rglob("*.py")) and list((folder / "tests").rglob("*.py")), "no other language in tests")
        self.assertFalse((self.workspace / "generated" / "api_tests").exists())
        self.assertEqual(permissions.JOB_PERMS["api_build"], "build.run")
        from qeip import job_kinds
        self.assertEqual(job_kinds.word("api_build"), "Build API tests")

    def test_the_job_page_lists_what_was_built_kept_and_skipped_and_no_secret_is_in_any_file_or_the_job(self):
        _, argv, options, folder = self.build()
        summary = self.jobs.finish_build(self.p.store.get_job(self.row))
        self.assertEqual(sorted(summary["built_cases"]), ["List orders", "Place order", "Wrong status"])
        self.assertEqual([c["case"] for c in summary["not_built_cases"]], ["Odd case"])
        self.assertIn("NEEDS_REVIEW", summary["not_built_cases"][0]["why"])
        written = list(self.fw.rglob("*"))
        for path in written:
            if path.is_file():
                self.assertNotIn(SECRET, path.read_text(encoding="utf-8", errors="replace"), str(path))
        self.assertNotIn(SECRET, json.dumps(self.stub.jobs, default=str), "not in the job's command or environment")
        self.assertNotIn(SECRET, json.dumps(summary))

    def test_an_edited_test_is_kept_on_rebuild_and_the_job_says_so(self):
        _, _, options, folder = self.build()
        suite = next((folder / "tests").rglob("List_orders.robot"))
        suite.write_text(suite.read_text(encoding="utf-8") + "\n# PERSON-LINE\n", encoding="utf-8")
        _, _, options, folder = self.build()
        self.assertIn("PERSON-LINE", suite.read_text(encoding="utf-8"), "kept as edited")
        self.assertTrue(self.jobs.finish_build(self.p.store.get_job(self.row))["kept_as_edited"])
        self.build(discard_edits=True)
        self.assertNotIn("PERSON-LINE", suite.read_text(encoding="utf-8"), "Discard edits regenerates")

    def test_the_test_cases_list_shows_built_and_last_run_for_api_rows(self):
        before = {c["name"]: c for c in self.jobs.cases("demo")}
        self.assertTrue(all(not c["published"] and c["last_report"] is None for c in before.values()))
        self.build()
        after = {c["name"]: c for c in self.jobs.cases("demo")}
        self.assertTrue(after["List orders"]["published"] and after["List orders"]["built_at"])
        self.assertFalse(after["Odd case"]["published"], "left out of the build: not built")

    # ---------------- NEW-164: nothing with problems is built silently ----------------

    def test_the_build_offer_lists_the_cases_left_out_with_their_problems(self):
        odd = self.workspace / "input" / "test_cases" / "api" / "demo" / "orders" / "Odd_case.json"
        data = json.loads(odd.read_text())
        data["problems"] = ["step 1: the path /nosuch is not in the API description", "step 1: no expected status"]
        odd.write_text(json.dumps(data))
        info = self.jobs.build_info("demo")
        self.assertEqual((info["cases"], info["buildable"]), (4, 3))
        self.assertEqual(info["left_out"], [{"name": "Odd case", "file": "orders/Odd_case.json", "problems": data["problems"]}])
        # interaction with generating again: a regenerated case that is clean is offered, no longer left out
        data["status"], data["problems"] = "READY", []
        odd.write_text(json.dumps(data))
        info = self.jobs.build_info("demo")
        self.assertEqual((info["buildable"], info["left_out"]), (4, []))

    def test_a_build_request_cannot_force_a_case_with_problems_in(self):
        """Misuse: the request carries an environment and a switch for edits only; extra fields change nothing and the
        built command never names a case, so the generator's own rule (not NEEDS_REVIEW) decides."""
        job = self.jobs.start_build("demo", "qa", discard_edits=False)
        argv = self.stub.jobs[-1][1]
        self.assertIsNotNone(job)
        self.assertNotIn("NEEDS_REVIEW", " ".join(argv))
        self.assertFalse([a for a in argv if "include" in a or "needs" in a.lower()])
        with self.assertRaises(TypeError):
            self.jobs.start_build("demo", "qa", include_needs_review=True)

    # ---------------- what cannot be built ----------------

    def test_a_build_that_cannot_run_is_refused_in_plain_words(self):
        for case_file in (self.workspace / "input" / "test_cases" / "api" / "demo" / "orders").glob("*.json"):
            data = json.loads(case_file.read_text())
            data["status"] = "NEEDS_REVIEW"
            case_file.write_text(json.dumps(data))
        with self.assertRaises(ValueError) as caught:
            self.jobs.start_build("demo", "qa")
        self.assertIn("NEEDS_REVIEW", caught.exception.args[0]["cases"])
        self.assertNotIn("mark them reviewed", caught.exception.args[0]["cases"], "nobody can mark them now (NEW-164)")
        with self.assertRaises(ValueError) as caught:
            self.jobs.start_build("demo", "default")
        self.assertIn("env", caught.exception.args[0])
        with self.assertRaises(KeyError):
            self.jobs.start_build("nosuch", "qa")
        self.assertEqual(self.stub.jobs, [])

    def test_a_second_build_of_the_application_waits_for_the_first(self):
        self.jobs.start_build("demo", "qa")
        job = self.p.store.create_job("api_build", app="demo", title="t", command=["x"], params={"app": "demo"})
        self.p.store.update_job(job, status="RUNNING")
        with self.assertRaises(ValueError) as caught:
            self.jobs.start_build("demo", "qa")
        self.assertIn("already", caught.exception.args[0]["app"])

    # ---------------- environments that must not be changed ----------------

    def test_an_environment_with_writes_off_builds_its_writing_cases_skipped_and_a_run_there_needs_that_build(self):
        _, _, options, folder = self.build("prod")
        summary = self.jobs.finish_build(self.p.store.get_job(self.row))
        self.assertEqual([c["case"] for c in summary["generated_skipped_cases"]], ["Place order"])
        self.assertIn("may not change data in this environment", summary["generated_skipped_cases"][0]["why"])
        self.assertIn("Skip", (folder / "tests" / "orders" / "Place_order.robot").read_text(encoding="utf-8"))
        self.p.submit("run", {"app": "demo", "env": "prod", "api_tests": "only"})           # built for prod: allowed
        self.build("qa")                                                                    # built allowing writes
        with self.assertRaises(ValueError) as caught:
            self.p.submit("run", {"app": "demo", "env": "prod", "api_tests": "only"})
        self.assertIn("Place order", caught.exception.args[0]["env"])
        self.assertIn("build the API tests again", caught.exception.args[0]["env"])
        self.p.submit("run", {"app": "demo", "env": "qa", "api_tests": "only"})             # writes allowed in qa

    # ---------------- Run tests ----------------

    def run_api(self, env="qa", **extra):
        ids = self.p.submit("run", {"app": "demo", "env": env, "api_tests": "only", **extra})
        self.assertEqual(len(ids), 1)
        job = self.p.store.get_job(ids[0])
        argv = json.loads(job["command"]) if isinstance(job["command"], str) else job["command"]
        variables = self.p.environments.run_variables("suite", "demo", env)
        env_vars = {**os.environ, **variables, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        subprocess.run(argv, cwd=job["params"]["root"], env=env_vars, capture_output=True)
        self.p.store.update_job(ids[0], status="DONE")
        return ids[0], variables, self.p._finish_suite_run(self.p.store.get_job(ids[0]))

    def test_run_tests_runs_the_built_api_tests_with_the_frameworks_runner_and_records_them_in_run_history(self):
        self.build("qa")
        job_id, variables, summary = self.run_api("qa")
        job = self.p.store.get_job(job_id)
        self.assertEqual(job["kind"], "suite")
        self.assertTrue(job["params"]["api_tests"])
        self.assertEqual(job["params"]["suites"], ["Apps/demo/api/tests"])
        self.assertEqual(job["app"], "demo")
        self.assertEqual(variables["API_BASE_URL"], self.base, "the chosen environment's API address")
        self.assertEqual(variables["QE_SECRET_PASSWORD"], SECRET, "the credentials reach the run as references' values")
        self.assertNotIn(SECRET, json.dumps(job["command"]), "never in the command")
        self.assertNotIn("API_BASE_URL", json.dumps(job["command"]))
        results = {t["name"]: t["run"] for t in summary["tests"]}
        self.assertEqual(results, {"List orders": "PASS", "Place order": "PASS", "Wrong status": "FAIL"})
        self.assertEqual({t["app"] for t in summary["tests"]}, {"demo"}, "tests of their application")
        self.assertIn(("GET", "/api/v1/orders"), Api.seen)
        history = self.p.run_history.runs(mode="live", app="demo")
        self.assertEqual({r["result"] for r in history if "Wrong" not in r["test"]}, {"PASS"})
        self.assertEqual(len(history), 3, "Run results and the KPIs read the shared run history")
        for path in self.fw.rglob("*"):
            if path.is_file() and "Apps" in path.parts:
                self.assertNotIn(SECRET, path.read_text(encoding="utf-8", errors="replace"))
        self.assertNotIn(SECRET, Path(self.p.paths.resolve(job["params"]["results"]) / "output.xml").read_text(
            encoding="utf-8", errors="replace"), "masked in the stored results")
        cases = {c["name"]: c for c in self.jobs.cases("demo")}
        self.assertEqual(cases["List orders"]["last_report"]["result"], "PASS")
        self.assertEqual(cases["Wrong status"]["last_report"]["result"], "FAIL")

    def test_the_failed_api_tests_can_be_run_again_by_their_exact_names_and_stay_api_runs(self):
        self.build("qa")
        job_id, _, _ = self.run_api("qa")
        kind, request = rerun.request_of(self.p.store.get_job(job_id), failed=True)
        self.assertEqual(kind, "suite")
        self.assertEqual([t["name"] for t in request["test_exact"]], ["Wrong status"])
        ids = self.p.rerun(job_id, failed=True)
        again = self.p.store.get_job(ids[0])
        self.assertTrue(again["params"]["api_tests"], "still an API run: the guards and the address apply")
        self.assertEqual(self.p.environments.run_variables("suite", "demo", "qa")["API_BASE_URL"], self.base)

    def test_api_tests_have_no_page_so_nothing_heals_them_and_a_run_with_no_build_says_what_to_do(self):
        with self.assertRaises(ValueError) as caught:
            self.p.submit("run", {"app": "demo", "env": "qa", "api_tests": "only"})
        self.assertIn("build them first", caught.exception.args[0]["api_tests"])
        self.build("qa")
        with mock.patch.object(self.p.commands, "selfheal", side_effect=AssertionError("healing asked")):
            self.assertFalse(self.p._asks_model("run", {"app": "demo", "api_tests": "only"}))
            self.p.submit("run", {"app": "demo", "env": "qa", "api_tests": "only", "selfheal": True})
        with self.assertRaises(ValueError):
            self.p.submit("run", {"app": "demo", "env": "qa", "api_tests": "sometimes"})
        with self.assertRaises(ValueError):
            self.p.submit("run", {"app": "elsewhere", "env": "qa", "api_tests": "only"})

    # ---------------- round 2: the default, the guard's reach, exact case matching ----------------

    def default_off(self):
        """The installation's allow_writes default off, in the portal's copy of the settings module and the generator's."""
        import contextlib
        off = self.config
        off.write_text(json.dumps({"defaults": {"allow_writes": False}}), encoding="utf-8")
        stack = contextlib.ExitStack()
        for module in {id(m): m for m in (self.jobs._module("api_app_settings"),
                                          importlib.import_module("api_app_settings"))}.values():
            stack.enter_context(mock.patch.object(module, "config_file", lambda: off))
        self.addCleanup(stack.close)
        return stack

    def stage(self):
        rows = [dict(e) for e in self.p.apps.environments("demo")]
        rows.append({"name": "stage", "start_url": "https://stage.demo.example.com/", "api_url": self.base})
        self.p.apps.save_environments("demo", rows)

    def test_a_notes_only_edit_keeps_following_the_installations_default_and_writes_stay_off(self):
        self.stage()
        with self.default_off():
            self.assertEqual(self.jobs.writes_of("demo", "stage"), (False, True), "the effective value, marked inherited")
            self.assertEqual(self.jobs.writes_of("demo", "qa"), (True, False), "its own value wins")
            rows = [{k: v for k, v in e.items() if k in ("name", "start_url", "allowed_domains", "api_url", "api_writes")}
                    for e in self.p.apps.environments("demo")]                 # what the form sends: api_writes only when stored
            next(r for r in rows if r["name"] == "stage")["notes"] = "only a note changed"
            self.p.apps.save_environments("demo", rows)
            stored = {e["name"]: e for e in self.p.apps.environments("demo")}
            self.assertNotIn("api_writes", stored["stage"], "nothing stored: the default still decides")
            self.assertIs(stored["qa"]["api_writes"], True, "a value that was stored stays")
            self.assertEqual(self.jobs.writes_of("demo", "stage"), (False, True))
            info = {e["name"]: e["writes"] for e in self.jobs.build_info("demo")["environments"]}
            self.assertEqual((info["stage"], info["qa"]), (False, True), "the Build dialog says what the build does")
            self.build("stage")
            summary = self.jobs.finish_build(self.p.store.get_job(self.row))
            self.assertEqual([c["case"] for c in summary["generated_skipped_cases"]], ["Place order"])

    def test_a_run_is_refused_when_the_default_was_switched_off_after_the_build(self):
        self.stage()
        self.build("stage")                                    # default on then: built allowing writes
        self.p.submit("run", {"app": "demo", "env": "stage", "api_tests": "only"})
        with self.default_off():
            with self.assertRaises(ValueError) as caught:
                self.p.submit("run", {"app": "demo", "env": "stage", "api_tests": "only"})
            self.assertIn("build the API tests again", caught.exception.args[0]["env"])

    def test_fwr_d_a_pick_reaches_an_api_test_only_through_the_guard(self):
        """A test picked by its file path is guarded like a suite: another application's API test, or one the
        environment no longer allows, is refused even when the request's suites name something else."""
        self.build("qa")
        pick = [{"name": "x", "path": "Apps/demo/api/tests/orders/test_x.py"}]
        with self.assertRaises(ValueError) as caught:
            self.jobs.api_run({"framework": "shop", "suites": ["Tests"], "app": "other", "test_exact": pick})
        self.assertIn("suites", caught.exception.args[0])
        with self.assertRaises(ValueError) as caught:
            self.jobs.api_run({"framework": "shop", "suites": ["Tests"], "app": "demo", "env": "prod", "test_exact": pick})
        self.assertIn("build the API tests again", caught.exception.args[0]["env"])
        self.assertTrue(self.jobs.api_run({"framework": "shop", "suites": ["Tests"], "app": "demo", "env": "qa", "test_exact": pick}))

    def test_fwr_d_a_rerun_by_exact_names_keeps_the_api_guard(self):
        """The failed tests picked by name (any style, pytest's address too) leave the suites in the request, so the
        API run guard still sees them."""
        self.build("qa")
        picks = [{"name": "Wrong status", "path": "Apps/demo/api/tests/orders/test_x.py"}]
        with self.assertRaises(ValueError) as caught:
            self.jobs.api_run({"framework": "shop", "suites": ["Apps/demo/api"], "app": "demo", "env": "prod",
                               "test_exact": picks})
        self.assertIn("build the API tests again", caught.exception.args[0]["env"])
        with self.assertRaises(ValueError):
            self.jobs.api_run({"framework": "shop", "suites": ["Apps/demo/api"], "app": "other", "test_exact": picks})

    def test_an_explicit_api_suite_keeps_the_full_guard_and_a_broad_run_is_not_an_api_run(self):
        self.build("qa")
        for suites in (["Apps/demo/api"], ["Apps/demo/api/tests/orders"], ["Tests", "Apps\\demo\\api"],
                       ["Apps/demo/../demo/api"]):
            with self.subTest(suites=suites):
                with self.assertRaises(ValueError) as caught:
                    self.jobs.api_run({"framework": "shop", "suites": suites, "app": "demo", "env": "prod"})
                self.assertIn("build the API tests again", caught.exception.args[0]["env"])
                self.assertTrue(self.jobs.api_run({"framework": "shop", "suites": suites, "app": "demo", "env": "qa"}))
        for suites in ([], ["."], ["Apps"], ["Apps/demo"], ["Tests"]):
            self.assertFalse(self.jobs.api_run({"framework": "shop", "suites": suites, "app": "demo", "env": "prod"}),
                             f"{suites}: the API tests are left out, so there is nothing to guard")
        with self.assertRaises(ValueError) as caught:              # another application's API tests named by this run
            self.jobs.api_run({"framework": "shop", "suites": ["Apps/demo/api"], "app": "other"})
        self.assertIn("suites", caught.exception.args[0])

    def broad(self, suites, **extra):
        argv, cwd, env, params, title = self.p.frameworks.run_command(
            {"framework": "shop", "suites": suites, "app": "demo", "env": "qa", **extra}, self.p.frameworks.job_dir())
        return argv, params, title

    def test_a_run_of_the_whole_framework_leaves_the_api_tests_out_and_is_otherwise_as_before(self):
        before, params, title = self.broad(["."])
        self.assertNotIn("--exclude", before, "no API tests built: the command is as it was")
        self.assertNotIn("api_tests_left_out", params)
        self.assertNotIn("left out", title)
        self.build("qa")
        other = self.fw / "Apps" / "other" / "api" / "tests"          # a second application's built API tests
        helpers.write(other / "X.robot", "*** Test Cases ***\nX\n    [Tags]    api_test\n    No Operation\n")
        for suites in (["."], ["Apps"], ["Apps/demo", "Apps/other"], ["Tests", "Apps"]):
            with self.subTest(suites=suites):
                argv, params, title = self.broad(suites)
                self.assertEqual(argv[argv.index("--exclude") + 1], "api_test")
                self.assertEqual(params["api_tests_left_out"], ["Apps/demo/api", "Apps/other/api"])
                self.assertTrue(title.endswith("(API tests left out)"))
                self.assertEqual(params["suites"], [("." if s == "." else s) for s in suites], "suites not rewritten")
                self.assertNotIn("api_test", json.dumps(params["filters"]), "run again adds it itself")
        helpers.write(self.fw / "Apps" / "demo" / "Tests" / "Ui.robot", "*** Test Cases ***\nUi\n    No Operation\n")
        argv, params, _ = self.broad(["Apps/demo/Tests"])              # no API folder inside: untouched
        self.assertNotIn("--exclude", argv)
        argv, params, _ = self.broad(["Apps/demo/api/tests"])          # asked for: run
        self.assertNotIn("--exclude", argv)
        self.assertNotIn("api_tests_left_out", params)
        argv, _, _ = self.broad(["."], exclude=["slow"])
        self.assertEqual([argv[i + 1] for i, a in enumerate(argv) if a == "--exclude"], ["slow", "api_test"])
        self.assertIn("api_test", self.p.frameworks and "".join(
            t.read_text(encoding="utf-8") for t in (self.fw / "Apps" / "demo" / "api" / "tests").rglob("*.robot")),
            "every API test the generator wrote carries the tag")

    def test_a_foreign_framework_name_is_refused_cleanly(self):
        self.build("qa")
        self.assertFalse(self.jobs.api_run({"framework": "../../elsewhere", "suites": ["Apps"], "app": "demo", "env": "qa"}))
        with self.assertRaises(ValueError) as caught:
            self.p._submit_suite_run({"framework": "../../elsewhere", "suites": ["Apps"], "app": "demo", "env": "qa"})
        self.assertIn("framework", caught.exception.args[0])
        self.assertFalse(self.jobs.api_run({"framework": 7, "suites": None, "app": "demo"}))

    def test_a_case_is_matched_to_its_own_test_file_never_to_a_longer_name(self):
        cases = self.workspace / "input" / "test_cases" / "api" / "demo" / "orders"
        helpers.write(cases / "Get_user.json", case("Get user", "GET", 200))
        helpers.write(cases / "Get_user_orders.json", case("Get user orders", "GET", 200))
        self.build("qa")
        found = {c["name"]: c for c in self.jobs.cases("demo")}
        self.assertTrue(found["Get user"]["published"].endswith("Get_user.robot"))
        self.assertTrue(found["Get user orders"]["published"].endswith("Get_user_orders.robot"), "its own file")
        (Path(found["Get user orders"]["published"])).unlink()
        found = {c["name"]: c for c in self.jobs.cases("demo")}
        self.assertTrue(found["Get user"]["published"].endswith("Get_user.robot"))
        self.assertIsNone(found["Get user orders"]["published"], "not Get user's file: no substring match")
        from qeip.api_case_jobs import _file_key
        self.assertIsNone(_file_key([], "conftest.py"))
        self.assertIsNone(_file_key([], "__init__.py"))
        self.assertIsNone(_file_key(["tests"], "payload.json"))
        self.assertEqual(_file_key(["orders"], "test_list_orders.py"), _file_key(["Orders"], "ListOrders.spec.ts"))
        self.assertEqual(_file_key(["orders"], "List_orders.robot"), (("orders",), "listorders"))

    def test_the_built_folder_is_never_outside_the_framework(self):
        row = {"root": str(self.fw), "target": "robot", "kind": "robot"}
        self.assertEqual(self.jobs._built_folder("demo", row, "robot"), (self.fw / "Apps" / "demo" / "api").resolve())
        self.assertIsNone(self.jobs._built_folder("../../../out", row, "robot"))
        self.assertIsNone(self.jobs._built_folder("demo", {"root": ""}, "robot"))

    def test_the_build_routes_need_the_view_and_the_build_right(self):
        viewer = {"perms": list(permissions.BUILTIN_ROLES["viewer"]["permissions"])}
        for method, pattern, need in (("GET", "/api/api-tests/{app}", "build.view"),
                                      ("POST", "/api/api-tests/{app}/build", "build.run")):
            self.assertEqual(permissions.rule_for(method, pattern), need)
            self.assertFalse(permissions.holds({"perms": []}, need), "no rights: refused")
        self.assertTrue(permissions.holds(viewer, "build.view"))
        self.assertFalse(permissions.holds(viewer, "build.run"), "a viewer reads but never builds")


class _Runner:
    def __init__(self):
        self.jobs = []

    def submit(self, kind, argv, **options):
        self.jobs.append((kind, argv, options))
        return f"job{len(self.jobs)}"


if __name__ == "__main__":
    unittest.main()
