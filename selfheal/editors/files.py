"""
Files editor: Accept's change for a framework that writes its selectors
as plain values in files - a locator file's entry (JSON at any depth,
YAML, key = value files) or a string in the code (page.locator("#save"),
PAY = "id=pay" in a Robot variable file). Only that value changes; every
other character of the file stays as it is.

Where the value is written (locate): the record's old selector - or, for
a Playwright .or() chain, its first alternative (selectors.alternatives)
- found by selfheal.locators in the files of config
playwright.accept.files (globs) under the folder the run started in,
skipping playwright.accept.skip. Found exactly once: it can be accepted.
Not found (a locator built in code: getByRole("button", ...), a
template) or found several times (which one is meant is not known): a
suggestion only.

apply() keeps a backup and a log (editors.common), checks the change -
the file is read back and the new value is where the old one was;
playwright.accept.check, when set, is run (e.g. ["npx", "tsc",
"--noEmit"]) - and puts the backup back when that fails.

Usage:
    target = locate(record, config)     # {"file", "line", "column", "kind", "name", "value", "text", "group"} or {"error"}
    change = apply(target, new_value, state_dir, config, root=record["root"])
    common.undo(change["id"], state_dir)
"""

import json
import subprocess
from pathlib import Path

from selfheal import locators
from selfheal.editors import common
from selfheal.locators import encoded, files_under, settings_of  # noqa: F401  (used by other modules)
from selfheal.selectors import alternatives


# ============================================================
# Configuration
# ============================================================

CHECK_TIMEOUT_S = 300
QUOTES = locators.QUOTES


# ============================================================
# Values in files
# ============================================================

def locate(record, config, finder=None):
    """Where the record's selector is written (see the module docstring)."""

    old, root = record.get("old") or "", record.get("root") or "."
    if not old:
        return {"error": "the step's selector is not known"}
    finder = finder or locators.Finder(root, config)
    frame = record.get("frame") or ""
    # A step in a frame: the code may write the frame and the selector apart (frameLocator('#pay').locator('#card')).
    inner = [old[len(frame):]] if frame and old.startswith(frame) else []
    for value in dict.fromkeys([old] + alternatives(old) + inner):
        found = finder.places(value)
        if len(found) == 1:
            return {**found[0], "value": value}
        if len(found) > 1:
            where = ", ".join(f"{Path(place['file']).name}:{place['line']}" for place in found[:5])
            return {"error": f"{value!r} is written {len(found)} times ({where}): which one is meant is not known"}
    return {"error": "the selector is not written as one value in the project's files (built from a template or "
                     "from parts in the code): change it by hand"}


# ============================================================
# Apply
# ============================================================

def quote_of(target):
    """The quote the value is written with ('' for a plain YAML or properties value)."""

    if target["kind"] == "json":
        return '"'
    return target["text"][0] if target["text"][:1] in QUOTES and target["text"][-1:] == target["text"][:1] else ""


def span_of(path, target):
    """(start, end, stale message) of the target's value in the file's text (line ends as written)."""

    with open(path, encoding="utf-8", newline="") as handle:
        before = handle.read()
    stale = f"{Path(path).name} changed since the run: {target['value']!r} is not where it was written"
    if target.get("column") is None:                    # a target of an earlier version: its text, written once
        if before.count(target["text"]) != 1:
            raise ValueError(stale)
        start = before.index(target["text"])
        return start, start + len(target["text"]), stale
    lines = before.split("\n")
    index, column = int(target["line"]) - 1, int(target["column"])
    if index >= len(lines) or lines[index][column:column + len(target["text"])] != target["text"]:
        raise ValueError(stale)
    start = sum(len(l) + 1 for l in lines[:index]) + column
    return start, start + len(target["text"]), stale


def check(path, kind, config, root, expected=None):
    """(ok, output) of the change's check (see the module docstring). expected: (new value, line) to read back."""

    path = Path(path)
    if kind == "json" or path.suffix.lower() == ".json":
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            return False, f"not JSON after the change: {error}"
    read_back = kind in ("json", "yaml", "properties")
    if expected and read_back:
        value, line = expected
        try:
            found = locators.places_in(path, path.read_text(encoding="utf-8"), value, locators.group_keys_of(config))
        except (OSError, UnicodeDecodeError) as error:
            return False, str(error)
        if not any(place["line"] == line for place in found):
            return False, f"the new value is not read back from {path.name}:{line} after the change"
    command = settings_of(config).get("check") or []
    if not command:
        return True, "read back" if read_back else "no check configured (playwright.accept.check)"
    try:
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   cwd=str(root or "."), timeout=CHECK_TIMEOUT_S, shell=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    tail = "\n".join((completed.stdout or completed.stderr or "").strip().splitlines()[-6:])
    return completed.returncode == 0, tail


def apply(target, new_value, state_dir, config=None, root=None, record_id=None):
    """
    Accept: the value changed, a backup kept, the change checked - a check
    that fails puts the backup back. Returns {"id", "ok", "file", "line",
    "diff", "dryrun"}. Raises ValueError.
    """

    from selfheal.editors import locator_store
    path = Path(target["file"])
    start, end, stale = span_of(path, target)
    return locator_store.replace_span(
        path, start, end, encoded(new_value, target["kind"], quote_of(target)), state_dir, None,
        {"record": record_id, "name": target.get("name"), "old": target["value"], "new": new_value},
        lambda: check(path, target["kind"], config, root, (new_value, target["line"])), target["line"],
        expect=target["text"], stale=stale)


def undo(change_id, state_dir):
    return common.undo(change_id, state_dir)
