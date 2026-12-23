"""
Handed-on values (NEW-244): the name under which a test hands a value on to the next steps of a scenario is part of
the test's contract with the scenarios that use it. A rebuild keeps it, whatever name the build would give the step
now (its words, a naming rule that changed); a value whose step changed takes its new name, and the build says so.
A name is tied to the step that hands it on (NEW-253): when a rebuild gives it to another step of the test, both
values changed - the record keeps which step took it ("took"), and a scenario that takes it is stopped until a person
confirms its Re-link, never reading the other step's value without a word.

What a test hands on is a step that keeps a value (a model step's "assign"): a script framework's test names the
step by its label (the step's keyword: a scenario takes the value by the name made from it), a Robot test keeps it
in its variable (a scenario's capture names it). Both are kept.

The record: the publish's names record (script_publisher.NAMES_RECORD) under HANDED_ON -
    {test: {step id: {"text": the step's words, "keyword": the step's label, "variable": its variable,
                      "was": [labels it had before, newest last], "was_variables": [variables it had before],
                      "took": [{"kind": "keyword" | "variable", "name": a name it has now, "from": the step that
                               had it}] (only when it has one)}}}
written by every publish, for every framework, with FILES. A test published before the record existed: its last published
test file (a script framework's step labels, read by the map's own step_call pattern) and the model it was
published from.

A person renames a value on purpose (the build review's Rename, qeip/routes/builds.py): ask() keeps the new name in
the test's generated folder (ASKED, never in the framework); the next publish of the test hands the value on under it
(keep: asked) and reports the change like any other.

Usage:
    before = previous(record.get(HANDED_ON, {}).get(test), published_model, labels_in(text, step_call))
    model, changes = keep(test, model, before, asked=asked(generated / test))   # "hands_on" and variables as before
    record[HANDED_ON][test] = entries(model, before, changes)
    renames_of(test_file)       # {"keyword": {old label: now}, "variable": {old: now}, "moved": {...}}: the Scenario
                                # Builder's re-link, and the names it stops a run on until a person confirms one
    values_in(generated / test), ask(generated / test, step, name)    # the build review's list and Rename
"""

import copy
import difflib
from collections import Counter
import json
import re
from pathlib import Path

from safe_files import file_lock, write_text
from script_publisher import NAMES_RECORD

HANDED_ON = "$handed on"
PUBLISHED_MODEL = "{suite}.published.json"     # the model a test was published from last, in its generated folder
ASKED = "handed_on.asked.json"                 # a person's names for its values: {step id: label}, in that folder
FILES = "$handed on files"          # {a test file below the app folder: its test}, every framework's
KINDS = {"keyword": "was", "variable": "was_variables"}     # a value's names: where its earlier ones are kept
STEP_PREFIX = re.compile(r"^\s*step\s+[\w.]+\s*:\s*", re.I)       # "Step 23: Read the code" -> "Read the code"
QUOTED = r'("(?:\\.|[^"\\])*")'                                     # a JSON string, as a map writes a label
# What every line about a handed-on value's name starts with - the build's (change_line) and the portal's scenario
# line (qeip/e2e_bridge.renamed_line): the build review tells them by it (qeip/ingest.classify_warning), never by
# their words, so a new wording is never missed.
CHANGE_MARK = "Handed-on value: "


def step_text(step):
    """A step's own words (its comment line without "Step <id>:"), compared without case or extra spaces: what tells
    the same step across rebuilds when its number moved. "" when it has none."""

    comment = next((op["args"][0].get("text") for op in step.get("ops") or []
                    if op.get("op") == "comment" and op.get("args") and isinstance(op["args"][0], dict)), "")
    return " ".join(STEP_PREFIX.sub("", str(comment or "")).split()).casefold()


def label(step):
    """The name a step hands its value on under in a script framework's test: a kept one, else its keyword."""

    return step.get("hands_on") or step.get("keyword")


def handed_steps(model):
    return [s for s in (model or {}).get("steps") or [] if isinstance(s, dict) and s.get("assign") and s.get("keyword")]


def labels_in(text, step_call, lex=None):
    """{step id: label} of a published script test file, read by the framework map's step_call pattern (the part
    before its {keyword}: "await step(page, {step}, {keyword}, ..."). {} when the pattern has no step or keyword.
    lex: the framework map's "method" "lex" - a step call inside a comment is no step (method_merge.code_only)."""

    if "{step}" not in str(step_call or "") or "{keyword}" not in str(step_call or ""):
        return {}
    head = step_call[:step_call.index("{keyword}") + len("{keyword}")]
    if set(re.findall(r"\{(\w+)\}", head)) != {"step", "keyword"} or head.index("{step}") > head.index("{keyword}"):
        return {}                                   # another placeholder before the label: not read
    pattern = re.escape(head).replace(r"\ ", r"\s*").replace(r"\{step\}", QUOTED).replace(r"\{keyword\}", QUOTED)
    out = {}
    from method_merge import code_only
    for match in re.finditer(pattern, code_only(str(text or ""), lex)):
        try:
            out.setdefault(str(json.loads(match.group(1))), str(json.loads(match.group(2))))
        except ValueError:
            continue
    return out


def previous(entry, published_model=None, published_labels=None):
    """
    {step id: {"text", "keyword", "variable", "was"}}: what a test handed on when it was published last - the
    record's entry, else its published model with the labels its published test file shows (published_labels).
    """

    if isinstance(entry, dict) and entry:
        return {str(k): v for k, v in entry.items() if isinstance(v, dict) and v.get("keyword")}
    labels = published_labels or {}
    return {str(s["step"]): {"text": step_text(s), "keyword": labels.get(str(s["step"])) or label(s),
                             "variable": s["assign"], "was": []} for s in handed_steps(published_model)}


def id_letters(old, new, texts):
    """The words an earlier label has that the label now has not, when every one of them is letters of a record ID
    the step's element carries (record_ids.id_letter_words); [] otherwise."""

    from record_ids import id_letter_words
    now = {w.casefold() for w in str(new or "").split()}
    extra = [w for w in str(old or "").split() if w.casefold() not in now]
    return extra if extra and len(id_letter_words(extra, texts)) == len(extra) else []


def pairs(before, steps):
    """
    The steps that hand a value on now (steps) and the ones that did when the test was published last (before): (same,
    changed). same: {step id now: its id then} of a step that is the same step - its words the same (its own number
    first, then the first earlier step with those words not taken yet: two steps may read alike), a step without
    words the one of its number that had none. changed: {step id: the same id} of a step whose words changed, the one
    of its number when no other step took that one. A step in neither is new.
    """

    same, taken = {}, set()
    texts = {str(s["step"]): step_text(s) for s in steps}
    for sid, text in texts.items():
        old = before.get(sid)
        if old and old.get("text", "") == text:
            same[sid] = sid
            taken.add(sid)
    for sid, text in texts.items():
        if sid not in same and text:
            found = next((k for k, e in before.items() if e.get("text") == text and k not in taken), None)
            if found is not None:
                same[sid] = found
                taken.add(found)
    changed = {sid: sid for sid in texts if sid not in same and sid in before and sid not in taken}
    return same, changed


def keep(test, model, before, evidence=None, asked=None):
    """
    (the model with the names its handed-on values had before, [changes]). A step is the same value when it is the
    same step (pairs: its words; its number may have moved): it keeps its label ("hands_on") and its variable
    (renamed in the steps that use it, unless another value of the test has that name now). A step whose words
    changed takes its new name, and so does one whose earlier name held letters of a record ID its element carries
    (evidence: {step id: its element's texts}; id_letters: no name is made from them); a value no step hands on now is
    gone; a value a person renamed (asked: {step id: label}, ask) takes that name and the variable made from it.
    A name is tied to the step that hands it on: no two steps hand one name on (a step that would keep a name
    another step has now takes its own new name), and a name another step handed on before (then or earlier) that a
    step hands on now has MOVED - a change of both values (_moves), so that a scenario that takes the name is stopped
    until a person re-links it, never reading the other step's value without a word.
    Each change {"test", "step", "from" (None: a new step), "to" (None: gone), "from_variable", "to_variable", "why",
    and, for a moved name, "took": [{"kind", "name", "from": step}] / "went": [{"kind", "name", "to": step}]} is what
    the build reports.
    """

    if not before:
        return model, []
    asked = {str(k): v for k, v in (asked or {}).items() if isinstance(v, str) and v.strip()}
    model = copy.deepcopy(model)
    handed = handed_steps(model)
    same, changed = pairs(before, handed)
    taken = {s.get("assign") for s in model.get("steps") or [] if isinstance(s, dict)}
    wants, changes = {}, []         # {step id: the variable it keeps its value in}
    for step in handed:
        sid = str(step["step"])
        if sid in changed:
            if before[sid].get("keyword") != label(step):
                changes.append(_change(test, sid, before[sid], step, "its step changed"))
            continue
        if sid not in same:
            continue
        kept = before[same[sid]]
        cut = id_letters(kept["keyword"], step["keyword"], (evidence or {}).get(sid))
        if cut:
            changes.append(_change(test, sid, kept, step, f"its name held letters of a record ID: {' '.join(cut)}"))
            continue
        wanted = asked.get(sid)
        if wanted and wanted != kept["keyword"]:
            if wanted != step["keyword"]:
                step["hands_on"] = wanted
            variable = _variable_for(wanted, sid, taken - {step["assign"], kept.get("variable")}) \
                or kept.get("variable") or step["assign"]
            wants[sid] = variable
            taken.add(variable)
            changes.append(_change(test, sid, kept, step, "a person renamed it"))
            continue
        if kept["keyword"] != step["keyword"]:
            step["hands_on"] = kept["keyword"]
        if kept.get("variable"):
            wants[sid] = kept["variable"]
    while True:                     # no two steps hand one name on: a kept name another step has now is let go
        count = Counter(label(s) for s in handed)
        clash = [s for s in handed if s.get("hands_on") and count[label(s)] > 1]
        if not clash:
            break
        for step in clash:
            step.pop("hands_on")
    renames = _variables(model, handed, wants)
    for step in model.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if step.get("assign") in renames:
            step["assign"] = renames[step["assign"]]
        if isinstance(step.get("args"), list):
            step["args"] = [renames.get(a, a) if isinstance(a, str) else a for a in step["args"]]
    for change in changes:
        change["to_variable"] = renames.get(change["to_variable"], change["to_variable"])
    return model, _moves(test, before, handed, {**same, **changed}, changes)


def _variables(model, handed, wants):
    """{a step's variable: the variable it keeps its value in now}: each handed-on step's wanted one (wants: {step
    id: variable}) all at once - two steps may swap theirs - unless another step keeps its value in it (a step that
    is not handed on, or one that keeps its own), then its own."""

    own = {str(s["step"]): s["assign"] for s in handed}
    final = {sid: wants.get(sid) or variable for sid, variable in own.items()}
    fixed = Counter(s.get("assign") for s in model.get("steps") or [] if isinstance(s, dict) and s not in handed)
    while True:
        count = fixed + Counter(final.values())
        back = [sid for sid, variable in final.items() if variable != own[sid] and count[variable] > 1]
        if not back:
            return {own[sid]: variable for sid, variable in final.items() if variable != own[sid]}
        for sid in back:
            final[sid] = own[sid]


def _moves(test, before, handed, paired, changes):
    """
    The changes, with every name that moved to another step of the test (keep): whichever way it came about (a
    name cut, a kept name let go, a new step named as a gone one), the step that hands another step's name on now
    "took" it and the step that had it "went" - each a change the build reports (one with the same names now as
    before still is: a scenario reading the name would read another step's value) - and the values no step hands
    on now are gone. paired: {step id now: its id then}.
    """

    holder = {kind: {} for kind in KINDS}           # a name -> the step that handed it on (then first, then earlier)
    for sid, entry in before.items():
        for kind in KINDS:
            if entry.get(kind):
                holder[kind].setdefault(entry[kind], sid)
    for sid, entry in before.items():
        for kind, was_key in KINDS.items():
            for old in entry.get(was_key) or []:
                holder[kind].setdefault(old, sid)
    now_of = {at: step for step in handed for sid, at in paired.items() if sid == str(step["step"])}
    by_step = {("now", c["step"]): c for c in changes}
    out = list(changes)

    def change_of(sid, entry, step):
        key = ("then", sid) if step is None else ("now", str(step["step"]))
        if key not in by_step:
            by_step[key] = (_gone(test, sid, entry) if step is None else
                            _change(test, key[1], entry, step, "") if entry is not None else
                            {"test": test, "step": key[1], "from": None, "to": label(step), "from_variable": None,
                             "to_variable": step.get("assign"), "why": "a new step"})
            out.append(by_step[key])
        return by_step[key]

    for step in handed:
        sid = str(step["step"])
        at = paired.get(sid)
        for kind, value in (("keyword", label(step)), ("variable", step.get("assign"))):
            had = holder[kind].get(value)
            if had is None or had == at:
                continue
            change_of(sid, before.get(at) if at else None, step).setdefault("took", []).append(
                {"kind": kind, "name": value, "from": had})
            change_of(had, before[had], now_of.get(had)).setdefault("went", []).append(
                {"kind": kind, "name": value, "to": sid})
    for change in out:
        moved = [f"'{t['name']}' was step {t['from']}'s" for t in change.get("took") or []] + \
                [f"step {t['to']} hands '{t['name']}' on now" for t in change.get("went") or []]
        if moved:
            change["why"] = "; ".join([w for w in (change["why"],) if w] + [f"the name moved: {', '.join(moved)}"])
    for sid, entry in before.items():
        if sid not in paired.values() and ("then", sid) not in by_step:
            out.append(_gone(test, sid, entry))
    return out


def _gone(test, sid, entry):
    return {"test": test, "step": sid, "from": entry["keyword"], "to": None, "from_variable": entry.get("variable"),
            "to_variable": None, "why": "no step of the test hands a value on there now"}


def _change(test, sid, old, step, why):
    return {"test": test, "step": sid, "from": old["keyword"], "to": label(step), "from_variable": old.get("variable"),
            "to_variable": step.get("assign"), "why": why}


def _variable_for(wanted, sid, taken):
    """The variable a value a person renamed is kept in: the build's own rule for a read step's variable
    (model_builder.read_variable); None when that name is another value's (the variable stays then - never a
    number)."""

    from model_builder import name_key, read_variable
    numbered = []
    variable = read_variable(wanted, sid, {name_key(t) for t in taken if t}, numbered=numbered)
    return None if numbered else variable


def entries(model, before=None, changes=()):
    """The record's entry for a published model: each handed-on step's words, label and variable, with the labels and
    variables it had before (its earlier entry's - the same step, pairs - and a change's old ones added) and the names
    it took from another step ("took": [{"kind", "name", "from"}], kept while it hands them on: a scenario that takes
    one stops until a person re-links it)."""

    before = before or {}
    handed = handed_steps(model)
    same, changed = pairs(before, handed)
    paired = {**same, **changed}
    now = {c["step"]: c for c in changes if c.get("to") is not None}
    out = {}
    for s in handed:
        sid = str(s["step"])
        old, change = before.get(paired.get(sid)) or {}, now.get(sid) or {}
        names = {"keyword": label(s), "variable": s["assign"]}
        was, was_variables = list(old.get("was") or []), list(old.get("was_variables") or [])
        if change.get("from") and change["from"] != change.get("to"):
            was.append(change["from"])
        if change.get("from_variable") and change["from_variable"] != change.get("to_variable"):
            was_variables.append(change["from_variable"])
        took = [t for t in old.get("took") or [] if isinstance(t, dict) and names.get(t.get("kind")) == t.get("name")]
        took += [t for t in change.get("took") or [] if t not in took]
        out[sid] = {"text": step_text(s), "keyword": names["keyword"], "variable": names["variable"], "was": was,
                    "was_variables": was_variables, **({"took": took} if took else {})}
    return out


def change_line(change):
    """A change as the build report says it: CHANGE_MARK first, whatever the change."""

    moved = change.get("took") or change.get("went")
    stops = ("a scenario that takes the name stops before it runs until a person confirms its Re-link (the portal "
             "lists the scenarios that do after the build)" if moved else
             "a scenario that takes it by the old name stops before it runs - the portal lists the scenarios that do "
             "after the build, each with Re-link")
    head = f"{CHANGE_MARK}{change['test']}: step {change['step']}"
    if change.get("to") is None:
        return (f"{head} no longer hands on a value as '{change['from']}' ({change['why']}): a scenario that takes it "
                f"stops before it runs")
    if change.get("from") is None:
        return f"{head} hands a value on as '{change['to']}' ({change['why']}): {stops}"
    if change["from"] == change["to"]:
        return (f"{head} now keeps its value in {change.get('to_variable')}, no longer in "
                f"{change.get('from_variable')} ({change['why']}): {stops}")
    return (f"{head} now hands its value on as '{change['to']}', no longer as '{change['from']}' ({change['why']}): "
            f"{stops}")


def what_changed(old, new, limit=3):
    """Why a test file was written again, in words: the lines that differ (up to limit), else that it is new."""

    if old is None:
        return "its file was not there"
    lines = [(a, b) for a, b in _changed_pairs(old.splitlines(), new.splitlines())]
    if not lines:
        return "its file changed"
    shown = "; ".join(f"'{(a or '').strip()[:90]}' -> '{(b or '').strip()[:90]}'" for a, b in lines[:limit])
    return f"{len(lines)} line(s) changed: {shown}" + (" ..." if len(lines) > limit else "")


def _changed_pairs(a, b):
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        for k in range(max(len(olds), len(news))):
            yield (olds[k] if k < len(olds) else None), (news[k] if k < len(news) else None)


def renames_of(test_file, stop=None):
    """
    {"keyword": {an earlier label: the label now}, "variable": {an earlier variable: the variable now}, "moved":
    {"keyword": {a name: {"from": the step that handed it on, "to": the step that does now}}, "variable": ...}} of
    the values the test a published test file holds handed on under another name before (its record's "was",
    "was_variables") and of the names that moved from one of its steps to another (its record's "took"), read from
    the names record beside its application (the nearest folder above the file that has one, up to stop). An earlier
    name another value of the test has now is left out, unless it moved there from this value. Empty when none was
    renamed or no record is found.
    """

    out = {"keyword": {}, "variable": {}, "moved": {kind: {} for kind in KINDS}}
    path = Path(test_file).resolve()
    stop = Path(stop).resolve() if stop else None
    for folder in path.parents:
        record_file = folder / NAMES_RECORD
        if record_file.is_file():
            try:
                record = json.loads(record_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return out
            if not isinstance(record, dict):
                return out
            test = (record.get(FILES) or {}).get(path.relative_to(folder).as_posix())
            entry = (record.get(HANDED_ON) or {}).get(test) if test else None
            values = {str(k): e for k, e in (entry or {}).items() if isinstance(e, dict) and e.get("keyword")}
            for kind, was_key in KINDS.items():
                moved = out["moved"][kind]
                for sid, e in values.items():
                    for took in e.get("took") or []:
                        if isinstance(took, dict) and took.get("kind") == kind and took.get("name") == e.get(kind):
                            moved[took["name"]] = {"from": str(took.get("from")), "to": sid}
                now = {e.get(kind) for e in values.values()}
                for sid, e in values.items():
                    for old in e.get(was_key) or []:
                        if e.get(kind) and old != e[kind] and (old not in now or moved.get(old, {}).get("from") == sid):
                            out[kind][old] = e[kind]
            return out
        if folder == stop:
            break
    return out


def values_in(folder):
    """[{"step", "label", "variable", "words", "asked"}]: the values the test hands on as it was published last (its
    generated folder's published model), with the name a person asked for that the next publish gives it."""

    asked_now = asked(folder)
    for path in sorted(Path(folder).glob(PUBLISHED_MODEL.format(suite="*"))):
        try:
            model = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return [{"step": str(s["step"]), "label": label(s), "variable": s["assign"], "words": step_text(s),
                 "asked": asked_now.get(str(s["step"])) if asked_now.get(str(s["step"])) != label(s) else None}
                for s in handed_steps(model)]
    return []


def asked(folder):
    """{step id: label} a person asked the test's values to be handed on under (ask); {} when none."""

    try:
        found = json.loads((Path(folder) / ASKED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


NAME = re.compile(r"[^\W\d_][\w '\-]{0,59}")       # a value's name a person gives: words, a letter first


def ask(folder, step, name):
    """
    A person's new name for the value a step of the test hands on, kept for the next publish of the test (keep:
    asked): the step's label keeps its first word (its action, "Read") and takes the name for the rest. Returns
    {"step", "from", "to"}. KeyError: the step hands no value on; ValueError (plain words): the name is not words,
    is the value's name now, or another value of the test has it.
    """

    values = {v["step"]: v for v in values_in(folder)}
    current = values.get(str(step))
    if current is None:
        raise KeyError(str(step))
    name = " ".join(str(name or "").split())
    if not NAME.fullmatch(name):
        raise ValueError("a value's name is words (a letter first, up to 60 characters)")
    words = current["label"].split()
    to = f"{words[0]} {name}" if len(words) > 1 else name
    if to == (current["asked"] or current["label"]):
        raise ValueError(f"step {step} hands its value on as '{to}' already")
    if any(to.casefold() in {v["label"].casefold(), (v["asked"] or "").casefold()}
           for v in values.values() if v is not current):
        raise ValueError(f"another value of the test is handed on as '{to}': choose another name")
    path = Path(folder) / ASKED
    with file_lock(path):
        record = asked(folder)
        record[str(step)] = to
        write_text(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return {"step": str(step), "from": current["label"], "to": to}
