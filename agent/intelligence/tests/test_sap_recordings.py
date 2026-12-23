"""
SAP recording tests (4.3.10): a recorded script saved and built into a test of
an SAP framework - the framework's own keywords for the steps that do what
they do, values into the data file, nothing secret kept, files written safely
and dry-run. A mini framework with a stand-in SapGuiLibrary: no SAP GUI needed.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
from pathlib import Path
import sys
import threading
import unittest
import urllib.error
import urllib.request

import helpers
from qeip import sap_spy
from qeip.api import Platform, register_routes
from qeip.sap_recordings import Builder, SapRecordings, escape, parse, unescape, vkey, wrap
from qeip.web import Router, make_server

FAKE_LIB = '''
def run_transaction(code): pass
def input_text_by_tooltip(tooltip, value, parent="wnd[0]/usr"): pass
def sap_input_text(element_id, value): pass
def send_vkey(key, window=0): pass
def click_element_by_tooltip(tooltip, parent="wnd[0]"): pass
def sap_click_element(element_id): pass
def sap_get_value(locator, kind="id"): return "x"
def element_value_should_be(element_id, value): pass
def input_password(element_id, password): pass
def click_cell(element_id, row, column): pass
'''

SAP_RESOURCE = """*** Settings ***
Library    ../../Libraries/FakeSap.py

*** Keywords ***
SAP Suite Setup
    No Operation
SAP Test Teardown
    No Operation
Get Data
    [Arguments]    ${column}
    RETURN    x
Set Data
    [Arguments]    ${column}    ${value}
    No Operation
Get Secret
    [Arguments]    ${name}
    RETURN    s
"""

SALES_RESOURCE = """*** Settings ***
Resource    SAP.resource

*** Keywords ***
VA03 Display Sales Order
    [Arguments]    ${order}
    Run Transaction    VA03
    Input Text By Tooltip    Sales Document    ${order}
    Click Element By Tooltip    Continue${SPACE}${SPACE}${SPACE}(Enter)
    Log    the order is shown
VA03 Back
    Click Element By Tooltip    Back${SPACE}${SPACE}${SPACE}(F3)
Several Items
    [Arguments]    @{items}
    Run Transaction    VA01
    Send Vkey    0
"""

STEPS = [
    {"type": "GuiOkCodeField", "label": "okcd", "robot": ["Run Transaction    VA03"], "field": {"value": "VA03"}},
    {"type": "GuiCTextField", "label": "VBAK-VBELN",
     "robot": ["Input Text By Tooltip    Sales Document    2500022683", "Sap Input Text    wnd[0]/usr/ctxtVBAK-VBELN    2500022683"],
     "field": {"tooltip": "Sales Document", "name": "VBAK-VBELN", "value": "2500022683"}},
    {"type": "GuiMainWindow", "label": "wnd[0]", "robot": ["Send Vkey    0"], "field": {}},
    {"type": "GuiTextField", "label": "VBKD-BSTKD",
     "robot": ["${customer_reference}=    Sap Get Value    Customer Reference    tooltip"],
     "field": {"tooltip": "Customer Reference", "name": "VBKD-BSTKD"}},
    {"type": "GuiTextField", "label": "VBAK-NETWR", "check": True,
     "robot": ["Element Value Should Be    wnd[0]/usr/txtVBAK-NETWR    195,95"],
     "field": {"tooltip": "Net Value of the Sales Order in Document Currency", "text": "195,95"}},
    {"type": "GuiPasswordField", "label": "BCODE", "robot": ["Input Password    wnd[0]/usr/pwdRSYST-BCODE    ${password}"],
     "field": {"tooltip": "Password", "value": "hunter22", "text": "hunter22", "secret": True}},
    {"type": "GuiShell", "label": "shell",
     "robot": ['# no SapGuiLibrary keyword for: session.findById("wnd[0]/usr/shell").selectItem(\'1\', \'&Hierarchy\')'],
     "field": {}},
    {"type": "GuiShell", "label": "grid", "robot": ["Click Cell    wnd[0]/usr/grid    ${row}    ${column}"], "field": {}},
]


def mini_framework(root, fmt="excel", existing_setup=None):
    helpers.write(root / "Libraries" / "FakeSap.py", FAKE_LIB)
    helpers.write(root / "Resources" / "SAP" / "SAP.resource", SAP_RESOURCE)
    helpers.write(root / "Resources" / "SAP" / "Sales.resource", SALES_RESOURCE)
    helpers.write(root / "config.json", {"TEST_DATA_FORMAT": fmt, "DATA_DELIMITER": ","})
    helpers.write(root / "Test Data" / "Common Test Data.json",
                  {"Data": [{"Environment": "Dev", "Identifier": "MAIN", "SAP System": "ST1"}]})
    (root / "Tests" / "SAP").mkdir(parents=True, exist_ok=True)
    if existing_setup:
        helpers.write(root / "Tests" / "SAP" / "Existing.robot",
                      f"*** Settings ***\nResource    ../../Resources/SAP/SAP.resource\nSuite Setup    {existing_setup}\n\n"
                      "*** Test Cases ***\nT\n    No Operation\n")
    return root


class OneFramework:
    def __init__(self, root):
        self.row = {"name": root.name, "root": str(root), "python": sys.executable}

    def get(self, name):
        return self.row

    def active(self):
        return self.row


class HelperTests(unittest.TestCase):
    def test_statements(self):
        self.assertEqual(unescape(escape("  two  spaces\\ ")), "  two  spaces\\ ")
        self.assertEqual(parse("${x}=    Sap Get Value    a    tooltip"), ("${x}=", "Sap Get Value", ["a", "tooltip"]))
        self.assertEqual(parse("# comment"), (None, None, None))
        self.assertEqual(vkey("Send Vkey", ["0"]), (0, "0"))
        self.assertEqual(vkey("Click Element By Tooltip", ["Continue${SPACE}${SPACE}${SPACE}(Enter)"]), (0, "0"))
        self.assertEqual(vkey("Click Element By Tooltip", ["Exit   (Shift+F3)", "wnd[1]"]), (15, "1"))
        self.assertIsNone(vkey("Click Element By Tooltip", ["Display Header Details"]))
        long_call = "Element Value Should Be    " + "wnd[0]/usr/" + "x" * 80 + "    ${expected}"
        self.assertEqual(wrap(long_call)[1:], ["    ...    wnd[0]/usr/" + "x" * 80, "    ...    ${expected}"])


class BuilderTests(unittest.TestCase):
    def test_keywords_data_and_problems(self):
        with helpers.temp_repo() as paths:
            fw = mini_framework(paths.repo / "fw", existing_setup="SAP Suite Setup")
            out = Builder({"name": "Display Order", "steps": STEPS}, fw).run()
            suite = out["suite"]
            self.assertEqual(out["mapped"], [{"keyword": "VA03 Display Sales Order", "resource": "Sales.resource",
                                              "steps": [1, 2, 3]}])
            self.assertIn("    VA03 Display Sales Order    ${sales_document}\n", suite)
            self.assertIn("Resource         ../../Resources/SAP/Sales.resource", suite)
            self.assertIn("    ${sales_document}=    Get Data    Sales Document\n", suite)
            self.assertIn("    Set Data    Customer Reference    ${customer_reference}\n", suite)
            self.assertIn("${expected_net_value_sales}", suite)
            self.assertIn("    ${sap_password}=    Get Secret    SAP Password\n", suite)
            self.assertIn("Input Password    wnd[0]/usr/pwdRSYST-BCODE    ${sap_password}", suite)
            self.assertNotIn("hunter22", suite + json.dumps(out["data"]))
            row = out["data"]["row"]
            self.assertEqual((row["Environment"], row["Identifier"]), ("Dev", "MAIN"))
            self.assertEqual(row["Sales Document"], "2500022683")
            self.assertEqual(row["Customer Reference"], "")
            self.assertEqual(row["Expected Net Value of the Sales Order in Document Currency"], "195,95")
            self.assertEqual(len(out["problems"]), 2)                    # the comment step and the ${row} cell
            self.assertTrue(any("${row}" in p for p in out["problems"]))
            self.assertTrue(out["files"][1]["path"].endswith("Display Order.xlsx"))

    def test_no_keyword_when_the_steps_differ(self):
        with helpers.temp_repo() as paths:
            fw = mini_framework(paths.repo / "fw", fmt="json")
            steps = [dict(STEPS[0], robot=["Run Transaction    VA02"])] + STEPS[1:3]
            out = Builder({"name": "Change Order", "steps": steps}, fw).run()
            self.assertEqual(out["mapped"], [])
            self.assertIn("    Run Transaction    VA02\n", out["suite"])
            self.assertIn("    Input Text By Tooltip    Sales Document    ${sales_document}\n", out["suite"])
            self.assertIn("Resource         ../../Resources/SAP/SAP.resource", out["suite"])
            self.assertTrue(out["files"][1]["path"].endswith("Change Order.json"))
            # the button with the Enter tooltip does what Send Vkey 0 does
            steps = STEPS[:2] + [{"robot": ["Click Element By Tooltip    Continue${SPACE}${SPACE}${SPACE}(Enter)"]}]
            self.assertEqual(len(Builder({"name": "x", "steps": steps}, fw).run()["mapped"]), 1)


class RecordingsTests(unittest.TestCase):
    def test_save_build_write_and_dry_run(self):
        with helpers.temp_repo() as paths:
            fw = mini_framework(paths.repo / "fw", fmt="json")
            rec = SapRecordings(paths, OneFramework(fw))
            with self.assertRaises(ValueError):
                rec.save("", STEPS)
            saved = rec.save("Display Order", STEPS)
            stored = rec.get(saved["slug"])
            self.assertNotIn("hunter22", json.dumps(stored))                # a secret field's value is never kept
            self.assertEqual([r["name"] for r in rec.list()], ["Display Order"])
            preview = rec.build(saved["slug"])
            self.assertNotIn("written", preview)
            self.assertFalse((fw / "Tests" / "SAP" / "Display Order.robot").exists())
            done = rec.build(saved["slug"], write=True)
            self.assertEqual(len(done["written"]), 2)
            self.assertTrue(done["dry_run"]["ok"], done["dry_run"]["output"])
            data = json.loads((fw / "Test Data" / "Display Order.json").read_text(encoding="utf-8"))
            self.assertEqual(data["Data"][0]["Sales Document"], "2500022683")
            again = rec.build(saved["slug"], write=True)                     # existing files: not overwritten
            self.assertEqual((again["written"], len(again["conflicts"])), ([], 2))
            forced = rec.build(saved["slug"], write=True, force=True)
            self.assertEqual(len(forced["written"]), 2)
            rec.delete(saved["slug"])
            self.assertEqual(rec.list(), [])
            with self.assertRaises(KeyError):
                rec.get(saved["slug"])


class BuildOptionsTests(unittest.TestCase):
    def test_folder_name_and_edited_data_then_the_last_build_is_kept(self):
        with helpers.temp_repo() as paths:
            fw = mini_framework(paths.repo / "fw", fmt="json")
            (fw / "Tests" / "SAP" / "Sales").mkdir(parents=True)
            rec = SapRecordings(paths, OneFramework(fw))
            saved = rec.save("Display Order", STEPS)
            preview = rec.build(saved["slug"], folder="SAP/Sales", test_name="Display a sales order",
                                values={"Sales Document": "2500099999", "Environment": "QA2", "Not a column": "x"})
            suite_path = Path(preview["files"][0]["path"])
            self.assertEqual(suite_path, fw / "Tests" / "SAP" / "Sales" / "Display a sales order.robot")
            self.assertIn("Resource         ../../../Resources/SAP/Sales.resource", preview["suite"],
                          "the resource found from the folder the test is in")
            self.assertEqual((preview["data"]["row"]["Sales Document"], preview["data"]["row"]["Environment"]),
                             ("2500099999", "QA2"))
            self.assertNotIn("Not a column", preview["data"]["row"])
            self.assertIn("SAP/Sales", preview["folders"])
            self.assertIsNone(rec.list()[0]["last_build"], "a preview is no build")

            done = rec.build(saved["slug"], folder="SAP/Sales", test_name="Display a sales order",
                             values={"Sales Document": "2500099999"}, write=True)
            self.assertTrue(done["dry_run"]["ok"], done["dry_run"]["output"])
            self.assertEqual(done["suite_path"], "Tests/SAP/Sales/Display a sales order.robot")
            data = json.loads((fw / "Test Data" / "Display a sales order.json").read_text(encoding="utf-8"))
            self.assertEqual(data["Data"][0]["Sales Document"], "2500099999")
            last = rec.list()[0]["last_build"]
            self.assertEqual((last["suite"], last["dry_run_ok"], last["test_name"]),
                             ("Tests/SAP/Sales/Display a sales order.robot", True, "Display a sales order"))
            rec.save("Display Order", STEPS)
            self.assertEqual(rec.list()[0]["last_build"]["suite"], last["suite"], "saved again: its last build kept")

            for bad in ("../outside", "a/../../b", "x:y", "C:/Windows"):         # a leading / is trimmed: under Tests
                with self.assertRaises(ValueError, msg=bad):
                    rec.build(saved["slug"], folder=bad)
            with self.assertRaises(ValueError):
                rec.build(saved["slug"], values={"Sales Document": ["a list"]})

    def test_the_script_in_progress_is_kept_as_a_draft(self):
        with helpers.temp_repo() as paths:
            rec = SapRecordings(paths)
            self.assertEqual(rec.draft()["steps"], [])
            rec.save_draft([dict(STEPS[1], run=7, picked=True), STEPS[5], {"robot": ["x"], "junk": "dropped"}])
            draft = rec.draft()
            self.assertEqual(len(draft["steps"]), 3)
            self.assertEqual((draft["steps"][0]["run"], draft["steps"][0]["picked"]), (7, True), "the browser's bookkeeping kept")
            self.assertNotIn("hunter22", json.dumps(draft), "a password is never kept")
            self.assertNotIn("junk", draft["steps"][2])
            self.assertEqual(rec.list(), [], "a draft is no saved recording")
            rec.save_draft([])
            self.assertEqual(rec.draft()["steps"], [])
            with self.assertRaises(ValueError):
                rec.save_draft("not a list")


class DiagnoseTests(unittest.TestCase):
    """Why SAP GUI cannot be reached, with stand-in COM objects (no SAP GUI needed)."""

    class Obj:
        def __init__(self, **props):
            self.__dict__.update(props)

    def run_with(self, getobject, running=True):
        import types
        win32 = types.ModuleType("win32com")
        client = types.ModuleType("win32com.client")
        client.GetObject = getobject
        win32.client = client
        pythoncom = types.ModuleType("pythoncom")
        pythoncom.CoInitialize = pythoncom.CoUninitialize = lambda: None
        saved = {k: sys.modules.get(k) for k in ("win32com", "win32com.client", "pythoncom")}
        sys.modules.update({"win32com": win32, "win32com.client": client, "pythoncom": pythoncom})
        try:
            return [(c["check"], c["ok"]) for c in sap_spy.diagnose(running=lambda: running)], sap_spy.diagnose(running=lambda: running)
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def engine(self, *connections):
        return self.Obj(Children=list(connections))          # sap_spy.children iterates the collection

    def test_sap_logon_not_running(self):
        checks, _ = self.run_with(lambda name: None, running=False)
        self.assertEqual(checks[-1], ("SAP Logon is running", False))

    def test_sap_logon_not_answering(self):
        def fail(name):
            raise OSError("no such object")
        checks, _ = self.run_with(fail)
        self.assertEqual(checks[-1], ("SAP Logon offers its scripting object", False))

    def test_scripting_off_on_this_pc(self):
        class Gui:
            @property
            def GetScriptingEngine(self):
                raise OSError("scripting disabled")
        checks, full = self.run_with(lambda name: Gui())
        self.assertEqual(checks[-1], ("Scripting is enabled on this PC", False))
        self.assertIn("Enable scripting", full[-1]["detail"])

    def test_no_connection_then_scripting_off_on_a_server(self):
        checks, _ = self.run_with(lambda name: self.Obj(GetScriptingEngine=self.engine()))
        self.assertEqual(checks[-1], ("A connection is open", False))
        on = self.Obj(Description="DEV", Id="/app/con[0]", DisabledByServer=False)
        off = self.Obj(Description="PRD", Id="/app/con[1]", DisabledByServer=True)
        checks, full = self.run_with(lambda name: self.Obj(GetScriptingEngine=self.engine(on, off)))
        self.assertEqual(checks[-2:], [("Scripting is allowed by DEV", True), ("Scripting is allowed by PRD", False)])
        self.assertIn("sapgui/user_scripting", full[-1]["detail"])


class SpyTests(unittest.TestCase):
    class El:
        def __init__(self, **props):
            self.__dict__.update(props)

    def test_field_info_keeps_no_secret(self):
        field = sap_spy.field_info(self.El(Type="GuiCTextField", Tooltip="Sales Document", Name="VBAK-VBELN",
                                           Text="123"), ("SP", "text", "123"))
        self.assertEqual((field["tooltip"], field["value"], field["secret"]), ("Sales Document", "123", False))
        field = sap_spy.field_info(self.El(Type="GuiPasswordField", Tooltip="Password", Name="BCODE",
                                           Text="hunter22"), ("SP", "text", "hunter22"))
        self.assertEqual((field["value"], field["text"], field["secret"]), (None, "", True))

    def test_clearing_no_highlight_needs_no_sap_gui(self):
        spy = sap_spy.SapSpy()
        real = sap_spy.com

        def unavailable():
            raise sap_spy.SapUnavailable("SAP GUI is not running")
        sap_spy.com = unavailable
        try:
            self.assertEqual(spy.highlight(None), {"highlighted": None})
        finally:
            sap_spy.com = real


class RecordingApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.platform = Platform(cls.paths, start_threads=False)
        cls.fw = mini_framework(cls.paths.repo / "fw", fmt="json")
        cls.platform.sap_recordings.frameworks = OneFramework(cls.fw)
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, cls.paths.ui, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, path, method="GET", body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "X-Requested-With": "test"} if data else {"X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_save_list_build(self):
        status, saved = self.call("/api/sap-spy/recordings", "POST", {"name": "Display Order", "steps": STEPS})
        self.assertEqual(status, 200)
        status, listed = self.call("/api/sap-spy/recordings")
        self.assertEqual([r["slug"] for r in listed["recordings"]], [saved["slug"]])
        status, preview = self.call(f"/api/sap-spy/recordings/{saved['slug']}/build", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(preview["mapped"][0]["keyword"], "VA03 Display Sales Order")
        self.assertNotIn("bytes", preview["files"][0])
        status, done = self.call(f"/api/sap-spy/recordings/{saved['slug']}/build", "POST", {"write": True})
        self.assertEqual((status, len(done["written"]), done["dry_run"]["ok"]), (200, 2, True))
        status, _ = self.call("/api/sap-spy/recordings/nothing/build", "POST", {})
        self.assertEqual(status, 404)
        status, bad = self.call("/api/sap-spy/recordings", "POST", {"name": "x", "steps": []})
        self.assertEqual(status, 400)
        status, _ = self.call("/api/sap-spy/highlight", "POST", {"id": None})
        self.assertEqual(status, 200)

    def test_draft_and_build_options_over_the_api(self):
        status, _ = self.call("/api/sap-spy/draft", "PUT", {"steps": STEPS[:2]})
        self.assertEqual(status, 200)
        status, draft = self.call("/api/sap-spy/draft")
        self.assertEqual((status, len(draft["steps"])), (200, 2))
        status, _ = self.call("/api/sap-spy/draft", "PUT", {"steps": "nope"})
        self.assertEqual(status, 400)
        self.call("/api/sap-spy/draft", "PUT", {"steps": []})
        status, saved = self.call("/api/sap-spy/recordings", "POST", {"name": "Options", "steps": STEPS})
        try:                                    # the server is the class's: the other tests do not see this one
            status, preview = self.call(f"/api/sap-spy/recordings/{saved['slug']}/build", "POST",
                                        {"values": {"Sales Document": "1"}, "test_name": "Named"})
            self.assertEqual((status, preview["data"]["row"]["Sales Document"], preview["name"]), (200, "1", "Named"))
            status, bad = self.call(f"/api/sap-spy/recordings/{saved['slug']}/build", "POST", {"folder": "../x"})
            self.assertEqual(status, 400)
        finally:
            self.call(f"/api/sap-spy/recordings/{saved['slug']}/delete", "POST", {})
        real = sap_spy.com                      # SAP GUI may be open on this machine: never read it

        def unavailable():
            raise sap_spy.SapUnavailable("SAP GUI is not running")
        sap_spy.com = unavailable
        try:
            status, tree = self.call("/api/sap-spy/tree")
        finally:
            sap_spy.com = real
        self.assertFalse(tree["available"])
        self.assertTrue(tree["checks"], "why SAP GUI cannot be reached")


if __name__ == "__main__":
    unittest.main()
