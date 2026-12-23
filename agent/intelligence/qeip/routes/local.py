"""
Routes: what a tester's local program uses (DEC-41). Each is for a signed-in person or an access token; the project is
the request's; every write is audited. The server never writes generated tests into a framework folder: a tester's
program reads a build's delivery and writes it into the tester's own copy (agent/src/valiqe_local.py).

    GET  /api/local/whoami                       who the token is, its project and what it may do
    GET  /api/local/frameworks                   the project's frameworks (no server folders), with where their results go
    GET  /api/local/deliveries                   the project's deliveries (?all=1: every one, else the person's own;
                                                 ?job=, ?framework=); each says whether this person has fetched it
    GET  /api/local/deliveries/{did}             one delivery's file list
    GET  /api/local/deliveries/{did}/files       its files, base64
    POST /api/local/deliveries/{did}/fetched     the person's program wrote it into their copy (audited)
    POST /api/local/results                      {framework, name, exit_code, files: [{path, content}]}: a run's results
                                                 from the tester's machine, stored as a suite run of the project
"""

from qeip.local_sync import SyncError
from qeip.routes.common import _errors
from qeip.web import ApiError


def register(k):
    router, p, add = k.router, k.p, k.add

    def who(req):
        user = getattr(req, "user", None)
        return user["name"] if isinstance(user, dict) and user.get("name") else "local"

    def framework_row(row):
        git = row.get("git")
        try:
            results, fmt = p.local_sync.results_map(row)
        except SyncError:
            results = fmt = None
        return {"name": row["name"], "kind": row["kind"], "target": row.get("target"),
                "git": ({"url": git.get("url"), "branch": git.get("branch"), "subdir": git.get("subdir") or ""}
                        if git else None),
                "results_file": results, "results_format": fmt}

    def whoami(req):
        user = getattr(req, "user", None)
        user = user if isinstance(user, dict) else {}
        return {"name": who(req), "project": user.get("project"), "project_name": user.get("project_name"),
                "permissions": sorted(user.get("perms") or []), "token": (user.get("token") or {}).get("name")}

    def frameworks(req):
        return {"frameworks": [framework_row(r) for r in p.frameworks.list()]}

    def deliveries(req):
        everything = req.arg("all") in ("1", "true")
        out = {"deliveries": p.local_sync.listing(who(req), everything, req.arg("job"), req.arg("framework"))}
        if req.arg("job"):          # why the build's tests were not offered, when they were not
            out["refused"] = p.local_sync.refused(req.arg("job"))
        return out

    def delivery(req, did):
        try:
            row = p.local_sync.manifest(did)
        except KeyError:
            raise ApiError(404, "no such delivery in this project")
        return {**row, "fetched": p.local_sync.fetched(did).get(who(req))}

    def delivery_files(req, did):
        try:
            return p.local_sync.contents(did)
        except KeyError:
            raise ApiError(404, "no such delivery in this project")

    def delivery_fetched(req, did):
        try:
            p.local_sync.mark_fetched(did, who(req))
        except KeyError:
            raise ApiError(404, "no such delivery in this project")
        p.store.audit("delivery_fetched", did, after={"by": who(req), "delivery": did})
        return {"delivery": did, "fetched": True}

    def results(req):
        body = req.json()
        body = body if isinstance(body, dict) else {}
        try:
            job, skipped = p.local_sync.receive(who(req), body.get("framework"), body.get("files"), body.get("name"),
                                       body.get("exit_code") or 0)
        except KeyError:
            raise ApiError(404, "no such framework in this project")
        except (ValueError, TypeError) as exc:     # SyncError is a ValueError
            raise _errors(exc)
        p.store.audit("local_results_received", job, after={"framework": body.get("framework"), "by": who(req),
                                                              "files": len(body.get("files") or []) - len(skipped)})
        return {"job": job, "skipped": skipped}

    add("GET", "/api/local/whoami", whoami)
    add("GET", "/api/local/frameworks", frameworks)
    add("GET", "/api/local/deliveries", deliveries)
    add("GET", "/api/local/deliveries/{did}", delivery)
    add("GET", "/api/local/deliveries/{did}/files", delivery_files)
    add("POST", "/api/local/deliveries/{did}/fetched", delivery_fetched)
    add("POST", "/api/local/results", results)
