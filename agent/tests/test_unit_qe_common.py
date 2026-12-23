"""
Unit tests of the shared helpers (qe_common.py): step parsing, word matching of a step to an
element, stable selector choice and the step evidence gate. No model, no browser.

    python -m unittest agent.tests.test_unit_qe_common -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import qe_common as qc  # noqa: E402


def element(tag="button", role="button", text="", name="", selector="#el", **extra):
    entry = {"tag": tag, "role": role, "text": text, "name": name, "selector": selector}
    entry.update(extra)
    return entry


class TextHelpers(unittest.TestCase):
    def test_normalize_and_tokenize(self):
        self.assertEqual(qc.normalize_text(None), "")
        self.assertEqual(qc.normalize_text("  Save\n\t  Draft  "), "save draft")
        self.assertEqual(qc.tokenize_text("Sign-In, now!"), ["sign", "in", "now"])
        self.assertEqual(qc.tokenize_text(""), [])
        self.assertEqual(qc.tokenize_text(42), ["42"])

    def test_split_identifier(self):
        self.assertEqual(qc.split_identifier("saveDraftButton"), "save Draft Button")
        self.assertEqual(qc.split_identifier("main_menu-link"), "main menu link")
        self.assertEqual(qc.split_identifier(None), "")

    def test_meaningful_tokens_drop_stopwords(self):
        self.assertEqual(qc.meaningful_tokens("Click the Save button"), {"save"})
        self.assertEqual(qc.meaningful_tokens("verify that the"), set())

    def test_quoted_phrases(self):
        self.assertEqual(qc.extract_quoted_phrases('Click "Save" then "Close"'), ["Save", "Close"])
        self.assertEqual(qc.extract_quoted_phrases("Click 'Save' now"), ["Save"])
        # An apostrophe inside a word opens no quote.
        self.assertEqual(qc.extract_quoted_phrases("Open the user's 'Profile' tab."), ["Profile"])
        self.assertEqual(qc.extract_quoted_phrases('Empty "" quote'), [])

    def test_labels_of_any_language(self):
        # BUG-11: the tokenizer kept only a-z and 0-9: "Café" became "caf", a label in another script nothing.
        self.assertEqual(qc.tokenize_text("Café crème"), ["café", "crème"])
        self.assertEqual(qc.tokenize_text("Größe wählen"), ["größe", "wählen"])
        self.assertEqual(qc.tokenize_text("Войти в систему"), ["войти", "в", "систему"])
        self.assertEqual(qc.tokenize_text("Sign-In_now"), ["sign", "in", "now"], "an underscore still separates")
        self.assertEqual(qc.meaningful_tokens("Click the Café button"), {"café"})

    def test_curly_quotes(self):
        # BUG-11: curly quotes were missed by two of the step patterns.
        self.assertEqual(qc.extract_quoted_phrases("Click “Save” then ‘Close’."), ["Save", "Close"])
        self.assertEqual(qc.extract_quoted_phrases("Open the user’s ‘Profile’ tab"), ["Profile"])
        self.assertEqual(qc.extract_expected_value("Verify the title is “Hello”", "VERIFY"), "Hello")

    def test_a_project_extends_word_lists(self):
        base = {"words": ["click"], "nested": {"list": ["a"], "text": "kept"}, "other": ["x"]}
        extra = {"words": ["klicken", "click", 3], "nested": {"list": ["b"], "text": "ignored", "new": ["n"]},
                 "unknown": ["u"]}
        self.assertEqual(qc.extended(base, extra), {"words": ["click", "klicken"],
                                                    "nested": {"list": ["a", "b"], "text": "kept"},
                                                    "other": ["x"]})
        self.assertEqual(qc.extended(base, {}), base)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(json.dumps({"action_catalog.json": {"words": ["w"]}}), encoding="utf-8")
            with mock.patch.dict(os.environ, {qc.OVERRIDES_ENV: str(path)}):
                self.assertEqual(qc.settings_extension("action_catalog.json"), {"words": ["w"]})
                self.assertEqual(qc.settings_extension("other.json"), {})
            with mock.patch.dict(os.environ, {qc.OVERRIDES_ENV: ""}):
                self.assertEqual(qc.settings_extension("action_catalog.json"), {})

    def test_load_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.json"
            path.write_text(json.dumps({"a": 1}), encoding="utf-8")
            self.assertEqual(qc.load_json(str(path)), {"a": 1})
            with self.assertRaises(FileNotFoundError):
                qc.load_json(str(Path(tmp) / "missing.json"))


class ExtractTestSteps(unittest.TestCase):
    def test_steps_are_numbered_and_trimmed(self):
        steps = qc.extract_test_steps({"steps": [
            {"action": " CLICK ", "description": " Click Save "},
            "not a step",
            {"step": 7, "action": "TYPE", "description": "Enter the email", "data": "  a@example.com ",
             "data_kind": "email", "label": "7a", "unknown": "dropped"},
            {"action": "TYPE", "description": "Enter nothing", "data": "   "},
        ]})
        self.assertEqual(steps[0], {"step": 1, "action": "CLICK", "description": "Click Save"})
        self.assertEqual(steps[1]["step"], 7)
        self.assertEqual(steps[1]["data"], "a@example.com")
        self.assertEqual(steps[1]["data_kind"], "email")
        self.assertEqual(steps[1]["label"], "7a")
        self.assertNotIn("unknown", steps[1])
        self.assertEqual(steps[2]["step"], 4, "the position counts the skipped entry")
        self.assertNotIn("data", steps[2], "blank data is no data")

    def test_steps_must_be_a_list(self):
        with self.assertRaises(ValueError):
            qc.extract_test_steps({"steps": {"1": "Click"}})
        self.assertEqual(qc.extract_test_steps({}), [])


class DomGetters(unittest.TestCase):
    def test_name_text_tag_fallbacks(self):
        self.assertEqual(qc.get_dom_name({"accessible_name": "Save"}), "Save")
        self.assertEqual(qc.get_dom_name({"aria_label": "Close"}), "Close")
        self.assertEqual(qc.get_dom_text({"inner_text": "Hello"}), "Hello")
        self.assertEqual(qc.get_dom_tag({"tag_name": "a"}), "a")
        self.assertEqual(qc.get_dom_role({}), "")

    def test_selector_forms(self):
        self.assertEqual(qc.get_dom_selector({"selector": "  #save "}), "#save")
        self.assertEqual(qc.get_dom_selector({"selector": {"selector": "#a", "kind": "id"}}), "#a")
        self.assertEqual(qc.get_dom_selector({"selector": {"css": "div.a"}}), "div.a")
        self.assertEqual(qc.get_dom_selector({"selectors": [
            {"selector": "div > button", "kind": "css-path"}, {"selector": "#save", "kind": "id"}]}), "#save")
        self.assertEqual(qc.get_dom_selector({"selectors": "  #b "}), "#b")
        self.assertEqual(qc.get_dom_selector({"selectors": {"unique": {"selector": "#u"}}}), "#u")
        self.assertEqual(qc.get_dom_selector({"selectors": {"xpath": "//a"}}), "//a")
        self.assertEqual(qc.get_dom_selector({"selector": {"kind": "id"}}), "")
        self.assertEqual(qc.get_dom_selector({}), "")


class StableSelectorChoice(unittest.TestCase):
    def test_rank_of_each_kind(self):
        self.assertEqual(qc.selector_kind_rank({"selector": "#save", "kind": "id"}), 0)
        self.assertEqual(qc.selector_kind_rank({"selector": 'role=button[name="Save"s]', "kind": "role"}), 1)
        self.assertEqual(qc.selector_kind_rank({"selector": 'role=button[name=/Save/i]', "kind": "role"}), 7)
        self.assertIsNone(qc.selector_kind_rank({"selector": "#save", "kind": "id", "unique": False}))
        self.assertIsNone(qc.selector_kind_rank({"selector": "internal:text=Save", "kind": "text"}))
        self.assertIsNone(qc.selector_kind_rank({"selector": "  ", "kind": "id"}))
        self.assertIsNone(qc.selector_kind_rank({"selector": None, "kind": "id"}))
        self.assertIsNone(qc.selector_kind_rank({"selector": "unknown", "kind": "getByText"}))

    def test_icon_glyphs_are_never_emitted(self):
        glyph = ""
        self.assertIsNone(qc.selector_kind_rank({"selector": f'role=button[name="{glyph} Save"s]', "kind": "role"}))

    def test_low_but_stable(self):
        self.assertTrue(qc.low_but_stable("#customerProfileFormSubmitButtonForTheAccountPage"))
        self.assertTrue(qc.low_but_stable('[name="customer_profile_email_address"]'))
        self.assertTrue(qc.low_but_stable("[name=customer_email]"))
        self.assertFalse(qc.low_but_stable("#field123"), "digits are a generated mark")
        self.assertFalse(qc.low_but_stable("#ember-view"), "framework counter")
        self.assertFalse(qc.low_but_stable("#a1b2c3d4e5f6a7b8"))
        self.assertFalse(qc.low_but_stable("div.save"), "not an id or name")

    def test_low_trusted_ranks_between_name_and_anchored(self):
        rank = qc.selector_kind_rank({"selector": "#customerProfileFormSubmitButton", "kind": "id-low"})
        self.assertGreater(rank, qc.SELECTOR_KIND_PRIORITY["name"])
        self.assertLess(rank, qc.SELECTOR_KIND_PRIORITY["anchored"])
        self.assertIsNone(qc.selector_kind_rank({"selector": "#input-1234", "kind": "id-low"}))

    def test_choose_most_stable(self):
        selectors = [
            {"selector": "div > button:nth-of-type(2)", "kind": "css-path"},
            {"selector": "button.save", "kind": "class"},
            {"selector": '[aria-label="Save"]', "kind": "aria-label"},
        ]
        self.assertEqual(qc.choose_stable_selector(selectors), '[aria-label="Save"]')

    def test_list_order_breaks_ties(self):
        selectors = [{"selector": "[data-a='1']", "kind": "data"}, {"selector": "[data-testid='s']", "kind": "testid"}]
        self.assertEqual(qc.choose_stable_selector(selectors), "[data-a='1']")

    def test_unknown_and_bad_entries(self):
        self.assertEqual(qc.choose_stable_selector([]), "")
        self.assertEqual(qc.choose_stable_selector([None, 5]), "")
        # A plain string (no kind) is allowed, but after every known kind.
        self.assertEqual(qc.choose_stable_selector(["text=Save", {"selector": "//button", "kind": "xpath"}]),
                         "//button")
        self.assertEqual(qc.choose_stable_selector(["text=Save"]), "text=Save")
        # A named kind the list does not know, an ambiguous one and an internal engine are left out.
        self.assertEqual(qc.choose_stable_selector([
            {"selector": "getByText('Save')", "kind": "getByText"},
            {"selector": "button", "unique": False},
            "internal:role=button",
        ]), "")


class ExpectedValues(unittest.TestCase):
    def test_only_select_and_verify(self):
        self.assertEqual(qc.extract_expected_value('Click "Save"', "CLICK"), "")
        self.assertEqual(qc.extract_expected_value('Select "Blue"', " select "), "Blue")

    def test_arguments_come_first(self):
        self.assertEqual(qc.extract_expected_value('Verify "Hello"', "VERIFY", {"skip": "  ", "value": 5}), "5")
        self.assertEqual(qc.extract_expected_value('Verify "Hello"', "VERIFY", {"x": None, "y": ["a"]}), "Hello")
        self.assertEqual(qc.extract_expected_value('Verify "Hello"', "VERIFY", "not a dict"), "Hello")

    def test_trailing_phrasing(self):
        self.assertEqual(qc.extract_expected_value("Verify the status is Active.", "VERIFY"), "Active")
        self.assertEqual(qc.extract_expected_value("Verify the count changes to 3", "VERIFY"), "3")
        self.assertEqual(qc.extract_expected_value("Verify the page has Welcome text in the page", "VERIFY"),
                         "Welcome")
        self.assertEqual(qc.extract_expected_value("Verify the header", "VERIFY"), "")

    def test_trim_value(self):
        self.assertEqual(qc.trim_value("the Ready message"), "Ready")
        self.assertEqual(qc.trim_value("Welcome text in the page"), "Welcome")
        self.assertEqual(qc.trim_value("text"), "text", "a lone kind word is the value")
        self.assertEqual(qc.trim_value("Order placed."), "Order placed")

    def test_read_reference_strips_cue_words(self):
        self.assertEqual(qc.read_reference("Verify the total equals amount read in step 2"),
                         {"phrase": "amount read in step 2", "step": "2"})
        self.assertEqual(qc.read_reference("Type the code read from step 3.1 here")["step"], "3.1")
        self.assertIsNone(qc.read_reference(None))


class ExtractTarget(unittest.TestCase):
    def test_patterns(self):
        self.assertEqual(qc.extract_target("Click on Save.", "CLICK"), "Save")
        self.assertEqual(qc.extract_target("Click the Close icon", "CLICK"), "Close icon")
        self.assertEqual(qc.extract_target('Select "Blue" from the colour list', "SELECT"), "Blue")
        self.assertEqual(qc.extract_target("Select 'Large'", "SELECT"), "Large")
        self.assertEqual(qc.extract_target("Select Medium from the size list", "SELECT"), "Medium")
        self.assertEqual(qc.extract_target("Wait for the results panel to appear.", "WAIT"), "results panel")
        self.assertEqual(qc.extract_target("Verify that the total is 10.", "VERIFY"), "total is 10")
        self.assertEqual(qc.extract_target("Open settings", "OPEN"), "Open settings")
        self.assertEqual(qc.extract_target("   ", "CLICK"), "")


class PlacePhrases(unittest.TestCase):
    def test_split_at_the_last_place_phrase(self):
        self.assertEqual(qc.split_place('Click "Close" next to "Newsletter"'), ('Click "Close"', '"Newsletter"'))
        self.assertEqual(qc.split_place("Click Save in the form below the table"),
                         ("Click Save in the form", "the table"))
        self.assertEqual(qc.split_place("Click Save"), ("Click Save", ""))
        self.assertEqual(qc.split_place(None), ("", ""))

    def test_context_tokens_skip_page_containers(self):
        tokens = qc.element_context_tokens({
            "section": {"label": "Billing", "heading": "Address"},
            "parent": {"tag": "div", "id": "shippingForm", "classes": ["form-row"]},
            "grandparent": {"tag": "body", "id": "pageBody", "classes": ["home"]},
            "nearby_text": "Postcode",
        })
        self.assertEqual(tokens, {"billing", "address", "shipping", "form", "row", "postcode"})

    def test_located_target(self):
        close = element(text="", name="Close", parent={"tag": "div", "classes": ["newsletter-popup"]})
        ok, reason = qc.evaluate_located_target("Click the Close button in the newsletter popup", "CLICK", close)
        self.assertTrue(ok, reason)
        self.assertIn("newsletter", reason)
        ok, _ = qc.evaluate_located_target("Click the Close button in the cart drawer", "CLICK", close)
        self.assertFalse(ok)
        ok, _ = qc.evaluate_located_target('Click "Dismiss" in the newsletter popup', "CLICK", close)
        self.assertFalse(ok, "a quoted label must be on the element")
        self.assertEqual(qc.evaluate_located_target("Click Close", "CLICK", close), (False, ""))


class Identifiers(unittest.TestCase):
    def test_identifier_attribute(self):
        el = {"attributes": {"value": "submit-order", "data-action": "save_draft", "class": "btn go-next",
                             "title": "form-title"}}
        self.assertEqual(qc.identifier_attribute("submit-order", el), "value")
        self.assertEqual(qc.identifier_attribute('"SAVE_DRAFT"', el), "data-action")
        self.assertEqual(qc.identifier_attribute("go-next", el), "class")
        self.assertEqual(qc.identifier_attribute("form-title", el), "", "title is not an identifier attribute")
        self.assertEqual(qc.identifier_attribute("Submit", {"attributes": {"name": "submit"}}), "",
                         "a plain word is no identifier")
        self.assertEqual(qc.identifier_attribute("a-b", {"attributes": "bad"}), "")

    def test_evidence_tokens_drop_merge_suffix(self):
        tokens = qc.element_evidence_tokens({"key": "saveButton@7.2", "attributes": {"id": "main_save"},
                                             "title": "Store", "placeholder": "Name", "text": "OK"})
        self.assertEqual(tokens, {"save", "button", "main", "store", "name", "ok"})
        self.assertNotIn("7", tokens)


class StepEvidence(unittest.TestCase):
    def test_needs_a_selector(self):
        self.assertEqual(qc.evaluate_step_evidence({"action": "CLICK", "description": "Click Save"},
                                                   element(text="Save", selector=""))[0], False)

    def test_click_needs_a_clickable_element(self):
        ok, reason = qc.evaluate_step_evidence({"action": "CLICK", "description": "Click Save"},
                                               element(tag="div", role="", text="Save"))
        self.assertFalse(ok)
        self.assertIn("not clickable", reason)
        self.assertTrue(qc.is_clickable(element(tag="div", role="tab")))

    def test_a_custom_control_the_scan_marks_clickable_takes_a_click(self):
        # NEW-174: no link or button role, but a click handler or a place in the tab order (the rule NEW-137 added
        # for the route): the gate takes it as the route does.
        click = {"action": "CLICK", "description": "Click Size 9"}
        for attributes in ({"tabindex": "0"}, {"onclick": "go()"}):
            with self.subTest(attributes=attributes):
                ok, reason = qc.evaluate_step_evidence(click, element(tag="div", role="", text="Size 9",
                                                                      attributes=attributes))
                self.assertTrue(ok, reason)
        for other in ({"attributes": {"tabindex": "-1"}}, {"attributes": {}},
                      {"attributes": {"onclick": "go()"}, "text_pass": True}):
            with self.subTest(other=other):
                ok, reason = qc.evaluate_step_evidence(click, element(tag="div", role="", text="Size 9", **other))
                self.assertEqual((ok, reason), (False, "element is not clickable"))

    def test_select_and_verify_need_the_value_on_the_element(self):
        step = {"action": "VERIFY", "description": "Verify the status", "expected_value": "Order placed"}
        self.assertTrue(qc.evaluate_step_evidence(step, element(tag="p", role="", text="Your order placed"))[0])
        self.assertFalse(qc.evaluate_step_evidence(step, element(tag="p", role="", text="Order failed"))[0])

    def test_select_ignores_numbers_verify_does_not(self):
        option = element(tag="select", role="combobox", text="Basic item 9876")
        select = {"action": "SELECT", "description": "Select item", "expected_value": "Basic item 1234"}
        verify = dict(select, action="VERIFY")
        self.assertTrue(qc.evaluate_step_evidence(select, option)[0])
        self.assertFalse(qc.evaluate_step_evidence(verify, option)[0])

    def test_a_value_is_matched_whole_and_in_order(self):
        # BUG-04: an order-free token match took "$1,100.00" for "$100.00", and a Select's numbers were dropped
        # for every element, so options differing only by their numbers were interchangeable.
        verify = {"action": "VERIFY", "description": "Verify the total", "expected_value": "$100.00"}
        self.assertFalse(qc.evaluate_step_evidence(verify, element(tag="p", role="", text="Total $1,100.00"))[0])
        self.assertTrue(qc.evaluate_step_evidence(verify, element(tag="p", role="", text="Total: $100.00"))[0])
        self.assertTrue(qc.evaluate_step_evidence(dict(verify, expected_value="$100"),
                                                  element(tag="p", role="", text="$100.00"))[0], "zero decimals")
        # A thousands group is not a decimal part: "$5,000" is not "$5", "$1,000" is not "$1.00".
        for wanted, shown in (("$5", "$5,000"), ("$5,000", "$5"), ("$1.00", "$1,000"), ("$1,000", "$1.00"),
                              ("$1", "$1.000")):
            self.assertFalse(qc.evaluate_step_evidence(dict(verify, expected_value=wanted),
                                                       element(tag="p", role="", text=shown))[0], (wanted, shown))
        for wanted, shown in (("$1,000", "$1,000.00"), ("$5", "$5.0"), ("5", "5,00")):
            self.assertTrue(qc.evaluate_step_evidence(dict(verify, expected_value=wanted),
                                                      element(tag="p", role="", text=shown))[0], (wanted, shown))
        # A negative amount keeps its sign: "$100.00" is not shown by "-$100.00" or "($100.00)", nor the other way.
        for wanted, shown in (("$100.00", "-$100.00"), ("$100.00", "Total: $-100.00"), ("$100.00", "($100.00)"),
                              ("$100.00", "(100.00)"), ("$100.00", "−$100.00"), ("-$100.00", "$100.00"),
                              ("($100.00)", "Total $100.00"), ("-5", "5"), ("5", "-5.00")):
            self.assertFalse(qc.evaluate_step_evidence(dict(verify, expected_value=wanted),
                                                       element(tag="p", role="", text=shown))[0], (wanted, shown))
        for wanted, shown in (("-$100.00", "Total -$100.00"), ("-$100", "-$100.00"), ("($100.00)", "-$100.00"),
                              ("-5", "-5,00"), ("$100.00", "Total - $100.00"), ("3", "Items (3)"),
                              ("5", "Pages 2-5"), ("2024-01-05", "Due 2024-01-05"), ("-$1,000", "-$1,000.00"),
                              ("6789", "Card ****-6789")):
            self.assertTrue(qc.evaluate_step_evidence(dict(verify, expected_value=wanted),
                                                      element(tag="p", role="", text=shown))[0], (wanted, shown))
        self.assertEqual(qc.value_words("-$1,100.00 and ($5.00) of 5-3"), ["-1,100.00", "and", "-5.00", "of", "5", "3"])
        self.assertFalse(qc.evaluate_step_evidence(dict(verify, expected_value="placed order"),
                                                   element(tag="p", role="", text="Order placed"))[0], "order")
        select = {"action": "SELECT", "description": "Select size", "expected_value": "Size 10"}
        self.assertFalse(qc.evaluate_step_evidence(select, element(tag="li", role="option", text="Size 8"))[0])
        self.assertTrue(qc.evaluate_step_evidence(select, element(tag="li", role="option", text="Size 10"))[0])
        self.assertTrue(qc.evaluate_step_evidence(select, element(tag="div", role="combobox", text="Size 8"))[0],
                        "the list control stands for its options")
        self.assertTrue(qc.shows_value("Café crème", element(text="Un café crème")), "letters of any script")
        self.assertTrue(qc.shows_value("Save", element(name="Save", text="Save changes")))
        self.assertTrue(qc.is_list_control({"tag": "div", "attributes": {"aria-haspopup": "listbox"}}))
        self.assertFalse(qc.is_list_control({"tag": "div", "attributes": "not a dict"}))

    def test_quoted_text_and_token_coverage(self):
        save = element(text="Save changes")
        self.assertEqual(qc.evaluate_step_evidence({"action": "CLICK", "description": 'Click "Save changes"'}, save),
                         (True, "element contains the quoted step text"))
        ok, reason = qc.evaluate_step_evidence({"action": "CLICK", "description": "Click the Save changes button"},
                                               save)
        self.assertTrue(ok)
        self.assertIn("coverage 100%", reason)
        ok, reason = qc.evaluate_step_evidence({"action": "CLICK", "description": "Click the Delete account link"},
                                               save)
        self.assertFalse(ok)
        self.assertIn("only 0%", reason)

    def test_no_target(self):
        self.assertEqual(qc.evaluate_step_evidence({"action": "CLICK", "description": "Click the button"},
                                                   element(text="Save")),
                         (False, "step has no identifiable target"))

    def test_identifier_names_the_element(self):
        el = element(tag="button", text="Continue", attributes={"value": "submit-shipping"})
        self.assertEqual(qc.evaluate_step_evidence({"action": "CLICK", "description": "Click on submit-shipping"}, el),
                         (True, "named by its value attribute"))


class CapabilityMap(unittest.TestCase):
    def test_build_step_capability_map(self):
        plan = {"test_mapping": [
            {"source_step": "2", "capability": " Login ", "arguments": {"user": "a"}},
            {"source_step": "x", "capability": "Bad"},
            "not a mapping",
            {"source_step": 3, "capability": None, "arguments": ["not", "dict"]},
        ]}
        self.assertEqual(qc.build_step_capability_map(plan), {
            2: {"capability": "Login", "arguments": {"user": "a"}},
            3: {"capability": "", "arguments": {}},
        })
        self.assertEqual(qc.build_step_capability_map(None), {})
        self.assertEqual(qc.build_step_capability_map({"test_mapping": None}), {})


class PositionSelectorTests(unittest.TestCase):
    def test_position_chains_are_recognised_and_stable_selectors_are_not(self):
        for fragile in ("iframe >> nth=4", "iframe[title='x'] >> nth=0 >>> role=button", "ul li >> nth=-1",
                        "li:nth-child(2)", "tr:nth-of-type(3) td", "li:nth-last-child(1)",
                        "xpath=//div/ul/li[3]", "//div[2]/a", "(//a)[1]", "xpath=//li[last()]",
                        "li:first-child", "li:last-child a", "p:only-child", "td:first-of-type", "td:last-of-type",
                        "li:nth-last-of-type(2)", ":nth-match(button, 2)", "ul > li:first-child > a"):
            self.assertTrue(qc.is_position_selector(fragile), fragile)
        for stable in ("#save", 'role=button[name="Save"s]', "[data-testid='pay']", "a[href='/x']",
                       "xpath=//button[@id='go']", "text=nth=", 'a[title="[1]"]', "[data-x='[2]']", "xpath=//a[@title='[1]x']",
                       "div.first-child-box", "a:first-child-like", "#last-of-typewriter", "", None):
            self.assertFalse(qc.is_position_selector(stable), stable)


if __name__ == "__main__":
    unittest.main()
