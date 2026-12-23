"""
State-transition crawler for the recorder-based pipeline: scans a page,
performs one action at a time, rescans when the page changed and records
the states and transitions. No model is needed.

Usage (from agent/src):
    python crawler.py --config ../crawl_configs/<app>.json [--page NAME] [--site]
                      [--workers N] [--out DIR] [--library DIR] [--headed] [--quiet]
                      [--identity NAME]
    python crawler.py --config ../crawl_configs/<app>.json --sign-in NAME
    python crawler.py --config ../crawl_configs/<app>.json --out DIR --url URL [--name NAME]
                      [--scan-only] [--depth N] [--max-pages N] [--history DIR] [--keep N]
    python crawler.py --act URL --action '{"type": "click", "target": {"text": "Sort"}}'
    python crawler.py --compare BEFORE.scan.json AFTER.scan.json
    python crawler.py --state-id SCAN.scan.json

Parts (sections below):
    M1  compare_scans, state_id          scan diff and state identity
    M2  act, settle                      one action -> settle -> rescan
    M3  PageCrawl                        every state of one page
        popups / overlays                closed on page open (dismiss_popups); each popup
                                         saved first, once, as a page "popup-<label>"
                                         (save_popup_page); coverage.json "popups" lists
                                         any popup closed but never saved (popup_coverage)
    M4  crawl_pages, export_library      the config's pages; parallel workers
    M5  crawl_site                       pages discovered from links
        identities / secrets             signed-in crawls (--sign-in, "identity")
        journeys                         deep pages reached step by step ("journeys";
                                         the app's recordings too: recording_reader.py)
    M6  crawl_url, adopt_scan            one page again into an existing output
                                         (earlier results kept as history: archive_page);
        add_scan_state                   a scan as one more state of a known page

Files (ARC-17): this file is the entry point (the command line below) and re-exports every name of the crawl_*.py
parts, so `crawler.<name>` still works for the portal and the tests:
    crawl_common        the run context (RUN), log, limits, element and report helpers
    crawl_compare / crawl_frames / crawl_forms / crawl_signatures    scans, states, frames, forms, page types
    crawl_perform / crawl_watch / crawl_act / crawl_waits            one action, its settling, the rescan
    crawl_popups / crawl_dialogs / crawl_guards / crawl_downloads    overlays, dialogs, what is not allowed, files
    crawl_secrets / crawl_identity / crawl_journeys                  signed-in crawls and journeys
    crawl_candidates / crawl_routes / crawl_words                    what to try on a page, hash routes, words
    crawl_page          PageCrawl: every state of one page
    crawl_pages / crawl_workers / crawl_resources                    the config's pages, parallel workers
    crawl_site / crawl_coverage / crawl_pacing                       site mode rounds, coverage, robots and pacing
    crawl_history / crawl_states / crawl_url / crawl_report          earlier results, one page again, summaries

Scan shape (recorder n.scan.json format, see agent/src/page_scanner.py):
    { "version":..., "tool":..., "meta":{"url",...},
      "elements": [ {"key":..., "element":{...}} ] }
"""

import atexit
import collections
import contextlib
import copy
import base64
import functools
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse

import secret_values
from crawl_store import (COVERAGE, PAGE_SUMMARY, PAGE_TYPES, PENDING, RECHECK, RECORDED_RUNS, REPORT, RUN_SUMMARY, SCANS,
                         SCREENSHOTS, SITE, STATES, TRANSITIONS, CRAWL_LOG, CrawlStore, PageFiles, in_scans,
                         ROLES, SITEMAP_URLS, HASH_ROUTES, History, error_ref, library_scan, scan_after_action, scan_name,
                         file_renumbered, shot_name, shot_ref, with_pending, HISTORY_INFO)
from page_identity import (LANDED_PAGE, ROUTE_LEADS, SITE_PAGE, STATE_TRACKING, STATE_URL, canonical_path,
                           fragment_lead, hash_route, is_paging, page_identity, route_leads, routes_of, routes_setting, same_page,
                           site_rules)
from page_names import added_words, language_files, word_lists
from stable_selectors import data_rule_notes
from page_types import (DEFAULT_PARTS, at_own_url, STRUCTURE_PARTS, TypeRules, carried_groups, decide_in_order,
                        structure_digest, type_summary)
from safe_files import file_lock, write_text as write_safely
from workspace import workspace_dir
from crawl_common import (_AMOUNT, _canonical_path, _CURRENCY, _file_stamp, _flatten, _name, _now_iso,
                          _number_patterns, _PARENTHESISED_COUNT_RE, _progress, _read_json, _read_report,
                          _report_view, _REPORT_VIEWS, _role_name, _site_entry, _slug, _SWALLOWED, _usable_selectors,
                          _VIEW_FIELDS, _visible, CLICK_ROLES, EXIT_PAGES_FAILED, log, NAVIGATION_ATTEMPTS,
                          NAVIGATION_RETRY_WAIT_MS, note_ignored, PAGE_LIMITS, page_template, RestoreError, RUN,
                          run_exit_code, RunContext, TEXT_INPUT_TYPES, TEXT_ROLES, TRACKING_PARAMS,
                          UNUSABLE_SELECTOR_KINDS, UTM_RE)
from crawl_compare import (_class_signature, _collapse, _CSS_ATTRIBUTE_RE, _CSS_ID_RE, _CSS_NTH_RE, _css_shape,
                           _identity_tokens, _ignore_params, _match_pass, _normalize_numbers, _region, _scan_url,
                           _state_signature, _url_signature, COLLECTION_MIN, compare_scans, CONTENT_REGION,
                           structural_signature, volatile_signatures)
from crawl_forms import (_control_state, _FORM_VALUES_SCRIPT, _is_form_field, _PAGE_FACTS_SCRIPT, add_form_values,
                         add_page_language, CLOSED_SHADOW_SCRIPT, CONTROL_STATES, FIELD_ROLES, FIELD_TAGS, FILLED,
                         form_value, MAX_FIELD_MESSAGE, sensitive_field)
from crawl_frames import (_FRAME_SELECTOR_SCRIPT, _frame_url, _same_site_frames, _token_base, add_frame_scans,
                          FRAME_HOP, FRAME_MAX_DEPTH, FRAME_MIN_HEIGHT, FRAME_MIN_SIZE, FRAME_READY_MS,
                          FRAME_READY_SCRIPT, MAX_TAB_PAGES, near_match, NEAR_MATCH_MAX, NEAR_MATCH_PX, state_id,
                          TAB_SETTLE_MS)
from crawl_downloads import (_disposition_name, _keep_limit, _kept_name, _note_length, _page_types,
                             _WINDOWS_DEVICE_NAMES, download_record, file_response, FileDownload,
                             keep_download_folder, MAX_KEPT_DOWNLOAD_BYTES)
from crawl_guards import _allowed, is_download, on_site_url, refuse_typing_off_site, UNNAMED_SUBMIT
from crawl_words import (_words_from, CRAWL_WORDS, crawl_words, field_kind, generated_value, remember_words,
                         TYPE_VALUES, check_languages, words_of)
from crawl_secrets import (_flat_secrets, _git_ignored, _SECRETS, HASH_ROUTE_PAGES, MAX_SIGN_INS_PER_RUN,
                           MIN_REDACTED_LENGTH, MissingSecret, redact, resolve_secrets, RobotsDisallowed,
                           SECRET_REF_RE, secrets_available, session_expired, SESSION_MAX_HOURS,
                           SIGN_IN_LOCK_S, SIGN_IN_WAIT_MINUTES, sign_in_wait_minutes, SIGNED_IN_WAIT_MS, totp_code,
                           TOTP_DIGITS, TOTP_PERIOD_S, use_credentials, write_session)
from crawl_resources import (AUTO_CHECK_S, AUTO_CPU_BUSY, AUTO_MAX_WORKERS, AUTO_RESERVE_MB, AUTO_WORKER_MEMORY_MB,
                             auto_workers, CpuLoad, free_memory_mb, parse_workers, room_for)
from crawl_perform import (_action_label, _click_covered_spot, _healed_locator, _ignored_keys, _INPUT_REF_RE,
                           _MARK_HOVER_ANCESTORS, _MARK_IGNORED, _NETWORK_TYPES, _option, _QUIET_SCRIPT,
                           _ROLE_PATTERN_RE, _selector_locator, _SPOT_SCRIPT, _TEXT_PASS_SCRIPT,
                           _UNMARK_HOVER_ANCESTORS, _with_inputs, add_text_entries, add_text_pass,
                           covered_by_neighbour, describe_action, EDITABLE_WAIT_MS, element_selector,
                           FALLBACK_WAIT_S, locator_for, make_editable, mark_ignored, NAVIGATION_READY, perform,
                           reveal_by_hover, REVEAL_HOVER_LEVELS, REVEAL_HOVER_WAIT_MS, SETTLE_DEFAULTS,
                           TEXT_PASS_MAX, TEXT_PASS_MAX_LENGTH, text_pass_options)
from crawl_watch import (_check_responsive, ActivityWatch, MAX_GUARD_BLOCKED, MAX_WRITE_REQUESTS, PageFrozen,
                         READ_METHODS, settle, WriteGuard)
from crawl_act import _path_of, _volatile_keys, _without_noise, act, calibrate_noise
from crawl_waits import (_CHANGE_WATCH_READ, _CHANGE_WATCH_START, _css_target, _LOAD_ON_SCROLL_SCRIPT,
                         _NOT_ACTIONABLE, _not_actionable_reason, _present, _QUICK_FINGERPRINT_SCRIPT, _unchanged,
                         _WARM_UP_SCRIPT, load_on_scroll, POPUP_PAGE_LIMITS, precheck, quick_fingerprint,
                         STABLE_CHECK_MS, STABLE_WAIT_KEPT_POPUPS_MS, undo_action, wait_until_stable)
from crawl_run_state import (_retry_after, _shared_identity, _Unavailable, check_page_selectors, clean_page_scans,
                             FRESH_SESSION_AFTER_429, FRESH_SESSION_WAIT_MS, image_suffix, MAX_ERROR_SNAPSHOTS,
                             MAX_REPLAY_MISSES, measure_visibility, new_run_state, OFFLINE_ERRORS,
                             OFFLINE_RETRY_MAX_S, OFFLINE_RETRY_S, PAGE_ERROR_ATTEMPTS, page_screenshot,
                             PARTIAL_WRITE_EVERY, RETRYABLE_ERRORS, SCAN_JSON, screenshot_suffix, setup_storage,
                             SHARED_REGIONS, SITE_CHECK_TIMEOUT_MS)
from crawl_popups import (_covered, _POPUP_SCRIPT, _popup_words, _still_shown, _unmark_popup, COVER_CHECK_MS,
                          detect_popups, dismiss_popups, EMPTY_SCAN_RETRIES, EMPTY_SCAN_WAIT_MS, MAX_POPUPS,
                          popup_coverage, popup_focus, popup_page_name, POPUP_PAGE_PREFIX, POPUP_WORDS, popup_words,
                          save_popup_page, uncover)
from crawl_dialogs import (_closes_only, _denied, _deny_phrase, _DIALOG_SCRIPT, _form_submit, _input_value, _inside,
                           _is_control, _LIVE_CONTROLS, _MARK_SHOWN_SCRIPT, add_dialog_questions, asked_questions,
                           DIALOG_CONFIRM, dialog_confirms, dialog_questions, dialog_words, mark_shown_controls,
                           MAX_DIALOG_TEXT, MAX_LAYER_TEXT, MAX_NEW_PART_CONTROLS)
from crawl_signatures import (_control_kind, _CONTROL_ROLES, _CONTROL_TAGS, _jaccard, _page_controls,
                              FINGERPRINT_PARTS, form_of, known_fingerprint, page_fingerprint, page_signature,
                              page_structure, page_type_decision, PageTypeJob, report_parts, set_signature, signature_of,
                              signature_parts, signature_parts_field)
from crawl_candidates import (_action_identity, _CSS_STEP_NTH_RE, _link_url, _opens, _paging_param, _plain,
                              _prioritized, _repeat_group, _replayable, _sample_repeated, candidate_actions,
                              is_show_more, learned_anchors, MAX_PAGING_LINKS, paging_of, reveal_more)
from crawl_identity import (browser_storage, identity_config, run_login, session_file, SESSION_RESTORED_KEY, sign_in,
                            signed_in, split_session_storage)
from crawl_journeys import (_MOVES_ON_TYPES, _target_words, check_journeys, expect_shown, journey_value, moves_on,
                            OPTIONAL_STEP_TIMEOUT_MS, skipped_ahead, stop_page_actions, with_journeys)
from crawl_pacing import (_fetch_text, _normal_url, _ROBOTS, _ROBOTS_SKIPPED, _SITEMAP_LOC_RE, browser_user_agent,
                          CRAWLER_NAME, DEFAULT_PAGE_LOADS_PER_MINUTE, Pacer, page_key, polite_pacing, robots_allow,
                          robots_rules, ROBOTS_TIMEOUT_S, SITEMAP_BATCH, SITEMAP_TIMEOUT_S, sitemap_urls,
                          SITEMAP_USER_AGENT)
from crawl_routes import (_main_text, _MAIN_TEXT_SCRIPT, _NAMES_ANCHOR_SCRIPT, _route_denied, _site_page_rules,
                          HASH_ROUTE_SETTLE_MS, hash_routes, learn_hash_routes, route_fragments)
from crawl_page import first_recorded_run, MAX_PASS_LOG, PageCrawl, work_left
from crawl_pages import (_run_deadline, crawl_pages, export_library, listed_pages, load_config,
                         refresh_site_entry, with_defaults, with_run_limits)
from crawl_report import (_busy_by_slot, _flush_all_summaries, _merge_entries, _PAGE_KEYS, _page_keys, _run_passes,
                          _site_page_keys, _SUMMARY_GUARD, _SUMMARY_STATE, _summary_state, _timed_flush,
                          _write_page_summary, _write_summaries, flush_summaries, next_run, NOT_CRAWLED_NEXT,
                          page_summary_entry, PAGE_SUMMARY_FILE, page_type_summary, PERFORMED, scan_links, site_list,
                          SUMMARY_DEFER_PAGES, SUMMARY_FLUSH_SAVES, SUMMARY_FLUSH_SECONDS, update_page_summary,
                          with_site_entries, write_coverage, write_page_summary, write_run_summary)
from crawl_workers import (_alive, _crawl_page_job, _Done, _hide_main_module, _job_result, _restore_main_module,
                           _WORKER, _worker_relaunch, _worker_start, PagePool, recheck_folder, recheck_page)
from crawl_site import _open_below_depth, crawl_rounds, crawl_site, summaries_on_error, write_site_and_coverage
from crawl_coverage import (_site_size, DEFAULT_MAX_ROUNDS, earlier_pages, growing, missing_pages, RECHECK_FILE,
                            write_recheck)
from crawl_history import (_key_function, _type_similarity, archive_page, closest_type, find_page, folder_entries,
                           history_folder, HISTORY_KEEP, known_pages, new_page_folder, page_history, recrawl_failed,
                           restore_archived, settle_page_type, type_like, type_signatures, type_verdicts,
                           write_scan_page)
from crawl_states import (_renamed, _with_state_id, add_scan_state, adopt_scan, copy_to_history, remove_page,
                          remove_states, replace_scan_state, staged_state)
from crawl_url import crawl_url, name_pages


# ============================================================
# CLI
# ============================================================

_CRAWL_LOCKS = contextlib.ExitStack()


def hold_output_folder(out):
    """Holds <out>/crawl.lock for this crawl (released by the end of main, or by the system if the process
    dies): a second crawl of the same folder, here or in another process, is refused in plain words."""

    try:
        _CRAWL_LOCKS.enter_context(file_lock(Path(out) / "crawl", timeout=0))
    except TimeoutError:
        raise RuntimeError(f"another crawl is writing {out} right now: wait for it to finish, "
                           "or crawl into another output folder") from None


def main(argv=None):
    """Runs the crawl command (_main); the output folder's lock is let go when it ends."""

    try:
        return _main(argv)
    finally:
        _CRAWL_LOCKS.close()


def _main(argv=None):
    import argparse

    from qe_common import load_env_file
    load_env_file()   # agent/.env: a recording's secrets (${env:...}), not overriding the environment

    parser = argparse.ArgumentParser(description="State-transition crawler.")
    parser.add_argument("--config", help="crawl config JSON (agent/crawl_configs/*.json)")
    parser.add_argument("--out", help="output folder (default agent/output/crawl/<app>)")
    parser.add_argument("--page", help="crawl only this page of the config")
    parser.add_argument("--site", action="store_true", help="site mode: discover pages (config 'site')")
    parser.add_argument("--library", help="also export the state scans as a scan library here")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="compare two scan JSON files and print effects")
    parser.add_argument("--state-id", metavar="SCAN",
                        help="print the state id of a scan JSON file")
    parser.add_argument("--ignore-query", nargs="*", default=None,
                        help="extra query params to ignore in state ids")
    parser.add_argument("--act", metavar="URL",
                        help="open URL, scan, perform --action once, print the transition")
    parser.add_argument("--action", help='action JSON, e.g. {"type": "click", "target": {"text": "Sort"}}')
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--sign-in", metavar="IDENTITY",
                        help="sign in as this config identity (its login steps, else you sign in in the "
                             "browser window) and save its session; no crawl")
    parser.add_argument("--sign-in-wait-minutes", type=float, metavar="MINUTES",
                        help="--sign-in: how long you have to sign in in the browser window (default: the "
                             "identity's or config's sign_in_wait_minutes, else 5)")
    parser.add_argument("--identity", metavar="IDENTITY",
                        help="crawl every page signed in as this identity (default out: <app>_<identity>)")
    parser.add_argument("--quiet", action="store_true", help="no per-action progress lines")
    parser.add_argument("--max-hours", type=float, default=None,
                        help="stop starting pages after this many hours (default: config 'max_hours', none)")
    parser.add_argument("--rounds", type=int, default=None,
                        help="site mode: rounds that start again from the pages still missing something "
                             f"(default: config site.max_rounds or {DEFAULT_MAX_ROUNDS}; 1 = one run only)")
    parser.add_argument("--recheck", action="store_true", default=None,
                        help="site mode: open each page crawled before and scan it only; crawl again only the pages "
                             "that changed, and new ones (recheck.json: changed / unchanged / new / gone)")
    parser.add_argument("--max-depth", type=int, default=None,
                        help="this run's max_depth: actions in from a page as opened (default: config limits.max_depth)")
    parser.add_argument("--max-minutes-per-page", type=float, default=None,
                        help="this run's max_minutes_per_page (default: config limits.max_minutes_per_page)")
    parser.add_argument("--max-states-per-page", type=int, default=None,
                        help="this run's max_states_per_page (default: config limits.max_states_per_page)")
    parser.add_argument("--workers", default=None,
                        help="pages crawled at once, each in its own browser, or 'auto' (as many as free memory "
                             "and CPU allow; default: config 'workers' or 1)")
    parser.add_argument("--page-summary", metavar="OUT",
                        help="write OUT/page_summary.json (what the application map lists) from a crawl output; no crawl")
    parser.add_argument("--no-index", action="store_true",
                        help="do not update the application index (app_index.py) after the crawl")
    parser.add_argument("--url", help="crawl this one URL into --out: a known page again (its results move to "
                                      "its history) or a new page")
    parser.add_argument("--name", help="--url: the page name of a new page (default: from its URL path)")
    parser.add_argument("--scan-only", action="store_true", help="--url: the page's scan only, no actions")
    parser.add_argument("--depth", type=int, default=0,
                        help="--url: also follow its links this many levels into pages that are new or changed")
    parser.add_argument("--max-pages", type=int, default=20, help="--url: at most this many pages opened")
    parser.add_argument("--history", help="--url: page history folder (default <out>.history)")
    parser.add_argument("--keep", type=int, default=HISTORY_KEEP, help="--url: versions kept per page")
    args = parser.parse_args(argv)

    if args.page_summary:
        pages = write_page_summary(args.page_summary)
        print(f"page summary: {len(pages)} pages -> {CrawlStore(args.page_summary).path(PAGE_SUMMARY)}")
        return 0

    if args.compare:
        before = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
        after = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        print(json.dumps(compare_scans(before, after), indent=2, ensure_ascii=False))
        return 0   # a check option only prints its answer: no crawl, no browser (NEW-213)

    if args.state_id:
        scan = json.loads(Path(args.state_id).read_text(encoding="utf-8"))
        words = words_of(load_config(args.config)) if args.config else None   # that config's words, else the default ones
        print(state_id(scan, ignore_query_params=args.ignore_query, words=words))
        return 0

    if args.act:
        if not args.action:
            parser.error("--act needs --action")
        try_action(args.act, json.loads(args.action), headed=args.headed,
                   ignore_query_params=args.ignore_query)
        return 0

    if args.config:
        RUN.verbose = not args.quiet
        config = load_config(args.config)
        if args.max_depth is not None and args.max_depth < 0:
            parser.error("--max-depth must be 0 or more")
        if args.max_minutes_per_page is not None and args.max_minutes_per_page <= 0:
            parser.error("--max-minutes-per-page must be more than 0")
        if args.max_states_per_page is not None and args.max_states_per_page < 1:
            parser.error("--max-states-per-page must be 1 or more")
        config = with_run_limits(config, max_depth=args.max_depth, max_minutes_per_page=args.max_minutes_per_page,
                                 max_states_per_page=args.max_states_per_page)
        if args.sign_in:
            try:
                sign_in(config, args.sign_in, headed=args.headed or not (identity_config(config, args.sign_in).get("login")),
                        wait_minutes=args.sign_in_wait_minutes)
            except (RuntimeError, ValueError) as error:   # MissingSecret is a RuntimeError
                log(f"sign in failed: {error}")
                return 1
            return 0
        name = _slug(config["app"])
        if args.identity:
            identity_config(config, args.identity)
            config["identity"] = args.identity
            name += "_" + _slug(args.identity)
        out = Path(args.out) if args.out else workspace_dir(__file__) / "output" / "crawl" / name
        workers = args.workers or config.get("workers") or 1   # a number, or "auto"
        out.mkdir(parents=True, exist_ok=True)
        try:
            hold_output_folder(out)
        except RuntimeError as error:
            print(f"stopped: {error}", file=sys.stderr)
            return 1
        RUN.log_file = str(CrawlStore(out).path(CRAWL_LOG))
        started = time.monotonic()
        run_limits = ", ".join(f"{k} {v}" for k, v in (("max_depth", args.max_depth),
                                                        ("max_minutes_per_page", args.max_minutes_per_page),
                                                        ("max_states_per_page", args.max_states_per_page)) if v is not None)
        log(f"start: config {args.config}, {'site mode' if args.site else 'pages'}, {workers} worker(s), out {out}"
            + (f", this run's limits: {run_limits}" if run_limits else ""))
        try:
            if args.url:
                written = crawl_url(config, out, args.url, name=args.name, scan_only=args.scan_only,
                                    depth=max(0, args.depth), max_pages=max(1, args.max_pages), headed=args.headed,
                                    history_dir=args.history, keep=max(1, args.keep))
                log(f"url: {len(written)} page(s) written: " + ", ".join(
                    f"{e['folder']} ({e['status']}, {e.get('states')} states)" for e in written))
                failed = sum(1 for e in written if e["status"] == "failed")
                done = len(written) - failed
                # One page (the platform's re-crawl): no model call unless page_names.single_pages is "model".
                single = (config.get("page_names") or {}).get("single_pages", "code")
                name_pages({**config, "page_names": {**(config.get("page_names") or {}),
                                                     **({} if single == "model" else {"names": "code"})}},
                           out, only={e["folder"] for e in written})
                if not args.no_index:
                    from app_index import open_index
                    index = open_index(out, keep=True)        # the crawler keeps its index file
                    log(f"application index: {index.info()['scans']} scans -> {index.path}")
                    index.close()
                return run_exit_code(done, failed)
            if args.site:
                entries, rounds = crawl_rounds(config, out, headed=args.headed, workers=workers,
                                               max_hours=args.max_hours, max_rounds=args.rounds, recheck=args.recheck)
                crawled = [e for e in entries if e["status"] == "crawled"]
                log(f"site: {len(crawled)} pages crawled, {len(entries) - len(crawled)} not crawled "
                    f"({rounds} round{'s' if rounds > 1 else ''}) -> {CrawlStore(out).path(SITE)}")
                failed = sum(1 for e in entries if e["status"] == "failed")
                done = len(crawled)
            else:
                reports = crawl_pages(config, out, only=args.page, headed=args.headed, workers=workers,
                                      max_hours=args.max_hours)
                failed = sum(1 for r in reports if not r["finished"])
                done = len(reports) - failed
            name_pages(config, out)
        except (MissingSecret, RobotsDisallowed) as error:
            log(f"stopped: {error}")
            return 1
        except KeyboardInterrupt:
            log("stopped (Ctrl+C): finished pages are kept; run the same command again to resume (--site)")
            write_run_summary(out, time.monotonic() - started, workers, config=config)
            return 130
        write_run_summary(out, time.monotonic() - started, workers, config=config)
        if config.get("identities"):
            linked = link_roles(config, out)
            log(f"roles: {len(linked['pages'])} pages across {len(linked['roles'])} role crawl(s) -> {ROLES}")
        if not args.no_index:
            # What each state shows, for the routes (crawl_scans.py): only new or changed pages are read.
            from app_index import open_index
            index = open_index(out, keep=True)        # the crawler keeps its index file
            log(f"application index: {index.info()['scans']} scans -> {index.path}")
            index.close()
        if args.library:
            written = export_library(out, args.library)
            log(f"library: {len(written)} scans -> {args.library}")
        if failed:
            log(f"finished: {done} pages crawled, {failed} failed (coverage.json pages_failed)")
        return run_exit_code(done, failed)


# ------------------------------------------------------------
# Roles (GAP-11): each identity is its own crawl (<app>_<identity>, the guest
# crawl <app>). The same page (site page identity) as each role sees it is
# linked in roles.json of every role's crawl output.
# ------------------------------------------------------------

GUEST_ROLE = "guest"


def role_crawls(config, out_dir):
    """{role: crawl output folder} of the application's crawls beside out_dir that exist (the guest's and each identity's)."""

    root, app = Path(out_dir).parent, _slug(config["app"])
    found = {GUEST_ROLE: root / app}
    found.update({name: root / f"{app}_{_slug(name)}" for name in config.get("identities") or {}})
    found[config.get("identity") or GUEST_ROLE] = Path(out_dir)
    return {role: folder for role, folder in found.items() if CrawlStore(folder).exists(SITE)
            or CrawlStore(folder).page_folders()}


def link_roles(config, out_dir):
    """
    Links each page to the same page of the other roles' crawls (page
    identity under the config's site rules; flows, journeys and popup pages
    are no URL's page) and writes it as roles.json into every role's crawl:
    {"roles": {role: crawl folder name}, "pages": [{"page", "url",
    "roles": {role: page folder}}]}. Returns that.
    """

    key_of = _key_function(config)
    crawls = role_crawls(config, out_dir)
    pages = {}
    for role, folder in crawls.items():
        for entry in known_pages(folder):
            if entry.get("status") != "crawled" or not entry.get("url") or not at_own_url(entry):
                continue
            key = key_of(entry["url"])
            pages.setdefault(key, {"page": key, "url": entry["url"], "roles": {}})["roles"].setdefault(role, entry["folder"])
    linked = {"roles": {role: folder.name for role, folder in crawls.items()},
              "pages": [pages[key] for key in sorted(pages)]}
    for folder in crawls.values():
        CrawlStore(folder).write_json(ROLES, linked)
    return linked


def try_action(url, action, headed=False, ignore_query_params=None):
    """Open a page, scan it, perform one action and print the transition."""

    from playwright.sync_api import sync_playwright
    from page_scanner import scan_page

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(url, wait_until="load")

        scan = lambda pg: scan_page(pg, page_name="try", build="crawler")
        with ActivityWatch(page) as watch:
            settle(page, watch)
        before = scan(page)
        noise = calibrate_noise(page, before, scan)

        _, transition = act(page, before, action, scan, noise=noise,
                            ignore_query_params=ignore_query_params)
        browser.close()

    print(json.dumps(transition, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    # Run as the importable module "crawler", so parallel workers (which
    # import it by name) find the functions they are given.
    import crawler
    sys.exit(crawler.main())
