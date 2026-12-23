"""
Access routes: signing in and out, one's own account, users, groups, roles and project members.

VALIQE registers them (api.py), in both editions (ARC-26: full VALIQE and the Scenario Builder edition,
qeip/editions.py): web_errors is the server's (ApiError, Response) pair. Who may call each route
is permissions.RULES (users and roles: administrators; members: a project's administrators too).

Usage:
    register_access_routes(router, auth, roles, projects, (ApiError, Response))
"""

import hmac
import html
import json
from urllib.parse import parse_qs, urlsplit

from qeip import job_kinds, job_result, sap_spy, server_zone
from qeip.auth import COOKIE, AuthError

STEP_COOKIE = "qeip_company_step"
STATE_COOKIE = "qeip_company_state"     # the sign-in's state, kept in the browser that started it (SEC-77)
COMPANY_NO_ADDRESS = ("company sign-in needs the address people open VALIQE at: a platform administrator sets it "
                      "(Administration › Notifications › Links in the messages)")
from qeip import proxy_mode
from qeip.permissions import AREAS, PERMISSIONS


def cookie_is_secure(req, settings=None):
    """Whether the session cookie is marked Secure: QEIP_SECURE_COOKIE=1, or the request says it came over HTTPS in
    X-Forwarded-Proto. Behind a proxy (qeip/proxy_mode.py, ARC-74) that header is believed only from a trusted proxy."""
    import os
    if os.environ.get("QEIP_SECURE_COOKIE") == "1":
        return True
    if req is None:
        return False
    if proxy_mode.behind_proxy():
        return proxy_mode.forwarded_https(req, proxy_mode.trusted_text(settings))
    return (req.headers.get("X-Forwarded-Proto") or "").lower() == "https"


def register_access_routes(router, auth, roles, projects, web_errors):
    ApiError, Response = web_errors
    add = router.add

    def errors(exc):
        detail = exc.args[0] if exc.args else str(exc)
        return ApiError(400, "validation failed", detail) if isinstance(detail, dict) else ApiError(400, str(detail))

    def cookie_header(token, max_age, req=None):
        """Secure when the request came over HTTPS (a gateway says so in X-Forwarded-Proto) or the deployment
        sets QEIP_SECURE_COOKIE=1."""
        secure = cookie_is_secure(req, auth.settings)
        return {"Set-Cookie": f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"
                              + ("; Secure" if secure else "")}

    # ---------------- signing in, one's own account ----------------

    def host_features():
        """What this host can do at all: the menu leaves out what it cannot (DEP-05)."""
        return {"windows": sap_spy.supported()}

    def session(req):
        """Who is signed in, in which project, and what they may do there (the screens show only that)."""
        user = req.user
        if not auth.has_users():              # sign-in off: the projects to choose from (none chosen: all)
            local = user or auth.local_context()
            return {"auth": False, "user": None, "project": local["project"], "projects": local["projects"],
                    "host": host_features(), "zone": server_zone.zone(), "job_kinds": job_kinds.table(),
                    "failed_results": list(job_result.FAILED_RUNS)}
        if user and user["asked"] and user["project"] is None:     # a project they may not open (any more)
            s = auth._session(auth.token_of(req.cookie), background=True)
            user = {**auth.context(user["name"], None, s and s["project"]), "denied": user["asked"]}
        options = auth.sign_in_options()
        if not user and auth.company_step_open(step_of(req)):      # a company sign-in waits for its code
            options["company_code"] = True
        return {"auth": True, "user": user, "labels": {x["id"]: x["label"] for x in PERMISSIONS},
                "options": options, "host": host_features(), "zone": server_zone.zone(),
                "job_kinds": job_kinds.table(), "failed_results": list(job_result.FAILED_RUNS)}

    def login(req):
        body = req.json()
        try:
            token, max_age = auth.login(body.get("name"), body.get("password"),       # by the person's address
                                        auth.address_of(getattr(req, "client", ""), req.headers),
                                        code=body.get("code"))
        except AuthError as exc:
            raise ApiError(exc.status, exc.message, exc.detail)
        return Response(json.dumps({"ok": True, "user": auth.context(body.get("name"))}),
                        headers=cookie_header(token, max_age, req))

    def logout(req):
        auth.logout(auth.token_of(req.cookie))
        return Response(json.dumps({"ok": True}), headers=cookie_header("", 0, req))

    def account_password(req):
        body = req.json()
        try:
            auth.change_password(req.user["name"], body.get("current"), body.get("password"),
                                 keep_token=auth.token_of(req.cookie))
        except ValueError as exc:
            raise errors(exc)
        return {"ok": True, "user": auth.context(req.user["name"])}

    # ---------------- the person's own choices (FEA-11) ----------------

    def account_preferences(req):
        name = (req.user or {}).get("name")
        if not name or not auth.get_user(name):
            raise ApiError(409, "sign-in is off: this browser keeps your choices")
        return {"preferences": auth.preferences(name)}

    def account_preferences_save(req):
        name = (req.user or {}).get("name")
        try:
            return {"preferences": auth.set_preferences(name, req.json().get("preferences"))}
        except KeyError:
            raise ApiError(409, "sign-in is off: this browser keeps your choices")
        except ValueError as exc:
            raise errors(exc)

    # ---------------- two-step sign-in (GAP-25) ----------------

    def account_mfa(req):
        return auth.mfa_status(req.user["name"])

    def mfa_call(fn, *args):
        try:
            return fn(*args)
        except ValueError as exc:
            raise errors(exc)

    def account_mfa_setup(req):
        return mfa_call(auth.mfa_setup, req.user["name"])

    def account_mfa_enable(req):
        codes = mfa_call(auth.mfa_enable, req.user["name"], req.json().get("code"))
        return {"recovery_codes": codes, **auth.mfa_status(req.user["name"])}

    def account_mfa_disable(req):
        mfa_call(auth.mfa_disable, req.user["name"], req.json().get("password"))
        return auth.mfa_status(req.user["name"])

    def account_mfa_recovery(req):
        codes = mfa_call(auth.mfa_new_recovery, req.user["name"], req.json().get("code"))
        return {"recovery_codes": codes, **auth.mfa_status(req.user["name"])}

    # ---------------- company sign-in (GAP-25) ----------------

    def oidc_page(message, headers=None):
        """The page the company sign-in comes back to: on to the portal (a new navigation of this site, so the
        SameSite=Strict session cookie goes with it), or why not."""
        if message is None:
            body = '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=/">' \
                   '<title>BayOne VALIQE</title><p>Signed in. <a href="/">Continue</a></p>'
        else:
            body = (f'<!doctype html><meta charset="utf-8"><title>BayOne VALIQE</title>'
                    f'<p>The company sign-in did not work: {html.escape(message)}</p><p><a href="/">Back</a></p>')
        return Response(body, status=200 if message is None else 403, content_type="text/html; charset=utf-8",
                        headers=headers or {})

    def oidc_start(req):
        """The company sign-in comes back to the address an administrator set (auth.link_base), never to one
        built from the request's Host or X-Forwarded-Proto, which whoever starts the sign-in controls (SEC-57)."""
        from qeip.oidc import OidcError
        base = str((auth.link_base() if auth.link_base else "") or "").strip().rstrip("/")
        if not base and proxy_mode.behind_proxy():     # behind a trusted proxy: the address it says people used (ARC-74)
            from qeip.web import allowed_hosts, host_name
            text = proxy_mode.trusted_text(auth.settings)
            if host_name(proxy_mode.request_host(req, text)) in allowed_hosts():
                base = proxy_mode.public_base(req, text)
        if not base:
            return oidc_page(COMPANY_NO_ADDRESS)
        try:
            url = auth.oidc.start(base + "/api/oidc/callback")
        except (OidcError, ValueError) as exc:
            return oidc_page(str(exc))
        state = (parse_qs(urlsplit(url).query).get("state") or [""])[0]
        # Lax, not Strict: the issuer sends the browser back by a link from another site, and Lax still goes with that
        bound = (f"{STATE_COOKIE}={state}; HttpOnly; SameSite=Lax; Path=/api/oidc; Max-Age=600" +
                 ("; Secure" if base.startswith("https://") else ""))
        return Response(b"", status=302, content_type="text/plain", headers={"Location": url, "Set-Cookie": bound})

    def step_cookie(ticket, max_age, req):
        """The company sign-in waiting for VALIQE's two-step code (HttpOnly; only the sign-in routes read it)."""
        header = cookie_header(ticket, max_age, req)["Set-Cookie"]
        return {"Set-Cookie": header.replace(f"{COOKIE}=", f"{STEP_COOKIE}=", 1)}

    def step_of(req):
        for part in str(req.cookie or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == STEP_COOKIE:
                return v
        return None

    def oidc_callback(req):
        from qeip.auth import COMPANY_STEP_S, CompanyCodeNeeded
        from qeip.oidc import OidcError
        if req.arg("error"):
            return oidc_page(str(req.arg("error_description") or req.arg("error"))[:200])
        mine = next((v for k, _, v in (p.strip().partition("=") for p in str(req.cookie or "").split(";"))
                     if k == STATE_COOKIE), "")
        if not mine or not hmac.compare_digest(mine, str(req.arg("state") or "")):
            return oidc_page("this sign-in was not started in this browser: start it again from the sign-in screen")
        try:
            claims = auth.oidc.finish(req.arg("code"), req.arg("state"))
            who = auth.oidc.person(claims)
            token, max_age, _ = auth.company_sign_in(who["email"], who["display"], who["groups"],
                                                     verified=who["verified"], subject=who["subject"])
        except (OidcError, ValueError) as exc:
            return oidc_page(str(exc))
        except CompanyCodeNeeded as need:       # on to the sign-in screen, which asks the two-step code
            return oidc_page(None, step_cookie(need.ticket, COMPANY_STEP_S, req))
        except AuthError as exc:
            return oidc_page(exc.message)
        return oidc_page(None, cookie_header(token, max_age, req))

    def oidc_code(req):
        """The two-step code after a company sign-in (the ticket is in its HttpOnly cookie)."""
        try:
            token, max_age, name = auth.company_code(step_of(req), str(req.json().get("code") or "").strip())
        except AuthError as exc:
            raise ApiError(exc.status, exc.message, exc.detail)
        return Response(json.dumps({"ok": True, "user": auth.context(name)}),
                        headers=cookie_header(token, max_age, req))

    def identity_view(req):
        return {**auth.oidc.identity.view(), "on": {"oidc": bool(auth.settings.get("auth.oidc")),
                                                    "scim": bool(auth.settings.get("auth.scim"))}}

    def identity_save(req):
        try:
            auth.oidc.identity.save_oidc(req.json().get("oidc") or {})
        except ValueError as exc:
            raise errors(exc)
        return identity_view(req)

    def scim_token_new(req):
        return {**identity_view(req), "new_token": auth.oidc.identity.new_scim_token()}

    def scim_token_remove(req):
        auth.oidc.identity.remove_scim_token()
        return identity_view(req)

    def password_reset(req):
        """Asks for a reset link: the same answer whether or not an account matched."""
        try:
            said = auth.request_reset(req.json().get("who"), auth.address_of(getattr(req, "client", ""), req.headers))
        except AuthError as exc:
            raise ApiError(exc.status, exc.message, exc.detail)
        return {"ok": True, "message": said}

    def password_reset_confirm(req):
        body = req.json()
        try:
            auth.reset_password(body.get("token"), body.get("password"))
        except ValueError as exc:
            raise errors(exc)
        return {"ok": True}

    def session_project(req):
        pid = req.json().get("project")
        if pid not in [x["id"] for x in req.user["projects"]]:
            raise ApiError(403, f"you have no access to project {pid}", {"project": "no access"})
        auth.set_project(auth.token_of(req.cookie), pid)
        return {"user": auth.context(req.user["name"], pid)}

    # ---------------- users ----------------

    def users(req, archived=False):
        return {"users": auth.users(archived=archived or req.arg("archived") in ("1", "true")), "roles": roles.list(), "auth": auth.has_users(),
                "session": auth.session_limits(),
                "projects": [{"id": x["id"], "name": x["name"], "archived": x["archived"]}
                             for x in projects.list(archived=True)]}

    def user_create(req):
        body = req.json()
        first = not auth.has_users()       # also a new first administrator when every user was lost (SEC-67)
        try:
            auth.create_user(body.get("name"), body.get("password"), platform_admin=first or bool(body.get("platform_admin")),
                             display=body.get("display") or "", email=body.get("email") or "",
                             project=body.get("project") or None, role=body.get("role") or None, temporary=not first)
        except ValueError as exc:
            raise errors(exc)
        if first:      # sign-in is on now: whoever created the first administrator is signed in as it
            token, max_age = auth.login(body.get("name"), body.get("password"))
            return Response(json.dumps(users(req)), headers=cookie_header(token, max_age))
        return users(req, archived=True)

    def user_update(req, name):
        body = req.json()
        try:
            auth.update_user(name, display=body.get("display"), email=body.get("email"),
                             platform_admin=body.get("platform_admin"), disabled=body.get("disabled"),
                             password=body.get("password") or None, by=req.user and req.user["name"],
                             mfa_reset=bool(body.get("mfa_reset")),
                             company_link=None if body.get("company_link") is None else bool(body["company_link"]))
        except KeyError:
            raise ApiError(404, f"no user {name}")
        except ValueError as exc:
            raise errors(exc)
        return users(req, archived=True)

    def user_archive(req, name):
        """GAP-90: archive a person (they cannot sign in; everything they did stays), or restore them (restore)."""
        restore = req.path.endswith("/restore")
        try:
            if restore:
                auth.restore_user(name)
            else:
                auth.archive_user(name, by=req.user and req.user["name"])
        except KeyError:
            raise ApiError(404, f"no user {name}")
        except ValueError as exc:
            raise errors(exc)
        return users(req, archived=True)

    def user_sign_out(req, name):
        """USR-C: end all of a person's sign-ins. Platform administrators only (the right that manages users)."""
        if not auth.has_users():
            raise ApiError(409, "sign-in is off: nobody is signed in")
        try:
            auth.sign_out_everywhere(name)
        except KeyError:
            raise ApiError(404, f"no user {name}")
        return users(req, archived=True)

    def account_sign_out(req):
        """USR-C: the person ends all of their own sign-ins, this one too."""
        name = (req.user or {}).get("name")
        if not name or not auth.get_user(name):
            raise ApiError(409, "sign-in is off: there is nothing to sign out of")
        return {"ok": True, "ended": auth.sign_out_everywhere(name)}

    def user_never_deleted(req, name):
        """GAP-90: a person's data is not deleted or erased from the platform: they are archived."""
        raise ApiError(403, "people are not deleted: archive the person instead (Administration › Users › Archive)")

    # ---------------- roles ----------------

    def role_list(req):
        return {"roles": [{**r, "members": projects.role_in_use(r["id"])} for r in roles.list()],
                "permissions": PERMISSIONS, "areas": [{"id": a, "name": n} for a, n in AREAS]}

    def role_create(req):
        body = req.json()
        perms = body.get("permissions")
        if perms is None and body.get("copy_of"):
            source = roles.get(body["copy_of"])
            if not source:
                raise ApiError(404, f"no role {body['copy_of']}")
            perms = source["permissions"]
        try:
            role = roles.create(body.get("name"), body.get("description") or "", perms if perms is not None else [])
        except ValueError as exc:
            raise errors(exc)
        return {**role_list(req), "created": role["id"]}

    def role_update(req, rid):
        body = req.json()
        try:
            roles.update(rid, name=body.get("name"), description=body.get("description"),
                         permissions=body.get("permissions"))
        except KeyError:
            raise ApiError(404, f"no role {rid}")
        except ValueError as exc:
            raise errors(exc)
        return role_list(req)

    def role_delete(req, rid):
        try:
            roles.delete(rid, projects.role_in_use(rid) + (auth.groups.role_in_use(rid) if auth.groups else 0))
        except KeyError:
            raise ApiError(404, f"no role {rid}")
        except ValueError as exc:
            raise errors(exc)
        return role_list(req)

    # ---------------- groups (GAP-25) ----------------

    def group_list(req):
        g = auth.groups
        return {"groups": g.list() if g else [], "enabled": bool(g and g.enabled()),
                "users": [u["name"] for u in auth.users()], "roles": roles.list(),
                "projects": [{"id": x["id"], "name": x["name"]} for x in projects.list()]}

    def group_body(req):
        if auth.groups is None:
            raise ApiError(404, "groups are not available here")
        body = req.json()
        members = body.get("members")
        if members is not None:
            if not isinstance(members, list):
                raise ApiError(400, "validation failed", {"members": "a list of user names"})
            unknown = [m for m in members if not auth.get_user(str(m))]
            if unknown:
                raise ApiError(400, "validation failed", {"members": "no user " + ", ".join(map(str, unknown[:5]))})
        return body

    def group_create(req):
        body = group_body(req)
        try:
            group = auth.groups.create(body.get("name"), body.get("description") or "", body.get("external"),
                                       members=body.get("members") or ())
        except ValueError as exc:
            raise errors(exc)
        return {**group_list(req), "created": group["id"]}

    def group_update(req, gid):
        body = group_body(req)
        try:
            auth.groups.update(gid, name=body.get("name"), description=body.get("description"),
                               external=body.get("external"))
            if body.get("members") is not None:
                auth.groups.set_members(gid, auth.members_with_archived(gid, body["members"]))
        except KeyError:
            raise ApiError(404, f"no group {gid}")
        except ValueError as exc:
            raise errors(exc)
        return group_list(req)

    def group_delete(req, gid):
        group_body(req)
        try:
            auth.groups.delete(gid)
        except KeyError:
            raise ApiError(404, f"no group {gid}")
        return group_list(req)

    def group_role_set(req, gid, pid):
        body = group_body(req)
        try:
            auth.groups.set_role(gid, pid, body.get("role"))
        except KeyError:
            raise ApiError(404, f"no group {gid}")
        except ValueError as exc:
            raise errors(exc)
        return group_list(req)

    def group_role_remove(req, gid, pid):
        group_body(req)
        try:
            auth.groups.remove_role(gid, pid)
        except KeyError:
            raise ApiError(404, f"no group {gid}")
        return group_list(req)

    # ---------------- a project's members ----------------

    def member_set(req, pid, name):
        role = req.json().get("role")
        problems = {}
        if not auth.get_user(name):
            problems["name"] = f"no user {name}"
        elif auth.get_user(name).get("archived"):
            problems["name"] = f"{name} is archived: restore them first"
        if not roles.exists(role):
            problems["role"] = "choose a role"
        if problems:
            raise ApiError(400, "validation failed", problems)
        try:
            return projects.set_member(pid, name, role)
        except KeyError:
            raise ApiError(404, f"no project {pid}")

    def member_remove(req, pid, name):
        try:
            return projects.remove_member(pid, name)
        except KeyError:
            raise ApiError(404, f"no project {pid}")

    # ---------------- a project's personas (a member holds at most one) ----------------

    def persona_apps(pid, apps):
        known = set(projects.persona_choices(pid))
        if isinstance(apps, list) and any(a not in known for a in apps):
            raise ApiError(400, "validation failed", {"apps": "choose from the project's applications"})

    def persona_create(req, pid):
        body = req.json()
        persona_apps(pid, body.get("apps"))
        try:
            return projects.persona_create(pid, body.get("name"), body.get("apps"))
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        except ValueError as exc:
            raise errors(exc)

    def persona_update(req, pid, persona):
        body = req.json()
        if body.get("apps") is not None:
            persona_apps(pid, body["apps"])
        try:
            return projects.persona_update(pid, persona, name=body.get("name"), apps=body.get("apps"))
        except KeyError:
            raise ApiError(404, f"no persona {persona} in project {pid}")
        except ValueError as exc:
            raise errors(exc)

    def persona_delete(req, pid, persona):
        try:
            return projects.persona_delete(pid, persona)
        except KeyError:
            raise ApiError(404, f"no persona {persona} in project {pid}")
        except ValueError as exc:
            raise errors(exc)

    def member_persona(req, pid, name):
        try:
            return projects.set_persona(pid, name, req.json().get("persona") or None)
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        except ValueError as exc:
            raise errors(exc)

    add("GET", "/api/session", session)
    add("POST", "/api/login", login)
    add("POST", "/api/logout", logout)
    add("POST", "/api/account/password", account_password)
    add("POST", "/api/password-reset", password_reset)
    add("GET", "/api/oidc/start", oidc_start)
    add("GET", "/api/oidc/callback", oidc_callback)
    add("POST", "/api/oidc/code", oidc_code)
    add("GET", "/api/identity", identity_view)
    add("PUT", "/api/identity", identity_save)
    add("POST", "/api/identity/scim-token", scim_token_new)
    add("POST", "/api/identity/scim-token/remove", scim_token_remove)
    add("GET", "/api/account/mfa", account_mfa)
    add("GET", "/api/account/preferences", account_preferences)
    add("PUT", "/api/account/preferences", account_preferences_save)
    add("POST", "/api/account/sign-out-everywhere", account_sign_out)       # USR-C
    add("POST", "/api/account/mfa/setup", account_mfa_setup)
    add("POST", "/api/account/mfa/enable", account_mfa_enable)
    add("POST", "/api/account/mfa/disable", account_mfa_disable)
    add("POST", "/api/account/mfa/recovery", account_mfa_recovery)
    add("POST", "/api/password-reset/confirm", password_reset_confirm)
    add("POST", "/api/session/project", session_project)
    add("GET", "/api/users", users)
    add("POST", "/api/users", user_create)
    add("PUT", "/api/users/{name}", user_update)
    add("POST", "/api/users/{name}/archive", user_archive)       # GAP-90
    add("POST", "/api/users/{name}/sign-out", user_sign_out)       # USR-C
    add("POST", "/api/users/{name}/restore", user_archive)
    add("POST", "/api/users/{name}/delete", user_never_deleted)
    add("POST", "/api/users/{name}/erase", user_never_deleted)
    add("GET", "/api/groups", group_list)
    add("POST", "/api/groups", group_create)
    add("PUT", "/api/groups/{gid}", group_update)
    add("POST", "/api/groups/{gid}/delete", group_delete)
    add("PUT", "/api/groups/{gid}/roles/{pid}", group_role_set)
    add("POST", "/api/groups/{gid}/roles/{pid}/remove", group_role_remove)
    add("GET", "/api/roles", role_list)
    add("POST", "/api/roles", role_create)
    add("PUT", "/api/roles/{rid}", role_update)
    add("POST", "/api/roles/{rid}/delete", role_delete)
    add("PUT", "/api/projects/{pid}/members/{name}", member_set)
    add("POST", "/api/projects/{pid}/members/{name}/remove", member_remove)
    add("PUT", "/api/projects/{pid}/members/{name}/persona", member_persona)
    add("POST", "/api/projects/{pid}/personas", persona_create)
    add("PUT", "/api/projects/{pid}/personas/{persona}", persona_update)
    add("POST", "/api/projects/{pid}/personas/{persona}/delete", persona_delete)
