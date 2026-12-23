"""Generic fixes from the root-cause handover: route order, the step's own state, exact names, list options."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import locator_agent
import orchestrator


def click(description):
    return {"step": 1, "action": "Click", "action_type": "CLICK", "description": description}


def link(key, text):
    return {"key": key, "tag": "a", "role": "link", "text": text, "accessible_name": text, "href": "/x",
            "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}


class TestExactName(unittest.TestCase):

    def test_the_whole_name_beats_a_name_with_a_little_word_more(self):
        step = click("Click the 'Open Plan' button")
        pool = [link("nav", "Open a Plan"), link("btn", "Open Plan")]
        self.assertEqual(locator_agent.rank_pool(step, pool)[0]["key"], "btn")
        self.assertEqual(locator_agent.closest_by_code(step, pool, None)["key"], "btn")

    def test_no_exact_name_leaves_it_to_the_model(self):
        step = click("Click the 'Open Plan' button")
        pool = [link("a", "Open a Plan"), link("b", "Open new Plan")]
        self.assertFalse(any(locator_agent.names_element_exactly(step, e) for e in pool))


class TestLabelIsNotTheValue(unittest.TestCase):

    def shows(self, key, tag, text):
        return {"key": key, "tag": tag, "role": "", "text": text, "accessible_name": text,
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def test_a_value_check_takes_the_value_not_the_term_naming_a_value(self):
        # "Completed" twice on the page: the status, and the term over the completion date.
        step = {"step": 22, "action": "Verify", "action_type": "VERIFY", "expected_value": "Completed",
                "description": 'Verify the application status is "Completed"'}
        pool = [self.shows("completedDate", "dt", "Completed"), self.shows("status", "span", "Completed")]
        self.assertEqual(locator_agent.closest_by_code(step, pool, None)["key"], "status")

    def test_a_label_alone_is_still_a_candidate(self):
        step = {"step": 22, "action": "Verify", "action_type": "VERIFY", "expected_value": "Completed",
                "description": 'Verify the application status is "Completed"'}
        pool = [self.shows("a", "dt", "Completed"), self.shows("b", "th", "Completed")]
        self.assertIsNone(locator_agent.closest_by_code(step, pool, None))     # the model decides, as before


class TestAValueCheckReadsItsField(unittest.TestCase):
    # The page: the status badge shows "Cancelled"; "Completed" is only the term over a completion date.
    STEP = {"step": 10, "action": "Verify", "action_type": "VERIFY", "expected_value": "Completed",
            "description": 'Verify the application status is "Completed"'}

    def element(self, key, tag, text, **attributes):
        return {"key": key, "tag": tag, "role": "", "text": text, "accessible_name": text, "attributes": attributes,
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def setUp(self):
        self.term = self.element("completed", "dt", "Completed", **{"class": "kv__label"})
        self.badge = self.element("cancelled", "span", "Cancelled", **{"data-testid": "application-status"})
        self.date = self.element("date", "dd", "Nov 18, 2026")
        self.date["nearby_text"] = "Completed"
        locator_agent.PLACE_ELEMENTS[:] = [self.term, self.badge, self.date]

    def tearDown(self):
        locator_agent.PLACE_ELEMENTS[:] = []

    def test_a_term_showing_the_value_is_not_the_field(self):
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, self.term)
        self.assertFalse(accepted, reason)

    def test_the_named_field_is_taken_whatever_it_shows_and_compared_at_run_time(self):
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, self.badge)
        self.assertTrue(accepted, reason)
        self.assertIn("application-status", reason)
        self.assertEqual([e["key"] for e in locator_agent.prefilter_pool(self.STEP, [self.term, self.badge])],
                         ["cancelled"], "the field, never the term: the run then fails on 'Cancelled'")

    def test_an_element_showing_the_value_still_passes(self):
        shown = self.element("status", "span", "Completed")
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, shown)
        self.assertTrue(accepted, reason)

    def test_a_checkbox_named_like_the_field_is_not_where_its_value_is_read(self):
        # "Verify the Gift wrap is Yes": the box's text is its form value ("on"); the page shows "Yes" in a cell.
        step = {"step": 17, "action": "Verify", "action_type": "VERIFY", "expected_value": "Yes",
                "description": 'Verify the Gift wrap is "Yes"'}
        box = self.element("giftWrapBox", "input", "Gift wrap (add a ribbon)",
                           **{"data-testid": "item-holds-order", "type": "checkbox"})
        box.update(type="checkbox", role="checkbox")
        cell = self.element("giftWrapCell", "dd", "No", **{"data-testid": "item-info-gift-wrap"})
        locator_agent.PLACE_ELEMENTS[:] = [box, cell]
        self.assertIsNone(locator_agent.evaluate_named_field(step, box))
        self.assertEqual([e["key"] for e in locator_agent.prefilter_pool(step, [box, cell])], ["giftWrapCell"],
                         "the cell showing the hold, compared with 'Yes' at run time")

    def test_an_id_naming_only_part_of_the_field_is_not_the_field(self):
        other = self.element("count", "span", "3", **{"data-testid": "applications-count"})
        self.assertIsNone(locator_agent.evaluate_named_field(self.STEP, other))


class TestAReadValueNamedByItsTestId(unittest.TestCase):
    # "Your items are open": the number shows masked ("••••0005"); only its test id names it.
    STEP = {"step": 8, "action": "Read", "action_type": "READ",
            "description": 'Read the "item number" in the Your items are open section'}

    @staticmethod
    def element(key, text, testid):
        return {"key": key, "tag": "span", "role": "", "text": text, "accessible_name": text, "nearby_text": "Basic",
                "attributes": {"data-testid": testid}, "section": {"role": "main", "heading": "Your items are open"},
                "selectors": [{"selector": f'[data-testid="{testid}"]', "unique": True}], "scans": [1]}

    def test_a_value_only_element_is_read_by_the_name_its_test_id_gives_it(self):
        number = self.element("statusItem", "••••0005", "status-item-0-number")
        locator_agent.PLACE_ELEMENTS[:] = [number]
        self.addCleanup(lambda: locator_agent.PLACE_ELEMENTS.clear())
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, number)
        self.assertTrue(accepted, reason)
        self.assertEqual(locator_agent.identity_names(number), ["status item number"], "a list position is no word")

    def test_a_worded_element_is_not_named_by_its_test_id(self):
        # "Valid until ..." under the signing code: its test id says signing-code-expires, its words say otherwise.
        step = {"step": 23, "action": "Read", "action_type": "READ",
                "description": 'Read the "Signing code" shown on the screen'}
        expiry = self.element("expires", "Valid until Nov 17, 2026, 5:51 AM PST", "app-wizard-signing-code-expires")
        locator_agent.PLACE_ELEMENTS[:] = [expiry]
        self.addCleanup(lambda: locator_agent.PLACE_ELEMENTS.clear())
        self.assertFalse(locator_agent.evaluate_action_evidence(step, expiry)[0])


class TestAValueReadInANamedSection(unittest.TestCase):
    # The Outcome tab: "Opened items" heading over a table whose item cell is a link (4100000008).
    STEP = {"step": 13, "action": "Read", "action_type": "READ",
            "description": 'Read the "Item" in the Opened items section'}

    @staticmethod
    def element(key, tag, text, testid=None, heading="", near=""):
        return {"key": key, "tag": tag, "role": "", "text": text, "accessible_name": text, "nearby_text": near,
                "attributes": {"data-testid": testid} if testid else {},
                "section": {"role": "main", "heading": heading} if heading else None,
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def setUp(self):
        self.link = self.element("itemLink", "a", "4100000008", "application-item-link-4100000008",
                                 near="Item Type Opening total Rate Expiry Gold Opened items")
        self.heading = self.element("openedItems", "h3", "Opened items", heading="Outcome")
        self.stage = self.element("stage", "span", "Your items are open", "application-stage",
                                  heading="Application APP-2026-000002", near="Existing customer")
        self.empty = self.element("rate", "td", "—", "application-items-table-row-7697530c-rate",
                                  heading="Opened items", near="$6,000.00")
        locator_agent.PLACE_ELEMENTS[:] = [self.link, self.heading, self.stage, self.empty]
        self.addCleanup(lambda: locator_agent.PLACE_ELEMENTS.clear())

    def test_the_item_in_the_section_is_read(self):
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, self.link)
        self.assertTrue(accepted, reason)

    def test_what_names_the_place_itself_is_not_a_value_in_it(self):
        for element in (self.heading, self.stage):
            accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, element)
            self.assertFalse(accepted, element["key"])
            self.assertIn("names the place", reason)

    def test_an_empty_cell_is_not_named_by_its_test_id(self):
        self.assertFalse(locator_agent.evaluate_action_evidence(self.STEP, self.empty)[0])

    def test_a_value_repeating_the_places_words_keeps_them_when_its_surroundings_name_the_place(self):
        step = {"step": 3, "action": "Read", "action_type": "READ",
                "description": 'Read the "status" in the Order section'}
        shipped = self.element("status", "span", "Order shipped", "order-status", heading="Order", near="Status")
        self.assertFalse(locator_agent.names_its_own_place(shipped, locator_agent.read_target(step)[1]))


class TestAValueShownAlikeIsTakenByItsNames(unittest.TestCase):
    # An item page shows "$5,000.00" as its available total, its booked total and a day's closing total.
    STEP = {"step": 13, "action": "Verify", "action_type": "VERIFY", "expected_value": "$5,000.00",
            "description": 'Verify that the closing total in the daily totals is "$5,000.00"'}

    @staticmethod
    def cell(key, testid, section, near=""):
        return {"key": key, "tag": "div", "role": "", "text": "$5,000.00", "accessible_name": "", "nearby_text": near,
                "attributes": {"data-testid": testid}, "section": {"role": "region", "label": section},
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def setUp(self):
        self.available = self.cell("available", "item-total-available-value", "Totals", "Available total")
        self.booked = self.cell("booked", "item-total-booked-value", "Totals", "Booked total")
        self.closing = self.cell("closing", "item-daily-totals-closing-2026-11-19", "Daily totals (end of day)")

    def test_the_one_its_names_carry_the_steps_words_is_taken_by_code(self):
        for pool in ([self.available, self.booked, self.closing], [self.closing, self.available, self.booked]):
            self.assertEqual(locator_agent.closest_by_code(self.STEP, pool, None)["key"], "closing")

    def test_names_that_do_not_tell_them_apart_leave_it_to_the_model(self):
        step = dict(self.STEP, description='Verify that the total is "$5,000.00"')
        self.assertIsNone(locator_agent.closest_by_code(step, [self.available, self.booked], None))


class TestAStepNamingATable(unittest.TestCase):
    # "Click on the item 4100000008 in the items table": the list's link, not the number printed on the
    # item's own page (a description list's row, class "kv__row").
    STEP = {"step": 14, "action": "Click", "action_type": "CLICK", "data_value": "4100000008",
            "description": 'Click on the item "4100000008" in the items table'}

    @staticmethod
    def element(key, tag, role, parent, grandparent_classes, href=""):
        return {"key": key, "tag": tag, "role": role, "text": "4100000008", "accessible_name": "4100000008",
                "href": href, "parent": {"tag": parent, "classes": []},
                "grandparent": {"tag": "div" if parent != "td" else "tr", "classes": grandparent_classes},
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def test_the_link_in_the_table_passes_and_the_number_on_the_item_page_does_not(self):
        link = self.element("link", "a", "link", "td", [], href="/items/1")
        printed = self.element("printed", "span", "", "dd", ["kv__row"])
        self.assertTrue(locator_agent.evaluate_action_evidence(self.STEP, link)[0])
        accepted, reason = locator_agent.evaluate_action_evidence(self.STEP, printed)
        self.assertFalse(accepted)
        self.assertIn("no table", reason)

    def test_a_grid_made_of_divs_is_a_table(self):
        cell = self.element("cell", "a", "link", "div", ["data-grid"], href="/items/1")
        cell["parent"]["role"] = "gridcell"
        self.assertTrue(locator_agent.evaluate_action_evidence(self.STEP, cell)[0])

    def test_without_a_table_in_the_step_or_without_surroundings_nothing_changes(self):
        printed = self.element("printed", "span", "", "dd", ["kv__row"])
        self.assertFalse(locator_agent.outside_named_table(dict(self.STEP, description='Click on the item "4100000008"'), printed))
        bare = {k: v for k, v in printed.items() if k not in ("parent", "grandparent")}
        self.assertFalse(locator_agent.outside_named_table(self.STEP, bare))


class TestAStepNamingASection(unittest.TestCase):
    # An item page and the end-of-day list both show "$15,000.00" and item numbers, in different sections.
    @staticmethod
    def element(key, text, section, tag="td"):
        return {"key": key, "tag": tag, "role": "", "text": text, "accessible_name": text,
                "section": {"role": "region", "label": section}, "parent": {"tag": "td", "classes": []},
                "grandparent": {"tag": "tr", "classes": []},
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def test_a_value_in_the_named_section_is_kept_and_one_in_another_section_is_not(self):
        step = {"step": 11, "action": "Verify", "action_type": "VERIFY", "expected_value": "$15,000.00",
                "description": 'Verify that the charges in the daily totals are "$15,000.00"'}
        daily = self.element("charges", "$15,000.00", "Daily totals (end of day)")
        posting = self.element("amount", "$15,000.00", "Transactions (core postings)")
        self.assertFalse(locator_agent.outside_named_section(step, daily))
        self.assertTrue(locator_agent.outside_named_section(step, posting))
        self.assertFalse(locator_agent.evaluate_action_evidence(step, posting)[0])

    def test_a_click_in_a_named_table(self):
        step = {"step": 14, "action": "Click", "action_type": "CLICK", "data_value": "4100000008",
                "description": 'Click on the item "4100000008" in the items table'}
        link = dict(self.element("link", "4100000008", "Items", tag="a"), role="link", href="/items/1")
        counterparty = self.element("counterparty", "4100000008", "Transactions (core postings)")
        self.assertFalse(locator_agent.outside_named_section(step, link))
        self.assertTrue(locator_agent.outside_named_section(step, counterparty))

    def test_not_judged_a_quoted_value_the_page_structure_or_no_section(self):
        quoted = {"step": 16, "action": "Verify", "action_type": "VERIFY",
                  "expected_value": "Charges are not allowed on this item.",
                  "description": 'Verify "Charges are not allowed on this item." is shown'}
        header = {"step": 2, "action": "Verify", "action_type": "VERIFY", "expected_value": "INR",
                  "description": 'Verify that the currency is "INR" in the header'}
        self.assertEqual(locator_agent.named_place_words(quoted), set())
        self.assertEqual(locator_agent.named_place_words(header), set())
        step = {"step": 11, "action": "Verify", "action_type": "VERIFY", "expected_value": "$15,000.00",
                "description": 'Verify that the charges in the daily totals are "$15,000.00"'}
        bare = {"key": "x", "tag": "td", "text": "$15,000.00"}
        self.assertFalse(locator_agent.outside_named_section(step, bare))


class TestAStepInAPopup(unittest.TestCase):
    # The form's "Save changes" opens a dialog whose own button is also "Save changes".

    @staticmethod
    def button(key, role):
        return {"key": key, "tag": "button", "role": "button", "text": "Save changes", "accessible_name": "Save changes",
                "section": {"role": role, "label": "Edit details"}, "attributes": {"type": "button"},
                "selectors": [{"selector": "#" + key, "unique": True}], "scans": [1]}

    def step(self, place):
        return {"step": 15, "action": "Click", "action_type": "CLICK",
                "description": f'Click on the "Save changes" button in the {place}'}

    def test_the_dialogs_button_not_the_one_behind_it(self):
        pool = [self.button("form", "region"), self.button("dialog", "dialog")]
        self.assertEqual([e["key"] for e in locator_agent.prefilter_pool(self.step("confirmation dialog"), pool)],
                         ["dialog"])

    def test_without_a_popup_in_the_step_both_stay(self):
        pool = [self.button("form", "region"), self.button("dialog", "dialog")]
        self.assertEqual(len(locator_agent.prefilter_pool(self.step("Change settings section"), pool)), 2)

    def test_a_popup_the_page_does_not_mark_as_a_dialog_changes_nothing(self):
        pool = [self.button("form", "region")]
        self.assertEqual(len(locator_agent.prefilter_pool(self.step("confirmation dialog"), pool)), 1)


class TestNumbersMasked(unittest.TestCase):

    def test_an_amount_with_separators_is_one_number(self):
        self.assertEqual(locator_agent.mask_numbers("Send $15,000.00"), locator_agent.mask_numbers("Send $100.00"))
        self.assertEqual(locator_agent.mask_numbers("Order $20,000.00"), locator_agent.mask_numbers("Order $1,000.00"))
        self.assertNotEqual(locator_agent.mask_numbers("Send $100.00"), locator_agent.mask_numbers("Send passcode"))


class TestOtherNumbersAreNotATypo(unittest.TestCase):

    @staticmethod
    def diagnose(phrase, close):
        vocabulary = type("Vocabulary", (), {"close_phrase": lambda self, p: close})()
        return locator_agent.diagnose_quoted_text(phrase, vocabulary, "option")

    def test_another_item_and_total_is_a_page_not_recorded(self):
        found = self.diagnose("Standard Gold ••••0008 — $21,000.00 available",
                              "item gold ••••0001 — $75,000.00 available")
        self.assertEqual(found["fix_in"], locator_agent.FIX_SCAN, found)

    def test_the_same_numbers_with_a_misspelt_word_is_a_typo(self):
        found = self.diagnose("Standard Gld ••••0008", "standard gold ••••0008")
        self.assertEqual(found["fix_in"], locator_agent.FIX_TEST_CASE, found)


class TestListValue(unittest.TestCase):

    def test_options_are_not_the_value_a_list_shows(self):
        step = {"step": 1, "action": "Verify", "action_type": "VERIFY", "expected_value": "Completed",
                "description": "Verify status is Completed"}
        select = {"key": "filter", "tag": "select", "role": "combobox", "text": "All Pending Completed",
                  "selectors": [{"selector": "#f", "unique": True}], "scans": [1]}
        accepted, reason = locator_agent.evaluate_action_evidence(step, select)
        self.assertFalse(accepted, reason)


class TestRouteOrder(unittest.TestCase):

    def test_goes_back(self):
        self.assertTrue(orchestrator.goes_back({"action": "Open", "description": "Open the site"}))
        self.assertTrue(orchestrator.goes_back({"action": "Click", "description": "Click the main menu"}))
        self.assertFalse(orchestrator.goes_back({"action": "Click", "description": "Click Submit"}))


class TestTimelineAfterGoingBack(unittest.TestCase):

    def test_steps_after_a_return_to_the_list_do_not_bound_the_steps_before_it(self):
        # 1 read on the details tab (recorded as state 7), 2 back to the list by the main menu, 3 search there
        # (the list is state 4): the read is not bounded by the list's state 4.
        step = lambda n, action, text: {"step": n, "action": action, "description": text}
        steps = [step(1, "Read", 'Read the "Item" in the Opened items section'),
                 step(2, "Click", 'Click on "Applications" in the main navigation'),
                 step(3, "Enter", 'Enter "APP-1" in the "Search" field')]
        pools = {1: [{"scans": [7]}], 2: [{"scans": [1, 4, 7]}], 3: [{"scans": [4]}]}
        self.assertEqual(locator_agent.timeline_upper_bounds(steps, pools), {3: None, 2: 4, 1: 7})
        steps[1] = step(2, "Click", 'Click on the "Apply" button')          # no going back: bounded as before
        self.assertEqual(locator_agent.timeline_upper_bounds(steps, pools)[1], 4)


class TestOwnState(unittest.TestCase):

    def test_the_route_state_is_used_when_the_element_is_in_it(self):
        element = {"scans": [2, 5, 6]}
        self.assertEqual(locator_agent.assign_scan(element, 4, 6), 6)
        self.assertEqual(locator_agent.assign_scan(element, 4, 3), 5)   # behind the step before: ignored
        self.assertEqual(locator_agent.assign_scan(element, 4), 5)


class TestProven(unittest.TestCase):

    def test_a_passing_runs_element_is_kept_through_a_rebuild(self):
        import json
        import tempfile
        import run_repair
        element = {"key": "a", "tag": "button", "text": "Go", "selectors": [{"selector": "#a", "unique": True}],
                   "scans": [1]}
        other = {"key": "b", "tag": "button", "text": "Go on", "selectors": [{"selector": "#b", "unique": True}],
                 "scans": [1]}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            plan = {"steps": [{"step": 1, "label": "1", "description": "Click Go", "status": "MATCH",
                               "element": element, "scan": 1}]}
            (out / "step_plan.json").write_text(json.dumps(plan), encoding="utf-8")
            (out / "merged_elements.json").write_text(json.dumps({"elements": [element, other]}), encoding="utf-8")
            self.assertEqual(run_repair.record_proven(out), 1)
            plan["steps"][0]["element"] = other               # a later rebuild picks another element
            (out / "step_plan.json").write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(run_repair.apply_proven(out), ["1"])
            kept = json.loads((out / "step_plan.json").read_text(encoding="utf-8"))
            self.assertEqual(kept["steps"][0]["element"]["key"], "a")
            plan["steps"][0]["description"] = "Click Go again"  # the step changed: nothing is kept
            (out / "step_plan.json").write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(run_repair.apply_proven(out), [])


if __name__ == "__main__":
    unittest.main()
