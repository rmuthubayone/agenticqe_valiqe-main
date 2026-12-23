"""
Runs the tests in two sets: --fast leaves out the slow modules; --all runs everything (the nightly run). A module is
slow when it launches a real browser (its source starts Playwright or a Chromium), which the runner detects itself, or
when it is listed in tools/slow_tests.json (long crawls, long waits and the like that detection cannot see). The two test folders run one after the other, each the way it needs
(pipeline tests from the repository root, portal tests from agent/intelligence/tests).

    .venv/Scripts/python.exe tools/run_tests.py --fast
    .venv/Scripts/python.exe tools/run_tests.py --all [--only pipeline|portal]

Portal tests read E2E_PROJECT (the framework folder they test against) from the environment.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLOW_FILE = Path(__file__).with_name("slow_tests.json")
SUITES = {                       # name -> (folder, dotted prefix to run from the repository root, or "" to run inside)
    "pipeline": (ROOT / "agent" / "tests", "agent.tests."),
    "portal": (ROOT / "agent" / "intelligence" / "tests", ""),
}


def slow_modules(path=SLOW_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {name: list(data.get(name, [])) for name in SUITES}


def modules(suite):
    """Every test module (file name without .py) in the suite's folder."""
    return sorted(p.stem for p in SUITES[suite][0].glob("test_*.py"))


BROWSER_LAUNCH = re.compile(r"\b(?:sync_playwright|async_playwright)\b|\.chromium\b|\blaunch_persistent_context\b")


def launches_browser(suite, name):
    """True when the module's source starts a real browser: a launch costs seconds per test, so it is not fast."""
    try:
        source = (SUITES[suite][0] / (name + ".py")).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(BROWSER_LAUNCH.search(source))


def is_slow(suite, name, listed):
    return name in listed or launches_browser(suite, name)


def select(suite, fast, slow=None):
    listed = (slow or slow_modules())[suite]
    return [m for m in modules(suite) if not (fast and is_slow(suite, m, listed))]


def command(suite, names):
    prefix = SUITES[suite][1]
    return [sys.executable, "-m", "unittest", *[prefix + n for n in names]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fast", action="store_true", help="leave out the slow modules")
    mode.add_argument("--all", action="store_true", help="run every module")
    parser.add_argument("--only", choices=sorted(SUITES), help="one test folder only")
    args = parser.parse_args(argv)
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1")
    failed = []
    for suite in ([args.only] if args.only else list(SUITES)):
        names = select(suite, args.fast)
        print(f"== {suite}: {len(names)} modules ({'fast' if args.fast else 'all'})", flush=True)
        cwd = ROOT if SUITES[suite][1] else SUITES[suite][0]
        if subprocess.run(command(suite, names), cwd=cwd, env=env).returncode:
            failed.append(suite)
    print("FAILED: " + ", ".join(failed) if failed else "OK: all selected tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
