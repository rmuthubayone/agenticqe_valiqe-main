"""
Regenerating a script file without discarding what a person changed in it (DEC-25) - the one piece the UI publish
(publish_engine.write_files) and the API test generator (through the same write_files) share.

A file is read as methods and what lies between them. A method is whatever each framework's map says it is
(framework_maps/*.json, the "method" block): where it starts ("start": regexes with a group "name"), how its body
ends ("body": "indent" - the lines indented further, Python and Robot - or "braces" - until the braces close,
TypeScript and JavaScript), "before" (the first line of the lines directly above a start that belong to it:
decorators), "section" and "sections" (a file with sections, Robot: only the named sections hold methods),
"suffixes" (the files the block reads) and "lex" (how the text is read, so a brace or an indent inside a string, a
comment or a regex does not count: "line_comment", "block_comment", "quotes", "multiline" quotes, "triple" quotes,
"regex" literals, "brackets": a line inside open brackets continues the statement). Nothing here names a framework.

The publish records, beside each file's digest (in .generated.json), a digest of every method and of every stretch
between methods as it last wrote them. The next publish compares the person's file with that record:
 - a method the person changed is kept exactly as written; every other method is written from the new generation;
 - a method the person added is kept; a kept method the new generation no longer has stays and is flagged;
 - a method the person renamed is kept and the generated one is written under its old name too (generated steps
   still call it); a method the person deleted is written again;
 - lines outside any method (imports, header, closing braces) are kept when the person changed them; when the new
   generation changed the same lines too, the person's are kept and it is flagged for a person to settle.
A change of indentation, trailing spaces or blank lines only is not an edit (line_text.norm_line); a change inside a
line is. A file that cannot be read this way (braces that do not close, a method name twice), or a merge whose result
does not read back as the methods expected, is not merged: the caller keeps its whole-file rule and says why.
"""

import hashlib
import json
import re
from pathlib import Path

from line_text import norm_lines

MAPS_DIR = Path(__file__).resolve().parent / "framework_maps"
TAIL = "\x00end"      # the key of the lines after the last method (closing braces)
KEY = "//methods"          # where the record sits in .generated.json: {file: {"methods": {name: digest}, "outside": {key: digest}}}


def _digest(lines):
    return hashlib.sha256("\n".join(norm_lines(lines)).encode("utf-8")).hexdigest()


_EMPTY = _digest([])


def specs():
    """{suffix: the "method" block of the map that reads it}, from every framework map."""

    found = {}
    for path in sorted(MAPS_DIR.glob("*.json")):
        try:
            block = json.loads(path.read_text(encoding="utf-8")).get("method")
        except (OSError, ValueError):
            continue
        if isinstance(block, dict):
            for suffix in block.get("suffixes") or []:
                found.setdefault(suffix, block)
    return found


_SPECS = None


def spec_for(relative):
    """The method block for a file (by its suffix), or None: a file this does not read keeps the whole-file rule."""

    global _SPECS
    if _SPECS is None:
        _SPECS = specs()
    return _SPECS.get(Path(str(relative)).suffix)


def _indent(line):
    return len(line) - len(line.lstrip())


_BEFORE_REGEX = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORDS = ("return", "typeof", "case", "in", "of", "yield", "void", "delete")


def _regex_end(line, i):
    """The index after a regex literal that starts at line[i] (a slash), or None."""

    j, in_class = i + 1, False
    while j < len(line):
        c = line[j]
        if c == "\\":
            j += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            return j + 1
        j += 1
    return None


def _scan(lines, lex, comments=None):
    """
    Read the lines as the language does: per line (starts_open, delta, opened) - starts_open: the line begins inside
    a string, a comment or open brackets (so it is not the start of anything); delta: the braces it opens less those
    it closes, outside strings, comments and regex literals; opened: it opens one. comments: a list that gets
    (line index, from, to) of every comment's text on each line (code_only).
    """

    if not lex:
        return [(False, 0, False)] * len(lines)
    line_comment = lex.get("line_comment") or ""
    block = lex.get("block_comment") or []
    quotes = set(lex.get("quotes") or [])
    multiline = set(lex.get("multiline") or [])
    triple, regex, brackets = lex.get("triple"), lex.get("regex"), lex.get("brackets")
    state, depth, out = None, 0, []
    for number, line in enumerate(lines):
        starts_open = state is not None or bool(brackets and depth > 0)
        delta, opened, i, prev = 0, False, 0, ""
        began = 0                                                 # where this line's comment text starts
        while i < len(line):
            c = line[i]
            if state is None:
                if line_comment and line.startswith(line_comment, i):
                    if comments is not None:
                        comments.append((number, i, len(line)))
                    break
                if block and line.startswith(block[0], i):
                    state, i, began = "block", i + len(block[0]), i
                    continue
                if triple and c in quotes and line.startswith(c * 3, i):
                    state, i = c * 3, i + 3
                    continue
                if c in quotes:
                    state, i = c, i + 1
                    continue
                if regex and c == "/":
                    word = re.search(r"(\w+)\s*$", line[:i])
                    if prev == "" or prev in _BEFORE_REGEX or (word and word.group(1) in _REGEX_WORDS):
                        end = _regex_end(line, i)
                        if end:
                            i, prev = end, '"'
                            continue
                if c == "{":
                    delta, opened = delta + 1, True
                elif c == "}":
                    delta -= 1
                if brackets:
                    depth += 1 if c in "([{" else -1 if c in ")]}" else 0
                if not c.isspace():
                    prev = c
                i += 1
            elif state == "block":
                at = line.find(block[1], i)
                if at < 0:
                    break
                if comments is not None:
                    comments.append((number, began, at + len(block[1])))
                state, i, prev, began = None, at + len(block[1]), "", 0
            elif c == "\\" and len(state) == 1:
                i += 2
            elif line.startswith(state, i):
                i, state, prev = i + len(state), None, '"'
            else:
                i += 1
        if state == "block" and comments is not None:
            comments.append((number, began, len(line)))           # a comment still open: this line's part of it
        if state is not None and state != "block" and len(state) == 1 and state not in multiline:
            state = None                                          # an unfinished one-line string ends with its line
        out.append((starts_open, delta, opened))
    return out


def code_only(text, lex):
    """The text with its comments blanked at their places (same length, same lines), read as the framework map's
    "lex" says (its line and block comments; a comment mark inside a string or a regex literal is none); the text as
    it is when the map has no lex. What a file does, not what its comments say."""

    if not lex:
        return text
    lines, found = str(text or "").split("\n"), []
    _scan(lines, lex, found)
    for number, a, b in found:
        lines[number] = lines[number][:a] + "".join(c if c == "\r" else " " for c in lines[number][a:b]) + lines[number][b:]
    return "\n".join(lines)


def _method_end(lines, start, spec, info):
    """The index after the method that starts at lines[start], or None when it never closes."""

    if spec.get("body") == "braces":
        depth, opened = 0, False
        for i in range(start, len(lines)):
            depth += info[i][1]
            opened = opened or info[i][2]
            if opened and depth <= 0:
                return i + 1
        return None
    base = _indent(lines[start])
    end = start + 1
    for i in range(start + 1, len(lines)):
        if not lines[i].strip():
            continue
        if info[i][0]:
            end = i + 1                                           # inside a string or brackets: still the method
            continue
        if _indent(lines[i]) <= base:
            break
        end = i + 1
    return end


def parse(text, spec):
    """
    The file as {"order": [names], "methods": {name: [lines]}, "gaps": {key: [lines]}}: the lines before a method
    (blank lines, comments) are its gap, keyed by its name; those before the first method are the header (key ""), those
    after the last are the tail (TAIL). A closing brace never moves when methods are added or removed. None when the
    file cannot be read this way.
    """

    lines = text.split("\n")
    starts = [re.compile(p) for p in spec.get("start") or []]
    section = re.compile(spec["section"]) if spec.get("section") else None
    wanted = {s.lower() for s in spec.get("sections") or []}
    before = re.compile(spec["before"]) if spec.get("before") else None
    if not starts:
        return None
    info = _scan(lines, spec.get("lex"))
    order, methods, gaps, gap = [], {}, {}, []
    inside_section = section is None
    method_indent = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if section is not None:
            found = section.match(line)
            if found:
                inside_section = (found.groupdict().get("section") or "").strip().lower() in wanted
        name = None
        if inside_section and line.strip() and not info[i][0] \
                and (spec.get("body") == "braces" or method_indent is None or _indent(line) <= method_indent):
            for rx in starts:
                found = rx.match(line)
                if found:
                    name = found.group("name").strip()
                    break
        if name is None:
            gap.append(line)
            i += 1
            continue
        end = _method_end(lines, i, spec, info)
        if end is None or name in methods:
            return None
        method_indent = _indent(line) if method_indent is None else min(method_indent, _indent(line))
        body = lines[i:end]
        if before is not None:                                   # decorators directly above: part of the method
            j = len(gap)
            while j > 0 and gap[j - 1].strip() and _indent(gap[j - 1]) >= _indent(line):
                j -= 1
            first = next((k for k in range(j, len(gap)) if before.match(gap[k])), None)
            if first is not None:
                body, gap = gap[first:] + body, gap[:first]
        while body and not body[-1].strip():                     # blank lines after a method belong between methods
            end -= 1
            body = body[:-1]
        gaps[name if order else ""] = gap
        order.append(name)
        methods[name] = body
        gap, i = [], end
    gaps[TAIL if order else ""] = gap
    gaps.setdefault("", [])
    return {"order": order, "methods": methods, "gaps": gaps}


def balance(text, spec):
    """The braces a text leaves open (0: balanced); None for a map that does not count braces."""

    if spec.get("body") != "braces":
        return None
    return sum(d for _, d, _ in _scan(text.split("\n"), spec.get("lex")))


def record(text, spec):
    """What the publish records of a text it wrote: {"methods": {name: digest}, "outside": {key: digest}}, or None."""

    parsed = parse(text, spec)
    if parsed is None:
        return None
    return {"methods": {n: _digest(parsed["methods"][n]) for n in parsed["order"]},
            "outside": {k: _digest(v) for k, v in parsed["gaps"].items()}}


def edited(current, spec, recorded):
    """
    The names of the methods in current that a person changed since the record (recorded: record()'s), as a set; an
    empty set for a file with no record or that cannot be read. A method with no record is the person's own: edited.
    """

    parsed = parse(current, spec)
    if parsed is None or not recorded:
        return set()
    known = recorded.get("methods") or {}
    return {n for n in parsed["order"] if known.get(n) != _digest(parsed["methods"][n])}


def edited_outside(current, spec, recorded):
    """Whether lines outside the methods of current (imports, constructor, closing lines) differ from the record."""

    parsed = parse(current, spec)
    if parsed is None or not recorded:
        return False
    known = recorded.get("outside") or {}
    return any(_digest(v) != known.get(k, _EMPTY) for k, v in parsed["gaps"].items())


def _shape(lines, name):
    """A method's lines without its own name: two methods alike but for the name (a rename) have the same shape."""

    return [line.replace(name, "") for line in norm_lines(lines)[1:]]


def _place(order, names, name):
    """Where a method of names (a file's order) goes in order: right after the nearest method before it that is there."""

    for before in reversed(names[:names.index(name)]):
        if before in order:
            return order.index(before) + 1
    return 0


def _without(parsed, names):
    """The file's lines in order without the named methods (their gaps with them)."""

    lines = list(parsed["gaps"].get("", []))
    for position, name in enumerate(parsed["order"]):
        if name in names:
            continue
        if position:
            lines += parsed["gaps"].get(name, [])
        lines += parsed["methods"][name]
    return lines + parsed["gaps"].get(TAIL, [])


def merge(generated, current, spec, recorded):
    """
    The new generation (generated) with the person's changes in current kept, as a dict: "text" (the file to write),
    "kept" (methods kept as the person wrote them), "updated" (methods written again whose text changed), "added"
    (methods written that the file did not have), "added_by_person" (methods only the person has, kept), "removed"
    (kept methods the new generation no longer has - flagged), "renamed" ([(was, now)]: a method the person renamed -
    both are kept, generated steps still call the old name), "restored" (methods the person deleted, written again),
    "outside" (whether lines outside the methods were changed by the person: kept), "clashes" (what the person must
    settle: a stretch outside the methods both changed - the person's kept - a method name both wrote, a new method
    that may need an import the person's header lacks), "record" (what to record) and "learn_view" (the person's file
    as the learning store should see it: without the generated copies of renamed methods). None when the file cannot
    be merged this way (the caller keeps its whole-file rule); {"problem": why} when the merged text would not read
    back as the methods expected.
    """

    new, old, last = parse(generated, spec), parse(current, spec), recorded
    if new is None or old is None or not last:
        return None
    known, known_gaps = last.get("methods") or {}, last.get("outside") or {}
    out = {"kept": [], "updated": [], "added": [], "added_by_person": [], "removed": [], "clashes": [], "outside": False,
           "renamed": [], "restored": []}

    keep, name_clash = {}, []                                    # name -> the person's lines, for a kept method
    for name in old["order"]:
        mine = old["methods"][name]
        if name in new["methods"]:
            if _digest(mine) == _digest(new["methods"][name]):
                continue                                         # the same either way
            if name in known and known[name] == _digest(mine):
                continue                                         # not changed by the person: regenerated
            keep[name] = mine
            (out["kept"] if name in known else name_clash).append(name)
        elif name in known and known[name] == _digest(mine):
            continue                                             # not changed and no longer generated: dropped
        else:
            keep[name] = mine
            (out["removed"] if name in known else out["added_by_person"]).append(name)
    # A method the person renamed: one of their own with the body of a generated one they no longer have (the name
    # aside), or the pairing the last merge recorded. Both are kept: generated steps still call the old name.
    pairs = {}
    for was, now in (last.get("renames") or {}).items():
        if now in old["methods"] and was in new["methods"]:
            pairs[was] = now
    for name in [n for n in new["order"] if n in known and n not in old["methods"] and n not in pairs]:
        same = [y for y in out["added_by_person"] if y not in pairs.values()
                and _shape(new["methods"][name], name) == _shape(old["methods"][y], y)]
        if len(same) == 1:
            pairs[name] = same[0]
    out["renamed"] = sorted(pairs.items())
    out["restored"] = [n for n in new["order"] if n in known and n not in old["methods"] and n not in pairs]
    out["clashes"] += [f"method {n}: you wrote one with the name of a new generated one; yours is kept" for n in name_clash]

    order = list(new["order"])
    for name in old["order"]:                                    # kept methods the generation lacks, after their predecessor
        if name not in order and name in keep:
            order.insert(_place(order, old["order"], name), name)
    ghosts = {}                                                  # dropped methods whose gap the person changed
    for name in old["order"]:
        if name not in order and _digest(old["gaps"].get(name, [])) != known_gaps.get(name, _EMPTY):
            ghosts[name] = _place(order, old["order"], name)

    def gap_of(key):
        mine, theirs = old["gaps"].get(key), new["gaps"].get(key)
        was = known_gaps.get(key, _EMPTY)
        mine_d = _digest(mine or [])
        theirs_d = _digest(theirs or [])
        if mine_d == was:
            return theirs if theirs is not None else (mine if mine is not None else [""])
        out["outside"] = True
        if theirs_d != was and theirs_d != mine_d:
            what = "before the first method" if key == "" else "at the end" if key == TAIL else f"before {key}"
            out["clashes"].append(f"lines outside the methods {what}: the new generation changed them too; yours are kept")
        return mine if mine is not None else []

    header_kept = _digest(old["gaps"].get("", [])) != known_gaps.get("", _EMPTY)
    lines = list(gap_of(""))
    for position, name in enumerate(order):
        for ghost, place in ghosts.items():
            if place == position:
                lines += old["gaps"].get(ghost, [])
        if position:
            lines += gap_of(name)
        if name in keep:
            lines += keep[name]
        else:
            body = new["methods"][name]
            lines += body
            if name not in old["methods"]:
                if name not in out["restored"] and name not in pairs:
                    out["added"].append(name)
            elif _digest(old["methods"][name]) != _digest(body):
                out["updated"].append(name)
    for ghost, place in ghosts.items():
        if place >= len(order):
            lines += old["gaps"].get(ghost, [])
    lines += gap_of(TAIL)
    if header_kept and out["added"]:
        out["clashes"].append("a new method may need an import your header does not have")

    text = "\n".join(lines)
    problem = _check(text, order, keep, new, spec, generated)
    if problem:
        return {"problem": problem}
    out["text"] = text
    out["record"] = record(generated, spec) or {"methods": {}, "outside": {}}
    for name in out["removed"]:
        out["record"]["methods"][name] = known[name]
    if pairs:
        out["record"]["renames"] = dict(pairs)
    copies = {was for was in pairs if was in old["methods"]}     # the generated copies the last merge wrote
    out["learn_view"] = "\n".join(_without(old, copies)) if copies else current
    return out


def _lead(gap, spec):
    """(the gap's own lines, its lead): the comment lines right above a method (its doc comment) belong to that
    method and move with it. Told by the map's "lex" comment marks; a map without them has no leads."""

    lex = spec.get("lex") or {}
    marks = tuple(m for m in [lex.get("line_comment")] + list(lex.get("block_comment") or [])[:1] if m)
    marks += ("*",) if lex.get("block_comment") else ()
    i = len(gap)
    while marks and i > 0 and gap[i - 1].strip() and gap[i - 1].strip().startswith(marks):
        i -= 1
    return gap[:i], gap[i:]


def _units(parsed, spec):
    """The parsed file as (header, {name: (the lines before it, its lead, its lines)}, tail)."""

    units, header = {}, parsed["gaps"].get("", [])
    for position, name in enumerate(parsed["order"]):
        own, lead = _lead(header if position == 0 else parsed["gaps"].get(name, []), spec)
        if position == 0:
            header, own = own, []
        units[name] = (own, lead, parsed["methods"][name])
    return header, units, parsed["gaps"].get(TAIL, [])


def merge_only(generated, current, spec, recorded, only, discard=False, drop=()):
    """
    One test's publish into a file other tests share (NEW-279): only the methods named (only) come from the generation;
    every other method of current stays exactly as it is, in its place, with the lines around it and its record (a
    person's edit there stays theirs), and a generated method not named is never added. The generation this publish
    stands for ("generation" in the result) is current with the named methods written in - a new one right after its
    predecessor, with its doc comment - and merge() merges it as any build's, so a person's edit, rename or deletion of
    a named method is kept and said the same way (one merge rule). current None: a new file of the named methods
    alone. Returns merge()'s dict with "generation", None when a text cannot be read as methods, or {"problem": why}.
    The lines before the first method (the header: its "Tests:" note, the imports) are the generation's, a person's
    edit there kept as merge() keeps it (NEW-287). drop: methods of the publisher's the generation no longer has that
    this publish withdraws (only the built test's earlier build used them): gone as merge() drops any, one edited by
    hand kept and said.
    """

    new = parse(generated, spec)
    old = parse(current, spec) if current is not None else {"order": [], "methods": {}, "gaps": {}}
    if new is None or old is None:
        return None
    last = recorded or {}
    known, known_gaps = last.get("methods") or {}, last.get("outside") or {}
    new_header, new_units, new_tail = _units(new, spec)
    old_header, old_units, old_tail = _units(old, spec) if current is not None else (new_header, {}, new_tail)
    owned = [n for n in new["order"] if n in set(only)]
    gone = {n for n in drop if n in known and n in old["methods"] and n not in new["methods"]}
    # The publisher's methods of current (a person's own method stays out: merge keeps it as theirs, renames told).
    order = [n for n in old["order"] if (n in known and n not in gone) or n in owned]
    for name in owned:
        if name not in order:
            order.insert(_place(order, new["order"], name), name)
    separator = next((u[0] for u in list(new_units.values())[1:] + list(old_units.values())[1:] if u[0]), [""])
    lines = list(new_header)
    for position, name in enumerate(order):
        if name in owned:                                        # as generated: merge keeps a person's change to it
            gap, lead, body = new_units[name][0] or separator, new_units[name][1], new["methods"][name]
        else:
            gap, lead, body = old_units[name]
        if position == 0:
            gap = []
        elif old["order"] and name == old["order"][0]:
            gap = separator                                      # current's first method, now after another
        lines += gap + lead + body
    generation = "\n".join(lines + old_tail)
    if current is None:
        out = {"kept": [], "updated": [], "added": owned, "added_by_person": [], "removed": [], "clashes": [],
               "outside": False, "renamed": [], "restored": [], "text": generation,
               "record": record(generation, spec) or {"methods": {}, "outside": {}}, "learn_view": ""}
        return {**out, "generation": generation}
    # Read against: what this publish does not write counts as unchanged (so it is written as it is, unflagged); a
    # named method as recorded (a person's edit kept) unless discard.
    this = parse(generation, spec)
    if this is None:
        return {"problem": "the file with this test's methods written in could not be read back as methods"}
    mine = record(current, spec) or {"methods": {}, "outside": {}}
    against = {"methods": {n: (mine["methods"].get(n) if (n not in owned or discard) else known.get(n))
                           for n in this["order"] if n in known or (discard and n in mine["methods"])},
               "outside": dict(known_gaps)}
    against["methods"] = {n: d for n, d in against["methods"].items() if d is not None}
    against["methods"].update({n: known[n] for n in gone})
    for key, gap in this["gaps"].items():
        if key in old["gaps"] and _digest(old["gaps"][key]) == _digest(gap):
            against["outside"][key] = _digest(gap)
    if last.get("renames"):
        against["renames"] = dict(last["renames"])
    out = merge(generation, current, spec, against)
    if out is None or out.get("problem"):
        return out
    # The record: every method not written now, and every stretch left as it was, keeps the record it had.
    result = parse(out["text"], spec)
    methods = out["record"]["methods"]
    for name in list(methods):
        if name not in owned:
            if name in known:
                methods[name] = known[name]
            else:
                methods.pop(name)
    outside = out["record"]["outside"]
    for key, gap in (result or {"gaps": {}})["gaps"].items():
        if key in old["gaps"] and _digest(old["gaps"][key]) == _digest(gap):
            if key in known_gaps:
                outside[key] = known_gaps[key]
            else:
                outside.pop(key, None)
    return {**out, "generation": generation}


def _check(text, order, keep, new, spec, generated):
    """Why the merged text is not safe to write, or None: it must read back as the methods expected, each as
    intended, and leave the braces as balanced as the generation does."""

    again = parse(text, spec)
    if again is None:
        return "the merged file could not be read back as methods"
    if again["order"] != order:
        return "the merged file does not hold the methods expected, in order"
    for name in order:
        want = keep.get(name) or new["methods"][name]
        if _digest(again["methods"][name]) != _digest(want):
            return f"the merged method {name} is not as intended"
    if balance(text, spec) != balance(generated, spec):
        return "the merged file leaves braces open or closed that the generated one does not"
    return None


# What every report line of a merge starts with, by what it says: the build review tells the lines apart by it
# (qeip/ingest: classify_warning, method_edits), never by their words, so a new wording is never missed.
MARKS = {"kept": "Method kept: ", "updated": "Method updated: ", "new": "Method new: ",
         "added": "Method added by you: ", "renamed": "Method renamed: ", "restored": "Method restored: ",
         "outside": "Lines outside the methods kept: ", "gone": "Method no longer generated: ",
         "clash": "Your edit clashes: "}
MAX_NAMES = 40


def _names(names):
    return ", ".join(names[:MAX_NAMES]) + (f", and {len(names) - MAX_NAMES} more" if len(names) > MAX_NAMES else "")


def describe(relative, result):
    """The file's per-method report lines, in plain words: [str]."""

    said = []
    if result["kept"]:
        said.append(f"{MARKS['kept']}{relative}: kept as you edited them: {_names(result['kept'])}")
    if result["updated"]:
        said.append(f"{MARKS['updated']}{relative}: updated: {_names(result['updated'])}")
    if result["added"]:
        said.append(f"{MARKS['new']}{relative}: new: {_names(result['added'])}")
    if result["added_by_person"]:
        said.append(f"{MARKS['added']}{relative}: kept, added by you: {_names(result['added_by_person'])}")
    for was, now in result["renamed"]:
        said.append(f"{MARKS['renamed']}{relative}: {now} is your rename of {was}: both are kept, because generated steps still call {was}")
    for name in result["restored"]:
        said.append(f"{MARKS['restored']}{relative}: {name} was removed by you and is written again")
    if result["outside"]:
        said.append(f"{MARKS['outside']}{relative}: your changes outside the methods (imports, header, closing lines) are kept")
    for name in result["removed"]:
        said.append(f"{MARKS['gone']}{relative}: {name} is no longer generated; your edited version is kept - delete it if it is not needed")
    said += [f"{MARKS['clash']}{relative}: {c}" for c in result["clashes"]]
    return said
