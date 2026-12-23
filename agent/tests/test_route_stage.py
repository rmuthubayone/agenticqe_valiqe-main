"""
The route stage (orchestrator.py, "Identify pages"): the page state each
step runs in, saved to route.json; reused while its inputs are unchanged,
read back by a build that starts after it (a run job) and by a
supervisor's fix of it. The crawl route itself is a stand-in here
(crawl_scans.py has its own tests).

    python -m unittest discover -s agent\\tests -p "test_route_stage.py"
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

import orchestrator  # noqa: E402
import test_data  # noqa: E402
import supervisor  # noqa: E402


class RouteStage(unittest.TestCase):

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        self.crawl = self.dir / "crawl"
        self.out = self.dir / "generated" / "Logged_in"
        (self.out / "logs").mkdir(parents=True)
        self.test_file = self.dir / "Logged_in.json"
        self.test_file.write_text(json.dumps({"steps": ["Open the application", "Click on Sign In"]}), encoding="utf-8")
        self.routed = []
        patches = [
            mock.patch.object(orchestrator, "is_crawl_output", return_value=True),
            mock.patch.object(orchestrator, "crawl_fingerprint", return_value="crawl-1"),
            mock.patch.object(orchestrator, "crawl_route", side_effect=self.fake_route),
            mock.patch("builtins.print"),
        ]
        for patch in patches:
            patch.start()

    def tearDown(self):
        mock.patch.stopall()
        self._dir.cleanup()

    def fake_route(self, context):
        """What crawl_route makes: the route, the data copy, its review and the page types."""
        self.routed.append(context["test_case_file"])
        context["data_test_case"].write_text(json.dumps({"steps": []}), encoding="utf-8")
        context["paths"]["expanded"].write_text(json.dumps({"steps": [
            {"step": 1, "label": "1"}, {"step": 2, "label": "1.1", "derived_from": {}}, {"step": 3, "label": "2"}]}),
            encoding="utf-8")
        for name in (orchestrator.REVIEW_FILE, orchestrator.PAGE_TYPES_FILE):
            (self.out / name).write_text("{}", encoding="utf-8")
        scan = str(self.crawl / "home" / "scans" / "1.scan.json")
        return {"mode": "crawl", "library": str(self.crawl), "scans": [scan], "scan_selection": "crawl: 1 state",
                "identity": {"name": None}, "crawl_route": ["step 2: home state 1 (current state)"],
                "steps_not_crawled": [],
                "step_states": [{"step": 2, "page": "home", "label": "home", "n": 1, "scan": scan, "how": "x"}],
                "crawl_bindings": [{"step": 2, "scan": scan, "key": "signIn", "name": "Sign In"}],
                "crawl_edges": {}, "data": [], "data_counts": [0, 0], "data_decisions": [], "data_session": None}

    def context(self, library=None, todo=orchestrator.STAGE_NAMES):
        paths = {"route": self.out / orchestrator.ROUTE_FILE, "pruned": [],
                 "checks": self.out / orchestrator.CHECKS_FILE, "expanded": self.out / "test_case.expanded.json"}
        return {
            "args": SimpleNamespace(fresh=False), "test_case_file": self.test_file, "test_case": {"steps": []},
            "data_test_case": self.out / "test_case.data.json", "candidates": [],
            "library": library or self.crawl,
            "data_config": {**test_data.load_config(), "kinds": {"size": {"words": {"size", "sizes"}}}},
            "corrections": {}, "corrections_file": self.dir / "data_decisions.json", "out": self.out,
            "logs": self.out / "logs", "scans": [], "paths": paths, "todo": list(todo),
            "report": {"stages": {}, "outputs": {}},
        }

    def test_the_route_is_reused_while_its_inputs_are_unchanged(self):
        first = self.context()
        orchestrator.stage_route(first)
        self.assertEqual(len(self.routed), 1)
        self.assertEqual(first["report"]["stages"]["route"]["status"], "OK")
        self.assertEqual(first["report"]["crawl_bindings"][0]["key"], "signIn")
        self.assertEqual([p.name for p in first["paths"]["pruned"]], ["1.pruned.json"])
        self.assertEqual(first["report"]["crawl_bindings"][0]["name"], "Sign In")
        self.assertFalse((self.out / orchestrator.ROUTE_ELEMENTS_FILE).exists(),
                         "Plan steps runs before the route: no element names for it")

        again = self.context()
        orchestrator.stage_route(again)
        self.assertEqual(len(self.routed), 1, "nothing it depends on changed")
        self.assertEqual(again["report"]["stages"]["route"]["note"], "reused")
        self.assertEqual(again["scans"], first["scans"])

        self.test_file.write_text(json.dumps({"steps": ["Open the application", "Click on Join"]}), encoding="utf-8")
        changed = self.context()
        orchestrator.stage_route(changed)
        self.assertEqual(len(self.routed), 2)
        self.assertEqual(changed["report"]["stages"]["route"]["rerun"], ["the test case changed"])

        with mock.patch.object(orchestrator, "crawl_fingerprint", return_value="crawl-2"):
            recrawled = self.context()
            orchestrator.stage_route(recrawled)
        self.assertEqual(recrawled["report"]["stages"]["route"]["rerun"], ["the crawl changed"])

    def test_a_build_that_starts_later_reads_the_saved_route(self):
        orchestrator.stage_route(self.context())
        # A run job: no --scans-dir, so its scan library is another folder; the saved route is the build's.
        run_job = self.context(library=self.dir / "input" / "pages", todo=["run"])
        orchestrator.saved_route(run_job)
        self.assertEqual(len(self.routed), 1, "a run job does not route again")
        self.assertEqual(run_job["report"]["crawl_route"], ["step 2: home state 1 (current state)"])
        self.assertEqual(run_job["scans"], [self.crawl / "home" / "scans" / "1.scan.json"])

    def test_a_supervisors_fix_of_the_route_reaches_the_build(self):
        context = self.context()
        orchestrator.stage_route(context)
        files = supervisor.paths(self.out, "generated_test")
        applied, why = supervisor.fix_unplace({"step": "2", "problem": "wrong page"}, files, None)
        self.assertTrue(applied, why)
        orchestrator.apply_route(context, json.loads(files["route"].read_text(encoding="utf-8")), quiet=True)
        self.assertEqual(context["report"]["crawl_bindings"], [])
        self.assertEqual(json.loads((self.out / orchestrator.ROUTE_PAGES_FILE).read_text(encoding="utf-8")), {})
        # The fixed route is the one the next build reuses: the fix stays.
        orchestrator.stage_route(self.context())
        self.assertEqual(len(self.routed), 1)
        self.assertIn("unplaced", json.loads(files["route"].read_text(encoding="utf-8"))["step_states"][0])

    def test_no_scans_fail_the_route_when_scans_are_needed(self):
        empty = self.fake_route
        self.routed_empty = lambda context: {**empty(context), "scans": []}
        with mock.patch.object(orchestrator, "crawl_route", side_effect=self.routed_empty):
            context = self.context()
            with self.assertRaises(orchestrator.StageError):
                orchestrator.stage_route(context)
        self.assertEqual(context["report"]["stages"]["route"]["status"], "FAILED")
        # A build that stops before prune needs none.
        with mock.patch.object(orchestrator, "crawl_route", side_effect=self.routed_empty):
            orchestrator.stage_route(self.context(todo=["route"]))

    def test_settings_with_sets_hash_the_same_every_time(self):
        settings = {"kinds": {"size": {"words": {"size", "sizes", "fit", "width"}}}}
        self.assertEqual(json.dumps(orchestrator.stable(settings)),
                         json.dumps(orchestrator.stable({"kinds": {"size": {"words": {"width", "fit", "sizes", "size"}}}})))


class RoutedTestCase(unittest.TestCase):
    """The test the route places is the test with its added checks; the stages after it read it with data marked."""

    def test_the_checks_are_routed_by_label_and_numbered_again_for_the_stages_after(self):
        import test_data
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            checks = {"steps": [
                {"step": 1, "label": "1", "action": "Open", "description": "Open the application."},
                {"step": 2, "label": "2", "action": "Click", "description": "Click on the product ||Trail Boot||"},
                {"step": 3, "label": "2.1", "action": "Verify", "description": "Trail Boot is shown",
                 "derived_from": {"expected_result": 1}},
                {"step": 4, "label": "3", "action": "Click", "description": "Click on Add to Bag"}]}
            (out / orchestrator.CHECKS_FILE).write_text(json.dumps(checks), encoding="utf-8")
            original = {"steps": [checks["steps"][i] | {"step": i + 1} for i in (0, 1)] +
                        [{"step": 3, "action": "Click", "description": "Click on Add to Bag"}]}
            for step in original["steps"]:
                step.pop("label", None)
            context = {"paths": {"checks": out / orchestrator.CHECKS_FILE, "expanded": out / "expanded.json"},
                       "test_case": original, "data_test_case": out / "data.json", "data_config": test_data.load_config(),
                       "out": out, "test_case_file": out / "t.json"}

            routed = orchestrator.route_test_case(context)
            self.assertEqual([s["step"] for s in routed["steps"]], [1, 2, "2.1", 3])

            decisions = [{"step": 2, "value": "Trail Boot", "data": True, "kind": "product", "source": "marker",
                          "reason": "marked"}]
            orchestrator.save_data_copy(context, decisions, session="sessions/registered.json")
            expanded = json.loads((out / "expanded.json").read_text(encoding="utf-8"))
            self.assertEqual([(s["step"], s["label"]) for s in expanded["steps"]],
                             [(1, "1"), (2, "2"), (3, "2.1"), (4, "3")])
            self.assertEqual(expanded["steps"][1]["data"], "Trail Boot")
            self.assertEqual(expanded["steps"][1]["description"], 'Click on the product "Trail Boot"')
            self.assertNotIn("data", expanded["steps"][2])
            self.assertEqual(expanded["session"], "sessions/registered.json")
            data_copy = json.loads((out / "data.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data_copy["steps"]), 3, "the test as written: no added checks")


if __name__ == "__main__":
    unittest.main()
