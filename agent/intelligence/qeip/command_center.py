"""
Command Center: cross-app alerts (4.1.2) and recent agent activity (4.1.3).

Alerts are the intelligence feed's warnings and errors of every application
(insights.py: failed jobs, tests that broke, KPIs that dropped, crawls with
fewer states, tests to rebuild, health checks with errors) plus the error
findings of each application's current crawl (crawl_health.py), from the
last alerts.days days. Each alert falls in one category; an acknowledged
alert (data/alerts_ack.json, audited) is hidden unless asked for.

Activity is the ledger's jobs of every kind and application: the latest
first, with totals per kind and per application for the period and the
jobs running now.

Usage:
    cc = CommandCenter(paths, settings, store, apps, insights, crawl_health)
    cc.alerts(severity="error"); cc.ack(["<id>"]); cc.activity(days=7)
"""

import hashlib
import threading
import time

from qeip import job_kinds, job_outcome
from qeip.app_data import FAILED_RESULTS
from qeip.config import read_json, write_json
from qeip.projects import AppRecords, current
from qeip.run_history import KINDS, RunHistory

DAY = 86400
CATEGORIES = [
    ("test", "Tests broke", ("test_broke", "needs_rebuild", "test_quarantined")),
    ("run", "Runs failed", ("run_finished", "scenario_run")),
    ("build", "Builds failed", ("build_finished", "scenario_built")),
    ("coverage", "KPIs dropped", ("kpi_change",)),
    ("crawl", "Crawl errors", ("crawl_finished", "crawl_change", "health_crawl", "crawl_health", "health_finished")),
    ("platform", "Platform", ()),
]
ACTIVITY_SCAN = 1000      # jobs read for the activity totals


def category(kind):
    for key, _, kinds in CATEGORIES:
        if kind in kinds:
            return key
    return "platform"


def is_failed_run(item):
    """A run that ended FAILED (its feed item is a warning)."""
    return item.get("kind") == "run_finished" and item.get("job_status") == "FAILED"


def resolved_by_later_pass(history, items):
    """ALR-C: the ids of the failed-run alerts whose failed tests all passed in a later run. Derived on every read from
    the run history (one shape for run, suite and scenario jobs), never stored: no second record beside the
    acknowledgements. A run that failed with no failed test of its own (setup, clean-up) stays open."""
    wanted = {i["job"]: i for i in items if i.get("job") and i.get("job_status") == "FAILED"
              and i.get("kind") in {f"{k}_finished" for k in KINDS}}
    if not wanted:
        return set()
    # job -> {key} that failed in it; key -> time of its last full pass. A key is one test of one application in one
    # project and mode: another project's (or application's) test of the same name never resolves it
    failed, passed = {}, {}
    for r in history.runs(mode=None):
        key = (r.get("project"), r.get("app"), r["test"], r["mode"])
        if r["job"] in wanted and r["result"] in FAILED_RESULTS:
            failed.setdefault(r["job"], {})[key] = r["at"]
        elif r["result"] == "PASS" and not r.get("ran_of"):
            passed[key] = max(passed.get(key, 0), r["at"])
    return {wanted[j]["id"] for j, tests in failed.items() if all(passed.get(k, 0) > at for k, at in tests.items())}


def alert_id(item):
    raw = f"{item.get('kind')}|{item.get('app')}|{round(item.get('ts') or 0, 3)}|{item.get('title')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class CommandCenter:
    def __init__(self, paths, settings, store, apps, insights, crawl_health):
        self.paths, self.settings, self.store = paths, settings, store
        self.apps, self.insights, self.crawl_health = apps, insights, crawl_health
        self.ack_file = paths.data / "alerts_ack.json"
        self.records = AppRecords(paths.data)     # the platform files them by project (SEC-42)
        self._lock = threading.Lock()

    # ============================================================
    # Alerts (4.1.2)
    # ============================================================

    def _acks(self):
        return read_json(self.ack_file, {}) or {}

    def _ack_of(self, acks, item):
        """The request's project's acknowledgement of an alert: "<project>:<id>", else one from before projects
        kept by its id alone, when the project owns the alert's application (SEC-42). An undone one: None."""
        ack = self.records.pick(acks, item.get("app"), item["id"])
        return None if not isinstance(ack, dict) or ack.get("undone") else ack

    def alerts(self, days=None, severity=None, app=None, cat=None, acknowledged=False):
        days = days or self.settings.get("alerts.days")
        since = time.time() - days * DAY
        feed = self.insights.feed(app=app, severity="warn", limit=5000)["items"]
        items = [dict(i) for i in feed if (i.get("ts") or 0) >= since]
        preparing = []
        for a in ([app] if app else self.apps.names()):
            items += self.crawl_health.alerts(a, since)
            if self.crawl_health.index_state(a):
                preparing.append(a)
        # one alert per job (ALR-B): a crawl that ended with unfinished pages is not alerted twice when its crawl health
        # already raised an error for that crawl's output
        raised = {(i.get("app"), i.get("crawl_out")) for i in items if i.get("kind") == "health_crawl"}
        items = [i for i in items if not (i.get("job_warning") and (i.get("app"), self._out_id(i.get("out"))) in raised)]
        acks = self._acks()
        for i in items:
            i["id"] = alert_id(i)
            i["category"] = category(i["kind"])
            i["ack"] = self._ack_of(acks, i)
        # the platform's one run history (set on insights), else one of our own (a command center built alone)
        resolved = resolved_by_later_pass(getattr(self.insights, "run_history", None) or RunHistory(self.store, None),
                                          items)
        for i in items:
            i["resolved"] = i["id"] in resolved      # hidden like an acknowledged alert, shown marked when asked for
        if app:
            items = [i for i in items if i.get("app") in (app, None)]
        counts = {"error": 0, "warn": 0, "acknowledged": 0}
        by_app, by_cat = {}, {}
        for i in items:
            if i["ack"] or i["resolved"]:
                counts["acknowledged"] += 1
                continue
            counts[i["severity"]] = counts.get(i["severity"], 0) + 1
            row = by_app.setdefault(i.get("app") or "", {"app": i.get("app"), "error": 0, "warn": 0, "last": 0})
            row[i["severity"]] = row.get(i["severity"], 0) + 1
            row["last"] = max(row["last"], i.get("ts") or 0)
            by_cat[i["category"]] = by_cat.get(i["category"], 0) + 1
        # "Errors only" also counts and shows failed runs. A failed run stays a warning (severity, the menu badge and
        # the notifications are unchanged: counting it there would raise the notification volume).
        failed_runs = sum(1 for i in items if not i["ack"] and not i["resolved"] and is_failed_run(i))
        counts["errors_shown"] = counts["error"] + (failed_runs if severity == "error" else 0)
        shown = [i for i in items if acknowledged or not (i["ack"] or i["resolved"])]
        if severity == "error":
            shown = [i for i in shown if i["severity"] == "error" or is_failed_run(i)]
        if cat:
            shown = [i for i in shown if i["category"] == cat]
        shown.sort(key=lambda i: (i.get("ts") or 0), reverse=True)
        return {"days": days, "since": since, "items": shown, "counts": counts,
                "apps": sorted(by_app.values(), key=lambda r: (-r["error"], -r["warn"], r["app"] or "")),
                "categories": [{"key": k, "label": l, "count": by_cat.get(k, 0)} for k, l, _ in CATEGORIES],
                "preparing": preparing}

    def _out_id(self, out):
        """A crawl job's output folder as the crawl health names a source (the folder relative to the repository)."""
        return self.paths.rel(self.paths.resolve(out)).replace("\\", "/") if out else None

    def ack(self, ids, undo=False, actor="local"):
        ids = [i for i in ids or [] if isinstance(i, str) and len(i) <= 32]
        if not ids:
            raise ValueError({"ids": "name at least one alert"})
        with self._lock:
            acks = self._acks()
            scoped = self.records.project() is not None
            for i in ids:
                key = self.records.key(None, i)          # the request's project's (SEC-42)
                if undo and scoped:
                    # kept as undone, so an older acknowledgement of the same alert no longer counts either
                    acks[key] = {"at": time.time(), "by": actor, "undone": True}
                elif undo:
                    acks.pop(key, None)
                else:
                    acks[key] = {"at": time.time(), "by": actor}
            # acknowledgements older than a year can no longer match a listed alert
            cutoff = time.time() - 365 * DAY
            acks = {k: v for k, v in acks.items() if (v.get("at") or 0) >= cutoff}
            write_json(self.ack_file, acks)
        self.store.audit("alerts_unacknowledged" if undo else "alerts_acknowledged", "alerts",
                         after={"ids": ids}, actor=actor)
        return {"ok": True, "count": len(ids)}

    def badge(self):
        """Unacknowledged error alerts, for the menu."""
        try:
            return self.alerts()["counts"]["error"]
        except Exception:      # the badge must never break the page
            return None

    # ============================================================
    # Activity (4.1.3)
    # ============================================================

    def activity(self, days=7, kind=None, app=None, status=None, limit=100):
        since = time.time() - days * DAY if days else 0
        # every kind of the period is counted, so the screen's filter lists each kind the server returned (ACT-A)
        everything = [j for j in self.store.list_jobs(app=app, limit=ACTIVITY_SCAN, project=current())
                      if (j.get("created_at") or 0) >= since]
        jobs = [j for j in everything if not kind or j["kind"] == kind]
        actors = {}
        for row in self.store.rows("audit", {"action": "job_started"}, order="id desc", limit=ACTIVITY_SCAN):
            actors.setdefault(row.get("target"), row.get("actor"))
        per_kind, per_app = {}, {}
        for j in everything:
            k = per_kind.setdefault(j["kind"], {"kind": j["kind"], "total": 0, "DONE": 0, "FAILED": 0, "CANCELLED": 0,
                                                 "RUNNING": 0, "QUEUED": 0, "seconds": 0.0, "timed": 0})
            k["total"] += 1
            k[j["status"]] = k.get(j["status"], 0) + 1
            if j.get("started_at") and j.get("ended_at"):
                k["seconds"] += j["ended_at"] - j["started_at"]
                k["timed"] += 1
            if kind and j["kind"] != kind:
                continue
            a = per_app.setdefault(j.get("app") or "", {"app": j.get("app"), "total": 0, "failed": 0, "last": 0})
            a["total"] += 1
            a["failed"] += 1 if j["status"] == "FAILED" else 0
            a["last"] = max(a["last"], j.get("created_at") or 0)
        for k in per_kind.values():
            k["word"] = job_kinds.word(k["kind"])
            k["avg_seconds"] = round(k.pop("seconds") / k["timed"], 1) if k["timed"] else None
            k.pop("timed")
        # "Running now": every queued and running job, read by status whatever its age or the period (NEW-214),
        # newest first like the list; the period's copy of a job is the one shown, so both read the same
        seen = {j["id"]: j for j in jobs}
        running = [seen.get(j["id"], j) for j in reversed(self.store.active_jobs(kind=kind, app=app, project=current()))]
        missing = [j["id"] for j in running if j["id"] not in actors]
        if missing:     # who started a job older than the audit rows read above
            for row in self.store.rows("audit", {"action": "job_started", "target": missing}, limit=len(missing) * 2):
                actors.setdefault(row.get("target"), row.get("actor"))
        for j in {id(j): j for j in jobs + running}.values():   # every job, listed or in "Running now"
            j["actor"] = actors.get(j["id"])
            j["warning"] = (job_outcome.crawl_warning(j) or {}).get("text")
            j["kind_word"] = job_kinds.word(j["kind"])
            j["link"] = job_kinds.link(j["kind"], j["id"])
            j.pop("command", None)
        listed = [j for j in jobs if not status or j["status"] == status]
        return {"days": days, "since": since, "jobs": listed[:limit], "more": len(listed) > limit,
                "running": running,
                "kinds": sorted(per_kind.values(), key=lambda k: -k["total"]),
                "apps": sorted(per_app.values(), key=lambda a: -a["total"]),
                "total": len(jobs)}
