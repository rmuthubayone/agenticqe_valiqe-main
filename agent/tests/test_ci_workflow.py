"""TST-08: the CI workflow installs the hashed lock, installs what the fast tests need, and runs the fast tests."""
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.job = cls.doc["jobs"]["fast"]
        cls.runs = [s["run"] for s in cls.job["steps"] if "run" in s]
        cls.uses = [s["uses"] for s in cls.job["steps"] if "uses" in s]

    def test_it_runs_on_push_and_pull_request(self):
        triggers = self.doc.get("on", self.doc.get(True))      # YAML 1.1 reads a bare "on" as True
        self.assertIn("push", triggers)
        self.assertIn("pull_request", triggers)

    def test_it_runs_on_windows(self):
        self.assertEqual(self.job["runs-on"], "windows-latest")

    def test_it_installs_the_hashed_lock_with_require_hashes(self):
        self.assertTrue((ROOT / "requirements-lock-hashes.txt").is_file())
        self.assertIn("pip install --require-hashes -r requirements-lock-hashes.txt", self.runs)

    def test_it_installs_the_browser_and_node_the_fast_tests_use(self):
        self.assertIn("python -m playwright install chromium", self.runs)
        self.assertTrue(any(u.startswith("actions/setup-node@") for u in self.uses))

    def test_it_runs_the_fast_tests_after_the_installs(self):
        self.assertIn("python tools/run_tests.py --fast", self.runs)
        self.assertEqual(self.runs[-1], "python tools/run_tests.py --fast")

    def test_python_is_the_version_the_project_is_tested_with(self):
        setup = next(s for s in self.job["steps"] if s.get("uses", "").startswith("actions/setup-python@"))
        self.assertEqual(str(setup["with"]["python-version"]), "3.14")


if __name__ == "__main__":
    unittest.main()
