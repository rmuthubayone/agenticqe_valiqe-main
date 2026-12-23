"""
NEW-236: a test id or data attribute value holding a date or a timestamp ("<stable part>-<day>") names one day, so a
built locator matching it exactly finds nothing on a later day. The build matches the stable part in front of the
date instead ([attr^="stable-"]) and picks the newest row by the framework maps' "pick" form - in the primary and the
fallbacks, by every way a recorder or crawler selector becomes a built locator (dated_values.py).

    python -m unittest agent.tests.test_dated_selectors
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import action_map  # noqa: E402
import dated_values  # noqa: E402
import dom_pruner  # noqa: E402
import framework_index  # noqa: E402
import model_builder  # noqa: E402
import qe_common  # noqa: E402
import recording_reader  # noqa: E402

FIRST = " >> nth=0"
LAST = " >> nth=-1"
DATED = ("closing-2026-11-29", "closing-29-11-2026", "closing-2026/11/29", "closing-2026_11_29",
         "closing-2026.11.29", "closing-2026-11-29T10:20:30", "closing-20261129", "closing-1764000000",
         "closing-1764000000000")
NOT_DATED = ("closing-12345678", "order-98765432", "plan-2026", "step-3", "row-12", "closing-20261329",
             "closing-1234567", "closing-9999999999", "closing-19891231")


def entry(kind, selector):
    return {"kind": kind, "selector": selector, "unique": True}


def scan_row(day, column="closing"):
    return {"key": f"{column}{day}", "element": {"tag": "td", "text": column, "selectors": [
        entry("testid", f'[data-testid="ledger-{column}-{day}"]'), entry("css-path", "#t > tbody > tr > td")]}}


def cleaned(rows):
    output, _ = dom_pruner.clean_scan({"elements": rows}, "page.scan.json")
    return output["elements"]


class WhatIsADate(unittest.TestCase):

    def test_every_dated_form_is_a_date(self):
        for value in DATED:
            self.assertTrue(dated_values.holds_date(value), value)

    def test_ordinary_numbers_are_not_dates(self):
        for value in NOT_DATED:
            self.assertFalse(dated_values.holds_date(value), value)


class DatedValuesBecomePrefixMatches(unittest.TestCase):

    def test_primary_and_fallbacks_take_the_stable_part_and_a_pick(self):
        for value in DATED:
            element = {"key": "x", "tag": "td", "selectors": [
                entry("testid", f'[data-testid="{value}"]'),
                entry("data", f'td[data-cell="total-{value[len("closing-"):]}"]'),
                entry("css-path", "#t > tr > td")]}
            primary = model_builder.get_dom_selector(element)
            self.assertEqual(primary, '[data-testid^="closing-"]' + FIRST, value)
            fallbacks = model_builder.fallback_selectors([element], primary)
            self.assertIn('td[data-cell^="total-"]' + FIRST, fallbacks, value)
            for selector in [primary] + fallbacks:
                self.assertFalse(dated_values.holds_dated_attribute(selector), selector)

    def test_a_part_after_the_date_is_kept_as_an_ending(self):
        self.assertEqual(dated_values.undated('[data-row="day-2026_11_19-total"]'),
                         '[data-row^="day-"][data-row$="-total"]' + FIRST)

    def test_non_dates_stay_exact(self):
        for value in NOT_DATED:
            element = {"key": "x", "selectors": [entry("testid", f'[data-testid="{value}"]')]}
            self.assertEqual(model_builder.get_dom_selector(element), f'[data-testid="{value}"]', value)

    def test_an_exact_dated_selector_is_never_ranked(self):
        for kind in ("testid", "data", "anchored", ""):
            self.assertIsNone(qe_common.selector_kind_rank(entry(kind, '[data-testid="closing-2026-11-29"]')), kind)
        self.assertEqual(qe_common.selector_kind_rank(entry("testid", '[data-testid^="closing-"]' + LAST)), 2)

    def test_a_plain_string_selector_is_undated_too(self):
        self.assertEqual(qe_common.get_dom_selector({"selector": '[data-testid="closing-2026-11-29"]'}),
                         '[data-testid^="closing-"]' + FIRST)


class TheNewestRowIsPicked(unittest.TestCase):

    def test_oldest_first_rows_pick_the_last(self):
        elements = cleaned([scan_row(d) for d in ("2026-11-27", "2026-11-28", "2026-11-29")])
        self.assertEqual(model_builder.get_dom_selector(elements[0]), '[data-testid^="ledger-closing-"]' + LAST)

    def test_newest_first_rows_pick_the_first(self):
        elements = cleaned([scan_row(d) for d in ("2026-11-29", "2026-11-28", "2026-11-27")])
        self.assertEqual(model_builder.get_dom_selector(elements[0]), '[data-testid^="ledger-closing-"]' + FIRST)

    def test_a_single_dated_row_still_builds_a_prefix_locator(self):
        elements = cleaned([scan_row("2026-11-29")])
        self.assertEqual(model_builder.get_dom_selector(elements[0]), '[data-testid^="ledger-closing-"]' + FIRST)

    def test_columns_are_ordered_by_their_own_rows(self):
        rows = [scan_row(d, c) for d in ("2026-11-27", "2026-11-29") for c in ("closing", "status")]
        chosen = {model_builder.get_dom_selector(e) for e in cleaned(rows)}
        self.assertEqual(chosen, {'[data-testid^="ledger-closing-"]' + LAST, '[data-testid^="ledger-status-"]' + LAST})

    def test_a_prefix_another_element_shares_without_a_date_is_not_emitted(self):
        total = {"key": "total", "element": {"tag": "td", "selectors": [
            entry("testid", '[data-testid="ledger-closing-total"]')]}}
        elements = cleaned([scan_row("2026-11-28"), scan_row("2026-11-29"), total])
        dated = next(e for e in elements if e["key"] != "total")
        self.assertFalse(any(dated_values.holds_dated_attribute(s["selector"]) for s in dated["selectors"]))
        self.assertNotIn("ledger-closing-", model_builder.get_dom_selector(dated))

    def test_the_crawl_input_is_not_changed(self):
        rows = [scan_row("2026-11-29")]
        before = json.dumps(rows, sort_keys=True)
        cleaned(rows)
        self.assertEqual(json.dumps(rows, sort_keys=True), before)


class ThePickComesFromTheMaps(unittest.TestCase):

    def test_every_ui_map_gives_the_same_first_and_last(self):
        for name in action_map.ui_names():
            pick = action_map.load(name).get("pick") or {}
            self.assertEqual((pick.get("first"), pick.get("last")), (FIRST, LAST), name)
        self.assertEqual(dated_values.pick_form("last"), LAST)

    def test_maps_that_disagree_are_refused(self):
        real = action_map.load

        def load(name):
            amap = real(name)
            return {**amap, "pick": {"first": " >> nth=1"}} if name == "robot" else amap

        with mock.patch.object(action_map, "load", load), self.assertRaises(ValueError):
            action_map.pick("first")


class EveryOtherWayIn(unittest.TestCase):

    def test_a_recorded_journey_step_takes_the_stable_part(self):
        element = recording_reader.without_dated_text({"selectors": [
            entry("testid", '[data-testid="closing-2026-11-29"]'), entry("role", 'role=cell[name="10"]')]})
        self.assertEqual(element["selectors"][0]["selector"], '[data-testid^="closing-"]' + FIRST)

    def test_a_published_prefix_locator_fits_the_recorded_dated_selector(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan = Path(tmp) / "page.scan.json"
            scan.write_text(json.dumps({"elements": [scan_row("2026-11-29")]}), encoding="utf-8")
            selectors = framework_index.element_selectors(scan, "closing2026-11-29")
        pattern = framework_index.locator_pattern('[data-testid^="ledger-closing-"]' + LAST)
        self.assertTrue(any(pattern.match(s) for s in selectors), selectors)

    def test_a_published_stable_part_locator_fits_the_crawls_exact_record_selector(self):
        """NEW-260: a record value (no date) in the crawl's exact selector; the published locator names its stable part."""
        with tempfile.TemporaryDirectory() as tmp:
            scan = Path(tmp) / "page.scan.json"
            scan.write_text(json.dumps({"elements": [{"key": "viewRow", "element": {"tag": "a", "selectors": [
                entry("testid", '[data-testid="acct-X7741-view"]')]}}]}), encoding="utf-8")
            selectors = framework_index.element_selectors(scan, "viewRow")
        fits = framework_index.locator_pattern('[data-testid^="acct-"][data-testid$="-view"]' + " >> nth=2")
        self.assertTrue(any(fits.match(s) for s in selectors), selectors)
        for other in ('[data-testid^="acct-"][data-testid$="-edit"]', '[data-testid^="card-"]', '[data-testid="acct--view"]'):
            self.assertFalse(any(framework_index.locator_pattern(other).match(s) for s in selectors), other)
        index = [{"page": "P", "name": "View Account", "action_type": "CLICK", "arguments": [], "locators": [fits],
                  "templates": [], "tests": []}]
        self.assertEqual([e["name"] for e in framework_index.published_for(selectors, index, "CLICK")], ["View Account"])

    def test_a_healed_dated_selector_compares_with_the_built_one(self):
        self.assertEqual(dated_values.date_free('[data-testid="closing-2026-12-01"]'),
                         dated_values.date_free('[data-testid^="closing-"]' + LAST))


class ABuildLeavesNoDatedLocator(unittest.TestCase):
    """The generate and publish stages of the recorded build, its Read step's element carrying dated test ids."""

    @classmethod
    def setUpClass(cls):
        from test_build_neutral import Build
        cls.tmp = tempfile.TemporaryDirectory()
        cls.build = Build(cls.tmp.name, framework="shop", targets="robot, playwright-ts")
        plan_file = cls.build.out / "step_plan.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        step = next(s for s in plan["steps"] if (s.get("element") or {}).get("key") == "orderTotalText")
        step["element"]["selectors"] = [entry("testid", '[data-testid="order-total-2026-11-29"]'),
                                        entry("data", 'p[data-day="2026-11-29T10:20:30"]'),
                                        entry("class", "main > section > p.total")]
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        cls.build.run()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def built_files(self):
        return [p for root in (self.build.apps, self.build.out) for p in root.rglob("*")
                if p.is_file() and p.suffix in (".json", ".robot", ".resource", ".ts")
                and p.name not in ("step_plan.json", "merged_elements.json")]

    def test_the_locator_file_holds_the_prefix_and_the_pick(self):
        locators = json.loads((self.build.apps / "shop" / "Pages" / "locators" / "ShopCatalogPage.locators.json")
                              .read_text(encoding="utf-8"))
        total = locators["orderTotalText"]
        self.assertEqual(total["primary"], '[data-testid^="order-total-"]' + FIRST)
        self.assertIn("p[data-day]" + FIRST, total["fallbacks"])      # the value is the date alone

    def test_the_robot_suite_and_the_typescript_method_use_it(self):
        suite = (self.build.out / "generated_test.robot").read_text(encoding="utf-8")
        self.assertIn('[data-testid^="order-total-"]' + FIRST, suite)
        method = (self.build.apps / "shop" / "playwright-ts" / "pages" / "methods" / "ShopCatalogPage.ts")
        self.assertIn('this.locate("orderTotalText")', method.read_text(encoding="utf-8"))

    def test_no_built_file_holds_the_date(self):
        for path in self.built_files():
            text = path.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("2026-11-29", text, path)


class PicksFromTheMaps(unittest.TestCase):
    """NEW-239 to NEW-242: Playwright's internal engines, the maps as the one source of a pick, the portal's judgement."""

    def test_an_internal_testid_becomes_the_plain_attribute_form(self):
        self.assertEqual(dated_values.undated('internal:testid=[data-testid="a-2026-11-29"s]'),
                         '[data-testid^="a-"]' + FIRST)
        self.assertEqual(dated_values.undated('internal:role=table >> internal:testid=[data-testid="a-2026-11-29"s]'),
                         'internal:role=table >> [data-testid^="a-"]' + FIRST)
        self.assertEqual(dated_values.undated('internal:testid=[data-testid="save"s]'),
                         'internal:testid=[data-testid="save"s]')      # no date: left alone
        self.assertEqual(dated_values.date_free('internal:testid=[data-testid="a-2026-11-29"s]'),
                         '[data-testid^="a-"]')

    def test_the_picks_are_read_from_the_maps(self):
        import stable_selectors
        import xpath_values
        self.assertEqual(stable_selectors.FIRST, action_map.pick("first"))
        self.assertEqual(model_builder.ITEM_FIRST, " >> visible=true" + action_map.pick("first"))
        self.assertEqual(xpath_values.FIRST_SHOWING, model_builder.ITEM_FIRST)

    def test_a_newest_row_locator_is_not_a_position_selector(self):
        for which in (FIRST, LAST):
            self.assertFalse(qe_common.is_position_selector('[data-testid^="closing-"]' + which))
            self.assertFalse(qe_common.is_position_selector('[data-testid^="closing-"][data-testid$="-x"]' + which))
        # NEW-245: a record value's row is picked by its position as recorded: the same row locator, not a position.
        self.assertFalse(qe_common.is_position_selector('[data-testid^="a-"] >> nth=2'))
        for selector in ("li >> nth=0", "iframe >> nth=4", "div.row >> nth=-1", "tr:nth-of-type(2)", "xpath=//ul/li[2]",
                         '[data-testid^="a-"] li >> nth=0',
                         '[data-testid^="a-"]:nth-child(2)', '[data-testid="a"] >> nth=0'):
            self.assertTrue(qe_common.is_position_selector(selector), selector)

    def test_the_cleaned_scans_fingerprint_follows_the_pick_forms(self):
        before = dom_pruner.pruner_fingerprint()
        with mock.patch.object(dated_values, "pick_form", side_effect=lambda w: {"first": ".first", "last": ".last"}[w]):
            self.assertNotEqual(dom_pruner.pruner_fingerprint(), before)
        self.assertEqual(dom_pruner.pruner_fingerprint(), before)


if __name__ == "__main__":
    unittest.main()
