"""
A built test is accepted only after it has passed twice, the second time on other data (NEW-247 part 2). One pass
on the records it was built from cannot tell the page's fixed parts from its data: a locator holding a record or a
day passes once and fails the next time.

No way to make fresh data inside a build is known for every application (there is no generator of new records,
and running the test again at once would write the same records into a shared application a second time, which
proves nothing new). So the build's pass marks the test "checked once", and the next live run of the same built test
- a run of the test, again or as part of a batch, a run of it in its framework's own runner, or its first live
scenario run (the platform keeps those here: qeip/later_runs.py) - a later run, which makes its own record and runs
on another day's data, counts as its second pass. One run is one later run, whatever its data rows or browsers. Only then is the test "checked twice". This keeps runs honest: no test is called
ready on the records it was built from, and nothing runs twice against the application for the check's sake.

A test that passed before and failed on its latest run is held back from scenarios (held_back): a live scenario run
using it is not started until it passes again on its own run, or is built again (it starts over).

A test that passed once and fails on a later run is reported with the step and the value that varied: what differs,
at that step's control, between the build's recordings of the page and the run's capture of it, or the record
values the build already took as data there (dated_values: the one rule; never a value a step types - it may be a
secret). A test built again (its model changed) starts over.

    state(out)             the CHECKED entry of the test as built now (its kept runs), None when no run of it is kept
    held_back(entry)       True when a CHECKED entry keeps the test out of live scenario runs (passed before, failed
                           on its latest run)
    record_run(out, result, keyword=None, by=None)
                           a later run's result of the built test in <out> that no report of the build holds (a
                           scenario's test step): kept in <out>/passes.json; returns the CHECKED entry (None: no
                           build of the test known there)
    record_pass(report, captures)
                           after a live run's results are on the report: the run kept in <out>/passes.json, and
                           the report's CHECKED entry {"state", "ready", "passes", "runs", "why",
                           "passed_before"?, "step"?, "keyword"?, "varying"?}; returns that entry, None when the run was no live run of a whole test;
                           captures: the test's run captures (<out>/captures), the pages its run reached

The file is framework-neutral: it reads the run's result from the report (run_results.run_entry), whichever
framework ran the test.
"""

import time
from pathlib import Path

from build_common import file_hash, load, save
from run_results import RUN_FAIL, RUN_PASS, run_entry

PASSES_FILE = "passes.json"
CHECKED = "checked"                         # the report's entry
CHECKED_ONCE = "checked once"
CHECKED_TWICE = "checked twice"
FAILED_LATER = "failed on a later run"
NOT_CHECKED = "not checked"
KEPT_RUNS = 20                              # the newest runs kept in the file
SEEN_RUNS = 500                             # the newest run ids remembered, so a run is kept once
REPORT_FILE = "run_report.json"


def _model(report):
    """The built test's fingerprint: its model (<suite>.parts.json), whatever framework it is written in."""

    suite = (report.get("outputs") or {}).get("suite")
    path = Path(suite).with_suffix(".parts.json") if suite else None
    return file_hash(path) if path and path.exists() else None


def _plan_entry(out, label):
    try:
        steps = load(Path(out) / "step_plan.json").get("steps") or []
    except (OSError, ValueError, AttributeError):
        return None
    return next((s for s in steps if str(s.get("label", s.get("step"))) == str(label)
                 or str(s.get("step")) == str(label)), None)


def varying_at(report, label, captures=None):
    """The values that varied at a step's control: what differs between the build's recordings of its page and the
    run's capture of it, then the record values the build took as data there (dated_values.learned_values). []
    when the step has no element or nothing is known to vary."""

    import build_scans
    import dated_values
    out = Path(report.get("out") or ".")
    entry = _plan_entry(out, label)
    key = ((entry or {}).get("element") or {}).get("key")
    merged_file = (report.get("outputs") or {}).get("merged")
    if not key or not merged_file or not Path(merged_file).exists():
        return []
    try:
        merged = load(merged_file)
    except (OSError, ValueError):
        return []
    sources = (merged.get("metadata") or {}).get("sources") or []
    others = build_scans.other_recordings(sources, [], None, None, captures)
    found = list(dated_values.compared(merged, *others)["values"].get(key) or []) if others[0] else []
    found += [v for v in dated_values.learned_values(merged)[0].get(key) or [] if v not in found]
    return found


def _kept(out, model):
    """The test's kept runs for its model; a test built again (another model) or an unreadable file starts over."""

    path = Path(out) / PASSES_FILE
    try:
        kept = load(path) if path.exists() else {}
    except (OSError, ValueError):
        kept = {}
    if not isinstance(kept, dict) or kept.get("model") != model:
        kept = {"model": model, "runs": []}         # built again: its earlier passes were of another test
    return kept


def _note(out, model, result, step=None, keyword=None, by=None, run=None):
    """One more run kept in <out>/PASSES_FILE (the newest KEPT_RUNS); returns the runs, oldest first. run: the run's
    own id (its results folder): a run already kept under that id is never kept twice, whoever reads it again."""

    kept = _kept(out, model)
    if run:
        if str(run) in kept.get("seen", []):
            return kept.get("runs") or []
        kept["seen"] = (kept.get("seen", []) + [str(run)])[-SEEN_RUNS:]
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": result}
    if result == RUN_FAIL and step:
        record["step"] = str(step)
    if result == RUN_FAIL and keyword:
        record["keyword"] = str(keyword)
    if by:
        record["by"] = str(by)
    kept["runs"] = (kept.get("runs") or [])[-(KEPT_RUNS - 1):] + [record]
    save(Path(out) / PASSES_FILE, kept)
    return kept["runs"]


def _report(out):
    try:
        report = load(Path(out) / REPORT_FILE)
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) and not report.get("error") else None


def state(out):
    """The CHECKED entry of the built test in <out> as built now (from its kept runs); None when no run of the test
    as built now is kept (never run since this build, or built before runs were kept)."""

    report = _report(out)
    model = _model(report) if report else None
    runs = _kept(out, model).get("runs") if model else None
    return checked(runs, report) if runs else None


def held_back(entry):
    """A test that passed before and failed on its latest run is held back from live scenario runs: a locator or a
    check holds something that differs between runs. A test never run, checked once (its first scenario run is its
    second pass) or never passed (it may need an earlier scenario step's data) is not."""

    return bool(entry) and not entry.get("ready") and bool(entry.get("passed_before"))


def _step_of_keyword(out, keyword):
    """The test's own step number of the failing keyword: the one step of its plan that the keyword is (its
    capability); None when no step or several have it (never a guess)."""

    try:
        steps = load(Path(out) / "step_plan.json").get("steps") or []
    except (OSError, ValueError, AttributeError):
        return None
    found = {str(s.get("label", s.get("step"))) for s in steps
             if isinstance(s, dict) and keyword and str(s.get("capability") or "") == str(keyword)}
    return found.pop() if len(found) == 1 else None


def record_run(out, result, keyword=None, by=None, run=None):
    """A later run's result of the built test in <out> that no report of the build holds (a live scenario run's test
    step, a whole test): kept in its PASSES_FILE beside the build's own runs. Returns the test's CHECKED entry; None
    when <out> holds no build of the test, or the result is neither a pass nor a failure."""

    report = _report(out)
    model = _model(report) if report else None
    if not model or result not in (RUN_PASS, RUN_FAIL):
        return None
    step = _step_of_keyword(out, keyword) if result == RUN_FAIL else None   # a scenario names the keyword, not the step
    return checked(_note(out, model, result, step=step, keyword=keyword, by=by, run=run), report)


def record_pass(report, captures=None):
    """
    After a live run of a whole test (its results on the report): the run kept in the test's PASSES_FILE and the
    report's CHECKED entry set (see the module's docstring). Never fails a build: an unreadable file starts over.
    """

    from run_repair import PROOF_RUN          # here: a scenario's record_run needs none of the repair stage
    run = run_entry(report)
    out = report.get("out")
    if not out or str(run.get("mode") or "").split(" ")[0] != PROOF_RUN or run.get("result") not in (RUN_PASS, RUN_FAIL)             or report.get("partial"):
        return None
    failure = run.get("failure") or {}
    runs = _note(out, _model(report), run["result"], step=failure.get("label") or failure.get("step"),
                 keyword=failure.get("keyword"))
    report[CHECKED] = checked(runs, report, failure, captures)
    return report[CHECKED]


def checked(runs, report=None, failure=None, captures=None):
    """The CHECKED entry of a test's runs (oldest first)."""

    passes = sum(1 for r in runs if r.get("result") == RUN_PASS)
    last = runs[-1] if runs else {}
    entry = {"passes": passes, "runs": len(runs)}
    earlier_pass = any(r.get("result") == RUN_PASS for r in runs[:-1])
    if last.get("result") == RUN_PASS and passes >= 2:
        return {**entry, "state": CHECKED_TWICE, "ready": True,
                "why": "passed twice, the second time on a later run: ready for scenarios"}
    if last.get("result") == RUN_PASS:
        return {**entry, "state": CHECKED_ONCE, "ready": False,
                "why": "passed once, on the records it was built from; its next run - on its own or its first "
                       "scenario run - counts as the second pass (no fresh data can be made inside the build)"}
    if earlier_pass:
        step = last.get("step")
        found = {**entry, "state": FAILED_LATER, "ready": False, "passed_before": True,
                 "why": f"passed before, failed on a later run{f' at step {step}' if step else ''}: a locator or a "
                        f"check holds something that differs between runs - not ready for scenarios until it passes "
                        f"again on its own run, or is built again"}
        keyword = (failure or {}).get("keyword") or last.get("keyword")
        if step or keyword:
            found["keyword"] = keyword
        if step:
            found["step"] = step
            found["varying"] = varying_at(report or {}, step, captures)
        return found
    return {**entry, "state": NOT_CHECKED, "ready": False, "why": "it has not passed yet"}
