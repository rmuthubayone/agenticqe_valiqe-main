"""
Triage: classify failed steps of a run by likely cause (4.5.3).

Rules are ordered; the first rule whose conditions all match wins. A rule
matches on step fields (result, locate, at) and / or a regular expression on
the failure message or on the keyword that failed. Rules are
application-agnostic and editable in config/triage_rules.json; every
classification keeps its evidence (the rule and the message), so a person can
check it.

Rule packs (qeip/triage_packs/*.json: {"pack", "categories", "rules"}) add the
rules of one kind of test, such as SAP GUI tests. A pack's rules are put into
config/triage_rules.json once, before the first rule that reads the message,
and the file lists the packs it has ("packs"), so rules a person removed are not
added again.

Failures are grouped by cause (group): the same failing keyword with the same
message once numbers, quoted values and ids are left out, so ten tests that
failed on one missing column are one finding.

Usage:
    t = Triage(paths)
    t.classify(items)       # items: dicts with result, locate, message, keyword, ...
    t.group(classified)     # [{signature, category, count, tests, items}]
"""

import json
import re
from pathlib import Path

from qeip import job_result
from qeip.config import read_json, write_json


DEFAULT_RULES = [
    {"category": "Not automated", "why": "the step was not built",
     "when": {"result": ["NOT_BUILT", "NOT BUILT"]}},
    {"category": "Not automated", "why": "locate found no element (NO_MATCH)",
     "when": {"locate": ["NO_MATCH"]}},
    {"category": "Run timeout", "why": "the test hit the run timeout",
     "when": {"result": ["TIMEOUT"]}},
    {"category": "Environment", "why": "network, server or browser failure",
     "when": {"message": r"(?i)net::ERR_|ECONNREFUSED|ECONNRESET|connection (refused|reset)|"
                         r"ENOTFOUND|name not resolved|getaddrinfo|\b50[0-4]\b|"
                         r"browser has been closed|target (page|closed)|crash"}},
    {"category": "Test data", "why": "the value is not offered by the page",
     "when": {"message": r"(?i)no option|did not find (the )?option|not in (the )?list|"
                         r"invalid value|option .* not found"}},
    {"category": "Locator broken", "why": "the element was not found or not usable",
     "when": {"message": r"(?i)strict mode violation|waiting for (locator|selector)|"
                         r"timeout \d+ ?ms exceeded|element (is )?not (found|visible|attached|"
                         r"enabled|editable)|no element found|resolved to 0 elements"}},
    {"category": "Application changed / possible defect",
     "why": "a check did not see what the test expects",
     "when": {"message": r"(?i)should (be|contain|have|not|start|end)|!=|does not (contain|match)|"
                         r"expected .* (but|got)|assert"}},
    {"category": "Unclassified", "why": "no rule matched", "when": {}},
]

# what each category means: the model chooses among these, and the UI shows them
CATEGORIES = {
    "Not automated": "the step was never built or its element was never located when the test was generated",
    "Run timeout": "the whole test ran longer than its time limit",
    "Environment": "the system under test, the network, the browser or the desktop session was not available "
                   "or not working (connection lost, application not running, server error, slow system)",
    "Setup / configuration": "the test project itself is not set up for the run: a missing setting, password, "
                             "library, resource file or keyword, or a credential that is not accepted",
    "Test data": "the data the test used is missing, wrong or no longer valid in the system (a missing data "
                 "file, row or column, a document number that does not exist, a value the screen does not offer)",
    "Locator broken": "the test could not find the screen element it wanted to use (its id, tooltip, label or "
                      "position changed, or a different screen was open)",
    "Application changed / possible defect": "the application did not show what the test checks for: a value, "
                                             "message or result differs from the expected one",
    "Unclassified": "the evidence does not show the cause",
}

TRIAGED_RESULTS = set(job_result.FAILED_OR_NOT_BUILT) | {"NOT BUILT"}
CONDITIONS = ("result", "locate", "at", "message", "keyword")
PATTERN_CONDITIONS = ("message", "keyword")
PACKS = Path(__file__).resolve().parent / "triage_packs"

# parts of a message that differ between runs of the same failure
_VARIABLE = [(re.compile(r"'[^']*'|\"[^\"]*\""), "'…'"),
             (re.compile(r"wnd\[\d+\][^\s'\"]*"), "<id>"),
             (re.compile(r"\b[0-9][0-9.,:/-]*\b"), "#"),
             (re.compile(r"\s+"), " ")]


def signature(item):
    """The cause of a failure, the same for every test and run it occurs in: the failing keyword and its
    message with quoted values, SAP ids and numbers left out."""
    text = str(item.get("message") or "")[:300]
    for pattern, repl in _VARIABLE:
        text = pattern.sub(repl, text)
    return f"{item.get('keyword') or item.get('step_text') or ''} | {text.strip()}"


def packs():
    """The rule packs shipped with the platform: {name: pack}."""
    out = {}
    for path in sorted(PACKS.glob("*.json")):
        try:
            pack = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out[pack.get("pack") or path.stem] = pack
    return out


class Triage:
    FILE = "triage_rules.json"

    def __init__(self, paths):
        self.file = paths.config / self.FILE
        if not self.file.exists():
            write_json(self.file, {"rules": DEFAULT_RULES, "packs": []})
        self._install_packs()

    # ---------------- rules ----------------

    def _raw(self):
        return read_json(self.file, {}) or {}

    def rules(self):
        return self._raw().get("rules") or DEFAULT_RULES

    def categories(self):
        """Every category with its meaning: the defaults, the packs', and any a rule names."""
        out = dict(CATEGORIES)
        for pack in packs().values():
            out.update(pack.get("categories") or {})
        for rule in self.rules():
            out.setdefault(rule["category"], "")
        return out

    def _install_packs(self):
        """Put each shipped pack's rules into the rules file once, before the first rule that reads the message."""
        raw = self._raw()
        rules, done = list(raw.get("rules") or DEFAULT_RULES), list(raw.get("packs") or [])
        added = False
        for name, pack in packs().items():
            if name in done:
                continue
            at = next((i for i, r in enumerate(rules) if set((r.get("when") or {})) & set(PATTERN_CONDITIONS)),
                      len(rules))
            new = [dict(r, pack=name) for r in pack.get("rules") or []]
            rules[at:at] = new
            done.append(name)
            added = True
        if added:
            write_json(self.file, dict(raw, rules=rules, packs=done))

    def save_rules(self, rules):
        errors = {}
        if not isinstance(rules, list) or not rules:
            raise ValueError({"rules": "a non-empty list"})
        for i, rule in enumerate(rules):
            if not isinstance(rule, dict) or not isinstance(rule.get("category"), str) \
                    or not rule["category"].strip():
                errors[str(i)] = "each rule needs a category"
                continue
            when = rule.get("when", {})
            if not isinstance(when, dict):
                errors[str(i)] = "'when' must be an object"
                continue
            for key in when:
                if key not in CONDITIONS:
                    errors[f"{i}.{key}"] = "conditions: " + ", ".join(CONDITIONS)
            for key in PATTERN_CONDITIONS:
                if key in when:
                    try:
                        re.compile(when[key])
                    except (re.error, TypeError) as exc:
                        errors[f"{i}.{key}"] = f"invalid regular expression: {exc}"
        if errors:
            raise ValueError(errors)
        before = self.rules()
        write_json(self.file, dict(self._raw(), rules=rules))
        return before, rules

    # ---------------- classification ----------------

    @staticmethod
    def _matches(rule, item):
        for key, cond in (rule.get("when") or {}).items():
            value = item.get(key)
            if key in PATTERN_CONDITIONS:
                if not value or not re.search(cond, str(value)):
                    return False
            else:
                allowed = cond if isinstance(cond, list) else [cond]
                if str(value or "").upper() not in {str(a).upper() for a in allowed}:
                    return False
        return True

    def classify(self, items):
        rules = self.rules()
        out = []
        for item in items:
            for i, rule in enumerate(rules):
                if self._matches(rule, item):
                    out.append(dict(item, category=rule["category"], why=rule.get("why"),
                                    rule=i))
                    break
        return out

    @staticmethod
    def group(classified):
        """Failures with the same cause together, the largest group first:
        [{signature, category, why, rule, keyword, message, count, tests, items}]."""
        groups = {}
        for item in classified:
            key = signature(item)
            g = groups.get(key)
            if g is None:
                g = groups[key] = {"signature": key, "category": item.get("category"), "why": item.get("why"),
                                   "rule": item.get("rule"), "keyword": item.get("keyword"),
                                   "message": item.get("message"), "count": 0, "tests": [], "items": []}
            g["count"] += 1
            g["items"].append(item)
            if item.get("test") not in g["tests"]:
                g["tests"].append(item.get("test"))
        return sorted(groups.values(), key=lambda g: (-g["count"], g["signature"]))

    @staticmethod
    def items_from_steps(step_rows):
        """Failed / not-built steps of a run job as triage items. A framework step's failure detail
        (robot_results.failure_detail) makes the item's message and keyword the innermost failed keyword's."""
        items = []
        for row in step_rows:
            result = (row.get("result") or "").upper()
            if result not in TRIAGED_RESULTS:
                continue
            detail = row.get("detail") or {}
            failure = detail.get("failure") or {}
            items.append({"test": row.get("test"), "step": detail.get("label") or row.get("step_no"),
                          "step_text": row.get("step_text"), "step_keyword": row.get("keyword"), "result": result,
                          "locate": row.get("locate"),
                          "message": failure.get("message") or row.get("message"),
                          "keyword": failure.get("keyword") or row.get("keyword"),
                          "chain": failure.get("chain"), "args": failure.get("args"),
                          "log": failure.get("log"), "screenshots": failure.get("screenshots"),
                          "diagnosis": detail.get("diagnosis"),
                          "source_path": row.get("source_path")})
        return items
