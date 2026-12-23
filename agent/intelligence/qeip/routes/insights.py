"""
Routes: insights - application KPIs and the feed, the Command Center's alerts and activity, flakiness,
telemetry and reports.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

import re

from qeip.web import ApiError, Response
from qeip.routes.common import _errors, _int_arg, _kind_arg


def register_insights(k):
    """insights: application KPIs (4.6.1), intelligence feed (4.6.2)."""
    add, p = k.add, k.p

    # ---------------- insights: application KPIs (4.6.1), intelligence feed (4.6.2) ----------------

    def kpis(req, app):
        try:
            p.apps.raw_config(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        return p.insights.kpis(app)

    def feed(req):
        severity = req.arg("severity")
        if severity not in (None, "", "info", "warn", "error"):
            raise ApiError(400, "severity must be info, warn or error")
        before = req.arg("before")
        try:
            before = float(before) if before else None
        except ValueError:
            raise ApiError(400, "before must be a time")
        return p.insights.feed(app=req.arg("app") or None, severity=severity or None, kind=req.arg("kind") or None,
                               limit=_int_arg(req, "limit", 100, 1, 500), before=before)

    add("GET", "/api/kpis/{app}", kpis)
    add("GET", "/api/feed", feed)


def register_command_center(k):
    """Command Center: alerts (4.1.2), activity (4.1.3)."""
    p = k.p

    # ---------------- Command Center: alerts (4.1.2), activity (4.1.3) ----------------

    def alerts(req):
        severity = req.arg("severity")
        if severity not in (None, "", "warn", "error"):
            raise ApiError(400, "severity must be warn or error")
        return p.command_center.alerts(days=_int_arg(req, "days", p.settings.get("alerts.days"), 1, 365),
                                       severity=severity or None, app=req.arg("app") or None,
                                       cat=req.arg("category") or None, acknowledged=req.arg("acknowledged") == "1")

    def alerts_ack(req):
        body = req.json()
        try:
            return p.command_center.ack(body.get("ids"), undo=bool(body.get("undo")))
        except ValueError as exc:
            raise _errors(exc)

    def activity(req):
        kind = _kind_arg(req)
        status = req.arg("status")
        if status and status not in ("QUEUED", "RUNNING", "DONE", "FAILED", "CANCELLED"):
            raise ApiError(400, "unknown status")
        out = p.command_center.activity(days=_int_arg(req, "days", 7, 0, 3650), kind=kind,
                                        app=req.arg("app") or None, status=status or None,
                                        limit=_int_arg(req, "limit", 100, 1, 500))
        p.build_review.annotate(out["jobs"], req.arg("app") or None)    # a build is judged by its run
        return out

    k.share(activity=activity, alerts=alerts, alerts_ack=alerts_ack)


def register_execution(k):
    """Execution: flakiness (4.5.5); Insights: telemetry (4.6.5), reports (4.6.6)."""
    add, p = k.add, k.p
    _app_or_404 = k.later("_app_or_404")
    _submit_task = k.later("_submit_task")
    activity = k.later("activity")
    alerts = k.later("alerts")
    alerts_ack = k.later("alerts_ack")

    # ---------------- Execution: flakiness (4.5.5); Insights: telemetry (4.6.5), reports (4.6.6) ----------------

    def flaky(req):
        return p.flakiness.report(app=req.arg("app") or None)

    def flaky_quarantine(req, test):
        try:
            return {"ok": True, "quarantine": p.flakiness.quarantine(test, req.json().get("reason"))}
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except ValueError as exc:
            raise _errors(exc)

    def flaky_release(req, test):
        try:
            p.flakiness.release(test)
        except KeyError:
            raise ApiError(404, f"{test} is not in quarantine")
        return {"ok": True}

    def telemetry(req):
        mode = req.arg("mode") or "live"
        if mode not in ("live", "dry", "all"):
            raise ApiError(400, "mode must be live, dry or all")
        return p.telemetry.trends(app=req.arg("app") or None, days=_int_arg(req, "days", 30, 0, 3650),
                                  mode=None if mode == "all" else mode)

    def reports(req):
        return p.reports.reports(req.arg("app") or None)

    def report_write(req):
        body = req.json()
        app = body.get("app")
        _app_or_404(str(app or ""))
        # the HTML now; its PDF printed in the background (ARC-08): the reports list shows it once it is there
        later = {}
        path = p.reports.write_report(app, body.get("env") or "default",
                                      later=lambda work: later.update(task=_submit_task(req, "pdf", work,
                                                                                       f"Report PDF: {app}")))
        return {"ok": True, "name": path.name, "pdf_task": later.get("task")}

    def report_file(req, name):
        if not re.fullmatch(r"release-[\w.-]+\.(html|pdf)", name):
            raise ApiError(404, "no such report")
        # the request's project's own report, or an older one of its application; the check holds for every
        # project, with or without a workspace of its own (SEC-42, SEC-48)
        path, other = p.reports.report_path(name)
        if path is None and (other or (req.user and req.user.get("project") and
                                       not any(name.startswith(f"release-{app}-") for app in p.apps.names()))):
            raise ApiError(403, "that report is of another project's application", {"project": "other"})
        if path is None:
            raise ApiError(404, "no such report")
        pdf = name.endswith(".pdf")
        headers = {} if pdf else {"Content-Security-Policy": "sandbox"}
        if req.arg("download") == "1":
            headers["Content-Disposition"] = f'attachment; filename="{name}"'
        return Response(path.read_bytes(), content_type="application/pdf" if pdf else "text/html; charset=utf-8",
                        headers=headers)

    add("GET", "/api/flaky", flaky)
    def quarantine(req):
        owned = p.app_data.owned(req.arg("app"))
        return {t: q for t, q in p.flakiness.quarantined().items() if owned is None or t in owned}

    add("GET", "/api/quarantine", quarantine)
    add("POST", "/api/flaky/{test}/quarantine", flaky_quarantine)
    add("POST", "/api/flaky/{test}/release", flaky_release)
    add("GET", "/api/telemetry", telemetry)
    add("GET", "/api/reports", reports)
    add("POST", "/api/reports", report_write)
    add("GET", "/api/reports/{name}", report_file)

    add("GET", "/api/alerts", alerts)
    add("POST", "/api/alerts/ack", alerts_ack)
    add("GET", "/api/activity", activity)
