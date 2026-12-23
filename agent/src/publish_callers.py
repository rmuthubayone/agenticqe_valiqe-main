"""
Caller updates (part of the publish engine, publish_engine.py): a flow's arguments and the other tests' calls of a
method or flow one test's publish changed (NEW-279).

A flow's arguments keep the order they were published in (the names record's "signature"); an argument added later
comes after them, optional, with a default that does what the flow did before (an empty value, a switch off), so a
call written before stays valid (flow_signature). A call another test makes that must change all the same (its
switch is on, a value moved) is brought to the new form in that test's file, line by line, and listed ("Caller
updated: "); one that cannot be safely - its file edited by hand, a value the test does not have - is left alone and
the build says "These tests use <method> and may need an update: ..." (update_calls, update_callers; CALLERS).
publish_engine.py re-exports these names.
"""

import re
from pathlib import Path

import handed_on
import method_merge
from publish_paths import inside, step_comment
from publish_record import edited_methods, load_names_record, read_manifest, text_or_none

def flow_signature(flow, known, renamed=None):
    """
    The flow's arguments in the order its methods take them (flow["order"]) and how many come first without a
    default (flow["required"]): the order published before (known: the names record's entry, its "signature", else
    its params then flags; renamed: {a switch's published name: its name now} - one a renamed method names, NEW-302),
    then the arguments added since - params, then switches. From the first switch or the first value not every test
    of the flow gives, an argument has a default that keeps what the flow did before (empty, off): a call written
    before stays valid, so its test is not written again (NEW-279).
    """

    params, flags = list(flow["params"]), list(flow["flags"])
    entries = {e.lower(): e for e in params + flags}
    before = (known or {}).get("signature") or list((known or {}).get("params") or []) + list(
        (known or {}).get("flags") or [])
    before = [(renamed or {}).get(e, e) for e in before]
    order = [entries[str(e).lower()] for e in before if str(e).lower() in entries]
    order += [e for e in params + flags if e not in order]
    given = [{p.lower() for p in variant.get("params") or []} for variant in flow["variants"].values()]
    required = 0
    for entry in order:
        if entry in flags or not all(entry.lower() in g for g in given):
            break
        required += 1
    flow["order"], flow["required"] = order, required
    return flow


# What the build report's lines about other tests' calls start with (the review tells them apart by it, as
# method_merge.MARKS): a call brought to a changed method's new form, and the tests that may need a look.
CALLERS = {"updated": "Caller updated: ", "look": "These tests use "}


def changed_members(root, base, writer, own, page_classes, texts):
    """{(page, name)}: the methods and flows of one test's publish whose text this publish changes in a page file
    other tests' files may call - a new one has no other caller yet."""

    out = set()
    for page, names in own.items():
        path = Path(base) / writer.page_path(page_classes[page])
        spec = method_merge.spec_for(path.name)
        now, before = texts.get(path), text_or_none(path)
        if spec is None or now is None or before is None:
            continue
        now, before = method_merge.record(now, spec), method_merge.record(before, spec)
        if not now or not before:
            continue
        for name in names:
            member = writer.member_name(page_classes[page], name)
            if member in before["methods"] and now["methods"].get(member) != before["methods"][member]:
                out.add((page, name))
    return out


def update_calls(text, calls, members, pattern_of, comment="", former=None):
    """
    A test file's calls of changed methods (members: {(page, name)}) brought to the form this build writes (calls:
    the writer's record of the test's calls - each line and the shorter forms that do the same). A line already in
    one of those forms stays as it is. former: {(page, name): (the pattern of the name a renamed method had, that
    name) (NEW-295)} - its calls are found by that name and written with the new one, the step's label (the method's
    name) with them. Returns (the text, [(page, name) updated],
    [((page, name), why)] for a call that cannot be brought safely: not found where expected, a value the file does
    not have, another step line).
    """

    lines, updated, problems, wanted = text.split("\n"), [], [], {}
    for call in calls:
        if (call["page"], call["name"]) in members:
            wanted.setdefault((call["page"], call["name"]), []).append(call)
    mark = comment.strip()
    for key, records in wanted.items():
        pattern = pattern_of(*key)
        finder, old = (former or {}).get(key, (pattern, None))
        found = [i for i, line in enumerate(lines) if finder.search(line)
                 and not (mark and line.strip().startswith(mark))]
        if len(found) != len(records):
            problems.append((key, "its calls of it are not the ones the build writes"))
            continue
        for i, record in zip(found, records):
            if lines[i].strip() in {form.strip() for form in record["forms"]}:
                continue
            others = "\n".join(lines[:i] + lines[i + 1:])
            missing = [v for v in record["values"]
                       if not re.search(r"(?<![\w$])" + re.escape(v) + r"(?![\w$])", others)]
            head, want = finder.split(lines[i].strip())[0], pattern.split(record["line"].strip())[0]
            # the step's label: the method's name, old or new, on either line - a label kept (a value handed on under
            # it) is the same on both (NEW-300); the longer name first, so neither is read as a piece of the other
            for name in sorted({old, key[1]} if old else (), key=len, reverse=True):
                head, want = head.replace(name, "\0"), want.replace(name, "\0")
            if missing:
                problems.append((key, f"it has no value for {', '.join(missing)}"))
            elif head != want:
                problems.append((key, "its step line is not the one the build writes"))
            else:
                lines[i] = lines[i][:len(lines[i]) - len(lines[i].lstrip())] + record["line"].strip()
                updated.append(key)
    return "\n".join(lines), sorted(set(updated)), problems


def update_callers(root, base, writer, library, test, own, page_classes, texts, target, render):
    """
    One test's publish (NEW-279): each other test whose file calls a method or flow this publish changed has those
    calls brought to the new form (update_calls) - only those lines; a call the new form leaves valid (an argument
    added with a default) stays as it is. A file edited by hand, or a call that cannot be brought safely, is left
    alone and said. The build report's lines (CALLERS); the files to write go into texts.

    A method renamed (Page.former_methods, NEW-295) is changed for every caller: its calls are found by the old name
    (update_calls, former). In a publish of every test (own None) each file is written from this build already: only
    a file edited by hand that calls the old name is said.
    """

    former, was = {}, {}
    for page, page_obj in library.pages.items():
        members = writer.former_members(page_classes[page], page_obj) if page in page_classes else {}
        for old, new in page_obj.former_methods().items():
            if old in members:
                former[(page, new)] = (writer.callee_pattern(page_classes[page], members[old]), old)
                was[(page, new)] = members[old]
    changed = set(former) | (changed_members(root, base, writer, own, page_classes, texts) if own is not None
                             else set())
    if not changed:
        return []
    comment = step_comment(target)

    def pattern_of(page, name):
        return writer.callee_pattern(page_classes[page], writer.member_name(page_classes[page], name))

    def shown(key):
        member = writer.member_name(page_classes[key[0]], key[1])
        return f"{page_classes[key[0]]}.{was[key]} (now {member})" if key in was else f"{page_classes[key[0]]}.{member}"

    lines, look = [], {}
    recorded, methods = read_manifest(root)
    built = {t["name"] for t in library.tests}
    for t in library.tests:
        if t["name"] == test or not any((c["page"], c["name"]) in changed for s in t["steps"] for c in s["calls"]):
            continue
        path = Path(base) / writer.test_path(t["name"])
        before = text_or_none(path)
        if before is None:
            continue
        render(t)
        text, updated, problems = update_calls(before, writer.calls, changed, pattern_of, comment, former)
        relative = path.relative_to(root).as_posix()
        edited = relative not in recorded or edited_methods(root, relative, recorded, methods, outside=True)
        if own is None:                         # written whole from this build: only an edited file to say
            problems = [(key, "its file was edited by hand") for key in sorted(former)
                        if edited and former[key][0].search(before)]
            updated = []
        if updated and edited:
            problems += [(key, "its file was edited by hand") for key in updated]
            updated = []
        if problems:
            text = before                       # a file with a call that cannot be brought is left whole
            problems += [(key, "left as it is with its other calls") for key in updated]
            updated = []
        for key, why in problems:
            look.setdefault(shown(key), []).append(f"{t['name']} ({why})")
        if updated:
            texts[path] = text
            lines.append(f"{CALLERS['updated']}{t['name']}: {relative}: its calls of "
                         f"{', '.join(shown(k) for k in updated)} take the new form")
    # A test the application holds whose model this publish did not read: its calls are not known, only seen.
    for relative, owner in sorted((load_names_record(root).get(handed_on.FILES) or {}).items()):
        path = Path(root) / relative
        if owner in built or owner == test or not inside(Path(base), path) \
                or path.suffix != Path(writer.test_path(owner)).suffix:
            continue
        text = text_or_none(path) or ""
        for key in sorted(changed):
            if (former[key][0] if key in former else pattern_of(*key)).search(text):
                look.setdefault(shown(key), []).append(f"{owner} (built from a model this publish did not read)")
    for member, tests in sorted(look.items()):
        lines.append(f"{CALLERS['look']}{member} and may need an update: {'; '.join(dict.fromkeys(tests))}")
    return lines
