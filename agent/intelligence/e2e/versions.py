"""Versions of a scenario (GAP-27): every save of a scenario is kept, so a person sees what changed between two saves
and puts an earlier one back. Restoring is a save itself: the version before it stays too.

    Scenarios/.versions/<scenario>/<time>.json     {"saved", "by", "note", "content": the scenario as saved}

Usage:
    versions.keep(path, content, note="saved")       # after a save of Scenarios/<name>.json
    versions.listed(name)                            # newest first: [{id, saved, by, note, steps}]
    versions.content(name, version_id)               # a version's scenario
    versions.compare(name, a, b)                     # what changed from a to b ("current": the file as it is)
    versions.moved(old_name, new_name)               # a renamed scenario keeps its versions
    versions.removed(name, bin_folder, stamp)        # a deleted scenario's versions go to the bin with it
    versions.name_problem(name)                      # why a name cannot be a scenario's, or None
"""
import json
import re
from datetime import datetime
from pathlib import Path

from e2e.config import project_folder

FOLDER = ".versions"
KEEP_MAX = 500                  # versions kept per scenario: the oldest go beyond this
VERSION_ID = re.compile(r"^\d{8}-\d{6}-\d{6}$")


class NoVersion(KeyError):
    pass


NAME = re.compile(r'^[^<>:"/\\|?*\x00-\x1f]{1,120}$')


def name_problem(name):
    """Why name cannot name a scenario (its file and its versions folder), or None (BUG-81): "." / ".." would be a
    folder above its own, and Windows drops a trailing dot (two names, one folder)."""
    name = str(name or "")
    if not name.strip():
        return "give the scenario a name"
    if not NAME.match(name):
        return "a scenario name cannot hold < > : \" / \\ | ? * (it is the file name), nor be over 120 characters"
    if name.endswith(".") or name.strip() != name:
        return "a scenario name cannot end with a dot, nor start or end with a space (it is the file name)"
    return None


def folder(name):
    if name_problem(name):              # never a folder outside .versions (BUG-81)
        raise NoVersion(name)
    return project_folder() / "Scenarios" / FOLDER / name


def _by():
    """Who saves: the signed-in person when the platform serves the builder, else nobody named."""
    try:
        from qeip.auth import ACTOR
        return ACTOR.get() or None
    except Exception:                       # noqa: BLE001 - the builder on its own
        return None


def keep(path, content, note="saved"):
    """Keeps content as the newest version of the scenario at path; returns its id."""
    target = folder(Path(path).stem)
    target.mkdir(parents=True, exist_ok=True)
    version_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    record = {"saved": datetime.now().isoformat(timespec="seconds"), "by": _by(), "note": note, "content": content}
    (target / f"{version_id}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n",
                                               encoding="utf-8")
    for old in sorted(target.glob("*.json"))[:-KEEP_MAX]:
        old.unlink(missing_ok=True)
    return version_id


def _read(name, version_id):
    if not VERSION_ID.match(str(version_id or "")):
        raise NoVersion(version_id)
    file = folder(name) / f"{version_id}.json"
    if not file.is_file():
        raise NoVersion(version_id)
    return json.loads(file.read_text(encoding="utf-8"))


def listed(name):
    out = []
    for file in sorted(folder(name).glob("*.json"), reverse=True) if folder(name).is_dir() else []:
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        content = record.get("content") or {}
        out.append({"id": file.stem, "saved": record.get("saved"), "by": record.get("by"), "note": record.get("note"),
                    "steps": len(content.get("steps") or [])})
    return out


def content(name, version_id):
    return _read(name, version_id).get("content") or {}


def _current(name):
    file = project_folder() / "Scenarios" / f"{name}.json"
    if not file.is_file():
        raise NoVersion("current")
    return json.loads(file.read_text(encoding="utf-8-sig"))


def _step_words(step):
    from e2e import step_kinds
    kind = step_kinds.of_entry(step)
    if kind is not None:
        value = step[kind.key]
        what = (value.get("url") or value.get("query") or kind.name
                if isinstance(value, dict) else f"{kind.name} {value:g} s" if isinstance(value, (int, float)) else kind.name)
        return f"{step.get('id')} ({kind.label}: {what})"
    what = step.get("test") or step.get("keyword") or (f"{len(step['keywords'])} keywords" if step.get("keywords") else "")
    return f"{step.get('id')} ({step.get('framework')}: {what})"


def compare(name, a, b="current"):
    """What changed from version a to version b ("current": the scenario as it is now): the steps added, removed,
    moved and changed (by their ids, with the parts that changed), and the scenario's own parts that changed."""
    old = _current(name) if a == "current" else content(name, a)
    new = _current(name) if b == "current" else content(name, b)
    before = {s.get("id"): s for s in old.get("steps") or []}
    after = {s.get("id"): s for s in new.get("steps") or []}
    changes = []
    for step_id, step in after.items():
        if step_id not in before:
            changes.append({"step": step_id, "change": "added", "what": _step_words(step)})
        elif step != before[step_id]:
            parts = sorted(k for k in set(step) | set(before[step_id]) if step.get(k) != before[step_id].get(k))
            changes.append({"step": step_id, "change": "changed", "what": ", ".join(parts)})
    for step_id, step in before.items():
        if step_id not in after:
            changes.append({"step": step_id, "change": "removed", "what": _step_words(step)})
    kept = [i for i in before if i in after]
    if kept != [i for i in after if i in before]:
        changes.append({"step": None, "change": "moved", "what": "the order of the steps"})
    for key in sorted((set(old) | set(new)) - {"steps", "dismissed"}):
        if old.get(key) != new.get(key):
            changes.append({"step": None, "change": "changed", "what": key})
    return {"from": a, "to": b, "changes": changes, "same": not changes}


def removed(name, bin_folder, stamp):
    """A deleted scenario's versions go to bin_folder ("<name>-<stamp>-versions"): a new scenario of its name starts
    with no history (BUG-81). The folder they went to, or None."""
    source = folder(name)
    if not source.is_dir():
        return None
    target = Path(bin_folder) / f"{name}-{stamp}-versions"
    if target.exists():          # two deletes in one second (a replace twice): each history is kept, none overwritten
        from qeip.name_words import words
        free = words().with_word(f"{name}-{stamp}", lambda c: (Path(bin_folder) / f"{c}-versions").exists(), sep="-")
        target = Path(bin_folder) / f"{free}-versions"
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return target


def moved(old_name, new_name):
    source, target = folder(old_name), folder(new_name)
    if source.is_dir() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
