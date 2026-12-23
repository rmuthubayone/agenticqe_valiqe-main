"""
The values a Playwright test records for its execution report, read from Playwright's JSON report: the one reader of
that record format (the Scenario Builder's Playwright steps, e2e/playwright.py, and a run's report made again read
it here, never on their own).

The tests write the records (script_support/ts|js/executionReport: reportInput, reportOutput, reportCheck; the
generated tests' support calls them) as attachments named ATTACHMENT - published into those files from here
(script_language.runtime_values "report_data") - one JSON object each:
    {"kind": "input",  "values": {field: value}, "masked": [field], "secrets": [digest], "source", "row"}
    {"kind": "output", "field", "value", "before", "masked", "secrets"}
    {"kind": "check",  "field", "expected", "actual", "status": "PASS" | "FAIL", "message"}
and, when made inside a step of the test (support/capture's step()), "step": that step's title and "occurrence":
which time a step of that title began in the test (1 the first). Playwright's JSON report keeps a test's attachments
on the test, not on the step that made them: the record says it.
Values are masked by the test before they are recorded (a secret in full, an e-mail address or a user name partly):
a reader shows them as they are and never unmasks one.

    records(result)     the records of a JSON report's test result, in the order the test made them
    steps(result)       the result's test.step entries, depth first (a step's own steps after it)
    placed(result)      [(index in steps(result) or None, record)]: the step each record was made in

Records written before they named their step (an older support file) are placed by order: when every step named as
a check (CHECK_NAME, the execution reports' rule) that holds no such step has exactly one check record, the k-th
check record goes to the k-th such step; anything else stays with the test.
"""

import base64
import json
import re
from pathlib import Path

ATTACHMENT = "execution-report-data"
KINDS = ("input", "output", "check")
STEP, OCCURRENCE = "step", "occurrence"
# a step named as a check: the execution reports' rule (e2e/robot/ExecutionReport.py CHECK, executionReport's
# CHECK_NAME; a test checks they agree)
CHECK_NAME = re.compile(r"\b(should|validate|verify)\b", re.I)


def _body(attachment):
    """The attachment's text: its body (base64 in a JSON report) or the file it names; None when unreadable."""
    try:
        if attachment.get("body") is not None:
            return base64.b64decode(attachment["body"]).decode("utf-8")
        if attachment.get("path"):
            return Path(attachment["path"]).read_text(encoding="utf-8")
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return None
    return None


def records(result):
    """The records of a JSON report's test result, in the order the test made them: dicts with a "kind" of KINDS.
    A record that cannot be read is left out."""
    found = []
    for attachment in (result or {}).get("attachments") or []:
        if attachment.get("name") != ATTACHMENT:
            continue
        text = _body(attachment)
        try:
            item = json.loads(text) if text else None
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("kind") in KINDS:
            found.append(item)
    return found


def steps(result):
    """The result's test.step entries, depth first: a step, then its own steps."""
    def walk(items):
        for item in items or []:
            yield item
            yield from walk(item.get("steps"))
    return list(walk((result or {}).get("steps")))


def _leaf_checks(flat):
    """The indexes of the steps named as a check that hold no step named so."""
    def names_check(item):
        return bool(CHECK_NAME.search(str(item.get("title") or "")))

    def inner_check(item):
        return any(names_check(child) or inner_check(child) for child in item.get("steps") or [])
    return [n for n, item in enumerate(flat) if names_check(item) and not inner_check(item)]


def placed(result):
    """[(index in steps(result), or None: the test itself; record)] in the records' order (see the module)."""
    flat = steps(result)
    found = records(result)
    if any(record.get(STEP) for record in found):
        out = []
        for record in found:
            title, occurrence = record.get(STEP), record.get(OCCURRENCE) or 1
            where = None
            if title:
                matches = [n for n, item in enumerate(flat) if item.get("title") == title]
                if 0 < occurrence <= len(matches):
                    where = matches[occurrence - 1]
                elif matches:
                    where = matches[-1]
            out.append((where, record))
        return out
    checks = [record for record in found if record.get("kind") == "check"]
    leaves = _leaf_checks(flat)
    pairs = dict(zip(map(id, checks), leaves)) if checks and len(checks) == len(leaves) else {}
    return [(pairs.get(id(record)), record) for record in found]
