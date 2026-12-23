"""GAP-91: an older database is upgraded only on purpose; a new one is created without asking."""

import contextlib
import io
import sqlite3
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import helpers
import run_platform
from qeip import store as store_mod
from qeip.api import Platform
from qeip.store import SchemaOlder, Store


def old_database(path, version=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    db.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                     f"INSERT INTO meta VALUES ('schema_version', '{version}');"
                     "CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, app TEXT, env TEXT, title TEXT,"
                     " command TEXT, params TEXT, status TEXT NOT NULL, exit_code INTEGER, created_at REAL NOT NULL,"
                     " started_at REAL, ended_at REAL, log_path TEXT, pid INTEGER, summary TEXT, started_by TEXT);")
    db.commit()
    db.close()


def version_of(path):
    db = sqlite3.connect(str(path))
    try:
        return int(db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    finally:
        db.close()


class ExplicitMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "qeip.sqlite"

    def test_an_older_database_is_refused_untouched(self):
        old_database(self.path)
        with self.assertRaises(SchemaOlder) as caught:
            Store(self.path)
        self.assertIn(str(self.path.parent), str(caught.exception))
        self.assertIn(f"older than this VALIQE's {store_mod.SCHEMA_VERSION}", str(caught.exception))
        self.assertEqual(list(self.path.parent.glob("*.bak")), [])
        self.assertEqual(version_of(self.path), 1)

    def test_a_new_database_is_created_at_the_current_version_without_asking(self):
        s = Store(self.path)
        try:
            self.assertEqual(s.schema_version(), store_mod.SCHEMA_VERSION)
        finally:
            s.close()
        s = Store(self.path)               # and reopened as it is
        s.close()

    # BUG-92
    def test_a_step_failing_half_way_leaves_the_schema_and_version_as_they_were(self):
        old_database(self.path)

        def broken(db):
            db.execute("ALTER TABLE jobs ADD COLUMN half_done TEXT")
            raise sqlite3.OperationalError("the step failed after its first change")
        steps = [(2, store_mod._m1_projects), (3, broken)]
        with mock.patch.object(store_mod, "MIGRATIONS", steps), mock.patch.object(store_mod, "SCHEMA_VERSION", 3):
            with self.assertRaises(sqlite3.OperationalError):
                Store(self.path, allow_migrate=True)
        db = sqlite3.connect(str(self.path))
        try:
            columns = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
        finally:
            db.close()
        self.assertNotIn("half_done", columns, "the half-made change was undone")
        self.assertEqual(version_of(self.path), 2, "the finished step stays, the failed one is not recorded")

    # BUG-121
    def test_a_database_with_no_version_row_is_copied_before_it_is_upgraded(self):
        old_database(self.path)
        db = sqlite3.connect(str(self.path))
        db.execute("DELETE FROM meta WHERE key = 'schema_version'")
        db.commit()
        db.close()
        s = Store(self.path, allow_migrate=True)
        try:
            self.assertEqual(s.schema_version(), store_mod.SCHEMA_VERSION)
            self.assertIsNotNone(s.last_backup)
            self.assertTrue(s.last_backup.exists(), "the copy a person can go back to")
        finally:
            s.close()

    def test_a_new_database_makes_no_copy(self):
        s = Store(self.path.parent / "fresh" / "qeip.db")
        try:
            self.assertIsNone(s.last_backup)
        finally:
            s.close()

    def test_an_older_database_gets_the_follow_on_index_when_upgraded(self):
        old_database(self.path)
        s = Store(self.path, allow_migrate=True)
        try:
            names = {r[0] for r in s._db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            self.assertIn("ix_jobs_after", names)
            plan = " ".join(str(tuple(r)) for r in s._db.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM jobs WHERE json_extract(params, '$.after_build') = ?", ("x",)))
            self.assertIn("ix_jobs_after", plan, "the follow-on lookup uses it")
        finally:
            s.close()

    def test_allow_migrate_upgrades_and_names_the_copy(self):
        old_database(self.path)
        s = Store(self.path, allow_migrate=True)
        try:
            self.assertEqual(s.schema_version(), store_mod.SCHEMA_VERSION)
            self.assertTrue(s.last_backup.exists())
        finally:
            s.close()

    def test_the_portal_start_refuses_an_older_database_and_start_with_migrate_upgrades_it(self):
        with helpers.temp_repo() as paths:
            old_database(paths.db)
            with self.assertRaises(SchemaOlder):
                Platform(paths, start_threads=False)
            self.assertEqual(version_of(paths.db), 1)
            self.assertEqual(list(paths.db.parent.glob("*.bak")), [])
            p = Platform(paths, start_threads=False, allow_migrate=True)
            try:
                self.assertEqual(p.store.schema_version(), store_mod.SCHEMA_VERSION)
            finally:
                p.close()

    def test_the_migrate_command_upgrades_and_prints_the_backup(self):
        with helpers.temp_repo() as paths:
            old_database(paths.db)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                run_platform.main(["migrate", "--data", str(paths.data)])
            self.assertIn("Backup of the old database", out.getvalue())
            self.assertEqual(version_of(paths.db), store_mod.SCHEMA_VERSION)
            self.assertEqual(len(list(paths.db.parent.glob("*.bak"))), 1)

    # ARC-50: the commands open the configured database, not always the data folder's file
    def test_the_commands_open_the_configured_database_when_it_is_outside_the_data_folder(self):
        with helpers.temp_repo() as paths, tempfile.TemporaryDirectory() as elsewhere:
            target = Path(elsewhere) / "shared.sqlite"
            old_database(target)
            with mock.patch.dict("os.environ", {"QE_DATABASE_URL": f"sqlite:///{target.as_posix()}"}):
                with self.assertRaises(SystemExit) as caught:
                    run_platform.main(["backup", "--data", str(paths.data)])
                self.assertIn("run_platform.py migrate", str(caught.exception.code), "the older configured database")
                with contextlib.redirect_stdout(io.StringIO()):
                    run_platform.main(["migrate", "--data", str(paths.data)])
            self.assertEqual(version_of(target), store_mod.SCHEMA_VERSION, "the configured database was upgraded")
            self.assertFalse(paths.db.exists(), "the data folder's default file was never made")

    def test_the_backup_command_on_an_older_database_says_to_migrate_first_and_changes_nothing(self):
        with helpers.temp_repo() as paths:
            old_database(paths.db)
            for argv in (["backup"], ["restore", "missing.zip", "--yes"]):
                with self.assertRaises(SystemExit) as caught:
                    run_platform.main(argv + ["--data", str(paths.data)])
                self.assertIn("run_platform.py migrate", str(caught.exception.code))
            self.assertEqual(version_of(paths.db), 1)
            self.assertEqual(list(paths.db.parent.glob("*.bak")), [])


class RunningPortalRechecks(unittest.TestCase):
    def test_a_job_is_refused_once_another_opener_upgraded_the_database_past_this_code(self):
        """NEW-05: the check is made when a job is created, not only when the portal opened the database."""
        from qeip.store import SCHEMA_VERSION, SchemaNewer
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            store = Store(Path(tmp) / "qeip.db")
            self.assertTrue(store.create_job("check", title="before"))
            other = sqlite3.connect(str(Path(tmp) / "qeip.db"))
            other.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
            other.commit()
            other.close()
            with self.assertRaises(SchemaNewer) as caught:
                store.create_job("check", title="after")
            self.assertIn("newer VALIQE", str(caught.exception))
            self.assertEqual(len(store.list_jobs()), 1)
            store._db.close()


if __name__ == "__main__":
    unittest.main()
