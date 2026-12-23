"""
Routes: backup and restore (GAP-20, qeip/backup.py) - platform administrators only.

    GET  /api/backups                    every backup, newest first (each says whether it holds secrets)
    POST /api/backups                    {secrets: false}: a new backup of the database, settings and pipeline folders
    GET  /api/backups/{name}/download    the backup's zip (audited)
    POST /api/backups/upload             {file: "<base64 of a backup zip>"}: checked (a VALIQE backup, no path outside
                                         the restore folders, not from a newer database, size-limited), then listed
    POST /api/backups/{name}/restore     {confirm: "<the backup's name>"}: a backup of the current state first
    GET  /api/paths/check                {missing: [{kind, name, path, detail}]}: folders the settings point at that are
                                         not there (after a restore on another machine) (GAP-98)
    GET  /api/maintenance                {maintenance, running, queued, safe_to_stop} (GAP-95)
    POST /api/maintenance                {on: true|false}: no job starts (queued ones wait) so running ones finish
                                         before an upgrade or a reboot; /api/health/detail says it too
    GET  /api/projects/{pid}/export      the project as a file (zip)
    POST /api/projects/import            {file: "<base64 of an exported file>", replace: false}: a new id when the
                                         project's id is taken, unless replace (asked on the screen first)
"""

import base64
import binascii

from qeip import permissions
from qeip.backup import CONTENTS
from qeip.routes.common import _errors
from qeip.web import ApiError, Response


def register(k):
    p, add = k.p, k.add

    def held_note(out):
        """NEW-181: says which environments' "Runs need approval" stayed as it was (only an administrator sets it)."""
        held = out.get("approval_marks_held") or []
        if not held:
            return ""
        return (" “Runs need approval” is set by administrators only, so it stayed as it was on "
                + ", ".join(f"{h['app']} {h['env']} ({'still asks' if h['mark'] == 'kept' else 'not set'})" for h in held)
                + ".")

    def by(req):
        return req.user["name"] if isinstance(getattr(req, "user", None), dict) else "local"

    def backups_get(req):
        from qeip import upgrade
        return {"backups": p.backups.list(), "scope": p.backups.scope(),
                "upgrade_copies": upgrade.copies(p.paths.data)}      # the way back after an upgrade (GAP-92)

    def backups_new(req):
        body = req.json()
        secrets = bool((body or {}).get("secrets")) if isinstance(body, dict) else False
        try:
            row = p.backups.create(by(req), secrets=secrets)
        except ValueError as exc:
            raise _errors(exc)
        said = (("This backup holds the secrets files (passwords, tokens): keep it as safe as they are. "
                 if secrets else "Secrets files (passwords, tokens) were left out. ") + CONTENTS)
        if row.get("skipped"):
            said = (f"Warning: {len(row['skipped'])} file(s) could not be read and are NOT in this backup ("
                    + ", ".join(x["name"] for x in row["skipped"][:5]) + "). Try again when nothing is using them. ") + said
        return {"backup": row, "message": said, "backups": p.backups.list()}

    def backup_restore(req, name):
        body = req.json()
        try:
            out = p.backups.restore(name, by(req), confirm=(body or {}).get("confirm") if isinstance(body, dict) else None,
                                    may_approve=permissions.may_decide_approvals(req.user))
        except KeyError:
            raise ApiError(404, f"no backup {name}")
        except ValueError as exc:
            raise _errors(exc)
        return {**out, "message": f"Restored {name}. The state before it is kept as {out['safety_backup']}. "
                                  f"Restart VALIQE so every screen reads the restored settings." + held_note(out)}

    def backup_download(req, name):
        try:
            data, name = p.backups.read(name)
        except KeyError:
            raise ApiError(404, f"no backup {name}")
        p.store.audit("backup_downloaded", name, after={"size": len(data)}, actor=by(req))
        return Response(data, content_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def backup_upload(req):
        body = req.json()
        body = body if isinstance(body, dict) else {}
        try:
            data = base64.b64decode(str(body.get("file") or ""), validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "file: the backup file, base64-encoded")
        try:
            row = p.backups.import_file(data, by(req))
        except ValueError as exc:
            raise _errors(exc)
        return {"backup": row, "message": f"Uploaded as {row['name']}. Restore it from the list when you are ready.",
                "backups": p.backups.list()}

    def project_export(req, pid):
        try:
            data, filename = p.backups.export_project(pid, by(req))
        except KeyError:
            raise ApiError(404, f"no project {pid}")
        return Response(data, content_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    def project_import(req):
        body = req.json()
        body = body if isinstance(body, dict) else {}
        try:
            data = base64.b64decode(str(body.get("file") or ""), validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "file: the exported file, base64-encoded")
        try:
            out = p.backups.import_project(data, by(req), users={u["name"] for u in p.auth.users(archived=True)},
                                           replace=bool(body.get("replace")),
                                           may_approve=permissions.may_decide_approvals(req.user))
        except ValueError as exc:
            raise _errors(exc)
        left = out["members_left_out"]
        return {**out, "message": f"Imported as {out['name']}"
                                  + (f" (left out members who are not users here: {', '.join(left)})" if left else "")
                                  + "." + held_note(out)}

    def maintenance_state():
        running = [j["id"] for j in p.store.active_jobs() if j["status"] == "RUNNING"]
        on = bool(p.runner.draining)
        return {"maintenance": on, "running": running, "queued": sum(1 for j in p.store.active_jobs()
                                                                      if j["status"] == "QUEUED"),
                "safe_to_stop": on and not running}

    def maintenance_get(req):
        return maintenance_state()

    def maintenance_set(req):
        body = req.json()
        if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
            raise ApiError(400, "send {\"on\": true} to stop starting jobs before an upgrade, {\"on\": false} to go on")
        p.runner.drain(body["on"])
        p.store.audit("maintenance_on" if body["on"] else "maintenance_off", "server", after=maintenance_state(),
                      actor=by(req))
        return maintenance_state()

    def paths_check(req):
        from qeip import path_check
        return {"missing": path_check.missing(p)}

    add("GET", "/api/paths/check", paths_check)
    add("GET", "/api/maintenance", maintenance_get)
    add("POST", "/api/maintenance", maintenance_set)
    add("GET", "/api/backups", backups_get)
    add("POST", "/api/backups", backups_new)
    add("POST", "/api/backups/upload", backup_upload)
    add("GET", "/api/backups/{name}/download", backup_download)
    add("POST", "/api/backups/{name}/restore", backup_restore)
    add("GET", "/api/projects/{pid}/export", project_export)
    add("POST", "/api/projects/import", project_import)
