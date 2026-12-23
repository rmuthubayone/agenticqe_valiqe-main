"""
RUL-04: a build goes from the test model straight to the framework's language. A Playwright TypeScript project is
built - generate and publish stages, end to end, from a recorded build's plans (fixtures/recorded_build/) - in
processes where Robot Framework and the Robot generator cannot be imported; a Robot build writes the same files as
before the model builder was split from the Robot generator (fixtures/recorded_build/expected_robot/, written by the
generator before).

    python -m unittest agent.tests.test_build_neutral -v
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import build_common  # noqa: E402
import orchestrator  # noqa: E402
import stages_publish  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "recorded_build"
TEST = "Shop_order"
SUITE = "generated_test"
REFUSED_ENV = "QE_TEST_REFUSED_IMPORTS"

# Runs a stage's script with the given modules refused (a meta-path finder: importing them fails, and each attempt
# is written down - a module catching the ImportError cannot hide it) and with no network (the model is optional).
BOOTSTRAP = """
import importlib.abc, os, runpy, socket, sys
HIDDEN = [name for name in os.environ.get("QE_TEST_HIDDEN", "").split(",") if name]
REFUSED = os.environ.get("QE_TEST_REFUSED_IMPORTS")

class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in HIDDEN:
            if REFUSED:
                with open(REFUSED, "a", encoding="utf-8") as file:
                    file.write(name + " (" + os.path.basename(sys.argv[0]) + ")\\n")
            raise ImportError(name + " is not installed here")
        return None

def no_network(*args, **kwargs):
    raise OSError("no network in this test")

sys.meta_path.insert(0, Refuse())
socket.socket.connect = no_network
socket.create_connection = no_network
script = sys.argv[1]
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
runpy.run_path(script, run_name="__main__")
"""


class Build:
    """A build of the recorded test in a temp folder: its plans copied as the earlier stages left them."""

    def __init__(self, root, framework=None, targets=None):
        self.root = Path(root)
        self.out = self.root / "generated" / TEST
        self.apps = self.root / "Apps"
        (self.out / "logs").mkdir(parents=True)
        for name in ("test_case.json", "capability_plan.json", "step_plan.json", "merged_elements.json"):
            shutil.copy(FIXTURE / name, self.out / name)
        args = Namespace(framework=framework, framework_targets=targets, apps_dir=str(self.apps), suite=SUITE,
                         discard_edits=False, output_dir=str(self.root / "output"))
        self.context = {
            "args": args, "out": self.out, "logs": self.out / "logs", "build": "test",
            "report": {"stages": {}},
            "test_case_file": self.out / "test_case.json", "data_test_case": None,
            "paths": {"plan": self.out / "capability_plan.json", "step_plan": self.out / "step_plan.json",
                      "merged": self.out / "merged_elements.json", "suite": self.out / f"{SUITE}.robot",
                      "expanded": self.out / "test_case.expanded.json"},
        }
        self.bootstrap = self.root / "bootstrap.py"
        self.bootstrap.write_text(BOOTSTRAP, encoding="utf-8")
        self.refused = self.root / "refused.txt"
        self.commands = []

    def run(self, hidden=(), publish=True):
        """The generate and publish stages, each script run by the bootstrap with `hidden` refused."""

        real = build_common.run_process

        def run_process(command, log, timeout=None, env=None, cwd=None):
            self.commands.append([str(part) for part in command])
            env = {**(env or {}), "QE_TEST_HIDDEN": ",".join(hidden), REFUSED_ENV: str(self.refused)}
            return real([command[0], self.bootstrap] + list(command[1:]), log, timeout, env, cwd)

        with mock.patch.object(build_common, "run_process", run_process), \
                mock.patch.dict(os.environ, {"QE_ENV": ""}):
            orchestrator.stage_generate(self.context)
            if publish:
                orchestrator.stage_publish(self.context)

    def log(self, stage):
        return (self.out / "logs" / f"{stage}.log").read_text(encoding="utf-8", errors="replace")


class APlaywrightBuildNeedsNoRobot(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.build = Build(cls.tmp.name, framework="shop", targets="playwright-ts")
        try:
            cls.build.run(hidden=("robot", "robot_generator"))
        except build_common.StageError as error:
            cls.failed = f"{error}\n--- generate.log\n{cls.build.log('generate')[-3000:]}"
        else:
            cls.failed = None
        cls.ts = cls.build.apps / "shop" / "playwright-ts"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.assertIsNone(self.failed)

    def test_the_build_never_imports_robot_or_the_robot_generator(self):
        self.assertFalse(self.build.refused.exists() and self.build.refused.read_text(encoding="utf-8").strip(),
                         "imports refused: " + (self.build.refused.read_text(encoding="utf-8")
                                                if self.build.refused.exists() else ""))
        scripts = [Path(command[1]).name for command in self.build.commands]
        self.assertIn("model_builder.py", scripts)
        self.assertIn("framework_publisher.py", scripts)
        self.assertNotIn("robot_generator.py", scripts)

    def test_the_model_is_written_and_no_robot_suite(self):
        model = json.loads((self.build.out / f"{SUITE}.parts.json").read_text(encoding="utf-8"))
        expected = json.loads((FIXTURE / "expected_robot" / f"{SUITE}.parts.json").read_text(encoding="utf-8"))
        self.assertEqual(model, expected, "the model is the one the Robot build has")
        self.assertTrue((self.build.out / f"{SUITE}.json").exists())
        self.assertFalse((self.build.out / f"{SUITE}.robot").exists())

    def test_the_spec_and_page_classes_are_written_in_typescript_from_the_model(self):
        spec = self.ts / "tests" / f"{TEST}.spec.ts"
        self.assertTrue(spec.exists(), sorted(str(p.relative_to(self.build.apps)) for p in self.build.apps.rglob("*")))
        pages = sorted((self.ts / "pages" / "methods").glob("*.ts"))
        self.assertTrue(pages)
        code = [spec.read_text(encoding="utf-8")] + [p.read_text(encoding="utf-8") for p in pages]
        for text in code:
            self.assertNotIn("${", text)
            self.assertNotIn("***", text)
        methods = "\n".join(code[1:])
        for call in ("this.clickAsUser(", "this.fill(", "this.selectOption", "this.checkAsUser(", "this.getText(",
                     "this.revealFor("):
            self.assertIn(call, methods)
        # One comment line per step, in the test.
        steps = [line.strip() for line in code[0].splitlines() if line.strip().startswith("// Step ")]
        self.assertEqual(len(steps), 12, steps)

    def test_no_robot_file_is_published(self):
        robot_files = [p for p in self.build.apps.rglob("*") if p.suffix in (".robot", ".resource")]
        self.assertEqual(robot_files, [])


class ARobotBuildIsUnchanged(unittest.TestCase):

    def test_the_robot_build_writes_the_files_it_wrote_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = Build(tmp, framework="shop", targets="robot")
            build.run(publish=False)
            scripts = [Path(command[1]).name for command in build.commands]
            self.assertEqual(scripts, ["keyword_groups.py", "model_builder.py", "robot_generator.py"])
            for name in (f"{SUITE}.robot", f"{SUITE}.json"):
                self.assertEqual((build.out / name).read_text(encoding="utf-8"),
                                 (FIXTURE / "expected_robot" / name).read_text(encoding="utf-8"), name)
            self.assertEqual(json.loads((build.out / f"{SUITE}.parts.json").read_text(encoding="utf-8")),
                             json.loads((FIXTURE / "expected_robot" / f"{SUITE}.parts.json").read_text(encoding="utf-8")))

    def test_the_suite_writer_is_named_by_the_frameworks_map(self):
        self.assertEqual(stages_publish.suite_writers(["robot"]), ["robot_generator.py"])
        self.assertEqual(stages_publish.suite_writers(["playwright-ts"]), [])
        self.assertEqual(stages_publish.suite_writers(["playwright", "playwright-js"]), [], "a map naming none: none")
        for none_chosen in (Namespace(framework=None), Namespace(framework="shop", framework_targets=None)):
            with self.assertRaises(ValueError, msg="no framework chosen: no default"):
                stages_publish.build_targets(none_chosen)
        self.assertEqual(stages_publish.build_targets(Namespace(framework="shop", framework_targets="robot, playwright-ts")),
                         ["robot", "playwright-ts"])
        self.assertEqual(stages_publish.framework_language(Namespace(framework="shop", framework_targets="playwright-ts")),
                         "Playwright TypeScript")
        with self.assertRaises(ValueError):
            stages_publish.framework_language(Namespace(framework=None))


class RobotIsAMapAdapter(unittest.TestCase):
    """RUL-25: Robot is one framework map among others - its files, its run and its result entry come from its map
    and the run's neutral names, never from a branch on its name in the build code."""

    def test_a_builds_suite_and_results_come_from_its_frameworks_map(self):
        import run_stage
        playwright = Namespace(framework="shop", framework_targets="playwright-ts")
        robot = Namespace(framework="shop", framework_targets="robot")
        self.assertEqual(run_stage.build_target(playwright), "playwright-ts")
        with self.assertRaises(ValueError, msg="no framework chosen: no default"):
            run_stage.build_target(Namespace(framework=None))
        self.assertIsNone(run_stage.framework_chosen(robot))
        for none_chosen in (Namespace(framework=None), Namespace(framework="shop", framework_targets=None),
                            Namespace(framework=None, framework_targets="robot")):
            self.assertIn("No framework is chosen", run_stage.framework_chosen(none_chosen))
        files = run_stage.build_files(playwright)
        self.assertNotIn(".robot", files["suite"].format(suite=SUITE))
        self.assertNotIn("robot", files["results"])
        self.assertEqual(run_stage.build_files(robot)["suite"].format(suite=SUITE), f"{SUITE}.robot")
        out = Path(tempfile.gettempdir()) / "built"
        self.assertEqual(run_stage.engine_test({"args": Namespace(framework="shop", framework_targets="robot",
                                                                  apps_dir=str(out)), "out": out / "t1"}),
                         out / "shop" / "Tests" / "generated" / "t1.robot")

    def test_the_run_is_the_one_the_frameworks_map_names(self):
        import run_stage
        ran = []
        context = {"args": Namespace(framework="shop", framework_targets="robot", run="dry"), "report": {"stages": {}}}
        with mock.patch.dict(run_stage.RUNNERS, {"robot": lambda c: ran.append("robot")}):
            run_stage.stage_run(context)
        self.assertEqual(ran, ["robot"])
        with mock.patch.object(run_stage.script_language, "load", return_value={"runner": "none-such"}),                 self.assertRaises(build_common.StageError):
            run_stage.stage_run(context)
        self.assertIn("no run for its runner", context["report"]["stages"]["run"]["errors"][0])

    def test_robot_files_are_where_its_map_puts_them(self):
        import publish_engine as pe
        self.assertEqual((pe.writer_of("robot"), pe.writer_of("playwright-ts")), ("RobotWriter", "ScriptWriter"))
        self.assertIn("robot", pe.TARGETS)
        writer = pe.RobotWriter("shop", "Shop", files={"page": "P/{class}.res", "test": "T/{test}.suite"})
        self.assertEqual((writer.page_path("Cart"), writer.test_path("t1")), ("P/Cart.res", "T/t1.suite"))

    def test_the_run_entry_has_a_neutral_name_and_an_older_report_still_reads(self):
        from run_results import RUN_ENTRY, run_entry
        self.assertNotEqual(RUN_ENTRY, "robot")
        self.assertEqual(run_entry({RUN_ENTRY: {"result": "PASS"}}), {"result": "PASS"})
        self.assertEqual(run_entry({"robot": {"result": "FAIL"}}), {"result": "FAIL"}, "a report written before")
        self.assertEqual(run_entry(None), {})

    def test_the_build_code_has_no_branch_on_robots_name(self):
        for name in ("publish_engine.py", "run_stage.py", "orchestrator.py", "stages_publish.py", "batch_runs.py",
                     "publish_record.py", "publish_callers.py", "publish_scope.py", "publish_writes.py"):     # and the publish engine's parts
            text = (_SRC / name).read_text(encoding="utf-8")
            self.assertNotIn("DEFAULT_TARGETS", text, f"{name}: no default framework")
            for branch in ('== "robot"', '!= "robot"', '"robot" in targets', 'report["robot"]', 'or "robot"',
                           'return ["robot"]', '"robot_results"', '== ".robot"'):
                self.assertFalse(branch in text, f"{name}: {branch}")


if __name__ == "__main__":
    unittest.main()
