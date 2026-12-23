"""Earlier results of a page: report views, history archive, page lookup and type settling."""

import json
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse
import secret_values
from crawl_store import (PAGE_TYPES, REPORT, SCANS, SCREENSHOTS, SITE, STATES, TRANSITIONS, CrawlStore, PageFiles,
                         History, scan_name, shot_name, with_pending, HISTORY_INFO)
from page_identity import page_identity, site_rules
from crawl_common import _now_iso, _slug, page_template
from crawl_frames import state_id
from crawl_words import call_words, crawl_words
from crawl_secrets import redact
from crawl_run_state import clean_page_scans, image_suffix, SCAN_JSON
from crawl_signatures import (_jaccard, closest_type, form_of, page_signature, report_parts, signature_of,
                              signature_parts, signature_parts_field)
from page_types import DEFAULT_SIMILARITY, TypeRules, at_own_url, learn_look, unlike


# ============================================================
# M6: one page again (a scan of one page, a re-crawl from a page)
# ============================================================

HISTORY_KEEP = 5   # earlier versions kept per page (--keep)


def history_folder(out_dir):
    """Where a crawl output's page history is kept: <out>.history next to it (not a crawl output itself)."""

    return CrawlStore(out_dir).history_root()


def archive_page(folder, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    Moves a page folder's current results (report, states, transitions,
    scans, screenshots) into its history: <history>/<page>/<time>/, with
    history.json saying when and why. Only the last `keep` versions stay.
    History is for failure analysis; nothing reads it to find locators.
    Returns the version folder, or None when the page had no results.
    """

    folder = Path(folder)
    report = PageFiles(folder).read(REPORT)
    if report is None:
        return None
    history = History(history_dir or history_folder(folder.parent))
    target = history.next_version(folder.name)
    target.mkdir(parents=True)
    for item in list(folder.iterdir()):
        shutil.move(str(item), str(target / item.name))
    info = {"page": folder.name, "archived_at": _now_iso(), "reason": reason,
            "entry_url": report.get("entry_url"), "states": report.get("states"),
            "transitions": report.get("transitions"), "page_type": report.get("page_type"),
            "scan_only": bool((report.get("coverage") or {}).get("scan_only")),
            "page_signature": report.get("page_signature")}
    history.write_info(target, json.dumps(info, indent=2, ensure_ascii=False))
    history.keep_last(folder.name, keep)
    return target


def recrawl_failed(report):
    """Whether a crawl of a page again did not finish (a download is a page that finished as a file)."""

    return not (report or {}).get("finished") and not (report or {}).get("download")


def restore_archived(folder, version, history_dir=None, keep=HISTORY_KEEP):
    """
    A crawl of a known page again that did not finish (the site down, an
    HTTP 500, a sign-in problem) never replaces its good results (BUG-95):
    the failed results go to its history (for failure analysis) and the
    version archive_page moved there before the crawl comes back as the
    page's results. Returns the restored report (None when there was no
    version to restore: the folder is left as it is).
    """

    folder = Path(folder)
    if version is None or not Path(version).is_dir():
        return None
    version = Path(version)
    report = PageFiles(folder).read(REPORT) or {}
    # keep + 1: the version to restore is not the one a full history drops.
    archive_page(folder, history_dir, keep + 1,
                 reason=f"a crawl again that did not finish ({str(report.get('error') or 'no report')[:200]})")
    for item in list(folder.iterdir()) if folder.is_dir() else []:
        shutil.rmtree(item) if item.is_dir() else item.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    for item in list(version.iterdir()):
        if item.name != HISTORY_INFO:
            shutil.move(str(item), str(folder / item.name))
    shutil.rmtree(version, ignore_errors=True)
    History(history_dir or history_folder(folder.parent)).keep_last(folder.name, keep)
    return PageFiles(folder).read(REPORT)


def page_history(folder, history_dir=None):
    """A page's earlier versions, newest first: [{"version", "path", ...history.json}]."""

    folder = Path(folder)
    history = History(history_dir or history_folder(folder.parent))
    versions = []
    for version in history.versions(folder.name, newest_first=True):
        versions.append({"version": version.name, "path": str(version),
                         **(history.read_info(version, {}) or {})})
    return versions


def write_scan_page(folder, scan, url, name, label, screenshot=None, config=None, source="scan"):
    """
    A page folder holding one scan, as a scan-only crawl writes it (one
    state, no transitions, "light"): for scans taken outside a crawl (the
    recorder's page scans). screenshot: JPEG or PNG bytes. Returns the report.
    """

    folder = Path(folder)
    scan = secret_values.clean_scan(scan, config)      # password fields blanked, the config's secrets hidden
    url = redact(url)
    PageFiles(folder).make_dir(SCANS)
    PageFiles(folder).write(scan_name(1), json.dumps(scan, **SCAN_JSON))
    shot = None
    if screenshot:
        PageFiles(folder).make_dir(SCREENSHOTS, parents=False)
        shot = shot_name(1, image_suffix(screenshot))
        PageFiles(folder).path(shot).write_bytes(screenshot)
    meta = scan.get("meta") or {}
    ignore = list((config or {}).get("ignore_query_params") or [])
    words = call_words(config)      # the config's own words with crawl_words.json's, never this process's (NEW-202)
    states = [{"state_id": state_id(scan, ignore_query_params=ignore, words=words), "n": 1,
               "url": meta.get("url") or url,
               "title": meta.get("title"), "depth": 0, "reached_by": None, "left_page": False,
               "scan": scan_name(1), "screenshot": shot, "path": []}]
    PageFiles(folder).write(STATES, json.dumps(states, indent=2, ensure_ascii=False))
    PageFiles(folder).write(TRANSITIONS, "[]")
    report = {
        "page": name, "label": label, "entry_url": url, "finished": True, "error": None, "duration_s": 0,
        "states": 1, "transitions": 0, "statuses": {}, "skipped": {}, "limits_hit": [f"scan only ({source})"],
        "noise_keys": [], "volatile_signatures": [], "popups_closed": [],
        # made with the parts of the config's site.page_types.signature: like the crawl's pages, a type it joins
        "page_signature": page_signature(scan, signature_parts(config), words),
        **signature_parts_field(signature_parts(config)),
        "page_type": None, "light": True, "passes": 1,
        "coverage": {"complete": True, "scan_only": True, "states_explored": [], "states_not_explored": [],
                     "actions_not_tried": 0, "not_tried": [], "why": {}},
        "links": [], "redirected_to": None, "path_links": [], "source": source,
    }
    report = redact(report)
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    return report


def known_pages(out_dir):
    """A crawl output's pages (crawled or failed, with a folder): site.json, else its page folders' reports."""

    out_dir = Path(out_dir)
    store = CrawlStore(out_dir)
    site = store.read_json(SITE)
    if isinstance(site, list):
        site = with_pending(site, store.pending_entries())    # saves not written yet too (ARC-19)
        return [e for e in site if e.get("folder") and e.get("status") in ("crawled", "failed")]
    return folder_entries(out_dir)


def folder_entries(out_dir):
    """Site entries of a crawl output's page folders, from their reports (a folder without one is none)."""

    entries = []
    store = CrawlStore(out_dir)
    for folder in store.page_folders():
        report = store.page(folder).read(REPORT, {}) or {}
        url = report.get("entry_url") or ""
        entries.append({"url": url, "template": page_template(url), "name": report.get("page") or folder,
                        "folder": folder, "status": "crawled" if report.get("finished") else "failed",
                        "page_type": report.get("page_type"), "light": report.get("light"),
                        **({"journey": report["journey"]} if report.get("journey") else {})})
    return entries


def _key_function(config):
    """The site mode's page identity of a URL under a config (page_identity.site_rules)."""

    rules = site_rules(config)
    return lambda url: page_identity(url, rules)


def find_page(out_dir, url, config, entries=None):
    """
    The crawl's page for a URL (the site mode's page identity, page_key),
    or None. A page crawled with its popups kept, a flow, a journey
    checkpoint or a page reached by steps is never the page of a URL.
    """

    key_of = _key_function(config)
    wanted = key_of(url)
    for entry in reversed(entries if entries is not None else known_pages(out_dir)):   # the last entry wins
        if not at_own_url(entry):
            continue
        if entry.get("url") and key_of(entry["url"]) == wanted:
            return entry
    return None


def new_page_folder(out_dir, url, name=None, title=None):
    """
    A folder name for a page not crawled yet: `name`; else, its title
    known, as page_names.py names a crawl's pages; else as site mode
    names it (its URL path). Taken: a word of its URL (path, query) tells
    it apart, else a clash word - never a number (page_names.distinct).
    No word left: that page's folder, which exists - the address alone does
    not tell them apart, so the caller looks at the page's title and
    headings before it decides (crawl_url scans it first; adopt_scan names
    it from its scan, or joins it to that page as one more state).
    """

    from page_names import NameClash, base_folder, clash_hints, distinct, path_segments
    if title and not name:
        from page_names import new_page_name
        return new_page_name(out_dir, url, title)[0]
    base = _slug(name) if name else _slug("_".join(path_segments(url)) or "home")
    if not (Path(out_dir) / base).exists():
        return base

    def slug(text, room):
        # _slug's folder, `room` long (base_folder keeps the added word when it cuts)
        return re.sub(r"[^\w-]+", "-", str(text or "")).strip("-").lower()[:room].strip("-") or "page"

    words = base.replace("-", " ")

    def folder(candidate):
        return base_folder(words, candidate, 60, slug)

    try:
        return folder(distinct(words, lambda candidate: (Path(out_dir) / folder(candidate)).exists(), clash_hints(url)))
    except NameClash:
        return base


def type_signatures(out_dir, entries=None, parts=None, words=None):
    """{page type: signature set}: each type's first fully crawled page's page_signature. parts: made with
    these signature parts (signature_of: like with like with the page compared with them); None: as written.
    words: the word lists a signature made again is made with; None: the crawl's own (crawl_words of out_dir)."""

    out_dir = Path(out_dir)
    if parts is not None and words is None:
        words = crawl_words(out_dir)
    types = {}
    for kind, folder, report, _ in _fully_crawled(out_dir, entries):
        if kind in types:
            continue
        signature = report.get("page_signature") if parts is None else \
            signature_of(folder, report, parts, words=words)
        if signature is not None:
            types[kind] = set(signature)
    return types


def _fully_crawled(out_dir, entries=None):
    """(page type, page folder, report, site entry) of each fully crawled page of a type, in crawl order."""

    store = CrawlStore(out_dir)
    for entry in entries if entries is not None else known_pages(out_dir):
        kind = entry.get("page_type")
        if not kind or entry.get("light") or entry.get("status") != "crawled":
            continue
        yield kind, store.page_dir(entry["folder"]), store.page(entry["folder"]).read(REPORT, {}) or {}, entry


def type_verdicts(out_dir, entries, config, url, form=None, structure=None, words=None, template=None):
    """
    (apart, joined): what the crawl config says of the known page types for a page at this URL with this form
    (page_form) and structure (page_structure), read with the rules a crawl groups its pages by (page_types.TypeRules
    with the look its corrections choose, learn_look; NEW-226). apart: the types it never joins on its likeness
    alone - a person said it and one of their pages are not one type (site.page_types.not_one_type), or their first
    fully crawled page is unlike it (page_types.unlike: another form, NEW-90, or not alike in the finer look) and no
    person said they are one type. joined: the type a person said it is one type with (site.page_types.one_type),
    the first in crawl order, and not one it was also said not to be; None. words: the config's (call_words).
    template: the page's URL template as the crawl grouped it (its site.json entry's: a page reached by steps has
    one no URL makes, page_types.NAMED_PATTERNS); None: made from `url` (NEW-232).
    """

    from crawl_signatures import corrected_pages
    from type_corrections import _template_of
    template_of = _template_of(out_dir, config)
    rules = TypeRules.from_config(config, template_of)
    if not (rules.apart or rules.together or (form and rules.forms_apart) or (structure and rules.finer_look)):
        return set(), None
    if words is None:
        words = crawl_words(out_dir)
    rules = learn_look(rules, corrected_pages(out_dir, rules, template_of, words=words))
    entries = entries if entries is not None else known_pages(out_dir)
    templates = {}      # {page type: its crawled pages' URL templates}, in crawl order
    for entry in entries:
        if entry.get("page_type") and entry.get("status") == "crawled":
            templates.setdefault(entry["page_type"], set()).add(
                entry.get("template") or template_of(entry.get("url") or ""))
    template = template or template_of(url or "")
    apart, joined = rules.verdicts(template, templates)
    seen = set(apart) | set(joined)
    for kind, folder, report, _ in _fully_crawled(out_dir, entries):
        if kind in seen:
            continue
        seen.add(kind)
        other_form = form_of(folder, report, words=words) if form and rules.forms_apart else None
        if unlike(rules, form, structure, other_form, report.get("page_structure")):
            apart.add(kind)
    return apart, (joined[0] if joined else None)


def type_like(signature, types, verdicts):
    """(page type, similarity) of a page that is not typed yet: the type a person joined it to (verdicts:
    type_verdicts), else the type most like its signature among `types` ({page type: signature}) leaving out those
    it is kept apart from (crawl_signatures.closest_type)."""

    apart, joined = verdicts
    if joined:
        return joined, 1.0
    return closest_type(signature, types, apart)


def _type_similarity(config):
    return float((((config.get("site") or {}).get("page_types") or {}).get("similarity", DEFAULT_SIMILARITY)))


def settle_page_type(out_dir, folder, previous, config, entries=None):
    """
    The page type of a page crawled again or scanned alone (no site run
    decides it): the type a person said it is one type with (the crawl
    config's site.page_types.one_type), else its earlier type while its
    controls are alike (signature similarity >= site.page_types.similarity),
    else the type it is most like, else a new type named after the page
    (added to page_types.json when the crawl has one) - never a type a
    person said it is not (not_one_type) or one of another form
    (type_verdicts). Written into the page's crawl_report.
    """

    out_dir, folder = Path(out_dir), Path(folder)
    report = PageFiles(folder).read(REPORT, {}) or {}
    # Signatures compared like with like: made with the config's parts (site.page_types.signature).
    parts = signature_parts(config)
    words = call_words(config)
    signature = set(signature_of(folder, report, parts, words=words) or [])
    similarity = _type_similarity(config)
    # A person's corrections (NEW-226) and types of another form (NEW-90): its earlier type is kept only when
    # neither keeps the page apart from it, and a type it was joined to comes first.
    entries = entries if entries is not None else known_pages(out_dir)
    own = next((entry.get("template") for entry in entries if entry.get("folder") == folder.name), None)
    apart, kind = type_verdicts(out_dir, entries, config, report.get("entry_url"),
                                form_of(folder, report, words=words), report.get("page_structure"), words,
                                template=own)       # a journey's page: its reach:<name>, not its start URL's
    if kind is None and previous and previous.get("page_type") and previous.get("page_signature") is not None \
            and previous["page_type"] not in apart and report_parts(previous) == parts \
            and _jaccard(signature, set(previous["page_signature"])) >= similarity:
        kind = previous["page_type"]
    if kind is None:
        best, score = closest_type(signature, type_signatures(out_dir, entries, parts, words), apart)
        if best and score >= similarity:
            kind = best
    if kind is None:
        kind = report.get("label") or folder.name
        store = CrawlStore(out_dir)
        with store.locked(PAGE_TYPES):
            types = store.read_json(PAGE_TYPES)
            if isinstance(types, dict) and kind not in types:
                types[kind] = {"name": report.get("page") or folder.name, "example": report.get("entry_url")}
                types[kind]["code_name"] = types[kind]["name"]
                store.write_json(PAGE_TYPES, types)
    report["page_type"] = kind
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    return kind
