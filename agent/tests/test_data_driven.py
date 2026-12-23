"""
Data-driven tests (publish_engine.py): a test case with several data sets - or a kept data file with several rows -
is published as one data-driven test, a test per row of its data file named by the row, in every framework through
its map: Robot a test template, Playwright TypeScript / JavaScript a loop over the rows, Python pytest's
parametrize. One data set stays one test, as before.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_TESTS = str(Path(__file__).resolve().parent)
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import model_builder  # noqa: E402
import publish_engine as pe  # noqa: E402
from test_publish_engine import sign_in_model  # noqa: E402

NODE = shutil.which("node")
TARGETS = ["robot", "playwright-ts", "playwright-js", "playwright-py"]
SETS = [{"name": "Gold customer", "User": "gold", "password": "g-pw"},
        {"name": "Silver customer", "USER": "silver"}]


class DataDriven(unittest.TestCase):

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.generated, self.apps = self.folder / "generated", self.folder / "Apps"
        self.app = self.apps / "shop"

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def publish(self, model, **kwargs):
        (self.generated / "a").mkdir(parents=True, exist_ok=True)
        (self.generated / "a" / "generated_test.parts.json").write_text(json.dumps(model), encoding="utf-8")
        return pe.publish("shop", "Shop", self.generated, self.apps, "generated_test", TARGETS, **kwargs)

    def text(self, relative):
        return (self.app / relative).read_text(encoding="utf-8")

    def test_several_data_sets_make_a_test_per_row_in_every_framework(self):
        _, warnings = self.publish({**sign_in_model("a"), "data_sets": SETS})
        # NEW-320: the only note is the secret's: left out of the data file, each data set's own beside it
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("Data/a.secrets.json", warnings[0])
        headers, rows = pe.read_data_table(self.app / "Data" / "a.xlsx")
        self.assertEqual(headers[:3], ["Environment", "Identifier", "Data Set"])
        self.assertEqual([(r["Data Set"], r["User"], r["Password"]) for r in rows],
                         [("Gold customer", "gold", ""), ("Silver customer", "silver", "")],
                         "each data set over the test's own values; a field by its variable or column; a secret's "
                         "value never in the data file (NEW-320)")
        self.assertEqual(json.loads(self.text("Data/a.secrets.json")),
                         {"Data": [{"Data Set": "Gold customer", "Password": "g-pw"},
                                   {"Data Set": "Silver customer", "Password": "pw"}]},
                         "each data set's own secret by its row's name, in the git-ignored file beside it")
        robot = self.text("Tests/generated/a.robot")
        self.assertIn("Test Template     a For Data Set", robot)
        self.assertIn("*** Test Cases ***\na - Gold customer    1\na - Silver customer    2\n", robot)
        self.assertIn("a For Data Set\n    [Arguments]    ${data_set}\n"
                      "    ${run_data_row}=    Get Environment Variable    QE_DATA_ROW    1\n"
                      "    Set Environment Variable    QE_DATA_ROW    ${data_set}\n"
                      "    [Teardown]    Set Environment Variable    QE_DATA_ROW    ${run_data_row}\n", robot)
        self.assertLess(robot.index("QE_DATA_ROW"), robot.index("Get Data    User"))
        for spec in ("playwright-ts/tests/a.spec.ts", "playwright-js/tests/a.spec.js"):
            text = self.text(spec)
            self.assertIn('const DATA_SETS = [\n  { index: 1, name: "Gold customer" },\n'
                          '  { index: 2, name: "Silver customer" },\n];', text)
            self.assertIn('for (const dataSet of DATA_SETS) test("a" + " - " + dataSet.name, async ({ page, shopLoginPage }) => {',
                          text)
            self.assertIn('const values = await data("a", dataSet.index);', text)
            self.assertEqual(text.count("test("), 1)
        py = self.text("playwright-py/tests/test_a.py")
        self.assertIn("import pytest", py)
        self.assertIn('DATA_SETS = [\n    (1, "Gold customer"),\n    (2, "Silver customer"),\n]', py)
        self.assertIn('@pytest.mark.parametrize("data_set", [index for index, _ in DATA_SETS],', py)
        self.assertIn("def test_a(data_set=1):\n", py)
        self.assertIn('    values = data("a", data_set)', py)
        self.assertIn("    main(*each_data_set(test_a, DATA_SETS))", py)
        compile(py, "test_a.py", "exec")

    def test_bug110_a_later_test_of_the_run_reads_the_row_the_run_had(self):
        # The Robot maps' data-set lines run as published, then a later suite of the same Robot process.
        try:
            import robot
        except ImportError:
            self.skipTest("Robot Framework is not installed")
        import io
        import action_map
        for target in ("robot", "robot-web"):
            driven = action_map.load(target)["data_sets"]
            keyword = driven["keyword"].replace("{test}", "a")
            suite = ["*** Settings ***", "Library    OperatingSystem", f"Test Template    {keyword}", "",
                     "*** Test Cases ***", "Gold    2", "Silver    3", "", "*** Keywords ***", keyword,
                     f"    [Arguments]    {driven['argument']}"] + [f"    {line}" for line in driven["select"]]
            suite += ["    ${row}=    Get Environment Variable    QE_DATA_ROW",
                      f"    Should Be Equal    ${{row}}    {driven['argument']}"]
            later = ["*** Settings ***", "Library    OperatingSystem", "", "*** Test Cases ***", "Later",
                     "    ${row}=    Get Environment Variable    QE_DATA_ROW    1", "    Should Be Equal    ${row}    1"]
            (self.folder / "a.robot").write_text("\n".join(suite) + "\n", encoding="utf-8")
            (self.folder / "z_later.robot").write_text("\n".join(later) + "\n", encoding="utf-8")
            os.environ.pop("QE_DATA_ROW", None)
            try:
                code = robot.run(str(self.folder / "a.robot"), str(self.folder / "z_later.robot"), output=None,
                                 report=None, log=None, stdout=io.StringIO(), stderr=io.StringIO())
            finally:
                os.environ.pop("QE_DATA_ROW", None)
            self.assertEqual(code, 0, f"{target}: each data set reads its row, the later test the run's")

    def test_one_data_set_stays_one_test(self):
        self.publish(sign_in_model("a"))
        single = {f: self.text(f) for f in ("Tests/generated/a.robot", "playwright-ts/tests/a.spec.ts",
                                             "playwright-py/tests/test_a.py")}
        shutil.rmtree(self.folder)
        self.publish({**sign_in_model("a"), "data_sets": SETS[:1]})
        for relative, text in single.items():
            self.assertEqual(self.text(relative), text, relative)
            self.assertNotIn("DATA_SETS", text)
            self.assertNotIn("Test Template", text)
        self.assertNotIn("Data Set", pe.read_data_table(self.app / "Data" / "a.xlsx")[0])

    def test_a_row_the_testers_add_is_a_test_of_its_own(self):
        self.publish(sign_in_model("a"))
        path = self.app / "Data" / "a.xlsx"
        from openpyxl import load_workbook
        workbook = load_workbook(path)
        sheet = workbook["Data"]
        sheet.append(["QA", "DEFAULT", "bob", "pw2"])
        workbook.save(path)
        self.publish(sign_in_model("a"))
        robot = self.text("Tests/generated/a.robot")
        self.assertIn("a - Row 1    1\na - Row 2    2\n", robot)
        self.assertIn('{ index: 2, name: "Row 2" },', self.text("playwright-ts/tests/a.spec.ts"))
        self.assertEqual([r["User"] for r in pe.read_data_table(path)[1]], ["ann", "bob"], "their rows stay")

    def test_a_data_set_names_a_field_the_test_does_not_read(self):
        _, warnings = self.publish({**sign_in_model("a"), "data_sets": [{"name": "x", "Colour": "red"}, {"User": "y"}]})
        self.assertTrue(any("Colour" in w and "does not read" in w for w in warnings), warnings)
        self.assertIn('{ index: 2, name: "Row 2" },', self.text("playwright-ts/tests/a.spec.ts"))

    def test_json_data_files_take_a_row_per_data_set(self):
        (self.folder / "config.json").write_text('{"TEST_DATA_FORMAT": "json"}', encoding="utf-8")
        self.publish({**sign_in_model("a"), "data_sets": SETS})
        rows = json.loads(self.text("Data/a.json"))["Data"]
        self.assertEqual([list(r)[:3] for r in rows], [["Environment", "Identifier", "Data Set"]] * 2)
        self.assertEqual([r["User"] for r in rows], ["gold", "silver"])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_javascript_test_is_valid(self):
        self.publish({**sign_in_model("a"), "data_sets": SETS})
        done = subprocess.run([NODE, "--check", str(self.app / "playwright-js" / "tests" / "a.spec.js")],
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_python_runtime_reads_each_data_sets_row(self):
        self.publish({**sign_in_model("a"), "data_sets": SETS})
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import web_common as w\n"
                "seen = []\n"
                "def test_a(data_set=1):\n"
                "    row = w.data('a', data_set)\n"
                "    seen.append((row['User'], row['Password']))\n"
                "runs = w.each_data_set(test_a, [(1, 'Gold'), (2, 'Silver')])\n"
                "[r() for r in runs]\n"
                "print([r.__name__ for r in runs], seen)")
        env = {k: v for k, v in os.environ.items() if k not in ("QE_DATA_ROW", "PYTHONIOENCODING")
               and not k.startswith("QE_SECRET_")}
        env["QE_TYPED_SECRETS_DIR"] = str(self.folder / "typed")
        done = subprocess.run([sys.executable, "-c", code, str(self.app / "playwright-py")], capture_output=True,
                              text=True, encoding="utf-8", timeout=60, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "['test_a[Gold]', 'test_a[Silver]'] [('gold', 'g-pw'), ('silver', 'pw')]",
                         "each row types its own password (NEW-320: from the secret data file beside the data file)")


class TheModel(unittest.TestCase):

    def test_the_test_cases_data_sets_reach_the_model(self):
        _, _, model = model_builder.build_model({"objective": "x", "steps": [], "data_sets": SETS},
                                                {"steps": []}, {"steps": []}, {"elements": []})
        self.assertEqual(model["data_sets"], SETS)
        _, _, model = model_builder.build_model({"objective": "x", "steps": []}, {"steps": []}, {"steps": []},
                                                {"elements": []})
        self.assertNotIn("data_sets", model)
        rows, warnings = pe.model_data_sets({"data_sets": SETS}, {"USER": "ann", "PASSWORD": "pw"},
                                            {"USER": "User", "PASSWORD": "Password"})
        self.assertEqual(rows, [("Gold customer", {"USER": "gold", "PASSWORD": "g-pw"}),
                                ("Silver customer", {"USER": "silver", "PASSWORD": "pw"})])
        self.assertEqual(warnings, [])
        self.assertEqual(pe.model_data_sets({}, {}, {}), ([], []))
        self.assertEqual(pe.test_names("t", ["A", "a", ""]), [(1, "t - A"), (2, "t - a - Row 2"), (3, "t - Row 3")])


if __name__ == "__main__":
    unittest.main()
