"""Automation Scenario Builder: Playwright steps (e2e/playwright.py) - reading a spec, the Library, the plan of a step's
data, the JSON report as an output.xml, and real scenario runs: a Playwright framework made in a temporary folder
(the generated tests' support files, agent/src/script_support/ts/webCommon.ts and capture.ts; node_modules linked from
a Playwright framework of the workspace), alone and with a Robot step after it.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_playwright -v

The runs need node and a node_modules with @playwright/test and exceljs: E2E_PLAYWRIGHT_MODULES, else the first one
found next to this repository (two folders deep); they skip without it. No browser is started.
"""
import base64
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_engine as engine  # noqa: E402  (sets E2E_PROJECT, the platform on sys.path)

from e2e import datasheet, families, playwright  # noqa: E402
from e2e import workbook as wb  # noqa: E402
from e2e.config import load_frameworks, load_scenario  # noqa: E402
from e2e.runner import Runner, plan_scenario  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e" / "robot"))
import ExecutionReport  # noqa: E402  (the execution report, as the runner runs it)

REPO = Path(__file__).resolve().parents[3]
SUPPORT = REPO / "agent" / "src" / "script_support" / "ts"
CONFIG = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}

ORDER_SPEC = """import { test } from "@playwright/test";
import { data, setData } from "../support/webCommon";
import { step } from "../support/capture";

test("Place order", async () => {
  const page: any = {};
  const values = await data("Order");
  const product = values["Product"] ?? "";
  const quantity = values["Quantity"] ?? "";
  await step(page, "2", "Verify Product", async () => product);
  let readOrderNumber = await step(page, "3", "Read Order Number", async () => `ORD-${product}-${quantity}`);
  setData("Total", String(Number(quantity) * 10));
});

test("Browse only", async () => {
  // a second test of the spec, not run by the scenario
});
"""

CHECK_SPEC = """import { test, expect } from "@playwright/test";
import { data } from "../support/webCommon";
import { step } from "../support/capture";

test("Check order", async () => {
  const page: any = {};
  const values = await data("Check");
  await step(page, "1", "Check Order Number", async () => {
    expect(values["Order Number"]).toBe(values["Expected Order"]);
  });
});
"""

PW_CONFIG = """import { defineConfig } from "@playwright/test";
export default defineConfig({ testDir: "tests", outputDir: "results", workers: 1, reporter: [["list"]] });
"""


def node_modules():
    """A node_modules with @playwright/test and exceljs: E2E_PLAYWRIGHT_MODULES, else one next to the repository."""
    given = os.environ.get("E2E_PLAYWRIGHT_MODULES")
    candidates = [Path(given)] if given else []
    for ancestor in REPO.parents:
        try:
            for child in sorted(p for p in ancestor.iterdir() if p.is_dir() and not p.name.startswith(".")):
                candidates.append(child / "node_modules")
                candidates += [g / "node_modules" for g in sorted(child.iterdir()) if g.is_dir()]
        except OSError:
            continue
        if any((c / "@playwright" / "test" / "cli.js").is_file() for c in candidates):
            break
    for candidate in candidates:
        if (candidate / "@playwright" / "test" / "cli.js").is_file() and (candidate / "exceljs").is_dir():
            return candidate
    return None


def link(target, source):
    """target -> source: a junction on Windows (no rights needed), else a symbolic link."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(source), str(target))
    else:
        os.symlink(source, target, target_is_directory=True)


def make_playwright(root, modules=None):
    """The framework Pw in root: Apps/shop (app.json, Data/Order.xlsx, Data/Check.xlsx) and its playwright-ts tests."""
    fw = root / "Pw-Framework"
    app = fw / "Apps" / "shop"
    tests = app / "playwright-ts" / "tests"
    tests.mkdir(parents=True)
    (app / "app.json").write_text("{}", encoding="utf-8")
    (app / "playwright-ts" / "support").mkdir()
    for source in SUPPORT.glob("*.ts"):               # the support files, as the publisher writes them
        if source.name != "playwright.config.ts":
            shutil.copy2(source, app / "playwright-ts" / "support" / source.name)
    (app / "playwright-ts" / "playwright.config.ts").write_text(PW_CONFIG, encoding="utf-8")
    (tests / "Order.spec.ts").write_text(ORDER_SPEC, encoding="utf-8")
    (tests / "Check.spec.ts").write_text(CHECK_SPEC, encoding="utf-8")
    (fw / "package.json").write_text(json.dumps({"devDependencies": {"@playwright/test": "*"}}), encoding="utf-8")
    datasheet.write_sheet(app / "Data" / "Order.xlsx", [{"Product": "Hats", "Quantity": "1"}])
    datasheet.write_sheet(app / "Data" / "Check.xlsx", [{"Order Number": "OLD", "Expected Order": "?"}])
    if modules:
        link(fw / "node_modules", modules)
    return fw


class Units(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-pw-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fw_root = make_playwright(self.tmp)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(self.fw_root)}}}))
        self.frameworks = load_frameworks(self.tmp / "frameworks.json")

    def test_the_browser_the_run_options_ask_for(self):
        # the Run tab's Headed is -v HEADLESS:False; nothing said: the test's own choice (None)
        self.assertIsNone(playwright.headed([]))
        self.assertIsNone(playwright.headed(["--loglevel", "DEBUG", "-v", "ENV:QA"]))
        self.assertTrue(playwright.headed(["-v", "HEADLESS:False"]))
        self.assertTrue(playwright.headed(["--variable", "headless:no"]))
        self.assertFalse(playwright.headed(["--variable=HEADLESS:True"]))
        self.assertFalse(playwright.headed(["-v", "HEADLESS:False", "-v", "HEADLESS:True"]), "the last one wins")

    def test_a_spec_what_it_runs_reads_and_produces(self):
        spec = playwright.read_spec(self.fw_root / "Apps/shop/playwright-ts/tests/Order.spec.ts")
        self.assertEqual(spec.tests, ["Place order", "Browse only"])
        self.assertEqual(spec.data_name, "Order")
        self.assertEqual(list(spec.reads), ["Product", "Quantity"])
        self.assertEqual(spec.values["Read Order Number"], "Order Number", "an assigned step's value")
        self.assertNotIn("Verify Product", spec.values, "a step whose value is not kept is no output")
        self.assertEqual(list(spec.writes), ["Order Number", "Total"])
        self.assertEqual(playwright.value_name("Get Account Id"), "Account Id")
        self.assertEqual(playwright.value_name("Order Number"), "Order Number")

    def test_the_framework_type_and_the_library(self):
        self.assertEqual(self.frameworks["Pw"].kind, "playwright", "found from its package.json")
        items, messages = wb.catalog_items(self.frameworks)
        self.assertEqual(messages, [])
        names = [i["name"] for i in items]
        self.assertIn("Apps/shop/playwright-ts/tests/Order.spec.ts :: Place order", names)
        order = next(i for i in items if i["name"].endswith(":: Place order"))
        self.assertEqual((order["file"], order["reads"], order["writes"], order["components"]),
                         ("Apps/shop/playwright-ts/tests/Order.spec.ts", ["Product", "Quantity"],
                          ["Order Number", "Total"], []))

    def test_a_step_saved_from_the_builder_keeps_its_spec_file(self):
        fields = {"Scenario Name": "S", "Description": "", "Tags": "", "Stop On Failure": "Yes",
                  "Scenario Data": "", "Shared": ""}
        rows = [{"Step ID": "order", "Framework": "Pw", "Type": "Test", "_row": 0,
                 "Test / Keyword": "Apps/shop/playwright-ts/tests/Order.spec.ts :: Place order"}]
        content, _ = wb.builder_to_scenario(fields, rows)
        self.assertEqual(content["steps"][0]["test"], "Apps/shop/playwright-ts/tests/Order.spec.ts")
        self.assertEqual(content["steps"][0]["tests"], ["Place order"])

    def test_the_plan_of_a_playwright_step(self):
        path = engine.write_scenario(self.tmp, "plan", {"name": "plan", "data": {"Product": "Boots"}, "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]},
            {"id": "check", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Check.spec.ts",
             "data": {"Expected Order": "ORD-{{scenario.Product}}-1"}}]})
        _, _, plans = plan_scenario(load_scenario(path, self.frameworks), self.frameworks, CONFIG)
        order, check = plans
        self.assertEqual((order.errors, check.errors), ([], []))
        self.assertEqual(order.columns, ["Product", "Quantity", "Order Number", "Total"],
                         "no Environment / Identifier: the test's sheet has none")
        self.assertEqual((order.sheet["Product"], order.sources["Product"]), ("Boots", "scenario data"))
        self.assertEqual((order.sheet["Quantity"], order.sources["Quantity"]), ("1", "test data sheet"))
        self.assertEqual(order.outputs, ["Order Number", "Total"])
        self.assertIn("order", check.sources["Order Number"], "the value the order step produces")
        self.assertEqual(check.tests, ["Check order"])

    def test_the_data_flow_lists_every_column_a_playwright_step_reads(self):
        """BUG-40: a Playwright step's sheet has no Environment / Identifier, so none of its columns is skipped."""
        from e2e import workbook
        content = {"name": "flow", "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]}]}
        fields, rows, _ = workbook.scenario_to_builder(content)
        for n, row in enumerate(rows, 1):
            row.setdefault("_row", n)
        needs = workbook.state_of(fields, rows, self.frameworks, CONFIG)["Needs"][1]
        items = {n["Item"] for n in needs if n["Kind"] == "data" and n["Step ID"] == "order"}
        self.assertTrue({"Product", "Quantity"} <= items, items)

    def test_wrong_steps_are_named(self):
        for step, message in (
                ({"framework": "Pw", "keyword": "Place Order"}, "runs tests of a spec file"),
                ({"framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
                  "skip": {"Place order": [1]}}, "runs tests of a spec file")):
            path = engine.write_scenario(self.tmp, "bad", {"name": "bad", "steps": [step]})
            with self.assertRaises(engine.ConfigError) as error:
                load_scenario(path, self.frameworks)
            self.assertIn(message, str(error.exception))
        path = engine.write_scenario(self.tmp, "nope", {"name": "nope", "steps": [
            {"framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts", "tests": ["Nope"]}]})
        _, _, [plan] = plan_scenario(load_scenario(path, self.frameworks), self.frameworks, CONFIG)
        self.assertIn("has no test 'Nope'", plan.errors[0])

    def test_a_chosen_test_is_run_alone_not_every_test_ending_like_it(self):
        """BUG-48: choosing "Login" does not also run "Admin Login" - the test is chosen by its line."""
        spec = self.fw_root / "Apps/shop/playwright-ts/tests/Auth.spec.ts"
        spec.write_text('import { test } from "@playwright/test";\n\ntest("Admin Login", async () => {});\n\n'
                        'test("Login", async () => {});\n', encoding="utf-8")
        path = engine.write_scenario(self.tmp, "auth", {"name": "auth", "steps": [
            {"framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Auth.spec.ts", "tests": ["Login"]}]})
        _, _, [plan] = plan_scenario(load_scenario(path, self.frameworks), self.frameworks, CONFIG)
        from unittest import mock
        with mock.patch.object(playwright, "cli_of", return_value=Path("cli.js")):     # the command only
            parts, _ = playwright.command(plan, self.tmp / "step", dryrun=True)
        chosen = [p for p in parts if "Auth" in p]
        self.assertEqual(len(chosen), 1)
        self.assertTrue(chosen[0].endswith(":5"), chosen)
        self.assertNotIn("--grep", parts)

    def test_a_failed_test_keeps_a_trace_by_default_and_the_setting_changes_it(self):    # GAP-66
        spec = self.fw_root / "Apps/shop/playwright-ts/tests/Trace.spec.ts"
        spec.write_text('import { test } from "@playwright/test";\n\ntest("Pay", async () => {});\n', encoding="utf-8")
        path = engine.write_scenario(self.tmp, "tr", {"name": "tr", "steps": [
            {"framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Trace.spec.ts"}]})
        _, _, [plan] = plan_scenario(load_scenario(path, self.frameworks), self.frameworks, CONFIG)
        from unittest import mock

        def parts_with(env):
            clean = {k: v for k, v in os.environ.items() if k != "QE_PLAYWRIGHT_TRACE"}
            with mock.patch.object(playwright, "cli_of", return_value=Path("cli.js")), \
                    mock.patch.dict(os.environ, {**clean, **env}, clear=True):
                return playwright.command(plan, self.tmp / "step")[0]
        parts = parts_with({})
        self.assertEqual(parts[parts.index("--trace") + 1], "retain-on-failure")
        self.assertEqual(parts_with({"QE_PLAYWRIGHT_TRACE": "on"})[-1], "on")
        self.assertNotIn("--trace", parts_with({"QE_PLAYWRIGHT_TRACE": "off"}))
        self.assertNotIn("--trace", parts_with({"QE_PLAYWRIGHT_TRACE": "bogus"}), "an unknown mode is not passed on")

    def test_the_failure_record_links_the_trace_of_the_failed_test(self):    # GAP-66
        trace = self.tmp / "artifacts" / "pay" / "trace.zip"
        trace.parent.mkdir(parents=True)
        trace.write_bytes(b"PK")
        report = {"suites": [{"title": "Order.spec.ts", "specs": [{"title": "Pay", "tests": [{"status": "unexpected",
                  "results": [{"status": "failed", "duration": 9, "error": {"message": "card declined"},
                               "attachments": [{"name": "trace", "contentType": "application/zip",
                                                "path": str(trace)}]}]}]}]}]}
        (self.tmp / "report.json").write_text(json.dumps(report), encoding="utf-8")
        found = playwright.first_failure(self.tmp / "report.json", self.tmp)
        self.assertEqual(found["trace"], "artifacts/pay/trace.zip")
        from e2e.runner import Runner
        from types import SimpleNamespace
        entry, said = {"reason": ""}, []
        runner = SimpleNamespace(run_dir=self.tmp, say=said.append)
        fw = SimpleNamespace(adapter=SimpleNamespace(first_failure=lambda output, step_dir: found))
        Runner._failure(runner, entry, self.tmp / "report.json", self.tmp, self.tmp, 1, fw)
        self.assertEqual(entry["trace"], "artifacts/pay/trace.zip", "the step's record names the file")

    def test_a_frameworks_own_data_keywords_name_its_values(self):
        """RUL-10: a framework whose frameworks.json gives its own read / write keywords: the plan's warning names its
        read call and the spec it is in, and the execution report is told its names."""
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {
            "path": str(self.fw_root), "keywords": {"read": "sheet", "write": "keep"}}}}))
        frameworks = load_frameworks(self.tmp / "frameworks.json")
        (self.fw_root / "Apps/shop/playwright-ts/tests/Coupon.spec.ts").write_text(
            'import { test } from "@playwright/test";\n\ntest("Use coupon", async () => {\n'
            '  const values = await sheet("Order");\n  const coupon = values["Coupon"] ?? "";\n'
            '  keep("Discount", coupon);\n});\n', encoding="utf-8")
        path = engine.write_scenario(self.tmp, "coupon", {"name": "coupon", "steps": [
            {"id": "coupon", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Coupon.spec.ts"}]})
        scenario = load_scenario(path, frameworks)
        _, _, [plan] = plan_scenario(scenario, frameworks, CONFIG)
        warning = next(w for w in plan.warnings if "'Coupon' has no value" in w)
        self.assertIn("(sheet in Coupon.spec.ts)", warning)
        self.assertNotIn("Get Data", " ".join(plan.warnings))
        runner = SimpleNamespace(scenario=scenario, frameworks=frameworks)
        self.assertEqual(Runner.data_keyword_args(runner), ["--read", "sheet", "--write", "keep"])
        runner.frameworks = self.frameworks                                      # the family's own names
        self.assertEqual(Runner.data_keyword_args(runner), ["--read", "data", "--write", "setData"])

    def test_a_json_report_as_an_output_xml(self):
        from robot.api import ExecutionResult
        shot = self.tmp / "shot.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n")
        report = {"suites": [{"title": "Order.spec.ts", "specs": [
            {"title": "Place order", "tests": [{"status": "expected", "results": [
                {"status": "passed", "duration": 1200, "startTime": "2026-11-19T10:00:00.000Z",
                 "steps": [{"title": "step 3: Read Order Number", "duration": 5}], "attachments": []}]}]},
            {"title": "Pay", "tests": [{"status": "unexpected", "results": [
                {"status": "failed", "duration": 900, "startTime": "2026-11-19T10:00:02.000Z",
                 "error": {"message": "\x1b[31mexpect(received).toBe(expected)\x1b[39m"},
                 "steps": [{"title": "step 1: Pay", "duration": 800, "error": {"message": "card declined"}}],
                 "attachments": [{"name": "screenshot", "contentType": "image/png", "path": str(shot)}]}]}]}]}]}
        (self.tmp / "report.json").write_text(json.dumps(report), encoding="utf-8")
        output, failed = playwright.to_output(self.tmp / "report.json", self.tmp / "output.xml", "01 order (Pw)",
                                              self.tmp / "Order.spec.ts", {"Order Number": "ORD-1"},
                                              write_keyword="keep")
        self.assertEqual(failed, 1)
        suite = ExecutionResult(str(output)).suite
        passed, paid = suite.tests
        self.assertEqual((passed.status, paid.status), ("PASS", "FAIL"))
        self.assertEqual(paid.message, "expect(received).toBe(expected)", "colour codes taken out")
        self.assertEqual([k.name for k in passed.body], ["step 3: Read Order Number", "keep"],
                         "a produced value is a call of the framework's write keyword, not a made-up Set Data")
        self.assertEqual(list(passed.body[1].args), ["Order Number", "ORD-1"])
        # the execution report, told the framework's write keyword (as the runner tells it), shows the value
        self.assertEqual(ExecutionReport.TestReport(passed, output.parent, write=("keep",)).outputs,
                         [("Order Number", "ORD-1", 1)])
        self.assertEqual(ExecutionReport.TestReport(passed, output.parent).outputs, [], "not a Set Data")
        shot_kw = paid.body[0].body[-1]
        self.assertEqual((shot_kw.name, list(shot_kw.args)), ("Take Screenshot", ["Screenshot at failure"]))
        self.assertIn("data:image/png;base64,", shot_kw.body[0].message, "on the failed step, embedded")


    def recorded_report(self, named=True, failed=True):
        """A JSON report whose test recorded its values (support/executionReport: reportInput, reportCheck,
        reportOutput) as the test's attachments, each naming the step it was made in (named) or not (older files)."""
        def record(entry, step=None, occurrence=1):
            if named and step:
                entry = {**entry, "step": step, "occurrence": occurrence}
            return {"name": "execution-report-data", "contentType": "application/json",
                    "body": base64.b64encode(json.dumps(entry).encode()).decode()}
        error = {"message": "Text 'Total 9' does not contain 'Total 10'"}
        steps = [{"title": "step 1: Open Shop", "duration": 5},
                 {"title": "step 2: Verify Total", "duration": 5},
                 {"title": "step 3: Verify Total", "duration": 5, **({"error": error} if failed else {})}]
        attachments = [
            record({"kind": "input", "values": {"Product": "Hats", "Password": "••••••••"},
                    "masked": ["Password"], "secrets": ["abc"], "source": "Order.xlsx", "row": "DEFAULT"}),
            record({"kind": "check", "field": "Text", "expected": "contains 'Total 9'", "actual": "Total 9",
                    "status": "PASS", "message": ""}, "step 2: Verify Total"),
            record({"kind": "output", "field": "Order Number", "value": "ORD-7", "before": None, "masked": False,
                    "secrets": []}, "step 2: Verify Total"),
            record({"kind": "check", "field": "Text", "expected": "contains 'Total 10'", "actual": "Total 9",
                    "status": "FAIL" if failed else "PASS", "message": ""}, "step 3: Verify Total")]
        report = {"suites": [{"title": "Order.spec.ts", "specs": [{"title": "Place order", "tests": [{
            "status": "unexpected" if failed else "expected", "results": [{
                "status": "failed" if failed else "passed", "duration": 30,
                "startTime": "2026-11-19T10:00:00.000Z", "steps": steps, "attachments": attachments,
                **({"errors": [error]} if failed else {})}]}]}]}]}
        (self.tmp / "report.json").write_text(json.dumps(report), encoding="utf-8")
        return self.tmp / "report.json"

    def recorded_test(self, **options):
        from robot.api import ExecutionResult
        output, _ = playwright.to_output(self.recorded_report(**options), self.tmp / "output.xml", "01 order (Pw)",
                                         self.tmp / "Order.spec.ts", {}, write_keyword="keep", read_keyword="sheet")
        test = ExecutionResult(str(output)).suite.tests[0]
        return test, ExecutionReport.TestReport(test, output.parent, read=("sheet",), write=("keep",))

    def test_a_playwright_steps_recorded_values_show_in_the_execution_report(self):
        # NEW-269: the Validation points of every Playwright step showed '-' for the value expected and found
        test, report = self.recorded_test()
        checks = {step["name"]: [(c["field"], c["expected"], c["actual"], c["status"]) for c in step["checks"]]
                  for step in report.steps}
        self.assertEqual(checks["step 2: Verify Total"], [("Text", "contains 'Total 9'", "Total 9", "PASS")])
        self.assertEqual(checks["step 3: Verify Total"], [("Text", "contains 'Total 10'", "Total 9", "FAIL")],
                         "the second step of the same title gets its own check, the failed one with both values")
        self.assertEqual(checks["step 1: Open Shop"], [])
        self.assertEqual(report.inputs, {"Product": "Hats", "Password": "••••••••"}, "Test data, read with the "
                         "framework's read keyword")
        self.assertEqual(report.shown("Password", report.inputs["Password"]), ("••••••••", True),
                         "a secret the test masked stays masked")
        self.assertEqual(report.outputs, [("Order Number", "ORD-7", 2)], "Data written, by the step that wrote it")
        page = ExecutionReport.render(report, "Playwright", "Shop")
        self.assertIn("Total 9", page)
        self.assertIn("contains &#x27;Total 10&#x27;", page)
        # the run's failure is still the step and its error, not the check recorded inside it
        failure = playwright.first_failure(self.tmp / "output.xml", self.tmp)
        self.assertEqual((failure["keyword"], failure["message"]),
                         ("step 3: Verify Total", "Text 'Total 9' does not contain 'Total 10'"))

    def test_a_test_made_into_an_output_twice_keeps_one_copy_of_its_records(self):
        test, _ = self.recorded_test(failed=False)
        before = len(list(playwright._all_keywords(test.body)))
        self.assertEqual(playwright.add_records(test, playwright.read_report(self.tmp / "report.json")["suites"][0]
                                                ["specs"][0]["tests"][0]["results"][-1]), 0)
        self.assertEqual(len(list(playwright._all_keywords(test.body))), before)

    def test_records_that_do_not_name_their_step_go_to_the_check_steps_in_order(self):
        # records of a support file older than NEW-269 (every run before it): placed by order when they fit
        _, report = self.recorded_test(named=False)
        checks = {step["name"]: [(c["expected"], c["actual"]) for c in step["checks"]] for step in report.steps}
        self.assertEqual(checks["step 2: Verify Total"], [("contains 'Total 9'", "Total 9")])
        self.assertEqual(checks["step 3: Verify Total"], [("contains 'Total 10'", "Total 9")])
        self.assertEqual(report.inputs["Product"], "Hats")

    def test_a_runs_report_made_again_fills_the_recorded_values_and_changes_nothing_else(self):
        # NEW-269: the runs made before the fix kept each step's JSON report: their report is made again from it,
        # nothing runs and only the report's pages are written
        import hashlib
        from robot.api import ExecutionResult
        from robot.result import Result, TestSuite as ResultSuite
        from e2e.runner import report_again
        run_dir = self.tmp / "Results" / "Shop-20261201-221912"
        step_dir = run_dir / "01 order"
        step_dir.mkdir(parents=True)
        report = json.loads(self.recorded_report(named=False, failed=False).read_text(encoding="utf-8"))
        result = report["suites"][0]["specs"][0]["tests"][0]["results"][0]
        records, result["attachments"] = result["attachments"], []
        (step_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")     # as the run read it
        playwright.to_output(step_dir / "report.json", step_dir / "output.xml", "01 order (Pw)", "Order.spec.ts", {})
        extra = {"kind": "input", "values": {"Card Ref": "Ref 7777"}, "masked": [], "secrets": []}
        result["attachments"] = records + [{"name": "execution-report-data", "contentType": "application/json",
                                            "body": base64.b64encode(json.dumps(extra).encode()).decode()}]
        (step_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")     # with what the test recorded
        merged = ResultSuite(name="Shop")
        merged.suites.append(ExecutionResult(str(step_dir / "output.xml")).suite)
        Result(suite=merged).save(str(run_dir / "output.xml"))
        (run_dir / "run.json").write_text(json.dumps({"scenario": "Shop", "rows": [{"row": 1, "steps": [
            {"id": "order", "framework": "Pw", "folder": str(step_dir), "status": "PASS",
             "data": {"Product": "Hats", "Card Ref": "Ref ${secret:run.0}"}}]}]}), encoding="utf-8")   # the run hid 7777 (NEW-313: where it stands alone)
        ExecutionReport.write_reports(run_dir / "output.xml", quiet=True, formats=["html"], read=("data",))
        [old_page] = (run_dir / "report").glob("*.html")
        self.assertNotIn("Total 9", old_page.read_text(encoding="utf-8"), "the run's own report had no values")

        def files():
            return {p.relative_to(run_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in run_dir.rglob("*") if p.is_file() and "report" not in p.relative_to(run_dir).parts[:1]}
        before = files()
        pages = report_again(run_dir, self.frameworks)
        self.assertEqual([p.resolve() for p in pages], [old_page.resolve()], "the same page, made again in its place")
        self.assertEqual(files(), before, "the run's own results are left as they were")
        page = old_page.read_text(encoding="utf-8")
        self.assertIn("contains &#x27;Total 10&#x27;", page)
        self.assertIn("Total 9", page)
        self.assertIn("••••••••", page, "the secret the test masked stays masked")
        self.assertNotIn("Ref 7777", page, "a value the run hid is hidden again")
        self.assertIn("Ref ${secret:run.0}", page)
        (run_dir / "run.json").unlink()
        with self.assertRaises(ValueError):
            report_again(run_dir, self.frameworks)                  # a run still going: its report comes at its end

    def test_a_report_whose_every_test_was_skipped(self):
        # BUG-79: such a step counted as passed; its JSON report and the output.xml it is made into both say it
        def report(*states):
            return {"suites": [{"title": "Order.spec.ts", "specs": [
                {"title": f"t{n}", "tests": [{"status": "skipped" if s in ("skipped", None) else "expected",
                                              "results": [{"status": s, "duration": 0}] if s else []}]}
                for n, s in enumerate(states)]}]}
        for states, want in ((("skipped", "skipped"), True), (("skipped", "passed"), False), ((), False),
                             (("skipped", None), True)):
            with self.subTest(states=states):
                (self.tmp / "report.json").write_text(json.dumps(report(*states)), encoding="utf-8")
                self.assertEqual(playwright.all_skipped(self.tmp / "report.json"), want)
                output, failed = playwright.to_output(self.tmp / "report.json", self.tmp / "output.xml", "01 (Pw)",
                                                      self.tmp / "Order.spec.ts")
                self.assertEqual(playwright.all_skipped(output), want)
                self.assertEqual(families.adapter("robot").all_skipped(output), want, "a Robot step's the same way")


class Runs(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.modules = node_modules()
        if cls.modules is None or not shutil.which("node"):
            raise unittest.SkipTest("no node, or no node_modules with @playwright/test and exceljs")
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-pw-run-"))
        cls.fw_root = make_playwright(cls.tmp, cls.modules)
        try:
            robot_frameworks = engine.make_frameworks(cls.tmp)
        except engine.ConfigError:                       # no scenario project with a frameworks.json
            robot_frameworks = None
        config = json.loads(robot_frameworks.read_text()) if robot_frameworks else {"frameworks": {}}
        config["frameworks"]["Pw"] = {"path": str(cls.fw_root)}
        (cls.tmp / "frameworks.json").write_text(json.dumps(config, indent=2))
        cls.frameworks = load_frameworks(cls.tmp / "frameworks.json")
        cls.robot = robot_frameworks is not None

    @classmethod
    def tearDownClass(cls):
        junction = cls.fw_root / "node_modules"
        if junction.exists():
            os.rmdir(junction) if os.name == "nt" else junction.unlink()      # the link, never what it points to
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_scenario(self, name, content, **options):
        scenario = load_scenario(engine.write_scenario(self.tmp, name, content), self.frameworks)
        out = engine.io.StringIO()
        rc, run_dir = Runner(scenario, self.frameworks, CONFIG, out=out, **options).run(self.tmp / "Results" / name)
        return rc, run_dir, json.loads((run_dir / "run.json").read_text(encoding="utf-8")), out.getvalue()

    def test_values_move_between_playwright_steps(self):
        rc, run_dir, summary, console = self.run_scenario("pw", {"name": "pw", "data": {"Product": "Boots"}, "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]},
            {"id": "check", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Check.spec.ts",
             "data": {"Expected Order": "ORD-{{scenario.Product}}-1"}}]})
        order, check = summary["rows"][0]["steps"]
        self.assertEqual((rc, order["status"], check["status"]), (0, "PASS", "PASS"), console)
        self.assertEqual(order["produced"], {"Order Number": "ORD-Boots-1", "Total": "10"})
        self.assertEqual(check["data"]["Order Number"], "ORD-Boots-1", "given by the order step")
        sheet = datasheet.read_rows(Path(order["folder"]) / "Data" / "Order.xlsx")
        self.assertEqual(sheet[0]["Product"], "Boots", "the step's own sheet, not the test's")
        self.assertEqual(datasheet.read_rows(self.fw_root / "Apps/shop/Data/Order.xlsx")[0]["Product"], "Hats",
                         "the test's sheet is left as it was")
        from robot.api import ExecutionResult
        merged = ExecutionResult(str(run_dir / "output.xml")).suite
        self.assertEqual([t.name for t in merged.all_tests], ["Place order", "Check order"], "one test of the spec")
        self.assertTrue((run_dir / "log.html").is_file())

    def test_the_checks_a_playwright_test_makes_show_their_values_in_the_scenario_report(self):
        # NEW-269: the support files record each check with the step it was made in (two steps of one title too;
        # a step named as a check that records none leaves nothing to place by order); the scenario's execution
        # report shows the value expected and the value found of each
        spec = self.fw_root / "Apps/shop/playwright-ts/tests/Verify.spec.ts"
        spec.write_text("""import { test } from "@playwright/test";
import { data, shouldContain } from "../support/webCommon";
import { step } from "../support/capture";

test("Verify order", async () => {
  const page: any = {};
  const values = await data("Order");
  await step(page, "1", "Verify Product", async () => shouldContain(async () => `Hat ${values["Product"]}`, "Hat", "Name"));
  await step(page, "2", "Verify Basket", async () => "ok");
  await step(page, "1", "Verify Product", async () => shouldContain(async () => `Size ${values["Quantity"]}`, "Size", "Size"));
});
""", encoding="utf-8")
        self.addCleanup(spec.unlink)
        rc, run_dir, summary, console = self.run_scenario("pw-checks", {"name": "pw-checks", "steps": [
            {"id": "verify", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Verify.spec.ts"}]})
        self.assertEqual((rc, summary["rows"][0]["steps"][0]["status"]), (0, "PASS"), console)
        from robot.api import ExecutionResult
        [test] = ExecutionResult(str(run_dir / "output.xml")).suite.all_tests
        report = ExecutionReport.TestReport(test, run_dir, read=("data",), write=("setData",))
        checks = [(s["name"], [(c["field"], c["expected"], c["actual"]) for c in s["checks"]]) for s in report.steps]
        self.assertEqual(checks, [("step 1: Verify Product", [("Name", "contains 'Hat'", "Hat Hats")]),
                                  ("step 2: Verify Basket", [("step 2: Verify Basket", "", "")]),
                                  ("step 1: Verify Product", [("Size", "contains 'Size'", "Size 1")])])
        self.assertEqual(report.inputs.get("Product"), "Hats", "Test data")
        page = next((run_dir / "report").glob("*.html")).read_text(encoding="utf-8")
        self.assertIn("Hat Hats", page)

    def test_a_failing_playwright_step_stops_the_scenario(self):
        rc, _, summary, console = self.run_scenario("pw-fail", {"name": "pw-fail", "data": {"Product": "Boots"}, "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]},
            {"id": "check", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Check.spec.ts",
             "data": {"Expected Order": "something else"}},
            {"id": "again", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]}]})
        statuses = [s["status"] for s in summary["rows"][0]["steps"]]
        self.assertEqual((rc, statuses), (2, ["PASS", "FAIL", "NOT RUN"]), console + "\n(rc: steps not passed)")
        # UX-19: the reason is what failed (the failing action and its message), not "1 test(s) failed"
        reason = summary["rows"][0]["steps"][1]["reason"]
        self.assertNotIn("test(s) failed", reason)
        self.assertIn("Check Order Number", reason)
        self.assertIn('Expected: "something else"', reason)
        self.assertEqual(summary["first_failure"]["no"], 2)

    def test_the_run_options_choose_the_browser(self):
        # a Playwright step gets QE_BROWSER from the run's options; without them its environment is left as it is
        seen = []

        def started(runner, command, cwd, env):
            seen.append(env.get("QE_BROWSER"))
            return 252                              # nothing run: no browser opens in a test
        content = {"name": "pw-browser", "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts"}]}
        with mock.patch.object(Runner, "_robot", started):
            for options in ([], ["-v", "HEADLESS:False"], ["--variable", "HEADLESS:True"]):
                self.run_scenario(f"pw-browser-{len(seen)}", content, robot_options=options)
            # the Run tab's Headed, ticked or not: the run's choice, over each test's own setting
            for browser in ("headless", "headed"):
                self.run_scenario(f"pw-browser-{len(seen)}", content, browser=browser)
        self.assertEqual(seen, [os.environ.get("QE_BROWSER"), "headed", "headless", "headless", "headed"])

    def test_a_headed_run_shows_the_robot_steps_browser_too(self):
        # headed: a Robot step gets HEADLESS:False (unless its options set HEADLESS); headless or none: its own
        if not self.robot:
            self.skipTest("no Robot framework data layer (a framework of E2E_PROJECT with the data layer)")
        commands = []

        def started(runner, command, cwd, env):
            commands.append(command)
            return 252
        content = {"name": "rb-browser", "steps": [{"id": "ship", "framework": "Beta", "test": "Tests/Ship.robot"}]}
        with mock.patch.object(Runner, "_robot", started):
            for n, (browser, options) in enumerate([(None, []), ("headless", []), ("headed", []),
                                                    ("headed", ["-v", "HEADLESS:True"])]):
                self.run_scenario(f"rb-browser-{n}", content, browser=browser, robot_options=options)
        said = [" ".join(c) for c in commands]
        self.assertEqual(["HEADLESS:False" in c for c in said], [False, False, True, False], said)

    def test_a_dry_run_lists_the_tests(self):
        rc, _, summary, console = self.run_scenario("pw-dry", {"name": "pw-dry", "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts"}]},
            dryrun=True)
        [step] = summary["rows"][0]["steps"]
        self.assertEqual((rc, step["status"]), (0, "PASS"), console)

    def test_a_robot_step_after_a_playwright_step(self):
        if not self.robot:
            self.skipTest("no Robot framework data layer (a framework of E2E_PROJECT with the data layer)")
        rc, run_dir, summary, console = self.run_scenario("mixed", {"name": "mixed", "data": {"Product": "Boots"},
                                                                    "steps": [
            {"id": "order", "framework": "Pw", "test": "Apps/shop/playwright-ts/tests/Order.spec.ts",
             "tests": ["Place order"]},
            {"id": "ship", "framework": "Beta", "test": "Tests/Ship.robot",
             "variables": {"EXPECTED_SHIPMENT": "SHIP-{{order.Order Number}}-UPS"}}]})
        order, ship = summary["rows"][0]["steps"]
        self.assertEqual((rc, order["status"], ship["status"]), (0, "PASS", "PASS"), console)
        self.assertEqual(ship["data"]["Order Number"], "ORD-Boots-1")
        self.assertEqual(ship["produced"]["Shipment"], "SHIP-ORD-Boots-1-UPS")
        from robot.api import ExecutionResult
        self.assertEqual([t.name for t in ExecutionResult(str(run_dir / "output.xml")).suite.all_tests],
                         ["Place order", "Ship"], "both frameworks in one log")


if __name__ == "__main__":
    unittest.main()
