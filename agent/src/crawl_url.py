"""One page again into an existing output (crawl_url) and the page names."""

import re
import tempfile
from pathlib import Path
from crawl_store import REPORT, STATES, CrawlStore, PageFiles
from crawl_common import _site_entry, log
from crawl_guards import _allowed
from crawl_secrets import use_credentials
from crawl_run_state import new_run_state
from crawl_signatures import _jaccard, signature_of, signature_parts
from crawl_words import call_words
from crawl_pacing import polite_pacing, robots_allow
from crawl_history import (_key_function, _type_similarity, archive_page, find_page, HISTORY_KEEP, known_pages,
                           new_page_folder, recrawl_failed, restore_archived, settle_page_type, type_like,
                           type_signatures, type_verdicts)
from crawl_report import _merge_entries
from crawl_states import adopt_scan
from crawl_workers import PagePool


def crawl_url(config, out_dir, url, name=None, scan_only=False, depth=0, max_pages=20, headed=False,
              history_dir=None, keep=HISTORY_KEEP, browser=None):
    """
    One page of a crawl output crawled again, or a new page added to it
    (the platform's re-crawl of one page): its earlier results move to
    its history first (archive_page), its page type is settled
    (settle_page_type) and site.json / coverage.json get its entry.
    scan_only: its scan only (one state, a screenshot, no actions).

    depth > 0: its links too, that many levels. Each linked page is
    scanned first: a known page whose controls are alike (page signature)
    is left as it is; a known page whose controls changed and a new page
    of no known type are crawled fully; a new page like a known type is
    kept as its scan (as site mode does with look-alike pages). At most
    max_pages pages are opened. Returns the site entries written.
    """

    use_credentials(config)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    site = config.get("site") or {}
    exclude = [re.compile(p) for p in site.get("exclude_url_patterns") or []]
    site_config = dict(config, limits={**(config.get("limits") or {}), **(site.get("page_limits") or {})})
    similarity = _type_similarity(config)
    key_of = _key_function(config)
    entries = known_pages(out_dir)
    run_state = new_run_state()
    written, seen, opened = [], set(), 0
    queue = [(url, 0)]

    def crawl(pool, page_config, folder, reason):
        previous = PageFiles(folder).read(REPORT)
        version = archive_page(folder, history_dir, keep, reason=reason)
        result = pool.submit(site_config, page_config, folder, run_state).result()
        report = result["report"]
        if recrawl_failed(report) and version is not None:
            # The earlier results stay the page's (BUG-95); its entry says the crawl again failed.
            log(f"  the crawl again did not finish ({report.get('error')}): earlier results kept")
            kept = restore_archived(folder, version, history_dir, keep) or previous or {}
            return {**kept, "recrawl_error": str(report.get("error") or "did not finish")}
        if report.get("finished"):
            report["page_type"] = settle_page_type(out_dir, folder, previous, config, entries)
        return report

    with PagePool(1, headed, browser, pacing=polite_pacing(config)) as pool:
        while queue and opened < max_pages:
            target, level = queue.pop(0)
            if key_of(target) in seen:
                continue
            seen.add(key_of(target))
            if level and (not _allowed(target, config) or any(p.search(target) for p in exclude)
                          or not robots_allow(target, config)):
                continue
            known = find_page(out_dir, target, config, entries)
            folder = CrawlStore(out_dir).page_dir(known["folder"] if known else
                                new_page_folder(out_dir, target, name if level == 0 else None))
            if not known and folder.is_dir():
                # No word of its address tells it from a crawled page (new_page_folder gave that page's folder): its
                # title and headings may, so it is scanned first and named from them as a saved scan is
                # (new_page_name) - never a counter. Nothing tells them apart: its scan joins that page as a state.
                opened += 1
                with tempfile.TemporaryDirectory() as tmp:
                    probe_folder = Path(tmp) / folder.name
                    probe = pool.submit(site_config, {"name": folder.name, "url": target, "_listed": True,
                                                      "scan_only": True}, probe_folder, run_state).result()["report"]
                    if not probe.get("finished"):
                        log(f"  {target} could not be scanned ({probe.get('error')}): left as it is")
                        continue
                    title = (name if level == 0 else None) or next(       # the name a person gave it, else its title
                        (s.get("title") for s in PageFiles(probe_folder).read(STATES, []) or []
                         if isinstance(s, dict) and s.get("title")), None)
                    named = None
                    if title:
                        from page_names import new_page_name, page_headings
                        named = new_page_name(out_dir, target, title, page_headings(probe_folder))[0]
                    if not named or CrawlStore(out_dir).page_dir(named).is_dir():
                        log(f"  {target}: nothing in its address, title or headings tells it apart from the page "
                            f"{named or folder.name}: its scan joins that page")
                        entry = adopt_scan(out_dir, probe_folder, config, url=target, history_dir=history_dir,
                                           keep=keep, reason="nothing tells it apart from the page of its name")
                        written.append(entry)
                        entries.append(entry)
                        continue
                folder = CrawlStore(out_dir).page_dir(named)
            page_name = (known or {}).get("name") or folder.name
            page_config = {"name": page_name, "url": target, "_listed": True}
            label = (PageFiles(folder).read(REPORT, {}) or {}).get("label")
            if known and label:
                page_config["label"] = label
            opened += 1
            if level == 0:
                log(f"{'scan' if scan_only else 'crawl'} {target} -> {folder.name}"
                    f"{' (known page)' if known else ' (new page)'}")
                report = crawl(pool, dict(page_config, scan_only=scan_only), folder,
                               "scanned again" if scan_only else "crawled again")
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    probe_folder = Path(tmp) / folder.name
                    probe = pool.submit(site_config, dict(page_config, scan_only=True), probe_folder,
                                        run_state).result()["report"]
                    if not probe.get("finished"):
                        log(f"  level {level}: {target} could not be scanned ({probe.get('error')}): left as it is")
                        continue
                    signature = set(probe.get("page_signature") or [])     # made with the config's parts
                    if known:
                        before = signature_of(folder, PageFiles(folder).read(REPORT, {}) or {},
                                              signature_parts(config), words=call_words(config))
                        if before is not None and _jaccard(signature, set(before)) >= similarity:
                            log(f"  level {level}: {target} unchanged ({folder.name})")
                            continue
                        reason = "its controls changed (re-crawl from a page)"
                    else:
                        # A type a person joined it to is its type; one they said it is not, or of another form
                        # (NEW-90), is not "like" it (NEW-226): crawled.
                        verdicts = type_verdicts(out_dir, entries, config, target, probe.get("page_form"),
                                                 probe.get("page_structure"), call_words(config))
                        kind, score = type_like(signature, type_signatures(out_dir, entries,
                                                                           signature_parts(config),
                                                                           call_words(config)), verdicts)
                        if kind and score >= similarity:
                            log(f"  level {level}: new page {target} like type {kind}: kept as its scan")
                            entry = adopt_scan(out_dir, probe_folder, config, url=target, history_dir=history_dir,
                                               keep=keep, reason="new page like a known type")
                            written.append(entry)
                            entries.append(entry)
                            continue
                        reason = "new page (re-crawl from a page)"
                log(f"  level {level}: crawl {target} -> {folder.name} ({reason})")
                report = crawl(pool, page_config, folder, reason)
            entry = _site_entry(target, folder, report, known)
            if report.get("recrawl_error"):
                entry["recrawl_error"] = report["recrawl_error"]
            written.append(entry)
            entries = [e for e in entries if e.get("folder") != entry["folder"]] + [entry]
            if (report.get("finished") and level < depth and not report.get("light")
                and not report.get("recrawl_error")):
                queue.extend((link, level + 1) for link in report.get("links") or [])
    if opened >= max_pages and queue:
        log(f"max_pages ({max_pages}) reached: {len(queue)} linked pages not looked at")
    _merge_entries(out_dir, written)
    return written


def name_pages(config, out_dir, only=None):
    """
    When a crawl ends: its new page folders named after their pages and
    its page types named (page_names.py: the local model, when it runs and
    the config's page_names.type_names is "model"). A naming problem never
    fails the crawl: the pages keep their URL-made names.
    """

    from page_names import name_crawl
    try:
        name_crawl(out_dir, config, only=only, log=log)
    except (OSError, ValueError, KeyError) as error:
        log(f"page names: not changed ({type(error).__name__}: {error})")
