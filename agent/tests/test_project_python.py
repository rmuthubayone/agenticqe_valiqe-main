"""BUG-114 / DEC-14: a Python test runs with the project's interpreter: the project's setting, else a venv inside the
framework project's folder, else VALIQE's own; the choice is written to the run's output."""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import run_stage  # noqa: E402

EXE = "Scripts/python.exe" if os.name == "nt" else "bin/python"


class TestProjectPython(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        mark = mock.patch.dict(os.environ, {}, clear=False)
        mark.start()
        self.addCleanup(mark.stop)
        os.environ.pop(run_stage.PROJECT_PYTHON_ENV, None)

    def make_venv(self, name):
        exe = self.tmp / name / EXE
        exe.parent.mkdir(parents=True)
        exe.write_text("", encoding="utf-8")
        return str(exe)

    def test_own_python_without_a_setting_or_venv(self):
        self.assertEqual(run_stage.project_python(self.tmp), (sys.executable, "VALIQE's own Python"))

    def test_a_venv_in_the_framework_folder_is_used_dot_venv_first(self):
        plain = self.make_venv("venv")
        self.assertEqual(run_stage.project_python(self.tmp), (plain, "the framework folder's venv"))
        dotted = self.make_venv(".venv")
        self.assertEqual(run_stage.project_python(self.tmp), (dotted, "the framework folder's .venv"))

    def test_the_setting_wins_over_a_venv_and_a_missing_file_falls_back_with_a_warning(self):
        self.make_venv(".venv")
        mine = self.tmp / "python3.12.exe"
        mine.write_text("", encoding="utf-8")
        os.environ[run_stage.PROJECT_PYTHON_ENV] = str(mine)
        self.assertEqual(run_stage.project_python(self.tmp), (str(mine.resolve()), "the project's setting run.python"))
        os.environ[run_stage.PROJECT_PYTHON_ENV] = str(self.tmp / "python.exe")
        out = io.StringIO()
        with redirect_stdout(out):
            chosen = run_stage.project_python(self.tmp)
        self.assertIn("the framework folder's .venv", chosen[1])
        self.assertIn("WARN run.python", out.getvalue())

    def test_a_setting_outside_the_folder_or_not_python_is_refused_at_run_time(self):
        fw = self.tmp / "fw"
        fw.mkdir()
        venv = self.make_venv("fw/.venv")
        other = self.tmp / "other"
        other.mkdir()
        (other / "python.exe").write_text("", encoding="utf-8")
        (fw / "tool.exe").write_text("", encoding="utf-8")
        cases = [str(other / "python.exe"), str(fw / ".." / "other" / "python.exe"), str(fw / "tool.exe")]
        link = fw / "python3.exe"
        try:
            link.symlink_to(other / "python.exe")
            cases.append(str(link))
        except (OSError, NotImplementedError):
            pass                                   # no symlink right on this machine
        for value in cases:
            os.environ[run_stage.PROJECT_PYTHON_ENV] = value
            out = io.StringIO()
            with redirect_stdout(out):
                chosen = run_stage.project_python(fw)
            self.assertEqual(chosen, (venv, "the framework folder's .venv"), value)
            self.assertIn("WARN run.python", out.getvalue())

    def link(self, at, to):
        try:
            at.symlink_to(to, target_is_directory=to.is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("no symlink right on this machine")

    def test_a_venvs_interpreter_link_to_its_base_python_is_allowed_other_links_are_not(self):
        import python_choice
        fw, base = self.tmp / "fw", self.tmp / "base"
        (fw / "venv" / "bin").mkdir(parents=True)
        base.mkdir()
        (base / "python3").write_text("", encoding="utf-8")
        (base / "sh").write_text("", encoding="utf-8")
        (fw / "venv" / "pyvenv.cfg").write_text("home = x", encoding="utf-8")
        self.link(fw / "venv" / "bin" / "python3", base / "python3")          # as a Linux venv makes it
        self.assertIsNone(python_choice.refusal(fw / "venv" / "bin" / "python3", [fw]))
        self.link(fw / "venv" / "bin" / "python", base / "sh")                # named python, points at a shell
        self.assertIn("interpreter", python_choice.refusal(fw / "venv" / "bin" / "python", [fw]))
        (fw / "loose").mkdir()
        self.link(fw / "loose" / "python3", base / "python3")                 # a link outside any venv
        self.assertIn("framework folder", python_choice.refusal(fw / "loose" / "python3", [fw]))
        self.link(fw / "out", base)                                            # a linked folder leading out
        self.assertIn("framework folder", python_choice.refusal(fw / "out" / "python3", [fw]))

    def test_the_same_link_rules_with_links_simulated(self):
        # the machine may refuse to make symlinks: the same cases with Path.resolve answering as links would
        from pathlib import Path as P
        from unittest import mock
        import python_choice
        fw, base = (self.tmp / "fw").resolve(), (self.tmp / "base").resolve()
        (fw / "venv" / "bin").mkdir(parents=True)
        (fw / "loose").mkdir()
        (fw / "venv" / "pyvenv.cfg").write_text("home = x", encoding="utf-8")
        links = {fw / "venv" / "bin" / "python3": base / "python3", fw / "venv" / "bin" / "python": base / "sh",
                 fw / "loose" / "python3": base / "python3", fw / "out": base}
        real = P.resolve

        def resolve(path, strict=False):
            path = P(os.path.abspath(path))
            for link, target in links.items():
                if path == link or link in path.parents:
                    return target / path.relative_to(link)
            return real(path, strict)

        with mock.patch.object(P, "resolve", resolve):
            self.assertIsNone(python_choice.refusal(fw / "venv" / "bin" / "python3", [fw]))
            self.assertIn("interpreter", python_choice.refusal(fw / "venv" / "bin" / "python", [fw]))
            self.assertIn("framework folder", python_choice.refusal(fw / "loose" / "python3", [fw]))
            self.assertIn("framework folder", python_choice.refusal(fw / "out" / "python3", [fw]))

    def test_the_run_command_uses_the_chosen_python_and_says_so(self):
        framework = self.tmp / "fw"
        test_file = framework / "tests" / "test_x.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")   # an empty script is refused (round 93)
        chosen = self.make_venv("fw/.venv")
        context = {"args": SimpleNamespace(run="live", browser="headless", discover=0, run_timeout=0), "out": self.tmp / "out",
                   "logs": self.tmp / "logs", "report": {"stages": {"run": {}}}, "paths": {"results": str(self.tmp / "r")}}
        context["logs"].mkdir()
        seen = {}

        def fake_run(ctx, stage, argv, **kwargs):
            seen["argv"] = argv
            raise RuntimeError("stop here")
        out = io.StringIO()
        with mock.patch.object(run_stage, "playwright_spec", return_value=test_file), \
                mock.patch.object(run_stage, "run_command", fake_run), \
                mock.patch.object(run_stage, "script_heal_env", return_value={}), \
                mock.patch.object(run_stage, "script_selfheal", side_effect=lambda c, t, a, e: (a, e)), \
                mock.patch.object(run_stage, "script_target", return_value="python"), \
                redirect_stdout(out):
            with self.assertRaises(RuntimeError):
                run_stage.stage_run_python(context)
        self.assertEqual(seen["argv"][0], chosen)
        self.assertIn(f"Python: {chosen}", out.getvalue())


if __name__ == "__main__":
    unittest.main()
