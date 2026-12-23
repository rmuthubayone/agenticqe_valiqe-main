"""
The element catalog in a real browser, with the answers of the server given by the test:

- NEW-152: "Hide fragile locators" beside the Show filter leaves out the elements whose best selector is position-based,
  with every Show choice, and says how many it hides.
- NEW-163: the Kind column of "Used by tests" names what the element is in plain words (the server's element_type),
  "data template" for a selector built from a step's value, "-" (with a tooltip) only for an element no crawl recorded.

A throwaway server (temp repository, port 0) serves the portal; the two element answers are replaced.

Run (agent/intelligence/tests):
    python -m unittest test_ui_element_catalog -v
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


def element(name, role, best, fragile, used=False, control=True):
    used_by = [{"key": f"Home::{name}", "name": name, "page": "Home", "tests": ["checkout"], "here": True}] if used else []
    return {"key": name, "name": name, "role": role, "tag": role, "best": best, "best_kind": "css-path" if fragile else "role",
            "fragile": fragile, "control": control, "selectors": 2, "unique_selectors": 1, "states": [1], "used_by": used_by,
            "used_here": used, "hidden": False, "visibility": "visible", "reason": None, "rendering": None, "box": None}


PAGE = {"display_name": "Home", "tests": ["checkout"], "roles": ["button", "link", "heading"],
        "summary": {"elements": 5, "states": 1, "used": 2, "same_selector_elsewhere": 0, "fragile_controls": 2,
                    "fragile_content": 1, "no_unique_selector": 0, "hidden": 0},
        "elements": [element("Save", "button", 'role=button[name="Save"]', False, used=True),
                     element("Cancel", "button", "div > button", True, used=True),
                     element("Help", "link", "div > a", True),
                     element("Title", "heading", "h1", True, control=False),
                     element("Next", "link", 'role=link[name="Next"]', False)]}


def locator(key, selector, element_type, template=False):
    return {"key": key, "page": "Home", "name": key.split("::")[1], "selector": selector, "kind": None, "template": template,
            "element_type": element_type, "status": "healthy", "tests": ["checkout"], "uses": [{"test": "checkout", "label": "1"}],
            "history": [], "issues": [], "check": None}


LOCATORS = {"counts": {}, "labels": {}, "fixes": [], "crawl": None,
            "locators": [locator("Home::SAVE_BUTTON", 'role=button[name="Save"]', "Button"),
                         locator("Home::MENU_TAB", "role=tab[name=\"Menu\"]", "Tab"),
                         locator("Home::NAME_FIELD", "id=name", "Text box"),
                         locator("Home::ITEM", "text=${ITEM}", None, template=True),
                         locator("Home::OLD", "id=old", None)]}


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ElementCatalogScreens(unittest.TestCase):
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
        self.context = _browser.new_context(viewport={"width": 1400, "height": 900})
        self.context.add_init_script("localStorage.setItem('qeip.app', 'demo')")
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(f"script error: {e}"))
        self.page.route(re.compile(r".*/api/elements/page/demo/home(\?.*)?$"), lambda r: r.fulfill(json=PAGE))
        self.page.route(re.compile(r".*/api/elements/locators(\?.*)?$"), lambda r: r.fulfill(json=LOCATORS))
        self.loads = 0

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def open(self, route):
        self.loads += 1
        self.page.goto(f"{self.base}?visit={self.loads}{route}")
        self.page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        self.page.wait_for_timeout(300)

    # NEW-152
    def names(self):
        return [t.strip() for t in self.page.locator('#page [data-pane="page"] tbody tr td:first-child').all_inner_texts()]

    def test_hide_fragile_locators_leaves_out_position_based_selectors_and_counts_them(self):
        self.open("#/disc/elements/home")
        box = self.page.locator('#page [data-pane="page"]')
        self.assertEqual(len(self.names()), 5)
        tick = box.locator("[data-fnofragile]")
        expect(tick).not_to_be_checked()
        expect(box.locator("[data-fnote]")).to_have_text("")
        tick.check()
        self.assertEqual([n.split()[-1] for n in self.names()], ["Save", "Next"])
        expect(box.locator("[data-fnote]")).to_have_text("(3 hidden)")
        self.assertEqual(self.page.evaluate("location.hash").count("page.nofragile=1"), 1, "kept in the address")
        tick.uncheck()
        self.assertEqual(len(self.names()), 5)
        expect(box.locator("[data-fnote]")).to_have_text("")

    def test_the_tick_combines_with_every_show_choice(self):
        self.open("#/disc/elements/home")
        box = self.page.locator('#page [data-pane="page"]')
        box.locator("[data-fnofragile]").check()
        for show, left, hidden in (("all", ["Save", "Next"], 3), ("used", ["Save"], 1), ("unused", ["Next"], 2),
                                   ("fragile", [], 2), ("content", [], 1)):
            with self.subTest(show=show):
                box.locator("[data-filter]").select_option(show)
                self.assertEqual([n.split()[-1] for n in self.names()], left)
                expect(box.locator("[data-fnote]")).to_have_text(f"({hidden} hidden)")
        box.locator("[data-filter]").select_option("fragile")
        box.locator("[data-fnofragile]").uncheck()
        self.assertEqual(len(self.names()), 2, "the existing fragile choice still lists the fragile controls")

    def test_an_address_with_the_tick_opens_with_it_on(self):
        self.open("#/disc/elements/home?page.nofragile=1&page.show=used")
        box = self.page.locator('#page [data-pane="page"]')
        expect(box.locator("[data-fnofragile]")).to_be_checked()
        self.assertEqual([n.split()[-1] for n in self.names()], ["Save"])

    # NEW-163
    def test_the_kind_column_names_what_the_element_is(self):
        self.open("#/disc/elements")
        rows = self.page.locator('#page [data-pane="used"] tbody tr')
        expect(rows).to_have_count(5)
        header = [h.strip() for h in self.page.locator('#page [data-pane="used"] thead th').all_inner_texts()]
        col = next(i for i, h in enumerate(header) if h.startswith("Kind"))
        kinds = [c.strip() for c in self.page.locator(f'#page [data-pane="used"] tbody tr td:nth-child({col + 1})').all_inner_texts()]
        self.assertEqual(kinds, ["Button", "Tab", "Text box", "data template", "-"])
        never = self.page.locator(f'#page [data-pane="used"] tbody tr:nth-child(5) td:nth-child({col + 1}) span')
        expect(never).to_have_attribute("title", "No crawl recorded this element, so its type is not known")


if __name__ == "__main__":
    unittest.main()
