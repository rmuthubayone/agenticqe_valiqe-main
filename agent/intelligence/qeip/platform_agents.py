"""
Platform agents: builds, crawls and scans, model checks, health checks and journey tries.
ARC-51: moved out of platform.py with the code unchanged; Platform (qeip/platform.py) holds the
wiring and takes these methods as one class.
"""

from qeip import at_server
from qeip.agent_config import build_step
from qeip.auth import PROJECT
from qeip.jobs import python_exe


# what a build's request gives the run that follows it
BUILD_RUN_KEYS = ("tests", "app", "env", "mode", "browser", "run_timeout", "parallel", "scans_dir", "scans_from",
                  "publish_framework", "framework_root", "framework_kind", "framework_target", "discover",
                  "discover_deny")


def _plain(req):
    """The request as plain values (what the database keeps with a planned follow-up run)."""
    return {k: v for k, v in req.items() if isinstance(v, (str, int, float, bool, list, dict, type(None)))}


class AgentOps:
    def _reapply_test_data(self, job):
        """After a build: values edited in the test data editor go back into the rebuilt data files."""
        tests = (job.get("params") or {}).get("tests")
        names = (self.test_data.edited_tests() if tests in (None, "all") else
                 [t for t in tests if t in self.test_data.edited_tests()])
        for name in names:
            applied = self.test_data.reapply(name)
            if applied:
                self.store.event("test_data_reapplied", f"{name}: {', '.join(applied)}", ref={"job": job["id"]})

    def _reapply_locator_fixes(self, job):
        """After a build: approved locator fixes back into the rebuilt page resources."""
        applied, dropped, unwritten = self.elements.reapply()
        if applied or dropped or unwritten:
            self.store.event("locator_fixes_reapplied",
                             f"applied {len(applied)}, superseded {len(dropped)}"
                             + (f", could not be written {len(unwritten)} (kept)" if unwritten else ""),
                             ref={"job": job["id"], "applied": applied, "superseded": dropped,
                                  "unwritten": {key: self.elements.unwritten.get(key) for key in unwritten}})

    def build_scans(self, app):
        """The scans a build of the application uses when no folder is typed: its latest crawl,
        else the Settings scans folder. {"source", "folder", "id", "at", "states", "pages", "warning"}."""
        src = self.app_data.source(app) if app else None
        if src:
            from qeip.app_figures import page_counts      # PF-C: the one count of a crawl's pages and states
            counts = page_counts(self.app_data, src)[1]
            return {"source": "crawl", "folder": str(src["folder"]), "id": src["id"], "at": src["at"],
                    "states": counts["states"], "pages": counts["pages"], "warning": None}
        folder = self.commands.scans_dir()
        has = folder.is_dir() and next(folder.rglob("*.scan.json"), None) is not None
        return {"source": "setting", "folder": str(folder), "id": None, "at": None, "states": None, "pages": None,
                "warning": None if has else f"no crawl of {app or 'this application'} and no scans in {folder}: "
                                            "the build has nothing to locate the steps on - crawl the application first"}

    def _build_scans(self, req):
        if req.get("scans_dir") or not req.get("app"):
            return req
        scans = self.build_scans(req["app"])
        return dict(req, scans_dir=scans["folder"], scans_from=scans["id"]) if scans["source"] == "crawl" else req

    def build_again(self, job_id, start_at=None, actor="local", tests=None, end_at=None, learn_choice=None):
        """
        The same tests and options as an earlier build (and the run after it with that run's
        options); start_at may change. Its scans: the folder typed then, else the application's
        latest crawl now. tests: only these of its tests; end_at: stop after that step (no run job then), and the
        build never starts fresh nor discards hand edits (a review's choice is published, not built over).
        learn_choice: a choice of an element learned when this build starts (also when it waited for approval).
        """
        job = self.store.get_job(job_id)
        if not job or job["kind"] != "build":
            raise LookupError(job_id)
        p = job.get("params") or {}
        if p.get("scenario"):        # a build of an old script's steps in words (before ARC-26 stage 3)
            raise ValueError({"job": "a build of a script's steps in words: such builds are no longer made"})
        opts = p.get("options") or {}
        req = {k: opts[k] for k in ("start_at", "end_at", "overlap", "fresh", "discard_edits") if k in opts}
        # A build of before the steps were grouped may name a stage inside one ("locate"): its step.
        for key in ("start_at", "end_at"):
            if key in req:
                req[key] = build_step(req[key])
        req.update(tests=tests or p.get("tests") or "all", app=job.get("app") or p.get("app"),
                   env=job.get("env") or p.get("env"))
        if start_at:
            req["start_at"] = build_step(start_at)
        if end_at:
            req["end_at"] = build_step(end_at)
            req["fresh"] = req["discard_edits"] = False
        if learn_choice:
            req["learn_choice"] = learn_choice
        typed = p.get("scans_typed")
        if typed is None:
            # builds before "scans_typed": typed when it was neither a crawl nor the Settings folder
            typed = bool(p.get("scans_dir")) and not p.get("scans_from") \
                and self.paths.resolve(p["scans_dir"]) != self.commands.scans_dir()
        if typed:
            req["scans_dir"] = p["scans_dir"]
        if p.get("publish_to"):
            # into the framework it published into then (an error when that one is gone or hidden)
            req["publish_framework"] = p["publish_to"]
        run = next(iter(self.store.jobs_after(job_id)), None) if not end_at else None
        if run:
            req.update({k: v for k, v in ((run.get("params") or {}).get("options") or {}).items()
                        if k in ("mode", "browser", "run_timeout")})
        return self.submit("build", req, actor)

    def _live_model_rows(self, project):
        """NEW-26: the model use of this project's builds that are running now (ingest.live_model_rows)."""
        from qeip.ingest import live_model_rows
        rows = []
        for job in self.store.rows("jobs", {"status": "RUNNING", "kind": "build"}, limit=50):
            if (job.get("project") or "default") == (project or "default"):
                mark = PROJECT.set(job.get("project"))        # that project's workspace, whoever asks
                try:
                    rows += live_model_rows(self.paths, job)
                finally:
                    PROJECT.reset(mark)
        return rows

    def _build_tick(self, job):
        """GAP-68: while a build runs, its project's monthly limit is looked at (the use so far counts, NEW-26): past
        it, the reason is written to the build's quota file, which the build reads at its next stage boundary and
        stops cleanly; below it (or lifted) the file is removed."""
        mark = PROJECT.set(job.get("project"))
        try:
            self._quota_look(job)
        finally:
            PROJECT.reset(mark)

    def _quota_look(self, job):
        file = self.runner.quota_file(job["id"])
        project = job.get("project") or "default"
        status = self.usage.status(project)
        if status["refused"]:
            if not file.exists():
                text = self.usage._text(project, status)
                file.write_text(text, encoding="utf-8")
                self.store.event("build_quota_stop", f"build {job['id']} will stop at its next stage: {text}",
                                 severity="error", ref={"job": job["id"], "project": project})
        elif file.exists():
            file.unlink()

    def _build_units(self, kind, req):
        """How many tests a build will build (what its estimated use is multiplied by): the picked tests, "all" the
        application's own; 1 for any other job. A request that does not name tests validly is left to its own refusal."""
        if kind != "build" or not isinstance(req, dict):
            return 1
        tests = req.get("tests", "all")
        try:
            if tests in (None, "all"):
                owned = self.app_data.owned(req.get("app"))
                names = [t["name"] for t in self.commands.test_cases() if owned is None or t["name"] in owned]
            else:
                names = [t["name"] for t in self.commands._pick(tests)]
        except (ValueError, TypeError):
            return 1
        return max(len(names), 1)

    def _asks_model(self, kind, req):
        """Whether this job calls a model besides a build: a run that heals with the standalone selfheal (its
        Claude layer). A scenario run (kind e2e / scenarios) calls no model: the scenario runner only replays steps
        already built, and a scenario's build from words is a build job, gated as one."""
        if not isinstance(req, dict):
            return False
        if kind == "run":
            return req.get("api_tests") != "only" and bool(self.commands.selfheal(req))      # API tests have no page: nothing heals
        return False

    def _build_then_run(self, req, specs, actor):
        """
        Builds, each with (ending at "run") its framework's run of the tests it built, queued when the build ends
        (_queue_follow_up) - one path for every framework; what that run is comes from the framework's family map
        ("build_run", e2e/framework_maps): the pipeline's run job (the run stage, with its own discovery rounds), or
        the framework's own runner (frameworks.planned_run). A family whose rounds run first ("rounds") gets, with
        discovery rounds (the Runner's setting), the build's discovery run right after the build: a partial build (a
        step Make concrete or Plan steps left out) runs its steps, the page they end on is captured, and the test is
        made concrete and built again, step by step; the framework's run follows the rounds, and is queued only when
        the rounds' end says it is needed (_queue_follow_up): not when they end with the tests passing, their last
        round was that run.
        """
        from qeip.built_tests import family_part
        ids = []
        ending = [(p.get("options") or {}).get("end_at", "run") == "run" for _t, _a, _e, p in specs]
        build_run = family_part(specs[0][3].get("framework_kind"), "build_run") if specs else {}
        rounds_first = bool(build_run.get("rounds")) and any(ending) and bool(self._discovery_rounds(req))
        runs = []
        if rounds_first or (any(ending) and build_run.get("job") == "pipeline"):
            # the application's own tests only, as the build took them (other_apps left out), and its crawl; a
            # pipeline run is made now too, so a request it refuses is refused before any build is queued
            run_req = {k: req[k] for k in BUILD_RUN_KEYS if k in req}
            runs = self.commands.run(self._own_tests(self._build_scans(run_req)))
        for _title, argv, env, _params in list(specs) + list(runs):
            at_server.check_job("build", argv, env)         # all of them, before the first is queued
        for index, (title, argv, env, params) in enumerate(specs):
            ends_at_run = ending[index]
            if ends_at_run and not rounds_first:
                # NEW-145, NEW-176: the framework's run is queued when the build ends (_queue_follow_up), with the
                # tests it built: 'all' is not known before they are
                params = dict(params, follow_up={"kind": "built", "job": build_run.get("job") or "suite",
                                                 "req": _plain(req), "actor": actor,
                                                 "publish_framework": params["publish_framework"],
                                                 "framework_app": params["framework_app"],
                                                 "tests": params.get("tests")})
            job_id = self._queue("build", req, title, argv, env, params, actor)
            ids.append(job_id)
            if not ends_at_run:
                continue
            if rounds_first:
                # NEW-113: the framework's run is not queued with the discovery run: the discovery run's end decides
                # (_queue_follow_up), so no job is made only to be cancelled.
                d_title, d_argv, d_env, d_params = runs[index]
                d_params = dict(d_params, after_build=job_id)
                if build_run.get("job") != build_run.get("rounds"):        # else the rounds' job is the run itself
                    d_params["follow_up"] = {"kind": "build", "req": _plain(req), "actor": actor, "build": job_id,
                                             "publish_framework": params["publish_framework"],
                                             "framework_app": params["framework_app"], "tests": params.get("tests")}
                ids.append(self._queue("run", req, d_title, d_argv, d_env, d_params, actor, after=job_id))
                continue
        return ids

    def _discovery_rounds(self, req):
        """The run's discovery rounds (the request's, else the Runner's setting)."""
        value = req.get("discover")
        if value in (None, ""):
            value = self.agent_cfg.effective("runner").get("discover")
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _discover_then_playwright(self, req, actor, heal=None, heal_off=None):
        """
        A run in a Playwright framework with discovery rounds. The rounds run each test's Playwright spec
        (orchestrator.stage_run_playwright: no Robot Framework), capture a page the crawl lacked where a step
        fails (playwright_capture.py), and build the test again, which writes its spec again (commands.run).
        The framework's own Playwright run of the tests is not queued with the rounds: when the last round ends,
        _queue_follow_up queues it only if the rounds did not end with the tests passing (rounds that pass already
        ran the tests, so a test that changes the application's data is not run twice). Without rounds, it is the run.
        """
        specs = self.commands.run(self._build_scans(req))
        plan = {"kind": "run", "req": _plain(req), "actor": actor}
        last = len(specs) - 1
        return [self._queue("run", req, title, argv, env, dict(params, follow_up=plan) if i == last else params, actor)
                for i, (title, argv, env, params) in enumerate(specs)]

    def _queue_planned_suite(self, req, framework, app, tests, link, after, actor, quarantined, audit):
        """The framework's own run of a build's tests (frameworks.planned_run), queued: after: a job it waits for
        (the build); link: params that tie it to the jobs it follows. The one place a build's run is queued."""
        from qeip.frameworks import planned_run
        job_dir = self.frameworks.job_dir()
        r_argv, cwd, r_env, r_params, r_title = planned_run(self.frameworks, framework, app, tests, req, job_dir,
                                                            quarantined)
        run_id = self.runner.submit("suite", r_argv, cwd=cwd, env=r_env, app=req.get("app") or None,
                                    env_name=req.get("env") or None, title=r_title,
                                    params=dict(r_params, **link), after=after)
        self.store.audit("job_started", run_id, after={"kind": "suite", "framework": r_params["framework"],
                                                        "suites": r_params["suites"], **audit}, actor=actor)
        return run_id

    def _queue_follow_up(self, job):
        """
        NEW-113 (the discovery run's finish hook: one place for the portal's own lanes and for workers): what runs
        after discovery rounds is decided when they end, never queued first and cancelled later.
        - the run ended DONE: its last round ran the tests and they passed; its results are the run's, nothing
          follows, and its page says so;
        - it ended FAILED (the rounds ended without the tests passing, also a run the platform lost at a restart):
          the framework's own run of the published tests is queued now, linked to the discovery run;
        - a person stopped it: nothing follows.
        The plan (params.follow_up) is kept with the discovery job in the database: it survives a restart, and its
        "decided" mark keeps a second call (a restart's catch-up) from queuing it twice.
        """
        params = job.get("params") or {}
        plan = params.get("follow_up")
        if not isinstance(plan, dict) or plan.get("decided"):
            return
        status = job.get("status")
        queued, note = None, None
        if plan.get("kind") == "built":       # NEW-145: the end of a build that has no rounds
            if status != "DONE":
                note = "nothing follows: the build did not finish"
        elif status == "DONE":
            note = ("the tests passed in its last round, so its results are the run's: the published script was not "
                    "run again (a second run would repeat what the tests change in the application)")
        elif status != "FAILED":
            note = "nothing follows: the run was stopped"
        if not note:
            try:
                queued = self._queue_follow_up_run(job, plan)
            except KeyError as exc:
                note = f"the framework's run could not be queued: {exc.args[0]} is not a framework this project can use"
            except (ValueError, OSError) as exc:
                why = exc.args[0] if exc.args else exc
                note = "the framework's run could not be queued: " + (
                    "; ".join(str(v) for v in why.values()) if isinstance(why, dict) else str(why))
        params = (self.store.get_job(job["id"]) or job).get("params") or {}
        decided = {**plan, "decided": True, **({"queued": queued} if queued else {}), **({"note": note} if note else {})}
        decided.pop("req", None)         # kept only to queue it
        self.store.update_job(job["id"], params={**params, "follow_up": decided})

    def _queue_follow_up_run(self, job, plan):
        """The framework's run the plan names, linked to the discovery run (job); its id."""
        req = plan["req"]
        link = {"after_discovery": job["id"]}
        if plan.get("kind") == "built":
            built = self._built_tests(job, plan.get("tests"))
            if not built:
                raise ValueError({"tests": "the build made no test to run"})
            # the family map's run (an older plan names none: a Playwright framework's, the only one queued so)
            queue = {"suite": self._queue_built_suite, "pipeline": self._queue_built_pipeline_run}[plan.get("job") or "suite"]
            return queue(job, plan, built)
        if plan.get("kind") == "build":
            link["after_build"] = plan["build"]
            return self._queue_planned_suite(req, plan["publish_framework"], plan["framework_app"], plan.get("tests"),
                                             link, None, plan.get("actor") or "local",
                                             list(self.flakiness.quarantined()), {"after_build": plan["build"]})
        heal, heal_off = self.commands.selfheal_or_why(req)
        return self._playwright_run(req, plan.get("actor") or "local", heal=heal, heal_off=heal_off,
                                    link=job["id"])[0]

    def _queue_built_suite(self, build, plan, built):
        """A build's tests run by the framework's own runner (frameworks.planned_run)."""
        return self._queue_planned_suite(plan["req"], plan["publish_framework"], plan["framework_app"], built,
                                         {"after_build": build["id"]}, None, plan.get("actor") or "local",
                                         list(self.flakiness.quarantined()), {"after_build": build["id"]})

    def _queue_built_pipeline_run(self, build, plan, built):
        """A build's tests run by the pipeline's run job (commands.run: the run stage, its discovery rounds its own):
        the tests it built - a build of all runs all but the ones it did not build, in one run job as before."""
        req = plan["req"]
        run_req = {k: req[k] for k in BUILD_RUN_KEYS if k in req}
        if plan.get("tests") in (None, "all"):
            left = sorted(t["name"] for t in self.commands.test_cases() if t["name"] not in set(built))
            run_req = dict(run_req, tests="all", **({"exclude": left} if left else {}))
        else:
            run_req["tests"] = built
        runs = self.commands.run(self._own_tests(self._build_scans(run_req)))
        actor = plan.get("actor") or "local"
        for _title, argv, env, _params in runs:
            at_server.check_job("run", argv, env)
        ids = [self._queue("run", req, title, argv, env, dict(params, after_build=build["id"]), actor)
               for title, argv, env, params in runs]
        return ids[0]

    @staticmethod
    def _built_tests(build, picked):
        """NEW-145: the tests a finished build made (its summary's tests that did not end in error), only those it was
        asked for when it named some."""
        rows = [t for t in (build.get("summary") or {}).get("tests") or [] if isinstance(t, dict)
                and t.get("test") and t.get("status") != "ERROR"]
        names = [t["test"] for t in rows if not isinstance(picked, list) or t["test"] in picked]
        return list(dict.fromkeys(names))

    def _scan_specs(self, req):
        """A one-page scan: validated first, then its inbox item (the staging folder) is made."""
        if req.get("tab") is not None:
            return self._tab_scan_specs(req)
        self.commands.page_scan(req, self.page_scans.root / "_check")
        app, env = req["app"], req.get("env") or "default"
        self._allowed_url(app, env, req.get("url"))
        item = self.page_scans.new_item(app, env, req["url"], origin="scan")
        return self.commands.page_scan(req, self.page_scans.staging(item["id"]))

    def _tab_scan_specs(self, req):
        """A tab open in the scan browser: it must still be open; any address (nothing reaches it again)."""
        self.commands.tab_scan(req, self.page_scans.root / "_check", 0, "")
        tab = self.page_scans.tab(req["tab"])
        if tab is None:
            raise ValueError({"tab": "that tab is not open any more: refresh the list of tabs"})
        note = req.get("note")
        if note is not None and not isinstance(note, str):
            raise ValueError({"note": "text"})
        extra = {"note": note.strip()[:200]} if note and note.strip() else {}
        item = self.page_scans.new_item(req["app"], req.get("env") or "default", tab["url"], origin="tab",
                                        title=tab["title"], tab=req["tab"], **extra)
        return self.commands.tab_scan(req, self.page_scans.staging(item["id"]), self.page_scans.browser_port(),
                                      tab["url"])

    def _recrawl_specs(self, req):
        """A page crawled again (or a new one), N levels of links, into the crawl output the map shows."""
        app = req.get("app")
        if req.get("item"):
            item = self.page_scans._read(req["item"])
            req = dict(req, app=item["app"], env=item.get("env"), url=item["url"])
            app = item["app"]
        if not isinstance(app, str) or not app:
            raise ValueError({"app": "a value is required"})
        self._allowed_url(app, req.get("env") or "default", req.get("url"))
        src = self.app_data.source(app, req.get("source"))
        if src is None:
            raise ValueError({"source": f"{app} has no crawl output: run a crawl first"})
        running = self.page_scans.crawl_running(src["folder"])
        if running:
            raise ValueError({"source": f"crawl job {running['id']} is writing into {src['id']}"})
        specs = self.commands.crawl_url(req, src["folder"], self.page_scans.keep())
        if req.get("item"):
            specs = [(t, a, e, dict(p, item=req["item"])) for t, a, e, p in specs]
        return specs

    def submit_health_check(self, app, limit=None, page_type=None, actor="local", reached=False, per_type=None,
                            with_data=False):
        try:
            self.apps.raw_config(app)
        except KeyError:
            raise ValueError({"app": f"no application {app}"})
        tail, folder, plan = self.crawl_health.prepare(app, limit, page_type, reached, per_type, with_data)
        argv = [python_exe(self.paths.repo)] + tail
        title = f"Health check: {app}, {len(plan['urls'])} page(s)" + (f" of {page_type}" if page_type else "")
        return self._queue("health", {"app": app}, title, argv, {}, {"app": app, "folder": self.paths.rel(folder),
                           "pages": len(plan["urls"]), "page_type": page_type, "reached": reached,
                           "per_type": per_type, "with_data": with_data}, actor)

    def submit_journey_try(self, app, env, journey, actor="local"):
        """A recorded journey's steps replayed the crawler's way, without crawling (recordings.prepare_try)."""
        tail, folder, plan = self.recordings.prepare_try(app, env, journey, self.crawl_health)
        argv = [python_exe(self.paths.repo)] + tail
        return self._queue("journey_try", {"app": app}, f"Try journey {journey} ({app}, {env})", argv, {},
                           {"app": app, "env": env, "journey": journey, "folder": self.paths.rel(folder),
                            "steps": plan["checkpoints"]}, actor)

    def submit_model_probe(self, model, url):
        argv = [python_exe(self.paths.repo), str(self.paths.platform / "qeip" / "model_probe.py"),
                url, model]
        job_id = self.runner.submit("check", argv, cwd=self.paths.repo,
                                    title=f"Model latency: {model}",
                                    params={"model": model, "url": url})
        self.store.audit("job_started", job_id, after={"kind": "check", "model": model})
        return job_id
