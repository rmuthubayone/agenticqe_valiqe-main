"""Automation Scenario Builder: a project of Playwright frameworks only needs no Robot Framework (owner rule RUL-02).

The robot package is refused for these tests (a meta-path finder raises ModuleNotFoundError for it) and the e2e
package is imported again under that: the builder's modules load, a Playwright scenario is listed in the Library,
saved, its data flow shown, checked and run (dry and live). The Playwright process itself is replaced by one that
writes the JSON report Playwright writes, so no node is needed; a real dry run with node runs too when node and a
node_modules with @playwright/test are found (as test_e2e_playwright finds them), else it skips.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_no_robot -v
"""
import importlib
import importlib.abc
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_playwright as pw  # noqa: E402  (the Playwright framework made in a temporary folder)

CONFIG = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}
ORDER = "Apps/shop/playwright-ts/tests/Order.spec.ts"
CHECK = "Apps/shop/playwright-ts/tests/Check.spec.ts"


class RefuseRobot(importlib.abc.MetaPathFinder):
    """No robot package: as on a machine where only Playwright is installed."""

    def find_spec(self, name, path=None, target=None):
        if name == "robot" or name.startswith("robot."):
            raise ModuleNotFoundError(f"No module named '{name}' (refused by the test)", name=name)
        return None


def owned(name, packages=("e2e", "robot")):
    return name in packages or name.startswith(tuple(p + "." for p in packages))


def without_robot(test, packages=("e2e", "robot")):
    """The robot package refused and the given packages (e2e by default) imported again from here on; all as it was
    after the test."""
    saved = {k: v for k, v in sys.modules.items() if owned(k, packages)}
    for name in saved:
        del sys.modules[name]
    finder = RefuseRobot()
    sys.meta_path.insert(0, finder)
    project = os.environ.get("E2E_PROJECT")

    def restore():
        sys.meta_path.remove(finder)
        for name in [k for k in sys.modules if owned(k, packages)]:
            del sys.modules[name]
        sys.modules.update(saved)
        if project is None:
            os.environ.pop("E2E_PROJECT", None)
        else:
            os.environ["E2E_PROJECT"] = project
    test.addCleanup(restore)


def fake_cli(fw_root):
    """A node_modules/@playwright/test/cli.js where the builder looks for it (never run: _robot is replaced)."""
    cli = fw_root / "node_modules" / "@playwright" / "test" / "cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// not run\n", encoding="utf-8")


def report_of(command, spec_title, failing=False):
    """The JSON report Playwright writes for a run of one test (or for --list)."""
    listed = "--list" in command
    result = {"status": "failed" if failing else "passed", "duration": 5, "startTime": "2026-01-01T10:00:00Z",
              "errors": [{"message": "Expected: \"Save\"\nReceived: \"Cancel\""}] if failing else [],
              "steps": [{"title": "Check the button", "duration": 3,
                         **({"error": {"message": "Expected: \"Save\""}} if failing else {})}]}
    test = {"status": "unexpected" if failing else "expected", "results": [] if listed else [result]}
    return {"suites": [{"title": "Order.spec.ts", "specs": [{"title": spec_title, "tests": [test]}], "suites": []}],
            "errors": []}


class WithoutRobot(unittest.TestCase):

    def setUp(self):
        without_robot(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-norobot-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fw_root = pw.make_playwright(self.tmp)
        fake_cli(self.fw_root)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(self.fw_root)}}}))
        from e2e import config
        config.use_project(self.tmp)
        self.frameworks = config.load_frameworks(self.tmp / "frameworks.json")

    def test_robot_is_refused_and_every_module_loads(self):
        with self.assertRaises(ImportError):
            import robot  # noqa: F401
        for name in ("e2e.config", "e2e.catalog", "e2e.planner", "e2e.runner", "e2e.suites", "e2e.playwright",
                     "e2e.workbook", "e2e.server", "e2e.__main__", "e2e.failure", "e2e.metrics"):
            importlib.import_module(name)
        self.assertNotIn("robot", sys.modules)

    def test_the_library_a_saved_scenario_its_data_flow_and_its_check(self):
        from e2e import server
        studio = server.Studio(self.tmp / "frameworks.json")
        names = [i["name"] for i in studio.library()["items"]]
        self.assertIn(f"{ORDER} :: Place order", names)
        studio.create({"name": "Checkout"})
        items = [{"id": "order", "framework": "Pw", "type": "Test", "name": f"{ORDER} :: Place order"},
                 {"id": "check", "framework": "Pw", "type": "Test", "name": f"{CHECK} :: Check order",
                  "data": {"Expected Order": "ORD-{{scenario.Product}}-1"}}]
        scenario = {"name": "Checkout", "data": {"Product": "Boots"}, "items": items}
        saved = studio.save("Checkout", {"scenario": scenario})
        self.assertFalse([m for m in saved["messages"] if m["level"] == "ERROR"], saved["messages"])
        flow = studio.state({"scenario": scenario})
        self.assertEqual([s["Status"] for s in flow["steps"]], ["OK", "OK"], flow)
        plan = studio.plan("Checkout")
        self.assertTrue(plan["ok"], plan["messages"])
        check = studio.check("Checkout")
        self.assertTrue(check["ok"], check["problems"])
        self.assertNotIn("robot", sys.modules)

    def run_scenario(self, name, steps, failing=False, **options):
        from e2e.config import load_scenario
        from e2e.runner import Runner
        path = self.tmp / "Scenarios" / f"{name}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"name": name, "data": {"Product": "Boots"}, "steps": steps}), encoding="utf-8")
        scenario = load_scenario(path, self.frameworks)

        def playwright_run(runner, command, cwd, env):
            title = "Check order" if any("Check" in str(c) for c in command) else "Place order"
            Path(env["PLAYWRIGHT_JSON_OUTPUT_NAME"]).write_text(json.dumps(report_of(command, title, failing)),
                                                                encoding="utf-8")
            return 1 if failing else 0
        out = io.StringIO()
        with mock.patch.object(Runner, "_robot", playwright_run):
            rc, run_dir = Runner(scenario, self.frameworks, CONFIG, out=out, **options).run(self.tmp / "Results" / name)
        return rc, run_dir, json.loads((run_dir / "run.json").read_text(encoding="utf-8")), out.getvalue()

    def test_a_dry_run(self):
        rc, run_dir, summary, console = self.run_scenario("dry", [{"id": "order", "framework": "Pw", "test": ORDER}],
                                                          dryrun=True)
        [step] = summary["rows"][0]["steps"]
        self.assertEqual((rc, step["status"]), (0, "PASS"), console)
        self.assertTrue(step["output"].endswith("report.json"), "the step's result is its own report")
        self.assertFalse((run_dir / "output.xml").exists())
        self.assertIn("Robot Framework is not installed", console)
        self.assertNotIn("robot", sys.modules)

    def test_a_failing_step_says_what_failed(self):
        rc, _, summary, console = self.run_scenario("fail", [
            {"id": "order", "framework": "Pw", "test": ORDER, "tests": ["Place order"]},
            {"id": "again", "framework": "Pw", "test": ORDER, "tests": ["Place order"]}], failing=True)
        statuses = [s["status"] for s in summary["rows"][0]["steps"]]
        self.assertEqual(statuses, ["FAIL", "NOT RUN"], console)
        self.assertGreater(rc, 0)
        reason = summary["rows"][0]["steps"][0]["reason"]
        self.assertIn("Check the button", reason)
        self.assertIn('Expected: "Save"', reason)
        self.assertEqual(summary["first_failure"]["step"], "order")


class PortalWithoutRobot(unittest.TestCase):
    """The portal itself starts without the robot package: qeip.api and every module it imports load, the platform
    is made, its routes registered and served, and the Scenario Builder's routes answer for a Playwright project.
    Robot Framework's parser is imported only when a Robot file is read (qeip/keyword_catalog.py)."""

    def setUp(self):
        import helpers
        without_robot(self, packages=("e2e", "robot", "qeip"))
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-norobot-portal-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        fw_root = pw.make_playwright(self.tmp)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(fw_root)}}}))
        for folder in ("Scenarios", "Test Data", "Results"):
            (self.tmp / folder).mkdir(exist_ok=True)
        repo = helpers.temp_repo()
        self.repo = repo.__enter__().repo
        self.addCleanup(repo.__exit__, None, None, None)

    def test_the_portal_starts_and_the_builder_routes_answer(self):
        import threading
        import urllib.request
        from qeip.api import Platform, register_routes
        from qeip.config import Paths
        from qeip.web import Router, make_server
        platform = Platform(Paths(self.repo), start_threads=False)
        platform.settings.save({"scenario.project": str(self.tmp)})
        router = Router()
        register_routes(router, platform)
        server = make_server(router, self.tmp, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(base + "/api/e2e/library") as response:
            names = [i["name"] for i in json.loads(response.read())["items"]]
        self.assertIn(f"{ORDER} :: Place order", names)
        with urllib.request.urlopen(base + "/api/e2e/scenarios") as response:
            self.assertEqual(response.status, 200)
        self.assertNotIn("robot", sys.modules)


class RealDryRunWithoutRobot(unittest.TestCase):
    """The dry run with node and the framework's own Playwright (it lists the tests): skipped without them."""

    def setUp(self):
        modules = pw.node_modules()
        if modules is None or not shutil.which("node"):
            self.skipTest("no node, or no node_modules with @playwright/test and exceljs")
        without_robot(self)
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-norobot-run-"))
        self.fw_root = pw.make_playwright(self.tmp, modules)

        def clean():
            junction = self.fw_root / "node_modules"
            if junction.exists():
                os.rmdir(junction) if os.name == "nt" else junction.unlink()   # the link, never what it points to
            shutil.rmtree(self.tmp, ignore_errors=True)
        self.addCleanup(clean)
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Pw": {"path": str(self.fw_root)}}}))

    def test_a_dry_run_lists_the_tests(self):
        from e2e import config
        from e2e.runner import Runner
        config.use_project(self.tmp)
        frameworks = config.load_frameworks(self.tmp / "frameworks.json")
        path = self.tmp / "Scenarios" / "dry.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"name": "dry", "steps": [{"id": "order", "framework": "Pw", "test": ORDER}]}))
        out = io.StringIO()
        rc, run_dir = Runner(config.load_scenario(path, frameworks), frameworks, CONFIG, out=out,
                             dryrun=True).run(self.tmp / "Results" / "dry")
        [step] = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual((rc, step["status"]), (0, "PASS"), out.getvalue())
        self.assertNotIn("robot", sys.modules)


if __name__ == "__main__":
    unittest.main()
