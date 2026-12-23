"""Planning a scenario, split out of runner.py: the plan of each step with its data, the precheck, the plan printout,
the data-sheet template and what the data needs, and where a run starts and ends. runner re-exports every name."""
import json
import re
import sys
from pathlib import Path

from e2e import datasheet, secret_columns, step_kinds
from e2e.config import project_folder, scenario_rows
from e2e.groups import last_values
from e2e.locks import running
from e2e.planner import (MISSING, Planner, expected, unread_message, unread_values, varying_defaults,
                         varying_message)
from e2e.refs import Context, Pending, refs_in


def masked(column, value):
    return secret_columns.masked(column, value)


def shown(value):
    if value is None:
        return ""
    return str(value)


# ---------------------------------------------------------------- plan

def new_context(scenario, row, frameworks, environment=None):
    """The values of one run: the scenario's data row, its shared fields and the same fields of fields.json;
    environment: the one chosen for the run (GAP-26), for every step that names none of its own."""
    from e2e import config as settings
    context = Context(row, [s.id for s in scenario.steps], {s.id: s.framework for s in scenario.steps},
                      settings.parsed_same_fields(frameworks), scenario.shared)
    context.environment = environment or None
    return context


def plan_scenario(scenario, frameworks, config, row=1, values=None, environment=None):
    """The plans of the scenario's steps for one data row, nothing run: earlier steps' values are Pending.
    values: this run's values over the row, as a run with them would have; environment: the run's."""
    sheet, rows = scenario_rows(scenario, config)
    rows = [{**r, **(values or {})} for r in rows]
    if not 1 <= row <= len(rows):
        raise ValueError(f"the scenario data has {len(rows)} row(s); row {row} was asked for")
    planner = Planner(frameworks)
    context = new_context(scenario, rows[row - 1], frameworks, environment)
    plans = []
    for step in scenario.steps:
        plan = planner.plan(step, context, planning=True)
        plans.append(plan)
        context.record(step.id, expected(plan), plan.sheet)
    return sheet, rows, plans


# ---------------------------------------------------------------- the check before a run

def precheck(scenario, frameworks, config, rows=None, start=None, until=None, results_root=None, values=None,
             environment=None, edition=None, hidden=None):
    """Every step a run would run, planned for every chosen data row before anything runs (a live run is not
    started while this finds a problem): the step's files and framework, the values it reads (none missing), the
    values it is given (each under a column its test reads: planner.unread_values), no value taken from a data
    sheet default the build found differs between runs (planner.varying_defaults),
    the secrets it needs (set on this machine), its {{references}} (each resolvable, and none to a value's name a
    build moved to another step of its test until a person confirms its Re-link: moved_names). A step not run
    (commented out, before the start) gives what it gave in the last run that passed it, as in the run
    (results_root: the Results folder; None: nothing; hidden: as e2e.groups.visible, another project's runs left out, NEW-215). values: this
    run's values over every row, as the run will have them.
    Returns {ok, rows, steps, environments, data, problems: [{rows, no, step, framework, message}], warnings}."""
    problems, warnings = {}, {}
    out = {"ok": False, "rows": [], "steps": 0, "environments": [], "data": "", "problems": [], "warnings": []}

    def note(found, row, number, step, message):
        key = (number, getattr(step, "id", "") if step else "", message)
        entry = found.setdefault(key, {"rows": [], "no": number, "step": key[1],
                                       "framework": getattr(step, "framework", "") if step else "",
                                       "title": getattr(step, "title", "") if step else "", "message": message})
        if row is not None and row not in entry["rows"]:
            entry["rows"].append(row)

    def finish():
        out["problems"], out["warnings"] = list(problems.values()), list(warnings.values())
        out["ok"] = not out["problems"]
        return out

    try:
        sheet, data_rows = scenario_rows(scenario, config)
    except Exception as error:  # noqa: BLE001 - a data sheet that cannot be read: said, nothing run
        note(problems, None, None, None, f"the scenario's test data cannot be read: {error}")
        return finish()
    out["data"] = sheet.name if sheet else ""
    data_rows = [{**r, **(values or {})} for r in data_rows]
    numbers = list(dict.fromkeys(int(n) for n in rows)) if rows else list(range(1, len(data_rows) + 1))
    for n in [n for n in numbers if not 1 <= n <= len(data_rows)]:
        note(problems, None, None, None, f"there is no data row {n}: the test data has {len(data_rows)} row(s)")
    numbers = [n for n in numbers if 1 <= n <= len(data_rows)]
    out["rows"] = numbers
    try:
        first = start_index(scenario, start)
        end = end_index(scenario, until, first)
    except ValueError as error:
        note(problems, None, None, None, str(error))
        return finish()
    from e2e import api_steps
    refused = api_steps.scenario_message(scenario, config, environment, first, end, edition)
    if refused:                                 # DEC-07: a server no list allows: the one message, first
        out["hosts_message"] = refused
        note(problems, None, None, None, refused)
    earlier = last_values(scenario.name, results_root, hidden=hidden) if results_root else {}
    planner = Planner(frameworks)
    from e2e import config as settings
    same_fields = settings.parsed_same_fields(frameworks)
    environments, steps = set(), set()
    ids = [s.id for s in scenario.steps]
    branches = {b["first"]: b for b in getattr(scenario, "flow", None) or [] if b["kind"] == "if"}
    for n in numbers:
        context = new_context(scenario, data_rows[n - 1], frameworks, environment)
        for number, step in enumerate(scenario.steps, 1):
            branch = branches.get(number - 1)
            if branch and branch["first"] < first <= branch["last"]:     # a start inside it (BUG-76)
                missing = unresolved(branch["condition"], context)
                if missing:
                    note(problems, n, first + 1, scenario.steps[first], inside_branch(scenario, first, branch, missing))
            if step.disabled or not first <= number - 1 <= end:
                last = earlier.get(n, {}).get(step.id)
                if last:
                    context.record(step.id, last["produced"], last["data"])
                continue
            steps.add(number)
            kind = step_kinds.of_step(step)
            fw = frameworks.get(step.framework) if kind is None else kind.framework
            if fw is None:
                note(problems, n, number, step, f"the framework '{step.framework}' is not in frameworks.json")
                context.record(step.id, {}, {})
                continue
            try:
                plan = planner.plan(step, context, planning=True)
            except Exception as error:  # noqa: BLE001 - an unreadable suite or data file
                note(problems, n, number, step, f"the step cannot be planned: {type(error).__name__}: {error}")
                context.record(step.id, {}, {})
                continue
            for error in plan.errors:
                note(problems, n, number, step, error)
            missing = [c for c, source in plan.sources.items() if source == MISSING]
            for column in missing:
                note(problems, n, number, step, f"'{column}' has no value: VALIQE can take it from an earlier "
                                                f"step, or re-link it to a column of the test data")
            for name in _secrets_of(step, plan, ids):
                if fw.secret(name) is None:
                    variable = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
                    note(problems, n, number, step, f"the secret '{name}' is not set on this machine (environment "
                                                    f"variable {variable}, or the .env file of {fw.name})")
            for item in unread_values(plan, same_fields) if kind is None else ():     # NEW-128
                note(problems, n, number, step, unread_message(number, step, item))
            for column in varying_defaults(plan) if kind is None else ():              # NEW-254
                note(problems, n, number, step, varying_message(number, step, column))
            if plan.ok:
                problem = _framework_problem(fw, plan)
                if problem:
                    note(problems, n, number, step, problem)
            for warning in plan.warnings:
                if not any(f"'{c}'" in warning for c in missing) and not warning.startswith("secret '"):
                    note(warnings, n, number, step, warning)
            environment = plan.sheet.get("Environment")
            if environment not in (None, "") and not isinstance(environment, Pending):
                environments.add(str(environment))
            if kind is not None and step.environment:     # a step of its own environment gates the run too (GAP-65)
                environments.add(str(step.environment))
            context.record(step.id, expected(plan) if plan.ok else {}, plan.sheet if plan.ok else {})
    for number, message in moved_names(scenario, frameworks):      # NEW-253: never another step's value unasked
        if number in steps:
            note(problems, None, number, scenario.steps[number - 1], message)
    out["steps"] = len(steps)
    out["environments"] = sorted(environments)
    return finish()


def moved_names(scenario, frameworks):
    """[(step number, message)]: each step that takes a value by a name a build moved to another step of the giving
    test (NEW-253) - by a reference or by the giver's capture - until a person confirms its Re-link (the check's own
    "values" message, e2e/step_checks.renamed_messages): the name still resolves, to the other step's value."""
    from e2e.step_checks import renamed_messages
    try:
        content = json.loads(Path(scenario.file).read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return []
    out = []
    for message in renamed_messages(scenario.steps, frameworks, content if isinstance(content, dict) else {}):
        for move in message.get("moved") or []:
            for index in move["steps"]:
                out.append((index + 1, f"it takes '{move['name']}', a name its giving test's step {move['from']} "
                                       f"handed a value on under, which its step {move['to']} hands on now: the run "
                                       f"would read the other step's value - confirm the Re-link of the check first"))
    return out


def _secrets_of(step, plan, ids):
    """The secrets a step needs: {{secret:Name}} in its variables, arguments and fixtures, and the Get Secret names
    its test reads."""
    texts = list(step.variables.values()) + [a for call in step.calls or [] for a in call.args]
    kind = step_kinds.of_step(step)
    if kind is not None:
        texts += kind.texts_of(step)
    for value in step.fixtures.values():
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, list):
            texts += [a for v in value for a in ([v] if isinstance(v, str) else v if isinstance(v, list) else [])]
    names = [r.column for text in texts if isinstance(text, str) for r in refs_in(text, ids) if r.kind == "secret"]
    return list(dict.fromkeys(names + list(plan.usage.secrets)))


def _framework_problem(fw, plan):
    """What keeps a planned step's framework from running on this machine (its family's adapter says: the Python of
    a Robot framework, the node_modules of a Playwright one...). None when nothing is missing."""
    return fw.adapter.problem(fw, plan)


def print_plan(scenario, sheet, rows, plans, out=sys.stdout):
    def say(text=""):
        print(text, file=out)

    say(f"Scenario  {scenario.name}  ({scenario.file})")
    say(f"Data      {sheet or 'the scenario file only'}: {len(rows)} row(s)")
    for number, plan in enumerate(plans, 1):
        step = plan.step
        what = (f"test {plan.suite_source.relative_to(plan.framework.root).as_posix() if plan.suite_source else step.test}"
                + (f" :: {', '.join(plan.tests)}" if plan.tests else "")) if plan.kind == "test" else \
            "keywords " + " -> ".join(c.keyword for c in step.calls)
        say()
        say(f"{number:>2}. {step.id}  [{plan.framework.name}]  {what}")
        if plan.sources.get("(base sheet)"):
            say(f"    base data sheet: {plan.sources['(base sheet)']}")
        if plan.columns:
            width = max(len(c) for c in plan.columns)
            for column in plan.columns:
                value = masked(column, plan.sheet.get(column))
                say(f"    {column:<{width}}  {shown(value)[:60]:<30}  <- {plan.sources.get(column, '')}")
        for name, value in list(plan.variables.items()) + list(plan.secret_variables.items()):
            say(f"    ${{{name}}} = {shown(masked(name, value))[:60]}   <- {plan.sources.get('${' + name + '}', 'step')}")
        if plan.outputs:
            say(f"    produces: {', '.join(plan.outputs)}")
        if plan.usage.secrets:
            say(f"    secrets: {', '.join(plan.usage.secrets)}")
        for warning in plan.warnings:
            say(f"    WARNING  {warning}")
        for error in plan.errors:
            say(f"    ERROR    {error}")
    problems = sum(len(p.errors) for p in plans)
    missing = sum(1 for p in plans for s in p.sources.values() if s == MISSING)
    say()
    say(f"{len(plans)} step(s), {problems} error(s), {missing} missing value(s), "
        f"{sum(len(p.warnings) for p in plans)} warning(s)")
    return problems


def plan_json(scenario, sheet, rows, plans):
    """The plan as data (python -m e2e plan --json, for a Teams listener...): for each step what it runs, each column
    with its value (secrets masked) and where it comes from, what it produces, its errors and warnings."""
    steps = []
    for number, plan in enumerate(plans, 1):
        step = plan.step
        steps.append({
            "number": number, "id": step.id, "title": step.title,
            "framework": getattr(plan.framework, "name", step.framework), "kind": plan.kind,
            "test": step.test, "tests": list(plan.tests or step.tests or []),
            "keywords": [c.keyword for c in (step.calls or [])], "disabled": bool(step.disabled),
            "columns": [{"name": c, "value": shown(masked(c, plan.sheet.get(c))),
                         "source": str(plan.sources.get(c) or ""), "reads": c in plan.usage.reads,
                         "writes": c in plan.usage.writes, "secret": secret_columns.is_secret(c)} for c in plan.columns],
            "produces": list(plan.outputs), "errors": list(plan.errors), "warnings": list(plan.warnings)})
    return {"scenario": scenario.name, "description": scenario.description, "tags": list(scenario.tags or []),
            "data": str(sheet or ""), "rows": len(rows), "steps": steps}


FIRST = ("Environment", "Identifier")          # the first columns of every data sheet, as in the frameworks


def template(scenario, frameworks, config, fmt=None):
    """The scenario's data sheet, Test Data/<scenario>.<ext>, in the frameworks' format (sheet Data, Environment and
    Identifier first): the columns its steps need from outside the scenario (MISSING in the plan, or taken from the
    scenario data). An existing sheet keeps its rows and values: only the columns it lacks are added. An Excel sheet
    also gets a Requirements sheet (which step needs each column); a JSON sheet holds Data only.
    Returns (file, columns added, columns needed)."""
    from e2e import config as settings
    existing, rows, needed = data_needs(scenario, frameworks, config)
    if existing is None:
        ext = datasheet.extension(fmt or config.get("TEST_DATA_FORMAT", "json"))
        target = settings.project_folder() / "Test Data" / f"{scenario.file.stem}{ext}"
        current, values = [], [dict(rows[0])]
    else:
        target = existing
        values = datasheet.read_rows(existing, config.get("DATA_DELIMITER", ","))
        current = list(dict.fromkeys(c for row in values for c in row))
    added = [c for c in needed if c not in current]
    columns = current + added + [c for c in rows[0] if c not in current and c not in added]
    columns = list(FIRST) + [c for c in columns if c not in FIRST]
    new_columns = [c for c in columns if c not in current]
    if target.exists() and target.suffix.lower() == ".xlsx":
        _add_excel_columns(target, new_columns)
    elif target.exists():
        _add_json_columns(target, new_columns)
    else:
        datasheet.write_sheet(target, values or [{}], columns)
    _requirements(target, needed, values[0] if values else {})
    return target, added, list(needed)


def data_needs(scenario, frameworks, config):
    """(its data sheet or None, the scenario's data rows, {column: [which step needs it]}): the columns the scenario
    needs from outside (MISSING in the plan, taken from the scenario data by name, or named by a {{reference}})."""
    existing, rows, plans = plan_scenario(scenario, frameworks, config)
    needed = {}
    for plan in plans:
        for column in plan.columns:
            source = plan.sources.get(column) or ""
            # MISSING, or filled from the scenario data by its name (not a keyword argument's own column)
            if source == MISSING or source == "scenario data" and plan.usage.reads.get(column) != "keyword argument":
                where = f"{plan.step.id} ({plan.framework.name}): {plan.usage.reads.get(column, 'its data')}"
                needed.setdefault(column, []).append(where)
    # columns the steps' {{references}} take from the scenario data: {{scenario.X}}, and {{X}} no step produces
    produced = {c for plan in plans for c in plan.outputs}
    ids = [s.id for s in scenario.steps]
    for key, text in scenario.shared.items():
        for ref in refs_in(text, ids):
            if ref.kind == "scenario" or (ref.kind == "latest" and ref.column not in produced):
                needed.setdefault(ref.column, []).append(f"one value for every step ({key})")
    for step in scenario.steps:
        kind = step_kinds.of_step(step)
        if kind is not None:
            for text in kind.texts_of(step):
                for ref in refs_in(text, ids):
                    if ref.kind == "scenario" or (ref.kind == "latest" and ref.column not in produced):
                        needed.setdefault(ref.column, []).append(f"{step.id} ({kind.label}): {{{{{ref.text}}}}}")
            continue
        fw = frameworks[step.framework]
        texts = list(step.data.values()) + list(step.variables.values())
        texts += [a for call in step.calls or [] for a in call.args]
        if step.kind == "keyword":
            for key in ("suite_setup", "suite_teardown", "test_setup", "test_teardown"):
                value = step.fixtures.get(key, fw.keyword_steps.get(key)) or []
                texts += [value] if isinstance(value, str) else [a for v in value for a in ([v] if isinstance(v, str) else v)]
        for text in texts:
            for ref in refs_in(text, ids):
                if ref.kind == "scenario" or (ref.kind == "latest" and ref.column not in produced):
                    needed.setdefault(ref.column, []).append(f"{step.id} ({step.framework}): {{{{{ref.text}}}}}")
    return existing, rows, needed


def _add_json_columns(target, columns):
    """New (empty) fields in every row of sheet Data of an existing JSON file, Environment and Identifier first: its
    values (lists too) stay as they are."""
    content = json.loads(target.read_text(encoding="utf-8-sig"))
    rows = []
    for row in content.get(datasheet.SHEET, []):
        ordered = {c: row.get(c, "") for c in FIRST}
        ordered.update({k: v for k, v in row.items() if k not in FIRST})
        for column in columns:
            ordered.setdefault(column, "")
        rows.append(ordered)
    content[datasheet.SHEET] = rows
    target.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _add_excel_columns(target, columns):
    """New header cells at the end of sheet Data of an existing workbook: its rows, formats and other sheets stay."""
    import openpyxl
    from openpyxl.styles import Font
    book = openpyxl.load_workbook(target)
    sheet = book[datasheet.SHEET]
    last = max((c.column for c in sheet[1] if c.value not in (None, "")), default=0)
    for offset, column in enumerate(columns, 1):
        sheet.cell(row=1, column=last + offset, value=column).font = Font(bold=True)
    datasheet.as_text(sheet)                                # a column name never becomes a formula
    book.save(target)


def _requirements(target, needed, row):
    """Sheet Requirements of an Excel data sheet: each column the scenario needs, which step reads it, and whether
    the sheet has a value for it (the runner and the frameworks read sheet Data only). A JSON sheet is the frameworks'
    format, {"Data": [...]} and nothing else: a Requirements list an earlier version wrote there is taken out."""
    if target.suffix.lower() == ".json":
        content = json.loads(target.read_text(encoding="utf-8-sig"))
        if isinstance(content, dict) and "Requirements" in content:
            del content["Requirements"]
            target.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return
    import openpyxl
    from openpyxl.styles import Font
    book = openpyxl.load_workbook(target)
    if "Requirements" in book.sheetnames:
        del book["Requirements"]
    sheet = book.create_sheet("Requirements")
    sheet.append(["Column", "Needed by (step: keyword that reads it)", "Has a value"])
    for c in sheet[1]:
        c.font = Font(bold=True)
    for column, where in needed.items():
        sheet.append([column, "; ".join(where), "Yes" if row.get(column) not in (None, "") else "No: fill it in"])
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 70
    datasheet.as_text(sheet)                                # column names and steps stay text, never formulas
    book.save(target)


class StartRefused(ValueError):
    """A run that cannot start from the step asked for (inside a loop, or inside a branch nothing decides)."""


def start_index(scenario, start, notes=None):
    """The index (from 0) of the step a run starts from: start is its number (from 1) or its id; None: 0.
    A step inside a loop, after its first step, starts from the loop's first step instead (NEW-11): its rounds are
    counted from the loop's start, so the loop begins with its own state reset (round 1); the change is added to
    notes (plain words) when a list is given."""
    if start in (None, "", 0, "0"):
        return 0
    ids = [s.id for s in scenario.steps]
    if str(start) in ids:
        index = ids.index(str(start))
    elif str(start).isdigit() and 1 <= int(start) <= len(ids):
        index = int(start) - 1
    else:
        raise ValueError(f"no step '{start}' to start from (steps 1 to {len(ids)}: {', '.join(ids)})")
    for loop in getattr(scenario, "flow", None) or []:
        if loop["kind"] != "if" and loop["first"] < index <= loop["last"]:
            if notes is not None:
                notes.append(f"Rerun from step {index + 1} ({ids[index]}), which is inside the loop of flow {loop['no']}: "
                             f"the run starts from the loop's first step, {loop['first'] + 1} ({ids[loop['first']]}), "
                             f"with the loop's rounds reset to round 1, because the rounds cannot be counted from the middle.")
            index = loop["first"]
            break
    return index


def inside_branch(scenario, start, branch, missing):
    """Why a run cannot start from the step at index start, inside a branch nothing decides."""
    ids = [s.id for s in scenario.steps]
    return (f"the run cannot start from step {start + 1} ({ids[start]}): it is inside the branch of flow "
            f"{branch['no']}, which is decided at step {branch['first'] + 1} ({ids[branch['first']]}), and no earlier "
            f"run gave {', '.join(missing)}: start from step {branch['first'] + 1} or before it")


def unresolved(condition, context):
    """The references of a condition that nothing has given a value for yet (in the run's context)."""
    from e2e.refs import RefError
    if "all" in condition or "any" in condition:
        return [m for c in condition.get("all") or condition.get("any") for m in unresolved(c, context)]
    if "not" in condition:
        return unresolved(condition["not"], context)
    missing = []
    for key in ("value", "to"):
        try:
            context.resolve(condition.get(key, ""), None, secret=None, after=True)
        except RefError:
            missing.append(str(condition.get(key)))
    return missing


def end_index(scenario, until, start=0):
    """The index (from 0) of the step a run ends with: until is its number (from 1) or its id; None: the last step.
    It is not before the step the run starts from (start, an index)."""
    ids = [s.id for s in scenario.steps]
    if until in (None, "", 0, "0"):
        return len(ids) - 1
    if str(until) in ids:
        end = ids.index(str(until))
    elif str(until).isdigit() and 1 <= int(until) <= len(ids):
        end = int(until) - 1
    else:
        raise ValueError(f"no step '{until}' to execute until (steps 1 to {len(ids)}: {', '.join(ids)})")
    if end < start:
        raise ValueError(f"the run cannot end at step {end + 1}: it starts from step {start + 1}")
    return end
