"""
NEW-237 (owner rule: no numbers in names): a locator is named by words - the stable part of its element's test id,
else its label or heading - never by the scan key's counter or its tag name, and a clash is told apart by a word,
never a counter (model_builder.Locators, clash_words.distinct, publish_engine.Page.add_flow).

    python -m unittest agent.tests.test_element_names
"""

import re
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import framework_publisher  # noqa: E402
import model_builder  # noqa: E402
import publish_engine as pe  # noqa: E402
import test_model as m  # noqa: E402


def cell(key, tag, column, day="2026-11-29"):
    return {"key": key, "tag": tag, "selectors": [
        {"selector": f'[data-testid="ledger-daily-balances-{column}-{day}"]', "kind": "testid", "unique": True},
        {"selector": "#t > tbody > tr > td", "kind": "css-path", "unique": True}]}


def named(locators, element):
    return locators.variable(element, model_builder.get_dom_selector(element))


class ElementsAreNamedByWords(unittest.TestCase):

    def test_the_four_row_cells_get_word_names(self):
        locators = model_builder.Locators()
        locators.page = "Ledger"
        names = [named(locators, cell(key, tag, column)) for key, tag, column in (
            ("proved10", "span", "closing"), ("span11", "span", "status"),
            ("strong", "strong", "debits"), ("ledgerDaily", "td", "credits"))]
        self.assertEqual(names, ["DAILY_BALANCES_CLOSING", "DAILY_BALANCES_STATUS", "DAILY_BALANCES_DEBITS",
                                 "DAILY_BALANCES_CREDITS"])
        self.assertEqual([framework_publisher.entry_name(n) for n in names][:2],
                         ["Daily balances closing", "Daily balances status"])
        self.assertFalse([n for n in names if re.search(r"\d", n)], names)

    def test_a_page_whose_name_is_not_in_the_test_id_keeps_every_word(self):
        locators = model_builder.Locators()
        locators.page = "Statements"
        self.assertEqual(named(locators, cell("span11", "span", "status")), "LEDGER_DAILY_BALANCES_STATUS")

    def test_a_tag_only_key_without_a_test_id_takes_the_label_or_heading(self):
        locators = model_builder.Locators()
        labelled = {"key": "span4", "tag": "span", "attributes": {"aria-label": "Closing balance"},
                    "selectors": [{"selector": "#t span", "kind": "css-path", "unique": True}]}
        headed = {"key": "strong", "tag": "strong", "section": {"heading": "Daily balances"},
                  "selectors": [{"selector": "#t strong", "kind": "css-path", "unique": True}]}
        self.assertEqual(named(locators, labelled), "CLOSING_BALANCE")
        self.assertEqual(named(locators, headed), "DAILY_BALANCES")

    def test_a_readable_key_is_kept(self):
        element = {"key": "emailInput", "tag": "input",
                   "selectors": [{"selector": '[data-testid="email"]', "kind": "testid", "unique": True}]}
        self.assertEqual(named(model_builder.Locators(), element), "EMAIL_INPUT")

    def test_a_number_in_the_elements_own_id_is_no_word_of_its_name(self):
        # NEW-291: the id branch follows the key's rule - the id's words without its numbers, else the element's own
        # words; an id without a number is named as before.
        def by_id(element_id, **extra):
            return {"key": "itemLink", "tag": "a", "attributes": {"id": element_id}, **extra,
                    "selectors": [{"selector": f"#{element_id}", "kind": "id", "unique": True}]}

        self.assertEqual(named(model_builder.Locators(), by_id("item-size-option-1-k")), "ITEM_SIZE_OPTION_K")
        self.assertEqual(named(model_builder.Locators(), by_id("panelBasketView-ui-home-l3")),
                         "PANEL_BASKET_VIEW_UI_HOME")
        self.assertEqual(named(model_builder.Locators(), by_id("row7", title="Order summary")), "ORDER_SUMMARY")
        self.assertEqual(named(model_builder.Locators(), by_id("billing-email")), "BILLING_EMAIL")

    def test_a_clash_gets_a_word_never_a_counter(self):
        locators = model_builder.Locators()
        locators.page = "Ledger"
        first = named(locators, cell("span11", "span", "status"))
        other = cell("span12", "span", "status")
        other["selectors"] = [{"selector": '[data-testid="ledger-daily-balances-status-2026-11-29"] >> nth=1',
                               "kind": "testid", "unique": True}]
        second = named(locators, other)
        self.assertNotEqual(first, second)
        self.assertFalse(re.search(r"\d", second), second)

    def test_a_flow_clash_gets_a_word_never_a_counter(self):
        page = pe.Page("Form")
        many = [f"p{i}" for i in range(pe.MAX_FLOW_ARGS)]
        page.add_flow("Fill", many, [{"method": "A", "args": [m.var(p) for p in many]}], "t1")
        name = page.add_flow("Fill", many, [{"method": "A", "args": [m.var(p) for p in many]},
                                            {"method": "A", "args": [m.var(p) for p in many]}], "t2")
        self.assertEqual(name, "Fill Copy")
        self.assertEqual(page.numbered, [("flow", "Fill Copy")])


if __name__ == "__main__":
    unittest.main()
