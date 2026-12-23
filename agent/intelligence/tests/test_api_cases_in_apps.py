"""
NEW-75, stage 1: API test cases are part of the project's application, not a project of their own.

What is checked: the application's API section and its environments' API addresses (saved and validated), the
generation as a portal job of the project (refused without settings, a document that is not the application's, another
project's application, a reached model limit; its result and its model use counted), the cases in the project's test
cases area only (another project cannot list or generate them), a reviewed case kept, the set-aside copy aged
out by housekeeping, the Test cases list with API cases, and the upgrade that moves an old API project into its
application. No job runs, no model is called, no network; throwaway folders only.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_api_cases_in_apps -v
"""

import contextlib
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from qeip import api_projects_carry_over as carry, auth as auth_mod, state_version
from qeip.api import Platform
from qeip.auth import PROJECT
from qeip.config import read_json
from qeip.usage import QuotaReached
from test_access_control import Clock, Portal, no_network
from test_testcases import with_pipeline_code

REAL_SRC = Path(__file__).resolve().parents[2] / "src"
OPENAPI = {"openapi": "3.0.0", "info": {"title": "t", "version": "1"}, "servers": [{"url": "/api/v1"}],
           "paths": {"/orders": {"get": {"summary": "List orders", "responses": {"200": {"description": "ok"}}}}}}
CASE = {"name": "API-01 Orders are listed", "type": "API", "status": "READY",
        "steps": [{"step": 1, "description": "List.", "request": {"method": "GET", "path": "/orders"},
                   "expect": {"status": 200}}]}


@contextlib.contextmanager
def in_project(pid):
    mark = PROJECT.set(pid)
    try:
        yield
    finally:
        PROJECT.reset(mark)


class Runner:
    """A stand-in for the job runner: the jobs it was given."""

    def __init__(self):
        self.jobs = []

    def submit(self, kind, argv, **options):
        self.jobs.append((kind, argv, options))
        return f"job{len(self.jobs)}"


class ApiCasesInAppsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls._network = no_network()
        cls.portal = portal = Portal(paths)
        cls.p = portal.p
        cls.admin = portal.first_admin()
        for name in ("Team W", "Team X"):
            assert portal.call("/api/projects", "POST", {"name": name}, cookie=cls.admin)[0] == 200
        cls.ws = {pid: cls.p.projects.workspace_root(pid) for pid in ("team-w", "team-x")}
        for pid, host in (("team-w", "shop.w.example.com"), ("team-x", "shop.x.example.com")):
            helpers.write(cls.ws[pid] / "crawl_configs" / "shop.json", {"app": "shop", "start_url": f"https://{host}/"})
        helpers.write(cls.ws["team-x"] / "crawl_configs" / "kiosk.json", {"app": "kiosk", "start_url": "https://k.x.example.com/"})
        helpers.write(cls.ws["team-w"] / "input" / "api" / "openapi.json", OPENAPI)
        helpers.write(cls.ws["team-w"] / "input" / "reqs" / "orders.md", "# Orders\n\nFR-1 Orders are listed.\n")
        helpers.write(cls.ws["team-w"] / "input" / "reqs" / "extra.md", "# Extra\n\nFR-2 more.\n")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._network()
        cls._repo.__exit__(None, None, None)

    def setUp(self):
        for ws in self.ws.values():             # each test starts with no cases, no copies and no API settings
            shutil.rmtree(ws / "input" / "test_cases", ignore_errors=True)
        for name in ("shop", "kiosk"):
            for ws in self.ws.values():
                if (ws / "crawl_configs" / f"{name}.json").exists():
                    cfg = read_json(ws / "crawl_configs" / f"{name}.json")
                    cfg.pop("api", None)
                    helpers.write(ws / "crawl_configs" / f"{name}.json", cfg)
        helpers.write(self.p.apps.env_file, {})
        self.jobs = self.p.api_case_jobs
        self.runner, self.jobs.runner = self.jobs.runner, Runner()
        self.addCleanup(setattr, self.jobs, "runner", self.runner)

    def configure(self):
        with in_project("team-w"):
            self.p.apps.save_config("shop", {"api.openapi": "api/openapi.json", "api.requirements": ["reqs"]})
            self.p.apps.save_environments("shop", [{"name": "default"}, {"name": "uat", "start_url": "https://u.w.example.com/",
                                                                          "api_url": "https://api.u.w.example.com/v1"}])

    def put_case(self, project="team-w", rel="orders/List_orders.json", **extra):
        path = self.ws[project] / "input" / "test_cases" / "api" / "shop" / rel
        helpers.write(path, {**CASE, **extra})
        return path

    # ---------------- the application's API section ----------------

    def test_the_api_section_saves_and_an_address_is_kept_per_existing_environment(self):
        self.configure()
        with in_project("team-w"):
            self.assertEqual(self.p.apps.raw_config("shop")["api"],
                             {"openapi": "api/openapi.json", "requirements": ["reqs"]})
            envs = {e["name"]: e for e in self.p.apps.environments("shop")}
            self.assertEqual(envs["uat"]["api_url"], "https://api.u.w.example.com/v1")
            self.assertNotIn("api_url", envs["default"], "an environment without an address stores none")
            form = self.p.apps.config_form("shop")
            self.assertIn("API", {f["group"] for f in form["fields"] if f["key"].startswith("api.")})

    def test_the_environment_says_whether_api_tests_may_change_data_and_the_section_lists_requests_that_change_nothing(self):
        with in_project("team-w"):
            self.p.apps.save_config("shop", {"api.requirements_model.context_sections": ["Business rules", ""]})
            self.assertEqual(self.p.apps.raw_config("shop")["api"]["requirements_model"],
                             {"context_sections": ["Business rules"]}, "NEW-290: held in plain words in the settings")
            self.p.apps.create("twin", "https://twin.w.example.com/")
            self.assertNotIn("requirements_model", self.p.apps.raw_config("twin").get("api", {}), "another application: none")
            self.p.apps.save_config("shop", {"api.read_only_requests": ["POST /auth/login", ""]})
            self.assertEqual(self.p.apps.raw_config("shop")["api"]["read_only_requests"], ["POST /auth/login"])
            self.p.apps.save_environments("shop", [
                {"name": "default"},
                {"name": "prod", "start_url": "https://p.w.example.com/", "api_url": "https://api.p.w.example.com/v1",
                 "api_writes": False},
                {"name": "uat", "start_url": "https://u.w.example.com/", "api_url": "https://api.u.w.example.com/v1"}])
            envs = {e["name"]: e for e in self.p.apps.environments("shop")}
            self.assertIs(envs["prod"]["api_writes"], False)
            self.assertNotIn("api_writes", envs["uat"], "nothing stored when the form did not say: the default applies")
            self.assertNotIn("api_writes", envs["default"])

    def test_a_bad_address_or_a_file_outside_the_allowed_folders_is_refused(self):
        outside = Path(tempfile.mkdtemp(prefix="outside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        helpers.write(outside / "openapi.json", OPENAPI)
        with in_project("team-w"):
            with self.assertRaises(ValueError) as caught:
                self.p.apps.save_environments("shop", [{"name": "default"}, {"name": "uat", "start_url": "https://u/",
                                                                              "api_url": "ftp://files.example.com"}])
            self.assertIn("1.api_url", caught.exception.args[0])
            before = self.p.apps.raw_config("shop").get("api")
            for value, why in (("api/missing.json", "no such file"), (str(outside / "openapi.json"), "must be inside"),
                               ("../../../../outside.json", "must be inside")):
                with self.assertRaises(ValueError) as caught:
                    self.p.apps.save_config("shop", {"api.openapi": value})
                self.assertIn(why, caught.exception.args[0]["api.openapi"], value)
            with self.assertRaises(ValueError) as caught:
                self.p.apps.save_config("shop", {"api.requirements": ["reqs", "nodocs"]})
            self.assertIn("api.requirements", caught.exception.args[0])
            self.assertEqual(self.p.apps.raw_config("shop").get("api"), before, "nothing saved with an error")

    def outside_file(self, name="leak.json", text=None):
        path = self.ws["team-w"].parent / name              # beside the workspaces: in the platform's own data
        helpers.write(path, text or json.dumps(OPENAPI))
        self.addCleanup(lambda: path.exists() and path.unlink())
        return path

    def link(self, link, target):
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"links cannot be made here: {exc}")
        self.addCleanup(lambda: os.path.lexists(link) and os.unlink(link))

    def refused(self, key, value):
        with in_project("team-w"):
            with self.assertRaises(ValueError) as caught:
                self.p.apps.save_config("shop", {key: value})
        return caught.exception.args[0][key]

    def test_an_absolute_path_with_dots_is_resolved_before_the_folders_are_checked(self):
        leak = self.outside_file()
        sneaky = str(self.ws["team-w"] / "input" / "api" / ".." / ".." / ".." / leak.name)
        self.assertIn("must be inside", self.refused("api.openapi", sneaky))
        self.assertIn("must be inside", self.refused("api.requirements", [sneaky]))

    def test_a_link_that_points_outside_is_refused_at_save_and_left_out_of_a_folder(self):
        leak = self.outside_file("leak.md", "# secret plans\n")
        self.link(self.ws["team-w"] / "input" / "api" / "link.json", self.outside_file())
        self.link(self.ws["team-w"] / "input" / "reqs" / "link.md", leak)
        self.assertIn("must be inside", self.refused("api.openapi", "api/link.json"))
        self.assertIn("must be inside", self.refused("api.requirements", ["reqs/link.md"]))
        self.configure()
        with in_project("team-w"):
            names = [d["name"] for d in self.jobs.documents("shop")["documents"]]
        self.assertEqual(sorted(names), ["reqs/extra.md", "reqs/orders.md"], "the link in the folder is not offered")

    def test_a_junction_pointing_outside_is_refused_where_links_need_no_rights(self):
        try:
            import _winapi
        except ImportError:
            self.skipTest("junctions exist on Windows only (the link tests above cover the other systems)")
        outside = self.ws["team-w"].parent / "outside_docs"
        helpers.write(outside / "leak.md", "# secret plans\n")
        self.addCleanup(shutil.rmtree, outside, True)
        jx = self.ws["team-w"] / "input" / "reqs" / "jx"
        try:
            _winapi.CreateJunction(str(outside), str(jx))
        except OSError as exc:
            self.skipTest(f"junctions cannot be made here: {exc}")
        self.addCleanup(lambda: os.path.lexists(jx) and os.rmdir(jx))
        self.assertIn("must be inside", self.refused("api.requirements", ["reqs/jx/leak.md"]))
        self.assertIn("must be inside", self.refused("api.requirements", ["reqs/jx"]))

    def test_a_file_swapped_for_a_link_after_saving_is_refused_when_the_job_starts(self):
        leak = self.outside_file("leak.md", "# secret plans\n")
        self.configure()
        doc = self.ws["team-w"] / "input" / "reqs" / "orders.md"
        kept = doc.read_bytes()
        doc.unlink()
        self.addCleanup(lambda: (os.path.lexists(doc) and os.unlink(doc), doc.write_bytes(kept)))
        self.link(doc, leak)
        with in_project("team-w"):
            with self.assertRaises(ValueError) as caught:
                self.jobs.start("shop", ["reqs/orders.md"], "uat")
        self.assertIn("documents", caught.exception.args[0])
        api = self.ws["team-w"] / "input" / "api" / "openapi.json"
        saved = api.read_bytes()
        api.unlink()
        self.addCleanup(lambda: (os.path.lexists(api) and os.unlink(api), api.write_bytes(saved)))
        self.link(api, self.outside_file())
        with in_project("team-w"):
            with self.assertRaises(ValueError) as caught:
                self.jobs.start("shop", ["reqs/extra.md"], "uat")
        self.assertIn("openapi", caught.exception.args[0])
        self.assertEqual(self.jobs.runner.jobs, [])

    def test_secrets_hidden_folders_and_other_file_types_are_never_taken_from_a_framework_root(self):
        from unittest import mock
        fw = Path(tempfile.mkdtemp(prefix="fw-"))
        self.addCleanup(shutil.rmtree, fw, True)
        for rel in ("docs/ok.md", "docs/app.secrets.json", "docs/.env", ".git/notes.md", ".agent/x.md", "docs/run.py",
                    "api/spec.json"):
            helpers.write(fw / rel, "# x\n" if rel.endswith(".md") else "{}")
        roots = lambda: [self.ws["team-w"].resolve() / "input", fw.resolve()]
        with mock.patch.object(self.p.apps, "api_roots", roots):
            for value in ("docs/app.secrets.json", "docs/.env", ".git/notes.md", ".agent/x.md", "docs/run.py"):
                self.assertTrue(self.refused("api.requirements", [str(fw / value)]), value)
            self.assertTrue(self.refused("api.openapi", str(fw / "docs" / "app.secrets.json")))
            with in_project("team-w"):
                self.p.apps.save_config("shop", {"api.openapi": str(fw / "api" / "spec.json"),
                                                 "api.requirements": [str(fw / "docs" / "ok.md")]})
                self.p.apps.save_config("shop", {"api.requirements": [str(fw / "docs")]})
                module = self.jobs._module("api_app_settings")
                listed = module.documents([str(fw / "docs")], self.ws["team-w"], roots())
        self.assertEqual([p.name for p in listed], ["ok.md"], "a folder lists documents only")

    def test_the_installations_shared_input_is_not_a_root_of_a_project_with_its_own_workspace(self):
        shared = self.paths.agent_workspace / "input" / "shared_api.json"
        helpers.write(shared, OPENAPI)
        self.addCleanup(shared.unlink)
        self.assertIn("must be inside", self.refused("api.openapi", str(shared)))

    def test_documents_of_one_name_in_different_folders_stay_apart(self):
        for folder in ("one", "two"):
            helpers.write(self.ws["team-w"] / "input" / "reqs" / folder / "notes.md", f"# {folder}\n")
        self.addCleanup(shutil.rmtree, self.ws["team-w"] / "input" / "reqs" / "one", True)
        self.addCleanup(shutil.rmtree, self.ws["team-w"] / "input" / "reqs" / "two", True)
        with in_project("team-w"):
            self.p.apps.save_config("shop", {"api.openapi": "api/openapi.json",
                                             "api.requirements": ["reqs/one", "reqs/two"]})
            self.p.apps.save_environments("shop", [{"name": "default", "api_url": "https://api.w.example.com"}])
            names = [d["name"] for d in self.jobs.documents("shop")["documents"]]
            self.assertEqual(names, ["reqs/one/notes.md", "reqs/two/notes.md"])
            self.jobs.start("shop", ["reqs/two/notes.md"], "default")
        argv = self.jobs.runner.jobs[0][1]
        self.assertEqual(argv.count("--doc"), 1)
        self.assertTrue(Path(argv[argv.index("--doc") + 1]).as_posix().endswith("reqs/two/notes.md"))

    def test_an_api_address_with_a_query_or_user_and_password_is_refused(self):
        with in_project("team-w"):
            for bad in ("https://api.example.com/v1?key=abc", "https://ann:pw@api.example.com/", "https://a.example.com/#x"):
                with self.assertRaises(ValueError) as caught:
                    self.p.apps.save_environments("shop", [{"name": "default", "api_url": bad}])
                self.assertIn("0.api_url", caught.exception.args[0], bad)
        module = self.jobs._module("api_app_settings")
        from qeip.apps import ENV_FIELDS
        field = next(f for f in ENV_FIELDS if f["key"] == "api_url")
        self.assertEqual(field["pattern"], f"({module.ADDRESS})?", "one rule for the form and the upgrade")

    # ---------------- the generation job ----------------

    def test_a_generation_job_is_a_project_job_with_the_applications_settings(self):
        self.configure()
        with in_project("team-w"):
            job = self.jobs.start("shop", ["reqs/orders.md"], "uat")
            kind, argv, options = self.jobs.runner.jobs[0]
            self.assertEqual((job, kind), ("job1", "api_cases"))
            for part in ("--project", "team-w", "--app", "shop", "--env", "uat", "--doc"):
                self.assertIn(part, argv)
            self.assertEqual(Path(argv[argv.index("--doc") + 1]).name, "orders.md")
            self.assertNotIn("--replace", argv, "nothing to replace yet")
            self.assertEqual(options["app"], "shop")
        from qeip import job_kinds, permissions
        self.assertEqual(job_kinds.word("api_cases"), "API test cases")
        self.assertEqual(permissions.JOB_PERMS["api_cases"], "build.cases")

    def test_a_generation_that_cannot_run_is_refused_in_plain_words(self):
        self.configure()
        with in_project("team-w"):
            for call, key in ((lambda: self.jobs.start("shop", ["not_mine.md"], "uat"), "documents"),
                              (lambda: self.jobs.start("shop", ["../../outside.md"], "uat"), "documents"),
                              (lambda: self.jobs.start("shop", ["orders.md"], "default"), "env")):
                with self.assertRaises(ValueError) as caught:
                    call()
                self.assertIn(key, caught.exception.args[0])
        with in_project("team-w"):
            with self.assertRaises(KeyError):       # an application of another project
                self.jobs.start("kiosk", None, "uat")
        with in_project("team-x"):          # an application with no API section yet
            with self.assertRaises(ValueError) as caught:
                self.jobs.start("kiosk", None, None)
            self.assertEqual(set(caught.exception.args[0]), {"openapi", "documents", "env"})
        self.assertEqual(self.jobs.runner.jobs, [])

    def test_cases_already_there_need_a_confirmed_replace_and_a_running_job_blocks_a_second(self):
        self.configure()
        self.put_case()
        with in_project("team-w"):
            with self.assertRaises(ValueError) as caught:
                self.jobs.start("shop", None, "uat")
            self.assertIn("replace", caught.exception.args[0])
            self.jobs.start("shop", None, "uat", replace=True)
            self.assertIn("--replace", self.jobs.runner.jobs[0][1])
            job = self.p.store.create_job("api_cases", app="shop", title="t", command=["x"], params={"app": "shop"})
            self.p.store.update_job(job, status="RUNNING")
            with self.assertRaises(ValueError) as caught:
                self.jobs.start("shop", None, "uat", replace=True)
            self.assertIn("already", caught.exception.args[0]["app"])
            self.p.store.update_job(job, status="DONE")

    def test_another_projects_application_cannot_be_built_or_run_as_api_tests(self):
        """NEW-75 stage 2: Build API tests and Run tests' API tests are the request's project's own."""
        self.configure()
        self.put_case()
        with in_project("team-w"):
            with self.assertRaises(KeyError):
                self.jobs.start_build("kiosk", "uat")                      # Team X's application
            with self.assertRaises(ValueError) as caught:
                self.p.submit("run", {"app": "kiosk", "env": "default", "api_tests": "only"})
            self.assertIn("app", caught.exception.args[0])
        with in_project("team-x"):
            with self.assertRaises(KeyError):
                self.jobs.build_info("nosuch")
            with self.assertRaises(ValueError) as caught:                  # its own shop has no API cases or address
                self.jobs.start_build("shop", None)
            self.assertIn("cases", caught.exception.args[0])
        self.assertEqual(self.jobs.runner.jobs, [])
        from qeip import permissions
        self.assertEqual(permissions.JOB_PERMS["api_build"], "build.run", "the build right the UI build uses")

    def test_another_projects_application_is_not_offered_listed_or_generated(self):
        self.configure()
        path = self.put_case(rel="orders/Mine.json")
        with in_project("team-x"):
            self.assertEqual(self.jobs.cases("shop"), [], "Team X has its own shop: no cases of Team W's")
            with self.assertRaises(KeyError):
                self.jobs.documents("demo")
        with in_project("team-w"):
            self.assertEqual([c["file"] for c in self.jobs.cases("shop")], ["orders/Mine.json"])
            self.assertEqual(json.loads(path.read_text())["status"], "READY", "nothing changed by a refused request")

    def test_the_projects_monthly_model_limit_refuses_a_generation(self):
        self.configure()
        with in_project("team-w"):
            earlier = self.p.store.create_job("api_cases", app="shop", title="t", command=["x"], params={"app": "shop"})
        self.p.store.update_job(earlier, status="DONE")
        self.p.store.add_rows("model_calls", [{"job_id": earlier, "agent": "api_cases", "model": "claude", "calls": 5,
                                               "failed_calls": 0, "seconds": 1, "reused": 0, "source_path": "s",
                                               "detail": {"recorded": True, "prompt_tokens": 1, "output_tokens": 1}}])
        self.p.usage.set_quota("team-w", {"calls": 3})
        self.addCleanup(self.p.usage.set_quota, "team-w", {"calls": None})
        with in_project("team-w"):
            with self.assertRaises(QuotaReached):
                self.jobs.start("shop", None, "uat")
        self.assertEqual(self.jobs.runner.jobs, [])
        status, body, _ = self.portal.call("/api/api-cases/shop/generate", "POST", {"env": "uat"}, cookie=self.admin,
                                           project="team-w")
        self.assertEqual(status, 400, "a clear refusal, not an error: " + str(body))

    def test_a_finished_job_has_a_summary_and_its_model_use_is_counted_for_the_project(self):
        self.configure()
        with in_project("team-w"):
            job = self.p.store.create_job("api_cases", app="shop", title="t", command=["x"], params={"app": "shop"})
        self.p.store.update_job(job, status="DONE")
        helpers.write(self.ws["team-w"] / "input" / "test_cases" / "api" / "shop" / "cases_report.json", {
            "cases": [{"case": "a", "status": "READY"}, {"case": "b", "status": "NEEDS_REVIEW"}],
            "not_testable": [{}], "failed_parts": [], "usage": {"calls": 3, "input_tokens": 90, "output_tokens": 10, "claude": {"calls": 2, "input_tokens": 60, "output_tokens": 6, "seconds": 2.0},
                                                                 "seconds": 3.0}})
        used = self.p.usage.status("team-w")["used"]["calls"]
        with in_project("team-w"):
            summary = self.jobs.finish(self.p.store.get_job(job))
        self.assertEqual((summary["cases"], summary["ready"], summary["needs_review"]), (2, 1, 1))
        self.assertEqual(self.p.usage.status("team-w")["used"]["calls"], used + 2)
        self.assertEqual(self.p.usage.status("team-x")["used"]["calls"], 0, "another project's use is its own")

    # ---------------- review, the list, the copies ----------------

    def test_a_case_already_marked_reviewed_keeps_its_mark_and_there_is_no_review_route(self):
        """NEW-164: nobody can mark a case reviewed now; the mark a case file already has stays."""
        self.configure()
        path = self.put_case(rel="orders/Reviewed.json", status="REVIEWED")
        status, body, _ = self.portal.call("/api/testcases?app=shop", cookie=self.admin, project="team-w")
        self.assertEqual(status, 200, body)
        api = body["api_cases"]
        self.assertEqual([(c["kind"], c["app"], c["status"]) for c in api], [("api", "shop", "REVIEWED")])
        self.assertTrue(all(t["kind"] == "ui" for t in body["tests"]), "the UI cases keep their kind")
        status, body, _ = self.portal.call("/api/testcases?app=shop", cookie=self.admin, project="team-x")
        self.assertEqual(body["api_cases"], [], "another project does not see them")
        self.assertFalse(hasattr(self.jobs, "mark_reviewed"), "no marking from the portal")
        for method in ("POST", "PUT", "DELETE"):
            status, body, _ = self.portal.call("/api/api-cases/shop/review", method,
                                               {"case": "orders/Reviewed.json", "reviewed": False}, cookie=self.admin,
                                               project="team-w")
            self.assertIn(status, (404, 405), f"{method}: the review route is gone")
        self.assertEqual(json.loads(path.read_text())["status"], "REVIEWED", "the mark in the file is untouched")

    def test_housekeeping_ages_out_the_set_aside_copies_of_a_project_area(self):
        removed = self.ws["team-w"] / "input" / "test_cases" / "api" / ".agent" / "removed"
        old, new = removed / "shop-20200101-000000", removed / "shop-20991231-000000"
        for copy in (old, new):
            helpers.write(copy / "orders" / "A.json", CASE)
        t = time.time() - 400 * 86400
        os.utime(old, (t, t))
        report = self.p.housekeeping.clean()
        self.assertFalse(old.exists(), "older than retention.deleted_days: removed")
        self.assertTrue(new.exists(), "a recent copy stays")
        self.assertGreaterEqual(report["removed"]["removed_copies"], 1)

    def test_the_ui_file_list_never_takes_the_api_cases(self):
        """Build's test picker (commands.test_cases) lists */*.json of the tests folder: the API cases are deeper."""
        self.put_case()
        with in_project("team-w"):
            self.assertEqual([t for t in self.p.commands.test_cases() if t["file"].name == "List_orders.json"], [])

    def test_the_test_cases_screen_lists_api_cases_with_a_type_filter_and_escapes_its_text(self):
        source = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "testcases.js").read_text(encoding="utf-8")
        for needle in ('KINDS = { all: "All types", ui: "UI", api: "API" }', "data-kind", 'label: "Application"',
                       "esc(t.name)", "data-gen-api"):
            self.assertIn(needle, source)

    # ---------------- the upgrade ----------------

    def old_install(self, folder):
        folder = Path(folder)
        helpers.write(folder / "configs" / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/",
                                                         "allowed_domains": ["api.shop.example.com"]})
        helpers.write(folder / "configs" / "twin.json", {"app": "twin", "start_url": "https://twin.example.com/",
                                                         "allowed_domains": ["api.twin.example.com", "shared.example.com"]})
        helpers.write(folder / "configs" / "twin2.json", {"app": "twin2", "start_url": "https://twin2.example.com/",
                                                          "allowed_domains": ["shared.example.com"]})
        helpers.write(folder / "environments.json", {})
        helpers.write(folder / "env_shop.json", {"baseUrl": "https://api.shop.example.com/v1"})
        helpers.write(folder / "env_none.json", {"baseUrl": "https://elsewhere.example.com/"})
        helpers.write(folder / "env_shared.json", {"baseUrl": "https://shared.example.com/"})
        helpers.write(folder / "input" / "openapi" / "shop.json", OPENAPI)
        helpers.write(folder / "elsewhere" / "wander.json", OPENAPI)
        helpers.write(folder / "api_test_config.json", {"defaults": {"timeout_s": 9}, "projects": {
            "shop_api": {"openapi": "input/openapi/shop.json", "requirements": ["input/reqs/shop.docx"], "environment": "env_shop.json",
                         "cases_dir": "cases/shop", "allow_writes": False,
                         "read_only_requests": ["POST /auth/login"],
                         "requirements_model": {"context_sections": ["business rules"], "_about": "x"}},
            "lost": {"openapi": "x.json", "environment": "env_none.json"},
            "twin_api": {"openapi": "y.json", "environment": "env_shared.json"},
            "bare": {"openapi": "z.json"},
            "wander": {"openapi": "elsewhere/wander.json", "environment": "env_shop.json", "cases_dir": "cases/wander"},
            "keyed": {"openapi": "input/k.json", "environment": "env_keyed.json"}}})
        helpers.write(folder / "env_keyed.json", {"baseUrl": "https://api.shop.example.com/v1?key=abc"})

    def test_an_old_api_project_moves_into_its_matching_application_and_the_rest_is_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.old_install(tmp)
            tmp = Path(tmp)
            report = carry.run(tmp / "api_test_config.json", [tmp / "configs"], tmp / "environments.json")
            self.assertEqual([(m["project"], m["app"], m["env"]) for m in report["moved"]], [("shop_api", "shop", "default")])
            self.assertEqual(report["moved"][0]["not_carried"], ["cases_dir"], "allow_writes and read_only_requests are carried now")
            reasons = {u["project"]: u["why"] for u in report["unmatched"]}
            self.assertEqual(set(reasons), {"lost", "twin_api", "bare", "wander", "keyed"}, "nothing guessed")
            self.assertIn("must be inside the project's input folder", reasons["wander"], "a path outside: not moved")
            self.assertIn("query string", reasons["keyed"])
            self.assertIn("not the host of any application", reasons["lost"])
            self.assertIn("shared by applications twin, twin2", reasons["twin_api"])
            self.assertIn("no base URL", reasons["bare"])
            api = read_json(tmp / "configs" / "shop.json")["api"]
            self.assertEqual(Path(api["openapi"]), (tmp / "input" / "openapi" / "shop.json").resolve())
            self.assertEqual([Path(p).name for p in api["requirements"]], ["shop.docx"])
            self.assertEqual(read_json(tmp / "environments.json")["shop"], [{"name": "default",
                                                                             "api_url": "https://api.shop.example.com/v1",
                                                                             "api_writes": False}])
            self.assertEqual(read_json(tmp / "configs" / "shop.json")["api"]["read_only_requests"], ["POST /auth/login"])
            self.assertEqual(api["requirements_model"], {"context_sections": ["business rules"]},
                             "NEW-290: the old project's model settings move with it (notes left behind)")
            self.assertNotIn("requirements_model", read_json(tmp / "configs" / "twin.json").get("api", {}),
                             "another application is untouched")
            left = read_json(tmp / "api_test_config.json")
            self.assertEqual(sorted(left["projects"]), ["bare", "keyed", "lost", "twin_api", "wander"])
            self.assertEqual(left["defaults"], {"timeout_s": 9}, "the installation's defaults stay")
            self.assertEqual(len(list(tmp.glob("api_test_config.*.before-api-projects.json"))), 1)
            self.assertNotIn("api", read_json(tmp / "configs" / "twin.json"))
            text = carry.note(report)
            self.assertIn("API project lost not moved", text)
            self.assertIn(str((tmp / "cases" / "shop").resolve()), text, "where the old cases are")
            snapshot = {f: f.read_bytes() for f in tmp.rglob("*.json")}
            self.assertEqual(carry.run(tmp / "api_test_config.json", [tmp / "configs"], tmp / "environments.json")["moved"],
                             [], "a second run moves nothing")
            self.assertEqual({f: f.read_bytes() for f in tmp.rglob("*.json")}, snapshot, "and changes no file")

    def test_the_api_address_move_lands_in_the_workspaces_own_project_file_new_78(self):
        """After the per-project copy the move writes the project's file (named by its workspace), never the old shared one."""
        with tempfile.TemporaryDirectory() as tmp:
            self.old_install(tmp)
            tmp = Path(tmp)
            files = []

            def target(workspace):
                files.append(Path(workspace))
                return tmp / "environments.team-x.json"
            carry.run(tmp / "api_test_config.json", [(tmp / "configs", tmp)], target)
            moved = read_json(tmp / "environments.team-x.json")["shop"][0]
            self.assertEqual(moved["api_url"], "https://api.shop.example.com/v1")
            self.assertEqual(read_json(tmp / "environments.json"), {}, "the old shared file is not written")
            self.assertTrue(files and all(f == tmp for f in files))

    def test_no_api_projects_means_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.old_install(tmp)
            tmp = Path(tmp)
            config = tmp / "api_test_config.json"
            helpers.write(config, {"defaults": {"timeout_s": 9}, "projects": {}})
            before = config.read_bytes()
            self.assertEqual(carry.run(config, [tmp / "configs"], tmp / "environments.json"), {"moved": [], "unmatched": []})
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(list(tmp.glob("*.before-api-projects.json")), [])

    def test_the_state_upgrade_runs_the_step_once_and_reports_what_it_says(self):
        self.assertEqual(state_version.STATE_VERSION, 3)
        self.assertEqual([m[1] for m in state_version.MIGRATIONS], ["api_projects_into_applications",
                                                                   "api_targets_default_removed"])
        with tempfile.TemporaryDirectory() as data:
            helpers.write(Path(data) / state_version.FILE, {"version": 1})
            done = state_version.apply(data, migrations=[(2, "api_projects", lambda d: "one API project not moved")])
            self.assertEqual(done, ["api_projects: one API project not moved"])
            self.assertEqual(state_version.apply(data, migrations=[(2, "api_projects", lambda d: "again")]), [])

    def test_the_upgrade_removes_the_old_targets_default_and_keeps_every_other_setting(self):      # NEW-267
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "api_test_config.json"
            helpers.write(config, {"_about": "x", "defaults": {
                "targets": ["robot", "pytest", "playwright", "playwright-ts"], "_targets": "every language",
                "timeout_s": 9, "_timeout_s": "seconds", "requirements_model": {"fix_rounds": 2}},
                "projects": {"left": {"targets": ["pytest"]}}})
            self.assertEqual(carry.drop_project_only_defaults(config), ["targets"])
            left = read_json(config)
            self.assertEqual(left["defaults"], {"timeout_s": 9, "_timeout_s": "seconds",
                                                "requirements_model": {"fix_rounds": 2}})
            self.assertEqual(left["projects"], {"left": {"targets": ["pytest"]}}, "only the defaults are touched")
            self.assertEqual(left["_about"], "x")
            self.assertEqual(len(list(Path(tmp).glob("api_test_config.*.before-project-only.json"))), 1, "a copy kept")
            before = config.read_bytes()
            self.assertEqual(carry.drop_project_only_defaults(config), [], "a second run finds nothing")
            self.assertEqual(config.read_bytes(), before)
            # the state migration names it once, and says nothing when there was nothing to do
            helpers.write(config, {"defaults": {"targets": ["pytest"], "timeout_s": 9}})
            with mock.patch.object(carry, "_config_file", lambda: config):
                self.assertIn("targets default removed", carry.migrate_defaults(tmp))
                self.assertEqual(carry.migrate_defaults(tmp), "")
            self.assertEqual(read_json(config)["defaults"], {"timeout_s": 9})

    def test_the_upgrade_leaves_a_missing_or_odd_file_alone(self):      # NEW-267
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(carry.drop_project_only_defaults(Path(tmp) / "none.json"), [])
            odd = Path(tmp) / "odd.json"
            helpers.write(odd, {"defaults": ["targets"]})
            before = odd.read_bytes()
            self.assertEqual(carry.drop_project_only_defaults(odd), [])
            self.assertEqual(odd.read_bytes(), before)

    def test_migrate_reads_only_the_named_projects_workspace_folders(self):      # NEW-221
        from unittest import mock
        with tempfile.TemporaryDirectory() as data:
            for pid in ("early", "later", "third"):
                (Path(data) / "workspaces" / pid / "crawl_configs").mkdir(parents=True)
            (Path(data) / "workspaces" / "notes").mkdir()          # no crawl_configs: never listed
            seen = []
            with mock.patch.object(carry, "run", lambda config, folders, env_file, backup_dir=None:
                                   seen.append(sorted(w.name for _, w in folders[1:])) or {"moved": [], "unmatched": []}):
                carry.migrate(data, projects={"early", "third"})
                carry.migrate(data)
            self.assertEqual(seen, [["early", "third"], ["early", "later", "third"]])


if __name__ == "__main__":
    unittest.main()
