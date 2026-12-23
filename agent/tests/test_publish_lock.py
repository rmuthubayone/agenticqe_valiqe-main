"""
NEW-274 (a): one publish at a time into a published folder, every way in (the UI build's publish, write_files that
the API build calls, a tool's edit), and every published file written whole or not at all.

    python -m unittest agent.tests.test_publish_lock
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import publish_engine  # noqa: E402
import safe_files  # noqa: E402

SCRIPT = "playwright-ts/tests/One.spec.ts"
TEXT = ('import { test } from "../support/fixtures";\n\ntest("One", async ({ page }) => {\n'
        '  // Step 1: open\n  await page.goto("/");\n});\n')


class OnePublishAtATime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "fw" / "Apps" / "app"
        self.root.mkdir(parents=True)

    def hold(self, seconds, held):
        with publish_engine.publish_lock(self.root):
            held.set()
            time.sleep(seconds)

    def test_a_second_publish_into_the_same_folder_waits_and_no_file_is_ever_empty(self):
        held, done = threading.Event(), {}
        holder = threading.Thread(target=self.hold, args=(1.0, held))
        holder.start()
        self.addCleanup(holder.join)
        held.wait(5)
        started = time.monotonic()
        publish_engine.write_files(self.root, {self.root / SCRIPT: TEXT}, {}, [])
        done["waited"] = time.monotonic() - started
        holder.join()
        self.assertGreater(done["waited"], 0.5, "the second publish waits for the first")
        self.assertEqual((self.root / SCRIPT).read_text(encoding="utf-8"), TEXT)

    def test_another_process_waits_too(self):
        """The UI build runs in a process of its own, the API build in the portal's: the lock reaches across."""
        code = ("import sys, time; sys.path.insert(0, sys.argv[1]); import publish_engine; from pathlib import Path; "
                "root = Path(sys.argv[2]); started = time.time(); "
                "publish_engine.write_files(root, {root / sys.argv[3]: sys.argv[4]}, {}, []); "
                "print(time.time() - started)")
        with publish_engine.publish_lock(self.root):
            other = subprocess.Popen([sys.executable, "-c", code, _SRC, str(self.root), SCRIPT, TEXT],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(2.0)
            self.assertIsNone(other.poll(), "the other process is still waiting")
            self.assertFalse((self.root / SCRIPT).exists())
        out, err = other.communicate(timeout=60)
        self.assertEqual(other.returncode, 0, err)
        self.assertGreater(float(out.strip().splitlines()[-1]), 1.0)
        self.assertEqual((self.root / SCRIPT).read_text(encoding="utf-8"), TEXT)

    def test_the_publish_and_the_write_it_calls_share_one_lock_without_waiting_on_themselves(self):
        with publish_engine.publish_lock(self.root):
            publish_engine.write_files(self.root, {self.root / SCRIPT: TEXT}, {}, [])     # same thread: goes on
        self.assertEqual((self.root / SCRIPT).read_text(encoding="utf-8"), TEXT)

    def test_a_lock_not_asked_reentrant_still_refuses_its_own_thread(self):
        """The crawl's own locks (one crawl of a folder at a time) are unchanged."""
        with safe_files.file_lock(self.root / "crawl", timeout=0.2):
            with self.assertRaises(TimeoutError):
                with safe_files.file_lock(self.root / "crawl", timeout=0.2):
                    pass


class WholeOrNotAtAll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_a_save_that_fails_half_way_leaves_the_earlier_file_and_no_temporary_file(self):
        path = self.folder / "Data" / "One.xlsx"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"the testers' workbook")

        def half(target):
            Path(target).write_bytes(b"half")
            raise OSError("disk full")

        with self.assertRaises(OSError):
            safe_files.replace_with(path, half)
        self.assertEqual(path.read_bytes(), b"the testers' workbook")
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["One.xlsx"])

    def test_a_new_data_workbook_is_written_whole_or_not_at_all(self):
        import framework_publisher as fp
        from openpyxl.workbook.workbook import Workbook
        path = self.folder / "Data" / "One.xlsx"
        fp.write_workbook(path, {"user": "User"}, {"user": "a"})
        before = path.read_bytes()

        def failing(self_, target):
            Path(target).write_bytes(b"half")
            raise OSError("disk full")

        with mock.patch.object(Workbook, "save", failing):
            with self.assertRaises(OSError):
                fp.write_workbook(path, {"user": "User"}, {"user": "b"})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["One.xlsx"])


if __name__ == "__main__":
    unittest.main()
