"""
Tests of the state budget's share for value-only variants (NEW-93): states that differ from another state of the
page only in the values typed into the same form, and states at the depth limit, use at most a share of
max_states_per_page (config "value_variants_share", crawl_configs/defaults.json); the page's shallow actions are
tried first, and a form's next step (other fields) is still followed.

    python -m unittest agent.tests.test_crawl_value_variants
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_page  # noqa: E402
import crawl_site  # noqa: E402
import crawl_pages as cp_module  # noqa: E402
import crawler  # noqa: E402
from crawl_frames import state_id  # noqa: E402
from crawl_store import PageFiles, STATES  # noqa: E402
from test_crawler_gaps import BrowserCase, GapsHandler  # noqa: E402

SHALLOW = ("sort-name", "sort-date", "print", "help", "reload", "compact", "wide", "copy", "read", "unread",
           "pin", "unpin")


def field(key, label, value=None, message=None, tag="input"):
    element = {"tag": tag, "role": "textbox", "name": label, "attributes": {"type": "text"},
               "cssPath": f"form > {tag}#{key}", "visible": True, "aria": {}}
    if value is not None:
        element["formValue"] = value
    if message:
        element["aria"] = {"description": message}
    return {"key": key, "element": element}


def scan(*elements):
    return {"meta": {"url": "http://127.0.0.1:9/form"}, "elements": list(elements)}


class FormShape(unittest.TestCase):
    """state_id values=False: the form's shape without what was typed into it."""

    def test_the_values_typed_are_left_out_another_step_and_a_message_are_not(self):
        empty = scan(field("name", "Name"), field("town", "Town"))
        typed = scan(field("name", "Name", "filled"), field("town", "Town"))
        self.assertNotEqual(state_id(empty), state_id(typed))                       # two states, as before
        self.assertEqual(state_id(empty, values=False), state_id(typed, values=False))
        step_two = scan(field("note", "Delivery note", tag="textarea"))
        self.assertNotEqual(state_id(empty, values=False), state_id(step_two, values=False))
        told = scan(field("name", "Name", message="This field is required."), field("town", "Town"))
        self.assertNotEqual(state_id(empty, values=False), state_id(told, values=False))

    def test_a_ticked_box_is_a_value_an_open_menu_is_not(self):
        def box(checked, expanded=None):
            boxed = {"key": "box", "element": {"tag": "input", "role": "checkbox", "name": "Keep me posted",
                                               "attributes": {"type": "checkbox"}, "cssPath": "form > input#box",
                                               "visible": True, "aria": {"checked": checked}}}
            menu = {"key": "menu", "element": {"tag": "button", "role": "button", "name": "More",
                                               "attributes": {}, "cssPath": "nav > button", "visible": True,
                                               "aria": {} if expanded is None else {"expanded": expanded}}}
            return scan(boxed, menu)
        self.assertEqual(state_id(box("false"), values=False), state_id(box("true"), values=False))
        self.assertNotEqual(state_id(box("false", "false"), values=False), state_id(box("false", "true"), values=False))


class TheShare(unittest.TestCase):
    """The share is the config's; without one every state counts as before."""

    def crawl(self, **config):
        return crawl_page.PageCrawl(None, {"app": "fixture", "start_url": "http://127.0.0.1:9/", **config},
                                    {"name": "entry"}, Path(tempfile.mkdtemp()) / "fixture" / "entry")

    def test_the_share_is_read_from_the_config(self):
        crawl = self.crawl(value_variants_share=0.5, limits={"max_states_per_page": 10})
        self.assertEqual((0.5, 5), (crawl.variants_share, crawl._variants_allowed()))
        crawl = self.crawl(value_variants_share=0.25, limits={"max_states_per_page": 12})
        self.assertEqual(3, crawl._variants_allowed())
        self.assertIsNone(self.crawl().variants_share)
        for wrong in (1.5, -0.1, "some"):
            with self.assertRaises(ValueError):
                self.crawl(value_variants_share=wrong)

    def test_the_shipped_defaults_carry_it_and_a_config_s_own_wins(self):
        defaults = json.loads((cp_module.installed_defaults_file()).read_text(encoding="utf-8"))
        self.assertTrue(0 < float(defaults["value_variants_share"]) < 1, defaults.get("value_variants_share"))
        self.assertEqual(defaults["value_variants_share"],
                         crawler.with_defaults({"app": "a"})["value_variants_share"])
        self.assertEqual(0.5, crawler.with_defaults({"app": "a", "value_variants_share": 0.5})["value_variants_share"])
        self.assertNotIn("value_variants_share", crawler.with_defaults({"app": "a", "use_defaults": False}))

    def states(self, crawl, depths, shapes):
        for n, (depth, shape) in enumerate(zip(depths, shapes), start=1):
            state = {"state_id": f"s{n}", "n": n, "depth": depth, "left_page": False, "_shape": shape}
            crawl.states.append(state)
            yield crawl._outside_budget(state) if n > 1 else None

    def test_variants_and_depth_limit_states_count_up_to_the_share(self):
        crawl = self.crawl(value_variants_share=0.25, limits={"max_states_per_page": 8, "max_depth": 2})
        # 1: the page; 2: another step (a shape of its own); 3-5 the same form typed into; 6 at the depth limit.
        beyond = list(self.states(crawl, [0, 1, 1, 1, 1, 2], ["a", "b", "a", "a", "b", "c"]))
        self.assertEqual([None, False, False, False, True, True], beyond)     # 8 * 0.25 = 2 counted
        self.assertEqual(["value variant", "value variant", "value variant", "depth limit"],
                         [s["budget"]["kind"] for s in crawl.states[2:]])
        self.assertEqual(4, crawl._states_counted())                          # 1, 2, 3, 4
        self.assertEqual(2, crawl._coverage()["states_beyond_variants_share"])

    def test_a_variant_left_by_the_share_is_no_open_work_a_depth_limit_one_stays_one(self):
        crawl = self.crawl(value_variants_share=0, limits={"max_states_per_page": 8, "max_depth": 2})
        list(self.states(crawl, [0, 1, 2], ["a", "a", "b"]))
        crawl.explored = {"s1"}
        coverage = crawl._coverage()
        self.assertEqual(([], True, 2), (coverage["states_not_explored"], coverage["complete"],
                                         coverage["states_beyond_variants_share"]))
        # A site run reuses the page (no rerun for the variant); a raised max_depth still continues the other.
        folder = Path(tempfile.mkdtemp())
        PageFiles(folder).write(STATES, json.dumps([{k: v for k, v in s.items() if not k.startswith("_")}
                                                    for s in crawl.states]))
        report = {"coverage": coverage}
        self.assertEqual((0, 1), (crawl_site._open_below_depth(folder, report, 2),
                                  crawl_site._open_below_depth(folder, report, 3)))

    def test_without_the_share_every_state_counts_and_a_later_pass_counts_its_own(self):
        crawl = self.crawl(limits={"max_states_per_page": 8, "max_depth": 2})
        self.assertEqual([None, False, False, False], list(self.states(crawl, [0, 1, 1, 2], ["a", "a", "a", "b"])))
        self.assertEqual(4, crawl._states_counted())
        self.assertNotIn("budget", crawl.states[1])
        # A page continued (_continue_previous): the earlier pass's states count for neither limit.
        crawl = self.crawl(value_variants_share=0.25, limits={"max_states_per_page": 4, "max_depth": 2})
        crawl.states = [{"state_id": "old", "n": 1, "depth": 0, "_shape": "a"}]
        crawl.states_before = 1
        beyond = [crawl._outside_budget(s) for s in [{"state_id": "v", "n": 2, "depth": 1, "_shape": "a"}]
                  if not crawl.states.append(s)]
        self.assertEqual([False], beyond)                                       # 4 * 0.25 = 1 of this pass
        self.assertEqual(1, crawl._states_counted())


class InACrawl(BrowserCase):

    def crawl(self, page, share, **limits):
        config = self.config(page)
        if share is not None:
            config["value_variants_share"] = share
        config["limits"].update(max_states_per_page=12, max_actions_per_state=30, sample_repeated=0, **limits)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        folder = next(p.parent for p in (self.tmp / "run").rglob("states.json"))
        return (json.loads((folder / "states.json").read_text(encoding="utf-8")),
                json.loads((folder / "crawl_report.json").read_text(encoding="utf-8")),
                [h.split("?", 1)[1] for h in GapsHandler.hits if h.startswith("/clicked?")])

    def test_a_form_with_many_values_still_leaves_every_shallow_action_tried(self):
        states, report, hits = self.crawl("edit_view.html", 0.25, max_depth=2)
        self.assertEqual(set(SHALLOW), set(hits) & set(SHALLOW), (hits, report.get("limits_hit")))
        beyond = [s for s in states if (s.get("budget") or {}).get("counted") is False]
        self.assertTrue(beyond and all(s["budget"]["kind"] == "depth limit" for s in beyond), states)
        self.assertEqual(len(beyond), report["coverage"]["states_beyond_variants_share"])

    def test_without_the_share_the_form_uses_up_the_budget(self):
        _, report, hits = self.crawl("edit_view.html", None, max_depth=2)
        self.assertIn("max_states_per_page", report.get("limits_hit"))
        self.assertLess(len(set(hits) & set(SHALLOW)), len(SHALLOW), hits)

    def test_a_form_with_several_steps_is_still_followed_to_its_next_step(self):
        states, report, hits = self.crawl("form_steps.html", 0.25, max_depth=3)
        self.assertIn("step-two", hits, (report.get("limits_hit"), [(s["n"], s.get("budget")) for s in states]))
        kinds = [(s.get("budget") or {}).get("kind") for s in states]
        self.assertIn("value variant", kinds)
        self.assertIn("value_variants_share", report.get("limits_hit"))


if __name__ == "__main__":
    unittest.main()
