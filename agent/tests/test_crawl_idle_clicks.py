"""
Tests of clicks that found nothing new (NEW-101): a click on a control
outside a form that was tried in one state of a page and added no state is
not repeated in the page's other states (a theme switch, a refresh, a column
sort clicked again in every state were a third of a crawl's actions).

    python -m unittest discover -s agent\\tests -p "test_crawl_idle_clicks.py"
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
import crawler  # noqa: E402
from test_crawler_gaps import BrowserCase, GapsHandler  # noqa: E402


def click(selector, name, form=None):
    return {"type": "click", "target": {"element": {"tag": "button", "role": "button", "text": name,
                                                    "cssPath": selector, "form": form}}}


class FromEarlierTransitions(unittest.TestCase):
    """A page continued in a later pass: what its earlier passes' clicks did counts."""

    def crawl(self, transitions, states, **config):
        crawl = crawl_page.PageCrawl(None, {"app": "fixture", "start_url": "http://127.0.0.1:9/", **config},
                                     {"name": "entry"}, Path(tempfile.mkdtemp()) / "fixture" / "entry")
        crawl.transitions, crawl.states = transitions, states
        crawl.by_id = {s["state_id"]: s for s in states}
        return crawl

    def transition(self, number, state, name, status="no_change", to=None):
        return {"id": number, "from_state": state, "to_state": to or state, "status": status,
                "action": {"type": "click", "selector": f"#{name.lower()}", "name": name}, "effects": {}}

    def decide(self, crawl, sid, action):
        return crawl._idle_click(sid, action, crawl_page.describe_action(action, {}))

    def test_a_click_that_found_nothing_is_not_repeated_in_another_state(self):
        states = [{"state_id": "a", "n": 1, "reached_by": None}, {"state_id": "b", "n": 2, "reached_by": 2}]
        crawl = self.crawl([self.transition(1, "a", "Refresh"), self.transition(2, "a", "Notes", "ok", "b")],
                           states)
        self.assertEqual("skip:tried before, nothing new (state 1)", self.decide(crawl, "b", click("#refresh", "Refresh")))
        self.assertIsNone(self.decide(crawl, "a", click("#refresh", "Refresh")))       # its own state: as before
        self.assertIsNone(self.decide(crawl, "b", click("#notes", "Notes")))           # it added a state

    def test_a_click_in_a_form_a_failed_one_and_the_setting(self):
        states = [{"state_id": "a", "n": 1, "reached_by": None}, {"state_id": "b", "n": 2, "reached_by": None}]
        crawl = self.crawl([self.transition(1, "a", "Check"), self.transition(2, "a", "Busy", "failed")], states)
        self.assertIsNone(self.decide(crawl, "b", click("#check", "Check", form="#entry")))
        self.assertIsNone(self.decide(crawl, "b", click("#busy", "Busy")))             # failed: tried again
        crawl = self.crawl([self.transition(1, "a", "Refresh")], states, repeat_idle_clicks=True)
        self.assertIsNone(self.decide(crawl, "b", click("#refresh", "Refresh")))

    def test_a_click_that_led_to_another_known_state_is_tried_again(self):
        # Two questions alike: opening the second shows a state already known - something changed, so it is
        # tried in the other states too (where it opens its own question).
        states = [{"state_id": "a", "n": 1, "reached_by": None}, {"state_id": "b", "n": 2, "reached_by": 1}]
        crawl = self.crawl([self.transition(1, "a", "First", "ok", "b"), self.transition(2, "a", "Second", "ok", "b")],
                           states)
        self.assertIsNone(self.decide(crawl, "b", click("#second", "Second")))

    def test_a_click_that_left_the_page_is_not_judged(self):
        states = [{"state_id": "a", "n": 1, "reached_by": None}, {"state_id": "b", "n": 2, "reached_by": None}]
        left = self.transition(1, "a", "Home", "ok")
        left["effects"] = {"left_page": True}
        crawl = self.crawl([left], states)
        self.assertIsNone(self.decide(crawl, "b", click("#home", "Home")))


class InACrawl(BrowserCase):

    def crawl(self, **extra):
        config = self.config("idle.html", **extra)
        config["limits"].update(max_states_per_page=8, max_actions_per_state=10, sample_repeated=0, max_depth=2)
        crawler.crawl_pages(config, self.tmp / "run", browser=self.browser)
        folder = next(p for p in (self.tmp / "run").rglob("transitions.json"))
        return json.loads(folder.read_text(encoding="utf-8")), [h for h in GapsHandler.hits if h.startswith("/clicked?")]

    def test_the_refresh_is_clicked_once_the_others_in_every_state(self):
        transitions, hits = self.crawl()
        self.assertEqual(1, hits.count("/clicked?refresh"), hits)
        self.assertGreaterEqual(hits.count("/clicked?check"), 2, hits)      # in a form: every state
        self.assertGreaterEqual(hits.count("/clicked?notes"), 2, hits)      # it adds a state: every state
        skipped = [t for t in transitions if str(t.get("reason") or "").startswith("tried before, nothing new")]
        self.assertTrue(skipped and {t["action"]["name"] for t in skipped} == {"Refresh"}, skipped)

    def test_the_setting_repeats_them(self):
        _, hits = self.crawl(repeat_idle_clicks=True)
        self.assertGreaterEqual(hits.count("/clicked?refresh"), 2, hits)


if __name__ == "__main__":
    unittest.main()
