"""
The portal's execution results to Microsoft Teams, Slack and Zoom (the notify package, its own repository): each
project's channels, else the platform's default channels, are sent a message when a run ends, by the rule each
channel has (every run, failures only, failures and the first pass after one).

Results sent (job kind -> the channel's result kind, as the message names it):
    e2e       scenario   Scenario run     a scenario of the project's scenario folder (Automation Scenario Builder)
    suite     suite      Suite run        tests of a framework (Execution › Suite runs, schedules)
    run       test       Test run         generated tests run by the pipeline (Execution › Runs, schedules)
    scenario  test       Script run       a single-framework script's run

The channels and their secrets (webhook URLs, Zoom tokens) are kept in data/notifications.json (out of git); screens
see a URL's host and last characters only. A message is sent after the run's results are read (the other finish
hooks), in the background: a slow or failing service never holds up the jobs. What was sent shows on the
Notifications tab and in the feed (events notify_sent / notify_failed). Without notify installed in the portal's
Python, nothing is sent and the screens say how to install it.

Usage (api.Platform):
    platform.notifications = PortalNotifications(paths, settings, store, projects)
    runner.add_finish_hook("suite", platform.notifications.after_job)      # after the hooks that read the results
"""

import json
import threading
from pathlib import Path

from qeip import job_kinds, job_outcome
from qeip.projects import DEFAULT
from qeip.links import part

try:
    from notify import ChannelStore, Item, NotifyError, RunResult, sample, send
except ImportError:                      # the notify repository is not installed in this Python
    ChannelStore = RunResult = sample = send = None
    NotifyError = RuntimeError

    class Item:                          # scenario_steps still reads a run without it
        def __init__(self, **kw):
            self.__dict__.update(kw)

INSTALL = ("The notify package is not installed in this Python: install it with "
           "pip install -e <the notify repository>, then restart.")

# the job kinds a message can be sent for: the result's kind; the word and the screen are the job-kind table's
KINDS = {k: (result, job_kinds.word(k)) for k, result in (("e2e", "scenario"), ("suite", "suite"), ("run", "test"),
                                                           ("scenario", "test"))}
ROUTES = {k: job_kinds.prefix(k) for k in KINDS}
PORTAL_RESULTS = ("scenario", "suite", "test")
DEFAULT_SCOPE = "*"


def scenario_steps(results):
    """The steps of a scenario run (its run.json): each with its framework, status and why it failed; steps left out
    of the run (commented out, before the start step) are not listed."""
    try:
        data = json.loads((Path(results or "") / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = []
    for row in data.get("rows", []):
        for number, step in enumerate(row.get("steps", []), 1):
            if step.get("status") == "SKIPPED":
                continue
            items.append(Item(name=step.get("title") or step.get("id") or f"step {number}",
                              status=str(step.get("status") or ""), message=str(step.get("reason") or ""),
                              seconds=step.get("seconds"), group=str(step.get("framework") or "")))
    return items


class PortalNotifications:
    def __init__(self, paths, settings, store, projects, poster=None, background=True):
        self.paths, self.settings, self.store, self.projects = paths, settings, store, projects
        self.channels = ChannelStore(paths.data / "notifications.json") if ChannelStore else None
        self.poster = poster
        self.background = background
        # what the edition's page shows (qeip/editions.py): the screen a message links to, per job kind, the results
        # a channel can be sent, and the words of the link
        self.routes = dict(ROUTES)
        self.results = PORTAL_RESULTS
        self.open_label = "Open in the QE portal"
        # the project whose sent list the default channels' screen shows (an edition with one project: it has no
        # project screen, and its runs are sent for that project, not for the "*" scope)
        self.sent_scope = None
        # each project's yes / no per event and channel (qeip/alerts.py): run results go to chat only on its yes
        self.alerts = None

    # ---------------- what a job's message says ----------------

    def link_default(self):
        return f"http://127.0.0.1:{getattr(self, 'port', None) or self.settings.get('server.port') or 8765}"

    def link_base(self):
        return (self.channels.link_base() if self.channels else "") or self.link_default()

    def project_name(self, scope):
        project = self.projects.get(scope)
        return project["name"] if project else scope

    def result_of(self, job):
        """(RunResult, result kind) of a finished job of a kind in KINDS."""
        kind, label = KINDS[job["kind"]]
        params = job.get("params") or {}
        summary = job.get("summary") or {}
        scope = job.get("project") or DEFAULT
        items, facts, status, message = [], {}, "", summary.get("note") or ""
        if job["kind"] == "e2e":
            title = params.get("e2e_scenario") or job.get("title") or "Scenario"
            items = scenario_steps(params.get("results"))
            status = summary.get("status") or ""
            first = summary.get("first_failure") or {}
            if first.get("no"):             # what failed, in words, at the top of the message (UX-19)
                message = f"Step {first['no']} {first.get('title') or first.get('step')} failed: {first.get('reason')}"
            if params.get("mode") == "dry":
                facts["Mode"] = "Dry run (nothing was done in the applications)"
        else:
            title = params.get("scenario") or job.get("title") or job["kind"]
            for t in summary.get("tests") or []:
                failure = t.get("run_failure") or {}
                items.append(Item(name=str(t.get("name") or t.get("test") or "?"),
                                  status=str(t.get("run") or t.get("status") or ""),
                                  message=str(t.get("message") or t.get("error") or failure.get("message") or ""),
                                  seconds=t.get("seconds"), group=str(t.get("suite") or "")))
            if params.get("framework"):
                facts["Framework"] = params["framework"]
        if job_outcome.stopped(job):
            status = "STOPPED"
        elif job.get("status") == "FAILED" and not items:
            status = "ERROR"
            message = message or "The run failed before any result was written: see the job's log."
        if job.get("app"):
            facts["Application"] = job["app"]
        started, ended = job.get("started_at"), job.get("ended_at")
        return RunResult(title=title, kind=label, status=status, items=items, project=self.project_name(scope),
                         started=started, seconds=(ended - started) if started and ended else None,
                         by=job.get("started_by") or "", environment=job.get("env") or params.get("env") or "",
                         message=message, facts=facts, key=f"{scope}|{job['kind']}|{title}",
                         links=[(self.open_label, f"{self.link_base()}/{self.routes[job['kind']]}{part(job['id'])}")]), kind

    # ---------------- sending ----------------

    def after_job(self, job):
        """A finish hook: the job's message to its project's channels (in the background)."""
        if self.channels is None or job.get("kind") not in KINDS:
            return
        scope = job.get("project") or DEFAULT
        if not self.channels.channels(scope):
            return
        if self.alerts is not None and not self.alerts.allowed(scope, "run", "chat"):
            return                                            # the project said no to run results in chat
        job = self.store.get_job(job["id"]) or job          # with the summary the other hooks wrote
        result, kind = self.result_of(job)
        if self.background:
            threading.Thread(target=self._send, args=(scope, result, kind, job["id"]), daemon=True,
                             name=f"notify-{job['id']}").start()
        else:
            self._send(scope, result, kind, job["id"])

    def _send(self, scope, result, kind, job_id):
        try:
            report = self.channels.notify(scope, result, kind, *([self.poster] if self.poster else []))
        except Exception as error:  # noqa: BLE001 - a message is never worth a lost job
            report = [{"channel": "?", "sent": False, "error": f"{type(error).__name__}: {error}"}]
        for line in report:
            ref = {"job": job_id, "project": scope, "service": line.get("service")}
            if line["sent"]:
                self.store.event("notify_sent", f"{line['channel']}: {result.title} {result.outcome()}", ref=ref)
            elif line.get("error"):
                self.store.event("notify_failed", f"{line['channel']}: {line['error']}", severity="warn", ref=ref)

    def notice(self, scope, title, lines):
        """A short notice (a failed build or crawl, qeip/alerts.py) to the scope's enabled channels: one line per
        channel {channel, service, sent, error}; [] without channels or the notify package."""
        if self.channels is None:
            return []
        from notify.channels import send_notice
        report = []
        for channel in self.channels.channels(scope):
            if not channel.enabled:
                continue
            try:
                send_notice(channel, title, lines, *([self.poster] if self.poster else []))
                report.append({"channel": channel.name, "service": channel.service, "sent": True})
            except Exception as error:  # noqa: BLE001 - recorded by the caller
                report.append({"channel": channel.name, "service": channel.service, "sent": False,
                               "error": f"{type(error).__name__}: {error}"})
        return report

    # ---------------- the Notifications screens ----------------

    def view(self, scope):
        if self.channels is None:
            return {"missing": INSTALL, "channels": [], "default": None, "sent": [], "link_base": "",
                    "link_default": self.link_default(), "options": {"service": {}, "when": {}, "results": {}, "token": []}}
        out = self.channels.view(scope)
        if self.sent_scope and scope == DEFAULT_SCOPE:
            out["sent"] = self.channels.view(self.sent_scope)["sent"]
        out["options"]["results"] = {k: v for k, v in out["options"]["results"].items() if k in self.results}
        out["link_default"] = self.link_default()
        return out

    def save(self, scope, channels, link_base=None):
        if self.channels is None:
            raise ValueError({"notify": INSTALL})
        for channel in channels or []:
            url = str((channel or {}).get("url") or "")
            if url and not url.startswith("${"):             # a ${env:...} reference is a name, not an address
                self._check(url)
        return self.channels.save(scope, channels, link_base)

    @staticmethod
    def _check(url):
        from qeip.outbound import check_url
        try:
            check_url(url, https_only=True)
        except ValueError as exc:
            raise ValueError({"url": str(exc)})

    def test(self, scope, body):
        """A test message to a saved channel ({"id"}) or to one not saved yet ({"service", "url", "token"}): the
        HTTP status, or NotifyError / KeyError / ValueError."""
        if self.channels is None:
            raise ValueError({"notify": INSTALL})
        from notify import channel_of
        if body.get("url"):
            self._check(body["url"])
            channel = channel_of({"service": body.get("service") or "teams", "name": "test", "url": body["url"],
                                  "token": body.get("token") or ""}, env={})
        else:
            channel = self.channels.own(scope, body.get("id"))
        result = sample(project=self.project_name(scope) if scope != DEFAULT_SCOPE else "")
        result.links = [("Open the QE portal", self.link_base() + "/")]
        return send(channel, result, poster=self.poster) if self.poster else send(channel, result)


__all__ = ["PortalNotifications", "NotifyError", "KINDS"]
