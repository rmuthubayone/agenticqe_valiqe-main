"""
NEW-114: a failed run's page already saved locally (any page of the crawl, crawled or captured, any test) is used as
it is: nothing is written and the crawl does not count as changed; a page not saved yet is captured.

    python -m unittest discover -s agent/tests -p test_saved_capture.py
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
from stages_identify import crawl_fingerprint  # noqa: E402

URL = "http://127.0.0.1:9/orders?page=2"


def element(key, tag, text, role=None):
    return {"key": key, "element": {"tag": tag, "role": role, "accessibleName": text, "text": text,
                                    "attributes": {}, "cssPath": f"#{key}"}}


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def written(root):
    """Every file of the crawl with its size and time: what changed on disk."""
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in Path(root).rglob("*")
            if p.is_file()}


class SavedLocally(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="saved_capture_"))
        self.root = self.tmp / "app"
        self.page("orders", [("s1", [element("h", "h1", "Orders", "heading")])])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def page(self, name, states):
        """A crawled page folder: its states [(state_id, elements)], one scan each."""
        folder = self.root / name
        for n, (_, elements) in enumerate(states, 1):
            write(folder / "scans" / f"{n}.scan.json", {"meta": {"url": URL, "title": "Orders"}, "elements": elements})
        write(folder / "states.json", [{"state_id": state, "n": n, "url": URL, "scan": f"scans/{n}.scan.json"}
                                       for n, (state, _) in enumerate(states, 1)])
        write(folder / "transitions.json", [])
        write(folder / "crawl_report.json", {"page": name, "label": name, "entry_url": URL, "finished": True})
        return folder

    def capture(self, *keys):
        folder = self.tmp / ("capture-" + "-".join(keys))
        write(folder / "scan.json", {"meta": {"url": URL, "title": "Orders"},
                                     "elements": [element(k, "button", k.title(), "button") for k in keys]})
        write(folder / "capture.json", {"url": URL, "keyword": "Click", "message": "not found", "at": "2026-01-01"})
        return folder

    def save(self, name, capture, test="Orders test", text="Click Next"):
        return crawl_scans.save_captured(self.root, name, capture, {"test": test, "step": name[-1], "text": text,
                                                                    "after": None, "popups_closed": []})

    def key(self, capture):
        return crawler.state_id(crawl_scans.capture_scan(capture))

    def assertNothingWritten(self, before, fingerprint):
        self.assertEqual(written(self.root), before, "nothing written into the crawl")
        self.assertEqual(crawl_fingerprint(self.root), fingerprint, "the crawl does not count as changed")

    def test_the_steps_own_capture_of_the_same_page_is_kept_as_it_is(self):
        first = self.save("captured-orders-test-a", self.capture("next"))
        fingerprint = crawl_fingerprint(self.root)          # it may write a cache of its own
        before = written(self.root)
        self.assertEqual(self.save("captured-orders-test-a", self.capture("next")), first)
        self.assertNothingWritten(before, fingerprint)

    def test_a_page_the_crawl_holds_already_is_used_as_it_is(self):
        capture = self.capture("next", "back")
        crawled = self.page("orders-list", [("other", [element("x", "button", "X", "button")]),
                                            (self.key(capture), read(capture / "scan.json")["elements"])])
        fingerprint = crawl_fingerprint(self.root)          # it may write a cache of its own
        before = written(self.root)
        self.assertEqual(self.save("captured-orders-test-a", capture), crawled)
        self.assertNothingWritten(before, fingerprint)
        self.assertFalse((self.root / "captured-orders-test-a").exists())
        # The repair looks for the step on that state's own scan, not the page's first one.
        self.assertEqual(crawl_scans.captured_scan(crawled, capture), crawled / "scans" / "2.scan.json")

    def test_another_tests_capture_of_the_page_is_used_as_it_is(self):
        first = self.save("captured-orders-test-a", self.capture("next"))
        self.assertEqual(self.save("captured-help-test-c", self.capture("next"), test="Help test"), first)
        # NEW-134: the step that uses the page is recorded in it, once.
        self.assertEqual([s["name"] for s in read(first / "crawl_report.json")["captured_steps"]],
                         ["captured-help-test-c"])
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.is_dir()), ["captured-orders", "orders"],
                         "no copy of the page written")
        fingerprint = crawl_fingerprint(self.root)          # it may write a cache of its own
        before = written(self.root)
        self.assertEqual(self.save("captured-help-test-c", self.capture("next"), test="Help test"), first)
        self.assertNothingWritten(before, fingerprint)
        self.assertEqual(crawl_scans.captured_scan(first, self.capture("next")),
                         first / "scans" / "1.scan.json")

    def test_a_capture_that_joined_the_page_of_its_name_finds_it_again(self):
        """Review of NEW-324: captures of one page in states nothing a person sees tells apart (same title, address
        and headings) take its name and the clash words, then join the page of that name as one more state - no page
        under a step's key - and the step's next capture of that state is that page, nothing written again."""
        folders = [self.save(f"captured-orders-test-{step}", self.capture(button))
                   for step, button in zip("abcde", ("next", "filter", "export", "share", "print"))]
        names = [f.name for f in folders]
        self.assertEqual(len(set(names)), 4, names)       # its name, a word of its address, the clash words
        self.assertEqual(names[4], names[1], "the fifth joined the page its own word (of its address) named")
        self.assertFalse([n for n in names if any(c.isdigit() for c in n)])
        self.assertFalse((self.root / "captured-orders-test-e").exists(), "no page under the step's key")
        holder = folders[4]
        report = read(holder / "crawl_report.json")
        self.assertEqual([s["name"] for s in report["captured_steps"]], ["captured-orders-test-e"])
        self.assertEqual(crawl_scans.captured_scan(holder, self.capture("print")), holder / "scans" / "2.scan.json",
                         "the step's state is the page's second state")
        fingerprint = crawl_fingerprint(self.root)
        before = written(self.root)
        self.assertEqual(self.save("captured-orders-test-e", self.capture("print")), holder)
        self.assertNothingWritten(before, fingerprint)

    def test_a_page_not_saved_yet_is_captured_and_changes_the_crawl(self):
        fingerprint = crawl_fingerprint(self.root)
        folder = self.save("captured-orders-test-a", self.capture("filter"))
        self.assertEqual(folder.name, "captured-orders")      # named as the crawler names pages (NEW-105)
        self.assertTrue((folder / "scans" / "1.scan.json").exists())
        self.assertNotEqual(crawl_fingerprint(self.root), fingerprint)

    def test_the_steps_capture_of_another_page_replaces_its_own(self):
        first = self.save("captured-orders-test-a", self.capture("next"))
        again = self.save("captured-orders-test-a", self.capture("next", "filter"))
        self.assertEqual(again, first)
        self.assertEqual(read(again / "crawl_report.json")["state_key"], self.key(self.capture("next", "filter")))


class OwnCaptureReplaced(SavedLocally):
    """NEW-134: a step's own capture of a state it no longer reaches does not stay as its copy when another saved
    page holds the state it reaches now."""

    def test_its_own_outdated_capture_goes_when_a_crawled_page_holds_the_new_state(self):
        own = self.save("captured-orders-test-a", self.capture("next"))
        capture = self.capture("next", "back")
        crawled = self.page("orders-list", [(self.key(capture), read(capture / "scan.json")["elements"])])
        self.assertEqual(self.save("captured-orders-test-a", capture), crawled)
        self.assertFalse(own.exists(), "the outdated copy of the step's earlier state is gone")
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.is_dir()), ["orders", "orders-list"])

    def test_its_own_outdated_capture_goes_when_another_tests_page_holds_the_new_state(self):
        other = self.save("captured-help-test-c", self.capture("next", "back"), test="Help test")
        own = self.save("captured-orders-test-a", self.capture("filter"))
        self.assertNotEqual(own, other)
        self.assertEqual(self.save("captured-orders-test-a", self.capture("next", "back")), other)
        self.assertFalse(own.exists())
        self.assertEqual([s["name"] for s in read(other / "crawl_report.json")["captured_steps"]],
                         ["captured-orders-test-a"], "the step is recorded on the page it uses now")

    def test_steps_that_joined_its_outdated_capture_keep_that_page(self):
        own = self.save("captured-orders-test-a", self.capture("filter"))
        self.assertEqual(self.save("captured-orders-test-b", self.capture("filter")), own)
        capture = self.capture("next", "back")
        self.page("orders-list", [(self.key(capture), read(capture / "scan.json")["elements"])])
        self.save("captured-orders-test-a", capture)
        self.assertTrue(own.exists(), "step b's page stays")
        report = read(own / "crawl_report.json")
        self.assertEqual(report["captured"]["name"], "captured-orders-test-b")
        self.assertEqual((report["captured_steps"], report["crawl_name"]), ([], "captured-orders-test-b"))
        # Step b is found on its page again; step a, captured again on the crawled state, no longer claims it.
        self.assertEqual(self.save("captured-orders-test-b", self.capture("filter")), own)


if __name__ == "__main__":
    unittest.main()
