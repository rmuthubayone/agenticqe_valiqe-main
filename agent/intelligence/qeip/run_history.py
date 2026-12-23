"""
Run history from the outcome ledger, shared by flakiness (4.5.5), execution
telemetry (4.6.5) and reports (4.6.6).

A run record is one test in one finished job (DONE or FAILED) of kind
run (pipeline tests), suite (framework suites, 4.5.8) or scenario (4.9.5):
    {job, kind, at (ended), started, app, env, mode (live | dry), test,
     result (PASS | FAIL | ERROR | SKIP ...), seconds, step_counts}
A framework test is named "<framework>:<suite>.<test>", a scenario
"scenario:<suite>.<test>". Its application: the test's own (robot_results.py),
else the job's; a pipeline test's: the application whose host its text names.
Failures: the failed steps of those runs (step_outcomes FAIL / NOT_BUILT /
ERROR rows) with their page and triage category (triage_rules.json).

Usage:
    h = RunHistory(store, triage)
    h.runs(days=30, mode="live"); h.failures(job_ids); h.last_changes()
"""

import time

from qeip import job_result, partial_run
from qeip.app_data import FAILED_RESULTS
from qeip.job_kinds import RUN_KINDS as KINDS          # "a run": the one definition, shared with the Runs history
from qeip.projects import current

DAY = 86400
JOBS_READ = 1000


def tests_passed(rows):
    """(passed, total): the tests whose latest run PASSED, of the latest runs given (a dict each, with "result").
    The one definition of "n of m tests passed": the Application KPIs headline and the report both use it."""
    rows = list(rows)
    return sum(1 for r in rows if r["result"] == "PASS"), len(rows)


def step_key(failure):
    """The one name of a failed step, for telemetry and flakiness alike (TEL-A): the step's own text (a Playwright
    step's title, a Robot keyword) and, when the run's record also names the step's own keyword (a pipeline step's text is
    only its action word, like "click"), that keyword too; so a step keeps its name when others are added before it and
    the numbers shift. Its label ("step 4") only when the step has no text; None when it has neither."""
    text = " ".join(str(failure.get("step_text") or "").split())
    keyword = " ".join(str(failure.get("step_keyword") or "").split())
    if text and keyword and keyword != text:
        text = f"{text} {keyword}"
    text = text or keyword
    if text:
        return text
    label = failure.get("step")
    return None if label is None or label == "" else f"step {label}"


def case_of(test_id):
    """The test case a recorded test id belongs to: a framework run's id is <prefix><file>::<describe › title>
    (playwright_results.test_id, robot_results.test_id), so its title; a pipeline test is its own name."""
    from qeip.playwright_results import SEPARATOR
    return str(test_id or "").rpartition("::")[2].rpartition(SEPARATOR)[2]


def step_keys(failures):
    """step_key of each failure, in order. A text that two different steps of one test share (in the same run) is
    told apart by the step's position, "text (step 2)", in every run, so the same step keeps one name."""
    base = [step_key(f) for f in failures]
    labels = {}
    for f, key in zip(failures, base):
        labels.setdefault((f.get("job"), f.get("test"), key), set()).add(str(f.get("step")))
    shared = {(test, key) for (job, test, key), seen in labels.items() if len(seen) > 1}
    return [f"{key} (step {f.get('step')})" if key and (f.get("test"), key) in shared else key
            for f, key in zip(failures, base)]


class RunHistory:
    def __init__(self, store, triage, app_data=None):
        self.store, self.triage, self.app_data = store, triage, app_data

    def _jobs(self):
        """The finished-run jobs of the request's project (SEC-46: every project's only with none chosen)."""
        jobs = []
        for kind in KINDS:
            jobs += self.store.list_jobs(kind=kind, limit=JOBS_READ, project=current())
        return sorted(jobs, key=lambda j: j.get("ended_at") or j["created_at"])

    def pipeline_tests(self, app=None):
        if not self.app_data:
            return set()
        if app:
            return set(self.app_data.tests_by_app().get(app, []))
        return {t["name"] for t in self.app_data.commands.test_cases()}

    def runs(self, days=None, mode="live", tests=None, app=None):
        """Run records oldest first; mode None = live and dry; tests = a set of names to keep; app = the
        application's tests (its pipeline tests, and the framework / scenario tests of that application)."""
        since = time.time() - days * DAY if days else 0
        mine = self.pipeline_tests(app) if app else None
        out = []
        for job in self._jobs():
            if job["status"] not in ("DONE", "FAILED"):
                continue
            at = job.get("ended_at") or job["created_at"]
            if at < since:
                continue
            params = job.get("params") or {}
            run_mode = (params.get("options") or {}).get("mode") or params.get("mode") or "live"
            if mode and run_mode != mode:
                continue
            for t in (job.get("summary") or {}).get("tests") or []:
                name = t.get("test")
                result = t.get("run") or (t.get("status") if t.get("status") in FAILED_RESULTS else None)
                if not name or not result or (tests is not None and name not in tests):
                    continue
                test_app = (t.get("app") or job.get("app")) if job["kind"] != "run" else job.get("app")
                if app and not (name in mine if job["kind"] == "run" else test_app == app):
                    continue
                out.append({"job": job["id"], "kind": job["kind"], "at": at, "started": job.get("started_at"),
                            "app": test_app, "project": job.get("project"),
                            "env": job.get("env"), "mode": run_mode, "test": name, "result": result,
                            "seconds": t.get("seconds"), "step_counts": t.get("step_counts") or {},
                            "ran_of": partial_run.of_test(t), "attempts": t.get("attempts") or 1})
        return out

    def latest(self, app=None, mode="live"):
        """{test: its newest run record} of the project's shared history (pipeline runs, framework suite runs,
        scenario runs, runs recorded from a tester's own program): the one choice of "the latest run" - the KPI
        screen, the portfolio (app_data.latest_runs, mode None: live and dry) and the Run results page (live) use it.
        app: that application's tests."""
        newest = {}
        for r in self.runs(mode=mode, app=app):            # oldest first: a later run replaces an earlier one
            newest[r["test"]] = r
        return newest

    def failures(self, job_ids):
        """Failed steps of these jobs, classified: [{job, test, step, page, message, category, ...}]."""
        rows = []
        ids = list(job_ids)
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            rows += self.store.job_rows("step_outcomes", current(),
                                        {"job_id": chunk, "result": list(job_result.FAILED_OR_NOT_BUILT)},
                                        order="job_id, test, step_no", limit=100000)
        items = []
        for row in rows:
            for item in self.triage.items_from_steps([row]):
                detail = row.get("detail") or {}
                items.append(dict(item, job=row["job_id"], page=detail.get("page"), url=detail.get("url"),
                                  step_no=row.get("step_no")))
        return self.triage.classify(items)

    def first_failures(self, job_ids):
        """{(job, test): the first failed step} of these jobs."""
        out = {}
        for f in self.failures(job_ids):
            out.setdefault((f["job"], f["test"]), f)
        return out

    def last_changes(self):
        """{test: time of the build that last changed the built test}: a build without an error whose script
        (its recorded hash) differs from the build before it. A build that built the same script again changes
        nothing; a build with no recorded hash (an older one) counts as a change."""
        jobs = self.store.list_jobs(kind="build", status="DONE", limit=JOBS_READ, project=current())
        changed, last_hash = {}, {}
        for job in sorted(jobs, key=lambda j: j.get("ended_at") or j["created_at"]):
            at = job.get("ended_at") or job["created_at"]
            for t in (job.get("summary") or {}).get("tests") or []:
                name = t.get("test")
                if not name or t.get("status") in FAILED_RESULTS:
                    continue
                digest = t.get("script_hash")
                if not digest or digest != last_hash.get(name):
                    changed[name] = at
                last_hash[name] = digest
        return changed
