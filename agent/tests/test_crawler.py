r"""
Unit tests for M1 of the state-transition crawler: compare_scans and
state_id. No browser - everything runs on hand-made scan dicts.

Run with:
    .venv\Scripts\python.exe -m unittest discover -s agent\tests -v
"""

import gzip
import json
import os
import sys
import unittest

# Make agent/src importable (works with or without -t top-level dir).
_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawler  # noqa: E402
from crawler import _normalize_numbers, compare_scans, state_id


# ---------------------------------------------------------------
# Scan fixtures (recorder n.scan.json shape)
# ---------------------------------------------------------------

def el(key, role="", name="", text="", tag="div", aria=None, attrs=None,
       selectors=None):
    return {
        "key": key,
        "element": {
            "tag": tag,
            "role": role,
            "accessibleName": name,
            "text": text,
            "aria": aria or {},
            "attributes": attrs or {},
            "selectors": selectors or [],
        },
    }


def scan(url, elements):
    return {
        "version": "1",
        "tool": "recorder",
        "meta": {"url": url, "title": "t", "page": "Home", "build": "crawler"},
        "elements": elements,
    }


class TestCompareScans(unittest.TestCase):

    def test_identical_scans_no_change(self):
        e = el("btn", "button", "Save & Continue", "Save & Continue")
        before = scan("https://app.example/x", [e])
        after = scan("https://app.example/x", [el("btn", "button",
                                                   "Save & Continue", "Save & Continue")])

        effects = compare_scans(before, after)

        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])
        self.assertEqual(effects["changed"], [])
        self.assertFalse(effects["dialog_opened"])
        self.assertFalse(effects["dialog_closed"])

    def test_element_removed(self):
        e = el("btn", "button", "Submit", "Submit")
        before = scan("https://app.example/x", [e])
        after = scan("https://app.example/x", [])

        effects = compare_scans(before, after)

        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], ["btn"])
        self.assertEqual(effects["changed"], [])

    def test_dialog_added(self):
        before = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
        ])
        after = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
            el("countryDialog", "dialog", "Country Selector"),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["added"], ["countryDialog"])
        self.assertEqual(effects["removed"], [])
        self.assertEqual(effects["changed"], [])
        self.assertTrue(effects["dialog_opened"])
        self.assertFalse(effects["dialog_closed"])

    def test_dialog_removed(self):
        before = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
            el("countryDialog", "alertdialog", "Country Selector"),
        ])
        after = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["removed"], ["countryDialog"])
        self.assertTrue(effects["dialog_closed"])
        self.assertFalse(effects["dialog_opened"])

    def test_aria_expanded_flipped(self):
        before = scan("https://app.example/x", [
            el("sort", "button", "Sort", "Sort",
               attrs={"aria-expanded": "false"}, aria={"expanded": False}),
        ])
        after = scan("https://app.example/x", [
            el("sort", "button", "Sort", "Sort",
               attrs={"aria-expanded": "true"}, aria={"expanded": True}),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])
        self.assertEqual(effects["changed"], ["sort"])

    def test_text_changed_is_changed(self):
        before = scan("https://app.example/x", [
            el("cart", "button", "View Cart (0)", "View Cart (0)"),
        ])
        after = scan("https://app.example/x", [
            el("cart", "button", "View Cart (3)", "View Cart (3)"),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], ["cart"])
        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])

    def test_class_only_change_is_restyled(self):
        before = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "a"}),
        ])
        after = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "a is-active"}),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], [])
        self.assertEqual(effects["restyled"], ["tab"])

    def test_class_order_is_not_a_change(self):
        before = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "a b"}),
        ])
        after = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "b  a"}),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], [])
        self.assertEqual(effects["restyled"], [])

    def test_state_and_class_change_is_changed_not_restyled(self):
        before = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "a", "aria-selected": "false"}),
        ])
        after = scan("https://app.example/x", [
            el("tab", "tab", "Sale", attrs={"class": "a active", "aria-selected": "true"}),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], ["tab"])
        self.assertEqual(effects["restyled"], [])

    def test_other_aria_attribute_change_is_changed(self):
        before = scan("https://app.example/x", [
            el("acc", "button", "Details", attrs={"aria-pressed": "false"}),
        ])
        after = scan("https://app.example/x", [
            el("acc", "button", "Details", attrs={"aria-pressed": "true"}),
        ])

        self.assertEqual(compare_scans(before, after)["changed"], ["acc"])

    def test_interleaved_calls_do_not_share_state(self):
        pair_one = (
            scan("https://app.example/x", [el("a", "button", "A"), el("b", "button", "B")]),
            scan("https://app.example/x", [el("a", "button", "A")]),
        )
        pair_two = (
            scan("https://app.example/y", [el("c", "link", "C")]),
            scan("https://app.example/y", [el("c", "link", "C"), el("d", "link", "D")]),
        )

        alone_one = compare_scans(*pair_one)
        alone_two = compare_scans(*pair_two)
        interleaved = [compare_scans(*pair_one), compare_scans(*pair_two), compare_scans(*pair_one)]

        self.assertEqual(interleaved, [alone_one, alone_two, alone_one])
        self.assertEqual(alone_one["removed"], ["b"])
        self.assertEqual(alone_two["added"], ["d"])

    def test_value_changed_is_changed(self):
        before = scan("https://app.example/x", [
            el("q", "searchbox", attrs={"value": "", "class": "i"}),
        ])
        after = scan("https://app.example/x", [
            el("q", "searchbox", attrs={"value": "boots", "class": "i"}),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], ["q"])

    def test_elements_matched_by_selector_when_names_collide(self):
        # Two buttons with no accessible name; only the id selector
        # distinguishes them, so a name change on one must be "changed"
        # rather than "added/removed".
        sel = lambda s: [{"selector": s, "kind": "id", "unique": True}]
        before = scan("https://app.example/x", [
            el("a", "button", "", "", selectors=sel("#a")),
            el("b", "button", "", "", selectors=sel("#b")),
        ])
        after = scan("https://app.example/x", [
            el("a", "button", "", "", selectors=sel("#a"),
               attrs={"aria-expanded": "true"}),
            el("b", "button", "", "", selectors=sel("#b")),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])
        self.assertEqual(effects["changed"], ["a"])

    def test_css_path_selector_not_used_for_matching(self):
        # A css-path selector must not be treated as unique identity
        # evidence; key still matches the pair.
        before = scan("https://app.example/x", [
            el("a", "button", "Go", "Go",
               selectors=[{"selector": "body > div > button",
                           "kind": "css-path", "unique": True}]),
        ])
        after = scan("https://app.example/x", [
            el("a", "button", "Go", "Go",
               selectors=[{"selector": "body > div > button",
                           "kind": "css-path", "unique": True}]),
        ])

        effects = compare_scans(before, after)

        self.assertEqual(effects["changed"], [])          # matched by key
        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])


class TestStateId(unittest.TestCase):

    def test_identical_scans_same_id(self):
        e = el("btn", "button", "Save & Continue", "Save & Continue")
        scan1 = scan("https://app.example/x", [e])
        scan2 = scan("https://app.example/x", [
            el("btn", "button", "Save & Continue", "Save & Continue")])

        self.assertEqual(state_id(scan1), state_id(scan2))

    def test_prices_in_names_do_not_change_id(self):
        before = scan("https://app.example/x", [
            el("total", "div", "Total: $19.99", "Total: $19.99"),
        ])
        after = scan("https://app.example/x", [
            el("total", "div", "Total: $29.99", "Total: $29.99"),
        ])

        self.assertEqual(state_id(before), state_id(after))

    def test_counts_in_names_do_not_change_id(self):
        before = scan("https://app.example/x", [
            el("cart", "button", "View Cart (3)", "View Cart (3)"),
        ])
        after = scan("https://app.example/x", [
            el("cart", "button", "View Cart (12)", "View Cart (12)"),
        ])

        self.assertEqual(state_id(before), state_id(after))

    def test_tiny_helper_elements_coming_or_going_are_the_same_state(self):
        def page(*extra):
            return scan("https://app.example/x", [
                el("menu", "menuitem", "Men"),
                el("box", "checkbox", "Gift", aria={"checked": "false"}),
                el("go", "button", "Go"),
            ] + list(extra))

        def at(element, width, height):
            element["element"]["rect"] = {"x": 1, "y": 1, "width": width, "height": height}
            return element

        near = crawler.near_match
        helper = at(el("tmp", "textbox", "tmp-input", tag="input"), 8, 6)       # a script's 8 x 6 px input
        self.assertNotEqual(state_id(page()), state_id(page(helper)))
        self.assertTrue(near(page(), page(helper)))
        self.assertTrue(near(page(helper), page()))

        self.assertFalse(near(page(), page(at(el("more", "button", "Load more"), 120, 40))),
                         "a usable control coming is another state")
        self.assertFalse(near(page(), page(el("more", "button", "Load more"))), "no size: not taken as tiny")
        ticked = page()
        ticked["elements"][1]["element"]["aria"] = {"checked": "true"}
        self.assertFalse(near(page(), ticked), "a ticked box is another state")
        self.assertFalse(near(page(), page(at(el("d", "dialog", "Country"), 4, 4))), "a dialog is another state")
        other = page(helper)
        other["meta"]["url"] = "https://app.example/y"
        self.assertFalse(near(page(), other), "another URL is another page")
        self.assertFalse(near(page(), page()), "the same id is no near match")

    def test_dialog_open_changes_id(self):
        closed = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
        ])
        opened = scan("https://app.example/x", [
            el("menu", "menuitem", "Men"),
            el("countryDialog", "dialog", "Country Selector"),
        ])

        self.assertNotEqual(state_id(closed), state_id(opened))

    def test_tracking_query_params_ignored(self):
        base = "https://app.example/x"
        s1 = scan(f"{base}?sort=price", [el("btn", "button", "Go")])
        s2 = scan(f"{base}?sort=price&utm_source=email&gclid=xyz",
                  [el("btn", "button", "Go")])

        self.assertEqual(state_id(s1), state_id(s2))

    def test_query_param_order_does_not_matter(self):
        base = "https://app.example/x"
        s1 = scan(f"{base}?sort=price&foo=1", [el("btn", "button", "Go")])
        s2 = scan(f"{base}?foo=1&sort=price", [el("btn", "button", "Go")])

        self.assertEqual(state_id(s1), state_id(s2))

    def test_config_ignore_query_params(self):
        base = "https://app.example/x"
        s1 = scan(f"{base}?sort=price&foo=1", [el("btn", "button", "Go")])
        s2 = scan(f"{base}?sort=price&foo=2", [el("btn", "button", "Go")])

        # Different foo values are different states until foo is ignored.
        self.assertNotEqual(state_id(s1), state_id(s2))
        page = {"name": "x", "ignore_query_params": ["foo"]}
        self.assertEqual(state_id(s1, page), state_id(s2, page))
        self.assertEqual(state_id(s1, ignore_query_params=["foo"]),
                         state_id(s2, ignore_query_params=["foo"]))

    def test_path_case_matters_host_case_does_not(self):
        lower = scan("https://app.example/Product/A1", [el("btn", "button", "Go")])
        upper_host = scan("https://APP.Example/Product/A1", [el("btn", "button", "Go")])
        lower_path = scan("https://app.example/product/a1", [el("btn", "button", "Go")])

        self.assertEqual(state_id(lower), state_id(upper_host))
        self.assertNotEqual(state_id(lower), state_id(lower_path))

    def test_rotating_collection_items_do_not_change_id(self):
        def tiles(names):
            elements = [el("nav", "link", "Women", tag="a")]
            for i, name in enumerate(names):
                item = el(f"tile{i}", "link", name, tag="a")
                item["element"]["cssPath"] = f'[data-sku="{name}"] > div:nth-of-type({i + 1}) > a'
                item["element"]["section"] = {"role": "main"}
                elements.append(item)
            return elements

        first = scan("https://app.example/", tiles(["Boot A", "Boot B", "Boot C", "Boot D"]))
        second = scan("https://app.example/", tiles(["Shirt X", "Hat Y", "Belt Z"]))

        self.assertEqual(state_id(first), state_id(second))

    def test_single_content_link_does_not_change_id_but_control_does(self):
        def page(*extra):
            return scan("https://app.example/", [el("nav", "link", "Women", tag="a"), *extra])

        promo_a = el("promo", "link", "Shop the Fall Sale", tag="a")
        promo_a["element"]["section"] = {"role": "main"}
        promo_b = el("promo", "link", "New Arrivals Are Here", tag="a")
        promo_b["element"]["section"] = {"role": "main"}
        filter_button = el("filter", "button", "Filter by Size")
        filter_button["element"]["section"] = {"role": "main"}

        self.assertEqual(state_id(page(promo_a)), state_id(page(promo_b)))
        self.assertNotEqual(state_id(page(promo_a)), state_id(page(promo_a, filter_button)))

    def test_different_paths_different_id(self):
        s1 = scan("https://app.example/x", [el("btn", "button", "Go")])
        s2 = scan("https://app.example/y", [el("btn", "button", "Go")])

        self.assertNotEqual(state_id(s1), state_id(s2))

    def test_ids_are_deterministic_across_runs(self):
        e = el("btn", "button", "Save & Continue", "Save & Continue",
               selectors=[{"selector": "#btn", "kind": "id", "unique": True}])
        s = scan("https://app.example/x?a=1&b=2", [e])

        ids = [state_id(s) for _ in range(5)]

        self.assertEqual(len(set(ids)), 1)


class TestFieldMessages(unittest.TestCase):
    """A form showing validation messages is another state than the same form without them."""

    def form(self, number_aria=None, email_aria=None, number_attrs=None):
        return scan("https://shop.example/order-status", [
            el("orderNumber", role="textbox", name="Order Number", tag="input", aria=number_aria,
               attrs={"aria-describedby": "form-number-error", **(number_attrs or {})}),
            el("orderEmail", role="textbox", name="Order Email", tag="input", aria=email_aria),
            el("check", role="button", name="Check Status", tag="button", aria={"description": "Opens your order"}),
        ])

    def test_a_message_or_an_invalid_mark_is_another_state(self):
        empty = self.form()
        errors = self.form({"description": "This field is required."}, {"description": "The email address is invalid."},
                           {"aria-invalid": "false"})     # the site leaves aria-invalid false: the message tells
        self.assertNotEqual(state_id(empty), state_id(errors))
        self.assertNotEqual(state_id(empty), state_id(self.form(number_attrs={"aria-invalid": "true"})))

    def test_the_same_messages_are_the_same_state(self):
        a = self.form({"description": "Order 123 not found"})
        b = self.form({"description": "Order 456 not found"})      # numbers are data
        self.assertEqual(state_id(a), state_id(b))

    def test_a_scan_taken_before_the_rule_is_compared_by_it(self):
        # A page scan waiting to be saved keeps the state id it was taken with: saving makes it again.
        import tempfile
        from pathlib import Path
        errors = self.form({"description": "This field is required."})
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "scans").mkdir()
            (Path(folder) / "scans" / "1.scan.json").write_text(json.dumps(errors), encoding="utf-8")
            (Path(folder) / "states.json").write_text(json.dumps([{"state_id": state_id(self.form()), "n": 1,
                                                                   "scan": "scans/1.scan.json"}]), encoding="utf-8")
            self.assertEqual(crawler.staged_state(folder, {})["state_id"], state_id(errors))

    def test_a_buttons_description_is_not_a_field_message(self):
        plain = self.form()
        other = scan("https://shop.example/order-status", [
            el("orderNumber", role="textbox", name="Order Number", tag="input",
               attrs={"aria-describedby": "form-number-error"}),
            el("orderEmail", role="textbox", name="Order Email", tag="input"),
            el("check", role="button", name="Check Status", tag="button", aria={"description": "Opens it"})])
        self.assertEqual(state_id(plain), state_id(other))


class TestNormalizeNumbers(unittest.TestCase):

    def test_prices_and_counts_are_replaced(self):
        cases = {
            "$64.98": "#",
            "Total: $19.99": "Total: #",
            "₹ 12,000.00 - ₹ 12,900.00": "# - #",
            "19,99 €": "#",
            "25 USD": "#",
            "View Cart (3)": "View Cart (#)",
            "Bag ( 12 )": "Bag (#)",
            "3 items": "# items",
            "1,989 Items": "# Items",
            "12 results": "# results",
            "4 Colors": "# Colors",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_normalize_numbers(text), expected)

    def test_other_numbers_are_kept(self):
        for text in ("Gen 2 Boot", "Size 7.5", "Rebar Made Tough 360 Airflow", "Top 10 Picks",
                     "United States (English)"):
            with self.subTest(text=text):
                self.assertEqual(_normalize_numbers(text), text)


# ---------------------------------------------------------------
# Real scans (agent/tests/fixtures/real_scans, see its README.md)
# ---------------------------------------------------------------

REAL_SCANS = os.path.join(os.path.dirname(__file__), "fixtures", "real_scans")


def real_scan(name):
    with gzip.open(os.path.join(REAL_SCANS, f"{name}.scan.json.gz"), "rt", encoding="utf-8") as f:
        return json.load(f)


class TestRealScans(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.home_1 = real_scan("home_load1")
        cls.home_2 = real_scan("home_load2")
        cls.popup_closed = real_scan("popup_closed")
        cls.popup_open = real_scan("popup_open")

    def test_same_page_reloaded_is_the_same_state(self):
        # Rotating recommendations: product links differ between the loads.
        keys_1 = {e["key"] for e in self.home_1["elements"]}
        keys_2 = {e["key"] for e in self.home_2["elements"]}
        self.assertGreater(len(keys_1 ^ keys_2), 50, "fixture no longer shows rotating content")

        self.assertEqual(state_id(self.home_1), state_id(self.home_2))

    def test_opening_a_dialog_is_a_new_state(self):
        self.assertNotEqual(state_id(self.popup_closed), state_id(self.popup_open))

    def test_opening_a_dialog_is_detected(self):
        effects = compare_scans(self.popup_closed, self.popup_open)

        self.assertTrue(effects["dialog_opened"])
        self.assertFalse(effects["dialog_closed"])
        self.assertTrue(effects["added"])

    def test_closing_a_dialog_is_detected(self):
        effects = compare_scans(self.popup_open, self.popup_closed)

        self.assertTrue(effects["dialog_closed"])
        self.assertFalse(effects["dialog_opened"])

    def test_compare_reloaded_page_reports_content_change(self):
        effects = compare_scans(self.home_1, self.home_2)

        self.assertFalse(effects["dialog_opened"])
        self.assertFalse(effects["dialog_closed"])
        self.assertTrue(effects["added"] and effects["removed"])  # the content really changed

    def test_scan_compared_with_itself_has_no_effects(self):
        effects = compare_scans(self.home_1, self.home_1)

        self.assertEqual(effects["added"], [])
        self.assertEqual(effects["removed"], [])
        self.assertEqual(effects["changed"], [])
        self.assertEqual(effects["restyled"], [])


# ---------------------------------------------------------------
# Generated values for fields no input names (C2)
# ---------------------------------------------------------------

def field(key, kind="text", **attrs):
    attributes = {"type": kind, "id": key, **attrs}
    return el(key, role="textbox", tag="input", attrs=attributes,
              selectors=[{"selector": f"#{key}", "unique": True, "kind": "id"}])


class TestGeneratedValues(unittest.TestCase):

    def values(self, scan, **config):
        return {
            action["target"]["element"]["key"]: (decision, action.get("value"), action.get("generated"))
            for action, decision in crawler.candidate_actions(scan, {"inputs": {}, **config}, "http://x/form")
        }

    def test_kinds_and_values(self):
        scan = {"elements": [
            field("email", "email"),
            field("phone", "tel"),
            field("mobileNumber"),
            field("qty", "number", min="2"),
            field("zipCode"),
            field("shippingAddress1"),        # "pin" in "shipping" is no PIN
            field("hotelName"),               # "tel" in "hotel" is no phone
            field("notes"),
        ]}

        got = self.values(scan)

        self.assertEqual(got["email"], ("act", "qa.crawler@example.com", "email"))
        self.assertEqual(got["phone"], ("act", "9876543210", "tel"))
        self.assertEqual(len(got["phone"][1]), 10)
        self.assertEqual(got["mobileNumber"][2], "tel")
        self.assertEqual(got["qty"], ("act", "2", "number"))     # its min
        self.assertEqual(got["zipCode"], ("act", "10001", "postcode"))
        self.assertEqual(got["shippingAddress1"], ("act", "test", "text"))
        self.assertEqual(got["hotelName"], ("act", "test", "text"))
        self.assertEqual(got["notes"], ("act", "test", "text"))

    def test_passwords_and_cards_are_never_generated(self):
        scan = {"elements": [field("password", "password"), field("cardNumber"),
                             field("cc", autocomplete="cc-number"), field("cvv")]}

        got = self.values(scan)

        for key in ("password", "cardNumber", "cc", "cvv"):
            self.assertTrue(got[key][0].startswith("skip:no input value ("), got[key])
            self.assertIsNone(got[key][1])

    def test_inputs_win_and_config_overrides(self):
        scan = {"elements": [field("email", "email"), field("phone", "tel"), field("notes")]}

        got = self.values(scan, inputs={"email": "me@example.com"}, type_values={"tel": "0123456789"})

        self.assertEqual(got["email"], ("act", "${email}", None))   # the config's input, as before
        self.assertEqual(got["phone"][1], "0123456789")
        off = self.values(scan, fill_unknown_fields=False)
        self.assertEqual(off["notes"], ("skip:no input value", None, None))

    def test_maxlength_and_pattern(self):
        scan = {"elements": [field("phone", "tel", maxlength="6"), field("code", pattern="[A-Z]{3}")]}

        got = self.values(scan)

        self.assertEqual(got["phone"][1], "987654")
        self.assertEqual(got["code"][0], "skip:no input value (no text value fits pattern '[A-Z]{3}')")

    def test_transition_says_the_value_was_generated(self):
        action = {"type": "fill", "target": {"css": "#email"}, "value": "qa.crawler@example.com", "generated": "email"}
        self.assertEqual(crawler.describe_action(action)["generated"], "email")


class TestReadOnlyField(unittest.TestCase):
    """crawler.make_editable: a field read-only until clicked (a search box under a rotating placeholder)."""

    class Field:
        def __init__(self, covered):
            self.covered, self.editable, self.clicks = covered, False, 0

        def is_visible(self):
            return True

        def is_editable(self):
            return self.editable

        def click(self, timeout=None):
            if self.covered:
                raise RuntimeError("<div class='term'>Safety Toe</div> intercepts pointer events")
            self.clicks += 1
            self.editable = True

        def bounding_box(self):
            return {"x": 800, "y": 50, "width": 280, "height": 36}

    class Page:
        def __init__(self, field):
            self.field, self.mouse = field, self

        def click(self, x, y):                 # page.mouse.click
            self.at = (x, y)
            self.field.editable = True

        def wait_for_timeout(self, ms):
            pass

    def test_a_read_only_field_is_clicked_first(self):
        field = self.Field(covered=False)
        crawler.make_editable(self.Page(field), field, 1000)
        self.assertEqual((field.editable, field.clicks), (True, 1))

    def test_a_covered_field_is_clicked_at_its_centre(self):
        field = self.Field(covered=True)
        page = self.Page(field)
        crawler.make_editable(page, field, 1000)
        self.assertEqual((field.editable, page.at), (True, (940.0, 68.0)))

    def test_an_editable_field_is_left_as_it_is(self):
        field = self.Field(covered=False)
        field.editable = True
        crawler.make_editable(self.Page(field), field, 1000)
        self.assertEqual(field.clicks, 0)


class TestJourneyValues(unittest.TestCase):
    """crawl config "journey_values": a recorded value a journey types replaced (a sign-up's used email)."""

    def test_a_recorded_value_is_replaced(self):
        config = {"app": "shop_no_recordings", "start_url": "https://shop.test/",
                  "journey_values": {"me@shop.test": "me+crawl${unique}@shop.test"},
                  "journeys": [{"name": "signup", "steps": [
                      {"type": "fill", "target": {"css": "#email"}, "value": "me@shop.test"},
                      {"type": "fill", "target": {"css": "#name"}, "value": "Pat"},
                      {"crawl": "account"}]}]}
        page = next(p for p in crawler.with_journeys(config)["pages"] if p["name"] == "signup_account")
        self.assertEqual([a["value"] for a in page["reach"]], ["me+crawl${unique}@shop.test", "Pat"])
        self.assertEqual(crawler._with_inputs(page["reach"][0]["value"], {"unique": "20261025181500123"}),
                         "me+crawl20261025181500123@shop.test")
        self.assertRegex(crawler.with_journeys(config)["_run_stamp"], r"^\d{14}$")

    def test_other_values_stay(self):
        self.assertEqual(crawler.journey_value("Pat", {"me@shop.test": "x"}), "Pat")
        self.assertEqual(crawler.journey_value(3, {"3": "x"}), 3)


class TestBehindAPopup(unittest.TestCase):
    """candidate_actions with a popup in front (focus) or elements no person sees (unseen)."""

    @staticmethod
    def link(key, href):
        return el(key, role="link", name=key, tag="a", attrs={"href": href},
                  selectors=[{"selector": f"#{key}", "unique": True, "kind": "id"}])

    def decisions(self, **options):
        scan = {"elements": [self.link("logo", "/shop"), self.link("sorted", "/shop?sort=price"),
                             self.link("boots", "/boots"), self.link("save", "/shop?country=US"),
                             el("menu", role="button", name="Menu", tag="button",
                                selectors=[{"selector": "#menu", "unique": True, "kind": "id"}])]}
        return {action["target"]["element"]["key"]: decision
                for action, decision in crawler.candidate_actions(scan, {"inputs": {}, "allowed_domains": ["x"]},
                                                                  "http://x/shop", **options)}

    def test_a_link_to_this_same_page_behind_a_popup_is_not_clicked(self):
        d = self.decisions(focus={"save"})
        self.assertEqual((d["logo"], d["sorted"], d["menu"]), ("skip:behind a popup",) * 3)
        self.assertEqual(d["boots"], "link", "a link to another page is still recorded")
        self.assertEqual(d["save"], "act", "the popup's own link is clicked")

    def test_a_link_to_this_same_page_not_seen_is_not_clicked(self):
        d = self.decisions(unseen={"sorted", "boots"})
        self.assertEqual((d["sorted"], d["boots"], d["logo"]), ("skip:not seen by a person", "link", "act"))


class TestSetupStorage(unittest.TestCase):
    """setup_storage: what the pre_actions set, without what closing the popups set."""

    @staticmethod
    def storage(cookies, items=None):
        return {"cookies": [{"name": n, "value": v, "domain": "shop.test", "path": "/"} for n, v in cookies.items()],
                "origins": [{"origin": "https://shop.test",
                             "localStorage": [{"name": n, "value": v} for n, v in (items or {}).items()]}]}

    def test_only_the_pre_actions_changes_are_kept(self):
        loaded = self.storage({"sid": "1", "geo": "IN"}, {"seen": "0"})
        popups_closed = self.storage({"sid": "1", "geo": "IN", "cookies_ok": "1"}, {"seen": "0", "promo_shown": "1"})
        after = self.storage({"sid": "1", "geo": "US", "cookies_ok": "1", "currency": "USD"},
                             {"seen": "0", "promo_shown": "1", "country": "US"})
        setup = crawler.setup_storage(loaded, popups_closed, after)
        self.assertEqual({c["name"]: c["value"] for c in setup["cookies"]}, {"sid": "1", "geo": "US", "currency": "USD"})
        self.assertEqual({i["name"]: i["value"] for i in setup["origins"][0]["localStorage"]},
                         {"seen": "0", "country": "US"})

    def test_a_cookie_the_pre_actions_deleted_is_gone(self):
        loaded = self.storage({"guest": "1"})
        setup = crawler.setup_storage(loaded, loaded, self.storage({}))
        self.assertEqual(setup["cookies"], [])


class TestExitCode(unittest.TestCase):
    def test_some_pages_failed_is_not_a_failed_run(self):
        self.assertEqual(crawler.run_exit_code(10, 0), 0)
        self.assertEqual(crawler.run_exit_code(10, 2), crawler.EXIT_PAGES_FAILED)
        self.assertEqual(crawler.run_exit_code(0, 2), 1, "nothing crawled")


if __name__ == "__main__":
    unittest.main()
