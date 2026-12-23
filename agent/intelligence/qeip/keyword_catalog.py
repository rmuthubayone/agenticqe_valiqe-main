"""
Keyword catalog (4.9.1, first part of the Automation Scenario Builder):
the user keywords of the Robot framework, listed by file. The files are read
and the calls resolved by e2e/catalog.py (the one Robot parser, RobotFile, and
its one cache, shared()); this module adds the file / kind / application
classification, the element layer and the Keywords screen's output.

Where from (settings, relative to the repository):
    catalog.resource_dirs   *.resource files: shared keywords (Resources/),
                            each application's pages, flows and application
                            resource (Apps/<app>/...)
    catalog.test_dirs       *.robot files: keywords defined inside a test
                            suite, and every call the tests make

Per keyword: file, application, kind (shared / app / page / flow / test),
arguments (name, default), what it returns (RETURN), documentation, tags,
the keywords it calls, the locator-file elements it uses (Page.element
with Apps/<app>/Pages/Page.locators.json), the keywords that call it, and
the tests that call it - with the values they pass and where each value
comes from in that test (a data column through Get Data, or an earlier
step's result). Each test's user keyword calls, in order, are its flow
(test_flows: the duplicate scenario checker compares scenarios with them).

Calls are resolved as Robot does: a name (or Resource.Name) is looked up
in the calling file and the resource files it imports, directly or
through other resources. A call that matches no user keyword is a library
keyword (Browser, BuiltIn, Libraries/*.py) and is not listed.

Usage:
    cat = KeywordCatalog(paths, settings)
    cat.catalog()     # -> {"files": [...], "apps": [...], "kinds": [...], "errors": [...], ...}
"""

import json
import os
import re
import threading
from pathlib import Path

SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "results", "output"}
KIND_ORDER = ["shared", "app", "flow", "page", "test", "other"]
VARIABLE = re.compile(r"^[$@&%]\{([^}]+)\}$")
EMBEDDED = re.compile(r"\$\{[^}]+\}")
ELEMENT_REF = re.compile(r"^(\w+)\.(\w+)$")


# Robot keyword name normalisation (case, spaces and underscores ignored): e2e/catalog.py's, the one copy
from e2e.catalog import file_kind, norm, shared  # noqa: E402,F401


def _first_line(text):
    return (text or "").strip().split("\n")[0].strip()


def _arg(text):
    name, sep, default = text.partition("=")
    return {"name": name.strip(), "default": default if sep else None, "spec": text}


# ============================================================
# The catalog
# ============================================================

class KeywordCatalog:
    def __init__(self, paths, settings):
        self.paths, self.settings = paths, settings
        self._lock = threading.Lock()

    def dirs(self, key, default):
        value = self.settings.get(key) if self.settings else None
        names = value if isinstance(value, list) and value else default
        return [self.paths.framework / n for n in names]

    def _files(self):
        found = []
        for kind, key, default in (("resource", "catalog.resource_dirs", ["Resources", "Apps"]),
                                   ("test", "catalog.test_dirs", ["Tests", "Apps"])):
            for root in self.dirs(key, default):
                if not root.is_dir():
                    continue
                for folder, subdirs, names in os.walk(root):
                    subdirs[:] = sorted(d for d in subdirs if d not in SKIP_DIRS and not d.startswith("."))
                    found += [Path(folder) / n for n in sorted(names) if file_kind(n) == kind]
        return list(dict.fromkeys(found))

    def _parse(self, cat, path, errors):
        try:
            return cat.file(path)
        except Exception as exc:     # one broken file must not hide the others
            errors.append({"file": self.paths.rel(path), "error": str(exc)})
            return None

    def describe(self, path):
        """(application, kind, area) of a file from where it is."""
        try:
            parts = path.resolve().relative_to(self.paths.framework.resolve()).parts
        except ValueError:
            return None, "other", None
        if file_kind(path) == "test":
            app = parts[1] if parts[0] == "Apps" and len(parts) > 2 else None
            return app, "test", parts[-2] if len(parts) > 2 else None
        if parts[0] == "Apps" and len(parts) >= 3:
            app = parts[1]
            if len(parts) == 3:
                return app, "app", None
            sub = parts[2].lower()
            return app, {"pages": "page", "flows": "flow"}.get(sub, "app"), parts[2]
        if parts[0] == "Resources":
            return None, "shared", parts[1] if len(parts) > 2 else None
        return None, "other", None

    # ---------------- build ----------------

    def catalog(self):
        with self._lock:
            return self._build()

    def _build(self):
        errors = []
        cat = shared(self.paths.framework)       # the one parsed-file cache (and the one call resolution)
        files = {}
        for path in self._files():
            parsed = self._parse(cat, path, errors)
            if parsed is not None:
                files[path.resolve()] = parsed
        rel = self.paths.rel
        keywords, defs, rows = {}, {}, {}
        for path, parsed in files.items():
            app, kind, area = self.describe(path)
            for kw in parsed.keywords:
                kid = f"{rel(path)}::{kw.name}"
                copies = [dict(c) for c in kw.calls]        # the cached rows stay as parsed
                rows.update({id(c): copy for c, copy in zip(kw.calls, copies)})
                keywords[kid] = {
                    "name": kw.name, "line": kw.line, "end_line": kw.end_line, "doc": kw.doc,
                    "args": [_arg(a) for a in kw.arguments], "embedded": EMBEDDED.findall(kw.name),
                    "tags": list(kw.tags), "returns": list(kw.returns), "calls": copies,
                    "id": kid, "file": rel(path), "file_name": path.name, "resource": path.stem, "app": app,
                    "kind": kind, "area": area, "used_in_tests": [], "called_by": [], "elements": []}
                defs.setdefault(path, []).append(kid)
        unresolved_imports = sorted({f"{rel(p)}: {n}" for p, parsed in files.items() for n in parsed.unresolved_imports})

        def kid_of(target):
            return f"{rel(target.file)}::{target.name}"

        locator_cache = {}
        tests_n = 0
        test_flows = []       # each test's user keyword calls, in order (duplicate scenario checker)
        suite_calls = {}      # file -> {fixture: {keyword, args, id}}
        for path, parsed in files.items():
            flows, sources = {}, {}
            for test in parsed.test_defs:
                tests_n += 1
                flows[id(test)] = {"file": rel(path), "test": test.name, "line": test.line, "steps": []}
                test_flows.append(flows[id(test)])
                sources[id(test)] = {}
            # the lookup pass: every call of the file, resolved by e2e/catalog.py's find()
            for what, owner, row, target in cat.calls_in(path, files):
                if what == "keyword":
                    own = keywords[f"{rel(path)}::{owner.name}"]
                    rows[id(row)]["resolved"] = kid_of(target) if target else None
                    if target:
                        keywords[kid_of(target)]["called_by"].append(
                            {"id": own["id"], "name": own["name"], "file": rel(path), "line": row["line"]})
                    for arg in row["args"]:
                        own["elements"] += self._element(path, arg, locator_cache)
                elif what == "test":
                    known = sources[id(owner)]
                    if target:
                        flows[id(owner)]["steps"].append({"id": kid_of(target), "keyword": row["keyword"],
                                                          "line": row["line"]})
                        keywords[kid_of(target)]["used_in_tests"].append({
                            "file": rel(path), "test": owner.name, "line": row["line"], "args": row["args"],
                            "assign": row["assign"], "sources": [known.get(_var(a)) for a in row["args"]]})
                    for var in row["assign"]:
                        name = _var(var)
                        column = cat.data_column(path, row["keyword"], row["args"])
                        if column:
                            known[name] = {"data": column}
                        elif name:
                            known[name] = {"step": row["keyword"], "line": row["line"]}
                else:
                    if target:
                        keywords[kid_of(target)]["used_in_tests"].append({
                            "file": rel(path), "test": None, "where": row["where"], "line": row["line"],
                            "args": row["args"], "assign": [], "sources": [None] * len(row["args"])})
                    suite_calls.setdefault(path, {})[row["where"]] = {
                        "keyword": row["keyword"], "args": row["args"], "id": kid_of(target) if target else None}
            for kid in defs.get(path, []):
                kw = keywords[kid]
                kw["elements"] = list({e["ref"]: e for e in kw["elements"]}.values())

        def reached(kid, seen):
            """Test files that call the keyword directly or through the keywords that call it."""
            if kid in seen:
                return set()
            seen.add(kid)
            found = {u["file"] for u in keywords[kid]["used_in_tests"]}
            for caller in keywords[kid]["called_by"]:
                found |= reached(caller["id"], seen)
            return found

        suites = []
        for path, parsed in files.items():
            if file_kind(path) != "test":
                continue
            suites.append({"file": rel(path), "app": self.describe(path)[0],
                           "imports": [rel(i) for i in parsed.resources if i in files],
                           "tests": [t.name for t in parsed.test_defs], "calls": suite_calls.get(path, {})})

        out_files = []
        for path, parsed in files.items():
            app, kind, area = self.describe(path)
            kws = [keywords[k] for k in defs.get(path, [])]
            for kw in kws:
                kw["doc_first"] = _first_line(kw["doc"])
                kw["tests"] = sorted({u["file"] for u in kw["used_in_tests"]})
                kw["tests_indirect"] = sorted(reached(kw["id"], set()) - set(kw["tests"]))
            out_files.append({"file": rel(path), "name": path.name, "app": app, "kind": kind, "area": area,
                              "doc": _first_line(parsed.doc), "tests": len(parsed.test_defs), "keywords": kws})
        out_files.sort(key=lambda f: (f["app"] or "", KIND_ORDER.index(f["kind"]), f["name"].lower()))
        listed = [f for f in out_files if f["keywords"]]
        return {
            "files": listed,
            "apps": sorted({f["app"] for f in listed if f["app"]}),
            "kinds": [k for k in KIND_ORDER if any(f["kind"] == k for f in listed)],
            "counts": {"files": len(listed), "keywords": sum(len(f["keywords"]) for f in listed),
                       "test_files": sum(1 for f in out_files if f["kind"] == "test"), "tests": tests_n},
            "dirs": {"resources": [rel(d) for d in self.dirs("catalog.resource_dirs", ["Resources", "Apps"])],
                     "tests": [rel(d) for d in self.dirs("catalog.test_dirs", ["Tests", "Apps"])]},
            "errors": errors, "unresolved_imports": unresolved_imports,
            "test_flows": test_flows, "suites": suites,
        }

    def _element(self, path, arg, cache):
        """Page.element when Page.locators.json (next to the page resource) has that element."""
        m = ELEMENT_REF.match(arg)
        if not m:
            return []
        page, element = m.groups()
        for folder in (path.parent, path.parent / "Pages", path.parent.parent / "Pages"):
            file = folder / f"{page}.locators.json"
            if file not in cache:
                try:
                    cache[file] = json.loads(file.read_text(encoding="utf-8")) if file.exists() else None
                except ValueError:
                    cache[file] = None
            data = cache[file]
            if isinstance(data, dict) and isinstance(data.get(element), dict):
                e = data[element]
                return [{"ref": arg, "name": e.get("name"), "role": e.get("role"), "primary": e.get("primary"),
                         "file": self.paths.rel(file)}]
        return []


def _var(text):
    m = VARIABLE.match((text or "").strip().rstrip("= "))
    return m.group(1).strip().lower().replace(" ", "_") if m else None
