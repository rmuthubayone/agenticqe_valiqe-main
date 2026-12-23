"""The pages of a config: defaults, limits, crawl_pages and the scan library export."""

import json
import time
from pathlib import Path
import state_home
from crawl_store import REPORT, SITE, STATES, CrawlStore, PageFiles, library_scan
from crawl_common import _slug, log
from crawl_secrets import use_credentials
from crawl_resources import auto_workers
from crawl_run_state import new_run_state
from crawl_journeys import with_journeys
from crawl_pacing import polite_pacing
from crawl_report import flush_summaries, site_list, with_site_entries, write_coverage
from crawl_workers import PagePool


# ============================================================
# M4: all pages of a config, scan library export
# ============================================================

# Settings every config gets (crawl_configs/defaults.json): e.g. frames of
# common platforms that are never part of an application (developer
# toolbars). A config's own value wins; lists are joined. A config with
# "use_defaults": false gets none of them.
SHIPPED_DEFAULTS = Path(__file__).resolve().parents[1] / "crawl_configs" / "defaults.json"


def installed_defaults_file():
    """The installation's defaults.json (its home's copy when a home is in use), asked when needed (NEW-286)."""
    return state_home.shared_crawl_configs() / "defaults.json"


def shared_defaults(defaults_file=None, fill_from_shipped=None):
    """The shared defaults of defaults_file, "//" notes included. An installation's own copy (its home's
    crawl_configs, copied once) gets the settings shipped since that it lacks from the code tree's file: its
    own values win. fill_from_shipped: None = only for the installation's file (the crawler's), True = for any file other
    than the shipped one (the portal's copy), False = never. {} when the file is missing."""

    defaults_file = defaults_file or installed_defaults_file()
    if not Path(defaults_file).exists():
        return {}
    defaults = json.loads(Path(defaults_file).read_text(encoding="utf-8"))
    if fill_from_shipped is None:
        fill_from_shipped = Path(defaults_file) == installed_defaults_file()
    if fill_from_shipped and Path(defaults_file).resolve() != SHIPPED_DEFAULTS.resolve() and SHIPPED_DEFAULTS.exists():
        try:
            defaults = {**json.loads(SHIPPED_DEFAULTS.read_text(encoding="utf-8")), **defaults}
        except (OSError, ValueError):
            pass
    return defaults


def with_defaults(config, defaults_file=None, fill_from_shipped=None):
    """The config with the shared defaults added (see shared_defaults). A config's own value wins; lists are joined."""

    defaults_file = defaults_file or installed_defaults_file()
    if not config.get("use_defaults", True) or not Path(defaults_file).exists():
        return config
    defaults = shared_defaults(defaults_file, fill_from_shipped)
    merged = dict(config)
    for key, value in defaults.items():
        if key.startswith("//"):
            continue
        if key not in merged:
            merged[key] = value
        elif isinstance(value, list) and isinstance(merged[key], list):
            merged[key] = list(dict.fromkeys(value + merged[key]))
    return merged


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    for required in ("app", "start_url"):
        if not config.get(required):
            raise ValueError(f"crawl config {path}: '{required}' is required")
    # The credentials file is named relative to the config.
    config["_config_dir"] = str(Path(path).resolve().parent)
    return with_journeys(with_defaults(config))


def with_run_limits(config, **limits):
    """
    The config with one run's page limits (--max-depth, --max-minutes-per-page,
    --max-states-per-page) over its
    own "limits" and site.page_limits; the config file is not changed. A page listed with
    its own limits, and a page kept with its popups (POPUP_PAGE_LIMITS), keep those.
    with_run_limits(config, max_depth=10, max_minutes_per_page=None)
    """

    limits = {key: value for key, value in limits.items() if value is not None}
    if not limits:
        return config
    config = dict(config, limits={**(config.get("limits") or {}), **limits})
    site = config.get("site")
    if isinstance(site, dict) and site.get("page_limits"):
        config["site"] = dict(site, page_limits={**site["page_limits"], **limits})
    return config


def _run_deadline(config, max_hours=None):
    """The monotonic time a run stops starting pages (--max-hours, config "max_hours"), or None."""

    hours = max_hours if max_hours is not None else config.get("max_hours")
    return time.monotonic() + float(hours) * 3600 if hours else None


def listed_pages(config):
    """The config's pages a crawl of the whole configuration crawls: a recorded journey the config does not
    choose (recording_reader.chosen) only when named (SEC-87)."""

    return [p for p in config.get("pages") or [] if p.get("chosen") is not False]


def crawl_pages(config, out_dir, only=None, headed=False, browser=None, workers=1, max_hours=None):
    """
    Crawls every page in config["pages"] (or the one named `only`). Returns
    the reports, in page order. workers > 1: the first page alone (it saves
    the session and the shared controls), then the others in parallel,
    each worker a process with its own browser.
    """

    config = with_journeys(config)
    use_credentials(config)   # a missing / tracked credentials file stops the run before any page
    pages = config.get("pages") or [{"name": "start", "reach": []}]
    if only:
        # A page, or every checkpoint of a journey.
        pages = [p for p in pages if p.get("name") == only or (p.get("journey") or {}).get("name") == only]
        if not pages:
            raise ValueError(f"no page or journey named {only!r} in the config")
    else:
        pages = listed_pages(config) or [{"name": "start", "reach": []}]

    run_state = new_run_state()
    deadline = _run_deadline(config, max_hours)
    with PagePool(workers, headed, browser, pacing=polite_pacing(config), auto=auto_workers(config)) as pool:
        first = pool.submit(config, pages[0], Path(out_dir) / _slug(pages[0].get("name")), run_state).result()
        run_state = first["run_state"]
        futures = []
        for page_config in pages[1:]:
            if deadline is not None and time.monotonic() >= deadline:
                log(f"run time limit reached: page {page_config.get('name')} and later ones not crawled")
                break
            pool.wait_for_room(futures)
            futures.append(pool.submit(config, page_config, Path(out_dir) / _slug(page_config.get("name")),
                                       run_state))
        reports = [first["report"]] + [future.result()["report"] for future in futures]
    entries = [{"name": p.get("name"), "url": p.get("url"), "folder": _slug(p.get("name")),
                "status": "crawled", **({"identity": p["identity"]} if p.get("identity") else {}),
                **({"journey": p["journey"]["name"]} if p.get("journey") else {})}
               for p in pages[:len(reports)]]
    write_coverage(out_dir, with_site_entries(out_dir, entries))
    return reports


def refresh_site_entry(out_dir, folder_name):
    """
    The site.json entry of a page typed or named after it was listed (a
    captured page typed by crawl_scans.link_captured) given its report's
    page type and name; a page not listed is left to the next site run
    (earlier_pages). True when the entry changed.
    """

    store = CrawlStore(out_dir)
    report = store.page(folder_name).read(REPORT, {}) or {}
    if not store.exists(SITE) or not isinstance(report, dict):
        return False
    flush_summaries(out_dir)      # a save waiting for this page is written first (ARC-19)
    fields = {key: report[key] for key in ("page_type", "display_name") if report.get(key)}
    with store.locked(SITE):
        site = site_list(out_dir)
        changed = False
        for entry in site:
            if entry.get("folder") == folder_name and any(entry.get(k) != v for k, v in fields.items()):
                entry.update(fields)
                changed = True
        if changed:
            store.write_json(SITE, site)
    return changed


def export_library(out_dir, library_dir):
    """
    Copies every page's state scans into a scan library the orchestrator
    reads (--scans-dir): <library>/<label>/<n>.scan.json, label =
    <app>_<page> (also the scans' meta.page). Returns the scan paths.
    """

    written = []
    for folder in CrawlStore(out_dir).all_pages():
        page = PageFiles(folder)
        report = page.load(REPORT)
        states = page.load(STATES)
        target = Path(library_dir) / report["label"]
        target.mkdir(parents=True, exist_ok=True)
        for state in states:
            destination = target / library_scan(state['n'])     # the library's layout, not the crawl's
            destination.write_text(page.read_text(state["scan"]), encoding="utf-8")
            written.append(destination)
    return written
