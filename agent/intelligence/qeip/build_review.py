"""
Build review (4.4.1): what a build job means for its tests, beyond its exit status.

A build ends BUILT when it published code; whether that code works is the
run after it (the run job started with params.after_build). Each build gets:

- verdict: one state and line per test - "built · run passed", "built · run
  failed at step 24 Click Reward Option: …", "partial", "failed at plan: …"
- risks: the build's own warnings that predict a failing run (ingest.build_risks;
  older builds: read from their log)
- quality: local-model and Claude calls, supervisor findings and fixes
- failure: why a failed build failed, in words, from its summary or its log
- stages: each stage's time, whether it reused its earlier result, and why
  the plan or locate ran again ("the test case changed", "code changed: …")

and per test a timeline of its builds and runs; before a build or run starts,
the preflight: the scans the build will use and each test's known risks. The
history filtered and paged, the trend per day or week (time by stage, passed
after build, model calls), and the quick picks of the start form. A build
compared with the previous build of its test: numbers, risks, supervisor
findings and steps.

Usage:
    review = BuildReview(store)
    review.annotate(jobs)                       # build jobs get "review"
    review.preflight(["Logged_in"], source)     # scans + known risks per test
    review.timeline("Logged_in", app="shop")
    review.history(app="shop", test="Logged_in", verdict="run_failed")
    review.trend(app="shop", by="week")
    review.compare(build, "Logged_in")          # what changed since its previous build
"""

import datetime
import re
import statistics
import time
from pathlib import Path

from qeip.agent_config import stage_title
from qeip import partial_run
from qeip.ingest import MAX_RISK_TEXT, classify_warning, not_crawled_risk
from qeip.projects import current      # the request's project: its own builds and runs only (SEC-31)
from qeip.usage import BACKENDS, _add, _blank, _round, usage_rows

ACTIVE = ("QUEUED", "RUNNING")
MAX_JOBS = 500
MAX_MESSAGE = 160
LOCATED = {"MATCH", "PAGE_TEXT", "PAGE_STATE"}     # a step's element was found; NOT_REQUIRED steps need none
NO_ELEMENT = "NOT_REQUIRED"

# The orchestrator's log lines (orchestrator.py print_summary and the stage lines).
SECTION = re.compile(r"^\[(\d+)/(\d+)\] (.+?)\s*$", re.M)
WARNING_LINE = re.compile(r"^ {4}(\w+) warning: (.+)$", re.M)
NOT_CRAWLED = re.compile(r"WARNING steps in no crawled state: \[([\d, ]+)\]")
MODEL_LINE = re.compile(r"^ {2}Model : (\d+) calls, (\d+) prompt \+ (\d+) output tokens", re.M)
ERROR_LINE = re.compile(r"^ {2}(?:ERROR: |Partial: )(.+)$", re.M)
BLOCKING_LINE = re.compile(r"^ {4}\w+: BLOCKING (.+)$", re.M)
STAGE_FAILED = re.compile(r"^ {2}\[(\w+)\] \.\.\. FAILED", re.M)
EXCEPTION = re.compile(r"^(\w+(?:Error|Exception)): (.+)$", re.M)
STAGE_LINE = re.compile(r"^ {2}\[\w+\] \.\.\. ", re.M)
# A run's "    failed at: step 24 Click Reward Option - TimeoutError: …" (or without the step).
FAILED_AT = re.compile(r"^ {4}failed at: (?:step (\S+)(?: \(in its pre-action\))? )?(.+?) - (.+)$", re.M)
# "  [plan] ... ok (173.9s)", "  [plan] ... ok (inputs unchanged, capability_plan.json reused)"
STAGE_OK = re.compile(r"^ {2}\[(\w+)\] \.\.\. ok \((?:([\d.]+)s|.+)\)\s*$", re.M)
RUNS_AGAIN = re.compile(r"^ {2}\[(\w+)\] runs again: (.+?)\s*$", re.M)
STATE_ORDER = ["failed", "run_failed", "partial", "cancelled", "running", "built", "passed"]


def short(text, limit=MAX_MESSAGE):
    # Playwright's "… Timeout 30000ms exceeded. Call log: - waiting for …": the call log is for the run's page
    text = " ".join(str(text or "").split()).split(" Call log:")[0]
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _median(values):
    return round(statistics.median(values), 1) if values else None


def _summarize(rows):
    """The trend of a set of test builds (BuildReview.trend rows)."""
    states, stages, reasons = {}, {}, {}
    plan_ran = plan_reused = 0
    for r in rows:
        states[r["state"]] = states.get(r["state"], 0) + 1
        for stage, s in r["stages"].items():
            if s.get("seconds") is not None:
                stages.setdefault(stage, []).append(s["seconds"])
        plan = r["stages"].get("plan")
        if plan:
            plan_reused += 1 if plan.get("reused") else 0
            plan_ran += 0 if plan.get("reused") else 1
            for why in plan.get("rerun") or []:
                key = why.split(":")[0]
                reasons[key] = reasons.get(key, 0) + 1
    local = [r["local"] for r in rows if r["local"] is not None]
    claude = [r["claude"] for r in rows if r["claude"] is not None]
    with_run = sum(states.get(s, 0) for s in ("passed", "run_failed", "partial"))
    return {"builds": len(rows), "states": states, "passed": states.get("passed", 0),
            "run_failed": states.get("run_failed", 0), "failed": states.get("failed", 0), "with_run": with_run,
            "pass_share": round(100 * states.get("passed", 0) / with_run, 1) if with_run else None,
            "median_seconds": _median([r["seconds"] for r in rows if r["seconds"] is not None]),
            "stage_median": {s: _median(v) for s, v in stages.items()},
            "plan_ran": plan_ran, "plan_reused": plan_reused, "plan_reasons": reasons,
            "local_calls": round(statistics.mean(local), 1) if local else None,
            "claude_calls": round(statistics.mean(claude), 1) if claude else None}


def _diff(old, new):
    """{"added": [...], "gone": [...]} of two lists of texts."""
    return {"added": [x for x in new if x not in old], "gone": [x for x in old if x not in new]}



def period_start(ts, by="day"):
    """The calendar day of a time, or with by="week" the Monday of its week, as a date: the start that labels a period.
    The one period rule of the Build trend (SOL-C)."""
    day = datetime.date.fromtimestamp(ts)
    return day - datetime.timedelta(days=day.weekday()) if by == "week" else day

class BuildReview:
    def __init__(self, store):
        self.store = store
        self._logs = {}

    # ---------------- logs ----------------

    def _log(self, job):
        """A job's log text, cached by its size and time (logs only grow while the job runs)."""
        path = Path(job["log_path"]) if job.get("log_path") else None
        if path is None or not path.exists():
            return ""
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in self._logs:
            if len(self._logs) > 200:
                self._logs.clear()
            self._logs[key] = path.read_text(encoding="utf-8", errors="replace")
        return self._logs[key]

    def _sections(self, job):
        """{test: its part of the log}: a batch build prints "[1/2] <test>" before each test."""
        text = self._log(job)
        marks = list(SECTION.finditer(text))
        if not marks:
            tests = [t.get("test") for t in (job.get("summary") or {}).get("tests") or [] if t.get("test")]
            return {tests[0]: text} if len(tests) == 1 else {None: text}
        return {m.group(3): text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))]
                for i, m in enumerate(marks)}

    def _log_risks(self, text):
        risks = []
        crawl = NOT_CRAWLED.search(text)
        if crawl:
            risks.append(not_crawled_risk([int(s) for s in crawl.group(1).split(",") if s.strip()]))
        seen = set()
        for stage, warning in WARNING_LINE.findall(text):
            kind = classify_warning(warning)
            if kind and warning not in seen:
                seen.add(warning)
                risks.append({"kind": kind, "stage": stage, "steps": None, "text": warning[:MAX_RISK_TEXT]})
        return risks

    # ---------------- one build ----------------

    def risks(self, job, test):
        """The build's risks for one test: its summary's, else read from its log (builds before risks were kept)."""
        for t in (job.get("summary") or {}).get("tests") or []:
            if t.get("test") == test and "risks" in t:
                return t["risks"] or []
        sections = self._sections(job)
        return self._log_risks(sections.get(test) or sections.get(None) or "")

    def failure(self, job):
        """Why a failed or cancelled build stopped: {"stage", "text", "lines"}."""
        if job["status"] == "CANCELLED":
            return {"stage": None, "text": "cancelled" + ("" if job.get("started_at") else " before it started"), "lines": []}
        for t in (job.get("summary") or {}).get("tests") or []:
            f = t.get("failure")
            if f:
                where = f"step {f['first_step']} · " if f.get("first_step") else ""
                return {"stage": f.get("stage"), "text": short(f"{where}{f.get('message') or t.get('error') or ''}"),
                        "lines": [short(s.get("cause") or "", 240) for s in f.get("steps") or [] if s.get("cause")][:5]}
            if t.get("error"):
                # "plan failed (exit 1); see …": the log's BLOCKING lines say why
                blocking = BLOCKING_LINE.findall(self._log(job))
                return {"stage": (t.get("failed_stages") or [None])[0],
                        "text": short(blocking[0] if blocking else t["error"]),
                        "lines": [short(x, 240) for x in blocking[1:6]] + ([short(t["error"], 240)] if blocking else [])}
        text = self._log(job)
        if not text:
            return {"stage": None, "text": "did not start: no log was written", "lines": []}
        if not STAGE_LINE.search(text) and not EXCEPTION.search(text):
            return {"stage": None, "text": "stopped before its first stage: nothing after the start header", "lines": []}
        stage = STAGE_FAILED.search(text)
        lines = BLOCKING_LINE.findall(text) or ERROR_LINE.findall(text)
        exc = EXCEPTION.findall(text)
        if exc:
            kind, message = exc[-1]
            return {"stage": stage.group(1) if stage else None, "text": short(f"crashed: {kind}: {message}"),
                    "lines": [short(x, 240) for x in lines[:5]]}
        if lines:
            return {"stage": stage.group(1) if stage else None, "text": short(lines[0]),
                    "lines": [short(x, 240) for x in lines[1:6]]}
        return {"stage": stage.group(1) if stage else None,
                "text": f"exit code {job.get('exit_code')}: see the log", "lines": []}

    def stages(self, job, test):
        """{stage: {"seconds", "reused", "rerun"}} of one test's build: its summary's, else read from its log."""
        t = next((x for x in (job.get("summary") or {}).get("tests") or [] if x.get("test") == test), {})
        if t.get("stages"):
            return {s: {"seconds": x.get("seconds"), "reused": bool(x.get("reused")), "rerun": x.get("rerun")}
                    for s, x in t["stages"].items()}
        sections = self._sections(job)
        text = sections.get(test) or sections.get(None) or ""
        out = {}
        for stage, seconds in STAGE_OK.findall(text):
            out[stage] = {"seconds": float(seconds) if seconds else 0.0, "reused": not seconds, "rerun": None}
        for stage, why in RUNS_AGAIN.findall(text):
            out.setdefault(stage, {"seconds": None, "reused": False})["rerun"] = why.split("; ")
        return out

    def quality(self, job, test):
        """Model calls, supervisor fixes and stage times of one test's build."""
        t = next((x for x in (job.get("summary") or {}).get("tests") or [] if x.get("test") == test), {})
        model = t.get("model")
        if model is None:
            m = MODEL_LINE.search(self._sections(job).get(test) or self._log(job))
            model = {"calls": int(m.group(1)), "total_tokens": int(m.group(2)) + int(m.group(3)),
                     "by_stage": None, "by_backend": None} if m else None
        sup = t.get("supervisor") or {}
        by_stage = {}
        for f in sup.get("list") or []:
            row = by_stage.setdefault(f.get("stage") or "-", {"found": 0, "fixed": 0})
            row["found"] += 1
            row["fixed"] += 1 if f.get("outcome") == "fixed" else 0
        claude = t.get("claude") or {}
        return {"model": model, "claude_calls": claude.get("calls"), "claude_tokens": claude.get("total_tokens"),
                "findings": sup.get("findings"), "fixed": sup.get("fixed"), "fixes_by_stage": by_stage,
                "stages": self.stages(job, test)}

    def _run_failure(self, run, test):
        t = next((x for x in (run.get("summary") or {}).get("tests") or [] if x.get("test") == test), None)
        if t and t.get("run_failure"):
            return t["run_failure"]
        rows = self.store.rows("step_outcomes", {"job_id": run["id"], "test": test, "result": "FAIL"},
                               order="step_no, id", limit=1)
        if rows:
            r = rows[0]
            return {"label": (r.get("detail") or {}).get("label") or r.get("step_no"),
                    "keyword": r.get("step_text") or r.get("keyword"), "message": short(r.get("message"), MAX_RISK_TEXT)}
        # Robot failed outside the steps the run report maps (every step PASS): its log names where.
        sections = self._sections(run)
        found = FAILED_AT.search(sections.get(test) or sections.get(None) or self._log(run))
        if found:
            return {"label": found.group(1), "keyword": found.group(2), "message": short(found.group(3), MAX_RISK_TEXT)}
        return None

    def test_verdict(self, build, run, test, built):
        """{state, text} of one test of a build: the build's outcome, then its run's."""
        if build["status"] in ACTIVE:
            return {"state": "running", "text": "building"}
        if build["status"] in ("FAILED", "CANCELLED") or (built and built.get("status") == "ERROR"):
            f = self.failure(build)
            state = "cancelled" if build["status"] == "CANCELLED" else "failed"
            where = f"failed at {stage_title(f['stage'])}: " if f.get("stage") and state == "failed" else ("failed: " if state == "failed" else "")
            return {"state": state, "text": where + f["text"]}
        if run is None:
            ends = ((build.get("params") or {}).get("options") or {}).get("end_at", "run")
            return {"state": "built", "text": "built · not run" + (f" (the build ended at {ends})" if ends != "run" else "")}
        if run["status"] in ACTIVE:
            return {"state": "running", "text": "built · run " + ("waiting" if run["status"] == "QUEUED" else "in progress")}
        if run["status"] == "CANCELLED":
            return {"state": "built", "text": "built · run cancelled"}
        rt = next((x for x in (run.get("summary") or {}).get("tests") or [] if x.get("test") == test), None)
        if rt is None:
            return {"state": "run_failed", "text": "built · run did not start or wrote no result"}
        counts = rt.get("step_counts") or {}
        total = sum(counts.values())
        result = rt.get("run") or rt.get("status")
        if result == "PASS":
            part = partial_run.of_test(rt)           # worked out once, when the run was ingested
            if part:
                return {"state": "partial", "text": f"built · run passed only the {part['ran']} of {part['total']} steps that ran"}
            checked = rt.get("checked") or {}     # NEW-247: checked twice only after a second pass
            return {"state": "passed", "text": "built · run passed" + (f" ({total} steps)" if total else "")
                    + (f" · {checked['state']}" + ("" if checked.get("ready") else
                                                   ": its next run, or its first scenario run, is the second pass")
                       if checked.get("state") else ""),
                    "ready": bool(checked.get("ready"))}
        fail = self._run_failure(run, test)
        if fail:
            step = f"step {fail['label']} " if fail.get("label") else ""
            checked = rt.get("checked") or {}     # NEW-247: it passed before - what varied at the step
            again = (f" (passed before; varied: {', '.join(map(str, checked.get('varying') or [])) or 'not known'})"
                     if checked.get("passed_before") else "")
            return {"state": "run_failed",
                    "text": short(f"built · run failed at {step}{fail.get('keyword') or ''}{again}: "
                                  f"{fail.get('message') or ''}")}
        return {"state": "run_failed", "text": "built · run failed, but no step is marked failed (see the run log)"}

    # ---------------- lists ----------------

    def _runs_by_build(self, app=None):
        """{build id: its run job}: params.after_build, else (older jobs) the run with the same id time."""
        runs = self.store.list_jobs(kind="run", app=app, limit=MAX_JOBS, project=current())
        by_build, by_time = {}, {}
        for r in runs:
            after = (r.get("params") or {}).get("after_build")
            if after:
                by_build.setdefault(after, r)
            else:
                by_time.setdefault(r["id"][:15], r)
        return by_build, by_time

    def review(self, build, runs=None):
        """The review of one build job: per test its verdict, risks and quality."""
        by_build, by_time = runs or self._runs_by_build(build.get("app"))
        run = by_build.get(build["id"]) or by_time.get(build["id"][:15])
        summary = build.get("summary") or {}
        tests = [t.get("test") for t in summary.get("tests") or [] if t.get("test")]
        if not tests:
            picked = (build.get("params") or {}).get("tests")
            tests = picked if isinstance(picked, list) and picked else [None]
        rows = []
        for test in tests:
            built = next((t for t in summary.get("tests") or [] if t.get("test") == test), None)
            rows.append({"test": test, **self.test_verdict(build, run, test, built),
                         "risks": self.risks(build, test) if test and build["status"] == "DONE" else [],
                         "method_edits": (built or {}).get("method_edits") or [],
                         # NEW-279: the files its publish wrote, the other tests' calls it updated, those to look at
                         "publish": (built or {}).get("publish"),
                         # NEW-244: the scenarios that take a value by a name a build changed, each with Re-link
                         "renamed_values": (built or {}).get("renamed_values") or [],
                         "quality": self.quality(build, test) if test else None})
        state = min((r["state"] for r in rows), key=STATE_ORDER.index)
        return {"state": state, "run": {"id": run["id"], "status": run["status"]} if run else None,
                "tests": rows, "failure": self.failure(build) if build["status"] in ("FAILED", "CANCELLED") else None}

    def annotate(self, jobs, app=None):
        """Adds "review" to each build job of a list (one look-up of the runs for all)."""
        builds = [j for j in jobs if j.get("kind") == "build"]
        if builds:
            runs = self._runs_by_build(app)
            for job in builds:
                job["review"] = self.review(job, runs)
        return jobs

    def timeline(self, test, app=None):
        """A test's builds (newest first), each with its run's outcome, risks and quality."""
        builds = [b for b in self.store.list_jobs(kind="build", app=app, limit=MAX_JOBS, project=current())
                  if test in [t.get("test") for t in (b.get("summary") or {}).get("tests") or []]
                  or test in ((b.get("params") or {}).get("tests") or [])
                  or (b.get("params") or {}).get("tests") == "all"]
        runs = self._runs_by_build(app)
        out = []
        for b in builds:
            review = self.review(b, runs)
            row = next((r for r in review["tests"] if r["test"] == test), None)
            if row is None:
                continue
            t = next((x for x in (b.get("summary") or {}).get("tests") or [] if x.get("test") == test), {})
            out.append({"build": b["id"], "at": b.get("started_at") or b.get("created_at"), "status": b["status"],
                        "seconds": t.get("seconds"), "steps": t.get("steps"), "located": t.get("located"),
                        "run": review["run"], **row})
        return {"test": test, "builds": out,
                "passed": sum(1 for r in out if r["state"] == "passed"),
                "run_failed": sum(1 for r in out if r["state"] == "run_failed")}

    @classmethod
    def tests_of(cls, build):
        return cls._tests_of(build)

    @staticmethod
    def _tests_of(build):
        names = [t.get("test") for t in (build.get("summary") or {}).get("tests") or [] if t.get("test")]
        picked = (build.get("params") or {}).get("tests")
        return names or (picked if isinstance(picked, list) else [])

    def history(self, app=None, test=None, verdict=None, status=None, since=None, until=None, q=None,
                offset=0, limit=25):
        """
        Build jobs newest first, each with its review, filtered: a test (its verdict is then that
        test's), a verdict, a status, created in [since, until), words in the id, title or verdict.
        {"jobs": one page, "total", "counts": {verdict: n} before the verdict filter, "tests": every
        test built}.
        """
        runs = self._runs_by_build(app)
        rows, tests = [], set()
        words = (q or "").strip().lower()
        for b in self.store.list_jobs(kind="build", app=app, limit=MAX_JOBS, project=current()):
            names = self._tests_of(b)
            tests.update(names)
            at = b.get("created_at") or 0
            if (test and test not in names) or (status and b["status"] != status) \
                    or (since and at < since) or (until and at >= until):
                continue
            b["review"] = review = self.review(b, runs)
            mine = next((r for r in review["tests"] if r["test"] == test), None) if test else None
            b["state"] = mine["state"] if mine else review["state"]
            if words and words not in " ".join([b["id"], b.get("title") or ""]
                                               + [r["text"] for r in review["tests"]]).lower():
                continue
            rows.append(b)
        counts = {}
        for b in rows:
            counts[b["state"]] = counts.get(b["state"], 0) + 1
        if verdict:
            rows = [b for b in rows if b["state"] == verdict]
        return {"jobs": rows[offset:offset + limit], "total": len(rows), "counts": counts, "tests": sorted(tests)}

    def trend(self, app=None, by="day", days=None):
        """
        Finished builds per day (or week, from Monday), one row per test built: how many, their
        verdicts, the share that passed the run after them, median build time and median time of
        each stage, how often the plan ran or was reused and why, local-model and Claude calls per
        build. {"by", "periods": [...], "total": the same over the whole range}.
        """
        since = time.time() - days * 86400 if days else None
        runs = self._runs_by_build(app)
        rows, day_of = [], {}
        for b in self.store.list_jobs(kind="build", app=app, limit=MAX_JOBS, project=current()):
            at = b.get("started_at") or b.get("created_at")
            if b["status"] in ACTIVE or not at or (since and at < since):
                continue
            day = period_start(at, by)
            day_of[b["id"]] = day
            review = self.review(b, runs)
            built = {t.get("test"): t for t in (b.get("summary") or {}).get("tests") or []}
            for row in review["tests"]:
                seconds = (built.get(row["test"]) or {}).get("seconds")
                if seconds is None and len(review["tests"]) == 1 and b.get("ended_at") and b.get("started_at"):
                    seconds = b["ended_at"] - b["started_at"]
                q = row.get("quality") or {}
                rows.append({"day": day, "state": row["state"], "stages": q.get("stages") or {},
                             "seconds": seconds if b["status"] == "DONE" else None,
                             "local": (q.get("model") or {}).get("calls"), "claude": q.get("claude_calls")})
        steps, calls = self._ledger("step_outcomes", day_of), self._ledger("model_calls", day_of)
        days_seen = sorted({r["day"] for r in rows})
        return {"by": by, "periods": [dict(start=d.isoformat(), **_summarize([r for r in rows if r["day"] == d]),
                                           **self._quality([x for x in steps if day_of[x["job_id"]] == d],
                                                           [x for x in calls if day_of.get(x["job_id"]) == d]))
                                      for d in days_seen],
                "total": {**_summarize(rows), **self._quality(steps, calls)}}

    def _ledger(self, table, day_of):
        """The project's ledger rows of the builds in day_of {build id: period}, read through the store's project
        filter, so another project's builds never appear."""
        ids, out = list(day_of), []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            out += self.store.job_rows(table, current(), {"job_id": chunk}, order="id", limit=100000)
        return [r for r in out if r["job_id"] in day_of]

    @staticmethod
    def _quality(steps, calls):
        """Steps located and the model's use per stage and backend (local model, Claude) of a set of builds, the
        model rows read and added up as the Usage screen reads them (usage.usage_rows, usage._add)."""
        need = [s for s in steps if s.get("locate") and s["locate"] != NO_ELEMENT]
        found = sum(1 for s in need if s["locate"] in LOCATED)
        groups = {}
        for r in usage_rows(calls):
            if r["backend"] in BACKENDS:
                _add(groups.setdefault((r["stage"], r["backend"]), _blank()), r, 0)
        model = [{"stage": st, "backend": b, **_round(g)} for (st, b), g in sorted(groups.items())]
        return {"steps_need": len(need), "steps_located": found,
                "steps_located_share": round(100.0 * found / len(need), 1) if need else None,
                "model": model,
                "model_totals": {k: sum(g[k] for g in model) for k in ("calls", "failed", "tokens")}
                                | {"seconds": round(sum(g["seconds"] for g in model), 1)}}

    def last_runs(self, tests, app=None):
        """{test: {"result", "at", "job"}} of each test's latest finished run."""
        last = {}
        for r in self.store.list_jobs(kind="run", app=app, limit=MAX_JOBS, project=current()):
            if r["status"] in ACTIVE:
                continue
            for t in (r.get("summary") or {}).get("tests") or []:
                name = t.get("test")
                if name in tests and name not in last:
                    last[name] = {"result": t.get("run") or t.get("status"), "at": r.get("ended_at") or r.get("started_at"),
                                  "job": r["id"]}
        return last

    def picks(self, tests, app=None, flagged=None):
        """Quick picks of the build form: tests whose latest run failed, tests never built,
        tests the latest crawl or saved page scans flagged (flagged: {test: [changes]})."""
        last = {n: r["result"] for n, r in self.last_runs(tests, app).items()}
        return {"run_failed": sorted(n for n, result in last.items() if result not in ("PASS", None)),
                "not_built": sorted(n for n, t in tests.items() if not t.get("published")),
                "flagged": {n: changes for n, changes in (flagged or {}).items() if n in tests}}

    def latest_build(self, build, test):
        """The newest build of the test (of the build's project), whatever its state: the one whose output the
        test's files are."""
        found = [b for b in self.store.list_jobs(kind="build", app=build.get("app"), limit=MAX_JOBS,
                                                 project=build.get("project") or "default")
                 if test in self._tests_of(b)]
        return max(found, key=lambda b: (b.get("created_at") or 0, b.get("id") or 0), default=build)

    def previous_build(self, build, test):
        """The finished build of the test before this one, or None."""
        for b in self.store.list_jobs(kind="build", app=build.get("app"), status="DONE", limit=MAX_JOBS,
                                     project=build.get("project") or "default"):     # the build's own project
            if (b.get("created_at") or 0) < (build.get("created_at") or 0) and test in self._tests_of(b):
                return b
        return None

    def _side(self, build, test, runs):
        review = self.review(build, runs)
        row = next((r for r in review["tests"] if r["test"] == test), {})
        t = next((x for x in (build.get("summary") or {}).get("tests") or [] if x.get("test") == test), {})
        steps = {}
        for r in self.store.rows("step_outcomes", {"job_id": build["id"], "test": test}, order="step_no, id"):
            steps.setdefault(r["step_no"], r)
        return {"build": build, "row": row, "t": t, "q": row.get("quality") or {}, "steps": steps}

    def compare(self, build, test, previous=None):
        """
        What changed between the previous build of a test and this one: {"this", "previous", "numbers",
        "risks", "findings", "steps"}.
        """
        previous = previous or self.previous_build(build, test)
        runs = self._runs_by_build(build.get("app"))
        now = self._side(build, test, runs)
        head = lambda s: {"id": s["build"]["id"], "at": s["build"].get("started_at") or s["build"].get("created_at"),
                          "state": s["row"].get("state"), "text": s["row"].get("text")}
        out = {"test": test, "this": head(now), "previous": None}
        if previous is None:
            return out
        old = self._side(previous, test, runs)
        out["previous"] = head(old)

        def number(side):
            q, t, st = side["q"], side["t"], side["q"].get("stages") or {}
            return {"Steps": t.get("steps"), "Located": t.get("located"), "Risks": len(side["row"].get("risks") or []),
                    "Supervisor findings": q.get("findings"), "Fixed by Claude": q.get("fixed"),
                    "Local-model calls": (q.get("model") or {}).get("calls"), "Claude calls": q.get("claude_calls"),
                    "Build seconds": t.get("seconds"), "Plan seconds": (st.get("plan") or {}).get("seconds"),
                    "Locate seconds": (st.get("locate") or {}).get("seconds")}
        a, b = number(old), number(now)
        out["numbers"] = [{"name": k, "previous": a[k], "this": b[k]} for k in b]
        out["risks"] = _diff([r.get("text") for r in old["row"].get("risks") or []],
                             [r.get("text") for r in now["row"].get("risks") or []])
        finding = lambda f: f"{stage_title(f.get('stage'))} · step {f.get('step')}: {f.get('problem')}" + (f" → {f['fix']}" if f.get("fix") else "")
        out["findings"] = _diff([finding(f) for f in (old["t"].get("supervisor") or {}).get("list") or []],
                                [finding(f) for f in (now["t"].get("supervisor") or {}).get("list") or []])

        def step(r):
            d = r.get("detail") or {}
            return {"text": r.get("step_text"), "locate": r.get("locate"), "keyword": r.get("keyword"),
                    "element": d.get("element"), "page": d.get("page"), "label": d.get("label") or r.get("step_no")}
        steps = []
        for n in sorted(set(old["steps"]) | set(now["steps"])):
            p = step(old["steps"][n]) if n in old["steps"] else None
            c = step(now["steps"][n]) if n in now["steps"] else None
            if p != c:
                change = "added" if p is None else "removed" if c is None else "changed"
                steps.append({"step": n, "label": (c or p)["label"], "change": change, "previous": p, "this": c})
        out["steps"] = steps

        return out

    def latest_risks(self, tests, app=None):
        """{test: {"build", "at", "risks"}} from each test's latest finished build."""
        out = {}
        for b in self.store.list_jobs(kind="build", app=app, status="DONE", limit=MAX_JOBS, project=current()):
            for t in (b.get("summary") or {}).get("tests") or []:
                name = t.get("test")
                if name in tests and name not in out:
                    out[name] = {"build": b["id"], "at": b.get("ended_at") or b.get("started_at"),
                                 "risks": self.risks(b, name)}
            if len(out) == len(tests):
                break
        return out
