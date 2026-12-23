"""
Routes: CI pipelines (GAP-16) - a person's access tokens, waiting for a run's verdict, and a run's JUnit XML.

    GET  /api/access-tokens                 one's own tokens (?all=1: a platform administrator sees every one) and,
                                            per project, the permissions one may give a token there
    POST /api/access-tokens                 {name, project, permissions, days}: the token, shown once
    POST /api/access-tokens/{tid}/revoke    its owner, or a platform administrator
    POST /api/access-tokens/{tid}/permissions  {permissions}: its owner adds ones VALIQE gained since it was made
                                            (each listed token's "can_add"), never beyond their own (GAP-42)
    GET  /api/jobs/{job_id}/wait?seconds=N  the job's verdict once it ended, or after N seconds (done false); "logs"
                                            says when the caller's technical logs are left out (GAP-42)
    GET  /api/jobs/{job_id}/junit           the job's results as JUnit XML (stage logs of failures, or the
                                            property "valiqe.logs" saying they were left out)

A token is made and revoked only by a signed-in person (never with a token: auth.Auth._token_user). Starting a
run is the usual POST /api/run or /api/suite-runs, or the project's deploy webhook (routes/admin.py), which also
takes an access token holding "Start runs" (exec.run).
"""

from qeip import ci
from qeip.access_tokens import looks_like
from qeip.permissions import permission_label
from qeip.routes.common import _errors, _int_arg, _job_or_404
from qeip.web import ApiError, Response


def register(k):
    router, p, add = k.router, k.p, k.add

    def person(req):
        user = getattr(req, "user", None)
        if not isinstance(user, dict) or user.get("local") or not p.auth.enabled():
            raise ApiError(400, "sign-in is off: the API needs no token until a platform administrator turns "
                                "sign-in on")
        return user

    def grantable(user):
        """{project id: the permissions the person holds there} (what a token of theirs may get)."""
        out = {}
        for proj in user.get("projects") or []:
            ctx = p.auth.context(user["name"], proj["id"])
            if ctx and ctx["project"] == proj["id"]:
                out[proj["id"]] = ctx["perms"]
        return out

    def tokens_get(req):
        user = person(req)
        every = req.arg("all") in ("1", "true") and user["platform_admin"]
        mine = grantable(user)
        rows = p.access_tokens.list(None if every else user["name"])
        for row in rows:        # GAP-42: what VALIQE gained since the token was made, that its owner may give it
            offer = p.access_tokens.could_add(p.access_tokens.raw(row["id"]), mine.get(row["project"])) \
                if row["owner"] == user["name"] else []
            row["can_add"] = [{"id": perm, "label": permission_label(perm)} for perm in offer]
        return {"tokens": rows, "projects": [{"id": pid, "permissions": perms} for pid, perms in mine.items()]}

    def tokens_add(req, tid):
        user = person(req)
        row = p.access_tokens.get(tid)
        if row is None or row["owner"] != user["name"]:
            raise ApiError(404, "no such token of yours")
        body = req.json()
        body = body if isinstance(body, dict) else {}
        try:
            row, added = p.access_tokens.add(tid, user["name"], body.get("permissions"),
                                             grantable(user).get(row["project"]) or [])
        except KeyError:
            raise ApiError(404, "no such token of yours")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("access_token_permissions_added", tid,
                      before={"permissions": sorted(set(row["permissions"]) - set(added))},
                      after={"name": row["name"], "project": row["project"], "permissions": row["permissions"],
                             "added": added})
        return {"row": row, "added": added}

    def tokens_new(req):
        user = person(req)
        body = req.json()
        body = body if isinstance(body, dict) else {}
        project = str(body.get("project") or user.get("project") or "")
        allowed = grantable(user).get(project)
        if allowed is None:
            raise ApiError(403, f"you have no access to project {project}", {"project": "no access"})
        try:
            token, row = p.access_tokens.create(user["name"], project, body.get("permissions"), body.get("name"),
                                                body.get("days"), allowed)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("access_token_made", row["id"], after={k: row[k] for k in
                                                             ("name", "project", "permissions", "expires_at")})
        return {"token": token, "row": row, "shown_once": True}

    def tokens_revoke(req, tid):
        user = person(req)
        row = p.access_tokens.get(tid)
        if row is None or (row["owner"] != user["name"] and not user["platform_admin"]):
            raise ApiError(404, "no such token of yours")
        row = p.access_tokens.revoke(tid, user["name"])
        p.store.audit("access_token_revoked", tid, after={"name": row["name"], "owner": row["owner"],
                                                          "project": row["project"]})
        return {"row": row}

    def job_wait(req, job_id):
        _job_or_404(p, job_id)
        out = ci.wait(p.store, job_id, _int_arg(req, "seconds", 60, 0, ci.WAIT_MAX))
        if out is None:
            raise ApiError(404, f"no job {job_id}")
        out["then"] = [t["id"] for t in p.store.jobs_after(job_id)]
        note = ci.logs_left_out(getattr(req, "user", None))
        out["logs"] = {"included": False, "why": note} if note else {"included": True}
        return out

    def job_junit(req, job_id):
        job = _job_or_404(p, job_id)
        xml = ci.junit_xml(job, p.run_history.first_failures([job_id]), ci.logs_left_out(getattr(req, "user", None)))
        return Response(xml.encode("utf-8"), content_type="application/xml; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="valiqe-{job_id}.xml"'})

    # a valid access token stands in for the pages' X-Requested-With mark (a browser never sends it by itself)
    if hasattr(router, "allow_bearer"):
        router.allow_bearer("/api/", lambda token: looks_like(token) and p.access_tokens.find(token) is not None)
    add("GET", "/api/access-tokens", tokens_get)
    add("POST", "/api/access-tokens", tokens_new)
    add("POST", "/api/access-tokens/{tid}/revoke", tokens_revoke)
    add("POST", "/api/access-tokens/{tid}/permissions", tokens_add)
    add("GET", "/api/jobs/{job_id}/wait", job_wait)
    add("GET", "/api/jobs/{job_id}/junit", job_junit)
