"""
Screen smoke test: every screen of the menu opens in a real browser on the
mini repository of test_page_scans.py (a one-page crawl, tests, jobs, a
page scan) without a script error, a failed API call or the "Could not
load this screen" box; each tab on a screen is clicked too.

It is also the screens' escaping guard (ARC-24): the names and texts of the
mini repository (test cases, jobs of every kind, a project, audit entries,
events, a page type, a scenario) carry HTML (PAYLOAD, NAME_PAYLOAD). A screen,
tab or dialog that puts one into the page as HTML fails the test: the page is
looked through for an element the payload made (data-xss, or any element with
an inline on... handler attribute: the portal writes none) and for a
script-src refusal of the page's content policy. The content policy stops the
payload's script from running, so a check that waited for the script to run
would never fire; the element it leaves behind is what shows the slip.

A second pass reaches the screens whose values the mini repository leaves
plain: every answer of the API on its way to the browser has HTML added to its
texts (names, titles, messages, notes, any text with a space; not ids, kinds or
states the screens compare), so every screen that shows a text from the server
is checked, whatever the data.

The screens come from the UI itself (ui/js/app.js VIEWS and ui/js/nav.js
NAV), so a new screen is tested without changing this file. Skipped when
Playwright (with Chromium) is not installed.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import json
import re
import shutil
import threading
import time
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import REAL_AGENT, URL, control, make_repo, staged_item

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
READY_TIMEOUT_MS = 15000
SETTLE_MS = 400              # a screen may load a panel after it reports ready
# HTML that makes an element (and would run script) when a screen puts a value into the page without escaping it
# (ARC-24); NAME_PAYLOAD fits a name of at most 60 characters. The quotes also break out of an attribute value.
PAYLOAD = '<img src="data:," data-xss onerror="window.__xss=(window.__xss||[]).concat(location.hash)">'
NAME_PAYLOAD = '<b data-xss onclick="x()">"x\'</b>'
# Every element the payload made, and every inline handler attribute (the portal's page writes none: its content
# policy refuses them); the page's content-policy refusals (a refused inline handler) are recorded by INIT_SCRIPT.
FIND_INJECTED = """() => [...document.querySelectorAll('*')]
  .filter((el) => el.hasAttribute('data-xss') || [...el.attributes].some((a) => /^on/i.test(a.name)))
  .map((el) => el.outerHTML.slice(0, 120))"""
INIT_SCRIPT = """localStorage.setItem('qeip.app', 'demo');
document.addEventListener('securitypolicyviolation', (e) => {
  if (/^script-src/.test(e.violatedDirective))
    window.__csp = (window.__csp || []).concat(`${e.violatedDirective} on ${location.hash}`);
});"""


# The second pass: the API's texts carry NAME_PAYLOAD. Values the screens compare or send back as they are (ids,
# kinds, states, addresses) keep theirs; the same value changes the same way in every answer, so a name one answer
# gives still finds its row in another.
KEEP_KEYS = {"id", "app", "status", "kind", "type", "severity", "route", "key", "path", "url", "href", "folder",
             "project", "role", "state", "result", "verdict", "use", "source", "mode", "framework", "env", "log_path"}
TEXT_KEYS = {"name", "title", "label", "test", "test_case", "page", "keyword", "file_name", "message", "error", "note",
             "about", "description", "doc", "text", "step_text", "selector", "best", "heading", "summary", "reason"}


def with_html(value, key=None):
    """An API answer with NAME_PAYLOAD added to its texts."""
    if isinstance(value, dict):
        return {k: with_html(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [with_html(v, key) for v in value]
    if isinstance(value, str) and value and key not in KEEP_KEYS and (key in TEXT_KEYS or " " in value.strip()):
        return f"{value} {NAME_PAYLOAD}"
    return value


def add_html_to_answers(route):
    """page.route handler: the API's JSON answers reach the screens with HTML in their texts (the live stream and
    files pass as they are)."""
    if "/api/live" in route.request.url:
        return route.continue_()
    try:
        res = route.fetch()
    except Exception:                       # the page moved on: the request is gone
        return route.abort()
    if "json" not in res.headers.get("content-type", ""):
        return route.fulfill(response=res)
    try:
        body = with_html(res.json())
    except ValueError:
        return route.fulfill(response=res)
    route.fulfill(response=res, body=json.dumps(body))


def screen_routes(ui):
    """#/<section>/<item> of every built screen and every planned one (placeholder)."""
    app_js = (ui / "js" / "app.js").read_text(encoding="utf-8")
    nav_js = (ui / "js" / "nav.js").read_text(encoding="utf-8")
    views = re.findall(r'^\s*"(\w+/\w+)": \(page', app_js, re.M)
    nav, section = [], None
    for ident, items in re.findall(r'\{ id: "(\w+)", name: "[^"]*"(, items: \[)?', nav_js):
        if items:
            section = ident
        else:
            nav.append(f"{section}/{ident}")
    return [f"#/{r}" for r in dict.fromkeys(views + nav)]


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ScreenSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        cr, crawl, cfg = make_repo(cls.paths)
        # names and texts carrying HTML: every screen must show them as text (ARC-24)
        helpers.write(crawl / "page_types.json", {"demo_home": {"name": f"Home {PAYLOAD}", "example": URL}})
        helpers.write(cls.paths.agent / "input" / "test_cases" / "buy" / "test_case.json",
                      {"objective": f"Buy on {URL} {PAYLOAD}", "steps": [f"Open the home page {PAYLOAD}", "Click Save"]})
        # the duplicate tests screen reads the test cases with the reference reader (read only)
        shutil.copytree(REAL_AGENT / "reference" / "reader", cls.paths.agent / "reference" / "reader",
                        ignore=shutil.ignore_patterns("__pycache__", "samples"))
        # a framework whose keyword, its documentation and a suite's test carry HTML (Keywords, Usage, Frameworks,
        # Suite runs, the single-framework scripts)
        ws = cls.paths.repo / "ws"
        helpers.write(ws / "shop" / "Resources" / "Common.resource",
                      f"*** Keywords ***\nOpen Shop {NAME_PAYLOAD}\n    [Documentation]    Opens it {PAYLOAD}\n"
                      f"    No Operation\n")
        helpers.write(ws / "shop" / "Tests" / "Cart.robot",
                      f"*** Settings ***\nResource    ../Resources/Common.resource\n\n*** Test Cases ***\n"
                      f"Cart Works {NAME_PAYLOAD}\n    Open Shop {NAME_PAYLOAD}\n")
        cls.p = Platform(cls.paths, start_threads=False)
        cls.p.settings.save({"frameworks.workspace": "ws"})
        cls.p.frameworks.apply_active()
        cls.scan_id = staged_item(cls.p, cr, cfg, URL, control("button", "Save"),
                                  control("button", f"Pay {NAME_PAYLOAD}"))
        job = cls.p.store.create_job("run", app="demo", title=f"Run all {PAYLOAD}", command=["x"],
                                     params={"tests": "all"})
        cls.p.store.update_job(job, status="DONE", started_at=time.time() - 5, ended_at=time.time(),
                               summary={"tests": [{"test": "buy", "status": "FAIL", "run": "FAIL",
                                                   "error": f"Element not found {PAYLOAD}"}]})
        cls.run_job = job
        # a job of every other kind the screens list, its title and its notes carrying HTML
        for kind, summary in (("crawl", {"note": f"Stopped {PAYLOAD}"}), ("build", {"note": f"Built {PAYLOAD}"}),
                              ("health", {"note": f"Checked {PAYLOAD}"}), ("suite", {"note": f"Ran {PAYLOAD}"}),
                              ("check", {"error": f"Refused {PAYLOAD}"})):
            other = cls.p.store.create_job(kind, app="demo", title=f"{kind.title()} {PAYLOAD}", command=["x"],
                                           params={"tests": "all"})
            cls.p.store.update_job(other, status="FAILED", started_at=time.time() - 9, ended_at=time.time(),
                                   summary=summary)
        cls.p.store.audit("config_saved", f"settings {PAYLOAD}", before={"name": PAYLOAD}, after={"name": "x"})
        cls.p.store.event("crawl", f"Crawl ended {PAYLOAD}", app="demo", severity="warn")
        cls.p.projects.create(f"Shop {NAME_PAYLOAD}", description=f"About {PAYLOAD}", workspace=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, UI, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.p.close()
        cls._repo.__exit__(None, None, None)

    def open(self, page, route, problems):
        problems.clear()
        page.goto(self.base + route)
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
        page.wait_for_timeout(SETTLE_MS)
        bad = page.locator("#page .note.bad")
        if bad.count() and "Could not load this screen" in bad.first.inner_text():
            problems.append(bad.first.inner_text())
        if not page.locator("#page").inner_text().strip():
            problems.append("the screen is empty")
        self.no_script_run(page, problems)

    @staticmethod
    def no_script_run(page, problems):
        """A value put into the page as HTML: the element it made, a refused inline handler, or its script run."""
        made = page.evaluate(FIND_INJECTED)
        if made:
            problems.append(f"a value was put into the page as HTML on {page.url.split('#', 1)[-1]}: {made[:3]}")
            page.evaluate("""() => document.querySelectorAll('[data-xss]').forEach((el) => el.remove())""")
        ran = page.evaluate("[...(window.__xss || []), ...(window.__csp || [])]")
        if ran:
            problems.append(f"a value was put into the page as HTML and tried to run script on {sorted(set(ran))}")
            page.evaluate("window.__xss = []; window.__csp = []")

    def test_the_guard_sees_an_unescaped_value_although_the_policy_stops_its_script(self):
        """ARC-24: the check finds a value a screen put into the page as HTML, with the content policy on (which
        stops the payload's script, so only the element it leaves behind shows it)."""
        context = self.browser.new_context()
        context.add_init_script(INIT_SCRIPT)
        page = context.new_page()
        try:
            page.goto(self.base + "#/help")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
            page.evaluate("(html) => document.querySelector('#page h1').insertAdjacentHTML('beforeend', html)", PAYLOAD)
            page.wait_for_timeout(SETTLE_MS)
            self.assertEqual(page.evaluate("window.__xss || []"), [], "the content policy kept the script from running")
            problems = []
            self.no_script_run(page, problems)
            self.assertEqual(len(problems), 2, problems)          # the element it made, and the refused handler
            self.assertIn("data-xss", problems[0])
            self.assertIn("script-src", problems[1])
            problems.clear()
            page.evaluate("(text) => { document.querySelector('#page h1').textContent = text; }", PAYLOAD)
            self.no_script_run(page, problems)
            self.assertEqual(problems, [], "the same value shown as text is no problem")
        finally:
            context.close()

    def test_the_page_allows_only_its_own_scripts(self):
        """ARC-24, second line: the screens' page runs script only from the portal's files and its own inline
        script, so an unescaped value cannot run any (the API's answers carry no such policy: they are data)."""
        from urllib.request import urlopen
        with urlopen(self.base) as res:
            policy = res.headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self' 'sha256-", policy)
        scripts = policy.split("script-src", 1)[1].split(";", 1)[0]
        self.assertNotIn("unsafe-inline", scripts)
        self.assertNotIn("unsafe-eval", scripts)

    def routes(self):
        routes = screen_routes(UI)
        self.assertGreater(len(routes), 30, "the route list was read from app.js and nav.js")
        return routes + ["#/help", "#/start", f"#/disc/scan/{self.scan_id}", "#/disc/scan/no-such-scan",
                         f"#/exec/runs/{self.run_job}", "#/ins/appkpi?app=demo",
                         "#/asb/scenario/20990101-000000-abcdef", "#/asb/scenario/job/20990101-000000-abcdef",
                         "#/disc/elements/home", "#/disc/health/locators/home", "#/build/assets", "#/exec/mine", "#/build/heal", "#/admin/apps/demo",
                         "#/admin/agents/routing", "#/build/builds/trend", "#/ins/solkpi"]

    def test_sol_b_the_old_solution_kpis_address_lands_on_the_build_trend(self):
        context = self.browser.new_context()
        page = context.new_page()
        try:
            page.goto(self.base + "#/ins/solkpi/models")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
            self.assertEqual(page.evaluate("location.hash"), "#/build/builds/trend")
            self.assertIn("Build trend", page.locator("#page h1").first.inner_text())
        finally:
            context.close()

    def test_every_screen_shows_the_servers_texts_as_text(self):
        """ARC-24, every screen: the API's answers carry HTML in their texts on the way to the browser; no screen
        or tab puts one into the page as HTML. Most screens show such a text, so the check looked at them."""
        context = self.browser.new_context()
        context.add_init_script(INIT_SCRIPT)
        page = context.new_page()
        page.route("**/api/**", add_html_to_answers)
        problems, shown = [], set()
        try:
            for route in self.routes():
                with self.subTest(route=route):
                    problems.clear()
                    page.goto(self.base + route)
                    page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
                    page.wait_for_timeout(SETTLE_MS)
                    self.no_script_run(page, problems)
                    if "data-xss" in page.locator("#page").inner_text():
                        shown.add(route)
                    tabs = page.locator("#page .tabs a")
                    for i in range(tabs.count()):
                        tabs.nth(i).click()
                        page.wait_for_timeout(SETTLE_MS)
                        self.no_script_run(page, problems)
                        if "data-xss" in page.locator("#page").inner_text():
                            shown.add(route)
                    self.assertEqual(problems, [])
        finally:
            context.close()
        self.assertGreaterEqual(len(shown), 40, f"the server's texts carried HTML onto most screens: {sorted(shown)}")

    def test_every_screen_opens(self):
        routes = self.routes()
        context = self.browser.new_context()
        context.add_init_script(INIT_SCRIPT)
        page = context.new_page()
        problems, shown = [], []
        page.on("pageerror", lambda e: problems.append(f"script error: {e}"))
        page.on("console", lambda m: problems.append(f"console: {m.text}")
                if m.type == "error" and "Failed to load resource" not in m.text else None)
        page.on("response", lambda r: problems.append(f"HTTP {r.status} {r.url.replace(self.base, '/')}")
                if "/api/" in r.url and r.status >= 500 else None)
        try:
            for route in routes:
                with self.subTest(route=route):
                    self.open(page, route, problems)
                    if "data-xss" in page.locator("#page").inner_text():
                        shown.append(route)
                    self.assertEqual(problems, [])
                    tabs = page.locator("#page .tabs a")
                    for i in range(tabs.count()):
                        tab = tabs.nth(i)
                        name = tab.inner_text()
                        tab.click()
                        page.wait_for_timeout(SETTLE_MS)
                        self.no_script_run(page, problems)
                        self.assertEqual(problems, [], f"tab {name}")
            with self.subTest(route="the jobs tray and the search"):
                problems.clear()
                page.locator("#trayBtn").click()
                page.wait_for_selector("#trayJobs .job", timeout=READY_TIMEOUT_MS)
                page.locator("#trayClose").click()
                page.locator("#gsInput").fill("Run")
                page.wait_for_timeout(SETTLE_MS)
                self.no_script_run(page, problems)
                self.assertEqual(problems, [])
        finally:
            context.close()
        self.assertGreaterEqual(len(shown), 12, "the HTML-carrying values are shown (as text) on screens, so the "
                                               "escaping check looked at them")


if __name__ == "__main__":
    unittest.main()
