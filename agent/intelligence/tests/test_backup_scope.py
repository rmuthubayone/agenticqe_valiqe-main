"""GAP-97: every data folder is classed as backed up, rebuildable or not kept; user-made content is backed up and an
unknown folder is included."""

import json
import unittest
import zipfile

import helpers
from qeip.api import Platform


def put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class BackupScope(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        self.p = Platform(self.paths, start_threads=False)
        self.addCleanup(self.p.close)

    def names(self, row):
        with zipfile.ZipFile(self.p.backups.folder / row["name"]) as z:
            return set(z.namelist()), json.loads(z.read("manifest.json"))

    def test_each_class_in_a_temp_data_folder(self):
        d, a = self.paths.data, self.paths.agent
        for kept in ("test_data", "versions", "scenarios", "step_words", "overrides", "recorder_profiles", "by_project"):
            put(d / kept / "one.json")
        for made_again in ("page_scans", "crawl_graphs", "crawl_health", "builds", "recordings"):
            put(d / made_again / "one.json")
        put(d / "logs" / "a.log")
        put(d / "brand_new_folder" / "mine.json")
        put(a / "src" / "test_data.json", "{}")
        put(a / "src" / "action_catalog.json", "{}")
        put(a / "output" / "data" / "t1.json", "{}")
        put(a / "output" / "pages" / "page.ts", "x")
        names, manifest = self.names(self.p.backups.create("ann"))
        for kept in ("test_data", "versions", "scenarios", "step_words", "overrides", "recorder_profiles", "by_project"):
            self.assertIn(f"data/{kept}/one.json", names)
        for made_again in ("page_scans", "crawl_graphs", "crawl_health", "builds", "recordings", "logs"):
            self.assertNotIn(f"data/{made_again}/one.json" if made_again != "logs" else "data/logs/a.log", names)
        self.assertIn("data/brand_new_folder/mine.json", names, "an unknown folder is included")
        for f in ("src/test_data.json", "src/action_catalog.json", "output/data/t1.json"):
            self.assertIn(f"agent/{f}", names)
        self.assertNotIn("agent/output/pages/page.ts", names)
        classes = {r["path"]: r["class"] for r in manifest["scope"]}
        self.assertEqual(classes["data/page_scans"], "rebuildable")
        self.assertEqual(classes["data/test_data"], "backed up")
        self.assertEqual(classes["data/brand_new_folder"], "backed up")
        self.assertEqual(classes["data/logs"], "not kept")

    def test_earlier_crawl_backups_are_left_out_unless_the_setting_asks_for_them(self):    # BUG-124
        a = self.paths.agent
        put(a / "input" / "test_cases" / "t1" / "test_case.json", "{}")
        put(a / "input" / "crawl_backups" / "demo" / "site.json", "[]")
        names, manifest = self.names(self.p.backups.create("ann"))
        self.assertIn("agent/input/test_cases/t1/test_case.json", names)
        self.assertNotIn("agent/input/crawl_backups/demo/site.json", names)
        self.assertEqual({r["path"]: r["class"] for r in manifest["scope"]}["agent/input/crawl_backups"], "rebuildable")
        self.p.settings.save({"backup.include_crawl_backups": True})
        names, _ = self.names(self.p.backups.create("ann"))
        self.assertIn("agent/input/crawl_backups/demo/site.json", names)

    def test_a_job_is_not_started_on_a_nearly_full_disk(self):    # BUG-124
        from collections import namedtuple
        from unittest import mock
        usage = namedtuple("usage", "total used free")
        with mock.patch("qeip.platform.shutil.disk_usage", return_value=usage(10**12, 10**12 - 50 * 2**20, 50 * 2**20)):
            message = self.p._disk_too_full()
            self.assertIn("50 MB free", message)
            self.p.settings.save({"jobs.min_free_mb": 0})
            self.assertIsNone(self.p._disk_too_full(), "0 turns the check off")
            self.p.settings.save({"jobs.min_free_mb": 40})
            self.assertIsNone(self.p._disk_too_full())

    def test_the_backups_list_says_what_is_and_is_not_included(self):
        self.assertTrue(any(r["class"] == "rebuildable" for r in self.p.backups.scope()))
        self.assertTrue(any(r["class"] == "backed up" for r in self.p.backups.scope()))


if __name__ == "__main__":
    unittest.main()
