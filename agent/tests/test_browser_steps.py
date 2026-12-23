"""
Steps on what the browser itself shows (GAP-03): switching to the tab the application opened and back, accepting
or dismissing the browser's alert box and checking its text, checking a file was downloaded, dragging an element
onto another, uploading the file the test's data names. Read from the catalog's words, built as framework-neutral
ops, written by every framework through its map - and, with node and Playwright installed, run in a real browser
against a page served here (JavaScript with Playwright Test, Python with Python).

    python -m unittest agent.tests.test_browser_steps
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
for _path in (_SRC, os.path.dirname(__file__)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import action_map  # noqa: E402
import locator_agent as locator  # noqa: E402
import model_builder  # noqa: E402
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import ts_script  # noqa: E402
import plugin_robot  # noqa: E402
import step_reading  # noqa: E402
import test_model as m  # noqa: E402

NEW_OPS = ("drag_to", "switch_to_new_tab", "switch_to_previous_tab", "dialog_arm", "dialog_handled",
           "dialog_text_should_contain", "download_arm", "download_should_exist")


def _module(name):
    import importlib.util
    return importlib.util.find_spec(name) is not None


def contexts(*steps):
    return locator.build_step_contexts({"steps": [
        {"step": n, "action": action, "description": description, **extra}
        for n, (action, description, extra) in enumerate(steps, 1)]}, {})


class Reading(unittest.TestCase):

    def test_what_each_step_is(self):
        cases = [("Switch", "Switch to the new tab", "NEW_TAB"),
                 ("Switch", "Switch back to the original tab", "PREVIOUS_TAB"),
                 ("Go back", "Go back to the previous tab", "PREVIOUS_TAB"),
                 ("Go back", "Go back to the previous page", "GO_BACK"),
                 ("Switch", "Switch to the Billing tab", "UNKNOWN"),          # a tab of the page names no browser tab
                 ("Accept", "Accept the alert", "ACCEPT_ALERT"),
                 ("Accept", "Accept the cookies", "CLICK"),                   # a page's button, not the browser's box
                 ("Click", "Click OK on the alert", "ACCEPT_ALERT"),
                 ("Click", "Click Cancel on the confirm box", "DISMISS_ALERT"),
                 ("Dismiss", "Dismiss the confirm box", "DISMISS_ALERT"),
                 ("Dismiss", "Dismiss the banner", "CLICK"),
                 # ARC-42: a dialog, popup or prompt the step calls a confirm, confirmation or alert one
                 ("Click", "Click Cancel on the confirm dialog", "DISMISS_ALERT"),
                 ("Click", "Click OK on the confirmation popup", "ACCEPT_ALERT"),
                 ("Accept", "Accept the confirm prompt", "ACCEPT_ALERT"),
                 ("Click", "Click Cancel on the dialog", "CLICK"),             # the page's own dialog
                 ("Close", "Close the dialog", "CLICK"),
                 ("Verify", 'Verify the alert says "Saved"', "ALERT_TEXT"),
                 ("Verify", 'Verify the file "report.csv" is downloaded', "DOWNLOADED"),
                 ("Verify", "Verify a file downloads", "DOWNLOADED"),               # GAP-13
                 ("Verify", 'Verify the report "orders.csv" downloads', "DOWNLOADED"),
                 ("Verify", "Verify the Download button is shown", "VERIFY"),
                 ("Drag", 'Drag the "Report" card onto the "Archive" folder', "DRAG"),
                 ("Upload", 'Upload "photo.png" to the Picture field', "UPLOAD")]
        for action, description, expected in cases:
            with self.subTest(description):
                self.assertEqual(locator.classify_action(action, description), expected)

    def test_a_step_with_no_action_field_is_read_from_its_words(self):
        for action in ("Switch", ""):            # a free-text step has no action word the catalog knows
            reading = step_reading.read_step({"step": 1, "action": action, "description": "Switch to the new tab"})
            self.assertEqual((reading["action_type"], reading["target"], reading["status"]), ("NEW_TAB", [], "READY"))

    def test_a_project_adds_its_own_words(self):
        catalog = locator.load_action_catalog(extension={"browser_dialogs": {"words": ["popup message"]}})
        dismiss = next(r for r in catalog["refinements"] if r["action"] == "DISMISS_ALERT")
        self.assertIn("popup message", dismiss["words"])

    def test_the_values_checked(self):
        steps = contexts(("Verify", 'Verify the alert says "Saved"', {}),
                         ("Verify", "Verify a file is downloaded", {}),
                         ("Verify", "Verify the file ||report.csv|| is downloaded", {"data": "report.csv"}),
                         ("Verify", "Verify a file downloads", {}))
        self.assertEqual([(s["action_type"], s["expected_value"]) for s in steps],
                         [("ALERT_TEXT", "Saved"), ("DOWNLOADED", ""), ("DOWNLOADED", "report.csv"), ("DOWNLOADED", "")])

    def test_what_is_dragged_and_where_it_is_dropped(self):
        self.assertEqual(locator.drag_parts('Drag the "Report" card onto the "Archive" folder'),
                         ('Drag the "Report" card', "Archive"))
        self.assertEqual(locator.drag_parts("Drag the Report card to the Archive"), ("Drag the Report card", "Archive"))
        tokens = locator.target_tokens({"description": 'Drag the "Report" card onto the "Archive" folder',
                                        "action_type": "DRAG"})
        self.assertNotIn("archive", tokens)          # the place dropped on names no element dragged
        self.assertIn("report", tokens)

    def test_the_locator_searches_no_element_for_the_browsers_own(self):
        steps = contexts(("Switch", "Switch to the new tab", {}), ("Accept", "Accept the alert", {}))
        with mock.patch("builtins.print"):
            results = locator.locate_steps(None, steps, [])
        self.assertEqual([r["status"] for r in results], ["NOT_REQUIRED", "NOT_REQUIRED"])


class Model(unittest.TestCase):

    def plan(self, number, action_type, **extra):
        return {"step": number, "action_type": action_type, "description": "", "status": "MATCH", **extra}

    def test_the_box_is_made_ready_before_the_step_that_opens_it(self):
        steps = [self.plan(1, "OPEN"), self.plan(2, "CLICK"), self.plan(3, "ALERT_TEXT"),
                 self.plan(4, "DISMISS_ALERT"), self.plan(5, "VERIFY"), self.plan(6, "CLICK"),
                 self.plan(7, "DOWNLOADED")]
        ops, notes = model_builder.armed_ops(steps)
        # the dismiss step decides, though the text check comes first; the check does not count as a step that acts
        self.assertEqual(ops, {2: [m.op("dialog_arm", m.text("dismiss"))], 6: [m.op("download_arm")]})
        self.assertEqual(notes, {})

    def test_a_check_of_the_text_alone_accepts(self):
        ops, _ = model_builder.armed_ops([self.plan(1, "CLICK"), self.plan(2, "ALERT_TEXT")])
        self.assertEqual(ops, {1: [m.op("dialog_arm", m.text("accept"))]})

    def test_a_test_starting_with_one_makes_it_ready_at_that_step(self):
        ops, notes = model_builder.armed_ops([self.plan(1, "ACCEPT_ALERT")])
        self.assertEqual(ops, {1: [m.op("dialog_arm", m.text("accept"))]})
        self.assertIn(1, notes)

    def keyword(self, action_type, arguments=(), **extra):
        return model_builder.keyword_ops(action_type, [{"step": 1, "status": "NOT_REQUIRED", **extra}],
                                         list(arguments), model_builder.Locators(), [])[0]

    def test_the_ops_of_each_step(self):
        self.assertEqual(self.keyword("NEW_TAB"), [m.op("switch_to_new_tab")])
        self.assertEqual(self.keyword("PREVIOUS_TAB"), [m.op("switch_to_previous_tab")])
        self.assertEqual(self.keyword("ACCEPT_ALERT"), [m.op("dialog_handled")])
        self.assertEqual(self.keyword("ALERT_TEXT", expected_value="Saved"),
                         [m.op("dialog_text_should_contain", m.text("Saved"))])
        self.assertEqual(self.keyword("DOWNLOADED", ["file_name"], expected_value="report.csv"),
                         [m.op("download_should_exist", m.var("file_name"))])     # the test's data, when given

    def element(self):
        return {"key": "card", "tag": "div", "text": "Report",
                "selectors": [{"selector": "#card", "kind": "id", "unique": True}]}

    def test_a_drag_drops_on_the_place_the_step_names(self):
        ops = self.keyword("DRAG", status="MATCH", element=self.element(),
                           description='Drag the "Report" card onto the "Archive" folder')
        self.assertEqual(ops[0]["op"], "drag_to")
        self.assertIn("contains(normalize-space(.),'Archive')", ops[0]["args"][1]["raw"][0]["text"])
        ops = self.keyword("DRAG", status="MATCH", element=self.element(), description="Drag the Report card")
        self.assertEqual(ops[0]["op"], "fail")

    def test_an_upload_takes_the_tests_data_never_a_path(self):
        ops = self.keyword("UPLOAD", ["picture"], status="MATCH", element={**self.element(), "tag": "input"})
        self.assertEqual(ops[-1], m.op("upload", ops[-1]["args"][0], m.var("picture")))


class EveryFramework(unittest.TestCase):

    def test_every_map_writes_every_new_op(self):
        for name in action_map.ui_names():
            amap = action_map.load(name)
            with self.subTest(name):
                self.assertEqual([op for op in NEW_OPS if action_map.template(amap, op) is None], [])

    def test_robot_lines(self):
        lines = plugin_robot.emit_keyword([], [m.op("dialog_arm", m.text("dismiss")), m.op("switch_to_new_tab"),
                                               m.op("download_should_exist", m.text("report.csv"))], {})[0]
        self.assertEqual(lines, [
            "    ${dialog}=    Promise To    Wait For Alert    action=dismiss",
            "    Set Suite Variable    ${DIALOG}    ${dialog}",
            "    ${previous}=    Switch Page    NEW",
            "    Set Suite Variable    ${PREVIOUS_PAGE}    ${previous}",
            "    ${file}=    Wait For    ${DOWNLOAD}",
            "    Should Contain    ${file}[suggestedFilename]    report.csv"])

    def test_a_robot_upload_takes_a_bare_name_from_the_data_folders(self):
        import framework_publisher
        import robot_runtime
        for target in ("robot", "robot-web"):
            with self.subTest(target):
                lines = plugin_robot.emit_keyword([], [m.op("upload", m.loc("FILE_INPUT"), m.var("file"))], {},
                                                  action_map.load(target))[0]
                self.assertIn(robot_runtime.UPLOAD_KEYWORD, lines[-1])
        self.assertIn(robot_runtime.UPLOAD_KEYWORD, robot_runtime.CLICK_AS_USER)    # every suite has the keyword
        # the application's resource (Apps/<app>/): its Data folder, then the project's Test Data folder
        self.assertIn("@{DATA_FOLDERS}    ${CURDIR}/Data    ${CURDIR}/../../Test Data",
                      framework_publisher.render_app_resource("Home", []))
        model = browser_model("http://127.0.0.1:1/")
        self.assertIn("@{DATA_FOLDERS}    ${CURDIR}", plugin_robot.suite_text(model, "Browse.json"))

    @unittest.skipUnless(_module("robot"), "needs Robot Framework")
    def test_the_folders_are_looked_in_in_order(self):
        import robot_runtime
        folder = Path(tempfile.mkdtemp())
        try:
            app, project = folder / "Apps" / "home" / "Data", folder / "Test Data"
            for path in (app / "both.txt", project / "both.txt", project / "shared.txt"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x", encoding="utf-8")
            absolute = str(folder / "elsewhere.txt")
            suite = folder / "order.robot"
            suite.write_text("\n".join([
                "*** Variables ***",
                robot_runtime.data_folders_variable(["${CURDIR}/Apps/home/Data", "${CURDIR}/Apps/home/../../Test Data"]),
                "", "*** Test Cases ***", "Order",
                "    ${path}=    Data File Path    both.txt",
                f"    Should Be True    os.path.samefile($path, '{robot_runtime.robot_path(app / 'both.txt')}')",
                "    ${path}=    Data File Path    shared.txt",
                f"    Should Be True    os.path.samefile($path, '{robot_runtime.robot_path(project / 'shared.txt')}')",
                "    ${path}=    Data File Path    missing.txt",
                "    Should Be Equal    ${path}    missing.txt",
                f"    ${{path}}=    Data File Path    {robot_runtime.robot_path(absolute)}",
                f"    Should Be Equal    ${{path}}    {robot_runtime.robot_path(absolute)}",
                "", "*** Keywords ***"] + robot_runtime.CLICK_AS_USER) + "\n", encoding="utf-8")
            done = subprocess.run([sys.executable, "-m", "robot", "--output", "NONE", "--log", "NONE", "--report",
                                   "NONE", str(suite)], cwd=str(folder), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout[-3000:])
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_typescript_lines(self):
        body = ts_script.emit_keyword([], [m.op("dialog_arm", m.text("accept")), m.op("dialog_handled"),
                                                      m.op("switch_to_previous_tab")], {})[0]
        self.assertEqual(body, ['await this.dialogArm("accept");', "await this.dialogHandled();",
                                "await this.switchToPreviousTab();"])


# ============================================================
# In a real browser
# ============================================================

PAGE = """<html><head><title>Home</title></head><body>
<button id=open onclick="window.open('other.html')">Open</button>
<button id=ask onclick="document.getElementById('out').textContent = confirm('Delete it?') ? 'Deleted' : 'Kept'">Ask</button>
<a id=dl href="data.csv" download>Get</a>
<div id=card draggable=true ondragstart="event.dataTransfer.setData('text', 'card')">Report</div>
<div id=bin ondragover="event.preventDefault()" ondrop="event.preventDefault();
 document.getElementById('out').textContent = 'Dropped'" style="width:200px;height:60px">Archive</div>
<input id=file type=file onchange="document.getElementById('picked').textContent = this.files[0].name">
<p id=out></p><p id=picked></p></body></html>"""
OTHER = "<html><head><title>Other</title></head><body><h1 id=heading>Other page</h1></body></html>"


def browser_model(site):
    """Open the page, a new tab and back, dismiss a confirm box and check its text, download a file, drag a card,
    upload the data's file - each a step of the model, as a build writes it."""

    def keyword(name, *ops, params=()):
        return {"name": name, "page": "Home", "params": list(params), "ops": list(ops)}

    def step(n, name, *pre, args=(), check=False):
        return {"step": n, "keyword": name, "page": "Home", "args": list(args), "check": check,
                "ops": [m.op("comment", m.text(f"Step {n}: {name}")), *pre]}

    out = m.loc("OUT")
    return {
        "model_version": 1, "test_name": "Browse", "test_case": "browse.json",
        "data": {"APP_URL": site, "FILE": "sample.txt"},
        "locators": [{"name": name, "selector": selector, "pages": ["Home"], "kind": kind}
                     for name, selector, kind in (("OPEN_BUTTON", "#open", "button"), ("ASK_BUTTON", "#ask", "button"),
                                                  ("GET_LINK", "#dl", "link"), ("CARD", "#card", "text"),
                                                  ("OUT", "#out", "text"), ("PICKED", "#picked", "text"),
                                                  ("FILE_INPUT", "#file", "textbox"), ("HEADING", "#heading", "text"))],
        "keywords": [
            keyword("Open Home", m.op("open"), params=["url"]),
            keyword("Click Open", m.op("click", m.loc("OPEN_BUTTON"))),
            keyword("Switch To New Tab", m.op("switch_to_new_tab")),
            keyword("Verify Heading", m.op("text_should_contain", m.loc("HEADING"), m.text("Other"))),
            keyword("Switch Back", m.op("switch_to_previous_tab")),
            keyword("Click Ask", m.op("click", m.loc("ASK_BUTTON"))),
            keyword("Dismiss Alert", m.op("dialog_handled")),
            keyword("Verify Alert Text", m.op("dialog_text_should_contain", m.text("Delete it?"))),
            keyword("Verify Kept", m.op("text_should_contain", out, m.text("Kept"))),
            keyword("Click Get", m.op("click", m.loc("GET_LINK"))),
            keyword("Verify Downloaded", m.op("download_should_exist", m.text("data.csv"))),
            keyword("Drag Card", m.op("drag_to", m.loc("CARD"), model_builder.drop_selector("Archive"))),
            keyword("Verify Dropped", m.op("text_should_contain", out, m.text("Dropped"))),
            keyword("Upload File", m.op("upload", m.loc("FILE_INPUT"), m.var("file")), params=["file"]),
            keyword("Verify Picked", m.op("text_should_contain", m.loc("PICKED"), m.text("sample.txt")))],
        "steps": [
            step(1, "Open Home", args=["APP_URL"]), step(2, "Click Open"), step(3, "Switch To New Tab"),
            step(4, "Verify Heading", check=True), step(5, "Switch Back"),
            step(6, "Click Ask", m.op("dialog_arm", m.text("dismiss"))), step(7, "Dismiss Alert"),
            step(8, "Verify Alert Text", check=True), step(9, "Verify Kept", check=True),
            step(10, "Click Get", m.op("download_arm")), step(11, "Verify Downloaded", check=True),
            step(12, "Drag Card"), step(13, "Verify Dropped", check=True),
            step(14, "Upload File", args=["FILE"]), step(15, "Verify Picked", check=True)]}


def _live_ready():
    try:
        from test_build_languages import NODE, node_modules
        return bool(NODE and node_modules())
    except Exception:
        return False


@unittest.skipUnless(_live_ready(), "needs node and an installed Playwright Test")
class LiveBrowser(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from functools import partial
        from http.server import HTTPServer, SimpleHTTPRequestHandler
        import threading
        cls.folder = Path(tempfile.mkdtemp())
        site = cls.folder / "site"
        site.mkdir()
        (site / "index.html").write_text(PAGE, encoding="utf-8")
        (site / "other.html").write_text(OTHER, encoding="utf-8")
        (site / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")

        class Quiet(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        cls.server = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.site = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.links = []

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        for link in cls.links:
            if link.exists():
                os.rmdir(link) if os.name == "nt" else link.unlink()     # the link only, never what it points to
        shutil.rmtree(cls.folder, ignore_errors=True)

    def publish(self, name, target):
        import framework_publisher
        generated, apps = self.folder / name / "generated", self.folder / name / "Apps"
        (generated / "Browse").mkdir(parents=True)
        (generated / "Browse" / "generated_test.parts.json").write_text(json.dumps(browser_model(self.site)),
                                                                         encoding="utf-8")
        framework_publisher.publish_framework("home", "Home", generated, apps, "generated_test", [target], "Browse")
        # the file to upload, in the application's Data folder: the test's data names it, no path in the code
        (apps / "home" / "Data").mkdir(parents=True, exist_ok=True)
        (apps / "home" / "Data" / "sample.txt").write_text("sample", encoding="utf-8")
        return apps

    def test_javascript_with_playwright_test(self):
        import playwright_runner as runner
        from test_build_languages import node_modules
        apps = self.publish("js", "playwright-js")
        project = apps / "home" / "playwright-js"
        link = project / "node_modules"
        self.links.append(link)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(node_modules())], check=True,
                           capture_output=True)
        else:
            link.symlink_to(node_modules(), target_is_directory=True)
        results = self.folder / "js-results"
        argv, env, cwd = runner.plan(project / "tests" / "Browse.spec.js", "live", "headless", None, results)
        done = subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300)
        parts = self.folder / "js.parts.json"
        parts.write_text(json.dumps(browser_model(self.site)), encoding="utf-8")
        report = runner.read(results / runner.REPORT_FILE, parts, "live", "run.log")
        said = [line for line in done.stdout.splitlines() if "Error" in line or "rror:" in line or "    at " in line]
        self.assertEqual(report["result"], "PASS", chr(10).join(said)[-4000:] + done.stderr[-2000:])
        self.assertEqual([s["status"] for s in report["steps"]], ["PASS"] * 15)

    @unittest.skipUnless(_module("robot") and _module("Browser"), "needs Robot Framework and its Browser library")
    def test_robot(self):
        """The Robot suite of the model, run from another folder: the upload's bare name is the file beside it."""
        model = browser_model(self.site)
        data = model.pop("data")
        suite = self.folder / "robot" / "suite"
        suite.mkdir(parents=True)
        (suite / "Browse.robot").write_text(plugin_robot.suite_text(model, "Browse.json"), encoding="utf-8")
        (suite / "Browse.json").write_text(json.dumps(data), encoding="utf-8")
        (suite / "sample.txt").write_text("sample", encoding="utf-8")
        done = subprocess.run([sys.executable, "-m", "robot", "--outputdir", str(self.folder / "robot" / "out"),
                               "--variable", "HEADLESS:True", str(suite / "Browse.robot")],
                              cwd=str(self.folder / "robot"), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-2000:])

    def test_python(self):
        import run_stage
        apps = self.publish("py", "playwright-py")
        out = self.folder / "py" / "build" / "Browse"
        (out / "logs").mkdir(parents=True)
        args = Namespace(framework="home", framework_targets="playwright-py", apps_dir=str(apps), run="live",
                         browser="headless", run_timeout=0, parallel=1, discover=0)
        context = {"args": args, "out": out, "logs": out / "logs", "report": {"stages": {}}}
        with mock.patch.dict(os.environ, {"QE_TIMEOUT_MS": "5000"}):
            run_stage.stage_run(context)
        log = (out / "logs" / "run.log").read_text(encoding="utf-8", errors="replace")
        self.assertEqual(context["report"]["run_result"]["result"], "PASS", log[-3000:])


if __name__ == "__main__":
    unittest.main()
