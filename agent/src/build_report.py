"""
A build's report: its failure (stage, steps, cause), the failed attempt kept, the partial build, the step
summary and notes, the summary printed per test.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import argparse
import re
import shutil
import sys
from pathlib import Path

import failure_type
import model_usage
import plain_log
from build_common import CLAUDE_USAGE_DIR, CLAUDE_USAGE_FILE, load, save
from run_results import run_entry, RUN_ENTRY

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CAPTURE_DIR",
    "LOCATED_STATUSES",
    "RUN_TIMEOUT",
    "STAGE_NAMES",
    "STAGE_TITLES",
    "framework_language",
    "run_test",
)


def failure_type_of(report, out):
    """
    Page not found / Locator issue / Data issue ... (failure_type.py) for a failed build or run, from its step
    plan and, when the run captured the live page where it failed, what that page shows. None when it passed;
    never raises (a line of the report must not stop a build).
    """

    try:
        plan = load(Path(out) / "step_plan.json") if (Path(out) / "step_plan.json").exists() else None
        scan = Path(out) / CAPTURE_DIR / "run" / "scan.json"
        live = load(scan) if scan.exists() else None
        return failure_type.explain(report, plan, failure_type.scan_text(live) if live else "", live)
    except Exception as error:
        return {"type": "other", "title": "Other", "what": f"the failure could not be classified ({error})",
                "evidence": "", "next": failure_type.next_step(failure_type.OTHER), "step": None}


RUN_FRAMEWORK = "run_framework"      # report key: the title of the framework map the test is built and run in (NEW-103)


def print_plain_stage(context, name):
    """
    The stage's lines of the plain log (plain_log.py): what it found or decided, in test terms (none when it
    has nothing to say: the job page's stage chip shows its time), then the attention lines of what came up
    since the last stage - the supervisor's findings (fixed, or left for a person) and its warnings, the
    framework publisher's warnings.
    """

    try:
        report = context["report"]
        # The framework the test runs in, for the run's summary line (print_test_summary): from its map's title.
        report.setdefault(RUN_FRAMEWORK, framework_language(context["args"]))
        said = context.setdefault("plain_said", set())
        facts = plain_log.stage_facts(name, report, context["paths"], context.get("logs"),
                                      framework_language(context["args"]))
        line = plain_log.stage_line(STAGE_TITLES, name, report["stages"].get(name), facts, again=name in said)
        said.add(name)
        if line:
            print(line, flush=True)
        supervision = report.get("supervisor") or {}
        checks, warnings = supervision.get("checks") or [], supervision.get("warnings") or []
        for result in checks[context.get("plain_checks", 0):]:
            for item in plain_log.supervisor_items(result, STAGE_TITLES):
                print(item)
        for warning in warnings[context.get("plain_warnings", 0):]:
            stage, _, text = warning.partition(": ")
            print(plain_log.attention("warning", STAGE_TITLES.get(stage, stage), text or warning))
        context["plain_checks"], context["plain_warnings"] = len(checks), len(warnings)
        if name == "publish":
            for warning in plain_log.published_files(context.get("logs"))[1]:
                print(plain_log.attention("warning", STAGE_TITLES["publish"], warning))
        sys.stdout.flush()
    except Exception as error:          # a line of the log must never stop a build
        print(f"  (plain log: {error})")


# ============================================================
# A failed build: which steps, and the script up to them
# ============================================================

FAILED_DIR = "failed"                          # <out>/failed/: the failed attempt's logs and model answers
PARTIAL_TEST_CASE = "test_case.partial.json"   # <out>/: the steps before the first failing one
PARTIAL_REPORT = "run_report.partial.json"     # <out>/: the partial build's own report
FAILED_FILES = ("capability_plan.errors.json", "capability_plan.answers.json")
MAX_STEP_ERRORS = 6


def save_claude_usage(out, logs, build, kind, claude_usage):
    """The build's Claude calls: <out>/claude_usage.json (the latest) and <logs>/claude_usage/<build>.json (kept)."""
    usage = {"test": out.name, "build": build, "kind": kind, **claude_usage}
    save(out / CLAUDE_USAGE_FILE, usage)
    (logs / CLAUDE_USAGE_DIR).mkdir(parents=True, exist_ok=True)
    save(logs / CLAUDE_USAGE_DIR / f"{build}.json", usage)
    return usage


def first_number(label):
    """The test step a step label belongs to: 25 for "25" and for an added check "25.1"."""

    match = re.match(r"\d+", str(label))
    return int(match.group(0)) if match else None


def unapplied_fixes(report):
    """The supervisor's fixes a build did not write into the code, by the test step they name (first_number)."""
    unapplied = {}
    for fix in (report.get("supervisor") or {}).get("not_applied") or []:
        if isinstance(fix, dict):
            unapplied.setdefault(str(first_number(fix.get("step")) or fix.get("step")), []).append(fix)
    return unapplied


def step_fixes(unapplied, label, step):
    """The unapplied fixes of one step of the report (by its label, else its number)."""
    return unapplied.get(str(first_number(label))) or unapplied.get(str(step)) or []


def proposed_of(unsettled):
    """The elements unsettled fixes proposed ("" is no element: NEW-177/197), in the fixes' order."""
    return [f["proposed_element"] for f in unsettled if f.get("proposed_element") is not None]


def add_proposed_elements(report):
    """NEW-208: a step's "proposed_elements" for a stored report written before add_step_summary matched them: each
    unsettled step without them gets those of its unsettled fixes (the one rule above). A report that has them is left
    as it is. Returns the report."""
    unapplied = unapplied_fixes(report)
    for step in report.get("steps") or []:
        proposed = step.get("proposed") if isinstance(step, dict) else None
        if isinstance(proposed, dict) and proposed.get("unsettled") and "proposed_elements" not in proposed:
            found = proposed_of([f for f in step_fixes(unapplied, step.get("label", step.get("step")), step.get("step"))
                                 if f.get("unsettled")])
            if found:
                proposed["proposed_elements"] = found
    return report


def log_tail(log_file, lines=15):
    try:
        text = Path(log_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line.rstrip() for line in text if line.strip()][-lines:]


def failure_report(report, test_case, error, no_action=()):
    """
    What failed, for a person: the stage (and its place in STAGES), the
    steps it failed at - each with its text, whether it blocked the
    build, the attempts, the cause, where to fix it and the model's
    rejected answers - and "first_step", the first step that blocked
    (None when the failure is not a step's). A failure no step explains
    gets the last lines of its stage log instead.
    """

    texts = {str(s.get("step")): s.get("description") or "" for s in (test_case or {}).get("steps") or []}
    not_crawled = set(report.get("steps_not_crawled") or [])
    stage = next((name for name in STAGE_NAMES
                  if (report["stages"].get(name) or {}).get("status") in ("FAILED", RUN_TIMEOUT)), None)
    steps = []

    for number in no_action:
        # A step with no action word; or (a dict) an abstract step still to decide.
        given = number if isinstance(number, dict) else {"step": number}
        steps.append({
            "blocking": True, "attempts": None, "fix_in": "test case",
            "cause": "the step has no action word (Open, Click, Enter, Select, Verify, Wait ...)",
            # NEW-129: the outcome table's next step, never advice to change the step (an abstract step gives its own)
            "suggestion": failure_type.next_step(failure_type.WORDING), "errors": [], **given,
        })

    plan = report["stages"].get("plan") or {}

    for failed in plan.get("failed_steps") or []:
        errors = list(dict.fromkeys(failed.get("errors") or []))
        steps.append({
            "step": failed["step"], "blocking": bool(failed.get("blocking")),
            "attempts": f"{len(failed.get('failed_in_attempts') or [])}/{plan.get('attempts') or '?'}",
            "fix_in": failed.get("fix_in"), "cause": failed.get("cause"),
            "suggestion": failed.get("suggestion"), "errors": errors[:MAX_STEP_ERRORS],
        })

    for step in steps:
        step["text"] = texts.get(str(first_number(step["step"])), "")
        step["not_crawled"] = first_number(step["step"]) in not_crawled

    blocking = [first_number(s["step"]) for s in steps if s["blocking"] and first_number(s["step"])]
    log_file = (report["stages"].get(stage) or {}).get("log") if stage else None

    return {
        "stage": stage or "test case",
        "stage_number": STAGE_NAMES.index(stage) + 1 if stage else None,
        "stages": len(STAGE_NAMES),
        "message": error,
        "steps": steps,
        "first_step": min(blocking) if blocking else None,
        "steps_not_crawled": sorted(not_crawled),
        "log": log_file,
        "log_tail": [] if steps or not log_file else log_tail(log_file),
    }


def moved(value, old, new):
    """value with every string that starts with folder `old` moved to `new`."""

    if isinstance(value, str):
        return new + value[len(old):] if value.startswith(old) else value
    if isinstance(value, list):
        return [moved(item, old, new) for item in value]
    if isinstance(value, dict):
        return {key: moved(item, old, new) for key, item in value.items()}
    return value


def keep_failed_attempt(out, report):
    """
    The failed attempt's logs and model answers to <out>/failed/ (the
    partial build writes the same files); the report points there.
    """

    failed = out / FAILED_DIR
    shutil.copytree(out / "logs", failed / "logs", dirs_exist_ok=True)

    for name in FAILED_FILES:
        if (out / name).exists():
            shutil.copy2(out / name, failed / name)
            (out / name).unlink()

    report.update(moved(report, str(out / "logs"), str(failed / "logs")))
    plan = report["stages"].get("plan") or {}

    if plan.get("answers"):
        plan["answers"] = str(failed / Path(plan["answers"]).name)


def published_runs(out, test_case_file):
    """
    The test's published script (publish_engine.PUBLISHED_MODEL in <out>) when the test case has not changed since it
    was published: {"file", "runs_until": the last step it runs before its first step left not automated (all of
    them when none is)}; None without one.
    """

    import publish_engine
    published = next(iter(sorted(Path(out).glob("*" + publish_engine.PUBLISHED_MODEL.format(suite="")))), None)
    try:
        if published is None or Path(test_case_file).stat().st_mtime > published.stat().st_mtime:
            return None
        steps = load(published).get("steps") or []
    except (OSError, ValueError):
        return None
    runs_until = 0
    for step in steps:
        if step.get("not_automated"):
            break
        runs_until = first_number(step.get("step")) or runs_until
    return {"file": str(published), "runs_until": runs_until} if runs_until else None


def build_partial(test_case_file, out, scan_source, args, report, raw_test_case, test_case):
    """
    The script of the steps before the first failing one: the test case
    cut there (<out>/test_case.partial.json, its objective saying so) goes
    through the whole pipeline into the test's own output, so the
    published test is what can be built. report["partial"] says what
    was built; the partial build's own report is run_report.partial.json.
    """

    failure = report["failure"]
    first = failure.get("first_step")

    if not first or first <= 1:
        return

    kept = published_runs(out, test_case_file)
    if kept and kept["runs_until"] >= first - 1:
        # NEW-119: the published script already runs at least the steps a partial build would - it stays.
        keep_failed_attempt(out, report)
        report["published_kept"] = {**kept, "failed_step": first, "of": len(test_case.get("steps") or [])}
        print(f"  Published script kept: it runs steps 1-{kept['runs_until']}; this build failed at step {first} "
              f"({report['failure']['stage']}), a partial build would run only steps 1-{first - 1}")
        return

    keep_failed_attempt(out, report)
    failure = report["failure"]
    kept =[raw for raw, step in zip(raw_test_case.get("steps") or [], test_case.get("steps") or [])
            if (first_number(step.get("step")) or 0) < first]
    total = len(test_case.get("steps") or [])
    cause = next((s["cause"] for s in failure["steps"] if first_number(s["step"]) == first), None)
    partial = dict(raw_test_case, steps=kept)
    partial["objective"] = " ".join(filter(None, [
        str(raw_test_case.get("objective") or ""),
        f"PARTIAL BUILD: steps 1-{first - 1} of {total}; step {first} and later not built "
        f"({failure['stage']}: {cause or failure['message']}).",
    ]))
    partial_file = out / PARTIAL_TEST_CASE
    save(partial_file, partial)

    print(f"  Partial build: steps 1-{first - 1} of {total} (step {first} failed at {failure['stage']})")
    # From the start: the cut test case is expanded and bound again.
    partial_args = argparse.Namespace(**dict(vars(args), start_at=STAGE_NAMES[0]))
    built = run_test(partial_file, out, scan_source, partial_args, origin=test_case_file, report_name=PARTIAL_REPORT)

    report["partial"] = {
        "until_step": first - 1, "of": total, "failed_step": first,
        "status": test_status(built), "error": built.get("error"),
        "suite": (built.get("outputs") or {}).get("final_suite") if "error" not in built else None,
        "run": run_entry(built).get("result"),
        "report": str(out / PARTIAL_REPORT),
    }
    # The steps and run of the script that exists now.
    for key in ("steps", RUN_ENTRY):
        if built.get(key):
            report[key] = built[key]


def add_step_summary(report, step_plan_file, parts_file=None):
    """
    The report's step table: each step's state as the published code has it (published_states: the model publish
    wrote, else the build's model) over the step plan's. A step plan state the code does not have - a supervisor fix
    written after the code, its fix rounds used - is the step's "proposed" (status, element, reason: the
    supervisor's "not_applied", else that it is not in the code), never its state (NEW-122).
    """

    if not Path(step_plan_file).exists():
        return

    built = published_states(parts_file) if parts_file else {}
    unapplied = unapplied_fixes(report)
    report["steps"] = []

    for step in load(step_plan_file).get("steps", []):
        state = built.get(step["step"]) or {}
        planned = {"status": step.get("status"), "element": step.get("selected_key"),
                   "capability": step.get("capability", ""), "reason": step.get("reason", "")}
        now = {**planned, **{k: v for k, v in state.items() if k in planned}} if state else planned
        entry = {
            "step": step["step"],
            "label": step.get("label", str(step["step"])),
            "derived_from": step.get("derived_from"),
            "status": now["status"],
            "capability": now["capability"],
            "element": now["element"],
            "page": step.get("page"),
            "url": step.get("url"),
            "pre_actions": [p.get("key") for p in step.get("pre_actions", [])],
            "warnings": len(step.get("warnings", [])),
            "reason": "" if now["status"] in LOCATED_STATUSES else now["reason"],
            "diagnosis": step.get("diagnosis"),
        }
        fixes = step_fixes(unapplied, entry["label"], step["step"])
        unsettled = [f for f in fixes if f.get("unsettled")]
        if unsettled and (now["status"], now["element"]) == (planned["status"], planned["element"]):
            # NEW-143: the supervisor's fixes of this step undo each other: listed, the step kept as it is
            entry["proposed"] = {"status": now["status"], "element": now["element"], "unsettled": True,
                                 "reason": "; ".join(f"{f.get('problem')} ({f.get('reason')})" for f in unsettled)}
            # NEW-177/197: the elements those fixes proposed ("" is no element), matched to the step here, once; the
            # portal's step table reads them from the step's "proposed" and matches nothing itself
            proposed_elements = proposed_of(unsettled)
            if proposed_elements:
                entry["proposed"]["proposed_elements"] = proposed_elements
        elif (now["status"], now["element"]) != (planned["status"], planned["element"]):
            entry["proposed"] = {
                "status": planned["status"], "element": planned["element"],
                "reason": "; ".join(f"{f.get('problem')} ({f.get('reason')})" for f in fixes if f.get("problem"))
                          or "a later decision of the build, not in the published code",
            }
        report["steps"].append(entry)


def published_states(parts_file):
    """{step: its state as built ("built": status, element, capability, reason)} of the model publish wrote (the
    published model next to the build's, when not older than it), else of the build's model; {} without one."""

    parts_file = Path(parts_file)
    published = parts_file.with_name(parts_file.name.replace(".parts.json", ".published.json"))
    try:
        newer = published.exists() and (not parts_file.exists()
                                        or published.stat().st_mtime >= parts_file.stat().st_mtime)
        model = load(published if newer or not parts_file.exists() else parts_file)
    except (OSError, ValueError):
        return {}
    return {part.get("step"): part["built"] for part in model.get("steps") or []
            if isinstance(part, dict) and isinstance(part.get("built"), dict)}


def add_build_notes(report, parts_file):
    """
    The build's notes of each step (RUL-11: never in the generated script): the test model's step "notes" - why it
    is not automated, warnings, evidence, unverified pre-actions - and its page keyword's, in the report's step as
    "notes" (and "not_automated"), where the portal shows a step's build.
    """

    try:
        parts = load(parts_file)
    except (OSError, ValueError):
        return
    keyword_notes = {k.get("name"): k.get("notes") or [] for k in parts.get("keywords") or [] if isinstance(k, dict)}
    by_step = {}
    for part in parts.get("steps") or []:
        notes = list(part.get("notes") or [])
        # A model built before RUL-11: its step comments after the first are its notes.
        comments = [op["args"][0]["text"] for op in part.get("ops") or [] if op.get("op") == "comment"]
        notes += [c for c in comments[1:] if c not in notes]
        notes += [n for n in keyword_notes.get(part.get("keyword")) or [] if n not in notes]
        by_step[str(part.get("step"))] = (notes, part.get("not_automated"))
    for step in report.get("steps") or []:
        notes, not_automated = by_step.get(str(step.get("step")), ([], None))
        if notes:
            step["notes"] = notes
        if not_automated:
            step["not_automated"] = not_automated


def print_test_summary(report):

    # The run's result per step, when the test ran (add_run_results).
    ran = any("run" in step for step in report.get("steps", []))

    for step in report.get("steps", []):
        detail = step["element"] or step["reason"]
        pre = f" (pre: {', '.join(step['pre_actions'])})" if step["pre_actions"] else ""
        warn = f" [{step['warnings']} warning(s)]" if step["warnings"] else ""
        added = " (added check)" if step.get("derived_from") else ""
        added += f" (in {step['run_in']})" if step.get("run_in") else ""
        run = f"{step.get('run', '-'):9} " if ran else ""
        print(
            f"    {step['label']:>4} {step['status'] or '':12} {run}"
            f"{step['capability'][:30]:30} {str(detail)[:40]}{pre}{warn}{added}"
        )

    for step in report.get("steps", []):
        diagnosis = step.get("diagnosis")

        if diagnosis:
            print(f"    step {step['label']}: fix in {diagnosis['fix_in']} - {diagnosis['cause']}")
            print(f"      evidence  : {diagnosis['evidence']}")
            print(f"      suggestion: {diagnosis['suggestion']}")

    for stage, info in report["stages"].items():
        for warning in info.get("warnings", []):
            print(f"    {stage} warning: {warning}")

    for failed in report["stages"].get("plan", {}).get("failed_steps", []):
        blocking = "BLOCKING " if failed["blocking"] else ""
        print(
            f"    plan: {blocking}step {failed['step']} failed in "
            f"{len(failed['failed_in_attempts'])} attempt(s) - fix in "
            f"{failed['fix_in']}: {failed['cause']}"
        )
        print(f"      suggestion: {failed['suggestion']}")

    robot = run_entry(report) or None

    if robot:
        counts = ", ".join(f"{n} {status.lower()}" for status, n in (robot.get("step_counts") or {}).items())
        # NEW-103: the project's framework, never Robot for a Playwright project (a report without it: just "Run")
        print(f"  {report.get(RUN_FRAMEWORK) or 'Run'} ({robot['mode']}): {robot['result']}" + (f" - steps: {counts}" if counts else ""))

        if robot.get("failure"):
            failure = robot["failure"]

            if failure.get("label"):
                where = " (in its pre-action)" if failure.get("at") == "pre-action" else ""
                print(f"    failed at: step {failure['label']}{where} {failure['keyword']} - {failure['message']}")
                diagnosis = failure.get("diagnosis")
                if diagnosis:
                    print(f"      locate said: {failure['located']} - fix in {diagnosis['fix_in']}: {diagnosis['cause']}")
                elif failure.get("located") not in LOCATED_STATUSES:
                    print(f"      locate said: {failure['located']}")
                else:
                    print(f"      locate said: {failure['located']} (located in the crawl); "
                          f"what the page showed at run time: {robot['log']}")
            else:
                print(f"    failed at: {failure['keyword']} - {failure['message']}")

        for warning in robot.get("warnings", []):
            print(f"    run warning: {warning[:160]}")

    checked = report.get("checked")         # second_pass.CHECKED (NEW-247): passed twice, or checked once
    if checked:
        print(f"  Checked: {checked['state']} - {checked['why']}")
        if checked.get("varying"):
            print(f"    varied at step {checked.get('step')}: {', '.join(map(str, checked['varying']))}")

    if "error" in report:
        print(f"  ERROR: {report['error']}")

    partial = report.get("partial")

    if partial:
        what = f"published as {partial['suite']}" if partial.get("suite") else f"not built: {partial.get('error')}"
        run = f", {partial['run']}" if partial.get("run") else ""
        print(f"  Partial: steps 1-{partial['until_step']} of {partial['of']} {what}{run} "
              f"(step {partial['failed_step']} and later left out)")

    kept = report.get("published_kept")

    if kept:
        print(f"  Kept: the published script, which runs steps 1-{kept['runs_until']} of {kept['of']} "
              f"(this build failed at step {kept['failed_step']}; nothing was published)")

    usage = report.get("model_usage")

    if usage:
        stages = ", ".join(f"{name} {group['total_tokens']}" for name, group in usage["by_stage"].items())
        print(f"  Model : {usage['calls']} calls, {usage['prompt_tokens']} prompt + {usage['output_tokens']} "
              f"output tokens ({stages}) - {usage['log']}")

    for line in model_usage.claude_usage_lines(report.get("claude_usage")):
        print(f"  {line}")

    supervision = report.get("supervisor") or {}

    if supervision.get("checks") or supervision.get("warnings"):
        fixed = sum(len(check.get("applied") or []) for check in supervision.get("checks") or [])
        found = sum(len(check.get("findings") or []) for check in supervision.get("checks") or [])
        print(f"  Supervisor: {len(supervision.get('checks') or [])} check(s), {found} finding(s), {fixed} fixed, "
              f"{supervision.get('rounds', 0)} of {supervision.get('max_rounds')} fix round(s)"
              + (f", {len(supervision['warnings'])} WARNING(s)" if supervision.get("warnings") else ""))

    print(f"  Time  : {report['seconds']}s   Report: {Path(report['out']) / 'run_report.json'}")


def test_status(report):
    if "error" in report:
        return "ERROR"

    return run_entry(report).get("result", "DONE")
