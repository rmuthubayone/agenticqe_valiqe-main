"""
Step words: what a person can write in a test step (4.4.6 step suggestions).

    actions()        the action words of the pipeline's catalog (agent/src/action_catalog.json)
    words(app)       the action words, and the controls and pages of the application's latest
                     crawl: each control's name and role once, with the number of pages that
                     have it - the test case editor suggests them while a step is typed

A site crawl's scans are large (hundreds of MB), so its controls are read once, in the
background, and kept in data/step_words/<crawl>.json until the crawl changes; words()
answers "building" meanwhile, with the earlier list when there is one. Only what a person
sees counts: controls (element_visibility.is_control) not in element_visibility.HIDDEN.

Usage:
    sw = StepWords(paths, app_data)
    sw.words("shop")  -> {"status": "ready", "actions": [...], "controls": [...], "pages": [...]}
"""

import re
import threading
import time

from qeip.app_data import page_file_stamps, stamp_digest
from qeip.commands import load_pipeline_module
from qeip.config import read_json, write_json
from qeip.requests_first import Way

MAX_LINKS = 6000        # links kept, most shared first (a shop's product links are thousands);
                        # every other control is kept: a field on one page is still one to name
LINK_ROLES = {"link", "a"}
MAX_NAME = 80           # longer "names" are paragraphs of text, not something a step names
ICON_CHARS = re.compile("[-]")   # an icon font's glyphs in an element's name


class StepWords:
    def __init__(self, paths, app_data, store=None):
        self.paths = paths
        self.app_data = app_data
        self.store = store
        self.root = paths.data / "step_words"
        self._building = set()
        self._lock = threading.Lock()

    # ---------------- pipeline modules ----------------

    def _fmt(self):
        return load_pipeline_module(self.paths.src / "test_case_format.py")

    def _vis(self):
        return load_pipeline_module(self.paths.src / "element_visibility.py")

    # ---------------- words ----------------

    def actions(self):
        """[{word, type}] of the action catalog, in its order, each word once."""
        out, seen = [], set()
        for word, action_type in self._fmt().load_catalog()["words"]:
            if word not in seen:
                seen.add(word)
                out.append({"word": word[:1].upper() + word[1:], "type": action_type})
        return out

    def words(self, app, source_id=None, wait=False):
        """
        {"status", "actions", "controls", "pages", "source", "built_at"}: status "ready", "building"
        (the list is read in the background; controls / pages are the earlier list, if any) or
        "no_crawl". wait=True reads the crawl now instead.
        """
        out = {"status": "no_crawl", "actions": self.actions(), "controls": [], "pages": [],
               "source": None, "built_at": None}
        try:
            src = self.app_data.source(app, source_id) if app else None
        except KeyError:
            src = None
        if src is None or not src["folder"].is_dir():
            return out
        cache = self.root / (re.sub(r"[^\w.-]+", "_", src["id"]) + ".json")
        # and the page types a person's corrections gave its pages (NEW-223): a correction lists them again
        stamp = f'{crawl_stamp(src["folder"])}|{self.app_data.types_stamp(src["folder"])}'
        found = read_json(cache, None)
        fresh = isinstance(found, dict) and found.get("stamp") == stamp
        if not fresh:
            # read here, in the request's project: a thread of its own has no project (they are kept by project)
            corrected = self.app_data.corrected_types(src)
            if wait:
                self._build(src, stamp, cache, corrected)
                found, fresh = read_json(cache, None), True
            else:
                self._start(src, stamp, cache, corrected)
        if isinstance(found, dict):
            out.update(controls=found.get("controls") or [], pages=found.get("pages") or [], built_at=found.get("at"))
        out.update(status="ready" if fresh else "building", source=src["id"])
        return out

    def _start(self, src, stamp, cache, corrected):
        with self._lock:
            if src["id"] in self._building:
                return
            self._building.add(src["id"])

        def run():
            try:
                self._build(src, stamp, cache, corrected)
            except Exception as exc:          # a broken crawl folder must not take the server down
                if self.store is not None:
                    self.store.event("step_words_failed", f"step words of {src['id']}: {exc}", severity="warn")
            finally:
                with self._lock:
                    self._building.discard(src["id"])

        threading.Thread(target=run, daemon=True, name="step-words").start()

    def _build(self, src, stamp, cache, corrected):
        """corrected: {page folder: type} a person's corrections gave the pages (AppData.corrected_types, NEW-223)."""
        vis = self._vis()
        controls, pages = {}, {}
        way = Way()
        for page in sorted(d for d in src["folder"].iterdir() if d.is_dir() and (d / "states.json").exists()):
            way()                      # made ahead in the background: a request goes first (NEW-198)
            report = read_json(page / "crawl_report.json", {}) or {}
            title = report.get("display_name") or report.get("page") or page.name
            states = read_json(page / "states.json", []) or []
            scans = [page / st["scan"] for st in states if isinstance(st, dict) and st.get("scan")]
            if not scans:
                continue                      # a failed page: nothing on it to name
            pages.setdefault(title.lower(), {"name": title, "type": self.app_data.corrected_type(
                src, page.name, report.get("page_type"), corrected)})
            seen = set()
            for path in scans:
                for name, role in visible_controls(vis, path):
                    key = (role, name.lower())
                    if key in seen:
                        continue
                    seen.add(key)
                    item = controls.get(key)
                    if item is None:
                        item = controls[key] = {"name": name, "role": role, "pages": 0, "page": title}
                    item["pages"] += 1
        ranked = sorted(controls.values(), key=lambda c: (-c["pages"], c["name"].lower()))
        links = {id(c) for c in [c for c in ranked if c["role"] in LINK_ROLES][:MAX_LINKS]}
        ranked = [c for c in ranked if c["role"] not in LINK_ROLES or id(c) in links]
        write_json(cache, {"stamp": stamp, "at": time.time(), "source": src["id"],
                           "controls": ranked, "pages": sorted(pages.values(), key=lambda p: p["name"].lower())})


def crawl_stamp(folder):
    """Changes when a page of the crawl is added, removed or crawled again (its states.json), or its report (the
    page's title) is written again - the one page-files stamp the map's summaries use (app_data.page_file_stamps)."""
    return stamp_digest(page_file_stamps(folder, ("states.json", "crawl_report.json")))


def visible_controls(vis, scan_path):
    """(name, role) of each control of a scan a person sees (scans/<n>.visibility.json, else a guess)."""
    entries = (read_json(scan_path, {}) or {}).get("elements") or []
    measured = (read_json(scan_path.with_name(scan_path.name.replace(".scan.json", ".visibility.json")), {})
                or {}).get("elements") or {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        el = entry.get("element") or {}
        if not vis.is_control(el):
            continue
        name = " ".join(ICON_CHARS.sub("", str(el.get("accessibleName") or el.get("text") or el.get("title") or "")).split())
        if not 2 <= len(name) <= MAX_NAME:
            continue
        m = measured.get(entry.get("key"))
        rect = el.get("rect") or {}
        seen_as = m.get("class") if isinstance(m, dict) else vis.guess(el, rect.get("width") or 0, rect.get("height") or 0, set())
        if seen_as in vis.HIDDEN:
            continue
        yield name, el.get("role") or str(el.get("tag") or "").lower()
