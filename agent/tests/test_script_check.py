"""
NEW-274 (d): after a publish, each script it wrote reads back as written, is whole and parses (each framework map's
"syntax" command, never run) - else the build stops, naming the file.

    python -m unittest agent.tests.test_script_check
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import publish_engine  # noqa: E402
import publish_writes  # noqa: E402
import script_check  # noqa: E402

GOOD = {
    "playwright-ts/tests/One.spec.ts": ('import { test } from "../support/fixtures";\n\n'
                                        'test("One", async ({ page }) => {\n  const n: number = 1;\n'
                                        '  await page.goto("/" + n);\n});\n'),
    "playwright-js/tests/One.spec.js": ('const { test } = require("../support/fixtures");\n\n'
                                        'test("One", async ({ page }) => {\n  await page.goto("/");\n});\n'),
    "playwright-py/tests/test_one.py": "from support import step\n\n\ndef test_one(page):\n    page.goto('/')\n",
}
BROKEN = {
    "playwright-ts/tests/One.spec.ts": GOOD["playwright-ts/tests/One.spec.ts"].replace('"/" + n);', '"/" + ;'),
    "playwright-js/tests/One.spec.js": GOOD["playwright-js/tests/One.spec.js"].replace('goto("/");', 'goto("/" +);'),
    "playwright-py/tests/test_one.py": GOOD["playwright-py/tests/test_one.py"].replace("page.goto('/')",
                                                                                       "page.goto('/' +)"),
}


@unittest.skipUnless(shutil.which("node"), "Node checks the TypeScript and JavaScript files")
class AfterThePublish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "fw" / "Apps" / "app"
        self.root.mkdir(parents=True)

    def publish(self, files):
        warnings = []
        publish_engine.write_files(self.root, {self.root / r: t for r, t in files.items()}, {}, warnings)
        return warnings

    def test_whole_scripts_of_every_framework_pass(self):
        warnings = self.publish(GOOD)
        self.assertFalse([w for w in warnings if "syntax" in w], warnings)

    def test_a_script_that_does_not_parse_stops_the_build_naming_it(self):
        for relative, text in BROKEN.items():
            with self.subTest(relative=relative):
                with self.assertRaises(script_check.NotWhole) as stopped:
                    self.publish({relative: text})
                self.assertIn(f"{relative}: it does not parse", str(stopped.exception))
                self.assertIsInstance(stopped.exception, ValueError)    # framework_publisher: ERROR, exit 1
                self.assertEqual(len(str(stopped.exception).split("does not parse")), 2, "only that file")

    def test_a_script_that_does_not_read_back_as_written_stops_the_build(self):
        relative = "playwright-ts/tests/One.spec.ts"
        real = publish_writes.write_text

        def cut(path, text, *args, **kwargs):           # a write that left the file empty
            real(path, "" if Path(path).suffix == ".ts" else text, *args, **kwargs)

        with mock.patch.object(publish_writes, "write_text", cut):
            with self.assertRaises(script_check.NotWhole) as stopped:
                self.publish({relative: GOOD[relative]})
        self.assertIn(f"{relative}: it does not hold what was written (0 of", str(stopped.exception))

    def test_a_missing_checker_is_said_and_the_build_goes_on(self):
        real = shutil.which
        with mock.patch.object(script_check.shutil, "which", lambda name: None if name == "node" else real(name)):
            warnings = self.publish({"playwright-ts/tests/One.spec.ts": BROKEN["playwright-ts/tests/One.spec.ts"]})
        self.assertTrue(any("not checked for syntax: node was not found" in w for w in warnings), warnings)

    def test_a_kept_merge_that_does_not_parse_stops_the_build_too(self):
        """A person's method that does not parse, kept by the merge while the publish writes the file's other one."""
        relative = "playwright-py/tests/test_one.py"
        two = GOOD[relative] + "\n\ndef test_two(page):\n    page.goto('/two')\n"
        self.publish({relative: two})
        path = self.root / relative
        path.write_text(path.read_text(encoding="utf-8").replace("page.goto('/')", "page.goto('/' +)"),
                        encoding="utf-8")
        with self.assertRaises(script_check.NotWhole) as stopped:
            self.publish({relative: two.replace("'/two'", "'/three'")})
        self.assertIn(f"{relative}: it does not parse", str(stopped.exception))


class EveryBuildPath(unittest.TestCase):
    def test_the_api_build_says_error_naming_the_file_and_fails(self):
        """The API build writes through the same publish: a script that is not whole fails it with a plain ERROR
        line naming the file (exit 1), as the web build's publisher does."""
        import io
        from contextlib import redirect_stdout
        import api_test_generator
        import selfheal_loading
        stop = publish_engine.NotWhole("the publish wrote a script that is not whole, the build stops: "
                                       "pytest/tests/test_one.py: it does not parse: invalid syntax")
        out = io.StringIO()
        with mock.patch.object(selfheal_loading, "require", lambda: None),                 mock.patch.object(api_test_generator, "project_settings", lambda *a: {}),                 mock.patch.object(api_test_generator, "generate", mock.Mock(side_effect=stop)), redirect_stdout(out):
            code = api_test_generator.main(["--project", "p", "--app", "a"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR: the publish wrote a script that is not whole", out.getvalue())
        self.assertIn("pytest/tests/test_one.py: it does not parse", out.getvalue())


if __name__ == "__main__":
    unittest.main()


class BeforeARun(unittest.TestCase):
    """Round 93's check before a run, with no generated text to compare: braces are judged only where the framework's
    map counts them (a Python script is judged by its methods, never by braces)."""

    def test_a_whole_script_of_every_framework_may_run(self):
        with tempfile.TemporaryDirectory() as folder:
            for relative, text in GOOD.items():
                path = Path(folder) / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                self.assertIsNone(script_check.run_problem(path), relative)

    def test_a_cut_short_script_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "playwright-ts" / "tests" / "One.spec.ts"
            path.parent.mkdir(parents=True)
            path.write_text(GOOD["playwright-ts/tests/One.spec.ts"].rsplit("});", 1)[0], encoding="utf-8")
            self.assertIn("cut short", script_check.run_problem(path) or "")
