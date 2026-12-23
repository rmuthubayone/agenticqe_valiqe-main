"""
NEW-283: every writer into a published folder takes the publish lock and writes whole; a run refuses a script that is
empty or cut short, naming the file.

    python -m unittest agent.tests.test_framework_writes
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import framework_writes  # noqa: E402
import publish_engine  # noqa: E402
import run_stage  # noqa: E402

SPEC = ('import { test } from "../support/fixtures";\n\n'
        'test("One", async ({ page }) => {\n  await page.goto("/");\n});\n')
RELATIVE = "playwright-ts/tests/One.spec.ts"


class Writers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "fw" / "Apps" / "app"
        self.spec = self.root / RELATIVE
        publish_engine.write_files(self.root, {self.spec: SPEC}, {}, [])      # a published folder, with its record

    def test_the_published_folder_is_found_from_a_file_in_it(self):
        self.assertEqual(framework_writes.published_root(self.spec), self.root.resolve())
        self.assertIsNone(framework_writes.published_root(Path(self.tmp.name) / "elsewhere.ts"))

    def test_a_writer_holds_the_publish_lock_and_a_publish_waits_for_it(self):
        order = []

        def writer():
            def change():
                order.append("write starts")
                time.sleep(0.6)
                self.spec.write_text(SPEC + "// edited\n", encoding="utf-8")
                order.append("write ends")
            framework_writes.guarded([self.spec], change)

        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.2)
        started = time.monotonic()
        with publish_engine.publish_lock(self.root):          # what a publish takes first
            order.append("publish gets the lock")
        waited = time.monotonic() - started
        thread.join()
        self.assertEqual(order, ["write starts", "write ends", "publish gets the lock"])
        self.assertGreater(waited, 0.3)

    def test_a_change_that_leaves_a_script_empty_or_cut_short_is_put_back(self):
        for broken in ("", SPEC[:SPEC.index("{ page }")]):
            with self.subTest(broken=broken[:10]):
                with self.assertRaises(framework_writes.NotWhole) as stopped:
                    framework_writes.guarded([self.spec], lambda: self.spec.write_text(broken, encoding="utf-8"))
                self.assertIn(RELATIVE, str(stopped.exception))
                self.assertEqual(self.spec.read_text(encoding="utf-8"), SPEC)

    def test_a_whole_change_stays_and_a_file_outside_any_published_folder_is_not_locked(self):
        framework_writes.guarded([self.spec], lambda: self.spec.write_text(SPEC + "// edited\n", encoding="utf-8"))
        self.assertTrue(self.spec.read_text(encoding="utf-8").endswith("// edited\n"))
        own = Path(self.tmp.name) / "own.spec.ts"
        self.assertEqual(framework_writes.guarded([own], lambda: "done"), "done")
        self.assertFalse((own.parent / ".generated.json.lock").exists())

    def test_a_run_refuses_a_script_that_is_empty_or_cut_short_naming_it(self):
        self.assertEqual(framework_writes.run_problems([self.spec]), [])
        self.spec.write_text("", encoding="utf-8")
        found = framework_writes.run_problems([self.spec])
        self.assertEqual(found, [f"{RELATIVE}: it is empty"])
        self.spec.write_text(SPEC[:SPEC.index("{ page }")], encoding="utf-8")
        self.assertIn(f"{RELATIVE}: it is cut short or not whole", framework_writes.run_problems([self.spec])[0])
        # a folder: the scripts VALIQE published there
        self.assertEqual(len(framework_writes.run_problems([self.root])), 1)

    def test_a_persons_own_file_in_a_published_folder_runs_but_a_listed_script_without_methods_is_refused(self):
        helper = self.root / "playwright-ts" / "support" / "helper.ts"
        helper.parent.mkdir(parents=True, exist_ok=True)
        helper.write_text("export const wait = 1;\n", encoding="utf-8")       # not in the record, holds no methods
        self.assertEqual(framework_writes.run_problems([helper]), [])
        helper.write_text("", encoding="utf-8")                                 # an empty one is still refused
        self.assertEqual(len(framework_writes.run_problems([helper])), 1)
        self.spec.write_text('import { test } from "../support/fixtures";\n', encoding="utf-8")   # listed, methods gone
        self.assertIn("holds none of its methods", framework_writes.run_problems([self.spec])[0])
        # a change through guarded: the person's own file is not held to methods either
        helper.write_text("export const wait = 1;\n", encoding="utf-8")
        framework_writes.guarded([helper], lambda: helper.write_text("export const wait = 2;\n", encoding="utf-8"))
        self.assertIn("= 2", helper.read_text(encoding="utf-8"))

    def test_a_change_that_leaves_a_script_not_parsing_is_put_back(self):
        import script_check
        broken = SPEC + "@@@\n"        # methods whole, but not valid code
        with mock.patch.object(script_check, "syntax_problems",
                               lambda paths, warnings: {Path(p): "bad" for p in paths
                                                        if "@@@" in Path(p).read_text(encoding="utf-8")}):
            with self.assertRaises(framework_writes.NotWhole) as stopped:
                framework_writes.guarded([self.spec], lambda: self.spec.write_text(broken, encoding="utf-8"))
        self.assertIn("does not parse", str(stopped.exception))
        self.assertEqual(self.spec.read_text(encoding="utf-8"), SPEC)

    def test_the_build_run_stage_stops_naming_the_empty_script(self):
        self.spec.write_text("", encoding="utf-8")
        context = {"report": {"stages": {}}}
        with self.assertRaises(run_stage.StageError) as stopped:
            run_stage.refuse_unfit_script(context, self.spec)
        self.assertIn("One.spec.ts would not run", str(stopped.exception))
        self.assertIn("it is empty", str(stopped.exception))
        self.assertEqual(context["report"]["stages"]["run"]["status"], "FAILED")


if __name__ == "__main__":
    unittest.main()
