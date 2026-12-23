"""
Project separation (SEC-42, SEC-44, SEC-45, SEC-46, SEC-48): what one project configures or produces - its
applications' history, alert acknowledgements, crawl health and reports, its deleted test cases, its runs to
triage, its quality and cost figures, its jobs - is not listed, opened or restored by a member of another
project, also when both have an application of the same name and when a project has no workspace of its own.
Records from before, filed by an application's name alone, stay the records of the project that owns that
application today.

Projects: Default (dan; every shared application), Team B (bob; no workspace of its own, given the shared
application "shop") and Team W (wendy; a workspace of its own holding its own application also named "shop").

Each class starts its own portal on a free port over a throwaway repository; nothing here touches the real
portal, its data folder or the network.

Run (from agent/intelligence/tests):
    ..\\..\\..\\.venv\\Scripts\\python.exe -m unittest test_project_separation -v
"""

import contextlib
import tempfile
import time
import unittest
import unittest.mock

import helpers
from qeip import auth as auth_mod
from qeip.auth import PROJECT
from qeip.config import read_json, write_json
from qeip.store import ALL_PROJECTS
from test_access_control import Clock, Portal, no_network
from test_testcases import with_pipeline_code


@contextlib.contextmanager
def in_project(pid):
    mark = PROJECT.set(pid)
    try:
        yield
    finally:
        PROJECT.reset(mark)


class ProjectSeparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = paths = cls._repo.__enter__()
        with_pipeline_code(paths)
        helpers.write(paths.ui / "index.html", "<!doctype html><title>t</title>")
        helpers.write(paths.crawl_configs / "shop.json", {"app": "shop", "start_url": "https://shop.example.com/"})
        for name in ("t2", "t3"):
            helpers.write(paths.tests_dir / name / "test_case.json",
                          {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        cls._clock, auth_mod.time = auth_mod.time, Clock()
        cls._network = no_network()
        cls.portal = portal = Portal(paths)
        p = cls.p = portal.p
        p.app_data.assign("t1", "demo")
        p.app_data.assign("t2", "shop")
        p.app_data.assign("t3", "shop")
        cls.admin = admin = portal.first_admin()
        assert portal.call("/api/projects", "POST", {"name": "Team B", "workspace": False}, cookie=admin)[0] == 200
        assert portal.call("/api/projects/team-b", "PUT", {"apps": ["shop"]}, cookie=admin)[0] == 200
        assert portal.call("/api/projects", "POST", {"name": "Team W"}, cookie=admin)[0] == 200
        cls.workspace = p.projects.workspace_root("team-w")
        helpers.write(cls.workspace / "crawl_configs" / "shop.json",
                      {"app": "shop", "start_url": "https://shop.team-w.example.com/"})
        cls.bob = portal.user(admin, "bob", "team-b")
        cls.wendy = portal.user(admin, "wendy", "team-w")
        cls.dan = portal.user(admin, "dan", "default")

    @classmethod
    def tearDownClass(cls):
        cls.portal.close()
        auth_mod.time = cls._clock
        cls._network()
        cls._repo.__exit__(None, None, None)

    def call(self, *args, **kwargs):
        return self.portal.call(*args, **kwargs)

    def job(self, project, kind, app=None, status="DONE", summary=None, params=None):
        with in_project(project):
            job_id = self.p.store.create_job(kind, app=app, title=f"{kind} of {project or 'no project'}",
                                             params=params or {})
        self.p.store.update_job(job_id, status=status, started_at=time.time() - 5,
                                ended_at=None if status in ("RUNNING", "QUEUED") else time.time(),
                                **({"summary": summary} if summary else {}))
        return job_id

    def test_pf_c_review_one_application_name_in_two_projects_keeps_each_projects_pass_figures(self):
        tests = lambda result: {"tests": [{"test": "fw:s.t", "run": result, "app": "shop", "step_counts": {result: 1}}]}
        self.job("team-b", "suite", app="shop", summary=tests("PASS"))
        self.job("team-w", "suite", app="shop", summary=tests("FAIL"))
        seen = {}
        for project in ("team-b", "team-w"):
            with in_project(project):
                card = next(a for a in self.p.app_data.portfolio(self.p.store)["apps"] if a["app"] == "shop")
                kpi = self.p.insights.kpis("shop")["values"]
                seen[project] = (card["tests_passed"], card["tests_run"], kpi["tests_passed"], kpi["tests_run"])
        self.assertEqual(seen["team-b"], (1, 1, 1, 1))
        self.assertEqual(seen["team-w"], (0, 1, 0, 1))

    # ---------------- SEC-42: an application's records, by project ----------------

    def test_two_projects_applications_of_one_name_keep_their_own_kpi_history(self):
        insights = self.p.insights
        write_json(insights.history_file, {"shop": [{"at": 1.0, "states": 7}]})          # from before projects
        with in_project("team-w"):
            self.assertEqual(insights.history("shop"), [], "an older history is the owning project's only")
            insights.snapshot("shop", {"states": 3})
        with in_project("team-b"):
            self.assertEqual([h["states"] for h in insights.history("shop")], [7],
                             "the older history: Team B's, which owns the shared shop today")
            insights.snapshot("shop", {"states": 9})
            self.assertEqual([h["states"] for h in insights.history("shop")], [7, 9])
        with in_project("team-w"):
            self.assertEqual([h["states"] for h in insights.history("shop")], [3])
        with in_project("default"):
            self.assertEqual(insights.history("shop"), [], "Default has shop too, but Team B names it")
        data = self.p.store.kpi_rows(["shop", "team-b:shop", "team-w:shop"])
        self.assertEqual(sorted(data), ["shop", "team-b:shop", "team-w:shop"], "the older entry is kept")
        self.assertFalse(insights.history_file.exists(), "the old file was read into the database once")
        self.assertEqual([h["states"] for h in insights.history("shop")], [7], "no project: as before")

    def test_the_kpi_history_adds_a_row_per_change_and_never_rewrites_a_file(self):      # ARC-72
        insights = self.p.insights
        write_json(insights.history_file, {"kpishop": [{"at": float(i), "states": i} for i in range(3)]})
        self.assertEqual([h["states"] for h in insights.history("kpishop")], [0, 1, 2], "the old file is read once")
        self.assertFalse(insights.history_file.exists())
        self.assertTrue(insights.history_file.with_name("kpi_history.json.migrated").exists())
        insights.snapshot("kpishop", {"states": 3})
        insights.snapshot("kpishop", {"states": 3})            # no change: no row
        self.assertEqual([h["states"] for h in insights.history("kpishop")], [0, 1, 2, 3])
        self.assertFalse(insights.history_file.exists(), "no whole file is written for a change")
        from qeip import insights as insights_mod
        with unittest.mock.patch.object(insights_mod, "HISTORY_KEEP", 3):
            insights.snapshot("kpishop", {"states": 4})
            self.assertEqual([h["states"] for h in insights.history("kpishop")], [2, 3, 4])

    def test_an_alert_acknowledged_in_one_project_is_not_acknowledged_in_another(self):
        cc = self.p.command_center
        write_json(cc.ack_file, {"0123456789ab": {"at": time.time(), "by": "old"}})     # from before projects
        alert = {"id": "0123456789ab", "app": "shop"}
        with in_project("team-b"):
            self.assertTrue(cc._ack_of(cc._acks(), alert), "Team B owns shop's older acknowledgements")
        with in_project("team-w"):
            self.assertIsNone(cc._ack_of(cc._acks(), alert))
            cc.ack(["fedcba987654"], actor="wendy")
            self.assertTrue(cc._ack_of(cc._acks(), {"id": "fedcba987654", "app": "shop"}))
        with in_project("team-b"):
            self.assertIsNone(cc._ack_of(cc._acks(), {"id": "fedcba987654", "app": "shop"}))
            cc.ack(["0123456789ab"], undo=True, actor="bob")
            self.assertIsNone(cc._ack_of(cc._acks(), alert), "undone, also the older acknowledgement")

    def test_crawl_health_marks_and_findings_are_the_projects_own(self):
        health = self.p.crawl_health
        helpers.write(self.paths.data / "crawl_health" / "shop.known.json", {"aaaaaaaaaaaa": {"title": "old"}})
        helpers.write(self.paths.data / "health" / "shop" / "20250101-000000" / "results.json", {"pages": []})
        with in_project("team-w"):
            self.assertEqual(health.known("shop"), {})
            self.assertEqual(health.checks("shop"), [], "another project's older checks are not listed")
            health.set_known("shop", "bbbbbbbbbbbb", actor="wendy")
            self.assertEqual(sorted(health.known("shop")), ["bbbbbbbbbbbb"])
        with in_project("team-b"):
            self.assertEqual(sorted(health.known("shop")), ["aaaaaaaaaaaa"], "the older marks: Team B's")
            self.assertEqual([c["id"] for c in health.checks("shop")], ["20250101-000000"])
            health.set_known("shop", "cccccccccccc", actor="bob")
            self.assertEqual(sorted(health.known("shop")), ["aaaaaaaaaaaa", "cccccccccccc"])
        with in_project("team-w"):
            self.assertEqual(sorted(health.known("shop")), ["bbbbbbbbbbbb"])
        self.assertTrue((self.paths.data / "crawl_health" / "shop.known.json").is_file(), "the older file stays")

    def test_a_release_report_is_listed_and_opened_in_its_own_project_only(self):
        with in_project("team-w"):
            folder = self.p.reports.report_records.folder("")
        helpers.write(folder / "release-shop-default-20260101-000000.html", "<p>Team W's</p>")
        helpers.write(self.paths.exports / "release-shop-default-20250101-000000.html", "<p>from before</p>")
        listed = lambda cookie: [r["name"] for r in self.call("/api/reports", cookie=cookie)[1]]
        self.assertEqual(listed(self.wendy), ["release-shop-default-20260101-000000.html"])
        self.assertEqual(listed(self.bob), ["release-shop-default-20250101-000000.html"],
                         "the older report of shop: Team B's, which owns the shared shop today")
        self.assertEqual(listed(self.dan), [], "Default: not another project's reports")
        own, older = "/api/reports/release-shop-default-20260101-000000.html", \
            "/api/reports/release-shop-default-20250101-000000.html"
        self.assertEqual(self.call(own, cookie=self.wendy)[0], 200)
        self.assertEqual(self.call(own, cookie=self.bob)[0], 403, "same application name, another project's")
        self.assertEqual(self.call(own, cookie=self.dan)[0], 403, "a project without a workspace checks too")
        self.assertEqual(self.call(older, cookie=self.bob)[0], 200)
        self.assertEqual(self.call(older, cookie=self.wendy)[0], 403)
        self.assertEqual(self.call(older, cookie=self.dan)[0], 403)
        self.assertEqual(self.call("/api/reports/release-shop-default-20990101-000000.html",
                                   cookie=self.wendy)[0], 404)
        rel = self.paths.rel(folder / "release-shop-default-20260101-000000.html").replace("\\", "/")
        self.assertEqual(self.call(f"/api/file?path={rel}", cookie=self.bob)[0], 403,
                         "another project's records folder is not read as a file either")

    # ---------------- SEC-44: the deleted test cases bin ----------------

    def test_the_bin_lists_and_restores_the_projects_own_deleted_test_cases(self):
        status, info, _ = self.call("/api/testcases/t3/delete", "POST", {}, cookie=self.bob)
        self.assertEqual(status, 200, info)
        older = self.paths.data / "deleted" / "test_cases" / "20250101-000000-000-t9"
        helpers.write(older / "deleted.json", {"name": "t9", "app": "demo", "original": "t9", "kind": "folder",
                                               "at": 1.0, "objective": "", "steps": 0})
        bin_of = lambda cookie, q="": [e["id"] for e in self.call(f"/api/deleted-testcases{q}", cookie=cookie)[1]]
        self.assertEqual(bin_of(self.bob), [info["id"]])
        self.assertEqual(bin_of(self.dan), [older.name], "Default: not Team B's")
        self.assertEqual(self.call("/api/deleted-testcases?app=shop", cookie=self.dan)[0], 403,
                         "shop is Team B's: Default does not have it (SEC-51)")
        self.assertEqual(bin_of(self.wendy), [], "Team W's bin is its own workspace's")
        self.assertEqual(self.call(f"/api/deleted-testcases/{info['id']}/restore", "POST", {}, cookie=self.dan)[0], 404)
        self.assertEqual(self.call(f"/api/deleted-testcases/{older.name}/restore", "POST", {}, cookie=self.bob)[0], 404,
                         "an older entry of another project's application")
        self.assertTrue((self.paths.data / "deleted" / "test_cases" / info["id"]).is_dir(), "nothing was restored")
        status, body, _ = self.call(f"/api/deleted-testcases/{info['id']}/restore", "POST", {}, cookie=self.bob)
        self.assertEqual(status, 200, body)
        self.assertTrue((self.paths.tests_dir / "t3" / "test_case.json").is_file())

    # ---------------- SEC-45: failure triage ----------------

    def test_failure_triage_offers_and_picks_the_projects_own_runs_only(self):
        mine = self.job("team-w", "run", summary={"tests": [{"test": "w1", "run": "FAIL"}]})
        other = self.job(None, "run", summary={"tests": [{"test": "t1", "run": "FAIL"}]})    # newer, Default's
        sources = [s["id"] for s in self.call("/api/triage/sources", cookie=self.wendy)[1]["sources"]
                   if s["kind"] != "file"]
        self.assertIn(f"job:{mine}", sources)
        self.assertNotIn(f"job:{other}", sources)
        status, report, _ = self.call("/api/triage", cookie=self.wendy)
        self.assertEqual((status, report["source"]["id"]), (200, f"job:{mine}"), "the default pick is its own")
        bob_sources = [s["id"] for s in self.call("/api/triage/sources", cookie=self.bob)[1]["sources"]]
        self.assertFalse({f"job:{mine}", f"job:{other}"} & set(bob_sources))
        with in_project("team-b"):
            with self.assertRaises(KeyError):
                self.p.triage_agent.items(f"job:{other}")

    # ---------------- SEC-46: quality, cost and history ----------------

    def test_quality_cost_and_history_on_all_applications_are_the_projects_own(self):
        tests_run = lambda cookie: self.call("/api/telemetry?days=30&mode=live", cookie=cookie)[1]["totals"]["tests"]
        before_w, before_d = tests_run(self.wendy), tests_run(self.dan)      # other tests' runs of the class
        build_w = self.job("team-w", "build", app="shop",
                           summary={"tests": [{"test": "w1", "status": "OK"}, {"test": "w2", "status": "ERROR"}]})
        build_d = self.job(None, "build", app="demo", summary={"tests": [{"test": "t1", "status": "OK"}]})
        self.job("team-w", "run", app="shop", summary={"tests": [{"test": "w1", "run": "PASS", "seconds": 2}]})
        self.job(None, "run", app="demo", summary={"tests": [{"test": "t1", "run": "FAIL", "seconds": 3}]})
        now = time.time()
        self.p.store.add_rows("model_calls", [
            {"job_id": build_w, "test": "w1", "agent": "planner", "model": "m", "calls": 4, "failed_calls": 0,
             "detail": {"recorded": True}, "recorded_at": now},
            {"job_id": build_d, "test": "t1", "agent": "planner", "model": "m", "calls": 7, "failed_calls": 0,
             "detail": {"recorded": True}, "recorded_at": now}])
        self.p.store.add_rows("step_outcomes", [
            {"job_id": build_w, "test": "w1", "step_no": 1, "keyword": "Open Shop", "locate": "MATCH",
             "result": "PASS", "recorded_at": now},
            {"job_id": build_d, "test": "t1", "step_no": 1, "keyword": "Open Shop", "locate": "NO_MATCH",
             "result": "FAIL", "recorded_at": now}])
        trend = self.call("/api/build/trend", cookie=self.wendy)[1]["total"]
        self.assertEqual(trend["builds"], 2, "Team W's builds only")
        self.assertEqual(trend["steps_need"], 1, "Team W's steps only")
        self.assertEqual(trend["model_totals"]["calls"], 4, "Team W's model calls (their cost) only")
        self.assertEqual(tests_run(self.wendy) - before_w, 1, "Team W's new run only")
        self.assertEqual(tests_run(self.dan) - before_d, 1, "Default's new run only")
        flaky = self.call("/api/flaky", cookie=self.wendy)[1]
        self.assertNotIn("t1", [t.get("test") for t in flaky["tests"]])
        with in_project("team-w"):
            rows = self.p.store.job_rows("model_calls", "team-w")
            history = self.p.elements.history({"uses": [{"test": "t1", "keyword": "Open Shop"},
                                                        {"test": "w1", "keyword": "Open Shop"}]})
        self.assertEqual([r["calls"] for r in rows], [4])
        self.assertEqual([h["job"] for h in history], [build_w], "a locator's history: Team W's runs only")
        self.assertEqual(sorted(r["calls"] for r in self.p.store.job_rows("model_calls", ALL_PROJECTS)), [4, 7],
                         "a platform-wide view names every project on purpose")

    def test_reads_with_no_project_never_return_every_projects_rows_new_76(self):
        """Sign-in off, an API call that names no project and a request with no project all reach the store with
        no project set: that is Default's rows (the owner of an application, else Default), never Team W's."""
        build_w = self.job("team-w", "build", app="shop", summary={"tests": [{"test": "w1", "status": "ERROR"}]})
        build_d = self.job(None, "build", app="demo", summary={"tests": [{"test": "t1", "status": "OK"}]})
        now = time.time()
        self.p.store.add_rows("model_calls", [
            {"job_id": build_w, "test": "w1", "agent": "planner", "model": "m", "calls": 4, "failed_calls": 0,
             "detail": {"recorded": True}, "recorded_at": now},
            {"job_id": build_d, "test": "t1", "agent": "planner", "model": "m", "calls": 7, "failed_calls": 0,
             "detail": {"recorded": True}, "recorded_at": now}])
        self.p.store.add_rows("step_outcomes", [
            {"job_id": build_w, "test": "w1", "step_no": 1, "keyword": "Open Shop", "result": "FAIL", "recorded_at": now},
            {"job_id": build_d, "test": "t1", "step_no": 1, "keyword": "Open Shop", "result": "FAIL", "recorded_at": now}])
        self.p.store.event("note", "team w only", ref={"job": build_w})
        self.assertIsNone(PROJECT.get())
        for none in (None, ""):
            calls = [r["job_id"] for r in self.p.store.job_rows("model_calls", none)]
            self.assertIn(build_d, calls)
            self.assertNotIn(build_w, calls, "project None is not every project")
            self.assertNotIn("team w only", [e["message"] for e in self.p.store.project_events(none)])
        self.assertIn(build_w, [r["job_id"] for r in self.p.store.job_rows("model_calls", ALL_PROJECTS)])
        self.assertIn("team w only", [e["message"] for e in self.p.store.project_events(ALL_PROJECTS)])
        failed = {f["job"] for f in self.p.run_history.failures([build_w, build_d])}
        self.assertEqual(failed, {build_d}, "failures read with no project: Default's only")
        with in_project("team-w"):
            seen = [r["job_id"] for r in self.p.store.job_rows("model_calls", None)]
            self.assertIn(build_w, seen, "the request's project wins over Default")
            self.assertNotIn(build_d, seen)

    def test_jobs_listed_with_no_project_chosen_are_never_every_projects_new_76(self):
        mine = self.job("team-w", "suite", app="zz-list", summary={"tests": []})
        other = self.job(None, "suite", app="zz-list", summary={"tests": []})
        ids = lambda project: {j["id"] for j in self.p.store.list_jobs(kind="suite", app="zz-list", project=project)}
        self.assertEqual(ids(None), {other}, "no project chosen: Default's jobs, not Team W's")
        self.assertEqual(ids(ALL_PROJECTS), {mine, other}, "every project's jobs only when named on purpose")
        with in_project("team-w"):
            self.assertEqual(ids(None), {mine})
        # an access token always belongs to one project: its request lists that project's jobs only
        token, _ = self.p.access_tokens.create("wendy", "team-w", ["exec.view"], "ci", allowed=["exec.view"])
        status, body, _ = self.call("/api/jobs?app=zz-list&kind=suite", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(status, 200, body)
        self.assertEqual({j["id"] for j in body}, {mine}, "the token's project's jobs, never Default's")

    def test_reads_with_an_application_owned_by_another_project_use_that_owners_new_76(self):
        mine = self.job("team-w", "suite", app="zz-owned", summary={"tests": []})
        other = self.job(None, "suite", app="zz-owned", summary={"tests": []})
        build = self.job("team-w", "build", app="zz-owned", summary={"tests": []})
        self.p.store.add_rows("model_calls", [{"job_id": build, "test": "w", "agent": "a", "model": "m", "calls": 1,
                                               "failed_calls": 0, "detail": {}, "recorded_at": time.time()}])
        self.p.store.event("note", "owned by w", ref={"job": build}, app="zz-owned")
        with unittest.mock.patch.object(self.p.projects, "legacy_owner",
                                        lambda app: "team-w" if app == "zz-owned" else "default"):
            got = {j["id"] for j in self.p.store.list_jobs(kind="suite", app="zz-owned")}
            self.assertEqual(got, {mine}, "the owner's jobs, not Default's")
            self.assertIn(build, [r["job_id"] for r in self.p.store.job_rows("model_calls", None, app="zz-owned")])
            self.assertIn("owned by w", [e["message"] for e in self.p.store.project_events(None, app="zz-owned")])
            self.assertNotIn(mine, {j["id"] for j in self.p.store.list_jobs(kind="suite")}, "no application: Default's")
            self.assertNotIn(build, [r["job_id"] for r in self.p.store.job_rows("model_calls", None)])
        self.assertIn(other, {j["id"] for j in self.p.store.list_jobs(kind="suite", app="zz-owned")}, "no owner known: Default's")

    # ---------------- SEC-48: jobs listed with the project ----------------

    def test_jobs_listed_for_a_test_or_an_application_are_the_projects_own(self):
        crawl = self.job("team-w", "crawl", app="shop", status="RUNNING")
        proposing = self.job("team-w", "concrete", status="RUNNING", params={"test": "t2"})
        with in_project("team-b"):
            self.assertIsNone(self.p.crawl_health.running_crawl("shop"), "Team W's crawl of its own shop")
            self.assertEqual(self.p.concrete._jobs("t2"), [], "Team W's job for its test of the same name")
        with in_project("team-w"):
            self.assertEqual(self.p.crawl_health.running_crawl("shop"), crawl)
            self.assertEqual([j["id"] for j in self.p.concrete._jobs("t2")], [proposing])
        for job_id in (crawl, proposing):
            self.p.store.update_job(job_id, status="CANCELLED", ended_at=time.time())


    # ---------------- SEC-51: Default has the shared applications no other project has ----------------

    def test_default_sees_only_shared_applications_no_other_project_has_and_checks_test_names(self):
        def apps(cookie):
            return sorted(a["app"] for a in self.call("/api/apps", cookie=cookie)[1])

        def tests(cookie):
            return {t["name"] for t in self.call("/api/testcases", cookie=cookie)[1]["tests"]}

        self.assertEqual(apps(self.dan), ["demo"], "shop is Team B's: not Default's")
        self.assertEqual(apps(self.bob), ["shop"])
        self.assertIn("shop", apps(self.admin), "a platform administrator still sees every application")
        with in_project(None):
            loose = sorted(self.p.app_data.tests_by_app().get("") or [])
        self.assertTrue(loose, "the repository has a test of no application")
        dan = tests(self.dan)
        self.assertIn("t1", dan)
        self.assertTrue(set(loose) <= dan, "tests of no application stay Default's")
        self.assertFalse({"t2", "t3"} & dan, "Team B's tests are not listed in Default")
        self.assertEqual(self.call("/api/testcases/t2", cookie=self.dan)[0], 403, "nor opened by name")
        self.assertEqual(self.call("/api/testcases?app=shop", cookie=self.dan)[0], 403)
        self.assertEqual(self.call("/api/testcases/t1", cookie=self.dan)[0], 200)
        self.assertEqual(self.call(f"/api/testcases/{loose[0]}", cookie=self.dan)[0], 200)
        self.assertEqual(self.call(f"/api/testcases/{loose[0]}", cookie=self.bob)[0], 403)
        self.assertEqual(self.call("/api/testcases/t2", cookie=self.bob)[0], 200)
        with in_project("default"):
            self.assertNotIn("shop", self.p.apps.names())
        with in_project("team-w"):
            self.assertEqual(self.p.apps.names(), ["shop"], "a workspace project: its own applications")

    # ---------------- SEC-50: the other stores of an application, by project ----------------

    def test_page_scans_are_listed_and_opened_in_their_own_project_only(self):
        scans = self.p.page_scans
        old = scans.new_item("shop", "default", "https://shop.example.com/old", origin="scan")   # no project
        self.assertNotIn("project", old)
        with in_project("team-w"):
            mine = scans.new_item("shop", "default", "https://shop.team-w.example.com/a", origin="scan")
            helpers.write(scans.root / mine["id"] / "page" / "screenshots" / "1.jpg", "jpg")
            self.assertEqual(mine["project"], "team-w")
            listed = [i["id"] for i in scans.list("shop", light=True)["items"]]
            self.assertIn(mine["id"], listed)
            self.assertNotIn(old["id"], listed, "an older scan of shop is Team B's, which owns it today")
            with self.assertRaises(KeyError):
                scans.get(old["id"])
        with in_project("team-b"):
            listed = [i["id"] for i in scans.list("shop", light=True)["items"]]
            self.assertIn(old["id"], listed)
            self.assertNotIn(mine["id"], listed)
            for act in (scans.get, scans.discard):
                with self.assertRaises(KeyError):
                    act(mine["id"])
            with self.assertRaises(PermissionError):
                scans.image(self.paths.rel(scans.root / mine["id"] / "page" / "screenshots" / "1.jpg"))
        with in_project("default"):
            self.assertNotIn(old["id"], [i["id"] for i in scans.list("shop", light=True)["items"]])
        self.assertIn(mine["id"], [i["id"] for i in scans.list("shop", light=True)["items"]], "no project: all")

    def test_tests_flagged_for_a_rebuild_are_the_projects_own(self):
        scans = self.p.page_scans
        write_json(scans.changes_file, {"shop": {"home": {"at": 1.0, "reason": "old", "tests": ["t2"]}}})
        with in_project("team-w"):
            self.assertEqual(scans.pending_rebuilds("shop"), {}, "the older flags are Team B's")
            scans.flag("shop", "cart", ["w1"], "saved")
            self.assertEqual(sorted(scans.pending_rebuilds("shop")), ["w1"])
        with in_project("team-b"):
            self.assertEqual(sorted(scans.pending_rebuilds("shop")), ["t2"])
            scans.flag("shop", "list", ["t3"], "saved")
            self.assertEqual(sorted(scans.pending_rebuilds()), ["t2", "t3"], "its own, with its older ones")
        build = self.job("team-b", "build", "shop", params={"tests": ["t2", "t3", "w1"]})
        with in_project("team-b"):
            scans.clear_built({**self.p.store.get_job(build), "started_at": time.time() + 5})
            self.assertEqual(scans.pending_rebuilds("shop"), {})
        with in_project("team-w"):
            self.assertEqual(sorted(scans.pending_rebuilds("shop")), ["w1"], "another project's build clears none")
        self.assertIn("shop", read_json(scans.changes_file), "the older entry stays")

    def test_locator_fixes_are_the_projects_own(self):
        elements = self.p.elements
        older = self.paths.data / "locator_fixes.json"
        write_json(older, {"home::LOGIN": {"page": "home", "name": "LOGIN", "selector": "#a", "was": "#b"}})
        try:
            with in_project("default"):
                self.assertEqual(sorted(elements._fixes()), ["home::LOGIN"], "the older file: Default's, moved into its folder")
                self.assertTrue((self.paths.data / "by_project" / "default" / "locator_fixes.json").is_file())
            with in_project("team-w"):
                self.assertEqual(elements._fixes(), {})
                write_json(elements._fixes_out(), {"cart::BUY": {"page": "cart", "name": "BUY"}})
                self.assertEqual(sorted(elements._fixes()), ["cart::BUY"])
            with in_project("team-b"):
                self.assertEqual(elements._fixes(), {})
            with in_project("default"):
                self.assertEqual(sorted(elements._fixes()), ["home::LOGIN"])
        finally:        # LOC-G: the older file was moved to the project that owns it (kept as .moved)
            older.with_name(older.name + ".moved").unlink()

    def test_browser_profiles_journey_tries_suite_runs_and_crawl_graphs_are_kept_by_project(self):
        data = self.paths.data
        (data / "scan_browser" / "shop").mkdir(parents=True, exist_ok=True)          # from before projects
        (data / "recorder_profiles" / "shop").mkdir(parents=True, exist_ok=True)
        helpers.write(data / "recordings" / "tries" / "shop" / "j1.json", {"reached": 2})
        rec = self.p.recordings
        with in_project("team-b"):
            self.assertEqual(self.p.page_scans.browser_profile("shop"), data / "scan_browser" / "shop",
                             "Team B owns shop: it keeps the older profile")
            self.assertEqual(rec.profile("shop"), data / "recorder_profiles" / "shop")
            self.assertEqual(read_json(rec.tried_file("shop", "j1")), {"reached": 2})
        with in_project("team-w"):
            own = data / "by_project" / "team-w"
            self.assertEqual(self.p.page_scans.browser_profile("shop"), own / "scan_browser" / "shop")
            self.assertEqual(rec.profile("shop"), own / "recorder_profiles" / "shop")
            self.assertIsNone(read_json(rec.tried_file("shop", "j1"), None), "Team B's try is not Team W's")
            self.assertEqual(rec.tries_folder("shop"), own / "recordings" / "tries" / "shop")
            run = self.p.frameworks.job_dir()
            self.assertEqual(run.parent, own / "suite_runs")
        run.rmdir()

    # ---------------- SEC-52: recording sessions and the recording routes, by project ----------------

    def test_recording_sessions_are_kept_by_project_and_stopped_in_their_own_project_only(self):
        rec, data = self.p.recordings, self.paths.data
        with in_project("team-w"):
            mine = rec.new_session("shop")
        self.assertEqual(mine.parent, data / "by_project" / "team-w" / "recordings")
        older = rec.new_session("shop")                                           # no project: the older place
        self.assertEqual(older.parent, data / "recordings")

        def job(project, session):
            row = {"kind": "record", "status": "RUNNING", "params": {"app": "shop", "session": self.paths.rel(session)}}
            return {**row, "project": project} if project else row

        with in_project("team-b"):
            with self.assertRaises(ValueError, msg="Team W's session"):
                rec.stop(job("team-w", mine))
            self.assertTrue(rec.stop(job(None, older)), "an older session of shop: Team B's, which owns it")
            with self.assertRaises(ValueError, msg="a session outside its job's project's folder"):
                rec.stop(job("team-b", mine))
        for pid in ("default", "team-w"):
            with in_project(pid), self.assertRaises(ValueError, msg=pid):
                rec.stop(job(None, older))
        with in_project("team-w"):
            self.assertTrue(rec.stop(job("team-w", mine)))
            with self.assertRaises(ValueError, msg="tries/ is not a session"):
                rec.stop(job("team-w", (data / "by_project" / "team-w" / "recordings" / "tries")))

    def test_every_recording_route_refuses_another_projects_application_and_job(self):
        bob_job = self.job("team-b", "record", "shop", status="RUNNING", params={"app": "shop"})
        refused = [("/api/recordings?app=shop", "GET", None),
                   ("/api/recordings/x.recording.json?app=shop", "GET", None),
                   ("/api/recordings/x.recording.json/test-case?app=shop", "GET", None),
                   ("/api/recordings/x.recording.json/move", "POST", {"app": "shop", "to": "demo"}),
                   ("/api/recordings/try", "POST", {"app": "shop", "journey": "j"}),
                   ("/api/record", "POST", {"app": "shop", "scenario": "s"}),
                   (f"/api/record/{bob_job}/stop", "POST", {})]
        for path, method, body in refused:
            status, out, _ = self.call(path, method, body, cookie=self.dan)
            self.assertEqual(status, 403, (path, out))
        status, out, _ = self.call(f"/api/record/{bob_job}/stop", "POST", {}, cookie=self.wendy)
        self.assertEqual(status, 403, "Team W has a shop of its own, but not Team B's job")
        for cookie in (self.bob, self.wendy):       # their own shop: not refused (the stub crawler reads no config)
            status, out, _ = self.call("/api/recordings?app=shop", cookie=cookie)
            self.assertNotEqual(status, 403, out)


class LegacyOwnerTests(unittest.TestCase):
    """Who owns the records filed by an application's name alone, before projects kept their own."""

    def test_the_owner_is_the_project_naming_a_shared_application_else_default_else_a_workspaces(self):
        with helpers.temp_repo() as paths, tempfile.TemporaryDirectory():
            from qeip.projects import Projects
            from qeip.store import Store
            store = Store(paths.data / "qeip.sqlite")
            try:
                projects = Projects(paths, store)
                helpers.write(paths.crawl_configs / "shop.json", {"app": "shop"})
                b = projects.create("Team B", workspace=False)["id"]
                w = projects.create("Team W")["id"]
                helpers.write(projects.workspace_root(w) / "crawl_configs" / "own.json", {"app": "own"})
                self.assertEqual(projects.legacy_owner("shop"), "default", "every shared application: Default's")
                projects.update(b, apps=["shop"])
                self.assertEqual(projects.legacy_owner("shop"), b, "a project that names it")
                self.assertEqual(projects.legacy_owner("own"), w, "only a workspace has it")
                self.assertEqual(projects.legacy_owner("gone"), "default")
                self.assertEqual(projects.legacy_owner(None), "default", "no application: Default's")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
