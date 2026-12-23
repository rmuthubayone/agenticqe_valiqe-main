"""Each project's scenarios are its own (SEC-43): a scenario folder serves one project (a second one setting it is
refused, the Default project never falls back to another project's), and the scenario run list shows the request's
project's runs. The single-framework scripts are scenarios of the project's folder too (SEC-47, ARC-26 stage 3:
test_scenario_scripts).

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_separation -v
"""
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)
import e2e.config  # noqa: E402
from qeip.api import Platform, register_routes  # noqa: E402
from qeip.auth import PROJECT  # noqa: E402
from qeip.config import write_json  # noqa: E402
from qeip.web import Router, make_server  # noqa: E402
from test_projects import framework, scenario_folder  # noqa: E402
from test_testcases import with_pipeline_code  # noqa: E402


class SeparationTests(unittest.TestCase):
    def setUp(self):
        self._e2e_project = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.fw_a, self.fw_b = framework(tmp / "FwA"), framework(tmp / "FwB")
        self.workspace = tmp / "Workspace"
        self.folder_a = scenario_folder(self.workspace / "ScenA", "Alpha Flow", self.fw_a)
        self.folder_b = scenario_folder(self.workspace / "ScenB", "Beta Flow", self.fw_b)
        self.p = Platform(self.paths, start_threads=False)
        self.p.frameworks.add(self.fw_a, "FwA")
        self.p.frameworks.add(self.fw_b, "FwB")
        self.p.settings.save({"scenario.project": str(self.folder_a), "frameworks.workspace": str(self.workspace)})
        for pid in ("Team B", "Team C"):
            self.p.projects.create(pid, "", workspace=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        e2e.config.use_project(self._e2e_project)
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def put(self, pid, settings):
        req = urllib.request.Request(f"{self.base}/api/projects/{pid}", method="PUT",
                                     data=json.dumps({"settings": settings}).encode(),
                                     headers={"Content-Type": "application/json", "X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def as_project(self, pid, fn, *args, **kw):
        mark = PROJECT.set(pid)
        try:
            return fn(*args, **kw)
        finally:
            PROJECT.reset(mark)

    # ---------------- SEC-43: one project per scenario folder ----------------

    def test_a_folder_another_project_uses_is_refused(self):
        status, body = self.put("team-c", {"scenario.project": str(self.folder_a)})
        self.assertEqual(status, 400, "the Default project works in the platform's folder")
        self.assertIn("Default", body["detail"]["settings.scenario.project"])
        self.assertEqual(self.put("team-b", {"scenario.project": str(self.folder_b)})[0], 200)
        status, body = self.put("team-c", {"scenario.project": str(self.folder_b / ".." / "ScenB")})
        self.assertEqual(status, 400, "the same folder however it is written")
        self.assertIn("Team B", body["detail"]["settings.scenario.project"])
        self.assertEqual(self.put("team-b", {"scenario.project": str(self.folder_b), "alerts.days": 4})[0], 200,
                         "a project keeps its own folder when it saves its other settings")

    def test_the_bridge_knows_the_platforms_projects_and_the_platform_save_checks_the_folder(self):
        self.assertIs(self.p.e2e.projects, self.p.projects, "the bridge is given the project list")
        self.assertEqual(self.put("team-b", {"scenario.project": str(self.folder_b)})[0], 200)
        self.assertEqual(self.put("team-c", {"scenario.project": ""})[0], 200)
        req = urllib.request.Request(f"{self.base}/api/settings", method="PUT",
                                     data=json.dumps({"changes": {"scenario.project": str(self.folder_b)}}).encode(),
                                     headers={"Content-Type": "application/json", "X-Requested-With": "test"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=60)
        with ctx.exception as exc:
            body = json.loads(exc.read())
        self.assertEqual(exc.code, 400)
        self.assertIn("Team B", body["detail"]["changes.scenario.project"])
        self.assertEqual(self.p.settings.get("scenario.project"), str(self.folder_a), "nothing was saved")

    def test_the_default_project_does_not_fall_back_to_another_projects_folder(self):
        self.p.settings.save({"scenario.project": ""})      # Default finds its folder in the workspace
        self.assertEqual(self.as_project("default", self.p.e2e.project), self.folder_a.resolve(), "the first one")
        self.assertEqual(self.put("team-b", {"scenario.project": str(self.folder_a)})[0], 400,
                         "the folder Default found is Default's")
        # older settings: Team B was given that folder before the check, and keeps working in it
        self.p.projects.update("team-b", settings={"scenario.project": str(self.folder_a)})
        self.assertEqual(self.as_project("team-b", self.p.e2e.project), self.folder_a.resolve())
        self.assertEqual(self.as_project("default", self.p.e2e.project), self.folder_b.resolve(),
                         "Default goes on to a folder of the workspace no project has set")
        self.p.projects.update("team-c", settings={"scenario.project": str(self.folder_b)})
        with self.assertRaises(Exception) as ctx:
            self.as_project("default", self.p.e2e.project)
        self.assertEqual((getattr(ctx.exception, "status", None), ctx.exception.detail), (409, {"project": "missing"}))
        self.assertEqual(self.as_project(None, self.p.e2e.folder_of, "team-c"), self.folder_b.resolve())
        self.p.settings.save({"scenario.project": str(self.folder_a)})
        self.assertEqual(self.as_project("default", self.p.e2e.project), self.folder_a.resolve(),
                         "the platform's folder stays the Default project's")

    def test_the_run_list_shows_the_request_projects_runs(self):
        self.p.projects.update("team-b", settings={"scenario.project": str(self.folder_a)})   # shared before the check
        runs = {}
        for pid, name in (("default", "Alpha Flow-20261101-100000"), ("team-b", "Alpha Flow-20261101-110000"),
                          (None, "Alpha Flow-20261101-120000")):
            folder = self.folder_a / "Results" / name
            write_json(folder / "run.json", {"scenario": "Alpha Flow", "file": "Alpha Flow.json", "rows": [],
                                             "failed_steps": 0})
            if pid:
                runs[pid] = self.as_project(pid, self.p.store.create_job, "e2e",
                                            params={"e2e_scenario": "Alpha Flow", "results": str(folder)})
                from e2e import jobstate        # the record the portal keeps in the run's folder (its job's id)
                jobstate.save({"id": runs[pid], "scenario": "Alpha Flow", "status": "PASS", "results": str(folder)})

        def listed(pid):
            return {(r["folder"].replace("%20", " "), r["job"]) for r in self.as_project(pid, self.p.e2e.runs)["runs"]}
        # a run no portal job started is the folder's owning project's only (Default's folder here: NEW-204)
        self.assertEqual(listed("team-b"), {("Alpha Flow-20261101-110000", runs["team-b"])})
        self.assertEqual(listed("default"), {("Alpha Flow-20261101-100000", runs["default"]),
                                             ("Alpha Flow-20261101-120000", None)})


if __name__ == "__main__":
    unittest.main()
