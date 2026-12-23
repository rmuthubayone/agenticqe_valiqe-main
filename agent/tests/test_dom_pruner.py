"""
The DOM pruner (dom_pruner.py): a scan cleaned for the locator agent keeps the controls and what a step reads or
checks, and drops hidden elements, empty containers and huge aggregated text; duplicates go, look-alikes at other
places stay; cleaned files are made again only when the scan or the cleaning code changed.

Run (worktree root):
    python -m unittest agent.tests.test_dom_pruner -v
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

import dom_pruner  # noqa: E402


def raw(key, tag, text=None, role=None, attributes=None, css=None, **extra):
    """A recorder element (nested under "element", as scans hold them)."""

    return {"key": key, "element": {"tag": tag, "role": role, "text": text, "attributes": attributes or {},
                                    "cssPath": css or f"#{key}", **extra}}


def kept(elements):
    normalized = [dom_pruner.normalize_element(item) for item in elements]
    retained, removed, _, removal = dom_pruner.prune(normalized)
    return ({e["key"]: e["retention_reason"] for e in retained},
            {e["key"]: dom_pruner.should_keep(e)[1] for e in removed}, removal)


class TestKeepAndDrop(unittest.TestCase):

    def test_controls_are_kept(self):
        retained, _, _ = kept([
            raw("save", "button", "Save"),
            raw("link", "a", "Orders", attributes={"href": "/orders"}),
            raw("email", "input", attributes={"type": "email"}),       # no words at all: still a control
            raw("menu", "div", "Menu", role="button"),
            raw("icon", "span", None, role="link"),
            raw("country", "select"),
            raw("notes", "textarea"),
        ])
        self.assertEqual(retained, {"save": "interactive_tag", "link": "interactive_tag", "email": "interactive_tag",
                                    "menu": "interactive_role", "icon": "interactive_role",
                                    "country": "interactive_tag", "notes": "interactive_tag"})

    def test_what_a_step_reads_or_checks_is_kept(self):
        retained, _, _ = kept([
            raw("title", "h2", "Order summary", role="heading"),
            raw("label", "label", "Email address"),
            raw("status", "div", "Saved", role="status"),
            raw("dialog", "div", "x" * 900, role="dialog"),            # a dialog: kept, whatever its text
            raw("currency", "span", "$"),
            raw("named", "div", None, accessibleName="Order total"),
            raw("hint", "div", None, attributes={"title": "More about delivery"}),
            raw("field", "div", None, attributes={"placeholder": "Search"}),
        ])
        self.assertEqual(retained, {"title": "semantic_tag", "label": "semantic_tag", "status": "semantic_role",
                                    "dialog": "semantic_container", "currency": "visible_text",
                                    "named": "accessible_name", "hint": "title", "field": "placeholder"})

    def test_noise_is_dropped_and_locators_are_no_reason_to_keep(self):
        retained, removed, removal = kept([
            raw("wrapper", "div", None, attributes={"id": "app", "class": "container", "data-test": "root"},
                selectors=[{"selector": "#app", "unique": True}], xpath="/html/body/div"),
            raw("aggregate", "section", "word " * 100),                # text gathered from its children
            raw("art", "svg"),
            raw("ok", "button", "Continue"),
        ])
        self.assertEqual(retained, {"ok": "interactive_tag"})
        self.assertEqual(removed, {"wrapper": "empty_structural_container", "aggregate": "empty_structural_container",
                                   "art": "no_semantic_information"})
        self.assertEqual(sum(removal.values()), 3)

    def test_hidden_attributes_drop_an_element(self):
        retained, removed, _ = kept([
            raw("aria", "button", "Close", attributes={"aria-hidden": "true"}),
            raw("attr", "button", "Open", attributes={"hidden": "hidden"}),
            raw("unknown", "button", "Edit"),                           # no visibility field: visible
        ])
        self.assertEqual(set(retained), {"unknown"})
        self.assertEqual(removed, {"aria": "invisible", "attr": "invisible"})

    def test_visibility_flags_are_read_on_a_recorder_element(self):
        # crawler._visible reads a scan element this way (state identity agrees with the pruner).
        flat = lambda item: {**item, **item["element"]}      # noqa: E731
        self.assertFalse(dom_pruner.is_visible(flat(raw("flag", "button", "Next", visible=False))))
        self.assertFalse(dom_pruner.is_visible(flat(raw("word", "button", "Back", isVisible="hidden"))))
        self.assertFalse(dom_pruner.is_visible(flat(raw("nested", "a", "Help", state={"displayed": "false"}))))
        self.assertTrue(dom_pruner.is_visible(flat(raw("shown", "button", "Pay", visible=True))))

    def test_visibility_flags_drop_an_element_when_a_scan_is_cleaned(self):
        """DEFECT: normalize_element keeps none of the visibility fields (visible, isVisible, displayed, state,
        metadata), so prune / clean_scan never see them and an element the recorder marked hidden is kept
        (dom_pruner.py normalize_element + should_keep). The project's scanner writes only visible elements
        today, so this bites other recorder layouts."""
        retained, removed, _ = kept([
            raw("flag", "button", "Next", visible=False),
            raw("word", "button", "Back", isVisible="hidden"),
            raw("nested", "a", "Help", state={"displayed": "false"}),
            raw("shown", "button", "Pay", visible=True),
        ])
        self.assertEqual(set(retained), {"shown"})
        self.assertEqual(set(removed), {"flag", "word", "nested"})

    def test_text_pass_and_frame_elements_keep_their_marks(self):
        item = dom_pruner.normalize_element(raw("t", "span", "Pending", textPass=True))
        self.assertTrue(item["text_pass"])
        framed = dom_pruner.normalize_element(raw("f", "input", frame="iframe#pay", frameUrl="https://pay.test/",
                                                  selectors=[{"selector": "#card", "unique": True},
                                                             {"selector": "iframe#pay >>> #cvc"}]))
        self.assertEqual([s["selector"] for s in framed["selectors"]],
                         [f"iframe#pay {dom_pruner.FRAME_HOP} #card", f"iframe#pay {dom_pruner.FRAME_HOP} #cvc"])
        self.assertEqual(framed["frame_url"], "https://pay.test/")


class TestDuplicates(unittest.TestCase):

    def test_the_same_element_twice_goes_and_look_alikes_elsewhere_stay(self):
        items = [dom_pruner.normalize_element(e) for e in (
            raw("a", "a", "Help", css="header > a"),
            raw("b", "a", "Help", css="header > a"),                    # the same element again
            raw("c", "a", "Help", css="footer > a"),                    # the same words elsewhere
        )]
        unique, duplicates = dom_pruner.deduplicate(items)
        self.assertEqual([e["key"] for e in unique], ["a", "c"])
        self.assertEqual([e["key"] for e in duplicates], ["b"])


class TestScanLayouts(unittest.TestCase):

    def test_elements_are_found_in_each_recorder_layout(self):
        one, two = raw("a", "button", "A"), raw("b", "button", "B")
        self.assertEqual(dom_pruner.extract_elements([one]), [one])
        self.assertEqual(dom_pruner.extract_elements({"elements": [one, two]}), [one, two])
        self.assertEqual(dom_pruner.extract_elements({"nodes": [two]}), [two])
        self.assertEqual(dom_pruner.extract_elements({"scans": [{"elements": [one]}, {"items": [two]}]}), [one, two])
        self.assertEqual(dom_pruner.extract_elements({"meta": {}}), [])
        self.assertEqual(dom_pruner.extract_elements("not a scan"), [])

    def test_a_scan_without_an_element_list_is_refused_and_an_empty_one_is_not(self):
        with self.assertRaises(ValueError):
            dom_pruner.clean_scan({"meta": {"url": "http://127.0.0.1:9/"}}, "1.scan.json")
        output, details = dom_pruner.clean_scan({"meta": {"url": "http://127.0.0.1:9/"}, "elements": []},
                                                "1.scan.json")
        self.assertEqual(output["elements"], [])
        self.assertTrue(details["empty_scan"])
        self.assertEqual(output["metadata"]["scan_meta"], {"url": "http://127.0.0.1:9/"})

    def test_the_cleaned_file_counts_what_it_kept(self):
        scan = {"meta": {"url": "http://127.0.0.1:9/"}, "elements": [
            raw("a", "button", "Save", css="form > button"), raw("b", "button", "Save", css="form > button"),
            raw("c", "div"), raw("d", "h1", "Orders")]}
        output, _ = dom_pruner.clean_scan(scan, "1.scan.json")
        meta = output["metadata"]
        self.assertEqual((meta["original_element_count"], meta["retained_before_deduplication"],
                          meta["duplicates_removed"], meta["retained_after_deduplication"], meta["removed"]),
                         (4, 3, 1, 2, 1))
        self.assertEqual([e["key"] for e in output["elements"]], ["a", "d"])


class TestCleanedFiles(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pruner_"))
        self.scan = self.tmp / "scans" / "1.scan.json"
        self.scan.parent.mkdir()
        self.scan.write_text(json.dumps({"meta": {}, "elements": [raw("a", "button", "Save")]}), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_cleaned_file_is_made_again_only_when_its_scan_changed(self):
        folder = self.scan.parent
        self.assertEqual(dom_pruner.clean_scans(folder), (1, 0, 0))
        cleaned = json.loads(dom_pruner.cleaned_file(self.scan).read_text(encoding="utf-8"))
        self.assertEqual(cleaned["metadata"]["built_from"], dom_pruner.clean_inputs(self.scan))
        self.assertEqual(dom_pruner.clean_scans(folder), (0, 1, 0), "unchanged: kept")
        self.scan.write_text(json.dumps({"meta": {}, "elements": [raw("b", "a", "Help")]}), encoding="utf-8")
        self.assertEqual(dom_pruner.clean_scans(folder), (1, 0, 0), "the scan changed: cleaned again")
        self.assertEqual(dom_pruner.clean_scans(folder, fingerprint="other code"), (1, 0, 0),
                         "the cleaning code changed: cleaned again")

    def test_a_cut_off_scan_is_left_to_the_build_not_a_crash(self):
        (self.scan.parent / "2.scan.json").write_text('{"meta": {}, "elements": [{"key": "a"', encoding="utf-8")
        self.assertEqual(dom_pruner.clean_scans(self.scan.parent), (1, 0, 1))
        self.assertFalse((self.scan.parent / "2.pruned.json").exists())

    def test_a_crawl_is_cleaned_page_by_page(self):
        crawl = self.tmp / "crawl"
        for page in ("home", "orders"):
            target = crawl / page / "scans" / "1.scan.json"
            target.parent.mkdir(parents=True)
            target.write_text(self.scan.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(dom_pruner.clean_crawl(crawl), (2, 0, 0))
        self.assertTrue((crawl / "orders" / "scans" / "1.pruned.json").exists())


if __name__ == "__main__":
    unittest.main()
