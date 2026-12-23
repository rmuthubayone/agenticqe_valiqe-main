"""
Every write into a framework's published folder (Apps/<app>) that is not the publish itself, in one place (NEW-283).

A published folder is written by one publish at a time (publish_engine.publish_lock) and whole (safe_files). A tool
that changes a published script later - selfheal's Accept and Undo, the locator editor - is such a writer too: it
takes the same lock (so a build that publishes waits for it, and it waits for the build) and leaves no file cut short.

published_root(path)    the folder whose publish record (publish_engine.MANIFEST) lists the file's folder: the nearest
                        ancestor holding one, or None (a framework VALIQE never published into: nothing to wait for).
run_problems(targets)   ["<file>: why", ...] for the scripts a run of these files and folders will run that are empty or
                        cut short (script_check.run_problem): a file target itself, and in a folder the scripts VALIQE
                        published there. Empty when all are whole; else the run is refused, naming each file.
guarded(paths, change)  change() with the lock of every published folder the paths are in; a script that was whole
                        before and is empty, cut short or no longer parses (the map's "syntax" command, script_check.
                        syntax_problems: a program not found is not a failure) after is put back as it was and the call
                        raises script_check.NotWhole naming the file. Returns change()'s result.
"""

import contextlib
from pathlib import Path

import method_merge
import publish_engine
import script_check
from script_check import NotWhole  # noqa: F401  (a caller catches it from here)


def published_root(path):
    here = Path(path).resolve()
    for folder in [here, *here.parents]:
        if folder.is_dir() and (folder / publish_engine.MANIFEST).is_file():
            return folder
    return None


def _holds_methods(path, root):
    """Whether a file's methods are checked: only a script the publish record LISTS and has a methods' record for. A
    file of a person's own (a helper, a configuration file) in the same folder is theirs: only an empty one is refused."""
    recorded, held = publish_engine.read_manifest(root)
    relative = Path(path).resolve().relative_to(root).as_posix()
    return relative in recorded and bool((held.get(relative) or {}).get("methods"))


def _state(path, root):
    """(text, why not whole) of a file now; text None when it is not there."""
    path = Path(path)
    if not path.is_file():
        return None, None
    text = path.read_bytes().decode("utf-8", errors="replace")
    return text, script_check.run_problem(path, root, _holds_methods(path, root))


def run_problems(targets):
    """["<file>: why", ...] for the scripts a run of these targets (files and folders) will run that are not whole:
    a file target itself, and in a folder the scripts VALIQE published there (its publish record lists them: a file
    of a person's own is theirs). Empty when all are whole - the run goes on; else it is refused naming each file."""

    found = {}
    for target in targets:
        target = Path(target).resolve()
        if target.is_file():
            root = published_root(target)
            found[target] = (root, root is not None and _holds_methods(target, root))   # a person's own: empty check only
        elif target.is_dir():
            root = published_root(target)
            if root is not None:
                recorded, held = publish_engine.read_manifest(root)
                for relative in recorded:
                    path = (root / relative).resolve()
                    if method_merge.spec_for(relative) and (path == target or target in path.parents):
                        found[path] = (root, bool((held.get(relative) or {}).get("methods")))
    out = []
    for path, (root, methods) in sorted(found.items()):
        why = script_check.run_problem(path, root, methods)
        if why:
            out.append(f"{path.relative_to(root).as_posix() if root else path.name}: {why}")
    return out


def guarded(paths, change):
    paths = [Path(p).resolve() for p in paths if p]
    roots = {}
    for path in paths:
        root = published_root(path)
        if root is not None:
            roots[path] = root
    with contextlib.ExitStack() as stack:
        for root in sorted(set(roots.values())):
            stack.enter_context(publish_engine.publish_lock(root))
        def parses(found):
            return script_check.syntax_problems([p for p in found if p.is_file()], [])      # {file: why not}

        before = {p: (p.read_bytes() if p.is_file() else None, _state(p, roots[p])[1]) for p in roots}
        broke_before = parses(roots)
        result = change()
        broke_now = parses(roots)
        broken = []
        for path, root in roots.items():
            data, was = before[path]
            was = was or broke_before.get(path)
            _text, now = _state(path, root)
            now = now or (f"it does not parse: {broke_now[path]}" if path in broke_now else None)
            if now and not was:                        # it was whole, it is not now: back as it was
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    from safe_files import replace_with
                    replace_with(path, lambda tmp, data=data: tmp.write_bytes(data))
                broken.append(f"{path.relative_to(root).as_posix()}: {now}")
        if broken:
            raise NotWhole("a change left a script not whole and was put back: " + "; ".join(broken))
        return result
