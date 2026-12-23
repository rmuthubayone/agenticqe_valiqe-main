"""
selfheal's commands.

    python -m selfheal report <output dir> [--config ...]   report.json + report.html from the run's records
                                                            (with accept.auto on: the run's heals accepted first)
    python -m selfheal review <output dir> [--port 8770]    the report served: Accept / Reject / Undo
    python -m selfheal check [--config selfheal.json]       the settings, versions and models this computer has
    python -m selfheal archive <output dir>                 an earlier run's records moved to its history
    python -m selfheal decide <output dir> accept|reject|undo <proposal id> [--config selfheal.json]
                                                            one decision on a proposal, its result printed as JSON
                                                            (for a platform with its own review page, or a terminal)
    python -m selfheal decide <output dir> describe <proposal id> --text "..."
                                                            a missing step in a person's words, done by the next run
    python -m selfheal proposals <output dir> [--json]      each proposal: what it changes, where, the code a flow
                                                            change writes, its decision (terminal.py)
    python -m selfheal accept <output dir> [--all] [--dry-run]
                                                            the changes the accept settings allow accepted (--all:
                                                            every one that can be written), no git (terminal.py)
    python -m selfheal summary <output dir> [--out summary.md] [--step-summary] [--junit selfheal-junit.xml]
                                                            the run as Markdown for a CI (GitHub step summary,
                                                            Azure build summary) and as JUnit properties (ci.py)
    python -m selfheal pull-request <output dir> [--accept auto|all] [--branch ...] [--base main] [--no-push]
                                                            the heals accepted on a new branch and a pull request
                                                            opened (gh) for the team to review (ci.py)
    python -m selfheal serve-playwright                     the engine for one Playwright (JavaScript) worker,
                                                            spoken to over stdin / stdout (adapters/playwright/remote.py)
    python -m selfheal serve-cypress                        the engine for a Cypress run, spoken to over stdin /
                                                            stdout by its plugin (adapters/cypress/remote.py)
"""

import argparse
import sys

from selfheal import __version__
from selfheal import config as settings


def check(config_path):
    config = settings.load(config_path)
    print(f"selfheal {__version__}; config: {config['_file'] or 'the defaults'}; mode: {config['mode']}")
    try:
        import robot
        print(f"Robot Framework {robot.__version__}")
    except ImportError:
        print("Robot Framework: not installed")
    try:
        import Browser
        print(f"Browser library {getattr(Browser, '__version__', 'installed')}")
    except ImportError:
        print("Browser library: not installed")
    from selfheal.models import provider
    for step in config["chain"]:
        name, enabled = step["provider"], step.get("enabled", True)
        why = None if name == "code" else provider(name, config).available()
        limits = ""
        if name in settings.TOOL_PROVIDERS:
            mcp = config["providers"][name]
            limits = (f"  ({mcp['model']}, {mcp['max_turns']} turns, {mcp['timeout_s']}s, {mcp['max_calls_per_test']}"
                      f" a test, {mcp['max_calls_per_run']} a run, {mcp['max_tokens_per_run']} tokens a run)")
        print(f"  {name:10} {'on ' if enabled else 'off'}  {why or 'ready'}{limits}")
    return 0


def decide(output_dir, decision, proposal, config_path=None, text=None):
    """One decision on a proposal of the run's report (review.Review), its result printed as JSON."""

    import json
    from pathlib import Path

    from selfheal.records import FOLDER
    from selfheal.review import Review

    if not (Path(output_dir) / FOLDER).is_dir():
        result = {"ok": False, "message": f"no selfheal output in {output_dir}"}
    else:
        review = Review(output_dir, settings.load(config_path))
        result = review.describe(proposal, text) if decision == "describe" else getattr(review, decision)(proposal)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="selfheal", description="Self-healing for existing test frameworks.")
    commands = parser.add_subparsers(dest="command", required=True)
    made = commands.add_parser("report", help="write the report of a run")
    made.add_argument("output_dir")
    made.add_argument("--config")
    served =commands.add_parser("review", help="serve the report with Accept / Reject / Undo")
    served.add_argument("output_dir")
    served.add_argument("--port", type=int, default=8770)
    served.add_argument("--no-browser", action="store_true")
    served.add_argument("--config")
    checked = commands.add_parser("check", help="settings, versions and models")
    checked.add_argument("--config")
    archived = commands.add_parser("archive", help="move an earlier run's records to the output folder's history")
    archived.add_argument("output_dir")
    commands.add_parser("serve-playwright", help="the engine for a Playwright worker (stdin / stdout)")
    commands.add_parser("serve-cypress", help="the engine for a Cypress run (stdin / stdout)")
    decided = commands.add_parser("decide", help="accept, reject or undo one proposal; the result as JSON")
    decided.add_argument("output_dir")
    decided.add_argument("decision", choices=["accept", "reject", "undo", "describe"])
    decided.add_argument("proposal")
    decided.add_argument("--text", help="describe: the missing step in words (empty clears it)")
    decided.add_argument("--config")
    listed = commands.add_parser("proposals", help="each proposal of a run: what it changes, where, its decision")
    listed.add_argument("output_dir")
    listed.add_argument("--json", action="store_true", help="as JSON (for a platform or a script)")
    listed.add_argument("--config")
    accepted = commands.add_parser("accept", help="the changes the accept settings allow accepted, no git")
    accepted.add_argument("output_dir")
    accepted.add_argument("--all", action="store_true", help="every change that can be written")
    accepted.add_argument("--dry-run", action="store_true", help="say what would be accepted; change nothing")
    accepted.add_argument("--config")
    summed = commands.add_parser("summary", help="the run as Markdown and JUnit for a CI")
    summed.add_argument("output_dir")
    summed.add_argument("--config")
    summed.add_argument("--out", help="the Markdown file to write")
    summed.add_argument("--step-summary", action="store_true",
                        help="add it to the CI's summary (GitHub $GITHUB_STEP_SUMMARY, Azure Pipelines)")
    summed.add_argument("--junit", help="a JUnit XML file: a test case per test, selfheal's notes as properties")
    pulled = commands.add_parser("pull-request", help="the heals accepted on a new branch, a pull request opened")
    pulled.add_argument("output_dir")
    pulled.add_argument("--config")
    pulled.add_argument("--accept", choices=["auto", "all"], default="auto",
                        help="auto: what the accept settings allow (default); all: every change that can be written")
    pulled.add_argument("--branch")
    pulled.add_argument("--base", help="the branch the pull request goes into (default: the current one)")
    pulled.add_argument("--title")
    pulled.add_argument("--no-push", action="store_true", help="commit on the branch only")
    pulled.add_argument("--no-pr", action="store_true", help="push the branch, open no pull request")
    pulled.add_argument("--dry-run", action="store_true", help="say what would be done; change nothing")
    args = parser.parse_args(argv)

    if args.command == "summary":
        from selfheal.ci import summary
        text, written = summary(args.output_dir, settings.load(args.config), out=args.out,
                                step_summary=args.step_summary, junit=args.junit)
        if not written:
            print(text)
        for where in written:
            print(f"selfheal: summary written to {where}", file=sys.stderr)
        return 0
    if args.command == "pull-request":
        from selfheal.ci import GitError, pull_request
        try:
            done = pull_request(args.output_dir, settings.load(args.config), mode=args.accept, branch=args.branch,
                                base=args.base, push=not args.no_push, open_pr=not args.no_pr, dry_run=args.dry_run,
                                title=args.title)
        except GitError as error:
            print(f"selfheal: {error}", file=sys.stderr)
            return 1
        print(done["message"])
        return 0

    if args.command == "serve-playwright":
        from selfheal.adapters.playwright.remote import serve
        return serve()
    if args.command == "serve-cypress":
        from selfheal.adapters.cypress.remote import serve
        return serve()
    if args.command == "archive":
        from selfheal.records import archive_previous
        moved = archive_previous(args.output_dir)
        print(moved.parent if moved else "nothing to archive")
        return 0

    if args.command == "decide":
        if args.decision == "describe" and args.text is None:
            parser.error("decide describe needs --text (an empty text clears the description)")
        return decide(args.output_dir, args.decision, args.proposal, args.config, args.text)
    if args.command in ("proposals", "accept"):
        import json
        from pathlib import Path

        from selfheal import terminal
        from selfheal.records import FOLDER
        if not (Path(args.output_dir) / FOLDER).is_dir():
            print(f"selfheal: no selfheal output in {args.output_dir}", file=sys.stderr)
            return 1
        config = settings.load(args.config)
        if args.command == "proposals":
            found = terminal.listing(args.output_dir, config)
            if args.json:
                print(json.dumps(found, indent=1))
            else:
                print(terminal.listing_text(found, args.output_dir), end="")
            return 0
        done = terminal.accept(args.output_dir, config, every=args.all, dry_run=args.dry_run)
        for line in done["lines"]:
            print(line)
        return 0

    if args.command == "report":
        from selfheal.report import write
        from selfheal.review import auto_accept
        try:
            config = settings.load(args.config)
        except settings.ConfigError:
            config = None
        page = write(args.output_dir, config)
        if config:                          # accept.auto: a run whose report is written here (Playwright Test)
            for line in auto_accept(args.output_dir, config)["lines"]:
                print(f"selfheal: {line}")
        print(page)
        return 0
    if args.command == "review":
        from selfheal.review import serve
        serve(args.output_dir, args.port, not args.no_browser, settings.load(args.config))
        return 0
    return check(args.config)


if __name__ == "__main__":
    sys.exit(main())
