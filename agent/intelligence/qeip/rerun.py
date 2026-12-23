"""
Run again (FWR-D, RUN-E): the request of a finished run job or suite run, taken again as it was, or narrowed to the
tests that failed. One piece for every framework: the failed tests are named the same way for each (the exact-name
filter every framework's run command takes, as its map says), never a framework's own "rerun failed" switch.

    request_of(job, failed=False, only=None)
                                    (kind, request) to hand to Platform.submit / submit_suite_run; ValueError
                                    {"job": why} when the job cannot be run again (still running, nothing failed,
                                    a run recorded from a tester's own program, ...)
"""

from qeip.app_data import FAILED_RESULTS

KINDS = ("run", "suite")
ACTIVE = ("QUEUED", "RUNNING")
OPTION_KEYS = ("tests", "app", "env", "publish_framework", "scans_dir", "discover_deny")


def failed_tests(job):
    """The tests that failed in the job, as its framework wrote them (summary tests with a failed result), each
    once, in order: [{name, file, project}]. file: the base name of the file the test is in (None when not known);
    path: the file's path from the run's root, when the result gives it;
    project: the project (browser) it ran in when the run had more than one, its name without the " [project]" the
    results add to tell them apart."""
    picks = []
    for t in (job.get("summary") or {}).get("tests") or []:
        name = t.get("name") or t.get("test")
        if not name or (t.get("run") or t.get("status")) not in FAILED_RESULTS:
            continue
        name, project = str(name), t.get("project") or None
        if project and name.endswith(f" [{project}]"):
            name = name[:-len(f" [{project}]")]
        source = str(t.get("source") or "").replace("\\", "/").rsplit("/", 1)[-1] or None
        pick = {"name": name, "file": source, "project": project}
        if t.get("file_path"):      # a file path from the run's root, as a result reader found it (JUnit: pytest)
            pick["path"] = str(t["file_path"])
        if pick not in picks:
            picks.append(pick)
    return picks


def not_repeated(job):
    """The plain words about what a run again leaves out of the job's request, or None: the variables whose names
    look like secrets are not kept with the job (frameworks.kept_filters), so they are not sent again."""
    n = int((job.get("params") or {}).get("filters_hidden") or 0)
    return (f"{n} variable{'s were' if n != 1 else ' was'} hidden and not repeated: add "
            f"{'them' if n != 1 else 'it'} again") if n else None


def not_rerun(job):
    """The plain words about the picked tests a run again could not run (params.not_rerun: no known file, or
    quarantined), with their names, or None. Plain text: the page escapes it."""
    left = [r for r in (job.get("params") or {}).get("not_rerun") or [] if isinstance(r, dict)]
    if not left:
        return None
    reasons = list(dict.fromkeys(str(r.get("why") or "not known") for r in left))
    n = len(left)
    return (f"{n} test{'s' if n != 1 else ''} could not be run again: {'; '.join(reasons)} "
            f"({', '.join(str(r.get('name')) for r in left)})")


def request_of(job, failed=False, only=None):
    """(kind, request) that starts the job's work again; failed: only its failed tests; only: of those, the ones
    named (a failed test's own Rerun, NEW-124)."""
    if job.get("kind") not in KINDS:
        raise ValueError({"job": "only a run or a suite run can be run again"})
    if job.get("status") in ACTIVE:
        raise ValueError({"job": "it is still running: wait for it to finish"})
    params = job.get("params") or {}
    picks = failed_tests(job) if failed else []
    if failed and only is not None:
        picks = [p for p in picks if p["name"] in {str(n) for n in only}]
    names = list(dict.fromkeys(p["name"] for p in picks))
    if failed and not names:
        raise ValueError({"job": "no test failed in it" if only is None else "that test did not fail in it"})
    if job["kind"] == "suite":
        if params.get("from_local_program"):
            raise ValueError({"job": "it ran on a tester's own computer: run it again there"})
        if not params.get("framework") or not params.get("suites"):
            raise ValueError({"job": "its request was not kept: start the run again from the Run screen"})
        request = dict(params.get("filters") or {}, framework=params["framework"], suites=list(params["suites"]),
                       app=job.get("app") or params.get("app"), env=job.get("env"))
        if params.get("mode") == "dry":
            request["dryrun"] = True
        if picks:      # the tests that failed, each by its whole name (the framework's map says how); the names pick
            request["test_exact"] = picks       # them alone, so a tag selection of the first run is left off
            request.pop("include", None)
            request.pop("test", None)
        return "suite", {k: v for k, v in request.items() if v not in (None, "")}
    request = dict(params.get("options") or {})
    request.update({k: params[k] for k in OPTION_KEYS if params.get(k) not in (None, "")},
                   app=job.get("app") or params.get("app"), env=job.get("env") or params.get("env"))
    if params.get("excluded"):
        request["exclude"] = list(params["excluded"])
    if names:
        request["tests"] = names
    return "run", {k: v for k, v in request.items() if v not in (None, "")}
