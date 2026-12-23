"""DEC-41 Q4: the crawl setups the verifier reads follow the installation home."""
import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
import state_home  # noqa: E402


class HomePaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve() / "home"

    def _load(self, name, env):
        with mock.patch.dict(os.environ, env):
            sys.modules.pop(name, None)
            module = importlib.import_module(name)
        self.addCleanup(sys.modules.pop, name, None)
        return module

    def test_the_verifier_reads_crawl_setups_from_the_home(self):
        module = self._load("verify_crawler", {state_home.HOME_ENV: str(self.home)})
        self.assertEqual(module.CONFIGS, self.home / "crawl_configs")

    def test_the_verifier_reads_the_code_folder_with_the_in_tree_layout(self):
        module = self._load("verify_crawler", {state_home.LAYOUT_ENV: "in-tree", state_home.HOME_ENV: ""})
        self.assertEqual(module.CONFIGS, module.ROOT / "agent" / "crawl_configs")


class EntryPointsRefuse(unittest.TestCase):
    """DEC-41 Q5: the portal, a pipeline entry point and the crawler refuse to start when the home is unusable."""
    ENTRIES = (("agent/intelligence/run_platform.py", "migrate"), ("agent/src/orchestrator.py", "--help"),
               ("agent/src/crawler.py", "--help"))

    def _run(self, entry, home_value, extra_env=None, argument="--help"):
        root = Path(__file__).resolve().parents[2]
        env = {**os.environ, state_home.HOME_ENV: home_value, "VALIQE_TESTING": "1"}
        env.pop(state_home.LAYOUT_ENV, None)
        env.update(extra_env or {})
        return subprocess.run([sys.executable, str(root / entry), argument], capture_output=True, text=True,
                              timeout=120, cwd=str(root), env=env)

    def test_each_entry_point_refuses_a_home_that_is_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "afile"
            blocker.write_text("x", encoding="utf-8")
            for entry, argument in self.ENTRIES:
                result = self._run(entry, str(blocker), argument=argument)
                self.assertNotEqual(result.returncode, 0, entry)
                self.assertIn("VALIQE cannot start", result.stderr, entry)
                self.assertIn("QEIP_HOME", result.stderr, entry)
                self.assertNotIn("Traceback", result.stderr, entry)

    def test_each_entry_point_refuses_a_home_that_cannot_be_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "afile"
            blocker.write_text("x", encoding="utf-8")
            for entry, argument in self.ENTRIES:
                result = self._run(entry, str(blocker / "inside"), argument=argument)
                self.assertNotEqual(result.returncode, 0, entry)
                self.assertIn("VALIQE cannot start", result.stderr, entry)
                self.assertNotIn("Traceback", result.stderr, entry)

    def test_the_explicit_in_tree_layout_still_starts(self):
        result = self._run("agent/src/crawler.py", "", {state_home.LAYOUT_ENV: "in-tree"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("VALIQE cannot start", result.stderr)


if __name__ == "__main__":
    unittest.main()
