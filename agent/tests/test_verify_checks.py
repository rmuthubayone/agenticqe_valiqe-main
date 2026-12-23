"""
More kinds of checks (GAP-02): a value or element not shown, enabled / disabled, checked / unchecked, a count
("the table shows 3 rows", "at least 2 results"), an attribute's value, and a number compared ("greater than 100",
"between 10 and 20"). Read from the catalog's words (action_catalog.json verify_states, verify_checks), built as
framework-neutral ops, written by every framework through its map - and, with node, Playwright and Robot's Browser
library installed, run in a real browser against a page served here in all four (Playwright TypeScript, JavaScript,
Python; Robot Framework).

    python -m unittest agent.tests.test_verify_checks
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
_SUPPORT = os.path.join(_SRC, "script_support")
for _path in (_SRC, _SUPPORT, os.path.dirname(__file__)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import action_map  # noqa: E402
import locator_agent as locator  # noqa: E402
import model_builder  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script  # noqa: E402
import plugin_robot  # noqa: E402
import test_model as m  # noqa: E402
import verify_checks  # noqa: E402

NEW_OPS = ("state_should_be", "hidden_should_be", "shown_should_be", "text_should_not_contain", "count_should_be", "number_should_be",
           "attribute_should_be", "attribute_should_contain")


def _module(name):
    import importlib.util
    return importlib.util.find_spec(name) is not None


def context(description, **extra):
    return locator.build_step_contexts({"steps": [{"step": 1, "action": "Verify", "description": description,
                                                   **extra}]}, {})[0]


class Reading(unittest.TestCase):

    def test_the_check_each_step_makes(self):
        cases = {
            "Verify the table shows 3 rows": ("count", [["==", "3"]]),
            "Verify at least 2 open orders are listed": ("count", [[">=", "2"]]),
            "Verify the list shows between 2 and 5 items": ("count", [[">=", "2"], ["<=", "5"]]),
            "Verify the results show no more than 10 results": ("count", [["<=", "10"]]),
            "Verify the total is greater than 100": ("number", [[">", "100"]]),
            "Verify the price is between $10 and $20.50": ("number", [[">=", "10"], ["<=", "20.50"]]),
            'Verify the cart total is less than "1,000"': ("number", [["<", "1000"]]),
        }
        for description, (kind, bounds) in cases.items():
            with self.subTest(description):
                step = context(description)
                self.assertEqual((step["verify_kind"], step["verify_check"]["bounds"]), (kind, bounds))
                self.assertEqual(step["expected_value"], "", "found by its name, not by a value it shows")

    def test_an_attributes_value(self):
        cases = {
            'Verify the Email field has placeholder "you@example.com"': ("placeholder", "you@example.com", "equals"),
            'Verify the href of the Help link contains "/help"': ("href", "/help", "contains"),
            'Verify the data-state attribute of the panel is "open"': ("data-state", "open", "equals"),
            'Verify the attribute data-state of the panel is "open"': ("data-state", "open", "equals"),
            'Verify the "data-state" attribute of the panel contains "op"': ("data-state", "op", "contains"),
        }
        for description, expected in cases.items():
            with self.subTest(description):
                check = context(description)["verify_check"]
                self.assertEqual((check["name"], check["value"], check["how"]), expected)
        given = context("Verify the Email field has placeholder", data="Your email")
        self.assertEqual(given["verify_check"]["value"], "Your email", "the step's data, when it quotes none")

    def test_steps_that_are_no_such_check(self):
        for description in ('Verify the first 2 rows show "Paid"', 'Verify the message "2 items added" is shown',
                            "Verify the total is $5.00", 'Verify the page title is "Home"',
                            'Verify the label "more than 5 items" is shown'):
            with self.subTest(description):
                self.assertIsNone(verify_checks.read_check(description))
                self.assertNotIn(context(description).get("verify_kind"), verify_checks.CHECK_KINDS)

    def test_the_words_left_name_the_element(self):
        self.assertEqual(locator.without_state_phrase("Verify the total is greater than 100").split(),
                         ["Verify", "the", "total", "is"])
        self.assertEqual(locator.without_state_phrase('Verify the Email field has placeholder "you@example.com"')
                         .split(), ["Verify", "the", "Email", "field", "has"])
        self.assertIn("rows", locator.without_state_phrase("Verify the table shows 3 rows"), "what is counted")

    def test_a_project_adds_its_own_words(self):
        words = verify_checks.load(extension={"verify_checks": {"comparisons": {">": ["exceeding"]},
                                                                "counted_words": ["widgets"]}})
        self.assertEqual(words["comparison_of"]["exceeding"], ">")
        self.assertIn("widgets", words["counted_words"])

    def test_every_check_kind_is_generated(self):
        for description in ("Verify the error message is not displayed", "Verify the Save button is disabled",
                            "Verify the Save button is enabled", "Verify the box is checked",
                            "Verify the box is unchecked", 'Verify the status is not "Pending"',
                            "Verify the table shows 3 rows", "Verify the total is at least 5",
                            'Verify the link has href "/a"'):
            with self.subTest(description):
                self.assertTrue(locator.state_check_generated(context(description)))
        # A value given as data in a step that says a negation elsewhere: the negation may be of something else.
        unsure = context("Verify the status is shown when the form is not saved", data="Pending")
        self.assertEqual(unsure["verify_kind"], locator.NEGATED_VALUE)
        self.assertFalse(locator.state_check_generated(unsure))


class Locating(unittest.TestCase):

    def test_a_value_said_not_shown_on_no_page_is_checked_shown_nowhere(self):
        from test_unit_locator_agent import FakeClient, el
        step = context('Verify the status is not "Pending"')
        with mock.patch("builtins.print"):
            result = locator.locate_steps(FakeClient([{"selected_key": locator.NO_MATCH, "reason": "none"}]),
                                          [step], [el("save", text="Save")])[0]
        self.assertEqual((result["status"], result.get("absent")), (locator.PAGE_TEXT, True))
        ops, notes = model_builder.keyword_ops("VERIFY", [result], ["value"], model_builder.Locators(), [])
        self.assertEqual(ops[0]["op"], "text_should_not_contain")
        self.assertIn("not shown anywhere", notes[0])


class Model(unittest.TestCase):

    def element(self, tag="span", **extra):
        return {"key": "thing", "tag": tag, "text": "Thing", "attributes": {"id": "thing"}, "selector": "#thing",
                "selectors": [{"selector": "#thing", "kind": "id", "unique": True}], **extra}

    def ops(self, description, element=None, arguments=()):
        step = {**context(description), "status": "MATCH", "element": element or self.element()}
        return model_builder.keyword_ops("VERIFY", [step], list(arguments), model_builder.Locators(), [])

    def test_the_ops_of_each_check(self):
        cases = {
            "Verify the thing is not shown": [("hidden_should_be", [])],
            "Verify the thing is disabled": [("state_should_be", ["disabled"])],
            "Verify the thing is enabled": [("state_should_be", ["enabled"])],
            "Verify the thing is checked": [("state_should_be", ["checked"])],
            "Verify the thing is not checked": [("state_should_be", ["unchecked"])],
            "Verify the thing is greater than 100": [("number_should_be", [">", "100"])],
            "Verify the thing is between 10 and 20": [("number_should_be", [">=", "10"]),
                                                      ("number_should_be", ["<=", "20"])],
            'Verify the thing has placeholder "Name"': [("attribute_should_be", ["placeholder", "Name"])],
            'Verify the href of the thing contains "/a"': [("attribute_should_contain", ["href", "/a"])],
        }
        for description, expected in cases.items():
            with self.subTest(description):
                ops, _ = self.ops(description)
                self.assertEqual([(op["op"], [a["text"] for a in op["args"][1:]]) for op in ops], expected)

    def test_a_value_not_shown(self):
        ops, _ = self.ops('Verify the thing does not contain "Pending"', arguments=["value"])
        self.assertEqual(ops, [m.op("text_should_not_contain", ops[0]["args"][0], m.var("value"))])
        # Found by the value itself: its locator holds no value, so the page's text is checked for it.
        found = self.element(attributes={}, selector="text=Pending",
                             selectors=[{"selector": "text=Pending", "kind": "text", "unique": True}])
        ops, _ = self.ops('Verify the thing does not contain "Pending"', found, ["value"])
        self.assertEqual(ops[0]["op"], "text_should_not_contain")

    def test_a_count_counts_a_containers_items_or_the_elements_like_the_one_found(self):
        table = self.element("table")
        ops, notes = self.ops("Verify the thing shows 3 rows", table)
        self.assertEqual(ops[0]["op"], "count_should_be")
        self.assertIn("items of the table", notes[-1])
        self.assertEqual(verify_checks.count_selector(table, "#thing")[0], "#thing >> xpath=.//tr[td]")
        card = self.element("div", selector="#card-2", selectors=[{"selector": "#card-2", "kind": "id", "unique": True},
                                              {"selector": "div.list > div.card:nth-child(2)", "kind": "css-path"}])
        self.assertEqual(verify_checks.count_selector(card, "#card-2")[0], "div.list > div.card")
        self.assertEqual(verify_checks.without_position("xpath=//ul/li[3]"), "xpath=//ul/li")
        self.assertEqual(verify_checks.without_position(".row >> nth=2"), ".row")

    def test_a_count_of_an_element_named_only_by_its_id_counts_its_siblings_from_the_scan(self):
        """GAP-47: no selector but the id names the item: the repeated siblings under its parent are counted."""
        item = self.element("li", parent={"tag": "ul", "id": "items", "classes": ["list"]})
        self.assertEqual(verify_checks.count_selector(item, "#thing"),
                         ("ul#items > li", "the elements like it under the same parent"))
        classed = self.element("div", parent={"tag": "section", "classes": ["cards", "wide"]},
                               attributes={"id": "thing", "role": "listitem"})
        self.assertEqual(verify_checks.count_selector(classed, "#thing")[0],
                         'section.cards.wide > div[role="listitem"]')
        framed_item = self.element("li", parent={"tag": "ul", "id": "items"}, frame="iframe#box")
        self.assertEqual(verify_checks.count_selector(framed_item, "#thing")[0], "iframe#box >>> ul#items > li")
        ops, notes = self.ops("Verify the thing shows 3 rows", item)
        self.assertEqual(ops[0]["op"], "count_should_be")
        self.assertIn("under the same parent", notes[-1])
        for name in ("playwright-ts", "playwright-js", "playwright-py", "robot-web"):
            with self.subTest(name):
                self.assertIsNotNone(action_map.template(action_map.load(name), "count_should_be"))

    def test_gap_59_a_parent_given_as_a_key_is_resolved_through_the_scan_then_counted(self):
        """The scan names the parent by the key of another element: its tag, id and classes name the siblings."""
        scan = {"list1": {"key": "list1", "tag": "ul", "attributes": {"id": "items"}},
                "box1": {"key": "box1", "tag": "section", "classes": ["cards", "wide"], "attributes": {}},
                "bare1": {"key": "bare1", "tag": "div", "attributes": {}}}
        item = self.element("li", parent="list1")
        self.assertEqual(verify_checks.count_selector(item, "#thing", scan),
                         ("ul#items > li", "the elements like it under the same parent"))
        self.assertEqual(verify_checks.count_selector(self.element("div", parent="box1"), "#thing", scan)[0],
                         "section.cards.wide > div")
        for unresolved in ("bare1", "missing"):
            self.assertIsNone(verify_checks.count_selector(self.element("li", parent=unresolved), "#thing", scan)[0])
        step = {**context("Verify the thing shows 3 rows"), "status": "MATCH", "element": item}
        ops, notes = model_builder.keyword_ops("VERIFY", [step], [], model_builder.Locators(), [], scan)
        self.assertEqual(ops[0]["op"], "count_should_be")

    def test_a_count_with_no_selector_for_its_items_is_not_automated_and_says_why(self):
        for element in (self.element("li"), self.element("li", parent={"tag": "ul"}),
                        self.element("li", parent="login1")):
            selector, why = verify_checks.count_selector(element, "#thing")
            self.assertIsNone(selector)
            ops, notes = self.ops("Verify the thing shows 3 rows", element)
            self.assertEqual([op["op"] for op in ops], ["fail"], "not a count of 1")
            self.assertIn("count check not automated", notes[-1])
            self.assertIn("only by its id", notes[-1])
        for name in ("playwright-ts", "playwright-js", "playwright-py", "robot-web"):
            with self.subTest(name):
                self.assertIsNotNone(action_map.template(action_map.load(name), "fail"))


RECORDING = {"text_should_contain", "text_should_be", "text_should_not_contain", "shown_should_be",
             "hidden_should_be", "state_should_be", "count_should_be", "number_should_be", "attribute_should_be",
             "attribute_should_contain"}


class EveryVerifyRecords(unittest.TestCase):
    """NEW-270: a Verify is built as a check that records its expected and found values, never as a wait."""

    element, ops = Model.element, Model.ops

    def valued(self):
        # The element was found by its text, so its selector holds the value the step expects.
        return self.element(selector="//td[text()='Completed']", attributes={},
                            selectors=[{"selector": "//td[text()='Completed']", "kind": "xpath", "unique": True}])

    def verify_ops(self, description, value, element=None, arguments=(), **extra):
        step = {**context(description), "status": "MATCH", "element": element or self.element(),
                "action_type": "VERIFY", "expected_value": value, **extra}
        return model_builder.keyword_ops("VERIFY", [step], list(arguments), model_builder.Locators(), [])[0]

    def test_a_value_found_by_a_raw_locator_is_a_check_recording_expected_and_found(self):
        ops = self.verify_ops('Verify the status is "Completed"', "Completed", self.valued())
        self.assertEqual([op["op"] for op in ops], ["text_should_contain"])
        self.assertEqual(ops[0]["args"][1], m.text("Completed"))
        for emit, expect in ((ts_script.emit_keyword, "await this.textShouldContain("),
                              (plugin_robot.emit_keyword, "Get Text    ")):
            with self.subTest(emit.__module__):
                self.assertTrue(any(expect in line for line in emit([], ops, {})[0]))

    def locator_of(self, description, value, element, kind=None):
        step = {**context(description), "status": "MATCH", "element": element, "action_type": "VERIFY",
                "expected_value": value, **({"verify_kind": kind} if kind else {})}
        locators = model_builder.Locators()
        ops, notes = model_builder.keyword_ops("VERIFY", [step], ["value"] if kind == "negated" else [], locators, [])
        return locators.rows(), ops, notes

    def test_a_verify_locator_never_holds_the_expected_value(self):
        # Found by the value it expects: the locator is the element's other selector, else the page's text.
        with_id = self.element(selector="//td[text()='Completed']", attributes={},
                               selectors=[{"selector": "//td[text()='Completed']", "kind": "xpath", "unique": True},
                                          {"selector": "#status", "kind": "id", "unique": True}])
        rows, ops, notes = self.locator_of('Verify the status is "Completed"', "Completed", with_id)
        self.assertEqual([selector for _, selector in rows], ["#status"])
        self.assertEqual(ops[-1]["op"], "text_should_contain")
        self.assertEqual(ops[-1]["args"][1], m.text("Completed"))
        self.assertTrue(any("holds no expected value" in note for note in notes), notes)
        for kind in (None, "negated"):
            with self.subTest(kind):
                rows, ops, notes = self.locator_of('Verify the status is "Completed"', "Completed", self.valued(), kind)
                self.assertEqual([selector for _, selector in rows], ["xpath=//body"])
                self.assertEqual(ops[-1]["op"], "text_should_not_contain" if kind else "text_should_contain")
                self.assertTrue(any("page's text" in note for note in notes), notes)
        # A check that does not compare the value keeps the element's own selector.
        rows, _, _ = self.locator_of("Verify Completed is disabled", "Completed", self.valued(), "disabled")
        self.assertEqual([selector for _, selector in rows], ["//td[text()='Completed'] >> visible=true"])

    def test_a_verify_with_no_value_is_a_shown_check(self):
        ops = self.verify_ops("Verify the banner is shown", "")
        self.assertEqual([op["op"] for op in ops], ["shown_should_be"])
        self.assertIn("await this.shownShouldBe(", ts_script.emit_keyword([], ops, {})[0][0])
        self.assertIn("Get Element States", plugin_robot.emit_keyword([], ops, {})[0][0])

    def test_no_verify_is_built_without_a_recorded_check(self):
        label = {"status": "PAGE_TEXT", "page_label": ["total"]}
        cases = {
            "a value in a raw locator": self.verify_ops("Verify it is Completed", "Completed", self.valued()),
            "a value from data": self.verify_ops("Verify it is ||x||", "x", arguments=["value"]),
            "shown only": self.verify_ops("Verify it is shown", ""),
            "hidden": self.ops("Verify the thing is not shown")[0],
            "disabled": self.ops("Verify the thing is disabled")[0],
            "a value not shown": self.ops('Verify the thing does not contain "P"', arguments=["value"])[0],
            "a value not shown, found by it": self.ops(
                'Verify the thing does not contain "Pending"',
                self.element(selector="text=Pending", attributes={},
                             selectors=[{"selector": "text=Pending", "kind": "text", "unique": True}]),
                ["value"])[0],
        }
        for name, status in (("a value beside a label", label), ("a value anywhere", {"status": "PAGE_TEXT"}),
                             ("a value nowhere", {"status": "PAGE_TEXT", "absent": True})):
            step = {**context('Verify the total is "5"'), "action_type": "VERIFY", "expected_value": "5", **status}
            cases[name] = model_builder.keyword_ops("VERIFY", [step], ["value"], model_builder.Locators(), [])[0]
        for name, ops in cases.items():
            with self.subTest(name):
                verify = [op for op in ops if op["op"] not in ("comment", "set")]
                self.assertTrue(verify and all(op["op"] in RECORDING for op in verify), [o["op"] for o in ops])

    def test_a_checks_locator_never_holds_its_expected_value(self):
        for status in ({"status": "PAGE_TEXT", "page_label": ["total"]}, {"status": "PAGE_TEXT"},
                       {"status": "PAGE_TEXT", "absent": True}):
            step = {**context('Verify the total is "5"'), "action_type": "VERIFY", "expected_value": "5", **status}
            (op,) = model_builder.keyword_ops("VERIFY", [step], ["value"], model_builder.Locators(), [])[0]
            with self.subTest(status):
                self.assertEqual([p for p in op["args"][0]["raw"] if "var" in p], [])
                self.assertEqual(op["args"][1], m.var("value"))

    def test_the_shown_check_passes_and_fails_with_both_values_kept(self):
        import playwright_support
        page = object.__new__(playwright_support.BasePage)
        seen = []
        real = playwright_support.should_be
        playwright_support.should_be = lambda read, expected, what: seen.append((read(), expected, what)) or read()
        try:
            for visible, wanted, method in ((True, "shown", "shown_should_be"), (False, "hidden", "hidden_should_be")):
                class Found:
                    first = type("F", (), {"is_visible": staticmethod(lambda v=visible: v)})
                page.resolve = lambda target, wait=True, found=Found: found
                getattr(page, method)("t")
                self.assertEqual(seen[-1], ("shown" if visible else "hidden", wanted, "Shown"))
            page.resolve = lambda target, wait=True: type("F", (), {"first": type("G", (), {
                "is_visible": staticmethod(lambda: False)})})
            page.shown_should_be("t")
            self.assertEqual(seen[-1][:2], ("hidden", "shown"), "a failing value: found differs from expected")
        finally:
            playwright_support.should_be = real

    def test_the_javascript_and_typescript_checks_go_through_the_recording_check(self):
        base = os.path.join(os.path.dirname(__file__), "..", "src", "script_support")
        for path, call in (("ts/basePage.ts", "shouldBe("), ("js/basePage.js", "shouldBe(")):
            text = open(os.path.join(base, path), encoding="utf-8").read()
            with self.subTest(path):
                body = text[text.index("shownState("):]
                self.assertIn(call, body[:400])
                self.assertIn('"Shown"', body[:600])


class EveryFramework(unittest.TestCase):

    def test_every_map_writes_every_new_op(self):
        for name in action_map.ui_names():
            amap = action_map.load(name)
            with self.subTest(name):
                self.assertEqual([op for op in NEW_OPS if action_map.template(amap, op) is None], [])
        self.assertTrue(set(NEW_OPS) <= m.OPS)

    def test_robot_and_typescript_lines(self):
        ops = [m.op("state_should_be", m.loc("SAVE"), m.text("disabled")),
               m.op("count_should_be", m.loc("ROWS"), m.text(">="), m.text("3")),
               m.op("attribute_should_contain", m.loc("HELP"), m.text("href"), m.text("/help"))]
        self.assertEqual(plugin_robot.emit_keyword([], ops, {})[0], [
            "    Get Element States    ${SAVE}    contains    disabled",
            "    Get Element Count    ${ROWS}    >=    3",
            "    Get Attribute    ${HELP}    href    *=    /help"])
        self.assertEqual(ts_script.emit_keyword([], ops, {})[0], [
            'await this.stateShouldBe(this.raw(save), "disabled");',
            'await this.countShouldBe(this.raw(rows), ">=", "3");',
            'await this.attributeShouldContain(this.raw(help), "href", "/help");'])

    def test_numbers_compare_in_the_python_runtime(self):
        import web_common
        self.assertEqual(web_common.number_in("Total: $1,250.50"), 1250.5)
        self.assertIsNone(web_common.number_in("none"))
        self.assertTrue(web_common.compares(1250.5, ">", "1,000"))
        self.assertFalse(web_common.compares(5, "<=", "4"))
        self.assertFalse(web_common.compares(None, "==", "4"))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_numbers_compare_in_the_javascript_runtime(self):
        import script_publisher
        code = (f"const w = require({json.dumps(str(script_publisher.SUPPORT_DIR / 'js' / 'webCommon.js'))});"
                "console.log(JSON.stringify([w.numberIn('Total: $1,250.50'), w.compares(1250.5, '>', '1,000'),"
                "w.compares(5, '<=', '4'), w.compares(NaN, '==', '4')]));")
        from test_build_languages import TS_RUNTIME
        done = subprocess.run([shutil.which("node"), "-e", code], capture_output=True, text=True, encoding="utf-8",
                              timeout=60, env={**os.environ, "NODE_PATH": str(TS_RUNTIME)})
        if done.returncode and "@playwright/test" in done.stderr:
            self.skipTest("needs the shared Playwright runtime")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), [1250.5, True, False, False])


# ============================================================
# In a real browser
# ============================================================

PAGE = """<html><head><title>Checks</title></head><body>
<button id=save disabled>Save</button>
<input id=agree type=checkbox checked><input id=later type=checkbox>
<input id=email placeholder="you@example.com">
<a id=help href="/help/start">Help</a>
<span id=status>Done</span>
<span id=total>Total: $1,250.50</span>
<table id=results><tr><th>Name</th></tr><tr><td>A</td></tr><tr><td>B</td></tr><tr><td>C</td></tr></table>
<p id=gone style="display:none">Error</p>
</body></html>"""


def checks_model(site):
    """Every new check, one step each, as a build writes it - each passes on PAGE."""

    def keyword(name, *ops, params=()):
        return {"name": name, "page": "Checks", "params": list(params), "ops": list(ops)}

    def step(n, name, args=()):
        return {"step": n, "keyword": name, "page": "Checks", "args": list(args), "check": n > 1,
                "ops": [m.op("comment", m.text(f"Step {n}: {name}"))]}

    rows = verify_checks.count_selector({"tag": "table"}, "#results")[0]
    keywords = [
        keyword("Open Checks", m.op("open"), params=["url"]),
        keyword("Verify Save Disabled", m.op("state_should_be", m.loc("SAVE"), m.text("disabled"))),
        keyword("Verify Email Enabled", m.op("state_should_be", m.loc("EMAIL"), m.text("enabled"))),
        keyword("Verify Agree Checked", m.op("state_should_be", m.loc("AGREE"), m.text("checked"))),
        keyword("Verify Later Unchecked", m.op("state_should_be", m.loc("LATER"), m.text("unchecked"))),
        keyword("Verify Error Hidden", m.op("hidden_should_be", m.loc("GONE"))),
        keyword("Verify Status Shown", m.op("shown_should_be", m.loc("STATUS"))),
        keyword("Verify Status Not Pending", m.op("text_should_not_contain", m.loc("STATUS"), m.text("Pending"))),
        keyword("Verify Pending Nowhere", m.op("text_should_not_contain", model_builder.page_scope_selector(), m.var("value")),
                params=["value"]),
        keyword("Verify Three Rows", m.op("count_should_be", m.loc("ROWS"), m.text("=="), m.text("3"))),
        keyword("Verify Some Rows", m.op("count_should_be", m.loc("ROWS"), m.text(">="), m.text("2")),
                m.op("count_should_be", m.loc("ROWS"), m.text("<"), m.text("4"))),
        keyword("Verify Total Range", m.op("number_should_be", m.loc("TOTAL"), m.text(">"), m.text("1,000")),
                m.op("number_should_be", m.loc("TOTAL"), m.text("<="), m.text("1250.50"))),
        keyword("Verify Placeholder", m.op("attribute_should_be", m.loc("EMAIL"), m.text("placeholder"),
                                           m.text("you@example.com"))),
        keyword("Verify Help Link", m.op("attribute_should_contain", m.loc("HELP"), m.text("href"),
                                         m.text("/help"))),
    ]
    steps = [step(n, k["name"], args=["APP_URL"] if n == 1 else ["ABSENT"] if k["params"] else [])
             for n, k in enumerate(keywords, 1)]
    return {
        "model_version": 1, "test_name": "Checks", "test_case": "checks.json",
        "data": {"APP_URL": site, "ABSENT": "Pending"},
        "locators": [{"name": name, "selector": selector, "pages": ["Checks"], "kind": kind}
                     for name, selector, kind in (
                         ("SAVE", "#save", "button"), ("AGREE", "#agree", "checkbox"),
                         ("LATER", "#later", "checkbox"), ("EMAIL", "#email", "textbox"), ("HELP", "#help", "link"),
                         ("STATUS", "#status", "text"), ("TOTAL", "#total", "text"), ("ROWS", rows, "text"),
                         ("GONE", "#gone", "text"))],
        "keywords": keywords,
        "steps": steps}


def failing_model(site, op, locator, *args):
    """The checks' page opened, then one check whose value is wrong on PAGE: it must fail and record both values."""

    model = checks_model(site)
    opened, = model["keywords"][:1]
    check = {"name": "Verify Wrong Value", "page": "Checks", "params": [], "ops": [m.op(op, m.loc(locator), *args)]}
    model["keywords"] = [opened, check]
    model["steps"] = [model["steps"][0], {"step": 2, "keyword": check["name"], "page": "Checks", "args": [],
                                          "check": True, "ops": [m.op("comment", m.text("Step 2: wrong value"))]}]
    return model


# A wrong value for each state check: (op, locator, args, what Robot's message names as found, what Playwright records)
WRONG = (("hidden_should_be", "STATUS", (), "visible", "shown"),
         ("state_should_be", "SAVE", (m.text("enabled"),), "disabled", "disabled"),
         ("shown_should_be", "GONE", (), "hidden", "hidden"))


def recorded_checks(results_file):
    """The checks a Playwright run recorded (the execution report's check entries attached to its tests)."""

    import base64

    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("contentType") == "application/json" and node.get("body"):
                entry = json.loads(base64.b64decode(node["body"]).decode("utf-8"))
                if entry.get("kind") == "check":
                    found.append(entry)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(json.loads(Path(results_file).read_text(encoding="utf-8")))
    return found


def serve_page():
    """PAGE on a loopback server in a temp folder: (folder, server, its address)."""

    from functools import partial
    from http.server import HTTPServer, SimpleHTTPRequestHandler
    import threading
    folder = Path(tempfile.mkdtemp())
    site = folder / "site"
    site.mkdir()
    (site / "index.html").write_text(PAGE, encoding="utf-8")

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return folder, server, f"http://127.0.0.1:{server.server_port}/"


def _live_ready():
    try:
        from test_build_languages import NODE, node_modules
        return bool(NODE and node_modules())
    except Exception:
        return False


@unittest.skipUnless(_live_ready(), "needs node and an installed Playwright Test")
class LiveBrowser(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.folder, cls.server, cls.site = serve_page()
        cls.links = []

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for link in cls.links:
            if link.exists():
                os.rmdir(link) if os.name == "nt" else link.unlink()     # the link only, never what it points to
        shutil.rmtree(cls.folder, ignore_errors=True)

    def publish(self, name, target):
        import framework_publisher
        generated, apps = self.folder / name / "generated", self.folder / name / "Apps"
        (generated / "Checks").mkdir(parents=True)
        (generated / "Checks" / "generated_test.parts.json").write_text(json.dumps(checks_model(self.site)),
                                                                         encoding="utf-8")
        framework_publisher.publish_framework("home", "Home", generated, apps, "generated_test", [target], "Checks")
        return apps

    def run_playwright_test(self, name, target, spec):
        import playwright_runner as runner
        from test_build_languages import node_modules
        project = self.publish(name, target) / "home" / target
        link = project / "node_modules"
        self.links.append(link)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(node_modules())], check=True,
                           capture_output=True)
        else:
            link.symlink_to(node_modules(), target_is_directory=True)
        results = self.folder / f"{name}-results"
        argv, env, cwd = runner.plan(project / "tests" / spec, "live", "headless", None, results)
        done = subprocess.run(argv, cwd=cwd, env={**os.environ, **env, "QE_TIMEOUT_MS": "5000"},
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        parts = self.folder / f"{name}.parts.json"
        parts.write_text(json.dumps(checks_model(self.site)), encoding="utf-8")
        report = runner.read(results / runner.REPORT_FILE, parts, "live", "run.log")
        said = [line for line in done.stdout.splitlines() if "Error" in line or "rror:" in line or "    at " in line]
        self.assertEqual(report["result"], "PASS", chr(10).join(said)[-4000:] + done.stderr[-2000:])
        self.assertEqual([s["status"] for s in report["steps"]], ["PASS"] * len(checks_model(self.site)["steps"]))

    def failing_run(self, name, target, spec, op, locator, args):
        import playwright_runner as runner
        from test_build_languages import node_modules
        model = failing_model(self.site, op, locator, *args)
        folder = self.folder / name
        generated, apps = folder / "generated", folder / "Apps"
        (generated / "Checks").mkdir(parents=True)
        (generated / "Checks" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        import framework_publisher
        framework_publisher.publish_framework("home", "Home", generated, apps, "generated_test", [target], "Checks")
        project = apps / "home" / target
        link = project / "node_modules"
        self.links.append(link)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(node_modules())], check=True,
                           capture_output=True)
        else:
            link.symlink_to(node_modules(), target_is_directory=True)
        results = folder / "results"
        argv, env, cwd = runner.plan(project / "tests" / spec, "live", "headless", None, results)
        done = subprocess.run(argv, cwd=cwd, env={**os.environ, **env, "QE_TIMEOUT_MS": "1500"},
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        parts = folder / "run.parts.json"
        parts.write_text(json.dumps(model), encoding="utf-8")
        return (runner.read(results / runner.REPORT_FILE, parts, "live", "run.log"), done.stdout + done.stderr,
                recorded_checks(results / runner.REPORT_FILE))

    def test_typescript_failing_values_record_expected_and_found(self):
        for index, (op, locator, args, _, found) in enumerate(WRONG):
            with self.subTest(op):
                report, said, checks = self.failing_run(f"tsfail{index}", "playwright-ts", "Checks.spec.ts", op, locator, args)
                self.assertEqual(report["result"], "FAIL", said[-2000:])
                self.assertTrue(checks, "no check was recorded: " + str(report["steps"]))
                self.assertEqual(checks[-1]["status"], "FAIL")
                self.assertIn(found, str(checks[-1]["actual"]))
                self.assertTrue(str(checks[-1]["expected"]).strip())

    def test_javascript(self):
        self.run_playwright_test("js", "playwright-js", "Checks.spec.js")

    def test_typescript(self):
        self.run_playwright_test("ts", "playwright-ts", "Checks.spec.ts")

    def test_python(self):
        if not _module("playwright"):
            self.skipTest("needs Playwright for Python")
        import run_stage
        apps = self.publish("py", "playwright-py")
        out = self.folder / "py" / "build" / "Checks"
        (out / "logs").mkdir(parents=True)
        args = Namespace(framework="home", framework_targets="playwright-py", apps_dir=str(apps), run="live",
                         browser="headless", run_timeout=0, parallel=1, discover=0)
        context = {"args": args, "out": out, "logs": out / "logs", "report": {"stages": {}}}
        with mock.patch.dict(os.environ, {"QE_TIMEOUT_MS": "5000"}):
            run_stage.stage_run(context)
        log = (out / "logs" / "run.log").read_text(encoding="utf-8", errors="replace")
        self.assertEqual(context["report"]["run_result"]["result"], "PASS", log[-3000:])

    @unittest.skipUnless(_module("robot") and _module("Browser"), "needs Robot Framework and its Browser library")
    def test_robot(self):
        model = checks_model(self.site)
        data = model.pop("data")
        suite = self.folder / "robot" / "suite"
        suite.mkdir(parents=True)
        (suite / "Checks.robot").write_text(plugin_robot.suite_text(model, "Checks.json"), encoding="utf-8")
        (suite / "Checks.json").write_text(json.dumps(data), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(self.folder / "robot" / "out"),
                               "--variable", "HEADLESS:True", str(suite / "Checks.robot")],
                              cwd=str(self.folder / "robot"), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])


@unittest.skipUnless(_module("robot") and _module("Browser"), "needs Robot Framework and its Browser library")
class RobotBrowserChecks(unittest.TestCase):
    """The Robot forms of the state checks run in Browser: each passes on a right value and fails on a wrong one,
    the failure saying the value found and the value expected."""

    @classmethod
    def setUpClass(cls):
        cls.folder, cls.server, cls.site = serve_page()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        shutil.rmtree(cls.folder, ignore_errors=True)

    def run_robot(self, name, model):
        data = model.pop("data")
        suite = self.folder / name / "suite"
        suite.mkdir(parents=True)
        (suite / "Checks.robot").write_text(plugin_robot.suite_text(model, "Checks.json"), encoding="utf-8")
        (suite / "Checks.json").write_text(json.dumps(data), encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(suite.parent / "out"),
                               "--variable", "HEADLESS:True", str(suite / "Checks.robot")],
                              cwd=str(suite.parent), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300)
        return done, (suite.parent / "out" / "output.xml").read_text(encoding="utf-8", errors="replace")

    def test_a_right_value_passes(self):
        keywords = [k for k in checks_model(self.site)["keywords"]
                    if k["name"] in ("Open Checks", "Verify Error Hidden", "Verify Status Shown", "Verify Save Disabled")]
        model = {**checks_model(self.site), "keywords": keywords,
                 "steps": [s for s in checks_model(self.site)["steps"] if s["keyword"] in {k["name"] for k in keywords}]}
        done, _ = self.run_robot("right", model)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:])

    def test_robot_failing_values_say_expected_and_found(self):
        for index, (op, locator, args, found, _) in enumerate(WRONG):
            with self.subTest(op):
                done, output = self.run_robot(f"robotfail{index}", failing_model(self.site, op, locator, *args))
                self.assertNotEqual(done.returncode, 0, done.stdout[-2000:])
                # Browser's assertion message holds the value found and the value expected.
                self.assertRegex(output, r"(should (not )?contain|should validate to true|is not)")
                self.assertIn(found, output)


if __name__ == "__main__":
    unittest.main()
