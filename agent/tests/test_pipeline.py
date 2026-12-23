"""
Offline tests of the generation pipeline (no model calls, no browser,
no generated files): step reading, the evidence check, page checks,
expected results, plan naming rules, diagnosis and the generator's
page-check lines.

    python -m unittest discover -s agent\\tests -p "test_pipeline.py"
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

# Make agent/src importable (works with or without -t top-level dir).
_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import expected_results  # noqa: E402
import local_Agent as plan_agent  # noqa: E402
import locator_agent as locator  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import robot_generator as generator  # noqa: E402
import test_data  # noqa: E402
from qe_common import extract_expected_value, split_place  # noqa: E402


def element(key, tag="button", role="button", text="", name="", **extra):
    return {
        "key": key, "tag": tag, "role": role, "text": text,
        "accessible_name": name or text, "placeholder": "", "title": "",
        "nearby_text": "", "type": "", "href": "", "attributes": {},
        "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
        "scans": [1], "occurrences": [{"scan": 1}], **extra,
    }


def step(action, description, number=1, **extra):
    """A step as the locator reads it (plan arguments empty)."""

    test_case = {"steps": [{"step": number, "action": action, "description": description, **extra}]}
    return locator.build_step_contexts(test_case, {})[0]


SOURCES = [
    {"scan": 1, "page": "Home", "url": "https://shop.example/", "title": "Shop | Home Page"},
    {"scan": 2, "page": "Checkout / Shipping", "url": "https://shop.example/checkout/shipping",
     "title": "Secure Checkout"},
    {"scan": 3, "page": "Login", "url": "https://shop.example/account/login", "title": ""},
]


class StepValues(unittest.TestCase):

    def test_value_after_is_and_quotes(self):
        self.assertEqual(extract_expected_value("Verify that the currency is INR.", "VERIFY", {}), "INR")
        self.assertEqual(extract_expected_value('Verify the total shows "$10.00".', "VERIFY", {}), "$10.00")

    def test_value_without_place_and_kind_word(self):
        self.assertEqual(
            extract_expected_value("Verify that we have INDIA/INR text in the page.", "VERIFY", {}),
            "INDIA/INR",
        )

    def test_state_words_are_not_values(self):
        for description in ("Application is opened.", "Home page gets loaded.", "The menu is open."):
            self.assertEqual(step("Verify", description).get("verify_kind"), "visible", description)

    def test_data_field_is_the_value(self):
        self.assertEqual(step("Enter", "Enter the email", data="a@b.c")["entered_value"], "a@b.c")
        self.assertEqual(step("Select", "Select a size", data="8")["expected_value"], "8")
        verify = step("Verify", "Verify the message is displayed", data="Saved")
        self.assertEqual(verify["expected_value"], "Saved")
        self.assertNotIn("verify_kind", verify)

    def test_place_phrase(self):
        self.assertEqual(
            split_place('Click the "close" button next to "JOIN OUR FAMILY"'),
            ('Click the "close" button', '"JOIN OUR FAMILY"'),
        )

    def test_a_quoted_field_label_is_not_the_typed_value(self):
        for description, value in (
            ('Type 7219 in the "Pin" field', "7219"),
            ('Type Blue Boots in the "Enter Keyword or Item No." field', "Blue Boots"),
            ('Enter "jane@example.com" in the Email field.', "jane@example.com"),
            ('Type "Boots" in the "Search" box', "Boots"),
            ('Enter "10" into "Quantity"', "10"),
        ):
            typed = step("Type", description)
            self.assertEqual(typed["entered_value"], value, description)

        pin = step("Type", 'Type 7219 in the "Pin" field')
        self.assertEqual(locator.target_tokens(pin), {"pin"})
        self.assertEqual(locator.field_labels('Type 7219 in the "Pin" field'), ["Pin"])

    def test_a_key_press_keeps_its_key_beside_a_quoted_field(self):
        self.assertEqual(step("Press", 'Press Enter in the "Search" box')["entered_value"], "Enter")

    def test_a_typing_step_that_describes_its_value_gives_none(self):
        email = 'Type the email in the "Email" field in the dialog'
        self.assertEqual(step("Type", email)["entered_value"], "")
        self.assertEqual(locator.described_value(email, "INPUT"), "the email")
        self.assertEqual(locator.described_value('Type 7219 in the "Pin" field', "INPUT"), "")
        # A value an earlier Read step stored is given.
        self.assertEqual(locator.described_value('Type the order number read in step 2 in the "Search" field',
                                                 "INPUT"), "")

    def test_steps_without_a_value_are_listed_for_the_build_to_stop(self):
        missing = test_data.steps_without_value({"steps": [
            {"step": 1, "action": "Type", "description": 'Type the email in the "Email" field'},
            {"step": 2, "action": "Type", "description": 'Type ||a@b.c|| in the "Email" field'},
            {"step": 3, "action": "Type", "description": 'Type 7219 in the "Pin" field'},
            {"step": 4, "action": "Type", "description": "Type the password", "data": "secret"},
        ]})
        self.assertEqual(missing, [{"step": 1, "described": "the email"}])


class EvidenceCheck(unittest.TestCase):

    def test_click_by_text(self):
        accepted, _ = locator.evaluate_action_evidence(
            step("Click", "Click on Save & Continue."), element("save", "a", "link", "Save & Continue"),
        )
        self.assertTrue(accepted)

    def test_quoted_label_must_be_on_element(self):
        accepted, reason = locator.evaluate_action_evidence(
            step("Click", 'Click the "Sign Up" button.'), element("join", text="Join now"),
        )
        self.assertFalse(accepted)

    def test_a_typing_steps_quoted_field_label_is_on_its_field(self):
        typed = step("Type", 'Type 6006 in the "Gift Card Number" field in the dialog')
        card = element("cardNumber", tag="input", role="textbox", name="Card number")
        gift = element("giftCardNumber", tag="input", role="textbox", name="Gift Card Number")
        accepted, reason = locator.evaluate_action_evidence(typed, card)
        self.assertFalse(accepted)
        self.assertIn("quoted field label 'Gift Card Number'", reason)
        self.assertTrue(locator.evaluate_action_evidence(typed, gift)[0])

    def test_a_quoted_label_only_in_the_id_is_not_the_element(self):
        card = element("frame1:cardNumberInput", tag="input", role="textbox", name="Card number",
                       attributes={"id": "pay-checkout-encryptedCardNumber-17"})
        accepted, reason = locator.evaluate_action_evidence(step("Click", 'Click on "Checkout"'), card)
        self.assertFalse(accepted)
        self.assertIn("only in its id", reason)
        accepted, _ = locator.evaluate_action_evidence(
            step("Click", 'Click on "Checkout"'), element("checkoutButton", text="Checkout"))
        self.assertTrue(accepted)

    def test_neighbour_names_the_element(self):
        close = element("close4", name="Close", nearby_text="JOIN OUR FAMILY!")
        accepted, _ = locator.evaluate_action_evidence(
            step("Click", 'Click the "close" button next to "JOIN OUR FAMILY"'), close,
        )
        self.assertTrue(accepted)

    def test_typing_needs_an_editable_field(self):
        accepted, reason = locator.evaluate_action_evidence(
            step("Enter", 'Enter "boots" in the search button'), element("search", text="Search"),
        )
        self.assertFalse(accepted)
        self.assertIn("editable", reason)

    def test_a_step_names_the_element_by_its_identifier(self):
        # The shipping form's Save & Continue among look-alikes on other pages: value="submit-shipping".
        shipping = element("saveContinueButton", text="Save & Continue",
                           attributes={"class": "btn submit-shipping", "name": "submit", "value": "submit-shipping"})
        accepted, reason = locator.evaluate_action_evidence(step("Click", "Click on submit-shipping"), shipping)
        self.assertTrue(accepted)
        self.assertIn("value", reason)
        other = element("saveContinueButton2", text="Save & Continue", attributes={"value": "submit-payment"})
        self.assertFalse(locator.evaluate_action_evidence(step("Click", "Click on submit-shipping"), other)[0])
        self.assertFalse(locator.evaluate_action_evidence(step("Click", "Click on Submit"), shipping)[0],
                         "a plain word is no identifier: name=\"submit\" is not the step's")
        classed = element("pay", text="Pay", attributes={"class": "btn js-pay-now"})
        self.assertTrue(locator.evaluate_action_evidence(step("Click", "Click on js-pay-now"), classed)[0])

    def test_plain_text_clicked_only_when_the_step_names_it_whole(self):
        # An address suggestion the page built of plain divs (crawler text pass).
        entry = element("_47wCountyRoad", "div", "", "47W County Road 432, Gulliver MI 49840", text_pass=True,
                        attributes={"class": "address-picklist-item"})
        accepted, reason = locator.evaluate_action_evidence(
            step("Click", 'Click on "47W County Road 432, Gulliver MI 49840" in the address suggestions.'), entry)
        self.assertTrue(accepted, reason)
        accepted, reason = locator.evaluate_action_evidence(step("Click", 'Click on "47W County Road 432"'), entry)
        self.assertFalse(accepted)
        self.assertIn("text pass", reason)                                     # part of it: no
        price = element("price", "span", "", "$36.00", text_pass=True)
        self.assertFalse(locator.evaluate_action_evidence(step("Click", "Click on the price"), price)[0])

    def test_merge_suffix_of_a_key_is_no_word(self):
        # scan_merger.py keys same-named elements of scan 7 "...@7": "7" is the scan, not the element's text.
        accepted, _ = locator.evaluate_action_evidence(
            step("Click", "Below size, Click 7"), element("womenLink@7", "a", "link", "Women"),
        )
        self.assertFalse(accepted)
        accepted, _ = locator.evaluate_action_evidence(
            step("Click", "Below size, Click 7"), element("size7Link@9", "a", "link", "7"),
        )
        self.assertTrue(accepted)


class PageChecks(unittest.TestCase):

    def reference(self, action, description, implicit=False):
        return locator.page_reference(step(action, description), implicit)

    def test_named_pages(self):
        for description in (
            "Wait for the Checkout page to load.",
            "Wait until the checkout page is fully loaded.",
            "Verify that the user is navigated to the Checkout page.",
        ):
            kind, words = self.reference("Verify" if description.startswith("Verify") else "Wait", description)
            self.assertEqual((kind, words), ("load", {"checkout"}), description)

    def test_page_properties(self):
        self.assertEqual(self.reference("Verify", 'Verify the page title is "Secure Checkout".'), ("title", set()))
        self.assertEqual(self.reference("Verify", 'Verify that the URL contains "/checkout".'), ("url", set()))

    def test_element_on_a_page_is_not_a_page_check(self):
        self.assertIsNone(self.reference("Verify", "Verify that the login page heading is displayed."))
        self.assertIsNone(self.reference("Verify", 'Verify that the title of the product is "Boots".'))
        self.assertIsNone(self.reference("Verify", "Verify that we have INDIA/INR text in the page."))

    def test_implicit_load_only_for_wait(self):
        self.assertIsNone(self.reference("Wait", "Wait for the dashboard to load."))
        self.assertEqual(self.reference("Wait", "Wait for the dashboard to load.", True), ("load", {"dashboard"}))

    def test_check_from_recorded_page(self):
        checkout = step("Wait", "Wait for the Checkout page to load.")
        check = locator.page_state_check(checkout, ("load", {"checkout"}), SOURCES, None)
        self.assertEqual(check["scan"], 2)
        self.assertEqual(check["page_check"]["title"], "Secure Checkout")

        login = step("Wait", "Wait for the login screen to appear.")
        check = locator.page_state_check(login, ("load", {"login"}), SOURCES, None)
        self.assertEqual(check["page_check"]["url"], "/account/login")

    def test_page_not_recorded(self):
        orders = step("Wait", "Wait for the Order History page to load.")
        self.assertIsNone(locator.page_state_check(orders, ("load", {"order", "history"}), SOURCES, None))

    def test_generated_lines(self):
        self.assertEqual(
            generator.page_state_lines({"kind": "load", "title": "Secure Checkout"}, ""),
            ["    Wait For Load State    load", "    Get Title    contains    Secure Checkout"],
        )
        self.assertEqual(
            generator.page_state_lines({"kind": "url", "value": "/checkout"}, "${url}"),
            ["    Get Url    contains    ${url}"],
        )


class Binding(unittest.TestCase):

    def test_verified_binding_and_fallback(self):
        save = element("save", "a", "link", "Save & Continue")
        other = element("usd", text="USD")
        click = step("Click", "Click on Save & Continue.", element="save")

        found, note = locator.check_binding(click, [save, other], None)
        self.assertIs(found, save)
        self.assertIn("verified", note)

        wrong = step("Click", "Click on Save & Continue.", element="usd")
        found, note = locator.check_binding(wrong, [save, other], None)
        self.assertIsNone(found)
        self.assertIn("searched instead", note)


class ListControls(unittest.TestCase):
    """A page-built dropdown: named by its label, its options are not the control."""

    def setUp(self):
        # NEW-51: locate_steps leaves its element pool in module state; none of it reaches another test.
        self.enterContext(locator.evidence_context())


    def dropdown(self, **extra):
        return element("rewards", "div", "combobox",
                       "$10 (200 points) $10 (200 points) $20 (400 points) $30 (600 points)",
                       accessible_name="", nearby_text="Rewards", attributes={"aria-haspopup": "listbox"}, **extra)

    def price(self, key="priceLink", scans=(1,)):
        return element(key, "a", "link", "₹ 20,400.00", scans=list(scans),
                       occurrences=[{"scan": s} for s in scans])

    def test_a_dropdown_is_named_by_its_label_and_kind(self):
        for description in ("Click on Rewards dropdown", "Click on the Rewards drop down"):
            accepted, reason = locator.evaluate_action_evidence(step("Click", description), self.dropdown())
            self.assertTrue(accepted, reason)
        self.assertFalse(locator.evaluate_action_evidence(step("Click", "Click on Size dropdown"), self.dropdown())[0])

    def test_one_of_its_options_is_not_the_control(self):
        options = step("Click", "Click on $20 (400 points) option")
        accepted, reason = locator.evaluate_action_evidence(options, self.dropdown())
        self.assertFalse(accepted)
        self.assertIn("one option of the list control", reason)

        quoted = step("Click", 'Click on "$20 (400 points)" option', data="$20 (400 points)")   # the quote is the step's data
        self.assertTrue(quoted.get("data_value"))
        self.assertFalse(locator.evaluate_action_evidence(quoted, self.dropdown())[0])
        scanned = element("option20", "li", "option", "$20 (400 points)")
        self.assertTrue(locator.evaluate_action_evidence(quoted, scanned)[0])

        diagnosis = locator.diagnose_closest(options, {}, self.dropdown())
        self.assertEqual(diagnosis["fix_in"], "scan")
        self.assertIn("scan the tab", diagnosis["suggestion"])

    def test_a_data_value_with_numbers_matches_the_element_worded_the_same(self):
        # 'Click on the ||Order $1,000.00|| button': the amount is data that changes; the recorded button
        # says 'Order $20,000.00' - the one, with the value taking its place at run time
        button = element("orderButton", "button", "button", "Order $20,000.00")
        click = step("Click", 'Click on the "Order $1,000.00" button', data="Order $1,000.00")
        accepted, reason = locator.evaluate_action_evidence(click, button)
        self.assertTrue(accepted, reason)
        self.assertEqual(click["data_example"], "Order $20,000.00")
        self.assertEqual(generator.data_template([{**click, "element": button}], "${label}"),
                         'role=button[name="${label}"s]')
        # other wording, or a value with no number: not the element
        other = element("cancelButton", "button", "button", "Cancel $20,000.00")
        self.assertFalse(locator.evaluate_action_evidence(
            step("Click", 'Click on the "Order $1,000.00" button', data="Order $1,000.00"), other)[0])
        plain = step("Click", 'Click on the "Open CD" button', data="Open CD")
        self.assertFalse(locator.evaluate_action_evidence(plain, element("o", "button", "button", "Open CDs"))[0])

    def test_a_select_option_with_other_numbers_is_the_same_control_but_other_words_are_not(self):
        fund = element("fundFromSelect", "select", "combobox", name="Fund from",
                       text="Select an item Gold 0001 - $75,000.00 available")
        for value, accepted in (("Gold 0001 - $75,000.00 available", True),      # as recorded
                                ("Gold 0002 - $10,000.00 available", True),      # the item's digits and total changed
                                ("Standard Basic 0005 - $20,000.00 available", False)):   # another kind of item
            chosen = step("Select", f'Select "{value}" from the "Fund from" dropdown', data=value)
            self.assertEqual(locator.evaluate_action_evidence(chosen, fund)[0], accepted, value)
        # a value to verify stays exact
        total = element("total", "div", "", text="Total $9.00")
        self.assertFalse(locator.evaluate_action_evidence(step("Verify", 'Verify "Total $5.00" is shown',
                                                               data="Total $5.00"), total)[0])

    def test_a_value_is_found_by_its_label_beside_or_below_it(self):
        # label and value cells: the value's nearby text is the label's text (beside it, or below it)
        label = element("customerNumber", "dt", "term", "Customer number", nearby_text="Application reference")
        value = element("customerNumberValue", "dd", "definition", "CUS10000008", nearby_text="Customer number")
        status_label = element("status", "dt", "term", "STATUS", nearby_text="Reference")
        status = element("statusValue", "dd", "definition", "Pending", nearby_text="STATUS")
        pool = [label, value, status_label, status]
        locator.PLACE_ELEMENTS[:] = pool
        try:
            read = step("Read", 'Read the "Customer number"')
            self.assertFalse(locator.evaluate_action_evidence(read, label)[0], "the label is not the value")
            accepted, reason = locator.evaluate_action_evidence(read, value)
            self.assertTrue(accepted, reason)

            # a status that changes: not on the page yet, so the value cell of the label the step names
            verify = step("Verify", "Verify the transaction status is ||Requires Review||", data="Requires Review")
            accepted, reason = locator.evaluate_action_evidence(verify, status)
            self.assertTrue(accepted, reason)
            self.assertFalse(locator.evaluate_action_evidence(verify, status_label)[0])
            self.assertFalse(locator.evaluate_action_evidence(verify, value)[0], "another label's value")

            # the value is on the page, on another element: the exact check stays
            locator.PLACE_ELEMENTS[:] = pool + [element("banner", "div", "", "Requires Review")]
            self.assertFalse(locator.evaluate_action_evidence(verify, status)[0])
        finally:
            locator.PLACE_ELEMENTS[:] = []

    def test_an_unscanned_option_is_built_from_its_list_not_a_look_alike(self):
        # The route bound the step to a price sharing its numbers; the scans record the
        # options only as the dropdown's text: the option is its entry, the dropdown opened first.
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on $20 (400 points)", "element": "priceLink"}]}, {})
        owner = self.dropdown()
        owner["attributes"]["aria-owns"] = "rewardsList"
        result = locator.locate_steps(ScriptedModel("priceLink"), steps, [owner, self.price()])[0]
        self.assertEqual((result["status"], result["selected_key"]), ("MATCH", "rewardsOption"))
        # The list it owns is in no scan (a live run found no such id): inside the dropdown, whose text has the options.
        self.assertEqual(locator.get_dom_selector(result["element"]), '#rewards >> internal:text="$20 (400 points)"s')
        self.assertEqual(result["element"]["selectors"][1]["selector"], '[id="rewardsList"] >> internal:text="$20 (400 points)"s')

        # The scans recorded the owned list: the option is looked for in it.
        owned = element("rewardsListBox", "ul", "listbox", "", attributes={"id": "rewardsList"})
        result = locator.locate_steps(ScriptedModel("priceLink"), steps, [owner, self.price(), owned])[0]
        self.assertEqual(locator.get_dom_selector(result["element"]), '[id="rewardsList"] >> internal:text="$20 (400 points)"s')
        result = locator.locate_steps(ScriptedModel("priceLink"), steps, [owner, self.price()])[0]
        self.assertEqual([(p["key"], p["method"]) for p in result["pre_actions"]], [("rewards", "list-control")])
        self.assertIn("list-control", generator.EVIDENCED_PRE_ACTIONS)      # runs, only while the option is not shown
        self.assertEqual(generator.data_template([{**result, "data_value": "$20 (400 points)"}], "${option}"),
                         '#rewards >> internal:text="${option}"s')

        # Without a list of its own, the option is looked for inside the dropdown.
        result = locator.locate_steps(ScriptedModel("priceLink"), steps, [self.dropdown(), self.price()])[0]
        self.assertEqual(locator.get_dom_selector(result["element"]), '#rewards >> internal:text="$20 (400 points)"s')

        # Scanned with the list open, the option is found.
        option = element("option20", "li", "option", "$20 (400 points)", scans=[2], occurrences=[{"scan": 2}])
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on $20 (400 points) option"}]}, {})
        result = locator.locate_steps(ScriptedModel("option20"), steps, [self.dropdown(), self.price(), option])[0]
        self.assertEqual(result["selected_key"], "option20")

    def test_a_binding_showing_fewer_of_the_steps_words_is_searched_again(self):
        part = element("giftCard", "a", "link", "Gift card")
        whole = element("giftCardBalance", "a", "link", "Gift card balance")
        click = step("Click", "Click on Gift card balance", element="giftCard")
        self.assertTrue(locator.evaluate_action_evidence(click, part)[0])     # alone it would pass
        found, note = locator.check_binding(click, [part, whole], None, [part, whole])
        self.assertIsNone(found)
        self.assertIn("fewer of the step's words than giftCardBalance", note)

    def test_a_binding_showing_all_the_quoted_target_is_kept(self):
        # The review link shows one more of the description's words ("product"), not more of the quoted name.
        name = element("bootLink", "a", "link", "Cowboy VentTEK Western Boot")
        review = element("reviewLink", "a", "link", "5.0", accessible_name=(
            "5.0 out of 5 stars. 1 review for Cowboy VentTEK Western Boot. "
            "This action will take you to the product details page."))
        click = step("Click", 'Click on the product "Cowboy VentTEK Western Boot"', element="bootLink")
        found, note = locator.check_binding(click, [name, review], None, [name, review])
        self.assertEqual(found["key"], "bootLink", note)

    def test_the_route_scan_does_not_drop_the_only_full_match(self):
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Rewards dropdown", "route_scan": 1}]}, {})
        later = self.dropdown(scans=[3], occurrences=[{"scan": 3}])
        other = element("rewardsLink", "a", "link", "Rewards", scans=[1], occurrences=[{"scan": 1}])
        result = locator.locate_steps(ScriptedModel("rewards"), steps, [later, other])[0]
        self.assertEqual(result["selected_key"], "rewards")
        self.assertFalse(any(r["round"] == "timeline" for r in result["rounds"]))


class LayoutPlace(unittest.TestCase):
    """"the Apply button below the Pin field": the neighbour by recorded positions."""

    def elements(self):
        pin = element("pinInput", "input", "textbox", name="Pin", rect={"x": 262, "y": 1657, "width": 524, "height": 52})
        gift = element("giftApply", text="Apply", rect={"x": 262, "y": 1725, "width": 524, "height": 52},
                       nearby_text="Add new gift card")
        points = element("pointsApply", text="Apply", rect={"x": 697, "y": 668, "width": 89, "height": 52},
                         nearby_text="Points Balance: 5,100")
        return pin, gift, points

    def test_the_element_below_its_neighbour(self):
        pin, gift, points = self.elements()
        locator.PLACE_ELEMENTS[:] = [pin, gift, points]
        try:
            below = step("Click", "Click on Apply below the Pin field")
            self.assertEqual([e["key"] for e in locator.prefilter_pool(below, [pin, gift, points])], ["giftApply"])
            self.assertIn("below 'Pin'", locator.evaluate_action_evidence(below, gift)[1])
            above = step("Click", "Click on Apply above the Pin field")
            self.assertEqual(locator.prefilter_pool(above, [pin, gift, points]), [])
            other_scan = {**gift, "scans": [2], "occurrences": [{"scan": 2}]}        # not in a state with the Pin field
            self.assertFalse(locator.evaluate_action_evidence(below, other_scan)[0])
        finally:
            locator.PLACE_ELEMENTS[:] = []


class ForwardStates(unittest.TestCase):
    """The test moves forward: the current state first, a reveal only on the target's own page."""

    def tearDown(self):
        locator.set_scan_pages([])

    def test_a_close_step_closes_what_is_on_screen_now(self):
        sign_in = element("signIn", text="Sign In", scans=[2], occurrences=[{"scan": 2}])     # the test is in state 2
        banner = element("bannerClose", name="Close", scans=[1], occurrences=[{"scan": 1}])
        image = element("imageClose", name="Close this option", scans=[2, 3], occurrences=[{"scan": 2}, {"scan": 3}],
                        parent={"tag": "div", "classes": ["image-btn_overlay"]})
        dialog = element("dialogClose", name="Close", scans=[2], occurrences=[{"scan": 2}],
                         section={"role": "dialog", "label": "Sign In"}, attributes={"data-dismiss": "modal"})
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Sign In"},
            # The route placed it in state 1, behind the test (state 2).
            {"step": 2, "action": "Close", "description": "Close the popup overlay", "element": "bannerClose",
             "route_scan": 1}]}, {})
        results = locator.locate_steps(ScriptedModel("signIn", "dialogClose", "imageClose", "bannerClose"),
                                       steps, [sign_in, banner, image, dialog])
        self.assertEqual(results[1]["selected_key"], "dialogClose")
        self.assertTrue(any("bound element bannerClose" in w and "searched instead" in w for w in results[1].get("warnings", [])))
        current = next(r for r in results[1]["rounds"] if r["round"] == "current state first")
        self.assertEqual(set(current["candidates"]), {"dialogClose", "imageClose"})     # in state 2 itself
        ranked = next(r for r in results[1]["rounds"] if r["round"] == "rank")
        self.assertEqual(ranked["candidates"][0], "dialogClose")       # the popup's close: in a dialog

    def test_a_step_that_leaves_the_page_explains_the_new_one(self):
        locator.set_scan_pages([{"scan": n, "url": url} for n, url in
                                [(1, "https://shop.example/"), (2, "https://shop.example/"),
                                 (3, "https://shop.example/"), (4, "https://shop.example/search")]])
        menu = element("countryMenu", scans=[1, 2, 3], occurrences=[{"scan": n} for n in (1, 2, 3)])
        product = element("bootLink", "a", "link", "Western Boot", scans=[4], occurrences=[{"scan": 4}])
        step_ = step("Click", "Click on the Western Boot")
        # From the home page's state 1 to the search page: Enter (1 step) left the page.
        self.assertEqual(locator.find_reveal_actions(None, step_, product, 4, [menu, product], 1, 1), ([], []))

    SHOP_PAGES = [(1, "https://shop.example/ops/totals"), (2, "https://shop.example/ops/totals"),
                  (3, "https://shop.example/items/a1"), (4, "https://shop.example/checkout"),
                  (5, "https://shop.example/checkout")]

    def test_a_link_back_to_a_page_recorded_only_before_goes_on_from_that_page(self):
        sources = [{"scan": n, "url": url} for n, url in self.SHOP_PAGES]
        item = element("itemLink", "a", "link", "A1", href="/items/a1", scans=[1, 2],
                          occurrences=[{"scan": 1}, {"scan": 2}])
        totals = element("totalsNav", "a", "link", "End-of-day totals", href="/ops/totals",
                           scans=[1, 2, 3], occurrences=[{"scan": n} for n in (1, 2, 3)],
                           section={"role": "navigation", "label": "Main"})
        charges = element("charges", "td", "cell", "$15.00", scans=[3], occurrences=[{"scan": 3}])
        close = element("closeDay", text="Close this day", scans=[1], occurrences=[{"scan": 1}])
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": 'Click on the item "A1"'},
            {"step": 2, "action": "Verify", "description": 'Verify that the charges are "$15.00"'},
            {"step": 3, "action": "Click", "description": 'Click on "End-of-day totals" in the main navigation'},
            {"step": 4, "action": "Click", "description": 'Click on the "Close this day" button'}]}, {})
        model = ScriptedModel("itemLink", "charges", "totalsNav", "closeDay")
        results = locator.locate_steps(model, steps, [item, charges, totals, close], sources)
        self.assertEqual([r.get("scan") for r in results], [1, 3, 3, 1])
        self.assertNotIn("lands_in", results[0], "the item page is recorded after the list: forward, as before")
        self.assertEqual(results[2]["lands_in"], 1, "the totals page, recorded only before: its first state")
        self.assertEqual(results[3]["selected_key"], "closeDay")
        # A control, not a link: where it leads is not known - the button, only in state 1, is behind the test
        control = {**totals, "href": ""}
        before = locator.locate_steps(model, steps, [item, charges, control, close], sources)
        self.assertEqual(before[3]["status"], locator.NO_MATCH)

    def test_a_link_lands_only_on_a_page_recorded_only_before(self):
        locator.set_scan_pages([{"scan": n, "url": url} for n, url in self.SHOP_PAGES])
        link = lambda href: element("navLink", "a", "link", "Go", href=href)
        self.assertEqual(locator.link_landing(link("/ops/totals"), 3), 1, "a link loads the page afresh")
        self.assertEqual(locator.link_landing(link("https://shop.example/ops/totals?x=1"), 4), 1)
        # The page has a state from the click's on (a button enabled there, say): forward, as before
        self.assertIsNone(locator.link_landing(link("/checkout"), 3))
        self.assertIsNone(locator.link_landing(link("/items/a1"), 3), "the page the test is on")
        self.assertIsNone(locator.link_landing(link("/customers"), 3), "a page in no recorded state")
        self.assertIsNone(locator.link_landing(link("#top"), 3))
        self.assertIsNone(locator.link_landing(link(""), 3))
        self.assertIsNone(locator.link_landing(link("/ops/totals"), 9), "the click's page is not known")

    def test_reveal_for_checks_the_clicked_item_locator(self):
        lines = generator.item_first(
            ["    Reveal For    ${MENU}    ${BOOT_LINK}", "    # a note"], 2,
            "    ${item}=    Replace Variables    ${PRODUCT_ITEM}")
        self.assertEqual(lines, ["    ${item}=    Replace Variables    ${PRODUCT_ITEM}",
                                 "    Reveal For    ${MENU}    ${item}", "    # a note"])
        self.assertEqual(generator.item_first([], 0, "    ${item}=    x"), ["    ${item}=    x"])


class FormsAndPlaces(unittest.TestCase):

    def tearDown(self):
        locator.FILLED_FORMS.clear()

    def test_a_closer_candidate_wins_over_the_routes_binding(self):
        gift = element("giftCardNumber", "input", "textbox", name="Gift Card Number")
        card = element("cardNumber", "input", "textbox", name="Card number")
        typed = step("Type", 'Type "4111111111111111" in Card Number field', element="giftCardNumber",
                     data="4111111111111111")
        found, note = locator.check_binding(typed, [gift, card], None, [gift, card])
        self.assertIsNone(found)
        self.assertIn("cardNumber is closer", note)

    def test_a_filled_forms_submit_button_is_enabled(self):
        dialog = {"role": "dialog", "label": "Sign In"}
        password = element("password", "input", "textbox", name="Password", type="password", section=dialog,
                           grandparent={"tag": "div", "classes": ["login"]})
        submit = element("signInSubmit", name="Sign In", type="submit", section=dialog,
                         grandparent={"tag": "div", "classes": ["welcome"]},
                         occurrences=[{"scan": 1, "state": {"disabled": "disabled"}}])
        coupon = element("couponApply", name="Apply", type="submit",
                         grandparent={"tag": "div", "classes": ["coupon-form"]},
                         occurrences=[{"scan": 1, "state": {"disabled": "disabled"}}])
        click = step("Click", 'Click the "Sign In" button in the dialog')
        self.assertFalse(locator.evaluate_action_evidence(click, submit)[0])      # disabled when recorded

        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Type", "description": 'Type "secret" in the Password field', "data": "secret"},
            {"step": 2, "action": "Click", "description": 'Click the "Sign In" button in the dialog'},
            {"step": 3, "action": "Click", "description": "Click on Apply"}]}, {})
        results = locator.locate_steps(ScriptedModel("password", "signInSubmit", "couponApply"), steps,
                                       [password, submit, coupon])
        self.assertEqual(results[1]["selected_key"], "signInSubmit")      # the test typed the password
        self.assertEqual(results[2]["status"], locator.NO_MATCH)          # its form was never filled

    def test_the_steps_place_ranks_first(self):
        footer = element("footerSignIn", "a", "link", "Sign In", section={"role": "navigation", "heading": "My Account"})
        dialog = element("dialogSignIn", name="Sign In", section={"role": "dialog", "label": "Welcome"})
        ranked = locator.rank_pool(step("Click", 'Click the "Sign In" button in the dialog'), [footer, dialog])
        self.assertEqual([e["key"] for e in ranked], ["dialogSignIn", "footerSignIn"])


class ClosestStates(unittest.TestCase):

    def test_a_step_in_no_state_brings_its_pages_closest_states(self):
        import orchestrator
        scans = ["cart/1.scan.json", "pay/4.scan.json", "pay/6.scan.json", "done/1.scan.json"]
        states = [
            {"step": 27, "page": "pay", "scan": "pay/6.scan.json"},
            {"step": 29, "closest": [{"page": "pay", "scan": "pay/6.scan.json"},
                                     {"page": "pay", "scan": "pay/7.scan.json"},     # the Apply enabled
                                     {"page": "email", "scan": "email/1.scan.json"}]},
        ]
        self.assertEqual(orchestrator.add_closest_states(scans, states), ["pay/7.scan.json"])
        self.assertEqual(scans, ["cart/1.scan.json", "pay/4.scan.json", "pay/6.scan.json", "pay/7.scan.json",
                                 "done/1.scan.json"])
        self.assertEqual(orchestrator.add_closest_states(scans, [states[1]]), [])   # no step before it: no page


class PlanNames(unittest.TestCase):

    def fact(self, description, value):
        return {"description": description, "value": value}

    def test_value_removed_from_name(self):
        fact = self.fact("Verify that we have INDIA/INR text in the page.", "INDIA/INR")
        self.assertTrue(plan_agent.value_in_name("Verify INDIA/INR Text", fact))
        self.assertEqual(plan_agent.strip_value("Verify INDIA/INR Text", fact), "Verify Text")
        self.assertIsNone(plan_agent.strip_value("Verify INDIA/INR", fact))

    def test_target_word_equal_to_value_stays(self):
        fact = self.fact('Enter "search" in the search box', "search")
        self.assertFalse(plan_agent.value_in_name("Type Search Box", fact))

    def test_copied_name_is_rejected_for_a_check_only(self):
        # Rule 2.6: "Verify X" copied hides what is checked; a click on one control is named by its text
        # (step_name), as Make concrete writes it - a partial build stopped at Plan steps on that.
        def errors(description, action, action_type, capability):
            fact = dict(self.fact(description, ""), action=action, action_type=action_type, operation_value="")
            found = []
            plan_agent.check_names(4, {"capability": capability}, fact, found)
            return [e for e in found if "step text copied" in e]

        self.assertEqual(errors('Click "Sign in"', "Click", "CLICK", "Click Sign In"), [])
        # The name made by code after the model's attempts (name_by_code) is the step text too: accepted.
        click = dict(self.fact('Click "Submit order"', ""), action="Click", action_type="CLICK", operation_value="")
        self.assertEqual(plan_agent.step_name(click), "Click Submit Order")
        self.assertEqual(errors('Click "Submit order"', "Click", "CLICK", "Click Submit Order"), [])
        self.assertEqual(len(errors("Verify Join our family popup", "Verify", "VERIFY",
                                    "Verify Join Our Family Popup")), 1)

    def test_failure_report_names_blocking_step(self):
        failures = [
            (1, ['step 7: capability "Verify INR" contains the test value "INR"']),
            (2, ['step 7: capability "Verify INR" contains the test value "INR"',
                 'step 4: capability "Verify X" is the step text copied, not a reusable keyword name']),
        ]
        report = plan_agent.plan_failure_report(failures, 2)
        by_step = {entry["step"]: entry for entry in report["steps"]}
        self.assertTrue(by_step[7]["blocking"])
        self.assertFalse(by_step[4]["blocking"])
        self.assertEqual(by_step[4]["fix_in"], "pipeline")


class PageAssignment(unittest.TestCase):

    def test_components_from_dialogs_and_sections_not_a_menu_column(self):
        component = plan_agent.element_component
        self.assertEqual(component({"section": {"role": "navigation", "heading": "All Articles"}}), "Navigation")
        self.assertEqual(component({"section": {"role": "dialog", "heading": "Please select your country:"}}),
                         "Please Select Your Country")
        self.assertEqual(component({"section": {"role": "dialog", "label": "Sign In or Join"}}), "Sign In Or Join")
        self.assertEqual(component({"section": {"role": "main", "heading": "Use Your Points"}}), "Use Your Points")
        self.assertEqual(component({"section": {"role": "search"}}), "Search")
        self.assertEqual(component({"section": {"role": "main"}}), "")

    def test_an_unlocated_keyword_goes_to_the_catch_all_page_not_an_earlier_builds(self):
        plan = {
            "pages": [{"name": "old_label_of_an_earlier_crawl", "components": [{"name": "x", "capabilities": [
                {"name": "Type Pin", "action_type": "INPUT"}]}]},
                      {"name": "Application", "components": [{"name": "Application", "capabilities": [
                          {"name": "Click Save", "action_type": "CLICK"}]}]}],
            "test_mapping": [{"source_step": 1, "capability": "Type Pin"},
                             {"source_step": 2, "capability": "Click Save"}],
        }
        step_plan = {"steps": [{"step": 1}, {"step": 2, "page": "Checkout", "element": {}}]}
        warnings = plan_agent.assign_pages(plan, step_plan)
        pages = {p["name"]: [c["name"] for comp in p["components"] for c in comp["capabilities"]]
                 for p in plan["pages"]}
        self.assertEqual(pages, {"Application": ["Type Pin"], "Checkout": ["Click Save"]})
        self.assertTrue(any("put on 'Application'" in w for w in warnings), warnings)


    @staticmethod
    def shown_steps(proven_second=False):
        def heading(key, text):
            return {"key": key, "selectors": [{"selector": "role=heading", "kind": "role", "unique": True},
                                              {"selector": f'role=heading[name="{text}"s]', "kind": "role",
                                               "unique": True}]}
        plan = {"pages": [{"name": "x", "components": [{"name": "x", "capabilities": [
                    {"name": "Verify Shown", "action_type": "VERIFY", "arguments": ["shown"]}]}]}],
                "test_mapping": [{"source_step": 12, "action_type": "VERIFY", "capability": "Verify Shown",
                                  "arguments": {"shown": "Review your order"}},
                                 {"source_step": 15, "action_type": "VERIFY", "capability": "Verify Shown",
                                  "arguments": {"shown": "Code sent"}}]}
        step_plan = {"steps": [
            {"step": 12, "capability": "Verify Shown", "status": "MATCH", "action_type": "VERIFY",
             "page": "Order Review", "expected_value": "Review your order",
             "element": heading("reviewHeading", "Review your order")},
            {"step": 15, "capability": "Verify Shown", "status": "MATCH", "action_type": "VERIFY",
             "page": "Sign In / Passcode", "expected_value": "Code sent", "proven": proven_second,
             "element": heading("codeSent", "Code sent")}]}
        return plan, step_plan

    @staticmethod
    def placed(plan):
        return {c["name"]: p["name"] for p in plan["pages"] for comp in p["components"] for c in comp["capabilities"]}

    def test_two_shown_checks_on_two_pages_get_a_method_each_on_its_own_page(self):
        # NEW-123: one "Verify Shown" held two elements on two pages, kept on the first; each fix broke the other.
        plan, step_plan = self.shown_steps()
        warnings = plan_agent.assign_pages(plan, step_plan)
        self.assertEqual(self.placed(plan), {"Verify Shown": "Order Review", "Verify Shown Code Sent": "Sign In"})
        self.assertEqual([m["capability"] for m in plan["test_mapping"]], ["Verify Shown", "Verify Shown Code Sent"])
        self.assertEqual([s["capability"] for s in step_plan["steps"]], ["Verify Shown", "Verify Shown Code Sent"])
        self.assertFalse(any("kept on the first" in w for w in warnings), warnings)
        self.assertFalse(any(ch.isdigit() for ch in "".join(self.placed(plan))))

    def test_the_step_plan_file_takes_the_new_capability_and_a_proven_step_keeps_its_name(self):
        # With NEW-111's proof: the step a run proved keeps the method's name; the other step gets its own.
        plan, step_plan = self.shown_steps(proven_second=True)
        folder = Path(tempfile.mkdtemp())
        plan_file, step_file = folder / "capability_plan.json", folder / "step_plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        step_file.write_text(json.dumps(step_plan), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            plan_agent.update_pages(plan_file, step_file)
        saved = json.loads(step_file.read_text(encoding="utf-8"))
        self.assertEqual([s["capability"] for s in saved["steps"]], ["Verify Shown Review Your Order", "Verify Shown"])
        self.assertEqual(saved["steps"][0]["page"], "Order Review")             # nothing else of it changes
        placed = self.placed(json.loads(plan_file.read_text(encoding="utf-8")))
        self.assertEqual(placed, {"Verify Shown": "Sign In", "Verify Shown Review Your Order": "Order Review"})

    def test_one_control_used_twice_on_one_page_keeps_one_method(self):
        plan, step_plan = self.shown_steps()
        step_plan["steps"][1].update(page="Order Review", expected_value="Review your order",
                                     element=step_plan["steps"][0]["element"])
        plan_agent.assign_pages(plan, step_plan)
        self.assertEqual(self.placed(plan), {"Verify Shown": "Order Review"})


class PlanDiagnosis(unittest.TestCase):
    """What the capability builder keeps for diagnosis, and what it does not report."""

    def test_echoed_arguments_are_dropped_quietly(self):
        fact = {"description": "Click on Add to Bag", "value": ""}
        warnings = []
        self.assertEqual(plan_agent.resolve_arguments(
            13, "Click Add To Bag", {"Add to Bag Button": "Add to Bag Button"}, None, fact, warnings), {})
        self.assertEqual(warnings, [])                                         # the element's own name
        plan_agent.resolve_arguments(13, "Click Add To Bag", {"size": "8"}, None, fact, warnings)
        self.assertEqual(len(warnings), 1)                                     # a value the step does not have

    def test_raw_answers_saved_with_why_rejected(self):
        answers_file = Path(tempfile.mkdtemp()) / "capability_plan.answers.json"
        answers = [{"steps": [1, 6], "attempt": 1, "response": "{bad"},
                   {"steps": [1, 6], "attempt": 2, "response": "{}"}]
        plan_agent.save_answers(answers_file, answers, [1, 2, 3, 4, 5, 6], [(1, ["model did not return valid JSON"])])
        saved = json.loads(answers_file.read_text(encoding="utf-8"))["answers"]
        self.assertEqual(saved[0]["rejected"], ["model did not return valid JSON"])
        self.assertNotIn("rejected", saved[1])                                 # the accepted one
        self.assertEqual(saved[0]["response"], "{bad")


class PlanBatches(unittest.TestCase):
    """The model maps a long test in batches; a shifted answer is moved by its step_text."""

    TEST = {"steps": [
        {"step": 1, "action": "Open", "description": "Open the application."},
        {"step": 2, "action": "Click", "description": "Click on Change country."},
        {"step": 3, "action": "Verify", "description": 'Verify that the currency is "INR".'},
        {"step": 4, "action": "Select", "description": 'Select "Canada" from the country list.'},
        {"step": 5, "action": "Click", "description": "Click on Save."},
        {"step": 6, "action": "Click", "description": "Click on the search box."},
        {"step": 7, "action": "Click", "description": "Click on Help."},
        {"step": 8, "action": "Click", "description": "Click on Change country."},
    ]}

    def answer(self, *mappings):
        return {"response": json.dumps({"pages": [], "test_mapping": [
            {"source_step": number, "step_text": text, "capability": name, "arguments": {}}
            for number, text, name in mappings]})}

    def test_batches_of_at_most_six_evened_out(self):
        facts = {n: {} for n in range(1, 15)}
        self.assertEqual([len(b) for b in plan_agent.step_batches(facts)], [5, 5, 4])
        self.assertEqual(plan_agent.step_batches({n: {} for n in range(1, 4)}), [[1, 2, 3]])

    def test_shifted_answer_moved_to_its_step(self):
        facts = plan_agent.build_step_facts(self.TEST)
        items = [{"source_step": 3, "step_text": 'Select "Canada" from the country list.'},
                 {"source_step": 4, "step_text": 'Verify that the currency is "INR".'},
                 {"source_step": 5, "step_text": "Click on Save."}]
        warnings = plan_agent.realign_steps(items, facts)
        self.assertEqual([i["source_step"] for i in items], [4, 3, 5])
        self.assertEqual(len(warnings), 2)

    def test_batch_checked_with_the_batches_before(self):
        facts = plan_agent.build_step_facts(self.TEST)
        first, second = plan_agent.step_batches(facts)
        original = plan_agent.call_llm
        try:
            plan_agent.call_llm = lambda *a, **k: self.answer(
                (1, "Open the application.", "Open Application"),
                (2, "Click on Change country.", "Click Change Country"),
                # numbers swapped: moved back by their step_text
                (4, 'Verify that the currency is "INR".', "Verify Currency"),
                (3, 'Select "Canada" from the country list.', "Select Country"))
            plan, _, accepted = plan_agent.ask_for_plan("", facts, 1, first)
            self.assertEqual({m["source_step"]: m["capability"] for m in plan["test_mapping"]},
                             {1: "Open Application", 2: "Click Change Country",
                              3: "Verify Currency", 4: "Select Country"})
            self.assertIn("Click Change Country", plan_agent.build_prompt(
                self.TEST, set(second), [("Click Change Country", "CLICK", "Click on Change country.")]))

            plan_agent.call_llm = lambda *a, **k: self.answer(
                (5, "Click on Save.", "Click Save"),
                (6, "Click on the search box.", "Click Search Box"),
                (7, "Click on Help.", "Click Change Country"),        # reused for another element
                (8, "Click on Change country.", "Click Change Country"))
            with self.assertRaises(plan_agent.PlanRejected) as rejected:
                plan_agent.ask_for_plan("", facts, 1, second, accepted)
            self.assertIn("steps 2 and 7", str(rejected.exception))   # checked against batch 1
        finally:
            plan_agent.call_llm = original

    def rejected(self, facts, batch, *mappings):
        original = plan_agent.call_llm
        try:
            plan_agent.call_llm = lambda *a, **k: self.answer(*mappings)
            plan_agent.ask_for_plan("", facts, 1, batch)
        except plan_agent.PlanRejected as error:
            return (1, error.errors, error.answer)
        finally:
            plan_agent.call_llm = original
        self.fail("the answer was accepted")

    def test_names_by_code_when_only_names_fail(self):
        facts = plan_agent.build_step_facts(self.TEST)
        _, second = plan_agent.step_batches(facts)
        good = [(5, "Click on Save.", "Click Save"), (7, "Click on Help.", "Click Help"),
                (8, "Click on Change country.", "Click Change Country")]
        named = plan_agent.name_by_code(
            [self.rejected(facts, second, (6, "Click on the search box.", "Click Field"), *good)],
            facts, second, {"pages": [], "test_mapping": []})
        self.assertIsNotNone(named)
        plan, warnings, _ = named
        names = {m["source_step"]: m["capability"] for m in plan["test_mapping"]}
        self.assertEqual(names[6], "Click Search")                      # from the step's words ("box": a control kind)
        self.assertEqual(names[5], "Click Save")                        # the model's valid names kept
        self.assertTrue(any("named by code" in w for w in warnings))

        # A step left out is not a naming error: no names by code.
        missing = self.rejected(facts, second, *good)
        self.assertIsNone(plan_agent.name_by_code([missing], facts, second, {"pages": [], "test_mapping": []}))

    def test_names_by_code_when_a_wrong_name_also_clashes_with_another_step(self):
        # The model gave step 6 the keyword of step 8: the name is wrong for step 6 and the two steps now share
        # one keyword. Both errors come from the one wrong name - step 6 is named by code, step 8 keeps its name.
        facts = plan_agent.build_step_facts(self.TEST)
        _, second = plan_agent.step_batches(facts)
        clash = self.rejected(facts, second, (5, "Click on Save.", "Click Save"),
                              (6, "Click on the search box.", "Click Change Country"),
                              (7, "Click on Help.", "Click Help"),
                              (8, "Click on Change country.", "Click Change Country"))
        self.assertTrue(any(plan_agent.SHARED_KEYWORD in e for e in clash[1]), clash[1])
        named = plan_agent.name_by_code([clash], facts, second, {"pages": [], "test_mapping": []})
        self.assertIsNotNone(named)
        names = {m["source_step"]: m["capability"] for m in named[0]["test_mapping"]}
        self.assertEqual((names[6], names[8]), ("Click Search", "Click Change Country"))

        # A clash between two steps both named rightly is not a naming error: no names by code.
        self.assertIsNone(plan_agent.misnamed_steps(
            ['steps 5 and 7 act on different elements (save / help) but share capability "Click Button"']))
        # Nor is a clash beside a misnamed step that is not one of the two.
        self.assertIsNone(plan_agent.misnamed_steps(
            ['step 6: capability "Click Field" does not name what the step acts on (search, box)',
             'steps 5 and 7 act on different elements (save / help) but share capability "Click Button"']))
        self.assertEqual(plan_agent.misnamed_steps(
            ['step 3: capability "Enter Decision Note Field" does not name what the step acts on (password)',
             'steps 3 and 8 act on different elements (password / decision, note) but share capability '
             '"Enter Decision Note Field"']), {3})

    def test_a_name_starts_with_the_steps_own_verb(self):
        facts = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Women"},
            {"step": 2, "action": "Select", "description": 'Select "India" from the country list.'},
            {"step": 3, "action": "Wait", "description": 'Wait for the "Welcome" popup to appear.'},
            {"step": 4, "action": "Tap", "description": "Tap on Save"},
            {"step": 5, "action": "Verify", "description": "Verify that the currency is INR."},
        ]})
        tidy = plan_agent.tidy_capability
        self.assertEqual(tidy("Select Product Women", facts[1]), "Click Product Women")   # a click, not a select
        self.assertEqual(tidy("Save Women", facts[1]), "Save Women")                      # "save" is a click word
        self.assertEqual(tidy("Select Country", facts[2]), "Select Country")
        self.assertEqual(tidy("Verify Welcome Popup", facts[3]), "Wait Welcome Popup")
        self.assertEqual(tidy("Click Save", facts[4]), "Click Save")                      # tap and click: one action
        self.assertEqual(tidy("Women Link", facts[1]), "Women Link")                      # no verb: left as it is
        self.assertEqual(tidy("Check Currency", facts[5]), "Verify Currency")             # as before

    def test_names_from_the_bound_element(self):
        facts = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on the bag and checkout link"},
            {"step": 2, "action": "Click", "description": "Below size, Click 7"},
            {"step": 3, "action": "Click", "description": "Click on Help"},
            {"step": 4, "action": "Verify", "description": "Verify that the currency is INR."},
        ]})
        facts[1]["element_name"] = "view bag & checkout"
        facts[2]["element_name"] = "7"                                   # one word: says less than the step
        facts[3]["element_name"] = "contact us"                          # names something else
        facts[4]["element_name"] = "inr"
        self.assertEqual(plan_agent.element_name(facts[1]), "Click View Bag Checkout")
        self.assertIsNone(plan_agent.element_name(facts[2]))
        self.assertIsNone(plan_agent.element_name(facts[3]))
        self.assertIsNone(plan_agent.element_name(facts[4]))                # a check is named by code as before

    def test_step_names_by_code(self):
        facts = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Type", "description": 'Type "Western Boots" in the Enter Keyword or Item No. field'},
            {"step": 2, "action": "Wait", "description": 'Wait for the "Welcome" popup to appear.'},
            {"step": 3, "action": "Verify", "description": 'Verify that the currency is "INR".'},
            {"step": 4, "action": "Click", "description": "Click on Add to Bag"},
            {"step": 5, "action": "Click", "description": "Click on the size of the boot or shoe in the size and fit list"},
        ]})
        self.assertEqual(plan_agent.step_name(facts[1]), "Type Keyword Or Item No")   # the label as it reads
        self.assertEqual(plan_agent.step_name(facts[4]), "Click Add To Bag")
        self.assertEqual(plan_agent.step_name(facts[5]), "Click Size Boot Shoe Fit")  # over 5 words: plain
        self.assertTrue(plan_agent.step_name(facts[2]).startswith("Wait Welcome"))
        self.assertEqual(plan_agent.step_name(facts[3]), "Verify Currency")

    def test_a_web_address_is_not_what_an_open_keyword_must_name(self):
        fact = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Open", "description": "Open https://shop.example.com/"}]})[1]
        errors = []
        plan_agent.check_names(1, {"capability": "Open URL"}, fact, errors)
        self.assertEqual(errors, [])
        self.assertEqual(plan_agent.step_name(fact), "Open Page")


class ScriptedModel:
    """A stand-in for the model: picks the first preferred key a prompt lists; no reveal is found."""

    def __init__(self, *preferred, reveals=False):
        self.preferred = preferred
        self.reveals = reveals

    def ask(self, prompt, schema=None, tokens=None, purpose=None, steps=None):   # QwenClient.ask's arguments
        if "HIDDEN ELEMENT (appears only after the click)" in prompt and not self.reveals:
            return {"selected_key": locator.NO_MATCH, "reason": "nothing opens it"}
        key = next((k for k in self.preferred if f'"{k}"' in prompt), locator.NO_MATCH)
        return {"selected_key": key, "reason": "scripted"}


class CloseSteps(unittest.TestCase):
    """Close / Dismiss <something>: a Click on that thing's close control."""

    POPUP_X = element("popupClose", text="×", name="", nearby_text="We deliver to your country", scans=[1])
    BANNER_CLOSE = element("bannerClose", text="Close", nearby_text="This site uses cookies banner", scans=[1])
    POPUP = element("deliveryPopup", "div", "dialog", "We deliver to your country", scans=[1])
    SAVE = element("save", text="Save", scans=[1])

    def test_the_action_word_and_its_close_controls(self):
        import test_case_format
        self.assertEqual(test_case_format.infer_action("Close the popup overlay")[1], "CLICK")
        close = step("Close", "Close the delivery popup overlay")
        self.assertTrue(locator.is_close_step(close))
        self.assertFalse(locator.is_close_step(step("Click", "Click on Close")))       # a click on "Close" as before
        self.assertTrue(locator.evaluate_action_evidence(close, self.POPUP_X)[0])      # an x icon
        self.assertTrue(locator.evaluate_action_evidence(close, self.BANNER_CLOSE)[0])
        self.assertFalse(locator.evaluate_action_evidence(close, self.POPUP)[0])       # the popup itself
        self.assertFalse(locator.evaluate_action_evidence(close, self.SAVE)[0])

    def test_the_close_control_of_what_the_step_names_first(self):
        close = step("Close", "Dismiss the cookies banner")
        pool = locator.prefilter_pool(close, [self.POPUP_X, self.BANNER_CLOSE, self.POPUP, self.SAVE])
        self.assertEqual([e["key"] for e in locator.rank_pool(close, pool)], ["bannerClose", "popupClose"])
        with unittest.mock.patch("builtins.print"):
            result = locator.locate_steps(ScriptedModel("bannerClose", "popupClose"), [close],
                                          [self.POPUP_X, self.BANNER_CLOSE, self.POPUP])[0]
        self.assertEqual(result["selected_key"], "bannerClose")


class SamePageStates(unittest.TestCase):
    """Scan numbers are not a flow's order within one page: its states may be recorded in any order."""

    def setUp(self):
        # NEW-51: locate_steps leaves its element pool in module state; none of it reaches another test.
        self.enterContext(locator.evidence_context())


    PAGES = [{"scan": 1, "url": "https://shop.example/"}, {"scan": 2, "url": "https://shop.example/?tab=2"},
             {"scan": 3, "url": "https://shop.example/"}, {"scan": 4, "url": "https://shop.example/cart"}]

    def locate(self, elements, steps, sources, *preferred):
        steps = locator.build_step_contexts({"steps": steps}, {})
        with unittest.mock.patch("builtins.print"):
            return {r["step"]: r for r in locator.locate_steps(ScriptedModel(*preferred), steps, elements, sources)}

    def test_an_earlier_state_of_the_same_page_is_allowed(self):
        # The sign-in panel (scan 1) was recorded before the state the previous step used (scan 3).
        elements = [element("account", "a", "link", "My account", scans=[3], occurrences=[{"scan": 3}]),
                    element("email", "input", "textbox", "", "Email", type="email", placeholder="Email",
                            scans=[1], occurrences=[{"scan": 1}])]
        steps = [{"step": 1, "action": "Click", "description": "Click on My account"},
                 {"step": 2, "action": "Enter", "description": 'Enter "a@b.example" in email field'}]
        results = self.locate(elements, steps, self.PAGES, "account", "email")
        self.assertEqual((results[2]["selected_key"], results[2]["scan"]), ("email", 1))
        self.assertTrue(any("earlier state of the same page" in w for w in results[2]["warnings"]))

        # Without page addresses (or on another page) the timeline holds as before.
        self.assertNotIn("selected_key", self.locate(elements, steps, (), "account", "email")[2])

    def test_the_current_page_before_another_page(self):
        # The field is in a state of this page (scan 1) and on a later page (scan 4): it is used here.
        pages = self.PAGES + [{"scan": 5, "url": "https://shop.example/"}]
        elements = [element("account", "a", "link", "My account", scans=[3], occurrences=[{"scan": 3}]),
                    element("email", "input", "textbox", "", "Email", type="email", placeholder="Email",
                            scans=[1, 4], occurrences=[{"scan": 1}, {"scan": 4}])]
        steps = [{"step": 1, "action": "Click", "description": "Click on My account"},
                 {"step": 2, "action": "Enter", "description": 'Enter "a@b.example" in email field'}]
        self.assertEqual(self.locate(elements, steps, pages, "account", "email")[2]["scan"], 1)

    def test_another_page_still_moves_forward(self):
        elements = [element("checkout", "a", "link", "Checkout", scans=[4], occurrences=[{"scan": 4}]),
                    element("save", "button", "button", "Save", scans=[1], occurrences=[{"scan": 1}])]
        steps = [{"step": 1, "action": "Click", "description": "Click on Checkout"},
                 {"step": 2, "action": "Click", "description": "Click on Save"}]
        result = self.locate(elements, steps, self.PAGES, "checkout", "save")[2]
        self.assertNotIn("selected_key", result)                     # Save is only on the home page, left behind

    def test_states_merged_in_from_before_are_not_changes_on_the_way(self):
        # Merged scans 2 and 3 are states 1 and 2 of the recording whose states 7 and 8 are scans 1 and 4.
        locator.set_scan_pages([{"scan": n, "source": f"pages/home/scans/{state}.pruned.json"}
                                for n, state in ((1, 7), (2, 1), (3, 2), (4, 8))])
        try:
            self.assertEqual(locator.unexplained_changes(4, 1, 1, []), 0)    # 7 -> 8: the step's own change
            self.assertEqual(locator.reachable_scans(1, 1), [1, 4])
            self.assertFalse(locator.on_the_way(2, 1, 4))
        finally:
            locator.set_scan_pages([])
        self.assertEqual(locator.unexplained_changes(4, 1, 1, []), 2)        # numbers only: as before

    def test_no_reveal_guessed_between_two_recordings(self):
        class Asked(ScriptedModel):
            calls = 0

            def ask(self, *args, **kwargs):
                Asked.calls += 1
                return super().ask(*args, **kwargs)

        target = element("results", "a", "link", "Results", scans=[2], occurrences=[{"scan": 2}])
        menu = element("menu", text="Menu", scans=[1, 2], occurrences=[{"scan": 1}, {"scan": 2}])
        locator.set_scan_pages([{"scan": 1, "source": "pages/home/scans/3.pruned.json"},
                                {"scan": 2, "source": "pages/search/scans/1.pruned.json"}])
        try:
            found, warning = locator.find_reveal_action(Asked("menu"), step("Click", "Click on Results"),
                                                        target, [target, menu], 1, 2)
        finally:
            locator.set_scan_pages([])
        self.assertEqual((found, warning, Asked.calls), (None, None, 0))

    def test_page_address(self):
        self.assertEqual(locator.page_address("HTTPS://Shop.example/a/?x=1#y"), "shop.example/a")
        self.assertEqual(locator.page_address("not an address"), "")


class HiddenLookAlike(unittest.TestCase):
    """A click target that appears only after a page change no step makes."""

    SAVE = element("saveLink", "a", "link", "Save", scans=[1, 2, 3])
    MENU = element("menuButton", text="Menu", scans=[1, 2, 3], occurrences=[{"scan": 1}, {"scan": 2}, {"scan": 3}])
    CLOSE = element("searchClose", text="", name="search", scans=[3], occurrences=[{"scan": 3}])
    FIELD = element("searchField", "input", "combobox", "", "Search products", type="search",
                    placeholder="Search", scans=[1, 2, 3], occurrences=[{"scan": 1}, {"scan": 2}, {"scan": 3}])

    def locate(self, elements, *preferred, reveals=False):
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Save"},
            {"step": 2, "action": "Click", "description": "Click on Search"},
        ]}, {})
        return {r["step"]: r for r in locator.locate_steps(ScriptedModel(*preferred, reveals=reveals), steps, elements)}

    def test_element_on_the_page_preferred(self):
        results = self.locate([self.SAVE, self.CLOSE, self.FIELD], "saveLink", "searchClose", "searchField")
        self.assertEqual(results[2]["selected_key"], "searchField")
        self.assertTrue(any("chosen instead" in w for w in results[2].get("warnings", [])))

    def test_kept_when_nothing_else_is_on_the_page(self):
        results = self.locate([self.SAVE, self.CLOSE], "saveLink", "searchClose")
        self.assertEqual(results[2]["selected_key"], "searchClose")       # as before: kept, with the warning
        self.assertTrue(any("first appears in scan 3" in w for w in results[2].get("warnings", [])))

    def test_kept_when_a_control_opens_it(self):
        # An opener found (a menu button): the element is the target, as before.
        results = self.locate([self.SAVE, self.MENU, self.CLOSE, self.FIELD], "saveLink", "menuButton", "searchClose",
                              "searchField", reveals=True)
        self.assertEqual(results[2]["selected_key"], "searchClose")
        self.assertEqual(results[2]["pre_actions"][0]["key"], "menuButton")   # not Save: step 1 already clicks it

    def test_found_among_the_gated_when_narrowing_dropped_it(self):
        class NarrowingModel(ScriptedModel):
            """Narrowing keeps the look-alikes and drops the search field."""

            def ask(self, prompt, schema=None, tokens=None, purpose=None, steps=None):
                if schema and "matches" in schema.get("properties", {}):
                    keys = [k for k in self.preferred if f'"{k}"' in prompt and k != "searchField"][:locator.KEEP_PER_BATCH]
                    return {"matches": [{"step": 2, "keys": keys}]}
                return super().ask(prompt, schema, tokens)

        tips = [element(f"searchTip{i}", "a", "link", f"Search tip {i}", scans=[3], occurrences=[{"scan": 3}])
                for i in range(1, 6)]
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Save"},
            {"step": 2, "action": "Click", "description": "Click on Search"},
        ]}, {})
        model = NarrowingModel("saveLink", "searchClose", *[t["key"] for t in tips], "searchField")
        results = {r["step"]: r for r in locator.locate_steps(model, steps, [self.SAVE, self.CLOSE, self.FIELD, *tips])}

        self.assertNotIn("searchField", results[2]["rounds"][-1]["candidates"])   # narrowing dropped it
        self.assertEqual(results[2]["selected_key"], "searchField")                # found among the gated
        self.assertTrue(any("chosen instead" in w for w in results[2].get("warnings", [])))

    def crawl_located(self, added, **step_fields):
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Save"},
            {"step": 2, "action": "Click", "description": "Click on Search", **step_fields},
        ]}, {})
        close = element("searchClose", text="", name="search", scans=[3], occurrences=[{"scan": 3, "key": "close"}])
        edges = {3: {"from_scan": 2, "key": "menuButton", "type": "click", "added": added}}
        results = locator.locate_steps(ScriptedModel("saveLink", "searchClose"), steps, [self.SAVE, self.MENU, close],
                                       crawl_edges=edges)
        return {r["step"]: r for r in results}

    def test_the_crawls_click_that_added_it_is_the_reveal(self):
        results = self.crawl_located(["close", "other"])
        self.assertEqual(results[2]["selected_key"], "searchClose")
        self.assertEqual(results[2]["pre_actions"][0]["key"], "menuButton")
        self.assertEqual(results[2]["pre_actions"][0]["method"], "crawl")    # runs in the test (robot_generator)
        self.assertIn("crawl", generator.EVIDENCED_PRE_ACTIONS)
        self.assertNotIn("warnings", results[2])

    def test_a_crawl_click_that_did_not_add_it_is_no_evidence(self):
        # The state came after the crawl's click, but the click did not add the element (content that arrived anyway).
        results = self.crawl_located(["other"])
        self.assertNotIn("pre_actions", results[2])
        self.assertTrue(any("first appears in scan 3" in w for w in results[2].get("warnings", [])))

    def test_route_scan_bounds_the_timeline(self):
        later = element("searchLater", "a", "link", "Search", scans=[3], occurrences=[{"scan": 3}])
        earlier = element("searchNow", "a", "link", "Search", scans=[1], occurrences=[{"scan": 1}])
        steps = locator.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on Search", "route_scan": 1}]}, {})
        result = locator.locate_steps(ScriptedModel("searchLater", "searchNow"), steps, [later, earlier])[0]
        self.assertEqual(result["selected_key"], "searchNow")           # the route ran the step in scan 1
        timeline = next(r for r in result["rounds"] if r["round"] == "timeline")
        self.assertEqual(timeline["route_scan"], 1)

    def test_ranking_puts_the_closest_wording_first(self):
        pool = [element("saveAll", "a", "link", "Save all changes"), element("help", "a", "link", "Help"),
                element("save", "a", "link", "Save")]
        ranked = locator.rank_pool(step("Click", "Click on Save"), pool)
        self.assertEqual([e["key"] for e in ranked], ["save", "saveAll", "help"])

    def test_reachable_states(self):
        self.assertEqual(locator.reachable_scans(None, 0), [1])
        self.assertEqual(locator.reachable_scans(4, 2), [4, 5, 6])
        self.assertEqual(locator.unexplained_changes(6, 4, 1, []), 1)
        self.assertEqual(locator.unexplained_changes(6, 4, 1, [{"key": "opener"}]), 0)


class ExpectedResults(unittest.TestCase):

    TEST = {
        "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Wait", "description": 'Wait for the "Welcome" popup to appear.'},
            {"step": 3, "action": "Click", "description": "Click on Change country."},
            {"step": 4, "action": "Verify", "description": "Verify that the currency is INR."},
            {"step": 5, "action": "Click", "description": "Click on Save."},
        ],
        "expected_results": [
            "Popup is displayed.",
            "Currency is INR.",
            "Step 3: the country list opens.",
            "Home page gets loaded.",
        ],
    }

    def test_placement_and_duplicates(self):
        expanded, notes = expected_results.expand(self.TEST)
        added = {note["text"]: note for note in notes if note["added"]}
        skipped = [note["text"] for note in notes if not note["added"]]

        self.assertEqual(skipped, ["Popup is displayed.", "Currency is INR."])
        self.assertEqual(added["the country list opens."]["label"], "3.1")
        self.assertEqual(added["Home page gets loaded."]["label"], "5.1")
        self.assertEqual(added["Home page gets loaded."]["placed"], "order")

    def test_renumbered_with_labels_and_original_untouched(self):
        before = repr(self.TEST)
        expanded, _ = expected_results.expand(self.TEST)
        self.assertEqual([s["step"] for s in expanded["steps"]], list(range(1, 8)))
        self.assertEqual([s["label"] for s in expanded["steps"]], ["1", "2", "3", "3.1", "4", "5", "5.1"])
        self.assertEqual(repr(self.TEST), before)

    def test_model_sees_the_steps_as_written(self):
        expanded, _ = expected_results.expand(self.TEST)
        view, numbers = plan_agent.model_view(expanded)
        self.assertEqual(view["steps"], self.TEST["steps"])
        self.assertEqual(numbers, {1: 1, 2: 2, 3: 3, 4: 5, 5: 6})

    def test_a_tie_goes_to_the_check_step(self):
        # "search" ties the typing step, "canvas sneakers" the results check: the outcome is checked after it
        test = {"steps": [
            {"step": 1, "action": "Type", "description": 'Type ||Sneakers|| in the "Search products" field'},
            {"step": 2, "action": "Click", "description": 'Click on the "Search" button'},
            {"step": 3, "action": "Verify", "description": "Verify the results show the product ||Canvas Sneakers||"},
        ], "expected_results": ["The search shows Canvas Sneakers."]}
        _, notes = expected_results.expand(test)
        self.assertEqual(notes[0]["after_step"], 3)

    def test_more_shared_words_beat_the_check(self):
        test = {"steps": [
            {"step": 1, "action": "Click", "description": "Click on the Shipping country dropdown"},
            {"step": 2, "action": "Verify", "description": "Verify the country is shown"},
        ], "expected_results": ["The shipping country dropdown opens."]}
        _, notes = expected_results.expand(test)
        self.assertEqual(notes[0]["after_step"], 1)

    def test_soft_only_when_placed_by_order(self):
        self.assertTrue(generator.built_with_evidence({"status": "PAGE_STATE"}))
        self.assertFalse(generator.built_with_evidence({"status": "PAGE_TEXT", "seen_on": []}))
        self.assertFalse(generator.built_with_evidence({"status": "NO_MATCH"}))


class Diagnosis(unittest.TestCase):

    ELEMENTS = [
        element("continueButton", text="Continue"),
        element("homeHeading", "h2", "heading", "Best sellers"),
    ]

    def diagnose(self, action, description, **result):
        vocabulary = locator.ScanVocabulary(self.ELEMENTS, SOURCES)
        return locator.diagnose_step(
            step(action, description), {"status": "NO_MATCH", **result}, self.ELEMENTS, vocabulary,
        )

    def test_typo(self):
        found = self.diagnose("Click", "Click the Contnue button.")
        self.assertEqual(found["fix_in"], "test case")
        self.assertIn("continue", found["evidence"])

    def test_a_field_named_after_in_is_the_steps_element(self):
        # 'Enter "x" in the "One-time passcode" field': the field is on no recorded page - a gap in the scan,
        # not a step that names no element
        step_ = step("Enter", 'Enter "123456" in the "One-time passcode" field')
        self.assertEqual(locator.named_words({**step_, "entered_value": "123456"}), {"one", "time", "passcode"})
        found = self.diagnose("Enter", 'Enter "123456" in the "One-time passcode" field', )
        self.assertNotIn("names no element", found["cause"])

    def test_a_data_value_naming_the_element_that_is_not_recorded_is_a_gap_in_the_scan(self):
        # the dialog's text is on a recorded page as plain text (no control): the phrase is recorded, the button is not
        elements = self.ELEMENTS + [element("dialogText", "p", "paragraph", "Order $20,000.00")]
        vocabulary = locator.ScanVocabulary(elements, SOURCES)
        click = step("Click", 'Click on the "Order $20,000.00" button in the confirmation dialog',
                     data="Order $20,000.00")
        found = locator.diagnose_step(click, {"status": "NO_MATCH"}, elements, vocabulary)
        self.assertEqual(found["fix_in"], "scan")
        self.assertIn("data", found["evidence"])

    def test_not_recorded(self):
        found = self.diagnose("Click", "Click the Newsletter Subscribe button.")
        self.assertEqual(found["fix_in"], "scan")

    def test_page_not_recorded(self):
        found = self.diagnose("Wait", "Wait for the Orders page to load.", page_reference=["orders"])
        self.assertEqual(found["fix_in"], "scan")
        self.assertIn("page", found["cause"])

    def test_unknown_action(self):
        found = self.diagnose("Frobnicate", "Frobnicate the menu.")
        self.assertIn("not an action word", found["cause"])



class TestData(unittest.TestCase):
    """Data values in steps (test_data.py) through plan, locate and generate."""

    STEPS = {"steps": [
        {"step": 1, "action": "Click", "description": "Click on the product ||Canyon Boot||"},
        {"step": 2, "action": "Click", "description": 'Click on the size "7"'},
        {"step": 3, "action": "Click", "description": 'Click on "Add to Bag"'},
        {"step": 4, "action": "Type", "description": 'Type "boots" in the search field'},
        {"step": 5, "action": "Press", "description": "Press Enter"},
    ]}

    def setUp(self):
        self.config = test_data.load_config()

    def decisions(self, test_case=None, corrections=None):
        return test_data.settle(test_data.text_decisions(test_case or self.STEPS, self.config, corrections))

    def test_marker_kind_value_and_label(self):
        found = {(d["step"], d["value"]): d for d in self.decisions()}
        self.assertEqual(found[(1, "Canyon Boot")]["source"], "marker")
        self.assertEqual(found[(1, "Canyon Boot")]["kind"], "item")
        self.assertEqual(found[(2, "7")]["source"], "kind")
        self.assertFalse(found[(3, "Add to Bag")]["data"])                 # a label
        self.assertEqual(found[(4, "boots")]["source"], "value")            # a Type value: data already
        self.assertNotIn(5, {d["step"] for d in self.decisions()})          # the key is part of the action

    def test_marker_from_the_config_and_corrections(self):
        config_file = Path(tempfile.mkdtemp()) / "data.json"
        config_file.write_text(json.dumps({"marker": {"open": "[[", "close": "]]"}}), encoding="utf-8")
        config = test_data.load_config(config_file)
        self.assertEqual(test_data.marked_values("Click [[Canyon Boot]] now", config), ["Canyon Boot"])
        self.assertEqual(test_data.unmark("Click [[Canyon Boot]] now", config), 'Click "Canyon Boot" now')

        corrected = {(d["step"], d["value"]): d for d in self.decisions(corrections={("2", "7"): False})}
        self.assertFalse(corrected[(2, "7")]["data"])
        self.assertEqual(corrected[(2, "7")]["source"], "correction")

    def test_test_case_for_the_pipeline(self):
        decisions = self.decisions()
        decisions[0]["example"] = {"text": "trail boot", "key": "trailBootLink", "scan": "x"}
        steps = test_data.apply_to_test_case(self.STEPS, decisions, self.config)["steps"]
        self.assertEqual(steps[0]["description"], 'Click on the product "Canyon Boot"')
        self.assertEqual((steps[0]["data"], steps[0]["data_kind"], steps[0]["data_example"]),
                         ("Canyon Boot", "item", "trail boot"))
        self.assertNotIn("data", steps[2])                                   # the label
        self.assertNotIn("data", steps[3])                                   # read from the step as before

    def test_located_from_the_kinds_example(self):
        tile = element("trailBootLink", "a", "link", "Trail Boot",
                       selectors=[{"selector": 'role=link[name="Trail Boot"s]', "kind": "role", "unique": True}])
        other = element("about", "a", "link", "About us")
        click = step("Click", 'Click on the product "Canyon Boot"', data="Canyon Boot",
                     data_kind="product", data_example="trail boot", element="trailBootLink")

        self.assertEqual(click["data_value"], "Canyon Boot")
        self.assertTrue(locator.evaluate_action_evidence(click, tile)[0])
        self.assertFalse(locator.evaluate_action_evidence(click, other)[0])
        found, note = locator.check_binding(click, [tile, other], None)
        self.assertIs(found, tile)
        facts = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Click", "description": 'Click on the product "Canyon Boot"', "data": "Canyon Boot"}]})
        self.assertEqual(facts[1]["value"], "Canyon Boot")                    # the keyword's argument

    def test_generated_keyword_takes_the_value(self):
        tile = element("trailBootLink", "a", "link", "Trail Boot",
                       selectors=[{"selector": "#tile-3 > a", "kind": "css-path", "unique": True}])
        located = [{"status": generator.LOCATED, "element": tile, "data_value": "Canyon Boot",
                    "data_example": "trail boot", "data_kind": "product", "step": 1}]
        lines, _ = generator.keyword_body("CLICK", located, ["product"], generator.Locators(), [])
        self.assertEqual(lines[-2:], ["    ${item}=    Replace Variables    ${PRODUCT_ITEM}", "    Click As User    ${item}"])
        self.assertEqual(generator.data_template(located, "${product}"), 'role=link[name="${product}"s]')

        unnamed = element("tileImage", "img", "", "", selectors=[{"selector": "#tile-3 img", "kind": "css-path", "unique": True}])
        lines, _ = generator.keyword_body("CLICK", [{**located[0], "element": unnamed}], ["product"],
                                          generator.Locators(), [])
        self.assertTrue(lines[-1].startswith("    Fail    No locator for the data value"))   # never the example

    def test_a_read_of_a_labelled_value_returns_the_value_alone(self):
        import re
        line = element("orderLine", "p", "paragraph", "Order number: DS100001 · Confirmed",
                       selectors=[{"selector": "#order-line", "kind": "id", "unique": True}])
        located = [{"status": generator.LOCATED, "element": line, "step": 1, "description": "Read the Order number"}]
        lines, _ = generator.keyword_body("READ", located, [], generator.Locators(), [])
        evaluate = next(l for l in lines if "Evaluate" in l).split("    ")[3]
        for shown, value in (("Order number: DS100004 · Confirmed", "DS100004"), ("Order number: DS7", "DS7"),
                             ("Total: $60.48 | 1 item", "$60.48")):
            self.assertEqual(eval(evaluate.replace("$text", repr(shown)), {"re": re}), value)
        # The step names not the label ("Read the status"): the element's whole text, as before.
        lines, _ = generator.keyword_body("READ", [{**located[0], "description": "Read the status"}], [],
                                          generator.Locators(), [])
        self.assertEqual([l.split("    ")[2] for l in lines if "=" in l], ["Get Text"])

    def test_a_select_step_on_a_radio_or_checkbox_checks_it_without_a_text_check(self):
        # Its own text is its value attribute ("cod"), not its label: a text check would always fail.
        for role in ("radio", "checkbox"):
            box = element("cashOnDelivery", "input", role, "Cash on delivery",
                          selectors=[{"selector": "#pay-cod", "kind": "id", "unique": True}])
            located = [{"status": generator.LOCATED, "element": box, "step": 1, "expected_value": "Cash on delivery"}]
            lines, _ = generator.keyword_body("SELECT", located, ["payment_method"], generator.Locators(), [])
            self.assertTrue(lines[-1].startswith(f"    {generator.CHECK_KEYWORD}    "), lines)
            self.assertFalse([line for line in lines if "Get Text" in line], lines)
        # A custom dropdown's option keeps its text check before the click.
        option = element("inr", "li", "option", "INR", selectors=[{"selector": "#cur-3", "kind": "id", "unique": True}])
        lines, _ = generator.keyword_body("SELECT", [{"status": generator.LOCATED, "element": option, "step": 1}],
                                          ["currency"], generator.Locators(), [])
        self.assertEqual([line.split()[0] for line in lines if line.strip()][-2:], ["Get", "Click"])


class ReadSteps(unittest.TestCase):
    """Read: a value from the screen, read at run time into a test variable."""

    PRICE = element(
        "pdpLink", "a", "link", "$36.00", nearby_text="Canyon Boot",
        attributes={"class": "js_pdp-link tile-pricing"},
        parent={"tag": "div", "classes": ["tile-info"]},
        selectors=[{"selector": '[data-product-name="Canyon Boot"] a.tile-pricing', "kind": "anchored", "unique": True}],
    )

    def read(self, description, action="Read", **extra):
        return step(action, description, **extra)

    def test_read_words_and_no_value(self):
        for word in ("Read", "Get", "Capture"):
            self.assertEqual(locator.classify_action(word), "READ", word)
        read = self.read('Read the "price" of the product', data="Canyon Boot")
        self.assertEqual((read["expected_value"], read["entered_value"]), ("", ""))   # read at run time
        self.assertEqual(read["data_value"], "Canyon Boot")                   # the item it is read for

    def test_quotes_are_what_is_read_never_data(self):
        steps = {"steps": [
            {"step": 1, "action": "Read", "description": 'Read the "price" of the product'},
            {"step": 2, "action": "Read", "description": "Read the displayed currency is ||INR||."},
        ]}
        config = test_data.load_config()
        decisions = test_data.settle(test_data.text_decisions(steps, config))
        self.assertEqual([(d["value"], d["data"], d["source"]) for d in decisions],
                         [("price", False, "read"), ("INR", False, "read")])
        self.assertNotIn("data", test_data.apply_to_test_case(steps, decisions, config)["steps"][1])

    def test_element_named_by_what_it_shows(self):
        read = self.read('Read "price" from the screen for the product')
        self.assertEqual(locator.read_target(read), ({"price"}, {"product"}))
        accepted, reason = locator.evaluate_action_evidence(read, self.PRICE)   # class tile-pricing
        self.assertTrue(accepted, reason)

        bag = element("addToBagButton", text="Add to Bag", attributes={"data-product-price": "36.00"})
        self.assertFalse(locator.evaluate_action_evidence(read, bag)[0])         # an attribute is not what it shows
        elsewhere = {**self.PRICE, "parent": {}, "nearby_text": "", "selectors": [{"selector": "#p", "kind": "id", "unique": True}],
                     "attributes": {"class": "price"}}
        self.assertFalse(locator.evaluate_action_evidence(read, elsewhere)[0])   # not by a product

    def test_label_next_to_an_amount(self):
        read = self.read("Read the subtotal")
        amount = element("orderValue", "span", "", "$201.45", nearby_text="Subtotal")
        self.assertTrue(locator.evaluate_action_evidence(read, amount)[0])
        link = element("save", "a", "link", "Save & Continue", nearby_text="Subtotal")
        self.assertFalse(locator.evaluate_action_evidence(read, link)[0])        # its neighbour names something else

        country = element("countryDropdown", "select", "combobox", "India United States")
        selected = self.read("Read the selected country in the country dropdown.")
        self.assertTrue(locator.evaluate_action_evidence(selected, country)[0])  # "selected": how it shows

    def test_page_title_and_url(self):
        self.assertEqual(locator.page_reference(self.read("Read the page title")), ("title", set()))
        self.assertEqual(locator.page_reference(self.read("Get the current URL", "Get")), ("url", set()))
        self.assertIsNone(locator.page_reference(self.read("Read the title of the product")))
        check = locator.page_state_check(self.read("Read the page title"), ("title", set()), SOURCES, None)
        self.assertEqual(check["page_check"], {"kind": "title", "read": True})
        self.assertEqual(generator.page_state_lines(check["page_check"], ""),
                         ["    ${value}=    Get Title", "    RETURN    ${value}"])

    def test_read_keeps_its_place_in_the_route(self):
        # Its words move the route only to a state showing them (test_crawl_scans: a read ... else stays).
        import crawl_scans
        evidence = crawl_scans.step_evidence({"action": "Read", "description": 'Read the "price"'})
        self.assertEqual((evidence["read"], evidence["target"]), (True, {"price"}))

    def test_a_quoted_name_is_read_from_the_value_not_its_label(self):
        read = self.read("Read the 'Order Number'")
        number = element("summaryDetails", "span", "", "2500022735", nearby_text="Order Number:",
                         attributes={"class": "summary-details order-number"})
        accepted, reason = locator.evaluate_action_evidence(read, number)
        self.assertTrue(accepted, reason)                                        # the number by its label and class
        label = element("orderNumber", "span", "", "Order Number:", attributes={"class": "order-number-label"})
        accepted, reason = locator.evaluate_action_evidence(read, label)
        self.assertFalse(accepted)
        self.assertIn("label", reason)                                           # the label, not the value
        apart = element("smsCheckbox", "input", "checkbox", "Text me about my order; standard rates apply to your number",
                        type="checkbox")
        accepted, reason = locator.evaluate_action_evidence(read, apart)
        self.assertFalse(accepted)
        self.assertIn("apart", reason)                                           # both words, not as one name
        self.assertTrue(locator.evaluate_action_evidence(self.read("Read the order number"), apart)[0],
                        "unquoted: its words anywhere on it, as before")

    def test_keyword_named_read(self):
        fact = {"action_type": "READ"}
        self.assertEqual(plan_agent.tidy_capability("Verify Currency", fact), "Read Currency")
        self.assertEqual(plan_agent.tidy_capability("Click Price", fact), "Read Price")
        self.assertEqual(plan_agent.tidy_capability("Get Price", fact), "Get Price")
        self.assertEqual(plan_agent.tidy_capability("Product Price", fact), "Read Product Price")
        facts = plan_agent.build_step_facts({"steps": [
            {"step": 1, "action": "Read", "description": "Read the displayed currency is \"INR\"."}]})
        self.assertEqual(facts[1]["value"], "")                                  # no argument

    def test_keyword_body_per_element(self):
        def body(found):
            located = [{"status": generator.LOCATED, "element": found, "step": 1}]
            return generator.keyword_body("READ", located, [], generator.Locators(), [])[0]

        self.assertEqual(body(self.PRICE)[-2:], ["    ${value}=    Get Text    ${PDP_LINK}", "    RETURN    ${value}"])
        self.assertIn("Get Selected Options", body(element("country", "select", "combobox", "India"))[0])
        self.assertIn("Get Checkbox State", body(element("terms", "input", "checkbox", type="checkbox"))[0])

    def test_test_stores_the_value(self):
        price = {"step": 1, "action": "Read", "action_type": "READ", "description": 'Read the "price" of the product',
                 "capability": "Read Price", "status": generator.LOCATED, "element": self.PRICE}
        again = {**price, "step": 2}
        plan = {"pages": [{"name": "Product", "components": [{"name": "Tile", "capabilities": [
            {"name": "Read Price", "arguments": []}]}]}],
                "test_mapping": [{"source_step": 1, "capability": "Read Price", "arguments": {}},
                                 {"source_step": 2, "capability": "Read Price", "arguments": {}}]}
        text, data, _, parts = generator.build_suite(
            {"name": "Read", "objective": "https://shop.example/"}, plan, {"steps": [price, again]},
            {"elements": []}, Path("read.json"))

        self.assertIn("    ${READ_PRICE}=    Read Price\n", text)
        # A second read keeps the first; it is told apart by a word of its step, never a number (NEW-140).
        self.assertIn("    ${READ_PRICE_PRODUCT}=    Read Price\n", text)
        self.assertEqual([p["assign"] for p in parts["steps"]], ["READ_PRICE", "READ_PRICE_PRODUCT"])

        # Published by the shared publish engine (the framework chosen: Robot) from the test model.
        import publish_engine
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            (generated / "read").mkdir(parents=True)
            (generated / "read" / "generated_test.parts.json").write_text(
                json.dumps({**parts, "test_case": "", "data": data}), encoding="utf-8")
            publish_engine.publish("shop", "Shop", generated, apps, "generated_test", ["robot"])
            published = (apps / "shop" / "Tests" / "generated" / "read.robot").read_text(encoding="utf-8")
        self.assertIn("    ${READ_PRICE}=    ShopProductPage.Read Price\n", published)    # Apps/<app>/Tests/<test>.robot
        numbered = []
        self.assertEqual(generator.read_variable("Read Value", 3, {generator.robot_key("READ_VALUE")}, None, numbered),
                         "READ_VALUE_COPY", "no word tells it apart: a clash word, never a counter")
        self.assertEqual(numbered, [("read variable", "READ_VALUE_COPY")], "and the build notes say so")


class ReadFollowUps(unittest.TestCase):
    """A value read in an earlier step used later; a value read for one item (a product)."""

    def test_reference_phrase(self):
        from qe_common import read_reference

        self.assertEqual(read_reference("Verify that the bag total is the price read in step 4."),
                         {"phrase": "the price read in step 4", "step": "4"})
        self.assertEqual(read_reference("Enter the order number read at step 9 in the search field")["step"], "9")
        self.assertIsNone(read_reference('Click on "Read more"'))
        self.assertIsNone(read_reference("Read the price"))

    def test_verify_and_enter_take_the_read_value(self):
        verify = step("Verify", "Verify that the bag total is the price read in step 4.", 7)
        self.assertEqual((verify["verify_kind"], verify["expected_value"]), ("reference", ""))
        total = element("bagTotal", "span", "", "$36.00", name="Bag total")
        other = element("price", "span", "", "$36.00", name="Price")
        self.assertTrue(locator.evaluate_action_evidence(verify, total)[0])       # the element the step names
        self.assertFalse(locator.evaluate_action_evidence(verify, other)[0])      # not by the read phrase's words

        enter = step("Enter", "Enter the order number read in step 9 in the search field", 10)
        self.assertEqual(enter["entered_value"], "the order number read in step 9")

        facts = plan_agent.build_step_facts({"steps": [
            {"step": 7, "action": "Verify", "description": "Verify that the bag total is the price read in step 4."}]})
        self.assertEqual(facts[7]["value"], "the price read in step 4")          # the keyword's argument

        import crawl_scans
        evidence = crawl_scans.step_evidence(
            {"action": "Verify", "description": "Verify that the bag total is the price read in step 4."})
        self.assertEqual((evidence["value"], evidence["target"]), ("", {"bag", "total"}))

    def suite(self, verify_reference_step):
        price = element("pdpLink", "a", "link", "$36.00", attributes={"class": "tile-pricing"})
        total = element("bagTotal", "span", "", "$36.00", name="Bag total")
        steps = [
            {"step": 1, "label": "4", "action": "Read", "action_type": "READ", "description": 'Read the "price"',
             "capability": "Read Price", "status": generator.LOCATED, "element": price},
            {"step": 2, "label": "7", "action": "Verify", "action_type": "VERIFY", "verify_kind": "reference",
             "description": "Verify that the bag total is the price read in step 4.",
             "read_reference": {"phrase": "the price read in step 4", "step": verify_reference_step},
             "capability": "Verify Bag Total", "status": generator.LOCATED, "element": total},
        ]
        plan = {"pages": [{"name": "Bag", "components": [{"name": "Summary", "capabilities": [
            {"name": "Read Price", "arguments": []}, {"name": "Verify Bag Total", "arguments": ["bag_total"]}]}]}],
                "test_mapping": [{"source_step": 1, "capability": "Read Price", "arguments": {}},
                                 {"source_step": 2, "capability": "Verify Bag Total",
                                  "arguments": {"bag_total": "the price read in step 4"}}]}
        text, data, _, self.parts = generator.build_suite({"name": "Bag", "objective": "https://shop.example/"},
                                                          plan, {"steps": steps}, {"elements": []}, Path("bag.json"))
        return text, data

    def test_the_read_variable_is_the_argument(self):
        text, data = self.suite("4")
        self.assertIn("    ${READ_PRICE}=    Read Price\n", text)
        self.assertIn("    Verify Bag Total    ${READ_PRICE}\n", text)
        # The locator is not named like the argument (Robot: ${BAG_TOTAL} is ${bag_total}).
        self.assertIn("Get Text    ${BAG_TOTAL_ELEMENT}    contains    ${bag_total}", text)
        self.assertNotIn("BAG_TOTAL", data)                                       # not test data

    def test_locator_names_never_clash_with_arguments(self):
        locators = generator.Locators(reserved=["bag_total"])
        total = element("bagTotal", "span", "", "$1")
        self.assertEqual(locators.variable(total, "#bagTotal"), "BAG_TOTAL_ELEMENT")
        self.assertEqual(generator.Locators().variable(total, "#bagTotal"), "BAG_TOTAL")   # nothing reserved

    def test_a_reference_to_no_read_step_is_flagged(self):
        text, data = self.suite("5")
        # A warning of the build's report (the step's notes), not a line of the test (RUL-11).
        self.assertNotIn("warning: step 5 is not an earlier Read step", text)
        self.assertTrue(any("warning: step 5 is not an earlier Read step" in note
                            for note in self.parts["steps"][1]["notes"]))
        self.assertEqual(data["BAG_TOTAL"], "the price read in step 4")           # used as written

    TILE = element(
        "pdpLink", "a", "link", "$36.00", attributes={"class": "js_pdp-link tile-pricing"},
        selectors=[{"selector": '[data-master-id="TRAIL_BOOT"] a.tile-pricing', "kind": "anchored", "unique": True},
                   {"selector": '[data-product-name="Trail Boot"] a.tile-pricing', "kind": "anchored-low", "unique": True},
                   {"selector": "a.tile-pricing", "kind": "class", "unique": False}],
    )

    def test_read_for_one_product(self):
        read = step("Read", 'Read the "price" of the product "Canyon Boot"', data="Canyon Boot", data_kind="product")
        self.assertEqual(locator.read_target(read), ({"price"}, {"product"}))
        self.assertTrue(locator.evaluate_action_evidence(read, self.TILE)[0])
        anchor = locator.item_anchor(self.TILE, read)
        self.assertEqual((anchor["attribute"], anchor["value"], anchor["exact"]), ("data-product-name", "Trail Boot", False))

        loose = {**self.TILE, "selectors": [{"selector": "#p1", "kind": "id", "unique": True}]}
        accepted, reason = locator.evaluate_action_evidence(read, loose)
        self.assertFalse(accepted)
        self.assertIn("not tied to one product", reason)

    def test_keyword_reads_the_product_given(self):
        located = [{"status": generator.LOCATED, "element": self.TILE, "step": 1, "data_value": "Canyon Boot",
                    "item_anchor": {"selector": '[data-product-name="Trail Boot"] a.tile-pricing',
                                    "attribute": "data-product-name", "value": "Trail Boot", "exact": False}}]
        locators = generator.Locators()
        lines, _ = generator.keyword_body("READ", located, ["product"], locators, [])
        self.assertEqual(lines, ["    ${item}=    Replace Variables    ${PRODUCT_ITEM}",
                                 "    ${value}=    Get Text    ${item}", "    RETURN    ${value}"])
        self.assertEqual(dict(locators.rows())["PRODUCT_ITEM"], '[data-product-name="${product}"] a.tile-pricing')


class RunOptions(unittest.TestCase):
    """The run stage's browser choice and time limit (orchestrator.py)."""

    def args(self, **values):
        import argparse
        return argparse.Namespace(**{"run": "live", "browser": None, "run_timeout": 900, "parallel": 1, **values})

    def test_browser_from_option_then_environment(self):
        import orchestrator
        saved = os.environ.pop(orchestrator.BROWSER_ENV, None)
        try:
            self.assertEqual(orchestrator.browser_variables(self.args()), ["--variable", "HEADLESS:True"])
            os.environ[orchestrator.BROWSER_ENV] = "headed"
            self.assertEqual(orchestrator.browser_variables(self.args()), ["--variable", "HEADLESS:False"])
            self.assertEqual(orchestrator.browser_variables(self.args(browser="headless")),
                             ["--variable", "HEADLESS:True"])           # the option wins
            self.assertEqual(orchestrator.browser_variables(self.args(run="dry")), ["--dryrun"])
            os.environ[orchestrator.BROWSER_ENV] = "sideways"
            with self.assertRaises(SystemExit):
                orchestrator.browser_variables(self.args())
        finally:
            os.environ.pop(orchestrator.BROWSER_ENV, None)
            if saved is not None:
                os.environ[orchestrator.BROWSER_ENV] = saved

    def test_timeout_per_round_of_parallel_tests(self):
        import orchestrator
        self.assertEqual(orchestrator.run_timeout(self.args()), 900)
        self.assertEqual(orchestrator.run_timeout(self.args(parallel=3), tests=7), 2700)   # 3 rounds
        self.assertIsNone(orchestrator.run_timeout(self.args(run_timeout=0)))

    def test_hung_run_is_stopped_with_what_it_started(self):
        import subprocess
        import orchestrator
        child = "import time; time.sleep(120)"
        parent = (f"import subprocess, sys, time; p = subprocess.Popen([sys.executable, '-c', {child!r}]); "
                  f"print('child', p.pid, flush=True); time.sleep(120)")
        with tempfile.TemporaryDirectory() as folder:
            log_file = Path(folder) / "run.log"
            with open(log_file, "w", encoding="utf-8") as log:
                code = orchestrator.run_process([sys.executable, "-c", parent], log, timeout=5)
            text = log_file.read_text(encoding="utf-8")
        self.assertIsNone(code)
        self.assertIn("STOPPED: still running after 5 s", text)
        pid = int(text.split("child", 1)[1].split()[0])
        if os.name == "nt":
            listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
            self.assertNotIn(str(pid), listed)                       # the grandchild is gone too
        else:
            with self.assertRaises(OSError):
                os.kill(pid, 0)


class SignedInSuites(unittest.TestCase):
    """A signed-in test opens its browser context from the identity's saved session."""

    def test_published_test_passes_its_session(self):
        import publish_engine
        with tempfile.TemporaryDirectory() as tmp:
            generated, apps = Path(tmp) / "generated", Path(tmp) / "Apps"
            for name, session in (("signed", "C:/work/sessions/shop_registered.json"), ("guest", None)):
                (generated / name).mkdir(parents=True)
                (generated / name / "generated_test.parts.json").write_text(json.dumps({
                    "test_name": name.title(), "test_case": "", "session": session, "data": {}, "locators": [],
                    "keywords": [], "steps": []}), encoding="utf-8")
            publish_engine.publish("shop", "Shop", generated, apps, "generated_test", ["robot"])
            tests = apps / "shop" / "Tests" / "generated"
            signed = (tests / "signed.robot").read_text(encoding="utf-8")
            guest = (tests / "guest.robot").read_text(encoding="utf-8")

        self.assertIn("Test Setup        Start Saved Session    shop    C:/work/sessions/shop_registered.json", signed)
        self.assertIn("Test Setup        Start App Session    shop\n", guest)

    def test_open_browser_session_takes_a_session(self):
        import subprocess
        common = runtime_resource()
        self.assertIn("        New Context    storageState=${session}", common)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "common.resource").write_text(common, encoding="utf-8")
            suite = Path(folder) / "signed.robot"
            suite.write_text("\n".join([
                "*** Settings ***",
                "Resource            common.resource",
                "Suite Setup         Open Browser Session    ${CURDIR}/session.json",
                "",
                "*** Test Cases ***",
                "Signed",
                "    No Operation",
            ]) + "\n", encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "robot", "--dryrun", "--output", "NONE", "--report", "NONE",
                                     "--log", "NONE", str(suite)], capture_output=True, text=True, timeout=300,
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stdout[-2000:])


class RunResults(unittest.TestCase):
    """Robot's result read back onto the test steps (orchestrator.py)."""

    SUITE = """*** Test Cases ***
Steps
    # Step 1: Open the application.
    Open Application
    # Step 2: Click on Save.
    Log    pre-action
    Click Save
    # Step 2.1 (expected result 1): not built
    # Step 3: Verify the banner.
    Run Keyword And Warn On Failure    Verify Banner
    # Step 4: Read the "price".
    ${READ_PRICE}=    Read Price
    # Step 5: Click on Next.
    Click Next

*** Keywords ***
Open Application
    No Operation
Click Save
    No Operation
Verify Banner
    Fail    banner not shown
Read Price
    Fail    Element not found: \\#price
    RETURN    x
Click Next
    No Operation
"""

    PARTS = [
        {"step": 1, "keyword": "Open Application", "lines": ["    # Step 1: Open the application."]},
        {"step": 2, "keyword": "Click Save", "lines": ["    # Step 2: Click on Save.", "    Log    pre-action"]},
        {"step": 3, "keyword": None, "lines": ["    # Step 2.1 (expected result 1): not built"]},
        {"step": 4, "keyword": "Verify Banner", "lines": ["    # Step 3: Verify the banner."], "soft": True},
        {"step": 5, "keyword": "Read Price", "lines": ["    # Step 4: Read the \"price\"."], "assign": "READ_PRICE"},
        {"step": 6, "keyword": "Click Next", "lines": ["    # Step 5: Click on Next."]},
    ]

    def run_suite(self):
        import robot
        from robot.api import ExecutionResult

        folder = Path(tempfile.mkdtemp())
        (folder / "steps.robot").write_text(self.SUITE, encoding="utf-8")
        robot.run(str(folder / "steps.robot"), outputdir=str(folder), log="NONE", report="NONE",
                  stdout=open(os.devnull, "w"), stderr=open(os.devnull, "w"))
        (folder / "suite.parts.json").write_text(json.dumps({"steps": self.PARTS}), encoding="utf-8")
        return ExecutionResult(str(folder / "output.xml")).suite, folder / "suite.parts.json"

    def test_each_step_gets_its_result(self):
        import orchestrator

        suite, parts = self.run_suite()
        robot_report = orchestrator.robot_report(suite, parts, "live", "log.html")
        results = {r["step"]: (r["status"], r["message"]) for r in robot_report["steps"]}

        self.assertEqual(robot_report["result"], "FAIL")
        self.assertEqual(results[1], ("PASS", ""))
        self.assertEqual(results[2], ("PASS", ""))                                 # pre-action + keyword
        self.assertEqual(results[3], ("NOT BUILT", ""))
        self.assertEqual(results[4], ("WARN", "banner not shown"))                 # a soft check
        self.assertEqual(results[5], ("FAIL", "Element not found: #price"))
        self.assertEqual(results[6], ("NOT RUN", ""))

    def test_calls_added_around_a_step_are_its_own(self):
        # The published test reads data before a call (the publisher) and captures evidence
        # after one (added by hand): counting the parts' lines would shift every later step.
        import orchestrator

        self.SUITE = self.SUITE.replace("    Click Save\n", "    Click Save\n    Log    evidence captured by hand\n") \
                               .replace("    Click Next\n", "    ${next}=    Set Variable    data\n    Click Next\n") \
                               .replace("Click Next\n    No Operation", "Click Next\n    Fail    no next button")
        suite, parts = self.run_suite()
        results = {r["step"]: (r["status"], r["message"]) for r in orchestrator.robot_report(suite, parts, "live",
                                                                                            "log.html")["steps"]}
        self.assertEqual(results[2], ("PASS", ""))
        self.assertEqual(results[5], ("FAIL", "Element not found: #price"))
        self.assertEqual(results[6], ("NOT RUN", ""))       # not the hand-added call's PASS

    def test_failure_names_the_step_and_what_locate_said(self):
        import orchestrator

        suite, parts = self.run_suite()
        diagnosis = {"fix_in": "scan", "cause": "element is not in the scans"}
        report = {
            "run_result": orchestrator.robot_report(suite, parts, "live", "log.html"),
            "steps": [{"step": n, "label": label, "status": status, "diagnosis": diagnosis if n == 5 else None}
                      for n, label, status in ((1, "1", "MATCH"), (2, "2", "MATCH"), (3, "2.1", "MATCH"),
                                               (4, "3", "MATCH"), (5, "4", "NO_MATCH"), (6, "5", "MATCH"))],
        }
        orchestrator.add_run_results(report)

        failure = report["run_result"]["failure"]
        self.assertEqual((failure["label"], failure["at"], failure["located"]), ("4", "keyword", "NO_MATCH"))
        self.assertEqual(failure["diagnosis"], diagnosis)
        self.assertEqual([s["run"] for s in report["steps"]], ["PASS", "PASS", "NOT BUILT", "WARN", "FAIL", "NOT RUN"])
        self.assertEqual(report["run_result"]["step_counts"], {"PASS": 2, "NOT BUILT": 1, "WARN": 1, "FAIL": 1, "NOT RUN": 1})

    def test_a_step_inside_a_task_gets_the_tasks_result(self):
        import orchestrator

        # Step 3 has no call of its own: it is part of the task keyword Read Price, called at step 5.
        parts = [dict(part) for part in self.PARTS]
        parts[2] = dict(parts[2], task="Read Price")
        parts[4] = dict(parts[4], task="Read Price")
        suite, parts_file = self.run_suite()
        parts_file.write_text(json.dumps({"steps": parts}), encoding="utf-8")
        report = {
            "run_result": orchestrator.robot_report(suite, parts_file, "live", "log.html"),
            "steps": [{"step": n, "label": str(n), "status": "MATCH"} for n in range(1, 7)],
        }
        orchestrator.add_run_results(report)

        self.assertEqual([s["run"] for s in report["steps"]], ["PASS", "PASS", "FAIL", "WARN", "FAIL", "NOT RUN"])
        self.assertEqual(report["steps"][2]["run_in"], "Read Price")
        self.assertEqual(report["run_result"]["failure"]["step"], 5)          # the task's call, not the step inside it

    def test_a_task_that_failed_names_the_step_whose_keyword_failed_inside_it(self):
        import orchestrator

        # Fill Form (steps 2-5) calls its steps' keywords; the second Click Next (step 5) fails, not the task's steps.
        self.SUITE = """*** Test Cases ***
Steps
    # Step 1: Open the application.
    Open Application
    # Step 2: Enter the name.
    # Step 3: Pick the size.
    # Step 4: Click Next.
    # Step 5: Click Next again.
    Fill Form
    # Step 6: Verify the end.
    Open Application

*** Keywords ***
Open Application
    No Operation
Fill Form
    Enter Name
    Pick Size
    Click Next    ok
    Click Next    fail
Enter Name
    No Operation
Pick Size
    No Operation
Click Next
    [Arguments]    ${how}
    Should Be Equal    ${how}    ok    no next page
"""
        self.PARTS = [
            {"step": 1, "keyword": "Open Application", "lines": ["    # Step 1: Open the application."]},
            *[{"step": n, "keyword": None, "task": "Fill Form", "lines": [f"    # Step {n}: x"]} for n in (2, 3, 4)],
            {"step": 5, "keyword": "Fill Form", "task": "Fill Form", "lines": ["    # Step 5: Click Next again."]},
            {"step": 6, "keyword": "Open Application", "lines": ["    # Step 6: Verify the end."]},
        ]
        suite, parts_file = self.run_suite()
        flow = {"name": "Fill Form", "lines": ["    Enter Name"],
                "ops": [{"op": "call", "args": [{"text": t}]} for t in ("Enter Name", "Pick Size", "Click Next",
                                                                         "Click Next")]}
        parts_file.write_text(json.dumps({"keywords": [flow], "steps": self.PARTS}), encoding="utf-8")
        report = {
            "run_result": orchestrator.robot_report(suite, parts_file, "live", "log.html"),
            "steps": [{"step": n, "label": str(n), "status": "MATCH"} for n in range(1, 7)],
        }
        orchestrator.add_run_results(report)

        self.assertEqual([s["run"] for s in report["steps"]], ["PASS", "PASS", "PASS", "PASS", "FAIL", "NOT RUN"])
        self.assertEqual((report["run_result"]["failure"]["step"], report["run_result"]["failure"]["keyword"]),
                         (5, "Click Next"))

        # The first call failing instead: step 2 fails, the task's other steps did not run.
        self.SUITE = self.SUITE.replace("Enter Name\n    No Operation", "Enter Name\n    Fail    no name field")
        suite, _ = self.run_suite()
        parts_file.write_text(json.dumps({"keywords": [flow], "steps": self.PARTS}), encoding="utf-8")
        report["run_result"] = orchestrator.robot_report(suite, parts_file, "live", "log.html")
        orchestrator.add_run_results(report)
        self.assertEqual([s["run"] for s in report["steps"]], ["PASS", "FAIL", "NOT RUN", "NOT RUN", "NOT RUN",
                                                               "NOT RUN"])
        self.assertEqual(report["steps"][1]["run_message"], "no name field")
        self.assertEqual(report["run_result"]["failure"]["step"], 2)

    def test_no_result_is_an_error(self):
        import orchestrator

        self.assertEqual(orchestrator.robot_report(None, Path("none.json"), "live", "log.html")["result"], "ERROR")


class FallbackSelectors(unittest.TestCase):
    """The locator files' fallbacks: an element's other stable unique selectors (robot_generator.py)."""

    SELECTORS = [
        {"selector": "#size7", "kind": "id", "unique": True},
        {"selector": 'role=link[name="7"s]', "kind": "role", "unique": True},
        {"selector": '[data-size="7"]', "kind": "data", "unique": True},
        {"selector": '[aria-label="Size 7"]', "kind": "aria-label", "unique": True},
        {"selector": "a.size", "kind": "class", "unique": True},              # weaker than a role selector
        {"selector": "#sizes > a:nth-of-type(3)", "kind": "css-path", "unique": True},
        {"selector": "xpath=//a[3]", "kind": "xpath", "unique": True},
        {"selector": "a.swatch", "kind": "class", "unique": False},
        {"selector": '[data-x="1"]', "kind": "data-low", "unique": True},     # no known kind
    ]

    def test_stable_ones_besides_the_primary_most_stable_first(self):
        element = {"selectors": self.SELECTORS}
        self.assertEqual(generator.fallback_selectors([element], "#size7"),
                         ['role=link[name="7"s]', '[data-size="7"]', '[aria-label="Size 7"]'])

    def test_a_keyword_on_several_elements_keeps_the_ones_they_share(self):
        one = {"selectors": self.SELECTORS}
        two = {"selectors": [{"selector": "#size7", "kind": "id", "unique": True},
                             {"selector": '[aria-label="Size 7"]', "kind": "aria-label", "unique": True}]}
        self.assertEqual(generator.fallback_selectors([one, two], "#size7"), ['[aria-label="Size 7"]'])

    def test_a_name_contains_twin_of_the_exact_name_matches_the_whole_name(self):
        # role=link[name=/Applications/i] also matches "Applications needing review": all fallbacks are tried at once.
        link = {"selectors": [{"selector": 'role=link[name="Applications"s]', "kind": "role", "unique": True},
                              {"selector": '[data-testid="nav-applications"]', "kind": "testid", "unique": True},
                              {"selector": "role=link[name=/Applications/i]", "kind": "role", "unique": True}]}
        self.assertEqual(generator.fallback_selectors([link], 'role=link[name="Applications"s]'),
                         ['[data-testid="nav-applications"]', "role=link[name=/^Applications$/i]"])
        # Without the exact one, the "name contains" selector stays a fallback.
        loose = {"selectors": [link["selectors"][1], link["selectors"][2]]}
        self.assertIn("role=link[name=/Applications/i]",
                      generator.fallback_selectors([loose], '[data-testid="nav-applications"]'))

    def test_steps_on_unrelated_elements_get_a_keyword_each(self):
        suggestion = {"selectors": [{"selector": 'role=option[name="Footwear Canvas Sneakers"]', "kind": "role", "unique": True}]}
        heading = {"selectors": [{"selector": 'role=heading[name="Canvas Sneakers"s]', "kind": "role", "unique": True}]}
        same = {"selectors": [{"selector": 'role=heading[name="Canvas Sneakers"s]', "kind": "role", "unique": True}]}
        steps = [{"step": n, "capability": "Verify Product Name", "status": generator.LOCATED, "action_type": "VERIFY",
                  "element": e} for n, e in ((1, suggestion), (2, heading), (3, same))]
        declared, pages = {"verify product name": ["product_name"]}, {"verify product name": "Home"}
        generator.split_unshared(steps, declared, pages)
        self.assertEqual([s["capability"] for s in steps],
                         ["Verify Product Name", "Verify Product Name Heading", "Verify Product Name Heading"])
        self.assertEqual(declared["verify product name heading"], ["product_name"])
        self.assertEqual(pages["verify product name heading"], "Home")

    def test_headings_in_the_same_place_on_two_pages_are_not_one_control(self):
        # Each page of a wizard has its heading at the same path: only a position in common.
        def heading(text, page):
            return {"selectors": [{"selector": f'role=heading[name="{text}"s]', "kind": "role", "unique": True},
                                  {"selector": f'[data-step="{page}"] header > h2', "kind": "anchored", "unique": True},
                                  {"selector": "main > section > header > h2", "kind": "css-path", "unique": True},
                                  {"selector": "xpath=//main[1]/section[1]/header[1]/h2[1]", "kind": "xpath",
                                   "unique": True}]}
        steps = [{"step": n, "capability": "Verify Shown", "status": generator.LOCATED, "action_type": "VERIFY",
                  "element": heading(text, page)} for n, text, page in ((2, "Choose your items", "products"),
                                                                         (31, "Set up online portal", "online"))]
        generator.split_unshared(steps, {"verify shown": ["shown"]}, {})
        # Named from what the heading shows, never from an attribute's value (NEW-126).
        self.assertEqual([s["capability"] for s in steps], ["Verify Shown", "Verify Shown Online Portal"])

    def test_a_second_control_of_one_name_is_told_apart_by_the_steps_words_never_its_test_id(self):
        # NEW-126: "in the confirmation dialog", not "save-changes-confirm-confirm" or a number.
        def button(testid):
            return {"key": testid, "text": "Save changes", "selectors": [
                {"selector": f'[data-testid="{testid}"]', "kind": "testid", "unique": True}]}
        steps = [{"step": 14, "capability": "Click Save Changes", "status": generator.LOCATED, "action_type": "CLICK",
                  "description": 'Click on the "Save changes" button in the changes section', "element": button("submit")},
                 {"step": 15, "capability": "Click Save Changes", "status": generator.LOCATED, "action_type": "CLICK",
                  "description": 'Click on the "Save changes" button in the confirmation dialog',
                  "element": button("holds-confirm-x9f3a2b1c")}]
        generator.split_unshared(steps, {}, {})
        self.assertEqual([s["capability"] for s in steps],
                         ["Click Save Changes", "Click Save Changes Confirmation Dialog"])

    def test_a_step_with_no_element_never_uses_another_steps_keyword(self):
        heading = {"selectors": [{"selector": 'role=heading[name="Choose your items"s]', "kind": "role",
                                  "unique": True}]}
        steps = [{"step": 2, "capability": "Verify Shown", "status": generator.LOCATED, "action_type": "VERIFY",
                  "element": heading},
                 {"step": 31, "capability": "Verify Shown", "status": "NO_MATCH", "action_type": "VERIFY"},
                 {"step": 40, "capability": "Verify Shown", "status": "NO_MATCH", "action_type": "VERIFY"}]
        generator.split_unshared(steps, {"verify shown": ["shown"]}, {})
        self.assertEqual([s["capability"] for s in steps], ["Verify Shown", "Verify Shown Not Located", "Verify Shown Not Located"])

    def test_a_value_template_keyword_keeps_its_steps_with_no_element(self):
        # The keyword finds its element from the value: another value's step is served by it.
        link = {"tag": "a", "selectors": [{"selector": 'role=link[name="Shoes"s]', "kind": "role", "unique": True}]}
        steps = [{"step": 1, "capability": "Click Category", "status": generator.LOCATED, "action_type": "CLICK",
                  "data_value": "Shoes", "element": link},
                 {"step": 2, "capability": "Click Category", "status": "NO_MATCH", "action_type": "CLICK",
                  "data_value": "Hats"}]
        generator.split_unshared(steps, {"click category": ["category"]}, {})
        self.assertEqual([s["capability"] for s in steps], ["Click Category", "Click Category"])

    def test_in_the_suite_parts(self):
        locators = generator.Locators()
        locators.variable({"key": "size7Link"}, "#size7", fallbacks=['[data-size="7"]'])
        locators.variable({"key": "other"}, "#other")
        self.assertEqual(locators.fallbacks, {"#size7": ['[data-size="7"]']})


class ADataValueInAPopup(unittest.TestCase):
    """The table's "Confirm" opens a dialog whose own button is "Confirm": the dialog step's template searches the dialog."""

    PAGE = ('<table><tr><td>Raise limits</td><td><button onclick="document.getElementById(\'d\').hidden=false">'
            'Confirm</button></td></tr></table><div class="backdrop" id="d" hidden style="position:fixed;inset:0;'
            'background:#0004"><div role="dialog" aria-label="Confirm request"><button '
            'onclick="document.title=\'confirmed\'">Confirm</button></div></div>')

    def selector(self, place, section_role):
        import model_builder
        element = {"key": "confirmButton", "tag": "button", "role": "button", "text": "Confirm",
                   "accessible_name": "Confirm", "section": {"role": section_role},
                   "selectors": [{"selector": 'role=button[name="Confirm"s]', "kind": "role", "unique": False}]}
        step = {"step": 9, "description": f"Click on the ||Confirm|| button in the {place}", "action": "Click",
                "action_type": "CLICK", "status": generator.LOCATED, "element": element, "data_value": "Confirm"}
        locators = generator.Locators()
        model_builder.keyword_ops("CLICK", [step], ["button"], locators, [])
        return next(iter(locators.by_selector))

    def test_the_dialog_steps_template_searches_the_dialog_only(self):
        dialog = self.selector("confirmation dialog", "dialog")
        table = self.selector("changes table", "main")
        self.assertTrue(dialog.startswith(generator.DIALOG_SCOPE + " >> role=button"), dialog)
        self.assertTrue(table.startswith("role=button"), table)

    def test_the_template_check_reads_the_scoped_template_as_the_button(self):
        import template_check
        pattern = template_check.template_pattern(self.selector("confirmation dialog", "dialog"))
        self.assertEqual(pattern.match('role=button[name="Confirm"s]').groups(), ("Confirm",))
        self.assertTrue(template_check.SCOPE.match(generator.DIALOG_SCOPE + " >> x"), "the same scope as the generator's")

    def test_in_a_browser_it_clicks_the_dialogs_button_not_the_one_behind(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright for Python is not installed")
        selector = self.selector("confirmation dialog", "dialog").replace("${button}", "Confirm")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content(f"<html><head><title>t</title></head><body>{self.PAGE}</body></html>")
                page.get_by_role("button", name="Confirm").first.click()
                page.locator(selector).click(timeout=3000)
                self.assertEqual(page.title(), "confirmed")
            finally:
                browser.close()


class ValueChecksAndTheOpenedAddress(unittest.TestCase):
    """A value check with no element is checked beside its label; the test opens the address its Open step names."""

    def verify(self, description, value):
        return {"step": 25, "description": description, "action": "Verify", "action_type": "VERIFY",
                "expected_value": value}

    def test_the_words_naming_a_checked_value_are_its_label(self):
        self.assertEqual(locator.page_text_label(self.verify("Verify the Total to collect is ||$2,750.00||",
                                                             "$2,750.00")), ["total", "collect"])
        self.assertEqual(locator.page_text_label(self.verify('Verify the order total equals "$12.00"', "$12.00")),
                         ["order", "total"])
        self.assertEqual(locator.page_text_label(self.verify('Verify "Order placed" is shown', "Order placed")), [])

    def page_text_ops(self, label):
        import model_builder
        step = {**self.verify("Verify the Total to collect is ||$2,750.00||", "$2,750.00"),
                "status": generator.PAGE_TEXT, "page_label": label}
        ops, _ = model_builder.keyword_ops("VERIFY", [step], ["total_to_collect"], generator.Locators(), [])
        return ops

    def test_a_value_check_with_no_element_is_checked_beside_its_label(self):
        (op,) = self.page_text_ops(["total", "collect"])
        parts = op["args"][0]["raw"]
        # NEW-270: the check records expected and found; the locator holds no value, the value is the argument.
        self.assertEqual(op["op"], "text_should_contain")
        self.assertTrue(parts[0]["text"].startswith("xpath=//*[contains("))
        self.assertIn("'collect') and not(*[", parts[0]["text"])
        self.assertIn("ancestor-or-self::*[position()<=2]", parts[0]["text"])
        self.assertEqual(len(parts), 1)
        self.assertEqual(op["args"][1], {"var": "total_to_collect"})

    def test_a_value_check_naming_nothing_else_is_checked_anywhere(self):
        (op,) = self.page_text_ops([])
        self.assertEqual(op["op"], "text_should_contain")
        self.assertEqual(op["args"][0]["raw"], [{"text": "xpath=//body"}], "the page, no value in the locator")
        self.assertEqual(op["args"][1], {"var": "total_to_collect"})

    def test_the_test_opens_the_address_its_open_step_names(self):
        plan = {"steps": [{"step": 1, "label": "1", "action_type": "OPEN",
                           "description": 'Open the application "http://localhost:5173/apply/status"'}]}
        scanned = {"metadata": {"sources": [{"url": "http://localhost:5173/apply/status?reference=APP-1", "scan": 1}]}}
        self.assertEqual(generator.application_url({}, plan, scanned),
                         ("http://localhost:5173/apply/status", "Open step 1"))
        # Without one: the scanned page's address, not that crawl's data in its query.
        self.assertEqual(generator.application_url({}, {"steps": []}, scanned)[0], "http://localhost:5173/apply/status")


class ClickSettlesAndUncovers(unittest.TestCase):
    """
    The generated click (robot_generator CLICK_AS_USER and its page
    scripts): a popup on top that the crawl closed too is closed with that
    control; after the click the page settles as the crawler lets it.
    """

    # A cookie banner over the bag button; the size choice updates the page
    # after a slow call (a fake fetch: no network) - Add only works after it.
    PAGE = """<html><body style="margin:0">
      <div id="mini" style="position:fixed;top:0;right:0;width:300px;height:400px;background:#eee">
        <button id="close-mini" aria-label="Close">x</button>
        <button id="view" style="position:absolute;bottom:20px;left:20px">View bag</button>
      </div>
      <div id="banner" style="position:fixed;bottom:0;left:0;right:0;height:120px;background:#333">
        <span>We use cookies</span><button onclick="document.getElementById('banner').remove()">Accept All Cookies</button>
      </div>
      <button id="under" style="position:fixed;top:50px;left:50px">Under the veil</button>
      <div id="veil" style="position:fixed;top:0;left:0;width:200px;height:200px;background:#999">a veil</div>
      <button id="size" style="position:fixed;top:300px;left:20px"
        onclick="fetch('/variant').then(() => { const d = document.createElement('div'); d.id = 'ready'; document.body.appendChild(d); })">7</button>
      <script>window.fetch = () => new Promise((resolve) => setTimeout(() => resolve(1), 1200));</script>
    </body></html>"""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 800, "height": 500})
        self.page.set_content(self.PAGE)
        self.page.evaluate("() => { const v = document.getElementById('view'); v.style.top = '330px'; v.style.bottom = ''; }")

    def tearDown(self):
        self.page.close()

    def uncover(self, selector, names):
        return self.page.locator(selector).evaluate(generator.UNCOVER_SCRIPT, names)

    def test_a_popup_on_top_is_closed_with_the_control_the_crawl_closed_it_with(self):
        # The banner covers the bag button; its "Accept All Cookies" is known.
        self.page.evaluate("() => { document.getElementById('view').style.top = '420px'; }")
        self.assertEqual(self.uncover("#view", ["close", "accept all cookies"]), "accept all cookies")
        self.assertEqual(self.page.locator("#banner").count(), 0)
        self.assertEqual(self.page.locator("#mini").count(), 1)       # the popup the element is in stays

    def test_nothing_is_closed_without_a_known_control_or_inside_the_elements_own_popup(self):
        self.assertEqual(self.uncover("#under", ["accept all cookies"]), "")    # the veil has no known control
        self.assertEqual(self.uncover("#view", ["close"]), "")                 # #view is not covered
        self.assertEqual(self.page.locator("#mini").count(), 1)
        self.page.evaluate("() => { document.getElementById('view').style.top = '420px'; }")
        self.assertEqual(self.uncover("#view", ["close"]), "")                 # the banner's control is not known
        self.assertEqual(self.page.locator("#banner").count(), 1)

    def test_the_click_waits_for_the_calls_it_started_and_the_page_to_settle(self):
        mark = self.page.evaluate(generator.MARK_SCRIPT)
        self.page.locator("#size").click()
        waited = self.page.evaluate(generator.settle_script(), mark)
        self.assertEqual(self.page.locator("#ready").count(), 1)
        self.assertGreaterEqual(waited, 1200)
        # Nothing started: the DOM quiet time only.
        self.assertLess(self.page.evaluate(generator.settle_script(), self.page.evaluate(generator.MARK_SCRIPT)), 1200)

    def test_the_robot_keyword_closes_the_banner_and_waits(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "page.html").write_text(self.PAGE.replace(
                "<html>", "<html><style>#view{top:420px !important}</style>"), encoding="utf-8")
            (folder / "common.resource").write_text(runtime_resource(["accept all cookies"]), encoding="utf-8")
            (folder / "click.robot").write_text("\n".join([
                "*** Settings ***",
                "Resource    common.resource",
                "",
                "*** Test Cases ***",
                "Click Through A Banner And Wait",
                "    New Browser    chromium    headless=${True}",
                "    New Context    viewport={'width': 800, 'height': 500}",
                f"    New Page    {(folder / 'page.html').as_uri()}",
                "    Click As User    id=view",
                "    Get Element Count    id=banner    ==    0",
                "    Click As User    id=size",
                "    Get Element Count    id=ready    ==    1",
                "",
            ]), encoding="utf-8")
            # The Browser library's own headless shell path is too long in a deep
            # project folder on Windows: Playwright's shared browsers (readme).
            env = dict(os.environ)
            shared = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if "PLAYWRIGHT_BROWSERS_PATH" not in env and shared.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
            run = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(folder), "click.robot"],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", timeout=300, env=env)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:])

    # A wide button whose centre and end are under a chat bubble (fixed,
    # not a popup the crawl closed): its left part still shows.
    BUBBLE = """<html><body style="margin:0">
      <button id="wide" style="position:fixed;left:20px;top:200px;width:400px;height:40px"
        onclick="document.body.insertAdjacentHTML('beforeend', '<p id=done>done</p>')">View Bag &amp; Checkout</button>
      <div id="bubble" style="position:fixed;left:180px;top:150px;width:300px;height:140px;background:#fff">
        Hello! Is there anything I can help with?</div></body></html>"""

    def test_a_click_reaches_the_part_of_the_element_that_shows(self):
        self.page.set_content(self.BUBBLE)
        spot = self.page.locator("#wide").evaluate(generator.SPOT_SCRIPT)

        self.assertEqual(spot["cover"], "part")
        self.assertLess(spot["x"], 180)                          # left of the bubble, on the button
        hit = self.page.evaluate("([x, y]) => document.elementFromPoint(x, y).id", [spot["x"], spot["y"]])
        self.assertEqual(hit, "wide")

    def test_the_robot_click_goes_to_the_part_that_shows(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "page.html").write_text(self.BUBBLE, encoding="utf-8")
            (folder / "common.resource").write_text(runtime_resource(["accept all cookies"]), encoding="utf-8")
            (folder / "bubble.robot").write_text("\n".join([
                "*** Settings ***",
                "Resource    common.resource",
                "",
                "*** Test Cases ***",
                "Click Beside A Chat Bubble",
                "    New Browser    chromium    headless=${True}",
                "    New Context    viewport={'width': 800, 'height': 500}",
                f"    New Page    {(folder / 'page.html').as_uri()}",
                "    Set Browser Timeout    5s",
                "    Click As User    id=wide",
                "    Get Element Count    id=done    ==    1",
                "",
            ]), encoding="utf-8")
            env = dict(os.environ)
            env.pop("PYTHONIOENCODING", None)
            shared = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if "PLAYWRIGHT_BROWSERS_PATH" not in env and shared.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
            run = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(folder), "bubble.robot"],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=300, env=env)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:])

    def test_a_styled_checkbox_under_its_label_is_set_as_a_user_does(self):
        import subprocess
        # Far down a page that scrolls smoothly: the spot is measured after the scroll.
        page = """<html style="scroll-behavior:smooth"><body style="margin:0">
          <div style="height:2500px">Top of the page</div>
          <div style="position:relative;left:20px;top:20px;height:600px">
            <input type="checkbox" id="touch" checked style="position:absolute;left:0;top:0;width:18px;height:18px">
            <label for="touch" style="position:absolute;left:-4px;top:-4px;padding:4px 4px 4px 30px;
              background:rgba(255,255,255,0.01)">Stay in touch</label></div></body></html>"""
        self.assertEqual(generator.ELEMENT_KEYWORDS["UNCHECK"], generator.UNCHECK_KEYWORD)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "page.html").write_text(page, encoding="utf-8")
            (folder / "common.resource").write_text(runtime_resource([]), encoding="utf-8")
            (folder / "box.robot").write_text("\n".join([
                "*** Settings ***",
                "Resource    common.resource",
                "",
                "*** Test Cases ***",
                "Uncheck Under Its Label",
                "    New Browser    chromium    headless=${True}",
                f"    New Page    {(folder / 'page.html').as_uri()}",
                "    Set Browser Timeout    5s",
                "    Uncheck As User    id=touch",
                "    Uncheck As User    id=touch",                       # unchecked already: not toggled back
                "    Get Checkbox State    id=touch    ==    unchecked",
                "    Check As User    id=touch",
                "    Get Checkbox State    id=touch    ==    checked",
                "",
            ]), encoding="utf-8")
            env = dict(os.environ)
            env.pop("PYTHONIOENCODING", None)
            shared = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if "PLAYWRIGHT_BROWSERS_PATH" not in env and shared.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
            run = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(folder), "box.robot"],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=300, env=env)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:])

    def test_a_checkbox_whose_label_ignores_the_click_is_set_with_space(self):
        import subprocess
        # The label's own handler cancels the click (the box does not change):
        # Space on the box still sets it, as for a keyboard user.
        page = """<html><body style="margin:0">
          <div style="position:relative;left:20px;top:20px">
            <input type="checkbox" id="touch" checked style="position:absolute;left:0;top:0;width:300px;height:30px">
            <label for="touch" onclick="event.preventDefault()" style="position:absolute;left:0;top:0;width:300px;
              height:30px;background:rgba(255,255,255,0.01)">Stay in touch</label></div></body></html>"""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "page.html").write_text(page, encoding="utf-8")
            (folder / "common.resource").write_text(runtime_resource([]), encoding="utf-8")
            (folder / "box.robot").write_text("\n".join([
                "*** Settings ***",
                "Resource    common.resource",
                "",
                "*** Test Cases ***",
                "Uncheck When The Label Ignores The Click",
                "    New Browser    chromium    headless=${True}",
                f"    New Page    {(folder / 'page.html').as_uri()}",
                "    Set Browser Timeout    5s",
                "    Uncheck As User    id=touch",
                "    Check As User    id=touch",
                "",
            ]), encoding="utf-8")
            env = dict(os.environ)
            env.pop("PYTHONIOENCODING", None)
            shared = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if "PLAYWRIGHT_BROWSERS_PATH" not in env and shared.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
            run = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(folder), "box.robot"],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=300, env=env)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:])

    def test_an_evidenced_pre_action_runs_only_while_the_element_is_not_shown(self):
        opener, usd = element("countryButton", text="Country"), element("usdOption", text="USD")
        located = {"step": 6, "status": generator.LOCATED, "element": usd, "pre_actions": [
            {"key": "countryButton", "method": "aria-expanded"},
            {"key": "countryButton", "method": "model"}]}
        lines = generator.pre_action_lines(located, {"countryButton": opener, "usdOption": usd},
                                           generator.Locators())

        self.assertEqual(lines, ["    Reveal For    ${COUNTRY_BUTTON}    ${USD_OPTION}"])
        # A model guess is not written, not even as a comment: a note of the build's report (RUL-11).
        import model_builder
        notes = model_builder.pre_action_notes(located, {"countryButton": opener, "usdOption": usd})
        self.assertEqual(len(notes), 1)
        self.assertIn("unverified pre-action (model)", notes[0])
        self.assertIn(generator.REVEAL_KEYWORD, generator.CLICK_AS_USER)        # every suite has the keyword

    def test_the_robot_reveal_keyword_leaves_an_open_dropdown_open(self):
        import subprocess
        page = """<html><body>
          <button id="opener" onclick="const l = document.getElementById('list'); l.hidden = !l.hidden">Country</button>
          <ul id="list" hidden><li id="usd">USD</li></ul></body></html>"""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "page.html").write_text(page, encoding="utf-8")
            (folder / "common.resource").write_text(runtime_resource([]), encoding="utf-8")
            (folder / "reveal.robot").write_text("\n".join([
                "*** Settings ***",
                "Resource    common.resource",
                "",
                "*** Test Cases ***",
                "Open Only When Hidden",
                "    New Browser    chromium    headless=${True}",
                f"    New Page    {(folder / 'page.html').as_uri()}",
                "    Reveal For    id=opener    id=usd",
                "    Get Element States    id=usd    contains    visible",
                "    Reveal For    id=opener    id=usd",
                "    Get Element States    id=usd    contains    visible",     # still open: not toggled shut
                "",
            ]), encoding="utf-8")
            env = dict(os.environ)
            env.pop("PYTHONIOENCODING", None)
            shared = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
            if "PLAYWRIGHT_BROWSERS_PATH" not in env and shared.is_dir():
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(shared)
            run = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(folder), "reveal.robot"],
                                 cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 timeout=300, env=env)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:])

    def test_publishers_write_the_crawls_popup_controls(self):
        import framework_publisher
        from publish_paths import collect_overlays
        with tempfile.TemporaryDirectory() as tmp:
            generated = Path(tmp)
            for test, controls in (("a", ["accept all cookies", "close"]), ("b", ["close", "no thanks"]), ("c", None)):
                (generated / test).mkdir()
                if controls is not None:
                    (generated / test / generator.POPUPS_FILE).write_text(json.dumps({"controls": controls}),
                                                                          encoding="utf-8")
            overlays = collect_overlays(generated, ["a", "b", "c"])
        self.assertEqual(overlays, ["accept all cookies", "close", "no thanks"])
        self.assertIn("@{OVERLAY_CONTROLS}    accept all cookies    close    no thanks",
                      framework_publisher.render_app_resource("Shop", [], overlays))
        self.assertIn("@{OVERLAY_CONTROLS}    @{EMPTY}", framework_publisher.render_app_resource("Shop", []))


class EnvFile(unittest.TestCase):
    """The project's .env (qe_common.load_env_file): local secrets, filling in what the environment lacks."""

    def test_values_fill_in_and_the_environment_wins(self):
        from qe_common import load_env_file
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("\n".join([
                "# a comment", "", "SHOP_LOGINPASSWORD=s3cret", 'QUOTED="two words"', "export LATER='x y'",
                "EMPTY=", "SET_ALREADY=from file", "no equals sign",
            ]), encoding="utf-8")
            environ = {"SET_ALREADY": "from terminal"}
            names = load_env_file(env_file, environ)
        self.assertEqual(names, ["SHOP_LOGINPASSWORD", "QUOTED", "LATER"])
        self.assertEqual(environ, {"SET_ALREADY": "from terminal", "SHOP_LOGINPASSWORD": "s3cret",
                                   "QUOTED": "two words", "LATER": "x y"})
        self.assertEqual(load_env_file(Path(tmp) / "missing.env", {}), [])

    def test_a_tracked_env_file_is_not_read(self):
        import subprocess
        from qe_common import load_env_file
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            env_file = Path(tmp) / ".env"
            env_file.write_text("SHOP_LOGINPASSWORD=s3cret\n", encoding="utf-8")
            environ = {}
            with self.assertRaises(ValueError):
                load_env_file(env_file, environ)
            self.assertEqual(environ, {})
            (Path(tmp) / ".gitignore").write_text(".env\n", encoding="utf-8")
            self.assertEqual(load_env_file(env_file, environ), ["SHOP_LOGINPASSWORD"])


class SecretsFileReadableWarning(unittest.TestCase):
    """SEC-115: with no git, one plain warning when other users can read a secrets file; never a refusal."""

    def setUp(self):
        import qe_common
        qe_common._WARNED_READABLE.clear()

    def run_load(self, windows, icacls_out=None, mode=0o644):
        import io
        from unittest import mock
        import qe_common
        err = io.StringIO()
        if icacls_out is None:
            icacls = mock.Mock(side_effect=FileNotFoundError())      # no icacls on this machine
        else:
            icacls = mock.Mock(return_value=mock.Mock(stdout=icacls_out))
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("NOGIT_SECRET=hunter2value\n", encoding="utf-8")
            with mock.patch.object(qe_common, "_WINDOWS", windows), \
                 mock.patch.object(qe_common.os, "stat", return_value=mock.Mock(st_mode=0o100000 | mode)), \
                 mock.patch("subprocess.run", icacls), \
                 mock.patch.object(qe_common.sys, "stderr", err):
                names = qe_common.load_env_file(env_file, {})
                qe_common.load_env_file(env_file, {})   # a second load: no second warning
        self.assertEqual(names, ["NOGIT_SECRET"])
        self.assertNotIn("hunter2value", err.getvalue())
        return err.getvalue()

    def test_posix_group_or_world_readable_warns_once(self):
        text = self.run_load(False, mode=0o644)
        self.assertEqual(text.count("WARNING"), 1)
        self.assertIn(".env", text)

    def test_posix_private_file_is_silent(self):
        self.assertEqual(self.run_load(False, mode=0o600), "")

    def test_windows_everyone_or_users_warns(self):
        import qe_common
        for group in ("Everyone:(R)", r"BUILTIN\Users:(I)(RX)", r"NT AUTHORITY\Authenticated Users:(M)"):
            qe_common._WARNED_READABLE.clear()
            self.assertIn("WARNING", self.run_load(True, "C:\\x\\.env " + group + "\n\nSuccessfully processed"), group)

    def test_windows_own_account_deny_and_missing_icacls_are_silent(self):
        self.assertEqual(self.run_load(True, "C:\\x\\.env DOMAIN\\me:(F)\n"), "")
        self.assertEqual(self.run_load(True, "C:\\x\\.env Everyone:(DENY)(R)\n"), "")
        self.assertEqual(self.run_load(True, None), "")

    def test_crawler_no_git_path_warns_and_a_work_tree_does_not(self):
        import io
        from unittest import mock
        import crawler
        import qe_common
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("X=1\n", encoding="utf-8")
            with mock.patch.object(qe_common, "_readable_by_others", return_value=True), \
                 mock.patch.object(qe_common.sys, "stderr", err):
                self.assertIsNone(crawler._git_ignored(env_file))
                self.assertEqual(err.getvalue().count("WARNING"), 1)
                qe_common._WARNED_READABLE.clear()
                with mock.patch.object(qe_common, "in_git_work_tree", return_value=True):
                    qe_common.warn_secrets_file_readable(env_file)
        self.assertEqual(err.getvalue().count("WARNING"), 1)


class NoGitMode(unittest.TestCase):
    """SEC-115: a secrets file outside a git work tree is read without starting a git process; inside one the
    check still runs."""

    def test_no_git_folder_above_means_no_git_process(self):
        import subprocess
        from unittest import mock
        import crawler
        from qe_common import load_env_file
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("NOGIT_SECRET=1\n", encoding="utf-8")
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("git was started")), \
                 mock.patch("qe_common._readable_by_others", return_value=False):   # icacls is not git
                self.assertEqual(load_env_file(env_file, {}), ["NOGIT_SECRET"])
                self.assertIsNone(crawler._git_ignored(env_file))

    def test_inside_a_work_tree_git_is_still_asked(self):
        import subprocess
        import crawler
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            env_file = Path(tmp) / ".env"
            env_file.write_text("X=1\n", encoding="utf-8")
            self.assertIs(crawler._git_ignored(env_file), False)


class LocatorHealing(unittest.TestCase):
    """Resolve Locator uses an entry's fallback when its primary finds nothing (Libraries/Web/WebApps.py)."""

    class Browser:
        """Element counts per selector; `appear` adds counts after that many count calls (a page still loading)."""

        def __init__(self, counts, appear=None, after=0):
            self.counts, self.appear, self.after, self.calls = dict(counts), appear or {}, after, 0

        def get_element_count(self, selector):
            self.calls += 1
            if self.appear and self.calls > self.after:
                self.counts.update(self.appear)
            return self.counts.get(selector, 0)

    def library(self, browser):
        import importlib
        from qe_common import framework_dir
        if not (framework_dir() / "Libraries" / "Web" / "WebApps.py").is_file():
            self.skipTest(f"the framework folder {framework_dir()} has no Libraries/Web/WebApps.py (it lives outside "
                          "this repository)")
        sys.path.insert(0, str(framework_dir() / "Libraries" / "Web"))     # the framework's (agent/framework.json)
        webapps = importlib.import_module("WebApps")
        original = webapps.BuiltIn
        webapps.BuiltIn = lambda: type("B", (), {"get_library_instance": lambda self, name: browser})()
        self.addCleanup(setattr, webapps, "BuiltIn", original)
        warnings = []
        original_warn = webapps.logger.warn
        webapps.logger.warn = warnings.append
        self.addCleanup(setattr, webapps.logger, "warn", original_warn)
        library = webapps.WebApps.__new__(webapps.WebApps)
        library._apps, library._sessions = {}, {}
        library._pages = {"ShopPage": (Path("Shop.locators.json"), {
            "search": {"primary": "#search", "fallbacks": ['[name="q"]', "role=searchbox"]},
            "card": {"frame": [{"primary": "iframe#pay"}], "primary": "#card", "fallbacks": ['[aria-label="Card"]']},
            "size": {"primary": 'role=link[name="{{size}}"s]', "fallbacks": ['[data-size="{{size}}"]', "{{other}}"]},
            "plain": {"primary": "#plain"},
        })}
        return library, warnings

    def test_primary_found_or_healed(self):
        library, warnings = self.library(self.Browser({"#search": 1}))
        self.assertEqual(library.resolve_locator("ShopPage.search"), "#search")
        self.assertEqual(warnings, [])

        library, warnings = self.library(self.Browser({'[name="q"]': 2, "role=searchbox": 1}))
        self.assertEqual(library.resolve_locator("ShopPage.search"), "role=searchbox")   # the one finding exactly one
        self.assertTrue(warnings and "update the locator file" in warnings[0])

        library, _ = self.library(self.Browser({'iframe#pay >>> [aria-label="Card"]': 1}))
        self.assertEqual(library.resolve_locator("ShopPage.card"), 'iframe#pay >>> [aria-label="Card"]')

        library, _ = self.library(self.Browser({'[data-size="7"]': 1}))
        self.assertEqual(library.resolve_locator("ShopPage.size", size="7"), '[data-size="7"]')  # "{{other}}" left out

    def test_not_healed(self):
        browser = self.Browser({"role=searchbox": 1})
        library, warnings = self.library(browser)
        self.assertEqual(library.resolve_locator("ShopPage.search", heal=False), "#search")   # Web Should Not Be Visible
        self.assertEqual(library.resolve_locator("ShopPage.plain"), "#plain")                 # no fallbacks
        self.assertEqual(browser.calls, 0)                                                     # no page lookups
        self.assertEqual(library.resolve_locator("#raw"), "#raw")

        # Neither appears within heal_wait: the primary (the keyword then waits and fails as before).
        library, warnings = self.library(self.Browser({}))
        self.assertEqual(library.resolve_locator("ShopPage.search", heal_wait="0.3s"), "#search")
        self.assertEqual(warnings, [])

        # The page still loading: the fallback shows first, the primary a moment later - the primary, no warning.
        library, warnings = self.library(self.Browser({"role=searchbox": 1}, appear={"#search": 1}, after=3))
        self.assertEqual(library.resolve_locator("ShopPage.search"), "#search")
        self.assertEqual(warnings, [])


class DataTemplates(unittest.TestCase):
    """A data value's locator template (robot_generator.data_template): exact name, or the value inside a longer one."""

    def step(self, name, value, example=None):
        return {"element": {"key": "k", "tag": "a", "role": "link", "accessible_name": name,
                            "selectors": [{"selector": f'role=link[name="{name}"s]', "kind": "role", "unique": True}]},
                "data_value": value, "data_example": example}

    def test_a_name_that_is_the_value_is_matched_exactly(self):
        self.assertEqual(generator.data_template([self.step("Canvas Sneakers", "Canvas Sneakers")], "${product}"),
                         'role=link[name="${product}"s]')

    def test_a_card_link_named_by_image_brand_and_name_matches_the_value_inside_it(self):
        step = self.step("Canvas Sneakers Urbano Canvas Sneakers", "Canvas Sneakers",
                         example="canvas sneakers urbano canvas sneakers")
        template = generator.data_template([step], "${product}")
        self.assertEqual(template, "role=link[name=/${product_pattern}/i]")
        self.assertEqual(generator.pattern_lines(template, ["product"]),
                         ["    ${product_pattern}=    Evaluate    re.escape($product).replace('/', chr(92) + '/')"
                          "    modules=re"])

    def test_another_item_of_the_kind_stands_for_the_value_by_its_exact_name(self):
        step = self.step("Leather Loafers", "Canvas Sneakers", example="Leather Loafers")
        self.assertEqual(generator.data_template([step], "${product}"), 'role=link[name="${product}"s]')

    def test_the_template_check_reads_a_value_inside_a_name(self):
        import template_check
        self.assertEqual(template_check.data_value("role=link[name=/${product_name_pattern}/i]",
                                                   {"Product Name": "Canvas Sneakers"}), "Canvas Sneakers")


class FallbackSearch(unittest.TestCase):
    """The fallback search shows the model only elements sharing a word with the step (locator_agent.fallback_search)."""

    STEP = {"step": 1, "action": "Click", "action_type": "CLICK", "description": 'Click on the "Apply coupon" button'}

    def search(self, elements):
        seen = []
        with crawl_patch.object(locator, "retry_round_one_alone",
                                        side_effect=lambda client, step, pool, history, label: seen.append(pool) or []):
            locator.fallback_search(None, self.STEP, elements, set(), None, [])
        return seen

    def test_no_shared_word_no_model_call(self):
        elements = [element(f"k{n}", text=f"Footer link {n}") for n in range(300)]
        self.assertEqual(self.search(elements), [])

    def test_only_the_closest_few_are_shown(self):
        elements = [element(f"k{n}", text=f"Footer link {n}") for n in range(300)]
        elements += [element("apply", text="Apply"), element("coupon", text="Coupon code apply")]
        pools = self.search(elements)
        self.assertEqual([e["key"] for e in pools[0]], ["coupon", "apply"])


class RunHeal(unittest.TestCase):
    """A step healed while the test runs (run_heal.py), and its heal written back after it (orchestrator.apply_heals)."""

    def element(self, selector):
        return {"key": selector, "selectors": [{"selector": selector, "kind": "id", "unique": True}]}

    def build(self, folder, steps):
        out = Path(folder)
        (out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        (out / "generated_test.parts.json").write_text(json.dumps({"locators": [
            {"name": "A", "selector": "#search"}, {"name": "B", "selector": "#total"}]}), encoding="utf-8")
        return out

    def keyword(self, name, *args):
        import types
        return (types.SimpleNamespace(name=name, args=args),
                types.SimpleNamespace(owner=types.SimpleNamespace(name="Browser")))

    def listener(self, out, shows, healed="#search-2"):
        import types
        import run_heal
        heal = run_heal.run_heal(out)
        heal.shows = lambda browser, selector, wait=0: shows
        heal.calls = []
        heal.heal = lambda browser, label, old, keyword: heal.calls.append(label) or healed
        builtin = types.SimpleNamespace(replace_variables=lambda value: value, get_library_instance=lambda name: None)
        return heal, unittest.mock.patch("robot.libraries.BuiltIn.BuiltIn", return_value=builtin)

    def test_suffixes_the_generator_adds_are_not_the_selector(self):
        import run_heal
        self.assertEqual(run_heal.base_selector("#a >> visible=true >> nth=0"), "#a")

    def test_a_missing_element_is_healed_once_and_the_run_goes_on_with_it(self):
        steps = [{"label": "2", "status": "MATCH", "element": self.element("#search")},
                 {"label": "5", "status": "MATCH", "element": self.element("#total")}]
        with tempfile.TemporaryDirectory() as folder:
            heal, builtin = self.listener(self.build(folder, steps), shows=False)
            with builtin:
                data, implementation = self.keyword("Fill Text", "#search", "boots")
                heal.start_library_keyword(data, implementation, None)
                again, _ = self.keyword("Click", "#search")
                heal.start_library_keyword(again, implementation, None)
                gone, _ = self.keyword("Wait For Elements State", "#total", "hidden")
                heal.start_library_keyword(gone, implementation, None)
        self.assertEqual(data.args, ("#search-2", "boots"))
        self.assertEqual(again.args, ("#search-2",))
        self.assertEqual(heal.calls, ["2"])                 # once: the rest of the run uses the new element
        self.assertEqual(gone.args, ("#total", "hidden"))   # an element expected gone is never healed

    def test_an_element_that_shows_or_is_not_the_builds_is_left_alone(self):
        steps = [{"label": "2", "status": "MATCH", "element": self.element("#search")}]
        with tempfile.TemporaryDirectory() as folder:
            out = self.build(folder, steps)
            heal, builtin = self.listener(out, shows=True)
            with builtin:
                data, implementation = self.keyword("Click", "#search")
                heal.start_library_keyword(data, implementation, None)
            other, builtin = self.listener(out, shows=False)
            with builtin:
                raw, _ = self.keyword("Click", "text=Help")          # not one of the build's locators
                other.start_library_keyword(raw, implementation, None)
        self.assertEqual((data.args, heal.calls), (("#search",), []))
        self.assertEqual((raw.args, other.calls), (("text=Help",), []))

    def heal_build(self, folder):
        import orchestrator
        steps = [{"label": "2", "status": "MATCH", "element": self.element("#search")},
                 {"label": "2.1", "status": "MATCH", "element": self.element("#total"),
                  "derived_from": {"expected_result": 1}}]
        out = self.build(folder, steps)
        heal_dir = out / orchestrator.CAPTURE_DIR / "heal"
        heals = []
        for label in ("2", "2.1"):
            (heal_dir / label).mkdir(parents=True)
            heals.append({"label": label, "old": "#x", "new": "#y", "selector": "#y", "folder": str(heal_dir / label)})
        (heal_dir / "heals.json").write_text(json.dumps({"heals": heals}), encoding="utf-8")
        return out

    def test_every_heal_is_written_at_once_whatever_the_step(self):
        import orchestrator
        with tempfile.TemporaryDirectory() as folder:
            out = self.heal_build(folder)
            with unittest.mock.patch.object(orchestrator, "write_heal",
                                            return_value={"element": {"key": "y"}, "key": "y"}) as written:
                applied, waiting = orchestrator.apply_heals(out, folder, "t")
            self.assertEqual(([h["label"] for h in applied], waiting), (["2", "2.1"], []))
            self.assertEqual(written.call_count, 2)
            self.assertFalse((out / orchestrator.CAPTURE_DIR / orchestrator.HEAL_REVIEW_DIR).exists())

    def test_a_hand_edited_test_waits_with_its_reason_and_approve_applies_it(self):
        import argparse
        import orchestrator
        import heal_writeback
        with tempfile.TemporaryDirectory() as folder:
            out = self.heal_build(folder)
            with unittest.mock.patch.object(orchestrator, "write_heal") as written:
                applied, waiting = orchestrator.apply_heals(out, folder, "t", edited=True)
            written.assert_not_called()
            self.assertEqual((applied, [(h["label"], h["status"], h["reason"]) for h in waiting]),
                             ([], [("2", "review", heal_writeback.HAND_EDITED_WHY),
                                   ("2.1", "review", heal_writeback.HAND_EDITED_WHY)]))
            self.assertIn("edited by hand (build with Discard edits to apply it)", heal_writeback.HAND_EDITED_WHY)
            (out / "route.json").write_text(json.dumps({"library": folder}), encoding="utf-8")
            with unittest.mock.patch.object(heal_writeback, "ROUTE_FILE", "route.json", create=True),                     unittest.mock.patch.object(heal_writeback, "write_heal",
                                               return_value={"element": {"key": "y"}, "key": "y"}) as written,                     unittest.mock.patch.object(heal_writeback, "run_test", return_value={"ok": 1}, create=True):
                report = orchestrator.approve_heals("t.json", out, None, argparse.Namespace(), "all")
            self.assertEqual((written.call_count, report), (2, {"ok": 1}))

    def test_discard_edits_applies_the_heals_of_an_edited_test(self):
        import argparse
        import heal_writeback
        with unittest.mock.patch("publish_engine.edited_by_hand", return_value=True) as edited:
            args = argparse.Namespace(framework="app", framework_targets="robot", apps_dir=None)
            self.assertTrue(heal_writeback.hand_edited("/x/t", args))
            self.assertEqual(edited.call_args[0][:2], ("app", "t"))
            args.discard_edits = True
            self.assertFalse(heal_writeback.hand_edited("/x/t", args))

    def test_a_failed_relocate_stays_not_applied_with_its_reason(self):
        import orchestrator
        with tempfile.TemporaryDirectory() as folder:
            out = self.heal_build(folder)
            with unittest.mock.patch.object(orchestrator, "write_heal",
                                            return_value={"element": None, "why": "no element"}):
                applied, waiting = orchestrator.apply_heals(out, folder, "t")
            self.assertEqual((applied, [h["status"] for h in waiting]),
                             ([], ["not applied: no element"] * 2))


class TestDiscovery(unittest.TestCase):
    """Batch runs take every JSON test case of the tests folder, whatever its name (orchestrator.find_test_cases)."""

    def test_any_json_test_case_in_the_folder_or_its_sub_folders(self):
        import orchestrator
        test = json.dumps({"objective": "x", "steps": [{"step": 1, "action": "Open", "description": "Open."}]})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "login_flow.json").write_text(test, encoding="utf-8")              # all tests in one folder
            (root / "notes.json").write_text(json.dumps({"owner": "qa"}), encoding="utf-8")   # no steps: not a test
            for sub, name in (("checkout", "test_case.json"), ("Western_boots", "western_boots.json")):
                (root / sub).mkdir()
                (root / sub / name).write_text(test, encoding="utf-8")
            (root / "Western_boots" / "data_decisions.json").write_text("[]", encoding="utf-8")
            found, errors = orchestrator.find_test_cases(root)
            self.assertEqual(errors, [])
            self.assertEqual(sorted(name for name, _ in found), ["checkout", "login_flow", "western_boots"])

            (root / "checkout.json").write_text(test, encoding="utf-8")                # the name "checkout" twice
            _, errors = orchestrator.find_test_cases(root)
            self.assertTrue(errors and "two tests named 'checkout'" in errors[0])
            # a name that is left out of the batch (--exclude) cannot clash: another application's test of that name
            found, errors = orchestrator.find_test_cases(root, skip={"checkout"})
            self.assertEqual((errors, sorted(name for name, _ in found)), ([], ["login_flow", "western_boots"]))

    def test_exclude_leaves_tests_out_of_the_batch(self):
        import argparse
        import contextlib
        import io
        import orchestrator
        test = json.dumps({"objective": "x", "steps": [{"step": 1, "action": "Open", "description": "Open."}]})
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("a", "b"):
                (root / f"{name}.json").write_text(test, encoding="utf-8")
            args = argparse.Namespace(tests_dir=str(root), out=str(root / "out"), exclude=["a", "b", "zz"])
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                self.assertEqual(orchestrator.run_batch(args, None), 1, "nothing left to run")
            self.assertIn("--exclude names no test", printed.getvalue())
            self.assertIn("every test of the batch is excluded", printed.getvalue())


class TestFailedBuild(unittest.TestCase):
    """A failed build names its steps (failure_report) and builds the steps before them (build_partial)."""

    TEST = {"objective": "Shop on https://shop.example/", "steps": [
        "Open the application", "Click on Checkout", {"action": "Enter", "description": "Type 4111 in Card number field"},
        "Type 737 in Security code field"]}

    def failed_plan_report(self, out):
        logs = Path(out) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "plan.log").write_text("Steps 1-4, attempt 3 failed\n", encoding="utf-8")
        return {"stages": {
            "prune": {"status": "OK"},
            "plan": {"status": "FAILED", "log": str(logs / "plan.log"), "attempts": 3,
                     "answers": str(Path(out) / "capability_plan.answers.json"),
                     "failed_steps": [
                         {"step": 4, "blocking": False, "failed_in_attempts": [1, 2], "cause": "varies",
                          "fix_in": "pipeline", "suggestion": "none", "errors": ["e4"]},
                         {"step": 3, "blocking": True, "failed_in_attempts": [1, 2, 3], "cause": "one keyword for two",
                          "fix_in": "pipeline", "suggestion": "rerun", "errors": ["e3", "e3", "e3b"]}]}},
            "steps_not_crawled": [3, 4]}

    def test_failure_names_the_stage_and_each_step(self):
        import orchestrator
        from test_case_format import normalize_test_case
        with tempfile.TemporaryDirectory() as out:
            report = self.failed_plan_report(out)
            failure = orchestrator.failure_report(report, normalize_test_case(self.TEST), "plan failed (exit 1)")
        self.assertEqual((failure["stage"], failure["stage_number"], failure["first_step"]), ("plan", 5, 3))
        three = next(s for s in failure["steps"] if s["step"] == 3)
        self.assertEqual(three["text"], "Type 4111 in Card number field")
        self.assertEqual((three["attempts"], three["errors"], three["not_crawled"]), ("3/3", ["e3", "e3b"], True))
        self.assertEqual(failure["log_tail"], [], "steps explain it: no log lines")

        no_action = orchestrator.failure_report({"stages": {}}, normalize_test_case(self.TEST), "test case: ...", [2])
        self.assertEqual((no_action["stage"], no_action["first_step"]), ("test case", 2))

        generate = orchestrator.failure_report({"stages": {"generate": {"status": "FAILED", "log": "x.log"}}},
                                               None, "generate failed")
        self.assertEqual((generate["stage_number"], generate["first_step"], generate["steps"]), (8, None, []))

    def test_steps_before_the_failing_one_are_built_as_the_test(self):
        import argparse
        import contextlib
        import io
        import orchestrator
        from test_case_format import normalize_test_case
        calls = []

        def fake_run_test(test_case_file, out, scan_source, args, origin=None, report_name="run_report.json"):
            calls.append({"file": test_case_file, "origin": origin, "report": report_name, "start_at": args.start_at})
            return {"steps": [{"step": 1}, {"step": 2}], "outputs": {"final_suite": "output/tests/t.robot"}}

        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "t"
            report = self.failed_plan_report(out)
            (out / "capability_plan.errors.json").write_text("{}", encoding="utf-8")
            test_case = normalize_test_case(self.TEST)
            report["failure"] = orchestrator.failure_report(report, test_case, "plan failed")
            args = argparse.Namespace(start_at="plan", run="none")
            original = orchestrator.run_test
            orchestrator.run_test = fake_run_test
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    orchestrator.build_partial(Path(folder) / "t.json", out, None, args, report, self.TEST, test_case)
            finally:
                orchestrator.run_test = original

            partial = json.loads((out / orchestrator.PARTIAL_TEST_CASE).read_text(encoding="utf-8"))
            self.assertEqual(partial["steps"], self.TEST["steps"][:2], "the user's steps 1-2, as written")
            self.assertIn("PARTIAL BUILD: steps 1-2 of 4; step 3 and later not built", partial["objective"])
            self.assertTrue(partial["objective"].startswith("Shop on https://shop.example/"), "the URL stays first")
            self.assertEqual(calls, [{"file": out / orchestrator.PARTIAL_TEST_CASE, "origin": Path(folder) / "t.json",
                                      "report": orchestrator.PARTIAL_REPORT, "start_at": "expand"}])
            self.assertEqual((report["partial"]["until_step"], report["partial"]["suite"]), (2, "output/tests/t.robot"))
            self.assertEqual(report["steps"], [{"step": 1}, {"step": 2}])
            # The failed attempt's evidence is kept apart, and the report points to it.
            self.assertTrue((out / "failed" / "logs" / "plan.log").exists())
            self.assertTrue((out / "failed" / "capability_plan.errors.json").exists())
            self.assertFalse((out / "capability_plan.errors.json").exists())
            self.assertEqual(Path(report["failure"]["log"]), out / "failed" / "logs" / "plan.log")
            self.assertEqual(Path(report["stages"]["plan"]["answers"]), out / "failed" / "capability_plan.answers.json")

    def test_a_published_script_running_more_steps_is_kept_not_replaced_by_a_partial_build(self):
        # NEW-119: the rebuild failed at step 3; the published script runs steps 1-3 (step 4 left not automated):
        # it stays, nothing is built or published, the report says so. A script running fewer steps than the partial
        # build would, or a test case changed since the script was published, gets the partial build as before.
        import argparse
        import contextlib
        import io
        import os
        import orchestrator
        from test_case_format import normalize_test_case
        calls = []
        fake_run_test = lambda *a, **k: calls.append(a) or {"steps": [], "outputs": {"final_suite": "t.spec.ts"}}

        def build(out, test_file, published_steps):
            report = self.failed_plan_report(out)
            test_case = normalize_test_case(self.TEST)
            report["failure"] = orchestrator.failure_report(report, test_case, "plan failed")
            published = out / "generated_test.published.json"
            published.write_text(json.dumps({"steps": published_steps}), encoding="utf-8")
            os.utime(published, (test_file.stat().st_mtime + 10,) * 2)
            original = orchestrator.run_test
            orchestrator.run_test = fake_run_test
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    orchestrator.build_partial(test_file, out, None, argparse.Namespace(start_at="plan", run="none"),
                                               report, self.TEST, test_case)
            finally:
                orchestrator.run_test = original
            return report

        with tempfile.TemporaryDirectory() as folder:
            test_file = Path(folder) / "t.json"
            test_file.write_text(json.dumps(self.TEST), encoding="utf-8")
            runs_three = [{"step": 1}, {"step": 2}, {"step": 3}, {"step": 4, "not_automated": "NO_MATCH"}]
            report = build(Path(folder) / "a", test_file, runs_three)
            self.assertEqual((report["published_kept"]["runs_until"], report["published_kept"]["failed_step"]), (3, 3))
            self.assertNotIn("partial", report)
            self.assertEqual(calls, [], "nothing built")
            self.assertFalse((Path(folder) / "a" / orchestrator.PARTIAL_TEST_CASE).exists())
            self.assertTrue((Path(folder) / "a" / "failed" / "logs" / "plan.log").exists(), "the failure is kept")

            report = build(Path(folder) / "b", test_file, [{"step": 1}, {"step": 2, "not_automated": "NO_MATCH"}])
            self.assertNotIn("published_kept", report)
            self.assertEqual(len(calls), 1, "runs only step 1: the partial build (steps 1-2) is made")

            report = build(Path(folder) / "c", test_file, runs_three)
            os.utime(test_file, (test_file.stat().st_mtime + 100,) * 2)       # the test case changed afterwards
            self.assertIsNone(orchestrator.published_runs(Path(folder) / "c", test_file))

    def test_a_failure_at_the_first_step_builds_nothing(self):
        import orchestrator
        report = {"failure": {"first_step": 1}}
        orchestrator.build_partial(Path("t.json"), Path("never"), None, None, report, {}, {})
        self.assertNotIn("partial", report)
        self.assertFalse(Path("never").exists())


def runtime_resource(overlays=()):
    """A resource of the Robot runtime's own keywords (Open Browser Session, Click As User ...) for the tests that drive
    a real browser through them: the shared pieces of robot_runtime, put together as a generated suite is
    (plugin_robot.suite_text)."""

    import robot_runtime
    import runtime_scripts
    return "\n".join([
        "*** Settings ***",
        "Library             Browser",
        "",
        "",
        "*** Variables ***",
        "${HEADLESS}                 ${False}",
        f"${{BROWSER_CHANNEL}}          {runtime_scripts.DEFAULT_BROWSER_CHANNEL}",
        f"${{TIMEOUT}}                  {runtime_scripts.DEFAULT_TIMEOUT}",
        robot_runtime.overlay_variable(overlays),
        "",
        "",
        "*** Keywords ***",
    ] + robot_runtime.OPEN_BROWSER_SESSION + [""] + robot_runtime.shared_keywords(False)) + "\n"


def as_model(parts, ops):
    """
    A fixture as the test model the publish engine reads (test_model.py): each keyword's params and ops as written
    here, each step's call values by name and its comment lines as notes. Every framework is written from it (the
    Robot lines are not read).
    """

    import test_model as m
    model = json.loads(json.dumps(parts))
    for keyword in model["keywords"]:
        keyword["params"], keyword["ops"] = ops[keyword["name"]]
    for step in model["steps"]:
        step["args"] = [a[2:-1] if a.startswith("${") else a for a in step.get("arguments", [])]
        step["ops"] = [m.comment(line.strip().lstrip("#").strip()) for line in step.get("lines", [])]
    return model


def shop_ops(text_kind="CURRENCY_DROPDOWN"):
    """The ops of the shop fixtures' keywords."""

    import test_model as m
    return {
        "Open Application": (["url"], [m.op("open")]),
        "Type Search Term": (["search_term"], [m.op("fill", m.loc("SEARCH_INPUT"), m.var("search_term"))]),
        "Verify Currency": (["currency"], [m.op("text_should_contain", m.loc(text_kind), m.var("currency"))]),
        "Click Product": (["product_name"], [m.op("resolve", m.loc("PRODUCT_NAME_ITEM"), assign="item"),
                                             m.op("click_as_user", m.var("item"))]),
        "Read Size": ([], [m.op("selected_labels", m.loc("SIZE_SELECT"), assign="value"),
                           m.op("return", m.var("value"))]),
        "Verify Application": ([], [m.op("wait_for_load", m.text("load"))]),
        "Select Size": (["size"], [m.op("select_option", m.loc("SIZE_SELECT"), m.var("size"), by="label")]),
        "Verify Size Label": (["size"], [m.op("text_should_contain", m.loc("SIZE_LABEL"), m.var("size"))]),
        "Verify Text Shown": (["text"], [m.op("wait_visible", m.raw(m.text("text="), m.var("text"),
                                                                    m.text(" >> visible=true >> nth=0")))]),
        "Uncheck Stay In Touch": ([], [m.op("uncheck", m.loc("STAY_CHECKBOX"))]),
        "Enter Card Number": (["card_number"], [m.op("fill", m.loc("CARD_NUMBER_INPUT"), m.var("card_number")),
                                                m.op("text_should_contain", m.loc("CARD_NUMBER_INPUT"),
                                                     m.var("card_number"))]),
    }


class FrameworkPublisher(unittest.TestCase):
    """The generated tests as an application of the repository's framework (framework_publisher.py)."""

    PARTS = {
        "test_name": "Buy A Boot",
        "test_case": "",
        "documentation": "Search a boot and add it to the bag.",
        "locators": [
            {"name": "SEARCH_INPUT", "selector": "#search", "pages": ["Home"]},
            {"name": "CURRENCY_DROPDOWN", "selector": "#currency", "pages": ["Home"]},
            {"name": "PRODUCT_NAME_ITEM", "selector": 'role=link[name="${product_name}"s]', "pages": ["Product Listing"]},
            {"name": "SIZE_SELECT", "selector": "#size", "pages": ["Product Detail"]},
        ],
        "keywords": [
            {"name": "Open Application", "page": "Home", "lines": ["    [Arguments]    ${url}", "    New Page    ${url}"]},
            {"name": "Type Search Term", "page": "Home",
             "lines": ["    [Arguments]    ${search_term}", "    Fill Text    ${SEARCH_INPUT}    ${search_term}"]},
            {"name": "Verify Currency", "page": "Home",
             "lines": ["    [Arguments]    ${currency}", "    Get Text    ${CURRENCY_DROPDOWN}    contains    ${currency}"]},
            {"name": "Click Product", "page": "Product Listing",
             "lines": ["    [Arguments]    ${product_name}", "    ${item}=    Replace Variables    ${PRODUCT_NAME_ITEM}",
                       "    Click As User    ${item}"]},
            {"name": "Read Size", "page": "Product Detail",
             "lines": ["    ${options}=    Get Selected Options    ${SIZE_SELECT}    label",
                       "    ${value}=    Catenate    SEPARATOR=,${SPACE}    @{options}", "    RETURN    ${value}"]},
            {"name": "Verify Application", "page": "Application", "lines": ["    Wait For Load State    load"]},
        ],
        "steps": [
            {"step": 1, "lines": ["    # Step 1: Open the application."], "keyword": "Open Application", "page": "Home",
             "arguments": ["${APP_URL}"], "soft": False, "assign": None},
            {"step": 2, "lines": ["    # Step 2: Type the search term."], "keyword": "Type Search Term", "page": "Home",
             "arguments": ["${SEARCH_TERM}"], "soft": False, "assign": None},
            {"step": 3, "lines": ["    # Step 3: Verify the currency."], "keyword": "Verify Currency", "page": "Home",
             "arguments": ["${CURRENCY}"], "soft": True, "assign": None},
            {"step": 4, "lines": ["    # Step 4: Click the product."], "keyword": "Click Product", "page": "Product Listing",
             "arguments": ["${PRODUCT_NAME}"], "soft": False, "assign": None},
            {"step": 5, "lines": ["    # Step 5: Read the size."], "keyword": "Read Size", "page": "Product Detail",
             "arguments": [], "soft": False, "assign": "READ_SIZE"},
            {"step": 6, "lines": ["    # Step 6: (not built)"], "keyword": None, "page": "Application", "arguments": []},
        ],
        "data": {"APP_URL": "https://shop.test/en", "SEARCH_TERM": "boots", "CURRENCY": "USD",
                 "PRODUCT_NAME": "Canyon Boot"},
    }

    def publish(self, folder):
        import framework_publisher
        generated = Path(folder) / "generated"
        (generated / "buy_a_boot").mkdir(parents=True)
        (generated / "buy_a_boot" / "generated_test.parts.json").write_text(
            json.dumps(as_model(self.PARTS, shop_ops())), encoding="utf-8")
        apps = Path(folder) / "Apps"
        return framework_publisher.publish_framework("shop", "Shop", generated, apps, targets=["robot"]), apps / "shop"

    def test_files_and_action_layer(self):
        with tempfile.TemporaryDirectory() as folder:
            (files, warnings), root = self.publish(folder)

            names = {path.relative_to(root).as_posix() for path in files}
            self.assertIn("Pages/Resources/ShopHomePage.resource", names)            # the publish engine's layout
            self.assertIn("Pages/locators/ShopProductListingPage.locators.json", names)
            self.assertIn("Tests/generated/buy_a_boot.robot", names)
            self.assertIn("Data/buy_a_boot.xlsx", names)
            self.assertIn("app.json", names)
            home = (root / "Pages" / "Resources" / "ShopHomePage.resource").read_text(encoding="utf-8")
            # Opened where the test data's address pointed (app.json loginPath "/en"), not the site root -
            # or at the path a test gives (open_path).
            self.assertIn("    [Arguments]    ${open_path}=${EMPTY}\n"
                          "    ${path}=    IF    $open_path    Set Variable    ${open_path}"
                          "    ELSE    Get App Setting    shop    loginPath    /\n"
                          "    ${address}=    Get App Url    shop    ${path}\n"
                          "    ${open}    ${current}=    Run Keyword And Ignore Error    Get Url\n"
                          "    IF    $open != 'PASS' or $current.rstrip('/') != $address.rstrip('/')    Go To Page    shop    ${path}",
                          home)   # not again when the test's session is there (a first-visit popup would not show)
            self.assertIn("    Web Fill    ShopHomePage.searchInput    ${search_term}", home)
            self.assertIn("    Web Text Should Contain    ShopHomePage.currencyDropdown    ${currency}", home)
            self.assertNotIn("${url}", home)
            listing = (root / "Pages" / "Resources" / "ShopProductListingPage.resource").read_text(encoding="utf-8")
            self.assertIn("    Web Click As User    ShopProductListingPage.productNameItem    product_name=${product_name}",
                          listing)
            detail = (root / "Pages" / "Resources" / "ShopProductDetailPage.resource").read_text(encoding="utf-8")
            self.assertIn("    ${selector}=    Resolve Locator    ShopProductDetailPage.sizeSelect", detail)
            self.assertIn("    ${options}=    Get Selected Options    ${selector}    label", detail)
            locators = json.loads((root / "Pages" / "locators" / "ShopProductListingPage.locators.json").read_text(
                encoding="utf-8"))
            self.assertEqual(locators["productNameItem"]["primary"], 'role=link[name="{{product_name}}"s]')
            self.assertEqual(locators["productNameItem"]["params"], ["product_name"])
            test = (root / "Tests" / "generated" / "buy_a_boot.robot").read_text(encoding="utf-8")
            self.assertIn("Test Setup        Start App Session    shop", test)
            self.assertIn("    ${product_name}=    Get Data    Product Name", test)
            self.assertIn("    ShopHomePage.Open Application\n", test)           # no URL: app.json has it
            self.assertIn("    ShopProductListingPage.Click Product    ${product_name}", test)
            self.assertIn("    ${READ_SIZE}=    ShopProductDetailPage.Read Size", test)
            app = json.loads((root / "app.json").read_text(encoding="utf-8"))
            self.assertEqual(app["baseUrl"]["default"], "https://shop.test")
            from openpyxl import load_workbook
            rows = list(load_workbook(root / "Data" / "buy_a_boot.xlsx")["Data"].iter_rows(values_only=True))
            self.assertEqual(rows[0], ("Environment", "Identifier", "Search Term", "Currency", "Product Name"))
            self.assertEqual(rows[1], ("QA", "DEFAULT", "boots", "USD", "Canyon Boot"))

    def test_published_files_pass_a_dry_run(self):
        import shutil
        import subprocess
        from qe_common import framework_dir
        repository = framework_dir()          # the framework the agents write to (agent/framework.json)
        if not all((repository / part).is_dir() for part in ("Resources", "Libraries")):
            self.skipTest(f"the framework folder {repository} has no Resources and Libraries to copy (it lives outside "
                          "this repository)")
        with tempfile.TemporaryDirectory() as folder:
            for part in ("Resources", "Libraries"):
                shutil.copytree(repository / part, Path(folder) / part)
            (_, warnings), root = self.publish(folder)
            result = subprocess.run(
                [sys.executable, "-m", "robot", "--dryrun", "--output", "NONE", "--report", "NONE", "--log", "NONE",
                 "--pythonpath", str(Path(folder) / "Libraries"), str(root / "Tests" / "generated" / "buy_a_boot.robot")],
                capture_output=True, text=True, timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(result.returncode, 0, result.stdout[-3000:])

    def test_hand_written_files_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Apps" / "shop"
            (root / "Pages" / "Resources").mkdir(parents=True)
            (root / "Shop.resource").write_text("*** Keywords ***\nLog In\n    No Operation\n", encoding="utf-8")
            (root / "Pages" / "Resources" / "ShopHomePage.resource").write_text("# hand-written\n", encoding="utf-8")
            (_, warnings), _ = self.publish(folder)
            self.assertEqual((root / "Pages" / "Resources" / "ShopHomePage.resource").read_text(encoding="utf-8"),
                             "# hand-written\n")
            self.assertTrue(any("ShopHomePage.resource" in w for w in warnings), warnings)
            self.assertTrue((root / "ShopGenerated.resource").exists())       # the hand-written app file stays
            self.assertIn("Log In", (root / "Shop.resource").read_text(encoding="utf-8"))

    def test_only_the_build_tests_site_and_each_test_opens_its_path(self):
        import framework_publisher
        status = json.loads(json.dumps(self.PARTS))
        status["data"]["APP_URL"] = "https://shop.test/orders/status"
        other = json.loads(json.dumps(self.PARTS))
        other["data"]["APP_URL"] = "http://localhost:8800/"
        with tempfile.TemporaryDirectory() as folder:
            generated = Path(folder) / "generated"
            for test, parts in (("buy_a_boot", self.PARTS), ("order_status", status), ("other_site", other)):
                (generated / test).mkdir(parents=True)
                (generated / test / "generated_test.parts.json").write_text(
                    json.dumps(as_model(parts, shop_ops())), encoding="utf-8")
            apps = Path(folder) / "Apps"
            # BUG-106: a test is kept with the build's by the application it was published to, so buy_a_boot is held
            framework_publisher.publish_framework("shop", "Shop", generated, apps,
                                                  targets=["robot", "playwright-ts"], test="buy_a_boot")
            (apps / "shop" / "app.json").unlink()      # the first publish's settings: the build's test writes its own
            files, warnings = framework_publisher.publish_framework("shop", "Shop", generated, apps,
                                                                    targets=["robot", "playwright-ts"],
                                                                    test="order_status")
            root = apps / "shop"
            names = {path.relative_to(root).as_posix() for path in files}
            # app.json was written anew, so the held test is published again with it (NEW-279's one-test scope
            # applies once the application's settings exist)
            self.assertIn("Tests/generated/buy_a_boot.robot", names)
            self.assertTrue(any(w.startswith("app.json was written anew") for w in warnings), warnings)
            self.assertNotIn("Tests/generated/other_site.robot", names, "another application's test")
            self.assertNotIn("playwright-ts/tests/other_site.spec.ts", names)
            app = json.loads((root / "app.json").read_text(encoding="utf-8"))
            self.assertEqual((app["baseUrl"]["default"], app["loginPath"]), ("https://shop.test", "/orders/status"),
                             "app.json from the build's test")
            home = (root / "Pages" / "Resources" / "ShopHomePage.resource").read_text(encoding="utf-8")
            self.assertIn("    [Arguments]    ${open_path}=${EMPTY}\n", home)
            self.assertIn("    ${path}=    IF    $open_path    Set Variable    ${open_path}"
                          "    ELSE    Get App Setting    shop    loginPath    /\n", home)
            robot = (root / "Tests" / "generated" / "buy_a_boot.robot").read_text(encoding="utf-8")
            self.assertIn("    ShopHomePage.Open Application    /en\n", robot, "not at loginPath: its own path")
            robot = (root / "Tests" / "generated" / "order_status.robot").read_text(encoding="utf-8")
            self.assertIn("    ShopHomePage.Open Application\n", robot, "at loginPath")
            page = (root / "playwright-ts" / "pages" / "methods" / "ShopHomePage.ts").read_text(encoding="utf-8")
            self.assertIn("async openApplication(openPath: any = null) {\n    await this.open(openPath);", page)
            spec = (root / "playwright-ts" / "tests" / "buy_a_boot.spec.ts").read_text(encoding="utf-8")
            self.assertIn('() => shopHomePage.openApplication("/en"));', spec)
            spec = (root / "playwright-ts" / "tests" / "order_status.spec.ts").read_text(encoding="utf-8")
            self.assertIn("() => shopHomePage.openApplication());", spec)

            # app.json at another site than the tests: reported.
            (root / "app.json").write_text(json.dumps({"baseUrl": {"default": "https://elsewhere.test"}}),
                                           encoding="utf-8")
            _, warnings = framework_publisher.publish_framework("shop", "Shop", generated, apps,
                                                               targets=["robot", "playwright-ts"], test="order_status")
            self.assertTrue(any(w.startswith("app.json: baseUrl is not https://shop.test") for w in warnings),
                            warnings)




class ScriptFrameworks(unittest.TestCase):
    """The generated tests as Playwright scripts (script_publisher.py), run against local pages."""

    PAGES = {
        "shop/index.html": '<title>Shop</title><input id="search"><span id="currency">USD</span>'
                           '<a href="product.html">Canyon Boot</a> <a href="kids.html">Canyon Boot Kids</a>',
        "shop/product.html": '<title>Canyon Boot</title>'
                             '<select id="size" onchange="document.getElementById(\'size-label\').textContent='
                             'this.options[this.selectedIndex].label"><option value="7">7 K</option>'
                             '<option value="9">9 K</option></select> <span id="size-label"></span>'
                             '<p>Secure payment</p><input type="checkbox" id="stay" checked>'
                             '<iframe title="Card number" name="cardframe" width="300" height="60" '
                             'src="http://localhost:{port}/shop/card.html"></iframe>',
        "shop/card.html": '<input id="cardNumber" aria-label="Card number">',
    }
    PARTS = {
        "test_name": "Pay For A Boot",
        "test_case": "",
        "documentation": "Choose a boot and its size, and type the card number.",
        "locators": [
            {"name": "SEARCH_INPUT", "selector": "#search", "pages": ["Home"]},
            {"name": "CURRENCY_TEXT", "selector": "#currency", "pages": ["Home"]},
            {"name": "PRODUCT_NAME_ITEM", "selector": 'role=link[name="${product_name}"s]', "pages": ["Home"]},
            {"name": "SIZE_SELECT", "selector": "#size", "pages": ["Product Detail"]},
            {"name": "SIZE_LABEL", "selector": "#size-label", "pages": ["Product Detail"]},
            {"name": "STAY_CHECKBOX", "selector": "#stay", "pages": ["Payment"]},
            {"name": "CARD_NUMBER_INPUT", "selector": 'iframe[title="Card number"] >>> #cardNumber',
             "pages": ["Payment"]},
        ],
        "keywords": [
            {"name": "Open Application", "page": "Home", "lines": ["    [Arguments]    ${url}", "    New Page    ${url}"]},
            {"name": "Type Search Term", "page": "Home",
             "lines": ["    [Arguments]    ${search_term}", "    Fill Text    ${SEARCH_INPUT}    ${search_term}"]},
            {"name": "Verify Currency", "page": "Home",
             "lines": ["    [Arguments]    ${currency}", "    Get Text    ${CURRENCY_TEXT}    contains    ${currency}"]},
            {"name": "Click Product", "page": "Home",
             "lines": ["    [Arguments]    ${product_name}", "    ${item}=    Replace Variables    ${PRODUCT_NAME_ITEM}",
                       "    Click As User    ${item}"]},
            {"name": "Verify Application", "page": "Application", "lines": ["    Wait For Load State    load"]},
            {"name": "Select Size", "page": "Product Detail",
             "lines": ["    [Arguments]    ${size}", "    Select Options By    ${SIZE_SELECT}    label    ${size}"]},
            {"name": "Read Size", "page": "Product Detail",
             "lines": ["    ${options}=    Get Selected Options    ${SIZE_SELECT}    label",
                       "    ${value}=    Catenate    SEPARATOR=,${SPACE}    @{options}", "    RETURN    ${value}"]},
            {"name": "Verify Size Label", "page": "Product Detail",
             "lines": ["    [Arguments]    ${size}", "    Get Text    ${SIZE_LABEL}    contains    ${size}"]},
            {"name": "Verify Text Shown", "page": "Payment",
             "lines": ["    [Arguments]    ${text}",
                       "    Wait For Elements State    text=${text} >> visible=true >> nth=0    visible"]},
            {"name": "Uncheck Stay In Touch", "page": "Payment", "lines": ["    Uncheck Checkbox    ${STAY_CHECKBOX}"]},
            {"name": "Enter Card Number", "page": "Payment",
             "lines": ["    [Arguments]    ${card_number}", "    Fill Text    ${CARD_NUMBER_INPUT}    ${card_number}",
                       "    Get Text    ${CARD_NUMBER_INPUT}    contains    ${card_number}"]},
        ],
        "steps": [
            {"step": 1, "lines": ["    # Step 1: Open the application."], "keyword": "Open Application", "page": "Home",
             "arguments": ["${APP_URL}"], "soft": False, "assign": None},
            {"step": 2, "lines": ["    # Step 2: Type the search term."], "keyword": "Type Search Term", "page": "Home",
             "arguments": ["${SEARCH_TERM}"], "soft": False, "assign": None},
            {"step": 3, "lines": ["    # Step 3: Verify the currency."], "keyword": "Verify Currency", "page": "Home",
             "arguments": ["${CURRENCY}"], "soft": True, "assign": None, "check": True},
            {"step": 4, "lines": ["    # Step 4: Click the product."], "keyword": "Click Product", "page": "Home",
             "arguments": ["${PRODUCT_NAME}"], "soft": False, "assign": None},
            {"step": 5, "lines": ["    # Step 4.1: the product page is open."], "keyword": "Verify Application",
             "page": "Application", "arguments": [], "soft": False, "assign": None},
            {"step": 6, "lines": ["    # Step 5: Select the size."], "keyword": "Select Size", "page": "Product Detail",
             "arguments": ["${SIZE}"], "soft": False, "assign": None},
            {"step": 7, "lines": ["    # Step 6: Read the size."], "keyword": "Read Size", "page": "Product Detail",
             "arguments": [], "soft": False, "assign": "READ_SIZE"},
            {"step": 8, "lines": ["    # Step 7: The size read is shown."], "keyword": "Verify Size Label",
             "page": "Product Detail", "arguments": ["${READ_SIZE}"], "soft": False, "assign": None},
            {"step": 9, "lines": ["    # Step 8: Secure payment is shown."], "keyword": "Verify Text Shown",
             "page": "Payment", "arguments": ["${SHOWN_TEXT}"], "soft": False, "assign": None},
            {"step": 10, "lines": ["    # Step 9: Uncheck stay in touch."], "keyword": "Uncheck Stay In Touch",
             "page": "Payment", "arguments": [], "soft": False, "assign": None},
            {"step": 11, "lines": ["    # Step 10: Type the card number (the provider's frame)."],
             "keyword": "Enter Card Number", "page": "Payment", "arguments": ["${CARD_NUMBER}"], "soft": False,
             "assign": None},
        ],
        "data": {"APP_URL": "", "SEARCH_TERM": "boots", "CURRENCY": "USD", "PRODUCT_NAME": "Canyon Boot",
                 "SIZE": "9 K", "CARD_NUMBER": "4111 1111 1111 1111", "SHOWN_TEXT": "Secure payment"},
    }

    @classmethod
    def setUpClass(cls):
        import functools
        import http.server
        import threading
        cls.site = tempfile.TemporaryDirectory()
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=cls.site.name)
        handler.func.log_message = lambda *args: None
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = cls.server.server_address[1]
        for name, html in cls.PAGES.items():
            path = Path(cls.site.name) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"<!doctype html><html><body>{html.replace('{port}', str(port))}</body></html>",
                            encoding="utf-8")
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.app_url = f"http://127.0.0.1:{port}/shop/index.html"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.site.cleanup()

    def publish(self, folder, parts=None, targets=("playwright", "playwright-ts")):
        import framework_publisher
        parts = as_model(parts or self.PARTS, shop_ops("CURRENCY_TEXT"))
        parts["data"]["APP_URL"] = parts["data"]["APP_URL"] or self.app_url
        generated = Path(folder) / "generated"
        (generated / "pay").mkdir(parents=True)
        (generated / "pay" / "generated_test.parts.json").write_text(json.dumps(parts), encoding="utf-8")
        apps = Path(folder) / "Apps"
        return framework_publisher.publish_framework("shop", "Shop", generated, apps, targets=list(targets)), \
            apps / "shop"

    def run_script(self, root, target, extra_path=None):
        import subprocess
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "QE_BROWSER": "headless", "QE_TIMEOUT_MS": "8000"}
        if extra_path:
            env["PYTHONPATH"] = os.pathsep.join([str(extra_path)] + [p for p in [env.get("PYTHONPATH")] if p])
        return subprocess.run([sys.executable, str(root / target / "tests" / "test_pay.py")],
                              capture_output=True, text=True, timeout=240, env=env)

    def test_files_frame_hops_and_shared_locators(self):
        with tempfile.TemporaryDirectory() as folder:
            (files, warnings), root = self.publish(folder)
            names = {path.relative_to(root).as_posix() for path in files}
            for target in ("playwright",):
                for name in ("support.py", "web_common.py", "requirements.txt", "pages/shop_home_page.py",
                             "pages/shop_payment_page.py", "tests/test_pay.py"):
                    self.assertIn(f"{target}/{name}", names)
            self.assertEqual(warnings, [])
            payment = json.loads((root / "Pages" / "locators" / "ShopPaymentPage.locators.json").read_text(encoding="utf-8"))
            self.assertEqual(payment["cardNumberInput"]["frame"], [{"primary": 'iframe[title="Card number"]'}])
            self.assertEqual(payment["cardNumberInput"]["primary"], "#cardNumber")
            page = (root / "playwright" / "pages" / "shop_home_page.py").read_text(encoding="utf-8")
            self.assertIn('self.click_as_user(self.locate("productNameItem", product_name=product_name))', page)
            self.assertIn("    def open_application(self, open_path=None):", page)
            self.assertIn("        self.open(open_path)", page)
            test = (root / "playwright" / "tests" / "test_pay.py").read_text(encoding="utf-8")
            self.assertIn("lambda: soft(shop_home_page.verify_currency, currency))", test)       # BUG-108: each call is a step
            self.assertIn("        read_size = step(page, \"7\", \"Read Size\", lambda: shop_product_detail_page.read_size())", test)
            self.assertIn("lambda: shop_product_detail_page.verify_size_label(read_size))", test)
            self.assertIn('lambda: shop_payment_page.verify_text_shown(shown_text))', test)
            self.assertIn("SESSION = None", test)
            app = json.loads((root / "app.json").read_text(encoding="utf-8"))
            self.assertEqual(app["loginPath"], "/shop/index.html")
            # The Robot form is the publish engine's (tests/test_publish_engine.py; FrameworkPublisher above).

    def test_targets_choose_the_frameworks(self):
        with tempfile.TemporaryDirectory() as folder:
            (files, _), root = self.publish(folder, targets=["playwright"])
            names = {path.relative_to(root).as_posix() for path in files}
            self.assertIn("playwright/tests/test_pay.py", names)
            self.assertIn("Pages/locators/ShopHomePage.locators.json", names)       # the scripts read them (a fresh folder: the new layout)
            self.assertFalse(any(n.startswith("playwright-ts/") or n.endswith(".robot") or n.endswith(".resource")
                                 for n in names), names)

    def test_a_withdrawn_frameworks_files_are_left_as_they_are(self):
        # ARC-44: a framework no longer offered (withdrawn_frameworks.json) is not written; the files an earlier
        # publish wrote for it in the project stay, listed and unchanged - never removed by the next publish.
        import script_language
        gone = sorted(script_language.withdrawn())
        self.assertTrue(gone)
        with tempfile.TemporaryDirectory() as folder:
            (_, _), root = self.publish(folder, targets=["playwright"])
            manifest = json.loads((root / ".generated.json").read_text(encoding="utf-8"))
            earlier = root / gone[0] / "tests" / "test_pay.py"
            earlier.parent.mkdir(parents=True)
            earlier.write_text("# written by an earlier publish\n", encoding="utf-8")
            import publish_engine
            manifest[f"{gone[0]}/tests/test_pay.py"] = publish_engine.digest(earlier.read_text(encoding="utf-8"))
            (root / ".generated.json").write_text(json.dumps(manifest), encoding="utf-8")
            import framework_publisher
            files, warnings = framework_publisher.publish_framework("shop", "Shop", Path(folder) / "generated",
                                                                    Path(folder) / "Apps", targets=["playwright"])
            self.assertTrue(earlier.exists(), warnings)
            self.assertEqual(earlier.read_text(encoding="utf-8"), "# written by an earlier publish\n")
            self.assertIn(f"{gone[0]}/tests/test_pay.py",
                          json.loads((root / ".generated.json").read_text(encoding="utf-8")))
            self.assertFalse(any(path.relative_to(root).as_posix().startswith(f"{gone[0]}/") for path in files))

    def test_an_older_script_project_keeps_its_files(self):
        # RUL-16: files the older script publisher listed (.generated-scripts.json) are written again as the
        # engine's own; a file edited by hand there is still kept.
        with tempfile.TemporaryDirectory() as folder:
            (_, _), root = self.publish(folder, targets=["robot", "playwright"])
            manifest = json.loads((root / ".generated.json").read_text(encoding="utf-8"))
            older = {path: manifest.pop(path) for path in list(manifest) if path.startswith("playwright/")}
            (root / ".generated.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / ".generated-scripts.json").write_text(json.dumps(older), encoding="utf-8")
            edited = root / "playwright" / "pages" / "shop_payment_page.py"
            edited.write_text(edited.read_text(encoding="utf-8") + "# mine", encoding="utf-8")
            import framework_publisher
            generated = Path(folder) / "generated"
            files, warnings = framework_publisher.publish_framework("shop", "Shop", generated, Path(folder) / "Apps",
                                                                    targets=["robot", "playwright"])
            # The older publisher's file is the engine's own now: in its manifest (NEW-244: a file already holding
            # this text is not written again, so it need not be in the written list).
            adopted = json.loads((root / ".generated.json").read_text(encoding="utf-8"))
            self.assertIn("playwright/pages/shop_home_page.py", adopted)
            self.assertTrue(set(older) <= set(adopted), set(older) - set(adopted))
            self.assertFalse(any("not written by this publisher" in w for w in warnings), warnings)
            # DEC-25: a hand edit is kept by the method merge, which says so per file (the older "edited by hand" line is gone).
            self.assertTrue(any("playwright/pages/shop_payment_page.py: your changes outside the methods" in w
                                for w in warnings), warnings)
            self.assertTrue(edited.read_text(encoding="utf-8").endswith("# mine"))
            self.assertFalse((root / ".generated-scripts.json").exists())

    def test_playwright_script_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder)
            result = self.run_script(root, "playwright")
        self.assertEqual(result.returncode, 0, result.stdout[-3000:] + result.stderr[-3000:])
        self.assertIn("PASS  test_pay", result.stdout)

    # ---- Playwright TypeScript: run with Playwright Test from a shared node_modules
    TS_RUNTIME = Path(_SRC).parent / "output" / "ts_runtime"

    def ts_project(self, root):
        """The published playwright-ts folder with node_modules: the runtime, installed once from its package.json."""
        import _winapi
        import shutil
        import subprocess
        ts = root / "playwright-ts"
        runtime = self.TS_RUNTIME
        wanted = json.loads((ts / "package.json").read_text(encoding="utf-8"))["devDependencies"]
        installed = runtime / "package.json"
        if not installed.exists() or json.loads(installed.read_text(encoding="utf-8")).get(
                "devDependencies") != wanted or not (runtime / "node_modules" / "@playwright" / "test").exists():
            runtime.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ts / "package.json", installed)
            subprocess.run("npm install --no-audit --no-fund", cwd=runtime, shell=True, check=True,
                           capture_output=True, timeout=900)
        _winapi.CreateJunction(str(runtime / "node_modules"), str(ts / "node_modules"))
        self.addCleanup(lambda: os.path.isdir(ts / "node_modules") and os.rmdir(ts / "node_modules"))
        return ts

    def npx(self, ts, command):
        import subprocess
        env = {**os.environ, "QE_BROWSER": "headless", "QE_TIMEOUT_MS": "8000"}
        return subprocess.run(f"npx {command}", cwd=ts, shell=True, capture_output=True, text=True,
                              encoding="utf-8", timeout=600, env=env)

    def test_typescript_files(self):
        with tempfile.TemporaryDirectory() as folder:
            (files, warnings), root = self.publish(folder)
            names = {path.relative_to(root).as_posix() for path in files}
            for name in ("support/webCommon.ts", "support/basePage.ts", "playwright.config.ts", "package.json",
                         "tsconfig.json", "pages/methods/ShopHomePage.ts", "pages/methods/ShopPaymentPage.ts",
                         "tests/pay.spec.ts"):
                self.assertIn(f"playwright-ts/{name}", names)
            page = (root / "playwright-ts" / "pages" / "methods" / "ShopHomePage.ts").read_text(encoding="utf-8")
            self.assertIn('await this.clickAsUser(this.locate("productNameItem", { product_name: productName }));',
                          page)
            spec = (root / "playwright-ts" / "tests" / "pay.spec.ts").read_text(encoding="utf-8")
            # each step runs inside step() (support/capture.ts): named in the report, its page captured where it fails
            self.assertIn('  await step(page, "3", "Verify Currency", () => soft(() => shopHomePage.verifyCurrency(currency)));', spec)
            # a check's page is a screenshot in the report once it passes; no other step takes one
            self.assertIn('shopHomePage.verifyCurrency(currency)));\n  await screenshot(page, "Step 3: Verify the currency.");\n',
                          spec)
            self.assertEqual(spec.count("await screenshot("), 1)
            self.assertIn('import { captureEnd, screenshot, step } from "../support/capture";', spec)
            self.assertIn('  let readSize = await step(page, "7", "Read Size", () => shopProductDetailPage.readSize());', spec)
            self.assertIn('  const productName = values["Product Name"] ?? missingColumn("Product Name");', spec)
            package = json.loads((root / "playwright-ts" / "package.json").read_text(encoding="utf-8"))
            self.assertIn("@playwright/test", package["devDependencies"])
            base = (root / "playwright-ts" / "support" / "basePage.ts").read_text(encoding="utf-8")
            self.assertNotIn('const SPOT_SCRIPT = "";', base)                  # filled in
            self.assertEqual(warnings, [])

    def test_typescript_test_runs_and_type_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder)
            ts = self.ts_project(root)
            run = self.npx(ts, "playwright test")
            check = self.npx(ts, "tsc --noEmit -p tsconfig.json")
            shots = [p.name for p in (ts / "results").rglob("*.png")]
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("1 passed", run.stdout)
        self.assertEqual(check.returncode, 0, check.stdout[-3000:])
        self.assertTrue(any(name.startswith("Step-3-Verify-the-currency") for name in shots), shots)

    def test_the_frameworks_config_json_sets_how_the_typescript_tests_run(self):
        settings = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ";", "DISABLE_SCREENSHOTS": True, "TIMEOUT": "9s",
                    "VIEWPORT": {"width": 1000, "height": 700}, "BROWSER": "chromium", "EXECUTION_REPORT": []}
        probe = ('import { test } from "@playwright/test";\n'
                 'import * as s from "../support/settings";\n'
                 'test("probe", async ({ page }) => {\n'
                 '  console.log("PROBE " + JSON.stringify({ timeout: s.timeoutMs(), configured: s.timeMs(s.frameworkSettings().TIMEOUT), '
                 'viewport: page.viewportSize(), '
                 'format: s.testDataFormat(), delimiter: s.dataDelimiter(), shots: s.failureScreenshot() }));\n'
                 '});\n')
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "config.json").write_text(json.dumps(settings), encoding="utf-8")
            _, root = self.publish(folder)
            data = sorted(path.name for path in (root / "Data").iterdir())
            ts = self.ts_project(root)
            (ts / "tests" / "probe.spec.ts").write_text(probe, encoding="utf-8")
            run = self.npx(ts, "playwright test")
            shots = [path.name for path in (ts / "results").rglob("*.png")]
            report = (ts / "results" / "report").exists()
        self.assertIn("pay.json", data, "TEST_DATA_FORMAT json: the data is written as JSON")
        self.assertNotIn("pay.xlsx", data)
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("2 passed", run.stdout, "the test reads its JSON data")
        line = next(l for l in run.stdout.splitlines() if "PROBE " in l)
        found = json.loads(line.split("PROBE ", 1)[1])
        # the run sets QE_TIMEOUT_MS=8000 (self.npx): a run's own setting wins over config.json's TIMEOUT
        self.assertEqual(found, {"timeout": 8000, "configured": 9000, "viewport": {"width": 1000, "height": 700},
                                 "format": "json", "delimiter": ";", "shots": "off"})
        self.assertEqual(shots, [], "DISABLE_SCREENSHOTS: not even the checks' screenshots")
        self.assertFalse(report, "EXECUTION_REPORT []: no report")

    def test_typescript_failing_check_fails(self):
        parts = json.loads(json.dumps(self.PARTS))
        parts["data"]["SIZE"] = "11 K"                        # no such option
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder, parts)
            ts = self.ts_project(root)
            run = self.npx(ts, "playwright test")
        self.assertNotEqual(run.returncode, 0, run.stdout[-3000:])
        self.assertIn("1 failed", run.stdout)

    def healing_parts(self):
        """The primaries of the search box and the card field no longer match; their fallbacks do."""

        parts = json.loads(json.dumps(self.PARTS))
        locators = {locator["name"]: locator for locator in parts["locators"]}
        locators["SEARCH_INPUT"].update(selector="#search-old", fallbacks=["#search-renamed", "input#search"])
        locators["CARD_NUMBER_INPUT"].update(selector='iframe[title="Card number"] >>> #cardNo', fallbacks=[
            'iframe[title="Card number"] >>> [aria-label="Card number"]',
            'iframe[name="other"] >>> #cardNumber'])     # another iframe: left out
        return parts

    def test_fallbacks_find_the_element_when_the_primary_does_not(self):
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder, self.healing_parts())
            home = json.loads((root / "Pages" / "locators" / "ShopHomePage.locators.json").read_text(encoding="utf-8"))
            payment = json.loads((root / "Pages" / "locators" / "ShopPaymentPage.locators.json").read_text(encoding="utf-8"))
            playwright = self.run_script(root, "playwright")
        self.assertEqual(home["searchInput"]["fallbacks"], ["#search-renamed", "input#search"])
        self.assertEqual(payment["cardNumberInput"]["fallbacks"], ['[aria-label="Card number"]'])
        self.assertEqual(home["currencyText"]["fallbacks"], [])
        self.assertEqual(playwright.returncode, 0, playwright.stdout[-3000:] + playwright.stderr[-3000:])
        self.assertIn("PASS  test_pay", playwright.stdout)

    def test_typescript_fallbacks_find_the_element(self):
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder, self.healing_parts())
            ts = self.ts_project(root)
            run = self.npx(ts, "playwright test")
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("1 passed", run.stdout)

    def test_a_fallback_finding_other_elements_does_not_make_the_primary_ambiguous(self):
        # The primary finds one element; the fallbacks find it and others (a class shared by two values on a page).
        parts = json.loads(json.dumps(self.PARTS))
        locators = {locator["name"]: locator for locator in parts["locators"]}
        locators["SEARCH_INPUT"].update(fallbacks=["body *"])
        locators["CURRENCY_TEXT"].update(fallbacks=["body span, body input"])
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder, parts, targets=("playwright", "playwright-ts"))
            python = self.run_script(root, "playwright")
            ts = self.ts_project(root)
            run = self.npx(ts, "playwright test")
        self.assertEqual(python.returncode, 0, python.stdout[-3000:] + python.stderr[-3000:])
        self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-2000:])
        self.assertIn("1 passed", run.stdout)

    def test_failing_check_fails_the_script(self):
        parts = json.loads(json.dumps(self.PARTS))
        parts["data"]["SIZE"] = "11 K"                        # no such option
        with tempfile.TemporaryDirectory() as folder:
            _, root = self.publish(folder, parts)
            result = self.run_script(root, "playwright")
            screenshot = (root / "playwright" / "results" / "pay-failure.png").exists()
        self.assertEqual(result.returncode, 1, result.stdout[-3000:])
        self.assertIn("FAIL  test_pay", result.stdout)
        self.assertTrue(screenshot)


class VisibleOnly(unittest.TestCase):
    """A structure-built selector can match hidden copies the crawl did not record: the visible one is meant."""

    ELEMENT = {"key": "closeButton", "selectors": [
        {"selector": "#close-offer", "kind": "id", "unique": True},
        {"selector": 'role=button[name="Close"s]', "kind": "role", "unique": True},
        {"selector": "button.close.js_modal-close", "kind": "class", "unique": True},
        {"selector": "body > div:nth-of-type(3) > button", "kind": "css-path", "unique": True},
    ]}

    def test_a_class_or_path_selector_acts_on_the_visible_element(self):
        self.assertEqual(generator.only_visible("button.close.js_modal-close", [self.ELEMENT]),
                         "button.close.js_modal-close >> visible=true")
        self.assertEqual(generator.only_visible("body > div:nth-of-type(3) > button", [self.ELEMENT]),
                         "body > div:nth-of-type(3) > button >> visible=true")

    def test_an_id_or_role_selector_is_left_as_it_is(self):
        self.assertEqual(generator.only_visible("#close-offer", [self.ELEMENT]), "#close-offer")
        self.assertEqual(generator.only_visible('role=button[name="Close"s]', [self.ELEMENT]),
                         'role=button[name="Close"s]')
        self.assertEqual(generator.only_visible("x >> visible=true", [self.ELEMENT]), "x >> visible=true")


class OverlappingTests(unittest.TestCase):
    """--overlap: tests at once, their lines whole and named (orchestrator.py)."""

    def test_lines_carry_their_tests_name(self):
        import io
        import threading
        import orchestrator
        stream = io.StringIO()
        output = orchestrator.ThreadPrefixedOutput(stream)

        def write(name):
            output.local.prefix = f"[{name}] "
            for n in range(50):
                output.write(f"{name} part ")
                output.write(f"{n}\n")
            output.write("unfinished")
            output.end_thread()

        threads = [threading.Thread(target=write, args=(name,)) for name in ("alpha", "beta")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        lines = stream.getvalue().splitlines()
        self.assertEqual(len(lines), 102)
        for line in lines:
            name = line[1:line.index("]")]
            self.assertTrue(line == f"[{name}] unfinished" or line.startswith(f"[{name}] {name} part "), line)

    def test_model_stages_share_one_lock(self):
        import orchestrator
        self.assertIs(orchestrator.STAGE_LOCKS["plan"], orchestrator.STAGE_LOCKS["locate"])
        self.assertNotIn("prune", orchestrator.STAGE_LOCKS)


if __name__ == "__main__":
    unittest.main()
