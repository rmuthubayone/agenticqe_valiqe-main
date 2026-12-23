"""GAP-65: the plan of a scenario as a tree to read before it runs, a step's own environment, and the environment
matrix run (the same scenario in each chosen environment, one run and one result each; opt-in).

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_plan_matrix -v
"""
import json
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_playwright as pw  # noqa: E402
from test_scenario_editor_kinds import make_server  # noqa: E402

from e2e import config as e2e_config  # noqa: E402
from e2e import plan_tree  # noqa: E402
from e2e.config import Framework, Frameworks, load_scenario  # noqa: E402
from e2e.server import ApiError, matrix_cells, matrix_environments, matrix_limit, matrix_rows  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

STEPS = [
    {"id": "setup", "wait": 1, "stage": "setup"},
    {"id": "call", "api": {"url": "http://127.0.0.1:9/x"}, "environment": "QA"},
    {"id": "check", "wait": 2},
    {"id": "approve", "checkpoint": {"message": "OK?", "within": 5}},
    {"id": "again", "wait": 1},
    {"id": "tidy", "wait": 1, "stage": "cleanup", "disabled": True},
]
FLOW = [{"if": {"value": "{{call.Status}}", "is": "equals", "to": "Done"}, "then": ["check"], "else": ["approve"]},
        {"repeat": ["again", "tidy"], "times": 3}]


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-tree-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "Scenarios").mkdir()
        self.addCleanup(e2e_config.use_project, e2e_config.PROJECT)
        e2e_config.use_project(self.tmp)
        self.frameworks = Frameworks(Web=Framework(name="Web", root=self.tmp, python=sys.executable, robot_options=[],
                                                   kind="playwright"))

    def scenario(self, steps=STEPS, flow=FLOW):
        path = self.tmp / "Scenarios" / "Tree.json"
        path.write_text(json.dumps({"name": "Tree", "steps": steps, **({"flow": flow} if flow else {})}), encoding="utf-8")
        return load_scenario(path, self.frameworks)

    def test_the_tree_shows_the_order_branches_loops_stages_and_environments(self):
        tree = plan_tree.tree(self.scenario(), "UAT")
        kinds = [(n["type"], n.get("id") or n.get("words")) for n in tree["steps"]]
        self.assertEqual(kinds, [("step", "setup"), ("step", "call"), ("if", "If {{call.Status}} equals Done"),
                                 ("loop", "Repeat 3 times")])
        setup, call = tree["steps"][0], tree["steps"][1]
        self.assertEqual((setup["stage"], setup["environment"], setup["environment_own"]), ("setup", "UAT", False))
        self.assertEqual((call["environment"], call["environment_own"], call["kind_label"]), ("QA", True, "API"))
        branch = tree["steps"][2]
        self.assertEqual(([s["id"] for s in branch["then"]], [s["id"] for s in branch["else"]]), (["check"], ["approve"]))
        loop = tree["steps"][3]
        self.assertEqual([(s["id"], s["stage"], s["disabled"]) for s in loop["children"]],
                         [("again", "main", False), ("tidy", "cleanup", True)])
        self.assertEqual((tree["count"], tree["environments"]), (6, ["QA", "UAT"]))

    def test_no_run_environment_leaves_a_step_without_one_and_a_plain_scenario_is_a_list(self):
        tree = plan_tree.tree(self.scenario(flow=None))
        self.assertEqual([n["type"] for n in tree["steps"]], ["step"] * 6)
        self.assertEqual([n["environment"] for n in tree["steps"]], ["", "QA", "", "", "", ""])
        self.assertEqual(tree["environments"], ["QA"])

    def test_a_branch_inside_a_loop_is_inside_it(self):
        steps = [{"id": "a", "wait": 1}, {"id": "b", "wait": 1}, {"id": "c", "wait": 1}]
        flow = [{"repeat": ["a", "b", "c"], "times": 2}, {"if": {"value": "{{a.X}}", "is": "empty"}, "then": ["b"]}]
        tree = plan_tree.tree(self.scenario(steps, flow))
        self.assertEqual([n["type"] for n in tree["steps"]], ["loop"])
        self.assertEqual([n["type"] for n in tree["steps"][0]["children"]], ["step", "if", "step"])


class Matrix(unittest.TestCase):
    def test_the_environments_of_a_matrix_are_checked(self):
        self.assertIsNone(matrix_environments(None))
        self.assertIsNone(matrix_environments([]))
        self.assertEqual(matrix_environments([" QA ", "UAT", "QA"]), ["QA", "UAT"])
        for bad in ("QA", [1], [""], ["x" * 101], {"a": 1}):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                matrix_environments(bad)

    def test_the_rows_of_a_matrix_are_checked(self):
        self.assertIsNone(matrix_rows(None))
        self.assertEqual(matrix_rows([2, 1, 2]), [2, 1])
        for bad in ("1", [0], [True], ["1"], [1.5]):
            with self.subTest(bad=bad), self.assertRaises(ApiError):
                matrix_rows(bad)

    def test_the_matrix_is_environments_times_rows_in_the_order_given_and_is_capped(self):
        self.assertEqual(matrix_cells(["QA", "UAT"], [1, 2], 25), [("QA", 1), ("QA", 2), ("UAT", 1), ("UAT", 2)])
        self.assertEqual(matrix_cells(["QA", "UAT"], None, 25), [("QA", None), ("UAT", None)])
        self.assertEqual(matrix_cells(None, [3], 25), [(None, 3)])
        self.assertEqual(len(matrix_cells([f"E{n}" for n in range(5)], [1, 2, 3, 4, 5], 25)), 25)
        with self.assertRaises(ApiError) as caught:
            matrix_cells([f"E{n}" for n in range(6)], [1, 2, 3, 4, 5], 25)
        self.assertIn("at most 25 runs", str(caught.exception.args[0]))
        self.assertIn("6 environment(s) x 5 data row(s) is 30", str(caught.exception.args[0]))
        self.assertEqual((matrix_limit({}), matrix_limit({"MATRIX_MAX_RUNS": 4}), matrix_limit({"MATRIX_MAX_RUNS": 0}),
                          matrix_limit({"MATRIX_MAX_RUNS": "9"})), (25, 4, 25, 25))


class PortalBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-matrix-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fw_root = pw.make_playwright(self.tmp)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(fw_root)}}}))
        for folder in ("Scenarios", "Test Data", "Results"):
            (self.tmp / folder).mkdir(exist_ok=True)
        repo = helpers.temp_repo()
        self.repo = repo.__enter__().repo
        self.addCleanup(repo.__exit__, None, None, None)
        self.base, self.platform = make_server(self, self.tmp)
        self.addCleanup(e2e_config.use_project, e2e_config.PROJECT)
        (self.tmp / "Scenarios" / "Tree.json").write_text(json.dumps({"name": "Tree", "steps": STEPS, "flow": FLOW}),
                                                          encoding="utf-8")

    def call(self, path, body=None):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                         method="POST" if body is not None else "GET",
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def finished(self, job):
        end = time.monotonic() + 120
        while time.monotonic() < end:
            status, j = self.call(f"/api/e2e/jobs/{job}")
            if j["status"] != "RUNNING":
                return j
            time.sleep(0.4)
        self.fail("the run did not finish")


class Environments(PortalBase):
    """The project has the environments QA and UAT (its common data) and a data sheet of three rows for Plain."""
    def setUp(self):
        super().setUp()
        from e2e import datasheet
        fw = self.tmp / "Pw-Framework"
        datasheet.write_sheet(fw / "Test Data" / "Common Test Data.xlsx", [{"Environment": "QA"}, {"Environment": "UAT"}])
        datasheet.write_sheet(self.tmp / "Test Data" / "Plain.json", [{"Name": "a"}, {"Name": "b"}, {"Name": "c"}],
                              ["Name"])
        (self.tmp / "Scenarios" / "Plain.json").write_text(
            json.dumps({"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}), encoding="utf-8")

    def put(self, name, body):
        request = urllib.request.Request(f"{self.base}/api/e2e/scenarios/{name}", data=json.dumps(body).encode(),
                                         method="PUT", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def finished(self, job):
        end = time.monotonic() + 120
        while time.monotonic() < end:
            status, j = self.call(f"/api/e2e/jobs/{job}")
            if j["status"] != "RUNNING":
                return j
            time.sleep(0.4)
        self.fail("the run did not finish")

    def saved_step(self, name, index):
        return json.loads((self.tmp / "Scenarios" / f"{name}.json").read_text(encoding="utf-8"))["steps"][index]

    def test_the_environments_are_those_of_the_projects_common_data(self):
        status, found = self.call("/api/e2e/environments")
        self.assertEqual([e["name"] for e in found["environments"]], ["QA", "UAT"])

    def test_the_preview_shows_each_step_with_its_environment_and_what_the_planner_says_of_it(self):
        status, tree = self.call("/api/e2e/scenarios/Plain/preview?environment=UAT&row=2")
        self.assertEqual(status, 200, tree)
        self.assertEqual((tree["row"], tree["rows"], tree["environment"], tree["matrix_limit"]), (2, 3, "UAT", 25))
        step = tree["steps"][0]
        self.assertEqual((step["id"], step["environment"], step["environment_own"]), ("pause", "UAT", False))
        for key in ("columns", "errors", "warnings", "produces"):
            self.assertIn(key, step, "from the planner a run uses")
        self.assertEqual((tree["errors"], tree["warnings"], tree["left_out"]), (0, 0, []))
        status, tree = self.call("/api/e2e/scenarios/Plain/preview?row=9")
        self.assertEqual(status, 200)
        self.assertIn("row 9", tree["problem"])
        self.assertEqual(self.call("/api/e2e/scenarios/Plain/preview?row=x")[0], 400)

    def test_the_preview_lists_what_the_run_leaves_out_and_a_steps_own_environment(self):
        status, tree = self.call("/api/e2e/scenarios/Tree/preview")
        self.assertEqual(status, 200, tree)
        self.assertEqual(tree["left_out"], ["tidy"])
        call = tree["steps"][1]
        self.assertEqual((call["id"], call["environment"], call["environment_own"]), ("call", "QA", True))
        self.assertIsInstance(call["warnings"], list)

    def test_the_preview_never_shows_a_secret_columns_value(self):
        from e2e import datasheet
        datasheet.write_sheet(self.tmp / "Test Data" / "Sec.json",
                              [{"Name": "a", "Password": "pw-value-never-shown"}], ["Name", "Password"])
        (self.tmp / "Scenarios" / "Sec.json").write_text(json.dumps({"name": "Sec", "steps": [
            {"id": "call", "api": {"url": "http://127.0.0.1:9/x?p={{Password}}",
                                   "body": {"user": "{{Name}}", "pass": "{{Password}}"}}}]}), encoding="utf-8")
        status, tree = self.call("/api/e2e/scenarios/Sec/preview?row=1")
        self.assertEqual(status, 200, tree)
        self.assertNotIn("pw-value-never-shown", json.dumps(tree))

    def test_the_preview_is_read_only_nothing_is_run_or_written(self):
        before = sorted(str(p) for p in self.tmp.rglob("*") if p.is_file())
        self.call("/api/e2e/scenarios/Tree/preview?environment=QA")
        self.assertEqual(sorted(str(p) for p in self.tmp.rglob("*") if p.is_file()), before)
        self.assertEqual(list((self.tmp / "Results").iterdir()), [])

    def test_a_step_may_name_a_known_environment_and_an_unknown_one_is_refused_on_save(self):
        from e2e.server import to_items
        content = {"name": "Plain", "steps": [{"id": "pause", "wait": 0.05},
                                              {"id": "call", "api": {"url": "http://127.0.0.1:9/x"}, "environment": "UAT"}]}
        scenario = {"name": "Plain", "items": to_items(content)}
        status, out = self.put("Plain", {"scenario": scenario})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.saved_step("Plain", 1)["environment"], "UAT")
        scenario["items"][1]["environment"] = "Production"
        status, out = self.put("Plain", {"scenario": scenario})
        self.assertEqual(status, 422)
        self.assertIn("step 'call' runs in environment 'Production', which this project does not have", json.dumps(out))
        self.assertIn("QA, UAT", json.dumps(out))
        self.assertEqual(self.saved_step("Plain", 1)["environment"], "UAT", "the saved scenario is as it was")

    def test_a_run_refuses_a_scenario_whose_step_names_an_unknown_environment(self):
        scenario = {"name": "Odd", "steps": [{"id": "call", "api": {"url": "http://127.0.0.1:9/x"}, "environment": "Nowhere"}]}
        (self.tmp / "Scenarios" / "Odd.json").write_text(json.dumps(scenario), encoding="utf-8")
        status, out = self.call("/api/e2e/scenarios/Odd/run", {"mode": "dry"})
        self.assertEqual(status, 422)
        self.assertIn("'Nowhere'", json.dumps(out))
        self.assertEqual(list((self.tmp / "Results").iterdir()), [])

    def test_a_matrix_over_environments_and_rows_is_one_run_for_each_combination(self):
        status, out = self.call("/api/e2e/scenarios/Plain/run",
                                {"mode": "dry", "environments": ["QA", "UAT"], "matrix_rows": [1, 3]})
        self.assertEqual(status, 200, out)
        self.assertEqual([(e["environment"], e["row"]) for e in out["matrix"]],
                         [("QA", 1), ("QA", 3), ("UAT", 1), ("UAT", 3)])
        self.assertEqual((out["environments"], out["rows"]), (["QA", "UAT"], [1, 3]))
        self.assertEqual(len({e["job"] for e in out["matrix"]}), 4)
        for entry in out["matrix"]:
            self.assertEqual(self.finished(entry["job"])["status"], "PASS")
            summary = json.loads((Path(entry["results"]) / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["environment"], entry["environment"])

    def test_rows_alone_make_a_matrix_too_and_a_matrix_above_the_cap_starts_nothing(self):
        status, out = self.call("/api/e2e/scenarios/Plain/run", {"mode": "dry", "matrix_rows": [1, 2]})
        self.assertEqual((status, [(e["environment"], e["row"]) for e in out["matrix"]]), (200, [("", 1), ("", 2)]))
        for entry in out["matrix"]:
            self.finished(entry["job"])
        before = sorted(p.name for p in (self.tmp / "Results").iterdir())
        (self.tmp / "config.json").write_text(json.dumps({"MATRIX_MAX_RUNS": 3}), encoding="utf-8")
        status, out = self.call("/api/e2e/scenarios/Plain/run",
                                {"mode": "dry", "environments": ["QA", "UAT"], "matrix_rows": [1, 2]})
        self.assertEqual(status, 400)
        self.assertIn("at most 3 runs", json.dumps(out))
        self.assertIn("2 environment(s) x 2 data row(s) is 4", json.dumps(out))
        self.assertEqual(sorted(p.name for p in (self.tmp / "Results").iterdir()), before, "no run started")


class Portal(PortalBase):
    def test_the_preview_route_gives_the_tree_of_the_saved_scenario(self):
        status, tree = self.call("/api/e2e/scenarios/Tree/preview?environment=UAT")
        self.assertEqual(status, 200)
        self.assertEqual([n["type"] for n in tree["steps"]], ["step", "step", "if", "loop"])
        self.assertEqual(tree["environment"], "UAT")
        self.assertEqual(self.call("/api/e2e/scenarios/Nope/preview")[0], 404)

    def test_a_matrix_run_starts_one_run_for_each_environment_and_each_has_its_own_result(self):
        simple = {"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}
        (self.tmp / "Scenarios" / "Plain.json").write_text(json.dumps(simple), encoding="utf-8")
        status, out = self.call("/api/e2e/scenarios/Plain/run", {"mode": "dry", "environments": ["QA", "UAT"]})
        self.assertEqual(status, 200, out)
        self.assertEqual([e["environment"] for e in out["matrix"]], ["QA", "UAT"])
        jobs = [e["job"] for e in out["matrix"]]
        self.assertEqual(len(set(jobs)), 2)
        self.assertEqual(len({e["results"] for e in out["matrix"]}), 2, "a result folder of its own")
        for entry in out["matrix"]:
            self.assertEqual(self.finished(entry["job"])["status"], "PASS")
            summary = json.loads((Path(entry["results"]) / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["environment"], entry["environment"])

    def test_a_run_without_a_list_is_one_run_as_before_and_a_bad_list_is_refused(self):
        simple = {"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}
        (self.tmp / "Scenarios" / "Plain.json").write_text(json.dumps(simple), encoding="utf-8")
        status, out = self.call("/api/e2e/scenarios/Plain/run", {"mode": "dry", "environments": []})
        self.assertEqual((status, "matrix" in out, bool(out.get("job"))), (200, False, True))
        self.finished(out["job"])
        for bad in ("QA", [7], [f"E{n}" for n in range(26)]):
            self.assertEqual(self.call("/api/e2e/scenarios/Plain/run", {"mode": "dry", "environments": bad})[0], 400)

    def test_an_unexpected_fault_in_one_combination_does_not_hide_the_others(self):
        from unittest import mock
        simple = {"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}
        (self.tmp / "Scenarios" / "Plain.json").write_text(json.dumps(simple), encoding="utf-8")
        bridge = self.platform.e2e
        real, calls = bridge.run, []

        def run(name, body, actor="local", approved=False):
            calls.append(body.get("environment"))
            if len(calls) == 1:
                raise RuntimeError("disk full")
            return real(name, body, actor=actor, approved=approved)
        with mock.patch.object(bridge, "run", run):
            status, out = self.call("/api/e2e/scenarios/Plain/run", {"mode": "dry", "environments": ["QA", "UAT"]})
        self.assertEqual(status, 200, out)
        self.assertEqual([e["environment"] for e in out["matrix"]], ["QA", "UAT"])
        self.assertIn("could not start: RuntimeError", out["matrix"][0]["error"])
        self.assertTrue(out["matrix"][1]["job"], "the next combination still started")
        self.finished(out["matrix"][1]["job"])

    def test_a_run_that_cannot_start_is_said_in_its_entry_and_does_not_stop_the_others(self):
        # the second environment's run is refused: nothing to run there (a missing secret in the check)
        broken = {"name": "Needs", "steps": [{"id": "call", "api": {"url": "http://127.0.0.1:9/{{secret:Matrix Not Set}}"}}]}
        (self.tmp / "Scenarios" / "Needs.json").write_text(json.dumps(broken), encoding="utf-8")
        status, out = self.call("/api/e2e/scenarios/Needs/run", {"mode": "run", "environments": ["QA", "UAT"]})
        self.assertEqual(status, 200, out)
        self.assertEqual([bool(e.get("job")) for e in out["matrix"]], [False, False])
        self.assertTrue(all(e.get("error") for e in out["matrix"]), out)
        self.assertIsNone(out["job"])


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class PageTabs(PortalBase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def page(self, tab):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.route("**/api/e2e/environments", lambda route: route.fulfill(
            content_type="application/json", body=json.dumps({"environments": [
                {"name": "QA", "frameworks": ["Pw"]}, {"name": "UAT", "frameworks": ["Pw"]}]})))
        page.goto(f"{self.base}/#/asb/scenario/{self.name}/{tab}")
        return page

    name = "Tree"

    def test_the_plan_tab_shows_the_tree_with_its_branch_loop_and_environments(self):
        page = self.page("plan")
        page.wait_for_selector("[data-pstep]", timeout=20000)
        self.assertEqual(page.locator("[data-pif]").count(), 1)
        self.assertEqual(page.locator("[data-ploop]").count(), 1)
        self.assertIn("If {{call.Status}} equals Done", page.locator("[data-pif]").inner_text())
        self.assertIn("Repeat 3 times", page.locator("[data-ploop]").inner_text())
        self.assertIn("QA", page.locator('[data-pstep="call"] [data-env]').inner_text())
        self.assertIn("its own", page.locator('[data-pstep="call"] [data-env]').inner_text())
        self.assertEqual(page.locator('[data-pstep="setup"] [data-env]').count(), 0, "no environment chosen: none to show")
        page.select_option("[data-planenv]", "UAT")
        page.wait_for_function("() => document.querySelector('[data-pstep=\"setup\"] [data-env]')")
        self.assertIn("UAT", page.locator('[data-pstep="setup"] [data-env]').inner_text())
        self.assertIn("QA", page.locator('[data-pstep="call"] [data-env]').inner_text(), "its own stays")
        self.assertIn("left out", page.locator('[data-pstep="tidy"]').inner_text())
        # the planner's view for a data row: its summary line and what it says of each step
        self.assertIn("Data row 1 of 1", page.locator("[data-psummary]").inner_text())
        self.assertIn("left out of the run: tidy", page.locator("[data-psummary]").inner_text())
        page.fill("[data-planrow]", "7")
        page.dispatch_event("[data-planrow]", "change")
        page.wait_for_selector("[data-pproblem]", timeout=20000)
        self.assertIn("row 7", page.locator("[data-pproblem]").inner_text())

    def test_the_run_tab_runs_the_scenario_in_each_ticked_environment(self):
        (self.tmp / "Scenarios" / "Plain.json").write_text(
            json.dumps({"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}), encoding="utf-8")
        self.name = "Plain"
        from e2e import datasheet
        datasheet.write_sheet(self.tmp / "Test Data" / "Plain.json", [{"Name": "a"}, {"Name": "b"}], ["Name"])
        page = self.page("run")
        page.wait_for_selector('[data-matrix="QA"]', state="attached", timeout=20000)
        page.locator("[data-matrix-box] summary").click()
        page.check('[data-matrix="QA"]')
        page.check('[data-matrix="UAT"]')
        page.fill("[data-matrix-rows]", "1, 2")
        page.click('[data-run="dry"]')
        page.wait_for_selector("[data-matrix-grid]", timeout=30000)
        text = page.locator("[data-matrix-grid]").inner_text()
        for word in ("QA", "UAT", "Row 1", "Row 2"):
            self.assertIn(word, text)
        self.assertEqual(page.locator("[data-matrix-grid] tbody td").count(), 4, "an environment x row grid")
        # each cell ends with its run's result, linking to that run
        page.wait_for_function("() => [...document.querySelectorAll('[data-matrix-grid] td')].every(td => /PASS/.test(td.textContent))",
                               timeout=90000)
        links = page.locator("[data-cell-link]")
        self.assertEqual(links.count(), 4)
        self.assertEqual(len({links.nth(n).get_attribute("href") for n in range(4)}), 4, "a run of its own each")
        self.assertIn("#/asb/runs/", links.nth(0).get_attribute("href"))
        runs = sorted((self.tmp / "Results").glob("Plain-*"))
        self.assertEqual(sorted(json.loads((r / "run.json").read_text(encoding="utf-8"))["environment"] for r in runs),
                         ["QA", "QA", "UAT", "UAT"])

    def test_the_environment_of_a_step_is_set_on_the_page_for_a_framework_step_too(self):
        (self.tmp / "Scenarios" / "Plain.json").write_text(
            json.dumps({"name": "Plain", "steps": [{"id": "pause", "wait": 0.05}]}), encoding="utf-8")
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(f"{self.base}/#/asb/scenario/Plain/steps")
        page.wait_for_selector(".scstep", timeout=20000)
        self.add_api_with_environment(page)

    def add_api_with_environment(self, page):
        box = page.locator('[data-kindbox="api"]')
        box.locator("summary").click()
        box.locator('[data-f="url"]').fill("http://127.0.0.1:9/x")
        box.locator('[data-f="environment"]').fill("QA")
        box.locator("[data-addkind]").click()
        page.wait_for_function("() => document.querySelectorAll('.scstep').length > 1")
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('[data-save]').disabled")
        saved = json.loads((self.tmp / "Scenarios" / "Plain.json").read_text(encoding="utf-8"))["steps"][-1]
        self.assertEqual((saved["api"]["url"], saved["environment"]), ("http://127.0.0.1:9/x", "QA"))
        page.locator(".scstep").nth(1).click()
        panel = page.locator('[data-kpanel] [data-f="environment"]')
        panel.fill("UAT")
        panel.dispatch_event("change")
        page.wait_for_function("() => document.querySelector('[data-save]') && !document.querySelector('[data-save]').disabled")
        page.click("[data-save]")
        page.wait_for_function("() => document.querySelector('[data-save]').disabled")
        saved = json.loads((self.tmp / "Scenarios" / "Plain.json").read_text(encoding="utf-8"))["steps"][-1]
        self.assertEqual(saved["environment"], "UAT")


if __name__ == "__main__":
    unittest.main()
