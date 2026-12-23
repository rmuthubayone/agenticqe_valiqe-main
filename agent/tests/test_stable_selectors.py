"""
Tests of stable selectors derived from a scan (stable_selectors.py): an
element whose recorded selectors are all fragile gets a role, data, class,
class-text, anchored or first-of-copies selector unique among the scan's
elements; the pruner adds them, the build's choice takes them, the
page-type check counts them. On a real page (check_live): a candidate the
page has twice is dropped, one shared with others is scoped to the
element's region, links to the same place take the first.

    python -m unittest discover -s agent\\tests -p "test_stable_selectors.py"
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import dom_pruner  # noqa: E402
import stable_selectors as ss  # noqa: E402
import template_check  # noqa: E402
from qe_common import choose_stable_selector, selector_kind_rank  # noqa: E402

GLYPH = ""     # an icon font's arrow, as a page puts it in a button's name


def element(tag, css, role="", name="", text="", classes=(), attributes=None, selectors=None, rect=None, **extra):
    """A recorded scan element: its facts and the selectors the scanner recorded."""

    attributes = dict(attributes or {})
    if classes:
        attributes["class"] = " ".join(classes)
    recorded = list(selectors or []) + [
        {"selector": css, "kind": "css-path", "unique": True},
        {"selector": "xpath=//" + tag, "kind": "xpath", "unique": True},
    ]
    return {"key": (name or text or tag)[:20], "element": {
        "tag": tag, "role": role, "accessibleName": name, "text": text, "classes": list(classes),
        "attributes": attributes, "cssPath": css, "selectors": recorded,
        "rect": rect or {"x": 10, "y": 10, "width": 100, "height": 20}, **extra}}


def checkout_scan():
    """The checkout's sign-in step: the guest button's name ends in an icon glyph."""

    guest = element("button", "#checkout-main > div > div:nth-of-type(8) > button", role="button",
                    name=f"Checkout as Guest {GLYPH}", text="CHECKOUT AS GUEST",
                    classes=("btn", "btn-block", "button", "checkout-as-guest"),
                    attributes={"data-action": "/on/demandware.store/Sites-Shop/Cart-Validate"},
                    selectors=[{"selector": f'role=button[name="Checkout as Guest {GLYPH}"s]', "kind": "role", "unique": True},
                               {"selector": 'internal:text="Checkout as Guest"i', "kind": "getByText", "unique": True},
                               {"selector": "button.btn.btn-block", "kind": "class", "unique": False}])
    sign_in = element("button", "#checkout-main > div > div:nth-of-type(7) > button", role="button", name="Sign In",
                      classes=("btn", "btn-block", "button"),
                      selectors=[{"selector": 'role=button[name="Sign In"s]', "kind": "role", "unique": True}])
    return {"elements": [guest, sign_in]}


def address_scan():
    """The shipping step: the address list drawn twice in the same place, inside the shipping form."""

    def item(n, text, y):
        return element("div", f"#dwfrm_shipping > div > div:nth-of-type({n}) > div:nth-of-type({1 if y < 50 else 2})",
                       text=text, classes=("address-picklist-item",),
                       selectors=[{"selector": "div.address-picklist-item", "kind": "class", "unique": False}],
                       rect={"x": 249, "y": y, "width": 550, "height": 31})
    return {"elements": [item(1, "47W County Road 432, Gulliver MI 49840", 20), item(2, "47W County Road 432, Gulliver MI 49840", 20),
                         item(1, "Enter address manually", 60), item(2, "Enter address manually", 60)]}


class DeriveTests(unittest.TestCase):
    def test_a_name_with_an_icon_glyph_gets_a_role_selector_without_it(self):
        scan = checkout_scan()
        guest = scan["elements"][0]
        self.assertTrue(ss.needs_derived(guest), "only a css path and an xpath are usable")
        derived = ss.derive(guest, scan["elements"])
        self.assertEqual(derived[0], {"selector": 'role=button[name="Checkout as Guest"]', "kind": "role",
                                      "unique": True, "derived": True, "depends_on_text": True})
        self.assertIn("button.checkout-as-guest", [d["selector"] for d in derived], "its own class")
        self.assertNotIn("button.button", [d["selector"] for d in derived], "a class repeating the tag says nothing")
        self.assertFalse(any("data-action" in d["selector"] for d in derived), "a path in a data value is not stable")
        chosen = choose_stable_selector(guest["element"]["selectors"] + derived)
        self.assertEqual(chosen, 'role=button[name="Checkout as Guest"]', "the build takes it over the css path")

    def test_an_element_with_a_stable_selector_gets_none(self):
        scan = checkout_scan()
        self.assertFalse(ss.needs_derived(scan["elements"][1]))
        self.assertEqual(ss.add_derived(scan["elements"]), 1, "only the guest button")
        self.assertFalse(any(s.get("derived") for s in scan["elements"][1]["element"]["selectors"]))

    def test_a_selector_fitting_two_elements_is_not_kept(self):
        scan = checkout_scan()
        scan["elements"].append(element("button", "#footer > button", role="button", name="Checkout as guest now"))
        derived = ss.derive(scan["elements"][0], scan["elements"])
        self.assertNotIn('role=button[name="Checkout as Guest"]', [d["selector"] for d in derived],
                         "a part of another button's name too")
        self.assertEqual(derived[0]["selector"], "button.checkout-as-guest")

    def test_copies_of_one_item_drawn_in_the_same_place_take_the_first(self):
        scan = address_scan()
        derived = ss.derive(scan["elements"][0], scan["elements"])
        self.assertEqual([(d["selector"], d["copies"]) for d in derived],
                         [('div.address-picklist-item:has-text("47W County Road 432, Gulliver MI 49840") >> nth=0', 2)])
        self.assertEqual(ss.count_matches(derived[0]["selector"], scan["elements"]), 1)
        self.assertEqual(choose_stable_selector(scan["elements"][0]["element"]["selectors"] + derived), derived[0]["selector"])

    def test_the_same_item_in_two_forms_is_anchored_to_its_own(self):
        scan = address_scan()
        scan["elements"][1]["element"]["cssPath"] = "#dwfrm_billing > div > div:nth-of-type(2) > div:nth-of-type(1)"
        scan["elements"][1]["element"]["rect"] = {"x": 249, "y": 400, "width": 550, "height": 31}
        derived = ss.derive(scan["elements"][0], scan["elements"])
        self.assertEqual(derived[0]["selector"],
                         '#dwfrm_shipping >> div.address-picklist-item:has-text("47W County Road 432, Gulliver MI 49840")')
        self.assertEqual(derived[0]["kind"], "anchored")
        self.assertIsNotNone(selector_kind_rank(derived[0]))

    def test_an_element_in_a_frame_is_matched_among_its_frames_elements(self):
        """GAP-14: an element in a frame gets selectors unique in its own frame (the page's elements do not count);
        a raw scan element keeps them without the frame path (the pruner adds it), a pruned one gets it."""
        scan = checkout_scan()
        scan["elements"][0]["element"]["frame"] = "iframe#pay >>> iframe#card"
        scan["elements"].append(element("button", "#top > button", role="button", name="Checkout as Guest",
                                        classes=("checkout-as-guest",)))         # on the page itself
        self.assertTrue(ss.needs_derived(scan["elements"][0]))
        derived = ss.derive(scan["elements"][0], scan["elements"])
        self.assertEqual(derived[0]["selector"], 'role=button[name="Checkout as Guest"]')
        self.assertEqual(ss.count_matches("iframe#pay >>> iframe#card >>> button.checkout-as-guest", scan["elements"]), 1)
        self.assertEqual(ss.count_matches("button.checkout-as-guest", scan["elements"]), 1, "the page's own button")
        pruned = {"tag": "button", "role": "button", "accessible_name": "Pay now", "frame": "iframe#pay",
                  "selectors": [{"selector": "iframe#pay >>> #x > button", "kind": "css-path", "unique": True}]}
        self.assertEqual([d["selector"] for d in ss.derive(pruned, [pruned])],
                         ['iframe#pay >>> role=button[name="Pay now"]'])


class PipelineTests(unittest.TestCase):
    def test_the_pruner_adds_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            scan, out = Path(tmp) / "1.scan.json", Path(tmp) / "1.pruned.json"
            scan.write_text(json.dumps({"meta": {"page": "checkout", "url": "https://shop.example/checkout"},
                                        **checkout_scan()}), encoding="utf-8")
            dom_pruner.main([str(scan), str(out)])
            pruned = json.loads(out.read_text(encoding="utf-8"))["elements"]
            guest = next(e for e in pruned if "Guest" in e["accessible_name"])
            self.assertIn({"selector": 'role=button[name="Checkout as Guest"]', "kind": "role", "unique": True,
                           "derived": True, "depends_on_text": True}, guest["selectors"])
            scan.write_text(json.dumps({"meta": {"page": "checkout", "url": "https://shop.example/checkout",
                                                 "lang": "fr"}, **checkout_scan()}), encoding="utf-8")
            dom_pruner.main([str(scan), str(out)])
            pruned = json.loads(out.read_text(encoding="utf-8"))["elements"]
            guest = next(e for e in pruned if "Guest" in e["accessible_name"])
            self.assertIn("fr", [s.get("language") for s in guest["selectors"] if s.get("derived")],
                          "a text selector says the page's language")
            self.assertEqual(choose_stable_selector(guest["selectors"]), 'role=button[name="Checkout as Guest"]')

    def test_the_page_type_check_counts_them_on_other_scans(self):
        other = checkout_scan()                      # another page of the type: the scanner recorded no such selector
        self.assertEqual(template_check.scan_matches(other, 'role=button[name="Checkout as Guest"]'), "unique")
        self.assertEqual(template_check.scan_matches(other, "button.btn-block"), "ambiguous")
        self.assertEqual(template_check.scan_matches({"elements": []}, "button.checkout-as-guest"), "absent")
        self.assertEqual(template_check.scan_matches(other, "#nothing > div"), "absent", "not a derived selector")

    def test_links_to_the_same_place_take_the_first(self):
        scan = {"elements": [element("a", "body > nav > a", role="link", name="Boots", href="/boots", classes=("nav-link",),
                                     rect={"x": 0, "y": 0, "width": 50, "height": 20}),
                             element("a", "body > footer > a", role="link", name="Boots", href="/boots", classes=("nav-link",),
                                     rect={"x": 0, "y": 900, "width": 50, "height": 20})]}
        derived = ss.derive(scan["elements"][0], scan["elements"])
        self.assertEqual([(d["selector"], d.get("same_target")) for d in derived],
                         [('role=link[name="Boots"] >> nth=0', 2)])
        scan["elements"][1]["element"]["href"] = "/boots-sale"
        self.assertEqual(ss.derive(scan["elements"][0], scan["elements"]), [], "links to different places")

    def test_an_element_checked_live_is_not_derived_again(self):
        scan = checkout_scan()
        scan["elements"][0]["element"]["derivedSelectors"] = []
        self.assertFalse(ss.needs_derived(scan["elements"][0]), "the live check found none: none is guessed")
        self.assertEqual(ss.derived_for(scan["elements"][0], scan["elements"]), [])
        scan["elements"][0]["element"]["derivedSelectors"] = [{"selector": "button.checkout-as-guest", "kind": "class",
                                                               "unique": True, "derived": True, "live": True}]
        self.assertEqual(ss.derived_for(scan["elements"][0], scan["elements"])[0]["selector"], "button.checkout-as-guest")


# The element's absolute xpath and place, read from the page (as the scanner records them).
_FACTS_SCRIPT = r"""(el) => {
  const path = [];
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    let i = 1;
    for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === n.tagName) i++;
    path.unshift(n.tagName.toLowerCase() + '[' + i + ']');
  }
  const r = el.getBoundingClientRect();
  return { xpath: '/' + path.join('/'), rect: { x: r.x, y: r.y, width: r.width, height: r.height } };
}"""


class LiveTests(unittest.TestCase):
    """check_live on a real page: the scan's elements carry only a css path and an xpath."""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def page(self, html):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_content(html)
        return page

    def scanned(self, page, css, **fields):
        """A scan element for the page's element at css, as the scanner records one with only fragile selectors."""

        found = page.locator(css).evaluate(_FACTS_SCRIPT)
        entry = element(fields.pop("tag"), css, rect=found["rect"], **fields)
        entry["element"]["xpath"] = found["xpath"]
        entry["element"]["selectors"][1]["selector"] = "xpath=" + found["xpath"]
        return entry

    def test_the_same_name_in_two_regions_is_scoped_to_its_own(self):
        page = self.page('<nav aria-label="Main"><a class="nav-link" href="/boots">Boots</a></nav>'
                         '<main><p>Hello</p></main>'
                         '<footer><a class="nav-link" href="/boots-sale">Boots</a></footer>')
        scan = {"meta": {}, "elements": [
            self.scanned(page, "nav > a", tag="a", role="link", name="Boots", text="Boots", href="/boots", classes=("nav-link",)),
            self.scanned(page, "footer > a", tag="a", role="link", name="Boots", text="Boots", href="/boots-sale",
                         classes=("nav-link",))]}
        self.assertEqual(ss.derive(scan["elements"][0], scan["elements"]), [], "nothing unique offline")
        stats = ss.check_live(page, scan)
        self.assertEqual((stats["checked"], stats["with_selectors"], stats["complete"]), (2, 2, True))
        nav, footer = (e["element"]["derivedSelectors"] for e in scan["elements"])
        self.assertEqual((nav[0]["selector"], nav[0]["kind"]), ('nav[aria-label="Main"] >> role=link[name="Boots"]', "anchored-role"))
        self.assertEqual(footer[0]["selector"], 'footer >> role=link[name="Boots"]')
        self.assertEqual(page.locator(nav[0]["selector"]).get_attribute("href"), "/boots")
        self.assertEqual(scan["meta"]["derivedSelectors"]["checked"], 2)

    def test_links_to_the_same_place_take_the_first_on_the_page(self):
        page = self.page('<div><a href="/boots">Boots</a></div><div><a href="/boots">Boots</a></div>')
        scan = {"elements": [self.scanned(page, "div:nth-of-type(1) > a", tag="a", role="link", name="Boots", href="/boots"),
                             self.scanned(page, "div:nth-of-type(2) > a", tag="a", role="link", name="Boots", href="/boots")]}
        ss.check_live(page, scan)
        live = scan["elements"][0]["element"]["derivedSelectors"]
        self.assertEqual([(d["selector"], d.get("same_target"), d["live"]) for d in live],
                         [('role=link[name="Boots"] >> nth=0', 2, True)])

    def test_the_same_button_of_several_items_gets_none(self):
        page = self.page('<div><button class="add">Add to cart</button></div><div><button class="add">Add to cart</button></div>')
        scan = {"elements": [self.scanned(page, f"div:nth-of-type({n}) > button", tag="button", role="button",
                                          name="Add to cart", text="Add to cart", classes=("add",)) for n in (1, 2)]}
        stats = ss.check_live(page, scan)
        self.assertEqual(scan["elements"][0]["element"]["derivedSelectors"], [], "which item's button matters")
        self.assertEqual((stats["checked"], stats["with_selectors"]), (2, 0))

    def test_a_selector_fitting_an_element_the_scan_left_out_is_dropped(self):
        # The second tile is no control: the scanner does not record it, but the class and text fit it too.
        page = self.page('<section aria-label="Offers"><div class="tile" tabindex="0">Gift card</div></section>'
                         '<div class="tile"><p>Gift card</p></div>')
        scan = {"elements": [self.scanned(page, "section > div", tag="div", text="Gift card", classes=("tile",))]}
        offline = [d["selector"] for d in ss.derive(scan["elements"][0], scan["elements"])]
        self.assertIn("div.tile", offline, "unique among the scan's elements")
        ss.check_live(page, scan)
        live = [d["selector"] for d in scan["elements"][0]["element"]["derivedSelectors"]]
        self.assertNotIn("div.tile", live, "two on the page")
        self.assertEqual(live, ['section[aria-label="Offers"] >> div.tile'])

    def test_the_pruner_takes_the_live_ones(self):
        page = self.page('<section aria-label="Offers"><div class="tile" tabindex="0">Gift card</div></section>'
                         '<div class="tile"><p>Gift card</p></div>')
        scan = {"meta": {"page": "offers", "url": "https://shop.example/offers"},
                "elements": [self.scanned(page, "section > div", tag="div", text="Gift card", classes=("tile",))]}
        ss.check_live(page, scan)
        with tempfile.TemporaryDirectory() as tmp:
            source, out = Path(tmp) / "1.scan.json", Path(tmp) / "1.pruned.json"
            source.write_text(json.dumps(scan), encoding="utf-8")
            dom_pruner.main([str(source), str(out)])
            pruned = json.loads(out.read_text(encoding="utf-8"))["elements"][0]
        derived = [s["selector"] for s in pruned["selectors"] if s.get("derived")]
        self.assertEqual(derived, ['section[aria-label="Offers"] >> div.tile'], "not div.tile again from the scan")
        self.assertEqual(template_check.scan_matches(scan, derived[0]), "unique")

    def test_an_element_in_a_frame_is_checked_inside_its_frame_and_marked_with_the_language(self):
        """GAP-14: the frame's button is counted in its frame, not with the page's button of the same class."""
        page = self.page('<html lang="de"><body><button class="go">Los</button>'
                         '<iframe id="pay" srcdoc="<button class=go>Los</button>"></iframe></body></html>')
        page.wait_for_timeout(200)
        frame = page.frame_locator("iframe#pay")
        found = frame.locator("button").evaluate(_FACTS_SCRIPT)
        inner = element("button", "body > button", role="button", name="Los", text="Los", classes=("go",),
                        rect=found["rect"], frame="iframe#pay")
        inner["element"]["xpath"] = found["xpath"]
        outer = self.scanned(page, "body > button", tag="button", role="button", name="Los", text="Los",
                             classes=("go",))
        inner["key"], outer["key"] = "frame1:Los", "Los"
        scan = {"meta": {"lang": "de"}, "elements": [outer, inner]}
        stats = ss.check_live(page, scan)
        self.assertEqual(stats["with_selectors"], 2)
        live = scan["elements"][1]["element"]["derivedSelectors"]
        by_selector = {d["selector"]: d for d in live}
        self.assertEqual(set(by_selector), {'role=button[name="Los"]', "button.go"})
        self.assertEqual((by_selector['role=button[name="Los"]']["depends_on_text"],
                          by_selector['role=button[name="Los"]']["language"]), (True, "de"))
        self.assertNotIn("depends_on_text", by_selector["button.go"])


class DataAndStatesTests(unittest.TestCase):
    """GAP-14: names holding data, uniqueness on every state, text selectors and their language."""

    def test_a_role_name_holding_data_is_not_a_stable_selector(self):
        for name in ("Order 10234", "Due 12/03/2024", "Paid 3 March 2025", "Mail j.doe@example.com",
                     "Ref A1B2C3D4", "Total 1,250", "Session 9f86d081884c7d65"):
            entry = element("a", "#list > a", role="link", name=name, text=name)
            self.assertNotIn("role", [d["kind"] for d in ss.derive(entry, [entry])], name)
        plain = element("a", "#list > a", role="link", name="Order history", text="Order history")
        self.assertEqual(ss.derive(plain, [plain])[0]["selector"], 'role=link[name="Order history"]')

    def test_the_data_rules_are_data_a_config_can_add_to(self):
        self.assertFalse(ss.holds_data("Case KX-ALPHA"))
        self.assertTrue(ss.holds_data("Case KX-ALPHA", rules={"case": r"\bKX-[A-Z]+\b"}))
        self.assertTrue(ss.holds_data("Opened 2024-05-01"), "a shipped rule")

    def test_a_malformed_rule_is_skipped_with_a_note(self):
        # GAP-37: a config's rule that is no valid pattern stops no check; the other rules still apply.
        rules = {"broken": r"KX-([A-Z]+", "flags_inside": r"(?i)ref-\d+", "case": r"\bKX-[A-Z]+\b"}
        self.assertTrue(ss.holds_data("Case KX-ALPHA", rules=rules), "the config's valid rule")
        self.assertTrue(ss.holds_data("Opened 2024-05-01", rules=rules), "a shipped rule")
        notes = ss.data_rule_notes(rules)
        self.assertEqual(len(notes), 2, notes)
        self.assertTrue(any("'broken'" in note and "skipped" in note for note in notes), notes)
        self.assertEqual(ss.data_rule_notes({"case": r"\bKX-[A-Z]+\b"}), [])
        entry = element("a", "#list > a", role="link", name="Order history", text="Order history")
        self.assertTrue(ss.derive(entry, [entry], rules=rules))

    def test_an_items_text_holding_data_is_kept_last_and_marked(self):
        derived = ss.derive(address_scan()["elements"][0], address_scan()["elements"])
        self.assertTrue(derived[0].get("holds_data"), derived)

    def test_a_text_selector_says_its_language_and_a_non_text_one_wins_a_tie(self):
        guest = checkout_scan()["elements"][0]
        derived = ss.derive(guest, checkout_scan()["elements"], language="en-GB")
        role = next(d for d in derived if d["kind"] == "role")
        self.assertEqual((role["depends_on_text"], role["language"]), (True, "en-GB"))
        self.assertNotIn("language", next(d for d in derived if d["kind"] == "class"))
        tie = ss._ranked([{"selector": '#f >> li.item:has-text("Home")', "kind": "anchored", "depends_on_text": True},
                          {"selector": "#f >> li.item-home", "kind": "anchored"}])
        self.assertEqual(tie[0]["selector"], "#f >> li.item-home")

    def test_a_selector_not_unique_in_another_state_of_the_page_is_dropped(self):
        def state(*buttons):
            return {"elements": [dict(b, element=dict(b["element"], derivedSelectors=[
                {"selector": "button.save", "kind": "class", "unique": True, "derived": True, "live": True},
                {"selector": 'role=button[name="Save"]', "kind": "role", "unique": True, "derived": True}])
                if b["key"] == "save" else b["element"]) for b in buttons]}

        save = element("button", "#f > button", role="button", name="Save", classes=("save",))
        save["key"] = "save"
        other = element("button", "#g > button", role="button", name="Save draft", classes=("save",))
        other["key"] = "draft"
        first, second = state(save), state(save, other)     # the second state shows a second .save button
        stats = ss.check_states([first, second])
        kept = [d["selector"] for d in first["elements"][0]["element"]["derivedSelectors"]]
        self.assertEqual(kept, [], "class shared in state 2; the role name is part of 'Save draft' there")
        self.assertEqual({(d["key"], d["state"]) for d in stats["dropped"]}, {("save", 1)}, "both failed in state 2")
        self.assertEqual(second["elements"][0]["element"]["derivedSelectors"], [], "the state itself counts too")
        import crawler
        from crawl_store import PageFiles, scan_name
        with tempfile.TemporaryDirectory() as tmp:
            files = PageFiles(Path(tmp) / "page")
            files.make_dir("scans")
            for n, scan in enumerate((state(save), state(save, other)), 1):
                files.write(scan_name(n), json.dumps(scan))
            crawler.check_page_selectors(files.dir)
            self.assertEqual(json.loads(files.read_text(scan_name(1)))["elements"][0]["element"]["derivedSelectors"],
                             [], "the crawler writes the page's scans again without them")
        lone = state(save)
        again = state(save)
        ss.check_states([lone, again])
        self.assertEqual([d.get("states") for d in lone["elements"][0]["element"]["derivedSelectors"]], [2, 2])


if __name__ == "__main__":
    unittest.main()
