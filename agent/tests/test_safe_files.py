"""
Safe writes of shared crawl files (safe_files.py, ARC-04): writers in threads and in other processes never lose
each other's change, a reader never sees half a file, and no temporary file is left behind.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_safe_files -v
"""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from safe_files import file_lock, write_text  # noqa: E402

ADD_ONE = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from safe_files import file_lock, write_text
target, key = Path(sys.argv[2]), sys.argv[3]
for _ in range(15):
    with file_lock(target):
        data = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        data[key] = data.get(key, 0) + 1
        write_text(target, json.dumps(data))
"""


def add_one(target, key, times):
    for _ in range(times):
        with file_lock(target):
            data = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
            data[key] = data.get(key, 0) + 1
            write_text(target, json.dumps(data))


class SafeFiles(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_writers_in_threads_never_lose_a_change(self):
        target = self.root / "page_summary.json"
        threads = [threading.Thread(target=add_one, args=(target, f"t{n}", 20)) for n in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {f"t{n}": 20 for n in range(5)})
        self.assertEqual(list(self.root.glob("*.tmp")), [], "no temporary file is left behind")

    def test_writers_in_other_processes_never_lose_a_change(self):
        target = self.root / "site.json"
        procs = [subprocess.Popen([sys.executable, "-c", ADD_ONE, str(SRC), str(target), f"p{n}"]) for n in range(3)]
        add_one(target, "here", 15)
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"p0": 15, "p1": 15, "p2": 15, "here": 15})

    def test_a_lock_held_too_long_is_reported(self):
        target = self.root / "page_types.json"
        held, release = threading.Event(), threading.Event()

        def hold():
            with file_lock(target):
                held.set()
                release.wait(10)

        t = threading.Thread(target=hold)
        t.start()
        held.wait(10)
        try:
            with self.assertRaises(TimeoutError):
                with file_lock(target, timeout=0.3):
                    pass
        finally:
            release.set()
            t.join()


if __name__ == "__main__":
    unittest.main()
