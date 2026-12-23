"""RUN-C: whether a test that ended PASS ran only some of its steps, worked out once, when the run is ingested.

    ran_of(step_counts) -> {"ran": 3, "total": 36} when some steps are NOT RUN / NOT BUILT, else None

The result is kept on the test's summary as "ran_of"; the job list, Run results, run history, flakiness and reports
read that field and never count the steps again. A run job summary written before this field existed has
none: run_history fills it from the same counts with this same function.
"""

NOT_RAN = ("NOT RUN", "NOT_RUN", "NOT BUILT", "NOT_BUILT")


def is_not_ran(result):
    """Whether a step result says the step did not run (NOT RUN, or NOT BUILT: the build never produced it)."""
    return str(result or "").upper() in NOT_RAN


def ran_of(step_counts):
    counts = step_counts if isinstance(step_counts, dict) else {}
    try:
        total = sum(int(n) for n in counts.values())
        missing = sum(int(n) for k, n in counts.items() if k in NOT_RAN)
    except (TypeError, ValueError):
        return None
    if not total or not missing:
        return None
    return {"ran": total - missing, "total": total}


def of_test(test):
    """The partial state of a run summary's test row: its own field, else worked out from its counts (older jobs).
    Only a PASS is partial: a failed test is already not a pass."""
    if not isinstance(test, dict):
        return None
    given = test.get("ran_of") if "ran_of" in test else ran_of(test.get("step_counts"))
    result = test.get("run") or test.get("status")
    return given if given and str(result).upper() == "PASS" else None
