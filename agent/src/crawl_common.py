"""Shared by every crawler part: the run context (RUN), the log, the page limits, element and URL helpers, report views."""

import functools
import json
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
import secret_values
from page_identity import STATE_TRACKING, canonical_path, hash_route


# ============================================================
# Configuration helpers
# ============================================================

# Query parameters that never describe state and must be ignored when
# building the URL part of a state id. Always-on tracking params come
# from the spec; config may add more via ignore_query_params.
TRACKING_PARAMS = set(STATE_TRACKING)    # the state identity's tracking parameters (page_identity.py)
UTM_RE = re.compile(r"^utm_")

# Exit codes: 0 every page crawled; EXIT_PAGES_FAILED the run finished but some
# pages failed (a 404, a redirect off the site: findings, listed in coverage.json);
# 1 nothing could be crawled, or the run itself stopped (a missing secret).
EXIT_PAGES_FAILED = 3


def run_exit_code(done, failed):
    """The exit code of a run: done / failed = how many pages were crawled / failed."""

    return 0 if not failed else (EXIT_PAGES_FAILED if done else 1)


# ============================================================
# Element helpers (operate on the recorder element shape directly)
# ============================================================

def _flatten(element):
    """
    The recorder nests the DOM element under an "element" key:
        {"key": ..., "element": {"role": ..., ...}}
    Merge it upward so callers read role/text/attributes/selectors/key
    from one flat dict. Plain dicts (already flat) pass through unchanged.
    """

    if isinstance(element, dict) and isinstance(element.get("element"), dict):
        return {**element, **element["element"]}

    return element or {}


def _visible(elem):
    """
    Reuse the pipeline's notion of visibility so state identity agrees
    with what dom_pruner keeps. dom_pruner is stdlib-only and generic.
    """

    try:
        from dom_pruner import is_visible
    except ImportError:  # pragma: no cover - agent/src not on sys.path
        return True

    return is_visible(elem)


# ------------------------------------------------------------
# Selectors usable for element matching
# ------------------------------------------------------------

# Locator kinds that are positional / fragile and must not be used to
# decide that two elements are "the same element".
UNUSABLE_SELECTOR_KINDS = {"css-path", "xpath", "anchored", "anchored-low"}


def _usable_selectors(elem):
    """
    Unique, non-positional selectors of an element, as a set of strings.
    A selector entry is usable when unique is True and its kind is not a
    positional kind (css-path / xpath / anchored*).
    """

    selectors = elem.get("selectors") or []

    if not isinstance(selectors, list):
        return set()

    return {
        selector.get("selector")
        for selector in selectors
        if isinstance(selector, dict)
        and selector.get("unique") is True
        and selector.get("kind") not in UNUSABLE_SELECTOR_KINDS
        and isinstance(selector.get("selector"), str)
        and selector.get("selector")
    }


def _role_name(elem):
    """The pass-1 identity key: (role, accessibleName)."""

    return (_flatten(elem).get("role"), _name(elem))


def _name(elem):
    """Accessible name, falling back to text."""

    flat = _flatten(elem)
    return flat.get("accessibleName") or flat.get("text") or ""


# ============================================================
# Number / price normalisation (for state identity)
# ============================================================

# Only numbers that are data, not names, are replaced:
#   prices       $19.99, ₹ 12,000.00, 19,99 €, 25 USD
#   counts       "Cart (3)", "3 items", "1,989 Items", "12 results"
# Other numbers ("Model 2 Lamp", "Size 7.5", "Form 360") are kept.
# The count words and currency codes are the call's words (crawl_words.call_words: crawl_words.json's with its
# config's own), passed to crawl_compare._normalize_numbers - never lists this process keeps (NEW-202).
_AMOUNT = r"\d[\d.,]*"
_CURRENCY = r"[$€£₹¥]"
_PARENTHESISED_COUNT_RE = re.compile(r"\(\s*\d[\d.,]*\s*\)")


def _number_patterns(words):
    """(price pattern, count pattern) of the word lists' currency codes and count words (made once per lists)."""

    return _patterns_of(tuple(str(c) for c in words["currency_codes"]), tuple(str(w) for w in words["count_words"]))


@functools.lru_cache(maxsize=32)
def _patterns_of(currency_codes, count_words):
    code = "(?:" + "|".join(re.escape(c) for c in currency_codes) + ")"
    price = re.compile(
        rf"{_CURRENCY}\s?{_AMOUNT}"
        rf"|{_AMOUNT}\s?{_CURRENCY}"
        rf"|\b{code}\s?{_AMOUNT}"
        rf"|{_AMOUNT}\s?{code}\b"
    )
    count = re.compile(rf"\b\d[\d.,]*(?=\s*(?:{'|'.join(count_words)})\b)",
                       flags=re.IGNORECASE)
    return price, count


class RunContext:
    """
    The settings of the crawl run in this process (ARC-61), one object instead of loose module names: the progress
    switch, the crawl log and the line prefix of a worker, and the pacer. No word lists: every helper takes its
    call's config's words (crawl_words.call_words, NEW-192 / NEW-202). log() and the page functions read it
    without a context being passed to each of them, so it is the one active run of the process: a worker process
    has its own, set when the worker starts (_worker_start), and the pool in the main process puts its pacer in
    for its run and puts the old one back.
    """

    def __init__(self):
        self.verbose = False
        self.prefix = ""        # "[page] " in a worker process (parallel pages)
        self.log_file = None    # crawl.log in the output folder (the CLI sets it; workers append too)
        self.pacer = None       # this process's Pacer (PagePool sets it; None: no pacing)


RUN = RunContext()


# ============================================================
# M3: the iterative page loop
# ============================================================

PAGE_LIMITS = {
    "max_states_per_page": 25,
    "max_actions_per_state": 30,
    "max_depth": 3,
    "max_minutes_per_page": 15,
    "sample_repeated": 3,      # of each group of alike controls, act on this many (0: all)
    "max_show_more": 2,        # "Load more" clicked at most this many times in a row (is_show_more; GAP-10)
    "finish_step_seconds": 300,  # each part of writing a page's results waits at most this long (limited_step)
}


VALUE_VARIANT, DEPTH_LIMIT = "value variant", "depth limit"    # state["budget"]["kind"] (NEW-93)


def beyond_variants_share(state):
    """
    Whether a page's state is a value-only variant (it differs from another state of the page only in the values
    typed into the same form) recorded beyond the config's value_variants_share (NEW-93: crawl_page._outside_budget
    marks it state["budget"]): not gone through, by the config's choice as a state at the depth limit is - no work a
    later pass or run continues. A state at the depth limit beyond the share stays a depth-limit state (a raised
    max_depth continues it).
    """

    budget = (state.get("budget") or {}) if isinstance(state, dict) else {}
    return budget.get("counted") is False and budget.get("kind") == VALUE_VARIANT


CLICK_ROLES = {
    "button", "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "checkbox", "radio",
    "switch", "treeitem", "combobox",
}
TEXT_ROLES = {"textbox", "searchbox"}
TEXT_INPUT_TYPES = {"", "text", "search", "email", "tel", "url", "number", "password"}


# Opening a page: attempts on network errors, and the wait before a retry
# (multiplied by the attempt number).
NAVIGATION_ATTEMPTS = 3
NAVIGATION_RETRY_WAIT_MS = 3000


class RestoreError(Exception):
    pass


# Progress lines while a page is crawled (the CLI turns them on, RUN.verbose; tests stay quiet).


_SWALLOWED = set()


def note_ignored(where, error):
    """One plain line in the crawl log for an error the crawl goes on past (the first of each kind per place),
    so "not signed in" or "finds nothing" can be told from a check that broke."""

    key = (where, type(error).__name__)
    if key not in _SWALLOWED:
        _SWALLOWED.add(key)
        log(f"ignored {type(error).__name__} while {where}: {str(error).splitlines()[0][:160] if str(error) else 'no detail'}")


def log(message):
    """A line on the console and, with a timestamp, in RUN.log_file."""

    message = secret_values.redact_text(str(message))
    line = RUN.prefix + message
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # A console / redirected output in a code page without the
        # character (an icon in a control's name): shown as "?".
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(line.encode(encoding, errors="replace").decode(encoding), flush=True)
    if RUN.log_file:
        try:
            with open(RUN.log_file, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {RUN.prefix}{message}\n")
        except OSError:
            pass


def _progress(message):
    if RUN.verbose:
        log(message)


SLOW_STEP_S = 10    # a part of writing a page's results that takes this long is named in the log


def limited_step(part, function, *args, limit_s, fallback=None, timing=None, **kwargs):
    """
    function(*args, **kwargs) given at most limit_s seconds (NEW-98): returns
    (its value, True), or (fallback, False) when it has not finished by then -
    a log line names the part and its seconds, and the caller goes on without
    it (the part runs on in the background and its late result is dropped).
    A part taking SLOW_STEP_S or more is named in the log too; its error is
    raised as without a limit. timing ({part: seconds}) adds this part's time.
    A part that never lets other Python code run (one regular expression on a
    huge text) cannot be cut short this way.
    """

    started, box = time.monotonic(), {}

    def run():
        try:
            box["value"] = function(*args, **kwargs)
        except BaseException as error:      # raised again in the caller's thread
            box["error"] = error

    worker = threading.Thread(target=run, name=f"page step: {part}", daemon=True)
    worker.start()
    worker.join(max(0.0, float(limit_s)))
    seconds = time.monotonic() - started
    if timing is not None:
        timing[part] = round(timing.get(part, 0.0) + seconds, 1)
    if worker.is_alive():
        log(f"  {part}: not finished after {seconds:.0f} s - the page goes on without it")
        return fallback, False
    if seconds >= SLOW_STEP_S:
        log(f"  {part}: {seconds:.1f} s (slow)")
    if "error" in box:
        raise box["error"]
    return box.get("value"), True


def _slug(text, fallback="page"):
    slug = re.sub(r"[^\w-]+", "-", str(text or "")).strip("-").lower()
    return slug[:60] or fallback


# ============================================================
# M5: site mode
# ============================================================

def page_template(url, routes=False):
    """
    The kind of page a URL is: its path with every segment holding a digit
    replaced by '*' (an id, a slug with a number, a page number), the
    extension kept; a folder's index.html is the folder.
    /catalogue/a-book_1000/index.html and /catalogue/other-book_7/ are one
    template: /catalogue/*/. routes (hash_routes): a '#/' route is part of
    it, made the same way ('#/orders/17' -> '#/orders/*').
    """

    def shape(path):
        parts = []
        for segment in path.split("/"):
            if re.search(r"\d", segment):
                extension = re.search(r"\.[A-Za-z]{2,5}$", segment)
                segment = "*" + (extension.group(0) if extension else "")
            parts.append(segment)
        return "/".join(parts)

    template = shape(_canonical_path(urlparse(url).path)) or "/"
    route = hash_route(url, routes) if routes else ""
    return f"{template}#{shape(route)}" if route else template


_canonical_path = canonical_path   # /shop/index.html and /shop/ are the same page (page_identity.py)


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# What write_coverage and popup_coverage read of each page's report, kept per report file with its file id, size
# and modification time: saving one page re-reads only the reports that changed, not every page's (ARC-19).
_REPORT_VIEWS = {}
_VIEW_FIELDS = ("page", "label", "finished", "error", "light", "passes", "limits_hit", "skipped", "coverage",
                "popups_closed", "popups_closed_on_actions", "popup")


def _file_stamp(path):
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size   # a file replaced (write_safely) is another file


def _report_view(path):
    """The fields of a crawl report the coverage reads ({} when there is none or it is cut off), parsed again
    only when the file changed."""

    stamp = _file_stamp(path)
    if stamp is None:
        return {}
    cached = _REPORT_VIEWS.get(str(path))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    report = _read_json(path, {})
    view = {key: report[key] for key in _VIEW_FIELDS if key in report} if isinstance(report, dict) else {}
    _REPORT_VIEWS[str(path)] = (stamp, view)
    return view


def _read_report(path):
    """A page's earlier crawl_report.json, or None when there is none or it is cut off (a crawl stopped while
    writing it, before writes were atomic): the page is crawled again (BUG-19)."""
    report = _read_json(path)
    return report if isinstance(report, dict) else None


def _site_entry(url, folder, report, known=None, via="crawl_url"):
    entry = dict(known or {})
    entry.update({"url": (known or {}).get("url") or url, "template": (known or {}).get("template") or page_template(url),
                  "name": report.get("page") or Path(folder).name, "folder": Path(folder).name,
                  "status": "crawled" if report.get("finished") else "failed", "reason": report.get("error"),
                  "states": report.get("states"), "transitions": report.get("transitions"),
                  "duration_s": report.get("duration_s"), "page_type": report.get("page_type"),
                  "light": report.get("light"), "updated_at": _now_iso(), "updated_by": via})
    if report.get("display_name"):
        entry["display_name"] = report["display_name"]
    return entry
