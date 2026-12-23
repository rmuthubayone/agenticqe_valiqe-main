"""
Tests of a recording read as a test case (recording_steps.py): steps in
the pipeline's sentence format with the catalog's action words, typed
values as test data, secrets never read, one-time sign-in addresses, new
tabs and frames listed for review.

    python -m unittest discover -s agent\\tests -p "test_recording_steps.py"
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import recording_steps as rs  # noqa: E402
import test_case_format  # noqa: E402

SITE = "https://shop.example"
GLYPH = ""


def event(seq, kind, url="/", tab=1, top=True, **fields):
    return {"seq": seq, "type": kind, "url": SITE + url if url.startswith("/") else url, "tabId": tab,
            "frame": {"top": top, "url": SITE + url if url.startswith("/") else url}, **fields}


def recording(*events, description="Buy a cap", scenario="Buy cap"):
    return {"version": 1, "meta": {"app": "shop", "scenario": scenario, "description": description}, "events": list(events)}


class StepsTests(unittest.TestCase):
    def convert(self, *events):
        return rs.test_case_from_recording(recording(*events))

    def test_a_flow_reads_as_sentences_with_action_words_and_test_data(self):
        result = self.convert(
            event(1, "goto"),
            event(2, "click", element={"tag": "a", "role": "link", "accessibleName": f"Caps {GLYPH}"}),
            event(3, "fill", element={"tag": "input", "role": "textbox", "attributes": {"placeholder": "Type barcode"}},
                  value="1231231"),
            event(4, "press", key="Enter", element={"tag": "input", "attributes": {"placeholder": "Type barcode"}}),
            event(5, "select", value="Large", element={"tag": "select", "getBy": {"getByLabel": {"text": "Size"}}}),
            event(6, "check", element={"tag": "input", "role": "checkbox", "accessibleName": "Gift wrap"}),
            event(7, "observe", element={"text": "Your bag"}),
            event(8, "click", element={"tag": "button", "role": "button", "accessibleName": "Add To Cart"}))
        steps = result["test_case"]["steps"]
        self.assertEqual(steps, [
            f'Open "{SITE}/"',
            'Click on the "Caps" link',
            'Enter ||1231231|| in the "Type barcode" field',
            'Press "Enter" in the "Type barcode" field',
            'Select ||Large|| from the "Size" dropdown',
            'Check the "Gift wrap" checkbox',
            'Click on the "Add To Cart" button'])
        self.assertEqual(result["test_case"]["objective"], "Buy a cap")
        self.assertEqual(test_case_format.problems(result["test_case"]), [], "every step has its action word")
        self.assertEqual([r["step"] for r in result["review"]], [None], "only: add expected results")

    def test_a_secret_is_never_read_and_an_email_names_no_field(self):
        result = self.convert(
            event(1, "goto"),
            event(2, "fill", value="me@person.example",
                  element={"tag": "input", "attributes": {"type": "email", "placeholder": "someone@example.com"}}),
            event(3, "fill", value="hunter2", masked=True,
                  element={"tag": "input", "attributes": {"type": "password"},
                           "getBy": {"getByLabel": {"text": "Enter the password for me@person.example"}}}))
        steps = result["test_case"]["steps"]
        self.assertEqual(steps[1], 'Enter ||me@person.example|| in the "email" field')
        self.assertEqual(steps[2], 'Enter the password in the "password" field')
        self.assertNotIn("hunter2", repr(result))
        self.assertEqual(result["secrets"], [{"step": 3, "field": "password",
                                              "with_value": 'Enter ||{value}|| in the "password" field'}])

    def test_a_one_time_sign_in_address_opens_where_it_returns(self):
        auth = ("https://login.example/auth?client_id=web&redirect_uri=https://shop.example/login"
                "&response_type=code&state=uyjK8p")
        result = self.convert(event(1, "goto", url=auth))
        self.assertEqual(result["test_case"]["steps"], ['Open "https://shop.example/login"'])
        self.assertIn("one-time code", result["review"][0]["why"])
        self.assertEqual(rs.address_to_open("https://login.example/auth?state=x&ui=1")[0], "https://login.example/auth?ui=1")
        self.assertEqual(rs.address_to_open(f"{SITE}/a?q=boots"), (f"{SITE}/a?q=boots", None))

    def test_a_new_tab_is_opened_in_the_same_tab_and_frames_are_listed_once(self):
        result = self.convert(
            event(1, "goto"),
            event(2, "click", element={"tag": "div", "text": "Launch"}),
            event(3, "newTab", url="/store", tab=2),
            event(4, "goto", url="/store", tab=2),
            event(5, "click", url="/store", tab=2, top=False, element={"tag": "div", "text": "Cart"}),
            event(6, "click", url="/store", tab=2, top=False,
                  element={"tag": "button", "role": "button", "attributes": {"data-component-id": "Menu Icon"}}),
            event(7, "click", url="/store", tab=2, top=False, element={"tag": "div"}))
        steps = result["test_case"]["steps"]
        self.assertEqual(steps, [f'Open "{SITE}/"', 'Click on "Launch"', f'Open "{SITE}/store"', 'Click on "Cart"',
                                 'Click on the "Menu Icon" button', "Click on the element"])
        why = {r["step"]: r["why"] for r in result["review"] if r["step"]}
        self.assertIn("new tab", why[3])
        self.assertIn("steps 4-6 are inside a frame", why[4])
        self.assertIn("data-* attribute", why[5])
        self.assertIn("no name", why[6])

    def test_a_page_an_action_moved_on_to_is_not_opened_again(self):
        result = self.convert(
            event(1, "goto"),
            event(2, "click", element={"tag": "a", "role": "link", "accessibleName": "Bag"}),
            event(3, "goto", url="/bag"),
            event(4, "goto", url="/bag"))
        self.assertEqual(result["test_case"]["steps"], [f'Open "{SITE}/"', 'Click on the "Bag" link'])

    def test_an_empty_recording_says_so(self):
        result = self.convert(event(1, "observe"))
        self.assertEqual(result["test_case"]["steps"], [])
        self.assertIn("no action", result["review"][0]["why"])


if __name__ == "__main__":
    unittest.main()
