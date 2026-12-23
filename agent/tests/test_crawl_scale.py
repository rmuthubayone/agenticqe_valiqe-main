"""
The crawl's own work grows with the pages, not with their square (ARC-19): the page-type decision carries its
groups from page to page (the same decisions as the former replay), a saved page re-reads only the reports that
changed, the queue takes each linked page once. Synthetic crawls with a stand-in page pool; no browser.

Timings at 2,000 pages: agent/tests/bench_crawl_scale.py (run by hand, before and after a change).

Run (worktree root, Git Bash):
    python -m unittest agent.tests.test_crawl_scale -v
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TESTS = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.abspath(os.path.join(_TESTS, "..", "src"))
for path in (_SRC, _TESTS):
    if path not in sys.path:
        sys.path.insert(0, path)

import bench_crawl_scale as bench  # noqa: E402
import crawler  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import page_types  # noqa: E402
from test_page_types import old_decision, old_decisions, synthetic_registry  # noqa: E402


class TestCarriedPageTypes(unittest.TestCase):

    def test_page_by_page_decisions_are_the_former_ones(self):
        records = synthetic_registry(2000)
        registry = {"run": "a"}
        decided = []
        started = time.perf_counter()
        for order in range(2000):
            record = records[order]
            decided.append(crawler.PageTypeJob(registry, order, wait_s=1).decide(record["sig"], record["name"]))
        seconds = time.perf_counter() - started
        self.assertEqual(decided, old_decisions(records, 2000))
        for order in (0, 1, 500, 1999):
            self.assertEqual(decided[order], old_decision(order, records), order)
        self.assertLess(seconds, 10, "2,000 decisions carried page by page")

    def test_a_late_page_that_turns_up_counts_again(self):
        widget = ["button|button|main"]
        registry = {"run": "b", 1: {"sig": widget, "name": "b"}}           # page 0 is stuck
        self.assertEqual(crawler.PageTypeJob(registry, 2, wait_s=0.3).decide(widget, "c"), (True, "b"))
        self.assertTrue(registry.get("late:0"))
        registry[0] = {"sig": widget, "name": "a"}                         # it turns up: it counts again
        self.assertEqual(crawler.PageTypeJob(registry, 3, wait_s=1).decide(widget, "d"),
                         old_decision(3, registry))
        self.assertEqual(crawler.PageTypeJob(registry, 3, wait_s=1).choice, None)

    def test_a_retried_page_makes_the_groups_built_again(self):
        a, b = ["button|button|main"], ["textbox|input|form"]
        registry = {"run": "c"}
        crawler.PageTypeJob(registry, 0, wait_s=1).decide(None, "a")        # failed before its scan
        crawler.PageTypeJob(registry, 1, wait_s=1).decide(b, "b")
        crawler.PageTypeJob(registry, 0, wait_s=1).decide(a, "a")           # retried: its signature now
        self.assertEqual(registry["generation"], 1)
        decision = crawler.PageTypeJob(registry, 2, wait_s=1).decide(a, "c")
        self.assertEqual(decision, old_decision(2, registry))
        self.assertEqual(decision, (True, "a"))

    def test_a_retry_writes_its_record_before_it_raises_the_generation(self):
        """A worker that sees the new generation must find the retried page's new record: with the generation
        raised first, it could rebuild its groups with the old record and keep them as fresh."""

        a, b = ["button|button|main"], ["textbox|input|form"]

        class Watched(dict):
            def __init__(self, *args):
                super().__init__(*args)
                self.writes, self.seen = [], []

            def __setitem__(self, key, value):
                self.writes.append(key)
                if key == "generation":      # what another worker reads the moment the generation rises
                    self.seen.append(self.get(0))
                super().__setitem__(key, value)

        registry = Watched({"run": "f"})
        crawler.PageTypeJob(registry, 0, wait_s=1).decide(b, "a")
        crawler.PageTypeJob(registry, 0, wait_s=1).decide(a, "a")           # retried, its signature changed
        self.assertLess(registry.writes.index(0, 1), registry.writes.index("generation"), registry.writes)
        self.assertEqual(registry.seen, [{"sig": a, "name": "a"}])
        self.assertEqual(registry["generation"], 1)

    def test_another_run_has_its_own_groups(self):
        sig = ["button|button|main"]
        first, second = {"run": "d"}, {"run": "e"}
        for order in range(3):
            crawler.PageTypeJob(first, order, wait_s=1).decide(sig, f"x{order}")
        self.assertEqual(crawler.PageTypeJob(second, 0, wait_s=1).decide(sig, "y0"), (True, "y0"))


class TestSaves(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crawl_scale_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def site(self, pages):
        with crawl_patch.object(crawler, "PagePool", bench.StandInPool), crawl_patch.object(crawler, "log"):
            bench.crawler_module = crawler
            bench.StandInPool.pages = pages
            config = {"app": "t", "start_url": f"{bench.HOST}/p/0.html", "allowed_domains": ["127.0.0.1"],
                      "pacing": {"enabled": False},
                      "site": {"max_pages": pages, "max_pages_per_template": pages * 10, "use_sitemap": False,
                               "follow_flows": False, "compare_flows": False, "scan_popups": False}}
            return crawler.crawl_site(config, self.tmp / "out")

    def test_a_save_reads_only_the_reports_that_changed(self):
        entries = self.site(120)
        out = self.tmp / "out"
        crawled = [e for e in entries if e.get("folder")]
        self.assertEqual(len(crawled), 120)
        crawler.write_coverage(out, entries)
        report_file = out / crawled[5]["folder"] / "crawl_report.json"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        report["finished"] = False
        report["error"] = "changed"
        crawler.write_safely(report_file, json.dumps(report))
        reads = []
        real = crawler._read_json

        def counted(path, default=None):
            if str(path).endswith("crawl_report.json"):
                reads.append(Path(path).parent.name)
            return real(path, default)

        with crawl_patch.object(crawler, "_read_json", counted), crawl_patch.object(crawler, "log"):
            data = crawler.write_coverage(out, entries)
        self.assertEqual(reads, [crawled[5]["folder"]], "only the changed report is read again")
        self.assertEqual([row["folder"] for row in data["pages_failed"]], [crawled[5]["folder"]])

    def test_each_linked_page_is_queued_once(self):
        appended = []
        real = crawler.collections.deque

        class Counting(real):
            def append(self, item):
                appended.append(item.get("url"))
                super().append(item)

        with mock.patch.object(crawler.collections, "deque", Counting):
            entries = self.site(150)
        self.assertEqual(sum(1 for e in entries if e.get("status") == "crawled"), 150)
        self.assertEqual(len(appended), len(set(appended)), "a page many pages link to is queued once")


SUMMARY_FILES = ("site.json", "coverage.json", "page_summary.json")


class TestWaitingSaves(unittest.TestCase):
    """A large crawl output's page saves wait for one write of site.json, coverage.json and page_summary.json
    (ARC-19): a save costs the same at any number of pages; the files, once written, are what writing each save
    gave; readers find whole files; a crash loses no save."""

    PAGES = 60

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="crawl_saves_"))
        self.reset()
        self.patches = [crawl_patch.object(crawler, "SUMMARY_DEFER_PAGES", 20),
                        crawl_patch.object(crawler, "SUMMARY_FLUSH_SAVES", 1000),
                        crawl_patch.object(crawler, "SUMMARY_FLUSH_SECONDS", 60.0),
                        crawl_patch.object(crawler, "log")]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.reset()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def reset():
        for state in crawler._SUMMARY_STATE.values():
            if state["timer"] is not None:
                state["timer"].cancel()
        crawler._SUMMARY_STATE.clear()

    def site(self, pages, name="out"):
        """A synthetic site crawl in tmp/out (name "out"), or a copy of it (another name)."""

        out = self.tmp / name
        if name == "out":
            TestSaves.site(self, pages)
        else:
            shutil.copytree(self.tmp / "out", out)
        crawler.write_page_summary(out)
        return out, [e for e in json.loads((out / "site.json").read_text(encoding="utf-8")) if e.get("folder")]

    @staticmethod
    def files(out):
        return {name: json.loads((out / name).read_text(encoding="utf-8")) for name in SUMMARY_FILES}

    @staticmethod
    def change(out, folder, n):
        report_file = out / folder / "crawl_report.json"
        report = json.loads(report_file.read_text(encoding="utf-8"))
        report.update(finished=n % 3 != 0, error=None if n % 3 else "changed", states=n + 2)
        report_file.write_text(json.dumps(report), encoding="utf-8")
        return report

    def saves(self, out, entries, count=15):
        for n, entry in enumerate(entries[:count]):
            report = self.change(out, entry["folder"], n)
            crawler._merge_entries(out, [dict(entry, states=report["states"], status="crawled" if report["finished"]
                                              else "failed", reason=report["error"], updated_by=f"save {n}")])

    def watched_writes(self):
        """The summary files written (by the crawler or through crawl_store), and the patch that watches them."""

        import contextlib
        import crawl_store
        written = []

        def watching(real):
            def watch(path, text, *args, **kwargs):
                if Path(path).name in SUMMARY_FILES:
                    written.append(Path(path).name)
                return real(path, text, *args, **kwargs)
            return watch

        class Watch:
            def __enter__(self):
                self.stack = contextlib.ExitStack()
                self.stack.enter_context(crawl_patch.object(crawler, "write_safely", watching(crawler.write_safely)))
                self.stack.enter_context(mock.patch.object(crawl_store, "write_text",
                                                           watching(crawl_store.write_text)))
                return self

            def __exit__(self, *exc):
                return self.stack.__exit__(*exc)

        return written, Watch()

    def test_a_burst_of_saves_is_written_once_as_each_save_written_in_turn(self):
        out, entries = self.site(self.PAGES)
        before, _ = self.site(self.PAGES, "before")
        with crawl_patch.object(crawler, "SUMMARY_DEFER_PAGES", 10 ** 9):      # each save written at once
            crawler._merge_entries(before, [dict(entries[-1])])
            self.saves(before, entries)
        expected = self.files(before)

        crawler._merge_entries(out, [dict(entries[-1])])        # a lone save: written at once
        written, watch = self.watched_writes()
        with watch:
            self.saves(out, entries)
        self.assertEqual(written, [], "the saves of a burst write no summary file")
        self.assertTrue((out / crawler.PENDING).exists())
        # Readers: the files on disk are whole; the crawler's own readers see the waiting saves.
        for name in SUMMARY_FILES:
            json.loads((out / name).read_text(encoding="utf-8"))
        self.assertEqual(crawler.site_list(out), expected["site.json"])
        self.assertEqual(crawler.known_pages(out), [e for e in expected["site.json"] if e.get("folder")])

        with watch:
            crawler.flush_summaries(out)
        self.assertEqual(sorted(written), sorted(SUMMARY_FILES), "one write of each file")
        self.assertEqual(self.files(out), expected)
        self.assertFalse((out / crawler.PENDING).exists())

    def test_a_save_costs_the_same_at_any_number_of_pages(self):
        """A waiting save reads no report, writes no summary and appends one line, at 40 pages as at 160."""

        cost = {}
        for pages in (40, 160):
            self.reset()
            shutil.rmtree(self.tmp / "out", ignore_errors=True)
            out, entries = self.site(pages)
            crawler._merge_entries(out, [dict(entries[0])])
            views, real_view = [], crawler._report_view
            written, watch = self.watched_writes()
            with watch, crawl_patch.object(crawler, "_report_view", lambda p: views.append(p) or real_view(p)):
                for entry in entries[1:11]:
                    crawler._merge_entries(out, [dict(entry, updated_by="same")])
            cost[pages] = (len(views), len(written), len((out / crawler.PENDING).read_text(encoding="utf-8")
                                                          .splitlines()))
        self.assertEqual(cost[40], (0, 0, 10))
        self.assertEqual(cost[160], cost[40])

    def test_a_crash_loses_no_save(self):
        out, entries = self.site(self.PAGES)
        crawler._merge_entries(out, [dict(entries[0])])
        crawler._merge_entries(out, [dict(entries[1], duration_s=123.0, updated_by="before the crash")])
        self.reset()                                    # the process ends without writing them (a crash)
        on_disk = json.loads((out / "site.json").read_text(encoding="utf-8"))
        self.assertNotIn("before the crash", [e.get("updated_by") for e in on_disk])
        # The next process: its first save writes the waiting one too.
        crawler._merge_entries(out, [dict(entries[2], updated_by="after")])
        site = json.loads((out / "site.json").read_text(encoding="utf-8"))
        self.assertEqual([e.get("updated_by") for e in site][-2:], ["before the crash", "after"])
        self.assertFalse((out / crawler.PENDING).exists())

    def test_a_line_cut_off_or_a_page_gone_is_left_out(self):
        out, entries = self.site(self.PAGES)
        store = crawler.CrawlStore(out)
        store.add_pending([dict(entries[0], updated_by="kept"), dict(entries[1], folder="no_such_page")])
        with open(out / crawler.PENDING, "a", encoding="utf-8") as handle:
            handle.write('{"folder": "' + entries[2]["folder"] + '", "url"')     # a crash mid-line
        self.assertEqual([e.get("updated_by") for e in store.pending_entries()], ["kept"])
        crawler.flush_summaries(out)
        site = json.loads((out / "site.json").read_text(encoding="utf-8"))
        self.assertEqual(site[-1].get("updated_by"), "kept")
        self.assertNotIn("no_such_page", [e.get("folder") for e in site])

    def test_every_n_saves_and_the_timer_write_them(self):
        out, entries = self.site(self.PAGES)
        crawler._merge_entries(out, [dict(entries[0])])
        with crawl_patch.object(crawler, "SUMMARY_FLUSH_SAVES", 3):
            for n in range(1, 4):
                crawler._merge_entries(out, [dict(entries[n], updated_by=f"n{n}")])
        self.assertFalse((out / crawler.PENDING).exists(), "the third waiting save writes them")
        self.assertEqual(json.loads((out / "site.json").read_text(encoding="utf-8"))[-1]["updated_by"], "n3")

        with crawl_patch.object(crawler, "SUMMARY_FLUSH_SECONDS", 0.3):
            crawler._merge_entries(out, [dict(entries[5], updated_by="timer")])
            self.assertTrue((out / crawler.PENDING).exists())
            deadline = time.monotonic() + 10
            while (out / crawler.PENDING).exists() and time.monotonic() < deadline:
                time.sleep(0.05)
        self.assertFalse((out / crawler.PENDING).exists(), "the timer writes them")
        self.assertEqual(json.loads((out / "site.json").read_text(encoding="utf-8"))[-1]["updated_by"], "timer")

    def test_a_small_output_is_written_at_each_save(self):
        out, entries = self.site(self.PAGES)
        with crawl_patch.object(crawler, "SUMMARY_DEFER_PAGES", 300):
            for n in range(3):
                crawler._merge_entries(out, [dict(entries[n], updated_by=f"n{n}")])
                self.assertEqual(json.loads((out / "site.json").read_text(encoding="utf-8"))[-1]["updated_by"],
                                 f"n{n}")
        self.assertFalse((out / crawler.PENDING).exists())

    def test_other_writers_write_the_waiting_saves_first(self):
        import page_names
        out, entries = self.site(self.PAGES)
        crawler._merge_entries(out, [dict(entries[0])])
        gone, renamed = entries[1]["folder"], entries[2]["folder"]
        crawler._merge_entries(out, [dict(entries[1], updated_by="waiting")])
        crawler._merge_entries(out, [dict(entries[2], updated_by="waiting")])
        crawler.remove_page(out, gone, history_dir=self.tmp / "history")
        self.assertNotIn(gone, [e.get("folder") for e in json.loads((out / "site.json").read_text(encoding="utf-8"))])
        crawler._merge_entries(out, [dict(entries[2], updated_by="waiting again")])
        label = json.loads((out / renamed / "crawl_report.json").read_text(encoding="utf-8")).get("label")
        page_names.apply_names(out, {"affixes": {}, "pages": [
            {"old": renamed, "folder": "renamed_page", "name": "Renamed page", "label": "t_renamed_page",
             "old_label": label, "crawl_name": renamed}]}, log=lambda *a: None)
        site = json.loads((out / "site.json").read_text(encoding="utf-8"))
        entry = next(e for e in site if e.get("folder") == "renamed_page")
        self.assertEqual(entry.get("updated_by"), "waiting again")
        self.assertNotIn(renamed, [e.get("folder") for e in site])
        crawler.flush_summaries(out)
        self.assertNotIn(gone, [e.get("folder") for e in json.loads((out / "site.json").read_text(encoding="utf-8"))])


if __name__ == "__main__":
    unittest.main()
