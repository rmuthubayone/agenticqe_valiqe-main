"""
Page scans (4.3.8): one page scanned instead of the whole site, compared
with the crawl, then saved into it - its earlier results kept as history
- or discarded. The recorder's page scans (4.3.7) arrive here as well.

Inbox: data/page_scans/<id>/item.json and page/, a scan-only page folder
(crawl_report.json, states.json, scans/1.scan.json, screenshots/1.jpg)
written by crawler.py --url --scan-only, or by page_recorder.py.

    item    {id, app, env, url, origin: scan | recording | tab, recording, job,
             tab (its tab id), note (what the person captured, kept on the
             saved state as "note"), created_at, status, error (a failed
             scan: its own last error line), match, saved}
    status  scanning -> pending | failed -> saved | discarded | recrawl

Compare (match), with the crawl output the application map shows (or
the one chosen):
    known page  the crawl's page for the URL (crawler.find_page): its
                entry state against the scan - same state id, elements
                added / removed / changed (crawler.compare_scans), the
                kinds of controls added / removed (the page signature:
                a change is judged on these, not on text, price or stock),
                and the tests whose route passes through the page
    new page    the page type it looks like (crawler.closest_type)

A page open in Chrome (origin "tab"): no address needed - a checkout
step, a page after a search, a dialog open. The platform starts Chrome
with a debugging port on 127.0.0.1 and a profile of its own per
application (data/by_project/<project>/scan_browser/<app>; Chrome reads its debugging port only
with a profile that is not the everyday one); the person goes to the page
there; tabs() lists its tabs; a scan job (tab_scanner.py --scan) scans
one as it is (nothing opened, clicked or closed) into the same inbox.

Add as a state (a known page only): crawler.add_scan_state - the page keeps
its states and transitions and gets the scan as one more state (a popup
open in one, closed in the other); a state it has already is not added.

Save: crawler.adopt_scan into that crawl output; the page's results move
to its history (<crawl>.history/<page>/<time>, the last
crawl.history_versions kept). History is shown for failure analysis only;
nothing reads it to find locators. Re-crawl: a crawl job (crawler --url,
this page or N levels of links) into the same output.

Tests whose route passes through a saved or re-crawled page are flagged
"needs rebuild" (data/page_changes.json) until a build of theirs ends DONE.

Projects (SEC-50): a scan carries the project it was made in ("project") and is listed, opened and changed
in that project only; one from before carries none and is the project's owning its application today
(AppRecords.owns). page_changes.json files its entries as "<project>:<app>" (AppRecords.keys).

Another site: a scan whose address is on none of the application's
domains (its crawl config's allowed_domains, else its start_url's host)
is labelled "on_site": false - with "site_app", the application whose
domains it is on, when one is - and is never saved into the
application's crawl (a page of another application would join its map).
move() gives a pending or failed scan to the application of its site.

Move saved (move_saved): a saved scan whose page is gone from the crawl it
went to (a new crawl into another folder, the output replaced) saved again
into the current crawl, the oldest first: one more state of the page the
crawl has for its address, else a new page. A scan saved as a page left
its files in that page (adopt_scan moves them): they are read back from
its old page folder - where it was saved, or old_folder (that crawl output
moved, a backup).

Usage:
    scans = PageScans(paths, apps, app_data, settings, store)
    item = scans.new_item("shop", "default", url, origin="scan")
    scans.list("shop"); scans.get(item_id); scans.save(item_id); scans.discard(item_id)
    scans.site("shop", url); scans.move(item_id, "other_app")
"""

import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from qeip.commands import load_pipeline_module
from qeip.app_data import first_screenshot
from qeip.config import read_json, write_json
from qeip.projects import AppRecords


NAMES_SHOWN = 40          # element names listed per kind of difference
MATCH_VERSION = 5         # cached comparisons of an older version are made again
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
SAVE_LINE = re.compile(r"url: \d+ page\(s\) written: (.*)")
ERROR_LINE = re.compile(r"^(?:ERROR|[A-Z]\w*Error): (.+)$", re.M)     # a scan's own reason in its job log


def _label(entry):
    flat = entry.get("element") if isinstance(entry.get("element"), dict) else entry
    name = (flat.get("accessibleName") or flat.get("text") or "").strip()
    kind = flat.get("role") or flat.get("tag") or "element"
    return f'{kind} "{name[:60]}"' if name else f"{kind} {entry.get('key') or ''}".strip()


class PageScans:
    def __init__(self, paths, apps, app_data, settings, store):
        self.paths, self.apps, self.app_data = paths, apps, app_data
        self.settings, self.store = settings, store
        self.root = paths.data / "page_scans"
        self.root.mkdir(parents=True, exist_ok=True)
        self.changes_file = paths.data / "page_changes.json"
        self.records = AppRecords(paths.data)     # the platform files them by project and application (SEC-50)
        self._lock = threading.RLock()   # save() flags tests under it
        self._types = {}      # (crawl folder, site.json mtime) -> type signatures

    # ---------------- pipeline code ----------------

    def crawler(self):
        return load_pipeline_module(self.paths.src / "crawler.py")

    # ---------------- a page open in Chrome ----------------

    def tab_scanner(self):
        return load_pipeline_module(self.paths.src / "tab_scanner.py")

    def browser_port(self):
        return int(self.settings.get("scan.browser_port"))

    def browser_profile(self, app):
        return self.records.file("scan_browser", app, app)      # the project's own (an older one when it owns it)

    def tabs(self):
        """{port, open, tabs: [{id, title, url}]}: the tabs of the scan browser (open: False when none listens)."""
        port = self.browser_port()
        tabs = self.tab_scanner().list_tabs(port)
        return {"port": port, "open": tabs is not None, "tabs": tabs or []}

    def tab(self, tab_id):
        tabs = self.tab_scanner().list_tabs(self.browser_port()) or []
        return next((t for t in tabs if t["id"] == tab_id), None)

    def open_browser(self, app, url=None):
        """Chrome with the debugging port and the application's own profile, at url (else an empty page);
        already open: a new tab there."""
        state = self.tabs()
        if state["open"]:
            try:
                self.tab_scanner().new_tab(self.browser_port(), url)
            except OSError:
                pass                        # it closed meanwhile: the next click starts it
            return dict(state, started=False)
        started = self.tab_scanner().open_browser(self.browser_profile(app), self.browser_port(), url)
        return {"port": self.browser_port(), "open": True, "tabs": [], "started": True,
                "browser": started["browser"]}

    def config(self, app, env):
        return self.crawler().load_config(self.apps.environment_config(app, env))

    def keep(self):
        return int(self.settings.get("crawl.history_versions") or 5)

    # ---------------- the application's site ----------------

    def hosts(self, app):
        """The hosts an application's pages are on: its allowed_domains, else its start_url's (lower case)."""
        try:
            raw = self.apps.raw_config(app)
        except KeyError:
            return set()
        hosts = {str(d).lower().strip() for d in raw.get("allowed_domains") or [] if str(d).strip()}
        if not hosts and raw.get("start_url"):
            hosts.add(urlparse(raw["start_url"]).netloc.lower())
        return hosts

    @staticmethod
    def on_hosts(url, hosts):
        host = urlparse(url or "").netloc.lower()
        return bool(host) and any(host == h or host.endswith("." + h) for h in hosts)

    def site(self, app, url):
        """{"on_site", "host", "site_app"}: whether the address is on the application's domains, and which
        other application's it is on (None: no application's)."""
        if self.on_hosts(url, self.hosts(app)):
            return {"on_site": True, "host": urlparse(url or "").netloc.lower(), "site_app": None}
        other = next((name for name in self.apps.names() if name != app and self.on_hosts(url, self.hosts(name))), None)
        return {"on_site": False, "host": urlparse(url or "").netloc.lower(), "site_app": other}

    def remove_states(self, app, folder_name, states, source_id=None):
        """States of a page in the crawl deleted by hand (crawler.remove_states: the others numbered again from 1,
        the page before kept in its history); the tests whose route goes through the page are flagged for a
        rebuild (their state numbers changed). Returns crawler.remove_states' result with "tests"."""
        src = self.app_data.source(app, source_id)
        if src is None:
            raise KeyError(app)
        folder = (src["folder"] / folder_name).resolve()
        if src["folder"].resolve() not in folder.parents or not (folder / "states.json").exists():
            raise KeyError(folder_name)
        try:
            ns = sorted({int(n) for n in states or []})
        except (TypeError, ValueError):
            ns = None
        if not ns:
            raise ValueError({"states": "the numbers of the states to delete"})
        have = {int(s.get("n") or 0) for s in read_json(folder / "states.json") or [] if isinstance(s, dict)}
        if have and have <= set(ns):
            return self.remove_page(app, folder_name, source_id)        # every state: the page goes
        with self._lock:
            running = self.crawl_running(src["folder"])
            if running:
                raise RuntimeError(f"crawl job {running['id']} is writing into {src['id']}: delete when it ends")
            covered = self.app_data.covered_states(app).get(folder_name, {})
            tests = sorted({t for ts in covered.values() for t in ts})
            try:
                result = self.crawler().remove_states(src["folder"], folder_name, ns, self.config(app, "default"),
                                                      keep=self.keep(), reason=f"state {', '.join(map(str, ns))} "
                                                                               "deleted by hand")
            except ValueError as exc:
                raise ValueError({"states": str(exc)})
            if tests:
                self.flag(app, folder_name, tests, f"states {', '.join(map(str, ns))} deleted")
        self.store.event("page_states_removed", f"{app}/{folder_name}: states {', '.join(map(str, ns))} deleted, "
                                                f"{result['states']} left", app=app, ref={"tests_to_rebuild": tests})
        return {**result, "entry": None, "tests": tests, "page_removed": False}

    def remove_page(self, app, folder_name, source_id=None):
        """A page of the crawl deleted by hand (crawler.remove_page: its results kept in its history); the tests
        whose route went through it are flagged for a rebuild. Returns {"removed", "url", "states", "tests",
        "page_removed": True}."""
        src = self.app_data.source(app, source_id)
        if src is None:
            raise KeyError(app)
        folder = (src["folder"] / folder_name).resolve()
        if folder.parent != src["folder"].resolve() or not folder.is_dir():
            raise KeyError(folder_name)
        with self._lock:
            running = self.crawl_running(src["folder"])
            if running:
                raise RuntimeError(f"crawl job {running['id']} is writing into {src['id']}: delete when it ends")
            covered = self.app_data.covered_states(app).get(folder_name, {})
            tests = sorted({t for ts in covered.values() for t in ts})
            result = self.crawler().remove_page(src["folder"], folder_name, keep=self.keep(), reason="deleted by hand")
            if tests:
                self.flag(app, folder_name, tests, "page deleted")
        self.store.event("page_removed", f"{app}/{folder_name}: deleted ({result.get('url')})", app=app,
                         ref={"tests_to_rebuild": tests})
        return {**result, "history": None, "tests": tests, "page_removed": True}

    def save_new(self, item_ids):
        """The scans of pages the application has not got (a new page, or no crawl yet) saved as new pages,
        in order (a recording's pages as it went); the others stay in the inbox: another site's, a page the
        crawl has (replace it or add a state: the user's choice), one that cannot be saved now.
        Returns {"saved": [ids], "left": [{"id", "url", "why"}]}."""
        saved, left = [], []
        for item_id in item_ids:
            try:
                item = self.get(item_id)
                kind = (item.get("match") or {}).get("kind")
                if not item.get("on_site"):
                    why = f"{item.get('host')} is not on {item['app']}'s domains"
                elif kind == "known":
                    why = f"{item['app']} has this page ({item['match'].get('folder')}): replace it or add a state"
                elif kind not in ("new", "no crawl"):
                    why = (item.get("match") or {}).get("error") or f"not compared with the crawl ({kind})"
                else:
                    self.save(item_id)
                    saved.append(item_id)
                    continue
            except (KeyError, ValueError, RuntimeError, OSError) as exc:
                item, why = locals().get("item") or {}, str(exc)
            left.append({"id": item_id, "url": item.get("url"), "why": why})
        return {"saved": saved, "left": left}

    def _first_output(self, app, env):
        """An application never crawled: the output folder its crawl writes (crawl_out/<app>, <app>_<env>)
        made with an empty page list, so the first scan saved is its first page and builds find it."""
        folder = self.paths.crawl_out / (app if env == "default" else f"{app}_{env}")
        if not (folder / "site.json").exists():
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "site.json").write_text("[]", encoding="utf-8")
            self.store.event("crawl_output_made", f"{app}: {folder.name} made for its first saved page scan", app=app)
        return self.app_data.source(app)

    def move(self, item_id, app):
        """A pending or failed scan given to another application, the one whose domains its address is on."""
        with self._lock:
            item = self._read(item_id)
            if item.get("status") not in ("pending", "failed"):
                raise ValueError({"status": f"this scan is {item.get('status')}: only a scan not saved moves"})
            if app not in self.apps.names():
                raise ValueError({"app": f"no application {app}"})
            if not self.on_hosts(item.get("url"), self.hosts(app)):
                raise ValueError({"app": f"{urlparse(item.get('url') or '').netloc} is not on {app}'s domains"})
            before = item.get("app")
            item.update(app=app, env="default", moved_from=before)
            item.pop("match", None)
            self._write(item)
        self.store.event("page_scan_moved", f"{item['url']}: {before} -> {app}", app=app, ref={"scan": item_id})
        return self._public(item)

    # ---------------- items ----------------

    def _dir(self, item_id):
        if not re.fullmatch(r"[\w\-]{1,80}", str(item_id or "")):
            raise KeyError(item_id)
        folder = self.root / item_id
        if not (folder / "item.json").exists():
            raise KeyError(item_id)
        return folder

    def exists(self, item_id):
        """True when this project has the scan (False for another project's, SEC-50)."""
        try:
            self._read(item_id)
        except KeyError:
            return False
        return True

    def _read(self, item_id):
        item = read_json(self._dir(item_id) / "item.json")
        if not self._mine(item):
            raise KeyError(item_id)                 # another project's scan (SEC-50)
        return item

    def _mine(self, item):
        return isinstance(item, dict) and self.records.owns(item.get("project"), item.get("app"))

    def _write(self, item):
        write_json(self.root / item["id"] / "item.json", item)
        return item

    def new_item(self, app, env, url, origin="scan", **extra):
        item_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        (self.root / item_id).mkdir(parents=True)
        project = self.records.project()
        return self._write({"id": item_id, "app": app, "env": env, "url": url, "origin": origin,
                            "created_at": time.time(), "status": "scanning", **extra,
                            **({"project": project} if project else {})})

    def staging(self, item_id):
        return self.root / item_id

    def finish_scan_job(self, job):
        """Scan job hook: the item is pending when the scan wrote a finished page, else failed."""
        params = job.get("params") or {}
        item_id = Path(params.get("staging") or "").name
        try:
            item = self._read(item_id)
        except KeyError:
            return
        report = read_json(self.root / item_id / "page" / "crawl_report.json")
        if job["status"] == "DONE" and isinstance(report, dict) and report.get("finished"):
            item.update(status="pending", job=job["id"])
        else:
            item.update(status="failed", job=job["id"],
                        error=(report or {}).get("error") if isinstance(report, dict) else self._job_error(job))
        self._write(item)
        self.store.event("page_scanned", f"{item['url']}: {item['status']}", app=item["app"],
                         severity="info" if item["status"] == "pending" else "warn",
                         ref={"job": job["id"], "scan": item_id, "error": item.get("error")})

    @staticmethod
    def _job_error(job):
        """The scan's own last error line in its log (a tab that does not answer), else the job's status."""
        try:
            log = Path(job.get("log_path") or "").read_text(encoding="utf-8", errors="replace")
        except OSError:
            log = ""
        found = ERROR_LINE.findall(log)
        return found[-1].strip()[:400] if found else f"scan job {job.get('status')}"

    def clear_failed(self, app):
        """Removes the application's failed (and cancelled) scans from the inbox; how many."""
        n = 0
        for path in list(self.root.glob("*/item.json")):
            item = read_json(path)
            if self._mine(item) and item.get("app") == app and item.get("status") == "failed":
                shutil.rmtree(path.parent, ignore_errors=True)
                n += 1
        return n

    def add_folder(self, app, env, url, folder, origin, **extra):
        """A scan-only page folder taken elsewhere (the recorder's scans) into the inbox, pending."""
        item = self.new_item(app, env, url, origin=origin, **extra)
        shutil.move(str(folder), str(self.root / item["id"] / "page"))
        item["status"] = "pending"
        return self._write(item)

    def list(self, app=None, status=None, limit=200, job=None, light=False):
        """The inbox, newest first; job: only the scans of that job (a recording session's pages);
        light: no comparison with the crawl (the screen's tab list asks often)."""
        items, sources = [], {}
        for path in sorted(self.root.glob("*/item.json"), reverse=True):
            item = read_json(path)
            if not self._mine(item) or (app and item.get("app") != app) \
                    or (status and item.get("status") != status) or (job and item.get("job") != job):
                continue
            if item.get("status") == "saved" and item.get("saved") and not light:
                item["saved_gone"] = self._saved_gone(item, sources)
            if item.get("status") == "pending" and not light:
                try:
                    item["match"] = self.match(item)
                except Exception as exc:     # a broken crawl output must not hide the inbox
                    item["match"] = {"kind": "error", "error": str(exc)}
            items.append(self._public(item, brief=True))
            if len(items) >= limit:
                break
        return {"items": items, "rebuild": {} if light else self.pending_rebuilds(app)}

    def _saved_gone(self, item, sources):
        """A saved scan whose page is no longer in the crawl output it went to (the output cleared or replaced)."""
        saved = item["saved"]
        key = (item.get("app"), saved.get("source"))
        if key not in sources:
            try:
                sources[key] = self.app_data.source(item.get("app"), saved.get("source"))
            except (KeyError, ValueError):
                sources[key] = None
        src = sources[key]
        return src is None or not (Path(src["folder"]) / str(saved.get("folder") or "") / "crawl_report.json").exists()

    def get(self, item_id):
        item = self._read(item_id)
        if item.get("status") == "pending":
            item["match"] = self.match(item)
        return self._public(item)

    def _public(self, item, brief=False):
        out = dict(item)
        out.update(self.site(item.get("app"), item.get("url")))
        page = self.root / item["id"] / "page"
        shot = first_screenshot(page)
        out["screenshot"] = self.paths.rel(shot).replace("\\", "/") if shot else None
        report = read_json(page / "crawl_report.json") if page.is_dir() else None
        if isinstance(report, dict):
            out["title"] = next((s.get("title") for s in read_json(page / "states.json") or [] if isinstance(s, dict)),
                                None)
            out["controls"] = len(report.get("page_signature") or [])
        if brief and isinstance(out.get("match"), dict):
            m = out["match"]
            out["match"] = {k: m.get(k) for k in ("kind", "folder", "verdict", "like_type", "similarity", "tests",
                                                  "source", "error", "page_type", "redirected_to")}
        return out

    # ---------------- compare with the crawl ----------------

    def _signatures(self, cr, folder, entries):
        site = folder / "site.json"
        # and the page types a person's corrections gave the pages (NEW-223): the entries carry them
        key = (str(folder), site.stat().st_mtime if site.exists() else None, self.app_data.types_stamp(folder))
        if key not in self._types:
            self._types = {key: cr.type_signatures(folder, entries)}
        return self._types[key]

    def match(self, item, source_id=None):
        """How the scan compares with the crawl (see the module documentation); cached in the item."""
        src = self.app_data.source(item["app"], source_id or (item.get("match") or {}).get("source"))
        if src is None:
            return {"kind": "no crawl", "note": f"{item['app']} has no crawl output to compare with"}
        folder = src["folder"]
        page = self.root / item["id"] / "page"
        site = folder / "site.json"
        cr = self.crawler()
        cfg = self.config(item["app"], item.get("env") or "default")
        # a person's type corrections too: the crawl typed again (NEW-223) and the crawl settings' lines (NEW-226)
        said = (((cfg.get("site") or {}).get("page_types") or {}) if isinstance(cfg.get("site"), dict) else {})
        said = hashlib.sha1(json.dumps([said.get("not_one_type"), said.get("one_type")], sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()[:12]
        stamp = (f"{MATCH_VERSION}|{src['id']}|{site.stat().st_mtime if site.exists() else 0}"
                 f"|{self.app_data.types_stamp(folder)}|{said}")
        cached = item.get("match") or {}
        if cached.get("stamp") == stamp:
            return cached
        new_report = read_json(page / "crawl_report.json") or {}
        new_states = read_json(page / "states.json") or []
        new_scan = read_json(page / new_states[0]["scan"]) if new_states else None
        new_sig = set(new_report.get("page_signature") or [])
        similarity_needed = cr._type_similarity(cfg)
        entries = self.app_data.corrected_entries(src, cr.known_pages(folder))     # types as the map shows them (NEW-223)
        known = cr.find_page(folder, item["url"], cfg, entries)
        out = {"source": src["id"], "stamp": stamp}
        landed = new_states[0].get("url") if new_states else None
        key_of = cr._key_function(cfg)
        if landed and key_of(landed) != key_of(item["url"]):
            # The page went elsewhere (a redirect, a popup's control that navigates): the scan
            # shows another page and must not replace this address's results.
            out["redirected_to"] = landed
        if known:
            target = folder / known["folder"]
            old_report = read_json(target / "crawl_report.json") or {}
            old_states = read_json(target / "states.json") or []
            old_scan = read_json(target / old_states[0]["scan"]) if old_states and old_states[0].get("scan") else None
            old_sig = set(old_report.get("page_signature") or [])
            effects = cr.compare_scans(old_scan, new_scan) if old_scan and new_scan else None
            same_state = bool(old_states and new_states and old_states[0].get("state_id") == new_states[0].get("state_id"))
            added, removed = sorted(new_sig - old_sig), sorted(old_sig - new_sig)
            verdict = "same" if same_state else ("controls changed" if added or removed else "content changed")
            covered = self.app_data.covered_states(item["app"]).get(known["folder"], {})
            tests = sorted({t for ts in covered.values() for t in ts})
            names = {}
            for scan in (old_scan, new_scan):
                for e in (scan or {}).get("elements") or []:
                    names.setdefault(e.get("key"), _label(e))
            diff = None
            if effects:
                diff = {k: {"count": len(effects[k]), "names": [names.get(x, x) for x in effects[k][:NAMES_SHOWN]]}
                        for k in ("added", "removed", "changed")}
                diff["dialog_opened"], diff["dialog_closed"] = effects["dialog_opened"], effects["dialog_closed"]
            old_shot = first_screenshot(target) or target / "screenshots" / "1.jpg"
            new_id = new_states[0].get("state_id") if new_states else None
            states = []
            for st in old_states:
                shot = target / st["screenshot"] if st.get("screenshot") else None
                origin = st.get("replaced_by") or st.get("added_by") or {}
                states.append({"n": st.get("n"), "title": st.get("title"), "url": st.get("url"),
                               "reached_by": st.get("reached_by"), "origin": origin.get("source"),
                               "same": bool(new_id and st.get("state_id") == new_id),
                               "screenshot": self.paths.rel(shot).replace("\\", "/") if shot and shot.exists() else None})
            out.update({
                "kind": "known", "folder": known["folder"], "name": known.get("name"),
                "page_type": self.app_data.corrected_type(src, known["folder"],
                                                          old_report.get("page_type") or known.get("page_type")),
                "current": {"states": old_report.get("states"), "transitions": old_report.get("transitions"),
                            "scan_only": bool((old_report.get("coverage") or {}).get("scan_only")),
                            "updated": (target / "crawl_report.json").stat().st_mtime
                            if (target / "crawl_report.json").exists() else None,
                            "screenshot": self.paths.rel(old_shot).replace("\\", "/") if old_shot.exists() else None},
                "same_state": same_state, "verdict": verdict, "kinds_added": added, "kinds_removed": removed,
                "similarity": round(cr._jaccard(old_sig, new_sig), 3), "type_threshold": similarity_needed,
                "diff": diff, "tests": tests, "states": states,
                "history": len(cr.page_history(target)),
            })
        else:
            types = self._signatures(cr, folder, entries)
            # Read as saving it reads them (adopt_scan): a person's corrections and forms kept apart (NEW-226)
            words = cr.words_of(cfg)        # the config's word lists, as saving reads them (crawl_words.call_words)
            verdicts = cr.type_verdicts(folder, entries, cfg, item["url"], cr.form_of(page, new_report, words=words),
                                        new_report.get("page_structure"), words)
            best, score = cr.type_like(new_sig, types, verdicts)
            names = self.app_data._type_names(src)      # with the names of corrected types (NEW-223)
            out.update({
                # Named as saving names it (crawler.adopt_scan: after its title, page_names.py).
                "kind": "new", "folder": cr.new_page_folder(folder, item["url"], title=next(
                    (st.get("title") for st in read_json(self.root / item["id"] / "page" / "states.json") or []
                     if isinstance(st, dict) and st.get("title")), None)),
                "closest_type": best, "closest_name": names.get(best) if best else None,
                "similarity": score, "type_threshold": similarity_needed,
                "like_type": best if best and score >= similarity_needed else None,
                "verdict": "new page", "tests": [],
            })
        item["match"] = out
        self._write(item)
        return out

    # ---------------- save / discard ----------------

    def crawl_running(self, folder):
        """An active crawl job writing into this crawl output (a save must wait for it)."""
        target = Path(folder).resolve()
        for job in self.store.active_jobs():
            out = (job.get("params") or {}).get("out")
            if job["kind"] == "crawl" and out and self.paths.resolve(out).resolve() == target:
                return job
        return None

    def save(self, item_id, source_id=None, mode="replace", state=None):
        """mode "replace": the scan becomes the page's results (adopt_scan); "add_state": one more state of it;
        "replace_state": it replaces the page's state number `state`, the others kept."""
        if mode not in ("replace", "add_state", "replace_state"):
            raise ValueError({"mode": "replace, add_state or replace_state"})
        if mode == "replace_state":
            try:
                state = int(state)
            except (TypeError, ValueError):
                raise ValueError({"state": "the number of the state to replace"})
        with self._lock:
            item = self._read(item_id)
            if item.get("status") != "pending":
                raise ValueError({"status": f"this scan is {item.get('status')}, not waiting to be saved"})
            where = self.site(item["app"], item.get("url"))
            if not where["on_site"]:
                # A page of another site would join this application's map (its pages, types, routes).
                raise ValueError({"url": f"{where['host']} is not on {item['app']}'s domains: "
                                         + (f"move the scan to {where['site_app']}, the application of that site"
                                            if where["site_app"] else
                                            "add the domain to the application (Crawl configuration, allowed_domains) "
                                            "or set up the application of that site, then move the scan there")})
            src = self.app_data.source(item["app"], source_id or (item.get("match") or {}).get("source"))
            if src is None and not source_id:
                src = self._first_output(item["app"], item.get("env") or "default")
            if src is None:
                raise ValueError({"source": f"{item['app']} has no crawl output to save into"})
            running = self.crawl_running(src["folder"])
            if running:
                raise RuntimeError(f"crawl job {running['id']} is writing into {src['id']}: save when it ends")
            match = self.match(item, src["id"])
            if item.get("note"):
                self._note_on_state(item)
            if match.get("redirected_to"):
                raise ValueError({"url": f"the scan ended on another address ({match['redirected_to']}): "
                                         "it shows another page; scan that address instead"})
            added = None
            if mode == "replace_state":
                if match.get("kind") != "known":
                    raise ValueError({"mode": "the crawl has no page for this address: save the scan as a new page"})
                added = self.crawler().replace_scan_state(src["folder"], self.root / item_id / "page",
                                                          self.config(item["app"], item.get("env") or "default"), state,
                                                          url=item["url"], keep=self.keep(),
                                                          reason=f"state {state} replaced by a page scan "
                                                                 f"({item.get('origin')}, {item_id})")
                if not added["replaced"]:
                    raise ValueError({"state": f"this scan is state {added['same_as']} of the page already: "
                                               f"it cannot replace state {state}"})
                entry = added["entry"]
            elif mode == "add_state":
                if match.get("kind") != "known":
                    raise ValueError({"mode": "the crawl has no page for this address: save the scan as a new page"})
                added = self.crawler().add_scan_state(src["folder"], self.root / item_id / "page",
                                                      self.config(item["app"], item.get("env") or "default"),
                                                      url=item["url"], keep=self.keep(),
                                                      reason=f"a state added from a page scan ({item.get('origin')}, {item_id})")
                if not added["added"]:
                    raise ValueError({"mode": f"the page has this state already (state {added['same_as']}): nothing to add"})
                entry = added["entry"]
            else:
                entry = self.crawler().adopt_scan(src["folder"], self.root / item_id / "page",
                                                  self.config(item["app"], item.get("env") or "default"),
                                                  url=item["url"], keep=self.keep(),
                                                  reason=f"replaced by a page scan ({item.get('origin')}, {item_id})")
            tests = match.get("tests") or []
            if tests:
                self.flag(item["app"], entry["folder"], tests, f"page scan saved ({item_id})")
            item.update(status="saved", saved={"at": time.time(), "source": src["id"], "folder": entry["folder"],
                                               "new_page": match.get("kind") != "known", "tests": tests,
                                               "mode": mode, "state": (added or {}).get("n")})
            self._write(item)
        self.store.event("page_scan_saved", f"{item['url']} -> {src['id']}/{entry['folder']}", app=item["app"],
                         ref={"scan": item_id, "tests_to_rebuild": tests})
        return self._public(item)

    def move_saved(self, app, source_id=None, old_folder=None, dry=False):
        """
        The saved scans of app whose page is gone from the crawl they went to,
        saved again into source_id (the newest crawl by default), oldest first
        (a page's states keep their order). dry: only what would be done.
        Returns {"source", "moved": [{id, url, action, folder, state}], "skipped":
        [{id, url, why}], "needs_old_folder"}.
        """
        src = self.app_data.source(app, source_id)
        if src is None:
            raise ValueError({"source": f"{app} has no crawl output to move the scans into"})
        with self._lock:
            running = self.crawl_running(src["folder"])
            if running and not dry:
                raise RuntimeError(f"crawl job {running['id']} is writing into {src['id']}: move when it ends")
            sources, items = {}, []
            for d in sorted(self.root.iterdir()) if self.root.is_dir() else []:
                item = read_json(d / "item.json")
                if self._mine(item) and item.get("app") == app and item.get("status") == "saved" \
                        and item.get("saved") and not item["saved"].get("removed") and self._saved_gone(item, sources):
                    items.append(item)
            items.sort(key=lambda i: (i.get("created_at") or 0, i["id"]))
            cr = self.crawler()
            folder = Path(src["folder"])
            moved, skipped, pages_done, planned = [], [], {}, set()
            needs_old = False
            for item in items:
                saved = item["saved"]
                cfg = self.config(item["app"], item.get("env") or "default")
                key = cr._key_function(cfg)(item["url"])
                staged = self.root / item["id"] / "page"
                temp = old_key = None
                root = Path(old_folder) if old_folder else self.paths.resolve(saved.get("source") or "")
                old_page = root / str(saved.get("folder") or "")
                old_states = read_json(old_page / "states.json") if (old_page / "crawl_report.json").exists() else None
                if (staged / "states.json").exists() and isinstance(old_states, list):
                    # The old page is the record of what was kept: a state it no longer has was removed or
                    # replaced there on purpose; one it has comes with it when the page is brought.
                    ref = next((s.get("n") for s in old_states if isinstance(s, dict) and item["id"] in json.dumps(
                        [s.get("added_by"), s.get("replaced_by")])), None)
                    if ref is None:
                        why = f"no longer a state of its page {saved.get('folder')} there (removed or replaced since)"
                        skipped.append({"id": item["id"], "url": item["url"], "why": why})
                        if not dry:                              # not offered again
                            item["saved"]["removed"] = why
                            self._write(item)
                        continue
                    done_key = str(old_page.resolve())
                    if done_key in pages_done:
                        moved.append({"id": item["id"], "url": item["url"], "action": "with its page",
                                      "folder": pages_done[done_key], "state": ref})
                        if not dry:
                            self._moved(item, src, pages_done[done_key], "with its page", ref)
                        continue
                if not (staged / "states.json").exists():
                    # Saved as a page: its files went into that page (adopt_scan): read them back from it.
                    if old_states is None:
                        needs_old = needs_old or not old_folder
                        skipped.append({"id": item["id"], "url": item["url"],
                                        "why": f"its files were in {saved.get('source')}/{saved.get('folder')}, which is gone"})
                        continue
                    old_key = str(old_page.resolve())
                    if old_key in pages_done:                # another scan of this page brought it already
                        moved.append({"id": item["id"], "url": item["url"], "action": "with its page",
                                      "folder": pages_done[old_key], "state": None})
                        if not dry:
                            self._moved(item, src, pages_done[old_key], "with its page", None)
                        continue
                    staged = old_page
                known = cr.find_page(folder, item["url"], cfg) or None
                action = "add_state" if known or key in planned else "new page"
                if dry:
                    if action == "new page":
                        planned.add(key)
                    target = (known or {}).get("folder") or "a new page"
                    if old_key:
                        pages_done[old_key] = target
                    moved.append({"id": item["id"], "url": item["url"], "action": action, "folder": target, "state": None})
                    continue
                if old_key:
                    temp = self.root / item["id"] / "moved"           # a copy: the old page folder stays as it is
                    shutil.rmtree(temp, ignore_errors=True)
                    shutil.copytree(staged, temp)
                    staged = temp
                try:
                    reason = f"moved from {saved.get('source')} ({item.get('origin')}, {item['id']})"
                    if action == "add_state":
                        added = cr.add_scan_state(folder, staged, cfg, url=item["url"], keep=self.keep(), reason=reason)
                        entry, state = added["entry"], added["n"] or added["same_as"]
                        action = "add_state" if added["added"] else "already there"
                    else:
                        entry, state = cr.adopt_scan(folder, staged, cfg, url=item["url"], keep=self.keep(), reason=reason), None
                finally:
                    if temp is not None:
                        shutil.rmtree(temp, ignore_errors=True)
                if old_key:
                    pages_done[old_key] = entry["folder"]
                self._moved(item, src, entry["folder"], action, state)
                moved.append({"id": item["id"], "url": item["url"], "action": action, "folder": entry["folder"], "state": state})
        if moved and not dry:
            self.store.event("page_scans_moved", f"{len(moved)} saved scan(s) -> {src['id']}", app=app,
                             ref={"scans": [m["id"] for m in moved]})
        return {"source": src["id"], "moved": moved, "skipped": skipped, "needs_old_folder": needs_old, "dry": dry}

    def _moved(self, item, src, folder, action, state):
        """The scan saved again into src: its earlier save kept in saved_before; its tests flagged for a rebuild."""
        tests = item["saved"].get("tests") or []
        item["saved_before"] = (item.get("saved_before") or []) + [item["saved"]]
        item["saved"] = {"at": time.time(), "source": src["id"], "folder": folder, "new_page": action == "new page",
                         "tests": tests, "mode": "replace" if action == "new page" else "add_state", "state": state,
                         "moved": True}
        self._write(item)
        if tests:
            self.flag(item["app"], folder, tests, f"page scan moved ({item['id']})")

    def _note_on_state(self, item):
        """The person's note on the scan's state (states.json "note"): saved or added, the state keeps it."""
        path = self.root / item["id"] / "page" / "states.json"
        states = read_json(path, None)
        if isinstance(states, list) and states and isinstance(states[0], dict):
            states[0]["note"] = item["note"]
            write_json(path, states)

    def discard(self, item_id):
        item = self._read(item_id)
        if item.get("status") not in ("pending", "failed"):
            raise ValueError({"status": f"this scan is {item.get('status')}"})
        shutil.rmtree(self.root / item_id / "page", ignore_errors=True)
        item.update(status="discarded", discarded_at=time.time())
        return self._public(self._write(item))

    def mark_recrawl(self, item_id, job_id):
        item = self._read(item_id)
        item.update(status="recrawl", recrawl_job=job_id)
        return self._write(item)

    # ---------------- re-crawl jobs ----------------

    def finish_recrawl_job(self, job):
        """Crawl job hook (mode url): pages written from the log; their tests flagged; the summary."""
        params = job.get("params") or {}
        if params.get("mode") != "url":
            return None
        log = ""
        if job.get("log_path") and Path(job["log_path"]).exists():
            log = Path(job["log_path"]).read_text(encoding="utf-8", errors="replace")
        written = []
        for line in SAVE_LINE.findall(log):
            # "home (crawled, 3 states), cart (failed, None states)": the commas inside the brackets are not separators
            for m in re.finditer(r"([\w\-.]+) \((\w+), (\S+) states\)", line):
                written.append({"folder": m.group(1), "status": m.group(2), "states": m.group(3)})
        covered = self.app_data.covered_states(params.get("app")) if params.get("app") else {}
        flagged = {}
        if job["status"] == "DONE":
            for page in written:
                tests = sorted({t for ts in covered.get(page["folder"], {}).values() for t in ts})
                if tests:
                    self.flag(params["app"], page["folder"], tests, f"re-crawled (job {job['id']})")
                    flagged[page["folder"]] = tests
        summary = {"out": params.get("out"), "pages_written": written, "tests_to_rebuild": flagged}
        self.store.update_job(job["id"], summary=summary)
        return summary

    # ---------------- needs rebuild ----------------

    def flag(self, app, folder, tests, reason):
        with self._lock:
            data = read_json(self.changes_file) or {}
            older = self.records.keys(data).get(app)          # the project's own entry, else its older one
            pages = dict(data.get(older) or {}) if older else {}
            pages[folder] = {"at": time.time(), "reason": reason, "tests": sorted(set(tests))}
            data[self.records.key(app)] = pages
            write_json(self.changes_file, data)

    def pending_rebuilds(self, app=None):
        """{test: [{app, page, at, reason}]}: tests whose route passes through a page changed since their build."""
        data = read_json(self.changes_file) or {}
        out = {}
        for a, key in self.records.keys(data).items():        # the request's project's (SEC-50)
            pages = data[key]
            if app and a != app:
                continue
            for folder, change in (pages or {}).items():
                for test in change.get("tests") or []:
                    out.setdefault(test, []).append({"app": a, "page": folder, "at": change.get("at"),
                                                     "reason": change.get("reason")})
        return out

    def clear_built(self, job):
        """Build hook: a test built successfully after a page change is no longer flagged."""
        if job.get("status") != "DONE":
            return
        tests = (job.get("params") or {}).get("tests")
        started = job.get("started_at") or job.get("created_at") or 0
        with self._lock:
            data = read_json(self.changes_file) or {}
            changed = False
            for key in self.records.keys(data).values():       # the build's project's (SEC-50)
                pages = data[key] or {}
                for folder in list(pages):
                    change = pages[folder]
                    if (change.get("at") or 0) > started:
                        continue
                    keep = [t for t in change.get("tests") or [] if tests not in (None, "all") and t not in tests]
                    if keep != change.get("tests"):
                        changed = True
                        if keep:
                            change["tests"] = keep
                        else:
                            del pages[folder]
            if changed:
                write_json(self.changes_file, data)

    # ---------------- page history ----------------

    def history(self, app, folder_name, source_id=None):
        src = self.app_data.source(app, source_id)
        if src is None:
            raise KeyError(app)
        folder = (src["folder"] / folder_name).resolve()
        if src["folder"].resolve() not in folder.parents:
            raise KeyError(folder_name)
        versions = []
        type_names = self.app_data._type_names(src)
        corrected = self.app_data.corrected_types(src)
        for v in self.crawler().page_history(folder):
            path = Path(v.pop("path"))
            v.pop("page_signature", None)
            shot = first_screenshot(path)
            v["screenshot"] = self.paths.rel(shot).replace("\\", "/") if shot else None
            v["report"] = self.paths.rel(path / "crawl_report.json").replace("\\", "/")
            if not v.get("archived_at"):
                # An early version (no history.json): what its own report says, its time from its folder name.
                old = read_json(path / "crawl_report.json") or {}
                stamp = re.match(r"(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})", v.get("version") or "")
                v.update({"archived_at": "{}-{}-{}T{}:{}:{}".format(*stamp.groups()) if stamp else None,
                          "reason": v.get("reason") or "not recorded (kept before reasons were written)",
                          "states": v.get("states", old.get("states")), "page_type": v.get("page_type", old.get("page_type")),
                          "scan_only": v.get("scan_only", bool((old.get("coverage") or {}).get("scan_only"))),
                          "transitions": v.get("transitions", old.get("transitions"))})
            scan = re.search(r"\((\w+), (\d{8}-\d{6}-\w+)\)", v.get("reason") or "")
            if scan:                           # "a state added from a page scan (tab, <scan id>)"
                v["scan_id"], v["scan_source"] = scan.group(2), scan.group(1)
                v["reason"] = v["reason"][:scan.start()].strip()
            # the screen's type as the map shows it: a person's correction of this page holds for its versions too
            kind = self.app_data.corrected_type(src, folder_name, v.get("page_type"), corrected)     # NEW-223
            if kind != v.get("page_type"):
                v.update(page_type=kind, type_corrected=True, corrected_from=v.get("page_type"))
            v["type_name"] = type_names.get(v.get("page_type"))
            versions.append(v)
        return {"app": app, "source": src["id"], "page": folder_name, "keep": self.keep(), "versions": versions,
                "note": "Earlier results of this page, kept for failure analysis only: never used to find locators."}

    def image(self, rel):
        """A screenshot of a scan in the inbox or of a page's history version."""
        target = self.paths.resolve(rel).resolve()
        root = self.root.resolve()
        if root in target.parents and (root / target.relative_to(root).parts[0] / "item.json").exists():
            try:
                self._read(target.relative_to(root).parts[0])     # another project's scan: not shown
            except KeyError:
                raise PermissionError("not a page scan of this project")
        allowed = [root]
        for root in self.app_data._roots():
            allowed += [p.resolve() for p in root.glob("*.history") if p.is_dir()]
        if not any(a in target.parents for a in allowed):
            raise PermissionError("not a page scan or page history file")
        ctype = IMAGE_TYPES.get(target.suffix.lower())
        if not ctype:
            raise PermissionError("not an image")
        if not target.is_file():
            raise FileNotFoundError(rel)
        return target.read_bytes(), ctype
