"""
ARC-62: the list screens moved onto the shared list block (ui/js/list.js listBlock). Each is opened in a real
browser against a temporary server of its own (a free port), its data answered by the test (page.route), and
checked for what it lists, that it pages, its empty state and its error state (with a way to try again).
"""

import json
import threading
import time
import unittest

import helpers

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover - the venv has it
    sync_playwright = None


def approval(i):
    return {"id": f"a{i}", "kind": "run", "app": f"app{i}", "env": "test", "asked_at": 1700000000 + i * 86400,
            "asked_by": "someone", "status": "approved", "jobs": []}


SORT_BY = {"approvals": "asked"}        # a heading of a column that sorts

# screen: (module, function, api path, body of a list of n rows, a word each row shows, the empty words)
SCREENS = {
    "approvals": ("approvals.js", "approvals", "**/api/approvals", lambda n: {"approvals": [approval(i) for i in range(n)]},
                  "app", "Nothing has asked for an approval yet."),
}


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ListScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        paths = cls._repo.__enter__()
        from qeip.api import Platform, register_routes
        from qeip.web import Router, make_server
        cls.p = Platform(paths, start_threads=False)
        router = Router()
        register_routes(router, cls.p)
        cls.server = make_server(router, helpers.PLATFORM / "ui", port=0)       # port 0: a free one, never a portal's
        cls.p.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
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

    def open(self, name, answer):
        """The screen drawn in a box of a new page; answer(route) replies to its data request."""
        module, function, pattern = SCREENS[name][:3]
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.route(pattern, answer)
        page.goto(f"http://127.0.0.1:{self.p.port}/")
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        page.evaluate("""([module, fn]) => import('/js/views/' + module).then((m) => {
            const box = document.createElement('div');
            box.id = 'under-test';
            document.body.appendChild(box);
            m[fn](box, {}, '');
        })""", [module, function])
        return page

    @staticmethod
    def json(body, status=200):
        return lambda route, request=None: route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    def state(self, page, want):
        page.wait_for_selector(f'#under-test [data-list-state="{want}"]', timeout=10000)
        return page.inner_text("#under-test")

    def test_each_screen_lists_its_rows_and_pages(self):
        for name, (_, _, _, rows, word, _) in SCREENS.items():
            with self.subTest(name):
                page = self.open(name, self.json(rows(12)))
                text = self.state(page, "rows")
                self.assertIn(word, text)
                self.assertEqual(page.locator("#under-test tbody tr").count(), 10, "ten rows a page")
                self.assertIn("1–10 of 12", text)
                page.click("#under-test [data-next]")
                self.assertEqual(page.locator("#under-test tbody tr").count(), 2)
                self.assertIn("11–12 of 12", page.inner_text("#under-test"))

    def test_each_screen_sorts_by_a_heading(self):
        for name, (_, _, _, rows, _, _) in SCREENS.items():
            with self.subTest(name):
                page = self.open(name, self.json(rows(3)))
                self.state(page, "rows")
                first = page.locator("#under-test tbody tr").first.inner_text()
                heading = page.locator(f'#under-test button.thsort[data-sort-col="{SORT_BY[name]}"]')
                heading.click()
                heading.click()          # the second click sorts the other way
                self.assertNotEqual(page.locator("#under-test tbody tr").first.inner_text(), first)

    def test_each_screen_says_so_when_there_is_nothing(self):
        for name, (_, _, _, rows, _, empty) in SCREENS.items():
            with self.subTest(name):
                page = self.open(name, self.json(rows(0)))
                self.assertIn(empty, self.state(page, "empty"))

    def test_each_screen_shows_the_loading_state_then_an_error_with_a_way_to_try_again(self):
        for name, (_, _, _, rows, word, _) in SCREENS.items():
            with self.subTest(name):
                calls = []

                def answer(route, request=None, rows=rows):
                    calls.append(1)
                    if len(calls) == 1:
                        return route.fulfill(status=500, content_type="application/json",
                                             body=json.dumps({"error": "the server is busy"}))
                    return route.fulfill(status=200, content_type="application/json", body=json.dumps(rows(2)))

                page = self.open(name, answer)
                self.assertIn("the server is busy", self.state(page, "error"))
                page.click("#under-test [data-retry]")
                self.assertIn(word, self.state(page, "rows"), "the second try lists")
                self.assertEqual(len(calls), 2)

    # ---- the screens that filter, sort and page the rows they already hold (ARC-62): each is drawn by the real screen
    # code in a box, its data answered by the test.

    def mount(self, module, call, routes):
        """Call a function of the module, ("name", [arguments]), where the argument "BOX" is a box of the page (the
        content policy allows no script text); a function it returns is called too (a list's load). Data requests are
        answered by routes."""
        page = self.browser.new_page()
        self.addCleanup(page.close)
        for pattern, answer in routes:
            page.route(pattern, answer)
        page.goto(f"http://127.0.0.1:{self.p.port}/")
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        page.evaluate("""([module, [fn, args]]) => import('/js/views/' + module).then((m) => {
            const box = document.createElement('div');
            box.id = 'under-test';
            document.body.appendChild(box);
            const out = m[fn](...args.map((a) => (a === 'BOX' ? box : a)));
            return Promise.resolve(out).then((r) => (typeof r === 'function' ? r() : r));
        })""", [module, call])
        return page

    @staticmethod
    def wait_count(page, selector, want):
        for _ in range(100):
            if page.locator(selector).count() == want:
                return
            time.sleep(0.1)
        raise AssertionError(f"{selector}: {page.locator(selector).count()} matches, wanted {want}")

    def pages_and_sorts(self, page, scope, rows, total, heading, word):
        """12 rows: ten on the first page, the rest on the next; a heading sorts every row, not only the page."""
        page.wait_for_selector(f"{scope} {rows}", timeout=10000)
        self.assertEqual(page.locator(f"{scope} {rows}").count(), 10, "ten rows a page")
        self.assertIn(f"1–10 of {total}", page.inner_text(scope))
        first = page.locator(f"{scope} {rows}").first.inner_text()
        page.locator(f"{scope} [data-next]").first.click()
        self.assertEqual(page.locator(f"{scope} {rows}").count(), total - 10)
        self.assertIn(f"11–{total} of {total}", page.inner_text(scope))
        page.locator(f"{scope} [data-prev]").first.click()
        self.assertEqual(page.locator(f"{scope} {rows}").first.inner_text(), first)
        if heading:
            button = page.locator(f'{scope} button.thsort[data-sort-col="{heading}"]')
            button.click()
            button.click()
            self.assertNotEqual(page.locator(f"{scope} {rows}").first.inner_text(), first, "sorted by the heading")
            self.assertTrue(page.evaluate("() => document.activeElement.classList.contains('thsort')"),
                            "the focus stays on the heading after the list is drawn again")
        self.assertIn(word, page.inner_text(scope))

    def test_test_cases_list_pages_sorts_filters_and_says_when_none(self):
        def case(i):
            return {"name": f"case {i:02d}", "objective": f"objective {i}", "steps": 3, "problems": [], "warnings": [],
                    "published": bool(i % 2), "built_at": 1700000000, "last_report": None, "file": f"/x/case{i}.csv"}
        tests = [case(i) for i in range(12)]
        routes = [("**/api/testcases*", self.json({"tests": tests, "errors": []})),
                  ("**/api/deleted-testcases*", self.json([])), ("**/api/unassigned-testcases*", self.json([]))]
        page = self.mount("testcases.js", ("testCases", ["BOX", {"app": ""}, None]), routes)
        self.pages_and_sorts(page, "#under-test [data-table]", "tbody tr", 12, "name", "case")
        page.fill("#under-test [data-q]", "case 03")
        self.wait_count(page, "#under-test [data-table] tbody tr", 1)
        page.fill("#under-test [data-q]", "nothing like this")
        self.assertIn("No test case matches", page.inner_text("#under-test [data-table]"))
        empty = self.mount("testcases.js", ("testCases", ["BOX", {"app": ""}, None]),
                           [("**/api/testcases*", self.json({"tests": [], "errors": []})),
                            ("**/api/deleted-testcases*", self.json([])), ("**/api/unassigned-testcases*", self.json([]))])
        empty.wait_for_selector("#under-test [data-list-state=empty]")
        self.assertIn("No test cases for this application yet", empty.inner_text("#under-test"))

    def test_job_history_lists_pages_sorts_filters_and_has_an_error_state_with_try_again(self):
        def job(i):
            return {"id": f"j{i}", "title": f"Job {i:02d}", "kind": "run", "env": "test", "status": "DONE",
                    "created_at": 1700000000 + i, "started_at": 1700000000 + i, "ended_at": 1700000100 + i, "summary": {}}
        page = self.mount("joblists.js", ("jobHistory", ["BOX", "run"]), [("**/api/jobs*", self.json([job(i) for i in range(12)]))])
        self.pages_and_sorts(page, "#under-test", "tbody tr", 12, "job", "Job")
        page.fill("#under-test [data-q]", "job 04")
        self.wait_count(page, "#under-test tbody tr", 1)
        page.fill("#under-test [data-q]", "zzz")
        self.assertIn("No job matches this filter.", page.inner_text("#under-test"))
        empty = self.mount("joblists.js", ("jobHistory", ["BOX", "run"]), [("**/api/jobs*", self.json([]))])
        empty.wait_for_selector("#under-test [data-list-state=empty]")
        self.assertIn("No jobs yet.", empty.inner_text("#under-test"))
        calls = []

        def answer(route, request=None):
            calls.append(1)
            if len(calls) == 1:
                return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "the server is busy"}))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps([job(1)]))
        failing = self.mount("joblists.js", ("jobHistory", ["BOX", "run"]), [("**/api/jobs*", answer)])
        self.assertIn("the server is busy", self.state(failing, "error"))
        failing.click("#under-test [data-retry]")
        self.assertIn("Job 01", self.state(failing, "rows"))

    def test_crawl_health_findings_list_pages_filters_and_says_when_none(self):
        def finding(i):
            return {"id": f"f{i}", "title": f"Finding {i:02d}", "severity": "warn", "label": "Slow page", "source": "crawl",
                    "kind": "slow", "count": 1, "pages": [], "known": False, "new": False}

        def data(findings, **crawl):
            return {"check": None, "checks": [], "findings": findings, "known": 0, "counts": [], "candidates": 0, "slow_load_s": 3,
                    "gone": [], "crawl": {"state": "done", "running": None, "source": "crawl1", "at": 1700000000, **crawl}}
        page = self.mount("health.js", ("health", ["BOX", {"app": "shop"}, ""]),
                          [("**/api/crawl-health/shop*", self.json(data([finding(i) for i in range(12)])))])
        page.wait_for_selector("#under-test [data-list] .item", timeout=10000)
        self.assertEqual(page.locator("#under-test [data-list] .item").count(), 10)
        self.assertIn("1–10 of 12", page.inner_text("#under-test [data-pager]"), "the pager above the list")
        page.locator("#under-test [data-list] [data-next]").click()
        self.assertEqual(page.locator("#under-test [data-list] .item").count(), 2)
        page.fill("#under-test [data-q]", "finding 03")
        self.wait_count(page, "#under-test [data-list] .item", 1)
        page.fill("#under-test [data-q]", "nothing like this")
        self.assertIn("No finding matches the filters.", page.inner_text("#under-test [data-list]"))
        empty = self.mount("health.js", ("health", ["BOX", {"app": "shop"}, ""]), [("**/api/crawl-health/shop*", self.json(data([])))])
        empty.wait_for_selector("#under-test [data-list-state=empty]")
        self.assertIn("No findings.", empty.inner_text("#under-test [data-list]"))
        failing = self.mount("health.js", ("health", ["BOX", {"app": "shop"}, ""]),
                             [("**/api/crawl-health/shop*", self.json({"error": "the server is busy"}, 500))])
        failing.wait_for_selector("#under-test .note.bad")
        self.assertIn("the server is busy", failing.inner_text("#under-test"))

    def test_element_catalog_lists_pages_sorts_filters_and_has_an_error_state_with_try_again(self):
        def locator(i):
            return {"key": f"k{i}", "page": "Home", "name": f"Field {i:02d}", "selector": f"#f{i}", "kind": "id", "template": False,
                    "tests": ["case a"], "uses": [{"test": "case a", "label": "step"}], "status": "healthy", "history": []}

        def element(i):
            return {"key": f"e{i}", "name": f"Button {i:02d}", "role": "button", "tag": "button", "best": f"#b{i}", "best_kind": "id",
                    "fragile": False, "control": True, "selectors": 1, "unique_selectors": 1, "used_by": [], "used_here": False,
                    "hidden": False, "states": [1], "page_count": 2, "pages": [{"folder": "home", "name": "Home"}], "box": None}
        locators = {"locators": [locator(i) for i in range(12)], "labels": {}, "counts": {}, "fixes": []}
        site = {"summary": {"pages": 5, "shared": 12, "on_every_page": 0, "used": 0, "fragile_controls": 0, "elements": 12},
                "elements": [element(i) for i in range(12)], "tests": [], "roles": ["button"]}
        one = {"display_name": "Home", "summary": {"elements": 12, "states": 1, "used": 0, "same_selector_elsewhere": 0, "fragile_controls": 0,
                                                    "fragile_content": 0, "no_unique_selector": 0, "hidden": 0},
               "elements": [element(i) for i in range(12)], "tests": [], "roles": ["button"]}
        routes = [("**/api/elements/locators*", self.json(locators)), ("**/api/elements/site/*", self.json(site)),
                  ("**/api/elements/page/shop/home*", self.json(one))]
        page = self.mount("elements.js", ("catalog", ["BOX", {"app": "shop"}, None]), routes)
        self.pages_and_sorts(page, "#under-test [data-pane=used]", "tbody tr", 12, "element", "Field")
        page.click("#under-test a[data-tab=site]")
        self.pages_and_sorts(page, "#under-test [data-pane=site]", "tbody tr", 12, "element", "Button")
        page.fill("#under-test [data-pane=site] [data-fq]", "button 03")
        self.wait_count(page, "#under-test [data-pane=site] tbody tr", 1)
        page.fill("#under-test [data-pane=site] [data-fq]", "nothing like this")
        self.wait_count(page, "#under-test [data-pane=site] tbody tr", 0)
        self.assertIn("No element matches the filter.", page.inner_text("#under-test [data-pane=site]"))
        one_page = self.mount("elements.js", ("catalog", ["BOX", {"app": "shop"}, "home"]), routes)
        self.pages_and_sorts(one_page, "#under-test [data-pane=page]", "tbody tr", 12, "element", "Button")
        empty = self.mount("elements.js", ("catalog", ["BOX", {"app": "shop"}, None]),
                           [("**/api/elements/locators*", self.json({**locators, "locators": []}))])
        empty.wait_for_selector("#under-test [data-list-state=empty]")
        self.assertIn("No built test yet.", empty.inner_text("#under-test [data-pane=used]"))
        calls = []

        def answer(route, request=None):
            calls.append(1)
            if len(calls) == 1:
                return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "the server is busy"}))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(locators))
        failing = self.mount("elements.js", ("catalog", ["BOX", {"app": "shop"}, None]), [("**/api/elements/locators*", answer)])
        self.assertIn("the server is busy", self.state(failing, "error"))
        failing.click("#under-test [data-retry]")
        self.assertIn("Field 00", self.state(failing, "rows"))

    def test_the_link_tables_of_the_application_map_page_and_say_when_none(self):
        def edge(i):
            return {"from": "a", "to": "b", "pages": 10 - i, "of": 20, "targets": i + 1,
                    "example": {"from": {"folder": f"f{i}", "name": f"From {i:02d}"}, "to": {"folder": f"t{i}", "name": f"To {i:02d}"}}}
        g = {"has_page_summary": True, "pages": 40, "nodes": [{"type": "a", "name": "Alpha", "pages": 20, "linked_from": 1, "links_to": 1},
                                                              {"type": "b", "name": "Beta", "pages": 20, "linked_from": 1, "links_to": 0}],
             "edges": [edge(i) for i in range(12)],
             "site_wide": [{"folder": f"s{i}", "name": f"Shared {i:02d}", "linked_from": 30} for i in range(12)]}
        page = self.mount("appmap.js", ("linkTable", ["BOX", g, None]), [])
        page.wait_for_selector("#under-test [data-lrows] tbody tr", timeout=10000)
        self.assertEqual(page.locator("#under-test [data-lrows] tbody tr").count(), 10)
        self.assertIn("12 links between page types", page.inner_text("#under-test [data-lrows]"))
        self.assertIn("1–10 of 12", page.inner_text("#under-test [data-lpager]"))
        page.locator("#under-test [data-lrows] [data-next]").first.click()
        self.assertEqual(page.locator("#under-test [data-lrows] tbody tr").count(), 2)
        page.select_option("#under-test [data-lsort]", "targets")                   # the Sort choice orders every row
        self.assertIn("From 11", page.locator("#under-test [data-lrows] tbody tr").first.inner_text())
        self.assertEqual(page.locator("#under-test [data-lsite] tbody tr").count(), 10, "the header and footer pages page too")
        page.locator("#under-test [data-lsite] [data-next]").first.click()
        self.assertEqual(page.locator("#under-test [data-lsite] tbody tr").count(), 2)
        none = {**g, "edges": [], "site_wide": []}
        empty = self.mount("appmap.js", ("linkTable", ["BOX", none, None]), [])
        empty.wait_for_selector("#under-test [data-lrows] [data-list-state=empty]")
        self.assertIn("No links between page types in this crawl.", empty.inner_text("#under-test [data-lrows]"))
        self.assertIn("No page is linked from most pages.", empty.inner_text("#under-test [data-lsite]"))

    def test_the_crawl_completeness_lists_page_and_say_when_none(self):
        def gap(i):
            return {"folder": f"p{i}", "name": f"Gap {i:02d}", "actions_not_tried": i, "states_not_explored": 1, "why": {}, "passes": 1}

        def data(gaps, failed):
            return {"has_coverage": True, "verdict": "complete", "pending": 0, "source": {"id": "crawl1"}, "sources": [], "gaps": gaps,
                    "failed": failed, "retry": 0, "complete": 1, "scan_only": 0, "site_broken": 0, "deeper": 0, "left_by_time": 0,
                    "running": None, "last_job": None, "file": "x", "at": 1700000000, "states": {"pages": 0, "total": {}, "by_depth": []},
                    "link_levels": None, "not_crawled": {}, "test_gaps": [], "actions_not_tried": 0}
        failed = [{"folder": f"x{i}", "name": f"Failed {i:02d}", "error": "boom", "error_text": "boom"} for i in range(11)]
        page = self.mount("completeness.js", ("completenessPage", ["BOX", {"app": "shop"}]),
                          [("**/api/appmap/shop/completeness*", self.json(data([gap(i) for i in range(12)], failed)))])
        page.wait_for_selector("#under-test [data-listbox] tbody tr", timeout=10000)
        self.assertEqual(page.locator("#under-test [data-listbox] tbody tr").count(), 10)
        self.assertIn("1–10 of 12", page.inner_text("#under-test [data-lpager]"))
        page.click("#under-test [data-lpager] [data-next]")
        self.assertEqual(page.locator("#under-test [data-listbox] tbody tr").count(), 2)
        heading = page.locator('#under-test [data-listbox] button.thsort[data-sort-col="actions-not-tried"]')
        heading.click()
        heading.click()                                                                 # every row sorted, the highest first
        self.assertIn("Gap 11", page.locator("#under-test [data-listbox] tbody tr").first.inner_text())
        page.click("#under-test [data-list=failed]")                                  # the other list: its own rows, from page 1
        self.wait_count(page, "#under-test [data-listbox] tbody tr", 10)
        self.assertIn("1–10 of 11", page.inner_text("#under-test [data-lpager]"))
        empty = self.mount("completeness.js", ("completenessPage", ["BOX", {"app": "shop"}]),
                           [("**/api/appmap/shop/completeness*", self.json(data([], [])))])
        empty.wait_for_selector("#under-test [data-list-state=empty]")
        self.assertIn("No page has gaps.", empty.inner_text("#under-test [data-listbox]"))
        empty.click("#under-test [data-list=failed]")
        self.assertIn("No page failed.", empty.inner_text("#under-test [data-listbox]"))
        failing = self.mount("completeness.js", ("completenessPage", ["BOX", {"app": "shop"}]),
                             [("**/api/appmap/shop/completeness*", self.json({"error": "the server is busy"}, 500))])
        failing.wait_for_selector("#under-test .note.bad")
        self.assertIn("the server is busy", failing.inner_text("#under-test"))

    def test_the_scenario_builder_modules_load_and_keep_the_names_the_portal_imports(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{self.p.port}/")
        page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=15000)
        names = page.evaluate("""() => import('/js/views/e2e.js').then((m) => Object.keys(m).sort())""")
        # the single-framework scripts screen was removed on the owner's word (29 Nov, commit 00f0c93): no "scripts" export
        self.assertEqual(names, sorted(["standalone", "links", "withProject", "isSecretColumn", "columnLabel", "fromText",
                                        "scenarios", "followRun", "stopJob", "runsPage", "duplicatesPage",
                                        "helpPage", "fieldsPage", "myFrameworksPage"]))


if __name__ == "__main__":
    unittest.main()
