"""
Crawl storage: where a crawl output's pages and shared files are read and written (ARC-20).

One small interface, CrawlStore, with the file layout as its only implementation - no database is added. A caller
asks for a page's report, states, transitions or scans, the site's entries or a shared file, and never builds the
paths itself; another implementation (a database) would replace this class, not its callers. The crawler, the
route's crawl reader (crawl_scans), the naming pass (page_names: its folder moves, file rewrites and scan text
replacement) and the application index name no file of the layout: the names below do
(agent/tests/test_crawl_store.TestOnlyTheStoreKnowsTheLayout checks it). PageFiles is one page folder's files
wherever the folder is (an output's page, a staging folder); CrawlStore.page(folder) gives an output's.

The layout (as the crawler has always written it):
    <out>/site.json                          the site run's entries (pages in crawl order)
    <out>/<shared file>.json                 page_types.json, page_names.json, page_summary.json, coverage.json ...
    <out>/<page folder>/crawl_report.json    a page: its report, states and transitions,
    <out>/<page folder>/states.json          its scans (scans/<n>.scan.json) and screenshots
    <out>/<page folder>/transitions.json
    <out>/<page folder>/scans/<n>.scan.json
    <out>/.site_pending.jsonl                page saves not yet written into site.json and the summaries (ARC-19:
                                             crawler.flush_summaries writes them; site_entries shows them already)

A page's identity in the store is its folder name (page_names.py may rename it: rename_page).

Usage:
    from crawl_store import CrawlStore
    store = CrawlStore(out_dir)
    for folder in store.page_folders():
        report = store.read_report(folder)
    with store.locked("page_types.json"):
        types = store.read_json("page_types.json", {})
        store.write_json("page_types.json", types)
"""

import contextlib
import json
import os
import shutil
import time
from pathlib import Path

from name_words import finer_time
from safe_files import file_lock, write_text

# A page's files
REPORT = "crawl_report.json"
STATES = "states.json"
TRANSITIONS = "transitions.json"
PAGE_FILES = (REPORT, STATES, TRANSITIONS)
SCANS = "scans"
SCAN_GLOB = "scans/*.scan.json"
SCREENSHOTS = "screenshots"
ERRORS = "errors"                   # a screenshot and the HTML of the page when an action failed

# The output's shared files
SITE = "site.json"
COVERAGE = "coverage.json"
PAGE_SUMMARY = "page_summary.json"
RUN_SUMMARY = "run_summary.json"
PAGE_TYPES = "page_types.json"
PAGE_TYPES_CACHE = "page_types.cache.json"   # what each page's report says, by its modification time
PAGE_NAMES = "page_names.json"
RECHECK = "recheck.json"
CRAWL_LOG = "crawl.log"
SITEMAP_URLS = "sitemap_urls.json"  # the sitemaps' page URLs (a resumed run reuses them)
HISTORY_INFO = "history.json"       # in a page's history version: when and why it was kept
ROLES = "roles.json"                # the same page as each role (identity) of the application sees it (GAP-11)
HASH_ROUTES = "hash_routes.json"    # what the crawl learned of its '#' links: routes or in-page anchors (GAP-09)
RECORDED_RUNS = "recorded_runs.json"  # page folder -> the crawl run its recorded journey steps ran in (SEC-87)
PENDING = ".site_pending.jsonl"     # site entries saved, not yet written into site.json and the summaries


def scan_name(n):
    """A state's scan in its page folder (states.json "scan")."""

    return f"{SCANS}/{n}.scan.json"


def in_scans(name):
    """Another file of the scans folder (a scan after an action "t<k>.scan.json", what a person sees)."""

    return f"{SCANS}/{name}"


def shot_name(n, suffix):
    """A state's screenshot in its page folder (states.json "screenshot")."""

    return f"{SCREENSHOTS}/{n}{suffix}"


def shot_ref(file_name):
    """A screenshot already in the page folder, named in states.json "screenshot" by its file name."""

    return f"{SCREENSHOTS}/{file_name}"


def error_ref(name):
    """An error snapshot (a screenshot and the HTML) as a transition names it: its name without the file type."""

    return f"{ERRORS}/{name}"


def scan_after_action(k):
    """The scan kept after a transition's action: the file name in the scans folder."""

    return f"t{k}.scan.json"


def file_renumbered(path, old, new):
    """A state's file (scans/3.scan.json, screenshots/3.jpg) named for its new number."""

    path = Path(path)
    return path.parent / (f"{new}." + path.name[len(f"{old}."):])


def library_scan(n):
    """A scan in a scan library (a folder per page label), not in a crawl output: <n>.scan.json."""

    return f"{n}.scan.json"


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def with_pending(site, pending):
    """site.json's entries with saved ones in their place: an entry of the same folder goes, the saved ones follow
    in the order they were last saved (as writing each save into site.json in turn would have left them)."""

    saved = {}
    for entry in pending:
        saved.pop(entry["folder"], None)
        saved[entry["folder"]] = entry
    return [entry for entry in site if isinstance(entry, dict) and entry.get("folder") not in saved] \
        + list(saved.values())


def is_page(folder):
    """Whether a folder holds a page (its crawl report)."""

    return (Path(folder) / REPORT).exists()


class PageFiles:
    """
    One page's files (the layout), wherever the page folder is: a crawl
    output's page, a staging folder, a scan taken elsewhere. Names are the
    layout's (REPORT, STATES, TRANSITIONS, scan_name(n), or a state's
    "scan"); a caller never joins them to the folder itself.
    """

    def __init__(self, folder):
        self.dir = Path(folder)

    @property
    def name(self):
        return self.dir.name

    def path(self, name=REPORT):
        """A file's path, for what reads or copies it as a file (a stamp, a copy, a text replace)."""

        return self.dir / name

    def exists(self, name=REPORT):
        return (self.dir / name).exists()

    def is_file(self, name=REPORT):
        return (self.dir / name).is_file()

    def load(self, name=REPORT):
        """The JSON of a file; an error when it is missing or cut off (OSError, ValueError)."""

        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def read(self, name=REPORT, default=None):
        """The JSON of a file, or default when it is missing or cut off."""

        return _read(self.dir / name, default)

    def read_text(self, name):
        return (self.dir / name).read_text(encoding="utf-8")

    def write(self, name, text):
        """A file written whole (another file, then one rename: a reader never sees half of it). The caller makes
        the text (its own JSON format), so the file is what it always was."""

        write_text(self.dir / name, text)

    def make_dir(self, name=None, exist_ok=True, parents=True):
        """The page folder (or a folder in it: SCANS, SCREENSHOTS) made."""

        (self.dir / name if name else self.dir).mkdir(parents=parents, exist_ok=exist_ok)

    def state_files(self, n):
        """The files of state n: its scan and its screenshot (<n>.*) in the scans and screenshots folders."""

        found = []
        for sub in (SCANS, SCREENSHOTS):
            folder = self.dir / sub
            found += sorted(folder.glob(f"{n}.*")) if folder.is_dir() else []
        return found

    def error_file(self, name, suffix):
        """An error snapshot's file (its folder made): a screenshot (".jpg") or the page's HTML (".html")."""

        self.make_dir(ERRORS)
        return self.dir / ERRORS / f"{name}{suffix}"

    def scan_files(self):
        """The state scans (paths), in name order."""

        return sorted(self.dir.glob(SCAN_GLOB))

    def replace_in_scans(self, old, new):
        """A text replaced in every JSON file of the scans folder that holds it (a page's label in the scans'
        meta.page after a rename: the scans are large, so their text is replaced, not parsed)."""

        for scan in sorted((self.dir / SCANS).glob("*.json")):
            text = scan.read_text(encoding="utf-8")
            if old in text:
                write_text(scan, text.replace(old, new))


class CrawlStore:
    """A crawl output's storage (the file layout)."""

    def __init__(self, root):
        self.root = Path(root)

    # -------------------------------------------------------- pages

    def page_dir(self, folder):
        """Where a page's files are (for the parts not yet behind this interface: screenshots, history)."""

        return self.root / str(folder)

    def page(self, folder):
        """A page's files (PageFiles)."""

        return PageFiles(self.page_dir(folder))

    def all_pages(self):
        """Every page folder at any depth (a report's folder), in the order of their reports' paths."""

        return [report.parent for report in sorted(self.root.rglob(REPORT))] if self.root.is_dir() else []

    def pages_named(self, pattern):
        """Page folders (paths) whose names match a glob pattern ("popup-*"), in name order."""

        return sorted(self.root.glob(pattern))

    def has_page(self, folder):
        return (self.page_dir(folder) / REPORT).is_file()

    def page_folders(self):
        """The page folders (each with its report), in name order."""

        if not self.root.is_dir():
            return []
        return [child.name for child in sorted(self.root.iterdir())
                if child.is_dir() and (child / REPORT).exists()]

    def folders(self):
        """Every folder of the output, page or not, in name order."""

        return sorted(child.name for child in self.root.iterdir() if child.is_dir()) if self.root.is_dir() else []

    def read_report(self, folder, default=None):
        """A page's crawl report; default when there is none or it is cut off (not a dict)."""

        report = _read(self.page_dir(folder) / REPORT)
        return report if isinstance(report, dict) else default

    def write_report(self, folder, report):
        write_text(self.page_dir(folder) / REPORT, json.dumps(report, indent=2, ensure_ascii=False))

    def read_states(self, folder, default=None):
        return _read(self.page_dir(folder) / STATES, default)

    def read_transitions(self, folder, default=None):
        return _read(self.page_dir(folder) / TRANSITIONS, default)

    def scan_files(self, folder):
        """A page's state scans (paths), in name order."""

        return sorted(self.page_dir(folder).glob(SCAN_GLOB))

    def page_stamp(self, folder):
        """A page's files as they are now: names, sizes and modification times (app_index: is it current?)."""

        page = self.page_dir(folder)
        parts = []
        for name in PAGE_FILES:
            path = page / name
            if path.exists():
                stat = path.stat()
                parts.append(f"{name}:{stat.st_size}:{stat.st_mtime_ns}")
        for path in self.scan_files(folder):
            stat = path.stat()
            parts.append(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}")
        return "|".join(parts)

    def history_root(self):
        """Where the pages' earlier versions are kept: <out>.history next to the output (not a crawl output)."""

        return self.root.parent / f"{self.root.name}.history"

    def history(self):
        """The pages' earlier versions (History) of this output."""

        return History(self.history_root())

    def rename_page(self, old, new):
        """A page's folder renamed (page_names.py): its identity in the store changes."""

        self.page_dir(old).rename(self.page_dir(new))

    def move_history(self, old, new, tries=6, wait_s=0.5):
        """A renamed page's earlier versions follow it (none kept yet under the new name)."""

        history = CrawlStore(self.history_root())
        if history.page_dir(old).is_dir() and not history.page_dir(new).exists():
            history.move_page(old, new, tries, wait_s)

    def move_page(self, old, new, tries=6, wait_s=0.5):
        """A page's folder moved to another name (os.replace), tried again while Windows holds it a moment (an
        indexer, a virus scan). The names are any folder names of the output (a page's, a ".renaming" one)."""

        for attempt in range(tries):
            try:
                os.replace(self.page_dir(old), self.page_dir(new))
                return
            except PermissionError:
                if attempt == tries - 1:
                    raise
                time.sleep(wait_s * (attempt + 1))

    # -------------------------------------------------------- the site and shared files

    def site_entries(self):
        """site.json's entries ([] without one, or when it is not a list), with the saves not yet written into it
        (pending_entries) in their place."""

        site = _read(self.root / SITE)
        return with_pending(site, self.pending_entries()) if isinstance(site, list) else []

    # -------------------------------------------------------- saves not yet in the summaries (ARC-19)

    def has_pending(self):
        return (self.root / PENDING).exists()

    def pending_entries(self):
        """The site entries saved since site.json was last written, oldest first ([] when none). A line cut off
        (a crash while it was written) is left out; so is a page whose folder is gone (removed or renamed)."""

        try:
            lines = (self.root / PENDING).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        entries = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("folder") and self.has_page(entry["folder"]):
                entries.append(entry)
        return entries

    def add_pending(self, entries):
        """Site entries saved, kept (one line each, appended) until the summaries are written."""

        text = "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries)
        with self.locked(PENDING):
            with open(self.root / PENDING, "a", encoding="utf-8") as handle:
                handle.write(text)

    def clear_pending(self):
        """The saves are in the summaries now (hold locked(PENDING) from reading them to this)."""

        try:
            (self.root / PENDING).unlink()
        except FileNotFoundError:
            pass

    def read_json(self, name, default=None):
        """A shared file of the output (page_types.json, page_names.json ...)."""

        return _read(self.root / name, default)

    def load_json(self, name):
        """A shared file's JSON; an error when it is missing or cut off (OSError, ValueError)."""

        return json.loads((self.root / name).read_text(encoding="utf-8"))

    def write_json(self, name, data, indent=2):
        """A shared file written whole by one rename; hold locked(name) around a read-change-write."""

        write_text(self.root / name, json.dumps(data, indent=indent, ensure_ascii=False))

    def write_text(self, name, text):
        """A shared file written whole from its text (a caller's own JSON format)."""

        write_text(self.root / name, text)

    def exists(self, name):
        return (self.root / name).exists()

    def path(self, name):
        """A shared file's path (for a message, a stamp)."""

        return self.root / name

    def remove(self, name):
        (self.root / name).unlink(missing_ok=True)

    @contextlib.contextmanager
    def locked(self, name):
        """A shared file held by this writer (other threads and processes wait)."""

        with file_lock(self.root / name):
            yield


class History:
    """
    A crawl output's page history: <history root>/<page>/<time>/ version folders (older ones end -<nn>), each with the page's files
    and history.json (when and why). The version folder names are the layout's: callers ask for the next version,
    the versions, and to keep the last few, and never build them.
    """

    def __init__(self, root):
        self.root = Path(root)

    def page_root(self, page):
        return self.root / str(page)

    def next_version(self, page, stamp=None):
        """The folder (not made) for a page's next version: named from its time, so name order is time order.
        Several versions within one second take the time to the millisecond (a time, never a counter);
        older folders ending -<nn> still sort and read as before."""

        root = self.page_root(page)
        second = stamp or time.strftime("%Y%m%d-%H%M%S")
        folder = root / second
        # any version of this second (also one whose plain-second folder was pruned since) makes the next one take
        # the millisecond time, so name order stays time order
        while folder.exists() or (root.is_dir() and any(p.name.startswith(second + "-") for p in root.iterdir())
                                  and folder.name == second):
            time.sleep(0.001)
            folder = root / finer_time()
        return folder

    def versions(self, page, newest_first=False):
        """A page's version folders (paths), oldest first (or newest first)."""

        root = self.page_root(page)
        found = sorted((p for p in root.iterdir() if p.is_dir()), reverse=newest_first) if root.is_dir() else []
        return found

    def write_info(self, version, text):
        write_text(Path(version) / HISTORY_INFO, text)

    def read_info(self, version, default=None):
        return _read(Path(version) / HISTORY_INFO, default)

    def keep_last(self, page, keep):
        """Only the last `keep` versions (at least one) stay."""

        versions = self.versions(page)
        for old in versions[:max(0, len(versions) - max(1, int(keep)))]:
            shutil.rmtree(old, ignore_errors=True)
