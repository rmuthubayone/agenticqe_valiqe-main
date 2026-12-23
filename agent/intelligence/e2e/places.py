"""
Where a person keeps their copy of a project's framework (FEA-15). A scenario names a framework, never a folder, so
one scenario runs for each person against their own copy. The kinds of place are data (e2e/framework_places.json):
a folder on this computer, a shared folder on the server, a network path; a later kind (a git repository, a
pipeline) is a new entry with its own reach, and the scenarios stay as they are.

check(place, path, kind, allowed) says whether the place really holds a framework of that family (its
e2e/framework_maps "detect" signs), and whether it is one of the folders an administrator lets people point to.

Usage:
    places.kinds(); places.check("network", r"\\\\server\\share\\Fw", "robot", allowed=[...])
"""

import json
import os
import re
from pathlib import Path

from e2e import families

FILE = Path(__file__).with_name("framework_places.json")
REACHES = ("folder",)           # the reaches this code can get to


def kinds():
    """{id: {label, help, reach, hint, pattern, pattern_says}} of framework_places.json."""
    content = json.loads(FILE.read_text(encoding="utf-8-sig"))
    return {k: v for k, v in (content.get("kinds") or {}).items() if isinstance(v, dict)}


def listed():
    """The kinds of place as a screen offers them: [{id, label, help, hint}]."""
    return [{"id": k, "label": v.get("label") or k, "help": v.get("help", ""), "hint": v.get("hint", "")}
            for k, v in kinds().items() if v.get("reach") in REACHES]


def _key(path):
    """The real place a path is: links, junctions and .. followed, the case the system gives it (SEC-56)."""
    try:
        real = os.path.realpath(str(path))
    except (OSError, ValueError):
        real = os.path.normpath(str(path))
    return os.path.normcase(real).rstrip("\\/")


def within(path, folder):
    """Whether path is folder or inside it (compared as the system compares names)."""
    path, folder = _key(path), _key(folder)
    return path == folder or path.startswith(folder + os.sep) or path.startswith(folder + "/")


def label(kind):
    try:
        return families.family(kind).get("label") or kind
    except KeyError:
        return kind


def check(place, path, kind, allowed=()):
    """{ok, message, found}: whether `path`, a place of kind `place`, holds a framework of family `kind` and may be
    used (allowed: the folders an administrator lets people point to; empty: any)."""
    spec = kinds().get(place or "")
    if not spec or spec.get("reach") not in REACHES:
        return {"ok": False, "message": "choose where it is: " + ", ".join(k["label"] for k in listed()), "found": None}
    path = str(path or "").strip()
    if not path:
        return {"ok": False, "message": "give the folder that holds your copy of the framework", "found": None}
    if not re.match(r"^([A-Za-z]:[\\/]|[\\/])", path):
        return {"ok": False, "message": f"give the whole path of the folder (for example {spec.get('hint', '')})",
                "found": None}
    if spec.get("pattern") and not re.match(spec["pattern"], path):
        return {"ok": False, "message": spec.get("pattern_says") or f"this is not {spec.get('label', place).lower()}",
                "found": None}
    allowed = [a for a in (allowed or []) if str(a).strip()]
    if allowed and not any(within(path, a) for a in allowed):
        return {"ok": False, "message": "your administrator lets frameworks be kept only in: " + "; ".join(allowed),
                "found": None}
    folder = Path(path)
    if not folder.is_dir():
        return {"ok": False, "message": f"no folder {path} can be reached from the Scenario Builder", "found": None}
    try:
        found = families.detect(folder)
    except families.Unrecognised:
        found = None
    except OSError as exc:
        return {"ok": False, "message": f"{path} could not be read: {exc}", "found": None}
    if found != kind:
        held = f" (it holds a {label(found)} framework)" if found else ""
        return {"ok": False, "message": f"{path} does not hold a {label(kind)} framework{held}", "found": found}
    return {"ok": True, "message": f"{path} holds a {label(kind)} framework", "found": found}
