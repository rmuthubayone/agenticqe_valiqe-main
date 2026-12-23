"""
The screens' modules (ARC-24): no screen file grows past about a thousand lines (the large ones are split by
screen), and every module the page can load loads in a real browser and gives every name another module
imports from it - a split that left a name behind fails here, before a person opens the screen that needs it.

Skipped when Playwright (with Chromium) is not installed.

Run (agent/intelligence/tests):
    python -m unittest test_ui_modules
"""

import re
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None

UI = helpers.PLATFORM / "ui"
MOST_LINES = 1000
IMPORT = re.compile(r"^\s*(?:import|export)\s*\{([^}]*)\}\s*from\s*\"([^\"]+)\";", re.M)


def modules():
    return sorted(p for p in (UI / "js").rglob("*.js"))


def imported_names():
    """{module path as the page serves it: {names other modules import from it}}"""
    out = {}
    for path in modules():
        for names, target in IMPORT.findall(path.read_text(encoding="utf-8")):
            served = "/" + (path.parent / target).resolve().relative_to(UI.resolve()).as_posix()
            wanted = {n.strip().split(" as ")[0] for n in names.split(",") if n.strip()}
            out.setdefault(served, set()).update(wanted)
    return out


class ModuleSizeTests(unittest.TestCase):
    def test_no_screen_file_is_over_a_thousand_lines(self):
        big = {p.name: n for p in modules() if (n := len(p.read_text(encoding="utf-8").splitlines())) > MOST_LINES}
        self.assertEqual(big, {}, "split a screen file this large by screen")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ModuleLoadTests(unittest.TestCase):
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

    def test_every_module_loads_and_gives_the_names_imported_from_it(self):
        context = self.browser.new_context()
        page = context.new_page()
        try:
            page.goto(self.base + "#/help")
            page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
            wanted = imported_names()
            served = ["/" + p.relative_to(UI).as_posix() for p in modules()]
            self.assertIn("/js/views/jobdetail.js", served, "the job screens are split by screen")
            for path in served:
                with self.subTest(module=path):
                    got = page.evaluate("""async (path) => {
                        try { return { names: Object.keys(await import(path)) }; }
                        catch (e) { return { error: String(e) }; } }""", path)
                    self.assertNotIn("error", got, got.get("error"))
                    missing = sorted(wanted.get(path, set()) - set(got["names"]))
                    self.assertEqual(missing, [], f"names imported from {path} that it does not give")
        finally:
            context.close()


if __name__ == "__main__":
    unittest.main()
