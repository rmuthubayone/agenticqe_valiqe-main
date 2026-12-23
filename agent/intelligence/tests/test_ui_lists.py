"""
Lists in a real browser (UX-05, UX-06), beyond test_ui_flows.py:

- UX-06: the filter, sort, page and tab of the audit log, the element catalog (each tab apart), crawl health
  findings, framework runs, the keyword catalog and keyword usage are kept in the address: a shared link (or Back)
  shows the list as it was, and a change is written back to the address. A table sorted in the page keeps its sort
  in the address too (sortParam).
- UX-05: a crawl or run history reaches every job - past the newest 500 the server lists at once, page by page
  at or before the oldest one shown (GET /api/jobs?before=<time>); with a server that does not page by time, the
  list says plainly that it ends there. A wide table has a column chooser; the choice is kept for the
  person (it comes back on the next visit) and touches nothing else.

Each class runs its own throwaway server (temp repository, port 0). Skipped when Playwright is not installed.

Run (agent/intelligence/tests):
    python -m unittest test_ui_lists
"""

import json
import re
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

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
MOST_JOBS = 500              # the most jobs the server lists at once (routes/jobs.py jobs: limit 1..500)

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


def query(url):
    """The address's list state: the query after the screen in the hash."""
    frag = urlparse(url).fragment
    return {k: v[0] for k, v in parse_qs(frag.split("?", 1)[1] if "?" in frag else "").items()}


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class _ListCase(unittest.TestCase):
    CRAWLS = 0

    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        make_repo(cls.paths)
        cls.p = Platform(cls.paths, start_threads=False)
        now = time.time()
        for i in range(cls.CRAWLS):
            j = cls.p.store.create_job("crawl", app="demo", title=f"Crawl {i:04d}", command=["crawler"])
            cls.p.store.update_job(j, status="DONE", started_at=now - 90000 + i, ended_at=now - 90000 + i + 1)
        cls.p.store.audit("config_saved", "settings")
        cls.p.store.audit("config_saved", "settings schedules")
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
        self.loads = 0

    def tearDown(self):
        self.context.close()

    def open(self, route):
        self.loads += 1
        self.page.goto(f"{self.base}?visit={self.loads}{route}")
        self.page.wait_for_selector('html[data-ready="1"]', state="attached", timeout=READY_TIMEOUT_MS)
        self.page.wait_for_timeout(SETTLE_MS)

    def no_script_errors(self):
        self.assertEqual(self.errors, [], "no script error on the page")


class AddressStateTests(_ListCase):
    """UX-06: the list state of the screens that did not keep it yet."""

    def test_audit_log_filter_and_sort(self):
        page = self.page
        self.open("#/admin/audit")
        page.locator("#page [data-kind]").select_option("settings")
        page.locator("#page [data-q]").fill("settings")
        page.locator("#page [data-go]").click()
        page.wait_for_timeout(SETTLE_MS)
        self.assertEqual({k: v for k, v in query(page.url).items() if k in ("kind", "q")},
                         {"kind": "settings", "q": "settings"})
        expect(page.locator("#page [data-rows] th button.thsort")).to_have_count(0)     # the server orders (newest first) and pages

        self.open("#/admin/audit?kind=settings&q=settings")          # a shared link
        expect(page.locator("#page [data-kind]")).to_have_value("settings")
        expect(page.locator("#page [data-q]")).to_have_value("settings")
        expect(page.locator("#page [data-rows] tbody tr")).to_have_count(2)
        expect(page.locator("#page [data-rows] tbody")).to_contain_text("settings")
        self.no_script_errors()

    def test_alerts_of_one_application_and_errors_only(self):
        """ALR-D: with an application selected the per-application chips and tile are gone; "Errors only" counts and
        shows a failed run."""
        s = self.p.store
        j = s.create_job("run", app="demo", title="a failed run", command=["x"])
        s.update_job(j, status="FAILED", started_at=time.time() - 60, ended_at=time.time() - 30)
        s.add_rows("events", [{"ts": time.time() - 30, "kind": "job_finished", "message": "run FAILED", "app": "demo",
                               "severity": "warn", "ref": {"job": j}}])
        page = self.page
        self.open("#/cc/alerts")
        expect(page.locator("#page .item", has_text="a failed run")).to_have_count(1)
        expect(page.locator("#page")).not_to_contain_text("Applications with alerts")
        expect(page.locator("#page")).not_to_contain_text("By application")
        expect(page.locator("#page .kpi", has_text="Errors").locator(".v")).to_have_text("0")
        page.locator('#page [data-f="severity"]').select_option("error")
        page.wait_for_timeout(SETTLE_MS)
        expect(page.locator("#page .item")).to_have_count(1)
        expect(page.locator("#page .kpi", has_text="Errors").locator(".v")).to_have_text("1")
        self.no_script_errors()

    def test_element_catalog_keeps_each_tabs_filter_apart(self):
        page = self.page
        self.open("#/disc/elements?tab=site&site.show=all&site.q=help")
        pane = page.locator('#page [data-pane="site"]')
        expect(pane.locator("[data-filter]")).to_have_value("all")
        expect(pane.locator("[data-fq]")).to_have_value("help")
        expect(pane.locator("tbody")).to_contain_text("Help")
        expect(pane.locator("tbody")).not_to_contain_text("Save")
        pane.locator("[data-fq]").fill("save")
        expect(pane.locator("tbody")).to_contain_text("Save")
        self.assertEqual(query(page.url).get("site.q"), "save")
        pane.locator("th", has_text="Element").locator("button.thsort").click()
        self.assertEqual(query(page.url).get("site.sort"), "element")

        self.open("#/disc/elements/home?page.q=help&page.sort=-element")      # the per-page tab, apart
        box = page.locator('#page [data-pane="page"]')
        expect(box.locator("[data-fq]")).to_have_value("help")
        expect(box.locator("th", has_text="Element")).to_have_attribute("aria-sort", "descending")
        expect(box.locator("tbody")).to_contain_text("Help")
        expect(box.locator("tbody")).not_to_contain_text("Save")
        self.assertNotIn("site.q", query(page.url))
        self.no_script_errors()

    def test_crawl_health_filter(self):
        page = self.page
        self.open("#/disc/health?severity=warn&q=nothing+like+it&known=1")
        expect(page.locator('#page [data-f="severity"]')).to_have_value("warn")
        expect(page.locator("#page [data-q]")).to_have_value("nothing like it")
        page.locator('#page [data-f="severity"]').select_option("error")
        self.assertEqual(query(page.url).get("severity"), "error")
        self.assertEqual(query(page.url).get("q"), "nothing like it")
        self.no_script_errors()

    def test_keyword_catalog_and_usage(self):
        page = self.page
        self.open("#/asb/keywords?usage=unused&args=1&q=log")
        expect(page.locator('#page [data-f="usage"]')).to_have_value("unused")
        expect(page.locator('#page [data-f="q"]')).to_have_value("log")
        expect(page.locator('#page [data-f="args"]')).to_be_checked()
        page.locator('#page [data-f="usage"]').select_option("used")
        self.assertEqual(query(page.url), {"usage": "used", "args": "1", "q": "log"})

        self.open("#/asb/usage?show=case&q=checkout")
        expect(page.locator('#page [data-f="show"]')).to_have_value("case")
        expect(page.locator('#page [data-f="q"]')).to_have_value("checkout")
        page.locator('#page [data-f="show"]').select_option("keyword")
        self.assertEqual(query(page.url), {"q": "checkout"}, "by keyword is the default: left out of the address")
        self.no_script_errors()

    def test_framework_runs_framework_and_search(self):
        page = self.page
        frameworks = {"frameworks": [{"name": "Web tests", "kind": "robot", "exists": True, "active": True},
                                     {"name": "Other tests", "kind": "playwright", "exists": True}]}
        suites = {"framework": {"kind": "robot"}, "args": [],
                  "suites": [{"folder": ".", "file": "login.robot", "tests": ["Log in"]},
                             {"folder": ".", "file": "cart.robot", "tests": ["Add to cart"]}]}
        page.route(re.compile(r".*/api/frameworks$"), lambda r: r.fulfill(json=frameworks))
        page.route(re.compile(r".*/api/frameworks/[^/]+/suites$"), lambda r: r.fulfill(json=suites))
        self.open("#/exec/suites?fw=Other+tests&q=cart")
        expect(page.locator("#page [data-fw]")).to_have_value("Other tests")
        expect(page.locator("#page [data-q]")).to_have_value("cart")
        expect(page.locator("#page [data-tree]")).to_contain_text("cart.robot")
        expect(page.locator("#page [data-tree]")).not_to_contain_text("login.robot")
        page.locator("#page [data-fw]").select_option("Web tests")
        self.assertEqual(query(page.url), {"fw": "Web tests", "q": "cart"})
        self.no_script_errors()


class LongHistoryTests(_ListCase):
    """UX-05: past the newest MOST_JOBS jobs of a history."""

    CRAWLS = MOST_JOBS + 5

    def older_until_gone(self, most=20):
        """Click "Load older" until it is gone; the clicks made."""
        page = self.page
        page.locator("#page [data-size]").first.select_option("100")        # fewer pages to go through
        page.wait_for_timeout(SETTLE_MS)
        for n in range(most):
            self.go_last_page()
            older = page.locator("#page [data-more]")
            if not older.count():
                return n
            older.first.click()
            page.wait_for_timeout(SETTLE_MS)
        self.fail(f"Load older was still offered after {most} clicks")

    def go_last_page(self):
        page = self.page
        nxt = page.locator("#page [data-next]:not([disabled])")
        while nxt.count():
            nxt.first.click()
            page.wait_for_timeout(30)

    def test_a_server_that_pages_by_time_gives_the_whole_history(self):
        """The server paging by time (before=) is stood in for in the browser: 1,234 runs, the newest first, of every
        kind of run (NEW-328: the Runs screen asks for runs=1, not one kind)."""
        page = self.page
        now = time.time()
        runs = [{"id": f"r{i:05d}", "kind": ("run", "suite", "scenario")[i % 3], "app": "demo", "title": f"Run {i:05d}", "status": "DONE",
                 "created_at": now - i * 60, "started_at": now - i * 60, "ended_at": now - i * 60 + 5,
                 "summary": {}, "params": {}} for i in range(1234)]
        asked = []

        def jobs(route):
            q = parse_qs(urlparse(route.request.url).query)
            limit = int(q.get("limit", ["50"])[0])
            before = float(q["before"][0]) if "before" in q else None
            asked.append(before is not None)
            rows = [r for r in runs if before is None or r["created_at"] <= before][:min(limit, MOST_JOBS)]
            route.fulfill(json=rows)

        page.route(re.compile(r".*/api/jobs\?runs=1&.*"), jobs)
        self.open("#/exec/runs")
        self.older_until_gone()
        expect(page.locator("#page .pager").first).to_contain_text("of 1234")
        expect(page.locator("#page [data-more]")).to_have_count(0)
        expect(page.locator("#page tbody tr").last).to_contain_text("Run 01233")      # the oldest run is reached
        self.assertGreaterEqual(asked.count(True), 2, "older jobs were asked for by time, page by page")
        expect(page.locator("#page [data-history-end]")).to_have_count(0)
        self.no_script_errors()

    def test_the_portal_server_gives_the_whole_crawl_history(self):
        """The real server (no stand-in): every one of the MOST_JOBS + 5 crawls is reached."""
        page = self.page
        self.open("#/disc/crawl")
        self.older_until_gone()
        expect(page.locator("#page .pager").first).to_contain_text(f"of {self.CRAWLS}")
        expect(page.locator("#page [data-history-end]")).to_have_count(0)
        self.go_last_page()
        expect(page.locator("#page tbody tr").last).to_contain_text("Crawl 0000")      # the oldest crawl
        self.no_script_errors()

    def test_the_jobs_list_pages_by_time(self):
        """GET /api/jobs?before=<time>: the jobs created at or before it, newest first, past the newest 500."""
        def get(query):
            with urlopen(f"{self.base}api/jobs?{query}") as r:
                return json.load(r)

        newest = get(f"kind=crawl&limit={MOST_JOBS}")
        self.assertEqual(len(newest), MOST_JOBS)
        older = get(f"kind=crawl&limit={MOST_JOBS}&before={newest[-1]['created_at']!r}")
        self.assertEqual(older[0]["id"], newest[-1]["id"], "at or before: the boundary job is there again")
        self.assertEqual(len({j["id"] for j in newest} | {j["id"] for j in older}), self.CRAWLS)
        self.assertTrue(all(a["created_at"] >= b["created_at"] for a, b in zip(older, older[1:])), "newest first")
        self.assertFalse(any("spec" in j for j in older), "the runner's own spec is never listed")
        self.assertEqual(get(f"kind=run&before={newest[0]['created_at']!r}"), [], "the kind is kept")
        with self.assertRaises(HTTPError) as bad:
            get("kind=crawl&before=yesterday")
        self.assertEqual(bad.exception.code, 400)
        bad.exception.close()

    def test_a_server_that_does_not_page_by_time_says_where_the_list_ends(self):
        """A server that leaves out before= (an older one) is stood in for in the browser: the newest jobs again."""
        page = self.page

        def jobs(route):
            q = parse_qs(urlparse(route.request.url).query)
            route.continue_(url=route.request.url.replace("&before=" + q["before"][0], "") if "before" in q
                            else route.request.url)

        page.route(re.compile(r".*/api/jobs\?kind=crawl.*"), jobs)
        self.open("#/disc/crawl")
        self.older_until_gone()
        expect(page.locator("#page .pager").first).to_contain_text(f"of {MOST_JOBS}")
        expect(page.locator("#page [data-history-end]")).to_contain_text(f"only the newest {MOST_JOBS}")
        self.no_script_errors()

    def test_the_column_chooser_hides_a_column_for_the_person(self):
        page = self.page
        self.open("#/disc/crawl")
        env = page.locator("#page [data-list] th", has_text="Env")
        expect(env).to_be_visible()
        before = page.url
        chooser = page.locator("#page details.colpick")
        chooser.locator("summary").click()
        box = chooser.get_by_label("Env")
        expect(box).to_be_checked()
        box.uncheck()
        expect(env).to_be_hidden()
        expect(page.locator('#page [data-list] td[data-col="env"]').first).to_be_hidden()
        expect(chooser.locator("summary")).to_contain_text("1 hidden")
        self.assertEqual(page.url, before, "the address does not change")
        page.keyboard.press("Escape")
        self.assertFalse(chooser.evaluate("d => d.open"), "Escape closes the chooser")

        self.open("#/disc/crawl")                                              # the next visit: still hidden
        expect(page.locator("#page [data-list] th", has_text="Env")).to_be_hidden()
        expect(page.locator("#page [data-list] th", has_text="Status")).to_be_visible()
        self.open("#/exec/runs")                                               # another list: its own choice
        expect(page.locator("#page th", has_text="Env")).to_have_count(0)      # no runs: no table
        stored = page.evaluate("Object.keys(localStorage).filter((k) => k.startsWith('qeip.cols.'))")
        self.assertEqual(stored, ["qeip.cols.local.crawl.history"], "kept for the person (sign-in off: this browser)")
        self.no_script_errors()


if __name__ == "__main__":
    unittest.main()
