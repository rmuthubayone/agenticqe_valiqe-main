"""Automation Scenario Builder: framework differences are data (owner rules RUL-03 and RUL-10).

- A new framework family is a map file (e2e/framework_maps/<family>.json) and one adapter module: a family made here
  (a map in a temporary folder, an adapter module of this file) is detected, listed in the Library, checked when a
  scenario is read, planned and run, with no line of the builder changed.
- The builder's code names no family: no branch on a framework's kind.
- The keywords through which a test reads and writes values come from the family's map or the framework's own entry
  in frameworks.json, not from the code.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_families -v
"""
import io
import json
import re
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_e2e_engine as engine  # noqa: E402  (sets E2E_PROJECT, the platform on sys.path)

from e2e import config, families  # noqa: E402
from e2e import workbook as wb  # noqa: E402
from e2e.catalog import Catalog, Usage  # noqa: E402
from e2e.runner import Runner, plan_scenario, precheck  # noqa: E402

E2E = Path(families.__file__).resolve().parent
CONFIG = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}

NEW_FAMILY = {
    "framework": "checklist",
    "label": "Checklist",
    "adapter": "e2e_test_checklist_adapter",
    "detect": {"files": ["checklist.marker"]},
    "steps": {"kinds": ["test"], "skip_lines": False, "what": "the checks of a checklist file (\"test\")",
              "capture": {"contains": None, "names": "a check by its name"}},
    "data": {"format": "json", "settings_file": "settings.json", "format_key": "FORMAT", "delimiter_key": "DELIMITER",
             "folder": "Data", "common_sheet": "Common", "app_marker": "area.json", "app_data": "Data",
             "environment_identifier": "optional", "secrets_file": "secrets.env"},
    "keywords": {"read": "needs", "write": "gives"},
    "result": {"missing": "the checklist wrote no result", "exit": "checklist exit code {rc}"},
}


def adapter_module():
    """The new family's adapter: a checklist file lists "needs <column>" and "gives <column>" lines."""
    module = types.ModuleType(NEW_FAMILY["adapter"])

    def lines(path, word):
        return [line.split(None, 1)[1].strip() for line in Path(path).read_text(encoding="utf-8").splitlines()
                if line.startswith(word + " ")]

    def plan(planner, plan, context):
        source = plan.framework.root / plan.step.test
        if not source.is_file():
            plan.errors.append(f"checklist not found: {source}")
            return {}, {}
        plan.suite_source, plan.tests = source, ["checks"]
        names = plan.framework.keywords
        plan.usage = Usage(reads={c: names["read"] for c in lines(source, names["read"])},
                           writes={c: names["write"] for c in lines(source, names["write"])})
        return {}, {}

    def run_step(runner, plan, step_dir):
        step_dir.mkdir(parents=True, exist_ok=True)
        result = step_dir / "result.txt"
        result.write_text("passed\n", encoding="utf-8")
        produced = {c: f"from {plan.sheet.get('Order Number')}" for c in plan.usage.writes}
        return produced, dict(plan.sheet), 0, result

    def catalog_items(name, fw):
        items = [{"type": "Test", "name": f"{p.name} :: checks", "file": p.name, "args": [], "usage": Usage(),
                  "returns": False, "doc": "", "components": []} for p in sorted(fw.root.glob("*.checklist"))]
        return items, []

    module.plan = plan
    module.problem = lambda fw, plan: None
    module.run_step = run_step
    module.first_failure = lambda output, step_dir=None: None
    module.catalog_items = catalog_items
    module.stamp = lambda fw: str(len(list(fw.root.glob("*.checklist"))))
    return module


class NewFamily(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-family-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        maps = self.tmp / "maps"
        maps.mkdir()
        for path in families.MAPS.glob("*.json"):                   # the families there are, and the new one
            shutil.copy2(path, maps / path.name)
        (maps / "checklist.json").write_text(json.dumps(NEW_FAMILY, indent=2), encoding="utf-8")
        old_maps = families.MAPS
        families.MAPS = maps
        families._maps.cache_clear()
        sys.modules[NEW_FAMILY["adapter"]] = adapter_module()

        def restore():
            families.MAPS = old_maps
            families._maps.cache_clear()
            sys.modules.pop(NEW_FAMILY["adapter"], None)
        self.addCleanup(restore)
        root = self.tmp / "Checks-Framework"
        root.mkdir()
        (root / "checklist.marker").write_text("", encoding="utf-8")
        (root / "receipt.checklist").write_text("needs Order Number\ngives Receipt\n", encoding="utf-8")
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Checks": {"path": str(root)}}}),
                                                  encoding="utf-8")

    def scenario(self, frameworks, steps):
        path = engine.write_scenario(self.tmp, "receipt", {"name": "receipt", "data": {"Order Number": "A1"},
                                                          "steps": steps})
        return config.load_scenario(path, frameworks)

    def test_a_new_family_is_a_map_and_an_adapter(self):
        frameworks = config.load_frameworks(self.tmp / "frameworks.json")
        self.assertEqual(frameworks["Checks"].kind, "checklist", "detected by its map's marker file")
        items, _ = wb.catalog_items(frameworks)
        self.assertEqual([i["name"] for i in items], ["receipt.checklist :: checks"])
        with self.assertRaises(config.ConfigError) as error:                # its map says what a step may be
            self.scenario(frameworks, [{"id": "a", "framework": "Checks", "keyword": "Do Something"}])
        self.assertIn("the checks of a checklist file", str(error.exception))
        scenario = self.scenario(frameworks, [{"id": "receipt", "framework": "Checks", "test": "receipt.checklist"}])
        _, _, [plan] = plan_scenario(scenario, frameworks, CONFIG)
        self.assertEqual((plan.errors, plan.sheet.get("Order Number"), plan.outputs), ([], "A1", ["Receipt"]))
        self.assertNotIn("Environment", plan.columns, "optional in its map, and not given")
        self.assertTrue(precheck(scenario, frameworks, CONFIG)["ok"])
        rc, run_dir = Runner(scenario, frameworks, CONFIG, out=io.StringIO()).run(self.tmp / "Results" / "receipt")
        [step] = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual((rc, step["status"], step["produced"]), (0, "PASS", {"Receipt": "from A1"}))


class NoFamilyInTheCode(unittest.TestCase):

    def test_no_branch_on_a_framework_kind(self):
        """A family is named only by its own adapter; the rest of the builder asks the framework's family."""
        branch = re.compile(r"""(\.kind|kind)\s*[!=]=\s*["'](robot|playwright)["']|["'](robot|playwright)["']\s*"""
                            r"""[!=]=\s*\w*\.?kind""")
        found = []
        for path in sorted(E2E.glob("*.py")):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if branch.search(line):
                    found.append(f"{path.name}:{number}: {line.strip()}")
        self.assertEqual(found, [], "framework families are data (e2e/framework_maps), not code branches")

    def test_every_family_map_names_what_the_builder_reads(self):
        for name in families.names():
            family = families.family(name)
            for key in ("label", "adapter", "detect", "steps", "data", "keywords", "result"):
                self.assertIn(key, family, f"{name}.json: {key}")
            adapter = families.adapter(name)
            for function in families.ADAPTER_FUNCTIONS:
                self.assertTrue(callable(getattr(adapter, function, None)), f"{family['adapter']}.{function}")


SUITE = """*** Test Cases ***
Order
    ${number}=    Read Value    Order Number
    Keep Value    Receipt    R-${number}
"""


class KeywordsFromConfiguration(unittest.TestCase):
    """RUL-10: the data keywords a framework's tests use come from its family's map or its own frameworks.json
    entry, so a framework whose data library names them otherwise is read right."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-keywords-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = self.tmp / "Own-Framework"
        (root / "Tests").mkdir(parents=True)
        (root / "Tests" / "Order.robot").write_text(SUITE, encoding="utf-8")
        self.root = root

    def test_the_frameworks_own_keywords(self):
        suite = self.root / "Tests" / "Order.robot"
        self.assertEqual(dict(Catalog(self.root).test_usage(suite).reads), {}, "the family's names: not these")
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Own": {
            "path": str(self.root), "type": "robot", "keywords": {"read": "Read Value", "write": "Keep Value"}}}}),
            encoding="utf-8")
        fw = config.load_frameworks(self.tmp / "frameworks.json")["Own"]
        self.assertEqual(fw.keywords["read"], "Read Value")
        self.assertEqual(fw.keywords["secret"], families.family("robot")["keywords"]["secret"], "the rest: the family's")
        usage = Catalog(self.root, keywords=fw.keywords).test_usage(suite)
        self.assertEqual((list(usage.reads), list(usage.writes)), (["Order Number"], ["Receipt"]))

    def test_a_wrong_override_is_named(self):
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Own": {
            "path": str(self.root), "keywords": ["Read Value"]}}}), encoding="utf-8")
        with self.assertRaises(config.ConfigError) as error:
            config.load_frameworks(self.tmp / "frameworks.json")
        self.assertIn('"keywords" is an object', str(error.exception))


class NoFamilyByDefault(unittest.TestCase):
    """RUL-03: a framework folder is a family only by what is in it. A folder no family recognises (Playwright in
    Python, with pytest) is refused with what each family looks for, never taken as a Robot Framework one."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e2e-detect-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, rel, text=""):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_pytest_playwright_folder_is_refused_not_taken_as_robot(self):
        self.write("Py-Framework/requirements.txt", "pytest-playwright\n")
        self.write("Py-Framework/conftest.py", "import pytest\n")
        self.write("Py-Framework/tests/test_order.py", "def test_order(page):\n    page.goto('https://example.com')\n")
        self.write("Py-Framework/node_modules/some/kept.robot")              # never a test's own file
        with self.assertRaises(families.Unrecognised) as refused:
            families.detect(self.tmp / "Py-Framework")
        self.assertIn("*.robot", str(refused.exception))
        self.assertIn("playwright.config.ts", str(refused.exception))
        (self.tmp / "frameworks.json").write_text(json.dumps({"frameworks": {"Py": {"path": "Py-Framework"}}}))
        with self.assertRaises(config.ConfigError) as error:
            config.load_frameworks(self.tmp / "frameworks.json")
        self.assertIn("framework 'Py'", str(error.exception))
        self.assertIn('"type"', str(error.exception))

    def test_a_family_is_known_by_its_files(self):
        self.write("Rf-Framework/Apps/shop/Tests/Order.robot", "*** Test Cases ***\n")
        self.assertEqual(families.detect(self.tmp / "Rf-Framework"), "robot", "a suite file in a folder of it")
        self.write("Res-Framework/Resources/Data.resource", "*** Keywords ***\n")
        self.assertEqual(families.detect(self.tmp / "Res-Framework"), "robot")
        self.write("Pw-Framework/playwright.config.ts")
        self.write("Pw-Framework/legacy/Old.robot")
        self.assertEqual(families.detect(self.tmp / "Pw-Framework"), "playwright", "the folder's own signs first")
        self.assertEqual(families.detect(self.tmp / "Not-Yet"), "robot", "a folder not there yet: nothing to detect")


class CatalogReadsItsFamilysFiles(unittest.TestCase):
    def test_the_files_the_catalog_reads_come_from_its_family_map(self):
        """The test data screen asks the catalog whether it reads a suite, rather than naming a file ending (RUL-25
        guard: the portal's neutral modules name no Robot file ending)."""
        from e2e import catalog
        patterns = families.file_patterns(families.family(catalog.FAMILY)["detect"])
        self.assertEqual(sorted(patterns), ["*.resource", "*.robot"])
        self.assertEqual(catalog.file_kind("Tests/Search.robot"), "test")
        self.assertEqual(catalog.file_kind("Resources/Data.resource"), "resource")
        self.assertEqual(catalog.file_names(), tuple(p.lower() for p in patterns))
        self.assertTrue(catalog.reads(Path("Tests") / "Search.ROBOT"))
        self.assertTrue(catalog.reads("Resources/Data.resource"))
        self.assertFalse(catalog.reads("tests/search.spec.ts"))
        testdata = (Path(__file__).resolve().parents[1] / "qeip" / "testdata.py").read_text(encoding="utf-8")
        self.assertIn("reads(suite)", testdata)


if __name__ == "__main__":
    unittest.main()
