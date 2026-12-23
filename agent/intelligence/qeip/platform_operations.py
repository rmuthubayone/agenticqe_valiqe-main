"""
Platform operations: jobs submitted and queued, Playwright and suite runs and their results.
ARC-51: moved out of platform.py with the code unchanged; Platform (qeip/platform.py) holds the
wiring and takes these methods as one class.
"""

import json
import os
import re
from pathlib import Path

from qeip import at_server, job_outcome
from qeip.auth import PROJECT
from qeip.usage import QuotaReached
from qeip.jobs import secret_values as job_secret_values, MIN_MASKED_SECRET, NOT_SECRET_VALUES
from qeip.result_readers import READERS as RESULT_READERS, failure_records, write_failures
from qeip.frameworks import ROBOT, published_specs, run_map
from qeip.playwright_results import report_errors as playwright_errors, mask_rows, mask_text, mask_result_files, identify
from qeip.robot_results import totals as result_totals


def typed_secret_values(folder):
    from e2e.secret_columns import shared
    return shared().typed_secret_values(folder) if folder else set()


def drop_typed_secrets(folder):
    from e2e.secret_columns import shared
    return shared().drop_typed_secrets(folder) if folder else None


class RunOps:
    def submit(self, kind, req, actor="local", approved=False):
        """_submit, on an environment that needs approval only once approved (GAP-22: else environments.
        ApprovalNeeded, the request kept waiting)."""
        if not approved and isinstance(req, dict):
            self.environments.check(kind, req, actor)
        # GAP-24, GAP-56: QuotaReached at the limit. A run whose only model use is healing is not refused: a ticked box
        # never blocks a run, so it goes ahead without healing and its page says why (the limit is the reason)
        # DEC-33: the same single check also refuses a build the month's limit cannot fit and, while Claude's plan limit
        # holds, a job that needs Claude; for a run that would heal, either reason only turns healing off.
        sent = req
        try:
            self.usage.check(kind, PROJECT.get(), uses_model=self._asks_model(kind, req), units=lambda: self._build_units(kind, req))
        except QuotaReached as exc:
            if kind != "run" or not self._asks_model(kind, req):
                raise
            self.usage.check(kind, PROJECT.get())              # a run needing a model for something else: today's rule
            sent = dict(req, _selfheal_off=exc.off_reason)
        return self._submit(kind, sent, actor)

    def rerun(self, job_id, failed=False, actor="local", only=None):
        """FWR-D, RUN-E: a finished run or suite run started again as it was asked for (qeip/rerun.py), or only for
        its failed tests (only: of those, these - one test's Rerun, NEW-124). It is a new request like any other:
        the environment's approval, the quarantine and the plan limit apply. LookupError: no such job in this project; ValueError: it cannot be run again."""
        from qeip import rerun
        job = self.store.get_job(job_id)
        if not job or (PROJECT.get() and self.projects.job_project(job) != PROJECT.get()):
            raise LookupError(job_id)
        kind, req = rerun.request_of(job, failed, only)
        ids = [self.submit_suite_run(req, actor=actor)] if kind == "suite" else self.submit(kind, req, actor=actor)
        self.store.audit("job_rerun", job_id, after={"failed_only": bool(failed), "jobs": ids}, actor=actor)
        return ids

    def start_kept(self, kind, req, actor, approved=True):
        """An approved request: a suite run or another job, as it was asked for."""
        if kind == "suite":
            return [self.submit_suite_run(req, actor=actor, approved=approved)]
        ids = self.submit(kind, req, actor=actor, approved=approved)
        if kind == "build" and isinstance(req, dict) and req.get("learn_choice"):
            self.elements.learn_choice(req["learn_choice"])         # an approved choice of an element: published now
        return ids

    def _submit(self, kind, req, actor="local"):
        """Validate, build the command(s) and queue them. Returns job ids. From another computer (ARC-05), values
        asking for a visible browser - the request's own, or an earlier run's taken again (build_again) - are
        refused before anything is made, and so are the commands that would show one (agent settings' default)
        before the first job is queued."""
        at_server.check_request(req)
        if kind == "crawl":
            specs = self.commands.crawl(req)
        elif kind == "sign-in":
            specs = self.commands.sign_in(req)
            kind = "crawl"
        elif kind == "build":
            req = self._git_build_copy(self._framework_req(req))
            try:
                specs = self.commands.build(self._own_tests(self._build_scans(req)), self.last_cache_key())
            except Exception:
                self._drop_git_copy(req.get("git_copy"))
                raise
        elif kind == "learning":          # NEW-77: the learning measure, a replay of built tests (learning_measure.py)
            return [self.learning_measure.start(req, actor)]
        elif kind == "run" and req.get("api_tests"):      # NEW-75: the Run tests popup's API tests
            return self._api_tests_run(req, actor)
        elif kind == "run":
            req, held = self.flakiness.run_selection(self._built_only(self._own_tests(self._framework_req(req))))
            # A run started here (the Run button, a schedule) heals with the standalone selfheal when it is
            # on (commands.selfheal); the runs a build queues below never do.
            heal, heal_off = self.commands.selfheal_or_why(req)
            # what runs the built tests comes from the framework's family map ("build_run", as a build's run:
            # NEW-176, NEW-194): the framework's own runner ("suite"), its discovery rounds first when it has them
            from qeip.built_tests import family_part
            runs = family_part(req.get("framework_kind"), "build_run")
            if runs.get("job") == "suite":
                if runs.get("rounds") and self._discovery_rounds(req):
                    return self._discover_then_playwright(req, actor, heal, heal_off)
                return self._playwright_run(req, actor, heal=heal, heal_off=heal_off)
            # The application's crawl, as a build's: a test whose last build stopped before
            # Identify pages is routed again before it runs.
            specs = self.commands.run(self._build_scans(req), heal, heal_off)
            if held:
                self.store.event("quarantine_skipped", f"left out of the run: {', '.join(held)}", app=req.get("app"))
        elif kind == "e2e":                 # a scenario run someone approved (GAP-27): as it was asked for
            body = {k: v for k, v in req.items() if k not in ("app", "env", "scenario")}
            return [self.e2e.run(req.get("scenario") or "", body, actor=actor, approved=True)["job"]]
        elif kind == "scenarios":           # scenarios across frameworks (a schedule's, GAP-27): one job
            names = req.get("scenarios")
            names = [n.strip() for n in names.split(",")] if isinstance(names, str) else names
            return [self.e2e.run_many(names or [], {"mode": "dry" if req.get("mode") == "dry" else "run",
                                                    "parallel": req.get("parallel"),
                                                    "environment": req.get("environment") or req.get("env") or "",
                                                    **({"selfheal": req["selfheal"]} if "selfheal" in req else {})},
                                      actor=actor)["job"]]   # its approval asked for there (SEC-72)
        elif kind == "report":
            app = req.get("app")
            if not isinstance(app, str) or app not in self.apps.names():
                raise ValueError({"app": "a report needs an application"})
            self.reports.write_report(app, req.get("env") or "default", actor=actor)
            return []
        elif kind == "scan":
            specs = self._scan_specs(req)
        elif kind == "recrawl":
            specs = self._recrawl_specs(req)
            kind = "crawl"
        elif kind == "record":
            session = self.recordings.new_session(req.get("app"))
            try:
                folder = (self.recordings.folder(req.get("app"), req.get("env") or "default")
                          if isinstance(req.get("app"), str) and req.get("app") else None)
                if req.get("app") and folder is None:
                    raise ValueError({"app": "the crawl config turns recordings off (\"recordings\": false)"})
                specs = self.commands.record(req, session, folder, self.recordings.profile(str(req.get("app"))),
                                             self.recordings.max_minutes())
            except Exception:
                session.rmdir()
                raise
        else:
            raise ValueError({"kind": f"unknown job kind {kind}"})
        # A build that ends at "run" (4.4.8): its framework's run follows it, queued when the build ends with the
        # tests it built - one path for every framework (its family map's "build_run", NEW-176).
        if kind == "build":
            return self._build_then_run(req, specs, actor)
        for _title, argv, env, _params in specs:
            at_server.check_job(kind, argv, env)            # all of them, before the first is queued
        ids = []
        for title, argv, env, params in specs:
            job_id = self._queue(kind, req, title, argv, env, params, actor)
            ids.append(job_id)
            if params.get("item"):
                self.page_scans.mark_recrawl(params["item"], job_id)
        return ids

    def _api_tests_run(self, req, actor):
        """Run tests with "API tests": the application's built API tests, run by the project's framework's own runner
        (a suite run of the folder the build wrote them to, against the chosen environment's API address). "with":
        the picked test cases run as well, as a run of their own. API tests have no page: nothing heals them."""
        app = req.get("app")
        if not isinstance(app, str) or app not in self.apps.names():
            raise ValueError({"app": "API tests belong to an application: choose one"})
        mode = req["api_tests"]
        if mode not in ("only", "with"):
            raise ValueError({"api_tests": "only or with"})
        info = self.api_case_jobs.build_info(app)
        if not info["suite"]:
            raise ValueError({"api_tests": f"no API tests are built for {app}: build them first (Test cases > Build API tests)"})
        ids = []
        if mode == "with":
            ids += self._submit("run", {k: v for k, v in req.items() if k != "api_tests"}, actor)
        row = self._framework_req(req)
        suite = {"framework": row["publish_framework"], "suites": [info["suite"]], "app": app,
                 "env": req.get("env") or info["environments"][0]["name"]}
        ids.append(self._submit_suite_run(suite, actor))
        return ids

    def _playwright_run(self, req, actor, after=None, heal=None, heal_off=None, link=None):
        """A run with a Playwright framework as the target: the tests its builds wrote into
        Apps/<app>/playwright-ts, run with Playwright (frameworks.planned_run); after: a job it waits for
        (the discovery rounds before it); link: the discovery run it follows, queued when that run ended (NEW-113:
        nothing waits for it); heal: with the standalone selfheal (commands.selfheal); heal_off: why it has none
        (the run's page says so)."""
        from qeip.frameworks import planned_run, playwright_selfheal
        app = self.agent_cfg.effective("orchestrator").get("framework") or req.get("app")
        if not app:
            raise ValueError({"publish_framework": "a run in a Playwright framework needs an application"})
        picked = self.commands._pick(req.get("tests", "all"))
        tests = "all" if picked is None else [t["name"] for t in picked]
        job_dir = self.frameworks.job_dir()
        r_argv, cwd, r_env, r_params, r_title = planned_run(
            self.frameworks, req["publish_framework"], app, tests, req, job_dir,
            list(self.flakiness.quarantined()))
        if heal:
            state = self.commands.selfheal_state(req["publish_framework"], req.get("app"))
            r_argv, r_env, r_params = playwright_selfheal(
                r_argv, r_env, r_params, heal, job_dir, self.commands.selfheal_env(heal, state), state,
                self.frameworks.get(req["publish_framework"]).get("target"))
        elif heal_off:
            r_params = dict(r_params, selfheal={"off": heal_off})
        if after or link:
            r_params = dict(r_params, after_discovery=after or link)
        run_id = self.runner.submit("suite", r_argv, cwd=cwd, env=r_env, app=req.get("app") or None,
                                    env_name=req.get("env") or None, title=r_title, params=r_params, after=after)
        self.store.audit("job_started", run_id, after={"kind": "suite", "framework": r_params["framework"],
                                                        "suites": r_params["suites"]}, actor=actor)
        return [run_id]

    def _built_only(self, req):
        """NEW-102: a run of "all" runs the built tests only (runnable_tests, the Run form's list), never a test case
        that has no built test: those join other_apps, the names the orchestrator leaves out (--exclude) and the quarantine
        count leaves out too, so a run is never started for them. None built: none_built, which commands.run refuses
        with the way to build them. Named tests are as the person picked them."""
        req = {k: v for k, v in req.items() if k != "none_built"}       # worked out here, never taken from a request
        if req.get("tests") not in (None, "all"):
            return req
        app = req.get("app")
        names = [r["name"] for r in self.tests_overview(app)]
        built = set(self.runnable_tests(app))
        if not built:
            return dict(req, none_built=True)          # commands.run refuses it, after the framework is checked
        unbuilt = [n for n in names if n not in built]
        if not unbuilt:
            return req
        return dict(req, other_apps=sorted(set(req.get("other_apps") or []) | set(unbuilt)))

    def _own_tests(self, req):
        """A build or run under an application takes its own tests only (AppData.owned): named tests
        must be the application's; "all" leaves the other applications' tests out (other_apps)."""
        req = {k: v for k, v in req.items() if k != "other_apps"}     # worked out here, never taken from a request
        owned = self.app_data.owned(req.get("app"))
        if owned is None:
            return req
        tests = req.get("tests", "all")
        if tests in (None, "all"):
            if not owned:
                raise ValueError({"tests": f"{req['app']} has no test cases"})
            others = sorted(t["name"] for t in self.commands.test_cases() if t["name"] not in owned)
            return dict(req, other_apps=others) if others else req
        if isinstance(tests, list):
            foreign = [t for t in tests if isinstance(t, str) and t not in owned]
            if foreign:
                raise ValueError({"tests": f"not test cases of {req['app']}: {', '.join(foreign)}"})
        return req

    def _queue(self, kind, req, title, argv, env, params, actor, after=None):
        job_id = self.runner.submit(kind, argv, cwd=self.paths.repo, env=env,
                                    app=params.get("app") or req.get("app"),
                                    env_name=params.get("env") or req.get("env"),
                                    title=title, params=params, after=after)
        self.store.audit("job_started", job_id, after={"kind": kind, "title": title},
                         actor=actor)
        return job_id

    def submit_suite_run(self, req, actor="local", approved=False):
        if not approved:
            self.environments.check("suite", req, actor)
        return self._submit_suite_run(req, actor)

    def _submit_suite_run(self, req, actor="local"):
        api_tests = self.api_case_jobs.api_run(req)        # NEW-75: an application's API tests (refused where they must not run)
        job_dir = self.frameworks.job_dir()
        try:
            argv, cwd, env, params, title = self.frameworks.run_command(req, job_dir, list(self.flakiness.quarantined()))
        except Exception:
            job_dir.rmdir() if not any(job_dir.iterdir()) else None
            raise
        if api_tests:
            params = dict(params, api_tests=True)              # the test cases screen finds its runs by this
            title = title.replace("Run ", "Run API tests ", 1)
        job_id = self.runner.submit("suite", argv, cwd=cwd, env=env, app=req.get("app") or None,
                                    env_name=req.get("env") or None, title=title, params=params)
        self.store.audit("job_started", job_id, after={"kind": "suite", "framework": params["framework"],
                                                         "suites": params["suites"]}, actor=actor)
        return job_id

    def record_imported_run(self, fw, job_dir, user, name=None, exit_code=0):
        """A framework run on a tester's machine (DEC-41): its results are in job_dir, in the project's suite-run
        results folder, and the run is recorded and read as a suite run this server started."""
        run = run_map(fw.get("target") or ROBOT)
        params = {"framework": fw["name"], "kind": fw["kind"], "root": fw["root"], "mode": "live", "suites": [],
                  "results": self.paths.rel(job_dir), "excluded": [], "app": None, "results_file": run.get("results"),
                  "results_format": run.get("format"), "from_local_program": True}
        label = str(name or "").strip()[:60]
        return self.runner.record_finished("suite", title=f"Run on a tester's machine: {fw['name']}"
                                           + (f" ({label})" if label else ""), params=params, started_by=user,
                                           exit_code=exit_code)

    def _run_secret_values(self, job):
        """NEW-22: every value a run was given as a secret, whatever its name: the environment's credentials
        (typed from ${secret:..} references or into password fields), the secret-looking variables of this server
        and the job's secret --variable values. A run's stored results never show them."""
        values = set(job_secret_values(dict(os.environ), job.get("command") or ()))
        # DEC-32: what the generated tests typed into password / secret fields, which they wrote in the results folder
        values |= typed_secret_values(self._results_folder(job))
        if job.get("app") and job.get("env"):
            try:
                values |= {str(v) for v in self.apps.env_secret_values(job["app"], job["env"]).values()}
            except (KeyError, ValueError, OSError):
                pass
        # NEW-45: the value of every ${env:NAME} the run's application, command or variables reference, whatever NAME
        texts = [json.dumps(job.get("command") or []), json.dumps(job.get("params") or {}, default=str)]
        if job.get("app"):
            try:
                texts.append(json.dumps(self.apps.raw_config(job["app"])))
                if job.get("env"):
                    texts.append(json.dumps(self.apps.env_secret_values(job["app"], job["env"])))
            except (KeyError, ValueError, OSError):
                pass
        for name in set(re.findall(r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}", " ".join(texts))):
            value = os.environ.get(name)
            if value and len(value.strip()) >= MIN_MASKED_SECRET and value.strip().lower() not in NOT_SECRET_VALUES:
                values.add(value)
        return values

    def _job_tests(self, job, report, read):
        """The results file of a framework run, read by the reader its format names (result_readers.READERS), into
        the job's tests and step_outcomes: the raw files masked first (NEW-48), the rows after (NEW-22)."""
        params = job.get("params") or {}
        values = self._run_secret_values(job)
        if params.get("results_format") == "pytest-collect":
            report = job.get("log_path") or report        # a collect-only run writes no report: its log lists the tests
        else:
            mask_result_files(Path(report).parent, values)      # NEW-48: raw results.json / junit / output.xml
        more = {"steps_file": Path(report).parent / params["steps_file"]} if params.get("steps_file") else {}
        if params.get("rootdir") and params.get("results_format") == "junit":
            more["rootdir"] = params["rootdir"]       # pytest's rootdir: the classnames are relative to it
        tests, steps = read(report, prefix=f"{params.get('framework')}:",
                            root=params.get("root") or ".", apps=self.apps.names(),
                            default_app=job.get("app"), job_id=job["id"], rel=self.paths.rel,
                            listed=params.get("mode") == "dry", **more)
        if params.get("results_format") != "robot-xml":        # one name for a test, in either way of running it
            tests, steps = identify(tests, steps, published_specs(params.get("root") or "."))
        records = failure_records(tests, steps, job["id"])     # TRI-D: kept in the run's results folder, masked as the rows
        if steps:
            self.store.add_rows("step_outcomes", mask_rows(steps, values))
        write_failures(self._results_folder(job), mask_rows(records, values))
        tests = mask_rows(tests, values)
        job_outcome.add_next_actions(tests, mask_rows(records, values), job_outcome.run_outcome_module(self.paths))   # NEW-130
        return tests

    def _finish_suite_run(self, job):
        try:
            return self._read_suite_run(job)
        finally:      # DEC-32: the typed secrets file is deleted once the results are masked (or could not be read)
            drop_typed_secrets(self._results_folder(job))

    def _drop_typed_secrets_of(self, job):
        """A job of another kind that ends (done, failed, cancelled, found lost at start-up) leaves no typed secrets."""
        drop_typed_secrets(self._results_folder(job))

    def _results_folder(self, job):
        """The run's own results folder (its params): None for a job that kept none (never the whole data root)."""
        rel = (job.get("params") or {}).get("results")
        return self.paths.resolve(rel) if rel else None

    def _read_suite_run(self, job):
        params = job.get("params") or {}
        report, fmt = params.get("results_file"), params.get("results_format")
        out = self.paths.resolve(params.get("results") or "") / (report or "")
        read = RESULT_READERS.get(fmt)
        if read is None:       # a job queued before the results file and format were kept in its params
            self.store.update_job(job["id"], summary={"note": "results format not recorded for this job"
                                                      if not fmt else f"results format {fmt} has no reader"})
            return None
        try:
            tests = self._job_tests(job, out, read)
        except Exception as exc:       # an unreadable report must not lose the job's end
            self.store.update_job(job["id"], summary={"note": f"{report} not read: {exc}"})
            return None
        summary = {"tests": tests, "totals": result_totals(tests), "framework": params.get("framework"),
                   "kind": params.get("kind"),
                   "mode": params.get("mode"), "results": params.get("results"), "excluded": params.get("excluded") or []}
        errors = playwright_errors(out) if fmt == "playwright-json" else []
        if errors:
            values = self._run_secret_values(job)
            errors = summary["errors"] = [mask_text(e, values) for e in errors]
        if params.get("api_tests_left_out"):
            summary["api_tests_left_out"] = params["api_tests_left_out"]
            summary["api_note"] = "The API tests were left out of this run: run them from Run tests, API tests."
        if (out.parent / "report" / "index.html").is_file():           # the execution report (executionReport.ts)
            summary["execution_report"] = "report/index.html"
        if not tests:
            summary["note"] = (errors[0] if errors else
                               f"{params.get('framework')} wrote no {report} or ran no test (see the job log)")
        self._keep_later_runs(job, tests)
        self.store.update_job(job["id"], summary=summary)
        self._name_run_application(job, tests)
        return summary

    def _keep_later_runs(self, job, tests):
        """NEW-247: a live framework run's whole tests kept as runs of the project's built tests they are (a build's
        run, a run on its own: qeip/later_runs.py); each such row gets its "checked" entry. A dry run (a list) or a
        partial row is no run of a test."""
        from qeip import later_runs
        if (job.get("params") or {}).get("mode") == "dry":
            return
        rows = [t for t in tests if isinstance(t, dict) and t.get("source") and not t.get("partial")]
        try:
            states = later_runs.record(self.paths.generated, [((None, self.paths.resolve(t["source"])),
                                                               t.get("run") or t.get("status"), None) for t in rows],
                                       by=f"run {job['id']}")
            if states:
                folders = later_runs.built_tests(self.paths.generated, {i: (None, self.paths.resolve(t["source"]))
                                                                         for i, t in enumerate(rows)})
                for i, folder in folders.items():
                    if folder.name in states:
                        rows[i]["checked"] = states[folder.name]
        except Exception as exc:  # noqa: BLE001 - the run's own results are kept whatever the record does
            self.store.event("ingest_failed", f"later runs not kept: {exc}"[:300], app=job.get("app"),
                             severity="error", ref={"job": job["id"]})

    def _name_run_application(self, job, tests):
        """FWR-B: a run started with no application ("from the test's folder") gets one when it ends, if every one
        of its tests belongs to the same application; the screens then list it under that application."""
        if job.get("app"):
            return
        owners = {t.get("app") for t in tests if isinstance(t, dict)}
        if len(owners) == 1 and None not in owners and "" not in owners:
            app = owners.pop()
            self.store.update_job(job["id"], app=app)
            job["app"] = app                 # the hooks after this one read the job as it now is
