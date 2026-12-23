"""
Projects (projects.py) over the real server: a project's own applications,
frameworks, scenario folder and settings; nothing of another project is seen
or opened (lists, links, jobs); jobs and audit rows carry their project.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
from qeip import auth as auth_mod
from qeip.api import Platform, register_routes
from qeip.auth import PROJECT
from qeip.web import Router, make_server
from test_testcases import with_pipeline_code


def scenario_folder(root, scenario, framework):
    helpers.write(root / "frameworks.json", {"frameworks": {"Web": {"path": str(framework)}}})
    helpers.write(root / "Scenarios" / f"{scenario}.json", {"name": scenario, "description": "", "steps": []})
    (root / "Test Data").mkdir(parents=True, exist_ok=True)
    return root


def framework(root):
    helpers.write(root / "Resources" / "Common.resource", "*** Keywords ***\nOpen It\n    No Operation\n")
    helpers.write(root / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
    return root


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        helpers.write(self.paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        helpers.write(self.paths.tests_dir / "t2" / "test_case.json", {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        self.fw_a, self.fw_b = framework(tmp / "FwA"), framework(tmp / "FwB")
        self.folder_a = scenario_folder(tmp / "ScenA", "Alpha Flow", self.fw_a)
        self.folder_b = scenario_folder(tmp / "ScenB", "Beta Flow", self.fw_b)
        self._sleep = auth_mod.time.sleep
        auth_mod.time.sleep = lambda s: None
        self.p = Platform(self.paths, start_threads=False)
        self.p.app_data.assign("t1", "demo")
        self.p.app_data.assign("t2", "shop")
        self.p.frameworks.add(self.fw_a, "FwA")
        self.p.frameworks.add(self.fw_b, "FwB")
        self.p.settings.save({"scenario.project": str(self.folder_a)})
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        auth_mod.time.sleep = self._sleep
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, cookie=None, project=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "X-Requested-With": "test"} if data else {"X-Requested-With": "test"}
        if cookie:
            headers["Cookie"] = cookie
        if project:
            headers[auth_mod.PROJECT_HEADER] = project
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read()), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()), None

    def sign_in(self, name, password):
        status, body, c = self.call("/api/login", "POST", {"name": name, "password": password})
        self.assertEqual(status, 200, body)
        return c.split(";")[0]

    def team_b(self, admin):
        status, body, _ = self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        self.assertEqual((status, body["apps"], body["frameworks"]), (200, [], []), "a new project starts empty")
        status, body, _ = self.call("/api/projects/team-b", "PUT", {
            "apps": ["shop"], "frameworks": ["FwB"],
            "settings": {"scenario.project": str(self.folder_b), "frameworks.active": "FwB", "alerts.days": 3}}, cookie=admin)
        self.assertEqual(status, 200, body)

    def admin_and_bob(self):
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        self.team_b(admin)
        self.assertEqual(self.call("/api/users", "POST", {"name": "bob", "password": "first pass 1", "project": "team-b",
                                                          "role": "test_engineer"}, cookie=admin)[0], 200)
        bob = self.sign_in("bob", "first pass 1")
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "bobs own pass"},
                                   cookie=bob)[0], 200)
        return admin, bob

    def test_a_project_saved_is_answered_saved_when_its_audit_row_must_wait(self):        # NEW-299
        import unittest.mock
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin, store = c.split(";")[0], self.p.store
        original = store.add_rows

        def refusing(table, rows):
            if table == "audit":
                raise store.q.connection.Error("the database refused the row")
            return original(table, rows)
        with unittest.mock.patch.object(store, "add_rows", refusing):
            status, body, _ = self.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)
        self.assertEqual((status, body.get("id")), (200, "team-b"), "the change was saved: never answered as failed")
        store.audit("config_saved", "next")
        created = store.rows("audit", {"action": "project_created"}, order="id", limit=5)
        self.assertEqual([(r["target"], r["actor"]) for r in created], [("team-b", "ann")], "its audit row, not lost")

    def test_project_configuration_is_checked(self):
        _, _, c = self.call("/api/users", "POST", {"name": "ann", "password": "a long secret 1"})
        admin = c.split(";")[0]
        self.team_b(admin)
        bad = {"apps": ["nope"], "settings": {"server.port": 1, "scenario.project": str(self.fw_a), "frameworks.active": "FwA"}}
        status, body, _ = self.call("/api/projects/team-b", "PUT", bad, cookie=admin)
        self.assertEqual(status, 400)
        self.assertEqual(set(body["detail"]), {"apps", "settings.server.port", "settings.scenario.project",
                                               "settings.frameworks.active"})
        got = self.call("/api/projects/team-b", cookie=admin)[1]
        self.assertTrue(got["options"]["scenario_folder_ok"])
        self.assertIn("shop", got["options"]["apps"])
        self.assertEqual(next(f for f in got["options"]["fields"] if f["key"] == "alerts.days")["platform"], 7,
                         "the platform's value beside the project's")
        self.assertEqual(self.call("/api/projects/default", "PUT", {"archived": True}, cookie=admin)[0], 400,
                         "the Default project stays")
        fws = self.call("/api/frameworks?all=1", cookie=admin)[1]["frameworks"]
        self.assertEqual(next(f for f in fws if f["name"] == "FwB")["projects"], ["Default", "Team B"])

    def test_nothing_of_another_project(self):
        admin, bob = self.admin_and_bob()
        ctx = self.call("/api/context?app=demo", cookie=bob)[1]
        self.assertEqual(([a["app"] for a in ctx["apps"]], ctx["app"]), (["shop"], "shop"),
                         "the project's applications; another project's falls back to the project's")
        self.assertEqual(self.call("/api/appmap/demo", cookie=bob)[0], 403)
        self.assertEqual(self.call("/api/testcases/t1", cookie=bob)[0], 403)
        self.assertNotIn(self.call("/api/testcases/t2", cookie=bob)[0], (401, 403))
        names = [t["name"] for t in self.call("/api/testcases", cookie=bob)[1]["tests"]]
        self.assertEqual(names, ["t2"], "a list with no application: the project's tests only")
        self.assertEqual(sorted(t["name"] for t in self.call("/api/testcases", cookie=admin)[1]["tests"]),
                         ["single", "t1"], "Default: the applications no other project has (SEC-51: not Team B's "
                                           "shop), and the tests of no application")
        self.assertEqual([f["name"] for f in self.call("/api/frameworks", cookie=bob)[1]["frameworks"]], ["FwB"])
        self.assertEqual(self.call("/api/frameworks/FwA/suites", cookie=bob)[0], 403)

        job = self.p.store.create_job("crawl", app="demo")        # no project: Default's
        self.assertEqual(self.call(f"/api/jobs/{job}", cookie=bob)[0], 403)
        self.assertEqual(self.call(f"/api/triage?source=job:{job}", cookie=bob)[0], 403,
                         "triage of another project's run")
        self.assertEqual(self.call("/api/reports/release-demo-default-20260101-000000.html", cookie=bob)[0], 403,
                         "another project's release report")
        self.assertNotIn("repo", self.call("/api/health", cookie=bob)[1], "no install path")
        refusals = self.p.store.rows("audit", {"action": "request_refused"})
        self.assertTrue(any(r["actor"] == "bob" and "/api/triage" in r["target"] for r in refusals),
                        "a refusal inside a handler is audited too")
        status, body, _ = self.call("/api/audit/verify", cookie=admin)
        self.assertEqual((status, body["ok"]), (200, True))
        self.assertEqual(self.call("/api/audit/verify", cookie=bob)[0], 403, "platform administrators only")
        self.assertTrue(any(r["actor"] == "bob" and "/api/appmap" in r["target"] for r in refusals),
                        "a refused request is in the audit, with who asked")
        self.assertNotIn(job, [j["id"] for j in self.call("/api/jobs", cookie=bob)[1]])
        self.assertIn(job, [j["id"] for j in self.call("/api/jobs", cookie=admin)[1]])

        self.assertEqual(self.call("/api/alerts/ack", "POST", {"ids": ["x"]}, cookie=bob)[0], 200)
        row = self.p.store.rows("audit", {"action": "alerts_acknowledged"})[0]
        self.assertEqual((row["actor"], row["project"]), ("bob", "team-b"), "the audit names the project")

        for route in ("/api/crawl", "/api/build", "/api/run", "/api/scans", "/api/record"):
            status, body, _ = self.call(route, "POST", {"app": "demo"}, cookie=bob)
            self.assertEqual((status, body.get("detail")), (403, {"project": "other"}),
                             f"{route}: another project's application named in the body")
        self.assertEqual(self.call("/api/build", "POST", {"app": "shop", "tests": ["t1"]}, cookie=bob)[0], 403,
                         "another project's test named in the body")

        helpers.write(self.paths.crawl_configs / "demo.json", {"app": "demo", "start_url": "https://demo.example.com/"})
        helpers.write(self.paths.sessions / "demo_user.json", {"cookies": []})
        self.assertEqual(self.call("/api/file?path=agent/crawl_configs/demo.json", cookie=bob)[0], 403,
                         "another project's crawl config")
        self.assertEqual(self.call("/api/file?path=agent/crawl_configs/shop.json", cookie=bob)[0], 200)
        self.assertEqual(self.call("/api/file?path=agent/input/test_cases/t1/test_case.json", cookie=bob)[0], 403,
                         "another project's test case")
        self.assertEqual(self.call("/api/raw?path=agent/crawl_configs/demo.json", cookie=bob)[0], 403)
        self.assertEqual(self.call("/api/file?path=agent/output/sessions/demo_user.json", cookie=admin)[0], 403,
                         "saved sign-in sessions: never, for anyone")

        self.assertEqual(self.call("/api/projects/team-b", "PUT", {"archived": True}, cookie=admin)[0], 200)
        self.assertEqual(self.call("/api/context", cookie=bob)[0], 403, "an archived project is closed")

    def test_scenarios_settings_and_framework_per_project(self):
        admin, bob = self.admin_and_bob()
        for _ in range(3):           # one engine, two folders: the requests never mix them
            alpha = [s["name"] for s in self.call("/api/e2e/scenarios", cookie=admin)[1]["scenarios"]]
            beta = [s["name"] for s in self.call("/api/e2e/scenarios", cookie=bob)[1]["scenarios"]]
            self.assertEqual((alpha, beta), (["Alpha Flow"], ["Beta Flow"]))
        status, body, _ = self.call("/api/projects", "POST", {"name": "Team C", "workspace": False}, cookie=admin)
        self.assertEqual(self.call("/api/e2e/scenarios", cookie=admin, project="team-c")[0], 409,
                         "a project without its own scenario folder has none")

        mark = PROJECT.set("team-b")
        try:
            self.assertEqual(self.p.settings.get("alerts.days"), 3)
            self.assertEqual(Path(self.p.paths.framework).resolve(), self.fw_b.resolve(), "the project's main framework")
            self.assertEqual(self.p._project_env()["QE_FRAMEWORK_DIR"], str(self.fw_b.resolve()), "its builds publish there")
            job = self.p.store.create_job("build", app="shop")
        finally:
            PROJECT.reset(mark)
        self.assertEqual(self.p.settings.get("alerts.days"), 7, "the platform's value elsewhere")
        self.assertNotEqual(Path(self.p.paths.framework).resolve(), self.fw_b.resolve())
        self.assertEqual(self.p.store.get_job(job)["project"], "team-b")
        seen = []
        self.p.runner.add_finish_hook("build", lambda j: seen.append(self.p.settings.get("alerts.days")))
        self.p.runner._finish(job)
        self.assertEqual(seen, [3], "a job's finish hooks run in its project")

    def test_scenario_builder_in_a_project(self):
        admin, bob = self.admin_and_bob()
        helpers.write(self.folder_b / "frameworks.json", {"frameworks": {"Web": {"path": str(self.fw_b)},
                                                                         "Other": {"path": str(self.fw_a)}}})
        step = lambda sid, fw: {"id": sid, "framework": fw, "test": "Tests/a.robot", "tests": ["A"]}
        helpers.write(self.folder_b / "Scenarios" / "Mixed Flow.json", {"name": "Mixed Flow", "steps": [step("w1", "Web"), step("o1", "Other")]})
        helpers.write(self.folder_b / "Scenarios" / "Beta Flow.json", {"name": "Beta Flow", "steps": [step("w1", "Web")]})

        lib = self.call("/api/e2e/library", cookie=bob)[1]
        self.assertEqual((lib["frameworks"], lib["outside_project"]), (["Web"], ["Other"]),
                         "steps come only from the project's frameworks (Team B has FwB)")
        self.assertEqual({i["framework"] for i in lib["items"]}, {"Web"})
        ctx = self.call("/api/e2e/context", cookie=bob)[1]
        self.assertEqual({f["name"]: f["in_project"] for f in ctx["frameworks"]}, {"Web": True, "Other": False})
        mine = self.call("/api/e2e/my-frameworks", cookie=bob)[1]
        self.assertEqual([f["name"] for f in mine["frameworks"]], ["Web"], "My frameworks lists only the project's")
        self.assertEqual(self.call("/api/e2e/my-frameworks/check", "POST", {"name": "Other", "place": "local",
                                                                            "path": str(self.fw_a)}, cookie=bob)[0], 404)

        status, body, _ = self.call("/api/e2e/scenarios/Mixed Flow/run".replace(" ", "%20"), "POST", {}, cookie=bob)
        self.assertEqual(status, 403, "a scenario with another project's framework is not run")
        self.assertIn("Other", body["error"])
        got = self.call("/api/e2e/scenarios/Mixed%20Flow", cookie=bob)[1]
        status, _, _ = self.call("/api/e2e/scenarios/Mixed%20Flow", "PUT", {"scenario": {**got, "name": "Mixed Flow"},
                                                                              "updated": got["updated"]}, cookie=bob)
        self.assertEqual(status, 403, "nor saved")

        got = self.call("/api/e2e/scenarios/Beta%20Flow", cookie=bob)[1]
        status, body, _ = self.call("/api/e2e/scenarios/Beta%20Flow", "PUT", {"scenario": {**got, "name": "Beta Flow",
                                    "description": "now described"}, "updated": got["updated"]}, cookie=bob)
        self.assertEqual(status, 200, body)
        row = self.p.store.rows("audit", {"action": "scenario_saved"})[0]
        self.assertEqual((row["actor"], row["project"], row["after"]["kind"]), ("bob", "team-b", "e2e"))
        self.assertEqual((row["before"]["description"] if row["before"].get("description") is not None else "",
                          row["after"]["scenario"]["description"]), ("", "now described"), "the audit keeps before and after")

        results = self.folder_b / "Results" / "Beta Flow-20261109-101010"
        helpers.write(results / "run.json", {"scenario": "Beta Flow", "file": "Beta Flow.json", "rows": [], "failed_steps": 0})
        mark_p, mark_a = PROJECT.set("team-b"), auth_mod.ACTOR.set("bob")
        try:
            job = self.p.store.create_job("e2e", params={"e2e_scenario": "Beta Flow", "results": str(results)})
        finally:
            PROJECT.reset(mark_p)
            auth_mod.ACTOR.reset(mark_a)
        from e2e import jobstate                    # the record the portal keeps in the run's folder (its job's id)
        jobstate.save({"id": job, "scenario": "Beta Flow", "status": "PASS", "results": str(results)})
        runs = self.call("/api/e2e/runs", cookie=bob)[1]["runs"]
        self.assertEqual([(r["scenario"], r["by"]) for r in runs], [("Beta Flow", "bob")], "a run names who started it")

        # the scenario list is the request's project's folder only
        self.assertEqual(sorted(s["name"] for s in self.call("/api/e2e/scenarios", cookie=bob)[1]["scenarios"]),
                         ["Beta Flow", "Mixed Flow"])
        self.assertEqual([s["name"] for s in self.call("/api/e2e/scenarios", cookie=admin)[1]["scenarios"]],
                         ["Alpha Flow"], "the Default project's folder (ScenA) lists its own scenario; Team B's are not listed")

    def test_the_python_for_python_runs_is_a_per_project_setting(self):
        """BUG-114 / DEC-14: run.python is a project setting; a job gets it as QE_PROJECT_PYTHON, none without."""
        admin, bob = self.admin_and_bob()
        self.p.settings.save({"run.python": ""})
        self.exe_b = self.fw_b / ".venv" / "python.exe"
        self.exe_b.parent.mkdir(parents=True, exist_ok=True)
        self.exe_b.write_text("", encoding="utf-8")

        def seen(project):
            mark = PROJECT.set(project)
            try:
                return self.p.commands._python_env()
            finally:
                PROJECT.reset(mark)

        self.assertEqual(seen("team-b"), {})
        status, body, _ = self.call("/api/projects/team-b", "PUT", {"settings": {"run.python": str(self.exe_b),
                                    "scenario.project": str(self.folder_b), "frameworks.active": "FwB"}}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(seen("team-b"), {"QE_PROJECT_PYTHON": str(self.exe_b)})
        self.assertEqual(seen("default"), {}, "another project is not changed")
        self.assertEqual(self.call("/api/projects/team-b/settings", "PUT", {"settings": {"run.python": "x"}},
                                   cookie=bob)[0], 403)

    def test_run_python_cannot_name_another_program_by_any_way_in(self):
        """BUG-114 rework: run.python is a Python interpreter inside the project's framework folder - refused when
        saved through either route, also for a project administrator (project.manage)."""
        admin, _ = self.admin_and_bob()
        self.assertEqual(self.call("/api/users", "POST", {"name": "pam", "password": "first pass 1", "project": "team-b",
                                                          "role": "project_admin"}, cookie=admin)[0], 200)
        pam = self.sign_in("pam", "first pass 1")
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "pams own pass"},
                                   cookie=pam)[0], 200)
        inside = self.fw_b / "tools"
        inside.mkdir(exist_ok=True)
        (inside / "backup.exe").write_text("", encoding="utf-8")
        outside = self.fw_a / "python.exe"
        outside.write_text("", encoding="utf-8")
        bad = [str(outside), str(inside / ".." / ".." / "FwA" / "python.exe"), str(inside / "backup.exe"), "cmd.exe"]
        for value in bad:
            self.assertEqual(self.call("/api/projects/team-b/settings", "PUT", {"settings": {"run.python": value}},
                                       cookie=pam)[0], 400, value)
            self.assertEqual(self.call("/api/projects/team-b", "PUT", {"settings": {"run.python": value}},
                                       cookie=admin)[0], 400, value)
        self.assertNotIn("run.python", self.p.projects.get("team-b")["settings"])
        good = self.fw_b / "python.exe"
        good.write_text("", encoding="utf-8")
        self.assertEqual(self.call("/api/projects/team-b/settings", "PUT", {"settings": {"run.python": str(good)}},
                                   cookie=pam)[0], 200)

    def test_selfheal_switches_are_per_project(self):
        """NEW-03: a project's own selfheal.enabled / selfheal.write_files win for its jobs; without one the
        platform's value is used; only a project administrator may set them."""
        admin, bob = self.admin_and_bob()          # bob: Test engineer in Team B
        self.p.settings.save({"selfheal.write_files": True, "selfheal.enabled": True})
        heal = {"folder": str(self.paths.data), "config": None}

        def seen(project):
            mark = PROJECT.set(project)
            try:
                return (self.p.commands.selfheal_env(heal)["SELFHEAL_WRITE_FILES"],
                        bool(self.p.settings.get("selfheal.enabled")))
            finally:
                PROJECT.reset(mark)

        self.assertEqual(seen("team-b"), ("1", True), "no override: the platform's value")
        status, body, _ = self.call("/api/projects/team-b", "PUT", {"settings": {"selfheal.write_files": False,
                                    "selfheal.enabled": False, "scenario.project": str(self.folder_b),
                                    "frameworks.active": "FwB"}}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertEqual(seen("team-b"), ("0", False), "the project's own value wins")
        self.assertEqual(seen("default"), ("1", True), "another project keeps the platform's value")
        self.assertEqual(self.call("/api/projects/team-b/settings", "PUT", {"settings": {"selfheal.write_files": True}},
                                   cookie=bob)[0], 403, "a role without settings rights cannot change it")
        self.assertEqual(seen("team-b"), ("0", False))
        self.call("/api/projects/team-b", "PUT", {"settings": {"scenario.project": str(self.folder_b),
                  "frameworks.active": "FwB"}}, cookie=admin)
        self.assertEqual(seen("team-b"), ("1", True), "override removed: back to the platform's value")

    def test_project_settings_audit_filters_and_password_policy(self):
        admin, bob = self.admin_and_bob()          # bob: Test engineer in Team B
        self.assertEqual(self.call("/api/projects/team-b", cookie=bob)[0], 403, "project settings are its administrators'")
        self.assertEqual(self.call("/api/projects/team-b/settings", "PUT", {"settings": {}}, cookie=bob)[0], 403)
        self.assertEqual(self.call("/api/users", "POST", {"name": "pam", "password": "first pass 1", "project": "team-b",
                                                          "role": "project_admin"}, cookie=admin)[0], 200)
        pam = self.sign_in("pam", "first pass 1")
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "pams own pass"},
                                   cookie=pam)[0], 200)
        self.assertEqual(self.call("/api/projects/team-b", cookie=pam)[0], 200)
        status, body, _ = self.call("/api/projects/team-b/settings", "PUT",
                                    {"settings": {"alerts.days": 9, "scenario.project": str(self.folder_a)}}, cookie=pam)
        self.assertEqual(status, 400, "the scenario folder and main framework are a platform administrator's")
        status, body, _ = self.call("/api/projects/team-b/settings", "PUT", {"settings": {"alerts.days": 9}}, cookie=pam)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["settings"], {"alerts.days": 9, "scenario.project": str(self.folder_b), "frameworks.active": "FwB"},
                         "the project's own values; the folder and main framework kept")
        self.assertEqual(self.call("/api/projects/default", cookie=pam)[0], 403, "not another project's")
        self.assertEqual(self.call("/api/projects/team-b", "PUT", {"apps": []}, cookie=pam)[0], 403)

        rows = self.call("/api/audit?project=team-b", cookie=admin)[1]
        self.assertTrue(rows and all(r.get("project") == "team-b" for r in rows), "only Team B's changes and jobs")
        self.assertTrue(any(r["action"] == "project_changed" and r["actor"] == "pam" for r in rows))
        mine = self.call("/api/audit?actor=bob", cookie=admin)[1]
        self.assertTrue(mine and all(r.get("actor") == "bob" for r in mine))
        self.assertEqual(self.call("/api/audit", cookie=pam)[0], 403, "the audit log is a platform administrator's")
        self.assertEqual(self.call("/api/audit/export", cookie=pam)[0], 403, "so is its export")
        self.assertEqual(self.call("/api/audit/verify", cookie=pam)[0], 403, "and its record check")

        self.p.settings.save({"auth.password_mix": True})
        status, body, _ = self.call("/api/account/password", "POST", {"current": "pams own pass", "password": "only letters here"},
                                    cookie=pam)
        self.assertEqual((status, set(body["detail"])), (400, {"password"}))
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "pams own pass", "password": "letters and 2 digits"},
                                   cookie=pam)[0], 200)

    def test_notification_events_per_project(self):
        """Each event x channel yes / no, recipients and webhook per project (GAP-17): its managers only; the mail
        server is the platform's; no secret comes back; another project's choices are not seen."""
        admin, bob = self.admin_and_bob()
        status, body, _ = self.call("/api/notifications/smtp", "PUT", {"host": "mail.example.com", "port": 587,
                                    "sender": "qe@example.com", "username": "u", "password": "MAILPASS"}, cookie=admin)
        self.assertEqual((status, body["password"]), (200, True), body)
        self.assertNotIn("MAILPASS", json.dumps(body))
        status, body, _ = self.call("/api/projects/team-b/notifications/events", "PUT", {
            "events": {"build_failed": {"email": True, "webhook": True}},
            "email": {"to": "lead@example.com"},
            "webhook": {"url": "https://hooks.example.com/qe?key=HOOKKEY", "secret": "SIGNSECRET"}}, cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertNotIn("HOOKKEY", json.dumps(body))
        self.assertNotIn("SIGNSECRET", json.dumps(body))
        row = {e["id"]: e["send"] for e in body["events"]}["build_failed"]
        self.assertEqual((row["email"], row["webhook"], row["chat"]), (True, True, False))
        self.assertEqual((body["email"]["to"], body["email"]["ready"], body["webhook"]["signed"]),
                         (["lead@example.com"], True, True))
        self.assertEqual(self.call("/api/projects/team-b/notifications/events", cookie=bob)[0], 403,
                         "needs Manage members and settings")
        self.assertEqual(self.call("/api/notifications/smtp", cookie=bob)[0], 403, "the mail server is the platform's")
        self.assertEqual(self.call("/api/users", "POST", {"name": "cat", "password": "first pass 1", "project": "team-b",
                                                          "role": "project_admin"}, cookie=admin)[0], 200)
        cat = self.sign_in("cat", "first pass 1")
        self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "cats own pass"}, cookie=cat)
        self.assertEqual(self.call("/api/projects/team-b/notifications/events", cookie=cat)[0], 200)
        self.assertEqual(self.call("/api/projects/default/notifications/events", cookie=cat)[0], 403,
                         "another project's choices are not seen")
        self.assertEqual(self.call("/api/projects/default/notifications/events", cookie=admin)[1]["email"]["to"], [])
        actions = [a["action"] for a in self.p.store.rows("audit", limit=50)]
        self.assertIn("notification_events_saved", actions)
        self.assertIn("mail_server_saved", actions)

    def test_model_use_and_limits_are_seen_by_the_right_people(self):
        """GAP-24: a project's administrators see their project's use; limits are set and lifted by the platform."""
        admin, bob = self.admin_and_bob()
        self.assertEqual(self.call("/api/users", "POST", {"name": "cat", "password": "first pass 1", "project": "team-b",
                                                          "role": "project_admin"}, cookie=admin)[0], 200)
        cat = self.sign_in("cat", "first pass 1")
        self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "cats own pass"}, cookie=cat)
        token = PROJECT.set("team-b")
        try:
            job = self.p.store.create_job("build", app="shop", title="b", command=["x"])
        finally:
            PROJECT.reset(token)
        self.p.store.add_rows("model_calls", [{"job_id": job, "test": "t", "agent": "planner", "model": "qwen",
                                               "calls": 7, "detail": {"prompt_tokens": 10, "output_tokens": 5}},
                                              {"job_id": job, "test": "t", "agent": "planner", "model": "sonnet",
                                               "calls": 6, "detail": {"backend": "claude", "prompt_tokens": 20,
                                                                      "output_tokens": 4}}])
        status, body, _ = self.call("/api/projects/team-b/usage", cookie=cat)
        self.assertEqual((status, body["total"]["local"]["calls"], body["total"]["local"]["tokens"]), (200, 7, 15))
        # NEW-87 (owner, 29 Nov): a limit counts Claude only - the 6 Claude calls reach a limit of 5, the 7 local ones never would
        self.assertEqual(self.call("/api/projects/team-b/usage", cookie=bob)[0], 403)
        self.assertEqual(self.call("/api/projects/default/usage", cookie=cat)[0], 403, "another project is not seen")
        self.assertEqual(self.call("/api/usage", cookie=cat)[0], 403)
        self.assertEqual(self.call("/api/projects/team-b/quota", "PUT", {"calls": 5}, cookie=cat)[0], 403)
        self.assertEqual(self.call("/api/projects/team-b/quota", "PUT", {"calls": 5}, cookie=admin)[0], 200)
        status, body, _ = self.call("/api/projects/team-b/quota/lift", "POST", {}, cookie=cat)
        self.assertEqual(status, 403, "GAP-56: the platform setting is off: platform administrators only")
        self.assertEqual(self.call("/api/projects/default/quota/lift", "POST", {}, cookie=cat)[0], 403,
                         "never another project's")
        status, body, _ = self.call("/api/usage", cookie=admin)
        self.assertEqual({r["project"]: r["quota"]["state"] for r in body["projects"]}["team-b"], "reached")
        self.assertTrue(self.call("/api/projects/team-b/usage", cookie=cat)[1]["quota"]["refused"])
        self.assertEqual(self.call("/api/projects/team-b/quota/lift", "POST", {}, cookie=admin)[0], 200)
        self.assertFalse(self.call("/api/projects/team-b/usage", cookie=cat)[1]["quota"]["refused"])
        # GAP-56: with the setting on, their own project's administrator lifts it too, audited with who
        self.p.usage.unlift("team-b")
        self.p.settings.save({"usage.project_admins_lift": True})
        self.assertEqual(self.call("/api/projects/team-b/quota/lift", "POST", {}, cookie=cat)[0], 200)
        rows = self.p.store.rows("audit", {"action": "quota_lifted"})
        self.assertEqual(rows[0]["after"]["by"], "cat")

    def test_notification_channels_of_a_project_and_the_defaults(self):
        import os
        os.environ["QEIP_ALLOW_HTTP_WEBHOOKS"] = "1"          # the fake services listen on plain http
        self.addCleanup(os.environ.pop, "QEIP_ALLOW_HTTP_WEBHOOKS", None)
        # the notify package posts only to a service's own webhook hosts; the fake services listen here, which its
        # NOTIFY_WEBHOOK_HOSTS adds (set for this test only, whatever ran before it)
        from unittest import mock as _mock
        hosts = _mock.patch.dict(os.environ, {"NOTIFY_WEBHOOK_HOSTS": "127.0.0.1"})
        hosts.start()
        self.addCleanup(hosts.stop)
        admin, bob = self.admin_and_bob()                       # bob: a test engineer of Team B
        hook = "http://127.0.0.1:9/workflows/x/invoke?sig=SECRET999"
        status, body, _ = self.call("/api/projects/team-b/notifications", "PUT",
                                    {"channels": [{"service": "slack", "name": "Team B", "url": hook, "when": "failures"}]},
                                    cookie=admin)
        self.assertEqual(status, 200, body)
        self.assertNotIn("SECRET", json.dumps(body))
        self.assertEqual((body["channels"][0]["when"], body["default"]), ("failures", []))
        self.assertEqual(self.call("/api/projects/team-b/notifications", cookie=bob)[0], 403, "needs Manage members and settings")
        self.assertEqual(self.call("/api/users", "POST", {"name": "cat", "password": "first pass 1", "project": "team-b",
                                                          "role": "project_admin"}, cookie=admin)[0], 200)
        cat = self.sign_in("cat", "first pass 1")
        self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "cats own pass"}, cookie=cat)
        status, body, _ = self.call("/api/projects/team-b/notifications", cookie=cat)
        self.assertEqual((status, body["channels"][0]["name"]), (200, "Team B"))
        cid = body["channels"][0]["id"]
        status, body, _ = self.call("/api/projects/team-b/notifications", "PUT", {"channels": [{"id": cid, "name": "Team B QE",
                                    "when": "changes"}], "link_base": "https://elsewhere.example.com"}, cookie=cat)
        self.assertEqual((status, body["channels"][0]["name"], body["link_base"]), (200, "Team B QE", ""),
                         "a project's administrator keeps the URL and cannot move the portal's address")
        self.assertEqual(self.p.notifications.channels.own("team-b", cid).url, hook)
        self.assertEqual(self.call("/api/notifications", cookie=cat)[0], 403, "the defaults are the platform's")
        from notify import post
        self.p.notifications.poster = lambda url, body, **kw: post(url, body, retries=0, **kw)   # nothing listens: fail fast
        status, body, _ = self.call("/api/projects/team-b/notifications/test", "POST", {"id": cid}, cookie=cat)
        self.assertEqual(status, 502)
        self.assertIn("Slack was not reached", body["error"])
        status, body, _ = self.call("/api/notifications", "PUT", {"channels": [{"service": "zoom", "name": "Everyone", "url": hook}]},
                                    cookie=admin)
        self.assertEqual((status, body["error"]), (400, "validation failed"), "Zoom needs its token")
        status, body, _ = self.call("/api/notifications", "PUT", {"channels": [{"service": "zoom", "name": "Everyone", "url": hook,
                                                                              "token": "ZSECRET"}],
                                                         "link_base": "https://qe.example.com/"}, cookie=admin)
        self.assertEqual((status, body["link_base"], body["default"]), (200, "https://qe.example.com", None))
        self.assertEqual(self.call("/api/projects/team-b/notifications", "PUT", {"channels": [{"name": "x", "url": "ftp://x"}]},
                                   cookie=admin)[0], 400)
        saved = [r for r in self.p.store.rows("audit", limit=100) if r["action"] == "notifications_saved"]
        self.assertEqual(len(saved), 3)
        self.assertNotIn("SECRET", json.dumps(saved, default=str))
        self.assertIn(self.p.notifications.after_job, self.p.runner._hooks["suite"])
        self.assertEqual(self.p.runner._hooks["e2e"][-2:], [self.p.notifications.after_job, self.p.alerts.after_job],
                         "after the run's results are read (chat, then email and webhook: GAP-17)")
        self.assertEqual(self.p.runner._hooks["build"][-1], self.p.alerts.after_job, "a failed build, last too")

    def test_sign_in_off_project_from_the_header(self):
        status, body, _ = self.call("/api/projects", "POST", {"name": "Team B", "workspace": False})
        self.assertEqual(status, 200)
        self.assertEqual(self.call("/api/projects/team-b", "PUT", {"apps": ["shop"]})[0], 200)
        self.assertEqual([a["app"] for a in self.call("/api/context")[1]["apps"]], ["demo", "shop"], "none chosen: all")
        self.assertEqual([a["app"] for a in self.call("/api/context", project="team-b")[1]["apps"]], ["shop"])
        session = self.call("/api/session", project="team-b")[1]
        self.assertEqual((session["auth"], session["project"], len(session["projects"])), (False, "team-b", 2))


if __name__ == "__main__":
    unittest.main()
