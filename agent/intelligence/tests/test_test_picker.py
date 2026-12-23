r"""
NEW-120: the Run and the Build form share one list of tests - every test with its own checkbox, a search above it,
"Select all" for the tests the search shows (and clearing them again), "n of m selected", Start enabled only when at
least one test is ticked, and the job gets exactly the ticked names (never "all"). In a real browser, loopback only;
the job request is caught in the browser, so nothing is started. Skipped when Playwright is not installed.

Run (repo root):
    .venv\Scripts\python.exe -m unittest discover -s agent\intelligence\tests -p test_test_picker.py -v
"""

import json
import unittest
import unittest.mock
from pathlib import Path

import helpers
from qeip import built_tests
from test_page_scans import make_repo
import test_ui_flows
from test_ui_flows import _BrowserCase, expect, sync_playwright

BUILT = ("alpha_cart", "beta_cart")
NAMES = ("alpha_cart", "beta_cart", "gamma_login")


def setUpModule():
    test_ui_flows.setUpModule()


def tearDownModule():
    test_ui_flows.tearDownModule()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class OnePickerForBothForms(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        for name in NAMES:
            helpers.write(cls.paths.agent / "input" / "test_cases" / name / "test_case.json",
                          {"objective": f"Check {name}", "steps": ["Open the home page"]})
        cls.start_server()
        for name in NAMES:
            cls.p.app_data.assign(name, "demo")
        cls.built = unittest.mock.patch.object(
            built_tests.BuiltTests, "finder",     # the shared answer (NEW-151)
            lambda self, names=None: (lambda name: (Path("S") / name, 1.0) if name in BUILT else (None, None)))
        cls.built.start()

    @classmethod
    def tearDownClass(cls):
        cls.built.stop()
        super().tearDownClass()

    def catch_jobs(self):
        """The requests the form sends, answered in the browser (as one waiting for approval): no job is started."""
        sent = []

        def handle(route, request):
            sent.append(json.loads(request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"approval": True, "message": "caught"}))

        self.page.route("**/api/run", handle)
        self.page.route("**/api/build", handle)
        return sent

    def form(self, route):
        self.open(route)
        if self.page.locator("[data-new]").is_visible():  # the form stays open from an earlier visit
            self.page.locator("[data-new]").click()
        expect(self.page.locator("[data-picklist]")).to_be_visible()
        return self.page

    def names(self, page, visible=True):
        rows = page.locator("[data-pick-row]")
        return [rows.nth(i).locator("input").get_attribute("value") for i in range(rows.count())
                if not visible or rows.nth(i).is_visible()]

    def ticked(self, page):
        return [i.get_attribute("value") for i in page.locator("[data-picklist] input:checked").all()]

    def test_the_run_form_lists_the_built_tests_at_once_with_no_radio_buttons(self):
        page = self.form("#/exec/runs")
        self.assertEqual(self.names(page), list(BUILT), "only what may run, listed without choosing anything first")
        self.assertEqual(page.locator('#startcard input[type="radio"]').count(), 0)
        self.assertNotIn("Pick tests", page.locator("#startcard").inner_text())
        self.assertIn("0 of 2 selected", page.locator("[data-pick-count]").inner_text())
        expect(page.locator("[data-start]")).to_be_disabled()
        self.no_script_errors()

    def test_search_filters_and_select_all_ticks_only_the_shown_tests_and_clears_them(self):
        page = self.form("#/exec/runs")
        page.locator("[data-pick-q]").fill("beta")
        self.assertEqual(self.names(page), ["beta_cart"])
        page.locator("[data-pick-all]").check()
        self.assertEqual(self.ticked(page), ["beta_cart"], "alpha_cart is not shown, so it is not ticked")
        self.assertIn("1 of 2 selected", page.locator("[data-pick-count]").inner_text())
        page.locator("[data-pick-q]").fill("")
        self.assertEqual(self.names(page), list(BUILT))
        page.locator("[data-pick-all]").check()
        self.assertEqual(self.ticked(page), list(BUILT))
        page.locator("[data-pick-all]").uncheck()
        self.assertEqual(self.ticked(page), [], "Select all again clears them")
        page.locator("[data-pick-q]").fill("zzz")
        self.assertEqual(self.names(page), [])
        expect(page.locator("[data-pick-none]")).to_be_visible()
        expect(page.locator("[data-pick-all]")).to_be_disabled()
        self.no_script_errors()

    def test_the_run_gets_exactly_the_ticked_names_never_all(self):
        page = self.form("#/exec/runs")
        sent = self.catch_jobs()
        expect(page.locator("[data-start]")).to_be_disabled()
        page.get_by_label("beta_cart").check()
        expect(page.locator("[data-start]")).to_be_enabled()
        page.locator("[data-start]").click()
        page.wait_for_timeout(500)
        self.assertEqual([body["tests"] for body in sent], [["beta_cart"]])
        page = self.form("#/exec/runs")
        page.locator("[data-pick-all]").check()
        page.locator("[data-start]").click()
        page.wait_for_timeout(500)
        self.assertEqual(sent[-1]["tests"], list(BUILT), "all ticked is still the names, not 'all'")
        page = self.form("#/exec/runs")
        page.locator("[data-pick-all]").check()
        page.locator("[data-pick-all]").uncheck()
        expect(page.locator("[data-start]")).to_be_disabled()
        self.no_script_errors()

    def test_the_keyboard_reaches_every_checkbox_and_each_has_a_label(self):
        page = self.form("#/exec/runs")
        for box in page.locator("#startcard [data-picklist] input, #startcard [data-pick-all]").all():
            self.assertGreaterEqual(box.evaluate("e => e.labels.length"), 1, "every checkbox has a label")
        page.locator("[data-pick-q]").focus()
        page.keyboard.press("Tab")
        self.assertTrue(self.focused("[data-pick-all]"))
        for name in BUILT:
            page.keyboard.press("Tab")
            self.assertTrue(self.focused(f'[data-picklist] input[value="{name}"]'), name)
            page.keyboard.press("Space")
        self.assertEqual(self.ticked(page), list(BUILT))
        self.assertIn("2 of 2 selected", page.locator("[data-pick-count]").inner_text())

    def test_the_build_form_uses_the_same_picker_and_lists_every_test(self):
        page = self.form("#/build/builds")
        self.assertEqual(self.names(page), sorted(NAMES + ("buy",)), "a build lists the tests not built too")
        self.assertEqual(page.locator('#startcard input[type="radio"]').count(), 0)
        sent = self.catch_jobs()
        expect(page.locator("[data-start]")).to_be_disabled()
        page.locator("[data-pick-q]").fill("login")
        page.locator("[data-pick-all]").check()
        expect(page.locator("[data-start]")).to_be_enabled()
        page.locator("[data-start]").click()
        page.wait_for_timeout(500)
        self.assertEqual([body["tests"] for body in sent], [["gamma_login"]])
        self.no_script_errors()

    def test_the_quick_pick_ticks_its_tests_and_the_count_follows(self):
        page = self.form("#/build/builds")
        quick = page.locator("[data-pick]", has_text="Not built")
        if quick.count() == 0:
            self.skipTest("no quick pick offered here")
        quick.first.click()
        self.assertEqual(self.ticked(page), ["buy", "gamma_login"])
        self.assertIn("2 of 4 selected", page.locator("[data-pick-count]").inner_text())
        expect(page.locator("[data-start]")).to_be_enabled()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class NothingBuilt(_BrowserCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()
        cls.p.app_data.assign("buy", "demo")

    def test_a_project_with_no_built_tests_says_so_and_run_stays_disabled(self):
        self.open("#/exec/runs")
        page = self.page
        page.locator("[data-new]").click()
        expect(page.locator("#startcard")).to_contain_text("is built")
        self.assertEqual(page.locator("[data-picklist]").count(), 0)
        expect(page.locator("[data-start]")).to_be_disabled()
        self.no_script_errors()


class StartGatingWrittenOnce(unittest.TestCase):
    """Nothing implemented twice: the Start button gating is one helper used by every start form."""

    def test_every_start_form_uses_the_one_helper(self):
        js = Path(__file__).resolve().parent.parent / "ui" / "js"
        for name in ("app.js", "views/jobs.js", "views/testcases.js"):
            src = (js / name).read_text(encoding="utf8")
            self.assertIn("gateStart(", src, name)
            self.assertNotIn(".disabled = !!form.startable", src, name)
            self.assertNotIn("form.startable(", src, name)
        self.assertIn("export function gateStart", (js / "views/jobforms.js").read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
