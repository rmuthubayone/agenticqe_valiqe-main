"""
Which events each project sends where, by email and webhook (qeip/alerts.py, GAP-17): only a yes sends; a failed
send is recorded and never fails the job; the mail server's password and a webhook's signing secret live in the
git-ignored alerts.secrets.json only. A loopback mail (SMTP) server and a loopback HTTP server, started here, stand in
for the services. The API and its permissions: test_projects.py (test_notification_events_per_project).

Run (agent/intelligence/tests):
    python -m unittest test_alerts -v
"""

import base64
import json
import os
import socketserver
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import helpers  # noqa: F401  (the qeip import path)

from qeip.alerts import SIGNATURE_HEADER, Alerts, signature
from qeip.notifications import PortalNotifications


class Mail:
    """A loopback SMTP server: keeps each message's sender, recipients, text and the AUTH PLAIN password."""

    def __init__(self):
        self.messages, self.passwords = [], []
        owner = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                say = lambda line: self.wfile.write((line + "\r\n").encode())   # noqa: E731
                say("220 loopback")
                mail = {"to": []}
                while True:
                    line = self.rfile.readline().decode().rstrip("\r\n")
                    if not line:
                        return
                    verb = line.split(" ")[0].upper()
                    if verb in ("EHLO", "HELO"):
                        say("250-loopback")
                        say("250 AUTH PLAIN")
                    elif verb == "AUTH":
                        owner.passwords.append(base64.b64decode(line.split(" ")[2]).split(b"\0")[2].decode())
                        say("235 ok")
                    elif verb == "MAIL":
                        mail["from"] = line
                        say("250 ok")
                    elif verb == "RCPT":
                        mail["to"].append(line.split("<")[1].rstrip(">"))
                        say("250 ok")
                    elif verb == "DATA":
                        say("354 go")
                        text = []
                        while (part := self.rfile.readline().decode()) not in (".\r\n", ""):
                            text.append(part)
                        mail["text"] = "".join(text)
                        owner.messages.append(dict(mail))
                        say("250 queued")
                    elif verb == "QUIT":
                        say("221 bye")
                        return
                    else:
                        say("250 ok")

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Hook:
    """A loopback webhook receiver: keeps each request's headers and raw body."""

    def __init__(self):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.requests.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "raw": raw})
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hooks/qe"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Store:
    def __init__(self, jobs):
        self.jobs, self.events = jobs, []

    def get_job(self, job_id):
        return self.jobs.get(job_id)

    def event(self, kind, message, **kw):
        self.events.append((kind, message, kw))


class Projects:
    def get(self, pid):
        return {"id": pid, "name": pid.replace("-", " ").title()}


class AlertTests(unittest.TestCase):
    def setUp(self):
        os.environ["QEIP_ALLOW_HTTP_WEBHOOKS"] = "1"        # the loopback receiver listens on plain http
        self.addCleanup(os.environ.pop, "QEIP_ALLOW_HTTP_WEBHOOKS", None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.paths = SimpleNamespace(data=Path(self._tmp.name))
        self.mail, self.hook = Mail(), Hook()
        self.addCleanup(self.mail.close)
        self.addCleanup(self.hook.close)
        self.jobs = {
            "b1": {"id": "b1", "kind": "build", "status": "FAILED", "project": "team-a", "app": "shop",
                   "title": "Build of 3 tests", "summary": {"note": "the model did not answer"}},
            "b2": {"id": "b2", "kind": "build", "status": "DONE", "project": "team-a", "app": "shop"},
            "c1": {"id": "c1", "kind": "crawl", "status": "FAILED", "project": "team-a", "app": "shop"},
            "r1": {"id": "r1", "kind": "run", "status": "DONE", "project": "team-a",
                   "params": {"scenario": "Nightly"}, "summary": {"tests": [
                       {"name": "Login", "run": "PASS"}, {"name": "Checkout", "run": "FAIL"}]}},
        }
        self.store = Store(self.jobs)
        self.alerts = Alerts(self.paths, self.store, Projects(), background=False)
        self.alerts.smtp_save({"host": "127.0.0.1", "port": self.mail.port, "sender": "qe@example.com",
                               "username": "mailer", "security": "none", "password": "smtp-pass-77"})

    def test_only_yes_sends_by_email_and_signed_webhook(self):
        self.alerts.save("team-a", {
            "events": {"build_failed": {"email": True, "webhook": True}, "crawl_failed": {"email": False},
                       "run": {"webhook": True}},
            "email": {"to": "lead@example.com; dev@example.com"},
            "webhook": {"url": self.hook.url, "secret": "sign-me-42"}})
        for job in self.jobs.values():
            self.alerts.after_job(job)
        # the failed build: email (with the password from the secrets file) and webhook; the crawl: no (said no);
        # the build that passed: no event; the run: webhook only
        self.assertEqual(len(self.mail.messages), 1)
        self.assertEqual(self.mail.messages[0]["to"], ["lead@example.com", "dev@example.com"])
        self.assertIn("Failed build", self.mail.messages[0]["text"])
        self.assertIn("the model did not answer", self.mail.messages[0]["text"])
        self.assertEqual(self.mail.passwords, ["smtp-pass-77"])
        self.assertEqual([json.loads(r["raw"])["event"] for r in self.hook.requests], ["build_failed", "run"])
        run = json.loads(self.hook.requests[1]["raw"])
        self.assertEqual((run["outcome"], run["failed"], run["project"]["id"]), ("failed", ["Checkout"], "team-a"))
        for request in self.hook.requests:
            self.assertEqual(request["headers"][SIGNATURE_HEADER.lower()], signature("sign-me-42", request["raw"]))
        sent = self.alerts.view("team-a")["sent"]
        self.assertEqual(sorted((s["event"], s["channel"], s["sent"]) for s in sent),
                         [("build_failed", "email", True), ("build_failed", "webhook", True), ("run", "webhook", True)])

    def test_nothing_saved_sends_nothing_new(self):
        view = self.alerts.view("team-b")
        self.assertEqual({e["id"]: e["send"] for e in view["events"]}, {
            "run": {"chat": True, "email": False, "webhook": False},
            "build_failed": {"chat": False, "email": False, "webhook": False},
            "crawl_failed": {"chat": False, "email": False, "webhook": False},
            "backend_down": {"chat": False, "email": False, "webhook": False},
            "manual_waiting": {"chat": False, "email": False, "webhook": False}})
        for job in self.jobs.values():
            self.alerts.after_job(job)
        self.assertEqual((self.mail.messages, self.hook.requests), ([], []))

    def test_a_failed_send_is_recorded_and_never_raised(self):
        self.alerts.save("team-a", {"events": {"crawl_failed": {"email": True, "webhook": True}},
                                    "email": {"to": ["lead@example.com"]},
                                    "webhook": {"url": "http://127.0.0.1:9/closed"}})
        self.mail.close()                                    # nothing answers the mail server's port either
        self.alerts.after_job(self.jobs["c1"])               # no exception
        sent = self.alerts.view("team-a")["sent"]
        self.assertEqual(sorted((s["channel"], s["sent"]) for s in sent), [("email", False), ("webhook", False)])
        self.assertTrue(all(s["error"] for s in sent))
        self.assertEqual([k for k, *_ in self.store.events], ["notify_failed", "notify_failed"])

    def test_a_redirect_is_not_followed_and_recorded_as_failed(self):
        # misuse (SEC-53): a checked webhook address answers 302 to another address; urllib on its own follows it
        # (as a GET) to an address the check never saw (an internal one, say)
        target = Hook()
        self.addCleanup(target.close)
        target.server.RequestHandlerClass.do_GET = target.server.RequestHandlerClass.do_POST

        class Bouncer(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(302)
                self.send_header("Location", target.url)
                self.end_headers()

            def log_message(self, *args):
                pass

        bouncer = ThreadingHTTPServer(("127.0.0.1", 0), Bouncer)
        threading.Thread(target=bouncer.serve_forever, daemon=True).start()
        self.addCleanup(bouncer.server_close)
        self.addCleanup(bouncer.shutdown)
        self.alerts.save("team-a", {"events": {"crawl_failed": {"webhook": True}},
                                    "webhook": {"url": f"http://127.0.0.1:{bouncer.server_address[1]}/hook"}})
        self.alerts.after_job(self.jobs["c1"])
        self.assertEqual(target.requests, [])                # never reached
        sent = self.alerts.view("team-a")["sent"]
        self.assertEqual([(s["channel"], s["sent"]) for s in sent], [("webhook", False)])
        self.assertIn("redirect", sent[0]["error"])
        self.assertEqual([k for k, *_ in self.store.events], ["notify_failed"])

    def test_secrets_stay_in_the_secrets_file_and_projects_apart(self):
        self.alerts.save("team-a", {"events": {"build_failed": {"webhook": True}},
                                    "webhook": {"url": self.hook.url + "?key=HOOKKEY", "secret": "sign-me-42"}})
        plain = (self.paths.data / "alerts.json").read_text(encoding="utf-8")
        self.assertNotIn("sign-me-42", plain)
        self.assertNotIn("smtp-pass-77", plain)
        secrets = json.loads((self.paths.data / "alerts.secrets.json").read_text(encoding="utf-8"))
        self.assertEqual((secrets["smtp_password"], secrets["webhook_secrets"]["team-a"]), ("smtp-pass-77", "sign-me-42"))
        shown = json.dumps([self.alerts.view("team-a"), self.alerts.smtp_view()])
        self.assertNotIn("HOOKKEY", shown)
        self.assertNotIn("sign-me-42", shown)
        self.assertNotIn("smtp-pass-77", shown)
        self.assertTrue(self.alerts.view("team-a")["webhook"]["signed"])
        other = self.alerts.view("team-b")
        self.assertEqual((other["webhook"], other["email"]["to"]), ({"url": "", "set": False, "signed": False}, []))

    def test_a_yes_needs_its_recipients(self):
        with self.assertRaises(ValueError) as caught:
            self.alerts.save("team-a", {"events": {"build_failed": {"email": True}}})
        self.assertIn("email", caught.exception.args[0])
        with self.assertRaises(ValueError) as caught:
            self.alerts.save("team-a", {"email": {"to": "not-an-address"}})
        self.assertIn("email", caught.exception.args[0])

    def test_run_results_to_chat_follow_the_yes(self):
        """PortalNotifications sends a run's result to chat only while the project says yes (the default)."""
        notes = PortalNotifications.__new__(PortalNotifications)
        notes.channels = mock.Mock()
        notes.channels.channels.return_value = ["a channel"]
        notes.store, notes.alerts = self.store, self.alerts
        notes.result_of = mock.Mock(return_value=("result", "test"))
        notes.background, notes._send = False, mock.Mock()
        notes.after_job(self.jobs["r1"])
        self.assertEqual(notes._send.call_count, 1, "nothing saved: run results go to chat as before")
        self.alerts.save("team-a", {"events": {"run": {"chat": False}}})
        notes.after_job(self.jobs["r1"])
        self.assertEqual(notes._send.call_count, 1, "the project said no")

    def test_failed_build_to_chat_channels_as_a_notice(self):
        chat = mock.Mock()
        chat.link_base.return_value = "https://qe.example.com"
        chat.routes = {}
        chat.notice.return_value = [{"channel": "QE room", "service": "teams", "sent": True}]
        alerts = Alerts(self.paths, self.store, Projects(), chat=chat, background=False)
        alerts.save("team-a", {"events": {"build_failed": {"chat": True}}})
        alerts.after_job(self.jobs["b1"])
        pid, title, lines = chat.notice.call_args.args
        self.assertEqual(pid, "team-a")
        self.assertIn("Failed build", title)
        self.assertIn("Open: https://qe.example.com/#/build/builds/b1", lines)

    def test_a_notice_that_is_not_a_jobs_end_goes_to_the_person_and_the_channels_said_yes(self):
        """project_event (a run waiting for steps done by hand): the person named is emailed whatever the project
        chose; the project's own channels only on a yes; a bad address is dropped; each send recorded."""
        job = {"id": "e9", "kind": "e2e"}
        tried = self.alerts.project_event("team-b", "manual_waiting", "[VALIQE] Order waits", ["Run of Order waits."],
                                          {"scenario": "Order"}, job=job, people=["wes@example.com", "not an address"])
        self.assertEqual(tried, 1)
        self.assertEqual([m["to"] for m in self.mail.messages], [["wes@example.com"]])
        self.assertEqual(self.hook.requests, [], "the project said no yes for its webhook")
        self.alerts.save("team-b", {"events": {"manual_waiting": {"webhook": True}}, "webhook": {"url": self.hook.url}})
        self.alerts.project_event("team-b", "manual_waiting", "[VALIQE] Order waits", ["x"], {"scenario": "Order"}, job=job)
        sent = json.loads(self.hook.requests[0]["raw"])
        self.assertEqual((sent["event"], sent["event_label"], sent["scenario"]),
                         ("manual_waiting", "Waiting for steps done by hand", "Order"))
        self.assertEqual(len(self.mail.messages), 1, "no person named: no email")
        self.assertEqual(sorted((s["channel"], s["job"]) for s in self.alerts.view("team-b")["sent"]),
                         [("email", "e9"), ("webhook", "e9")])


if __name__ == "__main__":
    unittest.main()
