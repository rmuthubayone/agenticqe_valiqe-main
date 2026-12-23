"""
Publish data (part of the publish engine, publish_engine.py): what a published test's data and tags are made of -
the tags a framework writes, a test's data sets (rows), and the data files that stay the testers' (a column kept
when its value is the person's, written again only when nothing is lost; the engine's record of what it wrote,
.generated-data.json). Nothing here writes a script: publish_engine.py calls it and re-exports its names.
"""

import hashlib
import json
import re
import shutil
from pathlib import Path

from safe_files import replace_with, write_text

DATA_RECORD = ".generated-data.json"    # per data file: {"written": {column: value this engine wrote}, "used": [...],
                                        # "varies": [columns whose default differs between runs],
                                        # "fields": {column: the field it feeds (data_fields)}}
DATA_SET_COLUMN = "Data Set"     # a data-driven test's data file: the name of each row (its test's name)
FIXED_COLUMNS = ("Environment", "Identifier", DATA_SET_COLUMN)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tag_names(tags, names="kebab"):
    """A test case's tags as a framework writes them: kebab ("priority-high") or snake ("priority_high", a name
    that is no identifier first word made one: "tag_1"); each once, in order."""

    out = []
    for tag in tags or []:
        words = re.findall(r"[a-z0-9]+", str(tag).lower())
        if not words:
            continue
        name = ("_" if names == "snake" else "-").join(words)
        if names == "snake" and name[0].isdigit():
            name = "tag_" + name
        if name not in out:
            out.append(name)
    return out


def framework_setting(framework_root, name):
    """A setting of the framework's config.json, None when it has none."""

    try:
        return json.loads((Path(framework_root) / "config.json").read_text(encoding="utf-8")).get(name)
    except (OSError, ValueError, AttributeError):
        return None


def ci_choices(framework_root):
    """The CI pipeline files config.json's CI_PIPELINE asks for: "github", "azure", both (a list); none: off."""

    value = framework_setting(framework_root, "CI_PIPELINE")
    values = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
    return [v for v in dict.fromkeys(str(v).strip().lower() for v in values) if v and v not in ("off", "none", "false")]


def test_names(title, data_sets):
    """[(row number, test name)] of a data-driven test: "<title> - <data set>"; a data set named twice is told apart
    by its row ("<title> - <data set> - Row <n>")."""

    out, seen = [], set()
    for index, name in enumerate(data_sets, start=1):
        name = str(name or "").strip() or f"Row {index}"
        if name.lower() in seen:
            name = f"{name} - Row {index}"
        seen.add(name.lower())
        out.append((index, f"{title} - {name}"))
    return out


def test_columns(model, data, skip=("APP_URL",)):
    """
    {VARIABLE: column} of a test's data: the column its model names (model_builder.data_columns: the test case's own
    words for what each step reads, NEW-126), else the variable's own (framework_publisher.data_column) - a model
    built before columns were named. skip: variables that are no data column (the application's address).
    """

    import framework_publisher as fp
    named = model.get("columns") if isinstance(model.get("columns"), dict) else {}
    columns, taken = {}, {column.lower() for column in FIXED_COLUMNS}
    for variable in data:
        if variable in skip:
            continue
        column = str(named.get(variable) or "").strip() or fp.data_column(variable)
        if column.lower() in taken:             # never two variables in one column
            column = fp.data_column(variable)
        taken.add(column.lower())
        columns[variable] = column
    return columns


def _field_key(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def model_data_sets(model, data, data_columns):
    """
    The test case's data sets (its model's "data_sets": [{"name": .., <field>: value, ...}]) as
    (rows [(name, {VARIABLE: value})], warnings): each over the test's own values; a field named by its variable or
    its data column, in any capitals and spacing (EMAIL, "Email", "e-mail"). [] when the test case has none.
    """

    sets = model.get("data_sets")
    if not isinstance(sets, list) or not sets:
        return [], []
    keys = {}
    for variable, column in data_columns.items():
        keys.setdefault(_field_key(variable), variable)
        keys.setdefault(_field_key(column), variable)
    rows, warnings, unknown = [], [], []
    for index, entry in enumerate(sets, start=1):
        if not isinstance(entry, dict):
            warnings.append(f"data set {index} is not a set of fields and values: left out")
            continue
        values = dict(data)
        for field, value in entry.items():
            if str(field).lower() == "name":
                continue
            variable = keys.get(_field_key(field))
            if variable is None:
                unknown.append(str(field))
                continue
            values[variable] = "" if value is None else str(value)
        rows.append((str(entry.get("name") or "").strip() or f"Row {len(rows) + 1}", values))
    if unknown:
        warnings.append(f"data set field(s) the test does not read: {', '.join(dict.fromkeys(unknown))} - left out")
    return rows, warnings


def file_data_sets(rows):
    """The data sets of a kept data file: each row's name (its DATA_SET_COLUMN, else "Row <n>")."""

    return [row.get(DATA_SET_COLUMN) or f"Row {index}" for index, row in enumerate(rows, start=1)]


def data_format(framework_root):
    """The framework's test data format (config.json TEST_DATA_FORMAT): "json" or "excel" (the default)."""

    try:
        value = json.loads((Path(framework_root) / "config.json").read_text(encoding="utf-8")).get("TEST_DATA_FORMAT")
    except (OSError, ValueError, AttributeError):
        value = None
    return "json" if str(value or "").strip().lower() == "json" else "excel"


def data_row(data_columns, data):
    """The test's row as the framework's data files have it: environment and data set first, then its columns."""

    import framework_publisher as fp
    row = {"Environment": fp.DATA_ENVIRONMENT, "Identifier": fp.DATA_IDENTIFIER}
    row.update({column: data.get(variable, "") for variable, column in data_columns.items()})
    return row


def set_row(data_columns, name, values):
    """A data set's row: Environment, Identifier, its name (DATA_SET_COLUMN), then its columns."""

    row = data_row(data_columns, values)
    return {**{k: row[k] for k in ("Environment", "Identifier")}, DATA_SET_COLUMN: name,
            **{k: v for k, v in row.items() if k not in ("Environment", "Identifier")}}


def write_json_data(path, data_columns, data, data_sets=None):
    """Data/<test>.json ({"Data": [rows]}) written new: the test's row, or a row per data set (several)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    rows = ([set_row(data_columns, name, values) for name, values in data_sets] if data_sets and len(data_sets) > 1
            else [data_row(data_columns, data)])
    write_text(path, json.dumps({"Data": rows}, indent=2, ensure_ascii=False) + "\n")


def write_workbook_sets(path, data_columns, data_sets):
    """Data/<test>.xlsx written new with a row per data set (set_row)."""

    import framework_publisher as fp
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = fp.DATA_SHEET
    rows = [set_row(data_columns, name, values) for name, values in data_sets]
    sheet.append(list(rows[0]))
    for row in rows:
        sheet.append([str(v) for v in row.values()])
    replace_with(path, workbook.save)        # whole or not at all


# ============================================================
# Data files that stay the testers'
# ============================================================

def load_data_record(root):
    """Apps/<app>/.generated-data.json: per data file (its path under Apps/<app>), {"columns": {VARIABLE: column},
    "written": {column: the value this engine wrote}, "unused": [columns kept that the test no longer reads],
    "varies": [columns whose default differs between runs: dated_values.varying_data], "fields": {column: the
    field it feeds: data_fields}}."""

    try:
        record = json.loads((Path(root) / DATA_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def read_data_table(path):
    """(headers, rows) of a data file - the .xlsx "Data" sheet or the .json "Data" list - rows as {column: text},
    as the framework's tests read them (framework_data.py); None when it has no such sheet or list."""

    import framework_data

    if Path(path).suffix == ".json":
        content = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = content.get("Data") if isinstance(content, dict) else None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return None
        headers = list(dict.fromkeys(key for row in rows for key in row))
        return headers, [{h: framework_data.cell_text(row.get(h)) for h in headers} for row in rows]

    from openpyxl import load_workbook
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if framework_data.DATA_SHEET not in workbook.sheetnames:
            return None
        sheet = list(workbook[framework_data.DATA_SHEET].iter_rows(values_only=True))
    finally:
        workbook.close()
    headers = [framework_data.cell_text(h) for h in sheet[0]] if sheet else []
    while headers and not headers[-1]:
        headers.pop()
    rows = [{h: framework_data.cell_text(v) for h, v in zip(headers, row) if h}
            for row in sheet[1:] if any(framework_data.cell_text(v) for v in row)]
    return headers, rows


def name_words(name):
    return set(re.findall(r"[a-z0-9]+", str(name).lower()))


def data_fields(model, data_columns):
    """
    {column: {"step", "text", "at", "of"}}: the field each data column feeds (NEW-256) - the step that reads its
    value (the first whose args name it), by its words as the handed-on values tell a step (handed_on.step_text),
    the value being the at-th (from 0) of the "of" values the step reads. The data record keeps it ("fields"), so
    the next build ties each column to its field (stable_columns).
    """

    from handed_on import step_text
    out = {}
    for step in (model or {}).get("steps") or []:
        if not isinstance(step, dict):
            continue
        reads = [a for a in dict.fromkeys(step.get("args") or []) if isinstance(a, str) and a in data_columns]
        for at, variable in enumerate(reads):
            out.setdefault(data_columns[variable], {"step": str(step["step"]), "text": step_text(step), "at": at,
                                                    "of": len(reads)})
    return out


def _own_columns(data_columns, names, fields, model):
    """
    ({variable: the column of the file that fed its field when the file was written}, {variable: its field now}):
    a field now is the one it was when its step is the same step (handed_on.pairs: its words; its number may have
    moved) and it is the same value of that step - its place among the step's values while the step reads as many,
    else its column's name among that step's columns. fields: the data record's (data_fields as it was written).
    """

    from handed_on import pairs

    recorded = {c: f for c, f in (fields or {}).items() if c in names and isinstance(f, dict) and f.get("step")}
    now = data_fields(model, data_columns)
    field_of = {variable: now.get(column) for variable, column in data_columns.items()}
    if not recorded:
        return {}, field_of
    before = {}
    for f in recorded.values():
        before.setdefault(str(f["step"]), {"text": str(f.get("text") or "")})
    steps = {f["step"] for f in now.values()}
    same, changed = pairs(before, [s for s in model.get("steps") or []
                                   if isinstance(s, dict) and str(s.get("step")) in steps])
    paired = {**same, **changed}
    own = {}
    for variable, column in data_columns.items():
        field = field_of[variable]
        at = paired.get(field["step"]) if field else None
        if at is None:
            continue
        mine = [c for c, f in recorded.items() if str(f["step"]) == at and c not in own.values()]
        if any(recorded[c].get("of") == field["of"] for c in mine):
            mine = [c for c in mine if (recorded[c].get("of"), recorded[c].get("at")) == (field["of"], field["at"])]
        else:
            mine = [c for c in mine if c == column]
        if mine:
            own[variable] = mine[0]
    return own, field_of


def stable_columns(data_columns, data, headers, rows, written, fields=None, model=None, moved=None):
    """
    The test's {VARIABLE: column} kept to the data file's own columns. A column is tied to the field it feeds
    (fields: the data record's, data_fields; model: the test's model now): a field that is the one it was
    (_own_columns) keeps its column, whatever this build names it. A column of another field - by the record, or
    kept by another field now - is never given to a field that is not that one (NEW-256: its values are another
    field's): the field takes a column of its own, its name told apart by a word of its value or step
    (clash_words.distinct), and each such move is added to moved ([{"step", "column", "to", "from", "still"}]:
    moved_column_line). A field the record does not tie keeps the column of its name the file has; one whose
    column the file lacks takes a column no field holds that held the same value - the value this engine wrote
    there (written: found again after a person changed it), else the value the file's first row shows (a file
    written before the record named its fields). A column is taken once; among several, the one sharing the most
    words with the variable's own column name. Variables left keep their own (new) column.
    """

    import clash_words

    names = [h for h in headers if h and h not in FIXED_COLUMNS]
    first = rows[0] if rows else {}
    own, field_of = _own_columns(data_columns, names, fields, model) if model is not None else ({}, {})
    held = {c: str(f.get("step")) for c, f in (fields or {}).items() if c in names and isinstance(f, dict)}
    kept_by = {column: variable for variable, column in own.items()}
    stable = dict(own)
    taken = set(own.values()) | {column for variable, column in data_columns.items()
                                 if variable not in own and column in names and column not in held}
    for variable, column in data_columns.items():
        if variable in stable:
            continue
        field = field_of.get(variable)
        if field and column in names and (column in kept_by or column in held):
            # another field's column: this field reads one of its own, never its values
            used = {c.lower() for c in list(names) + list(stable.values()) + list(data_columns.values())
                    + list(FIXED_COLUMNS)}
            hints = [[w] for w in clash_words.words(variable)] + [[w] for w in clash_words.readable(field["text"])]
            new, _ = clash_words.distinct(column, lambda c: c.lower() in used, hints)
            stable[variable] = new
            if moved is not None:
                other = kept_by.get(column)
                moved.append({"step": field["step"], "column": column, "to": new, "still": other is not None,
                              "from": (field_of.get(other) or {}).get("step") if other else held.get(column)})
            continue
        if column in names:
            stable[variable] = column
            continue
        value = str(data.get(variable, "") or "")
        candidates = [h for h in names if h not in taken and h not in held and value
                      and (value == first.get(h) or (h in written and same_value(value, written[h])))]
        if not candidates:
            stable[variable] = column
            continue
        best = max(candidates, key=lambda h: len(name_words(h) & name_words(column)))     # the first of the best
        taken.add(best)
        stable[variable] = best
    return stable


def moved_column_line(relative, move):
    """A column name a build gave to another field (stable_columns' moved), as the build report says it."""

    head = (f"{relative}: this build names step {move['step']}'s field '{move['column']}', ")
    if move["still"]:
        return (head + f"the column step {move['from']}'s field reads: step {move['step']}'s field reads a column of "
                f"its own, '{move['to']}', never the values in '{move['column']}' (a scenario that gives "
                f"'{move['column']}' still gives it to step {move['from']}'s field)")
    return (head + f"the column of a field the test no longer has (step {move['from']} when the file was written): "
            f"step {move['step']}'s field reads a column of its own, '{move['to']}', never the values in "
            f"'{move['column']}'; a scenario that gives '{move['column']}' is stopped by the check before its run "
            f"(the test does not read it) until it gives '{move['to']}'")


def leftover_columns(headers, rows, used, written):
    """
    (removed, kept): the data file's columns the test does not read. One goes when nothing is lost - its values
    are those of a column the test reads (the same data under another name), or the value this engine wrote and
    nobody changed; one a person changed or added stays.
    """

    removed, kept = [], []
    for header in headers:
        if not header or header in FIXED_COLUMNS or header in used:
            continue
        duplicate = any(all(row.get(header, "") == row.get(column, "") for row in rows) for column in used)
        unchanged = header in written and all(same_value(row.get(header, ""), written[header]) for row in rows)
        (removed if duplicate or unchanged else kept).append(header)
    return removed, kept


SECRET_DIGEST = "sha256:"     # a secret column's value in the data record: its digest, never the value


def secret_column(name):
    """A data field that is a secret (a password, a PIN): the one shared rule (secret_values.is_secret_field)."""

    import secret_values
    return secret_values.is_secret_field(name)


def secret_columns(data_columns):
    """[(VARIABLE, column)] of the test's columns that hold a secret (secret_column, by the column's or the
    variable's name)."""

    return [(v, c) for v, c in data_columns.items() if secret_column(c) or secret_column(v)]


def withheld(data_columns, values):
    """NEW-320: the values as a data file is written with them: a secret column's value left out (empty), so no
    password reaches a framework kept in git. Its value goes to the git-ignored secret data file beside it
    (secret_rows, write_secret_data), which every runtime reads for the row it runs."""

    secret = {v for v, _ in secret_columns(data_columns)}
    return {v: ("" if v in secret else value) for v, value in values.items()}


# NEW-320: Data/<test>.secrets.json beside a test's data file: the secret values the publish leaves out of the data
# file, an entry per data set named as its data file row is ({"Data": [{"Data Set": name, column: value}]}; one
# unnamed entry for a one-row file), read by every runtime for the row it runs (secret_entry) (web_common.py, webCommon.ts /
# .js, the Robot application resource's Withheld Secret); the Data folder's .gitignore keeps it (and a half-written
# copy) out of git. Its record entry's "withheld" names the columns, so a run without the file stops plainly.
SECRET_DATA_SUFFIX = ".secrets.json"
SECRET_DATA_IGNORE = "*" + SECRET_DATA_SUFFIX + "*"


def secret_data_file(data_file):
    """The git-ignored file beside a test's data file that holds the secret values left out of it."""

    path = Path(data_file)
    return path.with_name(path.stem + SECRET_DATA_SUFFIX)


def _secret_values(secret, row):
    return {c: "" if row.get(v) is None else str(row.get(v)) for v, c in secret}


def clashing_sets(data_columns, data_sets=()):
    """NEW-320: the names of data sets that share a name (their data file rows' only identity, DATA_SET_COLUMN) but
    not their secret values: no row of them can be told which value is its own, so none is written (secret_rows)."""

    secret, seen = secret_columns(data_columns), {}
    for name, values in (data_sets or ()) if len(data_sets or ()) > 1 else ():
        seen.setdefault(str(name).strip(), []).append(_secret_values(secret, values))
    return [name for name, rows in seen.items() if any(row != rows[0] for row in rows)]


def secret_rows(data_columns, data, data_sets=()):
    """
    NEW-320: {"Data": [{column: value}]}: every secret column's (secret_columns) value as the test case gives it. With
    several data sets an entry per data set, named by its DATA_SET_COLUMN as the data file's row is (set_row): a run
    takes the entry of the row's own name (secret_entry), so a row testers move, remove or add in the kept data file
    never gets another data set's value (clashing_sets: names shared with different values are left out). Else the
    test's one entry, unnamed: for a one-row data file only. A value the test case leaves empty is kept empty (the run
    types what the test case says, or the environment's credential, NEW-17). None when the test has no secret column.
    """

    secret = secret_columns(data_columns)
    if not secret:
        return None
    if not (data_sets and len(data_sets) > 1):
        return {"Data": [_secret_values(secret, data)]}
    clash, entries = set(clashing_sets(data_columns, data_sets)), {}
    for name, values in data_sets:
        if str(name).strip() not in clash:
            entries.setdefault(str(name).strip(), {DATA_SET_COLUMN: str(name).strip(), **_secret_values(secret, values)})
    return {"Data": list(entries.values())}


def secret_entry(entries, rows, index):
    """
    NEW-320: the entry of a secret data file (secret_rows) for data row index (from 1) of a data file's rows: the one
    its DATA_SET_COLUMN names, in any order; else, for the only row of a one-row file, the file's only unnamed entry;
    None when no entry is that row's - a run then takes the environment's value or stops, never another row's.
    Every runtime reads by this rule (web_common.secret_entry, webCommon secretEntry, Robot's Withheld Secret).
    """

    def name(row):
        return str(row.get(DATA_SET_COLUMN) or "").strip() if isinstance(row, dict) else ""
    entries = [e for e in entries or () if isinstance(e, dict)]
    own = name(rows[index - 1]) if 1 <= index <= len(rows) else ""
    if own:
        return next((e for e in entries if name(e) == own), None)
    return entries[0] if len(rows) == 1 and len(entries) == 1 and not name(entries[0]) else None


def unmatched_secret_lines(relative, rows, content):
    """The build report's lines for a kept data file's rows that no entry of the secret data file (content,
    secret_rows) is for (secret_entry) while their secret cell is empty - or not there yet: the publish adds the
    column empty to every row -: a run of such a row takes the environment's value, else stops."""

    import environment_values
    entries = (content or {}).get("Data") or []
    columns = list(dict.fromkeys(c for e in entries for c in e if c != DATA_SET_COLUMN))
    out = []
    for index, row in enumerate(rows, start=1):
        empty = [c for c in columns if not str(row.get(c) or "")]      # a column this publish adds: empty too
        if empty and secret_entry(entries, rows, index) is None:
            label = str(row.get(DATA_SET_COLUMN) or "").strip()
            out.append(f"{relative}: row {index}{f' ({label})' if label else ''} is no data set of the test case: no "
                       f"secret value of {', '.join(empty)} is kept for it, so a run of it takes "
                       f"{', '.join('QE_SECRET_' + environment_values.key(c) for c in empty)}, else stops")
    return out


def ignore_in_git(folder, pattern):
    """NEW-320: the one way the publish keeps what it writes out of git: pattern a line of folder's .gitignore,
    written once, before the file it keeps out; the .gitignore's own lines stay."""

    ignore = Path(folder) / ".gitignore"
    lines = ignore.read_text(encoding="utf-8").splitlines() if ignore.exists() else []
    if pattern not in (line.strip() for line in lines):
        write_text(ignore, "\n".join(lines + [pattern]) + "\n")


# NEW-320: a file the publish moves or copies aside (<framework>/.agent/removed/<time>/<app>/...: a data file
# written again or rewritten, a script written before secret values were hidden, a file edited by hand) may hold a
# password in plain text: the aside folder's own .gitignore (in <framework>/.agent/removed, so every earlier copy
# too) keeps all of it out of git. The copy stays on this machine, never lost.
ASIDE_IGNORE = "*"
ASIDE_FOLDERS = (".agent", "removed")


def keep_aside_out_of_git(removed_dir, create=False):
    """
    NEW-320: the folder every aside copy of a framework is under (ASIDE_FOLDERS: removed_dir's nearest
    <...>/.agent/removed, else removed_dir) kept out of git (ignore_in_git, ASIDE_IGNORE): a file moved there now, and
    one an earlier publish moved there before this rule. Only when the folder is there, unless create.
    """

    path = Path(removed_dir)
    top = next((f for f in (path, *path.parents) if (f.parent.name, f.name) == ASIDE_FOLDERS), path)
    if create or top.is_dir():
        ignore_in_git(top, ASIDE_IGNORE)


def aside(removed_dir, relative):
    """NEW-320: where a file the publish moves or copies aside goes - removed_dir/relative, its folders made - with
    the aside folder kept out of git first (keep_aside_out_of_git). Every file moved aside takes its place from here
    (publish_writes, update_data_file's backup, the API tests kept aside)."""

    keep_aside_out_of_git(removed_dir, create=True)
    target = Path(removed_dir) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def write_secret_data(data_file, content):
    """Writes content (secret_rows) to the secret data file beside data_file, the Data folder's .gitignore keeping it
    out of git first; None removes one an earlier publish wrote. The columns it holds ([] for none)."""

    path = secret_data_file(data_file)
    if content is None:
        path.unlink(missing_ok=True)
        return []
    ignore_in_git(path.parent, SECRET_DATA_IGNORE)
    write_text(path, json.dumps(content, indent=2, ensure_ascii=False) + "\n")
    return list(dict.fromkeys(column for row in content["Data"] for column in row))


def withheld_lines(relative, data_columns, values, data_sets=(), present=()):
    """The build report's lines for the secret values this publish leaves out of a data file ([] when none): where a
    run reads them. present: the columns a kept data file already has (said when the column was written)."""

    import environment_values
    secret = [(v, c) for v, c in secret_columns(data_columns) if c not in present]
    rows = [values] + [row for _, row in data_sets or ()]
    left = [c for v, c in secret if any(str(row.get(v) or "") for row in rows)]
    if not left:
        return []
    clash = clashing_sets(data_columns, data_sets)
    return [f"{relative}: the secret value of {', '.join(left)} is not written to the data file (it is kept in git): "
            f"a run reads it from {secret_data_file(relative).as_posix()}, which this publish writes beside it and "
            f"git ignores; on a machine without that file a run takes "
            f"{', '.join('QE_SECRET_' + environment_values.key(c) for c in left)} (the application environment's "
            f"credentials)"] + ([
            f"{relative}: data sets {', '.join(repr(n) for n in clash)} share a name but not their secret values: a "
            f"run cannot tell which is its own, so it takes the environment's value or stops - give each data set "
            f"its own name in the test case"] if clash else [])


# NEW-320: the parts of a model that are the test case's own words and reach a published file as text: its title,
# objective (documentation), tags and preconditions, and every text operand of an op (a step's comment line "Step N:
# <its words>", a fail op's reason quoting a step, a check's expected text written in the step), in a test or in a
# page method or flow - its body is also the key the names record keeps it under.
MODEL_TEXT_KEYS = ("test_name", "documentation", "tags", "preconditions")
MODEL_OPS_KEYS = ("steps", "keywords")
# The text operand of an op that is code, not words: a flow's call names its page method (test_model: call).
NAME_OPERANDS = {"call": 0}


def hide_secret_text(model):
    """
    NEW-320: the model as the publish writes it (read_models): the test case's own words (MODEL_TEXT_KEYS) and every
    op's text operands (comment lines, a fail op's reason, a check's written expected text) with the test's secret
    data values hidden as the build report hides them - the one value set (secret_values.data_secret_values over its
    data and data sets, each row by its variables and its columns as secret_columns reads them) and the one masking
    (secret_values.mask_values: a short or number-only value is never cut out of a step number, a time or an id). Its
    data and its code (locators, selectors, names, variables, a call's method name) stay as they are: the data file
    leaves secret columns out (withheld), the git-ignored secret data file has them (secret_rows).
    """

    import secret_values
    if not isinstance(model, dict):
        return model
    data = model.get("data") if isinstance(model.get("data"), dict) else {}
    columns = test_columns(model, data)
    rows = [data] + [values for _, values in model_data_sets(model, data, columns)[0]]
    values = secret_values.data_secret_values([{**row, **{c: row.get(v) for v, c in columns.items()}} for row in rows])
    if not values:
        return model

    def operand(arg, name):
        if name or not isinstance(arg, dict) or not isinstance(arg.get("text"), str):
            return arg
        return {**arg, "text": secret_values.mask_values(arg["text"], values)}

    def words(item):
        if isinstance(item, list):
            return [words(each) for each in item]
        if not isinstance(item, dict):
            return item
        if "op" in item and isinstance(item.get("args"), list):
            return {**item, "args": [operand(arg, NAME_OPERANDS.get(item["op"]) == index)
                                     for index, arg in enumerate(item["args"])]}
        return {k: words(v) for k, v in item.items()}

    return {**model, **{k: secret_values.mask_values(model[k], values) for k in MODEL_TEXT_KEYS if k in model},
            **{k: words(model[k]) for k in MODEL_OPS_KEYS if k in model}}


def recorded_values(values):
    """{column: value} as the data record keeps it: a secret column's value as its digest."""

    return {column: (SECRET_DIGEST + digest(str(value))
                     if secret_column(column) and str(value) and not str(value).startswith(SECRET_DIGEST) else value)
            for column, value in values.items()}


def same_value(cell, recorded):
    """Whether a data cell still holds the value the record kept (a secret's by its digest)."""

    recorded = str(recorded)
    if recorded.startswith(SECRET_DIGEST):
        return digest(str(cell)) == recorded[len(SECRET_DIGEST):]
    return str(cell) == recorded


def varying_defaults(path):
    """
    {column: the value the build wrote} of a published data file's columns whose default differs between runs (the
    data record's "varies", NEW-254), read from the record of the application folder above the file. A cell that no
    longer holds that value (same_value) is a person's: not a default. {} for a file no publish wrote.
    """

    path = Path(path).resolve()
    for root in path.parents:
        if (root / DATA_RECORD).is_file():
            entry = load_data_record(root).get(path.relative_to(root).as_posix())
            if not isinstance(entry, dict):
                return {}
            written = entry.get("written") or {}
            return {column: written.get(column, "") for column in entry.get("varies") or []}
    return {}


def update_data_file(path, data_columns, data, written, backup=None):
    """
    The kept data file brought to the test's columns (stable_columns): the ones it lacks added, with the test's
    values in every row; the ones the test no longer reads removed when nothing is lost (leftover_columns). Values
    already there are never changed. Returns (added, removed, kept unused). backup: a function giving where the
    previous copy of a workbook goes (aside), called only when one is kept.
    """

    import framework_data

    table = read_data_table(path)
    if table is None:
        raise ValueError(f"it has no '{framework_data.DATA_SHEET}' sheet or list of rows")
    headers, rows = table
    if not rows:
        return write_first_row(path, data_columns, data, headers, backup)
    used = set(data_columns.values())
    added = [(variable, column) for variable, column in data_columns.items() if column not in headers]
    removed, kept = leftover_columns(headers, rows, used, written)
    if not added and not removed:
        return [], [], kept

    if Path(path).suffix == ".json":
        content = json.loads(Path(path).read_text(encoding="utf-8"))
        for row in content["Data"]:
            for column in removed:
                row.pop(column, None)
            for variable, column in added:
                row[column] = data.get(variable, "")
        write_text(path, json.dumps(content, indent=2, ensure_ascii=False) + "\n")
    else:
        from openpyxl import load_workbook
        workbook = load_workbook(path)
        sheet = workbook[framework_data.DATA_SHEET]
        cells = [framework_data.cell_text(cell.value) for cell in sheet[1]]
        for index in sorted((i + 1 for i, header in enumerate(cells) if header in removed), reverse=True):
            sheet.delete_cols(index)
        cells = [framework_data.cell_text(cell.value) for cell in sheet[1]]
        while cells and not cells[-1]:
            cells.pop()
        # The data sets: the rows with a value. A row a tester cleared stays empty, never made a data set (BUG-55).
        filled = [row for row in range(2, sheet.max_row + 1)
                  if any(framework_data.cell_text(c.value) for c in sheet[row])]
        for offset, (variable, column) in enumerate(added, start=len(cells) + 1):
            sheet.cell(row=1, column=offset, value=column)
            for row in filled:
                sheet.cell(row=row, column=offset, value=str(data.get(variable, "")))
        # Saved beside the file and renamed over it: a failure while saving never leaves the testers' workbook
        # damaged (BUG-115); backup: where the previous copy is kept first (openpyxl drops what it does not hold).
        if backup is not None:
            replace_with(backup(), lambda tmp: shutil.copy2(path, tmp))
        replace_with(path, workbook.save)
    return [column for _, column in added], removed, kept


def write_first_row(path, data_columns, data, headers, backup=None):
    """A data file whose every row was deleted gets the test's one row again (a run reads a row: none is a failed
    run); the columns it already has stay. Returns (added columns, [], [])."""

    import framework_data

    row = data_row(data_columns, data)
    added = [column for column in row if column not in headers]
    if Path(path).suffix == ".json":
        content = json.loads(Path(path).read_text(encoding="utf-8"))
        content["Data"] = [{**{header: "" for header in headers if header}, **row}]
        write_text(path, json.dumps(content, indent=2, ensure_ascii=False) + "\n")
    else:
        from openpyxl import load_workbook
        workbook = load_workbook(path)
        sheet = workbook[framework_data.DATA_SHEET]
        cells = [framework_data.cell_text(cell.value) for cell in sheet[1]]
        while cells and not cells[-1]:
            cells.pop()
        for column in added:
            cells.append(column)
            sheet.cell(row=1, column=len(cells), value=column)
        # the first row under the headers: rows a tester cleared are empty cells, written over
        for index, header in enumerate(cells, start=1):
            sheet.cell(row=2, column=index, value=str(row.get(header, "")))
        if backup is not None:
            replace_with(backup(), lambda tmp: shutil.copy2(path, tmp))
        replace_with(path, workbook.save)
    return added, [], []
