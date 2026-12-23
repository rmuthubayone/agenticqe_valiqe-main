"""
A run's results read back onto the test's steps: Robot's output per step, the run's warnings, its report entry
and failure.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import re
from pathlib import Path

import plugin_robot
import playwright_runner
from build_common import load

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "RUN_TIMEOUT",
)


# The report's entry of the test's run, whichever framework ran it (run_entry reads it). A report written before
# the entry had this name has it under OLD_RUN_ENTRY.
RUN_ENTRY = "run_result"
OLD_RUN_ENTRY = "robot"


def run_entry(report):
    """The report's run entry ({} when the test did not run): RUN_ENTRY, else an older report's OLD_RUN_ENTRY."""

    report = report if isinstance(report, dict) else {}
    return report.get(RUN_ENTRY) or report.get(OLD_RUN_ENTRY) or {}


# ============================================================
# Robot results
# ============================================================

def run_warnings(output_xml):
    """
    Warnings Robot logged in the run (e.g. a soft check that failed),
    first line of each, without repeats.
    """

    if not Path(output_xml).exists():
        return []

    from robot.api import ExecutionResult

    result = ExecutionResult(str(output_xml))

    return list(dict.fromkeys(
        " ".join(str(message.message).split())[:300]
        for message in result.errors.messages
        if message.level == "WARN"
    ))


# Run result of one test step: its calls in the test body (inline
# pre-actions, then the step's keyword) as Robot reported them.
RUN_PASS, RUN_FAIL, RUN_WARN, RUN_NOT_RUN = "PASS", "FAIL", "WARN", "NOT RUN"
RUN_NOT_BUILT = "NOT BUILT"     # an added check left as a comment: nothing ran


def call_result(call):
    """
    (status, message) of one call of the test body: a soft check (Run
    Keyword And Warn On Failure) that passed over a failure is WARN.
    """

    message = " ".join(str(getattr(call, "message", "") or "").split())[:300]

    if call.status == "FAIL":
        return RUN_FAIL, message

    if call.status == "NOT RUN":
        return RUN_NOT_RUN, ""

    for child in getattr(call, "body", []):
        if getattr(child, "status", "") == "FAIL":
            return RUN_WARN, " ".join(str(getattr(child, "message", "") or "").split())[:300]

    return RUN_PASS, ""


STEP_COMMENT = re.compile(r"#\s*Step\s+(\d+(?:\.\d+)*)\b")
ROBOT_BLOCKS = ("FOR", "WHILE", "IF/ELSE ROOT", "TRY/EXCEPT ROOT", "GROUP")


def body_labels(test):
    """
    The step label of each call of a Robot test's body, read from the
    test file that ran: a call belongs to the "# Step N:" comment above
    it - also one the publisher added (Get Data before a step's call) or
    a person added by hand (an evidence capture after it). None when the
    file cannot be read or its calls are not the body's.
    """

    calls = [item for item in test.body if getattr(item, "type", "") == "KEYWORD"]
    blocks = [item for item in test.body if getattr(item, "type", "") in ROBOT_BLOCKS]

    if blocks or not test.source or not test.lineno:
        return None                    # FOR / IF blocks: not a plain list of calls

    try:
        lines = Path(test.source).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None

    labels, current = [], None

    for line in lines[test.lineno:]:
        if line.strip() and not line[0].isspace():
            break                      # the next test, or the next section
        text = line.strip()
        match = STEP_COMMENT.match(text)
        if match:
            current = match.group(1)
        elif text and not text.startswith(("#", "[", "...")):
            labels.append(current)

    return labels if len(labels) == len(calls) else None


def part_label(part):
    """The step label of a suite part, from its "# Step N:" comment line."""

    return next((m.group(1) for m in (STEP_COMMENT.search(line) for line in part.get("lines", [])) if m), None)


def step_calls(test, parts_steps):
    """
    The calls of each suite part, in order: by the test file's step
    comments (body_labels), else counted - each part's inline
    pre-action lines and its keyword call.
    """

    calls = [item for item in test.body if getattr(item, "type", "") == "KEYWORD"]
    labels = body_labels(test)
    owners = [part_label(part) for part in parts_steps]

    if labels is not None and all(owners) and len(set(owners)) == len(owners):
        by_label = {}
        for label, call in zip(labels, calls):
            by_label.setdefault(label, []).append(call)
        return [by_label.get(label, []) for label in owners]

    remaining, found = iter(calls), []
    for part in parts_steps:
        pre = sum(1 for line in part.get("lines", []) if line.strip() and not line.strip().startswith("#"))
        count = pre + (1 if part.get("keyword") else 0)
        found.append([call for call in (next(remaining, None) for _ in range(count)) if call is not None])
    return found


def step_results(test, parts_steps, flows=None):
    """
    [{"step", "keyword", "status", "message", "at", "value", "variable"}]
    per test step ("value": what a Read step kept), from one Robot test
    result: the test body's calls of each step of the
    suite parts (model_builder.py; step_calls) - its inline pre-action
    lines, its keyword call and what was added around it. "at": the
    failing call - "keyword" or "pre-action". flows: {task keyword: the
    keywords it calls} (playwright_runner.task_calls) - a failing task
    names the step whose keyword failed inside it.
    """

    results = []
    inside = {}         # task -> its failing call
    values = {}         # step -> the value its call read (a Read step's "${var} =")

    for part, mine in zip(parts_steps, step_calls(test, parts_steps)):
        value = assigned_value(mine[-1]) if mine else None
        if value is not None:
            values[str(part["step"])] = value
        pre = sum(1 for line in part.get("lines", []) if line.strip() and not line.strip().startswith("#"))
        count = len(mine) or (1 if part.get("keyword") else 0)
        entry = {"step": part["step"], "keyword": part.get("keyword")}

        if not count:
            # A step of a task keyword before its last (keyword_groups.py):
            # it ran inside the task's call - its result, "in" the task.
            # Else an added check left as a comment.
            if part.get("task"):
                results.append({**entry, "status": None, "message": "", "in": part["task"]})
            else:
                results.append({**entry, "status": RUN_NOT_BUILT, "message": ""})
            continue

        outcomes = [call_result(call) for call in mine]
        statuses = [status for status, _ in outcomes]
        failed = next((i for i, (status, _) in enumerate(outcomes) if status == RUN_FAIL), None)
        warned = next((i for i, (status, _) in enumerate(outcomes) if status == RUN_WARN), None)

        if failed is not None:
            at = "pre-action" if failed < pre or not part.get("keyword") else "keyword"
            results.append({**entry, "status": RUN_FAIL, "message": outcomes[failed][1], "at": at})
            if at == "keyword" and part.get("task"):
                inside[part["task"]] = mine[failed]
        elif warned is not None:
            results.append({**entry, "status": RUN_WARN, "message": outcomes[warned][1]})
        elif not mine or all(status == RUN_NOT_RUN for status in statuses):
            results.append({**entry, "status": RUN_NOT_RUN, "message": ""})
        else:
            results.append({**entry, "status": RUN_PASS, "message": ""})

    tasks = {part["task"]: result for part, result in zip(parts_steps, results)
             if part.get("task") and part.get("keyword")}

    for result in results:
        if result["status"] is None:
            ran = tasks.get(result["in"])
            result["status"] = ran["status"] if ran else RUN_NOT_RUN
            result["message"] = ran["message"] if ran else ""

    # A task (flow) keyword that failed: the step of the keyword that failed inside it, not the whole task.
    for task, call in inside.items():
        children = [child for child in getattr(call, "body", []) if getattr(child, "type", "") == "KEYWORD"]
        failing = next((i for i, child in enumerate(children) if child.status == "FAIL"), None)
        if failing is None:
            continue
        key = playwright_runner.name_key(children[failing].name)
        occurrence = sum(1 for child in children[:failing + 1] if playwright_runner.name_key(child.name) == key)
        playwright_runner.settle_task(results, parts_steps, task, (flows or {}).get(task, []),
                                      children[failing].name, occurrence)

    playwright_runner.add_values(results, parts_steps, values)
    return results


def assigned_value(call):
    """
    The value a call kept in its variable ("${total} =  Read Total"), as Robot logs it ("${total} = 42"), None for
    a call that keeps none.
    """

    names = [str(name).rstrip("= ").strip() for name in getattr(call, "assign", None) or ()]
    if len(names) != 1 or getattr(call, "status", "") != "PASS":
        return None
    prefix = f"{names[0]} = "
    for item in reversed(list(getattr(call, "body", []) or [])):
        text = str(getattr(item, "message", "") or "") if getattr(item, "type", "") == "MESSAGE" else ""
        if text.startswith(prefix):
            return text[len(prefix):][:1000]
    return None


def timeout_report(mode, seconds, log_file):
    return {"mode": mode, "result": RUN_TIMEOUT, "failure": {"message": f"stopped after {seconds} s (--run-timeout)"},
            "steps": [], "warnings": [], "log": str(log_file)}


def robot_report(suite, parts_file, mode, log_file, warnings=None):
    """
    report[RUN_ENTRY] of one test from its Robot result suite (None: no
    result): PASS / FAIL / ERROR, the first failure, and the result of
    every test step (step_results).
    """

    tests = list(suite.all_tests) if suite is not None else []

    if not tests:
        return {"mode": mode, "result": "ERROR", "failure": None, "steps": [], "warnings": warnings or [],
                "log": str(log_file)}

    # The steps with their Robot lines (plugin_robot.robot_parts): a Robot run's calls are read by them.
    model = plugin_robot.robot_parts(load(parts_file)) if Path(parts_file).exists() else {}
    parts = model.get("steps", [])

    if suite.statistics.skipped >= suite.statistics.total:
        # Every test skipped is no run: never PASS (BUG-113; the same for every framework).
        return {"mode": mode, "result": "ERROR", "failed_tests": 0,
                "failure": {"message": "every test was skipped: no test ran"}, "steps": [],
                "warnings": warnings or [], "log": str(log_file)}

    return {
        "mode": mode,
        "result": "PASS" if suite.statistics.failed == 0 else "FAIL",
        "failed_tests": suite.statistics.failed,
        "failure": suite_failure(suite),
        "steps": step_results(tests[0], parts, playwright_runner.task_calls(model)) if parts else [],
        "warnings": warnings or [],
        "log": str(log_file),
    }


def add_run_results(report):
    """
    The run's result on the report's steps ("run", "run_message"); the
    first failing step on the failure ("step", "label", "at", and what the
    locate stage said about it: "located", "diagnosis").
    """

    robot = run_entry(report)
    by_step = {result["step"]: result for result in robot.get("steps", [])}

    for step in report.get("steps", []):
        result = by_step.get(step["step"])

        if result is not None:
            step["run"] = result["status"]
            step["run_message"] = result["message"]
            if result.get("in"):
                step["run_in"] = result["in"]
            if result.get("inferred"):
                # placed as passed by its task's failure (settle_task), not observed (ARC-54). A step inside a task
                # whose call PASSED did run and pass (any failing step fails the call), so it stays proof.
                step["run_inferred"] = True

    # The failing call's own step, before the steps that ran inside it.
    failing = [s for s in report.get("steps", []) if s.get("run") == RUN_FAIL]
    first = next((s for s in failing if not s.get("run_in")), failing[0] if failing else None)

    if first is not None and robot.get("failure"):
        robot["failure"].update({
            "step": first["step"],
            "label": first["label"],
            "at": by_step[first["step"]].get("at"),
            "located": first["status"],
            "diagnosis": first.get("diagnosis"),
        })
        if by_step[first["step"]].get("call"):
            # placed inside its task: the step's own keyword failed, not the task's
            robot["failure"]["keyword"] = by_step[first["step"]]["call"]

    if robot.get("steps"):
        counts = {}

        for result in robot["steps"]:
            counts[result["status"]] = counts.get(result["status"], 0) + 1

        robot["step_counts"] = counts


def suite_failure(suite):
    """
    The first failing call of a result suite's failed test body (a
    capability keyword, i.e. one test step, or a pre-action) and the
    failure message.
    """

    for test in suite.all_tests:

        if test.status != "FAIL":
            continue

        message = " ".join(str(test.message).split())[:300]

        for item in test.body:
            if getattr(item, "status", "") == "FAIL":
                return {"test": test.name, "keyword": getattr(item, "name", ""), "message": message}

        return {"test": test.name, "keyword": "", "message": message}

    return None
