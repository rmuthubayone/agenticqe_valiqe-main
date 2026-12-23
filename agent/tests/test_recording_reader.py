"""
Offline tests of the recording reader (recording_reader.py): a recorder
capture read as a crawler journey - the steps on the app's tab and
domains, checkpoints on new pages, secrets from the environment only,
the end before a denied or unreplayable action.

    python -m unittest discover -s agent\\tests -p "test_recording_reader.py"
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

from crawler import check_journeys, element_selector, with_journeys, with_site_entries  # noqa: E402
from recording_reader import recorded_journeys, recording_journey, with_recordings  # noqa: E402

SITE = "https://shop.example.com"
TAB = 7
CONFIG = {"app": "Shop", "start_url": SITE + "/", "allowed_domains": ["shop.example.com"],
          "deny_actions": ["place order", "unsubscribe"]}


def element(selector, kind="css", unique=True, **fields):
    return {"selectors": [{"kind": kind, "selector": selector, "unique": unique}], **fields}


def event(seq, action, url="/", tab=TAB, frame=None, **fields):
    full = url if url.startswith("http") else SITE + url
    return {"seq": seq, "type": action, "url": full, "tabId": tab,
            "frame": frame or {"top": True, "url": full}, **fields}


def recording(*events, description="Buy a hat"):
    return {"version": 1, "tool": "recorder", "meta": {"app": "Shop", "description": description},
            "events": [event(1, "goto")] + list(events), "screenshots": []}


def journey(rec, config=CONFIG):
    return recording_journey(rec, config, "buy", selector_of=element_selector)


def kinds(steps):
    return [("crawl:" + s["crawl"] + (" stop" if s.get("stop") else "")) if "crawl" in s
            else "expect" if "expect" in s else s["type"] for s in steps]


class JourneyTests(unittest.TestCase):
    def test_steps_and_a_checkpoint_on_each_new_page(self):
        rec = recording(
            event(2, "fill", element=element("#q", tag="input"), value="hat"),
            event(3, "press", key="Enter", element=element("#q", tag="input")),
            event(4, "click", "/search", element=element("a.tile", tag="a", role="link")),
            event(5, "click", "/hat.html", element=element("#size-8", tag="a", role="link")),
            event(6, "click", "/hat.html", element=element("#add", tag="button", role="button")),
            event(7, "click", "/hat.html", element=element("#notes", tag="div")),
        )
        steps = journey(rec)["steps"]
        # The last action that moves on (Add) is not done; a click that does not move on after it changes nothing.
        self.assertEqual(kinds(steps), ["fill", "press", "expect", "crawl:search", "click", "expect",
                                        "crawl:hat", "click", "crawl:hat_second_visit stop"])
        self.assertEqual(steps[0], {"type": "fill", "target": {"css": "#q"}, "value": "hat"})
        self.assertEqual(steps[2], {"expect": {"url": "/search"}})
        self.assertEqual(journey(rec)["url"], SITE + "/")

    def test_other_tabs_other_sites_and_observations_are_left_out(self):
        rec = recording(
            event(2, "click", "/", tab=99, element=element("#elsewhere")),
            event(3, "click", "https://mail.example.org/inbox", element=element("#mail")),
            event(4, "observe", "/", kind="heading", text="Welcome"),
            event(5, "click", "/", element=element("#menu", tag="a", role="link")),
            event(6, "click", "/", element=element("#join", tag="button", role="button")),
        )
        steps = journey(rec)["steps"]
        self.assertEqual(kinds(steps), ["click", "crawl:home stop"])
        self.assertNotIn("#elsewhere", json.dumps(steps))
        self.assertNotIn("mail", json.dumps(steps))

    def test_a_secret_comes_from_the_environment_never_from_the_recording(self):
        rec = recording(
            event(2, "fill", element=element("#email", tag="input", name="email"), value="me@example.com"),
            event(3, "fill", masked=True, value="hunter22",
                  element=element("#pw", tag="input", name="loginPassword", attributes={"type": "password"})),
            event(4, "fill", value="4111",
                  element=element("#cvc", tag="input", attributes={"autocomplete": "cc-csc"})),
            event(5, "click", element=element("#signin", tag="button", role="button")),
            event(6, "click", "/account", element=element("#orders", tag="div")),
        )
        built = journey(rec)
        text = json.dumps(built)
        self.assertNotIn("hunter22", text)
        self.assertNotIn("4111", text)
        fills = [s for s in built["steps"] if s.get("type") == "fill"]
        self.assertEqual([f["value"] for f in fills],
                         ["me@example.com", "${env:SHOP_LOGINPASSWORD}", "${env:SHOP_CC_CSC}"])
        # The pages before the secret are crawled even when the variable is not set.
        self.assertEqual(kinds(built["steps"]), ["fill", "crawl:home", "fill", "fill", "click", "expect",
                                                 "crawl:account stop"])
        self.assertTrue(any("SHOP_LOGINPASSWORD" in note for note in built["notes"]))

    def test_ends_before_a_denied_action_and_a_long_text_is_no_command(self):
        rec = recording(
            event(2, "click", element=element("#news", tag="label",
                                              text="Stay in touch: news and offers, unsubscribe at any time")),
            event(3, "click", "/", element=element("#go", tag="button", role="button", text="Continue")),
            event(4, "click", "/review", element=element("#place", tag="button", role="button",
                                                         text="Place Order")),
        )
        built = journey(rec)
        self.assertEqual(kinds(built["steps"]), ["click", "click", "expect", "crawl:review stop"])
        self.assertNotIn("#place", json.dumps(built["steps"]))
        self.assertIn("'place order'", built["notes"][0])

    def test_ends_before_a_never_repeat_action_by_name_or_link(self):
        # SEC-87: money moved or an approval given would be done again on every open of a checkpoint.
        config = {**CONFIG, "never_repeat_actions": ["pay", "send"]}
        for target in (element("#pay", tag="button", role="button", text="Pay now"),
                       element("#go", tag="a", role="link", text="Go", attributes={"href": "/send/confirm"})):
            rec = recording(event(2, "click", "/", element=element("#go2", tag="button", role="button", text="Next")),
                            event(3, "click", "/review", element=target))
            built = recording_journey(rec, config, "buy", selector_of=element_selector)
            self.assertEqual(kinds(built["steps"]), ["click", "expect", "crawl:review stop"])
            self.assertIn("never_repeat_actions", built["notes"][0])

    def test_last_action_moving_on_is_not_done(self):
        rec = recording(
            event(2, "click", element=element("#open", tag="a", role="link")),
            event(3, "fill", element=element("#name", tag="input"), value="Ann"),
            event(4, "click", element=element("#join", tag="button", role="button", text="Join")),
        )
        built = journey(rec)
        # A fill with nothing moving on after it shows what the form shows: not done either.
        self.assertEqual(kinds(built["steps"]), ["click", "crawl:home stop"])
        self.assertNotIn("#join", json.dumps(built["steps"]))

    def test_iframe_field_by_its_address_unless_two_fields_share_it(self):
        frame = {"top": False, "url": "https://pay.example.net/field.html"}
        one = recording(
            event(2, "click", element=element("#pay", tag="button", role="button")),
            event(3, "fill", frame=frame, element=element("#holder", tag="input", id="holder"), value="Ann"),
            event(4, "click", element=element("#save", tag="button", role="button")),
            event(5, "click", "/done", element=element("#more", tag="div")),
        )
        steps = journey(one)["steps"]
        self.assertEqual(steps[1]["target"], {"css": "#holder", "frame": 'iframe[src="https://pay.example.net/field.html"]'})
        two = recording(
            event(2, "click", element=element("#pay", tag="button", role="button")),
            event(3, "fill", frame=frame, element=element("#n", tag="input", id="n"), value="1"),
            event(4, "fill", frame=frame, element=element("#c", tag="input", id="c"), value="2"),
        )
        built = journey(two)
        self.assertEqual(kinds(built["steps"]), ["click", "crawl:home stop"])
        self.assertIn("iframe", built["notes"][-1])

    def test_a_text_selector_with_a_date_gives_way_to_another_unique_one(self):
        dated = {"selectors": [{"kind": "getByText", "selector": 'internal:text="Arrives Mon, 10/19"s', "unique": True},
                               {"kind": "css-path", "selector": "#ship > li:nth-of-type(1) > label", "unique": True}],
                 "tag": "label"}
        rec = recording(event(2, "click", element=dated), event(3, "click", element=element("#go", tag="button")),
                        event(4, "click", "/next", element=element("#x", tag="div")))
        self.assertEqual(journey(rec)["steps"][0]["target"]["css"], "#ship > li:nth-of-type(1) > label")

    def test_the_click_picking_an_assertion_is_not_replayed_and_a_click_on_no_control_is_optional(self):
        price = element("#cart > div:nth-of-type(2) > p", kind="css-path", tag="p", cssPath="#cart > div:nth-of-type(2) > p")
        rec = recording(
            event(2, "click", element=element("#open", tag="div", cssPath="#open")),
            event(3, "click", element=price),
            event(4, "assert", element=price, assertion={"kind": "containsText", "text": "$5"}),
            event(5, "click", element=element("#checkout", tag="a", role="link")),
            event(6, "click", "/checkout", element=element("#x", tag="div")),
        )
        steps = journey(rec)["steps"]
        self.assertEqual(kinds(steps), ["click", "click", "expect", "crawl:checkout stop"])
        self.assertNotIn("nth-of-type(2) > p", json.dumps(steps))
        self.assertTrue(steps[0]["optional"])
        self.assertNotIn("optional", steps[1])

    def test_new_content_seen_after_an_action_is_a_checkpoint(self):
        rec = recording(
            event(2, "observe", "/elsewhere", kind="heading", text="Noted out of order"),
            event(3, "click", element=element("#add", tag="button", role="button")),
            event(4, "observe", kind="counter", text="1 item in the bag"),
            event(5, "click", element=element("#view", tag="a", role="link")),
            event(6, "click", "/bag", element=element("#x", tag="div")),
        )
        self.assertEqual(kinds(journey(rec)["steps"]), ["click", "crawl:home", "click", "expect", "crawl:bag stop"])

    def test_the_recorders_other_unique_selectors_are_the_steps_fallbacks(self):
        button = {"tag": "button", "role": "button", "selectors": [
            {"kind": "anchored", "selector": "[data-customer=returning] button.btn", "unique": True},
            {"kind": "role", "selector": 'role=button[name="Sign In Create Account"s]', "unique": True},
            {"kind": "class", "selector": "button.btn", "unique": False},
            {"kind": "css-path", "selector": "form > div:nth-of-type(2) > button", "unique": True}]}
        rec = recording(event(2, "click", element=button), event(3, "click", "/shipping", element=element("#x", tag="div")))
        target = journey(rec)["steps"][0]["target"]
        self.assertEqual(target["css"], 'role=button[name="Sign In Create Account"s]')   # the crawler's choice
        self.assertEqual(target["fallbacks"], ["[data-customer=returning] button.btn",
                                               "form > div:nth-of-type(2) > button"])     # unique ones only

    def test_a_step_named_only_by_its_place_is_named_by_its_role_or_text_instead(self):
        path = "#nav > div:nth-of-type(1) > ul > li:nth-of-type(3) > div"
        positional = lambda **f: {"selectors": [
            {"kind": "css-path", "selector": path, "unique": True},
            {"kind": "xpath", "selector": "xpath=/html/body/div[10]/ul/li[3]/div", "unique": True}], "cssPath": path, **f}
        by_role = positional(tag="a", role="link", text="Wide Square Toe Boot")
        by_role["selectors"].append({"kind": "role", "selector": "role=link[name=/Wide Square Toe Boot/i]", "unique": False})
        by_text = positional(tag="div", text="Waterproof  Boots")
        by_text["selectors"].append({"kind": "class", "selector": "div.search-term", "unique": False})
        priced = positional(tag="div", text="1 New York St, Millinocket ME 04462")
        priced["selectors"].append({"kind": "class", "selector": "div.address-item", "unique": False})
        rec = recording(event(2, "click", element=by_text), event(3, "click", element=by_role),
                        event(4, "click", element=priced), event(5, "click", "/shipping", element=element("#x", tag="div")))
        steps = [s for s in journey(rec)["steps"] if s.get("type")]
        self.assertEqual(steps[0]["target"]["css"], 'div.search-term >> internal:has-text="Waterproof Boots"i')
        self.assertEqual(steps[1]["target"]["css"], "role=link[name=/Wide Square Toe Boot/i]")
        for step in steps[:2]:
            self.assertEqual(step["target"]["fallbacks"][0], path, "the place on the page: the first fallback")
            self.assertNotIn("fragile", step["target"])
        # An address changes with the data: no name to use, the step keeps its place and says so.
        self.assertEqual((steps[2]["target"]["css"], steps[2]["target"]["fragile"]), (path, True))

    def test_each_checkpoint_says_its_page_and_the_journey_its_start(self):
        rec = recording(
            event(2, "click", element=element("#bag", tag="a", role="link")),
            event(3, "click", "/bag", element=element("#go", tag="button", role="button")),
            event(4, "click", "/checkout#shipping", element=element("#next", tag="button", role="button")),
            event(5, "click", "/checkout#shipping", element=element("#more", tag="div")))
        j = journey(rec)
        self.assertEqual(j["start_page"], "/")
        self.assertEqual(j["checkpoint_pages"], {"bag": "/bag", "checkout_shipping": "/checkout#shipping"})

    def test_a_named_step_finds_the_element_it_names_in_a_browser(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright is not installed")
        from crawler import locator_for
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page()
                page.set_content('<div id="nav"><div class="search-term">Western Boots</div>'
                                 '<div class="search-term">Waterproof Boots</div></div>')
                target = {"css": 'div.search-term >> internal:has-text="Waterproof Boots"i',
                          "fallbacks": ["#nav > div:nth-of-type(1)"]}
                self.assertEqual(locator_for(page, target).inner_text(), "Waterproof Boots")
                page.set_content('<div id="nav"><div class="search-term">Rain Boots</div></div>')
                self.assertEqual(locator_for(page, target).inner_text(), "Rain Boots",
                                 "the text changed: its place on the page is used")
            finally:
                browser.close()

    def test_nothing_replayable_gives_no_journey(self):
        self.assertIsNone(journey(recording(event(2, "observe", kind="heading", text="Hi"))))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        rec = recording(event(2, "click", "/", element=element("#bag", tag="a", role="link")),
                        event(3, "click", "/bag", element=element("#more", tag="div")))
        (self.folder / "a.recording.json").write_text(json.dumps(rec), encoding="utf-8")
        other = recording(description="Elsewhere")
        other["events"][0]["url"] = "https://other.example.org/"
        (self.folder / "b.recording.json").write_text(json.dumps(other), encoding="utf-8")
        (self.folder / "notes.json").write_text("{}", encoding="utf-8")

    def config(self):
        return {**CONFIG, "recordings": str(self.folder)}

    def test_recordings_of_the_app_become_journey_pages(self):
        journeys = recorded_journeys(self.config(), selector_of=element_selector)
        self.assertEqual([j["name"] for j in journeys], ["buy_a_hat"])
        config = with_journeys(self.config())
        self.assertEqual(check_journeys(config), [])
        pages = [p["name"] for p in config["pages"]]
        self.assertEqual(pages, ["buy_a_hat_bag"])
        self.assertEqual(config["pages"][0]["reach"][0]["target"], {"css": "#bag"})

    def test_switched_off_or_another_domain_adds_nothing(self):
        off = {**CONFIG, "recordings": False}
        self.assertIs(with_recordings(off, selector_of=element_selector), off)
        elsewhere = {**self.config(), "allowed_domains": ["nowhere.example.com"]}
        self.assertIs(with_recordings(elsewhere, selector_of=element_selector), elsewhere)


class SiteEntriesTests(unittest.TestCase):
    def test_a_page_crawled_later_joins_the_site_crawl(self):
        out = Path(tempfile.mkdtemp())
        self.assertEqual(with_site_entries(out, [{"folder": "x"}]), [{"folder": "x"}])
        (out / "site.json").write_text(json.dumps([{"folder": "home", "status": "crawled"},
                                                   {"folder": "bag", "status": "failed"}]), encoding="utf-8")
        merged = with_site_entries(out, [{"folder": "bag", "status": "crawled"}])
        self.assertEqual(merged, [{"folder": "home", "status": "crawled"}, {"folder": "bag", "status": "crawled"}])
        self.assertEqual(json.loads((out / "site.json").read_text(encoding="utf-8")), merged)


if __name__ == "__main__":
    unittest.main()
