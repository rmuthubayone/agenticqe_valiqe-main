"""
Shared files: settings live in the data folder (never in the repository), each schedule's last run is kept
apart, and two writers of one file never lose each other's change.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_shared_files.py -v
"""

import threading
import unittest

import helpers
from qeip.store import ALL_PROJECTS
from qeip.config import Settings, read_json, update_json, write_json


class SharedFileTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_settings_are_kept_in_the_data_folder_seeded_once_from_the_repository(self):
        write_json(self.paths.config / "settings.json", {"alerts": {"days": 4}, "schedules": []})
        settings = Settings(self.paths)
        self.assertEqual(settings.file, self.paths.data / "settings.json")
        self.assertEqual(settings.get("alerts.days"), 4, "the repository's values are the starting values")
        settings.save({"alerts.days": 6})
        self.assertEqual(read_json(self.paths.config / "settings.json")["alerts"]["days"], 4,
                         "a saved setting never changes the repository's file")
        write_json(self.paths.config / "settings.json", {"alerts": {"days": 9}})
        self.assertEqual(Settings(self.paths).get("alerts.days"), 6, "seeded once, not on every start")

    def test_a_schedules_last_run_is_kept_apart_from_its_definition(self):
        settings = Settings(self.paths)
        settings.save_schedules([{"name": "nightly", "kind": "run", "time": "02:00", "days": ["Mon"],
                                  "enabled": True, "params": {}}])
        before = settings.raw()
        settings.mark_fired("nightly", "2026-11-20 02:00")
        self.assertEqual(settings.raw(), before, "running a schedule leaves settings alone")
        self.assertEqual(settings.schedules(ALL_PROJECTS)[0]["last_fired"], "2026-11-20 02:00")
        settings.save_schedules(settings.schedules(ALL_PROJECTS))
        self.assertNotIn("last_fired", settings.raw()["schedules"][0])
        self.assertEqual(settings.schedules(ALL_PROJECTS)[0]["last_fired"], "2026-11-20 02:00", "kept across an edit")

    def test_two_writers_of_one_file_never_lose_a_change(self):
        target = self.paths.data / "counter.json"
        errors = []

        def add(n):
            try:
                for _ in range(25):
                    update_json(target, lambda d: d.__setitem__(f"w{n}", d.get(f"w{n}", 0) + 1))
            except Exception as exc:                 # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=add, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(read_json(target), {f"w{n}": 25 for n in range(6)})
        self.assertEqual(sorted(p.name for p in self.paths.data.glob("counter.json.*.tmp")), [],
                         "no temporary file is left behind")


if __name__ == "__main__":
    unittest.main()
