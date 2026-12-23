"""
API test cases of an application (NEW-75): listed with the project's other test cases, written by the AI from the
application's requirement documents as a portal job. A case the AI flagged with problems (NEEDS_REVIEW) is not built.

    cases      <project's test cases folder>/api/<application>/  (api_app_settings.cases_dir): the project's own
               area, so another project never sees them and the platform's clean-up covers the copies a
               regeneration keeps (.agent/removed beside the folder, retention.deleted_days)
    job        kind "api_cases": agent/src/api_requirements.py as a command of the project, the same rights, audit,
               job page and log as the other jobs; refused once the project's monthly model limit is reached
    secrets    an API key or token is a credential of the environment (never read here, never in a prompt)
    build      kind "api_build" (NEW-75 stage 2): agent/src/api_test_generator.py builds the cases not marked
               NEEDS_REVIEW into the project's framework folder under the application (the map's api folder), in the
               framework's language; rights build.run; its report says what was built, kept as edited and skipped

Usage (api.Platform):
    jobs = ApiCaseJobs(paths, apps, runner, store, usage)
    jobs.cases(app)  jobs.documents(app)  jobs.start(app, documents, env, replace)
    jobs.build_info(app)  jobs.start_build(app, env, discard_edits)
"""

import json
import posixpath
from pathlib import Path

from qeip.commands import load_pipeline_module
from qeip.config import read_json
from qeip.jobs import python_exe
from qeip.projects import current

JOB_KIND = "api_cases"
BUILD_KIND = "api_build"
REPORT = "cases_report.json"
BUILD_REPORT = "generation_report.json"
REVIEWED = "REVIEWED"


def _norm(text):
    """A file's or case's name as letters and digits only, lower case: "List_orders", "test_list_orders" and
    "ListOrders" all hold "listorders"."""
    return "".join(c for c in str(text).lower() if c.isalnum())


def _file_key(parts, name):
    """(folders, case name) of a built test file as a person's case is named: "tests/orders/test_list_orders.py",
    "tests/orders/List_orders.robot" and "tests/orders/ListOrders.spec.ts" all say (("orders",), "listorders");
    a support file (conftest, __init__, anything not a test) says None. Exact, never a part of a name."""
    suffix, stem = Path(name).suffix.lower(), Path(name).stem
    if suffix == ".py" and stem.startswith("test_"):
        stem = stem[len("test_"):]
    elif suffix == ".ts" and stem.endswith(".spec"):
        stem = stem[:-len(".spec")]
    elif suffix != ".robot":
        return None
    return tuple(_norm(p) for p in parts), _norm(stem)


class ApiCaseJobs:
    def __init__(self, paths, apps, runner, store, usage, framework=None, framework_env=None, framework_named=None):
        self.paths, self.apps, self.runner, self.store, self.usage = paths, apps, runner, store, usage
        self.framework_named = framework_named or (lambda name: {})     # (name) -> a registered framework's record
        self.framework = framework or (lambda: {})            # () -> the project's framework record (publish_target)
        self.framework_env = framework_env or (lambda req: {})  # (request) -> {"QE_FRAMEWORK_DIR": ...} or ValueError

    def _module(self, name):
        return load_pipeline_module(self.paths.src / f"{name}.py")

    def _app(self, app):
        """The application, if it is the request's project's (KeyError otherwise)."""
        if app not in self.apps.names():
            raise KeyError(app)
        return app

    def folder(self, app):
        return self._module("api_app_settings").cases_dir(self.paths.workspace, self._app(app))

    def _jobs(self, app):
        return [j for j in self.store.list_jobs(kind=JOB_KIND, limit=50, project=current())
                if (j.get("params") or {}).get("app") == app]

    # ---------------- what there is ----------------

    def cases(self, app=None):
        """The API test cases of the request's project, one row each: {name, app, kind "api", status, steps, problems,
        file (relative to the application's folder), path}. app: only that application's; none: every application of
        the project that has cases."""
        names = [self._app(app)] if app else self.apps.names()
        cases_module = self._module("api_cases")
        out = []
        for name in names:
            folder = self.folder(name)
            if not folder.is_dir():
                continue
            built, last = self._built_files(name), self._last_run(name)
            for path in cases_module.find_cases(folder):
                data = read_json(path, {}) or {}
                rel = path.relative_to(folder).as_posix()
                out.append({"name": data.get("name") or path.stem, "app": name, "kind": "api",
                            "status": str(data.get("status") or "READY").upper(),
                            "objective": str(data.get("objective") or data.get("description") or ""),
                            "steps": len([s for s in data.get("steps") or [] if isinstance(s, dict)]),
                            "problems": list(data.get("problems") or []), "file": rel, "path": str(path)})
                key = (tuple(_norm(p) for p in Path(rel).parent.parts), _norm(path.stem))
                file = built.get(key)
                out[-1]["published"] = str(file) if file else None
                out[-1]["built_at"] = file.stat().st_mtime if file else None
                out[-1]["last_report"] = last.get(key)
        return out

    def _built_files(self, app):
        """{case key: file} of the application's built API tests in the framework (its tests folder), the support
        files left out."""
        row = self.framework() or {}
        folder = self._built_folder(app, row, self._target(row))
        if not folder or not (folder / "tests").is_dir():
            return {}
        found = {}
        for f in sorted((folder / "tests").rglob("*")):
            key = _file_key(f.relative_to(folder / "tests").parent.parts, f.name) if f.is_file() else None
            if key:
                found.setdefault(key, f)
        return found

    def _last_run(self, app):
        """{case key: {result, run, at, job, href}}: each built test's latest result among the application's runs of
        its API tests (suite runs tagged api_tests)."""
        out = {}
        for job in self.store.list_jobs(kind="suite", app=app, limit=30, project=current()):
            params = job.get("params") or {}
            if not params.get("api_tests") or job.get("status") not in ("DONE", "FAILED"):
                continue
            for t in (job.get("summary") or {}).get("tests") or []:
                # the test's id is "<framework>:<file>::<name>": the file's own name says which case it is
                parts = str(t.get("test") or "").split("::")[0].split(":", 1)[-1].replace("\\", "/").split("/")
                after = parts[len(parts) - 1 - parts[::-1].index("tests") + 1:] if "tests" in parts else []
                key = _file_key(after[:-1], after[-1]) if after else None
                if key and key not in out:                       # newest run first: the first result is the latest
                    out[key] = {"result": t.get("run") or t.get("status"), "run": params.get("mode") or "live",
                                "at": job.get("ended_at") or job.get("started_at"), "job": job["id"],
                                "href": f"#/exec/suites/{job['id']}"}
        return out

    def _openapi_problem(self, module, block):
        """Why the application's OpenAPI setting cannot be read now (checked again on every start: a file swapped for
        a link after it was saved, or a hand-edited config), else None."""
        if not block.get("openapi"):
            return None
        path = module.resolve(block["openapi"], self.paths.workspace)
        return module.refusal(path, self.apps.api_roots(), module.OPENAPI_SUFFIXES) or (
            None if path.is_file() else "there is no such file")

    def documents(self, app):
        """What "Generate API test cases" offers: the application's requirement documents, the environments that have
        an API address, whether an OpenAPI file is set, the cases there are, and the last job."""
        module = self._module("api_app_settings")
        configs = self.paths.crawl_configs
        block = module.section(configs, self._app(app))
        docs = module.documents(block.get("requirements"), self.paths.workspace, self.apps.api_roots())
        urls = module.addresses(self.apps.env_file_for(app), app)
        job = next(iter(self._jobs(app)), None)
        return {"app": app, "documents": [{"name": module.doc_key(d, self.paths.workspace), "exists": d.is_file()} for d in docs],
                "environments": list(urls), "openapi": bool(block.get("openapi")),
                "openapi_problem": self._openapi_problem(module, block),
                "cases": len(self.cases(app)), "job": {"id": job["id"], "status": job["status"]} if job else None}

    # ---------------- the job ----------------

    def start(self, app, documents=None, env=None, replace=False, actor="local"):
        """Queue the generation; returns the job id. ValueError({field: plain message}) for anything that cannot run,
        QuotaReached at the project's model limit. documents: names offered by documents() (all when none)."""
        info = self.documents(app)
        errors = {}
        if not info["openapi"]:
            errors["openapi"] = "set the API description file (OpenAPI) in the application's API settings first"
        elif info["openapi_problem"]:
            errors["openapi"] = f"the API description cannot be used: {info['openapi_problem']}"
        if not info["documents"]:
            errors["documents"] = "set the requirement documents in the application's API settings first"
        if not info["environments"]:
            errors["env"] = "give an environment an API address (Applications & environments) first"
        elif env and env not in info["environments"]:
            errors["env"] = f"{env!r} has no API address: those with one are {', '.join(info['environments'])}"
        offered = {d["name"] for d in info["documents"] if d["exists"]}
        chosen = list(documents or sorted(offered))
        for name in chosen:
            if name not in offered:
                errors["documents"] = f"{str(name)[:80]!r} is not one of this application's requirement documents"
        if errors:
            raise ValueError(errors)
        if info["cases"] and not replace:
            raise ValueError({"replace": f"{app} has {info['cases']} API test cases: generating again replaces "
                                         "them, except any already marked reviewed (a copy is kept); confirm to go on"})
        running = next(self._active(JOB_KIND, app), None)
        if running:
            raise ValueError({"app": f"job {running['id']} is generating API test cases for {app} already"})
        self.usage.check(JOB_KIND, current(), uses_model=True)
        module = self._module("api_app_settings")
        block = module.section(self.paths.crawl_configs, app)
        paths = {module.doc_key(d, self.paths.workspace): str(d)
                 for d in module.documents(block.get("requirements"), self.paths.workspace, self.apps.api_roots())}
        argv = [python_exe(self.paths.repo), str(self.paths.src / "api_requirements.py"),
                "--project", current() or "default", "--app", app]
        if env:
            argv += ["--env", env]
        for name in chosen:
            argv += ["--doc", paths[name]]
        if info["cases"]:
            argv.append("--replace")
        job_id = self.runner.submit(JOB_KIND, argv, cwd=self.paths.repo, env=self._environments_env(app),
                                    title=f"API test cases: {app}", app=app,
                                    params={"app": app, "documents": chosen, "env": env, "replace": bool(replace)})
        self.store.audit("job_started", job_id, after={"kind": JOB_KIND, "app": app, "documents": chosen},
                         actor=actor)
        return job_id

    def _environments_env(self, app):
        """The job's environment settings file: the project's own (Apps.env_file_for), named to the generator."""
        return {self._module("api_app_settings").ENV_FILE_VARIABLE: str(self.apps.env_file_for(app))}

    def finish(self, job):
        """When the job ends: its summary (cases, those needing review, what the model used) and its model calls as a
        ledger row, so the project's monthly limit counts them. Reads the report the generation wrote."""
        app = (job.get("params") or {}).get("app")
        try:
            report = json.loads((self.folder(app) / REPORT).read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError):
            self.store.update_job(job["id"], summary={"note": "no cases report was written by this job"})
            return None
        cases = report.get("cases") or []
        usage = report.get("usage") or {}
        ready = sum(1 for c in cases if c.get("status") == "READY")
        summary = {"cases": len(cases), "ready": ready, "needs_review": len(cases) - ready,
                   "not_testable": len(report.get("not_testable") or []),
                   "failed_parts": len(report.get("failed_parts") or []), "model_calls": usage.get("calls", 0)}
        self.store.update_job(job["id"], summary=summary)
        if usage.get("calls"):
            self.store.delete_rows("model_calls", {"job_id": job["id"]})
            # the part that was Claude's is its own row (usage.usage_rows tells the backend: a limit counts Claude only)
            claude = usage.get("claude") or {}
            parts = [("claude", "claude", claude, usage.get("cost_usd"))] if claude.get("calls") else []
            rest = {k: (usage.get(k) or 0) - (claude.get(k) or 0) for k in ("calls", "input_tokens", "output_tokens", "seconds")}
            if rest["calls"] > 0 or not parts:
                parts.append(("local", "", rest if parts else usage, None if parts else usage.get("cost_usd")))
            self.store.add_rows("model_calls", [{
                "job_id": job["id"], "test": None, "agent": JOB_KIND, "model": model, "calls": int(part["calls"]),
                "failed_calls": len(report.get("failed_parts") or []) if n == 0 else 0, "seconds": part.get("seconds"),
                "reused": 0, "source_path": str(self.folder(app) / REPORT),
                "detail": {"recorded": True, "backend": backend if backend == "claude" else None,
                           "prompt_tokens": part.get("input_tokens"), "output_tokens": part.get("output_tokens"),
                           "cost_usd": cost}} for n, (backend, model, part, cost) in enumerate(parts)])
        return summary

    # ---------------- building the cases into the framework ----------------

    def _built_folder(self, app, row, target):
        """Where the application's API tests are in the framework (its map's api folder), or None."""
        from qeip.frameworks import _find_map
        api = (_find_map(target)[0].get("api") or {}) if target else {}
        if not api.get("folder") or not row.get("root"):
            return None
        root = Path(row["root"]).resolve()
        folder = (root / api["folder"].format(app=app)).resolve()
        return folder if root in folder.parents else None      # never outside the framework (a link, "..", a bad name)

    def _target(self, row):
        from qeip.built_tests import framework_target
        return framework_target(row.get("kind"), row.get("target"))

    def build_info(self, app):
        """What "Build API tests" offers: the cases (those marked NEEDS_REVIEW, the ones the AI found problems in, are not
        built: left_out lists each with its stored problems), the environments that have an API address and whether
        each lets API tests change data, the framework, the last build job."""
        self._app(app)
        module = self._module("api_app_settings")
        cases = self.cases(app)
        left_out = [{"name": c["name"], "file": c["file"], "problems": c["problems"]} for c in cases if c["status"] == "NEEDS_REVIEW"]
        row = self.framework() or {}
        target = self._target(row)
        folder = self._built_folder(app, row, target)
        envs = [{"name": name, "writes": module.effective_writes(self.apps.env_file_for(app), app, name)[0]}
                for name in module.addresses(self.apps.env_file_for(app), app)]
        job = next(iter(self._jobs_of(BUILD_KIND, app)), None)
        report = folder / BUILD_REPORT if folder else None
        return {"app": app, "suite": self._suite_of(app, row, folder), "cases": len(cases), "buildable": len(cases) - len(left_out),
                "left_out": left_out,
                "environments": envs, "framework": row.get("name") or None, "target": target,
                "built": bool(folder and (folder / "tests").is_dir()),
                "built_at": report.stat().st_mtime if report and report.is_file() else None,
                "job": {"id": job["id"], "status": job["status"]} if job else None}

    def writes_of(self, app, env):
        """(may API tests change data, inherited from the installation's default): what the environment form shows."""
        return self._module("api_app_settings").effective_writes(self.apps.env_file_for(self._app(app)), self._app(app), env)

    def _suite_of(self, app, row, folder):
        """The built API tests as a suite of the framework (relative to its folder), or None while nothing is built."""
        try:
            return (folder / "tests").relative_to(Path(row["root"])).as_posix() if folder and (folder / "tests").is_dir() else None
        except (KeyError, ValueError):
            return None

    def _jobs_of(self, kind, app):
        return [j for j in self.store.list_jobs(kind=kind, limit=50, project=current())
                if (j.get("params") or {}).get("app") == app]

    def _active(self, kind, app):
        """The project's queued or running jobs of this kind for the application: every one, not those among the
        newest 50 (NEW-214)."""
        return (j for j in self.store.active_jobs(kind=kind, project=current()) if (j.get("params") or {}).get("app") == app)

    def start_build(self, app, env=None, discard_edits=False, actor="local"):
        """Queue "Build API tests"; returns the job id. ValueError({field: plain message}) for anything that cannot
        run. Only cases not marked NEEDS_REVIEW are built; a method a person edited is kept (discard_edits writes it
        again); the framework is the project's, never named by the request."""
        info = self.build_info(app)
        errors = {}
        if not info["buildable"]:
            errors["cases"] = ("there are no API test cases to build: generate them first" if not info["cases"] else
                               "every API test case has problems (NEEDS_REVIEW), so none is built: generate them again or fix the requirement")
        names = [e["name"] for e in info["environments"]]
        if not names:
            errors["env"] = "give an environment an API address (Applications & environments) first"
        elif env and env not in names:
            errors["env"] = f"{env!r} has no API address: those with one are {', '.join(names)}"
        row = self.framework() or {}
        target = self._target(row)
        if not row.get("kind") or not target:
            from qeip.commands import NO_FRAMEWORK
            errors["framework"] = NO_FRAMEWORK
        elif self._built_folder(app, row, target) is None:
            errors["framework"] = f"{row.get('name')} has no API tests: its framework map names no place for them"
        if errors:
            raise ValueError(errors)
        running = next(self._active(BUILD_KIND, app), None)
        if running:
            raise ValueError({"app": f"job {running['id']} is building API tests for {app} already"})
        env = env or names[0]
        framework_env = self.framework_env({"framework_root": row["root"]})        # a git framework is refused here
        argv = [python_exe(self.paths.repo), str(self.paths.src / "api_test_generator.py"),
                "--project", current() or "default", "--app", app, "--env", env, "--framework-map", target]
        credentials = self.apps.env_credentials_file(app, env)
        if Path(credentials).is_file():
            argv += ["--environment-credentials", str(credentials)]
        if discard_edits:
            argv.append("--discard-edits")
        folder = self._built_folder(app, row, target)
        job_id = self.runner.submit(BUILD_KIND, argv, cwd=self.paths.repo,
                                    env={**framework_env, **self._environments_env(app)},
                                    title=f"Build API tests: {app}", app=app, env_name=env,
                                    params={"app": app, "env": env, "framework": row.get("name"), "target": target,
                                            "discard_edits": bool(discard_edits), "publish_to": row["root"],
                                            "folder": str(folder)})
        self.store.audit("job_started", job_id, after={"kind": BUILD_KIND, "app": app, "env": env,
                                                       "framework": row.get("name")}, actor=actor)
        return job_id

    def api_run(self, req):
        """Whether a suite run request asks for an application's API tests: a suite that is, or is inside, the
        framework map's api folder of an application with built tests. (A broad run - the framework's folder, Apps,
        an empty list - leaves them out: frameworks._leave_api_tests_out.) Then it is checked: the tests must belong
        to the request's own application (another's would get this environment's address), the environment must
        have an API address, and an environment that now does not let API tests change data (its own setting, else
        the installation's default) refuses tests built allowing it. ValueError({field: plain message}) for a
        refusal; False when no API test is in the run."""
        app, env = req.get("app"), req.get("env")
        row = self.framework_named(str(req.get("framework") or "")) or {}
        target = self._target(row)
        if not target or not row.get("root"):
            return False                                  # no such framework: the run's own check says so
        root = Path(row["root"]).resolve()
        suites = [str(s).replace("\\", "/").strip("/") or "." for s in req.get("suites") or []] or ["."]
        suites = [posixpath.normpath(s) for s in suites]
        for pick in req.get("test_exact") or []:          # a test picked by its file is guarded like a suite
            if isinstance(pick, dict) and isinstance(pick.get("path"), str) and pick["path"].strip():
                suites.append(posixpath.normpath(pick["path"].replace("\\", "/").strip("/") or "."))
        affected = {}
        for name in self.apps.names():
            folder = self._built_folder(name, row, target)
            if not folder or not (folder / "tests").is_dir():
                continue
            mine = folder.relative_to(root).as_posix()
            if any(s == mine or s.startswith(mine + "/") for s in suites):
                affected[name] = folder
        if not affected:
            return False
        others = sorted(n for n in affected if n != app)
        if others:
            raise ValueError({"suites": f"this run names the API tests of {', '.join(others)}: run an application's API "
                                        "tests from that application (Run tests, API tests)"})
        module = self._module("api_app_settings")
        if env and env not in module.addresses(self.apps.env_file_for(app), app):
            raise ValueError({"env": f"{env!r} has no API address: set one in Applications & environments"})
        if env and not module.effective_writes(self.apps.env_file_for(app), app, env)[0]:
            try:
                report = json.loads((affected[app] / BUILD_REPORT).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                report = {}
            writing = [e.get("case") for e in report.get("generated") or []
                       if e.get("writes") and not e.get("generated_skipped")]
            if writing:
                raise ValueError({"env": f"API tests may not change data in {env}, but these tests were built allowing "
                                         f"it ({', '.join(str(w) for w in writing[:5])}): build the API tests again "
                                         f"for {env} first, so the cases that change data are skipped"})
        return True

    def finish_build(self, job):
        """When a build ends: what was built, kept as edited and skipped (and why), from the generation report the
        build wrote in the framework (names and reasons only: no value of a secret is in it)."""
        params = job.get("params") or {}
        try:
            report = json.loads((Path(params["folder"]) / BUILD_REPORT).read_text(encoding="utf-8"))
        except (KeyError, OSError, ValueError):
            self.store.update_job(job["id"], summary={"note": "no build report was written by this job"})
            return None
        generated = report.get("generated") or []
        guarded = [{"case": e.get("case"), "why": e["generated_skipped"]} for e in generated if e.get("generated_skipped")]
        skipped = [{"case": e.get("case"), "why": (e.get("errors") or ["not built"])[0]} for e in report.get("skipped") or []]
        summary = {"built": len(generated), "kept_as_edited": len(report.get("kept_edited") or []),
                   "generated_skipped": len(guarded), "not_built": len(skipped),
                   "built_cases": [e.get("case") for e in generated], "kept_notes": list(report.get("kept_edited") or []),
                   "generated_skipped_cases": guarded, "not_built_cases": skipped,
                   "target": (report.get("targets") or [None])[0], "folder": str(params["folder"])}
        self.store.update_job(job["id"], summary=summary)
        return summary
