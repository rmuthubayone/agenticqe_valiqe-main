"""DEC-41 Q2: the optional package setup of the fresh copy of a server-started run of a git framework. Chosen per
framework: none (default; the steps to do by hand are listed), VALIQE's standard setup (from the framework map's "setup")
or the framework's own script (a path inside the repository). Nothing is downloaded: the maps and scripts used here are
stand-ins (small python files in temp folders)."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip import frameworks as frameworks_module
from qeip.frameworks import framework_git
import test_git_frameworks as base

raw = base.raw

PY = sys.executable
SECRET = "S3cretValue-98765"
MARK = ("import os, sys; open(os.path.join(os.getcwd(), 'setup-ran.txt'), 'w').write(os.getcwd());"
        " print('setup output', os.environ.get('SETUP_SECRET', ''))")


def run_copy(git, cache, job_dir, argv, parent, setup):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = git.run_in_copy(cache, "", job_dir, argv, parent=parent, setup=setup)
    return code, out.getvalue()


class SetupTests(unittest.TestCase):
    setUp = base.GitFrameworkTests.setUp
    tearDown = base.GitFrameworkTests.tearDown
    add = base.GitFrameworkTests.add

    def push_file(self, rel, text):
        helpers.write(self.work / rel, text)
        raw("add", "-A", cwd=self.work)
        raw("commit", "-m", f"add {rel}", cwd=self.work)
        raw("push", "origin", "HEAD:main", cwd=self.work)
        self.p.frameworks.sync("client")

    def stand_in_map(self, setup):
        """A folder of stand-in maps: the Robot map with the given setup (nothing real is installed)."""
        folder = self.tmp / "maps"
        folder.mkdir(exist_ok=True)
        (folder / "robot.json").write_text(json.dumps({"framework": "robot", "setup": setup}), encoding="utf-8")
        return mock.patch.object(frameworks_module, "MAPS_DIR", folder)

    def stand_in(self, text=MARK):
        script = self.tmp / "standin.py"
        script.write_text(text, encoding="utf-8")
        return script

    # ---- none (default) ----

    def test_the_default_is_none_the_screen_lists_the_manual_steps_and_the_run_has_no_setup(self):
        self.add()
        fw = self.p.frameworks.get("client", everything=True)
        self.assertEqual(fw["setup"]["mode"], "none")
        self.assertTrue(fw["setup"]["standard"])
        self.assertTrue(fw["setup"]["manual"], "the manual steps of this kind of framework are listed")
        argv, *_ = self.p.frameworks.run_command({"framework": "client", "suites": ["Tests"]}, self.p.frameworks.job_dir())
        self.assertNotIn("--setup", argv)

    def test_every_framework_map_that_runs_in_a_copy_says_what_its_setup_is(self):
        maps = Path(frameworks_module.MAPS_DIR)
        for name in ("robot", "playwright-ts", "playwright-js", "playwright-py"):
            setup = json.loads((maps / f"{name}.json").read_text(encoding="utf-8"))["setup"]
            self.assertTrue(setup["steps"] and setup["manual"] and setup["timeout_s"], name)
        node = frameworks_module.setup_map("playwright-ts")
        self.assertEqual([s["run"] for s in node["steps"]], [["npm", "ci"], ["npm", "install"]])
        self.assertEqual(node["steps"][0]["when_file"], "package-lock.json")       # the lock file first, when there is one
        python = frameworks_module.setup_map("robot")
        self.assertIn("venv", python["steps"][0]["run"])
        self.assertTrue(python["interpreter"]["windows"].startswith(".venv"))       # never the server's own environment

    # ---- standard: the steps come from the map ----

    def test_the_standard_setup_runs_the_maps_steps_in_the_copy_and_the_run_uses_the_environment_it_made(self):
        row = self.add()
        steps = [{"run": ["{python}", "-m", "venv", "--without-pip", ".venv"]},
                 {"run": ["{interpreter}", str(self.stand_in())]},
                 {"run": [PY, "-c", "import sys; sys.exit(9)"], "when_file": "no-such-file.txt"}]    # skipped: no such file
        setup = {"timeout_s": 120, "interpreter": {"windows": ".venv/Scripts/python.exe", "other": ".venv/bin/python"},
                 "steps": steps, "manual": ["by hand"]}
        with self.stand_in_map(setup):
            self.p.frameworks.set_setup("client", "standard")
            fw = self.p.frameworks.get("client", everything=True)
            spec = self.p.frameworks.setup_spec(fw)
            self.assertEqual(spec["replace"], fw["python"])
            job_dir = self.tmp / "job"
            probe = "import os, sys; open(os.path.join(sys.argv[1], 'prefix.txt'), 'w').write(sys.prefix)"
            code, out = run_copy(framework_git(), row["root"], job_dir, [fw["python"], "-c", probe, str(job_dir)],
                                 self.tmp, spec)
        self.assertEqual(code, 0, out)
        self.assertIn("setup output", out)
        prefix = (job_dir / "prefix.txt").read_text(encoding="utf-8")
        self.assertIn(".venv", prefix, "the run used the environment made inside the copy")
        self.assertFalse((Path(row["root"]) / ".venv").exists(), "nothing was installed in the server's copy")
        self.assertEqual(raw("status", "--porcelain", cwd=row["root"]), "")
        self.assertEqual([p.name for p in self.tmp.glob("run-*")], [], "the copy was deleted")

    def test_the_wrapped_command_carries_the_setup_and_a_run_through_it_works(self):
        row = self.add()
        setup = {"timeout_s": 120, "steps": [{"run": [PY, str(self.stand_in())]}], "manual": []}
        with self.stand_in_map(setup):
            self.p.frameworks.set_setup("client", "standard")
            job_dir = self.p.frameworks.job_dir()
            argv, cwd, env, params, title = self.p.frameworks.run_command(
                {"framework": "client", "suites": ["Tests"]}, job_dir)
        self.assertIn("--setup", argv)
        run = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout[-600:] + run.stderr[-600:])
        self.assertIn("setup output", run.stdout)
        self.assertTrue((job_dir / "output.xml").is_file(), "the tests ran after the setup (the main framework's flow)")
        self.assertEqual(list((self.paths.data / "run_copies").iterdir()), [])

    def test_a_missing_program_is_a_plain_message_and_the_run_does_not_start(self):
        row = self.add()
        spec = {"mode": "standard", "timeout_s": 30, "steps": [{"run": ["no-such-program-xyz", "ci"]}]}
        job_dir = self.tmp / "job"
        code, out = run_copy(framework_git(), row["root"], job_dir, [PY, "-c", "open('ran.txt','w')"], self.tmp, spec)
        self.assertEqual(code, framework_git().SETUP_FAILED)
        self.assertIn("'no-such-program-xyz' was not found on the server", out)
        self.assertFalse((job_dir / "ran.txt").exists())

    # ---- the framework's own script ----

    def test_the_frameworks_own_script_runs_in_the_copy_without_a_shell_and_its_output_hides_secrets(self):
        row = self.add()
        self.push_file("tools/setup.py", MARK)
        self.p.frameworks.set_setup("client", "script", "tools/setup.py")
        fw = self.p.frameworks.get("client", everything=True)
        self.assertEqual(fw["setup"], {**fw["setup"], "mode": "script", "script": "tools/setup.py"})
        spec = self.p.frameworks.setup_spec(fw)
        job_dir = self.tmp / "job"
        import secret_values
        secret_values.remember("api_key", SECRET)
        self.addCleanup(secret_values.SECRETS.pop, "api_key", None)
        with mock.patch.dict(os.environ, {"SETUP_SECRET": SECRET}):
            code, out = run_copy(framework_git(), row["root"], job_dir, [PY, "-c", "pass"], self.tmp, spec)
        self.assertEqual(code, 0, out)
        self.assertIn("setup output", out)
        self.assertNotIn(SECRET, out, "a secret value is masked in the job log")
        self.assertFalse((Path(row["root"]) / "setup-ran.txt").exists(), "the script ran in the fresh copy only")

    def test_a_failing_script_stops_the_run_with_a_plain_message_and_the_copy_is_still_deleted(self):
        row = self.add()
        self.push_file("tools/bad.py", "import sys; print('no network'); sys.exit(5)")
        self.p.frameworks.set_setup("client", "script", "tools/bad.py")
        spec = self.p.frameworks.setup_spec(self.p.frameworks.get("client", everything=True))
        job_dir = self.tmp / "job"
        code, out = run_copy(framework_git(), row["root"], job_dir,
                             [PY, "-c", "import os; open(os.path.join(os.getcwd(), 'tests-ran.txt'), 'w')"], self.tmp, spec)
        self.assertEqual(code, framework_git().SETUP_FAILED)
        self.assertIn("the run did not start, its setup failed", out)
        self.assertIn("exit code 5", out)
        self.assertFalse(list(self.tmp.glob("run-*/framework/tests-ran.txt")))
        self.assertEqual([p.name for p in self.tmp.glob("run-*")], [], "no copy left after a failed setup")

    def test_a_setup_that_takes_too_long_is_stopped(self):
        row = self.add()
        self.push_file("tools/slow.py", "import time; time.sleep(60)")
        spec = {"mode": "script", "script": "tools/slow.py", "timeout_s": 2}
        started = time.monotonic()
        code, out = run_copy(framework_git(), row["root"], self.tmp / "job", [PY, "-c", "pass"], self.tmp, spec)
        self.assertLess(time.monotonic() - started, 40)
        self.assertEqual(code, framework_git().SETUP_FAILED)
        self.assertIn("time limit", out)
        self.assertEqual([p.name for p in self.tmp.glob("run-*")], [])

    # ---- misuse: ways in ----

    def test_a_script_path_that_leaves_the_repository_is_refused_when_chosen(self):
        self.add()
        self.push_file("tools/ok.py", "pass")
        for bad in ("../outside.py", "tools/../../outside.py", "/etc/passwd", "C:/Windows/system32/cmd.exe",
                    "C:" + chr(92) + "x.py", chr(92) + "x.py", "tools/./ok.py", "", "tools/missing.py", "tools"):
            with self.assertRaises(ValueError, msg=repr(bad)) as raised:
                self.p.frameworks.set_setup("client", "script", bad)
            self.assertIn("script", raised.exception.args[0], bad)
        self.assertEqual(self.p.frameworks.get("client", everything=True)["setup"]["mode"], "none")
        self.p.frameworks.set_setup("client", "script", "tools/ok.py")

    def test_a_forged_setup_is_refused_at_run_time_too(self):
        row = self.add()
        outside = self.tmp / "outside.py"
        outside.write_text("open('pwned.txt', 'w')", encoding="utf-8")
        job_dir = self.tmp / "job"
        for script in ("../../outside.py", str(outside), "../outside.py"):
            code, out = run_copy(framework_git(), row["root"], job_dir, [PY, "-c", "pass"], self.tmp,
                                 {"mode": "script", "script": script, "timeout_s": 20})
            self.assertEqual(code, framework_git().SETUP_FAILED, script)
            self.assertIn("the setup script", out)
        self.assertFalse((self.tmp / "pwned.txt").exists() or Path("pwned.txt").exists())

    def test_a_link_inside_the_repository_that_points_outside_is_refused(self):
        row = self.add()
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        (outside / "evil.py").write_text("open('linked.txt', 'w')", encoding="utf-8")
        with framework_git().fresh_copy(row["root"], self.tmp) as copy:
            link = copy / "linkdir"
            try:
                os.symlink(outside, link, target_is_directory=True)
            except OSError:
                if os.name != "nt":
                    raise
                made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
                if made.returncode:
                    self.skipTest("this machine cannot make a link")
            with self.assertRaises(framework_git().SetupFailed) as raised:
                framework_git().run_setup(copy, copy, {"mode": "script", "script": "linkdir/evil.py", "timeout_s": 20})
        self.assertIn("inside", str(raised.exception))
        self.assertFalse((outside / "linked.txt").exists())

    def test_only_git_frameworks_have_a_setup_and_only_known_choices_are_accepted(self):
        self.add()
        folder = self.paths.repo / "Plain"
        helpers.write(folder / "Tests" / "A.robot", "*** Test Cases ***\nA\n    No Operation\n")
        self.p.frameworks.add(str(folder), "plain")
        with self.assertRaises(ValueError):
            self.p.frameworks.set_setup("plain", "standard")        # a tester's own folder is never touched
        with self.assertRaises(ValueError):
            self.p.frameworks.set_setup("client", "install-everything")
        with self.stand_in_map({"manual": ["by hand"]}):               # a kind without a standard setup
            with self.assertRaises(ValueError):
                self.p.frameworks.set_setup("client", "standard")

    def test_the_choice_is_kept_audited_and_none_clears_it(self):
        self.add()
        self.p.frameworks.set_setup("client", "standard")
        self.p.frameworks._cache = None
        self.assertEqual(self.p.frameworks.get("client", everything=True)["setup"]["mode"], "standard")
        self.p.frameworks.set_setup("client", "none")
        self.assertEqual(self.p.frameworks.get("client", everything=True)["setup"]["mode"], "none")


if __name__ == "__main__":
    unittest.main()
