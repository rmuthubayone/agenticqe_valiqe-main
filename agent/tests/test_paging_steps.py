"""
Steps that move through a list (paging_steps.py, locator_agent): "Go to the next page", "Go to page 3", "Load more"
are built from the paging and "Load more" control the crawl recorded for the page - the link or control it saw -
whatever action word the step has; the words are data a project extends.
    python -m unittest agent.tests.test_paging_steps
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent as locator  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import model_builder  # noqa: E402
import paging_steps  # noqa: E402

PAGING = {"param": "page", "current": "1", "pages": ["1", "2", "3"],
          "next": {"kind": "next", "name": "Next", "value": "2", "url": "http://x/list?page=2",
                   "selector": "role=link[name=\"Next\"]"},
          "previous": None,
          "links": [{"kind": "page", "name": "3", "value": "3", "url": "http://x/list?page=3",
                     "selector": "role=link[name=\"3\"]"}]}
MORE = [{"from_state": "s1", "to_state": "s2", "control": "Load more", "selector": "role=button[name=\"Load more\"]",
         "added": 5}]


def make_crawl(folder, paging=PAGING, more=MORE):
    (folder / "scans").mkdir(parents=True)
    (folder / "crawl_report.json").write_text(json.dumps({"paging": paging, "reveal_more": more}), encoding="utf-8")
    return [{"scan": 1, "source": str(folder / "scans" / "1.pruned.json")}]


def run(description, action, sources):
    context = locator.build_step_contexts({"steps": [{"step": 1, "action": action, "description": description}]}, {})[0]
    with unittest.mock.patch("builtins.print"), crawl_patch.object(locator, "page_reference",
                                                                           return_value=None):
        return locator.locate_steps(None, [context], [], sources)[0]


class PagingSteps(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_each_form_is_read_from_the_words(self):
        words = locator.STEP_WORDS
        for description, expected in (("Go to the next page of results", ("next", "")),
                                      ("Go to the previous page", ("previous", "")),
                                      ("Go to page 3", ("page", "3")), ("Click Load more", ("more", "")),
                                      ("Click the Save button", (None, ""))):
            self.assertEqual(paging_steps.paging_request({"action_type": "CLICK", "description": description},
                                                         words), expected, description)
        self.assertEqual(paging_steps.paging_request({"action_type": "VERIFY", "description": "Verify page 3"},
                                                     words), (None, ""), "a check is no move")

    def test_gap46_a_control_recorded_inside_a_frame_keeps_its_frame_path(self):
        paging = {**PAGING, "next": {**PAGING["next"], "frame": "#list"}}
        more = [{**MORE[0], "frame": "#list >>> #inner"}]
        sources = make_crawl(self.folder, paging=paging, more=more)
        for description, frame in (("Go to the next page", "#list"), ("Load more", "#list >>> #inner")):
            element, _, _, _ = paging_steps.paging_binding({"action": "Click", "action_type": "CLICK",
                                                            "description": description}, sources, locator.STEP_WORDS)
            self.assertEqual(element.get("frame"), frame, description)
        plain = make_crawl(self.folder / "plain")
        element, _, _, _ = paging_steps.paging_binding({"action": "Click", "action_type": "CLICK",
                                                        "description": "Go to the next page"}, plain, locator.STEP_WORDS)
        self.assertNotIn("frame", element)

    def test_the_step_is_the_recorded_link_or_control(self):
        sources = make_crawl(self.folder)
        for description, action, selector in (("Go to the next page", "Go To", "Next"), ("Go to page 3", "Go To", "3"),
                                              ("Load more", "Click", "Load more")):
            with self.subTest(description):
                result = run(description, action, sources)
                self.assertEqual(result["status"], "MATCH", result)
                self.assertTrue(result["bound"])
                self.assertEqual(result["action_type"], "CLICK")
                self.assertIn(f'[name="{selector}"]', result["element"]["selectors"][0]["selector"])
                ops, _ = model_builder.keyword_ops("CLICK", [{**result, "status": model_builder.LOCATED}], [], model_builder.Locators(), [])
                self.assertEqual([o["op"] for o in ops], ["click_as_user"])

    def test_no_recorded_paging_leaves_the_step_to_the_search(self):
        sources = make_crawl(self.folder, paging=None, more=[])
        result = run("Go to page 3", "Go To", sources)
        self.assertFalse(result.get("bound"), result)
        self.assertNotIn("the crawl recorded", str(result.get("reason")))


    def test_a_step_naming_another_target_is_no_move(self):
        # GAP-38: 'See more on the ... card' and 'Page 12 of the report' name something else: no recorded control.
        paging = {**PAGING, "links": PAGING["links"] + [{"kind": "page", "name": "12", "value": "12",
                                                          "url": "http://x/list?page=12",
                                                          "selector": "role=link[name=\"12\"]"}]}
        more = [{**MORE[0], "control": "See more", "selector": "role=button[name=\"See more\"]"}]
        sources = make_crawl(self.folder, paging=paging, more=more)
        for description in ("Click See more on the Blue Shirt card", "Click Page 12 of the report",
                            "Click 'See more' on the 'Blue Shirt' card"):
            with self.subTest(description):
                element, note, _, _ = paging_steps.paging_binding(
                    {"action": "Click", "action_type": "CLICK", "description": description}, sources,
                    locator.STEP_WORDS)
                self.assertIsNone(element)
                self.assertIsNone(note)

    def test_the_recorded_control_or_a_list_named_is_a_move(self):
        more = [{**MORE[0], "control": "Show more reviews", "selector": "role=button[name=\"Show more reviews\"]"}]
        sources = make_crawl(self.folder, more=more)
        for description, name in (("Click the Show more reviews button", "Show more reviews"),
                                  ("Go to page 3 of the results", "3"),
                                  ("Click the next page in the pagination bar", "Next")):
            with self.subTest(description):
                element, _, _, warning = paging_steps.paging_binding(
                    {"action": "Click", "action_type": "CLICK", "description": description}, sources,
                    locator.STEP_WORDS)
                self.assertIsNotNone(element)
                self.assertIn(f'[name="{name}"]', element["selectors"][0]["selector"])
                self.assertIsNone(warning)


def make_pages(root, pages):
    """Crawl pages [(paging, more)], one scan each (scan 1, 2 ...): the sources."""

    sources = []
    for number, (paging, more) in enumerate(pages, 1):
        folder = root / f"page{chr(96 + number)}"
        sources += [{**s, "scan": number} for s in make_crawl(folder, paging=paging, more=more)]
    return sources


def link(name, page):
    return {"kind": "next", "name": name, "value": "2", "url": f"http://x/{page}?page=2",
            "selector": f"role=link[name=\"{name}\"]"}


class SeveralLists(unittest.TestCase):
    """GAP-39: with several recorded lists, the step's own page, then the list it names, then scan order."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def bind(self, description, sources, on_scan=None):
        return paging_steps.paging_binding({"action": "Click", "action_type": "CLICK", "description": description},
                                           sources, locator.STEP_WORDS, on_scan=on_scan)

    def test_the_steps_own_page_first(self):
        sources = make_pages(self.folder, [({**PAGING, "next": link("Older", "a")}, []),
                                           ({**PAGING, "next": link("Newer", "b")}, [])])
        element, _, scan, warning = self.bind("Go to the next page", sources, on_scan=2)
        self.assertIn('[name="Newer"]', element["selectors"][0]["selector"])
        self.assertEqual(scan, 2)
        self.assertIsNone(warning)

    def test_then_the_list_the_step_names(self):
        more = [{**MORE[0], "control": "Show more reviews", "selector": "role=button[name=\"Show more reviews\"]"},
                {**MORE[0], "control": "Show more questions",
                 "selector": "role=button[name=\"Show more questions\"]"}]
        sources = make_pages(self.folder, [(None, more)])
        element, _, _, warning = self.bind("Click Show more questions", sources, on_scan=1)
        self.assertIn('[name="Show more questions"]', element["selectors"][0]["selector"])
        self.assertIsNone(warning)

    def test_still_open_is_said_in_the_build_report(self):
        sources = make_pages(self.folder, [({**PAGING, "next": link("Older", "a")}, []),
                                           ({**PAGING, "next": link("Newer", "b")}, [])])
        element, _, scan, warning = self.bind("Go to the next page", sources)
        self.assertIn('[name="Older"]', element["selectors"][0]["selector"])
        self.assertEqual(scan, 1)
        self.assertIn("2 recorded lists", warning)
        self.assertIn("Newer", warning)
        result = run("Go to the next page", "Go To", sources)
        self.assertTrue(result["bound"], result)
        self.assertTrue(any("2 recorded lists" in w for w in result.get("warnings") or ()), result)


if __name__ == "__main__":
    unittest.main()
