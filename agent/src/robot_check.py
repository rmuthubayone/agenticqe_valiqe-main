"""
Robot check: a published test and its pages checked for what would stop
them loading - before a browser is opened.

    - a call "Page.Keyword" to a page resource the file imports (directly
      or through another resource) that has no such keyword
    - a variable a page keyword uses that is defined nowhere: not its
      argument, not assigned in it, not in the variable section of the
      file or of a resource it imports, not set by name (Set Global /
      Suite / Test Variable, VAR) in one of them, not built in

Only the files the publisher writes are checked; the framework's own
resources are read for what they define. A test's data comes from its
variable file or the framework's data keywords (dynamic names): a test
case's variables are not checked, its calls are.

Usage:
    python agent\\src\\robot_check.py <test.robot | page.resource> ...
    (exit 1 when a file has an error; each one on its own line)

check_files(paths) -> [errors]; orchestrator.py,
before a run: check_suite(test file) - the test and the published pages
it imports (GENERATED_MARK in them).
"""

import re
import sys
from pathlib import Path

import publish_engine
from robot_merge import BLOCK_SECTIONS, CELL_SPLIT, VARIABLE_USE, bare, blocks, key, sections, variables


BUILT_IN = {key(name) for name in (
    "True", "False", "None", "null", "EMPTY", "SPACE", "CURDIR", "TEMPDIR", "EXECDIR", "OUTPUT_DIR",
    "OUTPUT_FILE", "LOG_FILE", "REPORT_FILE", "DEBUG_FILE", "LOG_LEVEL", "TEST_NAME", "TEST_TAGS",
    "TEST_DOCUMENTATION", "TEST_STATUS", "TEST_MESSAGE", "PREV_TEST_NAME", "PREV_TEST_STATUS",
    "PREV_TEST_MESSAGE", "SUITE_NAME", "SUITE_SOURCE", "SUITE_DOCUMENTATION", "SUITE_METADATA",
    "SUITE_STATUS", "SUITE_MESSAGE", "KEYWORD_STATUS", "KEYWORD_MESSAGE", "OPTIONS", "/", ":", "\\n",
)}
SET_VARIABLE = re.compile(r"^(set (global|suite|test|task|local) variable|var)$", re.IGNORECASE)
GENERATED_MARK = publish_engine.MARKER      # the mark every Robot file the shared publish engine writes carries
RESOURCE = re.compile(r"^Resource\s{2,}(.+?)\s*$", re.IGNORECASE)
VARIABLES = re.compile(r"^Variables\s{2,}(.+?)(?:\s{2,}.*)?$", re.IGNORECASE)


# ============================================================
# Reading
# ============================================================

def cells(line):
    return [cell for cell in CELL_SPLIT.split(line.strip()) if cell]


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None


def imports(path, lines, pattern=RESOURCE):
    """The resource (or variable) files a file imports (its Settings), resolved from its folder."""

    found = []
    for section in sections(lines):
        if section["kind"] == "settings":
            for line in section["body"]:
                match = pattern.match(line.strip())
                if match:
                    target = match.group(1).replace("${CURDIR}", str(Path(path).parent))
                    found.append((Path(path).parent / target).resolve())
    return found


def variable_file(path):
    """
    The variables a variable file defines: a JSON file's top-level keys, a
    Python file's top-level names; None when they cannot be known (a
    get_variables function, a file of another kind).
    """

    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    if path.suffix.lower() == ".json":
        try:
            import json
            data = json.loads(text)
        except ValueError:
            return set()
        return {key(name) for name in data} if isinstance(data, dict) else set()
    if path.suffix.lower() == ".py" and "def get_variables" not in text:
        return {key(re.sub(r"^(LIST|DICT)__", "", name))
                for name in re.findall(r"^([A-Za-z]\w*)\s*=", text, re.MULTILINE)}
    return None


def variable_name(text):
    """The base name of a variable use: '${x}[0]' / '${x.y}' -> key of 'x'; None for ${{ }}, numbers."""

    name = re.split(r"[\[.]", text, maxsplit=1)[0].strip()
    if not name or name.startswith("{") or re.fullmatch(r"-?[\d.]+|0[xob]\w+", name):
        return None
    return key(name.split("=", 1)[0])


def defined_in(lines):
    """The variables a file defines for its importers: its variable section, names set by name in it."""

    found = set()
    for section in sections(lines):
        if section["kind"] == "variables":
            found |= {entry["key"] for entry in variables(section["body"]) if entry["key"]}
        elif section["kind"] in BLOCK_SECTIONS:
            for line in section["body"]:
                row = cells(line)
                for index, cell in enumerate(row[:-1]):
                    if SET_VARIABLE.match(cell):
                        name = variable_name(bare(row[index + 1].lstrip("\\")))
                        if name:
                            found.add(name)
    return found


def keywords_in(lines):
    return {key(name) for section in sections(lines) if section["kind"] == "keywords"
            for name, _ in blocks(section["body"])[1]}


class Scope:
    """A file and every resource it imports: the variables and keywords they define."""

    def __init__(self, path):
        self.files = {}       # path -> lines
        self.missing = []
        self.walk(Path(path).resolve())
        self.variables = set().union(*(defined_in(lines) for lines in self.files.values()))
        # open: a variable file whose names cannot be read - no variable is reported
        self.open = False
        for file, lines in self.files.items():
            for target in imports(file, lines, VARIABLES):
                names = variable_file(target)
                if names is None:
                    self.open = True
                else:
                    self.variables |= names
        self.pages = {}
        for path, lines in self.files.items():
            self.pages.setdefault(key(path.stem), set()).update(keywords_in(lines))
        # {variable key: {value: [(file, name)]}}: a name two files define
        # with different values has one value for the whole test.
        self.definitions = {}
        for path, lines in self.files.items():
            for section in sections(lines):
                if section["kind"] == "variables":
                    for entry in variables(section["body"]):
                        if entry["key"]:
                            self.definitions.setdefault(entry["key"], {}).setdefault(entry["value"], []).append(
                                (path, bare(entry["name"])))
        self.generated = {path for path, lines in self.files.items()
                          if any(GENERATED_MARK in line for line in lines[:5])}

    def walk(self, path):
        if path in self.files:
            return
        lines = read(path)
        if lines is None:
            self.missing.append(path)
            return
        self.files[path] = lines
        for target in imports(path, lines):
            self.walk(target)


# ============================================================
# Checks
# ============================================================

def local_names(lines):
    """The variables a keyword or test defines itself: its arguments, assignments, loop variables, VAR."""

    found = set()
    for line in lines:
        row = cells(line)
        if not row or row[0].startswith("#"):
            continue
        if row[0].lower() == "[arguments]":
            found |= {variable_name(bare(cell.split("=", 1)[0])) for cell in row[1:]}
            continue
        if row[0].upper() == "FOR":
            for cell in row[1:]:
                if cell.upper().startswith("IN"):
                    break
                found.add(variable_name(bare(cell)))
            continue
        if row[0].upper() == "EXCEPT":
            for index, cell in enumerate(row[:-1]):
                if cell.upper() == "AS":
                    found.add(variable_name(bare(row[index + 1])))
        for cell in row:
            if re.fullmatch(r"[$@&]\{[^}]+\}\s*=?", cell):
                found.add(variable_name(bare(cell.rstrip("= "))))
            else:
                break
        for index, cell in enumerate(row[:-1]):
            if SET_VARIABLE.match(cell):
                found.add(variable_name(bare(row[index + 1].lstrip("\\"))))
    return found - {None}


def calls(lines):
    """[(page, keyword, line)] of "Page.Keyword" cells in keyword-call position."""

    found = []
    for line in lines:
        row = cells(line)
        if not row or row[0].startswith(("#", "[", "...")):
            continue
        while row and re.fullmatch(r"[$@&]\{[^}]+\}\s*=?", row[0]):
            row = row[1:]
        if row and row[0].upper() in ("FOR", "IF", "ELSE IF", "WHILE", "END", "ELSE", "TRY", "EXCEPT",
                                      "FINALLY", "BREAK", "CONTINUE", "RETURN", "VAR"):
            continue
        if row and "." in row[0] and not row[0].startswith(("$", "@", "&")):
            page, _, name = row[0].rpartition(".")
            found.append((page, name, line.strip()))
    return found


def check_file(path):
    """The errors of one published file (strings, "<file>: ...")."""

    path = Path(path).resolve()
    scope = Scope(path)
    lines = scope.files.get(path)
    errors = [f"{path.name}: imports {missing}, which does not exist" for missing in scope.missing]

    if lines is None:
        return errors or [f"{path}: cannot be read"]

    for by_value in scope.definitions.values():
        files = sorted({file for found in by_value.values() for file, _ in found})
        if len(by_value) > 1 and any(file in scope.generated for file in files):
            name = next(name for found in by_value.values() for _, name in found)
            errors.append(f"{path.name}: ${{{name}}} is defined differently in "
                          f"{' and '.join(file.name for file in files)} - Robot keeps one value per name for the "
                          f"whole test, so a keyword of one of them would use the other's")

    for section in sections(lines):
        if section["kind"] not in BLOCK_SECTIONS:
            continue
        for name, block in blocks(section["body"])[1]:
            for page, keyword, line in calls(block):
                defined = scope.pages.get(key(page))
                if defined is not None and key(keyword) not in defined:
                    errors.append(f"{path.name}: '{name}' calls {page}.{keyword}, which {page}.resource "
                                  f"does not define")
            if section["kind"] != "keywords" or scope.open:
                continue
            local = local_names(block) | scope.variables | BUILT_IN
            reported = set()
            for line in block:
                if line.strip().startswith(("#", "[Documentation]", "...")):
                    continue
                for match in VARIABLE_USE.finditer(line):
                    variable = variable_name(match.group(1))
                    if variable and variable not in local and variable not in reported:
                        reported.add(variable)
                        errors.append(f"{path.name}: keyword '{name}' uses ${{{match.group(1)}}}, defined "
                                      f"nowhere it imports")
    return errors


def check_files(paths):
    errors = []
    for path in paths:
        errors += check_file(path)
    return errors


def check_suite(test_file):
    """A published test and the published pages it imports, checked (check_files)."""

    scope = Scope(test_file)
    start = Path(test_file).resolve()
    pages = [path for path, lines in scope.files.items()
             if path != start and any(GENERATED_MARK in line for line in lines[:5])]
    return check_files([start] + pages)


def main(argv=None):
    errors = check_files(argv if argv is not None else sys.argv[1:])
    for error in errors:
        print(f"ERROR: {error}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
