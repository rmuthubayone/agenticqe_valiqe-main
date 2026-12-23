"""
DEP-0x: the deployment options (cross-platform cancel, SAP refused off Windows, worker mode, storage, sign-in, packaging).

Run (agent/intelligence/tests):
    python -m unittest test_deployment
"""

import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import helpers
from qeip import jobs, sap_spy
from qeip.api import Platform, register_routes
from qeip.web import ApiError, Request, Router


def alive(pid):
    if jobs.IS_WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ProcessTreeStop(unittest.TestCase):
    """DEP-05: one stop for a job's process and what it started, on any host."""

    def test_the_whole_tree_ends(self):
        code = ("import subprocess,sys,time;"
                "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "print(c.pid,flush=True);time.sleep(60)")
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, **jobs._popen_kwargs())
        child = int(proc.stdout.readline())
        self.assertTrue(alive(child))
        jobs._kill_tree(proc.pid)
        proc.wait(timeout=15)
        for _ in range(50):
            if not alive(child):
                break
            time.sleep(0.1)
        self.assertFalse(alive(child))
        proc.stdout.close()

    def test_a_new_session_or_group_is_asked_for_by_host(self):
        with mock.patch.object(jobs.process_tree, "_is_windows", lambda: False):
            self.assertEqual(jobs._popen_kwargs(), {"start_new_session": True})
        with mock.patch.object(jobs.process_tree, "_is_windows", lambda: True), mock.patch.object(
                jobs.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True):
            self.assertEqual(jobs._popen_kwargs(), {"creationflags": 512})

    def test_posix_stop_signals_the_group(self):
        import types
        sig = types.SimpleNamespace(SIGTERM=15, SIGKILL=9)
        calls = []

        def killpg(group, s):
            calls.append((group, s))
            if s == 0:
                raise ProcessLookupError
        fake_os = types.SimpleNamespace(getpgid=lambda pid: 77, getpgrp=lambda: 1, killpg=killpg, name="posix")
        with mock.patch.object(jobs.process_tree, "_is_windows", lambda: False), \
                mock.patch.object(jobs.process_tree, "os", fake_os), \
                mock.patch.object(jobs.process_tree, "KILL_GRACE_SECONDS", 0.2), \
                mock.patch.dict(sys.modules, {"signal": sig}):
            jobs._kill_tree(5)
        self.assertEqual(calls[0], (77, 15))


class SapOffWindows(unittest.TestCase):
    """DEP-05: SAP Automation is refused with a clear message off Windows, and the menu is told."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        cls.platform = Platform(paths, start_threads=False)
        cls.router = Router()
        register_routes(cls.router, cls.platform)

    @classmethod
    def tearDownClass(cls):
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, method, path, query=None):
        handler, params = self.router.match(method, path)
        return handler(Request(method, path, query or {}, b""), **params)

    def test_every_sap_route_refuses_off_windows(self):
        with mock.patch.object(sap_spy, "supported", lambda: False):
            for method, path in [("GET", "/api/sap-spy/tree"), ("GET", "/api/sap-spy/spy"),
                                 ("GET", "/api/sap-spy/recordings"), ("GET", "/api/sap-spy/draft"),
                                 ("GET", "/api/sap-spy/events"), ("POST", "/api/sap-spy/validate")]:
                with self.assertRaises(ApiError, msg=path) as ctx:
                    self.call(method, path)
                self.assertEqual(ctx.exception.status, 503)
                self.assertIn("Windows", ctx.exception.message)

    def test_storage_is_not_a_sap_route(self):
        with mock.patch.object(sap_spy, "supported", lambda: False):
            self.assertIsInstance(self.call("GET", "/api/storage"), dict)

    def test_session_says_what_the_host_can_do(self):
        with mock.patch.object(sap_spy, "supported", lambda: False):
            self.assertEqual(self.call("GET", "/api/session")["host"], {"windows": False})


class FakeSettings:
    def __init__(self, **values):
        self.values = values

    def get(self, key):
        return self.values.get(key)


def wait_for(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


class WorkerMode(unittest.TestCase):
    """DEP-02: a portal that only queues, and workers that claim jobs with a lease."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        from qeip.store import Store
        self.Store = Store
        self.store = Store(self.paths.db)
        self.runner = jobs.JobRunner(self.store, self.paths.logs, run_here=False)
        self.extra = []

    def tearDown(self):
        self.runner.stop(timeout=3)
        for st in self.extra:
            st.close()
        self.store.close()
        self._repo.__exit__(None, None, None)

    def worker(self, name, store=None, **settings):
        from qeip.worker import Worker
        settings.setdefault("jobs.run_here", False)
        return Worker(store or self.store, self.paths, FakeSettings(**settings), name, lease_s=1.5, poll_s=0.1)

    def queue(self, kind, code, **kw):
        return self.runner.submit(kind, [sys.executable, "-c", code], cwd=str(self.paths.repo), **kw)

    def test_queue_only_portal_does_not_run_the_job(self):
        job = self.queue("check", "print(1)")
        time.sleep(1.0)
        row = self.store.get_job(job)
        self.assertEqual(row["status"], "QUEUED")
        self.assertEqual(self.runner._specs, {})
        self.assertEqual(self.store.job_spec(job)["masked"], False)

    def test_default_is_unchanged_the_portal_runs_jobs_itself(self):
        from qeip import config
        self.assertIs(next(f for f in config.SETTINGS_FIELDS if f["key"] == "jobs.run_here")["default"], True)
        self.assertFalse(config.is_project_setting("jobs.run_here"))
        self.assertTrue(config.is_project_setting("jobs.max_minutes"))
        local = jobs.JobRunner(self.Store(self.paths.data / "other.sqlite"), self.paths.data / "other-logs",
                               instance=mock.Mock())
        self.extra.append(local.store)
        try:
            job = local.submit("check", [sys.executable, "-c", "print(5)"], cwd=str(self.paths.repo))
            self.assertTrue(wait_for(lambda: local.store.get_job(job)["status"] == "DONE"))
        finally:
            local.stop(timeout=3)

    def test_the_environment_turns_queue_only_on_for_containers(self):
        on = FakeSettings(**{"jobs.run_here": True})
        with mock.patch.dict("os.environ", {"QE_JOBS_RUN_HERE": "0"}):
            self.assertFalse(jobs.run_here_configured(on))
            self.worker("w", **{"jobs.run_here": True}).check_may_run()       # no error: queue only
        with mock.patch.dict("os.environ", {"QE_JOBS_RUN_HERE": ""}):
            self.assertTrue(jobs.run_here_configured(on))
            self.assertTrue(jobs.run_here_configured(FakeSettings()))

    def test_a_worker_refuses_to_start_beside_a_portal_that_runs_jobs(self):
        from qeip.worker import WorkerError
        with self.assertRaises(WorkerError):
            self.worker("w1", **{"jobs.run_here": True}).check_may_run()

    def test_two_workers_never_take_the_same_job(self):
        for i in range(24):
            self.queue(f"k{i}", "pass")           # each kind its own lane
        other = self.Store(self.paths.db)
        self.extra.append(other)
        taken = {"a": [], "b": []}

        def take(name, store):
            while True:
                job = store.claim_job(name, 60)
                if job is None:
                    return
                taken[name].append(job["id"])
        threads = [threading.Thread(target=take, args=("a", self.store)),
                   threading.Thread(target=take, args=("b", other))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        both = taken["a"] + taken["b"]
        self.assertEqual(len(both), 24)
        self.assertEqual(len(set(both)), 24)

    def test_a_lane_runs_one_job_across_workers(self):
        first, second = self.queue("build", "pass"), self.queue("run", "pass")      # one lane (pipeline)
        w1, w2 = self.worker("w1"), self.worker("w2")
        self.assertEqual(w1.claim()["id"], first)
        self.assertIsNone(w2.claim())
        self.assertEqual(self.store.get_job(second)["status"], "QUEUED")

    def test_a_lost_lease_puts_the_job_back_and_the_old_worker_stops(self):
        job = self.queue("check", "pass")
        t0 = 1000.0
        got = self.store.claim_job("dead", 10, now=t0)
        self.assertEqual(got["id"], job)
        self.assertEqual(self.store.requeue_expired(t0 + 5), [])
        self.assertTrue(self.store.heartbeat(job, "dead", 10, now=t0 + 5))
        self.assertEqual(self.store.requeue_expired(t0 + 16), [job])
        self.assertEqual(self.store.get_job(job)["status"], "QUEUED")
        self.assertFalse(self.store.heartbeat(job, "dead", 10, now=t0 + 17))
        self.assertEqual(self.store.claim_job("alive", 10, now=t0 + 18)["claimed_by"], "alive")
        self.assertFalse(self.store.finish_claimed(job, "dead", "DONE", 0))       # the old worker writes nothing
        self.assertEqual(self.store.get_job(job)["status"], "RUNNING")

    def test_a_workers_log_hides_a_secret_value_in_its_command_line_and_its_output(self):
        """NEW-46: the worker's first log line (the command) and its output are masked alike."""
        import json
        import os
        from pathlib import Path
        value = "worker-arg-s3cret-4411"
        job = self.queue("check", "import os;print('env', os.environ['MY_TOKEN'])", env={"MY_TOKEN": value})
        self.store._db.execute("UPDATE jobs SET command = ? WHERE id = ?",
                               (json.dumps([sys.executable, "-c", "print(1)", value]), job))
        os.environ["MY_TOKEN"] = value
        self.addCleanup(os.environ.pop, "MY_TOKEN", None)
        self.assertEqual(self.worker("w1").run_once(), job)
        text = Path(self.store.get_job(job)["log_path"]).read_text(encoding="utf-8")
        self.assertNotIn(value, text)
        self.assertIn("env ", text)

    def test_a_queue_only_job_keeps_no_secret_value_in_the_database_or_a_backup(self):
        """DEP-02 rework: the database holds the secret NAMES; the worker fills the values from its own side."""
        import io
        import os
        import zipfile
        from qeip.backup import Backups
        value, argv_value = "s3cretvalue99", "argvsecret7788"
        job = self.runner.submit(
            "check", [sys.executable, "-c",
                      "import os,sys;print('env', os.environ['MY_TOKEN']);print('arg', sys.argv[-1])",
                      "--variable", f"DB_PASSWORD:{argv_value}"], cwd=str(self.paths.repo), env={"MY_TOKEN": value})
        rows = self.store._db.execute("SELECT * FROM jobs").fetchall()
        self.assertTrue(rows)
        for row in rows:
            for cell in tuple(row):
                self.assertNotIn(value, str(cell))
                self.assertNotIn(argv_value, str(cell))
        import json as _json
        spec = _json.loads(self.store._db.execute("SELECT spec FROM jobs WHERE id = ?", (job,)).fetchone()[0])
        self.assertEqual(spec["secret_names"], ["MY_TOKEN"])
        self.assertEqual(list(spec["secret_argv"].values()), ["DB_PASSWORD"])
        made = Backups(self.paths, self.store).create(secrets=True)
        with zipfile.ZipFile(self.paths.backups / "platform" / made["name"]) as z:
            for member in z.namelist():
                data = z.read(member)
                self.assertNotIn(value.encode(), data, member)
                self.assertNotIn(argv_value.encode(), data, member)
        with mock.patch.dict(os.environ, {"MY_TOKEN": value, "DB_PASSWORD": argv_value}):
            self.assertEqual(self.worker("w1").run_once(), job)
        row = self.store.get_job(job)
        self.assertEqual(row["status"], "DONE")
        log = self.runner.tail(job)
        self.assertNotIn(value, log)                                 # the worker got it, the log masks it
        self.assertIn("env ", log)

    def test_the_worker_reads_a_secret_from_its_git_ignored_file_too(self):
        import json as _json
        job = self.queue("check", "import os;print('len', len(os.environ['MY_TOKEN']))", env={"MY_TOKEN": "filevalue1234"})
        (self.paths.data / "worker.secrets.json").write_text(_json.dumps({"MY_TOKEN": "filevalue1234"}), encoding="utf-8")
        self.assertEqual(self.worker("w1").run_once(), job)
        self.assertIn("len 13", self.runner.tail(job))

    def test_a_job_whose_secret_is_missing_on_the_worker_fails_clearly(self):
        import os
        job = self.queue("check", "print('ne'+'ver')", env={"MY_TOKEN": "s3cretvalue99"})
        with mock.patch.dict(os.environ):
            os.environ.pop("MY_TOKEN", None)
            self.assertEqual(self.worker("w1").run_once(), job)
        row = self.store.get_job(job)
        self.assertEqual(row["status"], "FAILED")
        log = self.runner.tail(job)
        self.assertIn("MY_TOKEN", log)
        self.assertNotIn("never", log)
        self.assertNotIn("s3cretvalue99", log + str(row["summary"]))

    def test_a_requeued_and_reclaimed_job_cannot_be_finished_by_the_old_claim(self):
        job = self.queue("check", "pass")
        t0 = 1000.0
        self.store.claim_job("dead", 10, now=t0)
        self.store.requeue_expired(t0 + 16)
        self.assertEqual(self.store.get_job(job)["status"], "QUEUED")
        self.assertFalse(self.store.finish_claimed(job, "dead", "DONE", 0), "queued again: nobody's claim")
        self.store.claim_job("dead", 10, now=t0 + 17)                      # the same worker name claims it again
        self.store.requeue_expired(t0 + 40)
        self.assertFalse(self.store.finish_claimed(job, "dead", "DONE", 0))
        self.assertEqual(self.store.get_job(job)["status"], "QUEUED")
        # a job that is not running (queued again with a claim name left, or already ended) is never finished
        self.store._db.execute("UPDATE jobs SET claimed_by = 'dead' WHERE id = ?", (job,))
        self.store._db.commit()
        self.assertFalse(self.store.finish_claimed(job, "dead", "DONE", 0))
        self.assertEqual(self.store.get_job(job)["status"], "QUEUED")
        self.store._db.execute("UPDATE jobs SET claimed_by = NULL WHERE id = ?", (job,))
        self.store._db.commit()
        self.store.claim_job("alive", 10, now=t0 + 50)
        self.assertTrue(self.store.finish_claimed(job, "alive", "DONE", 0))
        self.assertFalse(self.store.finish_claimed(job, "alive", "FAILED", 1), "ended once, reported once")
        self.assertEqual(self.store.get_job(job)["status"], "DONE")

    def test_a_secret_variable_is_masked_in_every_form_of_the_command(self):
        """AUD-D: two arguments, one argument with a space, with =, and -v; a plain variable is left."""
        command = ["robot", "--variable", "PASSWORD:a1", "--variable PIN:b2", "--variable=Card Number:c3",
                   "-v API_TOKEN:d4", "-v", "PLAIN:visible", "--variable HOST:example"]
        from qeip.schema import MASK as M
        shown = jobs.shown_command(command)
        self.assertEqual(shown, ["robot", "--variable", f"PASSWORD:{M}", f"--variable PIN:{M}",
                                 f"--variable=Card Number:{M}", f"-v API_TOKEN:{M}", "-v", "PLAIN:visible",
                                 "--variable HOST:example"])
        self.assertEqual(set(jobs.secret_argv_positions(command).values()),
                         {"PASSWORD", "PIN", "Card Number", "API_TOKEN"})
        self.assertEqual(jobs.secret_values({}, command) - {"a1", "b2", "c3", "d4"}, set(),
                         "values under 4 characters are not masked in output, the rest are")
        values = jobs.secret_values({}, ["robot", "--variable GIFT_PIN:g1234567", "--variable CVV:987654"])
        self.assertEqual(values, {"g1234567", "987654"})

    def test_a_workers_secret_is_read_from_the_job_only_by_name(self):
        env, argv, missing = jobs.fill_secrets({"secret_names": ["A_TOKEN"], "argv": ["x", "-v", "PW:***"],
                                                "secret_argv": {"2": "PW"}}, {"A_TOKEN": "t"}.get)
        self.assertEqual((env, argv, missing), ({"A_TOKEN": "t"}, ["x", "-v", "PW:***"], ["PW"]))

    def test_runs_in_its_own_folder_reports_back_and_the_portal_ingests(self):
        seen = []
        self.runner.add_finish_hook("check", lambda j: seen.append((j["id"], j["status"])))
        job = self.queue("check", "import os;print('folder', os.environ['QE_JOB_DIR']);print('pw', os.environ['MY_TOKEN'])",
                         env={"MY_TOKEN": "s3cretvalue99"})
        with mock.patch.dict("os.environ", {"MY_TOKEN": "s3cretvalue99"}):      # the worker's own side
            self.assertEqual(self.worker("w1").run_once(), job)
        row = self.store.get_job(job)
        self.assertEqual((row["status"], row["exit_code"]), ("DONE", 0))
        self.assertTrue((self.paths.data / "work" / job).is_dir())
        log = self.runner.tail(job)
        self.assertIn(str(self.paths.data / "work" / job), log)
        self.assertNotIn("s3cretvalue99", log)                       # masked in the log, as on the portal
        self.assertEqual(self.store.take_finished(), [job])
        self.assertEqual(self.store.take_finished(), [])
        self.runner._finish(job)
        self.assertEqual(seen, [(job, "DONE")])

    def test_the_portal_runs_the_finish_hooks_of_a_workers_jobs_once(self):
        seen = []
        self.runner.add_finish_hook("check", lambda j: seen.append(j["id"]))
        self.runner.start_remote_watch(seconds=0.1)
        job = self.queue("check", "pass")
        self.worker("w1").run_once()
        self.assertTrue(wait_for(lambda: seen == [job]))
        time.sleep(0.4)
        self.assertEqual(seen, [job])

    def test_new146_a_workers_job_is_finished_within_a_second_not_two(self):
        seen = []
        self.runner.add_finish_hook("check", lambda j: seen.append(time.time()))
        self.runner.start_remote_watch()                      # the default look-in
        self.queue("check", "pass")
        self.worker("w1").run_once()
        ended = time.time()
        self.assertTrue(wait_for(lambda: bool(seen), 1.5), "its results are read at once, not on a 2 s beat")
        self.assertLess(seen[0] - ended, 1.0)

    def test_a_failed_predecessor_means_the_follow_on_is_not_started(self):
        first = self.queue("build", "import sys;sys.exit(3)")
        second = self.queue("run", "print('never')", after=first)
        w = self.worker("w1")
        self.assertEqual(w.run_once(), first)
        self.assertEqual(self.store.get_job(first)["status"], "FAILED")
        self.assertEqual(w.run_once(), second)
        row = self.store.get_job(second)
        self.assertEqual(row["status"], "CANCELLED")
        self.assertIn("not started", row["summary"]["note"])

    def test_cancel_in_the_portal_stops_the_workers_process_tree(self):
        job = self.queue("check", "import time;print('up',flush=True);time.sleep(120)")
        w = self.worker("w1")
        result = {}
        t = threading.Thread(target=lambda: result.update(id=w.run_once()))
        t.start()
        self.assertTrue(wait_for(lambda: self.store.get_job(job)["status"] == "RUNNING"))
        self.assertTrue(wait_for(lambda: "up" in self.runner.tail(job)))
        self.assertTrue(self.runner.cancel(job))
        t.join(20)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.store.get_job(job)["status"], "CANCELLED")

    def test_python_m_qeip_names_the_worker_command(self):
        out = subprocess.run([sys.executable, "-m", "qeip", "nothing"], cwd=str(helpers.PLATFORM),
                             capture_output=True, text=True, timeout=60)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("worker", out.stdout + out.stderr)


class DatabaseAddress(unittest.TestCase):
    """DEP-03 / NEW-81: the database address; SQLite where the data folder has its file, PostgreSQL by address."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.env = mock.patch.dict("os.environ", {"QE_DATABASE_URL": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._repo.__exit__(None, None, None)

    def test_empty_means_the_data_folders_sqlite_file(self):
        from qeip import database
        self.assertEqual(database.resolve("", self.paths), ("sqlite", self.paths.db))
        store = database.open_store(self.paths)
        try:
            self.assertEqual(store.path, self.paths.db)
        finally:
            store.close()

    def test_a_sqlite_address_names_a_file_in_the_data_folder(self):
        from qeip import database
        self.assertEqual(database.resolve("sqlite:///other.sqlite", self.paths),
                         ("sqlite", self.paths.data / "other.sqlite"))
        with self.assertRaises(database.DatabaseError):
            database.resolve("sqlite://", self.paths)

    def test_postgresql_without_a_driver_is_a_clear_start_error(self):
        from qeip import database

        def missing(name):
            raise ImportError(name)
        (self.paths.data / "qeip.sqlite").unlink(missing_ok=True)        # a new data folder: nothing keeps it on SQLite
        with self.assertRaises(database.DatabaseError) as ctx:
            database.resolve("postgresql://u:topsecret@db.example/valiqe", self.paths, import_module=missing)
        self.assertIn("driver is not installed", str(ctx.exception))
        self.assertIn(".[postgres]", str(ctx.exception))
        self.assertNotIn("topsecret", str(ctx.exception))

    def test_postgresql_with_a_driver_is_the_address_to_open_and_a_password_stays_out_of_messages(self):
        from qeip import database
        (self.paths.data / "qeip.sqlite").unlink(missing_ok=True)
        kind, target = database.resolve("postgresql://u@db.example/valiqe", self.paths, import_module=lambda n: object())
        self.assertEqual((kind, target), ("postgresql", "postgresql://u@db.example/valiqe"))
        with self.assertRaises(database.DatabaseError) as ctx:
            database.resolve("postgresql://u:topsecret@db.example/", self.paths, import_module=lambda n: object())
        self.assertNotIn("topsecret", str(ctx.exception))                  # no database named

    def test_other_schemes_and_the_environment_override(self):
        from qeip import database
        with self.assertRaises(database.DatabaseError):
            database.resolve("mysql://x/y", self.paths)
        with mock.patch.dict("os.environ", {"QE_DATABASE_URL": "sqlite:///env.sqlite"}):
            self.assertEqual(database.configured_url(self.paths, FakeSettings()), "sqlite:///env.sqlite")
        self.assertEqual(database.configured_url(self.paths, FakeSettings(**{"storage.database_url": "x"})), "x")

    def test_the_portal_starts_on_the_default_and_refuses_a_bad_address(self):
        from qeip import database
        platform = Platform(self.paths, start_threads=False)
        try:
            self.assertEqual(platform.store.path, self.paths.db)
            self.assertTrue(platform.file_storage.root.is_dir())
        finally:
            platform.close()
        with mock.patch.dict("os.environ", {"QE_DATABASE_URL": "mysql://h/d"}):
            with self.assertRaises(database.DatabaseError):
                Platform(self.paths, start_threads=False)


class FileStorageInterface(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        from qeip import file_storage
        self.fs = file_storage
        self.storage = file_storage.open_storage(self.paths, "", FakeSettings())

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def test_put_get_list_delete(self):
        self.storage.put("logs/a.log", b"one")
        self.storage.put("logs/b.log", b"two")
        self.storage.put("exports/c.pdf", b"x")
        self.assertEqual(self.storage.get("logs/a.log"), b"one")
        self.assertEqual(self.storage.list("logs/"), ["logs/a.log", "logs/b.log"])
        self.assertTrue(self.storage.exists("exports/c.pdf"))
        self.storage.delete("logs/a.log")
        self.assertFalse(self.storage.exists("logs/a.log"))
        with self.assertRaises(KeyError):
            self.storage.get("logs/a.log")
        self.assertTrue(self.storage.local_path("logs/b.log").is_file())

    def test_a_key_cannot_leave_the_folder(self):
        for bad in ("../x", "a/../../x", "/abs", "C:/x", "", "a//b", "..\\x"):
            with self.assertRaises(ValueError, msg=bad):
                self.storage.put(bad, b"x")

    def test_a_registered_blob_adapter_is_used_and_an_unknown_scheme_is_refused(self):
        class Memory(self.fs.FileStorage):
            def __init__(self):
                self.blobs = {}

            def put(self, key, data):
                self.blobs[key] = bytes(data)

            def get(self, key):
                return self.blobs[key]
        self.fs.register_adapter("mem", lambda url, paths: Memory())
        try:
            blob = self.fs.open_storage(self.paths, "mem://bucket/prefix")
            blob.put("k", b"v")
            self.assertEqual(blob.get("k"), b"v")
        finally:
            self.fs._ADAPTERS.pop("mem")
        with self.assertRaises(self.fs.StorageError):
            self.fs.open_storage(self.paths, "az://acct/box")


if __name__ == "__main__":
    unittest.main()
