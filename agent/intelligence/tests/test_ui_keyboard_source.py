"""UX-36 source checks: a click is never only on a div, span, row or cell (no keyboard way in), and the
status and message areas of the views are live regions."""

import re
import unittest
from pathlib import Path

VIEWS = Path(__file__).resolve().parents[1] / "ui" / "js" / "views"
TAG = re.compile(r"<(div|span|tr|td|li|p)\b[^<>]*>")


def sources():
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(VIEWS.glob("*.js"))}


class KeyboardSourceTests(unittest.TestCase):
    def test_no_inline_click_on_a_div_or_span_without_a_role_and_tab_stop(self):
        bad = []
        for name, text in sources().items():
            for m in TAG.finditer(text):
                tag = m.group(0)
                if re.search(r"\bonclick\s*=", tag) and not ('role="button"' in tag and "tabindex" in tag):
                    bad.append(f"{name}: {tag[:80]}")
        self.assertEqual(bad, [])

    def test_a_clickable_row_or_cell_holds_a_real_button_for_the_keyboard(self):
        bad = []
        for name, text in sources().items():
            for m in re.finditer(r"<(tr|td)\b[^<>]*\bclass=\"[^\"]*\bclick\b[^\"]*\"[^<>]*>(.{0,300})", text):
                if "<button" not in m.group(2):
                    bad.append(f"{name}: {m.group(0)[:80]}")
        self.assertEqual(bad, [])

    def test_status_and_message_areas_are_live_regions(self):
        bad = []
        for name, text in sources().items():
            for m in re.finditer(r"<(?:span|div)\b[^<>]*\bdata-(?:state|status|msg)(?![\w-])(?:[^<>=]|=\"[^\"]*\")*>", text):
                tag = m.group(0)
                if "role=" not in tag and "aria-live" not in tag:
                    bad.append(f"{name}: {tag[:80]}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
