"""A portal test process never writes the repository's learning store (agent/learning/fixes.jsonl): helpers.py names a
temporary learning folder through the one shared helper (agent/tests/temporary_learning.py)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

import helpers

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "agent" / "src"
STORE = ROOT / "agent" / "learning" / "fixes.jsonl"

CHILD = """
import sys
sys.path.insert(0, {tests!r}); sys.path.insert(0, {src!r})
import helpers                      # a portal test module's first import
import publish_engine, learning_store
learning_store.record_correction("t", "1|x", "locate", {{"step": "one"}}, "a", "b")
print(learning_store.store_dir() / learning_store.FILE)
"""


class PortalLearningGuard(unittest.TestCase):

    def test_this_process_names_a_folder_outside_the_repository(self):
        folder = Path(os.environ["QE_LEARNING_DIR"]).resolve()
        self.assertNotIn(ROOT.resolve(), [folder, *folder.parents])

    def test_a_portal_test_process_that_reaches_the_publish_engine_writes_no_repository_file(self):
        before = STORE.read_bytes() if STORE.exists() else None
        env = {k: v for k, v in os.environ.items() if k != "QE_LEARNING_DIR"}
        code = CHILD.format(tests=str(Path(__file__).resolve().parent), src=str(SRC))
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                             timeout=180)
        self.assertEqual(out.returncode, 0, out.stderr)
        written = Path(out.stdout.strip().splitlines()[-1]).resolve()
        self.assertNotIn(ROOT.resolve(), written.parents)
        self.assertEqual(STORE.read_bytes() if STORE.exists() else None, before)


if __name__ == "__main__":
    unittest.main()
