"""
Concrete steps from the platform (qeip/concrete.py): the proposal job's
command, the person's decision on each step and the new test case they
make, with the real pipeline code copied in (read only). No job runs and
no Claude call is made.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_concrete.py -v
"""

import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers
from qeip.agent_config import AgentConfig
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.concrete import ConcreteSteps, JOB_KIND
from qeip.config import Settings, read_json
from qeip.testcases import TestCases

REAL_SRC = Path(__file__).resolve().parents[2] / "src"

PROPOSALS = {
    "test_case": "x", "made": "2026-10-23 10:00:00", "objective": "Sign in", "preconditions": "",
    "expected_results": ["Signed in."], "pages": ["home"], "claude": [],
    "steps": [
        {"index": 1, "abstract": "Open the application.", "proposed": ["Open the application"], "evidence": [{}],
         "problems": [], "question": "", "note": "", "decision": None, "final": None},
        {"index": 2, "abstract": "Log in.", "proposed": ['Click on "My Account"', 'Click on "Sign In"'],
         "evidence": [{}, {}], "problems": [], "question": "", "note": "", "decision": None, "final": None},
    ],
}


class Runner:
    """A stand-in for the job runner: the jobs it was given."""

    def __init__(self):
        self.jobs = []

    def submit(self, kind, argv, **options):
        self.jobs.append((kind, argv, options))
        return f"job{len(self.jobs)}"


class ConcreteTests(unittest.TestCase):

    def services(self, paths):
        # the neighbours popped below are imported again from this test's temp copy; put the earlier ones back after
        # the test, or the next test module in the process finds them pointing at a folder that is gone (NEW-20)
        packages = [p.name for p in REAL_SRC.iterdir() if (p / "__init__.py").is_file()]  # prompts/ (ARC-52) ...
        before = {p.stem: sys.modules.get(p.stem) for p in REAL_SRC.glob("*.py")}
        before.update({name: module for name, module in sys.modules.items()
                       if name.split(".")[0] in packages})

        def restore():
            for name in [n for n in sys.modules if n.split(".")[0] in packages and n not in before]:
                sys.modules.pop(name, None)        # this test's copies of the packages
            for name, module in before.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        self.addCleanup(restore)
        for path in REAL_SRC.glob("*.py"):
            shutil.copy2(path, paths.src / path.name)
            # concrete_steps.py imports its neighbours by name: not another test's copies.
            sys.modules.pop(path.stem, None)
        for path in REAL_SRC.glob("*.json"):       # the pipeline's data files (action catalog, word lists ...)
            shutil.copy2(path, paths.src / path.name)
        shutil.copytree(REAL_SRC / "framework_maps", paths.src / "framework_maps", dirs_exist_ok=True)  # the maps
        for name in packages:                       # the pipeline's packages: the orchestrator imports prompts
            shutil.copytree(REAL_SRC / name, paths.src / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            for loaded in [n for n in sys.modules if n.split(".")[0] == name]:
                sys.modules.pop(loaded, None)
        commands = CommandBuilder(paths, AgentConfig(paths), Apps(paths), Settings(paths))
        store = mock.Mock()
        store.list_jobs.return_value = []
        store.active_jobs.return_value = []         # the queued and running ones, read whole (NEW-214)
        runner = Runner()
        return ConcreteSteps(paths, commands, TestCases(paths, commands), runner, store), runner, store

    def test_the_job_proposes_into_the_tests_generated_folder(self):
        with helpers.temp_repo() as paths:
            concrete, runner, _ = self.services(paths)
            self.assertEqual(concrete.start("t1"), "job1")
            kind, argv, options = runner.jobs[0]
            self.assertEqual(kind, JOB_KIND)
            self.assertEqual(argv[1:4], [str(paths.src / "concrete_steps.py"), "--test-case",
                                         str(paths.agent / "input" / "test_cases" / "t1" / "test_case.json")])
            self.assertEqual(argv[-1], str(paths.generated / "t1" / "concrete_steps.json"))
            self.assertEqual(options["params"], {"test": "t1"})
            with self.assertRaises(KeyError):
                concrete.start("../escape")
            with self.assertRaises(KeyError):
                concrete.start("NoSuchTest")

    def test_a_second_job_waits_for_the_first(self):
        with helpers.temp_repo() as paths:
            concrete, _, store = self.services(paths)
            store.list_jobs.return_value = [{"id": "job9", "status": "RUNNING", "params": {"test": "t1"}}]
            store.active_jobs.return_value = store.list_jobs.return_value
            with self.assertRaises(ValueError):
                concrete.start("t1")
            self.assertEqual(concrete.get("t1")["job"], {"id": "job9", "status": "RUNNING"})

    def test_decisions_make_a_new_test_case_and_the_abstract_one_stays(self):
        with helpers.temp_repo() as paths:
            concrete, _, _ = self.services(paths)
            helpers.write(paths.generated / "t1" / "concrete_steps.json", PROPOSALS)
            before = read_json(paths.agent / "input" / "test_cases" / "t1" / "test_case.json")

            concrete.decide("t1", 1, "accept")
            with self.assertRaises(ValueError):
                concrete.save("t1", "t1_concrete")                  # step 2 not decided
            with self.assertRaises(ValueError):
                concrete.decide("t1", 2, "edit", ["the sign-in dialog"])   # no action word
            concrete.decide("t1", 2, "edit", ['Click on "My Account"', 'Type ||me@x.com|| in the "Email" field'])
            concrete.save("t1", "t1_concrete")

            saved = read_json(paths.agent / "input" / "test_cases" / "t1_concrete" / "test_case.json")
            self.assertEqual(saved["steps"], ["Open the application", 'Click on "My Account"',
                                              'Type ||me@x.com|| in the "Email" field'])
            self.assertEqual(saved["expected_results"], ["Signed in."])
            self.assertEqual(read_json(paths.agent / "input" / "test_cases" / "t1" / "test_case.json"), before)
            self.assertEqual(concrete.get("t1")["proposals"]["saved_as"], "t1_concrete")
            with self.assertRaises(ValueError):
                concrete.save("t1", "t1_concrete")                  # the name is taken

    def test_no_proposal_yet(self):
        with helpers.temp_repo() as paths:
            concrete, _, _ = self.services(paths)
            self.assertIsNone(concrete.get("t1")["proposals"])
            with self.assertRaises(ValueError):
                concrete.decide("t1", 1, "accept")


if __name__ == "__main__":
    unittest.main()
