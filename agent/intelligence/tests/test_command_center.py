"""
Command Center (4.1.2 cross-app alerts, 4.1.3 recent activity) and
Application Discovery (4.3.5 crawl health findings, 4.3.6 crawl
configuration) on a hand-made ledger and crawl; the health check script
runs for real against a local web server.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -v
"""

import http.server
import json
from pathlib import Path
import threading
import time
import unittest

import helpers
from qeip.api import Platform
from qeip.config import read_json, write_json


def crawl(paths):
    """A site-mode crawl of demo: two pages of one type, one of another, a flow page, a 404, a frozen page."""
    root = paths.crawl_out / "demo"
    base = "https://demo.example.com"
    helpers.write(root / "site.json", [
        {"url": f"{base}/", "folder": "home", "status": "crawled", "page_type": "Home", "states": 2},
        {"url": f"{base}/p/1", "folder": "p1", "status": "crawled", "page_type": "Product", "states": 1},
        {"url": f"{base}/p/2", "folder": "p2", "status": "crawled", "page_type": "Product", "states": 1},
        {"url": f"{base}/p/2", "folder": "p2-popups", "status": "crawled", "page_type": "Product", "states": 1},
        {"url": f"{base}/checkout", "folder": "checkout-flow", "status": "crawled", "page_type": "Checkout",
         "flow": True, "states": 1},
        {"url": f"{base}/gone page", "folder": "gone", "status": "failed",
         "reason": f"RestoreError: HTTP 404 for {base}/gone page"},
        {"url": f"{base}/busy", "folder": "busy", "status": "failed", "reason": "PageFrozen: the page does not respond"},
        {"url": f"{base}/x", "folder": "x", "status": "failed", "reason": "RestoreError: could not run click"},
        {"url": f"{base}/skip", "status": "skipped", "reason": "excluded"}])
    helpers.write(root / "run_summary.json", {"pages": 4, "states": 5})
    for folder, links in (("home", [f"{base}/p/1", f"{base}/gone page"]), ("p1", [f"{base}/gone page"]), ("p2", [])):
        helpers.write(root / folder / "crawl_report.json", {"page": folder, "links": links, "states": 1})
    return root


class CommandCenterTests(unittest.TestCase):
    def setUp(self):
        self._repo = helpers.temp_repo()
        self.paths = self._repo.__enter__()
        from qeip import private_files
        private_files.secure(self.paths)      # as an installed platform's files already are: start-up tightens
        self.p = Platform(self.paths, start_threads=False)      # nothing, so its warning is no alert here

    def tearDown(self):
        self.p.close()
        self._repo.__exit__(None, None, None)

    def job(self, kind, status, app="demo", ago=3600):
        s = self.p.store
        j = s.create_job(kind, app=app, title=f"{kind} {app}", command=["x"])
        now = time.time() - ago
        s.update_job(j, status=status, created_at=now - 40, started_at=now - 30, ended_at=now)
        s.add_rows("events", [{"ts": now, "kind": "job_finished", "message": f"{kind} {status}", "app": app,
                               "severity": "info" if status == "DONE" else "warn", "ref": {"job": j}}])
        s.audit("job_started", j, after={"kind": kind}, actor="tester")
        return j

    def run_with(self, kind, status, tests, ago):
        """A finished job of a kind whose summary lists its tests' results (one shape for run, suite, scenario)."""
        j = self.job(kind, status, ago=ago)
        self.p.store.update_job(j, summary={"tests": [{"test": t, "run": r} for t, r in tests]})
        return j

    def test_alert_resolved_by_a_later_passing_run(self):
        """ALR-C: a failed run's alert is hidden once every failed test passed later; the badge follows."""
        cc = self.p.command_center
        for kind in ("run", "suite", "scenario"):
            self.run_with(kind, "FAILED", [(f"{kind}:a", "FAIL"), (f"{kind}:b", "PASS")], ago=7200)
        self.run_with("run", "FAILED", [], ago=7000)            # failed outside the tests: nothing to compare
        before = cc.alerts()["counts"]["warn"]
        self.assertEqual(before, 4)
        self.run_with("run", "DONE", [("run:a", "PASS")], ago=3600)
        self.run_with("suite", "DONE", [("suite:a", "FAIL")], ago=3600)       # still failing: stays open
        self.run_with("scenario", "DONE", [("scenario:a", "PASS")], ago=3600)
        a = cc.alerts()
        self.assertEqual(a["counts"]["warn"], 2)
        self.assertEqual(a["counts"]["acknowledged"], 2)
        shown = cc.alerts(acknowledged=True)["items"]
        self.assertEqual(sorted(i["resolved"] for i in shown if i["kind"].endswith("_finished")
                                and i["job_status"] == "FAILED"), [False, False, True, True])
        self.assertIsNone(next(i for i in shown if i["resolved"])["ack"], "no second store: nothing written")
        self.assertFalse(cc.ack_file.exists())

    def test_an_alert_is_resolved_only_by_its_own_applications_and_projects_pass(self):
        """ALR-C: a test of the same name passing in another application, or in another project's run, leaves the
        failed run's alert open; its own application's pass in its own project resolves it."""
        cc = self.p.command_center
        self.run_with("run", "FAILED", [("login", "FAIL")], ago=7200)
        elsewhere = self.job("run", "DONE", app="other", ago=3600)
        self.p.store.update_job(elsewhere, summary={"tests": [{"test": "login", "run": "PASS"}]})
        other_project = self.run_with("run", "DONE", [("login", "PASS")], ago=3500)
        self.p.store.update_job(other_project, project="someone-else")
        self.assertEqual(cc.alerts()["counts"]["acknowledged"], 0, "another application's or project's pass")
        self.run_with("run", "DONE", [("login", "PASS")], ago=1800)
        self.assertEqual(cc.alerts()["counts"]["acknowledged"], 1, "its own pass resolves it")

    # ---------------- 4.1.2 / 4.1.3 ----------------

    def test_alerts_and_activity(self):
        failed = self.job("run", "FAILED")
        self.job("build", "DONE")
        self.job("crawl", "FAILED", app="other", ago=3 * 86400)
        self.job("run", "FAILED", app="other", ago=30 * 86400)      # older than the period
        cc = self.p.command_center

        a = cc.alerts()
        self.assertEqual(a["counts"]["warn"], 2, "the two failed jobs of the last 7 days; a finished build is no alert")
        self.assertEqual({(i["app"], i["category"]) for i in a["items"]}, {("demo", "run"), ("other", "crawl")})
        self.assertEqual([r["app"] for r in a["apps"]], ["demo", "other"])
        run_alert = next(i for i in a["items"] if i["app"] == "demo")
        self.assertIn(failed, run_alert["link"])
        self.assertEqual(len(cc.alerts(days=60)["items"]), 3)
        only = cc.alerts(severity="error")          # ALR-D: "Errors only" shows and counts the failed run
        self.assertEqual([(i["app"], i["kind"], i["severity"]) for i in only["items"]], [("demo", "run_finished", "warn")])
        self.assertEqual((only["counts"]["errors_shown"], only["counts"]["error"], only["counts"]["warn"]), (1, 0, 2),
                         "the tile counts it; the error and warning counts, severity and badge are unchanged")
        self.assertEqual(cc.alerts()["counts"]["errors_shown"], 0)
        self.assertEqual(cc.badge(), 0, "the menu badge is not raised by a failed run")

        cc.ack([run_alert["id"]])
        a = cc.alerts()
        self.assertEqual((a["counts"]["warn"], a["counts"]["acknowledged"]), (1, 1))
        self.assertEqual([i["app"] for i in a["items"]], ["other"], "acknowledged alerts are hidden")
        self.assertTrue(next(i for i in cc.alerts(acknowledged=True)["items"] if i["app"] == "demo")["ack"])
        cc.ack([run_alert["id"]], undo=True)
        self.assertEqual(cc.alerts()["counts"]["warn"], 2)
        self.assertEqual(self.p.store.rows("audit", {"action": "alerts_acknowledged"})[0]["after"]["ids"], [run_alert["id"]])

        act = cc.activity(days=7)
        self.assertEqual(act["total"], 3)
        kinds = {k["kind"]: k for k in act["kinds"]}
        self.assertEqual((kinds["run"]["FAILED"], kinds["build"]["DONE"], kinds["build"]["avg_seconds"]), (1, 1, 30.0))
        self.assertEqual(act["jobs"][0]["actor"], "tester")
        self.assertNotIn("command", act["jobs"][0])
        self.assertEqual([j["app"] for j in cc.activity(days=7, app="other")["jobs"]], ["other"])
        self.assertEqual(len(cc.activity(days=0)["jobs"]), 4, "0 days: all time")
        self.assertEqual(len(cc.activity(days=7, status="FAILED")["jobs"]), 2)

    # ---------------- 4.3.5 ----------------

    def test_crawl_health_from_crawl_and_check(self):
        crawl(self.paths)
        ch = self.p.crawl_health
        self.assertEqual([c["page"] for c in ch.candidates("demo")], ["home", "p1", "p2"],
                         "one page of each type first; flow pages and a second folder at the same URL left out")
        index = ch.crawl_index("demo", wait=True)
        self.assertEqual(index["referrers"], {"https://demo.example.com/gone page": ["home", "p1"]})

        f = ch.findings("demo")
        by = {x["kind"]: x for x in f["findings"]}
        self.assertEqual(by["broken_link"]["url"], "https://demo.example.com/gone page", "an address with a space kept whole")
        self.assertEqual((by["broken_link"]["severity"], by["broken_link"]["linked_from"]), ("error", ["home", "p1"]))
        self.assertEqual((by["frozen_page"]["severity"], by["not_reached"]["severity"]), ("warn", "info"))
        self.assertEqual(f["findings"][0]["kind"], "broken_link", "errors first")

        # a check: plan written, results as health_check.py writes them, the job's end
        tail, folder, plan = ch.prepare("demo", limit=2)
        self.assertEqual([u["page"] for u in plan["urls"]], ["home", "p1"])
        self.assertEqual(plan["allowed_domains"], ["demo.example.com"])
        base = "https://demo.example.com"
        page = lambda url, name, **kw: {"url": url, "page": name, "page_type": "Product", "status": 200,
                                        "timing": {"load_ms": 900}, "console": [], "page_errors": [],
                                        "http_errors": [], "failed_requests": [], **kw}
        write_json(folder / "results.json", {"app": "demo", "planned": 2, "started_at": time.time(), "ended_at": time.time(),
            "slow_load_s": 5, "allowed_domains": ["demo.example.com"], "pages": [
            page(f"{base}/", "home", console=[{"text": "TypeError: x is undefined at 12", "source": f"{base}/app.js", "line": 3}],
                 http_errors=[{"url": f"{base}/img/1.png?v=2", "status": 404, "type": "image", "own": True}],
                 timing={"load_ms": 7200, "ttfb_ms": 300}),
            page(f"{base}/p/1", "p1", console=[{"text": "TypeError: x is undefined at 99", "source": f"{base}/app.js", "line": 3},
                                               {"text": "tracker failed", "source": "https://ads.example.net/t.js"}],
                 failed_requests=[{"url": "https://ads.example.net/t.js", "type": "script", "error": "net::ERR_X", "own": False}])]})
        job = self.p.store.create_job("health", app="demo", title="h", command=["x"],
                                      params={"app": "demo", "folder": self.paths.rel(folder)})
        self.p.store.update_job(job, status="DONE", ended_at=time.time())
        summary = ch.finish_job(self.p.store.get_job(job))
        self.assertEqual((summary["pages"], summary["errors"], summary["warnings"]), (2, 2, 2))

        f = ch.findings("demo")
        checked = [x for x in f["findings"] if x["source"] == "check"]
        console = [x for x in checked if x["kind"] == "console_error"]
        own = next(x for x in console if not x["third_party"])
        self.assertEqual((own["severity"], own["count"]), ("error", 2), "one message on two pages, numbers ignored")
        self.assertEqual(next(x for x in console if x["third_party"])["severity"], "warn")
        self.assertEqual(next(x for x in checked if x["kind"] == "http_error")["severity"], "error")
        self.assertEqual(next(x for x in checked if x["kind"] == "failed_request")["severity"], "info")
        self.assertEqual(next(x for x in checked if x["kind"] == "slow_page")["load_s"], 7.2)
        self.assertEqual(f["check"]["job"], job)
        self.assertEqual(self.p.store.rows("events", {"kind": "crawl_health"})[0]["severity"], "error")

        alerts = self.p.command_center.alerts()["items"]
        self.assertTrue(any(i["kind"] == "health_crawl" and "1 broken link" in i["title"] for i in alerts))
        self.assertTrue(any(i["kind"] == "crawl_health" for i in alerts), "the check's event")

    def test_redirects_off_the_site_sitemap_entries_and_throttling(self):
        root = crawl(self.paths)
        base = "https://demo.example.com"
        site = read_json(root / "site.json")
        site += [{"url": f"{base}/old", "folder": "old", "status": "failed", "reason": f"RestoreError: HTTP 404 for {base}/old"},
                 {"url": f"{base}/gifts", "folder": "gifts", "status": "failed",
                  "reason": "RestoreError: the page went to https://www.demo.com/, outside allowed_domains: not crawled"},
                 {"url": f"{base}/busy2", "folder": "busy2", "status": "failed", "reason": f"RestoreError: HTTP 429 for {base}/busy2"}]
        write_json(root / "site.json", site)
        write_json(root / "sitemap_urls.json", [f"{base}/old", f"{base}/gone page"])
        f = self.p.crawl_health
        f.crawl_index("demo", wait=True)
        by = {x["title"]: x for x in f.findings("demo")["findings"]}
        old = by[f"HTTP 404: {base}/old"]
        self.assertEqual((old["kind"], old["severity"]), ("sitemap_broken", "warn"), "linked from no page, in the sitemap")
        gone = by[f"HTTP 404: {base}/gone page"]
        self.assertEqual((gone["kind"], gone["in_sitemap"]), ("broken_link", True), "linked from pages: a broken link")
        off = next(x for x in by.values() if x["kind"] == "redirect_off_site")
        self.assertEqual((off["severity"], off["target"]), ("warn", "https://www.demo.com/"))
        self.assertEqual(next(x for x in by.values() if x["kind"] == "rate_limited")["severity"], "info")

        results = {"app": "demo", "allowed_domains": ["demo.example.com"], "pages": [
            {"url": f"{base}/", "page": "home", "status": 200, "timing": {}, "console": [], "page_errors": [],
             "failed_requests": [], "http_errors": [{"url": f"{base}/api/recs?x=1", "status": 429, "type": "xhr", "own": True}]}]}
        kinds = {(x["kind"], x["severity"]) for x in f._check_findings(results)}
        self.assertEqual(kinds, {("rate_limited", "info")}, "the site throttling is no application error")

    def test_new198_a_page_report_written_again_changes_the_crawl_index(self):
        """The index is kept (in memory and on disk) per change of the files it is made from: a page's report written
        again inside its folder (site.json and the crawl folder unchanged) is read again."""
        import os
        root = crawl(self.paths)
        ch = self.p.crawl_health
        self.assertEqual(ch.crawl_index("demo", wait=True)["referrers"],
                         {"https://demo.example.com/gone page": ["home", "p1"]})
        site, folder = os.stat(root / "site.json"), os.stat(root)
        helpers.write(root / "p1" / "report.tmp", {"page": "p1", "links": [], "states": 1})
        os.replace(root / "p1" / "report.tmp", root / "p1" / "crawl_report.json")
        os.utime(root / "site.json", ns=(site.st_atime_ns, site.st_mtime_ns))
        os.utime(root, ns=(folder.st_atime_ns, folder.st_mtime_ns))
        self.assertEqual(ch.crawl_index("demo", wait=True)["referrers"], {"https://demo.example.com/gone page": ["home"]})

    def test_crawl_running_new_gone_and_known(self):
        root = crawl(self.paths)
        ch = self.p.crawl_health
        first = self.job("crawl", "DONE", ago=7200)
        ch.crawl_index("demo", wait=True)
        ch.finish_crawl(self.p.store.get_job(first))
        self.assertTrue(all(not x.get("new") for x in ch.findings("demo")["findings"]), "the same crawl: nothing new")

        # The next crawl, running: one page fixed, one newly broken.
        running = self.p.store.create_job("crawl", app="demo", title="crawl demo", command=["x"])
        self.p.store.update_job(running, status="RUNNING", started_at=time.time())
        site = [e for e in read_json(root / "site.json") if e.get("folder") != "busy"]
        site.append({"url": "https://demo.example.com/new", "folder": "new", "status": "failed",
                     "reason": "RestoreError: HTTP 500 for https://demo.example.com/new"})
        write_json(root / "site.json", site)
        ch.crawl_index("demo", wait=True)
        f = ch.findings("demo")
        self.assertEqual(f["crawl"]["running"], running)
        self.assertEqual([x["kind"] for x in f["findings"] if x.get("new")], ["server_error"])
        self.assertEqual([g["kind"] for g in f["gone"]], ["frozen_page"])
        self.assertEqual(ch.plan("demo")["crawl_running"], running)

        broken = next(x for x in f["findings"] if x["kind"] == "broken_link")
        ch.set_known("demo", broken["id"], True, broken["title"], actor="tester")
        f = ch.findings("demo")
        self.assertTrue(next(x for x in f["findings"] if x["id"] == broken["id"])["known"])
        self.assertEqual((f["known"], [c for c in f["counts"] if c["kind"] == "broken_link"]), (1, []),
                         "a known finding is left out of the counts")
        self.assertFalse(any("broken link" in i["title"] for i in self.p.command_center.alerts()["items"]
                             if i["kind"] == "health_crawl"), "nor alerted")
        with self.assertRaises(ValueError):
            ch.set_known("demo", "../x", True)
        ch.set_known("demo", broken["id"], False)
        self.assertEqual(ch.findings("demo")["known"], 0)

    def test_a_check_made_before_the_last_crawl_ended(self):
        crawl(self.paths)
        ch = self.p.crawl_health
        _, folder, _ = ch.prepare("demo", limit=1)
        write_json(folder / "results.json", {"app": "demo", "started_at": time.time() - 7200, "pages": [
            {"url": "https://demo.example.com/", "page": "home", "status": 200, "timing": {}, "console": [],
             "page_errors": [], "http_errors": [], "failed_requests": []}]})
        self.assertFalse(ch.findings("demo")["check"]["older_than_crawl"])
        self.job("crawl", "DONE", ago=60)
        self.assertTrue(ch.findings("demo")["check"]["older_than_crawl"])

    def test_health_check_script_on_a_local_site(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        pages = {
            "/": b"<html><head><title>Home</title></head><body><img src='/missing.png'>"
                 b"<script>console.error('boom 1'); undefinedCall();</script></body></html>",
            "/ok": b"<html><head><title>Ok</title></head><body>fine<script src='/blocked.js'></script></body></html>",
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = pages.get(self.path)
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body or b"not here")

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            folder = self.paths.data / "hc"
            folder.mkdir(parents=True)
            write_json(folder / "plan.json", {
                "app": "demo", "urls": [{"url": f"{base}/", "page": "home"}, {"url": f"{base}/ok", "page": "ok"},
                                        {"url": f"{base}/nothing", "page": "gone"}],
                "timeout_s": 20, "settle_s": 0.3, "slow_load_s": 5, "pages_per_minute": 600,
                "block_request_patterns": ["blocked\\.js"], "block_resource_types": [], "allowed_domains": ["127.0.0.1"]})
            from qeip import health_check
            self.assertEqual(health_check.main([str(folder / "plan.json"), str(folder / "results.json")]), 0)
        finally:
            server.shutdown()
            server.server_close()
        r = read_json(folder / "results.json")
        home, ok, gone = r["pages"]
        self.assertEqual(home["status"], 200)
        self.assertTrue(any("boom 1" in c["text"] for c in home["console"]))
        self.assertFalse(any(c["text"].startswith("Failed to load resource") for c in home["console"] + ok["console"]),
                         "Chrome's line for a failed resource is the request's finding, not a console error")
        self.assertTrue(any("undefinedCall" in e["text"] for e in home["page_errors"]))
        self.assertEqual([(h["status"], h["own"]) for h in home["http_errors"]], [(404, True)])
        self.assertIsNotNone(home["timing"]["load_ms"])
        self.assertEqual(ok["failed_requests"], [], "a request the config blocks is not reported")
        self.assertEqual(gone["status"], 404)
        found = {x["kind"] for x in self.p.crawl_health._check_findings(r)}
        self.assertEqual(found, {"console_error", "http_error", "broken_link"})

    def test_steps_that_create_data(self):
        from qeip.crawl_health import creates_data
        fill = lambda target, value="x", **kw: {"type": "fill", "target": target, "value": value, **kw}
        self.assertTrue(creates_data([fill({"css": "#q"}, "me+crawl1@shop.test")]), "an email typed")
        self.assertTrue(creates_data([fill({"css": "input[name=password]"})]))
        self.assertTrue(creates_data([fill({"label": "Card number"}, "4111111111111111")]))
        self.assertTrue(creates_data([fill({"css": "#x"}, field="password")]))
        self.assertFalse(creates_data([fill({"role": "searchbox"}, "boots"),
                                       {"type": "click", "target": {"text": "Add to bag"}}]), "a search, a click")
        self.assertFalse(creates_data(None))

    def test_plan_per_page_type_and_pages_creating_data(self):
        crawl(self.paths)
        ch = self.p.crawl_health
        rows = [{"url": f"https://demo.example.com/{t}/{n}", "page": f"{t}{n}", "page_type": t} for t in "AB" for n in range(4)]
        rows += [{"url": "https://demo.example.com/signup", "page": "signup", "page_type": "C",
                  "reach": {"journey_page": "join_account"}, "creates_data": True},
                 {"url": "https://demo.example.com/bag", "page": "bag", "page_type": "C",
                  "reach": {"journey_page": "buy_bag"}, "creates_data": False}]
        ch.candidates = lambda app, reached=False: [r for r in rows if reached or not r.get("reach")]
        plan = ch.plan("demo", limit=100, per_type=2)
        self.assertEqual([u["page"] for u in plan["urls"]], ["A0", "A1", "B0", "B1"], "at most 2 of each type")
        self.assertEqual((plan["workers"], plan["setup"], plan["per_type"]), (3, True, 2))
        self.assertTrue(plan["config"].endswith("demo.json"), "the crawl config: the setup needs it")
        plan = ch.plan("demo", limit=100, reached=True)
        self.assertNotIn("signup", [u["page"] for u in plan["urls"]], "its steps create data: left out")
        self.assertIn("bag", [u["page"] for u in plan["urls"]])
        self.assertEqual(plan["left_out_creating_data"], [{"page": "signup", "url": "https://demo.example.com/signup"}])
        plan = ch.plan("demo", limit=100, reached=True, with_data=True)
        self.assertIn("signup", [u["page"] for u in plan["urls"]])
        self.assertEqual(plan["left_out_creating_data"], [])
        self.assertEqual(len(ch.plan("demo", limit=3)["urls"]), 3, "the limit still applies")

    def test_journey_steps_come_from_the_crawl_config(self):
        import shutil
        real = __import__("pathlib").Path(__file__).resolve().parents[2] / "src"
        shutil.copytree(real, self.paths.src, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        raw = self.p.apps.raw_config("demo")
        raw.pop("identities", None)
        raw["journeys"] = [{"name": "join", "steps": [
            {"type": "fill", "target": {"css": "#email"}, "value": "me@demo.example.com"}, {"crawl": "account"}]},
                           {"name": "browse", "steps": [{"type": "click", "target": {"css": "#boots"}}, {"crawl": "list"}]}]
        write_json(self.p.apps.config_path("demo"), raw)
        steps = self.p.crawl_health._journey_steps("demo")
        self.assertEqual(set(steps), {"join_account", "browse_list"})
        from qeip.crawl_health import creates_data
        self.assertEqual((creates_data(steps["join_account"]), creates_data(steps["browse_list"])), (True, False))

    def test_health_check_opens_pages_as_the_crawl_does_with_browsers_in_parallel(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            # Every page: its title says the ship-to country (a cookie) and whether the cookie banner shows.
            def do_GET(self):
                hits.append(self.path)
                if self.path.startswith("/clicked"):
                    self.send_response(204)
                    self.end_headers()
                    return
                if self.path not in ("/", "/a", "/b", "/c", "/d", "/e"):
                    self.send_response(404)
                    self.end_headers()
                    return
                cookies = self.headers.get("Cookie") or ""
                country = "US" if "country=US" in cookies else "IN"
                banner = "cookies_ok=1" not in cookies
                body = f"""<html><head><title>{country} {'banner' if banner else 'clean'}</title></head><body>
                  <main style="height:900px"><a id="to-e" href="/e">E</a></main>
                  <footer style="position:fixed;bottom:0;left:0;right:0;height:60px">
                    <button id="ship-us" onclick="fetch('/clicked?ship-us'); document.cookie='country=US; path=/'">Ship to US</button></footer>
                  {'''<div class="cookie-bar" role="dialog" aria-label="Cookies" style="position:fixed;bottom:0;left:0;right:0;height:90px;background:#333;color:#fff">
                     <p>We use cookies.</p><button onclick="document.cookie='cookies_ok=1; path=/'; this.parentNode.remove()">Accept all</button></div>''' if banner else ''}
                  </body></html>""".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        real_src = __import__("pathlib").Path(__file__).resolve().parents[2] / "src"
        base = f"http://127.0.0.1:{server.server_address[1]}"
        cfg = self.paths.data / "hc-site.json"
        write_json(cfg, {"app": "hcdemo", "start_url": f"{base}/", "allowed_domains": ["127.0.0.1"],
                         "pre_actions_once": True, "pre_actions": [{"type": "click", "target": {"css": "#ship-us"}}],
                         "limits": {"stable_wait_ms": 0, "pre_action_wait_ms": 8000}, "use_defaults": False})
        urls = [{"url": f"{base}/{x}", "page": x} for x in "abcd"] + [
            {"url": f"{base}/e", "page": "e-flow", "reach": {"page_config": {
                "name": "e-flow", "url": f"{base}/", "reach": [{"type": "click", "target": {"css": "#to-e"}}]}}}]
        plan = {"app": "hcdemo", "urls": urls, "timeout_s": 90, "settle_s": 0.2, "slow_load_s": 5, "pages_per_minute": 600,
                "block_request_patterns": [], "block_resource_types": [], "allowed_domains": ["127.0.0.1"],
                "config": str(cfg), "src_dir": str(real_src), "workers": 3, "setup": True}
        from qeip import health_check
        try:
            folder = self.paths.data / "hc2"
            folder.mkdir(parents=True)
            write_json(folder / "plan.json", plan)
            self.assertEqual(health_check.main([str(folder / "plan.json"), str(folder / "results.json")]), 0)
            r = read_json(folder / "results.json")
            ship_us = hits.count("/clicked?ship-us")

            # Without the setup (a start page that is not there): noted, the pages from an empty browser.
            bad = self.paths.data / "hc3"
            bad.mkdir(parents=True)
            write_json(self.paths.data / "hc-bad.json", {**read_json(cfg), "start_url": f"{base}/missing"})
            write_json(bad / "plan.json", {**plan, "config": str(self.paths.data / "hc-bad.json"), "urls": urls[:2], "workers": 1})
            self.assertEqual(health_check.main([str(bad / "plan.json"), str(bad / "results.json")]), 0)
            r2 = read_json(bad / "results.json")
        finally:
            server.shutdown()
            server.server_close()

        self.assertIn("seconds", r["setup"], r["setup"])
        self.assertEqual([x["page"] for x in r["pages"]], ["a", "b", "c", "d", "e-flow"], "the plan's order, 3 browsers")
        self.assertEqual(r["workers"], 3)
        for x in r["pages"][:4]:
            self.assertEqual(x["title"], "US clean", f"{x['page']}: as the crawl opens it (country chosen, banner closed)")
        flow = r["pages"][4]
        self.assertTrue(flow["reached"] and not flow.get("error"), flow.get("error"))
        self.assertEqual(flow["title"].split()[0], "US", "a reached page starts from the setup session")
        self.assertEqual(ship_us, 1, "the pre_actions ran once: at the setup")
        self.assertIn("error", r2["setup"])
        self.assertEqual([x["title"] for x in r2["pages"]], ["IN banner", "IN banner"], "an empty browser")

    def test_the_pace_bounds_all_browsers_together(self):
        try:
            import playwright  # noqa: F401
        except ImportError:
            self.skipTest("Playwright is not installed")
        from qeip import health_check
        started, real = [], health_check.check_page

        def fake(context, item, plan, blocked_re, blocked_types):
            started.append(time.monotonic())
            time.sleep(0.05 if item["page"] != "p0" else 0.6)        # the first page is the slowest: done last
            return {"url": item["url"], "page": item["page"], "status": 200, "console": [], "page_errors": [],
                    "http_errors": [], "failed_requests": [], "timing": {}}
        health_check.check_page = fake
        try:
            folder = self.paths.data / "hc4"
            folder.mkdir(parents=True)
            write_json(folder / "plan.json", {"app": "demo", "urls": [{"url": f"http://x/{n}", "page": f"p{n}"} for n in range(5)],
                                              "timeout_s": 5, "settle_s": 0, "slow_load_s": 5, "pages_per_minute": 120,
                                              "workers": 3, "allowed_domains": ["x"]})
            self.assertEqual(health_check.main([str(folder / "plan.json"), str(folder / "results.json")]), 0)
        finally:
            health_check.check_page = real
        r = read_json(folder / "results.json")
        self.assertEqual([x["page"] for x in r["pages"]], ["p0", "p1", "p2", "p3", "p4"], "the plan's order, not the end order")
        gaps = [b - a for a, b in zip(sorted(started), sorted(started)[1:])]
        self.assertTrue(all(g >= 0.45 for g in gaps), f"120 a minute: 0.5 s apart over all 3 browsers, {gaps}")
        self.assertNotIn("setup", r, "no setup asked")

    # ---------------- 4.3.6 ----------------

    def _real_src(self):
        """The pipeline's own src in the test repo (the crawler's defaults, its load_config)."""
        import shutil
        real = __import__("pathlib").Path(__file__).resolve().parents[2] / "src"
        shutil.copytree(real, self.paths.src, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        return real

    def test_crawl_config_view(self):
        self._real_src()
        raw = self.p.apps.raw_config("demo")
        raw["//workers"] = "two browsers"
        raw["frame_exclude_patterns"] = ["y"]
        raw["journeys"] = [{"name": "buy", "steps": [{"type": "click", "target": {"css": "#buy"}}, {"crawl": True}]}]
        raw["pre_actions"] = [{"type": "fill", "target": {"css": "#pw"}, "field": "password", "value": "s3cret"}]
        raw["api_token"] = "abc"
        write_json(self.p.apps.config_path("demo"), raw)
        self.p.apps.save_environments("demo", [{"name": "default", "start_url": "https://demo.example.com/"},
                                               {"name": "qa", "start_url": "https://qa.example.com/"}])
        before, after = self.p.apps.save_config("demo", {"limits.max_depth": 3})
        self.p.store.audit("config_saved", "crawl_config:demo", before=before, after=after)

        v = self.p.crawl_config.view("demo", "qa")
        rows = {r["key"]: r for r in v["settings"]}
        self.assertEqual((rows["start_url"]["value"], rows["start_url"]["source"]), ("https://qa.example.com/", "environment"))
        self.assertEqual((rows["workers"]["source"], rows["workers"]["note"]), ("config", "two browsers"))
        self.assertEqual((rows["frame_exclude_patterns"]["value"], rows["frame_exclude_patterns"]["source"]),
                         (["x", "y"], "config + defaults.json"))
        self.assertEqual((rows["limits.max_states_per_page"]["value"], rows["limits.max_states_per_page"]["source"]),
                         (25, "crawler default"))
        self.assertEqual(rows["inputs"]["value"]["password"], "••••••")
        self.assertEqual(rows["inputs"]["value"]["search"], "boots")
        ident = {i["name"]: i for i in v["identities"]}
        self.assertEqual(ident["buyer"]["secrets"], ["${secret:buyer.email}"])
        self.assertEqual((v["journeys"][0]["checkpoints"], len(v["journeys"][0]["steps"])), (1, 2))
        self.assertNotIn("s3cret", json.dumps(v), "a literal secret in an action is masked")
        self.assertEqual(next(o for o in v["other"] if o["key"] == "api_token")["value"], "••••••")
        self.assertEqual(v["history"][0]["changes"], [{"key": "limits.max_depth", "before": 2, "after": 3}])
        self.assertFalse(v["file"]["changed_since_crawl"], "no crawl yet")
        crawl(self.paths)
        self.assertEqual(self.p.crawl_config.view("demo")["file"]["crawl_source"], "agent/output/crawl/demo")

    def test_crawl_config_view_gets_what_shipped_later_from_the_shipped_defaults(self):
        """NEW-225: the view merges with the crawler's own with_defaults: an installation's copy of defaults.json that
        lacks a setting shipped later shows it, a value of the copy itself wins, and the crawler gets the same."""
        import tempfile
        self._real_src()
        shipped = self.paths.agent / "crawl_configs" / "defaults.json"
        write_json(shipped, {"frame_exclude_patterns": ["x"], "screenshot_quality": 80, "value_variants_share": 0.25,
                             "page_type_defaults": {"forms_apart": {"fields_below": 0.25, "submits_below": 0.5}}})
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            import shutil
            for f in self.paths.shared_configs.glob("*.json"):
                shutil.copy2(f, copy / f.name)
            write_json(copy / "defaults.json", {"frame_exclude_patterns": ["x"], "screenshot_quality": 50})
            self.paths.shared_configs = copy
            raw = self.p.apps.raw_config("demo")
            write_json(self.p.apps.config_path("demo"), {**raw, "frame_exclude_patterns": ["y"]})
            v = self.p.crawl_config.view("demo")
            rows = {r["key"]: r for r in v["settings"]}
            self.assertEqual((rows["value_variants_share"]["value"], rows["value_variants_share"]["source"]),
                             (0.25, "defaults.json"), "shipped after the copy was made")
            self.assertEqual((rows["screenshot_quality"]["value"], rows["screenshot_quality"]["source"]),
                             (50, "defaults.json"), "the installation's own value wins")
            self.assertEqual(rows["frame_exclude_patterns"]["value"], ["x", "y"], "lists joined, as the crawler does")
            self.assertEqual({o["key"] for o in v["other"]} & {"page_type_defaults.forms_apart.fields_below",
                                                                "page_type_defaults"} != set(), True,
                             "a shipped setting no field names is listed too")
            write_json(self.p.apps.config_path("demo"), {**raw, "use_defaults": False})
            self.assertFalse(self.p.crawl_config.view("demo")["defaults_used"])

    def test_crawl_config_view_follows_a_change_of_the_shipped_defaults_without_a_restart(self):
        """NEW-231: the view's cache is keyed by every file the merge reads: the shipped defaults changing changes it."""
        import os
        import tempfile
        self._real_src()
        shipped = self.paths.agent / "crawl_configs" / "defaults.json"
        write_json(shipped, {"value_variants_share": 0.25})
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            import shutil
            for f in self.paths.shared_configs.glob("*.json"):
                shutil.copy2(f, copy / f.name)
            write_json(copy / "defaults.json", {"screenshot_quality": 50})
            self.paths.shared_configs = copy
            row = lambda: next(r for r in self.p.crawl_config.view("demo")["settings"] if r["key"] == "value_variants_share")
            self.assertEqual(row()["value"], 0.25)
            write_json(shipped, {"value_variants_share": 0.4})
            stat = shipped.stat()
            os.utime(shipped, (stat.st_atime, stat.st_mtime + 5))
            self.assertEqual(row()["value"], 0.4, "no restart: the shipped file is part of the cache key")

    def test_forms_apart_is_a_setting_with_the_shipped_values(self):
        """NEW-227: site.page_types.forms_apart is on the screen, its default the shipped one."""
        from qeip.apps import CONFIG_FIELDS
        field = next(f for f in CONFIG_FIELDS if f["key"] == "site.page_types.forms_apart")
        shipped = json.loads((Path(__file__).resolve().parents[2] / "crawl_configs" / "defaults.json")
                             .read_text(encoding="utf-8"))
        self.assertEqual((field["group"], field["default"]), ("Page types", shipped["page_type_defaults"]["forms_apart"]))
        clean, errors = __import__("qeip.schema", fromlist=["x"]).validate_changes(
            CONFIG_FIELDS, {"site.page_types.forms_apart": False})
        self.assertEqual((clean, errors), ({"site.page_types.forms_apart": False}, {}), "false turns it off")

    def test_crawl_config_view_shows_every_setting_and_where_it_comes_from(self):
        self._real_src()
        write_json(self.paths.crawl_configs / "defaults.json", {
            "frame_exclude_patterns": ["x"], "screenshot_quality": 50, "limits": {"quiet_ms": 1},
            "extra_flag": True, "//extra_flag": "a shared one"})
        raw = self.p.apps.raw_config("demo")
        raw["site"] = {"max_pages": 50, "fill_workers": True, "page_types": {"light_screenshots": True},
                       "popup_page_limits": {"max_minutes_per_page": 10}, "page_limits": {"max_depth": 1},
                       "new_thing": 7, "//new_thing": "not in the form"}
        raw["pages"] = [{"name": "login", "url": "https://demo.example.com/login", "limits": {"max_states_per_page": 4}}]
        write_json(self.p.apps.config_path("demo"), raw)

        v = self.p.crawl_config.view("demo")
        rows = {r["key"]: r for r in v["settings"]}
        self.assertEqual((rows["site.fill_workers"]["value"], rows["site.fill_workers"]["source"]), (True, "config"))
        self.assertEqual((rows["site.page_types.light_screenshots"]["source"], rows["site.page_types.full_pages_per_type"]["value"],
                          rows["site.page_types.full_pages_per_type"]["source"]), ("config", 2, "crawler default"))
        self.assertEqual((rows["setup_session"]["value"], rows["setup_session"]["source"]), (True, "crawler default"))
        self.assertEqual((rows["screenshot_quality"]["value"], rows["screenshot_quality"]["source"]), (50, "defaults.json"))
        self.assertEqual((rows["limits.quiet_ms"]["value"], rows["limits.quiet_ms"]["source"]), (500, "crawler default"),
                         "the config has its own limits: the crawler takes none of the defaults' (top-level merge)")
        self.assertEqual(rows["site.popup_page_limits"]["value"], {"max_minutes_per_page": 10})
        self.assertIn("10000 ms", rows["limits.stable_wait_ms"]["help"], "the crawler's wait for pages keeping their popups")
        other = {o["key"]: o for o in v["other"]}
        self.assertEqual((other["site.new_thing"]["value"], other["site.new_thing"]["source"], other["site.new_thing"]["note"]),
                         (7, "config", "not in the form"))
        self.assertEqual((other["extra_flag"]["source"], other["extra_flag"]["note"]), ("defaults.json", "a shared one"))
        self.assertNotIn("limits.quiet_ms", other, "a named setting")

        by = {c["name"]: c["values"] for c in v["limits_by_page"]["pages"]}
        page, popups, login = by["A page found in site mode"], by["The popups page"], by["Page login"]
        self.assertEqual((page["max_depth"], page["max_states_per_page"]),
                         ({"value": 1, "from": "site.page_limits"}, {"value": 25, "from": "crawler default"}))
        self.assertEqual((popups["max_minutes_per_page"], popups["max_depth"]),
                         ({"value": 10, "from": "site.popup_page_limits"}, {"value": 5, "from": "crawler popups page"}))
        self.assertEqual(login["max_states_per_page"], {"value": 4, "from": "the page's limits"})
        self.assertEqual(login["max_depth"], {"value": 1, "from": "site.page_limits"})

        form = {f["key"]: f for f in self.p.apps.config_form("demo")["fields"]}
        self.assertEqual((form["limits.max_states_per_page"]["default"], form["site.popup_page_limits"]["default"]["max_minutes_per_page"]),
                         (25, 25), "the edit form gets the crawler's defaults too")

    def test_crawl_config_as_the_crawler_gets_it(self):
        self._real_src()
        raw = self.p.apps.raw_config("demo")
        raw["journeys"] = [{"name": "buy", "steps": [{"type": "click", "target": {"css": "#buy"}}, {"crawl": "bag"}]}]
        raw["pre_actions"] = [{"type": "fill", "target": {"css": "#pw"}, "field": "password", "value": "s3cret"}]
        raw["//pre_actions"] = "a comment"
        write_json(self.p.apps.config_path("demo"), raw)
        e = self.p.crawl_config.effective("demo")
        self.assertIsNone(e["error"])
        c = e["config"]
        self.assertEqual(c["frame_exclude_patterns"], ["x"], "the shared defaults joined")
        self.assertEqual([p["name"] for p in c["pages"]], ["buy_bag"], "a journey checkpoint is a page")
        self.assertFalse([k for k in c if k.startswith(("_", "//"))], "no bookkeeping, no comments")
        self.assertEqual(c["inputs"]["password"], "••••••")
        self.assertNotIn("s3cret", json.dumps(e))
        self.assertNotIn("hunter22", json.dumps(e))
        raw["journeys"] = [{"name": "bad", "steps": [{"type": "click", "target": {"css": "#a"}}]}]
        write_json(self.p.apps.config_path("demo"), raw)
        self.assertTrue(self.p.crawl_config.effective("demo")["error"], "the crawler's own error is shown")

    def test_the_edit_form_hides_a_typed_password_and_keeps_it_on_save(self):
        raw = self.p.apps.raw_config("demo")
        raw["pre_actions"] = [{"type": "click", "target": {"css": "#ok"}},
                              {"type": "fill", "target": {"css": "#pw"}, "field": "password", "value": "s3cret"},
                              {"type": "fill", "target": {"css": "#user"}, "value": "${secret:buyer.email}"}]
        write_json(self.p.apps.config_path("demo"), raw)
        form = self.p.apps.config_form("demo")
        sent = form["values"]["pre_actions"]
        self.assertNotIn("s3cret", json.dumps(form), "the form never carries the password")
        self.assertEqual(sent[1]["value"], "••••••")
        self.assertEqual(sent[2]["value"], "${secret:buyer.email}", "a reference is a name: shown")

        # Edited in the browser: a step added before it and the steps moved; the hidden value is kept.
        edited = [{"type": "click", "target": {"css": "#cookies"}}, sent[1], sent[0], sent[2]]
        before, after = self.p.apps.save_config("demo", {"pre_actions": edited})
        stored = self.p.apps.raw_config("demo")["pre_actions"]
        self.assertEqual([s.get("value") for s in stored], [None, "s3cret", None, "${secret:buyer.email}"])
        self.assertNotIn("s3cret", json.dumps([before, after]), "the audit row is masked too")

        # A hidden value whose step changed has nothing to keep: refused, nothing written.
        moved = [dict(sent[1], target={"css": "#password2"})]
        with self.assertRaises(ValueError) as cm:
            self.p.apps.save_config("demo", {"pre_actions": moved})
        self.assertIn("type it again", str(cm.exception.args[0]["pre_actions"]))
        self.assertEqual(len(self.p.apps.raw_config("demo")["pre_actions"]), 4)
        typed = [dict(sent[1], target={"css": "#password2"}, value="n3w")]
        self.p.apps.save_config("demo", {"pre_actions": typed})
        self.assertEqual(self.p.apps.raw_config("demo")["pre_actions"][0]["value"], "n3w")

    def test_new201_a_person_enters_checked_page_type_corrections_on_the_crawl_configuration(self):
        """What the page-type grouping learns from (agent/src/page_types.py): two checked pages per line, entered
        on the Crawl configuration screen; a line that is not two addresses is refused with the line named."""
        from qeip.apps import CONFIG_FIELDS
        from qeip.commands import load_pipeline_module
        fields = {f["key"]: f for f in CONFIG_FIELDS}
        page_types = load_pipeline_module(self._real_src() / "page_types.py")
        for key in ("site.page_types.not_one_type", "site.page_types.one_type"):
            self.assertEqual(fields[key]["words_per_line"], page_types.CORRECTION_WORDS, "the pipeline's own count")
        with self.assertRaises(ValueError) as cm:
            self.p.apps.save_config("demo", {"site.page_types.not_one_type": ["/a/b /c/d", "/only-one"]})
        self.assertIn("line 2 is not two page addresses", cm.exception.args[0]["site.page_types.not_one_type"])
        self.p.apps.save_config("demo", {"site.page_types.not_one_type": ["/a/b  https://demo.example.com/c/d"],
                                         "site.page_types.one_type": ["/x /y"]})
        saved = self.p.apps.raw_config("demo")["site"]["page_types"]
        rules = page_types.TypeRules.from_config({"site": {"page_types": saved}}, lambda url: url.split(".com")[-1])
        self.assertEqual((rules.apart, rules.together), ({frozenset({"/a/b", "/c/d"})}, {frozenset({"/x", "/y"})}))

    def test_a_pattern_that_is_not_a_regular_expression_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.p.apps.save_config("demo", {"site.exclude_url_patterns": ["/ok/", "/Product-(Show"],
                                             "block_request_patterns": ["ads\\.", "[bad"]})
        errors = cm.exception.args[0]
        self.assertIn("line 2", errors["site.exclude_url_patterns"])
        self.assertIn("[bad", errors["block_request_patterns"])
        self.assertNotIn("site", self.p.apps.raw_config("demo"), "nothing written")
        self.p.apps.save_config("demo", {"site.exclude_url_patterns": ["/Product-ShowQuickView(\\?|$)"],
                                         "ignore_query_params": ["(not a pattern"]})
        self.assertEqual(self.p.apps.raw_config("demo")["ignore_query_params"], ["(not a pattern"], "a name list: not checked")

    def test_the_form_names_every_setting_the_crawler_reads(self):
        """apps.CONFIG_FIELDS against crawler.py: a key the crawler reads that no setting names, or a
        literal default that differs from the crawler's, fails here (the screen would hide or misstate it)."""
        import ast
        import re
        from qeip.apps import config_fields, crawler_constants
        src = self._real_src()
        fields = config_fields(src)
        keys = {f["key"] for f in fields}
        parts = sorted(f.name for f in src.glob("crawl_*.py") if f.name not in ("crawl_store.py", "crawl_scans.py"))   # ARC-17: the crawler's parts
        text = "\n".join((src / n).read_text(encoding="utf-8") for n in ["crawler.py", "recording_reader.py"] + parts)
        read = set()
        # call_words(config).get(...) reads a crawl word list (crawl_words.json, NEW-171), not a config setting
        for pattern, prefix in [(r'(?<![_a-z])(?<!call_words\()config(?:\s*or\s*\{\})?\)?\.get\("([a-z_]+)"', ""),
                                (r'(?<![_a-z])site\.get\("([a-z_]+)"', "site."),
                                (r'(?<![_a-z])types\.get\("([a-z_]+)"', "site.page_types."),
                                (r'(?<![_a-z])pacing\.get\("([a-z_]+)"', "pacing."),
                                (r'self\.limits\.get\("([a-z_]+)"|_limit\(["\']([a-z_]+)', "limits.")]:
            for m in re.finditer(pattern, text):
                read.add(prefix + next(g for g in m.groups() if g))
        consts = crawler_constants(src)
        self.assertTrue(consts.get("PAGE_LIMITS") and consts.get("SETTLE_DEFAULTS"), "the crawler's tables are read")
        read |= {"limits." + k for k in list(consts["PAGE_LIMITS"]) + list(consts["SETTLE_DEFAULTS"])}
        self.assertGreater(len(read), 60)
        unnamed = sorted(k for k in read if not k.startswith("_") and k not in keys
                         and not any(f.startswith(k + ".") for f in keys))
        self.assertEqual(unnamed, [], "settings the crawler reads that the Crawl configuration screen does not name")

        literal = {}
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                    and len(node.args) == 2 and all(isinstance(a, ast.Constant) for a in node.args) \
                    and node.args[1].value is not None:
                literal.setdefault(node.args[0].value, set()).add(node.args[1].value)
        differ = [(f["key"], f["default"], literal[f["key"].split(".")[-1]]) for f in fields
                  if not f.get("crawler") and f.get("default") is not None and f["key"].split(".")[-1] in literal
                  and f["default"] not in literal[f["key"].split(".")[-1]]]
        self.assertEqual(differ, [], "form defaults that are not the crawler's")
        self.assertFalse([f["key"] for f in fields if f.get("crawler") and f.get("default") is None],
                         "a default taken from a crawler table that is not there")


if __name__ == "__main__":
    unittest.main()
