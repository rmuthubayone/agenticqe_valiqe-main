"""
NEW-138: a page is crawled under a name made of its address's words until it is named after the crawl - a
record's ID (a UUID, a long number) is no word of it, on the path or in a '#/' route; a '#/' route is read as the
path when a page is named after its address.

    python -m unittest agent.tests.test_crawl_temp_names
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawler  # noqa: E402
import page_names  # noqa: E402
from test_crawler_gaps import BrowserCase  # noqa: E402


class AddressNames(unittest.TestCase):

    def test_a_route_is_read_as_the_path(self):
        self.assertEqual("Items", page_names.url_name("https://site.test/#/items/12345678"))
        self.assertEqual("Open", page_names.url_name("https://site.test/app/#!/items/open"))
        self.assertEqual("Orders", page_names.url_name("https://site.test/orders#top"))      # an anchor: no route
        self.assertEqual("Home", page_names.url_name("https://site.test/#/"))
        self.assertEqual(["app", "items"],
                         page_names.path_segments("https://site.test/app/#/items/ede95f55-c0d8-4f3a-9a1b-0123456789ab"))
        self.assertEqual(["app"], page_names.path_segments("https://site.test/app/#/items", routes=False))

    def test_clash_hints_read_the_route_once(self):
        hints = page_names.clash_hints("https://site.test/app/#/orders/open")
        self.assertEqual(["Open", "Orders", "App"], hints)


class CrawledUnderAddressWords(BrowserCase):

    def test_record_ids_are_left_out_of_the_names_pages_are_crawled_under(self):
        config = self.config("records/start.html", pages=[], site={
            "max_pages": 8, "max_pages_per_template": 8, "use_sitemap": False, "hash_routes": True,
            "page_types": {"enabled": False}})
        config["limits"].update(max_states_per_page=2, max_depth=1)
        entries = crawler.crawl_site(config, self.tmp / "site", browser=self.browser)
        crawled = {e["url"].split("/records/", 1)[1]: e["folder"] for e in entries if e.get("status") == "crawled"}
        self.assertEqual("gaps_records_products", crawled["products/12345678.html"], crawled)
        self.assertEqual("gaps_records_items", crawled["items/ede95f55-c0d8-4f3a-9a1b-0123456789ab.html"], crawled)
        self.assertEqual("gaps_records_start-html_orders", crawled["start.html#/orders/87654321"], crawled)
        # The list and one of its records: nothing readable tells them apart - the record's ID does.
        self.assertEqual("gaps_records_reports", crawled["reports/"], crawled)
        self.assertEqual("gaps_records_reports_12345678-html", crawled["reports/12345678.html"], crawled)
        self.assertEqual(len(crawled), len(set(crawled.values())), "two pages never share a folder")


if __name__ == "__main__":
    unittest.main()
