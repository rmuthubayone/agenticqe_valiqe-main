"""Automation Scenario Builder across frameworks, the e2e package (from the E2E-Framework project): unit tests, and real scenario runs across two small frameworks made in a temporary folder
with the frameworks' own test data layer (Data.resource, DataSource.py, Excel.py, Secrets.py, copied from the first
framework of the project's frameworks.json that has them, as the frameworks copy it): Alpha keeps its data in JSON, Beta in Excel.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_engine -v
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLATFORM))

from qeip.e2e_bridge import is_project  # noqa: E402

# The frameworks' data layer (Data.resource, DataSource.py...) is copied from the first framework that has it, of a scenario project
# in the workspace (E2E_PROJECT, else the first one next to this repository); the tests that need it skip without it.
if not os.environ.get("E2E_PROJECT"):
    found = [p for p in sorted(PLATFORM.parents[2].iterdir()) if p.is_dir() and is_project(p)]
    os.environ["E2E_PROJECT"] = str(found[0] if found else PLATFORM)

from e2e import datasheet  # noqa: E402
from e2e.catalog import Catalog  # noqa: E402
from e2e.config import ConfigError, load_frameworks, load_scenario  # noqa: E402
from e2e.planner import MISSING, literal  # noqa: E402
from e2e.refs import Context, RefError, parse  # noqa: E402
from e2e.runner import (RUN_LOCK, RunBusy, Runner, plan_json, plan_scenario, print_plan,  # noqa: E402
                        running, take_run_lock)
from datetime import datetime, timedelta  # noqa: E402

CONFIG = {"TEST_DATA_FORMAT": "json", "DATA_DELIMITER": ","}

SHOP_RESOURCE = """*** Settings ***
Resource    ../Data.resource


*** Keywords ***
Shop Suite Setup
    Initialize

Place Order
    [Arguments]    ${product}
    ${prefix}=    Get Data    Order Prefix
    ${email}=    Get Data    Email
    Should Contain    ${email}    @
    VAR    ${order}=    ${prefix}-${product}
    Set Data    Order Number    ${order}
    RETURN    ${order}
"""

BUY_SUITE = """*** Settings ***
Resource       ../../Resources/Shop/Shop.resource
Suite Setup    Shop Suite Setup


*** Test Cases ***
Buy
    ${product}=    Get Data    Product
    ${order}=    Place Order    ${product}
    ${local_total}=    Set Variable    42.50
    Log    ${CURDIR}
"""

WAREHOUSE_RESOURCE = """*** Settings ***
Resource    Data.resource


*** Keywords ***
Ship Order
    [Arguments]    ${order}
    ${carrier}=    Get Data    Carrier
    Should Start With    ${order}    ORD-
    RETURN    SHIP-${order}-${carrier}

Check Total
    [Arguments]    ${total}
    Should Be Equal    ${total}    42.50

Check Token
    [Arguments]    ${token}
    Should Be Equal    ${token}    s3cret
"""

SHIP_SUITE = """*** Settings ***
Resource       ../Resources/Warehouse.resource
Suite Setup    Initialize


*** Variables ***
${EXPECTED_SHIPMENT}=    not given


*** Test Cases ***
Ship
    ${order}=    Get Data    Order Number
    ${shipment}=    Ship Order    ${order}
    Should Be Equal    ${shipment}    ${EXPECTED_SHIPMENT}
    Shipment Looks Right    ${shipment}
    Set Data    Shipment    ${shipment}


*** Keywords ***
Shipment Looks Right
    [Arguments]    ${shipment}
    Should Start With    ${shipment}    SHIP-
"""


# a test that fails and logs a screenshot of the failure (in its teardown, as the browser libraries do)
SHOT_SUITE = """*** Settings ***
Library        OperatingSystem
Resource       ../Resources/Warehouse.resource
Suite Setup    Initialize
Test Teardown  Screenshot Of The Failure


*** Test Cases ***
Shot
    ${order}=    Get Data    Order Number
    Should Start With    ${order}    NOPE-    msg=the order ${order} was not found


*** Keywords ***
Screenshot Of The Failure
    Create File    ${OUTPUT DIR}${/}failure.png    not really a picture
    Log    <img src="failure.png" width="400px">    html=True
"""


def data_layer():
    """The first framework of the scenario project (E2E_PROJECT) with the data layer its family names (its data
    resource and Libraries/DataSource.py, Excel.py, Secrets.py); None when there is none."""
    from e2e.config import project_folder
    if not (project_folder() / "frameworks.json").is_file():
        return None                     # no framework settings in the project (CI has no workspace): nothing to copy from
    for fw in load_frameworks().values():          # settings that are there but broken still fail the tests
        resource = fw.keywords.get("data_resource")
        if resource and (fw.root / resource).is_file() and all(
                (fw.root / "Libraries" / lib).is_file() for lib in ("DataSource.py", "Excel.py", "Secrets.py")):
            return fw
    return None


def make_frameworks(root):
    """Alpha (JSON) and Beta (Excel) in root, and a frameworks.json; None when the data layer is not found."""
    source = data_layer()
    if source is None:
        return None
    for name, fmt in (("Alpha", "json"), ("Beta", "excel")):
        fw = root / f"{name}-Framework"
        (fw / "Resources").mkdir(parents=True)
        (fw / "Libraries").mkdir()
        (fw / "Tests").mkdir()
        shutil.copy2(source.root / "Resources" / "Data.resource", fw / "Resources")
        for lib in ("DataSource.py", "Excel.py", "Secrets.py"):
            shutil.copy2(source.root / "Libraries" / lib, fw / "Libraries")
        (fw / "config.json").write_text(json.dumps({"TEST_DATA_FORMAT": fmt, "DATA_DELIMITER": ","}))
    alpha, beta = root / "Alpha-Framework", root / "Beta-Framework"
    (alpha / "Resources" / "Shop").mkdir()
    (alpha / "Resources" / "Shop" / "Shop.resource").write_text(SHOP_RESOURCE, encoding="utf-8")
    (alpha / "Tests" / "Shop").mkdir()
    (alpha / "Tests" / "Shop" / "Buy.robot").write_text(BUY_SUITE, encoding="utf-8")
    datasheet.write_sheet(alpha / "Test Data" / "Common Test Data.json",
                          [{"Environment": "QA", "Identifier": "DEFAULT", "Order Prefix": "ORD"}])
    datasheet.write_sheet(alpha / "Test Data" / "Buy.json",
                          [{"Environment": "QA", "Identifier": "DEFAULT", "Product": "P1", "Email": "a@b.c",
                            "Order Number": "OLD-1"}])
    (beta / "Resources" / "Warehouse.resource").write_text(WAREHOUSE_RESOURCE, encoding="utf-8")
    (beta / "Tests" / "Ship.robot").write_text(SHIP_SUITE, encoding="utf-8")
    datasheet.write_sheet(beta / "Test Data" / "Common Test Data.xlsx",
                          [{"Environment": "UAT", "Identifier": "DEFAULT", "Carrier": "UPS"}])
    datasheet.write_sheet(beta / "Test Data" / "Ship.xlsx",
                          [{"Environment": "UAT", "Identifier": "DEFAULT", "Order Number": "ORD-OLD",
                            "Shipment": None}])
    config = {"frameworks": {
        "Alpha": {"path": str(alpha), "python": sys.executable,
                  "keyword_steps": {"resources": ["Resources/Shop/Shop.resource"], "suite_setup": "Shop Suite Setup"}},
        "Beta": {"path": str(beta), "python": sys.executable,
                 "keyword_steps": {"resources": ["Resources/Warehouse.resource"]}}}}
    (root / "frameworks.json").write_text(json.dumps(config, indent=2))
    return root / "frameworks.json"


def write_scenario(root, name, content):
    path = root / f"{name}.json"
    path.write_text(json.dumps(content, indent=2))
    return path


SCENARIO = {
    "name": "Buy And Ship",
    "data": {"Product": "P7", "Email": "e2e@test.example"},
    "steps": [
        {"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot",
         "capture": {"Total": "${local_total}"}},
        {"id": "ship", "framework": "Beta", "test": "Tests/Ship.robot",
         "variables": {"EXPECTED_SHIPMENT": "SHIP-{{buy.Order Number}}-UPS"}},
        {"id": "checks", "framework": "Beta", "keywords": [
            {"keyword": "Ship Order", "args": ["{{Order Number}}"], "assign": "Second Shipment"},
            {"keyword": "Should Be Equal", "args": ["{{Second Shipment}}", "{{ship.Shipment}}"]},
            {"keyword": "Check Total", "args": ["{{Total}}"]},
            {"keyword": "Check Token", "args": ["{{secret:Beta Token}}"]}]},
        {"id": "again", "framework": "Alpha", "keyword": "Place Order", "args": ["{{scenario.Product}}-2"],
         "assign": "Second Order", "data": {"Email": "other@test.example"}},
    ],
}


class Units(unittest.TestCase):
    def test_a_step_that_failed_since_its_pass_gives_no_old_values(self):
        """GAP-67: a skipped step reuses values only from its newest run when that run passed it."""
        from e2e.runner import last_values
        with tempfile.TemporaryDirectory() as tmp:
            for n, (name, status) in enumerate([("run-a", "PASS"), ("run-b", "FAIL")]):
                d = Path(tmp) / name
                d.mkdir()
                (d / "run.json").write_text(json.dumps({"scenario": "s", "rows": [{"row": 1, "steps": [
                    {"id": "login", "status": "PASS", "produced": {"a": "1"}, "data": {}},
                    {"id": "buy", "status": status, "produced": {"o": "old"}, "data": {}}]}]}), encoding="utf-8")
                os.utime(d / "run.json", (1000 + n * 10, 1000 + n * 10))
                os.utime(d, (1000 + n * 10, 1000 + n * 10))
            found = last_values("s", tmp)[1]
        self.assertEqual(found["login"]["produced"], {"a": "1"})
        self.assertFalse(found.get("buy"))

    def test_the_runs_a_run_was_given_are_the_only_ones_it_reuses(self):
        """NEW-215: last_values leaves out the runs hidden gives (only_runs: the platform's list of the project's own
        runs, read from its file); a list that cannot be read gives no run rather than every run; no list: every run."""
        from e2e.groups import last_values, only_runs, read_earlier_runs, write_earlier_runs
        with tempfile.TemporaryDirectory() as tmp:
            for n, name in enumerate(("s-20261130-101010", "s-20261130-111111")):
                d = Path(tmp) / name
                d.mkdir()
                (d / "run.json").write_text(json.dumps({"scenario": "s", "rows": [{"row": 1, "steps": [
                    {"id": "buy", "status": "PASS", "produced": {"o": name}, "data": {}}]}]}), encoding="utf-8")
            listed = write_earlier_runs(Path(tmp) / "s-20261130-121212", ["s-20261130-101010"])
            given = read_earlier_runs(listed)
            self.assertEqual(last_values("s", tmp, hidden=only_runs(given))[1]["buy"]["produced"],
                             {"o": "s-20261130-101010"}, "the newer run is not among its runs")
            self.assertEqual(last_values("s", tmp, hidden=only_runs(None))[1]["buy"]["produced"],
                             {"o": "s-20261130-111111"}, "no list: the newest run")
            (Path(tmp) / "broken.json").write_text("{not json", encoding="utf-8")
            for unreadable in (Path(tmp) / "missing.json", Path(tmp) / "broken.json"):
                self.assertEqual(read_earlier_runs(unreadable), set())
                self.assertEqual(last_values("s", tmp, hidden=only_runs(read_earlier_runs(unreadable))), {})

    def test_the_run_command_gives_each_runner_the_runs_it_may_reuse(self):
        """NEW-215: `e2e run --earlier-runs FILE` (the portal's list) reaches every runner of the run; without it the
        runner reuses from every run; a list that cannot be read gives none."""
        from unittest import mock
        import e2e.__main__ as cli

        def run_with(*extra):
            made = []
            def group(scenarios, make, *a, **kw):
                return [make(s, None, True) or (s, 0, None) for s in scenarios]

            with mock.patch.object(cli, "load_frameworks", lambda f: {}), mock.patch.object(cli, "settings", dict), \
                    mock.patch.object(cli, "load_scenario", lambda n, f: n), \
                    mock.patch.object(cli, "Runner", lambda *a, **kw: made.append(kw.get("earlier"))), \
                    mock.patch.object(cli, "run_group", group):
                self.assertEqual(cli.main(["run", "a", "b", *extra]), 0)
            return made

        with tempfile.TemporaryDirectory() as tmp:
            listed = Path(tmp) / "earlier_runs.json"
            listed.write_text(json.dumps(["a-20261130-101010"]), encoding="utf-8")
            self.assertEqual(run_with("--earlier-runs", str(listed)), [{"a-20261130-101010"}] * 2)
            self.assertEqual(run_with("--earlier-runs", str(Path(tmp) / "gone.json")), [set(), set()])
        self.assertEqual(run_with(), [None, None])

    def test_literal_keeps_text(self):
        self.assertEqual(literal(""), "${EMPTY}")
        self.assertEqual(literal("a  b"), "a \\ b")
        self.assertEqual(literal("${x} # = \\"), "\\${x} # \\= \\\\")
        self.assertEqual(literal("#x "), "\\#x${SPACE}")

    def test_references(self):
        ids = ["order", "ship"]
        self.assertEqual(parse("order.Order Number", ids).kind, "step")
        self.assertEqual(parse("Card No. 2", ids).kind, "latest")
        self.assertEqual(parse("scenario.Email", ids).column, "Email")
        self.assertEqual(parse("secret:Portal Password", ids).column, "Portal Password")
        ctx = Context({"Email": "x@y"}, ids)
        ctx.record("order", {"Order Number": "1"}, {"Order Number": "1", "Qty": "3"})
        self.assertEqual(ctx.resolve("{{order.Order Number}}", "ship")[0], "1")
        self.assertEqual(ctx.resolve("{{order.Qty}}", "ship")[0], "3")          # an input of an earlier step
        self.assertEqual(ctx.resolve("N-{{Order Number}}/{{Email}}", "ship")[0], "N-1/x@y")
        with self.assertRaises(RefError):
            ctx.resolve("{{Qty}}", "ship")                                     # not produced: needs the step id
        with self.assertRaises(RefError):
            ctx.resolve("{{ship.X}}", "order")                                 # not an earlier step

    def test_run_number(self):
        # a value new on every run: the whole number, or its last digits (zero-padded) for a fixed length
        ids = ["order", "ship"]
        self.assertEqual(parse("run.number", ids).kind, "run")
        ctx = Context({}, ids, run_number=217238400)
        self.assertEqual(ctx.resolve("user{{run.number}}", "order")[0], "user217238400")
        self.assertEqual(ctx.resolve("9{{run.number:8}}", "ship")[0], "917238400")
        self.assertEqual(Context({}, ids, run_number=42).resolve("{{run.number:4}}", "order")[0], "0042")
        self.assertEqual(ctx.resolve("{{run.number}}", "order")[1], ["run number"])
        with self.assertRaises(RefError):
            ctx.resolve("{{run.id}}", "order")
        later = Context({}, ids)
        self.assertGreater(later.run_number, 217238400)                      # from the clock: later runs, larger
        from e2e.config import RESERVED_IDS
        self.assertIn("run", RESERVED_IDS)                                    # no step is called "run"

    def test_catalog_reads_the_column_an_argument_names(self):
        # Get Data ${column}: the column the call gives (by position, by name, the default), not "any column"
        with tempfile.TemporaryDirectory() as folder:
            suite = Path(folder) / "Pay.robot"
            suite.write_text("""*** Test Cases ***
Pay
    ${gift}=    Use Payment    Use Gift Card
    ${points}=    Use Payment    column=Use Loyalty
    Use Payment
    Save Value    Paid    yes
    Use Payment    ${unknown}

*** Keywords ***
Use Payment
    [Arguments]    ${column}=Use Cash
    ${value}=    Get Data    ${column}
    RETURN    ${value}

Save Value
    [Arguments]    ${name}    ${value}
    Write It    ${name}    ${value}

Write It
    [Arguments]    ${column}    ${value}
    Set Data    ${column}    ${value}
""", encoding="utf-8")
            usage = Catalog(folder).test_usage(suite)
            self.assertEqual(set(usage.reads), {"Use Gift Card", "Use Loyalty", "Use Cash"})
            self.assertEqual(set(usage.writes), {"Paid"})
            self.assertEqual(len(usage.dynamic), 1)                      # ${unknown}: not known before the run

    def test_datasheet_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            for ext in (".json", ".xlsx"):
                path = Path(folder) / f"x{ext}"
                datasheet.write_sheet(path, [{"A": "1", "B": None, "C": ["x", "y"]}], ["A", "B", "C"])
                self.assertEqual(datasheet.read_rows(path), [{"A": "1", "B": None, "C": "x,y"}])


class Scenarios(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-tests-"))
        cls.frameworks_file = make_frameworks(cls.tmp)
        if cls.frameworks_file is None:
            raise unittest.SkipTest("no framework with Resources/Data.resource (a framework of E2E_PROJECT with the data layer)")
        cls.frameworks = load_frameworks(cls.frameworks_file)
        os.environ["BETA_TOKEN"] = "s3cret"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        os.environ.pop("BETA_TOKEN", None)

    def scenario(self, name, content):
        return load_scenario(write_scenario(self.tmp, name, content), self.frameworks)

    def test_catalog_follows_keywords(self):
        cat = Catalog(self.frameworks["Alpha"].root)
        usage = cat.test_usage(self.frameworks["Alpha"].root / "Tests" / "Shop" / "Buy.robot")
        self.assertEqual(set(usage.reads), {"Product", "Order Prefix", "Email"})
        self.assertEqual(set(usage.writes), {"Order Number"})
        self.assertTrue(usage.initializes)

    def test_plan(self):
        scenario = self.scenario("plan", SCENARIO)
        _, _, plans = plan_scenario(scenario, self.frameworks, CONFIG)
        self.assertFalse([e for p in plans for e in p.errors])
        buy, ship, checks, again = plans
        self.assertEqual(buy.sheet["Product"], "P7")                 # scenario data over the test's own sheet
        self.assertEqual(buy.sources["Product"], "scenario data")
        self.assertEqual(buy.sources["Order Prefix"], "common data")
        self.assertEqual(buy.outputs, ["Order Number", "Total"])
        self.assertEqual(ship.sources["Order Number"], "from step buy")  # moved by its column name
        self.assertEqual(ship.sheet["Environment"], "UAT")
        # only what the keywords need: their Get Data columns, the arguments' columns, the assigned output
        self.assertEqual(set(checks.columns), {"Environment", "Identifier", "Carrier", "Order Number", "Shipment",
                                               "Total", "Second Shipment"})
        self.assertEqual(checks.sources["Shipment"], "from step ship")
        self.assertIn("Second Shipment", checks.outputs)
        self.assertEqual(again.sheet["Email"], "other@test.example")
        out = io.StringIO()
        self.assertEqual(print_plan(scenario, None, [{}], plans, out), 0)
        self.assertIn("<buy.Order Number>", out.getvalue())

    def test_references_typed_in_a_data_sheet_are_filled_in(self):
        """BUG-38: {{run.number}} in a sheet value reaches the test filled in; a secret there is refused (the sheet
        is written to a data file)."""
        sheet = self.frameworks["Alpha"].root / "Test Data" / "Buy.json"
        before = sheet.read_bytes()
        content = {"name": "refs", "steps": [{"framework": "Alpha", "test": "Tests/Shop/Buy.robot"}]}
        try:
            datasheet.write_sheet(sheet, [{"Environment": "QA", "Identifier": "DEFAULT", "Product": "P{{run.number:4}}",
                                           "Email": "a@b.c", "Order Number": "OLD-1"}])
            _, _, plans = plan_scenario(self.scenario("refs", content), self.frameworks, CONFIG)
            self.assertFalse(plans[0].errors)
            self.assertRegex(plans[0].sheet["Product"], r"^P\d{4}$")
            datasheet.write_sheet(sheet, [{"Environment": "QA", "Identifier": "DEFAULT", "Product": "P1",
                                           "Email": "{{secret:Mail}}", "Order Number": "OLD-1"}])
            _, _, plans = plan_scenario(self.scenario("refs", content), self.frameworks, CONFIG)
            self.assertTrue(any("cannot go in the data sheet" in e for e in plans[0].errors))
            self.assertIsNone(plans[0].sheet["Email"])
        finally:
            sheet.write_bytes(before)

    def test_plan_reports_missing_values(self):
        content = {"name": "missing", "steps": [{"framework": "Alpha", "test": "Tests/Shop/Buy.robot"}]}
        os.rename(self.frameworks["Alpha"].root / "Test Data" / "Buy.json", self.tmp / "Buy.json")
        try:
            _, _, plans = plan_scenario(self.scenario("missing", content), self.frameworks, CONFIG)
        finally:
            os.rename(self.tmp / "Buy.json", self.frameworks["Alpha"].root / "Test Data" / "Buy.json")
        self.assertEqual(plans[0].sources["Product"], MISSING)
        self.assertEqual(plans[0].sources["Order Prefix"], "common data")

    def _with_sheets(self, buy_row, common_row, content, check=False):
        """Plan (or pre-check) a scenario with the Alpha test's own sheet and the common data replaced for the call."""
        from e2e.runner import precheck
        root = self.frameworks["Alpha"].root / "Test Data"
        files = [root / "Buy.json", root / "Common Test Data.json"]
        before = [f.read_bytes() for f in files]
        try:
            datasheet.write_sheet(files[0], [buy_row])
            datasheet.write_sheet(files[1], [common_row])
            scenario = self.scenario("blank", content)
            if check:
                return precheck(scenario, self.frameworks, CONFIG)
            return plan_scenario(scenario, self.frameworks, CONFIG)[2]
        finally:
            for f, b in zip(files, before):
                f.write_bytes(b)

    def test_a_column_left_blank_on_purpose_is_given_not_missing(self):
        """NEW-187: a column present with an empty value in the test's own sheet or in common data is given (blank):
        a note, never a stop; absent everywhere it is still MISSING; a scenario value wins over a blank sheet value."""
        key = {"Environment": "QA", "Identifier": "DEFAULT"}
        buy = dict(key, Product="", Email="a@b.c", **{"Order Number": "OLD-1"})
        common = dict(key, **{"Order Prefix": "ORD"})
        content = {"name": "blank", "steps": [{"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot"}]}
        # blank in the test's own sheet
        plans = self._with_sheets(buy, common, content)
        self.assertEqual((plans[0].sources["Product"], plans[0].sheet["Product"]), ("test data sheet", ""))
        self.assertTrue(any("'Product' is blank" in w for w in plans[0].warnings))
        found = self._with_sheets(buy, common, content, check=True)
        self.assertTrue(found["ok"], found["problems"])
        # blank only in common data
        plans = self._with_sheets({k: v for k, v in buy.items() if k != "Product"} | {"Product": "P1"},
                                  dict(common, **{"Order Prefix": ""}), content)
        self.assertEqual((plans[0].sources["Order Prefix"], plans[0].sheet["Order Prefix"]), ("common data", ""))
        # absent everywhere: still a stop
        found = self._with_sheets({k: v for k, v in buy.items() if k != "Product"}, common, content, check=True)
        self.assertFalse(found["ok"])
        self.assertIn("'Product' has no value", found["problems"][0]["message"])
        # a scenario value over a blank sheet value
        given = dict(content, data={"Product": "P9"})
        plans = self._with_sheets(buy, common, given)
        self.assertEqual((plans[0].sources["Product"], plans[0].sheet["Product"]), ("scenario data", "P9"))
        # NEW-128: a value given under a column the test does not read still stops
        bad = dict(content, steps=[dict(content["steps"][0], data={"Colour": "red"})])
        found = self._with_sheets(buy, common, bad, check=True)
        self.assertFalse(found["ok"])

    def test_a_step_without_a_title_is_named_by_its_tests(self):
        scenario = self.scenario("titles", {"steps": [
            {"framework": "Alpha", "test": "Tests/Shop/Buy.robot", "tests": ["Buy One", "Buy Two"]},
            {"framework": "Alpha", "test": "Tests/Shop/Buy.robot"},
            {"framework": "Alpha", "test": "Tests/Shop/Buy.robot", "tests": ["Buy One"], "title": "Mine"}]})
        self.assertEqual([s.title for s in scenario.steps], ["Buy One, Buy Two", "Buy", "Mine"],
                         "the tests by name, the suite file when it runs every test, a title given as it is")

    def test_bad_scenarios(self):
        for content, message in (
                ({"steps": [{"framework": "Nope", "test": "x"}]}, "not in frameworks.json"),
                ({"steps": [{"framework": "Alpha"}]}, "give one of"),
                ({"steps": [{"framework": "Alpha", "test": "x", "id": "a"},
                            {"framework": "Alpha", "test": "x", "id": "a"}]}, "used by an earlier step")):
            with self.assertRaisesRegex(ConfigError, message):
                self.scenario("bad", content)
        scenario = self.scenario("bad", {"steps": [
            {"framework": "Alpha", "test": "Tests/Shop/Buy.robot", "data": {"Product": "{{later.X}}"}},
            {"id": "later", "framework": "Alpha", "test": "Tests/Shop/Buy.robot", "tests": ["Nope"]}]})
        _, _, plans = plan_scenario(scenario, self.frameworks, CONFIG)
        self.assertIn("does not come before", plans[0].errors[0])
        self.assertIn("has no test 'Nope'", plans[1].errors[0])

    def test_run_across_frameworks(self):
        scenario = self.scenario("run", SCENARIO)
        results = self.tmp / "results-run"
        rc, run_dir = Runner(scenario, self.frameworks, CONFIG, out=io.StringIO()).run(results)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["PASS"] * 4, json.dumps(steps, indent=2))
        self.assertEqual(rc, 0)
        self.assertEqual(steps[0]["produced"], {"Order Number": "ORD-P7", "Total": "42.50"})
        self.assertEqual(steps[1]["produced"], {"Shipment": "SHIP-ORD-P7-UPS"})
        self.assertEqual(steps[2]["produced"]["Second Shipment"], "SHIP-ORD-P7-UPS")
        self.assertEqual(steps[3]["produced"], {"Order Number": "ORD-P7-2", "Second Order": "ORD-P7-2"})
        for file in ("log.html", "report.html", "output.xml"):
            self.assertTrue((run_dir / file).is_file(), file)
        # the step's sheet holds what it ran with and what it wrote; the framework's own sheet is untouched
        ship_sheet = datasheet.read_rows(run_dir / "02 ship" / "Data" / "Ship.xlsx")[0]
        self.assertEqual(ship_sheet["Shipment"], "SHIP-ORD-P7-UPS")
        own = datasheet.read_rows(self.frameworks["Beta"].root / "Test Data" / "Ship.xlsx")[0]
        self.assertEqual((own["Order Number"], own["Shipment"]), ("ORD-OLD", None))
        self.assertNotIn("s3cret", (run_dir / "03 checks" / "checks - Beta.robot").read_text())
        self.assertNotIn("s3cret", (run_dir / "run.json").read_text())

    def test_lines_of_tests(self):
        """A test with a line left out, and lines of another test as a keyword step of their own (a keyword of that
        test suite and its variables come along)."""
        beta = self.frameworks["Beta"].root
        parts = Catalog(beta).components(beta / "Tests" / "Ship.robot", "Ship")
        self.assertEqual([p["no"] for p in parts], [1, 2, 3, 4, 5])
        self.assertEqual(parts[1]["text"], "${shipment}=    Ship Order    ${order}")
        self.assertEqual(parts[1]["variables"], [{"column": "Order Number", "var": "${order}"}])
        self.assertEqual(parts[4]["variables"], [{"no": 2, "var": "${shipment}"}])
        self.assertEqual(parts[4]["writes"], ["Shipment"])
        content = {"name": "lines", "data": {"Product": "P9", "Email": "e@x.y"}, "steps": [
            {"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot", "tests": ["Buy"],
             "skip": {"Buy": [{"no": 4, "keyword": "Log    ${CURDIR}"}]}},
            {"id": "lines", "framework": "Beta", "keywords": [
                {"keyword": "Ship Order", "args": ["{{Order Number}}"], "assign": "shipment", "from": "Tests/Ship.robot"},
                {"keyword": "Shipment Looks Right", "args": ["{{shipment}}"], "from": "Tests/Ship.robot"},
                {"keyword": "Set Data", "args": ["Shipment", "{{shipment}}"], "from": "Tests/Ship.robot"}]}]}
        rc, run_dir = Runner(self.scenario("lines", content), self.frameworks, CONFIG,
                             out=io.StringIO()).run(self.tmp / "results-lines")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["PASS", "PASS"], json.dumps(steps, indent=2))
        self.assertEqual(steps[1]["produced"]["Shipment"], "SHIP-ORD-P9-UPS")
        self.assertNotIn("Log", (run_dir / "01 buy" / "Buy.robot").read_text(encoding="utf-8"))
        generated = (run_dir / "02 lines" / "lines - Beta.robot").read_text(encoding="utf-8")
        self.assertIn("\nShipment Looks Right\n", generated)            # the suite's own keyword, copied
        self.assertIn("${EXPECTED_SHIPMENT}=", generated)                # and its variables
        # the test changed since the line was left out: said, not run
        content["steps"][0]["skip"]["Buy"][0]["keyword"] = "Log    something else"
        _, _, plans = plan_scenario(self.scenario("lines", content), self.frameworks, CONFIG)
        self.assertIn("the test changed", plans[0].errors[0])
        content["steps"][0]["skip"]["Buy"] = [9]
        _, _, plans = plan_scenario(self.scenario("lines", content), self.frameworks, CONFIG)
        self.assertIn("has 4 lines, not 9", plans[0].errors[0])

    def test_two_arguments_of_one_keyword_that_clash_on_a_column_are_told_apart_by_a_word(self):
        """NEW-248: a data column two different arguments of one keyword would both take is named with a word."""
        import re
        content = {"name": "clash", "data": {"Order Number": "7"}, "steps": [
            {"id": "lines", "framework": "Beta", "keywords": [
                {"keyword": "Ship Order", "args": ["first {{Order Number}}"], "from": "Tests/Ship.robot"},
                {"keyword": "Ship Order", "args": ["second {{Order Number}}"], "from": "Tests/Ship.robot"}]}]}
        _, _, plans = plan_scenario(self.scenario("clash", content), self.frameworks, CONFIG)
        columns = [m.group(1) for line in plans[0].body for m in [re.search(r"\$\{e2e_\d+\}=\s+\S.*?\s{2,}(.*)$", line)] if m]
        self.assertEqual(len(set(columns)), len(columns), plans[0].body)
        self.assertGreaterEqual(len(columns), 2, plans[0].body)
        self.assertFalse([c for c in columns if re.search(r"\(\d", c)], columns)

    def test_failed_step_stops_the_scenario(self):
        content = json.loads(json.dumps(SCENARIO))
        content["steps"][1]["variables"]["EXPECTED_SHIPMENT"] = "something else"
        rc, run_dir = Runner(self.scenario("stop", content), self.frameworks, CONFIG,
                             out=io.StringIO()).run(self.tmp / "results-stop")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["PASS", "FAIL", "NOT RUN", "NOT RUN"])
        self.assertEqual(rc, 3)

    def test_a_step_that_cannot_run_is_recorded_and_the_run_has_its_record(self):
        """BUG-39: an unexpected error in a step (a locked data file) fails that step; run.json is still written."""
        from unittest import mock
        real = Runner.run_step

        def locked(runner, plan, step_dir):
            if plan.step.id == "ship":
                raise PermissionError("the data file is open in Excel")
            return real(runner, plan, step_dir)

        out = io.StringIO()
        with mock.patch.object(Runner, "run_step", locked):
            rc, run_dir = Runner(self.scenario("broke", SCENARIO), self.frameworks, CONFIG, out=out).run(
                self.tmp / "results-broke")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["PASS", "FAIL", "NOT RUN", "NOT RUN"])
        self.assertIn("the data file is open in Excel", steps[1]["reason"])
        self.assertGreater(rc, 0)

    def test_skipped_steps_and_stop(self):
        """A run from a later step, a step commented out (both: what the step gives comes from the last run that
        passed it), and a run stopped during a step (the next ones not run, run.json and the log written)."""
        import threading
        content = json.loads(json.dumps(SCENARIO))
        content["name"] = "Skip Ahead"
        content["steps"] = content["steps"][:2]
        root = self.tmp / "skip-runs"
        Runner(self.scenario("skip", content), self.frameworks, CONFIG, out=io.StringIO()).run(root / "run-first")
        # from step 2 (by id): buy is not run, ship gets the Order Number buy gave in the first run
        rc, run_dir = Runner(self.scenario("skip", content), self.frameworks, CONFIG, out=io.StringIO(),
                             start="ship").run(root / "run-from")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["SKIPPED", "PASS"], json.dumps(steps, indent=2))
        self.assertEqual((rc, summary["started_from"], steps[0]["values_from"]), (0, 2, "run-first"))
        first = json.loads((root / "run-first" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(steps[0]["values_at"], first["finished"], "GAP-67: the time the origin run finished")
        from e2e.server import reused_report
        self.assertRegex(reused_report(root, run_dir, "run-first") or "", r"^/results/run-first/(report|log)\.html$")
        for edited in ("../outside", "..", "a/b", "a\\b", 7):       # a hand-edited run.json: no link, no failure
            self.assertIsNone(reused_report(root, run_dir, edited), edited)
        self.assertEqual(steps[1]["data"]["Order Number"], "ORD-P7")
        self.assertFalse((run_dir / "01 buy").exists())
        # buy commented out: the same
        content["steps"][0]["disabled"] = True
        rc, run_dir = Runner(self.scenario("skip", content), self.frameworks, CONFIG,
                             out=io.StringIO()).run(root / "run-off")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual([(s["status"], s.get("reason")) for s in steps], [("SKIPPED", "commented out"), ("PASS", None)])
        with self.assertRaises(ValueError):
            Runner(self.scenario("skip", content), self.frameworks, CONFIG, start=3)
        # stopped while buy runs
        content["steps"][0]["disabled"] = False
        target = root / "run-stopped"

        def stop_when_buy_starts():
            for _ in range(600):
                if (target / "01 buy").is_dir():
                    from e2e.runner import request_stop
                    request_stop(target)
                    return
                threading.Event().wait(0.1)
        threading.Thread(target=stop_when_buy_starts, daemon=True).start()
        rc, run_dir = Runner(self.scenario("skip", content), self.frameworks, CONFIG, out=io.StringIO()).run(target)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["STOPPED", "NOT RUN"], json.dumps(steps, indent=2))
        self.assertTrue(summary["stopped"])
        self.assertEqual(rc, 2)

    def test_a_run_reuses_values_only_from_the_runs_it_was_given(self):
        """NEW-215: a run the platform queued with the list of its project's runs (earlier) reuses what a step not
        run gave only from those: another project's run of the shared folder gives it nothing; its own still does."""
        content = json.loads(json.dumps(SCENARIO))
        content["name"] = "Given Runs"
        content["steps"] = content["steps"][:2]
        root = self.tmp / "given-runs"
        Runner(self.scenario("given", content), self.frameworks, CONFIG, out=io.StringIO()).run(root / "run-first")
        _, run_dir = Runner(self.scenario("given", content), self.frameworks, CONFIG, out=io.StringIO(),
                            start="ship", earlier={"run-own"}).run(root / "run-other")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertFalse(steps[0].get("values_from"), "run-first is not among its runs: nothing reused from it")
        self.assertNotEqual((steps[1].get("data") or {}).get("Order Number"), "ORD-P7")
        _, run_dir = Runner(self.scenario("given", content), self.frameworks, CONFIG, out=io.StringIO(),
                            start="ship", earlier={"run-first"}).run(root / "run-own")
        steps = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["rows"][0]["steps"]
        self.assertEqual((steps[0]["values_from"], steps[1]["data"]["Order Number"]), ("run-first", "ORD-P7"))

    def test_execute_until(self):
        """A run executed until a step ends after it: the steps after it are skipped, not failed; with a start step
        too, only the steps from the one to the other run."""
        content = json.loads(json.dumps(SCENARIO))
        content["name"] = "Until"
        root = self.tmp / "until-runs"
        out = io.StringIO()
        rc, run_dir = Runner(self.scenario("until", content), self.frameworks, CONFIG, out=out,
                             until=2).run(root / "run-until")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["PASS", "PASS", "SKIPPED", "SKIPPED"], json.dumps(steps, indent=2))
        self.assertEqual((rc, summary["failed_steps"], summary["ended_at"], steps[2]["reason"]),
                         (0, 0, 2, "the run ends at step 2"))
        self.assertNotIn("started_from", summary)
        self.assertFalse((run_dir / "03 checks").exists())
        self.assertIn("--- 03 checks [Beta]: skipped (the run ends at step 2)", out.getvalue())
        # from ship until ship (by id): buy's Order Number from the run above
        rc, run_dir = Runner(self.scenario("until", content), self.frameworks, CONFIG, out=io.StringIO(),
                             start="ship", until="ship").run(root / "run-one")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        steps = summary["rows"][0]["steps"]
        self.assertEqual([s["status"] for s in steps], ["SKIPPED", "PASS", "SKIPPED", "SKIPPED"], json.dumps(steps, indent=2))
        self.assertEqual((rc, summary["started_from"], summary["ended_at"]), (0, 2, 2))
        # until the last step: a whole run
        self.assertEqual(Runner(self.scenario("until", content), self.frameworks, CONFIG, until="again").end, 3)
        with self.assertRaises(ValueError):
            Runner(self.scenario("until", content), self.frameworks, CONFIG, until=5)
        with self.assertRaises(ValueError):
            Runner(self.scenario("until", content), self.frameworks, CONFIG, start=3, until="ship")

    def test_a_run_of_an_empty_script_fails_naming_the_file(self):
        """NEW-283: a step whose script is empty is a plan error naming it (nothing is run), not a run that runs
        nothing; the file itself is not changed."""
        from e2e.runner import precheck
        suite = self.frameworks["Alpha"].root / "Tests" / "Shop" / "Buy.robot"
        whole = suite.read_text(encoding="utf-8")
        self.addCleanup(suite.write_text, whole, encoding="utf-8")
        suite.write_text("", encoding="utf-8")
        found = precheck(self.scenario("empty", json.loads(json.dumps(SCENARIO))), self.frameworks, CONFIG)
        self.assertFalse(found["ok"])
        messages = [p["message"] for p in found["problems"]]
        self.assertTrue(any("Buy.robot: it is empty" in m for m in messages), messages)
        self.assertEqual(suite.read_text(encoding="utf-8"), "")

    def test_check_before_a_run(self):
        """UX-18: every step of every chosen data row planned before a live run: files, frameworks, values,
        secrets and references; what is missing is listed by step (and row), nothing is run."""
        from e2e.runner import precheck
        good = precheck(self.scenario("check", SCENARIO), self.frameworks, CONFIG)
        self.assertTrue(good["ok"], good["problems"])
        self.assertEqual((good["rows"], good["steps"], good["environments"]), ([1], 4, ["QA", "UAT"]))
        # a secret not set on this machine
        token = os.environ.pop("BETA_TOKEN")
        try:
            found = precheck(self.scenario("check", SCENARIO), self.frameworks, CONFIG)
        finally:
            os.environ["BETA_TOKEN"] = token
        self.assertFalse(found["ok"])
        self.assertEqual([(p["no"], p["step"]) for p in found["problems"]], [(3, "checks")])
        self.assertIn("the secret 'Beta Token' is not set", found["problems"][0]["message"])
        self.assertIn("BETA_TOKEN", found["problems"][0]["message"])
        # a file that is not there, a reference to a later step, a data row that does not exist
        content = json.loads(json.dumps(SCENARIO))
        content["steps"][1]["test"] = "Tests/Nope.robot"
        content["steps"][3]["data"]["Email"] = "{{checks.Nothing}}"
        found = precheck(self.scenario("check", content), self.frameworks, CONFIG, rows=[1, 4])
        messages = [(p["no"], p["message"]) for p in found["problems"]]
        self.assertTrue(any(no is None and "no data row 4" in m for no, m in messages), messages)
        self.assertTrue(any(no == 2 and "test suite not found" in m for no, m in messages), messages)
        self.assertTrue(any(no == 4 and "{{checks.Nothing}}" in m for no, m in messages), messages)
        # from step 2 until step 2: only that step is checked
        found = precheck(self.scenario("check", content), self.frameworks, CONFIG, start="ship", until="ship")
        self.assertEqual(({p["no"] for p in found["problems"]}, found["steps"]), ({2}, 1))

    def test_check_lists_the_rows_a_value_is_missing_in(self):
        """A value one data row has and another lacks: the check names the row; a live run of row 1 alone is fine."""
        import e2e.config
        from e2e.runner import precheck
        content = {"name": "rows check", "steps": [{"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot"}]}
        scenario = self.scenario("rows check", content)
        project = e2e.config.PROJECT
        e2e.config.PROJECT = self.tmp
        os.rename(self.frameworks["Alpha"].root / "Test Data" / "Buy.json", self.tmp / "Buy.json")
        try:
            datasheet.write_sheet(self.tmp / "Test Data" / "rows check.json",
                                  [{"Product": "R1", "Email": "a@b.c"}, {"Product": "R2"}])
            found = precheck(scenario, self.frameworks, CONFIG)
            one = precheck(scenario, self.frameworks, CONFIG, rows=[1])
        finally:
            os.rename(self.tmp / "Buy.json", self.frameworks["Alpha"].root / "Test Data" / "Buy.json")
            e2e.config.PROJECT = project
        self.assertFalse(found["ok"])
        self.assertEqual([(p["rows"], p["no"]) for p in found["problems"]], [([2], 1)])
        self.assertIn("'Email' has no value", found["problems"][0]["message"])
        self.assertEqual(found["rows"], [1, 2])
        self.assertTrue(one["ok"], one["problems"])

    def test_a_failure_says_what_failed_and_where_its_screenshot_is(self):
        """UX-19: a failed step carries the failing keyword and its message (not "1 test(s) failed") and the
        screenshot the test logged, to run.json, the console, the dashboard's figures and the notifications."""
        from e2e import metrics
        from e2e.failure import first_failure
        from e2e.runner import first_failed_step
        from qeip.notifications import scenario_steps          # VALIQE's one notification service (ARC-26)

        def run_failure(folder):
            return first_failed_step(json.loads((Path(folder) / "run.json").read_text(encoding="utf-8")))
        beta = self.frameworks["Beta"].root
        (beta / "Tests" / "Shot.robot").write_text(SHOT_SUITE, encoding="utf-8")
        content = {"name": "Shot Flow", "data": {"Product": "P7", "Email": "e@x.y"}, "steps": [
            {"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot"},
            {"id": "shot", "framework": "Beta", "test": "Tests/Shot.robot"}]}
        out = io.StringIO()
        results = self.tmp / "shot-runs"
        rc, run_dir = Runner(self.scenario("shot", content), self.frameworks, CONFIG, out=out).run(
            results / "Shot Flow-1")
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        step = summary["rows"][0]["steps"][1]
        self.assertEqual((rc, step["status"]), (1, "FAIL"))
        self.assertEqual(step["error"]["keyword"], "Should Start With")
        self.assertEqual(step["error"]["test"], "Shot")
        self.assertIn("the order ORD-P7 was not found", step["error"]["message"])
        self.assertTrue(step["reason"].startswith("Should Start With: the order ORD-P7 was not found"), step["reason"])
        self.assertNotIn("test(s) failed", step["reason"])
        self.assertEqual(step["screenshot"], "02 shot/failure.png")
        self.assertTrue((run_dir / step["screenshot"]).is_file())
        self.assertIn("    FAILED   Should Start With: the order ORD-P7 was not found", out.getvalue())
        self.assertEqual((summary["first_failure"]["no"], summary["first_failure"]["screenshot"]),
                         (2, "02 shot/failure.png"))
        # the dashboard's failing steps and last runs, the notifications' step list and link
        board = metrics.dashboard(results, days=0)
        self.assertEqual(board["failing"][0]["last_screenshot"], "Shot Flow-1/02 shot/failure.png")
        self.assertIn("the order ORD-P7 was not found", board["failing"][0]["last_reason"])
        self.assertEqual(board["recent"][0]["failure"]["screenshot"], "Shot Flow-1/02 shot/failure.png")
        failed = [i for i in scenario_steps(run_dir) if i.status == "FAIL"]
        self.assertIn("the order ORD-P7 was not found", failed[0].message)
        self.assertEqual(run_failure(run_dir)["screenshot"], "02 shot/failure.png")
        # a Playwright step's screenshot is in its output.xml as a data: URI: saved next to it
        output = run_dir / "02 shot" / "output.xml"
        text = output.read_text(encoding="utf-8").replace("failure.png", "data:image/png;base64,iVBORw0KGgo=")
        embedded = self.tmp / "embedded"
        embedded.mkdir(exist_ok=True)
        (embedded / "output.xml").write_text(text, encoding="utf-8")
        self.assertEqual(first_failure(embedded / "output.xml")["screenshot"], "failure-screenshot.png")
        self.assertEqual((embedded / "failure-screenshot.png").read_bytes()[:4], b"\x89PNG")
        # a screenshot outside the step's folder is never linked
        (embedded / "output.xml").write_text(text.replace("data:image/png;base64,iVBORw0KGgo=", "../../x.png"),
                                             encoding="utf-8")
        self.assertIsNone(first_failure(embedded / "output.xml")["screenshot"])

    def test_rows(self):
        """A scenario data sheet with two rows: two runs of the scenario, one log and report for both."""
        import e2e.config
        content = json.loads(json.dumps(SCENARIO))
        content["steps"] = content["steps"][:2]
        scenario = self.scenario("rows", content)
        project = e2e.config.PROJECT
        e2e.config.PROJECT = self.tmp
        try:
            datasheet.write_sheet(self.tmp / "Test Data" / "rows.json", [{"Product": "R1"}, {"Product": "R2"}])
            rc, run_dir = Runner(scenario, self.frameworks, CONFIG, out=io.StringIO()).run(self.tmp / "results-rows")
        finally:
            e2e.config.PROJECT = project
        self.assertEqual(rc, 0)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual([r["steps"][0]["produced"]["Order Number"] for r in summary["rows"]], ["ORD-R1", "ORD-R2"])
        self.assertEqual(summary["rows"][0]["steps"][0]["data"]["Email"], "e2e@test.example")  # scenario "data"
        for file in ("Row 1/output.xml", "Row 2/02 ship/output.xml", "log.html", "report.html"):
            self.assertTrue((run_dir / file).is_file(), file)

    def test_values_for_one_run(self):
        """Values for one run (a Teams request): over every data row, recorded with who asked; the sheet unchanged."""
        import e2e.config
        content = json.loads(json.dumps(SCENARIO))
        content["steps"] = content["steps"][:1]
        scenario = self.scenario("values", content)
        sheet = self.tmp / "Test Data" / "values.json"
        project = e2e.config.PROJECT
        e2e.config.PROJECT = self.tmp
        try:
            datasheet.write_sheet(sheet, [{"Product": "R1"}, {"Product": "R2"}])
            before = sheet.read_bytes()
            rc, run_dir = Runner(scenario, self.frameworks, CONFIG, out=io.StringIO(),
                                 values={"Product": "V9", "Api Token": "tok-1"},
                                 requested_by="Ann Tester").run(self.tmp / "results-values")
        finally:
            e2e.config.PROJECT = project
        self.assertEqual(rc, 0)
        summary = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual([r["steps"][0]["produced"]["Order Number"] for r in summary["rows"]], ["ORD-V9", "ORD-V9"])
        self.assertEqual(summary["requested_by"], "Ann Tester")
        self.assertEqual(summary["values"], {"Product": "V9", "Api Token": "***"})     # a secret column masked
        self.assertNotIn("tok-1", (run_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(sheet.read_bytes(), before)                                   # the data sheet as it was
        self.assertFalse((run_dir.parent / RUN_LOCK).exists())                         # the lock goes with the run

    def test_a_second_run_waits_for_the_first(self):
        """A run in the same Results folder holds its lock; another run there is refused until it ends."""
        import subprocess
        content = json.loads(json.dumps(SCENARIO))
        content["steps"] = content["steps"][:1]
        scenario = self.scenario("busy", content)
        root = self.tmp / "results-busy"
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            take_run_lock(root, {"scenario": "Elsewhere", "results": "x"})
            (root / RUN_LOCK).write_text(json.dumps({"pid": other.pid, "scenario": "Elsewhere", "results": "x",
                                                     "started": datetime.now().isoformat()}), encoding="utf-8")
            self.assertEqual(running(root)["scenario"], "Elsewhere")
            with self.assertRaises(RunBusy):
                Runner(scenario, self.frameworks, CONFIG, out=io.StringIO()).run(root / "run-1")
        finally:
            other.kill()
            other.wait()
        self.assertIsNone(running(root))                                              # its process has ended
        rc, _ = Runner(scenario, self.frameworks, CONFIG, out=io.StringIO()).run(root / "run-2")
        self.assertEqual(rc, 0)
        self.assertFalse((root / RUN_LOCK).exists())

    def test_plan_as_data_with_values(self):
        content = json.loads(json.dumps(SCENARIO))
        scenario = self.scenario("plan-json", content)
        data = plan_json(scenario, *plan_scenario(scenario, self.frameworks, CONFIG, values={"Product": "V9"}))
        self.assertEqual([s["id"] for s in data["steps"]], [s["id"] for s in content["steps"]])
        first = {c["name"]: c for c in data["steps"][0]["columns"]}
        self.assertEqual(first["Product"]["value"], "V9")
        self.assertTrue(first["Order Number"]["writes"])
        self.assertIn("Order Number", data["steps"][0]["produces"])
        self.assertFalse(any(s["errors"] for s in data["steps"]))
        json.dumps(data)                                                               # plain data throughout


class RunValues(unittest.TestCase):
    """Values for one run reach the runner in E2E_VALUES; the builder's run call checks their shape."""

    def test_values_from_the_environment(self):
        from e2e.runner import VALUES_ENV, values_from_env
        self.assertEqual(values_from_env({}), {})
        self.assertEqual(values_from_env({VALUES_ENV: " "}), {})
        self.assertEqual(values_from_env({VALUES_ENV: '{" Quantity ": 2, "Note": null}'}),
                         {"Quantity": "2", "Note": ""})
        for bad in ("not json", "[1, 2]", '{"": "x"}'):
            with self.assertRaises(ValueError):
                values_from_env({VALUES_ENV: bad})

    def test_run_request(self):
        from e2e.server import run_environment, run_request
        from qeip.web import ApiError          # the platform's (ARC-26: the builder has no web server of its own)
        self.assertEqual(run_request({}), ({}, ""))
        self.assertEqual(run_request({"values": {"Quantity": 2}, "requested_by": " Ann Tester "}),
                         ({"Quantity": "2"}, "Ann Tester"))
        for body in ({"values": ["x"]}, {"values": {"A": {"b": 1}}}, {"requested_by": 5},
                     {"requested_by": "x" * 201}):
            with self.assertRaises(ApiError):
                run_request(body)
        self.assertEqual(run_environment({}), {})
        self.assertEqual(json.loads(run_environment({"Quantity": "2"})["E2E_VALUES"]), {"Quantity": "2"})

    def test_run_lock_left_over(self):
        root = Path(tempfile.mkdtemp(prefix="e2e-lock-"))
        try:
            self.assertIsNone(running(root))
            lock = take_run_lock(root, {"scenario": "Mine", "results": "r"})
            self.assertEqual(running(root)["scenario"], "Mine")                      # this process holds it
            take_run_lock(root, {"scenario": "Mine again", "results": "r2"})         # its own lock: replaced
            old = (datetime.now() - timedelta(hours=30)).isoformat()
            lock.write_text(json.dumps({"pid": os.getpid(), "scenario": "Old", "started": old}), encoding="utf-8")
            self.assertIsNone(running(root))                                        # too old: left over
            lock.write_text(json.dumps({"pid": 999999999, "scenario": "Gone",
                                        "started": datetime.now().isoformat()}), encoding="utf-8")
            self.assertIsNone(running(root))                                        # no such process
            take_run_lock(root, {"scenario": "Next", "results": "r3"})
            self.assertEqual(running(root)["scenario"], "Next")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_runs_beside_each_other_share_the_folder_and_keep_a_whole_folder_run_out(self):
        """GAP-55: runs started to go beside each other (the portal's scenario jobs, several at once) each hold a
        lock of their own; a run that wants the Results folder to itself is refused while one of them runs, and
        they are refused while such a run holds it."""
        import subprocess
        from e2e.runner import BESIDE_LOCK
        root = Path(tempfile.mkdtemp(prefix="e2e-beside-"))
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            stamp = {"started": datetime.now().isoformat()}
            (root / BESIDE_LOCK.format(pid=other.pid)).write_text(json.dumps(
                {**stamp, "pid": other.pid, "scenario": "Refund", "results": "r1"}), encoding="utf-8")
            mine = take_run_lock(root, {"scenario": "Order", "results": "r2"}, beside=True)   # beside it: fine
            # running() answers any one of the runs side by side (by lock file name, so by pid): either is right
            self.assertIn(running(root)["scenario"], ("Order", "Refund"))
            mine.unlink()
            with self.assertRaises(RunBusy) as caught:          # the whole folder, while one runs beside: no
                take_run_lock(root, {"scenario": "Desk", "results": "r3"})
            self.assertIn("Refund", str(caught.exception))
            self.assertFalse((root / RUN_LOCK).exists(), "nothing of it is left")
            (root / BESIDE_LOCK.format(pid=other.pid)).unlink()
            (root / RUN_LOCK).write_text(json.dumps({**stamp, "pid": other.pid, "scenario": "Desk", "results": "r4"}),
                                         encoding="utf-8")
            with self.assertRaises(RunBusy):                    # beside a run that has the folder to itself: no
                take_run_lock(root, {"scenario": "Order", "results": "r5"}, beside=True)
            self.assertEqual(list(root.glob(".running-beside-*")), [])
        finally:
            other.kill()
            other.wait()
            shutil.rmtree(root, ignore_errors=True)


class Workbook(unittest.TestCase):
    """The Excel front end's Python side: Builder rows <-> scenario, save, check, duplicates, test data."""

    @classmethod
    def setUpClass(cls):
        import e2e.config
        cls.tmp = Path(tempfile.mkdtemp(prefix="e2e-workbook-"))
        cls.frameworks_file = make_frameworks(cls.tmp)
        if cls.frameworks_file is None:
            raise unittest.SkipTest("no framework with Resources/Data.resource (a framework of E2E_PROJECT with the data layer)")
        cls.frameworks = load_frameworks(cls.frameworks_file)
        cls.project = e2e.config.PROJECT
        e2e.config.PROJECT = cls.tmp          # Scenarios and Test Data of the temporary folder
        import e2e.workbook
        e2e.workbook.PROJECT = cls.tmp
        (cls.tmp / "Scenarios").mkdir()

    @classmethod
    def tearDownClass(cls):
        import e2e.config
        import e2e.workbook
        e2e.config.PROJECT = e2e.workbook.PROJECT = cls.project
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def builder_file(self, fields, rows):
        """A workbook with a Scenario Builder sheet laid out as the macro's."""
        import openpyxl
        from e2e.workbook import COLUMNS
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Scenario Builder"
        sheet["A1"] = "Scenario Builder"
        for number, (label, value) in enumerate(fields.items(), 3):
            sheet.cell(number, 1, label)
            sheet.cell(number, 2, value)
        for column, title in enumerate(list(COLUMNS) + ["Expects (from the Library)"], 1):
            sheet.cell(10, column, title)
        for number, row in enumerate(rows, 11):
            for column, title in enumerate(COLUMNS, 1):
                sheet.cell(number, column, row.get(title))
        path = self.tmp / f"builder-{len(list(self.tmp.glob('builder-*')))}.xlsx"
        book.save(path)
        return path

    def test_library_leaves_out_ignored_files(self):
        from e2e.workbook import library
        frameworks = load_frameworks(self.frameworks_file)
        frameworks["Alpha"].ignore = ["data.RESOURCE"]          # any case
        frameworks["Beta"].ignore = ["Tests"]                   # a folder
        rows = library(frameworks)["Library"][1]
        files = {(r["Framework"], r["File"]) for r in rows}
        self.assertNotIn(("Alpha", "Resources/Data.resource"), files)
        self.assertIn(("Alpha", "Resources/Shop/Shop.resource"), files)
        self.assertFalse([r for r in rows if r["Framework"] == "Beta" and r["Type"] == "Test"])
        # still followed: Place Order's Get Data / Set Data (into Data.resource) are known
        place = next(r for r in rows if r["Name"] == "Place Order")
        self.assertEqual((place["Reads"], place["Writes"]), ("Order Prefix, Email", "Order Number"))

    def test_form_state_and_remembered_matches(self):
        """What the form shows: per step its needs with the values earlier steps produce, and a remembered match
        (aliases.json) filling a column by itself."""
        from e2e.config import save_alias
        from e2e.planner import Planner
        from e2e.workbook import state
        rows = [{"Step ID": "buy", "Framework": "Alpha", "Type": "Test", "Test / Keyword": "Tests/Shop/Buy :: Buy"},
                {"Step ID": "ship", "Framework": "Beta", "Type": "Keyword", "Test / Keyword": "Ship Order"}]
        book = self.builder_file({"Scenario Name": "Form"}, rows)
        sheets = state(book, self.frameworks, CONFIG)
        steps, needs = sheets["Steps"][1], sheets["Needs"][1]
        self.assertEqual([(s["Step ID"], s["First Row"], s["Last Row"]) for s in steps], [("buy", 11, 11), ("ship", 12, 12)])
        by_item = {(n["Step ID"], n["Item"]): n for n in needs}
        order = by_item[("ship", "order")]                          # Ship Order's argument, by its name
        self.assertEqual((order["Kind"], order["Level"]), ("argument", "MISSING"))
        self.assertEqual(order["Suggested"], "{{buy.Order Number}}")  # what Buy produces, by its name
        self.assertNotIn(("buy", "${local_total}"), by_item)        # a variable it sets: not listed (no Set Data)
        self.assertEqual(steps[0]["Produces"], "Order Number")      # what it gives: its Set Data
        self.assertIn("Carrier", by_item[("ship", "Carrier")]["Item"])  # Get Data inside the keyword

        # a remembered match: one field (fields.json), suggested first both ways
        from e2e.config import load_aliases, load_same_fields
        save_alias("Order Ref", "Order Number")
        self.assertEqual(load_same_fields(), [{"name": "Order Ref", "fields": ["Order Ref", "Order Number"]}])
        self.assertEqual(load_aliases(), {"Order Ref": ["Order Number"], "Order Number": ["Order Ref"]})
        (self.tmp / "fields.json").unlink()

    def test_same_fields_and_shared_values(self):
        """A value reaches a step under another name of its field (Alpha's Order Number is Beta's Order Ref), and a
        shared field gives every step one value (Carrier typed once; Product taken from the step buy)."""
        from e2e.config import save_same_fields
        save_same_fields([{"name": "Order", "fields": ["Alpha: Order Number", "Beta: Order Ref"]}])
        try:
            content = {"name": "same", "data": {"Product": "P7", "Email": "e@x.y"},
                       "shared": {"Carrier": "FEDEX", "Product": "{{buy.Product}}"}, "steps": [
                           {"id": "buy", "framework": "Alpha", "test": "Tests/Shop/Buy.robot"},
                           {"id": "ship", "framework": "Beta", "keyword": "Ship Order", "args": ["{{Order Ref}}"]},
                           {"id": "again", "framework": "Alpha", "keyword": "Place Order", "args": ["{{Product}}"]}]}
            path = self.tmp / "same.json"
            path.write_text(json.dumps(content), encoding="utf-8")
            _, _, plans = plan_scenario(load_scenario(path, self.frameworks), self.frameworks, CONFIG)
            buy, ship, again = plans
            self.assertFalse([e for p in plans for e in p.errors])
            self.assertEqual(buy.sources["Product"], "scenario data")             # the source step: its own value
            self.assertEqual(str(ship.sheet["Order Ref"]), "<buy.Order Number>")   # Beta's Order Ref <- Alpha's
            self.assertEqual(ship.sources["Order Ref"], "from step buy (as Order Number)")
            self.assertEqual((ship.sheet["Carrier"], ship.sources["Carrier"]), ("FEDEX", "shared Carrier: value"))
            self.assertEqual(again.sources["Product"], "shared Product: step buy's data")
        finally:
            (self.tmp / "fields.json").unlink()

    def test_round_trip(self):
        from e2e.workbook import builder_to_scenario, scenario_to_builder
        fields, rows, messages = scenario_to_builder(SCENARIO)
        self.assertEqual(messages, [])
        self.assertEqual(rows[2]["Step ID"], rows[3]["Step ID"])          # one step's keywords share its id
        self.assertEqual(rows[0]["Test / Keyword"], "Tests/Shop/Buy :: *")
        content, messages = builder_to_scenario(fields, rows)
        self.assertEqual(messages, [])
        self.assertEqual(content["steps"], SCENARIO["steps"])
        self.assertEqual(content["data"], SCENARIO["data"])

    def test_builder_mistakes(self):
        from e2e.workbook import builder_to_scenario
        _, messages = builder_to_scenario({"Scenario Name": "a/b"}, [
            {"Step ID": "x", "Framework": "Alpha", "Type": "Keyword", "Test / Keyword": "Place Order",
             "Data": "no equals sign"},
            {"Step ID": "y", "Framework": "Alpha", "Type": "Other", "Test / Keyword": "K"},
            {"Step ID": "x", "Framework": "Alpha", "Type": "Keyword", "Test / Keyword": "K"}])
        text = " | ".join(m[2] for m in messages)
        for expected in ("cannot hold", "not 'Name = value'", "Test or Keyword", "used by an earlier step"):
            self.assertIn(expected, text)

    def test_save_check_duplicates_and_test_data(self):
        from e2e.workbook import check, duplicates, read_builder, save, scenario_to_builder
        from e2e.runner import template
        # the second step needs Product ({{scenario.Product}}) and Email (Get Data in Place Order) from outside
        content = {"name": "Buy And Ship", "steps": [
            SCENARIO["steps"][0],
            {"id": "again", "framework": "Alpha", "keyword": "Place Order", "args": ["{{scenario.Product}}-2"]}]}
        fields, rows, _ = scenario_to_builder(content)
        book = self.builder_file(fields, rows)
        self.assertEqual(read_builder(book)[0]["Scenario Name"], "Buy And Ship")
        sheets, rc = save(book, self.frameworks, CONFIG)
        self.assertEqual(rc, 0, sheets["Messages"])
        saved = self.tmp / "Scenarios" / "Buy And Ship.json"
        self.assertTrue(saved.is_file())
        sheets, rc = save(book, self.frameworks, CONFIG)
        self.assertEqual(rc, 3)                 # exists: not replaced without overwrite
        sheets, rc = save(book, self.frameworks, CONFIG, overwrite=True)
        self.assertEqual(rc, 0)

        sheets, rc = check(self.frameworks, CONFIG, workbook=book)
        plan = sheets["Data Plan"][1]
        self.assertEqual(rc, 1)                 # Email has no value; {{scenario.Product}} none either
        self.assertIn(("Email", "MISSING"), [(r["Item"], r["Level"]) for r in plan if r["Step"] == "02 again"])
        self.assertTrue(any("scenario.Product" in m[2] for m in sheets["Messages"][1]))

        copy = dict(json.loads(saved.read_text()), name="Copy")
        self.assertEqual([(r["Match"], r["Kind"]) for r in duplicates(self.frameworks, copy)],
                         [("Buy And Ship", "identical")])
        copy["steps"] = copy["steps"] + [{"framework": "Beta", "test": "Tests/Ship.robot"}]
        self.assertEqual(duplicates(self.frameworks, copy)[0]["Kind"], "contains")

        from e2e.__main__ import main
        out, old = io.StringIO(), (sys.stdin, sys.stdout)
        sys.stdin, sys.stdout = io.StringIO(json.dumps(copy)), out
        try:
            rc = main(["duplicates", "--json"])         # the public duplicate check, as the chat listener calls it
        finally:
            sys.stdin, sys.stdout = old
        self.assertEqual(rc, 0)
        self.assertEqual([(r["Match"], r["Kind"]) for r in json.loads(out.getvalue())], [("Buy And Ship", "contains")])

        scenario = load_scenario(saved, self.frameworks)
        target, added, needed = template(scenario, self.frameworks, CONFIG, "excel")
        self.assertEqual(target.name, "Buy And Ship.xlsx")
        self.assertEqual(set(needed), {"Product", "Email"})
        import openpyxl
        book = openpyxl.load_workbook(target)
        header = [c.value for c in book["Data"][1]]
        book["Data"].cell(2, header.index("Product") + 1, "P9")      # the user's value
        book.save(target)
        target, added, _ = template(scenario, self.frameworks, CONFIG, "excel")
        self.assertEqual(added, [])
        self.assertEqual(datasheet.read_rows(target)[0]["Product"], "P9")   # kept
        self.assertIn("Requirements", openpyxl.load_workbook(target).sheetnames)

        # without a format: TEST_DATA_FORMAT of the config (json here); an existing JSON sheet keeps its values
        target.unlink()
        target, _, _ = template(scenario, self.frameworks, CONFIG)
        self.assertEqual(target.name, "Buy And Ship.json")
        content = json.loads(target.read_text(encoding="utf-8"))
        content["Data"][0]["Email"] = ["a@b.c", "d@e.f"]          # a list stays a list
        target.write_text(json.dumps(content), encoding="utf-8")
        target, added, _ = template(scenario, self.frameworks, CONFIG)
        content = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual((added, content["Data"][0]["Email"]), ([], ["a@b.c", "d@e.f"]))
        self.assertEqual(list(content), ["Data"])                       # the frameworks' format: Data only
        self.assertEqual(list(content["Data"][0])[:2], ["Environment", "Identifier"])
        self.assertEqual(datasheet.read_rows(target)[0]["Email"], "a@b.c,d@e.f")   # read as the runner reads it


class SharedCatalog(unittest.TestCase):
    """catalog.shared: one catalog kept between calls (Data flow asks after every change) while its files are as they
    were; a changed file, or a resource an import named appearing, gives a new one."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="e2e-catalog-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "Keys.resource").write_text("*** Keywords ***\nFill\n    Get Data    Name\n", encoding="utf-8")
        self.suite = self.root / "Suite.robot"
        self.suite.write_text("*** Settings ***\nResource    Keys.resource\nResource    Later.resource\n\n"
                              "*** Test Cases ***\nOne\n    Fill\n    Later\n", encoding="utf-8")

    def usage(self):
        from e2e.catalog import shared
        cat = shared(self.root)
        return cat, cat.test_usage(self.suite)

    def test_kept_while_unchanged_and_read_again_after_a_change(self):
        first, usage = self.usage()
        self.assertEqual(list(usage.reads), ["Name"])
        self.assertEqual(usage.unresolved, {"Later"})
        self.assertIs(self.usage()[0], first)
        (self.root / "Keys.resource").write_text("*** Keywords ***\nFill\n    Get Data    Name\n    Get Data    City\n",
                                                 encoding="utf-8")
        second, usage = self.usage()
        self.assertIsNot(second, first)
        self.assertEqual(list(usage.reads), ["Name", "City"])
        (self.root / "Later.resource").write_text("*** Keywords ***\nLater\n    Set Data    Order\n", encoding="utf-8")
        third, usage = self.usage()           # the import that named no file names one now
        self.assertIsNot(third, second)
        self.assertEqual(list(usage.writes), ["Order"])
        self.assertEqual(usage.unresolved, set())

    def test_find_takes_the_first_definition_in_scope(self):
        (self.root / "Other.resource").write_text("*** Keywords ***\nFill\n    Get Data    Other\n", encoding="utf-8")
        cat = Catalog(self.root)
        files = cat.scope(self.root / "Keys.resource") + cat.scope(self.root / "Other.resource")
        self.assertEqual(cat.find("Fill", files).file.name, "Keys.resource")
        self.assertEqual(cat.find("Fill", files[::-1]).file.name, "Other.resource")
        self.assertIsNone(cat.find("Missing", files))


if __name__ == "__main__":
    unittest.main()
