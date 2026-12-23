"""
Apps: applications, their environments and identities (4.7.1).

An application is a crawl config in agent/crawl_configs/ (defaults.json is the
shared base, not an application). Environments are platform config
(config/environments.json); an application without entries has one
environment, "default", from its crawl config.

The crawler knows no environments, so a crawl of another environment uses a
derived config written to data/envs/<app>.<env>.json: the app's config with
start_url / allowed_domains replaced and credentials_file made absolute (it is
resolved relative to the config's folder). The app's own file is never touched
by an environment switch. An environment with credentials of its own (GAP-22,
data/envs/<app>.<env>.secrets.json, out of git; env_credentials) crawls and
signs in with them instead of the application's credentials file. The "default" environment stores only what differs
from the crawl config, so it follows the config's start URL when that changes.

A new application starts from agent/crawl_configs/templates/new_application.json.
Archiving moves <app>.json (and its <app>.*.json files) into
agent/crawl_configs/Archieve/; restoring moves them back.

Secrets: identities reference credentials as ${secret:...} / ${env:...}; this
module reports which referenced keys exist, never their values.

Usage:
    apps = Apps(paths)
    apps.list(); apps.config_form("shop"); apps.save_config("shop", changes)
    apps.environment_config("shop", "qa")   # path of the config to crawl with
    apps.create("shop", "https://shop.example.com/", site_mode=True)
    apps.archive("shop"); apps.archived(); apps.restore("shop")
"""

import ast
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from qeip import schema
from qeip.config import read_json, write_json


# ============================================================
# Crawl config form (keys and defaults from crawler.py)
# ============================================================
# A default the crawler keeps in a table is not copied here: "crawler" names
# the table (crawler.py PAGE_LIMITS, ...) and the field's last key part is its
# entry; a json field gets the whole table. config_fields() reads them from
# the crawler's source. A help text's {NAME} is a crawler constant too.

def _f(key, label, type_, group, default=None, **extra):
    spec = {"key": key, "label": label, "type": type_, "group": group, "default": default}
    spec.update(extra)
    return spec


# What a page-type correction's two words are (page_types.correction_template): a page a journey's steps reach
# has an address pattern of its own, which no URL makes (NEW-232)
CORRECTION_WORDS_HELP = ("two page addresses (URLs or URL paths; a page a journey's steps reach: its address "
                         "pattern, reach:<name>) separated by a space")


CONFIG_FIELDS = [
    _f("app", "Application name", "str", "Site", readonly=True),
    _f("title", "Display name", "str", "Site",
       help="The name the portal shows (e.g. Shop - Retail); empty: the application name. The application name "
            "stays the id of its crawls, pages and builds"),
    _f("start_url", "Start URL", "str", "Site", required=True, pattern=r"https?://\S+",
       pattern_help="an http(s) URL"),
    _f("allowed_domains", "Allowed domains", "list", "Site",
       help="Links outside these are not followed; empty: the start URL's host"),
    _f("viewport.width", "Viewport width", "int", "Site", 1440, min=320, max=3840),
    _f("viewport.height", "Viewport height", "int", "Site", 900, min=320, max=2160),
    _f("workers", "Workers", "str", "Site", "1", pattern=r"auto|[1-9]\d?",
       pattern_help="auto or 1-99"),
    _f("auto_workers", "Auto-scaled workers", "bool", "Site", False,
       help="Workers added and removed with the site's speed (the same as workers \"auto\")"),
    _f("max_hours", "Max hours", "float", "Site", min=0.05, max=72),
    _f("use_defaults", "Use shared defaults (defaults.json)", "bool", "Site", True),

    _f("limits.max_states_per_page", "States per page", "int", "Limits", crawler="PAGE_LIMITS", min=1, max=1000),
    _f("limits.max_actions_per_state", "Actions per state", "int", "Limits", crawler="PAGE_LIMITS", min=1, max=1000),
    _f("limits.max_depth", "Depth", "int", "Limits", crawler="PAGE_LIMITS", min=0, max=20),
    _f("limits.max_minutes_per_page", "Minutes per page", "float", "Limits", crawler="PAGE_LIMITS",
       min=0.5, max=1440),
    _f("limits.sample_repeated", "Alike controls sampled", "int", "Limits", crawler="PAGE_LIMITS",
       min=0, max=100, help="0 = act on all alike controls"),
    _f("limits.max_show_more", "\"Load more\" clicks in a row", "int", "Limits", crawler="PAGE_LIMITS",
       min=0, max=100, help="How many times a \"Load more\" / \"Show more\" control is clicked in a row "
                            "to reveal more items of the same list (0: never)"),
    _f("value_variants_share", "Share of the states for typed values", "float", "Limits", min=0, max=1,
       help="Of the states per page, the share that states differing from another only in the values typed into "
            "the same form, and states at the depth limit, may use (0.25 of 12: 3). Beyond it they are recorded but "
            "not counted or explored, so the page's other actions are tried first; a form's next step counts as "
            "any state. Empty: the shared defaults' (defaults.json)"),
    _f("limits.finish_step_seconds", "Seconds to write each part of a page's results", "int", "Limits",
       crawler="PAGE_LIMITS", min=1, max=3600,
       help="Writing a page's results (its states, its report) goes part by part; a part that takes longer is "
            "named in the log and the page still finishes, marked unfinished when its states or report were not "
            "written in time"),
    _f("limits.action_timeout_ms", "Action timeout (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=100, max=600000),
    _f("limits.quiet_ms", "Quiet period (ms)", "int", "Settle timings", crawler="SETTLE_DEFAULTS",
       min=0, max=60000),
    _f("limits.network_wait_ms", "Network wait (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=600000),
    _f("limits.pre_action_wait_ms", "Pre-action wait (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=600000),
    _f("limits.popup_wait_ms", "Popup wait (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=600000),
    _f("limits.element_wait_ms", "Element wait (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=600000),
    _f("limits.precheck_ms", "Pre-check (ms)", "int", "Settle timings", crawler="SETTLE_DEFAULTS",
       min=0, max=600000),
    _f("limits.stable_wait_ms", "Stable wait (ms)", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=600000,
       help="After a page opens: scroll once, then wait until it stops changing (0: no wait). "
            "Pages that keep their popups wait {STABLE_WAIT_KEPT_POPUPS_MS} ms unless this is set"),
    _f("limits.offline_wait_minutes", "Offline wait (min)", "float", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=1440),
    _f("limits.frozen_ms", "Frozen page (ms)", "int", "Settle timings", crawler="SETTLE_DEFAULTS",
       min=0, max=600000),
    _f("limits.scroll_rounds", "Scroll rounds to load more", "int", "Settle timings",
       crawler="SETTLE_DEFAULTS", min=0, max=100,
       help="After a page opens: scroll to its end while it grows (more rows load), at most this many "
            "times (0: never)"),
    _f("limits.scroll_wait_ms", "Scroll wait (ms)", "int", "Settle timings", crawler="SETTLE_DEFAULTS",
       min=0, max=600000, help="How long one scroll to the end waits for the page to grow"),

    _f("site.max_pages", "Max pages", "int", "Site mode", 20, min=1, max=1000000),
    _f("site.max_pages_per_template", "Pages per URL template", "int", "Site mode", 2, min=1,
       max=10000),
    _f("site.max_rounds", "Rounds", "int", "Site mode", crawler="DEFAULT_MAX_ROUNDS", min=1, max=50),
    _f("site.fill_workers", "Free workers take the next page", "bool", "Site mode", False,
       help="A worker takes the next page as soon as it is free; sitemap URLs fill the queue when it runs empty"),
    _f("site.exclude_url_patterns", "Excluded URL patterns (regex)", "list", "Site mode", regex=True),
    _f("site.keep_query_params", "Query params that matter", "list", "Site mode"),
    _f("site.similar_urls", "Treat similar URLs as one page", "bool", "Site mode", True),
    _f("site.hash_routes", "'#' links that show other content", "enum", "Site mode", "learn",
       choices=["learn", "pages", "states"],
       help="learn: the crawl opens a few of the first page's '#' links - one that shows other main content is a "
            "page of its own (an application that routes with '#'), one that only scrolls stays part of its page; "
            "pages: every '#/' link is a page; states: every '#' link is part of its page"),
    _f("site.hash_route_probes", "'#' links opened to learn", "int", "Site mode", 3, min=0, max=50),
    _f("site.hash_route_pages", "Pages whose '#' links are tried", "int", "Site mode", crawler="HASH_ROUTE_PAGES",
       min=0, max=100, help="While no '#' link has shown other content, learning goes on to the next pages with "
                            "'#' links, up to this many"),
    _f("site.keep_downloads", "Keep downloaded files", "bool", "Site mode", False,
       help="A link that gives a file is recorded as a download of its page (name, type, size); with this on, "
            "the file is also kept in the crawl output's downloads folder (left out of git)"),
    _f("site.max_kept_download_mb", "Largest file kept (MB)", "int", "Site mode", 100, min=1, max=10000,
       help="A downloaded file larger than this is recorded (name, type, size), not kept; a file whose size the "
            "answer does not give is never read into memory"),
    _f("site.use_sitemap", "Use the sitemap", "bool", "Site mode", True),
    _f("site.sitemaps", "Sitemap URLs", "list", "Site mode"),
    _f("site.max_sitemap_urls", "Sitemap URL cap", "int", "Site mode", 50000, min=0,
       max=10000000),
    _f("site.follow_flows", "Follow redirecting flows", "bool", "Site mode", True),
    _f("site.max_flow_steps", "Flow step cap", "int", "Site mode", 15, min=1, max=200),
    _f("site.compare_flows", "Compare flows", "bool", "Site mode", True),
    _f("site.flow_similarity", "Flow similarity", "float", "Site mode", 0.7, min=0, max=1),
    _f("site.max_flow_probes", "Flow probes", "int", "Site mode", 20, min=0, max=1000),
    _f("site.retry_failed", "Retry failed pages", "bool", "Site mode", True),
    _f("site.recheck", "Check known pages again", "bool", "Site mode", False,
       help="A page crawled before is opened and scanned again: unchanged, its results are kept; changed, it is "
            "crawled again and the earlier results go to its history"),
    _f("site.rounds_hold_growing", "Leave growing pages for the next run", "bool", "Site mode", True,
       help="A page that still uncovers more than it gets through is not continued in later rounds of this run; "
            "the next run continues it"),
    _f("site.fill_gaps", "Fill gaps", "bool", "Site mode", True),
    _f("site.scan_popups", "Scan popups", "bool", "Site mode", True,
       help="The start page is crawled once more keeping its popups (\"<page>-popups\", Popup page limits)"),
    _f("site.first_visit_page", "Crawl the first visit", "bool", "Site mode", True,
       help="With pre actions: the start page is crawled once more as a new visitor meets it (\"<page>-first-visit\": "
            "no saved session, no pre actions, popups kept), so a popup the pre actions' choice removes is crawled"),

    _f("site.page_types.enabled", "Pages grouped by type", "bool", "Page types", True,
       help="Pages that look alike are one page type: the first ones are crawled fully, the others only scanned"),
    _f("site.page_types.full_pages_per_type", "Full crawls per type", "int", "Page types", 2, min=1,
       max=10000, help="Pages of a type crawled fully (states and actions); later ones of that type are scanned only"),
    _f("site.page_types.similarity", "Similarity", "float", "Page types", 0.7, min=0, max=1,
       help="How alike two pages' structure must be to be one type"),
    _f("site.page_types.wait_s", "Wait for earlier pages (s)", "float", "Page types",
       crawler="PageTypeJob.WAIT_S", min=0, max=3600,
       help="How long a page waits for the earlier pages' types before it decides"),
    _f("site.page_types.light_screenshots", "Screenshots of scanned-only pages", "bool", "Page types",
       False),
    _f("site.page_types.forms_apart", "Pages with different forms are different types", "json", "Page types",
       {"fields_below": 0.25, "submits_below": 0.5},
       help="Two pages that both have a form are not one type on their likeness alone when their form fields are "
            "less alike than fields_below (0 none in common, 1 all) and the controls that send the forms are "
            "less alike than submits_below: each gets its own type and a full crawl. The values shown are the "
            "shared defaults'; false turns this off for the application"),
    # NEW-201: a person's checked corrections, what the grouping learns from (page_types.py)
    _f("site.page_types.not_one_type", "Pages that are not one type", "list", "Page types", words_per_line=2,
       words_help=CORRECTION_WORDS_HELP,
       help="Each line: two pages you checked that look alike but are different kinds of page, their addresses "
            "separated by a space (/a/b /c/d). The next crawl keeps them apart and learns from them how closely "
            "pages must match to be one type"),
    _f("site.page_types.one_type", "Pages that are one type", "list", "Page types", words_per_line=2,
       words_help=CORRECTION_WORDS_HELP,
       help="Each line: two pages you checked that are the same kind of page, their addresses separated by a "
            "space. The next crawl puts them in one type and learns from them too"),

    _f("pacing.enabled", "Adaptive pacing", "bool", "Pacing", True),
    _f("pacing.max_page_loads_per_minute", "Page loads per minute", "int", "Pacing", 30, min=1,
       max=1000, help="At most this many page loads a minute (all workers together); a site's robots.txt "
                      "Crawl-delay can make it slower"),
    _f("own_test_environment", "Our own test environment", "bool", "Pacing", False,
       help="On: this is the client's own test environment, so its robots.txt is not read. Off: pages its "
            "robots.txt forbids are not crawled and its Crawl-delay is kept"),
    _f("user_agent", "User agent", "str", "Pacing",
       help="Empty: the browser's own, ending with VALIQE-Crawler so the site's owner can tell the crawl apart"),
    _f("pacing.max_delay_s", "Max delay (s)", "float", "Pacing", 60, min=0, max=3600),
    _f("pacing.slow_load_s", "Slow load (s)", "float", "Pacing", 30, min=0, max=3600),

    _f("deny_actions", "Never click (phrases)", "list", "Deny & ignore",
       help="Controls whose text contains a phrase are never clicked"),
    _f("never_repeat_actions", "Never repeat (phrases)", "list", "Deny & ignore",
       help="Actions done at most once (money moved, an approval): a discovery round does not run a test again "
            "after one, and a recorded journey ends before one"),
    _f("ignore_query_params", "Ignored query params", "list", "Deny & ignore"),
    _f("ignore_selectors", "Ignored page parts (CSS)", "list", "Deny & ignore",
       help="Left out of state ids (a clock, a cart count)"),
    _f("block_request_patterns", "Blocked requests (regex)", "list", "Deny & ignore", regex=True),
    _f("block_resource_types", "Blocked resource types", "list", "Deny & ignore"),
    _f("frame_exclude_patterns", "Excluded frames (regex)", "list", "Deny & ignore", regex=True),
    _f("frame_max_depth", "Frames inside frames", "int", "Deny & ignore", 3, min=1, max=10,
       help="How many frames deep a page's iframes are read (an iframe in an iframe: 2); deeper ones are listed, not read"),
    _f("frame_allow_patterns", "Allowed frames of other sites (regex)", "list", "Deny & ignore", regex=True,
       help="Frames of another site that are scanned, by their address: a payment provider's card fields "
            "(^https://checkoutshopper-(test|live)\\.adyen\\.com/). Other sites' frames (ads, trackers) are left out"),
    _f("first_party_hosts", "First-party hosts (health checks)", "list", "Deny & ignore",
       help="The application's own CDN and API hosts outside the allowed domains (cdn.example.net, *.example-api.com): "
            "their errors are the application's, not a third party's (Crawl health findings)"),

    _f("inputs", "Inputs (field name → value)", "map", "Inputs",
       help="${name} in actions is replaced by these; use ${secret:...} for credentials"),
    _f("type_values", "Values by field kind", "map", "Inputs",
       help="Overrides generated values: email, tel, postcode, search, text, ..."),
    _f("fill_unknown_fields", "Fill fields no input names", "bool", "Inputs", True),
    _f("journey_values", "Journey values (typed value → value)", "map", "Inputs",
       help="A value a journey or a recording types is replaced by this one"),

    _f("allow_write_requests", "Allow write calls while exploring", "bool", "Changes made while exploring", False,
       help="No: the crawl only looks and any request that would create, change or delete data is stopped. "
            "Yes: those requests go through; switch it on only for an application made for testing"),
    _f("allow_dialog_confirm", "Click a dialog's confirming button while exploring", "bool",
       "Changes made while exploring", False,
       help="No: a dialog's confirming button (Delete, Yes, OK ...) is never clicked while exploring, whatever its "
            "words; its other buttons are. Yes: it is clicked too; switch it on only for an application made for "
            "testing"),
    _f("dismiss_popups", "Dismiss popups", "bool", "Behaviour", True),
    _f("capture_popups", "Save popups before closing them", "bool", "Behaviour", True,
       help="Each popup the crawl closes is first saved as the page shows it (a page \"popup-<label>\", once per "
            "popup); coverage.json lists any popup closed but never saved"),
    _f("scan_frames", "Scan frames", "bool", "Behaviour", True),
    _f("check_derived_selectors", "Check derived selectors", "bool", "Behaviour", True,
       help="Stable selectors derived for elements with only fragile ones are checked on the live page after each scan"),
    _f("text_pass", "Text pass", "bool", "Behaviour", True),
    _f("text_pass_max", "Text pass max items", "int", "Behaviour", 80, min=0, max=10000),
    _f("text_pass_max_length", "Text pass max length", "int", "Behaviour", 80, min=0, max=10000),
    _f("text_pass_described", "Text pass texts kept in all", "int", "Behaviour", min=0, max=100000,
       help="After the texts above, the other items of a repeated table or list are kept while the page has room, "
            "up to this many texts in all; empty: {TEXT_PASS_DESCRIBED} times the text pass max items"),
    _f("undo", "Undo actions", "bool", "Behaviour", True),
    _f("reuse_session", "Reuse session", "bool", "Behaviour", True),
    _f("fresh_session_when_blocked", "Fresh session when blocked", "bool", "Behaviour", True),
    _f("quick_state_check", "Quick state check", "bool", "Behaviour", True),
    _f("skip_unchanged_scan", "Skip unchanged scans", "bool", "Behaviour", True),
    _f("shared_controls_once", "Shared controls once", "bool", "Behaviour", True),
    _f("pre_actions_once", "Pre-actions once", "bool", "Behaviour", False,
       help="An open from the saved session runs no pre-actions: what they chose is in it"),
    _f("setup_session", "Open from the setup session", "bool", "Behaviour", True,
       help="A clean open and a page keeping its popups start from what the pre-actions set (no identity)"),
    _f("measure_visibility", "Measure what a person sees", "bool", "Behaviour", True,
       help="Each state's elements measured on the live page (scans/<n>.visibility.json)"),
    _f("skip_unseen", "Skip what a person cannot see", "bool", "Behaviour", True,
       help="Controls measured as not seen (screen-reader only, helpers) are not acted on"),
    _f("focus_dialogs", "Focus dialogs", "bool", "Behaviour", True,
       help="A dialog that opens is the state's focus: its controls are acted on first"),
    _f("near_state_match", "Near state match", "bool", "Behaviour", True,
       help="A state almost the same as a known one (a focus trap) is that state"),
    _f("repeat_idle_clicks", "Repeat clicks that changed nothing", "bool", "Behaviour", False,
       help="No: a click outside a form that left the page as it was (a theme switch, a refresh, a column sort) is "
            "not tried again in the page's other states. Yes: it is tried in every state"),

    _f("full_page_screenshots", "Full-page screenshots", "bool", "Screenshots", True,
       help="The whole page, scrolled parts too (false: the browser window)"),
    _f("screenshot_format", "Format", "enum", "Screenshots", "jpeg", choices=["jpeg", "png"]),
    _f("screenshot_quality", "JPEG quality", "int", "Screenshots", 70, min=1, max=100),

    _f("identity", "Default identity", "str", "Identities",
       help="Crawl every page signed in as this identity; empty: as a guest"),
    _f("credentials_file", "Credentials file", "str", "Identities",
       help="Git-ignored JSON, relative to the config folder; values are never shown here"),
    _f("sessions_dir", "Sessions folder", "str", "Identities",
       help="Default agent/output/sessions"),
    _f("sign_in_wait_minutes", "Minutes to sign in by hand", "float", "Identities", 5, min=0.5, max=120,
       help="How long a person has to sign in in the browser window (single sign-on, a code sent by phone); "
            "an identity may set its own"),

    _f("identities", "Identities", "json", "Advanced", json_type="object",
       help="{name: {login_url, login: [actions], signed_in, deny_actions, session_max_hours, "
            "max_sign_ins_per_run, sign_in_wait_minutes}}; credentials only as ${secret:...} references, an authenticator code as "
            "${totp:...} (the secret in the credentials file)"),
    _f("pages", "Pages", "json", "Advanced", json_type="list",
       help="[{name, url?, reach: [actions], limits?}]"),
    _f("journeys", "Journeys", "json", "Advanced", json_type="list",
       help="[{name, steps: [action | {expect} | {crawl}]}]"),
    _f("pre_actions", "Pre-actions", "json", "Advanced", json_type="list",
       help="Run once after opening (cookie or country popups)"),
    _f("journey_pre_actions", "Pre-actions before each journey", "json", "Advanced", json_type="list"),
    _f("recordings", "Recordings read as journeys", "json", "Advanced", True,
       help="true: the platform's recordings folder; false: none; or a folder (relative to the config)"),
    _f("recorded_journeys", "Recorded journeys a crawl includes", "json", "Advanced", None,
       help="The recordings a site or all-pages crawl crawls: a list of journey or recording file names; true: "
            "all; empty: none (a recording is still crawled when its journey is named: Crawl journey, Try)"),
    _f("site.page_limits", "Site-mode page limits", "json", "Advanced", json_type="object",
       help="Limits of every page found in site mode, over the Limits above"),
    _f("site.popup_page_limits", "Popup page limits", "json", "Advanced", json_type="object",
       crawler="POPUP_PAGE_LIMITS", help="The popups page's limits, over the others; a key set here replaces the crawler's"),
    _f("languages", "Languages", "list", "Advanced",
       help="The site's languages (de, fr-CA ...): the crawl adds each one's word lists, crawl_words.<language>.json "
            "beside the config or shipped with the crawler; English is always used"),
    _f("words", "Crawl word lists", "json", "Advanced", json_type="object",
       help="Words added after the crawler's own lists (popup words, count words, currency codes, field kinds, "
            "clash words, message words), in any language: {\"<list>\": [...]}"),
    _f("popup_words", "Popup words", "json", "Advanced", json_type="object",
       help="Words that find and close popups, by kind; a kind set here replaces the crawler's list "
            "(the crawler's own are in its word list file; the words above add to them instead)"),
    _f("page_names", "Page names", "json", "Advanced", json_type="object",
       help="{folders, names, type_names, single_pages} (page_names.py)"),
    _f("data_kinds", "Application data kinds", "json", "Advanced", json_type="object",
       help="Added to the test data rules for this application"),

    # NEW-75: the application's API (its test cases are listed with the others, filed under the application); the
    # API's address is set per environment (Environments below), a key or token in that environment's credentials
    _f("api.openapi", "API description file (OpenAPI)", "str", "API",
       help="The OpenAPI file (JSON or YAML) of this application's API; relative to the project's input folder. "
            "The AI reads only the operations it lists"),
    _f("api.requirements", "Requirement documents", "list", "API",
       help="Files or folders of documents (.md, .txt, .docx, .pdf), one per line; \"Generate API test cases\" offers "
            "them. The API's address is set per environment, below"),
    _f("api.read_only_requests", "Requests that change nothing", "list", "API",
       help="Requests that only look although they are not GET (a sign-in, a search by POST), one per line as "
            "\"POST /auth/login\"; API tests that use only these run where changes are not allowed. Whether API "
            "tests may change data is set per environment, below"),
    _f("api.requirements_model.context_sections", "Headings every AI call is given", "list", "API",
       help="Headings (or parts of them) of the requirement documents whose sections the AI gets with every part it "
            "reads, one per line: for example the business rules, the message list and the test data. Only this "
            "application is affected"),
]

MASKED_MAPS = ("inputs", "type_values", "journey_values")


def _crawler_files(src_dir):
    """crawler.py and the crawl_*.py parts it re-exports from (ARC-17), those that exist."""
    main = Path(src_dir) / "crawler.py"
    files = [main]
    try:
        tree = ast.parse(main.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return files
    for node in tree.body:
        if (isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("crawl_")
            and node.module not in ("crawl_store", "crawl_scans")):
            part = Path(src_dir) / (node.module + ".py")
            if part not in files and part.exists():
                files.append(part)
    return files


def crawler_constants(src_dir):
    """The crawler's default tables and constants (crawler.py and its parts, read as source: not imported), {} without it."""
    path = Path(src_dir) / "crawler.py"
    files = _crawler_files(src_dir)
    try:
        stamp = tuple(f.stat().st_mtime for f in files)
    except OSError:
        return {}
    cached = _CONSTANTS.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    out = {}
    for file in files:
        try:
            tree = ast.parse(file.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            tree = None
        for node in (tree.body if tree else []):
            bodies = ([("", node)] if isinstance(node, ast.Assign) else
                      [(node.name + ".", n) for n in node.body if isinstance(n, ast.Assign)] if isinstance(node, ast.ClassDef) else [])
            for prefix, assign in bodies:
                for target in assign.targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        try:
                            out[prefix + target.id] = ast.literal_eval(assign.value)
                        except ValueError:      # not a literal (computed)
                            pass
    _CONSTANTS[str(path)] = (stamp, out)
    return out


_CONSTANTS = {}


def config_fields(src_dir):
    """CONFIG_FIELDS with the crawler's own defaults filled in (see "crawler")."""
    consts = crawler_constants(src_dir)
    out = []
    for f in CONFIG_FIELDS:
        f = dict(f)
        table = consts.get(f.get("crawler") or "")
        if f.get("crawler"):
            f["default"] = table if not isinstance(table, dict) or f["type"] == "json" \
                else table.get(f["key"].split(".")[-1])
        if f.get("help") and "{" in f["help"]:
            f["help"] = re.sub(r"\{([A-Za-z_.]+)\}", lambda m: str(consts.get(m.group(1), "?")), f["help"])
        out.append(f)
    return out
SECRET_REF = re.compile(r"\$\{secret:([^}]+)\}")
ENV_REF = re.compile(r"\$\{env:([^}]+)\}")
APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}")

ENV_FIELDS = [
    {"key": "name", "label": "Name", "type": "str", "required": True,
     "pattern": r"[a-z0-9][a-z0-9_\-]{0,31}", "pattern_help": "lower case, digits, - or _"},
    {"key": "start_url", "label": "Start URL", "type": "str",
     "pattern": r"(https?://\S+)?", "pattern_help": "an http(s) URL",
     "help": "Required, except for default: empty follows the crawl config"},
    {"key": "allowed_domains", "label": "Allowed domains", "type": "list"},
    {"key": "api_url", "label": "API address", "type": "str", "pattern": r"(https?://[^\s?#@]+)?",
     "pattern_help": "an http(s) address without a query string or user:password", "help": "Where this environment's API is (API test cases); empty: none. "
                                               "A key or token for it goes in the environment's credentials"},
    # NEW-75 stage 2 (DEC-06): API tests may change data in this environment; off for a system that must not be
    # changed (its writing cases are generated skipped, with the reason). Stored only when given.
    {"key": "api_writes", "label": "API tests may change data", "type": "bool", "stored_when_given": True,
     "help": "On (default): API test cases that create, change or delete data run here. Off: they are generated "
             "skipped, with the reason"},
    {"key": "notes", "label": "Notes", "type": "str"},
    # GAP-22: a run on the environment waits for someone with "Approve runs" (exec.approve); the test data values
    # it gets instead of the test's own (environments.py run_variables)
    {"key": "approval", "label": "Runs need approval", "type": "bool",
     "help": "A run, suite run or build on this environment starts only once someone allowed to approve runs approves it"},
    {"key": "data", "label": "Test data overrides", "type": "map",
     "help": "name = value: a run on this environment gets each as QE_DATA_<NAME>, and an API build fills a "
             "test case's {{name}} with it (plain values only: secrets belong in the credentials)"},
]
ENV_DEFAULTS = {"str": "", "list": [], "bool": False, "map": {}}


# ============================================================
# Apps
# ============================================================

DEFAULT_ENV = "default"
TEMPLATE_FILE = Path("templates") / "new_application.json"
ARCHIVE_DIR = "Archieve"


class Apps:
    ENV_FILE = "environments.json"
    CARRIED_FILE = "environments.carried-over.json"

    def __init__(self, paths):
        self.paths = paths
        self.env_file = paths.config / self.ENV_FILE      # before NEW-78: every project's rows by application name; now the carry-over's source
        if not self.env_file.exists():
            write_json(self.env_file, {})
        self.projects = None        # platform.py: Projects, to tell which projects have an application (the carry-over, the request's project)
        self._carry_lock = threading.Lock()

    # ---------------- environment files, one per project (NEW-78) ----------------

    def env_file_for(self, app=None, project=None):
        """The environment settings file of a project (the request's project, else the one that owns the application,
        else Default; request_project): config/environments.<project>.json, {application: [environments]}. The one
        place every reader and writer of environment settings gets its file from."""
        from qeip.projects import request_project
        self._carry_over()
        return self.paths.config / f"environments.{project or request_project(self.projects, app)}.json"

    def _carry_over(self):
        """On the first start after the upgrade: each application's rows of the old shared file are COPIED to every
        project that has an application of that name (one with no project that has it: Default), so nothing changes
        for anyone; from then on each project's rows are its own. Done once (the marker file), never again."""
        marker = self.paths.config / self.CARRIED_FILE
        if marker.exists() or self.projects is None:       # not before the projects are known: the copy needs them
            return
        with self._carry_lock:
            if not marker.exists():
                self._spread_shared_file(replace=False)

    def carry_over_restored(self):
        """A restore of a backup from before the per-project files (it holds the one shared file and no project's own
        file, NEW-203): the restored shared file's rows are copied the same way, each replacing the file of a project
        that has the application (the backup's word on it); every other project's file stays as it is. [project id]
        whose file was written."""
        with self._carry_lock:
            return self._spread_shared_file(replace=True)

    def _spread_shared_file(self, replace):
        """The one copy of the shared file's rows into the per-project files (_carry_over, carry_over_restored):
        replace: a project's existing file is written over (else kept); the marker is written. [project id] written."""
        from qeip.projects import DEFAULT
        old = read_json(self.env_file, {}) or {}
        if not isinstance(old, dict):           # a hand-made shared file: nothing to copy
            old = {}
        projects = [p["id"] for p in self.projects.list(archived=True)] if self.projects is not None else [DEFAULT]
        owners = {pid: self.projects.apps_of(pid) if self.projects is not None else set(old) for pid in projects}
        per = {}
        for app, rows in old.items():
            for pid in [p for p in projects if app in owners[p]] or [DEFAULT]:
                per.setdefault(pid, {})[app] = rows
        written = []
        for pid, data in per.items():
            file = self.paths.config / f"environments.{pid}.json"
            if replace or not file.exists():
                write_json(file, data)
                written.append(pid)
        write_json(self.paths.config / self.CARRIED_FILE, {"carried": sorted(per), "from": self.ENV_FILE})
        return sorted(written)

    # ---------------- applications ----------------

    def config_path(self, app):
        if not APP_NAME.fullmatch(app or ""):
            raise ValueError({"app": "invalid application name"})
        return self.paths.crawl_configs / f"{app}.json"

    allowed_hook = None       # api.py: the request's project's applications (projects.allowed_apps), None: all

    def names(self, everything=False):
        """The applications of the request's project (everything: of the platform)."""
        if not self.paths.crawl_configs.is_dir():
            return []
        # defaults.json is the shared base; <name>.<kind>.json files (credentials,
        # derived copies) are not applications
        names = sorted(p.stem for p in self.paths.crawl_configs.glob("*.json")
                       if p.stem != "defaults" and "." not in p.stem)
        allowed = None if everything or not self.allowed_hook else self.allowed_hook()
        return names if allowed is None else [n for n in names if n in allowed]

    def raw_config(self, app):
        path = self.config_path(app)
        if not path.exists():
            raise KeyError(app)
        return read_json(path, {}) or {}

    def list(self, everything=False):
        out = []
        for app in self.names(everything):
            try:
                cfg = self.raw_config(app)
                error = None
            except ValueError as exc:
                cfg, error = {}, str(exc)
            # "title": the name shown (crawl config "title"); "app" stays the id everything is filed under.
            out.append({"app": app, "name": cfg.get("app", app),
                        "title": str(cfg.get("title") or "").strip() or cfg.get("app", app),
                        "start_url": cfg.get("start_url"),
                        "environments": [e["name"] for e in self.environments(app)],
                        "identities": sorted((cfg.get("identities") or {}).keys()),
                        "pages": len(cfg.get("pages") or []),
                        "journeys": len(cfg.get("journeys") or []),
                        "site_mode": "site" in cfg, "error": error,
                        "last_crawl": self.last_crawl(app)})
        return out

    def last_crawl(self, app):
        best = None
        for folder in self.crawl_folders(app):
            summary = folder / "run_summary.json"
            if summary.exists():
                stamp = summary.stat().st_mtime
                if best is None or stamp > best["at"]:
                    best = {"at": stamp, "folder": self.paths.rel(folder)}
        return best

    def crawl_folders(self, app):
        root = self.paths.crawl_out
        if not root.is_dir():
            return []
        return [p for p in root.iterdir() if p.is_dir() and (p.name == app or
                p.name.startswith(app + "_"))]

    def config_form(self, app):
        raw = self.raw_config(app)
        values = {}
        fields = config_fields(self.paths.src)
        for f in fields:
            v = schema.get_path(raw, f["key"])
            if f["key"] in MASKED_MAPS:
                v = schema.mask_map(v)
            elif f["type"] == "json":
                v = schema.mask_deep(v)        # a password a pre-action types: never sent to the browser
            if f["key"] == "workers" and isinstance(v, int):
                v = str(v)
            values[f["key"]] = v
        known = {f["key"].split(".")[0] for f in CONFIG_FIELDS}
        other = sorted(k for k in raw if k not in known and not k.startswith("//"))
        return {"app": app, "fields": fields, "values": values,
                "other_keys": other, "path": self.paths.rel(self.config_path(app))}

    def save_config(self, app, changes):
        """Validated partial update of a crawl config; None removes a key (crawler default)."""
        raw = self.raw_config(app)
        clean, errors = schema.validate_changes(CONFIG_FIELDS, changes)
        json_keys = {f["key"] for f in CONFIG_FIELDS if f["type"] == "json"}
        for key, value in clean.items():
            if key in json_keys and value is not None:
                try:
                    clean[key] = schema.unmask_deep(value, schema.get_path(raw, key))
                except ValueError as exc:
                    errors[key] = str(exc)
        errors.update(self._api_errors(clean))
        if errors:
            raise ValueError(errors)
        before, after = {}, {}
        for key, value in clean.items():
            before[key] = schema.get_path(raw, key)
            if key in MASKED_MAPS and value is not None:
                value = schema.unmask_map(value, before[key])
            if key == "workers" and isinstance(value, str) and value.isdigit():
                value = int(value)
            if value is None:
                schema.del_path(raw, key)
            else:
                schema.set_path(raw, key, value)
            after[key] = value
        write_json(self.config_path(app), raw, backup_dir=self.paths.backups)
        mask = lambda d: {k: (schema.mask_map(v) if k in MASKED_MAPS else schema.mask_deep(v) if k in json_keys else v)
                          for k, v in d.items()}
        return mask(before), mask(after)

    def api_roots(self):
        """The folders an API description or requirement document may be in (api_app_settings.roots): the request's
        project's own input folder and its framework folder when that is outside the platform's own tree. The one
        definition: used at save, in the lists and at the start of a generation."""
        framework = Path(self.paths.framework).resolve()
        outside = framework != self.paths.repo.resolve() and self.paths.repo.resolve() not in framework.parents
        from qeip.commands import load_pipeline_module
        return load_pipeline_module(self.paths.src / "api_app_settings.py").roots(
            self.paths.workspace, framework if outside else None)

    def _api_errors(self, clean):
        """{key: message} for an API description or requirement document that is not there or that
        api_app_settings.refusal does not allow (outside the roots after resolving, hidden, secrets, wrong type)."""
        if not any(clean.get(k) for k in ("api.openapi", "api.requirements")):
            return {}
        from qeip.commands import load_pipeline_module
        module = load_pipeline_module(self.paths.src / "api_app_settings.py")
        allowed = self.api_roots()
        errors = {}
        for key, suffixes in (("api.openapi", module.OPENAPI_SUFFIXES), ("api.requirements", module.DOC_SUFFIXES)):
            value = clean.get(key)
            for item in ([value] if isinstance(value, str) else value or []):
                if not str(item).strip():
                    continue
                path = module.resolve(item, self.paths.workspace)
                why = module.refusal(path, allowed, None if path.is_dir() and key != "api.openapi" else suffixes)
                if why:
                    errors[key] = f"{item}: {why}"
                elif key == "api.openapi" and not path.is_file():
                    errors[key] = f"{item}: there is no such file"
                elif not path.exists():
                    errors[key] = f"{item}: there is no such file or folder"
        return errors

    def create(self, app, start_url, site_mode=True):
        errors = {}
        if not APP_NAME.fullmatch(app or ""):
            errors["app"] = "letters, digits, - or _ (up to 64)"
        if not re.fullmatch(r"https?://\S+", start_url or ""):
            errors["start_url"] = "an http(s) URL"
        if not errors and self.config_path(app).exists():
            errors["app"] = "an application with this name exists"
        if not errors and (self.paths.crawl_configs / ARCHIVE_DIR / f"{app}.json").exists():
            errors["app"] = "an archived application has this name: restore it, or choose another name"
        if errors:
            raise ValueError(errors)
        cfg = {"app": app, "start_url": start_url}
        cfg.update({k: v for k, v in self.template().items() if not k.startswith("//")})
        if not site_mode:
            cfg.pop("site", None)
        write_json(self.config_path(app), cfg)
        return cfg

    def template(self):
        """The new-application template (agent/crawl_configs/templates/new_application.json, shared by every
        workspace); {} without one."""
        data = read_json(self.paths.shared_configs / TEMPLATE_FILE, {}) or {}
        return {k: v for k, v in data.items() if k not in ("app", "start_url")} if isinstance(data, dict) else {}

    # ---------------- archive ----------------

    def _own_files(self, folder, app):
        """<app>.json and <app>.<kind>.json (credentials, ...) in a folder."""
        return sorted(p for p in folder.glob(f"{app}.*.json") if p.is_file()) + \
            ([folder / f"{app}.json"] if (folder / f"{app}.json").is_file() else [])

    def _move(self, app, source, target):
        files = self._own_files(source, app)
        clash = [f.name for f in files if (target / f.name).exists()]
        if clash:
            raise ValueError({"app": f"{self.paths.rel(target)} already holds {', '.join(clash)}"})
        target.mkdir(parents=True, exist_ok=True)
        moved = []
        for f in files:
            shutil.move(str(f), str(target / f.name))
            moved.append(f.name)
        return moved

    def archive(self, app):
        """Move the app's crawl config files into Archieve/. Returns the file names moved."""
        self.raw_config(app)                         # must exist (KeyError)
        return self._move(app, self.paths.crawl_configs, self.paths.crawl_configs / ARCHIVE_DIR)

    def archived(self):
        folder = self.paths.crawl_configs / ARCHIVE_DIR
        if not folder.is_dir():
            return []
        return [{"app": p.stem, "at": p.stat().st_mtime, "path": self.paths.rel(p)}
                for p in sorted(folder.glob("*.json")) if "." not in p.stem]

    def restore(self, app):
        if not APP_NAME.fullmatch(app or "") or not (self.paths.crawl_configs / ARCHIVE_DIR / f"{app}.json").exists():
            raise KeyError(app)
        return self._move(app, self.paths.crawl_configs / ARCHIVE_DIR, self.paths.crawl_configs)

    # ---------------- environments ----------------

    def environments(self, app):
        """The app's environments. default takes what it does not store from the crawl config
        (follows_config); a stored default URL other than the config's names it (config_start_url)."""
        try:
            cfg = self.raw_config(app)
        except (KeyError, ValueError):
            return []
        stored = [dict(e) for e in (read_json(self.env_file_for(app), {}) or {}).get(app) or []]
        if not any(e.get("name") == DEFAULT_ENV for e in stored):
            stored.insert(0, {"name": DEFAULT_ENV, "notes": "from the crawl config"})
        for e in stored:
            if e.get("name") != DEFAULT_ENV:
                continue
            if not e.get("start_url"):
                e["start_url"] = cfg.get("start_url")
                e["follows_config"] = True
            elif e["start_url"] != cfg.get("start_url"):
                e["config_start_url"] = cfg.get("start_url")
            if not e.get("allowed_domains"):
                e["allowed_domains"] = cfg.get("allowed_domains") or []
                e["domains_follow_config"] = True
        return stored

    def save_environments(self, app, items):
        self.raw_config(app)                         # must exist
        if not isinstance(items, list) or not items:
            raise ValueError({"environments": "at least one environment"})
        errors, clean, names = {}, [], set()
        for i, item in enumerate(items):
            row = {}
            for spec in ENV_FIELDS:
                if spec.get("stored_when_given") and (item or {}).get(spec["key"]) is None:
                    continue
                value = (item or {}).get(spec["key"], ENV_DEFAULTS.get(spec["type"], ""))
                v, err = schema.validate(spec, value)
                if err:
                    errors[f"{i}.{spec['key']}"] = err
                else:
                    row[spec["key"]] = v
            if row.get("name") in names:
                errors[f"{i}.name"] = "names must be unique"
            names.add(row.get("name"))
            if row.get("approval") is False:
                row.pop("approval")                  # as before GAP-22: nothing stored for "no"
            if row.get("data") == {}:
                row.pop("data")
            if not row.get("api_url"):
                row.pop("api_url", None)             # nothing stored for "no API here"
            if not row.get("start_url") and row.get("name") != DEFAULT_ENV:
                errors[f"{i}.start_url"] = "required (only default may follow the crawl config)"
            clean.append(row)
        if errors:
            raise ValueError(errors)
        clean = [self._override_only(app, row) for row in clean]
        file = self.env_file_for(app)
        data = read_json(file, {}) or {}
        before = data.get(app)
        if clean == [{"name": DEFAULT_ENV}]:
            data.pop(app, None)                      # nothing but the crawl config's
        else:
            data[app] = clean
        write_json(file, data)
        return before, clean

    def _override_only(self, app, row):
        """default without what equals the crawl config, so it follows later config changes."""
        if row.get("name") != DEFAULT_ENV:
            return row
        cfg = self.raw_config(app)
        row = dict(row)
        if row.get("start_url") in ("", cfg.get("start_url")):
            row.pop("start_url", None)
        if row.get("allowed_domains") in ([], cfg.get("allowed_domains") or []):
            row.pop("allowed_domains", None)
        if row.get("notes") in ("", "from the crawl config"):
            row.pop("notes", None)
        return row

    def environment(self, app, env):
        for e in self.environments(app):
            if e["name"] == env:
                return e
        raise ValueError({"env": f"{app} has no environment {env!r}"})

    # ---------------- "Runs need approval" carried by files (NEW-181) ----------------

    def _env_files(self, carry=True):
        """{project: its environment settings file} of every project that has one (carry: after the upgrade's copy)."""
        if carry:
            self._carry_over()
        return {f.name[len("environments."):-len(".json")]: f for f in sorted(self.paths.config.glob("environments.*.json"))
                if f.name != self.CARRIED_FILE}

    def project_environments(self, pid):
        """A project's environment settings to carry in its export (NEW-193): {application: [environments]}, a
        secret only as its reference (${secret:...}): a value under a secret-looking name is masked (schema.mask_deep)."""
        file = self.env_file_for(project=pid)
        data = read_json(file, {}) if file.is_file() else {}
        return schema.mask_deep(data) if isinstance(data, dict) else {}

    def put_project_environments(self, pid, data, aside=None):
        """An imported project's environment settings (project_environments of its export) become its own file,
        replacing what it had (copied into aside first, when given); a value under a secret-looking name never comes
        in (masked). Only this project's file is written. ValueError: not {application: [environments]}."""
        if not isinstance(data, dict) or any(not isinstance(k, str) or not isinstance(v, list) for k, v in data.items()):
            raise ValueError({"file": "the project's environment settings are not {application: [environments]}"})
        write_json(self.env_file_for(project=pid), schema.mask_deep(data), backup_dir=aside)

    def set_aside_env_files(self, keep, folder):
        """After a restore: the environment settings files of projects the restored platform does not have (made after
        the backup) are moved into folder, so a project made later never takes them over. keep: the project ids the
        platform has. [project id] moved."""
        moved = []
        for project, file in self._env_files(carry=False).items():   # as they are: a restored copy runs when read
            if project in keep:
                continue
            Path(folder).mkdir(parents=True, exist_ok=True)
            shutil.move(str(file), str(Path(folder) / file.name))
            moved.append(project)
        return moved

    def approval_marks(self):
        """{(project, application, environment)} of every environment that asks for approval, in every project."""
        marks = set()
        for project, file in self._env_files().items():
            for app, rows in (read_json(file, {}) or {}).items():
                marks.update((project, app, r.get("name")) for r in rows or [] if isinstance(r, dict) and r.get("approval"))
        return marks

    def hold_approval_marks(self, before, projects=None):
        """Files put in place by someone who may not decide approvals (an import, a restore: permissions.
        may_decide_approvals): each environment's "Runs need approval" goes back to what it was before (before: the
        approval_marks() of then), as the environment form keeps it for them - the files neither set nor clear it.
        projects: only these projects' files (None: every project). [{project, app, env, mark: dropped|kept}]."""
        changes = []
        for project, file in self._env_files().items():
            if projects is not None and project not in projects:
                continue
            data, changed = read_json(file, {}) or {}, False
            for app, rows in data.items():
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    was = (project, app, row.get("name")) in before
                    if bool(row.get("approval")) == was:
                        continue
                    if was:
                        row["approval"] = True
                    else:
                        row.pop("approval", None)
                    changed = True
                    changes.append({"project": project, "app": app, "env": row.get("name"),
                                    "mark": "kept" if was else "dropped"})
            if changed:
                write_json(file, data)
        return changes

    def environment_config(self, app, env):
        """Path of the crawl config for app+env (the app's own file for an unchanged env)."""
        path = self.config_path(app)
        raw = self.raw_config(app)
        e = self.environment(app, env)
        same_url = e.get("start_url") == raw.get("start_url")
        same_domains = (e.get("allowed_domains") or []) == (raw.get("allowed_domains") or []) \
            or not e.get("allowed_domains")
        own_credentials = self.env_credentials_file(app, env)
        if not own_credentials.is_file():
            own_credentials = None
        if same_url and same_domains and not own_credentials:
            return path
        derived = dict(raw)
        old, new = urlparse(raw.get("start_url") or ""), urlparse(e["start_url"])
        if old.netloc and new.netloc and (old.scheme, old.netloc.lower()) != (new.scheme, new.netloc.lower()):
            # Every address on the first environment's site moves to this one's (SEC-86): an identity's
            # login_url, a page's url, a journey's goto step. Another site's addresses stay (refused by the
            # crawler unless allowed_domains lists them).
            derived = _moved_urls(derived, old.netloc, f"{new.scheme}://{new.netloc}")
        if env != DEFAULT_ENV:
            derived["_environment"] = env            # its own session files (crawler.session_file); internal
        derived["start_url"] = e["start_url"]
        derived["allowed_domains"] = e.get("allowed_domains") or [urlparse(e["start_url"]).hostname]
        if own_credentials:                          # the environment's own (GAP-22): the path only, never a value
            derived["credentials_file"] = str(own_credentials.resolve())
        elif raw.get("credentials_file"):
            cred = Path(raw["credentials_file"])
            if not cred.is_absolute():
                cred = (path.parent / cred).resolve()
            derived["credentials_file"] = str(cred)
        derived["//derived"] = (f"Written by the QE platform for environment {env}; "
                                f"edit {self.paths.rel(path)} instead.")
        out = self.paths.envs / f"{app}.{env}.json"
        write_json(out, derived)
        return out

    # ---------------- an environment's own credentials (GAP-22) ----------------

    def env_credentials_file(self, app, env):
        """data/envs/<app>.<env>.secrets.json: the environment's credentials (out of git, never shown)."""
        if not APP_NAME.fullmatch(app or "") or not re.fullmatch(r"[a-z0-9][a-z0-9_\-]{0,31}", env or ""):
            raise ValueError({"env": "invalid environment name"})
        return self.paths.envs / f"{app}.{env}.secrets.json"

    def env_credentials(self, app, env):
        """The names the environment's credentials hold (dotted for nested ones), never their values."""
        self.environment(app, env)                   # must exist
        path = self.env_credentials_file(app, env)
        data = read_json(path, {}) if path.is_file() else {}
        return {"app": app, "env": env, "keys": sorted(_flatten(data or {})), "own": path.is_file(),
                "path": self.paths.rel(path)}

    def save_env_credentials(self, app, env, values):
        """values {name: text, or None to remove}; a name with dots is nested (admin.password). Returns the names
        changed (no values)."""
        self.environment(app, env)
        if not isinstance(values, dict):
            raise ValueError({"values": "expected {name: value}"})
        path = self.env_credentials_file(app, env)
        data = (read_json(path, {}) if path.is_file() else {}) or {}
        changed = []
        for name, value in values.items():
            parts = [x for x in str(name).strip().split(".") if x]
            if not parts or not all(re.fullmatch(r"[\w\-]{1,64}", x) for x in parts):
                raise ValueError({"values": f"{str(name)[:64]!r}: letters, digits, - or _, dots between parts"})
            if value is not None and (not isinstance(value, str) or isinstance(value, bool)):
                raise ValueError({"values": f"{name}: the value is text"})
            node = data
            for part in parts[:-1]:
                node = node.setdefault(part, {}) if isinstance(node.get(part, {}), dict) else None
                if node is None:
                    raise ValueError({"values": f"{name}: {part} holds a value, not names"})
            if value is None:
                node.pop(parts[-1], None)
            else:
                node[parts[-1]] = value
            changed.append(".".join(parts))

        def prune(node):                             # a group whose last name went goes too
            for k in [k for k, v in node.items() if isinstance(v, dict)]:
                prune(node[k])
                if not node[k]:
                    node.pop(k)
        prune(data)
        if data:
            write_json(path, data)
        elif path.is_file():
            path.unlink()
        return sorted(changed)

    def env_secret_values(self, app, env):
        """{dotted name: value} of the environment's credentials, for the run process only (environments.py)."""
        path = self.env_credentials_file(app, env)
        data = (read_json(path, {}) if path.is_file() else {}) or {}
        out = {}

        def walk(node, prefix):
            for k, v in node.items():
                name = f"{prefix}.{k}" if prefix else str(k)
                if isinstance(v, dict):
                    walk(v, name)
                elif v is not None:
                    out[name] = str(v)
        walk(data, "")
        return out

    # ---------------- identities ----------------

    def credentials_file(self, app):
        raw = self.raw_config(app)
        if not raw.get("credentials_file"):
            return None
        cred = Path(raw["credentials_file"])
        return cred if cred.is_absolute() else (self.config_path(app).parent / cred).resolve()

    def _git_ignored(self, path):
        try:
            res = subprocess.run(["git", "check-ignore", "-q", str(path)], cwd=self.paths.repo,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return None

    def identities(self, app):
        raw = self.raw_config(app)
        cred_path = self.credentials_file(app)
        cred_keys = set()
        cred_info = None
        if cred_path:
            exists = cred_path.exists()
            if exists:
                try:
                    cred_keys = set(_flatten(read_json(cred_path, {}) or {}))
                except ValueError:
                    exists = "invalid JSON"
            cred_info = {"path": self.paths.rel(cred_path), "exists": exists,
                         "git_ignored": self._git_ignored(cred_path) if exists is True else None}
        sessions_dir = Path(raw["sessions_dir"]) if raw.get("sessions_dir") else self.paths.sessions
        if not sessions_dir.is_absolute():
            sessions_dir = self.paths.repo / sessions_dir
        out = []
        for name, ident in sorted((raw.get("identities") or {}).items()):
            text = json.dumps(ident)
            secrets = sorted(set(SECRET_REF.findall(text)))
            envs = sorted(set(ENV_REF.findall(text)))
            session = sessions_dir / f"{raw.get('app', app)}_{name}.json"
            out.append({
                "name": name,
                "login_url": (ident or {}).get("login_url"),
                "manual_sign_in": not (ident or {}).get("login"),
                "signed_in_check": (ident or {}).get("signed_in"),
                "secrets": [{"key": k, "present": k in cred_keys} for k in secrets],
                "env_vars": [{"name": k, "present": k in os.environ} for k in envs],
                "session": {"path": self.paths.rel(session), "exists": session.exists(),
                            "age_hours": round((time.time() - session.stat().st_mtime) / 3600, 1)
                            if session.exists() else None}})
        return {"app": app, "credentials_file": cred_info, "identities": out}


def _moved_urls(value, old_host, new_origin):
    """value (a config, a list, text) with each absolute URL on host old_host (any scheme, its port) starting at
    new_origin instead; "//" notes are kept as written."""
    if isinstance(value, dict):
        return {k: v if str(k).startswith("//") else _moved_urls(v, old_host, new_origin) for k, v in value.items()}
    if isinstance(value, list):
        return [_moved_urls(v, old_host, new_origin) for v in value]
    if isinstance(value, str):
        return re.sub(r"^https?://" + re.escape(old_host) + r"(?=[/?#]|$)", new_origin, value, flags=re.I)
    return value


def _flatten(data, prefix=""):
    """Nested credentials -> dotted names (registered.email), like the crawler."""
    out = {}
    if isinstance(data, dict):
        for k, v in data.items():
            name = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                out.update(_flatten(v, name))
            else:
                out[name] = True
    return out
