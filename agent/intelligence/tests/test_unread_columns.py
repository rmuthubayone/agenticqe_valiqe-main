"""
NEW-128: a value a scenario step gives under a column its test does not read (the test then quietly uses its own
default) stops the run in the check before it, and the scenario editor offers to re-link it.

Checks:
    the check before a run: a value under a column the test reads no longer is a problem (the run does not start),
    naming the columns the test reads and the nearest one when it is clearly the same (same words, or the same default
    value in the test's data sheet) - for a Playwright test and a Robot keyword step alike
    a column the test reads passes; a field of a same-fields group (fields.json) with one it reads passes; a test
    whose data row is used whole (its reads not all known) is not judged
    the editor's validation has the message with "Re-link"; applying it (the person's click, the API) moves the value
    to the column the test reads and nothing else; a message without a clear nearest column has no re-link
    in a real browser: the Validation card offers "Re-link to <column>", the click re-links the saved scenario

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_unread_columns -v
"""
import json
import tempfile
import unittest
from pathlib import Path

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402,F401  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
import test_e2e_portal as portal  # noqa: E402
from e2e import datasheet  # noqa: E402
from e2e.server import Studio  # noqa: E402
from test_step_checks import folder_with, playwright_framework, robot_framework, scenario  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

PAY_SPEC = ('import { test } from "@playwright/test";\nimport { data } from "../../../support/data";\n'
            'test("pay", async ({ page }) => {\n  const row = await data("Pay");\n'
            '  await page.fill("#holder", row["Card Holder"]);\n  await page.fill("#amount", row["Amount"]);\n});\n')
WHOLE_SPEC = ('import { test } from "@playwright/test";\nimport { data } from "../../../support/data";\n'
              'test("whole", async ({ page }) => {\n  const row = await data("Pay");\n'
              '  await page.fill("#holder", row.Holder);\n});\n')
PAY = "Apps/shop/tests/pay.spec.ts"


class CheckBeforeRun(unittest.TestCase):
    """The rule, on a Playwright and a Robot framework in a temp folder (test_step_checks' small frameworks)."""

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        pw = playwright_framework(tmp / "Pw")
        helpers.write(pw / "Apps" / "shop" / "tests" / "pay.spec.ts", PAY_SPEC)
        helpers.write(pw / "Apps" / "shop" / "tests" / "whole.spec.ts", WHOLE_SPEC)
        datasheet.write_sheet(pw / "Apps" / "shop" / "Data" / "Pay.json",
                              [{"Card Holder": "A N Other", "Amount": "10", "Note": ""}])
        self.folder = folder_with(tmp / "Folder", robot_framework(tmp / "Robot"), pw)
        e2e.config.use_project(self.folder)
        self.studio = Studio()

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def pay(self, data, test=PAY, tests=("pay",)):
        return {"id": "pay", "framework": "Pw", "test": test, "tests": list(tests), "data": data}

    def problems(self, name):
        """(the check, its problems about values given) - this temp framework has no node_modules: that problem is
        the check's too, and not this rule's."""
        found = self.studio.check(name)
        return found, [p["message"] for p in found["problems"] if "no Playwright in" not in p["message"]]

    def test_a_value_under_a_column_the_test_does_not_read_stops_the_run_and_names_the_nearest(self):
        scenario(self.folder, "Renamed", [self.pay({"card_holder": "B Person", "Amount": "12"})])
        found, problems = self.problems("Renamed")
        self.assertFalse(found["ok"], found)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('step 1 (pay) gives "card_holder" but the test reads no such column (it reads: '
                      '"Card Holder", "Amount")', problems[0])
        self.assertIn('"Card Holder" looks like the same column', problems[0])

    def test_the_nearest_column_by_its_default_value(self):
        scenario(self.folder, "Payer", [self.pay({"Payer": "A N Other"})])     # the default of Card Holder
        problems = self.problems("Payer")[1]
        self.assertIn('"Card Holder" looks like the same column', problems[0], problems)

    def test_no_nearest_column_when_none_is_clearly_the_same(self):
        scenario(self.folder, "Other", [self.pay({"Discount Code": "X1"})])
        problems = self.problems("Other")[1]
        self.assertEqual(len(problems), 1, problems)
        self.assertNotIn("looks like the same column", problems[0])
        message = next(m for m in self.studio.validation("Other")["validation"] if m["check"] == "data")
        self.assertIsNone(message["fix"], "nothing to re-link to: the person changes the step")

    def test_a_column_the_test_reads_passes(self):
        scenario(self.folder, "Read", [self.pay({"Card Holder": "B Person", "Amount": "12"})])
        self.assertEqual(self.problems("Read")[1], [])

    def test_a_shared_field_counts_as_read(self):
        helpers.write(self.folder / "fields.json", {"same fields": [{"name": "Holder",
                                                                     "fields": ["Owner Name", "Card Holder"]}]})
        scenario(self.folder, "Shared", [self.pay({"Owner Name": "B Person"})])
        self.assertEqual(self.problems("Shared")[1], [])

    def test_a_test_whose_row_is_used_whole_is_not_judged(self):
        scenario(self.folder, "Whole", [self.pay({"Anything": "x"}, "Apps/shop/tests/whole.spec.ts", ("whole",))])
        self.assertEqual(self.problems("Whole")[1], [])

    def test_a_robot_keyword_step_gets_the_same_rule(self):
        scenario(self.folder, "Street", [{"id": "web1", "framework": "Web", "keywords": [
            {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Fill Street"}],
            "data": {"street": "Main Road", "Street": "Main Road"}}])
        problems = self.problems("Street")[1]
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('gives "street" but the test reads no such column (it reads: "Street")', problems[0])
        self.assertNotIn("looks like the same column", problems[0], "Street is given already: no re-link onto it")

    def test_the_editor_offers_the_re_link_and_the_person_applies_it(self):
        scenario(self.folder, "Relink", [self.pay({"card_holder": "B Person", "Amount": "12"})])
        message = next(m for m in self.studio.validation("Relink")["validation"] if m["check"] == "data")
        self.assertEqual((message["severity"], message["fix"]),
                         ("error", {"step": 0, "relink": {"from": "card_holder", "to": "Card Holder"}}))
        saved_before = json.loads((self.folder / "Scenarios" / "Relink.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_before["steps"][0]["data"], {"card_holder": "B Person", "Amount": "12"},
                         "never re-linked on its own")
        out = self.studio.add_step("Relink", {"id": message["id"]})
        self.assertEqual([m for m in out["validation"] if m["check"] == "data"], [])
        saved = json.loads((self.folder / "Scenarios" / "Relink.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["steps"][0]["data"], {"Card Holder": "B Person", "Amount": "12"})
        self.assertEqual(self.problems("Relink")[1], [])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class EditorRelink(unittest.TestCase):
    """In a real browser, on the portal of test_e2e_portal (its two small Robot frameworks)."""
    call = portal.Page.call

    @classmethod
    def setUpClass(cls):
        portal.Page.setUpClass.__func__(cls)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        portal.Page.tearDownClass.__func__(cls)

    def test_the_validation_card_offers_the_re_link_and_the_click_re_links(self):
        path = self.tmp / "Scenarios" / "Relink Card.json"
        path.write_text(json.dumps({"name": "Relink Card", "description": "", "steps": [
            {"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot", "data": {"email": "x@test.example"}}]}),
            encoding="utf-8")
        page = self.browser.new_page(viewport={"width": 1400, "height": 1000})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base + "/#/asb/scenario/Relink%20Card")
        button = page.locator("[data-val] [data-vadd]")
        button.wait_for(timeout=30000)
        item = page.locator("[data-val] li", has=page.locator("[data-vadd]"))
        self.assertIn('gives "email" but the test reads no such column', item.inner_text())
        self.assertEqual(button.inner_text().strip(), "Re-link to Email")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["steps"][0]["data"], {"email": "x@test.example"})
        button.click()
        page.wait_for_selector("text=now gives Email instead of email", timeout=30000)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["steps"][0]["data"], {"Email": "x@test.example"})
        self.assertEqual(page.locator("[data-val] [data-vadd]").count(), 0)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
