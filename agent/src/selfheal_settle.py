"""
A step that passes with a fix a person accepted is a plain pass (ARC-54 (3)): the one rule, shared by the portal's
Run job page (agent/intelligence/qeip/selfheal_runs.py) and the pipeline's run report (run_stage.selfheal_summary).

A heal in a run that is exactly a fix a person accepted earlier (same test, same old and new element), not decided
again in this run, in a test that passed, is not a heal any more: not shown, not counted. The learning record it
confirms is verified quietly by that pass (learning_store.verify_run, the one verify path). A step that heals again
with an element nobody accepted, or in a test that failed, stays healed.

The accepted fixes are the learning store's records (learning_store.records(): QE_LEARNING_DIR, else the project's
workspace learning folder), the same store the portal writes when a person accepts a proposal.

    settle(learning, folder, report, decisions, run, app, project) -> {proposal id: its healed record ids}
"""

import json
import time
from pathlib import Path

FOLDER = "selfheal"      # selfheal's own folder in an output folder


def proposal_test(first, folder):
    """The test a proposal belongs to: its first record's test, else the report's folder name (the learning record
    of an accepted fix is kept under it, and a later run's heal is looked up under it)."""

    return (first or {}).get("test") or Path(folder).name


def tests_passed(folder):
    """{test: True when it passed} from selfheal's per-test results of the run (tests-*.jsonl; a test run again: its
    last result). A test with no result is not in it: nothing is known of it, so its steps are not settled."""

    found, entries = {}, []
    for path in sorted((Path(folder) / FOLDER).glob("tests-*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
    for entry in sorted((e for e in entries if isinstance(e, dict)), key=lambda e: str(e.get("at") or "")):
        found[entry.get("test")] = not entry.get("failed")
    return found


def accepted_fixes(learning, app=None, project=None):
    """{(test, was locator, now locator): record id} of the fixes a person accepted (a chosen element, not rejected) in
    the application app of the project project (learning.of_scope: the run's; never another scope's record)."""

    found = {}
    try:
        for rid, record in learning.records().items():
            if record.get("by") == "person" and record.get("stage") == "locate" and record.get("status") in (
                    "provisional", "verified") and learning.of_scope(record, app, project):
                key = (record.get("test"), (record.get("answer") or {}).get("locator"),
                       (record.get("corrected") or {}).get("locator"))
                found[key] = rid
    except Exception:      # noqa: BLE001 - the learning store never fails a page or a run report
        return {}
    return found


def settle(learning, folder, report, decisions, run=None, app=None, project=None):
    """The rule (see the module's docstring). learning: the learning_store module; folder: the output folder holding
    selfheal/; report: its report.json's data; decisions: its decisions.json's data; run: what the proof names (a
    job id); app, project: the run's scope (its application, its project), the only records looked at and verified.
    Returns {proposal id: the ids of its healed records} of the settled proposals."""

    known = accepted_fixes(learning, app, project) if learning is not None else {}
    if not known:
        return {}
    passed = tests_passed(folder)
    records = {r.get("id"): r for r in report.get("records") or []}
    settled, candidates = {}, {}
    for proposal in report.get("proposals") or []:
        if proposal.get("action") != "locator" or not (proposal.get("old") and proposal.get("new")):
            continue
        if ((decisions or {}).get(proposal.get("id")) or {}).get("decision") in ("accepted", "rejected", "undone"):
            continue
        mine = [records[r] for r in proposal.get("records") or [] if r in records]
        if not (proposal.get("healed") or any(r.get("healed") for r in mine)):
            continue
        test = proposal_test(mine[0] if mine else None, folder)
        rid = known.get((test, str(proposal["old"]), str(proposal["new"])))
        if rid and passed.get(test):
            settled[proposal.get("id")] = [r.get("id") for r in mine if r.get("healed")] or [proposal.get("id")]
            candidates[rid] = (mine[0].get("keyword") if mine else None) or proposal.get("id")
    if candidates:
        try:
            learning.verify_run(candidates, None, {"run": run, "at": time.strftime("%Y-%m-%dT%H:%M:%S")},
                                app=app, project=project)
        except Exception:      # noqa: BLE001 - learning never fails a page or a run
            pass
    return settled


def healed_after(summary, settled):
    """The summary's healed count without the settled steps."""

    count = sum(len(ids) for ids in settled.values())
    return max(0, int(summary.get("healed") or 0) - count) if settled else summary.get("healed")
