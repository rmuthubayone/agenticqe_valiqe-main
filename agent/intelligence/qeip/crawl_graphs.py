"""
The crawl page graph of an application, for the Scenario Builder's crawl checks (e2e/step_checks.py: continuity,
check, reveal). Moved from the old Single-framework scripts' suggestions (qeip/scenario_checks.py, ARC-26c).

From the application's crawl (site.json, page_types.json, each page's transitions.json and states.json):
    names     page type -> its name
    edges     page type -> page type -> [(control, its name)]: a move between two pages
    added     page type -> element -> {(action, its name): times}: an element an action added to the page
    initial   page type -> the elements acted on from the page's first state
Kept in memory and in data/by_project/<project>/crawl_graphs/<app>.json (SEC-50) until the crawl's site.json changes;
reading a large crawl takes minutes, so it is built in the background unless wait. Applications without a crawl have
no graph.

Usage:
    graphs = CrawlGraphs(paths, apps, app_data); graphs.graph(app, wait=False); graphs.graph_state(app)
"""

import re
import threading
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from qeip.app_data import page_file_stamps, stamp_digest
from qeip.config import read_json, write_json
from qeip.keyword_catalog import norm
from qeip.projects import AppRecords
from qeip.requests_first import Way


def url_key(url):
    p = urlsplit(str(url or ""))
    return (p.netloc.lower(), (p.path or "/").rstrip("/") or "/")


class CrawlGraphs:
    def __init__(self, paths, apps, app_data):
        self.paths, self.apps, self.app_data = paths, apps, app_data
        self.records = AppRecords(paths.data)     # the crawl graph cache by project (SEC-50; the platform sets it)
        self._graphs = {}
        self._building = set()
        self._lock = threading.Lock()

    def graph(self, app, wait=False):
        """The application's crawl page graph, or None (no crawl, or still being prepared: graph_state)."""
        if app not in set(self.apps.names()):
            return None
        src = self.app_data.source(app)
        if not src:
            return None
        folder = src["folder"] if hasattr(src["folder"], "exists") else self.paths.resolve(src["folder"])
        site_file = folder / "site.json"
        if not site_file.exists():
            return None
        # and each page's states and transitions, what the graph is made from: a page crawled again changes them
        # without site.json (NEW-198)
        pages = stamp_digest(page_file_stamps(folder, ("states.json", "transitions.json")))
        # and the page types a person's corrections gave its pages (NEW-217)
        fixed = self.app_data.types_stamp(folder) if hasattr(self.app_data, "types_stamp") else ""
        stamp = f"{self.paths.rel(folder)}|{site_file.stat().st_mtime}|{pages}|{fixed}"
        key, cache = self.records.key(app), self._cache_file(app)     # the request's project's (SEC-50)
        with self._lock:
            cached = self._graphs.get(key)
            if cached and cached[0] == stamp:
                return cached[1]
            disk = read_json(cache, None)
            if isinstance(disk, dict) and disk.get("stamp") == stamp:
                g = self._from_json(disk["graph"])
                self._graphs[key] = (stamp, g)
                return g
            if not wait:
                if key not in self._building:
                    self._building.add(key)
                    # the corrected types read here, in the request's project: the thread has none (NEW-223)
                    threading.Thread(target=self._build_in_background,
                                     args=(key, cache, folder, site_file, stamp, self._corrected(folder)),
                                     daemon=True, name=f"crawl-graph-{app}").start()
                return None
        g = self.build(folder, site_file, self._corrected(folder))
        self._store(key, cache, stamp, g)
        return g

    def graph_state(self, app):
        return "preparing" if self.records.key(app) in self._building else None

    def _cache_file(self, app):
        return self.records.folder("crawl_graphs", app) / f"{re.sub(r'[^\w.-]+', '_', app)}.json"

    def _build_in_background(self, key, cache, folder, site_file, stamp, corrected):
        try:
            self._store(key, cache, stamp, self.build(folder, site_file, corrected))
        finally:
            with self._lock:
                self._building.discard(key)

    def _store(self, key, cache, stamp, g):
        with self._lock:
            self._graphs[key] = (stamp, g)
        write_json(cache, {"stamp": stamp, "graph": dict(g, initial={k: sorted(v) for k, v in g["initial"].items()},
                                                                          added={t: {e: [[a, n, c] for (a, n), c in acts.items()]
                                                                                     for e, acts in els.items()}
                                                                                 for t, els in g["added"].items()})})

    @staticmethod
    def _from_json(d):
        return dict(d, initial={k: set(v) for k, v in d["initial"].items()},
                    edges={a: {b: [tuple(c) for c in cs] for b, cs in bs.items()} for a, bs in d["edges"].items()},
                    added={t: {e: {(a, n): c for a, n, c in acts} for e, acts in els.items()} for t, els in d["added"].items()})

    def _corrected(self, folder):
        """The page types a person's corrections gave the crawl's pages, with their names (NEW-217), {} none."""
        fixes = getattr(self.app_data, "type_fixes", None)      # an app_data made for one test may have none
        return (fixes.kept(folder) if fixes else None) or {}

    @staticmethod
    def build(folder, site_file, corrected=None):
        """corrected: the page types a person's corrections gave the pages (type_corrections.load), over site.json's."""
        corrected = corrected or {}
        site = read_json(site_file, []) or []
        types = read_json(folder / "page_types.json", {}) or {}
        names = {**{k: (v or {}).get("name") or k for k, v in types.items()}, **(corrected.get("names") or {})}
        fixed = corrected.get("types") or {}
        site = [dict(e, page_type=fixed[e["folder"]]) if isinstance(e, dict) and e.get("folder") in fixed else e
                for e in site]
        by_url, page_type = {}, {}
        for e in site:
            if not isinstance(e, dict) or not e.get("page_type"):
                continue
            by_url.setdefault(url_key(e.get("url")), e["page_type"])
            if e.get("folder"):
                page_type[e["folder"]] = e["page_type"]
        edges = defaultdict(lambda: defaultdict(set))
        added = defaultdict(lambda: defaultdict(Counter))
        initial = defaultdict(set)
        way = Way()
        for page, ptype in page_type.items():
            way()                      # made ahead in the background: a request goes first (NEW-198)
            transitions = read_json(folder / page / "transitions.json", []) or []
            states = read_json(folder / page / "states.json", []) or []
            first = {s.get("state_id") for s in states if isinstance(s, dict) and s.get("n") == 1}
            for t in transitions:
                if not isinstance(t, dict):
                    continue
                action = t.get("action") or {}
                key = action.get("element_key")
                effects = t.get("effects") or {}
                if key and t.get("from_state") in first:
                    initial[ptype].add(key)
                if effects.get("left_page") and effects.get("url"):
                    target = by_url.get(url_key(effects["url"]))
                    if target and target != ptype and key:
                        edges[ptype][target].add((key, action.get("name") or key))
                elif t.get("status") == "ok" and key:
                    for el in effects.get("added") or []:
                        added[ptype][el][(key, action.get("name") or key)] += 1
        return {"types": {norm(n): k for k, n in names.items()}, "names": names,
                "edges": {a: {b: sorted(c) for b, c in bs.items()} for a, bs in edges.items()},
                "added": {t: {e: dict(c) for e, c in els.items()} for t, els in added.items()},
                "initial": {t: set(v) for t, v in initial.items()}}
