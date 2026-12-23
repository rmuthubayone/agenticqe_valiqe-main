"""Scenario command line (the QE portal's runs, run.ps1 and the workbook of a project call it; PYTHONPATH =
agent/intelligence of the QE portal, E2E_PROJECT = the project folder, else the working folder):

    python -m e2e run <scenario> [<scenario>...] [--row N] [--from STEP] [--dryrun] [--browser headed|headless]
                      [--requested-by NAME] [--parallel N] [--beside] [-- <robot options for every step>]
                                                    --parallel N: the scenarios marked "independent" side by side
                                                    values for this run only: E2E_VALUES='{"Column": "value"}'
    python -m e2e plan <scenario> [--row N] [--json]
                                                    the data flow, nothing run (--json: as data, for a program;
                                                    E2E_VALUES as for a run)
    python -m e2e duplicates --json                 the duplicate check of a scenario not saved yet: its JSON on standard
                                                    input; the answer on standard output as a JSON list of
                                                    {"Scenario", "Match", "Kind", "Detail"} (Kind: identical, same steps,
                                                    contained, contains, similar); [] when there is none
    python -m e2e check                             every scenario planned; exit code = scenarios with errors
    python -m e2e template <scenario> [--format json|excel]
                                                    Test Data/<scenario>.<ext>: the columns it needs from outside
                                                    (an existing sheet keeps its values; missing columns are added)
    python -m e2e excel <action> --out <file.xlsx> ...
                                                    the Excel front end's buttons (e2e/workbook.py)
    python -m e2e serve [--port 8780] [--no-browser] [--data DIR]
                                                    VALIQE's Scenario Builder edition for this folder (its page
                                                    e2e/page, VALIQE's sign-in, audit, notifications and run queue;
                                                    data: the folder's .access unless DIR)
    python -m e2e report <run folder>               a finished run's execution report made again from what the run
                                                    kept (its output.xml, each step's own result): nothing runs, only
                                                    the report's pages (<run>/report) are written
    python -m e2e list [<framework>] [--tests | --keywords] [--filter text]
                                                    what the frameworks have, to write scenarios with

<scenario>: a file, or a name in Scenarios (without .json).
"""
import argparse
import json
import os
import sys

from e2e.api_steps import EDITION_ENV
from e2e.config import ConfigError, project_folder, load_frameworks, load_scenario, settings
from e2e.runner import (Runner, plan_json, plan_scenario, print_plan, read_earlier_runs, run_group, template,
                        values_from_env)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    robot_options = []
    if "--" in argv:
        robot_options = argv[argv.index("--") + 1:]
        argv = argv[:argv.index("--")]
    parser = argparse.ArgumentParser(prog="e2e", description="End-to-end scenarios across automation frameworks (Robot Framework, Playwright).")
    parser.add_argument("--frameworks", help="frameworks.json to use (default: the project's)")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run scenarios")
    run.add_argument("scenarios", nargs="+")
    run.add_argument("--row", type=int, action="append", help="a scenario data row (1 = first); repeatable")
    run.add_argument("--dryrun", action="store_true", help="robot --dryrun for every step")
    run.add_argument("--results", action="append",
                     help="results folder (default Results/<scenario>-<time>); one per scenario, in their order")
    run.add_argument("--parallel", type=int, default=1,
                     help="run the scenarios marked independent side by side, this many at a time (at most 4)")
    run.add_argument("--beside", action="store_true",
                     help="other runs started with --beside may run at the same time in this Results folder (each "
                          "holds its own data rows); a run without it waits for them")
    run.add_argument("--from", dest="start", help="the step to start from (its number or id): the steps before it "
                                                  "are not run; what they give comes from the last run that passed them")
    run.add_argument("--browser", choices=("headed", "headless"),
                     help="the browser of every Playwright step (headed also gives Robot steps -v HEADLESS:False); "
                          "default: each test's own setting")
    run.add_argument("--until", help="the step to execute until (its number or id): the run ends after it; the "
                                     "steps after it are not run")
    run.add_argument("--requested-by", help="who asked for the run (recorded in run.json)")
    run.add_argument("--environment", help="the environment to run in: every step that names none of its own")
    run.add_argument("--earlier-runs", help="a file listing the runs of the Results folder whose values the steps "
                                            "not run may reuse (default: every run)")
    plan = commands.add_parser("plan", help="show a scenario's steps and data flow, nothing run")
    plan.add_argument("scenario")
    plan.add_argument("--row", type=int, default=1)
    plan.add_argument("--environment", help="the environment to plan for: every step that names none of its own")
    plan.add_argument("--json", action="store_true", help="the plan as JSON (for a program); exit 1 on errors")
    dup = commands.add_parser("duplicates", help="the saved scenarios a scenario (JSON on standard input) repeats")
    dup.add_argument("--json", action="store_true", required=True, help="the answer as JSON (for a program)")
    commands.add_parser("check", help="plan every scenario in Scenarios")
    tmpl = commands.add_parser("template", help="write the scenario's data sheet in Test Data")
    tmpl.add_argument("scenario")
    tmpl.add_argument("--format", choices=["json", "excel"])
    excel = commands.add_parser("excel", help="the Excel front end's commands")
    excel.add_argument("action", choices=["library", "scenarios", "load", "save", "check", "duplicates", "testdata",
                                          "results", "state", "alias"])
    excel.add_argument("names", nargs="*", help="scenario names (load, check, testdata)")
    excel.add_argument("--out", required=True, help="the .xlsx the answer is written to")
    excel.add_argument("--workbook", help="a saved copy of the workbook (save, check, duplicates)")
    excel.add_argument("--overwrite", action="store_true", help="save: replace an existing scenario")
    excel.add_argument("--format", choices=["json", "excel"], help="testdata: format of a new data sheet")
    excel.add_argument("--run", help="results: a run's results folder")
    excel.add_argument("--name", help="alias: the column a step reads")
    excel.add_argument("--alias", help="alias: the name an earlier step produces it under")
    serve = commands.add_parser("serve", help="the scenario builder page on its own, on this machine")
    serve.add_argument("--port", type=int, default=8780)
    serve.add_argument("--no-browser", action="store_true")
    serve.add_argument("--cert", help="HTTPS certificate (PEM); with --key")
    serve.add_argument("--key", help="HTTPS private key (PEM); with --cert")
    serve.add_argument("--data", help="the data folder (users, audit, jobs); default: the folder's .access")
    again = commands.add_parser("report", help="a finished run's execution report made again from what it kept")
    again.add_argument("run", help="the run's folder (in Results, or a path)")
    listing = commands.add_parser("list", help="list the frameworks' tests and keywords")
    listing.add_argument("framework", nargs="?")
    listing.add_argument("--tests", action="store_true")
    listing.add_argument("--keywords", action="store_true")
    listing.add_argument("--filter", default="")
    args = parser.parse_args(argv)

    if args.command == "serve":     # a new folder too: no frameworks.json yet is the page's first-run screen (BUG-46)
        from e2e.server import serve
        if args.frameworks:
            parser.error("--frameworks is not for serve: the builder reads the folder's frameworks.json")
        serve(args.port, not args.no_browser, args.cert, args.key, args.data)
        return 0
    try:
        frameworks = load_frameworks(args.frameworks)
        config = settings()
        if args.command == "run":
            if args.results and len(args.results) != len(args.scenarios):
                parser.error("--results: one folder per scenario, in their order")
            values = values_from_env()
            from e2e import manual_steps
            manual = manual_steps.from_env()
            scenarios = [load_scenario(name, frameworks) for name in args.scenarios]
            earlier = read_earlier_runs(args.earlier_runs) if args.earlier_runs else None

            def make_runner(scenario, out, lock):
                return Runner(scenario, frameworks, config, robot_options, args.row, args.dryrun, out=out,
                              start=args.start, until=args.until, browser=args.browser, values=values,
                              requested_by=args.requested_by, environment=args.environment, lock=lock,
                              edition=os.environ.get(EDITION_ENV), earlier=earlier,
                              manual=manual.get(scenario.name) if manual else None)
            done = run_group(scenarios, make_runner, args.results, args.parallel, beside=args.beside)
            return min(sum(failed for _, failed, _ in done), 250)
        if args.command == "plan":
            scenario = load_scenario(args.scenario, frameworks)
            planned = plan_scenario(scenario, frameworks, config, args.row, values=values_from_env(),
                                    environment=args.environment)
            if args.json:
                data = plan_json(scenario, *planned)
                print(json.dumps(data, ensure_ascii=False, default=str))
                return 1 if any(s["errors"] for s in data["steps"]) else 0
            return 1 if print_plan(scenario, *planned) else 0
        if args.command == "duplicates":
            from e2e import workbook as wb
            content = json.loads(sys.stdin.read())
            if not isinstance(content, dict):
                raise ValueError("the scenario on standard input is not a JSON object")
            print(json.dumps(wb.duplicates(frameworks, content), ensure_ascii=False, default=str))
            return 0
        if args.command == "check":
            bad = 0
            for file in sorted((project_folder() / "Scenarios").glob("*.json")):
                try:
                    scenario = load_scenario(file, frameworks)
                    _, _, plans = plan_scenario(scenario, frameworks, config)
                    errors = [f"{p.step.id}: {e}" for p in plans for e in p.errors]
                    warnings = [f"{p.step.id}: {w}" for p in plans for w in p.warnings]
                except (ConfigError, ValueError) as error:
                    errors, warnings = [str(error)], []
                bad += bool(errors)
                print(f"{'ERROR' if errors else 'OK':<6} {file.stem}")
                for line in errors:
                    print(f"         ERROR    {line}")
                for line in warnings:
                    print(f"         WARNING  {line}")
            return bad
        if args.command == "template":
            scenario = load_scenario(args.scenario, frameworks)
            target, added, needed = template(scenario, frameworks, config, args.format)
            print(f"{target}: needs {', '.join(needed) or 'nothing (every value comes from the steps)'}"
                  + (f"; added {', '.join(added)}" if added else ""))
            return 0
        if args.command == "excel":
            return excel_command(frameworks, config, args)
        if args.command == "list":
            return list_frameworks(frameworks, args)
        if args.command == "report":
            from pathlib import Path
            from e2e.runner import report_again
            run_dir = Path(args.run) if Path(args.run).is_dir() else project_folder() / "Results" / args.run
            for page in report_again(run_dir, frameworks):
                print(f"Execution report: {page}")
            return 0
    except (ConfigError, FileExistsError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 252
    return 0


def excel_command(frameworks, config, args):
    """One of the workbook buttons' commands; the answer (and its messages) goes to --out. Exit code: 0 done,
    1 done with problems, 3 not saved because the scenario exists, 252 failed (the message is in --out)."""
    from e2e import workbook as wb
    rc = 0
    try:
        if args.action == "library":
            sheets = wb.library(frameworks)
        elif args.action == "scenarios":
            sheets = wb.scenario_list(frameworks)
        elif args.action == "load":
            sheets = wb.load(args.names[0], frameworks)
        elif args.action == "save":
            sheets, rc = wb.save(args.workbook, frameworks, config, args.overwrite)
        elif args.action == "check":
            sheets, rc = wb.check(frameworks, config, args.workbook, args.names[0] if args.names else None)
        elif args.action == "duplicates":
            sheets = wb.duplicates_sheet(frameworks, args.workbook)
        elif args.action == "state":
            sheets = wb.state(args.workbook, frameworks, config)
        elif args.action == "alias":
            from e2e.config import save_alias
            save_alias(args.name, args.alias)
            sheets = {"Messages": (("Level", "Where", "Message"),
                                   [("OK", "aliases.json", f"'{args.name}' is also found as '{args.alias}'")])}
        elif args.action == "testdata":
            sheets, rc = wb.test_data(args.names, frameworks, config, args.format)
        else:
            sheets = wb.run_results(args.run)
    except (ConfigError, ValueError, OSError, IndexError, KeyError) as error:
        sheets, rc = {"Messages": (("Level", "Where", "Message"), [("ERROR", args.action, str(error))])}, 252
    wb.write_book(args.out, sheets)
    return rc


def list_frameworks(frameworks, args):
    if args.framework and args.framework not in frameworks:
        print(f"ERROR: no framework '{args.framework}' ({', '.join(frameworks)})", file=sys.stderr)
        return 252
    wanted = args.filter.lower()
    both = not args.tests and not args.keywords
    for name, fw in frameworks.items():
        if args.framework and name != args.framework:
            continue
        print(f"{name}: {fw.root}" + ("" if fw.root.is_dir() else "  (NOT FOUND)"))
        if not fw.root.is_dir():
            continue
        items, _ = fw.adapter.catalog_items(name, fw)          # its family's adapter (e2e/families.py)
        if both or args.tests:
            suites = {}
            for item in (i for i in items if i["type"] == "Test"):
                test = item["name"].rpartition(" :: ")[2]
                if wanted in test.lower() or wanted in item["file"].lower():
                    suites.setdefault(item["file"], []).append(test)
            for rel, shown in suites.items():
                print(f"  test    {rel}: {', '.join(shown)}")
        if both or args.keywords:
            for item in (i for i in items if i["type"] == "Keyword"):
                if wanted in item["name"].lower():
                    print(f"  keyword {item['name']}    ({item['file']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
