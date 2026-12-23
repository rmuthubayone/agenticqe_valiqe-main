"""What a framework's tests and keywords read and write: a static walk of its Robot files.

A test or keyword is followed into every user keyword it calls (through its imports: the resources the file imports,
and theirs), and the BuiltIn keywords that run another keyword (Run Keyword If Test Failed, Wait Until Keyword
Succeeds...). Along the way, through the framework's data keywords ("keywords" of its family's map,
e2e/framework_maps/robot.json, or of its own entry in frameworks.json; the names below are the family's):
    reads       Get Data    <column>     the data columns the step's data sheet needs (names: the variable
                                         ${x}=    Get Data    <column> keeps it in)
    writes      Set Data    <column>     the columns the step produces (Set Data needs them in the sheet)
    secrets     Get Secret  <name>       the secrets it needs (environment variable or the framework's .env)
    dynamic     a Get Data / Set Data whose column is a ${variable}: not known before the run. A keyword's argument
                is the value its call gives (Use Payment    Use Gift Card: Get Data ${column} reads Use Gift Card)
    initializes whether Initialize (the test data) is called, by a suite setup or a keyword
Library keywords (Python) are not followed: what they read is not known here.

A test's components are the statements of its body, one per line (a FOR / IF / TRY block is one), numbered from 1:
what a scenario can take out of a test on its own (a keyword call), or leave out of it ("skip").

Usage:
    cat = Catalog(framework_root)          # or shared(framework_root): kept between calls while its files are unchanged
    cat.test_usage(suite_file, ["Test name"]); cat.keyword_usage(keyword_def); cat.locate("Open Order")
    cat.components(suite_file, "Test name")
"""
import ast
import fnmatch
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

# Robot Framework's parser is imported where a Robot file is read (RobotFile, statement_text), never at import: a
# project of Playwright frameworks only needs no robot package (Usage, norm and the rest work without it)

# folders that hold no framework keywords
SKIP_DIRS = {".venv", "venv", "results", "node_modules", "__pycache__", "evidence", "browser", "output", "outputs",
             "tools", "robocop_formatters"}

# BuiltIn keywords that run another keyword: the position of that keyword in their arguments
RUNNERS = {
    "runkeyword": 0, "runkeywordandignoreerror": 0, "runkeywordandreturnstatus": 0, "runkeywordandcontinueonfailure": 0,
    "runkeywordandwarnonfailure": 0, "runkeywordandreturn": 0, "runkeywordiftestfailed": 0,
    "runkeywordiftestpassed": 0, "runkeywordiftimeoutoccurred": 0, "runkeywordifalltestspassed": 0,
    "runkeywordifanytestsfailed": 0, "runkeywordandexpecterror": 1, "runkeywordif": 1, "runkeywordunless": 1,
    "runkeywordandreturnif": 1, "repeatkeyword": 1, "waituntilkeywordsucceeds": 2,
}
FIXTURES = ("Setup", "Teardown", "SuiteSetup", "SuiteTeardown", "TestSetup", "TestTeardown")
# the statements of a test's body that are not its components
NOT_COMPONENTS = {"Documentation", "Tags", "Setup", "Teardown", "Timeout", "Template", "EmptyLine", "Comment", "Error"}
VARIABLE = re.compile(r"[$@&%]\{([^{}]+)\}")


def norm(name):
    """A keyword name as Robot compares them (robot.utils.normalize with ignore "_"): spaces and "_" out, case
    folded."""
    return "".join(str(name).split()).casefold().replace("_", "")


FAMILY = "robot"            # the family whose files this module reads: e2e/framework_maps/robot.json


def file_names():
    """The name patterns of the files this module reads (its family map's "detect" file patterns)."""
    from e2e import families
    return tuple(p.lower() for p in families.file_patterns(families.family(FAMILY)["detect"]))


def file_kind(path):
    """"test" (a suite) or "resource" for a file of this family, from its map's "detect" "file_kinds"; None for any other
    (so no caller names a file ending)."""
    from e2e import families
    name = Path(path).name.lower()
    kinds = families.family(FAMILY)["detect"].get("file_kinds") or {}
    return next((kind for kind, pattern in kinds.items() if fnmatch.fnmatchcase(name, pattern.lower())), None)


def reads(path, patterns=None):
    """True for a file this module reads (a suite or resource of its family), so a caller names no file ending."""
    name = Path(path).name.lower()
    return any(fnmatch.fnmatchcase(name, p) for p in (patterns or file_names()))


def data_keywords(keywords=None):
    """The data library's keywords as compared: {"read", "write", "secret", "initialize": normalized name,
    "prefixes": (library prefixes a call may carry)}, from a framework's keywords (its family's map, with its own
    over them); none given: the family's."""
    if keywords is None:
        from e2e import families
        keywords = families.family(FAMILY)["keywords"]
    found = {k: norm(keywords[k]) for k in ("read", "write", "secret", "initialize") if keywords.get(k)}
    resource = Path(keywords.get("data_resource") or "").stem
    found["prefixes"] = ("builtin.",) + ((norm(resource) + ".",) if resource else ())
    return found


def builtin(name, names=None):
    """The name without a BuiltIn. prefix or the data library's (Data.), normalized."""
    n = norm(name)
    for prefix in (names or data_keywords())["prefixes"]:
        if n.startswith(prefix):
            return n[len(prefix):]
    return n


@dataclass
class KeywordDef:
    name: str
    file: Path
    node: object = field(repr=False)
    arguments: list = field(default_factory=list)
    line: int = 0
    end_line: int = 0
    doc: str = ""
    tags: list = field(default_factory=list)
    returns: list = field(default_factory=list)     # what its RETURN statements give
    calls: list = field(default_factory=list)       # call_rows of its body

    @property
    def embedded(self):
        return "${" in self.name


@dataclass
class TestDef:
    name: str
    line: int
    node: object = field(repr=False)
    calls: list = field(default_factory=list)       # call_rows of its body


@dataclass
class Usage:
    reads: dict = field(default_factory=dict)       # column -> where (keyword names)
    writes: dict = field(default_factory=dict)
    secrets: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)       # column -> the variable a read keeps its value in
    dynamic: list = field(default_factory=list)     # "Get Data ${x} in <keyword>"
    partial: list = field(default_factory=list)     # reads not all listed: "<file>: the data row used whole"
    unresolved: set = field(default_factory=set)    # calls to keywords not found in the files (library keywords)
    initializes: bool = False

    def merge(self, other):
        for mine, theirs in ((self.reads, other.reads), (self.writes, other.writes), (self.secrets, other.secrets),
                             (self.names, other.names)):
            for key, where in theirs.items():
                mine.setdefault(key, where)
        self.dynamic += [d for d in other.dynamic if d not in self.dynamic]
        self.partial += [d for d in other.partial if d not in self.partial]
        self.unresolved |= other.unresolved
        self.initializes = self.initializes or other.initializes
        return self


def call_rows(body):
    """The keyword calls of a body in order, also inside IF / FOR / WHILE / TRY / GROUP blocks: [{keyword, args,
    assign, line}]."""
    out = []
    for node in body or []:
        if type(node).__name__ == "KeywordCall":
            out.append({"keyword": node.keyword, "args": list(node.args),
                        "assign": [a.rstrip("= ") for a in node.assign], "line": node.lineno})
        for attr in ("body", "orelse", "next", "handlers"):
            child = getattr(node, attr, None)
            if child is not None:
                out += call_rows(child if isinstance(child, list) else [child])
    return out


def _returns(body):
    out = []
    for node in body or []:
        if type(node).__name__ in ("ReturnStatement", "Return"):
            out.extend(node.values)
        for attr in ("body", "orelse", "next", "handlers"):
            child = getattr(node, attr, None)
            if child is not None:
                out += _returns(child if isinstance(child, list) else [child])
    return out


def _setting(body, kind):
    return next((n for n in body or [] if type(n).__name__ == kind), None)


class RobotFile:
    """One parsed .robot / .resource file (the one Robot parser of the portal: the Keywords catalog reads it too): its
    keywords (with line, documentation, tags, returns and call rows), tests, imports and suite fixtures."""

    def __init__(self, path, root=None):
        self.path = Path(path)
        from robot.api.parsing import get_model, get_resource_model
        parse = get_resource_model if file_kind(self.path) == "resource" else get_model
        self.model = parse(str(self.path), data_only=True)
        self.keywords, self.tests, self.resources, self.fixtures = [], {}, [], []
        self.test_defs = []         # every test in file order (a repeated name is listed again; self.tests keeps the last)
        self.imports = []           # the names its Resource imports give
        self.unresolved_imports = []    # of those, the names that are no file (nor under the framework folder, root)
        self.suite_calls = []       # the keywords its suite / test fixtures call: {keyword, args, assign, line, where}
        self.doc = None             # the suite / resource documentation
        self.variables = []
        self.missing = []           # resources it imports that are no file (yet)
        for section in self.model.sections:
            for node in section.body:
                kind = type(node).__name__
                if kind == "Keyword":
                    args = []
                    for item in ast.walk(node):
                        if type(item).__name__ == "Arguments":
                            args = list(item.values)
                            break
                    doc, tags = _setting(node.body, "Documentation"), _setting(node.body, "Tags")
                    self.keywords.append(KeywordDef(node.name, self.path, node, args, node.lineno, node.end_lineno,
                                                    doc.value if doc else "", list(tags.values) if tags else [],
                                                    _returns(node.body), call_rows(node.body)))
                elif kind == "TestCase":
                    self.tests[node.name] = node
                    self.test_defs.append(TestDef(node.name, node.lineno, node, call_rows(node.body)))
                elif kind == "ResourceImport" and node.name:
                    self.imports.append(node.name)
                    resolved = resolve_import(node.name, self.path.parent, root)
                    if resolved:
                        self.resources.append(resolved)
                    else:
                        self.unresolved_imports.append(node.name)
                        if import_path(node.name, self.path.parent) is not None:
                            self.missing.append(import_path(node.name, self.path.parent))   # Catalog.fresh
                elif kind in ("SuiteSetup", "SuiteTeardown", "TestSetup", "TestTeardown"):
                    self.fixtures.append(node)
                    if node.name:
                        self.suite_calls.append({"keyword": node.name, "args": list(node.args), "assign": [],
                                                 "line": node.lineno, "where": kind})
                elif kind == "Documentation":
                    self.doc = node.value
                elif kind == "Variable" and node.name:
                    self.variables.append(node.name)


def components(test):
    """The components of a test (its model node), in order: number n is components(test)[n - 1]. The same in a model
    parsed with or without data_only (comments and empty lines are no components)."""
    return [node for node in test.body if type(node).__name__ not in NOT_COMPONENTS]


def statement_text(node):
    """A component as one line: "${x}=    Keyword    arg", "FOR    ${i}    IN    a    b ... END"."""
    from robot.api.parsing import Token
    statement = node if hasattr(node, "tokens") else node.header
    skip = (Token.SEPARATOR, Token.EOL, Token.CONTINUATION, Token.COMMENT)
    text = "    ".join(t.value for t in statement.tokens if t.type not in skip)
    return text if hasattr(node, "tokens") else text + "    ...    END"


def var_key(name):
    """A variable's name as Robot compares them: ${Order_No} and ${order no} are one."""
    match = VARIABLE.fullmatch(name.strip().rstrip("=").strip())
    return norm(match.group(1) if match else name)


def import_path(name, base):
    """The path a Resource / Variables / Library import names, relative to the importing file's folder (Robot's
    rule), with ${CURDIR} and ${/}, whether or not a file is there; None when a ${variable} is left in it."""
    value = name.replace("${CURDIR}", str(base)).replace("${/}", "/").replace("\\", "/")
    if "${" in value:
        return None
    candidate = Path(value)
    return candidate if candidate.is_absolute() else Path(base) / candidate


def resolve_import(name, base, root=None):
    """The file a Resource / Variables / Library import names (import_path); None when it is no existing file (a
    library by name, a pythonpath resource). root: the framework folder, tried too for a relative name (its resources
    are imported from it by files in any folder)."""
    candidate = import_path(name, base)
    if candidate is not None and candidate.is_file():
        return candidate.resolve()
    if root is not None and candidate is not None and not Path(name).is_absolute():
        under = import_path(name, root)
        return under.resolve() if under.is_file() else None
    return None


_SHARED = {}
_SHARED_LOCK = threading.Lock()


def shared(root, ignore=(), keywords=None):
    """A catalog kept between calls (the builder's Data flow and plans ask again after every change): the same one
    while none of the files it read has changed, else a new one, read again."""
    key = (str(root), tuple(ignore or ()), json.dumps(keywords or {}, sort_keys=True))
    with _SHARED_LOCK:
        cat = _SHARED.get(key)
        if cat is None or not cat.fresh():
            cat = _SHARED[key] = Catalog(root, ignore, keywords)
        else:
            cat._all = None                 # the file list is walked again: files added since are listed
        return cat


class Catalog:
    def __init__(self, root, ignore=(), keywords=None):
        """ignore: file names or patterns (Data.resource, Tests/Archive/*) whose tests and keywords are not listed
        (keyword_names, tests); they are still read to follow the calls into them. Case is ignored.
        keywords: the framework's data keywords (Framework.keywords); none: its family's."""
        self.root = Path(root).resolve()
        self.names = data_keywords(keywords)
        self.ignore = [i.replace("\\", "/").lower() for i in ignore]
        self._files = {}
        self._all = None
        # remembered: a path's real path (resolving one is a disk call on Windows), the files each file brings into
        # scope, the keywords of a scope by name, and what each file was when read (fresh)
        self._real = {}
        self._scopes = {}
        self._indexes = {}
        self._stamps = {}

    def real(self, path):
        hit = self._real.get(path)
        if hit is None:
            hit = self._real[path] = Path(path).resolve()
        return hit

    def ignored(self, path):
        rel = self.real(path).relative_to(self.root).as_posix().lower()
        name = rel.rsplit("/", 1)[-1]
        return any(fnmatch.fnmatchcase(name, p) or fnmatch.fnmatchcase(rel, p) or rel.startswith(p.rstrip("/") + "/")
                   for p in self.ignore)

    # ---------------- files ----------------

    def file(self, path):
        path = self.real(path)
        found = self._files.get(path)
        if found is None:
            before = path.stat() if path.is_file() else None
            found = self._files[path] = RobotFile(path, self.root)
            if before is not None:
                self._stamps[path] = (before.st_mtime_ns, before.st_size)
        return found

    def fresh(self):
        """True while every file read is as it was, and no import that named no file names one now."""
        for path, stamp in list(self._stamps.items()):
            try:
                stat = path.stat()
            except OSError:
                return False
            if (stat.st_mtime_ns, stat.st_size) != stamp:
                return False
        return not any(p.is_file() for rf in list(self._files.values()) for p in rf.missing)

    def robot_files(self):
        """Every .robot and .resource file of the framework (Results, .venv, hidden folders... left out)."""
        if self._all is None:
            found = []
            stack = [self.root]
            patterns = file_names()
            while stack:
                folder = stack.pop()
                for entry in sorted(folder.iterdir()):
                    if entry.is_dir():
                        if not entry.name.startswith(".") and entry.name.lower() not in SKIP_DIRS:
                            stack.append(entry)
                    elif reads(entry, patterns):
                        found.append(entry.resolve())
            self._all = sorted(found)
        return self._all

    def scope(self, path):
        """The file and every resource it imports, transitively, in import order (the file first)."""
        start = self.real(path)
        known = self._scopes.get(start)
        if known is None:
            order, seen, queue = [], set(), [start]
            while queue:
                current = queue.pop(0)
                if current in seen or not current.is_file():
                    continue
                seen.add(current)
                order.append(current)
                queue.extend(self.file(current).resources)
            known = self._scopes[start] = tuple(order)
        return list(known)

    # ---------------- keywords ----------------

    def keywords_in(self, files):
        for f in files:
            yield from self.file(f).keywords

    def _index(self, files):
        """The keywords of files by normalized name ({name: (position, keyword)}, the first that defines it) and
        those with embedded arguments, in order."""
        key = tuple(files)
        index = self._indexes.get(key)
        if index is None:
            names, embedded = {}, []
            for position, kw in enumerate(self.keywords_in(key)):
                if kw.embedded:
                    embedded.append(kw)
                else:
                    names.setdefault(norm(kw.name), (position, kw))
            index = self._indexes[key] = (names, embedded)
        return index

    def find(self, name, files):
        """The user keyword a call names, in files (the first that defines it), or None. A Resource.Keyword prefix
        and embedded arguments are understood."""
        candidates = [name]
        parts = name.split(".")
        candidates += [".".join(parts[i:]) for i in range(1, len(parts))]
        names, embedded = self._index(files)
        hits = [names[w] for w in {norm(c) for c in candidates} if w in names]
        if hits:
            return min(hits, key=lambda hit: hit[0])[1]
        for kw in embedded:
            pattern = embedded_pattern(kw.name)
            if any(pattern.fullmatch(" ".join(c.split())) for c in candidates):
                return kw
        return None

    def locate(self, name, preferred=()):
        """The definitions of a keyword anywhere in the framework: those in preferred files first."""
        preferred = [self.real(p) for p in preferred]
        found = []
        for f in preferred + [f for f in self.robot_files() if f not in preferred]:
            if file_kind(f) == "test" and f not in preferred:
                continue  # keywords of a test file are not importable
            kw = self.find(name, [f])
            if kw and kw not in found:
                found.append(kw)
        return found

    def keyword_names(self):
        """The keywords to list (the Library): every resource's, but those of ignored files."""
        return [(kw.name, kw.file) for f in self.robot_files() if file_kind(f) == "resource"
                and not self.ignored(f) for kw in self.file(f).keywords]

    def tests(self):
        return [(f, list(self.file(f).tests)) for f in self.robot_files()
                if file_kind(f) == "test" and not self.ignored(f) and self.file(f).tests]

    # ---------------- who calls what ----------------

    def calls_in(self, path, within):
        """The lookup pass over one file's calls, each resolved by find() (the one call resolution) among the files
        of `within` that the file sees: (what, owner, row, keyword or None). what: "keyword" (owner: its KeywordDef),
        "test" (owner: its TestDef) or "suite" (owner: the call row: a suite or test fixture), in that order."""
        rf = self.file(path)
        seen = [p for p in self.scope(path) if p in within]
        for kw in rf.keywords:
            for row in kw.calls:
                yield "keyword", kw, row, self.find(row["keyword"], seen)
        for test in rf.test_defs:
            for row in test.calls:
                yield "test", test, row, self.find(row["keyword"], seen)
        for row in rf.suite_calls:
            yield "suite", row, row, self.find(row["keyword"], seen)

    def data_column(self, path, name, args):
        """The data column a call's value IS: the data keyword itself, or a keyword whose one RETURN gives exactly what
        its data read gave. A keyword that reads a column but returns something else is not one: None."""
        try:
            return self._returned_read(name, list(args), self.scope(path), 0)
        except Exception:                      # a file the walk cannot read: the step is named instead
            return None

    def _returned_read(self, name, args, files, depth):
        if builtin(name, self.names) == self.names.get("read"):
            column = args[0] if args else None
            return column if column and not re.search(r"[$@&%]\{", column) else None
        kw = self.find(name, files) if depth < 4 else None
        if kw is None:
            return None
        bound = bind(kw, args)
        assigned, returned = {}, []
        for item in ast.walk(kw.node):
            kind = type(item).__name__
            if kind == "KeywordCall" and item.assign:
                for var in item.assign:
                    assigned[var.rstrip("= ")] = (item.keyword, [substitute(a, bound) for a in item.args])
            elif kind in ("ReturnStatement", "Return", "ReturnSetting"):
                returned.append(list(item.values))
        if len(returned) != 1 or len(returned[0]) != 1 or returned[0][0] not in assigned:
            return None
        inner, inner_args = assigned[returned[0][0]]
        return self._returned_read(inner, inner_args, self.scope(kw.file), depth + 1)

    # ---------------- usage ----------------

    def test_usage(self, suite, tests=None, skip=None):
        """What the suite's fixtures and the tests (all when None) read and write; skip: {test: component numbers}
        left out."""
        rf = self.file(suite)
        files = self.scope(suite)
        usage = Usage()
        seen = set()
        for fixture in rf.fixtures:
            self._call(fixture.name, list(fixture.args), files, usage, seen, f"{fixture.type.lower()}")
        for name, node in rf.tests.items():
            if tests is None or name in tests:
                dropped = set((skip or {}).get(name, ()))
                kept = [c for n, c in enumerate(components(node), 1) if n not in dropped]
                kept += [s for s in node.body if type(s).__name__ in ("Setup", "Teardown")]
                for item in kept:
                    self._body(item, files, usage, seen, name)
        return usage

    def components(self, suite, test):
        """The test's components: [{no, text, kind (call / block / var), keyword, args, assign, reads, writes,
        variables}]. variables: the ${variables} its arguments use that the test set itself before it, each with
        where it came from: {"var": "${order}", "column": "Sales Order"} (Get Data) or {"var": ..., "no": 3}
        (the result of component 3)."""
        rf = self.file(suite)
        files = self.scope(suite)
        origins, found = {}, []
        for number, node in enumerate(components(rf.tests[test]), 1):
            kind = type(node).__name__
            usage = Usage()
            self._body(node, files, usage, set(), test)
            item = {"no": number, "text": statement_text(node), "kind": "block", "keyword": None, "args": [],
                    "assign": [], "reads": list(usage.reads), "writes": list(usage.writes), "variables": []}
            if kind == "KeywordCall":
                item.update(kind="call", keyword=node.keyword, args=list(node.args),
                            assign=[a.rstrip("= ") for a in node.assign])
                used = [m.group(0) for a in node.args for m in VARIABLE.finditer(a)]
                item["variables"] = [dict(origins[var_key(v)], var=v) for v in dict.fromkeys(used)
                                     if var_key(v) in origins]
                for target in item["assign"]:
                    if builtin(node.keyword, self.names) == self.names.get("read") and node.args and \
                            "${" not in node.args[0]:
                        origins[var_key(target)] = {"column": node.args[0]}
                    else:
                        origins[var_key(target)] = {"no": number}
            elif kind == "Var":
                item["kind"] = "var"
                origins[var_key(node.name)] = {"no": number}
            found.append(item)
        return found

    def keyword_usage(self, kw, files=None):
        usage = Usage()
        self._body(kw.node, files or self.scope(kw.file), usage, set(), kw.name)
        return usage

    def call_usage(self, name, args, files):
        usage = Usage()
        self._call(name, list(args), files, usage, set(), "step")
        return usage

    def _body(self, node, files, usage, seen, where, bound=None):
        for item in ast.walk(node):
            kind = type(item).__name__
            if kind == "KeywordCall":
                self._call(item.keyword, list(item.args), files, usage, seen, where, bound)
                if item.assign and item.args and builtin(item.keyword, self.names) == self.names.get("read"):
                    usage.names.setdefault(substitute(item.args[0], bound), item.assign[0].rstrip("= "))
            elif kind in FIXTURES and item.name:
                self._call(item.name, list(item.args), files, usage, seen, where, bound)

    def _call(self, name, args, files, usage, seen, where, bound=None):
        if not name or name.upper() == "NONE":
            return
        args = [substitute(a, bound) for a in args]
        key = builtin(name, self.names)
        targets = {self.names.get("read"): usage.reads, self.names.get("write"): usage.writes,
                   self.names.get("secret"): usage.secrets}
        targets.pop(None, None)
        if key in targets:
            target = targets[key]
            column = args[0] if args else None
            if column is None:
                return
            if "${" in column or "@{" in column or "&{" in column:
                usage.dynamic.append(f"{name}    {column}    (in {where})")
            else:
                target.setdefault(column, where)
            return
        initialize = self.names.get("initialize")
        if key == initialize:
            usage.initializes = True
        if key == "runkeywords":
            for group in split_and(args):
                self._call(group[0], group[1:], files, usage, seen, where, bound)
            return
        if key in RUNNERS:
            index = RUNNERS[key]
            if len(args) > index:
                self._call(args[index], args[index + 1:], files, usage, seen, where, bound)
            return
        kw = self.find(name, files)
        if kw is None:
            usage.unresolved.add(name)
            return
        values = bind(kw, args)
        marker = (kw.file, kw.name, tuple(sorted(values.items())))      # a keyword is followed once per argument values
        if marker in seen:
            return
        seen.add(marker)
        if initialize and (key == initialize or norm(kw.name) == initialize):
            usage.initializes = True
            return  # Initialize itself reads Environment / Identifier only
        self._body(kw.node, self.scope(kw.file), usage, seen, kw.name, values)


def bind(kw, args):
    """{argument: value} of a call to a user keyword: the values known before the run (no ${variable} in them), by
    position or name=value, else the argument's default. Embedded arguments and @{list} / &{dict} are left out."""
    if kw.embedded:
        return {}
    declared = []
    for spec in kw.arguments:
        name, _, default = spec.partition("=")
        if name.startswith("$"):
            declared.append((var_key(name), default if "=" in spec else None))
    values = {name: default for name, default in declared if default is not None}
    names = {name for name, _ in declared}
    position = 0
    for arg in args:
        given, sep, value = arg.partition("=")
        if sep and norm(given) in names:
            values[norm(given)] = value
        elif position < len(declared):
            values[declared[position][0]] = arg
            position += 1
    return {name: value for name, value in values.items() if not VARIABLE.search(value)}


def substitute(text, bound):
    """text with each ${argument} known (bound) put in: a column a keyword's argument names."""
    if not bound or "{" not in text:
        return text
    return VARIABLE.sub(lambda m: bound.get(var_key(m.group(0)), m.group(0)) if m.group(0)[0] == "$" else m.group(0),
                        text)


def split_and(args):
    """Run Keywords arguments as keyword calls: split at AND, or one keyword per argument when there is no AND."""
    if "AND" not in args:
        return [[a] for a in args]
    groups, current = [], []
    for a in args:
        if a == "AND":
            if current:
                groups.append(current)
            current = []
        else:
            current.append(a)
    if current:
        groups.append(current)
    return groups


def embedded_pattern(name):
    parts = re.split(r"\$\{[^}]+\}", " ".join(name.split()))
    return re.compile(".+?".join(re.escape(p) for p in parts), re.IGNORECASE)


def import_name_token(node):
    from robot.api.parsing import Token
    return node.get_token(Token.NAME)
