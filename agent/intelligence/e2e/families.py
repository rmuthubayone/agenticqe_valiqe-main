"""Framework families: what differs between the kinds of framework a scenario step runs (Robot Framework, Playwright...)
is data, one file per family in e2e/framework_maps/<family>.json, as the pipeline keeps its framework differences in
agent/src/framework_maps. The code asks a framework's family; it never names one.

A family file says how a framework folder is known as the family (detect), what its steps may be (steps), where its
data sheets are and in what format (data), the names through which its tests read and write values (keywords) and
its result in words (result); robot.json explains each part. A framework in frameworks.json may give its own
"keywords" and "data": they replace the family's values for that framework.

Each family names one adapter module ("adapter") that does what cannot be data: it reads, plans, runs and lists the
family's tests. An adapter has these functions:
    plan(planner, plan, context)       the step's tests, what they read and write: (its base data row, the columns
                                       of its keyword arguments)
    problem(fw, plan)                  what keeps the planned step from running on this machine, or None
    run_step(runner, plan, step_dir)   runs the step: (produced, its data row after, rc, its result file or None)
    first_failure(result, step_dir)    why the step failed (e2e/failure.py's form), or None
    all_skipped(result, step_dir)      True when the step had tests and every one was skipped (it ran nothing)
    catalog_items(name, fw)            the Library's items of the framework, and messages
    stamp(fw)                          what the Library was read from (it is read again when this changes)
    evidence(fw)                       its tests' calls (setup first) and keywords, for the missed-step checks

Usage:
    families.names(); families.detect(folder); families.family("playwright", overrides); families.adapter(name)
"""
import copy
import fnmatch
import importlib
import json
import os
from functools import lru_cache
from pathlib import Path

MAPS = Path(__file__).resolve().parent / "framework_maps"
OVERRIDABLE = ("keywords", "data")              # what a framework of frameworks.json may give for itself
ADAPTER_FUNCTIONS = ("plan", "problem", "run_step", "first_failure", "all_skipped", "catalog_items", "stamp",
                     "evidence")
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "results", "output"}   # never a test's own files
SEARCH_DEPTH = 6                                # how deep "file_names" are looked for under a framework folder


class Unrecognised(ValueError):
    """A framework folder no family's "detect" claims."""


@lru_cache(maxsize=1)
def _maps():
    found = {}
    for path in sorted(MAPS.glob("*.json")):
        content = json.loads(path.read_text(encoding="utf-8-sig"))
        found[content.get("framework") or path.stem] = content
    return found


def names():
    """The families, by name: the one for a folder not there yet ("when_missing") last."""
    maps = _maps()
    return tuple(sorted(maps, key=lambda n: (bool(maps[n].get("detect", {}).get("when_missing")), n)))


def _holds(root, patterns):
    """Whether a file named like one of patterns is in root or its folders (SEARCH_DEPTH deep, SKIP_DIRS left out)."""
    root = str(root)
    depth0 = root.rstrip(os.sep).count(os.sep)
    for folder, dirs, files in os.walk(root):
        if any(fnmatch.fnmatch(f.lower(), p.lower()) for f in files for p in patterns):
            return True
        if folder.count(os.sep) - depth0 >= SEARCH_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
    return False


def file_patterns(rule):
    """The name patterns of a family's files, from its "detect": the patterns of "file_kinds" ({kind: pattern}),
    else "file_names" (patterns only). One reader for detection and for the family's own catalog."""
    kinds = rule.get("file_kinds") or {}
    return list(kinds.values()) or list(rule.get("file_names") or [])


def describe():
    """How each family knows its folders, in words (for a folder none claims)."""
    parts = []
    for name in names():
        rule = _maps()[name].get("detect") or {}
        signs = list(rule.get("files", [])) + [f"a {p} file" for p in file_patterns(rule)]
        if rule.get("package_needs"):
            signs.append(f"a package.json needing {rule['package_needs']}")
        parts.append(f"{name} ({', '.join(signs) or 'never detected: give its type'})")
    return "; ".join(parts)


def screen_words(keys, kinds=None):
    """What screens say of each family (its map's "screen" values under `keys`, NEW-207: no screen code holds a
    family's wording): [{id, label, <key>: value or ""}] in names() order; kinds: only these families (None: all)."""
    maps = _maps()
    return [{"id": name, "label": maps[name].get("label") or name,
             **{k: (maps[name].get("screen") or {}).get(k) or "" for k in keys}}
            for name in names() if kinds is None or name in kinds]


def family(name, overrides=None):
    """A family's map (a copy), with a framework's own "keywords" / "data" over it. KeyError for an unknown one."""
    content = copy.deepcopy(_maps()[name])
    for key, values in (overrides or {}).items():
        if key in OVERRIDABLE and isinstance(values, dict):
            content.setdefault(key, {}).update(values)
    return content


def detect(root):
    """The family of a framework folder: the first whose "detect" finds one of its "files" there, a file named like
    its "file_names" in it or its folders, or a package.json needing its package. A folder not there yet (nothing to
    detect) is the family marked "when_missing". A folder no family claims raises Unrecognised: it never becomes a
    family by default (a pytest-playwright folder is not a Robot Framework one)."""
    root = Path(root)
    if not root.is_dir():
        return next((n for n in names() if (_maps()[n].get("detect") or {}).get("when_missing")), None)
    for name in names():                        # the signs in the folder itself first, for every family
        rule = _maps()[name].get("detect") or {}
        if any((root / f).is_file() for f in rule.get("files", [])):
            return name
        needs, package = rule.get("package_needs"), root / "package.json"
        try:
            if needs and package.is_file() and needs in package.read_text(encoding="utf-8-sig"):
                return name
        except OSError:
            pass
    for name in names():
        patterns = file_patterns(_maps()[name].get("detect") or {})
        if patterns and _holds(root, patterns):
            return name
    raise Unrecognised(f"no framework family recognises {root}: {describe()}. Give the framework's \"type\" in "
                       f"frameworks.json, or add a family for it (e2e/framework_maps/<family>.json and its adapter)")


def adapter(name):
    """The module that plans, runs and lists the family's tests."""
    return importlib.import_module(_maps()[name]["adapter"])
