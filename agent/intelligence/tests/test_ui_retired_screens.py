"""
NEW-153, NEW-165, NEW-155: three screens are gone (Automation assets, My work, Locator health & self-healing as
its own menu item). The menu no longer holds them, their old addresses land on the nearest screen, no link points
at a screen that does not exist, and no API is left behind. Locator health and self-healing is the Locators tab of
the one Crawl health and locators screen.

Run (agent/intelligence/tests):
    python -m unittest test_ui_retired_screens -v
"""

import re
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
QEIP = helpers.PLATFORM / "qeip"
_pw = _browser = None


def setUpModule():
    global _pw, _browser
    if sync_playwright is not None:
        _pw = sync_playwright().start()
        _browser = _pw.chromium.launch()


def tearDownModule():
    if _browser:
        _browser.close()
    if _pw:
        _pw.stop()


class RetiredScreensSource(unittest.TestCase):
    nav = (UI / "js" / "nav.js").read_text(encoding="utf-8")
    app = (UI / "js" / "app.js").read_text(encoding="utf-8")

    def test_the_menu_and_the_routes_hold_none_of_them(self):
        for gone in ('id: "assets"', 'id: "mine"', 'id: "heal"'):
            self.assertNotIn(gone, self.nav)
        views = self.app.split("const VIEWS = {")[1].split("\n};")[0]
        for gone in ('"build/assets"', '"exec/mine"', '"build/heal"'):
            self.assertNotIn(gone, views)
        self.assertFalse((UI / "js" / "views" / "mywork.js").exists())
        self.assertFalse((QEIP / "my_work.py").exists())

    def test_no_api_of_them_is_left_in_the_server(self):
        for path in ("/api/assets", "/api/my-work"):
            for f in QEIP.rglob("*.py"):
                self.assertNotIn(path, f.read_text(encoding="utf-8"), f"{path} in {f.name}")

    def test_every_link_to_a_screen_names_a_screen_that_exists(self):
        """The link sweep: each #/<section>/<screen> written in the portal's scripts or the server's texts is a
        screen of the menu (a retired address is written only in the table that redirects it, in app.js)."""
        known, section = set(), None
        for ident, items in re.findall(r'\{ id: "(\w+)", name: "[^"]*"(, (?:hidden: true, )?items: \[)?', self.nav):
            if items:
                section = ident
            else:
                known.add(f"{section}/{ident}")
        special = {"file", "help", "start", "reset", "job", "section", "a"}   # the last two: placeholders in comments
        bad = []
        for f in list((UI / "js").rglob("*.js")) + list(QEIP.rglob("*.py")):
            if f.name == "app.js":
                continue
            for sec, item in re.findall(r"#/([a-z]+)/([a-z]+)", f.read_text(encoding="utf-8")):
                if sec not in special and f"{sec}/{item}" not in known:
                    bad.append(f"{f.name}: #/{sec}/{item}")
        self.assertEqual(sorted(set(bad)), [])
        self.assertIn("exec/runs", known)
        self.assertNotIn("build/assets", known)
        self.assertNotIn("exec/mine", known)
        self.assertNotIn("build/heal", known)


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class RetiredScreensInTheBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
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
        self.context = _browser.new_context(viewport={"width": 1280, "height": 900})
        self.context.add_init_script("localStorage.setItem('qeip.app', 'demo')")
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"script error: {e}"))
        self.loads = 0

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def open(self, route):
        self.loads += 1
        self.page.goto(f"{self.base}?visit={self.loads}{route}")
        self.page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        self.page.wait_for_timeout(300)

    def hash(self):
        return self.page.evaluate("location.hash").split("?")[0]

    def test_the_menu_has_no_item_for_them(self):
        self.open("#/disc/crawl")
        names = [n.strip() for n in self.page.locator("#nav a").all_inner_texts()]
        for gone in ("Automation assets", "My work", "Locator health"):
            self.assertFalse([n for n in names if gone in n], names)
        self.assertEqual(sum("Crawl health and locators" in n for n in names), 1, names)

    def test_their_apis_answer_not_found(self):
        for path in ("/api/assets", "/api/assets/set-aside?file=x", "/api/my-work"):
            self.assertEqual(self.page.request.get(self.base.rstrip("/") + path).status, 404, path)

    def test_an_old_assets_link_lands_on_test_cases(self):
        self.open("#/build/assets?tab=pages")
        self.assertEqual(self.hash(), "#/build/cases")
        expect(self.page.locator("#page h1")).to_contain_text("Test cases")

    def test_an_old_my_work_link_lands_on_the_runs(self):
        self.open("#/exec/mine")
        self.assertEqual(self.hash(), "#/exec/runs")
        expect(self.page.locator("#page h1")).to_contain_text("Runs")

    def test_an_old_locator_health_link_opens_the_locators_tab(self):
        self.open("#/build/heal")
        self.assertEqual(self.hash(), "#/disc/health/locators")
        expect(self.page.locator('#page .tabs a[data-tab="locators"]')).to_have_class(re.compile(r"\bon\b"))
        expect(self.page.locator('#page [data-pane="locators"]')).to_be_visible()
        expect(self.page.locator('#page [data-pane="findings"]')).to_be_hidden()
        expect(self.page.locator('#page [data-pane="locators"] h2').first).to_have_text("Locators")

    def test_the_findings_and_the_locators_are_two_tabs_of_one_screen(self):
        self.open("#/disc/health")
        expect(self.page.locator("#page h1")).to_have_text("Crawl health and locators")
        expect(self.page.locator('#page [data-pane="findings"]')).to_contain_text("Crawl health findings")
        self.assertEqual(self.page.locator("#page .tabs a").all_inner_texts(), ["Crawl findings", "Locators"])
        self.page.locator('#page .tabs a[data-tab="locators"]').click()
        expect(self.page.locator('#page [data-pane="locators"]')).to_contain_text("Failing at run time")
        expect(self.page.locator('#page [data-pane="findings"]')).to_be_hidden()
        self.page.locator('#page .tabs a[data-tab="findings"]').click()
        expect(self.page.locator('#page [data-pane="findings"]')).to_be_visible()

    def test_a_tester_lands_on_the_runs(self):
        self.open("#/disc/crawl")
        land = self.page.evaluate("""async () => {
          const m = await import('/js/nav.js');
          const tester = ['exec.view', 'exec.run'];
          return m.landingRoute((p) => tester.includes(p));
        }""")
        self.assertEqual(land, "#/exec/runs")


if __name__ == "__main__":
    unittest.main()
