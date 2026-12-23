"""
Routes: builds, runs and results - build and execution views, triage, readiness, files of a build.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

from pathlib import Path

from qeip.environments import ApprovalNeeded
from qeip.log_files import require_logs, require_logs_in
from qeip.permissions import holds
from qeip.pipeline_files import RESULT_TYPES
from qeip.projects import BY_PROJECT
from qeip.result_links import SANDBOX
from qeip.usage import QuotaReached
from qeip.web import ApiError, Response
from qeip.routes.common import _errors


def register(k):
    """build / execution views."""
    add, p = k.add, k.p
    job = k.later("job")

    # ---------------- build / execution views ----------------

    add("GET", "/api/tests", lambda req: p.tests_overview(req.arg("app")))
    # ---------------- a step's element, chosen in a build review (ARC-54) ----------------

    def build_of_project(req, job_id, test):
        """(the build, its test) when the build is the request's project's and ran the test; 404 or 403 otherwise."""
        job = p.store.get_job(job_id)
        if not job or job.get("kind") != "build":
            raise ApiError(404, f"no build {job_id}")
        own_job(req, job)
        if not test or test not in p.build_review.tests_of(job):
            raise ApiError(404, f"build {job_id} did not build {test or 'that test'}")
        return job

    def choice_blocked(job, test):
        """Why a choice of an element cannot be made on this build now (plain words), else None."""
        if job.get("status") in ("QUEUED", "RUNNING"):
            return "This build is still running: choose an element when it has finished."
        latest = p.build_review.latest_build(job, test)
        if latest.get("id") != job.get("id"):
            return (f"This is not the latest build of {test}: a choice here would change the newest build's output. "
                    f"Open the latest build to choose an element.")
        return None

    def build_step_elements(req, job_id):
        """The steps of a build's test with the element each acts on; with ?step= (and ?key= when it acts on
        several) the candidates a person can choose from for that step."""
        job = build_of_project(req, job_id, req.arg("test"))
        test = req.arg("test")
        if not req.arg("step"):
            why = choice_blocked(job, test)
            return {"test": test, "steps": p.elements.step_elements(test), "can_choose": why is None, "why": why}
        try:
            return p.elements.step_choices(test, req.arg("step"), req.arg("key") or None, job.get("app"))
        except KeyError:
            raise ApiError(404, f"step {req.arg('step')} does not act on an element of {test}")
        except ValueError as exc:
            raise _errors(exc)

    def build_choose_element(req, job_id):
        """A person's choice of another element for a step: written into the build's output, published again
        through the shared publish engine (a publish-only build of that test), learned (ARC-54), audited."""
        body = req.json() or {}
        job = build_of_project(req, job_id, body.get("test"))
        test, started = body["test"], {}
        why = choice_blocked(job, test)
        if why:
            raise ApiError(409, why)

        def publish(choice):
            try:
                started["jobs"] = p.build_again(job_id, "publish", tests=[test], end_at="publish", learn_choice=choice)
            except ApprovalNeeded as exc:           # its environment needs approval: the request waits
                started["approval"] = exc.approval
                return True
            except LookupError:
                raise ApiError(404, f"no build {job_id}")

        from qeip.commands import job_app      # the application the build was given: its choice is learned there
        from qeip.projects import job_project  # in the build's project
        try:
            change = p.elements.choose_for_step(test, body.get("step"), body.get("selector"), body.get("key") or None,
                                                job.get("app"), build=job_id, publish=publish,
                                                expect=body.get("was"), learn_app=job_app(job),
                                                learn_project=job_project(job))
        except KeyError:
            raise ApiError(404, f"step {body.get('step')} does not act on an element of {test}")
        except (ValueError, OSError) as exc:
            raise _errors(exc)
        p.store.audit("build_element_chosen", job_id, before={"test": test, "step": change["step"],
                                                              "selector": change["was"]},
                      after={"test": test, "step": change["step"], "selector": change["now"],
                             "typed": change["manual"]})
        return {**change, **started}

    add("GET", "/api/build/{job_id}/elements", build_step_elements)
    add("POST", "/api/build/{job_id}/choose-element", build_choose_element)

    # ---------------- a value a test hands on, renamed by a person (NEW-244) ----------------

    def handed_on():
        from qeip.frameworks import agent_module
        return agent_module("handed_on")

    def build_values(req, job_id):
        """The values the build's test hands on to the next steps of a scenario (each step's name and variable, and a
        name a person asked for that its next publish gives it), and whether one can be renamed on this build now."""
        test = req.arg("test")
        job = build_of_project(req, job_id, test)
        why = choice_blocked(job, test)
        return {"test": test, "values": handed_on().values_in(p.paths.generated / test), "can_rename": why is None,
                "why": why}

    def build_rename_value(req, job_id):
        """A person renames a value the build's test hands on, on purpose: kept for the test (handed_on.ask, in its
        generated folder - never in the framework), the test published again (a publish-only build, whose report
        says so and lists the scenarios that take the old name, each with Re-link a person confirms), audited."""
        body = req.json() or {}
        test = body.get("test")
        job = build_of_project(req, job_id, test)
        why = choice_blocked(job, test)
        if why:
            raise ApiError(409, why)
        try:
            change = handed_on().ask(p.paths.generated / test, body.get("step"), body.get("name"))
        except KeyError:
            raise ApiError(404, f"step {body.get('step')} of {test} hands no value on")
        except ValueError as exc:
            raise ApiError(400, str(exc))
        p.store.audit("build_value_renamed", job_id, before={"test": test, "step": change["step"], "name": change["from"]},
                      after={"test": test, "step": change["step"], "name": change["to"]})
        try:
            return {**change, "jobs": p.build_again(job_id, "publish", tests=[test], end_at="publish")}
        except ApprovalNeeded as exc:           # its environment needs approval: the publish waits for it
            return {**change, "approval": exc.approval}
        except (LookupError, ValueError) as exc:
            return {**change, "jobs": [], "note": f"the name is kept; the test is published with it by its next build "
                                                  f"({exc})"}

    add("GET", "/api/build/{job_id}/values", build_values)
    add("POST", "/api/build/{job_id}/rename-value", build_rename_value)

    def result_job(req, test, job_id):
        """RUN-D: the run job whose own result is asked for: a run job of the request's project that ran the test."""
        job = p.store.get_job(job_id)
        if not job or job.get("kind") != "run":
            raise ApiError(404, f"no run {job_id}")
        own_job(req, job)
        if not any(t.get("test") == test for t in (job.get("summary") or {}).get("tests") or []):
            raise ApiError(404, f"job {job_id} did not run {test}")
        return job_id

    def results_list(req):
        """The Run results list: each test's newest result from the project's run history (RES-E)."""
        latest = p.run_history.latest(req.arg("app") or None, mode="live")
        return sorted(latest.values(), key=lambda r: r["at"] or 0, reverse=True)

    def result(req, test):
        job = req.arg("job")
        try:
            return p.files.result(test, result_job(req, test, job) if job else None)
        except KeyError:
            raise ApiError(404, f"no run report for {test}" if not job
                           else f"the result folder of job {job} is gone (it was cleaned up)")

    def _triage_source(req):
        """The source a triage request names: ?source=job:<id> | file:<output.xml>, or ?job=<id>; by default
        the newest finished platform run or framework result."""
        source = req.arg("source") or (f"job:{req.arg('job')}" if req.arg("job") else None)
        if source:
            kind, _, ref = str(source).partition(":")
            if kind == "job":
                job = p.store.get_job(ref)
                if job:
                    own_job(req, job)
            elif kind == "file":
                file_of_project(ref, req.user)
            return source
        return p.triage_agent.newest_failing(req.arg("app"))

    def _triage_report(req, explain):
        source = _triage_source(req)
        if not source:
            return {"source": None, "job": None, "items": [], "groups": [], "counts": {}, "rules": p.triage.rules(),
                    "categories": p.triage.categories(), "pending": 0}
        try:
            report = p.triage_agent.report(source, explain=explain)
        except KeyError:
            raise ApiError(404, f"no such run or result file: {source}")
        report["items"] = [i for g in report["groups"] for i in g["items"]]   # the flat list earlier views read
        return report

    def triage(req):
        return _triage_report(req, explain=False)

    def triage_explain(req):
        """Ask the local model about the failure groups no rule explains (triage.max_model_groups at a time)."""
        body = req.json() or {}
        req_args = dict(source=body.get("source"))
        class Q:                                        # the report reads ?source=; the caller stays the same
            user = getattr(req, "user", None)

            def arg(self, key, default=None):
                return req_args.get(key, default)

            def __getattr__(self, name):
                return getattr(req, name)
        try:
            return _triage_report(Q(), explain=True)
        except QuotaReached as exc:                     # GAP-56: the same clear refusal a build gets, not a 500
            raise _errors(exc)

    def triage_sources(req):
        return {"sources": p.triage_agent.sources(req.arg("app"))}

    def triage_file(req):
        """A file next to a framework result's output.xml (a screenshot, log.html), sandboxed to that folder."""
        try:
            src = p.triage_agent.file_source(req.arg("source") or "")
        except KeyError:
            require_logs(req.user, req.arg("path") or "")
            raise ApiError(404, "not a framework result")
        base = Path(src["path"]).parent.resolve()
        require_logs_in(req.user, base, req.arg("path") or "")
        target = (base / (req.arg("path") or "")).resolve()
        if base not in target.parents:
            raise ApiError(403, "outside the run's results")
        # its pages open sandboxed; from a session, through the folder's results link (NEW-188)
        return p.result_links.respond(req, base, req.arg("path") or "", "/api/triage/file", RESULT_TYPES)

    def triage_rules_put(req):
        try:
            before, after = p.triage.save_rules(req.json().get("rules"))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("config_saved", "triage_rules", before={"rules": before},
                      after={"rules": after})
        return {"ok": True}

    def backends(req):
        w = p.backend_watch
        return {"backends": w.rows or w.check(), "every_minutes": w.minutes()}

    def readiness(req):
        app = req.arg("app")
        if not app:
            raise ApiError(400, "app is required")
        return p.readiness.view(app, req.arg("env") or "default")       # RDY-B: what was last found; no live call

    def readiness_check(req):
        """"Check again": looks now (the only call that reaches the application), keeps the result."""
        app = req.arg("app")
        if not app:
            raise ApiError(400, "app is required")
        return p.readiness.check(app, req.arg("env") or "default")

    def test_data(req, test):
        try:
            return p.files.test_data(test)
        except KeyError:
            raise ApiError(404, f"no test {test}")

    def own_job(req, job):
        """The job, when it is the request's project's; 403 otherwise."""
        user = req.user
        if user and user.get("project") and p.projects.job_project(job) != user["project"]:
            raise ApiError(403, "that job belongs to another project", {"project": "other"})
        return job

    def platform_apps():
        """Every application of the platform: those of the agent's shared folders and of every project's own
        workspace. A workspace project's own list holds only its workspace's, so another project's application
        is told from an unknown name by this one (SEC-32)."""
        from qeip.auth import PROJECT
        names = set()
        for pid in [None] + [x["id"] for x in p.projects.list(archived=True) if x.get("workspace")]:
            mark = PROJECT.set(pid)
            try:
                names.update(p.apps.names(everything=True))
            finally:
                PROJECT.reset(mark)
        return names

    def file_of_project(value, user):
        """A file is served to a member of a project only when its folder states an owner that is the project's
        (SEC-74, an allow-list): a job log of its job (and exec.logs), a crawl config, crawl, scan or recording of
        its application, a test or build folder of its test, a framework it uses, the platform's design notes
        (everyone's). Any other folder - one added later included - is refused (403). Saved sign-in sessions are
        never served. Without a project (sign-in off) the readable folders and secret-name checks of read_file
        still hold."""
        if not isinstance(value, str) or not value:
            return
        target = p.paths.resolve(value).resolve()

        def parts_under(root):
            root = Path(root).resolve()
            return target.relative_to(root).parts if root in target.parents else None

        if parts_under(p.paths.sessions) is not None:
            raise ApiError(403, "saved sign-in sessions are never shown")
        if not user or not user.get("project"):
            return
        name = user.get("project_name")
        other = {"project": "other"}
        mine = {}

        def my_apps():
            if "apps" not in mine:
                mine["apps"] = set(p.apps.names())
            return mine["apps"]

        def app_of(first):
            return first[:-5] if first.endswith(".json") else first.split(".")[0] if "." in first else first

        def known_elsewhere(app):
            if "every" not in mine:
                mine["every"] = platform_apps()
            return app in mine["every"] and app not in my_apps()

        # records kept by project and application (SEC-42): data/by_project/<project>/, exports/by_project/<project>/
        for base in (p.paths.data / BY_PROJECT, p.paths.exports / BY_PROJECT):
            parts = parts_under(base)
            if parts and parts[0] != user["project"]:
                raise ApiError(403, "that file belongs to another project", other)
            if parts:
                return

        def job_log(parts):
            if not holds(user, "exec.logs"):     # a job's raw log: for those who see job logs (SEC-58)
                raise ApiError(403, "job logs are for those who may see them: the job's page shows what happened",
                               {"permission": "exec.logs"})
            job = p.store.get_job(parts[0].split(".")[0])
            if not job or p.projects.job_project(job) != user["project"]:
                raise ApiError(403, "that job belongs to another project", other)

        def application(parts):
            if app_of(parts[0]) not in my_apps():
                raise ApiError(403, f"application {app_of(parts[0])} is not in project {name}", other)

        def recording(parts):
            if not p.recordings.belongs_to(target, my_apps()):
                raise ApiError(403, f"that recording is not one of project {name}'s applications", other)

        def test(parts):
            stem = Path(parts[0]).stem if len(parts) == 1 else parts[0]
            if stem not in p.app_data.project_tests():
                raise ApiError(403, f"test case {stem} is not in project {name}", other)
            require_logs(user, "/".join(parts[1:]))     # a build's stage logs, by name or folder (SEC-62)

        def everyone(parts):
            return

        # each readable folder and its owner; the innermost folder holding the file decides
        owners = [(p.paths.logs, job_log), (p.paths.crawl_configs, application), (p.paths.crawl_out, application),
                  (p.paths.scans_dir, application), (p.paths.recordings_dir, recording),
                  (p.paths.tests_dir, test), (p.paths.generated, test), (p.paths.output / "tests", test),
                  (p.paths.platform / "design", everyone)]
        found = [(len(Path(root).resolve().parts), parts_under(root), check) for root, check in owners]
        found = [f for f in found if f[1]]
        if found:
            _, parts, check = max(found, key=lambda f: f[0])
            check(parts)
            return
        # a framework's files (rows carry "root"): of a framework the project uses; the platform's own folders are
        # never a framework's, also when a framework holds them (the repository itself as one)
        if parts_under(p.paths.agent) is None and parts_under(p.paths.data) is None:
            allowed = {str(Path(f["root"]).resolve()) for f in p.frameworks.list() if f.get("root")}
            holding = []
            for f in p.frameworks.list(everything=True):
                root = Path(f["root"]).resolve() if f.get("root") else None
                if root and (root == target or root in target.parents):
                    holding.append((len(root.parts), root, f["name"]))
            if holding:
                _, root, fw = max(holding)              # the innermost framework holding the file
                if str(root) not in allowed:
                    raise ApiError(403, f"framework {fw} is not in project {name}", other)
                parts = parts_under(root)
                if parts and len(parts) > 1 and parts[0] == "Apps" and known_elsewhere(app_of(parts[1])):
                    raise ApiError(403, f"application {app_of(parts[1])} is not in project {name}", other)
                return
        raise ApiError(403, "that folder states no owner in this project, so its files are not shown", other)

    def _require_logs_for_file(user, value):
        """SEC-62: the file a path really opens, judged below the innermost readable folder holding it."""
        if holds(user, "exec.logs") or not isinstance(value, str) or not value:
            return
        target = p.paths.resolve(value).resolve()
        roots = [Path(r).resolve() for r in p.paths.readable_roots()]
        roots = [r for r in roots if r == target or r in target.parents]
        if not roots:
            return require_logs(user, "")
        root = max(roots, key=lambda r: len(r.parts))
        require_logs_in(user, root, target.relative_to(root).as_posix(), raw=value)

    def file_checks(user, value):
        """The checks of a file /api/file and /api/raw serve: the project's (SEC-74), the logs right (SEC-62), a
        folder the platform may read and no secret file (PermissionError: 403; ValueError: 400)."""
        file_of_project(value, user)
        _require_logs_for_file(user, value)
        try:
            p.files.readable(value)
        except PermissionError as exc:
            raise ApiError(403, str(exc))
        except ValueError as exc:
            raise ApiError(400, str(exc))

    def read_file(req):
        file_checks(req.user, req.arg("path"))
        try:
            return p.files.read_file(req.arg("path"))
        except PermissionError as exc:
            raise ApiError(403, str(exc))
        except FileNotFoundError:
            raise ApiError(404, "file not found")
        except ValueError as exc:
            raise ApiError(400, str(exc))

    def raw_file(req):
        """A file opened in a new tab: a page (Robot's log.html / report.html) as every result page is, sandboxed
        and, from a session, through a results link of its folder, where its relative links (the other page, its
        screenshots) open with each file checked as this route checks it (NEW-190); other text as plain text."""
        info = read_file(req)
        if info["suffix"] == ".html":
            target = p.paths.resolve(req.arg("path")).resolve()
            return p.result_links.respond(req, target.parent, target.name, "/api/raw", RESULT_TYPES,
                                          guard=lambda user, file: file_checks(user, str(file)))
        return Response(info["text"], content_type="text/plain; charset=utf-8",
                        headers={"Content-Security-Policy": SANDBOX})

    def result_file(req, test, path, job=None):
        """A file of the test's Robot results: log.html / report.html open with their screenshots; with a job, of
        the results that run job kept."""
        require_logs(req.user, path)
        try:
            if job:
                result_job(req, test, job)
            base = p.files.job_result(test, job)[1] if job else p.files.results_dir(test)
            if base is not None:
                require_logs_in(req.user, base, path)
            p.files.result_file(test, path, job)            # the test's, inside its folder, a type it serves
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except PermissionError as exc:
            raise ApiError(403, str(exc))
        except FileNotFoundError:
            raise ApiError(404, "file not found")
        # Robot's pages need their scripts; sandboxed, they cannot reach the platform's API. From a session they
        # open through the folder's results link, where log.html and report.html reach each other (NEW-188).
        route = "/api/results/{test}/jobs/{job}/files/{path:path}" if job else "/api/results/{test}/files/{path:path}"
        return p.result_links.respond(req, base, path, route, RESULT_TYPES)

    add("GET", "/api/backends", backends)
    add("GET", "/api/results", results_list)
    add("GET", "/api/results/{test}", result)
    add("GET", "/api/results/{test}/files/{path:path}", result_file)
    add("GET", "/api/results/{test}/jobs/{job}/files/{path:path}", lambda req, test, job, path: result_file(req, test, path, job))

    k.share(file_of_project=file_of_project, own_job=own_job, platform_apps=platform_apps, raw_file=raw_file, read_file=read_file, readiness=readiness, readiness_check=readiness_check, result=result, test_data=test_data, triage=triage, triage_explain=triage_explain, triage_file=triage_file, triage_rules_put=triage_rules_put, triage_sources=triage_sources)
