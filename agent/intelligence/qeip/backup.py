"""
Backup and restore (GAP-20): the whole platform into one archive, and one project to a file and back.

Platform backups (platform administrators, Administration > Storage > Backups):
    database    a consistent copy of data/qeip.sqlite (SQLite's online backup), while it stays in use
    settings    data/*.json, data/envs/*, the platform's config/*.json and the agent's *.json
    pipeline    the agent's input/ and crawl_configs/ folders and every project's workspace (data/workspaces/),
                without the workspaces' output/ (results a run makes again)
    contents    the manifest says plainly what is inside (CONTENTS): the database always holds password hashes and
                sessions, so every backup is sensitive, with or without secrets files
    secrets     *.secrets.json and .env files are left out unless asked for (secrets=True); a backup holding them
                says so in its manifest and in every listing
Kept in data/backups/platform/valiqe-backup-<time>.zip, with manifest.json (when, who, parts, secrets, files).

Restore (after the caller's confirmation: the backup's name typed again) first makes a backup of the current
state (with its secrets, so nothing is lost), then puts the database back (into the open database: SQLite's
backup API) and writes every file of the archive over the current one. Files made after the backup stay; a backup
from a newer database version is refused. Each step is audited (in the restored database).

Project transfer (platform administrators):
    export_project(pid)     a zip of the project's record, schedules and own workspace folder (no secrets, no
                            output); a project sharing the agent's folders exports its record and schedules only
    import_project(data)    a new project; when its id is taken: a new id (and name), unless replace=True, which
                            sets the old workspace folder aside in data/backups/projects/ first
Members who are not users here are left out of an imported project.

Usage (api.Platform):
    b = Backups(paths, store, projects, settings)
    b.create(by="ann", secrets=False); b.list(); b.restore("valiqe-backup-20261124-101500.zip", by="ann")
    data, name = b.export_project("shop"); b.import_project(data, by="ann", users={"ann"})
"""

import io
import json
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from qeip import private_files, projects, state_version
from qeip.name_words import words

CONTENTS = ("The database (with the password hashes of every person and the signed-in sessions), the settings files, "
            "the pipeline folders and the content people made (test data, test case history, scenarios, step words, "
            "overrides); things a crawl, build or run makes again are left out (the Backups screen lists them); secrets files (passwords, tokens) only if asked for. Treat the archive as "
            "sensitive: keep it where only administrators can read it.")
KIND = "valiqe-backup"
PROJECT_KIND = "valiqe-project"
ENVIRONMENTS_MEMBER = "environments.json"   # a project export's environment settings (NEW-193): secrets by reference
VERSION = 1
# a project's own members, by the projects' own id rule (NEW-216): environments.x.secrets.json is no project
PROJECT_MEMBER = re.compile(r"config/environments\.(" + projects.ID.pattern + r")\.json")
WORKSPACE_MEMBER = re.compile(r"data/workspaces/(" + projects.ID.pattern + r")/")
NAME = re.compile(r"^valiqe-backup-\d{8}-\d{6}(?:-\d+)?\.zip$")
DB_MEMBER = "database/qeip.sqlite"          # the SQLite database's name inside a backup; another database has its own (_db_member)
SCOPE_FILE = Path(__file__).with_name("backup_scope.json")   # what is backed up, rebuildable or not kept (GAP-97)
BACKED_UP, REBUILDABLE, NOT_KEPT = "backed up", "rebuildable", "not kept"


def _scope():
    return json.loads(SCOPE_FILE.read_text(encoding="utf-8"))


SKIP_DATA = tuple(n for n, v in _scope()["data_folders"].items() if v["class"] == NOT_KEPT)  # never backed up
MAX_IMPORT = 200 * 1024 * 1024                       # an imported project's files, unpacked
MAX_UPLOAD = 190 * 1024 * 1024                       # an uploaded backup file (the request carries it base64-encoded)
MAX_UNPACKED = 2 * 1024 * 1024 * 1024                # an uploaded backup, unpacked
SCHEDULED = "scheduled"                              # the reason a scheduled backup carries


def is_secret(path):
    name = Path(path).name.lower()
    return name.endswith(".secrets.json") or name == ".env" or name.endswith(".env")


def _files(root, skip_dirs=()):
    root = Path(root)
    if not root.is_dir():
        return []
    out = []
    for f in sorted(root.rglob("*")):
        if f.is_file() and not any(part in skip_dirs for part in f.relative_to(root).parts[:-1]):
            out.append(f)
    return out


def _safe_member(name):
    """A member name that stays inside its folder: no absolute path, drive or '..'."""
    parts = Path(name).parts
    return bool(parts) and not Path(name).is_absolute() and ":" not in parts[0] and ".." not in parts \
        and "\\" not in name


class Backups:
    def __init__(self, paths, store, projects=None, settings=None):
        self.paths, self.store, self.projects, self.settings = paths, store, projects, settings
        self.platform = None         # set by the platform: the folder check after a restore (GAP-98)
        self.runner = None           # set by the platform: paused while a restore runs (BUG-125)
        self.folder = paths.backups / "platform"
        self.roots = {"data": Path(paths.data), "config": Path(paths.config), "agent": Path(getattr(paths, "agent_workspace", paths.agent))}   # DEC-41: the home's workspace with a home

    # ---------------- what a backup holds ----------------

    def _members(self, secrets):
        """[(archive name, file)] of the settings and pipeline parts."""
        data, config, agent = self.roots["data"], self.roots["config"], self.roots["agent"]
        scope = _scope()
        found = []
        found += [("data", f) for f in sorted(data.glob("*.json"))]
        if data.is_dir():
            for folder in sorted(d for d in data.iterdir() if d.is_dir()):
                if self.class_of_data(folder.name, scope) != BACKED_UP:
                    continue
                skip = ("output",) if folder.name == "workspaces" else ()
                found += [("data", f) for f in _files(folder, skip_dirs=skip)]
        found += [("config", f) for f in sorted(config.glob("*.json"))]
        found += [("agent", f) for f in sorted(agent.glob("*.json"))]
        for env_file in (agent / ".env", config / ".env"):   # the crawler's local secrets (kept only when asked for)
            if env_file.is_file():
                found.append(("agent" if env_file.parent == agent else "config", env_file))
        for rel, info in scope["agent_files"].items():
            if "*" not in rel and info["class"] == BACKED_UP and (agent / rel).is_file():
                found.append(("agent", agent / rel))
        include = bool(self.settings.get("backup.include_crawl_backups")) if self.settings else False
        for rel, info in scope["agent_folders"].items():
            if info["class"] == BACKED_UP:
                # a rebuildable folder inside it (earlier crawls) is left out, unless the setting asks for it (BUG-124)
                inner = [r + "/" for r, i in scope["agent_folders"].items()
                         if r.startswith(rel + "/") and i["class"] == REBUILDABLE and not (include and r.endswith("crawl_backups"))]
                found += [("agent", f) for f in _files(agent / rel)
                          if not any(f.relative_to(agent).as_posix().startswith(x) for x in inner)]
        out, seen = [], set()
        for label, f in found:
            name = f"{label}/{f.relative_to(self.roots[label]).as_posix()}"
            if name in seen or (is_secret(f) and not secrets):
                continue
            seen.add(name)
            out.append((name, f))
        return out

    @staticmethod
    def class_of_data(name, scope=None):
        """backed up, rebuildable or not kept, for a folder of the data folder; an unlisted one is backed up."""
        return ((scope or _scope())["data_folders"].get(name) or {}).get("class", BACKED_UP)

    def scope(self):
        """What a backup keeps and what it leaves out: [{path, class, why}], listed folders and any other folder
        found in the data folder (those are backed up). Shown on the Backups screen and kept in the manifest."""
        scope = _scope()
        rows = [{"path": "database (qeip.sqlite)" if self.store.file_based else "database (PostgreSQL)", "class": BACKED_UP,
                 "why": "always, with password hashes and sessions"},
                {"path": "data/*.json", "class": scope["data_files"]["class"], "why": scope["data_files"]["why"]},
                {"path": "config/*.json", "class": BACKED_UP, "why": "the platform's settings files"}]
        listed = dict(scope["data_folders"])
        data = self.roots["data"]
        for d in sorted(data.iterdir()) if data.is_dir() else []:
            if d.is_dir() and d.name not in listed:
                listed[d.name] = {"class": BACKED_UP, "why": "not listed: backed up by default"}
        rows += [{"path": f"data/{n}", **v} for n, v in listed.items()]
        rows += [{"path": f"agent/{n}", **v} for n, v in scope["agent_folders"].items()]
        rows += [{"path": f"agent/{n}", **v} for n, v in scope["agent_files"].items()]
        rows.append({"path": "elsewhere", "class": NOT_KEPT, "why": scope["elsewhere"]})
        return rows

    def _new_name(self):
        name = f"valiqe-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        while (self.folder / name).exists():      # two in one second: the time to the millisecond tells them apart
            name = f"valiqe-backup-{words().finer_time()}.zip"
            time.sleep(0.001)
        return name

    def _check_space(self, members):
        """ValueError ({"disk": ...}) when the backup would leave less free space than backup.min_free_mb: a full
        disk would fail the backup half way (and every job after it)."""
        need_free = int((self.settings.get("backup.min_free_mb") if self.settings else 500) or 0) * 1024 * 1024
        if not need_free:
            return
        size = 0
        for _, f in members:
            try:
                size += f.stat().st_size
            except OSError:
                pass
        try:
            size += sum(f.stat().st_size for f in Path(self.paths.data).glob("qeip.sqlite*"))
            free = shutil.disk_usage(self.folder).free
        except OSError:
            return
        if free - size < need_free:
            raise ValueError({"disk": f"not enough free disk space for a backup: {free // (1024 * 1024)} MB free, about "
                                      f"{size // (1024 * 1024)} MB needed and {need_free // (1024 * 1024)} MB to stay free "
                                      f"(Settings > Backups); free some space or remove old backups"})

    def prune_old(self, days):
        """Remove manual and safety backups (every backup not made by the schedule; the schedule keeps its own
        count) older than days; the newest backup of all is always kept. Returns the names removed."""
        rows = self.list()
        if not rows:
            return []
        cutoff = time.time() - int(days) * 86400
        newest = rows[0]["name"]
        gone = []
        for r in rows:
            if r["name"] == newest or r["reason"] == SCHEDULED or (r["created_at"] or 0) >= cutoff:
                continue
            try:
                (self.folder / r["name"]).unlink()
                gone.append(r["name"])
            except OSError:
                pass
        return gone

    def create(self, by="local", secrets=False, reason="", now=None):
        """A new backup: its listing row ({name, size, created_at, by, secrets, files, parts, reason}). The job runner
        starts no new job while the files are collected, so the database copy (SQLite's backup, one snapshot) and the
        files are of one moment; a job that is queued meanwhile starts after (BUG-123)."""
        if self.runner is not None:
            self.runner.pause()
        try:
            return self._create(by, secrets, reason, now)
        finally:
            if self.runner is not None:
                self.runner.resume()

    def _create(self, by, secrets, reason, now=None):
        self.folder.mkdir(parents=True, exist_ok=True)
        name = self._new_name()
        target = self.folder / name
        members = self._members(secrets)
        self._check_space(members)
        with tempfile.TemporaryDirectory() as tmp:
            db = self.store.backup_to(Path(tmp) / self.store.q.connection.BACKUP_FILE)
            manifest = {"kind": KIND, "version": VERSION, "schema_version": self.store.schema_version(),
                        "database": self.store.dialect,
                        "created_at": now or time.time(), "by": by, "secrets": bool(secrets), "reason": reason,
                        "parts": ["database", "settings", "pipeline", "user content"], "contents": CONTENTS,
                        "scope": self.scope(), "state_version": state_version.STATE_VERSION}
            private_files.create_empty(target)        # sessions, hashes, maybe secrets: owner-only (SEC-114)
            skipped, written = [], 1
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
                z.write(db, self._db_member())
                for member, f in members:
                    error = None
                    for _attempt in range(2):         # a file briefly locked or being replaced: once more
                        try:
                            z.write(f, member)
                            error = None
                            break
                        except OSError as exc:
                            error = exc
                            time.sleep(0.2)
                    if error is None:
                        written += 1
                    elif isinstance(error, FileNotFoundError):
                        continue                       # removed while the backup ran: nothing to keep
                    else:
                        skipped.append({"name": member, "error": error.strerror or str(error)})
                manifest["files"] = written
                manifest["skipped"] = skipped
                z.writestr("manifest.json", json.dumps(manifest, indent=2))
        self.store.audit("backup_made", name, after={"secrets": bool(secrets), "files": manifest["files"],
                                                     "skipped": len(skipped),
                                                     **({"reason": reason} if reason else {})}, actor=by)
        return self._row(target, manifest)

    def _db_member(self):
        """The database's name inside a backup: each database's connection file names its own (a SQLite file, a pg_dump file)."""
        return "database/" + self.store.q.connection.BACKUP_FILE

    def _same_database(self, manifest, error):
        """A backup holds one kind of database (the manifest's "database", SQLite before others existed): it is put back
        only into an installation of the same kind. error(text) makes the exception."""
        kind = manifest.get("database") or "sqlite"
        if kind != self.store.dialect:
            raise error(f"this backup holds a {kind} database but this installation uses {self.store.dialect}: restore it "
                        f"on an installation of the same kind (or move the data with the move tool)")

    @staticmethod
    def _row(path, manifest):
        return {"name": path.name, "size": path.stat().st_size, "created_at": manifest.get("created_at"),
                "by": manifest.get("by"), "secrets": bool(manifest.get("secrets")), "files": manifest.get("files"),
                "parts": manifest.get("parts"), "reason": manifest.get("reason") or "",
                "skipped": manifest.get("skipped") or []}

    def _manifest(self, path):
        with zipfile.ZipFile(path) as z:
            manifest = json.loads(z.read("manifest.json"))
        if not isinstance(manifest, dict) or manifest.get("kind") != KIND:
            raise ValueError({"backup": "not a VALIQE backup"})
        return manifest

    def list(self):
        """Every backup, newest first."""
        out = []
        for f in self.folder.glob("valiqe-backup-*.zip") if self.folder.is_dir() else []:
            try:
                out.append(self._row(f, self._manifest(f)))
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                continue
        return sorted(out, key=lambda r: (r["created_at"] or 0, r["name"]), reverse=True)

    def path_of(self, name):
        """The backup's file; KeyError when there is no such backup (never a path outside the folder)."""
        if not isinstance(name, str) or not NAME.match(name) or not (self.folder / name).is_file():
            raise KeyError(name)
        return self.folder / name

    # ---------------- download, upload, schedule (GAP-96) ----------------

    def read(self, name):
        """(bytes, name) of a backup, for download; KeyError when there is none."""
        return self.path_of(name).read_bytes(), name

    def import_file(self, data, by="local"):
        """A backup made elsewhere (or downloaded earlier) put in the backups folder under a new name. ValueError
        (field "file") when it is too large, not a zip, not a VALIQE backup, from a newer database, or holds a path
        outside the folders a backup restores into. Nothing is written until every check passed."""
        bad = lambda text: ValueError({"file": text})            # noqa: E731
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise bad("the backup file is missing")
        if len(data) > MAX_UPLOAD:
            raise bad(f"the file is larger than {MAX_UPLOAD // (1024 * 1024)} MB: copy it into the backups folder instead")
        try:
            z = zipfile.ZipFile(io.BytesIO(bytes(data)))
            manifest = json.loads(z.read("manifest.json"))
        except (zipfile.BadZipFile, KeyError, ValueError):
            raise bad("not a VALIQE backup")
        if not isinstance(manifest, dict) or manifest.get("kind") != KIND:
            raise bad("not a VALIQE backup")
        try:
            if int(manifest.get("schema_version") or 0) > self.store.schema_version():
                raise bad("this backup is from a newer VALIQE: use it there")
            if int(manifest.get("state_version") or 0) > state_version.STATE_VERSION:
                raise bad("this backup's settings files are from a newer VALIQE: use it there")
        except (TypeError, ValueError):
            raise bad("not a VALIQE backup")
        self._same_database(manifest, bad)
        infos = z.infolist()
        if self._db_member() not in {i.filename for i in infos}:
            raise bad("not a VALIQE backup: the database is missing")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise bad("the backup unpacks to more than 2 GB")
        for i in infos:
            name = i.filename
            if name in ("manifest.json", self._db_member()) or name.endswith("/"):
                continue
            if not _safe_member(name) or name.partition("/")[0] not in self.roots or not name.partition("/")[2]:
                raise bad("the backup holds a path outside the folders a backup restores into")
        self.folder.mkdir(parents=True, exist_ok=True)
        target = private_files.create_empty(self.folder / self._new_name())
        target.write_bytes(bytes(data))
        self.store.audit("backup_uploaded", target.name, after={"size": len(data), "secrets": bool(manifest.get("secrets"))},
                         actor=by)
        return self._row(target, manifest)

    def prune_scheduled(self, keep, folder=None):
        """Remove the oldest scheduled backups beyond keep (in the backups folder, or another folder holding copies);
        a backup made by hand is never removed. Returns the names removed."""
        folder = Path(folder) if folder else self.folder
        found = []
        for f in folder.glob("valiqe-backup-*.zip") if folder.is_dir() else []:
            try:
                if self._manifest(f).get("reason") == SCHEDULED:
                    found.append(f)
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                continue
        found.sort(key=lambda f: f.name, reverse=True)
        gone = []
        for f in found[max(1, int(keep)):]:
            try:
                f.unlink()
                gone.append(f.name)
            except OSError:
                pass
        return gone

    def scheduled(self, now=None):
        """The scheduled full backup: made once a day after backup.time when backup.enabled, and copied to
        backup.second_target when that is set. Returns the new row, or None when nothing was due. A failed copy to
        the second folder is reported in the row ("copy_error") and as an event, never raised."""
        if not self.settings or not self.settings.get("backup.enabled"):
            return None
        now = now or time.time()
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(self.settings.get("backup.time") or ""))
        hour, minute = (int(m.group(1)), int(m.group(2))) if m and int(m.group(1)) < 24 and int(m.group(2)) < 60 else (2, 0)
        local = time.localtime(now)
        if (local.tm_hour, local.tm_min) < (hour, minute):
            return None
        today = time.strftime("%Y-%m-%d", local)
        for row in self.list():
            if row.get("reason") == SCHEDULED and time.strftime("%Y-%m-%d", time.localtime(row["created_at"] or 0)) == today:
                return None
        row = self.create("schedule", secrets=False, reason=SCHEDULED, now=now)   # stamped with the clock it was due by
        self.prune_scheduled(self.settings.get("backup.keep") or 7)
        second = str(self.settings.get("backup.second_target") or "").strip()
        if second:
            try:
                target = Path(second)
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.folder / row["name"], target / row["name"])
                self.prune_scheduled(self.settings.get("backup.keep") or 7, target)
                row["copied_to"] = str(target)
            except OSError as exc:
                row["copy_error"] = str(exc)
                self.store.event("backup_copy_failed", f"the scheduled backup was not copied to {second}: {exc}",
                                 severity="warn")
        return row

    # ---------------- restore ----------------

    def _approval_marks(self):
        apps = getattr(self.platform, "apps", None)
        return (apps, apps.approval_marks()) if apps is not None else (None, set())

    def _hold_approval_marks(self, apps, before, by, what, projects=None):
        """NEW-181: an import or restore by someone who may not decide approvals keeps every environment's "Runs need
        approval" as it was (Apps.hold_approval_marks); audited when it changes anything."""
        changes = apps.hold_approval_marks(before, projects) if apps is not None else []
        if changes:
            self.store.audit("approval_marks_held", what, after={"environments": changes}, actor=by)
        return changes

    def _set_aside_env_files(self, apps, name):
        """NEW-193: after a restore, the environment settings of projects the restored platform does not have (made
        after the backup) go into data/backups/environments/<backup>/, so a project made later never takes them
        over (the safety backup holds them too). [project id]."""
        if apps is None or self.projects is None:
            return []
        from qeip.projects import DEFAULT
        keep = {p["id"] for p in self.projects.list(archived=True)} | {DEFAULT}
        return apps.set_aside_env_files(keep, self.paths.backups / "environments" / Path(name).stem)

    def restore(self, name, by="local", confirm=None, may_approve=True):
        """Puts the backup back, after a backup of the current state. confirm must be the backup's name.
        may_approve: whether the person may decide approvals (permissions.may_decide_approvals); when not, every
        environment's "Runs need approval" stays as it was before the restore (NEW-181).
        KeyError: no such backup; ValueError: not confirmed, not a backup, or from a newer database."""
        path = self.path_of(name)
        if confirm != name:
            raise ValueError({"confirm": "type the backup's name to confirm: restoring replaces the current data"})
        manifest = self._manifest(path)
        if int(manifest.get("schema_version") or 0) > self.store.schema_version():
            raise ValueError({"backup": "this backup is from a newer VALIQE: restore it there"})
        if int(manifest.get("state_version") or 0) > state_version.STATE_VERSION:
            raise ValueError({"backup": "this backup's settings files are from a newer VALIQE: restore it there"})
        self._same_database(manifest, lambda text: ValueError({"backup": text}))
        running = self.runner.pause() if self.runner is not None else []
        try:
            if running:
                raise ValueError({"jobs": f"{len(running)} job(s) are running: wait for them to end or cancel them, "
                                          f"then restore (a restore replaces the job list under them)"})
            safety = self.create(by, secrets=True, reason=f"before restoring {name}")
            apps, marks = self._approval_marks()
            written = 0
            left_alone = []
            with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
                names = z.namelist()
                from qeip.apps import Apps
                # the projects whose environment settings the backup puts back (NEW-193): only their files change
                restored_envs = {m[len("config/environments."):-len(".json")] for m in names
                                 if PROJECT_MEMBER.fullmatch(m)
                                 and m != f"config/{Apps.CARRIED_FILE}"}
                # NEW-203: from before the per-project files, by what the backup holds (the shared file, no project's
                # own file, no marker): its rows are carried over once its files are in place, below
                shared_only = (f"config/{Apps.ENV_FILE}" in names and not restored_envs
                               and f"config/{Apps.CARRIED_FILE}" not in names)
                # NEW-216: the projects the backup holds anything of (their workspace folder or settings file): the only
                # ones the state migration runs on after the restore; a project made after the backup is not one
                restored_projects = restored_envs | {WORKSPACE_MEMBER.match(m).group(1) for m in names
                                                     if WORKSPACE_MEMBER.match(m)}
                if self._db_member() in names:
                    db = Path(tmp) / ("restore" + self.store.q.connection.BACKUP_EXT)
                    db.write_bytes(z.read(self._db_member()))
                    self.store.restore_from(db)
                    if shared_only and self.projects is not None:
                        # NEW-221: an old-format backup holds no per-project settings files, so the ids found in its
                        # members miss projects whose files it lacks; its own database lists the projects that existed
                        # when it was made (never one made after it)
                        from qeip.projects import DEFAULT      # its folders are the installation's own: always migrated
                        restored_projects |= {p["id"] for p in self.projects.list(archived=True)} - {DEFAULT}
                elif shared_only:
                    # the projects at the backup's time cannot be known: the ones on disk not named above are left alone
                    left_alone = sorted(p.name for p in (self.roots["data"] / "workspaces").glob("*")
                                        if p.is_dir() and p.name not in restored_projects)
                for member in names:
                    if member in ("manifest.json", self._db_member()) or member.endswith("/") or not _safe_member(member):
                        continue
                    label, _, rel = member.partition("/")
                    root = self.roots.get(label)
                    if root is None or not rel or (label == "data" and Path(rel).parts[0] in SKIP_DATA):
                        continue
                    target = (root / rel).resolve()
                    if root.resolve() not in target.parents:
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if private_files.is_private(target):
                        private_files.create_empty(target)
                    self._replace(target, z.read(member))
                    written += 1
                if shared_only and apps is not None:
                    restored_envs = set(apps.carry_over_restored())    # the one carry-over code (Apps), these files only
                    restored_projects |= restored_envs                 # and the state migration runs on them too
        finally:
            if self.runner is not None:
                self.runner.resume()
        try:
            brought = state_version.apply(self.roots["data"], projects=restored_projects)      # an older backup's files are brought forward
        except RuntimeError as exc:
            raise ValueError({"backup": str(exc)})
        if brought:
            self.store.event("state_migrated", "after the restore: " + ", ".join(brought))
        aside = self._set_aside_env_files(apps, name)
        held = [] if may_approve else self._hold_approval_marks(apps, marks, by, name, projects=restored_envs)
        self.store.audit("backup_restored", name, after={"files": written, "secrets": bool(manifest.get("secrets")),
                                                         "safety_backup": safety["name"],
                                                         **({"environments_set_aside": aside} if aside else {})},
                         actor=by)
        from qeip import path_check          # folders of the machine the backup came from (GAP-98)
        try:
            gone = path_check.missing(self.platform) if self.platform is not None else []
        except Exception:                    # noqa: BLE001 - the restore itself is done
            gone = []
        if gone:
            self.store.event("paths_missing", f"after the restore {len(gone)} folder(s) the settings point at do not "
                             "exist here: " + ", ".join(f"{g['kind']} {g['name']}" for g in gone[:10]), severity="warn")
        return {"restored": name, "files": written, "database": True, "secrets": bool(manifest.get("secrets")),
                "safety_backup": safety["name"], "missing_paths": gone, "approval_marks_held": held,
                "environments_set_aside": aside, "migration_left_alone": left_alone}

    @staticmethod
    def _replace(target, data):
        """Write a file through a temporary name and rename it, so a failure leaves the old file whole."""
        tmp = target.with_name(target.name + ".restoring")
        if private_files.is_private(target):          # sessions, secrets: owner-only from the first byte (SEC-114)
            private_files.create_empty(tmp)
        tmp.write_bytes(data)
        tmp.replace(target)

    # ---------------- one project to a file and back ----------------

    def export_project(self, pid, by="local"):
        """(zip bytes, file name) of the project; KeyError when there is none."""
        project = self.projects.get(pid)
        if not project:
            raise KeyError(pid)
        record = {k: v for k, v in project.items() if k != "id"}
        schedules = [{k: v for k, v in s.items() if k not in ("last_fired", "project")}
                     for s in (self.settings.schedules(pid) if self.settings else [])]
        root = self.projects.workspace_root(pid)
        files = [f for f in _files(root, skip_dirs=("output",)) if not is_secret(f)] if root else []
        apps = getattr(self.platform, "apps", None)
        environments = apps.project_environments(pid) if apps is not None else None     # NEW-193: references only
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps({
                "kind": PROJECT_KIND, "version": VERSION, "id": pid, "project": record, "schedules": schedules,
                "exported_at": time.time(), "by": by, "files": len(files), "own_workspace": bool(root)}, indent=2))
            if environments is not None:
                z.writestr(ENVIRONMENTS_MEMBER, json.dumps(environments, indent=2))
            for f in files:
                z.write(f, "workspace/" + f.relative_to(root).as_posix())
        self.store.audit("project_exported", pid, after={"files": len(files)}, actor=by)
        return buf.getvalue(), f"project-{pid}-{time.strftime('%Y%m%d-%H%M%S')}.zip"

    def import_project(self, data, by="local", users=(), replace=False, may_approve=True):
        """A project from an exported file: {id, name, replaced, files, members_left_out, approval_marks_held}.
        may_approve: as restore's (NEW-181): when not, the project's environments ask for approval only where the
        project it replaces did (a new project: nowhere). ValueError for a file that is not a project export."""
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            manifest = json.loads(z.read("manifest.json"))
        except (zipfile.BadZipFile, KeyError, ValueError):
            raise ValueError({"file": "not a VALIQE project export"})
        if not isinstance(manifest, dict) or manifest.get("kind") != PROJECT_KIND or \
                not isinstance(manifest.get("project"), dict):
            raise ValueError({"file": "not a VALIQE project export"})
        members = [m for m in z.infolist() if m.filename.startswith("workspace/") and not m.is_dir()]
        if sum(m.file_size for m in members) > MAX_IMPORT:
            raise ValueError({"file": "the project's files are too large to import here"})
        if any(not _safe_member(m.filename) or is_secret(m.filename) for m in members):
            raise ValueError({"file": "the file holds a path outside the project's folder, or a secrets file"})
        environments = None
        if ENVIRONMENTS_MEMBER in z.namelist():
            try:
                environments = json.loads(z.read(ENVIRONMENTS_MEMBER))
            except ValueError:
                raise ValueError({"file": "the project's environment settings in the file are not readable"})
            if not isinstance(environments, dict) or any(not isinstance(v, list) for v in environments.values()):
                raise ValueError({"file": "the project's environment settings are not {application: [environments]}"})
        record = dict(manifest["project"])
        apps, marks = self._approval_marks()
        known = set(users)
        left_out = sorted(u for u in (record.get("members") or {}) if u not in known)
        record["members"] = {u: r for u, r in (record.get("members") or {}).items() if u in known}
        pid, replaced = self.projects.put_imported(str(manifest.get("id") or ""), record, replace=replace,
                                                   own_workspace=bool(manifest.get("own_workspace")),
                                                   aside=self.paths.backups / "projects")
        root = self.projects.workspace_root(pid)
        written = 0
        if root is not None:
            for m in members:
                target = (root / m.filename[len("workspace/"):]).resolve()
                if root.resolve() not in target.parents:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(m))
                written += 1
        if self.settings is not None and manifest.get("schedules"):
            try:
                self.settings.save_project_schedules(pid, list(manifest["schedules"]))
            except ValueError:
                pass
        if apps is not None and environments is not None:       # NEW-193: only this project's file, marks held below
            apps.put_project_environments(pid, environments, aside=self.paths.backups / "projects" if replaced else None)
        held = [] if may_approve else self._hold_approval_marks(
            apps, {m for m in marks if m[0] == pid} if replaced else set(), by, pid, projects={pid})
        project = self.projects.get(pid)
        self.store.audit("project_imported", pid, after={"from": manifest.get("id"), "replaced": replaced,
                                                         "files": written, "members_left_out": left_out}, actor=by)
        return {"id": pid, "name": project["name"], "replaced": replaced, "files": written,
                "members_left_out": left_out, "approval_marks_held": held}
