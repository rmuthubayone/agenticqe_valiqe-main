"""ARC-50 (4): the platform settings live in the database (state document "settings"); the start-up file holds what is
needed before the database opens. Import on upgrade, the way back, an old database refused, two openers on one file.

Run (from agent/intelligence/tests, E2E_PROJECT set):
    python -m unittest test_settings_doc -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip.store import ALL_PROJECTS
from qeip import database, private_files, store as store_mod
from qeip.config import Settings, startup_path
from qeip.store import SchemaOlder, Store


class SettingsDoc(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        self.data = self.paths.data

    def old_database(self):
        with mock.patch.object(store_mod, "MIGRATIONS", [m for m in store_mod.MIGRATIONS if m[0] <= 12]), \
                mock.patch.object(store_mod, "SCHEMA_VERSION", 12):
            Store(self.paths.db).close()

    def write_old(self, body):
        (self.data / "settings.json").write_text(json.dumps(body), encoding="utf-8")

    def test_the_upgrade_imports_settings_json_once_and_the_start_up_key_goes_to_the_start_up_file(self):
        self.old_database()
        self.write_old({"alerts": {"days": 5}, "storage": {"database_url": "sqlite:///qeip.sqlite", "files_url": "x"},
                        "schedules": []})
        with self.assertRaises(SchemaOlder):
            Store(self.paths.db)
        self.assertTrue((self.data / "settings.json").exists(), "refused: nothing changed, no silent loss")
        store = Store(self.paths.db, allow_migrate=True)
        try:
            settings = Settings(self.paths, store)
            self.assertEqual(settings.get("alerts.days"), 5)
            self.assertEqual(settings.get("storage.files_url"), "x")
            self.assertEqual(settings.get("storage.database_url"), "sqlite:///qeip.sqlite")
            self.assertNotIn("database_url", (store.doc_get("settings")[0].get("storage") or {}),
                             "the start-up key is not in the database")
        finally:
            store.close()
        self.assertFalse((self.data / "settings.json").exists())
        self.assertTrue((self.data / "settings.json.migrated-to-db").exists(), "the way back")
        self.assertEqual(json.loads(startup_path(self.paths).read_text(encoding="utf-8")),
                         {"storage": {"database_url": "sqlite:///qeip.sqlite"}})

    def test_the_upgrade_imports_pending_resets_and_mfa_secrets_and_keeps_the_files_private_copies(self):
        self.old_database()
        resets = {"hash1": {"user": "ann", "expires": 9999999999}}
        mfa = {"ann": {"secret": "ABCDEFGH", "recovery": ["x"], "last_step": 3}}
        (self.data / "password_resets.json").write_text(json.dumps(resets), encoding="utf-8")
        (self.data / "mfa.secrets.json").write_text(json.dumps(mfa), encoding="utf-8")
        with self.assertRaises(SchemaOlder):
            Store(self.paths.db)
        self.assertTrue((self.data / "mfa.secrets.json").exists(), "refused: nothing was moved")
        store = Store(self.paths.db, allow_migrate=True)
        try:
            self.assertEqual(store.doc_get("password_resets")[0], resets)
            self.assertEqual(store.doc_get("mfa_secrets")[0], mfa)
        finally:
            store.close()
        for name in ("password_resets.json", "mfa.secrets.json"):
            self.assertFalse((self.data / name).exists())
            kept = self.data / (name + ".migrated-to-db")
            self.assertTrue(kept.exists())
            self.assertTrue(private_files.is_private(kept), "the kept copy is as private as the file was")

    def test_an_old_database_is_read_from_its_file_and_cannot_be_saved_to_until_upgraded(self):
        self.old_database()
        self.write_old({"alerts": {"days": 5}, "storage": {"database_url": "sqlite:///qeip.sqlite"}})
        settings = Settings(self.paths)                      # no store: the tool reads what is there, read-only
        self.assertEqual(settings.get("alerts.days"), 5)
        self.assertEqual(database.configured_url(self.paths), "sqlite:///qeip.sqlite", "the old file still tells")
        with self.assertRaises(SchemaOlder):
            settings.save({"alerts.days": 6})
        self.assertEqual(json.loads((self.data / "settings.json").read_text(encoding="utf-8"))["alerts"]["days"], 5)

    def test_a_start_up_key_is_saved_to_the_start_up_file_never_to_the_database(self):
        store = Store(self.paths.db)
        try:
            settings = Settings(self.paths, store)
            before, after = settings.save({"storage.database_url": "sqlite:///other.sqlite", "alerts.days": 3})
            self.assertEqual(after["alerts.days"], 3)
            self.assertEqual(settings.get("storage.database_url"), "sqlite:///other.sqlite")
            self.assertEqual(json.loads(startup_path(self.paths).read_text(encoding="utf-8")),
                             {"storage": {"database_url": "sqlite:///other.sqlite"}})
            self.assertNotIn("storage", store.doc_get("settings")[0])
            self.assertEqual(database.configured_url(self.paths), "sqlite:///other.sqlite")
            with mock.patch.dict(os.environ, {"QE_DATABASE_URL": "sqlite:///env.sqlite"}):
                self.assertEqual(database.configured_url(self.paths), "sqlite:///env.sqlite", "the environment wins")
        finally:
            store.close()

    def test_a_settings_object_without_a_store_reads_and_writes_the_configured_database(self):
        Settings(self.paths).save({"alerts.days": 8})
        store = Store(self.paths.db)
        try:
            self.assertEqual(Settings(self.paths, store).get("alerts.days"), 8)
        finally:
            store.close()

    def test_a_worker_and_the_portal_on_one_database_see_each_others_change(self):
        portal, worker = Store(self.paths.db), Store(self.paths.db)
        try:
            a, b = Settings(self.paths, portal), Settings(self.paths, worker)
            self.assertEqual(a.get("alerts.days"), b.get("alerts.days"))
            a.save({"alerts.days": 11})
            self.assertEqual(b.get("alerts.days"), 11, "the worker re-reads: the document's stamp changed")
            b.save({"jobs.max_minutes": 77})
            self.assertEqual(a.get("jobs.max_minutes"), 77)
            self.assertEqual(a.get("alerts.days"), 11, "neither save undid the other")
            b.save_schedules([{"name": "n", "kind": "run", "time": "02:00", "days": ["Mon"], "enabled": True,
                               "params": {}}])
            self.assertEqual(a.schedules(ALL_PROJECTS)[0]["name"], "n")
        finally:
            portal.close()
            worker.close()

    ROW = {"kind": "run", "time": "02:00", "days": ["Mon"], "enabled": True, "params": {}}

    def test_two_projects_saving_schedules_at_once_both_survive(self):
        one, two = Store(self.paths.db), Store(self.paths.db)
        try:
            a, b = Settings(self.paths, one), Settings(self.paths, two)
            a.save_project_schedules("pa", [{"name": "a1", **self.ROW}])
            original = a._change

            def other_project_saves_in_between(change):
                b.save_project_schedules("pb", [{"name": "b1", **self.ROW}])      # between a's read and write
                return original(change)
            with mock.patch.object(a, "_change", other_project_saves_in_between):
                a.save_project_schedules("pa", [{"name": "a1", **self.ROW}, {"name": "a2", **self.ROW}])
            names = sorted(x["name"] for x in a.schedules(ALL_PROJECTS))
            self.assertEqual(names, ["a1", "a2", "b1"], "neither project's rows were lost")
        finally:
            one.close()
            two.close()

    def test_the_upgrade_imports_the_data_folders_files_when_the_database_is_elsewhere(self):
        elsewhere = Path(tempfile.mkdtemp(prefix="qeip-db-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(elsewhere, ignore_errors=True))
        target = elsewhere / "other.sqlite"
        with mock.patch.object(store_mod, "MIGRATIONS", [m for m in store_mod.MIGRATIONS if m[0] <= 9]), \
                mock.patch.object(store_mod, "SCHEMA_VERSION", 9):      # before the state documents (steps 10 to 14)
            Store(target).close()                      # an old database outside the data folder
        files = {"users.json": {"ann": {"hash": "h"}}, "settings.json": {"alerts": {"days": 5}},
                 "password_resets.json": {"h1": {"user": "ann", "expires": 9999999999}},
                 "mfa.secrets.json": {"ann": {"secret": "ABC"}}, "projects.json": {"default": {"name": "Default"}}}
        for name, body in files.items():
            (self.data / name).write_text(json.dumps(body), encoding="utf-8")
        url = "sqlite:///" + target.as_posix()
        startup_path(self.paths).write_text(json.dumps({"storage": {"database_url": url}}), encoding="utf-8")
        with self.assertRaises(SchemaOlder):
            database.open_store(self.paths)
        store = database.open_store(self.paths, allow_migrate=True)
        try:
            for doc, name in (("users", "users.json"), ("settings", "settings.json"),
                              ("password_resets", "password_resets.json"), ("mfa_secrets", "mfa.secrets.json"),
                              ("projects", "projects.json")):
                self.assertEqual(store.doc_get(doc)[0], files[name], doc)
        finally:
            store.close()
        for name in files:
            self.assertFalse((self.data / name).exists(), name)
            self.assertTrue((self.data / (name + ".migrated-to-db")).exists(), name)

    def test_the_start_up_file_is_private_from_its_first_byte(self):
        with mock.patch.object(private_files, "create_empty", wraps=private_files.create_empty) as made:
            Settings(self.paths).save({"storage.database_url": "sqlite:///x.sqlite"})
        self.assertTrue(any(Path(c.args[0]).name.startswith("startup.json") for c in made.call_args_list))

    def test_a_value_taken_from_the_cache_cannot_change_it(self):
        store = Store(self.paths.db)
        try:
            s = Settings(self.paths, store)
            s.save({"catalog.resource_dirs": ["A"]})
            s.get("catalog.resource_dirs").append("B")
            self.assertEqual(s.get("catalog.resource_dirs"), ["A"])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
