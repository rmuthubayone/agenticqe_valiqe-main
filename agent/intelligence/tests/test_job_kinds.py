r"""
The one table of job kinds (ACT-A, FEED-B), the feed's application (FEED-A), a crawl with unfinished pages (ACT-C)
and a framework run with no application (FWR-B).

Run (from agent/intelligence/tests):
    ..\..\..\.venv\Scripts\python.exe -m unittest test_job_kinds
"""

import json
import re
import threading
import time
import urllib.error
import urllib.request
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import helpers
from qeip import job_kinds, jobs, notifications
from qeip.api import Platform, register_routes
from qeip.routes.common import _kind_arg
from qeip.web import ApiError, Router, make_server

UI = Path(__file__).resolve().parents[1] / "ui" / "js"
QEIP = Path(__file__).resolve().parents[1] / "qeip"


class Base(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        from qeip import private_files
        private_files.secure(self.paths)
        self.p = Platform(self.paths, start_threads=False)

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def job(self, kind, status="DONE", app="demo", ago=3600, summary=None, exit_code=None, event=True, event_app="same"):
        s = self.p.store
        j = s.create_job(kind, app=app, title=f"{kind} job", command=["x"])
        now = time.time() - ago
        fields = dict(status=status, created_at=now - 40, started_at=now - 30, ended_at=now)
        if summary is not None:
            fields["summary"] = summary
        if exit_code is not None:
            fields["exit_code"] = exit_code
        s.update_job(j, **fields)
        if event:
            s.add_rows("events", [{"ts": now, "kind": "job_finished", "message": f"{kind} {status}",
                                   "app": app if event_app == "same" else event_app,
                                   "severity": "info" if status == "DONE" else "warn", "ref": {"job": j}}])
        return j


class JobKindTableTests(Base):
    def test_every_kind_the_server_knows_is_in_the_table(self):
        known = set(jobs.LANES) | set(notifications.KINDS) | {"concrete"}
        self.assertEqual(known - set(job_kinds.KINDS), set())

    def test_unlisted_kind_has_a_word_and_a_safe_link(self):
        self.assertEqual(job_kinds.word("some_new_kind"), "Some new kind")
        self.assertEqual(job_kinds.link("some_new_kind", "j1"), job_kinds.FALLBACK_ROUTE)
        self.assertEqual(job_kinds.link("concrete", "a/b"), "#/build/cases/job/a%2Fb")
        self.assertEqual(job_kinds.event_word("concrete_finished"), "Propose concrete steps finished")

    def test_no_second_list_of_kinds_in_the_code(self):
        for name in ("insights.py", "alerts.py", "notifications.py"):
            text = (QEIP / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r'"#/(build/cases|exec/suites|asb/runs|asb/onefw)/?[a-z/]*"', name)
        for f in UI.rglob("*.js"):
            text = f.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"KIND_(WORD|ROUTE)\s*=\s*\{\s*\w+:", f.name)

    def test_kind_filter_takes_any_code_name_but_nothing_else(self):
        self.assertEqual(_kind_arg(SimpleNamespace(arg=lambda n, d=None: "some_new_kind")), "some_new_kind")
        self.assertIsNone(_kind_arg(SimpleNamespace(arg=lambda n, d=None: "")))
        with self.assertRaises(ApiError):
            _kind_arg(SimpleNamespace(arg=lambda n, d=None: "a/b; drop"))

    def test_activity_lists_every_kind_with_words_and_working_links(self):
        for kind in ("concrete", "suite", "e2e", "journey_try", "some_new_kind", "crawl"):
            self.job(kind)
        cc = self.p.command_center
        act = cc.activity(days=7)
        words = {k["kind"]: k["word"] for k in act["kinds"]}
        self.assertEqual(words["concrete"], "Propose concrete steps")
        self.assertEqual(words["some_new_kind"], "Some new kind")
        self.assertEqual(words["suite"], "Suite run")
        by = {j["kind"]: j for j in act["jobs"]}
        self.assertEqual(by["concrete"]["link"], f"#/build/cases/job/{by['concrete']['id']}")
        self.assertEqual(by["some_new_kind"]["link"], job_kinds.FALLBACK_ROUTE)
        self.assertEqual(by["e2e"]["kind_word"], "Scenario run")
        # filtering by one kind still offers the others in the filter (it is built from what the server returned)
        one = cc.activity(days=7, kind="concrete")
        self.assertEqual([j["kind"] for j in one["jobs"]], ["concrete"])
        self.assertEqual({k["kind"] for k in one["kinds"]}, {k["kind"] for k in act["kinds"]})

    def test_running_now_carries_word_and_link_whatever_the_status_filter(self):
        running = self.job("run", "RUNNING")
        self.job("run", "DONE")
        act = self.p.command_center.activity(days=7, status="DONE")
        self.assertEqual([j["id"] for j in act["running"]], [running])
        self.assertEqual(act["running"][0]["kind_word"], "Test run")
        self.assertEqual(act["running"][0]["link"], f"#/exec/runs/{running}")
        self.assertNotIn("command", act["running"][0])

    def test_feed_shows_words_and_real_links_for_newer_kinds(self):
        a = self.job("concrete")
        b = self.job("some_new_kind", status="FAILED")
        c = self.job("scenario")
        feed = self.p.insights.feed(app="demo")
        by = {i["job"]: i for i in feed["items"] if i.get("job")}
        self.assertEqual(by[a]["title"], "Propose concrete steps finished: concrete job")
        self.assertEqual(by[a]["link"], f"#/build/cases/job/{a}")
        self.assertEqual(by[b]["link"], job_kinds.FALLBACK_ROUTE)
        self.assertTrue(by[b]["title"].startswith("Some new kind failed"))
        self.assertEqual(by[c]["link"], f"#/asb/scenario/job/{c}")
        self.assertEqual(feed["kind_words"]["concrete_finished"], "Propose concrete steps finished")
        for i in self.p.command_center.alerts(app="demo")["items"]:
            self.assertNotRegex(i.get("link") or "", r"^#/[0-9a-f]{6,}")
        self.assertEqual(table_keys(), set(job_kinds.KINDS))


class FeedApplicationTests(Base):
    """FEED-A: an application's feed and alerts never show another application's builds and runs."""

    def setUp(self):
        super().setUp()
        owners = {"alpha": ["t_alpha"], "beta": ["t_beta"], "": ["t_none"]}
        patcher = mock.patch.object(self.p.app_data, "tests_by_app", return_value=owners)
        patcher.start()
        self.addCleanup(patcher.stop)

    def made(self):
        def tests(name):
            return {"tests": [{"test": name, "run": "FAIL"}]}
        return {
            "alpha": self.job("run", "FAILED", app=None, summary=tests("t_alpha")),
            "beta": self.job("run", "FAILED", app=None, summary=tests("t_beta")),
            "unknown": self.job("run", "FAILED", app=None, summary=tests("t_none")),
            "backfilled": self.job("build", "FAILED", app="beta", event_app=None),
        }

    def ids(self, items):
        return {i["job"] for i in items if i.get("job")}

    def test_feed_of_one_application_drops_the_others(self):
        j = self.made()
        self.assertEqual(self.ids(self.p.insights.feed(app="alpha")["items"]), {j["alpha"], j["unknown"]})
        self.assertEqual(self.ids(self.p.insights.feed(app="beta")["items"]),
                         {j["beta"], j["unknown"], j["backfilled"]})

    def test_a_job_with_no_application_is_given_the_application_of_its_tests(self):
        j = self.made()
        by = {i["job"]: i["app"] for i in self.p.insights.feed()["items"] if i.get("job")}
        self.assertEqual((by[j["alpha"]], by[j["beta"]], by[j["unknown"]], by[j["backfilled"]]),
                         ("alpha", "beta", None, "beta"))

    def test_alerts_agree_with_the_feed(self):
        j = self.made()
        mine = self.ids(self.p.command_center.alerts(app="alpha")["items"])
        self.assertEqual(mine, {j["alpha"], j["unknown"]})
        self.assertEqual(len(self.ids(self.p.command_center.alerts()["items"])), 4)


class UnfinishedCrawlTests(Base):
    """ACT-C: a crawl that ended with exit 3 (some pages unfinished) is a warning, not a clean success."""

    def crawl(self, exit_code, ago=3600):
        return self.job("crawl", exit_code=exit_code, ago=ago, summary={
            "out": "crawl_out/demo", "pages": 5, "pages_finished": 3, "states": 7,
            "unfinished_pages": [{"page": "a", "error": "x"}, {"page": "b", "error": "y"}]})

    def test_activity_shows_the_warning_with_the_number(self):
        bad, clean = self.crawl(3), self.crawl(0)
        by = {j["id"]: j for j in self.p.command_center.activity(days=7)["jobs"]}
        self.assertEqual(by[bad]["warning"], "2 page(s) unfinished")
        self.assertIsNone(by[clean]["warning"])
        self.assertEqual(by[bad]["status"], "DONE")

    def test_feed_and_alerts_show_it_as_one_warning(self):
        bad, clean = self.crawl(3), self.crawl(0, ago=7200)
        items = {i["job"]: i for i in self.p.insights.feed(app="demo")["items"] if i.get("job")}
        self.assertEqual(items[bad]["severity"], "warn")
        self.assertIn("2 page(s) unfinished", items[bad]["title"])
        self.assertEqual(items[clean]["severity"], "info")
        alerts = self.p.command_center.alerts(app="demo")["items"]
        self.assertEqual([i["job"] for i in alerts if i.get("job")], [bad])

    def test_no_second_alert_when_the_crawl_health_already_raised_one(self):
        bad = self.crawl(3)
        out = self.p.command_center._out_id("crawl_out/demo")
        health = {"ts": time.time() - 3000, "app": "demo", "kind": "health_crawl", "severity": "error",
                  "title": "1 error finding(s) in the crawl: 1 broken link", "detail": None, "link": "#/disc/health",
                  "crawl_out": out}
        with mock.patch.object(self.p.crawl_health, "alerts", return_value=[health]):
            alerts = self.p.command_center.alerts(app="demo")["items"]
        self.assertEqual([i["kind"] for i in alerts], ["health_crawl"], "one alert for the crawl, not two")
        self.assertIn(bad, {j["id"] for j in self.p.command_center.activity(days=7)["jobs"]})
        with mock.patch.object(self.p.crawl_health, "alerts", return_value=[dict(health, crawl_out="elsewhere")]):
            kinds = sorted(i["kind"] for i in self.p.command_center.alerts(app="demo")["items"])
        self.assertEqual(kinds, ["crawl_finished", "health_crawl"], "another crawl's finding does not hide it")


class OneAlertPerJobTests(Base):
    """ALR-B: a failed page scan is one alert, and a job a person cancelled is information, not a warning."""

    def scan(self, status):
        j = self.job("scan", status=status)
        now = time.time() - 3600
        self.p.store.add_rows("events", [{"ts": now, "kind": "page_scanned", "message": "page/x: failed",
                                          "app": "demo", "severity": "warn",
                                          "ref": {"job": j, "error": "the tab does not answer"}}])
        return j

    def test_a_failed_run_keeps_its_line_beside_events_that_are_not_results(self):
        j = self.job("run", status="FAILED")
        now = time.time() - 3600
        self.p.store.add_rows("events", [{"ts": now, "kind": k, "message": k, "app": "demo", "severity": "info",
                                          "ref": {"job": j}} for k in ("job_queued", "kpi_failed", "ingest_failed")])
        self.assertIn(j, [i.get("job") for i in self.p.command_center.alerts(app="demo")["items"]])

    def test_the_scan_alert_shows_the_scans_error(self):
        self.scan("FAILED")
        item = self.p.command_center.alerts(app="demo")["items"][0]
        self.assertEqual(item["detail"], "the tab does not answer")

    def test_a_failed_page_scan_is_one_alert(self):
        j = self.scan("FAILED")
        self.scan_alert_kinds = [i["kind"] for i in self.p.command_center.alerts(app="demo")["items"]]
        self.assertEqual(self.scan_alert_kinds, ["page_scanned"])
        feed = [i for i in self.p.insights.feed(app="demo")["items"]]
        self.assertEqual(len(feed), 1)

    def test_a_job_with_no_event_of_its_own_keeps_its_job_line(self):
        j = self.job("scan", status="FAILED")
        self.assertEqual([i["job"] for i in self.p.command_center.alerts(app="demo")["items"]], [j])

    def test_a_cancelled_job_is_information_in_the_feed_and_not_an_alert(self):
        j = self.job("build", status="CANCELLED")
        item = [i for i in self.p.insights.feed(app="demo")["items"] if i.get("job") == j][0]
        self.assertEqual(item["severity"], "info")
        self.assertEqual(self.p.command_center.alerts(app="demo")["items"], [])

    def test_messages_and_the_feed_ask_the_same_question(self):
        from qeip import job_outcome
        self.assertTrue(job_outcome.stopped({"status": "CANCELLED"}))
        self.assertFalse(job_outcome.stopped({"status": "FAILED"}))
        job = {"kind": "run", "status": "CANCELLED", "params": {}, "summary": {}}
        _, lines, body = self.p.alerts.message_of(job, "run")
        self.assertEqual(body["outcome"], "stopped")



class RepeatedInfoTests(Base):
    """FEED-C: identical information lines show once with a count; warnings are never folded."""

    def ev(self, kind, msg, sev, ago):
        self.p.store.add_rows("events", [{"ts": time.time() - ago, "kind": kind, "message": msg, "app": "demo",
                                          "severity": sev, "ref": {}}])

    def test_repeated_identical_info_lines_show_once_with_a_count(self):
        for n in range(4):
            self.ev("readiness", "demo/dev: OK", "info", 100 + n)
        self.ev("readiness", "demo/dev: WARN", "warn", 500)
        self.ev("readiness", "demo/dev: WARN", "warn", 600)
        d = self.p.insights.feed(app="demo")
        ok = [i for i in d["items"] if i["title"].endswith("OK")]
        self.assertEqual([i["count"] for i in ok], [4])
        self.assertEqual(len([i for i in d["items"] if i["title"].endswith("WARN")]), 2)
        self.assertEqual(d["kind_words"]["readiness"], "Readiness")



class FrameworkRunApplicationTests(Base):
    """FWR-B: a framework run of "the test's folder" (no application chosen) is listed, and named when it ends."""

    def test_the_run_takes_the_application_all_its_tests_belong_to(self):
        ops = self.p
        one = self.job("suite", app=None)
        two = self.job("suite", app=None)
        none = self.job("suite", app=None)
        for job_id, tests in ((one, [{"app": "alpha"}, {"app": "alpha"}]), (two, [{"app": "alpha"}, {"app": "beta"}]),
                              (none, [{"app": "alpha"}, {"app": None}])):
            ops._name_run_application(self.p.store.get_job(job_id), tests)
        apps = {j: self.p.store.get_job(j)["app"] for j in (one, two, none)}
        self.assertEqual(apps, {one: "alpha", two: None, none: None})

    def test_an_application_keeps_the_one_it_was_started_with(self):
        ops = self.p
        j = self.job("suite", app="beta")
        ops._name_run_application(self.p.store.get_job(j), [{"app": "alpha"}])
        self.assertEqual(self.p.store.get_job(j)["app"], "beta")

    def test_the_list_can_include_runs_with_no_application(self):
        a, b, c = self.job("suite", app="alpha"), self.job("suite", app=None), self.job("suite", app="beta")
        store = self.p.store
        ids = lambda **kw: {j["id"] for j in store.list_jobs(kind="suite", **kw)}
        self.assertEqual(ids(app="alpha"), {a})
        self.assertEqual(ids(app="alpha", unassigned=True), {a, b})
        self.assertEqual(ids(unassigned=True), {a, b, c}, "no application chosen: everything, as before")

    def test_the_suite_run_list_asks_for_them(self):
        text = (UI / "views" / "frameworks.js").read_text(encoding="utf-8")
        self.assertIn("kind=suite&unassigned=1", text)


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.platform = helpers.choose_framework(Platform(cls.paths, start_threads=False))
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, cls.paths.ui, port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Requested-With": "test"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_the_session_carries_the_table_and_the_filters_take_any_kind(self):
        status, session = self.get("/api/session")
        self.assertEqual(session["job_kinds"], job_kinds.table())
        s = self.platform.store
        j = s.create_job("some_new_kind", app="demo", title="t", command=["x"])
        s.update_job(j, status="DONE", ended_at=time.time())
        status, act = self.get("/api/activity?kind=some_new_kind")
        self.assertEqual((status, [x["id"] for x in act["jobs"]]), (200, [j]))
        self.assertEqual(self.get("/api/activity?kind=a/b")[0], 400)

    def test_jobs_list_includes_runs_with_no_application_when_asked(self):
        s = self.platform.store
        mine = s.create_job("suite", app="alpha", title="t", command=["x"])
        open_ = s.create_job("suite", app=None, title="t", command=["x"])
        ids = lambda q: {x["id"] for x in self.get(f"/api/jobs?kind=suite&{q}")[1]}
        self.assertEqual(ids("app=alpha"), {mine})
        self.assertEqual(ids("app=alpha&unassigned=1"), {mine, open_})
        self.assertEqual(ids("app=alpha&unassigned=1&before=" + str(time.time() + 10)), {mine, open_})


def table_keys():
    return set(job_kinds.table()["kinds"])


if __name__ == "__main__":
    unittest.main()
