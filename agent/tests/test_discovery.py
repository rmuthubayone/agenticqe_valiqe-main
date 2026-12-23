"""
Discovery runs (orchestrator.py --discover): the page where a run's step
fails is captured (run_capture.py), joins the crawl as a captured page
(crawl_scans.save_captured) and the test is built again from Identify
pages, which places that step there. The capture is checked on a real
Robot run of a local page; the rounds with stand-in builds. A partial
build's test (the steps before one that could not be built) that passes
has the page it ended on captured for the step left out, and the test is
built again from the start. A built test is repaired where it failed
(run_repair.py): the step's element found again on the captured page and
built again from Assign pages, a close step whose popup did not show made
optional, the code written again once; each round has its failure category.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_discovery -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import crawl_scans  # noqa: E402
import crawler  # noqa: E402
import dom_pruner  # noqa: E402
import locator_agent  # noqa: E402
import orchestrator  # noqa: E402
import run_capture  # noqa: E402
import run_repair  # noqa: E402
import scan_merger  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pages"
GAP = "TimeoutError: locator.click: Timeout 10000ms exceeded. Call log: - waiting for locator('#size-9')"
COVERED = ("TimeoutError: locator.click: Timeout 10000ms exceeded. Call log: - <div id=\"promo\">...</div> "
           "intercepts pointer events")


def element(key, tag, label, href=None):
    return {"key": key, "element": {"tag": tag, "accessibleName": label, "href": href, "attributes": {}}}


class Crawl(unittest.TestCase):
    """A crawl: an items listing linking to the Sample Item page, whose sizes are 6 and 7."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.crawl = self.tmp / "crawl"
        mock.patch.dict(os.environ, {crawl_scans.INDEX_SWITCH: "0"}).start()
        self.addCleanup(mock.patch.stopall)
        self.page("items", "http://x/items", [element("heading", "h1", "Our Items"),
                                               element("sample", "a", "Sample Item", "http://x/sample")])
        self.page("sample", "http://x/sample", [element("heading", "h1", "Sample Item"), element("size6", "button", "6"),
                                               element("size7", "button", "7")])

    def tearDown(self):
        self._tmp.cleanup()

    def page(self, name, url, elements):
        folder = self.crawl / name
        (folder / "scans").mkdir(parents=True)
        (folder / "scans" / "1.scan.json").write_text(json.dumps({"meta": {"url": url}, "elements": elements}),
                                                      encoding="utf-8")
        (folder / "states.json").write_text(json.dumps([{"state_id": f"{name}1", "n": 1, "url": url,
                                                         "scan": "scans/1.scan.json", "depth": 0,
                                                         "reached_by": None}]), encoding="utf-8")
        (folder / "transitions.json").write_text("[]", encoding="utf-8")
        (folder / "crawl_report.json").write_text(json.dumps({"label": name, "entry_url": url, "finished": True}),
                                                  encoding="utf-8")

    def capture(self, folder, elements, url="http://x/sample?size=9", message=GAP, covered=None):
        """What run_capture.py leaves where a step failed."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "scan.json").write_text(json.dumps({"meta": {"url": url}, "elements": elements}), encoding="utf-8")
        record = {"url": url, "keyword": "Click Size", "call": 3, "message": message}
        if covered:
            record["covered"] = covered
        (folder / "capture.json").write_text(json.dumps(record), encoding="utf-8")
        return folder

    def items_case(self, size="9"):
        return {"objective": "Buy items on http://x/items", "steps": [
            {"step": 1, "action": "Open", "description": "Open the application."},
            {"step": 2, "action": "Verify", "description": "Verify the \"Our Items\" heading is displayed."},
            {"step": 3, "action": "Click", "description": "Click on Sample Item"},
            {"step": 4, "action": "Click", "description": f"Click on size {size}"}]}

    def route(self, case=None):
        step_states = []
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(case or self.items_case(), self.crawl,
                                                                       step_states=step_states)
        return route, unmatched, {b["step"]: b for b in bindings}, step_states


class CapturedPages(Crawl):

    def test_a_captured_page_places_the_step_it_was_captured_for(self):
        route, unmatched, _, step_states = self.route()
        self.assertEqual(unmatched, [4], route)                    # size 9 was never crawled
        after = next({"page": s["page"], "state_id": s["state_id"]} for s in step_states if s["step"] == 3)

        capture = self.capture(self.tmp / "cap", [element("heading", "h1", "Sample Item"),
                                                   element("size9", "button", "Size 9")])
        folder = crawl_scans.save_captured(self.crawl, "captured-items-4", capture,
                                           {"test": "items", "step": "4", "text": "Click on size 9", "after": after})

        route, unmatched, bound, _ = self.route()
        self.assertEqual(unmatched, [], route)
        self.assertIn("step 4: captured-sample state 1 (captured in a run)", route[-1])
        self.assertEqual(bound[4]["key"], "size9")
        report = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["captured"]["after"], report["captured"]["message"]), (after, GAP))

    def test_a_captured_page_joins_the_crawls_links(self):
        # a site crawl's page list and page summary: the listing links to the Sample Item page
        (self.crawl / "site.json").write_text(json.dumps([
            {"url": "http://x/items", "folder": "items", "status": "crawled"},
            {"url": "http://x/sample", "folder": "sample", "status": "crawled"}]), encoding="utf-8")
        sample = self.crawl / "sample" / "crawl_report.json"         # a typed page, as the site crawl leaves it
        sample.write_text(json.dumps({**json.loads(sample.read_text(encoding="utf-8")), "page_type": "sample",
                                     "page_signature": ["button:6", "button:7"]}), encoding="utf-8")
        crawler.write_page_summary(self.crawl)
        capture = self.capture(self.tmp / "cap", [
            element("heading", "h1", "Sample Item"), element("size9", "button", "Size 9"),
            element("back", "a", "All items", href="/items"), element("out", "a", "Elsewhere", href="http://y/z"),
            element("top", "a", "Top", href="#top")])
        folder = crawl_scans.save_captured(self.crawl, "captured-items-4", capture,
                                           {"test": "items", "step": "4", "text": "Click on size 9",
                                            "after": {"page": "sample", "state_id": "sample1"}})
        report = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["links"], ["http://x/items"], "its own site's links, not an anchor or another site")
        self.assertEqual(report["page_type"], "sample", "it joins the type at its URL path")
        summary = json.loads((self.crawl / crawler.PAGE_SUMMARY_FILE).read_text(encoding="utf-8"))
        mine = summary[folder.name]
        self.assertEqual((mine["links_to"], mine["reached_from"], mine["links"]), (["items"], ["sample"], 1))
        self.assertEqual(mine["captured"], {"test": "items", "step": "4"})
        self.assertEqual(crawl_scans.link_captured_pages(self.crawl), 1, "again (a crawl captured before): the same")
        self.assertEqual(json.loads((self.crawl / crawler.PAGE_SUMMARY_FILE).read_text(encoding="utf-8"))
                         [folder.name], mine)

    def test_a_saved_page_is_named_as_the_crawler_names_pages_never_with_a_step_number(self):
        # NEW-105: "captured-items-4" was the page's name in the build's page list; now its URL path (the crawl's
        # pages have no title), a word of its headings for a clash, its title when it has its own
        after = {"page": "sample", "state_id": "sample1"}
        gift = {"key": "giftHeading", "element": {"tag": "h1", "role": "heading", "accessibleName": "Gift options",
                                                  "attributes": {}}}
        first = crawl_scans.save_captured(self.crawl, crawl_scans.captured_key("items", "4"), self.capture(
            self.tmp / "a", [element("heading", "h1", "Sample Item"), element("size9", "button", "Size 9")]),
            {"test": "items", "step": "4", "text": "Click on size 9", "after": after})
        second = crawl_scans.save_captured(self.crawl, crawl_scans.captured_key("items", "7"), self.capture(
            self.tmp / "b", [gift, element("wrap", "button", "Gift wrap")],
            url="http://x/sample"),
            {"test": "items", "step": "7", "text": "Click on gift wrap", "after": after})
        titled = self.capture(self.tmp / "c", [element("heading", "h1", "Review"), element("pay", "button", "Pay")],
                              url="http://x/checkout/2")
        scan = json.loads((titled / "scan.json").read_text(encoding="utf-8"))
        (titled / "scan.json").write_text(json.dumps({**scan, "meta": {**scan["meta"], "title": "Order Review 2"}}),
                                          encoding="utf-8")
        third = crawl_scans.save_captured(self.crawl, crawl_scans.captured_key("items", "9"), titled,
                                          {"test": "items", "step": "9", "text": "Click on Pay", "after": after})
        self.assertEqual((first.name, second.name, third.name),
                         ("captured-sample", "captured-sample-gift-options", "captured-order-review"))
        report = json.loads((second / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual((report["display_name"], report["crawl_name"], report["label"]),
                         ("Sample Gift options", "captured-items-7", "captured-sample-gift-options"))
        # the same step's page saved again (another state) is found by its key and replaced in place
        again = crawl_scans.save_captured(self.crawl, crawl_scans.captured_key("items", "7"), self.capture(
            self.tmp / "d", [gift, element("card", "button", "Gift card")],
            url="http://x/sample"),
            {"test": "items", "step": "7", "text": "Click on gift wrap", "after": after})
        self.assertEqual(again, second)
        self.assertEqual(sorted(p.name for p in self.crawl.glob("captured-*")),
                         ["captured-order-review", "captured-sample", "captured-sample-gift-options"])
        # and the route finds each again for its step
        route, unmatched, bound, _ = self.route()
        self.assertEqual(unmatched, [], route)
        self.assertIn("step 4: captured-sample state 1 (captured in a run)", route[-1])

    def test_a_capture_is_only_for_its_step_and_the_state_before_it(self):
        capture = self.capture(self.tmp / "cap", [element("size9", "button", "Size 9")])
        crawl_scans.save_captured(self.crawl, "captured-items-4", capture,
                                  {"test": "items", "step": "4", "text": "Click on size 9",
                                   "after": {"page": "items", "state_id": "items1"}})     # not where step 4 comes from
        route, unmatched, _, _ = self.route()
        self.assertEqual(unmatched, [4], route)


class Rounds(Crawl):
    """What a round decides after a run."""

    def setUp(self):
        super().setUp()
        self.out = self.tmp / "out"
        (self.out / "logs").mkdir(parents=True)
        steps = [{"step": s["step"], "label": str(s["step"]), "action": s["action"], "description": s["description"]}
                 for s in self.items_case()["steps"]]
        (self.out / "test_case.expanded.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        (self.out / orchestrator.ROUTE_FILE).write_text(json.dumps({
            "identity": {"name": None},
            "step_states": [{"step": 3, "page": "sample", "state_id": "sample1", "scan": "x"}, {"step": 4, "closest": []}]}),
            encoding="utf-8")
        mock.patch.object(orchestrator, "deny_phrases", return_value=["place order"]).start()
        mock.patch("builtins.print").start()

    def report(self, message=GAP, step=4, result="FAIL", passed=(1, 2, 3)):
        return {"robot": {"result": result, "failure": {"step": step, "label": str(step), "keyword": "Click Size",
                                                        "message": message},
                          "steps": [{"step": n, "status": "PASS"} for n in passed]}}

    def decide(self, report, rounds=(), settings=None):
        return orchestrator.discovery_round(len(rounds) + 1, report, self.out, self.crawl, "items", list(rounds),
                                            self.out / "logs", settings)

    def test_a_gap_is_captured_into_the_crawl_and_built_again_from_identify_pages(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")])
        decision = self.decide(self.report())

        self.assertEqual((decision["kind"], decision["by"], decision["next"]), ("gap", "code", "route"))
        folder = Path(decision["captured"])
        self.assertEqual(folder, self.crawl / "captured-sample")
        captured = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))["captured"]
        self.assertEqual((captured["text"], captured["after"]), ("Click on size 9",
                                                                  {"page": "sample", "state_id": "sample1"}))
        self.assertTrue((self.out / orchestrator.CAPTURE_DIR / "round-1" / "scan.json").exists())

    def test_a_wording_verdict_on_a_page_the_step_inherited_is_a_gap_to_capture(self):
        # "NO_MATCH ... (fix in test case": the build judged step 4 against the page of step 3, the page the run
        # had already left - the page the run is on is captured and the step found again there
        wording = ("Error: No element located. step 4: NO_MATCH - no element passes the evidence check "
                   "(fix in test case: the step names no element on the page)")
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")])
        route = json.loads((self.out / orchestrator.ROUTE_FILE).read_text(encoding="utf-8"))
        write = lambda **own: (route["step_states"][1].clear(), route["step_states"][1].update(step=4, **own),
                               (self.out / orchestrator.ROUTE_FILE).write_text(json.dumps(route), encoding="utf-8"))
        write(page="sample", state_id="sample1", how="chosen for a gap by local")                  # its own page
        self.assertIn("a person's answer is needed", self.decide(self.report(wording))["why"])
        for own in ({"page": "sample", "state_id": "sample1", "how": "current state"}, {"closest": []}):    # none of its own
            write(**own)
            decision = self.decide(self.report(wording))
            self.assertEqual(decision["kind"], "gap", own)
            self.assertTrue(decision["captured"], decision)
        # a verdict that holds on any page stays the test case's: no value
        write(**{"closest": []})
        self.assertIn("a person's answer is needed", self.decide(self.report(
            "No element located. step 4: NO_MATCH - no element passes the evidence check "
            "(fix in test case: the step has no value)"))["why"])

    def test_a_wording_verdict_whose_words_the_page_the_run_stopped_on_shows_is_a_page_not_recorded(self):
        # NEW-104: 'Verify "Size 9" is shown' built with "fix in test case" (its text on no recorded page), on a page
        # of its own: the page the run stopped on shows "Size 9" - a page not recorded yet, captured - not the step's
        check = 'Verify "Size 9" is shown'
        wording = ("Error: No element located. step 4: NO_MATCH - no element passes the evidence check; 'Size 9' is "
                   "on no recorded page (fix in test case: the step names no element on the page)")
        route = json.loads((self.out / orchestrator.ROUTE_FILE).read_text(encoding="utf-8"))
        route["step_states"][1] = {"step": 4, "page": "sample", "state_id": "sample1", "scan": "x",
                                   "how": "chosen for a gap by local"}
        (self.out / orchestrator.ROUTE_FILE).write_text(json.dumps(route), encoding="utf-8")
        (self.out / "step_plan.json").write_text(json.dumps({"steps": [
            {"label": "4", "step": 4, "action_type": "VERIFY", "description": check, "expected_value": "Size 9",
             "status": "NO_MATCH"}]}), encoding="utf-8")
        import discovery_rounds
        repaired = lambda entry, out, label, text, folder, why, *rest: {**entry, "why": why}    # the repair's own tests
        with mock.patch.object(orchestrator, "step_texts", return_value={4: ("Verify", check)}),                 mock.patch.object(discovery_rounds, "repair_round", side_effect=repaired):
            self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "h2", "Size 9")])
            decision = self.decide(self.report(wording))
            self.assertEqual(decision["kind"], "gap", decision)
            self.assertTrue(decision["captured"], decision)
            self.assertIn("page not recorded yet", decision["why"])
            # the page it stopped on does not show it: still a person's answer
            self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size7", "button", "Size 7")])
            self.assertIn("a person's answer is needed", self.decide(self.report(wording))["why"])

    def test_a_check_failing_in_a_step_that_checks_nothing_is_the_tests_code(self):
        # A Select / Click whose generated code checks the element's text before acting:
        # the test's own check, written again - not a defect of the application.
        for action, text in (("Select", 'Select "Cash on delivery"'), ("Click", "Click on size 9")):
            kind, by, why = orchestrator.failure_kind(
                text, action, "Text 'cod' (str) should contain 'Cash on delivery' (str)", self.out / "logs", "b")
            self.assertEqual((kind, by), ("code", "code"), text)
            self.assertIn("checks nothing", why)
        self.assertEqual(orchestrator.failure_kind('Verify "INR" is shown', "Verify", "Text 'USD' (str) should be "
                                                   "'INR' (str)", self.out / "logs", "b")[0], "app")

    def test_a_value_check_on_an_element_showing_only_the_label_is_the_wrong_element(self):
        # NEW-121: the badge "Gift wrap" checked for "Yes" is a wrong element (repaired on the captured page), in
        # both runtimes' wording; an element showing another value is the application's answer, as before.
        check = 'Verify the Gift wrap is "Yes"'
        self.assertTrue(orchestrator.shows_only_the_label(check, "Error: Text 'Gift wrap' does not contain 'Yes'"))
        self.assertTrue(orchestrator.shows_only_the_label(check, "Text 'Gift wrap' (str) should contain 'Yes' (str)"))
        self.assertFalse(orchestrator.shows_only_the_label(check, "Error: Text 'No' does not contain 'Yes'"))
        self.assertFalse(orchestrator.shows_only_the_label(check, "Error: Text 'Gift wrap No' does not contain 'Yes'"))
        self.assertFalse(orchestrator.shows_only_the_label('Verify the status is "Approved"',
                                                           "Error: Status 'Pending' does not contain 'Approved'"))
        with mock.patch.object(orchestrator, "step_texts", return_value={4: ("Verify", check)}):
            decision = self.decide(self.report("Error: Text 'Gift wrap' does not contain 'Yes'"))
        self.assertEqual(decision["kind"], "gap", decision)
        self.assertNotIn("the application or its data", decision["why"])

    def test_a_click_on_a_disabled_control_is_the_pages_state_not_the_test_case(self):
        # NEW-118: the button is there, found by its name, but disabled (an earlier round already made the change):
        # category 3 by code, whichever step failed before - no capture, no repair, never "out of date"
        disabled = ("TimeoutError: locator.click: Timeout 30000ms exceeded. Call log: - waiting for locator('role="
                    "button[name=\"Size 9\"s]') - locator resolved to <button disabled type=\"submit\" class=\"btn\">"
                    "Size 9</button> - attempting click action 2 × wai")
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")])
        later = {"round": 1, "step": 6, "label": "6", "kind": "gap"}
        for rounds in ((), (later,)):
            decision = self.decide(self.report(disabled), rounds)
            self.assertEqual((decision["kind"], decision["by"], decision["next"], decision["category"]),
                             ("state", "code", None, orchestrator.run_repair.DATA), rounds)
            self.assertTrue(decision["why"].startswith("the control is there but disabled - the page is not in the "
                                                       "state the step expects"), decision["why"])
            self.assertNotIn("captured", decision)
            self.assertNotIn("out of date", decision["why"])
        # Playwright's own words for a field that takes no typing, in any runtime
        self.assertEqual(orchestrator.run_repair.message_kind("Error: locator.fill: element is not editable")[0],
                         "state")
        # not disabled: an aria-disabled="false" button that is hidden stays a gap to capture
        self.assertEqual(orchestrator.run_repair.message_kind(
            "locator.click: Timeout - locator resolved to <button aria-disabled=\"false\">Go</button> - element is "
            "not visible")[0], "gap")
        # a check of the control's state is the application's answer, not the data's
        self.assertEqual(orchestrator.failure_kind('Verify the "Size 9" button is enabled', "Verify",
                                                   "Error: element is not enabled", self.out / "logs", "b")[0], "app")

    def test_never_repeat_phrases_get_what_shipped_later_from_the_shipped_defaults(self):
        """NEW-231: the installation's copy of defaults.json lacks a never_repeat_actions entry shipped later (a
        whole setting here): a discovery round still skips it, as the crawler's own reader fills it."""
        import crawl_pages
        import state_home
        with tempfile.TemporaryDirectory() as tmp:
            home, shipped = Path(tmp) / "home", Path(tmp) / "shipped.json"
            home.mkdir()
            (home / "defaults.json").write_text(json.dumps({"screenshot_quality": 50}), encoding="utf-8")
            shipped.write_text(json.dumps({"never_repeat_actions": ["Wire Funds"], "screenshot_quality": 80}),
                               encoding="utf-8")
            with mock.patch.object(state_home, "crawl_configs", return_value=home),                     mock.patch.object(crawl_pages, "SHIPPED_DEFAULTS", shipped):
                self.assertIn("wire funds", orchestrator.never_repeat_phrases(self.out), "filled from the shipped file")
                (home / "defaults.json").write_text(json.dumps({"never_repeat_actions": ["Own Phrase"]}), encoding="utf-8")
                self.assertEqual(orchestrator.never_repeat_phrases(self.out), ["own phrase"], "the copy's own value wins")
                (home / "defaults.json").write_text("{not json", encoding="utf-8")
                self.assertIsInstance(orchestrator.never_repeat_phrases(self.out), list, "an unreadable copy stops nothing")

    def test_what_stops_the_rounds(self):
        stop = lambda report, rounds=(), settings=None: self.decide(report, rounds, settings)
        allowed = orchestrator.BuildSettings(False, False, False)     # --discover-allow-denied
        self.assertEqual(stop({"robot": {"result": "PASS"}})["why"], "passed")
        with mock.patch.object(orchestrator, "step_texts", return_value={4: ("Verify", 'Verify "INR" is shown')}):
            self.assertIn("the application or its data",
                          stop(self.report("Text 'USD' (str) should be 'INR' (str)"))["why"])
        self.assertIn("no capture of the page", stop(self.report())["why"])
        self.assertIn("before step 4 of the round before",
                      stop(self.report(step=3, passed=(1, 2)), [{"label": "4", "step": 4, "kind": "gap"}])["why"])
        with mock.patch.object(orchestrator, "step_texts",
                               return_value={1: ("Click", "Click on Place Order"), 4: ("Click", "Click on size 9")}):
            self.assertIn("'place order' (deny_actions) already ran", stop(self.report())["why"])
            # --discover-allow-denied (the Run form's option unticked): the rounds go on regardless of deny_actions
            with mock.patch.object(orchestrator, "never_repeat_phrases", return_value=[]):
                self.assertNotIn("deny_actions", stop(self.report(), (), allowed)["why"])
            # ... but never past a step that moves money, approves or orders (never_repeat_actions)
            with mock.patch.object(orchestrator, "never_repeat_phrases", return_value=["place order"]):
                self.assertIn("'place order' (never_repeat_actions) already ran", stop(self.report(), (), allowed)["why"])
        self.assertIn("transfer", orchestrator.never_repeat_phrases(self.out), "the shared defaults list them")
        # Only a step that sends or confirms counts against never_repeat_actions (NEW-109): typing an amount into
        # the "Gold opening order" field, ticking or choosing something moves no money; a click, Enter or an
        # accepted confirm box does.
        with mock.patch.object(orchestrator, "never_repeat_phrases", return_value=["order"]):
            for action, text in (("Enter", 'Enter "6000.00" in the "Gold opening order (USD)" field'),
                                 ("Check", 'Check the "Order by cash" checkbox'),
                                 ("Select", 'Select "Order" from the "Type" dropdown')):
                with mock.patch.object(orchestrator, "step_texts",
                                       return_value={1: (action, text), 4: ("Click", "Click on size 9")}):
                    self.assertNotIn("never_repeat_actions", stop(self.report(), (), allowed)["why"], action)
            for action, text in (("Click", 'Click on the "Make order" button'),
                                 ("Press", 'Press Enter in the "Order amount" field'),
                                 ("Accept", "Accept the order confirm box")):
                with mock.patch.object(orchestrator, "step_texts",
                                       return_value={1: (action, text), 4: ("Click", "Click on size 9")}):
                    self.assertIn("'order' (never_repeat_actions) already ran",
                                  stop(self.report(), (), allowed)["why"], action)
            # A click counts only on a button the build located: a "Orders" link or a "Order by cash" radio button
            # chooses or moves, it sends nothing; a click with no recorded element counts, to be safe.
            click = {1: ("Click", 'Click on the "Make order" button'), 4: ("Click", "Click on size 9")}
            plan = lambda element: (self.out / "step_plan.json").write_text(json.dumps(
                {"steps": [{"step": 1, "element": element}]}), encoding="utf-8")
            with mock.patch.object(orchestrator, "step_texts", return_value=click):
                for element, stops in (({"tag": "a", "role": "link"}, False),
                                       ({"tag": "input", "type": "radio"}, False),
                                       ({"tag": "button"}, True),
                                       ({"tag": "input", "attributes": {"type": "submit"}}, True)):
                    plan(element)
                    why = stop(self.report(), (), allowed)["why"]
                    self.assertEqual("never_repeat_actions" in why, stops, element)
            (self.out / "step_plan.json").unlink()
        # NEW-117 (owner, 30 Nov): a passed click on a dialog's confirming button stops the rounds whatever its
        # words, also with "Respect deny actions" unticked - a round run again would make the change twice. Closing or
        # cancelling the dialog, or a button outside a dialog, does not.
        dialog = {"role": "dialog", "label": "Edit details", "heading": "Edit details"}
        with mock.patch.object(orchestrator, "never_repeat_phrases", return_value=[]):
            for text, element, stops in (
                    ('Click on the "Save changes" button in the confirmation dialog',
                     {"tag": "button", "role": "button", "accessible_name": "Save changes", "section": dialog}, True),
                    ('Click on the "Save changes" button in the confirmation dialog',
                     {"tag": "button", "text": "Save changes", "attributes": {"aria-modal": "true"}}, True),
                    ('Click on the "Cancel" button in the confirmation dialog',
                     {"tag": "button", "role": "button", "accessible_name": "Cancel", "section": dialog}, False),
                    ('Click on the "Save changes" button in the changes section',
                     {"tag": "button", "role": "button", "accessible_name": "Save changes"}, False),
                    ('Click on "Edit details" in the confirmation dialog',
                     {"tag": "a", "role": "link", "accessible_name": "Edit details", "section": dialog}, False),
                    # a dialog asking a question confirms, whatever the button says ("Close" in its name included)
                    ('Click on "Save changes"',
                     {"tag": "button", "accessible_name": "Save changes",
                      "section": {"role": "dialog", "heading": "Close the shift of Nov 29?"}}, True),
                    # a dialog that asks nothing: a country picker, a cookie or sign-in dialog
                    ('Click on "Save changes" in the dialog',
                     {"tag": "button", "accessible_name": "Save changes",
                      "section": {"role": "dialog", "heading": "Please select your country:"}}, False),
                    ('Click on "x" in the confirmation dialog',
                     {"tag": "button", "text": "×", "section": dialog}, False)):
                (self.out / "step_plan.json").write_text(json.dumps({"steps": [
                    {"step": 1, "action_type": "CLICK", "description": text, "element": element}]}), encoding="utf-8")
                with mock.patch.object(orchestrator, "step_texts",
                                       return_value={1: ("Click", text), 4: ("Click", "Click on size 9")}):
                    why = stop(self.report(), (), allowed)["why"]
                self.assertEqual("a dialog's confirm button" in why, stops, (text, element))
                if stops:
                    self.assertIn("'Save changes'", why)
            (self.out / "step_plan.json").unlink()
        # A check naming a denied control did not do it: the rounds go on (the gap is captured or not, as always).
        for action, text in (("Verify", 'Verify that the "Place order" button is displayed'),
                             ("Wait", 'Wait for the "Place order" button to appear'),
                             ("Read", 'Read the "Place order" button text')):
            with mock.patch.object(orchestrator, "step_texts",
                                   return_value={1: (action, text), 4: ("Click", "Click on size 9")}):
                self.assertNotIn("deny_actions", stop(self.report())["why"], action)
        for decision in (stop({"error": "plan failed"}), stop(self.report())):
            self.assertIsNone(decision["next"])

    def test_a_safety_stop_keeps_its_page_and_asks_for_no_build(self):
        """NEW-115: the page is saved; nothing was healed or repaired, so no rebuild is asked for."""
        texts = {1: ("Click", "Click on Place Order"), 4: ("Click", "Click on size 9")}
        with mock.patch.object(orchestrator, "step_texts", return_value=texts):
            self.assertNotIn("build", self.decide(self.report()), "no capture: nothing to build with")
            self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")])
            decision = self.decide(self.report())
        self.assertIsNone(decision["next"], "never run again: the step would place another order")
        self.assertNotIn("build", decision)
        self.assertEqual(Path(decision["captured"]), self.crawl / "captured-sample")

    def test_several_elements_matched_keeps_the_element_and_never_picks_another(self):
        folder = self.tmp / "captured"
        kept = {"element": {"key": "size9"}, "key": "size9", "by": "code", "why": "the same element, found alone by #s9"}
        entry = {"round": 1, "message": "Error: strict mode violation: locator('#size') resolved to 2 elements"}
        with mock.patch.object(orchestrator.run_repair, "reselect", return_value=kept),                 mock.patch.object(orchestrator.run_repair, "relocate") as relocate:
            decision = orchestrator.repair_round(entry, self.out, "4", "Click on size 9", folder, "gap",
                                                 self.out / "logs", "b")
        relocate.assert_not_called()
        self.assertEqual((decision["next"], decision["repair"]["repair"]), ("pages", "reselect"))
        # not an ambiguous selector: found again as before
        with mock.patch.object(orchestrator.run_repair, "reselect") as reselect,                 mock.patch.object(orchestrator.run_repair, "relocate", return_value={"element": None, "why": "none"}),                 mock.patch.object(orchestrator.run_repair, "make_optional", return_value=False),                 mock.patch.object(orchestrator.run_repair, "page_lacks_step", return_value=False):
            orchestrator.repair_round({"round": 1, "message": GAP}, self.out, "4", "Click on size 9", folder, "gap",
                                      self.out / "logs", "b")
        reselect.assert_not_called()

    def test_no_progress_lets_claude_check_the_run_once_then_stops(self):
        before = {"round": 1, "label": "4", "step": 4, "kind": "gap"}
        with mock.patch.object(orchestrator.supervisor, "mode", return_value="fix"):
            claude = self.decide(self.report(), [before])
            self.assertEqual((claude["claude"], claude["next"]), (True, "run"))     # the test runs again, no rebuild
            last = self.decide(self.report(), [before, claude])
        self.assertIsNone(last["next"])
        self.assertIn("a person is needed", last["why"])

    def partial(self, at_end=True):
        """A partial build of steps 1-3 that passed (step 4 not built), and the page its run ended on."""
        capture = self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")])
        record = json.loads((capture / "capture.json").read_text(encoding="utf-8"))
        record.update(keyword=None, message="", at_end=at_end)
        (capture / "capture.json").write_text(json.dumps(record), encoding="utf-8")
        return {"error": "abstract steps need a person's decision: 4",
                "partial": {"until_step": 3, "of": 4, "failed_step": 4, "text": "Select size 9",
                            "cause": "Claude asks: size 9 is not on the crawled product page"},
                "robot": {"result": "PASS", "steps": [{"step": n, "status": "PASS"} for n in (1, 2, 3)]}}

    def test_a_passing_partial_test_has_the_page_it_ended_on_captured_for_the_step_left_out(self):
        report = self.partial()
        decision = self.decide(report)

        self.assertEqual((decision["kind"], decision["unbuilt"], decision["next"]), ("unbuilt", 4, "expand"))
        folder = Path(decision["captured"])
        self.assertEqual(folder, self.crawl / "captured-sample")
        captured = json.loads((folder / "crawl_report.json").read_text(encoding="utf-8"))["captured"]
        self.assertEqual((captured["step"], captured["text"], captured["after"]),
                         ("4", "Select size 9", {"page": "sample", "state_id": "sample1"}))
        self.assertIn("size 9 is not on the crawled product page", captured["why"])

        again = self.decide(report, [decision])
        self.assertIsNone(again["next"])
        self.assertIn("step 4 is still not built with its page captured: a person is needed", again["why"])

    def test_a_partial_test_whose_end_was_not_captured_stops(self):
        decision = self.decide(self.partial(at_end=False))
        self.assertIsNone(decision["next"])
        self.assertIn("the page they ended on was not captured", decision["why"])

    def test_a_popup_covering_the_step_is_kept_with_the_control_closing_it(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")],
                     message=COVERED, covered={"popup": "join us", "control": "no thanks",
                                               "controls": ["sign up", "no thanks"]})
        with mock.patch.object(orchestrator.model_backend, "generate") as generate:
            decision = self.decide(self.report(COVERED))

        generate.assert_not_called()
        self.assertEqual((decision["kind"], decision["next"]), ("gap", "route"))
        self.assertEqual(decision["popups_closed"], [{"popup": "join us", "control": "no thanks", "by": "code"}])
        report = json.loads((Path(decision["captured"]) / "crawl_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["popups_closed"], decision["popups_closed"])
        self.assertNotIn("popups_closed", report["captured"])
        # The next build's clicks close it (route stage: popup_controls + captured_popups).
        self.assertEqual(crawl_scans.captured_popups(self.crawl), ["no thanks"])

    def test_a_close_control_no_rule_found_is_picked_by_the_local_model_then_claude(self):
        covered = {"popup": "join us", "control": None, "controls": ["sign up", "maybe later"]}
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")],
                     message=COVERED, covered=covered)
        answers = [{"response": json.dumps({"control": "close"})},            # not one of the popup's controls
                   {"response": json.dumps({"control": "Maybe later"})}]
        with mock.patch.object(orchestrator.model_backend, "generate", side_effect=answers) as generate,                 mock.patch.object(orchestrator.model_backend, "escalates", return_value=True),                 mock.patch.object(orchestrator.model_backend, "backend_for",
                                  side_effect=lambda name, escalated=False: "claude" if escalated else "local"),                 mock.patch.object(orchestrator.model_usage, "record"):
            decision = self.decide(self.report(COVERED))

        self.assertEqual([c.kwargs["escalated"] for c in generate.call_args_list], [False, True])
        self.assertEqual(decision["popups_closed"], [{"popup": "join us", "control": "maybe later", "by": "claude"}])
        self.assertIn("'maybe later' closes the popup covering it (claude)", decision["why"])

    def test_a_popup_nothing_closes_is_still_captured(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [element("size9", "button", "Size 9")],
                     message=COVERED, covered={"popup": None, "control": None, "controls": [],
                                               "error": "no popup in front"})
        decision = self.decide(self.report(COVERED))
        self.assertEqual((decision["next"], decision["popups_closed"]), ("route", []))
        self.assertIn("nothing found to close the popup covering it: no popup in front", decision["why"])
        self.assertEqual(crawl_scans.captured_popups(self.crawl), [])

    def test_a_message_no_rule_knows_goes_to_the_local_model_first(self):
        answers = [{"response": json.dumps({"kind": "flaky", "why": "the network dropped"})}]
        with mock.patch.object(orchestrator.model_backend, "generate", side_effect=answers) as generate, \
                mock.patch.object(orchestrator.model_usage, "record"):
            decision = self.decide(self.report("the page went blank at http://x/sample"))
        self.assertEqual((decision["kind"], decision["next"]), ("flaky", "run"))
        self.assertFalse(generate.call_args.kwargs["escalated"], "the local model first")
        self.assertEqual(decision["category"], run_repair.OTHER)

    def test_an_application_that_did_not_answer_is_flaky_by_code(self):
        # NEW-124: a refused or reset connection is a rule's (run_repair.FAILURE_KINDS "flaky"): no model is asked.
        with mock.patch.object(orchestrator.model_backend, "generate") as generate:
            decision = self.decide(self.report("page.goto: net::ERR_CONNECTION_RESET at http://x/sample"))
        self.assertEqual((decision["kind"], decision["by"], decision["next"]), ("flaky", "code", "run"))
        generate.assert_not_called()


def selected(key, label, tag="button"):
    """A scan's element with the selector the scan code records."""
    return {**element(key, tag, label), "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}


class RepairRounds(Rounds):
    """A built test whose step 4 clicked size 7 for "Click on size 9": repaired where it failed."""

    def setUp(self):
        super().setUp()
        pruned = self.tmp / "pages" / "sample" / "1.pruned.json"
        pruned.parent.mkdir(parents=True)
        cleaned, _ = dom_pruner.clean_scan({"meta": {"url": "http://x/sample"}, "elements": [
            selected("heading", "Sample Item", "h1"), selected("size6", "6"), selected("size7", "7")]}, pruned)
        pruned.write_text(json.dumps(cleaned), encoding="utf-8")
        merged = scan_merger.merge_files([pruned])
        (self.out / "merged_elements.json").write_text(json.dumps(merged), encoding="utf-8")
        steps = locator_agent.build_step_contexts(self.items_case(), {})
        size7 = next(e for e in merged["elements"] if e["key"] == "size7")
        for entry in steps:
            entry.update(label=str(entry["step"]), status="MATCH", selected_key="size7", element=size7, scan=1)
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")

    def test_a_gap_whose_element_the_captured_page_shows_is_repaired_from_assign_pages(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run",
                     [selected("heading", "Sample Item", "h1"), selected("size9", "Size 9")])
        decision = self.decide(self.report())

        self.assertEqual((decision["next"], decision["category"]), ("pages", run_repair.LOCATOR))
        self.assertEqual((decision["repair"]["repair"], decision["repair"]["key"]), ("relocate", "size9"))
        self.assertIn("built again from Assign pages", decision["why"])
        self.assertTrue(Path(decision["captured"]).is_dir(), "the capture still joins the crawl")
        plan = json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["steps"][3]["selected_key"], "size9")
        self.assertEqual([r["repair"] for r in run_repair.repairs(self.out)], ["relocate"])

    def test_a_partial_tests_failed_step_is_captured_and_built_again(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run",
                     [selected("heading", "Sample Item", "h1"), selected("size9", "Size 9")])
        report = {**self.report(), "error": "abstract steps need a person's decision: 5",
                  "partial": {"until_step": 4, "of": 5, "failed_step": 5}}
        decision = self.decide(report)
        self.assertEqual((decision["kind"], decision["next"], decision["category"]), ("gap", "route", run_repair.LOCATOR))
        self.assertTrue(Path(decision["captured"]).is_dir())
        self.assertIn("a partial test is built again from the start", decision["why"])

    def test_a_step_built_without_an_element_for_the_test_cases_reason_stops(self):
        decision = self.decide(self.report("No element located. step 4: NO_MATCH - no element passes the evidence "
                                           "check (fix in test case: the step has no value)"))
        self.assertEqual((decision["next"], decision["category"]), (None, run_repair.STEP))
        self.assertIn("the step as written", decision["why"])

    def test_a_gap_the_captured_page_cannot_repair_is_built_again_from_identify_pages(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [selected("heading", "Sample Item", "h1")])
        with mock.patch.object(run_repair, "locator_clients", return_value=[]),                 mock.patch.object(run_repair, "page_lacks_step", return_value=False):
            decision = self.decide(self.report())
        self.assertEqual(decision["next"], "route")
        self.assertIn("not repaired there", decision["why"])

    def test_a_step_whose_words_are_on_no_element_stops_without_a_rebuild(self):
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [selected("heading", "Sample Item", "h1")])
        with mock.patch.object(run_repair, "locator_clients", return_value=[]):
            decision = self.decide(self.report())
        self.assertIsNone(decision["next"])
        self.assertEqual(decision["kind"], "step")
        self.assertIn("the page doesn't show this step", decision["why"])

    def test_an_error_on_the_captured_page_stops_the_rounds(self):
        # A step before the failing one was refused (a sign-in): no repair of the failing step gets past it.
        alert = {"key": "signInFailed", "element": {
            "tag": "div", "role": "alert", "accessibleName": "Sign-in failed The username or password is incorrect.",
            "text": "Sign-in failed The username or password is incorrect.",
            "attributes": {"class": "alert alert--error", "role": "alert"}},
            "selectors": [{"selector": "#signInFailed", "kind": "id", "unique": True}]}
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [selected("heading", "Sign in", "h1"), alert])
        decision = self.decide(self.report())
        self.assertIsNone(decision["next"])
        self.assertEqual((decision["kind"], decision["category"]), ("app", run_repair.APP))
        self.assertIn("the page shows an error: 'Sign-in failed The username or password is incorrect.'",
                      decision["why"])
        self.assertTrue(Path(decision["captured"]).is_dir(), "the page is still saved into the crawl")

    def test_a_close_step_whose_popup_did_not_show_runs_only_when_shown(self):
        case = self.items_case()
        case["steps"][3] = {"step": 4, "action": "Close", "description": "Close the popup"}
        steps = locator_agent.build_step_contexts(case, {})
        for entry in steps:
            entry.update(label=str(entry["step"]), status="MATCH", selected_key="size7")
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        self.capture(self.out / orchestrator.CAPTURE_DIR / "run", [selected("heading", "Sample Item", "h1")])
        with mock.patch.object(orchestrator, "step_texts", return_value={4: ("Close", "Close the popup")}), \
                mock.patch.object(run_repair, "locator_clients", return_value=[]):
            decision = self.decide(self.report())

        self.assertEqual((decision["next"], decision["repair"]["repair"]), ("generate", "optional"))
        plan = json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))
        self.assertTrue(plan["steps"][3]["optional"])

    def test_the_codes_failure_is_written_again_once(self):
        missing = "No keyword with name 'Sample.Click Size' found."
        first = self.decide(self.report(missing))
        self.assertEqual((first["kind"], first["next"], first["category"]), ("code", "generate", run_repair.CODE))
        again = self.decide(self.report(missing), [first])
        self.assertIsNone(again["next"])
        self.assertIn("a developer is needed", again["why"])

        stopped = self.decide({"error": "items.robot would not run: 1 error(s) in it or its pages"})
        self.assertEqual((stopped["next"], stopped["category"]), ("generate", run_repair.CODE))

    def test_the_application_and_the_data_stop_with_their_category(self):
        with mock.patch.object(orchestrator, "step_texts", return_value={4: ("Verify", 'Verify "INR" is shown')}):
            app = self.decide(self.report("Text 'USD' (str) should be 'INR' (str)"))
        self.assertEqual((app["next"], app["category_name"]), (None, "application bug"))
        answers = [{"response": json.dumps({"kind": "data", "why": "the card number was refused"})}]
        with mock.patch.object(orchestrator.model_backend, "generate", side_effect=answers), \
                mock.patch.object(orchestrator.model_usage, "record"):
            data = self.decide(self.report("Card number is invalid"))
        self.assertEqual((data["next"], data["category"]), (None, run_repair.DATA))
        self.assertIn("a person's answer", data["why"])


class Loop(Crawl):
    """run_with_discovery: builds again from the stage a round names, until a round stops."""

    def test_the_report_times_the_whole_job_and_each_round(self):
        out = self.tmp / "out"
        out.mkdir()
        reports = iter([{"robot": {"result": "FAIL"}, "seconds": 40.0}, {"robot": {"result": "PASS"}, "seconds": 60.0}])
        decisions = iter([{"round": 1, "next": "run", "why": "again"}, {"round": 2, "next": None, "why": "passed"}])
        args = SimpleNamespace(discover=3, start_at="run", run="live")
        with mock.patch.object(orchestrator, "run_test", side_effect=lambda *a: next(reports)), \
                mock.patch.object(orchestrator, "discovery_round", side_effect=lambda *a: next(decisions)), \
                mock.patch.object(orchestrator.time, "time", side_effect=[1000.0, 1130.0]), \
                mock.patch("builtins.print"):
            report = orchestrator.run_with_discovery(self.tmp / "items.json", out, lambda f: ([], self.crawl), args)
        self.assertEqual(report["seconds"], 130.0)        # the job, not the last round's 60 s
        self.assertEqual([r["seconds"] for r in report["discovery"]["rounds"]], [40.0, 60.0])

    def test_rounds_build_again_until_one_stops(self):
        out = self.tmp / "out"
        out.mkdir()
        runs = []

        def run_test(test_case_file, out_dir, source, args):
            runs.append((args.start_at, args.discovering))
            return {"robot": {"result": "PASS" if len(runs) == 3 else "FAIL"}}

        decisions = iter([{"round": 1, "next": "route", "why": "captured"},
                          {"round": 2, "next": "route", "claude": True, "why": "Claude checks"},
                          {"round": 3, "next": None, "why": "passed"}])
        args = SimpleNamespace(discover=5, start_at="expand", run="live")
        with mock.patch.object(orchestrator, "run_test", side_effect=run_test), \
                mock.patch.object(orchestrator, "discovery_round", side_effect=lambda *a: next(decisions)), \
                mock.patch("builtins.print"):
            report = orchestrator.run_with_discovery(self.tmp / "items.json", out, lambda f: ([], self.crawl), args)

        self.assertEqual(runs, [("expand", True), ("route", True), ("route", False)],
                         "Claude's run check only in the round that asks for it")
        self.assertEqual(report["discovery"]["stopped"], "passed")
        self.assertEqual(json.loads((out / "run_report.json").read_text(encoding="utf-8"))["discovery"]["stopped"],
                         "passed")

    def test_a_stop_with_a_page_to_build_with_builds_up_to_publish_and_keeps_the_run(self):
        out = self.tmp / "out"
        out.mkdir()
        calls = []

        def run_test(test_case_file, out_dir, source, args):
            calls.append((args.start_at, getattr(args, "stop_after", None), args.discover))
            return {"run_result": {"result": "FAIL", "failure": {"step": 4}}} if len(calls) == 1 else {"built": True}

        decision = {"round": 1, "next": None, "build": "route", "why": "a step that does 'place order' already ran"}
        with mock.patch.object(orchestrator, "run_test", side_effect=run_test),                 mock.patch.object(orchestrator, "discovery_round", return_value=decision),                 mock.patch("builtins.print"):
            report = orchestrator.run_with_discovery(self.tmp / "items.json", out, lambda f: ([], self.crawl),
                                                     SimpleNamespace(discover=5, start_at="expand", run="live"))
        self.assertEqual(calls, [("expand", None, 5), ("route", "publish", 0)], "built once more, never run")
        self.assertTrue(report["built"])
        self.assertEqual(report["run_result"]["result"], "FAIL", "the job's result is still the run that was made")
        self.assertIn("up to publish, not run", report["discovery"]["stopped"])

    def stopped_job(self, first_run):
        """A job whose first round stops (a step that must not run twice, its page saved): the builds it made."""
        out = self.tmp / "out"
        out.mkdir(exist_ok=True)
        calls = []

        def run_test(test_case_file, out_dir, source, args):
            calls.append((args.start_at, getattr(args, "stop_after", None), args.discover))
            return first_run if len(calls) == 1 else {"built": True}

        decision = {"round": 1, "next": None, "captured": str(self.crawl / "captured-sample"),
                    "why": "a step that does 'place order' already ran"}
        with mock.patch.object(orchestrator, "run_test", side_effect=run_test),                 mock.patch.object(orchestrator, "heals_written", side_effect=lambda *a: a[-1]),                 mock.patch.object(orchestrator, "discovery_round", return_value=decision),                 mock.patch("builtins.print"):
            report = orchestrator.run_with_discovery(self.tmp / "items.json", out, lambda f: ([], self.crawl),
                                                     SimpleNamespace(discover=5, start_at="expand", run="live"))
        return calls, report

    def test_a_failed_run_with_no_heal_and_no_repair_changes_no_code(self):
        """NEW-115: no rebuild, no publish, so no Claude check of one: the page is saved, the code stays."""
        calls, report = self.stopped_job({"run_result": {"result": "FAIL", "failure": {"step": 4}}})
        self.assertEqual(calls, [("expand", None, 5)], "the run only: nothing built again")
        self.assertNotIn("built", report)
        self.assertIn("the test's code is not changed", report["discovery"]["stopped"])

    def test_a_failed_run_with_a_heal_publishes_only_the_healed_steps(self):
        """NEW-115: the heals written back are built from Assign pages (the passed steps keep theirs, NEW-111)."""
        run = {"run_result": {"result": "FAIL", "failure": {"step": 4}},
               "heals": {"heals": [{"label": "2"}], "applied": [{"label": "2", "status": "applied"}]}}
        calls, report = self.stopped_job(run)
        self.assertEqual(calls, [("expand", None, 5), ("pages", "publish", 0)], "built once more, never run")
        self.assertEqual(report["run_result"]["result"], "FAIL", "the job's result is still the run that was made")
        self.assertIn("healed steps up to publish, not run", report["discovery"]["stopped"])
        # A heal waiting for a person's review is no fix in the build: nothing is built.
        run["heals"]["applied"] = []
        self.assertEqual(self.stopped_job(run)[0], [("expand", None, 5)])

    def test_a_run_after_a_partial_build_knows_the_step_it_left_out(self):
        out = self.tmp / "out"
        out.mkdir()
        (out / "run_report.json").write_text(json.dumps({
            "error": "abstract steps need a person's decision: 4",
            "failure": {"steps": [{"step": 4, "text": "Select size 9", "cause": "Claude asks: which size?"}]},
            "partial": {"until_step": 3, "of": 4, "failed_step": 4}}), encoding="utf-8")
        seen = []

        def decide(number, report, *rest):
            seen.append(report.get("partial"))
            return {"round": number, "next": None, "why": "stop"}

        with mock.patch.object(orchestrator, "run_test", return_value={"robot": {"result": "PASS"}}), \
                mock.patch.object(orchestrator, "discovery_round", side_effect=decide), \
                mock.patch("builtins.print"):
            orchestrator.run_with_discovery(self.tmp / "items.json", out, lambda f: ([], self.crawl),
                                            SimpleNamespace(discover=2, start_at="run", run="live"))
        self.assertEqual((seen[0]["failed_step"], seen[0]["text"], seen[0]["cause"]),
                         (4, "Select size 9", "Claude asks: which size?"))

    def test_no_rounds_without_discover(self):
        with mock.patch.object(orchestrator, "run_test", return_value={"x": 1}) as run_test:
            report = orchestrator.run_with_discovery(self.tmp / "t.json", self.tmp, None, SimpleNamespace(discover=0))
        self.assertEqual(report, {"x": 1})
        run_test.assert_called_once()


class LiveCapture(unittest.TestCase):
    """run_capture.py in a real Robot run: the page where the step failed, scanned, with its screenshot."""

    def test_the_page_where_a_step_fails_is_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            suite = tmp / "capture.robot"
            suite.write_text(
                "*** Settings ***\nLibrary    Browser\nTest Teardown    Close Browser\n\n"
                "*** Test Cases ***\nA Step That Fails\n"
                "    New Browser    chromium    headless=True\n"
                f"    New Page    {(FIXTURES / 'setup.html').as_uri()}\n"
                "    Set Browser Timeout    2s\n"
                "    Click    id=no-such-button\n"
                "    Log    never reached\n", encoding="utf-8")
            capture = tmp / "capture"
            subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(tmp / "results"), "--listener",
                            f"{Path(_SRC) / 'run_capture.py'};{capture}", str(suite)],
                           capture_output=True, timeout=300)

            record = json.loads((capture / "capture.json").read_text(encoding="utf-8"))
            scan = json.loads((capture / "scan.json").read_text(encoding="utf-8"))
            self.assertNotIn("error", record)
            self.assertEqual((record["keyword"], record["call"]), ("Click", 3))
            self.assertIn("setup.html", record["url"])
            self.assertIn("shipToUnitedStatesButton", [e["key"] for e in scan["elements"]])
            self.assertTrue((capture / "screenshot.png").exists())

    def test_the_page_a_passing_test_ends_on_is_captured_before_its_teardown(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            suite = tmp / "passes.robot"
            suite.write_text(
                "*** Settings ***\nLibrary    Browser\nTest Teardown    Close Browser\n\n"
                "*** Test Cases ***\nSteps That Pass\n"
                "    New Browser    chromium    headless=True\n"
                f"    New Page    {(FIXTURES / 'setup.html').as_uri()}\n"
                "    Log    the last step\n", encoding="utf-8")
            capture = tmp / "capture"
            subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(tmp / "results"), "--listener",
                            f"{Path(_SRC) / 'run_capture.py'};{capture}", str(suite)],
                           capture_output=True, timeout=300)

            record = json.loads((capture / "capture.json").read_text(encoding="utf-8"))
            self.assertNotIn("error", record)
            self.assertEqual((record["at_end"], record["keyword"]), (True, None))
            self.assertIn("setup.html", record["url"])
            self.assertTrue((capture / "scan.json").exists())

    def test_a_popup_covering_the_step_is_captured_with_its_close_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            page = tmp / "covered.html"
            page.write_text(
                "<html><body><main><h1>Sample Item</h1><button id=\"size\">Size 9</button></main>"
                "<div id=\"promo\" style=\"position:fixed;inset:0;background:#fff;z-index:9\">"
                "<p>Join us for 10% off</p><button>Sign up</button><button>No thanks</button></div>"
                "</body></html>", encoding="utf-8")
            suite = tmp / "covered.robot"
            suite.write_text(
                "*** Settings ***\nLibrary    Browser\nTest Teardown    Close Browser\n\n"
                "*** Test Cases ***\nA Covered Step\n"
                "    New Browser    chromium    headless=True\n"
                f"    New Page    {page.as_uri()}\n"
                "    Set Browser Timeout    5s\n"
                "    Click    id=size\n", encoding="utf-8")
            capture = tmp / "capture"
            capture.mkdir()
            (capture / run_capture.WORDS_FILE).write_text(json.dumps({"deny_actions": []}), encoding="utf-8")
            subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(tmp / "results"), "--listener",
                            f"{Path(_SRC) / 'run_capture.py'};{capture}", str(suite)],
                           capture_output=True, timeout=300)

            record = json.loads((capture / "capture.json").read_text(encoding="utf-8"))
            self.assertEqual(record["covered"]["control"], "no thanks", record)
            self.assertEqual(record["covered"]["controls"], ["sign up", "no thanks"])
            self.assertTrue((capture / "scan.json").exists())

    def test_the_scan_code_runs_in_one_function(self):
        script = run_capture.scan_script()
        self.assertTrue(script.startswith("() => {"))
        self.assertIn("self.__recProfile.scanPage(", script)


if __name__ == "__main__":
    unittest.main()
