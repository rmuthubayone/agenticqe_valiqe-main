"""A site crawl that raises still leaves site.json and the coverage file, marked partial (BUG-97)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
from crawl_store import COVERAGE, SITE, CrawlStore  # noqa: E402

CONFIG = {"app": "x", "start_url": "http://localhost:9/", "pages": [{"name": "a", "url": "http://localhost:9/a"}]}


class BrokenPool:
    """A pool that fails as soon as the crawl asks it for a page."""

    workers = 1

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def new_registry(self):
        raise RuntimeError("the pool broke")

    def submit(self, *args, **kwargs):
        raise RuntimeError("the pool broke")


class SummariesOnErrorTests(unittest.TestCase):
    def test_a_crawl_body_that_raises_leaves_both_files_marked_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            entries = [{"url": "http://localhost/a", "name": "a", "folder": "a", "status": "failed",
                        "reason": "x", "template": "/a"}]
            with self.assertRaises(RuntimeError):
                with crawler.summaries_on_error(out, entries):
                    raise RuntimeError("the pool broke")
            store = CrawlStore(out)
            site, coverage = store.read_json(SITE), store.read_json(COVERAGE)
            self.assertTrue(all(e["partial"] and e["partial_error"] == "RuntimeError" for e in site))
            self.assertTrue(coverage["partial"])
            self.assertEqual(coverage["partial_error"], "RuntimeError")

    def test_when_the_write_fails_too_the_original_error_is_the_one_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            with crawl_patch.object(crawler, "write_site_and_coverage", side_effect=OSError("disk full")), \
                    crawl_patch.object(crawler, "log"):
                with self.assertRaises(RuntimeError) as caught:
                    with crawler.summaries_on_error(Path(tmp) / "out", []):
                        raise RuntimeError("the pool broke")
            self.assertEqual(str(caught.exception), "the pool broke")

    def test_crawl_site_with_a_pool_that_breaks_leaves_a_partial_site_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            with crawl_patch.object(crawler, "PagePool", BrokenPool), crawl_patch.object(crawler, "log"):
                with self.assertRaises(RuntimeError):
                    crawler.crawl_site(crawler.load_config_dict(CONFIG) if hasattr(crawler, "load_config_dict")
                                       else CONFIG, out)
            self.assertTrue(CrawlStore(out).exists(SITE))
            self.assertTrue(CrawlStore(out).read_json(COVERAGE)["partial"])

    def test_a_normal_write_carries_no_mark_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            crawler.write_site_and_coverage(out, [{"url": "u", "name": "a", "folder": "a", "status": "skipped",
                                                   "partial": True, "partial_error": "X"}])
            self.assertNotIn("partial", json.dumps(CrawlStore(out).read_json(SITE)))
            self.assertNotIn("partial", CrawlStore(out).read_json(COVERAGE))


if __name__ == "__main__":
    unittest.main()
