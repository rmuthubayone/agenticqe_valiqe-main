"""
Unit tests of the Robot generator's own helpers (robot_generator.py): cell escaping, variable and
locator naming (with name clashes), the arguments of a step, role selector twins, the selector
shared by a keyword's steps, value templates, Read variables and keyword names. No browser, no model.

    python -m unittest agent.tests.test_unit_robot_generator -v
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import robot_generator as rg  # noqa: E402


def sel(selector, kind):
    return {"selector": selector, "kind": kind, "unique": True}


class Escaping(unittest.TestCase):
    def test_robot_escape(self):
        self.assertEqual(rg.robot_escape("Save"), "Save")
        self.assertEqual(rg.robot_escape("${x} @{y} &{z} %{w}"), "\\${x} \\@{y} \\&{z} \\%{w}")
        self.assertEqual(rg.robot_escape("#save"), "\\#save")
        self.assertEqual(rg.robot_escape("a  b"), "a \\ b")
        self.assertEqual(rg.robot_escape("a   b"), "a \\ \\ b")
        self.assertEqual(rg.robot_escape("C:\\temp"), "C:\\\\temp")
        self.assertEqual(rg.robot_escape(5), "5")
        self.assertEqual(rg.robot_escape("a # b"), "a # b", "only a leading # starts a comment")

    def test_robot_escape_keeps_newline_tab_empty_and_edge_spaces_in_one_cell(self):
        # TST-13: a newline, return or tab is its Robot escape; an empty text and a cell's edge spaces are kept
        self.assertEqual(rg.robot_escape("a"+chr(10)+"b"+chr(9)+"c"+chr(13)), "a"+chr(92)+"nb"+chr(92)+"tc"+chr(92)+"r")
        self.assertEqual(rg.robot_escape(""), "${EMPTY}")
        self.assertEqual(rg.robot_escape(" a"), "${SPACE}a")
        self.assertEqual(rg.robot_escape("a "), "a${SPACE}")
        self.assertEqual(rg.robot_escape(" "), "${SPACE}")
        self.assertNotIn(chr(10), rg.robot_escape("x"+chr(10)+"y"))

    def test_variable_name_and_key(self):
        self.assertEqual(rg.variable_name("saveDraftLink"), "SAVE_DRAFT_LINK")
        self.assertEqual(rg.variable_name("main_menu-item"), "MAIN_MENU_ITEM")
        self.assertEqual(rg.variable_name(""), "ELEMENT")
        self.assertEqual(rg.variable_name("@@"), "ELEMENT")
        self.assertEqual(rg.robot_key("Bag_Total "), "bagtotal")
        self.assertEqual(rg.robot_key("BAG TOTAL"), rg.robot_key("bag_total"))

    def test_comment_and_path(self):
        self.assertEqual(rg.comment("Click\n   Save"), "    # Click Save")
        self.assertEqual(rg.robot_path("a\\b\\c.robot"), "a/b/c.robot")

    def test_overlay_variable(self):
        self.assertEqual(rg.overlay_variable([]), "@{OVERLAY_CONTROLS}    @{EMPTY}")
        self.assertEqual(rg.overlay_variable(["close", "no  thanks"]),
                         "@{OVERLAY_CONTROLS}    close    no \\ thanks")


class LocatorNames(unittest.TestCase):
    def test_name_from_the_id(self):
        locators = rg.Locators()
        self.assertEqual(locators.variable({"key": "x", "attributes": {"id": "saveBtn"}}, "#saveBtn"), "SAVE_BTN")
        self.assertEqual(locators.variable({"key": "y", "attributes": {"id": "go"}}, "id=go"), "GO")

    def test_name_from_the_key_without_the_value(self):
        locators = rg.Locators()
        self.assertEqual(locators.variable({"key": "currencyInrButton"}, 'role=button[name="INR"s]', value="INR"),
                         "CURRENCY_BUTTON")
        self.assertEqual(locators.variable({"key": "blueButton"}, 'role=button[name="Blue"s]', value="Blue"),
                         "BLUE_BUTTON", "the value is the whole identity: the key is kept")

    def test_one_name_per_selector(self):
        locators = rg.Locators()
        locators.page = "Home"
        first = locators.variable({"key": "saveButton"}, "#a")
        locators.page = "Cart"
        self.assertEqual(locators.variable({"key": "otherKey"}, "#a"), first)
        self.assertEqual(locators.pages_of(first), ["Home", "Cart"])
        self.assertEqual(locators.rows(), [("SAVE_BUTTON", "#a")])

    def test_clashes_get_a_word_then_a_clash_word(self):
        locators = rg.Locators(reserved=["bag_total"])
        self.assertEqual(locators.variable({"key": "bagTotal"}, ".total"), "BAG_TOTAL_ELEMENT")
        self.assertEqual(locators.variable({"key": "saveButton"}, "#a"), "SAVE_BUTTON")
        # RUL-01: a word of what differs (its selector, its name) first; a number only when no word does.
        self.assertEqual(locators.variable({"key": "saveButton"}, "#save-footer"), "SAVE_BUTTON_FOOTER")
        self.assertEqual(locators.variable({"key": "saveButton", "name": "Save draft"}, "#s1"), "SAVE_BUTTON_DRAFT")
        self.assertEqual(locators.numbered, [])
        self.assertEqual(locators.variable({"key": "saveButton"}, "#b"), "SAVE_BUTTON_COPY")
        self.assertEqual(locators.variable({"key": "saveButton"}, "#c"), "SAVE_BUTTON_COPY_ANOTHER")
        self.assertEqual(locators.numbered, [("locator", "SAVE_BUTTON_COPY"), ("locator", "SAVE_BUTTON_COPY_ANOTHER")])

    def test_a_clash_on_another_page_takes_the_pages_word(self):
        locators = rg.Locators()
        locators.page = "Cart"
        self.assertEqual(locators.variable({"key": "saveButton"}, "#a"), "SAVE_BUTTON")
        locators.page = "Billing Details"
        self.assertEqual(locators.variable({"key": "saveButton"}, "#b"), "SAVE_BUTTON_BILLING_DETAILS")

    def test_base_and_fallbacks(self):
        locators = rg.Locators()
        name = locators.variable({"key": "k", "tag": "button"}, "#a", base="MY_BASE", fallbacks=["#b"])
        self.assertEqual(name, "MY_BASE")
        self.assertEqual(locators.fallbacks["#a"], ["#b"])
        self.assertIn("#a", locators.kinds)


class StepArguments(unittest.TestCase):
    def test_plan_then_step_then_value(self):
        plan = {"test_mapping": [{"source_step": 2, "arguments": {"status": "Active"}},
                                 {"source_step": 3, "arguments": {}}]}
        self.assertEqual(rg.step_arguments({"step": 2}, plan), {"status": "Active"})
        self.assertEqual(rg.step_arguments({"step": 3, "arguments": {"a": "b"}}, plan), {"a": "b"})
        self.assertEqual(rg.step_arguments({"step": 4, "expected_value": "OK"}, plan), {"value": "OK"})
        self.assertEqual(rg.step_arguments({"step": 4, "entered_value": "x"}, {}), {"value": "x"})
        self.assertEqual(rg.step_arguments({"step": 5, "action_type": "PRESS", "entered_value": "Enter"}, {}), {})
        self.assertEqual(rg.step_arguments({"step": 6}, {}), {})

    def test_capability_pages_and_arguments(self):
        plan = {"pages": [{"name": "Cart", "components": [{"capabilities": [
            {"name": "Verify Total", "arguments": ["total"]}, {"name": "Click Pay"}]}]}]}
        self.assertEqual(rg.capability_pages(plan), {"verify total": "Cart", "click pay": "Cart"})
        self.assertEqual(rg.capability_arguments(plan), {"verify total": ["total"], "click pay": []})
        self.assertEqual(rg.capability_pages({}), {})

    def test_ensure_action_types(self):
        steps = [{"action": "Click", "description": "Click Save"}, {"action": "x", "action_type": "VERIFY"}]
        rg.ensure_action_types(steps)
        self.assertEqual([s["action_type"] for s in steps], ["CLICK", "VERIFY"])


class ApplicationUrl(unittest.TestCase):
    def test_sources_in_order(self):
        plan = {"steps": [{"step": 1, "action_type": "OPEN", "description": "Open https://example.com/start."}]}
        self.assertEqual(rg.application_url({}, plan, {}), ("https://example.com/start", "Open step 1"))
        self.assertEqual(rg.application_url({"objective": "Shop at (https://example.com/shop)"}, {}, {}),
                         ("https://example.com/shop", "test case objective"))
        scans = {"metadata": {"sources": [{"scan": 3, "url": "https://example.com/a?ref=1#x"}]}}
        self.assertEqual(rg.application_url({}, None, scans), ("https://example.com/a", "recorder scan 3"))
        self.assertEqual(rg.application_url({}, {}, {}), ("", ""))


class RoleSelectors(unittest.TestCase):
    def test_exact_and_contains(self):
        self.assertEqual(rg.exact_role_name('role=link[name="Apps"s]'), ("link", "apps"))
        self.assertEqual(rg.exact_role_name('role=button[name="Say \\"hi\\""s]'), ("button", 'say "hi"'))
        self.assertIsNone(rg.exact_role_name('role=link[name=/Apps/i]'))
        self.assertEqual(rg.contains_role_name("role=link[name=/Apps/i]"), ("link", "apps"))
        self.assertIsNone(rg.contains_role_name("role=link[name=/^Apps$/i]"), "already the whole name")
        self.assertIsNone(rg.contains_role_name("#apps"))
        self.assertEqual(rg.whole_name_twin("role=link[name=/Apps/i]"), "role=link[name=/^Apps$/i]")

    def test_fallbacks_stop_at_role_and_use_the_whole_name_twin(self):
        element = {"selectors": [sel("#apps", "id"), sel('role=link[name="Apps"s]', "role"),
                                 sel('[data-nav="apps"]', "data"), sel("role=link[name=/Apps/i]", "role"),
                                 sel("a.nav", "class"), sel("div > a", "css-path")]}
        self.assertEqual(rg.fallback_selectors([element], "#apps"),
                         ['role=link[name="Apps"s]', '[data-nav="apps"]', "role=link[name=/^Apps$/i]"])

    def test_fallbacks_common_to_every_element(self):
        one = {"selectors": [sel("#a", "id"), sel('[data-x="1"]', "data")]}
        two = {"selectors": [sel("#b", "id"), sel('[data-x="1"]', "data")]}
        self.assertEqual(rg.fallback_selectors([one, two], "#a"), ['[data-x="1"]'])
        self.assertEqual(rg.fallback_selectors([], "#a"), [])


class SharedSelectors(unittest.TestCase):
    def test_usable_selectors(self):
        element = {"selectors": [sel("#a", "id"), {"selector": "#b", "kind": "id", "unique": False}, "plain",
                                 sel(" .c ", "class")]}
        self.assertEqual(rg.usable_selectors(element), {"#a": 0, ".c": 8})

    def test_selector_shared(self):
        same = [{"selector": "#a"}, {"selector": "#a"}]
        self.assertTrue(rg.selector_shared(same))
        by_data = [{"selector": "#a", "selectors": [sel("#a", "id"), sel("[data-k]", "data")]},
                   {"selector": "#b", "selectors": [sel("#b", "id"), sel("[data-k]", "data")]}]
        self.assertTrue(rg.selector_shared(by_data))
        by_place = [{"selector": "#a", "selectors": [sel("#a", "id"), sel("main > h1", "css-path")]},
                    {"selector": "#b", "selectors": [sel("#b", "id"), sel("main > h1", "css-path")]}]
        self.assertFalse(rg.selector_shared(by_place), "a position alone is not the same control")

    def test_shared_selector(self):
        self.assertEqual(rg.shared_selector([{"selector": "#a"}, {"selector": "#a"}]), ("#a", ""))
        common = [{"selectors": [sel("#a", "id"), sel("[data-k]", "data"), sel(".k", "class")]},
                  {"selectors": [sel("#b", "id"), sel(".k", "class"), sel("[data-k]", "data")]}]
        self.assertEqual(rg.shared_selector(common), ("[data-k]", "selector shared by all steps of this keyword"))
        selector, note = rg.shared_selector([{"selector": "#a"}, {"selector": "#b"}])
        self.assertEqual(selector, "#a")
        self.assertIn("without a common selector", note)

    def test_only_visible(self):
        element = {"selectors": [sel("#a", "id"), sel(".save", "class")]}
        self.assertEqual(rg.only_visible(".save", [element]), ".save" + rg.VISIBLE_ONLY)
        self.assertEqual(rg.only_visible("#a", [element]), "#a")
        self.assertEqual(rg.only_visible(".save >> visible=true", [element]), ".save >> visible=true")


class Templates(unittest.TestCase):
    def test_value_template(self):
        steps = [{"expected_value": "INR", "element": {"selector": 'role=button[name="INR"s]'}},
                 {"expected_value": "USD", "element": {"selector": 'role=button[name="USD"s]'}}]
        self.assertEqual(rg.value_template(steps, "${currency}"), 'role=button[name="${currency}"s]')
        self.assertIsNone(rg.value_template(steps, ""))
        steps.append({"expected_value": "EUR", "element": {"selector": "#currency"}})
        self.assertIsNone(rg.value_template(steps, "${currency}"), "a selector without its value")
        mixed = [{"entered_value": "a", "element": {"selector": "[data-v='a']"}},
                 {"entered_value": "b", "element": {"selector": "#x-b"}}]
        self.assertIsNone(rg.value_template(mixed, "${v}"), "two templates")

    def test_data_template(self):
        whole = [{"data_value": "Blue Shirt", "element": {"role": "link", "name": "Blue Shirt"}}]
        self.assertEqual(rg.data_template(whole, "${product}"), 'role=link[name="${product}"s]')
        inside = [{"data_value": "Blue Shirt", "element": {"role": "link", "name": "Brand Blue Shirt sale"}}]
        self.assertEqual(rg.data_template(inside, "${product}"), "role=link[name=/${product_pattern}/i]")
        text = [{"data_value": "12 Main Road", "element": {"text": "12 Main Road", "selector": "div.row"}}]
        self.assertEqual(rg.data_template(text, "${address}"), "text=${address}")
        self.assertIsNone(rg.data_template([{"data_value": "x", "element": {"text": "y", "selector": "#y"}}], "${v}"))

    def test_value_label(self):
        element = {"text": "Order number: X100 \u00b7 Confirmed"}
        self.assertEqual(rg.value_label(element, "Read the Order number"), "Order number")
        self.assertIsNone(rg.value_label(element, "Read the status"))
        self.assertIsNone(rg.value_label({"text": "No label here"}, "Read the label"))

    def test_is_choice_box(self):
        self.assertTrue(rg.is_choice_box({"type": "radio"}))
        self.assertTrue(rg.is_choice_box({"attributes": {"type": "Checkbox"}}))
        self.assertTrue(rg.is_choice_box({"role": "radio"}))
        self.assertFalse(rg.is_choice_box({"role": "button"}))


class ReadAndCalls(unittest.TestCase):
    def test_read_variable(self):
        taken = {rg.robot_key("APP_URL")}
        self.assertEqual(rg.read_variable("Read Product Price", 4, taken), "READ_PRODUCT_PRICE")
        # NEW-140: a second read is told apart by a word of its step; a number only when it has none.
        step = {"description": "Read the product price in the order summary"}
        self.assertEqual(rg.read_variable("Read Product Price", 7, taken, step), "READ_PRODUCT_PRICE_ORDER")
        numbered = []
        self.assertEqual(rg.read_variable("Read Product Price", 9, taken, None, numbered), "READ_PRODUCT_PRICE_COPY")
        self.assertEqual(numbered, [("read variable", "READ_PRODUCT_PRICE_COPY")])
        self.assertEqual(rg.read_variable("Read", 8, taken), "READ_VALUE")
        self.assertIn("readproductpriceorder", taken)

    def test_call_line(self):
        self.assertEqual(rg.call_line("Click Save", []), "    Click Save")
        self.assertEqual(rg.call_line("Read Price", [], assign="READ_PRICE"), "    ${READ_PRICE}=    Read Price")
        self.assertEqual(rg.call_line("Verify Total", ["${t}"], soft=True),
                         f"    {rg.SOFT_CHECK}    Verify Total    ${{t}}")

    def test_step_title(self):
        self.assertEqual(rg.step_title({"step": 5}), "5")
        self.assertEqual(rg.step_title({"step": 7, "label": "7.1", "derived_from": {"expected_result": 5}}),
                         "7.1 (expected result 5)")
        self.assertEqual(rg.step_title({"step": 8, "derived_from": {"step_expected": 3}}),
                         "8 (expected result of step 3)")

    def test_item_first(self):
        lines = [f"    {rg.REVEAL_KEYWORD}    ${{MENU}}    ${{OLD}}", "    Click    ${item}"]
        self.assertEqual(rg.item_first(lines, 1, "    ${item}=    Make"),
                         ["    ${item}=    Make", f"    {rg.REVEAL_KEYWORD}    ${{MENU}}    ${{item}}",
                          "    Click    ${item}"])
        self.assertEqual(rg.item_first(["    Click    ${item}"], 0, ["    a", "    b"]),
                         ["    Click    ${item}", "    a", "    b"])


class KeywordNames(unittest.TestCase):
    def test_test_data_out_of_the_name_unless_it_clashes(self):
        steps = [
            {"step": 1, "capability": "Select Size Large", "action_type": "SELECT", "expected_value": "Large",
             "description": "Select Large"},
            {"step": 2, "capability": "Verify Status Active", "action_type": "VERIFY", "expected_value": "Active",
             "description": "Verify the status is Active"},
            {"step": 3, "capability": "Verify Status", "action_type": "VERIFY", "description": "Verify the status"},
            {"step": 4, "action_type": "CLICK", "description": "Click it"},
        ]
        names = rg.keyword_names(steps, {}, {})
        self.assertEqual(names["Select Size Large"], "Select Size")
        self.assertEqual(names["Verify Status Active"], "Verify Status Active", "the clean name is another's")
        self.assertEqual(names["Verify Status"], "Verify Status")
        self.assertEqual(names["Step 4"], "Step 4")

    def test_clashes_are_per_page(self):
        steps = [
            {"step": 1, "capability": "Verify Status Active", "action_type": "VERIFY", "expected_value": "Active",
             "description": "Verify the status is Active"},
            {"step": 2, "capability": "Verify Status", "action_type": "VERIFY", "description": "Verify the status"},
        ]
        names = rg.keyword_names(steps, {}, {"verify status active": "Cart", "verify status": "Home"})
        self.assertEqual(names["Verify Status Active"], "Verify Status")


if __name__ == "__main__":
    unittest.main()
