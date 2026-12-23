"""
RUL-25 / NEW-14: the portal finds each framework's published tests (Robot, Playwright TypeScript, JavaScript and
Python) from the framework maps, and a broken publish_paths is an error, not a silent default.

Run (agent/intelligence/tests):
    python -m unittest test_published_frameworks -v
"""

import os
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import pipeline_files as pf
from qeip.pipeline_files import PipelineFiles, published_suite, published_suites

REAL_SRC = Path(__file__).resolve().parents[2] / "src"


class PublishedFrameworkTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.addCleanup(self._repo.__exit__, None, None, None)
        shutil.copy2(REAL_SRC / "publish_paths.py", self.paths.src / "publish_paths.py")
        shutil.copytree(REAL_SRC / "framework_maps", self.paths.src / "framework_maps", dirs_exist_ok=True)
        for name in ("qe_common.py", "workspace.py", "safe_files.py"):
            if (REAL_SRC / name).exists():
                shutil.copy2(REAL_SRC / name, self.paths.src / name)
        self.project = self.paths.repo / "project"
        self.project.mkdir()
        env = mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": str(self.project)})
        env.start()
        self.addCleanup(env.stop)

    def project_with(self, config_name, published):
        helpers.write(self.project / config_name, "")
        helpers.write(self.project / published, "test")

    def test_a_playwright_typescript_projects_test_is_found(self):
        self.project_with("playwright.config.ts", "tests/Checkout.spec.ts")
        self.assertEqual(published_suite(self.paths, "Checkout"), self.project / "tests" / "Checkout.spec.ts")
        found, modified = published_suites(self.paths)("Checkout")
        self.assertEqual(found, self.project / "tests" / "Checkout.spec.ts")
        self.assertTrue(modified)
        self.assertIsNone(published_suite(self.paths, "Other"))

    def test_a_playwright_javascript_projects_test_is_found(self):
        self.project_with("playwright.config.js", "tests/Checkout.spec.js")
        self.assertEqual(published_suite(self.paths, "Checkout"), self.project / "tests" / "Checkout.spec.js")

    def test_a_playwright_python_projects_test_is_found_by_its_snake_case_name(self):
        helpers.write(self.project / "requirements.txt", "pytest-playwright\n")
        helpers.write(self.project / "tests" / "test_change_shipping.py", "test")
        self.assertEqual(published_suite(self.paths, "Change Shipping"),
                         self.project / "tests" / "test_change_shipping.py")
        self.assertEqual(published_suites(self.paths)("Change Shipping")[0],
                         self.project / "tests" / "test_change_shipping.py")

    def test_a_script_test_shows_as_published_in_the_test_list(self):
        self.project_with("playwright.config.ts", "tests/checkout.spec.ts")
        helpers.write(self.paths.tests_dir / "checkout" / "test_case.json",
                      {"objective": "pays", "steps": [{"step": 1, "action": "Open the page"}]})

        class Commands:
            def __init__(self, paths):
                self.paths = paths

            def test_cases(self):
                return [{"name": "checkout", "file": self.paths.tests_dir / "checkout" / "test_case.json"}]

        rows = PipelineFiles(self.paths, Commands(self.paths)).tests_overview()
        self.assertTrue(rows[0]["published"].endswith("checkout.spec.ts"), rows)
        self.assertTrue(rows[0]["built_at"])

    def test_a_robot_suite_in_the_layouts_tests_folder_is_found_as_before(self):
        folder = self.project
        (folder / "x").mkdir()
        output = self.paths.output
        helpers.write(output / "tests" / "login.robot", "*** Test Cases ***\n")
        with mock.patch.dict(os.environ, {"QE_FRAMEWORK_DIR": str(output)}):
            self.assertEqual(published_suite(self.paths, "login"), output / "tests" / "login.robot")
            self.assertEqual(published_suites(self.paths)("login")[0], output / "tests" / "login.robot")

    def test_the_data_sheet_and_page_names_come_from_one_place(self):
        neutral = pf.neutral_paths()
        from qeip import testdata
        self.assertEqual((testdata.DATA_SHEET, testdata.COMMON_DATA, testdata.ROW_KEYS),
                         (neutral.DATA_SHEET, neutral.COMMON_DATA, tuple(neutral.NEW_ROW)))
        self.assertEqual(pf.page_file_stem("Shop. Home!"), neutral.page_file_name("Shop. Home!"))

    def test_a_broken_publish_paths_raises_and_an_absent_one_defaults(self):
        (self.paths.src / "publish_paths.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")
        for call in (lambda: pf.published_dirs(self.paths), lambda: published_suite(self.paths, "x"),
                     lambda: published_suites(self.paths)):
            with self.assertRaises(RuntimeError):
                call()
        (self.paths.src / "publish_paths.py").unlink()
        self.assertEqual(pf.published_dirs(self.paths)["root"], self.paths.output)


if __name__ == "__main__":
    unittest.main()
