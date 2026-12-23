"""
Locator store editor: the ONE service that writes a locator's value into a framework's own file (VALIQE's Approve,
Save and Revert and its self-heal during a build are meant to use it, and so does the standalone tool). Where a
framework keeps a locator is data (locator_stores.json, keyed by the framework's name), never a test of the
framework's name here. Standard library only: a Playwright project needs no Robot Framework, the tool needs no VALIQE.

    find(root, resource, name, target, key, page, selector, listed)
                              the place a locator is written: {"kind", "file", "key"}; LocatorNotWritable (the
                              reason in words) when it is not found or not one place
    read(place)               the value the framework runs, as a person writes it
    write(place, value, state_dir=None, around=None)
                              only that value changed, every other character and the line ends as they were

Two ways of saving, one writer:
    automatic    state_dir None: written directly, no backup (a self-heal during a build; Approve, Save, Revert)
    accepted     state_dir given (the self-healing memory folder): the file as it was is kept first, with the log
                 of editors.common, and put back by editors.common.undo(change_id, state_dir) - the same restore
                 the standalone tool's Accept uses
around(path, action): a caller's wrapper of the file change (VALIQE marks a file it published as its own).
"""

import json
import re
from pathlib import Path

from selfheal import locators
from selfheal.config import DEFAULTS
from selfheal.editors import common

STORES_FILE = Path(__file__).with_name("locator_stores.json")
SKIP = DEFAULTS["playwright"]["accept"]["skip"]          # the one list of folders never searched (locators.walk)


class LocatorNotWritable(ValueError):
    """The locator's file could not be found or changed; args[0] is {"locator": why}."""

    def __init__(self, why):
        super().__init__({"locator": why})


def stores(target):
    """The places the framework (target: its name) keeps a locator, in the order they are tried."""
    try:
        found = json.loads(STORES_FILE.read_text(encoding="utf-8")).get(target)
    except (OSError, ValueError, AttributeError):
        return []
    return [one for one in (found if isinstance(found, list) else [found])
            if isinstance(one, dict) and one.get("kind")]


# ============================================================
# Robot's cell text
# ============================================================

LINE_ESCAPES = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def cell(value):
    """One cell of literal text in Robot data: no variable, no comment, no cell split, no line split; empty is
    ${EMPTY}, edge spaces ${SPACE}."""
    value = str(value)
    if value == "":
        return "${EMPTY}"
    core = value.strip(" ")
    lead = len(value) - len(value.lstrip(" "))
    trail = len(value) - lead - len(core)
    core = core.replace("\\", "\\\\")
    core = re.sub(r"([$@&%])\{", r"\\\1{", core)
    core = re.sub("[\n\r\t]", lambda m: LINE_ESCAPES[m.group(0)], core)
    if core.startswith("#"):
        core = "\\" + core
    core = re.sub(r" {2,}", lambda m: " " + "\\ " * (len(m.group(0)) - 1), core)
    return "${SPACE}" * lead + core + "${SPACE}" * trail


def unescape(text):
    """A Robot cell's text: ${EMPTY} / ${SPACE}, and a backslash taking the character after it literally."""
    text = str(text).strip().replace("${EMPTY}", "").replace("${SPACE}", " ")
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m.group(1), m.group(1)), text)


# ============================================================
# Finding
# ============================================================

def _text(path):
    return Path(path).read_bytes().decode("utf-8")


def _variable(text, name):
    return re.search(r"^(\$\{" + re.escape(name) + r"\}(?:[ \t]*=[ \t]*|[ \t]+))([^\r\n]*)", text, re.M)


def _slot(text, key):
    """(start, end, value) of the entry key's "primary" string in a locator file's text, or None."""
    entry = re.search(r'"' + re.escape(key) + r'"\s*:\s*\{', text)
    primary = re.compile(r'"primary"\s*:\s*').search(text, entry.end()) if entry else None
    if primary is None:
        return None
    try:
        value, end = json.JSONDecoder().raw_decode(text, primary.end())
    except ValueError:
        return None
    return (primary.end(), end, value) if isinstance(value, str) else None


def _words(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def find(root, resource, name, target, key, page="", selector="", listed=None):
    """Where the locator called name (a file entry: key, as the framework's publisher names it) on this page is
    written. listed: a dict a caller keeps across many calls so the folder is walked once."""
    listed = {} if listed is None else listed
    why = []
    for store in stores(target):
        if store["kind"] == "variable":
            if Path(resource).is_file() and _variable(_text(resource), name):
                return {"kind": "variable", "file": str(resource), "key": name}
            why.append(f"{name} is not a variable of {Path(resource).name}")
        elif store["kind"] == "file":
            hits = []
            glob = store.get("glob") or "Pages/**/*.locators.json"
            if glob not in listed:
                listed[glob] = list(locators.walk(root, [glob], SKIP, anywhere=True))
            for path in listed[glob]:
                try:
                    slot = _slot(_text(path), key)
                except (OSError, ValueError):
                    continue
                if slot:
                    hits.append((path, slot[2]))
            if len(hits) > 1:
                hits = [h for h in hits if _words(page) and _words(page) in _words(h[0].stem)] or hits
            if len(hits) > 1:
                hits = [h for h in hits if h[1] == selector] or hits
            if len(hits) == 1:
                return {"kind": "file", "file": str(hits[0][0]), "key": key}
            why.append(f"{key} is in {len(hits)} locator files" if hits else f"{key} is in no locator file")
    raise LocatorNotWritable("; ".join(dict.fromkeys(why)) or "the framework does not say where it keeps its locators")


# ============================================================
# Reading and writing
# ============================================================

def _parts(place):
    """(path, text, start, end, was, written-as) for the place's value."""
    path = Path(place["file"])
    try:
        text = _text(path)
    except (OSError, UnicodeDecodeError) as exc:
        raise LocatorNotWritable(f"{path.name} could not be read ({exc})")
    if place["kind"] == "variable":
        found = _variable(text, place["key"])
        if found is not None:
            return path, text, found.start(2), found.end(2), unescape(found.group(2)), cell
    else:
        slot = _slot(text, place["key"])
        if slot is not None:
            return path, text, slot[0], slot[1], slot[2], lambda v: json.dumps(v, ensure_ascii=False)
    raise LocatorNotWritable(f"{place['key']} is no longer in {path.name}")


def read(place):
    """The value the framework runs for the place, as written in the file."""
    return _parts(place)[4]


def replace_span(path, start, end, new_text, state_dir=None, around=None, entry=None, check=None, line=0,
                 expect=None, stale=None, failed=None):
    """
    The ONE write of a framework's file: characters start..end of its text become new_text, every other character
    and the line ends as they were; the file is written whole or not at all (a temporary file, then replaced).
    expect: the text that must be at start..end (else ValueError(stale): the file changed since it was read).
    state_dir None: automatic, no backup. state_dir given: accepted - the file as it was is kept first, with its
    digest and the log (editors.common), a check() -> (ok, output) that fails puts it back, and
    editors.common.undo(id, state_dir) restores it. around(path, action): a caller's wrapper of the change.
    Returns {"was", "id", ...} (accepted: with editors.common.changed's own fields).
    """
    path = Path(path)
    was = {}

    def change(target):
        target = Path(target)
        try:
            text = target.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise LocatorNotWritable(f"{target.name} could not be read ({exc})")
        if end > len(text) or (expect is not None and text[start:end] != expect):
            raise ValueError(stale or f"{target.name} changed while it was being written")
        was["text"] = text[start:end]
        new = text[:start] + new_text + text[end:]
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(new.encode("utf-8"))
        tmp.replace(target)
        return text, new

    def run(target):
        return around(Path(target), lambda: change(target)) if around else change(target)

    try:
        if state_dir is None:
            run(path)
            return {"was": was["text"], "id": None}
        done = common.changed(path, line, run, state_dir, check or (lambda: (True, "written")), entry or {},
                              **({"failed": failed} if failed else {}))
    except OSError as exc:
        raise LocatorNotWritable(f"{path.name} could not be written ({exc})")
    return {**done, "was": was.get("text")}


def write(place, value, state_dir=None, around=None):
    """
    Change only the place's value (the two ways of saving: see the module docstring). Returns {"was", "id"}: the
    value it replaced, and the accepted change's id (None for an automatic one). Whole or not at all.
    """
    path, text, start, end, was, written = _parts(place)
    done = replace_span(path, start, end, written(value), state_dir, around, {"name": place["key"], "old": was,
                        "new": value}, expect=text[start:end])
    return {"was": was, "id": done["id"]}
