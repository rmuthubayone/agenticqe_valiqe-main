"""A test run never writes the repository's learning store (agent/learning/fixes.jsonl): the tests name a temporary
learning folder (temporary_learning.py)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

from agent.tests import temporary_learning

ROOT = Path(__file__).resolve().parent.parent.parent
_SRC = str(ROOT / "agent" / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


class LearningStoreLocation(unittest.TestCase):

    def test_the_tests_name_a_temporary_folder_not_the_repository(self):
        import learning_store
        folder = learning_store.store_dir().resolve()
        self.assertNotEqual(folder, temporary_learning.REPOSITORY_STORE.parent.resolve())
        self.assertNotIn(ROOT.resolve(), folder.parents)

    def test_a_publish_that_records_a_hand_edit_writes_no_repository_file(self):
        import learning_store
        before = temporary_learning.REPOSITORY_STORE.exists()
        learning_store.record_correction("t", "1|x", "locate", {"step": "one"}, "a", "b")
        self.assertTrue((learning_store.store_dir() / learning_store.FILE).is_file())
        self.assertEqual(temporary_learning.REPOSITORY_STORE.exists(), before)
        if not before:
            self.assertFalse(temporary_learning.REPOSITORY_STORE.exists())

    def test_use_gives_one_test_its_own_folder_and_restores_the_process_one(self):
        outer = os.environ[temporary_learning.DIR_ENV]
        inner = temporary_learning.use(self)
        self.assertEqual(os.environ[temporary_learning.DIR_ENV], str(inner))
        self.doCleanups()
        self.assertEqual(os.environ[temporary_learning.DIR_ENV], outer)
        self.assertFalse(inner.exists())

    def test_a_process_that_names_no_folder_gets_one_from_the_guard(self):
        env = {k: v for k, v in os.environ.items() if k != temporary_learning.DIR_ENV}
        out = subprocess.run([sys.executable, "-c", "import agent.tests, os; print(os.environ['QE_LEARNING_DIR'])"],
                             cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn(str(ROOT), out.stdout.strip())


if __name__ == "__main__":
    unittest.main()
