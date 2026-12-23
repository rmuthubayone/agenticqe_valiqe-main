"""
Pages for gaps (Identify pages): a step in no state the route reaches is
offered, with the crawled states that show its element, to a model that
picks the one it happens on (crawl_scans.select_for_test chooser,
orchestrator.gap_chooser). Code checks first: only states showing the
step are offered, and an answer outside them is no answer.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_gap_pages -v
"""

import json
import os
import sys
import unittest
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_scans  # noqa: E402
import orchestrator  # noqa: E402
from test_discovery import Crawl, element  # noqa: E402


class Pages(Crawl):
    """The Other Item page shows size 9, but nothing on the Sample Item page leads to it."""

    def setUp(self):
        super().setUp()
        self.page("other", "http://x/other", [element("heading", "h1", "Other Item"),
                                               element("size9", "button", "Size 9")])
        self.asked = []

    def chooser(self, pick, by="local", why="the size picker of an item page"):
        def choose(text, where, before, options, tie=False):
            self.asked.append({"text": text, "where": where, "before": before, "options": options, "tie": tie})
            return pick, by, why
        return choose

    def link_from_sample(self, *urls):
        """Links on the Sample Item page the crawl followed (linked pages of its state)."""
        (self.crawl / "sample" / "transitions.json").write_text(json.dumps([
            {"id": n, "from_state": "sample1", "status": "link", "effects": {"url": url}}
            for n, url in enumerate(urls, start=1)]), encoding="utf-8")

    def route(self, chooser=None):
        step_states = []
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(self.items_case(), self.crawl,
                                                                       step_states=step_states, chooser=chooser)
        return route, unmatched, {b["step"]: b for b in bindings}, {s["step"]: s for s in step_states}



class Placing(Pages):
    """A step in no reached state: the chooser's pick among the states showing it."""

    def test_without_a_chooser_the_step_stays_a_gap(self):
        route, unmatched, _, states = self.route()
        self.assertEqual(unmatched, [4], route)
        self.assertEqual(states[4]["unreached"]["page"], "other")

    def test_the_state_a_model_picks_places_the_step_and_the_route_goes_on_from_it(self):
        route, unmatched, bound, states = self.route(self.chooser(0))

        self.assertEqual(unmatched, [], route)
        asked = self.asked[0]
        self.assertEqual((asked["text"], asked["where"]), ("Click on size 9", "sample"))
        self.assertEqual(asked["before"], ["Open the application.", "Verify the \"Our Items\" heading is displayed.",
                                           "Click on Sample Item"])          # GAP_CONTEXT steps
        self.assertEqual([(o["page"], o["shows"]) for o in asked["options"]], [("other", ["Size 9"])])
        self.assertIn("step 4: other state 1 (chosen for a gap by local) - the size picker of an item page", route[-1])
        self.assertEqual(bound[4]["key"], "size9")
        self.assertEqual((states[4]["page"], states[4]["chosen"]["by"]), ("other", "local"))
        self.assertEqual(states[4]["chosen"]["picked"]["page"], "other")

    def test_none_of_them_leaves_the_gap_with_the_answer(self):
        route, unmatched, _, states = self.route(self.chooser(None, "claude", "an unrelated item"))
        self.assertEqual(unmatched, [4], route)
        self.assertIn("no state fits (claude: an unrelated item)", route[-1])
        self.assertEqual(states[4]["chosen"]["options"][0]["page"], "other")

    def test_only_states_showing_the_step_are_offered(self):
        case = self.items_case(size="12")                         # no crawled state shows a size 12
        _, route, unmatched, _, _ = crawl_scans.select_for_test(case, self.crawl, chooser=self.chooser(0))
        self.assertEqual(unmatched, [4], route)
        self.assertEqual(self.asked, [], "nothing to pick from: no model is asked")


class Linked(Pages):
    """Pages the Sample Item page links to, against the Other Item page nothing leads to."""

    def test_a_linked_page_comes_before_a_closer_wording_nothing_leads_to(self):
        self.page("fit", "http://x/fit", [element("size9w", "button", "Size 9 wide")])
        self.link_from_sample("http://x/fit")
        route, unmatched, bound, _ = self.route()
        self.assertEqual(unmatched, [], route)
        self.assertIn("step 4: fit state 1 (linked page)", route[-1])
        self.assertEqual(bound[4]["key"], "size9w")

    def test_linked_pages_tied_at_other_urls_go_to_the_chooser(self):
        self.page("fit", "http://x/fit", [element("size9f", "button", "Size 9")])
        self.page("wide", "http://x/wide", [element("size9w", "button", "Size 9")])
        self.link_from_sample("http://x/fit", "http://x/wide")

        route, unmatched, bound, states = self.route(self.chooser(1, why="the wide fit the test chose"))
        self.assertEqual(unmatched, [], route)
        self.assertTrue(self.asked[0]["tie"])
        self.assertEqual([o["page"] for o in self.asked[0]["options"]], ["fit", "wide"])
        self.assertIn("step 4: wide state 1 (chosen among tied pages by local) - the wide fit the test chose",
                      route[-1])
        self.assertEqual(bound[4]["key"], "size9w")
        self.assertTrue(states[4]["chosen"]["tie"])

    def test_without_a_chooser_or_a_pick_the_codes_first_is_taken(self):
        self.page("fit", "http://x/fit", [element("size9f", "button", "Size 9")])
        self.page("wide", "http://x/wide", [element("size9w", "button", "Size 9")])
        self.link_from_sample("http://x/fit", "http://x/wide")
        for chooser, note in ((None, "(linked page (tied with 1 other: the first taken)"),
                              (self.chooser(None, "claude", ""), "the first taken; claude picked none)")):
            route, unmatched, bound, _ = self.route(chooser)
            self.assertEqual((unmatched, bound[4]["key"]), ([], "size9f"), route)
            self.assertIn(note, route[-1])

    def test_one_url_crawled_twice_is_no_tie(self):
        self.page("fit", "http://x/fit", [element("size9f", "button", "Size 9")])
        self.page("fit-popups", "http://x/fit", [element("size9p", "button", "Size 9")])
        self.link_from_sample("http://x/fit")
        route, unmatched, _, _ = self.route(self.chooser(1))
        self.assertEqual(unmatched, [], route)
        self.assertEqual(self.asked, [], "the same page: no model asked")


class ClickedHere(Pages):
    """
    NEW-112: a click whose words show on the page its link opens only as a heading (the record's own page showing
    its name) is made in the state before, on that link - the route goes on from the page it opens.
    """

    def place(self, step4, size9_tag):
        self.page("fit", "http://x/fit", [element("title", size9_tag, "Size 9"), element("add", "button", "Add to bag")])
        self.link_from_sample("http://x/fit")
        case = self.items_case()
        case["steps"][3] = {"step": 4, "action": step4.split()[0], "description": step4}
        case["steps"].append({"step": 5, "action": "Click", "description": "Click on \"Add to bag\""})
        step_states = []
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(case, self.crawl, step_states=step_states)
        self.assertEqual(unmatched, [], route)
        return {b["step"]: b for b in bindings}, {s["step"]: s for s in step_states}

    def test_the_click_is_placed_where_its_link_is_and_the_next_step_on_the_page_it_opens(self):
        bound, states = self.place("Click on size 9", "h1")
        self.assertEqual(states[4]["page"], "sample", "the state the step before left, where the link is")
        self.assertTrue(states[4]["how"].startswith("current state, a link to fit"), states[4]["how"])
        self.assertTrue(states[4]["element_scan"].endswith(os.path.join("sample", "scans", "1.scan.json")))
        self.assertNotIn(4, bound, "the heading on the page it opens is not the element clicked")
        self.assertEqual((states[5]["page"], bound[5]["key"]), ("fit", "add"))

    def test_a_run_capture_of_the_next_step_is_made_after_the_page_the_click_opens(self):
        # discovery rounds: the capture of a failed step 5 is saved "after" the state the step before left
        # (placed_before) and found again by the route only from there (Graph.captured_for)
        import discovery_rounds
        _, states = self.place("Click on size 9", "h1")
        out = self.tmp / "out"
        out.mkdir()
        route_states = [states[n] for n in sorted(states)]
        (out / discovery_rounds.ROUTE_FILE).write_text(json.dumps({"step_states": route_states}), encoding="utf-8")
        after, _ = discovery_rounds.placed_before(out, "5")
        self.assertEqual(after, {"page": "fit", "state_id": "fit1"})
        capture = self.tmp / "cap"
        capture.mkdir()
        (capture / "scan.json").write_text(json.dumps({"meta": {"url": "http://x/fit?wrap=1"}, "elements": [
            element("title", "h1", "Size 9"), element("wrap", "button", "Gift wrap")]}), encoding="utf-8")
        (capture / "capture.json").write_text(json.dumps({"url": "http://x/fit?wrap=1"}), encoding="utf-8")
        crawl_scans.save_captured(self.crawl, "captured-items-gift", capture,
                                  {"test": "items", "step": "5", "text": "Click on \"Gift wrap\"", "after": after})
        case = self.items_case()
        case["steps"].append({"step": 5, "action": "Click", "description": "Click on \"Gift wrap\""})
        step_states = []
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(case, self.crawl, step_states=step_states)
        self.assertEqual(unmatched, [], route)
        self.assertIn("(captured in a run)", route[-1])
        self.assertEqual(next(b["key"] for b in bindings if b["step"] == 5), "wrap")

    def custom_control_case(self, attributes):
        """NEW-137: the Sample Item page's size 9 is a custom control (a div the scan marks clickable, no link or
        button role) the route's check does not take; the page it opens shows size 9 as a tab."""
        sample = self.crawl / "sample" / "scans" / "1.scan.json"
        scan = json.loads(sample.read_text(encoding="utf-8"))
        custom = element("size9", "div", "Size 9")
        custom["element"]["attributes"] = attributes
        scan["elements"].append(custom)
        sample.write_text(json.dumps(scan), encoding="utf-8")
        fit = [element("tab", "div", "Size 9"), element("add", "button", "Add to bag")]
        fit[0]["element"]["role"] = "tab"
        self.page("fit", "http://x/fit", fit)
        self.link_from_sample("http://x/fit")
        case = self.items_case()
        case["steps"].append({"step": 5, "action": "Click", "description": "Click on \"Add to bag\""})
        step_states = []

        def check(step, scan, key, example=None):
            return key != "size9", "element is not clickable"
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(case, self.crawl, step_states=step_states,
                                                                       checker=check)
        self.assertEqual(unmatched, [], route)
        return {b["step"]: b for b in bindings}, {s["step"]: s for s in step_states}

    def test_a_custom_control_is_clicked_where_it_is_before_the_click(self):
        for attributes in ({"tabindex": "0"}, {"onclick": "go()"}):
            with self.subTest(attributes=attributes):
                self.tearDown()
                self.setUp()
                bound, states = self.custom_control_case(attributes)
                self.assertEqual(states[4]["page"], "sample", "the state the custom control is in")
                self.assertNotIn(4, bound, "the tab on the page it opens is not the element clicked")
                self.assertEqual(states[5]["page"], "fit")
                self.tearDown()
                self.setUp()
                with mock.patch.object(crawl_scans, "_clickable_here", return_value=False):
                    _, before = self.custom_control_case(attributes)
                self.assertEqual(before[4]["page"], "fit", "without the rule: the page it opens")

    def test_find_elements_check_takes_a_custom_control_for_a_click(self):
        # NEW-174: the check the route runs (Find elements' own) takes the custom control, a data step's too.
        import locator_gate
        import locator_steps
        from locator_gate_actions import evaluate_action_evidence
        custom = {"key": "size9", "tag": "div", "role": "", "text": "Size 9", "accessible_name": "Size 9",
                  "attributes": {"tabindex": "0"}, "selectors": [{"selector": "#size9", "kind": "id", "unique": True}]}
        click = locator_steps.build_step_contexts(
            {"steps": [{"step": 1, "action": "Click", "description": "Click on Size 9"}]}, {})[0]
        self.assertTrue(evaluate_action_evidence(click, custom)[0], evaluate_action_evidence(click, custom)[1])
        data = {"action_type": "CLICK", "data_value": "Size 9", "description": "Click on the size"}
        self.assertTrue(locator_gate.evaluate_data_evidence(data, custom)[0])
        plain = {**custom, "attributes": {}}
        self.assertEqual(locator_gate.evaluate_data_evidence(data, plain), (False, "element is not clickable"))

    def test_a_click_here_found_again_keeps_the_page_it_opens(self):
        # NEW-174: the check rejects the element first found; the next placement is a click here on the link to
        # the page showing the step (ClickedHere): kept whole, so the route goes on from the page it opens.
        here = ({"name": "sample"}, {"scan": "sample/1.scan.json", "n": 1})
        opened = {"name": "fit"}
        again = crawl_scans.ClickedHere(here[0], here[1], opened, [{"scan": "fit/1.scan.json"}])
        found = ({"name": "other"}, [{"scan": "other/1.scan.json"}], "linked page", ("other/1.scan.json", "k"))
        graph = mock.Mock(state_of_scan=mock.Mock(return_value=None))
        with mock.patch.object(crawl_scans, "_next_state", return_value=again):
            placed, note = crawl_scans._checked(graph, here, [], {"step": 4}, {"action": "CLICK"}, found,
                                                lambda *args: (False, "element is not clickable"))
        self.assertIs(placed, again)
        self.assertEqual(placed.then[0], opened)
        self.assertIn("rejected k", note)

    def test_plain_text_the_check_rejects_still_looks_elsewhere(self):
        bound, states = self.custom_control_case({})          # no click handler, not in the tab order
        self.assertEqual((states[4]["page"], bound[4]["key"]), ("fit", "tab"))

    def test_a_control_on_the_linked_page_is_still_clicked_there(self):
        bound, states = self.place("Click on size 9", "button")
        self.assertEqual((states[4]["page"], states[4]["how"], bound[4]["key"]), ("fit", "linked page", "title"))

    def test_a_check_still_goes_to_the_page_showing_it(self):
        bound, states = self.place("Verify \"Size 9\" is shown", "h1")
        self.assertEqual((states[4]["page"], states[4]["how"]), ("fit", "linked page"))


class Choosing(unittest.TestCase):
    """orchestrator.gap_chooser: the local model, then Claude; an answer outside the options is no answer."""

    OPTIONS = [{"page": "other", "state": 1, "url": "http://x/other", "shows": ["Size 9"]},
               {"page": "sample", "state": 2, "url": "http://x/sample", "shows": ["Size 9"]}]

    def choose(self, answers):
        mock.patch("builtins.print").start()
        self.addCleanup(mock.patch.stopall)
        with mock.patch.object(orchestrator.model_backend, "generate",
                               side_effect=[{"response": json.dumps(a)} for a in answers]) as generate, \
                mock.patch.object(orchestrator.model_backend, "escalates", return_value=True), \
                mock.patch.object(orchestrator.model_backend, "backend_for",
                                  side_effect=lambda name, escalated=False: "claude" if escalated else "local"), \
                mock.patch.object(orchestrator.model_usage, "record"), \
                mock.patch.object(orchestrator, "usage_logged"):
            picked = orchestrator.gap_chooser("logs", "build-1")("Click on size 9", "sample", ["Click on Sample Item"],
                                                                 self.OPTIONS)
        return picked, generate

    def test_the_local_models_pick(self):
        (pick, by, why), generate = self.choose([{"option": 2, "why": "the item the test opened"}])
        self.assertEqual((pick, by, why), (1, "local", "the item the test opened"))
        prompt = generate.call_args.args[0]
        self.assertIn('2. page sample (state 2, http://x/sample): shows "Size 9"', prompt)
        self.assertEqual(generate.call_args.args[2], orchestrator.GAP_ACTIVITY)

    def test_an_answer_outside_the_options_goes_to_claude(self):
        (pick, by, _), generate = self.choose([{"option": 7}, {"option": 0, "why": "an unrelated item"}])
        self.assertEqual((pick, by), (None, "claude"), "0: none of them")
        self.assertEqual([c.kwargs["escalated"] for c in generate.call_args_list], [False, True])

    def test_the_build_asks_only_when_it_is_on(self):
        self.assertFalse(orchestrator.GAP_PAGES, "off here: a command-line build or a test calls no model")


if __name__ == "__main__":
    unittest.main()
