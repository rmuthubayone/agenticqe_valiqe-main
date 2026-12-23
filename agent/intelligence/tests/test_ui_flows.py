"""
Screen flows in a real browser (TST-05): beyond test_ui_smoke.py, which opens
every screen, these drive what a person does on them:

- forms: a new project and a new application (Administration): wrong input
  names the field and saves nothing, right input saves and is listed;
- dialogs: the confirm dialog (archive a project) closed with Escape, with
  Cancel and with a click beside it changes nothing; confirmed, it changes;
- the link map (Application map > Links): pages shown, search finds one,
  picking it opens its panel;
- keyboard: Tab reaches the menu and a screen's primary button, Enter
  activates them, Escape closes a dialog, focus goes back to where it was;
- roles, with sign-in on: a Viewer's write buttons are disabled and an
  administration screen does not open; an administrator's do.

Every check also fails on a script error on the page (pageerror). Each class
runs its own throwaway server (temp repository, port 0); the Content-Security-
Policy of the screens' page is kept: readiness is html[data-ready="1"].
Skipped when Playwright (with Chromium) is not installed.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_ui_flows.py -v
"""

import json
import time
import re
import threading
import unittest
from pathlib import Path
import urllib.error
import urllib.request

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
READY_TIMEOUT_MS = 15000
SETTLE_MS = 300
MAX_TABS = 160               # Tab presses allowed to reach a control (the menu has many links)
NO_PERM = re.compile(r"\bno-perm\b")     # ui.js gateOne: a control the person's role does not allow

_pw = None
_browser = None


def setUpModule():
    global _pw, _browser
    if sync_playwright is None:
        return
    _pw = sync_playwright().start()
    _browser = _pw.chromium.launch()


def tearDownModule():
    if _browser:
        _browser.close()
    if _pw:
        _pw.stop()


def add_link_map_pages(crawl):
    """Four more pages of the one-page crawl make_repo writes, with the links between them
    (crawler page_summary.json): help is in every page's header and footer."""
    site = json.loads((crawl / "site.json").read_text(encoding="utf-8"))
    pages = [("shoes", "product"), ("hats", "product"), ("cart", "cart"), ("help", "help")]
    for folder, kind in pages:
        site.append({"url": f"https://demo.example.com/{folder}", "name": folder, "folder": folder,
                     "status": "crawled", "page_type": kind, "light": False})
        helpers.write(crawl / folder / "crawl_report.json", {"page": folder, "finished": True, "states": 1,
                                                             "page_type": kind,
                                                             "entry_url": f"https://demo.example.com/{folder}"})
    helpers.write(crawl / "site.json", site)
    helpers.write(crawl / "page_types.json", {
        "demo_home": {"name": "Home", "example": "https://demo.example.com/"},
        "product": {"name": "Product page", "example": "https://demo.example.com/shoes"},
        "cart": {"name": "Shopping cart", "example": "https://demo.example.com/cart"},
        "help": {"name": "Help", "example": "https://demo.example.com/help"}})
    links = {"home": ["shoes", "hats", "help"], "shoes": ["cart", "help"], "hats": ["shoes", "help"],
             "cart": ["home", "help"], "help": []}
    helpers.write(crawl / "page_summary.json", {f: {"links_to": t, "actions": {"ok": 1}} for f, t in links.items()})


class _BrowserCase(unittest.TestCase):
    """A throwaway server per class and a fresh browser context per test, with its page's script errors."""

    @classmethod
    def start_server(cls):
        cls.p = Platform(cls.paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def setUp(self):
        self.context = _browser.new_context()
        self.context.add_init_script("localStorage.setItem('qeip.app', 'demo')")
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"script error: {e}"))
        self.server_errors = []        # NEW-243: a server-side error (500; a 503 is a deliberate answer) inside a request is a failure, not only a log line
        self.page.on("response", lambda r: self.server_errors.append(f"{r.status} {r.url}") if r.status == 500 else None)
        self.loads = 0

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.server_errors, [], "no request answered with a server error")

    def open(self, route):
        """Load the screens' page afresh on a route (a new query each time: never a same-page hash change
        whose data-ready is still the last screen's) and wait until the screen has loaded."""
        self.loads += 1
        self.page.goto(f"{self.base}?visit={self.loads}{route}")
        self.wait_ready()

    def wait_ready(self):
        self.page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
        self.page.wait_for_timeout(SETTLE_MS)

    def no_script_errors(self):
        self.assertEqual(self.errors, [], "no script error on the page")

    def clear_toasts(self):
        self.page.evaluate("document.getElementById('toasts').replaceChildren()")

    def bad_toast(self):
        toast = self.page.locator("#toasts .toast.bad").last
        expect(toast).to_be_visible()
        return toast.inner_text()

    def focused(self, selector):
        return self.page.locator(f"{selector}:focus").count() == 1

    def tab_to(self, selector, key="Tab"):
        """Press Tab until the element matching selector has the focus; the number of presses, None if never."""
        for n in range(1, MAX_TABS + 1):
            self.page.keyboard.press(key)
            if self.focused(selector):
                return n
        return None


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ScreenFlowTests(_BrowserCase):
    """Sign-in off: forms, dialogs, the link map and the keyboard."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        _, crawl, _ = make_repo(cls.paths)
        add_link_map_pages(crawl)
        cls.start_server()

    # ---------------- forms ----------------

    def test_new_project_form(self):
        page = self.page
        before = {p["id"] for p in self.p.projects.list()}
        self.open("#/admin/projects")
        expect(page.locator("#page h1")).to_have_text("Projects")
        create = page.locator("#page [data-create]")

        create.click()                                       # no name
        self.assertIn("name: 2-60 characters", self.bad_toast(), "the error names the field")
        self.clear_toasts()
        page.fill("#page [data-name]", "x")                  # too short
        create.click()
        self.assertIn("name: 2-60 characters", self.bad_toast())
        self.clear_toasts()
        page.fill("#page [data-name]", "Default")            # the name of a project that exists
        create.click()
        self.assertIn("name: a project with that name exists", self.bad_toast())
        self.assertEqual({p["id"] for p in self.p.projects.list()}, before, "wrong input saves nothing")
        self.assertEqual(page.url.split("#", 1)[1], "/admin/projects", "and stays on the form")

        page.fill("#page [data-name]", "Flow Team")
        page.fill("#page [data-desc]", "made by the screen flow test")
        create.click()
        page.wait_for_url("**#/admin/projects/flow-team/frameworks")
        expect(page.locator("#page h1")).to_have_text("Flow Team")
        expect(page.locator("#toasts .toast.ok").last).to_have_text("Project created")
        self.assertEqual(self.p.projects.get("flow-team")["description"], "made by the screen flow test")

        self.open("#/admin/projects")
        row = page.locator("#page tbody tr", has_text="Flow Team")
        expect(row).to_have_count(1)
        expect(row.locator("a")).to_have_attribute("href", "#/admin/projects/flow-team")
        expect(row).to_contain_text("made by the screen flow test")
        self.no_script_errors()

    def test_new_application_form(self):
        page = self.page
        self.open("#/admin/apps")
        expect(page.locator("#page h1")).to_have_text("Applications & environments")
        name, url = page.locator('#page [data-n="app"]'), page.locator('#page [data-n="start_url"]')
        create = page.locator("#page [data-create]")

        name.fill("bad name!")
        url.fill("ftp://shop.example.com/")
        create.click()
        text = self.bad_toast()
        self.assertIn("app: letters, digits, - or _", text, "each wrong field is named")
        self.assertIn("start_url: an http(s) URL", text)
        self.clear_toasts()
        name.fill("demo")                                     # exists
        url.fill("https://shop.example.com/")
        create.click()
        self.assertIn("app: an application with this name exists", self.bad_toast())
        self.assertNotIn("bad name!", [a["app"] for a in self.p.apps.list(everything=True)])
        self.assertEqual(page.url.split("#", 1)[1], "/admin/apps", "wrong input stays on the form")

        name.fill("flow_shop")
        create.click()
        page.wait_for_url("**#/admin/apps/flow_shop")
        expect(page.locator("#page h1")).to_have_text("flow_shop")
        expect(page.locator("#toasts .toast.ok").last).to_have_text("flow_shop created")
        cfg = self.p.apps.raw_config("flow_shop")
        self.assertEqual(cfg["start_url"], "https://shop.example.com/")

        self.open("#/admin/apps")
        expect(page.locator("#page tbody tr", has_text="flow_shop")).to_have_count(1)
        expect(page.locator("#appSelect option", has_text="flow_shop")).to_have_count(1,
                                                                                     timeout=5000)
        self.no_script_errors()

    def test_new217_two_screens_selected_on_the_map_are_said_not_one_type(self):
        """The Application map: select two screens of one type, say they are not one type; the crawl settings keep
        it, and the map shows the crawl's types worked out again at once (never written into the crawl)."""
        page = self.page
        crawl = self.paths.agent / "input" / "pages" / "demo"
        reports = {f: crawl / f / "crawl_report.json" for f in ("shoes", "hats")}
        kept = {f: r.read_text(encoding="utf-8") for f, r in reports.items()}
        for folder, structure in (("shoes", ["s1", "s2"]), ("hats", ["h1", "h2"])):      # alike kinds, unlike names
            report = json.loads(kept[folder])
            report.update(label=f"demo_{folder}", page_signature=["button|button|form", "textbox|input|form"],
                          page_structure=structure)
            helpers.write(reports[folder], report)
        try:
            self.open("#/disc/map")
            card = lambda folder: page.locator(f'#page .pcardbox:has([data-pick="{folder}"])')
            expect(card("hats").locator("[data-typename]")).to_contain_text("Product page")
            expect(page.locator("#page [data-typefix]")).to_be_hidden()
            card("shoes").locator("[data-pick]").check()
            expect(page.locator("#page [data-typefix] [data-say='own']")).to_be_visible()   # one screen
            card("hats").locator("[data-pick]").check()
            expect(page.locator("#page [data-typefix]")).to_contain_text("2 screens selected")
            page.locator("#page [data-typefix] [data-say='apart']").click()
            expect(page.locator("#toasts .toast.ok").last).to_contain_text("Saved. Page types now", timeout=60000)
            expect(card("hats").locator("[data-typename]")).to_contain_text("(corrected)")
            expect(card("hats").locator("[data-typename]")).not_to_contain_text("Product page")
            expect(page.locator("#page [data-typefix]")).to_be_hidden()
            self.assertEqual(self.p.apps.raw_config("demo")["site"]["page_types"]["not_one_type"],
                             ["https://demo.example.com/shoes https://demo.example.com/hats"])
            self.no_script_errors()
        finally:          # as the other tests find it
            for folder, text in kept.items():
                reports[folder].write_text(text, encoding="utf-8")
            self.p.apps.save_config("demo", {"site.page_types.not_one_type": []})
            for file in self.paths.data.glob("**/page_types/*.json"):        # the corrected types kept
                file.unlink()

    def test_new201_page_type_corrections_are_entered_on_the_crawl_settings(self):
        """A person's checked corrections, what the page-type grouping learns from: two page addresses per line."""
        page = self.page
        self.open("#/admin/apps/demo")
        page.locator('#page details.form-group[data-group="Page types"] > summary').click()      # its group opened
        field = page.locator('#page .field[data-key="site.page_types.not_one_type"]')
        expect(field).to_contain_text("Pages that are not one type")
        box = field.locator("textarea")
        box.fill("/accounts/transfer /tools/rates\n/only-one-page")
        page.locator("#page [data-actions] [data-save]").click()
        self.assertIn("line 2 is not two page addresses", self.bad_toast(), "the wrong line is named")
        self.assertNotIn("not_one_type", (self.p.apps.raw_config("demo").get("site") or {}).get("page_types") or {})
        self.clear_toasts()
        box.fill("/accounts/transfer /tools/rates")
        page.locator("#page [data-actions] [data-save]").click()
        expect(page.locator("#toasts .toast.ok").last).to_have_text("Crawl settings saved")
        self.assertEqual(self.p.apps.raw_config("demo")["site"]["page_types"]["not_one_type"],
                         ["/accounts/transfer /tools/rates"])
        self.no_script_errors()
        self.p.apps.save_config("demo", {"site.page_types.not_one_type": []})       # as the other tests find it

    # ---------------- dialogs ----------------

    def test_confirm_dialog_changes_nothing_until_confirmed(self):
        page = self.page
        pid = self.p.projects.create("Archive Me", "to be archived", workspace=False)["id"]
        self.open(f"#/admin/projects/{pid}/general")
        archive = page.locator("#page [data-archive]")
        expect(archive).to_have_text("Archive")
        dialog = page.locator(".backdrop .dialog[role=dialog]")

        def ask():
            archive.click()
            expect(dialog).to_be_visible()
            expect(dialog).to_contain_text("Archive Archive Me? Its members can no longer open it.")

        def unchanged(how):
            expect(page.locator(".backdrop")).to_have_count(0)
            self.assertFalse(self.p.projects.get(pid).get("archived"), f"{how}: nothing changed")
            expect(archive).to_have_text("Archive")

        ask()
        page.keyboard.press("Escape")
        unchanged("Escape")
        ask()
        dialog.get_by_role("button", name="Cancel").click()
        unchanged("Cancel")
        ask()
        page.locator(".backdrop").click(position={"x": 5, "y": 5})
        unchanged("a click beside the dialog")

        ask()
        dialog.locator("[data-ok]").click()
        expect(page.locator(".backdrop")).to_have_count(0)
        expect(page.locator("#toasts .toast.ok").last).to_have_text("Project archived")
        expect(page.locator("#page h1 .badge")).to_have_text("archived")
        expect(archive).to_have_text("Restore")
        self.assertTrue(self.p.projects.get(pid)["archived"], "confirmed: archived")

        archive.click()                                       # restoring asks nothing
        expect(page.locator("#toasts .toast.ok").last).to_have_text("Project restored")
        expect(archive).to_have_text("Archive")
        self.assertFalse(self.p.projects.get(pid)["archived"])
        self.no_script_errors()

    # ---------------- the link map ----------------

    def test_link_map_shows_pages_search_and_panel(self):
        page = self.page
        self.open("#/disc/map")
        expect(page.locator("#page h1")).to_have_text("Application map")
        page.locator("#page [data-view=nav]").click()
        if page.locator("#page [data-links-as=map]").get_attribute("class") != "on":
            page.locator("#page [data-links-as=map]").click()
        canvas = page.locator("#page canvas.lm-main")
        expect(canvas).to_be_visible()
        expect(canvas).to_have_attribute("aria-label", "Map of the crawl's 5 pages as dots grouped by page type, "
                                         "joined by their links. The page list after the map has every page and its links.")
        expect(page.locator("#page .lm-bar .right")).to_have_text(
            "5 pages · 5 links (+ 4 header and footer links)")
        box = canvas.bounding_box()
        self.assertGreater(box["width"] * box["height"], 10000, "the map is drawn at a usable size")

        search = page.get_by_label("Find a page")
        results = page.locator("#page .lm-results")
        panel = page.locator("#page aside.lm-panel")
        search.fill("zzz")
        expect(results).to_be_visible()
        expect(results).to_have_text("No page matches")
        search.fill("shoe")
        expect(results.get_by_role("option")).to_have_count(1)
        expect(results.get_by_role("option")).to_contain_text("shoes")
        expect(search).to_have_attribute("aria-expanded", "true")
        search.fill("product")                                # a page type's name finds its pages
        expect(results.get_by_role("option")).to_have_count(2)

        search.fill("shoe")
        results.get_by_role("option", name="shoes").click()
        expect(results).to_be_hidden()
        expect(panel).to_be_visible()
        expect(panel.locator("h2")).to_have_text("shoes")
        expect(panel).to_contain_text("Product page")
        expect(panel).to_contain_text("https://demo.example.com/shoes")
        expect(panel).to_contain_text("Links to (1 + 1 header and footer)")
        expect(panel).to_contain_text("Linked from (2)")
        expect(panel.get_by_role("link", name="Open the page")).to_have_attribute("href", "#/disc/map/shoes")

        panel.get_by_role("button", name="cart").click()      # a linked page opens in the same panel
        expect(panel.locator("h2")).to_have_text("cart")
        panel.get_by_role("button", name="Close").click()
        expect(panel).to_be_hidden()

        search.fill("hat")                                    # the keyboard picks too: Down, Enter
        search.press("ArrowDown")
        search.press("Enter")
        expect(panel.locator("h2")).to_have_text("hats")
        self.no_script_errors()

    # ---------------- keyboard ----------------

    def test_tab_reaches_the_menu_and_the_primary_button_enter_activates(self):
        page = self.page
        self.open("#/admin/projects")
        self.assertIsNotNone(self.tab_to("#nav a"), "Tab reaches the main menu")
        href = page.evaluate("document.activeElement.getAttribute('href')")
        page.keyboard.press("Enter")
        page.wait_for_url(f"**{href}")
        self.wait_ready()
        expect(page.locator(f'#nav a[href="{href}"]')).to_have_attribute("aria-current", "page")

        self.open("#/admin/projects")
        self.assertIsNotNone(self.tab_to("#page [data-name]"), "Tab reaches the form")
        page.keyboard.type("Keyboard Team")
        self.assertIsNotNone(self.tab_to("#page [data-create]"), "Tab reaches the screen's primary button")
        self.assertIn("primary", page.locator("#page [data-create]").get_attribute("class"))
        page.keyboard.press("Enter")
        page.wait_for_url("**#/admin/projects/keyboard-team/frameworks")
        expect(page.locator("#page h1")).to_have_text("Keyboard Team")

        self.assertIsNotNone(self.tab_to("#nav .sec[data-sec=admin] > button"), "a menu section by keyboard")
        page.keyboard.press("Enter")
        expect(page.locator("#nav .sec[data-sec=admin]")).to_have_class(re.compile(r"\bclosed\b"))
        expect(page.locator("#nav .sec[data-sec=admin] > button")).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("Enter")
        expect(page.locator("#nav .sec[data-sec=admin] > button")).to_have_attribute("aria-expanded", "true")
        self.no_script_errors()

    def test_escape_closes_a_dialog_opened_by_keyboard(self):
        page = self.page
        pid = self.p.projects.create("Keyboard Archive", workspace=False)["id"]
        self.open(f"#/admin/projects/{pid}/general")
        self.assertIsNotNone(self.tab_to("#page [data-archive]"), "Tab reaches Archive")
        page.keyboard.press("Enter")
        dialog = page.locator(".backdrop .dialog[role=dialog]")
        expect(dialog).to_be_visible()
        self.assertTrue(self.focused(".dialog button"), "the dialog takes the focus")
        page.keyboard.press("Escape")
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertFalse(self.p.projects.get(pid).get("archived"))

        # Enter on the dialog's focused (first) button confirms
        archive = page.locator("#page [data-archive]")
        helpers.focus_when_ready(archive)
        page.keyboard.press("Enter")
        expect(dialog).to_be_visible()
        page.keyboard.press("Enter")
        expect(page.locator("#toasts .toast.ok").last).to_have_text("Project archived")
        self.assertTrue(self.p.projects.get(pid)["archived"])

        # the header's quick-start dialog: Enter opens it, Escape closes it
        self.assertIsNotNone(self.tab_to("header [data-quick=crawl]"), "Tab reaches Crawl in the header")
        page.keyboard.press("Enter")
        expect(dialog).to_contain_text("Start a crawl")
        page.keyboard.press("Escape")
        expect(page.locator(".backdrop")).to_have_count(0)
        self.no_script_errors()

    def test_focus_returns_to_the_opener_when_a_dialog_closes(self):
        """ui.js dialog() gives the focus back to the control that opened it when it closes (not to the page
        body, where a keyboard user would start again from the top)."""
        page = self.page
        pid = self.p.projects.create("Focus Back", workspace=False)["id"]
        self.open(f"#/admin/projects/{pid}/general")
        archive = page.locator("#page [data-archive]")
        helpers.focus_when_ready(archive)
        page.keyboard.press("Enter")
        expect(page.locator(".backdrop .dialog")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertTrue(self.focused("#page [data-archive]"), "Escape: focus back on Archive")
        self.no_script_errors()

    def test_tab_stays_inside_an_open_modal_dialog(self):
        """ui.js dialog() is aria-modal and keeps Tab inside it: Tab never moves on to the page behind."""
        page = self.page
        pid = self.p.projects.create("Focus Trap", workspace=False)["id"]
        self.open(f"#/admin/projects/{pid}/general")
        page.locator("#page [data-archive]").click()
        expect(page.locator(".backdrop .dialog")).to_be_visible()
        for _ in range(4):                                    # the dialog has two buttons
            page.keyboard.press("Tab")
            self.assertTrue(self.focused(".backdrop .dialog *"), "Tab stays inside the open dialog")
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class NewApplicationKpiTests(_BrowserCase):
    """KPI-D: an application with no crawl and no journeys shows what to do, not dashes and a 0."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.start_server()

    def test_no_crawl_and_no_journeys_say_so_with_a_link(self):
        self.open("#/ins/appkpi")
        crawl = self.page.locator("a[data-no-crawl]")
        self.assertEqual(crawl.count(), 2, "the states and the coverage cards")
        self.assertIn("Crawl this application", crawl.first.inner_text())
        self.assertEqual(crawl.first.get_attribute("href"), "#/disc/crawl")
        flows = self.page.locator("a[data-no-journeys]")
        self.assertIn("No journeys defined", flows.inner_text())
        self.assertNotRegex(flows.inner_text(), r"(?m)^0$")
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class SnapshotKpiTests(_BrowserCase):
    """NEW-200: a route state on a snapshot a test run saved is said to be one, not a page of an older crawl."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        _, crawl, _ = make_repo(cls.paths)
        helpers.write(crawl / "captured-buy-2" / "crawl_report.json", {
            "page": "captured-buy-2", "finished": True, "entry_url": "https://demo.example.com/",
            "captured": {"test": "buy", "step": "2"}})
        helpers.write(cls.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 2, "page": "captured-buy-2", "n": 1, "scan": "y"}]})
        cls.start_server()

    def test_the_coverage_rows_say_test_run_snapshot(self):
        self.open("#/ins/appkpi/coverage")
        row = self.page.locator("#page tr", has_text="captured-buy-2")
        expect(row).to_contain_text("test-run snapshot")
        expect(row).not_to_contain_text("not in this crawl")
        expect(self.page.locator("#page")).not_to_contain_text("routes point to an older crawl")
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class KeywordCatalogLayoutTests(_BrowserCase):
    """KWC-B: a keyword picked low in a long list shows its detail beside it, in view."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        body = "".join("Do Thing %02d" % n + chr(10) + "    [Documentation]    Keyword number %d." % n + chr(10)
                       + "    No Operation" + chr(10) * 2 for n in range(80))
        helpers.write(cls.paths.repo / "Resources" / "Web" / "Big.resource", "*** Keywords ***" + chr(10) + body)
        cls.start_server()

    def test_detail_stays_in_view_for_a_keyword_lower_in_the_list(self):
        self.open("#/asb/keywords")
        rows = self.page.locator("tr[data-id]")
        self.assertGreaterEqual(rows.count(), 80)
        last = rows.nth(rows.count() - 1)
        last.scroll_into_view_if_needed()
        last.locator("a[data-pick]").click()
        self.page.wait_for_timeout(SETTLE_MS)
        detail = self.page.locator("[data-detail]")
        self.assertIn("Do Thing 79", detail.inner_text())
        box = detail.bounding_box()
        view = self.page.viewport_size
        self.assertGreater(self.page.evaluate("window.scrollY"), 500, "the page really is scrolled low")
        self.assertTrue(box["y"] >= -1 and box["y"] < view["height"] - 40, f"the detail is in view: {box}")
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class RouteIdTests(_BrowserCase):
    """BUG-88: the router decodes the address once; an id with an encoded "/", "?" or "%", a space or a
    non-ASCII letter reaches the view intact (the request it makes names exactly that id, encoded once)."""

    IDS = ["a/b", "a?b=c", "a%b", "100%25", "two words", "café 日本", "x/y?z%w &q#"]
    # (address with {e} for the id, what the view's request must contain)
    ROUTES = [("#/build/cases/{e}", "/api/testcases/{e}"), ("#/disc/crawl/{e}", "/api/jobs/{e}"),
              ("#/disc/map/{e}", "/page/{e}"), ("#/asb/scenario/{e}", "/scenarios/{e}"),
              ("#/build/builds/compare/job1/{e}", "/compare?test={e}"),
              ("#/admin/projects/{e}", "/api/projects/{e}")]
    WAIT_S = 30

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cls.start_server()

    def requests_of(self, route, wanted):
        """The URLs a fresh page requests after opening the route, until one names `wanted` (the screen need not
        finish: what is checked is the id the view sent). A page of its own each time: no earlier screen's
        pending request can hold this one back."""
        page = self.context.new_page()
        seen = []
        page.on("request", lambda r: seen.append(r.url))
        self.loads += 1
        page.goto(f"{self.base}?visit={self.loads}{route}")
        for _ in range(self.WAIT_S * 4):
            if any(wanted in u for u in seen):
                break
            page.wait_for_timeout(250)
        page.close()
        return seen

    def test_an_id_reaches_the_view_intact_once_decoded(self):
        from urllib.parse import quote
        for route, api_part in self.ROUTES:
            for ident in self.IDS:
                with self.subTest(route=route, id=ident):
                    enc = quote(ident, safe="-_.!~*'()")           # JavaScript's encodeURIComponent
                    wanted = api_part.format(e=enc)
                    seen = self.requests_of(route.format(e=enc), wanted)
                    self.assertTrue(any(wanted in u for u in seen),
                                    f"a request names {wanted}; saw {[u for u in seen if '/api/' in u][-6:]}")
                    self.assertFalse(any(api_part.format(e=quote(enc, safe="")) in u for u in seen), "never encoded twice")

    def test_a_stray_percent_sign_does_not_break_the_screen(self):
        self.open("#/build/cases/50%")
        self.assertEqual(self.errors, [])

    def test_the_special_routes_still_open(self):
        self.open("#/help")
        self.assertEqual(self.page.locator("#crumb").inner_text().strip(), "Help")
        self.open("#/start")
        self.assertEqual(self.page.locator("#crumb").inner_text().strip(), "Getting started")
        self.open("#/file?path=a%2Fb.txt")
        self.assertEqual(self.page.locator("#crumb").inner_text().strip(), "File")
        self.open("#/nothing/here")
        self.assertIn("Screen not found", self.page.locator("#page").inner_text())
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class RoleTests(_BrowserCase):
    """Sign-in on: a platform administrator (ann) and a Viewer (vic) of the Default project."""

    ADMIN = ("ann", "a long secret 1")
    VIEWER = ("vic", "vic own pass 1")

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()
        admin = cls.call("/api/users", "POST", {"name": cls.ADMIN[0], "password": cls.ADMIN[1]})[2]
        cookie = admin.split(";")[0]
        status, body, _ = cls.call("/api/users", "POST", {"name": "vic", "password": "first pass 1",
                                                          "project": "default", "role": "viewer"}, cookie)
        assert status == 200, body
        vic = cls.call("/api/login", "POST", {"name": "vic", "password": "first pass 1"})[2].split(";")[0]
        status, body, _ = cls.call("/api/account/password", "POST", {"current": "first pass 1",
                                                                     "password": cls.VIEWER[1]}, vic)
        assert status == 200, body

    @classmethod
    def call(cls, path, method="GET", body=None, cookie=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-Requested-With": "test"}
        if data:
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(cls.base.rstrip("/") + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read()), resp.headers.get("Set-Cookie")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read()), None

    def sign_in(self, name, password):
        page = self.page
        page.goto(self.base)
        form = page.locator("form[data-signin]")
        expect(form).to_be_visible()
        self.assertTrue(self.focused("form[data-signin] [data-n]"), "the name field has the focus")
        form.locator("[data-n]").fill(name)
        form.locator("[data-pw]").fill(password)
        form.get_by_role("button", name="Sign in").click()
        self.wait_ready()
        expect(page.locator("form[data-signin]")).to_have_count(0)

    def quick_buttons(self):
        return [self.page.locator(f"header [data-quick={k}]") for k in ("crawl", "build", "run")]

    def test_a_wrong_password_is_refused_on_the_sign_in_screen(self):
        page = self.page
        page.goto(self.base)
        form = page.locator("form[data-signin]")
        form.locator("[data-n]").fill("vic")
        form.locator("[data-pw]").fill("not my password")
        form.get_by_role("button", name="Sign in").click()
        expect(page.locator("form[data-signin] .note.bad")).to_be_visible()
        expect(page.locator("#nav a")).to_have_count(0)
        self.no_script_errors()

    def test_a_viewer_reads_but_writes_nothing(self):
        page = self.page
        self.sign_in(*self.VIEWER)
        for button in self.quick_buttons():
            expect(button).to_be_disabled()
            expect(button).to_have_class(NO_PERM)
            expect(button).to_have_attribute("title", re.compile(r"^Your role does not allow this \(needs "))
        expect(page.locator("#nav .sec[data-sec=admin]")).to_have_count(0, timeout=1000)
        expect(page.locator("#nav .sec[data-sec=disc]")).to_have_count(1)

        self.open("#/disc/recorder")
        expect(page.locator("#page h1")).to_have_text("Recorder")
        start = page.locator("#page [data-start]")
        expect(start).to_be_disabled()
        expect(start).to_have_class(NO_PERM)

        for route, name in (("#/admin/users", "Users"), ("#/admin/projects", "Projects"),
                            ("#/admin/settings", "Platform settings")):
            with self.subTest(route=route):
                self.open(route)
                expect(page.locator("#page h1")).to_have_text(name)
                expect(page.locator("#page .note")).to_contain_text("does not open this screen")
                expect(page.locator("#page table")).to_have_count(0)
        self.no_script_errors()

    def test_an_administrator_opens_the_administration(self):
        page = self.page
        self.sign_in(*self.ADMIN)
        for button in self.quick_buttons():
            expect(button).to_be_enabled()
            expect(button).not_to_have_class(NO_PERM)
        expect(page.locator("#nav .sec[data-sec=admin]")).to_have_count(1)

        self.open("#/admin/users")
        expect(page.locator("#page h1")).to_have_text("Users")
        expect(page.locator("#page")).not_to_contain_text("does not open this screen")
        expect(page.locator("#page tbody tr", has_text="vic")).to_have_count(1)
        self.open("#/admin/projects")
        expect(page.locator("#page tbody tr", has_text="Default")).to_have_count(1)
        expect(page.locator("#page [data-create]")).to_be_enabled()
        self.open("#/disc/recorder")
        expect(page.locator("#page [data-start]")).to_be_enabled()
        self.no_script_errors()

    def test_usr_b_the_administrator_right_changes_only_after_a_question(self):
        """USR-B: ticking a person's administrator box asks first, and Cancel puts the tick back with nothing
        changed; your own row offers 'Change password', another person's 'Reset password'."""
        page = self.page
        self.sign_in(*self.ADMIN)
        self.open("#/admin/users")
        expect(page.locator('#page button[data-pw="ann"]')).to_have_text("Change password")
        expect(page.locator('#page button[data-pw="vic"]')).to_have_text("Reset password")
        tick = page.locator('#page input[data-admin="vic"]')
        expect(tick).not_to_be_checked()
        tick.click()
        ok = page.locator("[data-ok]", has_text="Make administrator")
        expect(ok).to_be_visible()
        page.locator("[data-close]", has_text="Cancel").last.click()
        expect(ok).to_have_count(0)
        expect(page.locator('#page input[data-admin="vic"]')).not_to_be_checked()
        self.open("#/admin/users")                  # nothing was saved
        expect(page.locator('#page input[data-admin="vic"]')).not_to_be_checked()
        self.no_script_errors()

    def test_usr_c_sign_out_everywhere_asks_first_and_says_tokens_stay(self):
        """USR-C: 'Sign out everywhere' on a person's row asks first (Cancel ends nothing); the question says access
        tokens are not signed out; Sign out ends it, audited; the menu offers it for one's own account."""
        page = self.page
        self.sign_in(*self.ADMIN)
        self.open("#/admin/users")
        expect(page.locator("#page th", has_text="Signed in now / last active")).to_have_count(1)
        page.locator('#page button[data-signoutall="vic"]').click()
        ok = page.locator("[data-ok]", has_text="Sign out everywhere")
        expect(ok).to_be_visible()
        expect(page.locator(".dialog")).to_contain_text("Access tokens")
        expect(page.locator(".dialog")).to_contain_text("not signed out")
        page.locator("[data-close]", has_text="Cancel").last.click()
        expect(ok).to_have_count(0)
        self.assertEqual(self.p.store.rows("audit", {"action": "signed_out_everywhere"}), [], "Cancel ended nothing")
        page.locator('#page button[data-signoutall="vic"]').click()
        ok.click()
        expect(page.locator(".toast", has_text="Signed out everywhere")).to_be_visible()
        rows = self.p.store.rows("audit", {"action": "signed_out_everywhere"})
        self.assertEqual([r["target"] for r in rows], ["vic"])
        page.locator("[data-me]").click()
        expect(page.locator("[data-signout-all]")).to_be_visible()
        self.no_script_errors()

    def failed_run(self):
        """A run that failed, with a log: the command and the raw lines a person who only runs does not see."""
        import tempfile
        log = Path(tempfile.mkdtemp()) / "job.log"
        log.write_text("RAW-LOG-LINE internal detail\n» Running checkout\n"
                       "!! failed [run] Step 3 could not click Pay. What to do: fix the locator. Evidence: shot.png\n",
                       encoding="utf-8")
        store = self.p.store
        job = store.create_job("run", app="demo", title="Checkout run", command=["runner", "--secret-flag"],
                               params={"tests": "all"}, log_path=log)
        store.update_job(job, status="FAILED", started_at=time.time() - 30, ended_at=time.time() - 5, exit_code=2)
        return job

    def test_a_role_that_only_runs_sees_a_plain_job_page(self):
        """FEA-12: the permissions decide: the person who only reads and runs gets status, results and a plain error
        summary, not the command, the exit code or the raw log; a person who writes test cases keeps them."""
        page = self.page
        job = self.failed_run()
        self.sign_in(*self.VIEWER)
        self.open(f"#/exec/runs/{job}")
        expect(page.locator("#page [data-plain-error]")).to_contain_text("The job ended with an error")
        expect(page.locator("#page [data-plain-error]")).to_contain_text("Step 3 could not click Pay")
        expect(page.locator("#page [data-plain-error]")).not_to_contain_text("Evidence")
        expect(page.locator("#page [data-tech]")).to_have_count(0)
        expect(page.locator("#page [data-log]")).to_have_count(0)
        body = page.locator("#page").inner_text()
        for hidden in ("runner --secret-flag", "RAW-LOG-LINE", "Exit code"):
            self.assertNotIn(hidden, body)
        self.sign_out()
        self.sign_in(*self.ADMIN)
        self.open(f"#/exec/runs/{job}")
        expect(page.locator("#page [data-tech]")).to_have_count(1)
        expect(page.locator("#page [data-log]")).to_have_count(1)
        expect(page.locator("#page [data-log]")).to_contain_text("Running checkout")
        self.no_script_errors()

    def sign_out(self):
        self.page.evaluate("fetch('/api/logout', { method: 'POST', headers: { 'X-Requested-With': 'VALIQE' } })")
        self.page.wait_for_timeout(300)

    def test_approvals_is_in_the_menu_and_open_to_the_administrator_only(self):
        """NEW-167: a test engineer has no Approvals in the menu and the direct address says the role does not open
        it; the administrator sees it and its screen."""
        admin = self.call("/api/login", "POST", {"name": self.ADMIN[0], "password": self.ADMIN[1]})[2].split(";")[0]
        status, body, _ = self.call("/api/users", "POST", {"name": "tom", "password": "first pass 1", "project": "default",
                                                           "role": "test_engineer"}, admin)
        self.assertEqual(status, 200, body)
        tom = self.call("/api/login", "POST", {"name": "tom", "password": "first pass 1"})[2].split(";")[0]
        self.assertEqual(self.call("/api/account/password", "POST", {"current": "first pass 1", "password": "tom own pass 1"}, tom)[0], 200)
        page = self.page
        self.sign_in("tom", "tom own pass 1")
        self.assertEqual(page.locator("#nav a", has_text="Approvals").count(), 0)
        self.open("#/exec/approvals")
        expect(page.locator("#page .note")).to_contain_text("does not open this screen")
        self.sign_out()
        self.sign_in(*self.ADMIN)
        self.assertEqual(page.locator("#nav a", has_text="Approvals").count(), 1)
        self.open("#/exec/approvals")
        expect(page.locator("#page h1")).to_have_text("Approvals")
        self.no_script_errors()

    def test_each_role_lands_on_its_screen_and_the_next_step_is_on_the_getting_started_screen(self):
        """ARC-47: signed in as two roles: the administrator lands on the usual start (the guide), the viewer on the
        first screen its permissions allow; the getting-started screen shows the next-step card to a person who sees
        the portfolio."""
        page = self.page
        self.sign_in(*self.ADMIN)
        self.assertNotIn("#/ins/reports", page.url, "a person who builds lands on the usual start, not a reader's screen")
        self.open("#/cc/portfolio")
        on_home = page.locator("#page [data-next-step]").count()       # the home screen's card (none once all is done)
        self.open("#/start")
        expect(page.locator("#page ol.setup")).to_be_visible()
        self.assertEqual(page.locator("#page [data-next-step]").count(), on_home,
                         "the getting-started screen shows the same next-step card as the home screen")
        self.assertEqual(on_home, 1, "the test repository's application has a next step")
        self.sign_out()
        self.sign_in(*self.VIEWER)
        self.assertIn("#/ins/reports", page.url, "a person who only reads lands on the first screen it may read")
        self.open("#/start")
        expect(page.locator("#page ol.setup")).to_be_visible()
        self.no_script_errors()


def contrast(a, b):
    """WCAG contrast ratio of two "rgb(r, g, b)" / "rgba(...)" colours (alpha ignored: both are opaque here)."""
    def lum(text):
        r, g, b = [int(float(x)) / 255 for x in re.findall(r"[\d.]+", text)[:3]]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


# The focused element's outline colour and width, and the first opaque background behind it.
FOCUS_STYLE = """() => {
  const el = document.activeElement, s = getComputedStyle(el);
  let n = el, bg = "rgb(255, 255, 255)";
  while (n && n.nodeType === 1) {
    const c = getComputedStyle(n).backgroundColor;
    if (c && c !== "transparent" && !/rgba\\(.*,\\s*0\\)$/.test(c)) { bg = c; break; }
    n = n.parentElement;
  }
  return { outline: s.outlineColor, width: parseFloat(s.outlineWidth), style: s.outlineStyle, bg };
}"""


# The first visible element's text colour and the first opaque background behind it.
TEXT_COLOURS = """(selector) => {
  const el = [...document.querySelectorAll(selector)].find((e) => e.offsetParent && e.textContent.trim());
  if (!el) return null;
  let n = el, bg = "rgb(255, 255, 255)";
  while (n && n.nodeType === 1) {
    const c = getComputedStyle(n).backgroundColor;
    if (c && c !== "transparent" && !/rgba\\(.*,\\s*0\\)$/.test(c)) { bg = c; break; }
    n = n.parentElement;
  }
  return { colour: getComputedStyle(el).color, bg };
}"""


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ShellTests(_BrowserCase):
    """The shell around every screen (UX-02..11): menu words, help, the getting-started guide, the search,
    sortable and paged lists kept in the address, confirmations, dates and messages, focus, dialogs, narrow screens."""

    RUNS = 105                    # more than the newest 100 a history loads first

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()
        store = cls.p.store
        now = __import__("time").time()
        cls.jobs = []
        for i in range(cls.RUNS):
            j = store.create_job("run", app="demo", title=f"Run {chr(65 + i % 26)}{i:03d}", command=["runner", "--all"],
                                 params={"tests": "all"})
            store.update_job(j, status="DONE", started_at=now - 9000 + i * 60, ended_at=now - 9000 + i * 60 + 30,
                             exit_code=0)
            cls.jobs.append(j)
        cls.running = store.create_job("run", app="demo", title="Long run", command=["runner"], params={"tests": "all"})
        store.update_job(cls.running, status="RUNNING", started_at=now - 5)

    def go_by_menu(self, href, heading):
        """A click on a menu link; done when the address and the new screen's heading show it and it has loaded
        (data-ready alone may still be the last screen's for a moment)."""
        self.page.locator(f'#nav a[href="{href}"]').click()
        self.page.wait_for_url(f"**{href}")
        expect(self.page.locator("#page h1")).to_have_text(heading)
        self.wait_ready()

    def module(self, path, expr):
        """A value from one of the screens' modules (a dynamic import: the page's content policy allows its own)."""
        return self.page.evaluate(f"async () => {{ const m = await import('{path}'); return {expr}; }}")

    # UX-02
    def test_the_menu_and_unbuilt_screens_show_no_planning_words(self):
        page = self.page
        self.open("#/bpi/intake")                    # a screen not built yet: its placeholder
        nav, screen = page.locator("#nav").inner_text(), page.locator("#page").inner_text()
        for text in (nav, screen):
            self.assertIsNone(re.search(r"\b(MVP|P1|P2|Not set)\b", text), text[:200])
        self.assertNotIn("plan item", screen)
        self.assertIsNone(re.search(r"\b4\.\d+\.\d+\b", screen), "no plan numbers")
        expect(page.locator("#page .ph .pri")).to_have_text("Coming")
        self.no_script_errors()

    # UX-03
    def test_help_is_plain_and_a_jobs_exit_code_and_command_are_behind_details(self):
        page = self.page
        self.open("#/help")
        text = page.locator("#page").inner_text()
        for word in (".py", "QE_AGENT", "CLI flag", "env var", "orchestrator"):
            self.assertNotIn(word, text)
        self.assertIn("your project's framework", text)      # NEW-207: no screen names a framework family
        for family in ("Playwright", "Robot Framework", "pytest"):
            self.assertNotIn(family, text)
        self.open(f"#/exec/runs/{self.jobs[0]}")
        tech = page.locator("#page details[data-tech]")
        expect(tech).to_have_count(1)
        self.assertFalse(tech.evaluate("d => d.open"))
        expect(tech.get_by_text("Exit code")).to_be_hidden()
        expect(tech.get_by_text("runner --all")).to_be_hidden()
        tech.locator("summary").click()
        expect(tech.get_by_text("Exit code")).to_be_visible()
        expect(tech).to_contain_text("(ended normally)")
        expect(tech.get_by_text("runner --all")).to_be_visible()
        self.no_script_errors()

    # UX-03
    def test_administrator_screens_say_plainly_how_settings_apply_with_the_technical_side_behind_details(self):
        page = self.page
        params = [
            {"key": "depth", "label": "Depth", "type": "int", "route": "cli", "applied": True, "overridden": True,
             "default": 3, "value": 5, "target": "--max-depth"},
            {"key": "wait", "label": "Wait", "type": "int", "route": "env", "applied": True, "overridden": False,
             "default": 10, "value": 10, "target": "QE_WAIT_SECONDS"},
            {"key": "words", "label": "Words", "type": "str", "route": "module", "applied": False,
             "overridden": False, "default": "", "value": "", "target": "crawler_tool.py:WORDS"}]
        activity = {"activity": "supervise", "about": "checks a build (supervisor_tool.py)", "use": "local",
                    "escalate_to": None, "local_model": "qwen", "local_source": "model_config.json local.model",
                    "claude_model": None, "installed": True}
        routing = {"file": "agent/model_config.json", "exists": True, "warnings": [], "activities": [activity],
                   "claude": {"found": True, "cli": "C:/tools/claude.exe", "model": "sonnet", "use_api_key": False,
                              "api_key_set": True}}
        agents = {"agents": [{"id": "crawler", "name": "Crawler", "file": "agent/src/crawler_tool.py",
                              "about": "Crawls the application.", "warnings": [], "backend": None,
                              "uses_model": False, "params": params}], "routing": routing}
        models = {"routing": routing, "note": "Values in effect for the next job: agent/model_config.json.",
                  "probes": [],
                  "ollama": {"reachable": False, "base": "http://127.0.0.1:0", "error": "", "installed": [],
                             "running": []}}
        page.route(re.compile(r".*/api/agents$"), lambda r: r.fulfill(json=agents))
        page.route(re.compile(r".*/api/models$"), lambda r: r.fulfill(json=models))
        developer = (".py", "CLI", "env var", "--max-depth", "QE_WAIT", "model_backend", "apply_overrides", "--fresh",
                     "model_config")

        self.open("#/admin/agents/crawler")
        shown = page.locator("#page").inner_text()                       # Details folded: its text is not shown
        for word in developer:
            self.assertNotIn(word, shown)
        self.assertIn("A change applies when the next job starts", shown)
        expect(page.locator('#page .field[data-key="words"] .badge')).to_have_text("saved – not used yet")
        expect(page.locator('#page .field[data-key="depth"] .badge')).to_have_text("changed")
        tech = page.locator("#page details[data-tech]").last
        self.assertFalse(tech.evaluate("d => d.open"))
        tech.locator("summary").click()
        expect(tech).to_contain_text("agent/src/crawler_tool.py")
        expect(tech.locator("tr", has_text="Depth")).to_contain_text("an option of the agent's command")
        expect(tech.locator("tr", has_text="Depth")).to_contain_text("--max-depth")
        expect(tech.locator("tr", has_text="Wait")).to_contain_text("a setting of the agent's environment")
        expect(tech.locator("tr", has_text="Words")).to_contain_text("saved, not read by the agent yet")

        for route in ("#/admin/agents/routing", "#/admin/models"):
            self.open(route)
            shown = page.locator("#page").inner_text()
            for word in developer:
                self.assertNotIn(word, shown, route)
        self.assertIn("Claude Code ready", shown)
        page.locator("#page details[data-tech] summary").first.click()
        details = page.locator("#page details[data-tech]").first
        expect(details).to_contain_text("agent/model_config.json")
        expect(details.locator("tr", has_text="supervise")).to_contain_text("supervisor_tool.py")
        expect(details.locator("tr", has_text="supervise")).to_contain_text("model_config.json local.model")
        expect(page.locator("#page")).to_contain_text("checks a build")
        self.no_script_errors()

    def test_script_builder_and_locator_health_name_no_one_framework_file(self):
        """The single-framework scripts screen writes into its framework, whatever its kind: no screen text names a .robot file;
        the locator health names a page, not its Robot resource file."""
        for path in ("/js/views/scenarios.js", "/js/views/elements.js"):
            with urllib.request.urlopen(f"{self.base}{path.lstrip('/')}") as r:
                source = r.read().decode("utf-8")
            texts = [line for line in source.splitlines() if not line.lstrip().startswith("//")]
            self.assertFalse([t for t in texts if ".robot file" in t or ".resource?" in t or ".resource</b>" in t],
                             path)

    def test_the_next_step_for_the_active_application_and_where_a_role_lands(self):
        """FEA-09: the home screen names the next step from what the application has; a person lands on the first
        screen their permissions allow, read from the permissions and never from a role's name."""
        self.open("#/start")
        nxt = lambda a: self.module("/js/views/start.js", f"(m.nextStepFor({a}) || {{}}).title")
        self.assertEqual(nxt("{ crawl: null, tests: { total: 0 } }"), "Crawl the application")
        self.assertEqual(nxt("{ crawl: {}, tests: { total: 0 } }"), "Add or record test cases")
        self.assertEqual(nxt("{ crawl: {}, tests: { total: 3, built: 0 } }"), "Build the automated tests")
        self.assertEqual(nxt("{ crawl: {}, tests: { total: 3, built: 3, run: 0 } }"), "Run the tests")
        self.assertIsNone(self.module("/js/views/start.js", "m.nextStepFor({ crawl: {}, tests: { total: 3, built: 3, run: 3 } })"))
        card = self.module("/js/views/start.js", "m.nextStepCard({ app: 'shop', crawl: null, tests: { total: 0 } })")
        self.assertIn("Next step for shop: Crawl the application", card)
        land = lambda perms: self.module("/js/nav.js", f"m.landingRoute((p) => {json.dumps(perms)}.includes(p))")
        self.assertIsNone(land(["build.cases", "exec.run", "ins.view"]), "a person who writes tests: the usual start")
        self.assertEqual(land(["exec.view", "exec.run", "build.run"]), "#/exec/runs", "a tester lands on the runs")
        self.assertIsNone(land(["exec.run"]), "starting runs without seeing them: not the runs, which would refuse them")
        self.assertEqual(land(["exec.view", "ins.view", "build.view"]), "#/ins/reports")
        self.assertEqual(land(["exec.view"]), "#/exec/results")
        self.assertEqual(land(["asb.view", "asb.run", "asb.scenario", "exec.logs"]), "#/asb/scenario",
                         "a role of the Scenario Builder only lands on its scenarios, not the crawl-and-build guide")
        self.assertEqual(land(["asb.view", "exec.view", "exec.run"]), "#/exec/runs", "a tester who also runs tests: the runs")
        self.assertIsNone(land([]))
        self.no_script_errors()

    def test_the_keywords_screen_is_not_in_the_sidebar_and_still_opens_by_link(self):
        # owner 27 Nov (KWC-A): Keywords (with Keyword usage) hidden like Insights and Flakiness
        self.open("#/start")
        shown = self.module("/js/nav.js", "m.sidebarNav().flatMap((s) => s.items.map((i) => s.id + '/' + i.id))")
        self.assertNotIn("asb/keywords", shown)
        self.assertNotIn("asb/usage", shown)
        self.assertIn("asb/scenario", shown, "the rest of the Scenario Builder stays")
        self.assertEqual([i for i in shown if i.startswith("asb/")],
                         ["asb/dash", "asb/scenario", "asb/runs", "asb/dupscen", "asb/fields"],
                         "owner 9 Dec: the dashboard first")
        self.assertEqual([i for i in shown if i.startswith("config/")], ["config/myfw"],
                         "owner 9 Dec: My frameworks under Configuration, at the bottom")
        self.assertEqual(shown[-1], "config/myfw")
        self.assertTrue(self.module("/js/nav.js", "!!m.findItem('asb', 'keywords')"), "its links still open it")
        self.no_script_errors()

    def test_the_duplicate_scenario_checker_is_left_out_for_an_executor_and_a_persona(self):
        # owner 9 Dec: only those who keep scenarios see it (no asb.scenario: Executor; a persona's users: none)
        self.open("#/start")
        ids = lambda call: self.module("/js/nav.js", f"{call}.flatMap((s) => s.items.map((i) => s.id + '/' + i.id))")
        keeper = ids("m.sidebarNav((p) => true)")
        executor = ids("m.sidebarNav((p) => p !== 'asb.scenario' && p !== 'asb.fields')")
        persona = ids("m.sidebarNav((p) => true, true)")
        self.assertIn("asb/dupscen", keeper)
        self.assertNotIn("asb/dupscen", executor)
        self.assertNotIn("asb/dupscen", persona)
        self.assertIn("asb/runs", executor, "the rest of the Scenario Builder stays")
        self.assertIn("asb/runs", persona)
        self.no_script_errors()

    def test_the_lists_more_fields_are_only_the_values_a_person_gives(self):
        # owner 10 Dec: no value linked from a step, none a step makes during the run, no secret; the Test data
        # tab's own list (every value the steps read that is no column yet) stays as it was
        self.open("#/start")
        flow = ("{ steps: [{ Produces: 'Order Id, Receipt' }], needs: ["
                "{ Kind: 'data', Item: 'Store', From: 'test data sheet', Now: '12' },"
                "{ Kind: 'data', Item: 'Colour', From: 'test data sheet', Now: '' },"
                "{ Kind: 'data', Item: 'Kept', From: 'test data sheet', Now: 'x' },"
                "{ Kind: 'data', Item: 'Region', From: 'common data', Now: 'EU' },"
                "{ Kind: 'data', Item: 'Sales Order', From: 'step data (from step a1)', Now: '{{a1.Order Id}}' },"
                "{ Kind: 'data', Item: 'Delivery', From: 'from step a2', Now: '<a2.Delivery>' },"
                "{ Kind: 'data', Item: 'Receipt', From: 'test data sheet', Now: 'R1' },"
                "{ Kind: 'data', Item: 'Card Number', From: 'test data sheet', Now: '***' },"
                "{ Kind: 'argument', Item: 'Speed', From: '', Now: '1' }] }")
        names = lambda opts: self.module("/js/views/e2e/testdata.js",      # noqa: E731
                                         f"[...m.missingFields({flow}, [{{ name: 'Kept' }}]{opts}).keys()]")
        self.assertEqual(names(", { typed: true }"), ["Store", "Colour"])
        self.assertEqual(names(""), ["Store", "Colour", "Sales Order", "Delivery", "Receipt", "Card Number"])
        self.no_script_errors()

    # UX-33
    def test_menu_is_ordered_by_use_with_no_plan_numbers_and_the_first_hour_steps_link_to_real_screens(self):
        self.open("#/start")
        src = (helpers.PLATFORM / "ui" / "js" / "nav.js").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\bplan:|\b4\.\d+\.\d+\b|GAP-\d+", src), "no plan number in the menu's data")
        order = self.module("/js/nav.js", "m.NAV.map((s) => s.id)")
        use = ["disc", "build", "exec", "asb"]
        self.assertEqual([i for i in order if i in use], use, "discover, build, run: the order a person works in")
        self.assertLess(order.index("exec"), order.index("admin"))
        steps = self.module("/js/views/start.js", "m.setupSteps({ apps: [], card: {}, projects: [] }, 0)"
                            ".map((s) => [s.title, s.actions.map((a) => a[0])])")
        self.assertGreaterEqual(len(steps), 4)
        self.assertLessEqual(len(steps), 7)
        for _title, hrefs in steps:
            for href in hrefs:
                sec, item = (href[2:].split("/") + [None])[:2]
                self.assertTrue(self.module("/js/nav.js", f"!!m.findItem({sec!r}, {item!r})"), href)
        self.open("#/start")
        self.page.wait_for_selector("#page .setup-step")
        for a in self.page.locator("#page .setup-step a").all():
            self.assertTrue(a.get_attribute("href").startswith("#/"))
        self.no_script_errors()

    # UX-04
    def test_getting_started_shows_the_path_and_the_next_step(self):
        page = self.page
        self.open("#/help")
        empty = self.module("/js/views/start.js", "m.setupSteps({ apps: [], card: {}, projects: [] }, 0)"
                            ".map((s) => [s.id, s.state])")
        self.assertEqual(empty, [["project", "optional"], ["app", "now"], ["crawl", "todo"], ["cases", "todo"],
                                 ["build", "todo"], ["run", "todo"], ["results", "todo"]])
        crawled = self.module("/js/views/start.js", "m.setupSteps({ apps: [{ app: 'a' }], app: 'a', projects: [],"
                              " card: { crawl: { status: 'DONE', at: 1 } } }, 0).map((s) => s.state)")
        self.assertEqual(crawled[:4], ["optional", "done", "done", "now"], "test cases are next after a crawl")
        self.assertFalse(self.module("/js/views/start.js", "m.pathFinished({ apps: [], card: {} })"))

        self.open("#/start")
        steps = page.locator("#page ol.setup > li.setup-step")
        expect(steps).to_have_count(7)
        expect(page.locator('#page li[aria-current="step"]')).to_have_count(1)
        self.assertEqual([steps.nth(i).locator("h2").inner_text() for i in range(7)],
                         ["Choose or create a project", "Add the application to test", "Crawl the application",
                          "Write or upload test cases", "Build the automated tests", "Run them", "Read the results"])
        nxt = page.locator('#page li[aria-current="step"]')
        expect(nxt.locator(".setup-state")).to_have_text(re.compile("Next step|Under way"))
        expect(nxt.locator(".btn.primary")).to_have_count(1)
        self.no_script_errors()

    def test_the_search_in_the_top_bar_works_from_the_keyboard(self):
        page = self.page
        self.open("#/help")
        box = page.locator("#gsInput")
        page.locator("#page h1").click()
        page.keyboard.press("/")
        self.assertTrue(self.focused("#gsInput"), "/ puts the focus in the search")
        page.keyboard.type("buy")
        expect(box).to_have_attribute("aria-expanded", "true")
        option = page.locator("#gsList [role=option]", has_text="buy")
        expect(option).to_have_count(1)
        expect(page.locator("#gsList .gs-group").first).to_have_text("Test cases")
        self.assertEqual(box.get_attribute("aria-activedescendant"), option.get_attribute("id"))
        page.keyboard.press("Enter")
        page.wait_for_url("**#/build/cases/buy")
        self.wait_ready()

        page.keyboard.press("Control+k")
        self.assertTrue(self.focused("#gsInput"), "Ctrl+K too")
        page.keyboard.type("runs")
        first = page.locator("#gsList [role=option]").first
        expect(first).to_contain_text("Runs")
        page.keyboard.type(" ")
        page.keyboard.press("Escape")
        expect(box).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("ArrowDown")                       # opens the list again
        expect(page.locator("#gsList")).to_be_visible()
        page.keyboard.press("Enter")
        page.wait_for_url("**#/exec/runs")
        self.wait_ready()

        box.fill("A104")                                       # a job, found by its title
        expect(page.locator("#gsList [role=option]", has_text="Run A104")).to_have_count(1)
        self.no_script_errors()

    # UX-05, UX-06
    def test_a_column_sorts_by_a_click_and_the_sort_is_kept_in_the_address(self):
        page = self.page
        self.open("#/exec/runs")
        head = page.locator("#page th", has_text="Job")
        head.locator("button.thsort").click()
        expect(head).to_have_attribute("aria-sort", "ascending")
        self.assertIn("sort=job", page.url)
        first = page.locator("#page tbody tr").first
        expect(first).to_contain_text("Long run")              # "L" before "Run …"
        self.assertTrue(self.focused("#page th button.thsort"), "the focus stays on the heading")
        page.keyboard.press("Enter")
        expect(head).to_have_attribute("aria-sort", "descending")
        self.assertIn("sort=-job", page.url)
        expect(first).to_contain_text("Run Z")

        self.open("#/exec/runs?sort=-job")                     # a shared link: the same order
        expect(page.locator("#page th", has_text="Job")).to_have_attribute("aria-sort", "descending")
        expect(page.locator("#page tbody tr").first).to_contain_text("Run Z")
        self.no_script_errors()

    def test_a_history_reaches_beyond_its_newest_hundred(self):
        page = self.page
        self.open("#/exec/runs?page=99")                       # past the end: the last page of the newest 100
        pager = page.locator("#page .pager")
        expect(pager.first).to_contain_text("of 100+")
        older = page.locator("#page [data-more]")
        expect(older).to_have_count(1)
        older.click()
        expect(pager.first).to_contain_text(f"of {self.RUNS + 1}")
        expect(page.locator("#page [data-more]")).to_have_count(0)
        self.no_script_errors()

    def test_a_filter_comes_back_with_back_and_a_shared_link(self):
        page = self.page
        self.open("#/build/cases")
        page.locator("#page [data-q]").fill("nothing like it")
        expect(page.locator("#page .empty")).to_contain_text("No test case matches")
        self.assertIn("q=nothing+like+it", page.url)
        self.go_by_menu("#/exec/runs", "Runs")
        page.go_back()
        expect(page.locator("#page h1")).to_have_text("Test cases")
        self.wait_ready()
        expect(page.locator("#page [data-q]")).to_have_value("nothing like it")
        expect(page.locator("#page .empty")).to_contain_text("No test case matches")
        self.no_script_errors()

    def test_a_tab_is_kept_in_the_address(self):
        page = self.page
        self.open("#/disc/elements")
        tab = page.locator('#page .tabs > a[data-tab="site"]')
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")
        self.assertIn("tab=site", page.url)
        self.open("#/disc/elements?tab=site")                  # a shared link opens on that tab
        expect(page.locator('#page .tabs > a[data-tab="site"]')).to_have_class(re.compile(r"\bon\b"))
        expect(page.locator('#page .tabs > a[data-tab="used"]')).to_have_attribute("aria-selected", "false")
        self.no_script_errors()

    # UX-07
    def test_stopping_a_job_asks_in_words_that_cannot_be_mistaken(self):
        page = self.page
        self.open("#/help")
        page.locator("#trayBtn").click()
        stop = page.locator("#trayJobs [data-cancel]")
        expect(stop).to_have_count(1)
        expect(stop).to_have_text("Stop")
        stop.click()
        dialog = page.locator(".backdrop .dialog[role=dialog]")
        expect(dialog.get_by_role("button", name="Stop the job")).to_be_visible()
        expect(dialog.get_by_role("button", name="Keep it running")).to_be_visible()
        dialog.get_by_role("button", name="Keep it running").click()
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertEqual(self.p.store.get_job(self.running)["status"], "RUNNING")
        self.assertTrue(self.focused("#trayJobs [data-cancel]"), "focus back on Stop")
        self.no_script_errors()

    def test_no_screen_uses_the_browsers_own_confirm(self):
        found = [str(f.relative_to(UI)) for f in (UI / "js").rglob("*.js")
                 if re.search(r"(?<![\w.])(window\.)?confirm\((?!\)\s*\{)", f.read_text(encoding="utf-8"))]
        self.assertEqual(found, [])

    # UX-08
    def test_dates_name_the_year_unless_it_is_this_year_and_errors_stay(self):
        page = self.page
        self.open("#/help")
        year = __import__("datetime").date.today().year
        this = self.module("/js/ui.js", f"String(m.when(new Date({year}, 0, 15, 10, 5)))")
        last = self.module("/js/ui.js", f"String(m.when(new Date({year - 1}, 10, 20, 14, 5)))")
        old_day = self.module("/js/ui.js", f"String(m.day(new Date({year - 1}, 10, 20)))")
        self.assertNotIn(str(year), this)
        self.assertIn(str(year - 1), last)
        self.assertIn(str(year - 1), old_day)

        self.module("/js/ui.js", "(m.toast('Saved', 'ok'), m.toast('Could not save: refused', 'bad'), 1)")
        page.wait_for_timeout(5200)                            # longer than an ordinary message stays
        expect(page.locator("#toasts .toast.ok")).to_have_count(0)
        bad = page.locator("#toasts .toast.bad")
        expect(bad).to_have_count(1)
        expect(bad).to_have_attribute("role", "alert")
        expect(page.locator("#msgCount")).to_have_text("1")
        page.locator("#msgBtn").click()
        # FEA-13: the error history lists errors only (time, screen, message), every message on request, clearable
        expect(page.locator("#msgMenu li")).to_have_count(1)
        expect(page.locator("#msgMenu li").first).to_contain_text("Could not save: refused")
        screen = page.locator("#page h1").inner_text().strip()
        expect(page.locator("#msgMenu li").first).to_contain_text(screen)
        page.locator("#msgMenu [data-errors-only]").uncheck()
        expect(page.locator("#msgMenu li")).to_have_count(2)
        page.locator("#msgMenu [data-errors-only]").check()
        page.locator("#msgMenu [data-clear-msgs]").click()
        expect(page.locator("#msgMenu")).to_be_visible()      # UX-30: Clear empties the list, the panel stays open
        expect(page.locator("#msgMenu li")).to_have_count(0)
        expect(page.locator("#msgMenu")).to_contain_text("No errors yet")
        page.keyboard.press("Escape")
        expect(page.locator("#msgMenu")).to_be_hidden()
        bad.get_by_role("button", name="Close this message").click()
        expect(page.locator("#toasts .toast.bad")).to_have_count(0)
        self.no_script_errors()

    def test_the_next_message_closes_an_error(self):
        page = self.page
        self.open("#/help")
        bad = page.locator("#toasts .toast.bad")
        self.module("/js/ui.js", "(m.toast('Run one: failed', 'bad'), m.toast('Run two: failed', 'bad'), 1)")
        expect(bad).to_have_count(1)
        expect(bad).to_contain_text("Run two: failed")
        self.module("/js/ui.js", "(m.toast('Run three: passed', 'ok'), 1)")
        expect(bad).to_have_count(0)
        expect(page.locator("#toasts .toast.ok")).to_contain_text("Run three: passed")
        page.locator("#msgBtn").click()
        expect(page.locator("#msgMenu li")).to_have_count(2)      # the closed errors stay in Messages
        self.no_script_errors()

    # BUG-87
    def test_a_late_error_names_the_screen_it_came_from(self):
        page = self.page
        self.open("#/help")
        self.module("/js/ui.js", "(async () => { const p = m.api('/api/no-such-call').catch((e) => m.toast(m.errorText(e), 'bad'));"
                    " location.hash = '#/start'; await p; return 1; })()")
        expect(page.locator("#toasts .toast.bad").last).to_contain_text("from the “Help” screen")
        page.evaluate("document.getElementById('toasts').replaceChildren()")
        # an error on the screen the call started on is not labelled
        self.module("/js/ui.js", "m.api('/api/no-such-call').catch((e) => m.toast(m.errorText(e), 'bad'))")
        expect(page.locator("#toasts .toast.bad").last).to_be_visible()
        self.assertNotIn("from the", page.locator("#toasts .toast.bad").last.inner_text())
        self.no_script_errors()

    # UX-36
    def test_table_headings_name_their_column_and_a_job_page_announces_a_change_of_status(self):
        page = self.page
        self.open("#/help")
        html = self.module("/js/ui.js", "m.table([{ label: 'Name', sortable: true, sort: (r) => r.n }, { label: 'Note' }], "
                                        "[{ n: 'a' }])")
        self.assertEqual(html.count("<th "), html.count('<th scope="col"'), "every heading has scope=col")
        self.assertIn('<th scope="col"', html)
        job = self.p.store.create_job("run", app="demo", title="shop run", command=["x"])
        self.p.store.update_job(job, status="RUNNING")
        self.open(f"#/exec/runs/{job}")
        status = page.locator("#page [data-announce][role=status]")
        expect(status).to_have_count(1)
        self.assertEqual(status.inner_text().strip(), "", "nothing is said before the status changes")
        self.p.store.update_job(job, status="DONE", exit_code=0)
        expect(status).to_have_text("shop run: done", timeout=10000)
        self.no_script_errors()

    # UX-09
    def test_the_focus_ring_is_clear_in_both_themes(self):
        page = self.page
        for theme in ("light", "dark"):
            with self.subTest(theme=theme):
                # the theme chosen before the page loads (a switch on the page eases its colours in for a moment)
                self.open("#/help")
                page.evaluate(f"localStorage.setItem('qeip.theme', '{theme}')")
                self.open("#/help")
                self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
                for selector in ("#trayBtn", "#nav a", "#page a"):
                    helpers.focus_when_ready(page.locator(selector).first)
                    page.keyboard.press("Shift+Tab")
                    page.keyboard.press("Tab")                 # by keyboard: :focus-visible
                    style = page.evaluate(FOCUS_STYLE)
                    self.assertNotEqual(style["style"], "none", selector)
                    self.assertGreaterEqual(style["width"], 2, selector)
                    ratio = contrast(style["outline"], style["bg"])
                    self.assertGreaterEqual(ratio, 3, f"{theme} {selector}: {style} ratio {ratio:.2f}")
        self.no_script_errors()

    # UX-10
    def test_skip_link_heading_focus_tray_escape_and_pressed_state(self):
        page = self.page
        self.open("#/help")
        page.keyboard.press("Tab")
        self.assertTrue(self.focused("#skipLink"), "the first Tab reaches the skip link")
        expect(page.locator("#skipLink")).to_be_visible()
        page.keyboard.press("Enter")
        self.assertTrue(self.focused("#page h1"), "the skip link moves to the screen's heading")

        self.go_by_menu("#/exec/runs", "Runs")
        expect(page.locator("#page h1")).to_be_focused()       # a move to another screen: focus on its heading

        page.locator("#trayBtn").click()
        expect(page.locator("#tray")).to_have_class(re.compile(r"\bopen\b"))
        expect(page.locator("#trayBtn")).to_have_attribute("aria-expanded", "true")
        page.keyboard.press("Escape")
        expect(page.locator("#tray")).not_to_have_class(re.compile(r"\bopen\b"))
        self.assertTrue(self.focused("#trayBtn"), "Escape closes the jobs list and gives the focus back")
        expect(page.locator("#tray")).to_be_hidden()           # and it leaves the Tab order

        page.evaluate("""() => { const d = document.createElement('div'); d.className = 'seg';
          d.innerHTML = '<button class="on">One</button><button>Two</button>'; document.getElementById('page').append(d); }""")
        expect(page.locator("#page .seg button").first).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#page .seg button").last).to_have_attribute("aria-pressed", "false")
        self.no_script_errors()

    # TST-09
    def test_main_screens_fit_a_phone_and_read_in_dark_mode(self):
        page = self.page
        screens = ("#/help", "#/start", "#/exec/runs")
        page.set_viewport_size({"width": 375, "height": 800})
        for route in screens:
            with self.subTest(phone=route):
                self.open(route)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 375,
                                     f"{route}: no sideways scroll at 375 px")
        page.set_viewport_size({"width": 1280, "height": 800})
        self.open("#/help")
        page.evaluate("localStorage.setItem('qeip.theme', 'dark')")
        for route in screens:
            with self.subTest(dark=route):
                self.open(route)
                self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), "dark")
                for selector in ("#page h1", "#page p", "#nav a"):
                    found = page.evaluate(TEXT_COLOURS, selector)
                    if found is None:
                        continue
                    ratio = contrast(found["colour"], found["bg"])
                    self.assertGreaterEqual(ratio, 4.5, f"{route} {selector}: {found} ratio {ratio:.2f}")
        self.no_script_errors()

    # UX-11
    def test_on_a_narrow_screen_the_menu_folds_behind_a_button(self):
        page = self.page
        page.set_viewport_size({"width": 420, "height": 800})
        self.open("#/help")
        menu = page.locator("#menuBtn")
        expect(menu).to_be_visible()
        expect(page.locator("#nav")).to_be_hidden()
        expect(menu).to_have_attribute("aria-expanded", "false")
        menu.click()
        expect(page.locator("#nav")).to_be_visible()
        expect(menu).to_have_attribute("aria-expanded", "true")
        self.go_by_menu("#/exec/runs", "Runs")
        expect(page.locator("#nav")).to_be_hidden()            # a screen chosen: the menu folds again
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 420, "no sideways scroll")
        page.set_viewport_size({"width": 1280, "height": 800})
        expect(menu).to_be_hidden()
        expect(page.locator("#nav")).to_be_visible()
        self.no_script_errors()

    # NEW-250: the build review's two buttons that change something ask first; the server's answers are stubbed here
    def mount_review(self, calls):
        page = self.page
        self.open("#/exec/runs")
        values = {"can_rename": True, "values": [{"step": 1, "label": "Signing Code", "variable": "CODE", "asked": None}]}

        def answer(route, request):
            if request.method == "POST":
                calls.append((request.method, request.url.split("/api/")[1], request.post_data))
                route.fulfill(json={"to": "Approval Code", "note": None, "approval": False, "ok": True})
            else:
                route.fulfill(json=values)
        page.route(re.compile(r".*/api/build/jobx/(values|rename-value).*"), answer)
        page.route(re.compile(r".*/api/e2e/scenarios/Flow/validation/add$"), answer)
        job = {"id": "jobx", "status": "DONE", "summary": {"tests": []}, "review": {"failure": None, "run": None, "tests": [
            {"test": "p", "state": "PASS", "text": "ok", "risks": [], "quality": {}, "method_edits": [], "renamed_values": [
                {"id": "abc", "scenario": "Flow", "href": "#/asb/scenario/Flow", "step": 2, "evidence": "its value has a new name"}]}]}}
        page.evaluate("""async (job) => { const m = await import('/js/views/buildreview.js');
            const box = document.createElement('div'); box.id = 'review-box'; box.innerHTML = m.reviewCard(job);
            document.querySelector('#page').append(box); m.wireReview(box, job); }""", job)
        return page.locator("#review-box")

    def asks_first(self, click, question, ok_label, calls, unchanged):
        page = self.page
        dialog = page.locator(".backdrop .dialog[role=dialog]")
        click()
        expect(dialog).to_contain_text(question)
        dialog.get_by_role("button", name="Cancel").click()
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertEqual(calls, [], "Cancel: nothing was sent")
        unchanged()
        click()
        page.keyboard.press("Escape")
        self.assertEqual(calls, [], "Escape: nothing was sent")
        click()
        dialog.locator("[data-ok]").click()
        expect(dialog).to_have_count(0)
        self.assertEqual(len(calls), 1, "confirmed: sent once")
        expect(dialog).to_have_count(0)

    def test_re_link_asks_first_and_cancel_leaves_the_scenario_as_it_was(self):
        calls = []
        box = self.mount_review(calls)
        button = box.locator("[data-relink]")
        expect(button).to_have_text("Re-link")
        self.asks_first(button.click, "Re-link Flow? Its steps take the values by the names they have now; nothing else changes.",
                        "Re-link", calls, lambda: expect(button).to_have_text("Re-link"))
        self.assertEqual(calls[0][1], "e2e/scenarios/Flow/validation/add")
        self.assertEqual(json.loads(calls[0][2]), {"id": "abc"})
        expect(button).to_have_text("Re-linked")
        expect(button).to_be_disabled()
        expect(self.page.locator("#toasts .toast.ok").last).to_contain_text("Flow takes the values by their names now")
        self.no_script_errors()

    def test_rename_asks_first_and_cancel_leaves_the_value_as_it_was(self):
        calls = []
        box = self.mount_review(calls)
        box.locator("[data-values]").click()
        name, button = box.locator("[data-name]").first, box.locator("[data-rename]").first
        expect(button).to_have_text("Rename")
        button.click()                                       # no new name typed: nothing asked, nothing sent
        expect(self.page.locator(".backdrop")).to_have_count(0)
        name.fill("Approval Code")
        self.asks_first(button.click, "Hand step 1's value on as Approval Code? The test is published again; scenarios that take Signing Code are listed with Re-link.",
                        "Rename", calls, lambda: expect(name).to_have_value("Approval Code"))
        self.assertEqual(calls[0][1], "build/jobx/rename-value")
        self.assertEqual(json.loads(calls[0][2]), {"test": "p", "step": 1, "name": "Approval Code"})
        expect(self.page.locator("#toasts .toast.ok").last).to_contain_text("renamed to Approval Code")
        self.no_script_errors()

    # NEW-258: a run refused for held-back tests asks before it starts anyway; the server's answers are stubbed here
    def test_a_refused_run_asks_first_and_starts_anyway_only_once_confirmed(self):
        page = self.page
        self.open("#/exec/runs")
        calls = []
        held = [{"test": "t1", "state": "failed on a later run", "step": "3", "varying": ["Order Id"]}]

        def answer(route, request):
            sent = json.loads(request.post_data or "{}")
            calls.append(sent)
            if sent.get("run_anyway"):
                route.fulfill(json={"job": "job-9", "from": "3", "row": 1, "results": "x"})
            else:
                route.fulfill(status=422, json={"error": "The run was not started: t1 passed before and failed on a later run at step 3 (varied: Order Id).",
                                                "detail": {"not_ready": held}})
        page.route(re.compile(r".*/api/e2e/runs/Flow-1/rerun$"), answer)
        page.evaluate("""async () => { const m = await import('/js/views/e2e/runs.js');
            const box = document.createElement('div'); box.id = 'again-box';
            box.innerHTML = '<button data-rerun="Flow-1">Rerun from the failure</button>';
            document.querySelector('#page').append(box); window.startedRuns = [];
            m.bindRerun(box, (r) => window.startedRuns.push(r.job)); }""")
        button = page.locator("[data-rerun=Flow-1]")
        dialog = page.locator(".backdrop .dialog[role=dialog]")
        button.click()
        expect(dialog).to_contain_text("t1 passed before and failed on a later run at step 3 (varied: Order Id)")
        expect(dialog).to_contain_text("this one run only")
        dialog.get_by_role("button", name="Do not run").click()
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertEqual(calls, [{}], "Do not run: nothing more was sent, nothing started")
        self.assertEqual(page.evaluate("window.startedRuns"), [])
        button.click()
        expect(dialog).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator(".backdrop")).to_have_count(0)
        expect(button).to_be_enabled()
        self.assertEqual(len(calls), 2, "Escape starts nothing either")
        self.assertEqual(page.evaluate("window.startedRuns"), [])
        button.click()
        dialog.locator("[data-ok]").click()
        expect(dialog).to_have_count(0)
        expect(page.locator("#toasts .toast.ok").last).to_contain_text("Started again from step 3")
        self.assertEqual(page.evaluate("window.startedRuns"), ["job-9"])
        self.assertEqual(calls[-1], {"run_anyway": ["t1"]}, "confirmed: the held-back tests they were shown, once")
        self.assertEqual(len([c for c in calls if c.get("run_anyway")]), 1)
        self.no_script_errors()

    # NEW-266: the Scenario Builder's own run button and its matrix path ask the same way; the server is stubbed here
    def stub_scenario_runs(self, refuse):
        """Open scenario Flow's Run tab; every POST to its run is kept in the returned list and answered by refuse(sent)."""
        page, posts = self.page, []
        scenario = {"name": "Flow", "description": "", "tags": [], "shared": {}, "updated": 1, "missing_frameworks": [],
                    "items": [{"id": "s1", "framework": "Web", "type": "Test", "name": "Tests/a", "args": []}]}
        library = {"frameworks": ["Web"], "hidden_frameworks": [], "families": [], "items": [
            {"id": "Web|Test|Tests/a", "framework": "Web", "type": "Test", "name": "Tests/a", "args": [], "components": []}]}

        def answer(route, request):
            path = request.url.split("/api/e2e/")[1].split("?")[0]
            if request.method == "POST" and path == "scenarios/Flow/run":
                sent = json.loads(request.post_data or "{}")
                posts.append(sent)
                return refuse(route, sent)
            body = {"scenarios/Flow": scenario, "library": library, "step-kinds": {"kinds": [], "operators": []},
                    "scenarios/Flow/check": {"ok": True, "problems": [], "warnings": [], "steps": 1, "rows": [1],
                                             "environments": [], "validation": []},
                    "environments": {"environments": [{"name": "qa"}, {"name": "uat"}]}, "runs": {"runs": []}}.get(path, {})
            return route.fulfill(json=body)
        page.route(re.compile(r".*/api/e2e/.*"), answer)
        self.open("#/asb/scenario/Flow/run")
        return posts

    HELD = [{"test": "t1", "state": "failed on a later run", "step": "3", "varying": ["Order Id"]}]
    WHY = "The run was not started: t1 passed before and failed on a later run at step 3 (varied: Order Id)."

    def refusing_until_confirmed(self, route, sent):
        if sent.get("run_anyway"):
            return route.fulfill(json={"job": "job-9", "results": "x"})
        return route.fulfill(status=422, json={"error": self.WHY, "detail": {"not_ready": self.HELD}})

    def asked_then_declined_then_confirmed(self, posts, click):
        page = self.page
        dialog = page.locator(".backdrop .dialog[role=dialog]")
        click()
        expect(dialog).to_contain_text("t1 passed before and failed on a later run at step 3")
        expect(dialog).to_contain_text("this one run only")
        dialog.get_by_role("button", name="Do not run").click()
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertEqual([p for p in posts if p.get("run_anyway")], [], "Do not run: nothing confirmed, nothing started")
        click()
        expect(dialog).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator(".backdrop")).to_have_count(0)
        self.assertEqual([p for p in posts if p.get("run_anyway")], [], "Escape sends nothing either")
        before = len(posts)
        click()
        dialog.locator("[data-ok]").click()
        expect(dialog).to_have_count(0)
        page.wait_for_timeout(300)
        confirmed = [p for p in posts if p.get("run_anyway")]
        self.assertEqual(len(confirmed), 1, "confirmed: started once")
        self.assertEqual(confirmed[0]["run_anyway"], ["t1"], "the held-back tests they were shown")
        self.assertEqual(len(posts), before + 2, "the refused try, then the confirmed one")
        self.no_script_errors()

    def test_the_scenario_run_button_asks_first_and_starts_anyway_only_once_confirmed(self):
        posts = self.stub_scenario_runs(self.refusing_until_confirmed)
        self.asked_then_declined_then_confirmed(posts, lambda: self.page.locator("[data-run=run]").click())

    def test_the_matrix_run_asks_first_and_starts_anyway_only_once_confirmed(self):
        def refuse(route, sent):
            if sent.get("run_anyway"):
                return route.fulfill(json={"job": "job-9", "matrix": [{"environment": "qa", "row": 1, "job": "job-9"}]})
            return route.fulfill(json={"job": None, "matrix": [
                {"environment": "qa", "row": 1, "job": None, "error": self.WHY, "not_ready": self.HELD},
                {"environment": "uat", "row": 1, "job": None, "error": self.WHY, "not_ready": self.HELD}]})
        posts = self.stub_scenario_runs(refuse)
        self.page.locator("[data-matrix-box] summary").click()
        self.page.locator("[data-matrix-rows]").fill("1,2")
        self.asked_then_declined_then_confirmed(posts, lambda: self.page.locator("[data-run=run]").click())
        self.assertTrue(all(p.get("matrix_rows") for p in posts), "every try was the matrix path")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class NoUsersScreenTests(_BrowserCase):
    """NEW-15: sign-in on and no users left (every request answers 503): a plain page says what to do."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    def test_the_503_of_a_portal_without_users_opens_a_page_with_the_way_out(self):
        for kind in ("none", "unreadable"):
            self.page.route("**/api/session", lambda route, request, kind=kind: route.fulfill(
                status=503, content_type="application/json",
                body=json.dumps({"error": "sign-in is on but no users are left", "detail": {"users": kind}})))
            self.page.goto(f"{self.base}?kind={kind}")
            expect(self.page.locator("#page h1")).to_have_text("VALIQE cannot let anyone in yet")
            text = self.page.locator("#page").inner_text()
            self.assertIn("create-admin", text)
            self.assertNotIn("did not answer", text)
            self.page.unroute("**/api/session")
        self.no_script_errors()


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class FirstRunTests(_BrowserCase):
    """A portal with an application but no run yet opens on the getting-started guide (UX-04)."""

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.start_server()

    def test_an_unfinished_portal_opens_on_getting_started(self):
        page = self.page
        page.goto(self.base)
        self.wait_ready()
        self.assertTrue(page.url.endswith("#/start"), page.url)
        expect(page.locator("#page h1")).to_have_text("Getting started")
        expect(page.locator("#appcard a[href='#/start']")).to_have_count(1)
        page.locator("#page [data-hide]").click()             # not first any more: the first screen instead
        page.goto(self.base + "?again=1")
        self.wait_ready()
        self.assertFalse(page.url.endswith("#/start"), page.url)
        self.no_script_errors()


if __name__ == "__main__":
    unittest.main()
