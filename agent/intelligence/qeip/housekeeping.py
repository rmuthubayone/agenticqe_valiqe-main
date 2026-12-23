"""
Housekeeping: what the platform keeps in data/ and for how long (4.7.5).
Runs when the platform starts and once a day after; Administration ›
Settings › Storage shows the sizes and can run it now.

    job logs        data/logs/*.log older than retention.log_days
    page scans      data/page_scans/<id>/ saved, discarded or failed (and
                    a re-crawl whose job ended) longer ago than
                    retention.scan_days; a scan waiting for a decision is
                    never deleted. A scan whose job was lost (the platform
                    stopped while it ran) becomes failed.
    recordings      data/recordings/<session>/ and each project's
                    data/by_project/<project>/recordings/<session>/ older than
                    retention.session_days once their job ended; the
                    recordings themselves (agent/input/Recording) and the
                    page scans taken from them stay
    exports         data/exports/* older than retention.export_days
    backups         data/backups/* older than retention.backup_days; the
                    newest backup of each file is always kept
    failed sign-ins audit rows of failed sign-ins (outside the audit chain)
                    older than retention.failed_sign_in_days
    request counts  the rows of requests per person per minute (request_load.py)
                    older than retention.request_minutes_days

    recorder profiles data/recorder_profiles/<app> and each project's
                    data/by_project/<project>/recorder_profiles/<app> (a
                    browser profile: the application's sign-in, cookies)
                    unused for retention.profile_days (SEC-111); never one a
                    queued or running job opens (its --profile)

    crawl history   <crawl output>.history/<page>/<version>/ (output/crawl) older
                    than retention.crawl_history_days; a page whose current
                    results did not finish keeps its newest finished version
                    (the newest good result of a page is never deleted)
    crawl downloads <crawl output>/downloads/* (site.keep_downloads: statements,
                    exports of signed-in pages) older than
                    retention.crawl_download_days
    sign-in sessions output/sessions/* (live cookies of shared test identities)
                    not saved again for retention.crawl_session_hours; none
                    while a crawl job is queued or running (GAP-75)

Never touched: the database (the ledger is append-only), settings, the
KPI history (capped by insights.py), anything outside data/. Anything a
queued or running job uses is skipped.

Usage:
    hk = Housekeeping(paths, settings, store)
    hk.clean()      # -> {"at", "removed": {area: n}, "freed": bytes, "errors": [...]}
    hk.usage()      # -> {"areas": [{area, path, files, bytes}], "total", "last"}
"""

import os
import re
import shutil
import threading
import time
from pathlib import Path

STAMP_NAME = re.compile(r"^(?:.+-)?(\d{8}-\d{6})(?:-\d+)?$")   # [<name>-]<stamp>[-<n>]: what keep_copy and a publish write


def _is_link(path):
    """A symlink, or on Windows a junction (Path.is_junction, Python 3.12+)."""
    path = Path(path)
    if os.path.islink(path):
        return True
    check = getattr(path, "is_junction", None)
    return bool(check and check())


from qeip import in_use
from qeip.config import profile_folders, read_json, write_json
from qeip.requests_first import Way
from qeip.store import ALL_PROJECTS


DAY = 86400
LOST_SCAN_HOURS = 6        # a scan still "scanning" this long with no job running was lost
ENDED_SCANS = ("saved", "discarded", "failed", "recrawl")
BACKUP_STAMP = re.compile(r"^(.*)\.\d{8}-\d{6}(\.[^.]+)?$")


def _size(path):
    """(files, bytes) under path; 0, 0 when it is gone."""
    path = Path(path)
    if path.is_file():
        return 1, path.stat().st_size
    files = total = 0
    for f in path.rglob("*"):
        try:
            if f.is_file():
                files += 1
                total += f.stat().st_size
        except OSError:
            pass
    return files, total


class Housekeeping:
    LAST_FILE = "housekeeping.json"

    def __init__(self, paths, settings, store):
        self.paths, self.settings, self.store = paths, settings, store
        self._lock = threading.Lock()
        self._daily_lock = threading.Lock()     # the start-up run and the scheduler tick never run daily() together
        self._day = None
        self.frameworks = None       # set by the platform: whose roots hold the .agent/removed copies (NEW-37)
        self.backups = None          # set by the platform: the scheduled full backup is made by it (GAP-96)

    def days(self, key, default):
        return int(self.settings.get(f"retention.{key}") or default)

    def areas(self):
        d = self.paths.data
        return [("logs", self.paths.logs), ("page_scans", d / "page_scans"), ("recordings", d / "recordings"),
                ("exports", self.paths.exports), ("backups", self.paths.backups),
                ("recorder_profiles", d / "recorder_profiles"), ("agent_output", self.paths.output),
                ("crawl_outputs", self.paths.crawl_out), ("sign_in_sessions", self.paths.sessions),
                ("generated", self.paths.generated), ("crawl_backups", self.paths.workspace / "input" / "crawl_backups"),
                ("builds", d / "builds"), ("crawl_health", d / "crawl_health"),
                # DEC-35: what selfheal learns, per project and framework. Listed for its size only: clean() never
                # ages it out (it is memory, not results), so nothing above removes it
                ("selfheal_state", d / "selfheal_state")]

    # ---------------- what jobs use ----------------

    def _busy(self, folder):
        """Whether a job works in this folder: it holds a live "in use" marker the job runner wrote (qeip/in_use.py).
        A marker whose job ended, or whose process is gone, does not protect it (BUG-91)."""
        return in_use.is_live(folder, self.store)

    # ---------------- clean ----------------

    def clean(self, now=None):
        with self._lock:
            now = now or time.time()
            self._way = Way()               # one clean-up gives way to requests within one budget (NEW-218)
            report = {"at": now, "removed": {}, "freed": 0, "errors": []}
            self._turn()
            self._logs(now, report)
            self._turn()
            self._scans(now, report)
            self._turn()
            self._sessions(now, report)
            self._turn()
            self._profiles(now, report)
            self._turn()
            self._crawl_history(now, report)
            self._turn()
            self._crawl_downloads(now, report)
            self._turn()
            self._sign_in_sessions(now, report)
            self._turn()
            self._aged_files(self.paths.exports, self.days("export_days", 30), now, "exports", report)
            # each project's reports (reports.py, SEC-42): exports/by_project/<project>/
            self._turn()
            self._aged_files(self.paths.exports, self.days("export_days", 30), now, "exports", report,
                             pattern="by_project/*/*")
            self._turn()
            self._backups(now, report)
            self._turn()
            self._platform_backups(report)
            self._turn()
            self._run_results(now, report)
            for data in [self.paths.data] + sorted((self.paths.data / "workspaces").glob("*/data")):
                self._aged_entries(data / "deleted", self.days("deleted_days", 90), now, "deleted", report)
            self._turn()
            self._scenario_results(now, report)
            self._turn()
            self._removed_copies(now, report)
            self._turn()
            self._stale_run_copies(now, report)
            self._turn()
            self._stale_learning_measures(now, report)
            self._turn()
            self._database(now, report)
            self._turn()
            self._growing(now, report)
            self._turn()
            self._more_growing(now, report)
            from qeip import upgrade          # the copies made before upgrades: the newest few (GAP-92)
            gone = upgrade.prune(self.paths.data, int(self.settings.get("retention.upgrade_copies") or 3))
            if gone:
                report["removed"]["upgrade_copies"] = len(gone)
            from qeip.auth import FAILED_ACTIONS     # outside the audit chain (SEC-112): their own retention
            failed = self.store.prune_unchained(FAILED_ACTIONS, now - self.days("failed_sign_in_days", 30) * 86400)
            if failed:
                report["removed"]["failed_sign_ins"] = failed
            counted = self.store.prune_request_minutes(now - self.days("request_minutes_days", 30) * 86400)
            if counted:
                report["removed"]["request_minutes"] = counted
            audit_days = int(self.settings.get("retention.audit_days") or 0)
            if audit_days > 0:
                report["removed"]["audit_records"] = self.store.prune_audit(now - audit_days * 86400)
            audit = self.store.verify_audit(full=True)      # DEC-36: the periodic full check; it renews the checkpoint
            report["audit_check"] = {"ok": audit["ok"], "rows": audit["rows"]}
            if not audit["ok"]:
                self.store.event("audit_chain_broken", f"the full audit check found a problem: {audit['why']}",
                                 severity="error", ref={"first_bad": audit.get("first_bad")})
            write_json(self.paths.data / self.LAST_FILE, report)
            if any(report["removed"].values()) or report["errors"]:
                parts = [f"{n} {area.replace('_', ' ')}" for area, n in report["removed"].items() if n]
                self.store.event("housekeeping", f"removed {', '.join(parts) or 'nothing'}, "
                                 f"{report['freed'] // 1024} KB freed",
                                 severity="warn" if report["errors"] else "info", ref=report)
            return report

    def daily(self, now=None):
        """Called by the scheduler's loop: cleans once per calendar day."""
        today = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
        if not self._daily_lock.acquire(blocking=False):
            return None                             # another run is on it now: that one makes the backup and the clean-up
        try:
            if self.backups is not None:
                try:
                    self.backups.scheduled(now)     # the scheduled full backup, when it is due (GAP-96)
                except Exception as exc:            # noqa: BLE001 - reported, never stops the clean-up
                    self.store.event("backup_failed", f"the scheduled backup failed: {exc}", severity="error")
            if self._day != today:
                self._day = today
                return self.clean(now)
            return None
        finally:
            self._daily_lock.release()

    STALE_RUN_COPY_S = 86400

    def _stale_run_copies(self, now, report):
        """The fresh framework copies a run makes (data/run_copies/run-*) are deleted by the job itself; one a killed
        job left behind is removed when it is over a day old (R2)."""
        folder = self.paths.data / "run_copies"
        if not folder.is_dir():
            return
        from qeip.frameworks import framework_git
        for copy in folder.glob("run-*"):
            try:
                if copy.is_dir() and now - copy.stat().st_mtime > self.STALE_RUN_COPY_S and not self._busy(copy):
                    files, size = _size(copy)
                    framework_git()._rmtree(copy)
                    report["removed"]["run_copies"] = report["removed"].get("run_copies", 0) + 1
                    report["freed"] += size
            except OSError as exc:
                report["errors"].append(f"{self.paths.rel(copy)}: {exc.strerror or exc}")

    STALE_MEASURE_S = 86400

    def _stale_learning_measures(self, now, report):
        """The folder of a learning measure's replay (learning_measure.py: <records>/learning_measures/<stamp>, the
        project's own under by_project) is removed by the job's finish; one left behind (the platform stopped while it
        ran) goes when it is over a day old and no live job works in it."""
        data = self.paths.data
        roots = [data / "learning_measures"] + sorted(data.glob("by_project/*/learning_measures"))
        for root in roots:
            if not root.is_dir():
                continue
            for folder in root.iterdir():
                try:
                    if folder.is_dir() and now - folder.stat().st_mtime > self.STALE_MEASURE_S and not self._busy(folder):
                        self._remove(folder, "learning_measures", report)
                except OSError as exc:
                    report["errors"].append(f"{self.paths.rel(folder)}: {exc.strerror or exc}")

    def _turn(self):
        """Between units of the clean-up (a step, a file, a folder): a request being answered goes first (NEW-218)."""
        way = getattr(self, "_way", None)
        if way is not None:
            way()

    def _remove(self, path, area, report):
        self._turn()
        files, size = _size(path)
        try:
            if Path(path).is_dir():
                shutil.rmtree(path)
            else:
                Path(path).unlink()
        except OSError as exc:      # OneDrive or a viewer may hold a file: try again next time
            report["errors"].append(f"{self.paths.rel(path)}: {exc.strerror or exc}")
            return False
        report["removed"][area] = report["removed"].get(area, 0) + 1
        report["freed"] += size
        return True

    def _logs(self, now, report):
        report["removed"].setdefault("logs", 0)
        self._aged_files(self.paths.logs, self.days("log_days", 30), now, "logs", report, pattern="*.log",
                         skip=("server.log",))      # the server's own log rotates itself (GAP-105)

    def _aged_files(self, folder, days, now, area, report, pattern="*", skip=(), links=True):
        report["removed"].setdefault(area, 0)
        cutoff = now - days * DAY
        for f in Path(folder).glob(pattern):
            self._turn()
            if f.name in skip or (not links and _is_link(f)):
                continue
            try:
                old = f.is_file() and f.stat().st_mtime < cutoff
            except OSError:
                continue
            if old:
                self._remove(f, area, report)

    def _scans(self, now, report):
        report["removed"].setdefault("page_scans", 0)
        root = self.paths.data / "page_scans"
        cutoff = now - self.days("scan_days", 30) * DAY
        running_jobs = {j["id"] for j in self.store.active_jobs()}       # every one, not the newest 500 (NEW-214)
        for path in root.glob("*/item.json"):
            self._turn()
            folder = path.parent
            if self._busy(folder):
                continue
            item = read_json(path)
            if not isinstance(item, dict):
                continue
            status = item.get("status")
            if status == "scanning":
                if item.get("created_at", now) < now - LOST_SCAN_HOURS * 3600:
                    item.update(status="failed", error="the scan job was lost (the platform stopped while it ran)")
                    write_json(path, item)
                continue
            if status not in ENDED_SCANS or (status == "recrawl" and item.get("recrawl_job") in running_jobs):
                continue
            ended = max(item.get("created_at") or 0, (item.get("saved") or {}).get("at") or 0,
                        item.get("discarded_at") or 0, item.get("recrawled_at") or 0)
            if ended < cutoff:
                self._remove(folder, "page_scans", report)

    def _sessions(self, now, report):
        report["removed"].setdefault("recordings", 0)
        cutoff = now - self.days("session_days", 14) * DAY
        homes = [self.paths.data / "recordings"] + sorted((self.paths.data / "by_project").glob("*/recordings"))
        for folder in [f for home in homes if home.is_dir() for f in home.iterdir()]:
            # tries/: the journeys' last tries (recordings.py), not a session
            if not folder.is_dir() or self._busy(folder) or folder.name == "tries":
                continue
            if self._newest_mtime(folder) < cutoff:
                self._remove(folder, "recordings", report)

    @staticmethod
    def _newest_mtime(folder):
        """When anything in a folder last changed: a folder's own time moves only when a direct child is added or
        removed, so a session written deeper down would look old (BUG-91). An unreadable folder counts as new."""
        try:
            newest = Path(folder).stat().st_mtime
            for root, dirs, files in os.walk(folder):
                for name in dirs + files:
                    newest = max(newest, os.stat(os.path.join(root, name)).st_mtime)
            return newest
        except OSError:
            return float("inf")

    # ---------------- crawl outputs (GAP-75) ----------------

    @staticmethod
    def _finished(folder):
        report = read_json(Path(folder) / "crawl_report.json")
        return isinstance(report, dict) and bool(report.get("finished"))

    @staticmethod
    def _version_time(version):
        """When a history version was kept: its folder's name (<YYYYmmdd-HHMMSS>-<nn>), else its time."""
        try:
            return time.mktime(time.strptime(version.name[:15], "%Y%m%d-%H%M%S"))
        except ValueError:
            try:
                return version.stat().st_mtime
            except OSError:
                return None

    def _crawl_history(self, now, report):
        """Earlier versions of crawled pages older than retention.crawl_history_days; the newest good result of a
        page is never deleted (its current results, else its newest finished version)."""
        cutoff = now - self.days("crawl_history_days", 90) * DAY
        root = self.paths.crawl_out
        for history in sorted(root.glob("*.history")) if root.is_dir() else []:
            output = root / history.name[:-len(".history")]
            for page in [p for p in history.iterdir() if p.is_dir()]:
                versions = sorted((v for v in page.iterdir() if v.is_dir()), reverse=True)
                keep = None
                if not self._finished(output / page.name):
                    keep = next((v for v in versions if self._finished(v)), None)
                for version in versions:
                    kept_at = self._version_time(version)
                    if version != keep and kept_at is not None and kept_at < cutoff:
                        self._remove(version, "crawl_history", report)
                if not any(page.iterdir()):
                    shutil.rmtree(page, ignore_errors=True)

    def _crawl_downloads(self, now, report):
        """Files a crawl kept (site.keep_downloads) older than retention.crawl_download_days."""
        root = self.paths.crawl_out
        for folder in sorted(root.glob("*/downloads")) if root.is_dir() else []:
            cutoff = now - self.days("crawl_download_days", 30) * DAY
            for f in folder.iterdir():
                try:
                    old = f.is_file() and f.name != ".gitignore" and f.stat().st_mtime < cutoff
                except OSError:
                    continue
                if old:
                    self._remove(f, "crawl_downloads", report)

    def _sign_in_sessions(self, now, report):
        """Saved sign-in sessions not saved again for retention.crawl_session_hours (and their sign-in counts);
        none while a crawl job is queued or running (it may be using one)."""
        folder = self.paths.sessions
        if not folder.is_dir() or any(self.store.list_jobs(kind="crawl", status=status, limit=1, project=ALL_PROJECTS)
                                      for status in ("QUEUED", "RUNNING")):
            return
        cutoff = now - self.days("crawl_session_hours", 24) * 3600
        for f in folder.iterdir():
            try:
                old = f.is_file() and f.name != ".gitignore" and f.stat().st_mtime < cutoff
            except OSError:
                continue
            if old:
                self._remove(f, "sign_in_sessions", report)

    def _profiles_in_use(self):
        """The recorder profiles a queued or running job opens: the folder after --profile in its command."""
        used = set()
        for job in self.store.active_jobs():            # every one, not the newest 500 (NEW-214)
            for value in profile_folders(job.get("command") or []):
                try:
                    used.add(Path(self.paths.resolve(value)).resolve())
                except (OSError, ValueError):
                    pass
        return used

    @staticmethod
    def _last_used(profile):
        """When a browser profile was last used: the newest time of the folder, its entries and those of its
        Default profile (where the browser writes its cookies on every use); no walk of its caches."""
        times = []
        for folder in (profile, profile / "Default", profile / "Default" / "Network"):
            try:
                times.append(folder.stat().st_mtime)
                times += [f.stat().st_mtime for f in folder.iterdir()]
            except OSError:
                continue
        return max(times) if times else None

    def _profiles(self, now, report):
        """Recorder profiles (an application's sign-in) unused for retention.profile_days (SEC-111)."""
        cutoff = now - self.days("profile_days", 30) * DAY
        used = self._profiles_in_use()
        homes = [self.paths.data / "recorder_profiles"] + sorted(self.paths.data.glob("by_project/*/recorder_profiles"))
        for profile in [p for home in homes if home.is_dir() for p in home.iterdir() if p.is_dir()]:
            if profile.resolve() in used:
                continue
            last = self._last_used(profile)
            if last is not None and last < cutoff:
                self._remove(profile, "recorder_profiles", report)

    def _run_results(self, now, report, keep_newest=20):
        """Suite run result folders (data/suite_runs/<time>) older than retention.run_days, except the newest
        keep_newest and any a queued or running job writes (its params' results folder)."""
        report["removed"].setdefault("run_results", 0)
        cutoff = now - self.days("run_days", 90) * DAY
        # the older folder and each project's (SEC-50: data/by_project/<project>/suite_runs), newest kept in each
        self._job_results(now, report, keep_newest)
        for root in [self.paths.data / "suite_runs"] + sorted(self.paths.data.glob("by_project/*/suite_runs")):
            if root.is_dir():
                self._typed_secrets(root, report)
                self._old_runs(root, cutoff, report, keep_newest)

    def _typed_secrets(self, root, report):
        """DEC-32: a run's file of typed values (plain, git-ignored) that its end did not delete (a crash, a cancel, a
        restore): deleted from every results folder no job is writing in."""
        from e2e.secret_columns import shared
        rule = shared()
        for folder in (f for f in root.iterdir() if f.is_dir() and not _is_link(f)):
            if self._busy(folder):
                continue
            left = rule.typed_secret_files(folder)
            if left:
                rule.drop_typed_secrets(folder)
                report["removed"]["typed_secrets"] = report["removed"].get("typed_secrets", 0) + len(left)

    def _job_results(self, now, report, keep_newest=20):
        """RUN-D: the run jobs' own copies of a test's result (data/job_results/<job>/<test>) older than
        retention.run_days, except each test's newest keep_newest (so one busy test never pushes out another's) and
        those of a quarantined test."""
        root = self.paths.data / "job_results"
        if not root.is_dir() or _is_link(root):
            return
        held = self._quarantined_tests()
        by_test = {}
        for job in root.iterdir():
            if job.is_dir() and not _is_link(job):
                for folder in job.iterdir():
                    if folder.is_dir() and not _is_link(folder):
                        by_test.setdefault(folder.name, []).append(folder)
        cutoff = now - self.days("run_days", 90) * DAY
        busy = {j["id"] for j in self.store.active_jobs()}               # every one, not the newest 500 (NEW-214)
        for test, folders in by_test.items():
            if test in held:
                continue
            folders.sort(key=lambda f: f.stat().st_mtime, reverse=True)
            for folder in folders[keep_newest:]:
                job_id = folder.parent.name
                if job_id in busy:
                    continue
                try:
                    old = folder.stat().st_mtime < cutoff
                except OSError:
                    continue
                if old and self._remove(folder, "run_results", report):
                    try:
                        folder.parent.rmdir()          # the job's folder, when no test's result is left in it
                    except OSError:
                        pass

    def _quarantined_tests(self):
        """The tests held out of the checks (the flakiness file); none when it cannot be read."""
        held = set()
        files = [self.paths.data / "quarantine.json", self.paths.project_data / "quarantine.json"]
        files += sorted((self.paths.data / "workspaces").glob("*/data/quarantine.json"))
        for f in files:
            try:
                data = read_json(f, {})
            except (OSError, ValueError):
                continue
            held.update(data if isinstance(data, dict) else ())
        return held

    def _old_runs(self, root, cutoff, report, keep_newest):
        folders = sorted((f for f in root.iterdir() if f.is_dir()), key=lambda f: f.stat().st_mtime, reverse=True)
        for folder in folders[keep_newest:]:
            if self._busy(folder):
                continue
            try:
                old = folder.stat().st_mtime < cutoff
            except OSError:
                continue
            if old:
                self._remove(folder, "run_results", report)

    def _scenario_folders(self):
        """The platform's scenario folder and each project's (Settings: scenario.project), when they are ones."""
        values = [self.settings.get("scenario.project") or ""]
        projects = self.store.doc_get("projects", {})[0] or {}
        values += [(p.get("settings") or {}).get("scenario.project") or "" for p in projects.values()
                   if isinstance(p, dict)]
        folders = set()
        for value in values:
            value = str(value).strip()
            if value:
                folder = self.paths.resolve(value)
                if (folder / "Scenarios").is_dir() and (folder / "frameworks.json").is_file():
                    folders.add(folder.resolve())
        return sorted(folders)

    def _scenario_results(self, now, report, keep_newest=20):
        """Scenario Builder run folders (<scenario folder>/Results/<run>) older than retention.scenario_result_days
        (0: off, the default), except the newest keep_newest of each folder, Deleted Scenarios, and runs a queued or
        running job writes."""
        report["removed"].setdefault("scenario_results", 0)
        days = int(self.settings.get("retention.scenario_result_days") or 0)
        if days <= 0:
            return
        cutoff = now - days * DAY
        for folder in self._scenario_folders():
            results = folder / "Results"
            if not results.is_dir():
                continue
            runs = sorted((r for r in results.iterdir() if r.is_dir() and r.name != "Deleted Scenarios"),
                          key=lambda r: r.stat().st_mtime, reverse=True)
            for run in runs[keep_newest:]:
                if self._busy(run):
                    continue
                try:
                    old = run.stat().st_mtime < cutoff
                except OSError:
                    continue
                if old:
                    self._remove(run, "scenario_results", report)

    def _removed_copies(self, now, report):
        """The dated copies a publish or an API --replace sets aside (<framework>/.agent/removed/<stamp>), older than
        retention.deleted_days like the platform's own deleted items (NEW-37)."""
        report["removed"].setdefault("removed_copies", 0)
        try:
            roots = {Path(f["root"]) for f in self.frameworks.list(everything=True)} if self.frameworks else set()
        except Exception as exc:       # a framework list that cannot be read: housekeeping goes on
            report["errors"].append(f"frameworks: {exc}")
            roots = set()
        # NEW-75: the API test cases a regeneration sets aside are in each project's own test cases area
        # (<workspace>/input/test_cases/api/.agent/removed), the same age rule
        workspaces = [self.paths.agent_workspace] + sorted((self.paths.data / "workspaces").glob("*"))
        roots |= {w / "input" / "test_cases" / "api" for w in workspaces if not _is_link(w)}
        cutoff = now - self.days("deleted_days", 90) * DAY
        for root in sorted(roots):
            folder = root / ".agent" / "removed"
            if _is_link(root / ".agent") or _is_link(folder) or not folder.is_dir():
                continue            # a link may lead anywhere: leave it and what it points to alone
            for entry in folder.iterdir():
                found = STAMP_NAME.match(entry.name)
                if not found:
                    continue        # only the [<name>-]<YYYYMMDD-HHMMSS>[-<n>] copies a publish or an API replace writes
                try:
                    old = time.mktime(time.strptime(found.group(1), "%Y%m%d-%H%M%S")) < cutoff   # the age is the stamp's
                except (ValueError, OverflowError):
                    continue
                if not old:
                    continue
                if _is_link(entry):     # the link itself goes, never what it points to
                    try:
                        os.rmdir(entry) if entry.is_dir() and not os.path.islink(entry) else entry.unlink()
                        report["removed"]["removed_copies"] += 1
                    except OSError as exc:
                        report["errors"].append(f"{self.paths.rel(entry)}: {exc.strerror or exc}")
                    continue
                self._remove(entry, "removed_copies", report)

    def _aged_entries(self, root, days, now, area, report):
        """Entries two levels down (root/<kind>/<entry>) older than days: deleted items by kind."""
        report["removed"].setdefault(area, 0)
        root = Path(root)
        if not root.is_dir():
            return
        cutoff = now - days * DAY
        for kind in (k for k in root.iterdir() if k.is_dir()):
            for entry in kind.iterdir():
                try:
                    old = entry.stat().st_mtime < cutoff
                except OSError:
                    continue
                if old:
                    self._remove(entry, area, report)

    def _database(self, now, report):
        """A daily copy of the database in data/backups/db (the newest retention.db_backups kept), and SQLite's
        own upkeep."""
        folder = self.paths.backups / "db"
        stamp = time.strftime("%Y%m%d", time.localtime(now))
        ext = self.store.q.connection.BACKUP_EXT
        target = folder / f"qeip-{stamp}{ext}"
        try:
            if not target.exists():
                self.store.backup_to(target)
                report["db_backup"] = self.paths.rel(target)
            keep = max(1, int(self.settings.get("retention.db_backups") or 7))
            for old in sorted(folder.glob(f"qeip-*{ext}"), reverse=True)[keep:]:
                self._remove(old, "db_backups", report)
            self.store.optimize()
        except Exception as exc:          # a failed copy is reported, never stops the clean-up
            report["errors"].append(f"database backup: {exc}")

    def _idle(self):
        return not any(self.store.list_jobs(status=s, limit=1, project=ALL_PROJECTS) for s in ("QUEUED", "RUNNING"))

    def _growing(self, now, report):
        """What grows without bound outside data/ (GAP-106): the agent's output by age, its append-only .jsonl files
        by size, and the events and model-call tables by age (then the database file is compacted). Nothing here is
        touched while a job runs: the pipeline writes into these files and folders."""
        try:
            ledger = int(self.settings.get("retention.ledger_days") or 0)
            if ledger > 0:
                gone = self.store.prune_ledger(now - ledger * DAY)
                if gone:
                    report["removed"]["ledger_rows"] = gone
                    self.store.compact()
            if not self._idle():
                return
            out = Path(self.paths.output)
            cap = int(self.settings.get("retention.jsonl_mb") or 0) * 1024 * 1024
            if cap and out.is_dir():
                for f in out.glob("*.jsonl"):
                    self._trim_lines(f, cap, report)
            days = int(self.settings.get("retention.output_days") or 0)
            if days > 0 and out.is_dir():
                report["removed"].setdefault("agent_output", 0)
                for entry in out.iterdir():
                    if entry.name == "data" or entry.suffix == ".jsonl":
                        continue
                    try:
                        old = entry.stat().st_mtime < now - days * DAY
                    except OSError:
                        continue
                    if old:
                        self._remove(entry, "agent_output", report)
        except Exception as exc:          # a failed step is reported, never stops the clean-up
            report["errors"].append(f"growing files: {exc}")

    def _more_growing(self, now, report):
        """GAP-106, the rest: earlier crawl backups, crawl-health records, the agent's generated
        folders (by age; 0 keeps them) and the step rows of the database. Never while a job runs, never a recent item."""
        try:
            if not self._idle():
                return
            roots = [self.paths.data] + [r for r in sorted((self.paths.data / "workspaces").glob("*/data"))
                                         if not _is_link(r) and not _is_link(r.parent)]
            for key, default, area, folders in (
                    ("crawl_backup_days", 90, "crawl_backups", [self.paths.workspace / "input" / "crawl_backups"]),
                    ("generated_days", 0, "generated", [self.paths.generated])):
                days = self.days(key, default)
                for folder in folders:
                    if days > 0 and folder.is_dir() and not _is_link(folder):
                        report["removed"].setdefault(area, 0)
                        for entry in folder.iterdir():
                            if entry.name.startswith(".") or _is_link(entry):
                                continue
                            if self._newest_mtime(entry) < now - days * DAY:
                                self._remove(entry, area, report)
            days = self.days("crawl_health_days", 180)
            for root in roots + sorted((self.paths.data / "by_project").glob("*")):
                health = root / "crawl_health"
                if _is_link(root) or _is_link(health):
                    continue
                if health.is_dir():
                    self._aged_files(health, days, now, "crawl_health", report, pattern="*", links=False)
            steps = int(self.settings.get("retention.step_days") or 0)
            if steps > 0:
                gone = self.store.prune_steps(now - steps * DAY)
                if gone:
                    report["removed"]["step_rows"] = gone
                    self.store.compact()
        except Exception as exc:          # a failed step is reported, never stops the clean-up
            report["errors"].append(f"more growing files: {exc}")

    def _trim_lines(self, path, cap, report):
        """A file over `cap` bytes keeps its newest lines (about half the cap)."""
        try:
            size = path.stat().st_size
            if size <= cap:
                return
            with open(path, "rb") as f:
                f.seek(max(0, size - cap // 2))
                tail = f.read()
            tail = tail[tail.find(b"\n") + 1:] if size > cap // 2 else tail      # begin on a whole line
            tmp = path.with_name(path.name + ".trimming")
            tmp.write_bytes(tail)
            tmp.replace(path)
            report["removed"]["jsonl_bytes"] = report["removed"].get("jsonl_bytes", 0) + size - len(tail)
            report["freed"] += size - len(tail)
        except OSError as exc:
            report["errors"].append(f"{self.paths.rel(path)}: {exc.strerror or exc}")

    def _platform_backups(self, report):
        """Manual and safety full backups older than backup.manual_days (the scheduled ones are pruned by count)."""
        if self.backups is None:
            return
        gone = self.backups.prune_old(int(self.settings.get("backup.manual_days") or 90))
        if gone:
            report["removed"]["platform_backups"] = len(gone)

    def _backups(self, now, report):
        """Backups older than the setting, except the newest of each file (name.<stamp>.ext)."""
        report["removed"].setdefault("backups", 0)
        cutoff = now - self.days("backup_days", 90) * DAY
        newest = {}
        files = [f for f in self.paths.backups.glob("*") if f.is_file()]
        for f in files:
            m = BACKUP_STAMP.match(f.name)
            key = (m.group(1) + (m.group(2) or "")) if m else f.name
            if key not in newest or f.name > newest[key].name:
                newest[key] = f
        keep = {f.name for f in newest.values()}
        for f in files:
            try:
                old = f.stat().st_mtime < cutoff
            except OSError:
                continue
            if old and f.name not in keep:
                self._remove(f, "backups", report)

    # ---------------- usage ----------------

    def usage(self):
        areas = []
        for area, path in self.areas():
            files, size = _size(path)
            areas.append({"area": area, "path": self.paths.rel(path), "files": files, "bytes": size})
        if self.store.file_based:
            db = sum(_size(f)[1] for f in self.paths.data.glob("qeip.sqlite*"))
            areas.append({"area": "database", "path": self.paths.rel(self.paths.data / "qeip.sqlite"),
                          "files": None, "bytes": db})
        else:                                     # a server holds it: no file in the data folder to measure
            areas.append({"area": "database", "path": "the database server", "files": None, "bytes": 0})
        try:
            free = shutil.disk_usage(self.paths.data).free
        except OSError:
            free = None
        return {"free_bytes": free, "areas": areas, "total": sum(a["bytes"] for a in areas),
                "last": read_json(self.paths.data / self.LAST_FILE)}
