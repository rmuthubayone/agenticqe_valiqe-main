"""
Notifications of VALIQE, in both editions (qeip/notifications.py: one service, ARC-26) on the notify
package (its own repository, installed in the venv: pip install -e <the notify repository>): a finished job or
scenario run becomes the message each of its project's (or folder's) channels is sent, Teams, Slack or Zoom. A local
HTTP server stands in for the services. The API, permissions and audit: test_projects.py, test_e2e_access.py.

Run (repo root):
    .venv\\Scripts\\python.exe -m unittest discover -s agent\\intelligence\\tests -p test_notifications.py -v
"""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import helpers
import test_e2e_engine  # noqa: F401  (sets E2E_PROJECT before the e2e package is first imported)

from qeip import notifications as notify_mod
from qeip.notifications import PortalNotifications


class Fake:
    """The services' webhooks: keeps every request (path, headers, body); Slack's answer is "ok"."""

    def __init__(self):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                owner.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok" if self.path.startswith("/slack") else b"")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def said(body):
    """Every text of a message (Teams card, Slack blocks, Zoom content), joined."""
    out = []

    def walk(n):
        if isinstance(n, dict):
            if isinstance(n.get("text"), str):
                out.append(n["text"])
            for fact in n.get("facts", []):
                out.append(f"{fact['title']}: {fact['value']}")
            if "key" in n and "value" in n:
                out.append(f"{n['key']}: {n['value']}")
            for v in n.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
    walk(body)
    return "\n".join(out)


class Adapters(unittest.TestCase):
    def setUp(self):
        import os
        os.environ["QEIP_ALLOW_HTTP_WEBHOOKS"] = "1"      # the fake services listen on plain http
        self.addCleanup(os.environ.pop, "QEIP_ALLOW_HTTP_WEBHOOKS", None)
        # the notify package posts only to a service's own webhook hosts; the fake services listen here, which its
        # NOTIFY_WEBHOOK_HOSTS adds (set for this test only, whatever ran before it)
        from unittest import mock as _mock
        hosts = _mock.patch.dict(os.environ, {"NOTIFY_WEBHOOK_HOSTS": "127.0.0.1"})
        hosts.start()
        self.addCleanup(hosts.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = Fake()
        self.results = self.tmp / "Results" / "Flow-20261109-101010"
        helpers.write(self.results / "run.json", {"failed_steps": 1, "rows": [{"steps": [
            {"id": "sap1", "title": "Create the order", "framework": "SAP", "status": "PASS"},
            {"id": "wms2", "framework": "WMS", "status": "FAIL", "reason": "Pick list not found"},
            {"id": "old", "framework": "WMS", "status": "SKIPPED"}]}]})
        helpers.write(self.results / "report.html", "<html/>")

    def tearDown(self):
        self.fake.close()
        self._tmp.cleanup()

    def test_portal_jobs_to_each_service(self):
        events, jobs = [], {}

        class Store:
            def get_job(self, job_id):
                return jobs.get(job_id)

            def event(self, kind, message, **kw):
                events.append((kind, message))

        paths = type("P", (), {"data": self.tmp / "data"})()
        settings = type("S", (), {"get": lambda self, key: 8765})()
        projects = type("Pr", (), {"get": lambda self, pid: {"name": "Team B"} if pid == "team-b" else None})()
        portal = PortalNotifications(paths, settings, Store(), projects, background=False)
        jobs["e1"] = {"id": "e1", "kind": "e2e", "project": "team-b", "status": "DONE", "started_by": "bob",
                      "started_at": 100.0, "ended_at": 160.0, "title": "Scenario: Flow",
                      "params": {"e2e_scenario": "Flow", "results": str(self.results), "mode": "run"},
                      "summary": {"status": "FAIL"}}
        jobs["s1"] = {"id": "s1", "kind": "suite", "project": None, "status": "DONE", "title": "Framework run: FwA",
                      "params": {"framework": "FwA"}, "summary": {"tests": [
                          {"test": "FwA:a.robot::A", "name": "A", "suite": "A", "run": "PASS", "seconds": 1.0},
                          {"test": "FwA:a.robot::B", "name": "B", "suite": "A", "run": "FAIL", "message": "boom"}]}}
        jobs["r1"] = {"id": "r1", "kind": "run", "project": "team-b", "status": "FAILED", "title": "Run t1", "params": {},
                      "summary": {"tests": []}}
        jobs["c1"] = {"id": "c1", "kind": "crawl", "project": "team-b", "status": "DONE"}
        portal.after_job(jobs["e1"])
        self.assertEqual(self.fake.requests, [], "no channel: nothing sent")
        portal.save("team-b", [{"service": "teams", "name": "Team B on Teams", "url": self.fake.base + "/teams"},
                               {"service": "slack", "name": "Team B on Slack", "url": self.fake.base + "/slack", "when": "failures"},
                               {"service": "zoom", "name": "Team B on Zoom", "url": self.fake.base + "/zoom", "token": "ZT"}])
        for job in ("e1", "s1", "r1", "c1"):
            portal.after_job({"id": job, "kind": jobs[job]["kind"], "project": jobs[job]["project"]})
        paths_sent = [r["path"].split("?")[0] for r in self.fake.requests]
        self.assertEqual(paths_sent, ["/teams", "/slack", "/zoom"] * 2,
                         "the scenario run and the failed test run; Default has no channels; a crawl is no result")
        teams_card, slack_message, zoom_message = (r["body"] for r in self.fake.requests[:3])
        for body in (teams_card, slack_message, zoom_message):
            text = said(body)
            for expected in ("Scenario run", "Project Team B", "Flow", "bob", "WMS › wms2", "Pick list not found", "1 min 0 s"):
                self.assertIn(expected, text)
        self.assertEqual([i.name for i in portal.result_of(jobs["e1"])[0].items], ["Create the order", "wms2"],
                         "a step left out of the run is not listed")
        self.assertEqual(teams_card["attachments"][0]["content"]["actions"][0]["url"], "http://127.0.0.1:8765/#/asb/runs/job/e1")
        self.assertEqual(self.fake.requests[2]["headers"]["Authorization"], "ZT")
        self.assertIn("format=full", self.fake.requests[2]["path"])
        self.assertIn("The run failed before any result was written", said(self.fake.requests[3]["body"]))
        self.assertEqual([e[0] for e in events], ["notify_sent"] * 6)
        portal.save("*", [{"service": "slack", "name": "Everyone", "url": self.fake.base + "/slack"}])
        portal.after_job({"id": "s1", "kind": "suite", "project": None})
        self.assertIn("A › B", said(self.fake.requests[-1]["body"]))
        cid = portal.view("team-b")["channels"][1]["id"]
        self.assertEqual(portal.test("team-b", {"id": cid}), 200)
        self.assertEqual(portal.test("team-b", {"service": "slack", "url": self.fake.base + "/slack"}), 200)
        with self.assertRaises(KeyError):
            portal.test("team-b", {"id": "nope"})
        self.assertNotIn("ZT", json.dumps(portal.view("team-b")))

    def builder_edition(self, store, jobs):
        """VALIQE's notifications as the Scenario Builder edition sets them (config/editions.json)."""
        from qeip import editions
        paths = type("P", (), {"data": self.tmp / ".access"})()
        settings = type("S", (), {"get": lambda self, key: 8765})()
        projects = type("Pr", (), {"get": lambda self, pid: {"name": "E2E"}})()
        portal = PortalNotifications(paths, settings, store, projects, background=False)
        shown = editions.load("scenario_builder")["notifications"]
        portal.routes.update(shown["routes"])
        portal.results = tuple(shown["results"])
        portal.open_label = shown["open_label"]
        portal.sent_scope = shown.get("sent_scope")
        portal.port = 8780
        return portal

    def test_builder_runs(self):
        """The Scenario Builder edition's runs go through the one notification service: its channels, its rules, a
        link to the edition's own runs screen."""
        jobs = {}

        class Store:
            def get_job(self, job_id):
                return jobs.get(job_id)

            def event(self, kind, message, **kw):
                pass
        folder = self.builder_edition(Store(), jobs)
        jobs["j1"] = {"id": "j1", "kind": "e2e", "project": None, "status": "FAILED", "started_by": "ann",
                      "started_at": 10.0, "ended_at": 20.0, "params": {"e2e_scenario": "Flow", "mode": "run",
                                                                       "results": str(self.results)},
                      "summary": {"status": "FAIL", "first_failure": {"no": 2, "step": "wms2", "title": "",
                                                                      "reason": "Pick list not found"}}}
        jobs["j2"] = {**jobs["j1"], "id": "j2", "status": "DONE", "summary": {"status": "PASS"},
                      "params": {"e2e_scenario": "Flow", "mode": "run", "results": str(self.tmp / "none")}}
        folder.after_job(jobs["j1"])
        self.assertEqual(self.fake.requests, [])
        folder.save("*", [{"service": "slack", "name": "QE", "url": self.fake.base + "/slack", "when": "changes"}])
        folder.after_job(jobs["j1"])
        folder.after_job(jobs["j1"])                             # failed again: changes sends failures
        folder.after_job(jobs["j2"])
        self.assertEqual(len(self.fake.requests), 3)
        first, last = self.fake.requests[0]["body"], self.fake.requests[-1]["body"]
        buttons = first["attachments"][0]["blocks"][-1]["elements"]
        self.assertEqual(buttons[0]["url"], "http://127.0.0.1:8780/#/runs/j1", "the edition's own runs screen")
        self.assertIn("Project E2E", said(first))
        self.assertIn("Step 2 wms2 failed: Pick list not found", said(first))
        self.assertIn("Flow", said(last))
        self.assertEqual(folder.view("*")["options"]["results"], {"scenario": "Scenario runs"})
        self.assertEqual(folder.view("default")["sent"][0]["service"], "slack", "sent for the folder's project")
        self.assertEqual(folder.view("*")["sent"], folder.view("default")["sent"],
                         "the edition's Notifications screen lists what was sent for its one project")
        self.assertIn("/slack", (self.tmp / ".access" / "notifications.json").read_text(encoding="utf-8"))

    def test_without_the_notify_package(self):
        saved = notify_mod.ChannelStore
        notify_mod.ChannelStore = None
        try:
            folder = self.builder_edition(None, {})
            self.assertIn("pip install -e", folder.view("*")["missing"])
            folder.after_job({"id": "j", "kind": "e2e", "status": "FAILED"})
            with self.assertRaises(ValueError):
                folder.save("*", [])
        finally:
            notify_mod.ChannelStore = saved
        self.assertEqual(self.fake.requests, [])


if __name__ == "__main__":
    unittest.main()
