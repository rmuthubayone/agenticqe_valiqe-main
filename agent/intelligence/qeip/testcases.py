"""
Test case editor and upload (4.4.6).

Test cases are saved in the pipeline's format (agent/src/test_case_format.py):
the objective, the steps as plain sentences - each step's action is the
action word it uses - and the expected results. The rules come from that
module, so the editor and the orchestrator always agree.

    get / check / save / create    one test case; saving keeps the previous
                                   file as a version (restore brings it back)
    overview                       the list rows with what each test case needs
                                   (steps without an action, a password in a step)
    copy / rename                  a copy under a new name; a new name for the file or
                                   folder, its versions and test data edits with it
    parse_upload                   CSV / Excel -> test cases to review (the
                                   pipeline's workbook reader, agent/reference/reader)
    template / export              an upload template from an existing test case;
                                   chosen test cases in the same layout
    delete / deleted / restore_deleted
                                   a test case moved to the bin (data/deleted/test_cases)
                                   and back; nothing is erased

Usage:
    tc = TestCases(paths, commands)
    tc.save("change_shipping_country", {"objective": ..., "steps": [...]})
"""

import base64
import io
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

from qeip import schema
from qeip.commands import TEST_NAME, load_pipeline_module
from qeip.name_words import words
from qeip.app_data import cached_summary
from qeip.config import read_json, write_json
from qeip.projects import current

MAX_UPLOAD_BYTES = 3 * 1024 * 1024      # base64 in a JSON body under web.MAX_BODY
UPLOAD_SUFFIXES = {".csv", ".xlsx", ".xlsm"}
KEEP_VERSIONS = 20
TEMPLATE_COLUMNS = ["Test Case Name", "Objective", "Pre-Condition", "Step", "Test Data", "Expected Result"]
TEXT_FIELDS = ("objective", "preconditions")


def field_text(value):
    """A text field as the editor shows it: a list of lines (how a file may hold pre-conditions) one per row."""
    if isinstance(value, list):
        return "\n".join(str(v) for v in value if str(v).strip())
    return value or ""
# The workbook reader's fields a column can be read as (4.4.9 column mapping).
UPLOAD_FIELDS = [
    {"field": "title", "label": "Test Case Name"}, {"field": "id", "label": "Test Case ID"},
    {"field": "description", "label": "Objective"}, {"field": "preconditions", "label": "Pre-Condition"},
    {"field": "step_no", "label": "Step number"}, {"field": "steps", "label": "Step"},
    {"field": "data", "label": "Test Data"}, {"field": "expected", "label": "Expected Result"},
    {"field": "script", "label": "Steps as one text (plain / BDD)"},
]
SECRET_WORDS = schema.SECRET_KEY        # the same rule as masked values (Test data, configs)
# A value written in a step: "quoted" or ||marked||.
STEP_VALUE = re.compile(r"\"[^\"]+\"|“[^”]+”|\|\|.+?\|\|")


class TestCases:
    def __init__(self, paths, commands):
        self.paths = paths
        self.commands = commands
        self.mappings_file = paths.data / "upload_mappings.json"

    @property
    def versions_root(self):
        return self.paths.project_data / "versions" / "test_cases"     # the workspace's own, if it has one

    # ---------------- pipeline modules ----------------

    def fmt(self):
        return load_pipeline_module(self.paths.src / "test_case_format.py")

    def reader(self):
        return load_pipeline_module(self.paths.agent / "reference" / "reader" / "reference_reader.py")

    # ---------------- one test case ----------------

    def _entry(self, name):
        for t in self.commands.test_cases():
            if t["name"] == name:
                return t
        raise KeyError(name)

    def get(self, name):
        entry = self._entry(name)
        path = Path(entry["file"])
        case = read_json(path, {}) or {}
        fmt = self.fmt()
        older = any(isinstance(s, dict) for s in case.get("steps") or [])
        return {"name": name, "file": self.paths.rel(path), "modified": path.stat().st_mtime,
                "format": "older" if older else "sentences",
                "objective": field_text(case.get("objective")), "preconditions": field_text(case.get("preconditions")),
                "steps": fmt.describe_steps(case), "expected_results": case.get("expected_results") or [],
                "other_fields": sorted(k for k in case if k not in fmt.FIELD_ORDER),
                "problems": fmt.problems(case), "warnings": secret_warnings(s["text"] for s in fmt.describe_steps(case)),
                "versions": self.versions(name)}

    def clean(self, body):
        """The test case a request describes, in the sentence format, or ValueError."""
        if not isinstance(body, dict):
            raise ValueError({"body": "a JSON object"})
        errors = {}
        case = {}
        for field in TEXT_FIELDS:
            value = body.get(field, "")
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                value = "\n".join(value)
            if not isinstance(value, str):
                errors[field] = "text"
            elif value.strip():
                lines = [" ".join(line.split()) for line in value.strip().splitlines() if line.strip()]
                # several lines are kept as a list, as a file may hold them (a single line stays text)
                case[field] = lines if field == "preconditions" and len(lines) > 1 else value.strip()
        for field in ("steps", "expected_results"):
            value = body.get(field, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                errors[field] = "a list of sentences"
            else:
                case[field] = [" ".join(v.split()) for v in value if v.strip()]
        if errors:
            raise ValueError(errors)
        case.setdefault("objective", "")
        return self.fmt().simple_test_case(case)

    def check(self, body):
        case = self.clean(body)
        fmt = self.fmt()
        steps = fmt.describe_steps(case)
        return {"steps": steps, "problems": fmt.problems(case), "warnings": secret_warnings(s["text"] for s in steps)}

    def save(self, name, body, base_modified=None):
        """Replace a test case (same file). Returns (before, after) for the audit."""
        entry = self._entry(name)
        path = Path(entry["file"])
        if base_modified is not None and abs(path.stat().st_mtime - float(base_modified)) > 0.001:
            raise FileExistsError("the test case changed since it was opened: reload it")
        case = self.clean(body)
        self._refuse_problems(case)
        before = read_json(path, {})
        # Fields the editor does not show (a session, data kinds ...) are kept.
        for field, value in (before or {}).items():
            if field not in case and field not in self.fmt().FIELD_ORDER:
                case[field] = value
        self._keep_version(name, path)
        write_json(path, case)
        return before, case

    def _new_name(self, name, renaming=None):
        """ValueError unless name can name a new test case (renaming: the test it replaces)."""
        if not isinstance(name, str) or not TEST_NAME.fullmatch(name) or name != name.strip():
            raise ValueError({"name": "letters, digits, space, - _ . (up to 128)"})
        known = {t["name"].lower() for t in self.commands.test_cases()} - {(renaming or "").lower()}
        if name.lower() in known:
            raise ValueError({"name": f"a test named {name} exists"})

    def create(self, name, body):
        self._new_name(name)
        folder = self.commands.tests_dir() / name
        if folder.exists():
            raise ValueError({"name": f"a test named {name} exists"})
        case = self.clean(body)
        self._refuse_problems(case)
        write_json(folder / "test_case.json", case)
        return case

    def _refuse_problems(self, case):
        found = self.fmt().problems(case)
        if found:
            raise ValueError({"problems": found})

    # ---------------- list ----------------

    def overview(self, rows):
        """
        The list rows (PipelineFiles.tests_overview) with what each test case needs:
        "problems" (steps a build cannot take: no action word) and "warnings" (a
        password written in a step).
        """
        fmt = self.fmt()
        files = {t["name"]: t["file"] for t in self.commands.test_cases()}

        def needs(path):
            try:
                case = read_json(path, {})
            except ValueError:
                case = {}
            if not case or not isinstance(case, dict):
                return {"problems": [], "warnings": []}
            return {"problems": fmt.problems(case),
                    "warnings": secret_warnings(s["text"] for s in fmt.describe_steps(case))}

        for row in rows:
            # described again only when the file or the format module changed (BUG-49: not every test on
            # every request)
            found = cached_summary(files[row["name"]], "test_needs", needs, version=id(fmt)) \
                if row["name"] in files else None
            row["problems"] = list((found or {}).get("problems") or [])
            row["warnings"] = list((found or {}).get("warnings") or [])
        return rows

    # ---------------- copy and rename ----------------

    def copy(self, name, new_name):
        """A copy of a test case's file as <tests>/<new_name>/test_case.json. Returns the copy."""
        entry = self._entry(name)
        self._new_name(new_name)
        folder = self.commands.tests_dir() / new_name
        if folder.exists():
            raise ValueError({"name": f"{folder.name} exists in the tests folder"})
        case = read_json(entry["file"], {}) or {}
        write_json(folder / "test_case.json", case)
        return case

    def rename(self, name, new_name):
        """
        A new name for a test case: its folder when the test is a test_case.json (the folder
        names it), else its file; its versions and test data edits (data/test_data) follow.
        Built files (generated, published, run reports) keep the old name until the next build.
        Returns {"from", "to", "file"}.
        """
        entry = self._entry(name)
        if new_name == name:
            raise ValueError({"name": "the same name"})
        self._new_name(new_name, renaming=name)
        path = Path(entry["file"])
        root = self.commands.tests_dir().resolve()
        if path.name == "test_case.json" and path.parent.resolve() != root:
            source = path.parent
            target = source.with_name(new_name)
            new_file = target / path.name
        else:
            source = path
            target = path.with_name(f"{new_name}{path.suffix}")
            new_file = target
        # A change of case only is the same file on Windows: renamed in place.
        if target.exists() and target.resolve() != source.resolve():
            raise ValueError({"name": f"{target.name} exists in the tests folder"})
        source.rename(target)
        old_versions, new_versions = self._versions_dir(name), self._versions_dir(new_name)
        if old_versions.is_dir():
            if not new_versions.exists() or new_versions.resolve() == old_versions.resolve():
                old_versions.rename(new_versions)
            else:                                     # versions left by a deleted test of this name
                for f in old_versions.glob("*.json"):
                    shutil.move(str(f), str(new_versions / f.name))
                old_versions.rmdir()
        edits = self.paths.project_data / "test_data"
        if (edits / f"{name}.json").is_file() and not (edits / f"{new_name}.json").exists():
            (edits / f"{name}.json").rename(edits / f"{new_name}.json")
        return {"from": name, "to": new_name, "file": self.paths.rel(new_file)}

    # ---------------- versions ----------------

    def _versions_dir(self, name):
        return self.versions_root / re.sub(r"[^\w.\- ]", "_", name)

    def _keep_version(self, name, path):
        folder = self._versions_dir(name)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        shutil.copy2(path, folder / f"{stamp}.json")
        for old in sorted(folder.glob("*.json"))[:-KEEP_VERSIONS]:
            old.unlink(missing_ok=True)

    def versions(self, name):
        folder = self._versions_dir(name)
        out = []
        for f in sorted(folder.glob("*.json"), reverse=True) if folder.is_dir() else []:
            case = read_json(f, {}) or {}
            out.append({"id": f.stem, "at": f.stat().st_mtime, "steps": len(case.get("steps") or [])})
        return out

    def version(self, name, version_id):
        if not re.fullmatch(r"\d{8}-\d{6}-\d{3}", str(version_id)):
            raise KeyError(version_id)
        f = self._versions_dir(name) / f"{version_id}.json"
        if not f.is_file():
            raise KeyError(version_id)
        case = read_json(f, {}) or {}
        fmt = self.fmt()
        normalized = fmt.simple_test_case(fmt.normalize_test_case(case))
        return {"id": version_id, "objective": field_text(case.get("objective")),
                "preconditions": field_text(case.get("preconditions")),
                "steps": fmt.describe_steps(normalized), "expected_results": case.get("expected_results") or []}

    def restore(self, name, version_id):
        v = self.version(name, version_id)
        body = {"objective": v["objective"], "preconditions": v["preconditions"],
                "steps": [s["text"] for s in v["steps"]], "expected_results": v["expected_results"]}
        return self.save(name, body)

    # ---------------- delete (to the bin) and restore ----------------

    def _bin(self):
        return self.paths.project_data / "deleted" / "test_cases"

    def delete(self, name, app=None):
        """
        Moves a test case out of the tests folder into data/deleted/test_cases/<time>-<name>/
        (restore_deleted brings it back; nothing is erased). A folder holding only this test case
        moves whole, with the files kept beside it; a file in a folder of several tests moves alone.
        Its versions, generated and published files stay where they are. Returns the bin entry.
        """
        entry = self._entry(name)
        path = Path(entry["file"]).resolve()
        root = self.commands.tests_dir().resolve()
        others = [t for t in self.commands.test_cases()
                  if t["name"] != name and Path(t["file"]).resolve().parent == path.parent]
        whole = path.parent != root and not others
        moved = path.parent if whole else path
        case = read_json(path, {}) or {}
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        target = self._bin() / f"{stamp}-{re.sub(r'[^\w.\- ]', '_', name)}"
        target.mkdir(parents=True)
        info = {"name": name, "app": app, "original": moved.relative_to(root).as_posix(), "kind": "folder" if whole else "file",
                "at": time.time(), "objective": case.get("objective") or "", "steps": len(case.get("steps") or []),
                "project": current()}        # the bin of the shared folders holds several projects' (SEC-44)
        shutil.move(str(moved), str(target / moved.name))
        write_json(target / "deleted.json", info)
        return dict(info, id=target.name)

    def deleted(self, app=None, owners=None, visible=None):
        """The bin, newest first: [{id, name, app, original, kind, at, objective, steps}]. app: that
        application's only - the app recorded at delete, else owners ({test: app}) for older entries.
        visible(entry): whether the request's project may see it (the caller's rule, SEC-44); None: every one."""
        root = self._bin()
        out = []
        for folder in sorted(root.iterdir(), reverse=True) if root.is_dir() else []:
            info = read_json(folder / "deleted.json", None)
            if not isinstance(info, dict):
                continue
            owner = info.get("app") or (owners or {}).get(info.get("name"))
            entry = dict(info, id=folder.name, app=owner)
            if (app is None or owner == app) and (visible is None or visible(entry)):
                out.append(entry)
        return out

    def restore_deleted(self, deleted_id, owners=None, visible=None):
        """Moves a deleted test case back where it was. KeyError: no such entry (or, visible given, one the
        request's project may not see: SEC-44); ValueError: its place or name is taken."""
        if not re.fullmatch(r"\d{8}-\d{6}-\d{3}-[\w.\- ]+", str(deleted_id)):
            raise KeyError(deleted_id)
        folder = self._bin() / deleted_id
        info = read_json(folder / "deleted.json", None)
        if not isinstance(info, dict):
            raise KeyError(deleted_id)
        if visible is not None and not visible(dict(info, app=info.get("app") or (owners or {}).get(info.get("name")))):
            raise KeyError(deleted_id)
        root = self.commands.tests_dir().resolve()
        dest = (root / info["original"]).resolve()
        if root not in dest.parents:
            raise ValueError({"restore": "the test case's place is outside the tests folder"})
        if dest.exists():
            raise ValueError({"restore": f"{info['original']} exists again: rename or move it first"})
        if info["name"].lower() in {t["name"].lower() for t in self.commands.test_cases()}:
            raise ValueError({"restore": f"a test named {info['name']} exists again"})
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder / dest.name), str(dest))
        (folder / "deleted.json").unlink(missing_ok=True)
        folder.rmdir()
        return info

    # ---------------- upload ----------------

    def parse_upload(self, filename, content_b64, mapping=None, remember=False):
        """
        CSV / Excel file -> {"sheets", "tests"}: test cases to review, nothing saved.

        mapping (4.4.9): {sheet: {their column header: our field, or null to ignore it}}.
        A sheet without one uses the mapping remembered for its column layout, if any;
        remember=True keeps the given mappings for files with the same columns.
        """
        suffix = Path(str(filename or "")).suffix.lower()
        if suffix not in UPLOAD_SUFFIXES:
            raise ValueError({"file": "a .csv, .xlsx or .xlsm file"})
        try:
            data = base64.b64decode(content_b64 or "", validate=True)
        except (ValueError, TypeError):
            raise ValueError({"file": "the file content is not base64"})
        if not data:
            raise ValueError({"file": "the file is empty"})
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError({"file": f"larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB"})
        mapping = self._clean_mapping(mapping)
        reader = self.reader()
        saved = self._saved_mappings()
        with tempfile.TemporaryDirectory(prefix="qeip-upload-") as folder:
            # A CSV's sheet is named after its file: keep the uploaded name (made safe).
            stem = re.sub(r"[^\w\- ]+", "_", Path(str(filename)).stem).strip() or "upload"
            path = Path(folder) / f"{stem[:80]}{suffix}"
            path.write_bytes(data)
            try:
                sheets = reader.read_rows(path)
                headers = {sheet: header_row(reader, rows) for sheet, rows in sheets}
                used, applied = {}, {}
                for sheet, cells in headers.items():
                    if sheet in mapping:
                        used[sheet] = mapping[sheet]
                    elif layout_key(cells) in saved:
                        used[sheet] = applied[sheet] = saved[layout_key(cells)]
                records, reports = reader.read_file(path, Path(folder), used)
            except Exception as exc:    # a damaged workbook: say so, do not fail the server
                raise ValueError({"file": f"cannot read the file: {exc}"})
        if remember and mapping:
            for sheet, m in mapping.items():
                if headers.get(sheet):
                    saved[layout_key(headers[sheet])] = m
            write_json(self.mappings_file, saved)
        for report in reports:
            report["file"] = filename
            sheet = report["sheet"]
            # Every column of the header row, with the field it is read as (null: not read).
            columns = report.get("columns") or {}
            report["headers"] = [{"header": h, "field": columns.get(h, (used.get(sheet) or {}).get(h))}
                                 for h in headers.get(sheet) or []]
            report["mapping_used"] = "given" if sheet in mapping else ("remembered" if sheet in applied else None)
        fields = UPLOAD_FIELDS
        known = {t["name"].lower() for t in self.commands.test_cases()}
        fmt = self.fmt()
        tests, used = [], set()
        for index, record in enumerate(records):
            case, notes = upload_test_case(record)
            name = unique_name(test_name_for(record, index), used)
            tests.append({"key": index, "name": name, "exists": name.lower() in known,
                          "source": {"sheet": record["source"]["sheet"], "rows": record["source"]["rows"],
                                     "id": record.get("source_id") or ""},
                          "test_case": case, "steps": fmt.describe_steps(case),
                          "problems": fmt.problems(case), "notes": notes})
        return {"file": filename, "sheets": reports, "tests": tests, "fields": fields}

    # ---------------- column mappings (4.4.9) ----------------

    def _saved_mappings(self):
        raw = read_json(self.mappings_file, {}) or {}
        return raw if isinstance(raw, dict) else {}

    def _clean_mapping(self, mapping):
        if mapping in (None, ""):
            return {}
        known = {f["field"] for f in UPLOAD_FIELDS}
        if not isinstance(mapping, dict):
            raise ValueError({"mapping": "{sheet: {column header: field}}"})
        clean = {}
        for sheet, columns in mapping.items():
            if not isinstance(columns, dict):
                raise ValueError({"mapping": f"sheet {sheet}: {{column header: field}}"})
            for header, field in columns.items():
                if field is not None and field not in known:
                    raise ValueError({"mapping": f"{header}: unknown field {field!r}"})
            if not any(f in ("steps", "script") for f in columns.values()):
                raise ValueError({"mapping": f"sheet {sheet}: map one column to Step"})
            clean[str(sheet)] = {str(h): f for h, f in columns.items()}
        return clean

    # ---------------- template ----------------

    def template_rows(self):
        """Template rows: the first existing test case, else a short example."""
        fmt = self.fmt()
        name, case = None, None
        for t in self.commands.test_cases():
            found = read_json(t["file"], {})
            if isinstance(found, dict) and found.get("steps"):
                name, case = t["name"], fmt.simple_test_case(fmt.normalize_test_case(found))
                break
        if case is None:
            name = "example_test"
            case = {"objective": "Verify that a user can open the application and sign in.",
                    "steps": ["Open the application.", "Click on Sign In.", "Enter ||jane@example.com|| in the Email field.",
                              "Verify that the profile page is shown."],
                    "expected_results": ["Application is opened.", "Profile page is shown."]}
        return [list(TEMPLATE_COLUMNS)] + case_rows(name, case)

    def template(self, kind):
        return workbook(kind, self.template_rows())

    def export(self, kind, names=None):
        """The test cases named (None: every one) in the upload layout, one after another: (bytes, content type)."""
        fmt = self.fmt()
        rows = [list(TEMPLATE_COLUMNS)]
        for t in self.commands.test_cases():
            if names is not None and t["name"] not in names:
                continue
            found = read_json(t["file"], {})
            if isinstance(found, dict) and found.get("steps"):
                rows += case_rows(t["name"], fmt.simple_test_case(fmt.normalize_test_case(found)))
        if len(rows) == 1:
            raise ValueError({"tests": "no test case to export"})
        return workbook(kind, rows)


# ============================================================
# Spreadsheet rows
# ============================================================

def case_rows(name, case):
    """One test case as upload rows: a row a step; its name, objective and pre-conditions on the first."""
    rows = []
    expected = list(case.get("expected_results") or [])
    for i, step in enumerate(case["steps"]):
        first = i == 0
        rows.append([name if first else "", case.get("objective", "") if first else "",
                     case.get("preconditions", "") if first else "", step, "", ""])
    # The expected results on the last step rows, in their order (rows of
    # their own when there are more results than steps).
    while len(rows) < len(expected):
        rows.append(["", "", "", "", "", ""])
    for offset, text in enumerate(expected):
        rows[len(rows) - len(expected) + offset][5] = text
    return rows


def workbook(kind, rows):
    """(bytes, content type) of rows: CSV (kind "csv") or an Excel workbook."""
    if kind == "csv":
        from qeip import csv_out              # the platform's one CSV writer (formula-safe cells)
        return csv_out.csv_bytes(rows), "text/csv; charset=utf-8"
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Test cases"
    for row in rows:
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for column, width in zip("ABCDEF", (28, 50, 30, 60, 24, 40)):
        ws.column_dimensions[column].width = width
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def mask_step(text):
    """A step with the values a secret word names masked: "Type ||7219|| in PIN" -> "Type ||••••|| in PIN".
    A quoted value that holds the secret word itself is the field's name ("Password"), not masked."""
    text = str(text or "")
    if not SECRET_WORDS.search(text):
        return text

    def hide(match):
        value = match.group(0)
        if SECRET_WORDS.search(value):
            return value
        return value[:2] + "••••" + value[-2:] if value.startswith("||") else value[0] + "••••" + value[-1]
    return STEP_VALUE.sub(hide, text)


def secret_warnings(texts):
    """Steps that look like they hold a secret: a secret word and a value ("..." or ||...||) in one step."""
    return [f"step {i}: looks like a password or other secret written in the step - it is saved in plain text in the test case file"
            for i, text in enumerate(texts, 1) if SECRET_WORDS.search(text) and STEP_VALUE.search(text)]


# ============================================================
# Upload records -> test cases
# ============================================================

def upload_test_case(record):
    """(test case in the sentence format, notes) of a reference-reader record."""
    notes = []
    steps, expected = [], []
    for step in record.get("steps") or []:
        text = " ".join(str(step.get("text") or "").split())
        data = " ".join(str(step.get("data") or "").split())
        if data and data not in text:
            # A Test Data column value: marked as data in the step itself.
            text = f"{text} ||{data}||"
            if SECRET_WORDS.search(text):
                notes.append(f"step {len(steps) + 1}: looks like a password - its value is now in the "
                             f"test case file; replace it with a secret reference")
            else:
                notes.append(f"step {len(steps) + 1}: test data {data!r} added to the step as ||{data}||")
        if text:
            steps.append(text)
        if step.get("expected"):
            expected.append(" ".join(str(step["expected"]).split()))
    expected.extend(" ".join(str(e).split()) for e in record.get("expected") or [] if str(e).strip())
    objective = (record.get("description") or record.get("title") or "").strip()
    case = {"objective": " ".join(objective.split())}
    if (record.get("preconditions") or "").strip():
        case["preconditions"] = " ".join(record["preconditions"].split())
    case["steps"] = steps
    case["expected_results"] = expected
    if record.get("source_id"):
        case["source_id"] = record["source_id"]
    return case, notes


def header_row(reader, rows):
    """The column headers of a sheet: the reader's header row, else the first rows' fullest row."""
    found = reader.find_header(rows, {})
    if found is not None:
        index = found[0]
    else:
        candidates = rows[:reader.HEADER_SEARCH_ROWS]
        if not candidates:
            return []
        index = max(range(len(candidates)),
                    key=lambda i: (sum(1 for c in candidates[i] if reader.cell_text(c)), -i))
    return [reader.cell_text(c) for c in rows[index] if reader.cell_text(c)]


def layout_key(headers):
    """Files with the same column headers (any order, case and spacing ignored) share a mapping."""
    return "|".join(sorted({" ".join(str(h).lower().split()) for h in headers if str(h).strip()}))


def test_name_for(record, index):
    base = record.get("title") or record.get("source_id") or f"uploaded_test_{index + 1}"
    name = re.sub(r"[^A-Za-z0-9_\-. ]+", " ", str(base)).strip()
    name = re.sub(r"\s+", "_", name).lower()[:60].strip("._-")
    return name or f"uploaded_test_{index + 1}"


def unique_name(name, used):
    candidate = words().with_word(name, lambda c: c.lower() in used, sep="_")
    used.add(candidate.lower())
    return candidate
