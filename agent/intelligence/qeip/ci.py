"""
What a CI pipeline reads of a run (GAP-16): its verdict, waited for with a time limit, and its results as JUnit XML
(the format Jenkins, GitHub Actions and Azure DevOps show as test results).

    verdict(job)              {id, kind, status, done, verdict, tests: {total, passed, failed, other}}
                              verdict: queued / running / passed / failed / cancelled
    wait(store, job_id, s)    the verdict once the job ended, or after s seconds (done false)
    junit_xml(job, failures)  one <testsuite> per job, one <testcase> per test of its summary; a failed test
                              carries its first failed step's message

Usage (routes/ci.py):
    wait(p.store, "j1", 120); junit_xml(job, p.run_history.first_failures([job["id"]]))
"""

import time
from xml.sax.saxutils import quoteattr, escape

from qeip import job_result

ACTIVE = ("QUEUED", "RUNNING")
FAILED_RESULTS = job_result.FAILED_OR_NOT_BUILT
WAIT_MAX = 300               # seconds one wait call may hold (a pipeline calls again for longer)
POLL_S = 0.25


def _result(test):
    return str(test.get("run") or test.get("status") or "").upper()


def verdict(job):
    tests = (job.get("summary") or {}).get("tests") or []
    results = [_result(t) for t in tests if t.get("test")]
    failed = sum(1 for r in results if r in FAILED_RESULTS)
    passed = sum(1 for r in results if r == "PASS")
    status = job["status"]
    if status in ACTIVE:
        word = status.lower()
    elif status == "CANCELLED":
        word = "cancelled"
    elif status == "FAILED" or failed:
        word = "failed"
    else:
        word = "passed"
    return {"id": job["id"], "kind": job["kind"], "title": job.get("title"), "status": status,
            "done": status not in ACTIVE, "verdict": word,
            "tests": {"total": len(results), "passed": passed, "failed": failed,
                      "other": len(results) - passed - failed}}


def wait(store, job_id, seconds, sleep=time.sleep, clock=time.monotonic):
    """The job's verdict once it ended, else after seconds (0..WAIT_MAX); None when there is no such job."""
    seconds = max(0.0, min(float(seconds), WAIT_MAX))
    end = clock() + seconds
    while True:
        job = store.get_job(job_id)
        if job is None:
            return None
        if job["status"] not in ACTIVE or clock() >= end:
            return verdict(job)
        sleep(POLL_S)


LOGS_LEFT_OUT = ("technical logs left out: this {who} does not hold \"{label}\" ({perm}), so the job's log reads "
                 "as plain lines and failures carry no stage log.{fix}")


def logs_left_out(user, perm="exec.logs"):
    """The plain words a pipeline's answer carries when its caller does not hold the job-log permission (GAP-42):
    an access token is told its owner can add it; None when the logs are there (or sign-in is off)."""
    from qeip.permissions import holds, permission_label
    if holds(user, perm):
        return None
    token = isinstance(user, dict) and user.get("token")
    fix = (" Its owner can add the permission on Access tokens (no new token needed) if they hold it."
           if token else " Someone who manages the project can give it to your role.")
    return LOGS_LEFT_OUT.format(who="access token" if token else "account", label=permission_label(perm), perm=perm,
                                fix=fix)


def junit_xml(job, failures=None, logs_note=None):
    """JUnit XML of one job's tests. failures: {(job id, test): {step, message}} (RunHistory.first_failures).
    logs_note (GAP-42): None, the caller sees job logs - a failed test's stage log lines go in its <system-out>;
    else the words saying they were left out, as the suite's property "valiqe.logs"."""
    failures = failures or {}
    tests = [t for t in (job.get("summary") or {}).get("tests") or [] if t.get("test")]
    suite = job.get("title") or f"{job['kind']} {job['id']}"
    rows, failed, skipped, total_s = [], 0, 0, 0.0
    for t in tests:
        result = _result(t)
        seconds = float(t.get("seconds") or 0)
        total_s += seconds
        group = t.get("app") or job.get("app") or job["kind"]
        head = f'    <testcase name={quoteattr(str(t["test"]))} classname={quoteattr(str(group))} time="{seconds:.3f}"'
        if result in FAILED_RESULTS:
            failed += 1
            first = failures.get((job["id"], t["test"])) or {}
            message = str(first.get("message") or f"the test ended {result}")
            body = f"step {first.get('step')}: {message}" if first.get("step") is not None else message
            tail = (t.get("failure") or {}).get("log_tail") if isinstance(t.get("failure"), dict) else None
            out = ""
            if tail and logs_note is None:
                lines = tail if isinstance(tail, list) else str(tail).splitlines()
                out = f"\n      <system-out>{escape(chr(10).join(map(str, lines)))}</system-out>"
            rows.append(f"{head}>\n      <failure message={quoteattr(message[:500])} type={quoteattr(result)}>"
                        f"{escape(body)}</failure>{out}\n    </testcase>")
        elif result != "PASS":
            skipped += 1
            rows.append(f"{head}>\n      <skipped message={quoteattr(result or 'not run')}/>\n    </testcase>")
        else:
            rows.append(f"{head}/>")
    head = (f'<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="VALIQE" tests="{len(tests)}" '
            f'failures="{failed}" skipped="{skipped}" time="{total_s:.3f}">\n'
            f'  <testsuite name={quoteattr(suite)} id={quoteattr(job["id"])} tests="{len(tests)}" '
            f'failures="{failed}" errors="0" skipped="{skipped}" time="{total_s:.3f}">')
    if logs_note:
        head += (f'\n    <properties>\n      <property name="valiqe.logs" value={quoteattr(logs_note)}/>\n'
                 f'    </properties>')
    return "\n".join([head, *rows, "  </testsuite>", "</testsuites>", ""])
