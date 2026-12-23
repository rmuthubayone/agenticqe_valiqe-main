"""
Routes: administration - agents, models, settings, the audit ledger, exports and background tasks.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

import calendar
import json
import time

from qeip import audit_feed, server_zone
from qeip.store import ALL_PROJECTS
from qeip.auth import COOKIE, PROJECT
from qeip.config import DAYS, SCHEDULE_FIELDS, SETTINGS_FIELDS
from qeip.projects import DEFAULT, current as current_project
from qeip.readiness import model_installed
from qeip.tasks import TaskBusy
from qeip.web import ApiError, Response
from qeip.routes.common import _errors, _int_arg, _platform_admin


def ollama_status(*args, **kwargs):
    """qeip.readiness.ollama_status, looked up on qeip.api at each call: tests patch it there."""
    from qeip import api
    return api.ollama_status(*args, **kwargs)


def register_agents(k):
    """agents."""
    add, p = k.add, k.p

    # ---------------- agents ----------------

    def agents_get(req):
        routing = p.model_routing.describe()
        agents = p.agent_cfg.describe()
        for agent in agents:
            agent["backend"] = p.model_routing.agent_backend(agent["id"], routing)
        return {"agents": agents, "routing": routing, "selfheal_default": p.settings.get("selfheal.enabled") is not False,
                "cache_key": p.agent_cfg.cache_key(),
                "last_build_cache_key": p.last_cache_key()}

    def agents_put(req, agent_id):
        body = req.json()
        changes = body.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise ApiError(400, "send {changes: {param: value | null}}")
        try:
            before, after = p.agent_cfg.save(agent_id, changes)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("config_saved", f"agent:{agent_id}", before=before, after=after)
        p.store.event("config_saved", f"agent settings saved: {agent_id}",
                      ref={"keys": sorted(after)})
        return {"ok": True, "agents": p.agent_cfg.describe()}

    add("GET", "/api/agents", agents_get)
    add("PUT", "/api/agents/{agent_id}", agents_put)


def register_models(k):
    """models."""
    add, p = k.add, k.p

    # ---------------- models ----------------

    def models(req):
        planner = p.agent_cfg.effective("planner")
        status = ollama_status(planner.get("OLLAMA_URL"))
        routing = p.model_routing.describe()
        for row in routing["activities"]:
            row["installed"] = (model_installed(row["local_model"], status["installed"])
                                if status["reachable"] and row["local_model"] else None)
        probes = p.store.list_jobs(kind="check", limit=10, project=ALL_PROJECTS)
        return {"ollama": status, "routing": routing, "probes": probes,
                "note": "Values in effect for the next job: agent/model_config.json for the choice of "
                        "local model or Claude, and each row's source for its local model."}

    def model_test(req):
        body = req.json()
        installed = ollama_status(p.agent_cfg.effective("planner").get("OLLAMA_URL"))
        model = body.get("model")
        if not installed["reachable"]:
            raise ApiError(409, "Ollama is not reachable")
        if not isinstance(model, str) or not model_installed(model, installed["installed"]):
            raise ApiError(400, "pick an installed model")
        if any(m["embedding"] for m in installed["installed"] if m["name"] in (model, f"{model}:latest")):
            raise ApiError(400, f"{model} is an embedding model: it does not generate, so it has no latency test")
        url = installed["base"] + "/api/generate"
        return {"jobs": [p.submit_model_probe(model, url)]}

    add("GET", "/api/models", models)
    add("POST", "/api/models/test", model_test)


def register_settings(k):
    """settings."""
    add, p = k.add, k.p

    # ---------------- settings ----------------

    ACTIVE_FRAMEWORK = "frameworks.active"
    SET_IN_FRAMEWORKS = "set in Administration › Frameworks"      # FW-C: the one place that sets it, with a check

    def settings_get(req):
        # the active framework is shown here, not typed: Administration > Frameworks sets it (with a check it exists)
        fields = [{**f, "readonly": True, "help": "The framework the keyword catalog and the scenario builder work on: "
                                      + SET_IN_FRAMEWORKS}
                  if f["key"] == ACTIVE_FRAMEWORK else f for f in SETTINGS_FIELDS]
        return {"fields": fields, "values": p.settings.values(),
                "schedules": p.settings.schedules(ALL_PROJECTS), "schedule_fields": SCHEDULE_FIELDS,
                "days": DAYS, "paths": {"repo": str(p.paths.repo),
                                        "platform": p.paths.rel(p.paths.platform),
                                        "data": p.paths.rel(p.paths.data)}}

    def choices(req):
        """The live lists the settings forms and the schedule editor offer in selects (SET-C): the applications
        (the request's project's; a platform administrator may name ?project=), each one's environments, and the
        local models installed. Models: [] when the model server is not reachable (the form then takes text)."""
        project = req.arg("project", None) if _platform_admin(req) else None
        mark = PROJECT.set(project) if project and p.projects.get(project) else None
        try:
            names = p.apps.names(everything=_platform_admin(req) and not project)
            envs = {n: [e["name"] for e in p.apps.environments(n)] for n in names}
        finally:
            if mark is not None:
                PROJECT.reset(mark)
        status = ollama_status(p.agent_cfg.effective("planner").get("OLLAMA_URL"))
        models = sorted(m["name"] for m in status["installed"] if not m["embedding"])
        return {"apps": names, "environments": envs, "models": models}

    add("GET", "/api/choices", choices)

    def check_schedules(items, pid=None):
        """A schedule is checked when it is saved, not when it fires (SET-C): its job, its project, its application
        in that project and its environment of that application. pid: the project whose list this is (its own
        rows); None: each row names its project. ValueError: {"<row>.<field>": plain message naming the value}."""
        kinds = next(f["choices"] for f in SCHEDULE_FIELDS if f["key"] == "kind")   # the form's own (BUG-23)
        errors = {}
        for i, item in enumerate(items if isinstance(items, list) else []):
            if not isinstance(item, dict):
                continue
            if item.get("kind") not in (None, *kinds):
                errors[f"{i}.kind"] = f"kind must be one of {', '.join(kinds)}"
            project = pid or item.get("project") or None
            who = f"schedule {item['name']!r}: " if item.get("name") else ""
            if project and not p.projects.get(project):
                errors[f"{i}.project"] = f"{who}there is no project {project!r}"
                continue
            mark = PROJECT.set(project)        # the project's own applications and environments, as a run sees them
            try:
                names = p.apps.names()
                app, env = item.get("app"), item.get("env")
                if app and app not in names:
                    where = f"project {project!r}" if project else "VALIQE"
                    errors[f"{i}.app"] = f"{who}there is no application {app!r} in {where}"
                    continue
                app = app or p.settings.get("defaults.app") or None
                if env and (app or names):
                    known = ({e["name"] for e in p.apps.environments(app)} if app and app in names
                             else {e["name"] for n in names for e in p.apps.environments(n)})
                    if env not in known:
                        errors[f"{i}.env"] = f"{who}there is no environment {env!r}" + (f" in application {app!r}" if app in names else "")
            finally:
                PROJECT.reset(mark)
        if errors:
            raise ValueError(errors)

    def settings_put(req):
        body = req.json()
        try:
            if "changes" in body:
                given = body["changes"] if isinstance(body["changes"], dict) else {}
                if ACTIVE_FRAMEWORK in given and (given[ACTIVE_FRAMEWORK] or "") != (p.settings.get(ACTIVE_FRAMEWORK) or ""):
                    raise ApiError(400, "validation failed", {f"changes.{ACTIVE_FRAMEWORK}": SET_IN_FRAMEWORKS})
                folder = str(given.get("scenario.project") or "").strip()
                if folder and folder != (p.settings.get("scenario.project") or "").strip():
                    shared = p.e2e.refused_folder(DEFAULT, folder)   # the platform's folder is Default's (SEC-43)
                    if shared:
                        raise ApiError(400, "validation failed", {"changes.scenario.project": shared})
                before, after = p.settings.save(body["changes"])
                p.store.audit("config_saved", "settings", before=before, after=after)
            if "schedules" in body:
                check_schedules(body["schedules"])
                before, after = p.settings.save_schedules(body["schedules"])
                p.store.audit("config_saved", "schedules", before={"schedules": before},
                              after={"schedules": after})
        except ValueError as exc:
            raise _errors(exc)
        return settings_get(req)

    add("GET", "/api/settings", settings_get)
    add("PUT", "/api/settings", settings_put)

    # ---------------- a project's schedules and its deploy webhook (GAP-19, qeip/scheduler.py) ----------------

    def project_or_404(pid):
        if not p.projects.get(pid):
            raise ApiError(404, f"no project {pid}")
        return pid

    def schedules_get(req, pid):
        project_or_404(pid)
        return {"schedules": p.settings.schedules(pid), "days": DAYS,
                "schedule_fields": [f for f in SCHEDULE_FIELDS if f["key"] != "project"],
                "deploy_hook": {"token": p.scheduler.hooks.has(pid), "path": f"/api/deploy-hook/{pid}"}}

    def schedules_put(req, pid):
        project_or_404(pid)
        items = req.json().get("schedules")
        try:
            check_schedules(items, pid)
            before, after = p.settings.save_project_schedules(pid, items)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("config_saved", f"schedules of {pid}", before={"schedules": before},
                      after={"schedules": after})
        return schedules_get(req, pid)

    def deploy_token_new(req, pid):
        project_or_404(pid)
        token = p.scheduler.hooks.new_token(pid)
        p.store.audit("deploy_token_made", pid)
        return {**schedules_get(req, pid), "new_token": token}

    def deploy_token_remove(req, pid):
        project_or_404(pid)
        p.scheduler.hooks.remove(pid)
        p.store.audit("deploy_token_removed", pid)
        return schedules_get(req, pid)

    def deploy_hook(req, pid):
        """A deployment pipeline: starts the project's "after deploy" schedules (or the one named)."""
        from qeip.web import bearer_token
        token = bearer_token(req.headers)
        actor = "deploy webhook"
        if not p.scheduler.hooks.ok(pid, token):
            # or a person's access token for this project that may start runs (GAP-16)
            on = p.auth.enabled() and bool(token)
            user = p.auth.token_context(token, pid) if on else None
            if not user or "exec.run" not in user["perms"]:
                # a token that is valid (another project's, or without "Start runs") is not allowed (403); one
                # missing, unknown, expired or revoked is no sign-in at all (401) (GAP-40)
                row = p.auth.tokens.find(token) if on and p.auth.tokens is not None else None
                if user or p.scheduler.hooks.any_ok(token) or (row is not None and row["project"] != pid):
                    raise ApiError(403, "this token may not start this project's runs after a deployment")
                raise ApiError(401, "a valid bearer token for this project is needed")
            actor = f"{user['name']} (access token {user['token']['name']})"
        body = req.json()
        name = body.get("schedule") if isinstance(body, dict) else None
        try:
            jobs = p.scheduler.deploy_jobs(pid, name=str(name) if name else None)
        except KeyError:
            raise ApiError(404, "no enabled after-deploy schedule with that name in this project")
        started = list(jobs)
        p.store.audit("deploy_hook_called", pid, after={"started": started}, actor=actor)
        return {"started": started, "jobs": jobs}

    if hasattr(k.router, "allow_bearer"):      # the pipeline's token stands in for the pages' mark, here only
        k.router.allow_bearer("/api/deploy-hook/", lambda token: p.scheduler.hooks.any_ok(token), only=True)
    add("GET", "/api/projects/{pid}/schedules", schedules_get)
    add("PUT", "/api/projects/{pid}/schedules", schedules_put)
    add("POST", "/api/projects/{pid}/schedules/deploy-token", deploy_token_new)
    add("POST", "/api/projects/{pid}/schedules/deploy-token/remove", deploy_token_remove)
    add("POST", "/api/deploy-hook/{pid}", deploy_hook)

    # ---------------- model use and limits per project (GAP-24, qeip/usage.py) ----------------

    def _days(req):
        return _int_arg(req, "days", 30, 0, 3650)

    def usage_project(req, pid):
        project_or_404(pid)
        return p.usage.usage(pid, _days(req))

    def usage_all(req):
        return {"projects": p.usage.all(_days(req)), "days": _days(req), "claude_limit": p.usage.claude_limit()}

    def quota_put(req, pid):
        project_or_404(pid)
        try:
            before = p.usage.limits(pid)
            after = p.usage.set_quota(pid, req.json())
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("quota_saved", pid, before=before, after=after)
        return {"ok": True, "quota": p.usage.status(pid)}

    def quota_lift(req, pid):
        project_or_404(pid)
        user = getattr(req, "user", None)
        who = user["name"] if user else "local"
        if user and not user.get("platform_admin") and not p.settings.get("usage.project_admins_lift"):
            raise ApiError(403, "only a platform administrator can lift a project's limit "
                                "(Administration > Settings > Usage lets project administrators do it)")
        status = p.usage.lift(pid, who)
        p.store.audit("quota_lifted", pid, after={"month": status["month"], "by": who})
        return {"ok": True, "quota": status}

    def quota_unlift(req, pid):
        project_or_404(pid)
        p.store.audit("quota_restored", pid)
        return {"ok": True, "quota": p.usage.unlift(pid)}

    def claude_limit_clear(req):
        """DEC-33: forget the Claude plan limit the platform remembers (platform administrators, /api/usage*)."""
        user = getattr(req, "user", None)
        who = user["name"] if user else "local"
        held = p.usage.claude_limit()
        had = p.usage.clear_claude_limit()
        p.store.audit("claude_limit_cleared", "platform", before=held, after={"by": who})
        return {"ok": True, "cleared": had}

    add("GET", "/api/projects/{pid}/usage", usage_project)
    add("POST", "/api/usage/claude-limit/clear", claude_limit_clear)
    add("GET", "/api/usage", usage_all)
    add("PUT", "/api/projects/{pid}/quota", quota_put)
    add("POST", "/api/projects/{pid}/quota/lift", quota_lift)
    add("POST", "/api/projects/{pid}/quota/unlift", quota_unlift)

    def request_load(req):
        """Requests per person per minute against the request limit (request_load.py): platform administrators."""
        return p.request_load.report(_int_arg(req, "days", 7, 1, 3650))

    add("GET", "/api/request-load", request_load)

    def storage_get(req):
        return p.housekeeping.usage()

    def storage_clean(req):
        report = p.housekeeping.clean()
        p.store.audit("cleanup", "data", after={"removed": report["removed"], "freed": report["freed"]})
        return {**p.housekeeping.usage(), "report": report}

    # the keywords of the active framework, or (?framework=<name>) of another: a script's own
    add("GET", "/api/keywords", lambda req: p.framework_catalog(req.arg("framework")).catalog())

    k.share(storage_clean=storage_clean, storage_get=storage_get)


def register_audit(k):
    """audit / ledger."""
    add, router, p = k.add, k.router, k.p
    refused = k.later("refused")

    # ---------------- audit / ledger ----------------

    def _day(req, name, end=False):
        """?since= / ?until= as a time in seconds, or a day (YYYY-MM-DD, UTC; the end of a day: the next midnight)."""
        raw = req.arg(name)
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            pass
        try:
            return calendar.timegm(time.strptime(raw, "%Y-%m-%d")) + (86400 if end else 0)
        except ValueError:
            raise ApiError(400, f"{name} must be a time or a day (YYYY-MM-DD)")

    def _audit_filters(req):
        kind = req.arg("kind") or ""
        if kind and kind not in audit_feed.LEGACY and kind not in audit_feed.GROUPS:
            raise ApiError(400, "kind must be one of " + ", ".join(audit_feed.GROUPS))
        return dict(kind=kind, q=(req.arg("q") or "").strip(), project=req.arg("project") or "",
                    actor=req.arg("actor") or "", since=_day(req, "since"), until=_day(req, "until", True))

    def audit(req):
        """The merged view, newest first, paged in SQL (qeip.audit_feed): ?kind= a group (settings, people, work,
        jobs, platform), ?q= text, ?project=, ?actor=, ?since= and ?until= (time or YYYY-MM-DD), ?limit= (up to 500)
        and ?offset=. Without ?offset= the answer is the rows' list (as before); with it, {rows, total, ...}."""
        filters = _audit_filters(req)
        limit = _int_arg(req, "limit", 200, 1, audit_feed.PAGE_MAX)
        offset = _int_arg(req, "offset", 0)
        page = audit_feed.feed(p.store, limit=limit, offset=offset, **filters)
        if req.arg("offset") is None:
            return page["rows"]
        page["groups"] = audit_feed.GROUP_NAMES
        return page

    add("GET", "/api/audit", audit)

    def audit_verify(req):
        """Whether any audit record was changed or removed out of turn (the chain of records). Only the records after
        the last verified checkpoint are read; ?full=1 reads them all (DEC-36)."""
        return p.store.verify_audit(full=req.arg("full") in ("1", "true", "yes"))

    def audit_export(req):
        """The merged view as CSV (newest first), following the same filters as /api/audit (kind, q, project, actor,
        since, until); no filter: every record. Written by the platform's one CSV writer (qeip/csv_out.py: a value
        that starts like a spreadsheet formula is kept as text); secrets are masked when the record is written."""
        from qeip import csv_out
        filters = _audit_filters(req)
        rows = []
        written, offset = 0, 0
        while True:
            page = audit_feed.feed(p.store, limit=audit_feed.PAGE_MAX, offset=offset, **filters)
            for r in page["rows"]:
                stamp = server_zone.stamp(r["ts"] or 0)   # the server's time with its offset (DEC-22)
                rows.append([stamp] + [r.get(k) for k in ("type", "action", "target", "actor", "project", "status",
                                                          "message", "before", "after", "id", "chain")])
            written += len(page["rows"])
            offset += audit_feed.PAGE_MAX
            if not page["rows"] or offset >= page["total"]:
                break
        p.store.audit("audit_exported", "audit", after={k: v for k, v in filters.items() if v not in ("", None)}
                      | {"rows": written})
        name = f"audit-{time.strftime('%Y%m%d-%H%M%S')}.csv"
        body = csv_out.csv_bytes(rows, header=["time (server)", "type", "action", "target", "actor", "project", "status",
                                               "message", "before", "after", "id", "chain"])
        return Response(body, content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    add("GET", "/api/audit/verify", audit_verify)
    add("GET", "/api/audit/export", audit_export)
    # a refusal inside a handler (another project's job, file, report ...) goes into the audit too
    router.refused = lambda method, pattern, params, why, user: refused(method, pattern, params, why, user)
    add("GET", "/api/ledger", lambda req: p.store.ledger_counts())


def register_export(k):
    """export."""
    add, p = k.add, k.p

    # ---------------- export ----------------

    def export_pdf(req):
        """The screen printed to PDF in the background (ARC-08): 202 with the task at once; its state at
        /api/tasks/{id} (and on the live stream), the file at /api/tasks/{id}/file once DONE."""
        route = req.json().get("route") or ""
        if not isinstance(route, str) or not route.startswith("#/") or len(route) > 200:
            raise ApiError(400, "route must look like #/section/item")
        token = p.auth.token_of(req.cookie)
        cookie, project = (f"{COOKIE}={token}" if token else None), current_project()

        def work():
            from qeip import export
            try:
                _, path = export.render_pdf(p.paths, p.port, route, cookie, project=project)
            except Exception as exc:
                raise RuntimeError(f"PDF export failed: {exc}")
            p.store.audit("exported", route, after={"file": p.paths.rel(path)})
            return {"file": path}

        return Response(json.dumps(_submit_task(req, "pdf", work, f"PDF of {route}")), status=202)

    def _asker(req):
        """(person, project) a task belongs to: the signed-in person in the request's project, else local."""
        return (req.user["name"] if req.user else "local"), current_project()

    def _submit_task(req, kind, work, label):
        owner, project = _asker(req)
        try:
            return p.tasks.submit(kind, work, label=label, owner=owner, project=project)
        except TaskBusy as exc:
            raise ApiError(429, str(exc))

    def task(req, task_id):
        found = p.tasks.get(task_id, *_asker(req))
        if found is None:
            raise ApiError(404, "no such task (it is another person's, or the portal restarted since)")
        return found

    def task_file(req, task_id):
        path = p.tasks.file_of(task_id, *_asker(req))
        if path is None or not path.is_file():
            raise ApiError(404, "the task has no file (yet)")
        ctype = "application/pdf" if path.suffix.lower() == ".pdf" else "application/octet-stream"
        return Response(path.read_bytes(), content_type=ctype,
                        headers={"Content-Disposition": f'attachment; filename="{path.name}"'})

    add("POST", "/api/export/pdf", export_pdf)
    add("GET", "/api/tasks", lambda req: p.tasks.of(*_asker(req)))
    add("GET", "/api/tasks/{task_id}", task)
    add("GET", "/api/tasks/{task_id}/file", task_file)

    k.share(_submit_task=_submit_task)
