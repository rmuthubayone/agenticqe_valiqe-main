"""
NEW-151: "is this test built, where is its file, where is its data" is one shared answer (qeip/built_tests.py), from
the test's own project: its chosen framework, that framework's map and the test's application. The portfolio, Test
cases, the Builds' quick picks and the run list all read it; another project's framework never counts, and a project
with no framework chosen is told so instead of "not built".

Run (from agent/intelligence/tests):
    python -m unittest discover -s . -p test_built_tests.py -v
"""

import contextlib
import shutil
import unittest

import helpers
from qeip import auth as auth_mod
from qeip.built_tests import BuiltTests
from qeip.testdata import write_sheet
from test_access_control import Clock, Portal, no_network
from test_testcases import with_pipeline_code

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None


def playwright_framework(root):
    """A Playwright TypeScript framework folder as the portal recognises one (its config, its runner installed)."""
    helpers.write(root / "playwright.config.ts", "export default {};\n")
    helpers.write(root / "node_modules" / "@playwright" / "test" / "cli.js", "\n")
    return root


def robot_framework(root):
    helpers.write(root / "Tests" / "Seed.robot", "*** Test Cases ***\nSeed\n    No Operation\n")
    return root


def common_data(root, value):
    helpers.write(root / "Test Data" / "Common Test Data.json",
                  {"Data": [{"Environment": "QA", "Identifier": "DEFAULT", "Store": value, "Coupon": "SAVE5"}]})


def built_place(root, fw_kind):
    """A framework built into for the application folder "shop": t2 in the Playwright one, t3 in the Robot one,
    each with its own data file."""
    if fw_kind == "playwright":
        helpers.write(root / "Apps" / "shop" / "playwright-ts" / "tests" / "t2.spec.ts", "// t2\n")
        (root / "Apps" / "shop" / "Data").mkdir(parents=True, exist_ok=True)
        write_sheet(root / "Apps" / "shop" / "Data" / "t2.xlsx",
                    [{"Environment": "QA", "Identifier": "DEFAULT", "Search": "boots", "Login Password": ""}])
    else:
        helpers.write(root / "Apps" / "shop" / "Tests" / "generated" / "t3.robot", "*** Test Cases ***\nt3\n")
        helpers.write(root / "Apps" / "shop" / "Data" / "t3.json",
                      {"Data": [{"Environment": "QA", "Identifier": "DEFAULT", "Search": "hats"}]})


@contextlib.contextmanager
def two_project_portal():
    """A portal with sign-in on: Team B uses the Playwright framework "pw", Team R the Robot framework "rb", Team N
    has none chosen, all three the application shop (tests t2, t3); t1 is the Default project's application demo.
    Yields a namespace with portal, paths, the frameworks' roots and each person's cookie (bob: Team B test engineer,
    vera: Team B viewer, dan: Team R, nina: Team N)."""
    with helpers.temp_repo() as paths:
        with_pipeline_code(paths)
        shutil.copytree(helpers.PLATFORM / "ui", paths.ui, dirs_exist_ok=True)      # the real screens
        helpers.write(paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        for name in ("t2", "t3"):
            helpers.write(paths.tests_dir / name / "test_case.json",
                          {"objective": f"Check {name}", "steps": [{"step": 1, "action": "Open"}]})
        pw = playwright_framework(paths.repo / "ws" / "pw")
        rb = robot_framework(paths.repo / "ws" / "rb")
        built_place(pw, "playwright")
        built_place(rb, "robot")
        common_data(pw, "North")
        common_data(rb, "South")
        clock, auth_mod.time = auth_mod.time, Clock()
        network = no_network()
        portal = Portal(paths)
        try:
            p = portal.p
            p.frameworks.add(pw, name="pw")
            p.frameworks.add(rb, name="rb")
            p.app_data.assign("t1", "demo")
            p.app_data.assign("t2", "shop")
            p.app_data.assign("t3", "shop")
            admin = portal.first_admin()
            for name in ("Team B", "Team N", "Team R"):
                assert portal.call("/api/projects", "POST", {"name": name, "workspace": False}, cookie=admin)[0] == 200
            for pid, body in (("team-b", {"apps": ["shop"], "frameworks": ["pw"], "settings": {"frameworks.active": "pw"}}),
                              ("team-n", {"apps": ["shop"], "frameworks": []}),
                              ("team-r", {"apps": ["shop"], "frameworks": ["rb"], "settings": {"frameworks.active": "rb"}})):
                status, out, _ = portal.call(f"/api/projects/{pid}", "PUT", body, cookie=admin)
                assert status == 200, (pid, out)
            ns = type("Fixture", (), {})()
            ns.portal, ns.p, ns.paths, ns.pw, ns.rb, ns.admin = portal, p, paths, pw, rb, admin
            ns.bob = portal.user(admin, "bob", "team-b")
            ns.vera = portal.user(admin, "vera", "team-b", role="viewer")
            ns.dan = portal.user(admin, "dan", "team-r")
            ns.nina = portal.user(admin, "nina", "team-n")
            yield ns
        finally:
            portal.close()
            auth_mod.time = clock
            network()


class PlaceTests(unittest.TestCase):
    """The shared answer on its own: a framework's map decides where a built test is."""

    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.tmp = self.paths.repo / "ws"
        self.pw, self.rb = self.tmp / "pw", self.tmp / "rb"
        built_place(self.pw, "playwright")
        built_place(self.rb, "robot")

    def tearDown(self):
        self._repo.__exit__(None, None, None)

    def answer(self, row):
        built = BuiltTests(self.paths)
        built.framework_row = lambda: row
        built.app_folder = lambda app: app
        built.tests_by_app = lambda: {"shop": ["t2", "t3"], "": ["loose"]}
        return built

    def test_a_playwright_per_application_layout_counts(self):
        find = self.answer({"name": "pw", "root": str(self.pw), "kind": "playwright", "target": "playwright-ts"}).finder()
        self.assertEqual(find("t2")[0], self.pw / "Apps" / "shop" / "playwright-ts" / "tests" / "t2.spec.ts")
        self.assertIsNotNone(find("t2")[1], "its modified time: the Results screen's 'rebuilt since'")
        self.assertEqual(find("t3"), (None, None), "a Robot test file is not a Playwright framework's test")

    def test_a_robot_tests_folder_counts(self):
        find = self.answer({"name": "rb", "root": str(self.rb), "kind": "robot", "target": None}).finder(["t2", "t3"])
        self.assertEqual(find("t3")[0], self.rb / "Apps" / "shop" / "Tests" / "generated" / "t3.robot")
        self.assertEqual(find("t2"), (None, None))

    def test_a_robot_projects_earlier_builds_in_the_pipelines_output_count_a_playwright_projects_do_not(self):
        shutil.copytree(helpers.PLATFORM.parent / "src" / "framework_maps", self.paths.src / "framework_maps",
                        dirs_exist_ok=True)
        legacy = self.paths.output / "tests" / "t2.robot"     # where the older publisher wrote the suite
        helpers.write(legacy, "*** Test Cases ***\nt2\n")
        robot = self.answer({"name": "rb", "root": str(self.rb), "kind": "robot"}).finder()
        self.assertEqual(robot("t2")[0], legacy)
        self.assertEqual(self.answer({"name": "pw", "root": str(self.pw), "kind": "playwright",
                                      "target": "playwright-ts"}).finder()("t3"), (None, None))

    def test_another_projects_framework_never_counts(self):
        # the test is built in pw only; a project whose framework is rb never sees it as built, and the reverse
        self.assertEqual(self.answer({"name": "rb", "root": str(self.rb), "kind": "robot"}).finder()("t2"), (None, None))
        self.assertEqual(self.answer({"name": "pw", "root": str(self.pw), "kind": "playwright",
                                      "target": "playwright-ts"}).finder()("t3"), (None, None))

    def test_a_test_of_no_application_of_the_project_is_never_built(self):
        built = self.answer({"name": "pw", "root": str(self.pw), "kind": "playwright", "target": "playwright-ts"})
        self.assertEqual(built.finder()("loose"), (None, None))
        self.assertIsNone(built.place_of("loose"))
        self.assertFalse(built.owns("someone-elses"))

    def test_no_framework_chosen_says_so(self):
        built = self.answer({"name": "", "root": str(self.tmp), "kind": None})
        self.assertIsNone(built.framework())
        self.assertEqual(built.chosen(), {"framework": None, "kind": None, "scoped": True})
        self.assertEqual(built.finder()("t2"), (None, None))
        self.assertIsNone(built.place("shop"))

    def test_a_framework_whose_map_writes_no_test_case_files_has_none_built(self):
        find = self.answer({"name": "api", "root": str(self.pw), "kind": "pytest", "target": "pytest"}).finder()
        self.assertEqual(find("t2"), (None, None))

    def test_the_data_folder_is_the_applications_then_the_frameworks(self):
        place = self.answer({"name": "pw", "root": str(self.pw), "kind": "playwright",
                             "target": "playwright-ts"}).place_of("t2")
        self.assertEqual(place.data_files("t2")["excel"], self.pw / "Apps" / "shop" / "Data" / "t2.xlsx")
        common_data(self.pw, "North")
        self.assertEqual(place.common_files()["json"], self.pw / "Test Data" / "Common Test Data.json")


class ProjectScreensTests(unittest.TestCase):
    """The screens through the API, each person in their own project."""

    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._fixture.__exit__(None, None, None)

    def call(self, path, who, method="GET", body=None):
        status, out, _ = self.f.portal.call(path, method, body, cookie=who)
        self.assertEqual(status, 200, (path, out))
        return out

    def card(self, who):
        return next(a for a in self.call("/api/portfolio", who)["apps"] if a["app"] == "shop")

    def test_the_portfolio_counts_the_tests_built_in_the_projects_own_framework(self):
        self.assertEqual(self.card(self.f.bob)["tests"]["built"], 1, "t2, built in Team B's Playwright framework")
        self.assertEqual({t["test"]: t["built"] for t in self.card(self.f.bob)["test_list"]}, {"t2": True, "t3": False})
        self.assertEqual({t["test"]: t["built"] for t in self.card(self.f.dan)["test_list"]}, {"t2": False, "t3": True},
                         "Team R's Robot framework: t3 only")

    def test_test_cases_say_built_where_the_project_built_them(self):
        rows = {t["name"]: t for t in self.call("/api/testcases?app=shop", self.f.bob)["tests"]}
        self.assertTrue(rows["t2"]["published"].replace("\\", "/").endswith("Apps/shop/playwright-ts/tests/t2.spec.ts"))
        self.assertIsNone(rows["t3"]["published"])
        out = self.call("/api/testcases?app=shop", self.f.dan)
        self.assertEqual({t["name"]: bool(t["published"]) for t in out["tests"]}, {"t2": False, "t3": True})
        self.assertEqual(out["framework"], "rb")

    def test_the_run_list_and_the_builds_quick_picks_read_the_same_answer(self):
        rows = self.call("/api/tests?app=shop", self.f.bob)
        self.assertEqual({r["name"]: (bool(r["published"]), r.get("runs_with")) for r in rows},
                         {"t2": (True, "playwright"), "t3": (False, "playwright")})
        self.assertEqual(self.call("/api/build/picks?app=shop", self.f.bob)["not_built"], ["t3"])

    def test_a_project_with_no_framework_is_told_so(self):
        out = self.call("/api/portfolio", self.f.nina)
        self.assertEqual((out["framework"], out["scoped"]), (None, True))
        self.assertEqual(self.card(self.f.nina)["tests"]["built"], 0)
        self.assertIsNone(self.call("/api/testcases?app=shop", self.f.nina)["framework"])

    def test_another_projects_application_is_refused(self):
        # misuse: Team B names the Default project's application demo (test t1), by the screen's API and the run list's
        for path in ("/api/testcases?app=demo", "/api/tests?app=demo", "/api/build/picks?app=demo"):
            self.assertEqual(self.f.portal.call(path, cookie=self.f.bob)[0], 403, path)
        self.assertNotIn("demo", [a["app"] for a in self.call("/api/portfolio", self.f.bob)["apps"]])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ProjectScreensBrowserTests(unittest.TestCase):
    """The portfolio and Test cases screens, as Team B's tester and as a project with no framework."""

    @classmethod
    def setUpClass(cls):
        cls._fixture = two_project_portal()
        cls.f = cls._fixture.__enter__()
        cls.pw_runner = sync_playwright().start()
        cls.browser = cls.pw_runner.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw_runner.stop()
        cls._fixture.__exit__(None, None, None)

    def page_as(self, cookie, route):
        context = self.browser.new_context()
        name, _, value = cookie.partition("=")
        context.add_cookies([{"name": name, "value": value, "url": self.f.portal.base}])
        page = context.new_page()
        page.goto(f"{self.f.portal.base}/#/{route}")
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        self.addCleanup(context.close)
        return page

    def test_the_portfolio_shows_the_tests_built_in_the_projects_framework(self):
        page = self.page_as(self.f.bob, "cc/portfolio")
        page.wait_for_selector('[data-built="shop"]', timeout=15000)
        self.assertEqual(page.inner_text('[data-built="shop"]').strip(), "1 / 2")
        self.assertEqual(page.locator("[data-no-framework]").count(), 0)

    def test_test_cases_say_built(self):
        page = self.page_as(self.f.bob, "build/cases")
        page.wait_for_selector("a[href='#/build/cases/t2']", timeout=15000)
        row = page.locator("tr", has=page.locator("a[href='#/build/cases/t2']"))
        self.assertIn("BUILT", row.inner_text())
        other = page.locator("tr", has=page.locator("a[href='#/build/cases/t3']"))
        self.assertIn("not built", other.inner_text())

    def test_a_project_with_no_framework_is_told_so_on_both_screens(self):
        page = self.page_as(self.f.nina, "cc/portfolio")
        page.wait_for_selector("[data-no-framework]", timeout=15000)
        self.assertIn("No framework is chosen for this project", page.inner_text("[data-no-framework]"))
        self.assertEqual(page.inner_text('[data-built="shop"]').strip(), "No framework chosen")
        page = self.page_as(self.f.nina, "build/cases")
        page.wait_for_selector("[data-no-framework]", timeout=15000)
        self.assertEqual(page.locator("[data-no-framework]").count(), 2, "each test says why, not 'not built'")


if __name__ == "__main__":
    unittest.main()
