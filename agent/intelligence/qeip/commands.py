"""
Commands: the exact command lines of crawl, sign-in, build and run jobs.

Commands are built only from validated parameters (never from text typed in
the UI) and agent configuration (agent_config.py, routes cli / env). Request
values override the agent configuration for that one job.

    crawl    crawler.py --config <cfg> [--site] [--page P] [--identity I] --out <dir> ...
    sign-in  crawler.py --config <cfg> --sign-in I [--headed]
    build    orchestrator.py [--test-case F | --tests-dir D] --run none ...
    run      orchestrator.py [--test-case F] --start-at run --run live|dry ...
             (a Run job: with the standalone selfheal, QE_SELFHEAL - see selfheal())

Usage:
    cb = CommandBuilder(paths, agent_config, apps, settings)
    jobs = cb.build({"tests": "all"})       # [(title, argv, env, params)]
"""

import os
import re
import time
from pathlib import Path

from e2e import agent_source
from qeip import schema
from qeip.name_words import words
from qeip.agent_config import BUILD_STEPS, step_last_stage
from qeip.jobs import python_exe

SELFHEAL_STATE = "selfheal_state"                 # data/selfheal_state/<project>/<framework>: what selfheal learns (DEC-35)
NO_PROJECT = "_no-project"                        # selfheal_state bucket for a run with no project and no application
NOT_TICKED = "not ticked for this run"              # the off reason of a run whose Self-healing tick was unticked
SELFHEAL_STATE_ENV = "SELFHEAL_STATE_DIR"         # selfheal reads it (its config.apply_state_dir)


TEST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-. ]{0,127}")


# ============================================================
# Request fields (validated before a command is built)
# ============================================================

CRAWL_FIELDS = [
    {"key": "app", "type": "str", "required": True},
    {"key": "env", "type": "str"},
    {"key": "mode", "type": "enum", "choices": ["site", "pages", "page"]},
    {"key": "page", "type": "str", "pattern": r"[\w\-. ]{1,128}", "pattern_help": "a page or journey name"},
    {"key": "identity", "type": "str", "pattern": r"[\w\-.]{0,64}", "pattern_help": "an identity name"},
]


URL_FIELD = {"key": "url", "type": "str", "required": True, "pattern": r"https?://[^\s\"'<>]{1,2000}",
             "pattern_help": "an http(s) address"}


def _check(specs, req):
    errors, clean = {}, {}
    for spec in specs:
        if spec["key"] not in req or req[spec["key"]] in (None, ""):
            if spec.get("required"):
                errors[spec["key"]] = "a value is required"
            continue
        v, err = schema.validate(spec, req[spec["key"]])
        if err:
            errors[spec["key"]] = err
        else:
            clean[spec["key"]] = v
    return clean, errors


def _overrides(agent_cfg, agent_id, req):
    """Agent configuration with this request's values on top, validated."""
    from qeip.agent_config import AGENT_BY_ID
    values = agent_cfg.effective(agent_id)
    specs = {p["key"]: p for p in AGENT_BY_ID[agent_id]["params"] if p["route"] in ("cli", "env")}
    errors = {}
    for key, value in (req or {}).items():
        if key in specs and value not in (None, ""):
            v, err = schema.validate(specs[key], value)
            if err:
                errors[key] = err
            else:
                values[key] = v
    return values, errors


# ============================================================
# The orchestrator's test finder
# ============================================================

# The one loader of a module of agent/src lives in e2e.agent_source (NEW-280); the pipeline callers read it as this name:
# loaded once, and again whenever its file changes.
def load_pipeline_module(file_path):
    return agent_source.load(file_path, reload=True)


_forget_neighbours = agent_source.forget_neighbours


def _folder_stamp(root):
    """What find_test_cases reads, as (file, modified, size) of every *.json and */*.json under root."""
    stamp = []
    for pattern in ("*.json", "*/*.json"):
        for path in root.glob(pattern):
            try:
                st = path.stat()
            except OSError:
                continue
            stamp.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(sorted(stamp))


def load_find_test_cases(src_dir):
    """The pipeline's find_test_cases (test_case_format.py: the one the orchestrator's batch uses). Never the
    orchestrator itself: loading it imports the whole pipeline (seconds in a new process, and under the one module
    lock every other loader waits on) - the first list of tests after a restart held the map for a minute (NEW-198)."""
    module = load_pipeline_module(Path(src_dir) / "test_case_format.py")
    finder = getattr(module, "find_test_cases", None)
    if not callable(finder):
        raise AttributeError("test_case_format.py has no find_test_cases")
    return finder


# What a build or run job started with no framework chosen says: the pipeline's own sentence (framework_choice.py).
NO_FRAMEWORK = load_pipeline_module(Path(__file__).resolve().parents[2] / "src" / "framework_choice.py").NO_FRAMEWORK


def framework_app(setting, app):
    """The application a build or run publishes into (its --framework APP) and the learning store keeps its records
    under: the Framework application setting, else the application. The one rule (_chosen_framework, job_app)."""
    return str(setting or app or "").strip()


def job_app(job):
    """The application a build or run job was given (framework_app, kept in its params); a job from before that was
    kept: the rule over the settings it ran with."""
    params = (job or {}).get("params") or {}
    return str(params.get("framework_app") or "").strip() or framework_app(
        (params.get("options") or {}).get("framework"), (job or {}).get("app"))


# ============================================================
# Builder
# ============================================================

class CommandBuilder:
    def __init__(self, paths, agent_cfg, apps, settings):
        self.paths = paths
        self.agent_cfg = agent_cfg
        self.apps = apps
        self.settings = settings
        self._editor = None                 # (selfheal.folder as set, the editor service): selfheal_editor()
        self.python = python_exe(paths.repo)
        self.owner_hook = None       # platform.py: Projects.legacy_owner - the project that owns an application
        self.type_fixes = None       # platform.py: AppData.type_fixes - a build reads a crawl's corrected page types (NEW-217)

    # ---------------- tests ----------------

    def tests_dir(self):
        """The request's project's own workspace's test cases, else Settings > paths.tests_dir."""
        return self._folder_setting("paths.tests_dir", "agent/input/test_cases", self.paths.tests_dir)

    def scans_dir(self):
        return self._folder_setting("paths.scans_dir", "agent/input/pages", self.paths.scans_dir)

    def _folder_setting(self, key, shipped, workspace_folder):
        """A project's own workspace folder; else the folder the setting names; a setting still at its shipped value
        means the installation's workspace (the installation home's when one is in use, else agent/)."""
        value = self.settings.get(key)
        if self.paths.own_workspace() or not value or str(value).replace("\\", "/") == shipped:
            return workspace_folder
        return self.paths.resolve(value)

    def test_cases(self):
        """[{name, file}] - the pipeline's own find_test_cases, so the platform lists
        exactly the tests a batch build takes. Its errors: test_case_errors(). Listed again only
        when a file it looks at changed (ARC-07: many screens ask on every request)."""
        root = self.tests_dir()
        if not root.is_dir():
            self._test_errors = []
            return []
        try:
            finder = load_find_test_cases(self.paths.src)
        except Exception as exc:   # a broken or older orchestrator must not take the platform down
            self._test_errors = [f"cannot list test cases with find_test_cases: {exc}"]
            self.__dict__.setdefault("_listed", {}).pop(str(root), None)     # its error, not an old list's
            return []
        stamp = (id(finder), _folder_stamp(root))
        cache = self.__dict__.setdefault("_listed", {})
        hit = cache.get(str(root))
        if hit is None or hit[0] != stamp:
            try:
                found, errors = finder(root)
            except Exception as exc:
                found, errors = [], [f"cannot list test cases with find_test_cases: {exc}"]
            hit = cache[str(root)] = (stamp, list(found), list(errors))
        self._test_errors = list(hit[2])
        return [{"name": name, "file": Path(path)} for name, path in hit[1]]

    def test_case_errors(self):
        """Errors of the request's tests folder (two tests of one name, ...): its own, never those another
        request's folder had (BUG-26)."""
        self.test_cases()
        hit = self.__dict__.get("_listed", {}).get(str(self.tests_dir()))
        return list(hit[2]) if hit else list(getattr(self, "_test_errors", []))

    def _pick(self, tests):
        """'all' -> None (batch); list of names -> their files."""
        if tests in (None, "all"):
            return None
        if not isinstance(tests, list) or not tests:
            raise ValueError({"tests": "'all' or a list of test names"})
        known = {t["name"]: t for t in self.test_cases()}
        picked, errors = [], []
        for name in tests:
            if not isinstance(name, str) or name not in known:
                errors.append(str(name))
            else:
                picked.append(known[name])
        if errors:
            raise ValueError({"tests": f"unknown tests: {', '.join(errors)}"})
        return picked

    def _overrides_env(self):
        """QE_AGENT_OVERRIDES for a job when agent constants are overridden (agent_config.py)."""
        path = self.agent_cfg.write_overrides_file()
        return {"QE_AGENT_OVERRIDES": str(path)} if path else {}

    def _python_env(self):
        """QE_PROJECT_PYTHON: the project's own Python for Python test runs (setting run.python, per project), read
        by run_stage; without it the run looks for a venv in the framework folder (BUG-114)."""
        value = str(self.settings.get("run.python") or "").strip()
        return {"QE_PROJECT_PYTHON": value} if value else {}

    def _framework_root(self, req):
        """The framework a job works in: the one the request names (api.publish_target: framework_root), else
        the active one (Settings > Frameworks)."""
        return Path(req.get("framework_root") or self.paths.framework).resolve()

    def _framework_env(self, req):
        """QE_FRAMEWORK_DIR: the job's framework, fixed when the job is queued - a build publishes there, and a
        run runs what is there, never agent/framework.json's framework."""
        root = self._framework_root(req)
        cached = (Path(self.paths.data) / "frameworks").resolve()
        if root == cached or cached in root.parents:      # R3: the server's copy of a git framework is only read
            raise ValueError({"framework": "this framework is kept in git: the server only reads it and never writes "
                                           "generated tests into its copy. Generated tests go into your own copy of the "
                                           "framework (not available yet), or build into a framework folder instead."})
        return {"QE_FRAMEWORK_DIR": str(root)}

    def _orchestrator(self):
        return [self.python, str(self.paths.src / "orchestrator.py")]

    # ---------------- crawl ----------------

    def crawl(self, req):
        clean, errors = _check(CRAWL_FIELDS, req)
        values, more = _overrides(self.agent_cfg, "crawler", req)
        errors.update(more)
        if clean.get("mode") == "page" and not clean.get("page"):
            errors["page"] = "name the page or journey to crawl"
        if errors:
            raise ValueError(errors)
        app = clean["app"]
        env = clean.get("env") or "default"
        if clean.get("identity"):
            self._identity(app, clean["identity"])
        cfg = self.apps.environment_config(app, env)
        out_name = app if env == "default" else f"{app}_{env}"
        if clean.get("identity"):
            out_name += f"_{clean['identity']}"
        out_dir = self.paths.crawl_out / out_name
        argv = [self.python, str(self.paths.src / "crawler.py"), "--config", str(cfg),
                "--out", str(out_dir)]
        mode = clean.get("mode") or "site"
        if mode == "site":
            argv.append("--site")
        if mode == "page":
            argv += ["--page", clean["page"]]
        if clean.get("identity"):
            argv += ["--identity", clean["identity"]]
        if values.get("workers"):
            argv += ["--workers", str(values["workers"])]
        if values.get("max_hours"):
            argv += ["--max-hours", str(values["max_hours"])]
        if values.get("rounds") and mode == "site":
            argv += ["--rounds", str(values["rounds"])]
        # This run's page limits; the application's crawl config is not changed.
        if values.get("max_depth") is not None:
            argv += ["--max-depth", str(values["max_depth"])]
        if values.get("max_minutes_per_page") is not None:
            argv += ["--max-minutes-per-page", f"{values['max_minutes_per_page']:g}"]
        if values.get("max_states_per_page") is not None:
            argv += ["--max-states-per-page", str(values["max_states_per_page"])]
        if values.get("quiet"):
            argv.append("--quiet")
        if values.get("headed"):
            argv.append("--headed")
        title = f"Crawl {app} ({env}, {mode}{' ' + clean['page'] if mode == 'page' else ''})"
        params = {"app": app, "env": env, "mode": mode, "page": clean.get("page"),
                  "identity": clean.get("identity"), "out": self.paths.rel(out_dir),
                  "config": self.paths.rel(cfg), "options": values}
        return [(title, argv, {}, params)]

    def _identity(self, app, name):
        """The sign-in identity a crawl or a sign-in names (NEW-326): one of the application's own, so a name from
        another application (another project's included) is refused; the application itself is the request's project's
        (the request check, routes/access.py). The identity's entry (apps.identities); ValueError otherwise."""
        ident = next((i for i in self.apps.identities(app)["identities"] if i["name"] == name), None)
        if ident is None:
            raise ValueError({"identity": f"{app} has no identity {name!r}"})
        return ident

    # ---------------- one page: scan, re-crawl (4.3.8); recorder (4.3.7) ----------------

    def _app_env(self, req, extra=()):
        clean, errors = _check(CRAWL_FIELDS[:2] + list(extra), req)
        if errors:
            raise ValueError(errors)
        app, env = clean["app"], clean.get("env") or "default"
        return clean, app, env, self.apps.environment_config(app, env)

    def page_scan(self, req, staging):
        """crawler.py --url <url> --scan-only into a staging folder (the scan inbox item)."""
        clean, app, env, cfg = self._app_env(req, [URL_FIELD])
        argv = [self.python, str(self.paths.src / "crawler.py"), "--config", str(cfg), "--out", str(staging),
                "--url", clean["url"], "--name", "page", "--scan-only", "--no-index", "--quiet"]
        return [(f"Scan {clean['url']}", argv, {}, {"app": app, "env": env, "url": clean["url"],
                                                    "staging": self.paths.rel(staging), "config": self.paths.rel(cfg)})]

    def tab_scan(self, req, staging, port, url):
        """tab_scanner.py --scan <tab>: a tab open in the scan browser, as it is, into the staging folder."""
        clean, app, env, cfg = self._app_env(req, [{"key": "tab", "type": "str", "required": True,
                                                    "pattern": r"[A-Za-z0-9\-]{1,64}", "pattern_help": "a tab id"}])
        argv = [self.python, str(self.paths.src / "tab_scanner.py"), "--scan", clean["tab"],
                "--out", str(Path(staging) / "page"), "--port", str(int(port)), "--app", app, "--config", str(cfg)]
        return [(f"Scan tab {url}", argv, {}, {"app": app, "env": env, "url": url, "tab": clean["tab"],
                                               "staging": self.paths.rel(staging), "config": self.paths.rel(cfg)})]

    def crawl_url(self, req, out_dir, keep):
        """crawler.py --url <url> into the crawl output: a page again (history kept), N levels of links."""
        clean, app, env, cfg = self._app_env(req, [URL_FIELD,
            {"key": "depth", "type": "int", "min": 0, "max": 3},
            {"key": "max_pages", "type": "int", "min": 1, "max": 200},
            {"key": "name", "type": "str", "pattern": r"[\w\-.]{1,60}", "pattern_help": "a page folder name"}])
        depth = clean.get("depth") or 0
        argv = [self.python, str(self.paths.src / "crawler.py"), "--config", str(cfg), "--out", str(out_dir),
                "--url", clean["url"], "--depth", str(depth), "--max-pages", str(clean.get("max_pages") or 20),
                "--keep", str(keep), "--quiet"]
        if clean.get("name"):
            argv += ["--name", clean["name"]]
        title = f"Re-crawl {clean['url']}" + (f" ({depth} level{'s' if depth > 1 else ''} of links)" if depth else "")
        return [(title, argv, {}, {"app": app, "env": env, "mode": "url", "url": clean["url"], "depth": depth,
                                   "out": self.paths.rel(out_dir), "config": self.paths.rel(cfg)})]

    def record(self, req, session_dir, recordings_dir, profile_dir, max_minutes):
        """page_recorder.py: a browser window that records (the recorder's capture) and scans each page."""
        clean, app, env, cfg = self._app_env(req, [
            {"key": "scenario", "type": "str", "required": True, "pattern": r"[\w\-. ]{1,80}",
             "pattern_help": "letters, digits, spaces, - _ ."},
            {"key": "description", "type": "str"}, dict(URL_FIELD, required=False)])
        url = clean.get("url") or self.apps.environment(app, env).get("start_url") \
            or self.apps.raw_config(app).get("start_url")
        if not url:
            raise ValueError({"url": f"{app} has no start URL"})
        argv = [self.python, str(self.paths.src / "page_recorder.py"), url, "--scenario", clean["scenario"],
                "--app", app, "--out", str(recordings_dir), "--profile", str(profile_dir),
                "--scans", str(session_dir / "scans"), "--config", str(cfg),
                "--stop-file", str(session_dir / "stop"), "--max-minutes", str(max_minutes)]
        if clean.get("description"):
            argv += ["--description", clean["description"][:300]]
        return [(f"Record {clean['scenario']} ({app}, {env})", argv, {},
                 {"app": app, "env": env, "url": url, "scenario": clean["scenario"],
                  "session": self.paths.rel(session_dir), "recordings": self.paths.rel(recordings_dir)})]

    def sign_in(self, req):
        clean, errors = _check(CRAWL_FIELDS[:2] + [
            {"key": "identity", "type": "str", "required": True, "pattern": r"[\w\-.]{1,64}"}], req)
        if errors:
            raise ValueError(errors)
        app, env = clean["app"], clean.get("env") or "default"
        ident = self._identity(app, clean["identity"])
        cfg = self.apps.environment_config(app, env)
        argv = [self.python, str(self.paths.src / "crawler.py"), "--config", str(cfg),
                "--sign-in", clean["identity"]]
        if ident["manual_sign_in"]:
            argv.append("--headed")
        return [(f"Sign in {app} as {clean['identity']} ({env})", argv, {},
                 {"app": app, "env": env, "identity": clean["identity"],
                  "manual": ident["manual_sign_in"]})]

    # ---------------- build ----------------

    def build(self, req, last_cache_key=None, picked=None):
        """picked: [{name, file}] given by the platform itself (a scenario's step-in-words build, 4.9.3);
        otherwise the request's test names from the tests folder."""
        values, errors = _overrides(self.agent_cfg, "orchestrator", req)
        scans = req.get("scans_dir")
        if scans not in (None, ""):
            if not isinstance(scans, str):
                errors["scans_dir"] = "a folder path"
            else:
                p = self.paths.resolve(scans)
                if not p.is_dir():
                    errors["scans_dir"] = f"folder not found: {scans}"
        if picked is None:
            try:
                picked = self._pick(req.get("tests", "all"))
            except ValueError as exc:
                errors.update(exc.args[0])
                picked = None
        if errors:
            raise ValueError(errors)
        scans_dir = self.paths.resolve(scans) if scans else self.scans_dir()
        cache_key = self.agent_cfg.cache_key()
        fresh = bool(values.get("fresh"))
        fresh_reason = "requested" if fresh else None
        if not fresh and last_cache_key and last_cache_key != cache_key:
            fresh, fresh_reason = True, "agent settings that change model answers were edited"
        start_at, end_at = values.get("start_at") or BUILD_STEPS[0], values.get("end_at") or "run"
        if BUILD_STEPS.index(end_at) < BUILD_STEPS.index(start_at):
            raise ValueError({"end_at": f"ends before it starts ({start_at})"})
        # The build itself stops at publish at the latest; "run" is a run job after it.
        common = ["--run", "none", "--scans-dir", str(scans_dir)]
        if end_at not in ("publish", "run"):
            # A step stops after its last stage (Plan steps, elements and pages: after Assign pages).
            common += ["--stop-after", step_last_stage(end_at)]
        if start_at != BUILD_STEPS[0]:
            common += ["--start-at", start_at]
        if fresh:
            common.append("--fresh")
        if values.get("discard_edits"):
            # publish the generated text only (framework_publisher.py --discard-edits)
            common.append("--discard-edits")
        if values.get("reset_data"):
            # the testers' data files written again from the test case, the old ones kept aside (BUG-104)
            common.append("--reset-data")
        # The project's chosen framework: the tests are written into its Apps/<app>/ in its language (the shared
        # publish engine; the scenario builder reads them back from there). None chosen: the build is refused.
        app, target = self._chosen_framework(req, values.get("framework"), errors, "publish_framework")
        from qeip.frameworks import missing_packages, node_packages
        packages = node_packages(target) if not errors else ()
        if packages:
            # generated tests that read their test data with node packages (the framework map's "detect"
            # node_packages, NEW-194): the framework's folder must hold them. A framework kept in git is built in a
            # fresh copy that holds no installed packages: the server's pulled copy (packages_root) is checked
            checked = Path(req.get("packages_root") or self._framework_root(req))
            missing = missing_packages(checked, packages=packages)
            if missing:
                errors["publish_framework"] = (
                    f"{req.get('publish_framework')} lacks {', '.join(missing)} (the generated tests read their test "
                    f"data with it): run npm install --save-dev {' '.join(missing)} in {checked}")
        if errors:
            raise ValueError(errors)
        common += ["--output-dir", str(self.paths.output), "--framework", app,
                   "--apps-dir", str(self._framework_root(req) / "Apps"), "--framework-targets", target]
        env = self._overrides_env()
        env.update(self._python_env())
        env.update(self._framework_env(req))
        # the page types a person's corrections gave the crawl's pages (NEW-217): read as the map reads them
        env.update(self.type_fixes.env(scans_dir) if self.type_fixes else {})
        params = {"options": values, "scans_dir": self.paths.rel(scans_dir), "scans_from": req.get("scans_from"),
                  "publish_to": env["QE_FRAMEWORK_DIR"], "publish_framework": req.get("publish_framework"),
                  "git_copy": req.get("git_copy"),      # a framework kept in git: the fresh copy this build works in
                  "scans_typed": bool(scans) and not req.get("scans_from"),
                  "fresh": fresh,
                  "agent_overrides": self.agent_cfg.overrides_by_file(),
                  "framework_kind": req.get("framework_kind"),
                  "framework_target": target,
                  "framework_app": app,
                  "fresh_reason": fresh_reason, "cache_key": cache_key, "app": req.get("app"),
                  "env": req.get("env")}
        if picked is None:
            argv = self._orchestrator() + ["--tests-dir", str(self.tests_dir())] + common
            if req.get("other_apps"):
                # the other applications' tests stay out of this application's batch
                argv += ["--exclude"] + list(req["other_apps"])
            if values.get("overlap", 1) > 1:
                argv += ["--overlap", str(values["overlap"])]
            return [("Build all tests", argv, env, dict(params, tests="all"))]
        return [(f"Build {t['name']}", self._orchestrator() + ["--test-case", str(t["file"])] + common,
                 env, dict(params, tests=[t["name"]])) for t in picked]

    # ---------------- run ----------------

    def run(self, req, heal=None, heal_off=None):
        values, errors = _overrides(self.agent_cfg, "runner", req)
        discover = int(values.get("discover") or 0)
        # The run is of the tests the build published into the chosen framework's application: none chosen, none run.
        app, target = self._chosen_framework(
            req, self.agent_cfg.effective("orchestrator").get("framework"), errors, "publish_framework")
        if discover and (values.get("mode") or "live") != "live":
            errors["discover"] = "discovery rounds need a live run"
        if discover and int(values.get("parallel") or 1) > 1:
            errors["discover"] = "discovery rounds run one test at a time: set Parallel to 1"
        try:
            picked = self._pick(req.get("tests", "all"))
        except ValueError as exc:
            errors.update(exc.args[0])
            picked = None
        if errors:
            raise ValueError(errors)
        if picked is None and req.get("none_built"):       # NEW-102: Platform._built_only found none of the tests built
            raise ValueError({"tests": "none of this application's tests is built yet: build them in Builds first"})
        params_extra = {}
        common = ["--start-at", "run", "--run", values.get("mode") or "live",
                  "--headed" if values.get("browser") == "headed" else "--headless",
                  "--run-timeout", str(values.get("run_timeout", 900))]
        if discover:
            common += ["--discover", str(discover)]
            # the Run form's "Respect deny actions" (ticked: a step that sends, deletes ... that already ran
            # stops the rounds; unticked: the rounds repeat the test regardless)
            if req.get("discover_deny") is False:
                common += ["--discover-allow-denied"]
                params_extra = {"discover_deny": False}
        # The chosen framework's application, as the build wrote it (a Playwright framework's rounds run the test's
        # spec itself and capture the page where a step fails; each round's build writes the spec again, as the
        # build does, in the framework's recorded language, RUL-27).
        common += ["--output-dir", str(self.paths.output), "--framework", app,
                   "--apps-dir", str(self._framework_root(req) / "Apps"), "--framework-targets", target]
        # The crawl (the application's latest, as a build's): a test whose last build stopped
        # before Identify pages is routed again, and discovery adds its captures there.
        scans = req.get("scans_dir")
        scans_dir = self.paths.resolve(scans) if isinstance(scans, str) and scans else None
        if scans_dir is not None and scans_dir.is_dir():
            common += ["--scans-dir", str(scans_dir)]
        env = {"QE_BROWSER": values.get("browser") or "headless"}
        env.update(self._overrides_env())
        env.update(self._python_env())
        env.update(self._framework_env(req))
        if req.get("env"):
            env["QE_ENV"] = str(req["env"])
        params = {"options": values, "app": req.get("app"), "env": req.get("env"), "framework_app": app,
                  **params_extra, "framework": env["QE_FRAMEWORK_DIR"], "publish_framework": req.get("publish_framework"),
                  **({"scans_dir": self.paths.rel(scans_dir)} if scans_dir is not None and scans_dir.is_dir() else {})}
        exclude = [n for n in req.get("exclude") or [] if isinstance(n, str) and TEST_NAME.fullmatch(n)]
        # The standalone selfheal (a Run job's, never a build's): the Robot run without discovery rounds, live,
        # one test at a time (a parallel run's pabot processes would share one report).
        if heal_off and not heal:                       # the run goes ahead without it, and its page says why
            params["selfheal"] = {"off": heal_off}
        if heal:
            why = ("discovery rounds heal with the run's own capture" if discover else
                   "a dry run opens no page" if (values.get("mode") or "live") != "live" else
                   "a parallel run (pabot)" if picked is None and values.get("parallel", 1) > 1 else None)
            if why:
                params["selfheal"] = {"off": why}
                heal = None
        if picked is None:
            argv = self._orchestrator() + ["--tests-dir", str(self.tests_dir())] + common
            if exclude or req.get("other_apps"):
                argv += ["--exclude"] + exclude + list(req.get("other_apps") or [])
            if exclude:
                params["excluded"] = exclude
            if values.get("parallel", 1) > 1:
                argv += ["--parallel", str(values["parallel"])]
            return [self._robot_spec(f"Run all tests ({values.get('mode')})", argv, env, dict(params, tests="all"),
                                     heal)]
        return [self._robot_spec(f"Run {t['name']} ({values.get('mode')})",
                                 self._orchestrator() + ["--test-case", str(t["file"])] + common, env,
                                 dict(params, tests=[t["name"]]), heal) for t in picked]

    def _chosen_framework(self, req, setting, errors, field):
        """(application, framework map name) of the project's chosen framework: the application its settings name
        (Framework application, else the project's), the language its record names (a Robot framework: robot).
        None chosen: the plain message in errors[field] and ("", "") - no framework is a default."""
        app = framework_app(setting, req.get("app"))
        kind = req.get("framework_kind")
        from qeip.built_tests import framework_target
        target = framework_target(kind, req.get("framework_target"))
        if not kind or not app or not target:
            errors[field] = NO_FRAMEWORK
            return "", ""
        return app, target

    def framework_app_of(self, app):
        """The application a build of app is given today (framework_app over the orchestrator's settings)."""
        return framework_app(self.agent_cfg.effective("orchestrator").get("framework"), app)

    def _robot_spec(self, title, argv, env, params, heal):
        """(title, argv, env, params) of a run job; with heal (selfheal()): the env the orchestrator turns it on
        by (orchestrator.selfheal_listener) and the job's own folder for its records."""
        if not heal:
            return title, argv, env, params
        folder = self.selfheal_folder()
        state = self.selfheal_state(params.get("publish_framework"), params.get("app"))
        env = dict(env, **self.selfheal_env(heal, state), QE_SELFHEAL=heal["folder"], QE_SELFHEAL_OUTPUT=str(folder))
        return title, argv, env, dict(params, selfheal={"output": self.paths.rel(folder), "adapter": "robot",
                                                        "state": self.paths.rel(state)})

    # ---------------- the standalone selfheal (its own repository: settings selfheal.*) ----------------

    def selfheal(self, req):
        """The standalone selfheal for a run (selfheal_or_why): {"folder", "config", "python"}, or None when no healing is asked
        for (or the server has none: the read-only views then stay answerable; a run is refused by selfheal_or_why)."""
        try:
            return self.selfheal_or_why(req)[0]
        except ValueError:
            return None

    def selfheal_or_why(self, req):
        """
        (heal, why) for a run started from a Run button, a schedule or a Scenario Builder run: heal is
        {"folder", "config", "python"} or None; why says in plain words why there is none. The request's
        "selfheal" (the tick) decides, else the setting selfheal.enabled (the tick's default state). Self-healing is required on the server (NEW-83): a server without it, or with one too old for
        the editor service, raises ValueError {"selfheal": the plain message} for a run that asks for it, never a run
        quietly without it (the portal does not start without it either). A run a build queues never asks for it
        (api.py): what a build runs is fixed by building again.
        """
        asked = req.get("selfheal")
        if asked is not None and not isinstance(asked, bool):
            raise ValueError({"selfheal": "true or false"})
        if not (self.settings.get("selfheal.enabled") if asked is None else bool(asked)):
            return None, (NOT_TICKED if asked is not None
                          else "turned off in Administration › Settings › Self-healing")
        folder = self.selfheal_package()              # first: not installed refuses the run, whatever the limits say
        if req.get("_selfheal_off"):                  # set by the platform itself (a model or plan limit), never a person
            return None, str(req["_selfheal_off"])
        config = str(self.settings.get("selfheal.config") or "")
        config_path = self.paths.resolve(config).resolve() if config else None
        if config_path is not None and not config_path.is_file():
            return None, f"selfheal is not set up on this server (no settings file {config_path})"
        return {"folder": str(folder), "config": str(config_path) if config_path else None,
                "python": self.python}, None

    def selfheal_package(self):
        """The self-healing folder of this server (setting selfheal.folder, whose default is SELFHEAL_REPO when that
        is set): the ONE place VALIQE finds it. ValueError {"selfheal": why} when it is not installed or too old."""
        from qeip.frameworks import selfheal_loading
        folder, why = selfheal_loading().locate(self.settings.get("selfheal.folder"), self.paths.resolve)
        if why:
            raise ValueError({"selfheal": why})
        return folder

    def selfheal_editor(self):
        """selfheal's locator store editor service (selfheal_loading.editor) from this server's self-healing folder;
        looked up once for as long as the setting names the same folder (health() asks for every locator)."""
        named = str(self.settings.get("selfheal.folder") or "")
        if self._editor and self._editor[0] == named:
            return self._editor[1]
        from qeip.frameworks import selfheal_loading
        self._editor = (named, selfheal_loading().editor(self.selfheal_package()))
        return self._editor[1]

    def selfheal_state(self, framework, app=None):
        """DEC-35: the folder selfheal keeps what it learns in (each passing step's element, people's answers to flow
        changes, the heal history) - VALIQE's own data folder, one area per project and framework, never the
        tester's framework folder. It lies outside every per-job copy of a framework, so it outlives the copy, and
        housekeeping never ages it out. A project's runs never read another's."""
        from qeip.projects import current as current_project
        # The job's own project; a job with none (sign-in off) belongs to the project that owns its application
        # (Projects.legacy_owner, as every other per-project record), so a schedule and a button press share one
        # memory. Truly no project and no application: a bucket no project id can match (ids never start with "_").
        pid = current_project() or (self.owner_hook(app) if self.owner_hook and app else None) or NO_PROJECT
        part = lambda text, fallback: re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-.").replace("..", "-") or fallback
        return self.paths.data / SELFHEAL_STATE / part(pid, NO_PROJECT) / part(framework, "framework")

    def selfheal_env(self, heal, state=None):
        """The environment selfheal's Python needs: its folder importable, its settings file, and (state:
        selfheal_state()) where it keeps its memory - the same folder for a run and for a decision on its proposals."""
        env = {"PYTHONPATH": os.pathsep.join(p for p in (heal["folder"], os.environ.get("PYTHONPATH")) if p),
               # selfheal's Accept writes a patch for the tester, never the tester's own files, unless the owner
               # turned selfheal.write_files on (selfheal reads this variable for the run's listener and for Accept)
               "SELFHEAL_WRITE_FILES": "1" if self.settings.get("selfheal.write_files") is True else "0"}
        if heal.get("config"):
            env["SELFHEAL_CONFIG"] = heal["config"]
        if state:
            env[SELFHEAL_STATE_ENV] = str(state)
        return env

    def selfheal_folder(self):
        """A new folder for one run's selfheal records and report (data/selfheal_runs/<time>)."""
        base = self.paths.data / "selfheal_runs"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = base / stamp
        while folder.exists():                    # two in one second: the time to the millisecond
            folder = base / words().finer_time()
            time.sleep(0.001)
        folder.mkdir(parents=True)
        return folder
