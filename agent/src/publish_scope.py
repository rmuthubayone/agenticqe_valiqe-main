"""
One test's publish (part of the publish engine, publish_engine.py; NEW-279): what a build of one test writes in the
files the tests share - only the methods, flows and locators that test calls (own_members, own_locators), the page
classes the files that name every page name (present_classes), and the only earlier files it may remove
(own_files). In a page file the other methods stay as they are: publish_writes writes the test's own alone
(method_merge.merge_only). publish_engine.py re-exports these names.
"""

import json
import re
from pathlib import Path

import handed_on
import method_merge
import test_model as m
from publish_record import edited_methods, listed_files, load_names_record, read_manifest, text_or_none

def own_members(library, test):
    """{page: the names of the methods and flows the test calls there}: what one test's publish writes in the page
    files the tests share (NEW-279) - a method another test calls too is the same body, so the same text."""

    out = {}
    for name, page in library.pages.items():
        names = {n for n, meth in page.methods.items() if test in meth["tests"]} | \
            {n for n, flow in page.flows.items() if test in flow["tests"]}
        if names:
            out[name] = names
    return out


def locator_users(page, names):
    """The methods of a page (publish_engine.Page) whose body acts on one of the locators named, and its flows that
    call one of the methods named: the files that use a renamed locator (NEW-291) or a renamed method (NEW-295) are
    the page files of these."""

    names = set(names)
    return {n for n, method in page.methods.items() if names & set(m.locators_in(method["ops"]))} | \
        {n for n, flow in page.flows.items() if names & {call["method"] for call in flow["calls"]}}


def withdrawn_entries(root, page_class, gone, locator_file, path, whole=False):
    """
    A page's locator file without the published entries no method of this build uses (gone: {published name: the
    word name it gave way to (NEW-291), or None: only the built test's earlier build used it (NEW-287)}; whole: the
    file is written whole from this build, so every entry of the file as it is that this build does not write is
    gone too (NEW-296)) - unless a method edited by hand in one of the page's files still uses it: that entry stays
    (from the file as it is, path), and the method is listed. Returns the build report's lines.
    """

    import framework_publisher as fp
    try:
        current = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        current = None
    entries = [(fp.camel(old), old, new) for old, new in gone.items()]
    if whole and isinstance(current, dict):
        named = {key for key, _, _ in entries}
        entries += [(key, key, None) for key in current if key != "$page" and key not in locator_file
                    and key not in named]
    lines, recorded = [], None
    for key, old, new in entries:
        if new:
            lines.append(f"Locator renamed: {page_class}: {key} -> {fp.camel(new)} (a counter an older build gave; "
                         f"the methods that use it are written with the new name)")
        if recorded is None:
            recorded, methods = read_manifest(root)
        users = []
        pattern = re.compile(r"(?<![\w$])(?:" + re.escape(key) + "|" + re.escape(old) + r")(?![\w$])")
        for relative in sorted(recorded):
            spec = method_merge.spec_for(relative)
            text = text_or_none(Path(root) / relative) if spec else None
            if not text or page_class not in text:
                continue
            edited = edited_methods(root, relative, recorded, methods) - {None}
            parsed = method_merge.parse(text, spec) if edited else None
            users += [f"{relative}: {n}" for n in sorted(edited) if parsed and n in parsed["methods"]
                      and pattern.search("\n".join(parsed["methods"][n]))]
        if users and isinstance(current, dict) and key in current:
            locator_file[key] = current[key]
            lines.append(f"These methods were edited by hand and use locator {key}, kept"
                         f"{f' beside {fp.camel(new)}' if new else ''} and may need an update: {'; '.join(users)}")
        elif not new or key != fp.camel(new):
            locator_file.pop(key, None)
    return lines


def unwritten_locator_files(root, texts, withdraw, own):
    """
    The locator files this publish no longer writes - of a page no model has now (a publish of every test, own None)
    or a page withdrawn by one test's publish (withdraw: None) - by withdrawn_entries' one rule (NEW-296): the
    entries a method edited by hand still uses stay, the file written with those alone (into texts, no longer
    withdrawn), and the method is listed; a file no such method uses goes as before. Returns the build report's lines.
    """

    from learning_store import LOCATORS_SUFFIX
    lines = []
    for relative in sorted(read_manifest(root)[0]):
        path = Path(root) / relative
        if not relative.endswith(LOCATORS_SUFFIX) or path in texts or not path.exists() or (
                own is not None and (path not in withdraw or withdraw[path] is not None)):
            continue
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        kept = {"$page": current.get("$page", {})} if isinstance(current, dict) else None
        if kept is None:
            continue
        lines += withdrawn_entries(root, path.name[:-len(LOCATORS_SUFFIX)], {}, kept, path, whole=True)
        if len(kept) > 1:
            texts[path] = json.dumps(kept, indent=2, ensure_ascii=False) + "\n"
            withdraw.pop(path, None)
    return lines


def earlier_only(library, earlier, test):
    """
    What only the built test's earlier build had (NEW-287): the library of the models read with that test's last
    published model (earlier) set against this build's (library) - ({page: the names of its methods and flows no
    test has now}, {the pages no test has now}). One test's publish withdraws them.
    """

    members, pages = {}, set()
    for name, page in earlier.pages.items():
        now = library.pages.get(name)
        if now is None:
            if page.tests <= {test}:
                pages.add(name)
            continue
        gone = {n for n, member in list(page.methods.items()) + list(page.flows.items())
                if member["tests"] <= {test} and n not in now.methods and n not in now.flows}
        if gone:
            members[name] = gone
    return members, pages


def present_classes(page_classes, own, base, page_path, earlier=()):
    """The page classes a file that names every page (the fixtures, the application resource) names: all of them,
    or in one test's publish (own) the pages it writes and those whose file is there, also a page published before
    that no model read now has (earlier) - never a page another test's older model has that no file holds (NEW-279)."""

    found = [c for p, c in page_classes.items() if own is None or p in own or (Path(base) / page_path(c)).exists()]
    taken = {c.lower() for c in page_classes.values()}
    return found + [c for c in earlier if c.lower() not in taken and (Path(base) / page_path(c)).exists()]


def own_locators(path, generated, used):
    """
    The locator file one test's publish writes (NEW-279): the file as it is, with only the entries the test's
    methods use (used: their keys) written from this build - the others' entries stay, in their order. A file that
    is not there or does not read as a locator file: the entries used alone.
    """

    try:
        current = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        current = None
    out = dict(current) if isinstance(current, dict) else {"$page": generated.get("$page", {})}
    out.update({key: entry for key, entry in generated.items() if key in used})
    return out


def own_files(root, test):
    """The files an earlier publish wrote for this test alone (its scripts, by the names record, and its data file):
    the only ones one test's publish may remove when it no longer writes them."""

    files = load_names_record(root).get(handed_on.FILES) or {}
    return {relative for relative, owner in files.items() if owner == test} | {
        relative for relative in listed_files(root) if relative.startswith("Data/") and relative.count("/") == 1
        and relative.rsplit(".", 1)[0] == f"Data/{test}"}
