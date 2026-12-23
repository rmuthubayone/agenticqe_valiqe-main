"""What a finished job's status alone does not say (ACT-C): a crawl that ended with some pages unfinished is DONE
(its other pages are usable) but it is not a clean success. One place works it out; Activity, the feed and the alerts
all read it."""

import sys
from pathlib import Path

from qeip import job_kinds


def crawl_warning(job):
    """None, or {"unfinished": pages, "text": words} for a crawl that ended DONE with a non-zero exit code (some pages
    unfinished). The count is the run summary's list of unfinished pages, else pages not finished, else the pages
    the coverage found failed; 0 when the summary does not say."""
    if job.get("kind") != "crawl" or job.get("status") != "DONE" or not job.get("exit_code"):
        return None
    s = job.get("summary") or {}
    count = len(s.get("unfinished_pages") or [])
    if not count and isinstance(s.get("pages"), int) and isinstance(s.get("pages_finished"), int):
        count = max(s["pages"] - s["pages_finished"], 0)
    count = count or int(s.get("pages_failed") or 0)
    return {"unfinished": count,
            "text": f"{count} page(s) unfinished" if count else "some pages unfinished"}


def stopped(job):
    """True for a job a person cancelled: it is information (it stopped as asked), never a warning or a failure.
    The feed, the alerts and the outbound messages all ask this one question."""
    return (job or {}).get("status") == "CANCELLED"


def own_event_jobs(events):
    """The ids of the jobs that have an event that is their result (job_kinds.RESULT_EVENTS: a page scan's result, a
    recording, a health check). The feed and the alerts show one line per job: the job's own event, and the
    job line only when there is none."""
    ids = set()
    for e in events:
        ref = e.get("ref") or {}
        if e.get("kind") in job_kinds.RESULT_EVENTS and isinstance(ref, dict) and ref.get("job"):
            ids.add(ref["job"])
    return ids


def run_outcome_module(paths):
    """agent/src/run_outcome.py (NEW-124): the one reader of run_outcomes.json, the run's and the portal's."""
    from qeip.commands import load_pipeline_module
    return load_pipeline_module(paths.src / "run_outcome.py")


def run_next(job, outcome, runs_of=None, pending=None):
    """NEW-124: {test: next action} of a finished run job's failed tests - each test's own (its summary's
    "next_action": what the run knew when it ended) decided again with what the portal knows now (outcome.again):
    the tests it needs that passed after this job ended (runs_of(tests): run_history records of those tests, asked
    only when a test needs others), the pages on its route changed since its build (pending:
    page_scans.pending_rebuilds). {} for another kind of job or a job still running."""
    if job.get("kind") not in ("run", "suite") or job.get("status") in ("QUEUED", "RUNNING"):
        return {}
    ended = job.get("ended_at") or job.get("created_at") or 0
    tests = [t for t in (job.get("summary") or {}).get("tests") or [] if isinstance(t, dict)
             and isinstance(t.get("next_action"), dict)]
    wanted = {n for t in tests for n in ((t["next_action"].get("facts") or {}).get("needs") or [])}
    runs = runs_of(wanted) if wanted and runs_of else []
    out = {}
    for t in tests:
        action = t["next_action"]
        needs = set(((action.get("facts") or {}).get("needs")) or [])
        ran_since = sorted({r["test"] for r in runs if r.get("test") in needs and r.get("result") == "PASS"
                            and (r.get("at") or 0) > ended})
        pages = [c.get("page") for c in (pending or {}).get(t.get("test")) or [] if c.get("page")]
        out[t["test"]] = outcome.again(action, ran_since, pages)
    return out


def next_words(job, outcome):
    """The job notice's words for a finished run's next actions ("Next: Rebuild"; outcome.notice_line, NEW-124), ""
    for a job with none (it passed, it was stopped, another kind)."""
    if not job or job.get("kind") not in ("run", "suite") or stopped(job):
        return ""
    return outcome.notice_line([t.get("next_action") for t in (job.get("summary") or {}).get("tests") or []
                                if isinstance(t, dict)])


def add_next_actions(tests, records, outcome):
    """NEW-130: a framework's own suite run (it bypasses the orchestrator) gives each failed test its next action
    through the same table a pipeline run uses (outcome.next_action over a report made of the test's result and its
    failure record). The rows are changed in place; a test that passed gets none."""
    failures = {r.get("test"): r for r in records or [] if isinstance(r, dict)}
    from e2e import agent_source       # as a pipeline module's load does: never another copy's neighbours
    here = Path(outcome.__file__).resolve().parent
    agent_source.forget_neighbours(here)
    folder = str(here)                                  # facts_of imports its neighbours by name
    before = set(sys.modules)
    try:
        with agent_source.first_on_path(folder):        # NEW-298: never taken off while another thread imports through it
            for t in tests or []:
                if not isinstance(t, dict) or str(t.get("run") or "").upper() not in outcome.FAILED:
                    continue
                f = failures.get(t.get("test")) or {}
                entry = {"result": str(t["run"]).upper(),
                         "failure": {"message": f.get("message") or t.get("message") or "", "step": f.get("step")}}
                action = outcome.next_action({"run_result": entry})
                if action:
                    t["next_action"] = action
    finally:
        for name in set(sys.modules) - before:         # what facts_of imported stays out of the process (a later
            if str(getattr(sys.modules[name], "__file__", "")).startswith(folder):      # import reads its own copy)
                del sys.modules[name]
    return tests
