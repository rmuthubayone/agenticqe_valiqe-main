"""
Caching on busy screens (ARC-07): the test-case list is made again only when a test case file changed, the URLs of
a test case are read again only when its file changed, and the JSON cache keeps a bounded number of files.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_caching.py -v
"""

import os
import time
import unittest
from unittest import mock

import helpers
from qeip import app_data, commands
from qeip.agent_config import AgentConfig
from qeip.apps import Apps
from qeip.commands import CommandBuilder
from qeip.config import Settings


class CachingTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.cb = CommandBuilder(self.paths, AgentConfig(self.paths), Apps(self.paths), Settings(self.paths))

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def write_case(self, name, url="https://shop.example.com/"):
        helpers.write(self.paths.tests_dir / name / "test_case.json",
                      {"objective": "o", "steps": [{"step": 1, "action": f"Open {url}"}]})

    def test_the_test_case_list_is_made_again_only_when_a_file_changed(self):
        self.write_case("t1")
        real = commands.load_find_test_cases(self.paths.src)
        calls = []

        def counting(root):
            calls.append(root)
            return real(root)

        with mock.patch.object(commands, "load_find_test_cases", return_value=counting):
            first = [t["name"] for t in self.cb.test_cases()]
            self.cb.test_cases()
            self.assertEqual(len(calls), 1, "nothing changed: the list is not made again")
            self.write_case("t2")
            self.assertEqual([t["name"] for t in self.cb.test_cases()], sorted(first + ["t2"]))
            self.assertEqual(len(calls), 2)
            target = self.paths.tests_dir / "t1" / "test_case.json"
            later = time.time() + 5
            os.utime(target, (later, later))
            self.cb.test_cases()
            self.assertEqual(len(calls), 3, "a changed file lists again")

    def test_a_test_cases_urls_are_read_again_only_when_it_changed(self):
        self.write_case("t1", "https://shop.example.com:8443/a")
        file = self.paths.tests_dir / "t1" / "test_case.json"
        reads = []
        real = app_data.read_json

        def counting(path, default=None):
            reads.append(path)
            return real(path, default)

        with mock.patch.object(app_data, "read_json", counting):
            self.assertEqual(app_data._test_urls(file), ("https://shop.example.com:8443/a",))
            app_data._test_urls(file)
            self.assertEqual(len(reads), 1)
            self.write_case("t1", "https://other.example.com/")
            later = time.time() + 5
            os.utime(file, (later, later))
            self.assertEqual(app_data._test_urls(file), ("https://other.example.com/",))

    def test_the_json_cache_is_bounded(self):
        with mock.patch.object(app_data, "CACHE_ENTRIES", 5):
            for n in range(12):
                helpers.write(self.paths.data / f"f{n}.json", {"n": n})
                self.assertEqual(app_data.cached_json(self.paths.data / f"f{n}.json"), {"n": n})
            self.assertLessEqual(len(app_data._CACHE), 5)
            self.assertEqual(app_data.cached_json(self.paths.data / "f0.json"), {"n": 0}, "read again when needed")


class TestListTests(unittest.TestCase):
    """BUG-49: the test case list keeps what it shows of each test with the test's file, reads a file again only
    when it changed (never stale), and is not pushed out of the cache by its own many tests."""

    def setUp(self):
        from qeip.pipeline_files import PipelineFiles
        from test_testcases import services
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.tc, _ = services(self.paths)
        self.files = PipelineFiles(self.paths, self.tc.commands)

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def listed(self):
        return {r["name"]: r for r in self.tc.overview(self.files.tests_overview())}

    def touch(self, path):
        later = time.time() + 5
        os.utime(path, (later, later))

    def counting_reads(self):
        """Patches every reader the list uses; returns the list of files read."""
        from qeip import pipeline_files, testcases
        reads = []

        def counting(real):
            def read(path, default=None):
                reads.append(str(path))
                return real(path, default)
            return read

        for module in (pipeline_files, testcases):
            patcher = mock.patch.object(module, "read_json", counting(module.read_json))
            patcher.start()
            self.addCleanup(patcher.stop)
        return reads

    def test_a_second_list_reads_no_file_and_a_change_is_shown_at_once(self):
        case = self.paths.tests_dir / "t1" / "test_case.json"
        helpers.write(case, {"objective": "Order a shirt", "steps": ["Open the application.", "Click Save"]})
        first = self.listed()["t1"]
        self.assertEqual((first["objective"], first["steps"], first["published"], first["last_report"]),
                         ("Order a shirt", 2, None, None))
        reads = self.counting_reads()
        self.assertEqual(self.listed()["t1"], first)
        self.assertEqual(reads, [], "nothing changed: no file is read again")

        helpers.write(case, {"objective": "Order a coat", "steps": ["Open the application.", "Click Save",
                                                                   "Type password \"hunter22\" in Password"]})
        self.touch(case)
        report = self.paths.generated / "t1" / "run_report.json"
        helpers.write(report, {"run": "r1", "robot": {"result": "PASS"}, "steps": [{"status": "MATCH"}]})
        suite = self.paths.output / "tests" / "t1.robot"
        helpers.write(suite, "*** Test Cases ***\nt1\n    No Operation\n")
        row = self.listed()["t1"]
        self.assertEqual((row["objective"], row["steps"]), ("Order a coat", 3), "the changed file is shown")
        self.assertEqual(len(row["warnings"]), 1, "the password written in the new step")
        self.assertEqual((row["last_report"]["run"], row["last_report"]["located"]), ("r1", 1))
        self.assertEqual(row["published"].replace("\\", "/"), self.paths.rel(suite).replace("\\", "/"))
        self.assertEqual(row["built_at"], suite.stat().st_mtime)

        report.unlink()
        suite.unlink()
        row = self.listed()["t1"]
        self.assertEqual((row["last_report"], row["published"], row["built_at"]), (None, None, None),
                         "a removed report or suite is not shown from the cache")

    def test_many_tests_are_not_pushed_out_of_the_cache_by_each_other(self):
        for n in range(30):
            helpers.write(self.paths.tests_dir / f"case_{n:02d}" / "test_case.json",
                          {"objective": f"o{n}", "steps": ["Click Save"]})
        with mock.patch.object(app_data, "CACHE_ENTRIES", 5):
            self.listed()
            reads = self.counting_reads()
            rows = self.listed()
        self.assertEqual(reads, [], "a list of more tests than the file cache holds reads none again")
        self.assertEqual(rows["case_07"]["objective"], "o7")

    def test_the_published_suites_are_those_published_suite_finds(self):
        from qeip.pipeline_files import published_suite, published_suites
        for name in ("Upper", "lower"):
            helpers.write(self.paths.output / "tests" / f"{name.lower() if name == 'lower' else name}.robot", "x")
        find = published_suites(self.paths)
        for name in ("Upper", "lower", "LOWER", "missing"):
            one = published_suite(self.paths, name)
            self.assertEqual(find(name)[0], one, name)
            self.assertEqual(find(name)[1], one.stat().st_mtime if one else None, name)

    def test_requests_asking_at_once_make_a_value_once(self):
        import threading
        made, started = [], threading.Event()
        release = threading.Event()

        def make():
            made.append(1)
            started.set()
            release.wait(10)
            return "value"

        got = []
        first = threading.Thread(target=lambda: got.append(app_data._cached("k-once", 1, make)))
        first.start()
        self.assertTrue(started.wait(10))
        second = threading.Thread(target=lambda: got.append(app_data._cached("k-once", 1, make)))
        second.start()
        time.sleep(0.2)
        release.set()
        first.join(10)
        second.join(10)
        self.assertEqual((got, len(made)), (["value", "value"], 1))


if __name__ == "__main__":
    unittest.main()
