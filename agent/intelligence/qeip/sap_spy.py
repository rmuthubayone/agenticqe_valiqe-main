"""
SAP Automation's object spy (4.3.10): the object tree of the SAP GUI sessions open on this machine, every property of an
element, the SapGuiLibrary keywords that act on it; a spy that picks the element under the mouse (a click on SAP
GUI, kept from SAP GUI, or a tap of Ctrl), and a recorder that turns what the user does in SAP GUI into keyword
steps (SAP GUI's own recording events: GuiSession.Record and its Change event), both until stopped.

SAP GUI scripting is COM: every call initialises COM on its own thread (the server answers each request on a
new thread) and finds objects again by Id, so no COM object crosses threads. The spy is a thread that reads
the cursor position; the browser polls its state. Needs SAP GUI scripting enabled (SAP Logon options,
Accessibility & Scripting > Scripting > Enable scripting) and pywin32; neither is needed to import this module.

Usage:
    spy = SapSpy()
    spy.tree()                     # connections, sessions, windows
    spy.element("/app/con[0]/ses[0]/wnd[0]/usr/txtX")
    spy.spy(True, mode="spy"); spy.spy(True, mode="record"); spy.spy_state()
"""

import collections
import os
import queue
import re
import threading
import time
from contextlib import contextmanager

NOT_RUNNING = ("SAP GUI is not running on this machine, or scripting is disabled (SAP Logon options, "
               "Accessibility & Scripting > Scripting > Enable scripting).")
TABLE_ROWS = 50
TREE_NODES = 300
SPY_INTERVAL = 0.25
SPY_ORPHAN = 30             # the spy stops by itself when no page has asked for its state for 30 s (tab closed)
INDEX_AGE = 60              # a window's tooltip index is walked again after 60 s, or sooner when its screen changed
# Listed first among the properties; the others follow alphabetically
KEY_PROPERTIES = ["Id", "Type", "SubType", "Name", "Text", "Tooltip", "DefaultTooltip", "IconName", "Key",
                  "Selected", "Changeable", "Modified", "MaxLength", "Numerical", "Required", "RowCount",
                  "VisibleRowCount", "ColumnCount", "CurrentCellRow", "CurrentCellColumn", "ScreenLeft",
                  "ScreenTop", "Left", "Top", "Width", "Height", "ContainerType", "TypeAsNumber"]
WINDOW_RE = re.compile(r"(/app/con\[\d+\]/ses\[\d+\]/wnd\[\d+\])")
SESSION_RE = re.compile(r"(/app/con\[\d+\]/ses\[\d+\])")


class SapUnavailable(Exception):
    pass


NOT_WINDOWS = ("SAP Automation drives the SAP GUI on a Windows desktop and is not available on this host "
               "(it runs only where the platform runs on Windows).")


def supported():
    """Whether this host can run SAP Automation: only Windows has the SAP GUI scripting it drives (DEP-05)."""
    return os.name == "nt"


def _saplogon_running():
    """Whether SAP Logon (saplogon.exe) runs on this machine; None when it cannot be told."""
    import subprocess
    if os.name != "nt":
        return None                       # SAP Logon is a Windows program: nothing to tell elsewhere
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq saplogon.exe", "/NH"], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return "saplogon.exe" in out.lower()


def diagnose(running=_saplogon_running):
    """
    Why SAP GUI scripting cannot be reached, checked in order:
    [{check, ok, detail}]; the first failing check ends the list. pywin32 in
    the platform's Python, SAP Logon running, its scripting object, scripting
    on this PC (SAP Logon options), a connection open, scripting allowed by
    each system (its server's sapgui/user_scripting: GuiConnection.DisabledByServer).
    """

    out = []

    def add(check, ok, detail=""):
        out.append({"check": check, "ok": ok, "detail": detail})
        return ok

    try:
        import pythoncom
        import win32com.client
    except ImportError:
        add("pywin32 in the platform's Python", False, "Install it in the platform's Python (pip install pywin32).")
        return out
    add("pywin32 in the platform's Python", True)
    is_running = running()
    if not add("SAP Logon is running", is_running is not False,
               "Start SAP Logon and log on to a system." if is_running is False else ""):
        return out
    pythoncom.CoInitialize()
    try:
        try:
            sapgui = win32com.client.GetObject("SAPGUI")
        except Exception:
            add("SAP Logon offers its scripting object", False,
                "SAP Logon runs but does not answer: close and start it again (as the same Windows user as the platform).")
            return out
        add("SAP Logon offers its scripting object", True)
        try:
            engine = sapgui.GetScriptingEngine
        except Exception:
            add("Scripting is enabled on this PC", False,
                "SAP Logon › Options › Accessibility & Scripting › Scripting: tick Enable scripting "
                "(untick the notifications when a script attaches), then start SAP Logon again.")
            return out
        add("Scripting is enabled on this PC", True)
        connections = children(engine)
        if not add("A connection is open", bool(connections), "Log on to a system in SAP Logon." if not connections else ""):
            return out
        for con in connections:
            name = prop(con, "Description") or prop(con, "Id")
            disabled = prop(con, "DisabledByServer", False)
            add(f"Scripting is allowed by {name}", not disabled,
                "The system turns scripting off: its parameter sapgui/user_scripting must be TRUE "
                "(transaction RZ11, by the SAP basis team); log on again afterwards." if disabled else "")
        return out
    finally:
        pythoncom.CoUninitialize()


# ============================================================
# COM access
# ============================================================

@contextmanager
def com():
    """COM on this thread, and SAP GUI's scripting engine."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        raise SapUnavailable("pywin32 is not installed in the platform's Python.") from None
    pythoncom.CoInitialize()
    try:
        try:
            engine = win32com.client.GetObject("SAPGUI").GetScriptingEngine
        except Exception:
            raise SapUnavailable(NOT_RUNNING) from None
        yield engine
    finally:
        pythoncom.CoUninitialize()


def prop(obj, name, default=""):
    try:
        return getattr(obj, name)
    except Exception:
        return default


def children(obj):
    try:
        kids = obj.Children
    except Exception:
        return []
    return list(kids) if kids is not None else []


def call(obj, method, *args):
    try:
        return getattr(obj, method)(*args)
    except Exception:
        return ""


def relative_id(element_id):
    """'/app/con[0]/ses[0]/wnd[0]/usr/txtX' -> 'wnd[0]/usr/txtX', the form SapGuiLibrary's keywords take."""
    found = re.search(r"/ses\[\d+\]/(.+)", element_id or "")
    return found.group(1) if found else element_id


def session_id(element_id):
    found = SESSION_RE.match(element_id or "")
    return found.group(1) if found else None


def property_names(obj):
    """Every readable property of a scripting object, from its COM type information."""
    import pythoncom
    names, seen = set(), set()

    def collect(info):
        attr = info.GetTypeAttr()
        if str(attr.iid) in seen:
            return
        seen.add(str(attr.iid))
        for i in range(attr.cVars):
            names.add(info.GetNames(info.GetVarDesc(i).memid)[0])
        for i in range(attr.cFuncs):
            desc = info.GetFuncDesc(i)
            if desc.invkind == pythoncom.INVOKE_PROPERTYGET and not desc.args:
                names.add(info.GetNames(desc.memid)[0])
        for i in range(attr.cImplTypes):
            try:
                collect(info.GetRefTypeInfo(info.GetRefTypeOfImplType(i)))
            except Exception:
                pass

    try:
        collect(obj._oleobj_.GetTypeInfo())
    except Exception:
        names = set(KEY_PROPERTIES)
    first = len(KEY_PROPERTIES)
    return sorted(names, key=lambda n: (KEY_PROPERTIES.index(n) if n in KEY_PROPERTIES else first, n.casefold()))


def describe(value):
    """A property value as text: COM objects by their Id, collections by their size."""
    if hasattr(value, "_oleobj_"):
        for name in ("Id", "Type"):
            text = prop(value, name, None)
            if text:
                return f"<{text}>"
        count = prop(value, "Count", None)
        return f"<collection: {count} items>" if count is not None else "<object>"
    return "" if value is None else str(value)


def label(obj):
    kind = prop(obj, "Type")
    if kind == "GuiConnection":
        return f"Connection {prop(obj, 'Description')}"
    if kind == "GuiSession":
        info = prop(obj, "Info", None)
        if info is None:
            return "Session"
        return (f"Session {prop(info, 'SessionNumber')}: {prop(info, 'SystemName')}/{prop(info, 'Client')} "
                f"{prop(info, 'User')} {prop(info, 'Transaction')}")
    text = str(prop(obj, "Text")).strip().replace("\n", " ")
    return f"{prop(obj, 'Name')}" + (f' "{text[:60]}"' if text else "")


def node(obj):
    kind = prop(obj, "Type")
    return {"id": prop(obj, "Id"), "type": kind, "label": label(obj),
            "children": bool(prop(obj, "ContainerType", False)) or kind in ("GuiConnection", "GuiSession")}


# ============================================================
# Hit test: the element under a screen point
# ============================================================

def contains(obj, x, y):
    try:
        left, top = obj.ScreenLeft, obj.ScreenTop
        return left <= x < left + obj.Width and top <= y < top + obj.Height
    except Exception:
        return False


def hit_test(obj, x, y):
    """The deepest element under (x, y) below obj; of equally deep ones, the smallest. A tab (GuiTab) is entered
    even when the point is not on it: SAP gives a tab the size of its header, its contents lie below it."""
    def walk(o, depth):
        best = (depth, -(prop(o, "Width", 0) * prop(o, "Height", 0)), o)
        for child in children(o):
            inside = contains(child, x, y)
            if inside or prop(child, "Type") == "GuiTab":
                found = walk(child, depth + 1)
                if (inside or found[2] is not child) and found[:2] > best[:2]:
                    best = found
        return best
    return walk(obj, 0)[2]


# ============================================================
# Robot Framework lines and data previews
# ============================================================

def rf_arg(text):
    """A Robot Framework argument: backslashes doubled, runs of spaces and edge spaces as ${SPACE}, empty as
    ${EMPTY}."""
    text = re.sub(r" {2,}", lambda m: "${SPACE}" * len(m.group(0)), str(text).replace("\\", "\\\\"))
    text = re.sub(r"^ | $", "${SPACE}", text)
    return text or "${EMPTY}"


def screen_key(app, window_id):
    """What changes when a window shows another screen: its title, program, screen number, and its user area's
    children (subscreens)."""
    try:
        win = app.FindById(window_id)
        info = app.FindById(session_id(window_id)).Info
        try:
            usr = tuple(prop(c, "Id") for c in children(app.FindById(f"{window_id}/usr")))
        except Exception:
            usr = ()
        return (prop(win, "Text"), prop(info, "Program"), prop(info, "ScreenNumber"), usr)
    except Exception:
        return None


def selected_tab(app, strip_id):
    try:
        return prop(prop(app.FindById(strip_id), "SelectedTab", None), "Id", None)
    except Exception:
        return None


class TooltipIndex:
    """A window's elements in the order SapGuiLibrary's tooltip search visits them (depth first, find_object(locator,
    "tooltip")), with their Tooltip and DefaultTooltip: one walk per screen, then any number of tooltip checks without
    a call to SAP GUI."""

    def __init__(self, app, window_id):
        self.window_id, self.key, self.at = window_id, screen_key(app, window_id), time.time()
        self.entries = []

        def walk(obj):
            for child in children(obj):
                tips = tuple(v.casefold() for v in (prop(child, "Tooltip", None), prop(child, "DefaultTooltip", None))
                             if isinstance(v, str) and v)
                self.entries.append((prop(child, "Id"), tips))
                walk(child)
        walk(app.FindById(window_id))
        self.ids = {e[0] for e in self.entries}
        # a tab switch changes none of screen_key: the selected tab of every tabstrip is part of the screen too
        self.tabs = {eid: selected_tab(app, eid) for eid, _ in self.entries if eid.rsplit("/", 1)[-1].startswith("tabs")}

    def current(self, app):
        """Whether SAP GUI still shows the screen this index was walked on (same screen_key, same selected tabs)."""
        return (time.time() - self.at <= INDEX_AGE and self.key == screen_key(app, self.window_id)
                and all(selected_tab(app, strip) == tab for strip, tab in self.tabs.items()))

    def first(self, parent_id, tip):
        """The Id the library's tooltip search under parent_id finds for tip."""
        want, prefix = tip.casefold(), parent_id + "/"
        return next((eid for eid, tips in self.entries if want in tips and eid.startswith(prefix)), None)


def tooltip_base(obj):
    """{tip, window, input_parent} of an element with a tooltip (Tooltip, else DefaultTooltip); None without one."""
    tip = prop(obj, "Tooltip") or prop(obj, "DefaultTooltip")
    if not str(tip).strip():
        return None
    rid = relative_id(prop(obj, "Id"))
    window = rid.split("/")[0]
    return {"tip": str(tip), "window": window,
            "input_parent": f"{window}/usr" if rid.startswith(f"{window}/usr/") else window}


def unchecked_locator(obj):
    """The tooltip locator before tooltip_locator has checked it: assumes the tooltip keywords find the element."""
    base = tooltip_base(obj)
    return {**base, "click": True, "input": True, "default": base["window"] == "wnd[0]"} if base else None


def tooltip_locator(obj, index):
    """Whether SapGuiLibrary's tooltip keywords find obj: they take the first element, depth first, whose Tooltip or
    DefaultTooltip equals the text (find_object(locator, "tooltip")), under wnd[0] by default. index: the
    TooltipIndex of obj's window.

    Returns ({tip, window, input_parent, click, input, default}, note): click / input: Click Element By Tooltip /
    Input Text By Tooltip find it (with a parent argument outside wnd[0] / wnd[0]/usr); default: the keywords
    without a parent argument (Sap Get Value, Sap Select Checkbox, Input Combobox By Key with "tooltip") find it.
    None and the reason when no tooltip keyword finds it: the element is then located by its Id."""
    base = tooltip_base(obj)
    if base is None:
        return None, "No tooltip: located by Id."
    element_id = prop(obj, "Id")
    if element_id not in index.ids:
        return None, (f'Tooltip "{base["tip"].strip()}" is not found by the tooltip keywords (SAP GUI leaves the '
                      f'element out of its parent\'s children): located by Id.')
    ses, tip = session_id(element_id), base["tip"]
    click_first = index.first(f"{ses}/{base['window']}", tip)
    input_first = (index.first(f"{ses}/{base['input_parent']}", tip) if base["input_parent"] != base["window"]
                   else click_first)
    loc = {**base, "click": click_first == element_id, "input": input_first == element_id,
           "default": base["window"] == "wnd[0]" and click_first == element_id}
    if loc["click"] or loc["input"]:
        return loc, f'Located by tooltip "{tip.strip()}".'
    other = relative_id(click_first or input_first or "")
    return None, (f'Tooltip "{tip.strip()}" finds {other} first: located by Id.' if other
                  else f'Tooltip "{tip.strip()}" is not found by the tooltip keywords: located by Id.')


def tab_strip_args(el, index=None):
    """The arguments Click Tab By Name needs after the tab's name to reach el's tabstrip: it takes the instance-th
    GuiTabStrip under parent_id (wnd[0]/usr by default), counted depth first without entering a tabstrip
    (find_object_by_type). index: the window's TooltipIndex, for the count (without it, the first strip)."""
    rel = relative_id(el.Id)
    parent = f"{rel.split('/')[0]}/usr"
    instance = 1
    if index is not None:
        prefix = f"{session_id(el.Id)}/{parent}/"
        strips = []
        for eid, _ in index.entries:
            if (eid.startswith(prefix) and eid.rsplit("/", 1)[-1].startswith("tabs")
                    and not any(eid.startswith(f"{strip}/") for strip in strips)):
                strips.append(eid)
        strip = el.Id.rsplit("/", 1)[0]
        instance = strips.index(strip) + 1 if strip in strips else 1
    if parent == "wnd[0]/usr":
        return [str(instance)] if instance != 1 else []
    return [str(instance), parent]


def robot_lines(obj, loc=None, tab=None):
    """SapGuiLibrary keyword calls (SAP-Framework/Libraries/SapGuiLibrary.py) for the element, its primary locator
    first: the tooltip when loc (tooltip_locator) says the tooltip keywords find it, else the Id. A tab: Click Tab
    By Name first, tab the arguments that reach its tabstrip (tab_strip_args)."""
    kind, sub = prop(obj, "Type"), prop(obj, "SubType")
    rid = rf_arg(relative_id(prop(obj, "Id")))          # Ids can hold a backslash: tabpT\01
    text = str(prop(obj, "Text")).strip()
    loc = loc or {}
    tip = rf_arg(loc.get("tip", ""))
    click_parent = [loc["window"]] if loc and loc["window"] != "wnd[0]" else []
    input_parent = [loc["input_parent"]] if loc and loc["input_parent"] != "wnd[0]/usr" else []
    lines = []
    add = lambda *cells: lines.append("    ".join(cells))     # noqa: E731
    if kind in ("GuiTextField", "GuiCTextField"):
        value = rf_arg(text) if text else "${value}"
        if loc.get("input"):
            add("Input Text By Tooltip", tip, value, *input_parent)
        add("Sap Input Text", rid, value)
        if loc.get("default"):
            add("${value}=", "Sap Get Value", tip, "tooltip")
        add("${value}=", "Sap Get Value", rid)
        add("Element Value Should Be", rid, rf_arg(text))
    elif kind == "GuiPasswordField":
        add("Input Password", rid, "${password}")
    elif kind in ("GuiButton", "GuiMenu", "GuiTab"):
        if kind == "GuiTab" and text:
            add("Click Tab By Name", rf_arg(text), *(tab or []))
        if loc.get("click"):
            add("Click Element By Tooltip", tip, *click_parent)
        add("Sap Click Element", rid)
    elif kind == "GuiCheckBox":
        by_tip = [("Sap Select Checkbox", tip, "tooltip")] if loc.get("default") else []
        select, unselect = by_tip + [("Sap Select Checkbox", rid)], [("Sap Unselect Checkbox", rid)]
        for cells in (select + unselect if prop(obj, "Selected", True) else unselect + select):
            add(*cells)
        if loc.get("default"):
            add("${state}=", "Sap Get Value", tip, "tooltip")
        add("${state}=", "Sap Get Value", rid)
    elif kind == "GuiRadioButton":
        add("Sap Select Radio Button", rid)
        add("${state}=", "Sap Get Value", rid)
    elif kind == "GuiComboBox":
        key = rf_arg(str(prop(obj, "Key")).strip())
        if loc.get("default"):
            add("Input Combobox By Key", tip, key, "tooltip")
        add("Input Combobox By Key", rid, key)
        add("${value}=", "Sap Get Value", rid)
    elif kind in ("GuiLabel", "GuiTitlebar", "GuiStatusbar", "GuiStatusPane"):
        if loc.get("default"):
            add("${text}=", "Sap Get Value", tip, "tooltip")
        add("${text}=", "Sap Get Value", rid)
        add("Element Value Should Be", rid, rf_arg(text))
    elif kind == "GuiTableControl":
        add("${rows}=", "Get Row Count", rid)
        add("${cell}=", "Get Cell Value", rid, "0", "0")
        add("Set Cell Value", rid, "0", "0", "${value}")
        add("Select Table Row", rid, "0")
    elif kind == "GuiShell" and sub == "GridView":
        columns = [str(c) for c in (prop(obj, "ColumnOrder", None) or [])]
        add("${rows}=", "Get Row Count", rid, "GuiShell")
        add("${cell}=", "Get Cell Value", rid, "0", columns[0] if columns else "${column}")
        add("Click Toolbar Button", rid, "${button_id}")
    elif kind == "GuiShell" and sub == "Tree":
        add("Select Node", rid, "${node_key}")
        add("Double Click Node", rid, "${node_text}")
    add("Element Should Be Present", rid)
    return lines


class Snapshot:
    """An element's properties read when its action was recorded: the screen may be gone when its step is built
    again after the tooltip check."""
    NAMES = ("Id", "Type", "SubType", "Name", "Text", "Tooltip", "DefaultTooltip", "Selected")

    def __init__(self, obj):
        for name in self.NAMES:
            setattr(self, name, prop(obj, name))


# Recorded property changes that are not steps of their own (cursor, scroll offsets, the grid's current cell)
QUIET = {"caretPosition", "firstVisibleRow", "firstVisibleColumn", "currentCellRow", "currentCellColumn", "topNode",
         "horizontalScrollbar.position", "selectedColumn", "columnOrder"}
TEXT_FIELDS = ("GuiTextField", "GuiCTextField", "GuiOkCodeField")
# Elements that only show a value; inputs count too when SAP GUI shows them not changeable
READ_ONLY_KINDS = ("GuiLabel", "GuiStatusbar", "GuiStatusPane", "GuiTitlebar")
INPUT_KINDS = TEXT_FIELDS + ("GuiComboBox", "GuiCheckBox", "GuiRadioButton")
READ = ("READ", "value")          # the recorder's command for "the user read this element's value"
CHECKS = ("value", "contains", "present", "read")      # what a validation checks (the recorder's ("CHECK", kind))


def field_info(el, command):
    """What a recorded step's element is, for the test it becomes (sap_recordings.py: the data column's name and
    value): tooltip, name, the text it shows and the value the step typed or chose. A password field keeps
    neither its text nor the typed value."""
    secret = prop(el, "Type") == "GuiPasswordField"
    value = None
    if not secret and command and command[0] == "SP" and command[1] in ("text", "key") and len(command) > 2:
        value = str(command[2])
    return {"tooltip": str(prop(el, "Tooltip") or prop(el, "DefaultTooltip") or "").strip(),
            "name": str(prop(el, "Name") or ""), "text": "" if secret else str(prop(el, "Text") or "").strip()[:200],
            "value": value, "secret": secret}


def read_only(obj):
    kind = prop(obj, "Type")
    return kind in READ_ONLY_KINDS or (kind in INPUT_KINDS and prop(obj, "Changeable", True) is False)


def var_name(el):
    """A Robot Framework variable name for an element's value: from its tooltip, else its name (kuagv_kunnr)."""
    base = str(prop(el, "Tooltip") or prop(el, "DefaultTooltip") or prop(el, "Name") or "value")
    return re.sub(r"[^0-9a-zA-Z]+", "_", base).strip("_").lower()[:30] or "value"


def read_lines(el, loc=None):
    """Statements that read an element's value (the recorder's READ), the primary first: the tooltip when loc says
    the tooltip keywords find it, else the Id; then the check of the value it shows now."""
    kind, rel = el.Type, relative_id(el.Id)
    rid, loc, j = rf_arg(rel), loc or {}, "    ".join
    var = "${" + var_name(el) + "}="
    shown = str(prop(el, "Text")).strip()
    if kind in ("GuiCheckBox", "GuiRadioButton"):
        shown = "checked" if prop(el, "Selected", False) else "unchecked"
    check = j(["Element Value Should Be", rid, rf_arg(shown)])
    if kind == "GuiStatusbar":
        return [j(["${message}=", "Get Statusbar Message"]), check]
    if kind == "GuiTitlebar":
        window = rel.split("/")[0]
        return [j(["${title}=", "Get Window Title"] + ([window] if window != "wnd[0]" else [])), check]
    lines = [j([var, "Sap Get Value", rf_arg(loc["tip"]), "tooltip"])] if loc.get("default") else []
    return lines + [j([var, "Sap Get Value", rid]), check]


def check_lines(el, kind, loc=None):
    """A validation of an element, the statement of the chosen kind first (value: Element Value Should Be the value
    shown now; contains: Element Value Should Contain it; present: Element Should Be Present; read: Sap Get Value into
    a variable), the other kinds after it."""
    rid, j = rf_arg(relative_id(el.Id)), "    ".join
    reads = read_lines(el, loc)
    shown = reads[-1].split("    ", 2)[2]           # the value of read_lines' Element Value Should Be
    by_kind = {"value": [reads[-1]], "contains": [j(["Element Value Should Contain", rid, shown])],
               "present": [j(["Element Should Be Present", rid])], "read": reads[:-1]}
    first = kind if kind in by_kind else "value"
    return by_kind[first] + [line for k in CHECKS if k != first for line in by_kind[k]]


def action_lines(el, command, loc=None, context=None):
    """SapGuiLibrary statements for one recorded command of element el ((op, name, *args): "SP" sets a property,
    "M" calls a method), the primary first (the tooltip when loc says the tooltip keywords find el, else the Id);
    None for a command that is no step (cursor moves, the start-up maximize). context: what the earlier commands
    of the element left (the grid's current cell, a context menu's button)."""
    op, name, args = command[0], command[1], list(command[2:])
    kind, rel = el.Type, relative_id(el.Id)
    if op == "READ":
        return read_lines(el, loc)
    if op == "CHECK":
        return check_lines(el, name, loc)
    rid, loc, context = rf_arg(rel), loc or {}, context or {}
    window = rel.split("/")[0]
    tip = rf_arg(loc.get("tip", ""))
    click_parent = [loc["window"]] if loc and loc["window"] != "wnd[0]" else []
    input_parent = [loc["input_parent"]] if loc and loc["input_parent"] != "wnd[0]/usr" else []
    value = args[0] if args else None
    j = "    ".join
    if op == "SP" and name in QUIET:
        return None
    if op == "SP" and name == "text":
        if rel.endswith("tbar[0]/okcd") or kind == "GuiOkCodeField":
            return [j(["Run Transaction", rf_arg(value)])]
        if kind == "GuiPasswordField":
            return [j(["Input Password", rid, "${password}"])]
        lines = [j(["Input Text By Tooltip", tip, rf_arg(value), *input_parent])] if loc.get("input") else []
        return lines + [j(["Sap Input Text", rid, rf_arg(value)])]
    if op == "SP" and name == "selected":
        if kind == "GuiRadioButton":
            return [j(["Sap Select Radio Button", rid])] if value else None
        if value:
            return ([j(["Sap Select Checkbox", tip, "tooltip"])] if loc.get("default") else []) + [j(["Sap Select Checkbox", rid])]
        return [j(["Sap Unselect Checkbox", rid])]
    if op == "SP" and name == "key":
        lines = [j(["Input Combobox By Key", tip, rf_arg(value), "tooltip"])] if loc.get("default") else []
        return lines + [j(["Input Combobox By Key", rid, rf_arg(value)])]
    if op == "SP" and name == "verticalScrollbar.position":
        return [j(["Scroll", rid, str(value)])]
    if op == "SP" and name == "selectedRows":
        return [j(["Select Table Row", rid, rf_arg(value)])]
    if op == "SP" and name == "selectedNode":
        return [j(["Select Node", rid, rf_arg(str(value).strip())])]
    if op == "M" and name in ("press", "select") and kind in ("GuiButton", "GuiTab", "GuiMenu", "GuiRadioButton", "GuiLabel"):
        if kind == "GuiRadioButton":
            return [j(["Sap Select Radio Button", rid])]
        tab_name = str(el.Text).strip() if kind == "GuiTab" else ""
        lines = [j(["Click Tab By Name", rf_arg(tab_name), *context.get("tab", [])])] if tab_name else []
        if loc.get("click"):
            lines.append(j(["Click Element By Tooltip", tip, *click_parent]))
        lines.append(j(["Sap Click Element", rid]))
        return lines
    if op == "M" and name == "sendVKey":
        number = re.match(r"wnd\[(\d+)\]", window)
        return [j(["Send Vkey", str(value)] + ([number.group(1)] if number and number.group(1) != "0" else []))]
    if op == "M" and name in ("maximize", "restore", "resizeWorkingPane", "setCurrentCell", "pressToolbarContextButton",
                              "pressContextButton", "nodeContextMenu", "itemContextMenu"):
        return None
    if op == "M" and name == "setFocus":
        return None if kind in TEXT_FIELDS + ("GuiPasswordField",) else [j(["Set Focus", rid])]
    if op == "M" and name in ("clickCurrentCell", "doubleClickCurrentCell"):
        row, column = context.get("cell", ("${row}", "${column}"))
        keyword = "Double Click Cell" if name.startswith("double") else "Click Cell"
        return [j([keyword, rid, str(row), rf_arg(column)])]
    if op == "M" and name == "pressToolbarButton":
        return [j(["Click Toolbar Button", rid, rf_arg(value)])]
    if op == "M" and name == "selectContextMenuItem":
        return [j(["Select Context Menu Item", rid, rf_arg(context.get("menu", "${menu}")), rf_arg(value)])]
    if op == "M" and name == "expandNode":
        return [j(["Select Node", rid, rf_arg(str(value).strip()), "expand=True"])]
    if op == "M" and name == "doubleClickNode":
        return [j(["Double Click Node", rid, rf_arg(str(value).strip())])]
    if op == "M" and name == "doubleClickItem" and len(args) >= 2:
        return [j(["Doubleclick Element", rid, rf_arg(str(args[0]).strip()), rf_arg(args[1])])]
    shown = ", ".join(repr(a) for a in args)
    call_text = f".{name}({shown})" if op == "M" else f".{name} = {shown}"
    return [f'# no SapGuiLibrary keyword for: session.findById("{rel}"){call_text}']


def preview(obj):
    """{headings, rows} for elements that hold data: tables, grids, trees, combo boxes; else None."""
    kind, sub = prop(obj, "Type"), prop(obj, "SubType")
    if kind == "GuiTableControl":
        columns = obj.Columns
        count = columns.Count
        headings = ["row"] + [f"{prop(columns.ElementAt(c), 'Title') or prop(columns.ElementAt(c), 'Name')} [{c}]"
                              for c in range(count)]
        rows = []
        for r in range(min(obj.VisibleRowCount, TABLE_ROWS)):
            cells = []
            for c in range(count):
                try:
                    cells.append(str(obj.GetCell(r, c).Text))
                except Exception:
                    cells.append("")
            rows.append([str(r)] + cells)
        return {"headings": headings, "rows": rows}
    if kind == "GuiShell" and sub == "GridView":
        columns = [str(c) for c in obj.ColumnOrder]
        headings = ["row"]
        for column in columns:
            title = call(obj, "GetDisplayedColumnTitle", column)
            headings.append(f"{title} [{column}]" if title else column)
        rows = []
        for r in range(min(obj.RowCount, TABLE_ROWS)):
            rows.append([str(r)] + [str(call(obj, "GetCellValue", r, column)) for column in columns])
        return {"headings": headings, "rows": rows, "total": obj.RowCount}
    if kind == "GuiShell" and sub == "Tree":
        keys = list(obj.GetAllNodeKeys() or [])
        rows = [[str(k).strip(), str(call(obj, "GetNodeTextByKey", k)), str(call(obj, "GetHierarchyLevel", k))]
                for k in keys[:TREE_NODES]]
        return {"headings": ["node key", "text", "level"], "rows": rows, "total": len(keys)}
    if kind == "GuiComboBox":
        rows = [[str(prop(e, "Key")).strip(), str(prop(e, "Value"))] for e in obj.Entries]
        return {"headings": ["key", "value"], "rows": rows}
    return None


# ============================================================
# Mouse: physical pixels, a click on SAP GUI
# ============================================================

def physical_pixels():
    """Screen coordinates in physical pixels on this thread, the unit of SAP's ScreenLeft / ScreenTop. Without
    it, with display scaling (125 %...) the cursor position is scaled and misses the element under it."""
    import ctypes
    try:
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))    # per monitor v2
    except (AttributeError, OSError):
        pass


def sap_windows(app):
    """Top-level window handles of the SAP GUI windows open (main windows and popups)."""
    import win32con
    import win32gui
    handles = set()
    for con in children(app):
        for ses in children(con):
            for win in children(ses):
                handle = prop(win, "Handle", None)
                if handle:
                    handles.add(win32gui.GetAncestor(handle, win32con.GA_ROOT))
    return handles


class ClickCatcher:
    """Captures while the spy is on, as screen points: a left click on an SAP GUI window (kept from SAP GUI: a
    click on a button must not press it), and a tap of Ctrl alone with the mouse over one (Ctrl+C and the like
    are not captures). Low-level mouse and keyboard hooks on a thread of their own that only pumps messages, so
    the mouse and keyboard never wait on the spy's COM calls."""

    def __init__(self):
        self.windows = set()          # top-level handles of SAP GUI windows, kept current by the spy
        self._events = []
        self._swallow_up = False
        self._ctrl = None             # True while Ctrl is down alone, False once another key joined it
        self.paused = False           # paused: nothing captured, clicks reach SAP GUI
        self.swallow = True           # spy: a captured click is kept from SAP GUI; recorder: it reaches SAP GUI too
        self.escape = False           # a validation is waiting: Esc cancels it (kept from SAP GUI)
        self._thread = None
        self._thread_id = None
        self._ready = threading.Event()

    def start(self):
        self._thread = threading.Thread(target=self._run, name="sap-spy-click", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def stop(self):
        if self._thread_id:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)        # WM_QUIT
        if self._thread:
            self._thread.join(2)

    def take(self):
        events, self._events = self._events, []
        return events

    def _run(self):
        import ctypes
        from ctypes import wintypes
        import win32api
        import win32con
        import win32gui
        physical_pixels()
        user32 = ctypes.windll.user32

        class MouseInfo(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)

        class KeyInfo(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        def over_sap(x, y):
            try:
                return win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), win32con.GA_ROOT) in self.windows
            except Exception:
                return False

        def key_proc(code, message, info):
            if code == 0:
                vk = ctypes.cast(info, ctypes.POINTER(KeyInfo)).contents.vkCode
                if vk == win32con.VK_ESCAPE and self.escape:
                    if message in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
                        self._events.append((0, 0, "esc"))
                    return 1
                is_ctrl = vk in (win32con.VK_CONTROL, win32con.VK_LCONTROL, win32con.VK_RCONTROL)
                if message in (win32con.WM_KEYDOWN, win32con.WM_SYSKEYDOWN):
                    if not is_ctrl:
                        self._ctrl = False if self._ctrl is not None else None
                    elif self._ctrl is None:
                        self._ctrl = True
                elif message in (win32con.WM_KEYUP, win32con.WM_SYSKEYUP) and is_ctrl:
                    if self._ctrl:
                        x, y = win32api.GetCursorPos()
                        if not self.paused and over_sap(x, y):
                            self._events.append((x, y, "ctrl"))
                    self._ctrl = None
            return user32.CallNextHookEx(None, code, message, info)

        def proc(code, message, info):
            if code == 0 and message in (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP):
                if message == win32con.WM_LBUTTONUP and self._swallow_up:
                    self._swallow_up = False
                    return 1
                if message == win32con.WM_LBUTTONDOWN:
                    pt = ctypes.cast(info, ctypes.POINTER(MouseInfo)).contents.pt
                    if not self.paused and over_sap(pt.x, pt.y):
                        self._events.append((pt.x, pt.y, "click"))
                        if self.swallow:
                            self._swallow_up = True
                            return 1
            return user32.CallNextHookEx(None, code, message, info)

        callbacks = HOOKPROC(proc), HOOKPROC(key_proc)          # kept alive while the hooks are set
        module = win32api.GetModuleHandle(None)
        hook = user32.SetWindowsHookExW(14, callbacks[0], module, 0)               # WH_MOUSE_LL
        key_hook = user32.SetWindowsHookExW(13, callbacks[1], module, 0)           # WH_KEYBOARD_LL
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)       # the queue exists before stop() posts to it
        self._thread_id = win32api.GetCurrentThreadId()
        self._ready.set()
        if not hook:
            return
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnhookWindowsHookEx(hook)
            if key_hook:
                user32.UnhookWindowsHookEx(key_hook)


# ============================================================
# Recorder: SAP GUI's recording events
# ============================================================

SESSION_EVENTS = "{67A71FA4-9381-4061-B3BB-74A545C75874}"      # ISapSessionEvents
CHANGE = 1280                                                    # its Change(Session, Component, CommandArray)


def attach_recorder(session, on_change):
    """Switches SAP GUI's recording on for session and sends its Change events to on_change(component, commands).
    Returns detach(), which switches it off. The event sink is made by hand: pywin32's makepy cannot read SAP
    GUI's type library, so WithEvents is not available; the sink answers QueryInterface for ISapSessionEvents,
    a dispinterface, with its IDispatch."""
    import pythoncom
    import pywintypes
    import win32com.client
    import win32com.server.policy
    import win32com.server.util
    iid = pywintypes.IID(SESSION_EVENTS)

    class Policy(win32com.server.policy.EventHandlerPolicy):
        def _query_interface_(self, wanted):
            if wanted == iid:
                return pythoncom.WrapObject(self, pythoncom.IID_IDispatch, pythoncom.IID_IDispatch)
            return 0

    class Sink:
        _public_methods_ = []
        _dispid_to_func_ = {CHANGE: "change"}

        def change(self, _session, component, commands):
            try:
                on_change(win32com.client.Dispatch(component), commands)
            except Exception as exc:          # never back into SAP GUI
                try:
                    on_change(None, commands, exc)
                except Exception:
                    pass

    point = session._oleobj_.QueryInterface(pythoncom.IID_IConnectionPointContainer).FindConnectionPoint(iid)
    cookie = point.Advise(win32com.server.util.wrap(Sink(), usePolicy=Policy))
    try:
        session.Record = True
    except Exception:
        point.Unadvise(cookie)
        raise SapUnavailable("SAP GUI does not allow recording on this session (scripting recording is disabled).")

    def detach():
        for step in (lambda: setattr(session, "Record", False), lambda: point.Unadvise(cookie)):
            try:
                step()
            except Exception:
                pass
    return detach


# ============================================================
# The spy
# ============================================================

class SapSpy:
    def __init__(self):
        # re-entrant: a COM call into SAP GUI lets SAP GUI's events in on the same thread (never hold it across one)
        self._lock = threading.RLock()
        self._highlighted = None
        self._spy = {"on": False, "mode": "spy", "paused": False, "hover": None, "captures": [], "seq": 0, "rseq": 0,
                     "validate": None, "error": None}
        self._flash = None               # recorder: the Id of the last step's element, to frame in SAP GUI
        self._warm = None                # the window whose tooltip index the checker keeps current
        self._context = {}               # recorder: element Id -> what its earlier commands left
        self._focus = None               # recorder: (element, time) of a held-back focus (label...)
        self._last_read = None           # recorder: (element Id, time) of the last read step
        self._changes = []               # recorder: SAP GUI's Change events noted, not yet steps
        self._events = collections.deque(maxlen=300)     # recorder: the event log
        self._polled = 0
        self._thread = None
        self._checks = queue.Queue()     # captures waiting for their tooltip check (seq)
        self._checker = None
        self._indexes = {}               # window Id -> TooltipIndex

    # ---------------- tree / element ----------------

    def tree(self, element_id=None):
        """Children of element_id; without one, the connections with their sessions and windows."""
        try:
            with com() as app:
                if element_id:
                    obj = self._find(app, element_id)
                    return {"available": True, "nodes": [node(c) for c in children(obj)]}
                connections = []
                for con in children(app):
                    sessions = []
                    for ses in children(con):
                        sessions.append({**node(ses), "nodes": [node(w) for w in children(ses)]})
                    connections.append({**node(con), "nodes": sessions})
                return {"available": True, "nodes": connections}
        except SapUnavailable as exc:
            return {"available": False, "message": str(exc), "nodes": [], "checks": diagnose()}

    def element(self, element_id):
        with com() as app:
            obj = self._find(app, element_id)
            props = []
            for name in property_names(obj):
                if name == "Children":
                    value = f"{len(children(obj))} items"
                else:
                    try:
                        value = describe(getattr(obj, name))
                    except Exception as exc:
                        value = f"(not readable: {getattr(exc, 'strerror', None) or exc})"
                props.append([name, value])
            kind = prop(obj, "Type")
            try:
                data = preview(obj)
            except Exception as exc:
                data = {"headings": ["error"], "rows": [[str(exc)]]}
            info = []
            sid = session_id(element_id)
            session = self._find(app, sid, missing=None) if sid else None
            session_info = prop(session, "Info", None) if session is not None else None
            if session_info is not None:
                info = [[n, describe(prop(session_info, n))] for n in property_names(session_info)]
            in_window = WINDOW_RE.match(element_id) is not None
            loc, note, tab = None, "", None
            if in_window:
                index = self._index(app, element_id) if tooltip_base(obj) or kind == "GuiTab" else None
                loc, note = tooltip_locator(obj, index)
                tab = tab_strip_args(obj, index) if kind == "GuiTab" else None
            return {"id": element_id, "relative_id": relative_id(element_id), "type": kind, "label": label(obj),
                    "properties": props, "robot": robot_lines(obj, loc, tab) if in_window else [], "locator_note": note,
                    "data": data, "session": info, "first_session": sid == "/app/con[0]/ses[0]"}

    def find(self, query, scope_id):
        """Ids of the elements of scope_id's window whose Id, name, text or tooltip contain query."""
        query = (query or "").strip().casefold()
        window = WINDOW_RE.match(scope_id or "")
        if not query or not window:
            return {"matches": []}
        with com() as app:
            found = []

            def walk(obj):
                for child in children(obj):
                    values = [prop(child, n) for n in ("Id", "Name", "Text", "Tooltip", "DefaultTooltip")]
                    if any(query in str(v).casefold() for v in values):
                        found.append({**node(child), "relative_id": relative_id(prop(child, "Id"))})
                    walk(child)
            walk(self._find(app, window.group(1)))
            return {"matches": found}

    def export(self, element_id):
        """The window's whole element tree, with the properties a locator needs."""
        window = WINDOW_RE.match(element_id or "")
        if not window:
            raise SapUnavailable("choose an element of an SAP window")
        with com() as app:
            def entry(obj):
                values = {n: prop(obj, n) for n in ("Type", "Name", "Text", "Tooltip", "DefaultTooltip",
                                                    "Changeable", "ScreenLeft", "ScreenTop", "Width", "Height")}
                out = {"Id": relative_id(prop(obj, "Id")), **{k: v for k, v in values.items() if v not in ("", None)}}
                kids = [entry(c) for c in children(obj)]
                if kids:
                    out["Children"] = kids
                return out
            win = self._find(app, window.group(1))
            return {"title": str(prop(win, "Text")), "tree": entry(win)}

    # ---------------- highlight ----------------

    def highlight(self, element_id):
        """A red frame around element_id (SAP GUI's Visualize); None removes it. Removing when nothing has a frame
        needs no SAP GUI (the page clears it when it closes, also when SAP GUI is not running)."""
        with self._lock:
            if element_id is None and self._highlighted is None:
                return {"highlighted": None}
        with com() as app:
            self._highlight(app, element_id)
        return {"highlighted": self._highlighted}

    def _highlight(self, app, element_id):
        # no lock across the COM calls: while one waits, SAP GUI can call the recorder's event sink on this thread
        with self._lock:
            old = self._highlighted
            if element_id == old:
                return
            self._highlighted = None
        if old:
            previous = self._find(app, old, missing=None)
            if previous is not None:
                call(previous, "Visualize", False)
        if element_id:
            obj = self._find(app, element_id, missing=None)
            if obj is not None and call(obj, "Visualize", True) != "":
                with self._lock:
                    self._highlighted = element_id

    # ---------------- spy ----------------

    def spy(self, on, paused=False, mode="spy"):
        """Starts / stops the spy (mode "spy": click or Ctrl captures the element under the mouse) or the recorder
        (mode "record": the user's actions in SAP GUI become steps). Paused while on: nothing captured or recorded,
        clicks reach SAP GUI."""
        with self._lock:
            if self._spy["paused"] != bool(on and paused):
                self._indexes.clear()            # Resume: SAP GUI may show other screens now
            self._spy["paused"] = bool(on and paused)
            if on and not self._spy["on"]:
                mode = "record" if mode == "record" else "spy"
                self._spy.update(on=True, mode=mode, hover=None, captures=[], validate=None, error=None)
                self._polled = time.time()
                self._context = {}
                loop = self._record_loop if mode == "record" else self._spy_loop
                self._thread = threading.Thread(target=loop, name=f"sap-{mode}", daemon=True)
                self._thread.start()
                if not (self._checker and self._checker.is_alive()):
                    self._checker = threading.Thread(target=self._check_loop, name="sap-spy-check", daemon=True)
                    self._checker.start()
            elif not on:
                self._spy["on"] = False
        return self.spy_state()

    def validate(self, kind):
        """Recorder: the next click on SAP GUI is a validation of kind (CHECKS), kept from SAP GUI; None cancels."""
        with self._lock:
            self._spy["validate"] = kind if kind in CHECKS and self._spy["on"] and self._spy["mode"] == "record" else None
        return self.spy_state()

    def spy_state(self, since=0, rsince=0):
        """The spy's state, with the captures after capture number since and those whose tooltip check finished after
        check number rsince."""
        with self._lock:
            self._polled = time.time()
            state = dict(self._spy)
            state["captures"] = [{k: v for k, v in c.items() if k not in ("snapshot", "command", "context")}
                                 for c in self._spy["captures"] if c["seq"] > since or c["rseq"] > rsince]
            state["pending"] = sum(1 for c in self._spy["captures"] if c["pending"])
            return state

    def _spy_loop(self):
        import win32api
        physical_pixels()
        last = None
        catcher = ClickCatcher()
        try:
            with com() as app:
                catcher.start()
                while self._spy["on"] and time.time() - self._polled < SPY_ORPHAN:
                    catcher.windows = sap_windows(app)
                    catcher.paused = self._spy["paused"]
                    if catcher.paused:
                        if last:
                            last = None
                            with self._lock:
                                self._spy["hover"] = None
                            self._highlight(app, None)
                        time.sleep(SPY_INTERVAL)
                        continue
                    events = catcher.take()
                    for x, y, *_ in events or [win32api.GetCursorPos()]:
                        obj = self._element_at(app, x, y)
                        if obj is None:
                            continue
                        element_id = prop(obj, "Id")
                        if element_id != last:
                            last = element_id
                            self._warm = element_id
                            hover = {**node(obj), "relative_id": relative_id(element_id)}
                            with self._lock:
                                self._spy["hover"] = hover
                            self._highlight(app, element_id)
                        if events:
                            # the page opens it in the tree; its keywords come with the element view
                            self._add({**node(obj), "kind": "object", "relative_id": relative_id(element_id),
                                       "robot": [], "pending": False, "locator_note": ""})
                    time.sleep(SPY_INTERVAL)
        except SapUnavailable as exc:
            with self._lock:
                self._spy["error"] = str(exc)
        except Exception as exc:
            with self._lock:
                self._spy["error"] = f"spy stopped: {exc}"
        finally:
            catcher.stop()
            with self._lock:
                self._spy["on"] = False

    def _add(self, capture, check=False):
        with self._lock:
            self._spy["seq"] += 1
            self._spy["captures"].append({**capture, "seq": self._spy["seq"], "rseq": 0, "at": time.time()})
            if check:
                self._checks.put(self._spy["seq"])

    def _record_loop(self):
        """The recorder: SAP GUI's recording on for every open session, its Change events turned into steps
        (_on_change) on this thread, which pumps the messages the events come in. Clicks are watched too, never
        kept from SAP GUI: a click on a read-only element, which SAP GUI does not record, and a tap of Ctrl on any
        element are read steps (_on_read)."""
        import pythoncom
        import win32api
        physical_pixels()
        self._focus = None
        self._changes = []
        self._events.clear()
        catcher = ClickCatcher()
        catcher.swallow = False
        try:
            with com() as app:
                detach = []
                try:
                    catcher.start()
                    attached = set()

                    def attach_new():
                        for con in children(app):
                            for ses in children(con):
                                sid = prop(ses, "Id")
                                if sid and sid not in attached:
                                    attached.add(sid)
                                    detach.append(attach_recorder(ses, self._note_change))
                                    self._log(None, [], f"recording session {relative_id(sid) or sid}")
                    attach_new()
                    if not detach:
                        raise SapUnavailable("No SAP GUI session is open to record.")
                    sessions = [ses for con in children(app) for ses in children(con)]
                    warmed = watched = 0
                    while self._spy["on"] and time.time() - self._polled < SPY_ORPHAN:
                        pythoncom.PumpWaitingMessages()
                        while self._changes:              # the events noted while pumping, as steps
                            self._on_change(app, *self._changes.pop(0))
                        catcher.paused = self._spy["paused"]
                        if time.time() - watched > 0.5:
                            watched = time.time()
                            catcher.windows = sap_windows(app)
                            attach_new()                         # a session opened while recording (/o...)
                            sessions = [ses for con in children(app) for ses in children(con)]
                        waiting = self._spy["validate"]
                        catcher.swallow = catcher.escape = bool(waiting)
                        for x, y, kind in catcher.take():
                            if kind == "esc":
                                self.validate(None)
                                continue
                            obj = self._element_at(app, x, y)
                            if obj is None:
                                continue
                            if waiting and kind == "click":
                                self.validate(None)
                                self._on_read(app, obj, ("CHECK", waiting))
                            elif kind == "ctrl" or read_only(obj):
                                self._on_read(app, obj)
                        if waiting and self._spy["validate"]:          # the element the validation would take
                            hover = self._element_at(app, *win32api.GetCursorPos())
                            if hover is not None:
                                self._highlight(app, prop(hover, "Id"))
                                shown = {**node(hover), "relative_id": relative_id(prop(hover, "Id"))}
                                with self._lock:
                                    self._spy["hover"] = shown
                        elif self._flash:                              # the last step's element, framed
                            flash, self._flash = self._flash, None
                            self._highlight(app, flash)
                        if time.time() - warmed > 1:              # the checker keeps the active window's index ready
                            warmed = time.time()
                            active = next((prop(prop(s, "ActiveWindow", None), "Id", None) for s in sessions
                                           if not prop(s, "Busy", True)), None)
                            self._warm = active or self._warm
                        time.sleep(0.03)
                finally:
                    # recording off and the sinks gone while COM is still up: leaving COM first never returns
                    catcher.stop()
                    self._highlight(app, None)
                    for off in detach:
                        off()
                    detach = sessions = None
                    pythoncom.PumpWaitingMessages()
        except SapUnavailable as exc:
            with self._lock:
                self._spy["error"] = str(exc)
        except Exception as exc:
            with self._lock:
                self._spy["error"] = f"recorder stopped: {exc}"
        finally:
            with self._lock:
                self._spy["on"] = False

    def _note_change(self, component, commands, error=None):
        """SAP GUI's Change event, called by SAP GUI, which waits for it: notes the element and its commands and
        returns at once. Nothing here may wait (no lock, no SAP GUI call but the element's own properties). During
        some events (a field left: input-synchronous) SAP GUI refuses calls back; the element is then read after
        the event returned (_on_change)."""
        commands = [tuple(c) for c in commands] if commands is not None else []
        if error is not None:
            self._log(None, commands, f"error in the event: {error}")
            return
        if self._spy["paused"] or not self._spy["on"]:
            self._log(None, commands, "paused: not recorded")
            return
        el = Snapshot(component)
        self._changes.append((el if el.Id else component, commands))

    def _log(self, el, commands, outcome):
        """The recorder's event log (GET /api/sap-spy/events): the last raw events and what each became."""
        self._events.append({"at": time.time(), "id": relative_id(prop(el, "Id")) if el is not None else "",
                             "type": prop(el, "Type") if el is not None else "", "commands": [list(c) for c in commands],
                             "outcome": outcome})

    def events(self):
        return {"events": list(self._events)}

    def _on_change(self, app, component, commands):
        """One recorded action of the user: its commands as steps. A focus on a label or the like is held back: it
        is a step only with the F2 / double click that follows (choosing a label: Sap Click Element)."""
        if self._spy["paused"] or not self._spy["on"]:
            return
        el = component if isinstance(component, Snapshot) else Snapshot(component)
        if not WINDOW_RE.match(el.Id or ""):
            self._log(el, commands, "element not readable (gone before it could be read): not recorded")
            return
        context = self._context.setdefault(el.Id, {})
        for command in commands:
            command = tuple(command)
            name, args = command[1], command[2:]
            if command[0] == "M" and name == "setCurrentCell" and len(args) >= 2:
                context["cell"] = (args[0], args[1])
            if command[0] == "M" and name in ("pressToolbarContextButton", "pressContextButton", "nodeContextMenu",
                                              "itemContextMenu") and args:
                context["menu"] = args[0]
            if command[0] == "M" and name == "setFocus":
                if el.Type not in TEXT_FIELDS + ("GuiPasswordField",):
                    self._focus = (el, time.time())
                self._log(el, [command], "focus: held back")
                continue
            if command[0] == "M" and name == "sendVKey" and args and args[0] == 2 and self._focus:
                focused, at = self._focus
                self._focus = None
                if time.time() - at < 30:
                    if focused.Type == "GuiLabel":
                        self._add_step(app, focused, ("M", "press"), {})
                        continue
                    self._add_step(app, focused, ("M", "setFocus"), {})
            self._add_step(app, el, command, dict(context))

    def _on_read(self, app, obj, command=READ):
        """The user clicked a read-only element (or tapped Ctrl on one): a step that reads its value; with a
        ("CHECK", kind) command, the validation the user asked for."""
        if self._spy["paused"] or not self._spy["on"]:
            return
        el = Snapshot(obj)
        last, self._last_read = self._last_read, (el.Id, time.time())
        if command == READ and last and last[0] == el.Id and time.time() - last[1] < 1:
            return                        # the second click of a double click
        if WINDOW_RE.match(el.Id or ""):
            self._add_step(app, el, command, {})

    def _add_step(self, app, el, command, context):
        """A recorded step. Its tooltip is checked here when the window's index is ready (SAP GUI has not moved
        on yet), else on the checker thread."""
        if el.Type == "GuiTab":
            context = {**context, "tab": tab_strip_args(el, self._ready_index(app, el.Id))}
        by_id = action_lines(el, command, None, context)
        if not by_id:
            self._log(el, [command], "no step (cursor, scroll offset, start-up...)")
            return
        # a step whose statement has a tooltip form (a click, a text...) is checked; Send Vkey and the like are not
        has_tip_form = tooltip_base(el) is not None and action_lines(el, command, unchecked_locator(el), context) != by_id
        index = self._ready_index(app, el.Id) if has_tip_form else None
        if not has_tip_form:
            lines, note, pending = by_id, "" if tooltip_base(el) else "No tooltip: located by Id.", False
        elif index is not None:
            loc, note = tooltip_locator(el, index)
            lines, pending = action_lines(el, command, loc, context), False
        else:
            lines, note, pending = action_lines(el, command, unchecked_locator(el), context), "Checking the tooltip...", True
        self._add({"id": el.Id, "type": el.Type, "label": label(el), "relative_id": relative_id(el.Id),
                   "kind": "step", "check": command[0] == "CHECK", "robot": lines, "pending": pending,
                   "locator_note": note, "field": field_info(el, command),
                   "snapshot": el, "command": command, "context": context}, check=pending)
        self._log(el, [command], f"step {self._spy['seq']}: {lines[0]}")
        self._flash = el.Id

    def _ready_index(self, app, element_id):
        """The window's tooltip index when it is current (no walk here: the recorder must not hold SAP GUI up)."""
        match = WINDOW_RE.match(element_id)
        index = self._indexes.get(match.group(1)) if match else None
        # missing the element: not this screen's index after all (the checker walks it again)
        if index and element_id in index.ids and index.current(app):
            return index
        return None

    def _check_loop(self):
        """The tooltip checks of the captures, off the spy's thread. While idle, keeps the tooltip index of the window
        under the mouse current, so a capture's check finds it ready."""
        try:
            with com() as app:
                while True:
                    try:
                        seq = self._checks.get(timeout=0.5)
                    except queue.Empty:
                        if not self._spy["on"]:
                            return
                        if self._warm and not self._spy["paused"]:
                            try:
                                self._index(app, self._warm)
                            except Exception:
                                self._warm = None
                        continue
                    self._check(app, seq)
        except SapUnavailable:
            pass

    def _check(self, app, seq):
        with self._lock:
            capture = next((c for c in self._spy["captures"] if c["seq"] == seq), None)
        if capture is None:
            return
        obj = self._find(app, capture["id"], missing=None)
        if obj is None:
            robot, note = capture["robot"], "The screen changed before the tooltip check: the tooltip is unchecked."
        elif "command" in capture:
            loc, note = tooltip_locator(capture["snapshot"], self._index(app, capture["id"], capture.get("at")))
            robot = action_lines(capture["snapshot"], capture["command"], loc, capture["context"]) or capture["robot"]
        else:
            loc, note = tooltip_locator(obj, self._index(app, capture["id"], capture.get("at")))
            robot = robot_lines(obj, loc)
        with self._lock:
            self._spy["rseq"] += 1
            capture.update(robot=robot, locator_note=note, pending=False, rseq=self._spy["rseq"])

    def _index(self, app, element_id, since=None):
        """The TooltipIndex of element_id's window: the kept one while its screen is the same, else walked again.
        since: when the element was recorded; an index walked before that and missing the element is walked again."""
        window_id = WINDOW_RE.match(element_id).group(1)
        index = self._indexes.get(window_id)
        age = time.time() - index.at if index else None
        # an element missing from a fresh index is one SAP GUI leaves out of its parent's Children (the library's
        # tooltip search cannot reach it either); missing from an older one, the screen may have changed
        missing = index is not None and element_id not in index.ids and element_id != window_id
        if (index is None or not index.current(app)
                or missing and (age > 5 or since is not None and index.at < since)):
            index = TooltipIndex(app, window_id)
            self._indexes[window_id] = index
        return index

    @staticmethod
    def _element_at(app, x, y):
        import win32con
        import win32gui
        top = win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), win32con.GA_ROOT)
        for con in children(app):
            for ses in children(con):
                if prop(ses, "Busy", True):
                    continue
                for win in reversed(children(ses)):      # popups (wnd[1]...) are on top
                    handle = prop(win, "Handle", None)
                    if handle and win32gui.GetAncestor(handle, win32con.GA_ROOT) == top and contains(win, x, y):
                        return hit_test(win, x, y)
        return None

    # ---------------- helpers ----------------

    @staticmethod
    def _find(app, element_id, missing=SapUnavailable):
        try:
            return app if element_id == "/app" else app.FindById(element_id)
        except Exception:
            if missing is SapUnavailable:
                raise SapUnavailable(f"{relative_id(element_id)} is no longer on the screen; refresh.") from None
            return missing
