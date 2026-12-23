"""Site mode: pages discovered from links, crawled in rounds."""

import collections
import contextlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlparse
from crawl_store import REPORT, SITE, STATES, CrawlStore, PageFiles, SITEMAP_URLS, HASH_ROUTES
from page_identity import hash_route, page_identity, routes_setting, site_rules
from page_names import url_folder_name
from page_types import TypeRules, learn_look
from crawl_common import _read_report, _slug, beyond_variants_share, log, note_ignored, PAGE_LIMITS, page_template
from crawl_guards import _allowed
from crawl_secrets import use_credentials
from crawl_resources import auto_workers
from crawl_waits import POPUP_PAGE_LIMITS
from crawl_run_state import new_run_state, RETRYABLE_ERRORS
from crawl_signatures import PageTypeJob, corrected_pages, form_of, report_parts, signature_of
from crawl_words import call_words
from crawl_journeys import with_journeys
from crawl_pacing import polite_pacing, robots_allow, SITEMAP_BATCH, sitemap_urls
from crawl_routes import hash_routes
from crawl_coverage import _site_size, DEFAULT_MAX_ROUNDS, earlier_pages, growing, missing_pages, write_recheck
from crawl_pages import _run_deadline, listed_pages
from crawl_report import flush_summaries, write_coverage
from crawl_workers import _Done, _job_result, PagePool, recheck_folder


# This process's Pacer: RUN.pacer (PagePool sets it; None: no pacing).


def _open_below_depth(folder, report, max_depth):
    """
    States of a finished page not explored though below max_depth (not
    left for another page, not given up on, not beyond the value variants' share): its crawl had a lower depth
    limit - the config's max_depth was raised since - so a rerun continues
    the page instead of reusing it. 0 when its states.json cannot be read.
    """

    coverage = report.get("coverage") or {}
    done = set(coverage.get("states_explored") or []) | set(coverage.get("states_not_replayable") or [])
    try:
        states = PageFiles(Path(folder)).load(STATES)
    except (OSError, ValueError):
        return 0
    return sum(1 for s in states if isinstance(s, dict) and s.get("n") not in done and not s.get("left_page")
               and int(s.get("depth") or 0) < max_depth and not beyond_variants_share(s))


def write_site_and_coverage(out_dir, entries, partial=None):
    """site.json (with the pages other writers added while this run went on) and the coverage file. partial: the
    name of the error that ended the crawl: both files then say so (partial, partial_error), so an aborted crawl
    never reads as a finished one; a normal write drops the mark a carried-over entry may still have."""

    with CrawlStore(out_dir).locked(SITE):
        entries += earlier_pages(out_dir, entries)
        marks = {"partial": True, "partial_error": partial} if partial else {}
        written = [{**{k: v for k, v in e.items() if k not in ("partial", "partial_error")}, **marks}
                   for e in entries]
        CrawlStore(out_dir).write_json(SITE, written)
    write_coverage(out_dir, written, partial=partial)


@contextlib.contextmanager
def summaries_on_error(out_dir, entries):
    """A crawl that raises still leaves site.json and the coverage file for the pages it had (BUG-97)."""

    try:
        yield
    except BaseException:
        try:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
            write_site_and_coverage(out_dir, entries, partial=type(sys.exc_info()[1]).__name__)
        except Exception as error:              # noqa: BLE001 - the first error is the one that is raised
            note_ignored("writing site.json after the crawl failed", error)
        raise


def crawl_site(config, out_dir, headed=False, browser=None, workers=1, max_hours=None, deadline=None,
               recrawl_failed=True, hold=frozenset(), recheck=None):
    """
    Site mode: the pages listed in config["pages"] first, then pages
    discovered breadth-first from the links of crawled pages (same
    domain, not excluded), until site.max_pages pages are crawled; at
    most site.max_pages_per_template pages of one template. A page
    whose folder already holds a finished crawl_report.json is reused
    (resume); one with gaps is continued - also one whose states below
    the page's max_depth now are not all explored (the limit was raised
    since it was crawled). Writes site.json. Returns the site entries.

    workers > 1: up to `workers` pages at once. Pages are chosen in queue
    order and a page's links join the queue in that order too (a page
    finishing early waits for the ones before it), so the pages crawled
    are the same as with one worker.

    Sitemap (site.use_sitemap, default true): the URLs of the site's
    sitemaps (robots.txt, /sitemap.xml; site.sitemaps names them) are
    crawled whenever the link queue runs empty - pages no link leads to.

    Near-duplicates (site.similar_urls, default true): URLs that differ
    only in query values are one page (site.keep_query_params: those
    whose values matter); a '#' route is part of a page's identity when
    site.hash_routes is "pages" (true), never when "states" (false); by
    default ("learn") the first page with '#' links shows which are routes
    (learn_hash_routes: the main content changes) - kept in
    hash_routes.json beside the crawl output for later runs.
    A link to a file (is_download) is never a page; a page URL that
    answers with a file (file_response, the browser's download) is a
    "download" entry, recorded on the page linking to it (its downloads;
    the file kept only with site.keep_downloads). Page types (site.page_types, default on):
    pages with the same kinds of controls are one type; the first
    full_pages_per_type (2) of a type are crawled fully, the others get
    their scan and links only.

    Busy workers (site.fill_workers, default false): workers > 1 take
    the page next in the queue as soon as one is free, and each page is
    taken in as it ends (its links join the queue then); sitemap URLs fill
    the queue whenever it runs empty. A slow page then holds up no other,
    but which page comes when depends on the pages' times. Without it,
    pages are taken in in queue order (the oldest first; sitemap URLs only
    once no page runs): the same pages, in the same order, with any number
    of workers.

    Run time limit (max_hours, config "max_hours"): no page is started
    after it; running ones finish. Retry (site.retry_failed, default
    true): pages that failed on the network, a busy server (429 / 5xx) or
    a lost browser are crawled once more at the end of the run.

    Flows: a page whose URL redirects when opened directly (a checkout
    without a cart, a step of a wizard) is crawled again through the
    steps that led to its link - open the page the link was found on,
    replay the state's path, click the link (site.follow_flows, default
    true; at most site.max_flow_steps steps). Its own links carry the
    longer path, so a flow is followed step by step. A page that opens
    directly but whose link was found only after actions (a cart showing
    empty when opened directly) is opened through its steps too
    (site.compare_flows, default true; at most site.max_flow_probes, 20):
    crawled fully when its controls differ from the direct page's (page
    signature similarity below site.flow_similarity, 0.7), else kept as a
    scan ("same_as_direct").

    Popups (site.scan_popups, default true): a popup is part of the
    application - scanned once, then closed. The first page that closes a
    popup the run has not crawled yet (a ship-to country popup, a
    newsletter box, a cookie banner) is crawled once more, next, with its
    popups kept ("<page>-popups", site.popup_page_limits): their states and
    what their controls do (a country chosen, a currency shown). With
    pre_actions (site.first_visit_page, default true) it is crawled a
    third time as a new visitor meets it ("<page>-first-visit": a fresh
    session, no pre_actions, popups kept): a popup that shows only until
    the pre_actions' choice is made (a ship-to country popup). Every
    other page closes them and is crawled behind them. A flow to a link
    found there (only in a popup) is reached with the popups kept
    ("reach_with_popups"); they are closed once its steps are done.

    Coverage (coverage.json, and "coverage" in each crawl report): what
    each page's crawl went through and what a limit left - states not gone
    through, actions not tried and why - and the pages not crawled yet.
    Running the same command again fills the gaps (site.fill_gaps, default
    true): a page with gaps is continued from its saved states (a new
    pass, with its own limits); complete pages are reused.

    Re-check (recheck, else site.recheck, default false): a page crawled
    before is not reused unseen - it is opened and scanned only, and its
    fingerprint (its controls with their words, page_fingerprint) compared
    with the earlier one: unchanged, its results are kept; changed, it is
    crawled again (the earlier results go to its history); new pages are
    crawled. recheck.json lists the pages changed, unchanged, new and gone
    (no longer open), and the earlier pages this run did not reach. An
    unchanged page's links as its scan shows them now are followed (links
    its actions led to are the earlier ones). Pages reached by steps
    (flows, popups, first visit) are reused as before.

    deadline: the monotonic time no page is started after (crawl_rounds:
    one for all rounds; default from max_hours). recrawl_failed False:
    a page that failed for good before (an HTTP error, an empty page -
    not RETRYABLE_ERRORS) is kept as failed, not crawled again.
    """

    config = with_journeys(config)
    use_credentials(config)
    site = config.get("site") or {}
    max_pages = int(site.get("max_pages", 20))
    per_template = int(site.get("max_pages_per_template", 2))
    exclude = [re.compile(p) for p in site.get("exclude_url_patterns") or []]
    ignore = list(config.get("ignore_query_params") or [])
    site_config = dict(config, limits={**(config.get("limits") or {}), **(site.get("page_limits") or {})})

    # Pages listed in the config are always crawled fully ("_listed").
    queue = collections.deque([{**p, "_listed": True} for p in listed_pages(config)]
                              + [{"name": None, "url": config["start_url"]}])
    queued_links = set()  # pages (keys) a link put in the queue: queued once, not once per page linking to them
    seen, templates, entries = set(), {}, []
    keep = list(site.get("keep_query_params") or [])
    similar = site.get("similar_urls", True)

    routes = hash_routes(config)    # leads of '#' routes that are pages (site.hash_routes, or learned: adopt_routes)

    key_rules = site_rules(config)        # the page identity of the run (page_identity.SITE_PAGE)

    def key_of(url):
        return page_identity(url, key_rules)

    types = site.get("page_types") or {}
    types_on = types.get("enabled", True)
    # What makes two pages one type (site.page_types), with what a person's corrections teach (NEW-201).
    def template_of(url):
        return page_template(url, routes)

    config_words = call_words(config)          # its signatures' words: the config's, never this process's (NEW-202)
    type_rules = TypeRules.from_config(config, template_of)
    type_rules = learn_look(type_rules, corrected_pages(out_dir, type_rules, template_of, words=config_words))
    recheck = bool(site.get("recheck", False)) if recheck is None else bool(recheck)
    if site.get("use_sitemap", True):
        store = CrawlStore(out_dir)          # a resumed run reuses the sitemaps' URLs
        if store.exists(SITEMAP_URLS):
            listed = store.load_json(SITEMAP_URLS)
        else:
            listed = [u for u in sitemap_urls(config["start_url"], site.get("sitemaps"),
                                              int(site.get("max_sitemap_urls", 50000)))
                      if _allowed(u, config) and robots_allow(u, config)]
            store.root.mkdir(parents=True, exist_ok=True)
            with store.locked(SITEMAP_URLS):
                store.write_text(SITEMAP_URLS, json.dumps(listed, indent=1))
        log(f"sitemap: {len(listed)} page URLs")
    else:
        listed = []
    # Links first (the site's own navigation gives a varied mix of pages);
    # sitemap URLs fill in, SITEMAP_BATCH at a time, when the link queue is
    # empty and no page is running (so the same with any number of workers).
    backlog = [{"name": None, "url": u} for u in listed]
    follow_flows = site.get("follow_flows", True)
    max_flow_steps = int(site.get("max_flow_steps", 15))
    paths = {}            # normal URL -> first {"target", "url", "reach"} found for it (release order)
    gated = set()         # normal URLs that redirected when opened directly
    flows = set()         # normal URLs queued as a flow already
    out_dir = Path(out_dir)
    flush_summaries(out_dir)      # saves an earlier process left waiting (ARC-19: a crash) are in the files read below
    run_state = new_run_state()

    def adopt_routes(learned):
        """'#' routes a page learned (learn_hash_routes): pages of their own for the rest of the run - their
        identity, template and links - and kept beside the crawl output for a resumed or later run."""
        nonlocal config, site_config, routes, key_rules
        if not learned or not learned.get("leads") or config.get("_hash_routes") or routes_setting(config) is not None:
            return
        config = {**config, "_hash_routes": learned}
        site_config = {**site_config, "_hash_routes": learned}
        routes, key_rules = hash_routes(config), site_rules(config)
        store = CrawlStore(out_dir)
        store.root.mkdir(parents=True, exist_ok=True)
        store.write_text(HASH_ROUTES, json.dumps(learned, indent=1))

    if routes_setting(config) is None:
        known = CrawlStore(out_dir).read_json(HASH_ROUTES, None)
        if isinstance(known, dict):
            run_state["hash_routes"] = known
            adopt_routes(known)
    pending = []          # [(entry index, future)] in queue order
    crawled = 0
    deadline = deadline if deadline is not None else _run_deadline(config, max_hours)
    dispatched = {}       # entry index -> (item, name, folder, order): for the retry pass
    retried = not site.get("retry_failed", True)
    first_done = False    # the first crawled page runs alone (session, shared controls)
    scan_popups = site.get("scan_popups", True)
    popup_limits = {**POPUP_PAGE_LIMITS, **(site.get("popup_page_limits") or {})}
    popups_crawled = {p.get("name"): None for p in config.get("pages") or [] if p.get("dismiss_popups") is False}
    popups_seen = set()   # popups a "-popups" page of this run crawls
    compare_flows = site.get("compare_flows", True)
    flow_similarity = float(site.get("flow_similarity", 0.7))
    max_flow_probes = int(site.get("max_flow_probes", 20))
    direct = {}           # normal URL -> page signature of the page opened directly (C4)
    probes = 0
    # Folders named after their pages by an earlier run (page_names.py): by the URL-made name.
    renamed = {e["crawl_name"]: e["folder"] for e in CrawlStore(out_dir).read_json(SITE, []) or []
               if isinstance(e, dict) and e.get("crawl_name") and e.get("folder")}
    folder_keys = {}      # folder -> the page (key) of this run in it: two pages never share one (BUG-18)
    flow_names = {}       # a flow's URL-made name -> the page (key) it reaches: two flows never share one
    with_reach = set()    # entries opened with reach steps (not "opened directly")

    def held_by(folder, url, key):
        held = folder_keys.get(folder.name)
        if held is None and key == key_of(url):           # a plain page: an earlier run's report may hold another
            earlier = (PageFiles(folder).read(REPORT, {}) or {}).get("entry_url")
            held = key_of(earlier) if earlier else None
        return held

    def own_folder(name, url, key, full=None):
        """(name, folder) of a page: the URL-made name, unless another page has that folder (in this run, or an
        earlier run's report names another address there) - then the name with the address's own query words
        (?q=  -> "_q"; a kept value with letters too), never a counter. full: the name with the address's
        record ids, used only when nothing readable tells the two apart (named again after the crawl); an
        earlier run's folder named under it is still found."""
        folder = CrawlStore(out_dir).page_dir(renamed.get(name) or renamed.get(full) or _slug(name))
        if held_by(folder, url, key) not in (None, key):
            params = parse_qsl(urlparse(url).query, keep_blank_values=True)
            words = [k for k, _ in params] + [v for k, v in params if k in keep and re.search(r"[A-Za-z]", v)]
            if words:
                name = f"{name}_{'_'.join(words)}"
                folder = CrawlStore(out_dir).page_dir(renamed.get(name, _slug(name)))
            if full and full != name and held_by(folder, url, key) not in (None, key):
                name = full
                folder = CrawlStore(out_dir).page_dir(renamed.get(name, _slug(name)))
        folder_keys.setdefault(folder.name, key)
        return name, folder

    def url_made_name(url):
        """(name, full) a page is crawled under until it is named (page_names): its URL path's and '#/' route's
        words, a record's ID left out (record_ids, NEW-138) - and the same with them, for a clash nothing else
        tells apart."""
        route = hash_route(url, routes).lstrip("!").strip("/").replace("/", "_") if routes else ""
        full = _slug("_".join(part for part in (urlparse(url).path.strip("/").replace("/", "_") or "home", route)
                              if part))
        return url_folder_name(url, routes), full

    def queue_flow(target_key, compare_to=None):
        nonlocal probes
        path = paths.get(target_key)
        if not follow_flows or path is None or target_key in flows or len(path["reach"]) > max_flow_steps:
            return
        if compare_to is not None:
            if probes >= max_flow_probes:
                return
            probes += 1
        flows.add(target_key)
        target = path["target"]
        name, full = url_made_name(target)
        name = (name if flow_names.setdefault(name, target_key) == target_key else full) + "-flow"
        item = {"name": name, "url": path["url"], "reach": path["reach"], "target": target,
                "author_steps": int(path.get("author_steps") or 0)}
        if path.get("popups_kept"):
            item["reach_with_popups"] = True
        if compare_to is not None:
            item.update(compare_to=compare_to, flow_similarity=flow_similarity)
        queue.append(item)

    def compare_flow(target_key):
        # C4: a page whose link was found only after actions (path of 2+
        # steps) and that opened directly without a redirect: the flow is
        # opened too, and crawled when it shows another page.
        path = paths.get(target_key)
        if compare_flows and path is not None and len(path["reach"]) >= 2 and target_key in direct \
                and target_key not in gated:
            queue_flow(target_key, compare_to=direct[target_key])

    def record_download(index, info):
        """A page URL that answered with a file (GAP-13): a "download" entry with no folder, and a download of
        the page linking to it (its site entry and its report)."""
        entry = entries[index]
        folder = entry.pop("folder", None)
        if folder:
            with contextlib.suppress(OSError):
                CrawlStore(out_dir).page_dir(folder).rmdir()      # only when nothing was written there
        entry.update({"status": "download", "download": info, "reason": None})
        source = next((e for e in entries if e.get("url") == entry.get("linked_from") and e.get("folder")), None)
        if source is None:
            return
        source["downloads"] = [d for d in source.get("downloads") or [] if d.get("link") != info.get("link")] + [info]
        files = PageFiles(CrawlStore(out_dir).page_dir(source["folder"]))
        report = files.read(REPORT, None)
        if isinstance(report, dict):
            kept = [d for d in report.get("downloads") or [] if d.get("link") != info.get("link")]
            files.write(REPORT, json.dumps({**report, "downloads": kept + [info]}, indent=2, ensure_ascii=False))

    def release(index, result):
        nonlocal run_state, first_done
        report = result["report"]
        if not first_done and result.get("run_state") is not None:
            run_state, first_done = result["run_state"], True
        learned = (result.get("run_state") or {}).get("hash_routes")
        if learned is not None and run_state.get("hash_routes") is None:
            run_state["hash_routes"] = learned      # a later page was the first with '#' links
        adopt_routes(run_state.get("hash_routes"))
        if report.get("download"):
            record_download(index, report["download"])
            return
        entries[index].update({"status": "crawled" if report.get("finished") else "failed",
                               "reason": report.get("error"), "states": report.get("states"),
                               "transitions": report.get("transitions"), "duration_s": report.get("duration_s")})
        entries[index].update({k: report.get(k) for k in ("page_type", "light", "same_as_direct")
                               if report.get(k) is not None})
        if result.get("recheck"):
            entries[index]["recheck"] = result["recheck"]
            if result.get("recheck_reason"):
                entries[index]["recheck_reason"] = result["recheck_reason"]
            if result["recheck"] != "changed":
                entries[index].pop("resumed", None)
        new_popups = [closed.get("popup") for closed in report.get("popups_closed") or []
                      if closed.get("popup") and closed.get("popup") not in popups_seen]
        if scan_popups and new_popups and not entries[index].get("flow") and not popups_crawled:
            # Popups first met here: this page again, next, with them kept.
            popups_seen.update(new_popups)
            log(f"popups {', '.join(new_popups)}: crawled once on {entries[index]['url']} before they are closed")
            if config.get("pre_actions") and site.get("first_visit_page", True):
                # The pre_actions' choice (a country) can make a popup go away
                # for good: this page once more as a new visitor meets it.
                queue.appendleft({"name": f"{entries[index].get('name') or 'page'}-first-visit",
                                 "url": entries[index]["url"], "first_visit": True, "_listed": True,
                                 "limits": popup_limits})
            queue.appendleft({"name": f"{entries[index].get('name') or 'page'}-popups", "url": entries[index]["url"],
                             "dismiss_popups": False, "_listed": True, "limits": popup_limits})
        tabs = {tab.get("url") for tab in report.get("opened_tabs") or []}
        for link in report.get("links") or []:
            key = key_of(link)
            if _allowed(link, config) and key not in seen and robots_allow(link, config) and key not in queued_links:
                queued_links.add(key)
                queue.append({"name": None, "url": link, "linked_from": entries[index]["url"],
                              **({"opened_from": entries[index]["url"]} if link in tabs else {})})
        asked = entries[index]["url"]
        if report.get("redirected_to") and not entries[index].get("flow"):
            key = key_of(asked)
            gated.add(key)
            entries[index]["redirected_to"] = report["redirected_to"]
            queue_flow(key)
        elif report.get("finished") and not entries[index].get("flow") and not report.get("journey") \
                and report.get("page_signature") is not None and index not in with_reach:
            # A flow's page compares its signature with this one: like with like (a page reused from a run
            # whose site.page_types.signature was another: made again with this run's parts).
            direct[key_of(asked)] = report["page_signature"] if report_parts(report) == type_rules.parts \
                else signature_of(CrawlStore(out_dir).page_dir(entries[index].get("folder") or ""), report,
                                  type_rules.parts, words=config_words)
            compare_flow(key_of(asked))
        # Links found while popups were kept (a "-popups" page, a flow whose
        # steps start in a popup) are reached with the popups kept too.
        popups_kept = entries[index].get("template", "").endswith("#popups") or entries[index].get("reach_with_popups")
        for path in report.get("path_links") or []:
            key = key_of(path["target"])
            if _allowed(path["target"], config) and key not in paths and robots_allow(path["target"], config):
                paths[key] = {**path, "popups_kept": True} if popups_kept else path
                if key in gated:
                    queue_flow(key)
                else:
                    compare_flow(key)

    with summaries_on_error(out_dir, entries), \
            PagePool(workers, headed, browser, pacing=polite_pacing(config), auto=auto_workers(config)) as pool:
        registry = pool.new_registry() if types_on else None
        fill = bool(site.get("fill_workers")) and pool.workers > 1
        while True:
            limit = pool.capacity(len(pending)) if first_done or pool.workers == 1 else 1
            if not queue and backlog and crawled < max_pages and (not pending or fill and len(pending) < limit):
                queue.extend(backlog[:SITEMAP_BATCH])
                del backlog[:SITEMAP_BATCH]
            # Choose pages in queue order while a worker is free.
            out_of_time = deadline is not None and time.monotonic() >= deadline
            while queue and len(pending) < limit and not out_of_time and (
                    crawled < max_pages or queue[0].get("_retry") is not None):
                item = queue.popleft()
                if item.get("_retry") is not None:     # the retry pass: same entry, same folder
                    index = item["_retry"]
                    retry_item, name, folder, order = dispatched[index]
                    log(f"retry {entries[index]['url']} ({entries[index].get('reason')})")
                    page_type = None
                    if registry is not None:
                        page_type = PageTypeJob(registry, order, always_full=bool(retry_item.get("_listed")),
                                                wait_s=types.get("wait_s"), rules=type_rules,
                                                template=entries[index].get("template"))
                    entries[index]["retried"] = True
                    pending.append((index, pool.submit(site_config, {**retry_item, "name": name}, folder,
                                                       run_state, page_type=page_type)))
                    continue
                url = item.get("url") or config["start_url"]
                if item.get("target"):     # a flow: the target page, reached by steps from `url`
                    key = "flow:" + key_of(item["target"])
                    template = "flow:" + page_template(item["target"], routes)
                elif item.get("reach"):
                    key = key_of(url) + f"#reach:{item.get('name')}"
                    template = f"reach:{item.get('name')}"
                else:
                    key, template = key_of(url), page_template(url, routes)
                    if item.get("dismiss_popups") is False:   # the same URL with its popups crawled
                        key, template = key + "#popups", template + "#popups"
                if key in seen:
                    continue
                seen.add(key)
                entry = {"url": item.get("target") or url, "template": template, "name": item.get("name")}
                if item.get("opened_from"):          # a tab an action opened there (GAP-12)
                    entry["opened_from"] = item["opened_from"]
                if item.get("linked_from"):          # the page whose link queued it (a file: its download, GAP-13)
                    entry["linked_from"] = item["linked_from"]
                if item.get("target"):
                    entry.update({"flow": True, "from": url, "steps": len(item.get("reach") or [])})
                    if item.get("reach_with_popups"):
                        entry["reach_with_popups"] = True

                if any(p.search(entry["url"]) for p in exclude):
                    entries.append({**entry, "status": "skipped", "reason": "excluded"})
                    continue
                if templates.get(template, 0) >= per_template:
                    entries.append({**entry, "status": "skipped", "reason": "template limit"})
                    continue

                # A '#/' route a page of its own (routes): its route is part of the URL-made name.
                if item.get("name"):              # a configured page or flow keeps its own name and folder
                    name = item["name"]
                    folder = CrawlStore(out_dir).page_dir(renamed.get(name, _slug(name)))
                else:
                    name, full = url_made_name(url)
                    name, folder = own_folder(name, url, key, full)
                report_file = PageFiles(folder).path(REPORT)
                previous = _read_report(report_file)       # a report cut off mid-write: crawled again (BUG-19)
                templates[template] = templates.get(template, 0) + 1
                crawled += 1
                entries.append({**entry, "name": name, "folder": folder.name, "crawl_name": name})
                if previous and previous.get("label"):
                    item = {**item, "label": previous["label"]}
                if item.get("reach"):
                    with_reach.add(len(entries) - 1)

                order = crawled - 1
                finished_full = previous and previous.get("finished") and not previous.get("light")
                gaps = finished_full and not (previous.get("coverage") or {}).get("complete", True)
                deeper = 0
                if finished_full and not gaps:
                    # Complete at the depth limit it was crawled with; a raised max_depth leaves its deeper states open.
                    page_limits = {**site_config["limits"], **(item.get("limits") or {})}
                    deeper = _open_below_depth(folder, previous,
                                               int(page_limits.get("max_depth", PAGE_LIMITS["max_depth"])))
                if (gaps or deeper) and site.get("fill_gaps", True) and folder.name not in hold:
                    # Crawled before with gaps: continued (pass 2, 3 ...). Not
                    # the pages crawl_rounds holds back (`hold`): reused as they are.
                    entries[-1]["continued"] = True
                    if deeper:
                        entries[-1]["deeper"] = deeper
                    if registry is not None:
                        registry[order] = {"sig": signature_of(folder, previous, type_rules.parts, words=config_words),
                                           "name": previous.get("label"), "template": template,
                                           "structure": previous.get("page_structure"),
                                           "form": form_of(folder, previous, words=config_words)}
                    left =(f"{deeper} states below the raised max_depth" if deeper else
                            f"{len((previous.get('coverage') or {}).get('states_not_explored') or [])} states, "
                            f"{(previous.get('coverage') or {}).get('actions_not_tried', 0)} actions left")
                    log(f"[{crawled}/{max_pages}] continue {entry['url']} (pass {int(previous.get('passes') or 1) + 1}: {left})")
                    dispatched[len(entries) - 1] = (item, name, folder, order)
                    pending.append((len(entries) - 1, pool.submit(site_config, {**item, "name": name, "_continue": True},
                                                                  folder, run_state, page_type=None)))
                elif recheck and previous and previous.get("finished") and not (
                        item.get("reach") or item.get("target") or item.get("first_visit")
                        or item.get("dismiss_popups") is False):
                    # Re-check: opened and scanned only; crawled again when it changed (recheck_page).
                    log(f"[{crawled}/{max_pages}] re-check {entry['url']}")
                    page_type = None
                    if registry is not None:
                        page_type = PageTypeJob(registry, order, always_full=bool(item.get("_listed")),
                                                wait_s=types.get("wait_s"), rules=type_rules, template=template)
                    dispatched[len(entries) - 1] = (item, name, folder, order)
                    pending.append((len(entries) - 1, pool.submit(site_config, {**item, "name": name}, folder,
                                                                  run_state, page_type=page_type, recheck=previous)))
                elif previous and (previous.get("finished") or not recrawl_failed and not RETRYABLE_ERRORS.search(
                        str(previous.get("error") or ""))):
                    # Finished before (or, recrawl_failed off, failed for good): reused.
                    entries[-1]["resumed"] = True
                    if registry is not None:
                        registry[order] = {"sig": signature_of(folder, previous, type_rules.parts, words=config_words),
                                           "name": previous.get("label"), "template": template,
                                           "structure": previous.get("page_structure"),
                                           "form": form_of(folder, previous, words=config_words)}
                    pending.append((len(entries) - 1, _Done({"report": previous, "run_state": None})))
                else:
                    if recheck:
                        entries[-1]["recheck"] = "new"
                    via = f" (flow: {entry['steps']} steps from {url})" if entry.get("flow") else ""
                    log(f"[{crawled}/{max_pages}] crawl {entry['url']}{via}")
                    page_type = None
                    if registry is not None:
                        page_type = PageTypeJob(registry, order, always_full=bool(item.get("_listed")),
                                                wait_s=types.get("wait_s"), rules=type_rules, template=template)
                    dispatched[len(entries) - 1] = (item, name, folder, order)
                    pending.append((len(entries) - 1, pool.submit(site_config, {**item, "name": name}, folder,
                                                                  run_state, page_type=page_type)))
            if not pending:
                if out_of_time:
                    log("run time limit reached: no more pages started")
                    break
                if backlog and crawled < max_pages:
                    continue
                if queue and crawled < max_pages:
                    continue
                if not retried:
                    retried = True
                    again = [i for i, e in enumerate(entries) if i in dispatched and e.get("status") == "failed"
                             and RETRYABLE_ERRORS.search(e.get("reason") or "")]
                    if again:
                        log(f"retry pass: {len(again)} pages that failed on the network / a busy server")
                        queue.extendleft(reversed([{"_retry": i} for i in again]))
                        continue
                break
            if fill:
                # Every page that has ended is taken in now, a slow one holding up none.
                done = [item for item in pending if item[1].done()]
                if not done:
                    from concurrent.futures import FIRST_COMPLETED, wait
                    wait([future for _, future in pending], return_when=FIRST_COMPLETED)
                    done = [item for item in pending if item[1].done()]
                for item in done:
                    pending.remove(item)
                    release(item[0], _job_result(item[1]))
            else:
                # The oldest page first: its links join the queue before later pages' links.
                index, future = pending.pop(0)
                release(index, _job_result(future))
            if not first_done and pool.workers > 1 and not pending:
                first_done = True   # resumed pages only: the workers start their own sessions

    for item in list(queue) + backlog:
        if item.get("_retry") is not None:
            continue
        url = item.get("target") or item.get("url") or config["start_url"]
        if key_of(url) not in seen:
            seen.add(key_of(url))
            reason = "run time limit" if deadline is not None and time.monotonic() >= deadline else "max_pages reached"
            entries.append({"url": url, "template": page_template(url, routes), "name": None,
                            "status": "skipped", "reason": reason})

    out_dir.mkdir(parents=True, exist_ok=True)
    flush_summaries(out_dir)      # pages saved alone while this run went on (ARC-19) are in site.json first
    # Under the lock the portal and a journey add pages with (with_site_entries): a page they added while this
    # run went on has its folder, and earlier_pages keeps it.
    write_site_and_coverage(out_dir, entries)
    if recheck:
        write_recheck(out_dir, entries)
        try:
            recheck_folder(CrawlStore(out_dir).page_dir("page")).parent.rmdir()   # the re-checks' scans are gone
        except OSError:
            pass
    return entries


def crawl_rounds(config, out_dir, headed=False, browser=None, workers=1, max_hours=None, max_rounds=None,
                 recheck=None):
    """
    Site mode in rounds: once a run of crawl_site has handled every page,
    it starts again from the pages still missing something - pages with
    gaps are continued (a new pass, with its own limits), pages that
    failed on the network / a busy server are crawled again; complete
    pages and pages that failed for good are reused. Stops when nothing
    is missing, a round added nothing (no page, state or transition),
    after max_rounds (site.max_rounds, default 5) or at the run time
    limit (one deadline for all rounds). Returns (entries, rounds run).

    A page whose last pass left more work than it found (growing: each
    pass uncovers more states and actions than it gets through) is not
    continued in this run's later rounds (site.rounds_hold_growing,
    default true): it stays a page with gaps, and the next run continues
    it. Rounds go on for the other pages.

    recheck (crawl_site): the first round re-checks the known pages; later
    rounds fill gaps as before.
    """

    config = with_journeys(config)    # one run stamp for every round: a recorded journey's steps send once (SEC-87)
    site = config.get("site") or {}
    rounds = int(max_rounds if max_rounds is not None else site.get("max_rounds", DEFAULT_MAX_ROUNDS))
    deadline = _run_deadline(config, max_hours)
    entries, size, done, hold = [], None, 0, set()
    for number in range(1, max(rounds, 1) + 1):
        if number > 1:
            log(f"round {number} of {rounds}: {len(left['gaps'])} pages with gaps, "
                f"{len(left['failed'])} failed on the network / a busy server - starting again from them")
        entries = crawl_site(config, out_dir, headed=headed, browser=browser, workers=workers, deadline=deadline,
                             recrawl_failed=number == 1, hold=frozenset(hold),
                             recheck=recheck if number == 1 else False)
        done = number
        left = missing_pages(out_dir, entries)
        if site.get("rounds_hold_growing", True):
            grown = [folder for folder in left["gaps"] if folder not in hold and growing(
                PageFiles(Path(out_dir) / folder).read(REPORT, {}) or {})]
            if grown:
                hold.update(grown)
                log(f"round {number}: {len(grown)} pages with gaps not continued in later rounds - their last pass "
                    f"left more than it did ({', '.join(grown[:5])}{' ...' if len(grown) > 5 else ''}); "
                    "the next run continues them")
            left = {**left, "gaps": [folder for folder in left["gaps"] if folder not in hold]}
        if not left["gaps"] and not left["failed"]:
            log(f"round {number}: nothing missing")
            break
        if deadline is not None and time.monotonic() >= deadline:
            log(f"round {number}: run time limit reached ({len(left['gaps'])} pages with gaps, "
                f"{len(left['failed'])} failed left)")
            break
        if size is not None and _site_size(entries) == size:
            log(f"round {number}: nothing new found ({len(left['gaps'])} pages with gaps, "
                f"{len(left['failed'])} failed left) - no more rounds")
            break
        size = _site_size(entries)
        if number == rounds:
            log(f"round {number}: max_rounds reached ({len(left['gaps'])} pages with gaps, "
                f"{len(left['failed'])} failed left)")
    return entries, done
