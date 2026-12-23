"""
NEW-75: API test cases belong to an application of a VALIQE project. What the API generation reads comes from the
application (its API section and its environments' API addresses); the cases are written under the project's test
cases folder, a reviewed case is kept when they are generated again, and the copy that is set aside stays in the
project's area. The model is replaced; no network, no real folder.

Run from the repository root:
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_api_app_settings -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_SRC, "script_support", "api"))

import api_app_settings  # noqa: E402
import api_cases  # noqa: E402
import api_requirements  # noqa: E402
import api_test_generator  # noqa: E402
from agent.tests import temporary_home  # noqa: E402

OPENAPI = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "/api/v1"}],
           "paths": {"/orders": {"get": {"summary": "List orders", "responses": {"200": {"description": "ok"}}}}}}
CASE = {"title": "Orders are listed", "objective": "Verify the list", "requirement": "FR-1", "priority": "P1",
        "process": "Orders", "expected_results": ["A list."],
        "steps": [{"step": 1, "description": "List.", "request": {"method": "GET", "path": "/orders"},
                   "expect": {"status": 200}}]}


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


class ApplicationSettingsTests(unittest.TestCase):
    def setUp(self):
        self.home = temporary_home.use(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        write(self.ws / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/", "api": {
            "openapi": "api/openapi.json", "requirements": ["reqs"]}})
        write(self.ws / "input" / "api" / "openapi.json", OPENAPI)
        write(self.ws / "input" / "reqs" / "orders.md", "# Orders\n\nFR-1 A customer lists orders.\n")
        write(self.ws / "input" / "reqs" / ".hidden.md", "x")
        write(self.ws / "input" / "reqs" / "notes.bin", "x")
        self.envs = write(Path(self._tmp.name) / "environments.json", {"shop": [
            {"name": "default"}, {"name": "uat", "start_url": "https://uat.example.com/",
                                  "api_url": "http://127.0.0.1:9/api/v1"}]})

    def settings(self, **kw):
        return api_app_settings.settings(self.ws, "shop", env_file=self.envs, **kw)

    def test_without_a_config_path_the_installation_file_is_the_home_set_at_call_time(self):
        # api_test_generator was imported before this test set its home: the file is found when called, not at import
        write(self.home / "config" / "api_test_config.json", {"defaults": {"timeout_s": 11}})
        merged = api_test_generator.project_settings("p", "shop", workspace=self.ws)
        self.assertEqual(merged["timeout_s"], 11)
        other = Path(self._tmp.name) / "other_home"
        write(other / "config" / "api_test_config.json", {"defaults": {"timeout_s": 12}})
        with mock.patch.dict(os.environ, {"QEIP_HOME": str(other)}):
            self.assertEqual(api_test_generator.project_settings("p", "shop", workspace=self.ws)["timeout_s"], 12)
        self.assertFalse(hasattr(api_test_generator, "CONFIG_FILE"), "no path frozen at import")

    def test_settings_are_read_from_the_application_not_from_an_api_project_list(self):
        s = self.settings()
        self.assertEqual(Path(s["openapi"]), (self.ws / "input" / "api" / "openapi.json").resolve())
        self.assertEqual([Path(p).name for p in s["requirements"]], ["orders.md"], "a folder: its documents only")
        self.assertEqual(Path(s["cases_dir"]), self.ws / "input" / "test_cases" / "api" / "shop")
        self.assertEqual(s["env"], "uat", "the first environment that has an API address")
        self.assertEqual(json.loads(Path(s["environment"]).read_text())["baseUrl"], "http://127.0.0.1:9/api/v1")
        write(Path(self._tmp.name) / "cfg.json", {"defaults": {"timeout_s": 7}, "projects": {"old": {"openapi": "x"}}})
        merged = api_test_generator.project_settings("p", "shop", config_path=Path(self._tmp.name) / "cfg.json",
                                                     workspace=self.ws)
        self.assertEqual(merged["timeout_s"], 7, "the installation's defaults stay")
        self.assertNotIn("old", json.dumps(merged), "an old API project is not a source of settings")

    def test_an_environment_without_an_api_address_is_refused_in_plain_words(self):
        with self.assertRaises(SystemExit) as caught:
            self.settings(env="default")
        self.assertIn("has no API address", str(caught.exception))
        with self.assertRaises(SystemExit) as caught:
            api_app_settings.settings(self.ws, "nosuch", env_file=self.envs)
        self.assertIn("no application", str(caught.exception))

    def test_the_old_command_line_form_says_what_to_use_now(self):
        for main in (api_requirements.main, api_test_generator.main):
            with self.assertRaises(SystemExit) as caught:
                main(["--project", "some_project"])
            text = str(caught.exception)
            self.assertIn("--app", text)
            self.assertIn("Applications & environments", text)
            self.assertIn("api_test_config.json", text)

    def generate(self, replace=False):
        settings = self.settings()

        def fake(prompt, schema, activity):
            return {"response": json.dumps({"cases": [CASE], "not_testable": []}), "prompt_eval_count": 3,
                    "eval_count": 2}
        with mock.patch("model_backend.generate", fake), mock.patch("model_usage.record"):
            return api_requirements.run(settings, replace=replace, log=lambda *_: None), Path(settings["cases_dir"])

    def test_generation_writes_the_cases_in_the_projects_test_cases_area(self):
        report, cases = self.generate()
        self.assertEqual(len(report["cases"]), 1)
        self.assertTrue(str(cases).startswith(str(self.ws / "input" / "test_cases")))
        self.assertEqual(len(api_cases.find_cases(cases)), 1)

    def test_a_reviewed_case_is_kept_and_the_set_aside_copy_stays_in_the_project_area(self):
        _, cases = self.generate()
        case = api_cases.find_cases(cases)[0]
        api_cases.mark_reviewed(case)
        other = write(cases / "orders" / "Hand_written.json",
                      {"name": "Hand", "steps": [{"step": 1, "request": {"method": "GET", "path": "/orders"}}]})
        self.generate(replace=True)
        self.assertEqual(json.loads(case.read_text())["status"], "REVIEWED", "kept as it is")
        self.assertFalse(other.exists(), "an unreviewed case is replaced ...")
        removed = list((self.ws / "input" / "test_cases" / "api" / ".agent" / "removed").glob("shop-*"))
        self.assertEqual(len(removed), 1, "... after a copy is kept inside the project's area")
        self.assertTrue((removed[0] / "orders" / "Hand_written.json").is_file())

    def test_the_ui_test_list_never_sees_the_api_cases(self):
        """orchestrator.find_test_cases (Build's test picker) takes */*.json: the API cases are one level deeper."""
        import orchestrator
        self.generate()
        found, _ = orchestrator.find_test_cases(self.ws / "input" / "test_cases")
        self.assertEqual(found, [])


POST_CASE = {"name": "Place an order", "objective": "Create", "status": "READY",
             "steps": [{"step": 1, "description": "Create.", "request": {"method": "POST", "path": "/orders",
                                                                         "body": {"amount": 5}},
                        "expect": {"status": 202}}]}
SECRET = "s3cr3t-Value-91827"


def rmtree(path):
    import shutil
    shutil.rmtree(path, ignore_errors=True)


class BuildIntoFrameworkTests(unittest.TestCase):
    """NEW-75 stage 2: the API tests are built into the project's framework, under the application, in its language."""

    MAPS = {"pytest": ("pytest", "test_*.py"), "playwright-py": ("playwright", "test_*.py"),
            "playwright-ts": ("playwright-ts", "*.spec.ts"), "robot": ("robot", "*.robot")}

    def setUp(self):
        temporary_home.use(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.ws, self.fw = root / "ws", root / "framework"
        self.fw.mkdir()
        write(self.ws / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/", "api": {
            "openapi": "api/openapi.json", "read_only_requests": ["POST /orders"]}})
        write(self.ws / "input" / "api" / "openapi.json", {**OPENAPI, "paths": {
            **OPENAPI["paths"], "/orders": {**OPENAPI["paths"]["/orders"], "post": {
                "summary": "Place", "responses": {"202": {"description": "ok"}}}}}})
        cases = self.ws / "input" / "test_cases" / "api" / "shop"
        write(cases / "orders" / "List_orders.json", {**CASE, "name": "List orders", "status": "READY"})
        write(cases / "orders" / "Place_order.json", {**POST_CASE, "name": "Place order", "status": "REVIEWED"})
        write(cases / "orders" / "Odd_case.json", {**CASE, "name": "Odd case", "status": "NEEDS_REVIEW",
                                                           "problems": ["step 2 checks a field the API does not return"]})
        write(root / "creds.json", {"password": SECRET})
        self.envs = write(root / "environments.json", {"shop": [
            {"name": "default"},
            {"name": "dev", "start_url": "https://d.example.com/", "api_url": "http://127.0.0.1:9/api/v1"},
            {"name": "prod", "start_url": "https://p.example.com/", "api_url": "http://127.0.0.1:9/api/v1",
             "api_writes": False}]})
        self.root = root

    def configure(self, read_only=None):
        block = {"openapi": "api/openapi.json"}
        if read_only:
            block["read_only_requests"] = read_only
        write(self.ws / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/",
                                                         "api": block})

    def build(self, framework="pytest", env="dev", **kw):
        with mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": str(self.fw)}):
            settings = {**api_test_generator.DEFAULTS,
                        **api_app_settings.settings(self.ws, "shop", env, env_file=self.envs)}
        settings["framework"] = framework
        settings["environment_credentials"] = str(self.root / "creds.json")
        report = api_test_generator.generate(settings, log=lambda *_: None, **kw)
        return report, self.fw / "Apps" / "shop" / "api"

    def test_each_framework_gets_its_own_language_under_the_application_and_nothing_else(self):
        for fw_map, (target, pattern) in self.MAPS.items():
            with self.subTest(framework=fw_map):
                report, folder = self.build(fw_map)
                self.assertEqual(report["targets"], [target], "the framework decides, no list")
                self.assertTrue(list((folder / "tests").rglob(pattern)), f"{fw_map}: tests in its language")
                kinds = {p.suffix for p in (folder / "tests").rglob("*") if p.is_file()}
                self.assertEqual(len(kinds), 1, f"no other language: {kinds}")
                for test in (folder / "tests").rglob(pattern):      # the map's api tag is on every test written
                    self.assertIn("api_test", test.read_text(encoding="utf-8"), str(test))
                if (folder / "pytest.ini").is_file():
                    self.assertIn("api_test:", (folder / "pytest.ini").read_text(encoding="utf-8"), "marker registered")
                self.assertFalse((self.ws / "generated" / "api_tests").exists(), "the old default is gone")
                self.assertFalse((folder / target).exists(), "no folder per target inside the application's folder")
                rmtree(self.fw / "Apps")

    def test_a_case_marked_needs_review_is_not_built_and_the_report_says_why(self):
        report, folder = self.build()
        built = {e["case"] for e in report["generated"]}
        self.assertEqual(built, {"List orders", "Place order"})
        skipped = {e["case"]: e["errors"] for e in report["skipped"]}
        self.assertIn("NEEDS_REVIEW", skipped["Odd case"][0])
        # NEW-164: nothing in the portal can mark a case reviewed any more, so the report names the problems and
        # what can be done, never a marking step
        self.assertNotIn("mark it reviewed", " ".join(skipped["Odd case"]))
        self.assertIn("step 2 checks a field the API does not return", skipped["Odd case"])
        self.assertFalse(list(folder.rglob("*odd*")))

    def test_an_environment_with_writes_off_generates_writing_cases_skipped_with_the_reason(self):
        self.configure()
        self.assertIs(api_app_settings.writes_allowed(self.envs, "shop", "prod"), False)
        self.assertIsNone(api_app_settings.writes_allowed(self.envs, "shop", "dev"), "no own value: installation default")
        report, _ = self.build(env="prod")
        place = next(e for e in report["generated"] if e["case"] == "Place order")
        self.assertIn("may not change data in this environment", place["generated_skipped"])
        report, _ = self.build(env="dev")
        place = next(e for e in report["generated"] if e["case"] == "Place order")
        self.assertNotIn("generated_skipped", place, "writes on: it runs")

    def test_the_applications_read_only_requests_make_a_request_that_changes_nothing_run_where_writes_are_off(self):
        report, _ = self.build(env="prod")          # the section lists POST /orders as changing nothing
        place = next(e for e in report["generated"] if e["case"] == "Place order")
        self.assertEqual(place["writes"], [])
        self.assertNotIn("generated_skipped", place)

    def test_a_method_a_person_edited_is_kept_on_rebuild_and_discard_edits_writes_it_again(self):
        _, folder = self.build()
        test = next((folder / "tests").rglob("test_list_orders.py"))
        test.write_text(test.read_text(encoding="utf-8").rstrip() + "\n    # PERSON-LINE\n", encoding="utf-8")
        report, _ = self.build()
        self.assertIn("PERSON-LINE", test.read_text(encoding="utf-8"), "kept as edited")
        self.assertTrue(report["kept_edited"])
        self.build(discard_edits=True)
        self.assertNotIn("PERSON-LINE", test.read_text(encoding="utf-8"), "Discard edits regenerates")

    def test_no_secret_value_is_in_any_written_file(self):
        write(self.ws / "input" / "test_cases" / "api" / "shop" / "orders" / "Login.json", {
            "name": "Login", "status": "READY", "steps": [{"step": 1, "description": "Sign in.", "request": {
                "method": "GET", "path": "/orders", "headers": {"X-Key": "{{password}}"}}, "expect": {"status": 200}}]})
        for fw_map in self.MAPS:
            self.build(fw_map)
            for path in self.fw.rglob("*"):
                if path.is_file():
                    self.assertNotIn(SECRET, path.read_text(encoding="utf-8", errors="replace"), str(path))
            rmtree(self.fw / "Apps")

    def test_with_no_framework_nothing_is_written_to_a_default_place(self):
        with mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": ""}):
            settings = {**api_test_generator.DEFAULTS,
                        **api_app_settings.settings(self.ws, "shop", "dev", env_file=self.envs)}
        with self.assertRaises(SystemExit) as caught:
            api_test_generator.generate(settings, log=lambda *_: None)
        self.assertIn("no framework folder", str(caught.exception))
        self.assertFalse((self.ws / "generated" / "api_tests").exists())



OLD_TARGETS = ["robot", "pytest", "playwright", "playwright-ts"]      # an installation file from before NEW-75


class TargetsTheFrameworkDecidesTests(unittest.TestCase):
    """NEW-267: a build into a project's framework writes that framework map's own API target; an installation file
    whose "defaults" still list every target never applies, from the portal's build or a hand run."""

    MAPS = BuildIntoFrameworkTests.MAPS
    setUp = BuildIntoFrameworkTests.setUp

    def old_config(self):
        return write(self.root / "api_test_config.json", {"defaults": {"targets": OLD_TARGETS, "timeout_s": 7}})

    def env(self):
        return {"QE_FRAMEWORK_DIR": str(self.fw), "QE_WORKSPACE": str(self.ws),
                api_app_settings.ENV_FILE_VARIABLE: str(self.envs)}

    def test_an_installation_file_with_the_old_default_builds_into_the_framework_with_its_own_target(self):
        config = self.old_config()
        for fw_map, (target, pattern) in self.MAPS.items():
            with self.subTest(framework=fw_map), mock.patch.dict(os.environ, self.env()):
                settings = api_test_generator.project_settings("p", "shop", "dev", config_path=config)
                self.assertNotIn("targets", settings, "an installation default never names the targets")
                self.assertEqual(settings["timeout_s"], 7, "every other default still applies")
                settings["framework"] = fw_map
                report = api_test_generator.generate(settings, log=lambda *_: None)
                self.assertEqual(report["targets"], [target])
                self.assertTrue(list((self.fw / "Apps" / "shop" / "api" / "tests").rglob(pattern)))
                rmtree(self.fw / "Apps")

    def test_a_hand_run_without_targets_builds_what_the_portal_build_builds(self):
        config = self.old_config()
        with mock.patch.dict(os.environ, self.env()), mock.patch.object(api_app_settings, "config_file", lambda: config),                 mock.patch("selfheal_loading.require"), mock.patch("builtins.print"):
            # the portal's command line (api_case_jobs.start_build): no --targets
            self.assertEqual(api_test_generator.main(["--project", "p", "--app", "shop", "--env", "dev",
                                                      "--framework-map", "playwright-ts"]), 0)
        report = json.loads((self.fw / "Apps" / "shop" / "api" / "generation_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["targets"], ["playwright-ts"])
        self.assertTrue(list((self.fw / "Apps" / "shop" / "api" / "tests").rglob("*.spec.ts")))

    def test_a_target_that_is_not_the_frameworks_own_is_refused_in_plain_words(self):
        with mock.patch.dict(os.environ, self.env()):
            settings = api_test_generator.project_settings("p", "shop", "dev", config_path=self.old_config())
        settings["framework"] = "pytest"
        with self.assertRaises(SystemExit) as caught:
            api_test_generator.generate(settings, targets=["robot"], log=lambda *_: None)
        self.assertIn("its own (pytest)", str(caught.exception))
        self.assertFalse((self.fw / "Apps").exists(), "nothing written")

    def test_an_output_folder_still_takes_the_targets_named(self):
        settings = {**api_test_generator.DEFAULTS, **api_app_settings.settings(self.ws, "shop", "dev", env_file=self.envs)}
        out = self.root / "out"
        report = api_test_generator.generate(settings, targets=["pytest", "robot"], out=str(out), log=lambda *_: None)
        self.assertEqual(report["targets"], ["pytest", "robot"])
        self.assertTrue((out / "pytest").is_dir() and (out / "robot").is_dir())


VALUES_CASE = {"name": "Customer orders", "status": "READY", "steps": [{
    "step": 1, "description": "List a customer's orders.", "request": {
        "method": "GET", "path": "/orders", "query": {"customer": "{{customer_id}}", "region": "{{Region}}"},
        "headers": {"X-Pass": "{{password}}"}}, "expect": {"status": 200}}]}
DATA_PASSWORD = "Data-Pw-Odd-4471"


class TestDataFromTheEnvironmentTests(unittest.TestCase):
    """NEW-268: a {{value}} the case does not carry is read from the environment's test data overrides (what a UI run
    gets as QE_DATA_<NAME>, the same names and the same rule) in plain; credentials stay for secrets."""

    setUp = BuildIntoFrameworkTests.setUp

    def environments(self, data, project_data=None):
        rows = {"shop": [{"name": "dev", "start_url": "https://d.example.com/", "api_url": "http://127.0.0.1:9/api/v1",
                          "data": data}]}
        return write(self.root / "environments.json", rows)

    def build(self, data, creds=None):
        envs = self.environments(data)
        cases = self.ws / "input" / "test_cases" / "api" / "shop"
        rmtree(cases)
        write(cases / "orders" / "Customer_orders.json", VALUES_CASE)
        write(self.root / "creds.json", creds if creds is not None else {"password": SECRET, "customer_id": "C-CRED"})
        with mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": str(self.fw)}):
            settings = {**api_test_generator.DEFAULTS, **api_app_settings.settings(self.ws, "shop", "dev", env_file=envs)}
        settings["framework"] = "pytest"
        settings["environment_credentials"] = str(self.root / "creds.json")
        report = api_test_generator.generate(settings, log=lambda *_: None)
        folder = self.fw / "Apps" / "shop" / "api"
        environment = json.loads((folder / "environment.json").read_text(encoding="utf-8")) \
            if (folder / "environment.json").is_file() else {}
        return report, environment, folder

    def test_plain_values_come_from_the_test_data_and_secrets_from_the_credentials(self):
        report, environment, folder = self.build({"Customer ID": "C-1001", "region": "north", "Password": DATA_PASSWORD})
        self.assertEqual(report["skipped"], [])
        self.assertEqual(environment["customer_id"], "C-1001", "in both places: the test data wins for a plain name")
        self.assertEqual(environment["Region"], "north", "matched by name as a run matches QE_DATA_REGION")
        self.assertEqual(environment["password"], "${env:QE_SECRET_PASSWORD}",
                         "in both places: the credential wins for a name the secret rule calls secret")
        (entry,) = report["generated"]
        self.assertEqual(entry["from_environment"], ["Region", "customer_id", "password"])
        for path in folder.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(SECRET, text, path)
                self.assertNotIn(DATA_PASSWORD, text, f"a secret-named test data value is never plain: {path}")

    def test_a_secret_named_value_only_in_the_test_data_is_a_reference_never_plain(self):
        report, environment, _ = self.build({"customer_id": "C-1", "region": "n", "password": DATA_PASSWORD}, creds={})
        self.assertEqual(report["skipped"], [])
        self.assertEqual(environment["password"], "${env:QE_DATA_PASSWORD}", "the run sets it from the test data")
        self.assertNotIn(DATA_PASSWORD, json.dumps(environment))

    def test_a_value_in_neither_place_names_both(self):
        report, _, _ = self.build({"region": "north"}, creds={"password": SECRET})
        (entry,) = report["skipped"]
        self.assertIn("{{customer_id}} is not in the environment file", entry["errors"][0])
        self.assertIn("test data", entry["errors"][0])
        self.assertIn("credentials", entry["errors"][0])

    def test_a_run_and_the_build_name_the_values_alike(self):
        import environment_values
        data = {"Customer ID": "C-1", "row": "9", "empty": None}
        self.assertEqual(environment_values.data_variables(data), {"QE_DATA_CUSTOMER_ID": "C-1"},
                         "the data set's own QE_DATA_ROW is never overwritten by a value")
        kind, variable = environment_values.credential_fallback("customer_id", (), {"QE_SECRET_CUSTOMER_ID": ""},
                                                                environment_values.data_variables(data))
        self.assertEqual((kind, variable), ("data", "QE_DATA_CUSTOMER_ID"))
        self.assertEqual(environment_values.credential_fallback("customer_id", {"customer_id": "own"}, {}, data)[0],
                         "case", "the case's own value first")

    def test_one_projects_environment_data_is_never_read_by_another_projects_build(self):
        config = self.root / "config"
        write(config / "environments.team-a.json", {"shop": [{"name": "dev", "api_url": "http://127.0.0.1:9/a",
                                                              "data": {"customer_id": "A-ONLY"}}]})
        write(config / "environments.team-b.json", {"shop": [{"name": "dev", "api_url": "http://127.0.0.1:9/b",
                                                              "data": {"customer_id": "B-ONLY"}}]})
        write(config / "environments.json", {"shop": [{"name": "dev", "api_url": "http://127.0.0.1:9/old"}]})
        with mock.patch.object(api_app_settings.state_home, "config_folder", lambda default: str(config)), \
                mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": str(self.fw)}):
            os.environ.pop(api_app_settings.ENV_FILE_VARIABLE, None)
            # a hand run: the project's own file, never another's
            b = api_test_generator.project_settings("team-b", "shop", "dev", workspace=self.ws, config_path=self.root / "no.json")
            self.assertEqual(b["test_data"], {"customer_id": "B-ONLY"})
            # a project without its own file, or a name that tries to leave the folder: the old shared file only
            for other in ("team-c", "../config/environments.team-a"):
                self.assertEqual(api_test_generator.project_settings(other, "shop", "dev", workspace=self.ws, config_path=self.root / "no.json")["test_data"],
                                 {}, other)
            # the portal's job names the project's own file (start_build: QE_ENVIRONMENTS_FILE): that one wins
            with mock.patch.dict(os.environ, {api_app_settings.ENV_FILE_VARIABLE: str(config / "environments.team-a.json")}):
                self.assertEqual(api_test_generator.project_settings("team-b", "shop", "dev", workspace=self.ws, config_path=self.root / "no.json")["test_data"],
                                 {"customer_id": "A-ONLY"}, "the file the portal named for the job's own project")

    def test_an_applications_context_sections_reach_the_model_call_and_no_other_application_gets_them(self):
        """NEW-290: the application's API section's requirements_model is merged over the installation's defaults."""
        write(self.ws / "input" / "reqs" / "orders.md", "# Orders\n\nFR-1 A customer lists orders.\n\n"
                                                         "# Business rules\n\nRULE-ONLY-HERE applies.\n")
        write(self.ws / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/", "api": {
            "openapi": "api/openapi.json", "requirements": ["reqs"],
            "requirements_model": {"context_sections": ["business rules"], "fix_rounds": 3, "_note": "x"}}})
        write(self.ws / "crawl_configs" / "twin.json", {"app": "twin", "start_url": "https://twin.example.com/", "api": {
            "openapi": "api/openapi.json", "requirements": ["reqs"]}})
        config = write(Path(self._tmp.name) / "cfg.json", {"defaults": {"requirements_model": {
            "context_sections": ["installation heading"], "fix_rounds": 2, "max_cases_per_call": 7}}})
        mine = api_test_generator.project_settings("p", "shop", config_path=config, workspace=self.ws, env=None)
        model = api_requirements.requirement_settings(mine)
        self.assertEqual(model["context_sections"], ["business rules"], "the application's value wins")
        self.assertEqual(model["fix_rounds"], 3)
        self.assertEqual(model["max_cases_per_call"], 7, "what it does not set stays the installation's")
        self.assertNotIn("_note", model)
        other = api_requirements.requirement_settings(
            api_test_generator.project_settings("p", "twin", config_path=config, workspace=self.ws, env=None))
        self.assertEqual(other["context_sections"], ["installation heading"], "another application: not its headings")
        self.assertEqual(other["fix_rounds"], 2)
        prompts_sent = []

        def fake(prompt, schema, activity):
            prompts_sent.append(prompt)
            return {"response": json.dumps({"cases": [CASE], "not_testable": []}), "prompt_eval_count": 1, "eval_count": 1}
        with mock.patch("model_backend.generate", fake), mock.patch("model_usage.record"):
            mine_log = []
            api_requirements.run(mine, log=mine_log.append, replace=True)
        self.assertTrue(any("RULE-ONLY-HERE" in p for p in prompts_sent), "the headings reach the model call")
        self.assertNotIn("shared context 0 chars", " ".join(mine_log), "the application's headings are the shared context")
        logged = []
        with mock.patch("model_backend.generate", fake), mock.patch("model_usage.record"):
            api_requirements.run(api_test_generator.project_settings("p", "twin", config_path=config, workspace=self.ws,
                                                                     env=None), log=logged.append, replace=True)
        self.assertIn("shared context 0 chars", " ".join(logged), "another application: none of the headings")

    def test_one_projects_application_settings_are_never_read_by_another_projects_build(self):
        other = Path(self._tmp.name) / "other_ws"
        write(other / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/", "api": {
            "requirements_model": {"context_sections": ["OTHER-PROJECT"]}}})
        mine = write(self.ws / "crawl_configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/", "api": {
            "openapi": "api/openapi.json", "requirements": ["reqs"]}})
        self.assertTrue(mine.is_file())
        s = api_test_generator.project_settings("p", "shop", workspace=self.ws)
        self.assertNotIn("app_requirements_model", s, "this project's application has none; the other's are not read")
        self.assertNotIn("OTHER-PROJECT", json.dumps(s))


class HandRunMessageTests(unittest.TestCase):
    def test_a_hand_run_without_selfheal_repo_is_told_to_set_it(self):
        import selfheal_loading
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(selfheal_loading, "default_folder", lambda: Path(tmp) / "none"):
            os.environ.pop(selfheal_loading.ENV_FOLDER, None)
            with self.assertRaises(SystemExit) as caught:
                selfheal_loading.require()
            self.assertIn("set the environment variable SELFHEAL_REPO", str(caught.exception))
            os.environ[selfheal_loading.ENV_FOLDER] = str(Path(tmp) / "named")
            with self.assertRaises(SystemExit) as caught:
                selfheal_loading.require()
            self.assertNotIn("set the environment variable", str(caught.exception), "a named folder: its own message")

if __name__ == "__main__":
    unittest.main()
