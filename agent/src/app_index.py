"""
Application index: what each crawled state shows, read once from the
scans and kept next to the crawl, so a route (crawl_scans.py) no longer
parses thousands of scans to find the states a step's words are on.
Design: docs/archive/STATE_INDEX_DESIGN.md (phase 1: elements and the exact
word search; the graph stays in states.json / transitions.json).

The index is a cache. The scans stay the source of truth: deleting the
index changes nothing but speed, and a page whose files changed since
it was indexed is read again (is_current), never answered from old data.

Operations (the interface the route uses; the storage behind it can be
replaced - SQLite here, standard library only):

    page(folder)                the page's record (report, states) as
                                crawl_scans.load_crawl uses it; its transitions
                                are read when the route first needs them
    elements(scan, url)         the state's element records, as
                                crawl_scans.state_texts made them from the scan
    closest(words, k)           the scans with the most of the words (a step no
                                state shows: where its words nearly are)
    may_show(evidence)          the scans that can show a step's evidence -
                                every scan that does, maybe some that do not
                                (exhaustive: the route then checks each one
                                exactly, so no route found today is lost); None
                                when the words cannot narrow it (all scans)
    update()                    index the pages that are new or changed,
                                drop pages that are gone
    is_current(folder)          the page's files are as indexed

Why may_show is exhaustive: an element "shows" evidence (crawl_scans.shows)
when all of the value's words are among its words, at least
MIN_TARGET_COVERAGE of the target's words are, or a quoted phrase is part
of its text. Words are the [a-z0-9]+ runs of the normalized text, so a
phrase's inner words are whole words of the text, its first word ends a
word and its last word starts one. A scan lacking those words cannot show
the evidence. A data value (a product name, a size) is shown by an element
with all of its words, or by an item of its kind - an element whose class /
id words name the kind (data_items): a scan with neither cannot show it.

Index file: <crawl output>/app_index.sqlite (one per crawl output), written
only by the crawler's own runs and this module's command line (keep=True).
A build reads the crawl, never writes into it (NEW-191, as NEW-135 / NEW-173):
its index is a copy in memory of the kept file (read only), brought up to
date in memory.

Usage:
    python agent\\src\\app_index.py build <crawl output> [--rebuild]
    python agent\\src\\app_index.py info <crawl output>
"""

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
import zlib
from pathlib import Path
from urllib.parse import urljoin

from crawl_store import PAGE_FILES, REPORT, SCAN_GLOB, SCANS, STATES, TRANSITIONS, CrawlStore, PageFiles
from qe_common import normalize_text, tokenize_text
from test_data import element_signature, element_words


# ============================================================
# Configuration
# ============================================================

INDEX_FILE = "app_index.sqlite"
# Bump when the records change: an index of another version is rebuilt.
VERSION = "4"
# PAGE_FILES, SCAN_GLOB: a page's files (crawl_store.py, the layout)
# The share of a target's words one element must show (crawl_scans).
MIN_TARGET_COVERAGE = 0.6
# The element fields the route reads besides the precomputed ones:
# read-only / disabled (blocked) and site navigation (is_chrome).
KEPT_ATTRIBUTES = ("id", "class", "readonly", "disabled", "aria-disabled", "aria-readonly")
# List items (crawl_scans: a data value's items of its kind): their class
# words are kept per scan, so a data step's search can be narrowed.
ITEM_TAGS = {"a", "button", "input", "label", "option", "li"}
ITEM_ROLES = {"link", "button", "option", "radio", "checkbox", "menuitem", "tab", "gridcell", "listitem"}


# ============================================================
# Records
# ============================================================

def _node(node):
    attributes = node.get("attributes") or {}
    kept = {"classes": node.get("classes") or [], "id": node.get("id"),
            "attributes": {k: attributes[k] for k in KEPT_ATTRIBUTES if k in attributes}}
    return {k: v for k, v in kept.items() if v}


def compact_element(element):
    """The element as the route reads it: classes / ids of it and its parents, its section, blocked attributes."""

    compact = _node(element)
    for relative in ("parent", "grandparent"):
        if element.get(relative):
            compact[relative] = _node(element[relative])
    if element.get("section"):
        compact["section"] = element["section"]
    return compact


def scan_records(elements):
    """
    The element records of one scan (crawl_scans.state_texts), without the
    state's URL: "href" is the element's own; elements() joins it.
    """

    records = []
    for entry in elements:
        element = entry.get("element") or {}
        attributes = element.get("attributes") or {}
        # A field's formValue is a select's option or only "filled" (crawler.form_value): no words of its own.
        form = element.get("formValue") if element.get("formValue") != "filled" else None
        parts = (element.get("accessibleName"), element.get("text"), form,
                 attributes.get("value"), attributes.get("placeholder"), attributes.get("title"),
                 attributes.get("aria-label"), attributes.get("alt"))
        text = normalize_text(" ".join(str(part) for part in parts if part))
        if not text:
            continue
        records.append({
            "text": text, "tokens": sorted(set(tokenize_text(text))), "key": entry.get("key"),
            "href": element.get("href") or attributes.get("href") or None,
            "role": (element.get("role") or "").lower(), "tag": (element.get("tag") or "").lower(),
            "name": normalize_text(element.get("accessibleName") or element.get("text")),
            "signature": list(element_signature(element)), "words": sorted(element_words(element)),
            "element": compact_element(element),
        })
    # Similar items (one list's tiles, buttons): how many share each shape in one landmark. The same form
    # button in three sections of a page (each section's "Update ...") is three controls, not one list.
    sizes = {}
    for record in records:
        key = similar_key(record)
        sizes[key] = sizes.get(key, 0) + 1
    for record in records:
        record["similar"] = sizes[similar_key(record)]
    return records


def similar_key(record):
    """An element record's shape and its landmark (role and label; not its heading: a tile's own title)."""

    section = (record.get("element") or {}).get("section") or {}
    return json.dumps([record["signature"], section.get("role"), section.get("label")])


def is_item(record):
    return record["tag"] in ITEM_TAGS or record["role"] in ITEM_ROLES


def page_record(folder):
    """
    (record, transitions) of a crawled page folder, as crawl_scans.load_crawl
    uses it - states with their scan paths relative to the folder - or None.
    """

    page = PageFiles(folder)
    try:
        report = page.load(REPORT)
        states = page.load(STATES)
        transitions = page.load(TRANSITIONS) if page.exists(TRANSITIONS) else []
    except (OSError, ValueError):
        return None
    by_transition = {t.get("id"): t for t in transitions}
    records = []
    for state in states:
        if not page.exists(state["scan"]):
            continue
        made_by = by_transition.get(state.get("reached_by")) or {}
        records.append({
            "state_id": state["state_id"], "n": state["n"], "url": state.get("url"), "scan": state["scan"],
            "depth": state.get("depth", 0), "reached_by": state.get("reached_by"),
            "parent": made_by.get("from_state"), "left_page": state.get("left_page"),
        })
    if not records:
        return None
    return {
        "label": report.get("label"), "entry_url": report.get("entry_url"), "landed": report.get("redirected_to"),
        "light": bool(report.get("light")), "states": records, "identity": report.get("identity"),
    }, transitions


def live_records(records, url):
    """Stored records as the route uses them: sets, tuples, links joined with the state's URL."""

    return [{**record, "tokens": set(record["tokens"]), "words": set(record["words"]),
             "href": _absolute(url, record["href"])}
            for record in records]


def _absolute(url, href):
    if not href:
        return None
    if href.startswith(("http://", "https://")) and "/." not in href:
        return href                          # what urljoin would give, without its cost
    return urljoin(url or "", href)


def page_signature(folder):
    """The page's files as they are now: names, sizes and modification times (crawl_store.page_stamp)."""

    folder = Path(folder)
    return CrawlStore(folder.parent).page_stamp(folder.name)


def page_folders(root):
    store = CrawlStore(root)
    return [store.page_dir(name) for name in store.page_folders()]


# ============================================================
# Index
# ============================================================

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS pages (folder TEXT PRIMARY KEY, signature TEXT, indexed_at REAL, record BLOB,
                                  transitions BLOB);
CREATE TABLE IF NOT EXISTS scans (scan TEXT PRIMARY KEY, folder TEXT, records BLOB);
CREATE TABLE IF NOT EXISTS tokens (token TEXT, scan TEXT, PRIMARY KEY (token, scan)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS classwords (word TEXT, scan TEXT, PRIMARY KEY (word, scan)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS scans_folder ON scans (folder);
CREATE INDEX IF NOT EXISTS tokens_scan ON tokens (scan);
"""


class AppIndex:
    """The index of one crawl output (see the module documentation)."""

    def __init__(self, root, keep=False):
        self.root = Path(root).resolve()
        self.store = CrawlStore(self.root)     # the crawl output's pages (crawl_store.py)
        self.path = self.store.path(INDEX_FILE)     # the index is a file of the output too
        self.keep = keep        # the crawler's own index: kept in the file; else in memory (a build's)
        self._db = None
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        version = self.db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
        if version is None or version[0] != VERSION:
            # Another version's records: built again from the scans.
            self.db.executescript("DROP TABLE IF EXISTS pages; DROP TABLE IF EXISTS scans; "
                                  "DROP TABLE IF EXISTS tokens; DROP TABLE IF EXISTS classwords;")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('version', ?)", (VERSION,))
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._current = {}           # folder name -> True once checked in this process
        self._may_show = {}
        self._keys = {}

    @property
    def db(self):
        """The database connection, opened when used (release() closes it; the next use opens it again)."""

        if self._db is None:
            self._db = (sqlite3.connect(str(self.path), check_same_thread=False) if self.keep
                        else _memory_copy(self.path))
        return self._db

    def close(self):
        """Closes the file (Windows keeps an open file from being moved or deleted); used again, it reopens.
        A build's index in memory holds no file: it stays open (closed, what it knows would be lost)."""

        if self._db is not None and self.keep:
            self._db.close()
            self._db = None

    def key(self, scan):
        """
        A scan's name in the index: <page folder>/scans/<n>.scan.json (every
        indexed scan is there - SCAN_GLOB), taken from the path's last parts,
        so it is the same however the crawl folder was named (relative, short
        8.3 names); None for a scan elsewhere.
        """

        text = str(scan)
        if text not in self._keys:
            parts = Path(text).parts
            self._keys[text] = "/".join(parts[-3:]) if len(parts) >= 3 and parts[-2] == SCANS else None
        return self._keys[text]

    # -------------------------------------------------------- building

    def is_current(self, folder):
        name = Path(folder).name
        if name not in self._current:
            row = self.db.execute("SELECT signature FROM pages WHERE folder = ?", (name,)).fetchone()
            self._current[name] = row is not None and row[0] == self.store.page_stamp(name)
        return self._current[name]

    def index_page(self, folder):
        """(Re)reads one page folder's scans into the index."""

        folder = Path(folder)
        signature = page_signature(folder)
        self.drop_page(folder.name, commit=False)
        for scan in PageFiles(folder).scan_files():
            try:
                elements = json.loads(scan.read_text(encoding="utf-8")).get("elements", [])
            except (OSError, ValueError):
                elements = []
            records = scan_records(elements)
            key = self.key(scan)
            self.db.execute("INSERT OR REPLACE INTO scans VALUES (?, ?, ?)",
                            (key, folder.name, zlib.compress(json.dumps(records).encode("utf-8"))))
            tokens = {token for record in records for token in record["tokens"]}
            self.db.executemany("INSERT OR IGNORE INTO tokens VALUES (?, ?)", [(t, key) for t in tokens])
            words = {word for record in records if record["similar"] >= 2 and is_item(record) and record["name"]
                     for word in record["words"]}
            self.db.executemany("INSERT OR IGNORE INTO classwords VALUES (?, ?)", [(w, key) for w in words])
        stored = page_record(folder)
        record, transitions = stored if stored is not None else (None, [])
        self.db.execute("INSERT OR REPLACE INTO pages VALUES (?, ?, ?, ?, ?)", (
            folder.name, signature, time.time(),
            zlib.compress(json.dumps(record).encode("utf-8")) if record is not None else None,
            zlib.compress(json.dumps(transitions).encode("utf-8"))))
        self._current[folder.name] = True
        self._may_show = {}

    def drop_page(self, name, commit=True):
        self.db.execute("DELETE FROM tokens WHERE scan IN (SELECT scan FROM scans WHERE folder = ?)", (name,))
        self.db.execute("DELETE FROM classwords WHERE scan IN (SELECT scan FROM scans WHERE folder = ?)", (name,))
        self.db.execute("DELETE FROM scans WHERE folder = ?", (name,))
        self.db.execute("DELETE FROM pages WHERE folder = ?", (name,))
        self._current.pop(name, None)
        self._may_show = {}
        if commit:
            self.db.commit()

    def update(self, progress=None):
        """Indexes new and changed page folders, drops gone ones. Returns (re-indexed, dropped) names."""

        folders = {folder.name: folder for folder in page_folders(self.root)}
        indexed = {row[0]: row[1] for row in self.db.execute("SELECT folder, signature FROM pages")}
        changed = [name for name, folder in folders.items() if indexed.get(name) != page_signature(folder)]
        dropped = [name for name in indexed if name not in folders]
        for number, name in enumerate(changed, 1):
            self.index_page(folders[name])
            if number % 50 == 0:
                self.db.commit()
                if progress:
                    progress(f"  indexed {number}/{len(changed)} pages")
        for name in dropped:
            self.drop_page(name, commit=False)
        self.db.commit()
        self._current = {name: True for name in folders}
        return changed, dropped

    # -------------------------------------------------------- lookups

    def page(self, name):
        """(record, transitions loader) of an indexed page folder, or None (also: a page with no states)."""

        row = self.db.execute("SELECT record FROM pages WHERE folder = ?", (name,)).fetchone()
        if row is None or row[0] is None:
            return None

        def transitions():
            blob = self.db.execute("SELECT transitions FROM pages WHERE folder = ?", (name,)).fetchone()[0]
            return json.loads(zlib.decompress(blob).decode("utf-8"))

        return json.loads(zlib.decompress(row[0]).decode("utf-8")), transitions

    def elements(self, scan, url=None):
        """The scan's element records (crawl_scans.state_texts), or None when the scan is not indexed."""

        key = self.key(scan)
        if key is None:
            return None
        row = self.db.execute("SELECT records FROM scans WHERE scan = ?", (key,)).fetchone()
        if row is None:
            return None
        return live_records(json.loads(zlib.decompress(row[0]).decode("utf-8")), url)

    def _with_token(self, token):
        return {row[0] for row in self.db.execute("SELECT scan FROM tokens WHERE token = ?", (token,))}

    def _with_class_word(self, words):
        found = set()
        for word in words:
            found |= {row[0] for row in self.db.execute("SELECT scan FROM classwords WHERE word = ?", (word,))}
        return found

    def _with_like(self, pattern):
        return {row[0] for row in self.db.execute(
            "SELECT DISTINCT scan FROM tokens WHERE token LIKE ? ESCAPE '\\'", (pattern,))}

    def _phrase(self, phrase):
        """Scans that can hold the phrase as part of an element's text (None: any)."""

        tokens = re.findall(r"[a-z0-9]+", phrase)
        if not tokens:
            return None
        if len(tokens) == 1:
            return self._with_like(f"%{_like(tokens[0])}%")      # maybe cut at both ends
        found = None
        starts_inside = re.match(r"[a-z0-9]", phrase) is not None      # the first word may be cut at its start
        ends_inside = re.search(r"[a-z0-9]$", phrase) is not None        # the last word may be cut at its end
        for position, token in enumerate(tokens):
            if position == 0 and starts_inside:
                scans = self._with_like(f"%{_like(token)}")
            elif position == len(tokens) - 1 and ends_inside:
                scans = self._with_like(f"{_like(token)}%")
            else:
                scans = self._with_token(token)
            found = scans if found is None else found & scans
            if not found:
                return set()
        return found

    def may_show(self, evidence):
        """
        The scan names that can show the evidence (step_evidence), or None
        when it cannot be narrowed: see the module documentation.
        """

        data = evidence.get("data")
        key = json.dumps({**{k: sorted(v) if isinstance(v, set) else v
                             for k, v in evidence.items() if k in ("quoted", "value", "target")},
                          "data": [data.get("value"), data.get("kind")] if data else None}, sort_keys=True)
        if key in self._may_show:
            return self._may_show[key]
        found = None
        if data:
            # All of the value's words on one element, or an item of its kind.
            words = set(tokenize_text(data.get("value") or ""))
            shown = None
            for token in words:
                scans = self._with_token(token)
                shown = scans if shown is None else shown & scans
            shown = shown if words else set()
            kind = ((((data.get("config") or {}).get("kinds") or {}).get(data.get("kind")) or {}) if data.get("kind")
                    else {})
            found = (shown or set()) | self._with_class_word(kind.get("element_words") or ())
            for phrase in evidence.get("quoted") or []:
                scans = self._phrase(phrase)
                if scans is not None:
                    found &= scans
            self._may_show[key] = found
            return found
        for phrase in evidence.get("quoted") or []:
            scans = self._phrase(phrase)
            if scans is not None:
                found = scans if found is None else found & scans
        value = set(tokenize_text(evidence.get("value") or ""))
        for token in value:
            scans = self._with_token(token)
            found = scans if found is None else found & scans
        target = set(evidence.get("target") or ())
        if target and not value and not evidence.get("quoted"):
            needed = math.ceil(MIN_TARGET_COVERAGE * len(target) - 1e-9)
            counts = {}
            for token in target:
                for scan in self._with_token(token):
                    counts[scan] = counts.get(scan, 0) + 1
            scans = {scan for scan, count in counts.items() if count >= needed}
            found = scans if found is None else found & scans
        self._may_show[key] = found
        return found

    def closest(self, words, k=3):
        """[(scan, words found)] of the k scans holding the most of `words` (at least half), most first."""

        counts, found = {}, {}
        for word in sorted(set(words)):
            for scan in self._with_token(word):
                counts[scan] = counts.get(scan, 0) + 1
                found.setdefault(scan, []).append(word)
        needed = max(1, (len(set(words)) + 1) // 2)
        ranked = sorted((scan for scan, count in counts.items() if count >= needed),
                        key=lambda scan: (-counts[scan], scan))
        return [(scan, found[scan]) for scan in ranked[:k]]

    def info(self):
        pages = self.db.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
        scans = self.db.execute("SELECT COUNT(*) FROM scans").fetchone()[0]
        tokens = self.db.execute("SELECT COUNT(DISTINCT token) FROM tokens").fetchone()[0]
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"pages": pages, "scans": scans, "words": tokens, "size_mb": round(size / 1e6, 1),
                "version": VERSION, "file": str(self.path)}


def _like(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ============================================================
# Opening (with an update when the crawl changed)
# ============================================================

_OPEN = {}


def _memory_copy(path):
    """
    A build's index: the kept file's records copied into memory, the file
    opened read only (no journal, no lock file, nothing written); an empty
    index when there is no file or it cannot be read.
    """

    memory = sqlite3.connect(":memory:", check_same_thread=False)
    if Path(path).is_file():
        try:
            kept = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False)
            try:
                kept.backup(memory)
            finally:
                kept.close()
        except sqlite3.Error:
            memory.close()
            memory = sqlite3.connect(":memory:", check_same_thread=False)
    return memory


def open_index(root, update=True, out=sys.stdout, keep=False):
    """
    The crawl output's index, brought up to date (pages new or changed since are read again).
    keep: the crawler's own call, which keeps the index file in the crawl; a build's index
    (the default) is kept in memory and never written into the crawl (NEW-191).
    """

    root = Path(root).resolve()
    if (root, keep) not in _OPEN:
        _OPEN[root, keep] = AppIndex(root, keep=keep)
    index = _OPEN[root, keep]
    if update:
        # Each time: a page crawled again since (in this process too) is read again.
        started = time.time()
        changed, dropped = index.update(progress=lambda line: print(line, file=out, flush=True))
        if changed or dropped:
            where = index.path if keep else f"{index.root} (in memory)"
            print(f"application index {where}: {len(changed)} pages indexed, {len(dropped)} dropped "
                  f"({time.time() - started:.1f} s)", file=out, flush=True)
    return index


def release():
    """Closes the open indexes' files, keeping what they know: the end of a route or a crawl."""

    for index in _OPEN.values():
        index.close()


def forget(root=None):
    """Closes open indexes (all, or one crawl output's): the next open_index reads them again."""

    for key in [k for k in _OPEN if root is None or k[0] == Path(root).resolve()]:
        index = _OPEN.pop(key)
        if index._db is not None:
            index._db.close()        # a memory index too: forgotten, it is read again
            index._db = None


# ============================================================
# Command line
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Application index of a crawl output")
    parser.add_argument("command", choices=("build", "info"))
    parser.add_argument("crawl", type=Path, help="a crawl output folder (crawler.py --out)")
    parser.add_argument("--rebuild", action="store_true", help="index every page again")
    args = parser.parse_args(argv)

    from crawl_scans import crawl_roots

    for root in crawl_roots(args.crawl) or [args.crawl]:
        if args.command == "build":
            if args.rebuild and CrawlStore(root).exists(INDEX_FILE):
                forget(root)
                CrawlStore(root).path(INDEX_FILE).unlink()
            started = time.time()
            index = open_index(root, keep=True)
            print(f"{root}: up to date ({time.time() - started:.1f} s)")
        else:
            index = AppIndex(root)
        print(json.dumps(index.info(), indent=2))


if __name__ == "__main__":
    main()
