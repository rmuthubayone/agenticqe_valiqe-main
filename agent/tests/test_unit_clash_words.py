"""
Unit tests of clash_words.py (RUL-01, publisher part): a name another thing has gets a word of what differs, a
number only when no word does.

    python -m unittest agent.tests.test_unit_clash_words -v
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import clash_words as cw  # noqa: E402
import test_model as m  # noqa: E402


class Words(unittest.TestCase):
    def test_words_leave_numbers_and_selector_syntax_out(self):
        self.assertEqual(cw.words("SAVE_FOOTER"), ["save", "footer"])
        self.assertEqual(cw.words("saveButton2"), ["save", "button"])
        self.assertEqual(cw.selector_words('role=link[name="Save"]'), ["link", "save"])
        self.assertEqual(cw.selector_words("[data-testid=order-2]"), ["order"])


class Distinct(unittest.TestCase):
    def test_a_free_name_stays(self):
        self.assertEqual(cw.distinct("Enter Email", set(), [["billing"]]), ("Enter Email", False))

    def test_a_word_from_the_hints_in_order_never_one_the_name_has(self):
        taken = {"Enter Email", "Enter Email Billing"}
        self.assertEqual(cw.distinct("Enter Email", taken, [["email"], ["billing"], ["shipping"]]),
                         ("Enter Email Shipping", False))

    def test_two_hints_before_a_number(self):
        taken = {"Pay", "Pay Card", "Pay Now"}
        self.assertEqual(cw.distinct("Pay", taken, [["card"], ["now"]]), ("Pay Card Now", False))

    def test_a_clash_word_never_a_number_when_no_word_differs(self):
        # NEW-237 (owner rule: no numbers in names): a clash word of name_words.json, then a further one.
        self.assertEqual(cw.distinct("SAVE", {"SAVE", "SAVE_COPY"}, [], style="upper"), ("SAVE_COPY_ANOTHER", True))
        self.assertEqual(cw.distinct("with_b", lambda n: n == "with_b", [], style="snake"), ("with_b_copy", True))
        self.assertEqual(cw.distinct("Read Total", {"Read Total"}, []), ("Read Total Copy", True))
        taken = {"SAVE"}
        for _ in range(10):         # the ten clash words; then the time (NEW-205), never a counter
            name, _ = cw.distinct("SAVE", taken, [], style="upper")
            self.assertNotRegex(name.replace("SAVE", ""), r"_\d+$", name)
            taken.add(name)

    def test_styles(self):
        self.assertEqual(cw.distinct("SAVE", {"SAVE"}, [["footer"]], style="upper"), ("SAVE_FOOTER", False))
        self.assertEqual(cw.distinct("with_save", {"with_save"}, [["draft"]], style="snake"),
                         ("with_save_draft", False))


class Hints(unittest.TestCase):
    def test_element_then_field_then_action_then_text(self):
        ops = [m.op("fill", m.loc("BILLING_EMAIL"), m.var("work_mail")), m.op("press", m.loc("BILLING_EMAIL"),
                                                                             m.text("Enter"))]
        other = [m.op("fill", m.loc("EMAIL"), m.var("email"))]
        selectors = {"BILLING_EMAIL": 'role=textbox[name="Billing email"s]', "EMAIL": 'role=textbox[name="Email"s]'}
        self.assertEqual(cw.hint_phrases(ops, ["work_mail"], other, ["email"], selectors),
                         [["billing"], ["billing"], ["work", "mail"], ["work", "mail"], ["press"], ["enter"]])

    def test_a_method_is_told_apart_by_what_its_element_shows_never_an_id_a_style_or_a_fragment(self):
        # NEW-126: "Read Signing Code Mono" (a style name), "Read Order Cf Fb Fea" (a piece of a generated id).
        ops = [m.op("get_text", m.loc("MONO2_15")), m.op("get_text", m.loc("APP"))]
        selectors = {"MONO2_15": "#root span.mono", "APP": '#app a[href="/items/5cf3fb2fea91"]'}
        other = [m.op("get_text", m.loc("CODE"))]
        self.assertEqual(cw.hint_phrases(ops, [], other, [], selectors), [])
        self.assertEqual(cw.distinct("Read Code", {"Read Code"}, cw.hint_phrases(ops, [], other, [], selectors)),
                         ("Read Code Copy", True), "a clash word only when no readable word tells them apart")
        self.assertEqual(cw.visible_words('role=link[name="Gold 5cf2a1b0-1234-4abc-9def-0123456789ab"s]'),
                         ["gold"])
        self.assertEqual(cw.visible_words('input[name="customer_cus"]'), [], "an input's name attribute is no text")
        self.assertEqual(cw.visible_words("role=textbox[name=\"Username\"s]"), ["username"])
        self.assertEqual(cw.readable("REF-0000123 Standard Gold ••••0008"), ["standard", "gold"])
        item = {"key": "applicationItemLink", "text": "ITM-0000123", "attributes": {"id": "cf3fb2fea9"},
                   "selectors": [{"selector": "#acct-cf3fb2fea9"}, {"selector": 'role=link[name="Gold"s]'}]}
        self.assertEqual(cw.element_hints(item, {"text": "ITM-0000122"}, shown_only=True),
                         [["gold"], ["link"]])

    def test_an_element_that_shows_nothing_is_told_apart_by_its_constants_readable_words(self):
        # Before a number: the constant's words (named from the element's label or own id), never a style name,
        # another element's id or a numbered constant's.
        self.assertEqual(cw.constant_words("BILLING_EMAIL", "#billing-email"), ["billing", "email"])
        self.assertEqual(cw.constant_words("PAY"), ["pay"])
        self.assertEqual(cw.constant_words("MONO", "#root span.mono"), [])
        self.assertEqual(cw.constant_words("APP", '#app a[href="/items/5cf3fb2fea91"]'), [])
        self.assertEqual(cw.constant_words("MONO2_15", "#root span"), [])
        ops = [m.op("fill", m.loc("BILLING_EMAIL"), m.var("email"))]
        other = [m.op("fill", m.loc("EMAIL"), m.var("email"))]
        selectors = {"BILLING_EMAIL": "#billing-email", "EMAIL": "#email"}
        self.assertEqual(cw.hint_phrases(ops, ["email"], other, ["email"], selectors), [["billing"]])
        shown = {"BILLING_EMAIL": 'role=textbox[name="Invoice address"s]', "EMAIL": "#email"}
        self.assertEqual(cw.hint_phrases(ops, ["email"], other, ["email"], shown), [["invoice", "address"]],
                         "what the element shows comes first")

    def test_a_text_gives_only_its_words_the_other_has_not(self):
        ops = [m.op("fill", m.loc("NOTE"), m.text("second page's note"))]
        other = [m.op("fill", m.loc("NOTE"), m.text("first page's note"))]
        self.assertEqual(cw.hint_phrases(ops, [], other, []), [["second"]])

    def test_a_flow_by_the_methods_only_it_calls_less_their_shared_words(self):
        calls = [{"method": "Enter User", "args": []}, {"method": "Enter Shop", "args": []}]
        self.assertEqual(cw.call_hints(calls, [{"method": "Enter User", "args": []}]), [["shop"]])

    def test_an_element_by_what_the_other_has_not_single_letters_no_word(self):
        footer = {"key": "saveButton", "name": "Save draft", "selectors": [{"selector": "#save-footer"}]}
        header = {"key": "saveButton", "name": "Save", "selectors": [{"selector": "#save-header"}]}
        self.assertEqual(cw.element_hints(footer, header), [["draft"], ["footer"]])
        self.assertEqual(cw.element_hints({"key": "x"}, None, ["#b"], ["#a"], extra=["Billing"]), [["billing"]])
        self.assertEqual(cw.element_hints({"selectors": ["#b"]}, {"selectors": ["#a"]}), [], "a letter is no word")


class RecordIdLetters(unittest.TestCase):
    """NEW-244: no name takes the letters of a record ID (a UUID, a hash) an element's link or id carries."""

    UUID_HREF = "/accounts/e8d0d9b0-14cf-51b4-8a6d-3a72fb586fea"

    def account_link(self, number, href):
        return {"key": "applicationAccountLink", "tag": "a", "role": "link", "text": number,
                "attributes": {"href": href, "class": "mono",
                               "data-testid": f"application-account-link-{number}"},
                "selectors": [{"selector": f'[data-testid="application-account-link-{number}"]', "kind": "testid"},
                              {"selector": f'a[href="{href}"]', "kind": "css"}]}

    def test_words_leave_a_uuid_and_a_hash_out(self):
        self.assertEqual(cw.words(self.UUID_HREF), ["accounts"])
        self.assertEqual(cw.words("row-3a72fb586fea"), ["row"])
        self.assertEqual(cw.selector_words(f'a[href="{self.UUID_HREF}"]'), ["href", "accounts"])
        self.assertEqual(cw.words("Read Account Opened"), ["read", "account", "opened"], "words stay words")

    def test_a_second_account_link_is_never_told_apart_by_its_ids_letters(self):
        first = self.account_link("4100000008", "/accounts/0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0")
        second = self.account_link("4200000005", self.UUID_HREF)
        hints = cw.element_hints(second, first)
        self.assertFalse({"cf", "fb", "fea"} & {w for h in hints for w in h}, hints)
        name, _ = cw.distinct("Read Account", {"Read Account"}, hints)
        self.assertNotIn("Cf", name)
        self.assertNotIn("Fea", name)

    def test_a_locator_constant_takes_no_ids_letters(self):
        import model_builder
        locators = model_builder.Locators()
        locators.page = "Entry Form"
        names = [locators.variable(e, e["selectors"][0]["selector"]) for e in (
            self.account_link("4100000008", "/accounts/0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"),
            self.account_link("4200000005", self.UUID_HREF))]
        self.assertEqual(len(set(names)), 2, names)
        self.assertFalse([n for n in names if {"CF", "FB", "FEA"} & set(n.split("_"))], names)


if __name__ == "__main__":
    unittest.main()
