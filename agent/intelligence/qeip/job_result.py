"""What a finished run job shows instead of "Done" (NEW-156): Pass, Fail, Error or Stopped.

One piece, read by every list and card through the job's "result" (qeip.store adds it to each job it returns):
a test run, a suite run or a scenario run says what its tests came to; every other kind of job keeps its status
(Done, Failed). A run is Pass when every test passed, Fail when any failed (the detail says "n of m failed"),
Error when it could not run (it never started, signed in badly, crashed, or left no result) and Stopped when
somebody stopped it.
"""

from qeip.job_kinds import RESULT_KINDS

FAILED_RUNS = ("FAIL", "ERROR", "TIMEOUT")       # what a test's own result says when it did not pass
FAILED_OR_NOT_BUILT = FAILED_RUNS + ("NOT_BUILT",)   # the same, plus a test that could not be built


def of(job):
    """{"word", "detail"} for an ended run job, None for a job that is queued, running or of another kind."""
    if not job or job.get("kind") not in RESULT_KINDS:
        return None
    status = job.get("status")
    if status == "CANCELLED":
        return {"word": "Stopped", "detail": ""}
    if status not in ("DONE", "FAILED"):           # queued or running: no result yet. A FAILED job may still have
        return None                                 # tests that ran (the framework exits non-zero when one failed)
    summary = job.get("summary") or {}
    totals = summary.get("totals") or {}
    if totals:
        failed = sum(n for k, n in totals.items() if str(k).upper() in FAILED_RUNS)
        return _counted(failed, sum(totals.values()), "")
    if summary.get("scenarios"):                       # several scenarios side by side: one verdict each
        runs = summary["scenarios"]
        if any(r.get("status") == "STOPPED" for r in runs):
            return {"word": "Stopped", "detail": ""}
        return _counted(sum(1 for r in runs if r.get("status") != "PASS"), len(runs), "")
    state = summary.get("status")
    if state == "STOPPED":
        return {"word": "Stopped", "detail": ""}
    if state in ("PASS", "FAIL"):
        if state == "PASS":
            return {"word": "Pass", "detail": ""}
        return {"word": "Fail", "detail": f"{summary.get('failed_steps') or 1} of {summary.get('steps') or 1} steps failed"}
    return {"word": "Error", "detail": ""}             # it ended without a result to read


def _counted(failed, total, unit):
    if failed:
        return {"word": "Fail", "detail": f"{failed} of {total}{unit} failed"}
    return {"word": "Pass", "detail": ""} if total else {"word": "Error", "detail": ""}
