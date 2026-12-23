"""Playwright steps: the adapter of the playwright family (e2e/framework_maps/playwright.json, e2e/families.py), a
scenario step that runs tests of a Playwright framework (TypeScript / JavaScript), next to the steps of other
families, with the same data flow.

A framework is a Playwright one when frameworks.json says "type": "playwright", or (no "type") when its folder has a
playwright.config.* or a package.json that needs @playwright/test (the family's "detect"). Its tests are the spec
files (*.spec.ts, *.test.js...) under it; a test step names a spec file ("test") and the test titles in it ("tests").

What a step reads and produces is found in the spec, the way the generated tests are written (any test written the
same way works too; data, step, setData and the verbs are the family's "keywords", or the framework's own):
    const values = await data("<data name>")     the test's data sheet: Apps/<app>/Data/<data name>.xlsx (the folder
                                                 with app.json above the spec), else <framework>/Test Data/
    values["Column"]                             a column the test reads
    let x = await step(page, "34", "Read Application Reference", ...)
                                                 a value the test produces: "Application Reference" (the step's
                                                 keyword without its first word Read / Get / Capture / Store / Save)
    setData("Column", value)                     a value the test produces under that name
A step's "capture" names other step values: {"Column": "<step id or keyword>"}.
Only the spec's code counts (code_of): a comment or a string that names the data row, a column or a call (a test's
notes saying "the values in the steps are the defaults") is neither a read nor a use of the row (NEW-254).

How a step runs (run_step), in the folder of the spec's playwright.config.*, with the framework's own Playwright
(node_modules/@playwright/test, looked for from that folder up):
    node <playwright cli> test <spec> --grep <its tests> --reporter list,json --output <step folder>/artifacts
    QE_DATA_FILE   the step's data sheet (one row, Data/<data name>.xlsx in the step folder), QE_DATA_ROW 1
    QE_VALUES_FILE where step() and setData() write the values the test produces (values.jsonl)
    the step's "variables" as environment variables (QE_ENV, QE_BROWSER...), secrets too
With Robot Framework installed, its JSON report (report.json) also becomes a Robot output.xml (the test, its steps as
keywords, its screenshots and the values it produced), so the scenario's log, report and execution report show it as
any step. Robot Framework is never needed: without it the JSON report is the step's result (its status, its failure
and screenshot: first_failure) and run.json, the runs list and the dashboard show the step as any.
A dry run lists the tests (--list): they load, nothing runs.
"""
import base64
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from e2e import datasheet, families, selfheal
from e2e.catalog import Usage
from e2e.options import headed  # noqa: F401  (the browser the run options ask for: kept here for its callers)
from e2e.secret_columns import masked

FAMILY = "playwright"           # this adapter's family: e2e/framework_maps/playwright.json
SPEC = re.compile(r"\.(spec|test)\.(ts|tsx|js|jsx|mjs|cjs)$", re.I)
SPEC_SUFFIX = re.compile(r"\.(robot|spec\.\w+|test\.\w+|[cm]?[jt]sx?)$", re.I)     # a step's "test" that is a file
SKIP_DIRS = {"node_modules", "results", "test-results", "playwright-report", ".venv", "venv", "__pycache__",
             "evidence", "output", "outputs", "dist", "build", "artifacts"}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

TEST = re.compile(r"""\btest(?:\.(?:only|fixme|slow|fail|skip))?\(\s*(['"`])((?:\\.|(?!\1).)+?)\1\s*,""", re.S)


def keywords_of(fw=None):
    """The functions and verbs a spec reads and produces values with: the framework's, else the family's."""
    return fw.keywords if fw is not None else families.family(FAMILY)["keywords"]


def config_names():
    """The names a Playwright config file has (the family's "detect" files)."""
    return families.family(FAMILY)["detect"]["files"]


@lru_cache(maxsize=16)
def _patterns(read, write, step):
    """(data call, step value, set data) of a spec, for the functions named so."""
    data_call = re.compile(rf"""(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*await\s+{re.escape(read)}"""
                           r"""\(\s*(['"`])(.+?)\2\s*\)""")
    step_value = re.compile(rf"""(?:const|let|var)\s+\w+\s*(?::[^=]+)?=\s*await\s+{re.escape(step)}"""
                            r"""\(\s*\w+\s*,\s*(['"`]?)([^,'"`]+?)\1\s*,\s*(['"`])(.+?)\3""")
    set_data = re.compile(rf"""\b{re.escape(write)}""" r"""\(\s*(['"`])(.+?)\1""")
    return data_call, step_value, set_data


# ============================================================
# The framework and its tests
# ============================================================

def is_playwright(root):
    """A framework folder of Playwright tests (the family's "detect": a playwright.config.* in it, or a package.json
    needing @playwright/test)."""
    try:
        return families.detect(root) == FAMILY
    except families.Unrecognised:
        return False


def ignored(path, root, patterns):
    rel = Path(path).relative_to(root).as_posix()
    return any(Path(rel).match(p) or Path(path).name == p or rel == p for p in patterns or [])


def spec_files(root, ignore=()):
    """The framework's spec files, sorted (node_modules, results, hidden folders left out)."""
    root = Path(root)
    found, stack = [], [root]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                if not entry.name.startswith(".") and entry.name.lower() not in SKIP_DIRS:
                    stack.append(entry)
            elif SPEC.search(entry.name) and not ignored(entry, root, ignore):
                found.append(entry.resolve())
    return sorted(found)


@dataclass
class Spec:
    path: Path
    tests: list = field(default_factory=list)       # test titles, in order
    data_name: str = None                           # data("<name>"): its data sheet's name
    reads: dict = field(default_factory=dict)       # column -> where
    partial: list = field(default_factory=list)     # why its reads are not all listed (the data row used whole)
    values: dict = field(default_factory=dict)      # step id / keyword -> the column its value is produced as
    writes: dict = field(default_factory=dict)      # column -> where
    names: dict = field(default_factory=dict)       # column -> the variable its value is kept in
    lines: dict = field(default_factory=dict)       # test title -> the lines its test( call is on


_SPECS = {}


def value_name(keyword, verbs=None):
    """The column a step's value is produced as: "Read Application Reference" -> "Application Reference" (verbs: the
    first words left out, the family's "value_verbs" when not given)."""
    verbs = {v.lower() for v in (verbs if verbs is not None else keywords_of().get("value_verbs", []))}
    words = str(keyword).split()
    if len(words) > 1 and words[0].lower() in verbs:
        words = words[1:]
    return " ".join(words)


def value_column(fw, keyword):
    """The column a step named keyword gives its value as in this framework (value_name, its own verbs): what a
    scenario takes it by - the re-link of a renamed value names its columns so (the family map's steps.handed_on
    "column" names this function: step_checks.renamed_messages, NEW-244)."""
    return value_name(keyword, (fw.keywords or keywords_of()).get("value_verbs", []))


def unquote(text):
    return re.sub(r"\\(.)", r"\1", text)


def code_of(text):
    """The spec's text with its comments and the insides of its strings and regular expressions blanked at their
    places (same length, same lines): what the spec does, not what its words say. A template string's ${...} stays
    code. Every reading of a spec finds its calls, reads and tests in the code only (in_code), so a comment or a
    string that names the data row, a column or a call changes nothing (NEW-254)."""
    out, n, i = list(text), len(text), 0
    braces, template, last = [], False, ""       # braces: per open ${, the { inside it; last: code's last character

    def blank(a, b):
        for k in range(a, min(b, n)):
            if out[k] not in "\r\n":
                out[k] = " "

    while i < n:
        c, ahead = text[i], text[i + 1:i + 2]
        if template:                                    # a template string's own text
            if c == "\\":
                blank(i, i + 2)
                i += 2
            elif c == "`":
                template, last, i = False, c, i + 1
            elif c == "$" and ahead == "{":
                braces.append(0)
                template, last, i = False, "{", i + 2
            else:
                blank(i, i + 1)
                i += 1
            continue
        if c == "/" and ahead in ("/", "*"):            # a comment
            end = text.find("\n" if ahead == "/" else "*/", i + 2)
            end = n if end < 0 else end + (0 if ahead == "/" else 2)
            blank(i, end)
            i = end
            continue
        if c in "'\"" or (c == "/" and (not last or last in "(,=:[!&|?{};+-*%<>~^")):     # a string, a regex
            j, inside = i + 1, False
            while j < n and text[j] != "\n" and (inside or text[j] != c):
                if text[j] == "\\":
                    j += 1
                elif c == "/" and text[j] in "[]":
                    inside = text[j] == "["
                j += 1
            blank(i + 1, j)
            i, last = j + 1, c
            continue
        if c == "`":
            template, i = True, i + 1
            continue
        if braces and c == "}" and braces[-1] == 0:     # the end of a template's ${...}
            braces.pop()
            template, i = True, i + 1
            continue
        if braces and c in "{}":
            braces[-1] += 1 if c == "{" else -1
        if not c.isspace():
            last = c
        i += 1
    return "".join(out)


def in_code(matches, code, text):
    """The matches (of the spec's text) that start in its code (code_of), not in a comment or a string."""
    return [m for m in matches if code[m.start()] == text[m.start()]]


def test_matches(text, code=None):
    """The test(...) calls of a spec's code (TEST), in order: a test( in a comment or a string is none."""
    return in_code(TEST.finditer(text), code if code is not None else code_of(text), text)


def test_titles(text):
    """The titles of a spec's tests, in order, each once (a step's tests and the library's list alike)."""
    return list(dict.fromkeys(unquote(m.group(2)) for m in test_matches(text)))


def read_spec(path, keywords=None):
    """What a spec file holds (kept while the file is unchanged). keywords: the framework's (Framework.keywords);
    none: the family's. Its code only (code_of)."""
    names = keywords or keywords_of()
    data_call, step_value, set_data = _patterns(names["read"], names["write"], names["step"])
    path = Path(path).resolve()
    stamp = (path.stat().st_mtime_ns, json.dumps(names, sort_keys=True))
    known = _SPECS.get(path)
    if known and known[0] == stamp:
        return known[1]
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    code = code_of(text)
    tests = test_matches(text, code)
    spec = Spec(path=path, tests=list(dict.fromkeys(unquote(m.group(2)) for m in tests)))
    for m in tests:
        spec.lines.setdefault(unquote(m.group(2)), []).append(text.count("\n", 0, m.start()) + 1)
    calls = 0
    for match in in_code(data_call.finditer(text), code, text):
        calls += 1
        variable, spec.data_name = match.group(1), spec.data_name or match.group(3)
        for read in in_code(re.finditer(rf"""\b{re.escape(variable)}\[\s*(['"`])(.+?)\1\s*\]""", text), code, text):
            spec.reads.setdefault(unquote(read.group(2)), path.name)       # where it is read, as a keyword is
        held = rf"""(?:const|let|var)\s+(\w+)\s*(?::[^=]+)?=\s*{re.escape(variable)}\[\s*(['"`])(.+?)\2\s*\]"""
        for read in in_code(re.finditer(held, text), code, text):
            spec.names.setdefault(unquote(read.group(3)), read.group(1))  # the variable that keeps the column
        # the row used another way (row.Name, row[name], passed whole): its reads are not all known
        other = next((m for m in re.finditer(rf"""(?<![\w.$]){re.escape(variable)}\b(?!\s*\[\s*['"`])""", code)
                      if m.start() != match.start(1)), None)
        if other:
            spec.partial.append(f"{path.name} line {text.count(chr(10), 0, other.start()) + 1}: "
                                f"{variable} used other than {variable}[\"column\"]")
    if len(re.findall(rf"""(?<![\w.$]){re.escape(names["read"])}\s*\(""", code)) > calls:
        spec.partial.append(f"{path.name}: a {names['read']}(...) row not kept in one variable")
    for match in in_code(step_value.finditer(text), code, text):
        step_id, keyword = match.group(2).strip(), unquote(match.group(4))
        column = value_name(keyword, names.get("value_verbs", []))
        spec.values[keyword] = column
        spec.values.setdefault(step_id, column)
        spec.writes.setdefault(column, f"step {step_id}: {keyword}")
    for match in in_code(set_data.finditer(text), code, text):
        spec.writes.setdefault(unquote(match.group(2)), names["write"])
    _SPECS[path] = (stamp, spec)
    return spec


def usage_of(spec):
    usage = Usage()
    usage.reads.update(spec.reads)
    usage.writes.update(spec.writes)
    usage.names.update(spec.names)
    usage.partial = list(spec.partial)
    return usage


def catalog_items(name, fw):
    """The Library's items of a Playwright framework: one "Test" per test of each spec (no lines to leave out)."""
    items, messages = [], []
    for path in spec_files(fw.root, fw.ignore):
        rel = path.relative_to(fw.root).as_posix()
        try:
            spec = read_spec(path, fw.keywords)
        except (OSError, UnicodeError) as error:
            messages.append(("WARNING", name, f"{rel}: {error}"))
            continue
        for title in spec.tests:
            items.append({"type": "Test", "name": f"{rel} :: {title}", "file": rel, "args": [],
                          "usage": usage_of(spec), "returns": False, "doc": "Playwright test", "components": []})
    return items, messages


def stamp(fw):
    """What the Library of a Playwright framework is read from: its spec files and their times."""
    files = spec_files(fw.root, fw.ignore) if fw.root.is_dir() else []
    return f"{len(files)}:{max((f.stat().st_mtime for f in files), default=0)}"


def _call_args(text):
    """The arguments of a call as written: quoted ones without their quotes, the others as they are."""
    out = []
    for part in (p.strip() for p in text.split(",")):
        if part:
            quoted = re.fullmatch(r"""(['"`])(.*)\1""", part, re.S)
            out.append(unquote(quoted.group(2)) if quoted else part)
    return out


def evidence(fw):
    """What the missed-step checks (e2e/step_checks.py) learn from the framework: each test of its specs with its
    application and its calls in order, those of the block run before each test first (the family's checks.setup and
    checks.call). A Playwright step is a whole test: there are no keywords to call on their own."""
    rules = fw.family.get("checks") or {}
    call = re.compile(rules.get("call") or r"(?!)")
    setup = re.compile(rules.get("setup") or r"(?!)")
    tests = []
    for path in spec_files(fw.root, fw.ignore):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        code = code_of(text)                        # a call in a comment or a string is none (NEW-254)
        found = test_matches(text, code)
        starts = [m.start() for m in found] + [len(text)]
        calls_in = lambda a, b, before: [{"name": m.group(1), "args": _call_args(m.group(2)), "setup": before}  # noqa: E731
                                         for m in in_code(call.finditer(text, a, b), code, text)]
        setups = in_code(setup.finditer(text), code, text)
        before = [c for m in setups for c in calls_in(m.end(), min(s for s in starts if s > m.end()), True)]
        for n, m in enumerate(found):
            end = starts[n + 1]
            block = next((s for s in setups if m.end() <= s.start() < end), None)   # a setup block after it: not its body
            tests.append({"file": path.relative_to(fw.root.resolve()).as_posix(), "name": unquote(m.group(2)),
                          "app": fw.application(path), "calls": before + calls_in(m.end(), block.start() if block else end, False)})
    return {"tests": tests, "keywords": []}


# ============================================================
# The plan of a step
# ============================================================

def plan(planner, plan, context):
    """A Playwright step: its spec's tests, the columns it reads (data()), the values it produces (step() values
    assigned, setData, the step's "capture") and its data sheet's row. Returns (that row, {}): no keyword
    arguments."""
    from e2e.planner import inside, unfit_script
    step, fw = plan.step, plan.framework
    spec_file = inside(fw, step.test, plan, "spec file")
    if spec_file is None:
        return {}, {}
    if not spec_file.is_file():
        plan.errors.append(f"spec file not found: {spec_file}")
        return {}, {}
    if unfit_script(plan, spec_file):
        return {}, {}
    plan.suite_source = spec_file
    spec = read_spec(spec_file, fw.keywords)
    if step.tests:
        missing = [t for t in step.tests if t not in spec.tests]
        if missing:
            plan.errors.append(f"{spec_file.name} has no test {', '.join(repr(t) for t in missing)} "
                               f"(its tests: {', '.join(spec.tests) or 'none found'})")
            return {}, {}
    plan.tests = step.tests or spec.tests
    plan.usage = usage_of(spec)
    plan.step_values = dict(spec.values)
    for column, which in step.capture.items():
        plan.step_values[str(which).strip()] = column
        plan.usage.writes.setdefault(column, f"capture {which}")
    if not spec.data_name:          # values given to the step reach no test: planner.unread_values says so
        return {}, {}
    sheet = datasheet.find_sheet(fw.data_folder(spec_file), spec.data_name, fw.extension)
    if sheet is None:
        return {}, {}
    rows = datasheet.read_rows(sheet, fw.delimiter)
    if len(rows) < step.data_row:
        plan.errors.append(f"{sheet} has {len(rows)} row(s); data_row {step.data_row} was asked for")
        return {}, {}
    plan.sources["(base sheet)"] = str(sheet)
    return rows[step.data_row - 1], {}


def problem(fw, plan):
    """What keeps the step from running here: no Playwright in the framework (node_modules), said as the run would."""
    try:
        command(plan, Path(tempfile.gettempdir()) / "e2e-check")
    except (ValueError, OSError) as error:
        return str(error)
    return None


# ============================================================
# Running a step
# ============================================================

def config_of(spec, root):
    """The playwright.config.* of a spec: the nearest one from its folder up to the framework's folder."""
    for folder in Path(spec).resolve().parents:
        for name in config_names():
            if (folder / name).is_file():
                return folder / name
        if folder == Path(root).resolve():
            break
    return None


def cli_of(start, root):
    """The framework's Playwright command line (node_modules/@playwright/test/cli.js), looked for from start up to
    the framework's folder and the folder above it."""
    root = Path(root).resolve()
    stop = root.parent
    for folder in [Path(start).resolve(), *Path(start).resolve().parents]:
        for rel in ("@playwright/test/cli.js", "playwright/cli.js"):
            candidate = folder / "node_modules" / rel
            if candidate.is_file():
                return candidate
        if folder == stop:
            break
    return None


def node():
    return shutil.which("node") or "node"


def regex_text(text):
    """A text as a JavaScript regular expression matching it literally."""
    return re.sub(r"([.*+?^${}()|\[\]\\/])", r"\\\1", text)


TRACE_MODES = ("off", "on", "retain-on-failure", "on-first-retry")
TRACE_DEFAULT = "retain-on-failure"      # a trace of a failed test only: the files are large


def command(plan, step_dir, dryrun=False):
    """(command, working folder) of a Playwright step; ValueError naming what is missing."""
    fw, spec = plan.framework, plan.suite_source
    config = config_of(spec, fw.root)
    cwd = config.parent if config else fw.root
    cli = cli_of(cwd, fw.root)
    if cli is None:
        raise ValueError(f"no Playwright in {fw.root} (node_modules/@playwright/test): run npm install there")
    rel = Path(os.path.relpath(spec, cwd)).as_posix()
    # the chosen tests by the line they are on (BUG-48: a title pattern for "Login" also took "Admin Login");
    # a title whose line is not known: by its title, as before
    lines = read_spec(spec, fw.keywords).lines if plan.step.tests else {}
    exact = plan.step.tests and all(lines.get(t) for t in plan.tests)
    files = [f"{regex_text(rel)}:{n}" for t in plan.tests for n in lines[t]] if exact else [regex_text(rel)]
    parts = [node(), str(cli), "test", *files, "--reporter=list,json",
             "--output", str(Path(step_dir) / "artifacts")]
    if config:
        parts += ["--config", str(config)]
    if plan.step.tests and not exact:
        parts += ["--grep", "(^| )(" + "|".join(regex_text(t) for t in plan.tests) + ")$"]
    mode = os.environ.get("QE_PLAYWRIGHT_TRACE", TRACE_DEFAULT)      # the platform's setting e2e.playwright_trace
    if mode in TRACE_MODES and mode != "off" and not dryrun:
        parts += ["--trace", mode]      # trace.zip kept in the step's artifacts folder, with its screenshots
    if dryrun:
        parts.append("--list")
    return parts, cwd


def environment(plan, step_dir, sheet, values_file):
    """The step's environment: its data sheet, the values file, its variables (secrets too) as variables."""
    env = dict(os.environ, PLAYWRIGHT_JSON_OUTPUT_NAME=str(Path(step_dir) / "report.json"),
               QE_VALUES_FILE=str(values_file))
    if sheet:
        env.update(QE_DATA_FILE=str(sheet), QE_DATA_ROW="1")
    for name, value in list(plan.variables.items()) + list(plan.secret_variables.items()):
        env[str(name)] = "" if value is None else str(value)
    return env


def write_sheet(plan, step_dir):
    """The step's data sheet (one row), Data/<data name>.xlsx in the step folder; None when the step has no
    columns."""
    if not plan.columns:
        return None
    spec = read_spec(plan.suite_source, plan.framework.keywords)
    stem = spec.data_name or plan.suite_source.name.split('.')[0]
    target = Path(step_dir) / plan.framework.family["data"]["app_data"] / f"{stem}{plan.framework.extension}"
    target.unlink(missing_ok=True)
    return datasheet.write_sheet(target, [{c: plan.sheet.get(c) for c in plan.columns}], plan.columns)


def produced_values(plan, values_file):
    """{column: value} of what the test produced: setData's columns, and the values of its steps the plan names
    (step_values: step id or keyword -> column)."""
    produced = {}
    if not Path(values_file).is_file():
        return produced
    for line in Path(values_file).read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("column"):
            produced[item["column"]] = item.get("value")
            continue
        column = plan.step_values.get(str(item.get("keyword"))) or plan.step_values.get(str(item.get("step")))
        if column:
            produced[column] = item.get("value")
    return produced


# ============================================================
# The report as a Robot output.xml
# ============================================================

def _time(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _clean(text):
    return ANSI.sub("", str(text or "")).strip()


def _tests(suite, path=()):
    """(describe titles, spec, test) of a JSON report's suite, in order."""
    for spec in suite.get("specs", []):
        for test in spec.get("tests", []):
            yield path, spec, test
    for child in suite.get("suites", []):
        yield from _tests(child, path + (child.get("title"),))


def _image(path):
    path = Path(path)
    if not path.is_file():
        return None
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f'<img src="data:{mime};base64,{base64.b64encode(path.read_bytes()).decode("ascii")}" width="800px">'


def _add_steps(body, steps, start):
    """The test's steps (test.step) as keywords, nested as they ran; returns the last keyword that failed."""
    failed = None
    for item in steps or []:
        begun = _time(item.get("startTime")) or start
        kw = body.create_keyword(name=_clean(item.get("title")) or "step",
                                 status="FAIL" if item.get("error") else "PASS",
                                 start_time=begun, elapsed_time=timedelta(milliseconds=item.get("duration") or 0))
        if item.get("error"):
            kw.body.create_message(message=_clean(item["error"].get("message"))[:2000], level="FAIL",
                                   timestamp=begun)
        inner = _add_steps(kw.body, item.get("steps"), begun)
        if item.get("error"):
            failed = inner or kw
    return failed


def report_data():
    """agent/src/execution_report_data.py, the one reader of the values a Playwright test records for its execution
    report, loaded once by its path (e2e.agent_source: the portal does not put agent/src on sys.path)."""
    from e2e import agent_source
    return agent_source.load("execution_report_data")


RECORDED = "Recorded by the test for its execution report."     # the doc of a keyword made from such a record


def _step_keywords(body, steps):
    """The keywords _add_steps made of the JSON report's steps, in execution_report_data.steps' order (a step's own
    steps after it): each found by its title among the keywords of its parent, in order; None for one not found."""
    found = []

    def size(item):
        return 1 + sum(size(child) for child in item.get("steps") or [])

    def walk(parent, items):
        keywords = [kw for kw in parent if kw.type == "KEYWORD"]
        at = 0
        for item in items or []:
            title = _clean(item.get("title")) or "step"
            match = next((n for n in range(at, len(keywords)) if keywords[n].name == title), None)
            if match is None:
                found.extend([None] * size(item))
                continue
            at = match + 1
            found.append(keywords[match])
            walk(keywords[match].body, item.get("steps"))
    walk(body, steps)
    return found


def _record_keywords(record, read_keyword, write_keyword, start, failure=""):
    """A record as the keywords the execution report (e2e/robot/ExecutionReport.py) reads of a Robot test: a value
    read - the read keyword with its column, its value logged as assigned; a value written - the write keyword with
    its column and value; a check - a getter with its assertion (Get <field>  <field>  ==  <expected>, the value
    found logged). The values stay as the test masked them."""
    from robot.result import Keyword

    def keyword(name, args, status="PASS", assign=(), message=""):
        return Keyword(name=name, args=tuple(str(a) for a in args), assign=assign, status=status, message=message,
                       doc=RECORDED, start_time=start, elapsed_time=timedelta(0))

    made = []
    kind = record.get("kind")
    if kind == "input":
        for column, value in (record.get("values") or {}).items():
            kw = keyword(read_keyword, (column,), assign=(f"${{{column}}}",))
            kw.body.create_message(message=f"${{{column}}} = {'' if value is None else value}", level="INFO",
                                   timestamp=start)
            made.append(kw)
    elif kind == "output" and record.get("field"):
        value = "" if record.get("value") is None else str(record["value"])
        kw = keyword(write_keyword, (record["field"], value))
        kw.body.create_message(message=f"{record['field']} = {value}", level="INFO", timestamp=start)
        made.append(kw)
    elif kind == "check":
        field = str(record.get("field") or "Value")
        expected = "" if record.get("expected") is None else str(record["expected"])
        actual = "" if record.get("actual") is None else str(record["actual"])
        passed = record.get("status") == "PASS"
        message = "" if passed else (record.get("message") or failure or
                                     f"{field}: expected {expected}, found {actual}")
        kw = keyword(f"Get {field}", (field, "==", expected), "PASS" if passed else "FAIL", message=message)
        kw.body.create_message(message=f"Value: {actual}", level="INFO", timestamp=start)
        made.append(kw)
    return made


def add_records(rf_test, result, read_keyword="data", write_keyword="setData"):
    """The values the test recorded for its execution report (execution_report_data: the values it read, wrote and
    checked) as keywords of rf_test, each in the step it was made in (else the test: a value read first, the others
    last), so the scenario's execution report shows them as it shows a Robot test's: Test data, Data written and
    Validation points with the value expected and the value found. A test that has them already is left as it is.
    Returns how many records were added."""
    if any(getattr(kw, "doc", "") == RECORDED for kw in _all_keywords(rf_test.body)):
        return 0
    reader = report_data()
    placed = reader.placed(result)
    if not placed:
        return 0
    flat = reader.steps(result)
    targets = _step_keywords(rf_test.body, result.get("steps"))
    start = rf_test.start_time
    first = 0
    for where, record in placed:
        step = targets[where] if where is not None and where < len(targets) else None
        failure = _clean((flat[where].get("error") or {}).get("message")) if step is not None else ""
        for kw in _record_keywords(record, read_keyword, write_keyword, start, failure):
            if step is not None:
                step.body.append(kw)
            elif record.get("kind") == "input":
                rf_test.body.insert(first, kw)
                first += 1
            else:
                rf_test.body.append(kw)
    return len(placed)


def _results_by_title(report):
    """{test title as to_output names it: its last result} of a JSON report."""
    found = {}
    for path, spec, test in (item for top in report.get("suites", []) for item in _tests(top)):
        if test.get("results"):
            found.setdefault(" › ".join([p for p in path if p] + [spec.get("title", "")]), test["results"][-1])
    return found


def records_into(suite, step_dir, read_keyword="data", write_keyword="setData"):
    """The tests of a step's suite in a run's output.xml (a robot result suite) given the values they recorded for
    the execution report (add_records), read from the step's own JSON report: a run's report made again
    (runner.report_again). Returns how many records were added."""
    report = read_report(Path(step_dir) / "report.json")
    if report is None:
        return 0
    results = _results_by_title(report)
    return sum(add_records(test, results[test.name], read_keyword, write_keyword)
               for test in suite.tests if test.name in results)


def recorded_secrets(step_dir, kept):
    """The secret values the run hid in what it kept of a Playwright step (kept: {column: value} as the run wrote
    them, its hidden values ${...} references: its data row and the values it produced) found again in the values
    its tests recorded (secret_values.hidden_values): for a run's report made again (runner.report_again), whose
    run knew them while it ran (its environment's secrets, QE_SECRET_*...)."""
    from e2e.secret_columns import shared
    report = read_report(Path(step_dir) / "report.json") or {}
    raw = {}
    for result in _results_by_title(report).values():
        for record in report_data().records(result):
            values = record.get("values") if record.get("kind") == "input" else {record.get("field"): record.get("value")}
            for column, value in (values or {}).items():
                raw.setdefault(column, value)
    found = set()
    for column, value in (kept or {}).items():
        if column in raw:
            found |= shared().hidden_values(value, raw[column])
    return found


def _all_keywords(body):
    for item in body:
        if getattr(item, "type", "") == "KEYWORD":
            yield item
            yield from _all_keywords(item.body)


def read_report(report_file):
    """The step's JSON report, or None when it is missing or cannot be read."""
    try:
        report = json.loads(Path(report_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return report if isinstance(report, dict) else None


def report_failures(report, dryrun=False):
    """How many tests of a JSON report failed, counted as to_output counts them (no test found: 1)."""
    found = [item for top in report.get("suites", []) for item in _tests(top)]
    if not found:
        return 1
    failed = 0
    for _, _, test in found:
        results = test.get("results") or []
        if dryrun:
            continue
        if not results:
            failed += test.get("status") != "skipped"
        elif results[-1].get("status") not in ("passed", "skipped"):
            failed += 1
    return failed


def all_skipped(output, step_dir=None):
    """True when the step had tests and every one was skipped (BUG-79): of its JSON report, or of the output.xml
    it was made into."""
    from e2e import failure
    if Path(output).suffix.lower() != ".json":
        return failure.all_skipped(output)
    report = read_report(output)
    found = [test for top in (report or {}).get("suites", []) for _, _, test in _tests(top)]
    return bool(found) and all(((t.get("results") or [{}])[-1].get("status") or t.get("status")) == "skipped"
                               for t in found)


def _failed_step(steps):
    """The deepest step that failed (test.step), depth first: (title, message) or (None, "")."""
    for item in steps or []:
        if not item.get("error"):
            continue
        deeper = _failed_step(item.get("steps"))
        if deeper[0]:
            return deeper
        return _clean(item.get("title")) or "step", _clean(item["error"].get("message"))
    return None, ""


def _trace_of(result, step_dir):
    """The trace.zip a failed test kept (relative to step_dir, with /), or None."""
    root = Path(step_dir).resolve()
    for attachment in result.get("attachments") or []:
        if attachment.get("name") != "trace" or not attachment.get("path"):
            continue
        trace = Path(attachment["path"]).resolve()
        if root in trace.parents and trace.is_file():
            return trace.relative_to(root).as_posix()
    return None


def first_failure(output, step_dir=None):
    """Why the step failed, as e2e/failure.py says it of an output.xml: {test, keyword, message, screenshot,
    failed_tests}; None when no test failed. output is the output.xml the report was made into, or (no Robot
    Framework installed) the JSON report itself."""
    from e2e import failure
    if Path(output).suffix.lower() != ".json":
        found = failure.first_failure(output, step_dir)
        step = Path(step_dir or Path(output).parent)
        own = first_failure(step / "report.json", step) if found and (step / "report.json").is_file() else None
        if own:
            # the Robot log has no trace, and its deepest failing keyword may be a check the test recorded inside
            # the failed step (add_records): the step and its error are the JSON report's, as without Robot
            found = {**found, **{key: own[key] for key in ("keyword", "message", "trace") if own.get(key)}}
        return found
    report = read_report(output)
    if report is None:
        return None
    step_dir = Path(step_dir or Path(output).parent)
    found = [item for top in report.get("suites", []) for item in _tests(top)]
    failed = []
    for path, spec, test in found:
        results = test.get("results") or []
        if results and results[-1].get("status") not in ("passed", "skipped"):
            failed.append((" › ".join([p for p in path if p] + [spec.get("title", "")]), results[-1]))
    if not failed:
        if found:
            return None
        errors = [_clean(e.get("message")) for e in report.get("errors") or [] if e.get("message")]
        return {"test": "", "keyword": "", "message": failure.short(errors[0] if errors else
                                                                    "No test of the step was found in the spec"),
                "screenshot": None, "failed_tests": 0}
    title, result = failed[0]
    keyword, message = _failed_step(result.get("steps"))
    errors = [_clean(e.get("message")) for e in result.get("errors") or [] if e.get("message")]
    message = message or (errors[0] if errors else _clean((result.get("error") or {}).get("message")))
    screenshot = None
    root = step_dir.resolve()
    for attachment in reversed(result.get("attachments") or []):
        if not str(attachment.get("contentType", "")).startswith("image/") or not attachment.get("path"):
            continue
        image = Path(attachment["path"]).resolve()
        if root in image.parents and image.is_file():
            screenshot = image.relative_to(root).as_posix()
            break
    return {"test": title, "keyword": keyword or "", "message": failure.short(message or f"Playwright status: "
                                                                                          f"{result.get('status')}"),
            "screenshot": screenshot, "trace": _trace_of(result, step_dir), "failed_tests": len(failed)}


def to_output(report_file, target, name, source, produced=None, dryrun=False, write_keyword="setData",
              read_keyword="data"):
    """The Playwright JSON report as a Robot output.xml: a suite (the step) with a test per Playwright test. Returns
    (output.xml or None, failed test count). Only when Robot Framework is installed (run_step asks first).
    A value the test produced is a call of write_keyword (the framework's keywords.write, which the runner names to
    the execution report as a write) with its column and value; the values the test recorded for its execution
    report (what it read, wrote and checked) are keywords in the steps that made them (add_records)."""
    from robot.result import Result, TestSuite
    report = read_report(report_file)
    if report is None:
        return None, 0
    suite = TestSuite(name=name, source=str(source))
    failed = 0
    found = [item for top in report.get("suites", []) for item in _tests(top)]
    for path, spec, test in found:
        title = " › ".join([p for p in path if p] + [spec.get("title", "")])
        results = test.get("results") or []
        if dryrun or not results:
            if not dryrun and test.get("status") != "skipped":
                failed += 1
            status = "PASS" if dryrun else "SKIP" if test.get("status") == "skipped" else "FAIL"
            message = "Dry run: listed, not run." if dryrun else "Not run."
            suite.tests.create(name=title, status=status, message=message)
            continue
        result = results[-1]
        start = _time(result.get("startTime"))
        state = result.get("status")
        status = "PASS" if state == "passed" else "SKIP" if state == "skipped" else "FAIL"
        errors = [_clean(e.get("message")) for e in result.get("errors") or [] if e.get("message")]
        message = errors[0][:2000] if errors else _clean((result.get("error") or {}).get("message"))[:2000]
        if status == "FAIL" and not message:
            message = f"Playwright status: {state}"
        rf_test = suite.tests.create(name=title, status=status, message=message if status != "PASS" else "",
                                     start_time=start, elapsed_time=timedelta(milliseconds=result.get("duration") or 0))
        if status == "FAIL":
            failed += 1
        where = _add_steps(rf_test.body, result.get("steps"), start)
        add_records(rf_test, result, read_keyword, write_keyword)
        for attachment in result.get("attachments") or []:
            if not str(attachment.get("contentType", "")).startswith("image/") or not attachment.get("path"):
                continue
            image = _image(attachment["path"])
            if not image:
                continue
            caption = "Screenshot at failure" if attachment.get("name") == "screenshot" else attachment.get("name")
            kw = (where.body if where is not None else rf_test.body).create_keyword(
                name="Take Screenshot", args=(caption,), status="PASS", start_time=start, elapsed_time=timedelta(0))
            kw.body.create_message(message=image, html=True, level="INFO", timestamp=start)
        if status == "PASS":
            for column, value in (produced or {}).items():
                value = masked(column, value)               # the report shows no secret value
                kw = rf_test.body.create_keyword(name=write_keyword, args=(column, str(value)), status="PASS",
                                                 start_time=start, elapsed_time=timedelta(0))
                kw.body.create_message(message=f"{column} = {value}", level="INFO", timestamp=start)
    if not found:
        errors = [_clean(e.get("message")) for e in report.get("errors") or [] if e.get("message")]
        suite.tests.create(name="(no test)", status="FAIL",
                           message=(errors[0] if errors else "No test of the step was found in the spec")[:2000])
        failed = 1
    Result(suite=suite, generator="VALIQE Scenario Builder (Playwright)").save(str(target))
    return Path(target), failed


def run_step(runner, plan, step_dir):
    """Runs a Playwright step; returns (produced, the step's data row, rc, its result: output.xml with Robot
    Framework installed, else report.json; None when there is none). rc: the number of failed tests, 252 when
    nothing could run, runner's STOPPED when stopped."""
    from e2e.runner import STOPPED, robot_installed
    step_dir = Path(step_dir)
    step_dir.mkdir(parents=True, exist_ok=True)
    for name in ("report.json", "values.jsonl", "output.xml"):
        (step_dir / name).unlink(missing_ok=True)
    values_file = step_dir / "values.jsonl"
    sheet = write_sheet(plan, step_dir)
    (step_dir / "variables.json").write_text(json.dumps(plan.variables, indent=2, ensure_ascii=False, default=str)
                                             + "\n", encoding="utf-8")
    try:
        parts, cwd = command(plan, step_dir, runner.dryrun)
    except ValueError as error:
        runner.say(f"    ERROR    {error}")
        return {}, dict(plan.sheet), 252, None
    runner.out.flush()
    env = environment(plan, step_dir, sheet, values_file)
    # the run's choice (the Run tab's Headed: headed or headless), else its options' HEADLESS, else the test's own
    choice = getattr(runner, "browser", None)
    if choice not in ("headed", "headless"):
        shown = headed(list(getattr(plan.step, "robot_options", None) or []) + list(runner.robot_options))
        choice = None if shown is None else "headed" if shown else "headless"
    if choice:
        env["QE_BROWSER"] = choice
    parts, env = selfheal.apply(runner, plan, step_dir, parts, env)      # ticked: healed as a Run job's test is
    rc = runner._robot(parts, cwd, env)
    if rc == STOPPED:
        return {}, dict(plan.sheet), rc, None
    produced = {} if runner.dryrun else produced_values(plan, values_file)
    report_file = step_dir / "report.json"
    if robot_installed():               # the step in the scenario's Robot log, report and execution report too
        output, failed = to_output(report_file, step_dir / "output.xml", f"{step_dir.name} ({plan.framework.name})",
                                   plan.suite_source, produced, runner.dryrun, plan.framework.keywords["write"],
                                   plan.framework.keywords.get("read") or "data")
    else:                               # no Robot Framework: the step's result is its own JSON report
        report = read_report(report_file)
        output, failed = (report_file, report_failures(report, runner.dryrun)) if report is not None else (None, 0)
    if output is None:
        return produced, dict(plan.sheet), 252, None
    return produced, dict(plan.sheet), min(failed, 250), output
