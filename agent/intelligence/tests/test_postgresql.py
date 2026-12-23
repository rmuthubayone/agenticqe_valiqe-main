"""NEW-81 stage B: the platform's database on a real PostgreSQL server.

Every test makes its own schema in the test database and drops it at the end. They are skipped when psycopg is not
installed or QE_TEST_POSTGRES_SECRETS names no secrets file (see pg_helpers.py). Run with the Python that has psycopg:

    set QE_TEST_POSTGRES_SECRETS=<file>   (and QE_TEST_POSTGRES_BIN=<folder of pg_dump> when it is not on the PATH)
    python -m unittest test_postgresql -v
"""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on sys.path)
import pg_helpers
from qeip import database, db
from qeip.db import postgresql_connection as pgc
from qeip.store import SCHEMA_VERSION, SchemaOlder, StateConflict, Store


def open_store(case, url=None, folder=None, **kw):
    """A Store on a fresh schema (or on `url`), its data folder in a temp folder, closed when the test ends."""
    if url is None:
        url, _ = pg_helpers.make_schema(case)
    if folder is None:
        folder = Path(tempfile.mkdtemp(prefix="qeip-pg-"))
        case.addCleanup(shutil.rmtree, folder, True)
    store = Store(url, state_folder=folder, dialect="postgresql", **kw)
    case.addCleanup(store.close)
    return store, url, folder


def raw(case, url):
    """A plain driver connection on the schema of `url`, for what a test must do behind the store's back."""
    import psycopg
    conn = psycopg.connect(pg_helpers.base_url(), autocommit=True)
    schema = url.split("schema=")[1]
    conn.execute(f"SET search_path TO {schema}")
    case.addCleanup(conn.close)
    return conn


class Schema(pg_helpers.PostgresCase):
    def test_a_new_database_is_made_by_the_migrations_at_the_current_version(self):
        store, url, folder = open_store(self)
        self.assertEqual(store.schema_version(), SCHEMA_VERSION)
        names = pgc.tables(store._db)
        for table in ("jobs", "audit", "events", "state_docs", "request_minutes", "learning_measures", "sessions", "meta",
                      "kpi_history", "user_logins", "stage_outcomes", "step_outcomes", "model_calls", "artifacts"):
            self.assertIn(table, names)
        jobs = pgc.columns(store._db, "jobs")
        for column in ("spec", "claimed_by", "lease_until", "finish_pending", "project"):
            self.assertIn(column, jobs)
        kind = store._db.execute("SELECT data_type FROM information_schema.columns WHERE table_schema = current_schema() "
                                 "AND table_name = 'jobs' AND column_name = 'lease_until'").fetchone()[0]
        self.assertEqual(kind, "double precision")             # a REAL added by a migration is not a 6-digit float
        self.assertFalse(folder.joinpath("qeip.database").exists(), "no file is made for a server database")

    def test_opening_it_again_changes_nothing_and_two_openers_can_share_it(self):
        first, url, folder = open_store(self)
        first.create_job("build", app="a")
        second, _, _ = open_store(self, url=url, folder=folder)
        self.assertEqual([j["app"] for j in second.list_jobs()], ["a"])
        self.assertEqual(second.schema_version(), SCHEMA_VERSION)

    def test_an_older_database_is_refused_then_upgraded_on_purpose_with_a_copy_first(self):
        url, _ = pg_helpers.make_schema(self)
        folder = Path(tempfile.mkdtemp(prefix="qeip-pg-"))
        self.addCleanup(shutil.rmtree, folder, True)
        dialect = db.load("postgresql")
        conn = dialect.connection.connect(url)
        dialect.run_script(conn, "schema.create")
        dialect.run(conn, "meta.set", {"key": "schema_version", "value": "1"})
        conn.commit()
        conn.close()
        with self.assertRaises(SchemaOlder):
            Store(url, state_folder=folder, dialect="postgresql")
        store = Store(url, allow_migrate=True, state_folder=folder, dialect="postgresql")
        self.addCleanup(store.close)
        self.assertEqual(store.schema_version(), SCHEMA_VERSION)
        self.assertTrue(store.last_backup and store.last_backup.is_file(), "a pg_dump copy is made before the upgrade")
        self.assertIsNone(dialect.connection.integrity_problem(store.last_backup))
        self.assertIn("claimed_by", pgc.columns(store._db, "jobs"))

    def test_the_driver_error_type_is_the_drivers_own(self):
        import psycopg
        self.assertIs(pgc.Error, psycopg.Error)
        store, _, _ = open_store(self)
        with self.assertRaises(pgc.Error):
            store._db.execute("SELECT * FROM no_such_table")
        self.assertEqual(store.schema_version(), SCHEMA_VERSION, "a failed statement does not poison the connection")


class Jobs(pg_helpers.PostgresCase):
    def queued(self, store, n, app="a"):
        ids = []
        for i in range(n):
            job = store.create_job("run", app=app, params={"i": i})
            store.update_job(job, spec={"cmd": ["x", i]})
            ids.append(job)
            time.sleep(0.002)
        return ids

    def test_create_update_get_list_and_the_follow_on_lookup(self):
        store, _, _ = open_store(self)
        build = store.create_job("build", app="shop", params={"x": 1}, command=["a", "b"])
        follow = store.create_job("run", app="shop", params={"after_build": build})
        store.update_job(build, status="DONE", exit_code=0, summary={"n": 3}, ended_at=12.5)
        got = store.get_job(build)
        self.assertEqual((got["status"], got["exit_code"], got["summary"], got["params"], got["command"]),
                         ("DONE", 0, {"n": 3}, {"x": 1}, ["a", "b"]))
        self.assertEqual([j["id"] for j in store.jobs_after(build)], [follow])
        self.assertEqual([j["id"] for j in store.active_jobs()], [follow])
        self.assertEqual({j["id"] for j in store.list_jobs(app="shop")}, {build, follow})
        self.assertEqual([j["id"] for j in store.list_jobs(status="DONE")], [build])
        self.assertEqual(len(store.list_jobs(project="default")), 2)
        self.assertEqual(len(store.list_jobs(project="other")), 0)
        with self.assertRaises(ValueError):
            store.update_job(build, nope=1)

    def test_a_job_is_claimed_with_a_lease_and_the_lease_is_kept_lost_and_finished(self):
        store, _, _ = open_store(self)
        (job,) = self.queued(store, 1)
        claimed = store.claim_job("w1", 30, now=1000.0)
        self.assertEqual((claimed["id"], claimed["status"], claimed["claimed_by"], claimed["lease_until"]),
                         (job, "RUNNING", "w1", 1030.0))
        self.assertIsNone(store.claim_job("w2", 30, now=1001.0))
        self.assertTrue(store.heartbeat(job, "w1", 30, now=1010.0))
        self.assertFalse(store.heartbeat(job, "w2", 30, now=1010.0))
        self.assertEqual(store.requeue_expired(now=1020.0), [])
        self.assertEqual(store.requeue_expired(now=1050.0), [job])
        self.assertEqual(store.get_job(job)["status"], "QUEUED")
        self.assertFalse(store.heartbeat(job, "w1", 30, now=1051.0), "a lost lease is not extended")
        again = store.claim_job("w2", 30, now=1060.0)
        self.assertEqual(again["claimed_by"], "w2")
        self.assertFalse(store.finish_claimed(job, "w1", "DONE", 0), "not this worker's job any more")
        self.assertTrue(store.finish_claimed(job, "w2", "DONE", 0, summary={"ok": True}))
        self.assertEqual(store.get_job(job)["status"], "DONE")
        self.assertEqual(store.take_finished(), [job])
        self.assertEqual(store.take_finished(), [], "each finished job is returned once")

    def test_a_claim_in_progress_is_skipped_not_waited_for_on_a_second_connection(self):
        """Two stores are two connections: while the first holds its claim open, the second's claim does not wait
        for the locked rows (SKIP LOCKED) - it finds nothing, and takes the next job after the first commits."""
        first, url, folder = open_store(self)
        second, _, _ = open_store(self, url=url, folder=folder)
        a, b = self.queued(first, 2)
        inside, release = threading.Event(), threading.Event()
        got = {}

        def slow_accept(job, running):
            inside.set()
            self.assertTrue(release.wait(20))
            return True

        worker = threading.Thread(target=lambda: got.setdefault("first", first.claim_job("w1", 60, accept=slow_accept)))
        worker.start()
        self.assertTrue(inside.wait(20))
        other = threading.Thread(target=lambda: got.setdefault("second", ("done", second.claim_job("w2", 60))))
        other.start()
        other.join(10)
        self.assertFalse(other.is_alive(), "the second claim waited for the locked rows instead of skipping them")
        self.assertEqual(got["second"], ("done", None))
        release.set()
        worker.join(20)
        self.assertEqual(got["first"]["id"], a)
        self.assertEqual(second.claim_job("w2", 60)["id"], b)

    def test_many_claimers_on_two_connections_never_take_a_job_twice(self):
        first, url, folder = open_store(self)
        second, _, _ = open_store(self, url=url, folder=folder)
        ids = set(self.queued(first, 24))
        taken, lock = [], threading.Lock()
        deadline = time.time() + 60

        def work(store, name):
            while time.time() < deadline:
                job = store.claim_job(name, 300)
                if job is None:
                    with lock:
                        if len(taken) >= len(ids):
                            return
                    time.sleep(0.01)
                    continue
                with lock:
                    taken.append(job["id"])

        threads = [threading.Thread(target=work, args=(s, f"w{i}")) for i, s in enumerate((first, second, first, second))]
        [t.start() for t in threads]
        [t.join(70) for t in threads]
        self.assertEqual(sorted(taken), sorted(ids))
        self.assertEqual(len(taken), len(set(taken)))


class Audit(pg_helpers.PostgresCase):
    def test_the_chain_is_written_and_verified_and_a_changed_row_is_found(self):
        store, url, folder = open_store(self)
        for i in range(5):
            store.audit("act", f"t{i}", before=None, after={"i": i}, actor="a")
        store.audit("sign_in_failed", "x", actor="anon", chained=False)
        full = store.verify_audit(full=True)
        self.assertEqual((full["ok"], full["rows"], full["keyed"]), (True, 5, 5))
        again = store.verify_audit()
        self.assertEqual((again["ok"], again.get("mode")), (True, "incremental"))
        store.audit("act", "t5", actor="a")
        self.assertEqual(store.verify_audit()["rows"], 1, "only the rows after the checkpoint are read")
        raw(self, url).execute("UPDATE audit SET target = 'changed' WHERE target = 't2'")
        bad = store.verify_audit(full=True)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["why"], "the row was changed")
        self.assertEqual(store.prune_unchained(["sign_in_failed"], time.time() + 5), 1)

    def test_rows_with_filters_and_the_merged_feed(self):
        store, _, _ = open_store(self)
        store.audit("sign_in_failed", "typed-name", after={"address": "1.2.3.4", "x": 1}, actor="typed-name")
        store.audit("other", "t", actor="u")
        job = store.create_job("build", app="shop", title="T")
        store.audit("job_started", job, actor="u")
        store.event("job_finished", "done", ref={"job": job})
        store.event("note", "hello World", app="shop")
        total, rows = store.feed([("audit", [db.condition("feed.audit_job_folded")]),
                                  ("event", [db.condition("feed.event_job_folded")]), ("job", None)], 50, 0, "(unknown)")
        self.assertEqual(total, len(rows))
        types = sorted((r["type"], r["action"]) for r in rows)
        self.assertIn(("job", "build"), types)
        self.assertIn(("event", "note"), types)
        self.assertNotIn(("event", "job_finished"), types)           # shown through its job (json guard, jsonb read)
        self.assertNotIn(("audit", "job_started"), types)
        failed = next(r for r in rows if r["action"] == "sign_in_failed")
        self.assertEqual((failed["actor"], failed["target"]), ("(unknown)", "(unknown)"))
        self.assertEqual(failed["after"], {"x": 1}, "the address is not shown")
        some, page = store.feed([("event", {"kind": "note"})], 1, 0, "x")
        self.assertEqual((some, len(page)), (1, 1))
        self.assertEqual([r["message"] for r in store.rows("events", {"message": db.search("HELLO")})], ["hello World"])
        self.assertEqual(len(store.rows("events", {"app": db.equals_or_null("shop")})), 2)
        self.assertEqual(len(store.project_events("default")), 2)
        self.assertEqual(store.ledger_counts()["events"]["count"], 2)

    def test_ledger_rows_take_booleans_and_json_and_unknown_columns_are_refused(self):
        store, _, _ = open_store(self)
        job = store.create_job("build")
        store.add_rows("model_calls", [{"job_id": job, "agent": "a", "calls": 2, "reused": True, "detail": {"k": [1]}}])
        row = store.rows("model_calls")[0]
        self.assertEqual((row["reused"], row["detail"]), (1, {"k": [1]}))
        with self.assertRaises(ValueError):
            store.add_rows("model_calls", [{"nope": 1}])
        self.assertEqual(len(store.job_rows("model_calls", "default")), 1)
        self.assertEqual(store.delete_rows("model_calls", {"job_id": job}), 1)


class Documents(pg_helpers.PostgresCase):
    def test_put_update_get_and_the_version_conflict(self):
        store, _, _ = open_store(self)
        self.assertEqual(store.doc_get("a", {"d": 1}), ({"d": 1}, 0))
        self.assertEqual(store.doc_put("a", {"x": 1}, expect=0), 1)
        self.assertEqual(store.doc_update("a", lambda data: {**data, "y": 2}), {"x": 1, "y": 2})
        self.assertEqual(store.doc_get("a"), ({"x": 1, "y": 2}, 2))
        with self.assertRaises(StateConflict):
            store.doc_put("a", {}, expect=1)
        self.assertEqual(store.doc_version("a"), 2)
        self.assertGreater(store.doc_stamp("a")[2], 0)

    def test_two_connections_updating_one_document_lose_no_update(self):
        first, url, folder = open_store(self)
        second, _, _ = open_store(self, url=url, folder=folder)
        first.doc_put("count", {"n": 0}, expect=0)

        def bump(store):
            for _ in range(15):
                store.doc_update("count", lambda data: {"n": data["n"] + 1})

        threads = [threading.Thread(target=bump, args=(s,)) for s in (first, second, first, second)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(first.doc_get("count"), ({"n": 60}, 61))

    def test_two_connections_creating_the_same_document_one_wins_and_the_other_is_told(self):
        first, url, folder = open_store(self)
        second, _, _ = open_store(self, url=url, folder=folder)
        results = []
        barrier = threading.Barrier(2)

        def create(store, mark):
            barrier.wait()
            try:
                results.append(store.doc_put("new", {"by": mark}, expect=0))
            except StateConflict:
                results.append("conflict")

        threads = [threading.Thread(target=create, args=(s, m)) for s, m in ((first, "a"), (second, "b"))]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        self.assertEqual(sorted(map(str, results)), ["1", "conflict"])
        self.assertEqual(first.doc_get("new")[1], 1)

    def test_the_old_state_files_are_imported_once_while_the_database_is_made(self):
        url, _ = pg_helpers.make_schema(self)
        folder = Path(tempfile.mkdtemp(prefix="qeip-pg-"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "users.json").write_text(json.dumps({"u": {"name": "u"}}), encoding="utf-8")
        store = Store(url, state_folder=folder, dialect="postgresql")
        self.addCleanup(store.close)
        self.assertEqual(store.doc_get("users")[0], {"u": {"name": "u"}})
        self.assertTrue((folder / "users.json.migrated-to-db").is_file())


class Everything(pg_helpers.PostgresCase):
    def test_requests_per_minute_are_added_up_and_worked_out_in_the_database(self):
        store, _, _ = open_store(self)
        store.request_minutes_add([("p", 100, 5, 1, 0, 0), ("q", 100, 2, 0, 1, 0), ("p", 101, 9, 3, 2, 1)])
        store.request_minutes_add([("p", 100, 1, 1, 0, 0)])                  # the same person-minute: counts add up
        span = store.request_minutes_span()
        self.assertEqual((span["first"], span["last"], span["n"]), (100, 101, 3))
        stats = store.request_stats(100, 102, limit=8)
        self.assertEqual((stats["n"], stats["busiest_own"], stats["busiest_background"]), (3, 9, 3))
        self.assertEqual((stats["refused_own"], stats["refused_background"], stats["over_limit"]), (3, 1, 1))
        self.assertEqual(stats["p95_own"], 9)
        self.assertEqual(stats["people"][0]["person"], "p")
        self.assertEqual([r["person"] for r in store.request_rows("own", 100, 102, 8, least=6)], ["p", "p"])
        self.assertEqual(len(store.request_rows("over", 100, 102, 8)), 1)
        self.assertEqual(len(store.request_rows("refused", 100, 102, 8)), 2)
        self.assertEqual(store.prune_request_minutes(101), 2)
        with self.assertRaises(RuntimeError):
            with mock.patch.object(store, "_x", side_effect=[None, RuntimeError("x")]):
                store.request_minutes_add([("a", 1, 1, 0, 0, 0), ("b", 1, 1, 0, 0, 0)])

    def test_learning_measures(self):
        store, _, _ = open_store(self)
        store.measure_add("p", 10.5, "shop", "J1", ["t1", "t2"], 3, {"on": {"x": 1}})
        store.measure_add("p", 11.5, "shop", "J2", ["t1"], None, {"off": 1})
        store.measure_add("q", 12.5, None, None, [], 0, {})
        mine = store.measures("p")
        self.assertEqual([m["job_id"] for m in mine], ["J2", "J1"])
        self.assertEqual(mine[1]["tests"], ["t1", "t2"])
        self.assertEqual(mine[1]["body"], {"on": {"x": 1}})
        self.assertIsNone(mine[0]["fixes"])
        self.assertEqual(store.measure_get("p", mine[1]["id"])["fixes"], 3)
        self.assertIsNone(store.measure_get("q", mine[1]["id"]), "another project's measure is not readable")
        self.assertEqual(store.measure_of_job("p", "J1"), mine[1]["id"])

    def test_sessions_logins_kpi_and_meta(self):
        store, _, _ = open_store(self)
        now = time.time()
        store.session_add("h1", "ann", "proj", now + 100)
        store.session_add("h2", "ann", None, now + 100)
        store.session_add("h3", "bob", None, now - 1)                        # expired: purged by the next add
        store.session_add("h4", "bob", None, now + 100)
        self.assertIsNone(store.session_get("h3"))
        self.assertEqual(store.session_get("h1")["user"], "ann")
        store.session_update("h1", project="other", last_seen=now + 1)
        self.assertEqual(store.session_get("h1")["project"], "other")
        self.assertEqual(store.session_activity()["ann"][0], 2)
        store.session_drop(user="ann", keep="h2")
        self.assertIsNone(store.session_get("h1"))
        self.assertIsNotNone(store.session_get("h2"))
        store.session_drop("h2")
        store.login_set("ann", 5.5)
        store.login_set("ann", 6.5)
        self.assertEqual(store.logins(), {"ann": 6.5})
        store.login_drop("ann")
        self.assertEqual(store.logins(), {})
        for i in range(5):
            store.kpi_append("k", {"at": i, "v": i}, keep=3)
        self.assertEqual([r["v"] for r in store.kpi_rows(["k"])["k"]], [2, 3, 4])
        store.meta_set("a", 1)
        store.meta_set("a", 2)
        self.assertEqual(store.meta_get("a"), "2")

    def test_the_identity_counter_continues_after_rows_with_their_own_ids(self):
        store, _, _ = open_store(self)
        store._db.execute("INSERT INTO events(id, ts, kind) VALUES (50, 1.0, 'k')")
        store._db.commit()
        pgc.bulk_load_done(store._db, "events")
        store.event("k2", "m")
        self.assertEqual(max(r["id"] for r in store.rows("events")), 51)

    def test_upkeep_and_the_in_use_check(self):
        store, url, _ = open_store(self)
        store.optimize()
        self.assertTrue(store.compact())
        self.assertTrue(pgc.in_use(url), "an open store holds the advisory lock")
        store.close()
        self.assertFalse(pgc.in_use(url))


class NullOrdering(pg_helpers.PostgresCase):
    def test_a_null_sorts_as_it_does_in_sqlite_going_up_and_going_down(self):
        lite_folder = Path(tempfile.mkdtemp(prefix="qeip-pg-"))
        self.addCleanup(shutil.rmtree, lite_folder, True)
        lite = Store(lite_folder / "q.sqlite")
        self.addCleanup(lite.close)
        server, _, _ = open_store(self)
        rows = [{"test": "a", "step_no": 2}, {"test": "b", "step_no": None}, {"test": "c", "step_no": 1},
                {"test": "d", "step_no": None}, {"test": "e", "step_no": 3}]
        for store in (lite, server):
            store.add_rows("step_outcomes", rows)
        for order in ("step_no", "step_no asc", "step_no desc", "step_no, test desc", "step_no desc, test"):
            same = lambda store: [r["test"] for r in store.rows("step_outcomes", order=order)]
            self.assertEqual(same(server), same(lite), order)
        self.assertEqual([r["test"] for r in server.rows("step_outcomes", order="step_no, test")][:2], ["b", "d"])
        self.assertEqual([r["test"] for r in server.rows("step_outcomes", order="step_no desc, test")][-2:], ["b", "d"])


class NoOpenTransactions(pg_helpers.PostgresCase):
    def test_nothing_leaves_the_write_connection_idle_in_a_transaction(self):
        """A connection that stays in a transaction after a read holds locks (a restore or a migration in another process
        would wait for it) and keeps the server from cleaning up: every store call ends its transaction."""
        from psycopg.pq import TransactionStatus
        store, _, _ = open_store(self)
        job = store.create_job("run", app="a")
        store.update_job(job, spec={"x": 1})
        store.audit("a", "t", actor="u")
        store.event("k", "m")
        calls = [store.schema_version, store.check_schema_current, store.ledger_counts, store.audit_keys,
                 lambda: store.verify_audit(full=True), lambda: store.verify_audit(),
                 lambda: store.claim_job("w", 30), lambda: store.requeue_expired(), store.take_finished,
                 lambda: store.doc_put("d", {"a": 1}), lambda: store.doc_update("d", lambda data: data),
                 lambda: store.kpi_append("k", {"at": 1}, 5), lambda: store.kpi_import({"z": [{"at": 1}]}, 5),
                 lambda: store.rows("events"), lambda: store.meta_get("x")]
        for call in calls:
            call()
            self.assertEqual(store._db.raw.info.transaction_status, TransactionStatus.IDLE, getattr(call, "__name__", ""))


class BackupAndRestore(pg_helpers.PostgresCase):
    def test_a_copy_is_made_while_in_use_and_put_back_into_the_same_schema(self):
        store, url, folder = open_store(self)
        a = store.create_job("build", app="a")
        store.event("k", "m")
        file = folder / "copy.pgdump"
        store.backup_to(file)
        self.assertIsNone(pgc.integrity_problem(file))
        b = store.create_job("build", app="b")
        store.event("k2", "m2")
        store.audit("x", "y", actor="a")
        epoch = store.epoch
        store.restore_from(file)
        self.assertEqual([j["id"] for j in store.list_jobs()], [a])
        self.assertEqual(len(store.rows("events")), 1)
        self.assertEqual(store.rows("audit"), [])
        self.assertEqual(store.epoch, epoch + 1)
        self.assertIsNone(store.get_job(b))
        store.event("k3", "m3")                                              # the identity counter works after a restore
        self.assertEqual(len(store.rows("events")), 2)
        schema = url.split("schema=")[1]
        owner_check = raw(self, url).execute("SELECT count(*) FROM information_schema.schemata WHERE schema_name = %s",
                                             (schema,)).fetchone()[0]
        self.assertEqual(owner_check, 1, "the schema itself was not dropped")

    def test_a_damaged_copy_fails_the_integrity_check_and_is_not_restored(self):
        store, _, folder = open_store(self)
        file = folder / "bad.pgdump"
        file.write_bytes(b"this is not a dump")
        self.assertTrue(pgc.integrity_problem(file))
        with self.assertRaises(pgc.DumpError):
            store.restore_from(file)
        self.assertEqual(store.schema_version(), SCHEMA_VERSION)

    def test_missing_client_tools_are_said_plainly_with_what_to_set(self):
        store, _, folder = open_store(self)
        empty = Path(tempfile.mkdtemp(prefix="qeip-pg-"))
        self.addCleanup(shutil.rmtree, empty, True)
        pgc.configure(empty)
        self.addCleanup(pg_helpers.configure_tools)
        with self.assertRaises(pgc.ToolMissing) as caught:
            store.backup_to(folder / "x.pgdump")
        self.assertIn("storage.postgres_bin", str(caught.exception))
        self.assertIn(str(empty), str(caught.exception))
        pgc.configure("")
        with mock.patch.object(pgc.shutil, "which", return_value=None):
            with self.assertRaises(pgc.ToolMissing) as caught:
                pgc.find_tool("pg_dump")
        self.assertIn("PATH", str(caught.exception))
        self.assertTrue(pgc.integrity_problem(folder / "x.pgdump"), "a missing tool or file is a problem, not a pass")

    def test_the_password_reaches_the_tools_only_through_the_environment_and_never_a_log(self):
        store, url, folder = open_store(self)
        secret = pg_helpers.password()
        seen = []
        real = pgc.subprocess.run

        def spy(command, **kw):
            seen.append((list(command), dict(kw.get("env") or {})))
            return real(command, **kw)

        with mock.patch.object(pgc.subprocess, "run", side_effect=spy):
            store.backup_to(folder / "c.pgdump")
            store.restore_from(folder / "c.pgdump")
            pgc.integrity_problem(folder / "c.pgdump")
        self.assertGreaterEqual(len(seen), 3)
        for command, env in seen:
            self.assertFalse([x for x in command if secret in x], "the password is on a command line")
            self.assertFalse([x for x in command if "postgresql://" in x], "an address is on a command line")
            if env:                                     # the calls that reach the server get it in their own environment
                self.assertEqual(env.get("PGPASSWORD"), secret)
        self.assertTrue(any(env.get("PGPASSWORD") == secret for _, env in seen))
        # a failure's message holds no password either
        bad = folder / "bad.pgdump"
        bad.write_bytes(b"nope")
        try:
            store.restore_from(bad)
        except pgc.DumpError as exc:
            self.assertNotIn(secret, str(exc))
        self.assertNotIn(secret, database.describe(url))
        for log in folder.rglob("*.log"):
            self.assertNotIn(secret, log.read_text(encoding="utf-8", errors="replace"))


class WholePlatform(pg_helpers.PostgresCase):
    """The portal itself, its backup screen and its housekeeping, on PostgreSQL."""

    def test_the_platform_starts_on_the_address_and_backs_up_and_restores_through_its_screens(self):
        from qeip.platform import Platform
        url, _ = pg_helpers.make_schema(self)
        with helpers.temp_repo() as paths:
            self.assertFalse(Path(paths.db).exists())
            env = {"QE_DATABASE_URL": url, "QE_POSTGRES_BIN": os.environ.get(pg_helpers.BIN_ENV, "")}
            with mock.patch.dict(os.environ, env):
                platform = Platform(paths, start_threads=False)
                try:
                    self.assertEqual(platform.store.dialect, "postgresql")
                    self.assertFalse(Path(paths.db).exists(), "no SQLite file is made")
                    job = platform.store.create_job("build", app="shop")
                    row = platform.backups.create("test")
                    manifest = platform.backups._manifest(platform.backups.path_of(row["name"]))
                    self.assertEqual(manifest["database"], "postgresql")
                    import zipfile
                    with zipfile.ZipFile(platform.backups.path_of(row["name"])) as z:
                        self.assertIn("database/qeip.pgdump", z.namelist())
                    other = platform.store.create_job("build", app="later")
                    platform.backups.restore(row["name"], "test", confirm=row["name"])
                    self.assertEqual([j["id"] for j in platform.store.list_jobs()], [job])
                    self.assertIsNone(platform.store.get_job(other))
                    report = {"errors": [], "removed": {}}
                    platform.housekeeping._database(time.time(), report)
                    self.assertEqual(report["errors"], [])
                    self.assertTrue(list((paths.backups / "db").glob("qeip-*.pgdump")))
                    database_area = [x for x in platform.housekeeping.usage()["areas"] if x["area"] == "database"][0]
                    self.assertEqual(database_area["path"], "the database server")
                finally:
                    platform.close()

    def test_a_backup_of_one_database_kind_is_refused_by_the_other(self):
        from qeip.backup import Backups
        url, _ = pg_helpers.make_schema(self)
        with helpers.temp_repo() as paths:
            lite = Store(Path(paths.data) / "x.sqlite", state_folder=paths.data)
            self.addCleanup(lite.close)
            made = Backups(paths, lite).create("test")
            server, _, _ = open_store(self, url=url, folder=Path(paths.data))
            with self.assertRaises(ValueError) as caught:
                Backups(paths, server).restore(made["name"], "test", confirm=made["name"])
            self.assertIn("sqlite database but this installation uses postgresql", str(caught.exception))

    def test_the_rollback_after_an_upgrade_puts_the_copy_back_into_the_server_database(self):
        from qeip import upgrade
        url, _ = pg_helpers.make_schema(self)
        with helpers.temp_repo() as paths:
            store, _, _ = open_store(self, url=url, folder=Path(paths.data))
            kept = store.create_job("build", app="kept")
            copy = Path(paths.data) / "qeip.v15-20260101-000000.bak"
            store.backup_to(copy)
            store.create_job("build", app="after")
            store.close()
            with mock.patch.dict(os.environ, {"QE_DATABASE_URL": url, "QE_POSTGRES_BIN": os.environ.get(pg_helpers.BIN_ENV, "")}):
                said = upgrade.rollback(paths, copy.name)
            self.assertIn("Database put back", said)
            again, _, _ = open_store(self, url=url, folder=Path(paths.data))
            self.assertEqual([j["id"] for j in again.list_jobs()], [kept])


if __name__ == "__main__":
    unittest.main()
