"""
Environments beyond an address (GAP-22): each environment of an application has its own credentials (a secrets
file per environment), its own test data overrides and an optional approval before runs on it; Environments as they were keep working.

Run (agent/intelligence/tests):
    python -m unittest test_environments -v
"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

import helpers
from qeip.apps import Apps
from qeip.auth import PROJECT
from qeip.config import read_json
from qeip.environments import Environments
from qeip.jobs import JobRunner
from qeip.store import Store
from test_identity import Server

ENVS = [{"name": "default"},
        {"name": "qa", "start_url": "https://qa.example.test/", "data": {"user role": "tester"}},
        {"name": "stage", "start_url": "https://stage.example.test/", "approval": True}]


class _Store:
    def audit(self, *a, **k):
        pass


class EnvironmentDataTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.apps = Apps(self.paths)
        self.apps.save_environments("demo", ENVS)
        self.gates = Environments(self.paths, _Store(), self.apps)

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_environments_without_the_new_values_are_stored_as_before(self):
        self.apps.save_environments("demo", [{"name": "default"}, {"name": "qa", "start_url": "https://qa.example.test/"}])
        stored = read_json(self.apps.env_file_for("demo"))["demo"]
        self.assertEqual(stored, [{"name": "default"}, {"name": "qa", "start_url": "https://qa.example.test/",
                                                        "allowed_domains": [], "notes": ""}])
        self.assertEqual(self.apps.environment_config("demo", "default"), self.apps.config_path("demo"))
        self.assertEqual(self.gates.run_variables("run", "demo", "qa"), {}, "nothing new for an environment as before")

    def test_an_environment_crawls_with_its_own_credentials_and_never_shows_them(self):
        changed = self.apps.save_env_credentials("demo", "qa", {"buyer.email": "qa-buyer@example.test"})
        self.assertEqual(changed, ["buyer.email"])
        view = self.apps.env_credentials("demo", "qa")
        self.assertEqual((view["keys"], view["own"]), (["buyer.email"], True))
        self.assertNotIn("qa-buyer", json.dumps(view))
        own = self.apps.env_credentials_file("demo", "qa")
        self.assertTrue(own.name.endswith(".secrets.json") and own.parent == self.paths.envs)
        derived = self.apps.environment_config("demo", "qa")
        cfg = read_json(derived)
        self.assertEqual(Path(cfg["credentials_file"]), own.resolve(), "qa's sign-ins read qa's credentials")
        self.assertNotIn("qa-buyer", derived.read_text(encoding="utf-8"), "only the path is in the derived config")
        # the default environment with credentials of its own gets a derived config too; without, its own file
        self.apps.save_env_credentials("demo", "default", {"buyer.email": "d@example.test"})
        self.assertNotEqual(self.apps.environment_config("demo", "default"), self.apps.config_path("demo"))
        self.apps.save_env_credentials("demo", "default", {"buyer.email": None})
        self.assertFalse(self.apps.env_credentials_file("demo", "default").exists(), "the last name removed")
        self.assertEqual(self.apps.environment_config("demo", "default"), self.apps.config_path("demo"))
        with self.assertRaises(ValueError):
            self.apps.env_credentials("demo", "nowhere")

    def test_an_environment_on_another_site_moves_every_address_of_the_first_one(self):
        # SEC-86: no login page, page or journey step keeps the first environment's site.
        raw = read_json(self.apps.config_path("demo"))
        raw["identities"]["buyer"]["login_url"] = "https://demo.example.com/sign-in?next=/"
        raw["pages"] = [{"name": "cart", "url": "HTTPS://Demo.Example.com/cart"},
                        {"name": "help", "url": "https://help.example.org/demo.example.com/"}]
        raw["journeys"] = [{"name": "buy", "steps": [{"type": "goto", "url": "http://demo.example.com"},
                                                     {"crawl": "cart"}]}]
        raw["//pages"] = "see https://demo.example.com/cart"
        self.apps.config_path("demo").write_text(json.dumps(raw), encoding="utf-8")
        cfg = read_json(self.apps.environment_config("demo", "qa"))
        self.assertEqual(cfg["identities"]["buyer"]["login_url"], "https://qa.example.test/sign-in?next=/")
        self.assertEqual(cfg["pages"][0]["url"], "https://qa.example.test/cart")
        self.assertEqual(cfg["pages"][1]["url"], "https://help.example.org/demo.example.com/", "another site stays")
        self.assertEqual(cfg["journeys"][0]["steps"][0]["url"], "https://qa.example.test")
        self.assertEqual(cfg["//pages"], "see https://demo.example.com/cart", "notes are kept as written")
        self.assertEqual(cfg["_environment"], "qa", "its own session files (internal: not a form setting)")
        self.assertEqual(read_json(self.apps.config_path("demo"))["pages"][0]["url"], "HTTPS://Demo.Example.com/cart",
                         "the app's own file is not changed")

    def test_a_run_on_an_environment_gets_its_data_and_credentials(self):
        self.apps.save_env_credentials("demo", "qa", {"buyer.email": "qa-buyer@example.test"})
        self.assertEqual(self.gates.run_variables("run", "demo", "qa"),
                         {"QE_DATA_USER_ROLE": "tester", "QE_SECRET_BUYER_EMAIL": "qa-buyer@example.test"})
        self.assertEqual(self.gates.run_variables("suite", "demo", "qa")["QE_DATA_USER_ROLE"], "tester")
        self.assertEqual(self.gates.run_variables("crawl", "demo", "qa"), {}, "a crawl reads its config instead")
        self.assertEqual(self.gates.run_variables("run", "demo", "stage"), {})
        # through the job runner: the process gets them; the job's record keeps no secret value
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "db.sqlite")
            runner = JobRunner(store, Path(tmp) / "logs")
            runner.environment_hook = self.gates.run_variables
            try:
                code = "import os; print('role=' + os.environ.get('QE_DATA_USER_ROLE', '-'), " \
                       "'has_secret=' + str(bool(os.environ.get('QE_SECRET_BUYER_EMAIL'))))"
                job = runner.submit("run", [sys.executable, "-c", code], cwd=tmp, app="demo", env_name="qa")
                end = time.time() + 20
                while time.time() < end and store.get_job(job)["status"] not in ("DONE", "FAILED"):
                    time.sleep(0.1)
                self.assertIn("role=tester has_secret=True", runner.tail(job))
                self.assertNotIn("qa-buyer", json.dumps(store.get_job(job)), "masked in the job's record")
                other = runner.submit("check", [sys.executable, "-c", code], cwd=tmp, app="demo", env_name="qa")
                end = time.time() + 20
                while time.time() < end and store.get_job(other)["status"] not in ("DONE", "FAILED"):
                    time.sleep(0.1)
                self.assertIn("role=- has_secret=False", runner.tail(other), "only runs, suite runs and builds")
            finally:
                runner.stop()
                store.close()


class _Projects:
    """Stands in for the projects list: which project has which application."""
    def __init__(self, has):
        self.has = has

    def list(self, archived=False):
        return [{"id": pid} for pid in self.has]

    def apps_of(self, pid):
        return set(self.has[pid])

    def legacy_owner(self, app):
        return next((pid for pid, names in self.has.items() if app in names), "default")


class PerProjectEnvironmentTests(unittest.TestCase):
    """NEW-78: environment settings are kept per project and application, not by the application's name alone."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.has = {"team-a": ["demo"], "team-b": ["demo"], "team-c": ["other"]}
        helpers.write(self.paths.config / "environments.json",
                      {"demo": [{"name": "default"}, {"name": "stage", "start_url": "https://stage.example.test/",
                                                      "approval": True, "api_url": "https://api.example.test/"}]})
        self.apps = self.start()

    def start(self):
        apps = Apps(self.paths)
        apps.projects = _Projects(self.has)
        return apps

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def names(self, apps, project):
        mark = PROJECT.set(project)
        try:
            return {e["name"]: e for e in apps.environments("demo")}
        finally:
            PROJECT.reset(mark)

    def save(self, apps, project, items):
        mark = PROJECT.set(project)
        try:
            apps.save_environments("demo", items)
        finally:
            PROJECT.reset(mark)

    def test_nothing_is_copied_and_no_marker_written_until_the_projects_are_known_new_78(self):
        bare = Apps(self.paths)                                  # projects not wired yet
        bare.env_file_for("demo")
        self.assertFalse((self.paths.config / Apps.CARRIED_FILE).exists())
        bare.projects = _Projects(self.has)
        bare.env_file_for("demo")
        self.assertTrue((self.paths.config / Apps.CARRIED_FILE).exists())
        self.assertTrue((self.paths.config / "environments.team-b.json").exists(), "then copied to every project with it")

    def test_the_first_start_copies_an_applications_rows_to_every_project_that_has_it(self):
        for project in ("team-a", "team-b"):
            self.assertTrue(self.names(self.apps, project)["stage"]["approval"], project)
        self.assertFalse((self.paths.config / "environments.team-c.json").exists(), "a project without it gets none")

    def test_after_the_copy_each_projects_rows_are_its_own(self):
        self.names(self.apps, "team-a")
        self.save(self.apps, "team-a", [{"name": "default"}, {"name": "stage", "start_url": "https://a.example.test/"}])
        a, b = self.names(self.apps, "team-a")["stage"], self.names(self.apps, "team-b")["stage"]
        self.assertEqual((a["start_url"], a.get("approval")), ("https://a.example.test/", None))
        self.assertEqual((b["start_url"], b.get("approval")), ("https://stage.example.test/", True),
                         "Team B's address and approval flag did not move")

    def test_a_second_start_does_not_copy_again(self):
        self.save(self.apps, "team-a", [{"name": "default"}])
        helpers.write(self.paths.config / "environments.json", {"demo": [{"name": "default"}, {"name": "late",
                                                                         "start_url": "https://late.example.test/"}]})
        again = self.start()
        self.assertEqual(sorted(self.names(again, "team-a")), ["default"], "Team A's own change stays")
        self.assertEqual(sorted(self.names(again, "team-b")), ["default", "stage"], "nothing new is copied")

    def test_approval_rules_follow_the_projects_own_rows(self):
        self.save(self.apps, "team-b", [{"name": "default"}, {"name": "stage", "start_url": "https://stage.example.test/"}])
        gates = Environments(self.paths, _Store(), self.apps)
        ask = lambda project: (PROJECT.set(project), gates.needs_approval("run", {"app": "demo", "env": "stage"}))
        for project, wanted in (("team-a", True), ("team-b", False)):
            mark, got = ask(project)
            PROJECT.reset(mark)
            self.assertEqual(got, wanted, project)

    def test_no_project_chosen_reads_the_owners_rows(self):
        """Sign-in off or an API call naming no project: the project that owns the application, never another's."""
        self.save(self.apps, "team-b", [{"name": "default"}])
        self.assertIsNone(PROJECT.get())
        self.assertIn("stage", {e["name"] for e in self.apps.environments("demo")}, "team-a owns demo first")
        self.has = {"team-b": ["demo"], "team-a": ["demo"]}
        self.apps.projects = _Projects(self.has)
        self.assertEqual(list(self.apps.environments("demo")[0:1])[0]["name"], "default")
        self.assertNotIn("stage", {e["name"] for e in self.apps.environments("demo")}, "now team-b owns it")


def make_role(test, name, permissions):
    """A custom role made by the administrator (its id is its name as a slug)."""
    status, body, _ = test.call("/api/roles", "POST", {"name": name, "permissions": permissions}, cookie=test.admin)
    test.assertEqual(status, 200, body)
    return name.lower().replace(" ", "_")


class ApprovalTests(Server):
    """Over the real server, with sign-in on: tess (test engineer) runs, pam (project admin) approves."""

    def setUp(self):
        super().setUp()
        self.p.apps.save_environments("demo", ENVS)
        self.started = []

        def fake_submit(kind, req, actor="local"):
            from qeip.auth import ACTOR
            self.started.append((kind, req.get("env"), actor if actor != "local" else ACTOR.get()))
            return [self.p.store.create_job(kind, app=req.get("app"), env=req.get("env"), title="t", command="c",
                                            params={})]
        self.p._submit = fake_submit
        self.p._submit_suite_run = lambda req, actor="local": fake_submit("suite", req, actor)[0]
        for name, role in (("tess", "test_engineer"), ("pam", "project_admin")):
            self.add_user(name, role)
        self.tess, self.pam = self.chosen_password("tess"), self.chosen_password("pam")

    def run_on(self, env, who, path="/api/run", body=None):
        return self.call(path, "POST", body or {"app": "demo", "env": env, "tests": "all"}, cookie=who)

    def test_a_run_on_an_environment_that_needs_approval_waits_for_someone_allowed(self):
        status, body, _ = self.run_on("stage", self.tess)
        self.assertEqual(status, 202, body)
        self.assertEqual(self.started, [], "nothing runs before the approval")
        aid = body["approval"]
        self.assertIn("need approval", body["message"])
        self.assertEqual(self.call(f"/api/approvals/{aid}/approve", "POST", {}, cookie=self.tess)[0], 403,
                         "a test engineer may not approve")
        self.assertEqual(self.call("/api/approvals?status=waiting", cookie=self.tess)[0], 403,
                         "NEW-167: the list is the administrators': a test engineer does not see it")
        waiting = self.call("/api/approvals?status=waiting", cookie=self.pam)[1]["approvals"]
        self.assertEqual([(a["id"], a["asked_by"], a["env"]) for a in waiting], [(aid, "tess", "stage")])
        status, body, _ = self.call(f"/api/approvals/{aid}/approve", "POST", {}, cookie=self.pam)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.started, [("run", "stage", "tess")], "it starts as the person who asked")
        self.assertEqual(self.call(f"/api/approvals/{aid}/approve", "POST", {}, cookie=self.pam)[0], 404, "once")
        # one's own request: someone else decides; a refusal runs nothing
        status, body, _ = self.run_on("stage", self.pam)
        own = body["approval"]
        self.assertEqual(self.call(f"/api/approvals/{own}/approve", "POST", {}, cookie=self.pam)[0], 403)
        status, body, _ = self.call(f"/api/approvals/{own}/refuse", "POST", {}, cookie=self.admin)
        self.assertEqual((status, body["status"]), (200, "refused"))
        self.assertEqual(len(self.started), 1)
        # a suite run on it waits too; one on qa (no approval) runs at once
        status, body, _ = self.run_on("stage", self.tess, "/api/suite-runs", {"framework": "f", "app": "demo",
                                                                            "env": "stage", "suites": ["."]})
        self.assertEqual(status, 202, body)
        self.assertEqual(self.run_on("qa", self.tess)[0], 200)
        self.assertEqual(self.started[-1][:2], ("run", "qa"))
        actions = [r["action"] for r in self.p.store.rows("audit") if r["action"].startswith("run_")]
        self.assertEqual(sorted(set(actions)), ["run_approval_asked", "run_approved", "run_refused"])

    def test_environment_credentials_are_for_those_who_see_sign_in_identities(self):
        path = "/api/apps/demo/environments/qa/credentials"
        status, body, _ = self.call(path, "PUT", {"values": {"buyer.email": "qa-buyer@example.test"}}, cookie=self.pam)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["keys"], ["buyer.email"])
        self.assertEqual(self.call(path, cookie=self.tess)[0], 403, "a test engineer does not see sign-in identities")
        text = json.dumps(self.call(path, cookie=self.pam)[1]) + json.dumps(self.p.store.rows("audit"))
        self.assertNotIn("qa-buyer", text, "names only, in the answer and the audit")
        self.assertEqual(self.call("/api/apps/demo/environments/nowhere/credentials", cookie=self.pam)[0], 404)


    def test_a_kept_request_shows_no_secret_or_server_path_to_a_role_without_job_logs(self):
        """NEW-39: /api/approvals for an approver whose role holds no job logs, and for a token of such a role."""
        import urllib.request
        body = {"app": "demo", "env": "stage", "tests": "all", "password": "hunter2-secret",
                "options": {"api_key": "key-4242"}, "results_dir": "C:/internal/out", "note": "keep"}
        self.assertEqual(self.run_on("stage", self.tess, body=body)[0], 202)
        eve = "eve"
        role = make_role(self, "Approver", ["exec.view", "exec.approve"])
        self.add_user(eve, role)
        eve = self.chosen_password(eve)
        raw = self.call("/api/approvals", cookie=eve)[1]
        text = json.dumps(raw)
        for word in ("hunter2-secret", "key-4242", "internal/out"):
            self.assertNotIn(word, text, "an approver whose role holds no job logs")
        self.assertEqual(raw["approvals"][0]["request"]["note"], "keep")
        made = self.call("/api/access-tokens", "POST", {"name": "view", "project": "default",
                                                        "permissions": ["exec.view", "exec.approve"]}, cookie=eve)
        self.assertIn(made[0], (200, 201), made)
        token = made[1]["token"]
        req = urllib.request.Request(self.base + "/api/approvals", headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8")
        for word in ("hunter2-secret", "key-4242", "internal/out"):
            self.assertNotIn(word, text, "a token of that role")
        # a role that holds the technical logs keeps seeing the request as kept
        seen = json.dumps(self.call("/api/approvals", cookie=self.pam)[1])
        self.assertIn("internal/out", seen)

    def test_a_kept_request_keeps_references_and_url_paths_and_hides_only_server_paths(self):
        """NEW-39: a ${secret:..} reference and a URL path stay; a literal secret, a drive path, a UNC path go."""
        body = {"app": "demo", "env": "stage", "tests": "all", "password": "${secret:buyer}",
                "token": "${env:BUYER_TOKEN}", "api_key": "literal-key-77", "page": "/login",
                "base": "https://shop.example.test/cart", "win": "D:\\builds\\out",
                "unc": "\\\\fileserver\\share\\out", "note": "keep"}
        self.assertEqual(self.run_on("stage", self.tess, body=body)[0], 202)
        eve = "eve2"
        role = make_role(self, "Approver two", ["exec.view", "exec.approve"])
        self.add_user(eve, role)
        eve = self.chosen_password(eve)
        kept = self.call("/api/approvals", cookie=eve)[1]["approvals"][0]["request"]
        self.assertEqual(kept["password"], "${secret:buyer}")
        self.assertEqual(kept["token"], "${env:BUYER_TOKEN}")
        self.assertNotEqual(kept["api_key"], "literal-key-77")
        self.assertEqual(kept["page"], "/login")
        self.assertEqual(kept["base"], "https://shop.example.test/cart")
        self.assertEqual(kept["win"], "(server path left out)")
        self.assertEqual(kept["unc"], "(server path left out)")
        self.assertEqual(kept["note"], "keep")


class ApprovalsAreTheAdministratorsTests(Server):
    """NEW-167: Approvals is hidden from users through roles. Only the administrators' role holds the permission that
    shows it; a test lead and a tester have no way in (menu, direct route, direct API), and "Runs need approval" on an
    environment is shown to and set by the administrators only. An administrator still sees and decides."""

    def setUp(self):
        super().setUp()
        self.p.apps.save_environments("demo", ENVS)
        for name, role in (("tess", "test_engineer"), ("pam", "project_admin"), ("vic", "viewer"), ("exe", "executor")):
            self.add_user(name, role)
        self.who = {n: self.chosen_password(n) for n in ("tess", "pam", "vic", "exe")}
        self.aid = "a1"
        (self.paths.data / "environment_runs.json").write_text(json.dumps({"approvals": [
            {"id": self.aid, "project": "default", "kind": "run", "app": "demo", "env": "stage", "status": "waiting",
             "request": {"app": "demo", "env": "stage", "tests": "all"}, "asked_by": "tess", "asked_at": 1}],
            "results": []}), encoding="utf-8")

    def test_no_built_in_role_but_the_administrators_holds_the_permission(self):
        from qeip import permissions
        holders = [r for r, d in permissions.BUILTIN_ROLES.items() if "exec.approve" in d["permissions"]]
        self.assertEqual(holders, ["project_admin"])
        self.assertEqual(permissions.rule_for("GET", "/api/approvals"), "exec.approve")
        self.assertEqual(permissions.rule_for("POST", "/api/approvals/{aid}/approve"), "exec.approve")

    def test_a_tester_a_test_lead_and_a_viewer_get_403_from_the_api_and_an_administrator_works(self):
        for who in ("tess", "vic", "exe"):
            cookie = self.who[who]
            self.assertEqual(self.call("/api/approvals", cookie=cookie)[0], 403, who)
            for decision in ("approve", "refuse"):
                self.assertEqual(self.call(f"/api/approvals/{self.aid}/{decision}", "POST", {}, cookie=cookie)[0], 403, (who, decision))
        status, body, _ = self.call("/api/approvals", cookie=self.who["pam"])
        self.assertEqual((status, [a["id"] for a in body["approvals"]]), (200, [self.aid]))

    def test_the_menu_and_the_route_are_the_administrators_only(self):
        nav = (helpers.PLATFORM / "ui" / "js" / "nav.js").read_text(encoding="utf-8")
        self.assertIn('{ id: "approvals", name: "Approvals", pri: "P1", built: true, perm: "exec.approve" }', nav)

    def test_runs_need_approval_is_not_shown_to_or_settable_by_anyone_else(self):
        read = lambda who: self.call("/api/apps/demo/environments", cookie=self.who[who])[1]
        tess_sees = read("tess")
        self.assertNotIn("approval", [f["key"] for f in tess_sees["fields"]])
        self.assertFalse(any("approval" in e for e in tess_sees["environments"]))
        admin_sees = read("pam")
        self.assertIn("approval", [f["key"] for f in admin_sees["fields"]])
        self.assertTrue([e for e in admin_sees["environments"] if e["name"] == "stage"][0]["approval"])
        # the project admin's role holds project.manage: another role that may save environments is a test of its own
        role = make_role(self, "Environment keeper", ["disc.view", "project.manage"])
        self.add_user("ken", role)
        ken = self.chosen_password("ken")
        envs = [dict(e) for e in self.call("/api/apps/demo/environments", cookie=ken)[1]["environments"]]
        # setting it where it is not set, and clearing it where it is set, are refused
        for name, value in (("qa", True), ("stage", False)):
            changed = [dict(e, approval=value) if e["name"] == name else e for e in envs]
            status, body, _ = self.call("/api/apps/demo/environments", "PUT", {"environments": changed}, cookie=ken)
            self.assertEqual(status, 403, (name, body))
        marks = {e["name"]: bool(e.get("approval")) for e in self.p.apps.environments("demo")}
        self.assertEqual(marks, {"default": False, "qa": False, "stage": True}, "nothing changed")
        # a save that does not carry the mark keeps every environment's mark as it was (the form does not carry it)
        envs[0]["notes"] = "kept by ken"
        status, body, _ = self.call("/api/apps/demo/environments", "PUT", {"environments": envs}, cookie=ken)
        self.assertEqual(status, 200, body)
        self.assertTrue({e["name"]: e for e in self.p.apps.environments("demo")}["stage"].get("approval"))
        # an administrator sets and clears it
        pam = self.who["pam"]
        changed = [dict(e, approval=True) if e["name"] == "qa" else e for e in admin_sees["environments"]]
        self.assertEqual(self.call("/api/apps/demo/environments", "PUT", {"environments": changed}, cookie=pam)[0], 200)
        self.assertTrue({e["name"]: e for e in self.p.apps.environments("demo")}["qa"].get("approval"))

    def test_a_custom_role_given_exec_approve_explicitly_keeps_it(self):
        role = make_role(self, "Approver", ["exec.view", "exec.approve"])
        self.add_user("abe", role)
        abe = self.chosen_password("abe")
        self.assertEqual(self.call("/api/approvals", cookie=abe)[0], 200)
        # a custom role without it does not get it from holding the view permission
        plain = make_role(self, "Reader", ["exec.view"])
        self.add_user("rae", plain)
        self.assertEqual(self.call("/api/approvals", cookie=self.chosen_password("rae"))[0], 403)


class ApprovalNeedsSignInTests(Server):
    """SEC-59, over the real server with sign-in off: the one local person would approve their own runs, so an
    environment that asks for approval needs sign-in."""

    def setUp(self):
        import threading
        from qeip import auth as auth_mod
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self._sleep = auth_mod.time.sleep
        self.p = Platform(self.paths, start_threads=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.assertFalse(self.p.auth.enabled(), "sign-in is off")
        self.started = []

        def fake_submit(kind, req, actor="local"):
            self.started.append((kind, req.get("env")))
            return [self.p.store.create_job(kind, app=req.get("app"), env=req.get("env"), title="t", command="c",
                                            params={})]
        self.p._submit = fake_submit
        self.p._submit_suite_run = lambda req, actor="local": fake_submit("suite", req, actor)[0]

    def test_setting_approval_is_refused_while_sign_in_is_off(self):
        status, body, _ = self.call("/api/apps/demo/environments", "PUT", {"environments": ENVS})
        self.assertEqual(status, 400, body)
        self.assertIn("“Runs need approval” needs sign-in (stage)", body["error"], "names the environment, plainly")
        self.assertFalse(any(e.get("approval") for e in self.p.apps.environments("demo")), "nothing was saved")
        self.assertEqual(self.audit("approval_refused_no_sign_in")[0]["after"], {"environments": ["stage"]})
        without = [{k: v for k, v in e.items() if k != "approval"} for e in ENVS]
        self.assertEqual(self.call("/api/apps/demo/environments", "PUT", {"environments": without})[0], 200)
        # one that asked for approval before sign-in was turned off may be saved as it is
        self.p.apps.save_environments("demo", ENVS)
        self.assertEqual(self.call("/api/apps/demo/environments", "PUT", {"environments": ENVS})[0], 200)

    def test_a_run_on_an_environment_that_asks_for_approval_is_refused_not_approved(self):
        self.p.apps.save_environments("demo", ENVS)          # set while sign-in was on
        for path, body in (("/api/run", {"app": "demo", "env": "stage", "tests": "all"}),
                           ("/api/suite-runs", {"framework": "f", "app": "demo", "env": "stage", "suites": ["."]})):
            status, out, _ = self.call(path, "POST", body)
            self.assertEqual(status, 400, out)
            self.assertIn("approval needs sign-in", out["error"])
        self.assertEqual(self.started, [], "nothing ran")
        self.assertEqual(self.call("/api/approvals?status=waiting")[1]["approvals"], [], "nothing waits either")
        refused = self.audit("run_refused_no_sign_in")
        self.assertEqual(sorted((r["target"], r["after"]["kind"]) for r in refused), [("demo:stage", "run"), ("demo:stage", "suite")])
        self.assertEqual(self.call("/api/run", "POST", {"app": "demo", "env": "qa", "tests": "all"})[0], 200)
        self.assertEqual(self.started, [("run", "qa")], "an environment without approval runs as before")
        # a request left waiting from when sign-in was on is not approved by the local person; it may be refused
        (self.paths.data / "environment_runs.json").write_text(json.dumps({"approvals": [
            {"id": "a1", "project": None, "kind": "run", "app": "demo", "env": "stage", "status": "waiting",
             "request": {"app": "demo", "env": "stage", "tests": "all"}, "asked_by": "tess", "asked_at": 1}],
            "results": []}), encoding="utf-8")
        status, out, _ = self.call("/api/approvals/a1/approve", "POST", {})
        self.assertEqual(status, 403, out)
        self.assertIn("needs sign-in", out["error"])
        self.assertEqual(self.started, [("run", "qa")])
        self.assertEqual(self.call("/api/approvals/a1/refuse", "POST", {})[1]["status"], "refused")


if __name__ == "__main__":
    unittest.main()
