"""
FEA-03, FEA-04, FEA-05, FEA-07 in a real browser: the tests of a page, the path between two pages, two crawls
compared, and the downloads of the map and of a list. A throwaway server (temp repository, port 0).

Run (agent/intelligence/tests):
    python -m unittest test_ui_map_tools -v
"""

import csv
import io
import json
import os
import re
import shutil
import threading
import unittest

import helpers
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server
from test_page_scans import make_repo
from test_ui_flows import add_link_map_pages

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


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class MapToolsScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        _, crawl, _ = make_repo(cls.paths)
        add_link_map_pages(crawl)
        helpers.write(cls.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 1, "page": "shoes", "n": 1, "scan": "s"}]})
        helpers.write(cls.paths.generated / "buy" / "test_case.checks.json", {"steps": [{"step": 1, "description": "Pick the shoes"}]})
        # an older crawl: no hats page
        old = cls.paths.crawl_out / "demo_old"
        shutil.copytree(crawl, old)
        shutil.rmtree(old / "hats")
        site = json.loads((old / "site.json").read_text(encoding="utf-8"))
        helpers.write(old / "site.json", [e for e in site if e["folder"] != "hats"])
        summary = json.loads((old / "page_summary.json").read_text(encoding="utf-8"))
        summary.pop("hats")
        helpers.write(old / "page_summary.json", summary)
        for f in old.iterdir():                  # the older crawl is older: the map opens on the newer one
            if f.is_file():
                os.utime(f, (1700000000, 1700000000))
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
        self.context = _browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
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

    def download_text(self, button):
        with self.page.expect_download() as d:
            button.click()
        with open(d.value.path(), encoding="utf-8") as f:
            return d.value.suggested_filename, f.read()

    # FEA-03
    def test_a_page_lists_the_tests_that_act_on_it(self):
        self.open("#/disc/map/shoes")
        rows = self.page.locator("[data-ptests] tbody tr")
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text("buy")
        expect(rows.first).to_contain_text("Pick the shoes")
        expect(rows.first.locator("a")).to_have_attribute("href", "#/exec/results/buy")
        self.open("#/disc/map/hats")
        expect(self.page.locator("[data-ptests] [data-list-state='empty']")).to_contain_text("No test acts on this page")

    def test_the_map_panel_lists_them_too(self):
        self.open("#/disc/map?links=map&page=shoes")
        panel = self.page.locator(".lm-panel")
        expect(panel.locator("tbody tr")).to_have_count(1)
        expect(panel).to_contain_text("Tests covering this page")

    # FEA-04
    def test_the_path_between_two_pages_names_each_hop(self):
        self.open("#/disc/map?links=map")
        self.page.locator("[data-path] summary").click()
        self.page.fill("[data-from]", "home")
        self.page.fill("[data-to]", "cart")
        self.page.click("[data-find]")
        rows = self.page.locator("[data-path] [data-result] tbody tr")
        expect(rows).to_have_count(2)
        expect(rows.nth(0)).to_contain_text("shoes")
        expect(rows.nth(1)).to_contain_text("cart")
        self.page.fill("[data-to]", "nothing here")
        self.page.click("[data-find]")
        expect(self.page.locator("[data-path] [data-result] .note.bad")).to_contain_text("Choose two pages")

    # FEA-05
    def test_two_crawls_compared_as_a_filtered_list(self):
        self.open("#/disc/map")
        self.page.click("[data-view=compare]")
        self.page.wait_for_selector("[data-compareview] [data-list-state]")
        self.page.select_option("[data-before]", index=1)
        self.page.select_option("[data-after]", index=0)
        self.page.wait_for_timeout(500)
        text = self.page.locator("[data-compareview]").inner_text()
        # which crawl is newer depends on the files: either way the one page that differs is listed
        self.assertIn("hats", text)
        self.assertTrue("1 added" in text or "1 removed" in text, text)
        self.page.select_option("[data-kind]", "changed")
        expect(self.page.locator("[data-compareview] [data-list-state='empty']")).to_be_visible()

    # FEA-07
    def test_downloads_hold_what_the_screen_shows(self):
        self.open("#/disc/map?links=map")
        name, text = self.download_text(self.page.locator("[data-md=pages-csv]"))
        self.assertEqual(name, "link-map-pages-demo.csv")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual({r["Folder"] for r in rows}, {"home", "shoes", "hats", "cart", "help"})
        self.assertEqual(list(rows[0]), ["Folder", "Name", "Page type", "Address", "Tests", "Links out", "Links in"])
        name, text = self.download_text(self.page.locator("[data-md=json]"))
        data = json.loads(text)
        self.assertEqual(len(data["pages"]), 5)
        self.assertIn({"From": "home", "To": "shoes"}, data["links"])

    # FEA-07
    def test_a_picture_of_the_view_is_a_png_with_a_background(self):
        self.open("#/disc/map?links=map")
        self.page.wait_for_selector("canvas.lm-main")
        with self.page.expect_download() as d:
            self.page.click("[data-md=picture]")
        self.assertEqual(d.value.suggested_filename, "link-map-demo.png")
        with open(d.value.path(), "rb") as f:
            self.assertEqual(f.read(8), bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]))

    def test_a_list_downloads_its_rows_and_makes_formulas_text(self):
        self.open("#/disc/map/shoes")
        out = self.page.evaluate("""async () => {
          const m = await import('/js/list.js');
          const cols = [{ label: 'Name', key: 'name' }, { label: 'Open', html: () => '<a>x</a>' }];
          return { csv: m.rowsToCsv(cols, [{ name: '=1+1' }, { name: 'a, "b"' }]), json: m.rowsToJson(cols, [{ name: 'z' }]) };
        }""")
        self.assertEqual(out["csv"], "Name\r\n'=1+1\r\n\"a, \"\"b\"\"\"\r\n", "the html-only column is left out, a formula made text")
        self.assertEqual(json.loads(out["json"]), [{"Name": "z"}])
        name, text = self.download_text(self.page.locator("[data-ptests] [data-dl=csv]"))
        self.assertEqual(name, "tests-of-shoes.csv")
        self.assertTrue(text.startswith("Name,Kind,Steps on this page"))

    # FEA-10
    def test_the_header_search_finds_pages_and_tests_in_groups_and_opens_them(self):
        self.open("#/disc/map")
        box = self.page.locator("#gsInput")
        box.fill("shoes")
        group = self.page.locator("#gsList .gs-group")
        expect(group.filter(has_text="Pages")).to_have_count(1)
        option = self.page.locator("#gsList [role=option]", has_text="shoes").first
        expect(option).to_contain_text("page of demo")
        option.dispatch_event("mousedown")
        self.page.wait_for_function("location.hash === '#/disc/map/shoes'")
        box.fill("buy")
        expect(self.page.locator("#gsList .gs-group").filter(has_text="Test cases")).to_have_count(1)

    # GAP-18
    def failed_run(self, text):
        log = self.paths.data / "failed-run.log"
        log.write_text(text, encoding="utf-8")
        job = self.p.store.create_job("run", app="demo", env="default", title="Nightly checkout", command=["x"], log_path=log)
        self.p.store.update_job(job, status="FAILED")
        return job

    def test_a_failed_run_offers_raise_a_defect_with_the_failure_filled_in(self):
        self.p.settings.save({"links.defect_create": "https://tracker.example.com/new?summary={title}&description={description}",
                              "links.defect_view": "https://tracker.example.com/browse/{key}"})
        try:
            job = self.failed_run("!! failed [run] checkout: the Pay button was not found\n")
            # every link the screen ever draws is noted: none may be drawn without the failure line
            self.page.add_init_script("""window.__raised = [];
              new MutationObserver(() => { for (const a of document.querySelectorAll('[data-raise]')) window.__raised.push(a.getAttribute('href')); })
                .observe(document, { subtree: true, childList: true, attributes: true });""")
            self.open(f"#/exec/runs/{job}")
            link = self.page.locator("[data-raise]")
            expect(link).to_have_text("Raise a defect")
            # NEW-224: the link carries the failure whenever it is there at all (waits, never reads it too early)
            expect(link).to_have_attribute("href", re.compile(r"the%20Pay%20button%20was%20not%20found"))
            href = link.get_attribute("href")
            self.assertTrue(href.startswith("https://tracker.example.com/new?summary=Nightly%20checkout%20failed&description="), href)
            seen = self.page.evaluate("window.__raised")
            self.assertTrue(seen and all("the%20Pay%20button%20was%20not%20found" in h for h in seen), seen)
            self.assertIn("rel", link.evaluate("e => e.getAttributeNames()"))
            self.page.fill("[data-dkey]", "BUG-7")
            expect(self.page.locator("[data-dopen]")).to_have_attribute("href", "https://tracker.example.com/browse/BUG-7")
            done = self.p.store.create_job("run", app="demo", title="fine", command=["x"])
            self.p.store.update_job(done, status="DONE")
            self.open(f"#/exec/runs/{done}")
            expect(self.page.locator("[data-raise]")).to_have_count(0)           # only a failed run offers one
        finally:
            self.p.settings.save({"links.defect_create": "", "links.defect_view": ""})

    def test_without_the_settings_there_is_no_link_and_a_test_has_its_own(self):
        job = self.failed_run("!! failed [run] x: y\n")
        self.open(f"#/exec/runs/{job}")
        expect(self.page.locator("[data-raise]")).to_have_count(0)
        self.p.settings.save({"links.test_view": "https://tm.example.com/tests/{key}"})
        try:
            self.open("#/build/cases/buy")
            expect(self.page.locator("[data-tmlink]")).to_have_attribute("href", "https://tm.example.com/tests/buy")
        finally:
            self.p.settings.save({"links.test_view": ""})

    def test_the_menu_has_no_release_verdict_or_baseline_screen_and_reports_is_named_reports(self):
        self.open("#/exec/runs")
        found = self.page.evaluate("""async () => {
          const m = await import('/js/nav.js');
          const f = (s, i) => { const r = m.findItem(s, i); return r && r.item.id === i ? r.item.name : null; };
          return { ready: f('exec', 'ready'), baselines: f('ins', 'baselines'), reports: f('ins', 'reports'),
                   names: m.sidebarNav(() => true).flatMap((s) => s.items.map((i) => i.name)) };
        }""")
        self.assertIsNone(found["ready"])
        self.assertIsNone(found["baselines"])
        self.assertEqual(found["reports"], "Reports")
        self.assertFalse([n for n in found["names"] if "readiness" in n.lower() and n != "Local readiness"], found["names"])

    def test_a_tester_lands_on_the_runs_and_the_menu_for_that_role_has_no_administration(self):
        self.open("#/exec/runs")
        menu = self.page.evaluate("""async () => {
          const m = await import('/js/nav.js');
          const tester = ['exec.view', 'exec.run', 'exec.triage'];
          return { screens: m.sidebarNav((p) => tester.includes(p)).flatMap((s) => s.items.map((i) => s.id + '/' + i.id)),
                   land: m.landingRoute((p) => tester.includes(p)) };
        }""")
        self.assertEqual(menu["land"], "#/exec/runs")
        self.assertIn("exec/runs", menu["screens"])
        self.assertNotIn("exec/mine", menu["screens"])
        self.assertFalse([s for s in menu["screens"] if s.startswith(("admin/", "disc/", "build/", "asb/"))], menu["screens"])

if __name__ == "__main__":
    unittest.main()
