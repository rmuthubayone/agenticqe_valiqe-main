"""
NEW-102: a run of "all tests" takes the built tests only - the same tests the Run form lists and counts
(Platform.runnable_tests) - and never starts a test case that has no built test.
"""

import unittest
import unittest.mock
from pathlib import Path

import helpers
from qeip import built_tests
from qeip.api import Platform


class RunOfAll(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.platform = helpers.choose_framework(Platform(self.paths, start_threads=False))
        self.platform.app_data.assign("t1", "demo")
        self.platform.app_data.assign("single", "demo")

    def tearDown(self):
        self.platform.close()
        self._repo.__exit__(None, None, None)

    def built(self, *names):
        """tests_overview as if only these tests had a published suite (the shared answer, NEW-151)."""
        return unittest.mock.patch.object(
            built_tests.BuiltTests, "finder",
            lambda self, wanted=None: (lambda name: (Path("S") / name, 1.0) if name in names else (None, None)))

    def run_command(self, req=None):
        ids = self.platform.submit("run", {"app": "demo", "tests": "all", "mode": "dry", **(req or {})})
        try:
            return self.platform.store.get_job(ids[0])["command"]
        finally:
            for job in ids:
                self.platform.runner.cancel(job)

    def test_the_forms_list_and_the_servers_all_are_one_set_of_tests(self):
        with self.built("t1"):
            rows = self.platform.tests_overview("demo")
            self.assertEqual(sorted(r["name"] for r in rows), ["single", "t1"])
            self.assertEqual(self.platform.runnable_tests("demo"), ["t1"],
                             "what the form lists as built (published) and counts in All tests (1)")
            argv = self.run_command()
            excluded = argv[argv.index("--exclude") + 1:]
            self.assertIn("single", excluded, "a test case never built is not started by All")
            self.assertNotIn("t1", excluded)

    def test_all_built_leaves_nothing_out_and_none_built_is_refused_with_the_way_forward(self):
        with self.built("t1", "single"):
            self.assertNotIn("--exclude", self.run_command())
        with self.built():
            with self.assertRaises(ValueError) as caught:
                self.platform.submit("run", {"app": "demo", "tests": "all", "mode": "dry"})
            self.assertIn("build them in Builds first", str(caught.exception.args[0]["tests"]))

    def test_a_test_picked_by_name_and_the_quarantine_keep_working_beside_it(self):
        with self.built("t1"):
            argv = self.run_command({"tests": ["t1"]})
            self.assertIn("t1", " ".join(argv))
            self.assertNotIn("--exclude", argv)
        with self.built("t1", "single"):
            self.platform.flakiness.quarantine("single", "flaky")
            argv = self.run_command()
            self.assertEqual(argv[argv.index("--exclude") + 1:], ["single"], "the quarantine leaves it out as before")

    def test_a_request_cannot_set_what_the_server_works_out(self):
        # misuse: none_built and other_apps are worked out on the server, never taken from a request
        with self.built("t1"):
            argv = self.run_command({"none_built": True, "other_apps": ["t1"]})
            excluded = argv[argv.index("--exclude") + 1:]
            self.assertEqual(excluded, ["single"], "t1 still runs; only the unbuilt test is left out")

    def test_the_run_form_lists_the_same_built_tests_it_counts(self):
        source = (helpers.PLATFORM / "ui" / "js" / "views" / "jobforms.js").read_text(encoding="utf-8")
        self.assertIn("const built = tests.filter((t) => t.published);", source)
        self.assertIn("testPicker(built, \"r\", empty)", source)


if __name__ == "__main__":
    unittest.main()
