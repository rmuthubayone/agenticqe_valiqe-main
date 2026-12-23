"""
Frameworks (4.7.7) and framework suite runs (4.5.8): the platform points at
a workspace folder that can hold more than one test framework: Robot
Framework projects, and Playwright projects (kind "playwright").

Discovery: the workspace (setting frameworks.workspace, default the
folder holding the framework agent/framework.json names - <ROOT>
with SAP-, ECommerce-, WMS-, Other-Framework - else the repository) and
its sub-folders down to frameworks.scan_depth levels; a
folder is a framework when it holds Robot files (*.robot / *.resource
within 3 levels) and one of: a Resources/ or Tests/ folder, *.args
argument files in run/, a robot.toml, or a pyproject.toml naming robot;
it is a Playwright framework when its files match a framework map's "detect"
(agent/src/framework_maps/*.json, script_target: a playwright.config.ts is
TypeScript, a playwright.config.js JavaScript, pytest settings naming
pytest-playwright Python) and the runner the map names as "installed" is there
(node_modules/@playwright/test for Node: npm install done in it). The map's
name (playwright-ts | playwright-js | playwright-py) is the record's "target":
builds and discovery runs write that language (commands.py, RUL-27).
Below a framework nothing more is looked for. Folders such as .venv,
node_modules, Results, output and the platform's own agent/ are skipped.
Frameworks added by hand (any folder) and hidden ones are kept in
data/frameworks.json.

Each framework: name (unique), kind (robot | playwright), root, python (its
own .venv when it has one, else the platform's), argument files, suites
(each .robot file, or each Playwright spec file, with its test names). The
active framework (setting frameworks.active, default the repository) is the
one builds publish into. The keyword catalog and the scenario builder work on
a Robot framework (paths.framework): the active one, else - the active one
being a Playwright framework - the Robot framework the agents write to
(agent/framework.json), else the first Robot framework.

A build into a Playwright framework keeps its Robot tests in the platform's
own agent/output and writes the same tests as Playwright TypeScript into the
framework's Apps/<app>/playwright-ts (framework_publisher.py --targets
playwright-ts), which the run after the build runs (planned_run). The
generated tests read their test data with exceljs: the framework needs it
installed (missing_packages).

Suite runs: `python -m robot --outputdir data/suite_runs/<job> [--argumentfile]
[--include/--exclude tag] [--test name] [--dryrun] [--variable ...] <suites>`
with the framework root as working folder; quarantined tests left out by
the pre-run modifier robot_quarantine.py. Nothing is written into the
framework. The finish hook reads output.xml (robot_results.py) into the
job summary and step_outcomes.

Playwright runs: `node <framework>/node_modules/@playwright/test/cli.js test
--reporter=list,json,html,<executionReport.ts> --output <job>/artifacts
<spec files>` (the framework's own Playwright and playwright.config; the
execution report - a page per test - into <job>/report), with the framework root
as working folder; test names and include tags -> --grep, exclude tags and
quarantined tests -> --grep-invert, NAME:value variables -> environment
variables, dry run -> --list. The JSON report (<job>/results.json) is read
by playwright_results.py. A folder below the framework with its own
playwright.config (Apps/<app>/playwright-ts) is a test project of its own:
its specs are listed too, and a run of them uses that config.

Usage:
    fw = Frameworks(paths, settings, store); fw.list(); fw.suites("saucedemo"); fw.run_command(req, job_dir)
"""

import json
import os
import re
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

from e2e import agent_source
from qeip.built_tests import family_part, family_value
from qeip.name_words import words
from qeip.config import read_json, write_json
from qeip.jobs import python_exe
from qeip.projects import AppRecords

SKIP = {".venv", "venv", "node_modules", ".git", "__pycache__", "results", "output", "outputs", "logs",
        "reports", ".pytest_cache", "site-packages", "dist", "build"}
NAME = re.compile(r"[\w.\- ]{1,64}")
FRAMEWORK_ENV = "QE_FRAMEWORK_DIR"      # qe_common.FRAMEWORK_ENV: where builds publish
TAG = re.compile(r"[\w:.\-* ]{1,80}")
VAR = re.compile(r"[A-Za-z_][\w.]{0,63}:[^\r\n]{0,300}")
ROBOT, PLAYWRIGHT = "robot", "playwright"
PW_CONFIGS = ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs", "playwright.config.cjs")
PW_CLI = Path("node_modules") / "@playwright" / "test" / "cli.js"
# Playwright's default testMatch: *.spec.* / *.test.* files.
PW_SPEC = re.compile(r".*\.(spec|test)\.(ts|tsx|js|jsx|mjs|cjs|mts|cts)")
PW_TEST_DIR = re.compile(r"""\btestDir\s*:\s*(['"`])([^'"`]+)\1""")
PW_REPORT = "results.json"
# The execution report of a live run (<job>/report/index.html): the platform's reporter, whatever the framework's
# config lists (a --reporter replaces the config's reporters).
AGENT_DIR = Path(__file__).resolve().parents[2]
EXECUTION_FOLDER = "report"
# The packages the generated Playwright tests need besides Playwright (script_publisher.TS_PACKAGES).
GENERATED_PACKAGES = ("exceljs",)
MAPS_DIR = Path(__file__).resolve().parents[2] / "src" / "framework_maps"
DEFAULT_TARGET = "playwright-ts"        # a framework record written before it kept its target


def _robot_files(folder, depth=3):
    """True when *.robot or *.resource files are within depth levels."""
    stack = [(Path(folder), 0)]
    while stack:
        d, level = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            if e.is_file() and e.name.endswith((".robot", ".resource")):
                return True
            if e.is_dir() and level < depth and e.name.lower() not in SKIP and not e.name.startswith("."):
                stack.append((Path(e.path), level + 1))
    return False


def is_framework(folder):
    folder = Path(folder)
    markers = [(folder / "Resources").is_dir(), (folder / "resources").is_dir(), (folder / "Tests").is_dir(),
               (folder / "tests").is_dir() and any((folder / "tests").glob("*.robot")),
               any((folder / "run").glob("*.args")) if (folder / "run").is_dir() else False,
               (folder / "robot.toml").exists()]
    py = folder / "pyproject.toml"
    if py.exists():
        try:
            markers.append("robot" in py.read_text(encoding="utf-8", errors="replace").lower())
        except OSError:
            pass
    return any(markers) and _robot_files(folder)


def playwright_config(folder, names=None):
    """The folder's playwright.config file (names: the config file names to look for, a map's run.configs);
    None when it has none."""
    names = names or PW_CONFIGS
    return next((Path(folder) / n for n in names if (Path(folder) / n).is_file()), None)


@lru_cache(maxsize=1)
def _detectors():
    """((map name, its "detect")) of the framework maps that say how a project of theirs is recognised."""
    found = []
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = read_json(path, {}) if path.is_file() else {}
        if isinstance(amap, dict) and isinstance(amap.get("detect"), dict):
            found.append((amap.get("framework") or path.stem, amap["detect"]))
    return tuple(found)


def _maps_stamp():
    """What the framework maps were when read: an edited map is read again, not kept until a restart."""
    return tuple((p.name, p.stat().st_mtime_ns) for p in sorted(MAPS_DIR.glob("*.json")) if p.is_file())


def typed_secrets_variable():
    """DEC-32: the variable that tells a generated test's runtime where to write the secret values it typed (the run's
    results folder); the name is the one shared secret rule's (secret_values)."""
    from e2e.secret_columns import shared
    return shared().TYPED_SECRETS_DIR_VARIABLE


def run_map(target):
    """A framework map's "run" data with its files (folder, test file template), by the record's target: how the
    tests a build wrote are run (command, configs, reporter). {} when the map has none."""
    return _run_map(target, _maps_stamp())


def results_files():
    """((file, format)) of every framework map's "run" results: the files a framework's run leaves in its results
    folder and the reader (result_readers.READERS) of each, in map order, each pair once."""
    return _results_files(_maps_stamp())


@lru_cache(maxsize=None)
def _results_files(stamp):
    found = []
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = read_json(path, {}) if path.is_file() else {}
        run = amap.get("run") if isinstance(amap, dict) else None
        pair = (run.get("results"), run.get("format")) if isinstance(run, dict) else (None, None)
        if all(pair) and pair not in found:
            found.append(pair)
    return tuple(found)


def _find_map(target):
    """(the framework map of `target`, its file) - ({}, None) when there is none."""
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = read_json(path, {}) if path.is_file() else {}
        if isinstance(amap, dict) and (amap.get("framework") or path.stem) == (target or DEFAULT_TARGET):
            return amap, path
    return {}, None


@lru_cache(maxsize=None)
def _run_map(target, stamp):
    amap, path = _find_map(target)
    if not amap:
        return {}
    files = amap.get("files") or {}
    return dict(amap.get("run") or {}, folder=files.get("folder") or path.stem, test=files.get("test") or "",
                target=amap.get("framework") or path.stem)


def setup_map(kind_target):
    """A framework map's "setup" (framework_git.run_setup): the standard package setup of a fresh copy and the manual
    steps, by the record's target (a Robot framework has none: the map "robot"). {} when the map has none."""
    return dict(_find_map(kind_target or ROBOT)[0].get("setup") or {})


SETUP_MODES = ("none", "standard", "script")


def generated_folder(target):
    """The folder under Apps/<app> a build writes a framework's tests into (its map's files.folder)."""
    return run_map(target).get("folder") or (target or DEFAULT_TARGET)


def generated_test(target, name, app_root=None):
    """A built test's file below Apps/<app>/<folder> (the map's files.test: tests/<test>.spec.ts ...), made from
    the name the publish gave it (app_root: Apps/<app>; two tests' names that make one file name, BUG-101)."""
    template = run_map(target).get("test") or "tests/{test}.spec.ts"
    try:
        publisher = _script_publisher()
        if app_root is not None:
            name = publisher.recorded_test_files(app_root, generated_folder(target)).get(name, name)
        snaked = publisher.snake(name, any_letters=True)
    except ImportError:
        snaked = re.sub(r"\W+", "_", str(name)).strip("_").lower()
    return template.replace("{test_snake}", snaked).replace("{test}", str(name))




def framework_git():
    """agent/src/framework_git.py (standard library only): a framework kept in a client's git, read-only (R2)."""
    return agent_source.load("framework_git", "qeip_framework_git")


def agent_module(name):
    """A module of the publish engine (agent/src) that keeps the record of what a build wrote: script_publisher,
    handed_on (NEW-244: the names a test hands values on under). agent/src is on the path only while it loads."""
    return agent_source.by_name(name)


def _script_publisher():
    """The publish engine's script_publisher (agent/src), which keeps the record of what a build wrote."""
    return agent_module("script_publisher")


def published_specs(root):
    """{test file below the framework root: the test it was published for} from the publish records of the
    applications in Apps/ (what the publish engine wrote for which test), through each script framework map's
    folder and test file pattern. One name for a test, whichever way it is run (a pipeline run or the framework's
    own suite run). {} when nothing was published."""
    out = {}
    apps = Path(root) / "Apps"
    try:
        publisher = _script_publisher()
        app_dirs = [d for d in sorted(apps.iterdir()) if d.is_dir()]
    except (ImportError, OSError):
        return out
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = read_json(path, {}) if path.is_file() else {}
        files = amap.get("files") if isinstance(amap, dict) else None
        if not isinstance(files, dict) or not files.get("folder") or not files.get("test"):
            continue
        target = amap.get("framework") or path.stem
        for app_dir in app_dirs:
            for test in publisher.recorded_test_files(app_dir, files["folder"]):
                out[f"Apps/{app_dir.name}/{files['folder']}/{generated_test(target, test, app_dir)}"] = test
    return out


def held_specs(root, quarantined):
    """The test files of the quarantined tests named by their test case's name (the publish record's): a framework
    run leaves them out like a pipeline run does."""
    return [rel for rel, test in published_specs(root).items() if test in quarantined]


def execution_reporter(target):
    """The execution report's reporter file of the framework's map; None when its map names none."""
    rel = run_map(target).get("reporter")
    return AGENT_DIR / rel if rel else None


def _mentions(folder, mentions):
    words = [str(w).lower() for w in mentions.get("words") or []]
    for name in mentions.get("in") or []:
        try:
            text = (Path(folder) / name).read_text(encoding="utf-8", errors="replace")[:200_000].lower()
        except OSError:
            continue
        if any(w in text for w in words):
            return True
    return False


def readiness_map(target):
    """What Local readiness checks of a framework (its map's "readiness", with the "installed" runner and the
    "node_packages" of its "detect"), by the record's target (a Robot framework has none: the "robot" map); {} when
    the map says nothing."""
    return _readiness_map(target, _maps_stamp())


@lru_cache(maxsize=None)
def _readiness_map(target, stamp):
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = read_json(path, {}) if path.is_file() else {}
        if isinstance(amap, dict) and (amap.get("framework") or path.stem) == (target or ROBOT):
            detect = amap.get("detect") or {}
            return dict(amap.get("readiness") or {}, installed=detect.get("installed"),
                        node_packages=list(detect.get("node_packages") or []),
                        title=amap.get("title") or path.stem)
    return {}


def script_target(folder, installed=False):
    """The framework map a project's files say it is written in (its "detect": one of its files is there and,
    with "mentions", one of those files names one of its words); None: no map matches. installed: also the
    runner the map names as "installed" must be there."""
    folder = Path(folder)
    for name, detect in _detectors():
        if not any((folder / f).is_file() for f in detect.get("files") or []):
            continue
        if detect.get("mentions") and not _mentions(folder, detect["mentions"]):
            continue
        if installed and detect.get("installed") and not (folder / detect["installed"]).is_file():
            continue
        return name
    return None


def own_runner(fw):
    """Whether a framework's map names its own runner ("run" command: Playwright Test, pytest), whose spec files and
    command the portal reads from that map; else Robot Framework's suites and command (NEW-194: from the map, never
    the framework's name)."""
    from qeip.built_tests import framework_target
    target = framework_target(fw.get("kind"), fw.get("target"))
    return bool(target and run_map(target).get("command"))


def family_screen(kind, own_python=False, target=None):
    """What the Frameworks and Suite runs screens say of a framework of this kind (its family map's "screen",
    NEW-194: the screens never ask a framework's name or kind): {label, runs_with, argument_files, variables}.
    The framework's own target map ("screen" in agent/src/framework_maps) says over the family's what differs
    (a Python Playwright framework runs with Python, not Node: NEW-207)."""
    screen = {**family_part(kind, "screen"), **((_find_map(target)[0].get("screen") if target else None) or {})}
    runs = screen.get("runs_with")
    if isinstance(runs, dict):
        runs = runs.get("own" if own_python else "platform")
    return {"label": family_value(kind, "label") or kind or "", "runs_with": runs or "",
            "argument_files": bool(screen.get("argument_files")), "variables": screen.get("variables") or ""}


def family_guide():
    """What the Frameworks screen says of how each framework family is found, which folders count and what a build
    publishes ("screen" -> "found_by", "folder_rule", "layout", "publish_note" of every family map): [{label, found_by,
    folder_rule, layout, publish_note}] (NEW-207: no screen code holds a family's wording)."""
    from e2e import families
    keys = ("found_by", "folder_rule", "layout", "publish_note")
    return [{k: g[k] for k in ("label",) + keys} for g in families.screen_words(keys) if g["found_by"]]


def result_files():
    """The files a test's result screen links, from the family maps ("screen" -> "result_files"): [{label, file, as}],
    each file once, in map order (NEW-207: no screen or reader names a report file)."""
    from e2e import families
    out = {}
    for name in families.names():
        for link in (families.family(name).get("screen") or {}).get("result_files") or ():
            if link.get("file") and link["file"] not in out:
                out[link["file"]] = {"label": link.get("label") or link["file"], "file": link["file"],
                                     "as": link.get("as") or ""}
    return list(out.values())


def suite_reports(summary):
    """A suite run's report links ({label, path} in its results), from its framework family's map ("screen" ->
    "reports"): a link with a fixed file, or the file the run's summary names under the link's "key" (left out when
    the run wrote none). Read when the job is shown, so a run kept from before has them too."""
    out = []
    for link in family_part((summary or {}).get("kind"), "screen").get("reports") or ():
        path = link.get("file") or (summary or {}).get(link.get("key") or "")
        if path:
            out.append({"label": link.get("label") or path, "path": path})
    return out


def node_packages(target):
    """The packages a framework map's generated tests need installed with node in the project ("detect")."""
    return tuple(next((d.get("node_packages") or () for name, d in _detectors() if name == target), ()))


def framework_kind(folder):
    """robot | playwright | None: what the workspace search takes the folder for."""
    if is_framework(folder):
        return ROBOT
    if script_target(folder, installed=True):
        return PLAYWRIGHT
    return None


def node_exe():
    import shutil
    return shutil.which("node")


class Frameworks:
    FILE = "frameworks.json"

    def __init__(self, paths, settings, store):
        self.paths, self.settings, self.store = paths, settings, store
        from e2e.hidden import Hidden
        self.hidden = Hidden()        # the frameworks hidden here; the Scenario Builder's Studios are given it
        self.records = AppRecords(paths.data)     # suite run results by project (SEC-50; the platform sets it)
        self.file = paths.data / self.FILE
        self._lock = threading.Lock()
        self._cache = None
        self.serves_network = False   # editions.start: True when the portal is opened to the network (a server)
        self.projects_hook = None     # platform.py: every project's record (their main framework), archived too
        self.allowed_hook = None      # api.py: the request's project's frameworks (projects.allowed_frameworks), None: all
        self.apply_active()
        paths.framework_hook = self.project_root

    # ============================================================
    # Registry
    # ============================================================

    def workspace(self):
        value = self.settings.get("frameworks.workspace") or "."
        if value == ".":
            # the default: the folder holding the framework the agents write to (config.py)
            return Path(getattr(self.paths, "default_workspace", self.paths.repo)).resolve()
        return self.paths.resolve(value).resolve()

    def _stored(self):
        return read_json(self.file, {}) or {}

    def discover(self):
        root = self.workspace()
        depth = int(self.settings.get("frameworks.scan_depth") or 2)
        found = []
        platform_agent = (self.paths.repo / "agent").resolve()

        def visit(folder, level):
            if folder.resolve() == platform_agent:
                return
            if framework_kind(folder):
                found.append(folder)
                return
            if level >= depth:
                return
            try:
                subs = sorted(e.path for e in os.scandir(folder) if e.is_dir())
            except OSError:
                return
            for s in subs:
                name = os.path.basename(s)
                if name.lower() in SKIP or name.startswith("."):
                    continue
                visit(Path(s), level + 1)

        if root.is_dir():
            visit(root, 0)
        return found

    def list(self, refresh=False, everything=False):
        """[{name, root, rel, source: found | added, hidden, active, python, own_python}] of the request's
        project (everything: of the platform); active: the project's main framework, else the platform's."""
        rows = self._rows(refresh)
        allowed = None if everything or not self.allowed_hook else self.allowed_hook()
        if allowed is not None:
            rows = [r for r in rows if r["name"] in allowed]
        active = self.settings.get("frameworks.active") or ""
        if not any(r["name"] == active for r in rows):
            active = self._robot_home(rows)
        return [{**r, "active": r["name"] == active} for r in rows]

    def _robot_home(self, rows):
        """The Robot framework the agents write to (agent/framework.json), else the first Robot one; its name."""
        robot = [r for r in rows if family_value(r["kind"], "keyword_catalog")]
        home = str(Path(getattr(self.paths, "default_framework", self.paths.repo)).resolve())
        repo = next((r for r in robot if r["root"] == home), None)
        return repo["name"] if repo else (robot[0]["name"] if robot else "")

    def robot_framework(self, rows=None):
        """The Robot framework the keyword catalog uses: the active one when it is a
        Robot framework, else the default Robot one (None: no Robot framework)."""
        rows = self.list() if rows is None else rows
        act = next((r for r in rows if r["active"]), None)
        if act and family_value(act["kind"], "keyword_catalog"):
            return act
        home = self._robot_home(rows)
        return next((r for r in rows if r["name"] == home), None)

    def project_root(self):
        """The request's project's main framework (paths.framework); None: no project, or the platform's."""
        from qeip.projects import current
        if not current():
            return None
        try:
            act = self.robot_framework()
        except Exception:
            return None
        return Path(act["root"]) if act and act["exists"] else None

    def _rows(self, refresh=False):
        with self._lock:
            if self._cache is not None and not refresh:
                return self._cache
            stored = self._stored()
            added = stored.get("added") or []
            hidden = set(stored.get("hidden") or [])
            rows, names = [], set()

            def add(root, source, wanted=None, remote=None, setup=None):
                root = Path(root).resolve()
                if any(r["root"] == str(root) for r in rows):
                    return
                base = wanted or (root.name if root != self.paths.repo.resolve() else root.name)
                name = words().with_word(base, lambda c: c in names, sep="-")
                names.add(name)
                own = (root / ".venv").is_dir()
                target = None if _robot_files(root, depth=4) else script_target(root)
                kind = PLAYWRIGHT if target else ROBOT
                # target: the framework map its tests are written in (RUL-27); a Robot framework has none
                rows.append({"name": name, "kind": kind, "target": target, "root": str(root),
                             # git: a framework kept in git; the server reads a copy pulled from it, never writes to it
                             "git": ({"url": framework_git().redact(remote.get("url")), "branch": remote.get("branch"),
                                      "subdir": remote.get("subdir") or ""} if remote else None),
                             # setup: what a server-started run does to its fresh copy first (none, standard, script)
                             "setup": self._setup_row(target, setup) if remote else None,
                             "rel": self.paths.rel(root), "source": source,
                             "hidden": str(root) in hidden, "exists": root.is_dir(),
                             "python": python_exe(root) if own else python_exe(self.paths.repo), "own_python": own,
                             # screen: what the screens say of it, from its family map (NEW-194)
                             "screen": family_screen(kind, own, target)})

            # a folder added by hand first: its own name wins, also when the workspace search finds it too
            # (removing it then leaves it as found, under the folder's name)
            for a in added:
                add(a.get("root"), "added", a.get("name"), a.get("git"), a.get("setup"))
            for root in self.discover():
                add(root, "found")
            self._cache = rows
            return rows

    @staticmethod
    def _setup_row(target, stored):
        """What the Frameworks screen shows of a git framework's setup: the chosen mode (none by default), its script,
        whether this kind has a standard setup, and the steps to do by hand when none is chosen."""
        stored = stored if isinstance(stored, dict) else {}
        amap = setup_map(target)
        mode = stored.get("mode") if stored.get("mode") in SETUP_MODES else "none"
        return {"mode": mode, "script": stored.get("script") or "", "standard": bool(amap.get("steps")),
                "manual": list(amap.get("manual") or [])}

    def set_setup(self, name, mode, script="", actor="local"):
        """Choose what a server-started run does to the fresh copy of a git framework before its tests: none (the
        default: an administrator prepares the server by hand), VALIQE's standard setup for the framework's kind (the
        framework map's "setup"), or the framework's own script (a file inside the repository, run without a shell)."""
        fw = self.get(name, everything=True)
        if not fw.get("git"):
            raise ValueError({"name": f"{name} is a folder, not a git framework: its runs use the folder as it is"})
        if mode not in SETUP_MODES:
            raise ValueError({"mode": "choose none, standard or the framework's own script"})
        script = str(script or "").strip()
        if mode == "standard" and not setup_map(fw.get("target")).get("steps"):
            raise ValueError({"mode": "there is no standard setup for this kind of framework"})
        if mode == "script":
            git = framework_git()
            cache = self.paths.data / "frameworks" / Path(fw["root"]).relative_to(self.paths.data / "frameworks").parts[0]
            try:
                rel = git.safe_subdir(cache, script, "the setup script")
            except git.GitError as error:
                raise ValueError({"script": str(error)})
            if not rel or not (cache / rel).resolve().is_file():
                raise ValueError({"script": f"'{script}' is not a file of the repository (refresh the framework if it "
                                            "was added lately)"})
            script = rel
        else:
            script = ""
        with self._lock:
            data = self._stored()
            for a in data.get("added") or []:
                if Path(a.get("root", "")).resolve() == Path(fw["root"]).resolve():
                    if mode == "none":
                        a.pop("setup", None)
                    else:
                        a["setup"] = {"mode": mode, **({"script": script} if script else {})}
            write_json(self.file, data)
            self._cache = None
        self.store.audit("framework_setup_changed", name, after={"mode": mode, "script": script}, actor=actor)
        return self.get(name, everything=True)

    def setup_spec(self, fw):
        """The setup a run of this git framework's fresh copy gets (framework_git.run_setup), or None for none. The
        steps come from the framework's map; the run then uses the environment the setup made (replace: the Python
        the run would use)."""
        setup = fw.get("setup") or {}
        if setup.get("mode") == "script" and setup.get("script"):
            return {"mode": "script", "script": setup["script"], "timeout_s": setup_map(fw.get("target")).get("timeout_s")}
        amap = setup_map(fw.get("target"))
        if setup.get("mode") == "standard" and amap.get("steps"):
            return {"mode": "standard", "steps": amap["steps"], "interpreter": amap.get("interpreter"),
                    "timeout_s": amap.get("timeout_s"), "replace": fw.get("python") if amap.get("interpreter") else None}
        return None

    def get(self, name, everything=False):
        for r in self.list(everything=everything):
            if r["name"] == name:
                return r
        raise KeyError(name)

    def active(self):
        return next((r for r in self.list() if r["active"]), None)

    def apply_active(self):
        """paths.framework = the active framework's root; every framework's root is readable."""
        from qeip.auth import PROJECT       # the platform's active framework, whatever project asked
        mark = PROJECT.set(None)
        try:
            rows = self.list(refresh=True, everything=True)
        except Exception:      # an unreadable workspace must not stop the platform
            rows = []
        finally:
            PROJECT.reset(mark)
        act = self.robot_framework(rows)
        self.paths.framework = Path(act["root"]) if act and act["exists"] else self.paths.repo
        self.paths.framework_roots = [Path(r["root"]) for r in rows if r["exists"] and not r["hidden"]]
        self.hidden.set_roots([r["root"] for r in rows if r["hidden"]])
        # Builds publish into the active framework only: the pipeline's framework_dir() reads
        # QE_FRAMEWORK_DIR before agent/framework.json - here and in every job (jobs inherit it).
        # R3: never into the server's copy of a git framework (it is only read; generated tests go to the requesting
        # tester's own copy) - the variable is left unset for it.
        if act and act["exists"] and not act.get("git"):
            os.environ[FRAMEWORK_ENV] = str(Path(act["root"]).resolve())
        else:
            os.environ.pop(FRAMEWORK_ENV, None)

    def add(self, root, name=None, actor="local"):
        path = self.paths.resolve(str(root or "")).resolve()
        if not path.is_dir():
            raise ValueError({"root": f"no folder {root}"})
        if name is not None and not NAME.fullmatch(name):
            raise ValueError({"name": "letters, digits, spaces, - _ ."})
        if not _robot_files(path, depth=4):
            if not script_target(path):
                raise ValueError({"root": "neither a Robot framework (.robot or .resource files) nor a Playwright "
                                          "framework (playwright.config.ts or .js, or pytest with pytest-playwright) "
                                          "in that folder"})
            if not script_target(path, installed=True):
                raise ValueError({"root": "a Playwright framework without its packages: run npm install in that "
                                          "folder first (node_modules/@playwright/test is missing)"})
        with self._lock:
            data = self._stored()
            items = [a for a in data.get("added") or [] if Path(a.get("root", "")).resolve() != path]
            items.append({"root": str(path), "name": name})
            data["added"] = items
            write_json(self.file, data)
            self._cache = None
        self.store.audit("framework_added", str(path), after={"name": name}, actor=actor)
        self.apply_active()
        return self.list(everything=True)

    def add_git(self, url, branch=None, name=None, subdir="", actor="local"):
        """Register a framework by git address and branch. The server keeps a read-only copy pulled from git under its
        data folder (frameworks/<name>); it never writes to the framework's git (R1, R2)."""
        git = framework_git()
        try:
            url = git.check_address(url)           # https or ssh only: never a local path, file:// or an option
        except git.GitError as error:
            raise ValueError({"git_url": str(error)})
        try:
            branch = git.check_branch(branch)
        except git.GitError as error:
            raise ValueError({"branch": str(error)})
        return self._add_git(url, branch, name, subdir, actor)

    def _add_git(self, url, branch, name, subdir, actor):
        """add_git after the address and branch were checked (tests register a local bare repository here)."""
        git = framework_git()
        url = str(url)
        base = name or re.sub(r"\.git$", "", url.rstrip("/").replace("\\", "/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]) or "framework"
        if not NAME.fullmatch(base) or not base.strip(". "):
            raise ValueError({"name": "letters, digits, spaces, - _ ."})
        cache = self.paths.data / "frameworks" / base
        try:
            subdir = git.safe_subdir(cache, subdir)
        except git.GitError as error:
            raise ValueError({"subdir": str(error)})
        try:
            git.sync(url, branch, cache)
        except git.GitError as error:
            raise ValueError({"git_url": f"cannot read the repository: {error}"})
        root = cache / subdir if subdir else cache
        if not root.is_dir() or not (_robot_files(root, depth=4) or script_target(root)):
            git._rmtree(cache)
            raise ValueError({"git_url": "the repository holds neither a Robot framework (.robot or .resource files) "
                                         "nor a Playwright framework (playwright.config.ts or .js, or pytest with "
                                         "pytest-playwright)"})
        with self._lock:
            data = self._stored()
            items = [a for a in data.get("added") or [] if Path(a.get("root", "")).resolve() != root.resolve()]
            items.append({"root": str(root), "name": name or base, "git": {"url": url, "branch": branch, "subdir": subdir}})
            data["added"] = items
            write_json(self.file, data)
            self._cache = None
        self.store.audit("framework_added", git.redact(url), after={"name": name or base, "branch": branch}, actor=actor)
        self.apply_active()
        return self.list(everything=True)

    def sync(self, name):
        """Refresh a git framework's cached copy by pull (the catalog, keyword list, reuse and duplicate checks read it)."""
        fw = self.get(name, everything=True)
        if not fw.get("git"):
            raise ValueError({"name": f"{name} is a folder, not a git framework"})
        git = framework_git()
        cache = self.paths.data / "frameworks" / Path(fw["root"]).relative_to(self.paths.data / "frameworks").parts[0]
        try:
            commit = git.refresh(cache)
        except git.GitError as error:
            raise ValueError({"name": f"cannot refresh {name}: {error}"})
        with self._lock:
            self._cache = None
        return commit

    def in_use(self, name):
        """Why the framework cannot be hidden or removed: the platform's active framework and the main framework of
        projects (they build, publish and run in it). [] when nothing uses it so."""
        from qeip.auth import PROJECT
        mark = PROJECT.set(None)
        try:
            platform_active = any(r["active"] and r["name"] == name for r in self.list(everything=True))
        finally:
            PROJECT.reset(mark)
        projects = []
        for pr in (self.projects_hook() if self.projects_hook else []):
            main = (pr.get("settings") or {}).get("frameworks.active") or pr.get("main_framework")
            if main == name:
                projects.append(pr["name"])
        why = []
        if platform_active:
            why.append("the platform's active framework")
        if projects:
            why.append(f"the main framework of {'project' if len(projects) == 1 else 'projects'} {', '.join(projects)}")
        return why

    def remove(self, name, actor="local"):
        fw = self.get(name, everything=True)
        if not (fw["hidden"] and fw["source"] != "added"):          # showing a hidden framework again is always allowed
            why = self.in_use(name)
            if why:
                verb = "removed" if fw["source"] == "added" else "hidden"
                self.store.audit("framework_refused", fw["root"], actor=actor,
                                 after={"name": name, "action": verb, "reason": " and ".join(why)})
                raise ValueError({"name": f"{name} cannot be {verb}: it is {' and '.join(why)}. Make another framework "
                                          "active (or give the project another main framework) first."})
        with self._lock:
            data = self._stored()
            if fw["source"] == "added":
                data["added"] = [a for a in data.get("added") or [] if Path(a.get("root", "")).resolve() != Path(fw["root"])]
            else:
                hidden = set(data.get("hidden") or [])
                hidden.symmetric_difference_update({fw["root"]})
                data["hidden"] = sorted(hidden)
            write_json(self.file, data)
            self._cache = None
        if fw["source"] == "added" and fw.get("git"):       # the cached copy holds nothing of ours: pulled from git
            git = framework_git()
            git._rmtree(self.paths.data / "frameworks" / Path(fw["root"]).relative_to(self.paths.data / "frameworks").parts[0])
        self.store.audit("framework_removed" if fw["source"] == "added" else "framework_hidden_toggled", fw["root"], actor=actor)
        self.apply_active()
        return self.list(everything=True)

    def activate(self, name, actor="local"):
        fw = self.get(name, everything=True)
        if not fw["exists"]:
            raise ValueError({"name": f"{fw['root']} does not exist"})
        self.settings.save({"frameworks.active": name})
        with self._lock:
            self._cache = None
        self.store.audit("framework_activated", name, after={"root": fw["root"]}, actor=actor)
        self.apply_active()
        return self.active()

    # ============================================================
    # Suites
    # ============================================================

    def suites(self, name):
        """{framework, suites: [{file, folder, tests: [names], error?}], args: [argument files]}."""
        fw = self.get(name)
        root = Path(fw["root"])
        if own_runner(fw):
            return {"framework": fw, "suites": playwright_suites(root), "args": []}
        from robot.api.parsing import get_model
        out = []
        for folder, subdirs, files in os.walk(root):
            subdirs[:] = sorted(d for d in subdirs if d.lower() not in SKIP and not d.startswith(".")
                                and (Path(folder) / d).resolve() != (self.paths.repo / "agent").resolve())
            for f in sorted(files):
                if not f.endswith(".robot"):
                    continue
                path = Path(folder) / f
                rel = path.relative_to(root).as_posix()
                try:
                    model = get_model(str(path))
                    tests = [s.name for sec in model.sections if type(sec).__name__ == "TestCaseSection"
                             for s in sec.body if hasattr(s, "name") and getattr(s, "header", None)]
                    out.append({"file": rel, "folder": str(Path(rel).parent.as_posix()), "tests": tests})
                except Exception as exc:     # one unreadable suite must not hide the others
                    out.append({"file": rel, "folder": str(Path(rel).parent.as_posix()), "tests": [], "error": str(exc)[:200]})
        found = list(root.glob("*.args")) + (list((root / "run").glob("*.args")) if (root / "run").is_dir() else [])
        args = sorted(p.relative_to(root).as_posix() for p in found)
        return {"framework": fw, "suites": [s for s in out if s["tests"] or s.get("error")], "args": args}

    # ============================================================
    # Runs
    # ============================================================

    def python_steps_on(self):
        """DEC-24: whether a Python Playwright run adds VALIQE's step recorder (setting frameworks.python_steps):
        on / off, auto - on in the dev system (VALIQE serves this machine only), off on a server."""
        mode = str(self.settings.get("frameworks.python_steps") or "auto").lower()
        return mode == "on" or (mode == "auto" and not self.serves_network)

    def run_command(self, req, job_dir, quarantined=(), planned=False):
        """(argv, cwd, env, params, title) of a suite run, validated. planned: the run after a build - its suites are
        written by that build, so they need not exist yet. A run of a git framework (R2) is wrapped: it runs in a fresh
        copy pulled from git, writes its results inside the copy (git-ignored), copies them to the job's results and
        deletes the copy, also when the job fails."""
        asked = req
        req, left_out = self._leave_api_tests_out(req)
        argv, cwd, env, params, title = self._run_command(req, job_dir, quarantined, planned)
        params = dict(params, filters=kept_filters(asked))      # what "Run again" asks for again (rerun.py)
        if left_out:        # NEW-75: a run of a whole framework does not run the API tests: said in plain words
            params["api_tests_left_out"] = left_out
            title += " (API tests left out)"
        if hidden_variables(req):
            params["filters_hidden"] = hidden_variables(req)        # said on the job page and when it is run again
        fw = self.get(str(req.get("framework") or ""))
        if not fw.get("git"):
            return argv, cwd, env, params, title
        git = framework_git()
        cache = self.paths.data / "frameworks" / Path(fw["root"]).relative_to(self.paths.data / "frameworks").parts[0]
        wrapped = [sys.executable, str(AGENT_DIR / "src" / "framework_git.py"), "--cache", str(cache),
                   "--subdir", fw["git"].get("subdir") or "", "--job-dir", str(job_dir), "--pull",
                   "--tmp", str(self._run_copies())]
        spec = self.setup_spec(fw)
        if spec:                                                  # the optional package setup of the fresh copy
            wrapped += ["--setup", json.dumps(spec)]
        wrapped += ["--", *argv]
        return wrapped, str(cache), env, {**params, "git": fw["git"]}, title

    def _leave_api_tests_out(self, req):
        """(request, folders): a run whose suites contain built API tests without naming them (the framework's folder,
        Apps, an application's folder, no suite) leaves them out: the map's api tag is added to the request's tag
        exclusion, which each runner turns into its own option. The suites are not rewritten, so results and test ids
        stay as before. A run that names an api folder, or a suite inside one, is asked for: nothing is left out
        (api_case_jobs.api_run guards it). folders: the built API folders it left out."""
        try:
            fw = self.get(str(req.get("framework") or ""))
        except KeyError:
            return req, []
        from qeip.built_tests import framework_target
        api = _find_map(framework_target(fw.get("kind"), fw.get("target")))[0].get("api") or {}
        if not api.get("folder") or not api.get("tag") or not isinstance(req.get("suites") or [], list):
            return req, []
        root = Path(fw["root"]).resolve()
        suites = [(root / str(s)).resolve() for s in (req.get("suites") or ["."]) if isinstance(s, str)]
        folders = sorted(f.resolve() for f in root.glob(api["folder"].format(app="*")) if (f / "tests").is_dir())
        if not folders:
            return req, []
        if any(f == s or f in s.parents for f in folders for s in suites):
            return req, []                                   # an API suite was asked for
        wide = [f for f in folders if any(s == f or s in f.parents for s in suites)]
        if not wide:
            return req, []
        tag = str(api["tag"])
        out = dict(req, exclude=list(req.get("exclude") or []) + ([tag] if tag not in (req.get("exclude") or []) else []),
                   _left_out=[tag])
        return out, [f.relative_to(root).as_posix() for f in wide]

    def _run_copies(self):
        """Where the fresh copies of git frameworks are made for a run (deleted after the job)."""
        folder = Path(self.paths.data) / "run_copies"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _run_command(self, req, job_dir, quarantined=(), planned=False):
        errors = {}
        try:
            fw = self.get(str(req.get("framework") or ""))
        except KeyError:
            raise ValueError({"framework": "choose a framework"})
        root = Path(fw["root"])
        targets = []
        for s in req.get("suites") or []:
            p = (root / str(s)).resolve()
            if not isinstance(s, str) or (root.resolve() not in p.parents and p != root.resolve()) \
                    or not (planned or p.exists()):
                errors["suites"] = f"not a suite or folder of {fw['name']}: {s}"
            else:
                targets.append(p)
        if not targets and not errors:
            errors["suites"] = "pick at least one suite or folder"
        unfit = agent_source.by_name("framework_writes").run_problems(targets) if targets and not errors else []
        if unfit:                  # NEW-283: a script that is empty or cut short stops the run, naming it
            errors["suites"] = "not run: " + "; ".join(unfit)
        if own_runner(fw):
            return playwright_command(fw, req, job_dir, targets, errors, quarantined, self.paths.rel(job_dir),
                                      steps=self.python_steps_on())
        argv = [fw["python"], "-m", "robot", "--outputdir", str(job_dir), "--console", "verbose"]
        af = req.get("argumentfile")
        if af:
            p = (root / str(af)).resolve()
            if root.resolve() not in p.parents or not p.is_file() or p.suffix != ".args":
                errors["argumentfile"] = "an .args file of the framework"
            else:
                argv += ["--argumentfile", str(p)]
        for key, flag in (("include", "--include"), ("exclude", "--exclude"), ("test", "--test")):
            for v in req.get(key) or []:
                if not isinstance(v, str) or not TAG.fullmatch(v):
                    errors[key] = f"{v!r} is not a valid value"
                else:
                    argv += [flag, v]
        from qeip.built_tests import framework_target
        for pick in exact_patterns(run_map(framework_target(fw.get("kind"), fw.get("target"))), req.get("test_exact"),
                                   errors):
            argv += ["--test", pick]
        for v in req.get("variables") or []:
            if not isinstance(v, str) or not VAR.fullmatch(v):
                errors["variables"] = f"{v!r}: use NAME:value"
            else:
                argv += ["--variable", v]
        mode = "dry" if req.get("dryrun") else "live"
        if mode == "dry":
            argv.append("--dryrun")
        if errors:
            raise ValueError(errors)
        held = [q for q in quarantined if q.startswith(f"{fw['name']}:")]
        if held and not req.get("include_quarantined"):
            names_file = Path(job_dir) / "quarantined.txt"
            Path(job_dir).mkdir(parents=True, exist_ok=True)
            names_file.write_text("\n".join([f"#root={root}"] + held), encoding="utf-8")
            argv += ["--prerunmodifier", f"{Path(__file__).resolve().parent / 'robot_quarantine.py'};{names_file}"]
        argv += [str(t) for t in targets]
        params = {"framework": fw["name"], "kind": ROBOT, "root": fw["root"], "mode": mode,
                  "suites": [t.relative_to(root.resolve()).as_posix() if t != root.resolve() else "." for t in targets],
                  "results": self.paths.rel(job_dir), "excluded": held if held and not req.get("include_quarantined") else [],
                  "app": req.get("app"), "results_file": run_map(ROBOT).get("results"),
                  "results_format": run_map(ROBOT).get("format")}
        title = f"{'Dry run' if mode == 'dry' else 'Run'} {fw['name']}: " + ", ".join(params["suites"][:3]) + \
            (f" (+{len(params['suites']) - 3})" if len(params["suites"]) > 3 else "")
        return argv, str(root), {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}, params, title

    def job_dir(self):
        """A suite run's results folder, under the request's project's (SEC-50: data/by_project/<project>/suite_runs)."""
        base = self.records.folder("suite_runs")
        base.mkdir(parents=True, exist_ok=True)
        for tried in range(1000):   # two callers in the same second never share a folder: only the one that makes it owns it
            # named from its time; a second one in the same second takes the time to the millisecond (never a counter)
            d = base / (words().finer_time() if tried else time.strftime("%Y%m%d-%H%M%S"))
            try:
                d.mkdir(exist_ok=False)
                return d
            except FileExistsError:
                time.sleep(0.001)
        raise RuntimeError("too many suite runs in one second")


# ============================================================
# Playwright frameworks
# ============================================================

def _test_dir(config):
    """The folder a playwright.config's tests are in (its testDir, else its own folder)."""
    match = PW_TEST_DIR.search(config.read_text(encoding="utf-8", errors="replace"))
    folder = (config.parent / match.group(2)).resolve() if match else config.parent.resolve()
    return folder if folder.is_dir() else config.parent.resolve()


def playwright_configs(root, names=None):
    """The framework's playwright.config and those of its test projects below it (Apps/<app>/<generated folder>)."""
    root = Path(root).resolve()
    found = [playwright_config(root, names)] if playwright_config(root, names) else []
    for folder, subdirs, files in os.walk(root):
        subdirs[:] = sorted(d for d in subdirs if d.lower() not in SKIP and not d.startswith("."))
        if Path(folder).resolve() != root:
            own = playwright_config(folder, names)
            if own:
                found.append(own)
    return found


def playwright_suites(root):
    """[{file, folder, tests}] of a Playwright framework: the spec files below each config's testDir and the
    titles of their tests, read from the files (nothing is run)."""
    root = Path(root).resolve()
    out, seen = [], set()
    for config in playwright_configs(root) or [root / PW_CONFIGS[0]]:
        base = _test_dir(config) if config.is_file() else root
        for folder, subdirs, files in os.walk(base):
            subdirs[:] = sorted(d for d in subdirs if d.lower() not in SKIP and not d.startswith("."))
            for f in sorted(files):
                path = (Path(folder) / f).resolve()
                if not PW_SPEC.fullmatch(f) or path in seen:
                    continue
                seen.add(path)
                rel = path.relative_to(root).as_posix()
                try:
                    from e2e.playwright import test_titles       # the one reading of a spec's tests (NEW-254)
                    tests = test_titles(path.read_text(encoding="utf-8", errors="replace"))
                    out.append({"file": rel, "folder": str(Path(rel).parent.as_posix()), "tests": tests})
                except OSError as exc:
                    out.append({"file": rel, "folder": str(Path(rel).parent.as_posix()), "tests": [],
                                "error": str(exc)[:200]})
    return sorted((s for s in out if s["tests"] or s.get("error")), key=lambda s: s["file"])


def nearest_config(target, root, names=None):
    """The playwright.config of the folder a spec or folder is in, or of its nearest parent up to the root."""
    root = Path(root).resolve()
    folder = Path(target).resolve()
    folder = folder if folder.is_dir() or not folder.suffix else folder.parent
    while True:
        own = playwright_config(folder, names)
        if own or folder == root or root not in folder.parents:
            return own or playwright_config(root, names)
        folder = folder.parent


def resolvable(package, folder, root):
    """True when node finds the package from the folder (its node_modules or a parent's, up to the root)."""
    root, folder = Path(root).resolve(), Path(folder).resolve()
    while True:
        if (folder / "node_modules" / package / "package.json").is_file():
            return True
        if folder == root or root not in folder.parents:
            return False
        folder = folder.parent


def missing_packages(root, folder=None, packages=GENERATED_PACKAGES):
    """The packages the generated tests need that node does not find from their folder (default: the root)."""
    return [p for p in packages if not resolvable(p, folder or root, root)]


def playwright_cli(folder, root):
    """The Playwright Test command line node finds from the folder: its own or a parent's, up to the root."""
    root, folder = Path(root).resolve(), Path(folder).resolve()
    while True:
        if (folder / PW_CLI).is_file():
            return folder / PW_CLI
        if folder == root or root not in folder.parents:
            return root / PW_CLI
        folder = folder.parent


FILTER_KEYS = ("test", "test_exact", "include", "exclude", "argumentfile", "dryrun", "include_quarantined", "QE_BROWSER", "QE_ENV")


def kept_filters(req):
    """The filters of a suite run request that a run of the same request needs again, kept in the job's params:
    its test names, tags, argument file, browser and environment, and its variables - the ones whose name does not
    look like a secret are kept."""
    from qeip.schema import SECRET_KEY
    kept = {k: req[k] for k in FILTER_KEYS if req.get(k) not in (None, "", [], False)}
    variables = [v for v in req.get("variables") or [] if isinstance(v, str) and not SECRET_KEY.search(v.split(":", 1)[0])]
    if variables:
        kept["variables"] = variables
    return kept


def hidden_variables(req):
    """How many of the request's variables kept_filters leaves out (their name looks like a secret)."""
    from qeip.schema import SECRET_KEY
    return sum(1 for v in req.get("variables") or [] if isinstance(v, str) and SECRET_KEY.search(v.split(":", 1)[0]))


def _plain_text(value, limit=300):
    return isinstance(value, str) and value.strip() and "\n" not in value and len(value) <= limit


def _node_address(spec, pick, root, targets=()):
    """The pytest node id of a pick as the map's template says ("{path}::{name}"): the file's path from the framework
    root, then the class and test name (a parametrize suffix kept as written). ValueError(plain words) when the pick
    cannot be one: no known file, or a value that is not a path inside the root (and, with targets, inside one of
    them: the suites the run was asked for) and a test name."""
    path, name = str(pick.get("path") or "").replace("\\", "/"), pick["name"].strip()
    if not path:
        raise LookupError("the file it is in is not known, so it cannot be picked by its exact name")
    head, bracket, params = name.partition("[")      # the class separator applies before a parametrize suffix only
    parts = head.split(spec["separator"]) if spec.get("separator") else [head]
    name = (spec.get("join") or "::").join(part.strip() for part in parts) + bracket + params
    folder = Path(root).resolve() if root else None
    if (not folder or path.startswith(("/", "-")) or re.match(r"[A-Za-z]:", path) or ".." in path.split("/") or
            not (folder / path).resolve().is_relative_to(folder)):
        raise ValueError("it is not a file inside the framework")
    if not (folder / path).is_file():
        raise ValueError("file no longer exists")
    if targets and not any((folder / path).resolve().is_relative_to(Path(t).resolve()) for t in targets):
        raise ValueError("it is not in the suites this run was asked for")
    if name.startswith("-") or not all(part.strip() for part in parts):
        raise ValueError("it is not a test name")
    return re.sub(r"\{(name|path)\}", lambda m: {"name": name, "path": path}[m.group(1)], spec["template"])


def quarantined_addresses(run, root, held, framework):
    """({quarantine id: node id}, [{id, why}]) of the quarantined tests ("<framework>:<file>::<title path>") of this
    framework: those pytest can name, by the same address rule as a pick's (_node_address), and those it cannot,
    each with the reason (never silently left out)."""
    spec, found, failed = run.get("exact_name") or {}, {}, []
    for q in held:
        file, sep, title = q[len(framework) + 1:].partition("::")
        try:
            if not sep or spec.get("style") != "node_id":
                raise ValueError("pytest cannot name this test")
            found[q] = _node_address(spec, {"name": title, "path": file}, root)
        except (LookupError, ValueError) as why:
            failed.append({"id": q, "why": str(why)})
    return found, failed


def exact_patterns(run, picks, errors, root=None, refused=None, blocked=(), targets=()):
    """The filters that pick each of these tests by its whole name, as the framework's map says (run.exact_name:
    style glob, regex, or node_id - pytest's own test address, which needs the framework's root). picks: [{name, file,
    path, project}] (rerun.failed_tests) or bare names. A framework whose map says nothing, or a template that needs
    the test's file when it is not known, cannot pick by exact name: a plain error, never a looser match. refused: a
    list that, when given, takes such a test (as {name, why}) instead of failing the others, and a node_id pick that is
    in blocked (quarantined addresses or files) as "quarantined"."""
    spec = run.get("exact_name") or {}
    out = []
    for pick in picks or []:
        pick = pick if isinstance(pick, dict) else {"name": pick}
        name, file, project = pick.get("name"), pick.get("file"), pick.get("project")
        if not _plain_text(name) or not all(v is None or _plain_text(v) for v in (file, project, pick.get("path"))):
            errors["test_exact"] = f"{name!r} is not a test name"
        elif not spec.get("style"):
            errors["test_exact"] = "this framework's tests cannot be picked by their exact name"
        elif spec["style"] == "node_id":
            try:
                address = _node_address(spec, pick, root, targets)
                if refused is not None and (address in blocked or str(pick.get("path")).replace("\\", "/") in blocked):
                    refused.append({"name": name, "why": "quarantined"})
                else:
                    out.append(address)
            except LookupError as why:
                if refused is None:
                    errors["test_exact"] = f"{name!r}: {why}"
                else:
                    refused.append({"name": name, "why": str(why)})
            except ValueError as why:
                errors["test_exact"] = f"{name!r}: {why}"
        elif spec["style"] == "glob":
            out.append(re.sub(r"[^\w:.\- ]", spec.get("single") or "?", name.strip()))
        elif not file and "{file}" in spec["template"]:
            errors["test_exact"] = f"{name!r}: the file it is in is not known, so it cannot be picked by its exact name"
        else:
            parts = name.split(spec["separator"]) if spec.get("separator") else [name]
            values = {"name": (spec.get("join") or " ").join(re.escape(part.strip()) for part in parts),
                      "file": re.escape(file or ""), "project": re.escape(project or "")}
            template = spec["in_project"] if project and spec.get("in_project") else spec["template"]
            out.append(re.sub(r"\{(name|file|project)\}", lambda m: values[m.group(1)], template))
    return out


def _glob_regex(pattern):
    """A Robot-style name pattern (* and ?) as a regular expression."""
    return re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".")


def _tag(tag):
    return re.escape(tag if tag.startswith("@") else "@" + tag)


def pytest_command(fw, run, req, job_dir, targets, errors, quarantined, results, steps=False):
    """(argv, cwd, env, params, title) of a pytest-playwright run (a map whose run.command is pytest): the
    framework's own Python runs pytest on the spec files, results in junit XML. It has no execution report (the
    map names no reporter) and no tag selection."""
    root = Path(fw["root"]).resolve()
    left_out = [str(t) for t in req.get("_left_out") or []]          # the API tag VALIQE itself leaves out (a marker)
    for key in ("argumentfile", "include", "exclude"):
        values = [v for v in (req.get(key) or []) if not (key == "exclude" and v in left_out)]
        if values or (key == "argumentfile" and req.get(key)):
            errors[key] = "a Python Playwright framework cannot select by tag or argument file; pick tests by name"
    names = []
    for v in req.get("test") or []:
        if not isinstance(v, str) or not TAG.fullmatch(v):
            errors["test"] = f"{v!r} is not a valid value"
        else:
            names.append(v)
    held = [q for q in quarantined if q.startswith(f"{fw['name']}:")]
    by_name = held_specs(root, quarantined)       # quarantined by the test case's name: its published file
    excluded = held + by_name if (held or by_name) and not req.get("include_quarantined") else []
    held_nodes, not_applied = quarantined_addresses(run, root, [q for q in excluded if q in held], fw["name"])
    excluded = [q for q in excluded if q in by_name or q in held_nodes]       # only what is really left out
    refused = []        # picked tests left out (no known file, quarantined): the others run; said with the run
    addresses = exact_patterns(run, req.get("test_exact"), errors, root, refused,
                               set(held_nodes.values()) | {q for q in excluded if q in by_name}, targets)
    if req.get("test_exact") and not addresses and not errors:
        errors["test_exact"] = "; ".join(f"{r['name']!r}: {r['why']}" for r in refused) or "no test to run"
    env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", typed_secrets_variable(): str(job_dir)}
    for v in req.get("variables") or []:
        if not isinstance(v, str) or not VAR.fullmatch(v):
            errors["variables"] = f"{v!r}: use NAME:value"
        else:
            key, value = v.split(":", 1)
            env[key] = value
    for key in ("QE_BROWSER", "QE_ENV"):
        if req.get(key):
            env[key] = str(req[key])
    if errors:
        raise ValueError(errors)
    mode = "dry" if req.get("dryrun") else "live"
    argv = [fw["python"], "-m", "pytest", f"--junitxml={Path(job_dir) / run.get('results', 'results.xml')}"]
    recorder = run.get("steps") or {}
    steps_file = None
    if steps and recorder and mode == "live":      # DEC-24: the step recorder, loaded by this run only (no install)
        steps_file = recorder.get("output") or "steps.json"
        argv += [str(a).format(module=recorder.get("module"), output=Path(job_dir) / steps_file)
                 for a in recorder.get("args") or ()]
        folder = str(AGENT_DIR / (recorder.get("folder") or ""))
        env["PYTHONPATH"] = os.pathsep.join(p for p in (folder, env.get("PYTHONPATH") or os.environ.get("PYTHONPATH")) if p)   # the run's own kept
    exact_out = sorted(set(held_nodes.values()))
    plugin = run.get("deselect") or {}
    if exact_out and plugin:      # the quarantine, exactly: pytest's --deselect would match by the start of the id
        listing = Path(job_dir) / (plugin.get("file") or "deselect.txt")
        Path(job_dir).mkdir(parents=True, exist_ok=True)
        listing.write_text("\n".join(exact_out) + "\n", encoding="utf-8")
        argv += [str(a).format(module=plugin.get("module"), file=listing) for a in plugin.get("args") or ()]
        folder = str(AGENT_DIR / (plugin.get("folder") or ""))
        env["PYTHONPATH"] = os.pathsep.join(p for p in (folder, env.get("PYTHONPATH") or os.environ.get("PYTHONPATH")) if p)
    config = nearest_config(targets[0], root, run.get("configs")) if targets else None
    if config:
        argv += [run.get("config_flag") or "-c", str(config)]
    if names:
        argv += ["-k", " or ".join(names)]
    if left_out:        # a mark is an identifier: the tag the way the generator writes it
        argv += ["-m", " and ".join("not " + re.sub(r"\W+", "_", t).strip("_").lower() for t in left_out)]
    for rel in [q for q in excluded if q in by_name]:
        argv += ["--deselect", rel]
    if mode == "dry":
        argv += [str(a) for a in run.get("dry_args") or ()]       # the map's dry-run options (run.dry_args)
    rels = [t.relative_to(root).as_posix() if t != root else "." for t in targets]
    argv += addresses or [r for r in rels if r != "."]       # pytest's own test addresses pick the tests, not the suites
    params = {"framework": fw["name"], "kind": PLAYWRIGHT, "root": fw["root"], "mode": mode, "suites": rels,
              "results": results, "excluded": excluded, "app": req.get("app"),
              "results_file": run.get("results") or PW_REPORT, "results_format": ("pytest-collect" if mode == "dry" else run.get("format") or "playwright-json")}
    if steps_file:
        params["steps_file"] = steps_file
    if refused:
        params["not_rerun"] = refused
    if not_applied:
        params["quarantine_not_applied"] = not_applied
    if config and config.parent.resolve() != root:      # pytest's rootdir: the folder of the config the command named
        params["rootdir"] = config.parent.resolve().relative_to(root).as_posix()
    title = (f"{'Dry run' if mode == 'dry' else 'Run'} {fw['name']}: " + ", ".join(rels[:3]) +
             (f" (+{len(rels) - 3})" if len(rels) > 3 else ""))
    return argv, str(root), env, params, title


# the argv builders of a run map's "command" other than node's Playwright Test (playwright_command): code a runner needs,
# chosen by the map's own value, never by the framework's name (NEW-194)
RUN_BUILDERS = {"pytest": pytest_command}


def playwright_command(fw, req, job_dir, targets, errors, quarantined, results, steps=False):
    """(argv, cwd, env, params, title) of a Playwright run, validated (Frameworks.run_command). The specs of one
    test project at a time: the config nearest them (the framework's own, or Apps/<app>/playwright-ts's)."""
    root = Path(fw["root"]).resolve()
    run = run_map(fw.get("target"))
    names = run.get("configs") or None
    builder = RUN_BUILDERS.get(run.get("command"))       # the map's runner command (NEW-194): pytest's own argv
    if builder is not None:
        return builder(fw, run, req, job_dir, targets, errors, quarantined, results, steps)
    configs = {nearest_config(t, root, names) for t in targets} or {playwright_config(root, names)}
    if len(configs) > 1:
        errors["suites"] = "pick specs of one Playwright project at a time (" + \
            ", ".join(sorted(c.parent.relative_to(root).as_posix() or "." for c in configs if c)) + ")"
    config = next(iter(configs)) if len(configs) == 1 else playwright_config(root, names)
    cli = playwright_cli(config.parent if config else root, root)
    node = node_exe()
    if not node:
        errors["framework"] = "Node.js is not installed on the platform's machine (node is not on PATH)"
    if not cli.is_file():
        errors["framework"] = "run npm install in the framework first (node_modules/@playwright/test is missing)"
    if req.get("argumentfile"):
        errors["argumentfile"] = "a Playwright framework has no argument files"
    names, tags, skip = [], [], []
    for key, out, convert in (("test", names, _glob_regex), ("include", tags, _tag), ("exclude", skip, _tag)):
        for v in req.get(key) or []:
            if not isinstance(v, str) or not TAG.fullmatch(v):
                errors[key] = f"{v!r} is not a valid value"
            else:
                out.append(convert(v))
    names += exact_patterns(run, req.get("test_exact"), errors)
    env = {typed_secrets_variable(): str(job_dir), "FORCE_COLOR": "0", "PLAYWRIGHT_JSON_OUTPUT_NAME": str(Path(job_dir) / (run.get("results") or PW_REPORT)),
           "PLAYWRIGHT_HTML_OUTPUT_DIR": str(Path(job_dir) / "html"), "PLAYWRIGHT_HTML_OPEN": "never"}
    for v in req.get("variables") or []:
        if not isinstance(v, str) or not VAR.fullmatch(v):
            errors["variables"] = f"{v!r}: use NAME:value"
        else:
            key, value = v.split(":", 1)
            env[key] = value
    for key in ("QE_BROWSER", "QE_ENV"):        # the generated tests' browser and environment (webCommon.ts)
        if req.get(key):
            env[key] = str(req[key])
    if errors:
        raise ValueError(errors)
    mode = "dry" if req.get("dryrun") else "live"
    reporter = execution_reporter(fw.get("target"))
    if mode == "live" and reporter and reporter.is_file():
        env["EXECUTION_REPORT_DIR"] = str(Path(job_dir) / EXECUTION_FOLDER)
    held = [q for q in quarantined if q.startswith(f"{fw['name']}:")]
    by_name = held_specs(root, quarantined)       # quarantined by the test case's name: its published file
    excluded = held + by_name if (held or by_name) and not req.get("include_quarantined") else []
    # a quarantined test: "<framework>:<spec file>::<title path>" (playwright_results.test_id), or its test case's
    # name: the file Playwright lists it under (the file name is in the test's title path, which --grep matches)
    skip += [re.escape(q.split("::", 1)[1]) for q in excluded if "::" in q]
    # the whole file name only: after the start, a folder separator or a space, before a space or the end (boots.spec.ts
    # holds that file, never buy_boots.spec.ts)
    skip += [r"(?:^|[\\/ ])" + re.escape(Path(q).name) + r"(?= |$)" for q in excluded if q in by_name]
    reporters = "list,json,html" + (f",{reporter}" if "EXECUTION_REPORT_DIR" in env else "")
    argv = [node, str(cli), "test", f"--reporter={reporters}", "--output", str(Path(job_dir) / "artifacts")]
    if config:
        argv += [run.get("config_flag") or "--config", str(config)]
    groups = [g for g in (names, tags) if g]
    if groups:
        # each group must match: one of the test names, and one of the tags
        argv += ["--grep", "".join(f"(?=.*(?:{'|'.join(g)}))" for g in groups)]
    if skip:
        argv += ["--grep-invert", "|".join(skip)]
    if mode == "dry":
        argv.append("--list")
    rels = [t.relative_to(root).as_posix() if t != root else "." for t in targets]
    # a file or folder of the framework narrows the run; the top folder: every spec
    argv += [r for r in rels if r != "."]
    params = {"framework": fw["name"], "kind": PLAYWRIGHT, "root": fw["root"], "mode": mode, "suites": rels,
              "results": results, "excluded": excluded, "app": req.get("app"),
              "results_file": run.get("results") or PW_REPORT, "results_format": run.get("format") or "playwright-json"}
    title = f"{'Dry run' if mode == 'dry' else 'Run'} {fw['name']}: " + ", ".join(rels[:3]) + \
        (f" (+{len(rels) - 3})" if len(rels) > 3 else "")
    return argv, str(root), env, params, title


def selfheal_loading():
    """agent/src/selfheal_loading.py (standard library only), loaded once by its path: how selfheal is loaded into a run,
    declared once in each framework map's runtime.selfheal and read by every loader (the build's runs, Run tests,
    Scenario Builder runs)."""
    return agent_source.load("selfheal_loading", "qeip_selfheal_loading")


def playwright_selfheal(argv, env, params, heal, job_dir, heal_env, state=None, target="playwright-ts"):
    """
    A script run with the standalone selfheal (commands.selfheal: a Run job's, never a build's), loaded as the
    framework's map says (target: its runtime.selfheal, selfheal_loading.script_options - the same loader as the
    build's runs): a locator that no longer matches is healed while the test runs, one report for the run, with the
    records in <job>/selfheal-output; state: the folder it keeps what it learns in (commands.selfheal_state),
    recorded so a decision on its proposals uses the same one. A dry run (--list) opens no page. Not loaded:
    params["selfheal"] = {"off": why}.
    """
    if params.get("mode") != "live":
        return argv, env, dict(params, selfheal={"off": "a dry run opens no page"})
    loading = selfheal_loading()
    output = Path(job_dir) / "selfheal-output"
    run, run_env, off = loading.script_options(loading.spec_of(target), heal["folder"], argv, {**env, **heal_env},
                                               output, heal["python"], modules=False)
    if off:
        return argv, env, dict(params, selfheal={"off": off})
    return run, run_env, dict(params, selfheal={"output": (Path(params["results"]) / "selfheal-output").as_posix(),
                                                "adapter": "playwright",
                                                **({"state": str(state)} if state else {})})


def planned_run(frameworks, fw_name, app, tests, req, job_dir, quarantined=()):
    """(argv, cwd, env, params, title) of the Playwright run after a build into a Playwright framework: the
    build's tests as written into Apps/<app>/<the map's folder>/tests (each file the map's test pattern; all: the
    folder), run as the framework's map says (node Playwright Test, or pytest), by the record's target."""
    target = frameworks.get(fw_name).get("target")
    folder = f"Apps/{app}/{generated_folder(target)}"
    home = frameworks.get(fw_name).get("root")
    app_root = Path(home) / "Apps" / str(app) if home else None
    suites = ([f"{folder}/tests"] if tests in (None, "all") else
              [f"{folder}/{generated_test(target, t, app_root)}" for t in tests])
    run_req = {"framework": fw_name, "suites": suites, "dryrun": req.get("mode") == "dry", "app": req.get("app"),
               "QE_BROWSER": req.get("browser") or "headless", "QE_ENV": req.get("env")}
    # the build writes its own config there: the run uses it, and the framework's own runner
    argv, cwd, env, params, title = frameworks.run_command(run_req, job_dir, quarantined, planned=True)
    flag = run_map(target).get("config_flag")            # how the map's runner is told its config (NEW-194)
    own = run_map(target).get("config")
    if flag and flag in argv and own:
        argv[argv.index(flag) + 1] = str(Path(frameworks.get(fw_name)["root"]).resolve() / folder / own)
    return argv, cwd, env, params, title
