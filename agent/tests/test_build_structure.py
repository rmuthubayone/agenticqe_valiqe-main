"""
The build's structure: the crawler cleans each state (dom_pruner.clean_scans)
and the build reuses it; Enrich test cases marks the test data by its
rules; Identify pages and elements places each step and checks the
element it found with Find elements' own check (crawl_scans.select_for_test
checker), trying the next element when it fails; Plan steps comes after
it, so it reads the data the crawl settled.

    .venv\\Scripts\\python.exe -m unittest agent.tests.test_build_structure -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
_TESTS = os.path.dirname(os.path.abspath(__file__))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import crawl_scans  # noqa: E402
import dom_pruner  # noqa: E402
import orchestrator  # noqa: E402
import test_data  # noqa: E402
from test_discovery import Crawl, element  # noqa: E402


def scan_element(key, tag, name, role=None):
    """An element as the scanner records it (what dom_pruner cleans)."""
    return {"key": key, "element": {"tag": tag, "role": role or "", "accessibleName": name, "text": name,
                                    "attributes": {}, "visible": True,
                                    "selectors": [{"selector": f"#{key}", "kind": "id", "unique": True}],
                                    "cssPath": f"#{key}"}}


class Cleaning(unittest.TestCase):
    """The crawler cleans each scan once; the build takes the cleaned file while scan and code are unchanged."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        self.scans = self.dir / "crawl" / "home" / "scans"
        self.scans.mkdir(parents=True)
        self.scan = self.scans / "1.scan.json"
        self.scan.write_text(json.dumps({"meta": {"url": "http://x/"}, "elements": [
            scan_element("signIn", "button", "Sign In"), scan_element("wrap", "div", "")]}), encoding="utf-8")

    def tearDown(self):
        self._dir.cleanup()

    def test_each_scan_is_cleaned_once_and_again_when_it_changes(self):
        self.assertEqual(dom_pruner.clean_scans(self.scans), (1, 0, 0))
        cleaned = json.loads((self.scans / "1.pruned.json").read_text(encoding="utf-8"))
        self.assertEqual([e["key"] for e in cleaned["elements"]], ["signIn"], "the empty wrapper is removed")
        self.assertEqual(cleaned["metadata"]["built_from"], dom_pruner.clean_inputs(self.scan))
        self.assertEqual(dom_pruner.clean_scans(self.scans), (0, 1, 0), "unchanged: kept")

        self.scan.write_text(json.dumps({"elements": [scan_element("join", "button", "Join")]}), encoding="utf-8")
        self.assertEqual(dom_pruner.clean_crawl(self.dir / "crawl"), (1, 0, 0))

    def test_the_build_takes_the_crawlers_cleaned_file(self):
        dom_pruner.clean_scans(self.scans)
        pruned = self.dir / "generated" / "pages" / "Home" / "1.pruned.json"
        context = {"scans": [self.scan], "paths": {"pruned": [pruned]}, "report": {"stages": {}},
                   "logs": self.dir / "logs"}
        (self.dir / "logs").mkdir()
        with mock.patch.object(orchestrator, "run_command") as run, mock.patch("builtins.print"):
            orchestrator.stage_prune(context)
        run.assert_not_called()
        self.assertEqual(json.loads(pruned.read_text(encoding="utf-8"))["elements"][0]["key"], "signIn")
        self.assertIn("1 cleaned by the crawler", context["report"]["stages"]["prune"]["note"])

    def test_the_build_names_a_scan_by_the_crawl_page_it_is_a_state_of_now(self):
        self.scan.write_text(json.dumps({"meta": {"url": "http://x/", "page": "site_home"}, "elements": [
            scan_element("signIn", "button", "Sign In")]}), encoding="utf-8")
        report = self.scans.parent / "crawl_report.json"
        report.write_text(json.dumps({"label": "site_home-page", "finished": True}), encoding="utf-8")
        dom_pruner.clean_scans(self.scans)
        pruned = self.dir / "generated" / "pages" / "Home" / "1.pruned.json"
        context = {"scans": [self.scan], "paths": {"pruned": [pruned]}, "report": {"stages": {}},
                   "logs": self.dir / "logs"}
        (self.dir / "logs").mkdir()

        def page_of():
            with mock.patch("builtins.print"):
                orchestrator.stage_prune(context)
            return json.loads(pruned.read_text(encoding="utf-8"))["metadata"]["scan_meta"]

        meta = page_of()
        self.assertEqual((meta["page"], meta["scanned_page"]), ("site_home-page", "site_home"))
        crawled = json.loads(dom_pruner.cleaned_file(self.scan).read_text(encoding="utf-8"))
        self.assertEqual(crawled["metadata"]["scan_meta"]["page"], "site_home", "the crawler's file is not changed")

        report.write_text(json.dumps({"label": "site_start-page", "finished": True}), encoding="utf-8")
        self.assertEqual(page_of()["page"], "site_start-page", "the page renamed: named again")

    def test_a_cleaned_file_of_other_code_is_not_taken(self):
        dom_pruner.clean_scans(self.scans, fingerprint="older-code")
        pruned = self.dir / "generated" / "1.pruned.json"
        context = {"scans": [self.scan], "paths": {"pruned": [pruned]}, "report": {"stages": {}},
                   "logs": self.dir / "logs"}
        (self.dir / "logs").mkdir()

        def prune_now(context, stage, command, **_):
            dom_pruner.main([str(command[-2]), str(command[-1])])
            context["report"]["stages"]["prune"] = {"status": "OK"}

        with mock.patch.object(orchestrator, "run_command", side_effect=prune_now) as run, \
                mock.patch("builtins.print"):
            orchestrator.stage_prune(context)
        run.assert_called_once()


class Order(unittest.TestCase):

    def test_identify_pages_and_elements_comes_before_map_keywords(self):
        self.assertEqual(orchestrator.STAGE_NAMES[:6], ("expand", "route", "prune", "merge", "plan", "locate"))
        grouped = [name for _, _, names in orchestrator.STAGE_GROUPS for name in names]
        self.assertEqual(tuple(grouped), orchestrator.STAGE_NAMES, "each stage in one step, in order")
        self.assertEqual([title for _, title, _ in orchestrator.STAGE_GROUPS][:3],
                         ["Enrich Test Cases", "Identify pages and elements",
                          "Plan steps, elements and pages"])

    def test_map_keywords_runs_again_only_when_a_data_mark_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "expanded.json"
            marked = {"steps": [{"step": 1, "description": "Click on \"6\"", "data": "6", "data_kind": "size"}]}
            file.write_text(json.dumps(marked), encoding="utf-8")
            before = orchestrator.plan_view_hash(file)

            routed = json.loads(json.dumps(marked))
            routed["session"] = "session.json"
            routed["steps"][0]["data_example"] = {"text": "6", "key": "size6", "scan": "s"}
            file.write_text(json.dumps(routed), encoding="utf-8")
            self.assertEqual(orchestrator.plan_view_hash(file), before, "the crawl's example and the session")

            routed["steps"][0].pop("data")
            file.write_text(json.dumps(routed), encoding="utf-8")
            self.assertNotEqual(orchestrator.plan_view_hash(file), before, "a value no longer data")


class Marking(unittest.TestCase):
    """Enrich test cases marks the test data by its rules, before any crawl is read."""

    def test_the_rules_mark_the_data_in_add_verify_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            out = tmp / "out"
            (out / "logs").mkdir(parents=True)
            case = {"objective": "Sign in", "steps": [
                {"step": 1, "action": "Open", "description": "Open the application."},
                {"step": 2, "action": "Enter", "description": "Enter ||me@example.com|| in the Email field"},
                {"step": 3, "action": "Click", "description": "Click on \"Sign In\""}]}
            test_file = tmp / "signin.json"
            test_file.write_text(json.dumps(case), encoding="utf-8")
            context = {
                "args": SimpleNamespace(fresh=False), "test_case_file": test_file, "test_case": case,
                "data_test_case": out / "test_case.data.json", "data_config": test_data.load_config(),
                "corrections": {}, "out": out, "logs": out / "logs", "report": {"stages": {}, "outputs": {}},
                "paths": {"checks": out / orchestrator.CHECKS_FILE, "expanded": out / "test_case.expanded.json"},
            }
            with mock.patch("builtins.print"):
                orchestrator.stage_expand(context)

            expanded = json.loads((out / "test_case.expanded.json").read_text(encoding="utf-8"))
            self.assertEqual([s.get("data") for s in expanded["steps"]], [None, "me@example.com", None])
            self.assertEqual(context["report"]["stages"]["expand"]["data_counts"], [1, 1],
                             "\"Sign In\": no rule makes it data, a label until the crawl says otherwise")


class ElementCheck(Crawl):
    """Identify pages and elements: the element found for a step passes Find elements' check, or the next one."""

    def setUp(self):
        super().setUp()
        sample = self.crawl / "sample" / "scans" / "1.scan.json"
        sample.write_text(json.dumps({"meta": {"url": "http://x/sample"}, "elements": [
            element("heading", "h1", "Sample Item"), element("size9a", "span", "Size 9"),
            element("size9b", "button", "Size 9")]}), encoding="utf-8")
        self.checked = []

    def route(self, rejects):
        def checker(step, scan, key, example=None):
            self.checked.append(key)
            return (False, "not a control") if key in rejects else (True, "a button")
        _, route, unmatched, bindings, _ = crawl_scans.select_for_test(self.items_case(), self.crawl,
                                                                       checker=checker)
        return route, unmatched, {b["step"]: b for b in bindings}

    def test_an_element_failing_the_check_gives_way_to_the_next_of_its_state(self):
        route, unmatched, bound = self.route({"size9a"})
        self.assertEqual(unmatched, [], route)
        self.assertEqual(bound[4]["key"], "size9b")
        self.assertIn("checked: rejected size9a (not a control)", route[-1])

    def test_none_passing_keeps_the_state_and_leaves_the_element_to_find_elements(self):
        route, unmatched, bound = self.route({"size9a", "size9b"})
        self.assertEqual(unmatched, [], route)
        self.assertNotIn(4, bound)
        self.assertIn("step 4: sample state 1", route[-1])
        self.assertIn("no element passes the check", route[-1])

    def test_a_passing_element_is_checked_once(self):
        route, _, bound = self.route(set())
        self.assertEqual(bound[4]["key"], "size9a")
        self.assertNotIn("checked", route[-1])


class TheChecker(unittest.TestCase):
    """orchestrator.element_checker: Find elements' evidence check on the state's cleaned elements."""

    def test_the_check_reads_the_cleaned_elements_and_the_steps_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            scan = tmp / "1.scan.json"
            scan.write_text(json.dumps({"elements": [scan_element("signIn", "button", "Sign In"),
                                                     scan_element("hello", "h2", "Sign In")]}), encoding="utf-8")
            expanded = tmp / "expanded.json"
            expanded.write_text(json.dumps({"steps": [
                {"step": 1, "label": "2", "action": "Click", "description": "Click on \"Sign In\""}]}),
                encoding="utf-8")
            context = {"paths": {"plan": tmp / "not-mapped-yet.json", "expanded": expanded},
                       "data_test_case": None, "test_case_file": expanded}

            check = orchestrator.element_checker(context)
            step = {"step": "2"}
            self.assertTrue(check(step, scan, "signIn")[0])
            self.assertFalse(check(step, scan, "nothing")[0], "not kept by the cleaning")

            # BUG-84: what another test's run repair or check left set in this process is not this check's.
            import locator_agent
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import crawl_patch
            from unittest import mock
            seen = []

            def evaluate(step_context, element):
                seen.append((list(locator_agent.PLACE_ELEMENTS), set(locator_agent.FILLED_FORMS)))
                return True, ""

            leftover = [{"key": "anotherTestsElement"}]
            locator_agent.PLACE_ELEMENTS[:] = leftover
            locator_agent.FILLED_FORMS.add(("box", ("another",)))
            try:
                with crawl_patch.object(locator_agent, "evaluate_action_evidence", evaluate):
                    check(step, scan, "signIn")
                self.assertEqual(seen, [([], set())])
                self.assertEqual(locator_agent.PLACE_ELEMENTS, leftover, "put back as it was")
            finally:
                locator_agent.PLACE_ELEMENTS[:] = []
                locator_agent.FILLED_FORMS.clear()


if __name__ == "__main__":
    unittest.main()
