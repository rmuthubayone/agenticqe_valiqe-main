"""
Records: what happened to each failing or healed step of a run, one JSON
line each, in Robot's output folder:

    <output dir>/selfheal/records-<process>.jsonl     (one file per process: pabot)
    <output dir>/selfheal/shots/<n>.png               screenshots
    <output dir>/selfheal/scans/<n>.json              the page's scan where a step failed
    <output dir>/selfheal/history/<time>/selfheal/    an earlier run's records, report and decisions:
                                                      each run's report is its own (archive_previous)

A record: {"id", "at", "suite", "test", "step", "keyword", "keywords",
"kind", "kind_name", "reason", "healed", "old", "new", "variable",
"source", "line", "argument", "decision", "page", "message", "shot", "scan"}.

Usage:
    archive_previous(output_dir); records = Records(output_dir); records.add({...}); read_all(output_dir)
    python -m selfheal review <output dir>/selfheal/history/<time>      an earlier run's report
"""

import json
import os
import shutil
import time
import uuid
from pathlib import Path


FOLDER = "selfheal"
HISTORY = "history"
FIXES = "fixes"             # the report's "Run and fix" runs (review.py), each with its own records


class Records:
    def __init__(self, output_dir):
        self.folder = Path(output_dir) / FOLDER
        self.file = self.folder / f"records-{os.getpid()}.jsonl"
        self.tests = self.folder / f"tests-{os.getpid()}.jsonl"
        self.count = 0

    def path_for(self, kind, suffix):
        """A new file in the folder: shots/<n>.png, scans/<n>.json."""

        self.count += 1
        path = self.folder / kind / f"{os.getpid()}-{self.count}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def add(self, record):
        record = {"id": uuid.uuid4().hex[:12], "at": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record


    def amend(self, record_id, changes):
        """Fields of a record this process wrote changed (its line rewritten); True when it was found."""

        if not self.file.is_file():
            return False
        lines, found = self.file.read_text(encoding="utf-8").splitlines(), False
        for index, line in enumerate(lines):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("id") == record_id:
                lines[index] = json.dumps({**record, **changes}, ensure_ascii=False)
                found = True
        if found:
            self.file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return found

    def test(self, entry):
        """A test's result, kept for the tests selfheal changed something in: {"test", "failed", "reused"}."""

        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.tests, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **entry}, ensure_ascii=False) + "\n")


def archive_previous(output_dir):
    """An earlier run's records, report and decisions in the output folder moved to
    selfheal/history/<the time of its last record>/selfheal, so this run's report holds this run only.
    Returns the folder they were moved to, or None when there was nothing."""

    folder = Path(output_dir) / FOLDER
    if not folder.is_dir():
        return None
    previous = [path for path in folder.iterdir() if path.name != HISTORY]
    if not previous:
        return None
    runs = list(folder.glob("records-*.jsonl")) or previous
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(max(path.stat().st_mtime for path in runs)))
    target = folder / HISTORY / stamp / FOLDER
    n = 1
    while target.exists():
        n += 1
        target = folder / HISTORY / f"{stamp}-{n}" / FOLDER
    target.mkdir(parents=True)
    for path in previous:
        shutil.move(str(path), str(target / path.name))
    return target


def read_all(output_dir):
    """Every record under the output folder (pabot's process folders included; earlier runs' history and the
    report's fix runs not), oldest first."""

    found = []
    root = Path(output_dir)
    for path in sorted(root.rglob(f"{FOLDER}/records-*.jsonl")):
        if skipped(path, root):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                record["_folder"] = str(path.parent)
                found.append(record)
    return sorted(found, key=lambda r: r.get("at") or "")


def skipped(path, root):
    """True for a file of an earlier run's history or of a report's fix run."""

    parts = path.relative_to(root).parts
    return HISTORY in parts or (FIXES in parts and parts.index(FIXES) > 0 and parts[parts.index(FIXES) - 1] == FOLDER)


def read_tests(output_dir):
    """
    The results of the tests selfheal healed, reused a heal or did new
    steps in, or that ran more than once: {test: {"failed", "reused": [old
    selector values], "attempt", "retry": run again after it}} - a test
    run again (a retry): its last result.
    """

    found = {}
    root = Path(output_dir)
    entries = []
    for path in sorted(root.rglob(f"{FOLDER}/tests-*.jsonl")):
        if skipped(path, root):
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
    for entry in sorted(entries, key=lambda e: e.get("at") or ""):
        found[entry.get("test")] = {"failed": bool(entry.get("failed")), "reused": entry.get("reused") or [],
                                    "attempt": int(entry.get("attempt") or 1), "retry": bool(entry.get("retry"))}
    return found
