"""TST-08: tools/run_tests.py's slow list names real test modules, and --fast leaves exactly those out."""

import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import run_tests  # noqa: E402


class RunTestsScriptTests(unittest.TestCase):
    def test_every_listed_slow_module_exists(self):
        slow = run_tests.slow_modules()
        for suite, names in slow.items():
            for name in names:
                with self.subTest(suite=suite, module=name):
                    self.assertIn(name, run_tests.modules(suite))

    def test_the_known_slow_ones_are_listed(self):
        slow = run_tests.slow_modules()
        self.assertIn("test_crawler_pages", slow["pipeline"])
        self.assertIn("test_ui_smoke", slow["portal"])          # test_insights left the list (ARC-75: 1.6 s)

    def test_fast_leaves_the_slow_out_and_all_keeps_them(self):
        slow = run_tests.slow_modules()
        for suite in run_tests.SUITES:
            fast, everything = run_tests.select(suite, True), run_tests.select(suite, False)
            self.assertFalse(set(fast) & set(slow[suite]))
            self.assertTrue(set(slow[suite]) <= set(everything) - set(fast))
            for name in set(everything) - set(fast) - set(slow[suite]):
                self.assertTrue(run_tests.launches_browser(suite, name), name)

    def test_a_module_that_launches_a_browser_is_slow_without_being_listed(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "test_a.py").write_text("from playwright.sync_api import sync_playwright", encoding="utf-8")
            (folder / "test_b.py").write_text("import json  # the word chromium alone is not a launch", encoding="utf-8")
            (folder / "test_c.py").write_text("p.chromium.launch()", encoding="utf-8")
            with mock.patch.dict(run_tests.SUITES, {"pipeline": (folder, "x.")}):
                self.assertEqual(run_tests.select("pipeline", True, {"pipeline": [], "portal": []}), ["test_b"])
                self.assertEqual(len(run_tests.select("pipeline", False, {"pipeline": [], "portal": []})), 3)

    def test_the_known_browser_modules_are_left_out_of_fast(self):
        self.assertNotIn("test_pipeline", run_tests.select("pipeline", True))
        self.assertNotIn("test_run_resume", run_tests.select("portal", True))

    def test_command_names_modules_the_way_each_folder_runs_them(self):
        self.assertEqual(run_tests.command("pipeline", ["test_x"])[-1], "agent.tests.test_x")
        self.assertEqual(run_tests.command("portal", ["test_x"])[-1], "test_x")


if __name__ == "__main__":
    unittest.main()
