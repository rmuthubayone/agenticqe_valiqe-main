"""
The standalone selfheal in the orchestrator's run (orchestrator.selfheal_listener / selfheal_summary): its
listener options only when the platform sets QE_SELFHEAL (a Run job, never a build's run), a live run,
each test's records in the job's folder; the counts of its report kept in the test's report.

    .venv\\Scripts\\python.exe -m unittest discover -s agent\\tests -p test_selfheal_listener.py -v
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import run_stage  # noqa: E402


class SelfhealListener(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "selfheal"
        (self.folder / "selfheal").mkdir(parents=True)
        (self.folder / "selfheal" / "__init__.py").write_text("", encoding="utf-8")
        self.jobs = self.tmp / "job"
        self.context = {"args": SimpleNamespace(run="live", output_dir=str(self.tmp / "output")),
                        "out": self.tmp / "generated" / "P1-F02", "report": {}}

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **extra):
        values = {orchestrator.SELFHEAL_ENV: str(self.folder), orchestrator.SELFHEAL_OUTPUT_ENV: str(self.jobs)}
        values.update(extra)
        return mock.patch.dict(os.environ, values)

    def test_a_state_folder_named_by_the_platform_is_the_one_selfheal_uses(self):
        """DEC-35: SELFHEAL_STATE_DIR names the memory's folder: the listener is not given another, and the report says
        where it is; without it the run keeps <output dir>/.selfheal as before."""
        named = self.tmp / "valiqe-data" / "selfheal_state" / "p1" / "fw"
        with self.env(**{run_stage.SELFHEAL_STATE_ENV: str(named)}):
            options = orchestrator.selfheal_listener(self.context)
        self.assertEqual(options[-1], f"selfheal.Listener;output={self.jobs / 'P1-F02'}")
        self.assertEqual(self.context["report"]["selfheal"]["state_dir"], str(named))

    def test_a_run_job_gets_the_listener_with_its_own_output(self):
        with self.env():
            options = orchestrator.selfheal_listener(self.context)
        output = self.jobs / "P1-F02"
        state = (self.tmp / "output").resolve() / orchestrator.SELFHEAL_STATE_DIR
        self.assertEqual(options, ["--pythonpath", str(self.folder), "--listener",
                                   f"selfheal.Listener;output={output};state_dir={state}"])
        self.assertEqual(self.context["report"]["selfheal"], {"output": str(output), "state_dir": str(state)})

    def test_nothing_without_the_platforms_word_or_in_a_dry_run(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(orchestrator.SELFHEAL_ENV, None)
            self.assertEqual(orchestrator.selfheal_listener(self.context), [], "a build's run, a command line")
        self.context["args"].run = "dry"
        with self.env():
            self.assertEqual(orchestrator.selfheal_listener(self.context), [])
        self.context["args"].run = "live"
        with self.env(**{orchestrator.SELFHEAL_ENV: str(self.tmp / "nowhere")}):
            self.assertEqual(orchestrator.selfheal_listener(self.context), [], "not there: the test runs without it")

    def test_the_reports_counts_go_into_the_tests_report(self):
        with self.env():
            orchestrator.selfheal_listener(self.context)
        folder = self.jobs / "P1-F02" / "selfheal"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text(json.dumps({"summary": {"records": 2, "healed": 1},
                                                        "proposals": [{"id": "a"}, {"id": "b"}]}), encoding="utf-8")
        orchestrator.selfheal_summary(self.context)
        entry = self.context["report"]["selfheal"]
        self.assertEqual((entry["summary"]["healed"], entry["proposals"]), (1, 2))

    def test_a_step_that_passes_with_an_accepted_fix_is_not_counted_as_healed(self):
        """ARC-54 (3): the pipeline's run report applies the same rule as the portal (selfheal_settle)."""
        import tempfile
        import learning_store
        with self.env():
            orchestrator.selfheal_listener(self.context)
        folder = self.jobs / "P1-F02" / "selfheal"
        folder.mkdir(parents=True)

        def write(new, passed=True):
            (folder / "report.json").write_text(json.dumps({
                "summary": {"records": 1, "healed": 1},
                "records": [{"id": "r1", "test": "pays", "keyword": "Click Pay", "healed": True}],
                "proposals": [{"id": "p1", "action": "locator", "old": "#old", "new": new, "records": ["r1"],
                               "healed": True}]}), encoding="utf-8")
            (folder / "tests-1.jsonl").write_text(json.dumps({"test": "pays", "failed": not passed}) + chr(10),
                                                  encoding="utf-8")

        with tempfile.TemporaryDirectory() as store, mock.patch.dict(os.environ, {"QE_LEARNING_DIR": store}):
            rid = learning_store.record_chosen_element("pays", "p1", "Click Pay", "#old", "#new", "self-healing")
            write("#other")
            orchestrator.selfheal_summary(self.context)
            entry = self.context["report"]["selfheal"]
            self.assertEqual((entry["summary"]["healed"], entry["proposals"]), (1, 1), "another element: healed")
            write("#new", passed=False)
            orchestrator.selfheal_summary(self.context)
            self.assertEqual(self.context["report"]["selfheal"]["summary"]["healed"], 1, "the test failed")
            write("#new")
            orchestrator.selfheal_summary(self.context)
            entry = self.context["report"]["selfheal"]
            self.assertEqual((entry["summary"]["healed"], entry["proposals"]), (0, 0), "a plain pass")
            self.assertEqual(learning_store.records()[rid]["status"], "verified")


STAND_IN = """import json
class Driver:
    def __init__(self, out):
        self.out = out
    def start_test(self, suite, test, source=None):
        self.row = {"test": test, "source": source}
    def end_test(self, failed, message):
        self.row.update(failed=failed, message=message)
DRIVERS = []
def install(config, out):
    DRIVERS.append(Driver(out))
    return DRIVERS[0]
def close():
    open(DRIVERS[0].out, "w").write(json.dumps(DRIVERS[0].row))
"""


class ScriptSelfheal(unittest.TestCase):
    """ARC-38: a Playwright test's live run from the Run button has the standalone selfheal too, loaded as its
    framework map's runtime "selfheal" says (orchestrator.script_selfheal), never by the framework's name."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.folder = self.tmp / "selfheal"
        self.js = self.folder / "selfheal" / "adapters" / "playwright" / "js"
        self.js.mkdir(parents=True)
        for path in (self.folder / "selfheal" / "__init__.py", self.js / "register.js", self.js / "reporter.js"):
            path.write_text("", encoding="utf-8")
        self.jobs = self.tmp / "job"
        self.context = {"args": SimpleNamespace(run="live", discover=0, output_dir=str(self.tmp / "output")),
                        "out": self.tmp / "generated" / "P1-F02", "report": {}}
        patcher = mock.patch.object(run_stage, "selfheal_importable", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pw_argv = ["node", "cli.js", "test", "--config", "c.ts", "--reporter=json,html,x.js", "spec.ts"]

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **extra):
        values = {orchestrator.SELFHEAL_ENV: str(self.folder), orchestrator.SELFHEAL_OUTPUT_ENV: str(self.jobs),
                  "NODE_OPTIONS": "--max-old-space-size=4096"}
        values.update(extra)
        return mock.patch.dict(os.environ, values)

    def test_playwright_test_gets_selfheals_register_and_reporter_from_its_map(self):
        output = self.jobs / "P1-F02"
        for target in ("playwright-ts", "playwright-js"):
            with self.env():
                argv, env = orchestrator.script_selfheal(self.context, target, list(self.pw_argv), {"A": "1"})
            reporter = str((self.js / "reporter.js").resolve())
            self.assertIn(f"--reporter=json,html,x.js,{reporter}", argv, target)
            self.assertEqual(env["NODE_OPTIONS"].split(" ", 1),
                             ["--max-old-space-size=4096", f"--require {(self.js / 'register.js').resolve()}"])
            self.assertEqual((env["A"], env["SELFHEAL_OUTPUT"], env["SELFHEAL_PYTHON"]),
                             ("1", str(output), sys.executable))
            self.assertEqual(env["PYTHONPATH"].split(os.pathsep)[0], str(self.folder), "python -m selfheal finds it")
            self.assertEqual(self.context["report"]["selfheal"], {"output": str(output)})

    def test_a_python_test_script_is_wrapped_by_the_module_its_map_names(self):
        with self.env():
            argv, env = orchestrator.script_selfheal(self.context, "playwright-py", [sys.executable, "t/test_a.py"], {})
        self.assertEqual(argv, [sys.executable, "-c", orchestrator.PYTHON_SELFHEAL, str(self.folder),
                                "selfheal.playwright", str(self.jobs / "P1-F02"), "t/test_a.py"])
        self.assertNotIn("NODE_OPTIONS", env)

    def test_the_map_decides_not_the_frameworks_name(self):
        argv = [sys.executable, "t.py"]
        with self.env(), mock.patch.object(orchestrator.script_language, "load",
                                           return_value={"runtime": {"selfheal": {"module": "heal.mod"}}}):
            wrapped, _ = orchestrator.script_selfheal(self.context, "playwright-ts", list(argv), {})
        self.assertEqual(wrapped[3:5], [str(self.folder), "heal.mod"])
        self.context["report"].clear()
        with self.env(), mock.patch.object(orchestrator.script_language, "load", return_value={"runtime": {}}):
            self.assertEqual(orchestrator.script_selfheal(self.context, "playwright-py", list(argv), {}), (argv, {}),
                             "a map with no runtime.selfheal: the run is without it")
        self.assertEqual(self.context["report"]["selfheal"], {"off": "this framework has no self-healing adapter"},
                         "never silence: the report says why")

    def test_unchanged_without_the_platforms_word_in_a_discovery_or_dry_run_or_without_the_adapter(self):
        argv = list(self.pw_argv)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(orchestrator.SELFHEAL_ENV, None)
            self.assertEqual(orchestrator.script_selfheal(self.context, "playwright-ts", argv, {}), (argv, {}))
        for name, value in (("discover", 2), ("run", "dry")):
            args = SimpleNamespace(**{**vars(self.context["args"]), name: value})
            with self.env():
                self.assertEqual(orchestrator.script_selfheal({**self.context, "args": args}, "playwright-ts",
                                                              argv, {}), (argv, {}), name)
        (self.js / "register.js").unlink()
        with self.env():
            self.assertEqual(orchestrator.script_selfheal(self.context, "playwright-ts", argv, {}), (argv, {}),
                             "selfheal without its Playwright adapter: the test runs without it")
        self.assertIn("no adapter", self.context["report"]["selfheal"]["off"])

    def test_the_playwright_and_python_run_stages_start_the_test_with_it(self):
        import run_stage
        test_file = self.tmp / "tests" / "test_a.py"
        test_file.parent.mkdir()
        test_file.write_text("def test_a():" + chr(10) + "    pass" + chr(10), encoding="utf-8")   # not empty: an empty one is refused (NEW-283)
        args = self.context["args"]
        args.browser, args.run_timeout, args.parallel = "headless", 60, 1
        started = []

        class Started(Exception):
            pass

        def run_command(context, stage, argv, **kwargs):
            started.append((argv, kwargs["env"]))
            raise Started()

        plan = (["node", "cli.js", "test", "--reporter=json,html,x.js", "spec.ts"], {}, str(self.tmp))
        for stage, target in ((run_stage.stage_run_playwright, "playwright-ts"),
                              (run_stage.stage_run_python, "playwright-py")):
            with self.env(), mock.patch.object(run_stage, "script_target", return_value=target), \
                    mock.patch.object(run_stage, "playwright_spec", return_value=test_file), \
                    mock.patch.object(run_stage, "reset_log"), \
                    mock.patch.object(run_stage, "run_command", run_command), \
                    mock.patch.object(run_stage.playwright_runner, "plan", return_value=plan):
                self.context.update(logs=self.tmp, paths={"results": self.tmp / "results"})
                with self.assertRaises(Started):
                    stage(self.context)
        (pw_argv, pw_env), (py_argv, py_env) = started
        self.assertIn("--require", pw_env["NODE_OPTIONS"])
        self.assertTrue(any(a.endswith("reporter.js") for a in pw_argv if a.startswith("--reporter=")))
        self.assertEqual(py_argv[1:3], ["-c", run_stage.PYTHON_SELFHEAL])
        self.assertEqual(py_env["SELFHEAL_OUTPUT"], str(self.jobs / "P1-F02"))

    def test_the_wrapper_runs_the_script_as_python_does_and_tells_selfheal_its_result(self):
        """PYTHON_SELFHEAL with a stand-in module (install / close as selfheal.playwright's): the script runs as
        __main__ with its folder first on sys.path, its exit code is the run's, the test's end is reported."""
        stand_in = self.tmp / "stand_in"
        stand_in.mkdir()
        (stand_in / "fake_heal.py").write_text(STAND_IN, encoding="utf-8")
        tests = self.tmp / "tests"
        tests.mkdir()
        (tests / "helper.py").write_text("VALUE = 7\n", encoding="utf-8")
        scripts = {"test_pass.py": "import helper\nassert __name__ == '__main__'\nraise SystemExit(0)\n",
                   "test_fail.py": "import helper\nprint('FAIL  test_fail: x')\nraise SystemExit(1)\n",
                   "test_error.py": "raise RuntimeError('broke')\n"}
        for name, body in scripts.items():
            (tests / name).write_text(body, encoding="utf-8")
        for name, code, failed in (("test_pass.py", 0, False), ("test_fail.py", 1, True), ("test_error.py", 1, True)):
            out = self.tmp / f"{name}.json"
            run = subprocess.run([sys.executable, "-c", orchestrator.PYTHON_SELFHEAL, str(stand_in), "fake_heal",
                                  str(out), str(tests / name)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, code, (name, run.stderr))
            row = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual((row["test"], row["source"], row["failed"]), (name[:-3], str(tests / name), failed), name)
        self.assertIn("broke", row["message"])


class ProjectPythonLacksSelfhealsNeeds(unittest.TestCase):
    """NEW-52: the import check is real - a child Python imports selfheal's module from its folder. A module that
    needs a library the project's Python lacks gives the run log a warning and an unchanged run."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        run_stage.SELFHEAL_PROBES.clear()
        self.addCleanup(run_stage.SELFHEAL_PROBES.clear)
        self.folder = self.tmp / "selfheal"
        (self.folder / "selfheal").mkdir(parents=True)
        (self.folder / "selfheal" / "__init__.py").write_text("", encoding="utf-8")
        (self.folder / "selfheal" / "needs_lib.py").write_text("import not_a_library_anywhere\n", encoding="utf-8")
        (self.folder / "selfheal" / "plain.py").write_text("X = 1\n", encoding="utf-8")
        self.jobs = self.tmp / "job"
        self.context = {"args": SimpleNamespace(run="live", discover=0, output_dir=str(self.tmp / "output")),
                        "out": self.tmp / "generated" / "P1-F02", "report": {}}

    def test_the_probe_runs_once_per_interpreter(self):
        stand_in = str(self.tmp / "project_python.exe")
        done = SimpleNamespace(returncode=1, stdout="", stderr="ImportError")
        with mock.patch.object(run_stage.subprocess, "run", return_value=done) as probe:
            for _ in range(3):
                self.assertFalse(run_stage.selfheal_importable(stand_in, self.folder))
            self.assertEqual(probe.call_count, 1)
            run_stage.selfheal_importable(stand_in, self.folder, "selfheal.other")
            run_stage.selfheal_importable(str(self.tmp / "other.exe"), self.folder)
            self.assertEqual(probe.call_count, 3, "a module or an interpreter of its own is probed on its own")

    def test_a_project_python_without_the_libraries_is_never_a_failed_run(self):
        # a stand-in interpreter: a script that fails the import probe like a Python without the libraries
        stand_in = self.tmp / "py.cmd"
        stand_in.write_text("@exit /b 1\n" if os.name == "nt" else "#!/bin/sh\nexit 1\n", encoding="utf-8")
        stand_in.chmod(0o755)
        out = io.StringIO()
        with self.env(), contextlib.redirect_stdout(out):
            self.assertEqual(orchestrator.selfheal_listener(self.context, str(stand_in)), [])
        self.assertIn("runs without it", out.getvalue())
        self.assertIn("off", self.context["report"]["selfheal"])

    def env(self):
        return mock.patch.dict(os.environ, {orchestrator.SELFHEAL_ENV: str(self.folder),
                                            orchestrator.SELFHEAL_OUTPUT_ENV: str(self.jobs)})

    def test_the_check_tells_an_importable_module_from_one_that_is_not(self):
        self.assertTrue(run_stage.selfheal_importable(sys.executable, self.folder, "selfheal.plain"))
        self.assertFalse(run_stage.selfheal_importable(sys.executable, self.folder, "selfheal.needs_lib"))
        self.assertFalse(run_stage.selfheal_importable(str(self.tmp / "no_python.exe"), self.folder))

    def test_a_python_script_run_goes_without_selfheal_and_says_so(self):
        argv, spec = [sys.executable, "t/test_a.py"], {"runtime": {"selfheal": {"module": "selfheal.needs_lib"}}}
        out = io.StringIO()
        with self.env(), mock.patch.object(orchestrator.script_language, "load", return_value=spec),                 contextlib.redirect_stdout(out):
            got = orchestrator.script_selfheal(self.context, "playwright-py", list(argv), {"A": "1"})
        self.assertEqual(got, (argv, {"A": "1"}))
        self.assertIn("WARN selfheal cannot be imported", out.getvalue())
        self.assertEqual(list(self.context["report"]["selfheal"]), ["off"])
        self.assertIn("cannot be imported", self.context["report"]["selfheal"]["off"])
        orchestrator.selfheal_summary(self.context)  # a run without selfheal has nothing to summarise
        run_stage.SELFHEAL_PROBES.clear()
        spec = {"runtime": {"selfheal": {"module": "selfheal.plain"}}}
        with self.env(), mock.patch.object(orchestrator.script_language, "load", return_value=spec):
            wrapped, env = orchestrator.script_selfheal(self.context, "playwright-py", list(argv), {})
        self.assertEqual(wrapped[1:3], ["-c", orchestrator.PYTHON_SELFHEAL], "a Python that can import it keeps it")

    def test_a_robot_run_goes_without_the_listener_when_robots_python_cannot_import_selfheal(self):
        (self.folder / "selfheal" / "__init__.py").write_text("import not_a_library_anywhere\n", encoding="utf-8")
        out = io.StringIO()
        with self.env(), contextlib.redirect_stdout(out):
            self.assertEqual(orchestrator.selfheal_listener(self.context, sys.executable), [])
        self.assertIn("WARN selfheal cannot be imported", out.getvalue())
        self.assertIn("off", self.context["report"]["selfheal"])
        run_stage.SELFHEAL_PROBES.clear()
        (self.folder / "selfheal" / "__init__.py").write_text("", encoding="utf-8")
        with self.env():
            self.assertTrue(orchestrator.selfheal_listener(self.context, sys.executable))


if __name__ == "__main__":
    unittest.main()
