"""
Supervision: Claude checks a stage's output and fixes it where the evidence allows.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import time
from pathlib import Path

import supervisor
from build_common import agent, load, run_logged, run_process, save, usage_env
from run_results import RUN_FAIL, RUN_PASS, run_entry
from stages_identify import apply_route
from stages_plan import PROOF_RUN

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = ()


# ============================================================
# Supervision (supervisor.py: Claude, plan-based usage)
# ============================================================

SUPERVISOR_LOG = "supervisor.log"


def supervise(context, name):
    """
    Claude's check of the stage just run (supervisor.py, its mode for the
    stage): its findings and fixes into the report and the log. Returns
    the stage the build should run again from (a generate or run check's
    fix), else None. A check that cannot run is a WARNING, never a failure.
    """

    if name == "run" and context.get("discovering"):
        # Discovery rounds capture the page first; Claude checks a run only when they stop helping.
        return None

    if name not in supervisor.STAGES or supervisor.mode(name) == "off":
        return None

    report, out = context["report"], Path(context["out"])
    entry = report.setdefault("supervisor", {"checks": [], "rounds": 0, "max_rounds": supervisor.MAX_FIX_ROUNDS,
                                             "warnings": []})

    if name == "run":
        robot = run_entry(report)
        if (report.get("stages", {}).get("run") or {}).get("status") == "DEFERRED":
            warning = "run: a parallel run is not supervised (its results come after the builds); run with 1 process"
            entry["warnings"].append(warning)
            print(f"  [supervise] WARNING {warning}")
            return None
        if robot.get("result") != "FAIL":
            return None
        save(out / supervisor.FOLDER / "run_result.json", robot)

    command = agent("supervisor.py") + [name, "--out", out, "--suite", context["args"].suite,
                                        "--build", context.get("build") or ""]
    command += ["--fresh"] if context["args"].fresh else []

    code = run_logged(context["logs"] / SUPERVISOR_LOG, command, timeout=900, env=usage_env(context, name),
                      runner=run_process, test_case=context.get("test_case"))

    result_file = out / supervisor.FOLDER / f"{name}.json"

    if code != 0 or not result_file.exists():
        warning = f"{name}: the supervisor did not run (exit {code}); see {context['logs'] / SUPERVISOR_LOG}"
        entry["warnings"].append(warning)
        print(f"  [supervise] WARNING {warning}")
        return None

    result = load(result_file)
    entry["checks"].append(result)
    # NEW-143: a fix that would undo an earlier round's fix of the same step was not applied: the step is unsettled
    unsettled = [f for f in result.get("rejected") or [] if f.get("unsettled")]
    if unsettled:
        record_unapplied(report, name, UNSETTLED, unsettled)

    paths = context.get("paths") or {}
    route_fixed = any(supervisor.FIX_STAGE.get((f.get("fix") or {}).get("type")) == "route"
                      for f in result.get("applied") or [])
    if route_fixed and paths.get("route") and Path(paths["route"]).exists():
        apply_route(context, load(paths["route"]), quiet=True)

    if result.get("warning"):
        warning = f"{name}: {result['warning']}"
        entry["warnings"].append(warning)
        print(f"  [supervise] WARNING {warning}")
        return None

    for line in supervision_lines(result):
        print(line)

    return result.get("rerun_from")


UNSETTLED = "unsettled: the supervisor's fix would undo its own fix of an earlier round, so neither is final"


def record_unapplied(report, stage, reason, fixes=None):
    """
    The fixes of the stage's last check the build did not write into the code (they need it to run again from an
    earlier stage, and the fix rounds are used) - or `fixes`, ones the check itself did not apply (an unsettled
    step's, NEW-143): the report's supervisor "not_applied", each with its step, problem, fix and reason. The step
    table shows them as proposed, not applied, never as the step's state (build_report.add_step_summary: the step
    table is what publish wrote; NEW-122). Returns them.
    """

    entry = report.setdefault("supervisor", {"checks": [], "rounds": 0, "max_rounds": supervisor.MAX_FIX_ROUNDS,
                                             "warnings": []})
    if fixes is None:
        check = next((c for c in reversed(entry.get("checks") or []) if c.get("stage") == stage), None) or {}
        fixes = check.get("applied") or []
    unapplied = [{"stage": stage, "step": supervisor.step_label(f.get("step")), "kind": f.get("kind"),
                  "problem": f.get("problem"), "fix": (f.get("fix") or {}).get("type"), "result": f.get("result"),
                  "reason": reason, **({"unsettled": True} if f.get("unsettled") else {}),
                  # the element the fix proposed (a "choose" fix's key, "" for no element), so a screen can name it
                  "proposed_element": (f.get("fix") or {}).get("key") or (
                      "" if (f.get("fix") or {}).get("type") == "no_match" else None)}
                 for f in fixes if supervisor.FIX_STAGE.get((f.get("fix") or {}).get("type"))]
    entry.setdefault("not_applied", []).extend(unapplied)
    return unapplied


def verify_learned(out, report, build, suite, published=None, app=None):
    """
    After a build whose live run ran (the proof record_proof takes): each of the supervisor's corrections in place
    in the test's outputs is verified in the learning store (supervisor.verify_fixes) when ITS step passed in the
    run - read from the run's result whichever framework ran it (run_entry, the report's steps "run"), not from
    the whole run's result - only verified corrections are shown to the local model. A run that passed whole with
    no step results counts for every correction. app: the application the build is for (its --framework APP: the
    orchestrator's own process has no QE_LEARNING_APP); only that scope's corrections are verified. The ids verified
    go to the report ("learning"). Never fails a build.
    """

    run = run_entry(report)
    if run.get("result") not in (RUN_PASS, RUN_FAIL) or report.get("partial") or run.get("mode") != PROOF_RUN:
        return []
    # A step with a fix proposed but not in the code (NEW-122) proves nothing of that fix: its result is left out.
    steps = {str(step.get("label", step.get("step"))): step.get("run") for step in report.get("steps") or []
             if step.get("run") and not step.get("proposed")}
    inferred = {str(step.get("label", step.get("step"))) for step in report.get("steps") or []
                if step.get("run_inferred")}
    if steps:
        step_results = steps
    elif run.get("result") == RUN_PASS:
        step_results = None
    else:
        return []
    proof = {"build": build, "run": PROOF_RUN, "result": run.get("result"), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        ids = supervisor.verify_fixes(out, proof, suite, step_results=step_results, inferred=inferred,
                                      published=published, app=app)
    except Exception as error:      # noqa: BLE001 - learning never fails a build
        report.setdefault("warnings", []).append(f"learning: the corrections were not verified ({error})")
        return []
    if ids:
        report["learning"] = {"verified": ids}
        print(f"  [learning] {len(ids)} correction(s) verified by this passing run")
    return ids


def supervision_lines(result):
    """The build log's lines of one check."""

    call = result.get("call") or {}
    usage = (f", Claude ~{(call.get('prompt_tokens') or 0) + (call.get('output_tokens') or 0)} tokens of "
             f"plan-based usage, {call.get('seconds')}s" if call else "")
    findings = result.get("findings") or []
    lines = [f"  [supervise] {result['stage']} ({result['mode']}): {result['status']} - {len(findings)} finding(s), "
             f"{len(result.get('applied') or [])} fixed{usage}"]
    outcome = {(f["step"], f["kind"]): f"fixed: {f['result']}" for f in result.get("applied") or []}
    outcome.update({(f["step"], f["kind"]): f"not fixed: {f['result']}" for f in result.get("rejected") or []})

    for finding in findings:
        fix = finding.get("fix") or {}
        what = " ".join(filter(None, (fix.get("type"), fix.get("key"), fix.get("capability"), fix.get("name"))))
        lines.append(f"    step {finding['step']} {finding['kind']}: {finding['problem']} -> {what} "
                     f"({outcome.get((finding['step'], finding['kind']), 'report only')})")

    if result.get("rerun_from"):
        lines.append(f"    the build runs again from {result['rerun_from']}")

    return lines
