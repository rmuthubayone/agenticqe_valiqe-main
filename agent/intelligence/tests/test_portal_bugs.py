"""
Portal bug fixes: a report schedule saves (BUG-23); a job cancelled as it starts never runs (BUG-24); test-case
errors are the request's folder's own (BUG-26); a job that ended leaves nothing in memory (BUG-27); a PDF export
shows the asker's project (BUG-28).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_portal_bugs.py -v
"""

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import helpers
from qeip.store import ALL_PROJECTS
from qeip import auth as auth_mod, export as export_mod
from qeip.agent_config import AgentConfig
from qeip.api import Platform, register_routes
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.config import Settings
from qeip.jobs import JobRunner
from qeip.store import Store
from qeip.web import Router, make_server
from test_testcases import with_pipeline_code


def wait_for(cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


class JobBugs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db.sqlite")
        self.runner = JobRunner(self.store, Path(self.tmp.name) / "logs")

    def tearDown(self):
        self.runner.stop()
        self.store.close()
        self.tmp.cleanup()

    def status(self, job_id):
        return self.store.get_job(job_id)["status"]

    def test_a_job_cancelled_while_it_is_being_started_never_runs(self):
        marker = Path(self.tmp.name) / "ran"
        hold = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(hold) == "RUNNING"))
        later = self.runner.submit("run", [sys.executable, "-c", f"open(r'{marker}', 'w').close()"],
                                   cwd=self.tmp.name)
        job = self.store.get_job(later)                 # the lane has picked it ...
        self.assertTrue(self.runner.cancel(later))      # ... and it is cancelled before its process starts
        self.runner._run(job)
        self.assertEqual(self.status(later), "CANCELLED")
        self.assertFalse(marker.exists(), "its command never ran")
        self.runner.cancel(hold)
        self.assertTrue(wait_for(lambda: self.status(hold) == "CANCELLED"))

    def test_a_job_that_ended_leaves_nothing_in_memory(self):
        done = self.runner.submit("check", [sys.executable, "-c", "print(1)"], cwd=self.tmp.name)
        hold = self.runner.submit("build", [sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.tmp.name)
        self.assertTrue(wait_for(lambda: self.status(hold) == "RUNNING" and self.status(done) == "DONE"))
        queued = self.runner.submit("run", [sys.executable, "-c", "print(2)"], cwd=self.tmp.name)
        self.runner.cancel(queued)
        self.runner.cancel(hold)
        self.assertTrue(wait_for(lambda: self.status(hold) == "CANCELLED"))
        self.assertTrue(wait_for(lambda: not self.runner._specs))
        self.assertTrue(wait_for(lambda: not self.runner._cancelled))


class TestCaseErrors(unittest.TestCase):
    def test_errors_are_the_requests_folders_own(self):
        with helpers.temp_repo() as paths:
            with_pipeline_code(paths)
            # folder "two" holds two tests of one name: the pipeline's find_test_cases says so
            two, one = paths.repo / "two", paths.repo / "one"
            helpers.write(two / "Login.json", {"steps": []})
            helpers.write(two / "Login" / "test_case.json", {"steps": []})
            helpers.write(one / "Search.json", {"steps": []})
            settings = Settings(paths)
            cb = CommandBuilder(paths, AgentConfig(paths), Apps(paths), settings)
            settings.save({"paths.tests_dir": str(two)})
            self.assertEqual(len(cb.test_case_errors()), 1)
            settings.save({"paths.tests_dir": str(one)})
            self.assertEqual(cb.test_case_errors(), [], "another folder's errors are not this one's")


class ApiBugs(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        helpers.write(self.paths.ui / "index.html", "<!doctype html><title>t</title>")
        self.p = Platform(self.paths, start_threads=False)
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        self.p.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.p.port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json", "X-Requested-With": "test", **(headers or {})}
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def test_a_report_schedule_saves(self):
        item = {"name": "weekly report", "kind": "report", "app": "demo", "time": "06:00", "days": ["Mon"],
                "enabled": True, "params": {}}
        status, body = self.call("/api/settings", "PUT", {"schedules": [item]})
        self.assertEqual(status, 200, body)
        self.assertEqual([s["kind"] for s in self.p.settings.schedules(ALL_PROJECTS)], ["report"])
        status, _ = self.call("/api/settings", "PUT", {"schedules": [dict(item, kind="shell")]})
        self.assertEqual(status, 400, "a kind the form does not offer is refused")

    def test_a_pdf_export_shows_the_askers_project(self):
        project = self.p.projects.create("Team P", "", workspace=False)
        seen = {}

        def fake(paths, port, route, cookie=None, project=None):
            seen["project"] = project
            out = paths.exports / "x.pdf"
            out.write_bytes(b"%PDF-1.4")
            return b"%PDF-1.4", out

        with mock.patch.object(export_mod, "render_pdf", fake):
            status, _ = self.call("/api/export/pdf", "POST", {"route": "#/build/builds"},
                                  headers={auth_mod.PROJECT_HEADER: project["id"]})
            # printed in the background (ARC-08): 202 at once, the print a moment later
            end = time.time() + 10
            while "project" not in seen and time.time() < end:
                time.sleep(0.05)
        self.assertEqual(status, 202)
        self.assertEqual(seen.get("project"), project["id"])


if __name__ == "__main__":
    unittest.main()
