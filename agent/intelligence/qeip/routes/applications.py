"""
Routes: applications and crawls - applications, the portfolio and application map, the element
catalog, crawl health and crawl configuration.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

from qeip import app_figures, permissions
from qeip.apps import ENV_FIELDS
from qeip.elements import HandEdited
from qeip.projects import current as current_project     # a project's own crawl jobs (SEC-48)
from qeip.web import ApiError, image_response
from qeip.routes.common import _errors, _int_arg, _platform_admin


def register_applications(k):
    """applications."""
    add, p = k.add, k.p
    job = k.later("job")

    # ---------------- applications ----------------

    def app_config_get(req, app):
        try:
            return p.apps.config_form(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)

    def app_config_put(req, app):
        changes = req.json().get("changes")
        if not isinstance(changes, dict) or not changes:
            raise ApiError(400, "send {changes: {key: value | null}}")
        try:
            before, after = p.apps.save_config(app, changes)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("config_saved", f"crawl_config:{app}", before=before, after=after)
        out = {"ok": True, "form": p.apps.config_form(app)}
        if any(str(key).startswith("site.page_types.") for key in changes):
            # NEW-217: the latest crawl's page types worked out again with the corrections (as the map's say does)
            src = p.app_data.source(app)
            if src:
                out["retyped"] = p.app_data.type_fixes.retype(app, src["folder"], wait_s=0)
        return out

    def app_create(req):
        body = req.json()
        site_mode = body.get("site_mode", True) is not False
        try:
            p.apps.create(body.get("app"), body.get("start_url"), site_mode=site_mode)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("app_created", body.get("app"), after={"start_url": body.get("start_url"),
                                                             "site_mode": site_mode})
        return {"ok": True}

    def apps_list(req):
        """The applications with their latest crawl as the Application map counts it, and its job
        (a platform administrator's screen: every application; anyone else: the project's)."""
        out = p.apps.list(everything=_platform_admin(req))
        for a in out:
            a["last_crawl"] = crawl_of(a["app"]) if not a["error"] else None
        return out

    def crawl_of(app):
        src = p.app_data.source(app)
        if not src:
            return None
        counts = app_figures.page_counts(p.app_data, src)[1]      # crawled pages, their states, the pages that failed
        job = next((j for j in p.store.list_jobs(kind="crawl", app=app, limit=200, project=current_project())
                    if str((j.get("params") or {}).get("out") or "").replace("\\", "/") == src["id"]), None)
        return {"at": src["at"], "id": src["id"], **counts,
                "job": {"id": job["id"], "status": job["status"]} if job else None}

    def app_archive(req, app):
        active = [j["id"] for j in p.store.active_jobs() if j.get("app") == app]
        if active:
            raise ApiError(409, f"{app} has a job queued or running ({', '.join(active)}): archive it when it ends")
        try:
            moved = p.apps.archive(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("app_archived", app, after={"moved": moved, "to": "agent/crawl_configs/Archieve"})
        return {"ok": True, "moved": moved}

    def app_restore(req, app):
        try:
            moved = p.apps.restore(app)
        except KeyError:
            raise ApiError(404, f"no archived application {app}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("app_restored", app, after={"moved": moved})
        return {"ok": True, "moved": moved}

    def may_decide_approvals(req):
        """NEW-167: "Runs need approval" is for those who may approve runs (the one rule: permissions.py)."""
        return permissions.may_decide_approvals(req.user)

    def envs_get(req, app):
        try:
            p.apps.raw_config(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        rows = []
        for e in p.apps.environments(app):        # NEW-75: what API tests may do there, and whether that is the default
            writes, inherited = p.api_case_jobs.writes_of(app, e["name"])
            rows.append(dict(e, api_writes_effective=writes, api_writes_inherited=inherited))
        fields = ENV_FIELDS
        if not may_decide_approvals(req):          # the option is not shown to anyone else
            fields = [f for f in ENV_FIELDS if f["key"] != "approval"]
            rows = [{k: v for k, v in r.items() if k != "approval"} for r in rows]
        return {"app": app, "fields": fields, "environments": rows,
                "api_writes_default": p.api_case_jobs.writes_of(app, "")[0]}

    def envs_put(req, app):
        items = req.json().get("environments")
        if not may_decide_approvals(req) and isinstance(items, list):
            # anyone else keeps each environment's mark as it is (their form does not carry it); setting or
            # clearing it is refused
            marked = {e["name"]: bool(e.get("approval")) for e in p.apps.environments(app)}
            for item in items:
                if not isinstance(item, dict):
                    continue
                if "approval" in item and bool(item["approval"]) != marked.get(item.get("name"), False):
                    raise ApiError(403, "only someone who may approve runs (an administrator) can change “Runs need approval”")
                item["approval"] = marked.get(item.get("name"), False)
        if not p.auth.enabled() and isinstance(items, list):
            # approval needs sign-in (SEC-59): with it off, the one local person would approve their own runs; an
            # environment that already asks for it may stay as it is (its runs are refused until sign-in is on)
            asking = {e["name"] for e in p.apps.environments(app) if e.get("approval")}
            newly = sorted(str(e.get("name")) for e in items if isinstance(e, dict) and e.get("approval")
                           and e.get("name") not in asking)
            if newly:
                p.store.audit("approval_refused_no_sign_in", f"environments:{app}", after={"environments": newly})
                raise ApiError(400, f"“Runs need approval” needs sign-in ({', '.join(newly)}): with sign-in off "
                                    "nobody else can approve your runs. Turn sign-in on first (Administration)")
        try:
            before, after = p.apps.save_environments(app, items)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("config_saved", f"environments:{app}", before={"environments": before},
                      after={"environments": after})
        return {"ok": True}

    def identities(req, app):
        try:
            return p.apps.identities(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")

    # an environment's own credentials (GAP-22): the names only; values go in, never come out
    def env_credentials(req, app, env):
        if app not in p.apps.names():
            raise ApiError(404, f"no application {app}")
        try:
            return p.apps.env_credentials(app, env)
        except ValueError as exc:
            raise ApiError(404, str(exc.args[0].get("env") if isinstance(exc.args[0], dict) else exc))

    def env_credentials_put(req, app, env):
        env_credentials(req, app, env)
        try:
            changed = p.apps.save_env_credentials(app, env, req.json().get("values"))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("environment_credentials_saved", f"{app}/{env}", after={"names": changed})
        return p.apps.env_credentials(app, env)

    add("GET", "/api/apps", apps_list)
    add("POST", "/api/apps", app_create)
    add("GET", "/api/apps-archived", lambda req: p.apps.archived())
    add("POST", "/api/apps/{app}/archive", app_archive)
    add("POST", "/api/apps-archived/{app}/restore", app_restore)
    add("GET", "/api/apps/{app}/config", app_config_get)
    add("PUT", "/api/apps/{app}/config", app_config_put)
    add("GET", "/api/apps/{app}/environments", envs_get)
    add("PUT", "/api/apps/{app}/environments", envs_put)
    add("GET", "/api/apps/{app}/identities", identities)
    add("GET", "/api/apps/{app}/environments/{env}/credentials", env_credentials)
    add("PUT", "/api/apps/{app}/environments/{env}/credentials", env_credentials_put)


def register_portfolio(k):
    """portfolio and application map."""
    add, p = k.add, k.p
    file_of_project = k.later("file_of_project")

    # ---------------- portfolio and application map ----------------

    add("GET", "/api/portfolio", lambda req: p.app_data.portfolio(p.store))

    def appmap(req, app):
        try:
            p.apps.raw_config(app)
            return p.app_data.pages(app, req.arg("source"), q=req.arg("q"), status=req.arg("status"),
                                    page_type=req.arg("type"), offset=_int_arg(req, "offset", 0),
                                    limit=_int_arg(req, "limit", 60, 1, 500),
                                    tested=req.arg("tested") in ("1", "true"), sort=req.arg("sort"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_navigation(req, app):
        try:
            p.apps.raw_config(app)
            return p.app_data.navigation(app, req.arg("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_link_map(req, app):
        try:
            p.apps.raw_config(app)
            return p.app_data.link_map(app, req.arg("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_completeness(req, app):
        """The crawl's completeness, with its last crawl job (whose settings Continue reuses) and a running one."""
        try:
            p.apps.raw_config(app)
            out = p.app_data.completeness(app, req.arg("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        folder = ((out.get("source") or {}).get("id") or "").replace("\\", "/").rstrip("/")
        def of_source(jobs):
            return [j for j in jobs if str((j.get("params") or {}).get("out") or "").replace("\\", "/").rstrip("/") == folder]
        mine = of_source(p.store.list_jobs(kind="crawl", app=app, limit=200, project=current_project()))
        last = next((j for j in mine if j.get("status") not in ("QUEUED", "RUNNING")), None)
        # a crawl of the source going on: every queued or running one, not those among the newest 200 (NEW-214)
        running = next(iter(of_source(p.store.active_jobs(kind="crawl", app=app, project=current_project()))), None)
        if last:
            params = last.get("params") or {}
            out["last_job"] = {"id": last["id"], "status": last.get("status"), "ended_at": last.get("ended_at"),
                               "env": params.get("env"), "mode": params.get("mode"), "page": params.get("page"),
                               "identity": params.get("identity"), "options": params.get("options") or {}}
        out["running"] = running["id"] if running else None
        return out

    def appmap_types(req, app):
        """NEW-217: a person says two screens are not one type, or one type (or one screen: a type of its own). Saved
        to the crawl settings' corrections (the right to edit them: disc.config), and the crawl's types worked out
        again from its stored scans; the map then shows them."""
        body = req.json()
        try:
            p.apps.raw_config(app)
            src = p.app_data.source(app, body.get("source"))
            if src is None:
                raise ApiError(404, f"no crawl of {app}")
            entries = p.app_data.page_entries(src)
            before, after, answer = p.app_data.type_fixes.say(app, src, entries, body.get("pages"), body.get("say"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        except ValueError as exc:
            raise _errors(exc)
        if before != after:
            p.store.audit("config_saved", f"crawl_config:{app}", before={"site.page_types": before},
                          after={"site.page_types": after})
        return answer

    def appmap_page(req, app, folder):
        try:
            return p.app_data.page(app, req.arg("source"), folder)
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_page_tests(req, app, folder):
        """FEA-03: the tests and scenarios whose steps act on the page."""
        try:
            p.apps.raw_config(app)
            return p.map_tools.page_tests(app, req.arg("source"), folder)
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_path(req, app):
        """FEA-04: the shortest route of links from one page to another."""
        if not req.arg("from") or not req.arg("to"):
            raise ApiError(400, "from and to: the two pages")
        try:
            p.apps.raw_config(app)
            return p.map_tools.path(app, req.arg("source"), req.arg("from"), req.arg("to"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def appmap_compare(req, app):
        """FEA-05: pages added, removed and changed from one crawl to another."""
        if not req.arg("before") or not req.arg("after"):
            raise ApiError(400, "before and after: the two crawls")
        try:
            p.apps.raw_config(app)
            return p.map_tools.compare(app, req.arg("before"), req.arg("after"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def image(req):
        file_of_project(req.arg("path"), req.user)
        try:
            data, ctype = p.app_data.image(req.arg("path") or "")
        except PermissionError as exc:
            raise ApiError(403, str(exc))
        except FileNotFoundError:
            raise ApiError(404, "image not found")
        return image_response(req, data, ctype)

    add("GET", "/api/appmap/{app}", appmap)
    add("GET", "/api/appmap/{app}/page/{folder}", appmap_page)
    add("GET", "/api/appmap/{app}/page/{folder}/tests", appmap_page_tests)
    add("GET", "/api/appmap/{app}/path", appmap_path)
    add("GET", "/api/appmap/{app}/compare", appmap_compare)
    add("GET", "/api/appmap/{app}/navigation", appmap_navigation)
    add("GET", "/api/appmap/{app}/linkmap", appmap_link_map)
    add("GET", "/api/appmap/{app}/completeness", appmap_completeness)
    add("POST", "/api/appmap/{app}/types", appmap_types)
    add("GET", "/api/image", image)


def register_elements(k):
    """element catalog (4.3.4) and locator health (4.4.4)."""
    add, p = k.add, k.p
    common_put = k.later("common_put")
    common_sync = k.later("common_sync")
    common_readers = k.later("common_readers")
    td_get = k.later("td_get")
    td_put = k.later("td_put")
    td_sync = k.later("td_sync")

    # ---------------- element catalog (4.3.4) and locator health (4.4.4) ----------------

    def mine(key):
        """A locator of another project's tests is not found here (SEC-51)."""
        rec = p.elements.test_locators().get(key) if isinstance(key, str) else None
        if rec is None or not set(rec["tests"]) & p.app_data.project_tests():
            raise ApiError(404, "no such locator")

    def el_proposals(req):
        mine(req.arg("key") or "")
        try:
            return p.elements.proposals(req.arg("key") or "", req.arg("app"))
        except KeyError:
            raise ApiError(404, "no such locator")

    def el_fix(req):
        body = req.json()
        mine(body.get("key"))
        try:
            before, after = p.elements.approve(body.get("key"), body.get("selector"), bool(body.get("manual")),
                                               bool(body.get("replace_hand_edit")))
        except KeyError:
            raise ApiError(404, "no such locator")
        except HandEdited as exc:       # a person's own value is there: the screen asks before replacing it
            raise ApiError(409, "the published file has a selector written by hand",
                           {"hand_edited": True, "running": exc.running})
        except (ValueError, OSError) as exc:
            raise _errors(exc)
        p.store.audit("locator_fix_manual" if after.get("manual") else "locator_fix_approved", body.get("key"),
                      before=before, after=after)
        return p.elements.health(p.app_data.owned(req.arg("app")), req.arg("app"))

    def el_check(req):
        body = req.json()
        mine(body.get("key"))
        try:
            return p.elements.check_selector(body.get("key"), body.get("selector"))
        except KeyError:
            raise ApiError(404, "no such locator")
        except ValueError as exc:
            raise _errors(exc)

    def el_revert(req):
        key = req.json().get("key")
        try:        # a fix is kept per project: another project's key has none here
            fix = p.elements.revert(key)
        except KeyError:
            raise ApiError(404, "no fix for that locator")
        except (ValueError, OSError) as exc:        # nothing changed: a plain failure, the fix stays, no audit
            raise _errors(exc)
        p.store.audit("locator_fix_reverted", key, before=fix)
        return p.elements.health(p.app_data.owned(req.arg("app")), req.arg("app"))

    def el_page(req, app, folder):
        try:
            src = p.app_data.source(app, req.arg("source"))
            if src is None:
                raise KeyError(app)
            path = (src["folder"] / folder).resolve()
            if src["folder"].resolve() not in path.parents or not path.is_dir():
                raise KeyError(folder)
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        return dict(p.elements.page_elements(path), page=folder, source=src["id"])

    def el_site(req, app):
        try:
            src = p.app_data.source(app, req.arg("source"))
        except KeyError:
            src = None
        if src is None or not src["folder"].is_dir():
            raise ApiError(404, f"not found: {app}")
        return dict(p.elements.site_elements(src["folder"]), source=src["id"])

    add("GET", "/api/elements/locators", lambda req: p.elements.health(p.app_data.owned(req.arg("app")), req.arg("app")))
    add("GET", "/api/elements/pages/{app}", lambda req, app: p.app_data.find_pages(
        app, req.arg("source"), req.arg("q"), min(int(req.arg("limit") or 12), 50)))
    add("GET", "/api/elements/proposals", el_proposals)
    add("POST", "/api/elements/fixes", el_fix)
    add("POST", "/api/elements/check-selector", el_check)
    add("POST", "/api/elements/fixes/revert", el_revert)
    add("GET", "/api/elements/page/{app}/{folder}", el_page)
    add("GET", "/api/elements/site/{app}", el_site)
    add("GET", "/api/testdata/{test}/values", td_get)
    add("PUT", "/api/testdata/{test}/values", td_put)
    add("POST", "/api/testdata/{test}/sync", td_sync)
    add("GET", "/api/testdata-list", lambda req: p.test_data.overview(p.app_data.owned(req.arg("app"))))
    add("GET", "/api/testdata-common", lambda req: p.test_data.get_common())
    add("PUT", "/api/testdata-common", common_put)
    add("POST", "/api/testdata-common/sync", common_sync)
    add("GET", "/api/testdata-common/readers", common_readers)


def register_discovery(k):
    """Discovery: crawl health (4.3.5), crawl configuration (4.3.6)."""
    add, p = k.add, k.p

    # ---------------- Discovery: crawl health (4.3.5), crawl configuration (4.3.6) ----------------

    def _app_or_404(app):
        try:
            p.apps.raw_config(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)

    def crawl_health(req, app):
        _app_or_404(app)
        try:
            return p.crawl_health.findings(app, check_id=req.arg("check") or None)
        except KeyError:
            raise ApiError(404, "no such health check")

    def crawl_health_plan(req, app):
        _app_or_404(app)
        per_type = _int_arg(req, "per_type", 0, 0, 1000) or None
        plan = p.crawl_health.plan(app, _int_arg(req, "limit", p.settings.get("health.default_pages"), 1, 20000),
                                   req.arg("page_type") or None, req.arg("reached") == "1", per_type,
                                   req.arg("with_data") == "1")
        return {k: plan[k] for k in ("available", "page_types", "pages_per_minute", "slow_load_s", "crawl_running",
                                     "workers", "setup", "left_out_creating_data")} | {
            "pages": len(plan["urls"]), "urls": plan["urls"][:200],
            "reached": sum(1 for u in plan["urls"] if u.get("reach")),
            "creating_data": sum(1 for u in plan["urls"] if u.get("creates_data"))}

    def crawl_health_check(req, app):
        _app_or_404(app)
        body = req.json()
        limit = body.get("limit")
        if limit is not None and (not isinstance(limit, int) or not 1 <= limit <= 20000):
            raise ApiError(400, "validation failed", {"limit": "a number from 1 to 20000"})
        page_type = body.get("page_type") or None
        if page_type is not None and not isinstance(page_type, str):
            raise ApiError(400, "validation failed", {"page_type": "a page type name"})
        per_type = body.get("per_type") or None
        if per_type is not None and (not isinstance(per_type, int) or isinstance(per_type, bool) or not 1 <= per_type <= 1000):
            raise ApiError(400, "validation failed", {"per_type": "a number from 1 to 1000"})
        try:
            return {"jobs": [p.submit_health_check(app, limit, page_type, reached=bool(body.get("reached")),
                                                   per_type=per_type, with_data=bool(body.get("with_data")))]}
        except ValueError as exc:
            raise _errors(exc)

    def crawl_config(req, app):
        _app_or_404(app)
        try:
            return p.crawl_config.view(app, req.arg("env") or "default")
        except ValueError as exc:
            raise _errors(exc)

    def crawl_config_effective(req, app):
        _app_or_404(app)
        try:
            return p.crawl_config.effective(app, req.arg("env") or "default")
        except ValueError as exc:
            raise _errors(exc)

    def crawl_health_known(req, app):
        _app_or_404(app)
        body = req.json()
        actor = (req.user or {}).get("name") or "local"
        try:
            before, after = p.crawl_health.set_known(app, body.get("id"), bool(body.get("known", True)),
                                                     body.get("title"), actor=actor)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("health_finding_known" if after else "health_finding_unknown", f"{app}:{body.get('id')}",
                      before=before, after=after, actor=actor)
        return p.crawl_health.findings(app, check_id=body.get("check") or None)

    add("GET", "/api/crawl-health/{app}", crawl_health)
    add("POST", "/api/crawl-health/{app}/known", crawl_health_known)
    add("GET", "/api/crawl-health/{app}/plan", crawl_health_plan)
    add("POST", "/api/crawl-health/{app}/check", crawl_health_check)
    add("GET", "/api/crawl-config/{app}", crawl_config)
    add("GET", "/api/crawl-config/{app}/effective", crawl_config_effective)

    k.share(_app_or_404=_app_or_404)
