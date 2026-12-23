"""NEW-150 and NEW-149: the scenario editor's tabs and its Run tab, in a real browser (Playwright; skipped without it), on
the two small frameworks of test_e2e_engine.py in a temporary scenario project.

NEW-150: the tabs come in the order Steps, Values between steps, Test data, Plan preview, Run, Versions and links (each
opens by its name in the address); the Test data tab has no expandable list of every value the steps use, only the
values the steps read that are not a column yet, each with the step that reads it, with 'Add them all to this sheet'
and '+ column'; a viewer without asb.testdata sees no add buttons.
NEW-149: the self-healing card of a finished run sits below the Run and Latest run boxes as one collapsed section with a
summary line; opening it shows the details and Accept still works.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_editor_tabs -v
"""
import json
import re
import unittest

import test_e2e_portal as portal

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

TABS = ["Steps", "Values between steps", "Test data", "Plan preview", "Run", "Versions and links"]


def as_viewer(route):
    """The session of a person who may look at scenarios but not change their test data."""
    body = route.fetch().json()
    mine = body.get("projects") or (body.get("user") or {}).get("projects") or []
    body["user"] = {**(body.get("user") or {}), "name": "viewer", "perms": ["asb.view"], "platform_admin": False,
                    "projects": mine, "project": (mine[0]["id"] if mine else None)}
    route.fulfill(json=body)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class EditorTabs(unittest.TestCase):
    call = portal.Page.call

    @classmethod
    def setUpClass(cls):
        portal.Page.setUpClass.__func__(cls)          # the portal on its two small frameworks
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        portal.Page.tearDownClass.__func__(cls)

    def new_page(self, width=1400):
        page = self.browser.new_page(viewport={"width": width, "height": 1000})
        self.addCleanup(page.close)
        return page

    def open_scenario(self, name):
        self.call("/api/e2e/scenarios", {"name": name})
        page = self.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.base + "/#/asb/scenario")
        page.click(f"text={name}")
        page.wait_for_selector("[data-p=q]")
        return page

    def add_steps(self, page):
        page.fill("[data-p=q]", "buy")
        page.click("[data-add='Alpha|Test|Tests/Shop/Buy :: Buy']")
        page.fill("[data-p=q]", "ship")
        page.click("[data-add='Beta|Test|Tests/Ship :: Ship']")
        self.assertEqual(page.locator(".scstep").count(), 2)
        page.click("[data-save]")
        page.wait_for_selector("[data-save]:disabled", timeout=30000)

    def test_the_tabs_come_in_one_order_and_each_opens_by_its_name(self):
        page = self.open_scenario("Tab Order")
        self.assertEqual([t.strip() for t in page.locator("[data-tabs] a").all_inner_texts()], TABS)
        for tab in ("steps", "flow", "data", "plan", "run", "history"):
            page.goto(f"{self.base}/#/asb/scenario/Tab%20Order/{tab}")
            page.wait_for_selector(f"[data-t={tab}].on")

    def test_the_test_data_tab_has_no_list_of_every_value_but_adds_the_missing_columns(self):
        page = self.open_scenario("Data Tab")
        self.add_steps(page)
        page.click("[data-t=data]")
        page.wait_for_selector("[data-addall]", timeout=30000)
        self.assertNotIn("All the data the steps use", page.locator("[data-body]").inner_text())
        self.assertEqual(page.locator("details[data-usedbox], [data-body] details.more").count(), 0)
        self.assertEqual(page.locator(".needlist th:has-text('Comes from'), .needlist th:has-text('Value now')").count(), 0)
        line = page.locator("[data-missing='Email']")
        self.assertIn("read by", line.inner_text())                      # the value's name and the step that reads it
        before = page.locator("[data-missing]").count()
        self.assertGreater(before, 1)
        line.locator("[data-addcol]").click()                              # + column: that one
        page.wait_for_selector("[data-r='0'][data-c='Email']")
        self.assertEqual(page.locator("[data-missing]").count(), before - 1)
        self.assertEqual(page.locator("[data-missing='Email']").count(), 0)
        page.click("[data-addall]")                                        # Add them all: the rest
        page.wait_for_selector("[data-addall]", state="detached")
        self.assertEqual(page.locator("[data-missing]").count(), 0)
        page.click("[data-save]")
        page.wait_for_selector("[data-save]:disabled", timeout=30000)

    def test_a_viewer_without_the_test_data_permission_sees_no_add_buttons(self):
        page = self.open_scenario("Viewer Data")
        self.add_steps(page)                                               # as the author (no sign-in)
        other = self.new_page()
        other.route("**/api/session", as_viewer)
        other.goto(f"{self.base}/#/asb/scenario/Viewer%20Data/data")
        other.wait_for_selector("[data-needlist]", timeout=30000)
        self.assertEqual(other.locator("[data-addall], [data-addcol]").count(), 0)

    def test_the_self_healing_card_is_one_collapsed_section_below_the_run_boxes_and_accept_works(self):
        proposals = [
            {"id": "p1", "action": "locator", "old": "#old", "new": "#new", "editable": True, "healed": True,
             "step": {"test": "Buy", "keyword": "Click"}},
            {"id": "p2", "action": "review", "advice": "look", "step": {"test": "Buy", "keyword": "Click"}}]
        decided = []

        def card():
            rows = [dict(r, decision="accepted") if r["id"] in decided else r for r in proposals]
            return {"reports": [{"name": "r1", "written": True, "summary": {"healed": 2, "records": 3, "tests": 1},
                                 "proposals": rows}]}

        def job(route):
            url = route.request.url
            if re.search(r"/api/e2e/jobs/[^/?]+/selfheal/decide", url):
                decided.append(json.loads(route.request.post_data)["proposal"])
                return route.fulfill(json={"ok": True, "message": "Accepted"})
            if re.search(r"/api/e2e/jobs/[^/?]+/selfheal", url):
                return route.fulfill(json=card())
            body = route.fetch().json()
            body["selfheal"] = {"on": True}
            route.fulfill(json=body)

        page = self.open_scenario("Heal Card")
        self.add_steps(page)
        page.route(re.compile(r".*/api/e2e/jobs/[^/?]+.*"), job)
        page.click("[data-t=run]")
        page.click("[data-run=dry]")
        page.wait_for_selector("[data-heal-card] details[data-selfheal-fold]", timeout=120000)
        fold = page.locator("[data-heal-card] details[data-selfheal-fold]")
        self.assertFalse(fold.evaluate("e => e.open"), "collapsed when the run was followed live")
        self.assertEqual(fold.locator("summary").inner_text().strip(),
                         "Self-healing: 2 steps healed, 1 change proposed, 1 waiting for your decision")
        latest = page.locator("[data-runs]")
        self.assertGreater(fold.bounding_box()["y"], latest.bounding_box()["y"], "below the Run and Latest run boxes")
        self.assertEqual(page.locator("[data-selfheal] details").count(), 0, "not also inside the progress box")
        fold.locator("summary").click()
        self.assertTrue(fold.evaluate("e => e.open"))
        fold.locator("[data-decide=accept]").click()
        page.click("[data-ok]")                                            # the confirmation
        page.wait_for_function("() => !document.querySelector('[data-selfheal-summary]').textContent.includes('waiting')")
        self.assertEqual(decided, ["p1"])
        self.assertTrue(page.locator("[data-heal-card] details").evaluate("e => e.open"), "stays as the person left it")
        # the tab opened again: the card is collapsed
        page.click("[data-t=steps]")
        page.click("[data-t=run]")
        page.wait_for_selector("[data-heal-card] details[data-selfheal-fold]", timeout=60000)
        self.assertFalse(page.locator("[data-heal-card] details").evaluate("e => e.open"))


if __name__ == "__main__":
    unittest.main()
