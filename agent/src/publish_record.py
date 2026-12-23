"""
Publish record (part of the publish engine, publish_engine.py): what a published folder - an application's
Apps/<app>, an API build's folder - records of its publishes, and the lock every write there takes.

    MANIFEST             .generated.json: {file: its text's digest as the engine last wrote it}, and beside it each
                         script file's methods' record (method_merge.KEY) - read_manifest, write_manifest
    names record         .generated-names.json: the names published (load_names_record, save_names_record)
    publish_lock         one publish at a time into a folder (PUBLISH_LOCK_S)
    record_edit          a tool's edit of one published file, recorded as the engine's own when it was
    edited_methods       "was this file edited by hand", per method (DEC-25)
    held_tests, listed_files, withdrawn_files, adopt_older_manifest: what the record lists

Nothing here writes a script: publish_engine.py re-exports these names (callers and tests use publish_engine.X).
"""

import json
from pathlib import Path

import method_merge
import script_language
from publish_data import digest
from publish_paths import inside
from safe_files import file_lock, write_text
from script_publisher import NAMES_RECORD

MANIFEST = ".generated.json"
# What the older script publisher (framework_publisher.publish_scripts) listed beside MANIFEST: its files are adopted
# when this engine writes them again (adopt_older_manifest), so an existing project's files are written, not left.
OLDER_SCRIPTS_MANIFEST = ".generated-scripts.json"
# How long a publish waits for another publish into the same folder to finish (publish_lock).
PUBLISH_LOCK_S = 600


def read_manifest(root, manifest=MANIFEST):
    """
    The publish's record (MANIFEST): ({file: its text's digest}, {file: its methods' record}). The second is what
    method_merge.record() kept of each script file as it was written - beside the digests, in the same file - and
    is empty for a file written before it existed. A list (an older publisher's) is {file: None}.
    """

    try:
        recorded = json.loads((Path(root) / manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}
    if isinstance(recorded, list):
        return {path: None for path in recorded}, {}
    if not isinstance(recorded, dict):
        return {}, {}
    methods = recorded.pop(method_merge.KEY, None)
    return recorded, methods if isinstance(methods, dict) else {}


def write_manifest(root, files, methods):
    """MANIFEST as read_manifest reads it: the digests, and the methods' record of the files still listed."""

    body = dict(files)
    kept = {r: v for r, v in methods.items() if r in files and v}
    if kept:
        body[method_merge.KEY] = kept
    write_text(Path(root) / MANIFEST, json.dumps(body, indent=2, sort_keys=True) + "\n")


def record_edit(root, path, change):
    """
    Run change() - a tool's edit of one published file (the locator editor's write: selfheal's locator store editor) - and, when the
    file was this engine's own (its text is what MANIFEST recorded), record the new text's digest there, under the
    engine's own lock: a later build still writes the file and updates the page's other entries. A file a person
    edited by hand (its text is not the recorded one), one the engine never wrote and one outside root are changed
    as asked and their record is left as it is. Returns change()'s result.
    """

    root, path = Path(root), Path(path)
    if not inside(root, path):
        return change()
    relative = path.relative_to(root).as_posix()
    with publish_lock(root):
        recorded, methods = read_manifest(root)
        # the engine's own: still as it last wrote it, and holding no person's methods an earlier merge kept
        own = bool(recorded.get(relative)) and same_text(path, recorded[relative]) \
            and not edited_methods(root, relative, recorded, methods, outside=True)
        result = change()
        if own:
            recorded[relative] = digest(path.read_text(encoding="utf-8"))
            methods.pop(relative, None)         # the tool changed the file: the next publish records it afresh
            write_manifest(root, recorded, methods)
    return result


def publish_lock(root):
    """One publish at a time into a published folder (an application's Apps/<app>, an API build's folder): the lock
    of its record (<root>/.generated.json.lock), across threads and processes. Every way a build writes there takes
    it - the UI build (publish), the API build and any caller of write_files (it takes it itself), a tool's edit
    (record_edit) - so two builds that finish at once never write the same files or the record together: the
    second waits (up to PUBLISH_LOCK_S). A thread that holds it already goes on (publish -> write_files)."""

    return file_lock(Path(root) / MANIFEST, timeout=PUBLISH_LOCK_S, reentrant=True)


def text_or_none(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def edited_methods(root, relative, recorded=None, methods=None, outside=False):
    """
    The question every "was this file edited by hand" asks, per method (DEC-25): the names of the methods of a
    published script file that a person changed since the publish wrote it (kept by the next publish), {None} for a
    file whose methods are not known (written before they were recorded, or of a kind not read as methods) that
    differs from its recorded text as a whole, and an empty set for a file that is not edited, missing or never
    written here. outside: lines outside the methods (imports, constructor) a person changed count too ({None}).
    """

    if recorded is None:
        recorded, methods = read_manifest(root)
    path = Path(root) / relative
    if not recorded.get(relative) or not path.exists():
        return set()
    spec = method_merge.spec_for(relative)
    record = (methods or {}).get(relative)
    if spec is None or not record:
        return set() if same_text(path, recorded[relative]) else {None}
    # Per method, also for a file still as last written: an earlier merge may have kept a person's methods in it.
    return edits_in(path.read_text(encoding="utf-8"), spec, record, outside)


def edits_in(text, spec, record, outside=False):
    """The methods of a script's text a person changed against the generation's record (method_merge.record), {None}
    for lines outside the methods when outside; an empty set for a file not read as methods or with no record."""

    if spec is None or not record:
        return set()
    found = method_merge.edited(text, spec, record)
    if not found and outside and method_merge.edited_outside(text, spec, record):
        return {None}
    return found


def held_tests(root):
    """The tests an application holds: each test's data file (Data/<test>.xlsx or .json, written for every test in
    every framework) that an earlier publish listed."""

    listed = listed_files(root) + listed_files(root, OLDER_SCRIPTS_MANIFEST)
    return {relative[len("Data/"):].rsplit(".", 1)[0] for relative in listed
            if relative.startswith("Data/") and relative.count("/") == 1 and relative.endswith((".xlsx", ".json"))}


def listed_files(root, manifest=MANIFEST):
    """The files the last publish listed (MANIFEST)."""

    return list(read_manifest(root, manifest)[0])


def withdrawn_files(root):
    """The files an earlier publish wrote for a framework no longer offered (script_language.withdrawn: its folder is
    its name): left as they are and still listed, never removed - the project's to keep or delete."""

    recorded = read_manifest(root)[0]
    gone = script_language.withdrawn()
    return [relative for relative in recorded if str(relative).split("/")[0] in gone]


def adopt_older_manifest(root, texts):
    """
    The files the older script publisher listed (OLDER_SCRIPTS_MANIFEST) that this publish writes again move to
    MANIFEST with their digests: written as this engine's own (a hand edit still kept), not left as another
    publisher's. The others stay listed there; the older file goes once it lists none.
    """

    older_path = root / OLDER_SCRIPTS_MANIFEST
    try:
        older = json.loads(older_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(older, list):
        older = {path: None for path in older}
    publishing = {path.relative_to(root).as_posix() for path in texts if inside(root, path)}
    adopted = {path: digest_ for path, digest_ in older.items() if path in publishing}
    if not adopted:
        return
    recorded, methods = read_manifest(root)
    recorded.update({path: d for path, d in adopted.items() if path not in recorded})
    write_manifest(root, recorded, methods)
    left = {path: d for path, d in older.items() if path not in adopted}
    if left:
        write_text(older_path, json.dumps(left, indent=2, sort_keys=True) + "\n")
    else:
        older_path.unlink()


def load_names_record(root):
    try:
        record = json.loads((Path(root) / NAMES_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def save_names_record(root, record):
    """The names published, kept beside the manifest; an earlier page no test publishes now keeps its names."""

    merged = {**load_names_record(root), **record}
    Path(root).mkdir(parents=True, exist_ok=True)
    write_text(Path(root) / NAMES_RECORD, json.dumps(merged, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def same_text(path, recorded_digest):
    try:
        return digest(path.read_text(encoding="utf-8")) == recorded_digest
    except (OSError, UnicodeDecodeError):
        return False
