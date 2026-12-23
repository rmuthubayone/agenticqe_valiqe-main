"""
NEW-245: a test id, data value, accessible name or text holding a record value (the number of the record a run made)
names that one record, so a built locator matching it exactly finds nothing on the next run, when the application
hands out another number. A record value is learned, never a rule on its shape: a value the step itself reads, types
or was given, or the part that differs between two scans of the same control. The build matches the stable part of a
test id or data value instead and picks the row as recorded (dated_values.py, the one rule dates use too); a role,
name or text selector holding a record value is left out; no locator name takes a number.

    python -m unittest agent.tests.test_record_values
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import clash_words  # noqa: E402
import dated_values  # noqa: E402
import model_builder  # noqa: E402
import publish_engine as pe  # noqa: E402
import qe_common  # noqa: E402
import test_model as m  # noqa: E402

FIRST, SECOND = " >> nth=0", " >> nth=1"


def entry(kind, selector):
    return {"kind": kind, "selector": selector, "unique": True}


def record_link(number, key="recordLink", scans=(1,), row=1):
    """A link to a record in a list, shown by its number: its test id, link name and text hold the number."""

    return {"key": key, "tag": "a", "text": number, "accessible_name": number, "scans": list(scans),
            "attributes": {"data-testid": f"record-link-{number}", "href": f"/records/{number}"},
            "css_path": f"#main > table > tbody > tr:nth-of-type({row}) > td > a",
            "selectors": [entry("testid", f'[data-testid="record-link-{number}"]'),
                          entry("role", f'role=link[name="{number}"s]'),
                          entry("role", f"role=link[name=/{number}/i]"),
                          entry("getByText", f'internal:text="{number}"i'),
                          entry("href", f'a[href*="/records/{number}"]'),
                          entry("css-path", f"#main > table > tbody > tr:nth-of-type({row}) > td > a")]}


def type_cell(kind, key, scans=(1,), row=1):
    """The cell of a record's row that shows the record's type: the row's own label."""

    return {"key": key, "tag": "td", "text": kind, "scans": list(scans),
            "css_path": f"#main > table > tbody > tr:nth-of-type({row}) > td:nth-of-type(2)",
            "selectors": [entry("role", f'role=cell[name="{kind}"s]')]}


def labelled_rows(numbers_and_kinds, scans=(1,)):
    """A list's rows in page order, each a record link then its type cell."""

    page = []
    for row, (number, kind) in enumerate(numbers_and_kinds, 1):
        page += [record_link(number, f"recordLink{row}", scans, row), type_cell(kind, f"typeCell{row}", scans, row)]
    return page


def found_row(selector, rows):
    """The row of a list (rows: [(record number, type)], in page order) a built row locator finds on a page:
    the rows the label names (all when it names none), then the position among them."""

    head = selector.split('[data-testid^="')[1].split('"')[0]
    label = selector.split(':text-is("')[1].split('"')[0] if ":text-is(" in selector else None
    matches = [(number, kind) for number, kind in rows
               if f"record-link-{number}".startswith(head) and (label is None or kind == label)]
    return matches[int(selector.rsplit("nth=", 1)[1])]


def pool(elements, urls):
    return {"metadata": {"sources": [{"scan": scan, "url": url} for scan, url in urls.items()]},
            "elements": elements}


def read_step(number, element):
    return {"step": number, "action_type": "READ", "element": element}


def built(steps, elements_data):
    """(each step's primary, its fallbacks, the build notes) as the build makes them."""

    steps, _, notes = dated_values.valueless_steps(steps, elements_data, model_builder.READ_ACTIONS,
                                                   model_builder.templated)
    out = []
    for step in steps:
        primary = model_builder.get_dom_selector(step["element"])
        out.append((primary, model_builder.fallback_selectors([step["element"]], primary)))
    return out, notes


class AReadStepNeverHoldsItsValue(unittest.TestCase):

    def test_the_value_read_in_the_test_id_name_and_text_becomes_the_stable_part_and_a_row(self):
        (primary, fallbacks), = built([read_step(1, record_link("5100000001"))],
                                      pool([record_link("5100000001")], {1: "http://h/records"}))[0]
        self.assertEqual(primary, '[data-testid^="record-link-"]' + FIRST)
        self.assertEqual(fallbacks, [])
        self.assertFalse(qe_common.is_position_selector(primary))

    def test_the_build_report_says_what_was_left_out_never_the_value(self):
        _, notes = built([read_step(4, record_link("5100000001"))], pool([], {}))
        self.assertEqual(len(notes), 1)
        self.assertIn("step 4: its element's locators held a record value", notes[0])
        self.assertIn("4 left out", notes[0])
        self.assertNotIn("5100000001", notes[0])

    def test_a_step_without_its_value_in_a_locator_is_left_alone(self):
        element = {"key": "total", "tag": "p", "text": "Total 12.00",
                   "selectors": [entry("testid", '[data-testid="order-total"]')]}
        steps = [read_step(1, element)]
        (primary, _), = built(steps, pool([element], {}))[0]
        self.assertEqual(primary, '[data-testid="order-total"]')
        self.assertIs(steps[0]["element"], element)

    def test_a_typed_value_is_a_record_value_and_a_data_driven_step_keeps_its_template(self):
        field = {"key": "searchInput", "tag": "input",
                 "selectors": [entry("testid", '[data-testid="search-RX-77"]'), entry("css-path", "form > input")]}
        typed = {"step": 1, "action_type": "INPUT", "data_value": "RX-77", "element": field}
        (primary, _), = built([typed], pool([], {}))[0]
        self.assertEqual(primary, '[data-testid^="search-"]' + FIRST)
        chosen = {"step": 2, "action_type": "CLICK", "data_value": "RX-77", "element": dict(field)}
        steps, _, notes = dated_values.valueless_steps([chosen], pool([], {}), model_builder.READ_ACTIONS,
                                                       model_builder.templated)
        self.assertEqual(steps[0]["element"]["selectors"], field["selectors"], "found from its data: a template")
        self.assertEqual(notes, [])


class EachRowKeepsItsOwnRow(unittest.TestCase):
    """Two rows of one list, each read by a step: the second row stays the second whatever numbers the next run has."""

    def test_two_rows_with_different_numbers_each_keep_their_own_row(self):
        first, second = record_link("5100000001", "recordLink", row=1), record_link("5200000002", "recordLink2", row=2)
        rows, _ = built([read_step(1, first), read_step(2, second)], pool([first, second], {1: "http://h/records"}))
        self.assertEqual([primary for primary, _ in rows],
                         ['[data-testid^="record-link-"]' + FIRST, '[data-testid^="record-link-"]' + SECOND])
        # The next run's page: other numbers, the same rows. Each locator finds the row it found when recorded.
        later = [f"record-link-{number}" for number in ("5300000003", "5400000004")]
        for at, (primary, _) in enumerate(rows):
            head = primary.split('^="')[1].split('"')[0]
            position = int(primary.rsplit("nth=", 1)[1])
            self.assertEqual([v for v in later if v.startswith(head)][position], later[at])
            self.assertNotIn("5100000001", primary)
            self.assertNotIn("5200000002", primary)


class TheRowsOwnLabelPicksIt(unittest.TestCase):
    """A list whose rows show a label of their own (a type): the row is picked by it, so a record the next run lists
    at another place is still the one read."""

    def test_the_row_is_picked_by_its_type_and_holds_when_the_next_run_lists_it_elsewhere(self):
        page = labelled_rows([("5100000001", "Savings"), ("5200000002", "Checking")])
        steps = [read_step(1, page[0]), read_step(2, page[2])]
        rows, notes = built(steps, pool(page, {1: "http://h/records"}))
        self.assertEqual([primary for primary, _ in rows],
                         ['tr:has(:text-is("Savings")):not(:has(tr :text-is("Savings"))) >> [data-testid^="record-link-"]' + FIRST,
                          'tr:has(:text-is("Checking")):not(:has(tr :text-is("Checking"))) >> [data-testid^="record-link-"]' + FIRST])
        self.assertIn("its row picked (by the row's own label, else as recorded)", notes[0])
        # The next run: other numbers, and the records listed the other way round. Each still finds its own.
        later = [("5400000004", "Checking"), ("5300000003", "Savings")]
        self.assertEqual(found_row(rows[0][0], later), ("5300000003", "Savings"))
        self.assertEqual(found_row(rows[1][0], later), ("5400000004", "Checking"))
        for primary, fallbacks in rows:
            self.assertFalse(qe_common.is_position_selector(primary), primary)
            self.assertNotRegex(primary + json.dumps(fallbacks), r"5[12]00000")

    def test_a_label_other_rows_show_too_names_no_row_and_the_position_is_used(self):
        page = labelled_rows([("5100000001", "Savings"), ("5200000002", "Savings")])
        (first, _), (second, _) = built([read_step(1, page[0]), read_step(2, page[2])],
                                        pool(page, {1: "http://h/records"}))[0]
        self.assertEqual([first, second], ['[data-testid^="record-link-"]' + FIRST,
                                           '[data-testid^="record-link-"]' + SECOND])

    def test_a_cell_with_a_number_a_date_or_the_record_is_no_label(self):
        for shown in ("5100000001", "$6,000.00", "2026-11-29", "Plan 7"):
            page = labelled_rows([("5100000001", shown)])
            (primary, _), = built([read_step(1, page[0])], pool(page, {1: "http://h/records"}))[0]
            self.assertEqual(primary, '[data-testid^="record-link-"]' + FIRST, shown)

    def test_the_label_goes_in_front_of_the_last_part_of_a_chain(self):
        page = labelled_rows([("5100000001", "Savings")])
        page[0]["selectors"][0] = entry("testid", 'iframe >> internal:control=enter-frame >> '
                                                  '[data-testid="record-link-5100000001"]')
        element = dated_values.valueless_element(page[0], ["5100000001"], page)
        self.assertEqual(element["selectors"][0]["selector"],
                         'iframe >> internal:control=enter-frame >> tr:has(:text-is("Savings")):not(:has(tr :text-is("Savings"))) >> '
                         '[data-testid^="record-link-"]' + FIRST)

    def test_the_row_form_comes_from_the_framework_maps(self):
        import action_map
        self.assertEqual(action_map.pick("row"), "{row}:has(:text-is({label})):not(:has({row} :text-is({label}))) >> ")


class ANestedRowIsNeverTheOuterRow(unittest.TestCase):
    """NEW-251: a cell holding a nested table: the row's own label comes from its own cells, and the locator finds the
    innermost row holding the label, never the outer row that holds it through the nested table."""

    OUTER = "#main > table > tbody > tr:nth-of-type(1)"
    INNER = OUTER + " > td:nth-of-type(3) > table > tbody > tr:nth-of-type(1)"
    PAGE = ('<div id="main"><table><tbody><tr>'
            '<td><a data-testid="record-link-5100000001">5100000001</a></td><td>Savings</td>'
            '<td><table><tbody><tr><td><a data-testid="record-link-5200000002">5200000002</a></td>'
            '<td>Checking</td></tr></tbody></table></td></tr></tbody></table></div>')

    def elements(self):
        outer, inner = record_link("5100000001", "outerLink"), record_link("5200000002", "innerLink")
        outer["css_path"], inner["css_path"] = self.OUTER + " > td > a", self.INNER + " > td > a"
        inner_type = {"key": "innerType", "tag": "td", "text": "Checking", "scans": [1],
                      "css_path": self.INNER + " > td:nth-of-type(2)", "selectors": []}
        outer_type = {"key": "outerType", "tag": "td", "text": "Savings", "scans": [1],
                      "css_path": self.OUTER + " > td:nth-of-type(2)", "selectors": []}
        return [outer, inner, inner_type, outer_type]          # the nested cells come first in page order

    @staticmethod
    def found(selector, page):
        """The record number a built row locator finds in the page: the innermost row (not one holding another row
        with the label), then the stable part's match at the position."""

        import re
        import xml.etree.ElementTree as ET
        root = ET.fromstring(page)
        label = re.search(r':text-is\("([^"]*)"\)', selector).group(1)
        names = lambda node: any((e.text or "").strip() == label for e in node.iter())
        rows = [r for r in root.iter("tr") if names(r)]
        if ":not(:has(tr :text-is(" in selector:
            rows = [r for r in rows if not any(names(inner) for inner in r.iter("tr") if inner is not r)]
        head = selector.split('[data-testid^="')[1].split('"')[0]
        found = [e.text for r in rows for e in r.iter("a") if e.get("data-testid", "").startswith(head)]
        return found[int(selector.rsplit("nth=", 1)[1])]

    def test_each_row_is_named_by_its_own_cell_and_found_as_that_row(self):
        page = self.elements()
        for at, expected in ((0, "5100000001"), (1, "5200000002")):
            element = dated_values.valueless_element(page[at], [expected], page)
            selector = element["selectors"][0]["selector"]
            self.assertEqual(self.found(selector, self.PAGE), expected, selector)
        inner = dated_values.valueless_element(page[1], ["5200000002"], page)["selectors"][0]["selector"]
        self.assertIn(':text-is("Checking")', inner)       # not the outer row's label

    def test_the_form_without_the_innermost_rule_would_pick_the_outer_row(self):
        old = 'tr:has(:text-is("Checking")) >> [data-testid^="record-link-"] >> nth=0'
        self.assertEqual(self.found(old, self.PAGE), "5100000001")

    def test_a_flat_list_is_still_found_by_its_label(self):
        flat = ('<table><tbody><tr><td><a data-testid="record-link-5100000001">5100000001</a></td><td>Savings</td></tr>'
                '<tr><td><a data-testid="record-link-5200000002">5200000002</a></td><td>Checking</td></tr></tbody></table>')
        page = labelled_rows([("5100000001", "Savings"), ("5200000002", "Checking")])
        selector = dated_values.valueless_element(page[2], ["5200000002"], page)["selectors"][0]["selector"]
        self.assertEqual(self.found(selector, flat), "5200000002")


class DivRowsTakeTheirPositionFromThePage(unittest.TestCase):
    """NEW-252: a list of div rows (no row tag, no label): the row's position is the element's path among its siblings;
    a scan holding only some of the rows is said so in the build report."""

    @staticmethod
    def rows(numbers):
        """The scan's elements: one record link per div row, row r being the r-th child of the list."""
        return [{"key": f"link{n}", "tag": "a", "text": str(510000000 + n), "scans": [1], "attributes": {},
                 "css_path": f"#main > div.rows > div:nth-child({n}) > a",
                 "selectors": [entry("testid", f'[data-testid="record-link-{510000000 + n}"]')]} for n in numbers]

    def built(self, numbers, step_row):
        page = self.rows(numbers)
        element = next(e for e in page if e["key"] == f"link{step_row}")
        value = str(510000000 + step_row)
        steps, _, notes = dated_values.valueless_steps(
            [read_step(1, element)], pool(page, {1: "http://h/records"}), model_builder.READ_ACTIONS,
            model_builder.templated)
        return steps[0]["element"]["selectors"][0]["selector"], [n for n in notes if "position" in n], value

    def test_a_full_scan_confirms_the_position(self):
        selector, unsure, _ = self.built([1, 2, 3], 3)
        self.assertTrue(selector.endswith(" >> nth=2"), selector)
        self.assertEqual(unsure, [])

    def test_a_header_among_the_rows_is_not_counted_in_the_position(self):
        """NEW-261: nth-child counts every sibling, the pick only the matches: a header row the scan shows in front of
        the rows (no record link in it) is taken out of the count, and the position stays confirmed."""
        header = {"key": "heading", "tag": "span", "text": "", "scans": [1], "attributes": {},
                  "css_path": "#main > div.rows > div:nth-child(1) > span", "selectors": []}
        page = [header] + self.rows([2, 3, 4])
        element = next(e for e in page if e["key"] == "link3")
        steps, _, notes = dated_values.valueless_steps(
            [read_step(1, element)], pool(page, {1: "http://h/records"}), model_builder.READ_ACTIONS,
            model_builder.templated)
        selector = steps[0]["element"]["selectors"][0]["selector"]
        self.assertTrue(selector.endswith(" >> nth=1"), selector)        # the 2nd match; the number alone says nth=2
        self.assertEqual([n for n in notes if "position" in n], [])

    def test_rows_with_no_header_are_unchanged_by_the_sibling_rule(self):
        self.assertEqual(dated_values._other_siblings(
            ["#m", "div:nth-child(3)"], 1, {1, 2, 3}, [["#m", "div:nth-child(2)", "a"]]), set())

    def test_a_partial_scan_takes_the_pages_position_and_the_report_says_it_is_unconfirmed(self):
        selector, unsure, _ = self.built([2, 5], 5)       # the scan holds only the 2nd and the 5th row
        self.assertTrue(selector.endswith(" >> nth=4"), selector)    # the scan's count would say nth=1
        self.assertEqual(len(unsure), 1)
        self.assertIn("could not be confirmed", unsure[0])


class ALearnedValueIsNeverADate(unittest.TestCase):
    """A record number with an epoch's shape (10 digits within the years 2000-2100) that the step reads is a record
    value: its row is picked as a record's, never as the newest of dated rows - by the shape rule or before it."""

    NUMBER = "4100000008"   # the seconds of a day in 2099: a date by its shape alone

    def test_the_shape_alone_makes_a_date_the_learned_value_does_not(self):
        self.assertTrue(dated_values.holds_date(self.NUMBER))
        self.assertEqual(dated_values._parts(f"record-link-{self.NUMBER}", [self.NUMBER]), ("record-link-", "", None))

    def test_a_read_epoch_shaped_number_gets_the_record_pick_as_recorded_and_after_the_date_pass(self):
        page = labelled_rows([("5100000001", "Savings"), (self.NUMBER, "Checking")])
        for first_the_date_pass in (False, True):
            element = dated_values.undated_element(page[2]) if first_the_date_pass else page[2]
            if first_the_date_pass:     # the scans and the recording are cleaned before the values are known
                self.assertEqual(element["selectors"][0]["selector"], '[data-testid^="record-link-"]' + FIRST)
            (primary, fallbacks), = built([read_step(1, element)], pool(page, {1: "http://h/records"}))[0]
            self.assertEqual(primary, 'tr:has(:text-is("Checking")):not(:has(tr :text-is("Checking"))) >> [data-testid^="record-link-"]' + FIRST)
            self.assertNotIn(self.NUMBER, primary + json.dumps(fallbacks))

    def test_a_value_with_a_date_and_a_record_keeps_neither_in_its_stable_parts(self):
        self.assertEqual(dated_values.undated('[data-testid="day-2026-11-29-5100000001"]', 0, ["5100000001"]),
                         '[data-testid^="day-"]' + FIRST)
        self.assertEqual(dated_values.undated('[data-testid="day-5100000001-2026-11-29"]', 0, ["5100000001"]),
                         '[data-testid^="day-"]' + FIRST)


class ADateInANameOrTextIsLeftOutToo(unittest.TestCase):
    """One rule for dates and record values: a role's name, a text or an href holding a date names one day, so it is
    left out as a record value is - in the cleaned scans and in every selector the build ranks."""

    def test_a_dated_rows_name_and_text_are_left_out_and_its_test_id_matched_by_the_stable_part(self):
        row = {"key": "closingRow", "tag": "tr", "text": "Closing 2026-11-29",
               "selectors": [entry("testid", '[data-testid="closing-2026-11-29"]'),
                             entry("role", 'role=row[name="Closing 2026-11-29"s]'),
                             entry("role", "role=row[name=/Closing 2026\\-11\\-29/i]"),
                             entry("getByText", 'internal:text="Closing 2026-11-29"i'),
                             entry("href", 'a[href*="/closing/2026-11-29"]')]}
        cleaned = dated_values.undated_element(row)
        self.assertEqual([e["selector"] for e in cleaned["selectors"]], ['[data-testid^="closing-"]' + FIRST])

    def test_the_build_never_ranks_a_name_or_text_holding_a_date(self):
        for selector in ('role=cell[name="2026-11-29"s]', 'text="Due 29/11/2026"', 'a[href*="/day/2026-11-29"]',
                         '[data-testid="closing-2026-11-29"]'):
            self.assertIsNone(qe_common.selector_kind_rank(entry("role", selector)), selector)
            self.assertEqual(qe_common.choose_stable_selector([{"selector": selector},
                                                               entry("css-path", "main > a")]), "main > a", selector)

    def test_names_with_digits_that_are_no_date_stay(self):
        for selector in ('role=button[name="Step 3"s]', 'role=link[name="Plan 2026"s]', '[data-testid="step-3"]',
                         '[data-testid="plan-2026"]', 'role=cell[name="12345678"s]'):
            self.assertFalse(dated_values.holds_value(selector), selector)
            self.assertIsNotNone(qe_common.selector_kind_rank(entry("role", selector)), selector)


class WhatIsARecordValue(unittest.TestCase):

    def test_a_value_that_differs_between_two_scans_of_one_page_is_a_record_value(self):
        one, two = record_link("5100000001", "recordLink", [1]), record_link("5200000002", "recordLink@2", [2])
        urls = {1: "http://h/records/A-1", 2: "http://h/records/B-2"}
        learned = dated_values.varying_values([one, two], urls)
        self.assertEqual(sorted(learned["recordLink"]), ["5100000001"])
        self.assertEqual(sorted(learned["recordLink@2"]), ["5200000002"])
        # A click step (no value of its own) on that control: the learned value is left out all the same.
        click = {"step": 1, "action_type": "CLICK", "element": two}
        (primary, fallbacks), = built([click], pool([one, two], urls))[0]
        self.assertEqual(primary, '[data-testid^="record-link-"]' + FIRST)
        self.assertNotIn("5200000002", json.dumps(fallbacks))

    def test_digits_the_same_in_every_scan_stay_exact(self):
        for value in ("step-3", "plan-2026"):
            one = {"key": "next", "tag": "button", "scans": [1], "css_path": "form > button", "text": "Next",
                   "attributes": {"data-testid": value}, "selectors": [entry("testid", f'[data-testid="{value}"]')]}
            two = dict(one, key="next@2", scans=[2])
            data = pool([one, two], {1: "http://h/a/1", 2: "http://h/a/2"})
            self.assertEqual(dated_values.varying_values(data["elements"], {1: "http://h/a/1", 2: "http://h/a/2"}),
                             {})
            (primary, _), = built([{"step": 1, "action_type": "CLICK", "element": two}], data)[0]
            self.assertEqual(primary, f'[data-testid="{value}"]', value)

    def test_a_control_in_the_same_place_of_another_page_is_another_control(self):
        listed = record_link("5100000001", "refreshLink", [1])
        shown = record_link("5200000002", "refreshLink@2", [2])
        learned = dated_values.varying_values([listed, shown], {1: "http://h/records", 2: "http://h/records/B-2"})
        self.assertEqual(learned, {})

    def test_rows_of_one_scan_are_not_compared(self):
        first, second = record_link("51", "recordLink", [1], 1), record_link("52", "recordLink@1.2", [1], 2)
        self.assertEqual(dated_values.varying_values([first, second], {1: "http://h/records"}), {})

    def test_a_path_position_is_never_taken_for_the_value(self):
        self.assertFalse(dated_values.holds_value("tbody > tr:nth-of-type(6) > td", ["6"]))
        self.assertTrue(dated_values.holds_value("text=\"$6,000\"", ["6"]))


class NamesTakeNoCounter(unittest.TestCase):

    def test_a_pool_key_number_is_no_word_of_the_name(self):
        element = dated_values.valueless_element(record_link("5100000001", "recordLink@12"), ["5100000001"])
        locators = model_builder.Locators()
        name = locators.variable(element, model_builder.get_dom_selector(element))
        self.assertEqual(name, "RECORD_LINK")

    def test_an_older_builds_counter_is_not_handed_on(self):
        def reading(selector, name="RECORD_LINK"):
            return {"locators": [{"name": name, "selector": selector, "pages": ["Form"], "kind": "link"}],
                    "keywords": [{"name": "Read Record", "page": "Form", "params": [],
                                  "ops": [m.op("get_text", m.loc(name))]}],
                    "steps": [{"step": 1, "keyword": "Read Record", "page": "Form", "args": [], "ops": []}]}

        record = {"Form": {"locators": {'role=link[name="5100000001"s]': "RECORD_LINK",
                                        '[data-testid^="record-link-"] >> nth=0': "RECORD_LINK_12"}}}
        library = pe.build_library([("t", reading('[data-testid^="record-link-"] >> nth=0'))], record)
        self.assertEqual(list(library.pages["Form"].locators), ["RECORD_LINK"])
        self.assertTrue(clash_words.counted("RECORD_LINK_12", "RECORD_LINK"))
        self.assertFalse(clash_words.counted("HEADING_H1", "HEADING_H1"))

    def test_a_selector_no_test_publishes_gives_its_name_back(self):
        record = {"Form": {"locators": {'role=link[name="5100000001"s]': "RECORD_LINK"}}}
        released = pe.released([("t", {"locators": [{"name": "RECORD_LINK", "selector": "#new", "pages": ["Form"]}],
                                       "keywords": [], "steps": []})], record)
        self.assertEqual(released["Form"]["locators"], {})


class ABuildLeavesNoRecordValue(unittest.TestCase):
    """The generate and publish stages of the recorded build, its Read step reading a record's number shown in a test
    id, a data value, a link's name and its text, in a row whose type cell is its label: Robot and Playwright
    TypeScript."""

    ROW = 'tr:has(:text-is("Standard")):not(:has(tr :text-is("Standard"))) >> '      # the row by its own label (the maps' "row" form)

    NUMBER = "5100000001"

    @classmethod
    def setUpClass(cls):
        from test_build_neutral import Build
        cls.tmp = tempfile.TemporaryDirectory()
        cls.build = Build(cls.tmp.name, framework="shop", targets="robot, playwright-ts")
        plan_file = cls.build.out / "step_plan.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        step = next(s for s in plan["steps"] if (s.get("element") or {}).get("key") == "orderTotalText")
        number = cls.NUMBER
        step["element"] = {
            "key": "orderNumberLink@12", "tag": "a", "text": number, "accessible_name": number,
            "attributes": {"data-testid": f"order-number-link-{number}", "data-order": number},
            "selectors": [entry("testid", f'[data-testid="order-number-link-{number}"]'),
                          entry("data", f'a[data-order="{number}"]'),
                          entry("role", f'role=link[name="{number}"s]'),
                          entry("role", f"role=link[name=/{number}/i]"),
                          entry("getByText", f'internal:text="{number}"i'),
                          entry("css-path", "main > section > a")],
            "scans": [99], "css_path": "main > table > tbody > tr > td:nth-of-type(1) > a"}
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        merged_file = cls.build.out / "merged_elements.json"
        merged = json.loads(merged_file.read_text(encoding="utf-8"))
        merged["elements"].append({"key": "standardCell", "tag": "td", "text": "Standard", "scans": [99],
                                   "css_path": "main > table > tbody > tr > td:nth-of-type(2)", "selectors": []})
        merged_file.write_text(json.dumps(merged), encoding="utf-8")
        cls.build.run()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def locators(self):
        return json.loads((self.build.apps / "shop" / "Pages" / "locators" / "ShopCatalogPage.locators.json")
                          .read_text(encoding="utf-8"))

    def test_the_locator_file_holds_the_stable_parts_and_the_row(self):
        link = self.locators()["orderNumberLink"]
        self.assertEqual(link["primary"], self.ROW + '[data-testid^="order-number-link-"]' + FIRST)
        self.assertEqual(link["fallbacks"], [self.ROW + "a[data-order]" + FIRST])     # the data value is the number
        self.assertEqual(link["name"], "Order number link")

    def test_the_robot_suite_and_the_typescript_method_use_it(self):
        suite = (self.build.out / "generated_test.robot").read_text(encoding="utf-8")
        self.assertIn(self.ROW + '[data-testid^="order-number-link-"]' + FIRST, suite)
        method = (self.build.apps / "shop" / "playwright-ts" / "pages" / "methods" / "ShopCatalogPage.ts")
        self.assertIn('this.locate("orderNumberLink")', method.read_text(encoding="utf-8"))

    def test_no_built_file_holds_the_value_and_no_locator_name_a_digit(self):
        for path in [p for root in (self.build.apps, self.build.out) for p in root.rglob("*")
                     if p.is_file() and p.suffix in (".json", ".robot", ".resource", ".ts")
                     and p.name not in ("step_plan.json", "merged_elements.json")]:
            self.assertNotIn(self.NUMBER, path.read_text(encoding="utf-8", errors="replace"), path)
        for key, value in self.locators().items():
            if isinstance(value, dict) and "primary" in value:
                self.assertNotRegex(key + value.get("name", ""), r"\d", key)

    def test_the_build_report_says_a_record_value_was_left_out(self):
        self.assertIn("held a record value", self.build.log("generate"))


if __name__ == "__main__":
    unittest.main()
