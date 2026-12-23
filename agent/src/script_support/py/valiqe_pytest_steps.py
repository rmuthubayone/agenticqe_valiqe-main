"""
Step recorder of a pytest run of a Python Playwright project: the run-time twin of executionReport.ts / .js.

pytest's JUnit results carry no steps. A generated test runs each step inside support.step(), which writes one JSON
line ("step", "keyword", "status", "message") to the file QE_STEP_RESULTS names, when set. This plugin points that
file at a private one for each test, and writes what the tests did to one file the portal reads (DEC-24):

    {"tests": [{"classname": "tests.test_cart", "name": "test_a[chromium]",
                "steps": [{"step": "1", "keyword": "open_shop", "text": "Open the shop", "status": "PASS", "message": ""}]}]}

classname and name are the ones pytest's JUnit report gives the same test, so the portal matches them.
A step's text is the comment line above its step() call in the test (one comment line per step), else its keyword.
A test run again after a failure (RETRIES) keeps the steps of its last try.

Loaded by the run only: pytest -p valiqe_pytest_steps --valiqe-steps=<file>, with this folder on PYTHONPATH. Nothing is
installed, and nothing is written into the project. Without --valiqe-steps the plugin does nothing.
"""

import inspect
import json
import os
import re
import tempfile
from pathlib import Path

RESULTS_ENV = "QE_STEP_RESULTS"          # support.step's file (script_support/playwright_support.py)
STEP_CALL = re.compile(r"""^\s*(?:\w+\s*=\s*)?step\(\s*\w+\s*,\s*["']([^"']+)["']""")
_found = []


def pytest_addoption(parser):
    parser.getgroup("valiqe").addoption("--valiqe-steps", dest="valiqe_steps", default=None,
                                        help="file the steps of each test are written to (VALIQE)")


def junit_names(nodeid):
    """(classname, name) of a test as pytest's JUnit report names it."""
    parts = nodeid.split("::")
    path = parts[0][:-3] if parts[0].endswith(".py") else parts[0]
    return ".".join([p for p in path.replace("\\", "/").split("/") if p] + parts[1:-1]), parts[-1]


def step_texts(function):
    """{step id: the comment line above its step() call} of a test function's source."""
    try:
        lines = inspect.getsource(inspect.unwrap(function)).splitlines()
    except (OSError, TypeError):
        return {}
    texts, comment = {}, ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            comment = stripped.lstrip("#").strip()
            continue
        hit = STEP_CALL.match(line)
        if hit:
            texts[hit.group(1)] = comment
        if stripped:
            comment = ""
    return texts


def read_steps(path, texts):
    """The step lines a test wrote, the last try's (a first step again starts over)."""
    steps = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return steps
    for raw in lines:
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if steps and line.get("step") == steps[0]["step"]:
            steps = []
        step_id = str(line.get("step"))
        steps.append({"step": step_id, "keyword": line.get("keyword") or "",
                      "text": texts.get(step_id) or line.get("keyword") or "",
                      "status": line.get("status") or "PASS", "message": line.get("message") or ""})
    return steps


def pytest_runtest_protocol(item, nextitem):
    if not item.config.getoption("valiqe_steps", None):
        yield
        return
    handle, path = tempfile.mkstemp(prefix="valiqe-steps-", suffix=".jsonl")
    os.close(handle)
    before = os.environ.get(RESULTS_ENV)
    os.environ[RESULTS_ENV] = path
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(RESULTS_ENV, None)
        else:
            os.environ[RESULTS_ENV] = before
    steps = read_steps(path, step_texts(getattr(item, "obj", None)))
    if before:                      # a file the run already named keeps the lines too (whoever reads it afterwards)
        try:
            with open(before, "a", encoding="utf-8") as earlier, open(path, encoding="utf-8") as mine:
                earlier.write(mine.read())
        except OSError:
            pass
    try:
        os.unlink(path)
    except OSError:
        pass
    if steps:
        classname, name = junit_names(item.nodeid)
        _found.append({"classname": classname, "name": name, "steps": steps})


# What pytest.hookimpl(hookwrapper=True) sets, written out: this file imports nothing of pytest (it is the project's).
pytest_runtest_protocol.pytest_impl = {"hookwrapper": True, "wrapper": False, "optionalhook": False,
                                       "tryfirst": False, "trylast": False, "specname": None}


def pytest_sessionfinish(session):
    target = session.config.getoption("valiqe_steps", None)
    if target:
        Path(target).write_text(json.dumps({"tests": _found}, ensure_ascii=False), encoding="utf-8")
