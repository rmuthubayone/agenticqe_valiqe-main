r"""
Learning store: the corrections that held, kept per project, and the most similar of them shown to the local
model as worked examples (agent/LEARNING_DESIGN.md: what is built and what is not). The owner's rule: learn, don't hardcode - a stage that keeps needing the
same correction is given the verified corrections of similar steps, and replay_builds measures whether that helps.

What is kept: one JSON line per change in <project>/learning/fixes.jsonl (the project's workspace, workspace.py;
QE_LEARNING_DIR names another folder). The file is only appended to, behind a lock file, so builds running at the
same time can write (the pipeline's one file lock, safe_files.file_lock); the latest line of a record id wins,
field by field.

    a person's hand edit (record_hand_edits)
                                 a correction by "person" of stage "publish": the generated lines of a step or
                                 method and the lines the person made of them (publish_engine, any framework)
    a correction (record_correction)
                                 what the stage got (its situation: the step, and for an element the candidates
                                 it had), what the stage answered (the local model's or the code's decision), what
                                 the supervisor or a person corrected it to and why - status "provisional"
    its proof (verify, verify_run)
                                 a live run of the test passed the correction's STEP with the correction in place:
                                 status "verified", the proof (build, when, the step and its result) kept - a
                                 correction is tied to the step that passed, not to the whole run
    its undo (reject)            a person undid the correction (supervisor.py --undo): status "rejected", never
                                 shown and never verified again

Nothing is learned from an unverified correction: only "verified" records are ever retrieved. Secret values are
hidden before a line is written (the one rule, secret_values.known_values, and the values the caller names).

Each record keeps the application it was learned in ("app"): the application a build publishes into, its --framework
APP (Apps/<APP>/), which the build gives its stages as QE_LEARNING_APP (build_common.usage_env); a caller outside a
build names it (app=). Beside it each record keeps the project it was learned in ("project"): the portal gives every
job its project (QE_LEARNING_PROJECT); a build started outside the portal has none (""), a scope of its own. Projects
from before workspaces share the agent's folders and so this one store, and one installation-wide "Framework
application" setting can give their builds one application name: the application alone is not one application.
Only the records of the current project's current application are ever retrieved: a record of another application or
project, or one with no application (written before records kept it), is shown to none, and a caller that names no
application gets none. The scope is part of a record's identity (record_id): the same test and fix in two
applications or projects are two records, and a passing run (verify) or an undo (reject) acts only on its own
scope's. A record of an application is never moved: a writer naming another application or project, or none, leaves
it as it is. An owner gives old records their application with --assign-app (and --project); they keep their id.

Retrieval (examples / prompt_block): for one stage and one step, the verified records of that stage whose step is
most like it - the words they share, each weighted by how rare it is among the stage's records - at most
MAX_EXAMPLES of them, together at most MAX_EXAMPLE_CHARS characters, none below MIN_SIMILARITY. With LEARNING
"off" nothing is retrieved: every prompt is exactly what it was without a store. HOLD_OUT_TEST (set by a replay that
measures learning): a test is never shown its own records, so the measure is of what carries to other tests.

Usage:
    python agent\src\learning_store.py                 the store's records, by stage and status
    python agent\src\learning_store.py --app <APP> [--project <id>] --stage locate --step "Click Save in the dialog"
                                                       the examples that step would be shown in that application
    python agent\src\learning_store.py --assign-app <APP> [--project <id>] --tests <test>,<test> | --all
                                                       the records of those tests (--all: every record) that keep no
                                                       application are that project's application's from now on
    (--project: the portal's project id, else QE_LEARNING_PROJECT, else none: a build started outside the portal)
"""

from line_text import norm_line
import argparse
import difflib
import hashlib
import json
import math
import os
import re
import sys
import time
from pathlib import Path

import secret_values
from qe_common import overrides_for
from safe_files import file_lock
from workspace import workspace_dir


# ============================================================
# Configuration
# ============================================================

LEARNING = "on"                # "off": no example is shown (corrections are still recorded and verified)
MAX_EXAMPLES = 3               # examples shown per prompt
MAX_EXAMPLE_CHARS = 1200       # all of one prompt's examples together
MIN_SIMILARITY = 0.25          # share of the step's (weighted) words an example's step must share
MEANING = "on"                 # "off": only the words are compared (no embedding model is asked)
MIN_MEANING = 0.7              # the cosine of the step's and an example's embeddings that counts as the same meaning
MEANING_WEIGHT = 0.5           # the share of an example's score that is its meaning (the rest: its shared words)
HOLD_OUT_TEST = False          # a test is not shown its own records (a replay measuring learning sets it)

_SET = overrides_for("learning_store.py", {"LEARNING": LEARNING, "MAX_EXAMPLES": MAX_EXAMPLES,
    "MAX_EXAMPLE_CHARS": MAX_EXAMPLE_CHARS, "MIN_SIMILARITY": MIN_SIMILARITY, "HOLD_OUT_TEST": HOLD_OUT_TEST,
    "MEANING": MEANING, "MIN_MEANING": MIN_MEANING, "MEANING_WEIGHT": MEANING_WEIGHT})
LEARNING = _SET["LEARNING"]
MAX_EXAMPLES = _SET["MAX_EXAMPLES"]
MAX_EXAMPLE_CHARS = _SET["MAX_EXAMPLE_CHARS"]
MIN_SIMILARITY = _SET["MIN_SIMILARITY"]
HOLD_OUT_TEST = _SET["HOLD_OUT_TEST"]
MEANING = _SET["MEANING"]
MIN_MEANING = _SET["MIN_MEANING"]
MEANING_WEIGHT = _SET["MEANING_WEIGHT"]

DIR_ENV = "QE_LEARNING_DIR"    # the store's folder, instead of <workspace>/learning
SHOWN_LOG_ENV = "QE_LEARNING_SHOWN_LOG"   # the build's log of the examples its stages were shown (shown_summary)
BUILD_ENV = "QE_MODEL_BUILD"      # the build a line belongs to (the same variable model_usage.py uses)
STAGE_ENV = "QE_STAGE"
TEST_ENV = "QE_LEARNING_TEST"  # the test being built (the orchestrator sets it for each stage)
APP_ENV = "QE_LEARNING_APP"    # the application the build is for, its --framework APP (the orchestrator sets it too)
PROJECT_ENV = "QE_LEARNING_PROJECT"   # the project the job is in (the portal sets it for every job: projects.py)
FILE = "fixes.jsonl"
VECTORS_FILE = "vectors.jsonl"    # each text's embedding, computed once (keyed by the hash of the model and the text)
LOCK_SECONDS = 20              # longest wait for the lock (a process that dies lets go of it: the system's lock)
STATUSES = ("provisional", "verified", "rejected")
SHOWN = "verified"
MASK = secret_values.HIDDEN
MAX_FIELD = 300                # characters kept of one text field


def enabled():
    return str(LEARNING).strip().lower() not in ("off", "false", "0", "no")


def current_app(app=None):
    """The application a record is learned in or a prompt is for: app when the caller names it (even ""), else the
    build's (APP_ENV); "" when none is known - nothing is then retrieved, and a record written keeps no application."""

    return str(os.environ.get(APP_ENV, "") if app is None else app).strip()


def current_project(project=None):
    """The project a record is learned in or a prompt is for: project when the caller names it (even ""), else the
    job's (PROJECT_ENV); "" outside the portal - a scope of its own, never every project's."""

    return str(os.environ.get(PROJECT_ENV, "") if project is None else project).strip()


def scope_of(record):
    """(project, application) a record was learned in; ("", "") for one that keeps no application."""

    return str(record.get("project") or "").strip(), str(record.get("app") or "").strip()


def of_scope(record, app=None, project=None):
    """Whether record was learned in exactly the application app of the project project (current_app,
    current_project; ("", "") too): the only records a writer, verify or reject of that scope ever acts on."""

    return scope_of(record) == (current_project(project), current_app(app))


def in_scope(record, app=None, project=None):
    """Whether record was learned in the application app of the project project (current_app, current_project): the
    only records a prompt of theirs is shown. Never true when no application is known."""

    return bool(current_app(app)) and of_scope(record, app, project)


def assignable(record, project=None):
    """Whether a record keeps no application and is not another project's: an owner may give it the application of
    the project project (assign_app); until then it is shown to none (the screen counts it apart)."""

    kept_project, kept_app = scope_of(record)
    return not kept_app and kept_project in ("", current_project(project))


# ============================================================
# Files
# ============================================================

def store_dir(folder=None):
    """The store's folder: folder, else QE_LEARNING_DIR, else the project's workspace's learning/."""

    if folder:
        return Path(folder)
    chosen = os.environ.get(DIR_ENV, "").strip()
    return Path(chosen) if chosen else workspace_dir(__file__) / "learning"


def store_file(folder=None):
    return store_dir(folder) / FILE


def _locked(path):
    """The store file's lock (<path>.lock), builds and the portal appending one at a time: the pipeline's one file
    lock, which a process that dies lets go of. TimeoutError after LOCK_SECONDS; a folder that refuses the lock file
    raises its OSError at once."""
    return file_lock(path, timeout=LOCK_SECONDS)


def _append(lines, folder=None):
    path = store_file(folder)
    with _locked(path):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines))


_read = {}                     # path -> (size, mtime, records): a prompt per step reads the file once


def records(folder=None):
    """{id: record} of the store, each record its lines merged in order (a later field wins)."""

    path = store_file(folder)
    try:
        stat = path.stat()
    except OSError:
        return {}
    cached = _read.get(str(path))
    if cached and cached[:2] == (stat.st_size, stat.st_mtime_ns):
        return {rid: dict(record) for rid, record in cached[2].items()}
    merged = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict) and line.get("id"):
            merged.setdefault(line["id"], {}).update(line)
    _read[str(path)] = (stat.st_size, stat.st_mtime_ns, merged)
    return {rid: dict(record) for rid, record in merged.items()}


# ============================================================
# Recording
# ============================================================

def record_id(test, fix_id, app=None, project=None):
    """The id of a correction: the same test and fix (supervisor.fix_id) in the same application of the same project
    (current_app, current_project) is the same record in every build; another scope's is another record. With no
    scope at all the id is the one records had before they kept a scope."""

    project, app = current_project(project), current_app(app)
    scope = f"|{project}|{app}" if project or app else ""
    return hashlib.sha256(f"{test}|{fix_id}{scope}".encode("utf-8")).hexdigest()[:16]


def find_id(test, fix_id, folder=None, app=None, project=None):
    """The id of the record of test and fix in the scope (record_id): its own, else an id it was written under before
    it kept this scope - its project's with no application (a portal job whose test's application was unknown), or
    the one of no scope at all (before ids carried the scope) - when the record under that id is of this scope (an
    owner assigned it: assign_app), so an assigned record keeps resolving; never a record of another scope."""

    app, project = current_app(app), current_project(project)
    rid = record_id(test, fix_id, app, project)
    known = records(folder)
    if rid in known:
        return rid
    for earlier in (record_id(test, fix_id, "", project), record_id(test, fix_id, "", "")):
        if earlier != rid and earlier in known and of_scope(known[earlier], app, project):
            return earlier
    return rid


def hidden(data, secrets=()):
    """data with every secret value hidden: the process's registry (as their references), then by the one rule
    (secret_values.known_values over the record itself: a step typing into a password-type field, a secret-named
    field - NEW-169) and the given values, where they stand whole (secret_values.mask_whole, the supervisor's too);
    each text cut at MAX_FIELD."""

    values = secret_values.known_values(data) | {str(v) for v in secrets or () if v and len(str(v)) > 1}
    data = secret_values.mask_whole(secret_values.redact(data), values, MASK)

    def clip(item):
        if isinstance(item, str):
            return item[:MAX_FIELD]
        if isinstance(item, list):
            return [clip(i) for i in item]
        if isinstance(item, dict):
            return {k: clip(i) for k, i in item.items()}
        return item

    return clip(data)


def record_correction(test, fix_id, stage, situation, answer, corrected, by="supervisor", decider="model", reason="",
                      build=None, secrets=(), folder=None, place=None, app=None, project=None):
    """
    Records a correction as provisional (never shown until a passing run verifies it), in the application app of the
    project project (current_app, current_project: else the job's; no application known - kept, never shown). Each
    scope keeps its own record (record_id, find_id): the same test and fix in another application or project is
    another record. A record that already keeps an application is never moved: a writer naming another application
    or project, or none, leaves it as it is (assign_app's promise). by: who corrected - the
    "supervisor" (Claude's applied fix) or a "person" (an edit of a published file, kept by the publisher). stage: the stage it
    corrects (plan, locate, ...); situation: {"step": its text, "action", ...} - what the stage got; answer: what
    it decided; corrected: what it should have decided. place: where a person's choice is written in the test's
    outputs, so a later run can tell it is still in place ({"kind": "locator", "name", "step"}; in_place). A record already verified or rejected keeps its status.
    Returns the record id.
    """

    app, project = current_app(app), current_project(project)
    rid = find_id(test, fix_id, folder, app, project)
    known = records(folder).get(rid) or {}
    if known and not of_scope(known, app, project):
        return rid             # the old id of an assigned record, written with no scope: never moved from here
    if known.get("status") in ("verified", "rejected") and known.get("corrected") == hidden(corrected, secrets):
        return rid
    line = hidden({"id": rid, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "status": "provisional", "test": test,
                   "build": build, "stage": stage, "fix": fix_id, "by": by, "decider": decider,
                   "situation": situation, "answer": answer, "corrected": corrected, "reason": reason,
                   **({"place": place} if place else {})}, secrets)
    # Identifiers, kept whole: retrieval compares them exactly (in_scope).
    line["app"], line["project"] = app or None, project or None
    if all(known.get(k) == line.get(k) for k in ("status", "app", "project", "situation", "answer", "corrected")):
        return rid             # already recorded as it is
    _append([line], folder)
    return rid


record_fix = record_correction     # the name before the API was named


def record_chosen_element(test, step, step_text, was, now, via, reason="", place=None, build=None, secrets=(),
                          folder=None, app=None, project=None):
    """
    A person chose another element for a step - in the locator health list, or by accepting a self-healing proposal -
    kept as a provisional "locate" correction through the one writer (record_correction), by "person": what the step
    had (was) and what the person made of it (now), both as locators. The same choice of the same step is the same
    record. place, app, project: see record_correction. Returns the record id.
    """

    return record_correction(
        test, f"person|{via}|{step}|{place.get('name') if place else ''}|{now}", "locate",
        {"step": step_text, "action": None, "candidates": [{"locator": was}]}, {"locator": was}, {"locator": now},
        by="person", decider="code", reason=reason or f"a person chose another element ({via})", build=build,
        secrets=secrets, folder=folder, place=place, app=app, project=project)


def in_place(record, parts, published=None):
    """Whether a person's choice (record["place"]) is still what the test's outputs (its parts file's data) hold -
    the locator of that name still has the chosen selector - so the run that passed the step ran with it. A rename
    is in place when the build names it so or the published file (published: the application's folder where the
    publisher writes) carries the new name."""

    place = record.get("place") or {}
    if place.get("kind") == "locator":
        chosen = (record.get("corrected") or {}).get("locator")
        return any(isinstance(loc, dict) and loc.get("name") == place.get("name") and loc.get("selector") == chosen
                   for loc in (parts or {}).get("locators") or [])
    if place.get("kind") == "kept":
        return True             # the published file keeps the person's selector (the publisher keeps a hand edit)
    if place.get("kind") == "name":
        if any(isinstance(k, dict) and name_words(k.get("name")) == place.get("name")
               for k in (parts or {}).get("keywords") or []):
            return True
        try:
            text = (Path(published) / place["file"]).read_text(encoding="utf-8") if published and place.get("file") else ""
        except (OSError, UnicodeDecodeError):
            text = ""
        return bool(place.get("raw") and text and _name_pattern([place["raw"]]).search(text))
    return False


def step_label(parts, text):
    """The label the run reports key a step by (its number) of the step of the test model (parts) whose step comment
    is text - the way a published file's comment line is tied to a step; None when no step says it."""

    want = _same_text(text or "")
    if not want:
        return None
    for part in (parts or {}).get("steps") or []:
        for op in part.get("ops") or []:
            args = op.get("args") or [{}]
            if op.get("op") == "comment" and _same_text((args[0] or {}).get("text") or "") == want:
                return str(part.get("label") or part.get("step"))
    return None


def place_step(record, parts):
    """The step label a person's choice is verified by: its place's step, a rename's step comment turned into the
    step's label (step_label); None when it is tied to no one step."""

    place = record.get("place") or {}
    if place.get("kind") == "name":
        return step_label(parts, place.get("step"))
    return place.get("step")


MAX_EDITS_PER_FILE = 20     # a file rewritten wholesale is noise, not twenty steps' worth of teaching


def _same_text(line):
    return norm_line(line)


def hand_edits(generated, current, comment=""):
    """
    What a person changed in a generated file, as [{"step", "generated", "edited"}], one per changed place (not per
    file): the lines the publisher would write and the lines the file has instead, with the step they implement -
    the nearest comment line above (a line starting with comment, the framework map's step comment) else the
    nearest line above that starts further left (the method's own line). A change of spacing, indentation or blank
    lines only is not an edit. Framework-neutral: the only framework word is comment.
    """

    old = [line for line in generated.splitlines() if line.strip()]
    new = [line for line in current.splitlines() if line.strip()]
    marker = comment.strip()
    found = []
    if sorted(_same_text(x) for x in old) == sorted(_same_text(x) for x in new):
        return found            # the same lines in another order: not a change of what a step does
    matcher = difflib.SequenceMatcher(None, [_same_text(x) for x in old], [_same_text(x) for x in new],
                                      autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if marker and all(x.strip().startswith(marker) for x in old[a1:a2] + new[b1:b2]):
            continue            # only comments changed: the wording of a step, not how it is done
        step, indent = "", None
        if b1 < len(new):
            indent = len(new[b1]) - len(new[b1].lstrip())
        for index in range(min(b1, len(new)) - 1, -1, -1):
            line = new[index]
            if marker and line.strip().startswith(marker):
                step = line.strip()[len(marker):].strip()
                break
            if not step and indent is not None and len(line) - len(line.lstrip()) < indent:
                step = line.strip()
                if not marker:
                    break
        found.append({"step": step, "generated": "\n".join(x.strip() for x in old[a1:a2]),
                      "edited": "\n".join(x.strip() for x in new[b1:b2])})
    return found[:MAX_EDITS_PER_FILE]


def name_words(name):
    """A name as the words the naming stage writes it in: saveAll, save_all and Save All are all "Save All"."""

    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name)).replace("_", " ")
    return " ".join(word[:1].upper() + word[1:] for word in spaced.split())


def _name_pattern(names):
    """One pattern for the names as whole words (longest first, so a name inside a longer one is not matched)."""

    return re.compile("|".join(r"(?<!\w)" + re.escape(n) + r"(?!\w)" for n in sorted(names, key=len, reverse=True)))


def _blocks(lines, declaration):
    """{name: the lines from its declaration to the next one} of a file's lines (declaration: the framework map's
    regex with a group "name"); None when a name is declared twice."""

    rx = re.compile(declaration)
    found = [(i, m.group("name").strip()) for i, line in enumerate(lines) for m in [rx.match(line)] if m]
    names = [name for _, name in found]
    if len(set(names)) != len(names):
        return None
    return {name: lines[i:(found[n + 1][0] if n + 1 < len(found) else len(lines))] for n, (i, name) in enumerate(found)}


def renames(generated, current, declaration, comment=""):
    """
    What a person renamed in a generated file, as [{"was", "now", "step"}]: a page method, flow or keyword (the
    framework map's "declaration" says how one is declared) that the file declared and no longer does, whose body
    - the same lines, other than the names renamed with it - is the body of a name that is new, and whose old
    name is gone from every call site of the file. A body that differs, a name two bodies could be, a name still
    called, a file rewritten: not a rename. step: the first step comment of the body, else "". Framework-neutral:
    the only framework words are declaration and comment.
    """

    if not declaration:
        return []
    old = [line for line in generated.splitlines() if line.strip()]
    new = [line for line in current.splitlines() if line.strip()]
    before, after = _blocks(old, declaration), _blocks(new, declaration)
    if before is None or after is None:
        return []
    gone, came = [n for n in before if n not in after], [n for n in after if n not in before]
    if not gone or not came:
        return []
    pattern = _name_pattern(gone + came)

    def key(block):
        return tuple(_same_text(pattern.sub("\x00", line)) for line in block)

    new_keys = {}
    for name in came:
        new_keys.setdefault(key(after[name]), []).append(name)
    pairs = [(name, new_keys[key(before[name])][0]) for name in gone if len(new_keys.get(key(before[name]), [])) == 1]
    pairs = [(was, now) for was, now in pairs if [b for _, b in pairs].count(now) == 1]
    called = "\n".join(new)
    marker = comment.strip()
    found = []
    for was, now in pairs:
        if _name_pattern([was]).search(called):
            continue            # still called by its old name: not renamed, something else changed
        step = next((line.strip()[len(marker):].strip() for line in after[now][1:]
                     if marker and line.strip().startswith(marker)), "")
        found.append({"was": was, "now": now, "step": step})
    return found


def apply_renames(text, pairs):
    """The text with each renamed name (was) written as its new name (now), whole words, all at once."""

    if not pairs:
        return text
    now = {pair["was"]: pair["now"] for pair in pairs}
    return _name_pattern(list(now)).sub(lambda m: now[m.group(0)], text)


LOCATORS_SUFFIX = ".locators.json"      # a page's elements file, the same for every framework (publish_engine)


def locator_file(root, page_class):
    """THE rule for a page class's locator file (NEW-303), used by every place that resolves one: an existing
    project's older Pages/<Page>.locators.json where it is, else Pages/locators/<Page>.locators.json."""

    older = Path(root) / "Pages" / f"{page_class}{LOCATORS_SUFFIX}"
    return older if older.exists() else Path(root) / "Pages" / "locators" / f"{page_class}{LOCATORS_SUFFIX}"


def locator_changes(generated, current):
    """
    What a person changed in a page's elements file (the locators JSON the publisher writes: {key: {"name",
    "primary", "fallbacks", ...}}) as [{"key", "name", "was", "now"}]: each element whose primary selector is
    another. [] when either text is not such a file.
    """

    try:
        old, new = json.loads(generated), json.loads(current)
    except ValueError:
        return []
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    found = []
    for key, entry in new.items():
        was = old.get(key)
        if (isinstance(entry, dict) and isinstance(was, dict) and isinstance(entry.get("primary"), str)
                and isinstance(was.get("primary"), str) and entry["primary"] != was["primary"]):
            found.append({"key": key, "name": entry.get("name") or key, "was": was["primary"],
                          "now": entry["primary"]})
    return found


def record_hand_edits(test, relative, generated, current, comment="", build=None, secrets=(), declaration="",
                      app=None):
    """
    A person's hand edits of a published file (generated: the text the publisher would write, current: the file) of
    the application app (record_correction), kept as provisional corrections by "person", stage "publish" - one per
    distinct edit, the same edit again in a
    later build the same record (hand_edits). A rename (renames; declaration: the framework map's) is kept as a
    "plan" correction instead - the old name -> the new name, with its file and step - and the file is compared
    with the generated text written under the new names, so the rename is not also an edit. Secret values are
    hidden as in every record. Nothing is written into the person's file. Never fails a publish. Returns the
    record ids.
    """

    if not test:
        return []
    try:
        ids = []
        pairs = renames(generated, current, declaration, comment)
        for pair in pairs:
            step = pair["step"] or name_words(pair["was"])
            ids.append(record_correction(
                test, f"rename|{relative}|{pair['was']}|{pair['now']}", "plan",
                {"step": step[:200], "action": "rename", "file": relative, "page": Path(relative).name.split(".")[0]},
                {"name": name_words(pair["was"])}, {"name": name_words(pair["now"])}, by="person", decider="code",
                reason="renamed by hand", build=build, secrets=secrets, app=app,
                place={"kind": "name", "name": name_words(pair["now"]), "raw": pair["now"], "file": relative,
                       "step": pair["step"] or None}))
        generated = apply_renames(generated, pairs)
        if relative.endswith(LOCATORS_SUFFIX):
            changes = locator_changes(generated, current)
            for change in changes:       # a person's choice of another element, not a text edit
                ids.append(record_chosen_element(
                    test, change["name"], change["name"], change["was"], change["now"], "hand edit",
                    reason="a person changed the element's selector by hand",
                    place={"kind": "kept", "name": change["name"], "file": relative, "step": None},
                    build=build, secrets=secrets, app=app))
            if changes:
                chosen = json.loads(generated)
                for change in changes:
                    chosen[change["key"]]["primary"] = change["now"]
                generated = json.dumps(chosen, indent=2, ensure_ascii=False) + "\n"
        for edit in hand_edits(generated, current, comment):
            digest = hashlib.sha256(f"{edit['generated']}|{edit['edited']}".encode("utf-8")).hexdigest()[:10]
            ids.append(record_correction(
                test, f"edit|{relative}|{digest}", "publish",
                {"step": f"{edit['step']}"[:200], "action": "edit", "file": relative},
                edit["generated"], edit["edited"], by="person", decider="code", reason="edited by hand",
                build=build, secrets=secrets, app=app))
        return ids
    except Exception as error:      # noqa: BLE001 - learning never fails a publish
        print(f"  (the manual edits are not kept for learning: {error})", file=sys.stderr)
        return []


def verify(ids, proof, folder=None, per_id=None, app=None, project=None):
    """The provisional records among ids of the application app of the project project (of_scope: a run proves only
    its own scope's corrections) marked verified with their proof ({"build", "run", "at"}; per_id: {id: more of the
    proof, e.g. the step that passed}). Returns the ids verified now."""

    known = records(folder)
    now = [rid for rid in dict.fromkeys(ids) if (known.get(rid) or {}).get("status") == "provisional"
           and of_scope(known[rid], app, project)]
    if now:
        _append([{"id": rid, "status": "verified", "proof": {**proof, **((per_id or {}).get(rid) or {})}}
                 for rid in now], folder)
    return now


STEP_PASSED = "PASS"


RAN = (STEP_PASSED, "FAIL", "WARN")     # a step that ran: the others (NOT RUN, NOT BUILT) did not


def verify_run(candidates, step_results, proof, folder=None, inferred=(), app=None, project=None):
    """
    Verifies the corrections of a live run by the steps that passed. candidates: {id: the step it corrects (its
    label)} of the corrections still in place; step_results: {step label: the step's result} read from the run's
    result whichever framework ran it (the build report's steps, "run"), or None when only the whole run's result
    is known and it passed (every candidate then counts). A correction is verified only when its step passed as
    executed - not one of inferred (the labels whose pass was read from their task's call, not observed) - and the
    next step that ran did not fail (step_results is in the test's order); a step that did not pass (failed,
    warned, did not run, is not in the result), or passed by inference, or is followed by a failing step, leaves
    the correction provisional. app, project: the run's scope (verify). Returns (the ids verified now, {id: why not}).
    """

    ids, why, per_id = [], {}, {}
    for rid, step in candidates.items():
        if step_results is None:
            ids.append(rid)
            continue
        if step is None:            # a choice not tied to one step (a hand edit of an element): every step that ran passed
            ran = [label for label, result in step_results.items() if result in RAN]
            if ran and all(step_results[label] == STEP_PASSED for label in ran):
                ids.append(rid)
                per_id[rid] = {"step_result": STEP_PASSED}
            else:
                why[rid] = "a step of the run did not pass, or none ran"
            continue
        result = step_results.get(str(step))
        if result != STEP_PASSED:
            why[rid] = f"step {step} did not pass in the run ({result or 'not in its result'})"
        elif str(step) in {str(label) for label in inferred}:
            why[rid] = f"step {step} passed by inference (its task's call), not as executed"
        else:
            after = list(step_results)
            after = after[after.index(str(step)) + 1:] if str(step) in after else []
            following = next(((label, step_results[label]) for label in after if step_results[label] in RAN), None)
            if following and following[1] == "FAIL":
                why[rid] = f"step {following[0]}, the next step that ran, failed"
                continue
            ids.append(rid)
            per_id[rid] = {"step": str(step), "step_result": result}
    return verify(ids, proof, folder, per_id, app, project), why


def reject(ids, why, folder=None, app=None, project=None):
    """Records a person undid, among ids of the application app of the project project (of_scope: an undo in one
    scope never touches another's record): never shown, never verified again. Returns the ids rejected now."""

    known = records(folder)
    now = [rid for rid in dict.fromkeys(ids) if rid in known and known[rid].get("status") != "rejected"
           and of_scope(known[rid], app, project)]
    if now:
        _append([{"id": rid, "status": "rejected", "rejected": {"why": why,
                                                                "at": time.strftime("%Y-%m-%dT%H:%M:%S")}}
                 for rid in now], folder)
    return now


def assign_app(app, tests=None, folder=None, project=None):
    """An owner's choice: the records that keep no application (written before records kept it) - of the tests named,
    or every one with tests None - are the application app's of the project project (current_project) from now on;
    one that keeps another project is left to that project. A record of an application is never moved. Returns the
    ids given app."""

    app, project = current_app(app), current_project(project)
    if not app:
        raise ValueError("name the application the records were learned in")
    named = None if tests is None else {str(t) for t in tests}
    known = records(folder)
    # A record whose test and fix the scope already holds a record of is left: the scope keeps one record of them.
    now = [rid for rid, record in known.items()
           if assignable(record, project) and (named is None or record.get("test") in named)
           and record_id(record.get("test"), record.get("fix"), app, project) not in known]
    if now:
        _append([{"id": rid, "app": app, "project": project or None} for rid in now], folder)
    return now


# ============================================================
# Retrieval
# ============================================================

def app_records(app=None, folder=None, project=None):
    """The verified records of the application app of the project project (in_scope: else the job's) - the only ones
    it is ever shown (examples) or measured by (replay_builds); [] when no application is known, never every
    application's or project's."""

    if not current_app(app):
        return []
    return [r for r in records(folder).values() if r.get("status") == SHOWN and in_scope(r, app, project)]


def project_records(project=None, folder=None):
    """{"shown": the verified records the builds of the project project (current_project) are shown, application by
    application (app_records), "unassigned": the verified records that keep no application and are not another
    project's (assignable) - shown to none until an owner assigns them}. Never another project's."""

    known = records(folder).values()
    apps = sorted({scope_of(r)[1] for r in known if scope_of(r)[1] and scope_of(r)[0] == current_project(project)})
    return {"shown": [r for app in apps for r in app_records(app, folder, project)],
            "unassigned": [r for r in known if r.get("status") == SHOWN and assignable(r, project)]}


def words(text):
    return set(re.findall(r"[^\W_]+", str(text or "").lower()))


def situation_text(record):
    situation = record.get("situation") or {}
    return f"{situation.get('action') or ''} {situation.get('step') or ''}"


_vector_read = {}              # path -> (size, mtime, {key: vector})
_embed_state = {"down_until": 0.0, "logged": False}
EMBED_RETRY_S = 60             # after a failed call no embedding model is asked again for this long


def _post_embed(texts):
    """The local model server's embeddings of the texts (its /api/embed, the model the config's local.embed_model
    names): a list of vectors. The shared Ollama call (qe_common.ollama_post) under the local model's breaker
    (model_backend._post_guarded: its timeout, and none asked while the breaker is open). The one place of the call."""

    import requests
    import model_backend
    import qe_common

    local = model_backend.load_config().get("local") or {}
    body = {"model": model_backend.embed_model(), "input": texts}

    def post(url, json, timeout):
        return model_backend._post_guarded(requests.post, url, json, local, model_backend.LocalError)

    return qe_common.ollama_post(post, model_backend.local_api_url("/api/embed"), body, None)["embeddings"]


def _vector_key(text):
    import model_backend

    return hashlib.sha256(f"{model_backend.embed_model()}\0{text}".encode("utf-8")).hexdigest()[:24]


def _cached_vectors(folder=None):
    path = store_dir(folder) / VECTORS_FILE
    try:
        stat = path.stat()
    except OSError:
        return {}
    cached = _vector_read.get(str(path))
    if cached and cached[:2] == (stat.st_size, stat.st_mtime_ns):
        return cached[2]
    found = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            line = json.loads(raw)
            found[line["key"]] = line["vector"]
        except (ValueError, KeyError, TypeError):
            continue
    _vector_read[str(path)] = (stat.st_size, stat.st_mtime_ns, found)
    return found


def vectors(texts, folder=None):
    """
    {text: its embedding} for the texts - those already kept beside the store (VECTORS_FILE, keyed by the hash of
    the model and the text) are not asked again - or None when meaning is not used: MEANING off, or the local model
    server has no embedding model or does not answer (one line says so; the words alone are compared, and the
    server is not asked again for EMBED_RETRY_S).
    """

    if str(MEANING).strip().lower() in ("off", "false", "0", "no"):
        return None
    # What the model is sent, and what the vector is kept under, is the text with each secret value replaced
    # (secret_values.mask_prompt, the one redaction point for the local model).
    shown = {t: secret_values.mask_prompt(t)[0] for t in dict.fromkeys(t for t in texts if t)}
    texts = list(shown)
    known = _cached_vectors(folder)
    missing = list(dict.fromkeys(shown[t] for t in texts if _vector_key(shown[t]) not in known))
    if missing:
        if time.time() < _embed_state["down_until"]:
            return None
        try:
            asked = _post_embed(missing)
            if (not isinstance(asked, list) or len(asked) != len(missing)
                    or not all(isinstance(v, list) and v and all(isinstance(x, (int, float)) for x in v) for v in asked)):
                raise ValueError("an unexpected answer")
        except Exception as error:      # noqa: BLE001 - no embedding model or server down: the words alone
            _embed_state["down_until"] = time.time() + EMBED_RETRY_S
            if not _embed_state["logged"]:
                _embed_state["logged"] = True
                print(f"  (learning: no embedding for similar steps - {type(error).__name__}: {error}; "
                      "the words they share are compared instead)", file=sys.stderr)
            return None
        path = store_dir(folder) / VECTORS_FILE
        try:
            with _locked(path):
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write("".join(json.dumps({"key": _vector_key(t), "vector": v}) + "\n"
                                         for t, v in zip(missing, asked)))
        except OSError as error:        # the lock's time-out too: the embeddings are used, only not kept
            print(f"  (learning: the embeddings are not kept - {type(error).__name__}: {error})", file=sys.stderr)
        known = {**known, **{_vector_key(t): v for t, v in zip(missing, asked)}}
    return {t: known[_vector_key(shown[t])] for t in texts}


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / size if size else 0.0


def examples(stage, step, test=None, folder=None, app=None, project=None):
    """
    The verified records of stage learned in the application app of the project project (app_records: else the
    job's; no application known - [], never every application's) most like the step ({"description", "action"} or its text), best first: at most
    MAX_EXAMPLES, none below MIN_SIMILARITY in the words they share or MIN_MEANING in the meaning of the two texts
    (the local model's embeddings, when it has them: vectors). An example's score is its shared words' score and its
    meaning's, weighted by MEANING_WEIGHT; without embeddings the words' score alone. [] with LEARNING off. With
    HOLD_OUT_TEST, none of test's own.
    """

    app = current_app(app)
    if not enabled() or not app:
        return []
    if isinstance(step, dict):
        step = f"{step.get('action') or ''} {step.get('description') or step.get('step_text') or ''}"
    test = test if test is not None else os.environ.get(TEST_ENV) or None
    pool = [r for r in app_records(app, folder, project) if r.get("stage") == stage
            and not (HOLD_OUT_TEST and test and r.get("test") == test)]
    query = words(step)
    if not pool or not query:
        return []
    # A word's weight: how rare it is among the stage's records (BM25's inverse document frequency: a word
    # every step has tells little).
    seen = {}
    for record in pool:
        for word in words(situation_text(record)):
            seen[word] = seen.get(word, 0) + 1
    weight = {word: math.log(1 + (len(pool) - seen.get(word, 0) + 0.5) / (seen.get(word, 0) + 0.5))
              for word in query}
    total = sum(weight.values()) or 1.0
    embedded = vectors([step.strip()] + [situation_text(r).strip() for r in pool], folder)
    scored = []
    for record in pool:
        shared = query & words(situation_text(record))
        score = sum(weight[word] for word in shared) / total
        meaning = None
        if embedded:
            meaning = max(0.0, cosine(embedded[step.strip()], embedded[situation_text(record).strip()]))
        if score >= MIN_SIMILARITY or (meaning is not None and meaning >= MIN_MEANING):
            if meaning is not None:
                score = (1 - MEANING_WEIGHT) * score + MEANING_WEIGHT * meaning
            scored.append((round(score, 4), record.get("at") or "", record))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [record for _, _, record in scored[:MAX_EXAMPLES]]


def example_lines(record):
    situation = record.get("situation") or {}
    lines = [f"- step: {situation.get('step')}" + (f" [{situation['action']}]" if situation.get("action") else "")]
    lines.append(f"  answered: {record.get('answer')}")
    lines.append(f"  right: {record.get('corrected')}")
    if record.get("reason"):
        lines.append(f"  why: {record['reason']}")
    return lines


HEADER = """
==================================================
CORRECTED EARLIER ANSWERS
==================================================

Similar steps of this project were answered wrongly before; the right
answer below held when the test ran. Where this step is the same kind
of step, answer it the same way. Their names are not this step's.

"""


def prompt_block(stage, steps, test=None, folder=None, app=None, project=None):
    """The examples for these steps (one step or several: a batch) in the application app (examples), as a prompt
    section within MAX_EXAMPLE_CHARS; "" when none (the prompt is then unchanged)."""

    steps = steps if isinstance(steps, (list, tuple)) else [steps]
    chosen = {}
    for step in steps:
        for record in examples(stage, step, test, folder, app, project):
            chosen.setdefault(record["id"], record)
    text, used, ids = "", 0, []
    for record in list(chosen.values()):
        block = "\n".join(example_lines(record)) + "\n"
        if used >= MAX_EXAMPLES or len(text) + len(block) > MAX_EXAMPLE_CHARS:
            break
        text += block
        used += 1
        ids.append(record["id"])
    if ids:
        note_shown(stage, ids)
    return HEADER + text if text else ""


def note_shown(stage, ids):
    """One line in the build's log of shown examples (SHOWN_LOG_ENV, set for each stage by build_common.usage_env):
    this stage's prompt was given these records. Nothing when no log is named (a call outside a build)."""

    path = os.environ.get(SHOWN_LOG_ENV)
    if not path:
        return
    line = {"stage": os.environ.get(STAGE_ENV) or stage, "ids": list(ids), "build": os.environ.get(BUILD_ENV) or None}
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")
    except OSError:
        pass


def shown_summary(path, build=None):
    """{"prompts": n, "stages": {stage: {"prompts": n, "ids": [sorted distinct record ids]}}, "ids": [...]} of the
    examples this build's prompts were given (the build's lines of the log). No line is a build that was shown none
    (prompts 0); a build whose report has no "learning_shown" at all is "not recorded" for whoever reads it."""

    stages, every = {}, set()
    try:
        raw = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        raw = []
    for text in raw:
        try:
            line = json.loads(text)
        except ValueError:
            continue
        if not isinstance(line, dict) or (build and line.get("build") not in (None, build)):
            continue
        entry = stages.setdefault(line.get("stage") or "-", {"prompts": 0, "ids": set()})
        entry["prompts"] += 1
        entry["ids"] |= set(line.get("ids") or [])
        every |= set(line.get("ids") or [])
    return {"prompts": sum(e["prompts"] for e in stages.values()),
            "stages": {s: {"prompts": e["prompts"], "ids": sorted(e["ids"])} for s, e in sorted(stages.items())},
            "ids": sorted(every)}


def shown_ids(stage, steps, test=None, folder=None, app=None, project=None):
    """The ids of the records the steps would be shown in the application app (examples), sorted."""

    found = set()
    for step in steps:
        found |= {record["id"] for record in examples(stage, step, test, folder, app, project)}
    return sorted(found)


def reuse_input(stage, steps, test=None, folder=None, app=None, project=None):
    """{"learning_sha256": ...} of the examples the stage's steps would be shown in the application app, else {} -
    so an earlier result is reused as before when nothing is shown, and made again when the examples change."""

    ids = shown_ids(stage, steps, test, folder, app, project)
    if not ids:
        return {}
    known = records(folder)
    # The examples as shown (their text), how they are chosen and shown (this file, its settings).
    shown = [[known[rid].get(k) for k in ("situation", "answer", "corrected", "reason")] for rid in ids]
    made = [hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), MAX_EXAMPLES, MAX_EXAMPLE_CHARS,
            MIN_SIMILARITY, HOLD_OUT_TEST, MEANING, MIN_MEANING, MEANING_WEIGHT]
    text = json.dumps([ids, shown, made], sort_keys=True, ensure_ascii=False, default=str)
    return {"learning_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", help="the store's folder")
    parser.add_argument("--stage")
    parser.add_argument("--step", help="with --stage and --app: the examples this step would be shown")
    parser.add_argument("--app", help="the application (a build's --framework APP)")
    parser.add_argument("--project", help="the project (the portal's project id; else QE_LEARNING_PROJECT, else none)")
    parser.add_argument("--assign-app", metavar="APP",
                        help="the records that keep no application become APP's (with --tests or --all)")
    parser.add_argument("--tests", help="with --assign-app: the tests whose records, comma separated")
    parser.add_argument("--all", action="store_true", help="with --assign-app: every record that keeps no application")
    args = parser.parse_args(argv)
    if args.assign_app is not None:
        if bool(args.tests) == bool(args.all):
            parser.error("--assign-app needs --tests <test>,<test> or --all")
        tests = None if args.all else [t.strip() for t in args.tests.split(",") if t.strip()]
        given = assign_app(args.assign_app, tests, args.dir, args.project)
        print(f"{len(given)} record(s) now of {args.assign_app.strip()}"
              + (f" in project {current_project(args.project)}" if current_project(args.project) else ""))
        return 0
    if args.step:
        print(prompt_block(args.stage, [args.step], folder=args.dir, app=args.app or "", project=args.project)
              or "no example")
        return 0
    counts = {}
    for record in records(args.dir).values():
        if args.stage and record.get("stage") != args.stage:
            continue
        key = (" / ".join(part for part in scope_of(record) if part) if scope_of(record)[1] else "",
               record.get("stage"), record.get("status"))
        counts[key] = counts.get(key, 0) + 1
    for (app, stage, status), count in sorted(counts.items(), key=lambda item: tuple(str(i) for i in item[0])):
        print(f"{app or '(no application: not shown)':<30} {stage or '-':<10} {status or '-':<12} {count}")
    print(f"store: {store_file(args.dir)}" + ("" if enabled() else " (LEARNING off: no example is shown)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
