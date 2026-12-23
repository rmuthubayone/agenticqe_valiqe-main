"""
NEW-328: the Runs history lists every run of the project, whatever its framework: a pipeline run (kind run), a run
of a framework's own runner (kind suite: what the Runs form starts in a Playwright project) and a script run of
before ARC-26 (kind scenario), from one definition of "a run" (job_kinds.RUN_KINDS, shared with the run history
behind Results and Reports). Each run once; another kind of job (a crawl, a build) is not a run.

Run (agent/intelligence/tests):
    python -m unittest test_runs_history
"""

import json
import threading
import unittest
import urllib.request
from unittest import mock

import helpers
from qeip import job_kinds, run_history
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server

CONFIG = "import { defineConfig } from '@playwright/test';\nexport default defineConfig({ testDir: './tests' });\n"


class RunsHistoryTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        pw = self.paths.repo / "ws" / "pw"
        helpers.write(pw / "playwright.config.ts", CONFIG)
        helpers.write(pw / "node_modules" / "@playwright" / "test" / "cli.js", "// Playwright's CLI\n")
        helpers.write(pw / "tests" / "cart.spec.ts", "test('a', async () => {});\n")
        helpers.write(self.paths.tests_dir / "Checkout.json",
                      json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
        self.p = Platform(self.paths, start_threads=False)          # nothing runs: the jobs stay queued
        self.p.settings.save({"frameworks.workspace": "ws"})
        self.p.frameworks.apply_active()
        self.p.frameworks.activate("pw")
        router = Router()
        register_routes(router, self.p)
        self.server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def call(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Requested-With": "test", **({"Content-Type": "application/json"} if data else {})}
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET", headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    def runs_list(self, extra=""):
        """What the Runs screen asks for (its history list, joblists.jobHistory)."""
        return self.call(f"/api/jobs?runs=1&limit=100{extra}")

    def test_a_run_of_a_playwright_project_from_the_runs_form_is_in_the_runs_history(self):
        self.p.store.create_job("crawl", app="shop", title="a crawl", command=["x"], params={})
        with mock.patch.object(self.p.app_data, "owned", return_value=None):
            ids = self.call("/api/run", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": 0})["jobs"]
        self.assertEqual([self.p.store.get_job(i)["kind"] for i in ids], ["suite"], "its framework's own runner")
        listed = [j["id"] for j in self.runs_list()]
        self.assertEqual(listed, ids, "listed, once")
        self.assertEqual([j["id"] for j in self.runs_list("&app=shop")], ids, "and for its application")

    def test_every_kind_of_run_is_listed_once_filtered_and_counted(self):
        store = self.p.store
        made = {kind: store.create_job(kind, app="shop", title=f"a {kind}", command=["x"], params={})
                for kind in ("run", "suite", "scenario")}
        crawl = store.create_job("crawl", app="shop", title="a crawl", command=["x"], params={})
        build = store.create_job("build", app="shop", title="a build", command=["x"], params={})
        store.update_job(made["suite"], status="FAILED")
        listed = self.runs_list()
        ids = [j["id"] for j in listed]
        self.assertEqual(sorted(ids), sorted(made.values()), "every kind of run, nothing else")
        self.assertEqual(len(ids), len(set(ids)), "no run twice")
        self.assertNotIn(crawl, ids)
        self.assertNotIn(build, ids)
        for kind, job_id in made.items():
            with self.subTest(kind=kind):
                self.assertEqual([j["kind"] for j in listed if j["id"] == job_id], [kind])
        self.assertEqual([j["id"] for j in self.runs_list("&status=FAILED")], [made["suite"]], "the status filter")
        self.assertEqual(len(self.runs_list("&status=QUEUED")), 2, "the count of a status")
        older = self.runs_list(f"&before={max(j['created_at'] for j in listed)}")
        self.assertEqual(sorted(j["id"] for j in older), sorted(made.values()), "the older pages too")
        # the one definition: the run history behind Results and Reports reads the same kinds
        self.assertEqual(run_history.KINDS, job_kinds.RUN_KINDS)
        # a list of one kind (the Activity filter, the Suite runs screen) stays that kind only
        self.assertEqual([j["id"] for j in self.call("/api/jobs?kind=suite&limit=100")], [made["suite"]])
        self.assertEqual([j["id"] for j in self.call("/api/jobs?kind=run&limit=100")], [made["run"]])

    def test_another_projects_runs_stay_in_their_project(self):
        from qeip.auth import PROJECT, PROJECT_HEADER
        self.p.projects.create("Team B", workspace=False)
        mine = self.p.store.create_job("suite", app="shop", title="ours", command=["x"], params={})
        mark = PROJECT.set("team-b")
        try:
            theirs = self.p.store.create_job("suite", title="theirs", command=["x"], params={})
        finally:
            PROJECT.reset(mark)
        self.assertEqual([j["id"] for j in self.runs_list()], [mine])
        self.assertEqual([j["id"] for j in self.runs_list("&before=9999999999")], [mine], "nor on the older pages")
        req = urllib.request.Request(f"{self.base}/api/jobs?runs=1&limit=100",
                                     headers={"X-Requested-With": "test", PROJECT_HEADER: "team-b"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            self.assertEqual([j["id"] for j in json.loads(resp.read())], [theirs], "each project its own runs")


if __name__ == "__main__":
    unittest.main()
