"""
Playwright results into the outcome ledger: a Playwright framework run
(frameworks.playwright_command, the JSON reporter's results.json) is read
into the same shape robot_results.read_output gives a Robot run, so
flakiness, telemetry and reports see Playwright tests too.

Per test (job summary "tests"):
    {test: "<prefix><spec file from the framework root>::<describe › title>", name, suite, source,
     run: PASS | FAIL | SKIP, status, seconds, step_counts, message, tags, app, attempts}
    a test that failed and passed on a retry (Playwright "flaky") is a PASS with attempts > 1;
    a framework with more than one project (browser) names each test "<title> [<project>]";
    a dry run (--list) lists the tests without running them: each listed one is a PASS, as a
    test that passes Robot's dry run (it loads).
Report errors (report_errors): a spec file Playwright could not load (its tests are missing).
Per step (step_outcomes rows): each test.step of the last attempt, in order, with its status and error.

The application of a test: a tag "@app:<name>", else its spec path under
Apps/<name>/, else the job's.

Usage:
    tests, steps = read_report(job_dir / "results.json", prefix="shop:", root=framework_root, apps=["shop"])
"""

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
RESULT = {"passed": "PASS", "failed": "FAIL", "timedOut": "FAIL", "interrupted": "FAIL", "skipped": "SKIP"}
SEPARATOR = " › "


def _text(value, limit=500):
    return ANSI.sub("", str(value or "")).strip()[:limit]


def test_id(prefix, rel_file, name):
    """<prefix><spec file relative to the framework root, / separated>::<describe › title>."""
    return f"{prefix}{rel_file}::{name}"


def _app_of(tags, rel_file, apps, default_app):
    lower = {a.lower(): a for a in apps}
    for tag in tags:
        tag = str(tag).lstrip("@")
        if tag.lower().startswith("app:") and tag[4:].lower() in lower:
            return lower[tag[4:].lower()]
    parts = Path(rel_file).parts
    for i, part in enumerate(parts[:-2]):
        if part.lower() == "apps":
            return lower.get(parts[i + 1].lower(), parts[i + 1])
    return default_app


def _specs(suite, path=()):
    """(describe titles, spec) of a file suite and its describe blocks, in order."""
    for spec in suite.get("specs") or []:
        yield path, spec
    for child in suite.get("suites") or []:
        yield from _specs(child, path + (child.get("title") or "",))


def _steps(result):
    """The test.step entries of an attempt, nested ones flattened in order."""
    out = []

    def walk(items):
        for step in items or []:
            out.append(step)
            walk(step.get("steps"))

    walk(result.get("steps"))
    return out


LOG_LINES = 20


def _log_lines(attempt):
    """The output lines (stdout, stderr) an attempt wrote, the last LOG_LINES, colour codes removed."""
    lines = []
    for stream in ("stdout", "stderr"):
        for chunk in attempt.get(stream) or []:
            text = chunk.get("text") if isinstance(chunk, dict) else chunk
            lines += [_text(x, 300) for x in str(text or "").splitlines() if x.strip()]
    return lines[-LOG_LINES:]


def _failure(attempt, message, results_dir):
    """The neutral failure record of an attempt (result_readers.failure_records): the message, the log lines it wrote
    and the images it attached (screenshots), as paths below the run's results folder."""
    shots = [a for a in attempt.get("attachments") or [] if str(a.get("contentType") or "").startswith("image/")]
    return {"message": _text(message, 1000), "log": _log_lines(attempt), "screenshots": _files(shots, results_dir)}


def _step_row(job_id, tid, no, title, result, message, source, failure=None):
    """One step_outcomes row of a test's step, whatever reporter wrote it."""
    return {"job_id": job_id, "test": tid, "step_no": no, "step_text": _text(title, 300),
            "action": None, "locate": None, "keyword": _text(title, 200), "result": result,
            "message": _text(message) or None,
            "detail": dict({"label": str(no), "page": None, "args": []}, **({"failure": failure} if failure else {})),
            "source_path": source}


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).is_file() else None
    except (OSError, ValueError):
        return None


def report_errors(report_json):
    """The report's own errors (a spec file that did not load, a failed global setup), colour codes removed."""
    report = _load(report_json) or {}
    return [_text(e.get("message"), 300) for e in report.get("errors") or [] if e.get("message")]


def read_report(report_json, prefix="", root=".", apps=(), default_app=None, job_id=None, rel=str, listed=False):
    """(tests, step rows) of a Playwright JSON report; ([], []) when it is missing or unreadable.
    listed: the report of a dry run (--list)."""
    path = Path(report_json)
    report = _load(path)
    if report is None:
        return [], []
    root = Path(root).resolve()
    test_root = Path((report.get("config") or {}).get("rootDir") or root)
    found = []
    for file_suite in report.get("suites") or []:
        for describe, spec in _specs(file_suite):
            source = (test_root / (spec.get("file") or file_suite.get("file") or "")).resolve()
            try:
                rel_file = source.relative_to(root).as_posix()
            except ValueError:
                rel_file = source.name
            for test in spec.get("tests") or []:
                found.append((rel_file, source, describe, spec, test))
    projects = {t.get("projectName") or "" for *_, t in found}
    tests, steps = [], []
    for rel_file, source, describe, spec, test in found:
        name = SEPARATOR.join([d for d in describe if d] + [spec.get("title") or ""])
        if len(projects) > 1 and test.get("projectName"):
            name += f" [{test['projectName']}]"
        tid = test_id(prefix, rel_file, name)
        results = test.get("results") or []
        last = results[-1] if results else {}
        run = RESULT.get(last.get("status"), "SKIP" if test.get("status") == "skipped" else "FAIL")
        if listed and not results:
            run = "PASS"
        if test.get("status") == "flaky":
            run = "PASS"
        error = last.get("error") or next(iter(last.get("errors") or []), None) or {}
        counts = {}
        for i, step in enumerate(_steps(last), 1):
            st = "FAIL" if step.get("error") else "PASS"
            counts[st] = counts.get(st, 0) + 1
            steps.append(_step_row(job_id, tid, i, step.get("title"), st, (step.get("error") or {}).get("message"),
                                   rel(path), _failure(last, (step.get("error") or {}).get("message"), path.parent)
                                   if st == "FAIL" else None))
        tags = [str(t) for t in (spec.get("tags") or [])] + [str(a.get("type")) for a in test.get("annotations") or []
                                                              if a.get("type") in ("skip", "fixme", "fail", "slow")]
        tests.append({"test": tid, "name": name, "suite": rel_file, "source": rel(source),
                      "run": run, "status": run,
                      "seconds": round(sum(r.get("duration") or 0 for r in results) / 1000.0, 1),
                      "step_counts": counts, "message": _text(error.get("message")) if run == "FAIL" else "",
                      "tags": tags, "app": _app_of(spec.get("tags") or [], rel_file, apps, default_app),
                      "attempts": len(results),
                      "attachments": _files(last.get("attachments"), path.parent)})
        if run == "FAIL":
            tests[-1]["failure"] = _failure(last, error.get("message"), path.parent)
        if len(projects) > 1 and test.get("projectName"):
            tests[-1]["project"] = test["projectName"]          # what a rerun of this test alone picks (rerun.py)
    return tests, steps


def identify(tests, steps, specs):
    """The tests of a framework run under the test case's name: a test whose file the publish record names (specs:
    {file below the framework root: test}) and that is the only test in its file takes that name, in its rows and
    its steps' rows, so one test is one test in history, flakiness and quarantine whichever way it was run. A file
    with several tests (data sets) keeps each test's own id."""
    count = {}
    for t in tests:
        count[t.get("suite")] = count.get(t.get("suite"), 0) + 1
    renamed = {}
    for t in tests:
        name = specs.get(t.get("suite"))
        if name and count[t["suite"]] == 1:
            renamed[t["test"]] = t["test"] = name
    for row in steps:
        row["test"] = renamed.get(row.get("test"), row.get("test"))
    return tests, steps


def _files(attachments, results_dir):
    """The attachments (screenshots, traces, videos) saved in the run's results folder, relative to it."""
    out = []
    for a in attachments or []:
        try:
            out.append(Path(a["path"]).resolve().relative_to(results_dir.resolve()).as_posix())
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ============================================================
# Serving Playwright's HTML report
# ============================================================

# The portal serves every result page sandboxed (no allow-same-origin: a page of a test run cannot reach the
# portal's cookies or API). Playwright's report reads localStorage / sessionStorage when it starts, which a
# sandboxed page may not do - it fails and shows nothing. A page-local storage in its place lets it start,
# and nothing it keeps outlives the page.
STORAGE_SHIM = (
    b"<script>(function(){function m(){var d={};return{getItem:function(k){return Object.prototype.hasOwnProperty"
    b".call(d,k)?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function()"
    b"{d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}}"
    b"['localStorage','sessionStorage'].forEach(function(n){try{window[n].getItem('x')}catch(e){try{Object.define"
    b"Property(window,n,{value:m(),configurable:true})}catch(e2){}}})})();</script>"
)
REPORT_MARK = b"playwrightReportBase64"


def with_report_storage(data, content_type):
    """The bytes of a served file; a Playwright HTML report gets STORAGE_SHIM before its own scripts."""
    if not str(content_type).startswith("text/html") or REPORT_MARK not in data:
        return data
    lowered = data.lower()
    at = lowered.find(b"<head>")
    at = at + len(b"<head>") if at >= 0 else max(lowered.find(b"<script"), 0)
    return data[:at] + STORAGE_SHIM + data[at:]


def _junit_file(classname, root):
    """The test file a JUnit classname ("tests.test_x" or "tests.test_x.TestClass") names, from the framework
    root: the longest dotted prefix that is a .py file there."""
    parts = [p for p in (classname or "").split(".") if p]
    for n in range(len(parts), 0, -1):
        rel = "/".join(parts[:n]) + ".py"
        if (root / rel).is_file():
            return rel, parts[n:]
    return ("/".join(parts) + ".py" if parts else "unknown.py"), []


def _recorded_steps(steps_file):
    """{(classname, name): [step, ...]} of the step recorder's file (script_support/py/valiqe_pytest_steps.py)."""
    data = _load(steps_file) if steps_file else None
    return {(t.get("classname") or "", t.get("name") or ""): t.get("steps") or []
            for t in (data or {}).get("tests") or [] if isinstance(t, dict)}


def read_junit(results_xml, prefix="", root=".", apps=(), default_app=None, job_id=None, rel=str, listed=False,
               steps_file=None, rootdir=""):
    """(tests, step rows) of a JUnit XML report (a pytest run's --junitxml), as read_report gives for the JSON
    report: a failure or an error is a FAIL with its message, a skip a SKIP. ([], []) when missing or unreadable.
    steps_file: the step recorder's file of the run (DEC-24); its steps are the tests' step rows. rootdir: the
    folder (from root) pytest used as its rootdir, which the JUnit classnames are relative to: the folder of the
    config the command named; "" when the framework root is."""
    path = Path(results_xml)
    try:
        tree = ET.parse(path)
    except (OSError, ET.ParseError):
        return [], []
    root = Path(root).resolve()
    base, folder = root, str(rootdir or "").strip("/")
    if folder and (root / folder).resolve().is_relative_to(root):
        base = (root / folder).resolve()
    tests, rows, recorded = [], [], _recorded_steps(steps_file)
    for case in tree.getroot().iter("testcase"):
        rel_file, nested = _junit_file(case.get("classname"), base)
        if base != root:
            rel_file = base.relative_to(root).as_posix() + "/" + rel_file
        name = SEPARATOR.join(nested + [case.get("name") or ""])
        problem = next((c for c in case if c.tag in ("failure", "error")), None)
        skipped = next((c for c in case if c.tag == "skipped"), None)
        run = "FAIL" if problem is not None else "SKIP" if skipped is not None else "PASS"
        node = problem if problem is not None else skipped
        message = ""
        if run == "FAIL":
            message = _text(problem.get("message") or problem.text, 300)
        tid, counts = test_id(prefix, rel_file, name), {}
        for i, step in enumerate(recorded.get((case.get("classname") or "", case.get("name") or "")) or [], 1):
            st = "FAIL" if step.get("status") == "FAIL" else "PASS"
            counts[st] = counts.get(st, 0) + 1
            rows.append(_step_row(job_id, tid, i, step.get("text") or step.get("keyword"), st, step.get("message"),
                                  rel(Path(steps_file))))
        tests.append({"test": tid, "name": name, "suite": rel_file,
                      "file_path": rel_file if (root / rel_file).is_file() else None,      # for pytest's own test address
                      "source": rel(root / rel_file), "run": run, "status": run,
                      "seconds": round(float(case.get("time") or 0), 1), "step_counts": counts, "message": message,
                      "tags": ["skip"] if run == "SKIP" else [], "app": _app_of([], rel_file, apps, default_app),
                      "attempts": 1, "attachments": []})
        if run == "FAIL":
            out = [_text(x, 300) for tag in ("system-out", "system-err") for e in case.findall(tag)
                   for x in (e.text or "").splitlines() if x.strip()]
            tests[-1]["failure"] = {"message": _text(problem.get("message") or problem.text, 1000),
                                    "log": out[-LOG_LINES:], "screenshots": []}
    return tests, rows


def read_collected(log_path, prefix="", root=".", apps=(), default_app=None, job_id=None, rel=str, listed=True):
    """(tests, []) of a pytest dry run (--collect-only -q), which writes no report: the node ids ("file.py::Class::test")
    its log lists, each a test that loads. ([], []) when the log is missing."""
    try:
        lines = Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []
    root = Path(root).resolve()
    tests, seen = [], set()
    for line in lines:
        rel_file, sep, rest = line.strip().partition("::")
        if not sep or not rel_file.endswith(".py") or " " in rel_file or not rest:
            continue
        parts = rest.split("::")
        name = SEPARATOR.join(parts)
        tid = test_id(prefix, rel_file, name)
        if tid in seen:
            continue
        seen.add(tid)
        tests.append({"test": tid, "name": name, "suite": rel_file, "source": rel(root / rel_file), "run": "PASS",
                      "status": "PASS", "seconds": 0.0, "step_counts": {}, "message": "", "tags": [],
                      "app": _app_of([], rel_file, apps, default_app), "attempts": 0, "attachments": []})
    return tests, []


READERS = {"playwright-json": read_report, "junit": read_junit, "pytest-collect": read_collected}


# NEW-22: a failed assertion's Expected/Received text (and a step's error) can hold a value the test typed from a
# credential, whatever the credential's name: every value the run was given as a secret is masked before a test
# or step row is stored, not only the ones the secret words would name.
MIN_MASKED_VALUE = 4           # a shorter value would hide ordinary words (jobs.MIN_MASKED_SECRET)
MASKED_KEYS = ("message", "step_text", "keyword")


def mask_text(text, values, mask=None):
    """text with each value (longest first, in any letter case) replaced by the mask."""
    if not isinstance(text, str) or not text:
        return text
    if mask is None:
        from qeip.schema import MASK as mask
    from qeip.jobs import NOT_SECRET_VALUES        # a switch value (true, none) is no secret, as in jobs.secret_values
    for value in sorted({str(v) for v in values or () if v is not None and len(str(v).strip()) >= MIN_MASKED_VALUE
                         and str(v).strip().lower() not in NOT_SECRET_VALUES},
                        key=len, reverse=True):
        text = re.sub(re.escape(value), lambda _m: mask, text, flags=re.IGNORECASE)
    return text


def _mask_any(value, values):
    if isinstance(value, str):
        return mask_text(value, values)
    if isinstance(value, list):
        return [_mask_any(v, values) for v in value]
    if isinstance(value, dict):
        return {k: _mask_any(v, values) for k, v in value.items()}
    return value


def mask_rows(rows, values):
    """The test or step rows with every secret value masked in every text field (lists and dicts inside too)."""
    if not values:
        return rows
    for row in rows or ():
        for key in list(row):
            row[key] = _mask_any(row[key], values)
    return rows


def mask_result_files(folder, values):
    """NEW-48 / RES-A: the files a run wrote in the folder (results.json, junit, output.xml, log.html, text logs) are
    rewritten with every secret value hidden (the one redaction, secret_values.redact_files: as written, and
    escaped for HTML, XML, JSON and URLs), before anything reads, serves or keeps them."""
    from e2e.secret_columns import shared
    from qeip.jobs import NOT_SECRET_VALUES
    from qeip.schema import MASK
    values = [str(v) for v in values or () if len(str(v).strip()) >= MIN_MASKED_VALUE
              and str(v).strip().lower() not in NOT_SECRET_VALUES]
    return shared().redact_files(folder, values, mask=MASK)   # every folder below too (browser logs, report folders) if values else []
