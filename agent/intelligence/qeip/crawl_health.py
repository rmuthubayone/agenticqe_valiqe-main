"""
Crawl health findings (4.3.5): problems seen on the application's pages,
from two kinds of evidence, each finding naming its source:

crawl   what the crawl recorded (site.json / crawl_report.json): pages that
        answered 4xx (broken links, with the crawled pages that link to them;
        one no crawled page links to but the sitemap lists is a broken sitemap
        entry) or 5xx, pages that sent the browser off the site (a development
        page redirecting to the live one), empty pages, pages whose scripts
        froze, and pages the crawl could not reach (a journey or a click on
        the way broke)
check   a health check job (health_check.py) opens crawled pages in a
        headless Chromium and records what the crawler does not: console
        errors and uncaught page errors, requests answered 4xx / 5xx,
        requests that failed, and the load time (slow pages: setting
        health.slow_load_s)

The same problem on many pages is one finding with its pages (console
messages and request URLs compared without numbers and query strings).
Severity: error for the application's own pages and requests, warning for
third-party ones (a host outside the config's allowed domains), info for
pages the crawl could not reach and for HTTP 429 (the site throttling the
crawl or the check, often because both ran at once).

Each finding is "new" when the previous crawl (snapshot at each crawl job's
end: data/crawl_health/<app>.runs.json) or the previous check did not have it;
the previous one's findings that are gone are listed too. A finding a person
marks as known (data/crawl_health/<app>.known.json, by its id: the same
problem keeps its id from crawl to crawl) is left out of the counts and the
list until asked.

Reading which crawled pages link to a broken page means reading every
crawl_report.json (a minute for a large crawl on OneDrive): done in the
background once per crawl and kept in data/crawl_health/<app>.json.

Checks are kept in data/health/<app>/<id>/{plan.json, results.json} (the
last health.keep_checks). A check opens pages with health.workers browsers
at once (pages_per_minute bounds them together), as the crawl does when
health.setup_session is on (the start page first: popups closed, the
pre_actions), at most per_type pages of each page type when asked. A page
reached through steps that type an email, a password or a card number (a
sign-up, an order: data on the site each time) is left out unless asked.

Usage:
    ch = CrawlHealth(paths, apps, app_data, settings, store)
    ch.findings("shop"); ch.plan("shop", limit=50); ch.finish_job(job)
    ch.finish_crawl(job); ch.set_known("shop", finding_id, True, title)
"""

import fnmatch
import hashlib
import json
import re
import shutil
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from qeip.app_data import cached_json, page_file_stamps, stamp_digest
from qeip.commands import load_pipeline_module
from qeip.name_words import words
from qeip.config import read_json, write_json
from qeip.projects import AppRecords, current
from qeip.requests_first import Way

HTTP_IN_REASON = re.compile(r"HTTP (\d{3}) for (\S+)")
OFF_SITE = re.compile(r"the page went to (\S+?),? outside allowed_domains")
RATE_LIMITED = 429
# A step typing into one of these (or typing an email): it creates data on the site (an account, an order).
DATA_FIELD = re.compile(r"e-?mail|password|passwd|card.?num|cc-?number|cvv|cvc|security.?code", re.I)
KEEP_RUNS = 5          # crawl snapshots kept for "new since the previous crawl"
SEVERITY_ORDER = {"error": 0, "warn": 1, "info": 2}
KIND_LABEL = {
    "broken_link": "Broken link", "server_error": "Server error", "empty_page": "Empty page",
    "frozen_page": "Page froze", "not_reached": "Not reached by the crawl", "console_error": "Console error",
    "http_error": "HTTP error", "failed_request": "Failed request", "slow_page": "Slow page",
    "not_loaded": "Page did not load", "rate_limited": "Rate limited (HTTP 429)",
    "redirect_off_site": "Redirects off the site", "sitemap_broken": "Broken sitemap entry",
}


def _safe(app):
    """The application's name as a file or folder name."""
    return re.sub(r"[^\w.-]+", "_", app)


def _norm(text):
    """A message or URL compared across pages: no query string, numbers as #, spaces collapsed."""
    t = re.sub(r"\?[^\s'\"]*", "", str(text or ""))
    t = re.sub(r"\d+", "#", t)
    return re.sub(r"\s+", " ", t).strip()[:200]


def first_party_host(url, domains, first_party=()):
    """The application's own host: an allowed domain (or a sub-domain of one), or a crawl config
    first_party_hosts entry (a host, a domain with its sub-domains, or a * pattern)."""
    h = (urlsplit(str(url or "")).hostname or "").lower()
    if not h:
        return False
    for d in list(domains) + list(first_party):
        d = d.lower().strip()
        if fnmatch.fnmatch(h, d) if "*" in d else (h == d or h.endswith("." + d)):
            return True
    return False


def creates_data(steps):
    """Whether steps type an email, a password or a card number: replaying them makes an account or an order."""
    for step in steps or []:
        if not isinstance(step, dict) or step.get("type") not in ("fill", "type"):
            continue
        where = " ".join(str(step.get(k) or "") for k in ("field", "name")) + " " + json.dumps(step.get("target") or {})
        if "@" in str(step.get("value") or "") or DATA_FIELD.search(where):
            return True
    return False


def _strip_query(url):
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def _url_key(url):
    """A request URL compared across pages: no query, path parts with digits (ids, hashes) as *."""
    p = urlsplit(url)
    parts = ["*" if re.search(r"\d", x) else x for x in p.path.split("/")]
    return f"{p.netloc}{'/'.join(parts)}"


class CrawlHealth:
    def __init__(self, paths, apps, app_data, settings, store):
        self.paths, self.apps, self.app_data = paths, apps, app_data
        self.settings, self.store = settings, store
        self.root = paths.data / "health"
        self.records = AppRecords(paths.data)     # the platform files them by project and application (SEC-42)
        self._index = {}
        self._steps = {}
        self._building = set()
        self._lock = threading.Lock()

    # ============================================================
    # Crawl evidence
    # ============================================================

    def _source(self, app):
        try:
            return self.app_data.source(app)
        except KeyError:
            return None

    def _cache_file(self, app):
        """The index cache of the request's project's application (SEC-42: two projects' applications of one
        name are two; an older cache is not read, it is built again)."""
        return self.records.folder("crawl_health", app) / f"{_safe(app)}.json"

    @staticmethod
    def _stamp(src):
        folder = src["folder"]
        marker = folder / "site.json" if (folder / "site.json").exists() else folder / "run_summary.json"
        # and every page's report: a failed page's report written again changes its reason and links (NEW-198)
        pages = stamp_digest(page_file_stamps(folder))
        return f"{src['id']}|{marker.stat().st_mtime if marker.exists() else src['at']}|{pages}"

    def crawl_index(self, app, wait=False):
        """{failed: [entries], referrers: {url: [page folders]}} of the application's current crawl, or None
        (no crawl, or being prepared in the background: index_state)."""
        src = self._source(app)
        if not src:
            return None
        stamp = self._stamp(src)
        key, cache = self.records.key(app), self._cache_file(app)     # the request's project's (SEC-42)
        while wait and key in self._building:      # a background build of the same index: use its result
            time.sleep(0.5)
        with self._lock:
            cached = self._index.get(key)
            if cached and cached[0] == stamp:
                return cached[1]
            disk = read_json(cache, None)
            if isinstance(disk, dict) and disk.get("stamp") == stamp:
                self._index[key] = (stamp, disk["index"])
                return disk["index"]
            if not wait:
                if key not in self._building:
                    self._building.add(key)
                    threading.Thread(target=self._build_in_background, args=(key, cache, src, stamp), daemon=True,
                                     name=f"crawl-health-{app}").start()
                return None
        index = self._build_index(src)
        self._store_index(key, cache, stamp, index)
        return index

    def index_state(self, app):
        return "preparing" if self.records.key(app) in self._building else None

    def _build_in_background(self, key, cache, src, stamp):
        try:
            self._store_index(key, cache, stamp, self._build_index(src))
        finally:
            with self._lock:
                self._building.discard(key)

    def _store_index(self, key, cache, stamp, index):
        with self._lock:
            self._index[key] = (stamp, index)
        write_json(cache, {"stamp": stamp, "index": index})

    def _build_index(self, src):
        failed = [e for e in self.app_data.page_entries(src) if e.get("status") == "failed"]
        broken = set()
        for e in failed:
            m = HTTP_IN_REASON.search(str(e.get("reason") or ""))
            if m:
                broken.add(m.group(2).rstrip("'\")"))
            if e.get("url"):
                broken.add(e["url"])
        referrers = {}
        if broken:
            way = Way()
            for report in sorted(src["folder"].glob("*/crawl_report.json")):
                way()                  # made ahead in the background: a request goes first (NEW-198)
                r = cached_json(report) or {}
                for link in r.get("links") or []:
                    url = link if isinstance(link, str) else (link or {}).get("url")
                    if url in broken:
                        referrers.setdefault(url, []).append(report.parent.name)
        sitemap = read_json(src["folder"] / "sitemap_urls.json", []) or []
        sitemap = set(sitemap if isinstance(sitemap, list) else sitemap.get("urls") or [])
        keep = ("url", "name", "folder", "reason", "page_type", "template", "redirected_to")
        return {"failed": [{k: e.get(k) for k in keep} for e in failed], "referrers": referrers,
                "in_sitemap": sorted(u for u in broken if u in sitemap)}

    def _crawl_findings(self, app, index):
        out = []
        for e in index["failed"]:
            reason = str(e.get("reason") or "")
            m = HTTP_IN_REASON.search(reason)
            page = {"page": e.get("folder") or e.get("name"), "url": e.get("url"), "page_type": e.get("page_type")}
            if m:
                status = int(m.group(1))
                url = m.group(2).rstrip("'\")")
                if e.get("url") and e["url"].startswith(url):     # an address with spaces: the reason cut it
                    url = e["url"]
                refs = index["referrers"].get(url) or index["referrers"].get(e.get("url")) or []
                in_sitemap = bool({url, e.get("url")} & set(index.get("in_sitemap") or []))
                if status == RATE_LIMITED:
                    out.append(self._finding("rate_limited", "info", "crawl", f"HTTP 429 (rate limited): {url}",
                                             key=f"rate|{url}", pages=[dict(page, detail="the site throttled the crawl: "
                                                                                    "crawl it again later")],
                                             status=status, url=url))
                    continue
                kind = "server_error" if status >= 500 else "sitemap_broken" if not refs and in_sitemap else "broken_link"
                detail = ("in the sitemap; no crawled page links to it" if kind == "sitemap_broken"
                          else f"linked from {len(refs)} crawled page(s)" + (" and listed in the sitemap" if in_sitemap else ""))
                out.append(self._finding(kind, "warn" if kind == "sitemap_broken" else "error", "crawl",
                                         f"HTTP {status}: {url}", key=f"{kind}|{url}", pages=[dict(page, detail=detail)],
                                         linked_from=sorted(refs)[:50], linked_from_count=len(refs), status=status,
                                         url=url, in_sitemap=in_sitemap))
            elif OFF_SITE.search(reason) or (e.get("redirected_to") and "outside allowed_domains" in reason):
                target = e.get("redirected_to") or OFF_SITE.search(reason).group(1)
                out.append(self._finding("redirect_off_site", "warn", "crawl", f"Redirects off the site: {e.get('url')} → {target}",
                                         key=f"offsite|{e.get('url')}", pages=[dict(page, detail=f"the browser was sent to {target}")],
                                         url=e.get("url"), target=target))
            elif "page is empty" in reason:
                out.append(self._finding("empty_page", "warn", "crawl", f"Empty page: {e.get('url')}",
                                         key=f"empty|{e.get('url')}", pages=[dict(page, detail=reason[:300])]))
            elif reason.startswith("PageFrozen"):
                out.append(self._finding("frozen_page", "warn", "crawl", f"The page's scripts froze it: {e.get('url')}",
                                         key=f"frozen|{e.get('url')}", pages=[dict(page, detail=reason[:300])]))
            else:
                out.append(self._finding("not_reached", "info", "crawl", f"Not reached: {page['page']}",
                                         key=f"reach|{page['page']}", pages=[dict(page, detail=reason[:300])]))
        return out

    # ============================================================
    # Health check jobs
    # ============================================================

    def _config(self, app):
        cfg = self.apps.raw_config(app)
        domains = cfg.get("allowed_domains") or [urlsplit(cfg.get("start_url") or "").hostname or ""]
        return cfg, [d for d in domains if d]

    def candidates(self, app, reached=False):
        """Crawled pages a check opens: by their address (one row per URL, one page of each page type first,
        then the others); with reached, after the first page of each type, the pages reached through steps - a journey's checkpoints (the
        crawler reaches them from the crawl config: its journeys and recordings) and flows (their reach steps:
        the source page's crawl_report path_links)."""
        src = self._source(app)
        if not src:
            return []
        rows, reach_rows, seen = [], [], set()
        entries = self.app_data.page_entries(src)
        journey_steps = self._journey_steps(app) if reached else {}
        for e in entries:
            url = e.get("url")
            if e.get("status") != "crawled" or not url:
                continue
            page = e.get("folder") or e.get("name")
            if e.get("journey") or str(e.get("template") or "").startswith("reach:"):
                if reached:
                    name = e.get("name") or page
                    reach_rows.append({"url": url, "page": page, "page_type": e.get("page_type"),
                                       "reach": {"journey_page": name},
                                       "creates_data": creates_data(journey_steps.get(name))})
                continue
            if e.get("flow") or e.get("steps") or e.get("reach_with_popups"):
                if reached:
                    pc = self._flow_reach(src, entries, e)
                    if pc:
                        reach_rows.append({"url": url, "page": page, "page_type": e.get("page_type"),
                                           "reach": {"page_config": pc}, "creates_data": creates_data(pc.get("reach"))})
                continue
            if url in seen:
                continue
            seen.add(url)
            rows.append({"url": url, "page": page, "page_type": e.get("page_type")})
        rows.sort(key=lambda r: (r["page_type"] or "~", r["page"] or ""))
        first, rest, types = [], [], set()
        for r in rows:
            (rest if r["page_type"] in types else first).append(r)
            types.add(r["page_type"])
        return first + sorted(reach_rows, key=lambda r: r["page"] or "") + rest     # reached pages before the alike ones

    def _journey_steps(self, app):
        """{journey checkpoint page name: its reach steps}, from the crawl config (with its recordings)."""
        try:
            path = self.apps.environment_config(app, "default")
            stamp = path.stat().st_mtime
        except (KeyError, ValueError, OSError):
            return {}
        cached = self._steps.get(app)
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            config = load_pipeline_module(self.paths.src / "crawler.py").load_config(path)
            steps = {pc["name"]: pc.get("reach") or [] for pc in config.get("pages") or [] if pc.get("journey")}
        except Exception:                 # a config the crawler refuses: its journeys are not known
            steps = {}
        self._steps[app] = (stamp, steps)
        return steps

    @staticmethod
    def _flow_reach(src, entries, e):
        """A flow page's crawler page config: its source page's path link to it (url + reach steps), or None."""
        def key(u):
            return str(u or "").rstrip("/")
        for s in (x for x in entries if key(x.get("url")) == key(e.get("from")) and not x.get("flow") and x.get("folder")):
            report = cached_json(src["folder"] / s["folder"] / "crawl_report.json") or {}
            for link in report.get("path_links") or []:
                if isinstance(link, dict) and key(link.get("target")) == key(e.get("url")) and link.get("reach"):
                    return {"name": e.get("folder") or e.get("name"), "url": link.get("url"), "reach": link["reach"],
                            "reach_with_popups": bool(e.get("reach_with_popups"))}
        return None

    def running_crawl(self, app):
        """The id of the newest crawl job of the application that is running or queued, or None: every such job of
        the request's project (SEC-48), read by status whatever its age (NEW-214)."""
        jobs = self.store.active_jobs(kind="crawl", app=app, project=current()) if self.store is not None else []
        return jobs[-1]["id"] if jobs else None

    def _last_crawl_end(self, app):
        jobs = self.store.list_jobs(kind="crawl", app=app, limit=20, project=current()) \
            if self.store is not None else []
        return max((j.get("ended_at") or 0 for j in jobs if j.get("status") == "DONE"), default=0) or None

    def plan(self, app, limit=None, page_type=None, reached=False, per_type=None, with_data=False):
        """The pages of a check: limit pages, of page_type only, at most per_type of each page type;
        reached: pages reached through steps too, without those whose steps create data unless with_data."""
        cands = self.candidates(app, reached)
        if page_type:
            cands = [c for c in cands if c["page_type"] == page_type]
        left_out = [c for c in cands if c.get("creates_data") and not with_data]
        cands = [c for c in cands if not (c.get("creates_data") and not with_data)]
        if per_type:
            taken, kept = {}, []
            for c in cands:
                n = taken.get(c["page_type"], 0)
                if n < per_type:
                    taken[c["page_type"]] = n + 1
                    kept.append(c)
            cands = kept
        limit = limit or self.settings.get("health.default_pages")
        types = sorted({c["page_type"] for c in cands if c["page_type"]})
        return {
            **self.base_plan(app), "urls": cands[:limit], "available": len(cands), "page_types": types,
            "crawl_running": self.running_crawl(app),
            "per_type": per_type,
            "left_out_creating_data": [{"page": c["page"], "url": c["url"]} for c in left_out],
        }

    def base_plan(self, app, env="default"):
        """A check's settings without its pages (also a journey's try, recordings.py)."""
        cfg, domains = self._config(app)
        pacing = (cfg.get("pacing") or {}).get("max_page_loads_per_minute")
        ppm = self.settings.get("health.pages_per_minute")
        if pacing:
            ppm = min(ppm, int(pacing))
        return {
            "app": app, "timeout_s": self.settings.get("health.page_timeout_s"), "settle_s": self.settings.get("health.settle_s"),
            "slow_load_s": self.settings.get("health.slow_load_s"), "pages_per_minute": ppm,
            "viewport": cfg.get("viewport") or {"width": 1280, "height": 800},
            "block_request_patterns": cfg.get("block_request_patterns") or [],
            "block_resource_types": cfg.get("block_resource_types") or [],
            "allowed_domains": domains,
            "first_party_hosts": [h for h in cfg.get("first_party_hosts") or [] if isinstance(h, str) and h.strip()],
            "config": str(self.apps.environment_config(app, env)),
            "start_url": cfg.get("start_url"),
            "src_dir": str(self.paths.src),
            "workers": self.settings.get("health.workers"),
            "setup": bool(self.settings.get("health.setup_session")),
        }

    def prepare(self, app, limit=None, page_type=None, reached=False, per_type=None, with_data=False):
        """Writes the plan of a new check; returns (argv tail, folder, plan)."""
        plan = self.plan(app, limit, page_type, reached, per_type, with_data)
        if not plan["urls"]:
            raise ValueError({"app": f"{app} has no crawled page a check can open by its address"
                                     + (f" of page type {page_type}" if page_type else "")})
        folder = self.records.folder("health", app) / _safe(app) / time.strftime("%Y%m%d-%H%M%S")
        while folder.exists():                    # two in one second: the time to the millisecond
            folder = folder.with_name(words().finer_time())
            time.sleep(0.001)
        folder.mkdir(parents=True)
        write_json(folder / "plan.json", plan)
        script = self.paths.platform / "qeip" / "health_check.py"
        return [str(script), str(folder / "plan.json"), str(folder / "results.json")], folder, plan

    def finish_job(self, job):
        params = job.get("params") or {}
        if not params.get("folder"):
            return None
        results = read_json(self.paths.resolve(params["folder"]) / "results.json", None)
        if not results:
            self.store.update_job(job["id"], summary={"note": "no results written (see the job log)"})
            return None
        summary = self._check_summary(results)
        self.store.update_job(job["id"], summary=summary)
        bad = summary["errors"]
        self.store.event("crawl_health", f"{job.get('app')}: {summary['pages']} page(s) checked, "
                         f"{bad} error finding(s), {summary['warnings']} warning(s)", app=job.get("app"),
                         severity="error" if bad else ("warn" if summary["warnings"] else "info"),
                         ref={"job": job["id"]})
        self._prune(params["app"])
        return summary

    def _runs_file(self, app, write=False):
        """The request's project's findings of the application's crawls (SEC-42): its own file, else (reading)
        the older one filed by the name alone when it owns that application's older records."""
        name = f"{_safe(app)}.runs.json"
        return self.records.folder("crawl_health", app) / name if write else \
            self.records.file("crawl_health", name, app)

    def _known_file(self, app, write=False):
        name = f"{_safe(app)}.known.json"
        return self.records.folder("crawl_health", app) / name if write else \
            self.records.file("crawl_health", name, app)

    @staticmethod
    def _brief(f):
        return {k: f.get(k) for k in ("id", "kind", "label", "severity", "source", "title")}

    def finish_crawl(self, job):
        """After a crawl job: its findings kept (the last KEEP_RUNS) for "new since the previous crawl"."""
        app = job.get("app")
        if not app or job.get("status") != "DONE":
            return None
        index = self.crawl_index(app, wait=True)
        if index is None:
            return None
        runs = read_json(self._runs_file(app), []) or []
        runs.append({"job": job["id"], "at": job.get("ended_at") or time.time(),
                     "findings": [self._brief(f) for f in self._crawl_findings(app, index)]})
        write_json(self._runs_file(app, write=True), runs[-KEEP_RUNS:])
        return runs[-1]

    def known(self, app):
        raw = read_json(self._known_file(app), {}) or {}
        return raw if isinstance(raw, dict) else {}

    def set_known(self, app, finding_id, known=True, title=None, actor=None):
        """Mark a finding as known (left out of the counts and the list until asked) or not; returns (before, after)."""
        if not isinstance(finding_id, str) or not re.fullmatch(r"[0-9a-f]{12}", finding_id):
            raise ValueError({"id": "a finding id"})
        with self._lock:
            marks = self.known(app)
            before = marks.get(finding_id)
            if known:
                marks[finding_id] = {"title": str(title or "")[:300], "at": time.time(), "by": actor}
            else:
                marks.pop(finding_id, None)
            write_json(self._known_file(app, write=True), marks)
        return before, marks.get(finding_id)

    def _prune(self, app):
        keep = self.settings.get("health.keep_checks")
        folder = self.records.folder("health", app) / _safe(app)
        checks = sorted([p for p in folder.iterdir() if p.is_dir()], key=lambda p: p.name) if folder.is_dir() else []
        for old in checks[:-keep]:
            shutil.rmtree(old, ignore_errors=True)

    def checks(self, app):
        """The application's checks of the request's project, newest first: {id, at, ended_at, planned, pages}
        (its own folder's, and the older ones when it owns the application's older records: SEC-42)."""
        folders = [f / _safe(app) for f in self.records.folders("health", app) if (f / _safe(app)).is_dir()]
        out = []
        if not folders:
            return out
        jobs = {(j.get("params") or {}).get("folder"): j
                for j in self.store.list_jobs(kind="health", app=app, limit=200, project=current())}
        found = [p for folder in folders for p in folder.iterdir() if p.is_dir()]
        for p in sorted(found, key=lambda p: p.name, reverse=True):
            r = read_json(p / "results.json", None) or {}
            job = jobs.get(self.paths.rel(p))
            out.append({"id": p.name, "folder": self.paths.rel(p), "at": r.get("started_at"),
                        "ended_at": r.get("ended_at"), "planned": r.get("planned"), "pages": len(r.get("pages") or []),
                        "job": job["id"] if job else None, "status": job["status"] if job else None})
        return out

    def _check_findings(self, results):
        """A check's results as findings, grouped."""
        domains = [d.lower() for d in results.get("allowed_domains") or []]
        first_party = [d.lower() for d in results.get("first_party_hosts") or []]
        if not domains and results.get("app"):
            try:
                cfg, domains = self._config(results["app"])
                first_party = [d.lower() for d in cfg.get("first_party_hosts") or [] if isinstance(d, str)]
            except (KeyError, ValueError):
                domains = []

        def own(url):
            return first_party_host(url, domains, first_party)

        slow_s = float(results.get("slow_load_s") or self.settings.get("health.slow_load_s"))
        groups = OrderedDict()

        def add(kind, severity, title, key, page, detail, **extra):
            g = groups.get(key)
            if g is None:
                g = groups[key] = self._finding(kind, severity, "check", title, key=key, pages=[], **extra)
            if all(p["url"] != page["url"] for p in g["pages"]):
                g["pages"].append(dict(page, detail=detail))

        for r in results.get("pages") or []:
            page = {"page": r.get("page"), "url": r.get("url"), "page_type": r.get("page_type")}
            if r.get("error") and r.get("reached"):
                add("not_reached", "info", f"Not reached by the check: {r.get('page')}", f"reach|{r.get('page')}", page,
                    r["error"])
                continue
            if r.get("error"):
                add("not_loaded", "error", f"Did not load: {_norm(r['error'])}", f"load|{r['url']}", page, r["error"])
                continue
            status = r.get("status") or 0
            if status == RATE_LIMITED:
                add("rate_limited", "info", f"HTTP 429 (rate limited): {r['url']}", f"rate|{r['url']}", page,
                    "the site throttled the check: check it again later", status=status, url=r["url"])
            elif status >= 400:
                kind = "broken_link" if status < 500 else "server_error"
                add(kind, "error", f"HTTP {status}: {r['url']}", f"{kind}|{r['url']}", page, f"answered {status}",
                    status=status, url=r["url"])
            for c in (r.get("console") or []) + (r.get("page_errors") or []):
                src = c.get("source") or ""
                third = bool(src) and not own(src)
                where = f" ({urlsplit(src).hostname})" if third else ""
                add("console_error", "warn" if third else "error", f"{_norm(c['text'])}{where}",
                    f"console|{_norm(c['text'])}|{urlsplit(src).hostname if third else ''}", page,
                    c["text"] + (f" — {src}:{c.get('line')}" if src else ""), third_party=third)
            for h in r.get("http_errors") or []:
                if h["url"] == r["url"]:
                    continue
                if h.get("status") == RATE_LIMITED:
                    add("rate_limited", "info", f"HTTP 429 (rate limited) {h.get('type') or ''}: {_strip_query(h['url'])}",
                        f"rate|{_url_key(h['url'])}", page, h["url"], third_party=not h.get("own"), status=RATE_LIMITED)
                    continue
                add("http_error", "error" if h.get("own") else "warn",
                    f"HTTP {h['status']} {h.get('type') or ''}: {_strip_query(h['url'])}",
                    f"http|{h['status']}|{_url_key(h['url'])}", page, h["url"],
                    third_party=not h.get("own"), status=h["status"])
            for f in r.get("failed_requests") or []:
                add("failed_request", "warn" if f.get("own") else "info",
                    f"{f.get('error') or 'failed'} {f.get('type') or ''}: {_strip_query(f['url'])}",
                    f"failed|{f.get('error')}|{_url_key(f['url'])}", page, f["url"],
                    third_party=not f.get("own"))
            load_ms = (r.get("timing") or {}).get("load_ms") or 0
            if load_ms > slow_s * 1000:
                add("slow_page", "warn", f"Slow page: {r.get('page') or r['url']} ({load_ms / 1000:.1f} s)",
                    f"slow|{r['url']}", page, f"load event after {load_ms / 1000:.1f} s "
                    f"(first byte {((r.get('timing') or {}).get('ttfb_ms') or 0) / 1000:.1f} s)", load_s=round(load_ms / 1000, 1))
        return list(groups.values())

    def _check_summary(self, results):
        found = self._check_findings(results)
        return {"pages": len(results.get("pages") or []), "planned": results.get("planned"),
                "errors": sum(1 for f in found if f["severity"] == "error"),
                "warnings": sum(1 for f in found if f["severity"] == "warn"),
                "kinds": {k: sum(1 for f in found if f["kind"] == k) for k in KIND_LABEL if any(f["kind"] == k for f in found)}}

    # ============================================================
    # Findings
    # ============================================================

    @staticmethod
    def _finding(kind, severity, source, title, key, pages, **extra):
        return {"id": hashlib.sha1(f"{source}|{key}".encode("utf-8")).hexdigest()[:12], "kind": kind,
                "label": KIND_LABEL[kind], "severity": severity, "source": source, "title": title,
                "pages": pages, **extra}

    def findings(self, app, check_id=None):
        src = self._source(app)
        index = self.crawl_index(app) if src else None
        crawl_found = self._crawl_findings(app, index) if index else []
        running = self.running_crawl(app)
        # The previous crawl: the last snapshot while a crawl runs (or none was taken of this one), else the one before.
        runs = read_json(self._runs_file(app), []) or []
        last_end = self._last_crawl_end(app)
        prev_run = (runs[-1] if runs and (running or not last_end or runs[-1]["at"] < last_end - 60)
                    else runs[-2] if len(runs) > 1 else None)
        gone = self._mark_new(crawl_found, prev_run["findings"] if prev_run else None)

        checks = self.checks(app)
        check = next((c for c in checks if c["id"] == check_id), None) if check_id else \
            next((c for c in checks if c["pages"]), None)
        if check_id and not check:
            raise KeyError(check_id)
        check_found = []
        if check:
            results = read_json(self.paths.resolve(check["folder"]) / "results.json", None) or {}
            check_found = self._check_findings(results)
            older = [c for c in checks if c["pages"] and (c["at"] or 0) < (check["at"] or 0)]
            prev = read_json(self.paths.resolve(older[0]["folder"]) / "results.json", None) if older else None
            gone += self._mark_new(check_found, [self._brief(f) for f in self._check_findings(prev)] if prev else None)
            check["older_than_crawl"] = bool(last_end and check.get("at") and check["at"] < last_end)
        found = crawl_found + check_found
        marks = self.known(app)
        for f in found:
            f["count"] = len(f["pages"])
            f["known"] = f["id"] in marks
        found.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], not f.get("new"), -f["count"], f["kind"], f["title"]))
        counts = {}
        for f in found:
            if f["known"]:
                continue
            c = counts.setdefault(f["kind"], {"kind": f["kind"], "label": f["label"], "error": 0, "warn": 0, "info": 0})
            c[f["severity"]] += 1
        return {
            "app": app, "crawl": {"source": src["id"] if src else None, "at": src["at"] if src else None,
                                  "state": self.index_state(app) if src and index is None else None,
                                  "running": running, "compared_with": prev_run["at"] if prev_run else None},
            "check": check, "checks": checks, "findings": found, "counts": list(counts.values()),
            "gone": [g for g in gone if g["id"] not in marks], "known": len([f for f in found if f["known"]]),
            "candidates": len(self.candidates(app)) if src else 0,
            "slow_load_s": self.settings.get("health.slow_load_s"),
        }

    @staticmethod
    def _mark_new(found, previous):
        """Marks each finding new when there was a previous crawl / check without it; returns the previous
        one's findings that are gone. previous None: nothing to compare with (nothing is new)."""
        if previous is None:
            return []
        ids = {f["id"] for f in found}
        before = {f["id"] for f in previous}
        for f in found:
            f["new"] = f["id"] not in before
        return [dict(f, gone=True) for f in previous if f["id"] not in ids]

    def alerts(self, app, since):
        """Error findings for the cross-app alerts: one item per application and source, newest evidence."""
        try:
            data = self.findings(app)
        except (KeyError, ValueError):
            return []
        items = []
        for source, at in (("crawl", (data["crawl"] or {}).get("at")), ("check", (data["check"] or {}).get("ended_at")
                                                                           or (data["check"] or {}).get("at"))):
            errors = [f for f in data["findings"] if f["source"] == source and f["severity"] == "error"
                      and not f.get("known")]
            if errors and at and at >= since:
                kinds = {}
                for f in errors:
                    kinds[f["label"].lower()] = kinds.get(f["label"].lower(), 0) + 1
                items.append({"ts": at, "app": app, "kind": f"health_{source}", "severity": "error",
                              "title": f"{len(errors)} error finding(s) in the {'crawl' if source == 'crawl' else 'health check'}: "
                                       + ", ".join(f"{n} {k}" for k, n in kinds.items()),
                              "detail": "; ".join(f["title"] for f in errors[:3]), "link": "#/disc/health",
                              "crawl_out": (data["crawl"] or {}).get("source") if source == "crawl" else None})
        return items

