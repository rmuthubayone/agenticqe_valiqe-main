"""
Audit log merged view (AUD-A, AUD-B, AUD-C): one row per job, server-side groups, search/person/project/date range
in SQL with paging, a CSV export that follows the filters, and the stale sentence on the screen.

Run (agent/intelligence/tests):  python -m unittest test_audit_feed -v
"""

import csv
import io
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import helpers
from qeip import audit_feed
from qeip import readiness as readiness_mod
from qeip.api import Platform, register_routes
from qeip.web import Router, make_server


class AuditFeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._repo = helpers.temp_repo()
        cls.paths = cls._repo.__enter__()
        helpers.write(cls.paths.ui / "index.html", "<!doctype html><title>t</title>")
        cls.platform = Platform(cls.paths, start_threads=False)
        router = Router()
        register_routes(router, cls.platform)
        cls.server = make_server(router, cls.paths.ui, port=0)
        cls.platform.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.platform.port}"
        cls._probe, cls._ollama = readiness_mod.http_probe, readiness_mod.ollama_status
        readiness_mod.http_probe = lambda url, timeout=0: (200, 0.1, None)
        readiness_mod.ollama_status = lambda url: {"base": "x", "reachable": False, "installed": [], "running": [],
                                                   "error": "offline (test)"}
        cls.store = cls.platform.store
        cls.job = cls.store.create_job("crawl", title="a crawl", started_by="ann")
        cls.store.audit("job_started", cls.job, after={"kind": "crawl"}, actor="ann")
        cls.store.event("job_finished", "crawl DONE", ref={"job": cls.job})
        cls.store.event("readiness", "a platform note")
        cls.store.audit("config_saved", "settings", after={"x": 1}, actor="ann")
        cls.store.audit("signed_in", "ann", actor="ann")
        cls.store.audit("test_case_saved", "t1", actor="bob")
        cls.store.audit("config_saved", "=cmd|calc", after={"x": 1}, actor="bob")

    @classmethod
    def tearDownClass(cls):
        readiness_mod.http_probe, readiness_mod.ollama_status = cls._probe, cls._ollama
        cls.server.shutdown()
        cls.server.server_close()
        cls.platform.close()
        cls._repo.__exit__(None, None, None)

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"X-Requested-With": "t"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    def page(self, query=""):
        status, body = self.get("/api/audit?" + ("" if "offset=" in query else "offset=0&") + query)
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_one_row_per_job_and_the_records_are_still_written(self):
        rows = self.page()["rows"]
        mine = [r for r in rows if r["target"] == self.job or (r.get("ref") or {}).get("job") == self.job]
        self.assertEqual([r["type"] for r in mine], ["job"], "the job row only: no job_started, no job_finished")
        self.assertTrue(self.store.rows("audit", {"action": "job_started"}), "still written for the Command Center")
        self.assertTrue(self.store.rows("events", {"kind": "job_finished"}), "still written for Insights")

    def test_a_job_started_without_a_job_row_stays_visible(self):
        self.store.audit("job_started", "no-such-job", actor="ann")
        self.store.event("job_finished", "gone", ref={"job": "no-such-job"})
        rows = self.page("q=no-such-job")["rows"]
        self.assertEqual(sorted(r["type"] for r in rows), ["audit"])
        rows = self.page("q=gone")["rows"]
        self.assertEqual([r["type"] for r in rows], ["event"])

    def test_groups_are_chosen_on_the_server(self):
        def actions(group):
            return {(r["type"], r["action"]) for r in self.page("kind=" + group)["rows"]}
        self.assertEqual({a for t, a in actions("settings")} - {"audit_exported"}, {"config_saved"})
        self.assertEqual({a for t, a in actions("people")}, {"signed_in"})
        self.assertEqual({a for t, a in actions("work")}, {"test_case_saved"})
        self.assertIn(("job", "crawl"), actions("jobs"))
        self.assertIn(("event", "readiness"), actions("platform"))
        self.assertNotIn(("job", "crawl"), actions("settings"), "job starts are not configuration changes")
        self.assertEqual(self.get("/api/audit?kind=nonsense")[0], 400)

    def test_search_reaches_every_row_and_pages(self):
        for n in range(320):
            self.store.audit("test_case_saved", f"bulk-{n}", actor="cy")
        first = self.page("q=bulk-0&limit=5")
        self.assertEqual(first["total"], 1, "the oldest rows are searched too")
        everything = self.page("limit=10")
        self.assertGreater(everything["total"], 320)
        self.assertEqual(len(everything["rows"]), 10)
        again = self.page("limit=10&offset=10")
        key = lambda r: (r["type"], r["id"])  # noqa: E731
        self.assertFalse({key(r) for r in everything["rows"]} & {key(r) for r in again["rows"]}, "the next page")
        self.assertEqual(self.page("limit=10&offset=100000")["rows"], [], "past the end: nothing, no error")
        self.assertEqual(self.page("actor=cy")["total"], 320)
        self.assertEqual(self.page("q=%25")["total"], 0, "a % in the search is text, not a wildcard")

    def test_date_range_and_a_bad_value(self):
        now = time.time()
        self.assertTrue(self.page(f"since={now - 3600}&until={now + 3600}")["total"] > 0)
        self.assertEqual(self.page(f"since={now + 3600}")["total"], 0)
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        self.assertTrue(self.page(f"since={today}&until={today}")["total"] > 0, "a day, whole")
        self.assertEqual(self.get("/api/audit?since=yesterday")[0], 400)
        self.assertEqual(self.get("/api/audit?limit=abc")[0], 400)

    def test_a_jobs_command_line_is_never_returned_by_the_list_or_the_export(self):
        """AUD-D: the stored command (kept for the job's own page) is not part of the audit list or its CSV."""
        job = self.store.create_job("crawl", title="with a command", started_by="ann",
                                    command=["tool", "--variable", "PASSWORD:hunter2xyz"])
        for row in self.page("kind=jobs&limit=500")["rows"]:
            self.assertIsNone(row["command"], row["id"])
        self.assertNotIn(b"hunter2xyz", self.get("/api/audit?offset=0&limit=500")[1])
        self.assertNotIn(b"hunter2xyz", self.get("/api/audit/export")[1])
        self.assertTrue(job)

    def test_paging_bounds_are_held(self):
        self.assertLessEqual(len(self.page("limit=999999")["rows"]), audit_feed.PAGE_MAX)
        self.assertEqual(self.get("/api/audit?offset=-5&limit=3")[0], 200)

    def test_export_follows_the_filters_and_neutralises_formulas(self):
        status, body = self.get("/api/audit/export?kind=settings&actor=bob")
        self.assertEqual(status, 200)
        rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
        self.assertEqual(rows[0][:3], ["time (server)", "type", "action"])
        # DEC-22: the server's local time with its offset, like the server's own log
        self.assertRegex(rows[1][0], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual(len(rows), 2, "only bob's settings change")
        self.assertEqual(rows[1][3], "'=cmd|calc")
        everything = list(csv.reader(io.StringIO(self.get("/api/audit/export")[1].decode("utf-8-sig"))))
        self.assertGreater(len(everything), len(rows))
        self.assertEqual(self.get("/api/audit/export?kind=bad")[0], 400)

    def test_safe_cell(self):
        from qeip import csv_out
        for bad in ("=1+1", "+1", "-1", "@x", "\tx"):
            self.assertTrue(csv_out.safe_cell(bad).startswith("'"), bad)
        self.assertEqual(csv_out.safe_cell("plain"), "plain")
        self.assertEqual([csv_out.safe_cell(v) for v in (None, -5, 2.5)], ["", "-5", "2.5"], "a number stays a number")

    def test_every_csv_download_goes_through_the_one_writer(self):
        """Owner rule (27 Nov): one shared CSV writer; keyword usage and test cases were writing their own cells
        without the formula guard."""
        from qeip import csv_out, testcases
        qeip = Path(__file__).resolve().parents[1] / "qeip"
        writers = sorted(str(p.relative_to(qeip)) for p in qeip.rglob("*.py")
                         if "csv.writer(" in p.read_text(encoding="utf-8"))
        self.assertEqual(writers, ["csv_out.py"])
        body, kind = testcases.workbook("csv", [["=HYPERLINK(1)", "plain", 3]])
        self.assertTrue(body.startswith("﻿".encode("utf-8")) and kind.startswith("text/csv"))
        self.assertIn(b"'=HYPERLINK(1),plain,3", body)
        self.assertNotIn(b"'", csv_out.csv_bytes([["a", 1]]))

    def test_a_secret_is_not_in_the_feed_or_export(self):
        self.store.audit("config_saved", "settings", after={"password": "hunter2-secret", "token": "tok-abc-123"}, actor="ann")
        self.assertNotIn(b"hunter2-secret", self.get("/api/audit?offset=0&limit=500")[1])
        self.assertNotIn(b"tok-abc-123", self.get("/api/audit/export")[1])

    def test_old_failed_sign_in_rows_hide_the_typed_name_everywhere(self):
        """NEW-09 (DEC-17): rows written before SEC-112 keep the typed name in the database (the chain stays valid) but
        the feed, its search and actor filter, and the export show them as new rows are written."""
        typed = "hunter2-typed"
        self.store.audit("sign_in_failed", typed, after={"address": "10.1.2.3"}, actor=typed)
        self.store.audit("password_reset_asked", "typed-mail-name", after={"matched": False}, actor="anonymous")
        self.store.audit("password_reset_asked", "realann", after={"matched": True}, actor="anonymous")
        self.assertTrue(self.store.rows("audit", {"target": typed}), "the old row is kept as it was")
        for query in ("", "q=hunter2", "q=typed-mail", "q=10.1.2.3", "actor=" + typed):
            self.assertNotIn(b"hunter2", self.get("/api/audit?offset=0&limit=500&" + query)[1], query)
            self.assertNotIn(b"typed-mail", self.get("/api/audit?offset=0&limit=500&" + query)[1], query)
            self.assertNotIn(b"10.1.2.3", self.get("/api/audit?offset=0&limit=500&" + query)[1], query)
        self.assertEqual(self.page("q=hunter2")["total"], 0)
        self.assertEqual(self.page("actor=" + typed)["total"], 0)
        shown = [r for r in self.page("limit=500")["rows"] if r["action"] == "sign_in_failed"]
        self.assertTrue(shown and all(r["target"] == "unknown name" and r["actor"] == "unknown name" for r in shown))
        self.assertTrue(self.page("q=realann")["total"], "a matched reset ask names a real account: shown")
        for url in ("/api/audit/export", "/api/audit/export?q=hunter2"):
            body = self.get(url)[1]
            for hidden in (b"hunter2", b"typed-mail", b"10.1.2.3"):
                self.assertNotIn(hidden, body)
        self.assertTrue(self.store.verify_audit()["ok"], "the chain still verifies with the old rows")

    def test_the_screen_sentence_and_the_screen_wiring(self):
        js = (Path(__file__).resolve().parents[1] / "ui" / "js" / "views" / "admin.js").read_text(encoding="utf-8")
        self.assertNotIn("defined later", js)
        self.assertIn('href="#/build/builds/trend"', js)
        self.assertNotIn("Configuration changes", js)
        self.assertIn("/api/audit/verify", js)
        self.assertIn("/api/audit/export", js)
        # the whole-chain check reads every record: it runs when asked (a button), not on every visit
        before, _, after = js.partition('addEventListener("click", () => {\n    intact.innerHTML')
        self.assertTrue(after and "/api/audit/verify" not in before.split("data-intact")[-1].split("data-verify")[0])
        self.assertIn("data-verify", js)


if __name__ == "__main__":
    unittest.main()
