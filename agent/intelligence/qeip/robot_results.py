"""
Robot Framework results into the outcome ledger: a framework suite run
(4.5.8) or a scenario run (4.9.5) is read from its output.xml into the same
shape a pipeline run job has, so flakiness, telemetry and reports
(run_history.py) see every kind of test.

Per test (job summary "tests"):
    {test: "<prefix><suite file from the framework root>::<test name>", name, suite, source (file),
     run: PASS | FAIL | SKIP, status, seconds, step_counts, message, tags, app}
Per step (step_outcomes rows): each keyword of the test body (setup and
teardown included), in order, with its status (FAIL / PASS / NOT_RUN /
SKIP) and the failure message. A failed step's detail also has "failure"
(failure_detail): the chain of keywords down to the one that failed, that
keyword's arguments (as written, so no resolved secrets) and own message, the
last log messages before it and the screenshots the test logged.

The application of a test: a tag "app:<name>", else its source path under
Apps/<name>/ (the platform's application of that name, else the folder's
name), else the job's.

The test's name does not depend on which folders a run selected (Robot's
long names do), so its history and its quarantine follow it.

Usage:
    tests, steps = read_output(output_xml, prefix="shop:", root=framework_root, apps=["shop"], default_app="shop")
"""

import html
import re
import warnings
from pathlib import Path

from qeip import partial_run

STATUS = {"PASS": "PASS", "FAIL": "FAIL", "SKIP": "SKIP", "NOT RUN": "NOT_RUN", "NOT_RUN": "NOT_RUN"}
IMAGE = re.compile(r"""(?:src|href)=["']([^"']+\.(?:png|jpe?g|gif|bmp))["']""", re.I)
TAG = re.compile(r"<[^>]+>")
LOG_LEVELS = ("INFO", "WARN", "ERROR", "FAIL")
LOG_KEPT = 8
CONTROL = ("FOR", "ITERATION", "IF", "ELSE IF", "ELSE", "TRY", "EXCEPT", "FINALLY", "WHILE", "GROUP", "IF/ELSE ROOT")


def _app_of(test, apps, default_app):
    lower = {a.lower(): a for a in apps}
    for tag in test.tags:
        if str(tag).lower().startswith("app:") and str(tag)[4:].lower() in lower:
            return lower[str(tag)[4:].lower()]
    raw = list(Path(str(test.source or "")).parts)
    for i, part in enumerate(raw[:-2]):
        if part.lower() == "apps":
            # a platform application of that name, else the framework's own application folder
            return lower.get(raw[i + 1].lower(), raw[i + 1])
    return default_app


def _body(test):
    items = []
    if getattr(test, "setup", None) and test.setup.name:
        items.append(test.setup)
    items += [k for k in test.body if getattr(k, "type", "") in ("KEYWORD", "SETUP", "TEARDOWN") or hasattr(k, "name")]
    if getattr(test, "teardown", None) and test.teardown.name:
        items.append(test.teardown)
    return items


# ====================================================================
# the failure inside a step
# ====================================================================

def _label(item):
    """A body item as a chain entry: a keyword's name, else its control structure (FOR, IF, TRY...)."""
    kind = str(getattr(item, "type", "") or "")
    if kind in ("KEYWORD", "SETUP", "TEARDOWN"):
        return str(getattr(item, "name", None) or kind)
    return kind              # a FOR / IF... has no name of its own (Robot 7 deprecates reading one)


def _messages(item):
    """Every log message below item, in order."""
    for child in getattr(item, "body", ()) or ():
        if getattr(child, "type", "") == "MESSAGE":
            yield child
        else:
            yield from _messages(child)


def _text(message):
    raw = str(getattr(message, "message", "") or "")
    return " ".join(html.unescape(TAG.sub(" ", raw)).split()) if getattr(message, "html", False) else raw


def failure_detail(step, test=None):
    """Where a failed step failed: {chain, keyword, args, message, log, screenshots} or None.

    chain: the names from the step down to the deepest failed keyword or control structure;
    keyword / args: the innermost failed keyword that is not BuiltIn's (the one that called Fail,
    Should Be Equal...), args as written in the test, so a password passed as ${password} stays
    ${password}; message: the deepest failure's own message;
    log: the last LOG_KEPT messages (INFO and up) logged inside the step;
    screenshots: image files the test's log messages show or link (paths as logged)."""
    if str(getattr(step, "status", "")).upper() != "FAIL":
        return None
    chain, node, last_keyword = [_label(step)], step, step
    while True:
        failed = [c for c in getattr(node, "body", ()) or ()
                  if getattr(c, "type", "") != "MESSAGE" and str(getattr(c, "status", "")).upper() == "FAIL"]
        if not failed:
            break
        node = failed[-1]
        chain.append(_label(node))
        # the innermost keyword of the test's own libraries / resources: Fail, Should Be Equal... (BuiltIn)
        # only say how the keyword that called them failed
        owner = str(getattr(node, "owner", None) or getattr(node, "libname", None) or "")
        if _label(node) not in CONTROL and owner != "BuiltIn":
            last_keyword = node
    log = [f"{m.level}: {_text(m)[:300]}" for m in _messages(step) if str(m.level).upper() in LOG_LEVELS]
    shots = []
    for m in _messages(test if test is not None else step):
        for src in IMAGE.findall(str(getattr(m, "message", "") or "")):
            if src not in shots:
                shots.append(src)
    return {"chain": chain[:12], "keyword": _label(last_keyword),
            "args": [str(a)[:100] for a in getattr(last_keyword, "args", ()) or ()][:6],
            "message": str(getattr(node, "message", "") or getattr(last_keyword, "message", "")
                           or getattr(step, "message", "") or "")[:1000],
            "log": log[-LOG_KEPT:], "screenshots": shots[-6:]}


def test_id(prefix, root, source, name):
    """<prefix><suite file relative to root, / separated>::<test name>."""
    try:
        rel = Path(source).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, TypeError):
        rel = Path(str(source or "")).name
    return f"{prefix}{rel}::{name}"


def read_output(output_xml, prefix="", apps=(), default_app=None, job_id=None, rel=str, root="."):
    """(tests, step rows) of an output.xml; ([], []) when it is missing."""
    from robot.api import ExecutionResult
    path = Path(output_xml)
    if not path.exists():
        return [], []
    result = ExecutionResult(str(path))
    tests, steps = [], []

    def walk(suite):
        for t in suite.tests:
            name = test_id(prefix, root, t.source, t.name)
            counts = {}
            for i, kw in enumerate(_body(t), 1):
                st = STATUS.get(str(getattr(kw, "status", "") or "").upper(), "NOT_RUN")
                counts[st] = counts.get(st, 0) + 1
                kw_name = getattr(kw, "name", None) or getattr(kw, "type", "")
                detail = {"label": str(i), "page": None, "args": [str(a)[:100] for a in getattr(kw, "args", ())][:6]}
                failure = failure_detail(kw, t) if st == "FAIL" else None
                if failure:
                    detail["failure"] = failure
                steps.append({"job_id": job_id, "test": name, "step_no": i, "step_text": str(kw_name)[:300],
                              "action": None, "locate": None, "keyword": str(kw_name)[:200],
                              "result": "FAIL" if st == "FAIL" else st,
                              "message": (getattr(kw, "message", "") or (t.message if st == "FAIL" else "") or None),
                              "detail": detail, "source_path": rel(path)})
            kept = {k: n for k, n in counts.items() if k in ("PASS", "FAIL", "SKIP", "NOT_RUN", "NOT_BUILT")}
            tests.append({"test": name, "name": t.name, "suite": suite.longname,
                          "source": rel(t.source) if t.source else None,
                          "run": STATUS.get(t.status, t.status), "status": STATUS.get(t.status, t.status),
                          "seconds": round(t.elapsedtime / 1000.0, 1) if getattr(t, "elapsedtime", None) is not None
                          else round(t.elapsed_time.total_seconds(), 1),
                          "step_counts": kept,
                          "ran_of": partial_run.of_test({"run": STATUS.get(t.status, t.status), "step_counts": kept}),
                          "message": (t.message or "")[:500], "tags": [str(x) for x in t.tags],
                          "app": _app_of(t, apps, default_app)})
        for s in suite.suites:
            walk(s)

    with warnings.catch_warnings():     # a FOR / IF step's name and args: deprecated aliases in Robot 7, same values
        warnings.simplefilter("ignore", UserWarning)
        walk(result.suite)
    return tests, steps


def totals(tests):
    out = {}
    for t in tests:
        out[t["run"]] = out.get(t["run"], 0) + 1
    return out
