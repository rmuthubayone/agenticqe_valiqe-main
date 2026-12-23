"""Tests of e2e/robot/ExecutionReport.py (the same file as in every framework's Libraries): a small suite is run with robot and its
report checked: the validation points (wrappers, probes, retries, a check as a step), the data read and written, the
masking, the listener and the index page.

    cd agent/intelligence/tests; ../../../.venv/Scripts/python.exe -m unittest test_e2e_report -v
"""
import contextlib
import io
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROBOT_FILES = Path(__file__).resolve().parents[1] / "e2e" / "robot"
sys.path.insert(0, str(ROBOT_FILES))

import robot  # noqa: E402
from robot.api import ExecutionResult  # noqa: E402

import ExecutionReport  # noqa: E402

SUITE = """*** Variables ***
&{DATA}       Order=4711    Pin=9876    Email=jane.doe@example.com
${TRIES}      ${0}

*** Test Cases ***
Order Is Checked
    ${order}=    Get Data    Order
    ${pin}=    Get Data    Pin
    ${email}=    Get Data    Email
    Validate Order    ${order}
    ${found}=    Run Keyword And Return Status    Should Be Equal    a    b
    Wait Until Keyword Succeeds    3x    10ms    Flaky Check
    Should Be True    ${found} == False
    ${delivery}=    Set Variable    8000123
    Set Data    Delivery    ${delivery}
    Log    ${pin} ${email}

Second Test
    Should Be Equal    1    1

*** Keywords ***
Get Data
    [Arguments]    ${column}
    RETURN    ${DATA}[${column}]

Set Data
    [Arguments]    ${column}    ${value}
    No Operation

Validate Order
    [Arguments]    ${expected}
    ${shown}=    Set Variable    4711
    Should Be Equal    ${shown}    ${expected}

Flaky Check
    ${TRIES}=    Evaluate    ${TRIES} + 1
    VAR    ${TRIES}    ${TRIES}    scope=SUITE
    Should Be True    ${TRIES} >= 2
"""


class ExecutionReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="execution-report-"))
        (cls.folder / "Orders.robot").write_text(SUITE, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):  # the listener's "Execution report: ..." lines
            robot.run(str(cls.folder / "Orders.robot"), outputdir=str(cls.folder / "out"), log="NONE",
                      report="NONE", listener=str(ROBOT_FILES / "ExecutionReport.py"),
                      stdout=io.StringIO(), stderr=io.StringIO())
        cls.output = cls.folder / "out" / "output.xml"
        cls.test = ExecutionResult(str(cls.output)).suite.tests[0]
        cls.report = ExecutionReport.TestReport(cls.test, cls.output.parent)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def checks(self):
        return [check for step in self.report.steps for check in step["checks"]]

    def test_validation_points(self):
        checks = self.checks()
        # Validate Order (its Should Be Equal), Flaky Check's last attempt, Should Be True as a step; not the probe
        self.assertEqual([c["name"] for c in checks], ["Should Be Equal", "Should Be True", "Should Be True"])
        self.assertTrue(all(c["status"] == "PASS" for c in checks))
        # the step Validate Order names the field; the value expected is the value found (the check passed)
        self.assertEqual((checks[0]["field"], checks[0]["expected"], checks[0]["actual"]), ("Order", "4711", "4711"))
        self.assertEqual(checks[1]["check"], "Flaky Check › Should Be True")

    def test_steps(self):
        # Set Variable and Log are not steps; the probe and the retry are
        self.assertEqual([s["name"] for s in self.report.steps],
                         ["Validate Order", "Run Keyword And Return Status", "Wait Until Keyword Succeeds",
                          "Should Be True"])

    def test_data_read_and_written(self):
        self.assertEqual(self.report.inputs, {"Order": "4711", "Pin": "9876", "Email": "jane.doe@example.com"})
        self.assertEqual(self.report.outputs, [("Delivery", "8000123", 4)])

    def test_masking(self):
        self.assertEqual(ExecutionReport.mask("Pin", "9876"), ("••••••••", True))
        self.assertEqual(ExecutionReport.mask("Email", "jane.doe@example.com")[0], "ja••••@e••••.com")
        self.assertEqual(ExecutionReport.mask("Portal UserName", "jdoe12")[0], "jd••••")
        self.assertEqual(ExecutionReport.mask("Order", "4711"), ("4711", False))
        self.assertEqual(self.report.shown("Note", "9876")[0], "••••••••")  # a secret's value, in another field

    def test_listener_pages(self):
        folder = self.output.parent / "report"
        pages = sorted(p.name for p in folder.glob("*.html"))
        self.assertEqual(pages, ["Orders - Order Is Checked.html", "Orders - Second Test.html", "index.html"])
        page = (folder / "Orders - Order Is Checked.html").read_text(encoding="utf-8")
        self.assertNotIn("9876", page)
        self.assertNotIn("jane.doe@example.com", page)
        self.assertIn("Validation Points", page)
        self.assertRegex(page, r'Validations passed</div><div class="value">3 / 3<')
        index = (folder / "index.html").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'<a href="Orders - ', index)), 2)

    def test_formats(self):
        out = self.folder / "html-only"
        written = ExecutionReport.write_reports(self.output, out, ["html"], quiet=True)
        self.assertEqual(len(written), 3)
        self.assertFalse(list(out.glob("*.pdf")))
        self.assertEqual(ExecutionReport.write_reports(self.output, self.folder / "none", [], quiet=True), [])


OWN_KEYWORDS = """*** Test Cases ***
Order Is Kept
    ${order}=    Read Value    Order
    Should Be Equal    ${order}    4711
    Keep Value    Delivery    8000123

*** Keywords ***
Read Value
    [Arguments]    ${column}
    RETURN    4711

Keep Value
    [Arguments]    ${column}    ${value}
    No Operation
"""


class FrameworksOwnDataKeywords(unittest.TestCase):
    """RUL-10: a framework whose frameworks.json names its own read / write keywords keeps its input and output data
    in the report when the runner names them (--read / --write); the page says which keyword wrote the values."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="execution-report-own-"))
        self.addCleanup(shutil.rmtree, self.folder, True)
        (self.folder / "Keep.robot").write_text(OWN_KEYWORDS, encoding="utf-8")
        robot.run(str(self.folder / "Keep.robot"), outputdir=str(self.folder / "out"), log="NONE", report="NONE",
                  stdout=io.StringIO(), stderr=io.StringIO())
        self.output = self.folder / "out" / "output.xml"
        self.test = ExecutionResult(str(self.output)).suite.tests[0]

    def test_the_named_keywords_are_the_data(self):
        report = ExecutionReport.TestReport(self.test, self.output.parent, read=("read value",),
                                            write=("Keep_Value",))       # matched as Robot matches names
        self.assertEqual(report.inputs, {"Order": "4711"})
        self.assertEqual(report.outputs, [("Delivery", "8000123", 1)])
        self.assertEqual([s["name"] for s in report.steps], ["Should Be Equal"], "the data keywords are no steps")
        default = ExecutionReport.TestReport(self.test, self.output.parent)
        self.assertEqual((default.inputs, default.outputs), ({}, []))

    def test_the_command_line_names_them(self):
        out = self.folder / "pages"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = ExecutionReport.main([str(self.output), "--out", str(out), "--no-pdf",
                                       "--read", "Read Value", "--write", "Keep Value"])
        self.assertEqual(rc, 0)
        page = (out / "Keep - Order Is Kept.html").read_text(encoding="utf-8")
        self.assertIn("8000123", page)
        self.assertIn('with <span class="mono">Keep Value</span>', page)
        self.assertNotIn("Set Data", page)


if __name__ == "__main__":
    unittest.main()
