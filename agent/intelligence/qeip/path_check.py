"""
Folders the settings point at that are not there (GAP-98). Settings, registered frameworks, projects and crawl configs
can hold absolute folders of the machine they were made on; a backup carries them unchanged, so after a restore on
another machine (or after a folder was moved) they point nowhere. `missing(platform)` lists what is missing, so an
administrator sees it at once: after every restore (the restore's answer and an event), at every start (an event), on
the health detail (a count, no path) and on GET /api/paths/check (the list, platform administrators).

Each row is {kind, name, path, detail}; kind is one of workspace, framework, project, credentials.
"""

from pathlib import Path


def _row(kind, name, path, detail):
    return {"kind": kind, "name": name, "path": str(path), "detail": detail}


def missing(p):
    out = []
    value = str(p.settings.get("frameworks.workspace") or ".")
    if value != ".":
        try:
            folder = p.paths.resolve(value)
        except (TypeError, ValueError, OSError):
            folder = None
        if folder is not None and not folder.is_dir():
            out.append(_row("workspace", "Frameworks workspace folder", value, "the folder does not exist here"))
    names = set()
    try:
        rows = p.frameworks.list(refresh=True, everything=True)
    except Exception:                         # noqa: BLE001 - a broken registry is reported by its own screen
        rows = []
    for r in rows:
        names.add(r["name"])
        if r.get("source") == "added" and not r.get("exists"):
            out.append(_row("framework", r["name"], r["root"], "a framework added by hand: its folder does not exist here"))
    for project in p.projects.list(archived=False):
        folder = str(project.get("scenario_folder") or "")
        if folder and not p.paths.resolve(folder).exists():
            out.append(_row("project", project["name"], folder, "the scenario folder does not exist here"))
        main = str(project.get("main_framework") or "")
        if main and rows and main not in names:
            out.append(_row("project", project["name"], main, "its main framework is not among the frameworks found here"))
    # NEW-94: an application's credentials file is looked for in the project that owns the application (its own
    # workspace's crawl configs, else the shared ones it is given), never in the shared folder with no project chosen:
    # the crawls of a project with a workspace of its own sign in with the file in its own folder.
    from qeip.auth import PROJECT
    seen = set()
    projects = p.projects.list(archived=False)
    # an application that a project's own workspace has is that project's: a copy of its configuration left in the
    # shared folder is not looked at there
    in_workspaces = {a for x in projects if x.get("workspace") for a in p.projects.apps_of(x["id"])}
    for pid, shares in [(x["id"], not x.get("workspace")) for x in projects] or [(None, True)]:
        mark = PROJECT.set(pid)
        try:
            for app in p.apps.names():
                if shares and app in in_workspaces:
                    continue
                try:
                    cred = p.apps.credentials_file(app)
                except Exception:                 # noqa: BLE001
                    continue
                if cred and (app, str(cred)) not in seen and not Path(cred).exists():
                    seen.add((app, str(cred)))
                    out.append(_row("credentials", app, cred, "the credentials file does not exist here"))
        finally:
            PROJECT.reset(mark)
    return out
