"""
NEW-113: what runs after discovery rounds is decided when the rounds end. The framework's own run is not queued
with them (and then cancelled): a passing discovery run leaves one job and no notice; one that ends without passing
queues the run once, also after a portal restart between the two; a person's own cancel still says cancelled.
"""

import json
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_playwright_frameworks import CONFIG


def make_platform(paths):
    ws = paths.repo / "ws"
    helpers.write(ws / "shop" / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
    helpers.write(ws / "shop" / "Tests" / "Cart.robot", "*** Test Cases ***\nPasses\n    No Operation\n")
    pw = ws / "pw"
    helpers.write(pw / "playwright.config.ts", CONFIG)
    helpers.write(pw / "node_modules" / "@playwright" / "test" / "cli.js", "// Playwright's CLI\n")
    helpers.write(pw / "node_modules" / "exceljs" / "package.json", "{}")
    helpers.write(paths.tests_dir / "Checkout.json",
                  json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
    p = Platform(paths, start_threads=False)
    p.settings.save({"frameworks.workspace": "ws"})
    p.frameworks.apply_active()
    p.frameworks.activate("pw")
    p.runner.pause()                 # queued jobs stay queued: the test ends them itself
    return p


class FollowUpAfterDiscovery(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = make_platform(self.paths)
        self.owned = mock.patch.object(self.p.app_data, "owned", return_value=None)
        self.owned.start()

    def tearDown(self):
        self.owned.stop()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def rounds(self):
        (job_id,) = self.p.submit("run", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": 2})
        return job_id

    def end(self, job_id, status):
        """The discovery run's process ended: its status saved, then its finish hooks (jobs.py _finish)."""
        self.p.store.update_job(job_id, status=status, exit_code=0 if status == "DONE" else 1)
        self.p.runner._finish(job_id)
        return self.p.store.get_job(job_id)

    def suites(self):
        return self.p.store.list_jobs(kind="suite", limit=10)

    def statuses(self):
        return sorted({j["status"] for j in self.p.store.list_jobs(limit=50)})

    def test_a_passing_discovery_run_leaves_one_job_no_cancelled_job_and_says_its_results_are_the_runs(self):
        job_id = self.rounds()
        self.assertEqual(len(self.p.store.list_jobs(limit=50)), 1, "nothing queued up front")
        job = self.end(job_id, "DONE")
        self.assertEqual((self.suites(), "CANCELLED" in self.statuses()), ([], False))
        follow = job["params"]["follow_up"]
        self.assertIn("results are the run's", follow["note"])
        self.assertNotIn("queued", follow)
        self.assertNotIn("req", follow, "the request is kept only to queue it")

    def test_a_discovery_run_that_ends_without_passing_queues_the_framework_run_once_linked_to_it(self):
        job_id = self.rounds()
        job = self.end(job_id, "FAILED")
        (suite,) = self.suites()
        self.assertEqual((suite["status"], suite["params"]["after_discovery"]), ("QUEUED", job_id))
        self.assertEqual(job["params"]["follow_up"]["queued"], suite["id"])
        self.assertIsNone(self.p.runner._specs.get(suite["id"], {}).get("after"), "nothing waits: it is queued after")
        self.p.runner._finish(job_id)                       # a second call (a catch-up) queues nothing more
        self.assertEqual(len(self.suites()), 1)
        self.assertNotIn("CANCELLED", self.statuses())

    def test_a_person_stopping_the_discovery_run_queues_nothing_and_it_says_cancelled(self):
        job_id = self.rounds()
        job = self.end(job_id, "CANCELLED")
        self.assertEqual((self.suites(), job["status"]), ([], "CANCELLED"))
        self.assertIn("stopped", job["params"]["follow_up"]["note"])

    def test_a_restart_between_the_rounds_and_the_follow_up_still_queues_it(self):
        job_id = self.rounds()
        self.p.store.update_job(job_id, status="RUNNING", started_at=1.0)       # the portal stops while it runs
        self.owned.stop()
        self.p.close()
        self.p = Platform(self.paths, start_threads=False)                       # starts: lost jobs are read
        self.p.runner.pause()
        self.owned = mock.patch.object(self.p.app_data, "owned", return_value=None)
        self.owned.start()
        self.assertEqual(self.p.store.get_job(job_id)["status"], "FAILED")
        (suite,) = self.suites()
        self.assertEqual(suite["params"]["after_discovery"], job_id)

    def test_the_follow_up_belongs_to_the_project_of_the_discovery_run_whoever_ends_it(self):
        team = self.p.projects.create("Team S", "", workspace=False)
        job_id = self.rounds()
        self.p.store.update_job(job_id, project=team["id"])
        self.p.frameworks.allowed_hook = None          # (the project may use the framework: the test is of the project)
        self.end(job_id, "FAILED")                    # ended by the portal's own thread: no project chosen
        follow = self.p.store.get_job(job_id)["params"]["follow_up"]
        self.assertIn("queued", follow, follow)
        self.assertEqual(self.p.store.get_job(follow["queued"])["project"], team["id"])

    def test_the_job_page_lists_the_follow_up_as_what_runs_next(self):
        job_id = self.rounds()
        self.end(job_id, "FAILED")
        router = Router()
        register_routes(router, self.p)
        server = make_server(router, self.paths.ui, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/api/jobs/{job_id}"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"X-Requested-With": "test"}), timeout=30) as r:
                job = json.loads(r.read())
        finally:
            server.shutdown()
            server.server_close()
        (suite,) = self.suites()
        self.assertEqual([(t["id"], t["kind"]) for t in job["then"]], [(suite["id"], "suite")])
        self.assertFalse(job["finishing"], "its results are in")


class BuildThenRounds(unittest.TestCase):
    def test_a_build_with_rounds_queues_only_the_build_and_the_rounds_and_the_follow_up_links_both(self):
        with helpers.temp_repo() as paths:
            p = make_platform(paths)
            try:
                with mock.patch.object(p.app_data, "owned", return_value=None):
                    build, rounds = p.submit("build", {"tests": ["Checkout"], "app": "shop", "discover": 2})
                    self.assertEqual([j["kind"] for j in p.store.list_jobs(limit=10)], ["run", "build"])
                    p.store.update_job(build, status="DONE")
                    p.store.update_job(rounds, status="FAILED")
                    p.runner._finish(rounds)
                (suite,) = p.store.list_jobs(kind="suite", limit=10)
                self.assertEqual((suite["params"]["after_build"], suite["params"]["after_discovery"]), (build, rounds))
                self.assertEqual(p.store.get_job(rounds)["params"]["follow_up"]["queued"], suite["id"])
            finally:
                p.close()


class BuildWithoutRounds(unittest.TestCase):
    """NEW-145: a build ending at run with no rounds queues its framework run when it ends, with what it built."""

    def build(self, p, tests):
        with mock.patch.object(p.app_data, "owned", return_value=None):
            (build,) = p.submit("build", {"tests": tests, "app": "shop", "discover": 0})
        return build

    def end(self, p, build, status, built):
        p.store.update_job(build, status=status, summary={"tests": built})
        p.runner._finish(build)

    def test_all_runs_the_tests_the_build_made_not_the_whole_folder(self):
        with helpers.temp_repo() as paths:
            p = make_platform(paths)
            try:
                build = self.build(p, "all")
                self.assertEqual(p.store.list_jobs(kind="suite", limit=10), [], "nothing is queued before the build ends")
                self.end(p, build, "DONE", [{"test": "Checkout", "status": "BUILT"}, {"test": "Broken", "status": "ERROR"}])
                (suite,) = p.store.list_jobs(kind="suite", limit=10)
                self.assertEqual(len(suite["params"]["suites"]), 1)
                self.assertIn("checkout", suite["params"]["suites"][0].lower())
                self.assertEqual(suite["params"]["after_build"], build)
                self.assertEqual(p.store.get_job(build)["params"]["follow_up"]["queued"], suite["id"])
            finally:
                p.close()

    def test_named_tests_only_and_a_failed_or_empty_build_queues_nothing(self):
        with helpers.temp_repo() as paths:
            p = make_platform(paths)
            try:
                build = self.build(p, ["Checkout"])
                self.end(p, build, "DONE", [{"test": "Checkout", "status": "BUILT"}, {"test": "Other", "status": "BUILT"}])
                (suite,) = p.store.list_jobs(kind="suite", limit=10)
                self.assertEqual(len(suite["params"]["suites"]), 1, "the picked test only")
                failed = self.build(p, ["Checkout"])
                self.end(p, failed, "FAILED", [{"test": "Checkout", "status": "BUILT"}])
                empty = self.build(p, "all")
                self.end(p, empty, "DONE", [])
                self.assertEqual(len(p.store.list_jobs(kind="suite", limit=10)), 1)
                self.assertIn("note", p.store.get_job(failed)["params"]["follow_up"])
                self.assertIn("no test", p.store.get_job(empty)["params"]["follow_up"]["note"])
            finally:
                p.close()


class RobotBuildRunsWhatItBuilt(unittest.TestCase):
    """NEW-176: a build into a Robot framework goes the same one way as a Playwright one (its family map's
    "build_run": the pipeline's run job): without discovery rounds nothing is queued with the build and, when it
    ends, its run is queued with the tests it built; with rounds their run follows the build at once (a partial
    build's steps run too), and as its rounds are the run itself, nothing follows them."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = make_platform(self.paths)
        helpers.write(self.paths.tests_dir / "Other.json", json.dumps({"objective": "o", "steps": ["Open it"]}))
        self.p.frameworks.activate("shop")
        self.owned = mock.patch.object(self.p.app_data, "owned", return_value=None)
        self.owned.start()

    def tearDown(self):
        self.owned.stop()
        self.p.close()
        self._repo.__exit__(None, None, None)

    def build(self, tests, discover=0):
        ids = self.p.submit("build", {"tests": tests, "app": "shop", "mode": "live", "discover": discover})
        self.assertEqual(len(ids), 1, "the run is not queued with the build")
        self.assertEqual(self.p.store.get_job(ids[0])["params"]["follow_up"]["job"], "pipeline")
        return ids[0]

    def end(self, build, status, built):
        self.p.store.update_job(build, status=status, summary={"tests": built})
        self.p.runner._finish(build)

    def runs(self):
        return self.p.store.list_jobs(kind="run", limit=10)

    def test_all_runs_the_tests_the_build_made_in_one_run_job(self):
        build = self.build("all")
        self.assertEqual(self.runs(), [], "nothing is queued before the build ends")
        self.end(build, "DONE", [{"test": "Checkout", "status": "BUILT"}, {"test": "Other", "status": "ERROR"}])
        (run,) = self.runs()
        self.assertEqual((run["params"]["after_build"], run["params"]["tests"]), (build, "all"))
        self.assertIn("Other", run["params"]["excluded"], "the test it did not build is left out")
        self.assertNotIn("Checkout", run["params"]["excluded"])
        self.assertEqual(self.p.store.get_job(build)["params"]["follow_up"]["queued"], run["id"])
        self.assertEqual(self.p.store.list_jobs(kind="suite", limit=10), [], "no Playwright suite for a Robot build")

    def test_named_tests_and_a_failed_build(self):
        build = self.build(["Checkout"])
        self.end(build, "DONE", [{"test": "Checkout", "status": "BUILT"}, {"test": "Other", "status": "BUILT"}])
        (run,) = self.runs()
        self.assertEqual((run["params"]["tests"], run["params"]["after_build"]), (["Checkout"], build), "the picked test")
        failed = self.build(["Checkout"])
        self.end(failed, "FAILED", [{"test": "Checkout", "status": "BUILT"}])
        self.assertEqual(len(self.runs()), 1)
        self.assertIn("did not finish", self.p.store.get_job(failed)["params"]["follow_up"]["note"])

    def test_with_rounds_their_run_follows_the_build_and_nothing_follows_them(self):
        build, run = self.p.submit("build", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": 2})
        params = self.p.store.get_job(run)["params"]
        self.assertEqual((params["after_build"], params["options"]["discover"]), (build, 2))
        self.assertNotIn("follow_up", params, "the rounds' job is the run")
        self.assertNotIn("follow_up", self.p.store.get_job(build)["params"])

    def test_the_way_comes_from_the_family_map_not_the_framework_name(self):
        from qeip.built_tests import family_part
        self.assertEqual(family_part("robot", "build_run")["job"], "pipeline")
        self.assertEqual(family_part("playwright", "build_run")["job"], "suite")
        code = (helpers.PLATFORM / "qeip" / "platform_operations.py").read_text(encoding="utf-8")
        self.assertIn('if kind == "build":\n            return self._build_then_run(req, specs, actor)', code,
                      "every build takes the one path")
        self.assertNotIn("_build_then_playwright", code)


class PlainRunFollowsTheFamilyMap(unittest.TestCase):
    """NEW-194: a run started on its own (the Run button, a schedule) goes the way its framework's family map says
    ("build_run"), as a build's run does: the framework's own runner, its discovery rounds first when the map has
    them, or the pipeline's run job; a kind no family knows takes the Robot family's way - never an if on a name."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.p = make_platform(self.paths)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def way(self, kind, discover=0):
        calls = []
        p = self.p
        with (mock.patch.object(p.app_data, "owned", return_value=None),
              mock.patch.object(p, "_framework_req", lambda req: dict(req, framework_kind=kind)),
              mock.patch.object(p, "_built_only", lambda req: req),
              mock.patch.object(p, "_playwright_run", lambda req, actor, **kw: calls.append("own runner") or []),
              mock.patch.object(p, "_discover_then_playwright",
                                lambda req, actor, *a, **kw: calls.append("rounds, then own runner") or []),
              mock.patch.object(p.commands, "run", lambda *a, **kw: calls.append("pipeline") or [])):
            p.submit("run", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": discover})
        return calls

    def test_each_family_takes_its_maps_way(self):
        self.assertEqual(self.way("robot"), ["pipeline"])
        self.assertEqual(self.way("robot", discover=2), ["pipeline"], "the pipeline's run job has its own rounds")
        self.assertEqual(self.way("playwright"), ["own runner"])
        self.assertEqual(self.way("playwright", discover=2), ["rounds, then own runner"])
        self.assertEqual(self.way("no-such-family"), ["pipeline"], "an unknown kind: the Robot family's way")

    def test_the_way_is_read_from_the_map(self):
        from qeip import built_tests
        maps = {"robot": {"job": "suite"}, "playwright": {"job": "pipeline"}}
        with mock.patch.object(built_tests, "family_part", lambda kind, part: maps[kind]):
            self.assertEqual(self.way("robot"), ["own runner"])
            self.assertEqual(self.way("playwright", discover=2), ["pipeline"])


class FamilyFactsComeFromTheMaps(unittest.TestCase):
    """NEW-194: what differs between framework families is read from their maps, in every place that asked a
    framework's name or kind before."""

    def test_the_target_a_framework_writes_with(self):
        from qeip.built_tests import framework_target
        self.assertEqual(framework_target("robot"), "robot", "a Robot record names no target: its family's")
        self.assertEqual(framework_target("robot", "robot-web"), "robot-web")
        self.assertEqual(framework_target("playwright", "playwright-js"), "playwright-js")
        self.assertIsNone(framework_target("playwright"), "a Playwright record must name its language")
        self.assertIsNone(framework_target("no-such-family"))
        self.assertIsNone(framework_target(None))

    def test_publish_layout_keyword_catalog_and_own_runner(self):
        from qeip.built_tests import family_value
        from qeip.frameworks import own_runner
        self.assertEqual([family_value(k, "publish_layout") for k in ("robot", "playwright", "x")], [True, False, None])
        self.assertEqual([family_value(k, "keyword_catalog") for k in ("robot", "playwright", "x")], [True, False, None])
        self.assertFalse(own_runner({"kind": "robot", "target": None}), "Robot's own suites and command")
        for target in ("playwright-ts", "playwright-js", "playwright-py"):
            self.assertTrue(own_runner({"kind": "playwright", "target": target}), target)

    def test_a_runner_is_told_its_config_as_its_map_says(self):
        from qeip.frameworks import RUN_BUILDERS, run_map
        self.assertEqual({t: run_map(t).get("config_flag") for t in ("playwright-ts", "playwright-js", "playwright-py")},
                         {"playwright-ts": "--config", "playwright-js": "--config", "playwright-py": "-c"})
        self.assertIn(run_map("playwright-py")["command"], RUN_BUILDERS)
        self.assertNotIn(run_map("playwright-ts")["command"], RUN_BUILDERS, "node: Playwright Test's own command")

    def test_no_code_asks_a_frameworks_name_or_kind(self):
        import re
        ask = re.compile(r"""(==|!=)\s*["'](playwright|robot|pytest|playwright-ts|playwright-js|playwright-py|robot-web)["']"""
                         r"""|["'](playwright|robot|pytest)["']\s*(==|!=)|\[["']kind["']\]\s*(==|!=)\s*(ROBOT|PLAYWRIGHT)"""
                         r"""|["']command["']\)\s*==""")
        found = []
        for path in sorted((helpers.PLATFORM / "qeip").rglob("*.py")):
            for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ask.search(line):
                    found.append(f"{path.name}:{no}: {line.strip()}")
        self.assertEqual(found, [], "framework differences live in the maps")

    def test_no_screen_asks_a_frameworks_name_or_kind(self):
        """The screens get a framework's wording, runner, argument files and report links from the server (its
        family map's "screen"), never by comparing its name or kind."""
        import re
        ask = re.compile(r"""(===?|!==?)\s*["'](playwright|robot|pytest|playwright-ts|playwright-js|playwright-py|robot-web)["']"""
                         r"""|["'](playwright|robot|pytest)["']\s*(===?|!==?)""")
        found = []
        for path in sorted((helpers.PLATFORM / "ui" / "js").rglob("*.js")):
            for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ask.search(line):
                    found.append(f"{path.name}:{no}: {line.strip()}")
        self.assertEqual(found, [], "framework differences live in the maps")

    def test_what_the_screens_say_of_each_family(self):
        from qeip.frameworks import family_screen
        robot, own = family_screen("robot"), family_screen("robot", own_python=True)
        self.assertEqual((robot["label"], robot["runs_with"], robot["argument_files"], robot["variables"]),
                         ("Robot Framework", "the platform's Python", True, "BROWSER:chromium"))
        self.assertEqual(own["runs_with"], "its own .venv")
        pw = family_screen("playwright", own_python=True)
        self.assertEqual((pw["label"], pw["runs_with"], pw["argument_files"]),
                         ("Playwright", "Node, its own Playwright", False))
        self.assertIn("BASE_URL", pw["variables"])

    def test_new207_a_python_playwright_framework_says_its_own_runner(self):
        from qeip.frameworks import family_screen
        py = family_screen("playwright", own_python=True, target="playwright-py")
        self.assertEqual(py["runs_with"], "Python, its own Playwright")
        self.assertEqual((py["label"], py["argument_files"]), ("Playwright", False), "the rest stays the family's")
        for target in ("playwright-ts", "playwright-js", None):
            self.assertEqual(family_screen("playwright", own_python=True, target=target)["runs_with"],
                             "Node, its own Playwright", target)

    def test_new207_no_screen_names_a_report_file(self):
        import re
        ask = re.compile(r"""["'](log|report|output)\.(html|xml)["']|["'](html|report)/index\.html["']""")
        found = []
        for path in sorted((helpers.PLATFORM / "ui" / "js").rglob("*.js")):
            for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if ask.search(line):
                    found.append(f"{path.name}:{no}: {line.strip()[:100]}")
        self.assertEqual(found, [], "the report files come from the family maps (screen.result_files)")

    # NEW-207: no screen code (the portal's ui/js and pages, the Scenario Builder's own page) names a framework
    # family, its runner, tool or report files: the words come from the family maps the server sends.
    FAMILY_WORDS = (r"robot|playwright|pytest|\bnpm\b|\bnpx\b|\bnode\b|node_modules|output\.xml|log\.html|"
                    r"report\.html|\.spec\.[cm]?[jt]s\b|(?<![\w\])])\.spec\b|conftest|browser library|exceljs|sapguilibrary|selenium|tsconfig")
    # what may still hold such a word, and why: each is a name in data, never words on screen
    FAMILY_WORDS_ALLOWED = (
        (r"(?<=[\w\])])\.robot\b", "the SAP spy answer's 'robot' field (a server data key), read as d.robot"),
        (r"(?-i:\brobot: )", "the same field put back in a recorded step (an object key)"),
        (r"\brobot_options\b", "frameworks.json's key of a framework's extra run options"),
    )

    @staticmethod
    def _screen_sources():
        roots = (helpers.PLATFORM / "ui", helpers.PLATFORM / "e2e" / "page")
        return sorted(p for root in roots for p in root.rglob("*") if p.suffix in (".js", ".html"))

    @classmethod
    def _family_words(cls, text):
        import re
        ask = re.compile(cls.FAMILY_WORDS, re.I)
        found = []
        for no, line in enumerate(text.splitlines(), 1):
            code = re.sub(r"^\s*(//|\*|/\*).*$|\s//\s.*$|^\s*import\s.*$", "", line)   # comments, import paths
            for allowed, _why in cls.FAMILY_WORDS_ALLOWED:
                code = re.sub(allowed, "", code, flags=re.I)
            if ask.search(code):
                found.append(f"{no}: {line.strip()[:110]}")
        return found

    def test_new207_no_screen_writes_a_family_s_runner_tool_or_file_wording(self):
        sources = self._screen_sources()
        self.assertGreater(len(sources), 60, "every screen file is read, not two")
        found = [f"{p.relative_to(helpers.PLATFORM).as_posix()}:{hit}" for p in sources
                 for hit in self._family_words(p.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "a family's runner, folders, tools and report files come from its map (screen)")

    def test_new207_the_scan_finds_family_wording_and_spares_only_its_named_exceptions(self):
        for line in ('sub: "tests in your framework (Robot Framework or Playwright)",',
                     '<label>Extra options for Robot steps <input placeholder="-v HEADLESS:False"></label>',
                     '`<optgroup label="Framework results (output.xml)">`', '"run npm install in it"',
                     'title="A .robot file for the tests folder"', '"Type any Browser library selector"', 'a file like login.spec.ts'):
            self.assertTrue(self._family_words(line), line)
        for line in ("// Robot's detailed log and report", "const lines = d.robot.map((x) => x);",
                     "const fields = { robot: c.robot };", 'value: (f) => (f.robot_options || []).join(" ")',
                     "x.cloneNode()", 'title="${esc(a.spec)}"', "label: `${f.label} steps`"):
            self.assertEqual(self._family_words(line), [], line)

    def test_new207_the_run_tab_s_browser_and_options_wording_comes_from_the_families(self):
        from e2e import families
        words = {g["id"]: g for g in families.screen_words(("run_options", "without_browser"))}
        self.assertEqual(set(words), set(families.names()))
        self.assertEqual([k for k, g in words.items() if g["run_options"]], ["robot"],
                         "only a family whose steps take command-line options offers the box")
        self.assertTrue(all(g["without_browser"] for g in words.values()), "every family says what Not ticked does")
        only = families.screen_words(("run_options",), {"playwright"})
        self.assertEqual([g["id"] for g in only], ["playwright"], "a folder's screens get its own families only")
        source = (helpers.PLATFORM / "ui" / "js" / "views" / "e2e" / "editor" / "runtab.js").read_text(encoding="utf-8")
        self.assertIn("E.lib.families", source)
        self.assertIn("f.without_browser", source)
        self.assertIn("f.run_options", source)

    # NEW-220: words that belong to one family's settings (the Python column and field, the keyword steps section)
    ONE_FAMILY_FORM_WORDS = r"\bpython\b|\.venv|keyword steps?\b|\bresource\(s\)"

    def test_new220_the_scenario_builder_s_screens_hold_no_one_family_form_wording(self):
        import re
        ask = re.compile(self.ONE_FAMILY_FORM_WORDS, re.I)
        found = []
        for path in sorted((helpers.PLATFORM / "e2e" / "page").rglob("*")):
            if path.suffix not in (".js", ".html"):
                continue
            for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = re.sub(r"^\s*(//|\*|/\*).*$|\s//\s.*$|^\s*import\s.*$", "", line)
                code = re.sub(r"\b(own_python|keyword_steps\w*|python_\w+)\b|\"python\"|\.python\b|\bpython:", "", code)   # keys
                code = re.sub(r"\bresource\(s\)", "", code)     # a count's unit under a family's own heading
                if ask.search(code):
                    found.append(f"{path.name}:{no}: {line.strip()[:100]}")
        self.assertEqual(found, [], "a family's form wording comes from its map (screen), shown only for that family")
        for line in ('<th>Python</th>', 'f.python || "its own .venv"', "<h3>Keyword steps</h3>"):
            self.assertTrue(ask.search(line), line)

    def test_new220_the_frameworks_answer_gives_each_row_its_family_and_each_family_its_form_words(self):
        from e2e import families
        words = {g["id"]: g for g in families.screen_words(("python", "keyword_steps", "python_label"))}
        self.assertTrue(words["robot"]["python"] and words["robot"]["keyword_steps"])
        self.assertEqual((words["playwright"]["python"], words["playwright"]["keyword_steps"]), ("", ""),
                         "a family that does not have the field says nothing, so the screen shows none")

    def test_new220_no_family_s_publish_note_names_another_family_a_folder_or_a_command(self):
        import re
        from qeip.frameworks import family_guide
        notes = {g["label"]: g["publish_note"] for g in family_guide()}
        labels = list(notes)
        for label, note in notes.items():
            others = [o for o in labels if o != label]
            for other in others:
                self.assertNotIn(other.split()[0].lower(), note.lower(), f"{label}'s note names {other}")
            self.assertIsNone(re.search(r"\bnpm\b|\bnpx\b|agent/|[A-Za-z]+/<|<app>", note), note)

    def test_new207_the_frameworks_answer_carries_every_family_s_wording(self):
        from qeip.frameworks import family_guide
        guide = {g["label"]: g for g in family_guide()}
        self.assertEqual(set(guide), {"Robot Framework", "Playwright"})
        self.assertIn(".robot", guide["Robot Framework"]["folder_rule"])
        self.assertIn("exceljs", guide["Playwright"]["publish_note"])
        self.assertEqual(guide["Robot Framework"]["publish_note"], "")

    def test_a_suite_runs_report_links_per_family(self):
        from qeip.frameworks import suite_reports
        self.assertEqual(suite_reports({"kind": "robot"}),
                         [{"label": "Robot log", "path": "log.html"}, {"label": "Robot report", "path": "report.html"}])
        self.assertEqual(suite_reports({"kind": "playwright"}),
                         [{"label": "Playwright report", "path": "html/index.html"}], "no execution report written")
        self.assertEqual(suite_reports({"kind": "playwright", "execution_report": "report/index.html"})[0],
                         {"label": "Execution report", "path": "report/index.html"})
        self.assertEqual([r["label"] for r in suite_reports({})], ["Robot log", "Robot report"],
                         "a run kept before its kind was recorded: the Robot family's (as every unknown kind)")

    def test_the_screen_words_are_read_from_the_map(self):
        from qeip import frameworks
        part = {"runs_with": {"own": "own words", "platform": "shared words"}, "argument_files": False,
                "variables": "X:1", "reports": [{"label": "Only report", "file": "only.html"},
                                                {"label": "Named", "key": "named"}]}
        with mock.patch.object(frameworks, "family_part", lambda kind, name: part if name == "screen" else {}):
            said = frameworks.family_screen("robot")
            self.assertEqual((said["runs_with"], said["argument_files"], said["variables"]),
                             ("shared words", False, "X:1"))
            self.assertEqual(frameworks.suite_reports({"kind": "robot", "named": "n.html"}),
                             [{"label": "Only report", "path": "only.html"}, {"label": "Named", "path": "n.html"}])


if __name__ == "__main__":
    unittest.main()
