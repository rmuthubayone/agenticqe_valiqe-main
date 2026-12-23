"""NEW-56 / NEW-81: the state documents' statements in each database's queries file. SQLite is run for real (the store's
own tests cover its behaviour); PostgreSQL's statements are checked as text here and run on a real server in
test_postgresql (skipped when there is none).

Run (E2E_PROJECT set):  python -m unittest test_sql_dialect -v
"""
import tempfile
import threading
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip import db
from qeip.db import statements
from qeip.store import StateConflict, Store

SQLITE = db.load("sqlite")
POSTGRESQL = db.load("postgresql")


def text(dialect, name, **kw):
    return " ".join(dialect.compose(name, **kw)[0].split())       # the statement as the queries file writes it


class Statements(unittest.TestCase):
    def test_sqlite_keeps_todays_statements(self):
        self.assertEqual(text(SQLITE, "tx.begin_write"), "BEGIN IMMEDIATE")
        self.assertEqual(text(SQLITE, "docs.body_for_write"), "SELECT body, version FROM state_docs WHERE name = :name")
        self.assertEqual(text(SQLITE, "docs.upsert"),
                         "INSERT OR REPLACE INTO state_docs(name, body, version, updated) VALUES (:name, :body, :version, :updated)")
        self.assertEqual(text(SQLITE, "docs.lock"), "SELECT 1 WHERE :name IS NULL")       # nothing to lock

    def test_postgresql_has_no_sqlite_only_syntax(self):
        self.assertEqual(text(POSTGRESQL, "tx.begin_write"), "SELECT 1")      # the driver opens the transaction itself
        self.assertEqual(text(POSTGRESQL, "docs.version_for_write"),
                         "SELECT version FROM state_docs WHERE name = :name FOR UPDATE")
        self.assertEqual(text(POSTGRESQL, "docs.version"), "SELECT version FROM state_docs WHERE name = :name")
        up = text(POSTGRESQL, "docs.upsert")
        self.assertIn("ON CONFLICT (name) DO UPDATE SET", up)
        for name in POSTGRESQL.queries.names():
            for word in ("INSERT OR REPLACE", "IMMEDIATE", "?"):
                self.assertNotIn(word, " ".join(POSTGRESQL.queries.script(name).split()))

    def test_postgresql_locks_the_document_by_name_before_the_version_check(self):
        self.assertEqual(text(POSTGRESQL, "docs.lock"), "SELECT pg_advisory_xact_lock(hashtext(:name))")

    def test_the_two_files_name_the_same_statements(self):
        self.assertEqual(POSTGRESQL.queries.names(), SQLITE.queries.names())

    def test_the_store_asks_for_the_lock_first_and_only_postgresql_locks(self):
        for dialect, locked in ((POSTGRESQL, True), (SQLITE, False)):
            calls = []

            class Db:
                def execute(self, sql, args=()):
                    calls.append(" ".join(sql.split()))
                    return self

                def fetchone(self):
                    return None

                def commit(self):
                    pass

            fake = Store.__new__(Store)
            fake.q, fake._db = dialect, Db()
            fake._lock = threading.RLock()
            fake.doc_put("a", {"x": 1}, expect=0)
            self.assertEqual(calls[0], " ".join(dialect.build("tx.begin_write")[0].split()))
            self.assertEqual(any("advisory" in c for c in calls), locked, dialect.name)
            self.assertEqual(calls[1], " ".join(dialect.build("docs.lock", {"name": "a"})[0].split()))
            if locked:
                self.assertIn("advisory", calls[1])
                self.assertIn("FOR UPDATE", calls[2])


class SqliteStoreUsesThem(unittest.TestCase):
    def test_put_update_get_and_conflict_behave_as_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "q.sqlite")
            self.addCleanup(store.close)
            self.assertEqual(store.dialect, "sqlite")
            self.assertEqual(store.doc_put("a", {"x": 1}, expect=0), 1)
            self.assertEqual(store.doc_update("a", lambda data: {**data, "y": 2}), {"x": 1, "y": 2})
            self.assertEqual(store.doc_get("a"), ({"x": 1, "y": 2}, 2))
            with self.assertRaises(StateConflict):
                store.doc_put("a", {}, expect=1)
            store.close()


if __name__ == "__main__":
    unittest.main()
