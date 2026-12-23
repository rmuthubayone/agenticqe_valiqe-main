"""
Moving a project into a workspace of its own (ARC-01 stage 2).

A project from before workspaces keeps its items in the agent's shared folders
and sees them through its list of applications. Moving it gives it a workspace
(data/workspaces/<id>/, as a new project gets one: projects.py) and moves its
items there:

    its applications       crawl_configs/<app>.json, <app>.<kind>.json and the credentials file its config
                           names (copied, not moved, when an application outside the project names it too)
    their page scans       the crawl output and page-scan folders of each application (<app>, <app>_<...>,
                           <app>.history), its sign-in sessions (<app>_<role>.json)
    their test cases       each test of those applications (the file, or the test's folder), the files kept
                           next to it, its build folder (generated/<test>) and its files under output/
    per-test records       owning application, quarantine, test case versions, test data edits

preview(pid) lists every item with where it goes, what blocks the move, and what
to know (a file tracked in git, a test that also belongs to an application of no
project's, what Default stops listing). Nothing changes.

move(pid, fingerprint, actor) does what the preview with that fingerprint showed
(a changed folder makes another fingerprint: preview again). Each item is copied
into the workspace, checked, and its original moved into a backup folder
(data/backups/workspace_moves/<id>-<time>/, with manifest.json naming each one's
place); any failure puts back what was done. Only then does the project get its
workspace. Refused while a job runs or waits on the server.

Undo by hand: the manifest names each item's original place and its backup.
"""

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from qeip.auth import PROJECT
from qeip.config import read_json, write_json
from qeip.projects import DEFAULT, WORKSPACES

BACKUPS = Path("backups") / "workspace_moves"
RECORD_FILES = ("test_apps.json", "quarantine.json")        # {test: ...} records of the shared data folder
RECORD_FOLDERS = (("versions/test_cases", "{test}"), ("test_data", "{test}.json"))
OWN_OUTPUT = ("crawl", "sessions")                          # output/ sub-folders kept per application


class MoveRefused(Exception):
    def __init__(self, message, reasons=()):
        super().__init__(message)
        self.reasons = list(reasons)


def _size(path):
    if path.is_file():
        return 1, path.stat().st_size
    files = [f for f in path.rglob("*") if f.is_file()]
    return len(files), sum(f.stat().st_size for f in files)


def _owner(name, apps):
    """The application a folder or file of `name` belongs to: <app>, <app>_<...>, <app>.<...>; the longest
    name wins (shop_retail_x is shop_retail's, not shop's)."""
    best = None
    for app in apps:
        if name == app or name.startswith(app + "_") or name.startswith(app + "."):
            if best is None or len(app) > len(best):
                best = app
    return best


class WorkspaceMove:
    def __init__(self, paths, projects, apps, app_data, commands, store):
        self.paths, self.projects, self.apps = paths, projects, apps
        self.app_data, self.commands, self.store = app_data, commands, store

    # ---------------- the plan ----------------

    def _shared(self):
        """The shared folders, whatever project the request is in."""
        return {"configs": self.paths.crawl_configs, "tests": self.commands.tests_dir(),
                "scans": self.commands.scans_dir(), "crawl": self.paths.crawl_out, "sessions": self.paths.sessions,
                "generated": self.paths.generated, "output": self.paths.output, "data": self.paths.data}

    def preview(self, pid):
        """{project, target, items: [{kind, name, from, to, op, files, bytes}], blocked: [...], notes: [...],
        files, bytes, fingerprint}. Changes nothing."""
        mark = PROJECT.set(None)
        try:
            return self._plan(pid)
        finally:
            PROJECT.reset(mark)

    def _plan(self, pid):
        project = self.projects.get(pid)
        if not project:
            raise KeyError(pid)
        blocked, notes, items = [], [], []
        target = self.paths.data / WORKSPACES / pid
        rel = self.paths.rel
        if project.get("workspace"):
            blocked.append("the project already has a workspace of its own")
        if pid == DEFAULT or project.get("apps") is None:
            blocked.append("a project of every application (Default) keeps the shared folders: there is nothing "
                           "of its own to move")
        if project.get("archived"):
            blocked.append("the project is archived")
        mine = sorted(project.get("apps") or [])
        every = self.apps.names(everything=True)
        missing = [a for a in mine if a not in every]
        if missing:
            notes.append(f"no settings file for {', '.join(missing)}: left out")
            mine = [a for a in mine if a in every]
        for other in self.projects.list(archived=True):
            if other["id"] in (pid, DEFAULT) or other.get("workspace") or other.get("apps") is None:
                continue
            both = sorted(set(mine) & set(other.get("apps") or []))
            if both:
                blocked.append(f"{', '.join(both)} {'is' if len(both) == 1 else 'are'} also in project "
                               f"{other['name']}: take {'it' if len(both) == 1 else 'them'} out of one project first")
        if self.store.active_jobs():
            notes.append("jobs are running or waiting on the server: the move waits until none are")

        shared = self._shared()
        tw = {"configs": target / "crawl_configs", "tests": target / "input" / "test_cases",
              "scans": target / "input" / "pages", "crawl": target / "output" / "crawl",
              "sessions": target / "output" / "sessions", "generated": target / "generated",
              "output": target / "output", "data": target / "data"}

        def add(kind, name, source, dest, op="move"):
            if not source.exists():
                return
            files, size = _size(source)
            item = {"kind": kind, "name": name, "from": rel(source), "to": rel(dest), "op": op,
                    "files": files, "bytes": size, "_src": source, "_dst": dest}
            if dest.exists():
                blocked.append(f"{rel(dest)} already exists in the workspace")
            items.append(item)

        # applications: their settings, credentials, page scans and sign-in sessions
        credentials = {}
        for app in every:
            cfg = read_json(shared["configs"] / f"{app}.json", {}) or {}
            name = cfg.get("credentials_file") if isinstance(cfg, dict) else None
            if isinstance(name, str) and name and "/" not in name and "\\" not in name:
                credentials.setdefault(name, set()).add(app)
        for app in mine:
            for f in [shared["configs"] / f"{app}.json"] + sorted(shared["configs"].glob(f"{app}.*.json")):
                add("application", app, f, tw["configs"] / f.name)
        for name, users in sorted(credentials.items()):
            if users & set(mine) and not any(i["_src"].name == name for i in items):
                outside = sorted(users - set(mine))
                add("application", name, shared["configs"] / name, tw["configs"] / name,
                    op="copy" if outside else "move")
                if outside and (shared["configs"] / name).exists():
                    notes.append(f"the credentials file {name} is also named by {', '.join(outside)}: copied, "
                                 "not moved")
        for key in ("crawl", "scans", "sessions"):
            root = shared[key]
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir()):
                stem = entry.stem if entry.is_file() else entry.name
                if _owner(stem, every) in mine:
                    add("page scans" if key != "sessions" else "sign-in session", _owner(stem, every), entry,
                        tw[key] / entry.name)

        # test cases of those applications, with their build files and records
        by_app = self.app_data.tests_by_app()
        tests = {}
        for app, names in by_app.items():
            for t in names:
                tests.setdefault(t, set()).add(app)
        files = {t["name"]: Path(t["file"]) for t in self.commands.test_cases()}
        moving = []
        for test, owners in sorted(tests.items()):
            if not owners & set(mine):
                continue
            if owners - set(mine):
                notes.append(f"test case {test} also belongs to {', '.join(sorted(owners - set(mine)))}: "
                             "it stays shared")
                continue
            if test not in files:
                continue
            moving.append(test)
            path = files[test]
            unit = path.parent if path.name == "test_case.json" and path.parent != shared["tests"] else path
            try:
                where = unit.relative_to(shared["tests"])
            except ValueError:
                notes.append(f"test case {test} is outside the tests folder: it stays")
                moving.pop()
                continue
            add("test case", test, unit, tw["tests"] / where)
            if unit.is_file():
                for sibling in sorted(unit.parent.glob(f"{unit.stem}.*")):
                    if sibling != unit and sibling.is_file():
                        add("test case", test, sibling, tw["tests"] / where.parent / sibling.name)
            add("build files", test, shared["generated"] / test, tw["generated"] / test)
            if shared["output"].is_dir():
                for sub in sorted(shared["output"].iterdir()):
                    if not sub.is_dir() or sub.name in OWN_OUTPUT:
                        continue
                    for entry in sorted(sub.glob(f"{test}*")):
                        if entry.name == test or entry.stem == test or entry.name.startswith(test + "."):
                            add("build files", test, entry, tw["output"] / sub.name / entry.name)
            for folder, pattern in RECORD_FOLDERS:
                name = pattern.format(test=test)
                add("records", test, shared["data"] / folder / name, tw["data"] / folder / name)

        records = {}
        for name in RECORD_FILES:
            rec = read_json(shared["data"] / name, {}) or {}
            keys = sorted(k for k in rec if k in moving) if isinstance(rec, dict) else []
            if keys:
                records[name] = keys
        if mine and not moving:
            notes.append("no test case belongs only to the project's applications")
        if items:
            notes.append("the Default project stops listing these items: they are the project's own after the move")
        tracked = self._tracked([i["_src"] for i in items if i["op"] == "move"])
        if tracked:
            notes.append(f"{len(tracked)} of these files are tracked in git ({', '.join(sorted(tracked)[:5])}"
                         f"{', ...' if len(tracked) > 5 else ''}): after the move they show as deleted in the "
                         "repository, and anyone using them from the command line no longer finds them")

        public = [{k: v for k, v in i.items() if not k.startswith("_")} for i in items]
        fingerprint = hashlib.sha256(json.dumps([public, records], sort_keys=True).encode()).hexdigest()[:16]
        return {"project": pid, "name": project["name"], "target": rel(target), "apps": mine, "tests": moving,
                "items": public, "records": records, "blocked": blocked, "notes": notes,
                "files": sum(i["files"] for i in public), "bytes": sum(i["bytes"] for i in public),
                "fingerprint": fingerprint, "_items": items}

    def _tracked(self, sources):
        """The sources tracked by git (relative to the repository), [] without git."""
        repo = Path(self.paths.repo)
        rels = []
        for s in sources:
            try:
                rels.append(str(Path(s).resolve().relative_to(repo.resolve())).replace("\\", "/"))
            except ValueError:
                continue
        if not rels:
            return []
        try:
            out = subprocess.run(["git", "ls-files", "--", *rels], cwd=repo, capture_output=True, text=True,
                                 timeout=30)
        except (OSError, subprocess.SubprocessError):
            return []
        return [line for line in out.stdout.splitlines() if line.strip()] if out.returncode == 0 else []

    # ---------------- the move ----------------

    def move(self, pid, fingerprint, actor="local"):
        mark = PROJECT.set(None)
        try:
            plan = self._plan(pid)
            if plan["blocked"]:
                raise MoveRefused("the move is blocked", plan["blocked"])
            if fingerprint != plan["fingerprint"]:
                raise MoveRefused("the folders changed since the preview: look at the preview again")
            if self.store.active_jobs():
                raise MoveRefused("jobs are running or waiting on the server: move when none are")
            return self._do(plan, actor)
        finally:
            PROJECT.reset(mark)

    def _backup_path(self, backup, source):
        for root in (Path(self.paths.repo), self.paths.data):
            try:
                return backup / "files" / Path(source).resolve().relative_to(Path(root).resolve())
            except ValueError:
                continue
        return backup / "files" / Path(source).name

    def _do(self, plan, actor):
        pid = plan["project"]
        backup = self.paths.data / BACKUPS / f"{pid}-{time.strftime('%Y%m%d-%H%M%S')}"
        backup.mkdir(parents=True, exist_ok=False)
        done, manifest = [], {"project": pid, "at": time.time(), "by": actor, "items": [], "records": {}}
        shared_data = self.paths.data
        own_data = self.paths.data / WORKSPACES / pid / "data"
        try:
            for item in plan["_items"]:
                src, dst = item["_src"], item["_dst"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_dir():
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                done.append(("copied", item, None))
                if _size(dst) != _size(src):
                    raise OSError(f"{plan_rel(self.paths, dst)} does not match its original after copying")
                kept = None
                if item["op"] == "move":
                    kept = self._backup_path(backup, src)
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(kept))
                    done[-1] = ("moved", item, kept)
                manifest["items"].append({**{k: v for k, v in item.items() if not k.startswith("_")},
                                          "backup": self.paths.rel(kept) if kept else ""})
            for name, keys in plan["records"].items():
                rec = read_json(shared_data / name, {}) or {}
                shutil.copy2(shared_data / name, backup / name)
                own = read_json(own_data / name, {}) or {}
                own.update({k: rec[k] for k in keys if k in rec})
                write_json(own_data / name, dict(sorted(own.items())))
                write_json(shared_data / name, {k: v for k, v in rec.items() if k not in keys})
                done.append(("record", name, backup / name))
                manifest["records"][name] = keys
            write_json(backup / "manifest.json", manifest)
            project = self.projects.give_workspace(pid)
        except Exception:
            self._undo(done, own_data)
            raise
        self.store.audit("project_moved_to_workspace", pid,
                         after={"items": len(plan["_items"]), "files": plan["files"], "bytes": plan["bytes"],
                                "backup": self.paths.rel(backup)})
        return {"project": project, "moved": len(plan["_items"]), "files": plan["files"], "bytes": plan["bytes"],
                "backup": self.paths.rel(backup)}

    def _undo(self, done, own_data):
        """Puts back what a failed move did, newest first."""
        for what, item, kept in reversed(done):
            try:
                if what == "record":
                    shutil.copy2(kept, self.paths.data / item)
                    (own_data / item).unlink(missing_ok=True)
                    continue
                if what == "moved" and kept and kept.exists():
                    shutil.move(str(kept), str(item["_src"]))
                dst = item["_dst"]
                if dst.is_dir():
                    shutil.rmtree(dst)
                elif dst.exists():
                    dst.unlink()
            except OSError:
                continue


def plan_rel(paths, path):
    try:
        return paths.rel(path)
    except Exception:
        return str(path)
