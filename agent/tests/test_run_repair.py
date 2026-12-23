"""
Run repair (run_repair.py): a failure's category (1 locator or page,
2 step, 3 data, 4 application, 5 code, 6 other) and the repairs a failed
run's step gets on the page captured where it failed - its element found
again there (no new route, keyword map or locate), or a close step whose
control is not shown made optional. No model is called: a model's pick
is a scripted client.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_run_repair -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import locator_agent  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import crawl_patch  # noqa: E402
import robot_generator  # noqa: E402
import run_repair  # noqa: E402
import scan_merger  # noqa: E402

GAP = "TimeoutError: locator.click: Timeout 10000ms exceeded. Call log: - waiting for locator('#size7')"


def pruned(key, text, tag="button", role="button"):
    """An element as dom_pruner leaves it."""
    return {"key": key, "tag": tag, "role": role, "text": text, "accessible_name": text, "placeholder": "",
            "title": "", "nearby_text": "", "type": "", "href": "", "attributes": {},
            "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}


def raw(key, label, tag="button"):
    """An element as the scan code records it (run_capture.py's scan)."""
    return {"key": key, "element": {"tag": tag, "accessibleName": label, "attributes": {}},
            "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}]}


class Categories(unittest.TestCase):

    def failed_build(self, stage, steps=(), error="failed"):
        return {"error": error, "failure": {"stage": stage, "steps": list(steps),
                                            "first_step": steps[0]["step"] if steps else None}}

    def run_failed(self, message):
        return {"robot": {"result": "FAIL", "failure": {"step": 4, "message": message}}}

    def test_a_failed_build_by_its_blocking_step_then_its_stage(self):
        data = {"step": 3, "blocking": True, "needs_data": True, "fix_in": "test data", "cause": "no card number"}
        unclear = {"step": 3, "blocking": True, "fix_in": "test case", "cause": "abstract step"}
        self.assertEqual(run_repair.classify(self.failed_build("expand", [data]))["category"], run_repair.DATA)
        self.assertEqual(run_repair.classify(self.failed_build("expand", [unclear]))["category"], run_repair.STEP)
        self.assertEqual(run_repair.classify(self.failed_build("route"))["category"], run_repair.LOCATOR)
        self.assertEqual(run_repair.classify(self.failed_build("plan"))["category"], run_repair.CODE)
        stopped = self.failed_build("run", error="boots.robot would not run: 1 error(s) in it or its pages")
        self.assertEqual(run_repair.classify(stopped)["category"], run_repair.CODE)

    def test_a_failed_run_by_its_message(self):
        for message, expected in (
            (GAP, run_repair.LOCATOR),
            ("No element located. step 2: NO_MATCH - no element passes the evidence check "
             "(fix in test case: the step has no value)", run_repair.STEP),
            ("No element located. step 2: NO_MATCH - not recorded (fix in scan: never crawled)", run_repair.LOCATOR),
            ("strict mode violation: locator('#close') resolved to 2 elements", run_repair.LOCATOR),
            ("Text 'USD' (str) should be 'INR' (str)", run_repair.APP),
            ("No keyword with name 'Click Checkout' found.", run_repair.CODE),
            ("Variable '${CHECKOUT_BUTTON}' not found.", run_repair.CODE),
            ("net::ERR_CONNECTION_RESET at http://x/", run_repair.OTHER),
        ):
            found = run_repair.classify(self.run_failed(message))
            self.assertEqual(found["category"], expected, message)
            self.assertEqual(found["name"], run_repair.CATEGORIES[expected])

    def test_no_failure_no_category_and_a_timeout_is_other(self):
        self.assertIsNone(run_repair.classify({"robot": {"result": "PASS"}}))
        self.assertEqual(run_repair.classify({"robot": {"result": "TIMEOUT"}})["category"], run_repair.OTHER)


class ScriptedClient:
    """The locator's model: picks the first key it is told to that the prompt lists."""

    backend = "local"

    def __init__(self, *keys):
        self.keys = keys
        self.asked = 0

    def ask(self, prompt, schema, tokens, purpose=None, steps=None):
        self.asked += 1
        key = next((k for k in self.keys if f'"{k}"' in prompt), locator_agent.NO_MATCH)
        return {"selected_key": key, "reason": "scripted"}

    def close(self):
        pass


class Repairs(unittest.TestCase):
    """A build that clicked size 7 for "Click on size 9"; the page captured where the click failed."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "out"
        self.out.mkdir()
        mock.patch("builtins.print").start()
        self.addCleanup(mock.patch.stopall)
        page = self.tmp / "pages" / "trail" / "1.pruned.json"
        page.parent.mkdir(parents=True)
        page.write_text(json.dumps({"metadata": {"scan_meta": {"url": "http://x/trail", "page": "trail"}},
                                    "elements": [pruned("heading", "Trail Boot", "h1", "heading"),
                                                 pruned("size6", "6"), pruned("size7", "7")]}), encoding="utf-8")
        merged = scan_merger.merge_files([page])
        (self.out / "merged_elements.json").write_text(json.dumps(merged), encoding="utf-8")
        self.keys = [e["key"] for e in merged["elements"]]
        steps = locator_agent.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": "Click on size 9"},
            {"step": 2, "action": "Close", "description": "Close the popup"}]}, {})
        size7 = next(e for e in merged["elements"] if e["key"] == "size7")
        steps[0].update(label="1", status="MATCH", selected_key="size7", element=size7, scan=1)
        steps[1].update(label="2", status="MATCH", selected_key="size6", element=size7, scan=1)
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def capture(self, *elements):
        scan = self.tmp / "crawl" / "captured-boots-1" / "scans" / "1.scan.json"
        scan.parent.mkdir(parents=True, exist_ok=True)
        scan.write_text(json.dumps({"meta": {"url": "http://x/trail?size=9"}, "elements": list(elements)}),
                        encoding="utf-8")
        return scan

    def plan(self):
        return json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))["steps"]

    def test_a_step_the_build_did_not_automate_is_left_alone(self):
        steps = self.plan()
        steps[0].update(status="UNSUPPORTED", reason="a check that a value is not shown is not generated yet")
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        scan = self.capture(raw("heading", "Trail Boot", "h1"), raw("size9", "Size 9"))

        found = run_repair.relocate(self.out, "1", scan, clients=[])

        self.assertIsNone(found["element"])
        self.assertIn("not automated", found["why"])
        self.assertEqual(self.plan()[0]["status"], "UNSUPPORTED")
        self.assertEqual(self.plan()[0]["selected_key"], "size7")

    def test_the_element_is_found_again_on_the_captured_page_by_code(self):
        scan = self.capture(raw("heading", "Trail Boot", "h1"), raw("size9", "Size 9"))
        found = run_repair.relocate(self.out, "1", scan, clients=[])

        self.assertEqual((found["key"], found["by"]), ("size9", "code"))
        entry = self.plan()[0]
        self.assertEqual((entry["selected_key"], entry["scan"], entry["status"]), ("size9", 2, "MATCH"))
        self.assertIn("found again where the run failed", entry["reason"])
        merged = json.loads((self.out / "merged_elements.json").read_text(encoding="utf-8"))
        self.assertEqual(len(merged["metadata"]["sources"]), 2, "the capture merged after the build's scans")
        self.assertTrue(set(self.keys) <= {e["key"] for e in merged["elements"]}, "earlier keys are kept")
        self.assertTrue(run_repair.dom_pruner.cleaned_file(scan).exists())
        # BUG-84: the element checks' state is this test's only while the step is found again.
        self.assertEqual((locator_agent.PLACE_ELEMENTS, locator_agent.SCAN_PAGES, locator_agent.SCAN_STATES),
                         ([], {}, {}))

    def test_bug84_one_tests_element_checks_never_see_anothers(self):
        import threading
        inside, done, seen = threading.Event(), threading.Event(), []
        mine = [{"key": "mine"}]

        def first():
            with locator_agent.evidence_context([{"scan": 1, "url": "https://site.test/a"}], mine, {"form"}):
                inside.set()
                done.wait(5)
                seen.append((list(locator_agent.PLACE_ELEMENTS), dict(locator_agent.SCAN_PAGES)))

        worker = threading.Thread(target=first)
        worker.start()
        inside.wait(5)
        entered = []

        def other():
            with locator_agent.evidence_context():
                entered.append(list(locator_agent.PLACE_ELEMENTS))

        second = threading.Thread(target=other)
        second.start()
        second.join(0.3)
        self.assertEqual(entered, [], "another test's check waits while one test's state is set")
        done.set()
        worker.join(5)
        second.join(5)
        self.assertEqual(seen, [(mine, {1: "site.test/a"})])
        self.assertEqual(entered, [[]], "the other test's check sees its own (empty) state")

    def test_the_locators_model_picks_among_elements_as_close(self):
        scan = self.capture(raw("size9a", "Size 9"), raw("size9b", "Size 9 Wide"), raw("size9c", "Size 9 Narrow"))
        with crawl_patch.object(locator_agent, "closest_by_code", return_value=None):
            found = run_repair.relocate(self.out, "1", scan, clients=[ScriptedClient("size9b")])
        self.assertEqual((found["key"], found["by"]), ("size9b", "local"))

    def test_no_repair_when_the_page_shows_nothing_new_for_the_step(self):
        scan = self.capture(raw("heading", "Trail Boot", "h1"))
        found = run_repair.relocate(self.out, "1", scan, clients=[ScriptedClient()])
        self.assertIsNone(found["element"])
        self.assertEqual(self.plan()[0]["selected_key"], "size7", "the step plan is unchanged")

    def test_no_repair_without_the_builds_files(self):
        (self.out / "step_plan.json").unlink()
        self.assertIsNone(run_repair.relocate(self.out, "1", self.capture(raw("size9", "Size 9")))["element"])

    def test_a_close_step_whose_control_is_not_shown_becomes_optional_and_stays_so(self):
        self.assertFalse(run_repair.make_optional(self.out, "1", "Click on size 9", "not shown"),
                         "only a step closing something")
        self.assertTrue(run_repair.make_optional(self.out, "2", "Close the popup", "the popup did not show"))
        self.assertEqual(self.plan()[1]["optional"], "the popup did not show")

        # A later build's Find elements writes the step plan again: the repair is applied again.
        steps = self.plan()
        steps[1].pop("optional")
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        self.assertEqual(run_repair.apply_optional(self.out), 1)
        self.assertEqual(self.plan()[1]["optional"], "the popup did not show")
        self.assertEqual([r["repair"] for r in run_repair.repairs(self.out)], ["optional"])

    def test_a_click_on_a_popups_close_control_closes_something(self):
        steps = locator_agent.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": 'Click on "Close" in the "Join us" popup'},
            {"step": 2, "action": "Close", "description": "Close the banner"},
            {"step": 3, "action": "Click", "description": 'Click on "Close account"'},
            {"step": 4, "action": "Click", "description": "Click on the popup's Sign Up"}]}, {})
        self.assertEqual([run_repair.closes_something(s) for s in steps], [True, True, False, False])

    def test_a_click_on_a_control_the_crawl_closed_popups_with_becomes_optional(self):
        (self.out / run_repair.POPUPS_FILE).write_text(json.dumps({"controls": ["accept all cookies"]}),
                                                       encoding="utf-8")
        steps = locator_agent.build_step_contexts({"steps": [
            {"step": 1, "action": "Click", "description": 'Click on "Accept All Cookies" in the "Privacy" dialog'},
            {"step": 2, "action": "Click", "description": 'Click on "My account"'}]}, {})
        steps[0].update(label="1", element=pruned("acceptCookies", "Accept All Cookies"))
        steps[1].update(label="2", element=pruned("account", "My account"))
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
        self.assertTrue(run_repair.make_optional(self.out, "1", steps[0]["description"], "not shown"))
        self.assertFalse(run_repair.make_optional(self.out, "2", steps[1]["description"], "not shown"))

    def test_an_optional_step_runs_as_a_warning(self):
        close = pruned("closeButton", "Close")
        steps = [{"step": 1, "label": "1", "action": "Close", "action_type": "CLICK",
                  "description": "Close the popup", "capability": "Close Popup", "status": robot_generator.LOCATED,
                  "element": close, "optional": "the popup did not show"}]
        plan = {"pages": [{"name": "Home", "components": [{"name": "Popup", "capabilities": [
            {"name": "Close Popup", "arguments": []}]}]}],
                "test_mapping": [{"source_step": 1, "capability": "Close Popup", "arguments": {}}]}
        def build():
            return robot_generator.build_suite({"name": "Home", "objective": "https://shop.example/"}, plan,
                                               {"steps": steps}, {"elements": []}, Path("home.json"))

        text, _, _, parts = build()
        self.assertIn(f"    {robot_generator.SOFT_CHECK}    Close Popup\n", text)
        self.assertNotIn("only when shown", text, "the build's notes stay out of the test (TEST_COMMENTS steps)")
        self.assertTrue(parts["steps"][0]["soft"])
        with mock.patch.object(robot_generator, "TEST_COMMENTS", "full"):
            text, _, _, parts = build()
        self.assertIn(f"    {robot_generator.SOFT_CHECK}    Close Popup\n", text)
        self.assertNotIn("only when shown", text, "RUL-11: whatever the setting, notes are the build report's")
        self.assertTrue(any("only when shown" in n for n in parts["steps"][0]["notes"]))
        self.assertTrue(parts["steps"][0]["soft"])

    def test_the_test_holds_one_comment_per_step(self):
        steps = [{"step": 1, "label": "1", "action": "Click", "action_type": "CLICK", "description": "Click Save",
                  "capability": "Click Save", "status": robot_generator.LOCATED, "element": pruned("save", "Save"),
                  "warnings": ["the supervisor chose save"],
                  "diagnosis": {"fix_in": "scan", "cause": "c", "evidence": "e", "suggestion": "s"}},
                 {"step": 2, "label": "2", "action": "Click", "action_type": "CLICK", "description": "Click Ghost",
                  "capability": "Click Ghost", "status": "NO_MATCH", "reason": "no element passes the evidence check",
                  "near_misses": [{"key": "ghostly", "text": "Ghostly", "gate": "words"}]}]
        plan = {"pages": [{"name": "Home", "components": [{"name": "Form", "capabilities": [
            {"name": "Click Save", "arguments": []}, {"name": "Click Ghost", "arguments": []}]}]}],
                "test_mapping": [{"source_step": 1, "capability": "Click Save", "arguments": {}},
                                 {"source_step": 2, "capability": "Click Ghost", "arguments": {}}]}

        def comments():
            text, _, _, parts = robot_generator.build_suite({"name": "Home", "objective": "https://shop.example/"},
                                                            plan, {"steps": steps}, {"elements": []}, Path("home.json"))
            body = text.split("*** Test Cases ***")[1].split("*** Keywords ***")[0]
            keywords = text.split("*** Keywords ***")[1]
            return [line.strip() for line in body.splitlines() if line.strip().startswith("#")], keywords, parts

        # RUL-11: one comment line per step, whatever TEST_COMMENTS says; the step that was not located fails in one
        # line of its keyword; every note is the step's "notes" in the model (the build's report), none in the test.
        for setting in ("steps", "full"):
            with mock.patch.object(robot_generator, "TEST_COMMENTS", setting):
                lines, keywords, parts = comments()
            self.assertEqual(lines, ["# Step 1: Click Save", "# Step 2: Click Ghost"], setting)
            ghost = keywords.split("\nClick Ghost\n")[1].split("\n\n")[0]
            self.assertTrue(ghost.strip().startswith("Fail    No element located. step 2: NO_MATCH"), ghost)
            self.assertNotIn("#", ghost)
            notes = [n for step in parts["steps"] for n in step["notes"]]
            for words in ("warning: the supervisor chose save", "fix in scan: c", "evidence: e", "suggestion: s",
                          "not automated: NO_MATCH - no element passes", "near miss: ghostly"):
                self.assertTrue(any(words in note for note in notes), words)
            self.assertEqual(parts["steps"][1]["not_automated"], "NO_MATCH")


class SeveralElementsMatched(unittest.TestCase):
    """A selector that found two elements where the run failed: the element is kept, its selectors change."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name)
        self.form = self.button("form", {"role": "region", "label": "Edit details"},
                                [("role=button[name=\"Save changes\"s]", True)])
        steps = [{"step": 1, "label": "1", "description": 'Click on the "Save changes" button', "status": "MATCH",
                  "selected_key": "form", "element": self.form, "scan": 1}]
        (self.out / "step_plan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")

    @staticmethod
    def button(key, section, selectors):
        return {**pruned(key, "Save changes"), "section": section,
                "selectors": [{"selector": s, "kind": "x", "unique": u} for s, u in selectors]}

    def reselect(self, *on_page):
        page = self.out / "captured.pruned.json"
        page.write_text(json.dumps({"elements": list(on_page)}), encoding="utf-8")
        with mock.patch.object(run_repair, "pruned_capture", return_value=page):
            return run_repair.reselect(self.out, "1", self.out / "1.scan.json")

    def test_the_element_stays_and_takes_a_selector_unique_where_it_failed(self):
        self.assertTrue(run_repair.AMBIGUOUS.search(
            "Error: strict mode violation: locator('role=button[name=\"Save changes\"s]') resolved to 2 elements"))
        found = self.reselect(
            self.button("a", {"role": "region", "label": "Edit details"},
                        [("role=button[name=\"Save changes\"s]", False), ("#changes-form button", True)]),
            self.button("b", {"role": "dialog", "label": "Confirm"},
                        [("role=button[name=\"Save changes\"s]", False), ("#dialog button", True)]))
        self.assertEqual(found["key"], "form", "the step's own element, never another")
        entry = json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))["steps"][0]
        self.assertEqual(entry["element"]["key"], "form")
        self.assertEqual([s["selector"] for s in entry["element"]["selectors"] if s["unique"]], ["#changes-form button"])
        self.assertIn("#changes-form button", found["why"])

    def test_two_alike_in_its_place_change_nothing(self):
        same = {"role": "region", "label": "Edit details"}
        found = self.reselect(self.button("a", same, [("#one", True)]), self.button("b", same, [("#two", True)]))
        self.assertIsNone(found["element"])
        self.assertIn("2 element(s) like step 1's", found["why"])
        entry = json.loads((self.out / "step_plan.json").read_text(encoding="utf-8"))["steps"][0]
        self.assertEqual(entry["element"], self.form, "the step plan is unchanged")

    def test_no_selector_alone_changes_nothing(self):
        found = self.reselect(self.button("a", {"role": "region", "label": "Edit details"}, [("#x", False)]))
        self.assertIsNone(found["element"])


class PageErrors(unittest.TestCase):
    """An error the captured page shows: the application refused a step before the one that failed."""

    def page(self, *elements):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        (folder / "1.pruned.json").write_text(json.dumps({"elements": list(elements)}), encoding="utf-8")
        patcher = mock.patch.object(run_repair, "pruned_capture", return_value=folder / "1.pruned.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        return folder / "1.scan.json"

    def alert(self, text, css):
        return {**pruned("alert", text, tag="div", role="alert"),
                "attributes": json.dumps({"class": css, "role": "alert"})}

    def test_an_error_alert_is_the_pages_error(self):
        scan = self.page(pruned("signIn", "Sign in"),
                         self.alert("Sign-in failed The username or password is incorrect.", "alert alert--error"))
        self.assertEqual(run_repair.page_error(scan, 'Click on "Submit order" in the main navigation'),
                         "Sign-in failed The username or password is incorrect.")

    def test_the_error_the_failing_step_expects_is_not_one(self):
        scan = self.page(self.alert("Your identity verification has expired.", "alert alert-danger"))
        self.assertIsNone(run_repair.page_error(scan, "Verify ||Your identity verification has expired.|| is shown"))

    def test_an_alert_that_only_informs_is_not_an_error(self):
        scan = self.page(self.alert("Your changes were saved.", "alert alert--success"),
                         pruned("note", "Demo environment", tag="div", role="note"))
        self.assertIsNone(run_repair.page_error(scan, "Verify x"))


if __name__ == "__main__":
    unittest.main()
