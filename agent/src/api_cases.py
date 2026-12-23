"""
API test cases: the format both layers of the API test generation share
(api_requirements.py writes them, api_test_generator.py reads them), its
checks, and the OpenAPI index the checks use.

A case (one JSON file; <name>.data.json beside it holds data rows):

    {"name": "API-21 Re-submitting with the same key returns the same application",
     "objective": "...", "type": "API", "process": "...", "priority": "P1",
     "preconditions": ["..."], "expected_results": ["..."],
     "steps": [
        {"step": 1, "description": "Submit the online application.",
         "waitSeconds": 0,                                              (optional)
         "request": {"method": "POST", "path": "/applications",
                     "headers": {"Idempotency-Key": "{{uuid:app1}}"}, "body": {...}},
         "poll": {"until": {"status": "SETTLED"}, "timeoutSeconds": 60},  (optional)
         "expect": {"status": 202 | [200, 202],
                    "body": {"applicationReference": {"$regex": "^APP-"}},
                    "bodyExcludes": ["123-45-6789"]},
         "save": {"appRef": "applicationReference"}}]}

Values ({{name}}, {{uuid:x}}), response paths and matchers: see
script_support/api/api_support.py.

Checks (problems): the shape; every {{name}} known (the environment file, a
data column, or saved by an earlier step); response paths and matchers that
can be read; and, with an OpenAPI document, every request's method and path
(an error when the API has no such operation), its status codes, body fields
and required headers (warnings: a negative test may send what the API refuses).

Usage:
    python api_cases.py --check DIR|FILE [--openapi openapi.json] [--environment environment.json]
    python api_cases.py --operations openapi.json [--base-path /api/v1]     the summary the AI reads
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent / "script_support" / "api"))
from name_words import finer_time  # noqa: E402
from api_support import MATCHERS, PLACEHOLDER, ApiError, path_tokens  # noqa: E402


# ============================================================
# Settings
# ============================================================

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
STEP_KEYS = {"step", "description", "request", "expect", "save", "poll", "waitSeconds"}
CASE_KEYS = {"name", "objective", "type", "process", "priority", "preconditions", "steps", "expected_results",
             "environment", "requirement", "source", "status", "problems", "data"}
DATA_SUFFIX = ".data.json"
SKIP_FILES = {"environment.json", "report.json", "cases_report.json"}
ERROR, WARNING = "error", "warning"


# ============================================================
# Reading cases
# ============================================================

def is_case(data):
    return isinstance(data, dict) and isinstance(data.get("steps"), list) and any(
        isinstance(s, dict) and isinstance(s.get("request"), dict) for s in data["steps"])


def keep_copy(folder):
    """A folder about to be replaced, moved aside to <its parent>/.agent/removed/<name>-<date and time> (as the web
    publish keeps what it removes), so a reviewed case or a hand edit is never lost. The new place, or None when the
    folder does not exist."""

    import shutil
    import time
    folder = Path(folder)
    if not folder.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = folder.parent / ".agent" / "removed" / f"{folder.name}-{stamp}"
    if target.exists():                       # the same second: a finer time tells it apart
        target = target.with_name(f"{folder.name}-{finer_time()}")
    from publish_data import aside
    shutil.move(str(folder), str(aside(target.parent, target.name)))       # out of git (NEW-320)
    return target


REVIEWED = "REVIEWED"


def mark_reviewed(where, reviewed=True):
    """Mark the case file(s) under where (a file or a folder) as checked by a person, or take the mark off again.
    A reviewed case ("status": "REVIEWED") is kept when api_requirements --replace writes the cases again, unless
    --replace-reviewed is given. Unmarked, a case goes back to READY (NEEDS_REVIEW when it carries problems).
    The files changed, as paths."""

    changed = []
    for path in find_cases(where):
        data = json.loads(path.read_text(encoding="utf-8"))
        status = REVIEWED if reviewed else ("NEEDS_REVIEW" if data.get("problems") else "READY")
        if data.get("status") != status:
            data["status"] = status
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            changed.append(path)
    return changed


def find_cases(where):
    """Case files under where (a folder, searched recursively, or one file), sorted."""

    where = Path(where)
    files = [where] if where.is_file() else sorted(where.rglob("*.json"))
    out = []
    for path in files:
        if path.name.endswith(DATA_SUFFIX) or path.name in SKIP_FILES:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if is_case(data):
            out.append(path)
    return out


def load_case(path):
    """The case with "_file" and "_rows" (its data rows, [] without a data file)."""

    path = Path(path)
    case = json.loads(path.read_text(encoding="utf-8"))
    data_file = path.with_name(path.stem + DATA_SUFFIX)
    rows = []
    if data_file.exists():
        loaded = json.loads(data_file.read_text(encoding="utf-8"))
        rows = loaded.get("Data") if isinstance(loaded, dict) else loaded
    elif isinstance(case.get("data"), list):
        rows = case["data"]
    case["_file"] = str(path)
    case["_rows"] = [r for r in rows or [] if isinstance(r, dict)]
    return case


def load_environment(path):
    if not path or not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not str(k).startswith("//")}


def placeholders(value):
    """Every {{name}} in value (dict keys and values, lists, text)."""

    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            found += placeholders(k) + placeholders(v)
    elif isinstance(value, list):
        for v in value:
            found += placeholders(v)
    elif isinstance(value, str):
        found += [m.group(1).strip() for m in PLACEHOLDER.finditer(value)]
    return found


# ============================================================
# OpenAPI index
# ============================================================

class OpenApi:
    """The operations of an OpenAPI 3 document: lookup by method and path, and a short summary."""

    def __init__(self, spec, base_path=""):
        self.spec = spec
        self.base_path = "/" + base_path.strip("/") if base_path and base_path.strip("/") else ""
        self.operations = []
        for template, item in (spec.get("paths") or {}).items():
            shared = item.get("parameters") or []
            for method, op in item.items():
                if method.upper() not in METHODS or not isinstance(op, dict):
                    continue
                pattern = "^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template)) + "/?$"
                self.operations.append({"method": method.upper(), "path": template, "regex": re.compile(pattern),
                                        "op": op, "parameters": [self.deref(p) for p in shared + (op.get("parameters") or [])]})

    @classmethod
    def load(cls, path, base_url=""):
        spec = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(spec, urlparse(base_url).path if base_url else "")

    def deref(self, node, depth=0):
        while isinstance(node, dict) and "$ref" in node and depth < 20:
            target = self.spec
            for part in node["$ref"].lstrip("#/").split("/"):
                target = (target or {}).get(part.replace("~1", "/").replace("~0", "~"))
            node, depth = target or {}, depth + 1
        return node

    def find(self, method, path):
        """(operation or None, the methods this path has): path as a case writes it (placeholders allowed)."""

        concrete = PLACEHOLDER.sub("x", path.split("?")[0])
        if re.match(r"https?://", concrete):
            concrete = urlparse(concrete).path
        candidates = [concrete] if concrete.startswith(self.base_path or "\0") else [self.base_path + concrete, concrete]
        methods = set()
        for op in self.operations:
            if any(op["regex"].match(c) for c in candidates):
                methods.add(op["method"])
                if op["method"] == method.upper():
                    return op, methods
        return None, methods

    def body_schema(self, op):
        content = (self.deref(op["op"].get("requestBody")) or {}).get("content") or {}
        schema = self.deref((content.get("application/json") or {}).get("schema") or {})
        return self._merged(schema)

    def _merged(self, schema, depth=0):
        """{properties, required} of a schema, allOf / anyOf parts merged (one level of nesting is enough here)."""

        schema = self.deref(schema)
        properties, required = dict(schema.get("properties") or {}), list(schema.get("required") or [])
        for key in ("allOf", "anyOf", "oneOf"):
            for part in schema.get(key) or []:
                if depth < 5:
                    sub = self._merged(part, depth + 1)
                    properties.update(sub["properties"])
                    if key == "allOf":
                        required += sub["required"]
        return {"properties": properties, "required": required}

    def statuses(self, op):
        return sorted(str(code) for code in (op["op"].get("responses") or {}))

    def summary(self):
        """One line per operation: what the AI is given to choose requests from."""

        lines = []
        for op in self.operations:
            path = op["path"][len(self.base_path):] if self.base_path and op["path"].startswith(self.base_path) else op["path"]
            body = self.body_schema(op)
            fields = [name + ("*" if name in body["required"] else "") for name in body["properties"]]
            headers = [p["name"] + ("*" if p.get("required") else "") for p in op["parameters"]
                       if p.get("in") == "header" and not p["name"].lower().startswith("x-correlation")]
            query = [p["name"] + ("*" if p.get("required") else "") for p in op["parameters"] if p.get("in") == "query"]
            secured = bool(op["op"].get("security", self.spec.get("security")))
            parts = [f"{op['method']} {path}", str(op["op"].get("summary") or "").strip()]
            if query:
                parts.append("query: " + ", ".join(query))
            if headers:
                parts.append("headers: " + ", ".join(headers))
            if fields:
                parts.append("body: " + ", ".join(fields))
            parts.append("responses: " + ", ".join(self.statuses(op)))
            if secured:
                parts.append("auth")
            lines.append(" | ".join(p for p in parts if p))
        return "\n".join(lines)


# ============================================================
# Checks
# ============================================================

def _problem(level, message, step=None):
    return {"level": level, "step": step, "message": message}


def _check_paths(mapping, where, step, problems, matcher_values=True):
    for path, expected in (mapping or {}).items():
        if path in MATCHERS:
            continue
        try:
            path_tokens(PLACEHOLDER.sub("x", str(path)))
        except ApiError as error:
            problems.append(_problem(ERROR, f"{where}: {error}", step))
        if matcher_values and isinstance(expected, dict):
            unknown = [k for k in expected if str(k).startswith("$") and k not in MATCHERS]
            if unknown:
                problems.append(_problem(ERROR, f"{where} {path}: unknown matcher {', '.join(unknown)} "
                                                f"(known: {', '.join(MATCHERS)})", step))


def carried_names(case, environment=None):
    """The names the test case itself carries: the environment file's, its data columns and what its steps save
    (NEW-17: a value the case carries is used first; only a name outside this set may come from the portal
    environment's credentials)."""

    names = set(environment or {}) | {c for row in case.get("_rows") or case.get("data") or [] for c in row}
    for step in case.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("save"), dict):
            names |= set(step["save"])
    return names


# A {{name}} nothing gives a value: where a value may come from, both places of the environment named (NEW-268).
NOT_FOUND = ("is not in the environment file, a data column or saved by an earlier step, nor in the "
             "environment's test data or its credentials (Administration > Applications & environments: test data "
             "for plain values, credentials for secrets)")


def check_case(case, environment=None, openapi=None, fallback=()):
    """The case's problems: [{"level": "error"|"warning", "step": n|None, "message"}]. fallback: names the portal
    environment's credentials supply (NEW-17), known like a name of the environment."""

    problems = []
    if not str(case.get("name") or "").strip():
        problems.append(_problem(ERROR, "the case has no name"))
    steps = case.get("steps")
    if not isinstance(steps, list) or not steps:
        return problems + [_problem(ERROR, "the case has no steps")]
    known = set(environment or {}) | {c for row in case.get("_rows") or case.get("data") or [] for c in row}
    known |= set(fallback)
    for row in case.get("_rows") or case.get("data") or []:
        for name in placeholders(row):
            if name not in known and not name.startswith("uuid:"):
                problems.append(_problem(ERROR, f"data row uses {{{{{name}}}}}, which " + NOT_FOUND))
    for index, step in enumerate(steps, 1):
        number = step.get("step", index) if isinstance(step, dict) else index
        if not isinstance(step, dict):
            problems.append(_problem(ERROR, "a step is not an object", number))
            continue
        extra = set(step) - STEP_KEYS
        if extra:
            problems.append(_problem(WARNING, f"unknown step fields {', '.join(sorted(extra))} (ignored)", number))
        request = step.get("request") or {}
        method = str(request.get("method") or "").upper()
        path = request.get("path")
        if method not in METHODS:
            problems.append(_problem(ERROR, f"request method {request.get('method')!r} is not one of {', '.join(METHODS)}", number))
        if not isinstance(path, str) or not path.strip():
            problems.append(_problem(ERROR, "the request has no path", number))
            path = ""
        expect = step.get("expect") or {}
        status = expect.get("status")
        codes = status if isinstance(status, list) else [status]
        if status is None or not all(isinstance(c, int) and 100 <= c <= 599 or isinstance(c, str)
                                     and PLACEHOLDER.fullmatch(c.strip()) for c in codes):
            problems.append(_problem(ERROR, f"expect.status {status!r} is not an HTTP status (or a list of them)", number))
        _check_paths(expect.get("body"), "expect.body", number, problems)
        _check_paths(step.get("save"), "save", number, problems, matcher_values=False)
        poll = step.get("poll")
        if poll is not None:
            if not isinstance(poll, dict) or not isinstance(poll.get("until"), dict) or not poll["until"]:
                problems.append(_problem(ERROR, "poll needs until (response paths and values)", number))
            else:
                _check_paths(poll["until"], "poll.until", number, problems)
        for name in placeholders([request, expect, poll, step.get("save")]):
            if not name.startswith("uuid:") and name not in known:
                problems.append(_problem(ERROR, f"{{{{{name}}}}} " + NOT_FOUND, number))
        known |= set((step.get("save") or {}).keys())
        if openapi is not None and method in METHODS and path:
            _check_operation(openapi, method, path, request, codes, number, problems)
    return problems


def _check_operation(openapi, method, path, request, codes, number, problems):
    op, methods = openapi.find(method, path)
    if op is None:
        problems.append(_problem(ERROR, f"NO_MATCH: the API has no {method} {path}"
                                        + (f" (this path has {', '.join(sorted(methods))})" if methods else ""), number))
        return
    documented = openapi.statuses(op)
    for code in codes:
        if isinstance(code, int) and not isinstance(code, bool) and str(code) not in documented and "default" not in documented \
                and f"{str(code)[0]}XX" not in documented:
            problems.append(_problem(WARNING, f"{method} {op['path']} does not document status {code} "
                                              f"(documented: {', '.join(documented)})", number))
    body = request.get("body")
    schema = openapi.body_schema(op)
    if isinstance(body, dict) and schema["properties"]:
        unknown = [k for k in body if k not in schema["properties"] and "{{" not in str(k)]
        if unknown:
            problems.append(_problem(WARNING, f"body fields the API does not list: {', '.join(unknown)}", number))
        missing = [k for k in schema["required"] if k not in body]
        if missing:
            problems.append(_problem(WARNING, f"required body fields left out: {', '.join(missing)} "
                                              "(fine for a negative test)", number))
    headers = {k.lower() for k in (request.get("headers") or {})}
    for p in op["parameters"]:
        if p.get("in") == "header" and p.get("required") and p["name"].lower() not in headers:
            problems.append(_problem(WARNING, f"required header {p['name']} left out", number))


def errors(problems):
    return [p for p in problems if p["level"] == ERROR]


def describe(problem):
    where = f"step {problem['step']}: " if problem.get("step") is not None else ""
    return f"{problem['level']}: {where}{problem['message']}"


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Check API test cases, or list an OpenAPI document's operations.")
    parser.add_argument("--check", help="a case file or a folder of cases")
    parser.add_argument("--openapi", help="the API's OpenAPI document (JSON)")
    parser.add_argument("--environment", help="the environment file (named values, baseUrl)")
    parser.add_argument("--base-path", default=None, help="the API's base path (default: the baseUrl's path)")
    parser.add_argument("--operations", help="print the summary of this OpenAPI document")
    parser.add_argument("--mark-reviewed", help="mark this case file or folder of cases as reviewed (kept by --replace)")
    parser.add_argument("--unmark-reviewed", help="take the reviewed mark off this case file or folder of cases")
    args = parser.parse_args(argv)
    for where, on in ((args.mark_reviewed, True), (args.unmark_reviewed, False)):
        if where:
            if not Path(where).exists():
                parser.error(f"{where} does not exist")
            changed = mark_reviewed(where, on)
            print(f"{len(changed)} cases {'marked reviewed' if on else 'unmarked'}")
            return 0
    environment = load_environment(args.environment)
    base = args.base_path if args.base_path is not None else urlparse(str(environment.get("baseUrl") or "")).path
    if args.operations:
        print(OpenApi(json.loads(Path(args.operations).read_text(encoding="utf-8")), base).summary())
        return 0
    if not args.check:
        parser.error("--check or --operations")
    openapi = OpenApi(json.loads(Path(args.openapi).read_text(encoding="utf-8")), base) if args.openapi else None
    failed = 0
    for path in find_cases(args.check):
        case = load_case(path)
        found = check_case(case, environment, openapi)
        if errors(found):
            failed += 1
        print(f"{'FAIL' if errors(found) else 'ok  '} {path.name}: {len(errors(found))} errors, "
              f"{len(found) - len(errors(found))} warnings")
        for problem in found:
            print("      " + describe(problem))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
