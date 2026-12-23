"""
Routes: projects and access - sign-in and users, the portal's guard, the live stream, projects and their
notification channels.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

from qeip import schema
from qeip.access_api import register_access_routes
from qeip.auth import AuthError
from qeip.config import RETIRED_SETTINGS, only_retired, project_fields, without_retired
from qeip.e2e_bridge import is_project as is_scenario_project
from qeip.live import register_live_routes
from qeip.notifications import NotifyError
from qeip.web import ApiError, Response
from qeip.workspace_move import MoveRefused
from qeip.routes.common import _LiveHeaders, _errors, _platform_admin


def register_sign_in(k):
    """sign-in and users (4.7.8)."""
    router, p = k.router, k.p
    job = k.later("job")
    platform_apps = k.later("platform_apps")

    # ---------------- sign-in and users (4.7.8) ----------------

    def guard(method, pattern, params, cookie, headers, query=None, body=None, client=None):
        try:
            user = p.auth.check(method, pattern, params, cookie, headers, client=client)
        except AuthError as exc:
            if exc.status == 403:
                refused(method, pattern, params, exc.message, None)
            error = ApiError(exc.status, exc.message, exc.detail)
            error.audited = exc.status == 403
            raise error
        if user and user["project"]:
            try:
                in_project(user, pattern, params, query or {}, body or {})
            except ApiError as exc:
                refused(method, pattern, params, exc.message, user)
                exc.audited = True
                raise
        return user

    def refused(method, pattern, params, why, user):
        """A refused request (403) goes into the audit: who asked for what, and why it was refused."""
        from qeip.auth import ACTOR, PROJECT
        marks = [(ACTOR, ACTOR.set(user["name"])), (PROJECT, PROJECT.set(user["project"]))] if user else []
        try:
            p.store.audit("request_refused", f"{method} {pattern}"[:200],
                          after={"why": why, **({k: str(v)[:120] for k, v in params.items()} if params else {})})
        except Exception:                  # the audit never turns a refusal into a 500
            pass
        finally:
            for var, mark in reversed(marks):
                var.reset(mark)

    # Administration screens a platform administrator works on whatever project is chosen.
    PLATFORM_SCREENS = ("/api/apps", "/api/frameworks", "/api/projects", "/api/users", "/api/roles",
                        "/api/groups", "/api/identity")

    def in_project(user, pattern, params, query, body=None):
        """Nothing of another project: the application, test, job or framework a request names - in its address,
        its query or its JSON body - must be the request's project's (403 otherwise). /api/context falls back to
        the project's own application."""
        if pattern == "/api/context" or (user["platform_admin"] and pattern.startswith(PLATFORM_SCREENS)):
            return
        pid = user["project"]
        name = user["project_name"]
        from qeip.auth import PROJECT
        mark = PROJECT.set(pid)
        try:
            body = body or {}
            apps = [params.get("app") or (query.get("app") or [None])[0], body.get("app")]
            apps += body.get("apps") if isinstance(body.get("apps"), list) else []
            every, mine = None, None
            for app in apps:
                if not app or not isinstance(app, str):
                    continue
                every = every if every is not None else platform_apps()
                mine = mine if mine is not None else set(p.apps.names())
                if app in every and app not in mine:
                    raise ApiError(403, f"application {app} is not in project {name}", {"project": "other"})
            if params.get("job_id"):
                job = p.store.get_job(params["job_id"])
                if job and p.projects.job_project(job) != pid:
                    raise ApiError(403, "that job belongs to another project", {"project": "other"})
            tests = [params.get("test"), body.get("test"), (query.get("test") or [None])[0]]
            tests += body.get("tests") if isinstance(body.get("tests"), list) else []
            tests += str((query.get("tests") or [""])[0] or "").split(",")       # ?tests=a,b (SEC-31)
            tests = [t for t in tests if t and isinstance(t, str)]
            if tests:                                   # every project, Default too (SEC-51)
                known = {t["name"] for t in p.commands.test_cases()}
                owned = p.app_data.project_tests()
                for test in tests:
                    if test in known and test not in owned:
                        raise ApiError(403, f"test case {test} is not in project {name}", {"project": "other"})
            if params.get("name") and pattern.startswith("/api/frameworks/"):
                if params["name"] not in {f["name"] for f in p.frameworks.list()}:
                    raise ApiError(403, f"framework {params['name']} is not in project {name}", {"project": "other"})
        finally:
            PROJECT.reset(mark)

    router.guard = guard
    from qeip import proxy_mode
    router.trusted = lambda: proxy_mode.trusted_text(p.settings)       # ARC-74: the setting, else the variable

    def rate_limit():
        try:
            return int(p.settings.get("server.requests_per_minute") or 0)
        except (TypeError, ValueError):
            return 0
    router.rate_limit = rate_limit                  # DEC-03: the setting; 0 is off
    limiter = getattr(router, "limiter", None)      # a router that limits requests (the web server's) gets the counts
    if limiter is not None:
        limiter.counter = p.request_counter         # the limiter's own counts per person per minute (request_load.py)

    def rate_refused(caller, limit):
        """One audit line per caller per minute, however many requests were refused (never the address of a person
        who is signed in, nor any header or body). The per-minute request counts (request_load.py) keep no address
        at all: callers who are not signed in are counted together."""
        try:
            p.store.audit("rate_limited", caller[:200], after={"limit_per_minute": limit})
        except Exception:
            pass
    router.rate_refused = rate_refused

    def live_check(req, pattern, project, quiet=False):
        """The live stream's access (live.py): as a GET of pattern in the project named (the X-QEIP-Project
        header's check), never keeping an idle session alive. quiet: a probe (may this person see the feed?)
        whose refusal is not a refused request, so it is not audited."""
        headers = _LiveHeaders(req.headers, project)
        if quiet:
            try:
                return p.auth.check("GET", pattern, {}, req.cookie, headers, client=getattr(req, "client", None))
            except AuthError as exc:
                raise ApiError(exc.status, exc.message)
        return guard("GET", pattern, {}, req.cookie, headers, req.query, None, client=getattr(req, "client", None))

    register_live_routes(router, p, live_check)

    # signing in, one's own account, users, roles and project members (shared with the standalone builder)
    register_access_routes(router, p.auth, p.roles, p.projects, (ApiError, Response))
    # directory sync (SCIM 2.0, GAP-25): the company directory keeps users and groups
    from qeip.scim import register_scim_routes
    register_scim_routes(router, p.auth, p.groups, p.identity, p.settings, Response)

    k.share(refused=refused)


def register_projects(k):
    """projects."""
    add, p = k.add, k.p

    # ---------------- projects ----------------

    def projects(req):
        """A platform administrator: every project with its members; anyone else: their own projects."""
        if req.user and not req.user["platform_admin"]:
            return {"projects": req.user["projects"]}
        return {"projects": p.projects.list(archived=True)}

    def apps_of(pid):
        """Every application a project may be given: those of its own workspace, else the shared ones."""
        from qeip.auth import PROJECT
        mark = PROJECT.set(pid)
        try:
            return p.apps.names(everything=True)
        finally:
            PROJECT.reset(mark)

    def project_get(req, pid):
        """The project, and what the Projects screen chooses from: applications, frameworks, the settings a
        project may set (with the platform's value) and whether its scenario folder is one."""
        project = p.projects.get(pid)
        if not project:
            raise ApiError(404, f"no project {pid}")
        from qeip.auth import PROJECT
        mark = PROJECT.set(None)                # the platform's values, not the asking request's project's
        try:
            fields = [{**f, "platform": p.settings.get(f["key"])} for f in project_fields()]
        finally:
            PROJECT.reset(mark)
        folder = (project["settings"].get("scenario.project") or "").strip()
        own = p.projects.workspace_root(pid)
        return {**project, "workspace_folder": p.paths.rel(own) if own else "", "options": {
            "apps": apps_of(pid),
            "frameworks": [{"name": f["name"], "rel": f["rel"], "exists": f["exists"], "kind": f.get("kind", "robot")}
                           for f in p.frameworks.list(everything=True)],
            "fields": fields,
            "scenario_folder_ok": bool(folder) and is_scenario_project(p.paths.resolve(folder)),
            "persona_apps": p.projects.persona_choices(pid),
            "users": [u["name"] for u in p.auth.users()], "roles": [{"id": r["id"], "name": r["name"]} for r in p.roles.list()]}}

    def project_create(req):
        body = req.json()
        try:
            project = p.projects.create(body.get("name"), body.get("description") or "",
                                        workspace=body.get("workspace", True) is not False)
        except ValueError as exc:
            raise _errors(exc)
        return project

    def project_update(req, pid):
        body = req.json()
        project = p.projects.get(pid)
        if not project:
            raise ApiError(404, f"no project {pid}")
        errors = {}
        for key, known in (("apps", apps_of(pid)),
                           ("frameworks", [f["name"] for f in p.frameworks.list(everything=True)])):
            if key in body and body[key] is not None:
                if not isinstance(body[key], list) or any(x not in known for x in body[key]):
                    errors[key] = f"choose from the platform's {key}"
        if "settings" in body:
            given = body["settings"] if isinstance(body["settings"], dict) else None
            if given is None:
                errors["settings"] = "expected {key: value}"
            else:
                clean, bad = schema.validate_changes(project_fields(), {k: v for k, v in without_retired(given).items() if v is not None})
                why = python_refusal(project if "frameworks" not in body else {**project, "frameworks": body["frameworks"]}, clean)
                if why:
                    bad["run.python"] = why
                errors.update({f"settings.{k}": v for k, v in bad.items()})
                folder = (clean.get("scenario.project") or "").strip()
                if folder and not is_scenario_project(p.paths.resolve(folder)):
                    errors["settings.scenario.project"] = "not a scenario folder (it needs frameworks.json naming frameworks and a Scenarios folder)"
                elif folder and folder != (project["settings"].get("scenario.project") or "").strip():
                    shared = p.e2e.refused_folder(pid, folder)      # one project's own folder (SEC-43)
                    if shared:
                        errors["settings.scenario.project"] = shared
                fws = body.get("frameworks", project["frameworks"])
                if clean.get("frameworks.active") and fws is not None and clean["frameworks.active"] not in fws:
                    errors["settings.frameworks.active"] = "the main framework is one of the project's frameworks"
                body["settings"] = {**clean, **only_retired(project["settings"])}
        if errors:
            raise ApiError(400, "validation failed", errors)
        try:
            return p.projects.update(pid, **body)
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        except ValueError as exc:
            raise _errors(exc)

    # A project's administrators set its own values of the project settings; its main framework, scenario folder
    # and the folders people may keep frameworks in stay the platform administrators' (Administration › Projects).
    PLATFORM_ONLY = ("frameworks.active", "scenario.project", "scenario.framework_places")

    def workspace_preview(req, pid):
        """What moving a project from before workspaces into a workspace of its own would move (ARC-01 stage 2)."""
        try:
            plan = p.workspace_move.preview(pid)
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        return {k: v for k, v in plan.items() if not k.startswith("_")}

    def workspace_move(req, pid):
        """The move the preview with this fingerprint showed."""
        fingerprint = str(req.json().get("fingerprint") or "")
        actor = req.user["name"] if isinstance(getattr(req, "user", None), dict) else "local"
        try:
            return p.workspace_move.move(pid, fingerprint, actor=actor)
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        except MoveRefused as exc:
            raise ApiError(409, str(exc), {"blocked": exc.reasons} if exc.reasons else None)

    def python_refusal(project, clean):
        """BUG-114: run.python names a Python interpreter inside one of the project's framework folders."""
        value = str(clean.get("run.python") or "").strip()
        if not value:
            return None
        from e2e import agent_source
        python_choice = agent_source.by_name("python_choice")        # agent/src, VALIQE's own code (NEW-298)
        names = project.get("frameworks")
        folders = [r["root"] for r in p.frameworks.list(everything=True) if names is None or r["name"] in names]
        return python_choice.refusal(p.paths.resolve(value), folders)

    def project_settings(req, pid):
        project = p.projects.get(pid)
        if not project:
            raise ApiError(404, f"no project {pid}")
        given = req.json().get("settings")
        if not isinstance(given, dict):
            raise ApiError(400, "validation failed", {"settings": "expected {key: value}"})
        fields = [f for f in project_fields() if f["key"] not in PLATFORM_ONLY]
        clean, bad = schema.validate_changes(fields, {k: v for k, v in without_retired(given).items() if v is not None})
        if bad:
            raise ApiError(400, "validation failed", {f"settings.{k}": v for k, v in bad.items()})
        why = python_refusal(project, clean)
        if why:
            raise ApiError(400, "validation failed", {"settings.run.python": why})
        kept = {k: v for k, v in project["settings"].items() if k in PLATFORM_ONLY or k in RETIRED_SETTINGS}
        return p.projects.update(pid, settings={**clean, **kept})

    add("GET", "/api/projects", projects)
    add("POST", "/api/projects", project_create)
    add("GET", "/api/projects/{pid}", project_get)
    add("PUT", "/api/projects/{pid}", project_update)
    add("PUT", "/api/projects/{pid}/settings", project_settings)
    add("GET", "/api/projects/{pid}/workspace-move", workspace_preview)
    add("POST", "/api/projects/{pid}/workspace-move", workspace_move)


def register_notifications(k):
    """Notifications (Teams, Slack, Zoom): each project's channels, and the platform's default ones."""
    add, p = k.add, k.p
    framework_activate = k.later("framework_activate")
    framework_add = k.later("framework_add")
    framework_remove = k.later("framework_remove")
    framework_setup = k.later("framework_setup")
    framework_suites = k.later("framework_suites")
    frameworks = k.later("frameworks")
    raw_file = k.later("raw_file")
    read_file = k.later("read_file")
    readiness = k.later("readiness")
    readiness_check = k.later("readiness_check")
    suite_file = k.later("suite_file")
    suite_documents = k.later("suite_documents")
    suite_run = k.later("suite_run")
    test_data = k.later("test_data")
    triage = k.later("triage")
    triage_explain = k.later("triage_explain")
    triage_file = k.later("triage_file")
    triage_rules_put = k.later("triage_rules_put")
    triage_sources = k.later("triage_sources")

    # ---------------- Notifications (Teams, Slack, Zoom): each project's channels, and the platform's default ones
    # (qeip/notifications.py, the notify package)

    def notify_scope(pid):
        if pid != "*" and not p.projects.get(pid):
            raise ApiError(404, f"no project {pid}")
        return pid

    def notify_get(req, pid="*"):
        return p.notifications.view(notify_scope(pid))

    def notify_put(req, pid="*"):
        scope, body = notify_scope(pid), req.json()
        # the address the messages link to is the platform's: its administrators set it
        link = body.get("link_base") if "link_base" in body and _platform_admin(req) else None
        try:
            before, after = p.notifications.save(scope, body.get("channels") or [], link)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("notifications_saved", "default channels" if scope == "*" else scope,
                      before={"channels": before}, after={"channels": after})
        return p.notifications.view(scope)

    def notify_test(req, pid="*"):
        scope = notify_scope(pid)
        try:
            status = p.notifications.test(scope, req.json())
        except KeyError:
            raise ApiError(404, "no such channel: save it first")
        except ValueError as exc:
            raise _errors(exc)
        except NotifyError as exc:
            raise ApiError(502, str(exc))
        return {"ok": True, "status": status}

    # which events each project sends where (yes / no), its email recipients and webhook; the mail server (GAP-17,
    # qeip/alerts.py). The paths are under the notifications': the same permissions (project.manage, platform)

    def events_get(req, pid):
        return p.alerts.view(notify_scope(pid))

    def events_put(req, pid):
        scope = notify_scope(pid)
        try:
            before, after = p.alerts.save(scope, req.json())
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("notification_events_saved", scope, before=before, after=after)
        return p.alerts.view(scope)

    def events_test(req, pid):
        scope = notify_scope(pid)
        try:
            to = p.alerts.test(scope, (req.json() or {}).get("channel"))
        except ValueError as exc:
            raise _errors(exc)
        except Exception as exc:  # noqa: BLE001 - the service's answer, said on the screen
            raise ApiError(502, f"{type(exc).__name__}: {exc}")
        return {"ok": True, "to": to}

    def smtp_get(req):
        return p.alerts.smtp_view()

    def smtp_put(req):
        try:
            before, after = p.alerts.smtp_save(req.json())
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("mail_server_saved", "mail server", before=before, after=after)
        return p.alerts.smtp_view()

    add("GET", "/api/projects/{pid}/notifications/events", events_get)
    add("PUT", "/api/projects/{pid}/notifications/events", events_put)
    add("POST", "/api/projects/{pid}/notifications/events/test", events_test)
    add("GET", "/api/notifications/smtp", smtp_get)
    add("PUT", "/api/notifications/smtp", smtp_put)
    add("GET", "/api/projects/{pid}/notifications", notify_get)
    add("PUT", "/api/projects/{pid}/notifications", notify_put)
    add("POST", "/api/projects/{pid}/notifications/test", notify_test)
    add("GET", "/api/notifications", notify_get)
    add("PUT", "/api/notifications", notify_put)
    add("POST", "/api/notifications/test", notify_test)

    add("GET", "/api/frameworks", frameworks)
    add("POST", "/api/frameworks", framework_add)
    add("POST", "/api/frameworks/{name}/remove", framework_remove)
    add("POST", "/api/frameworks/{name}/activate", framework_activate)
    add("POST", "/api/frameworks/{name}/setup", framework_setup)
    add("GET", "/api/frameworks/{name}/suites", framework_suites)
    add("POST", "/api/suite-runs", suite_run)
    add("GET", "/api/suite-runs/{job_id}/files/{path:path}", suite_file)
    add("GET", "/api/suite-runs/{job_id}/documents", suite_documents)
    add("GET", "/api/triage", triage)
    add("GET", "/api/triage/sources", triage_sources)
    add("POST", "/api/triage/explain", triage_explain)
    add("GET", "/api/triage/file", triage_file)
    add("PUT", "/api/triage/rules", triage_rules_put)
    add("GET", "/api/readiness", readiness)
    add("POST", "/api/readiness/check", readiness_check)
    add("GET", "/api/testdata/{test}", test_data)
    add("GET", "/api/file", read_file)
    add("GET", "/api/raw", raw_file)
