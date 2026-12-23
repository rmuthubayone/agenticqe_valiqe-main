"""
App data: what the platform knows about each application, read from crawl
outputs and test results (Application portfolio 4.1.1, Application map 4.3.2).

Crawl sources: a crawler output folder is any folder holding run_summary.json,
site.json or page folders with crawl_report.json - under agent/output/crawl
(<app>, <app>_<env>, <app>_<identity>) or under the scans folder (a crawl
written with --out agent/input/pages/<app>). The newest is used unless a
source is chosen.

Tests belong to the application data/test_apps.json names for them ({test:
app}: a test case created or uploaded under the selected application is
recorded for it, and "Add to <app>" records one). A test the record does not
name belongs to the application its URLs point at (a URL in the objective or
steps with a host the application crawls: start URL, allowed domains,
environment URLs); a test naming no known host is "unassigned".

Coverage counts the crawled states a test's route passes through
(run_report.json step_states, else crawl_route: "step 3: home-popups state 5
..."): evidence of what the tests touch, not of what they verify. The steps
a route found no crawled state for are the crawl's gaps the tests found
(Crawl completeness): grouped by the state they start after, so one
recording or a deeper crawl from there covers every test that stops there.

Usage:
    data = AppData(paths, apps, commands, settings)
    data.portfolio(); data.pages("shop", q="boots"); data.page("shop", None, "home")
"""

import atexit
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

from qeip import map_screens
from qeip.apps import crawler_constants
from qeip import job_result
from qeip.config import read_json, write_json


ROUTE_STATE = re.compile(r"([\w\-.]+) state (\d+)")
URL = re.compile(r"https?://[^\s\"'<>)]+")
IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
LISTED_STATUSES = ("crawled", "failed")
FAILED_RESULTS = set(job_result.FAILED_RUNS)
# A failed page the site itself breaks (no such page, a redirect off the allowed domains):
# crawling it again fails again - a finding (Crawl health), not work left for the crawl.
SITE_BROKEN = re.compile(r"HTTP 4\d\d|outside allowed_domains")


def _host(url):
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _site(url):
    """host:port when the URL names a port (two applications on one host: localhost:5173 and localhost:5174),
    else the host."""
    try:
        parsed = urlparse(url)
        host, port = (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        return ""
    return f"{host}:{port}" if host and port else host


# ============================================================
# Cached JSON reads (site.json of a large crawl is several MB)
# ============================================================

CACHE_ENTRIES = 400                 # files kept read (the least recently used go first: ARC-07)
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _stamp(path):
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def page_file_stamps(folder, names=("crawl_report.json",)):
    """((page folder, (stamp of each named file, None when missing)), ...) of a crawl's page folders that have
    any of the files: the key of a summary made from those files. A file rewritten inside its page folder (in
    place or by a rename) leaves the crawl folder's own stamp unchanged, so the folder's stamp is no key (NEW-198)."""
    out = []
    try:
        children = sorted((c.name, c.path) for c in os.scandir(folder) if c.is_dir())
    except OSError:
        return ()
    for name, path in children:
        stamps = tuple(_stamp(os.path.join(path, file)) for file in names)
        if any(stamps):
            out.append((name, stamps))
    return tuple(out)


def stamp_digest(value):
    """A short text standing for a stamp (page_file_stamps) where a key must stay small (a cache file's own stamp)."""
    import hashlib
    return hashlib.sha1(json.dumps(value, default=str).encode("utf-8")).hexdigest()[:16]


# Small values made from a file (a test case's step count and problems, the URLs it names, a run report's
# result): one per test, so many more are kept than whole files - a list of thousands of tests would otherwise
# push its own entries out of the cache on every request (BUG-49).
SUMMARY_ENTRIES = 50000
_SUMMARIES = OrderedDict()
_MAKING = {}                        # (key, stamp) -> Event: a value one request is making, the others wait for it


# ------------------------------------------------------------
# Summaries kept on disk (NEW-198): a portal started again finds the values it made before
# ------------------------------------------------------------

class DiskSummaries:
    """
    Values made from files (a test case's URLs, a crawl's state index, a crawl's page list), kept beside the
    in-memory caches in the portal's own cache folder (<data>/cache/map/<kind>.json - never in a crawl folder),
    each with the stamps of the files it was made from: a restart reuses a value while its files are unchanged and
    makes it again when they changed. Loaded once per kind; written a moment after new values (one write for many).
    Unbound (no folder: a test, a script), nothing is kept on disk.
    """

    WRITE_AFTER_S = 2.0
    MAX_KEYS = 20000              # per kind: the oldest keys go first

    def __init__(self):
        self.folder = None
        self.kinds = {}               # kind -> OrderedDict {key: [stamp, value]}
        self.dirty = set()
        self.lock = threading.Lock()
        self.writing = threading.Lock()   # one flush at a time: a flush called while another writes waits for it
        self.timer = None

    def bind(self, folder):
        if not getattr(self, "_at_exit", False):
            atexit.register(self.flush)         # values made just before the portal stops are kept too
            self._at_exit = True
        with self.lock:
            if self.folder != (Path(folder) if folder else None):
                self.folder, self.kinds, self.dirty = (Path(folder) if folder else None), {}, set()

    @staticmethod
    def plain(value):
        """A value as JSON keeps it (tuples as lists), what a stored stamp is compared with."""
        return json.loads(json.dumps(value))

    def _kind(self, kind):
        found = self.kinds.get(kind)
        if found is None:
            data = read_json(self.folder / f"{kind}.json", {}) if self.folder else {}
            found = self.kinds[kind] = OrderedDict(data if isinstance(data, dict) else {})
        return found

    def get(self, kind, key, stamp):
        """The stored value of key while its stamp is unchanged, else None."""
        if self.folder is None:
            return None
        with self.lock:
            hit = self._kind(kind).get(str(key))
        return hit[1] if isinstance(hit, list) and len(hit) == 2 and hit[0] == self.plain(stamp) else None

    def put(self, kind, key, stamp, value):
        if self.folder is None:
            return
        with self.lock:
            entries = self._kind(kind)
            entries[str(key)] = [self.plain(stamp), self.plain(value)]
            entries.move_to_end(str(key))
            while len(entries) > self.MAX_KEYS:
                entries.popitem(last=False)
            self.dirty.add(kind)
            if self.timer is None:
                self.timer = threading.Timer(self.WRITE_AFTER_S, self.flush)
                self.timer.daemon = True
                self.timer.start()

    def flush(self):
        """Writes the kinds with new values (also called at once by a test or at exit). It returns only when
        everything new is on disk, also what the timer's flush was still writing: a flush that found nothing
        left to write used to return while that write ran, and a restart read the files too soon."""
        with self.writing:
            with self.lock:
                self.timer = None
                work = [(kind, dict(self.kinds[kind])) for kind in self.dirty if kind in self.kinds]
                self.dirty = set()
                folder = self.folder
            for kind, entries in work:
                try:
                    write_json(folder / f"{kind}.json", entries)
                except OSError:
                    pass                  # a cache: the next restart makes the value again


DISK = DiskSummaries()

SLOW_MAP_S = 5.0                     # a map answer slower than this says in the server log where its time went
_LOG = logging.getLogger("valiqe.request")     # the server log (qeip/server_log.py)


def note_slow(what, app, parts):
    """NEW-198: a slow map answer's parts ([(part, seconds)]) in the server log - the first load after a restart
    names the part that held it."""
    total = sum(seconds for _, seconds in parts)
    if total >= SLOW_MAP_S:
        _LOG.warning("slow %s of %s: %.1f s - %s", what, app, total,
                     ", ".join(f"{part} {seconds:.1f} s" for part, seconds in parts))


def _cached(key, stamp, make, cache=None, limit=None, disk=None, restore=None):
    """make()'s value for key while stamp is unchanged; at most CACHE_ENTRIES values kept (the summary
    cache: SUMMARY_ENTRIES). Requests asking at once for a value not kept yet make it once. disk: the
    kind under which the value is also kept on disk (DISK, NEW-198) - found there after a restart while
    stamp is unchanged; restore: the value as made from its JSON form (a tuple, int keys)."""
    cache = _CACHE if cache is None else cache
    limit = limit or CACHE_ENTRIES
    making = (id(cache), key, stamp)
    while True:
        with _CACHE_LOCK:
            hit = cache.get(key)
            if hit and hit[0] == stamp:
                cache.move_to_end(key)
                return hit[1]
            other = _MAKING.get(making)
            if other is None:
                mine = _MAKING[making] = threading.Event()
                break
        other.wait(30)
        with _CACHE_LOCK:
            hit = cache.get(key)
            if not (hit and hit[0] == stamp) and _MAKING.get(making) is other:
                _MAKING.pop(making, None)       # that request failed or is stuck: make it here
    try:
        stored = DISK.get(disk, key, stamp) if disk else None
        if stored is not None:
            value = restore(stored) if restore else stored
        else:
            value = make()
            if disk:
                DISK.put(disk, key, stamp, value)
        with _CACHE_LOCK:
            cache[key] = (stamp, value)
            cache.move_to_end(key)
            while len(cache) > limit:
                cache.popitem(last=False)
        return value
    finally:
        with _CACHE_LOCK:
            _MAKING.pop(making, None)
        mine.set()


def cached_json(path):
    """The file's JSON, read again only when it changed. Shared between callers: never change it."""
    stamp = _stamp(path)
    if stamp is None:
        return None
    return _cached(str(path), stamp, lambda: read_json(path, None))


def cached_summary(path, kind, make, version=None):
    """make(path)'s small value (a summary of the file, kept per kind), made again only when the file changed
    (modified time and size) or version (what make depends on besides the file: the module that reads it)
    differs; None when the file is missing. Shared between callers: never change it."""
    stamp = _stamp(path)
    if stamp is None:
        return None
    return _cached(f"{kind}:{path}", (stamp, version), lambda: make(path), _SUMMARIES, SUMMARY_ENTRIES)


def _test_urls(test_file):
    """The URLs a test case names, read again only when its file changed (the project check reads every
    test's on each request)."""
    stamp = _stamp(test_file)
    if stamp is None:
        return ()

    def read():
        case = read_json(test_file, {}) or {}
        return tuple(URL.findall(json.dumps(case, ensure_ascii=False)))

    return _cached(f"urls:{test_file}", stamp, read, _SUMMARIES, SUMMARY_ENTRIES, disk="test_urls", restore=tuple)


# ============================================================
# Plain words for the map (a crawl's error, a state's change)
# ============================================================

_FAILURES = (
    (re.compile(r"went to (\S+?),? outside allowed_domains"), lambda m: f"it goes off the site (to {_host(m.group(1)) or m.group(1)})"),
    (re.compile(r"HTTP (404|410)"), lambda m: f"the page does not exist (HTTP {m.group(1)})"),
    (re.compile(r"HTTP (\d{3})"), lambda m: f"the server answered HTTP {m.group(1)}"),
    (re.compile(r"page is empty"), lambda m: "the page opened empty"),
    (re.compile(r"journey (\S+) broke at step (\d+)"), lambda m: f"journey {m.group(1)} stopped at step {m.group(2)}"),
    (re.compile(r"could not run (\w+)"), lambda m: f"a step on the way to the page could not be repeated ({m.group(1)})"),
    (re.compile(r"PageFrozen|does not respond"), lambda m: "the page stopped responding"),
    (re.compile(r"net::(\w+)"), lambda m: f"network error ({m.group(1)})"),
    (re.compile(r"[Tt]imeout"), lambda m: "it timed out"),
)


def first_screenshot(page_folder):
    """A page folder's first screenshot: screenshots/1.jpg (the crawler's JPEG), else 1.png (older crawls); None."""
    for name in ("1.jpg", "1.png"):
        shot = Path(page_folder) / "screenshots" / name
        if shot.exists():
            return shot
    return None


def failure_text(error):
    """A crawl error in plain words ('RestoreError: HTTP 404 for ...' -> 'the page does not exist (HTTP 404)')."""
    if not error:
        return None
    for pattern, text in _FAILURES:
        found = pattern.search(str(error))
        if found:
            return text(found)
    first = re.split(r"(?<=[.:])\s", str(error).split(": ", 1)[-1])[0]
    return first[:120]


def change_text(effects):
    """What an action changed on the page, from its transition's effects ("opened a dialog, 8 elements shown")."""
    if not isinstance(effects, dict):
        return None
    parts = []
    if effects.get("navigated") or effects.get("left_page"):
        parts.append("went to another page")
    elif effects.get("url_changed"):
        parts.append("changed the URL")
    if effects.get("dialog_opened"):
        parts.append("opened a dialog")
    if effects.get("dialog_closed"):
        parts.append("closed a dialog")
    for key, word in (("added", "shown"), ("removed", "hidden"), ("changed", "changed")):
        count = len(effects.get(key) or [])
        if count:
            parts.append(f"{count} element{'s' if count != 1 else ''} {word}")
    if effects.get("opened_tabs"):
        parts.append("opened a tab")
    return ", ".join(parts) or None


def state_origin(state, origin, scan_only, report):
    """How a state was found: scanned from a browser tab, the page as opened, reached by an action."""
    source = origin.get("source")
    if source == "tab" or (state.get("n") == 1 and report.get("source") == "tab"):
        return "scanned from a browser tab"
    if source:
        return f"added from a page scan ({source})"
    if scan_only:
        return "the page as opened (scan only: no actions tried)"
    return "the page as opened" if not state.get("reached_by") else "reached by an action"


# ============================================================
# A build's route: the states it passes through, the gaps it found
# ============================================================

# start: before any step is placed (the state the test starts in: a first
# visit); unreached: crawled, but on a page no crawled link or action of the
# state before leads to; not_crawled: in no crawled state.
GAP_KINDS = ("start", "unreached", "not_crawled")


def route_entries(report):
    """[{page, n, state_id, step}] the build's steps are placed in: its step_states, else its crawl_route lines
    (no state_id there)."""
    if report.get("step_states"):
        return [{"page": s["page"], "n": s["n"], "state_id": s.get("state_id"), "step": s.get("step")}
                for s in report["step_states"] if s.get("scan") and s.get("page")]
    found = []
    for line in report.get("crawl_route") or []:
        # The state a step is placed in comes first; a gap's line names only where it nearly is.
        text = str(line)
        if "not in any crawled state" in text or "in no state the route reaches" in text:
            continue
        found += [{"page": page, "n": n, "state_id": None, "step": None} for page, n in ROUTE_STATE.findall(text)[:1]]
    return found


def route_states(report):
    """(page, state n) the build's steps are placed in: its step_states, else its crawl_route lines."""
    return [(e["page"], e["n"]) for e in route_entries(report)]


def route_gaps(report, descriptions=None):
    """
    The runs of a build's steps the crawl has no state for, from its
    run_report.json step_states (crawl_scans.select_for_test):
    [{"steps", "first", "from", "to", "shown_on", "kind"}]. from / to: the
    placed state before / after ({"page", "n"}; None: the test's start /
    end); first: the first step's description; shown_on: the states of
    pages nothing on the route leads to that show a step; kind: GAP_KINDS.
    A step the supervisor took out of its state ("unplaced") is a gap too.
    """
    gaps, gap, before = [], None, None
    for state in report.get("step_states") or []:
        if state.get("scan"):
            if gap is not None:
                gap["to"] = {"page": state.get("page"), "n": state.get("n")}
                gaps.append(gap)
                gap = None
            before = {"page": state.get("page"), "n": state.get("n")}
            continue
        if "closest" not in state and "unplaced" not in state:
            continue
        if gap is None:
            gap = {"steps": [], "from": before, "to": None, "shown_on": []}
        gap["steps"].append(state.get("step"))
        if state.get("unreached"):
            gap["shown_on"].append({k: state["unreached"].get(k) for k in ("page", "n")})
    if gap is not None:
        gaps.append(gap)
    for gap in gaps:
        gap["kind"] = "start" if gap["from"] is None else "unreached" if gap["shown_on"] else "not_crawled"
        gap["first"] = (descriptions or {}).get(str(gap["steps"][0]))
    return gaps


# ============================================================
# AppData
# ============================================================

class AppData:
    def __init__(self, paths, apps, commands, settings):
        self.paths = paths
        self.apps = apps
        self.commands = commands
        self.settings = settings
        self.run_history = None    # set by the platform: the run history the KPI screen and the portfolio read
        self.quarantined = None       # set by the platform: flakiness.quarantined, the tests left out of every pass figure (PF-C)
        self.pending_rebuilds = None  # set by the platform: page_scans.pending_rebuilds, the one list of tests needing a rebuild
        from qeip.built_tests import BuiltTests
        self.built = BuiltTests(paths)   # NEW-151: the platform's shared one (is a test built, in its project's framework)
        DISK.bind(paths.data / "cache" / "map")     # NEW-198: the map's summaries kept on disk, the portal's own
        from qeip.page_type_fixes import PageTypeFixes
        self.type_fixes = PageTypeFixes(paths, apps)    # NEW-217: page types a person corrected on the map

    @property
    def owners_file(self):
        return self.paths.project_data / "test_apps.json"     # the workspace's own, if it has one

    # ---------------- crawl sources ----------------

    def _roots(self):
        roots = [self.paths.crawl_out, self.commands.scans_dir()]
        out = []
        for r in roots:
            if r.is_dir() and r.resolve() not in [x.resolve() for x in out]:
                out.append(r)
        return out

    @staticmethod
    def is_crawl(folder):
        if (folder / "run_summary.json").exists() or (folder / "site.json").exists():
            return True
        return any(p.is_file() for p in folder.glob("*/crawl_report.json"))

    def sources(self, app):
        """Crawl output folders of an application, newest first."""
        found = []
        for root in self._roots():
            for folder in root.iterdir():
                if not folder.is_dir():
                    continue
                if folder.name != app and not folder.name.startswith(app + "_"):
                    continue
                if not self.is_crawl(folder):
                    continue
                marker = folder / "run_summary.json"
                if not marker.exists():
                    marker = folder / "site.json" if (folder / "site.json").exists() else folder
                summary = cached_json(folder / "run_summary.json") or {}
                found.append({"id": self.paths.rel(folder).replace("\\", "/"), "folder": folder,
                              "at": marker.stat().st_mtime,      # (pages and states: app_figures.page_counts, never run_summary.json)
                              "minutes": summary.get("wall_minutes"),
                              "site_mode": (folder / "site.json").exists()})
        found.sort(key=lambda s: s["at"], reverse=True)
        return found

    def source(self, app, source_id=None):
        sources = self.sources(app)
        if not sources:
            return None
        if source_id:
            for s in sources:
                if s["id"] == source_id:
                    return s
            raise KeyError(source_id)
        return sources[0]

    # ---------------- pages and states (4.3.2) ----------------

    def page_entries(self, src):
        """The crawl's pages as the map lists them: one entry per page folder. Kept per change of site.json and
        of every page's crawl_report.json (a page added, removed, or its report written again in place - a page
        site.json does not list, a crawl without site.json, is read from its report), also on disk (NEW-198), and of
        the types a person's corrections gave its pages (NEW-217: type_fixes, kept in the portal's own data).
        A page's page_type is the corrected one; corrected_from: the one the crawl gave it."""
        folder = src["folder"]
        stamp = (_stamp(folder / "site.json") if src["site_mode"] else None, page_file_stamps(folder),
                 self.type_fixes.stamp(folder))
        return _cached(("entries", str(folder)), stamp, lambda: self.corrected_entries(src, self._read_page_entries(src)),
                       disk="page_entries")

    # The one reader of a page's type in the portal (NEW-217, NEW-223): every screen and summary that shows or groups
    # by a crawled page's type reads it through these, never page_type straight from crawl_report.json or site.json.

    def corrected_types(self, src):
        """{page folder: the type a person's corrections gave it} of the crawl as it is now; {} none (NEW-217)."""
        return (self.type_fixes.kept(src["folder"]) or {}).get("types") or {}

    def types_stamp(self, folder):
        """What a summary made with the corrected types is kept by: it changes with each correction (NEW-217)."""
        return stamp_digest(self.type_fixes.stamp(folder))

    def corrected_entries(self, src, entries):
        """The entries with the page types a person's corrections gave them (NEW-217), the crawl's own kept apart."""
        types = self.corrected_types(src)
        if not types:
            return entries
        return [dict(e, page_type=types[e.get("folder")], corrected_from=e.get("page_type"))
                if e.get("folder") in types else e for e in entries]

    def corrected_type(self, src, folder, page_type, types=None):
        """A page's type with a person's corrections (NEW-217): the corrected one, else the crawl's (page_type).
        types: corrected_types(src) read once by a caller that asks for many pages."""
        return (self.corrected_types(src) if types is None else types).get(folder, page_type)

    def _read_page_entries(self, src):
        folder = src["folder"]
        site = cached_json(folder / "site.json") if src["site_mode"] else None
        if isinstance(site, list):
            # a page reached at several URLs is listed once per URL: one row per folder,
            # the last entry wins (a retry after a failure), the other URLs kept
            by_folder = {}
            for e in site:
                if not isinstance(e, dict) or e.get("status") not in LISTED_STATUSES:
                    continue
                key = e.get("folder") or e.get("name")
                urls = by_folder[key]["urls"] if key in by_folder else []
                if e.get("url") and e["url"] not in urls:
                    urls = urls + [e["url"]]
                by_folder[key] = dict(e, urls=urls)
            # A page folder site.json no longer lists (a later run of the crawl did not reach it, so
            # its site.json left it out) is still a page of the crawl: test routes use it.
            for child in sorted(os.scandir(folder), key=lambda d: d.name):
                if child.is_dir() and child.name not in by_folder and os.path.exists(os.path.join(child.path, "crawl_report.json")):
                    by_folder[child.name] = dict(self._report_entry(Path(child.path)), not_in_site=True)
            return list(by_folder.values())
        return [self._report_entry(report.parent) for report in sorted(folder.glob("*/crawl_report.json"))]

    @staticmethod
    def _report_entry(page_folder):
        """A page's map entry from its own crawl_report.json (a crawl without site.json, a folder it does not list)."""
        r = cached_json(page_folder / "crawl_report.json") or {}
        return {"name": r.get("page") or page_folder.name, "folder": page_folder.name,
                "display_name": r.get("display_name"), "url": r.get("entry_url"),
                "status": "failed" if r.get("error") or r.get("finished") is False else "crawled",
                "reason": r.get("error"), "states": r.get("states"), "transitions": r.get("transitions"),
                "duration_s": r.get("duration_s"), "page_type": r.get("page_type"), "light": r.get("light"),
                "captured": bool(r.get("captured"))}

    # A page's kind on the map: crawled fully (states and actions), its scan only, or failed.
    KINDS = ("full", "scan", "failed")
    SORTS = ("tests", "states", "actions", "linked", "name")

    def _page_summary(self, src):
        """{folder: what was done on the page} (crawler page_summary.json), {} for a crawl written before it."""
        data = cached_json(src["folder"] / "page_summary.json")
        return data if isinstance(data, dict) else {}

    SITE_WIDE_SHARE = 0.5      # a page more than half the pages link to: the site's header / footer links to it

    def _site_wide(self, summary):
        """The pages most pages link to (site navigation: help, bag, sign in): left out of the link table."""
        back = self._linked_from(summary)
        return {f for f, sources in back.items() if len(sources) > self.SITE_WIDE_SHARE * max(len(summary), 1)}

    @staticmethod
    def _links_out(summary):
        """{folder: the pages it links to}: the page summary's links_to, and a page a test run captured as a link
        from the page the test was on before it (its "reached_from")."""
        out = {folder: list((page or {}).get("links_to") or []) for folder, page in summary.items()}
        for folder, page in summary.items():
            for before in (page or {}).get("reached_from") or []:
                if before in out and folder not in out[before]:
                    out[before].append(folder)
        return out

    @staticmethod
    def _run_links(summary):
        """{(from folder, to folder)}: the links only a test run found (a captured page's reached_from)."""
        return {(before, folder) for folder, page in summary.items() for before in (page or {}).get("reached_from") or []
                if before in summary and folder not in ((summary.get(before) or {}).get("links_to") or [])}

    def _linked_from(self, summary):
        """{folder: the pages linking to it}, from the page summary's links (and the pages runs captured)."""
        key = id(summary)
        hit = getattr(self, "_linked_cache", None)
        if hit and hit[0] == key:
            return hit[1]
        back = {}
        for folder, targets in self._links_out(summary).items():
            for target in targets:
                back.setdefault(target, []).append(folder)
        self._linked_cache = (key, back)
        return back

    @staticmethod
    def _kind(entry, page):
        if entry.get("status") == "failed":
            return "failed"
        return "scan" if entry.get("light") or (page or {}).get("light") or (page or {}).get("scan_only") else "full"

    def find_pages(self, app, source_id=None, q=None, limit=12):
        """Pages whose name, URL or type has `q`: names only, for a page picker (no counts, no tests)."""
        src = self.source(app, source_id)
        if src is None:
            return {"pages": [], "total": 0}
        type_names = self._type_names(src)
        q = (q or "").lower().strip()
        rows = []
        for e in self.page_entries(src):
            text = (f"{e.get('display_name') or ''} {e.get('name', '')} {e.get('url', '')} "
                    f"{e.get('page_type', '')} {type_names.get(e.get('page_type'), '')}").lower()
            if q and q not in text:
                continue
            rows.append({"folder": e.get("folder") or e.get("name"), "name": e.get("name"),
                         "display_name": e.get("display_name"), "type_name": type_names.get(e.get("page_type"))})
        rows.sort(key=lambda r: (r["display_name"] or r["name"] or "").lower())
        return {"pages": rows[:limit], "total": len(rows)}

    def pages(self, app, source_id=None, q=None, status=None, page_type=None, offset=0, limit=100,
              tested=False, sort=None):
        """
        status: a kind (full, scan, failed) or "gaps" (crawled fully, something left);
        tested: only pages on test routes; sort: SORTS (default tests).
        """
        times = [time.perf_counter()]
        src = self.source(app, source_id)
        if src is None:
            return {"app": app, "source": None, "sources": [_public(s) for s in self.sources(app)] if app else [],
                    "pages": [], "total": 0, "how_to_crawl": self._how_to_crawl(app)}
        times.append(time.perf_counter())
        by_app = self.tests_by_app()
        times.append(time.perf_counter())
        covered = self.covered_with_carried(app, by_app)[0]
        times.append(time.perf_counter())
        entries = self.page_entries(src)
        times.append(time.perf_counter())
        type_names = self._type_names(src)
        summary_pages = self._page_summary(src)
        linked = self._linked_from(summary_pages)
        types = {}
        for e in entries:
            if e.get("page_type"):
                types[e["page_type"]] = types.get(e["page_type"], 0) + 1
        q = (q or "").lower().strip()
        rows, all_rows = [], []
        for e in entries:
            folder = e.get("folder") or e.get("name")
            page = summary_pages.get(folder) or {}
            actions = page.get("actions") or {}
            row = {"name": e.get("name"), "display_name": e.get("display_name"), "folder": folder,
                   "url": e.get("url"), "type_name": type_names.get(e.get("page_type")),
                   "other_urls": len(e.get("urls") or []) - 1 if e.get("urls") else 0,
                   "status": e.get("status"), "kind": self._kind(e, page),
                   "reason": e.get("reason"), "reason_text": failure_text(e.get("reason") or page.get("error")),
                   "states": e.get("states"),
                   "actions": actions, "actions_tried": sum(actions.values()) if page else None,
                   "links": page.get("links") if page else None, "skipped": page.get("skipped") if page else None,
                   "complete": page.get("complete"), "source": page.get("source"),
                   "links_to": len(page.get("links_to") or []), "linked_from": len(linked.get(folder) or []),
                   "page_type": e.get("page_type"), "type_corrected": "corrected_from" in e,     # NEW-217
                   "light": e.get("light"), "captured": self._snapshot(e, page),
                   "duration_s": e.get("duration_s"), "covered": len(covered.get(folder, ()))}
            all_rows.append(row)
            if status in self.KINDS and row["kind"] != status:
                continue
            if status == "gaps" and not (row["kind"] == "full" and row["complete"] is False):
                continue
            if tested and not row["covered"]:
                continue
            if page_type and e.get("page_type") != page_type:
                continue
            if q and q not in (f"{e.get('display_name') or ''} {e.get('name', '')} {e.get('url', '')} "
                               f"{e.get('page_type', '')} {type_names.get(e.get('page_type'), '')}").lower():
                continue
            rows.append(row)
        name = lambda r: (r["display_name"] or r["name"] or "").lower()
        sort = sort if sort in self.SORTS else "tests"
        keys = {"tests": lambda r: (r["kind"] == "failed", -(r["covered"] or 0), -(r["states"] or 0), name(r)),
                "states": lambda r: (-(r["states"] or 0), name(r)),
                "actions": lambda r: (-(r["actions_tried"] or 0), name(r)),
                "linked": lambda r: (-r["linked_from"], name(r)),
                "name": name}
        rows.sort(key=keys[sort])
        total = len(rows)
        page_rows = rows[offset:offset + limit]
        for row in page_rows:
            row["thumb"] = self._first_screenshot(src, row["folder"])
        crawl_rows = [r for r in all_rows if not r["captured"]]       # NEW-200: a test run's snapshot is no crawled page
        kinds = {kind: sum(1 for r in crawl_rows if r["kind"] == kind) for kind in self.KINDS}
        from qeip import app_figures
        counts = app_figures.page_counts(self, src)[1]      # the one count of pages and states (PF-C)
        summary = {"pages": counts["pages"], "full": kinds["full"], "scan": kinds["scan"], "failed": counts["failed"],
                   "crawled": kinds["full"] + kinds["scan"], "snapshots": counts["snapshots"],
                   "gaps": sum(1 for r in crawl_rows if r["kind"] == "full" and r["complete"] is False),
                   "states": counts["states"],
                   "actions": {status: sum((r["actions"] or {}).get(status, 0) for r in crawl_rows)
                               for status in ("ok", "no_change", "failed")},
                   "pages_with_tests": sum(1 for r in crawl_rows if r["covered"]),
                   "has_page_summary": bool(summary_pages)}
        times.append(time.perf_counter())
        note_slow("map page list", app, list(zip(("finding the crawl", "the tests of each application",
                                                  "the states the tests pass", "the crawl's pages", "the rows"),
                                                 (b - a for a, b in zip(times, times[1:])))))
        return {"app": app, "source": _public(src), "sources": [_public(s) for s in self.sources(app)],
                "summary": summary, "page_types": sorted(types.items(), key=lambda t: -t[1]),
                "type_names": {t: type_names[t] for t in types if type_names.get(t)},
                "pages": page_rows, "total": total, "offset": offset, "limit": limit}

    def _how_to_crawl(self, app):
        """What the empty map says: how this application gets a crawl (its config, the ways to add pages)."""
        try:
            cfg = self.apps.raw_config(app)
        except (KeyError, ValueError):
            cfg = None
        return {"has_config": cfg is not None, "start_url": (cfg or {}).get("start_url"),
                "site_mode": bool((cfg or {}).get("site"))}

    def _type_names(self, src):
        """{page type: its name} from the crawl's page_types.json (named by code, the model or a person)."""
        names = cached_json(src["folder"] / "page_types.json")
        out = ({k: v.get("name") for k, v in names.items() if isinstance(v, dict) and v.get("name")}
               if isinstance(names, dict) else {})
        # the names of the types a person's corrections made or emptied (NEW-217), as a build names them
        return {**out, **((self.type_fixes.kept(src["folder"]) or {}).get("names") or {})}

    def _first_screenshot(self, src, folder):
        shot = first_screenshot(src["folder"] / folder)
        return self.paths.rel(shot).replace("\\", "/") if shot else None

    def _names_of(self, src):
        """{folder: its readable name} of the crawl's pages (site.json display_name, else the folder)."""
        return {e.get("folder"): e.get("display_name") or e.get("folder")
                for e in self.page_entries(src) if e.get("folder")}

    def page(self, app, source_id, folder_name):
        src = self.source(app, source_id)
        if src is None:
            raise KeyError(app)
        folder = (src["folder"] / folder_name).resolve()
        if src["folder"].resolve() not in folder.parents or not folder.is_dir():
            raise KeyError(folder_name)
        report = cached_json(folder / "crawl_report.json") or {}
        states = cached_json(folder / "states.json") or []
        transitions = cached_json(folder / "transitions.json") or []
        by_id = {t.get("id"): t for t in transitions if isinstance(t, dict)}
        covered = self.covered_states(app).get(folder_name, {})
        cov = report.get("coverage") or {}
        scan_only = bool(cov.get("scan_only") or report.get("light"))
        first = next((s for s in states if isinstance(s, dict)), {}) if isinstance(states, list) else {}
        out_states = []
        for s in states if isinstance(states, list) else []:
            if not isinstance(s, dict):
                continue
            t = by_id.get(s.get("reached_by")) or {}
            action = t.get("action") or {}
            shot = folder / s["screenshot"] if s.get("screenshot") else None
            origin = s.get("replaced_by") or s.get("added_by") or {}
            out_states.append({
                "n": s.get("n"), "state_id": s.get("state_id"), "url": s.get("url"),
                "title": s.get("title"), "note": s.get("note"), "depth": s.get("depth"), "left_page": s.get("left_page"),
                "reached_by": " ".join(str(x) for x in (action.get("type"), action.get("name") or
                                                        action.get("selector"), action.get("value"))
                                       if x) or None,
                "change": change_text(t.get("effects")) if t else None,
                "how": state_origin(s, origin, scan_only, report),
                "other_title": bool(s.get("title") and first.get("title") and s["title"] != first["title"]),
                "other_url": bool(s.get("url") and first.get("url") and s["url"] != first["url"]),
                "screenshot": self.paths.rel(shot).replace("\\", "/") if shot and shot.exists() else None,
                "scan": self.paths.rel(folder / s["scan"]).replace("\\", "/") if s.get("scan") else None,
                "tests": sorted(covered.get(s.get("n"), []))})
        statuses = {}
        for t in transitions:
            if isinstance(t, dict):
                statuses[t.get("status")] = statuses.get(t.get("status"), 0) + 1
        actions = {k: v for k, v in statuses.items() if k not in ("link", "skipped")}
        summary_pages = self._page_summary(src)
        names = self._names_of(src)
        mine = summary_pages.get(folder_name) or {}
        linked = self._linked_from(summary_pages).get(folder_name) or []
        site_wide = self._site_wide(summary_pages)
        neighbours = lambda folders: [{"folder": f, "name": names.get(f, f)} for f in sorted(folders, key=lambda f: names.get(f, f).lower())]
        links_to = self._links_out({**summary_pages, folder_name: mine}).get(folder_name) or []
        kind = self.corrected_type(src, folder_name, report.get("page_type"))       # NEW-217
        return {"app": app, "source": _public(src), "page": folder_name,
                "label": report.get("label") or report.get("page"), "entry_url": report.get("entry_url"),
                "display_name": report.get("display_name"),
                "page_type": kind, "type_name": self._type_names(src).get(kind),
                "finished": report.get("finished"),
                "error": report.get("error"), "error_text": failure_text(report.get("error")),
                "duration_s": report.get("duration_s"),
                "kind": "failed" if report.get("error") or report.get("finished") is False else "scan" if scan_only else "full",
                "scan_source": report.get("source"), "adopted_at": report.get("adopted_at"),
                "identity": report.get("identity"),
                "coverage": {"complete": cov.get("complete"), "why": cov.get("why"),
                             "actions_not_tried": cov.get("actions_not_tried")},
                "transitions": statuses, "actions": actions, "links": statuses.get("link", 0),
                "skipped": statuses.get("skipped", 0),
                "skipped_why": dict(sorted((report.get("skipped") or {}).items(), key=lambda kv: -kv[1])[:6]),
                "links_to": neighbours([f for f in links_to if f not in site_wide]),
                "site_links": neighbours([f for f in links_to if f in site_wide]),
                "linked_from": neighbours(linked), "site_wide": folder_name in site_wide,
                # a page a test run captured: the test and step, and the page the test was on before it
                "captured": {**(report.get("captured") or {}), "reached_from": neighbours(mine.get("reached_from") or [])}
                if report.get("captured") else None,
                "has_page_summary": bool(summary_pages),
                "states": out_states,
                "report": self.paths.rel(folder / "crawl_report.json").replace("\\", "/")}

    def navigation(self, app, source_id=None):
        """
        The page types and how they link (page_summary.json links_to; links to
        the pages most pages link to - the header and footer - and within a
        type left out): nodes {type, name, pages, links_to, linked_from: how
        many other types}, edges {from, to, pages: how many pages of one link
        to the other, of: the pages of from, targets: how many pages of to are
        linked, example: {from, to} a page of each}, the most linking first;
        site_wide [{folder, name, linked_from}].
        NEW-200: a test run's snapshot that joins a crawled page's screen is no page here: its links are that page's.
        """
        src = self.source(app, source_id)
        if src is None:
            raise KeyError(app)
        summary_pages = self._page_summary(src)
        entries = {e.get("folder"): e for e in self.page_entries(src) if e.get("folder")}
        host = self._screen_join(app, entries, summary_pages)[2]
        on = lambda f: host.get(f, f)
        type_names = self._type_names(src)
        type_of = {folder: e.get("page_type") for folder, e in entries.items() if e.get("page_type") and on(folder) == folder}
        nodes = {}
        for folder, kind in type_of.items():
            nodes.setdefault(kind, {"type": kind, "name": type_names.get(kind) or kind, "pages": 0})["pages"] += 1
        links = {}                     # (from type, to type): {"sources": pages linking, "targets": pages linked}
        site_wide = self._site_wide(summary_pages)
        links_out, run_links = self._links_out(summary_pages), self._run_links(summary_pages)
        for folder in sorted(summary_pages):
            source = type_of.get(on(folder))
            if not source:
                continue
            for target in links_out.get(folder) or []:
                kind = type_of.get(on(target))
                if target in site_wide or kind in (None, source):
                    continue
                pair = links.setdefault((source, kind), {"sources": [], "targets": set(), "run": 0})
                if on(folder) not in pair["sources"]:
                    pair["sources"].append(on(folder))
                pair["targets"].add(on(target))
                pair["run"] += (folder, target) in run_links
        names = self._names_of(src)
        page = lambda f: {"folder": f, "name": names.get(f, f)}
        # run: how many of the links only a test run found (a page it captured, reached from the page before)
        edges = [{"from": s, "to": t, "pages": len(v["sources"]), "of": nodes[s]["pages"], "targets": len(v["targets"]),
                  "run": v["run"], "example": {"from": page(v["sources"][0]), "to": page(min(v["targets"]))}}
                 for (s, t), v in links.items()]
        edges.sort(key=lambda e: (-e["pages"], nodes[e["from"]]["name"].lower(), nodes[e["to"]]["name"].lower()))
        for v in nodes.values():
            v["links_to"] = sum(1 for e in edges if e["from"] == v["type"])
            v["linked_from"] = sum(1 for e in edges if e["to"] == v["type"])
        back = self._linked_from(summary_pages)
        return {"app": app, "source": _public(src), "nodes": sorted(nodes.values(), key=lambda n: -n["pages"]),
                "edges": edges, "has_page_summary": bool(summary_pages),
                "pages": sum(1 for f in summary_pages if on(f) == f),
                "site_wide": sorted(({**page(f), "linked_from": len(back.get(f) or [])} for f in site_wide),
                                    key=lambda p: (-p["linked_from"], p["name"].lower()))}

    def link_map(self, app, source_id=None):
        """
        Every screen and every link, for the link map (a dot a page, grouped by
        page type): types [{type, name, pages}] the largest first ("" = no
        page type); nodes [{f: folder, n: name, t: index in types, u: URL,
        s: its screen (index in screens), c: {test, step} when it is a screen only a test run reached, r: the
        test runs' snapshots it shows [{test, step}]}]; links [from, to, from,
        to, ...] node indexes (page_summary.json links_to, and a captured
        page reached from the page before it); run: the links of those only a
        test run found, the same way; site: the nodes most pages link to (the
        header and footer).
        NEW-200: a test run's snapshot (a captured-<test>-<step> page folder) is no dot of its own: it joins the
        screen of the crawled page it matches (map_screens.join) and its links move to that page's dot; a
        snapshot no crawled page matches is a dot of its own (c), marked unmatched in screens.
        Test coverage (FEA-02): screens [{k, x}]: k how many of the application's tests reach the screen (its
        pages on their latest builds' routes, covered_states: generated/<test>/run_report.json, and its
        snapshots' tests), x when no crawled page matches it; a node's k is its screen's (left out at none);
        coverage {tests, screens, touched, pages, snapshots, unmatched}: the application's tests, its screens,
        those the tests reach, the crawled pages, the snapshots and the screens only snapshots hold.
        """
        src = self.source(app, source_id)
        if src is None:
            raise KeyError(app)
        summary_pages = self._page_summary(src)
        touching = {folder: set().union(*states.values()) for folder, states in self.covered_states(app).items()}
        entries = {e.get("folder"): e for e in self.page_entries(src) if e.get("folder")}
        for folder in summary_pages:
            entries.setdefault(folder, {"folder": folder})
        captured, screens, host = self._screen_join(app, entries, summary_pages)
        shown = [f for f in sorted(entries) if host.get(f, f) == f]     # a crawled page, an unmatched screen's first snapshot
        type_names = self._type_names(src)
        sizes = {}
        for f in shown:
            sizes[entries[f].get("page_type") or ""] = sizes.get(entries[f].get("page_type") or "", 0) + 1
        order = sorted(sizes, key=lambda t: (-sizes[t], t == "", (type_names.get(t) or t).lower()))
        types = [{"type": t, "name": type_names.get(t) or t or "No page type", "pages": sizes[t]} for t in order]
        type_index = {t: i for i, t in enumerate(order)}
        folders = sorted(shown, key=lambda f: (type_index[entries[f].get("page_type") or ""], f))
        index = {f: i for i, f in enumerate(folders)}
        index.update({f: index[h] for f, h in host.items() if h in index})
        screen_of, screen_rows = {}, []
        for i, sc in enumerate(screens):
            tests = set()
            for f in sc["pages"] + sc["snapshots"]:
                screen_of[f] = i
                tests |= touching.get(f, set())
                if (captured.get(f) or {}).get("test"):
                    tests.add(captured[f]["test"])
            screen_rows.append({"k": len(tests), **({"x": True} if sc["unmatched"] else {})})
        nodes = []
        for f in folders:
            e = entries[f]
            node = {"f": f, "n": e.get("display_name") or e.get("name") or f,
                    "t": type_index[e.get("page_type") or ""], "u": e.get("url") or "", "s": screen_of[f]}
            if f in captured:          # a screen only a test run reached: its folder is named after the test and step
                if not e.get("display_name") and e.get("page_type"):
                    node["n"] = types[node["t"]]["name"]
                node["c"] = {"test": captured[f].get("test"), "step": captured[f].get("step")}
            snaps = [{"test": captured[s].get("test"), "step": captured[s].get("step")}
                     for s in sorted(host, key=lambda s: (str(captured[s].get("test")), int(captured[s]["step"]) if str(captured[s].get("step")).isdigit() else 0, s))
                     if host[s] == f and s != f]
            if snaps:
                node["r"] = snaps
            if screen_rows[node["s"]]["k"]:
                node["k"] = screen_rows[node["s"]]["k"]
            nodes.append(node)
        links, run, seen, seen_run = [], [], set(), set()
        run_links = self._run_links(summary_pages)
        for f, targets in self._links_out(summary_pages).items():
            if f not in index:
                continue
            for target in targets:      # a snapshot's links are its screen's dot's: each pair once, none to itself
                pair = (index[f], index.get(target))
                if pair[1] is None or pair[0] == pair[1]:
                    continue
                if pair not in seen:
                    seen.add(pair)
                    links += list(pair)
                if (f, target) in run_links and pair not in seen_run:
                    seen_run.add(pair)
                    run += list(pair)
        site = sorted({index[f] for f in self._site_wide(summary_pages) if f in index})
        return {"app": app, "source": _public(src), "has_page_summary": bool(summary_pages),
                "types": types, "nodes": nodes, "links": links, "run": run, "site": site, "screens": screen_rows,
                "coverage": {"tests": len(self.tests_by_app().get(app, [])), "screens": len(screens),
                             "touched": sum(1 for s in screen_rows if s["k"]),
                             "pages": sum(1 for f in entries if f not in captured), "snapshots": len(captured),
                             "unmatched": sum(1 for s in screen_rows if s.get("x"))}}

    def _screen_join(self, app, entries, summary_pages):
        """
        NEW-200: the crawl's screens (map_screens.join) -> ({snapshot folder: its captured {test, step}}, screens,
        {snapshot folder: the folder whose dot shows it}). entries {folder: map entry}; a snapshot shares a state
        with a crawled page when one of its state fingerprints is the page's (state_index).
        """
        captured = {f: (summary_pages.get(f) or {}).get("captured") or {} for f in entries
                    if self._snapshot(entries[f], summary_pages.get(f))}
        index = self.state_index(app)

        def shared_states(folder):
            return {page for sid in (index["by_page"].get(folder) or {}).values()
                    for page, _ in index["by_id"].get(sid) or [] if page not in captured}
        ordered = sorted(entries)
        screens, host = map_screens.join(
            [dict(entries[f], folder=f) for f in ordered if f not in captured],
            [dict(entries[f], folder=f) for f in ordered if f in captured], map_screens.template_of_url(), shared_states)
        return captured, screens, host

    @staticmethod
    def _snapshot(entry, summary_page):
        """Whether a page folder is a test run's snapshot (crawl_scans.save_captured: its report and summary say
        "captured"), not a page the crawl reached."""
        return bool((summary_page or {}).get("captured") or (entry or {}).get("captured"))

    # ---------------- crawl completeness ----------------

    def completeness(self, app, source_id=None):
        """
        What the crawl in a folder left (its coverage.json): pages with
        gaps (actions not tried: a rerun continues them), failed pages - those
        a rerun may crawl (retry) and those the site breaks (a 404, a redirect
        off the site: they fail again) - pages the run time limit left; and
        what is not crawled by the config's choice (excluded, over the
        template limit). verdict "complete" when a rerun has nothing to do.
        """
        src = self.source(app, source_id)
        if src is None:
            raise KeyError(app)
        file = src["folder"] / "coverage.json"
        cov = cached_json(file)
        out = {"app": app, "source": _public(src), "has_coverage": isinstance(cov, dict),
               "sources": [_public(s) for s in self.sources(app)], "test_gaps": self.test_gaps(app)}
        if not isinstance(cov, dict):
            return out
        names = self._names_of(src)
        summary = cov.get("summary") or {}
        not_crawled = dict(summary.get("pages_not_crawled") or {})
        left_by_time = int(not_crawled.pop("run time limit", 0) or 0)
        gaps = {}                      # a page listed twice (two URLs, a page and a flow): its larger gap
        for g in cov.get("pages_with_gaps") or []:
            if not isinstance(g, dict):
                continue
            row = {"folder": g.get("folder"), "name": names.get(g.get("folder"), g.get("page") or g.get("folder")),
                   "url": g.get("url"), "actions_not_tried": int(g.get("actions_not_tried") or 0),
                   "states_not_explored": len(g.get("states_not_explored") or []), "passes": g.get("passes"),
                   "why": g.get("why") or {}}
            key = row["folder"] or row["url"]
            if key not in gaps or row["actions_not_tried"] > gaps[key]["actions_not_tried"]:
                gaps[key] = row
        gaps = sorted(gaps.values(), key=lambda g: (-g["actions_not_tried"], str(g["name"]).lower()))
        failed = list({f.get("folder") or f.get("url"): {
            "folder": f.get("folder"), "name": names.get(f.get("folder"), f.get("page") or f.get("folder")),
            "url": f.get("url"), "error": f.get("error"), "error_text": failure_text(f.get("error")),
            "site_broken": bool(SITE_BROKEN.search(str(f.get("error") or "")))}
            for f in cov.get("pages_failed") or [] if isinstance(f, dict)}.values())
        failed.sort(key=lambda f: (f["site_broken"], str(f["error_text"] or ""), str(f["name"]).lower()))
        retry = sum(1 for f in failed if not f["site_broken"])
        full = [p.get("folder") for p in (cov.get("pages_complete") or []) + (cov.get("pages_with_gaps") or [])
                if isinstance(p, dict) and p.get("folder")]
        with_gaps = {g["folder"] for g in gaps}
        states = self._state_coverage(src, full, self._depth_now(app))
        deeper = [f for f in states.pop("deeper_pages") if f not in with_gaps]   # complete at the old depth limit
        pending = len(gaps) + len(deeper) + retry + left_by_time
        folders = lambda key: {p.get("folder") or p.get("url") for p in cov.get(key) or [] if isinstance(p, dict)}
        return {**out, "at": file.stat().st_mtime, "file": self.paths.rel(file).replace("\\", "/"),
                "verdict": "pending" if pending else "complete", "pending": pending,
                "gaps": gaps, "actions_not_tried": sum(g["actions_not_tried"] for g in gaps),
                "failed": failed, "retry": retry, "site_broken": len(failed) - retry, "left_by_time": left_by_time,
                "complete": len(folders("pages_complete") - with_gaps), "scan_only": len(folders("pages_scan_only")),
                "not_crawled": not_crawled, "skipped_actions": cov.get("skipped_actions") or {},
                "next_run": summary.get("next_run"), "deeper": len(deeper),
                "states": states, "link_levels": self._link_levels(src, cov)}

    STATE_KINDS = ("explored", "open", "next_run", "depth_limit", "beyond_share", "left_page", "given_up")

    def _depth_now(self, app):
        """
        fn(report) -> the max_depth a page gets from the application's crawl
        config now, as crawler.py works it out: its PAGE_LIMITS, the config's
        limits and site.page_limits, then a listed page's own limits or a
        "-popups" page's POPUP_PAGE_LIMITS and site.popup_page_limits. None
        without a config.
        """
        try:
            cfg = self.apps.raw_config(app)
        except KeyError:
            return None
        consts = crawler_constants(self.paths.src)
        site = cfg.get("site") or {}
        base = {**(consts.get("PAGE_LIMITS") or {}), **(cfg.get("limits") or {}), **(site.get("page_limits") or {})}
        popup = {**(consts.get("POPUP_PAGE_LIMITS") or {}), **(site.get("popup_page_limits") or {})}
        listed = {p["name"]: p.get("limits") or {} for p in cfg.get("pages") or [] if isinstance(p, dict) and p.get("name")}

        def depth(report):
            name = str(report.get("crawl_name") or report.get("page") or "")
            limits = {**base, **(listed[name] if name in listed else popup if name.endswith(("-popups", "-first-visit")) else {})}
            try:
                return int(limits.get("max_depth"))
            except (TypeError, ValueError):
                return None
        return depth

    def _state_coverage(self, src, folders, depth_now=None):
        """
        The states of the pages crawled fully, each one: explored (its actions
        tried), open (not explored yet: a rerun continues it), next_run (at
        the depth limit it was crawled with, below the config's max_depth now:
        a rerun continues the page), depth_limit (as many actions in as the
        page's max_depth: not explored by choice), beyond_share (it differs
        from another state only in the values typed into the same form,
        beyond the config's value_variants_share: recorded, not explored by
        choice; states.json marks it "budget" {"kind": "value variant",
        "counted": false}, NEW-93), left_page (it opened
        another page: crawled as a page of its own), given_up (replays reach
        another state); totals by depth (actions from the page as opened), the
        actions not tried by why, the limits hit; deeper_pages: the pages with
        next_run states.
        """
        by_depth, total = {}, dict.fromkeys(self.STATE_KINDS, 0)
        why, limits, pages, deeper = {}, {}, 0, []
        for folder in dict.fromkeys(folders):
            report = cached_json(src["folder"] / folder / "crawl_report.json")
            states = cached_json(src["folder"] / folder / "states.json")
            if not isinstance(report, dict) or not isinstance(states, list):
                continue
            pages += 1
            cov = report.get("coverage") or {}
            explored, open_ = set(cov.get("states_explored") or []), set(cov.get("states_not_explored") or [])
            given_up = set(cov.get("states_not_replayable") or [])
            now = depth_now(report) if depth_now else None
            for state in states:
                if not isinstance(state, dict):
                    continue
                n = state.get("n")
                kind = "left_page" if state.get("left_page") else "explored" if n in explored else "open" if n in open_ \
                    else "given_up" if n in given_up or state.get("state_id") in given_up \
                    else "beyond_share" if (state.get("budget") or {}) == {"kind": "value variant", "counted": False} \
                    else "depth_limit"
                if kind == "depth_limit" and now is not None and int(state.get("depth") or 0) < now:
                    kind = "next_run"
                    if not deeper or deeper[-1] != folder:
                        deeper.append(folder)
                row = by_depth.setdefault(int(state.get("depth") or 0), dict.fromkeys(self.STATE_KINDS, 0))
                row[kind] += 1
                total[kind] += 1
            for key, count in (cov.get("why") or {}).items():
                why[key] = why.get(key, 0) + int(count or 0)
            for key in dict.fromkeys(report.get("limits_hit") or []):
                limits[key] = limits.get(key, 0) + 1
        return {"pages": pages, "total": {**total, "states": sum(total.values())},
                "by_depth": [{"depth": d, **row, "states": sum(row.values())} for d, row in sorted(by_depth.items())],
                "actions_not_tried_why": dict(sorted(why.items(), key=lambda kv: -kv[1])),
                "limits_hit": dict(sorted(limits.items(), key=lambda kv: -kv[1])), "deeper_pages": deeper}

    def _link_levels(self, src, cov):
        """
        The crawl's pages by link level: clicks from the start page along the
        links the pages have (page_summary.json links_to), each level's pages
        crawled fully / scan only / failed; pages no crawled page links to
        (found in the sitemap or the config's list) under "not linked".
        """
        summary = self._page_summary(src)
        entries = {e.get("folder"): e for e in self.page_entries(src) if e.get("folder")}
        if not summary or not entries:
            return None
        kind = {}
        for key, name in (("pages_complete", "full"), ("pages_with_gaps", "full"), ("pages_scan_only", "scan"),
                          ("pages_failed", "failed")):
            for p in cov.get(key) or []:
                if isinstance(p, dict) and p.get("folder"):
                    kind[p["folder"]] = name
        site = cached_json(src["folder"] / "site.json")
        first = next((e.get("folder") for e in site if isinstance(e, dict) and e.get("status") == "crawled"
                      and e.get("folder")), None) if isinstance(site, list) else None
        level = {first: 0} if first else {}
        frontier = [first] if first else []
        while frontier:
            nxt = []
            for folder in frontier:
                for target in (summary.get(folder) or {}).get("links_to") or []:
                    if target in entries and target not in level:
                        level[target] = level[folder] + 1
                        nxt.append(target)
            frontier = nxt
        rows = {}
        for folder in entries:
            key = level.get(folder)
            row = rows.setdefault(key, {"level": key, "pages": 0, "full": 0, "scan": 0, "failed": 0})
            row["pages"] += 1
            row[kind.get(folder, "failed" if entries[folder].get("status") == "failed" else "scan")] += 1
        names = self._names_of(src)
        return {"start": {"folder": first, "name": names.get(first, first)} if first else None,
                "levels": sorted(rows.values(), key=lambda r: (r["level"] is None, r["level"] or 0))}

    def image(self, rel):
        target = self.paths.resolve(rel).resolve()
        roots = [r.resolve() for r in self._roots()]
        if not any(r in target.parents for r in roots):
            raise PermissionError("outside the crawl folders")
        ctype = IMAGE_SUFFIXES.get(target.suffix.lower())
        if not ctype:
            raise PermissionError("not an image")
        if not target.is_file():
            raise FileNotFoundError(rel)
        return target.read_bytes(), ctype

    # ---------------- tests per application ----------------

    def hosts(self, app):
        hosts = set()
        try:
            cfg = self.apps.raw_config(app)
        except (KeyError, ValueError):
            return hosts
        if cfg.get("start_url"):
            hosts.add(_host(cfg["start_url"]))
        hosts.update(h.lower() for h in cfg.get("allowed_domains") or [] if isinstance(h, str))
        for env in self.apps.environments(app):
            if env.get("start_url"):
                hosts.add(_host(env["start_url"]))
            hosts.update(h.lower() for h in env.get("allowed_domains") or [])
        hosts.discard("")
        return hosts

    def sites(self, app):
        """host:port of the application's start URLs (its own and its environments'): see _site."""
        try:
            cfg = self.apps.raw_config(app)
        except (KeyError, ValueError):
            return set()
        urls = [cfg.get("start_url")] + [env.get("start_url") for env in self.apps.environments(app)]
        return {_site(u) for u in urls if u} - {""}

    def test_hosts(self, test_file):
        return {_host(u) for u in _test_urls(test_file)} - {""}

    def test_sites(self, test_file):
        return {_site(u) for u in _test_urls(test_file)} - {""}

    def owners(self):
        """{test: app} as recorded (data/test_apps.json)."""
        rec = read_json(self.owners_file, {}) or {}
        return {t: a for t, a in rec.items() if isinstance(t, str) and isinstance(a, str)}

    def assign(self, test, app):
        """Records the application a test case belongs to; app None forgets it."""
        if app is not None and app not in self.apps.names():
            raise ValueError({"app": f"no application {app}"})
        from qeip.config import update_json

        def change(rec):
            if app is None:
                rec.pop(test, None)
            else:
                rec[test] = app
            return dict(sorted(rec.items()))

        update_json(self.owners_file, change)

    def rename_owner(self, old, new):
        rec = self.owners()
        if old in rec:
            rec[new] = rec.pop(old)
            write_json(self.owners_file, dict(sorted(rec.items())))

    def app_of(self, test):
        """The application of a test: the record's, else the one its URLs point at; None: no application."""
        for app, tests in self.tests_by_app().items():
            if app and test in tests:
                return app
        return None

    def owned(self, app):
        """The names of the application's tests (a set); None for no application (every test; in a project
        with its own applications, every test of those)."""
        if not app:
            if self.apps.allowed_hook and self.apps.allowed_hook() is not None:
                return {t for tests in self.tests_by_app().values() for t in tests}
            return None
        return set(self.tests_by_app().get(app, []))

    def project_tests(self):
        """The names of the request's project's tests: those of its applications, and those of no application
        when they are its own (SEC-51: the check of a test a request names, in every project)."""
        return {t for tests in self.tests_by_app().values() for t in tests}

    def tests_by_app(self):
        """{app: [test name]} plus "" for tests of no application (the record, else the URL guess).
        A project with its own applications sees theirs only (no "": a test of no application is the
        Default project's); a test still belongs to the application it names, in any project."""
        host_app, site_app = {}, {}
        for app in self.apps.names(everything=True):
            for h in self.hosts(app):
                host_app.setdefault(h, app)
            for s in self.sites(app):
                site_app.setdefault(s, app)
        recorded = self.owners()
        known = set(self.apps.names(everything=True))
        out = {}
        for t in self.commands.test_cases():
            if recorded.get(t["name"]) in known:
                out.setdefault(recorded[t["name"]], []).append(t["name"])
                continue
            # host and port first (two applications on one host), else the host alone
            apps = {site_app[s] for s in self.test_sites(t["file"]) if s in site_app} \
                or {host_app[h] for h in self.test_hosts(t["file"]) if h in host_app}
            if not apps:
                out.setdefault("", []).append(t["name"])
            for a in apps:
                out.setdefault(a, []).append(t["name"])
        allowed = self.apps.allowed_hook() if self.apps.allowed_hook else None
        if allowed is not None:
            out = {a: tests for a, tests in out.items() if a in allowed}
        return out

    def apps_of_job(self, job, by_app=None):
        """FEED-A / FWR-B: the applications of the tests a finished job's summary names (a set; empty when it names
        none or none is known; by_app: tests_by_app() when the caller has it). Used for a job started with no application chosen."""
        names = {t.get("test") or t.get("name") for t in (job.get("summary") or {}).get("tests") or []
                 if isinstance(t, dict)} - {None, ""}
        if not names:
            return set()
        return {a for a, tests in (by_app if by_app is not None else self.tests_by_app()).items() if a and names & set(tests)}

    def state_index(self, app):
        """
        The current crawl's state fingerprints: {"by_page": {folder: {n: state_id}}, "by_id": {state_id:
        [(folder, n)]}}, read once per change of the crawl's states.json files (the same cached reads the map
        uses). Empty without a crawl.
        """
        try:
            src = self.source(app)
        except KeyError:
            src = None
        if not src:
            return {"by_page": {}, "by_id": {}}
        root = src["folder"]
        files = []
        # the crawl's pages as the map lists them (page_entries), each with its states.json
        for folder in sorted({e["folder"] for e in self.page_entries(src) if e.get("folder")}):
            path = root / folder / "states.json"
            stamp = _stamp(path)
            if stamp:
                files.append((folder, path, stamp))

        def make():
            by_page, by_id = {}, {}
            for folder, path, _ in files:
                states = cached_json(path)
                for st in states if isinstance(states, list) else []:
                    if isinstance(st, dict) and st.get("state_id") and str(st.get("n")).isdigit():
                        by_page.setdefault(folder, {})[int(st["n"])] = st["state_id"]
                        by_id.setdefault(st["state_id"], []).append((folder, int(st["n"])))
            return {"by_page": by_page, "by_id": by_id}

        def restore(value):          # from its JSON form: state numbers are ints again
            return {"by_page": {folder: {int(n): sid for n, sid in states.items()}
                                for folder, states in (value.get("by_page") or {}).items()},
                    "by_id": {sid: [tuple(place) for place in places] for sid, places in (value.get("by_id") or {}).items()}}

        return _cached(("state_index", str(root)), tuple((f, st) for f, _, st in files), make,
                       disk="state_index", restore=restore)

    @staticmethod
    def resolve_state(index, page, n, state_id):
        """
        (folder, n, renamed_from) of the current crawl a route state stands for (KPI-C). Unchanged when the
        folder has that state with the same state_id (or the route has no state_id); else the one state of
        the crawl with that state_id (a page renamed by a re-crawl), only when it is the only one; else
        unchanged (not in the crawl, as before). Never by URL.
        """
        known = index["by_page"].get(page, {})
        if not state_id or not str(n).strip().isdigit() or known.get(int(n)) == state_id:
            return page, n, None
        found = index["by_id"].get(state_id) or []
        if len(found) == 1:
            folder, number = found[0]
            return folder, number, (page if folder != page else None)
        return page, n, None

    def resolved_route(self, app, report, index=None):
        """[{page, n, state_id, step, renamed_from}] the report's route states, on the current crawl's pages."""
        index = index or self.state_index(app)
        out = []
        for e in route_entries(report):
            page, n, old = self.resolve_state(index, e["page"], e["n"], e.get("state_id"))
            out.append(dict(e, page=page, n=n, renamed_from=old))
        return out

    def covered_with_carried(self, app, by_app=None):
        """
        ({page folder: {state n: {test, ...}}}, {(folder, n): [old folder, ...]}): the states on the routes of
        the app's tests, each placed on the current crawl by its state_id (resolve_state), and the states
        carried over from a page since renamed. by_app: tests_by_app() when the caller has it.
        """
        covered, carried = {}, {}
        index = self.state_index(app)
        for test in (self.tests_by_app() if by_app is None else by_app).get(app, []):
            report = cached_json(self.paths.generated / test / "run_report.json")
            if not isinstance(report, dict):
                continue
            for e in self.resolved_route(app, report, index):
                # a scan the crawl kept after an action in a state ("after action 138") is no state of its own
                if str(e["n"]).strip().isdigit():
                    covered.setdefault(e["page"], {}).setdefault(int(e["n"]), set()).add(test)
                    if e["renamed_from"]:
                        carried.setdefault((e["page"], int(e["n"])), set()).add(e["renamed_from"])
        return covered, {k: sorted(v) for k, v in carried.items()}

    def covered_states(self, app):
        """{page folder: {state n: {test, ...}}} from the routes of the app's tests (see covered_with_carried)."""
        return self.covered_with_carried(app)[0]

    def test_gaps(self, app):
        """
        The crawl's gaps the app's tests found (their last builds' routes):
        [{"kind", "from", "tests": [{"test", "steps", "first", "to",
        "shown_on", "at"}]}], one row per kind and state the gaps start
        after, the row stopping most tests first. See route_gaps.
        """
        rows = {}
        for test in self.tests_by_app().get(app, []):
            folder = self.paths.generated / test
            report = cached_json(folder / "run_report.json")
            if not isinstance(report, dict) or not report.get("step_states"):
                continue
            steps = cached_json(folder / "test_case.checks.json") or cached_json(folder / "test_case.data.json") or {}
            descriptions = {str(s.get("label") or s.get("step")): s.get("description")
                            for s in steps.get("steps") or [] if isinstance(s, dict)}
            at = (folder / "run_report.json").stat().st_mtime
            for gap in route_gaps(report, descriptions):
                start = gap["from"] or {}
                row = rows.setdefault((gap["kind"], start.get("page"), start.get("n")),
                                      {"kind": gap["kind"], "from": gap["from"], "tests": []})
                row["tests"].append({"test": test, "steps": gap["steps"], "first": gap["first"], "to": gap["to"],
                                     "shown_on": gap["shown_on"], "at": at})
        return sorted(rows.values(), key=lambda r: (-len(r["tests"]), -sum(len(t["steps"]) for t in r["tests"]),
                                                    GAP_KINDS.index(r["kind"])))

    # ---------------- portfolio (4.1.1) ----------------

    def _test_status(self, test, find=None):
        """A test's built state (find: BuiltTests.finder of the application's tests, found once) and last run."""
        report = cached_json(self.paths.generated / test / "run_report.json")
        suite = (find or self.built.finder([test]))(test)[0]
        row = {"test": test, "built": suite is not None, "result": None, "mode": None,
               "steps": None, "at": None}
        if isinstance(report, dict):
            robot = report.get("run_result") or report.get("robot") or {}
            row.update({"result": robot.get("result"), "mode": robot.get("mode") or report.get("run"),
                        "steps": robot.get("step_counts"),
                        "at": (self.paths.generated / test / "run_report.json").stat().st_mtime})
        return row

    def test_statuses(self, names):
        """_test_status of each test, where builds write them found once (NEW-151)."""
        find = self.built.finder(names)
        return [self._test_status(t, find) for t in names]

    def latest_runs(self, app, tests=None, run_history=None):
        """NEW-53: each test's latest run, the one choice both the KPI screen and the portfolio use: the shared run
        history (pipeline, suite and scenario runs; oldest first, so the newest wins); a test the history does not
        know keeps its run_report.json's counts. {test: {test, result, mode, at, step_counts, kind}}."""
        tests = self.test_statuses(self.tests_by_app().get(app, [])) if tests is None else tests
        history = run_history if run_history is not None else self.run_history
        latest = history.latest(app, mode=None) if history is not None else {}
        for t in tests:
            if t["result"] and t["test"] not in latest:
                latest[t["test"]] = {"test": t["test"], "result": t["result"], "mode": t["mode"], "at": t["at"],
                                     "step_counts": t["steps"] or {}, "kind": "run"}
        return latest

    def portfolio(self, store=None):
        from qeip import app_figures      # (app_figures reads app_data, so it is imported here)
        by_app = self.tests_by_app()
        out = []
        for app in self.apps.names():
            src = None
            try:
                src = self.source(app)
            except KeyError:
                pass
            tests = self.test_statuses(by_app.get(app, []))
            latest = self.latest_runs(app, tests)       # NEW-53: every figure below comes from the same latest runs
            held = set(self.quarantined()) if self.quarantined else set()
            run = [r for t, r in latest.items() if t not in held]
            # PF-C: pages, pass rate and coverage come from the one calculation the KPI screen and Reports read
            passed = app_figures.pass_figures(latest, leave_out=held)
            crawl = app_figures.crawl_figures(self, app)
            # the tests flagged for a rebuild: the same list the insights, the build form and Discovery read (PF-D)
            rebuild = sorted(self.pending_rebuilds(app)) if self.pending_rebuilds else []
            if not run:
                health = "NO RUNS"
            elif any(t["result"] in FAILED_RESULTS for t in run):
                health = "FAIL"
            else:
                health = "PASS"
            jobs = {}
            if store is not None:
                for kind in ("crawl", "build", "run"):
                    from qeip.projects import current
                    j = store.list_jobs(kind=kind, app=app, limit=1, project=current())     # SEC-48
                    if j:
                        jobs[kind] = {"id": j[0]["id"], "status": j[0]["status"],
                                      "at": j[0].get("ended_at") or j[0]["created_at"]}
            try:
                cfg = self.apps.raw_config(app)
            except (KeyError, ValueError):
                cfg = {}
            out.append({
                "app": app, "start_url": cfg.get("start_url"),
                "environments": [e["name"] for e in self.apps.environments(app)],
                "crawl": _public(src),
                "tests": {"total": len(tests), "built": sum(1 for t in tests if t["built"]),
                          "run": len(run), "failed": sum(1 for t in run if t["result"] in FAILED_RESULTS),
                          "dry_only": bool(run) and all(t.get("mode") == "dry" for t in run)},
                "pages": crawl["pages"], "states": crawl["states"], "pages_failed": crawl["failed"],
                "tests_passed": passed["tests_passed"], "tests_run": passed["tests_run"],
                "tests_pass_rate": passed["tests_pass_rate"], "run_basis": app_figures.LIVE_AND_DRY_RUNS,
                "step_pass_rate": passed["pass_rate"], "not_run_steps": passed["not_run_steps"],
                "states_on_test_routes": crawl["covered_states"], "state_coverage": crawl["coverage"],
                "routes_older_crawl": crawl["older_crawl"],
                "health": health, "jobs": jobs, "test_list": tests, "needs_rebuild": rebuild,
                "last_activity": max([t["at"] for t in tests if t["at"]] +
                                     [j["at"] for j in jobs.values()] +
                                     ([src["at"]] if src else []), default=None)})
        # NEW-151: a project with no framework chosen is told so, not shown every test as not built
        return {"apps": out, "unassigned_tests": by_app.get("", []), "at": time.time(), **self.built.chosen()}


def _public(src):
    return {k: v for k, v in src.items() if k != "folder"} if src else None
