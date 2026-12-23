"""The Excel front end's side in Python (Execute Robot Scripts.xlsm, its buttons call `python -m e2e excel ...`).

The workbook and Python exchange .xlsx files: a button saves a copy of the workbook for Python to read (the
Scenario Builder sheet), Python writes its answer to an .xlsx the button copies into a sheet. So Python never opens
the workbook itself, and the logic stays here, tested, while the macros only move values.

Scenario Builder sheet, as Python reads it:
    column A labels, column B values above the step table: Scenario Name, Description, Tags, Stop On Failure,
    Scenario Data ("Column = value" lines), Loaded From
    the step table: the row whose column A is "Step ID", then one row per keyword or test
        Step ID          rows with the same Step ID, one under the other, are one step (keywords: run in one test,
                         one login; tests: several tests of one suite); an empty Step ID is a step of its own
        Framework, Type  Keyword or Test
        Test / Keyword   a keyword name, or "<suite path without .robot> :: <test name>" (as the Library lists it)
        Arg 1..Arg 8     keyword arguments, Robot syntax, {{references}} allowed
        Save Result As   the column a keyword's return value is saved in (assign)
        Data, Variables, Capture    "Name = value" lines (or separated by ;)
        Environment, Identifier, Notes
"""
import difflib
import json
import re
import tempfile
from pathlib import Path

from e2e import datasheet
from e2e.catalog import components, norm, shared
from e2e import step_kinds
from e2e.config import RUN_RULES, SCENARIO_KEPT, ConfigError, project_folder, load_scenario, read_json
from e2e.planner import MISSING
from e2e.runner import masked, plan_scenario
from e2e.secret_columns import argument_name, is_secret
from e2e.versions import name_problem as versions_name_problem

BUILDER = "Scenario Builder"
FIELDS = ("Scenario Name", "Description", "Tags", "Stop On Failure", "Scenario Data", "Loaded From")
ARGS = 8
COLUMNS = (["Step ID", "Framework", "Type", "Test / Keyword"] + [f"Arg {i}" for i in range(1, ARGS + 1)]
           + ["Save Result As", "Data", "Variables", "Capture", "Environment", "Identifier", "Notes"])
TEST_SEPARATOR = " :: "
SUITE_FILE = re.compile(r"\.(robot|[cm]?[jt]sx?)$", re.I)     # a suite path with its file type (Playwright specs)
SIMILAR = 0.8


def cell(value):
    return (datasheet.text(value) or "").strip()


def write_book(path, sheets):
    """sheets: {name: (columns, rows)}; rows are lists or dicts (by column)."""
    import openpyxl
    from openpyxl.styles import Font
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, (columns, rows) in sheets.items():
        sheet = book.create_sheet(name[:31])
        sheet.append(list(columns))
        for c in sheet[1]:
            c.font = Font(bold=True)
        for row in rows:
            values = [row.get(c) for c in columns] if isinstance(row, dict) else list(row)
            sheet.append(["" if v is None else v if isinstance(v, (int, float)) else str(v) for v in values])
        datasheet.as_text(sheet)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    book.save(path)
    return path


def messages_sheet(messages):
    return ("Level", "Where", "Message"), messages


# ---------------------------------------------------------------- library

def summary(args, reads, writes):
    parts = []
    if args:
        parts.append("Args: " + ", ".join(args))
    if reads:
        parts.append("Reads: " + ", ".join(reads))
    if writes:
        parts.append("Writes: " + ", ".join(writes))
    return " | ".join(parts)


def documentation(node):
    for item in getattr(node, "body", []):
        if type(item).__name__ == "Documentation":
            return " ".join(item.value.split())[:300]
    return ""


def catalog_items(frameworks):
    """Every test and keyword of the frameworks (ignored files left out), sorted by framework, type and name, as
    dictionaries: id, framework, type (Test / Keyword), name (a test: "<suite path> :: <test>"), file, args
    ([{name, default}]), reads, writes, returns, doc; a test also its components (Catalog.components). And messages
    for files that cannot be read."""
    items, messages = [], []
    for name, fw in frameworks.items():
        if not fw.root.is_dir():
            messages.append(("ERROR", name, f"framework folder not found: {fw.root}"))
            continue
        found, more = fw.adapter.catalog_items(name, fw)     # its family's adapter (e2e/families.py)
        messages += more
        for item in sorted(found, key=lambda f: (f["type"] != "Keyword", f["name"].lower())):
            usage = item.pop("usage")
            item.update(id=f"{name}|{item['type']}|{item['name']}", framework=name, reads=list(usage.reads),
                        writes=list(usage.writes))
            items.append(item)
    return items, messages


def library(frameworks):
    """Every test and keyword of the frameworks, sorted by framework, type and name (the Builder's lists need each
    framework's keywords in one block)."""
    items, messages = catalog_items(frameworks)
    rows = []
    for item in items:
        args = [a["name"] + (f"={a['default']}" if a["default"] is not None else "") for a in item["args"]]
        rows.append({"Key": item["id"], "Framework": item["framework"], "Type": item["type"], "Name": item["name"],
                     "File": item["file"], "Arguments": ", ".join(args), "Reads": ", ".join(item["reads"]),
                     "Writes": ", ".join(item["writes"]), "Documentation": item["doc"],
                     "Group": f"{item['framework']}|{item['type']}",
                     "Summary": summary(args, item["reads"], item["writes"])})
    columns = ("Key", "Framework", "Type", "Name", "File", "Arguments", "Reads", "Writes", "Documentation", "Group",
               "Summary")
    framework_rows = [{"Framework": n, "Path": str(f.root), "Found": "Yes" if f.root.is_dir() else "No"}
                      for n, f in frameworks.items()]
    return {"Library": (columns, rows), "Frameworks": (("Framework", "Path", "Found"), framework_rows),
            "Messages": messages_sheet(messages)}


def scenario_list(frameworks):
    rows = []
    for file in sorted((project_folder() / "Scenarios").glob("*.json")):
        try:
            content = read_json(file, "Scenario")
            steps = content.get("steps", [])
            row = {"Scenario": file.stem, "Name": content.get("name", file.stem),
                   "Description": content.get("description", ""), "Steps": len(steps),
                   "Frameworks": ", ".join(dict.fromkeys(s.get("framework", "") for s in steps))}
        except ConfigError as error:
            row = {"Scenario": file.stem, "Description": f"ERROR: {error}"}
        data = datasheet.find_sheet(project_folder() / "Test Data", file.stem)
        row["Test Data"] = data.name if data else ""
        rows.append(row)
    return {"Scenarios": (("Scenario", "Name", "Description", "Steps", "Frameworks", "Test Data"), rows)}


# ---------------------------------------------------------------- Builder <-> scenario

def pairs(text, where, messages):
    """'Name = value' lines (or ;-separated) as a dictionary."""
    result = {}
    for part in re.split(r"[\r\n;]+", text or ""):
        if not part.strip():
            continue
        if "=" not in part:
            messages.append(("ERROR", where, f"'{part.strip()}' is not 'Name = value'"))
            continue
        key, value = part.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def lines(values):
    return "\n".join(f"{k} = {v}" for k, v in (values or {}).items())


def read_builder(workbook):
    """(fields, step rows) of the Builder sheet of a saved copy of the workbook."""
    import openpyxl
    book = openpyxl.load_workbook(workbook, read_only=True, data_only=True, keep_vba=False)
    try:
        if BUILDER not in book.sheetnames:
            raise ConfigError(f"the workbook has no sheet '{BUILDER}'")
        cells = [list(r) for r in book[BUILDER].iter_rows(values_only=True)]
    finally:
        book.close()
    fields, header, rows = {}, None, []
    for number, row in enumerate(cells, 1):
        first = cell(row[0]) if row else ""
        if header is None:
            if first == "Step ID":
                header = [cell(v) for v in row]
            elif first in FIELDS:
                fields[first] = cell(row[1]) if len(row) > 1 else ""
            continue
        values = {h: cell(v) for h, v in zip(header, row) if h}
        if any(values.get(c) for c in COLUMNS if c != "Notes"):
            values["_row"] = number          # the sheet row (the form writes there)
            rows.append(values)
    if header is None:
        raise ConfigError(f"the '{BUILDER}' sheet has no step table (a row starting with 'Step ID')")
    return fields, rows


def arg_count(row):
    """How many "Arg n" columns a row has: the sheet's 8, or more (the page gives a keyword all its arguments)."""
    numbers = [int(k[4:]) for k in row if k.startswith("Arg ") and k[4:].isdigit()]
    return max([ARGS] + numbers)


def group_rows(rows):
    """The Builder's rows as steps: [(step id as written, [(row number, row), ...])]. Rows with the same Step ID, one
    under the other, are one step; an empty Step ID is a step of its own (its id: step<n>)."""
    groups = []
    for number, row in enumerate(rows, 1):
        step_id = row.get("Step ID", "")
        if step_id and groups and groups[-1][0] == step_id:
            groups[-1][1].append((number, row))
        else:
            groups.append((step_id, [(number, row)]))
    return groups


def skip_items(value):
    """A row's "Skip": a list ([{no, keyword}] or numbers), or text "3: Keyword    arg; 5" (the workbook)."""
    if not value:
        return []
    if isinstance(value, list):
        return [{"no": int(v), "keyword": None} if not isinstance(v, dict) else
                {"no": int(v["no"]), "keyword": v.get("keyword")} for v in value]
    items = []
    for part in re.split(r"[;\r\n]+", str(value)):
        number, _, text = part.strip().partition(":")
        if number.strip().isdigit():
            items.append({"no": int(number), "keyword": text.strip() or None})
    return items


def skip_text(items):
    return "; ".join(f"{i['no']}: {i['keyword']}" if i.get("keyword") else str(i["no"]) for i in items or [])


def builder_to_scenario(fields, rows):
    """The scenario (JSON content) of the Builder's values, and messages for what cannot be converted."""
    messages = []
    name = fields.get("Scenario Name", "").strip()
    if not name:
        messages.append(("ERROR", "Scenario Name", "give the scenario a name"))
    elif versions_name_problem(name):                   # "." / "..", a trailing dot too (BUG-81)
        messages.append(("ERROR", "Scenario Name", versions_name_problem(name)))
    content = {"name": name, "description": fields.get("Description", "")}
    tags = [t.strip() for t in fields.get("Tags", "").split(",") if t.strip()]
    if tags:
        content["tags"] = tags
    if fields.get("Stop On Failure", "").lower() in ("no", "false", "n"):
        content["stop_on_failure"] = False
    data = pairs(fields.get("Scenario Data", ""), "Scenario Data", messages)
    if data:
        content["data"] = data
    shared = pairs(fields.get("Shared", ""), "Shared", messages)
    if shared:
        content["shared"] = shared

    groups = group_rows(rows)
    steps, used = [], set()
    for index, (step_id, group) in enumerate(groups, 1):
        where = f"row {group[0][0]}" + (f" ({step_id})" if step_id else "")
        step_id = step_id or f"step{index}"
        if step_id in used:
            messages.append(("ERROR", where, f"Step ID '{step_id}' is used by an earlier step: give the rows of one "
                                             f"step one under the other"))
        used.add(step_id)
        first = lambda column: next((r.get(column) for _, r in group if r.get(column)), "")  # noqa: E731
        step = {"id": step_id, "framework": first("Framework")}
        kinds = {r.get("Type", "").lower() for _, r in group if r.get("Type")}
        kind = kinds.pop() if len(kinds) == 1 else None
        rules = next((r["_rules"] for _, r in group if r.get("_rules") and isinstance(r["_rules"], dict)), {})
        if step_kinds.by_label(kind):        # an API / wait / checkpoint / database step (registry kinds): as the page had it (the workbook keeps the saved one)
            step = {"id": step_id, **({"title": rules["title"]} if rules.get("title") else {})}
            step.update({k: v for k, v in rules.items() if k in RUN_RULES})
            try:        # the settings the page made are checked as the reader will check them: a problem is said on save
                step_kinds.by_label(kind).parse(step.get(step_kinds.by_label(kind).key), where)
            except ValueError as error:
                messages.append(("ERROR", step_id, str(error)))
            if step_kinds.by_label(kind).uses_environment and first("Environment"):     # GAP-65: its own environment
                step["environment"] = first("Environment")
            if any(str(r.get("Disabled", "")).lower() in ("yes", "true", "y") for _, r in group):
                step["disabled"] = True
            steps.append(step)
            continue
        if kind not in ("test", "keyword"):
            messages.append(("ERROR", where, "Type is Test or Keyword (one for all rows of a step)"))
            continue
        if kind == "test":
            suites, tests, skip = [], [], {}
            for number, r in group:
                item = r.get("Test / Keyword", "")
                suite, sep, test = item.rpartition(TEST_SEPARATOR)
                if not sep:
                    suite, test = item, ""
                suite = suite.strip()
                if suite and not SUITE_FILE.search(suite):       # a Playwright spec keeps its own extension
                    suite += ".robot"
                suites.append(suite)
                if test.strip() and test.strip() != "*":
                    tests.append(test.strip())
                    if skip_items(r.get("Skip")):
                        skip[test.strip()] = [{k: v for k, v in i.items() if v is not None}
                                              for i in skip_items(r.get("Skip"))]
            if not suites[0] or len(set(suites)) > 1:
                messages.append(("ERROR", where, "the tests of one step are of one suite (pick them in the list)"))
                continue
            step["test"] = suites[0]
            if tests:
                step["tests"] = list(dict.fromkeys(tests))
            if skip:
                step["skip"] = skip
        else:
            calls = []
            for number, r in group:
                args = [r.get(f"Arg {i}", "") for i in range(1, arg_count(r) + 1)]
                while args and args[-1] == "":
                    args.pop()
                call = {"keyword": r.get("Test / Keyword", "")}
                if not call["keyword"]:
                    messages.append(("ERROR", f"row {number}", "no keyword"))
                if args:
                    call["args"] = args
                if r.get("Save Result As"):
                    call["assign"] = r["Save Result As"]
                if r.get("From"):
                    call["from"] = r["From"]
                calls.append(call)
            if len(calls) == 1:
                step.update(calls[0])
            else:
                step["keywords"] = calls
        for column, key in (("Data", "data"), ("Variables", "variables"), ("Capture", "capture")):
            values = {}
            for number, r in group:
                values.update(pairs(r.get(column, ""), f"row {number}, {column}", messages))
            if key == "variables":
                values = {re.sub(r"^\$\{(.+)\}$", r"\1", k): v for k, v in values.items()}
            if values:
                step[key] = values
        for column in ("Environment", "Identifier"):
            if first(column):
                step[column.lower()] = first(column)
        notes = "; ".join(r["Notes"] for _, r in group if r.get("Notes"))
        if notes:
            step["comment"] = notes
        if any(str(r.get("Disabled", "")).lower() in ("yes", "true", "y") for _, r in group):
            step["disabled"] = True
        step.update({k: v for k, v in rules.items() if k in RUN_RULES and k != "api"})   # as the page had them
        steps.append(step)
    if not steps:
        messages.append(("ERROR", "steps", "the scenario has no steps"))
    content["steps"] = steps
    return content, messages


def scenario_to_builder(content):
    """The Builder's fields and step rows of a scenario (JSON content)."""
    fields = {"Scenario Name": content.get("name", ""), "Description": content.get("description", ""),
              "Tags": ", ".join(content.get("tags", [])),
              "Stop On Failure": "No" if content.get("stop_on_failure") is False else "Yes",
              "Scenario Data": lines(content.get("data"))}
    rows, messages = [], []
    if any(s.get("disabled") for s in content.get("steps", [])):
        messages.append(("WARNING", "scenario", "commented-out steps: the workbook does not show them; the scenario page "
                         "does"))
    if content.get("shared"):
        messages.append(("WARNING", "scenario", f"one value for every step ({', '.join(content['shared'])}): the "
                         f"workbook does not show it; the scenario page does"))
    if any(content.get(k) for k in SCENARIO_KEPT):
        messages.append(("WARNING", "scenario", "branches and loops: the workbook does not show them (saving keeps "
                         "them); the scenario page shows them"))
    for step in content.get("steps", []):
        if any(step.get(k) for k in RUN_RULES):
            messages.append(("WARNING", step.get("id", ""), f"its run rules ({', '.join(k for k in RUN_RULES if step.get(k))}"
                             f"): the workbook does not show them; the scenario page does"))
        common = {"Step ID": step.get("id", ""), "Framework": step.get("framework", ""),
                  "Data": lines(step.get("data")), "Variables": lines(step.get("variables")),
                  "Capture": lines(step.get("capture")), "Environment": step.get("environment", ""),
                  "Identifier": step.get("identifier", ""), "Notes": step.get("comment", "")}
        if step.get("test"):
            suite = re.sub(r"\.robot$", "", step["test"], flags=re.I)
            for number, test in enumerate(step.get("tests") or ["*"]):
                row = dict(common) if number == 0 else {"Step ID": common["Step ID"], "Framework": common["Framework"]}
                row.update({"Type": "Test", "Test / Keyword": f"{suite}{TEST_SEPARATOR}{test}"})
                if (step.get("skip") or {}).get(test):
                    row["Skip"] = skip_text(step["skip"][test])
                    messages.append(("WARNING", step.get("id", ""), f"{test} leaves out lines {row['Skip']}: the "
                                     f"workbook does not show it; the scenario page does"))
                rows.append(row)
            continue
        kind = step_kinds.of_entry(step)
        if kind is not None:
            value = step[kind.key]
            rows.append({**common, "Type": kind.label, "Test / Keyword": step.get("title") or (
                "Confirm" if kind.name == "checkpoint" else f"Wait for {value} seconds" if kind.name == "wait"
                else value.get("url", "") if kind.name == "api" else kind.title_of(value))})
            continue
        calls = step.get("keywords") or [{k: step[k] for k in ("keyword", "args", "assign", "from") if k in step}]
        for number, call in enumerate(calls):
            call = {"keyword": call} if isinstance(call, str) else call
            row = dict(common) if number == 0 else {"Step ID": common["Step ID"], "Framework": common["Framework"]}
            row.update({"Type": "Keyword", "Test / Keyword": call.get("keyword", ""),
                        "Save Result As": call.get("assign", "")})
            if call.get("from"):
                row["From"] = call["from"]
                messages.append(("WARNING", step.get("id", ""), f"{call.get('keyword')} was taken out of "
                                 f"{call['from']}: the workbook does not show it; the scenario page does"))
            args = call.get("args", [])
            if len(args) > ARGS:
                messages.append(("WARNING", step.get("id", ""), f"{call.get('keyword')} has {len(args)} arguments; "
                                 f"the Builder shows the first {ARGS}"))
            for i, arg in enumerate(args[:ARGS], 1):
                row[f"Arg {i}"] = arg
            rows.append(row)
    return fields, rows, messages


def load(name, frameworks):
    from e2e.config import scenario_file
    file = scenario_file(name)
    content = read_json(file, "Scenario")
    fields, rows, messages = scenario_to_builder(content)
    fields["Loaded From"] = file.stem
    return {"Fields": (("Field", "Value"), [(f, fields.get(f, "")) for f in FIELDS]),
            "Steps": (COLUMNS, rows), "Messages": messages_sheet(messages)}


def checked(content, frameworks, config):
    """(scenario or None, messages): the scenario read as the runner reads it, and planned."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / f"{content.get('name') or 'scenario'}.json"
        file.write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            scenario = load_scenario(file, frameworks)
        except ConfigError as error:
            return None, [("ERROR", "scenario", str(error).replace(str(file), "the scenario"))], None
        scenario.file = project_folder() / "Scenarios" / f"{content.get('name')}.json"
        _, _, plans = plan_scenario(scenario, frameworks, config)
    messages = [(level, plan.step.id, text) for plan in plans
                for level, items in (("ERROR", plan.errors), ("WARNING", plan.warnings)) for text in items]
    return scenario, messages, plans


# ---------------------------------------------------------------- the scenario form

NEEDS = ("Step No", "Step ID", "Item", "Kind", "Row", "Arg", "Now", "From", "Level", "Option Labels", "Option Values",
         "Suggested")
STEPS = ("No", "Step ID", "Framework", "Type", "What", "First Row", "Last Row", "Status", "Produces")


def words(name):
    return [w for w in re.split(r"[^0-9a-z]+", str(name).lower()) if w]


def similarity(a, b, aliases):
    """How likely column b (produced earlier) is the value a step needs as a: 1 the same name, 0.95 a remembered
    match, else shared words and spelling."""
    if norm(a) == norm(b):
        return 1.0
    if b in aliases.get(a, []):
        return 0.95
    wa, wb = set(words(a)), set(words(b))
    shared = len(wa & wb) / len(wa | wb) if wa | wb else 0
    if wa and wb and (wa <= wb or wb <= wa):         # every word of one in the other: order / Order Number
        shared = max(shared, 0.7)
    return max(shared, difflib.SequenceMatcher(None, " ".join(sorted(wa)), " ".join(sorted(wb))).ratio() * 0.8)


def state(workbook, frameworks, config):
    """The scenario form's view of the Builder (a saved copy of the workbook): see state_of."""
    return state_of(*read_builder(workbook), frameworks, config)


def state_of(fields, rows, frameworks, config):
    """The steps of Builder rows (fields: Scenario Name, Scenario Data...; rows: the step table's, each with its
    "_row"), and per step what it needs (data columns, keyword arguments, a test's variables, values a test keeps that
    can be passed on) with the values earlier steps produce, the likeliest first."""
    from e2e.config import load_aliases
    aliases = load_aliases()
    groups = group_rows(rows)
    content, messages = builder_to_scenario(fields, rows)
    content["name"] = content.get("name") or "Scenario"
    scenario, problems, plans = (None, [], None)
    if content["steps"]:
        scenario, problems, plans = checked(content, frameworks, config)
    messages += problems
    plans = {p.step.id: p for p in plans or []}
    catalogs = {}

    def catalog(name):
        if name not in catalogs and name in frameworks:
            catalogs[name] = shared(frameworks[name].root, keywords=frameworks[name].keywords)
        return catalogs.get(name)

    step_rows, needs, earlier = [], [], []       # earlier: (label, value, column) produced by the steps so far
    scenario_data = [(f"scenario data: {k}", f"{{{{scenario.{k}}}}}", k)
                     for k in pairs(fields.get("Scenario Data", ""), "", [])]
    for number, (written_id, group) in enumerate(groups, 1):
        step_id = written_id or f"step{number}"
        first = group[0][1]
        plan = plans.get(step_id)
        kind = first.get("Type", "")
        what = " -> ".join(r.get("Test / Keyword", "") for _, r in group)
        errors = [m[2] for m in messages if m[0] == "ERROR" and m[1] in (step_id, f"row {group[0][0]}")]
        if plan:
            errors += plan.errors
        step_needs = []

        def need(item, kind_, row, arg, now, source, level=""):
            step_needs.append({"Step No": number, "Step ID": step_id, "Item": item, "Kind": kind_, "Row": row,
                               "Arg": arg, "Now": now, "From": source, "Level": level})

        cat = catalog(first.get("Framework"))
        if plan and plan.ok:
            # every column but the row's keys (a Playwright step's sheet has none: BUG-40)
            for column in [c for c in plan.columns if c not in ("Environment", "Identifier")]:
                source = plan.sources.get(column, "")
                if plan.usage.reads.get(column) == "keyword argument" or source in ("output", "empty"):
                    continue
                if column not in plan.usage.reads and column not in plan.step.data and not plan.usage.dynamic:
                    continue                                    # in its sheet, but not read
                now = "" if plan.sheet.get(column) is None else str(masked(column, plan.sheet[column]))
                if column in plan.step.data:                    # mapped: the mapping as written ({{order.Order Number}})
                    now = str(masked(column, plan.step.data[column]))
                need(column, "data", first["_row"], "", now, source, "MISSING" if source == MISSING else "")
        if cat and kind.lower() == "keyword":
            for _, r in group:
                keyword = r.get("Test / Keyword", "")
                found = cat.locate(keyword)
                declared = found[0].arguments if found else []
                count = max(len(declared), max((i for i in range(1, arg_count(r) + 1) if r.get(f"Arg {i}")), default=0))
                for i in range(1, count + 1):
                    spec = declared[i - 1] if i <= len(declared) else f"arg {i}"
                    name, default = argument_name(spec), spec.partition("=")[2]
                    if spec.startswith("@{"):
                        name += " (several)"
                    now = str(masked(name, r.get(f"Arg {i}", "")))     # SCN-C: a secret argument is not shown
                    item = f"{keyword}: {name}" if len(group) > 1 else name
                    if now:
                        source = "fixed value" if "{{" not in now else describe(now)
                    else:
                        source = f"its default ({default})" if default else "MISSING"
                    need(item, "argument", r["_row"], i, now, source,
                         "MISSING" if not now and not default and not spec.startswith("@{") else "")
                assign = r.get("Save Result As", "")
                if assign or not found or returns(found[0]):        # a library keyword: may return a value
                    need(f"{keyword}: result" if len(group) > 1 else "result", "output", r["_row"], "",
                         assign, "passed on as " + assign if assign else "not passed on")
        if cat and kind.lower() == "test":
            suite_path = first.get("Test / Keyword", "").rpartition(TEST_SEPARATOR)[0]
            suite = frameworks[first["Framework"]].root / (
                suite_path if SUITE_FILE.search(suite_path) else suite_path + ".robot") if suite_path else None
            root = frameworks[first["Framework"]].root.resolve()
            if suite and root not in suite.resolve().parents:
                suite = None                                # only files of the step's own framework are read
            if suite and suite.is_file():
                # a test takes its Get Data columns and gives its Set Data columns (above, from the plan); its
                # suite variables and the variables it sets are shown only where the scenario uses them (a
                # "variables" value, a "capture"), so they can be seen and taken out
                variables = pairs(first.get("Variables", ""), "", [])
                for name, now in variables.items():
                    now = str(masked(name, now))                       # SCN-C: nor a secret variable
                    need(name, "variable", first["_row"], "", now, describe(now) if "{{" in now else "fixed value")
                for column, name in pairs(first.get("Capture", ""), "", []).items():
                    need(name, "output", first["_row"], "", column, "passed on as " + column)
        for item in step_needs:
            if item["Kind"] == "output":
                continue
            options = [(label, value, column) for label, value, column in earlier + scenario_data]
            if is_secret(item["Item"]):
                secret = item["Item"].split(": ")[-1]
                options.append((f"secret: {secret} (environment / .env)", f"{{{{secret:{secret}}}}}", secret))
            scored = sorted(options, key=lambda o: -similarity(item["Item"].split(": ")[-1], o[2], aliases))
            item["Option Labels"] = "|".join(o[0] for o in scored)
            item["Option Values"] = "|".join(o[1] for o in scored)
            best = scored[0] if scored else None
            # a suggestion only where a value is missing: a likely match among what earlier steps produce
            if best and item["Level"] == "MISSING" and similarity(item["Item"].split(": ")[-1], best[2], aliases) >= 0.6:
                item["Suggested"] = best[1]
        needs += step_needs
        produces = plan.outputs if plan else []
        missing = sum(1 for n in step_needs if n["Level"] == "MISSING")
        status = ("ERROR: " + errors[0]) if errors else (f"{missing} value(s) missing" if missing else "OK")
        step_rows.append({"No": number, "Step ID": step_id, "Framework": first.get("Framework", ""), "Type": kind,
                          "What": what, "First Row": group[0][1]["_row"], "Last Row": group[-1][1]["_row"],
                          "Status": status, "Produces": ", ".join(produces)})
        earlier += [(f"{step_id} ({first.get('Framework', '')}): {c}", f"{{{{{step_id}.{c}}}}}", c) for c in produces]
    # a value a step can pass on: offered under the names later steps read, the likeliest first
    for item in needs:
        if item["Kind"] != "output":
            continue
        later = list(dict.fromkeys(n["Item"] for n in needs if n["Kind"] == "data" and n["Step No"] > item["Step No"]))
        name = " ".join(words(item["Item"].split(": ")[-1].replace("${", "").replace("}", "")))
        later.sort(key=lambda c: -similarity(name, c, aliases))
        item["Option Labels"] = item["Option Values"] = "|".join(later)
        if later and not item["Now"] and similarity(name, later[0], aliases) >= 0.6:
            item["Suggested"] = later[0]
    return {"Steps": (STEPS, step_rows), "Needs": (NEEDS, needs), "Messages": messages_sheet(messages)}


def describe(text):
    """Where a value with {{references}} comes from, in words."""
    from e2e.refs import parse
    parts = []
    for match in re.finditer(r"\{\{\s*(.+?)\s*\}\}", text):
        ref = parse(match.group(1), [match.group(1).partition(".")[0]])
        parts.append({"step": f"step {ref.step}: {ref.column}", "scenario": f"scenario data: {ref.column}",
                      "secret": f"secret {ref.column}", "run": "the run's number"}.get(ref.kind, f"latest {ref.column}"))
    return "from " + ", ".join(parts)


def returns(kw):
    """Whether a user keyword returns a value (RETURN, [Return], Return From Keyword...)."""
    import ast
    for item in ast.walk(kw.node):
        kind = type(item).__name__
        if kind in ("ReturnStatement", "Return", "ReturnSetting"):
            return True
        if kind == "KeywordCall" and norm(item.keyword).startswith("returnfromkeyword"):
            return True
    return False


def test_assigns(rf, tests, skip=None, keywords=None):
    """The variables the tests set themselves (${x}= Keyword, VAR ${x}), the data keywords' reads (keywords: the
    framework's, else its family's) and the lines left out (skip: {test: numbers}) left out: values a test keeps,
    which a capture can pass on."""
    import ast
    from e2e.catalog import data_keywords
    names = data_keywords(keywords)
    data_reads = {names.get("read"), names.get("secret")} - {None}
    found = []
    for name, node in rf.tests.items():
        if tests and name not in tests and "*" not in tests and "" not in tests:
            continue
        dropped = set((skip or {}).get(name, ()))
        kept = [c for n, c in enumerate(components(node), 1) if n not in dropped]
        for item in (i for part in kept for i in ast.walk(part)):
            kind = type(item).__name__
            if kind == "KeywordCall" and item.assign and norm(item.keyword) not in data_reads:
                found += [a.rstrip("= ") for a in item.assign]
            elif kind == "Var" and item.name:
                found.append(item.name)
    return list(dict.fromkeys(v for v in found if v.startswith("${")))


def kept_parts(content, old):
    """What the workbook does not show, kept from the scenario saved before (old): its branches and loops, and each
    step's run rules (by its id). GAP-27."""
    if not isinstance(old, dict):
        return content
    for key in SCENARIO_KEPT:
        if old.get(key) and key not in content:
            content[key] = old[key]
    before = {s.get("id"): s for s in old.get("steps", []) if isinstance(s, dict)}
    for step in content.get("steps", []):
        for key in RUN_RULES:
            if (before.get(step.get("id")) or {}).get(key) and key not in step:
                step[key] = before[step["id"]][key]
    return content


def save(workbook, frameworks, config, overwrite=False):
    """The Builder's scenario saved as Scenarios/<name>.json; refused when it cannot be read as a scenario, or when the
    file exists and overwrite is not given (the macro asks first)."""
    fields, rows = read_builder(workbook)
    content, messages = builder_to_scenario(fields, rows)
    if any(m[0] == "ERROR" for m in messages):
        return {"Messages": messages_sheet(messages)}, 1
    target = project_folder() / "Scenarios" / f"{content['name']}.json"
    if target.is_file():
        kept_parts(content, read_json(target, "Scenario"))
    scenario, problems, _ = checked(content, frameworks, config)
    messages += problems
    if scenario is None:
        return {"Messages": messages_sheet(messages)}, 1
    if target.exists() and not overwrite:
        messages.insert(0, ("ERROR", "Scenario Name", f"{target.name} exists: it was not saved"))
        return {"Messages": messages_sheet(messages)}, 3
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    from e2e import versions
    versions.keep(target, content, "saved from the workbook")
    messages.insert(0, ("OK", "Scenario Name", f"saved: {target}"))
    renamed = fields.get("Loaded From") and fields["Loaded From"] != content["name"]
    if renamed:
        messages.insert(1, ("INFO", "Scenario Name", f"saved under the new name; {fields['Loaded From']}.json is "
                                                     f"kept (delete it in Scenarios if it is not needed)"))
    duplicates_rows = duplicates(frameworks, content)
    for row in duplicates_rows:
        messages.append(("WARNING", "duplicates", f"{row['Match']}: {row['Kind']} ({row['Detail']})"))
    return {"Messages": messages_sheet(messages)}, 0


def plan_sheet(plans):
    rows = []
    for number, plan in enumerate(plans, 1):
        step = f"{number:02d} {plan.step.id}"
        for column in plan.columns:
            source = plan.sources.get(column, "")
            level = "MISSING" if source == MISSING else "OUTPUT" if column in plan.outputs and source in (
                "output", "empty") else ""
            rows.append({"Step": step, "Framework": plan.framework.name, "Item": column,
                         "Value": "" if plan.sheet.get(column) is None else str(masked(column, plan.sheet[column])),
                         "Comes From": source, "Level": level})
        for name, value in plan.variables.items():
            rows.append({"Step": step, "Framework": plan.framework.name, "Item": f"${{{name}}}",
                         "Value": str(masked(name, value)), "Comes From": plan.sources.get(f"${{{name}}}", "step"),
                         "Level": ""})
        for column in plan.outputs:
            rows.append({"Step": step, "Framework": plan.framework.name, "Item": column, "Value": "",
                         "Comes From": "produced by this step", "Level": "OUTPUT"})
        for level, items in (("ERROR", plan.errors), ("WARNING", plan.warnings)):
            for text in items:
                rows.append({"Step": step, "Framework": plan.framework.name, "Item": "", "Value": text,
                             "Comes From": "", "Level": level})
    return ("Step", "Framework", "Item", "Value", "Comes From", "Level"), rows


def check(frameworks, config, workbook=None, name=None):
    """The data plan of the Builder's scenario (unsaved) or of a saved one."""
    if workbook:
        content, messages = builder_to_scenario(*read_builder(workbook))
        if any(m[0] == "ERROR" for m in messages):
            return {"Messages": messages_sheet(messages)}, 1
    else:
        from e2e.config import scenario_file
        content, messages = read_json(scenario_file(name), "Scenario"), []
    scenario, problems, plans = checked(content, frameworks, config)
    messages += problems
    sheets = {"Messages": messages_sheet(messages)}
    if plans:
        sheets["Data Plan"] = plan_sheet(plans)
    errors = any(m[0] == "ERROR" for m in messages)
    missing = plans and any(p.sources.get(c) == MISSING for p in plans for c in p.columns)
    return sheets, 1 if errors or missing else 0


# ---------------------------------------------------------------- duplicates

def signature(content):
    """The scenario's steps as a list of what they run, data left out."""
    items = []
    for step in content.get("steps", []):
        fw = step.get("framework", "")
        kind = step_kinds.of_entry(step)
        if kind is not None:            # a step with no framework (wait, API, ...): by its kind and settings
            items.append(f"|{kind.name}|{json.dumps(step[kind.key], sort_keys=True, ensure_ascii=False)}")
            continue
        if step.get("test"):
            suite = step["test"].replace("\\", "/").lower()
            skip = step.get("skip") or {}
            items += [f"{fw}|test|{suite}::{t}" + (f" -{sorted(i['no'] for i in skip[t])}" if skip.get(t) else "")
                      for t in step.get("tests") or ["*"]]
        else:
            calls = step.get("keywords") or [step]
            items += [f"{fw}|keyword|{norm(c['keyword'] if isinstance(c, dict) else c)}" for c in calls]
    return items


def same_data(a, b):
    strip = lambda c: [{k: v for k, v in s.items() if k not in ("id", "title", "comment")}  # noqa: E731
                       for s in c.get("steps", [])]
    return strip(a) == strip(b) and a.get("data", {}) == b.get("data", {})


def contains(long, short):
    return len(short) >= 2 and any(long[i:i + len(short)] == short for i in range(len(long) - len(short) + 1))


def compare(a, b):
    """(kind, detail) when scenario b repeats scenario a, else None."""
    sa, sb = signature(a), signature(b)
    if not sa or not sb:
        return None
    if sa == sb:
        if same_data(a, b):
            return "identical", "the same steps with the same data"
        return "same steps", "the same steps in the same order; the data differs"
    if contains(sb, sa):
        return "contained", f"all {len(sa)} of its steps are, in order, in the other"
    if contains(sa, sb):
        return "contains", f"it holds all {len(sb)} steps of the other, in order"
    ratio = difflib.SequenceMatcher(None, sa, sb).ratio()
    if ratio >= SIMILAR:
        return "similar", f"{ratio:.0%} of the steps match"
    return None


def duplicates(frameworks, content=None):
    """Duplicates of one scenario (content: the Builder's, compared with every saved one but itself), or among all
    saved scenarios."""
    saved = {}
    for file in sorted((project_folder() / "Scenarios").glob("*.json")):
        try:
            saved[file.stem] = read_json(file, "Scenario")
        except ConfigError:
            continue
    rows = []
    if content is not None:
        own = content.get("name")
        for name, other in saved.items():
            if name == own:
                continue
            found = compare(content, other)
            if found:
                rows.append({"Scenario": own, "Match": name, "Kind": found[0], "Detail": found[1]})
        return rows
    names = list(saved)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            found = compare(saved[a], saved[b])
            if found:
                rows.append({"Scenario": a, "Match": b, "Kind": found[0], "Detail": found[1]})
    return rows


def duplicates_sheet(frameworks, workbook=None):
    content = None
    messages = []
    if workbook:
        content, messages = builder_to_scenario(*read_builder(workbook))
    rows = duplicates(frameworks, content)
    if not rows:
        messages.append(("OK", "duplicates", "no duplicate found" + (" of this scenario" if workbook else "")))
    return {"Duplicates": (("Scenario", "Match", "Kind", "Detail"), rows), "Messages": messages_sheet(messages)}


# ---------------------------------------------------------------- test data, results

def test_data(names, frameworks, config, fmt=None):
    from e2e.runner import template
    messages = []
    for name in names:
        try:
            scenario = load_scenario(name, frameworks)
            target, added, needed = template(scenario, frameworks, config, fmt)
            what = f"added {', '.join(added)}" if added else "nothing to add"
            messages.append(("OK", scenario.name, f"{target} ({len(needed)} column(s) needed; {what})"))
        except (ConfigError, ValueError) as error:
            messages.append(("ERROR", name, str(error)))
    return {"Messages": messages_sheet(messages)}, int(any(m[0] == "ERROR" for m in messages))


def run_results(run_dir):
    summary = json.loads((Path(run_dir) / "run.json").read_text(encoding="utf-8"))
    rows = []
    for row in summary["rows"]:
        for number, step in enumerate(row["steps"], 1):
            produced = step.get("produced") or {}
            rows.append({"Scenario": summary["scenario"], "Row": row.get("row", 1), "Step": f"{number:02d} {step['id']}",
                         "Framework": step["framework"], "Status": step["status"],
                         "Reason": step.get("reason", ""), "Seconds": step.get("seconds", ""),
                         "Produced": "; ".join(f"{k} = {v}" for k, v in produced.items()),
                         "Folder": step.get("folder", "")})
    columns = ("Scenario", "Row", "Step", "Framework", "Status", "Reason", "Seconds", "Produced", "Folder")
    return {"Last Run": (columns, rows)}
