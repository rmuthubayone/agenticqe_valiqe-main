"""
Tests for element_visibility: the visibility class of a scanned element, guessed
from a scan (guess) or from what the live page measured (classify). The
measurement itself runs in test_crawler_pages (fixtures/pages/visibility.html).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest agent.tests.test_element_visibility -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from element_visibility import (HELPER, HIDDEN, NOT_DISPLAYED, ON_FOCUS, SCREEN_READER,  # noqa: E402
                                SMALL, VISIBLE, classify, guess, most_visible)


def el(tag, role=None, name="", text="", parent="div", **attributes):
    return {"tag": tag, "role": role, "accessibleName": name, "text": text,
            "parent": {"tag": parent}, "attributes": attributes, "href": attributes.get("href")}


class GuessTests(unittest.TestCase):
    def test_a_normal_element_and_one_never_measured(self):
        self.assertEqual(guess(el("button", "button", "Save"), 80, 30), VISIBLE)
        self.assertEqual(guess(el("button", "button", "Save"), None, None), VISIBLE)

    def test_zero_size_is_not_displayed_or_shown_on_focus(self):
        self.assertEqual(guess(el("a", "link", "Best Seller"), 263, 0), NOT_DISPLAYED, "a closed menu's link")
        self.assertEqual(guess(el("a", "link", "Skip to main content", href="#maincontent"), 1265, 0), ON_FOCUS)
        self.assertEqual(guess(el("a", "link", "Top", href="#"), 100, 0), NOT_DISPLAYED, "'#' alone goes nowhere")
        self.assertEqual(guess(el("a", "link", "Kirby Shirt"), 0, 24, {"link"}), NOT_DISPLAYED,
                         "a followed link is real, but not displayed")

    def test_screen_reader_text(self):
        self.assertEqual(guess(el("span", None, "Pagination", "Pagination"), 1, 1), SCREEN_READER)
        self.assertEqual(guess(el("div", "status", "Quantity 1", "Quantity 1", **{"aria-live": "assertive"}), 1, 1),
                         SCREEN_READER)
        self.assertEqual(guess(el("div", None, "Added", "Added", **{"aria-live": "polite"}), 6, 12), SCREEN_READER)

    def test_helpers(self):
        self.assertEqual(guess(el("input", "textbox", "ftr-tmp-input", parent="body"), 8, 6), HELPER)
        self.assertEqual(guess(el("input", "textbox", "trk_field_2"), 8, 6), HELPER, "named like a code token")
        self.assertEqual(guess(el("button", None, ""), 2, 45), HELPER, "no name, no text")

    def test_small_controls_and_text_are_kept(self):
        self.assertEqual(guess(el("button", "tab", "1 of 2"), 96, 6), SMALL, "carousel dot")
        self.assertEqual(guess(el("button", "button", "", ""), 9, 12), SMALL, "icon close button")
        self.assertEqual(guess(el("sup", "superscript", "1", "1"), 6, 12), SMALL)
        self.assertEqual(guess(el("button", None, ""), 2, 45, {"ok"}), SMALL, "the crawler's action on it reached a state")
        self.assertEqual(guess(el("input", "textbox", "ftr-tmp-input", parent="body"), 8, 6, {"ok"}), HELPER,
                         "plainly a helper: typing into it changing something does not make it real")

    def test_hidden_classes(self):
        self.assertEqual(HIDDEN, {HELPER, SCREEN_READER})


class ClassifyTests(unittest.TestCase):
    def facts(self, w=80, h=30, **extra):
        return {"w": w, "h": h, "hidden": False, "transparent": False, "clipped": False, "clipped_out": False,
                "off_page": False, "on_top": True, "in_layout": True, "in_body": False, **extra}

    def test_not_measured(self):
        self.assertIsNone(classify(el("button", "button", "Save"), None))

    def test_measured_classes(self):
        save = el("button", "button", "Save")
        self.assertEqual(classify(save, self.facts()), VISIBLE)
        self.assertEqual(classify(save, self.facts(hidden=True)), NOT_DISPLAYED)
        self.assertEqual(classify(save, self.facts(clipped_out=True)), NOT_DISPLAYED, "inside a closed menu")
        self.assertEqual(classify(el("input", "checkbox", "Cookies"), self.facts(16, 16, transparent=True)),
                         NOT_DISPLAYED, "a native checkbox under a drawn switch")
        self.assertEqual(classify(el("span", None, "Loading", "Loading"), self.facts(1, 1, clipped=True)), SCREEN_READER)
        self.assertEqual(classify(el("span", None, "Price was", "Price was"), self.facts(off_page=True)), SCREEN_READER)
        self.assertEqual(classify(el("a", "link", "Skip", href="#main"), self.facts(off_page=True)), ON_FOCUS)
        self.assertEqual(classify(el("input", "textbox", "x1"), self.facts(8, 6, in_body=True)), HELPER,
                         "straight in <body>, measured")
        self.assertEqual(classify(el("button", "tab", "1 of 2"), self.facts(96, 6)), SMALL)

    def test_most_visible_over_states(self):
        self.assertEqual(most_visible([NOT_DISPLAYED, VISIBLE]), VISIBLE, "a menu link once the menu opened")
        self.assertEqual(most_visible([HELPER, SCREEN_READER]), SCREEN_READER)
        self.assertIsNone(most_visible([None]))


if __name__ == "__main__":
    unittest.main()
