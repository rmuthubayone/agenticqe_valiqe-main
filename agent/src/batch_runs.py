"""
A batch of tests: the scan source, the tests built one after another or several at once, the parallel run, the
batch summary, the crawl before it.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from crawl_scans import is_crawl_output
import workspace
from build_common import agent, child_env, load, run_logged, run_process, save
from build_scans import find_library_scans, find_scans
from run_results import add_run_results, robot_report, timeout_report, run_entry, RUN_ENTRY
from build_report import test_status
from run_stage import browser_variables, build_files, engine_robot_root, run_timeout
from discovery_rounds import run_with_discovery
import second_pass

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CAPTURE_DIR",
    "LOCATED_STATUSES",
    "RUN_TIMEOUT",
    "find_test_cases",
    "is_test_case",
    "test_name",
)


def scan_source_for(args):
    """
    function(test_case_file) -> (candidate scans, library folder or
    None): --scans, else the test's own folder, else the --scans-dir
    library (its page sub-folders included). A --scans-dir that is a
    crawler output gives no candidates: run_test chooses the test's
    scans from the crawl's states (crawl_scans.py).
    """

    def source(test_case_file):
        if args.scans:
            return [Path(scan) for scan in args.scans], None

        own = find_scans(Path(test_case_file).parent)

        if own or not args.scans_dir:
            return own, None

        if is_crawl_output(args.scans_dir):
            return [], Path(args.scans_dir)

        return find_library_scans(args.scans_dir), Path(args.scans_dir)

    return source


def run_batch(args, source):

    tests_dir = Path(args.tests_dir)
    out_root = Path(args.out) if args.out else workspace.generated_dir(__file__)
    # Tests left out of this batch by name (a quarantine, another application's): the others run as one batch.
    excluded = set(getattr(args, "exclude", None) or [])
    tests, errors = find_test_cases(tests_dir, skip=excluded)

    for error in errors:
        print(f"ERROR: {error}")

    if errors:
        return 1

    if not tests and not excluded:
        print(f"ERROR: no JSON test case (a file with \"steps\") in {tests_dir} or its sub-folders")
        return 1

    if excluded:
        every_name = {test_name(path) for path in list(tests_dir.glob("*.json")) + list(tests_dir.glob("*/*.json"))
                      if is_test_case(path)}
        unknown = sorted(excluded - every_name)
        if unknown:
            print(f"WARN: --exclude names no test in {tests_dir}: {', '.join(unknown)}")
        print(f"batch: {len(excluded) - len(unknown)} test(s) left out (--exclude)")
        if not tests:
            print("ERROR: every test of the batch is excluded")
            return 1

    started = time.time()
    reports = {}

    def one(index, test):
        name, test_case_file = test
        print("-" * 60)
        print(f"[{index}/{len(tests)}] {name}")
        try:
            return run_with_discovery(test_case_file, out_root / name, source, args)
        except Exception as error:      # outside run_test's own guard (a discovery round): the batch goes on
            return crashed_report(test_case_file, out_root / name, error)

    if getattr(args, "overlap", 1) > 1:
        # Up to --overlap tests at once (see STAGE_LOCKS); their lines
        # carry the test's name.
        output = ThreadPrefixedOutput(sys.stdout)
        sys.stdout = output

        def prefixed(index, test):
            output.local.prefix = f"[{test[0]}] "
            try:
                return one(index, test)
            finally:
                output.end_thread()

        try:
            with ThreadPoolExecutor(max_workers=args.overlap) as pool:
                futures = {test[0]: pool.submit(prefixed, index, test)
                           for index, test in enumerate(tests, start=1)}
                for name, future in futures.items():
                    reports[name] = future.result()
        finally:
            sys.stdout = output.stream
    else:
        for index, test in enumerate(tests, start=1):
            reports[test[0]] = one(index, test)

    if parallel_run(args):
        run_in_parallel(reports, args, out_root)

    results = [summary_entry(name, report, out_root) for name, report in reports.items()]

    summary = {
        "tests_dir": str(tests_dir),
        "out": str(out_root),
        "run": args.run,
        "parallel": args.parallel,
        "seconds": round(time.time() - started, 1),
        "tests": results,
    }

    out_root.mkdir(parents=True, exist_ok=True)
    save(out_root / "run_summary.json", summary)

    print("=" * 60)
    print("Summary:")

    for result in results:
        extra = ""

        if result["steps_not_located"]:
            extra += f"  not located: steps {result['steps_not_located']}"

        if result["plan_blocked_by"]:
            extra += f"  plan blocked by: steps {result['plan_blocked_by']}"

        if result["failure"]:
            label = result["failure"].get("label")
            extra += f"  failed at: {'step ' + label + ' ' if label else ''}{result['failure']['keyword']}"

        if result["error"]:
            extra += f"  {result['error']}"

        print(f"  {result['status']:6} {result['test']}{extra}")

    print(f"Time: {summary['seconds']}s   Summary: {out_root / 'run_summary.json'}")

    statuses = {result["status"] for result in results}

    return 1 if "ERROR" in statuses else 2 if statuses & {"FAIL", RUN_TIMEOUT} else 0


def crashed_report(test_case_file, out, error):
    """
    A test whose job raised outside run_test's guard (a discovery round,
    a heal): its last saved report, else a new one, with the error, so the
    batch reports it as ERROR and goes on with the next test (BUG-52).
    """

    import traceback
    out = Path(out)
    try:
        report = load(out / "run_report.json")
    except (OSError, ValueError):
        report = {}
    if not isinstance(report, dict):
        report = {}
    report.setdefault("test_case", str(test_case_file))
    report.setdefault("stages", {})
    report["error"] = f"unexpected error: {type(error).__name__}: {error}"
    report["traceback"] = traceback.format_exc().splitlines()[-12:]
    print(f"  ERROR {report['error']}")
    try:
        out.mkdir(parents=True, exist_ok=True)
        save(out / "run_report.json", report)
    except OSError as save_error:
        print(f"  WARN: the report could not be saved: {save_error}")
    return report


class ThreadPrefixedOutput:
    """sys.stdout for tests running at once: whole lines, each with its thread's prefix."""

    def __init__(self, stream):
        self.stream = stream
        self.local = threading.local()
        self.lock = threading.Lock()

    def write(self, text):
        buffered = getattr(self.local, "buffer", "") + text
        *lines, self.local.buffer = buffered.split("\n")
        prefix = getattr(self.local, "prefix", "")
        with self.lock:
            for line in lines:
                self.stream.write(f"{prefix}{line}\n")
        return len(text)

    def end_thread(self):
        rest = getattr(self.local, "buffer", "")
        if rest:
            self.local.buffer = ""
            self.write(rest + "\n")

    def flush(self):
        self.stream.flush()


def parallel_run(args):
    return args.parallel > 1 and args.run != "none"


def run_in_parallel(reports, args, out_root):
    """
    Runs every generated test's published suite in one pabot run
    (args.parallel processes) and writes each test's result into its
    report. Tests that did not get to the run stage are left out.
    """

    suites = {
        name: Path(report["outputs"]["final_suite"])
        for name, report in reports.items()
        if report["stages"].get("run", {}).get("status") == "DEFERRED"
    }

    if not suites:
        return

    # A new folder per run: results left by an earlier run are never
    # read as this run's (an old folder may be locked, e.g. by sync).
    # where the build framework's map puts the run's results (files.results), a folder of runs under it
    runs_dir = out_root / build_files(args)["results"]

    for old in runs_dir.glob("run-*") if runs_dir.is_dir() else []:
        shutil.rmtree(old, ignore_errors=True)

    results_dir = runs_dir / time.strftime("run-%Y%m%d-%H%M%S")
    command = [
        sys.executable, "-m", "pabot.pabot",
        "--processes", str(args.parallel),
        "--outputdir", str(results_dir),
    ]

    command += browser_variables(args)
    framework_root = engine_robot_root({"args": args})
    if framework_root:
        # as a single run (stage_run): the framework's own libraries and its data layer (Get Data) (BUG-14)
        command += ["--pythonpath", str(framework_root), "--pythonpath", str(framework_root / "Libraries")]

    print("-" * 60)
    print(f"[run] {len(suites)} suite(s) in {args.parallel} parallel processes ...", flush=True)
    started = time.time()

    timeout = run_timeout(args, len(suites))

    # Each test reads its own secret values beside its data file (NEW-320); the log hides those of every test's model
    # (the one value set of the build report, NEW-319).
    models = []
    for name in suites:
        try:
            models.append(load(Path(reports[name]["outputs"]["suite"]).with_suffix(".parts.json")))
        except (KeyError, OSError, ValueError):
            pass
    code = run_logged(out_root / "parallel_run.log", command + list(suites.values()), timeout, append=False,
                      runner=run_process, test_case=models or None)

    seconds = round(time.time() - started, 1)
    if code is None:
        print(f"[run] {RUN_TIMEOUT}: stopped after {timeout} s (--run-timeout) - {out_root / 'parallel_run.log'}")
    else:
        print(f"[run] done ({seconds}s) - {out_root / 'parallel_run.log'}")

    from robot.api import ExecutionResult

    output = results_dir / "output.xml"
    by_source = {}

    def walk(suite):
        yield suite

        for child in suite.suites:
            yield from walk(child)

    # the framework's own test file ending, from its map (files.test_name)
    suite_suffix = Path(build_files(args).get("test_name") or "{test}.robot").suffix
    if code is not None and output.exists():
        for suite in walk(ExecutionResult(str(output)).suite):
            if suite.source and Path(suite.source).suffix == suite_suffix:
                by_source[Path(suite.source).resolve()] = suite

    for name, suite_file in suites.items():
        report = reports[name]
        suite = by_source.get(suite_file.resolve())
        report["stages"]["run"] = {
            "seconds": seconds,
            "status": "OK" if suite is not None else RUN_TIMEOUT if code is None else "FAILED",
            "note": "parallel run" if suite is not None
            else f"stopped after {timeout} s (--run-timeout); see {out_root / 'parallel_run.log'}" if code is None
            else f"no result for this suite (pabot exit {code}); "
                 f"see {out_root / 'parallel_run.log'}",
        }
        report[RUN_ENTRY] = robot_report(
            suite, Path(report["outputs"]["suite"]).with_suffix(".parts.json"), f"{args.run} (parallel)",
            results_dir / "log.html",
        ) if suite is not None or code is not None else timeout_report(
            f"{args.run} (parallel)", timeout, out_root / "parallel_run.log")
        report["stages"]["run"]["result"] = report[RUN_ENTRY]["result"]
        add_run_results(report)
        second_pass.record_pass(report, Path(report["out"]) / CAPTURE_DIR)     # NEW-247: a later run's pass
        save(Path(report["out"]) / "run_report.json", report)


def summary_entry(name, report, out_root):
    """
    One test's line in run_summary.json.
    """

    return {
        "test": name,
        "status": test_status(report),
        "steps_not_located": [
            step["label"] for step in report.get("steps", [])
            if step["status"] not in LOCATED_STATUSES and not step["derived_from"]
        ],
        "diagnoses": {
            step["label"]: step["diagnosis"]
            for step in report.get("steps", []) if step.get("diagnosis")
        },
        "plan_blocked_by": [
            failed["step"]
            for failed in report["stages"].get("plan", {}).get("failed_steps", [])
            if failed["blocking"]
        ],
        "failure": run_entry(report).get("failure"),
        "run_steps": run_entry(report).get("step_counts"),
        "error": report.get("error"),
        "seconds": report.get("seconds"),
        "report": str(out_root / name / "run_report.json"),
    }


def run_crawl(args):
    """
    Phase 3: crawls with crawler.py (--crawl-config) and returns its
    output folder: each test's scans are then chosen from the crawl's
    states (crawl_scans.py). The crawl also exports a scan library. A
    crawl with failed pages still gives the pages that were crawled; no
    scans at all stop the run.
    """

    out = Path(args.crawl_out) if args.crawl_out else workspace.output_dir(__file__) / "crawl" / Path(args.crawl_config).stem
    library = out / "library"
    command = agent("crawler.py") + ["--config", args.crawl_config, "--out", out, "--library", library]
    if args.crawl_site:
        command.append("--site")

    print(f"Crawl : {args.crawl_config} -> {out}")
    started = time.time()
    result = subprocess.run([str(part) for part in command], env=child_env())
    print(f"Crawl : exit {result.returncode} in {round(time.time() - started)} s")

    if not find_library_scans(library):
        raise SystemExit(f"the crawl produced no scans in {library}")
    if result.returncode != 0:
        print("WARNING some pages failed to crawl; using the scans of the pages that were crawled")

    return out
