"""
Shared files of a crawl output are written under their lock (ARC-23): coverage.json, run_summary.json,
page_summary.json, page_names.json, page_types.json and the page-type cache. Each write is caught and, while it
happens, another thread tries the file's lock: it must find it held. page_types.json written by the naming pass
keeps a type another writer added meanwhile.

Temp folders only.

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_shared_file_locks -v
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import crawl_store  # noqa: E402
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import page_names  # noqa: E402
import safe_files  # noqa: E402


def held(path):
    """Whether another thread finds path's lock held now."""

    found = []

    def other():
        try:
            with safe_files.file_lock(path, timeout=0.3):
                found.append(False)
        except TimeoutError:
            found.append(True)

    thread = threading.Thread(target=other)
    thread.start()
    thread.join()
    return found[0]


class LockCase(unittest.TestCase):

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="locks_"))
        self.addCleanup(shutil.rmtree, self.out, True)
        self.writes = {}

    def watch(self, module, name):
        real = getattr(module, name)

        def write(path, *args, **kwargs):
            self.writes[Path(path).name] = held(path)
            return real(path, *args, **kwargs)

        patcher = mock.patch.object(module, name, write)
        patcher.start()
        self.addCleanup(patcher.stop)

    def page(self, folder, **report):
        (self.out / folder).mkdir()
        data = {"page": folder, "label": f"app_{folder}", "entry_url": f"https://example.com/{folder}",
                "finished": True, "states": 1, "passes": 1, "page_type": f"app_{folder}", **report}
        (self.out / folder / "crawl_report.json").write_text(json.dumps(data), encoding="utf-8")
        (self.out / folder / "transitions.json").write_text("[]", encoding="utf-8")
        (self.out / folder / "states.json").write_text(json.dumps([{"n": 1, "url": data["entry_url"]}]),
                                                       encoding="utf-8")


class TestCrawlerWrites(LockCase):

    def test_coverage_run_summary_and_page_summary(self):
        self.page("a")
        self.watch(crawl_store, "write_text")       # every crawl output file is written through crawl_store (ARC-20)
        with crawl_patch.object(crawler, "log"):
            crawler.write_coverage(self.out, [{"folder": "a", "name": "a", "status": "crawled"}])
            crawler.write_run_summary(self.out, 10)
        self.assertEqual(self.writes, {"coverage.json": True, "run_summary.json": True, "page_summary.json": True})


class TestNamingWrites(LockCase):

    def test_a_recorded_page_name(self):
        self.watch(crawl_store, "write_text")
        page_names.record_name(self.out, "a", "Alpha")
        self.assertEqual(self.writes, {"page_names.json": True})

    def test_page_types_keep_a_type_added_meanwhile(self):
        types_file = self.out / page_names.TYPES_FILE
        types_file.write_text(json.dumps({"x": {"name": "X"}, "added": {"name": "Added"}}), encoding="utf-8")
        self.watch(crawl_store, "write_text")
        mine = {"x": {"name": "X2"}}           # read before "added" was written by another writer
        page_names._write_types(self.out, mine, removed=("gone",))
        self.assertEqual(json.loads(types_file.read_text(encoding="utf-8")),
                         {"x": {"name": "X2"}, "added": {"name": "Added"}})
        self.assertEqual(self.writes, {"page_types.json": True})
        page_names._write_types(self.out, {"x": {"name": "X2"}}, removed=("added",))
        self.assertEqual(json.loads(types_file.read_text(encoding="utf-8")), {"x": {"name": "X2"}})


class TestRouteWrites(LockCase):

    def test_page_types_and_their_cache(self):
        self.page("a")
        self.page("b")
        self.watch(crawl_store, "write_text")
        crawl_scans.page_types(self.out, keep=True)      # the crawler's own call keeps the cache (NEW-135)
        self.assertEqual(self.writes, {crawl_scans.PAGE_TYPES_CACHE: True, crawl_scans.PAGE_TYPES_FILE: True})


if __name__ == "__main__":
    unittest.main()
