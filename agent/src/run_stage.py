"""
The run stage: the published test run by Robot or Playwright, with its capture, self-heal listener, framework
variables and time limit.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import python_choice
from workspace import crawl_configs_dir
import framework_publisher
import playwright_capture
import playwright_runner
import run_heal
import script_language
import selfheal_loading
import secret_values
from robot_check import check_suite
from qe_common import framework_dir
from build_common import StageError, build_settings, learning_app, load, reset_log, run_command, save, usage_logged
from build_scans import app_configs, deny_phrases
from run_results import RUN_FAIL, robot_report, run_warnings, timeout_report, RUN_ENTRY

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "BROWSER_ENV",
    "CAPTURE_DIR",
    "CODE_DIR",
    "ROUTE_FILE",
    "RUN_TIMEOUT",
    "parallel_run",
)


def capture_config(context):
    """
    What a discovery run's capture needs of the application's crawl config: how its popups read (popup_words,
    deny_actions) for a popup covering a step, and the plain texts it adds as the crawl does (run_capture.text_pass).
    """

    try:
        library = load(context["out"] / ROUTE_FILE).get("library")
    except (OSError, ValueError):
        library = None
    configs = app_configs(library) if library else []
    # Where the application's secrets are (a file path and ${env:...} names, never a value): the capture hides
    # them in what it writes (secret_values.clean_scan).
    credentials = next((c["credentials_file"] for c in configs if c.get("credentials_file")), None)
    if credentials and not Path(credentials).is_absolute():
        credentials = str((crawl_configs_dir(__file__) / credentials).resolve())
    return {"popup_words": next((c["popup_words"] for c in configs if c.get("popup_words")), None) or {},
            "deny_actions": deny_phrases(library) if library else [],
            # The text pass's settings, with the words a project adds (its message words: NEW-125).
            "text_pass": next(({k: c[k] for k in c if k.startswith("text_pass") or k in ("words", "languages")}
                               for c in configs if any(k.startswith("text_pass") or k in ("words", "languages")
                                                       for k in c)), {}),
            "credentials_file": credentials,
            "secret_env": sorted({f"${{env:{name}}}" for c in configs
                                  for name in secret_values.env_references(c)})}


def script_target(args):
    """
    The script framework the test is built for alone (--framework with --framework-targets naming one framework whose
    map has its language: playwright-ts, playwright-js, playwright-py - or an older name of one), else None: its
    tests are the files written there, built and run from the test model (test_model.py) in that language - the
    Robot test is not published or run.
    """

    if not getattr(args, "framework", None):
        return None
    targets = [script_language.canonical(t) for t in str(getattr(args, "framework_targets", "") or "").split(",")
               if t.strip()]
    return targets[0] if len(targets) == 1 and targets[0] in script_language.script_targets() else None


def playwright_target(args):
    """True when the test is built for a framework Playwright Test runs (its map's "runner": TypeScript, JavaScript):
    the spec runs with playwright_runner.py."""

    target = script_target(args)
    return bool(target) and script_language.load(target).get("runner") == "playwright-test"


def playwright_spec(context):
    """
    The test file this build wrote for its script framework (framework_publisher.py), where the framework's map puts
    it: Apps/<app>/playwright-ts/tests/<test>.spec.ts, playwright-js/tests/<test>.spec.js,
    playwright-py/tests/test_<test>.py.
    """

    args = context["args"]
    from publish_engine import ScriptWriter
    writer = ScriptWriter(script_language.load(script_target(args) or "playwright-ts"))
    asked = str(getattr(args, "framework_targets", "") or "").split(",")[0]    # an older name keeps its folder
    from script_publisher import recorded_test_files
    folder = script_language.folder(asked, writer.amap)
    writer.file_names = recorded_test_files(script_app_root(args), folder)    # the name the publish gave its file
    return script_app_root(args) / folder / writer.test_path(context["out"].name)


def script_app_root(args):
    """The framework's application folder a script build publishes into: Apps/<app>/ (--apps-dir, else the
    framework's Apps)."""

    apps = Path(args.apps_dir) if getattr(args, "apps_dir", None) else framework_dir() / "Apps"
    return apps / args.framework


def reuse_source(args):
    """
    (application folder, target) whose published methods and flows a build reuses (framework_index.use): a
    framework given (--framework), its application - the script framework's project, else its Robot application
    (Pages/Resources); none given, () - the agent's own Robot pages (agent/framework.json).
    """

    if not getattr(args, "framework", None):
        return ()
    if script_target(args):
        # The name it was asked by: an older name keeps the folder it publishes into (script_language.folder,
        # BUG-111), so the build reads the methods and flows where they are.
        return script_app_root(args), next(t.strip() for t in str(args.framework_targets).split(",") if t.strip())
    return script_app_root(args), build_target(args)


def framework_chosen(args):
    """None when the build has its framework chosen (--framework APP and --framework-targets); else what to tell the
    person (framework_publisher.NO_FRAMEWORK): there is no default framework."""

    if getattr(args, "framework", None) and str(getattr(args, "framework_targets", "") or "").strip(" ,"):
        return None
    return framework_publisher.NO_FRAMEWORK


def build_target(args):
    """The framework the build's test is built and run in: the first --framework-targets names (an older name as its
    framework, script_language.canonical). Its map says where its files go ("files") and what runs them ("runner").
    None chosen: ValueError (framework_chosen says it first, before a build starts)."""

    if framework_chosen(args):
        raise ValueError(framework_publisher.NO_FRAMEWORK)
    return script_language.canonical(str(args.framework_targets).split(",")[0].strip())


def build_files(args):
    """The build target's "files" block of its framework map."""

    return script_language.load(build_target(args)).get("files") or {}


def engine_test(context):
    """The test the publish engine wrote for this build (framework_publisher.py, --framework), where its framework's
    map puts it: a script framework's (playwright_spec), else Apps/<app>/<files.test>."""

    args = context["args"]
    if script_target(args):
        return playwright_spec(context)
    return script_app_root(args) / build_files(args)["test"].format(test=context["out"].name)


def engine_robot_root(context):
    """The framework's folder when the run is of a test the publish engine wrote into it (a Robot build with
    --framework), else None: the run starts there, as the framework's own runs do."""

    args = context["args"]
    if not getattr(args, "framework", None) or script_target(args):
        return None
    apps = Path(args.apps_dir) if getattr(args, "apps_dir", None) else framework_dir() / "Apps"
    return apps.resolve().parent


def refuse_unfit_script(context, script):
    """The one check before a run of a published script (NEW-283): it is there, and is not empty or cut short
    (framework_writes.run_problems). A script that is not fit stops the run naming the file, instead of a run that
    runs nothing."""

    import framework_writes
    if not script.is_file():
        errors, said = [f"{script} was not written"], "it was not published"
    else:
        errors = framework_writes.run_problems([script])
        said = "; ".join(errors)
    if errors:
        context["report"].setdefault("stages", {})["run"] = {"seconds": 0, "status": "FAILED", "errors": errors}
        for error in errors:
            print(f"  [run] ERROR {error}")
        raise StageError(f"{script.name} would not run: {said}")


def stage_run_playwright(context):
    """
    The run stage of a test built as Playwright TypeScript: the spec itself runs (playwright_runner.py), no Robot.
    A discovery run has the page where a step fails captured as the Robot run's listener does
    (playwright_capture.py: the same files, run_capture.py's format); the result is the report's run entry
    (run_results.RUN_ENTRY: whatever ran the test), read by the discovery rounds as before.
    """

    args, report, paths = context["args"], context["report"], context["paths"]
    spec = playwright_spec(context)
    results = paths["results"]
    log = context["logs"] / "run.log"
    reset_log(context, "run")
    refuse_unfit_script(context, spec)
    shutil.rmtree(results, ignore_errors=True)
    capture = None
    if getattr(args, "discover", 0):
        capture = context["out"] / CAPTURE_DIR / "run"
        playwright_capture.prepare(capture, capture_config(context))
    choice = args.browser or os.environ.get(BROWSER_ENV, "headless").strip().lower()
    if choice not in ("headed", "headless"):
        raise SystemExit(f"{BROWSER_ENV}={choice!r}: use 'headed' or 'headless'")
    try:
        argv, env, cwd = playwright_runner.plan(spec, args.run, choice, os.environ.get("QE_ENV"), results, capture)
    except ValueError as error:
        report["stages"]["run"] = {"seconds": 0, "status": "FAILED", "errors": [str(error)]}
        print(f"  [run] ERROR {error}")
        raise StageError(f"{spec.name} would not run: {error}")
    # A step whose element does not show is healed while the test runs (run_heal.py, through the runtime).
    heal = script_heal_env(context, script_target(args) or "playwright-ts")
    env = {**env, **heal}
    argv, env = script_selfheal(context, script_target(args) or "playwright-ts", argv, env)
    print(f"  [run] {args.run} run of {spec.name} (Playwright) ...", flush=True)
    with heal_usage(context, heal):
        code = run_command(context, "run", argv, allowed_codes=range(0, 250), quiet=True, timeout=run_timeout(args),
                           env=env, cwd=cwd)
    script_heals(context)
    selfheal_summary(context)
    if capture is not None:
        playwright_capture.finish(capture)
    if code is None:
        report[RUN_ENTRY] = timeout_report(args.run, run_timeout(args), log)
        report["stages"]["run"]["result"] = RUN_TIMEOUT
        print(f"  [run] ... {RUN_TIMEOUT}: stopped after {run_timeout(args)} s (--run-timeout); see {log}")
        return
    report[RUN_ENTRY] = playwright_runner.read(Path(results) / playwright_runner.REPORT_FILE,
                                             paths["suite"].with_suffix(".parts.json"), args.run, log)
    entry = report["stages"]["run"]
    entry["result"] = report[RUN_ENTRY]["result"]
    failing = [s for s in report[RUN_ENTRY]["steps"] if s["status"] == RUN_FAIL]
    failed = next((s for s in failing if not s.get("in")), failing[0] if failing else None)
    labels = ({s["step"]: s.get("label", str(s["step"])) for s in load(paths["step_plan"]).get("steps", [])}
              if paths["step_plan"].exists() else {})
    at = (f" at step {labels.get(failed['step'], failed['step'])} ({failed.get('keyword') or failed.get('call')})"
          if failed else "")
    print(f"  [run] ... {report[RUN_ENTRY]['result']}{at} ({entry['seconds']}s)")


# A dry run of a Python test: the file loaded (its imports, its page classes), its test not run.
PYTHON_LOAD_ONLY = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='load_only')"
PYTHON_RESULT = re.compile(r"^(PASS|FAIL)\s+(\w+)(?::\s*(.*))?$", re.M)


def script_heal_env(context, target):
    """
    The settings of a script framework's live discovery run that heals (RUN_HEAL), as its map's "runtime" "heal"
    names them: the command its runtime calls to find an element again (run_heal.py's command line, with the
    build's folder), the scan script's file and the wait - {} when the run does not heal or the map has no heal.
    The heal folder starts empty, as a Robot run's does.
    """

    args = context["args"]
    names = (script_language.load(target).get("runtime") or {}).get("heal")
    if not (build_settings(args).run_heal and names and getattr(args, "discover", 0) and args.run == "live"):
        return {}
    folder = context["out"] / CAPTURE_DIR / run_heal.HEAL_DIR
    shutil.rmtree(folder, ignore_errors=True)
    playwright_capture.prepare(folder, capture_config(context))
    command = [sys.executable, str((CODE_DIR / "run_heal.py").resolve()), str(Path(context["out"]).resolve())]
    return {names["command"]: json.dumps(command), names["scripts"]: str((folder / playwright_capture.SCRIPTS_FILE).resolve()),
            names["wait_ms"]: str(int(run_heal.HEAL_WAIT * 1000))}


def heal_usage(context, heal):
    """A run that heals has its heals' model calls logged as the build's (as a Robot run's are)."""

    return usage_logged(context["logs"], context["build"], "heal") if heal else contextlib.nullcontext()


def script_heals(context):
    """A script run's heals into the report (report "heals"), as a Robot run's are."""

    heals = context["out"] / CAPTURE_DIR / run_heal.HEAL_DIR / run_heal.HEALS_FILE
    if heals.exists():
        context["report"]["heals"] = load(heals)


def stage_run_python(context):
    """
    The run stage of a test built for a framework whose tests Python runs (its map's "runner": "python" - Playwright
    Python): the test file itself runs (python tests/test_<test>.py, its main()), no Robot; a dry run only loads it.
    The result is the report's run entry, as a Playwright run's is: the test's PASS / FAIL, its failure and the
    result of each step - the runtime's step() writes each to the run's step results (STEP_RESULTS_ENV). A discovery
    run has the page where a step fails captured as a TypeScript run's is (playwright_capture.py, the runtime's
    capture into QE_CAPTURE_DIR).
    """

    args, report = context["args"], context["report"]
    test_file = playwright_spec(context)
    log = context["logs"] / "run.log"
    reset_log(context, "run")
    refuse_unfit_script(context, test_file)
    choice = args.browser or os.environ.get(BROWSER_ENV, "headless").strip().lower()
    if choice not in ("headed", "headless"):
        raise SystemExit(f"{BROWSER_ENV}={choice!r}: use 'headed' or 'headless'")
    paths = context.get("paths") or {}         # a run of a published test without its build's files: none
    results = Path(paths.get("results") or context["out"] / build_files(args)["results"])
    shutil.rmtree(results, ignore_errors=True)
    results.mkdir(parents=True, exist_ok=True)
    steps_file = results / PYTHON_STEPS_FILE
    env = {"QE_BROWSER": choice, "PYTHONIOENCODING": "utf-8", STEP_RESULTS_ENV: str(steps_file.resolve())}
    if os.environ.get("QE_ENV"):
        env["QE_ENV"] = os.environ["QE_ENV"]
    capture = None
    if getattr(args, "discover", 0) and args.run == "live":
        capture = context["out"] / CAPTURE_DIR / "run"
        playwright_capture.prepare(capture, capture_config(context))
        env["QE_CAPTURE_DIR"] = str(Path(capture).resolve())
    python = project_python(test_file.parent.parent)
    print(f"  [run] Python: {python[0]} ({python[1]})", flush=True)
    argv = [python[0], "-c", PYTHON_LOAD_ONLY, str(test_file)] if args.run == "dry" else [python[0], str(test_file)]
    heal = script_heal_env(context, script_target(args))
    env.update(heal)
    argv, env = script_selfheal(context, script_target(args), argv, env)
    print(f"  [run] {args.run} run of {test_file.name} (Python) ...", flush=True)
    with heal_usage(context, heal):
        code = run_command(context, "run", argv, allowed_codes=range(0, 250), quiet=True, timeout=run_timeout(args),
                           env=env, cwd=test_file.parent.parent)
    script_heals(context)
    selfheal_summary(context)
    if capture is not None:
        playwright_capture.finish(capture)
    if code is None:
        report[RUN_ENTRY] = timeout_report(args.run, run_timeout(args), log)
        report["stages"]["run"]["result"] = RUN_TIMEOUT
        print(f"  [run] ... {RUN_TIMEOUT}: stopped after {run_timeout(args)} s (--run-timeout); see {log}")
        return
    report[RUN_ENTRY] = python_report(code, log.read_text(encoding="utf-8", errors="replace") if log.exists() else "",
                                      args.run, log, steps_file,
                                      Path(paths["suite"]).with_suffix(".parts.json") if paths.get("suite") else None)
    report["stages"]["run"]["result"] = report[RUN_ENTRY]["result"]
    print(f"  [run] ... {report[RUN_ENTRY]['result']} ({report['stages']['run']['seconds']}s)")


def python_steps(steps_file, parts_file):
    """
    The result of each step of the test (parts.json "steps") from the run's step results (the runtime's step(): a
    JSON line each), as a TypeScript run's are read (playwright_runner.step_results): the first failing run of a
    step wins; a step's value is kept on its result. [] when the run wrote none (a dry run, an older runtime).
    """

    outcomes, values = {}, {}
    try:
        lines = Path(steps_file).read_text(encoding="utf-8").splitlines() if steps_file else []
    except OSError:
        lines = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or "status" not in record:
            continue
        step, status = str(record.get("step")), record["status"]
        if step not in outcomes or status == RUN_FAIL and outcomes[step][0] != RUN_FAIL:
            outcomes[step] = (status, str(record.get("message") or ""))
        if record.get("value") is not None:
            values[step] = str(record["value"])
    if not outcomes:
        return []
    model = load(parts_file) if parts_file and Path(parts_file).exists() else {}
    parts = model.get("steps") or []
    steps = playwright_runner.step_results(outcomes, parts)
    playwright_runner.add_values(steps, parts, values)
    return steps


def python_report(code, output, mode, log_file, steps_file=None, parts_file=None):
    """The report's run entry of a Python test's run: PASS when it exited 0, else FAIL with the line main()
    printed (web_common.main: "FAIL  test_x: Error: message"), or the last line of what it printed; its steps from
    the run's step results (python_steps), the failure on the failing step's keyword."""

    passed = code == 0
    entry = {"mode": mode, "result": "PASS" if passed else "FAIL", "failed_tests": 0 if passed else 1,
             "failure": None, "steps": [], "warnings": [line.strip() for line in output.splitlines()
                                                         if line.startswith("WARN: ")], "log": str(log_file)}
    found = [m for m in PYTHON_RESULT.finditer(output) if m.group(1) == "FAIL"] if not passed else []
    if not passed:
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        entry["failure"] = {"test": found[0].group(2) if found else "", "keyword": "",
                            "message": (found[0].group(3) or "") if found else (lines[-1] if lines else "")}
    if mode != "dry":
        entry["steps"] = python_steps(steps_file, parts_file)
    if not passed and not found and not entry["steps"]:
        # No test started (a traceback before main(): an import error, a missing package, a syntax error): the
        # run is in error, not the application failing (BUG-114), as a Robot or Playwright run says.
        entry.update(result="ERROR", failed_tests=0)
    failing = next((s for s in entry["steps"] if s["status"] == RUN_FAIL and not s.get("in")),
                   next((s for s in entry["steps"] if s["status"] == RUN_FAIL), None))
    if entry["failure"] is not None and failing:
        entry["failure"].update(keyword=failing.get("keyword") or "", message=failing.get("message")
                                or entry["failure"]["message"])
    return entry


# The run's step results a Python test writes (the runtime's step(), support.py): where, and the variable naming it.
PYTHON_STEPS_FILE = "steps.jsonl"
PROJECT_PYTHON_ENV = "QE_PROJECT_PYTHON"        # the project's setting run.python (the platform sets it for a job)
VENV_FOLDERS = (".venv", "venv")


def project_python(project_folder):
    """
    (interpreter, where it came from) for a Python test run (BUG-114): the project's setting (QE_PROJECT_PYTHON)
    when it names a Python interpreter inside the framework folder (python_choice), else a venv inside the framework project's folder (.venv or venv), else VALIQE's own.
    """
    chosen = (os.environ.get(PROJECT_PYTHON_ENV) or "").strip()
    if chosen:
        folders = [project_folder] + ([os.environ["QE_FRAMEWORK_DIR"]] if os.environ.get("QE_FRAMEWORK_DIR") else [])
        why = python_choice.refusal(chosen, folders)
        if why:
            print(f"  [run] WARN run.python {chosen!r} {why}: looking for a venv in the framework folder")
        elif Path(chosen).is_file():
            return str(Path(chosen).resolve()), "the project's setting run.python"
        else:
            print(f"  [run] WARN run.python {chosen!r} is not a file: looking for a venv in the framework folder")
    for name in VENV_FOLDERS:
        exe = Path(project_folder) / name / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if exe.is_file():
            return str(exe), f"the framework folder's {name}"
    return sys.executable, "VALIQE's own Python"
STEP_RESULTS_ENV = "QE_STEP_RESULTS"


# The run stage of each kind of script framework (its map's "runner").
def stage_run(context):

    args = context["args"]
    report = context["report"]

    if args.run == "none":
        report["stages"]["run"] = {"seconds": 0, "status": "SKIPPED"}
        print("  [run] ... skipped (--run none)")
        return

    # The run of the framework the test is built in: the one its map names ("runner"), never chosen by its name.
    target = build_target(args)
    runner = script_language.load(target).get("runner")
    if runner not in RUNNERS:
        report["stages"]["run"] = {"seconds": 0, "status": "FAILED",
                                   "errors": [f"{target}: no run for its runner {runner!r}"]}
        raise StageError(f"{target} tests would not run: its map names no runner this build has")
    return RUNNERS[runner](context)


def stage_run_robot(context):
    """The run stage of a test built for a framework whose map's "runner" is "robot": the published suite runs in
    Robot (python -m robot), with its capture, heal and selfheal listeners."""

    args, report = context["args"], context["report"]
    if parallel_run(args) and not args.test_case:
        report["stages"]["run"] = {"seconds": 0, "status": "DEFERRED"}
        print(f"  [run] ... deferred (parallel run of all tests, {args.parallel} processes)")
        return

    paths = context["paths"]
    framework_root = engine_robot_root(context)
    # Absolute: a test of the framework's application runs in the framework's folder.
    command = [sys.executable, "-m", "robot", "--outputdir", Path(paths["results"]).resolve()]

    command += browser_variables(args)
    if framework_root:
        # The test published into the framework's application runs there: its own libraries, its data (Get Data).
        command += ["--pythonpath", framework_root, "--pythonpath", framework_root / "Libraries"]

    if getattr(args, "discover", 0):
        # A discovery run: the page where a step fails is captured (run_capture.py).
        capture = context["out"] / CAPTURE_DIR / "run"
        shutil.rmtree(capture, ignore_errors=True)
        capture.mkdir(parents=True, exist_ok=True)
        save(capture / "popup_words.json", capture_config(context))
        command += ["--listener", f"{CODE_DIR / 'run_capture.py'};{capture}"]
        if build_settings(args).run_heal and args.run == "live":
            # A step whose element does not show is healed while the test runs (run_heal.py).
            shutil.rmtree(context["out"] / CAPTURE_DIR / run_heal.HEAL_DIR, ignore_errors=True)
            command += ["--listener", f"{CODE_DIR / 'run_heal.py'};{context['out']}"]
    else:
        command += selfheal_listener(context, command[0])

    reset_log(context, "run")

    # The published test and its pages checked before a browser is
    # opened (robot_check.py): a keyword a page lacks, a variable defined
    # nowhere - Robot would fail on them at once.
    import framework_writes
    problems = framework_writes.run_problems([paths["final_suite"]]) or check_suite(paths["final_suite"])
    if problems:
        report["stages"]["run"] = {"seconds": 0, "status": "FAILED", "errors": problems}
        for problem in problems:
            print(f"  [run] ERROR {problem}")
        raise StageError(f"{paths['final_suite'].name} would not run: {len(problems)} error(s) in it or its pages")

    # Robot's exit code is the number of failed tests: a failing test
    # is a result, not a pipeline error.
    # The published test (output/tests/<test>.robot) is what runs: the
    # final files are the ones verified.
    print(f"  [run] {args.run} run of {paths['final_suite'].name} ...", flush=True)
    output_xml = paths["results"] / "output.xml"
    output_xml.unlink(missing_ok=True)   # an earlier run's result is never read as this one's
    with usage_logged(context["logs"], context["build"], "heal"):        # a heal's model calls are the build's
        code = run_command(
            context, "run", command + [Path(paths["final_suite"]).resolve()], allowed_codes=range(0, 250), quiet=True,
            timeout=run_timeout(args), cwd=framework_root,
        )
    heals = context["out"] / CAPTURE_DIR / run_heal.HEAL_DIR / run_heal.HEALS_FILE
    if heals.exists():
        report["heals"] = load(heals)
    selfheal_summary(context)

    if code is None:
        report[RUN_ENTRY] = timeout_report(args.run, run_timeout(args), context["logs"] / "run.log")
        report["stages"]["run"]["result"] = RUN_TIMEOUT
        print(f"  [run] ... {RUN_TIMEOUT}: stopped after {run_timeout(args)} s (--run-timeout); "
              f"see {context['logs'] / 'run.log'}")
        return

    suite = None

    if output_xml.exists():
        from robot.api import ExecutionResult
        suite = ExecutionResult(str(output_xml)).suite

    report[RUN_ENTRY] = robot_report(
        suite, paths["suite"].with_suffix(".parts.json"), args.run, paths["results"] / "log.html",
        run_warnings(output_xml),
    )

    # The stage shows the test's result, not only that Robot ran.
    entry = report["stages"]["run"]
    entry["result"] = report[RUN_ENTRY]["result"]
    # The failing call's own step, not a step that ran inside its task keyword.
    failing = [s for s in report[RUN_ENTRY]["steps"] if s["status"] == RUN_FAIL]
    failed = next((s for s in failing if not s.get("in")), failing[0] if failing else None)
    labels = {s["step"]: s.get("label", str(s["step"])) for s in load(paths["step_plan"]).get("steps", [])} \
        if paths["step_plan"].exists() else {}
    at = (f" at step {labels.get(failed['step'], failed['step'])} ({failed.get('keyword') or failed.get('call')})"
          if failed else "")
    print(f"  [run] ... {report[RUN_ENTRY]['result']}{at} ({entry['seconds']}s)")


# The run of each runner a framework map names ("runner").
RUNNERS = {"playwright-test": stage_run_playwright, "python": stage_run_python, "robot": stage_run_robot}


def browser_variables(args):
    """Robot variables of the run: none for a dry run, else HEADLESS from --headed / --headless / QE_BROWSER."""

    if args.run == "dry":
        return ["--dryrun"]

    choice = args.browser or os.environ.get(BROWSER_ENV, "headless").strip().lower()

    if choice not in ("headed", "headless"):
        raise SystemExit(f"{BROWSER_ENV}={choice!r}: use 'headed' or 'headless'")

    return ["--variable", f"HEADLESS:{choice == 'headless'}"]


# ============================================================
# The standalone selfheal in a run started from the Run button
# ============================================================

SELFHEAL_ENV = "QE_SELFHEAL"                     # the selfheal folder (the platform sets it for a Run job only)
SELFHEAL_OUTPUT_ENV = "QE_SELFHEAL_OUTPUT"       # the job's folder: each test's records in <it>/<test>/selfheal
SELFHEAL_STATE_ENV = "SELFHEAL_STATE_DIR"        # a full path set by the platform: selfheal keeps its memory there
SELFHEAL_STATE_DIR = ".selfheal"                 # <output dir>/.selfheal: the steps learned from passing runs


def selfheal_listener(context, python=None):
    """
    The listener options of the standalone selfheal (QE_SELFHEAL: its folder) for a live run that has no
    discovery rounds (they heal with run_heal.py): a step whose locator no longer matches is healed while the
    test runs and proposed as a change (selfheal's report, in the job's folder). A run a build queues is
    never given QE_SELFHEAL: what a build runs is fixed by building again. selfheal.json: SELFHEAL_CONFIG.
    """

    folder, output = selfheal_on(context)
    if not folder:
        return []
    spec = selfheal_loading.spec_of("robot")             # the one declaration (framework_maps/robot.json)
    if not spec.get("listener"):
        print(f"  [run] WARN {selfheal_loading.NO_ADAPTER}: the test runs without it")
        context["report"]["selfheal"] = {"off": selfheal_loading.NO_ADAPTER}
        return []
    if python:
        warning = selfheal_unusable(python, folder)
        if warning:
            print(warning)
            context["report"]["selfheal"] = {"off": warning.replace("  [run] ", "", 1)}
            return []
    # DEC-35: when the platform names the folder (SELFHEAL_STATE_DIR, a full path) selfheal uses it itself and this
    # test's output folder keeps no memory; used on its own, <output dir>/.selfheal as before
    named = os.environ.get(SELFHEAL_STATE_ENV)
    state = Path(named) if named else Path(context["args"].output_dir).resolve() / SELFHEAL_STATE_DIR
    context["report"]["selfheal"] = {"output": str(output), "state_dir": str(state)}
    print(f"  [run] selfheal: on (its report: {output / 'selfheal' / 'report.html'})")
    return selfheal_loading.listener_options(spec, folder, output, None if named else state)


def selfheal_on(context, needs=()):
    """(selfheal's folder, this test's output folder) when a live run started from the Run button has the
    standalone selfheal (QE_SELFHEAL, QE_SELFHEAL_OUTPUT) and selfheal's files needs (paths in its folder) are
    there; else (None, None)."""

    folder, jobs = os.environ.get(SELFHEAL_ENV), os.environ.get(SELFHEAL_OUTPUT_ENV)
    if not folder or not jobs or context["args"].run != "live":
        return None, None
    missing = [n for n in ("selfheal/__init__.py", *needs) if not (Path(folder) / n).is_file()]
    if missing:
        print(f"  [run] WARN selfheal is not in {folder} ({missing[0]}): the test runs without it")
        return None, None
    return folder, Path(jobs) / context["out"].name


PYTHON_SELFHEAL = selfheal_loading.PYTHON_SELFHEAL     # (the one wrapper: selfheal_loading)


SELFHEAL_PROBES = selfheal_loading.PROBES        # (interpreter, selfheal folder, module) -> can it import; clear() to probe again


def selfheal_importable(python, folder, module="selfheal"):
    """True when this interpreter can import selfheal's module (selfheal_loading.importable, shared with the
    Scenario Builder's runs)."""

    return selfheal_loading.importable(python, folder, module)


def selfheal_unusable(python, folder, module="selfheal"):
    """The run-log warning when the Python that runs the test cannot import selfheal's module, else None."""

    if selfheal_importable(python, folder, module):
        return None
    return f"  [run] WARN {selfheal_loading.cannot_import(python, module)}"


def script_selfheal(context, target, argv, env):
    """
    (argv, env) of a script framework's live run with the standalone selfheal, loaded the way its framework
    map's runtime "selfheal" says (ARC-38): "require" - a file Node requires in every worker (NODE_OPTIONS),
    "reporter" - added to the run's --reporter list, "module" - a Python module whose install() / close() wrap
    the test script. Its records and report go where a Robot run's do (selfheal_listener). Unchanged when the
    run has no selfheal, is a discovery run (it heals with run_heal.py) or the map names no selfheal.
    """

    args = context["args"]
    if getattr(args, "discover", 0) or args.run != "live" or not os.environ.get(SELFHEAL_ENV):
        return argv, env
    spec = (script_language.load(target).get("runtime") or {}).get("selfheal") or {}
    if not spec:
        print(f"  [run] WARN the {target} map names no selfheal adapter (runtime.selfheal): the test runs without it")
        context["report"]["selfheal"] = {"off": selfheal_loading.NO_ADAPTER}
        return argv, env
    folder, output = selfheal_on(context)
    if not folder:
        return argv, env
    probe = lambda py, f, m: None if selfheal_importable(py, f, m) else selfheal_loading.cannot_import(py, m)   # noqa: E731
    argv, env, off = selfheal_loading.script_options(spec, folder, argv, env, output, sys.executable, probe)
    if off:
        print(f"  [run] WARN {off}: the test runs without it")
        context["report"]["selfheal"] = {"off": off}
        return argv, env
    context["report"]["selfheal"] = {"output": str(output)}
    print(f"  [run] selfheal: on (its report: {output / 'selfheal' / 'report.html'})")
    return argv, env


def selfheal_summary(context):
    """The counts of selfheal's report (healed, by kind) into the test's report, when it ran."""

    entry = context["report"].get("selfheal")
    if not entry or "output" not in entry:
        return
    try:
        found = load(Path(entry["output"]) / "selfheal" / "report.json")
    except (OSError, ValueError):
        return
    entry["summary"] = dict(found.get("summary") or {})
    entry["proposals"] = len(found.get("proposals") or [])
    # ARC-54 (3): a step that passes with a fix a person accepted is a plain pass (selfheal_settle, the one rule, also
    # the portal's); the accepted fixes are the learning store's records (QE_LEARNING_DIR, else the workspace's).
    try:
        import learning_store
        import selfheal_settle
        output = Path(entry["output"])
        try:
            decisions = load(output / "selfheal" / "decisions.json")
        except (OSError, ValueError):
            decisions = {}
        # The build's application (its --framework APP) of the job's project: only that scope's accepted fixes.
        settled = selfheal_settle.settle(learning_store, output, found, decisions, run=output.name,
                                         app=learning_app(context))
    except Exception:      # noqa: BLE001 - learning never fails a run report
        settled = {}
    if settled:
        entry["summary"]["healed"] = selfheal_settle.healed_after(entry["summary"], settled)
        entry["proposals"] -= len(settled)
        entry["settled"] = len(settled)
    if entry["summary"].get("records"):
        print(f"  [run] selfheal: {entry['summary'].get('healed', 0)} step(s) healed, "
              f"{entry['proposals']} proposal(s) to review")


def run_timeout(args, tests=1):
    """Seconds a run may take: --run-timeout per test (0: no limit); a parallel run gets one per round of tests."""

    if not args.run_timeout:
        return None

    rounds = -(-tests // max(1, args.parallel))
    return args.run_timeout * rounds
