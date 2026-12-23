"""
Missed-step validation in the one Scenario Builder (ARC-26c, e2e/step_checks.py): the old Single-framework scripts'
suggestions, as validation messages of a scenario in both editions.

Checks:
    a step on an application whose tests start with a session call, without it: a message naming the evidence, with
    "Add the step" for a keyword step (Robot) and none for a Playwright test (a test is not changed)
    a column a step reads with no value: a message
    the crawl checks (continuity, check, reveal) from the application's crawl graph; the graph read from a crawl
    the messages come when a scenario is saved and in the check before a run, in both editions (one code path)
    dismiss (kept in the scenario, also through a save) and add-the-step
    each project sees only its own scenarios' messages

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_step_checks -v
"""
import json
import tempfile
import unittest
from pathlib import Path

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402,F401  (sets E2E_PROJECT before the e2e package is first imported)
from test_one_builder import Installation  # noqa: E402

import e2e.config  # noqa: E402
from e2e import step_checks  # noqa: E402
from e2e.server import Studio  # noqa: E402
from qeip.api import Platform  # noqa: E402
from qeip.auth import PROJECT  # noqa: E402
from qeip.crawl_graphs import CrawlGraphs  # noqa: E402
from test_projects import scenario_folder  # noqa: E402
from test_testcases import with_pipeline_code  # noqa: E402

DATA = ("*** Keywords ***\nGet Data\n    [Arguments]    ${column}\n    RETURN    ${column}\n"
        "Set Data\n    [Arguments]    ${column}    ${value}\n    No Operation\n")
SESSION = "*** Keywords ***\nStart Session\n    [Arguments]    ${app}    ${user}\n    No Operation\n"
HOME = ("*** Keywords ***\nOpen Home\n    Click    Home.logo\nGo To Cart\n    Click    Home.cart_link\n")
CHECKOUT = ("*** Keywords ***\nPay\n    Click    Checkout.pay_button\nOpen Sizes\n    Click    Checkout.size_toggle\n"
            "Pick Size\n    Click    Checkout.size_option\nVerify Checkout\n    No Operation\n"
            "Fill Street\n    ${street}=    Get Data    Street\n")
SUITE = ("*** Settings ***\nResource    ../../../Resources/Session.resource\nResource    ../Pages/ShopHomePage.resource\n"
         "Test Setup    Start Session    shop    standard\n\n*** Test Cases ***\nBuy\n    Open Home\nLook\n    Go To Cart\n")


def robot_framework(root):
    """A Robot framework: application shop (Apps/shop/app.json), its tests start a session naming it."""
    helpers.write(root / "Apps" / "shop" / "app.json", {})
    helpers.write(root / "Resources" / "Session.resource", SESSION)
    helpers.write(root / "Resources" / "Data.resource", DATA)
    helpers.write(root / "Apps" / "shop" / "Pages" / "ShopHomePage.resource", HOME)
    helpers.write(root / "Apps" / "shop" / "Pages" / "ShopCheckoutPage.resource", CHECKOUT)
    helpers.write(root / "Apps" / "shop" / "Tests" / "Shop.robot", SUITE)
    return root


def playwright_framework(root):
    """A Playwright framework: application shop; one spec signs in before each test, the other does not."""
    helpers.write(root / "package.json", {"devDependencies": {"@playwright/test": "1.47.0"}})
    helpers.write(root / "playwright.config.ts", "export default {};\n")
    helpers.write(root / "Apps" / "shop" / "app.json", {})
    helpers.write(root / "Apps" / "shop" / "tests" / "buy.spec.ts",
                  'import { test } from "@playwright/test";\ntest.beforeEach(async ({ page }) => {\n'
                  '  await signIn(page, "shop");\n});\ntest("buy", async ({ page }) => {\n  await page.goto("/cart");\n});\n'
                  'test("pay", async ({ page }) => {\n  await page.goto("/pay");\n});\n')
    helpers.write(root / "Apps" / "shop" / "tests" / "look.spec.ts",
                  'import { test } from "@playwright/test";\ntest("look", async ({ page }) => {\n  await page.goto("/");\n});\n')
    return root


def folder_with(root, robot, playwright):
    helpers.write(root / "frameworks.json", {"frameworks": {"Web": {"path": str(robot), "environment": "QA", "identifier": "T1"},
                                                            "Pw": {"path": str(playwright), "type": "playwright"}}})
    (root / "Test Data").mkdir(parents=True, exist_ok=True)
    return root


def scenario(folder, name, steps):
    helpers.write(folder / "Scenarios" / f"{name}.json", {"name": name, "description": "", "steps": steps})


KEYWORD_STEP = {"id": "web1", "framework": "Web", "keyword": "Open Home", "args": []}


class FakeCrawl:
    """A crawl graph of shop: Home -> Cart -> Checkout; on Checkout, the size options appear after the size toggle."""
    GRAPH = {"names": {"home": "Home", "cart": "Cart", "checkout": "Checkout"},
             "edges": {"home": {"cart": [("cart_link", "Cart")]}, "cart": {"checkout": [("go_pay", "Go to payment")]}},
             "added": {"checkout": {"size_option": {("size_toggle", "Sizes"): 2}}},
             "initial": {"checkout": {"pay_button"}}}

    def graph(self, app, wait=False):
        return self.GRAPH if app == "shop" else None

    def graph_state(self, app):
        return None


class StudioTests(unittest.TestCase):
    """The checks themselves, on a Robot and a Playwright framework in a temp folder."""

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.folder = folder_with(tmp / "Folder", robot_framework(tmp / "Robot"), playwright_framework(tmp / "Pw"))
        e2e.config.use_project(self.folder)
        self.studio = Studio()

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def checks(self, name, check=None):
        return [m for m in self.studio.validation(name)["validation"] if check is None or m["check"] == check]

    def test_a_keyword_step_without_the_session_gets_a_message_and_the_step_to_add(self):
        scenario(self.folder, "Buy", [KEYWORD_STEP])
        found = self.checks("Buy", "session")
        self.assertEqual(len(found), 1, found)
        self.assertIn("2 of 2 test(s) of shop in Web start with Start Session    shop    standard", found[0]["evidence"])
        self.assertEqual(found[0]["fix"], {"step": 0, "at": 0, "call": {"keyword": "Start Session", "args": ["shop", "standard"]}})
        out = self.studio.add_step("Buy", {"id": found[0]["id"]})
        self.assertEqual([m for m in out["validation"] if m["check"] == "session"], [])
        saved = json.loads((self.folder / "Scenarios" / "Buy.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["steps"][0]["keywords"], [{"keyword": "Start Session", "args": ["shop", "standard"]},
                                                         {"keyword": "Open Home", "args": []}])

    def test_a_step_that_starts_its_session_gets_none(self):
        scenario(self.folder, "Buy", [{"id": "web1", "framework": "Web", "test": "Apps/shop/Tests/Shop.robot", "tests": ["Buy"]},
                                      {"id": "web2", "framework": "Web", "keywords": [
                                          {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Open Home"}]}])
        self.assertEqual(self.checks("Buy", "session"), [])

    def test_a_playwright_test_without_the_session_gets_a_message_without_a_step_to_add(self):
        scenario(self.folder, "Look", [{"id": "pw1", "framework": "Pw", "test": "Apps/shop/tests/look.spec.ts", "tests": ["look"]},
                                       {"id": "pw2", "framework": "Pw", "test": "Apps/shop/tests/buy.spec.ts", "tests": ["pay"]}])
        found = self.checks("Look", "session")
        self.assertEqual([m["step"] for m in found], [1], found)
        self.assertIn("2 of 3 test(s) of shop in Pw start with signIn    page    shop", found[0]["evidence"])
        self.assertIsNone(found[0]["fix"], "a test is never changed: no step to add")

    def test_a_session_call_that_does_not_name_the_application_is_learned_from_where_it_stands(self):
        """ARC-40: a Robot suite's setup call and a Playwright beforeEach call with a callback in its arguments."""
        robot, pw = self.folder.parent / "Robot", self.folder.parent / "Pw"
        helpers.write(robot / "Apps" / "depot" / "app.json", {})
        helpers.write(robot / "Resources" / "Portal.resource",
                      "*** Keywords ***\nOpen Portal\n    [Arguments]    ${role}\n    No Operation\n")
        helpers.write(robot / "Apps" / "depot" / "Pages" / "DepotHomePage.resource",
                      "*** Keywords ***\nOpen Stock\n    Click    Stock.list\n")
        helpers.write(robot / "Apps" / "depot" / "Tests" / "Depot.robot",
                      "*** Settings ***\nResource    ../../../Resources/Portal.resource\nResource    ../Pages/DepotHomePage.resource\n"
                      "Test Setup    Open Portal    clerk\n\n*** Test Cases ***\nCount\n    Open Stock\nShelve\n    Open Stock\n")
        helpers.write(pw / "Apps" / "yard" / "app.json", {})
        helpers.write(pw / "Apps" / "yard" / "tests" / "load.spec.ts",
                      'import { test } from "@playwright/test";\ntest.beforeEach(async ({ page }) => {\n'
                      '  await openPortal(page, async () => { await wait(1); });\n});\n'
                      'test("load", async ({ page }) => {\n  await page.goto("/a");\n});\n'
                      'test("unload", async ({ page }) => {\n  await page.goto("/b");\n});\n')
        helpers.write(pw / "Apps" / "yard" / "tests" / "bare.spec.ts",
                      'import { test } from "@playwright/test";\ntest("bare", async ({ page }) => {\n  await page.goto("/c");\n});\n')
        scenario(self.folder, "Depot", [{"id": "web1", "framework": "Web", "keyword": "Open Stock", "args": []}])
        found = self.checks("Depot", "session")
        self.assertEqual(len(found), 1, found)
        self.assertIn("2 of 2 test(s) of depot in Web start with Open Portal    clerk", found[0]["evidence"])
        scenario(self.folder, "Yard", [{"id": "pw1", "framework": "Pw", "test": "Apps/yard/tests/bare.spec.ts", "tests": ["bare"]}])
        found = self.checks("Yard", "session")
        self.assertEqual(len(found), 1, found)
        self.assertIn("2 of 3 test(s) of yard in Pw start with openPortal", found[0]["evidence"])
        scenario(self.folder, "Yard", [{"id": "pw1", "framework": "Pw", "test": "Apps/yard/tests/load.spec.ts", "tests": ["load"]}])
        self.assertEqual(self.checks("Yard", "session"), [])

    def test_the_no_value_warning_names_the_data_call_of_the_frameworks_map(self):
        """RUL-17: the call named in the planner's warning comes from the map's keywords.read, not from code."""
        scenario(self.folder, "Street", [{"id": "web1", "framework": "Web", "keywords": [
            {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Fill Street"}]}])
        robot = self.folder.parent / "Robot"
        page = robot / "Apps" / "shop" / "Pages" / "ShopCheckoutPage.resource"
        page.write_text(page.read_text(encoding="utf-8").replace("Get Data    Street", "Fetch Column    Street"), encoding="utf-8")
        config = json.loads((self.folder / "frameworks.json").read_text(encoding="utf-8"))
        config["frameworks"]["Web"]["keywords"] = {"read": "Fetch Column"}
        helpers.write(self.folder / "frameworks.json", config)
        text = json.dumps(self.studio.plan("Street")["messages"])
        self.assertIn("column 'Street' has no value (Fetch Column in", text)
        self.assertNotIn("Get Data in", text)

    def test_a_column_without_a_value_gets_a_message(self):
        scenario(self.folder, "Street", [{"id": "web1", "framework": "Web", "keywords": [
            {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Fill Street"}]}])
        found = self.checks("Street", "data")
        self.assertEqual([(m["step"], m["title"]) for m in found], [(1, "No value for Street")], found)

    def test_dismissed_stays_dismissed_through_a_save(self):
        scenario(self.folder, "Buy", [KEYWORD_STEP])
        message = self.checks("Buy", "session")[0]
        out = self.studio.dismiss("Buy", {"id": message["id"]})
        self.assertTrue(next(m for m in out["validation"] if m["id"] == message["id"])["dismissed"])
        page = self.studio.get("Buy")
        saved = self.studio.save("Buy", {"scenario": {"name": "Buy", "items": page["items"]}, "updated": page["updated"]})
        self.assertTrue(next(m for m in saved["validation"] if m["id"] == message["id"])["dismissed"],
                        "the save of the page keeps what was dismissed")
        out = self.studio.dismiss("Buy", {"id": message["id"], "dismissed": False})
        self.assertFalse(next(m for m in out["validation"] if m["id"] == message["id"])["dismissed"])

    def test_the_check_before_a_run_has_the_messages(self):
        scenario(self.folder, "Buy", [KEYWORD_STEP])
        found = self.studio.check("Buy")
        self.assertEqual([m["check"] for m in found["validation"]], ["session"])

    def test_the_crawl_checks(self):
        self.studio.crawl = FakeCrawl()
        scenario(self.folder, "Crawl", [{"id": "web1", "framework": "Web", "keywords": [
            {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Open Home"}, {"keyword": "Pay"},
            {"keyword": "Pick Size"}]}])
        found = {m["check"]: m for m in self.checks("Crawl")}
        self.assertEqual(found["continuity"]["title"], "No move from Home to Checkout in the crawl")
        self.assertIn("through Cart (from Home by “Cart”); Go To Cart uses that control", found["continuity"]["evidence"])
        self.assertEqual(found["continuity"]["fix"]["call"]["keyword"], "Go To Cart")
        self.assertEqual(found["check"]["fix"], {"step": 0, "at": 2, "call": {"keyword": "Verify Checkout", "args": []}})
        self.assertIn("added to the Checkout page by “Sizes” (2 time(s))", found["reveal"]["evidence"])
        self.assertEqual(found["reveal"]["fix"]["call"]["keyword"], "Open Sizes")
        self.studio.crawl = None
        self.assertEqual({m["check"] for m in self.checks("Crawl")}, {"check"},
                         "no crawl: the crawl checks say nothing (the page check reads the page files only)")


class CrawlGraphTests(unittest.TestCase):
    def test_the_graph_is_read_from_a_crawl(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawl = Path(tmp)
            helpers.write(crawl / "site.json", [{"url": "https://s.example/", "page_type": "home", "folder": "p1"},
                                                {"url": "https://s.example/cart", "page_type": "cart", "folder": "p2"}])
            helpers.write(crawl / "page_types.json", {"home": {"name": "Home"}, "cart": {"name": "Cart"}})
            helpers.write(crawl / "p1" / "states.json", [{"state_id": "s1", "n": 1}])
            helpers.write(crawl / "p1" / "transitions.json", [
                {"from_state": "s1", "action": {"element_key": "cart_link", "name": "Cart"},
                 "effects": {"left_page": True, "url": "https://s.example/cart"}},
                {"from_state": "s2", "status": "ok", "action": {"element_key": "menu", "name": "Menu"},
                 "effects": {"added": ["menu_item"]}}])
            g = CrawlGraphs.build(crawl, crawl / "site.json")
        self.assertEqual(g["edges"], {"home": {"cart": [("cart_link", "Cart")]}})
        self.assertEqual(g["added"], {"home": {"menu_item": {("menu", "Menu"): 1}}})
        self.assertEqual(g["initial"], {"home": {"cart_link"}})

    def test_new198_a_page_crawled_again_without_a_new_site_json_makes_the_graph_again(self):
        """The graph is kept (in memory and on disk) per change of the files it is made from: a page's transitions
        written again with site.json unchanged are read again."""
        import os
        from types import SimpleNamespace
        with helpers.temp_repo() as paths:
            crawl = paths.crawl_out / "shop"
            helpers.write(crawl / "site.json", [{"url": "https://s.example/", "page_type": "home", "folder": "p1"},
                                                {"url": "https://s.example/cart", "page_type": "cart", "folder": "p2"}])
            helpers.write(crawl / "p1" / "states.json", [{"state_id": "s1", "n": 1}])
            helpers.write(crawl / "p1" / "transitions.json", [])
            graphs = CrawlGraphs(paths, SimpleNamespace(names=lambda: ["shop"]),
                                 SimpleNamespace(source=lambda app: {"folder": crawl}))
            self.assertEqual(graphs.graph("shop", wait=True)["edges"], {})
            site = os.stat(crawl / "site.json")
            helpers.write(crawl / "p1" / "transitions.json", [
                {"from_state": "s1", "action": {"element_key": "cart_link", "name": "Cart"},
                 "effects": {"left_page": True, "url": "https://s.example/cart"}}])
            os.utime(crawl / "site.json", ns=(site.st_atime_ns, site.st_mtime_ns))
            self.assertEqual(graphs.graph("shop", wait=True)["edges"], {"home": {"cart": [("cart_link", "Cart")]}})


class EditionsTests(Installation):
    """Saved, checked, dismissed and added over HTTP the same way in both editions."""

    def test_both_editions_validate_on_save_and_before_a_run(self):
        folder_with(self.folder, robot_framework(self.tmp / "Robot"), playwright_framework(self.tmp / "Pw"))
        scenario(self.folder, "Buy", [KEYWORD_STEP])
        for edition in ("valiqe", "scenario_builder"):
            platform, server, client = self.start(edition)
            status, page, _ = client.call("/api/e2e/scenarios/Buy")
            self.assertEqual(status, 200, page)
            status, saved, _ = client.call("/api/e2e/scenarios/Buy", {"scenario": {"name": "Buy", "items": page["items"]},
                                                                      "updated": page["updated"]}, "PUT")
            self.assertEqual((status, [m["check"] for m in saved["validation"]]), (200, ["session"]), saved)
            self.assertEqual([m["check"] for m in client.call("/api/e2e/scenarios/Buy/check")[1]["validation"]], ["session"])
            self.stop(platform, server)
        platform, server, client = self.start("scenario_builder")
        message = client.call("/api/e2e/scenarios/Buy/validation")[1]["validation"][0]
        status, out, _ = client.call("/api/e2e/scenarios/Buy/validation/dismiss", {"id": message["id"]})
        self.assertEqual((status, out["validation"][0]["dismissed"]), (200, True), out)
        status, out, _ = client.call("/api/e2e/scenarios/Buy/validation/add", {"id": message["id"]})
        self.assertEqual((status, out["validation"]), (200, []), out)
        self.assertEqual(client.call("/api/e2e/scenarios/Buy/validation/add", {"id": message["id"]})[0], 404,
                         "a message no longer there: nothing added twice")
        rows = client.call("/api/audit?kind=config&q=scenario_validation")[1]
        self.assertEqual(sorted({r["action"] for r in rows}), ["scenario_validation_add", "scenario_validation_dismiss"],
                         "both writes are audited")


class ProjectsTests(unittest.TestCase):
    """Each project sees only its own scenarios' messages."""

    def setUp(self):
        self._e2e_project = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        robot = robot_framework(tmp / "Robot")
        self.folder_a = scenario_folder(tmp / "Workspace" / "ScenA", "Empty A", robot)
        self.folder_b = scenario_folder(tmp / "Workspace" / "ScenB", "Empty B", robot)
        self.p = Platform(self.paths, start_threads=False)
        self.p.frameworks.add(robot, "Robot")
        self.p.settings.save({"scenario.project": str(self.folder_a)})
        self.p.projects.create("Team B", "", workspace=False)
        self.p.projects.update("team-b", frameworks=["Robot"], settings={"scenario.project": str(self.folder_b)})

    def tearDown(self):
        self.p.close()
        e2e.config.use_project(self._e2e_project)
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def validation(self, pid, name):
        mark = PROJECT.set(pid)
        try:
            with e2e.config.within_project(self.p.e2e.project()):
                return self.p.e2e.studio().validation(name)["validation"]
        finally:
            PROJECT.reset(mark)

    def test_each_project_sees_only_its_own_scenarios_messages(self):
        scenario(self.folder_a, "Only A", [KEYWORD_STEP])
        self.assertEqual([m["check"] for m in self.validation("default", "Only A")], ["session"])
        with self.assertRaises(Exception) as refused:
            self.validation("team-b", "Only A")
        self.assertEqual(getattr(refused.exception, "status", None), 404, refused.exception)
        self.assertEqual(self.validation("team-b", "Empty B"), [])


if __name__ == "__main__":
    unittest.main()
