"""
NEW-171 (rest): a field's kind (field_kind) and whether its value is private (sensitive_field) read the words of the
call's config (crawl_words.call_words, as system_action and is_download do), never this process's lists: one
project's words never reach another config's call made in the same process.

    python -m unittest agent.tests.test_crawl_field_words
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from crawl_forms import form_value, sensitive_field  # noqa: E402
from crawl_words import call_words, field_kind, generated_value  # noqa: E402

MEMBERS = {"words": {"sensitive_fields": ["membership"], "field_kinds": {"email": ["correo"]}}}
OTHER = {"words": {"sensitive_fields": ["loyalty"]}}


def field(label, tag="input", **attributes):
    return {"tag": tag, "label": label, "attributes": attributes}


class TwoConfigsInOneProcess(unittest.TestCase):

    def setUp(self):
        call_words(MEMBERS)          # a crawl with MEMBERS read its words in this process first

    def test_a_private_field_by_the_calls_own_words(self):
        tier = field("Membership tier", "select", id="tier")
        self.assertTrue(sensitive_field(tier, MEMBERS))
        self.assertFalse(sensitive_field(tier, OTHER), "the other project's words, not the process's")
        self.assertFalse(sensitive_field(tier))
        self.assertEqual(form_value(tier, "gold", "select", MEMBERS), "filled")
        self.assertEqual(form_value(tier, "gold", "select", OTHER), "gold")
        self.assertEqual(form_value(field("Loyalty level", "select"), "gold", "select", OTHER), "filled")
        self.assertTrue(sensitive_field(field("Password", type="password"), OTHER), "a password always")

    def test_a_fields_kind_by_the_calls_own_words(self):
        mail = field("", name="correoPersonal")
        self.assertEqual(field_kind(mail, MEMBERS), "email")
        self.assertEqual(field_kind(mail, OTHER), "text")
        self.assertEqual(field_kind(mail), "text")
        self.assertEqual(field_kind(field("", name="emailAddress"), OTHER), "email", "crawl_words.json's own")
        self.assertEqual(generated_value(mail, MEMBERS)[0], "email")
        self.assertEqual(generated_value(mail, OTHER)[0], "text")


if __name__ == "__main__":
    unittest.main()
