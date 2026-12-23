"""
Reference test case reader: reads test case workbooks (.xlsx, .xlsm,
.csv) into one JSON record per test case, for the test case generator's
retrieval (reference_index.py). The workbooks are only read, never
changed; every record points back to its file, sheet and rows.

Layouts recognised per sheet (the header row is found by its column
names, see FIELD_HEADERS):
  - one row per step: a row with a test id / title starts a test, the
    rows below with those cells empty (or merged) continue it;
  - one row per test: the steps (and expected results) as numbered
    lines in one cell.
Columns not recognised are kept per test under "fields".

Duplicates: the same text (case and spacing ignored) is an exact
duplicate; step words overlapping NEAR_DUPLICATE or more a near
duplicate. Both keep "duplicate_of" the first record.

Pages (reference_pages.py): each record gets "pages" (the page each
step is on, from the test's own words) and "main_page" (the page with
the most steps), for the page filter of page queries.

Usage:
    python agent\\reference\\reader\\reference_reader.py [inputs ...]
        [--out agent\\reference\\index\\tests.jsonl]
        [--mapping mapping.json]

mapping.json overrides header recognition per sheet ("*" = any sheet):
    {"*": {"Test Steps Performed": "steps", "Outcome": "expected"}}
"""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook

import reference_pages


REFERENCE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_INPUT = REFERENCE_DIR / "workbooks"
DEFAULT_OUTPUT = REFERENCE_DIR / "index" / "tests.jsonl"

WORKBOOK_SUFFIXES = {".xlsx", ".xlsm"}
CSV_SUFFIXES = {".csv"}

# Header names per field, compared after normalize_header ("Expected
# Result(s)" -> "expected results"). The longest matching name wins.
FIELD_HEADERS = {
    "id": [
        "test case id", "testcase id", "tc id", "test id", "case id",
        "test case no", "test case number", "tc no", "tc number", "id",
        "key", "issue key", "test key",
    ],
    "title": [
        "test case name", "test case title", "testcase name", "test name",
        "test title", "title", "test scenario", "scenario", "summary",
        "test case", "testcase", "name",
    ],
    "description": [
        "description", "test description", "test case description",
        "objective", "purpose",
    ],
    "preconditions": [
        "precondition", "preconditions", "pre condition", "pre conditions",
        "prerequisite", "prerequisites", "pre requisite", "pre requisites",
    ],
    "step_no": ["step no", "step number", "step id", "step num", "step #"],
    "steps": [
        "test steps", "test step", "steps", "step", "step description",
        "step details", "step action", "steps to reproduce", "action",
        "actions", "procedure",
    ],
    "data": ["test data", "data", "input data", "input", "inputs"],
    "expected": [
        "expected result", "expected results", "expected outcome",
        "expected", "expected behaviour", "expected behavior",
        "expected output",
    ],
}

# Words of a step-number column ("Step No", "Step #").
STEP_NUMBER_WORDS = {"no", "number", "num", "#", "id"}

# A header row has at least this many recognised fields, steps or title
# among them; it is searched in the first HEADER_SEARCH_ROWS rows.
MIN_HEADER_FIELDS = 2
HEADER_SEARCH_ROWS = 15

# "1. Open", "Step 2: Click", "3) Verify" at the start of a line.
NUMBERED_LINE = re.compile(r"^\s*(?:step\s*)?(\d{1,3})\s*[.):\-]\s+", re.IGNORECASE)

# Several numbered items on one line: "1. Open the site 2. Click Login".
INLINE_NUMBER = re.compile(r"(?:^|\s)(\d{1,2})[.)]\s+")

NEAR_DUPLICATE = 0.9

# Rarest words per record used to find near-duplicate candidates.
BLOCKING_WORDS = 4

# Tests that differ in these words check opposite outcomes ("is
# displayed" / "is not displayed"): never duplicates. Contractions
# appear split ("isn't" -> "isn", "t").
NEGATION_WORDS = {
    "not", "no", "never", "without", "cannot", "none", "nor", "unable",
    "isn", "aren", "doesn", "don", "didn", "won", "wasn", "weren",
    "shouldn", "couldn", "hasn", "haven",
}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in",
    "is", "it", "of", "on", "or", "should", "that", "the", "then", "to",
    "with",
}


# ============================================================
# Cells and text
# ============================================================

def cell_text(value):
    """
    A cell as text: integral floats without ".0", dates as ISO.
    """

    if value is None:
        return ""

    if isinstance(value, float) and value.is_integer():
        return str(int(value))

    if hasattr(value, "isoformat"):
        return value.isoformat()

    return str(value).strip()


def normalize_header(value):
    return " ".join(re.findall(r"[a-z0-9#]+", cell_text(value).lower()))


def normalize_text(value):
    return " ".join(str(value or "").lower().split())


def words(value):
    return [w for w in re.findall(r"[a-z0-9]+", str(value or "").lower())]


def split_numbered(text):
    """
    The items of a cell: numbered lines ("1. ...", "Step 2: ...") or,
    without numbers, its non-empty lines. A line without a number
    continues the item before it.
    """

    text = cell_text(text)

    if not text:
        return []

    lines = [line for line in text.splitlines() if line.strip()]

    # One line holding several numbered items.
    if len(lines) == 1 and len(INLINE_NUMBER.findall(lines[0])) >= 2:
        parts = INLINE_NUMBER.split(lines[0])
        # parts: [before, n1, item1, n2, item2, ...]
        items = [parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)]
        return [item for item in items if item]

    if not any(NUMBERED_LINE.match(line) for line in lines):
        return [line.strip() for line in lines]

    items = []

    for line in lines:
        match = NUMBERED_LINE.match(line)

        if match:
            items.append(line[match.end():].strip())
        elif items:
            items[-1] = f"{items[-1]} {line.strip()}"
        else:
            items.append(line.strip())

    return [item for item in items if item]


# ============================================================
# Header recognition
# ============================================================

def header_field(header, overrides):
    """
    The field a column header names, or None.
    """

    if header in overrides:
        return overrides[header]

    normalized = normalize_header(header)

    if not normalized:
        return None

    best, best_length = None, 0

    for field, names in FIELD_HEADERS.items():
        for name in names:
            if normalized == name and len(name) > best_length:
                best, best_length = field, len(name)

    if best:
        return best

    # Longer headers: "Expected Result (per step)", "Pre-conditions / Setup",
    # and test-management exports ("Test Script (Step-by-Step) - Step",
    # "... - Test Data", "Test Script (Plain Text)").
    words = set(normalized.split())

    if "expected" in words:
        return "expected"

    if "precondition" in normalized.replace(" ", "") or "prerequisite" in normalized:
        return "preconditions"

    if "data" in words:
        return "data"

    if words & {"step", "steps"} and not words & STEP_NUMBER_WORDS:
        return "steps"

    if words & {"script", "bdd", "gherkin"}:
        return "script"

    return None


def find_header(rows, overrides):
    """
    (row index, {column index: field}, {column index: header}) of the
    header row, or None.
    """

    best = None

    for index, row in enumerate(rows[:HEADER_SEARCH_ROWS]):
        candidates = {}
        headers = {}

        for column, value in enumerate(row):
            text = cell_text(value)
            field = header_field(text, overrides)

            if text:
                headers[column] = text

            if field:
                candidates.setdefault(field, []).append(column)

        # "Step" next to "Step Description": the bare one numbers the steps.
        steps = candidates.get("steps", [])
        bare = [c for c in steps if normalize_header(headers[c]) == "step"]

        if len(steps) > 1 and bare:
            candidates["steps"] = [c for c in steps if c not in bare]
            candidates.setdefault("step_no", bare)

        # First column of each field; every test-script column (plain
        # text, BDD).
        columns = {cols[0]: field for field, cols in candidates.items()}
        columns.update({c: "script" for c in candidates.get("script", [])})
        fields = set(columns.values())

        if (
            len(fields) >= MIN_HEADER_FIELDS
            and fields & {"steps", "title"}
            and (best is None or len(fields) > len(set(best[1].values())))
        ):
            best = (index, columns, headers)

    return best


# ============================================================
# Sheets to test cases
# ============================================================

def read_rows(path):
    """
    [(sheet name, [row tuples])] of a workbook or CSV file.
    """

    if path.suffix.lower() in CSV_SUFFIXES:
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                with open(path, newline="", encoding=encoding) as file:
                    return [(path.stem, [tuple(row) for row in csv.reader(file)])]
            except UnicodeDecodeError:
                continue

        raise ValueError("unknown text encoding")

    workbook = load_workbook(path, read_only=True, data_only=True)

    try:
        return [
            (sheet.title, [tuple(row) for row in sheet.iter_rows(values_only=True)])
            for sheet in workbook.worksheets
        ]
    finally:
        workbook.close()


def new_test(first_row):
    return {
        "rows": [first_row, first_row],
        "id": "", "title": "", "description": "", "preconditions": "",
        "steps": [], "expected": [], "fields": {}, "script": "", "cells": [],
    }


def add_text(test, field, text):
    if text and text not in test[field].split("\n"):
        test[field] = f"{test[field]}\n{text}".strip()


def whole_cell(value):
    """
    A cell as one item, its lines kept ("Fill the fields: / * Name").
    """

    lines = [line.rstrip() for line in cell_text(value).splitlines() if line.strip()]

    return ["\n".join(lines)] if lines else []


def add_step_cells(test, step_cell, data_cell, expected_cell, whole=False):
    """
    The step(s) of one row. whole (a sheet with one row per step): the
    cell is one step, its lines (bullets, wrapped text) part of it.
    Else several numbered lines in one cell are several steps; expected
    results pair with them when the counts match, else they are the
    test's overall expected results.
    """

    split = whole_cell if whole else split_numbered
    steps = split(step_cell)
    expected = split(expected_cell)
    data = cell_text(data_cell)

    if not steps:
        test["expected"].extend(expected)
        return

    paired = len(expected) == len(steps)

    for index, text in enumerate(steps):
        test["steps"].append({
            "n": len(test["steps"]) + 1,
            "text": text,
            "data": data if len(steps) == 1 else "",
            "expected": expected[index] if paired else "",
        })

    if not paired:
        test["expected"].extend(expected)

    if data and len(steps) > 1:
        test["fields"].setdefault("test data", data)


def sheet_tests(rows, columns, headers, header_index):
    """
    Test cases of a sheet below its header row.
    """

    by_field = {field: column for column, field in columns.items()}
    key_column = by_field.get("id", by_field.get("title"))

    def value(row, field):
        column = by_field.get(field)
        return cell_text(row[column]) if column is not None and column < len(row) else ""

    tests = []
    current = None
    current_key = None

    for index in range(header_index + 1, len(rows)):
        row = rows[index]
        row_number = index + 1

        if not any(cell_text(cell) for cell in row):
            continue

        key = cell_text(row[key_column]) if key_column is not None and key_column < len(row) else ""

        # A new key starts a test; an empty or repeated key continues it.
        # Without an id / title column every row is a test.
        if current is None or key_column is None or (key and key != current_key):
            current = new_test(row_number)
            current_key = key
            tests.append(current)

        current["rows"][1] = row_number

        for field in ("id", "title"):
            if not current[field]:
                current[field] = value(row, field)

        for field in ("description", "preconditions"):
            add_text(current, field, value(row, field))

        current["cells"].append((value(row, "steps"), value(row, "data"), value(row, "expected")))

        for column, field in columns.items():
            if field == "script" and column < len(row):
                add_text(current, "script", cell_text(row[column]))

        for column, header in headers.items():
            if column in columns or column >= len(row):
                continue

            text = cell_text(row[column])

            if text:
                current["fields"].setdefault(header, text)

    # One row per step when a test spans several step rows: then a step
    # cell is one step, whatever lines it holds.
    step_rows = any(sum(1 for cells in t["cells"] if cells[0]) > 1 for t in tests)

    for test in tests:
        for cells in test.pop("cells"):
            add_step_cells(test, *cells, whole=step_rows)

        # A test written as a script (plain text / BDD) instead of steps.
        if not test["steps"] and test["script"]:
            add_step_cells(test, test["script"], "", "")

    return [test for test in tests if test["steps"] or test["title"]]


# ============================================================
# Records
# ============================================================

def search_text(test):
    lines = [test["title"], test["description"], test["preconditions"]]

    for step in test["steps"]:
        lines.append(step["text"])
        lines.append(step["data"])
        lines.append(step["expected"])

    lines.extend(test["expected"])

    return "\n".join(line for line in lines if line)


def make_record(test, source_file, sheet):
    source = {"file": source_file, "sheet": sheet, "rows": test["rows"]}
    reference = f"{source_file}#{sheet}!{test['rows'][0]}"
    text = search_text(test)
    flags = []

    if not test["steps"]:
        flags.append("no_steps")
    elif len(test["steps"]) == 1:
        flags.append("single_step")

    if not test["expected"] and not any(step["expected"] for step in test["steps"]):
        flags.append("no_expected_result")

    return {
        "id": "ref-" + hashlib.sha1(reference.encode("utf-8")).hexdigest()[:10],
        "source_id": test["id"],
        "source": source,
        "title": test["title"],
        "description": test["description"],
        "preconditions": test["preconditions"],
        "steps": test["steps"],
        "expected": test["expected"],
        "fields": test["fields"],
        "flags": flags,
        "text": text,
        "text_hash": hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest(),
        "duplicate_of": None,
    }


def read_file(path, root, mapping):
    """
    (records, sheet reports) of one file.
    """

    records = []
    reports = []

    try:
        relative = str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        relative = str(path)

    for sheet, rows in read_rows(path):
        overrides = {**mapping.get("*", {}), **mapping.get(sheet, {})}
        header = find_header(rows, overrides)
        report = {"file": relative, "sheet": sheet, "rows": len(rows)}

        if header is None:
            report["skipped"] = "no header row with test case columns found"
            reports.append(report)
            continue

        header_index, columns, headers = header
        tests = sheet_tests(rows, columns, headers, header_index)
        sheet_records = [make_record(test, relative, sheet) for test in tests]
        records.extend(sheet_records)

        report.update({
            "header_row": header_index + 1,
            "columns": {headers[column]: field for column, field in columns.items()},
            "other_columns": [h for c, h in headers.items() if c not in columns],
            "tests": len(sheet_records),
            "steps": sum(len(r["steps"]) for r in sheet_records),
        })
        reports.append(report)

    return records, reports


# ============================================================
# Duplicates
# ============================================================

def mark_duplicates(records):
    """
    Sets duplicate_of (exact text, then near duplicates by word
    overlap). Returns (exact, near) counts.
    """

    first_by_hash = {}
    exact = 0

    for record in records:
        first = first_by_hash.setdefault(record["text_hash"], record["id"])

        if first != record["id"]:
            record["duplicate_of"] = first
            record["duplicate_score"] = 1.0
            exact += 1

    originals = [r for r in records if not r["duplicate_of"]]
    word_sets = {
        r["id"]: {w for w in words(r["text"]) if w not in STOPWORDS and len(w) > 1}
        for r in originals
    }
    negations = {
        r["id"]: sum(w in NEGATION_WORDS for w in words(r["text"]))
        for r in originals
    }
    frequency = Counter(w for ws in word_sets.values() for w in ws)

    # Candidates share one of their rarest words.
    blocks = {}

    for record in originals:
        rare = sorted(word_sets[record["id"]], key=lambda w: (frequency[w], w))[:BLOCKING_WORDS]

        for word in rare:
            blocks.setdefault(word, []).append(record["id"])

    order = {record["id"]: index for index, record in enumerate(originals)}
    by_id = {record["id"]: record for record in originals}
    near = 0

    for record in originals:
        own = word_sets[record["id"]]

        if not own:
            continue

        candidates = {
            other
            for word in sorted(own, key=lambda w: (frequency[w], w))[:BLOCKING_WORDS]
            for other in blocks.get(word, [])
            if order[other] < order[record["id"]] and not by_id[other]["duplicate_of"]
            and negations[other] == negations[record["id"]]
        }

        best, best_score = None, 0.0

        for other in sorted(candidates, key=order.get):
            other_words = word_sets[other]
            score = len(own & other_words) / len(own | other_words)

            if score > best_score:
                best, best_score = other, score

        if best and best_score >= NEAR_DUPLICATE:
            record["duplicate_of"] = best
            record["duplicate_score"] = round(best_score, 3)
            near += 1

    return exact, near


# ============================================================
# Entry
# ============================================================

def find_inputs(paths):
    files = []
    skipped = []

    for path in paths:
        path = Path(path)
        candidates = sorted(path.rglob("*")) if path.is_dir() else [path]

        for file in candidates:
            if not file.is_file() or file.name.startswith("~$"):
                continue

            suffix = file.suffix.lower()

            if suffix in WORKBOOK_SUFFIXES | CSV_SUFFIXES:
                files.append(file)
            elif suffix == ".xls":
                skipped.append({"file": str(file), "skipped": "old .xls format: save it as .xlsx"})

    return files, skipped


def main(argv=None):

    parser = argparse.ArgumentParser(description="Reference test case reader")
    parser.add_argument("inputs", nargs="*", type=Path, default=[DEFAULT_INPUT])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--mapping", type=Path)
    args = parser.parse_args(argv)

    mapping = json.loads(args.mapping.read_text(encoding="utf-8")) if args.mapping else {}
    files, reports = find_inputs(args.inputs)
    root = args.inputs[0] if args.inputs[0].is_dir() else args.inputs[0].parent

    print("Reference test case reader")
    print("=" * 40)

    if not files:
        print(f"ERROR: no .xlsx / .xlsm / .csv files in {', '.join(map(str, args.inputs))}")
        raise SystemExit(1)

    records = []

    for file in files:
        try:
            file_records, file_reports = read_file(file, root, mapping)
        except Exception as error:   # one unreadable file must not stop the rest
            reports.append({"file": str(file), "skipped": f"unreadable: {error}"})
            print(f"  SKIPPED {file.name}: {error}")
            continue

        records.extend(file_records)
        reports.extend(file_reports)

        for report in file_reports:
            if "skipped" in report:
                print(f"  {file.name} [{report['sheet']}]: skipped - {report['skipped']}")
            else:
                print(
                    f"  {file.name} [{report['sheet']}]: {report['tests']} tests, "
                    f"{report['steps']} steps (header row {report['header_row']})"
                )

    exact, near = mark_duplicates(records)
    page_names = reference_pages.add_pages(records)
    main_pages = Counter(r["main_page"] for r in records if not r["duplicate_of"])

    args.out.parent.mkdir(parents=True, exist_ok=True)

    with open(args.out, "w", encoding="utf-8") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")

    summary = {
        "inputs": [str(p) for p in args.inputs],
        "files": len(files),
        "tests": len(records),
        "exact_duplicates": exact,
        "near_duplicates": near,
        "unique": len(records) - exact - near,
        "flags": dict(Counter(f for r in records for f in r["flags"])),
        # Unique tests per main page (None: the steps name no page).
        "main_pages": {str(page): count for page, count in main_pages.most_common()},
        "page_names": page_names,
        "sheets": reports,
    }
    report_file = args.out.with_name("reader_report.json")
    report_file.write_text(json.dumps(summary, indent=4, ensure_ascii=False), encoding="utf-8")

    print(
        f"Tests: {len(records)} ({exact} exact + {near} near duplicates, "
        f"{summary['unique']} unique)"
    )
    print(f"Flags: {summary['flags']}")
    print(f"Main pages: {len(main_pages) - (None in main_pages)} named; "
          f"{main_pages.get(None, 0)} tests without a page; top: "
          + ", ".join(f"{page} {count}" for page, count in main_pages.most_common(8) if page))
    print(f"Output: {args.out}")
    print(f"Report: {report_file}")


if __name__ == "__main__":
    main()
