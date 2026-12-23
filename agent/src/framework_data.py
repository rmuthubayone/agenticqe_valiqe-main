"""
Framework data: a test's values from the framework it is published to,
Apps/<app>/Data/<test>.xlsx (sheet "Data", written by
framework_publisher.py), read as the framework's own tests read it
(web_common.data / webCommon.ts data): data set QE_DATA_ROW (default 1),
empty cells from the row of Test Data/Common Test Data.xlsx with its
Environment (QE_ENV) and Identifier.

The orchestrator's run gives them to the test's Robot copy (agent/output)
as Robot variables, so a run - with discovery rounds or not - uses the
data the framework holds, not the values the test case was built with.

Usage:
    python agent\\src\\framework_data.py <Apps folder> <app> <test> [VARIABLE ...]
"""

import datetime
import json
import os
import sys
from pathlib import Path


# ============================================================
# Configuration
# ============================================================

DATA_SHEET = "Data"
DATA_ROW_VARIABLE = "QE_DATA_ROW"
ENV_VARIABLE = "QE_ENV"
COMMON_DATA = Path("Test Data") / "Common Test Data.xlsx"
DATA_RECORD = ".generated-data.json"     # Apps/<app>/: the publish engine's record of each data file's columns


# ============================================================
# Workbooks
# ============================================================

def cell_text(value):
    """A cell as text: a date as YYYY-MM-DD (with its time when it has one), 7.0 as 7."""

    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat() if value.time() == datetime.time() else value.isoformat(sep=" ")
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def sheet_rows(path):
    """The rows of the workbook's Data sheet as {column: text}; empty rows left out."""

    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(workbook[DATA_SHEET].iter_rows(values_only=True)) if DATA_SHEET in workbook.sheetnames else []
    finally:
        workbook.close()
    headers = [cell_text(h) for h in rows[0]] if rows else []
    return [{h: cell_text(v) for h, v in zip(headers, row) if h} for row in rows[1:]
            if any(cell_text(v) for v in row)]


def data_file(apps_dir, app, test):
    return Path(apps_dir) / app / "Data" / f"{test}.xlsx"


def data_row(apps_dir, app, test):
    """
    The test's data set in the framework ({column: value}), None when the
    framework has no data file for it. Raises ValueError for a row it does not have.
    """

    file = data_file(apps_dir, app, test)
    if not file.exists():
        return None
    rows = sheet_rows(file)
    index = int(os.environ.get(DATA_ROW_VARIABLE, "1") or 1)
    if not 1 <= index <= len(rows):
        raise ValueError(f"{file.name} has {len(rows)} data row(s); row {index} was asked for")
    row = rows[index - 1]
    common_file = Path(apps_dir).parent / COMMON_DATA
    env = os.environ.get(ENV_VARIABLE, "").strip() or row.get("Environment", "")
    if (env or row.get("Identifier")) and common_file.exists():
        common = next((r for r in sheet_rows(common_file)
                       if r.get("Environment", "") == env and r.get("Identifier", "") == row.get("Identifier", "")),
                      None)
        if common is None:
            raise ValueError(f"{common_file.name} has no row for Environment '{env}' and "
                             f"Identifier '{row.get('Identifier', '')}'")
        row = {**common, **{k: v for k, v in row.items() if v}}
    return row


def framework_values(apps_dir, app, test, variables):
    """
    (values, file): {VARIABLE: value} for the test's variables whose column
    (framework_publisher.data_column) the framework's data set has; file:
    its data file, None when it has none (the test case's values are used).
    """

    from framework_publisher import data_column

    row = data_row(apps_dir, app, test)
    if row is None:
        return {}, None
    # The column the publish engine gave each variable (it keeps a renamed data field's column): its record.
    columns = record_columns(apps_dir, app, test)
    values = {}
    for variable in variables:
        column = columns.get(variable) or data_column(variable)
        if column in row:
            values[variable] = row[column]
    return values, data_file(apps_dir, app, test)


def record_columns(apps_dir, app, test):
    """{VARIABLE: column} of the test's data file as the publish engine wrote it (.generated-data.json), {} without."""

    try:
        record = json.loads((Path(apps_dir) / app / DATA_RECORD).read_text(encoding="utf-8"))
        return dict((record.get(f"Data/{test}.xlsx") or {}).get("columns") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 3:
        raise SystemExit("Usage: python agent\\src\\framework_data.py <Apps folder> <app> <test> [VARIABLE ...]")
    apps_dir, app, test, variables = argv[0], argv[1], argv[2], argv[3:]
    if variables:
        values, file = framework_values(apps_dir, app, test, variables)
    else:
        values, file = data_row(apps_dir, app, test), data_file(apps_dir, app, test)
    print(json.dumps({"file": str(file) if file else None, "values": values}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
