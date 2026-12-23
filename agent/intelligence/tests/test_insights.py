"""
Application KPIs (4.6.1) and the intelligence feed (4.6.2) on the mini
repository of test_page_scans.py: a one-page crawl, two tests, run and
build jobs in the ledger.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import time
import unittest

import helpers
from qeip.api import Platform
from test_page_scans import URL, make_repo


def run_job(p, app, tests, at):
    job = p.store.create_job("run", app=app, title="run", command=["x"], params={"tests": "all"})
    p.store.update_job(job, status="DONE", started_at=at - 10, ended_at=at,
                       summary={"tests": [{"test": t, "status": s, "run": s} for t, s in tests]})
    return job


class InsightTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        self.cr, self.crawl, self.cfg = make_repo(self.paths, real_src=True)
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "crawl_route": ["step 1: home state 1"], "robot": {"result": "FAIL", "mode": "live",
                                                               "step_counts": {"PASS": 3, "FAIL": 1, "NOT_RUN": 2}}})
        helpers.write(self.paths.output / "tests" / "buy.robot", "*** Test Cases ***\n")
        helpers.write(self.paths.agent / "input" / "test_cases" / "browse" / "test_case.json",
                      {"objective": f"Browse {URL}", "steps": ["Open the home page"]})
        self.p = Platform(self.paths, start_threads=False)
        self.p.settings.save({"flaky.min_runs": 2})      # these tests judge few runs; the default is 5 (FLK-B)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def test_tst16_the_pipeline_is_read_from_the_real_folder_not_copied_for_each_test(self):
        """Copying agent/src for every test made each test import the pipeline afresh from a new folder (TST-16)."""
        from test_page_scans import REAL_AGENT
        self.assertEqual(self.paths.src, REAL_AGENT / "src")
        copied = [f for f in self.paths.agent.glob("src/*.py") if f.name == "crawler.py" and f.stat().st_size > 1000]
        self.assertEqual(copied, [], "no copy of the pipeline in the test's repository")
        self.assertEqual(self.p.insights.kpis("demo")["values"]["tests"], 2)

    def test_kpis_rows_health_and_deltas(self):
        k = self.p.insights.kpis("demo")
        v = k["values"]
        self.assertEqual((v["states"], v["pages"], v["tests"]), (4, 1, 2))
        self.assertEqual(v["pass_rate"], 75.0, "3 PASS of 4 executed steps (NOT_RUN left out)")
        self.assertEqual(v["coverage"], 25.0, "1 of the 4 states is on a test's route")
        self.assertEqual(k["rows"]["covered"], [{"page": "home", "state": 1, "tests": ["buy"], "in_crawl": True}])
        self.assertEqual({h["test"]: h["state"] for h in k["rows"]["health"]}, {"buy": "failing", "browse": "untested"})
        self.assertEqual(k["delta"]["coverage"], None, "first snapshot: nothing to compare with")
        self.snap()

        # flaky: a pass and a failure among the runs since the last build
        run_job(self.p, "demo", [("buy", "PASS")], 1000)
        run_job(self.p, "demo", [("buy", "FAIL")], 2000)
        health = {h["test"]: h for h in self.p.insights.kpis("demo")["rows"]["health"]}
        self.assertEqual(health["buy"]["state"], "flaky")
        self.assertEqual([x["status"] for x in health["buy"]["recent"]], ["PASS", "FAIL"])
        build = self.p.store.create_job("build", app="demo", title="b", command=["x"], params={"tests": ["buy"]})
        self.p.store.update_job(build, status="DONE", ended_at=3000, summary={"tests": [{"test": "buy", "status": "PASS"}]})
        health = {h["test"]: h for h in self.p.insights.kpis("demo")["rows"]["health"]}
        self.assertEqual(health["buy"]["state"], "failing", "runs before the rebuild no longer count")

        # a second crawl state on the route: coverage moves, the delta and the trend show it
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "crawl_route": ["step 1: home state 1", "step 2: home state 2"],
            "robot": {"result": "PASS", "mode": "live", "step_counts": {"PASS": 4}}})
        self.snap("crawl")
        k = self.p.insights.kpis("demo")
        self.assertEqual((k["values"]["coverage"], k["delta"]["coverage"]), (50.0, 25.0))
        self.assertGreaterEqual(len(k["trend"]), 2)

    def _kind_job(self, kind, tests, at):
        job = self.p.store.create_job(kind, app="demo", title=kind, command=["x"], params={})
        self.p.store.update_job(job, status="DONE", started_at=at - 10, ended_at=at, summary={"tests": tests})

    def test_tests_passed_headline_counts_every_run_kind(self):
        # a pipeline run: stopped at step 2 (NOT RUN steps recorded), a suite run and a scenario run: no NOT RUN steps
        self._kind_job("run", [{"test": "buy", "status": "FAIL", "run": "FAIL",
                                "step_counts": {"PASS": 1, "FAIL": 1, "NOT_RUN": 8}}], 1000)
        self._kind_job("suite", [{"test": "pw:suite.a", "run": "PASS", "app": "demo", "step_counts": {"PASS": 5}},
                                 {"test": "pw:suite.b", "run": "PASS", "app": "demo", "step_counts": {"PASS": 4}}], 2000)
        self._kind_job("scenario", [{"test": "scenario:s.one", "run": "PASS", "app": "demo", "step_counts": {"PASS": 3}}], 3000)
        k = self.p.insights.kpis("demo")
        v = k["values"]
        self.assertEqual((v["tests_passed"], v["tests_run"]), (3, 4), "the headline: 3 of 4 tests passed")
        self.assertEqual(v["pass_rate"], round(100 * 13 / 14, 1), "the step rate: 13 PASS of 14 executed steps")
        self.assertEqual((v["not_run_steps"], v["stopped_early"]), (8, 1), "only the run that records NOT RUN says so")
        rows = {r["test"]: r for r in k["rows"]["pass_rate"]}
        self.assertEqual({t: rows[t]["kind"] for t in ("buy", "pw:suite.a", "scenario:s.one")},
                         {"buy": "run", "pw:suite.a": "suite", "scenario:s.one": "scenario"})
        self.assertFalse(rows["pw:suite.a"]["stopped_early"])
        self.assertEqual(rows["pw:suite.a"]["not_run"], 0, "no NOT RUN steps are invented for a suite run")
        self.assertTrue(rows["buy"]["stopped_early"])

    def snap(self, job_id="finished"):
        """What a finished job does: its finish hook takes the snapshot."""
        self.p.insights.after_job({"id": job_id, "app": "demo"})

    def rows(self):
        return self.p.store.kpi_rows({self.p.insights.records.key("demo"), "demo"})

    def test_kpi_c_coverage_survives_a_page_rename_and_the_row_says_so(self):
        import json
        states = json.loads((self.crawl / "home" / "states.json").read_text(encoding="utf-8"))
        helpers.write(self.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 1, "page": "old-home", "n": 1, "state_id": states[0]["state_id"], "scan": "x"}]})
        k = self.p.insights.kpis("demo")
        self.assertEqual(k["values"]["coverage"], 25.0, "not 0%: the state is found again under home")
        self.assertEqual(k["rows"]["covered"], [{"page": "home", "state": 1, "tests": ["buy"], "in_crawl": True,
                                                 "carried_from": ["old-home"]}])
        port = {a["app"]: a for a in self.p.app_data.portfolio()["apps"]}["demo"]
        self.assertEqual(port["states_on_test_routes"], 1)

    def test_pf_a_the_portfolio_pass_rate_counts_executed_steps_as_the_kpi_screen_does(self):
        """3 PASS, 1 FAIL, 2 NOT RUN: 75% on both screens, the 2 shown as not run (not 3 of 6 = 50%)."""
        port = next(a for a in self.p.app_data.portfolio(self.p.store)["apps"] if a["app"] == "demo")
        self.assertEqual(port["step_pass_rate"], 75.0)
        self.assertEqual(port["not_run_steps"], 2)
        self.assertEqual(port["step_pass_rate"], self.p.insights.kpis("demo")["values"]["pass_rate"])

    def _three_screens(self):
        port = next(a for a in self.p.app_data.portfolio(self.p.store)["apps"] if a["app"] == "demo")
        kpi = self.p.insights.kpis("demo")
        return port, kpi

    def test_pf_c_portfolio_and_kpis_give_the_same_pages_pass_rate_and_coverage(self):
        """One calculation (app_figures): the same data reads the same on the three screens."""
        run_job(self.p, "demo", [("buy", "PASS"), ("browse", "FAIL")], time.time() - 60)
        port, kpi = self._three_screens()
        v = kpi["values"]
        self.assertEqual((port["pages"], port["states"]), (v["pages"], v["states"]))
        self.assertEqual((port["tests_passed"], port["tests_run"]), (v["tests_passed"], v["tests_run"]))
        self.assertEqual((v["tests_passed"], v["tests_run"]), (1, 2))
        self.assertEqual(port["step_pass_rate"], v["pass_rate"])
        self.assertEqual(port["state_coverage"], v["coverage"])
        self.assertEqual(port["states_on_test_routes"], sum(1 for r in kpi["rows"]["covered"] if r["in_crawl"]))

    def test_pf_b_a_route_in_an_older_crawl_is_not_counted_and_every_screen_says_rebuild(self):
        """Route states of a page the current crawl does not have: left out of coverage, flagged on all three."""
        helpers.write(self.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 1, "page": "gone-page", "n": 1, "scan": "x"}], "robot": {"result": "PASS", "mode": "live",
                                                                                "step_counts": {"PASS": 1}}})
        run_job(self.p, "demo", [("buy", "PASS")], time.time() - 60)
        port, kpi = self._three_screens()
        note = "routes point to an older crawl - rebuild"
        self.assertEqual((kpi["values"]["coverage"], port["state_coverage"], port["states_on_test_routes"]), (0.0, 0.0, 0))
        self.assertEqual(kpi["routes_older_crawl"], {"tests": ["buy"], "note": note})
        self.assertEqual(port["routes_older_crawl"], kpi["routes_older_crawl"])

    def test_new_200_a_test_runs_snapshot_is_no_crawled_page_and_no_older_crawl(self):
        """A snapshot a test run saved (captured-<test>-<step>) is not counted as a page, its route state is no
        crawled state and no route of an older crawl: the row says it is a test-run snapshot."""
        helpers.write(self.crawl / "captured-buy-2" / "crawl_report.json", {
            "page": "captured-buy-2", "finished": True, "entry_url": URL, "captured": {"test": "buy", "step": "2"}})
        helpers.write(self.paths.generated / "buy" / "run_report.json", {"step_states": [
            {"step": 1, "page": "home", "n": 1, "scan": "x"}, {"step": 2, "page": "captured-buy-2", "n": 1, "scan": "y"}]})
        k = self.p.insights.kpis("demo")
        self.assertEqual((k["values"]["pages"], k["values"]["states"], k["values"]["coverage"]), (1, 4, 25.0))
        self.assertEqual(k["rows"]["covered"][0], {"page": "captured-buy-2", "state": 1, "tests": ["buy"],
                                                   "in_crawl": False, "snapshot": True})
        self.assertEqual(k["routes_older_crawl"], {"tests": [], "note": None}, "no rebuild asked for a snapshot")
        port = {a["app"]: a for a in self.p.app_data.portfolio()["apps"]}["demo"]
        self.assertEqual((port["pages"], port["states_on_test_routes"]), (1, 1))

    def test_pf_c_an_application_with_no_crawl_has_no_pages_states_or_coverage_and_no_note(self):
        from qeip import app_figures
        none = app_figures.crawl_figures(self.p.app_data, "no-such-app")
        self.assertEqual((none["pages"], none["states"], none["coverage"], none["older_crawl"]["note"]),
                         (None, None, None, None))
        self.assertEqual(app_figures.pass_figures({})["tests_run"], 0)

    def test_pf_c_review_quarantined_tests_are_left_out_of_tests_passed_on_all_three_screens(self):
        run_job(self.p, "demo", [("buy", "PASS"), ("browse", "FAIL")], time.time() - 60)
        self.p.flakiness.quarantine("browse", "unstable")
        port, kpi = self._three_screens()
        v = kpi["values"]
        self.assertEqual((v["tests_passed"], v["tests_run"]), (1, 1), "the quarantined failing test is left out")
        self.assertEqual((port["tests_passed"], port["tests_run"]), (1, 1))
        self.assertEqual(port["tests"]["run"], 1)

    def test_pf_c_review_each_screen_says_which_runs_its_figure_counts(self):
        job = self.p.store.create_job("run", app="demo", title="run", command=["x"], params={"mode": "dry"})
        self.p.store.update_job(job, status="DONE", started_at=time.time() - 70, ended_at=time.time() - 60,
                                summary={"tests": [{"test": "buy", "status": "PASS", "run": "PASS"}]})
        port, kpi = self._three_screens()
        self.assertEqual(port["run_basis"], "latest live and dry runs")
        self.assertEqual(kpi["run_basis"], "latest live and dry runs")
        self.assertEqual((kpi["values"]["tests_passed"], kpi["values"]["tests_run"]), (1, 1))

    def test_pf_c_review_the_applications_list_the_portfolio_and_the_kpis_count_the_same_pages_and_states(self):
        """A crawl with a failed page: crawled pages and states on every screen; the failed page its own figure."""
        import json
        site = json.loads((self.crawl / "site.json").read_text(encoding="utf-8")) if (self.crawl / "site.json").exists() else None
        if site is not None:
            site.append({"name": "gone", "folder": "gone", "url": URL + "gone", "status": "failed", "states": 3})
            helpers.write(self.crawl / "site.json", site)
        else:
            helpers.write(self.crawl / "gone" / "crawl_report.json", {"page": "gone", "finished": False, "states": 3})
        port, kpi = self._three_screens()
        from qeip import app_figures
        src = self.p.app_data.source("demo")
        counts = app_figures.page_counts(self.p.app_data, src)[1]
        self.assertEqual(counts["failed"], 1)
        self.assertEqual((port["pages"], port["states"], port["pages_failed"]),
                         (counts["pages"], counts["states"], 1))
        self.assertEqual((kpi["values"]["pages"], kpi["values"]["states"]), (counts["pages"], counts["states"]))
        summary = self.p.app_data.pages("demo")["summary"]
        self.assertEqual((summary["pages"], summary["states"], summary["failed"]),
                         (counts["pages"], counts["states"], 1), "the map")
        self.assertFalse({"pages", "states"} & set(port["crawl"]), "no second count in the portfolio's crawl block")

    def test_pf_c_a_current_route_raises_no_older_crawl_note(self):
        run_job(self.p, "demo", [("buy", "PASS")], time.time() - 60)
        port, kpi = self._three_screens()
        self.assertIsNone(kpi["routes_older_crawl"]["note"])
        self.assertIsNone(port["routes_older_crawl"]["note"])

    def test_new_53_both_screens_take_each_tests_latest_run_from_one_function(self):
        """A suite run only in the history, and a newer history run than buy's run_report.json: the same rate."""
        self._kind_job("suite", [{"test": "pw:suite.a", "run": "PASS", "app": "demo", "step_counts": {"PASS": 4, "FAIL": 1}}], 2000)
        self._kind_job("run", [{"test": "buy", "status": "PASS", "run": "PASS",
                                "step_counts": {"PASS": 5, "NOT_RUN": 3}}], time.time() + 100)
        port = next(a for a in self.p.app_data.portfolio(self.p.store)["apps"] if a["app"] == "demo")
        kpi = self.p.insights.kpis("demo")["values"]
        self.assertEqual(port["step_pass_rate"], round(100 * 9 / 10, 1))
        self.assertEqual((port["step_pass_rate"], port["not_run_steps"]), (kpi["pass_rate"], kpi["not_run_steps"]))
        self.assertEqual(port["not_run_steps"], 3, "the newer run's, not the run report's 2")
        self.assertEqual((port["tests"]["run"], port["tests"]["failed"], port["health"]), (2, 0, "PASS"),
                         "the suite test counts as run though it has no run report")

    def test_new_53_a_newer_failed_history_run_fails_the_portfolio_health_too(self):
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "robot": {"result": "PASS", "mode": "live", "step_counts": {"PASS": 4}}})
        self._kind_job("suite", [{"test": "pw:suite.a", "run": "PASS", "app": "demo", "mode": "dry",
                                  "step_counts": {"PASS": 2}}], 2000)
        self._kind_job("run", [{"test": "buy", "status": "FAIL", "run": "FAIL",
                                "step_counts": {"PASS": 1, "FAIL": 3}}], time.time() + 100)
        port = next(a for a in self.p.app_data.portfolio(self.p.store)["apps"] if a["app"] == "demo")
        kpi = self.p.insights.kpis("demo")["values"]
        self.assertEqual((port["tests"]["run"], port["tests"]["failed"], port["health"]), (2, 1, "FAIL"))
        self.assertEqual(port["step_pass_rate"], kpi["pass_rate"])
        self.assertEqual(port["tests"]["run"], kpi["tests_run"])

    def test_rdy_c_readiness_counts_the_selected_applications_tests_through_the_test_cases_overview(self):
        ready = self.p.readiness
        rows = self.p.tests_overview("demo")
        built = sum(1 for t in rows if t["published"])
        got = ready._published("demo")
        self.assertIn(f"{built} of {len(rows)} test cases", got["detail"], "the Test cases screen's rows for the application")
        # two applications: each is counted from its own rows (here a stand-in overview, any framework)
        rows_by_app = {"one": [{"published": "a"}, {"published": None}, {"published": "c"}], "two": [{"published": None}]}
        ready.tests_overview = lambda app: rows_by_app[app]
        self.assertIn("2 of 3 test cases", ready._published("one")["detail"])
        two = ready._published("two")
        self.assertEqual((two["status"], "0 of 1 test cases" in two["detail"]), ("WARN", True))

    def test_tel_c_a_failure_is_placed_by_its_step_url_in_the_current_crawl(self):
        """The step's URL (kept by the ingest) is matched to the crawl's page by host and path; the label is a fallback;
        '(unknown type)' only when nothing matches."""
        from qeip.ingest import step_rows
        report = {"steps": [{"step": 1, "label": "1", "capability": "click", "page": "an old label", "url": URL + "?q=1",
                             "run": "FAIL", "run_message": "Timeout"},
                            {"step": 2, "label": "2", "capability": "click", "page": "another old label",
                             "url": "https://elsewhere.example.org/x", "run": "FAIL", "run_message": "Timeout"}],
                  "robot": {"steps": [1]}}
        rows = step_rows("j", "buy", report, {}, "run_report.json")
        self.assertEqual(rows[0]["detail"]["url"], URL + "?q=1", "the ledger row keeps the step's URL")
        job = self.p.store.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        self.p.store.update_job(job, status="FAILED", ended_at=time.time(), started_at=time.time() - 5,
                                summary={"tests": [{"test": "buy", "status": "FAIL", "run": "FAIL", "seconds": 5,
                                                    "step_counts": {"FAIL": 2}}]})
        self.p.store.add_rows("step_outcomes", [dict(r, job_id=job) for r in rows])
        t = self.p.telemetry.trends(app="demo", days=30, mode="live")
        self.assertEqual({r["key"]: r["failures"] for r in t["page_types"]}, {"demo_home": 1, "(unknown type)": 1})

    def test_tel_b_steps_the_build_never_produced_are_counted_apart_from_failed_steps(self):
        """The tile's failed count holds failures only; a NOT BUILT / NOT RUN step is its own count, and a step row
        names its result."""
        from qeip.ingest import step_rows
        report = {"steps": [{"step": 1, "label": "1", "capability": "click", "page": "home", "run": "FAIL",
                             "run_message": "Timeout"},
                            {"step": 2, "label": "2", "capability": "click", "page": "home", "run": "NOT BUILT"}],
                  "robot": {"steps": [1]}}
        rows = step_rows("j", "buy", report, {}, "run_report.json")
        job = self.p.store.create_job("run", app="demo", title="r", command=["x"], params={"options": {"mode": "live"}})
        self.p.store.update_job(job, status="FAILED", ended_at=time.time(), started_at=time.time() - 5,
                                summary={"tests": [{"test": "buy", "status": "FAIL", "run": "FAIL", "seconds": 5,
                                                    "step_counts": {"FAIL": 1, "NOT_BUILT": 1}}]})
        self.p.store.add_rows("step_outcomes", [dict(r, job_id=job) for r in rows])
        t = self.p.telemetry.trends(app="demo", days=30, mode="live")
        self.assertEqual((t["totals"]["failed_steps"], t["totals"]["not_ran_steps"]), (1, 1))
        self.assertEqual({r["key"]: (r["failures"], r["not_ran"]) for r in t["pages"]}, {"home": (1, 1)})
        self.assertEqual({r["step"]: r["result"] for r in t["steps"]}, {"1": "FAIL", "2": "NOT_BUILT"})
        # the report's cause table counts them apart too (a NOT BUILT-only cause is not shown as 0 steps)
        html = self.p.reports.report_html("demo", days=30)
        self.assertIn("<th>Failed steps</th><th>Not built</th>", html)
        self.assertRegex(html, r"<tr><td>[^<]+</td><td>\d+</td><td>1</td><td>buy</td></tr>")

    def test_tel_c_a_hash_route_page_is_told_apart_by_its_fragment(self):
        """Pages of one host and path told apart only after '#': each fragment names its page; the shared host and
        path names none of them, so an unknown fragment is no other page's type."""
        from types import SimpleNamespace
        from qeip import telemetry
        entries = [{"url": "https://h.example.com/app#/cart", "page_type": "cart"},
                   {"url": "https://h.example.com/app#/orders/", "page_type": "orders"},
                   {"url": "https://h.example.com/help", "page_type": "help"}]
        fake = SimpleNamespace(source=lambda app: {"folder": self.paths.data}, page_entries=lambda src: entries)
        types = telemetry.Telemetry(fake, None, None)._url_types("x")

        def kind(url):
            return next((types[k] for k in telemetry._url_keys(url) if k in types), None)
        self.assertEqual(kind("https://h.example.com/app#/orders"), "orders")
        self.assertEqual(kind("https://H.example.com/app/#/cart"), "cart")
        self.assertIsNone(kind("https://h.example.com/app#/unknown"), "no first page's type for every fragment")
        self.assertEqual(kind("https://h.example.com/help?x=1"), "help", "a page without a fragment as before")

    def test_reading_the_kpis_writes_no_snapshot_a_finished_job_writes_one(self):
        """ALR-A, KPI-B, REP-C: a page read never writes; only the job's finish hook takes a snapshot."""
        for _ in range(3):
            self.p.insights.kpis("demo")
            self.p.insights.feed(app="demo")
        self.assertEqual(self.rows(), {}, "opening the page again and again stores nothing")
        self.snap()
        self.snap("again")
        self.assertEqual(sum(len(v) for v in self.rows().values()), 1, "one snapshot; unchanged values add no row")

    def test_a_mid_job_state_gives_no_delta_and_no_snapshot(self):
        self.snap()
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "crawl_route": ["step 1: home state 1", "step 2: home state 2"],
            "robot": {"result": "PASS", "mode": "live", "step_counts": {"PASS": 4}}})
        running = self.p.store.create_job("crawl", app="demo", title="c", command=["x"], params={})
        self.p.store.update_job(running, status="RUNNING")
        k = self.p.insights.kpis("demo")
        self.assertTrue(k["job_running"])
        self.assertEqual((k["values"]["coverage"], k["delta"]["coverage"], k["previous_at"]), (50.0, None, None))
        self.snap("other")      # another job of the application finishes while this one runs: no snapshot
        self.assertEqual(sum(len(v) for v in self.rows().values()), 1)
        self.p.store.update_job(running, status="DONE", ended_at=5000)
        self.snap(running)
        k = self.p.insights.kpis("demo")
        self.assertEqual((k["job_running"], k["delta"]["coverage"]), (False, 25.0), "against the previous finished state")
        self.assertEqual(sum(len(v) for v in self.rows().values()), 2)

    def _active(self, kind, app, status="RUNNING", params=None):
        job = self.p.store.create_job(kind, app=app, title=kind, command=["x"], params=params or {})
        if status != "QUEUED":
            self.p.store.update_job(job, status=status)
        return job

    def test_new_54_busy_counts_only_running_jobs_of_kinds_that_change_the_kpis(self):
        ins = self.p.insights
        self._active("scan", "demo")
        self._active("check", "demo")
        self._active("crawl", "demo", "QUEUED")
        self.assertFalse(ins._busy("demo"), "scans, checks and queued jobs hold nothing back")
        self._active("crawl", "other")
        self.assertFalse(ins._busy("demo"), "another application's job")
        self._active("suite", None, params={"apps": ["other"]})
        self.assertFalse(ins._busy("demo"), "a cross-application job naming other applications only")
        self._active("suite", None, params={"apps": ["other", "demo"]})
        self.assertTrue(ins._busy("demo"), "a cross-application job that names this application")

    def test_new_54_a_running_job_with_no_application_and_no_names_covers_every_application(self):
        self._active("suite", None)
        self.assertTrue(self.p.insights._busy("demo"))

    def test_new_54_busy_is_not_failing_open_an_error_is_logged_and_counts_as_busy(self):
        def boom():
            raise RuntimeError("db locked")
        self.p.store.active_jobs = boom
        self.assertTrue(self.p.insights._busy("demo"))
        del self.p.store.active_jobs
        kinds = [e["kind"] for e in self.p.store.rows("events", {"kind": "kpi_busy_failed"})]
        self.assertEqual(kinds, ["kpi_busy_failed"])

    def test_new_54_a_lasting_failure_logs_one_event_per_minute_per_application(self):
        def boom():
            raise RuntimeError("db locked")
        self.p.store.active_jobs = boom
        for _ in range(5):
            self.p.insights.kpis("demo")
        del self.p.store.active_jobs
        self.assertEqual(len(self.p.store.rows("events", {"kind": "kpi_busy_failed"})), 1)
        self.p.insights._busy_logged["demo"] -= 61
        self.p.store.active_jobs = boom
        self.p.insights._busy("demo")
        del self.p.store.active_jobs
        self.assertEqual(len(self.p.store.rows("events", {"kind": "kpi_busy_failed"})), 2)

    def test_new_54_a_finished_scenario_job_takes_a_snapshot(self):
        job = self.p.store.create_job("scenario", app="demo", title="s", command=["x"], params={})
        self.p.store.update_job(job, status="DONE", ended_at=1000)
        hooks = self.p.runner._hooks.get("scenario", [])
        self.assertIn(self.p.insights.after_job, hooks)
        self.p.insights.after_job({"id": job, "app": "demo"})
        self.assertEqual(sum(len(v) for v in self.rows().values()), 1)

    def test_new_55_a_snapshot_names_its_job_and_an_old_unmarked_row_is_never_the_previous(self):
        key = self.p.insights.records.key("demo")
        self.p.store.kpi_append(key, {"at": 1.0, "states": 1, "coverage": 0.0, "pass_rate": 10.0, "failing": 0}, 200)
        self.p.insights.after_job({"id": "j1", "app": "demo"})
        rows = self.rows()[key]
        self.assertEqual([r.get("source") for r in rows], [None, "j1"], "the old row is kept, the new one is marked")
        k = self.p.insights.kpis("demo")
        self.assertEqual((k["previous_at"], k["delta"]["coverage"]), (None, None), "no marked row to compare with")
        self.assertEqual(len(k["trend"]), 2, "the chart still shows the old row")
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "crawl_route": ["step 1: home state 1", "step 2: home state 2"],
            "robot": {"result": "PASS", "mode": "live", "step_counts": {"PASS": 4}}})
        self.p.insights.after_job({"id": "j2", "app": "demo"})
        k = self.p.insights.kpis("demo")
        self.assertEqual(k["delta"]["coverage"], 25.0)
        self.assertEqual(self.rows()[key][-1]["source"], "j2")

    def test_a_feed_link_carries_an_id_with_slash_question_mark_hash_percent_and_space(self):
        name = "Pay/Refund? #50% off"
        run_job(self.p, "demo", [(name, "PASS")], 1000)
        run_job(self.p, "demo", [(name, "FAIL")], 2000)
        item = next(i for i in self.p.insights.feed()["items"] if i["kind"] == "test_broke")
        self.assertEqual(helpers.parse_hash(item["link"]), ["exec", "results", name])
        self.assertNotIn(" ", item["link"])

    def test_feed_items(self):
        self.snap()
        run_job(self.p, "demo", [("buy", "PASS")], 1000)
        broke = run_job(self.p, "demo", [("buy", "FAIL")], 2000)
        self.p.store.add_rows("step_outcomes", [{"job_id": broke, "test": "buy", "step_no": 2, "result": "FAIL",
                                                  "message": "Timeout waiting for #save", "detail": {"label": "2"}}])
        run_job(self.p, "demo", [("buy", "PASS")], 3000)
        for states, at in ((4, 4000), (9, 5000)):
            c = self.p.store.create_job("crawl", app="demo", title="c", command=["x"], params={"out": "o"})
            self.p.store.update_job(c, status="DONE", ended_at=at, summary={"out": "o", "states": states, "pages": 1})
        scan = self.p.store.create_job("scan", app="demo", title="s", command=["x"])
        self.p.store.update_job(scan, status="DONE")
        self.p.store.event("job_finished", "scan DONE", app="demo", ref={"job": scan})
        self.p.page_scans.flag("demo", "home", ["buy"], "page scan saved (x)")
        helpers.write(self.paths.generated / "buy" / "run_report.json", {
            "crawl_route": ["step 1: home state 1", "step 2: home state 2"],
            "robot": {"result": "PASS", "mode": "live", "step_counts": {"PASS": 4}}})
        self.snap("later")

        feed = self.p.insights.feed(app="demo")
        kinds = [i["kind"] for i in feed["items"]]
        for kind in ("test_broke", "test_fixed", "crawl_change", "kpi_change", "needs_rebuild"):
            self.assertIn(kind, kinds)
        self.assertNotIn("scan_finished", kinds, "a scan's own event says more than its job line")
        broke_item = next(i for i in feed["items"] if i["kind"] == "test_broke")
        self.assertEqual(broke_item["detail"], "step 2: Timeout waiting for #save")
        crawl = next(i for i in feed["items"] if i["kind"] == "crawl_change")
        self.assertIn("5 new states", crawl["title"])
        self.assertEqual([i["ts"] for i in feed["items"]], sorted((i["ts"] for i in feed["items"]), reverse=True))
        errors = self.p.insights.feed(app="demo", severity="error")["items"]
        self.assertTrue(errors and all(i["severity"] == "error" for i in errors))
        older = self.p.insights.feed(app="demo", before=2500)["items"]
        self.assertTrue(all(i["ts"] < 2500 for i in older))


if __name__ == "__main__":
    unittest.main()
