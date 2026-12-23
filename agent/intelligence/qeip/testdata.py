"""
Test data editor (4.4.7): the values a built test runs with.

A published test reads its values at run time from its data file where builds
publish: the request's project's framework, the test's application's data folder
(built_tests, NEW-160; never another project's files), so an edited value is used
by the next run without a rebuild. Two formats:

Data sheets (the framework's own, written by the publish engine): "Test Data/<test>.json"
{"Data": [row, ...]} and "<test>.xlsx" sheet "Data", one row per data set
(Environment and Identifier pick the row of "Common Test Data"). The run
reads the one config.json TEST_DATA_FORMAT names. Rows are edited in that
file: a build keeps a cell that holds a value of its own (sync_rows), so
nothing is put back after a build. The value the last build generated (the
publisher's .generated copy) is the "built" value a cell can be reset to.
Columns the suite writes itself (Set Data, e.g. an order number) are the
run's, not the person's: shown, never edited. The JSON and Excel copies are
compared and copied one onto the other on request (sync).

    td.get("western_boots")["rows"]
    td.save_rows("western_boots", [{"from": 0, "cells": {"Search Term": "Work Boots"}},
                                   {"from": 0, "cells": {"Environment": "UAT"}}], version)
    td.sync("western_boots", "excel")          # JSON -> Excel
    td.get_common()                            # Common Test Data, the same way

Variable files (agent/output/data/<test>.json, {"SEARCH_TERM": ...}): a build
writes the file again, so the edits are kept apart, in the platform's
data/test_data/<test>.json, and written into the data file again after every
build of the test (reapply).

    {"values": {"SEARCH_TERM": "Work Boots"},      # the user's values
     "built":  {"SEARCH_TERM": "Western Boots"}}   # what the last build wrote

Values whose names look secret (password, card number, security code ...) are
never shown: they can be replaced, not read.
"""

import json
import os
import re
import shutil
import time
from datetime import date, datetime
from datetime import time as day_time
from pathlib import Path

from qeip import schema
from qeip.config import read_json, write_json
from qeip.built_tests import BuiltTests, LegacyPlace
from qeip.pipeline_files import neutral_paths

VALUE_TYPES = (str, int, float, bool)

# The data sheet format every framework shares (publish_paths: DATA_SHEET, COMMON_DATA, NEW_ROW).
DATA_SHEET = neutral_paths().DATA_SHEET
COMMON_DATA = neutral_paths().COMMON_DATA
ROW_KEYS = tuple(neutral_paths().NEW_ROW)
MAX_ROWS = 500
MAX_DIFFERENCES = 50


class StaleEdit(Exception):
    """The data file changed since it was loaded (a run's Set Data, a build, a hand edit)."""


# ============================================================
# Data sheets: read, write, compare
# ============================================================

def column_name(variable):
    """PRODUCT_NAME -> 'Product Name' (framework_publisher.data_column)."""

    words = [w for w in re.split(r"[^A-Za-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", str(variable or ""))) if w]
    return " ".join(w.capitalize() for w in words)


def _from_excel(value):
    """A cell as the framework's Get Data / converter reads it: 10.0 -> 10, a date -> its text."""

    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (datetime, date, day_time)):
        return str(value)
    return value


def _text(value):
    """A cell for comparing: empty and None alike, 10.0 and 10 alike."""

    value = _from_excel(value)
    return "" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def is_sheet(path):
    """A data sheet file: any .xlsx, a .json with {"Data": [rows]}."""

    if path is None:
        return False
    if path.suffix.lower() == ".xlsx":
        return True
    data = read_json(path, None)
    return isinstance(data, dict) and isinstance(data.get(DATA_SHEET), list)


def read_sheet(path):
    """The rows ([{column: value}]) of a data sheet file."""

    if path.suffix.lower() != ".xlsx":
        data = read_json(path, None)
        if not (isinstance(data, dict) and isinstance(data.get(DATA_SHEET), list)):
            raise ValueError(f"{path.name}: not a data sheet ({{\"{DATA_SHEET}\": [rows]}})")
        return [dict(r) for r in data[DATA_SHEET] if isinstance(r, dict)]
    from openpyxl import load_workbook
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:          # not a workbook, locked
        raise ValueError(f"{path.name}: cannot be read ({exc})")
    try:
        sheet = workbook[DATA_SHEET] if DATA_SHEET in workbook.sheetnames else workbook.active
        values = list(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    if not values:
        return []
    header = [None if h is None else str(_from_excel(h)) for h in values[0]]
    rows = []
    for line in values[1:]:
        if any(v not in (None, "") for v in line):
            rows.append({h: _from_excel(line[i] if i < len(line) else None) for i, h in enumerate(header) if h})
    return rows


def columns_of(rows):
    return list(dict.fromkeys(c for r in rows for c in r))


def write_sheet(path, rows, backup_dir=None, delimiter=","):
    """Writes rows into a data sheet file (created when missing); the previous file is copied to backup_dir."""

    if backup_dir and path.exists():
        Path(backup_dir).mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, Path(backup_dir) / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}{path.suffix}")
    if path.suffix.lower() != ".xlsx":
        data = read_json(path, None) if path.exists() else None
        data = data if isinstance(data, dict) else {}
        indent = 2 if not path.exists() or path.read_text(encoding="utf-8").startswith('{\n  "') else 4
        data[DATA_SHEET] = rows
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font
    workbook = load_workbook(path) if path.exists() else Workbook()
    if DATA_SHEET in workbook.sheetnames:
        sheet = workbook[DATA_SHEET]
    elif not path.exists():
        sheet = workbook.active
        sheet.title = DATA_SHEET
    else:
        sheet = workbook.create_sheet(DATA_SHEET)
    header = columns_of(rows)
    width, height = max(sheet.max_column, len(header)), max(sheet.max_row, len(rows) + 1)
    # cells written in place: the workbook's formatting stays. Each value is assigned, None too (sheet.cell(value=None)
    # leaves the old value: a deleted column or row would stay in the Excel copy, NEW-161)
    for c in range(1, width + 1):
        sheet.cell(row=1, column=c).value = header[c - 1] if c <= len(header) else None
        if c <= len(header) and not path.exists():
            sheet.cell(row=1, column=c).font = Font(bold=True)
        for r in range(2, height + 1):
            row = rows[r - 2] if r - 2 < len(rows) else None
            value = row.get(header[c - 1]) if row is not None and c <= len(header) else None
            if isinstance(value, list):
                value = delimiter.join(str(v) for v in value)
            elif isinstance(value, dict):
                value = json.dumps(value, ensure_ascii=False)
            sheet.cell(row=r, column=c).value = value
    tmp = path.with_name(path.stem + ".tmp.xlsx")
    try:
        workbook.save(tmp)
        os.replace(tmp, path)
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise ValueError({"file": f"{path.name} cannot be written: is it open in Excel? Close it and try again"})


def compare(json_rows, excel_rows, secret):
    """How the JSON and Excel copies of a data sheet differ (None: they hold the same)."""

    cj, cx = columns_of(json_rows), columns_of(excel_rows)
    shown = lambda c, v: schema.MASK if secret(c) and _text(v) != "" else _from_excel(v)
    cells = []
    for i in range(max(len(json_rows), len(excel_rows))):
        a = json_rows[i] if i < len(json_rows) else {}
        b = excel_rows[i] if i < len(excel_rows) else {}
        for c in [c for c in cj if c in cx]:
            if _text(a.get(c)) != _text(b.get(c)):
                cells.append({"row": i + 1, "column": c, "json": shown(c, a.get(c)), "excel": shown(c, b.get(c))})
    only_json, only_excel = [c for c in cj if c not in cx], [c for c in cx if c not in cj]
    if not (cells or only_json or only_excel or len(json_rows) != len(excel_rows)):
        return None
    return {"rows": {"json": len(json_rows), "excel": len(excel_rows)}, "only_json": only_json,
            "only_excel": only_excel, "cells": cells[:MAX_DIFFERENCES], "cell_count": len(cells)}


def _secret(column):
    return bool(schema.SECRET_KEY.search(column))


def _masked(column, value):
    return schema.MASK if _secret(column) and value not in (None, "") and not str(value).startswith("${") else value


def _version(path):
    st = path.stat()
    return f"{st.st_mtime_ns}-{st.st_size}"


def _as_before(old, new):
    """A typed value as the type the cell had (a number stays a number)."""

    if isinstance(new, str) and isinstance(old, (int, float)) and not isinstance(old, bool):
        try:
            number = float(new.strip())
            return int(number) if number.is_integer() and isinstance(old, int) else number
        except ValueError:
            return new
    return new


class TestData:
    def __init__(self, paths, commands):
        self.paths = paths
        self.commands = commands
        self.built = BuiltTests(paths)    # the platform's: the request's project's framework (NEW-160)

    @property
    def root(self):
        return self.paths.project_data / "test_data"     # the workspace's own, if it has one

    def _known(self, test):
        """KeyError for a test that is not one of the request's project's (NEW-160: another project's is never read)."""
        self.built.require(test, self.commands.test_cases())

    def _place(self, name, test=True):
        """Where the data is (built_tests.Place): a test's application's in the project's framework; the common
        data's: the framework's own. None when the project has no framework chosen."""
        return self.built.place_of(name) if test else self.built.framework_place()

    def data_file(self, test):
        place = self._place(test)
        for candidate in ((test, test.lower()) if place is not None else ()):
            path = place.data_dir / f"{candidate}.json" if place.data_dir else None
            if path is not None and path.exists():
                return path
        return None

    def _overrides_file(self, test):
        return self.root / f"{test}.json"

    def _overrides(self, test):
        raw = read_json(self._overrides_file(test), {}) or {}
        return {"values": dict(raw.get("values") or {}), "built": dict(raw.get("built") or {})}

    # ---------------- data sheets ----------------

    def _framework_config(self, place):
        return read_json(place.settings_file, {}) or {} if place is not None else {}

    def _reads(self, place):
        """The format the run reads (config.json TEST_DATA_FORMAT): "json" or "excel"."""
        return "excel" if str(self._framework_config(place).get("TEST_DATA_FORMAT", "")).lower() in ("excel", "xlsx") else "json"

    def _files(self, name, test=True):
        """{"json": path or None, "excel": path or None} of a test's data sheet (or the common data's), in the
        request's project's framework only."""
        place = self._place(name, test)
        if place is None:
            return {"json": None, "excel": None}
        out = place.data_files(name) if test else place.common_files()
        if out["json"] is not None and not is_sheet(out["json"]):
            out["json"] = None if test else out["json"]
        return out

    def _sheet_file(self, files, place):
        """The file edited: the one the run reads, else the copy there is. (path, kind) or (None, None)."""
        reads = self._reads(place)
        other = "excel" if reads == "json" else "json"
        if files[reads] is not None:
            return files[reads], reads
        return files[other], (other if files[other] is not None else None)

    def _built(self, path, place):
        """{column: value} the last build generated for the test (the publish engine's record; the older
        publisher's .generated copy of a variable file)."""
        base = place.built_values(path) if place is not None else {}
        if not isinstance(base, dict) or isinstance(base.get(DATA_SHEET), list):
            return {}
        named = column_name if isinstance(place, LegacyPlace) else str      # the older copy is keyed by variable
        return {named(k): v for k, v in base.items() if isinstance(v, VALUE_TYPES)}

    def _usage(self, test):
        """What the published suite reads and writes (Get Data / Set Data, also through the keywords it calls): the
        one walk of e2e/catalog.py. None when it cannot tell: no suite, a suite the catalog does not read (its family
        map's file names), or a file the walk cannot read."""
        place = self._place(test)
        suite = place.found([test]).get(test, (None,))[0] if place is not None else None
        if suite is None:
            return None
        try:
            from e2e.catalog import reads, shared
            if not reads(suite):
                return None
            root = place.root if place.framework else getattr(self.paths, "framework", None) or self.paths.repo
            return shared(root).test_usage(suite)
        except Exception:
            return None

    def _outputs(self, test):
        """The columns the published suite writes itself (Set Data)."""
        usage = self._usage(test)
        return list(usage.writes) if usage else []

    def _unused(self, test, columns):
        """The columns the published suite neither reads (Get Data) nor writes (Set Data): left by an
        earlier build (the publisher keeps a column it no longer fills). [] when it cannot tell: no
        suite, or a column named by a variable (Get Data    ${column})."""
        usage = self._usage(test)
        if usage is None or usage.dynamic:
            return []
        used = {n.lower() for n in list(usage.reads) + list(usage.writes)} | {k.lower() for k in ROW_KEYS}
        return [c for c in columns if c.lower() not in used]

    def _sheet_view(self, name, files, test=True):
        place = self._place(name, test)
        path, kind = self._sheet_file(files, place)
        rows = read_sheet(path)
        columns = columns_of(rows)
        spelled = {c.lower(): c for c in columns}
        built = {spelled[c.lower()]: v for c, v in self._built(path, place).items() if c.lower() in spelled} if test else {}
        outputs = [spelled.get(c.lower(), c) for c in self._outputs(name)] if test else []
        steps = self._value_steps(name) if test else {}
        unused = set(self._unused(name, columns)) if test else set()
        meta = [{"name": c, "secret": _secret(c), "output": c in outputs, "row_key": c in ROW_KEYS, "unused": c in unused,
                 "built": _masked(c, built[c]) if c in built else None, "has_built": c in built,
                 "step": steps.get(_text(built.get(c))) if c in built else None} for c in columns]
        edited = [[i, c] for i, r in enumerate(rows) for c in columns
                  if c in built and c not in outputs and _text(r.get(c)) != _text(built[c])]
        plain = [c for c in columns if _secret(c)
                 and any(_text(r.get(c)) != "" and not _text(r.get(c)).startswith("${") for r in rows)]
        drift, missing = None, None
        if files["json"] is not None and files["excel"] is not None:
            try:
                drift = compare(read_sheet(files["json"]), read_sheet(files["excel"]), _secret)
            except ValueError as exc:
                drift = {"error": str(exc)}
            if drift:
                drift["newer"] = "json" if files["json"].stat().st_mtime >= files["excel"].stat().st_mtime else "excel"
        else:
            missing = "excel" if files["excel"] is None else "json"
        reads = self._reads(place)
        return {"test": name, "format": "sheet", "reads": reads, "edits": kind, "reads_missing": kind != reads,
                "data_file": self.paths.rel(path), "version": _version(path),
                "files": {k: (self.paths.rel(v) if v else None) for k, v in files.items()},
                "columns": meta, "rows": [{c: _masked(c, r.get(c)) for c in columns} for r in rows],
                "edited": edited, "plain_secrets": plain, "outputs": outputs, "drift": drift, "missing": missing}

    def _save_sheet(self, name, files, changes, version, test=True):
        place = self._place(name, test)
        path, _ = self._sheet_file(files, place)
        if path is None:
            raise ValueError({"test": "no published data file: build the test first"})
        if version and version != _version(path):
            raise StaleEdit(f"{path.name} changed since it was opened (a run writes its results into it): "
                            "reload, then make the change again")
        if not isinstance(changes, list) or not changes:
            raise ValueError({"rows": "a list of rows"})
        if len(changes) > MAX_ROWS:
            raise ValueError({"rows": f"at most {MAX_ROWS} rows"})
        current = read_sheet(path)
        columns = columns_of(current)
        built = {c: v for c, v in self._built(path, place).items() if c in columns} if test else {}
        outputs = set(self._outputs(name)) if test else set()
        errors, rows = {}, []
        for n, item in enumerate(changes, 1):
            src = item.get("from") if isinstance(item, dict) else "bad"
            cells = item.get("cells") or {} if isinstance(item, dict) else None
            if src is not None and (isinstance(src, bool) or not isinstance(src, int) or not 0 <= src < len(current)):
                errors[f"row {n}"] = "not a row of the file"
                continue
            if not isinstance(cells, dict):
                errors[f"row {n}"] = "cells: {column: value}"
                continue
            bad = [c for c, v in cells.items() if c not in columns or (v is not None and not isinstance(v, VALUE_TYPES))]
            if bad:
                errors[f"row {n}"] = f"not a column, or not text / a number: {', '.join(map(str, bad))}"
                continue
            if src is not None:
                row = {c: current[src].get(c) for c in columns}
            else:                          # a new row: the first row's Environment and Identifier, the rest empty
                row = {c: (current[0].get(c) if current and c in ROW_KEYS else "") for c in columns}
            for c, v in cells.items():
                if c in outputs:
                    continue               # the run writes it
                if _secret(c) and v in ("", schema.MASK):
                    continue               # a masked secret left as it is
                if v is None:
                    if c in built:
                        row[c] = built[c]
                    continue
                row[c] = _as_before(row.get(c), v)
            rows.append(row)
        if errors:
            raise ValueError(errors)
        delimiter = str(self._framework_config(place).get("DATA_DELIMITER") or ",")
        write_sheet(path, rows, self.paths.backups, delimiter)
        mask = lambda rs: [{c: _masked(c, v) for c, v in r.items()} for r in rs]
        return mask(current), mask(rows)

    def _sync(self, name, files, to, test=True):
        if to not in ("json", "excel"):
            raise ValueError({"to": "json or excel"})
        source = files["excel" if to == "json" else "json"]
        if source is None:
            raise ValueError({"to": f"there is no {'Excel' if to == 'json' else 'JSON'} file to copy from"})
        target = files[to] or source.with_suffix(".json" if to == "json" else ".xlsx")
        rows = read_sheet(source)
        delimiter = str(self._framework_config(self._place(name, test)).get("DATA_DELIMITER") or ",")
        write_sheet(target, rows, self.paths.backups, delimiter)
        return {"from": self.paths.rel(source), "to": self.paths.rel(target), "rows": len(rows)}

    # ---------------- read ----------------

    def get(self, test):
        self._known(test)
        files = self._files(test)
        if files["json"] is not None or files["excel"] is not None:
            return self._sheet_view(test, files)
        path = self.data_file(test)
        current = read_json(path, {}) if path else None
        overrides = self._overrides(test)
        steps = self._value_steps(test)
        rows = []
        if isinstance(current, dict):
            for key, value in current.items():
                secret = bool(schema.SECRET_KEY.search(key))
                edited = key in overrides["values"]
                built = overrides["built"].get(key, value) if edited else value
                editable = isinstance(value, VALUE_TYPES)
                rows.append({"key": key, "value": schema.MASK if secret and value not in (None, "") else value,
                             "built": (schema.MASK if secret and built not in (None, "") else built),
                             "secret": secret, "edited": edited, "editable": editable,
                             "step": steps.get(str(value)) or steps.get(str(built))})
        stale = sorted(k for k in overrides["values"] if not isinstance(current, dict) or k not in current)
        return {"test": test, "format": "variables", "data_file": self.paths.rel(path) if path else None,
                "values": rows, "stale": stale}

    def get_common(self):
        files = self._files(COMMON_DATA, test=False)
        if files["json"] is None and files["excel"] is None:
            return {"test": None, "format": None, "data_file": None, "rows": [], "columns": []}
        return {**self._sheet_view(COMMON_DATA, files, test=False), "test": None}

    def overview(self, names=None):
        """The test list: per test its rows, edited cells, secrets in plain text, outputs, copies differing, last run."""
        out = []
        for t in self.commands.test_cases():
            name = t["name"]
            if names is not None and name not in names:
                continue
            row = {"name": name, "built": False, "format": None, "rows": 0, "edited": 0, "plain_secrets": [],
                   "outputs": [], "drift": False, "last_run": None}
            report = read_json(self.paths.generated / name / "run_report.json", None)
            if isinstance(report, dict):
                row["last_run"] = (report.get("run_result") or report.get("robot") or {}).get("result") or ("ERROR" if report.get("error") else None)
            try:
                d = self.get(name)
            except (KeyError, ValueError) as exc:
                row["error"] = str(exc)
                out.append(row)
                continue
            if d["format"] == "sheet":
                row.update(built=True, format="sheet", rows=len(d["rows"]), edited=len(d["edited"]),
                           plain_secrets=d["plain_secrets"], outputs=d["outputs"],
                           drift=bool(d["drift"]) or bool(d["missing"]))
            elif d["data_file"]:
                row.update(built=True, format="variables", rows=1, edited=sum(1 for v in d["values"] if v["edited"]),
                           plain_secrets=[])
            out.append(row)
        return out

    def _value_steps(self, test):
        """{value: step number} of the data values the last build decided (data_review.json)."""
        review = read_json(self.paths.generated / test / "data_review.json", {}) or {}
        out = {}
        for d in review.get("decisions") or []:
            if isinstance(d, dict) and d.get("data") and d.get("value") is not None:
                out.setdefault(str(d["value"]), d.get("step"))
        return out

    # ---------------- write ----------------

    def save_rows(self, test, rows, version=None):
        """A data sheet's rows: [{"from": row index or None (new), "cells": {column: value, None: built}}],
        in the new order (a row left out is deleted). Returns (before, after) masked."""
        self._known(test)
        return self._save_sheet(test, self._files(test), rows, version)

    def save_common(self, rows, version=None):
        return self._save_sheet(COMMON_DATA, self._files(COMMON_DATA, test=False), rows, version, test=False)

    def delete_common_column(self, column, version=None):
        """NEW-161: a column of the common data taken out of every row of both copies (JSON and Excel). Environment
        and Identifier pick the row: they stay. Returns (before, after) for the audit (a secret's values masked)."""
        if not isinstance(column, str) or not column.strip():
            raise ValueError({"column": "the name of a column"})
        if column.casefold() in {k.casefold() for k in ROW_KEYS}:
            raise ValueError({"column": f"{column} picks the row of the common data: it cannot be deleted"})
        files = self._files(COMMON_DATA, test=False)
        place = self._place(COMMON_DATA, test=False)
        path, _ = self._sheet_file(files, place)
        if path is None:
            raise ValueError({"column": "there is no Common Test Data file"})
        if version and version != _version(path):
            raise StaleEdit(f"{path.name} changed since it was opened: reload, then delete the column again")
        delimiter = str(self._framework_config(place).get("DATA_DELIMITER") or ",")
        changed, before = [], {}
        for copy in (f for f in files.values() if f is not None):
            rows = read_sheet(copy)
            if not any(column in r for r in rows):
                continue
            before[self.paths.rel(copy)] = [_masked(column, r.get(column)) for r in rows]
            write_sheet(copy, [{c: v for c, v in r.items() if c != column} for r in rows], self.paths.backups, delimiter)
            changed.append(self.paths.rel(copy))
        if not changed:
            raise ValueError({"column": f"the common data has no column {column}"})
        return {"column": column, "values": before}, {"column": column, "deleted_from": changed}

    def sync(self, test, to):
        """Copies the test's data sheet onto its other format: to "excel" (JSON -> Excel) or "json"."""
        self._known(test)
        return self._sync(test, self._files(test), to)

    def sync_common(self, to):
        return self._sync(COMMON_DATA, self._files(COMMON_DATA, test=False), to, test=False)

    def save(self, test, changes):
        """A variable file: changes {key: new value, or None for the built value}. Returns (before, after) masked."""
        self._known(test)
        path = self.data_file(test)
        if path is None:
            raise ValueError({"test": "no published data file: build the test first"})
        if not isinstance(changes, dict) or not changes:
            raise ValueError({"changes": "an object of value changes"})
        current = read_json(path, {}) or {}
        overrides = self._overrides(test)
        errors = {}
        for key, value in changes.items():
            if key not in current:
                errors[key] = "not a value of this test"
            elif value is not None and not isinstance(value, VALUE_TYPES):
                errors[key] = "text, a number or true / false"
            elif value is not None and not isinstance(current[key], VALUE_TYPES):
                errors[key] = "this value is a list or object: VALIQE keeps it as it is here"
        if errors:
            raise ValueError(errors)
        before = schema.mask_map(dict(current))
        for key, value in changes.items():
            secret = bool(schema.SECRET_KEY.search(key))
            if secret and value in ("", schema.MASK):
                continue                                  # a masked secret left as it is
            if value is None:
                if key in overrides["values"]:
                    current[key] = overrides["built"].get(key, current[key])
                    overrides["values"].pop(key)
                    overrides["built"].pop(key, None)
                continue
            if key not in overrides["values"]:
                overrides["built"][key] = current[key]
            overrides["values"][key] = value
            current[key] = value
        write_json(path, current, backup_dir=self.paths.backups)
        self._write_overrides(test, overrides)
        return before, schema.mask_map(dict(current))

    def _write_overrides(self, test, overrides):
        f = self._overrides_file(test)
        if overrides["values"]:
            write_json(f, overrides)
        elif f.exists():
            f.unlink()

    def reapply(self, test):
        """After a build: the user's values into the newly written variable file. Returns keys applied.
        (A data sheet needs none: the build keeps a cell with a value of its own.)"""
        overrides = self._overrides(test)
        path = self.data_file(test)
        if not overrides["values"] or path is None or is_sheet(path):
            return []
        current = read_json(path, {}) or {}
        applied = []
        for key, value in overrides["values"].items():
            if key in current:
                overrides["built"][key] = current[key]     # the build's value, for "reset"
                current[key] = value
                applied.append(key)
        if applied:
            write_json(path, current)
            self._write_overrides(test, overrides)
        return applied

    def edited_tests(self):
        return sorted(f.stem for f in self.root.glob("*.json")) if self.root.is_dir() else []
