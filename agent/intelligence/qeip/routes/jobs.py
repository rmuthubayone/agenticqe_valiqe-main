"""
Routes: the header's context, and jobs (list, detail, log, steps, stages, start, cancel, build again).

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

import json
import os
import re
import time
from pathlib import Path

from qeip.projects import current as current_project
from qeip.environments import ApprovalNeeded
from qeip.frameworks import suite_reports
from qeip.job_kinds import RUN_KINDS
from qeip.permissions import holds
from qeip.web import ApiError, Response
from qeip.routes.common import LOG_CHUNK, _errors, _int_arg, _job_or_404, _kind_arg


# ---------------- what a person without "exec.logs" gets of a job (SEC-58) ----------------

LOGS = "exec.logs"
TECHNICAL = ("command", "exit_code", "log_path", "pid", "spec")      # the job's fields only exec.logs shows
STAGE_LOGS = ("log", "log_tail")                                     # a test's failure: its stage log and lines
STAGE_LINE = re.compile(r"^ {2}\[\w+\] ")                            # "  [plan] ... ok (3.1s)": a stage's progress
SECTION_LINE = re.compile(r"^\[\d+/\d+\] ")                          # "[1/2] <test>": a test of a batch starts
ADVICE = re.compile(r"\s*(?:What to do\b|Evidence:).*$")


def plain_job(job):
    """The job without its command, exit code, log path and its tests' stage logs (a copy)."""
    out = {k: v for k, v in job.items() if k not in TECHNICAL}
    summary = out.get("summary")
    if isinstance(summary, dict) and isinstance(summary.get("tests"), list):
        tests = []
        for t in summary["tests"]:
            if isinstance(t, dict) and isinstance(t.get("failure"), dict):
                t = {**t, "failure": {k: v for k, v in t["failure"].items() if k not in STAGE_LOGS}}
            tests.append(t)
        out["summary"] = {**summary, "tests": tests}
    out["plain"] = True
    return out


def _without_logs(value):
    """A stage or step detail without its stage logs and log paths, at any depth (a copy)."""
    if isinstance(value, dict):
        return {k: _without_logs(v) for k, v in value.items() if k not in STAGE_LOGS and k != "source_path"}
    if isinstance(value, list):
        return [_without_logs(v) for v in value]
    return value


def plain_rows(rows):
    """Stage or step rows for a person without exec.logs: no report file path, no stage logs in the detail (SEC-61)."""
    out = []
    for row in rows:
        row = {k: v for k, v in row.items() if k != "source_path"}
        detail = row.get("detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = None                       # unreadable: not shown rather than shown raw
        row["detail"] = _without_logs(detail)
        out.append(row)
    return out


def plain_log_lines(text):
    """Of a job's log, the lines written for people: plain lines ("» "), the attention lines ("!! ") without their
    evidence, and the test and stage progress lines (a stage's failure without its detail); no raw output."""
    out = []
    for line in text.splitlines():
        if line.startswith("» ") or SECTION_LINE.match(line):
            out.append(line)
        elif line.startswith("!! "):
            out.append(ADVICE.sub("", line))
        elif STAGE_LINE.match(line):
            out.append(line[:line.index("FAILED") + 6] if "FAILED" in line else line)
    return out


def register_context(k):
    """context."""
    add, p = k.add, k.p

    # ---------------- context ----------------

    def health(req):
        from qeip.service_health import public_health      # open: ids and OK/FAIL only (GAP-104, GAP-21)
        out = public_health(p)
        return Response(json.dumps(out), status=200 if out["ok"] else 503)

    def health_detail(req):
        from qeip.service_health import service_health
        out = service_health(p)
        return Response(json.dumps(out), status=200 if out["ok"] else 503)

    def context(req):
        apps = p.apps.list()
        names = [a["app"] for a in apps]
        default_app = p.settings.get("defaults.app")
        default_app = default_app if default_app in names else (names[0] if names else None)
        app = req.arg("app") if req.arg("app") in names else default_app     # one of another project: the default
        envs = {a["app"]: p.apps.environments(a["app"]) for a in apps}
        env = req.arg("env") or p.settings.get("defaults.env") or "default"
        if app in envs and env not in [e["name"] for e in envs[app]]:
            env = envs[app][0]["name"] if envs[app] else "default"
        pid = current_project()
        active = [j for j in p.store.active_jobs() if not pid or p.projects.job_project(j) == pid]
        return {"apps": apps, "environments": envs, "app": app, "env": env,
                "card": p.app_card(app, env), "active_jobs": len(active),
                "poll_seconds": p.settings.get("ui.poll_seconds"), "port": p.port}

    add("GET", "/api/search", lambda req: p.global_search.search(req.user, req.arg("q")))     # FEA-10
    def links(req):
        """GAP-18: the project's addresses of its defect tracker and test-management tool (no secret, no API call)."""
        return {k: str(p.settings.get(f"links.{k}") or "") for k in ("defect_create", "defect_view", "test_view")}

    add("GET", "/api/links", links)
    add("GET", "/api/health", health)
    add("GET", "/api/health/detail", health_detail)
    add("GET", "/api/context", context)


def register_jobs(k):
    """jobs."""
    add, p = k.add, k.p
    own_job = k.later("own_job")
    result = k.later("result")

    # ---------------- jobs ----------------

    def jobs(req):
        # ?runs=1: the Runs history, every kind of job that is a run (job_kinds.RUN_KINDS, NEW-328), each once
        kind = list(RUN_KINDS) if req.arg("runs") in ("1", "true") else _kind_arg(req)
        limit = _int_arg(req, "limit", 50, 1, 500)
        unassigned = req.arg("unassigned") in ("1", "true")      # also the jobs started with no application (FWR-B)
        if req.arg("before"):
            # a history's older jobs, page by page (UX-05): created at or before that time (the screen leaves out
            # the ones it shows), newest first; the whole history is reachable, not only the newest 500
            try:
                before = float(req.arg("before"))
            except ValueError:
                raise ApiError(400, "before must be a time (seconds)")
            jobs = [{k: v for k, v in j.items() if k != "spec"}
                    for j in p.store.list_jobs(kind=kind, app=req.arg("app"), status=req.arg("status"),
                                               limit=limit, project=current_project(), unassigned=unassigned,
                                               before=before)]
        else:
            jobs = p.store.list_jobs(kind=kind, app=req.arg("app"), status=req.arg("status"), limit=limit,
                                     project=current_project(), unassigned=unassigned)
        jobs = p.build_review.annotate(jobs, req.arg("app"))
        return jobs if holds(req.user, LOGS) else [plain_job(j) for j in jobs]

    def job(req, job_id):
        j = _job_or_404(p, job_id)
        j["log_size"] = Path(j["log_path"]).stat().st_size \
            if j.get("log_path") and Path(j["log_path"]).exists() else 0
        # A build ending at "run": the run job after it, so its page follows the run.
        j["then"] = [{"id": t["id"], "kind": t["kind"], "status": t["status"], "title": t.get("title")}
                     for t in p.store.jobs_after(job_id)]
        # NEW-113: the framework run a discovery run's end queued is what runs next after it
        queued = ((j.get("params") or {}).get("follow_up") or {}).get("queued")
        follow = p.store.get_job(queued) if queued else None
        if follow and all(t["id"] != queued for t in j["then"]):
            j["then"].append({"id": follow["id"], "kind": follow["kind"], "status": follow["status"],
                              "title": follow.get("title")})
        j["finishing"] = p.runner.finishing(job_id)             # ended, its results not in yet (NEW-110)
        j["claude_wait"] = p.model_routing.claude_wait(j)       # "Claude limit reached, resumes at 14:05" (DEC-04)
        if j["kind"] == "build":
            j["review"] = p.build_review.review(j)
        if j["kind"] == "suite" and j.get("summary"):
            # its report links, from its framework family's map (NEW-194)
            j["summary"] = {**j["summary"], "reports": suite_reports(j["summary"])}
        if j["kind"] in ("run", "suite") and any((t or {}).get("next_action") for t in (j.get("summary") or {}).get("tests") or []):
            # NEW-124: each failed test's next action, decided again with the runs since and the pages changed
            from qeip import job_outcome
            outcome = job_outcome.run_outcome_module(p.paths)
            j["next_actions"] = job_outcome.run_next(
                j, outcome, lambda tests: p.run_history.runs(mode=None, tests=tests),
                p.page_scans.pending_rebuilds(j.get("app")))
            j["next_words"] = outcome.notice_line(list(j["next_actions"].values()))     # the notice's, as live.py's
        return j if holds(req.user, LOGS) else plain_job(j)

    def build_preflight(req):
        """Before a build or run starts: the scans a build would use and each test's known risks."""
        app = req.arg("app")
        names = [n for n in (req.arg("tests") or "").split(",") if n]
        if not names:
            names = [t["name"] for t in p.files.tests_overview(p.app_data.owned(app))]
        from qeip.app_figures import page_counts      # PF-C: the one count of a crawl's pages and states
        crawls = []
        for s in (p.app_data.sources(app) if app else [])[:10]:
            counts = page_counts(p.app_data, s)[1]
            crawls.append({"id": s["id"], "at": s["at"], "states": counts["states"], "pages": counts["pages"],
                           "folder": str(s["folder"])})
        return {"scans": p.build_scans(app), "risks": p.build_review.latest_risks(set(names), app),
                "crawls": crawls, "setting_folder": str(p.commands.scans_dir())}

    def _since(req, name):
        value = req.arg(name)
        if value in (None, ""):
            return None
        try:
            return float(value)
        except ValueError:
            raise ApiError(400, f"{name}: seconds since 1970")

    def build_history(req):
        """Build jobs filtered (test, verdict, status, since / until, q) and paged, each with its review."""
        return p.build_review.history(
            app=req.arg("app") or None, test=req.arg("test") or None, verdict=req.arg("verdict") or None,
            status=req.arg("status") or None, since=_since(req, "since"), until=_since(req, "until"),
            q=req.arg("q"), offset=_int_arg(req, "offset", 0), limit=_int_arg(req, "limit", 25, 1, 200))

    def build_trend(req):
        by = req.arg("by") or "day"
        if by not in ("day", "week"):
            raise ApiError(400, "by: day or week")
        days = _int_arg(req, "days", 0, 0, 3650)
        return p.build_review.trend(req.arg("app") or None, by, days or None)

    # ---------------- the learning measure (NEW-77, qeip/learning_measure.py) ----------------

    def learning_section(req):
        by = req.arg("by") or "day"
        if by not in ("day", "week"):
            raise ApiError(400, "by: day or week")
        return p.learning_measure.section(by, _int_arg(req, "days", 0, 0, 3650) or None)

    def learning_cases(req):
        """The start dialog: which tests would be measured and which skipped, with the reason."""
        app = req.arg("app") or None
        if app is not None and app not in p.apps.names():
            raise ApiError(404, f"no application {app}")
        names = [n for n in (req.arg("tests") or "").split(",") if n]
        return p.learning_measure.cases(app, names or None, _int_arg(req, "last", 10, 1, 200))

    def learning_measure(req, measure_id):
        found = p.learning_measure.measure(measure_id)
        if not found:
            raise ApiError(404, f"no learning measure {measure_id}")
        return found

    def learning_fixes(req):
        found = p.learning_measure.fixes()
        return {"fixes": found, "verified": None if found is None else len(found)}

    def learning_start(req):
        body = req.json() or {}
        try:
            ids = p.submit("learning", {k: body[k] for k in ("app", "tests", "last") if k in body})
        except (ValueError, KeyError) as exc:
            if isinstance(exc, KeyError):
                raise ApiError(404, f"unknown application {exc.args[0]}")
            raise _errors(exc)
        return {"jobs": ids}

    def build_picks(req):
        app = req.arg("app") or None
        tests = {t["name"]: t for t in p.files.tests_overview(p.app_data.owned(app))}
        return p.build_review.picks(tests, app, p.page_scans.pending_rebuilds(app))

    def build_again(req, job_id):
        body = req.json()
        try:
            ids = p.build_again(job_id, (body or {}).get("start_at"))
        except LookupError:
            raise ApiError(404, f"no build {job_id}")
        except (ValueError, KeyError) as exc:
            raise _errors(exc)
        return {"jobs": ids}

    def build_compare(req, job_id):
        job = _job_or_404(p, job_id)
        if job["kind"] != "build":
            raise ApiError(404, f"no build {job_id}")
        test = req.arg("test") or next(iter(p.build_review.tests_of(job)), None)
        if not test:
            raise ApiError(400, "test: which test of the build")
        previous = None
        if req.arg("previous"):
            previous = own_job(req, _job_or_404(p, req.arg("previous")))
        return p.build_review.compare(job, test, previous)

    def build_timeline(req):
        test = req.arg("test")
        if not test:
            raise ApiError(400, "test: which test")
        return p.build_review.timeline(test, req.arg("app"))

    def job_log(req, job_id):
        j = _job_or_404(p, job_id)
        path = Path(j["log_path"]) if j.get("log_path") else None
        offset = _int_arg(req, "offset", 0)
        if not path or not path.exists():
            return {"offset": 0, "text": "", "status": j["status"]}
        size = path.stat().st_size
        if offset > size:
            offset = 0
        start = max(offset, size - LOG_CHUNK) if offset == 0 else offset
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(LOG_CHUNK)
        if not holds(req.user, LOGS):
            # whole lines only (a line cut by the chunk is read again next time), and of them the plain ones
            if start > 0 and offset == 0:
                cut = data.find(b"\n") + 1
                start, data = start + cut, data[cut:]
            if start + len(data) < size or j["status"] in ("QUEUED", "RUNNING"):
                data = data[:data.rfind(b"\n") + 1]
            lines = plain_log_lines(data.decode("utf-8", errors="replace"))
            return {"offset": start + len(data), "start": start, "size": size, "plain": True,
                    "text": "".join(line + "\n" for line in lines), "status": j["status"]}
        return {"offset": start + len(data), "start": start, "size": size,
                "text": data.decode("utf-8", errors="replace"), "status": j["status"]}

    def job_cancel(req, job_id):
        _job_or_404(p, job_id)
        ok = p.runner.cancel(job_id)
        if ok:
            p.store.audit("job_cancelled", job_id)
        return {"cancelled": ok}

    def job_rerun(req, job_id):
        """Run again, or run the failed tests again (FWR-D, RUN-E): the job's own request."""
        job = _job_or_404(p, job_id)
        try:
            body = req.json() or {}
            only = body.get("tests") if isinstance(body.get("tests"), list) else None   # NEW-124: one test's Rerun
            ids = p.rerun(job_id, bool(body.get("failed")), only=only)
        except ApprovalNeeded as exc:        # its environment needs approval (GAP-22): the request waits
            return Response(json.dumps({"jobs": [], "approval": exc.approval, "message": exc.args[0]["approval"]}),
                            status=202)
        except KeyError as exc:
            raise ApiError(404, f"unknown application {exc.args[0]}")
        except LookupError:
            raise ApiError(404, f"no job {job_id}")
        except ValueError as exc:
            raise _errors(exc)
        from qeip.rerun import not_repeated, not_rerun
        notes = [not_repeated(job)] + [not_rerun(p.store.get_job(i)) for i in ids]
        return {"jobs": ids, "note": ". ".join(n for n in notes if n) or None}

    def job_selfheal(req, job_id):
        """What the standalone selfheal healed and proposes in a Run job (selfheal_runs.py)."""
        from qeip import selfheal_runs
        job = _job_or_404(p, job_id)
        heal = p.commands.selfheal({"selfheal": True})
        return selfheal_runs.reports(p.paths, job, heal)

    def job_selfheal_decide(req, job_id):
        """Accept, reject or undo one of the job's selfheal proposals: selfheal edits the framework's file."""
        from qeip import selfheal_runs
        job = _job_or_404(p, job_id)
        body = req.json()
        try:
            heal, why = p.commands.selfheal_or_why({"selfheal": True})
            if not heal:
                raise ValueError({"selfheal": why})
            result = selfheal_runs.decide(p.paths, job, heal, p.commands.selfheal_env(heal), body)
        except ValueError as exc:
            raise _errors(exc)
        selfheal_runs.meter(p.store, p.paths, job)       # a decision (describe) may have asked a model
        p.store.audit(f"selfheal_{body.get('decision')}", job_id,
                      after={"report": body.get("report"), "proposal": body.get("proposal"), "ok": result.get("ok"),
                             "message": result.get("message")})
        return result

    def job_steps(req, job_id):
        _job_or_404(p, job_id)
        where = {"job_id": job_id}
        if req.arg("test"):
            where["test"] = req.arg("test")
        rows = p.store.rows("step_outcomes", where, order="test, step_no, id", limit=5000)
        return rows if holds(req.user, LOGS) else plain_rows(rows)

    def job_stages(req, job_id):
        _job_or_404(p, job_id)
        rows = p.store.rows("stage_outcomes", {"job_id": job_id}, order="test, id", limit=5000)
        return rows if holds(req.user, LOGS) else plain_rows(rows)

    def start(kind):
        def handler(req):
            body = req.json()
            try:
                ids = p.submit(kind, body)
            except ApprovalNeeded as exc:        # its environment needs approval (GAP-22): the request waits
                return Response(json.dumps({"jobs": [], "approval": exc.approval, "message": exc.args[0]["approval"]}),
                                status=202)
            except (ValueError, KeyError) as exc:
                if isinstance(exc, KeyError):
                    raise ApiError(404, f"unknown application {exc.args[0]}")
                raise _errors(exc)
            return {"jobs": ids}
        return handler

    add("GET", "/api/jobs", jobs)
    add("GET", "/api/jobs/{job_id}", job)
    add("GET", "/api/jobs/{job_id}/log", job_log)
    add("GET", "/api/jobs/{job_id}/steps", job_steps)
    add("GET", "/api/jobs/{job_id}/stages", job_stages)
    add("POST", "/api/jobs/{job_id}/cancel", job_cancel)
    add("POST", "/api/jobs/{job_id}/rerun", job_rerun)
    add("GET", "/api/jobs/{job_id}/selfheal", job_selfheal)
    add("POST", "/api/jobs/{job_id}/selfheal/decide", job_selfheal_decide)
    add("POST", "/api/crawl", start("crawl"))
    add("POST", "/api/sign-in", start("sign-in"))
    add("POST", "/api/build", start("build"))
    add("GET", "/api/build/preflight", build_preflight)
    add("GET", "/api/build/timeline", build_timeline)
    add("GET", "/api/build/history", build_history)
    add("GET", "/api/build/trend", build_trend)
    add("GET", "/api/build/learning", learning_section)
    add("GET", "/api/build/learning/cases", learning_cases)
    add("GET", "/api/build/learning/fixes", learning_fixes)
    add("GET", "/api/build/learning/measures/{measure_id}", learning_measure)
    add("POST", "/api/build/learning/measure", learning_start)
    add("GET", "/api/build/picks", build_picks)
    # the frameworks a build can publish into, the active one first, with where each one's tests go
    add("GET", "/api/build/targets", lambda req: {"frameworks": p.publish_targets()})
    add("POST", "/api/build/{job_id}/again", build_again)
    add("GET", "/api/build/{job_id}/compare", build_compare)
    add("POST", "/api/run", start("run"))

    # ---------------- approvals of runs on environments (GAP-22, qeip/environments.py) ----------

    DRIVE_OR_UNC = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
    SERVER_FOLDERS = ("/etc/", "/usr/", "/home/", "/var/", "/tmp/", "/root/", "/opt/", "/mnt/", "/srv/",
                      "/proc/", "/sys/", "/Users/", "/Volumes/", "/private/")

    def server_path(text):
        """A drive-letter path, a UNC path, or a '/' path that exists here or sits in the platform's own folders;
        a URL path such as /login and an http(s) URL are not."""
        text = text.strip()
        if DRIVE_OR_UNC.match(text):
            return True
        if not text.startswith("/") or text.startswith("//"):
            return False
        if text.startswith(SERVER_FOLDERS):
            return True
        try:
            return os.path.exists(text)
        except (OSError, ValueError):
            return False

    def plain_request(value, key=""):
        """NEW-39: a kept request as a person without exec.logs may see it: a value under a secret-looking name is
        masked, a server path is left out."""
        from qeip.schema import MASK, SECRET_KEY
        if isinstance(value, dict):
            return {k: plain_request(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [plain_request(v, key) for v in value]
        if value and key and SECRET_KEY.search(key) and not (isinstance(value, str) and value.startswith("${")):
            return MASK
        if isinstance(value, str) and server_path(value):
            return "(server path left out)"
        return value

    def approvals(req):
        status = req.arg("status") or None
        rows = p.environments.approvals(status)
        if not holds(getattr(req, "user", None), "exec.logs"):
            rows = [dict(r, request=plain_request(r.get("request") or {})) for r in rows]
        return {"approvals": rows}

    def decide(decision):
        def handler(req, aid):
            by = req.user["name"] if isinstance(getattr(req, "user", None), dict) else "local"
            try:
                return p.environments.decide(aid, decision, by, p.start_kept)
            except KeyError:
                raise ApiError(404, "no such waiting request in this project")
            except PermissionError as exc:
                raise ApiError(403, str(exc))
            except ValueError as exc:
                raise _errors(exc)
        return handler

    add("GET", "/api/approvals", approvals)
    add("POST", "/api/approvals/{aid}/approve", decide("approve"))
    add("POST", "/api/approvals/{aid}/refuse", decide("refuse"))

    k.share(job=job, start=start)
