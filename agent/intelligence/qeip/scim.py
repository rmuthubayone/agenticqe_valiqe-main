"""
Directory sync through SCIM 2.0 (GAP-25, RFC 7643 / 7644): the company directory adds, changes, disables and
removes VALIQE users and groups.

A platform administrator turns it on (Platform settings › Sign-in › Directory sync, auth.scim) and makes a token
(Administration › Users › Company sign-in › Directory sync: shown once, kept in data/identity.secrets.json). The
directory calls <portal>/api/scim/v2 with "Authorization: Bearer <token>".

    /Users, /Users/{id}      GET (filter: userName / externalId / emails.value eq "..."), POST, PUT, PATCH, DELETE
    /Groups, /Groups/{id}    GET (filter: displayName / externalId eq "..."), POST, PUT, PATCH, DELETE
    /ServiceProviderConfig   what this service supports

A user's id is their VALIQE name (userName). A user the directory adds has no password (they sign in through the
company, oidc.py) and no project rights; "active": false disables them (their sessions end). A group's members are
users' ids; the directory keeps who is in a group, a platform administrator gives the group its role per project
(groups.py). Every change goes through auth.py and groups.py, so it is audited, with "directory sync" as the actor.

The directory changes only the company's people (SEC-57, directory_owns): a user the directory or the company
sign-in added, or one linked to a company account, and never a platform administrator. Changing, disabling or
removing anyone else, or putting them into or out of a group, is refused (403) and audited
("directory_sync_refused"); a group's members the directory does not own stay in it when it sends a new list.

Usage (routes/access.py):
    register_scim_routes(router, auth, groups, identity, settings, Response)
"""

import json
import re
import time

from qeip.auth import ACTOR, COMPANY_ONLY

BASE = "/api/scim/v2"
USER = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERROR = "urn:ietf:params:scim:api:messages:2.0:Error"
PATCH_OP = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
CONTENT_TYPE = "application/scim+json"
ACTOR_NAME = "directory sync"
MAX_COUNT = 200
FILTER = re.compile(r'^\s*([A-Za-z][\w.:]*)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)
MEMBER_PATH = re.compile(r'^members\[\s*value\s+eq\s+"([^"]*)"\s*\]$', re.IGNORECASE)


class ScimError(Exception):
    def __init__(self, status, detail, scim_type=None):
        super().__init__(detail)
        self.status, self.detail, self.scim_type = status, detail, scim_type


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if isinstance(ts, (int, float)) else None


def _bool(value):
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _email_of(value):
    """The primary (else first) address of a SCIM emails list."""
    if isinstance(value, str):
        return value
    items = [e for e in value or [] if isinstance(e, dict) and e.get("value")]
    primary = [e for e in items if _bool(e.get("primary"))]
    return (primary or items or [{"value": ""}])[0]["value"]


def _display_of(body, current=""):
    name = body.get("name") if isinstance(body.get("name"), dict) else {}
    joined = " ".join(x for x in (name.get("givenName"), name.get("familyName")) if x)
    return body.get("displayName") or name.get("formatted") or joined or current


def directory_owns(user):
    """True for a user the directory may change: never a platform administrator; someone the directory or the
    company sign-in added, or a user linked to a company account (SEC-57)."""
    if not user or user.get("platform_admin"):
        return False
    return user.get("source") in COMPANY_ONLY or bool(user.get("company_subject"))


def register_scim_routes(router, auth, groups, identity, settings, Response):
    add = router.add
    # the directory's token stands in for the portal pages' mark on these routes only (web.check_request_origin);
    # a route collector that serves no requests (tests listing the routes) takes no such rule
    if hasattr(router, "allow_bearer"):
        router.allow_bearer("/api/scim/", lambda token: bool(settings.get("auth.scim")) and identity.scim_token_ok(token))

    def reply(data, status=200):
        return Response(json.dumps(data) if data is not None else b"", status=status, content_type=CONTENT_TYPE)

    def fail(status, detail, scim_type=None):
        body = {"schemas": [ERROR], "status": str(status), "detail": detail}
        if scim_type:
            body["scimType"] = scim_type
        resp = reply(body, status)
        if status == 401:
            resp.headers["WWW-Authenticate"] = 'Bearer realm="VALIQE directory sync"'
        return resp

    def guarded(fn):
        """Directory sync on, the right bearer token; the changes are the directory's (the audit's actor)."""
        def handler(req, **params):
            if not settings.get("auth.scim"):
                return fail(404, "directory sync is off")
            given = str(req.headers.get("Authorization") or "")
            token = given[7:].strip() if given[:7].lower() == "bearer " else ""
            if not identity.scim_token_ok(token):
                return fail(401, "a valid bearer token is needed")
            mark = ACTOR.set(ACTOR_NAME)
            try:
                return fn(req, **params)
            except ScimError as exc:
                return fail(exc.status, exc.detail, exc.scim_type)
            finally:
                ACTOR.reset(mark)
        return handler

    def body_of(req):
        try:
            body = req.json()
        except Exception:                     # noqa: BLE001 - web.ApiError for a body that is not JSON
            raise ScimError(400, "the body is not JSON", "invalidSyntax")
        if not isinstance(body, dict):
            raise ScimError(400, "the body is not a JSON object", "invalidSyntax")
        return body

    def page(req, items, render):
        try:
            start = max(1, int(req.arg("startIndex", 1)))
            count = min(MAX_COUNT, max(0, int(req.arg("count", MAX_COUNT))))
        except ValueError:
            raise ScimError(400, "startIndex and count are numbers", "invalidValue")
        chosen = items[start - 1:start - 1 + count]
        return reply({"schemas": [LIST], "totalResults": len(items), "startIndex": start,
                      "itemsPerPage": len(chosen), "Resources": [render(x) for x in chosen]})

    def matcher(req, fields):
        text = req.arg("filter")
        if not text:
            return lambda item: True
        found = FILTER.match(text)
        if not found or found.group(1).lower() not in fields:
            raise ScimError(400, f"filter not supported: {text[:100]}", "invalidFilter")
        get, wanted = fields[found.group(1).lower()], found.group(2).replace('\\"', '"')
        return lambda item: str(get(item) or "").lower() == wanted.lower()

    # ---------------- users ----------------

    def owned(name, change):
        """The user exists and the directory may change them; else 404, or 403 and the refusal audited."""
        u = auth.get_user(name)
        if not u:
            raise ScimError(404, f"no user {name}")
        if not directory_owns(u):
            why = "platform administrator" if u.get("platform_admin") else "user not from the company directory"
            auth.store.audit("directory_sync_refused", name, after={"change": change, "why": why})
            raise ScimError(403, f"directory sync does not change {name}: a {why} is managed in VALIQE")
        return u

    def user_res(name):
        u = auth.get_user(name)
        if not u:
            raise ScimError(404, f"no user {name}")
        res = {"schemas": [USER], "id": name, "userName": name, "displayName": u.get("display") or name,
               "name": {"formatted": u.get("display") or name}, "active": not (u.get("disabled") or u.get("archived")),
               "emails": [{"value": u["email"], "primary": True, "type": "work"}] if u.get("email") else [],
               "groups": [{"value": g["id"], "display": g["name"], "$ref": f"{BASE}/Groups/{g['id']}"}
                          for g in groups.of_user(name)],
               "meta": {"resourceType": "User", "created": _iso(u.get("created_at")),
                        "location": f"{BASE}/Users/{name}"}}
        if u.get("external_id"):
            res["externalId"] = u["external_id"]
        return res

    def users_list(req):
        match = matcher(req, {"username": lambda u: u["name"], "id": lambda u: u["name"],
                              "externalid": lambda u: u.get("external_id"), "emails.value": lambda u: u.get("email"),
                              "emails": lambda u: u.get("email")})
        return page(req, [u for u in auth.users(archived=True) if match(u)], lambda u: user_res(u["name"]))

    def user_get(req, uid):
        return reply(user_res(uid))

    def user_create(req):
        body = body_of(req)
        name = str(body.get("userName") or "").strip()
        if auth.get_user(name):
            raise ScimError(409, f"user {name} exists", "uniqueness")
        try:
            auth.add_external_user(name, "scim", display=_display_of(body), email=_email_of(body.get("emails")),
                                   external_id=body.get("externalId") or "",
                                   disabled="active" in body and not _bool(body["active"]))
        except ValueError as exc:
            raise ScimError(400, "; ".join(f"{k}: {v}" for k, v in exc.args[0].items()), "invalidValue")
        return reply(user_res(name), 201)

    def change_user(name, display=None, email=None, active=None, external_id=None):
        owned(name, "user")
        try:
            if active and (auth.get_user(name) or {}).get("archived"):
                auth.restore_user(name)          # the directory says active again: the person is restored (audited)
            auth.update_user(name, display=display, email=email, external_id=external_id,
                             disabled=None if active is None else not active)
        except ValueError as exc:
            raise ScimError(400, "; ".join(f"{k}: {v}" for k, v in exc.args[0].items()), "mutability")

    def user_put(req, uid):
        body = body_of(req)
        owned(uid, "user")
        if body.get("userName") and body["userName"] != uid:
            raise ScimError(400, "userName cannot change", "mutability")
        change_user(uid, display=_display_of(body, uid), email=_email_of(body.get("emails")),
                    active=_bool(body["active"]) if "active" in body else None,
                    external_id=body.get("externalId"))
        return reply(user_res(uid))

    def user_patch(req, uid):
        owned(uid, "user")
        for op, path, value in operations(req):
            fields = {path: value} if path else (value if isinstance(value, dict) else {})
            for key, val in fields.items():
                key_l = key.lower()
                if key_l == "active":
                    change_user(uid, active=_bool(val) if op != "remove" else True)
                elif key_l in ("displayname", "name.formatted"):
                    change_user(uid, display="" if op == "remove" else str(val or ""))
                elif key_l == "name" and isinstance(val, dict):
                    change_user(uid, display=_display_of({"name": val}))
                elif key_l == "externalid":
                    change_user(uid, external_id="" if op == "remove" else str(val or ""))
                elif key_l.startswith("emails"):
                    change_user(uid, email="" if op == "remove" else
                                (_email_of(val) if not isinstance(val, str) else val))
                elif key_l == "username" and val != uid:
                    raise ScimError(400, "userName cannot change", "mutability")
                # other attributes (title, locale, extensions) are not kept here
        return reply(user_res(uid))

    def user_delete(req, uid):
        """A directory's removal archives the person (GAP-90): nothing is deleted; the account stops working."""
        owned(uid, "removal")
        try:
            auth.archive_user(uid)
        except KeyError:
            raise ScimError(404, f"no user {uid}")
        except ValueError as exc:
            raise ScimError(400, "; ".join(map(str, exc.args[0].values())), "mutability")
        return reply(None, 204)

    # ---------------- groups ----------------

    def group_res(gid, members=True):
        g = groups.get(gid)
        if not g:
            raise ScimError(404, f"no group {gid}")
        res = {"schemas": [GROUP], "id": gid, "displayName": g["name"],
               "meta": {"resourceType": "Group", "created": _iso(g.get("created_at")),
                        "location": f"{BASE}/Groups/{gid}"}}
        if members:
            res["members"] = [{"value": m, "display": m, "$ref": f"{BASE}/Users/{m}"} for m in g["members"]]
        if g.get("external_id"):
            res["externalId"] = g["external_id"]
        return res

    def wants_members(req):
        return "members" not in str(req.arg("excludedAttributes") or "").lower()

    def groups_list(req):
        match = matcher(req, {"displayname": lambda g: g["name"], "id": lambda g: g["id"],
                              "externalid": lambda g: g.get("external_id")})
        with_members = wants_members(req)
        return page(req, [g for g in groups.list() if match(g)], lambda g: group_res(g["id"], with_members))

    def group_get(req, gid):
        return reply(group_res(gid, wants_members(req)))

    def member_ids(value):
        ids = [str(m.get("value")) for m in (value or []) if isinstance(m, dict) and m.get("value")]
        unknown = [m for m in ids if not auth.get_user(m)]
        if unknown:
            raise ScimError(400, "no user " + ", ".join(unknown[:5]), "invalidValue")
        return ids

    def join(gid, user):
        owned(user, "group membership")
        groups.add_member(gid, user)

    def leave(gid, user):
        if auth.get_user(user):              # a user already gone leaves the group freely
            owned(user, "group membership")
        groups.remove_member(gid, user)

    def set_members(gid, ids):
        """The directory's list, plus the members it does not own (they stay); it adds only those it owns."""
        now = set((groups.get(gid) or {}).get("members") or [])
        for m in set(ids) - now:
            owned(m, "group membership")
        kept = [m for m in now - set(ids) if auth.get_user(m) and not directory_owns(auth.get_user(m))]
        groups.set_members(gid, auth.members_with_archived(gid, list(ids) + kept))

    def group_create(req):
        body = body_of(req)
        name = str(body.get("displayName") or "").strip()
        if groups.find(name=name):
            raise ScimError(409, f"group {name} exists", "uniqueness")
        ids = member_ids(body.get("members"))
        for m in ids:
            owned(m, "group membership")
        try:
            g = groups.create(name, external_id=body.get("externalId") or "", members=ids)
        except ValueError as exc:
            raise ScimError(400, "; ".join(map(str, exc.args[0].values())), "invalidValue")
        return reply(group_res(g["id"]), 201)

    def rename(gid, name=None, external_id=None):
        try:
            groups.update(gid, name=name, external_id=external_id)
        except ValueError as exc:
            raise ScimError(400, "; ".join(map(str, exc.args[0].values())), "invalidValue")

    def group_put(req, gid):
        body = body_of(req)
        if not groups.get(gid):
            raise ScimError(404, f"no group {gid}")
        rename(gid, name=body.get("displayName") or None, external_id=body.get("externalId"))
        set_members(gid, member_ids(body.get("members")))
        return reply(group_res(gid))

    def group_patch(req, gid):
        if not groups.get(gid):
            raise ScimError(404, f"no group {gid}")
        for op, path, value in operations(req):
            one = MEMBER_PATH.match(path or "")
            if one and op == "remove":
                leave(gid, one.group(1))
            elif (path or "").lower() == "members":
                if op == "add":
                    for m in member_ids(value):
                        join(gid, m)
                elif op == "remove":
                    if value:
                        for m in [str(m.get("value")) for m in value if isinstance(m, dict)]:
                            leave(gid, m)
                    else:
                        set_members(gid, [])
                else:
                    set_members(gid, member_ids(value))
            elif (path or "").lower() == "displayname":
                rename(gid, name=str(value or ""))
            elif (path or "").lower() == "externalid":
                rename(gid, external_id="" if op == "remove" else str(value or ""))
            elif not path and isinstance(value, dict):
                if value.get("displayName"):
                    rename(gid, name=value["displayName"])
                if "externalId" in value:
                    rename(gid, external_id=str(value["externalId"] or ""))
                if "members" in value:
                    ids = member_ids(value["members"])
                    if op == "add":
                        for m in ids:
                            join(gid, m)
                    else:
                        set_members(gid, ids)
            else:
                raise ScimError(400, f"path not supported: {str(path)[:100]}", "invalidPath")
        return reply(group_res(gid, wants_members(req)))

    def group_delete(req, gid):
        try:
            groups.delete(gid)
        except KeyError:
            raise ScimError(404, f"no group {gid}")
        return reply(None, 204)

    # ---------------- shared ----------------

    def operations(req):
        body = body_of(req)
        ops = body.get("Operations")
        if not isinstance(ops, list) or not ops:
            raise ScimError(400, "a PatchOp with Operations is needed", "invalidSyntax")
        out = []
        for item in ops:
            op = str((item or {}).get("op") or "").lower()
            if op not in ("add", "replace", "remove"):
                raise ScimError(400, f"op not supported: {op}", "invalidSyntax")
            out.append((op, item.get("path"), item.get("value")))
        return out

    def service_config(req):
        return reply({"schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
                      "patch": {"supported": True}, "bulk": {"supported": False, "maxOperations": 0,
                                                             "maxPayloadSize": 0},
                      "filter": {"supported": True, "maxResults": MAX_COUNT},
                      "changePassword": {"supported": False}, "sort": {"supported": False},
                      "etag": {"supported": False},
                      "authenticationSchemes": [{"type": "oauthbearertoken", "name": "Bearer token",
                                                 "description": "The token made in Administration › Users"}]})

    for method, pattern, fn in (
            ("GET", "/Users", users_list), ("POST", "/Users", user_create),
            ("GET", "/Users/{uid}", user_get), ("PUT", "/Users/{uid}", user_put),
            ("PATCH", "/Users/{uid}", user_patch), ("DELETE", "/Users/{uid}", user_delete),
            ("GET", "/Groups", groups_list), ("POST", "/Groups", group_create),
            ("GET", "/Groups/{gid}", group_get), ("PUT", "/Groups/{gid}", group_put),
            ("PATCH", "/Groups/{gid}", group_patch), ("DELETE", "/Groups/{gid}", group_delete),
            ("GET", "/ServiceProviderConfig", service_config)):
        add(method, BASE + pattern, guarded(fn))
