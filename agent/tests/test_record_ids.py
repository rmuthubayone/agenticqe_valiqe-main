"""Record ids (NEW-219): ordinary short words are never an ID's letters; an ID's letters are, alone or with the crawl's evidence."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from record_ids import is_id_letters, is_record_id, without_numbers   # noqa: E402


class IdLettersTests(unittest.TestCase):
    def test_ordinary_short_words_are_no_id(self):
        for text in ("ab cd ef", "be a bad", "ab-cd-ef", "a-be-fed", "dead beef cafe face"):
            self.assertFalse(is_id_letters(text), text)
            self.assertFalse(is_record_id(text.replace(" ", "-")), text)
        self.assertEqual(without_numbers("Ab cd ef"), "Ab cd ef")

    def test_the_owners_cases_are_still_refused(self):
        for text in ("a-aa-bde-e-bd-f", "ede-f-c-d-ae-a-a-e-aa"):
            self.assertTrue(is_id_letters(text), text)
            self.assertTrue(is_record_id(text), text)
        self.assertEqual(without_numbers("Account Ede f C d Ae a A e aa"), "Account")

    def test_a_short_shape_is_an_id_when_the_crawl_shows_it_with_digits(self):
        seen = ["ab12-cd34-ef56", "accounts"]
        self.assertTrue(is_id_letters("ab-cd-ef", seen))
        self.assertTrue(is_record_id("ab-cd-ef", seen))
        self.assertFalse(is_id_letters("ab-cd-ef", ["accounts", "ab-cd-ef"]))      # no digits seen: still words
        self.assertFalse(is_id_letters("ab-cd-ef", ["ab12-cd34-ef56-aa9"]))        # another shape
        self.assertTrue(is_id_letters("a-be-cd-ef", ["a1-be2-cd3-ef4"]))           # four pieces: only with the crawl

    def test_five_short_pieces_are_words_unless_most_are_one_letter(self):
        for text in ("a be cd ef ab", "ab cd ef ab cd ef", "be a bad ace"):
            self.assertFalse(is_id_letters(text), text)
            self.assertFalse(is_record_id(text.replace(" ", "-")), text)
        self.assertTrue(is_id_letters("a-b-c-de-f"))


class WiringTests(unittest.TestCase):
    """The crawl's evidence reaches every place a name is made from a URL, a title or a type (NEW-219)."""

    SEEN = ["https://x.example/orders/ab12-cd34-ef56", "https://x.example/orders/ab-cd-ef"]

    def test_urls_and_names_use_the_crawl_evidence(self):
        import page_names
        from record_ids import segments_seen
        seen = segments_seen(self.SEEN)
        url = self.SEEN[1]
        self.assertEqual(page_names.path_segments(url), ["orders", "ab-cd-ef"])
        self.assertEqual(page_names.path_segments(url, evidence=seen), ["orders"])
        self.assertEqual(page_names.url_name(url, seen), "Orders")
        self.assertEqual(page_names.url_folder_name(url, evidence=seen), "orders")
        self.assertEqual(page_names.url_name(url), "Ab Cd Ef")      # no evidence: three short words
        self.assertEqual(page_names.without_numbers("Orders Ab cd ef", seen), "Orders")
        self.assertEqual(page_names.without_numbers("Orders Ab cd ef"), "Orders Ab cd ef")
        self.assertNotIn("Ab", " ".join(page_names.clash_hints(url, evidence=seen)))

    def test_page_types_use_the_crawl_evidence(self):
        import crawl_scans
        from record_ids import segments_seen
        seen = segments_seen(self.SEEN)
        self.assertEqual(crawl_scans.code_type_name("shop_orders_ab-cd-ef", "shop_"), "Orders Ab Cd Ef")
        self.assertEqual(crawl_scans.code_type_name("shop_orders_ab-cd-ef", "shop_", seen), "Orders")
        self.assertEqual(crawl_scans.url_type_name(self.SEEN[1], seen), "Orders")

    def test_a_recording_names_its_pages_with_the_evidence_of_its_own_urls(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_recording_reader import CONFIG, element, event, recording, journey
        rec = recording(
            event(2, "click", "/orders/ab12-cd34-ef56", element=element("a.one", tag="a", role="link")),
            event(3, "click", "/orders/ab-cd-ef", element=element("a.two", tag="a", role="link")),
            event(4, "click", "/orders/ab-cd-ef", element=element("#x", tag="button", role="button")))
        crawls = [step["crawl"] for step in journey(rec, CONFIG)["steps"] if "crawl" in step]
        self.assertFalse([name for name in crawls if "ab" in name], crawls)


if __name__ == "__main__":
    unittest.main()
