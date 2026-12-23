"""
NEW-254: a scenario gives a test values under columns the test no longer reads (its rebuild renamed them); the check
before a run must stop the run and name the columns the test reads now - whatever the test's comments and strings say.

Checks:
    a Playwright test whose notes say "the values in the steps are the defaults" (a string naming the data row's
    variable) is judged like any: a scenario giving it its old column names is blocked, the problem names the columns
    the test reads and the nearest one (the test keeps the column in a variable of the old column's words)
    only a spec's code counts (code_of): a test(, a data( call or a read in a comment or a string is none
    the library's list of a framework's tests reads the titles the same way (one reading)
    a person's dismissal of the message holds for the columns the test read then: when the test reads other columns,
    the message comes back; the check before a run is never silenced by a dismissal
    a column the test reads passes
    the same for the Robot family: a keyword that keeps "From Account" in ${account_name_step_7}
    a data sheet default the build found differs between runs (its data record's "varies") stops a run that relies on
    it, in the check before a run and in the editor; a value the scenario gives passes; a cell a person changed is
    theirs; the same for the Robot family
    misuse: another project's member cannot check this project's scenario

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_read_columns -v
"""
import os
import tempfile
import unittest
from pathlib import Path

import helpers
from test_e2e_engine import make_frameworks  # noqa: E402,F401  (sets E2E_PROJECT before the e2e package is first imported)

import e2e.config  # noqa: E402
from e2e import datasheet, playwright  # noqa: E402
from e2e.server import Studio  # noqa: E402
from qeip.api import Platform  # noqa: E402
from qeip.auth import PROJECT  # noqa: E402
from qeip.frameworks import playwright_suites  # noqa: E402
from test_projects import scenario_folder  # noqa: E402
from test_step_checks import CHECKOUT, folder_with, playwright_framework, robot_framework, scenario  # noqa: E402
from test_testcases import with_pipeline_code  # noqa: E402

# A built test's shape: its notes are strings that speak of "the values", its variables keep the old column words.
MOVE_SPEC = '''import { test } from "@playwright/test";
import { data } from "../../../support/data";
test.beforeEach(async ({}, testInfo) => {
  testInfo.annotations.push({ type: "precondition", description: "Takes: From, To (the values in the steps are the defaults)." });
});
// values["Account Name Step 7"] was read here before the rebuild; test("old title", ...) too
test("move", async ({ page }) => {
  const values = await data("Move");
  const accountNameStep7 = values["From Account Option"] ?? "";
  const accountNameStep9 = values["To Account Option"] ?? "";
  const amount = values["Amount"] ?? "";
  await page.selectOption("#from", accountNameStep7);
  await page.selectOption("#to", accountNameStep9);
  await page.fill("#amount", `${amount}`);
});
'''
MOVE = "Apps/shop/tests/move.spec.ts"
ROBOT_MOVE = "Move Money\n    ${account_name_step_7}=    Get Data    From Account\n    Log    ${account_name_step_7}\n"


def problems_of(found):
    """The check's problems about values given (this temp framework has no node_modules: not this rule's)."""
    return [p["message"] for p in found["problems"] if "no Playwright in" not in p["message"]]


class CodeOnly(unittest.TestCase):
    """The one reading of a spec: its code, never its comments and strings."""

    def test_comments_and_strings_are_not_code(self):
        text = ('const a = `x ${values["A"]} y`; // values["B"] test("ghost", 1)\n'
                '/* data("X") */ const r = /a"b/; f("values", \'data(\') ; test("real", async () => {});\n')
        code = playwright.code_of(text)
        self.assertEqual(len(code), len(text))
        self.assertEqual(code.count("\n"), text.count("\n"))
        self.assertIn('${values["', code, "a template's ${...} is code")
        self.assertNotIn("ghost", code)
        self.assertNotIn("data(", code)
        self.assertEqual(playwright.test_titles(text), ["real"])

    def test_the_library_lists_the_titles_the_same_way(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = playwright_framework(Path(tmp) / "Pw")
            helpers.write(root / MOVE, MOVE_SPEC)
            listed = {s["file"]: s["tests"] for s in playwright_suites(root)}
            self.assertEqual(listed[MOVE], ["move"], "the commented test( is no test")


class CheckBeforeRun(unittest.TestCase):

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pw = playwright_framework(tmp / "Pw")
        helpers.write(self.pw / MOVE, MOVE_SPEC)
        datasheet.write_sheet(self.pw / "Apps" / "shop" / "Data" / "Move.json",
                              [{"From Account Option": "Checking 0005", "To Account Option": "Savings 0008",
                                "Amount": "10"}])
        robot = robot_framework(tmp / "Robot")
        helpers.write(robot / "Apps" / "shop" / "Pages" / "ShopCheckoutPage.resource", CHECKOUT + ROBOT_MOVE)
        self.folder = folder_with(tmp / "Folder", robot, self.pw)
        e2e.config.use_project(self.folder)
        self.studio = Studio()

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def move(self, data):
        return {"id": "move", "framework": "Pw", "test": MOVE, "tests": ["move"], "data": data}

    def test_old_column_names_given_to_a_rebuilt_playwright_test_stop_the_run(self):
        spec = playwright.read_spec(self.pw / MOVE)
        self.assertEqual(spec.partial, [], "the notes' words are no use of the data row")
        self.assertEqual(list(spec.reads), ["From Account Option", "To Account Option", "Amount"])
        scenario(self.folder, "Old", [self.move({"Account Name Step 7": "Checking", "Account Name Step 9": "Savings"})])
        found = self.studio.check("Old")
        problems = problems_of(found)
        self.assertFalse(found["ok"])
        self.assertEqual(len(problems), 2, problems)
        reads = '(it reads: "From Account Option", "To Account Option", "Amount")'
        self.assertIn(f'step 1 (move) gives "Account Name Step 7" but the test reads no such column {reads}; '
                      f'"From Account Option" looks like the same column', problems[0])
        self.assertIn('"To Account Option" looks like the same column', problems[1])
        relinks = [m["fix"]["relink"] for m in self.studio.validation("Old")["validation"] if m["check"] == "data"]
        self.assertEqual(relinks, [{"from": "Account Name Step 7", "to": "From Account Option"},
                                   {"from": "Account Name Step 9", "to": "To Account Option"}],
                         "offered to the person, never applied on its own")

    def test_a_column_the_test_reads_passes(self):
        scenario(self.folder, "Now", [self.move({"From Account Option": "Checking 0006", "Amount": "12"})])
        self.assertEqual(problems_of(self.studio.check("Now")), [])

    def test_a_dismissal_holds_only_for_the_columns_the_test_read_then(self):
        scenario(self.folder, "Kept", [self.move({"Note": "x"})])
        message = next(m for m in self.studio.validation("Kept")["validation"] if m["check"] == "data")
        self.studio.dismiss("Kept", {"id": message["id"]})
        again = next(m for m in self.studio.validation("Kept")["validation"] if m["check"] == "data")
        self.assertTrue(again["dismissed"], "still shown, as dismissed")
        self.assertEqual(len(problems_of(self.studio.check("Kept"))), 1, "a dismissal never lets the run start")
        spec = self.pw / MOVE                                       # the test is rebuilt: it reads other columns
        spec.write_text(MOVE_SPEC.replace('"Amount"', '"Transfer Amount"'), encoding="utf-8")
        stat = spec.stat()
        os.utime(spec, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
        changed = next(m for m in self.studio.validation("Kept")["validation"] if m["title"] == "Note is not read by the test")
        self.assertFalse(changed["dismissed"], "the test's columns changed since the person's choice")
        self.assertIn('"Transfer Amount"', changed["evidence"])

    def test_the_robot_family_gets_the_same_rule(self):
        scenario(self.folder, "Robot", [{"id": "web1", "framework": "Web", "keywords": [
            {"keyword": "Start Session", "args": ["shop", "standard"]}, {"keyword": "Move Money"}],
            "data": {"Account Name Step 7": "Checking"}}])
        problems = [p for p in problems_of(self.studio.check("Robot")) if " gives " in p]   # From Account has no value too
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('gives "Account Name Step 7" but the test reads no such column (it reads: "From Account")',
                      problems[0])
        self.assertIn('"From Account" looks like the same column', problems[0])


ROBOT_SUITE = ("*** Settings ***\nResource    ../Pages/ShopCheckoutPage.resource\n\n*** Test Cases ***\n"
               "Move\n    Move Money\n")


class VaryingDefaults(unittest.TestCase):
    """A data sheet default the build found differs between runs (its data record's "varies": an account ending, a
    balance) stops a run that relies on it; a value the scenario gives passes."""

    def setUp(self):
        self._was = e2e.config.PROJECT
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pw = playwright_framework(tmp / "Pw")
        helpers.write(self.pw / MOVE, MOVE_SPEC)
        self.sheet = self.pw / "Apps" / "shop" / "Data" / "Move.json"
        datasheet.write_sheet(self.sheet, [{"From Account Option": "Checking 0005", "To Account Option": "Savings",
                                            "Amount": "10"}])
        helpers.write(self.pw / "Apps" / "shop" / ".generated-data.json", {"Data/Move.json": {
            "written": {"From Account Option": "Checking 0005", "To Account Option": "Savings", "Amount": "10"},
            "varies": ["From Account Option"]}})
        self.robot = robot_framework(tmp / "Robot")
        helpers.write(self.robot / "Apps" / "shop" / "Pages" / "ShopCheckoutPage.resource", CHECKOUT + ROBOT_MOVE)
        helpers.write(self.robot / "Apps" / "shop" / "Tests" / "Move.robot", ROBOT_SUITE)
        datasheet.write_sheet(self.robot / "Apps" / "shop" / "Data" / "Move.json",
                              [{"Environment": "QA", "Identifier": "T1", "From Account": "Checking 0005"}])
        helpers.write(self.robot / "Apps" / "shop" / ".generated-data.json", {"Data/Move.json": {
            "written": {"From Account": "Checking 0005"}, "varies": ["From Account"]}})
        self.folder = folder_with(tmp / "Folder", self.robot, self.pw)
        e2e.config.use_project(self.folder)
        self.studio = Studio()

    def tearDown(self):
        e2e.config.use_project(self._was)
        self._tmp.cleanup()

    def move(self, data):
        return {"id": "move", "framework": "Pw", "test": MOVE, "tests": ["move"], "data": data}

    def test_a_scenario_relying_on_a_varying_default_is_stopped(self):
        scenario(self.folder, "Relies", [self.move({"Amount": "12"})])
        found = self.studio.check("Relies")
        self.assertFalse(found["ok"])
        self.assertEqual(problems_of(found), [
            'step 1 (move) takes "From Account Option" from its test\'s data sheet, but the build found that this '
            'value differs between runs (a date or a record of the application, such as an account or a balance): '
            'give the step its value (its data, the scenario\'s test data, or an earlier step)'])
        titles = [m["title"] for m in self.studio.validation("Relies")["validation"] if m["check"] == "data"]
        self.assertEqual(titles, ["From Account Option differs between runs"], "the editor says the same")

    def test_a_value_the_scenario_gives_passes(self):
        scenario(self.folder, "Gives", [self.move({"From Account Option": "{{run.number}} Checking"})])
        self.assertEqual(problems_of(self.studio.check("Gives")), [])

    def test_a_cell_a_person_changed_is_theirs(self):
        datasheet.write_sheet(self.sheet, [{"From Account Option": "Checking 0006", "To Account Option": "Savings",
                                            "Amount": "10"}])
        scenario(self.folder, "Theirs", [self.move({})])
        self.assertEqual(problems_of(self.studio.check("Theirs")), [])

    def test_the_robot_family_gets_the_same_rule(self):
        scenario(self.folder, "RobotRelies", [{"id": "web1", "framework": "Web", "test": "Apps/shop/Tests/Move.robot",
                                               "tests": ["Move"]}])
        problems = problems_of(self.studio.check("RobotRelies"))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('takes "From Account" from its test\'s data sheet, but the build found that this value differs',
                      problems[0])
        scenario(self.folder, "RobotGives", [{"id": "web1", "framework": "Web", "test": "Apps/shop/Tests/Move.robot",
                                              "tests": ["Move"], "data": {"From Account": "Checking 0006"}}])
        self.assertEqual(problems_of(self.studio.check("RobotGives")), [])


class OtherProject(unittest.TestCase):
    """Misuse: a member of another project asks for the check of this project's scenario."""

    def setUp(self):
        self._e2e_project = e2e.config.PROJECT
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        with_pipeline_code(self.paths)
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        robot = robot_framework(tmp / "Robot")
        self.folder_a = scenario_folder(tmp / "Workspace" / "ScenA", "Empty A", robot)
        self.folder_b = scenario_folder(tmp / "Workspace" / "ScenB", "Empty B", robot)
        self.p = Platform(self.paths, start_threads=False)
        self.p.frameworks.add(robot, "Robot")
        self.p.settings.save({"scenario.project": str(self.folder_a)})
        self.p.projects.create("Team B", "", workspace=False)
        self.p.projects.update("team-b", frameworks=["Robot"], settings={"scenario.project": str(self.folder_b)})

    def tearDown(self):
        self.p.close()
        e2e.config.use_project(self._e2e_project)
        self._tmp.cleanup()
        self._repo.__exit__(None, None, None)

    def check(self, pid, name):
        mark = PROJECT.set(pid)
        try:
            with e2e.config.within_project(self.p.e2e.project()):
                return self.p.e2e.studio().check(name)
        finally:
            PROJECT.reset(mark)

    def test_a_scenario_of_another_project_is_never_read(self):
        scenario(self.folder_a, "Only A", [{"id": "web1", "framework": "Robot", "keyword": "Open Home", "args": [],
                                            "data": {"Account Name Step 7": "Checking"}}])
        self.assertTrue(problems_of(self.check("default", "Only A")))
        with self.assertRaises(Exception) as refused:
            self.check("team-b", "Only A")
        self.assertEqual(getattr(refused.exception, "status", None), 404, refused.exception)


if __name__ == "__main__":
    unittest.main()
