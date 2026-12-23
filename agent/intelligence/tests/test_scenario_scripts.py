"""
One scenario model (ARC-26 stage 3, SEC-47): the scripts the old Single-framework scripts screen kept
(data/scenarios/<id>.json) are carried over into their projects' scenario folders once, and listed on Scenarios. The
screen itself is removed (owner, 29 Nov).

Checks:
    one scenario model: no second store, reader or route of scripts remains
    an existing script is carried over, and builds (its plan) and runs in the Scenario Builder
    a second carry-over adds nothing; a scenario of the same name is not overwritten
    the screen is gone: no menu item, no route, no list filter; an old script run opens under Scenarios
    another project's scripts stay invisible

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_scenario_scripts -v
"""

import ast
import re
import json
import tempfile
import unittest
from pathlib import Path

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402  (sets E2E_PROJECT before the e2e package is first imported)
from test_one_builder import Installation  # noqa: E402

import e2e.config  # noqa: E402
from qeip.api import Platform  # noqa: E402
from qeip.auth import PROJECT  # noqa: E402
from qeip.config import write_json  # noqa: E402
from qeip.scripts_carry_over import Converter, carry_over  # noqa: E402
from test_projects import framework, scenario_folder  # noqa: E402
from test_testcases import with_pipeline_code  # noqa: E402

QEIP = helpers.PLATFORM / "qeip"


def old_script(data_dir, sid, name, framework_path, steps, data=None, project="default"):
    """A script as the old Single-framework scripts screen wrote it (data/scenarios/<id>.json)."""
    content = {"id": sid, "name": name, "description": "made on the old screen", "created_at": 1, "updated_at": 1,
               "steps": steps, "framework": str(framework_path), "data": data or {}}
    if project:
        content["project"] = project
    write_json(Path(data_dir) / "scenarios" / f"{sid}.json", content)
    return content


def keyword(name, values=None, file="Resources/Shop/Shop.resource", note=""):
    return {"uid": name[:6].replace(" ", "") + "1", "type": "keyword", "keyword_id": f"{file}::{name}",
            "call": f"Shop.{name}", "app": None, "values": values or {}, "note": note}


class CarriedOverTests(Installation):
    def test_an_old_script_is_carried_over_and_builds_and_runs_and_a_second_import_adds_nothing(self):
        if make_frameworks(self.folder) is None:
            self.skipTest("no framework with Resources/Data.resource (a framework of E2E_PROJECT with the data layer)")
        alpha = self.folder / "Alpha-Framework"
        old_script(self.data, "20261101-100000-aaaaaa", "Buy Script", alpha,
                   [keyword("Place Order", {"${product}": "P5"}, note="the order")], data={"Email": "e@x.y"})
        # a scenario of that name is there already: it is not overwritten
        taken = {"name": "Buy Script", "description": "the folder's own", "steps": [
            {"id": "alpha1", "framework": "Alpha", "test": "Tests/Shop/Buy.robot", "tests": ["Buy"]}]}
        helpers.write(self.folder / "Scenarios" / "Buy Script.json", taken)

        platform, server, client = self.start("valiqe")           # the start carries the scripts over
        self.assertEqual(json.loads((self.folder / "Scenarios" / "Buy Script.json").read_text(encoding="utf-8")),
                         taken, "the folder's own scenario is not overwritten")
        name = "Buy Script (single-framework script)"
        content = json.loads((self.folder / "Scenarios" / f"{name}.json").read_text(encoding="utf-8"))
        self.assertEqual(content["steps"], [{"id": "step1", "framework": "Alpha", "comment": "1: the order",
                                             "keywords": [{"keyword": "Place Order", "args": ["P5"]}]}])
        self.assertEqual(content["data"], {"Email": "e@x.y"})

        listed = client.call("/api/e2e/scenarios")[1]["scenarios"]
        self.assertIn(name, [s["name"] for s in listed])
        plan = client.call(f"/api/e2e/scenarios/{name.replace(' ', '%20')}/plan")[1]
        self.assertTrue(plan["ok"], plan)
        status, run, _ = client.call(f"/api/e2e/scenarios/{name.replace(' ', '%20')}/run", {"mode": "run", "rows": "1"})
        self.assertEqual(status, 200, run)
        job = self.wait(client, run["job"])
        self.assertEqual(job["status"], "PASS", job)
        runs = client.call("/api/e2e/runs?scenario=" + name.replace(" ", "%20"))[1]["runs"]
        produced = next(r for r in runs if r["job"] == run["job"])["detail"][0]["produced"]
        self.assertIn("ORD-P5", json.dumps(produced), "the keyword ran with the script's value and data")

        record = json.loads((self.data / "scenarios" / "carried_over.json").read_text(encoding="utf-8"))
        self.assertEqual([r["name"] for r in record.values()], [name])
        again = carry_over(platform)
        self.assertEqual(again["carried"], [], "a second import adds nothing")
        self.assertEqual(sorted(p.name for p in (self.folder / "Scenarios").glob("*.json")),
                         ["Buy Script (single-framework script).json", "Buy Script.json"])
        self.assertTrue((self.data / "scenarios" / "20261101-100000-aaaaaa.json").is_file(), "the old file is kept")
        audit = platform.store.rows("audit", {"action": "scenario_created"})
        self.assertEqual([(r["target"], r["after"]["carried_over_from"]["name"]) for r in audit], [(name, "Buy Script")])

    def test_the_screen_is_gone(self):
        """Owner, 29 Nov: the Single-framework scripts screen is removed from the portal; an old script run's link opens
        under Scenarios; the scenario list has no one-framework filter."""
        ui = helpers.PLATFORM / "ui" / "js"
        read = lambda *parts: ui.joinpath(*parts).read_text(encoding="utf-8")
        self.assertNotIn('id: "onefw"', read("nav.js"))
        self.assertNotIn("asb/onefw", read("app.js"))
        from qeip import job_kinds
        self.assertEqual(job_kinds.prefix("scenario"), "#/asb/scenario/job/", "an old script run opens under Scenarios")
        for path in ui.rglob("*.js"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("#/asb/onefw", text, path)
            self.assertNotIn("one_framework", text, path)


class ConverterTests(unittest.TestCase):
    ITEMS = [{"framework": "Web", "type": "Keyword", "name": "Sign In", "file": "Resources/Login.resource",
              "args": [{"name": "user", "default": None}, {"name": "password", "default": None},
                       {"name": "remember", "default": "No"}, {"name": "site", "default": "main"}]}]

    def test_values_references_steps_in_words_and_secrets(self):
        from e2e.secret_columns import is_secret
        conv = Converter("Web", self.ITEMS, is_secret)
        script = {"name": "Sign", "steps": [
            {"uid": "a", "type": "keyword", "keyword_id": "Resources/Login.resource::Sign In", "call": "Login.Sign In",
             "values": {"${site}": "shop"}},
            {"uid": "b", "type": "sentence", "text": "Open the basket", "built": {"calls": [
                {"keyword_id": "Resources/Basket.resource::Open Basket", "call": "Basket.Open Basket", "args": ["fast"]}]}},
            {"uid": "c", "type": "sentence", "text": "Check the mail arrives"}],
            "data": {"User": "ann", "Password": "hidden", "Environment": "QA"}}
        content = conv.content(script, "Sign")
        first, second = content["steps"]
        self.assertEqual(first["keywords"], [{"keyword": "Sign In", "args": ["{{User}}", "{{secret:Password}}", "No", "shop"]},
                                             {"keyword": "Open Basket", "args": ["fast"]}])
        self.assertEqual((first["environment"], second["keyword"], second["disabled"]), ("QA", "Check the mail arrives", True))
        self.assertEqual(content["data"], {"User": "ann"}, "a secret's value is not written into the folder")
        self.assertIn("Password", conv.secrets)


class ProjectsTests(unittest.TestCase):
    """SEC-47 stays: a script is carried over only into its own project's scenario folder."""

    def setUp(self):
        self._e2e_project = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.fw_a = framework(tmp / "FwA")
        self.folder_a = scenario_folder(tmp / "Workspace" / "ScenA", "Alpha Flow", self.fw_a)
        self.folder_b = scenario_folder(tmp / "Workspace" / "ScenB", "Beta Flow", self.fw_a)
        self.p = Platform(self.paths, start_threads=False)
        self.p.frameworks.add(self.fw_a, "FwA")
        self.p.settings.save({"scenario.project": str(self.folder_a)})
        for pid in ("Team B", "Team C"):
            self.p.projects.create(pid, "", workspace=False)
        self.p.projects.update("team-b", frameworks=["FwA"], settings={"scenario.project": str(self.folder_b)})
        self.p.projects.update("team-c", frameworks=["FwA"])

    def tearDown(self):
        self.p.close()
        e2e.config.use_project(self._e2e_project)
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def scripts(self, pid):
        mark = PROJECT.set(pid)
        try:
            with e2e.config.within_project(self.p.e2e.project()):
                return {s["name"] for s in self.p.e2e.studio().list()["scenarios"]}
        finally:
            PROJECT.reset(mark)

    def test_another_projects_scripts_stay_invisible(self):
        step = {"uid": "o1", "type": "keyword", "keyword_id": "Resources/Common.resource::Open It", "call": "Common.Open It",
                "values": {}}
        old_script(self.paths.data, "20261101-100000-bbbbbb", "Made In B", self.fw_a, [step], project="team-b")
        old_script(self.paths.data, "20261101-100000-cccccc", "Made In Default", self.fw_a, [step])
        old_script(self.paths.data, "20261101-100000-dddddd", "Made In C", self.fw_a, [step], project="team-c")
        report = carry_over(self.p)
        self.assertEqual(sorted((c["script"], c["project"]) for c in report["carried"]),
                         [("Made In B", "team-b"), ("Made In Default", "default")])
        self.assertEqual([(w["script"], w["project"]) for w in report["waiting"]], [("Made In C", "team-c")],
                         "Team C has no scenario folder yet: its script waits, it is not lost")
        self.assertEqual(self.scripts("team-b"), {"Made In B", "Beta Flow"})     # a scenario without steps is listed too
        self.assertEqual(self.scripts("default"), {"Made In Default", "Alpha Flow"})
        self.assertFalse((self.folder_a / "Scenarios" / "Made In B.json").exists())


class OneModelTests(unittest.TestCase):
    @staticmethod
    def joins_scenarios(node):
        """X / "scenarios" (either quotes), or X.joinpath("scenarios", ...): a path made to the old scripts' folder.
        The job kind "scenarios" (a plain string, a dict key, a comparison) is not one."""
        def named(n):
            return isinstance(n, ast.Constant) and n.value == "scenarios"
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return named(node.right) or named(node.left)
        if isinstance(node, ast.JoinedStr):         # f"{base}/scenarios"
            last = node.values[-1] if node.values else None
            return (isinstance(last, ast.Constant) and isinstance(last.value, str)
                    and last.value.replace("\\", "/").endswith("/scenarios"))
        if not isinstance(node, ast.Call):
            return False
        f = node.func                               # X.joinpath(..), os.path.join(..), Path(..): any "scenarios" argument
        called = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        return called in ("joinpath", "join", "Path", "PurePath") and any(named(a) for a in node.args)

    def test_the_guard_catches_every_way_to_join_the_old_folder(self):
        for source in ('Path(data_dir) / "scenarios"', "paths.data / 'scenarios'", 'base = paths.data\nbase / "scenarios"',
                       'paths.data.joinpath("x", "scenarios")', '"scenarios" / root',
                       'os.path.join(base, "scenarios")', 'Path(x, "scenarios")', 'f"{base}/scenarios"'):
            self.assertTrue(any(self.joins_scenarios(n) for n in ast.walk(ast.parse(source))), source)
        for source in ('kind == "scenarios"', 'x = {"kind": "scenarios"}', 'name = "a" + "scenarios"',
                       'f"{base}/scenarios/{sid}.json"', 'f"/api/e2e/scenarios?x={y}"'):
            self.assertFalse(any(self.joins_scenarios(n) for n in ast.walk(ast.parse(source))), source)

    def test_no_second_scenario_store_reader_or_route_remains(self):
        for gone in ("scenarios.py", "scenario_build.py", "scenario_checks.py", "scenario_data.py", "scenario_output.py"):
            self.assertFalse((QEIP / gone).exists(), f"qeip/{gone}: the Scenario Builder's scenarios are the one model")
        self.assertFalse((helpers.PLATFORM / "ui" / "js" / "views" / "scenarios.js").exists())
        readers = []
        for path in sorted(QEIP.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if path.name != "scripts_carry_over.py" and self.joins_scenarios(node):
                    readers.append(path.name)
                if isinstance(node, ast.ImportFrom) and node.module in ("qeip.scenarios", "qeip.scenario_data"):
                    readers.append(path.name)
        self.assertEqual(readers, [], "only the carry-over reads the old scripts' files")
        with helpers.temp_repo() as paths:
            p = Platform(paths, start_threads=False)
            try:
                from qeip.api import register_routes
                from qeip.web import Router
                router = Router()
                register_routes(router, p)
                self.assertFalse(hasattr(p, "scenarios"))
                old = [r[3] for r in router.routes if r[3].startswith("/api/scenarios")]
                self.assertEqual(old, [], "the scripts' routes are the Scenario Builder's (/api/e2e/scenarios)")
                self.assertIn("/api/e2e/scenarios", [r[3] for r in router.routes])
            finally:
                p.close()


if __name__ == "__main__":
    unittest.main()
