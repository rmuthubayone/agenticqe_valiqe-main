"""
The runner for a test written as Playwright TypeScript: runs the spec itself - no Robot Framework - and reads
the result as the orchestrator reads any run's (the "robot" entry of its report, whatever ran the test).

    plan(spec, mode, browser, env_name, results, capture)   (argv, env): the command that runs one spec
    read(report_json, parts_file, mode, log_file)           the run as the orchestrator's report entry:
                                                            {"mode", "result" (PASS / FAIL / ERROR), "failed_tests",
                                                            "failure" {"test", "keyword", "message"},
                                                            "steps" [{"step", "keyword", "status", "message", "at",
                                                                      "value", "variable" (a step that read one)}],
                                                            "warnings", "log"}
    summary(report)                                          the run in one line

The spec is one of a Playwright project (Apps/<app>/playwright-ts/tests/<test>.spec.ts) with its own
playwright.config.ts; Playwright Test is the framework's own (node_modules/@playwright/test, found from the
project up). Each step of a generated test runs inside step() (support/capture.ts), named "step <id>: <keyword>"
in the report: that is how the result of each test step is read. A run with a capture folder (discovery) has the
failing step's page captured (playwright_capture.py).

Usage:
    argv, env = plan(spec, "live", "headless", None, results_dir, capture_folder)
    ... run argv with env, in the project's folder ...
    report = read(results_dir / "results.json", parts.json, "live", run.log)
"""

import json
import re
import shutil
from pathlib import Path

PW_CLI = Path("node_modules") / "@playwright" / "test" / "cli.js"
REPORT_FILE = "results.json"
HTML_FOLDER = "html"                 # Playwright's HTML report of a live run: <results>/html/index.html
EXECUTION_FOLDER = "report"          # the execution report of a live run: <results>/report/index.html
# The execution report (a page per test with its data, checks and screenshots), the platform's own copy: a project
# published before it had support/executionReport.ts gets the report too.
def _map_reporter():
    """The execution report's reporter of the Playwright TypeScript map (run.reporter, from the agent folder)."""
    amap = json.loads((Path(__file__).resolve().parent / "framework_maps" / "playwright-ts.json").read_text(encoding="utf-8"))
    return Path(__file__).resolve().parent.parent / amap["run"]["reporter"]


EXECUTION_REPORTER = _map_reporter()
STEP_TITLE = re.compile(r"^step (.+?): (.*)$")
# A frame of an error's stack: "at [async] Class.method (file:line:column)" (or no name: "at file:line:column").
FRAME = re.compile(r"^\s*at (?:async )?(?:(\S+) \()?(.+?):(\d+):\d+\)?\s*$")
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
RESULT_PASS, RESULT_FAIL, RESULT_ERROR = "PASS", "FAIL", "ERROR"
STATUS_PASS, STATUS_FAIL, STATUS_NOT_RUN, STATUS_NOT_BUILT = "PASS", "FAIL", "NOT RUN", "NOT BUILT"
MAX_MESSAGE = 300


# ============================================================
# The command
# ============================================================

# A Playwright project's configuration: TypeScript's, else JavaScript's (Apps/<app>/playwright-js/).
CONFIG_FILES = ("playwright.config.ts", "playwright.config.js")


def project_of(spec):
    """The Playwright project a spec is in: the folder of its playwright.config.ts / .js (tests/<spec> sits one
    below)."""

    folder = Path(spec).resolve().parent
    for candidate in (folder, *folder.parents):
        if any((candidate / name).is_file() for name in CONFIG_FILES):
            return candidate
    return folder.parent


def config_of(project):
    """The project's configuration file (CONFIG_FILES, the first there; TypeScript's when none is)."""

    return next((Path(project) / name for name in CONFIG_FILES if (Path(project) / name).is_file()),
                Path(project) / CONFIG_FILES[0])


def playwright_cli(project):
    """The Playwright Test command line node finds from the project: its own node_modules or a parent's."""

    project = Path(project).resolve()
    for candidate in (project, *project.parents):
        if (candidate / PW_CLI).is_file():
            return candidate / PW_CLI
    return None


def file_filter(spec, project):
    """The positional argument that selects exactly this spec file. Playwright reads it as a case-insensitive regex
    matched anywhere in the file's full path, so the whole path is escaped and anchored at both ends: a name that ends
    another's name, the same name in another folder, or a name holding ( ) + [ ] still picks only its own file."""
    spec = Path(spec).resolve()
    parts = [spec.anchor.rstrip("\\/")] + list(spec.parts[1:])
    escaped = [re.sub(r"[.*+?^${}()|\[\]\\/]", lambda m: "\\" + m.group(0), part) for part in parts]
    return "^" + r"[\\/]".join(escaped) + "$"


def plan(spec, mode, browser, env_name, results, capture=None):
    """
    (argv, env, cwd) of one spec's run. mode: "live" or "dry" (--list: the test is only loaded). browser: "headed"
    / "headless" (the generated tests' QE_BROWSER). capture: the folder a discovery run captures into.
    Raises ValueError saying what the machine lacks (Node.js, npm install).
    """

    node = shutil.which("node")
    if not node:
        raise ValueError("Node.js is not installed on this machine (node is not on PATH)")
    project = project_of(spec)
    cli = playwright_cli(project)
    if cli is None:
        raise ValueError(f"run npm install in {project} first (node_modules/@playwright/test is missing)")
    results = Path(results)
    results.mkdir(parents=True, exist_ok=True)
    # A live run also writes Playwright's own HTML report (results/html/index.html: the portal's "Playwright report")
    # and the execution report (results/report/index.html).
    reporter = "--reporter=json" if mode == "dry" else f"--reporter=json,html,{EXECUTION_REPORTER}"
    argv = [node, str(cli), "test", "--config", str(config_of(project)), reporter,
            "--output", str(results / "artifacts"), file_filter(spec, project)]
    if mode == "dry":
        argv.insert(argv.index(reporter), "--list")
    env = {"FORCE_COLOR": "0", "PLAYWRIGHT_JSON_OUTPUT_NAME": str(results / REPORT_FILE),
           "PLAYWRIGHT_HTML_OUTPUT_DIR": str(results / HTML_FOLDER), "PLAYWRIGHT_HTML_OPEN": "never",
           "EXECUTION_REPORT_DIR": str(results / EXECUTION_FOLDER)}
    if browser:
        env["QE_BROWSER"] = str(browser)
    if env_name:
        env["QE_ENV"] = str(env_name)
    if capture:
        env["QE_CAPTURE_DIR"] = str(Path(capture).resolve())
    return argv, env, project


# ============================================================
# The result
# ============================================================

def clean(text, limit=MAX_MESSAGE):
    return " ".join(ANSI.sub("", str(text or "")).split())[:limit]


def walk(steps):
    """A test result's steps, nested ones after their parent, in order."""

    for step in steps or []:
        yield step
        yield from walk(step.get("steps"))


def specs_of(suite):
    for spec in suite.get("specs") or []:
        yield spec
    for child in suite.get("suites") or []:
        yield from specs_of(child)


def step_outcomes(attempt):
    """{step id: (status, message)} of the generated steps an attempt ran (the first failing run of one id wins)."""

    found = {}
    for step in walk(attempt.get("steps")):
        named = STEP_TITLE.match(step.get("title") or "")
        if not named:
            continue
        error = step.get("error")
        status, message = (STATUS_FAIL, clean((error or {}).get("message"))) if error else (STATUS_PASS, "")
        if named.group(1) not in found or status == STATUS_FAIL and found[named.group(1)][0] != STATUS_FAIL:
            found[named.group(1)] = (status, message)
    return found


def name_key(name):
    """A keyword's or method's name, compared across frameworks ("Select Plan Product", selectPlanProduct, select_plan_product)."""

    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def task_calls(parts):
    """{task (flow) keyword: the keywords it calls, in order} - a flow calls its steps' own keywords, one per step."""

    found = {}
    for keyword in parts.get("keywords") or []:
        calls = [op["args"][0]["text"] for op in keyword.get("ops") or []
                 if op.get("op") == "call" and op.get("args") and isinstance(op["args"][0], dict)]
        if calls:
            found[keyword["name"]] = calls
    return found


def settle_task(results, parts_steps, task, calls, failed, occurrence=1):
    """
    The steps of a task whose call failed, from the keyword that failed inside it (`failed`: its `occurrence`-th call
    of that keyword): that step FAILs with the task's message, its steps before it passed (marked "inferred": they
    were placed by the failure, not observed one by one) and the ones after it did not run. Framework-neutral (the Robot run uses it too). False, nothing changed, when the failure cannot be placed.
    """

    rows = [result for part, result in zip(parts_steps, results) if part.get("task") == task]
    if not rows or len(rows) != len(calls):
        return False
    at = [i for i, call in enumerate(calls) if name_key(call) == name_key(failed)]
    own = rows[-1]                      # the task's call is its last step's
    if len(at) < occurrence or own["status"] != STATUS_FAIL or own.get("at", "keyword") != "keyword":
        return False
    index, message = at[occurrence - 1], own["message"]
    for i, result in enumerate(rows):
        result.pop("at", None)
        if i < index:
            result.update(status=STATUS_PASS, message="", inferred=True)
        elif i == index:
            result.update(status=STATUS_FAIL, message=message, at="keyword", call=calls[i])
        else:
            result.update(status=STATUS_NOT_RUN, message="")
    return True


def failed_call(stack, task, calls):
    """
    (keyword, occurrence) of the call that failed inside a task's flow method, from the error's stack: the frame the
    flow method called. Two calls of one keyword in the flow are told apart by the flow's source lines. None when the
    stack does not show it.
    """

    frames = [(m.group(1) or "", m.group(2), int(m.group(3)))
              for m in (FRAME.match(line) for line in str(stack or "").splitlines()) if m]
    keys = [name_key(call) for call in calls]
    for j in range(1, len(frames)):
        flow = frames[j][0].split(".")[-1]
        if name_key(flow) != name_key(task):
            continue
        inner = frames[j - 1][0].split(".")[-1]
        if name_key(inner) not in keys:
            return None
        if keys.count(name_key(inner)) == 1:
            return inner, 1
        try:
            lines = Path(frames[j][1]).read_text(encoding="utf-8").splitlines()[:frames[j][2]]
        except OSError:
            return None
        start = max((i for i, line in enumerate(lines) if re.search(rf"\b{re.escape(flow)}\s*\(", line)
                     and not re.search(rf"\.{re.escape(flow)}\s*\(", line)), default=None)
        if start is None:
            return None
        occurrence = sum(1 for line in lines[start + 1:] if re.search(rf"\.{re.escape(inner)}\s*\(", line))
        return (inner, occurrence) if occurrence else None
    return None


def step_stacks(attempt):
    """{step id: its error's stack} of the generated steps that failed in an attempt (the first one of an id)."""

    found = {}
    for step in walk(attempt.get("steps")):
        named = STEP_TITLE.match(step.get("title") or "")
        if named and step.get("error") and named.group(1) not in found:
            found[named.group(1)] = (step["error"].get("stack") or step["error"].get("message") or "")
    return found


def step_results(outcomes, parts_steps):
    """
    One entry per step of the test (parts.json "steps"), as the Robot run reads them: a step with a page keyword has
    the result its call had (NOT RUN when the test stopped before it); one without a call is a check left as a
    comment (NOT BUILT), or a step that ran inside its task's call (the task's result).
    """

    results = []
    for part in parts_steps:
        entry = {"step": part["step"], "keyword": part.get("keyword")}
        found = outcomes.get(str(part["step"]))
        if found:
            status, message = found
            results.append({**entry, "status": status, "message": message,
                            **({"at": "keyword"} if status == STATUS_FAIL else {})})
        elif part.get("keyword"):
            results.append({**entry, "status": STATUS_NOT_RUN, "message": ""})
        elif part.get("task"):
            results.append({**entry, "status": None, "message": "", "in": part["task"]})
        else:
            results.append({**entry, "status": STATUS_NOT_BUILT, "message": ""})
    tasks = {part["task"]: result for part, result in zip(parts_steps, results)
             if part.get("task") and part.get("keyword")}
    for result in results:
        if result["status"] is None:
            ran = tasks.get(result["in"])
            result["status"] = ran["status"] if ran else STATUS_NOT_RUN
            result["message"] = ran["message"] if ran else ""
    return results


def read_values(attempt):
    """{step id: the value it read} of an attempt (support/capture.ts: its "value" annotations)."""

    found = {}
    for annotation in attempt.get("annotations") or []:
        if annotation.get("type") != "value":
            continue
        try:
            record = json.loads(annotation.get("description") or "")
            found[str(record["step"])] = str(record["value"])
        except (ValueError, KeyError, TypeError):
            continue
    return found


def add_values(results, parts_steps, values):
    """
    A step that read a value has it in its result: "value", and "variable" - the name the test keeps it under
    (parts.json "assign"), which a later step or test can take it by. Framework-neutral (the Robot run uses it too).
    """

    for part, result in zip(parts_steps, results):
        value = values.get(str(part["step"]))
        if value is not None and result.get("status") == STATUS_PASS:
            result["value"] = value
            if part.get("assign"):
                result["variable"] = part["assign"]


def read(report_json, parts_file, mode, log_file):
    """The run as the orchestrator's report entry (see the module's docstring); ERROR when it ran no test."""

    entry = {"mode": mode, "result": RESULT_ERROR, "failure": None, "steps": [], "warnings": [], "log": str(log_file)}
    try:
        report = json.loads(Path(report_json).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return entry
    found = [(spec, test) for suite in report.get("suites") or [] for spec in specs_of(suite)
             for test in spec.get("tests") or []]
    entry["errors"] = [clean(e.get("message")) for e in report.get("errors") or [] if e.get("message")]
    if not found:
        return entry
    if mode == "dry":
        return {**entry, "result": RESULT_PASS, "failed_tests": 0, "errors": entry["errors"]}
    if mode != "dry" and all(test.get("status") == "skipped" for _, test in found):
        # Every test skipped is no run: never PASS or FAIL (BUG-113; the same for every framework).
        return {**entry, "failure": {"message": "every test was skipped: no test ran"}}
    # Every (spec, test, project): a data set is a spec of its own ("<title> - <data set>"), a browser a project
    # of each test (BUG-99). The run fails when any of them failed; the steps are the first failing one's.
    failed_runs = [(spec, test) for spec, test in found if not test_passed(test)]
    spec, test = failed_runs[0] if failed_runs else found[0]
    attempts = test.get("results") or []
    last = attempts[-1] if attempts else {}
    passed = not failed_runs
    outcomes = step_outcomes(last)
    model = json.loads(Path(parts_file).read_text(encoding="utf-8")) if Path(parts_file).exists() else {}
    parts = model.get("steps", [])
    steps = step_results(outcomes, parts) if parts else []
    # A task (flow) that failed: the step of the call inside it that failed, not the whole task.
    flows, stacks = task_calls(model), step_stacks(last)
    for part, result in zip(parts, steps):
        if part.get("task") and part.get("keyword") and result["status"] == STATUS_FAIL:
            calls = flows.get(part["keyword"]) or []
            placed = failed_call(stacks.get(str(part["step"])), part["keyword"], calls)
            if placed:
                settle_task(steps, parts, part["task"], calls, *placed)
    add_values(steps, parts, read_values(last))
    entry.update(result=RESULT_PASS if passed else RESULT_FAIL, failed_tests=len(failed_runs),
                 steps=steps,
                 warnings=[clean(a.get("description")) for a in last.get("annotations") or []
                           if a.get("type") == "warning"] +
                          [clean(a.get("description")) for a in test.get("annotations") or [] if a.get("type") == "warning"])
    if not passed:
        error = last.get("error") or (last.get("errors") or [{}])[0]
        # the failing call's own step, before the steps that ran inside its task
        failing = next((s for s in entry["steps"] if s["status"] == STATUS_FAIL and not s.get("in")),
                       next((s for s in entry["steps"] if s["status"] == STATUS_FAIL), None))
        entry["failure"] = {"test": spec.get("title") or "",
                            "keyword": (failing or {}).get("keyword") or (failing or {}).get("call") or "",
                            "message": clean((failing or {}).get("message") or (error or {}).get("message"))}
        if len(found) > 1:          # several data sets or browsers: which of them failed
            entry["failure"]["where"] = [where(s, t) for s, t in failed_runs]
    return entry


def test_passed(test):
    """A test entry (one project's run of a spec) that passed, or was skipped."""
    attempts = test.get("results") or []
    last = attempts[-1] if attempts else {}
    return test.get("status") in ("expected", "flaky", "skipped") and last.get("status") in ("passed", None)


def where(spec, test):
    """'<spec title> (<browser>)': the data set (in the spec's title) and the browser project of a test entry."""
    title = spec.get("title") or ""
    project = test.get("projectName") or test.get("projectId") or ""
    return f"{title} ({project})" if project else title


def summary(report):
    """The run in one line, for a log."""

    steps = report.get("steps") or []
    ran = sum(1 for s in steps if s["status"] in (STATUS_PASS, STATUS_FAIL))
    return f"{report.get('result')}: {ran} of {len(steps)} step(s) ran"
