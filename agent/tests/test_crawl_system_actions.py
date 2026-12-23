"""
NEW-132: an acting control on a page (a button, a switch, a toggle outside a form) whose words name an action on
the system ("Inject this failure", a "Simulate an outage" switch) is never clicked while exploring: its
crawl_words.json "system_actions" word denies it, as data a project can extend. A control that only changes how
the page shows (the theme, a view, the sort) is still tried. NEW-170: only words that start an action on the system
itself are defaults (an everyday "Run search" or "Send feedback" is tried), and a display phrase clears only the system
word it says itself ("Reset the view"; "Show and run failure" stays denied). NEW-171: the words are always the call's
config's, never this process's lists.

    python -m unittest agent.tests.test_crawl_system_actions
"""

import os
import sys
import unittest

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawler  # noqa: E402
from crawl_guards import system_action  # noqa: E402
from crawl_words import call_words  # noqa: E402
from test_crawler_gaps import BrowserCase, GapsHandler  # noqa: E402

DENIED = ("inject", "simulate", "trigger", "restart", "show-run-failure", "trigger-view")
TRIED = ("dark", "compact", "reset-view", "sort", "send-copy", "run-search", "send-feedback")
PROJECT = {"words": {"system_actions": ["flood"]}}


def control(text, tag="button", role=None, form=None, **attributes):
    return {"tag": tag, "role": role, "text": text, "form": form, "attributes": attributes}


class TheWords(unittest.TestCase):

    def test_each_way_in(self):
        self.assertEqual("inject", system_action(control("Inject this failure"), {}))
        self.assertEqual("simulate", system_action(control("", "div", "switch", **{"aria-label": "Simulate"}), {}))
        self.assertEqual("trigger", system_action(control("", "input", "switch", type="checkbox",
                                                          title="Trigger alerts"), {}))
        self.assertEqual("restart", system_action(control("Restart the workers", "input", type="checkbox"), {}))
        self.assertEqual("fail", system_action(control("Fail over", "input", type="submit", value="Fail over"), {}))
        self.assertEqual("execute", system_action(control("Execute", "li", "menuitem"), {}))

    def test_what_is_still_tried(self):
        for name in ("Dark theme", "Reset the view", "Reset filters", "Sort by name", "Expand all", "Runway map",
                     "Sender", "Run search", "Send feedback", "Run", "Import contacts", "Enable notifications",
                     "Sync now"):
            self.assertIsNone(system_action(control(name), {}), name)
        self.assertIsNone(system_action(control("Inject", "a", "link", href="/inject"), {}))      # a link
        self.assertIsNone(system_action(control("Send me a copy", "input", form="note", type="checkbox"), {}))

    def test_a_display_word_beside_an_acting_word_clears_nothing(self):
        # NEW-170: a display phrase clears only the system word it says itself
        self.assertEqual("failure", system_action(control("Show and run failure"), {}))
        self.assertEqual("trigger", system_action(control("Trigger view"), {}))
        self.assertEqual("inject", system_action(control("Inject this failure"), {}))
        self.assertEqual("purge", system_action(control("Reset the view and purge"), {}))

    def test_a_projects_own_words(self):
        self.assertIsNone(system_action(control("Flood the queue"), {}))
        self.assertEqual("flood", system_action(control("Flood the queue"), PROJECT))
        self.assertEqual("run", system_action(control("Run search"), {"words": {"system_actions": ["run"]}}))
        switch = control("Simulate an outage", "div", "switch")
        self.assertEqual("simulate", system_action(switch, {"words": {"display_toggles": ["outage"]}}))
        self.assertIsNone(system_action(switch, {"words": {"display_toggles": ["simulate an outage"]}}))

    def test_two_calls_in_one_process_see_only_their_own_configs_words(self):
        # NEW-171 / NEW-202: a config's words read before in this process never reach another config's call
        call_words(PROJECT)
        self.assertEqual("flood", system_action(control("Flood the queue"), PROJECT))
        self.assertIsNone(system_action(control("Flood the queue"), {"words": {"system_actions": ["drain"]}}))
        self.assertEqual("drain", system_action(control("Drain the pool"), {"words": {"system_actions": ["drain"]}}))
        self.assertIsNone(system_action(control("Flood the queue"), {}))
        self.assertIsNone(system_action(control("Flood the queue"), None))
        from crawl_guards import is_download
        call_words({"words": {"download_extensions": ["blob"]}})
        self.assertFalse(is_download("/files/a.blob", {}, {}))
        self.assertFalse(is_download("/files/a.blob", {}, {"start_url": "https://shop.example"}))
        self.assertTrue(is_download("/files/a.blob", {}, {"words": {"download_extensions": ["blob"]}}))
        self.assertTrue(is_download("/files/a.pdf", {}, None))


class InTheBrowser(BrowserCase):

    def setUp(self):
        super().setUp()

    def decisions(self, config=None):
        from page_scanner import scan_page

        tab = self.browser.new_page()
        self.addCleanup(tab.close)
        tab.goto(f"{self.base}/gaps/system_actions.html")
        config = {"start_url": self.base, "allowed_domains": ["127.0.0.1"], "deny_actions": ["delete"],
                  **(config or {})}
        scan = crawler.add_dialog_questions(tab, scan_page(tab, build="crawler"), config)
        return {a["target"]["element"]["attributes"].get("id"): d
                for a, d in crawler.candidate_actions(scan, config, tab.url)}

    def test_controls_acting_on_the_system_are_denied(self):
        decisions = self.decisions(PROJECT)
        for key in DENIED + ("flood",):
            self.assertTrue(decisions[key].startswith("skip:denied ("), (key, decisions[key]))
        for key in TRIED:
            self.assertEqual("act", decisions[key], key)

    def test_a_crawl_never_clicks_them(self):
        config = self.config("system_actions.html", **PROJECT)
        config["limits"].update(max_states_per_page=12, max_actions_per_state=16, sample_repeated=0, max_depth=2)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        hits = {hit[len("/clicked?"):] for hit in GapsHandler.hits if hit.startswith("/clicked?")}
        self.assertEqual(set(), hits & set(DENIED + ("flood",)), hits)
        self.assertTrue({"dark", "compact", "sort"} <= hits, hits)


if __name__ == "__main__":
    unittest.main()
