"""
Test helpers: a throwaway mini repository with the files the platform reads,
so no test touches the real pipeline files.

Usage:
    with temp_repo() as paths: ...
"""

import contextlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QEIP_LAYOUT", "in-tree")   # DEC-41: a test never writes to the default home
os.environ.setdefault("VALIQE_TESTING", "1")

# SELFHEAL_REPO before qeip.config is imported (its selfheal.folder default reads it): a real checkout beside the
# repository, else a marker-only fixture (agent/tests/selfheal_fixture.py); a test that writes locators skips on it.
import importlib.util as _util  # noqa: E402

_spec = _util.spec_from_file_location("selfheal_fixture", Path(__file__).resolve().parents[2] / "tests" / "selfheal_fixture.py")
selfheal_fixture = _util.module_from_spec(_spec)
_spec.loader.exec_module(selfheal_fixture)
selfheal_fixture.ensure()
fake_selfheal = selfheal_fixture.fake_selfheal
real_selfheal = selfheal_fixture.real

# No portal test run writes the repository's agent/learning/fixes.jsonl: the one shared helper (agent/tests/
# temporary_learning.py, also used by the pipeline tests) names a temporary learning folder for this process.
_spec = _util.spec_from_file_location("temporary_learning", Path(__file__).resolve().parents[2] / "tests" / "temporary_learning.py")
temporary_learning = _util.module_from_spec(_spec)
_spec.loader.exec_module(temporary_learning)
temporary_learning.guard()

PLATFORM = Path(__file__).resolve().parents[1]
if str(PLATFORM) not in sys.path:
    sys.path.insert(0, str(PLATFORM))

from qeip.config import Paths  # noqa: E402
import timing  # noqa: E402,F401  (TST-16: a slow test names itself, one far over its time fails)

import qeip.web as _web  # noqa: E402

# DEC-03: a test portal is called far more than 60 times a minute from one address (route sweeps, screens): its
# router starts with no request limit. test_rate_limit.py turns it on again where it is the subject (limited()).
_router_init = _web.Router.__init__


def _router_without_limit(self, *args, **kwargs):
    _router_init(self, *args, **kwargs)
    self.limiter = _web.RateLimiter(lambda: 0)


_web.Router.__init__ = _router_without_limit


def limited(router):
    """The router's own request limit (what the portal runs with): on again for a test about it."""
    counter = router.limiter.counter
    router.limiter = _web.RateLimiter(lambda: router.rate_limit())
    router.limiter.counter = counter
    return router

# The portal lists tests with the real find_test_cases (test_case_format.py, NEW-198); the orchestrator stub keeps
# the same contract for the code that still loads the orchestrator: ([(name, file)], errors).
ORCHESTRATOR_STUB = '''
import json
from pathlib import Path


def find_test_cases(tests_dir):
    found = []
    for path in sorted(Path(tests_dir).glob("*.json")) + sorted(Path(tests_dir).glob("*/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("steps"), list):
            name = path.parent.name if path.name == "test_case.json" else path.stem
            found.append((name, path))
    return found, []


if __name__ == "__main__":
    print("orchestrator stub")
'''

PLANNER_SRC = '''
OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL = "qwen2.5-coder:3b"
NUM_CTX = 8192
MIN_OUTPUT_TOKENS = 1024
MAX_ATTEMPTS = 3
RETRY_TEMPERATURE = 0.7
BATCH_STEPS = 6
MIN_STEP_TEXT_OVERLAP = 0.6
REQUEST_TIMEOUT = 600
MAX_CODE_NAME_WORDS = 5
MIN_TARGET_OVERLAP = 0.5
MIN_STEM_LENGTH = 4
UNPLACED_PAGE = "Application"
'''

LOCATOR_SRC = '''
MODEL = "qwen2.5-coder:3b"
OLLAMA_URL = "http://localhost:11434/api/generate"
REQUEST_TIMEOUT = 600
MAX_BATCH_SIZE = 80
KEEP_PER_BATCH = 3
FINAL_POOL_SIZE = 5
MAX_ROUNDS = 5
MAX_ATTEMPTS = 2
RETRY_TEMPERATURE = 0.7
UNLOAD_EVERY_CALL = False
NUM_CTX = 4096
'''

GENERATOR_SRC = 'DEFAULT_TIMEOUT = "30s"\nDEFAULT_BROWSER_CHANNEL = "chromium"\nCOVER_CHECKS = 20\nCOVER_PAUSE = "0.5s"\nTEST_COMMENTS = "steps"\n'


def raw_all(store, sql, args=()):
    """Rows of a hand-written SELECT on the store's database: for a test that looks at what is stored."""
    with store._lock:
        return [dict(r) for r in store._db.execute(sql, args).fetchall()]


def raw_exec(store, sql, args=()):
    """A hand-written statement on the store's database: for a test that damages or edits what is stored. The program
    itself holds no SQL (NEW-81), so this is the one place a test writes any."""
    with store._lock:
        cur = store._db.execute(sql, args)
        store._db.commit()
        return cur


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, (dict, list)):
        content = json.dumps(content, indent=2)
    path.write_text(content, encoding="utf-8")


def old_database(path):
    """A database as a VALIQE from before the migrations wrote it (schema version 1, one finished job 'old'); the
    file's path is returned. Shared by the upgrade and restore tests."""
    import sqlite3
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    try:
        db.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                         "INSERT INTO meta VALUES ('schema_version', '1');"
                         "CREATE TABLE jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, app TEXT, env TEXT, title TEXT,"
                         " command TEXT, params TEXT, status TEXT NOT NULL, exit_code INTEGER, created_at REAL NOT NULL,"
                         " started_at REAL, ended_at REAL, log_path TEXT, pid INTEGER, summary TEXT, started_by TEXT);"
                         "INSERT INTO jobs(id, kind, status, created_at) VALUES ('old', 'crawl', 'DONE', 1);")
        db.commit()
    finally:
        db.close()
    return path


def choose_framework(platform):
    """The platform's project has a Robot framework chosen (a small one beside the code, with a test in it): a build or
    run names it, as one with no framework is refused (RUL-25: no framework is a default)."""
    root = platform.paths.repo / "ws" / "chosen"
    write(root / "Tests" / "Seed.robot", "*** Test Cases ***\nSeed\n    No Operation\n")
    row = platform.frameworks.add(root)
    platform.frameworks.activate(row["name"] if isinstance(row, dict) else "chosen")
    return platform


@contextlib.contextmanager
def temp_repo():
    root = Path(tempfile.mkdtemp(prefix="qeip-test-"))
    try:
        src = root / "agent" / "src"
        write(src / "local_Agent.py", PLANNER_SRC)
        write(src / "locator_agent.py", LOCATOR_SRC)
        write(src / "runtime_scripts.py", GENERATOR_SRC)
        write(src / "orchestrator.py", ORCHESTRATOR_STUB)
        write(src / "crawler.py", "print('crawler stub')\n")
        shutil.copy2(Path(__file__).resolve().parents[2] / "src" / "secret_words.json", src / "secret_words.json")
        shutil.copy2(Path(__file__).resolve().parents[2] / "src" / "state_home.py", src / "state_home.py")  # GAP-94
        write(src / "test_data.json", {
            "//": "comment", "marker": "||", "//marker": "A value between markers is data",
            "min_repeated_items": 3, "chrome_words": ["header"],
            "data_kinds": {"//": "kinds", "size": {"step_words": ["size"], "element_words": ["size"]}}})
        write(src / "action_catalog.json", {
            "//": "c", "verify_phrases": {"phrases": ["should be"]},
            "actions": {"CLICK": {"words": ["click"], "supported": True, "element": "required",
                                  "changes_page": True, "example": "Click | Save"}}})
        # Every other pipeline module and data file the portal loads from its source folder is the real one, whatever
        # is added to agent/src later (a test must not fail on a file nobody listed here); only what is written above
        # (the stubs, the trimmed data files) differs.
        real = Path(__file__).resolve().parents[2] / "src"
        for found in real.iterdir():
            if found.is_file() and found.suffix in (".py", ".json") and not (src / found.name).exists():
                shutil.copy2(found, src / found.name)
        # Every sub-folder of the source folder too (the framework maps, the scripts' support files, the prompts, the page
        # scanner), as the portal imports from them: copy the lot (about 1 MB), never a list that falls behind.
        for folder in real.iterdir():
            if folder.is_dir() and folder.name not in ("__pycache__", "node_modules"):
                shutil.copytree(folder, src / folder.name, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        cfg = root / "agent" / "crawl_configs"
        write(cfg / "defaults.json", {"frame_exclude_patterns": ["x"]})
        write(cfg / "demo.json", {"app": "demo", "start_url": "https://demo.example.com/",
                                  "workers": 2, "limits": {"max_depth": 2},
                                  "inputs": {"search": "boots", "password": "hunter22"},
                                  "credentials_file": "demo.secrets.json",
                                  "identities": {"buyer": {"login": [{"type": "fill",
                                                 "value": "${secret:buyer.email}"}],
                                                 "signed_in": {"text": "Hi"}},
                                                 "manual": {"signed_in": {"text": "Hi"}}}})
        write(cfg / "demo.secrets.json", {"buyer": {"email": "a@b.c"}})
        tc = root / "agent" / "input" / "test_cases"
        write(tc / "t1" / "test_case.json", {"objective": "o", "steps": [{"step": 1, "action": "Open"}]})
        write(tc / "Single" / "single.json", {"objective": "s", "steps": []})
        paths = Paths(root)
        # A project builds into its chosen framework's application: no framework is a default (Framework application).
        write(paths.config / "agents.json", {"orchestrator": {"framework": "shop"}})
        yield paths
    finally:
        forget_modules_under(root)
        shutil.rmtree(root, ignore_errors=True)


def forget_modules_under(root):
    """Modules imported from a temporary repository go with it: a later test must never reach a module (or the data
    files it reads next to itself, e.g. secret_values' secret_words.json) through a folder that no longer exists."""
    root = str(Path(root).resolve()).lower()
    for name, module in list(sys.modules.items()):
        where = getattr(module, "__file__", None)
        try:
            if where and str(Path(where).resolve()).lower().startswith(root):
                del sys.modules[name]
        except (OSError, ValueError):
            continue


class BuilderEdition:
    """VALIQE's Scenario Builder edition of a scenario folder (what python -m e2e serve starts, qeip/editions.py) in
    a throwaway repository, its data in the folder's .access, serving on a free port. close() stops it.

        builder = BuilderEdition(folder); builder.base ...; builder.platform ...; builder.close()
    """

    def __init__(self, folder, data=None, serve=True):
        import threading
        from qeip import editions
        self._repo = temp_repo()
        repo = self._repo.__enter__()
        try:
            paths = Paths(repo.repo, data_dir=data or Path(folder) / ".access")
            self.platform, self.server = editions.start("scenario_builder", port=0, scenario_folder=folder,
                                                        paths=paths, start_threads=False)
        except BaseException:
            self._repo.__exit__(None, None, None)
            raise
        if serve:
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.serving = serve

    def close(self):
        if self.serving:
            self.server.shutdown()
        self.server.server_close()
        self.platform.close()
        self._repo.__exit__(None, None, None)


def parse_hash(link):
    """A portal link read the way the portal's router does (ui/js/app.js parseHash): split on "/", decode each part once."""
    from urllib.parse import unquote
    path = link.split("?")[0][2:]
    return [unquote(x) for x in path.split("/")]


def focus_when_ready(locator, timeout_s=10.0):
    """Gives a control of a browser test the keyboard focus once it is drawn and usable, and returns when it
    has it (NEW-238). locator.focus() alone only waits for the element to exist: on a busy machine the screen can
    still be drawing, a key pressed next goes nowhere, and a screen that draws again takes the focus away.
    Tries again until the element holds the focus or timeout_s is up."""
    import time
    from playwright.sync_api import expect
    expect(locator).to_be_visible()
    expect(locator).to_be_enabled()
    deadline = time.monotonic() + timeout_s
    while True:
        locator.focus()
        try:
            expect(locator).to_be_focused(timeout=500)
            return
        except AssertionError:
            if time.monotonic() > deadline:
                raise
