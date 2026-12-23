"""Rounds of a site crawl: what is left, what is missing, coverage and recheck files."""

from pathlib import Path
from crawl_store import RECHECK, REPORT, SITE, CrawlStore, PageFiles
from crawl_common import _now_iso, _read_json, _site_entry, log
from crawl_run_state import RETRYABLE_ERRORS


RECHECK_FILE = RECHECK


def write_recheck(out_dir, entries):
    """
    recheck.json of a re-check run (crawl_site recheck): the pages that
    changed (crawled again), stayed the same (kept), are new (crawled), are
    gone (no longer open: the error) and the earlier pages this run did not
    reach (kept as they were: no crawled page links to them now, or a
    limit). Returns it.
    """

    lists = {"changed": [], "unchanged": [], "new": [], "gone": [], "not_reached": []}
    for entry in entries:
        row = {"page": entry.get("name"), "url": entry.get("url"), "folder": entry.get("folder")}
        if entry.get("recheck") in lists:
            if entry.get("recheck_reason"):
                row["reason"] = entry["recheck_reason"]
            lists[entry["recheck"]].append(row)
        elif entry.get("kept") == "earlier run":
            lists["not_reached"].append(row)
    data = {"summary": {key: len(rows) for key, rows in lists.items()}, "checked_at": _now_iso(), **lists}
    store = CrawlStore(out_dir)
    with store.locked(RECHECK):
        store.write_json(RECHECK, data)
    log("re-check: " + ", ".join(f"{len(rows)} {key.replace('_', ' ')}" for key, rows in lists.items())
        + f" -> {store.path(RECHECK)}")
    return data


def earlier_pages(out_dir, entries):
    """
    The pages of the crawl output this run did not reach - an earlier run
    crawled them (a page with its popups kept, a page past this run's
    max_pages, one saved from a browser tab) and their folders hold their
    results - as site entries ("kept": "earlier run"): site.json keeps
    listing every page of the crawl, as the routes (crawl_scans.py, which
    read the folders) see them.
    """

    out_dir = Path(out_dir)
    listed = {entry.get("folder") for entry in entries if entry.get("folder")}
    before = CrawlStore(out_dir).read_json(SITE, []) or []
    before = {entry["folder"]: entry for entry in before if isinstance(entry, dict) and entry.get("folder")
              and entry.get("status") in ("crawled", "failed")}
    kept = []
    for child in sorted(out_dir.iterdir()) if out_dir.is_dir() else []:
        if child.name in listed or not PageFiles(child).is_file(REPORT):
            continue
        entry = before.get(child.name)
        report = PageFiles(child).read(REPORT, {}) or {}
        if entry is None:
            entry = _site_entry(report.get("entry_url") or "", child, report, via="earlier run")
        else:
            # Typed or named after its entry was written (a captured page typed by link_captured, a page named
            # by page_names): the report's page type and name, not the entry's old ones (BUG-22).
            entry = {**entry, **{key: report[key] for key in ("page_type", "display_name") if report.get(key)}}
        kept.append({**entry, "kept": "earlier run"})
    if kept:
        log(f"site: {len(kept)} pages of earlier runs this run did not reach kept in site.json")
    return kept


DEFAULT_MAX_ROUNDS = 5


def growing(report):
    """
    True when a page's last pass left more work than it found (states not
    gone through + actions not tried, work_left >= work_left_before): each
    pass uncovers more than it does (a product's size and colour states),
    so another round would not finish it either.
    """

    last = (report.get("pass_log") or [{}])[-1]
    before, after = last.get("work_left_before"), last.get("work_left")
    return before is not None and after is not None and after >= before


def missing_pages(out_dir, entries):
    """
    {"gaps": [...], "failed": [...]} of a site run: the folders of the
    pages a next round can still add to - pages with gaps (fill_gaps),
    and pages that failed on the network / a busy server (a page that
    failed for good - an HTTP error, an empty page - would fail again).
    """

    gaps, failed = [], []
    for entry in entries:
        if not entry.get("folder") or entry.get("status") not in ("crawled", "failed"):
            continue
        report_file = PageFiles(Path(out_dir) / entry["folder"]).path(REPORT)
        report = _read_json(report_file, {}) or {}        # a cut-off report reads as none (BUG-19)
        coverage = report.get("coverage") or {}
        if not report.get("finished"):
            if RETRYABLE_ERRORS.search(str(report.get("error") or entry.get("reason") or "")):
                failed.append(entry["folder"])
        elif not report.get("light") and coverage and not coverage.get("complete", True):
            gaps.append(entry["folder"])
    return {"gaps": gaps, "failed": failed}


def _site_size(entries):
    """(pages crawled, states, transitions) of a site run: what a round adds to."""

    crawled = [e for e in entries if e.get("status") == "crawled"]
    return (len(crawled), sum(e.get("states") or 0 for e in crawled),
            sum(e.get("transitions") or 0 for e in crawled))
