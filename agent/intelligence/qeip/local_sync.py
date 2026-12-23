"""
Local program support (DEC-41): the server's side of what a tester's own machine does with VALIQE.

Deliveries. When a build ends, the files it published into its framework (below Apps/<app>/<the map's folder>) are
copied into a delivery of the build's project: data/by_project/<project>/deliveries/<build job id>/ (manifest.json,
files/..., fetched.json). A tester's local program lists the deliveries, reads one and says it has written it into
the tester's own copy of the framework (DEC-41 rule 3: VALIQE writes generated tests only into that copy, and the
tester reviews and commits it). Nothing here writes into a framework folder, and nothing runs git.

Results. A local program sends the execution results a tester's framework wrote in its folder. They are stored as a
finished framework run of the project (the same results folder, job record and finish hook a server-started run
uses: history, KPIs, triage and readiness read it the same way). Only what the framework's map names as its results
file and reader is accepted; paths are relative and checked; the files are masked as every run's are.

Usage (api.Platform):
    sync = LocalSync(platform)
    sync.collect(job)                      # the build finish hook: a delivery from the files the build published
    sync.listing(user, everything=False)   # [{id, job, app, framework, files, bytes, mine, fetched, ...}]
    sync.manifest(did); sync.contents(did); sync.mark_fetched(did, user)
    sync.receive(user, framework, files, name=None, exit_code=0)     # the results of a run on a tester's machine
"""

import contextlib
import base64
import filecmp
import binascii
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from qeip.frameworks import ROBOT, framework_git, generated_folder, run_map
from qeip.pipeline_files import RESULT_TYPES
from e2e.secret_columns import shared as shared_secret_rule

TYPED_SECRETS_FILE = shared_secret_rule().TYPED_SECRETS_FILE    # DEC-32: kept to be read and deleted, never stored

DELIVERIES = "deliveries"
ID = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
FILE_CAP = 2 * 1024 * 1024          # one generated file
DELIVERY_CAP = 25 * 1024 * 1024     # all of a delivery's files
DELIVERY_FILES = 2000
RESULTS_CAP = 28 * 1024 * 1024      # a results upload, decoded
RESULTS_FILES = 2000
SKIP_FOLDERS = {"node_modules", ".git", "results", "test-results", "playwright-report", "__pycache__",
                ".valiqe-results"}
# a results folder holds the report, screenshots, traces and logs; nothing that runs on the server
RESULT_SUFFIXES = set(RESULT_TYPES) | {".json", ".log", ".zip", ".webm", ".mp4", ".trace", ".md", ".csv", ".yml"}
CLOCK_SLACK_S = 2.0


class SyncError(ValueError):
    """A request the local program may not make: .args[0] says why."""


def clean_path(base, rel):
    """rel, a file path below base as the server gets it: relative, no '..', no drive, and inside base once resolved
    (the one check of a path, framework_git.safe_subdir). SyncError otherwise."""
    try:
        text = framework_git().safe_subdir(base, rel)
    except Exception:
        raise SyncError(f"not a path inside the folder: {str(rel)[:80]!r}")
    if not text:
        raise SyncError("a file needs a name")
    return text


class LocalSync:
    def __init__(self, platform):
        self.p = platform

    # ---------------- where ----------------

    def folder(self):
        """The request's project's deliveries folder."""
        return self.p.frameworks.records.folder(DELIVERIES)

    def _one(self, did):
        if not isinstance(did, str) or not ID.match(did):
            raise KeyError(did)
        folder = self.folder() / did
        if not (folder / "manifest.json").is_file():
            raise KeyError(did)
        return folder

    # ---------------- deliveries ----------------

    def collect(self, job):
        """The build finish hook: a delivery from the files the build made, kept apart from every framework folder. Only
        a build that ended DONE is offered. None (and nothing kept) when it made none, or when they could not be masked
        (then "refused.json" says so and the build page tells the tester)."""
        params = job.get("params") or {}
        if isinstance(params.get("git_copy"), dict):
            return self._collect_git(job, params["git_copy"])
        if job.get("status") != "DONE":
            return None
        root, app = params.get("publish_to") or params.get("framework"), params.get("framework_app")
        if not root or not app or not job.get("id") or not ID.match(str(job["id"])):
            return None
        root = Path(root).resolve()
        base = root / "Apps" / str(app) / generated_folder(params.get("framework_target"))
        since = (job.get("started_at") or 0) - CLOCK_SLACK_S
        from e2e import agent_source
        # read under the publish lock of the application's folder (one publish at a time): never a half-written build;
        # no folder yet: nothing to read, and the lock is not taken (it would make the folder in the framework)
        folder = root / "Apps" / str(app)
        with (agent_source.by_name("publish_engine").publish_lock(folder) if folder.is_dir() else contextlib.nullcontext()):
            found = []
            for here, dirs, names in os.walk(base):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_FOLDERS and not os.path.islink(os.path.join(here, d)))
                for name in sorted(names):
                    path = Path(here) / name
                    try:
                        if path.lstat().st_mtime >= since:
                            found.append(path)
                    except OSError:
                        continue
            return self._store(job, root, found, [job["id"]])

    def _collect_git(self, job, info):
        """A build in a fresh copy of a framework kept in git (platform._git_build_copy): the files that differ from the
        server's pulled copy (new or changed, by content, not by time) are the delivery, once the last build of the
        request has ended and all of them ended DONE. The copy is deleted then, also when a build failed."""
        git = framework_git()
        work = Path(str(info.get("work") or ""))
        copies = Path(self.p.frameworks._run_copies())
        if work.parent.resolve() != copies.resolve():
            return None                          # not a copy of ours: nothing read, nothing deleted
        others = [j for j in self.p.store.active_jobs() if j["id"] != job["id"]
                  and ((j.get("params") or {}).get("git_copy") or {}).get("work") == info.get("work")]
        try:
            if job.get("status") != "DONE":
                (work / "failed").write_text("1", encoding="utf-8")
            if others or (work / "failed").exists() or not ID.match(str(job["id"])):
                return None
            subdir = git.safe_subdir(work / "framework", info.get("subdir") or "")
            root = work / "framework" / subdir if subdir else work / "framework"
            cache = Path(str(info.get("cache"))) / subdir if subdir else Path(str(info.get("cache")))
            found = []
            for here, dirs, names in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_FOLDERS and not os.path.islink(os.path.join(here, d)))
                for name in sorted(names):
                    path = Path(here) / name
                    old = cache / path.relative_to(root)
                    if not old.is_file() or not filecmp.cmp(path, old, shallow=False):
                        found.append(path)
            return self._store(job, root, found, [job["id"]])
        finally:
            if not others:
                git.drop_copy(work / "framework")

    def _store(self, job, root, found, jobs):
        """The delivery of the files found (paths below root): copied, masked, listed. Masking that fails keeps nothing."""
        params = job.get("params") or {}
        picked, total = [], 0
        for path in found:
            try:
                stat = path.lstat()
            except OSError:
                continue
            if path.is_symlink() or not path.is_file() or stat.st_size > FILE_CAP:
                continue
            total += stat.st_size
            if total > DELIVERY_CAP or len(picked) >= DELIVERY_FILES:
                break
            picked.append(path)
        if not picked:
            return None
        folder = self.folder() / str(job["id"])
        shutil.rmtree(folder, ignore_errors=True)
        try:
            for path in picked:
                target_file = folder / "files" / path.relative_to(root).as_posix()
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target_file)
            from qeip.playwright_results import mask_result_files
            mask_result_files(folder / "files", self.p._run_secret_values(job))     # a secret never reaches a machine
        except Exception as exc:
            shutil.rmtree(folder, ignore_errors=True)       # fail closed: no manifest, nothing to fetch
            return self._refuse(job, f"the files could not be checked for secrets ({type(exc).__name__})")
        files = []
        for path in picked:
            rel = path.relative_to(root).as_posix()
            data = (folder / "files" / rel).read_bytes()
            files.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        manifest = {"id": str(job["id"]), "job": job["id"], "jobs": jobs, "app": params.get("framework_app"),
                    "framework": params.get("publish_framework"), "target": params.get("framework_target"),
                    "started_by": job.get("started_by"), "created_at": time.time(), "files": files}
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        return manifest

    def _refuse(self, job, why):
        folder = self.folder() / str(job["id"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "refused.json").write_text(json.dumps({"reason": why, "at": time.time()}), encoding="utf-8")
        self.p.store.event("delivery_refused", f"build {job['id']}: its tests could not be offered: {why}",
                           app=(job.get("params") or {}).get("app"), severity="warn", ref={"job": job["id"]})
        self.p.store.audit("delivery_refused", str(job["id"]), after={"reason": why})
        return None

    def refused(self, job):
        """Why a build's tests could not be offered (None when they were, or none were made)."""
        if not isinstance(job, str) or not ID.match(job):
            return None
        try:
            return json.loads((self.folder() / job / "refused.json").read_text(encoding="utf-8")).get("reason")
        except (OSError, ValueError):
            return None

    def manifest(self, did):
        """The delivery's manifest (KeyError: no such delivery in the request's project)."""
        return json.loads((self._one(did) / "manifest.json").read_text(encoding="utf-8"))

    def fetched(self, did):
        try:
            data = json.loads((self._one(did) / "fetched.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            return {}
        return data if isinstance(data, dict) else {}

    def mark_fetched(self, did, user):
        """Records that the person's local program wrote the delivery into their copy."""
        folder = self._one(did)
        data = self.fetched(did)
        data[str(user)] = time.time()
        (folder / "fetched.json").write_text(json.dumps(data), encoding="utf-8")
        return data

    def listing(self, user, everything=False, job=None, framework=None):
        """The project's deliveries, newest first, each marked "mine" (the person started the build) and "fetched" (when
        this person's local program wrote it). By default every one the person may see; job / framework narrow it."""
        out = []
        folder = self.folder()
        for path in sorted(folder.glob("*/manifest.json")) if folder.is_dir() else []:
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (job and job not in (row.get("jobs") or [row.get("job")])) or (framework and row.get("framework") != framework):
                continue
            mine = row.get("started_by") == user
            if not mine and not everything:
                continue
            files = row.get("files") or []
            out.append({"id": row["id"], "job": row.get("job"), "app": row.get("app"),
                        "framework": row.get("framework"), "target": row.get("target"),
                        "started_by": row.get("started_by"), "created_at": row.get("created_at"),
                        "files": len(files), "bytes": sum(f.get("size") or 0 for f in files), "mine": mine,
                        "fetched": self.fetched(row["id"]).get(str(user))})
        return sorted(out, key=lambda r: r.get("created_at") or 0, reverse=True)

    def contents(self, did):
        """The delivery's manifest with each file's content (base64): only files the manifest names, read from the
        delivery's own folder, never through a link."""
        folder = self._one(did)
        manifest = self.manifest(did)
        base = (folder / "files").resolve()
        files = []
        for entry in manifest.get("files") or []:
            path = (base / entry["path"])
            if path.is_symlink() or base not in path.resolve().parents or not path.is_file():
                continue
            files.append({**entry, "content": base64.b64encode(path.read_bytes()).decode("ascii")})
        return {**manifest, "files": files}

    # ---------------- results ----------------

    def results_map(self, fw):
        """(the results file, its reader) the framework's map names; SyncError when it names none."""
        amap = run_map(fw.get("target") or ROBOT)
        name, fmt = amap.get("results"), amap.get("format")
        if not name or not fmt:
            raise SyncError(f"{fw['name']} writes results VALIQE cannot read from another machine")
        return name, fmt

    def receive(self, user, framework, files, name=None, exit_code=0):
        """Stores the results a tester's framework wrote as a finished run of the project and lets the finish hook of
        a suite run read them (the same path as a run the server started). Returns (the job id, the files left out). KeyError: no such
        framework in the project; SyncError: a path, size or file that is not accepted."""
        fw = self.p.frameworks.get(str(framework or ""))
        results_file, _fmt = self.results_map(fw)
        try:
            exit_code = int(exit_code or 0)
        except (TypeError, ValueError):
            raise SyncError("exit_code is a number")
        if not isinstance(files, list) or not files:
            raise SyncError("send the results files")
        if len(files) > RESULTS_FILES:
            raise SyncError(f"at most {RESULTS_FILES} files in one upload")
        staged, total, seen, skipped = [], 0, set(), []
        base = Path(self.p.frameworks.records.folder("suite_runs"))
        for item in files:
            if not isinstance(item, dict):
                raise SyncError("each file is {path, content}")
            rel = clean_path(base, item.get("path"))
            if Path(rel).suffix.lower() not in RESULT_SUFFIXES and Path(rel).name != TYPED_SECRETS_FILE:
                skipped.append(rel)          # not a kind of file a run's results hold: left out, never stored
                continue
            if rel in seen:
                raise SyncError(f"{rel} is sent twice")
            seen.add(rel)
            try:
                data = base64.b64decode(str(item.get("content") or ""), validate=True)
            except (binascii.Error, ValueError):
                raise SyncError(f"{rel}: the content is not base64")
            total += len(data)
            if total > RESULTS_CAP:
                raise SyncError(f"the results are over {RESULTS_CAP // (1024 * 1024)} MB: send fewer files")
            staged.append((rel, data))
        if results_file not in seen:
            raise SyncError(f"the results file {results_file} is missing")
        job_dir = self.p.frameworks.job_dir()
        try:
            for rel, data in staged:
                target = job_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            return self.p.record_imported_run(fw, job_dir, user, name, exit_code), skipped
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

