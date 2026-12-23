"""
Playwright frameworks: a workspace with a Robot framework and a Playwright
framework; discovery (kind), adding by hand (refused without its packages),
the spec files and test titles, the run command (grep / grep-invert /
variables / dry run), a JSON report read into the ledger, and the Robot-only
places (keyword catalog, script builder) kept to Robot frameworks, an
active Playwright framework as a build's target (Playwright TypeScript into
its Apps/<app>/playwright-ts, the Playwright run after it), and a test
project below the framework (its own config).

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import time
import unittest
from pathlib import Path

import helpers
from qeip.api import Platform

CONFIG = """import { defineConfig } from '@playwright/test';
export default defineConfig({ testDir: './tests', reporter: 'list' });
"""
SPEC = """import { test, expect } from '@playwright/test';

test.describe('Cart', () => {
  test.beforeEach(async () => {});
  test('adds a product', async () => {
    await test.step('open the shop', async () => {});
  });
  test.skip("a coupon \\"SAVE\\" works", async () => {});
});
test(`checkout @smoke`, async () => {});
"""


def report(root):
    """A Playwright JSON report of the spec above: one pass, one flaky pass, one failure, one skip."""
    def run(status, ms, error=None, steps=(), attachments=()):
        r = {"status": status, "duration": ms, "steps": list(steps), "attachments": list(attachments)}
        if error:
            r["error"] = {"message": error}
        return r
    return {"config": {"rootDir": str(root / "tests")}, "suites": [{
        "title": "cart.spec.ts", "file": "cart.spec.ts", "specs": [
            {"title": "checkout @smoke", "file": "cart.spec.ts", "tags": ["@smoke"], "tests": [
                {"projectName": "chromium", "status": "unexpected", "annotations": [], "results": [
                    run("failed", 1500, "\x1b[31mexpect(received).toBe(expected)\x1b[39m",
                        attachments=[{"name": "screenshot", "path": "{job}/artifacts/x/test-failed-1.png"}])]}]}],
        "suites": [{"title": "Cart", "file": "cart.spec.ts", "specs": [
            {"title": "adds a product", "file": "cart.spec.ts", "tags": [], "tests": [
                {"projectName": "chromium", "status": "flaky", "annotations": [], "results": [
                    run("failed", 900, "timeout"),
                    run("passed", 1100, steps=[{"title": "open the shop", "duration": 10, "steps": []}])]}]},
            {"title": 'a coupon "SAVE" works', "file": "cart.spec.ts", "tags": [], "tests": [
                {"projectName": "chromium", "status": "skipped", "annotations": [{"type": "skip"}],
                 "results": [run("skipped", 0)]}]}]}]}]}


class PlaywrightFrameworkTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        ws = self.paths.repo / "ws"
        helpers.write(ws / "shop" / "Resources" / "Common.resource", "*** Keywords ***\nShop Step\n    No Operation\n")
        helpers.write(ws / "shop" / "Tests" / "Cart.robot", "*** Test Cases ***\nPasses\n    No Operation\n")
        self.pw = ws / "pw"
        helpers.write(self.pw / "playwright.config.ts", CONFIG)
        helpers.write(self.pw / "node_modules" / "@playwright" / "test" / "cli.js", "// Playwright's CLI\n")
        helpers.write(self.pw / "tests" / "cart.spec.ts", SPEC)
        helpers.write(self.pw / "src" / "pages" / "home.ts", "export class Home {}\n")
        self.bare = self.paths.repo / "elsewhere" / "pw-bare"
        helpers.write(self.bare / "playwright.config.ts", CONFIG)
        helpers.write(self.bare / "tests" / "a.spec.ts", "test('a', async () => {});\n")
        self.p = Platform(self.paths, start_threads=False)
        self.p.settings.save({"frameworks.workspace": "ws"})
        self.p.frameworks.apply_active()

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_discovery_kind_and_suites(self):
        fws = {f["name"]: f for f in self.p.frameworks.list(refresh=True)}
        self.assertEqual({n: f["kind"] for n, f in fws.items()}, {"shop": "robot", "pw": "playwright"})
        self.assertTrue(fws["shop"]["active"], "a Playwright framework is never the active one")
        s = self.p.frameworks.suites("pw")
        self.assertEqual(s["args"], [])
        self.assertEqual({x["file"]: x["tests"] for x in s["suites"]},
                         {"tests/cart.spec.ts": ["adds a product", 'a coupon "SAVE" works', "checkout @smoke"]},
                         "spec files below testDir; test titles as Playwright runs them (a scenario step and an "
                         "exact --grep take them so: NEW-254), not describe blocks, steps or hooks")

    def test_adding_by_hand(self):
        with self.assertRaises(ValueError) as caught:
            self.p.frameworks.add(self.bare)
        self.assertIn("npm install", str(caught.exception))
        helpers.write(self.bare / "node_modules" / "@playwright" / "test" / "cli.js", "//\n")
        rows = {f["name"]: f for f in self.p.frameworks.add(self.bare)}
        self.assertEqual((rows["pw-bare"]["kind"], rows["pw-bare"]["source"]), ("playwright", "added"))
        with self.assertRaises(ValueError):
            self.p.frameworks.add(self.paths.repo / "ws" / "pw" / "src")
        rows = {f["name"]: f for f in self.p.frameworks.add(self.pw, "Shop Automation")}
        self.assertNotIn("pw", rows, "a name given by hand wins over the folder's, also for a folder the search finds")
        self.assertEqual((rows["Shop Automation"]["kind"], rows["Shop Automation"]["root"]), ("playwright", str(self.pw.resolve())))

    def test_active_playwright_framework(self):
        self.p.frameworks.activate("pw")
        self.assertTrue(next(f for f in self.p.frameworks.list() if f["name"] == "pw")["active"])
        self.assertEqual(self.p.paths.framework.name, "shop",
                         "the keyword catalog and the script builder keep a Robot framework")
        self.assertEqual(self.p.script_framework("pw")["name"], "shop", "the keyword catalog reads a Robot framework")
        targets = {t["name"]: t for t in self.p.publish_targets()}
        self.assertEqual(self.p.publish_targets()[0]["name"], "pw", "the active framework first")
        self.assertEqual((targets["pw"]["kind"], targets["pw"]["tests"]), ("playwright", str(self.pw.resolve() / "Apps")))

    def test_run_jobs_list_the_tests_built_as_playwright_specs(self):
        # Run jobs lists the built tests: with a Playwright framework as the target, a test is built when its
        # spec is in Apps/<app>/playwright-ts/tests (where the build writes it and the run runs it).
        from unittest import mock
        for name in ("Checkout", "Returns"):
            helpers.write(self.paths.tests_dir / f"{name}.json",
                          json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
        helpers.write(self.pw / "Apps" / "shop" / "playwright-ts" / "tests" / "Checkout.spec.ts", "test('c', async () => {});\n")
        with mock.patch.object(self.p.app_data, "owned", return_value=None):
            robot = {t["name"]: t for t in self.p.tests_overview("shop")}
            self.assertEqual((robot["Checkout"]["published"], robot["Checkout"].get("runs_with")), (None, None),
                             "a Robot target: no Robot suite, not built")
            self.p.frameworks.activate("pw")
            rows = {t["name"]: t for t in self.p.tests_overview("shop")}
        self.assertTrue(rows["Checkout"]["published"].endswith("Checkout.spec.ts"))
        self.assertIsNotNone(rows["Checkout"]["built_at"])
        self.assertIsNone(rows["Returns"]["published"], "no spec: not built")
        self.assertEqual({(t["runs_with"], t["framework"]) for t in rows.values()}, {("playwright", "pw")})

    def test_discovery_rounds_in_a_playwright_framework(self):
        # The rounds run the test's spec (Apps/<app>/playwright-ts) and build it again into the framework's
        # Apps/<app>/playwright-ts; the Playwright run waits for them.
        from unittest import mock
        helpers.write(self.paths.tests_dir / "Checkout.json",
                      json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
        self.p.frameworks.activate("pw")
        with mock.patch.object(self.p.app_data, "owned", return_value=None):
            plain = self.p.submit("run", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": 0})
            self.assertEqual([self.p.store.get_job(i)["kind"] for i in plain], ["suite"], "no rounds: Playwright only")
            with self.assertRaises(ValueError):
                self.p.submit("run", {"tests": ["Checkout"], "app": "shop", "mode": "dry", "discover": 2})
            ids = self.p.submit("run", {"tests": ["Checkout"], "app": "shop", "mode": "live", "discover": 2})
        # NEW-113: only the rounds are queued; the framework's run is decided when they end (_queue_follow_up)
        (rounds,) = (self.p.store.get_job(i) for i in ids)
        self.assertEqual(rounds["kind"], "run")
        argv = rounds["command"]
        self.assertEqual(argv[argv.index("--discover") + 1], "2")
        self.assertEqual(argv[argv.index("--output-dir") + 1], str(self.paths.output), "the build output in agent/output")
        self.assertEqual(argv[argv.index("--apps-dir") + 1], str(self.pw.resolve() / "Apps"))
        self.assertEqual((argv[argv.index("--framework") + 1], argv[argv.index("--framework-targets") + 1]),
                         ("shop", "playwright-ts"), "each round's build writes the Playwright spec again")
        self.assertEqual(rounds["params"]["follow_up"]["kind"], "run", "the planned follow-up is kept with the rounds")
        self.assertEqual(self.p.store.list_jobs(kind="suite", limit=10)[0]["id"], plain[0],
                         "no second job was queued with the rounds")

    def test_a_build_into_a_playwright_framework(self):
        self.p.frameworks.activate("pw")
        req = self.p._framework_req({"tests": "all", "app": "shop"})
        self.assertEqual((req["publish_framework"], req["framework_kind"]), ("pw", "playwright"))
        with self.assertRaises(ValueError) as caught:
            self.p.commands.build(req)
        self.assertIn("npm install --save-dev exceljs", str(caught.exception), "the generated tests read Excel data")
        helpers.write(self.pw / "node_modules" / "exceljs" / "package.json", "{}")
        specs = self.p.commands.build(req)
        title, argv, env, params = specs[0]
        self.assertEqual(argv[argv.index("--output-dir") + 1], str(self.paths.output), "the Robot tests stay in agent/output")
        self.assertEqual(argv[argv.index("--apps-dir") + 1], str(self.pw.resolve() / "Apps"))
        self.assertEqual(argv[argv.index("--framework-targets") + 1], "playwright-ts")
        self.assertEqual((argv[argv.index("--framework") + 1], params["framework_app"]), ("shop", "shop"))
        self.p.agent_cfg.save("orchestrator", {"framework": None})
        with self.assertRaises(ValueError):
            self.p.commands.build(self.p._framework_req({"tests": "all"}))      # no application
        ids = self.p._build_then_run(req, specs, "local")
        (build_id,) = ids              # NEW-145: its run is queued when the build ends, with the tests it built
        self.assertEqual(self.p.store.list_jobs(kind="suite", limit=5), [])
        self.p.store.update_job(build_id, status="DONE", summary={"tests": [{"test": "Checkout", "status": "BUILT"}]})
        self.p.runner._finish(build_id)
        (run,) = self.p.store.list_jobs(kind="suite", limit=5)
        build = self.p.store.get_job(build_id)
        self.assertEqual(run["params"]["after_build"], build["id"])
        self.assertEqual(len(run["params"]["suites"]), 1)
        self.assertIn("checkout", run["params"]["suites"][0].lower(), "the test it built, not the whole folder")
        self.assertTrue(run["params"]["suites"][0].startswith("Apps/shop/playwright-ts/tests/"))
        command = run["command"] if isinstance(run["command"], list) else __import__("json").loads(run["command"])
        self.assertEqual(command[command.index("--config") + 1],
                         str(self.pw.resolve() / "Apps" / "shop" / "playwright-ts" / "playwright.config.ts"),
                         "the generated tests' own config")
        self.assertEqual(command[1], str(self.pw.resolve() / "node_modules" / "@playwright" / "test" / "cli.js"),
                         "the framework's own Playwright")

    def test_the_build_and_the_rounds_write_the_frameworks_own_language(self):
        # RUL-27: a Playwright JavaScript project was given TypeScript files; a Python one was not recognised
        from qeip.frameworks import script_target
        ws = self.paths.repo / "ws"
        js, py = ws / "pw-js", ws / "pw-py"
        helpers.write(js / "playwright.config.js", "module.exports = { testDir: 'tests' };\n")
        helpers.write(js / "node_modules" / "@playwright" / "test" / "cli.js", "//\n")
        helpers.write(js / "node_modules" / "exceljs" / "package.json", "{}")
        helpers.write(py / "conftest.py", "import pytest\n")
        helpers.write(py / "requirements.txt", "pytest\npytest-playwright\nopenpyxl\n")
        helpers.write(py / "tests" / "test_cart.py", "def test_cart(page):\n    pass\n")
        plain_pytest = ws / "plain"
        helpers.write(plain_pytest / "conftest.py", "import pytest\n")
        helpers.write(plain_pytest / "requirements.txt", "pytest\n")
        self.assertEqual([script_target(f) for f in (self.pw, js, py, plain_pytest)],
                         ["playwright-ts", "playwright-js", "playwright-py", None])
        helpers.write(self.pw / "node_modules" / "exceljs" / "package.json", "{}")
        rows = {f["name"]: f for f in self.p.frameworks.list(refresh=True)}
        self.assertEqual({n: (rows[n]["kind"], rows[n]["target"]) for n in ("pw", "pw-js", "pw-py", "shop")},
                         {"pw": ("playwright", "playwright-ts"), "pw-js": ("playwright", "playwright-js"),
                          "pw-py": ("playwright", "playwright-py"), "shop": ("robot", None)})
        for name, target in (("pw", "playwright-ts"), ("pw-js", "playwright-js"), ("pw-py", "playwright-py")):
            req = self.p._framework_req({"tests": "all", "app": "shop", "publish_framework": name,
                                         "framework_target": "playwright-ts"})   # never taken from the request
            argv = self.p.commands.build(req)[0][1]
            self.assertEqual(argv[argv.index("--framework-targets") + 1], target, name)
            helpers.write(self.paths.tests_dir / "Checkout.json",
                          json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
            argv = self.p.commands.run(dict(req, discover=2, mode="live"))[0][1]
            self.assertEqual(argv[argv.index("--framework-targets") + 1], target, f"{name}: the discovery rounds")

    def test_the_run_after_a_build_is_in_the_frameworks_language(self):
        # RUL-27: the run after a build was TypeScript only (playwright-ts folder, .spec.ts files, executionReport.ts)
        from qeip.frameworks import planned_run
        ws = self.paths.repo / "ws"
        js, py = ws / "pw-js", ws / "pw-py"
        helpers.write(js / "playwright.config.js", "module.exports = { testDir: 'tests' };\n")
        helpers.write(js / "node_modules" / "@playwright" / "test" / "cli.js", "//\n")
        helpers.write(py / "conftest.py", "import pytest\n")
        helpers.write(py / "requirements.txt", "pytest\npytest-playwright\n")
        fw = self.p.frameworks
        fw.list(refresh=True)
        cases = {"pw": ("playwright-ts", "Checkout.spec.ts", "playwright.config.ts", "executionReport.ts"),
                 "pw-js": ("playwright-js", "Checkout.spec.js", "playwright.config.js", "executionReport.js"),
                 "pw-py": ("playwright-py", "test_checkout.py", "pytest.ini", None)}
        for name, (folder, spec, config, reporter) in cases.items():
            root = ws / name
            gen = root / "Apps" / "shop" / folder
            helpers.write(gen / config, "" if config.endswith(".ini") else "module.exports = {};\n")
            job_dir = fw.job_dir()
            argv, cwd, env, params, _ = planned_run(fw, name, "shop", ["Checkout"], {"mode": "live"}, job_dir)
            self.assertEqual(params["suites"], [f"Apps/shop/{folder}/tests/{spec}"], name)
            self.assertEqual(cwd, str(root.resolve()), name)
            self.assertEqual(argv[-1], f"Apps/shop/{folder}/tests/{spec}", name)
            self.assertIn(str(gen.resolve() / config), argv, name)
            if reporter:
                self.assertTrue(any(a.startswith("--reporter=") and a.endswith(reporter) for a in argv), name)
                self.assertIn("EXECUTION_REPORT_DIR", env, name)
                self.assertEqual(argv[2], "test", name)
            else:
                self.assertEqual(argv[1:3], ["-m", "pytest"], name)
                self.assertIn(f"--junitxml={job_dir / 'results.xml'}", argv, name)
                self.assertNotIn("EXECUTION_REPORT_DIR", env, name)
            all_run = planned_run(fw, name, "shop", "all", {"mode": "dry"}, fw.job_dir())[0]
            self.assertEqual(all_run[-1], f"Apps/shop/{folder}/tests", name)
            self.assertIn("--list" if reporter else "--collect-only", all_run, name)

    def test_a_dry_run_of_a_pytest_framework_takes_its_options_from_the_map(self):
        # NEW-41: the dry-run options are the framework map's (run.dry_args), not in code
        from unittest import mock
        from qeip import frameworks
        py = self.paths.repo / "ws" / "pw-py"
        helpers.write(py / "conftest.py", "import pytest\n")
        helpers.write(py / "requirements.txt", "pytest\npytest-playwright\n")
        self.p.frameworks.list(refresh=True)
        real = frameworks.run_map

        def mapped(target):
            return dict(real(target), dry_args=["--co", "-q"])
        with mock.patch.object(frameworks, "run_map", mapped):
            argv = frameworks.planned_run(self.p.frameworks, "pw-py", "shop", "all", {"mode": "dry"},
                                          self.p.frameworks.job_dir())[0]
        self.assertEqual(argv[argv.index("--co"):argv.index("--co") + 2], ["--co", "-q"])
        self.assertNotIn("--collect-only", argv)

    def test_a_build_into_a_playwright_framework_with_discovery_rounds(self):
        # Make concrete step by step: a partial build's discovery run captures the next page and builds again,
        # before the Playwright run - as after a build into a Robot framework.
        from unittest import mock
        helpers.write(self.paths.tests_dir / "Checkout.json",
                      json.dumps({"objective": "o", "steps": ["Open the application ||https://shop.test/||"]}))
        self.p.frameworks.activate("pw")
        helpers.write(self.pw / "node_modules" / "exceljs" / "package.json", "{}")
        with mock.patch.object(self.p.app_data, "owned", return_value=None):
            plain = self.p.submit("build", {"tests": ["Checkout"], "app": "shop", "discover": 0})
            self.assertEqual([self.p.store.get_job(i)["kind"] for i in plain], ["build"], "no rounds: the run follows the build's end")
            ids = self.p.submit("build", {"tests": ["Checkout"], "app": "shop", "discover": 2})
        build, discovery = (self.p.store.get_job(i) for i in ids)
        self.assertEqual((build["kind"], discovery["kind"]), ("build", "run"), "NEW-113: no run queued up front")
        self.assertEqual(discovery["params"]["after_build"], build["id"])
        self.assertEqual(discovery["params"]["follow_up"]["build"], build["id"])
        command = discovery["command"] if isinstance(discovery["command"], list) else __import__("json").loads(
            discovery["command"])
        self.assertEqual(command[command.index("--discover") + 1], "2")
        self.assertEqual(command[command.index("--framework-targets") + 1], "playwright-ts",
                         "each round's build writes the Playwright spec again")
        from qeip.jobs import runs_partial
        partial = {"status": "FAILED", "summary": {"tests": [{"status": "ERROR", "partial": {"suite": "t.robot"}}]}}
        self.assertTrue(runs_partial(discovery, partial), "a partial build's steps run, to capture the next page")

    def test_a_test_project_below_the_framework(self):
        gen = self.pw / "Apps" / "shop" / "playwright-ts"
        helpers.write(gen / "playwright.config.ts", "export default { testDir: 'tests' };\n")
        helpers.write(gen / "tests" / "Checkout.spec.ts", "test('Checkout', async () => {});\n")
        files = {s["file"] for s in self.p.frameworks.suites("pw")["suites"]}
        self.assertEqual(files, {"tests/cart.spec.ts", "Apps/shop/playwright-ts/tests/Checkout.spec.ts"})
        fw = self.p.frameworks
        argv = fw.run_command({"framework": "pw", "suites": ["Apps/shop/playwright-ts/tests/Checkout.spec.ts"]},
                              fw.job_dir())[0]
        self.assertEqual(argv[argv.index("--config") + 1], str(gen.resolve() / "playwright.config.ts"))
        with self.assertRaises(ValueError) as caught:
            fw.run_command({"framework": "pw", "suites": ["tests", "Apps/shop/playwright-ts/tests"]}, fw.job_dir())
        self.assertIn("one Playwright project at a time", str(caught.exception))

    def test_run_command(self):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command(
            {"framework": "pw", "suites": ["tests/cart.spec.ts"], "test": ["adds*"], "include": ["smoke"],
             "exclude": ["wip"], "variables": ["BASE_URL:http://127.0.0.1:8800"]}, job_dir,
            ["pw:tests/cart.spec.ts::Cart › adds a product", "shop:Tests/Cart.robot::Passes"])
        self.assertEqual(argv[1:3], [str(self.pw.resolve() / "node_modules" / "@playwright" / "test" / "cli.js"), "test"])
        self.assertEqual(cwd, str(self.pw.resolve()))
        self.assertEqual(argv[argv.index("--grep") + 1], r"(?=.*(?:adds.*))(?=.*(?:@smoke))")
        self.assertEqual(argv[argv.index("--grep-invert") + 1], r"@wip|Cart\ ›\ adds\ a\ product")
        self.assertEqual(argv[-1], "tests/cart.spec.ts")
        self.assertNotIn("--list", argv)
        self.assertEqual(env["BASE_URL"], "http://127.0.0.1:8800")
        self.assertEqual(env["PLAYWRIGHT_JSON_OUTPUT_NAME"], str(job_dir / "results.json"))
        # the execution report: the platform's reporter, whatever the framework's config lists
        reporter = next(a for a in argv if a.startswith("--reporter="))
        self.assertTrue(reporter.startswith("--reporter=list,json,html,") and reporter.endswith("executionReport.ts"))
        self.assertTrue(Path(reporter.split(",")[-1]).is_file())
        self.assertEqual(env["EXECUTION_REPORT_DIR"], str(job_dir / "report"))
        self.assertEqual((params["kind"], params["excluded"]), ("playwright", ["pw:tests/cart.spec.ts::Cart › adds a product"]))
        dry = fw.run_command({"framework": "pw", "suites": ["."], "dryrun": True, "include_quarantined": True},
                             fw.job_dir(), ["pw:tests/cart.spec.ts::Cart › adds a product"])[0]
        self.assertEqual(dry[-1], "--list", "the top folder: every spec, nothing narrowed")
        self.assertIn("--reporter=list,json,html", dry, "a dry run runs no test: no execution report")
        self.assertNotIn("--grep-invert", dry)
        for bad in ({"argumentfile": "run/x.args"}, {"variables": ["no colon"]}, {"suites": ["../shop"]}):
            with self.assertRaises(ValueError):
                fw.run_command({"framework": "pw", "suites": ["tests"], **bad}, fw.job_dir())

    def publish_a_test(self, name="buy_boots"):
        """What a native build leaves in the framework: the spec below Apps/<app>/<the map's folder>, and the publish
        record that says it was written for the test `name`."""
        rel = f"Apps/shop/playwright-ts/tests/{name}.spec.ts"
        helpers.write(self.pw / rel, "test('Buy boots', async () => {});\n")
        helpers.write(self.pw / "Apps" / "shop" / ".generated-names.json",
                      json.dumps({"$test files": {"playwright-ts": {name: name}}}))
        return rel

    def run_published(self, rel, status="passed"):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, job_dir)
        spec = {"title": "Buy boots", "file": rel, "tags": [], "tests": [
            {"projectName": "chromium", "status": "expected", "annotations": [], "results": [
                {"status": status, "duration": 1000, "steps": [{"title": "open", "duration": 1, "steps": []}],
                 "attachments": []}]}]}
        (job_dir / "results.json").write_text(json.dumps(
            {"config": {"rootDir": str(self.pw.resolve())}, "suites": [{"title": rel, "file": rel, "specs": [spec]}]}),
            encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        self.p.store.update_job(job, status="DONE", ended_at=time.time(), started_at=time.time() - 5)
        return job, self.p._finish_suite_run(self.p.store.get_job(job))

    def test_fwr_a_a_framework_run_names_the_test_by_its_test_case(self):
        rel = self.publish_a_test()
        job, summary = self.run_published(rel)
        self.assertEqual([t["test"] for t in summary["tests"]], ["buy_boots"], "not 'pw:<file>::<title>'")
        self.assertEqual([r["test"] for r in self.p.store.rows("step_outcomes", {"job_id": job})], ["buy_boots"])

    def test_fwr_a_the_same_test_from_both_ways_of_running_it_counts_once(self):
        rel = self.publish_a_test()
        pipeline = self.p.store.create_job("run", title="run", command=["x"], params={"options": {"mode": "live"}})
        self.p.store.update_job(pipeline, status="DONE", started_at=time.time() - 20, ended_at=time.time() - 10,
                                summary={"tests": [{"test": "buy_boots", "status": "PASS", "run": "PASS", "seconds": 3}]})
        self.run_published(rel)
        runs = [r for r in self.p.run_history.runs(mode=None) if r["test"].endswith("buy_boots")]
        self.assertEqual({r["test"] for r in runs}, {"buy_boots"}, "one identity in the history")
        self.assertEqual(len(runs), 2)
        rows = [r for r in self.p.flakiness.report()["tests"] if "buy_boots" in r["test"]]
        self.assertEqual([r["test"] for r in rows], ["buy_boots"], "one row in flakiness")

    def test_fwr_a_a_test_quarantined_by_its_test_case_name_stays_out_of_a_framework_run(self):
        rel = self.publish_a_test()
        fw = self.p.frameworks
        argv, _cwd, _env, params, _title = fw.run_command({"framework": "pw", "suites": ["."]}, fw.job_dir(),
                                                          ["buy_boots"])
        pattern = argv[argv.index("--grep-invert") + 1]
        self.assertEqual(pattern, r"(?:^|[\\/ ])buy_boots\.spec\.ts(?= |$)")
        # the whole file name only: a quarantined boots.spec.ts never holds buy_boots.spec.ts (Playwright matches the
        # pattern against the title path: project, file, describe and test titles joined by spaces)
        import re
        self.assertRegex(f"chromium {rel} Buy boots", pattern)
        self.assertRegex(r"chromium Apps\shop\playwright-ts\tests\buy_boots.spec.ts Buy boots", pattern)
        self.assertIsNone(re.search(pattern, "chromium Apps/shop/playwright-ts/tests/my_buy_boots.spec.ts Buy boots"))
        self.assertIsNone(re.search(pattern, "chromium Apps/shop/playwright-ts/tests/buy_boots.spec.tsx Buy boots"))
        self.assertEqual(params["excluded"], [rel])
        # the way the portal does it: a test seen in a framework run is quarantined by its test case's name
        self.run_published(rel)
        self.p.flakiness.quarantine("buy_boots", "unstable")
        argv, *_ = fw.run_command({"framework": "pw", "suites": ["."]}, fw.job_dir(),
                                  list(self.p.flakiness.quarantined()))
        self.assertIn("--grep-invert", argv)
        argv, *_ = fw.run_command({"framework": "pw", "suites": ["."], "include_quarantined": True}, fw.job_dir(),
                                  ["buy_boots"])
        self.assertNotIn("--grep-invert", argv)
        argv, *_ = fw.run_command({"framework": "pw", "suites": ["."]}, fw.job_dir(), ["another_test"])
        self.assertNotIn("--grep-invert", argv)

    def test_fwr_a_a_pytest_framework_deselects_the_quarantined_test_file(self):
        """A Playwright Python (pytest) framework leaves a test quarantined by its test case's name out with --deselect
        of its published file; include_quarantined runs it."""
        from qeip.frameworks import published_specs
        py = self.paths.repo / "ws" / "pw-py"
        helpers.write(py / "conftest.py", "import pytest\n")
        helpers.write(py / "requirements.txt", "pytest\npytest-playwright\n")
        helpers.write(py / "Apps" / "shop" / ".generated-names.json",
                      json.dumps({"$test files": {"playwright-py": {"buy_boots": "buy_boots"}}}))
        rel = next(r for r, t in published_specs(py).items() if t == "buy_boots" and "/playwright-py/" in r)
        helpers.write(py / rel, "def test_buy_boots():\n    pass\n")
        fw = self.p.frameworks
        fw.list(refresh=True)
        argv, _cwd, _env, params, _title = fw.run_command({"framework": "pw-py", "suites": ["."]}, fw.job_dir(),
                                                          ["buy_boots"])
        self.assertEqual(argv[argv.index("--deselect") + 1], rel)
        self.assertEqual(params["excluded"], [rel])
        argv, _cwd, _env, params, _title = fw.run_command({"framework": "pw-py", "suites": ["."], "include_quarantined": True},
                                                          fw.job_dir(), ["buy_boots"])
        self.assertNotIn("--deselect", argv)
        self.assertEqual(params["excluded"], [])

    def test_report_into_the_ledger(self):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, job_dir)
        text = json.dumps(report(self.pw.resolve())).replace("{job}", str(job_dir).replace("\\", "/"))
        (job_dir / "results.json").write_text(text, encoding="utf-8")
        (job_dir / "report").mkdir()
        (job_dir / "report" / "index.html").write_text("<html></html>", encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        self.p.store.update_job(job, status="DONE")
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        self.assertEqual(summary["execution_report"], "report/index.html")
        tests = {t["name"]: t for t in summary["tests"]}
        self.assertEqual({n: t["run"] for n, t in tests.items()},
                         {"checkout @smoke": "FAIL", "Cart › adds a product": "PASS", 'Cart › a coupon "SAVE" works': "SKIP"})
        self.assertEqual(summary["totals"], {"FAIL": 1, "PASS": 1, "SKIP": 1})
        self.assertEqual(summary["kind"], "playwright")
        failed = tests["checkout @smoke"]
        self.assertTrue(failed["next_action"]["title"], "NEW-130: a failed suite test has its next action")
        self.assertNotIn("next_action", tests["Cart › adds a product"])
        self.assertEqual(failed["test"], "pw:tests/cart.spec.ts::checkout @smoke")
        self.assertEqual(failed["message"], "expect(received).toBe(expected)", "colour codes removed")
        self.assertEqual(failed["attachments"], ["artifacts/x/test-failed-1.png"])
        self.assertEqual((tests["Cart › adds a product"]["attempts"], tests["Cart › adds a product"]["seconds"]), (2, 2.0))
        steps = self.p.store.rows("step_outcomes", {"job_id": job})
        self.assertEqual([(r["test"], r["step_text"], r["result"]) for r in steps],
                         [("pw:tests/cart.spec.ts::Cart › adds a product", "open the shop", "PASS")])

    def test_a_typed_secret_in_expected_received_is_masked(self):
        """NEW-22 misuse: a failing assertion's Received text (test message, step error, report error) holds a
        value typed from a credential whose name no secret word matches, or from a secret server variable."""
        from unittest import mock
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, job_dir)
        data = report(self.pw.resolve())
        failing = data["suites"][0]["specs"][0]["tests"][0]["results"][-1]
        received = ("expect(locator).toHaveValue(expected)\nExpected: \"\"\nReceived: \"Tr0ub4dor&3\"\n"
                    "Received: \"zq-Env-77\"")
        failing["error"] = {"message": received}
        failing["steps"] = [{"title": "type the word", "error": {"message": received}}]
        data["errors"] = [{"message": "global setup: Received \"Tr0ub4dor&3\""}]
        (job_dir / "results.json").write_text(json.dumps(data).replace("{job}", str(job_dir).replace("\\", "/")),
                                              encoding="utf-8")
        job = self.p.store.create_job("suite", app="shop", env="qa", title=title, command=argv, params=params)
        with mock.patch.object(self.p.apps, "env_secret_values", return_value={"login.word": "Tr0ub4dor&3"}), \
                mock.patch.dict("os.environ", {"QE_SECRET_SIGN_IN": "zq-Env-77"}):
            summary = self.p._finish_suite_run(self.p.store.get_job(job))
        stored = json.dumps([summary, self.p.store.rows("step_outcomes", {"job_id": job}),
                             self.p.store.get_job(job)], default=str)
        for value in ("Tr0ub4dor&3", "zq-Env-77", "tr0ub4dor&3".upper()):
            self.assertNotIn(value, stored)
        failed = next(t for t in summary["tests"] if t["run"] == "FAIL")
        self.assertIn("Received: \"••••••\"", failed["message"])
        self.assertEqual(summary["errors"], ["global setup: Received \"••••••\""])

    def test_every_row_field_and_the_raw_results_file_are_masked(self):
        """NEW-48: every text field of a row (not only message, keyword...), a switch value is no secret, and the
        raw results.json the run wrote is masked on disk after the run."""
        from unittest import mock
        from qeip.playwright_results import mask_rows, mask_text
        rows = mask_rows([{"title": "login as zq-Env-77", "tags": ["zq-Env-77"], "n": 5}], {"zq-Env-77"})
        self.assertEqual(rows, [{"title": "login as ••••••", "tags": ["••••••"], "n": 5}])
        self.assertEqual(mask_text("use_auth is true", {"true"}), "use_auth is true")
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, job_dir)
        data = report(self.pw.resolve())
        data["errors"] = [{"message": "Received \"Tr0ub4dor&3\""}]
        (job_dir / "results.json").write_text(json.dumps(data).replace("{job}", str(job_dir).replace("\\", "/")),
                                              encoding="utf-8")
        (job_dir / "junit.xml").write_text('<testcase message="Tr0ub4dor&amp;3"/>', encoding="utf-8")
        job = self.p.store.create_job("suite", app="shop", env="qa", title=title, command=argv, params=params)
        with mock.patch.object(self.p.apps, "env_secret_values", return_value={"login.word": "Tr0ub4dor&3"}):
            self.p._finish_suite_run(self.p.store.get_job(job))
        self.assertNotIn("Tr0ub4dor", (job_dir / "results.json").read_text(encoding="utf-8"))
        self.assertNotIn("Tr0ub4dor", (job_dir / "junit.xml").read_text(encoding="utf-8"))

    def test_a_referenced_env_value_with_a_plain_name_is_a_secret(self):
        """NEW-45: the value of a ${env:NAME} the run's variables reference is masked whatever NAME is."""
        from unittest import mock
        job = {"command": ["--variable", "WORD:${env:PLAIN_NAME}"], "app": None, "env": None}
        with mock.patch.dict("os.environ", {"PLAIN_NAME": "zq-Plain-55", "OTHER": "never-used-1"}):
            values = self.p._run_secret_values(job)
        self.assertIn("zq-Plain-55", values)
        self.assertNotIn("never-used-1", values)

    def test_a_dry_run_and_a_spec_that_does_not_load(self):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"], "dryrun": True}, job_dir)
        listed = report(self.pw.resolve())
        for spec in listed["suites"][0]["specs"] + listed["suites"][0]["suites"][0]["specs"]:
            spec["tests"][0]["results"] = []
        listed["errors"] = [{"message": "\x1b[31mError: tests/broken.spec.ts: Unexpected token (3:4)\x1b[39m"}]
        (job_dir / "results.json").write_text(json.dumps(listed), encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        self.assertEqual(summary["totals"], {"PASS": 3}, "a dry run: each listed test loads")
        self.assertEqual(summary["errors"], ["Error: tests/broken.spec.ts: Unexpected token (3:4)"])

    def _python_project(self):
        py = self.paths.repo / "ws" / "pw-py"
        helpers.write(py / "conftest.py", "import pytest\n")
        helpers.write(py / "requirements.txt", "pytest\npytest-playwright\n")
        helpers.write(py / "pytest.ini", "[pytest]\ntestpaths = tests\n")
        helpers.write(py / "tests" / "test_cart.py", "def test_a():\n    pass\n")
        self.p.frameworks.list(refresh=True)
        return py

    def test_a_whole_framework_run_leaves_the_api_tests_out_by_their_tag_in_each_runner(self):
        """NEW-75: the map's api tag is excluded through each runner's own option; nothing else changes."""
        py = self._python_project()
        for name, root, spec, needle in (("pw", self.pw, "x.spec.ts", "--grep-invert"), ("pw-py", py, "test_x.py", "-m")):
            for app in ("a", "b"):
                helpers.write(root / "Apps" / app / "api" / "tests" / spec, "// built API test\n")
            self.p.frameworks.list(refresh=True)
            for suites in (["."], ["Apps"]):
                with self.subTest(framework=name, suites=suites):
                    argv, _, _, params, title = self.p.frameworks.run_command(
                        {"framework": name, "suites": suites}, self.p.frameworks.job_dir())
                    self.assertIn(needle, argv)
                    flag = next(a for a in argv if "api_test" in a)           # the grep or the marker expression
                    self.assertTrue(flag.endswith("@api_test") or flag == "not api_test", flag)
                    self.assertEqual(params["api_tests_left_out"], ["Apps/a/api", "Apps/b/api"])
                    self.assertTrue(title.endswith("(API tests left out)"))
            argv, _, _, params, _ = self.p.frameworks.run_command(
                {"framework": name, "suites": ["Apps/a/api/tests"]}, self.p.frameworks.job_dir())
            self.assertNotIn("api_tests_left_out", params, "asked for: nothing is left out")
            self.assertFalse(any("api_test" in a for a in argv))
            import shutil
            for app in ("a", "b"):
                shutil.rmtree(root / "Apps" / app)
            self.p.frameworks.list(refresh=True)
            argv, _, _, params, _ = self.p.frameworks.run_command(
                {"framework": name, "suites": ["."]}, self.p.frameworks.job_dir())
            self.assertFalse(any("api_test" in a for a in argv), "no API tests built: the command is as before")
            self.assertNotIn("api_tests_left_out", params)

    def test_the_run_button_plans_pytest_for_a_python_project(self):
        # RUL-27: the portal's run of a Python Playwright project is pytest, results in JUnit XML; tags are refused
        from unittest import mock
        self._python_project()
        req = {"framework": "pw-py", "suites": ["tests"]}
        with mock.patch.object(self.p.runner, "submit", return_value="J1") as submit:
            self.assertEqual(self.p.submit_suite_run(req, approved=True), "J1")
        argv, kw = submit.call_args[0][1], submit.call_args[1]
        self.assertEqual(argv[1:3], ["-m", "pytest"])
        self.assertTrue(any(a.startswith("--junitxml=") and a.endswith("results.xml") for a in argv))
        self.assertEqual((kw["params"]["results_file"], kw["params"]["results_format"]), ("results.xml", "junit"))
        for bad in ({"include": ["smoke"]}, {"exclude": ["smoke"]}):
            with self.assertRaises(ValueError) as caught:
                self.p.frameworks.run_command(dict(req, **bad), self.p.frameworks.job_dir())
            self.assertIn("cannot select by tag", str(caught.exception))

    def test_a_python_run_is_read_from_junit_into_the_ledger(self):
        py = self._python_project()
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw-py", "suites": ["tests"]}, job_dir)
        (job_dir / "results.xml").write_text(
            '<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="4">'
            '<testcase classname="tests.test_cart" name="test_a" time="0.51"/>'
            '<testcase classname="tests.test_cart.TestPay" name="test_b" time="1.26">'
            '<failure message="assert 1 == 2">trace</failure></testcase>'
            '<testcase classname="tests.test_cart" name="test_c" time="0.0"><skipped message="later"/></testcase>'
            '<testcase classname="tests.test_cart" name="test_d" time="0.1"><error message="fixture boom">t</error></testcase>'
            '</testsuite></testsuites>', encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        got = {t["name"]: (t["run"], t["seconds"], t["message"]) for t in summary["tests"]}
        self.assertEqual(got, {"test_a": ("PASS", 0.5, ""), "TestPay › test_b": ("FAIL", 1.3, "assert 1 == 2"),
                               "test_c": ("SKIP", 0.0, ""), "test_d": ("FAIL", 0.1, "fixture boom")})
        self.assertEqual(summary["totals"], {"PASS": 1, "FAIL": 2, "SKIP": 1})
        self.assertEqual(summary["tests"][0]["test"], "pw-py:tests/test_cart.py::test_a")

    # ---------------- FWR-D: a pytest framework's failed tests run again by pytest's own test address ----------------

    JUNIT_FAILED = (
        '<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="5">'
        '<testcase classname="tests.sub.test_deep" name="test_login" time="0.1"><failure message="x">t</failure></testcase>'
        '<testcase classname="tests.sub.test_deep" name="test_login_and_pay" time="0.1"/>'
        '<testcase classname="tests.test_cart.TestPay" name="test_card" time="0.1"><failure message="x">t</failure></testcase>'
        '<testcase classname="tests.test_cart" name="test_size[xl-red]" time="0.1"><failure message="x">t</failure></testcase>'
        '<testcase classname="tests.gone.test_lost" name="test_lost" time="0.1"><failure message="x">t</failure></testcase>'
        '</testsuite></testsuites>')

    def _failed_pytest_job(self):
        from qeip import rerun
        py = self._python_project()
        helpers.write(py / "tests" / "sub" / "test_deep.py", "def test_login():\n    pass\ndef test_login_and_pay():\n    pass\n")
        helpers.write(py / "tests" / "test_cart.py", "def test_a():\n    pass\n")
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw-py", "suites": ["tests"]}, job_dir)
        (job_dir / "results.xml").write_text(self.JUNIT_FAILED, encoding="utf-8")
        job_id = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job_id))
        self.p.store.update_job(job_id, status="FAILED")
        return py, rerun, self.p.store.get_job(job_id), summary

    def test_fwr_d_a_failed_pytest_test_runs_again_by_exactly_its_node_id(self):
        _py, rerun, job, _summary = self._failed_pytest_job()
        _kind, request = rerun.request_of(job, failed=True)
        fw = self.p.frameworks
        argv, _cwd, _env, params, _title = fw.run_command(request, fw.job_dir())
        addresses = argv[argv.index("pytest") + 1:]
        addresses = [a for a in addresses if "::" in a]
        self.assertEqual(addresses, ["tests/sub/test_deep.py::test_login", "tests/test_cart.py::TestPay::test_card",
                                     "tests/test_cart.py::test_size[xl-red]"], "sub-folder, class, parametrized")
        self.assertNotIn("-k", argv)
        self.assertNotIn("tests", argv, "the addresses are given in place of the suites")
        self.assertEqual(params["suites"], ["tests"], "the job's suites are kept for Run again")
        self.assertEqual([r["name"] for r in params["not_rerun"]], ["test_lost"], "no known file: refused, others run")
        self.assertIn("not known", params["not_rerun"][0]["why"])

    def test_fwr_d_a_quarantined_test_never_runs_in_a_pytest_rerun(self):
        """Held by its exact id: deselected by its node id (the same address rule), and a pick of it is listed as
        not run, "quarantined"; the other picks run. include_quarantined lifts it."""
        py = self._python_project()
        helpers.write(py / "tests" / "sub" / "test_deep.py", "def test_login():\n    pass\ndef test_other():\n    pass\n")
        fw = self.p.frameworks
        held = ["pw-py:tests/sub/test_deep.py::test_login"]
        picks = [{"name": "test_login", "path": "tests/sub/test_deep.py"},
                 {"name": "test_other", "path": "tests/sub/test_deep.py"}]
        argv, _c, _e, params, _t = fw.run_command({"framework": "pw-py", "suites": ["tests"], "test_exact": picks},
                                                  fw.job_dir(), held)
        listing = [a for a in argv if a.startswith("--valiqe-deselect=")]
        self.assertEqual(len(listing), 1, "exact deselection by VALIQE's own plugin, not pytest's prefix --deselect")
        self.assertEqual(Path(listing[0].split("=", 1)[1]).read_text(encoding="utf-8").split(), ["tests/sub/test_deep.py::test_login"])
        self.assertNotIn("--deselect", argv)
        self.assertEqual(argv[-1], "tests/sub/test_deep.py::test_other", "only the other pick runs")
        self.assertEqual(params["excluded"], held)
        self.assertEqual(params["not_rerun"], [{"name": "test_login", "why": "quarantined"}])
        argv, *_rest = fw.run_command({"framework": "pw-py", "suites": ["tests"]}, fw.job_dir(), held)
        self.assertTrue(any(a.startswith("--valiqe-deselect=") for a in argv), "a plain run leaves it out too")
        argv, _c, _e, params, _t = fw.run_command(
            {"framework": "pw-py", "suites": ["tests"], "test_exact": picks, "include_quarantined": True}, fw.job_dir(), held)
        self.assertFalse(any(a.startswith("--valiqe-deselect") for a in argv))
        self.assertNotIn("not_rerun", params)
        with self.assertRaises(ValueError) as caught:      # only a quarantined test picked: nothing to run
            fw.run_command({"framework": "pw-py", "suites": ["tests"], "test_exact": picks[:1]}, fw.job_dir(), held)
        self.assertIn("quarantined", str(caught.exception))

    def test_fwr_d_a_real_pytest_run_drops_only_the_exact_quarantined_id(self):
        import os
        import subprocess
        import sys
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not importable by this Python")
        py = self._python_project()
        helpers.write(py / "tests" / "test_login.py",
                      "import pytest\n\ndef test_login():\n    pass\n\ndef test_login_admin():\n    pass\n\n"
                      "@pytest.mark.parametrize('who', ['x', 'y'])\ndef test_login_as(who):\n    pass\n\n"
                      "@pytest.mark.parametrize('who', ['x', 'y'])\ndef test_login2(who):\n    pass\n")
        fw = self.p.frameworks
        held = ["pw-py:tests/test_login.py::test_login", "pw-py:tests/test_login.py::test_login2[x]"]
        argv, cwd, env, params, _t = fw.run_command({"framework": "pw-py", "suites": ["tests/test_login.py"]}, fw.job_dir(), held)
        self.assertEqual(params["excluded"], held)
        run = subprocess.run([sys.executable] + argv[1:] + ["--collect-only", "-q"], cwd=cwd,
                             env=dict(os.environ, **env), capture_output=True, text=True, timeout=120)
        lines = [x.strip() for x in (run.stdout + run.stderr).splitlines()]
        self.assertNotIn("tests/test_login.py::test_login", lines)
        self.assertNotIn("tests/test_login.py::test_login2[x]", lines)
        for kept in ("test_login_admin", "test_login_as[x]", "test_login_as[y]", "test_login2[y]"):
            self.assertIn("tests/test_login.py::" + kept, lines, run.stdout + run.stderr)

    def test_fwr_d_a_quarantined_id_that_cannot_be_applied_is_named_with_its_reason(self):
        self._python_project()
        fw = self.p.frameworks
        held = ["pw-py:tests/test_cart.py::test_a", "pw-py:tests/gone.py::test_x"]
        _argv, _c, _e, params, _t = fw.run_command({"framework": "pw-py", "suites": ["tests"]}, fw.job_dir(), held)
        self.assertEqual(params["excluded"], ["pw-py:tests/test_cart.py::test_a"], "only what is really left out")
        self.assertEqual(params["quarantine_not_applied"], [{"id": "pw-py:tests/gone.py::test_x", "why": "file no longer exists"}])

    def test_fwr_d_a_pick_outside_the_runs_suites_is_refused(self):
        py = self._python_project()
        helpers.write(py / "Apps" / "y" / "api" / "tests" / "test_z.py", "def test_z():\n    pass\n")
        fw = self.p.frameworks
        with self.assertRaises(ValueError) as caught:
            fw.run_command({"framework": "pw-py", "suites": ["tests"],
                            "test_exact": [{"name": "test_z", "path": "Apps/y/api/tests/test_z.py"}]}, fw.job_dir())
        self.assertIn("not in the suites this run was asked for", str(caught.exception))

    def test_fwr_d_junit_classnames_are_read_from_the_rootdir_the_run_used(self):
        py = self._python_project()
        helpers.write(py / "sub" / "pytest.ini", "[pytest]\n")
        helpers.write(py / "sub" / "tests" / "test_s.py", "def test_s():\n    pass\n")
        helpers.write(py / "tests" / "test_s.py", "def test_s():\n    pass\n")
        helpers.write(py / "tests" / "test_root_only.py", "def test_r():\n    pass\n")
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, _c, _e, params, title = fw.run_command({"framework": "pw-py", "suites": ["sub/tests"]}, job_dir)
        self.assertEqual(params["rootdir"], "sub")
        (job_dir / "results.xml").write_text(
            '<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="2">'
            '<testcase classname="tests.test_s" name="test_s"><failure message="x">t</failure></testcase>'
            '<testcase classname="tests.test_root_only" name="test_r"><failure message="x">t</failure></testcase>'
            '</testsuite></testsuites>', encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        got = {t["name"]: t.get("file_path") for t in summary["tests"]}
        self.assertEqual(got, {"test_s": "sub/tests/test_s.py", "test_r": None},
                         "the sub-folder's file, not the root's of the same name; a file not there stays unknown")

    def test_fwr_d_only_unknown_files_refuse_the_whole_rerun_plainly(self):
        fw = self.p.frameworks
        self._python_project()
        with self.assertRaises(ValueError) as caught:
            fw.run_command({"framework": "pw-py", "suites": ["tests"], "test_exact": [{"name": "test_lost"}]}, fw.job_dir())
        self.assertIn("file it is in is not known", str(caught.exception))

    def test_fwr_d_a_hostile_node_id_is_refused(self):
        fw = self.p.frameworks
        py = self._python_project()
        helpers.write(py.parent / "outside.py", "def test_x():\n    pass\n")
        for path, name in (("/etc/passwd", "test_a"), ("C:/Windows/x.py", "test_a"), ("../outside.py", "test_x"),
                           ("tests/../../outside.py", "test_x"), ("-k x", "test_a"), ("--co", "test_a"),
                           ("tests/test_cart.py", "-k x"), ("tests/test_cart.py", "--co"),
                           ("tests/missing.py", "test_a")):
            with self.subTest(path=path, name=name):
                with self.assertRaises(ValueError) as caught:
                    fw.run_command({"framework": "pw-py", "suites": ["tests"],
                                    "test_exact": [{"name": name, "path": path}]}, fw.job_dir())
                self.assertIn("test_exact", caught.exception.args[0])

    def test_fwr_d_robot_and_typescript_commands_are_unchanged_by_a_path(self):
        from qeip.frameworks import exact_patterns, run_map
        for target in ("robot", "playwright-ts"):
            run = run_map(target)
            plain = exact_patterns(run, [{"name": "A test", "file": "a.spec.ts", "project": None}], {})
            with_path = exact_patterns(run, [{"name": "A test", "file": "a.spec.ts", "project": None, "path": "x/a.spec.ts"}], {})
            self.assertEqual(plain, with_path, target)

    def test_fwr_d_a_real_pytest_run_reruns_only_the_failed_test(self):
        import os
        import subprocess
        import sys
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not importable by this Python")
        py = self._python_project()
        helpers.write(py / "tests" / "sub" / "test_deep.py",
                      "def test_login():\n    assert False\n\ndef test_login_and_pay():\n    assert False\n\n"
                      "class TestPay:\n    def test_card(self):\n        pass\n")
        fw = self.p.frameworks
        request = {"framework": "pw-py", "suites": ["tests"],
                   "test_exact": [{"name": "test_login", "path": "tests/sub/test_deep.py"}]}
        argv, cwd, env, _params, _title = fw.run_command(request, fw.job_dir())
        argv = [a for a in argv if a != "-p" and "valiqe_pytest_steps" not in a and not a.startswith("--valiqe")]
        run = subprocess.run([sys.executable] + argv[1:] + ["-v"], cwd=cwd, env=dict(os.environ, **env),
                             capture_output=True, text=True, timeout=120)
        self.assertIn("test_deep.py::test_login FAILED", run.stdout, run.stdout + run.stderr)
        self.assertNotIn("test_login_and_pay", run.stdout)
        self.assertNotIn("test_card", run.stdout)


    STEP_TESTS = """import json
import os


def step(page, step_id, keyword, body):
    # the stand-in of support.step: one JSON line per step, to the file the run names
    state = {"step": step_id, "keyword": keyword, "status": "PASS", "message": ""}
    try:
        return body()
    except Exception as error:
        state.update(status="FAIL", message=str(error))
        raise
    finally:
        with open(os.environ["QE_STEP_RESULTS"], "a", encoding="utf-8") as out:
            out.write(json.dumps(state) + "\\n")


def test_ok():
    # Open the shop
    step(None, "1", "open_shop", lambda: 1)
    # Add a product to the cart
    step(None, "2", "add_product", lambda: 2)


def test_broken():
    # Open the cart
    step(None, "1", "open_cart", lambda: 1)
    # Pay by card
    step(None, "2", "pay", lambda: 1 / 0)
"""

    def test_a_python_run_with_the_step_recorder_stores_its_steps(self):
        # DEC-24: pytest's JUnit has no steps; the run loads VALIQE's own plugin (-p, PYTHONPATH: no install) and the
        # portal stores the steps it wrote as step rows
        import os
        import subprocess
        import sys
        py = self._python_project()
        helpers.write(py / "tests" / "test_steps.py", self.STEP_TESTS)
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, cwd, env, params, title = fw.run_command({"framework": "pw-py", "suites": ["tests/test_steps.py"]}, job_dir)
        self.assertIn("-p", argv)
        self.assertIn("valiqe_pytest_steps", argv)
        self.assertIn(f"--valiqe-steps={job_dir / 'steps.json'}", argv)
        self.assertEqual(params["steps_file"], "steps.json")
        self.assertIn("script_support", env["PYTHONPATH"])
        try:
            import pytest  # noqa: F401
        except ImportError:
            self.skipTest("pytest is not importable by this Python")
        run = subprocess.run([sys.executable] + argv[1:], cwd=cwd, env=dict(os.environ, **env),
                             capture_output=True, text=True, timeout=120)
        self.assertTrue((job_dir / "results.xml").is_file(), run.stdout + run.stderr)
        self.assertTrue((job_dir / "steps.json").is_file(), run.stdout + run.stderr)
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        got = {t["name"]: (t["run"], t["step_counts"]) for t in summary["tests"]}
        self.assertEqual(got, {"test_ok": ("PASS", {"PASS": 2}), "test_broken": ("FAIL", {"PASS": 1, "FAIL": 1})})
        rows = self.p.store.rows("step_outcomes", {"job_id": job})
        self.assertEqual(sorted((r["test"].split("::")[-1], r["step_no"], r["step_text"], r["result"]) for r in rows),
                         [("test_broken", 1, "Open the cart", "PASS"), ("test_broken", 2, "Pay by card", "FAIL"),
                          ("test_ok", 1, "Open the shop", "PASS"), ("test_ok", 2, "Add a product to the cart", "PASS")])
        failed = next(r for r in rows if r["result"] == "FAIL")
        self.assertIn("division by zero", failed["message"])
        self.assertEqual(failed["detail"]["label"], "2")
        # a step file the run already named still gets its lines (the recorder only adds its own per test)
        earlier = job_dir / "earlier.jsonl"
        again = subprocess.run([sys.executable] + argv[1:], cwd=cwd, capture_output=True, text=True, timeout=120,
                               env=dict(os.environ, **env, QE_STEP_RESULTS=str(earlier)))
        self.assertEqual(len(earlier.read_text(encoding="utf-8").splitlines()), 4, again.stdout + again.stderr)

    def test_the_step_recorder_keeps_the_python_path_the_run_already_had(self):
        # DEC-24: the recorder's folder goes first; a PYTHONPATH the portal or project had is kept after it
        import os
        from unittest import mock
        self._python_project()
        fw = self.p.frameworks
        with mock.patch.dict(os.environ, {"PYTHONPATH": "keep-me"}):
            env = fw.run_command({"framework": "pw-py", "suites": ["tests"]}, fw.job_dir())[2]
        parts = env["PYTHONPATH"].split(os.pathsep)
        self.assertEqual(parts[1:], ["keep-me"])
        self.assertTrue(parts[0].replace("\\", "/").endswith("script_support/py"), parts[0])

    def test_a_server_or_an_off_setting_leaves_the_python_run_command_as_it_was(self):
        # DEC-24: only in the dev system; frameworks.python_steps: auto (dev on, server off), on, off
        self._python_project()
        fw = self.p.frameworks
        req = {"framework": "pw-py", "suites": ["tests"]}

        def plan():
            argv, cwd, env, params, title = fw.run_command(req, fw.job_dir())
            return argv, env, params

        self.assertTrue(fw.python_steps_on(), "the dev system: on")
        argv, env, params = plan()
        self.assertIn("valiqe_pytest_steps", argv)
        fw.serves_network = True
        off_argv, off_env, off_params = plan()
        self.assertFalse(fw.python_steps_on(), "a server: off")
        self.assertNotIn("valiqe_pytest_steps", " ".join(off_argv))
        self.assertNotIn("PYTHONPATH", off_env)
        self.assertNotIn("steps_file", off_params)
        self.assertEqual(len(argv) - 3, len(off_argv), "only the recorder's three arguments are left out")
        self.p.settings.save({"frameworks.python_steps": "on"})
        self.assertTrue(fw.python_steps_on(), "set on: a server adds it too")
        self.p.settings.save({"frameworks.python_steps": "off"})
        fw.serves_network = False
        self.assertFalse(fw.python_steps_on(), "set off: the dev system leaves it out")
        self.assertEqual(plan()[0][1:3], ["-m", "pytest"])
        self.assertNotIn("valiqe_pytest_steps", " ".join(plan()[0]))
        self.p.settings.save({"frameworks.python_steps": "auto"})
        fw.serves_network = False
        dry = fw.run_command(dict(req, dryrun=True), fw.job_dir())
        self.assertNotIn("valiqe_pytest_steps", " ".join(dry[0]), "a dry run runs no test: no recorder")

    def test_a_python_dry_run_lists_its_tests_from_the_job_log(self):
        # NEW-16: pytest --collect-only writes no results.xml; the tests are the node ids its log lists
        self._python_project()
        fw = self.p.frameworks
        argv, cwd, env, params, title = fw.run_command({"framework": "pw-py", "suites": ["tests"], "dryrun": True},
                                                       fw.job_dir())
        self.assertIn("--collect-only", argv)
        self.assertIn("-q", argv)
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        log = self.paths.repo / "dry.log"
        log.write_text("tests/test_cart.py::test_a\ntests/test_cart.py::TestPay::test_b[x-1]\n"
                       "tests/test_cart.py::test_a\n\n2 tests collected in 0.01s\n", encoding="utf-8")
        self.p.store.update_job(job, log_path=str(log))
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        self.assertEqual([t["name"] for t in summary["tests"]], ["test_a", "TestPay › test_b[x-1]"])
        self.assertEqual(summary["totals"], {"PASS": 2})
        self.assertEqual(summary["tests"][0]["test"], "pw-py:tests/test_cart.py::test_a")

    def test_a_missing_report(self):
        fw = self.p.frameworks
        argv, cwd, env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, fw.job_dir())
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        summary = self.p._finish_suite_run(self.p.store.get_job(job))
        self.assertEqual(summary["tests"], [])
        self.assertIn("results.json", summary["note"])


if __name__ == "__main__":
    unittest.main()


class ReportServing(unittest.TestCase):
    """Playwright's HTML report is served sandboxed; it needs a storage of its own to start."""

    def test_only_a_playwright_report_gets_the_storage_shim_before_its_scripts(self):
        from qeip.playwright_results import STORAGE_SHIM, with_report_storage
        report = b"<!DOCTYPE html><html><head><script>window.playwrightReportBase64 = 'x'</script></head></html>"
        served = with_report_storage(report, "text/html; charset=utf-8")
        self.assertIn(STORAGE_SHIM, served)
        self.assertLess(served.index(STORAGE_SHIM), served.index(b"playwrightReportBase64"))
        robot_log = b"<html><head></head><body>Robot log</body></html>"
        self.assertEqual(with_report_storage(robot_log, "text/html"), robot_log)
        self.assertEqual(with_report_storage(report, "image/png"), report)


class FailureRecordTests(unittest.TestCase):
    """TRI-D: a framework run keeps one neutral record per failed step (where, message, log lines, screenshots) in
    its results folder, and the Failure triage items of the run show them."""

    setUp, tearDown = PlaywrightFrameworkTests.setUp, PlaywrightFrameworkTests.tearDown
    SECRET = "Tr1D-secret-value"

    def finished(self, specs):
        fw = self.p.frameworks
        job_dir = fw.job_dir()
        argv, _cwd, _env, params, title = fw.run_command({"framework": "pw", "suites": ["tests"]}, job_dir)
        (job_dir / "shot.png").write_bytes(b"\x89PNG")
        text = json.dumps({"config": {"rootDir": str(self.pw.resolve())},
                           "suites": [{"title": "t.spec.ts", "file": "tests/t.spec.ts", "specs": specs}]})
        (job_dir / "results.json").write_text(text.replace("{job}", str(job_dir).replace("\\", "/")), encoding="utf-8")
        job = self.p.store.create_job("suite", title=title, command=argv, params=params)
        self.p.store.update_job(job, status="DONE", ended_at=time.time(), started_at=time.time() - 5)
        self.p._finish_suite_run(self.p.store.get_job(job))
        return job, job_dir

    def spec(self, title, steps, shots=("{job}/shot.png",), out=""):
        att = [{"name": "screenshot", "contentType": "image/png", "path": str(shot)} for shot in shots]
        err = {"message": f"expect(received).toBe(expected) value {self.SECRET}"}
        return {"title": title, "file": "tests/t.spec.ts", "tags": [], "tests": [
            {"projectName": "chromium", "status": "unexpected", "annotations": [], "results": [
                {"status": "failed", "duration": 10, "error": err, "steps": steps, "attachments": att,
                 "stdout": [{"text": out}]}]}]}

    def test_a_failed_step_has_its_message_log_and_screenshot_and_a_secret_is_hidden(self):
        self.p._run_secret_values = lambda job: {self.SECRET}
        steps = [{"title": "open the cart", "steps": []},
                 {"title": "pay", "steps": [], "error": {"message": f"payment failed {self.SECRET}"}}]
        specs = [self.spec("pay", steps, out=f"token {self.SECRET}\nloaded the cart\n")]
        job, folder = self.finished(specs)
        records = json.loads((folder / "failures.json").read_text(encoding="utf-8"))
        self.assertTrue(records and records[0]["step_text"] == "pay")
        self.assertNotIn(self.SECRET, json.dumps(records), "masked before it is kept")
        _info, items = self.p.triage_agent.items(f"job:{job}")
        item = next(i for i in items if i["step_text"] == "pay")
        self.assertIn("loaded the cart", item["log"])
        self.assertEqual(item["screenshots"], ["shot.png"])
        self.assertNotIn(self.SECRET, json.dumps(items))
        rows = self.p.store.rows("step_outcomes", {"job_id": job})
        self.assertFalse(any("failure" in (r.get("detail") or {}) for r in rows), "one copy: the record")

    def test_a_failed_test_without_a_failed_step_is_an_item_with_its_record(self):
        job, folder = self.finished([self.spec("no steps", [], out="only a log line\n")])
        _info, items = self.p.triage_agent.items(f"job:{job}")
        self.assertEqual(len(items), 1)
        self.assertIsNone(items[0]["step"])
        self.assertEqual(items[0]["log"], ["only a log line"])
        self.assertEqual(items[0]["screenshots"], ["shot.png"])

    def test_misuse_a_screenshot_outside_the_results_and_another_projects_job(self):
        from qeip.auth import PROJECT
        from qeip.result_readers import read_failures
        job, folder = self.finished([self.spec("pay", [])])
        path = folder / "failures.json"
        records = json.loads(path.read_text(encoding="utf-8"))
        records[0]["screenshots"] += ["../other/x.png", "/etc/passwd", "C:/Windows/win.png", "a/../../b.png"]
        path.write_text(json.dumps(records), encoding="utf-8")
        self.assertEqual(read_failures(folder)[0]["screenshots"], ["shot.png"])
        _info, items = self.p.triage_agent.items(f"job:{job}")
        self.assertEqual(items[0]["screenshots"], ["shot.png"])
        token = PROJECT.set("another-project")
        try:
            with self.assertRaises(KeyError):
                self.p.triage_agent.items(f"job:{job}")
        finally:
            PROJECT.reset(token)

    def test_removing_the_results_folder_removes_the_record_and_triage_still_works(self):
        import shutil
        job, folder = self.finished([self.spec("pay", [{"title": "pay", "steps": [], "error": {"message": "declined"}}])])
        shutil.rmtree(folder)
        _info, items = self.p.triage_agent.items(f"job:{job}")
        self.assertEqual(items[0]["message"], "declined")
        self.assertFalse(items[0].get("screenshots"))
