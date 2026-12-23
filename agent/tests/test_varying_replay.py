"""
NEW-247 part 3: replaying past builds (agent/src/varying_replay.py) counts, per build, the locators holding a value
that varies between recordings of their page - as published, with round 81's rules, and with the other recordings
compared - reading the build folder and its crawl only, writing nothing.

    python -m unittest agent.tests.test_varying_replay
"""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
_SRC = _TESTS.parent / "src"
for _path in (str(_SRC), str(_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import varying_replay  # noqa: E402
from test_varying_recordings import account_link, cleaned, write  # noqa: E402


class ReplayingAPastBuild(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        crawl = root / "crawl" / "app"
        for page, number in (("owner-a", "41"), ("owner-b", "42")):
            write(crawl / page / "crawl_report.json", {"label": f"app_{page}"})
            write(crawl / page / "scans" / "1.scan.json", {"meta": {"url": f"http://h/owners/{page}"}})
            write(crawl / page / "scans" / "1.pruned.json", cleaned([account_link(number)], f"http://h/owners/{page}"))
        self.build = root / "builds" / "t1"
        scan = crawl / "owner-a" / "scans" / "1.scan.json"
        write(self.build / "merged_elements.json",
              {"metadata": {"sources": [{"scan": 1, "page": "app_owner-a", "url": "http://h/owners/owner-a"}]},
               "elements": [dict(account_link("41"), scans=[1])]})
        write(self.build / "step_plan.json",
              {"steps": [{"step": 1, "action_type": "CLICK", "element": dict(account_link("41"), scans=[1])}]})
        write(self.build / "route.json", {"library": str(crawl.parent)})
        write(self.build / "run_report.json", {"scans": [str(scan)]})
        write(self.build / "page_types.json", {"app_owner-a": "Owner", "app_owner-b": "Owner"})
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_before_and_after_and_writes_nothing(self):
        before = sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*"))
        result = varying_replay.measure(self.build)
        self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*")), before)
        self.assertEqual((result["steps"], result["recordings"], result["learned"]), (1, 1, [0, 1]))
        self.assertEqual(result["published"]["primary"], 1)
        self.assertGreaterEqual(result["published"]["locators"], 1)
        self.assertEqual(result["round 81"]["primary"], 1)       # one scan of the page: nothing learned then
        self.assertEqual(result["NEW-247"], {"primary": 0, "locators": 0})

    def test_the_folder_of_builds_is_read_and_a_total_printed(self):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(varying_replay.main([str(self.build.parent)]), 0)
        lines = printed.getvalue().splitlines()
        self.assertTrue(lines[1].startswith("t1"))
        self.assertTrue(lines[-1].startswith("total"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(varying_replay.main([str(self.root / "nothing")]), 2)


if __name__ == "__main__":
    unittest.main()
