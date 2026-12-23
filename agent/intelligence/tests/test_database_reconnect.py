"""
NEW-314: a lost connection to the database server is found, put aside and opened again; the portal never needs a
restart by hand after the server restarted or an idle connection was dropped.

No server is needed: a fake driver stands in for psycopg (connections that break when the "server" restarts or goes
down, a transaction's work kept until commit), so nothing here connects anywhere.

Run (from agent/intelligence/tests):  python -m unittest test_database_reconnect -v
"""
import sqlite3
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
from qeip.db import postgresql_connection as pgc
from qeip.store import READERS, Store

URL = "postgresql://svc@db.example:5432/valiqe"
LOCK = "pg_advisory_lock_shared"


class Error(Exception):
    pass


class OperationalError(Error):
    pass


class Cursor:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.description = None

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def executemany(self, sql, rows):
        for row in rows:
            self.raw.execute(sql, row)


class Server:
    """What the fake server keeps: whether it answers, its restarts, the connections tried and the statements saved."""

    def __init__(self):
        self.up, self.generation, self.tries, self.saved, self.kwargs = True, 0, 0, [], []
        self.drop_at_commit = False

    def restart(self):
        """Every open connection is broken; what they had not committed is gone."""
        self.generation += 1

    def driver(self):
        server = self

        def connect(**kw):
            server.tries += 1
            server.kwargs.append(kw)
            if not server.up:
                raise OperationalError('connection to server at "db.example", port 5432 failed: Connection refused')
            return Raw(server, kw.get("autocommit", False))
        return types.SimpleNamespace(connect=connect, Error=Error, OperationalError=OperationalError)


class Raw:
    """A driver connection: closed / broken as psycopg 3 has them."""

    def __init__(self, server, autocommit):
        self.server, self.autocommit, self.generation = server, autocommit, server.generation
        self.closed = self.broken = False
        self.pending = []

    def _alive(self):
        if self.closed:
            raise OperationalError("the connection is closed")
        if self.broken or self.generation != self.server.generation or not self.server.up:
            self.broken = True
            raise OperationalError("consuming input failed: server closed the connection unexpectedly")

    def execute(self, sql, params=None):
        self._alive()
        if sql.startswith("FAIL"):
            raise Error("syntax error")
        if self.autocommit:
            self.server.saved.append(sql)
        else:
            self.pending.append(sql)
        return Cursor([pgc.Row((1,), ["value"])])

    def cursor(self):
        cur = Cursor()
        cur.raw = self
        return cur

    def commit(self):
        self._alive()
        if self.server.drop_at_commit:
            self.broken = True
            raise OperationalError("server closed the connection unexpectedly")
        self.server.saved.extend(self.pending)
        self.pending = []

    def rollback(self):
        self._alive()
        self.pending = []

    def close(self):
        self.closed = True


class FakeDriver(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.clock = [1000.0]
        patches = [mock.patch.object(pgc, "driver", self.server.driver), mock.patch.object(pgc, "_now", lambda: self.clock[0]),
                   mock.patch.dict(pgc._DOWN, clear=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def work(self):
        """The statements saved, the writer's advisory lock left out."""
        return [s for s in self.server.saved if LOCK not in s]


class TheWriter(FakeDriver):
    def test_a_writer_lost_between_transactions_is_opened_again_with_its_lock(self):
        db = pgc.connect(URL)
        self.server.restart()
        db.execute("INSERT a")
        db.commit()
        self.assertEqual(self.server.tries, 2, "opened again")
        self.assertEqual(self.work(), ["INSERT a"], "the first statement of the transaction ran once, on the new connection")
        self.assertEqual(sum(LOCK in s for s in self.server.saved), 2, "the new connection holds the advisory lock too")

    def test_a_half_done_transaction_is_never_continued_or_run_again(self):
        db = pgc.connect(URL)
        db.execute("INSERT a")
        self.server.restart()
        with self.assertRaises(OperationalError) as said:
            db.execute("INSERT b")
        self.assertIn("not saved", str(said.exception))
        db.rollback()                                   # what a caller does after an error: no new error from it
        self.assertEqual(self.work(), [], "neither a nor b was saved, and b was not run again on its own")
        db.execute("INSERT c")                          # the next change starts afresh
        db.commit()
        self.assertEqual(self.work(), ["INSERT c"])

    def test_a_commit_after_the_connection_was_lost_says_the_change_was_not_saved(self):
        db = pgc.connect(URL)
        db.execute("INSERT a")
        self.server.restart()
        db.raw.broken = True                            # found broken by the keepalive, before the commit
        with self.assertRaises(OperationalError) as said:
            db.commit()
        self.assertIn("not saved", str(said.exception))
        self.assertEqual(self.work(), [])

    def test_a_connection_lost_while_saving_is_not_saved_again(self):
        db = pgc.connect(URL)
        db.execute("INSERT a")
        self.server.drop_at_commit = True
        with self.assertRaises(OperationalError) as said:
            db.commit()
        self.assertIn("not known", str(said.exception))
        self.server.drop_at_commit = False
        db.execute("SELECT 1")
        db.commit()
        self.assertEqual(self.work(), ["SELECT 1"], "the change of the lost commit was not run a second time")

    def test_a_statement_that_fails_on_a_live_connection_is_rolled_back_not_retried(self):
        db = pgc.connect(URL)
        db.execute("INSERT a")
        with self.assertRaises(Error):
            db.execute("FAIL")
        db.commit()
        self.assertEqual(self.work(), [], "the transaction was rolled back at once, as before")
        self.assertEqual(self.server.tries, 1, "no new connection for an ordinary error")

    def test_a_connection_closed_on_purpose_is_not_opened_again(self):
        db = pgc.connect(URL)
        db.close()
        with self.assertRaises(OperationalError):
            db.execute("SELECT 1")
        self.assertEqual(self.server.tries, 1)

    def test_many_rows_at_once_follow_the_same_rule(self):
        db = pgc.connect(URL)
        self.server.restart()
        db.executemany("INSERT r", [{"a": 1}, {"a": True}])
        db.commit()
        self.assertEqual(self.work(), ["INSERT r", "INSERT r"], "the batch, first in its transaction, ran once")

    def test_tcp_keepalives_are_asked_for_and_the_address_can_set_them(self):
        pgc.connect(URL + "?keepalives_idle=30", reader=True)
        kw = self.server.kwargs[-1]
        self.assertEqual(kw["keepalives"], 1)
        self.assertEqual(kw["keepalives_idle"], "30", "the address's own value")
        self.assertIn("keepalives_interval", kw)
        self.assertIn("keepalives_count", kw)

    def test_after_compacting_a_lost_connection_is_opened_again_for_the_next_change(self):
        def names(db):                                  # the table names, read through the connection as tables() does
            db.execute("SELECT table_name FROM information_schema.tables")
            return ["runs"]
        db = pgc.connect(URL)
        with mock.patch.object(pgc, "tables", names):
            self.assertTrue(pgc.compact(db))
        self.assertIn("VACUUM runs", self.work(), "compacting itself still runs")
        self.assertFalse(db.raw.autocommit, "the connection is back in transactions")
        self.server.restart()
        db.execute("INSERT x")                          # nothing was in progress: a new connection, not 'not saved'
        db.commit()
        self.assertEqual(self.work()[-1], "INSERT x")
        self.assertEqual(self.server.tries, 2, "opened again")


class AServerThatStaysDown(FakeDriver):
    def test_a_clear_error_at_once_a_bounded_wait_between_tries_and_back_when_the_server_is(self):
        db = pgc.connect(URL)
        self.server.up = False
        with self.assertRaises(OperationalError) as said:
            db.execute("SELECT 1")
        self.assertIn("cannot be reached", str(said.exception))
        self.assertIn("db.example:5432/valiqe", str(said.exception))
        self.assertIn("tries again on the next request by itself", str(said.exception))
        tries = self.server.tries
        with self.assertRaises(OperationalError):
            db.execute("SELECT 1")
        self.assertEqual(self.server.tries, tries, "refused at once inside the wait: no request waits on the server")
        waits = []
        for _ in range(6):
            waits.append(pgc._DOWN["db.example:5432/valiqe"]["wait"])
            self.clock[0] += 60
            with self.assertRaises(OperationalError):
                db.execute("SELECT 1")
        self.assertEqual(waits[:4], [0.5, 1.0, 2.0, 4.0], "the wait doubles")
        self.assertEqual(max(waits), pgc.RECONNECT["longest_wait"], "and is bounded")
        self.server.up = True
        self.clock[0] += 60
        db.execute("INSERT back")
        db.commit()
        self.assertEqual(self.work(), ["INSERT back"])
        self.assertNotIn("db.example:5432/valiqe", pgc._DOWN, "the wait ends with the server back")

    def test_the_password_never_appears_in_the_error(self):
        server = self.server

        def connect(**kw):
            server.tries += 1
            raise OperationalError(f"password authentication failed ({kw.get('password')})")
        with mock.patch.object(pgc, "driver", lambda: types.SimpleNamespace(connect=connect, Error=Error,
                                                                             OperationalError=OperationalError)):
            with self.assertRaises(OperationalError) as said:
                pgc.connect("postgresql://svc:pw-s3cret@db.example:5432/valiqe")
        self.assertNotIn("pw-s3cret", str(said.exception))


class Readers(FakeDriver):
    def test_a_read_on_a_lost_reader_is_run_again_on_a_new_connection(self):
        reader = pgc.connect(URL, reader=True)
        self.server.restart()
        self.assertEqual(reader.execute("SELECT 1").fetchall(), [(1,)])
        self.assertEqual(self.server.tries, 2)


class Pool(FakeDriver):
    """The store's pool of readers (store.py), its readers on the fake server; the writer is a SQLite file."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "qeip.sqlite")
        self.addCleanup(self.store.close)
        made = types.SimpleNamespace(connect=lambda target, reader=False: pgc.connect(URL, reader=reader),
                                     lost=pgc.lost)
        real = self.store.q.connection
        p = mock.patch.object(self.store.q, "connection",
                              type("Readers", (), {"__getattr__": lambda s, n: getattr(made, n, None) or getattr(real, n)})())
        p.start()
        self.addCleanup(p.stop)

    def pooled(self):
        return list(self.store._readers.queue)

    def test_a_reader_lost_for_good_is_closed_not_put_back_and_a_new_one_works_later(self):
        self.store.meta_get("x")
        first = self.pooled()
        self.assertEqual(len(first), 1)
        self.server.up = False
        with self.assertRaises(OperationalError):
            self.store.meta_get("x")
        self.assertEqual(self.pooled(), [], "the lost reader is not handed out again")
        self.assertTrue(first[0].raw.closed)
        self.assertEqual(self.store._made_readers, 0, "its place in the pool is free again")
        self.server.up = True
        self.clock[0] += 60
        self.store.meta_get("x")
        self.assertEqual(len(self.pooled()), 1)

    def test_failed_opens_never_use_up_the_pool(self):
        self.server.up = False
        for _ in range(READERS + 2):
            self.clock[0] += 60
            with self.assertRaises(OperationalError):
                self.store.meta_get("x")
        self.assertEqual(self.store._made_readers, 0)
        self.server.up = True
        self.clock[0] += 60
        started = time.monotonic()
        self.store.meta_get("x")
        self.assertLess(time.monotonic() - started, 5, "a new reader at once: no wait for a place that never frees")
        self.assertEqual(len(self.pooled()), 1)


class SqliteUnchanged(unittest.TestCase):
    def test_a_sqlite_reader_is_never_taken_for_lost_and_goes_back_to_the_pool(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "qeip.sqlite")
            try:
                store.meta_get("x")
                store.meta_get("x")
                self.assertEqual(len(store._readers.queue), 1)
                self.assertIsInstance(store._readers.queue[0], sqlite3.Connection)
                self.assertEqual(store._made_readers, 1)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
