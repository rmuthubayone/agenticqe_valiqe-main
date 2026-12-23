"""
Robot editor: Accept's change in a Robot Framework file - the locator's
value only, through Robot's own parser (robot.api), so every other
character of the file stays as it is.

Where the value is written (locate):
    a variable (${CHECKOUT_BUTTON})   its definition in a *** Variables ***
                                      section: the call's own file first,
                                      then the files it imports (Resource,
                                      to any depth), then every .robot /
                                      .resource file under the run's folder;
                                      found once - else no Accept (two
                                      definitions: which one is meant is
                                      not known)
    a value in the call itself        that argument of the call, at the
                                      call's file and line
    anything else (a value built from variables, a variable file, the
    command line)                     no Accept: a suggestion only

A flow change a person answered (flows.py) is written at the failing
call's file and line - where its selector is written:

    steps        a new keyword with the steps (flows.keyword_text), at the
                 end of that file, and a call of it inserted before the
                 failing call (insert_steps)
    steps that are the test's own next calls (the answer's "reorder",
    SH-19)       the failing call moved after them (move_call)
    not_needed   the failing call removed (remove_call)

apply() and apply_flow() keep a backup and a log (<state_dir>/accepted.json),
check the suite with `robot --dryrun`, and undo() puts the backup back.

Usage:
    target = locate(record)          # {"file", "line", "kind", "name", "value"} or {"error"}
    change = apply(target, new_value, state_dir, suite=record["suite_source"])
    undo(change["id"], state_dir)
"""

import re
import subprocess
import sys
from pathlib import Path

from robot.api import get_model, get_resource_model
from robot.api.parsing import ModelVisitor, Token

from selfheal.config import keyword_key
from selfheal.editors import common, locator_store
from selfheal.editors.common import ACCEPTED_FILE, BACKUPS, digest, log_of, save_log  # noqa: F401


# ============================================================
# Configuration
# ============================================================

ROBOT_FILES = ("*.robot", "*.resource")
SKIPPED_FOLDERS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".selfheal"}
NAMED_SELECTOR = re.compile(r"^selector=", re.I)
DRYRUN_TIMEOUT_S = 300


# ============================================================
# Values in Robot data
# ============================================================

def escape(value, in_call=False):
    """
    A value as written in Robot data: the ONE Robot cell form (locator_store.cell: \\ and ${ (and @{ &{ %{) escaped,
    a leading # and runs of spaces kept, ${SPACE} at the edges, ${EMPTY} for nothing). in_call: an argument of a
    keyword call, where "name=..." could be read as a named argument - its = escaped.
    """

    text = locator_store.cell(str(value))
    return text.replace("=", "\\=") if in_call else text


def model_of(path):
    path = Path(path)
    return get_resource_model(str(path)) if path.suffix.lower() == ".resource" else get_model(str(path))


def variable_key(name):
    return keyword_key(re.sub(r"^[$@&%]\{(.*)\}$", r"\1", str(name or "")))


class Definitions(ModelVisitor):
    """A file's variable definitions, its Resource imports, its keyword calls by line and its keywords."""

    def __init__(self):
        self.variables = []     # (node, its tokens)
        self.resources = []
        self.calls = {}         # line -> node
        self.keywords = []      # names
        self.sections = []      # section types, in order

    def visit_File(self, node):
        self.sections = [type(section).__name__ for section in node.sections]
        self.generic_visit(node)

    def visit_Keyword(self, node):
        self.keywords.append(node.name)
        self.generic_visit(node)

    def visit_Variable(self, node):
        self.variables.append(node)

    def visit_ResourceImport(self, node):
        if node.name:
            self.resources.append(node.name)

    def visit_KeywordCall(self, node):
        self.calls[node.lineno] = node


def read(path):
    model = model_of(path)
    found = Definitions()
    found.visit(model)
    return model, found


def files_to_search(sources, root):
    """
    ([files the call sees: its own file, the suite's, and their Resource
    imports at any depth], [every other Robot file under root]).
    """

    order, seen = [], set()

    def add(path):
        path = Path(path).resolve()
        if path in seen or not path.is_file():
            return
        seen.add(path)
        order.append(path)
        try:
            _, found = read(path)
        except Exception:
            return
        for name in found.resources:
            if "${" not in name:
                add(path.parent / name)

    for source in sources:
        if source:
            add(source)
    seen_by_call = list(order)
    others = []
    if root and Path(root).is_dir():
        for pattern in ROBOT_FILES:
            for path in sorted(Path(root).rglob(pattern)):
                path = path.resolve()
                if not SKIPPED_FOLDERS & set(path.parts) and path not in seen:
                    seen.add(path)
                    others.append(path)
    return seen_by_call, others


# ============================================================
# Locate
# ============================================================

def definitions_of(path, wanted):
    """The definitions of the variable (its key) in one file."""

    try:
        _, definitions = read(path)
    except Exception:
        return []
    found = []
    for node in definitions.variables:
        if variable_key(node.name) == wanted:
            values = node.get_tokens(Token.ARGUMENT)
            found.append({"file": str(path), "line": node.lineno, "kind": "variable", "name": node.name,
                          "value": values[0].value if len(values) == 1 else None, "values": len(values)})
    return found


def locate(record):
    """Where the record's locator value is written (see the module docstring)."""

    source, variable, raw = record.get("source"), record.get("variable"), record.get("raw") or ""
    if variable:
        wanted = variable_key(variable)
        found = []
        own = Path(source).resolve() if source else None
        for group in files_to_search([source, record.get("suite_source")], record.get("root")):
            for path in group:
                found += definitions_of(path, wanted)
                if found and path == own:
                    break                       # the call's own file defines it: that one is used
            if found:
                break                           # the files the call sees define it: the others do not count
        if not found:
            return {"error": f"{variable} is not defined in a Robot file (a variable file or the command line?)"}
        if len(found) > 1:
            places = ", ".join(f"{Path(f['file']).name}:{f['line']}" for f in found)
            return {"error": f"{variable} is defined {len(found)} times ({places}): which one is meant is not known"}
        if found[0]["values"] != 1:
            return {"error": f"{variable} has {found[0]['values']} values: not a single locator"}
        return found[0]

    if "${" in raw or "@{" in raw or "&{" in raw:
        return {"error": f"the value is built from variables ({raw}): change it by hand"}
    if not source or not record.get("line"):
        return {"error": "the call's file is not known"}
    try:
        _, definitions = read(source)
    except Exception as error:
        return {"error": f"{source} could not be read: {error}"}
    call = definitions.calls.get(record["line"])
    if call is None:
        return {"error": f"no keyword call at {Path(source).name}:{record['line']}"}
    matching = [t for t in call.get_tokens(Token.ARGUMENT) if t.value in (raw, escape(raw), escape(raw, True))]
    if len(matching) != 1:
        return {"error": f"the value {raw!r} is not one argument of the call at {Path(source).name}:{record['line']}"}
    return {"file": str(Path(source).resolve()), "line": record["line"], "kind": "argument", "name": call.keyword,
            "value": matching[0].value}


# ============================================================
# Apply, undo
# ============================================================

def change_token(path, target, new_value):
    """(start, end, text) in the file: where the target's token is and what replaces it (locator_store.replace_span
    writes it)."""

    model, definitions = read(path)
    if target["kind"] == "variable":
        nodes = [n for n in definitions.variables
                 if n.lineno == target["line"] and variable_key(n.name) == variable_key(target["name"])]
        tokens = nodes[0].get_tokens(Token.ARGUMENT) if nodes else []
    else:
        node = definitions.calls.get(target["line"])
        tokens = [t for t in node.get_tokens(Token.ARGUMENT) if t.value == target["value"]] if node else []
    if len(tokens) != 1 or tokens[0].value != target["value"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    prefix = "selector=" if NAMED_SELECTOR.match(tokens[0].value) else ""
    written = prefix + escape(NAMED_SELECTOR.sub("", new_value), in_call=target["kind"] == "argument")
    with open(path, encoding="utf-8", newline="") as handle:
        lines = handle.read().split("\n")
    start = sum(len(l) + 1 for l in lines[:tokens[0].lineno - 1]) + tokens[0].col_offset
    return start, start + len(tokens[0].value), written


def dryrun(suite):
    """(ok, last lines of the output) of `robot --dryrun` on the suite file."""

    if not suite or not Path(suite).exists():
        return True, "no suite file to check"
    try:
        completed = subprocess.run([sys.executable, "-m", "robot", "--dryrun", "--output", "NONE", "--report", "NONE",
                                    "--log", "NONE", str(suite)], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=DRYRUN_TIMEOUT_S,
                                   cwd=str(Path(suite).parent))
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    tail = "\n".join((completed.stdout or completed.stderr or "").strip().splitlines()[-6:])
    return completed.returncode == 0, tail


def apply(target, new_value, state_dir, suite=None, record_id=None):
    """
    Accept: the value changed, a backup kept; the suite checked with
    --dryrun - a check that fails puts the backup back. Returns
    {"id", "ok", "file", "line", "diff", "dryrun"}. Raises ValueError.
    """

    path = Path(target["file"])
    start, end, written = change_token(path, target, new_value)
    return locator_store.replace_span(
        path, start, end, written, state_dir, None,
        {"record": record_id, "name": target.get("name"), "old": target["value"], "new": new_value},
        lambda: dryrun(suite), target["line"], expect=target["value"],
        stale=f"{path.name}:{target['line']} changed since the run: nothing was changed",
        failed="the suite's dry run failed after the change: it was put back")


def changed(path, line, edit, state_dir, suite, entry):
    """A change made by edit(path) -> (before, after), with apply()'s backup, dry run and log (editors.common)."""

    return common.changed(path, line, edit, state_dir, lambda: dryrun(suite), entry,
                          failed="the suite's dry run failed after the change: it was put back")


# ============================================================
# A flow change
# ============================================================

def flow_target(answer):
    """
    {"file", "line", "call"} of the failing call a flow answer changes,
    or {"error"} (the file changed, or the line is not one call).
    """

    source, line = answer.get("source"), answer.get("line")
    if not source or not line or not Path(source).is_file():
        return {"error": "the failing call's file is not known"}
    try:
        _, definitions = read(source)
    except Exception as error:
        return {"error": f"{source} could not be read: {error}"}
    call = definitions.calls.get(line)
    if call is None:
        return {"error": f"no keyword call at {Path(source).name}:{line} (the file changed since the run?)"}
    return {"file": str(Path(source).resolve()), "line": line, "call": call.keyword}


def free_name(name, sources, root):
    """name, or "name 2", "name 3"... when a keyword the file sees has it already."""

    taken = set()
    for group in files_to_search(sources, root):
        for path in group:
            try:
                taken |= {keyword_key(k) for k in read(path)[1].keywords}
            except Exception:
                pass
    candidate, number = name, 1
    while keyword_key(candidate) in taken:
        number += 1
        candidate = f"{name} {number}"
    return candidate


def insert_steps(path, target, name, keyword):
    """Writes the new keyword at the end of the file and its call before the target call; (before, after)."""

    before = read_exactly(path)
    _, definitions = read(path)
    call = definitions.calls.get(target["line"])
    if call is None or call.keyword != target["call"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    lines = before.splitlines(True)
    first = lines[target["line"] - 1]
    indent = first[: len(first) - len(first.lstrip())] or "    "
    newline = "\r\n" if first.endswith("\r\n") else "\n"
    lines.insert(target["line"] - 1, f"{indent}{name}{newline}")
    text = "".join(lines)
    if not text.endswith(("\n", "\r")):
        text += newline
    in_keywords = definitions.sections and definitions.sections[-1] == "KeywordSection"
    text += newline + ("" if in_keywords else f"*** Keywords ***{newline}") + keyword.replace("\n", newline)
    Path(path).write_text(text, encoding="utf-8", newline="")
    return before, text


def read_exactly(path):
    """The file's text with its own line ends (CRLF kept)."""

    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def remove_call(path, target):
    """Removes the target call (all its lines); (before, after)."""

    before = read_exactly(path)
    _, definitions = read(path)
    call = definitions.calls.get(target["line"])
    if call is None or call.keyword != target["call"]:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    lines = before.splitlines(True)
    end = getattr(call, "end_lineno", None) or target["line"]
    del lines[target["line"] - 1: end]
    text = "".join(lines)
    Path(path).write_text(text, encoding="utf-8", newline="")
    return before, text


def move_call(path, target, after_line):
    """Moves the target call (all its lines) after the call at after_line, in the same block; (before, after)."""

    before = read_exactly(path)
    _, definitions = read(path)
    call, later = definitions.calls.get(target["line"]), definitions.calls.get(after_line)
    if call is None or call.keyword != target["call"] or later is None:
        raise ValueError(f"{Path(path).name}:{target['line']} changed since the run: nothing was changed")
    lines = before.splitlines(True)
    end = getattr(call, "end_lineno", None) or target["line"]
    later_end = getattr(later, "end_lineno", None) or after_line
    if after_line <= end:
        raise ValueError(f"line {after_line} is not after the call at {Path(path).name}:{target['line']}")
    for line in lines[end:later_end]:
        if line.strip() and not line[0].isspace() and not line.lstrip().startswith("#"):
            raise ValueError(f"the calls after {Path(path).name}:{target['line']} are in another test or keyword: "
                             "move it by hand")
    moved = lines[target["line"] - 1:end]
    text = "".join(lines[:target["line"] - 1] + lines[end:later_end] + moved + lines[later_end:])
    Path(path).write_text(text, encoding="utf-8", newline="")
    return before, text


def apply_flow(answer, state_dir, config, suite=None, record_id=None):
    """
    Accept of a flow answer: "steps" writes the new keyword and its call,
    "not_needed" removes the call; apply()'s backup, dry run and log.
    Returns apply()'s result. Raises ValueError.
    """

    from selfheal import flows

    target = flow_target(answer)
    if "error" in target:
        raise ValueError(target["error"])
    path = Path(target["file"])
    if answer.get("answer") == "not_needed":
        return changed(path, target["line"], lambda p: remove_call(p, target), state_dir, suite,
                       {"record": record_id, "name": target["call"], "old": target["call"], "new": None})
    if answer.get("answer") != "steps" or not answer.get("steps"):
        raise ValueError("this answer has nothing to write")
    after = (answer.get("reorder") or {}).get("after")
    if after:
        return changed(path, target["line"], lambda p: move_call(p, target, int(after)), state_dir, suite,
                       {"record": record_id, "name": target["call"], "old": target["call"],
                        "new": f"{target['call']} (moved after line {after})"})
    name = free_name(answer.get("name") or flows.suggested_name(answer["steps"]), [path, suite],
                     answer.get("root"))
    keyword = flows.keyword_text(name, answer["steps"], answer.get("optional"), config,
                                 documentation=flows.documentation_of(answer))
    return changed(path, target["line"], lambda p: insert_steps(p, target, name, keyword), state_dir, suite,
                   {"record": record_id, "name": name, "old": target["call"], "new": name})


def undo(change_id, state_dir):
    """Puts the file of an accepted change back as it was. Raises ValueError."""

    return common.undo(change_id, state_dir)