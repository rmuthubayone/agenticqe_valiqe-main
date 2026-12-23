"""
Which events each project sends where, and the email and webhook channels (GAP-17). Each event x channel has a
yes / no: only yes sends.

Events (a job's end, read by the finish hooks):
    run            Run results     a run ended: a scenario, suite, test or script run (notifications.KINDS)
    build_failed   Failed build    a build ended failed
    crawl_failed   Failed crawl    a crawl ended failed
    manual_waiting Waiting for steps done by hand   a run waits for its starter to do steps by hand and press
                   Continue, and again shortly before the wait ends (not a job's end: E2EBuilder.manual_notices);
                   the starter is also emailed, whatever the project chose, when they have an address and the
                   platform has a mail server

Channels:
    chat     Teams, Slack, Zoom   the project's channels (qeip/notifications.py, the notify package)
    email    Email                the project's recipients, through the platform's mail (SMTP) server
    webhook  Webhook              a POST of a JSON body to the project's address; with a signing secret the header
                                  X-VALIQE-Signature is "sha256=" + the HMAC-SHA256 of the body in hex

Nothing saved for a project: chat x run is yes (finished runs went to the chat channels before), every other no.
A failed send is recorded (the project's last messages, the event notify_failed) and never fails the job: the sends
run after the job's other finish hooks, in the background.

Files (data/, out of git): alerts.json (the mail server, each project's choices, recipients and webhook address, the
messages sent) and alerts.secrets.json (git-ignored as every *.secrets.json: the mail server's password and each
project's webhook signing secret). Screens and the audit see neither secret, and a webhook address only masked.

Usage (api.Platform):
    platform.alerts = Alerts(paths, store, projects, chat=platform.notifications)
    runner.add_finish_hook("build", platform.alerts.after_job)
"""

import hashlib
import hmac
import json
import re
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from urllib import request as urlrequest
from urllib.parse import urlsplit

from qeip.config import read_json, write_json
from qeip import job_kinds, job_outcome, job_result
from qeip.notifications import KINDS as RUN_JOB_KINDS
from qeip.projects import DEFAULT
from qeip.links import part

EVENTS = {"run": "Run results", "build_failed": "Failed build", "crawl_failed": "Failed crawl",
          "backend_down": "Model service unavailable",      # not a job's end: backend_watch.py (GAP-107)
          "manual_waiting": "Waiting for steps done by hand"}   # not a job's end: E2EBuilder.manual_notices
CHANNELS = {"chat": "Teams, Slack, Zoom", "email": "Email", "webhook": "Webhook"}
DEFAULTS = {("run", "chat"): True}            # what a project that saved nothing sends
RUN_KINDS = tuple(RUN_JOB_KINDS)               # the jobs whose end is a run's result
FAILED_KINDS = {"build": "build_failed", "crawl": "crawl_failed"}
SECURITY = ("starttls", "ssl", "none")
MAX_RECIPIENTS = 20
SENT_KEEP = 200
TIMEOUT = 15
EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
SIGNATURE_HEADER = "X-VALIQE-Signature"


def mask(url):
    """An address as screens show it: its host and last characters only."""
    if not url:
        return ""
    parts = urlsplit(str(url))
    return f"{parts.scheme}://{parts.hostname or '?'}/…{str(url).split('?')[0][-6:]}"


def signature(secret, body):
    """The webhook's signature header value of a body (bytes)."""
    return "sha256=" + hmac.new(str(secret).encode("utf-8"), body, hashlib.sha256).hexdigest()


def recipients(value):
    """A list of addresses from a list or a comma / semicolon / space separated text; ValueError on a bad one."""
    items = value if isinstance(value, list) else re.split(r"[,;\s]+", str(value or ""))
    out = []
    for item in (str(i).strip() for i in items):
        if not item:
            continue
        if not EMAIL.match(item):
            raise ValueError(f"{item} is not an email address")
        if item.lower() not in (o.lower() for o in out):
            out.append(item)
    if len(out) > MAX_RECIPIENTS:
        raise ValueError(f"at most {MAX_RECIPIENTS} recipients")
    return out


class Alerts:
    def __init__(self, paths, store, projects, chat=None, background=True):
        self.store, self.projects, self.chat = store, projects, chat
        self.file = paths.data / "alerts.json"
        self.secrets_file = paths.data / "alerts.secrets.json"
        self.background = background
        self.lock = threading.RLock()

    # ---------------- the files ----------------

    def _read(self):
        try:
            data = read_json(self.file, {}) or {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _secrets(self):
        try:
            data = read_json(self.secrets_file, {}) or {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def _project(self, data, pid):
        return (data.get("projects") or {}).get(pid) or {}

    # ---------------- what a project sends ----------------

    def allowed(self, pid, event, channel):
        """Yes when the project's event is sent to the channel (DEFAULTS when it saved nothing for it)."""
        saved = (self._project(self._read(), pid or DEFAULT).get("events") or {}).get(event) or {}
        if channel in saved:
            return saved[channel] is True
        return DEFAULTS.get((event, channel), False)

    def smtp_ready(self, data=None):
        smtp = (data or self._read()).get("smtp") or {}
        return bool(smtp.get("host") and smtp.get("sender"))

    def view(self, pid):
        """A project's events x channels with yes / no, its recipients and webhook (masked), the last messages."""
        with self.lock:
            data, secrets = self._read(), self._secrets()
        own = self._project(data, pid)
        hook = own.get("webhook") or {}
        return {
            "events": [{"id": e, "label": label, "send": {c: self.allowed(pid, e, c) for c in CHANNELS}}
                       for e, label in EVENTS.items()],
            "channels": [{"id": c, "label": label} for c, label in CHANNELS.items()],
            "email": {"to": list((own.get("email") or {}).get("to") or []), "ready": self.smtp_ready(data)},
            "webhook": {"url": mask(hook.get("url")), "set": bool(hook.get("url")),
                        "signed": bool((secrets.get("webhook_secrets") or {}).get(pid))},
            "sent": [s for s in data.get("sent") or [] if s.get("project") == pid][-20:][::-1],
        }

    def _shown(self, own, secrets, pid):
        hook = own.get("webhook") or {}
        return {"events": own.get("events") or {}, "email": own.get("email") or {},
                "webhook": {"url": mask(hook.get("url")),
                            "signed": bool((secrets.get("webhook_secrets") or {}).get(pid))}}

    def save(self, pid, body):
        """A project's choices: {"events": {event: {channel: bool}}, "email": {"to"}, "webhook": {"url", "secret",
        "remove", "remove_secret"}} (a webhook url or secret left empty keeps the saved one). (before, after) as
        shown, for the audit; ValueError {field: problem}."""
        from qeip.outbound import check_url
        body = body if isinstance(body, dict) else {}
        errors = {}
        with self.lock:
            data, secrets = self._read(), self._secrets()
            projects = data.setdefault("projects", {})
            own = dict(projects.get(pid) or {})
            before = self._shown(own, secrets, pid)
            if "events" in body:
                events = {}
                for event, row in (body.get("events") or {}).items():
                    if event not in EVENTS or not isinstance(row, dict):
                        errors[f"events {event}"] = "not an event"
                        continue
                    events[event] = {c: v is True for c, v in row.items() if c in CHANNELS}
                own["events"] = events
            if "email" in body:
                try:
                    own["email"] = {"to": recipients((body.get("email") or {}).get("to"))}
                except ValueError as exc:
                    errors["email"] = str(exc)
            hook_secrets = secrets.setdefault("webhook_secrets", {})
            secrets_changed = False
            if "webhook" in body:
                hook = body.get("webhook") or {}
                url = str(hook.get("url") or "").strip()
                if hook.get("remove"):
                    own.pop("webhook", None)
                    secrets_changed = hook_secrets.pop(pid, None) is not None
                elif url:
                    try:
                        check_url(url, https_only=True)
                        own["webhook"] = {"url": url}
                    except ValueError as exc:
                        errors["webhook"] = str(exc)
                if hook.get("remove_secret") and pid in hook_secrets:
                    hook_secrets.pop(pid)
                    secrets_changed = True
                elif str(hook.get("secret") or "").strip() and not hook.get("remove"):
                    hook_secrets[pid] = str(hook["secret"]).strip()
                    secrets_changed = True
            if errors:
                raise ValueError(errors)
            on = [(e, c) for e, row in (own.get("events") or {}).items() for c, v in row.items() if v]
            if ("email" in [c for _, c in on]) and not (own.get("email") or {}).get("to"):
                raise ValueError({"email": "an event is sent by email: add a recipient"})
            if ("webhook" in [c for _, c in on]) and not (own.get("webhook") or {}).get("url"):
                raise ValueError({"webhook": "an event is sent to the webhook: add its address"})
            projects[pid] = own
            write_json(self.file, data)
            if secrets_changed:
                write_json(self.secrets_file, secrets)
        return before, self._shown(own, secrets, pid)

    # ---------------- the mail server (platform) ----------------

    def smtp_view(self):
        smtp = self._read().get("smtp") or {}
        return {"host": smtp.get("host", ""), "port": smtp.get("port") or 587, "sender": smtp.get("sender", ""),
                "username": smtp.get("username", ""), "security": smtp.get("security") or "starttls",
                "password": bool(self._secrets().get("smtp_password")), "options": {"security": list(SECURITY)}}

    def smtp_save(self, body):
        """The platform's mail server: {"host", "port", "sender", "username", "security", "password" (empty keeps
        it), "remove_password"}. (before, after) without the password; ValueError {field: problem}."""
        body = body if isinstance(body, dict) else {}
        errors = {}
        host = str(body.get("host") or "").strip()
        sender = str(body.get("sender") or "").strip()
        security = body.get("security") or "starttls"
        try:
            port = int(body.get("port") or 587)
            if not 0 < port < 65536:
                raise ValueError
        except (TypeError, ValueError):
            errors["port"] = "a port number"
            port = 0
        if host and not re.match(r"^[A-Za-z0-9.\-]+$", host):
            errors["host"] = "a host name"
        if sender and not EMAIL.match(sender):
            errors["sender"] = "an email address"
        if security not in SECURITY:
            errors["security"] = " or ".join(SECURITY)
        if errors:
            raise ValueError(errors)
        with self.lock:
            before = self.smtp_view()
            data, secrets = self._read(), self._secrets()
            data["smtp"] = {"host": host, "port": port, "sender": sender,
                            "username": str(body.get("username") or "").strip(), "security": security}
            write_json(self.file, data)
            password = str(body.get("password") or "")
            if body.get("remove_password") or password:
                if password and not body.get("remove_password"):
                    secrets["smtp_password"] = password
                else:
                    secrets.pop("smtp_password", None)
                write_json(self.secrets_file, secrets)
        after = self.smtp_view()
        before.pop("options", None)
        after.pop("options", None)
        return before, after

    # ---------------- a job's end ----------------

    @staticmethod
    def event_of(job):
        kind = job.get("kind")
        if kind in RUN_KINDS:
            return "run"
        if kind in FAILED_KINDS and job.get("status") == "FAILED":
            return FAILED_KINDS[kind]
        return None

    def message_of(self, job, event):
        """(title, lines, body) of the job's message: the email's subject and text, the webhook's JSON body."""
        params, summary = job.get("params") or {}, job.get("summary") or {}
        pid = job.get("project") or DEFAULT
        project = self.projects.get(pid) if self.projects else None
        name = (project or {}).get("name") or pid
        title = (params.get("e2e_scenario") or params.get("scenario") or job.get("title") or job.get("app")
                 or job.get("kind") or "job")
        tests = [t for t in summary.get("tests") or [] if isinstance(t, dict)]
        failed = [t for t in tests if str(t.get("run") or t.get("status") or "").upper() in job_result.FAILED_RUNS + ("FAILED",)]
        status = job.get("status") or ""
        if event == "run":
            outcome = ("stopped" if job_outcome.stopped(job) else
                       "failed" if status == "FAILED" or failed or str(summary.get("status") or "").upper()
                       in job_result.FAILED_RUNS + ("FAILED",) else "passed")
        else:
            outcome = "failed"
        link = self.job_link(job)
        subject = f"[VALIQE] {EVENTS[event]}: {title} {outcome} ({name})"
        lines = [f"Project: {name}", f"{EVENTS[event]}: {title}", f"Result: {outcome}"]
        if job.get("app"):
            lines.append(f"Application: {job['app']}")
        if tests:
            lines.append(f"Tests: {len(tests)}, failed {len(failed)}")
        lines += [f"Failed: {t.get('name') or t.get('test') or '?'}" for t in failed[:10]]
        note = summary.get("note") or summary.get("error") or ""
        if note:
            lines.append(f"Note: {note}")
        if link:
            lines.append(f"Open: {link}")
        body = {"event": event, "event_label": EVENTS[event], "project": {"id": pid, "name": name},
                "title": title, "outcome": outcome, "status": status, "job": {"id": job.get("id"),
                "kind": job.get("kind"), "app": job.get("app"), "started_by": job.get("started_by")},
                "tests": len(tests), "failed": [str(t.get("name") or t.get("test") or "?") for t in failed],
                "note": note, "link": link, "at": time.time()}
        return subject, lines, body

    def job_link(self, job):
        """The portal's address of the job's page ("" when the platform's address is not set)."""
        base = self.chat.link_base() if self.chat else ""
        route = (self.chat.routes if self.chat else {}).get(job.get("kind")) or job_kinds.prefix(job.get("kind"))
        return f"{base}/{route}{part(job.get('id'))}" if base and route else ""

    def after_job(self, job):
        """A finish hook: the job's event to each channel its project says yes to, in the background."""
        event = self.event_of(job)
        if not event:
            return
        job = self.store.get_job(job["id"]) or job           # with the summary the other hooks wrote
        pid = job.get("project") or DEFAULT
        channels = [c for c in CHANNELS if self.allowed(pid, event, c)
                    and not (c == "chat" and event == "run")]  # run results to chat: PortalNotifications
        if not channels:
            return
        if self.background:
            threading.Thread(target=self.send, args=(pid, event, job, channels), daemon=True,
                             name=f"alert-{job['id']}").start()
        else:
            self.send(pid, event, job, channels)

    def send(self, pid, event, job, channels):
        """Sends the job's message to each channel; every outcome recorded, never raised."""
        subject, lines, body = self.message_of(job, event)
        for channel in channels:
            try:
                target = getattr(self, f"_send_{channel}")(pid, subject, lines, body)
                self._record(pid, event, channel, subject, job, target=target)
            except Exception as error:  # noqa: BLE001 - a message is never worth a lost job
                self._record(pid, event, channel, subject, job, error=f"{type(error).__name__}: {error}")

    def project_event(self, pid, event, subject, lines, body, job=None, people=()):
        """A message that is not a job's end to each channel the project said yes to for the event, and by email to
        `people` (addresses) whatever it chose, when the platform has a mail server. Every outcome recorded, never
        raised; returns how many sends were tried."""
        job = job or {"id": event}
        body = {"event": event, "event_label": EVENTS[event], **body, "at": time.time()}
        sends = [(c, getattr(self, f"_send_{c}")) for c in CHANNELS if self.allowed(pid, event, c)]
        people = [a for a in people or () if a and EMAIL.match(str(a))]
        if people and self.smtp_ready():
            sends.append(("email", lambda _pid, subj, text, _body: self.mail(people, subj, text)))
        for channel, send in sends:
            try:
                target = send(pid, subject, lines, body)
                self._record(pid, event, channel, subject, job, target=target)
            except Exception as error:  # noqa: BLE001 - a message is never worth a lost job
                self._record(pid, event, channel, subject, job, error=f"{type(error).__name__}: {error}")
        return len(sends)

    def platform_event(self, event, subject, lines, body):
        """A message that belongs to no job (a model service went away or came back, GAP-107) to every project that
        said yes to the event, on each channel it said yes to (project_event). Returns how many sends were tried."""
        pids = [p["id"] for p in self.projects.list()] if self.projects else [DEFAULT]
        return sum(self.project_event(pid, event, subject, lines, body, job={"id": "backend"}) for pid in pids)

    def test(self, pid, channel):
        """A test message to one of the project's channels (email or webhook) as saved: where it went, or an
        exception saying why not."""
        if channel not in ("email", "webhook"):
            raise ValueError({"channel": "email or webhook"})
        job = {"id": "test", "kind": "test", "title": "Test message", "project": pid, "status": "DONE"}
        subject, lines, body = self.message_of(job, "run")
        body["event"], body["test"] = "test", True
        return getattr(self, f"_send_{channel}")(pid, subject.replace("Run results", "Test message"), lines, body)

    def _record(self, pid, event, channel, subject, job, target="", error=""):
        line = {"at": time.time(), "project": pid, "event": event, "channel": channel, "title": subject,
                "job": job.get("id"), "sent": not error, "to": target, "error": error}
        with self.lock:
            data = self._read()
            data["sent"] = (data.get("sent") or [])[-(SENT_KEEP - 1):] + [line]
            write_json(self.file, data)
        ref = {"job": job.get("id"), "project": pid, "service": channel}
        if error:
            self.store.event("notify_failed", f"{CHANNELS[channel]}: {error}", severity="warn", ref=ref)
        else:
            self.store.event("notify_sent", f"{CHANNELS[channel]}: {subject}", ref=ref)

    # ---------------- the channels ----------------

    def _send_email(self, pid, subject, lines, body):
        to = (self._project(self._read(), pid).get("email") or {}).get("to") or []
        if not to:
            raise RuntimeError("the project has no email recipients")
        return self.mail(to, subject, lines)

    def mail(self, to, subject, lines):
        """An email through the platform's mail server (also a person's password reset link, auth.py); the
        addresses it went to, or an exception saying why not."""
        data = self._read()
        smtp = data.get("smtp") or {}
        if not self.smtp_ready(data):
            raise RuntimeError("no mail server is set (Administration › Notifications)")
        message = EmailMessage()
        message["Subject"], message["From"], message["To"] = subject, smtp["sender"], ", ".join(to)
        message.set_content("\n".join(lines) + "\n")
        port, security = int(smtp.get("port") or 587), smtp.get("security") or "starttls"
        cls = smtplib.SMTP_SSL if security == "ssl" else smtplib.SMTP
        extra = {"context": ssl.create_default_context()} if security == "ssl" else {}
        with cls(smtp["host"], port, timeout=TIMEOUT, **extra) as server:
            if security == "starttls":
                server.starttls(context=ssl.create_default_context())
            password = self._secrets().get("smtp_password")
            if smtp.get("username") and password:
                server.login(smtp["username"], password)
            server.send_message(message)
        return ", ".join(to)

    def _send_webhook(self, pid, subject, lines, body):
        from urllib.error import HTTPError
        from qeip.outbound import check_url, no_redirect_opener
        url =(self._project(self._read(), pid).get("webhook") or {}).get("url")
        if not url:
            raise RuntimeError("the project has no webhook address")
        check_url(url, https_only=True)                    # again at sending: the name may point elsewhere now
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "VALIQE-notifications"}
        secret = (self._secrets().get("webhook_secrets") or {}).get(pid)
        if secret:
            headers[SIGNATURE_HEADER] = signature(secret, raw)
        req = urlrequest.Request(url, data=raw, headers=headers, method="POST")
        try:                                               # a redirect is not followed: it would reach an unchecked address
            with no_redirect_opener().open(req, timeout=TIMEOUT) as answer:      # noqa: S310 - checked above
                if answer.status >= 300:
                    raise RuntimeError(f"the webhook answered {answer.status}")
        except HTTPError as error:
            if 300 <= error.code < 400:
                raise RuntimeError(f"the webhook answered a redirect ({error.code}); redirects are not followed") \
                    from None
            raise RuntimeError(f"the webhook answered {error.code}") from None
        return mask(url)

    def _send_chat(self, pid, subject, lines, body):
        if not self.chat:
            raise RuntimeError("Teams, Slack and Zoom are not available")
        report = self.chat.notice(pid, subject, lines)
        failed = [r for r in report if not r.get("sent")]
        if not report:
            raise RuntimeError("the project has no Teams, Slack or Zoom channels")
        if failed:
            raise RuntimeError("; ".join(f"{r.get('channel')}: {r.get('error')}" for r in failed))
        return ", ".join(r.get("channel") or "" for r in report)


__all__ = ["Alerts", "CHANNELS", "EVENTS", "SIGNATURE_HEADER", "signature"]
