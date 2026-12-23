"""
NEW-139: a clash word taken from a page's heading never is a value the page shows as record data (a person's name
in a table cell or a read-only field, an email, a number, a record id); the page's static words (its controls and
labels) come first. No name lists.

    python -m unittest agent.tests.test_clash_heading_values
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import page_names  # noqa: E402
from test_page_names import page, write  # noqa: E402


def element(key, role=None, name=None, tag=None, css=None, region="main", **extra):
    return {"key": key, "element": {"role": role, "tag": tag, "accessibleName": name, "text": name,
                                    "cssPath": css or f"main > {tag or 'div'}", "section": {"role": region}, **extra}}


class Headings(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "site"

    def headings(self, *elements, folder="detail"):
        page(self.root, folder, f"https://site.test/{folder}", "Customers | Site")
        write(self.root / folder / "scans" / "1.scan.json", {"meta": {}, "elements": list(elements)})
        return page_names.page_headings(self.root / folder)

    def test_a_name_shown_in_a_table_cell_is_no_clash_word(self):
        self.assertEqual(["Customers"], self.headings(
            element("h", "heading", "Customers Avery Adams", "h1"),
            element("c", None, "Avery Adams", "span", "main > table > tbody > tr > td > span", textPass=True)))

    def test_a_name_in_a_read_only_field_or_a_description_list(self):
        self.assertEqual(["Customers"], self.headings(
            element("h", "heading", "Customers Avery Adams", "h1"),
            element("f", "textbox", None, "input", attributes={"readonly": "", "value": "Avery Adams"})))
        self.assertEqual(["Customers"], self.headings(
            element("h", "heading", "Customers Avery Adams", "h1"),
            element("d", "definition", "Avery Adams", "dd", "main > dl > dd")))

    def test_emails_numbers_and_record_ids_are_no_clash_words(self):
        self.assertEqual(["Messages for"], self.headings(
            element("h", "heading", "Messages 12345678 for avery@site.test ede95f55c0d8", "h1")))

    def test_the_pages_static_words_come_first(self):
        self.assertEqual(["Orders", "Open Orders"], self.headings(
            element("n", "link", "Orders", "a", "nav > a", region="navigation"),
            element("h", "heading", "Open Orders Avery Adams", "h1"),
            element("v", None, "Avery Adams", "td", "main > table > tbody > tr > td")))

    def test_a_heading_shown_as_no_data_is_kept(self):
        self.assertEqual(["Open Orders"], self.headings(element("h", "heading", "Open Orders", "h1")))

    def test_a_heading_that_held_no_data_keeps_its_readable_words_first(self):
        # A word no control names ("options") is no record data: the heading is read whole before its static words.
        self.assertEqual(["Gift options", "Gift"], self.headings(
            element("h", "heading", "Gift options", "h1"),
            element("w", "button", "Gift wrap", "button")))
        # Numbers and record ids are no readable words: dropping them is no data held.
        self.assertEqual(["Gift options", "Gift"], self.headings(
            element("h", "heading", "Gift options 12345678", "h1"),
            element("w", "button", "Gift wrap", "button")))


class ClashNames(unittest.TestCase):

    def test_two_record_pages_of_one_name_are_told_apart_without_the_persons_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "site"
            for folder, person in (("customer-a", "Avery Adams"), ("customer-b", "Blake Brown")):
                page(root, folder, f"https://site.test/customers/{folder}", "Customers | Site")
                write(root / folder / "scans" / "1.scan.json", {"meta": {}, "elements": [
                    element("h", "heading", f"Customers {person}", "h1"),
                    element("v", "definition", person, "dd", "main > dl > dd")]})
            plan = page_names.plan_names(root, app="site")
            names = {entry["old"]: entry["name"] for entry in plan["pages"]}
            self.assertFalse([name for name in names.values() if "Avery" in name or "Blake" in name], names)
            self.assertEqual(2, len(set(names.values())), names)


if __name__ == "__main__":
    unittest.main()
