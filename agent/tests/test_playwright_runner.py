"""
The Playwright runner and capture (playwright_runner.py, playwright_capture.py, script_support/ts/capture.ts) and the
orchestrator's run stage for a test built as Playwright TypeScript: the spec runs itself, its steps and its failing
page are read as the Robot run's are, and no Robot Framework is needed to build, publish or run it.

The real-browser run needs node and a node_modules folder with Playwright Test and its browser, named by
QE_TEST_NODE_MODULES; without it that test is skipped.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import orchestrator  # noqa: E402
import playwright_capture  # noqa: E402
import playwright_runner as runner  # noqa: E402
import script_publisher  # noqa: E402

SUPPORT = Path(_SRC) / "script_support" / "ts"
PARTS = {"steps": [{"step": 1, "keyword": "Open"}, {"step": 2, "keyword": "Fill"}, {"step": 3, "keyword": None},
                   {"step": 4, "keyword": None, "task": "Pay"}, {"step": 5, "keyword": "Pay", "task": "Pay"},
                   {"step": 6, "keyword": "Later"}]}


def attempt(*steps, status="passed", error=None):
    """A Playwright JSON report of one test: steps [(title, error message or None)]."""

    return {"suites": [{"specs": [{"title": "the test", "tests": [{"status": "expected" if status == "passed"
                                                                    else "unexpected", "results": [{
        "status": status, "error": {"message": error} if error else None,
        "steps": [{"title": t, **({"error": {"message": e}} if e else {})} for t, e in steps]}]}]}]}]}


def read(report, parts=PARTS, mode="live"):
    folder = Path(tempfile.mkdtemp())
    try:
        (folder / "r.json").write_text(json.dumps(report), encoding="utf-8")
        (folder / "p.json").write_text(json.dumps(parts), encoding="utf-8")
        return runner.read(folder / "r.json", folder / "p.json", mode, "run.log")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class ReadingTheRun(unittest.TestCase):

    def test_a_passing_run_has_every_step_passed_and_a_comment_not_built(self):
        report = read(attempt(("step 1: Open", None), ("step 2: Fill", None), ("step 5: Pay", None),
                              ("step 6: Later", None)))
        self.assertEqual(report["result"], "PASS")
        self.assertIsNone(report["failure"])
        self.assertEqual([(s["step"], s["status"]) for s in report["steps"]],
                         [(1, "PASS"), (2, "PASS"), (3, "NOT BUILT"), (4, "PASS"), (5, "PASS"), (6, "PASS")])
        self.assertEqual(report["steps"][3]["in"], "Pay")

    def test_the_failing_step_is_the_failure_and_the_steps_after_it_did_not_run(self):
        report = read(attempt(("step 1: Open", None), ("step 2: Fill", "Error: waiting for locator('#x')\n  call log"),
                              status="failed", error="boom"))
        self.assertEqual(report["result"], "FAIL")
        self.assertEqual(report["failure"], {"test": "the test", "keyword": "Fill",
                                             "message": "Error: waiting for locator('#x') call log"})
        by = {s["step"]: s["status"] for s in report["steps"]}
        self.assertEqual((by[1], by[2], by[5], by[6]), ("PASS", "FAIL", "NOT RUN", "NOT RUN"))
        self.assertEqual(report["steps"][1]["at"], "keyword")

    FLOW_PARTS = {
        "keywords": [{"name": "Fill Form", "ops": [{"op": "call", "args": [{"text": t}]} for t in
                                                   ("Enter Name", "Pick Size", "Click Next", "Click Next")]}],
        "steps": [{"step": 1, "keyword": "Open"}, {"step": 2, "keyword": None, "task": "Fill Form"},
                  {"step": 3, "keyword": None, "task": "Fill Form"}, {"step": 4, "keyword": None, "task": "Fill Form"},
                  {"step": 5, "keyword": "Fill Form", "task": "Fill Form"}, {"step": 6, "keyword": "Later"}]}

    def flow_failure(self, frames):
        stack = "Error: boom\n" + "".join(f"    at {frame}\n" for frame in frames)
        return {"suites": [{"specs": [{"title": "the test", "tests": [{"status": "unexpected", "results": [{
            "status": "failed", "error": {"message": "boom", "stack": stack},
            "steps": [{"title": "step 1: Open"},
                      {"title": "step 5: Fill Form", "error": {"message": "boom", "stack": stack}}]}]}]}]}]}

    def test_a_failing_flow_names_the_step_whose_call_failed_inside_it(self):
        report = read(self.flow_failure([
            "ShopPage.selectOption (C:\\a b\\support\\basePage.ts:201:18)",
            "ShopPage.pickSize (C:\\a b\\pages\\methods\\ShopPage.ts:14:16)",
            "ShopPage.fillForm (C:\\a b\\pages\\methods\\ShopPage.ts:89:16)",
            "body (C:\\a b\\tests\\t.spec.ts:73:95)"]), parts=self.FLOW_PARTS)
        self.assertEqual([(s["step"], s["status"]) for s in report["steps"]],
                         [(1, "PASS"), (2, "PASS"), (3, "FAIL"), (4, "NOT RUN"), (5, "NOT RUN"), (6, "NOT RUN")])
        self.assertEqual((report["steps"][2]["call"], report["steps"][2]["at"]), ("Pick Size", "keyword"))
        self.assertNotIn("at", report["steps"][4])
        self.assertEqual(report["failure"]["keyword"], "Pick Size")

    def test_a_keyword_the_flow_calls_twice_is_told_apart_by_the_flows_lines(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        source = folder / "ShopPage.ts"
        source.write_text("export class ShopPage {\n  async clickNext() {}\n\n  /** Fill Form: a flow. */\n"
                          "  async fillForm(name: any, size: any) {\n    await this.enterName(name);\n"
                          "    await this.pickSize(size);\n    await this.clickNext();\n    await this.clickNext();\n"
                          "  }\n}\n", encoding="utf-8")
        report = read(self.flow_failure([f"ShopPage.clickNext ({source}:2:3)", f"ShopPage.fillForm ({source}:9:16)",
                                         "body (C:\\t.spec.ts:7:5)"]), parts=self.FLOW_PARTS)
        self.assertEqual([s["status"] for s in report["steps"][1:5]], ["PASS", "PASS", "PASS", "FAIL"])
        self.assertEqual(report["steps"][4]["call"], "Click Next")

    def test_a_flow_failure_the_stack_does_not_place_stays_on_the_whole_flow(self):
        report = read(self.flow_failure(["body (C:\\t.spec.ts:7:5)"]), parts=self.FLOW_PARTS)
        self.assertEqual([s["status"] for s in report["steps"][1:5]], ["FAIL"] * 4)
        self.assertEqual(report["failure"]["keyword"], "Fill Form")

    def test_a_test_that_failed_outside_a_step_names_the_error(self):
        report = read(attempt(status="failed", error="data file missing"))
        self.assertEqual(report["failure"]["message"], "data file missing")
        self.assertEqual(report["failure"]["keyword"], "")

    def test_no_test_run_is_an_error_and_a_dry_run_loads(self):
        self.assertEqual(read({"suites": [], "errors": [{"message": "cannot load tests/a.spec.ts"}]})["result"], "ERROR")
        self.assertEqual(read({"suites": [], "errors": [{"message": "cannot load"}]})["errors"], ["cannot load"])
        self.assertEqual(read(attempt(("step 1: Open", None)), mode="dry")["result"], "PASS")
        self.assertEqual(runner.read("missing.json", "missing.json", "live", "run.log")["result"], "ERROR")

    def test_a_run_of_only_skipped_tests_is_an_error_never_pass(self):
        # BUG-113: the same situation is the same result in every framework.
        report = attempt(("step 1: Open", None))
        test = report["suites"][0]["specs"][0]["tests"][0]
        test.update(status="skipped")
        test["results"][0].update(status="skipped")
        result = read(report)
        self.assertEqual(result["result"], "ERROR")
        self.assertIn("skipped", result["failure"]["message"])
        self.assertEqual(read(report, mode="dry")["result"], "PASS", "a dry run only loads")

    def test_a_robot_run_of_only_skipped_tests_is_an_error_never_pass(self):
        suite = SimpleNamespace(all_tests=[object()], statistics=SimpleNamespace(skipped=1, total=1, failed=0))
        self.assertEqual(orchestrator.robot_report(suite, "missing.parts.json", "live", "log.html")["result"], "ERROR")

    @staticmethod
    def entries(*runs):
        """A report of several (spec title, browser, passed) runs: a data set is a spec, a browser a project."""
        specs = {}
        for title, browser, ok in runs:
            test = attempt(("step 1: Open", None), ("step 2: Fill", None if ok else "Error: no field"),
                           status="passed" if ok else "failed")["suites"][0]["specs"][0]["tests"][0]
            specs.setdefault(title, []).append({**test, "projectName": browser})
        return {"suites": [{"specs": [{"title": t, "tests": tests} for t, tests in specs.items()]}]}

    def test_every_data_set_and_browser_counts(self):
        # BUG-99: the run was read from its first entry only
        report = read(self.entries(("the test - row 1", "chromium", True), ("the test - row 2", "chromium", False)))
        self.assertEqual((report["result"], report["failed_tests"]), ("FAIL", 1), "data set 2 failed")
        self.assertEqual(report["failure"]["test"], "the test - row 2")
        self.assertEqual(report["failure"]["where"], ["the test - row 2 (chromium)"])
        self.assertEqual({s["step"]: s["status"] for s in report["steps"]}[2], "FAIL", "the failing entry's steps")
        report = read(self.entries(("the test", "chromium", True), ("the test", "firefox", False)))
        self.assertEqual((report["result"], report["failed_tests"]), ("FAIL", 1), "another browser failed")
        self.assertEqual(report["failure"]["where"], ["the test (firefox)"])
        report = read(self.entries(("the test - row 1", "chromium", False), ("the test - row 1", "webkit", False),
                                   ("the test - row 2", "chromium", True)))
        self.assertEqual(report["failed_tests"], 2)
        report = read(self.entries(("the test - row 1", "chromium", True), ("the test - row 2", "chromium", True),
                                   ("the test - row 2", "firefox", True)))
        self.assertEqual((report["result"], report["failed_tests"], report["failure"]), ("PASS", 0, None))

    def test_a_soft_check_is_a_warning(self):
        report = attempt(("step 1: Open", None))
        report["suites"][0]["specs"][0]["tests"][0]["results"][0]["annotations"] = [
            {"type": "warning", "description": "WARN: Text 'a' is not 'b'"}]
        self.assertEqual(read(report)["warnings"], ["WARN: Text 'a' is not 'b'"])

    def test_a_failing_step_is_classed_by_the_same_kinds_as_a_robot_one(self):
        import run_repair
        classes = {kind: pattern for kind, pattern in run_repair.FAILURE_KINDS}
        self.assertTrue(classes["gap"].search("locator.click: Timeout 3000ms exceeded. waiting for locator('#a')"))
        self.assertTrue(classes["code"].search("TypeError: this.nothing is not a function"))
        self.assertTrue(classes["code"].search("'X' is not in Apps/shop/Pages/Home.locators.json"))
        self.assertTrue(classes["app"].search("Text 'a' does not contain 'b'"))


class ReadValues(unittest.TestCase):

    def test_a_step_that_read_a_value_has_it_in_its_result(self):
        report = attempt(("step 1: Open", None), ("step 2: Fill", None), ("step 5: Pay", None), ("step 6: Later", None))
        last = report["suites"][0]["specs"][0]["tests"][0]["results"][0]
        last["annotations"] = [{"type": "value", "description": json.dumps({"step": "6", "value": "TXN-2026-000003"})},
                               {"type": "value", "description": "not json"}, {"type": "warning", "description": "w"}]
        parts = json.loads(json.dumps(PARTS))
        parts["steps"][5]["assign"] = "transaction_id"
        steps = read(report, parts)["steps"]
        self.assertEqual((steps[5]["value"], steps[5]["variable"]), ("TXN-2026-000003", "transaction_id"))
        self.assertTrue(all("value" not in s for s in steps[:5]))


class TheFrameworksSettingsFile(unittest.TestCase):

    def test_headed_or_headless_comes_from_the_frameworks_config_unless_the_run_says(self):
        sys.path.insert(0, str(Path(_SRC) / "script_support"))
        try:
            import web_common
        finally:
            sys.path.remove(str(Path(_SRC) / "script_support"))
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        with mock.patch.object(web_common, "PROJECT_ROOT", folder), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("QE_BROWSER", None)
            self.assertTrue(web_common.headless(), "no config.json: headless")
            (folder / "config.json").write_text(json.dumps({"HEADLESS": False}), encoding="utf-8")
            self.assertFalse(web_common.headless())
            os.environ["QE_BROWSER"] = "headless"
            self.assertTrue(web_common.headless(), "a run that says wins")


class TheCommand(unittest.TestCase):

    def test_a_dry_run_lists_and_a_live_run_names_its_environment(self):
        folder = Path(tempfile.mkdtemp())
        try:
            project = folder / "Apps" / "shop" / "playwright-ts"
            (project / "tests").mkdir(parents=True)
            (project / "playwright.config.ts").write_text("", encoding="utf-8")
            cli = folder / "node_modules" / "@playwright" / "test" / "cli.js"
            cli.parent.mkdir(parents=True)
            cli.write_text("", encoding="utf-8")
            spec = project / "tests" / "t.spec.ts"
            spec.write_text("", encoding="utf-8")
            if not shutil.which("node"):
                self.skipTest("no node")
            argv, env, cwd = runner.plan(spec, "dry", "headed", "staging", folder / "res", folder / "cap")
            self.assertIn("--list", argv)
            self.assertTrue(argv[-1].startswith("^") and argv[-1].endswith(r"t\.spec\.ts$"))
            self.assertEqual(Path(cwd), project.resolve())
            self.assertEqual((env["QE_BROWSER"], env["QE_ENV"]), ("headed", "staging"))
            self.assertTrue(env["QE_CAPTURE_DIR"].endswith("cap"))
            self.assertNotIn("--list", runner.plan(spec, "live", "headless", None, folder / "res")[0])
            # a live run also writes Playwright's HTML report (the portal's "Playwright report") and the execution
            # report (the platform's reporter, into res/report); a dry run does not
            live_argv, live_env, _ = runner.plan(spec, "live", "headless", None, folder / "res")
            self.assertIn(f"--reporter=json,html,{runner.EXECUTION_REPORTER}", live_argv)
            self.assertTrue(runner.EXECUTION_REPORTER.is_file())
            self.assertEqual(live_env["PLAYWRIGHT_HTML_OUTPUT_DIR"], str(folder / "res" / "html"))
            self.assertEqual(live_env["EXECUTION_REPORT_DIR"], str(folder / "res" / "report"))
            self.assertIn("--reporter=json", argv)
            self.assertNotIn("PLAYWRIGHT_HTML_OPEN", {k: v for k, v in env.items() if v != "never"})
            self.assertNotIn("QE_CAPTURE_DIR", runner.plan(spec, "live", "headless", None, folder / "res")[1])
            cli.unlink()
            with self.assertRaises(ValueError) as caught:
                runner.plan(spec, "live", "headless", None, folder / "res")
            self.assertIn("npm install", str(caught.exception))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_framework_with_the_spec_written_is_the_one_the_stage_runs(self):
        args = SimpleNamespace(framework="shop", framework_targets="playwright-ts", apps_dir="C:/fw/Apps")
        self.assertTrue(orchestrator.playwright_target(args))
        self.assertEqual(orchestrator.playwright_spec({"args": args, "out": Path("out/P1-T")}).as_posix(),
                         "C:/fw/Apps/shop/playwright-ts/tests/P1-T.spec.ts")
        for targets in (None, "", "robot", "robot,playwright-ts", "playwright"):
            self.assertFalse(orchestrator.playwright_target(SimpleNamespace(framework="shop",
                                                                            framework_targets=targets)))
        self.assertFalse(orchestrator.playwright_target(SimpleNamespace(framework=None,
                                                                        framework_targets="playwright-ts")))

    def test_the_file_argument_selects_exactly_that_file(self):
        import re
        folder = Path(tempfile.mkdtemp())
        try:
            project = folder.resolve() / "p"
            (project / "tests").mkdir(parents=True)
            # Playwright's own reading: a case-insensitive regex searched in the full path
            def picks(name, others):
                pattern = re.compile(runner.file_filter(project / "tests" / name, project), re.I)
                return [other for other in others if pattern.search(str(project / "tests" / other))]
            others = ["Login.spec.ts", "AdminLogin.spec.ts", "a (1) [x]+b.spec.ts", "sub/Login.spec.ts"]
            self.assertEqual(picks("Login.spec.ts", others), ["Login.spec.ts"])
            self.assertEqual(picks("a (1) [x]+b.spec.ts", others), ["a (1) [x]+b.spec.ts"])
            self.assertEqual(picks("sub/Login.spec.ts", others), ["sub/Login.spec.ts"])
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class WithoutRobotFramework(unittest.TestCase):

    def test_building_and_running_a_playwright_test_needs_no_robot_package(self):
        # Where Robot Framework is not installed (or not allowed): importing every module of the Playwright path works.
        code = chr(10).join([
            "import sys",
            "class Block:",
            "    def find_spec(self, name, path=None, target=None):",
            "        if name == 'robot' or name.startswith('robot.'):",
            "            raise ImportError('Robot Framework is not installed')",
            "sys.meta_path.insert(0, Block())",
            f"sys.path.insert(0, {_SRC!r})",
            "import orchestrator, framework_publisher, script_publisher, playwright_runner, playwright_capture, "
            "run_heal, run_capture",
            "print('imported')"])
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.strip(), "imported", done.stderr[-500:])


class ThePublishedTest(unittest.TestCase):

    def test_the_published_support_has_the_capture_and_the_execution_report(self):
        files = script_publisher.support_files("playwright-ts")
        self.assertIn("support/capture.ts", files)
        # the execution report: published with the tests, and the config's reporter
        self.assertIn("export default class ExecutionReport", files["support/executionReport.ts"])
        self.assertIn('["./support/executionReport.ts", { outputFolder: "results/report" }]', files["playwright.config.ts"])
        self.assertIn('import { isSecret, reportCheck, reportInput } from "./executionReport";', files["support/webCommon.ts"])


class TheCaptureFiles(unittest.TestCase):

    def test_prepare_writes_the_scripts_and_finish_makes_the_runs_files(self):
        folder = Path(tempfile.mkdtemp())
        try:
            playwright_capture.prepare(folder, {"popup_words": {}, "deny_actions": [], "text_pass": {}})
            scripts = json.loads((folder / "scripts.json").read_text(encoding="utf-8"))
            self.assertTrue(scripts["scan"].startswith("() => {"))
            self.assertIn("text_pass", scripts)
            (folder / "scan.raw.json").write_text(json.dumps({"elements": []}), encoding="utf-8")
            (folder / "capture.json").write_text(json.dumps({
                "keyword": "Click", "call": 2, "message": "intercepts pointer events",
                "covered": {"found": {"token": "t", "popup": "Offer", "control": True}, "named": {
                    "control": "close", "controls": ["close", "later"]}}}), encoding="utf-8")
            record = playwright_capture.finish(folder)
            self.assertEqual(record["covered"], {"popup": "Offer", "control": "close", "consent": False,
                                                 "controls": ["close", "later"]})
            self.assertEqual(json.loads((folder / "scan.json").read_text(encoding="utf-8")), {"elements": []})
            self.assertFalse((folder / "scan.raw.json").exists())
            self.assertEqual(playwright_capture.finish(folder / "nothing"), {})
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_capture_without_a_scan_says_so(self):
        folder = Path(tempfile.mkdtemp())
        try:
            (folder / "capture.json").write_text(json.dumps({"keyword": "x", "call": 0, "message": ""}),
                                                 encoding="utf-8")
            self.assertEqual(playwright_capture.finish(folder)["error"], "the page was not scanned")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def _playwright_install():
    """The node_modules folder QE_TEST_NODE_MODULES names, with Playwright Test and its browser, else None (the
    live test is skipped). No machine's folder is guessed (NEW-197)."""

    named = os.environ.get("QE_TEST_NODE_MODULES", "").strip()
    if not named or not shutil.which("node"):
        return None
    folder = Path(named)
    return folder if (folder / runner.PW_CLI.relative_to("node_modules")).is_file() else None


@unittest.skipUnless(_playwright_install(), "Playwright Test is not installed here")
class InARealBrowser(unittest.TestCase):
    """A spec with a failing step, run by Playwright against a page served here: its steps and its page are read."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(dir=Path(_SRC).parent / "output"))
        site = cls.folder / "site"
        site.mkdir()
        (site / "index.html").write_text("<html><body><h1>Shop</h1><button id=go>Go</button>"
                                         "<label>Name <input id=n></label></body></html>", encoding="utf-8")
        # A status the page updates itself a moment after it shows (a status it polls).
        (site / "status.html").write_text("<html><body><button id=s>In progress</button><script>setTimeout(() => "
                                          "{ document.getElementById('s').textContent = 'Completed'; }, 1500);"
                                          "</script></body></html>", encoding="utf-8")
        cls.server = HTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        project = cls.folder / "Apps" / "shop" / "playwright-ts"
        (project / "tests").mkdir(parents=True)
        (project / "support").mkdir()
        for name in ("capture.ts", "settings.ts"):
            shutil.copy(SUPPORT / name, project / "support" / name)
        (project / "playwright.config.ts").write_text(
            'import { defineConfig } from "@playwright/test";\n'
            "export default defineConfig({ testDir: 'tests', workers: 1, timeout: 60000, "
            "use: { actionTimeout: 3000, headless: true } });\n", encoding="utf-8")
        for name, middle in (("fails", '  await step(page, "2", "Fill missing", () => page.locator("#none").fill("x"));\n'
                                       '  await step(page, "3", "Never", () => page.locator("#n").fill("y"));\n'),
                             ("passes", '  await step(page, "2", "Fill", () => page.locator("#n").fill("y"));\n'),
                             ("reads", '  let heading = await step(page, "2", "Read Heading", () => page.locator("h1").innerText());\n'
                                       '  await step(page, "3", "Verify Heading", () => page.locator("h1").click());\n'
                                       '  await screenshot(page, "Step 3: Verify the heading");\n'),
                             ("settles", '  await step(page, "2", "Verify status", async () => '
                                         '{ throw new Error("No element located."); });\n')):
            target = 'process.env.SITE_URL! + "status.html"' if name == "settles" else "process.env.SITE_URL!"
            (project / "tests" / f"{name}.spec.ts").write_text(
                'import { test } from "@playwright/test";\nimport { captureEnd, screenshot, step } from "../support/capture";\n'
                f'test("{name}", async ({{ page }}) => {{\n'
                f'  await step(page, "1", "Open", () => page.goto({target}));\n' + middle +
                "  await captureEnd(page);\n});\n", encoding="utf-8")
        # Playwright Test is found from the project upward: a junction to the installed node_modules
        link = project / "node_modules"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(_playwright_install())], check=True,
                           capture_output=True)
        else:
            link.symlink_to(_playwright_install(), target_is_directory=True)
        cls.project = project

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        link = cls.project / "node_modules"
        if link.exists():
            os.rmdir(link) if os.name == "nt" else link.unlink()      # the link only, never the install it points to
        shutil.rmtree(cls.folder, ignore_errors=True)

    def run_spec(self, name):
        results, capture = self.folder / f"res-{name}", self.folder / f"cap-{name}"
        playwright_capture.prepare(capture, {})
        argv, env, cwd = runner.plan(self.project / "tests" / f"{name}.spec.ts", "live", "headless", None, results,
                                     capture)
        env["SITE_URL"] = f"http://127.0.0.1:{self.server.server_port}/"
        subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, timeout=180)
        parts = self.folder / "parts.json"
        parts.write_text(json.dumps({"steps": [{"step": 1, "keyword": "Open"}, {"step": 2, "keyword": "Fill missing"},
                                               {"step": 3, "keyword": "Never"}]}), encoding="utf-8")
        return runner.read(results / runner.REPORT_FILE, parts, "live", "run.log"), playwright_capture.finish(capture), capture

    def test_the_page_where_a_step_fails_is_captured_and_the_steps_read(self):
        report, record, capture = self.run_spec("fails")
        self.assertEqual(report["result"], "FAIL")
        self.assertEqual(report["failure"]["keyword"], "Fill missing")
        self.assertIn("waiting for locator", report["failure"]["message"])
        self.assertEqual(report["steps"][-1]["status"], "NOT RUN")
        self.assertEqual((record["keyword"], record["call"]), ("Fill missing", 1))
        self.assertNotIn("at_end", record)
        scan = json.loads((capture / "scan.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(scan["elements"]), 2)
        self.assertTrue((capture / "screenshot.png").is_file())

    def test_a_step_that_fails_at_once_is_captured_once_the_page_settles(self):
        # The step fails at once (a step not built); the page updates its status 1.5 s after it shows.
        _, record, capture = self.run_spec("settles")
        self.assertEqual(record["keyword"], "Verify status")
        scan = (capture / "scan.json").read_text(encoding="utf-8")
        self.assertIn("Completed", scan)
        self.assertNotIn("In progress", scan)

    def test_the_page_a_passing_test_ends_on_is_captured(self):
        report, record, capture = self.run_spec("passes")
        self.assertEqual(report["result"], "PASS")
        self.assertTrue(record["at_end"])
        self.assertTrue(record["url"].startswith("http://127.0.0.1"))
        self.assertTrue((capture / "scan.json").is_file())

    def test_a_read_value_is_in_the_results_and_a_screenshot_in_the_report(self):
        results = self.folder / "res-reads"
        argv, env, cwd = runner.plan(self.project / "tests" / "reads.spec.ts", "live", "headless", None, results)
        env["SITE_URL"] = f"http://127.0.0.1:{self.server.server_port}/"
        subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, timeout=180)
        parts = self.folder / "parts-reads.json"
        parts.write_text(json.dumps({"steps": [{"step": 1, "keyword": "Open"},
                                               {"step": 2, "keyword": "Read Heading", "assign": "heading"},
                                               {"step": 3, "keyword": "Verify Heading", "check": True}]}),
                         encoding="utf-8")
        report = runner.read(results / runner.REPORT_FILE, parts, "live", "run.log")
        self.assertEqual(report["result"], "PASS", report)
        self.assertEqual((report["steps"][1]["value"], report["steps"][1]["variable"]), ("Shop", "heading"))
        self.assertNotIn("value", report["steps"][0], "a step that returns nothing records nothing")
        raw = json.loads((results / runner.REPORT_FILE).read_text(encoding="utf-8"))
        shots = [a for suite in raw["suites"] for spec in runner.specs_of(suite) for test in spec["tests"]
                 for result in test["results"] for a in result.get("attachments") or []
                 if a.get("contentType") == "image/png"]
        self.assertEqual([a["name"] for a in shots], ["Step 3: Verify the heading"])
        self.assertTrue(Path(shots[0]["path"]).is_file())

    def test_the_orchestrators_run_stage_runs_the_spec_and_leaves_what_the_rounds_read(self):
        # The stage as a discovery round runs it: no Robot, the report's "robot" entry and the capture folder filled.
        out = self.folder / "out" / "fails"
        (out / "logs").mkdir(parents=True)
        apps = self.folder / "Apps"
        parts = out / "generated_test.parts.json"
        parts.write_text(json.dumps({"steps": [{"step": 1, "keyword": "Open"}, {"step": 2, "keyword": "Fill missing"},
                                               {"step": 3, "keyword": "Never"}]}), encoding="utf-8")
        args = SimpleNamespace(run="live", framework="shop", framework_targets="playwright-ts", apps_dir=str(apps),
                               browser="headless", discover=1, run_timeout=120, parallel=1)
        context = {"args": args, "out": out, "logs": out / "logs", "build": "b1", "report": {"stages": {"run": {"seconds": 0}}},
                   "paths": {"results": out / "robot_results", "suite": out / "generated_test.robot",
                             "step_plan": out / "step_plan.json"}}
        os.environ["SITE_URL"] = f"http://127.0.0.1:{self.server.server_port}/"
        try:
            # the spec is where framework_publisher writes it: Apps/shop/playwright-ts/tests/<test>.spec.ts
            orchestrator.stage_run_playwright(context)
        finally:
            del os.environ["SITE_URL"]
        robot = context["report"]["run_result"]
        self.assertEqual((robot["result"], robot["failure"]["keyword"]), ("FAIL", "Fill missing"))
        self.assertEqual(context["report"]["stages"]["run"]["result"], "FAIL")
        record = json.loads((out / "captures" / "run" / "capture.json").read_text(encoding="utf-8"))
        self.assertEqual(record["keyword"], "Fill missing")
        self.assertTrue((out / "captures" / "run" / "scan.json").is_file())


if __name__ == "__main__":
    unittest.main()
