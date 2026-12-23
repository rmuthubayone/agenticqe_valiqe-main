"""
Tests of the framework the agents write to (qe_common.framework_dir):
agent/framework.json names it, relative to the folder holding agent/;
without the file, that folder.

    python -m unittest discover -s agent\\tests -p "test_framework_dir.py"
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import unittest.mock  # noqa: E402

from qe_common import FRAMEWORK_ENV, framework_dir, publish_layout  # noqa: E402


class TestFrameworkDir(unittest.TestCase):

    def test_the_file_names_the_framework_next_to_the_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "Agents" / "agent" / "framework.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"framework_dir": "../ECommerce-Framework"}), encoding="utf-8")

            self.assertEqual(framework_dir(config), (Path(tmp) / "ECommerce-Framework").resolve())

    def test_without_the_file_the_agents_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "Repo" / "agent" / "framework.json"
            self.assertEqual(framework_dir(config), (Path(tmp) / "Repo").resolve())

    def test_the_active_framework_wins_over_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "Agents" / "agent" / "framework.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"framework_dir": "../ECommerce-Framework"}), encoding="utf-8")
            active = Path(tmp) / "Demo" / "Robot Framework"
            with unittest.mock.patch.dict(os.environ, {FRAMEWORK_ENV: str(active)}):
                self.assertEqual(framework_dir(config), active.resolve())
            with unittest.mock.patch.dict(os.environ, {FRAMEWORK_ENV: ""}):
                self.assertEqual(framework_dir(config), (Path(tmp) / "ECommerce-Framework").resolve())

    def test_the_layout_takes_the_active_frameworks_tests_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "Agents" / "agent" / "framework.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"framework_dir": "../ECommerce-Framework", "publish": {
                "tests": "Tests/ECommerce", "pages": "Resources/pages", "state": ".agent"}}), encoding="utf-8")
            demo = Path(tmp) / "Demo"
            (demo / "Tests" / "DemoShop").mkdir(parents=True)
            with unittest.mock.patch.dict(os.environ, {FRAMEWORK_ENV: str(demo)}):
                self.assertEqual(publish_layout(config)["tests"], "Tests/DemoShop")
                self.assertEqual(publish_layout(config)["pages"], "Resources/pages")
                # its own .agent/publish.json says where, over everything else
                (demo / ".agent").mkdir()
                (demo / ".agent" / "publish.json").write_text(json.dumps({"tests": "Tests/Shop"}), encoding="utf-8")
                self.assertEqual(publish_layout(config)["tests"], "Tests/Shop")
            ecommerce = Path(tmp) / "ECommerce-Framework"
            (ecommerce / "Tests" / "ECommerce").mkdir(parents=True)
            (ecommerce / "Tests" / "Other").mkdir()
            with unittest.mock.patch.dict(os.environ, {FRAMEWORK_ENV: ""}):
                self.assertEqual(publish_layout(config)["tests"], "Tests/ECommerce")


if __name__ == "__main__":
    unittest.main()
