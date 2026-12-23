"""
Moving a project from before workspaces into a workspace of its own (ARC-01 stage 2): the preview lists what
goes and changes nothing; the move does what the preview showed, keeps a backup, and puts everything back when
it fails.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_workspace_move.py -v
"""

import unittest
from unittest import mock

import helpers
from qeip.api import Platform
from qeip.auth import PROJECT
from qeip.config import read_json, write_json
from qeip.workspace_move import MoveRefused
from test_testcases import with_pipeline_code


class WorkspaceMoveTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = paths = self._repo.__enter__()
        with_pipeline_code(paths)
        cfg = paths.crawl_configs
        write_json(cfg / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/",
                                       "credentials_file": "shop.secrets.json"})
        write_json(cfg / "shop.secrets.json", {"buyer": {"password": "x"}})
        write_json(cfg / "shop_admin.json", {"app": "shop_admin", "start_url": "https://admin.example.com/"})
        tc = paths.tests_dir
        step = {"objective": "o", "steps": [{"step": 1, "action": "Open https://shop.example.com/"}]}
        write_json(tc / "Shop" / "buy.json", step)
        write_json(tc / "Shop" / "buy.decisions.json", {"kept": True})
        write_json(tc / "admin_check" / "test_case.json",
                   {"objective": "o", "steps": [{"step": 1, "action": "Open https://admin.example.com/"}]})
        crawl = paths.crawl_out
        for folder in ("shop", "shop.history", "shop_admin"):
            write_json(crawl / folder / "run_summary.json", {"pages": 1})
        write_json(paths.sessions / "shop_buyer.json", {"cookies": []})
        write_json(paths.sessions / "shop_admin_root.json", {"cookies": []})
        write_json(paths.generated / "buy" / "run_report.json", {"test": "buy"})
        write_json(paths.output / "pages" / "buy.json", {"pages": []})
        write_json(paths.output / "pages" / "buy_more.json", {"pages": []})
        write_json(paths.data / "test_apps.json", {"buy": "shop", "admin_check": "shop_admin"})
        write_json(paths.data / "quarantine.json", {"buy": {"reason": "r"}})
        write_json(paths.data / "versions" / "test_cases" / "buy" / "1.json", {"v": 1})
        write_json(paths.data / "test_data" / "buy.json", {"edits": {}})
        self.p = Platform(paths, start_threads=False)
        self.team = self.p.projects.create("Team S", "", workspace=False)
        self.p.projects.update(self.team["id"], apps=["shop"])
        self.pid = self.team["id"]
        self.ws = paths.data / "workspaces" / self.pid

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_the_preview_lists_what_goes_and_changes_nothing(self):
        plan = self.p.workspace_move.preview(self.pid)
        self.assertEqual(plan["blocked"], [])
        moved = {(i["kind"], i["from"].replace("\\", "/").split("/")[-1]) for i in plan["items"]}
        for expected in [("application", "shop.json"), ("application", "shop.secrets.json"),
                         ("page scans", "shop"), ("page scans", "shop.history"),
                         ("sign-in session", "shop_buyer.json"), ("test case", "buy.json"),
                         ("test case", "buy.decisions.json"), ("build files", "buy"), ("build files", "buy.json"),
                         ("records", "buy"), ("records", "buy.json")]:
            self.assertIn(expected, moved)
        names = {n for _, n in moved}
        for other in ("shop_admin.json", "shop_admin", "shop_admin_root.json", "admin_check", "buy_more.json"):
            self.assertNotIn(other, names, "the longest application name wins; another test's files stay")
        self.assertEqual(plan["tests"], ["buy"])
        self.assertEqual(plan["records"], {"test_apps.json": ["buy"], "quarantine.json": ["buy"]})
        self.assertTrue(self.paths.crawl_configs.joinpath("shop.json").exists(), "nothing moved")
        self.assertFalse(self.ws.exists(), "no workspace yet")
        self.assertEqual(self.p.workspace_move.preview(self.pid)["fingerprint"], plan["fingerprint"])

    def test_default_and_shared_applications_are_blocked(self):
        self.assertTrue(self.p.workspace_move.preview("default")["blocked"])
        other = self.p.projects.create("Team T", "", workspace=False)
        self.p.projects.update(other["id"], apps=["shop"])
        plan = self.p.workspace_move.preview(self.pid)
        self.assertTrue(any("Team T" in b for b in plan["blocked"]), plan["blocked"])
        with self.assertRaises(MoveRefused):
            self.p.workspace_move.move(self.pid, plan["fingerprint"])

    def test_the_move_does_what_the_preview_showed_and_keeps_a_backup(self):
        plan = self.p.workspace_move.preview(self.pid)
        with self.assertRaises(MoveRefused):
            self.p.workspace_move.move(self.pid, "another")
        done = self.p.workspace_move.move(self.pid, plan["fingerprint"], actor="ann")
        project = self.p.projects.get(self.pid)
        self.assertEqual(project["workspace"], f"workspaces/{self.pid}")
        self.assertIsNone(project["apps"], "every application in its workspace is the project's")
        self.assertTrue((self.ws / "crawl_configs" / "shop.json").is_file())
        self.assertTrue((self.ws / "crawl_configs" / "shop.secrets.json").is_file())
        self.assertTrue((self.ws / "input" / "test_cases" / "Shop" / "buy.json").is_file())
        self.assertTrue((self.ws / "output" / "crawl" / "shop.history" / "run_summary.json").is_file())
        self.assertTrue((self.ws / "generated" / "buy" / "run_report.json").is_file())
        self.assertEqual(read_json(self.ws / "data" / "test_apps.json"), {"buy": "shop"})
        self.assertEqual(read_json(self.paths.data / "test_apps.json"), {"admin_check": "shop_admin"})
        self.assertFalse((self.paths.crawl_configs / "shop.json").exists(), "moved, not copied")
        self.assertTrue((self.paths.crawl_configs / "shop_admin.json").exists())
        backup = self.paths.resolve(done["backup"])
        manifest = read_json(backup / "manifest.json")
        self.assertEqual(len(manifest["items"]), done["moved"])
        self.assertTrue(all(i["backup"] for i in manifest["items"] if i["op"] == "move"))
        mark = PROJECT.set(self.pid)
        try:
            self.assertEqual(self.p.apps.names(), ["shop"])
            self.assertEqual([t["name"] for t in self.p.commands.test_cases()], ["buy"])
        finally:
            PROJECT.reset(mark)
        mark = PROJECT.set("default")
        try:
            self.assertNotIn("shop", self.p.apps.names())
            self.assertNotIn("buy", [t["name"] for t in self.p.commands.test_cases()])
        finally:
            PROJECT.reset(mark)

    def test_a_failed_move_puts_everything_back(self):
        plan = self.p.workspace_move.preview(self.pid)
        with mock.patch.object(self.p.projects, "give_workspace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.p.workspace_move.move(self.pid, plan["fingerprint"])
        self.assertTrue((self.paths.crawl_configs / "shop.json").is_file())
        self.assertTrue((self.paths.tests_dir / "Shop" / "buy.json").is_file())
        self.assertTrue((self.paths.generated / "buy" / "run_report.json").is_file())
        self.assertEqual(read_json(self.paths.data / "test_apps.json"), {"buy": "shop", "admin_check": "shop_admin"})
        self.assertFalse((self.ws / "crawl_configs" / "shop.json").exists())
        self.assertFalse(self.p.projects.get(self.pid)["workspace"])
        self.assertEqual(self.p.workspace_move.preview(self.pid)["fingerprint"], plan["fingerprint"])

    def test_a_running_job_stops_the_move(self):
        plan = self.p.workspace_move.preview(self.pid)
        with mock.patch.object(self.p.store, "active_jobs", return_value=[{"id": 1}]):
            with self.assertRaises(MoveRefused):
                self.p.workspace_move.move(self.pid, plan["fingerprint"])
        self.assertTrue((self.paths.crawl_configs / "shop.json").is_file())


if __name__ == "__main__":
    unittest.main()
