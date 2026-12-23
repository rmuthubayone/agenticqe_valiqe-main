"""State files are not re-read while unchanged, and a change is seen at once (ARC-64)."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the platform on the path)
from qeip import config
from qeip.config import read_json, write_json


class JsonCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self.tmp.name) / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def old(self, path):
        t = time.time() - 60
        os.utime(path, (t, t))

    def reads(self):
        return mock.patch.object(config, "_read_text", wraps=config._read_text)

    def test_an_unchanged_file_is_read_from_disk_once(self):
        write_json(self.path, {"a": 1})
        self.old(self.path)
        with self.reads() as spy:
            for _ in range(5):
                self.assertEqual(read_json(self.path), {"a": 1})
            self.assertEqual(spy.call_count, 1)

    def test_a_write_drops_the_cached_text_under_the_cache_lock(self):
        """ARC-64: the removal waits for a reader that is filling the cache, so a stale text is never put back."""
        import threading
        write_json(self.path, {"a": 1})
        done = threading.Event()
        t = threading.Thread(target=lambda: (write_json(self.path, {"a": 2}), done.set()))
        with config._cache_lock:
            t.start()
            self.assertFalse(done.wait(0.5), "the write's cache removal waits while the lock is held")
        self.assertTrue(done.wait(5))
        t.join()
        self.assertEqual(read_json(self.path), {"a": 2})

    def test_each_read_gets_its_own_data(self):
        write_json(self.path, {"a": [1]})
        self.old(self.path)
        read_json(self.path)["a"].append(2)
        self.assertEqual(read_json(self.path), {"a": [1]})

    def test_our_own_write_is_seen_at_once(self):
        write_json(self.path, {"a": 1})
        self.old(self.path)
        read_json(self.path)
        write_json(self.path, {"a": 2})
        self.assertEqual(read_json(self.path), {"a": 2})

    def test_another_writer_s_change_is_seen_by_its_size_or_time(self):
        write_json(self.path, {"a": 1})
        self.old(self.path)
        read_json(self.path)
        self.path.write_text(json.dumps({"a": 1, "b": 22}), encoding="utf-8")     # not through write_json
        self.assertEqual(read_json(self.path), {"a": 1, "b": 22})
        self.old(self.path)
        read_json(self.path)
        self.path.write_text(json.dumps({"a": 3, "b": 22}), encoding="utf-8")     # same size, new time
        self.assertEqual(read_json(self.path), {"a": 3, "b": 22})

    def test_a_file_changed_a_moment_ago_is_never_kept_and_a_deleted_one_is_gone(self):
        write_json(self.path, {"a": 1})                      # just written: not kept
        with self.reads() as spy:
            read_json(self.path)
            read_json(self.path)
            self.assertEqual(spy.call_count, 2)
        self.old(self.path)
        read_json(self.path)
        self.path.unlink()
        self.assertEqual(read_json(self.path, "none"), "none")


if __name__ == "__main__":
    unittest.main()
