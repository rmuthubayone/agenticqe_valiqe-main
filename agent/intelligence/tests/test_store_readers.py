"""
Database reads beside writes (ARC-08): a read does not wait for a write in progress, sees every committed write,
and the read connections are closed with the store.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_store_readers.py -v
"""

import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401 - the platform on the path
from qeip import store as store_mod
from qeip.store import Store


class StoreReaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self._tmp.name) / "qeip.sqlite")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_a_read_sees_every_committed_write(self):
        job = self.store.create_job("build", app="demo", title="t")
        self.assertEqual(self.store.get_job(job)["status"], "QUEUED")
        self.store.update_job(job, status="RUNNING")
        self.assertEqual(self.store.get_job(job)["status"], "RUNNING")

    def test_a_read_does_not_wait_for_the_write_lock(self):
        job = self.store.create_job("build", app="demo", title="t")
        held, release = threading.Event(), threading.Event()

        def hold():
            with self.store._lock:                 # a long write in progress
                held.set()
                release.wait(10)

        t = threading.Thread(target=hold)
        t.start()
        held.wait(10)
        try:
            started = time.monotonic()
            self.assertEqual(self.store.get_job(job)["id"], job)
            self.assertLess(time.monotonic() - started, 2, "the read did not wait for the write")
        finally:
            release.set()
            t.join()

    def test_reads_from_many_threads_use_a_bounded_pool(self):
        self.store.create_job("build", app="demo", title="t")
        errors = []

        def read():
            try:
                for _ in range(20):
                    self.store.list_jobs(limit=5)
            except Exception as exc:                 # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=read) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(self.store._made_readers, store_mod.READERS)


if __name__ == "__main__":
    unittest.main()
