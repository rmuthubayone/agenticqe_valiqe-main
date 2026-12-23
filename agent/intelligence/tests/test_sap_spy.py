"""
SAP Automation (object spy) tests: Robot Framework lines, Ids, hit test (fake scripting objects), and the API without SAP GUI.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import unittest
from contextlib import contextmanager

import helpers
from qeip import sap_spy
from qeip.api import Platform, register_routes
from qeip.web import ApiError, Request, Router

WND = "/app/con[0]/ses[0]/wnd[0]"


class Fake:
    """A scripting object: attributes as given, Children as a list."""
    def __init__(self, **attrs):
        self.__dict__.update(attrs)


def box(element_id, left, top, width, height, kids=()):
    return Fake(Id=element_id, Type="GuiSimpleContainer", ScreenLeft=left, ScreenTop=top, Width=width,
                Height=height, Children=list(kids))


class PureTests(unittest.TestCase):
    def test_relative_and_session_id(self):
        self.assertEqual(sap_spy.relative_id(f"{WND}/usr/txtA"), "wnd[0]/usr/txtA")
        self.assertEqual(sap_spy.session_id(f"{WND}/usr/txtA"), "/app/con[0]/ses[0]")
        self.assertIsNone(sap_spy.session_id("/app"))

    def test_rf_arg(self):
        self.assertEqual(sap_spy.rf_arg("Continue   (Enter)"), "Continue${SPACE}${SPACE}${SPACE}(Enter)")
        self.assertEqual(sap_spy.rf_arg(" a "), "${SPACE}a${SPACE}")
        self.assertEqual(sap_spy.rf_arg(""), "${EMPTY}")
        self.assertEqual(sap_spy.rf_arg("tabpT\\01"), "tabpT\\\\01")

    def test_robot_lines_text_field_tooltip_first(self):
        field = Fake(Id=f"{WND}/usr/ctxtVBAK-VBELN", Type="GuiCTextField", Text="", Tooltip="Sales Document")
        loc = {"tip": "Sales Document", "window": "wnd[0]", "input_parent": "wnd[0]/usr", "click": True, "input": True,
               "default": True}
        lines = sap_spy.robot_lines(field, loc)
        self.assertEqual(lines[0], "Input Text By Tooltip    Sales Document    ${value}")
        self.assertEqual(lines[1], "Sap Input Text    wnd[0]/usr/ctxtVBAK-VBELN    ${value}")
        self.assertIn("${value}=    Sap Get Value    Sales Document    tooltip", lines)
        self.assertEqual(lines[-1], "Element Should Be Present    wnd[0]/usr/ctxtVBAK-VBELN")

    def test_robot_lines_id_without_tooltip_locator(self):
        field = Fake(Id=f"{WND}/usr/ctxtVBAK-VBELN", Type="GuiCTextField", Text="", Tooltip="Sales Document")
        lines = sap_spy.robot_lines(field)
        self.assertEqual(lines[0], "Sap Input Text    wnd[0]/usr/ctxtVBAK-VBELN    ${value}")
        self.assertFalse(any("Tooltip" in line for line in lines))

    @staticmethod
    def app_for(*elements):
        win_id = elements[0].Id.split("/usr")[0].split("/tbar")[0]
        usr = Fake(Id=f"{win_id}/usr", Children=[e for e in elements if "/usr/" in e.Id])
        win = Fake(Id=win_id, Children=[usr] + [e for e in elements if "/usr/" not in e.Id])
        ids = {win.Id: win, usr.Id: usr, **{e.Id: e for e in elements}}
        return Fake(FindById=lambda i: ids[i])

    def test_tooltip_locator_first_match_and_popup_parent(self):
        a = Fake(Id=f"{WND}/usr/txtA", Tooltip="Same", Children=[])
        b = Fake(Id=f"{WND}/usr/txtB", Tooltip="Same", Children=[])
        app = self.app_for(a, b)
        index = sap_spy.TooltipIndex(app, WND)
        loc, note = sap_spy.tooltip_locator(a, index)
        self.assertTrue(loc["click"] and loc["default"])
        loc, note = sap_spy.tooltip_locator(b, index)
        self.assertIsNone(loc)
        self.assertIn("finds wnd[0]/usr/txtA first", note)
        loc, note = sap_spy.tooltip_locator(Fake(Id=f"{WND}/usr/txtC", Tooltip="", DefaultTooltip=""), index)
        self.assertIsNone(loc)
        pop = Fake(Id="/app/con[0]/ses[0]/wnd[1]/tbar[0]/btn[0]", Type="GuiButton", Text="", Tooltip="Continue   (Enter)",
                   Children=[])
        loc, _ = sap_spy.tooltip_locator(pop, sap_spy.TooltipIndex(self.app_for(pop), "/app/con[0]/ses[0]/wnd[1]"))
        self.assertFalse(loc["default"])
        self.assertEqual(sap_spy.robot_lines(pop, loc)[0],
                         "Click Element By Tooltip    Continue${SPACE}${SPACE}${SPACE}(Enter)    wnd[1]")

    def test_capture_is_checked_after(self):
        a = Fake(Id=f"{WND}/usr/txtA", Type="GuiTextField", Text="", Tooltip="Same", Children=[])
        b = Fake(Id=f"{WND}/usr/txtB", Type="GuiTextField", Text="", Tooltip="Same", Children=[])
        app = self.app_for(a, b)
        spy = sap_spy.SapSpy()
        unchecked = sap_spy.robot_lines(b, sap_spy.unchecked_locator(b))
        self.assertTrue(unchecked[0].startswith("Input Text By Tooltip"))
        spy._spy["captures"].append({"seq": 1, "id": b.Id, "robot": unchecked, "pending": True, "rseq": 0,
                                     "locator_note": "Basic the tooltip..."})
        spy._spy["captures"].append({"seq": 2, "id": b.Id, "robot": [], "pending": True, "rseq": 0, "locator_note": "",
                                     "snapshot": b, "command": ("SP", "text", "42"), "context": {}})
        spy._check(app, 2)
        recorded = next(c for c in spy._spy["captures"] if c["seq"] == 2)
        self.assertEqual(recorded["robot"], ["Sap Input Text    wnd[0]/usr/txtB    42"])
        spy._check(app, 1)
        state = spy.spy_state(since=2, rsince=0)
        self.assertEqual(len(state["captures"]), 2)
        self.assertNotIn("snapshot", state["captures"][1])
        capture = state["captures"][0]
        self.assertFalse(capture["pending"])
        self.assertEqual(capture["robot"][0], "Sap Input Text    wnd[0]/usr/txtB    ${value}")
        self.assertIn("finds wnd[0]/usr/txtA first", capture["locator_note"])
        self.assertEqual(spy.spy_state(since=2, rsince=state["rseq"])["captures"], [])

    def test_action_lines_recorder(self):
        tip = {"tip": "Sales Document", "window": "wnd[0]", "input_parent": "wnd[0]/usr", "click": True, "input": True,
               "default": True}
        field = Fake(Id=f"{WND}/usr/ctxtVBAK-VBELN", Type="GuiCTextField", Text="", Tooltip="Sales Document")
        self.assertEqual(sap_spy.action_lines(field, ("SP", "text", "2500022683"), tip),
                         ["Input Text By Tooltip    Sales Document    2500022683",
                          "Sap Input Text    wnd[0]/usr/ctxtVBAK-VBELN    2500022683"])
        self.assertIsNone(sap_spy.action_lines(field, ("SP", "caretPosition", 4), tip))
        self.assertIsNone(sap_spy.action_lines(field, ("M", "setFocus"), tip))
        okcd = Fake(Id=f"{WND}/tbar[0]/okcd", Type="GuiOkCodeField", Text="")
        self.assertEqual(sap_spy.action_lines(okcd, ("SP", "text", "VA03")), ["Run Transaction    VA03"])
        pwd = Fake(Id=f"{WND}/usr/pwdRSYST-BCODE", Type="GuiPasswordField", Text="")
        self.assertEqual(sap_spy.action_lines(pwd, ("SP", "text", "secret")),
                         ["Input Password    wnd[0]/usr/pwdRSYST-BCODE    ${password}"])
        popup = Fake(Id="/app/con[0]/ses[0]/wnd[1]", Type="GuiModalWindow", Text="")
        self.assertEqual(sap_spy.action_lines(popup, ("M", "sendVKey", 0)), ["Send Vkey    0    1"])
        main = Fake(Id=WND, Type="GuiMainWindow", Text="")
        self.assertEqual(sap_spy.action_lines(main, ("M", "sendVKey", 0)), ["Send Vkey    0"])
        self.assertIsNone(sap_spy.action_lines(main, ("M", "maximize")))
        button = Fake(Id="/app/con[0]/ses[0]/wnd[1]/tbar[0]/btn[0]", Type="GuiButton", Text="", Tooltip="Continue")
        loc = {"tip": "Continue", "window": "wnd[1]", "input_parent": "wnd[1]", "click": True, "input": True,
               "default": False}
        self.assertEqual(sap_spy.action_lines(button, ("M", "press"), loc),
                         ["Click Element By Tooltip    Continue    wnd[1]", "Sap Click Element    wnd[1]/tbar[0]/btn[0]"])
        check = Fake(Id=f"{WND}/usr/chkX", Type="GuiCheckBox", Text="")
        self.assertEqual(sap_spy.action_lines(check, ("SP", "selected", False)), ["Sap Unselect Checkbox    wnd[0]/usr/chkX"])
        grid = Fake(Id=f"{WND}/usr/cntlGRID/shellcont/shell", Type="GuiShell", SubType="GridView", Text="")
        self.assertEqual(sap_spy.action_lines(grid, ("M", "doubleClickCurrentCell"), None, {"cell": (3, "MATNR")}),
                         ["Double Click Cell    wnd[0]/usr/cntlGRID/shellcont/shell    3    MATNR"])
        self.assertEqual(sap_spy.action_lines(grid, ("M", "selectContextMenuItem", "&XXL"), None, {"menu": "&MB_EXPORT"}),
                         ["Select Context Menu Item    wnd[0]/usr/cntlGRID/shellcont/shell    &MB_EXPORT    &XXL"])
        self.assertTrue(sap_spy.action_lines(grid, ("M", "unknownThing", 1))[0].startswith("# no SapGuiLibrary keyword"))

    def test_read_steps(self):
        shown = Fake(Id=f"{WND}/usr/txtKUAGV-TXTPA", Type="GuiTextField", Text="Company X", Tooltip="Name",
                     Changeable=False)
        self.assertTrue(sap_spy.read_only(shown))
        self.assertFalse(sap_spy.read_only(Fake(Type="GuiTextField", Changeable=True)))
        self.assertTrue(sap_spy.read_only(Fake(Type="GuiLabel")))
        loc = {"tip": "Name", "window": "wnd[0]", "input_parent": "wnd[0]/usr", "click": True, "input": True,
               "default": True}
        self.assertEqual(sap_spy.action_lines(shown, sap_spy.READ, loc),
                         ["${name}=    Sap Get Value    Name    tooltip",
                          "${name}=    Sap Get Value    wnd[0]/usr/txtKUAGV-TXTPA",
                          "Element Value Should Be    wnd[0]/usr/txtKUAGV-TXTPA    Company X"])
        bar = Fake(Id=f"{WND}/sbar", Type="GuiStatusbar", Text="Saved", Name="sbar")
        self.assertEqual(sap_spy.action_lines(bar, sap_spy.READ)[0], "${message}=    Get Statusbar Message")
        box_ = Fake(Id=f"{WND}/usr/chkX", Type="GuiCheckBox", Text="", Name="chkX", Selected=True)
        self.assertEqual(sap_spy.action_lines(box_, sap_spy.READ)[-1], "Element Value Should Be    wnd[0]/usr/chkX    checked")

    def test_recorder_label_focus_and_reads(self):
        spy = sap_spy.SapSpy()
        spy._spy["on"] = True
        app = Fake()
        label_ = Fake(Id=f"{WND}/usr/lblX", Type="GuiLabel", Text="Order", Name="lblX", Tooltip="")
        window = Fake(Id=WND, Type="GuiMainWindow", Text="", Name="wnd[0]", Tooltip="")
        spy._on_change(app, label_, [("M", "setFocus"), ("SP", "caretPosition", 3)])
        self.assertEqual(spy._spy["captures"], [])
        spy._on_change(app, window, [("M", "sendVKey", 2)])
        self.assertEqual([c["robot"] for c in spy._spy["captures"]], [["Sap Click Element    wnd[0]/usr/lblX"]])
        field = Fake(Id=f"{WND}/usr/txtY", Type="GuiTextField", Text="42", Name="txtY", Tooltip="", Changeable=False)
        spy._on_read(app, field)
        spy._on_read(app, field)                  # double click: one step
        self.assertEqual(len(spy._spy["captures"]), 2)
        self.assertEqual(spy._spy["captures"][1]["robot"][0], "${txty}=    Sap Get Value    wnd[0]/usr/txtY")

    def test_check_lines_kind_first(self):
        field = Fake(Id=f"{WND}/usr/txtNETWR", Type="GuiTextField", Text="195,95", Tooltip="", Name="VBAK-NETWR")
        value = sap_spy.action_lines(field, ("CHECK", "value"))
        self.assertEqual(value[0], "Element Value Should Be    wnd[0]/usr/txtNETWR    195,95")
        self.assertIn("Element Should Be Present    wnd[0]/usr/txtNETWR", value)
        self.assertEqual(sap_spy.action_lines(field, ("CHECK", "contains"))[0],
                         "Element Value Should Contain    wnd[0]/usr/txtNETWR    195,95")
        self.assertEqual(sap_spy.action_lines(field, ("CHECK", "present"))[0], "Element Should Be Present    wnd[0]/usr/txtNETWR")
        self.assertEqual(sap_spy.action_lines(field, ("CHECK", "read"))[0], "${vbak_netwr}=    Sap Get Value    wnd[0]/usr/txtNETWR")

    def test_validate_only_while_recording(self):
        spy = sap_spy.SapSpy()
        self.assertIsNone(spy.validate("value")["validate"])          # not recording
        spy._spy.update(on=True, mode="record")
        self.assertEqual(spy.validate("contains")["validate"], "contains")
        self.assertIsNone(spy.validate(None)["validate"])
        self.assertIsNone(spy.validate("bogus")["validate"])
        app = Fake()
        field = Fake(Id=f"{WND}/usr/txtA", Type="GuiTextField", Text="7", Name="txtA", Tooltip="", Changeable=True)
        spy._on_read(app, field, ("CHECK", "value"))
        step = spy._spy["captures"][-1]
        self.assertTrue(step["check"])
        self.assertEqual(step["robot"][0], "Element Value Should Be    wnd[0]/usr/txtA    7")
        self.assertEqual(spy._flash, field.Id)

    def test_event_sink_never_waits(self):
        """SAP GUI waits for its Change event: the sink must return while another thread holds the lock, and on the
        thread that holds it (an event let in during a COM call made under it)."""
        import threading
        spy = sap_spy.SapSpy()
        spy._spy.update(on=True, mode="record")
        button = Fake(Id=f"{WND}/tbar[0]/btn[3]", Type="GuiButton", Text="", Name="btn[3]", Tooltip="")
        held, release = threading.Event(), threading.Event()

        def hold():
            with spy._lock:
                held.set()
                release.wait(5)
        other = threading.Thread(target=hold)
        other.start()
        held.wait(5)
        done = threading.Event()
        threading.Thread(target=lambda: (spy._note_change(button, [("M", "press")]), done.set())).start()
        self.assertTrue(done.wait(2), "the event sink waited for the lock")
        release.set()
        other.join(5)
        with spy._lock:                           # same thread: re-entrant
            spy._note_change(button, [("M", "press")])
        self.assertEqual(len(spy._changes), 2)
        spy._on_change(Fake(), *spy._changes.pop(0))
        self.assertEqual(spy._spy["captures"][-1]["robot"], ["Sap Click Element    wnd[0]/tbar[0]/btn[3]"])

    def test_element_read_after_a_refused_event(self):
        """During an input-synchronous event SAP GUI refuses calls back: the element is read after the event."""
        class Cell:
            refuse = True
            Type, Text, Name, Tooltip, DefaultTooltip, SubType, Selected = "GuiCTextField", "10016291019", "RV45A-MABNR", "", "", "", ""

            @property
            def Id(self):
                if Cell.refuse:
                    raise RuntimeError("RPC_E_CANTCALLOUT_ININPUTSYNCCALL")
                return f"{WND}/usr/tblT/ctxtRV45A-MABNR[1,0]"
        spy = sap_spy.SapSpy()
        spy._spy.update(on=True, mode="record")
        cell = Cell()
        spy._note_change(cell, [("SP", "text", "10016291019")])
        self.assertIs(spy._changes[0][0], cell)            # kept, not a snapshot without an Id
        Cell.refuse = False
        spy._on_change(Fake(), *spy._changes.pop(0))
        self.assertEqual(spy._spy["captures"][-1]["robot"][0],
                         "Sap Input Text    wnd[0]/usr/tblT/ctxtRV45A-MABNR[1,0]    10016291019")
        self.assertTrue(spy.events()["events"][-1]["outcome"].startswith("step 1"))

    def test_index_stale_after_a_tab_switch(self):
        """A tab switch changes none of screen_key: the index must not stay current, and must not answer for an
        element it does not hold."""
        selected = {"tab": f"{WND}/usr/tabsT/tabp1"}
        strip = Fake(Id=f"{WND}/usr/tabsT", Children=[], SelectedTab=None)
        type(strip).SelectedTab = property(lambda self: Fake(Id=selected["tab"]))
        usr = Fake(Id=f"{WND}/usr", Children=[strip])
        win = Fake(Id=WND, Children=[usr], Text="Item Data")
        ses = Fake(Id="/app/con[0]/ses[0]", Info=Fake(Program="SAPMV45A", ScreenNumber=4003))
        ids = {WND: win, f"{WND}/usr": usr, strip.Id: strip, ses.Id: ses}
        app = Fake(FindById=lambda i: ids[i])
        index = sap_spy.TooltipIndex(app, WND)
        self.assertTrue(index.current(app))
        selected["tab"] = f"{WND}/usr/tabsT/tabp3"
        self.assertFalse(index.current(app))
        spy = sap_spy.SapSpy()
        selected["tab"] = f"{WND}/usr/tabsT/tabp1"
        spy._indexes[WND] = index
        self.assertIsNone(spy._ready_index(app, f"{WND}/usr/tabsT/tabp3/sub/ctxtVBAP-WERKS"))   # not in it

    def test_robot_lines_take_the_current_value(self):
        field = Fake(Id=f"{WND}/usr/ctxtVBAK-VBELN", Type="GuiCTextField", Text="2500022683", Tooltip="")
        self.assertEqual(sap_spy.robot_lines(field)[0], "Sap Input Text    wnd[0]/usr/ctxtVBAK-VBELN    2500022683")
        unchecked = Fake(Id=f"{WND}/usr/chkX", Type="GuiCheckBox", Selected=False)
        self.assertEqual(sap_spy.robot_lines(unchecked)[0], "Sap Unselect Checkbox    wnd[0]/usr/chkX")

    def test_robot_lines_end_with_presence(self):
        field = Fake(Id=f"{WND}/usr/ctxtVBAK-VBELN", Type="GuiCTextField", Text="", Tooltip="")
        lines = sap_spy.robot_lines(field)
        self.assertEqual(lines[-1], "Element Should Be Present    wnd[0]/usr/ctxtVBAK-VBELN")

    def test_robot_lines_escape_backslash_in_id(self):
        tab = Fake(Id=f"{WND}/usr/tabsT/tabpT\\01", Type="GuiTab", Text="Sales")
        self.assertIn("Sap Click Element    wnd[0]/usr/tabsT/tabpT\\\\01", sap_spy.robot_lines(tab))

    def test_tab_click_tab_by_name_first(self):
        tab = Fake(Id=f"{WND}/usr/tabsT/tabpT\\01", Type="GuiTab", Text="Sales", Tooltip="Sales tab")
        loc = {"tip": "Sales tab", "window": "wnd[0]", "input_parent": "wnd[0]/usr", "click": True, "input": True,
               "default": True}
        self.assertEqual(sap_spy.robot_lines(tab, loc)[:3], ["Click Tab By Name    Sales",
                                                             "Click Element By Tooltip    Sales tab",
                                                             "Sap Click Element    wnd[0]/usr/tabsT/tabpT\\\\01"])
        self.assertEqual(sap_spy.action_lines(tab, ("M", "select"), None)[0], "Click Tab By Name    Sales")
        # the second tabstrip of the screen, and a tabstrip in a popup
        first = Fake(Id=f"{WND}/usr/tabsA", Children=[Fake(Id=f"{WND}/usr/tabsA/tabpA1", Children=[])])
        second_tab = Fake(Id=f"{WND}/usr/sub/tabsB/tabpB1", Type="GuiTab", Text="Items", Tooltip="", Children=[])
        sub = Fake(Id=f"{WND}/usr/sub", Children=[Fake(Id=f"{WND}/usr/sub/tabsB", Children=[second_tab])])
        usr = Fake(Id=f"{WND}/usr", Children=[first, sub])
        app = Fake(FindById=lambda i: {WND: Fake(Id=WND, Children=[usr])}[i])
        index = sap_spy.TooltipIndex(app, WND)
        self.assertEqual(sap_spy.tab_strip_args(second_tab, index), ["2"])
        self.assertEqual(sap_spy.robot_lines(second_tab, None, sap_spy.tab_strip_args(second_tab, index))[0],
                         "Click Tab By Name    Items    2")
        popup_tab = Fake(Id="/app/con[0]/ses[0]/wnd[1]/usr/tabsP/tabpP1", Type="GuiTab", Text="Data", Tooltip="")
        self.assertEqual(sap_spy.tab_strip_args(popup_tab), ["1", "wnd[1]/usr"])

    def test_hit_test_deepest_then_smallest(self):
        small = box(f"{WND}/usr/sub/txtSmall", 20, 20, 10, 10)
        big = box(f"{WND}/usr/sub/txtBig", 15, 15, 40, 40)
        sub = box(f"{WND}/usr/sub", 10, 10, 100, 100, [big, small])
        usr = box(f"{WND}/usr", 0, 0, 200, 200, [sub])
        win = box(WND, 0, 0, 300, 300, [usr])
        self.assertIs(sap_spy.hit_test(win, 25, 25), small)
        self.assertIs(sap_spy.hit_test(win, 50, 50), big)
        self.assertIs(sap_spy.hit_test(win, 150, 150), usr)
        self.assertIs(sap_spy.hit_test(win, 250, 250), win)

    def test_hit_test_enters_the_tab_below_its_header(self):
        field = box(f"{WND}/usr/tabsT/tabpT1/sub/txtIn", 20, 60, 50, 10)
        content = box(f"{WND}/usr/tabsT/tabpT1/sub", 10, 50, 180, 100, [field])
        tab = box(f"{WND}/usr/tabsT/tabpT1", 10, 30, 40, 15, [content])
        tab.Type = "GuiTab"
        strip = box(f"{WND}/usr/tabsT", 5, 25, 190, 130, [tab])
        win = box(WND, 0, 0, 300, 300, [strip])
        self.assertIs(sap_spy.hit_test(win, 25, 62), field)
        self.assertIs(sap_spy.hit_test(win, 20, 35), tab)
        self.assertIs(sap_spy.hit_test(win, 150, 140), content)


class ApiWithoutSapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        cls.platform = Platform(paths, start_threads=False)
        cls.router = Router()
        register_routes(cls.router, cls.platform)
        cls._com = sap_spy.com

        @contextmanager
        def no_sap():
            raise sap_spy.SapUnavailable(sap_spy.NOT_RUNNING)
            yield
        sap_spy.com = no_sap

    @classmethod
    def tearDownClass(cls):
        sap_spy.com = cls._com
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def call(self, method, path, query=None, body=b""):
        handler, params = self.router.match(method, path)
        return handler(Request(method, path, query or {}, body), **params)

    def test_tree_says_sap_is_not_running(self):
        d = self.call("GET", "/api/sap-spy/tree")
        self.assertFalse(d["available"])
        self.assertIn("Enable scripting", d["message"])

    def test_element_is_503(self):
        with self.assertRaises(ApiError) as ctx:
            self.call("GET", "/api/sap-spy/element", {"id": [f"{WND}/usr"]})
        self.assertEqual(ctx.exception.status, 503)

    def test_spy_state(self):
        d = self.call("GET", "/api/sap-spy/spy")
        self.assertFalse(d["on"])
        self.assertEqual(d["captures"], [])


if __name__ == "__main__":
    unittest.main()
