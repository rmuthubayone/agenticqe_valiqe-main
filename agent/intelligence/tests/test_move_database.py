"""NEW-81 stage B: the move tool, an administrator's move of a SQLite data folder's database into an empty PostgreSQL
database (qeip/move_database.py).

The refusals that need no server run everywhere; the moves run on the real PostgreSQL of the test machine (see
pg_helpers.py: skipped without psycopg and QE_TEST_POSTGRES_SECRETS).

Run:  python -m unittest test_move_database -v
"""
import json
import os
import sqlite3
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
import pg_helpers
from qeip import database
from qeip.db import postgresql_connection as pgc
from qeip.move_database import MOVED_SUFFIX, MoveRefused, move
from qeip.store import SCHEMA_VERSION, Store

TOOLS = {"QE_POSTGRES_BIN": os.environ.get(pg_helpers.BIN_ENV, "")}


def installation(case):
    """The paths of a data folder with a SQLite database that holds a bit of every table."""
    repo = helpers.temp_repo()
    paths = repo.__enter__()
    case.addCleanup(repo.__exit__, None, None, None)
    store = Store(paths.db, state_folder=paths.data)
    job = store.create_job("build", app="shop", params={"after_build": None}, command=["a"])
    store.update_job(job, status="DONE", summary={"n": 1}, spec={"w": 1})
    for i in range(7):
        store.audit("act", f"t{i}", after={"i": i, "text": "café naïve"}, actor="a")
    store.event("k", "m", app="shop", ref={"job": job})
    store.add_rows("model_calls", [{"job_id": job, "agent": "x", "calls": 2, "reused": 1, "seconds": 1.5}])
    store.add_rows("step_outcomes", [{"job_id": job, "test": "t", "step_no": n, "result": "PASS"} for n in range(1, 6)])
    store.doc_put("settings", {"a": {"b": [1, 2]}}, expect=0)
    store.request_minutes_add([("p", 10, 1, 2, 3, 4)])
    store.measure_add("default", 5.5, "shop", job, ["t"], 2, {"k": 1})
    store.kpi_append("k", {"at": 1, "v": 2}, keep=10)
    store.session_add("h", "u", None, time.time() + 100)
    store.login_set("u", 3.5)
    store.close()
    return paths


def sqlite_rows(file):
    """{table: sorted rows} of a SQLite file, read only."""
    conn = sqlite3.connect(f"file:{Path(file).as_posix()}?mode=ro", uri=True)
    try:
        out = {}
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        for name in names:
            out[name] = sorted(map(repr, conn.execute(f"SELECT * FROM {name}").fetchall()))
        return out
    finally:
        conn.close()


class Refusals(unittest.TestCase):
    """What the tool refuses before it touches anything (no server needed)."""

    def test_no_sqlite_database_means_nothing_to_move(self):
        with helpers.temp_repo() as paths:
            with self.assertRaises(MoveRefused) as caught:
                move(paths, "postgresql://u@h/d", say=lambda t: None)
            self.assertIn("nothing to move", str(caught.exception))

    def test_no_driver_is_said_with_how_to_install_it(self):
        paths = installation(self)
        with mock.patch.object(database, "find_driver", return_value=None):
            with self.assertRaises(MoveRefused) as caught:
                move(paths, "postgresql://u:topsecret@h/d", say=lambda t: None)
        self.assertIn(".[postgres]", str(caught.exception))
        self.assertNotIn("topsecret", str(caught.exception))
        self.assertTrue(Path(paths.db).is_file())

    def test_no_address_says_what_to_set_and_a_wrong_one_is_refused(self):
        paths = installation(self)
        with mock.patch.dict(os.environ, {"QE_DATABASE_URL": ""}):
            with self.assertRaises(MoveRefused) as caught:
                move(paths, None, say=lambda t: None)
        self.assertIn("storage.database_url", str(caught.exception))
        with mock.patch.object(database, "find_driver", return_value="psycopg"):
            with self.assertRaises(MoveRefused) as caught:
                move(paths, "mysql://u@h/d", say=lambda t: None)
        self.assertIn("not a PostgreSQL address", str(caught.exception))

    def test_it_refuses_while_the_sqlite_file_is_open_in_another_process(self):
        paths = installation(self)
        holder = sqlite3.connect(str(paths.db), timeout=0.1)
        self.addCleanup(holder.close)
        holder.execute("BEGIN IMMEDIATE")                       # a writer: what a running portal or a job is
        with mock.patch.object(database, "find_driver", return_value="psycopg"):
            with self.assertRaises(MoveRefused) as caught:
                move(paths, "postgresql://u@h/d", say=lambda t: None)
        self.assertIn("open in another process", str(caught.exception))
        holder.rollback()

    def test_a_password_on_the_command_line_is_refused(self):
        import run_platform
        paths = installation(self)
        with self.assertRaises(SystemExit) as caught:
            run_platform.main(["move-database", "--to", "postgresql://u:pw@h/d", "--data", str(paths.data)])
        self.assertIn("do not put the password", str(caught.exception))
        self.assertTrue(Path(paths.db).is_file())

    def test_the_checksum_does_not_depend_on_the_order_of_the_rows(self):
        from qeip.move_database import _digest
        rows = [(1, "a", 1.5, None), (2, "b", 2.5, "x")]
        self.assertEqual(_digest(rows), _digest(list(reversed(rows))))
        self.assertNotEqual(_digest(rows), _digest([(1, "a", 1.5, None), (2, "b", 2.5, "y")]))


class Moves(pg_helpers.PostgresCase):
    def server_tables(self, url):
        conn = pgc.connect(url)
        try:
            return pgc.tables(conn)
        finally:
            conn.close()

    def test_a_dry_run_checks_and_counts_and_writes_nothing_anywhere(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        said = []
        before = sqlite_rows(paths.db)
        result = move(paths, url, dry_run=True, say=said.append, bin_dir=TOOLS["QE_POSTGRES_BIN"])
        self.assertTrue(result["dry_run"])
        self.assertEqual((result["tables"]["audit"], result["tables"]["step_outcomes"]), (7, 5))
        self.assertTrue(any("would copy audit: 7 rows" in line for line in said))
        self.assertTrue(any("Dry run" in line for line in said))
        self.assertEqual(self.server_tables(url), [], "a dry run makes no table")
        self.assertTrue(Path(paths.db).is_file())
        self.assertFalse((Path(paths.data) / "startup.json").exists())
        self.assertFalse((Path(paths.data) / database.SECRETS_FILE).exists())
        self.assertEqual(sqlite_rows(paths.db), before)

    def test_it_refuses_a_target_that_is_not_empty_an_old_schema_and_unreachable_servers(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        conn = pgc.connect(url)
        conn.execute("CREATE TABLE somebody_elses (x int)")
        conn.commit()
        conn.close()
        with self.assertRaises(MoveRefused) as caught:
            move(paths, url, say=lambda t: None)
        self.assertIn("is not empty", str(caught.exception))
        self.assertTrue(Path(paths.db).is_file())
        down = url.replace(":5432/", ":1/", 1)
        with self.assertRaises(MoveRefused) as caught:
            move(paths, down, say=lambda t: None)
        self.assertIn("cannot reach", str(caught.exception))
        self.assertNotIn(pg_helpers.password(), str(caught.exception))
        lite = sqlite3.connect(str(paths.db))
        lite.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
        lite.commit()
        lite.close()
        fresh, _ = pg_helpers.make_schema(self)
        with self.assertRaises(MoveRefused) as caught:
            move(paths, fresh, say=lambda t: None)
        self.assertIn("upgrade it first", str(caught.exception))
        self.assertEqual(self.server_tables(fresh), [])

    def test_a_move_copies_everything_verifies_it_and_only_then_switches(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        before = sqlite_rows(paths.db)
        said = []
        result = move(paths, url, say=said.append, bin_dir=TOOLS["QE_POSTGRES_BIN"])
        self.assertIn("Verified: every table", " ".join(said))
        self.assertIn("Verified: the audit chain (7 rows)", " ".join(said))
        self.assertFalse(Path(paths.db).exists(), "the SQLite file is out of the way")
        kept = Path(result["kept"])
        self.assertIn(MOVED_SUFFIX, kept.name)
        self.assertEqual(sqlite_rows(kept), before, "the SQLite file is kept as it was")
        startup = json.loads((Path(paths.data) / "startup.json").read_text(encoding="utf-8"))
        self.assertEqual(startup["storage"]["database"], "postgresql")
        self.assertNotIn(pg_helpers.password(), json.dumps(startup))
        secret = json.loads((Path(paths.data) / database.SECRETS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(secret["password"], pg_helpers.password())
        self.assertNotIn(pg_helpers.password(), " ".join(said) + json.dumps(result))
        with mock.patch.dict(os.environ, {"QE_DATABASE_URL": "", **TOOLS}):
            store = database.open_store(paths)                  # the way the portal opens it from now on
        self.addCleanup(store.close)
        self.assertEqual((store.dialect, store.schema_version()), ("postgresql", SCHEMA_VERSION))
        self.assertEqual(store.verify_audit(full=True)["rows"], 7)
        self.assertEqual(store.doc_get("settings")[0], {"a": {"b": [1, 2]}})
        self.assertEqual([r["step_no"] for r in store.rows("step_outcomes", order="step_no")], [1, 2, 3, 4, 5])
        self.assertEqual(store.kpi_rows(["k"])["k"][0]["v"], 2)
        self.assertEqual(store.measures("default")[0]["fixes"], 2)
        self.assertEqual(store.get_job(store.rows("jobs")[0]["id"])["summary"], {"n": 1})
        store.event("after the move", "m")                       # the identity counters were reset past the copied ids
        store.audit("later", "t", actor="a")
        self.assertTrue(store.verify_audit(full=True)["ok"])
        self.assertEqual(len(store.rows("events")), 2)
        self.assertEqual(store.rows("audit")[0]["action"], "later")

    def test_a_failed_verification_leaves_the_installation_on_sqlite_and_the_server_empty(self):
        from qeip import move_database
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        before = sqlite_rows(paths.db)
        real = move_database._checksum

        def wrong(dialect, conn, table, keys):
            return real(dialect, conn, table, keys) if dialect.name == "sqlite" else "0" * 64

        with mock.patch.object(move_database, "_checksum", side_effect=wrong):
            with self.assertRaises(MoveRefused) as caught:
                move(paths, url, say=lambda t: None, bin_dir=TOOLS["QE_POSTGRES_BIN"])
        self.assertIn("checksum differs", str(caught.exception))
        self.assertTrue(Path(paths.db).is_file())
        self.assertEqual(sqlite_rows(paths.db), before)
        self.assertFalse((Path(paths.data) / "startup.json").exists(), "the settings were not switched")
        self.assertEqual(self.server_tables(url), [], "what was copied is taken out again")
        with mock.patch.dict(os.environ, {"QE_DATABASE_URL": ""}):
            self.assertEqual(database.resolve("", paths)[0], "sqlite")

    def test_a_failure_while_copying_leaves_the_installation_on_sqlite_too(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        with mock.patch.object(pgc.Connection, "executemany", side_effect=pgc.driver().Error("disk full")):
            with self.assertRaises(pgc.driver().Error):
                move(paths, url, say=lambda t: None, bin_dir=TOOLS["QE_POSTGRES_BIN"])
        self.assertTrue(Path(paths.db).is_file())
        self.assertEqual(self.server_tables(url), [])
        self.assertFalse((Path(paths.data) / "startup.json").exists())

    def test_a_failure_while_switching_puts_the_file_and_the_settings_back(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        startup = Path(paths.data) / "startup.json"
        secret = Path(paths.data) / database.SECRETS_FILE
        startup.write_bytes(b'{"keep":   {"me": 1}}')                 # odd spacing: only the exact bytes come back
        secret.write_bytes(b'{"password": "old"}')
        for fail_with_secret in (True, False):
            if not fail_with_secret:
                secret.unlink()
            with mock.patch.object(database, "open_store", side_effect=MoveRefused("the server vanished")):
                with self.assertRaises(MoveRefused):
                    move(paths, url, say=lambda t: None, bin_dir=TOOLS["QE_POSTGRES_BIN"])
            self.assertTrue(Path(paths.db).is_file(), "the SQLite file is back under its name")
            self.assertEqual(startup.read_bytes(), b'{"keep":   {"me": 1}}')
            if fail_with_secret:
                self.assertEqual(secret.read_bytes(), b'{"password": "old"}')
            else:
                self.assertFalse(secret.exists(), "a password file that did not exist is removed again")

    def test_a_failure_to_write_the_choice_leaves_no_password_file_behind(self):
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        real = database._write_private

        def fail_on_startup(path, text):
            if Path(path).name == "startup.json":
                raise OSError("disk full")
            real(path, text)

        with mock.patch.object(database, "_write_private", side_effect=fail_on_startup):
            with self.assertRaises(OSError):
                move(paths, url, say=lambda t: None, bin_dir=TOOLS["QE_POSTGRES_BIN"])
        self.assertFalse((Path(paths.data) / database.SECRETS_FILE).exists())
        self.assertTrue(Path(paths.db).is_file())

    def test_the_command_dry_runs_from_the_environment_address(self):
        import run_platform
        paths = installation(self)
        url, _ = pg_helpers.make_schema(self)
        with mock.patch.dict(os.environ, {"QE_DATABASE_URL": url, **TOOLS}):
            self.assertEqual(run_platform.main(["move-database", "--data", str(paths.data), "--dry-run"]), 0)
        self.assertTrue(Path(paths.db).is_file())
        self.assertEqual(self.server_tables(url), [])


if __name__ == "__main__":
    unittest.main()
