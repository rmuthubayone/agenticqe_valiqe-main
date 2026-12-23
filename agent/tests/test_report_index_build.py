"""
NEW-135: a build reads a crawl, never writes into it. The index of what each page's report says (report_index) is
kept in memory for a build; only the crawler's own calls (naming, typing or capturing pages) keep its cache file.
NEW-173: the same for page_types.json: a build types the pages in memory, only the crawler writes the file.

    python -m unittest agent.tests.test_report_index_build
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

import crawl_scans  # noqa: E402


def crawl(root, pages):
    for name, label, page_type in pages:
        (root / name).mkdir(parents=True)
        (root / name / "crawl_report.json").write_text(json.dumps(
            {"label": label, "page_type": page_type, "entry_url": f"https://site.test/{name}",
             "identity": "member" if name == "home" else None}), encoding="utf-8")


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


class ABuildLeavesTheCrawlAlone(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "crawl"
        crawl(self.root, [("home", "site_home", "site_home"), ("help", "site_help", None),
                          ("guide", "site_guide", "site_guide")])
        self.addCleanup(crawl_scans.forget_report_index, self.root)

    def build_lookups(self):
        crawl_scans.crawl_identities(self.root)
        crawl_scans.crawled_without_user_type(self.root)
        return crawl_scans.page_types(self.root)

    def test_no_cache_file_is_written_by_a_build(self):
        crawl_scans.page_types(self.root, keep=True)                 # the crawler typed its pages
        (self.root / crawl_scans.PAGE_TYPES_CACHE).unlink()           # a crawl that kept no cache
        crawl_scans.forget_report_index(self.root)
        before = snapshot(self.root)
        labels = self.build_lookups()
        self.assertEqual(before, snapshot(self.root))
        self.assertEqual("Help", labels["site_help"])

    def test_a_kept_cache_is_read_not_rewritten(self):
        crawl_scans.page_types(self.root, keep=True)
        self.assertTrue((self.root / crawl_scans.PAGE_TYPES_CACHE).exists())    # the crawler keeps it
        crawl_scans.forget_report_index(self.root)
        # A report changed after the cache was kept: read again, the crawl's files untouched.
        report = self.root / "help" / "crawl_report.json"
        report.write_text(json.dumps({"label": "site_help", "page_type": None, "identity": "visitor"}),
                          encoding="utf-8")
        os.utime(report, (1, 1))
        before = snapshot(self.root)
        self.assertEqual({"member": None, "visitor": None}, crawl_scans.crawl_identities(self.root))
        self.build_lookups()
        self.assertEqual(before, snapshot(self.root))

    def test_a_build_types_pages_in_memory_without_writing_page_types(self):
        # NEW-173: a crawl the crawler has not typed yet (or a page it added since): a build's lookup types
        # the pages for itself and leaves page_types.json, its lock and the cache unwritten.
        before = snapshot(self.root)
        labels = self.build_lookups()
        self.assertEqual("Help", labels["site_help"])
        self.assertEqual(before, snapshot(self.root))
        self.assertEqual([], sorted(path.name for path in self.root.iterdir() if path.is_file()))
        # The crawler's own call still writes it.
        crawl_scans.page_types(self.root, keep=True)
        self.assertTrue((self.root / crawl_scans.PAGE_TYPES_FILE).exists())

    def test_a_renamed_page_is_read_again(self):
        self.assertIn("help", crawl_scans.report_index(self.root))
        (self.root / "help").rename(self.root / "support")
        index = crawl_scans.report_index(self.root)
        self.assertEqual(["guide", "home", "support"], sorted(index))
        self.assertEqual("site_help", index["support"]["label"])
        # Two pages swapping their folders, reports of one modification time: read again once forgotten
        # (page_names.apply_names forgets a renamed crawl).
        for name in ("home", "guide"):
            os.utime(self.root / name / "crawl_report.json", (5, 5))
        crawl_scans.report_index(self.root)
        (self.root / "home").rename(self.root / "swap")
        (self.root / "guide").rename(self.root / "home")
        (self.root / "swap").rename(self.root / "guide")
        crawl_scans.forget_report_index(self.root)
        index = crawl_scans.report_index(self.root)
        self.assertEqual("site_guide", index["home"]["label"])
        self.assertEqual("site_home", index["guide"]["label"])


if __name__ == "__main__":
    unittest.main()
