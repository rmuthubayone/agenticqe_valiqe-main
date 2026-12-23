"""
Publish writes (part of the publish engine, publish_engine.py): the one step every publish writes its files through
(ARC-13: Robot, every script framework and the API build) - write_files, under the folder's publish lock. A file is
written whole or not at all (safe_files.write_text), never outside the folder (publish_paths.inside); a file edited
by hand is merged per method or kept (method_merge); one test's publish writes only its own methods into a page file
the tests share (method_merge.merge_only); the data files stay the testers' (publish_data); every script written is
checked whole before the build goes on (script_check). publish_engine.py re-exports write_files.
"""

import json
import shutil
import time
from pathlib import Path

import method_merge
import script_check
from script_check import NotWhole
from publish_data import (DATA_RECORD, aside, digest, keep_aside_out_of_git, load_data_record, read_data_table,
                          recorded_values, update_data_file, write_json_data, write_secret_data, write_workbook_sets)
from publish_paths import inside
from publish_record import (MANIFEST, edited_methods, edits_in, publish_lock, read_manifest, same_text,
                            text_or_none, write_manifest)
from safe_files import write_text

def _write_own_methods(root, path, text, spec, names, recorded, method_record, discard_edits, manifest, new_methods,
                       intended, written, warnings, learn, drop=None, removed_dir=None):
    """
    One test's publish into a page file other tests share (NEW-279): only its methods (names) are written - a new
    file holds them alone, an existing one keeps every other method as it is (method_merge.merge_only). True when the
    file is handled (written, or left as it is and said); False: the whole-file rules go on (a file that cannot be
    read as methods, with discard_edits). drop: {a method to withdraw: True for a renamed method's old name (NEW-295),
    which the build report names once, as a rename; False: only the test's earlier build used it (NEW-287) - the file
    as it was goes to removed_dir first, and it is said}.
    """

    relative = path.relative_to(root).as_posix()
    drop = dict(drop or {})
    mine = text_or_none(path) if path.exists() else None
    if mine is not None and not mine.strip():
        warnings.append(f"{relative} was empty: written again with this test's methods only")
        mine = None
    last = method_record.get(relative)
    if mine is not None and not last and (discard_edits or digest(mine) == recorded.get(relative)):
        last = method_merge.record(mine, spec)       # written before its methods were recorded, untouched since
    merged = method_merge.merge_only(text, mine, spec, last, names, discard_edits, drop) \
        if mine is None or last else None
    problem = (merged or {}).get("problem") or (None if merged else "it was edited by hand and its methods are not "
                                                                       "recorded")
    if not problem:
        problem = script_check.problem(relative, merged["text"], text)
    if problem:
        if discard_edits:
            return False
        warnings.append(f"{relative}: this test's methods could not be written into it alone ({problem}): left as it "
                        f"is - the test may call a method it does not have; build with discard edits to write the "
                        f"file again")
        if recorded.get(relative):
            manifest[relative] = recorded[relative]
            if relative in method_record:
                new_methods[relative] = method_record[relative]
        return True
    before, after = (method_merge.parse(t, spec) or {} if t is not None else {} for t in (mine, merged["text"]))
    gone = sorted(n for n in drop if not drop[n]            # a renamed one is said once, as a rename
                  and n in before.get("methods", {}) and n not in after.get("methods", {}))
    if gone:
        target = aside(removed_dir, relative)
        write_text(target, mine, newline="")
        warnings.append(f"{relative}: {', '.join(gone)} only an earlier build of this test used, withdrawn: the "
                        f"file as it was is in {target}")
    if merged["text"] != mine:
        write_text(path, merged["text"])
        intended[relative] = merged["text"]
        written.append(relative)
    manifest[relative] = digest(merged["text"])
    new_methods[relative] = merged["record"]
    # What a person changed (kept, renamed, deleted) is said here; what was written is the build report's (written).
    warnings += method_merge.describe(relative, {**merged, "updated": [], "added": []})
    if learn and mine is not None:
        learn(relative, merged["generation"], merged["learn_view"])
    return True


def write_files(root, texts, workbooks, warnings, reset_data=False, discard_edits=False, keep=(), removed_dir=None,
                learn=None, only=None, withdraw=None):
    """
    Under the folder's publish lock (publish_lock): every caller, the UI and the API build alike.

    The files written as publish_engine.py's docstring says: a hand-edited one kept (unless discard_edits), one never
    written here left alone, one written earlier and not now removed. .generated.json (MANIFEST, in
    root): {file: its text's digest}. Every publish writes through here (ARC-13: Robot and the script
    targets, the one shared publish): no file
    outside root is written or removed (publish_paths.inside), and each file is written whole or not at all
    (safe_files.write_text).

    keep: files listed
    before that stay listed and untouched (another test's, when a build publishes only its own). removed_dir:
    where a file no longer published is moved aside (default: <framework>/.agent/removed/<time>/<app>/; every file
    moved aside goes through publish_data.aside, which keeps the folder out of git: NEW-320).
    learn: called (relative, generated text, the file's text) for each file kept as edited by hand, to learn from
    the person's change (hand_edit_learner); nothing is written into the file.
    only: {path: the names of the methods this publish writes in that file} - one test's publish into a file other
    tests share (NEW-279): every other method stays as it is (method_merge.merge_only).
    withdraw: what one test's publish withdraws because only the test's earlier build used it (NEW-287) - {page file:
    {the methods to withdraw from it: True for a renamed method's old name}}, or {file: None}: the whole file, moved
    to removed_dir (one edited by hand kept).
    """

    with publish_lock(root):
        return _write_files(root, texts, workbooks, warnings, reset_data, discard_edits, keep, removed_dir, learn,
                            only or {}, withdraw or {})


def _write_files(root, texts, workbooks, warnings, reset_data, discard_edits, keep, removed_dir, learn, only,
                 withdraw):
    import framework_publisher as fp
    recorded, method_record = read_manifest(root)       # an older publisher's list: written, digests unknown
    outside = [r for r in recorded if not inside(root, root / r)]
    for relative in outside:                            # a manifest naming a file elsewhere: never touched
        warnings.append(f"{MANIFEST} names {relative}, outside {root.name}: left alone")
        recorded.pop(relative)
    manifest, written, new_methods = {}, [], {}
    intended = {}                                       # file -> the text written, checked at the end
    removed_dir = Path(removed_dir) if removed_dir else \
        root.resolve().parent.parent / ".agent" / "removed" / time.strftime("%Y%m%d-%H%M%S") / root.name
    keep_aside_out_of_git(removed_dir)      # NEW-320: what an earlier publish moved aside goes out of git too

    for path in [p for p in list(texts) + list(workbooks) if not inside(root, p)]:
        warnings.append(f"{path} is outside {root}: not written")
        texts.pop(path, None)
        workbooks.pop(path, None)

    texts_relative = {p.relative_to(root).as_posix() for p in texts}
    # Each file's digest is listed even when the publish stops part-way (a locked file, a full disk): a file
    # written then is this publish's text, never taken for a hand edit later (BUG-107).
    try:
        for path, text in texts.items():
            relative = path.relative_to(root).as_posix()
            if path.exists() and relative not in recorded and path.name != "app.json":
                warnings.append(f"{relative} exists and was not written by this publisher: left as it is")
                continue
            spec = method_merge.spec_for(relative) if relative != "app.json" else None
            if spec and path in only and _write_own_methods(root, path, text, spec, only[path], recorded,
                                                             method_record, discard_edits, manifest, new_methods,
                                                             intended, written, warnings, learn,
                                                             withdraw.get(path) or {}, removed_dir):
                continue
            if path.exists() and recorded.get(relative) and discard_edits:
                mine = path.read_text(encoding="utf-8")
                if digest(mine) != recorded[relative] and digest(mine) != digest(text):
                    target = aside(removed_dir, relative)   # the person's version: aside, never lost
                    write_text(target, mine, newline="")
                    warnings.append(f"{relative} was edited by hand: written again; the edited file is in {target}")
            if path.exists() and recorded.get(relative) and not discard_edits:
                mine = path.read_text(encoding="utf-8")
                current = digest(mine)
                # The record is what this publisher last wrote (NEW-274): a file still that text is untouched, unless
                # it holds a person's methods an earlier merge kept (they differ from the generation's record).
                if current != recorded[relative] or edits_in(mine, spec, method_record.get(relative), True):
                    if current == digest(text):     # already this text (an earlier publish stopped part-way)
                        manifest[relative] = current
                        if spec and method_merge.record(text, spec):
                            new_methods[relative] = method_merge.record(text, spec)
                        continue
                    merged = method_merge.merge(text, mine, spec, method_record.get(relative)) \
                        if spec and mine.strip() else None
                    merges = bool(merged) and not merged.get("problem")
                    # A merge never writes a file that is not whole (no import line, methods that do not read): the
                    # build's file is written whole and the person's kept aside, said (NEW-274). An emptied file
                    # holds no edit to keep.
                    whole = script_check.problem(relative, merged["text"], text) if merges else None
                    if not mine.strip():
                        warnings.append(f"{relative} was empty: written whole from this build")
                    elif whole:
                        target = aside(removed_dir, relative)
                        write_text(target, mine, newline="")
                        warnings.append(f"{relative}: your changes could not be merged (the merged file: {whole}): "
                                        f"written whole from this build; your file is in {target}")
                    elif merges:
                        # Per method: what the person changed stays, the rest is written from this build.
                        if merged["text"] != mine:
                            write_text(path, merged["text"])
                            intended[relative] = merged["text"]
                            written.append(relative)
                        manifest[relative] = digest(merged["text"])     # what the file holds now
                        new_methods[relative] = merged["record"]
                        warnings += method_merge.describe(relative, merged)
                        if learn:
                            learn(relative, text, merged["learn_view"])
                        continue
                    else:
                        why = f" (merging method by method was not safe: {merged['problem']})" if merged else ""
                        warnings.append(f"{relative} was edited by hand: kept as it is{why} (build with discard edits "
                                        f"to write it again)")
                        if learn:
                            learn(relative, text, mine)
                        manifest[relative] = recorded[relative]
                        if relative in method_record:
                            new_methods[relative] = method_record[relative]
                        continue
            if relative == "app.json":
                # The framework's settings: written once when missing, then the framework's - never listed, never removed.
                if not path.exists():
                    write_text(path, text)
                    intended[relative] = text
                    written.append(relative)
                continue
            if path.exists() and same_text(path, digest(text)):
                # Already this text: not written again, so a test whose own steps, pages and names did not change is
                # not published again by another test's build (NEW-244).
                manifest[relative] = digest(text)
                if spec and method_merge.record(text, spec):
                    new_methods[relative] = method_merge.record(text, spec)
                continue
            write_text(path, text)
            intended[relative] = text
            manifest[relative] = digest(text)
            if spec and method_merge.record(text, spec):
                new_methods[relative] = method_merge.record(text, spec)
            written.append(relative)

        data_record, previous_record = {}, load_data_record(root)
        for path, entry in workbooks.items():
            data_columns, data = entry[:2]
            data_sets = entry[2] if len(entry) > 2 else []
            relative = path.relative_to(root).as_posix()
            # the columns whose default differs between runs (dated_values.varying_data, NEW-254): recorded for the
            # check before a run, said in the build report
            varying = set(entry[3]) if len(entry) > 3 else set()
            # the field each column feeds (publish_data.data_fields, NEW-256): the next build ties the column to it
            fields = entry[4] if len(entry) > 4 else {}
            varies = sorted(column for variable, column in data_columns.items() if variable in varying)
            if varies:
                warnings.append(f"{relative}: the default of {', '.join(varies)} differs between runs (a date or a "
                                f"record of the application, as its recordings show): a scenario that runs the test "
                                f"must give it, else the check before the run stops it")
            if path.exists() and relative not in recorded:
                warnings.append(f"{relative} exists and was not written by this publisher: left as it is")
                continue
            manifest[relative] = None
            written.append(relative)
            before = previous_record.get(relative) or {}
            # NEW-320: each row's secret values, left out of the data file, beside it in a git-ignored file; the
            # record names the columns (a run without that file stops plainly instead of typing nothing)
            withheld = write_secret_data(path, entry[5] if len(entry) > 5 else None)
            if path.exists() and not reset_data:
                # The testers' file: its values stay; a column only for a new data field; leftovers go when nothing is lost.
                values_written = dict(before.get("written") or {})
                try:
                    added, removed, unused = update_data_file(path, data_columns, data, values_written,
                                                               backup=(lambda r=relative: aside(removed_dir, r))
                                                               if path.suffix != ".json" else None)
                    if (added or removed) and path.suffix != ".json":
                        warnings.append(f"{relative}: the workbook was rewritten (formatting, images or charts it "
                                        f"held may be lost); the previous copy is in {removed_dir / relative}")
                    headers, rows = read_data_table(path)
                except Exception as error:
                    warnings.append(f"{relative}: kept as it is; its columns could not be brought to the test's ({error})")
                    data_record[relative] = {**before, "withheld": withheld}
                    continue
                if added:
                    warnings.append(f"{relative}: kept; column(s) for the test's new data added: {', '.join(added)}")
                if removed:
                    warnings.append(f"{relative}: column(s) the test no longer reads removed (their values are in the "
                                    f"columns it reads, or were never changed): {', '.join(removed)}")
                new_unused = [column for column in unused if column not in (before.get("unused") or [])]
                if new_unused:
                    warnings.append(f"{relative}: column(s) the test no longer reads kept, as someone entered their "
                                    f"values: {', '.join(new_unused)} - remove them if they are not needed")
                first = rows[0] if rows else {}
                for variable, column in data_columns.items():
                    if column in added:
                        values_written[column] = str(data.get(variable, ""))
                    else:
                        values_written.setdefault(column, first.get(column, ""))     # a file from before the record
                data_record[relative] = {"columns": data_columns,
                                         "written": recorded_values({c: v for c, v in values_written.items()
                                                                     if c in headers}),
                                         "unused": unused, "varies": varies, "fields": fields, "withheld": withheld}
                continue
            if path.exists():
                # reset_data: the testers' file is written again from the test case - its values kept aside (BUG-104).
                target = aside(removed_dir, relative)
                shutil.move(str(path), str(target))
                warnings.append(f"{relative}: written again from the test case; the earlier file moved to {target}")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".json":
                write_json_data(path, data_columns, data, data_sets)
            elif len(data_sets) > 1:
                write_workbook_sets(path, data_columns, data_sets)
            else:
                fp.write_workbook(path, data_columns, data)
            data_record[relative] = {"columns": data_columns,
                                     "written": recorded_values({c: str(data.get(v, "")) for v, c in data_columns.items()}),
                                     "unused": [], "varies": varies, "fields": fields, "withheld": withheld}

        # A file no longer published: deleted only when it is still exactly the generated text. A data file (its
        # values are the testers'), a file edited by hand, or one whose text is unknown is moved aside instead, never
        # lost: <framework>/.agent/removed/<time>/<app>/<file>.
        manifest.update({relative: recorded[relative] for relative in keep if relative in recorded
                         and relative not in manifest})
        new_methods.update({r: method_record[r] for r in manifest if r not in new_methods and r in method_record
                            and r not in texts_relative})
        for relative in sorted(set(recorded) - set(manifest) - {"app.json"}):
            old = root / relative
            if not old.exists():
                continue
            unchanged = recorded[relative] is not None and not relative.endswith((".xlsx", ".json")) \
                and same_text(old, recorded[relative]) \
                and not edited_methods(root, relative, recorded, method_record, outside=True)
            gone = unchanged and old in withdraw and withdraw[old] is None     # withdrawn (NEW-287): moved aside
            if unchanged and not gone:
                old.unlink()
            elif gone or discard_edits or recorded[relative] is None or relative.endswith((".xlsx", ".json")):
                target = aside(removed_dir, relative)
                shutil.move(str(old), str(target))
                warnings.append(f"{relative} is no longer published: moved to {target}")
            else:
                manifest[relative] = recorded[relative]
                if relative in method_record:
                    new_methods[relative] = method_record[relative]
                warnings.append(f"{relative} is no longer published but was edited by hand: kept")
    except BaseException:
        root.mkdir(parents=True, exist_ok=True)
        write_manifest(root, {**recorded, **manifest},
                       {**{r: v for r, v in method_record.items() if manifest.get(r, recorded.get(r)) == recorded.get(r)},
                        **new_methods})
        raise

    root.mkdir(parents=True, exist_ok=True)
    write_manifest(root, manifest, new_methods)
    # The data files' record: this publish's, and the earlier one of a data file still there it did not handle.
    data_record.update({r: v for r, v in previous_record.items() if r not in data_record and (root / r).exists()})
    if workbooks or data_record or (root / DATA_RECORD).exists():
        write_text(root / DATA_RECORD, json.dumps(data_record, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    # Every file this publish wrote reads back as written, and each script is whole and parses (NEW-274): else the
    # build stops here, naming each one (the record above says what was written).
    problems = script_check.check_written(root, intended, warnings)
    if problems:
        raise NotWhole("the publish wrote a script that is not whole, the build stops: "
                                    + "; ".join(problems))
    return [root / r for r in sorted(written)], warnings
