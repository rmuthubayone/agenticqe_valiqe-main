"""
Run again (FWR-D, RUN-E): a finished run or suite run started again as it was asked for, or only for its failed
tests, and the link to triage. One request builder for every framework; the usual rules apply to the new request
(the right to start a run, the environment's approval, the quarantine, project separation).

Run (agent/intelligence/tests):
    python -m unittest test_rerun -v
"""

import tempfile
import unittest
from pathlib import Path

import helpers
from qeip import rerun
from qeip.auth import PROJECT
from qeip.frameworks import kept_filters
from test_identity import Server


def suite_job(kind="robot", **over):
    job = {"id": "j1", "kind": "suite", "status": "FAILED", "app": "demo", "env": "qa",
           "params": {"framework": "FwA", "kind": kind, "mode": "live", "suites": ["Tests/a.robot"],
                      "filters": {"include": ["smoke"], "variables": ["COLOR:red"]}},
           "summary": {"tests": [{"test": "FwA:a.One", "name": "One", "run": "PASS"},
                                 {"test": "FwA:a.Two", "name": "Two (x)", "run": "FAIL"},
                                 {"test": "FwA:a.Three", "name": "Three", "run": "ERROR"}]}}
    job.update(over)
    return job


class RequestOfTests(unittest.TestCase):
    def test_run_again_is_the_same_request_with_its_filters(self):
        kind, request = rerun.request_of(suite_job())
        self.assertEqual(kind, "suite")
        self.assertEqual(request, {"framework": "FwA", "suites": ["Tests/a.robot"], "app": "demo", "env": "qa",
                                   "include": ["smoke"], "variables": ["COLOR:red"]})
        dry = suite_job(params={**suite_job()["params"], "mode": "dry"})
        self.assertEqual(rerun.request_of(dry)[1]["dryrun"], True)

    def test_fwr_d_a_failed_test_carries_its_file_path_only_when_the_results_gave_it(self):
        job = suite_job("playwright", summary={"tests": [
            {"name": "TestPay \u203a test_card", "run": "FAIL", "source": "C:\\x\\tests\\test_cart.py",
             "file_path": "tests/test_cart.py"},
            {"name": "Two", "run": "FAIL", "source": "a.spec.ts"}]})
        picks = rerun.failed_tests(job)
        self.assertEqual(picks[0], {"name": "TestPay \u203a test_card", "file": "test_cart.py", "project": None,
                                    "path": "tests/test_cart.py"})
        self.assertEqual(picks[1], {"name": "Two", "file": "a.spec.ts", "project": None}, "other frameworks: as before")

    def test_fwr_d_the_tests_not_run_again_are_said_in_one_plain_line(self):
        job = suite_job(params={**suite_job()["params"], "not_rerun": [
            {"name": "a", "why": "quarantined"}, {"name": "<b>", "why": "quarantined"}]})
        self.assertEqual(rerun.not_rerun(job), "2 tests could not be run again: quarantined (a, <b>)")
        self.assertIsNone(rerun.not_rerun(suite_job()))
        one = suite_job(params={**suite_job()["params"], "not_rerun": [{"name": "a", "why": "no file"}]})
        self.assertTrue(rerun.not_rerun(one).startswith("1 test could not be run again: no file"))

    def test_the_failed_tests_are_named_the_same_way_for_every_framework(self):
        robot = rerun.request_of(suite_job("robot"), failed=True)[1]
        playwright = rerun.request_of(suite_job("playwright"), failed=True)[1]
        self.assertEqual(robot, playwright, "no branch on the framework")
        self.assertEqual([p["name"] for p in robot["test_exact"]], ["Two (x)", "Three"],
                         "whole names, as the framework wrote them")
        self.assertNotIn("test", robot)
        self.assertNotIn("include", robot, "the names pick the tests alone: Robot adds a tag selection to them")
        self.assertEqual(robot["suites"], ["Tests/a.robot"], "the rest is kept")

    def test_a_pipeline_run_is_taken_again_with_its_options_and_failed_tests(self):
        job = {"id": "r1", "kind": "run", "status": "DONE", "app": "demo", "env": "qa",
               "params": {"options": {"mode": "live", "parallel": 2}, "tests": "all", "app": "demo", "env": "qa",
                          "publish_framework": "FwA", "excluded": ["slow"]},
               "summary": {"tests": [{"test": "buy", "run": "FAIL"}, {"test": "pay", "run": "PASS"}]}}
        kind, request = rerun.request_of(job)
        self.assertEqual((kind, request["mode"], request["parallel"], request["tests"], request["exclude"]),
                         ("run", "live", 2, "all", ["slow"]))
        self.assertEqual(rerun.request_of(job, failed=True)[1]["tests"], ["buy"])

    def test_what_cannot_be_run_again_is_refused_in_plain_words(self):
        def why(job, failed=False):
            with self.assertRaises(ValueError) as caught:
                rerun.request_of(job, failed)
            return caught.exception.args[0]["job"]
        self.assertIn("still running", why(suite_job(status="RUNNING")))
        self.assertIn("still running", why(suite_job(status="QUEUED"), True))
        all_passed = suite_job(summary={"tests": [{"test": "a", "name": "a", "run": "PASS"}]})
        self.assertIn("no test failed", why(all_passed, True))
        self.assertEqual(rerun.request_of(all_passed)[0], "suite", "run again still works")
        self.assertIn("own computer", why(suite_job(params={**suite_job()["params"], "from_local_program": True})))
        self.assertIn("only a run", why(dict(suite_job(), kind="build")))
        self.assertIn("not kept", why(suite_job(params={"framework": "FwA"})))

    def test_each_failed_test_carries_its_file_and_project_without_the_project_mark(self):
        job = suite_job(summary={"tests": [
            {"test": "F:e2e/shop.spec.ts::Pay [chromium]", "name": "Pay [chromium]", "project": "chromium",
             "source": "Apps\\demo\\e2e\\shop.spec.ts", "run": "FAIL"},
            {"test": "F:e2e/shop.spec.ts::Pay [firefox]", "name": "Pay [firefox]", "project": "firefox",
             "source": "Apps/demo/e2e/shop.spec.ts", "run": "PASS"},
            {"test": "F:e2e/shop.spec.ts::Pay [chromium]", "name": "Pay [chromium]", "project": "chromium",
             "source": "Apps/demo/e2e/shop.spec.ts", "run": "FAIL"},
            {"test": "F:a.Two", "name": "Two [x]", "run": "FAIL"}]})
        self.assertEqual(rerun.request_of(job, failed=True)[1]["test_exact"],
                         [{"name": "Pay", "file": "shop.spec.ts", "project": "chromium"},
                          {"name": "Two [x]", "file": None, "project": None}],
                         "once each; a bracket in a name is kept when it is not the project mark")

    def test_the_hidden_variables_are_told(self):
        self.assertIsNone(rerun.not_repeated(suite_job()))
        job = suite_job(params={**suite_job()["params"], "filters_hidden": 2})
        self.assertEqual(rerun.not_repeated(job), "2 variables were hidden and not repeated: add them again")
        job["params"]["filters_hidden"] = 1
        self.assertEqual(rerun.not_repeated(job), "1 variable was hidden and not repeated: add it again")


class ExactNameTests(unittest.TestCase):
    """The failed tests are picked by their whole names, as each framework's map says."""

    def run_map(self, target):
        from qeip.frameworks import run_map
        return run_map(target)

    def test_a_playwright_name_picks_that_test_alone_tags_and_folders_allowed(self):
        """The text Playwright's --grep matches: ' <project> <spec file> <describe> <tags> <title> <tags>'."""
        import re
        from qeip.frameworks import exact_patterns
        errors = {}
        pick = exact_patterns(self.run_map("playwright-ts"), [
            {"name": "pay", "file": "shop.spec.ts"}, {"name": "Cart › Pay (card) #2", "file": "shop.spec.ts"},
            {"name": "Login", "file": "auth.spec.ts", "project": "firefox"}], errors)
        self.assertEqual(errors, {})
        grep = re.compile("|".join(pick), re.I)
        for title, wanted in ((" chromium shop.spec.ts pay", True),
                              (" chromium e2e/shop.spec.ts pay @priority-high @smoke", True),
                              (" chromium e2e\\shop.spec.ts pay", True),
                              (" chromium shop.spec.ts Login and pay", False),
                              (" chromium myshop.spec.ts pay", False),
                              (" chromium shop.spec.ts Cart pay", False),
                              (" chromium shop.spec.ts Cart @area Pay (card) #2 @smoke", True),
                              (" chromium shop.spec.ts Cart Pay (card) #20", False),
                              (" chromium shop.spec.ts Pay (card) #2", False),
                              (" firefox tests/auth.spec.ts Login @smoke", True),
                              (" chromium tests/auth.spec.ts Login", False)):
            self.assertEqual(bool(grep.search(title)), wanted, title)

    def test_a_playwright_test_whose_file_is_not_known_is_not_picked_loosely(self):
        from qeip.frameworks import exact_patterns
        errors = {}
        self.assertEqual(exact_patterns(self.run_map("playwright-ts"), [{"name": "Login", "file": None}], errors), [])
        self.assertIn("not known", errors["test_exact"])

    def test_a_robot_name_is_matched_whole_and_odd_characters_keep_their_length(self):
        import fnmatch
        from qeip.frameworks import exact_patterns
        errors = {}
        pick = exact_patterns(self.run_map("robot"), ["Login", "Pay (card) #2"], errors)
        self.assertEqual(pick, ["Login", "Pay ?card? ?2"])
        self.assertFalse(fnmatch.fnmatchcase("Login and pay", pick[0]))
        self.assertTrue(fnmatch.fnmatchcase("Pay (card) #2", pick[1]))
        self.assertFalse(fnmatch.fnmatchcase("Pay (card) #20", pick[1]))

    def test_a_framework_whose_map_has_no_exact_match_says_so_instead_of_matching_loosely(self):
        from qeip.frameworks import exact_patterns
        errors = {}
        self.assertEqual(exact_patterns(self.run_map("pytest"), ["login"], errors), [])
        self.assertIn("exact name", errors["test_exact"])


class KeptFiltersTests(unittest.TestCase):
    def test_a_suite_run_keeps_its_filters_without_secrets_and_the_failed_rerun_keeps_the_quarantine(self):
        with helpers.temp_repo() as paths:
            from qeip.api import Platform
            platform = helpers.choose_framework(Platform(paths, start_threads=False))
            try:
                fw = platform.frameworks.list()[0]["name"]
                request = {"framework": fw, "suites": ["Tests"], "include": ["smoke"], "test": ["Seed"],
                           "variables": ["COLOR:red", "API_TOKEN:abc", "DB_PASSWORD:x"], "app": "demo"}
                with tempfile.TemporaryDirectory() as tmp:
                    argv, cwd, env, params, title = platform.frameworks.run_command(request, Path(tmp))
                    self.assertEqual(params["filters"], {"include": ["smoke"], "test": ["Seed"],
                                                         "variables": ["COLOR:red"]}, "no secret-looking variable")
                    self.assertEqual(params["filters_hidden"], 2, "the job says how many were not kept")
                    job = {"id": "x", "kind": "suite", "status": "FAILED", "app": "demo", "params": params,
                           "summary": {"tests": [{"test": f"{fw}:Seed", "name": "Seed", "run": "FAIL"}]}}
                    _, again = rerun.request_of(job, failed=True)
                    self.assertEqual(again["test_exact"], [{"name": "Seed", "file": None, "project": None}])
                    # the flakiness quarantine still applies to the new request
                    held = [f"{fw}:Tests/Seed.robot::Seed"]
                    argv, cwd, env, params, title = platform.frameworks.run_command(again, Path(tmp), held)
                    self.assertEqual(params["excluded"], held)
                    self.assertIn("--prerunmodifier", argv)
                    self.assertEqual(argv[argv.index("--test") + 1], "Seed", "picked by its whole name")
            finally:
                platform.close()

    def test_no_filters_nothing_kept(self):
        self.assertEqual(kept_filters({"framework": "f", "suites": ["."]}), {})


class RerunRouteTests(Server):
    """Over the real server with sign-in on."""

    def setUp(self):
        super().setUp()
        from test_environments import ENVS
        self.p.apps.save_environments("demo", ENVS)
        self.started = []

        def fake(kind, req, actor="local"):
            self.started.append((kind, req))
            return [self.p.store.create_job(kind, app=req.get("app"), env=req.get("env"), title="again", command="c",
                                            params={})]
        self.p._submit = fake
        self.p._submit_suite_run = lambda req, actor="local": fake("suite", req, actor)[0]
        for name, role in (("tess", "test_engineer"), ("vic", "viewer")):
            self.add_user(name, role)
        self.tess, self.vic = self.chosen_password("tess"), self.chosen_password("vic")

    def finished(self, env="qa", project=None, status="FAILED", **over):
        mark = PROJECT.set(project) if project else None
        try:
            job = suite_job(env=env, **over)
            jid = self.p.store.create_job("suite", app="demo", env=env, title="run", command="c", params=job["params"])
        finally:
            if mark is not None:
                PROJECT.reset(mark)
        self.p.store.update_job(jid, status=status, summary=job["summary"])
        return jid

    def again(self, jid, who, failed=False):
        return self.call(f"/api/jobs/{jid}/rerun", "POST", {"failed": failed}, cookie=who)

    def test_run_again_and_the_failed_tests_again_start_a_new_job(self):
        jid = self.finished()
        status, body, _ = self.again(jid, self.tess)
        self.assertEqual(status, 200, body)
        self.assertEqual(self.started[-1][1]["suites"], ["Tests/a.robot"])
        self.assertNotIn("test", self.started[-1][1])
        self.assertIsNone(body["note"])
        status, body, _ = self.again(jid, self.tess, failed=True)
        self.assertEqual(status, 200, body)
        self.assertEqual([p["name"] for p in self.started[-1][1]["test_exact"]], ["Two (x)", "Three"])
        self.assertEqual(len(self.p.store.rows("audit", {"action": "job_rerun"})), 2)

    def test_a_rerun_says_which_variables_were_not_carried_over(self):
        jid = self.finished(params={"framework": "FwA", "kind": "robot", "mode": "live", "suites": ["Tests/a.robot"],
                                    "filters": {}, "filters_hidden": 2})
        status, body, _ = self.again(jid, self.tess)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["note"], "2 variables were hidden and not repeated: add them again")

    def test_misuse_no_right_other_project_running_job_nothing_failed(self):
        jid = self.finished()
        self.assertEqual(self.again(jid, self.vic)[0], 403, "a viewer may not start a run")
        other = self.finished(project="team-w")
        self.assertEqual(self.again(other, self.tess)[0], 403, "another project's job")
        self.assertEqual(self.again("no-such-job", self.tess)[0], 404)
        running = self.finished(status="RUNNING")
        status, body, _ = self.again(running, self.tess)
        self.assertEqual(status, 400)
        self.assertIn("still running", str(body))
        passed = self.finished(summary={"tests": [{"test": "a", "name": "a", "run": "PASS"}]})
        self.assertEqual(self.again(passed, self.tess, failed=True)[0], 400)
        self.assertEqual(self.started, [], "nothing was started by any of these")

    def test_an_environment_that_needs_approval_still_waits(self):
        jid = self.finished(env="stage")
        status, body, _ = self.again(jid, self.tess)
        self.assertEqual(status, 202, body)
        self.assertIn("approval", body)
        self.assertEqual(self.started, [], "nothing runs before the approval")


if __name__ == "__main__":
    unittest.main()
