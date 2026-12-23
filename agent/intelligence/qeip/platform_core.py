"""
Platform core: the project's frameworks, publish targets, catalog, overview and limits.
ARC-51: moved out of platform.py with the code unchanged; Platform (qeip/platform.py) holds the
wiring and takes these methods as one class.
"""

import copy
import json
import re
import shutil
import threading
from pathlib import Path

from qeip.built_tests import family_part, family_value
from qeip.commands import load_pipeline_module
from qeip.frameworks import FRAMEWORK_ENV, framework_git
from qeip.keyword_catalog import KeywordCatalog
from qeip.projects import LEARNING_PROJECT_ENV, WORKSPACE_ENV, current as current_project, job_project


class CoreOps:
    def _job_secret_names(self, job):
        """The secret-looking environment variables a job may read: the project's jobs.secret_names, the
        ${env:NAME} its application's crawl config uses, and the model backend's key when it is set to use one."""
        names = {n.strip() for n in str(self.settings.get("jobs.secret_names") or "").split(",") if n.strip()}
        app = job.get("app")
        if app:
            try:
                text = json.dumps(self.apps.raw_config(app))
            except (KeyError, ValueError, OSError):
                text = ""
            names |= set(re.findall(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}", text))
        try:
            from qeip.config import read_json
            from qeip.config import state_home
            model = read_json(state_home().config_file("model_config.json", self.paths.agent / "model_config.json"), {}) or {}
            if (model.get("claude") or {}).get("use_api_key"):
                names |= {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
        except ValueError:
            pass
        return names

    def _project_env(self):
        """Variables a job started in a project gets: builds publish into the project's main framework, and
        a project with a workspace of its own works in it (QE_WORKSPACE: agent/src/workspace.py); its learning
        records are kept in, and its prompts shown those of, its project (QE_LEARNING_PROJECT: projects that share the
        agent's folders share one learning store)."""
        env = {LEARNING_PROJECT_ENV: job_project({"project": current_project()})}
        root = self.frameworks.project_root() if current_project() else None
        if root:
            env[FRAMEWORK_ENV] = str(Path(root).resolve())
        own = self.paths.own_workspace()
        if own:
            env[WORKSPACE_ENV] = str(own)
        trace = self.settings.get("e2e.playwright_trace")      # Playwright steps' traces (e2e/playwright.py)
        if trace:
            env["QE_PLAYWRIGHT_TRACE"] = str(trace)
        return env

    def warm_catalog(self, apps=None):
        """In the background: each application's newest crawl read for the element catalog (Across pages)."""
        roots = []
        for app in apps or self.apps.names():
            try:
                src = self.app_data.source(app)
            except (KeyError, ValueError, OSError):
                src = None
            if src is not None and src["folder"].is_dir():
                roots.append(src["folder"])
        if roots:
            threading.Thread(target=self.elements.warm, args=(roots,), daemon=True, name="catalog-warm").start()

    def script_framework(self, value=None):
        """The Robot framework row (frameworks.list) named by path or by name; none or gone: the active one."""
        rows = [r for r in self.frameworks.list() if r["exists"] and family_value(r.get("kind"), "keyword_catalog")]
        if value:
            target = str(self.paths.resolve(value).resolve())
            for r in rows:
                if r["name"] == value or r["root"] == target:
                    return r
        active = next((r for r in rows if r["active"]), None)
        return active or {"name": self.paths.framework.name, "root": str(self.paths.framework.resolve()),
                          "rel": self.paths.rel(self.paths.framework), "active": True}

    def framework_catalog(self, value=None):
        """The keyword catalog (Keywords screen) of a framework named by path or by name; none: the active one."""
        root = Path(self.script_framework(value)["root"]).resolve()
        if root == self.paths.framework.resolve():
            return self.keyword_catalog
        with self._catalog_lock:
            if str(root) not in self._catalogs:
                fp = copy.copy(self.paths)
                fp.framework_hook = None        # this framework, whatever the request's project's main one is
                fp.framework = root
                self._catalogs[str(root)] = KeywordCatalog(fp, self.settings)
            return self._catalogs[str(root)]

    def _disk_too_full(self):
        """A plain message when the data folder's disk has less free space than jobs.min_free_mb, else None (BUG-124)."""
        need = int(self.settings.get("jobs.min_free_mb") or 0)
        if not need:
            return None
        try:
            free = shutil.disk_usage(self.paths.data).free // (1024 * 1024)
        except OSError:
            return None
        if free < need:
            return (f"the disk is nearly full: {free} MB free, at least {need} MB needed to start a job "
                    f"(Settings > Backups > Free disk space needed to start a job); free some space and run it again")
        return None

    def _job_minutes_limit(self, kind):
        """Seconds a job of this kind may run: jobs.max_minutes_by_kind ("crawl=720, check=10") else
        jobs.max_minutes; 0: no limit (BUG-128)."""
        minutes = self.settings.get("jobs.max_minutes")
        for part in str(self.settings.get("jobs.max_minutes_by_kind") or "").split(","):
            name, _, value = part.partition("=")
            if name.strip() == kind and value.strip().isdigit():
                minutes = int(value)
        return int(minutes or 0) * 60

    def publish_targets(self):
        """
        The frameworks a build can publish into (Settings > Frameworks, shown and existing), the active one
        first; each with the folder its tests go to (qe_common.publish_layout: the framework's own layout).
        """
        common = self.paths.src / "qe_common.py"
        if common.exists():        # a module that is there and fails is an error, not a default
            layout_of = load_pipeline_module(common).publish_layout
        else:                      # a repository without the pipeline: agent/output, as published_dirs
            layout_of = lambda config, root: None
        from qeip.config import state_home
        config = state_home().config_file("framework.json", self.paths.agent / "framework.json")   # GAP-94
        rows = []
        for r in self.frameworks.list():
            if not r["exists"] or r["hidden"]:
                continue
            if family_value(r.get("kind"), "publish_layout"):
                # a family that publishes by its own layout (framework.json "publish"; else agent/output)
                layout = layout_of(config, root=r["root"])
                tests = Path(r["root"]) / layout["tests"] if layout else self.paths.output / "tests"
            else:
                # tests in the framework's language (target) into Apps/<app>/ (its family map, NEW-194)
                tests = Path(r["root"]) / "Apps"
            rows.append({"name": r["name"], "kind": r.get("kind", "robot"), "target": r.get("target"),
                         "root": r["root"], "active": r["active"], "tests": str(tests), "tests_exist": tests.is_dir()})
        return sorted(rows, key=lambda r: not r["active"])

    def publish_target(self, value=None):
        """The framework a build or run job works in: the one named (by name or folder), else the active one."""
        rows = self.publish_targets()
        # None registered or active: no framework (kind None; the repository's folder only for what reads a root) -
        # a build or run is then refused: no framework is a default.
        active = next((r for r in rows if r["active"]), None) \
            or {"name": "", "root": str(self.paths.framework.resolve()), "active": True, "kind": None}
        if value in (None, ""):
            return active
        if not isinstance(value, str):
            raise ValueError({"publish_framework": "a framework name"})
        target = str(self.paths.resolve(value).resolve())
        row = next((r for r in rows if r["name"] == value or r["root"] == target), None)
        if row is None:
            raise ValueError({"publish_framework": f"no framework {value} (Settings > Frameworks)"})
        return row

    def _framework_req(self, req):
        """The request with framework_root: the folder the job publishes into and runs from (never taken from it)."""
        row = self.publish_target(req.get("publish_framework"))
        clean = {k: v for k, v in req.items() if k not in ("framework_root", "framework_kind", "framework_target")}
        return dict(clean, publish_framework=row["name"], framework_root=row["root"],
                    framework_kind=row.get("kind"), framework_target=row.get("target"))

    def _git_build_copy(self, req):
        """A build for a framework kept in git (DEC-41 rules 2 and 3): the server never writes the framework, so the
        build works in a fresh copy made from the server's pulled one (framework_git.make_copy). Its new and changed
        files become a delivery for the tester's own copy (local_sync.collect), then the copy is deleted. A build
        stops after publishing: running the tests is done in the tester's copy, and its results are sent back."""
        if not req.get("publish_framework"):
            return req          # no framework chosen: the build is refused with its own sentence (RUL-25), not here
        row = self.frameworks.get(req["publish_framework"])
        if not row.get("git"):
            return req
        git = framework_git()
        frameworks = Path(self.paths.data) / "frameworks"
        cache = frameworks / Path(row["root"]).relative_to(frameworks).parts[0]
        subdir = row["git"].get("subdir") or ""
        fresh = git.make_copy(cache, self.frameworks._run_copies())
        out = dict(req, framework_root=str(fresh / subdir if subdir else fresh), packages_root=row["root"],
                   git_copy={"work": str(fresh.parent), "cache": str(cache), "subdir": subdir})
        if (req.get("end_at") or "run") == "run":
            out["end_at"] = "publish"
            self.store.event("build_stops_at_publish", f"{row['name']} is kept in git: the build stops after publishing "
                             "and its tests are delivered to your copy (run them there and send the results)",
                             app=req.get("app"))
        return out

    def _drop_git_copy(self, info):
        if isinstance(info, dict) and info.get("work"):
            framework_git().drop_copy(Path(info["work"]) / "framework")

    def last_cache_key(self):
        done = self.store.list_jobs(kind="build", status="DONE", limit=1)    # the request's project's (None: its owner, else Default)
        return ((done[0].get("params") or {}).get("cache_key")) if done else None

    def tests_overview(self, app):
        """
        The application's tests (pipeline_files.tests_overview): built ("published") when the test's file is where
        a build of its project writes it - the project's chosen framework, its map, the test's application
        (built_tests, NEW-151). A framework whose own runner runs its tests (its family map's "build_run") says so in
        "runs_with": the runner's name.
        """
        rows = self.files.tests_overview(self.app_data.owned(app))
        target = self.built.framework() or {}
        if family_part(target.get("kind"), "build_run").get("job") == "suite":
            # the framework's own runner runs them (its family map, NEW-194): "runs_with" names its family,
            # "runs_with_label" in its words
            family = family_value(target.get("kind"), "framework")
            for row in rows:
                row.update(runs_with=family, runs_with_label=family_value(target.get("kind"), "label") or family,
                           framework=target["name"])
        return rows

    def runnable_tests(self, app):
        """NEW-102: the one definition of the tests a run may take: the application's built tests ("published" in
        tests_overview, of the project's chosen framework). The Run form lists and counts exactly these (jobforms.js
        takes the rows with "published") and a run of "all" takes exactly these (_built_only)."""
        return [row["name"] for row in self.tests_overview(app) if row.get("published")]

    def _allowed_url(self, app, env, url):
        cfg = self.page_scans.config(app, env)
        if isinstance(url, str) and not self.page_scans.crawler()._allowed(url, cfg):
            raise ValueError({"url": f"not on {app}'s domains ({', '.join(cfg.get('allowed_domains') or [cfg.get('start_url')])})"})

    def app_card(self, app, env):
        out = {"app": app, "env": env}
        for kind in ("crawl", "build", "run"):
            jobs = self.store.list_jobs(kind=kind, app=app, limit=1, project=current_project()) if app else []
            j = jobs[0] if jobs else None
            out[kind] = {"id": j["id"], "status": j["status"], "at": j.get("ended_at")
                         or j.get("started_at") or j["created_at"], "title": j.get("title")} \
                if j else None
        if app and out["crawl"] is None:
            # a crawl run outside the platform still counts: its output folder is the evidence
            try:
                src = self.app_data.source(app)
            except KeyError:
                src = None
            if src:
                out["crawl"] = {"id": None, "status": "on disk", "at": src["at"], "title": src["id"]}
        return out
