"""
Health check (4.3.5): opens crawled pages in a headless Chromium, one after
the other, and records what the crawler does not: console errors, uncaught
page errors, requests answered 4xx / 5xx, requests that failed, and the
page's load timings. Run as a "health" job; the platform writes the plan
and reads the results (crawl_health.py).

Pages are opened by their address, or - for pages reached through steps -
the way the crawler reaches them: a journey's checkpoint (the crawl config's
journeys and recordings, crawler.load_config) or a flow (its reach steps),
with the crawler's own PageCrawl.open_entry (pre-actions, reach steps,
popups closed, a session of its own). For those, only what happened on the
page reached (its address, without the fragment) is reported, not the pages
on the way.

The plan (JSON):
    {"app", "urls": [{"url", "page", "page_type", "reach"?: {"journey_page"} | {"page_config"}}],
     "timeout_s", "settle_s", "slow_load_s", "pages_per_minute", "viewport",
     "block_request_patterns", "block_resource_types", "allowed_domains",
     "first_party_hosts", "config" (crawl config: the setup and reached pages), "src_dir",
     "workers" (browsers in parallel, default 1), "setup" (open as the crawl does, default false)}

Setup ("setup": true): first the crawl config's start page is opened the
crawler's way (PageCrawl.open_entry: popups closed, the pre_actions - a
ship-to country); pages opened by their address then start from that
browser session, and pages reached through steps from the crawler's setup
session (what the pre_actions set, the popups not closed; with
pre_actions_once no pre_actions again). A setup that fails is noted
(results "setup") and the pages are opened from an empty browser.

Workers: each its own browser (Playwright per thread); "pages_per_minute"
bounds them all together. The results list the pages in the plan's order.
Blocked requests (the crawl config's own blocks) are aborted and never
reported. Not reported either: Chrome's console line for a resource that
failed or answered 4xx / 5xx (the request itself is reported), and
requests the page cancelled itself (net::ERR_ABORTED). The results file is
rewritten after every page, so a cancelled check keeps what it saw.

Usage:
    python agent\\intelligence\\qeip\\health_check.py <plan.json> <results.json>
"""

import copy
import fnmatch
import json
import os
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit


MAX_PER_PAGE = 50          # console messages / requests kept per page
TEXT_MAX = 500


# ============================================================
# Helpers
# ============================================================

def write_json(path, data):
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def own(url, domains, first_party=()):
    """The application's own host: an allowed domain (or sub-domain) or a first_party_hosts entry."""
    h = (urlsplit(url).hostname or "").lower()
    for d in list(domains) + list(first_party):
        d = d.lower().strip()
        if h and (fnmatch.fnmatch(h, d) if "*" in d else (h == d or h.endswith("." + d))):
            return True
    return False


def page_key(url):
    p = urlsplit(str(url or ""))
    return (p.netloc.lower(), (p.path or "/").rstrip("/"), p.query)


NAV_TIMING = """() => {
  const n = performance.getEntriesByType('navigation')[0];
  if (!n) return null;
  return {ttfb_ms: Math.round(n.responseStart), dom_ms: Math.round(n.domContentLoadedEventEnd),
          load_ms: Math.round(n.loadEventEnd), transfer_kb: Math.round((n.transferSize || 0) / 1024)};
}"""


class Signals:
    """Console errors, page errors, 4xx / 5xx answers and failed requests, each with the page's address then."""

    def __init__(self, plan, blocked_re, blocked_types, current_url):
        self.plan, self.blocked_re, self.blocked_types = plan, blocked_re, blocked_types
        self.current_url = current_url
        self.domains = [d.lower() for d in plan.get("allowed_domains") or []]
        self.first_party = [d.lower() for d in plan.get("first_party_hosts") or []]
        self.items = {"console": [], "page_errors": [], "http_errors": [], "failed_requests": []}

    def _own(self, url):
        return own(url, self.domains, self.first_party)

    def blocked(self, req):
        return req.resource_type in self.blocked_types or bool(self.blocked_re and self.blocked_re.search(req.url))

    def _add(self, kind, item):
        if len(self.items[kind]) < MAX_PER_PAGE * 4:
            try:
                item["at_url"] = self.current_url()
            except Exception:
                item["at_url"] = None
            self.items[kind].append(item)

    def on_console(self, msg):
        if msg.type == "error" and not msg.text.startswith("Failed to load resource"):
            loc = msg.location or {}
            self._add("console", {"text": msg.text[:TEXT_MAX], "source": loc.get("url") or None,
                                  "line": loc.get("lineNumber")})

    def on_page_error(self, err):
        self._add("page_errors", {"text": str(err)[:TEXT_MAX]})

    def on_response(self, resp):
        if resp.status >= 400:
            self._add("http_errors", {"url": resp.url[:TEXT_MAX], "status": resp.status,
                                      "type": resp.request.resource_type, "own": self._own(resp.url)})

    def on_failed(self, req):
        if self.blocked(req) or "ERR_ABORTED" in (req.failure or ""):
            return
        self._add("failed_requests", {"url": req.url[:TEXT_MAX], "type": req.resource_type,
                                      "error": (req.failure or "")[:200], "own": self._own(req.url)})

    def attach(self, target):
        target.on("console", self.on_console)
        target.on("response", self.on_response)
        target.on("requestfailed", self.on_failed)

    def kept(self, final_url=None):
        """Per kind, at most MAX_PER_PAGE; with final_url only what happened on that page."""
        out = {}
        for kind, rows in self.items.items():
            if final_url is not None:
                rows = [r for r in rows if page_key(r.get("at_url")) == page_key(final_url)]
            out[kind] = [{k: v for k, v in r.items() if k != "at_url"} for r in rows][:MAX_PER_PAGE]
        return out


# ============================================================
# One page, by its address
# ============================================================

def check_page(context, item, plan, blocked_re, blocked_types):
    page = context.new_page()
    signals = Signals(plan, blocked_re, blocked_types, lambda: page.url)

    def route(r):
        return r.abort() if signals.blocked(r.request) else r.continue_()

    page.route("**/*", route)
    signals.attach(page)
    page.on("pageerror", signals.on_page_error)
    started = time.monotonic()
    out = {"url": item["url"], "page": item.get("page"), "page_type": item.get("page_type"), "at": time.time()}
    try:
        resp = page.goto(item["url"], wait_until="load", timeout=int(plan["timeout_s"] * 1000))
        out["status"] = resp.status if resp is not None else None
        out["final_url"] = page.url if page.url != item["url"] else None
        page.wait_for_timeout(int(plan["settle_s"] * 1000))
        out["timing"] = page.evaluate(NAV_TIMING)
        out["title"] = (page.title() or "")[:200]
    except Exception as exc:     # a timeout or a navigation error is a finding, not the end of the check
        out["error"] = str(exc).split("\n")[0][:TEXT_MAX]
    out["seconds"] = round(time.monotonic() - started, 1)
    out.update(signals.kept())
    try:
        page.close()
    except Exception:
        pass
    return out


# ============================================================
# One page, reached through steps (the crawler's own way)
# ============================================================

_CRAWLER = {}


def crawler_parts(plan):
    """(crawler module, the crawl config with its journeys) - each loaded once (the config per path)."""
    if "module" not in _CRAWLER:
        sys.path.insert(0, plan["src_dir"])
        import crawler        # noqa: E402 - the pipeline's crawler: the setup and pages reached through steps
        _CRAWLER["module"] = crawler
    crawler = _CRAWLER["module"]
    path = plan.get("config")
    if path not in _CRAWLER.setdefault("configs", {}):
        _CRAWLER["configs"][path] = crawler.load_config(path) if path else None
    return crawler, _CRAWLER["configs"][path]


def check_reached(browser, item, plan, blocked_re, blocked_types, setup=None):
    out = {"url": item["url"], "page": item.get("page"), "page_type": item.get("page_type"), "at": time.time(),
           "reached": True}
    started = time.monotonic()
    holder = {}
    signals = Signals(plan, blocked_re, blocked_types, lambda: holder["pc"].page.url if holder.get("pc") and holder["pc"].page else None)
    try:
        crawler, config = crawler_parts(plan)
        reach = item.get("reach") or {}
        if reach.get("page_config"):
            page_config = dict(reach["page_config"])
        else:
            page_config = next((p for p in (config or {}).get("pages") or [] if p.get("name") == reach.get("journey_page")), None)
            if page_config is None:
                raise RuntimeError(f"no journey checkpoint {reach.get('journey_page')!r} in the crawl config")
            out["journey"] = (page_config.get("journey") or {}).get("name")

        class Probe(crawler.PageCrawl):
            def _new_context(self, session=None):
                super()._new_context(session)
                signals.attach(self.context)
                self.page.on("pageerror", signals.on_page_error)

        run_state = crawler.new_run_state()
        if setup:
            run_state["setup_session"] = setup.get("setup_session")
        with tempfile.TemporaryDirectory(prefix="qeip-health-") as tmp:
            pc = Probe(browser, copy.deepcopy(config) if config else {"app": plan.get("app"), "start_url": item["url"]},
                       page_config, tmp, run_state=run_state)
            holder["pc"] = pc
            # clean: never the crawl's saved session, never saved; from the setup session when there is one
            # (a journey opens on its own: it sets the country itself).
            pc.open_entry(clean=True)
            out["reach_s"] = round(time.monotonic() - started, 1)
            pc.page.wait_for_timeout(int(plan["settle_s"] * 1000))
            out["final_url"] = pc.page.url
            out["status"] = 200
            out["timing"] = pc.page.evaluate(NAV_TIMING)
            out["title"] = (pc.page.title() or "")[:200]
            out.update(signals.kept(final_url=pc.page.url))
            try:
                pc.context.close()
            except Exception:
                pass
    except Exception as exc:     # the steps broke: a finding (not reached), not the end of the check
        out["error"] = f"not reached: {str(exc).splitlines()[0][:TEXT_MAX]}" if str(exc) else "not reached"
        out.update({k: [] for k in signals.items})
    out["seconds"] = round(time.monotonic() - started, 1)
    return out


# ============================================================
# CLI
# ============================================================

def open_setup(plan):
    """{"session", "setup_session", "seconds"} after opening the crawl config's start page the crawler's way,
    or {"error"}: the check then opens pages from an empty browser."""
    from playwright.sync_api import sync_playwright

    started = time.monotonic()
    try:
        crawler, config = crawler_parts(plan)
        if not config:
            return {"error": "no crawl config in the plan"}
        run_state = crawler.new_run_state()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                with tempfile.TemporaryDirectory(prefix="qeip-health-") as tmp:
                    pc = crawler.PageCrawl(browser, copy.deepcopy(config), {"name": "health-setup", "url": config["start_url"]},
                                           tmp, run_state=run_state)
                    try:
                        pc.open_entry()
                    finally:
                        if pc.context is not None:
                            pc.context.close()
            finally:
                browser.close()
        if run_state.get("session") is None:
            return {"error": "the crawler kept no session (reuse_session off?)"}
        return {"session": run_state["session"], "setup_session": run_state.get("setup_session"),
                "seconds": round(time.monotonic() - started, 1)}
    except Exception as exc:     # a setup that breaks is noted; the check goes on from an empty browser
        return {"error": str(exc).splitlines()[0][:TEXT_MAX] if str(exc) else type(exc).__name__}


def run_checks(plan, results, results_path, setup):
    """Checks every page of the plan with plan["workers"] browsers at once, at most pages_per_minute together."""
    from playwright.sync_api import sync_playwright

    patterns = [p for p in plan.get("block_request_patterns") or [] if p]
    blocked_re = re.compile("|".join(f"(?:{p})" for p in patterns)) if patterns else None
    blocked_types = set(plan.get("block_resource_types") or [])
    gap = 60.0 / max(1, int(plan.get("pages_per_minute") or 20))
    items = plan["urls"]
    done = [None] * len(items)
    shared = {"next": 0, "slot": 0.0, "lock": threading.Lock(), "errors": []}
    session = (setup or {}).get("session")

    def take():
        with shared["lock"]:
            if shared["next"] >= len(items):
                return None, None
            i = shared["next"]
            shared["next"] += 1
            slot = max(time.monotonic(), shared["slot"])
            shared["slot"] = slot + gap
            return i, slot

    def worker():
        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                context = browser.new_context(viewport=plan.get("viewport") or {"width": 1280, "height": 800},
                                              ignore_https_errors=True, storage_state=session)
                while True:
                    i, slot = take()
                    if i is None:
                        break
                    wait = slot - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    item = items[i]
                    if item.get("reach"):
                        r = check_reached(browser, item, plan, blocked_re, blocked_types, setup)
                    else:
                        r = check_page(context, item, plan, blocked_re, blocked_types)
                    with shared["lock"]:
                        done[i] = r
                        results["pages"] = [x for x in done if x is not None]
                        write_json(results_path, results)
                        load = ((r.get("timing") or {}).get("load_ms") or 0) / 1000
                        print(f"[{len(results['pages'])}/{len(items)}] {r.get('status') or 'ERROR'} {item['url']}"
                              f"{' (reached)' if item.get('reach') else ''} load {load:.1f}s "
                              f"console {len(r['console']) + len(r['page_errors'])} http {len(r['http_errors'])} "
                              f"failed {len(r['failed_requests'])}" + (f" - {r['error']}" if r.get("error") else ""), flush=True)
                browser.close()
        except Exception as exc:          # a browser that would not start: its pages go to the other workers
            with shared["lock"]:
                shared["errors"].append(str(exc).splitlines()[0][:TEXT_MAX] if str(exc) else type(exc).__name__)

    count = max(1, min(int(plan.get("workers") or 1), len(items) or 1))
    threads = [threading.Thread(target=worker, name=f"health-{n}", daemon=True) for n in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if shared["errors"] and any(x is None for x in done):
        worker()                          # pages left by browsers that did not start: once more, in this thread
    results["pages"] = [x for x in done if x is not None]
    if shared["errors"]:
        results["worker_errors"] = shared["errors"]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: health_check.py <plan.json> <results.json>")
        return 2
    with open(argv[0], encoding="utf-8") as f:
        plan = json.load(f)
    results_path = argv[1]
    results = {"app": plan.get("app"), "started_at": time.time(), "ended_at": None, "planned": len(plan["urls"]),
               "slow_load_s": plan["slow_load_s"], "allowed_domains": [d.lower() for d in plan.get("allowed_domains") or []],
               "first_party_hosts": plan.get("first_party_hosts") or [], "workers": int(plan.get("workers") or 1),
               "pages": []}
    write_json(results_path, results)
    setup = None
    if plan.get("setup"):
        print("health check: opening the start page as the crawl does (popups, pre_actions) ...", flush=True)
        setup = open_setup(plan)
        results["setup"] = {k: v for k, v in setup.items() if k in ("seconds", "error")}
        if setup.get("error"):
            print(f"  setup failed: {setup['error']} - pages open from an empty browser", flush=True)
            setup = None
        else:
            print(f"  ready after {setup['seconds']} s", flush=True)
        write_json(results_path, results)
    print(f"health check: {len(plan['urls'])} page(s), {results['workers']} browser(s), "
          f"at most {plan.get('pages_per_minute')} a minute", flush=True)
    run_checks(plan, results, results_path, setup)
    results["ended_at"] = time.time()
    write_json(results_path, results)
    print(f"done: {len(results['pages'])} page(s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
