"""
Config: platform paths, JSON config files and platform settings (4.7.5).

Platform config lives in agent/intelligence/config/*.json; it is created with
defaults on first start, validated on save, written atomically, and every
change is audited by the caller. Pipeline JSON files the user edits on purpose
(crawl configs, test_data.json, action_catalog.json) go through write_json
too, with a timestamped backup first.

Usage:
    paths = Paths.discover()                  # repo root from this file
    settings = Settings(paths)
    settings.values(); settings.save(changes)
"""

import contextlib
import copy
import json
import os
import shutil
import threading
import time
from pathlib import Path

from qeip import schema


# ============================================================
# Paths
# ============================================================

def state_home():
    """agent/src/state_home.py of the platform's own checkout (standard library only), loaded once by its path
    (e2e.agent_source): the portal does not put agent/src on sys.path, and a repository it is pointed at may be a copy
    without it."""
    from e2e import agent_source
    return agent_source.load("state_home", "qeip_state_home")


class Paths:
    """Every folder the platform reads or writes, resolved once."""

    def __init__(self, repo, platform_root=None, data_dir=None):
        self.framework_hook = None       # frameworks.py: the request's project's main framework, else None
        self.workspace_hook = None       # projects.py: the request's project's own workspace folder, else None
        self.repo = Path(repo).resolve()
        self.agent = self.repo / "agent"
        self.src = self.agent / "src"
        self.platform = Path(platform_root or self.agent / "intelligence").resolve()
        # QEIP_HOME (state_home.py, opt-in): the installation's config, shared crawl configs and data live outside the
        # code tree; the first start copies what the code tree holds. Not set: the folders below, as always.
        state = state_home()
        self.config = state.config_folder(self.platform / "config")
        self.data = Path(data_dir or state.data_folder(self.platform / "data")).resolve()
        self.logs = self.data / "logs"
        self.backups = self.data / "backups"
        self.envs = self.data / "envs"
        self.exports = self.data / "exports"
        self.ui = self.platform / "ui"
        self.db = self.data / "qeip.sqlite"
        # input/, output/, generated/ and learning/ of the shared workspace: <home>/workspace with a home, else agent/
        self.agent_workspace = Path(state.workspace_folder(self.agent))
        # the crawl defaults and new-application templates every workspace shares
        self.shared_configs = state.crawl_configs(self.agent / "crawl_configs")
        # the Robot framework the keyword catalog and the scenario builder work on (frameworks.py sets it);
        # by default the one the agents write to (agent/framework.json), else the repo
        self.framework = self.repo
        try:
            folder = json.loads(state.config_file("framework.json", self.agent / "framework.json")
                                .read_text(encoding="utf-8")).get("framework_dir")
            if folder and (self.repo / folder).is_dir():
                self.framework = (self.repo / folder).resolve()
        except (OSError, ValueError):
            pass
        # with the frameworks in folders of their own: the folder holding them is the workspace
        # (frameworks.py: every framework found there is one the scenario builder can work on)
        self.default_framework = self.framework
        self.default_workspace = self.framework.parent if self.framework != self.repo else self.repo
        self.framework_roots = []        # other registered frameworks: readable through /api/file
        for d in (self.config, self.data, self.logs, self.backups, self.envs, self.exports):
            d.mkdir(parents=True, exist_ok=True)

    # Folders git ignores (they hold a person's own files) that a clone does not have (GAP-100). Each is made on the
    # first start with a short note saying what goes in it; one that exists is never touched.
    AGENT_FOLDERS = {
        "input": ("Your test cases and recordings",
                  "Put your test cases in input/test_cases (spreadsheets or text, one test per file or sheet), page\n"
                  "definitions in input/pages and recordings in input/Recording. This folder is yours: VALIQE reads it\n"
                  "and never changes your test cases. Git ignores it, so it is not part of a clone: keep it in your own\n"
                  "backup (the Backups screen includes it).\n"),
        "output": ("What the pipeline writes",
                   "Crawl results, builds, screenshots and run logs of the agent land here. It can be rebuilt by running\n"
                   "the stages again; the Storage screen shows its size and housekeeping can clear old sessions.\n"
                   "Git ignores it.\n"),
        "reference": ("Reference material for the test-case reader",
                      "Optional. The reader code is in reference/reader (part of the repository). The workbooks, index\n"
                      "and baseline it uses are local to a machine and not in git: build the index with\n"
                      "reference/reader/reference_index.py from your own reference workbooks. Without them the\n"
                      "stages that use reference data report what is missing; the platform itself starts without.\n"),
    }

    def ensure_agent_folders(self):
        """Make agent/input, agent/output and agent/reference when a clone has none, each with a README.md. Returns
        the names made. A folder that exists is left exactly as it is."""
        made = []
        for name, (title, text) in self.AGENT_FOLDERS.items():
            folder = self.agent_workspace / name
            if folder.exists():
                continue
            try:
                folder.mkdir(parents=True)
                (folder / "README.md").write_text(f"# {title}\n\n{text}", encoding="utf-8")
                made.append(name)
            except OSError:
                continue
        return made

    # ---------------- the request's workspace ----------------
    # A project with a workspace of its own (projects.py) keeps its tests, scans, crawl configs and the
    # pipeline's files there; every other request works in agent/ itself, as before.

    def own_workspace(self):
        """The request's project's own workspace folder, or None (the agent's folders)."""
        if not self.workspace_hook:
            return None
        try:
            own = self.workspace_hook()
        except Exception:                # a broken hook: the shared folders, never another project's
            return None
        return Path(own) if own else None

    @property
    def workspace(self):
        return self.own_workspace() or self.agent_workspace

    @property
    def generated(self):
        return self.workspace / "generated"

    @property
    def output(self):
        return self.workspace / "output"

    @property
    def crawl_out(self):
        return self.output / "crawl"

    @property
    def sessions(self):
        return self.output / "sessions"

    @property
    def tests_dir(self):
        return self.workspace / "input" / "test_cases"

    @property
    def scans_dir(self):
        return self.workspace / "input" / "pages"

    @property
    def recordings_dir(self):
        return self.workspace / "input" / "Recording"

    @property
    def crawl_configs(self):
        own = self.own_workspace()
        return own / "crawl_configs" if own else self.shared_configs

    @property
    def project_data(self):
        """Where records kept per test (owning application, test data edits, versions, the bin, quarantine)
        live: the workspace's own data folder, else the platform's."""
        own = self.own_workspace()
        return own / "data" if own else self.data

    @property
    def framework(self):
        """The framework the request works on: its project's main framework, else the platform's active one."""
        own = self.framework_hook() if self.framework_hook else None
        return own or self._framework

    @framework.setter
    def framework(self, value):
        self._framework = value

    @classmethod
    def discover(cls, **kwargs):
        # agent/intelligence/qeip/config.py -> repo root is three levels up from qeip
        return cls(Path(__file__).resolve().parents[3], **kwargs)

    def rel(self, path):
        """Path relative to the repo root when inside it (for display and commands)."""
        try:
            return str(Path(path).resolve().relative_to(self.repo))
        except ValueError:
            return str(path)

    def resolve(self, value):
        p = Path(value)
        return p if p.is_absolute() else (self.repo / p)

    def readable_roots(self):
        """Folders /api/file may read from."""
        return [self.generated, self.output, self.tests_dir, self.crawl_configs, self.logs,
                self.scans_dir, self.recordings_dir, self.platform / "design",
                self.repo / "Resources", self.repo / "Apps", self.repo / "Tests",
                self.framework / "Resources", self.framework / "Apps", self.framework / "Tests"] + list(self.framework_roots)


# ============================================================
# JSON files
# ============================================================

# Windows: a file another writer is replacing (os.replace) cannot be opened for a moment, nor replaced while a
# reader holds it open; both sides wait this long for the other before they give up (BUG-51).
BUSY_WAIT_S = 5.0
BUSY_PAUSE_S = 0.02


def _read_text(path):
    """The file's text; a PermissionError while another writer replaces it (Windows) is waited out."""
    end = None
    while True:
        try:
            return Path(path).read_text(encoding="utf-8")
        except PermissionError:
            if os.name != "nt" or Path(path).is_dir():
                raise
            end = end or time.monotonic() + BUSY_WAIT_S
            if time.monotonic() > end:
                raise
            time.sleep(BUSY_PAUSE_S)


# The text of state files read lately, kept while the file's modified time and size are unchanged (ARC-64): a
# request reads users.json, projects.json and settings.json several times. Only a file untouched for a while is
# kept (a coarse clock could hide a second write in the same tick), and our own writes drop their entry. Each read
# still parses the text, so no caller ever shares or changes another's data.
_TEXT_CACHE = {}
_CACHE_SETTLE_S, _CACHE_MAX_BYTES, _CACHE_MAX_FILES = 2.0, 1_000_000, 256
_cache_lock = threading.Lock()


def _file_text(path):
    key = str(path)
    st = os.stat(key)                                  # FileNotFoundError as before
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _TEXT_CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    text = _read_text(key)
    if time.time() - st.st_mtime > _CACHE_SETTLE_S and st.st_size <= _CACHE_MAX_BYTES:
        with _cache_lock:
            if len(_TEXT_CACHE) >= _CACHE_MAX_FILES:
                _TEXT_CACHE.clear()
            _TEXT_CACHE[key] = (stamp, text)
    return text


def read_json(path, default=None):
    try:
        return json.loads(_file_text(path))
    except FileNotFoundError:
        return default
    except ValueError as exc:
        raise ValueError(f"{path}: invalid JSON ({exc})")


def write_json(path, data, backup_dir=None):
    """Atomic write; with backup_dir the previous file is copied there first."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if backup_dir and path.exists():
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}"
        shutil.copy2(path, backup)
    # a temporary file of this writer's own (process and thread), then one rename: two writers never share it
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    from qeip import private_files
    if private_files.is_private(path):      # hashes, secrets: owner-only before it has a byte (SEC-114)
        if backup:
            private_files.restrict(backup)
        with open(private_files.create_empty(tmp), "w", encoding="utf-8") as f:
            f.write(text)
    else:
        tmp.write_text(text, encoding="utf-8")
    with _cache_lock:
        _TEXT_CACHE.pop(str(path), None)
    end = time.monotonic() + BUSY_WAIT_S
    while True:
        try:
            os.replace(tmp, path)
            break
        except PermissionError:          # Windows: a reader or a virus scan holds the file a moment
            if time.monotonic() > end:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(BUSY_PAUSE_S)
    return backup


_THREAD_LOCKS = {}
_THREAD_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def file_lock(path, timeout=30.0):
    """Hold <path>.lock while reading, changing and writing a shared file, so two writers (threads, the
    portal and a pipeline process, two portals) never lose each other's change. Blocks up to timeout seconds."""
    lock_path = Path(str(path) + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCKS_GUARD:
        local = _THREAD_LOCKS.setdefault(str(lock_path.resolve()), threading.RLock())
    with local:
        f = open(lock_path, "a+")
        try:
            end = time.time() + timeout
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.time() > end:
                        raise TimeoutError(f"{path} is held by another writer")
                    time.sleep(0.05)
            try:
                yield
            finally:
                try:
                    if os.name == "nt":
                        import msvcrt
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            f.close()


def update_json(path, change, default=None):
    """Read, change and write a JSON file under its lock: change(data) edits data in place or returns the
    new data. Returns what was written."""
    with file_lock(path):
        data = read_json(path, default if default is not None else {})
        result = change(data)
        data = data if result is None else result
        write_json(path, data)
        return data


# ============================================================
# Platform settings (4.7.5)
# ============================================================

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

SETTINGS_FIELDS = [
    {"key": "paths.tests_dir", "label": "Test cases folder", "type": "str",
     "default": "agent/input/test_cases", "group": "Paths",
     "help": "The folders that hold the test cases, each with a test_case.json"},
    {"key": "paths.scans_dir", "label": "Scans folder", "type": "str",
     "default": "agent/input/pages", "group": "Paths",
     "help": "A build uses this folder only when its application has no crawl; otherwise it uses the application's latest crawl"},
    {"key": "defaults.app", "label": "Default application", "type": "str", "default": "", "choices_from": "apps",
     "group": "Defaults", "help": "Selected when the platform opens"},
    {"key": "defaults.env", "label": "Default environment", "type": "str", "default": "default",
     "choices_from": "environments", "env_of": "defaults.app", "group": "Defaults"},
    {"key": "e2e.playwright_trace", "label": "Playwright traces of scenario steps", "type": "enum",
     "choices": ["off", "retain-on-failure", "on", "on-first-retry"], "default": "retain-on-failure",
     "group": "Defaults", "help": "A Playwright step keeps a trace (trace.zip, opened with npx playwright "
     "show-trace) in its artifacts folder: only for a failed test by default, for every test with on, or none"},
    {"key": "server.port", "label": "Server port", "type": "int", "default": 8765,
     "min": 1024, "max": 65535, "group": "Server", "help": "Takes effect on restart"},
    {"key": "server.log_level", "label": "Server log detail", "type": "enum",
     "choices": ["DEBUG", "INFO", "WARNING", "ERROR"], "default": "INFO", "group": "Server",
     "help": "data/logs/server.log: INFO lists every request (who, which screen call, status, time; never a body, "
             "token or password), WARNING and ERROR keep only problems. The file rotates at 5 MB. Takes effect on restart"},
    {"key": "monitor.backend_minutes", "label": "Look at the model services every (minutes)", "type": "int",
     "default": 10, "min": 0, "max": 1440, "group": "Server",
     "help": "0: off. The local model server and Claude (only looked for, never called, so no cost) are checked; "
             "when one goes away or returns an event is recorded and projects that chose \"Model service "
             "unavailable\" in their alerts are told. Takes effect at once"},
    {"key": "server.requests_per_minute", "label": "Requests per person per minute", "type": "int",
     "default": 60, "min": 0, "max": 100000, "group": "Server",
     "help": "The most calls one person (or, before sign-in, one address) may make to the portal in a minute; one "
             "more is answered 'Too many requests' with the seconds to wait. Opening the portal's pages and the "
             "live stream are not counted, and the screens' own refresh while a job runs has a budget four times "
             "this. 0: no limit. Takes effect at once"},
    {"key": "approvals.hold_hours", "label": "Secret values wait for an approval (hours)", "type": "int",
     "default": 24, "min": 1, "max": 720, "group": "Server",
     "help": "A scenario run waiting for approval keeps its secret values in memory only (never in a file); they "
             "are dropped when the approval is refused and, if nobody decides, after this long. An approval "
             "given later says the run did not start because they are gone, and it is asked again with them"},
    {"key": "server.max_running_jobs", "label": "Jobs running at once (whole server)", "type": "int",
     "default": 1, "min": 1, "max": 16, "group": "Server",
     "help": "Crawls, builds, runs, scans and checks of every project share this many places; the others wait "
             "and the oldest starts first. Keep 1 while they share one local model. Recording windows are not counted"},
    {"key": "jobs.run_here", "label": "This server runs the jobs", "type": "bool", "default": True, "group": "Server",
     "help": "On (the default): this server runs every job itself. Off: it only queues them and workers (python -m "
             "qeip worker, on this or another machine that shares the data folder or database) run them; with it "
             "off and no worker running, jobs wait. Platform setting, never a project's"},
    {"key": "storage.database", "label": "Database kind", "type": "str", "default": "", "group": "Server",
     "help": "Which database a NEW installation uses: postgresql (the default for a new installation) or sqlite. An "
             "installation that already has its SQLite file keeps it whatever this says: it moves only when an "
             "administrator runs the move tool (docs/DEPLOYMENT.md). Takes effect at the next start"},
    {"key": "storage.database_url", "label": "Database address", "type": "str", "default": "", "group": "Server",
     "help": "postgresql://user@host:5432/database (optional ?schema=name) for the PostgreSQL server; sqlite:///name."
             "sqlite names another SQLite file. Empty: the SQLite file in the data folder, or, for a new installation, "
             "an error that says what to set. Keep the password out of this setting: put it in the QE_DATABASE_URL "
             "environment variable (which overrides this) or in data/database.secrets.json. Takes effect at the next start"},
    {"key": "storage.postgres_bin", "label": "PostgreSQL tools folder", "type": "str", "default": "", "group": "Server",
     "help": "The folder with pg_dump and pg_restore (the bin folder of a PostgreSQL install), used for backups and "
             "restores of a PostgreSQL database. Empty: found on the PATH. Takes effect at the next start"},
    {"key": "storage.files_url", "label": "File storage address", "type": "str", "default": "", "group": "Server",
     "help": "Empty (the default): a folder in the data folder. A folder path, or an address whose scheme has a "
             "registered blob adapter (qeip/file_storage.py). QE_FILES_URL overrides this. Takes effect at the next start"},
    {"key": "jobs.max_minutes", "label": "Longest a job may run (minutes)", "type": "int", "default": 360,
     "min": 0, "max": 100000, "group": "Server",
     "help": "A job running longer is stopped and marked failed with a note, so one hung job does not hold its "
             "place for good. 0: no limit. Recording windows are not counted"},
    {"key": "jobs.max_quiet_minutes", "label": "Longest a job's log may stay unchanged (minutes)", "type": "int",
     "default": 0, "min": 0, "max": 100000, "group": "Server",
     "help": "A job whose log has not grown for this long is stopped like one that ran too long (0: no limit)"},
    {"key": "jobs.max_minutes_by_kind", "label": "Longest a job may run, by kind", "type": "str", "default": "",
     "group": "Server",
     "help": "Kind=minutes, comma separated (for example crawl=720, check=10); a kind listed here uses its own "
             "limit instead of the one above"},
    {"key": "server.scenario_jobs_at_once", "label": "Scenario runs at once", "type": "int",
     "default": 1, "min": 1, "max": 8, "group": "Server",
     "help": "Scenario runs across frameworks the portal runs at the same time. Above 1, a scenario marked "
             "independent (no shared desktop, window or data) runs beside others, never beside a run of the same "
             "scenario or one holding the same data rows; the others still run one at a time. Together they take one "
             "place of \"Jobs running at once\""},
    {"key": "ui.poll_seconds", "label": "Refresh while a job runs (s)", "type": "int",
     "default": 2, "min": 1, "max": 60, "group": "Server"},
    {"key": "portal.trusted_proxies", "label": "Trusted proxies", "type": "str", "default": "", "group": "Server",
     "help": "Comma-separated addresses or networks (10.0.0.5, 10.1.0.0/16) of the reverse proxies in front of the "
             "portal. The address a trusted proxy forwards tells whether a person sits at the VALIQE server's own "
             "machine: the recorder, the scan browser, signing in by hand, the SAP spy and a visible browser open "
             "a window on the server's screen and work only there (at_server.py). A proxy on the server's own "
             "machine must send X-Forwarded-For (or Forwarded) and be named here: one that sends neither makes "
             "every person look as if they sat at the server"},
    {"key": "crawl.history_versions", "label": "Page history versions", "type": "int", "default": 5,
     "min": 1, "max": 50, "group": "Discovery",
     "help": "Earlier results kept per page when a scan is saved or a page re-crawled (failure analysis only)"},
    {"key": "recorder.max_minutes", "label": "Longest recording (minutes)", "type": "int", "default": 240,
     "min": 5, "max": 720, "group": "Discovery", "help": "A recording window still open after this is stopped and saved"},
    {"key": "scan.browser_port", "label": "Scan browser port", "type": "int", "default": 9222, "min": 1024,
     "max": 65535, "group": "Discovery",
     "help": "The debugging port (127.0.0.1 only) of the Chrome window that Scan one page › A page open in Chrome starts and reads"},
    {"key": "health.default_pages", "label": "Pages per health check", "type": "int", "default": 50, "min": 1, "max": 20000,
     "group": "Crawl health", "help": "Pages a health check opens unless the form says otherwise: one page of each page type first, then the others"},
    {"key": "health.slow_load_s", "label": "Slow page (s)", "type": "float", "default": 5, "min": 0.5, "max": 300,
     "group": "Crawl health", "help": "A page whose load event comes later than this is listed as slow"},
    {"key": "health.page_timeout_s", "label": "Page timeout (s)", "type": "int", "default": 45, "min": 5, "max": 600, "group": "Crawl health"},
    {"key": "health.settle_s", "label": "Wait after load (s)", "type": "float", "default": 2, "min": 0, "max": 60,
     "group": "Crawl health", "help": "Console errors and requests that come after the load event are still counted for this long"},
    {"key": "health.pages_per_minute", "label": "Pages per minute", "type": "int", "default": 20, "min": 1, "max": 600,
     "group": "Crawl health", "help": "Upper bound; a crawl config's pacing.max_page_loads_per_minute, when lower, wins"},
    {"key": "health.keep_checks", "label": "Health checks kept per application", "type": "int", "default": 10, "min": 1, "max": 200,
     "group": "Crawl health"},
    {"key": "health.workers", "label": "Browsers in parallel", "type": "int", "default": 3, "min": 1, "max": 8,
     "group": "Crawl health", "help": "Pages a health check opens at once (each in its own browser); Pages per minute still bounds them all"},
    {"key": "health.setup_session", "label": "Open pages as the crawl does", "type": "bool", "default": True,
     "group": "Crawl health", "help": "First the start page the crawler's way (popups closed, the crawl config's pre_actions: a ship-to "
                                      "country), then every page from that browser session"},
    {"key": "frameworks.workspace", "label": "Workspace folder", "type": "str", "default": ".", "group": "Frameworks",
     "help": "The folder the platform looks in for Robot Framework projects (from the repository root, or absolute); it may hold several"},
    {"key": "frameworks.scan_depth", "label": "Folder levels searched", "type": "int", "default": 2, "min": 0, "max": 5,
     "group": "Frameworks", "help": "How deep below the workspace a framework may sit"},
    {"key": "frameworks.python_steps", "label": "Steps of Python Playwright runs", "type": "enum",
     "choices": ["auto", "on", "off"], "default": "auto", "group": "Frameworks",
     "help": "pytest's results carry no steps: on adds VALIQE's own step recorder to a Python Playwright run (loaded for "
             "the run only; nothing is installed or written into the project) so the run shows its steps. auto (the "
             "default): on when VALIQE serves this machine only (the dev system), off on a server opened to the network"},
    {"key": "frameworks.active", "label": "Active framework", "type": "str", "default": "", "group": "Frameworks",
     "help": "The framework the keyword catalog and the scenario builder work on (Administration › Frameworks)"},
    {"key": "triage.use_model", "label": "Ask the local model", "type": "bool", "default": True,
     "group": "Failure triage", "help": "Failures no rule explains are explained by the local model (Ollama); off: rules only"},
    {"key": "triage.model_scope", "label": "Failures the model explains", "type": "enum",
     "choices": ["unclassified", "all"], "default": "unclassified", "group": "Failure triage",
     "help": "unclassified: only failures no rule classifies; all: every failure gets a cause and next step (the rule's category is kept)"},
    {"key": "triage.model", "label": "Model", "type": "str", "default": "qwen2.5-coder:3b", "choices_from": "models",
     "group": "Failure triage"},
    {"key": "triage.ollama_url", "label": "Ollama generate URL", "type": "str",
     "default": "http://127.0.0.1:11434/api/generate", "group": "Failure triage"},
    {"key": "triage.model_timeout_s", "label": "Model answer timeout (s)", "type": "int", "default": 300,
     "min": 10, "max": 3600, "group": "Failure triage"},
    {"key": "triage.max_model_groups", "label": "Failures explained per request", "type": "int", "default": 5,
     "min": 1, "max": 100, "group": "Failure triage",
     "help": "At most this many failure groups go to the model at once (a CPU model takes seconds to minutes each); "
             "answers are kept, so the next request continues"},
    {"key": "triage.results_depth", "label": "Result folders searched", "type": "int", "default": 2, "min": 0, "max": 4,
     "group": "Failure triage",
     "help": "How deep below a framework's folder (and its Results folder) output.xml files are offered for triage"},
    {"key": "flaky.window", "label": "Runs looked at per test", "type": "int", "default": 10, "min": 2, "max": 100,
     "group": "Flakiness & quarantine", "help": "A test's latest live runs since its last successful build"},
    {"key": "flaky.min_runs", "label": "Runs before a test is judged", "type": "int", "default": 5, "min": 2, "max": 50,
     "group": "Flakiness & quarantine",
     "help": "Fewer live runs than this: the test is not judged and no quarantine is suggested"},
    {"key": "flaky.quarantine_score", "label": "Suggest quarantine from flakiness (%)", "type": "float", "default": 30, "min": 0, "max": 100,
     "group": "Flakiness & quarantine", "help": "Result changes between consecutive runs / (runs - 1)"},
    {"key": "flaky.release_after", "label": "Suggest release after passing runs", "type": "int", "default": 3, "min": 1, "max": 50,
     "group": "Flakiness & quarantine", "help": "A quarantined test whose last live runs (after it was quarantined) all passed"},
    {"key": "release.report_days", "label": "Days of execution in a report", "type": "int", "default": 14, "min": 1, "max": 365,
     "group": "Reports"},
    # GAP-18: links out to the project's defect tracker and test-management tool. Only an address is kept: the portal
    # opens the tool in the person's browser with the text filled in, calls no API of it and stores no secret.
    {"key": "links.defect_create", "label": "Raise a defect: address", "type": "str", "default": "",
     "pattern": r"([hH][tT][tT][pP][sS]?://\S*)?", "pattern_help": "start with http:// or https://", "group": "Links to other tools",
     "help": "Where Raise a defect on a failed run opens, e.g. https://tracker.example.com/new?summary={title}&description={description}. "
             "{title}, {description}, {run}, {test} and {app} are filled in"},
    {"key": "links.defect_view", "label": "Open a defect: address", "type": "str", "default": "",
     "pattern": r"([hH][tT][tT][pP][sS]?://\S*)?", "pattern_help": "start with http:// or https://", "group": "Links to other tools",
     "help": "Where a defect key typed on a failed run opens, e.g. https://tracker.example.com/browse/{key}"},
    {"key": "links.test_view", "label": "Test in the test-management tool: address", "type": "str", "default": "",
     "pattern": r"([hH][tT][tT][pP][sS]?://\S*)?", "pattern_help": "start with http:// or https://", "group": "Links to other tools",
     "help": "Where a test case's link opens, e.g. https://testmgmt.example.com/tests/{key} ({key}: the test case's name)"},
    {"key": "auth.session_hours", "label": "Signed in for (hours)", "type": "float", "default": 12, "min": 0.25, "max": 720,
     "group": "Sign-in", "help": "Sign-in is on once the first administrator exists (Administration › Users)"},
    {"key": "auth.idle_minutes", "label": "Sign out after idle (minutes)", "type": "int", "default": 120, "min": 0, "max": 10080,
     "group": "Sign-in", "help": "A session with no action of the person for this long ends; 0: never"},
    {"key": "results.link_hours", "label": "A run's result pages open for (hours)", "type": "float", "default": 8,
     "min": 0.25, "max": 168, "group": "Sign-in",
     "help": "Opening a run's report from the portal gives it a link of its own, so its pages open each other; the "
             "link ends after this long, or when the person signs out or may no longer see the results"},
    {"key": "auth.min_password", "label": "Password at least (characters)", "type": "int", "default": 8, "min": 8, "max": 128,
     "group": "Sign-in"},
    {"key": "auth.password_mix", "label": "Passwords need letters and digits", "type": "bool", "default": False,
     "group": "Sign-in", "help": "Applies to new passwords: those people choose, and those administrators give"},
    {"key": "auth.groups", "label": "Groups give rights", "type": "bool", "default": False,
     "group": "Sign-in", "help": "A group (Administration › Users › Groups) has members and a role per project; a "
                                 "person may do what their own role and their groups' roles allow. Off: groups are "
                                 "kept but give nothing"},
    {"key": "auth.password_reset", "label": "People may reset their own password", "type": "bool", "default": False,
     "group": "Sign-in", "help": "The sign-in screen offers “Forgot your password?”: a one-time link goes to the "
                                 "person's email through the mail server (Administration › Notifications); it "
                                 "starts with the address set there under Links in the messages, needed for it"},
    {"key": "auth.reset_minutes", "label": "Reset link works for (minutes)", "type": "int", "default": 30,
     "min": 5, "max": 1440, "group": "Sign-in"},
    {"key": "auth.oidc", "label": "Company sign-in (OpenID Connect)", "type": "bool", "default": False,
     "group": "Sign-in", "help": "The sign-in screen offers the company's sign-in (Administration › Users › Company "
                                 "sign-in: issuer, client id and secret). People are matched by the company account "
                                 "they used before, else by an email the company verified (a platform administrator "
                                 "only once another allows it); a first sign-in adds them with no project rights "
                                 "unless a group maps their directory group"},
    {"key": "auth.password_login", "label": "Allow name and password sign-in", "type": "bool", "default": True,
     "group": "Sign-in", "help": "On (the default): people can sign in with a name and password beside the company "
                                 "sign-in. Off: only the company sign-in works, and only while it is on (so it can "
                                 "never lock everyone out). To get back in, set QE_ALLOW_PASSWORD_LOGIN=1 in the "
                                 "server's environment and restart"},
    {"key": "auth.oidc_trust_mfa", "label": "Trust the company sign-in's own second step", "type": "bool",
     "default": False, "group": "Sign-in",
     "help": "Off: people with two-step sign-in give their VALIQE code after the company sign-in too. On: the "
             "company sign-in is enough, and people who sign in only through the company need no VALIQE code"},
    {"key": "auth.scim", "label": "Directory sync (SCIM 2.0)", "type": "bool", "default": False,
     "group": "Sign-in", "help": "The company directory adds, changes, disables and removes users and groups at "
                                 "/api/scim/v2 with the token made in Administration › Users › Company sign-in"},
    {"key": "auth.mfa", "label": "Two-step sign-in (authenticator app)", "type": "bool", "default": False,
     "group": "Sign-in", "help": "People may set up an authenticator app (their menu › Two-step sign-in); then a "
                                 "sign-in asks for its code after the password. Off: no code is asked"},
    {"key": "auth.mfa_required", "label": "Two-step sign-in required for", "type": "enum",
     "choices": ["nobody", "everyone", "roles"], "default": "nobody", "group": "Sign-in",
     "help": "everyone, or the people holding one of the roles below; they set up the app before anything else opens"},
    {"key": "auth.mfa_roles", "label": "Roles that need two-step sign-in", "type": "list", "default": [],
     "group": "Sign-in", "help": "Role ids (Administration › Roles), in any project, own or through a group; "
                                 "platform_admin: the platform administrators"},
    {"key": "alerts.days", "label": "Alerts of the last (days)", "type": "int", "default": 7, "min": 1, "max": 365,
     "group": "Command Center", "help": "Application Alerts list warnings and errors of this many days"},
    {"key": "catalog.resource_dirs", "label": "Keyword folders", "type": "list", "default": ["Resources", "Apps"],
     "group": "Keyword catalog", "help": "Folders (from the repository root) whose .resource files hold the framework's keywords"},
    {"key": "catalog.test_dirs", "label": "Test folders", "type": "list", "default": ["Tests", "Apps"],
     "group": "Keyword catalog", "help": "Folders whose .robot suites are read for their keywords and the calls they make"},
    {"key": "scenario.project", "label": "Scenario project folder", "type": "str", "default": "", "group": "Automation Scenario Builder",
     "help": "The folder of the scenarios across frameworks: frameworks.json (the frameworks and their keyword-step setup), fields.json, Scenarios, Test Data and Results. Empty: the first such folder in the frameworks workspace"},
    {"key": "scenario.framework_places", "label": "Folders people may keep frameworks in", "type": "list", "default": [],
     "group": "Automation Scenario Builder",
     "help": "One folder per line: on My frameworks, each person may point only to a folder inside one of these (a shared server: the shared folders and network paths it may read). Empty: any folder"},
    {"key": "scenario.manual_wait_minutes", "label": "Longest wait for steps done by hand (minutes)", "type": "int",
     "default": 120, "min": 1, "max": 10080, "group": "Automation Scenario Builder",
     "help": "A run that reaches the steps a persona does by hand waits this long for the person to press Continue; "
             "then it stops (reported as stopped, not as a failure)"},
    {"key": "selfheal.enabled", "label": "Heal runs with selfheal", "type": "bool", "default": True,
     "group": "Self-healing", "help": "The starting state of the Self-healing tick on the Run tests form and on a "
                                      "Scenario Builder run (each person can still tick or untick it for one run), "
                                      "and what a schedule does. A ticked run heals a step whose locator no "
                                      "longer matches with the standalone selfheal, and proposes the change on the "
                                      "run's page (Accept / Reject / Undo). Self-healing is required on the "
                                      "server: where it is not installed, the portal does not start and a run that "
                                      "asks for it is refused with the message saying how to install it. What selfheal learns "
                                      "(each passing step's element, people's answers to changed flows, the heal "
                                      "history) is kept in VALIQE's data folder, one area per project and framework, "
                                      "never in the framework's own folder; renaming a framework starts its "
                                      "self-healing memory afresh. The runs a build queues never do: a build "
                                      "is fixed by building again"},
    {"key": "selfheal.write_files", "label": "Let Accept change the tester's files", "type": "bool", "default": False,
     "group": "Self-healing", "help": "Off (the default): Accept on a heal writes a patch next to the run's report "
                                      "for the tester to apply, and no script or data file of the framework is "
                                      "changed. On: Accept edits the framework's own script or data file (with a "
                                      "backup and Undo), for the projects whose owner has agreed to it"},
    {"key": "run.python", "label": "Python for Python test runs", "type": "str", "default": "",
     "group": "Run", "help": "The Python a Python test runs with (its own packages). Empty: a .venv or venv inside the "
                             "framework project's folder if there is one, else VALIQE's own Python. The run's log says "
                             "which one was used"},
    {"key": "selfheal.folder", "label": "selfheal folder", "type": "str",
     "default": os.environ.get("SELFHEAL_REPO") or "../selfheal",
     "group": "Self-healing", "help": "The selfheal repository (the folder holding its selfheal package), from the "
                                      "repository root or absolute"},
    {"key": "selfheal.config", "label": "selfheal settings file", "type": "str", "default": "",
     "group": "Self-healing", "help": "A selfheal.json (its heal layers, waits, Claude MCP ...); empty: selfheal's "
                                      "own defaults"},
    {"key": "usage.prices", "label": "Model prices (US dollars per million tokens)", "type": "str",
     "default": "claude=3/15; sonnet=3/15; opus=15/75; haiku=1/5", "group": "Usage",
     "help": "name=in/out, separated by semicolons: a model whose name contains the name costs this much per "
             "million tokens in and out (the longest name wins). Estimates: set your plan's prices. The local model is free "
             "unless listed; Claude without a price is counted but not costed"},
    {"key": "usage.default_calls", "label": "Monthly model calls per project", "type": "int", "default": 0,
     "min": 0, "max": 100000000, "group": "Usage",
     "help": "0: no limit. Counts Claude's calls only; the local model is free. A project's own limit (Administration > Usage) replaces it"},
    {"key": "usage.default_tokens", "label": "Monthly model tokens per project", "type": "int", "default": 0,
     "min": 0, "max": 100000000000, "group": "Usage", "help": "0: no limit. Claude's tokens only (in plus out); the local model is free"},
    {"key": "usage.warn_percent", "label": "Warn at (percent of a limit)", "type": "int", "default": 80,
     "min": 1, "max": 100, "group": "Usage",
     "help": "A warning shows (and an event is written) when a project has used this share of its limit; at the "
             "limit, builds are refused until the month ends or a platform administrator lifts it"},
    {"key": "usage.project_admins_lift", "label": "Project administrators may lift their project's limit", "type": "bool",
     "default": False, "group": "Usage",
     "help": "Off: only platform administrators lift a project's monthly model limit. On: a project administrator "
             "lifts their own project's limit (until the month ends); every lift is audited"},
    {"key": "audit.copy_file", "label": "External copy of the audit trail (file)", "type": "str", "default": "",
     "group": "Retention",
     "help": "Empty: off. A file path: each audit row is also appended to it as one JSON line, as it is written "
             "(a relative path is the data folder's; point it at a write-once or shipped location, not a folder, the "
             "database or a place in the code folder). A failed write never stops the action; an event "
             "reports it. Reads are not recorded"},
    {"key": "retention.log_days", "label": "Keep job logs (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "Older job logs are deleted (at start-up and once a day); ledger rows are kept"},
    {"key": "retention.scan_days", "label": "Keep decided page scans (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "Saved, discarded and failed scans in the inbox; a scan waiting for a decision is kept"},
    {"key": "retention.session_days", "label": "Keep recording sessions (days)", "type": "int",
     "default": 14, "min": 1, "max": 3650, "group": "Retention",
     "help": "The recorder's working folders; the recordings and their page scans stay"},
    {"key": "retention.profile_days", "label": "Keep unused recorder sign-ins (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "The recorder's browser profile of an application (its sign-in and cookies) is deleted when unused "
             "this long; never while a recording uses it. The next recording signs in again"},
    {"key": "retention.crawl_history_days", "label": "Keep earlier versions of crawled pages (days)", "type": "int",
     "default": 90, "min": 1, "max": 3650, "group": "Retention",
     "help": "A page's earlier crawl results (screenshots, page text, form values); its current results are kept, "
             "and so is its newest finished version when the current one did not finish"},
    {"key": "retention.crawl_download_days", "label": "Keep files a crawl downloaded (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "Files a crawl kept (statements, exports of signed-in pages)"},
    {"key": "retention.crawl_session_hours", "label": "Keep saved sign-in sessions (hours)", "type": "int",
     "default": 24, "min": 1, "max": 8760, "group": "Retention",
     "help": "A crawl's saved sign-in (live cookies of a test identity) not saved again this long is deleted; "
             "never while a crawl is queued or running. The next crawl signs in again"},
    {"key": "retention.export_days", "label": "Keep exports (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention"},
    {"key": "retention.backup_days", "label": "Keep config backups (days)", "type": "int",
     "default": 90, "min": 1, "max": 3650, "group": "Retention",
     "help": "The newest backup of each file is always kept"},
    {"key": "jobs.secret_names", "label": "Secret names jobs may read", "type": "str", "default": "",
     "group": "Jobs",
     "help": "Comma-separated environment variable names that look like secrets (keys, tokens, passwords) a "
             "crawl, build or run of this project may read. Others are withheld; the names a crawl config uses as "
             "${env:NAME} are always allowed for that application's jobs"},
    {"key": "retention.run_days", "label": "Keep suite run results (days)", "type": "int",
     "default": 90, "min": 1, "max": 3650, "group": "Retention",
     "help": "Robot / Playwright result folders of suite runs and the result each run keeps (reports, screenshots); the newest 20 are kept "
             "whatever their age; the run's numbers stay in the database"},
    {"key": "retention.job_result_file_mb", "label": "Largest file kept in a run's own result (MB)", "type": "int",
     "default": 20, "min": 0, "max": 100000, "group": "Retention",
     "help": "Each run keeps its own copy of a test's result; a file over this size (a video, a trace) is left out "
             "and named in the copy's left_out.json. 0: no limit"},
    {"key": "retention.job_result_total_mb", "label": "Largest run result copy (MB)", "type": "int",
     "default": 200, "min": 0, "max": 1000000, "group": "Retention",
     "help": "Files that would take one test's copy beyond this size are left out and named in left_out.json. 0: no limit"},
    {"key": "retention.scenario_result_days", "label": "Keep Scenario Builder run results (days)", "type": "int",
     "default": 0, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else run folders in each scenario folder's Results older than this are removed; the "
             "newest 20 are kept whatever their age, and so are deleted scenarios and runs in progress"},
    {"key": "retention.deleted_days", "label": "Keep deleted items (days)", "type": "int",
     "default": 90, "min": 1, "max": 3650, "group": "Retention",
     "help": "Deleted test cases and set-aside outputs that can still be restored"},
    {"key": "retention.db_backups", "label": "Database backups kept", "type": "int",
     "default": 7, "min": 1, "max": 365, "group": "Retention",
     "help": "A copy of the platform's database is made once a day (data/backups/db); this many are kept"},
    {"key": "retention.upgrade_copies", "label": "Copies kept from before an upgrade", "type": "int",
     "default": 3, "min": 1, "max": 50, "group": "Retention",
     "help": "Each database upgrade first copies the old database and the settings files next to the database "
             "(qeip.v<old>-<time>.bak); this many of the newest are kept, the way back if the new version does not work"},
    {"key": "retention.output_days", "label": "Keep the agent's output (days)", "type": "int",
     "default": 0, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else the folders and files in agent/output (crawl sessions, builds, screenshots) "
             "older than this are removed, except its data folder (test data values) and its .jsonl files; nothing "
             "is removed while a job is running. A build or crawl makes them again"},
    {"key": "retention.jsonl_mb", "label": "Largest append-only log in the agent's output (MB)", "type": "int",
     "default": 20, "min": 0, "max": 10000, "group": "Retention",
     "help": "0: no limit. A .jsonl file in agent/output (model usage, supervisor findings) over this size is cut "
             "to its newest half; not while a job is running"},
    {"key": "retention.ledger_days", "label": "Keep events and model-call records (days)", "type": "int",
     "default": 0, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else older rows of the events feed and the model-call table are removed and the "
             "database file is compacted. Test results, runs and the audit trail are not touched here"},
    {"key": "retention.crawl_backup_days", "label": "Keep earlier crawl backups (days)", "type": "int",
     "default": 90, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else a dated crawl-backup folder whose newest file is older than this is removed; "
             "not while a job is running"},
    {"key": "retention.crawl_health_days", "label": "Keep crawl-health records (days)", "type": "int",
     "default": 180, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else crawl-health files not written for this long are removed"},
    {"key": "retention.generated_days", "label": "Keep the agent's generated folders (days)", "type": "int",
     "default": 0, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else a generated folder with nothing newer than this is removed; a build makes it "
             "again; not while a job is running"},
    {"key": "retention.step_days", "label": "Keep step results in the database (days)", "type": "int",
     "default": 0, "min": 0, "max": 3650, "group": "Retention",
     "help": "0: kept for ever. Else step rows older than this are removed and the database file is compacted; "
             "the run summaries stay"},
    {"key": "jobs.max_log_mb", "label": "Largest job log (MB)", "type": "int", "default": 500, "min": 0,
     "max": 100000, "group": "Jobs",
     "help": "0: no limit. A job's log stops growing at this size (the job goes on; a note says so), so one runaway "
             "job cannot fill the disk"},
    {"key": "backup.enabled", "label": "Full backup every day", "type": "bool", "default": False,
     "group": "Backups",
     "help": "Off until an administrator turns it on. Once a day, after the time below, a full platform backup "
             "(without secrets files) is made in data/backups/platform and the oldest scheduled ones are removed"},
    {"key": "backup.time", "label": "Full backup time (HH:MM)", "type": "str", "clock": True,
     "default": "02:00", "group": "Backups", "help": "A backup missed because the server was stopped is made at the "
                                                      "next check after this time"},
    {"key": "backup.keep", "label": "Scheduled full backups kept", "type": "int", "default": 7, "min": 1,
     "max": 365, "group": "Backups", "help": "Backups made by hand are never removed by the schedule"},
    {"key": "backup.manual_days", "label": "Keep manual and safety backups (days)", "type": "int", "default": 90,
     "min": 1, "max": 3650, "group": "Backups",
     "help": "Backups made by hand and the safety backups made before a restore are removed after this many days; "
             "the newest backup is always kept"},
    {"key": "platform.refuse_remote_data", "label": "Refuse to start with the data on a network share or cloud-synced folder",
     "type": "bool", "default": False, "group": "Backups",
     "help": "Off: VALIQE starts and warns (an event, and the health check). On: it does not start. Takes effect at the next start"},
    {"key": "backup.min_free_mb", "label": "Free disk space needed to make a backup (MB)", "type": "int",
     "default": 500, "min": 0, "max": 1000000, "group": "Backups",
     "help": "A backup is refused when it would leave less free space than this on its disk (0: no check)"},
    {"key": "backup.include_crawl_backups", "label": "Include earlier crawl backups in a platform backup", "type": "bool",
     "default": False, "group": "Backups",
     "help": "Earlier crawls kept when a new crawl starts can be made again by a crawl, so they are left out by default"},
    {"key": "jobs.min_free_mb", "label": "Free disk space needed to start a job (MB)", "type": "int",
     "default": 200, "min": 0, "max": 1000000, "group": "Backups",
     "help": "A job is not started (it ends as failed with a note) when the data folder's disk has less free space "
             "than this (0: no check)"},
    {"key": "backup.second_target", "label": "Second backup folder (a share path)", "type": "str", "default": "",
     "group": "Backups",
     "help": "Empty: none. Else every scheduled backup is also copied here, so a lost disk does not lose "
             "the backups; the same number is kept there"},
    {"key": "retention.failed_sign_in_days", "label": "Keep failed sign-in records (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "Failed sign-ins and password reset asks for no account, in the audit (they name a known account "
             "only, never what was typed nor the caller's address)"},
    {"key": "retention.request_minutes_days", "label": "Keep request counts per minute (days)", "type": "int",
     "default": 30, "min": 1, "max": 3650, "group": "Retention",
     "help": "How many requests each person made in each minute (counts only, never a path or content), kept to set "
             "the request limit from real use; shown under Platform settings"},
    {"key": "learning.measure_days", "label": "Measure learning every (days)", "type": "int", "default": 0,
     "min": 0, "max": 365, "group": "Learning",
     "help": "0: off (the default). Every this many days the project's last built tests are built again, with "
             "the verified fixes not shown and then shown, and the difference is kept for Build > Build trend. It "
             "uses the local model (and Claude only where the model settings send a stage to it) and never touches "
             "the application. It needs no person: it does not start when the project's model limit is reached or "
             "a build is running, and the Build trend says so. Takes effect at once"},
    {"key": "learning.measure_tests", "label": "Tests in a scheduled learning measure", "type": "int", "default": 10,
     "min": 1, "max": 200, "group": "Learning",
     "help": "A scheduled measure uses the last this many built tests of the project"},
    {"key": "learning.baseline_cases", "label": "Test cases needed to call a learning measure a baseline",
     "type": "int", "default": 10, "min": 1, "max": 1000, "group": "Learning",
     "help": "A measure over fewer test cases is shown with \"too few test cases to call this a baseline\""},
    {"key": "retention.audit_days", "label": "Keep audit records (days)", "type": "int",
     "default": 0, "min": 0, "max": 36500, "group": "Retention",
     "help": "0: kept for ever. Export the audit first if your policy needs the old records"},
]

# Settings a project may set for itself (Administration › Projects › Settings); the rest are the platform's.
# The self-healing switches are per project (NEW-03); where selfheal lives (folder, config) stays the platform's.
PROJECT_SETTINGS = ("defaults.", "frameworks.active", "health.", "triage.", "flaky.", "release.", "alerts.",
                    "catalog.", "scenario.", "jobs.", "links.", "selfheal.enabled", "selfheal.write_files",
                    "run.python", "learning.")


PLATFORM_ONLY = ("jobs.run_here",)       # under a project prefix, yet the platform's alone (DEP-02)


# Settings of a concept that was removed (the release verdict, 28 Nov). A stored value stays where it is, unused;
# a save that still carries one (the Settings screens send back the whole set) neither fails nor stores a new one.
RETIRED_SETTINGS = ("release.min_built_pct", "release.min_pass_rate", "release.max_run_age_hours", "release.max_flaky",
                    "release.min_coverage")


def without_retired(given):
    """{key: value} without the retired settings."""
    return {k: v for k, v in given.items() if k not in RETIRED_SETTINGS}


def only_retired(stored):
    """The retired settings a stored {key: value} still holds (kept as they are when the rest is saved)."""
    return {k: v for k, v in (stored or {}).items() if k in RETIRED_SETTINGS}


def is_project_setting(key):
    if key in PLATFORM_ONLY:
        return False
    return any(key == p or (p.endswith(".") and key.startswith(p)) for p in PROJECT_SETTINGS)


def project_fields():
    return [f for f in SETTINGS_FIELDS if is_project_setting(f["key"]) and not f.get("readonly")]


SCHEDULE_FIELDS = [
    {"key": "name", "label": "Name", "type": "str", "required": True},
    {"key": "kind", "label": "Job", "type": "enum", "choices": ["crawl", "build", "run", "report", "scenarios"]},
    {"key": "project", "label": "Project", "type": "str"},
    {"key": "app", "label": "Application", "type": "str"},
    {"key": "env", "label": "Environment", "type": "str", "choices_from": "environments", "env_of": "app"},
    {"key": "time", "label": "Time (HH:MM)", "type": "str",
     "pattern": r"([01]\d|2[0-3]):[0-5]\d", "pattern_help": "use HH:MM, 24-hour"},
    {"key": "days", "label": "Days", "type": "list"},
    # GAP-19: every N minutes / hours instead of a time of day; what a run missed while VALIQE was down does on
    # start-up; started by the project's deploy webhook too (scheduler.DeployHooks)
    {"key": "every", "label": "Every", "type": "int", "min": 1, "max": 1440},
    {"key": "unit", "label": "Unit", "type": "enum", "choices": ["minutes", "hours"]},
    {"key": "missed", "label": "Missed run", "type": "enum", "choices": ["run_once", "skip"]},
    {"key": "on_deploy", "label": "After deploy", "type": "bool"},
    {"key": "enabled", "label": "Enabled", "type": "bool"},
    # GAP-27: a "scenarios" schedule runs these scenarios across frameworks; the independent ones side by side
    {"key": "scenarios", "label": "Scenarios", "type": "list"},
    {"key": "parallel", "label": "Side by side", "type": "int", "min": 1, "max": 4},
]
MIN_EVERY_MINUTES = 5


def schedule_key(item):
    """Where a schedule's last run is kept: its project and name (two projects may each have a "nightly")."""
    return f"{item.get('project') or ''}::{item.get('name')}"


def audit_copy_target(value, paths):
    """GAP-108: the file of the external audit copy that the setting audit.copy_file names (a relative path is
    the data folder's), or None when off. ValueError (the reason) for a folder, the database or another private
    file (private_files.is_private), or a place inside the code tree (the repository, outside the data folder)."""
    text = str(value or "").strip()
    if not text:
        return None
    from qeip import private_files
    path = Path(text).expanduser()
    path = (path if path.is_absolute() else Path(paths.data) / path).resolve()
    if path.is_dir():
        raise ValueError("this is a folder: name a file")
    if path == Path(paths.db).resolve() or private_files.is_private(path):
        raise ValueError("this is the database or another private file of VALIQE: name a file of its own")
    inside = lambda folder: path == folder or folder in path.parents
    if inside(Path(paths.repo).resolve()) and not inside(Path(paths.data).resolve()):
        raise ValueError("this is inside the code folder: name a place outside it (or in the data folder)")
    return path


ALL = object()                                  # save_schedules: replace every project's rows
STARTUP_KEYS = ("storage.database_url", "storage.database", "storage.postgres_bin")       # read before the database opens: data/startup.json (or the environment)
STARTUP_FILE = "startup.json"


def startup_path(paths):
    return Path(paths.data) / STARTUP_FILE


def startup_values(paths):
    """{"storage": {"database_url": ...}}: the start-up file's content; before the upgrade of an older installation
    (ARC-50) the key is still in data/settings.json, read from there."""
    try:
        found = read_json(startup_path(paths), None)
    except ValueError:
        found = None
    if isinstance(found, dict):
        return found
    try:
        old = read_json(Path(paths.data) / Settings.FILE, None)
    except ValueError:
        old = None
    if isinstance(old, dict):
        return {k: v for k, v in old.items() if k == "storage"}
    return {}


class Settings:
    """The platform's settings. They live in the data folder (data/settings.json), not in the repository: a
    deployment's own values and the schedules' last runs never change files under version control. On the first
    start the repository's config/settings.json, if any, is copied there as the starting values. When each
    schedule last ran is kept apart (data/schedules_fired.json)."""
    FILE = "settings.json"           # before ARC-50 the settings lived here; now they are the "settings" document
    DOC = "settings"
    FIRED_FILE = "schedules_fired.json"
    CHECKED_FILE = "scheduler_checked.json"

    def __init__(self, paths, store=None):
        """store: the platform's database. Without one (a tool, a test) each read or write opens the configured
        database for that moment only; an older database that was not upgraded yet is read from settings.json,
        read-only (ARC-50)."""
        self.paths = paths
        self.store = store
        self.file = Path(paths.data) / self.FILE
        self.fired_file = Path(paths.data) / self.FIRED_FILE
        self.checked_file = Path(paths.data) / self.CHECKED_FILE
        self._lock = threading.RLock()
        self._cache = None
        self.doc = None
        if store is not None:
            from qeip.store import StateDoc
            self.doc = StateDoc(store, self.DOC)
            self._ensure(store)

    # ---------------- where the document lives ----------------

    def _ensure(self, store):
        """The settings document exists: made from the repository's config/settings.json, if any, on the first start."""
        if store.doc_version(self.DOC):
            return
        from qeip.store import StateConflict, _settings_prepare
        seed = read_json(self.paths.config / self.FILE, None) if (self.paths.config / self.FILE).exists() else None
        seed = _settings_prepare(seed, self.paths.data) if isinstance(seed, dict) else {"schedules": []}
        try:
            store.doc_put(self.DOC, seed, expect=0)
        except StateConflict:                # another process made it at the same instant: its copy stands
            pass

    def _run(self, work):
        """work(store) on the platform's store, or on the configured database opened for this call alone."""
        if self.store is not None:
            return work(self.store)
        from qeip import database
        store = database.open_store(self.paths)
        try:
            self._ensure(store)
            return work(store)
        finally:
            store.close()

    def _data(self):
        """The settings document (do not change it): read again only when its stamp changed, so a worker and the
        portal on one database see each other's change at once."""
        if self.store is None:
            try:
                return self._run(lambda st: st.doc_get(self.DOC, {})[0] or {})
            except RuntimeError:             # an old database not upgraded yet: its file, read-only
                return read_json(self.file, {}) or {}
        with self._lock:
            stamp = self.doc.stamp()
            if not stamp[1]:
                self._ensure(self.store)
                stamp = self.doc.stamp()
            cached = self._cache
            if not cached or cached[0] != stamp:
                cached = self._cache = (stamp, self.doc.read())
            return cached[1]

    def raw(self):
        return copy.deepcopy(self._data())

    def startup(self):
        """The start-up file's values (STARTUP_KEYS): what is needed before the database opens."""
        return startup_values(self.paths)

    overrides_hook = None       # api.py: the request's project's own values (projects.Projects.overrides)

    def get(self, key):
        """The request's project's value of a project setting (PROJECT_SETTINGS), else the platform's, else the default."""
        if self.overrides_hook and is_project_setting(key):
            own = self.overrides_hook()
            if key in own:
                return own[key]
        raw = self.startup() if key in STARTUP_KEYS else self._data()
        value = schema.get_path(raw, key)
        if value is None:
            spec = next((f for f in SETTINGS_FIELDS if f["key"] == key), None)
            return spec["default"] if spec else None
        return copy.deepcopy(value) if isinstance(value, (list, dict)) else value

    def values(self):
        raw, start = self._data(), self.startup()
        return {f["key"]: copy.deepcopy(schema.get_path(start if f["key"] in STARTUP_KEYS else raw, f["key"]))
                for f in SETTINGS_FIELDS}

    def save(self, changes):
        """changes {key: value|None}; returns (before, after) or raises ValueError(errors)."""
        clean, errors = schema.validate_changes(SETTINGS_FIELDS, without_retired(changes))
        if errors:
            raise ValueError(errors)
        if clean.get("audit.copy_file"):
            try:
                audit_copy_target(clean["audit.copy_file"], self.paths)
            except ValueError as e:
                raise ValueError({"audit.copy_file": str(e)})
        before = {}
        early = {k: v for k, v in clean.items() if k in STARTUP_KEYS}
        later = {k: v for k, v in clean.items() if k not in STARTUP_KEYS}

        def changer(given):
            def change(raw):
                before.update({k: schema.get_path(raw, k) for k in given})
                for key, value in given.items():
                    if value is None:
                        schema.del_path(raw, key)
                    else:
                        schema.set_path(raw, key, value)
            return change

        if early:                                       # needed before the database opens: the start-up file
            update_json(startup_path(self.paths), changer(early))
        if later:
            self._change(changer(later))
        return before, clean

    def _change(self, change):
        """change(document) in one database transaction (a writer that raced this one is never overwritten)."""
        with self._lock:
            self._run(lambda store: store.doc_update(self.DOC, change, {}))

    # ---------------- schedules ----------------

    def schedules(self, project=None):
        """One project's schedules, or every project's with ALL_PROJECTS (the scheduler, platform administrators); None
        (no project chosen) is the owner's project, else Default's like every other read (NEW-76). Each with when it last ran (last_fired). A run kept
        under the name alone (before GAP-19) counts for the one schedule of that name."""
        fired = read_json(self.fired_file, {}) or {}
        items = [dict(item) for item in self.raw().get("schedules") or []]
        named = {}
        for item in items:
            named[item.get("name")] = named.get(item.get("name"), 0) + 1
        for item in items:
            key = schedule_key(item)
            if key in fired:
                item["last_fired"] = fired[key]
            elif named[item.get("name")] == 1 and item.get("name") in fired:
                item["last_fired"] = fired[item["name"]]
        from qeip.store import ALL_PROJECTS
        if project == ALL_PROJECTS:
            return items
        from qeip.projects import request_project
        mine = project or request_project()
        return [x for x in items if (x.get("project") or request_project()) == mine]

    def save_project_schedules(self, project, items):
        """One project's schedules (its administrators', GAP-19): the others' stay as they are."""
        if not isinstance(items, list):
            raise ValueError({"schedules": "expected a list"})
        mine = [{**item, "project": project} if isinstance(item, dict) else item for item in items]
        # the other projects' rows are taken inside the transaction that writes, so a save by another project
        # between a read and this write is never lost
        before, after = self.save_schedules(mine, keep_others_of=project)
        own = lambda rows: [x for x in rows if (x.get("project") or None) == project]
        return own(before), own(after)

    def save_schedules(self, items, keep_others_of=ALL):
        """Replace the schedules with items; with keep_others_of=<project or None> only that project's rows are replaced
        and the rows of every other project are kept as they are read inside the writing transaction."""
        if not isinstance(items, list):
            raise ValueError({"schedules": "expected a list"})
        errors, clean = {}, []
        names = set()
        for i, item in enumerate(items):
            if not isinstance(item, dict):
                errors[str(i)] = "expected an object"
                continue
            row = {}
            for spec in SCHEDULE_FIELDS:
                value = item.get(spec["key"])
                if value is None:
                    if spec["key"] in ("name", "kind") or (spec["key"] == "time" and not item.get("every")
                                                           and not item.get("on_deploy")):
                        errors[f"{i}.{spec['key']}"] = "a value is required"
                    continue
                v, err = schema.validate(spec, value)
                if err:
                    errors[f"{i}.{spec['key']}"] = err
                else:
                    row[spec["key"]] = v
            bad_days = [d for d in row.get("days", []) if d not in DAYS]
            if bad_days:
                errors[f"{i}.days"] = f"unknown days {bad_days}; use {', '.join(DAYS)}"
            if row.get("every") and row.get("unit", "minutes") == "minutes" and row["every"] < MIN_EVERY_MINUTES:
                errors[f"{i}.every"] = f"at least every {MIN_EVERY_MINUTES} minutes"
            if row.get("every") and row.get("time"):
                errors[f"{i}.every"] = "either a time of day or every N minutes / hours, not both"
            if row.get("every") and not row.get("unit"):
                row["unit"] = "minutes"
            if schedule_key(row) in names:
                errors[f"{i}.name"] = "names must be unique in a project"
            names.add(schedule_key(row))
            row["params"] = item.get("params") if isinstance(item.get("params"), dict) else {}
            clean.append(row)
        if errors:
            raise ValueError(errors)
        before = []

        def change(raw):
            now = raw.get("schedules") or []
            before.extend(now)
            others = [] if keep_others_of is ALL else [x for x in now if (x.get("project") or None) != keep_others_of]
            raw["schedules"] = others + clean

        self._change(change)
        return before, clean

    def mark_fired(self, item, stamp):
        """The schedule (or its key, schedule_key) last ran at stamp ("YYYY-MM-DD HH:MM")."""
        key = item if isinstance(item, str) else schedule_key(item)
        if stamp is None:                          # undo a mark: the schedule had not run before
            update_json(self.fired_file, lambda fired: fired.pop(key, None) and None)
            return
        update_json(self.fired_file, lambda fired: fired.__setitem__(key, stamp))

    def last_checked(self):
        """When the scheduler last looked at its schedules ("YYYY-MM-DD HH:MM"), None before its first look."""
        return (read_json(self.checked_file, {}) or {}).get("checked")

    def mark_checked(self, stamp):
        if self.last_checked() != stamp:
            write_json(self.checked_file, {"checked": stamp})


def profile_folders(argv):
    """The folders a job's command gives as its recorder profile: the word after --profile, or the value in
    --profile=X (NEW-23). Shared by the profile delete and the clean-up, so both protect a profile in use."""
    found = []
    if not isinstance(argv, list):
        return found
    for n, arg in enumerate(argv):
        arg = str(arg)
        if arg == "--profile" and n + 1 < len(argv):
            found.append(str(argv[n + 1]))
        elif arg.startswith("--profile=") and len(arg) > len("--profile="):
            found.append(arg[len("--profile="):])
    return found
