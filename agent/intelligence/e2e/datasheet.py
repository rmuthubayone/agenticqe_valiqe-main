"""Data sheets: the frameworks' test data files (sheet Data), Excel (.xlsx) or JSON (.json), read and written the way
the frameworks' Libraries/DataSource.py and Excel.py read them, so a sheet written here reads the same through their
Get Data.

A row is a dictionary column -> text, None for an empty cell. In JSON a list is one delimited value (DATA_DELIMITER),
numbers are read as Excel's are (10.0 -> "10"), true / false as "True" / "False".
"""
import json
from pathlib import Path

from e2e import safefile

SHEET = "Data"
EXTENSIONS = {"excel": ".xlsx", "json": ".json"}


def extension(test_data_format):
    """The file extension of a TEST_DATA_FORMAT (excel / json)."""
    fmt = str(test_data_format or "excel").strip().lower()
    if fmt not in EXTENSIONS:
        raise ValueError(f"TEST_DATA_FORMAT is '{test_data_format}': use excel or json")
    return EXTENSIONS[fmt]


def text(value, delimiter=","):
    """A value as the cell text Get Data returns: None for empty, lists joined with the delimiter."""
    if isinstance(value, (list, tuple)):
        return delimiter.join("" if item is None else text(item, delimiter) for item in value)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def read_rows(path, delimiter=",", sheet=SHEET):
    """The rows of the sheet (column -> text), trailing empty rows left out. Columns keep their order."""
    path = Path(path)
    if path.suffix.lower() == ".json":
        content = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = content.get(sheet) if isinstance(content, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"{path} has no sheet '{sheet}' (a list of objects, one per row)")
        columns = {}
        for row in rows:
            columns.update(dict.fromkeys(row))
        data = [{c: text(row.get(c), delimiter) for c in columns} for row in rows]
    else:
        import openpyxl
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet not in workbook.sheetnames:
                raise ValueError(f"{path} has no sheet '{sheet}'")
            cells = list(workbook[sheet].iter_rows(values_only=True))
        finally:
            workbook.close()
        headers = [text(h) for h in cells[0]] if cells else []
        data = []
        for cell_row in cells[1:]:
            row = {}
            for header, value in zip(headers, cell_row):
                if header and header not in row:
                    row[header] = text(value)
            data.append(row)
    while data and not any(v not in (None, "") for v in data[-1].values()):
        data.pop()
    return data


def write_sheet(path, rows, columns=None):
    """Writes rows (column -> value) as sheet Data of a new file, .xlsx or .json by its extension. Every column is
    written, in order (an empty value is an empty cell), as Set Data needs the columns it writes to exist."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if columns is None:
        columns = list(dict.fromkeys(c for row in rows for c in row))
    if path.suffix.lower() == ".json":
        content = {SHEET: [{c: "" if row.get(c) is None else row.get(c) for c in columns} for row in rows]}
        safefile.write_text(path, json.dumps(content, indent=2, ensure_ascii=False) + "\n")     # whole or not at all
        return path
    import openpyxl
    from openpyxl.styles import Font
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = SHEET
    sheet.append(list(columns))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([None if row.get(c) in (None, "") else text(row.get(c)) for c in columns])
    as_text(sheet)
    sheet.freeze_panes = "A2"
    safefile.replace_with(path, workbook.save)       # whole or not at all
    return path


def as_text(sheet):
    """Cells whose text starts with '=' stay text (openpyxl would write them as formulas) - the header row too: a
    column name is typed by a person, and a formula there would run when the sheet is opened."""
    for row in sheet.iter_rows(min_row=1):
        for c in row:
            if isinstance(c.value, str) and c.value.startswith("="):
                c.data_type = "s"


def find_sheet(folder, stem, preferred_extension=".json"):
    """The data file <stem>.json / .xlsx in folder, the preferred extension first; None when neither exists."""
    for ext in dict.fromkeys([preferred_extension, ".json", ".xlsx"]):
        candidate = Path(folder) / f"{stem}{ext}"
        if candidate.is_file():
            return candidate
    return None


def all_sheets(folder, stem):
    """Every data file of the stem, whatever its extension (.json and .xlsx may both be there): a stale one of
    another extension is still the scenario's old data (ARC-43)."""
    return [Path(folder) / f"{stem}{ext}" for ext in (".json", ".xlsx") if (Path(folder) / f"{stem}{ext}").is_file()]
