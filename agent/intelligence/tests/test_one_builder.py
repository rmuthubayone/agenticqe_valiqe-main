"""
One Scenario Builder for both editions (ARC-26, ARC-08): full VALIQE and the Scenario Builder edition are the same
platform (qeip/editions.py, config/editions.json) with one sign-in, one rule table, one audit trail, one set of
notification channels and one run queue.

Checks:
    the same scenario gives the same result started from either edition
    a person's rights are the same in both
    one audit trail holds both editions' actions
    the Scenario Builder edition starts with the other modules off and shows exactly the six screens
    standalone users still sign in after the import (and a second import adds nothing)
    no service exists twice: the e2e package has no sign-in, audit, notification or queue code of its own
    the builder no longer takes one call at a time (ARC-08)

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_one_builder -v
"""

import ast
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
from qeip import auth as auth_mod  # noqa: E402
from qeip import editions  # noqa: E402
from qeip.config import Paths  # noqa: E402

E2E = helpers.PLATFORM / "e2e"
SIX = ["dashboard", "scenarios", "fields", "runs", "duplicates", "administration"]


class Client:
    def __init__(self, server):
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(self, path, body=None, method=None, cookie=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        sent = {"Content-Type": "application/json"} if data else {}
        if cookie:
            sent["Cookie"] = cookie
        sent.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers=sent)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                text = resp.read()
                try:
                    return resp.status, json.loads(text), resp.headers.get("Set-Cookie")
                except ValueError:
                    return resp.status, text, resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                text = exc.read()
                try:
                    return exc.code, json.loads(text), None
                except ValueError:
                    return exc.code, text, None


class Installation(unittest.TestCase):
    """One throwaway installation (repository), one scenario folder, one data folder: either edition starts on it."""

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.repo = self._repo.__enter__()
        self.tmp = Path(tempfile.mkdtemp(prefix="one-builder-"))
        self.folder = self.tmp / "Scenario Folder"
        self.folder.mkdir()
        self.data = self.tmp / "data"
        self.running = []

    def tearDown(self):
        for platform, server in self.running:
            self.stop(platform, server)
        e2e.config.use_project(self._was)
        self._repo.__exit__(None, None, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, edition, data=None, start_threads=False):
        paths = Paths(self.repo.repo, data_dir=data or self.data)
        platform, server = editions.start(edition, port=0, scenario_folder=self.folder, paths=paths,
                                          start_threads=start_threads)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.running.append((platform, server))
        return platform, server, Client(server)

    def stop(self, platform, server):
        if (platform, server) in self.running:
            self.running.remove((platform, server))
            server.shutdown()
            server.server_close()
            platform.close()

    def simple_folder(self):
        helpers.write(self.tmp / "Web-Framework" / "Tests" / "a.robot", "*** Test Cases ***\nA\n    No Operation\n")
        helpers.write(self.folder / "frameworks.json", {"frameworks": {"Web": {"path": "../Web-Framework"}}})
        helpers.write(self.folder / "Scenarios" / "Flow.json", {"name": "Flow", "steps": []})

    @staticmethod
    def wait(client, job, cookie=None):
        for _ in range(480):
            status, body, _ = client.call(f"/api/e2e/jobs/{job}", cookie=cookie)
            if status == 200 and body["status"] != "RUNNING":
                return body
            time.sleep(0.25)
        raise AssertionError(f"the run did not end: {status} {str(body)[-1500:]}")


class SameResultTests(Installation):
    def test_the_same_scenario_gives_the_same_result_in_either_edition(self):
        if make_frameworks(self.folder) is None:
            self.skipTest("no framework with Resources/Data.resource (a framework of E2E_PROJECT with the data layer)")
        helpers.write(self.folder / "Scenarios" / "Buy Flow.json", {"name": "Buy Flow", "data": {"Product": "P5", "Email": "e@x.y"},
                                                                    "steps": [{"id": "alpha1", "framework": "Alpha",
                                                                               "test": "Tests/Shop/Buy.robot", "tests": ["Buy"]}]})
        results = {}
        for edition in ("valiqe", "scenario_builder"):
            platform, server, client = self.start(edition)
            status, run, _ = client.call("/api/e2e/scenarios/Buy%20Flow/run", {"mode": "run", "rows": "1"})
            self.assertEqual(status, 200, run)
            job = self.wait(client, run["job"])
            self.assertEqual(platform.store.get_job(run["job"])["kind"], "e2e", "a job of the one run queue")
            runs = client.call("/api/e2e/runs?scenario=Buy%20Flow")[1]["runs"]
            mine = next(r for r in runs if r["job"] == run["job"])
            results[edition] = (job["status"], mine["status"],
                                [(s["step"], s["status"], s["produced"]) for s in mine["detail"]])
            self.stop(platform, server)
        self.assertEqual(results["valiqe"][0], "PASS", results)
        self.assertEqual(results["valiqe"], results["scenario_builder"])


class RightsAndAuditTests(Installation):
    REQUESTS = [("GET", "/api/e2e/scenarios", None), ("POST", "/api/e2e/scenarios", {"name": "By {who}"}),
                ("PUT", "/api/e2e/fields", {"groups": []}), ("POST", "/api/e2e/scenarios/Flow/run", {"mode": "dry"}),
                ("GET", "/api/e2e/admin/frameworks", None), ("GET", "/api/users", None), ("GET", "/api/audit", None),
                ("GET", "/api/e2e/runs", None)]

    def signed_in(self, client, name, password):
        status, _, cookie = client.call("/api/login", {"name": name, "password": password})
        self.assertEqual(status, 200)
        return cookie.split(";")[0]

    def rights(self, client, cookies):
        out = {}
        for who, cookie in cookies.items():
            for method, path, body in self.REQUESTS:
                body = json.loads(json.dumps(body).replace("{who}", who)) if body else None
                if path.endswith("/run"):
                    body = {"mode": "dry", "options": "--listener refused.py"}    # its permission, then refused: nothing runs
                status = client.call(path, body, method, cookie=cookie)[0]
                out[(who, method, path)] = "refused" if status in (401, 403) else "allowed"
        return out

    def test_a_persons_rights_are_the_same_in_both_and_one_audit_trail_holds_both(self):
        self.simple_folder()
        platform, server, client = self.start("valiqe")
        status, _, cookie = client.call("/api/users", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200)
        admin = cookie.split(";")[0]
        for name, role in (("vic", "viewer"), ("rex", "executor"), ("tess", "test_engineer")):
            self.assertEqual(client.call("/api/users", {"name": name, "password": "first pass 1", "project": "default",
                                                        "role": role}, cookie=admin)[0], 200)
        cookies = {"ann": admin}
        for name in ("vic", "rex", "tess"):
            cookie = self.signed_in(client, name, "first pass 1")
            self.assertEqual(client.call("/api/account/password", {"current": "first pass 1",
                                                                   "password": f"{name} own pass"}, cookie=cookie)[0], 200)
            cookies[name] = cookie
        full = self.rights(client, cookies)
        self.assertEqual(client.call("/api/e2e/scenarios", {"name": "Made In VALIQE"}, cookie=admin)[0], 200)
        self.stop(platform, server)

        platform, server, client = self.start("scenario_builder")
        cookies = {"ann": self.signed_in(client, "ann", "a long secret 1")}
        for name in ("vic", "rex", "tess"):
            cookies[name] = self.signed_in(client, name, f"{name} own pass")
        alone = self.rights(client, cookies)
        self.assertEqual(alone, full, "the same person may do the same in both editions")
        self.assertEqual((full[("vic", "POST", "/api/e2e/scenarios")], full[("rex", "POST", "/api/e2e/scenarios/Flow/run")],
                          full[("tess", "GET", "/api/users")], full[("ann", "GET", "/api/e2e/admin/frameworks")]),
                         ("refused", "allowed", "refused", "allowed"))
        self.assertEqual(client.call("/api/e2e/scenarios", {"name": "Made In The Builder"}, cookie=cookies["ann"])[0], 200)

        # one audit trail: both editions' changes, each marked with the edition it was made in
        rows = client.call("/api/audit?kind=config&q=scenario_created", cookie=cookies["ann"])[1]
        made = {r["target"]: (r["after"] or {}).get("edition") for r in rows if r["action"] == "scenario_created"}
        self.assertEqual((made.get("Made In VALIQE"), made.get("Made In The Builder")), ("valiqe", "scenario_builder"))
        self.assertTrue(platform.store.verify_audit()["ok"])
        self.assertFalse((self.folder / ".access" / "access.sqlite").exists(), "no audit store of the builder's own")


class EditionTests(Installation):
    def test_the_scenario_builder_edition_has_the_other_modules_off(self):
        self.simple_folder()
        from qeip.scheduler import Scheduler
        with mock.patch.object(Scheduler, "start") as schedules, mock.patch("qeip.platform.Platform.warm_catalog") as warm:
            platform, server, client = self.start("scenario_builder", start_threads=True)
        self.assertFalse(schedules.called or warm.called, "no background work of the other modules")
        for method, path in (("GET", "/api/apps"), ("POST", "/api/crawl"), ("GET", "/api/testcases"),
                             ("GET", "/api/settings"), ("GET", "/api/jobs"), ("GET", "/api/scenarios"),
                             ("GET", "/api/kpis")):
            self.assertEqual(client.call(path, {} if method == "POST" else None, method)[0], 404, path)
        for path in ("/api/e2e/scenarios", "/api/e2e/dashboard", "/api/session", "/api/audit", "/api/notifications"):
            self.assertEqual(client.call(path)[0], 200, path)
        edition = client.call("/api/edition")[1]
        self.assertEqual([s["id"] for s in edition["screens"]], SIX)
        self.assertEqual([i["id"] for i in edition["screens"][-1]["items"]],
                         ["frameworks", "settings", "projects", "users", "roles", "notifications", "audit"])
        self.assertEqual(platform.notifications.routes["e2e"], "#/runs/", "a run's message links to this page's runs")
        self.stop(platform, server)

        with mock.patch.object(Scheduler, "start") as schedules:
            platform, server, client = self.start("valiqe", start_threads=True)
        self.assertTrue(schedules.called)
        self.assertEqual(client.call("/api/apps")[0], 200, "full VALIQE: every module")
        self.assertEqual(client.call("/api/edition")[1]["modules"], "all")

    def test_the_scenario_builder_edition_tells_its_runs_on_the_live_stream(self):
        """FEA-14: the builder's run screens are told when a run moves (GET /api/live, as in full VALIQE) instead of
        asking every second; its project's runs only."""
        self.simple_folder()
        from test_live import Events
        platform, server, client = self.start("scenario_builder")
        stream = Events(server.server_address[1])
        try:
            self.assertEqual(stream.status, 200)
            self.assertIn("text/event-stream", stream.headers["Content-Type"])
            self.assertTrue(stream.wait(lambda s: s.named("jobs")), "the runs are told on connecting")
            job = platform.store.create_job("e2e", title="A scenario run", params={})
            self.assertTrue(stream.wait(lambda s: any(job in [j["id"] for j in d["active"]] for d in s.named("jobs"))))
        finally:
            stream.close()
            self.stop(platform, server)

    def test_the_scenario_builder_page_shows_exactly_the_six_screens(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        self.simple_folder()
        platform, server, client = self.start("scenario_builder")
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(client.base + "/#/scenarios")
            page.wait_for_selector("a[href='#/scenarios/Flow']", timeout=30000)
            groups = page.locator("#nav .sechead").all_inner_texts()
            links = page.locator("#nav a").evaluate_all("els => els.map(e => e.getAttribute('href'))")
            page.goto(client.base + "/#/dashboard")
            page.wait_for_selector("#page h1", timeout=30000)
            browser.close()
        self.assertEqual(errors, [])
        self.assertEqual([g.strip().lower() for g in groups], ["automation scenario builder", "administration"])
        self.assertEqual(links, ["#/dashboard", "#/scenarios", "#/fields", "#/runs", "#/duplicates", "#/frameworks",
                                 "#/settings", "#/projects", "#/users", "#/roles", "#/notifications", "#/audit"],
                         "five work screens and the administration screens: sign-in is off, so everyone sees them")


class ImportTests(Installation):
    """The old standalone builder kept its users in <folder>/.access: users.json, roles.json, projects.json and its
    own store access.sqlite (sessions, audit)."""

    def old_standalone(self):
        from qeip.auth import Auth
        from qeip.projects import DEFAULT, Projects
        from qeip.roles import Roles
        from qeip.store import Store
        data = self.folder / ".access"
        data.mkdir(parents=True)
        paths = SimpleNamespace(data=data)
        store = Store(data / "access.sqlite")
        roles, projects = Roles(paths, store), Projects(paths, store)
        settings = SimpleNamespace(get=lambda key: {"auth.session_hours": 12, "auth.idle_minutes": 120,
                                                     "auth.min_password": 8, "auth.password_mix": False}.get(key))
        auth = Auth(paths, settings, store, roles, projects)
        auth.create_user("ann", "a long secret 1", platform_admin=True)
        auth.create_user("vic", "first pass 1", project=DEFAULT, role="viewer")
        roles.create("Author", "writes scenarios", ["asb.view", "asb.scenario"])
        store.audit("scenario_created", "Old Flow", after={"kind": "e2e"}, actor="ann")
        store.audit("frameworks_saved", "frameworks.json", actor="ann")
        audited = len(store.rows("audit", limit=1000))
        helpers.write(data / "users.json", store.doc_get("users")[0])      # the files an older standalone left (before ARC-50)
        store.close()
        helpers.write(self.folder / "config.json", {"SIGN_IN": {"idle_minutes": 30}})
        return audited

    def test_standalone_users_still_sign_in_after_the_import(self):
        self.simple_folder()
        audited = self.old_standalone()
        # the Scenario Builder edition of the folder: its data folder is the folder's own .access
        platform, server, client = self.start("scenario_builder", data=self.folder / ".access")
        status, body, cookie = client.call("/api/login", {"name": "ann", "password": "a long secret 1"})
        self.assertEqual(status, 200, body)
        admin = cookie.split(";")[0]
        self.assertEqual(client.call("/api/session", cookie=admin)[1]["user"]["project_name"], "Scenario Folder")
        rows = client.call("/api/audit?kind=config&limit=2000", cookie=admin)[1]
        old = [r for r in rows if (r["after"] or {}).get("imported_from")]
        self.assertEqual(len(old), audited, "every old audit entry is in the one trail")
        self.assertIn(("scenario_created", "Old Flow", "ann"), [(r["action"], r["target"], r["actor"]) for r in old])
        self.assertEqual(platform.settings.get("auth.idle_minutes"), 30, "the folder's sign-in rule is kept")
        self.stop(platform, server)

        # a second start imports nothing again
        platform, server, client = self.start("scenario_builder", data=self.folder / ".access")
        rows = platform.store.rows("audit", limit=5000)
        self.assertEqual(len([r for r in rows if (r["after"] or {}).get("imported_from")]), audited)
        self.assertTrue(platform.store.verify_audit()["ok"])
        self.stop(platform, server)

        # full VALIQE with a data folder of its own: the import carries users, roles and audit over, never over
        # a user it has
        other = self.tmp / "valiqe-data"
        platform, server, client = self.start("valiqe", data=other)
        status, body, cookie = client.call("/api/users", {"name": "vic", "password": "valiqe own pass 1"})
        self.assertEqual(status, 200, body)
        first = editions.import_standalone(self.folder, platform)
        self.assertEqual((first["users"], first["roles"], first["audit"]), (1, 1, audited), first)
        again = editions.import_standalone(self.folder, platform)
        self.assertEqual(sum(again.values()), 0, "a second import adds nothing")
        self.assertEqual(client.call("/api/login", {"name": "ann", "password": "a long secret 1"})[0], 200)
        self.assertEqual(client.call("/api/login", {"name": "vic", "password": "valiqe own pass 1"})[0], 200,
                         "a person already in VALIQE keeps their own password")
        self.assertIn("author", [r["id"] for r in platform.roles.list()])


class ReleaseVersionTests(unittest.TestCase):
    def test_the_edition_tells_the_release_the_repository_names(self):
        """GAP-73: the screens show the version of the VERSION file next to the product name."""
        version = editions.version()
        self.assertRegex(version, r"^\d+\.\d+\.\d+")
        self.assertEqual(editions.public(editions.load("valiqe"))["version"], version)


class OneOfEachServiceTests(unittest.TestCase):
    OWN = ("qeip.auth", "qeip.store", "qeip.jobs", "qeip.notifications", "qeip.access_api", "qeip.roles",
           "qeip.projects", "sqlite3", "notify")

    def test_the_builder_has_no_sign_in_audit_notification_or_queue_code_of_its_own(self):
        for gone in ("access.py", "notifications.py", "web.py"):
            self.assertFalse((E2E / gone).exists(), f"e2e/{gone}: the platform's service is used instead")
        for path in sorted(E2E.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                for name in names:
                    if (path.name, name) == ("versions.py", "qeip.auth") and isinstance(node, ast.ImportFrom) \
                            and [a.name for a in node.names] == ["ACTOR"]:
                        continue        # reads the platform's signed-in person for "saved by": uses the service, has none
                    self.assertFalse(name.startswith(self.OWN), f"{path.name} imports {name}")
                if isinstance(node, ast.ClassDef):
                    self.assertNotRegex(node.name, r"(?i)auth|access|notif|jobrunner|queue|store",
                                        f"{path.name} defines {node.name}")
        server = (E2E / "server.py").read_text(encoding="utf-8")
        for own_runs in ("subprocess", "def run(self", "def stop(self", "self.jobs"):
            self.assertNotIn(own_runs, server, "runs are the platform's queue's")


class ConcurrentCallsTests(Installation):
    def test_calls_of_two_projects_go_on_side_by_side(self):
        """ARC-08: a slow call of one project no longer holds up another project's call."""
        from qeip.auth import PROJECT
        from test_projects import framework, scenario_folder
        workspace = self.tmp / "Workspace"
        fw_a, fw_b = framework(self.tmp / "FwA"), framework(self.tmp / "FwB")
        folder_a = scenario_folder(workspace / "ScenA", "Alpha Flow", fw_a)
        folder_b = scenario_folder(workspace / "ScenB", "Beta Flow", fw_b)
        self.folder = folder_a
        platform, server, client = self.start("valiqe")
        platform.settings.save({"frameworks.workspace": str(workspace)})
        team = platform.projects.create("Team B", "", workspace=False)["id"]
        mark = PROJECT.set(team)
        try:
            platform.projects.update(team, settings={"scenario.project": str(folder_b)})
        finally:
            PROJECT.reset(mark)
        from e2e import server as e2e_server
        entered, release = threading.Event(), threading.Event()
        listed = e2e_server.Studio.list

        def slow(studio, **kw):
            if "ScenA" in str(e2e.config.project_folder()):
                entered.set()
                release.wait(30)
            return listed(studio, **kw)
        out = {}
        with mock.patch.object(e2e_server.Studio, "list", slow):
            first = threading.Thread(target=lambda: out.setdefault("a", client.call("/api/e2e/scenarios")))
            first.start()
            self.assertTrue(entered.wait(30))
            started = time.time()
            out["b"] = client.call("/api/e2e/scenarios", headers={auth_mod.PROJECT_HEADER: team})
            waited = time.time() - started
            release.set()
            first.join(30)
        self.assertLess(waited, 10, "the second project's call did not wait for the first")
        self.assertEqual([s["name"] for s in out["b"][1]["scenarios"]], ["Beta Flow"], "each call in its own folder")
        self.assertEqual([s["name"] for s in out["a"][1]["scenarios"]], ["Alpha Flow"])


if __name__ == "__main__":
    unittest.main()
