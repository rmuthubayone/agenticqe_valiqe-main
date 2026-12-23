"""Robot Framework steps: the adapter of the robot family (e2e/framework_maps/robot.json, e2e/families.py). A step of a
Robot framework runs tests of a suite file ("test") or calls keywords ("keyword", "keywords") in a suite generated for
it (e2e/suites.py), one Robot run in the framework's folder with the framework's own Python.

What a test reads and writes goes through the framework's data keywords (its family's "keywords", or the framework's
own in frameworks.json): the read keyword's columns are the step's data sheet, the write keyword's are what it
produces, the secret keyword's the secrets it needs; the generated suite calls them the same way.

    plan(planner, plan, context)       the plan of a test step or a keyword step
    problem(fw, plan)                  the framework's Python is missing
    run_step(runner, plan, step_dir)   the robot run (with e2e/robot/E2EListener.py recording what the step produces)
    first_failure(output, step_dir)    e2e/failure.py on its output.xml
    catalog_items(name, fw)            the Library: every test of its suites, every keyword of its resources
    stamp(fw)                          its Robot files and their times
    evidence(fw)                       its tests' calls (setup first) and its keywords, for e2e/step_checks.py
"""
import ast
import json
import os
import re
import tempfile
from pathlib import Path

from e2e import datasheet, selfheal
from e2e.catalog import Catalog, Usage, components, shared, statement_text
from e2e.config import fixture_calls
from e2e.failure import all_skipped, first_failure  # noqa: F401  (the adapter's, of its output.xml)
from e2e.planner import inside, unfit_script
from e2e.refs import RefError, refs_in

LISTENER = Path(__file__).resolve().parent / "robot" / "E2EListener.py"
FIXTURE_KEYS = ("suite_setup", "suite_teardown", "test_setup", "test_teardown")
LISTENER_KEYS = ("write_library", "write_library_column", "write_library_value")


def literal(value):
    """A value as a Robot argument that stays exactly that text."""
    text = "" if value is None else str(value)
    if text == "":
        return "${EMPTY}"
    text = text.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    for mark in "$@&%":
        text = text.replace(mark + "{", "\\" + mark + "{")
    text = text.replace("=", "\\=")
    if text.startswith("#"):
        text = "\\" + text
    while "  " in text:
        text = text.replace("  ", " \\ ")
    if text.startswith(" "):
        text = "\\" + text
    if text.endswith(" "):
        text = text[:-1] + "${SPACE}"
    return text


# ============================================================
# The plan
# ============================================================

def plan(planner, plan, context):
    """(the test's data row, the columns of keyword arguments with references) of a Robot step."""
    if plan.step.kind == "test":
        return _test(planner, plan), {}
    return {}, _keywords(planner, plan, context)


def _test(planner, plan):
    step, fw = plan.step, plan.framework
    suite = inside(fw, step.test, plan, "test suite")
    if suite is None:
        return {}
    if not suite.is_file():
        plan.errors.append(f"test suite not found: {suite}")
        return {}
    if unfit_script(plan, suite):
        return {}
    plan.suite_source = suite
    cat = planner.catalog(fw)
    names = list(cat.file(suite).tests)
    if step.tests:
        missing = [t for t in step.tests if t not in names]
        if missing:
            plan.errors.append(f"{suite.name} has no test {', '.join(repr(t) for t in missing)} "
                               f"(its tests: {', '.join(names)})")
            return {}
    plan.tests = step.tests or names
    for test, items in step.skip.items():
        if test not in plan.tests:
            plan.errors.append(f"skip: {suite.name} has no test '{test}' in this step")
            return {}
        parts = components(cat.file(suite).tests[test])
        for item in items:
            if item["no"] > len(parts):
                plan.errors.append(f"skip: '{test}' has {len(parts)} lines, not {item['no']}: the test changed; "
                                   f"take the step again")
                return {}
            now = statement_text(parts[item["no"] - 1])
            if item.get("keyword") and " ".join(item["keyword"].split()) != " ".join(now.split()):
                plan.errors.append(f"skip: line {item['no']} of '{test}' is now '{now}', not '{item['keyword']}':"
                                   f" the test changed; choose the lines to leave out again")
                return {}
        plan.skip[test] = sorted({i["no"] for i in items})
    plan.usage = cat.test_usage(suite, plan.tests, plan.skip)
    sheet = datasheet.find_sheet(fw.data_folder(suite), suite.stem, fw.extension)
    if sheet is None:
        if plan.usage.reads:
            plan.warnings.append(f"the test has no data sheet ({fw.data_folder(suite) / (suite.stem + fw.extension)})"
                                 f": its columns come from this scenario only")
        return {}
    rows = datasheet.read_rows(sheet, fw.delimiter)
    if len(rows) < step.data_row:
        plan.errors.append(f"{sheet} has {len(rows)} row(s); data_row {step.data_row} was asked for")
        return {}
    plan.sources["(base sheet)"] = str(sheet)
    return rows[step.data_row - 1]


def _fixture_calls(plan, key):
    step, fw = plan.step, plan.framework
    calls = fixture_calls(step.fixtures[key] if key in step.fixtures else fw.keyword_steps.get(key))
    if calls is None:
        plan.errors.append(f"{key}: a keyword (\"Kw\"), a call ([\"Kw\", \"arg\"]) or several ([[...], [...]])")
        return []
    return calls


def _keywords(planner, plan, context):
    """Plans the generated suite of a keyword step; returns the columns of its arguments with references."""
    step, fw = plan.step, plan.framework
    names = fw.keywords
    cat = planner.catalog(fw)
    resources = []
    own = "resources" in step.fixtures         # the step's own (the scenario's), not the framework's settings
    for name in (step.fixtures.get("resources") if own else fw.keyword_steps.get("resources", [])) or []:
        path = inside(fw, name, plan, "resource") if own else (fw.root / name).resolve()
        if path is None:
            continue
        if not path.is_file():
            plan.errors.append(f"resource not found: {path}")
        else:
            resources.append(path)
    borrowed = []
    for call in step.calls:
        if not call.source:
            continue
        suite = inside(fw, call.source, plan, f"'{call.keyword}' source")
        if suite is None:
            continue
        if not suite.is_file():
            plan.errors.append(f"'{call.keyword}' was taken from {call.source}, which is not found")
            continue
        if suite not in borrowed:
            borrowed.append(suite)
            resources += [r for r in cat.file(suite).resources if r not in resources]
    plan.borrowed = borrowed
    for call in step.calls:
        found = cat.locate(call.keyword, preferred=[f for r in resources for f in cat.scope(r)] + borrowed)
        if not found:
            plan.warnings.append(f"'{call.keyword}' is in no resource of {fw.name}: it must come from a "
                                 f"library the imported resources import")
            continue
        if len(found) > 1 and found[0].file not in [f for r in resources for f in cat.scope(r)]:
            plan.warnings.append(f"'{call.keyword}' is defined in several files; using "
                                 f"{found[0].file.relative_to(fw.root)}")
        if found[0].file in borrowed:
            continue                                    # a keyword of the test suite: copied with it
        if found[0].file not in resources and not any(found[0].file in cat.scope(r) for r in resources):
            resources.append(found[0].file)
    scope = list(dict.fromkeys(borrowed + [f for r in resources for f in cat.scope(r)]))
    if cat.find(names["read"], scope) is None:
        data_resource = fw.root / names["data_resource"]
        if not data_resource.is_file():
            plan.errors.append(f"no {data_resource.name} in {data_resource.parent}: a step needs the test data "
                               f"keywords ({names['read']}, {names['write']})")
            return {}
        resources.append(data_resource.resolve())
        scope = list(dict.fromkeys(borrowed + [f for r in resources for f in cat.scope(r)]))
    plan.resources = resources

    usage = Usage()
    variables, secret_lines, counter, secret_names = {}, [], [0], {}
    quiet = [f"${{level}}=    {names['log_level']}    NONE", f"{names['log_level']}    ${{level}}"]

    def placeholder(arg, where):
        """A fixture argument: as written, or (with references) a variable of the step's variable file."""
        refs = refs_in(arg, context.step_ids)
        if not refs:
            return arg if arg != "" else "${EMPTY}"
        if len(refs) == 1 and refs[0].kind == "secret" and arg.strip() == "{{" + refs[0].text + "}}":
            counter[0] += 1
            name = f"e2e_secret_{counter[0]}"
            secret_lines.append(f"${{{name}}}=    {names['secret']}    {literal(refs[0].column)}")
            secret_names.setdefault(refs[0].column, where)
            return f"${{{name}}}"
        if any(r.kind == "secret" for r in refs):
            plan.errors.append(f"{where}: a {{{{secret:...}}}} must be the whole argument")
            return arg
        counter[0] += 1
        name = f"E2E_{where.upper()}_{counter[0]}"
        try:
            value, sources = context.resolve(arg, step.id)
        except RefError as error:
            plan.errors.append(f"{where}: {error}")
            return arg
        variables[name] = value
        plan.sources[f"${{{name}}}"] = ", ".join(sources)
        return f"${{{name}}}"

    for key in FIXTURE_KEYS:
        lines, secret_lines[:] = [], []
        calls = _fixture_calls(plan, key)
        fixture_usage = Usage()
        for call in calls:
            fixture_usage.merge(cat.call_usage(call[0], call[1:], scope))
            lines.append("    ".join([call[0]] + [placeholder(a, key) for a in call[1:]]))
        if key == "suite_setup" and not fixture_usage.initializes and names.get("initialize"):
            lines.insert(0, names["initialize"])
            fixture_usage.initializes = True
        usage.merge(fixture_usage)
        if secret_lines:
            lines = quiet[:1] + secret_lines + quiet[1:] + lines
        if lines:
            plan.fixtures[key] = lines

    # the test: the read keyword / the secret keyword for the arguments with references, then the calls
    reads, secrets, body, assigned = {}, [], [], {}
    arg_columns = {}
    for number, call in enumerate(step.calls, 1):
        usage.merge(cat.call_usage(call.keyword, call.args, scope))
        args = []
        for position, arg in enumerate(call.args, 1):
            refs = refs_in(arg, context.step_ids)
            whole = len(refs) == 1 and arg.strip() == "{{" + refs[0].text + "}}"
            if not refs:
                args.append(arg if arg != "" else "${EMPTY}")
                continue
            ref = refs[0]
            own = ref.column if ref.kind == "latest" or (ref.kind == "step" and ref.step == step.id) else None
            if whole and own in assigned:
                args.append(assigned[own])
            elif whole and ref.kind == "secret":
                name = f"e2e_secret_{len(secrets) + 1}"
                secrets.append(f"${{{name}}}=    {names['secret']}    {literal(ref.column)}")
                secret_names.setdefault(ref.column, call.keyword)
                args.append(f"${{{name}}}")
            elif any(r.kind == "secret" for r in refs):
                plan.errors.append(f"keyword {number} ({call.keyword}): a {{{{secret:...}}}} must be the whole "
                                   f"argument")
            else:
                column = ref.column if whole else f"{call.keyword} arg {position}"
                if column in arg_columns and arg_columns[column] != arg:
                    from qeip.name_words import words    # a clash gets a word, never a counter
                    column = words().with_word(column, lambda c: c in arg_columns and arg_columns[c] != arg)
                arg_columns[column] = arg
                if column not in reads:
                    reads[column] = f"${{e2e_{len(reads) + 1}}}"
                args.append(reads[column])
        assign = ""
        if call.assign:
            variable = f"${{e2e_return_{number}}}"
            assigned[call.assign] = variable
            assign = f"{variable}=    "
        body.append(assign + "    ".join([call.keyword] + args))
        if call.assign:
            body.append(f"{names['write']}    {literal(call.assign)}    {assigned[call.assign]}")
            usage.writes.setdefault(call.assign, call.keyword)
    lines = [f"{variable}=    {names['read']}    {literal(column)}" for column, variable in reads.items()]
    if secrets:
        lines += quiet[:1] + secrets + quiet[1:]
    plan.body = lines + body
    for column in reads:
        usage.reads.setdefault(column, "keyword argument")
    for name, where in secret_names.items():
        usage.secrets.setdefault(name, where)
    plan.usage = usage
    plan.variables.update(variables)
    return arg_columns


def problem(fw, plan):
    """The framework's Python, when it names one that is not there."""
    python = Path(fw.python)
    if python.is_absolute() and not python.is_file():
        return f"the Python of {fw.name} is not found: {fw.python}"
    return None


# ============================================================
# The run
# ============================================================

def run_step(runner, plan, step_dir):
    """Writes the step's files, runs robot in the framework's folder; returns (produced, data row after, rc,
    output.xml or None)."""
    from e2e import suites
    from e2e.options import headed
    fw, step = plan.framework, plan.step
    suite, sheet = suites.prepare(plan, runner.scenario, step_dir)
    produced_file = step_dir / "outputs.jsonl"
    produced_file.unlink(missing_ok=True)
    capture_file = step_dir / "capture.json"
    capture = step.capture and not runner.dryrun  # a dry run sets no variables
    if capture:
        capture_file.write_text(json.dumps(step.capture, indent=2) + "\n", encoding="utf-8")
    listener_file = step_dir / "listener.json"   # the data library's keyword the listener watches (the family's)
    listener_file.write_text(json.dumps({k: fw.keywords.get(k) for k in LISTENER_KEYS}, indent=2) + "\n",
                             encoding="utf-8")
    variables_file = step_dir / "variables.json"
    variables_file.write_text(json.dumps(plan.variables, indent=2, ensure_ascii=False, default=str) + "\n",
                              encoding="utf-8")
    listener = f"{LISTENER};{produced_file};{capture_file if capture else ''};{listener_file}"
    command = [fw.python, "-m", "robot", "--outputdir", str(step_dir), "--output", "output.xml",
               "--log", "NONE", "--report", "NONE",
               "--name", f"{step_dir.name} ({fw.name})", "--listener", listener,
               "--variablefile", str(variables_file)]
    secrets_file = None
    try:
        if plan.secret_variables:
            handle, secrets_file = tempfile.mkstemp(prefix="e2e-", suffix=".json")
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump(plan.secret_variables, f)
            command += ["--variablefile", secrets_file]
        if runner.dryrun:
            command.append("--dryrun")
        options = fw.robot_options + step.robot_options + runner.robot_options
        command += options
        if runner.browser == "headed" and headed(options) is None:
            command += ["--variable", "HEADLESS:False"]
        for test in plan.tests or []:
            command += ["--test", test.replace("[", "[[]")]
        command.append(str(suite))
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        command, env = selfheal.apply(runner, plan, step_dir, command, env)   # ticked: healed as a Run job's test is
        runner.out.flush()
        rc = runner._robot(command, fw.root, env)
    finally:
        if secrets_file:
            Path(secrets_file).unlink(missing_ok=True)
    produced = {}
    if produced_file.is_file():
        for line in produced_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                produced[item["column"]] = item["value"]
    rows = datasheet.read_rows(sheet, fw.delimiter) if sheet.is_file() else []
    output = step_dir / "output.xml"
    return produced, rows[0] if rows else {}, rc, output if output.is_file() else None


# ============================================================
# The Library
# ============================================================

def catalog_items(name, fw):
    """Every test of the framework's suites and every keyword of its resources (ignored files left out), with what
    each reads and writes ("usage"); and messages for files that cannot be read."""
    from e2e.workbook import TEST_SEPARATOR, documentation, returns
    cat = Catalog(fw.root, fw.ignore, fw.keywords)
    found, messages = [], []
    for suite, tests in cat.tests():
        rel = Path(suite).relative_to(fw.root).with_suffix("").as_posix()
        for test in tests:
            try:
                usage = cat.test_usage(suite, [test])
                parts = cat.components(suite, test)
            except Exception as error:  # a file that does not parse
                messages.append(("WARNING", name, f"{rel}: {error}"))
                continue
            found.append({"type": "Test", "name": f"{rel}{TEST_SEPARATOR}{test}", "file": rel + ".robot", "args": [],
                          "usage": usage, "returns": False, "doc": documentation(cat.file(suite).tests[test]),
                          "components": parts})
    for keyword, file in cat.keyword_names():
        kw = next(k for k in cat.file(file).keywords if k.name == keyword)
        try:
            usage = cat.keyword_usage(kw)
        except Exception as error:
            messages.append(("WARNING", name, f"{keyword}: {error}"))
            continue
        args = []
        for spec in kw.arguments:
            arg, _, default = re.sub(r"^[$@&]\{([^}]+)\}", r"\1", spec).partition("=")
            args.append({"name": arg + (" (several)" if spec.startswith("@{") else ""),
                         "default": default if "=" in spec else None})
        found.append({"type": "Keyword", "name": keyword, "file": Path(file).relative_to(fw.root).as_posix(),
                      "args": args, "usage": usage, "returns": returns(kw), "doc": documentation(kw.node)})
    return found, messages


def stamp(fw):
    """What the Library of a Robot framework is read from: its Robot files and their times."""
    files = Catalog(fw.root).robot_files() if fw.root.is_dir() else []
    return f"{len(files)}:{max((f.stat().st_mtime for f in files), default=0)}"


def evidence(fw):
    """What the missed-step checks (e2e/step_checks.py) learn from the framework: each test with its application and
    its calls in order, its setup first (the test's own [Setup], else its suite's Test Setup); each keyword of its
    resources with its file, application, argument names and the page elements its calls name (the family's
    checks.element_ref)."""
    cat = shared(fw.root, fw.ignore, fw.keywords)
    rule = (fw.family.get("checks") or {}).get("element_ref")
    ref = re.compile(rule) if rule else None
    rel = lambda path: Path(path).resolve().relative_to(fw.root.resolve()).as_posix()      # noqa: E731
    tests, keywords = [], []
    for suite, names in cat.tests():
        rf = cat.file(suite)
        suite_setup = [{"name": f.name, "args": list(f.args), "setup": True} for f in rf.fixtures
                       if type(f).__name__ == "TestSetup" and f.name]
        for name in names:
            node = rf.tests[name]
            own = [{"name": s.name, "args": list(s.args), "setup": True} for s in node.body
                   if type(s).__name__ == "Setup" and s.name]
            body = [{"name": c.keyword, "args": list(c.args), "setup": False} for c in components(node)
                    if type(c).__name__ == "KeywordCall"]
            tests.append({"file": rel(suite), "name": name, "app": fw.application(suite),
                          "calls": (own or suite_setup) + body})
    for keyword, file in cat.keyword_names():
        kw = next(k for k in cat.file(file).keywords if k.name == keyword)
        elements = [m.group(1) for node in ast.walk(kw.node) if type(node).__name__ == "KeywordCall"
                    for arg in node.args for m in [ref.match(arg) if ref else None] if m]
        keywords.append({"name": keyword, "file": rel(file), "app": fw.application(file),
                         "args": [re.sub(r"^[$@&]\{([^}]+)\}", r"\1", a).partition("=")[0] for a in kw.arguments],
                         "elements": list(dict.fromkeys(elements))})
    return {"tests": tests, "keywords": keywords}
