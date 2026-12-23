"""
Workspaces (ARC-01): a project made with a workspace of its own keeps its test cases, applications, page scans,
the pipeline's files and its per-test records in data/workspaces/<id>/, apart from every other project; a
project without one (Default, and projects from before workspaces) keeps the agent's shared folders.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_workspaces.py -v
"""

import os
import subprocess
import sys
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform
from qeip.auth import PROJECT
from qeip.config import read_json, write_json
from test_testcases import with_pipeline_code

REPO = Path(__file__).resolve().parents[3]


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        helpers.write(self.paths.crawl_configs / "templates" / "new_application.json", {"workers": 3})
        helpers.write(self.paths.tests_dir / "shared_test" / "test_case.json",
                      {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        self.p = Platform(self.paths, start_threads=False)
        self.team = self.p.projects.create("Team W", "")
        self.shared = self.p.projects.create("Team S", "", workspace=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def within(self, pid):
        test = self

        class _In:
            def __enter__(self):
                self.mark = PROJECT.set(pid)
                return test.paths

            def __exit__(self, *exc):
                PROJECT.reset(self.mark)

        return _In()

    def test_a_new_project_gets_a_workspace_of_its_own(self):
        root = self.paths.data / "workspaces" / self.team["id"]
        self.assertEqual(self.team["workspace"], f"workspaces/{self.team['id']}")
        self.assertIsNone(self.team["apps"], "every application in its own workspace is the project's")
        for sub in ("input/test_cases", "input/pages", "crawl_configs", "generated", "output", "data"):
            self.assertTrue((root / sub).is_dir(), sub)
        self.assertEqual(self.shared["workspace"], "")
        self.assertEqual(self.shared["apps"], [], "a project sharing the folders starts with no applications")
        self.assertFalse(self.p.projects.get("default").get("workspace"), "Default keeps the shared folders")

    def test_the_folders_follow_the_requests_project(self):
        root = (self.paths.data / "workspaces" / self.team["id"]).resolve()
        agent = self.paths.agent
        for pid in (None, "default", self.shared["id"]):
            with self.within(pid) as paths:
                self.assertEqual(paths.tests_dir, agent / "input" / "test_cases", pid)
                self.assertEqual(paths.crawl_configs, agent / "crawl_configs", pid)
                self.assertEqual(paths.project_data, paths.data, pid)
        with self.within(self.team["id"]) as paths:
            self.assertEqual(paths.tests_dir, root / "input" / "test_cases")
            self.assertEqual(paths.scans_dir, root / "input" / "pages")
            self.assertEqual(paths.crawl_configs, root / "crawl_configs")
            self.assertEqual(paths.generated, root / "generated")
            self.assertEqual(paths.crawl_out, root / "output" / "crawl")
            self.assertEqual(paths.project_data, root / "data")
            self.assertEqual(self.p.commands.tests_dir(), root / "input" / "test_cases")
            self.assertEqual(self.p.commands.test_cases(), [], "the shared folder's tests are not this project's")
            self.assertEqual(paths.shared_configs, agent / "crawl_configs")

    def test_applications_are_those_of_the_workspace_and_share_the_defaults(self):
        with self.within(self.team["id"]):
            self.assertEqual(self.p.apps.names(), [])
            self.p.apps.create("portal", "https://portal.example.com/") if hasattr(self.p.apps, "create") else \
                write_json(self.paths.crawl_configs / "portal.json", {"app": "portal", "start_url": "https://portal.example.com/"})
            self.assertEqual(self.p.apps.names(), ["portal"])
            self.assertEqual(self.p.apps.template().get("workers"), 3, "the template is the shared one")
            defaults, _, _ = self.p.crawl_config._defaults({})
            self.assertEqual(defaults, {"frame_exclude_patterns": ["x"]}, "defaults.json is the shared one")
        self.assertNotIn("portal", self.p.apps.names(everything=True), "the shared folder never sees it")
        with self.within("default"):
            self.assertIn("demo", self.p.apps.names())

    def test_per_test_records_are_kept_in_the_workspace(self):
        with self.within(self.team["id"]) as paths:
            self.p.apps.create("portal", "https://portal.example.com/")
            self.p.app_data.assign("w_test", "portal")
            self.assertEqual(read_json(paths.project_data / "test_apps.json"), {"w_test": "portal"})
            self.assertEqual(self.p.test_data.root, paths.project_data / "test_data")
            self.assertEqual(self.p.flakiness.file, paths.project_data / "quarantine.json")
            self.assertEqual(self.p.test_cases.versions_root, paths.project_data / "versions" / "test_cases")
        self.assertNotIn("w_test", read_json(self.paths.data / "test_apps.json", {}) or {})

    def test_a_job_works_in_its_projects_workspace(self):
        with self.within(self.team["id"]):
            env = self.p._project_env()
        self.assertEqual(env.get("QE_WORKSPACE"), str((self.paths.data / "workspaces" / self.team["id"]).resolve()))
        for pid in ("default", self.shared["id"]):
            with self.within(pid):
                self.assertNotIn("QE_WORKSPACE", self.p._project_env(), pid)

    def test_a_workspace_outside_the_workspaces_folder_is_ignored(self):
        data = self.p.store.doc_get("projects")[0]
        data[self.shared["id"]]["workspace"] = "../../.."
        self.p.store.doc_put("projects", data)
        self.assertIsNone(self.p.projects.workspace_root(self.shared["id"]))
        with self.within(self.shared["id"]) as paths:
            self.assertEqual(paths.tests_dir, paths.agent / "input" / "test_cases")

    def test_the_pipeline_reads_its_folders_from_QE_WORKSPACE(self):
        code = ("import workspace; print(workspace.workspace_dir()); import state_home; print(state_home.shared_crawl_configs())")
        src = REPO / "agent" / "src"
        env = {k: v for k, v in os.environ.items() if k != "QE_WORKSPACE"}
        plain = subprocess.run([sys.executable, "-c", code], cwd=src, env=env, capture_output=True, text=True)
        self.assertEqual(plain.stdout.split("\n")[0], str(REPO / "agent"), plain.stderr)
        own = str(self.paths.data / "workspaces" / self.team["id"])
        moved = subprocess.run([sys.executable, "-c", code], cwd=src, env={**env, "QE_WORKSPACE": own},
                               capture_output=True, text=True)
        lines = moved.stdout.split("\n")
        self.assertEqual(lines[0], str(Path(own).resolve()), moved.stderr)
        self.assertEqual(lines[1], str(REPO / "agent" / "crawl_configs"), "the shared defaults stay")


if __name__ == "__main__":
    unittest.main()
