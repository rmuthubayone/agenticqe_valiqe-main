"""
DEP-06: the packaging files are well formed (they are not built or run here: no Docker, no CI runner).

    python -m unittest agent.tests.test_packaging
"""

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


class Packaging(unittest.TestCase):
    def test_pyproject_parses_and_pins_the_core_and_the_robot_extra(self):
        """The core and the robot extra are exact pins; only the SEC-104 floors (packages pulled in indirectly) are not."""
        data = tomllib.loads(read("pyproject.toml"))
        self.assertEqual(data["project"]["name"], "valiqe")
        self.assertEqual(data["project"]["version"], read("VERSION").strip())
        reqs = data["project"]["dependencies"] + data["project"]["optional-dependencies"]["robot"]
        floors = {re.split(r"[=<>\[]", r)[0].lower() for r in reqs if "==" not in r}
        self.assertEqual(floors, {"certifi", "setuptools"})
        self.assertTrue(all(">=" in r for r in reqs if "==" not in r))

    def test_pyproject_is_the_one_dependency_list(self):
        """The hand-written requirement files were merged into pyproject.toml; only the generated hashed lock stays."""
        self.assertEqual(sorted(p.name for p in ROOT.glob("requirements*.txt")), ["requirements-lock-hashes.txt"])
        data = tomllib.loads(read("pyproject.toml"))
        self.assertEqual(data["build-system"]["build-backend"], "setuptools.build_meta")
        self.assertEqual(data["tool"]["setuptools"]["packages"], [], "the code runs from the repository")

    def test_compose_and_workflow_are_valid_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")
        compose = yaml.safe_load(read("docker-compose.yml"))
        self.assertEqual(set(compose["services"]), {"portal", "worker"})
        self.assertIn("valiqe-data", compose["volumes"])
        for name, service in compose["services"].items():
            self.assertEqual(service["build"]["target"], name)
            self.assertEqual(service["environment"]["QE_JOBS_RUN_HERE"], "0")
        self.assertTrue(compose["services"]["portal"]["ports"][0].startswith("127.0.0.1:"), "this machine only")
        flow = yaml.safe_load(read(".github/workflows/tests.yml"))
        steps = flow["jobs"]["fast"]["steps"]
        self.assertTrue(any("run_tests.py --fast" in (s.get("run") or "") for s in steps))

    def test_dockerfile_has_both_targets_and_no_secret(self):
        text = read("Dockerfile")
        self.assertEqual(re.findall(r"^FROM .* AS (\w+)$", text, re.M), ["base", "portal", "worker"])
        self.assertIn('"python", "-m", "qeip", "worker"', text)
        self.assertIn("PYTHONPATH=/app/agent/intelligence", text)
        self.assertNotRegex(text, r"(?i)api_key\s*=|password\s*=")
        self.assertIn("*.secrets.json", read(".dockerignore"))

    def test_the_commands_the_images_run_exist(self):
        self.assertTrue((ROOT / "agent/intelligence/run_platform.py").is_file())
        self.assertTrue((ROOT / "agent/intelligence/qeip/__main__.py").is_file())
        self.assertTrue((ROOT / "tools/run_tests.py").is_file())


if __name__ == "__main__":
    unittest.main()
