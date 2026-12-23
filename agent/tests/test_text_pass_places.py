"""
NEW-125: the text pass gives every kind of text its place - messages first, a repeated table or list counted once per
column (the crawler's repeated-collection rule) - so one long table cannot crowd out a status banner; a saved page made
with text pass settings that recorded less is refreshed, one made with the same settings is used as it is.

    python -m unittest discover -s agent/tests -p test_text_pass_places.py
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

import crawl_perform  # noqa: E402
import crawl_scans  # noqa: E402
import page_scanner  # noqa: E402
from stages_identify import crawl_fingerprint  # noqa: E402

URL = "http://127.0.0.1:9/day/close"
BANNER = '<div class="alert alert--success"><div class="alert__title">DAY CLOSE SUCCEEDED</div></div>'


def table(rows, columns=7):
    cells = "".join(f"<tr>{''.join(f'<td><span>{r}.{c}0</span></td>' for c in range(columns))}</tr>"
                    for r in range(1, rows + 1))
    return f"<section><table><tbody>{cells}</tbody></table></section>"


def grid(rows, columns=3):
    """A table built of plain divs (no tr / li): only the repeated-collection rule tells its rows."""
    cells = "".join(f"<div class='r'>{''.join(f'<div><span>{r}.{c}5</span></div>' for c in range(columns))}</div>"
                    for r in range(1, rows + 1))
    return f"<div class='grid'>{cells}</div>"


class InThePage(unittest.TestCase):
    """The text pass on loopback pages (set_content: no server, no network)."""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def texts(self, body, config=None):
        page = self.browser.new_page()
        try:
            page.set_content(f"<html><body><main><h1>Close the shift</h1>{body}</main></body></html>")
            page_scanner.inject(page)
            scan = {"meta": {"url": URL}, "elements": [{"key": "heading", "element": {"tag": "h1"}}]}
            scan = crawl_perform.add_text_pass(page, scan, config or {})
        finally:
            page.close()
        return scan, [e["element"].get("text") for e in scan["elements"][1:]]

    def test_a_banner_after_a_long_table_is_kept_at_the_default_limit(self):
        # 13 rows of 7 amounts: 91 texts with a digit, more than text_pass_max (80) - before NEW-125 they filled it.
        scan, texts = self.texts(table(13) + BANNER + "<p>Branch 7 open</p>")
        self.assertIn("DAY CLOSE SUCCEEDED", texts)
        self.assertIn("Branch 7 open", texts)
        self.assertIn("13.60", texts, "the table's rows still fit: counted once per column")
        self.assertEqual(texts[0], "DAY CLOSE SUCCEEDED", "messages first")
        self.assertEqual(scan["meta"]["textPassSettings"],
                         {"version": crawl_perform.TEXT_PASS_VERSION, "max": 80, "maxLength": 80, "described": 240})
        self.assertNotIn("textMessage", json.dumps(scan), "the page script's mark is not written")

    def test_a_table_of_hundreds_of_rows_keeps_the_page_bounded_and_its_other_texts(self):
        scan, texts = self.texts(table(400) + BANNER + "<p>Branch open</p>")
        self.assertIn("DAY CLOSE SUCCEEDED", texts)
        self.assertIn("Branch open", texts)
        self.assertLessEqual(len(texts), 240, "never more than text_pass_described texts")
        self.assertIn("1.00", texts)
        self.assertNotIn("400.00", texts, "the rows beyond the room are left out")

    def test_a_grid_of_plain_divs_is_counted_once_per_column(self):
        scan, texts = self.texts(grid(150) + "<p>Total due</p>", {"text_pass_max": 20, "text_pass_described": 60})
        self.assertIn("Total due", texts, "a plain text after the grid keeps its place")
        self.assertEqual(len(texts), 60)
        self.assertEqual({t.split(".")[1] for t in texts if t[0].isdigit()}, {"05", "15", "25"}, "every column")

    def test_a_text_after_a_div_grid_of_its_own_tag_path_keeps_its_place(self):
        # NEW-144: a summary built of divs like the grid's cells - the page script ranked it after every cell.
        summary = "<div class='summary'><div><div><span>Total due</span></div></div></div>"
        scan, texts = self.texts(grid(150) + summary, {"text_pass_max": 20, "text_pass_described": 60})
        self.assertIn("Total due", texts)
        self.assertLessEqual(len(texts), 60)

    def test_a_page_with_no_table_keeps_all_its_texts(self):
        scan, texts = self.texts("<p>Clerk: Sam</p><p>Stock counted</p><span>4 open items</span>")
        self.assertEqual(sorted(texts), ["4 open items", "Clerk: Sam", "Stock counted"])
        self.assertEqual(scan["meta"]["textPass"], 3)

    def test_several_banners_all_come_first(self):
        banners = ('<div role="status">Saved</div><div class="notice">Day closes at six</div>'
                   '<div aria-live="polite"><span>Queue empty</span></div>')
        scan, texts = self.texts(table(20) + banners, {"text_pass_max": 5, "text_pass_described": 10})
        self.assertEqual(set(texts[:3]), {"Saved", "Day closes at six", "Queue empty"})
        self.assertLessEqual(len(texts), 10)

    def test_a_projects_own_message_word_marks_its_banner(self):
        body = '<p>Item 1</p><p>Item 2</p><div class="hinweis"><b>Tagesabschluss fertig</b></div>'
        _, plain = self.texts(body, {"text_pass_max": 1, "text_pass_described": 1})
        _, worded = self.texts(body, {"text_pass_max": 1, "text_pass_described": 1,
                                      "words": {"message_words": ["hinweis"]}})
        self.assertNotIn("Tagesabschluss fertig", plain)
        self.assertEqual(worded[0], "Tagesabschluss fertig")


def entry(key, css, text, message=False):
    element = {"tag": "span", "role": "", "text": text, "cssPath": css}
    if message:
        element["textMessage"] = True
    return {"key": key, "element": element}


class Choosing(unittest.TestCase):

    def test_the_page_script_describes_a_div_grid_once_per_column_first(self):
        # NEW-144: what the page script found (tag paths, ranks, turns): the grid's rows are no tr / li.
        cells = [{"path": f"main > div.grid > div.r:nth-of-type({r}) > div:nth-of-type({c}) > span", "rank": 1,
                  "turn": (r - 1) * 2 + c - 1, "digit": True} for r in range(1, 41) for c in (1, 2)]
        later = {"path": "main > div.sum > div > div > span", "rank": 1, "turn": 80, "digit": False}
        message = {"path": "main > div.notice > span", "rank": 0, "turn": 0, "digit": False}
        chosen = crawl_perform.chosen_texts(cells + [later, message], {"max": 4, "described": 6})
        self.assertEqual([81, 0, 1, 80], chosen[:4], "the message, both columns' first cells, the later text")
        self.assertEqual(6, len(chosen))

    def test_a_table_counts_once_per_column_and_fills_only_the_room_left(self):
        rows = [entry(f"c{r}{c}", f"#t > tbody > tr:nth-of-type({r}) > td:nth-of-type({c}) > span", f"{r}{c}")
                for r in range(1, 31) for c in (1, 2)]
        others = [entry("note", "#main > p:nth-of-type(1)", "Open"), entry("ok", "#main > div > div", "Done", True)]
        kept = crawl_perform.kept_texts(rows + others, {"max": 4, "described": 10})
        keys = [e["key"] for e in kept]
        self.assertEqual(len(kept), 10)
        self.assertTrue({"note", "ok", "c11", "c12"} <= set(keys), "both columns, the note and the message")

    def test_settings_recorded_less(self):
        def scan(**settings):
            return {"meta": {"textPassSettings": settings}} if settings else {"meta": {}}
        now = scan(version=crawl_perform.TEXT_PASS_VERSION, max=80, maxLength=80, described=240)
        self.assertTrue(crawl_perform.recorded_less(scan(), now), "saved before settings were kept")
        self.assertTrue(crawl_perform.recorded_less(scan(version=1, max=80, maxLength=80, described=240), now))
        self.assertTrue(crawl_perform.recorded_less(scan(version=2, max=40, maxLength=80, described=240), now))
        self.assertFalse(crawl_perform.recorded_less(now, now))
        self.assertFalse(crawl_perform.recorded_less(scan(version=crawl_perform.TEXT_PASS_VERSION, max=200,
                                                          maxLength=80, described=600), now))
        # NEW-144: a page saved by the older rule (a div grid could push a text out) is refreshed.
        self.assertTrue(crawl_perform.recorded_less(scan(version=2, max=200, maxLength=80, described=600), now))
        self.assertFalse(crawl_perform.recorded_less(scan(), scan()), "the fresh scan has no text pass")


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def written(root):
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in Path(root).rglob("*")
            if p.is_file()}


class SavedPages(unittest.TestCase):
    """crawl_scans.save_captured (NEW-114 reuse) compares the scan settings too."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="text_pass_places_"))
        self.root = self.tmp / "app"
        write(self.root / "home" / "crawl_report.json", {"page": "home", "label": "home", "entry_url": URL})
        write(self.root / "home" / "states.json", [])
        write(self.root / "home" / "transitions.json", [])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def capture(self, name, settings, texts):
        folder = self.tmp / name
        elements = [{"key": "close", "element": {"tag": "button", "role": "button", "accessibleName": "Close day",
                                                 "text": "Close day", "attributes": {}, "cssPath": "#close"}}]
        elements += [{"key": f"t{i}", "element": {"tag": "span", "role": "", "text": t, "attributes": {},
                                                  "cssPath": f"#t{i}", "textPass": True, "ignoredInState": True}}
                     for i, t in enumerate(texts)]
        meta = {"url": URL, "title": "Close the shift"}
        if settings:
            meta["textPassSettings"] = settings
        write(folder / "scan.json", {"meta": meta, "elements": elements})
        write(folder / "capture.json", {"url": URL, "keyword": "Get Text", "message": "not found", "at": "2026-01-01"})
        return folder

    def save(self, capture, test="Close test", name="captured-close-test-a"):
        return crawl_scans.save_captured(self.root, name, capture,
                                         {"test": test, "step": "a", "text": "Verify done", "after": None,
                                          "popups_closed": []})

    def saved_texts(self, folder):
        scan = json.loads((folder / "scans" / "1.scan.json").read_text(encoding="utf-8"))
        return [e["element"].get("text") for e in scan["elements"]]

    def settings(self, limit, version=crawl_perform.TEXT_PASS_VERSION):
        return {"version": version, "max": limit, "maxLength": 80, "described": limit * 3}

    def test_a_page_saved_with_an_older_limit_is_refreshed(self):
        first = self.save(self.capture("old", self.settings(10), ["1.00"]))
        fingerprint = crawl_fingerprint(self.root)
        again = self.save(self.capture("new", self.settings(80), ["1.00", "DAY CLOSE SUCCEEDED"]))
        self.assertEqual(again, first, "the same page, refreshed in place")
        self.assertIn("DAY CLOSE SUCCEEDED", self.saved_texts(again))
        self.assertNotEqual(crawl_fingerprint(self.root), fingerprint, "the crawl counts as changed: a rebuild uses it")
        self.assertTrue((again / "scans" / "1.pruned.json").exists())

    def test_a_page_saved_before_settings_were_kept_is_refreshed(self):
        first = self.save(self.capture("old", None, ["1.00"]))
        self.save(self.capture("new", self.settings(80), ["1.00", "DAY CLOSE SUCCEEDED"]))
        self.assertIn("DAY CLOSE SUCCEEDED", self.saved_texts(first))

    def test_a_page_saved_with_the_same_limit_is_used_as_it_is(self):
        first = self.save(self.capture("old", self.settings(80), ["1.00"]))
        fingerprint, before = crawl_fingerprint(self.root), written(self.root)
        self.assertEqual(self.save(self.capture("new", self.settings(80), ["1.00", "2.00"])), first)
        self.assertEqual(written(self.root), before, "nothing written (NEW-114)")
        self.assertEqual(crawl_fingerprint(self.root), fingerprint)

    def test_a_capture_with_a_lower_limit_never_replaces_a_page_that_recorded_more(self):
        first = self.save(self.capture("old", self.settings(200), ["1.00", "DAY CLOSE SUCCEEDED"]))
        before = written(self.root)
        self.save(self.capture("new", self.settings(80), ["1.00"]))
        self.assertEqual(written(self.root), before)

    def test_another_tests_page_of_the_state_is_refreshed_too(self):
        first = self.save(self.capture("old", self.settings(10), ["1.00"]))
        again = self.save(self.capture("new", self.settings(80), ["DAY CLOSE SUCCEEDED"]), test="Other test",
                          name="captured-other-test-b")
        self.assertEqual(again, first)
        self.assertIn("DAY CLOSE SUCCEEDED", self.saved_texts(first))
        report = json.loads((first / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["captured"]["test"], "Close test", "its report and name stay")


if __name__ == "__main__":
    unittest.main()
