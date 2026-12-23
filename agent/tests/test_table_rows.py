"""
Table rows (table_rows.py, locator_agent): "In the row where Name is Ann, click Edit", "Verify the row where Order
is 42 shows Shipped" - the table of the crawled page with that column, the row by the cell's value, the control in
it or the row itself for a check; the words are data a project extends; the selector is one Playwright selector
every framework publishes as it is.
    python -m unittest agent.tests.test_table_rows
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent as locator  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import publish_engine as pe  # noqa: E402
import qe_common  # noqa: E402
import table_rows  # noqa: E402
import test_model as m  # noqa: E402


def element(key, text, tag="button", table=None, header=None, index=None, scans=(1,)):
    out = {"key": key, "tag": tag, "role": "", "text": text, "accessible_name": text, "placeholder": "",
           "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
           "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
           "scans": list(scans), "occurrences": [{"scan": s, "key": key} for s in scans]}
    if table:
        out["table"] = {"id": table, "label": ""}
    if header:
        out["column"] = {"index": index, "header": header}
    return out


PAGE = [element("name_cell", "Ann", "td", "people", "Name", 1), element("edit", "Edit", "button", "people",
                                                                          "Actions", 3),
        element("order_cell", "42", "td", "orders", "Order", 1), element("status", "Shipped", "td", "orders",
                                                                         "Status", 2),
        element("save", "Save")]

HTML = """
<table id="people"><thead><tr><th>Name</th><th>Role</th><th>Actions</th></tr></thead><tbody>
<tr><td>Bob</td><td>Admin</td><td><button onclick="window.hit='Bob'">Edit</button></td></tr>
<tr><td>Ann</td><td>User</td><td><button onclick="window.hit='Ann'">Edit</button></td></tr>
<tr><td>Annabel</td><td>User</td><td><button onclick="window.hit='Annabel'">Edit</button></td></tr>
</tbody></table>
<table id="orders"><tr><th>Order</th><th>Status</th></tr>
<tr><td>41</td><td>Shipped</td></tr><tr><td>42</td><td>Shipped</td></tr><tr><td>142</td><td>Pending</td></tr></table>
"""


def step(description, action, action_type):
    return {"step": 1, "action": action, "action_type": action_type, "description": description}


class ReadingTheStep(unittest.TestCase):

    def test_the_row_its_control_and_what_it_shows(self):
        for text, expected in (
                ("In the row where Name is Ann, click Edit",
                 {"column": "Name", "value": "Ann", "target": "click Edit", "expected": ""}),
                ("Verify the row where Order is 42 shows Shipped",
                 {"column": "Order", "value": "42", "target": "", "expected": "Shipped"}),
                ('Click Delete in the row where Email is "a@b.example"',
                 {"column": "Email", "value": "a@b.example", "target": "Click Delete", "expected": ""}),
                ('Verify the record whose Order Status equals ||Open|| contains "Due today"',
                 {"column": "Order Status", "value": "Open", "target": "", "expected": "Due today",
                  "data": True}),
                # GAP-05: an unquoted value of several words runs to the clause's end, not to its first space.
                ("In the row where Name is Ann Lee, click Edit",
                 {"column": "Name", "value": "Ann Lee", "target": "click Edit", "expected": ""}),
                ("Click Edit in the row where Name is Ann Lee.",
                 {"column": "Name", "value": "Ann Lee", "target": "Click Edit", "expected": ""}),
                ("Verify the row where Customer is Ann Lee shows Shipped",
                 {"column": "Customer", "value": "Ann Lee", "target": "", "expected": "Shipped"}),
                # ARC-46: no comma before the control - the catalog's action word ends the value.
                ("In the row where Name is Ann Lee click Edit",
                 {"column": "Name", "value": "Ann Lee", "target": "click Edit", "expected": ""}),
                ("In the row where Name is Ann Open Source double click Edit",
                 {"column": "Name", "value": "Ann Open Source", "target": "double click Edit", "expected": ""}),
                ("In the row where Name is ||Ann Lee||; click Edit",
                 {"column": "Name", "value": "Ann Lee", "target": "click Edit", "expected": "", "data": True})):
            with self.subTest(text):
                self.assertEqual(table_rows.read_row_step(text), expected)
        self.assertIsNone(table_rows.read_row_step("Click the Save button"))
        self.assertIsNone(table_rows.read_row_step("Verify the order status is Shipped"))

    def test_the_words_are_data_a_project_extends(self):
        self.assertIsNone(table_rows.read_row_step("In der Zeile wo Name ist Ann, click Edit"))
        words = {**qe_common.LANGUAGE_WORDS, "row_words": qe_common.LANGUAGE_WORDS["row_words"] + ["zeile"],
                 "row_where_words": qe_common.LANGUAGE_WORDS["row_where_words"] + ["wo"],
                 "row_is_words": qe_common.LANGUAGE_WORDS["row_is_words"] + ["ist"],
                 "row_lead_words": qe_common.LANGUAGE_WORDS["row_lead_words"] + ["der"]}
        with unittest.mock.patch.dict(qe_common.LANGUAGE_WORDS, words):
            self.assertEqual(table_rows.read_row_step("In der Zeile wo Name ist Ann, click Edit")["value"], "Ann")


class TheElement(unittest.TestCase):

    def test_a_control_in_the_row(self):
        found, note = table_rows.row_binding(step("In the row where Name is Ann, click Edit", "Click", "CLICK"), PAGE)
        self.assertEqual(found["selectors"][0]["selector"],
                         "xpath=//*[@id='people']//*[self::tr or @role='row'][*[self::td or self::th or "
                         "@role='cell' or @role='gridcell' or @role='rowheader' or @role='columnheader'][1]"
                         "[normalize-space(.)='Ann']]//*[self::button][normalize-space(.)='Edit' or "
                         "@aria-label='Edit' or @title='Edit' or @value='Edit']")
        self.assertIn("'Edit' in the row where Name is Ann", note)
        self.assertEqual(found["scans"], [1])

    def test_a_check_of_the_row(self):
        found, _ = table_rows.row_binding(step("Verify the row where Order is 42 shows Shipped", "Verify", "VERIFY"),
                                          PAGE)
        self.assertTrue(found["selectors"][0]["selector"].startswith("xpath=//*[@id='orders']//"))
        self.assertTrue(found["selectors"][0]["selector"].endswith(
            "[normalize-space(.)='42']][contains(normalize-space(.), 'Shipped')]"))

    def test_a_row_the_tests_data_names_takes_its_value_from_the_data(self):
        # GAP-05: "||Ann||" (or the step's data value, as the pipeline quotes a marked value) names the row by the
        # test's data: the keyword's selector holds the argument where the written value was, filled when it runs.
        import model_builder
        for description, data in (("In the row where Name is ||Ann||, click Edit", None),
                                  ('In the row where Name is "Ann", click Edit', "Ann")):
            with self.subTest(description):
                found, _ = table_rows.row_binding({**step(description, "Click", "CLICK"), "data": data}, PAGE)
                self.assertEqual(found["row_of"], {"column": "Name", "value": "Ann", "data": True})
                located = {"step": 1, "status": model_builder.LOCATED, "action_type": "CLICK", "element": found,
                           "data_value": "Ann", "description": description}
                locators = model_builder.Locators()
                ops, _ = model_builder.keyword_ops("CLICK", [located], ["name"], locators, [])
                self.assertEqual([o["op"] for o in ops], ["set", "click_as_user"])
                parts = ops[0]["args"][0]["raw"]
                self.assertEqual([p for p in parts if p.get("quote") == "xpath"],
                                 [{"var": "name", "quote": "xpath"}], "the value is written as an XPath literal")
                self.assertIn("[normalize-space(.)=", parts[0]["text"])
                self.assertNotIn("'Ann'", json.dumps(parts), "not the written value")
        found, _ = table_rows.row_binding(step("In the row where Name is Ann, click Edit", "Click", "CLICK"), PAGE)
        self.assertNotIn("data", found["row_of"], "a written value is the row's own")
        check, _ = table_rows.row_binding(step("Verify the row where Order is ||42|| shows Shipped", "Verify",
                                               "VERIFY"), PAGE)
        locators = model_builder.Locators()
        ops, _ = model_builder.keyword_ops("VERIFY", [{"step": 1, "status": model_builder.LOCATED,
                                                       "action_type": "VERIFY", "element": check}],
                                           ["order"], locators, [])
        self.assertIn("[contains(normalize-space(.), 'Shipped')]", json.dumps(ops[0]["args"][0]["raw"]))
        self.assertEqual([o["op"] for o in ops], ["set", "shown_should_be", "text_should_contain"])
        self.assertEqual(ops[2]["args"][1], {"text": "Shipped"}, "NEW-275: the row's value check is recorded")
        plain, _ = table_rows.row_binding(step("Verify the row where Order is ||42||", "Verify", "VERIFY"), PAGE)
        ops, _ = model_builder.keyword_ops("VERIFY", [{"step": 1, "status": model_builder.LOCATED,
                                                       "action_type": "VERIFY", "element": plain}],
                                           ["order"], model_builder.Locators(), [])
        self.assertEqual([o["op"] for o in ops][-2:], ["shown_should_be", "text_should_contain"])
        self.assertEqual(ops[-1]["args"][1], {"var": "order"}, "no value written: the data value that names the row")

    def test_a_column_no_table_has(self):
        found, note = table_rows.row_binding(step("In the row where Colour is red, click Edit", "Click", "CLICK"),
                                             PAGE)
        self.assertIsNone(found)
        self.assertIn("no table of the crawled page has a column 'Colour'", note)
        self.assertEqual(table_rows.row_binding(step("Click Save", "Click", "CLICK"), PAGE), (None, None))

    def test_the_locator_stage_binds_the_row(self):
        context = locator.build_step_contexts({"steps": [{"step": 1, "action": "Click",
                                                          "description": "In the row where Name is Ann, click Edit"}]},
                                              {})[0]
        with unittest.mock.patch("builtins.print"), \
                crawl_patch.object(locator, "page_reference", return_value=None):
            result = locator.locate_steps(None, [context], PAGE)[0]
        self.assertTrue(result.get("bound"), result)
        self.assertEqual(result["element"]["row_of"], {"column": "Name", "value": "Ann"})

    def test_in_a_real_browser_the_selectors_find_the_row(self):
        try:
            from playwright.sync_api import sync_playwright
            playwright = sync_playwright().start()
        except Exception as error:      # noqa: BLE001 - no Playwright here: nothing to run it in
            self.skipTest(f"Playwright: {error}")
        try:
            try:
                browser = playwright.chromium.launch()
            except Exception as error:  # noqa: BLE001
                self.skipTest(f"no browser: {error}")
            page = browser.new_page()
            page.set_content(HTML)
            click, _ = table_rows.row_binding(step("In the row where Name is Ann, click Edit", "Click", "CLICK"), PAGE)
            page.locator(click["selectors"][0]["selector"]).click()
            self.assertEqual(page.evaluate("window.hit"), "Ann", "Ann's row, not Annabel's")
            check, _ = table_rows.row_binding(
                step("Verify the row where Order is 42 shows Shipped", "Verify", "VERIFY"), PAGE)
            self.assertEqual(page.locator(check["selectors"][0]["selector"]).count(), 1)
            wrong, _ = table_rows.row_binding(
                step("Verify the row where Order is 142 shows Shipped", "Verify", "VERIFY"), PAGE)
            self.assertEqual(page.locator(wrong["selectors"][0]["selector"]).count(), 0)
            browser.close()
        finally:
            playwright.stop()


class ApostropheInTheValue(unittest.TestCase):

    def test_a_data_named_value_is_an_xpath_literal_when_the_test_runs(self):
        # ARC-46: a value with an apostrophe (O'Neil) breaks a selector holding it between quotes; the selector is
        # built when the test runs, the value as an XPath literal (concat() for both kinds of quote) - every framework.
        import model_builder
        found, _ = table_rows.row_binding(step("In the row where Name is ||Ann||, click Edit", "Click", "CLICK"), PAGE)
        located = {"step": 1, "status": model_builder.LOCATED, "action_type": "CLICK", "element": found,
                   "data_value": "Ann", "description": "In the row where Name is ||Ann||, click Edit"}
        ops, _ = model_builder.keyword_ops("CLICK", [located], ["name"], model_builder.Locators(), [])
        model = {"test_name": "a", "data": {"APP_URL": "https://app.example/people"}, "locators": [],
                 "keywords": [{"name": "Click Edit In Row", "page": "People", "params": ["name"], "notes": [],
                               "ops": ops}],
                 "steps": [{"step": 1, "keyword": "Click Edit In Row", "page": "People", "args": ["name"],
                            "ops": [m.comment("Step 1: click Edit")]}]}
        folder = Path(tempfile.mkdtemp())
        try:
            (folder / "generated" / "a").mkdir(parents=True)
            (folder / "generated" / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            pe.publish("app", "App", folder / "generated", folder / "Apps", "generated_test",
                       ["robot", "playwright-ts", "playwright-js", "playwright-py"])
            for relative, marker in (("playwright-ts/pages/methods/AppPeoplePage.ts", "concat('', '"),
                                     ("playwright-js/pages/methods/AppPeoplePage.js", "concat('', '"),
                                     ("playwright-py/pages/app_people_page.py", "concat('', '"),
                                     ("Pages/Resources/AppPeoplePage.resource", "concat(")):
                text = (folder / "Apps/app" / relative).read_text(encoding="utf-8")
                self.assertIn(marker, text, relative)
                self.assertIn("normalize-space(.)", text, relative)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class EveryFramework(unittest.TestCase):

    def test_the_selector_is_published_as_it_is(self):
        found, _ = table_rows.row_binding(step("In the row where Name is Ann, click Edit", "Click", "CLICK"), PAGE)
        selector = found["selectors"][0]["selector"]
        model = {"test_name": "a", "data": {"APP_URL": "https://app.example/people"},
                 "locators": [{"name": "ROW_NAME_EDIT", "selector": selector, "pages": ["People"], "kind": "button"}],
                 "keywords": [{"name": "Click Edit In Row", "page": "People", "params": [], "notes": [],
                               "ops": [m.op("click_as_user", m.loc("ROW_NAME_EDIT"))]}],
                 "steps": [{"step": 1, "keyword": "Click Edit In Row", "page": "People", "args": [],
                            "ops": [m.comment("Step 1: in the row where Name is Ann, click Edit")]}]}
        folder = Path(tempfile.mkdtemp())
        try:
            (folder / "generated" / "a").mkdir(parents=True)
            (folder / "generated" / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
            pe.publish("app", "App", folder / "generated", folder / "Apps", "generated_test",
                       ["robot", "playwright-ts", "playwright-js", "playwright-py"])
            locators = json.loads((folder / "Apps/app/Pages/locators/AppPeoplePage.locators.json").read_text(
                encoding="utf-8"))
            self.assertIn(selector, json.dumps(locators, ensure_ascii=False).replace("\\\"", "\""))
            for relative in ("Pages/Resources/AppPeoplePage.resource", "playwright-ts/pages/methods/AppPeoplePage.ts",
                             "playwright-js/pages/methods/AppPeoplePage.js", "playwright-py/pages/app_people_page.py"):
                self.assertTrue((folder / "Apps/app" / relative).exists(), relative)
        finally:
            shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
