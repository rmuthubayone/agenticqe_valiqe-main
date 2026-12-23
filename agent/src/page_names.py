"""
Page names: a crawl's page folders named after what the page is (its
title), and its page types named by the local model, once the crawl is
done - so the application map, the scan library and the generated page
resources read "secure-checkout" / "Record Detail", not
"on_store_sites-site_en_us_checkout-begin" / "Blue Desk Lamp".

While crawling, a page's folder is named after its URL path: the title
is known only once the page is open, and pages run in parallel. After
the crawl (crawler.py calls name_crawl), by code:

    title      the first state's title without the part most of the
               application's titles share (" | Example": a site suffix or
               prefix found by counting the titles, none named in code)
    shared     a title SHARED_TITLE (3) or more pages show (a placeholder
               title, the home page's title on an order status page):
               the page's URL path ("Customer Order Status"; "/" is "Home")
    journey    a journey's checkpoint: "<journey> - <checkpoint>"
    variants   a page crawled with its popups kept, as a first visit, or
               reached through the steps that led to its link, keeps its
               suffix: folder "home-popups" / "home-first-visit" /
               "secure-checkout-flow", name "Home (with popups)" / "Home
               (first visit)" / "Secure Checkout (flow)"
    repeats    a name another page has gets a word that tells it apart,
               never a number: a word of its URL path (last segment
               first), its query's plain-word values, its title's other
               parts, its headings, its query's names, else a clash word
               (crawl_words.json "clash_words": "Other", ...): folder
               "invoices-archive", name "Invoices Archive". The pages are
               named in an order of what a person sees of them (address,
               title, headings; a page an earlier crawl named first), never
               the crawl's: the same pages get the same names in any crawl
               order. When no word is left the page joins the page its own
               words named, else the page of its name: its scan becomes one
               more state of that page and its folder goes to the history
               (no page under its crawl key) - never a counter, in digits or
               in words - and the clash is in that page's report
               ("joined_pages") and the crawl's log for a person to name
    joins      a page not crawled yet (a saved scan, an address the crawl
               reaches) is named from its address, title and headings
               (new_page_name); one nothing of them tells apart joins the page
               of its name as one more state (crawl_states.join_scan)
    captured   a page a test run captured (crawl_scans.save_captured)
               keeps the "captured-" prefix on its folder and label: the
               routes, the page types and the build know it by it

The folder becomes the slug of that name and the label <app>_<folder>;
every reference in the crawl output follows: crawl_report page / label /
page_type, the scans' meta.page, page_types.json keys, site.json,
coverage.json, run_summary.json, page_summary.json and the page's
history folder. A page
named once keeps its folder (page_names.json): a title changed later (a
sale banner) never moves a folder again. site.json keeps the URL-made
name ("crawl_name"): a resumed crawl finds the page's folder by it.

Then by the model (model_config.json activity "page_names"; Claude
there): the pages the code named, PAGE_BATCH (100) a call - each page's
title without the site's part and its URL path, and for a page its title
does not name (a title shared or missing) the headings and controls it
shows. One name per page in order, each checked (words, length,
characters); a batch answered wrong, or no model, keeps the code's
names. Popups / flow pages follow their page's name; journey checkpoints
keep the journey's name; failed pages keep their URL's. Named once
(page_names.json "by": "model"), not asked again unless --force (it asks
again for every page the model or the code named; a person's names stay).

Then the page types (page_types.json), by the model (model_config.json
activity "page_types"), TYPE_BATCH (20) types a call: for each type named
by code, 3 of its pages' names and URL paths and what its first page
shows outside its header and footer (headings, buttons, fields: "button
'Save'"; not for a page crawled signed in), answered as the kind of
page they are in 1 to 4 words ("Record Detail"). A type the code named
that no page has any more is removed. Code checks the answer
(words, length, characters, no numbers; another type's name gets a word
of its URL path, never a number); a rejected answer, or no model, keeps
the code's name. A name a person wrote in page_types.json is never replaced; a name by the model only with
--force. The calls are made after the crawl: the crawl itself never waits for,
or needs, a model.

Config (a crawl config's "page_names", all optional):
    "folders"     true: folders named after the page (default); false: kept
    "names"       "model" (default): the model names the pages; "code": titles only
    "type_names"  "model" (default): the model names the types; "code": no model

A page keeps the name an earlier crawl gave it: each name is recorded
with the page's identity (page_names.json "identity": its route - the
URL path and '#/' route, no host or query -, its title without the
site's part, its page type and its variant), and a page the crawl
writes in another folder (a recrawl: crawl order changed the URL-made
name) takes the name of the earlier page of the same identity
(remembered_name) - by its route; several pages of a route by title,
then page type; a route changed by title and page type together - so
tests built before keep their pages. Only a name no other page now has
is taken back, and --force names every page again. A new page is named
as above.

Usage:
    python agent\\src\\page_names.py <crawl output> --dry-run     the code's names, nothing changed
    python agent\\src\\page_names.py <crawl output> --prompt      the model's first prompt, nothing sent
    python agent\\src\\page_names.py <crawl output>               rename, then name the types
    python agent\\src\\page_names.py <crawl output> --no-model    rename; type names by code only
    python agent\\src\\page_names.py <crawl output> --force       pages and types named again (the new prompt)
    python agent\\src\\page_names.py <crawl output> --types-only [--force]
"""

import argparse
import contextlib
import json
import re
import shutil
import sys
import urllib.request
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from page_identity import RECORDED_PAGE, hash_route, page_identity
from record_ids import (DIGITS_ID_RE, HEX_ID_RE, is_record_id, segments_seen, UUID_RE,     # the one record-id rule (re-exported)
                        without_numbers, without_uuids)
from crawl_store import (COVERAGE, PAGE_NAMES, PAGE_SUMMARY, PAGE_TYPES, PAGE_TYPES_CACHE, REPORT, RUN_SUMMARY, SITE,
                         STATES, CrawlStore, PageFiles)


# ============================================================
# Configuration
# ============================================================

NAMES_FILE = PAGE_NAMES                # {"affixes", "pages": {folder: {"name", "crawl_name"}}} (crawl_store's names)
TYPES_FILE = PAGE_TYPES                # crawl_scans.PAGE_TYPES_FILE
CACHE_FILES = (PAGE_TYPES_CACHE,)      # read again after a rename (crawl_scans.report_index)
SEPARATORS = re.compile(r"\s+[|\-–—:·]\s+")   # "Blue Desk Lamp | Example", "Home - Example"
AFFIX_SHARE = 0.3                      # a title part this share of titles end (start) with is the site's
AFFIX_MIN = 3
SHARED_TITLE = 3                       # pages showing one title: named after their URL path
MAX_FOLDER = 60                        # crawler._slug
VARIANTS = {"-popups": "with popups", "-first-visit": "first visit", "-flow": "flow"}
DEFAULTS = {"folders": True, "names": "model", "type_names": "model"}

ACTIVITY = "page_types"                # model_backend activity
EXAMPLES = 3                           # pages of a type shown to the model
TYPE_BATCH = 20                        # types per model call
MAX_CONTROLS = 8                       # controls of a page shown (what the page lets the user do)
CONTROL_ROLES = ("heading", "button", "combobox", "listbox", "textbox", "searchbox", "spinbutton", "radio",
                 "checkbox", "tab", "slider")
SHARED_REGIONS = ("banner", "navigation", "contentinfo", "search")   # crawler.SHARED_REGIONS
MAX_TYPE_WORDS = 4
MAX_TYPE_CHARS = 40
TYPE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &'/-]*$")
NAME_SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

PAGE_ACTIVITY = "page_names"           # model_backend activity: the pages' names
PAGE_BATCH = 100                       # pages per model call
WEAK_CONTROLS = 8                      # controls shown for a page its title does not name
MAX_PAGE_WORDS = 8
MAX_PAGE_CHARS = 60
# A URL query's parts shown to the model: a name and a value of plain words
# ("form=register", "sort=price"); an email, id, token or number is never sent.
QUERY_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,24}$")
QUERY_WORDS = re.compile(r"^[A-Za-z][A-Za-z_ -]{0,23}$")
MAX_QUERY_PARTS = 3
NAMES_SCHEMA = {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}}},
                "required": ["names"]}


def _read(path, default=None):
    """A file that is no crawl output (a crawl config)."""

    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_types(out_dir, types, removed=()):
    """
    page_types.json written from `types` under its lock (ARC-23): a type
    another writer added meanwhile (a page typed alone: crawler.
    settle_page_type) is kept, unless it is one of `removed`. `types` gets
    the kept ones too.
    """

    store = CrawlStore(out_dir)
    with store.locked(PAGE_TYPES):
        current = store.read_json(PAGE_TYPES, {}) or {}
        for key, entry in current.items() if isinstance(current, dict) else ():
            if key not in types and key not in removed:
                types[key] = entry
        store.write_json(PAGE_TYPES, types)


def _write_waiting_saves(out_dir):
    """Page saves of a large crawl waiting to be written into site.json and the summaries (crawler.flush_summaries,
    ARC-19) are written before a rename or a restamp changes those files: a waiting save names a folder as it was."""

    if CrawlStore(out_dir).has_pending():
        import crawler      # only then: crawler.py is large
        crawler.flush_summaries(out_dir)


@contextlib.contextmanager
def _site_lock(out_dir):
    """site.json held while it is read, changed and written: the crawler and the portal add pages under the same
    lock (crawler.with_site_entries), so a page added meanwhile is never lost."""

    with CrawlStore(out_dir).locked(SITE):
        yield


# ============================================================
# Word lists (crawl_words.json, extended by a crawl config's "words")
# ============================================================

WORDS_FILE = Path(__file__).resolve().parent / "crawl_words.json"
_WORDS = {}


def _without_notes(value):
    if isinstance(value, dict):
        return {key: _without_notes(item) for key, item in value.items() if not str(key).startswith("//")}
    return value


def _joined(base, extra):
    if isinstance(base, dict) and isinstance(extra, dict):
        out = {key: _joined(value, extra.get(key)) for key, value in base.items()}
        out.update({key: value for key, value in extra.items() if key not in base})
        return out
    if isinstance(base, list) and isinstance(extra, list):
        return base + [word for word in extra if word not in base]
    return base


BASE_LANGUAGE = "en"          # the language of WORDS_FILE's words


def _language(code):
    """'de-AT' / 'DE' -> 'de' (the primary language subtag), '' when not a language code."""

    code = str(code or "").strip().lower().replace("_", "-").split("-")[0]
    return code if re.fullmatch(r"[a-z]{2,3}", code) else ""


def language_files(config=None):
    """
    {language: word file or None} for each language the config names
    ("languages": ["de", "fr-CA"]) other than the base one: the file
    crawl_words.<language>.json beside the config (a project's own), else
    beside WORDS_FILE (shipped). None: no word file for that language.
    """

    out = {}
    for code in (config or {}).get("languages") or []:
        lang = _language(code)
        if not lang or lang == BASE_LANGUAGE or lang in out:
            continue
        name = f"crawl_words.{lang}.json"
        places = ([Path(config["_config_dir"]) / name] if (config or {}).get("_config_dir") else []) \
            + [WORDS_FILE.with_name(name)]
        out[lang] = next((place for place in places if place.is_file()), None)
    return out


def added_words(config=None):
    """
    The words a config adds to WORDS_FILE's: the word lists of the
    languages it names (language_files: the same shape as WORDS_FILE, any
    of its lists), then its own "words" ({"<list>": [...]}; "popup" /
    "field_kinds": {"<group>": [...]}), in any language.
    """

    added = {}
    for path in language_files(config).values():
        if path is not None:
            own = _without_notes(json.loads(path.read_text(encoding="utf-8")))
            added = _joined(added, own if isinstance(own, dict) else {})
    extra = _without_notes((config or {}).get("words") or {})
    return _joined(added, extra if isinstance(extra, dict) else {})


def word_lists(config=None):
    """
    The crawl's word lists (WORDS_FILE: popup words, count words, currency
    codes, field kinds, clash words, type examples), each list extended by
    the words the config adds (added_words: its languages' lists, its own
    "words"): added words come after the defaults. A fresh copy: the caller
    may change it.
    """

    if "lists" not in _WORDS:
        _WORDS["lists"] = _without_notes(json.loads(WORDS_FILE.read_text(encoding="utf-8")))
    return json.loads(json.dumps(_joined(_WORDS["lists"], added_words(config))))


def _slug(text, fallback="page"):
    # crawler._slug (not imported: the crawler imports this module)
    return re.sub(r"[^\w-]+", "-", str(text or "")).strip("-").lower()[:MAX_FOLDER] or fallback


def folder_slug(name, room=MAX_FOLDER):
    """A page name as a folder: 'Customer's Saved Reports' -> 'customers-saved-reports' (cut at a word, `room` long)."""

    text = re.sub(r"['’�]", "", str(name or "")).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if len(slug) > room:
        slug = slug[:room + 1].rsplit("-", 1)[0] if "-" in slug[:room + 1] else slug[:room]
    return slug.strip("-") or "page"


def settings(config=None):
    return {**DEFAULTS, **((config or {}).get("page_names") or {})}


# ============================================================
# Names by code
# ============================================================

def words_name(text):
    """'customer-order-status' / 'checkout_begin_email' -> 'Customer Order Status' / 'Checkout Begin Email'."""

    words = [word for word in re.split(r"[-_\s.]+", str(text or "")) if word]
    return " ".join(word[:1].upper() + word[1:] for word in words)


def path_segments(url, routes=True, evidence=None):
    """
    The URL path's segments that are words, then a '#/' route's ('#/orders/open': a single-page application's
    own page, NEW-138): a record's ID ('/orders/<uuid>', '#/orders/12345678') is left out. routes: the route
    leads that count (page_identity.hash_route: a crawl's learned ones; false: the path alone). evidence: the segments
    the crawl saw (record_ids.segments_seen), which tell an ID's letters from words.
    """

    route = [segment for segment in hash_route(url, routes).split("/") if re.search(r"[^\W_]", segment)] \
        if routes else []
    return [segment for segment in urlparse(str(url or "")).path.split("/") + route
            if segment and not is_record_id(segment, evidence)]


def url_folder_name(url, routes=True, evidence=None):
    """
    The name a page is kept under until it is named: its URL path's and '#/' route's words joined, a record's ID
    left out ('/orders/<uuid>' -> 'orders', '/' -> 'home') - the crawl's page folders (crawl_site), a recording's
    and a browser tab's scans alike (NEW-173): no folder name carries a record's ID.
    """

    return _slug("_".join(path_segments(url, routes, evidence)) or "home")


def url_name(url, evidence=None):
    """
    A page named after its URL path's last segment with words ('.../Checkout-Begin' -> 'Checkout Begin';
    '/orders/2024' -> 'Orders': a page name has no numbers; '/orders/<uuid>' -> 'Orders': no record's ID;
    '/' -> 'Home'), a '#/' route's read as the path ('/#/orders/12345678' -> 'Orders').
    """

    segments = path_segments(url, evidence=evidence)
    if not segments:
        return "Home"
    for segment in reversed(segments):
        name = without_numbers(words_name(re.sub(r"\.html?$", "", segment, flags=re.I)))
        if name:
            return name
    return "Home"


def title_parts(title):
    return [part.strip() for part in SEPARATORS.split(str(title or "").strip()) if part.strip()]


def site_affixes(titles):
    """{"prefix", "suffix"}: the title part most titles start / end with (lower case), else None."""

    titles = [title for title in titles if title]
    firsts, lasts = Counter(), Counter()
    for parts in (title_parts(title) for title in titles):
        if len(parts) > 1:
            firsts[parts[0].lower()] += 1
            lasts[parts[-1].lower()] += 1

    def common(counter):
        if not counter:
            return None
        part, count = counter.most_common(1)[0]
        return part if count >= AFFIX_MIN and count >= AFFIX_SHARE * len(titles) else None

    return {"prefix": common(firsts), "suffix": common(lasts)}


def without_affixes(title, affixes):
    """'Blue Desk Lamp | Example' -> 'Blue Desk Lamp' (its first part); a title that is only the site's part -> ''."""

    parts = title_parts(title)
    affix = {value for value in (affixes or {}).values() if value}
    if len(parts) > 1 and (affixes or {}).get("suffix") == parts[-1].lower():
        parts = parts[:-1]
    if len(parts) > 1 and (affixes or {}).get("prefix") == parts[0].lower():
        parts = parts[1:]
    if len(parts) == 1 and parts[0].lower() in affix:
        return ""
    # The page's own part: a title's later parts name its section or site ("Sale - View All Sale Items").
    return parts[0].replace("�", "'") if parts else ""


def variant_of(name):
    """The variant suffix of a crawl name ('home-popups' -> '-popups'), or ''."""

    return next((suffix for suffix in VARIANTS if str(name or "").endswith(suffix)), "")


def page_title(folder, target=None):
    """The page's title: its first state's; a flow's: the state at its target URL's path ('' when none is)."""

    states = CrawlStore(Path(folder).parent).read_states(Path(folder).name, [])
    if not isinstance(states, list):
        return ""
    if target:
        path = urlparse(target).path.rstrip("/")
        for state in states:
            if isinstance(state, dict) and state.get("title") and urlparse(state.get("url") or "").path.rstrip("/") == path:
                return str(state["title"]).strip()
        return ""      # a flow's first states are the page its steps start on
    first = states[0] if states and isinstance(states[0], dict) else {}
    return str(first.get("title") or "").strip()


def journey_name(journey, app=""):
    name = str(journey.get("name") or "")
    if app and name.lower().startswith(app.lower() + "_"):
        name = name[len(app) + 1:]
    checkpoint = without_numbers(words_name(journey.get("checkpoint")))
    # A recording's name ('TC_014_Track') and a checkpoint of a URL's number name a page with no numbers (RUL-26).
    return " - ".join(part for part in (without_numbers(words_name(name)), checkpoint) if part)


def base_name(page, affixes, shared, app="", evidence=None):
    """A page's name before variants and repeats (page: a record of pages_of)."""

    if page["journey"]:
        name = journey_name(page["journey"], app)
        if name:
            return name
    title = without_affixes(page["title"], affixes)
    if not title or shared.get(title.lower(), 0) >= SHARED_TITLE:
        return url_name(page["url"], evidence)
    # 'Report 2024' / 'Order 4471 Details': a title's numbers change with the data; a page name has none (RUL-26).
    return without_numbers(title, evidence) or url_name(page["url"], evidence)


# ------------------------------------------------------------
# Two pages of one name: told apart by a word, never a number
# ------------------------------------------------------------

CAPTURED_PREFIX = "captured-"          # crawl_scans.CAPTURED_PREFIX: a page a test run captured


def is_captured(folder_name, report=None):
    """A page a test run captured (crawl_scans.save_captured): its report says so, or its folder's prefix."""

    return isinstance((report or {}).get("captured"), dict) or str(folder_name or "").startswith(CAPTURED_PREFIX)


def is_popup_capture(report):
    """A popup saved before it was closed (crawler.save_popup_page): its folder 'popup-<label>' is the claim that it
    was saved and its name 'Popup: <label>' says so - the naming pass leaves both as they are (BUG-94)."""

    return isinstance((report or {}).get("popup"), dict)


def popup_folders_plan(out_dir):
    """
    The plan that gives a popup's capture renamed by an older naming pass its own folder and name back (NEW-13):
    popup-<label> and "Popup: <label>", as save_popup_page wrote them (BUG-94). A capture already so named, or whose
    own folder another page holds, is left. The plan is for apply_names.
    """

    pages = pages_of(out_dir)
    held = {page["folder"] for page in pages}
    plan = []
    for page in pages:
        popup = (page["report"] or {}).get("popup")
        if not isinstance(popup, dict) or not popup.get("label"):
            continue
        import crawler     # the one name a popup folder is given (crawler imports this module: not at the top)
        folder = crawler.popup_page_name(popup["label"])
        name = f"Popup: {crawler.popup_words(popup['label']) or 'unnamed'}"
        if page["folder"] == folder and page["report"].get("display_name") == name or folder in held - {page["folder"]}:
            continue
        held.discard(page["folder"])
        held.add(folder)
        plan.append({"old": page["folder"], "folder": folder, "name": name, "label": folder,
                     "old_label": page["report"].get("label"), "crawl_name": folder, "by": "code", "weak": False,
                     "identity": None, "kept": False})
    return plan


def page_headings(folder):
    """
    The headings the page's first scan shows outside its header and footer (page_controls), in page order, as
    clash words (NEW-139): each without the values the page shows as record data (record_values: 'Customers
    Avery Adams' with 'Avery Adams' in a table cell or a read-only field is 'Customers'). A heading that held such
    data gives the words the page's static words name (its controls and labels) first, as its other words may be
    data too; a heading that held none is read whole first ('Gift options' beside a 'Gift wrap' button stays 'Gift
    options', not 'Gift'). A heading left with no word is none.
    """

    flats = _first_scan(folder)
    values, static = record_values(flats), _static_words(flats)
    hints = []
    for line in page_controls(folder, flats, width=MAX_FOLDER * 2):
        if not line.startswith("heading '"):
            continue
        heading = line[len("heading '"):-1]
        words = _without_values(heading, values).split()
        steady = [word for word in words if _plain_word(word) in static]
        held_data = words != [word for word in heading.split() if re.search(r"[^\W\d_]", word)]
        for hint in ((" ".join(steady), " ".join(words)) if held_data else (" ".join(words), " ".join(steady))):
            if hint and hint not in hints:
                hints.append(hint)
    return hints


# Where a scan element shows a record's data: a table's cell, a description list's value (NEW-139).
DATA_TAGS = ("td", "dd")
DATA_ROLES = ("cell", "gridcell", "definition")


def _flat(item):
    return {**item, **item["element"]} if isinstance(item, dict) and isinstance(item.get("element"), dict) else item


def _shows_data(flat):
    """Whether a scan element shows a record's data: in a table cell or a description list's value, or read-only."""

    attributes = flat.get("attributes") or {}
    tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
    role = str(flat.get("role") or "").lower()
    steps = {re.sub(r"[.:#\[].*", "", step.strip()).lower() for step in str(flat.get("cssPath") or "").split(">")}
    return (tag in DATA_TAGS or role in DATA_ROLES or bool(steps & set(DATA_TAGS)) or "readonly" in attributes
            or str((flat.get("aria") or {}).get("readonly")).lower() == "true")


def record_values(flats):
    """The texts and values a page's first scan shows as record data (_shows_data), longest first."""

    values = set()
    for flat in flats:
        if not _shows_data(flat):
            continue
        for part in (flat.get("text"), flat.get("value"), (flat.get("attributes") or {}).get("value")):
            part = " ".join(str(part or "").split())
            if part and re.search(r"[^\W\d_]", part):
                values.add(part)
    return sorted(values, key=len, reverse=True)


def _plain_word(word):
    return re.sub(r"[^\w]", "", str(word or "")).lower()


def _static_words(flats):
    """The words of the page's controls and labels (not one in a record's data): the same in every state."""

    words = set()
    for flat in flats:
        role = str(flat.get("role") or "").lower()
        tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
        if flat.get("textPass") or _shows_data(flat) or not (role in ("button", "link", "tab", "menuitem")
                                                             or tag in ("button", "a", "label")):
            continue
        name = flat.get("accessibleName") or flat.get("text") or ""
        words.update(_plain_word(word) for word in str(name).split())
    words.discard("")
    return words


def _without_values(text, values, evidence=None):
    """A heading without the record data values in it, emails, numbers and record ids (no name lists)."""

    from stable_selectors import holds_data
    for value in values:
        text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", " ", text, flags=re.I)
    return " ".join(word for word in text.split()
                    if not holds_data(word) and not is_record_id(word, evidence) and re.search(r"[^\W\d_]", word))


def clash_hints(url="", title="", headings=(), affixes=None, evidence=None):
    """
    Words that may tell a page apart from another page of its name, most
    telling first: its URL path's segments and a '#/' route's (the last
    first), its query's
    plain-word values, its title's other parts (not the site's), its
    headings, its query's names. A word that is only a number is none.
    """

    parsed = urlparse(str(url or ""))
    segments = path_segments(url, evidence=evidence)     # a single-page application's route ('#/orders/open') last: it names the page
    hints = [words_name(re.sub(r"\.\w{2,5}$", "", segment)) for segment in reversed(segments)]
    query = [(name, value) for name, value in parse_qsl(parsed.query, keep_blank_values=True) if QUERY_NAME.match(name)]
    hints += [words_name(value) for _, value in query if value and QUERY_WORDS.match(value) and not is_record_id(value, evidence)]
    site = {value for value in (affixes or {}).values() if value}
    hints += [part for part in title_parts(title)[1:] if part.lower() not in site]
    hints += list(headings or ())
    hints += [words_name(name) for name, _ in query]
    return hints


_UNITS = ("", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
          "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen")
_TENS = ("", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety")
_ORDINAL_ENDS = {"One": "First", "Two": "Second", "Three": "Third", "Five": "Fifth", "Eight": "Eighth",
                 "Nine": "Ninth", "Twelve": "Twelfth"}


def _spelled(n):
    """1..999999 as words: 21 -> 'Twenty One', 1005 -> 'One Thousand Five'."""

    if n >= 1000:
        rest = _spelled(n % 1000) if n % 1000 else ""
        return f"{_spelled(n // 1000)} Thousand {rest}".strip()
    if n >= 100:
        rest = _spelled(n % 100) if n % 100 else ""
        return f"{_UNITS[n // 100]} Hundred {rest}".strip()
    if n >= 20:
        return f"{_TENS[n // 10]} {_UNITS[n % 10]}".strip()
    return _UNITS[n]


def ordinal_words(n):
    """
    n (1 or more, below a million) as an ordinal spelled out, never a
    digit: 2 -> 'Second', 21 -> 'Twenty First', 100 -> 'One Hundredth'.
    """

    words = _spelled(n).split()
    last = words[-1]
    if last in _ORDINAL_ENDS:
        words[-1] = _ORDINAL_ENDS[last]
    elif last.endswith("y"):
        words[-1] = last[:-1] + "ieth"
    else:
        words[-1] = last + "th"
    return " ".join(words)


def is_ordinal(word):
    """True for a counter written in words ('Second', 'Twenty First', 'Hundredth'): no clash word."""

    if not _ORDINAL_WORDS:
        _ORDINAL_WORDS.update(w.lower() for n in range(1, 100) for w in ordinal_words(n).split())
        _ORDINAL_WORDS.update(("hundredth", "thousandth"))
        _ORDINAL_WORDS.difference_update(w.lower() for n in range(1, 100) for w in _spelled(n).split())
    return any(w in _ORDINAL_WORDS for w in str(word or "").lower().split())


_ORDINAL_WORDS = set()


class NameClash(ValueError):
    """
    No word is left that tells a page apart from the page named `base`:
    `words` - the words of its own that differ (each name made with them
    is taken; none: nothing a person sees tells the two apart). The page is
    that page's kind and joins it; a person names it when words differ.
    """

    def __init__(self, base, words=()):
        self.base, self.words = base, list(words)
        super().__init__(f"no free name for {base!r}: " + (
            f"each name its words {', '.join(self.words)} make is taken" if self.words
            else "nothing tells it apart"))

    def note(self):
        """The line a person reads in the crawl's report: what the page joined, and what to do."""
        if self.words:
            return (f"named '{self.base}' like another page: its words {', '.join(self.words)} tell it apart, "
                    f"but each name made with them is taken - give it a name of its own")
        return f"joins the page '{self.base}': nothing in its address, title or headings tells them apart"


def distinct(base, taken, hints=(), clash_words=None):
    """
    base when `taken(base)` is false, else base and the first word of
    `hints` (clash_hints) that is not in it and makes a name not taken,
    else a clash word (crawl_words.json) - never a number, in digits or in
    words. A name for a folder is made with base_folder, so the added word
    survives the folder's length cut. NameClash (a ValueError) when every
    word is taken: the caller joins the page of that name and reports it.
    """

    if not taken(base):
        return base
    words = [w for w in (without_numbers(w) for w in clash_words or word_lists()["clash_words"])
             if w and not is_ordinal(w)] or ["Other"]       # a clash word is never a counter, also one a project adds
    own = set(base.lower().split())
    told = []
    for number, hint in enumerate(list(hints) + words):
        word = without_numbers(hint)
        if not word or len(word) == 1 or set(word.lower().split()) <= own:    # a letter is a suffix, not a word
            continue
        name = f"{base} {word}"
        if not taken(name):
            return name
        if number < len(hints) and word not in told:
            told.append(word)
    raise NameClash(base, told)


def base_folder(base, name, room=MAX_FOLDER, slug=None):
    """
    The folder of `name` (base, or base and the words distinct added), at
    most `room` long: when it has to be cut, the base is cut and the added
    words are kept - a cut name would be its base's folder again. slug:
    the folder maker (folder_slug, or slug(text, room)).
    """

    slug = slug or folder_slug
    whole = slug(name, len(name) * 3 + room)
    if len(whole) <= room or not base or not name.startswith(base + " "):
        return slug(name, room)
    added = slug(name[len(base) + 1:], max(room // 2, 1)).strip("-")
    head = slug(base, max(room - len(added) - 1, 1)).rstrip("-")
    return f"{head}-{added}" if added else head


# ============================================================
# The crawl's pages
# ============================================================

def app_prefix(reports):
    """The app part of the labels (<app>_<page>), most common first: what a new label starts with."""

    counts = Counter()
    for report in reports:
        label, page = str(report.get("label") or ""), _slug(report.get("page"))
        if label.endswith("_" + page):
            counts[label[:-len(page) - 1]] += 1
    return counts.most_common(1)[0][0] if counts else ""


def site_entries(out_dir):
    return CrawlStore(out_dir).site_entries()


def pages_of(out_dir):
    """The crawl's page folders in crawl order: [{folder, report, crawl_name, url, title, journey, variant}]."""

    store = CrawlStore(out_dir)
    entries = {}
    for entry in store.site_entries():
        if entry.get("folder"):
            entries.setdefault(entry["folder"], entry)
    order = list(entries) + [name for name in store.folders() if name not in entries]
    pages = []
    for name in order:
        report = store.read_report(name)
        if report is None:
            continue
        entry = entries.get(name) or {}
        crawl_name = entry.get("crawl_name") or report.get("crawl_name") or entry.get("name") or report.get("page") or name
        variant = variant_of(crawl_name) or variant_of(name)
        url = entry.get("url") or report.get("entry_url") or ""
        pages.append({"folder": name, "report": report, "crawl_name": crawl_name, "url": url,
                      "title": page_title(store.page_dir(name), url if variant == "-flow" else None),
                      "journey": report.get("journey") if isinstance(report.get("journey"), dict) else None,
                      "variant": variant, "captured": is_captured(name, report)})
    return pages


def identity_of(page, affixes):
    """A page's identity, by which a later crawl finds the name it was given: its route (URL path and '#/' route,
    no host or query), its title without the site's part (both in lower case), its page type and variant."""

    return {"route": page_identity(page.get("url") or "", RECORDED_PAGE).lower(),
            "title": without_affixes(page.get("title") or "", affixes).lower(),
            "page_type": str((page.get("report") or {}).get("page_type") or ""),
            "variant": page.get("variant") or ""}


def remembered_name(identity, remembered):
    """
    The name an earlier crawl gave the page of this identity ({"identity",
    "name", "by"}), else None. remembered: [{"identity", "name", "by"}] -
    the names no page of this crawl keeps. One of its route (several: the one of its title, then of its
    page type too); a route changed: the one of its title and page type.
    Never two to choose from.
    """

    def one(found, *fields):
        for field in fields:
            if len(found) > 1 and identity.get(field):
                found = [entry for entry in found if entry["identity"].get(field) == identity[field]]
        return found[0] if len(found) == 1 else None

    kin = [entry for entry in remembered if entry["identity"].get("variant", "") == identity["variant"]]
    by_route = [entry for entry in kin if identity["route"] and entry["identity"].get("route") == identity["route"]]
    if by_route:
        return one(by_route, "title", "page_type")
    if not (identity["title"] and identity["page_type"]):
        return None
    return one([entry for entry in kin if entry["identity"].get("title") == identity["title"]
                and entry["identity"].get("page_type") == identity["page_type"]])


def other_crawls_names(out_dir, app):
    """
    The names the same application's crawls in the other output folders beside out_dir gave their pages (their
    page_names.json naming this app: one crawl per user type, a crawl written in another folder): [{"identity",
    "name", "by"}] for remembered_name, the newest crawl's first and one per identity. No app: none.
    """

    out_dir = Path(out_dir).resolve()
    if not app or not out_dir.parent.is_dir() or not callable(getattr(CrawlStore(out_dir), "path", None)):
        return []      # a store with no folders (a database) has no crawls beside it
    crawls = []
    for folder in out_dir.parent.iterdir():
        if not folder.is_dir() or folder.resolve() == out_dir:
            continue
        store = CrawlStore(folder)
        path = store.path(NAMES_FILE)
        if not path.is_file():
            continue
        known = store.read_json(NAMES_FILE, {}) or {}
        if isinstance(known, dict) and known.get("app") == app:
            crawls.append((path.stat().st_mtime, known))
    found, seen = [], set()
    for _, known in sorted(crawls, key=lambda crawl: -crawl[0]):
        for entry in (known.get("pages") or {}).values():
            if not (isinstance(entry, dict) and isinstance(entry.get("identity"), dict) and entry.get("name")):
                continue
            identity = entry["identity"]
            key = tuple(str(identity.get(field) or "") for field in ("route", "title", "page_type", "variant"))
            if key in seen:
                continue
            seen.add(key)
            found.append({"identity": identity, "name": base_of_name(str(entry["name"]), identity.get("variant")),
                          "by": entry.get("by") or "code"})
    return found


def base_of_name(name, variant):
    """A recorded name without its variant's words ("Home (with popups)" -> "Home")."""

    shown_as = f" ({VARIANTS[variant]})" if variant else ""
    return name[:-len(shown_as)] if shown_as and name.endswith(shown_as) else name


def plan_names(out_dir, only=None, app=None, names=None, again=False):
    """
    The pages' new names: [{"old", "folder", "name", "label", "crawl_name",
    "by", "weak"}] for every page not named yet (only: these folders), in
    crawl order; pages named before keep their folder. names: {folder:
    name} the model gave (model_page_names), used instead of the code's.
    again: the pages the model or the code named are planned again too (a
    person's names stay). weak: the code's name is not the page's own
    title (a title shared or missing, a number added). Nothing is changed.
    """

    out_dir = Path(out_dir)
    pages = pages_of(out_dir)
    known = CrawlStore(out_dir).read_json(NAMES_FILE, {}) or {}
    named = known.get("pages") or {}
    if again:
        named = {folder: entry for folder, entry in named.items()
                 if not (isinstance(entry, dict) and entry.get("by") in ("model", "code"))}
    affixes = site_affixes([page["title"] for page in pages])
    app = app if app is not None else app_prefix(page["report"] for page in pages)
    shared = Counter()
    paths = {}
    for page in pages:
        if page["journey"] or page["variant"]:
            continue
        title = without_affixes(page["title"], affixes).lower()
        path = urlparse(page["url"]).path.rstrip("/")
        if title and path not in paths.setdefault(title, set()):
            paths[title].add(path)
            shared[title] += 1

    # A captured page renamed before captured pages kept their prefix is named again (it gets it back).
    todo = [page for page in pages if (page["folder"] not in named or page["captured"]
                                       and not page["folder"].startswith(CAPTURED_PREFIX))
            and (only is None or page["folder"] in only) and not is_popup_capture(page["report"])]
    renamed = {page["folder"] for page in todo}
    seen = segments_seen(page["url"] for page in pages)      # what the crawl shows of an ID's shape (record_ids)
    taken = {page["folder"] for page in pages if page["folder"] not in renamed}
    # The names pages keep (named before, or by a person): a new page's name is none of them.
    names_taken = {str((named.get(page["folder"]) or {}).get("name") or page["report"].get("display_name") or "").lower()
                   for page in pages if page["folder"] not in renamed} - {""}
    plan = []
    base_of = {known.get("crawl_name"): known.get("name") for known in named.values()}
    # The pages that have a route (URL path and '#/' route, no query) and the name and title they have: a page with
    # the same route and title joins its page (NEW-91).
    route_of = {}
    route_by_crawl = {page["crawl_name"]: page_identity(page["url"], RECORDED_PAGE).lower()
                      for page in pages if not page["variant"]}
    for page in pages:
        entry = named.get(page["folder"])
        if page["folder"] not in renamed and isinstance(entry, dict) and not page["variant"] and entry.get("name"):
            route_of.setdefault(page_identity(page["url"], RECORDED_PAGE).lower(),
                                (str(entry["name"]), without_affixes(page["title"], affixes).lower()))
    # The names earlier crawls gave pages this crawl writes elsewhere (none with again: every page is named again).
    kept_folders = {page["folder"] for page in pages if page["folder"] not in renamed}
    remembered = [] if again else [
        {"identity": entry["identity"],
         "name": base_of_name(str(entry.get("name") or ""), entry["identity"].get("variant")),
         "by": entry.get("by") or "code"}
        for folder, entry in (known.get("pages") or {}).items()
        if isinstance(entry, dict) and isinstance(entry.get("identity"), dict) and entry.get("name")
        and folder not in kept_folders and str(entry["name"]).lower() not in names_taken]
    # Then the names the application's crawls in the other output folders beside this one gave (another user type's
    # crawl, a crawl written elsewhere).
    elsewhere = [] if again else [entry for entry in other_crawls_names(out_dir, app)
                                  if entry["name"].lower() not in names_taken]
    # The order the pages are named in (which page keeps a name a page like it wants too): a page an earlier crawl
    # named first (it keeps that name), then by what a person sees of it - its address, title, then headings - never
    # the crawl's order, so the same pages get the same names whatever order they were crawled in; a variant after
    # its page. The plan lists them in crawl order still.
    earlier_of = {page["folder"]: remembered_name(identity_of(page, affixes), remembered)
                  or remembered_name(identity_of(page, affixes), elsewhere) for page in todo}

    def address(page):      # the words of its address (no record IDs: data, not the page) and its query
        words = [w.lower() for w in path_segments(page["url"], evidence=seen)]
        return len(words), "/".join(words), urlparse(str(page["url"] or "")).query, str(page["title"] or "")

    alike = Counter(address(page) for page in todo)

    def seen_as(page):
        headings = tuple(page_headings(CrawlStore(out_dir).page_dir(page["folder"]))) if alike[address(page)] > 1 else ()
        return (bool(page["variant"]), earlier_of[page["folder"]] is None) + address(page) + (headings,)

    crawled = {page["folder"]: n for n, page in enumerate(todo)}
    # The page that holds each name ((folder, label, name) by name and by folder): the page a page joins when no word
    # is left to tell it apart (NameClash).
    holders = {}
    for page in pages:
        if page["folder"] not in renamed:
            shown = str((named.get(page["folder"]) or {}).get("name") or page["report"].get("display_name") or "")
            held = (page["folder"], page["report"].get("label") or page["folder"], shown or page["folder"])
            holders.setdefault(page["folder"], held)
            if shown:
                holders.setdefault(shown.lower(), held)
    for page in sorted(todo, key=seen_as):
        # A page with its popups kept is named after its page; a flow after the
        # page its steps reach (its title), else after its page too.
        own = base_of.get(page["crawl_name"][:-len(page["variant"])]) if page["variant"] else None
        route = page_identity(page["url"], RECORDED_PAGE).lower()
        followed = page["crawl_name"][:-len(page["variant"])] if page["variant"] else None
        if own and route_by_crawl.get(followed, route) != route:
            own = None       # the page it follows is of another route: never named after another page
        if page["variant"] in ("-popups", "-first-visit") and own:
            base = own
        elif page["variant"] == "-flow" and own and not without_affixes(page["title"], affixes):
            base = own
        else:
            base = base_name(page, affixes, shared, app, seen)
        by = "code"
        if (names or {}).get(page["folder"]):
            base, by = names[page["folder"]], "model"
        identity = identity_of(page, affixes)
        earlier = earlier_of[page["folder"]]
        if earlier:
            # the name an earlier crawl gave it (by whom it was given): tests built before keep their page
            base, by = earlier["name"], earlier["by"]
        joins = route_of.get(route)
        if joins and not page["variant"] and not page["journey"] and not earlier \
                and joins[1] == without_affixes(page["title"], affixes).lower():
            # The same route and title as a page already named, only its parameters differ: the page's variant -
            # its name, with a word of its own (query, headings) told apart below.
            base, by = joins[0], "code"
        # Whatever named it (a title, the model, a journey, an earlier crawl): no numbers in a page name (RUL-26).
        base = without_numbers(base, seen) or url_name(page["url"], seen)
        own_title = without_affixes(page["title"], affixes)
        weak = not page["journey"] and (not own_title or shared.get(own_title.lower(), 0) >= SHARED_TITLE)
        variant = page["variant"]
        shown_as = f" ({VARIANTS[variant]})" if variant else ""
        prefix = CAPTURED_PREFIX if page["captured"] else ""
        room = MAX_FOLDER - len(variant) - len(prefix)

        def folder_of(name):
            return prefix + base_folder(base, name, room) + variant

        def taken_name(name):
            return folder_of(name) in taken or (name + shown_as).lower() in names_taken

        hints = clash_hints(page["url"], page["title"], page_headings(CrawlStore(out_dir).page_dir(page["folder"])),
                            affixes, seen) \
            if taken_name(base) else ()
        clash = None
        try:
            name = distinct(base, taken_name, hints)
            folder = folder_of(name)
        except NameClash as no_word:
            # No word left: the page is the kind of the page of its name and joins that page (apply_names: its scan
            # one more state of it, its folder gone) - never a counter, in digits or in words, never its crawl key.
            # The clash is reported (that page's report, page_names.json, the crawl's log) for a person to name it.
            name, clash = base, no_word.note()
            # the page whose name its own words made first (it shares them), else the page of the name itself
            held = next((holders.get(f"{base} {word}{shown_as}".lower()) or holders.get(folder_of(f"{base} {word}"))
                         for word in no_word.words
                         if holders.get(f"{base} {word}{shown_as}".lower()) or holders.get(folder_of(f"{base} {word}"))),
                        None) or holders.get((base + shown_as).lower()) or holders.get(folder_of(base))
            if held and held[0] != page["folder"]:
                plan.append({"old": page["folder"], "folder": held[0], "name": held[2], "label": held[1],
                             "old_label": page["report"].get("label"), "crawl_name": page["crawl_name"],
                             "by": by, "weak": True, "identity": identity, "kept": bool(earlier), "clash": clash,
                             "joins": True})
                continue
            folder = folder_of(base)       # the name is another crawl's page's only: this crawl's page of that name
        taken.add(folder)
        names_taken.add((name + shown_as).lower())
        if not variant:
            base_of[page["crawl_name"]] = name
            route_of.setdefault(route, (base, without_affixes(page["title"], affixes).lower()))
        # A captured page's label is its folder (no app part: crawl_scans.page_types tells captured pages by it).
        label = f"{app}_{folder}" if app and not prefix else folder
        holders.setdefault((name + shown_as).lower(), (folder, label, name + shown_as))
        holders.setdefault(folder, (folder, label, name + shown_as))
        plan.append({"old": page["folder"], "folder": folder, "name": name + shown_as, "label": label,
                     "old_label": page["report"].get("label"), "crawl_name": page["crawl_name"],
                     "by": by, "weak": weak or name != base, "identity": identity, "kept": bool(earlier),
                     **({"clash": clash} if clash else {})})
    plan.sort(key=lambda entry: crawled[entry["old"]])
    return {"affixes": affixes, "app": app, "pages": plan}


# ============================================================
# Renaming
# ============================================================

def _rename_scans(page, old_label, new_label):
    """The scans' meta.page: the new label (text replaced: the scans are large). page: its PageFiles."""

    if not old_label or old_label == new_label:
        return
    old = '"page": ' + json.dumps(old_label, ensure_ascii=False)
    new = '"page": ' + json.dumps(new_label, ensure_ascii=False)
    page.replace_in_scans(old, new)


def _map_values(data, maps):
    """Strings under the reference keys mapped ({key: {old: new}}), in lists and dicts at any depth."""

    if isinstance(data, list):
        return [_map_values(item, maps) for item in data]
    if isinstance(data, dict):
        return {key: (maps[key].get(value, value) if key in maps and isinstance(value, str)
                      else _map_values(value, maps)) for key, value in data.items()}
    return data


def _types_seen(types):
    """The URL segments the page types' examples show (record_ids.segments_seen)."""

    return segments_seen(entry.get("example") for entry in types.values() if isinstance(entry, dict))


def _code_named(entry, old_key, report=None, evidence=None):
    """A page_types.json name the code gave (renamed with its type); a person's or the model's is kept."""

    import crawl_scans

    name = str(entry.get("name") or "")
    if not name:
        return True
    if entry.get("code_name"):
        return name == entry["code_name"]
    if name == entry.get("model_name"):
        return False
    # Written before code names were marked: the names the code would have made.
    plain = re.sub(r" \d+$", "", name)
    checkpoint = ((report or {}).get("journey") or {}).get("checkpoint")
    prefix = old_key[:old_key.find("_") + 1] if "_" in old_key else ""
    made = {crawl_scans.code_type_name(old_key, prefix, evidence), crawl_scans.url_type_name(entry.get("example"), evidence)}
    if checkpoint:
        made.add(crawl_scans.code_type_name(checkpoint, evidence=evidence))
    return crawl_scans.is_raw_name(name) or plain in made


def apply_names(out_dir, plan, log=print):
    """Renames the planned page folders and every reference to them in the crawl output."""

    out_dir = Path(out_dir)
    _write_waiting_saves(out_dir)
    store = CrawlStore(out_dir)
    pages = plan["pages"]
    folders = {page["old"]: page["folder"] for page in pages}
    labels = {page["old_label"]: page["label"] for page in pages if page.get("old_label")}

    # Two moves, so a page may take the folder another page leaves. A folder
    # still held after the tries: the folders moved so far go back, nothing renamed.
    # A page that joins another (plan_names: no word left) is not moved: it becomes that page's state (_join_page).
    joining = [page for page in pages if page.get("joins")]
    pages = [page for page in pages if not page.get("joins")]
    moving = [page for page in pages if page["old"] != page["folder"]]
    done = []
    try:
        for page in moving:
            store.move_page(page["old"], f"{page['old']}.renaming")
            done.append(page)
    except OSError:
        for page in reversed(done):
            store.move_page(f"{page['old']}.renaming", page["old"])
        raise
    for page in moving:
        store.move_page(f"{page['old']}.renaming", page["folder"])
        store.move_history(page["old"], page["folder"])
    for page in joining:
        _join_page(store, page)

    for page in pages:
        files = store.page(page["folder"])
        report = files.read(REPORT, {})
        report.update(page=page["folder"], label=page["label"], display_name=page["name"],
                      crawl_name=page["crawl_name"])
        if page.get("clash"):
            report["name_clash"] = page["clash"]     # a page that joined the page of its name (plan_names)
        else:
            report.pop("name_clash", None)
        store.write_report(page["folder"], report)
        _rename_scans(files, page.get("old_label"), page["label"])

    # The page types are their first pages' labels.
    for folder in store.page_folders():
        report = store.page(folder).read(REPORT, {})
        if report.get("page_type") in labels:
            report["page_type"] = labels[report["page_type"]]
            store.write_report(folder, report)
    with store.locked(PAGE_TYPES):        # a page typed alone adds its type under the same lock (ARC-23)
        types = store.read_json(PAGE_TYPES)
        if isinstance(types, dict):
            renamed = {}
            seen = _types_seen(types)
            joined = {page.get("old_label") for page in joining}
            # a joined page's type after its page's own: the page's type keeps its entry
            for key, entry in sorted(types.items(), key=lambda item: item[0] in joined):
                new_key = labels.get(key, key)
                if new_key != key and isinstance(entry, dict) and _code_named(entry, key, evidence=seen):
                    entry = {k: v for k, v in entry.items() if k not in ("name", "code_name")}   # named again by code
                renamed.setdefault(new_key, entry)
            store.write_json(PAGE_TYPES, renamed)

    names = {page["folder"]: page["name"] for page in joining + pages}
    with _site_lock(out_dir):
        site = store.read_json(SITE)
        if isinstance(site, list):
            for entry in site:
                if isinstance(entry, dict) and entry.get("folder") in folders:
                    entry["crawl_name"] = entry.get("crawl_name") or entry.get("name")
                    entry["folder"] = folders[entry["folder"]]
                    entry["name"] = entry["folder"]
                    entry["display_name"] = names[entry["folder"]]
                if isinstance(entry, dict) and entry.get("page_type") in labels:
                    entry["page_type"] = labels[entry["page_type"]]
            store.write_json(SITE, site)
    for summary in (COVERAGE, RUN_SUMMARY):
        with store.locked(summary):
            data = store.read_json(summary)
            if data is not None:
                store.write_json(summary, _map_values(data, {
                    "folder": folders, "page": {**folders, **labels}, "type": labels, "page_type": labels}))
    with store.locked(PAGE_SUMMARY):
        summary = store.read_json(PAGE_SUMMARY)
        if isinstance(summary, dict):
            renamed = {}
            joined = {page["old"] for page in joining}
            # a joined page's entry after its page's own: the page keeps its entry, with the joined page's links
            for folder, page in sorted(summary.items(), key=lambda item: item[0] in joined):
                if not isinstance(page, dict):
                    continue
                links = {folders.get(f, f) for f in page.get("links_to") or []}
                kept = renamed.setdefault(folders.get(folder, folder), {**page, "links_to": []})
                kept["links_to"] = sorted((set(kept["links_to"]) | links) - {folders.get(folder, folder)})
            store.write_json(PAGE_SUMMARY, renamed)
    for cache in CACHE_FILES:
        store.remove(cache)
    import crawl_scans
    crawl_scans.forget_report_index(out_dir)     # its memory of the old folders too

    with store.locked(NAMES_FILE):    # record_name adds a page under the same lock (ARC-23)
        known = store.read_json(NAMES_FILE, {}) or {}
        known["affixes"] = plan["affixes"]
        if plan.get("app"):
            known["app"] = plan["app"]    # the crawls of one application share their names (other_crawls_names)
        for page in pages + joining:     # a page named again (--force) leaves its old folder's entry
            if page["old"] != page["folder"]:
                known.setdefault("pages", {}).pop(page["old"], None)
        for page in pages:
            entry = {"name": page["name"], "crawl_name": page["crawl_name"], "by": page.get("by", "code"),
                     **({"clash": page["clash"]} if page.get("clash") else {})}
            if page.get("identity"):
                # by which a later crawl gives the page this name again (remembered_name)
                page_type = page["identity"].get("page_type") or ""
                entry["identity"] = {**page["identity"], "page_type": labels.get(page_type) or page_type}
            known.setdefault("pages", {})[page["folder"]] = entry
        store.write_json(NAMES_FILE, known)
    log(f"page names: {len(moving)} folders renamed, {len(pages) - len(moving)} kept their folder "
        f"({len(pages)} pages named)" + (f", {len(joining)} joined the page of their name" if joining else ""))
    for page in pages + joining:
        if page.get("clash"):
            log(f"page names: {page['old']} {page['clash']}")
    return pages + joining


def _join_page(store, page):
    """
    A page that joins the page of its name (plan_names: no word left to tell
    them apart) made one more state of that page (crawl_states.add_state, the
    one way a scan becomes a state of a page): its first state's scan and
    screenshot, its URL and why it joined kept with the state and in the
    page's report ("joined_pages", which a person reads to name it); a page a
    test run captured is one of that page's captured steps (crawl_scans finds
    its step there again). Its own folder goes to the history (nothing lost)
    and is removed: no page is left under its crawl key.
    """

    from crawl_history import archive_page
    from crawl_states import add_state
    old, target = store.page_dir(page["old"]), store.page_dir(page["folder"])
    files = PageFiles(old)
    report = files.read(REPORT, {}) or {}
    states = files.read(STATES, []) or []
    first = dict(states[0]) if states and isinstance(states[0], dict) else None
    if first and first.get("scan") and files.exists(first["scan"]):
        first["state_id"] = report.get("state_key") or first.get("state_id")   # a capture's own state, not "captured"
        joined = {"crawl_name": page["crawl_name"], "url": report.get("entry_url") or first.get("url")}
        add_state(target, old, first, reason=f"the page {page['old']} joined it: {page['clash']}",
                  more={"joined_from": joined})
    kept = PageFiles(target).read(REPORT, {}) or {}
    kept.setdefault("joined_pages", [])
    kept["joined_pages"] = [j for j in kept["joined_pages"] if j.get("crawl_name") != page["crawl_name"]] + [
        {"crawl_name": page["crawl_name"], "url": report.get("entry_url"), "clash": page["clash"]}]
    if report.get("captured"):
        kept["captured_steps"] = [s for s in kept.get("captured_steps") or [] if s.get("name") != page["crawl_name"]] \
            + [{**report["captured"], "name": page["crawl_name"], "state_key": report.get("state_key")}]
    store.write_report(page["folder"], kept)
    archive_page(old, reason=f"joined the page {page['folder']}")
    shutil.rmtree(old, ignore_errors=True)


def restamp(out_dir):
    """
    The names recorded in page_names.json written again where a crawl
    wrote its URL-made ones (a page crawled again rewrites its report;
    a crawl run rewrites site.json). Returns the folders restamped.
    """

    out_dir = Path(out_dir)
    _write_waiting_saves(out_dir)
    store = CrawlStore(out_dir)
    named = (store.read_json(NAMES_FILE, {}) or {}).get("pages") or {}
    reports = {}
    for folder, known in named.items():
        report = store.page(folder).read(REPORT)
        if not isinstance(report, dict):
            continue
        reports[folder] = report
        if report.get("display_name") != known["name"] or report.get("page") != folder:
            report.update(page=folder, display_name=known["name"], crawl_name=known.get("crawl_name"))
            store.write_report(folder, report)
    with _site_lock(out_dir):
        site = store.read_json(SITE)
        if isinstance(site, list):
            changed = False
            for entry in site:
                known = named.get((entry or {}).get("folder")) if isinstance(entry, dict) else None
                if known and (entry.get("display_name") != known["name"] or entry.get("name") != entry["folder"]):
                    entry.update(name=entry["folder"], display_name=known["name"],
                                 crawl_name=entry.get("crawl_name") or known.get("crawl_name"))
                    changed = True
            if changed:
                store.write_json(SITE, site)
    return sorted(reports)


def new_page_name(out_dir, url, title, headings=()):
    """
    (folder, name) for a page added to a crawl output with its title
    known (a scan saved from a browser tab, a page the crawl scanned):
    named as the crawl's pages are, with the crawl's affixes; a name or
    folder another page has gets a word of its URL, title or headings
    (page_headings of its scan: distinct), never a number. The caller
    writes the folder. No word left (NameClash): it is the page of that
    name - that page's folder and name (the folder exists: the caller adds
    no page, it adds the scan to that page as one more state).
    """

    store = CrawlStore(out_dir)
    known = store.read_json(NAMES_FILE, {}) or {}
    affixes = known.get("affixes") or {}      # a title's first part names the page without them too
    base = without_numbers(without_affixes(title, affixes)) or url_name(url)
    names = {str(entry.get("name") or "").lower() for entry in (known.get("pages") or {}).values()
             if isinstance(entry, dict)} - {""}

    def taken(name):
        return store.page_dir(base_folder(base, name)).exists() or name.lower() in names

    try:
        name = distinct(base, taken, clash_hints(url, title, headings or (), affixes))
    except NameClash as no_word:
        # the page whose name its own words made first (it shares them), else the page of the name itself
        for name in [f"{base} {word}" for word in no_word.words] + [base]:
            if store.page_dir(base_folder(base, name)).is_dir():
                return base_folder(base, name), name
        return joined_folder(out_dir, base, base_folder(base, base)), base
    return base_folder(base, name), name


def joined_folder(out_dir, name, folder):
    """The folder of the crawl's page named `name` (page_names.json), else `folder` - the page a page not crawled
    yet joins when no word tells it apart (NameClash)."""

    pages = (CrawlStore(out_dir).read_json(NAMES_FILE, {}) or {}).get("pages") or {}
    return next((found for found, entry in pages.items() if isinstance(entry, dict)
                 and str(entry.get("name") or "").lower() == name.lower()
                 and CrawlStore(out_dir).page_dir(found).is_dir()), folder)


def record_name(out_dir, folder, name, crawl_name=None):
    store = CrawlStore(out_dir)
    with store.locked(NAMES_FILE):
        known = store.read_json(NAMES_FILE, {}) or {}
        known.setdefault("pages", {})[folder] = {"name": name, "crawl_name": crawl_name or folder}
        store.write_json(NAMES_FILE, known)


# ============================================================
# Page type names (the model, after the crawl: TYPE_BATCH types a call)
# ============================================================

def _first_scan(folder):
    """The elements (flattened) of a page's first scan."""

    page = PageFiles(folder)
    states = page.read(STATES, [])
    scan = page.read(states[0]["scan"], {}) if isinstance(states, list) and states \
        and isinstance(states[0], dict) and states[0].get("scan") else {}
    return [flat for flat in (_flat(item) for item in (scan or {}).get("elements") or []) if isinstance(flat, dict)]


def page_controls(folder, flats=None, width=40):
    """
    What the page lets the user do: the headings and controls of its
    first scan outside the header, navigation and footer ("button 'Add
    Item'", "combobox 'Size'"), at most MAX_CONTROLS, in page order.
    flats: the first scan's elements, when read already (_first_scan). width: the most of a name shown.
    """

    found = []
    for flat in _first_scan(folder) if flats is None else flats:
        if not isinstance(flat, dict):
            continue
        role = str(flat.get("role") or "").lower()
        region = str((flat.get("section") or {}).get("role") or "").lower()
        name = str(flat.get("accessibleName") or flat.get("text") or "")
        name = re.sub(r"\s+", " ", re.sub("[\ue000-\uf8ff]", "", name)).strip()     # icon font characters out
        if role in CONTROL_ROLES and region not in SHARED_REGIONS and name:
            line = f"{role} '{name[:width]}'"
            if line not in found:
                found.append(line)
        if len(found) >= MAX_CONTROLS:
            break
    return found


def type_prompt(types, taken=(), clash=None):
    """
    types: [{"pages": [(name, path)], "total", "controls"}] - TYPE_BATCH at
    most. taken: the names other types have (not given again). clash: the
    one name the model gave all these types (they are asked again, to be
    told apart).
    """

    lines = [
        "You name the page types of a web application, for test automation. The crawler grouped pages with",
        "the same kinds of controls into a type. Each type below shows some of its pages (name and URL path),",
        "how many it has and, for most, the headings and controls of one of them outside its header and footer.",
        "",
    ]
    for number, kind in enumerate(types, 1):
        lines.append(f"Type {number} ({kind['total']} page{'s' if kind['total'] != 1 else ''}):")
        lines += [f'  "{name}"  {path}' for name, path in kind["pages"]]
        if kind["controls"]:
            lines.append("  shows: " + "; ".join(kind["controls"]))
    words = word_lists()
    pairs = ", ".join(" and ".join(pair) for pair in words["type_pairs"])
    lines += [
        "",
        f"For each type, answer the kind of page its pages are, 1 to {MAX_TYPE_WORDS} words in Title Case, as a",
        f"tester would call it (for example {', '.join(words['type_examples'])}).",
        "Name the kind, not one page: no record, item, brand or site names, no numbers.",
        "Every type gets a different name: when two types are the same kind of page, name what tells them",
        f"apart as their pages and paths show it (for example {pairs}).",
    ]
    if clash:
        lines.append(f"These types were all named {clash!r}, but they are different types: give each a name "
                     "that tells it apart from the others.")
    if taken:
        lines.append("Other types of this application are named: " + ", ".join(sorted(taken))
                     + ". Do not give these names again.")
    lines.append(f'Answer JSON: {{"names": [...]}} with exactly {len(types)} names, in the order of the types.')
    return private_text("\n".join(lines))


def checked_type_name(answer, app=""):
    """(name, None) when the model's answer is a usable type name, else (None, why)."""

    words = [word for word in str(answer or "").strip().split() if word.lower() != str(app or "").lower()]
    name = " ".join(word[:1].upper() + word[1:] for word in words)
    if not name:
        return None, "no name"
    if len(words) > MAX_TYPE_WORDS:
        return None, f"more than {MAX_TYPE_WORDS} words"
    if len(name) > MAX_TYPE_CHARS:
        return None, f"longer than {MAX_TYPE_CHARS} characters"
    if not TYPE_NAME.match(name):
        return None, "characters other than letters, digits, spaces, & ' / -"
    if re.search(r"\d", name):
        return None, "a number (page names have none)"
    if not without_numbers(name):
        return None, "a record's ID (page names have none)"
    return name, None


def model_running(activity=ACTIVITY):
    """None when the configured backend of the activity (page type / page names) can answer, else why not."""

    import model_backend

    config = model_backend.load_config()
    if model_backend.backend_for(activity, config=config) == model_backend.CLAUDE:
        return None if model_backend.find_claude(config["claude"].get("command") or "") else "Claude Code not found"
    try:
        with urllib.request.urlopen(model_backend.local_api_url("/api/tags", config), timeout=3) as response:
            return None if response.status == 200 else f"Ollama answered {response.status}"
    except OSError as error:
        return f"Ollama not reachable ({error})"


def ask_model(prompt):
    import model_backend
    import model_usage

    result = model_backend.generate(prompt, NAMES_SCHEMA, ACTIVITY)
    model_usage.record(result, "crawler", "page type names")
    names = json.loads(result.get("response") or "{}").get("names")
    return names if isinstance(names, list) else []


def name_types(out_dir, use_model=True, force=False, ask=None, batch_size=TYPE_BATCH, log=print):
    """
    page_types.json named: by code (crawl_scans.page_types) for every
    type, then by the model for each type whose name is the code's
    (force: the model's too), batch_size types a call. The model is told
    the names the other types have; types it still gives one name (or a
    name another type has) are asked once more, together, to be told
    apart; a name that still clashes gets a word (crawl_scans.distinct_name),
    never a number. A type the code named
    that no page has any more is removed. Returns {type: name}.
    """

    import crawl_scans

    out_dir = Path(out_dir)
    crawl_scans.page_types(out_dir, keep=True)
    store = CrawlStore(out_dir)
    types = store.read_json(PAGE_TYPES, {}) or {}
    if not types:
        return {}

    reports = [(folder, report) for folder in store.page_folders()
               for report in [store.page(folder).read(REPORT, {})] if isinstance(report, dict)]
    app = app_prefix(report for _, report in reports)
    members, first = {}, {}
    for folder, report in reports:
        kind = report.get("page_type")
        if not kind:
            continue
        name = report.get("display_name") or words_name(report.get("page"))
        members.setdefault(kind, []).append((name, urlparse(report.get("entry_url") or "").path or "/"))
        if report.get("label") == kind or kind not in first and not report.get("light"):
            first[kind] = (folder, report)      # the page the type was made from: its controls are shown

    seen = _types_seen(types)
    stale = [key for key, entry in types.items() if isinstance(entry, dict) and not members.get(key)
             and _code_named(entry, key, evidence=seen)]
    for key in stale:
        types.pop(key)
    if stale:
        _write_types(out_dir, types, removed=stale)
        log(f"page type names: {len(stale)} types no page has any more removed")
    if not use_model:
        return {key: entry.get("name") for key, entry in types.items()}
    if ask is None:
        why = model_running()
        if why:
            log(f"page type names: by code ({why})")
            return {key: entry.get("name") for key, entry in types.items()}
        ask = ask_model

    todo = [key for key, entry in types.items() if isinstance(entry, dict) and members.get(key)
            and (_code_named(entry, key, evidence=seen) or force and entry.get("name") == entry.get("model_name"))]
    batches = [todo[start:start + batch_size] for start in range(0, len(todo), batch_size)]
    log(f"page type names: asking the model for {len(todo)} of {len(types)} types in {len(batches)} call(s)")
    def shown(key):
        pages = list(dict.fromkeys(members[key]))
        folder, report = first.get(key) or (None, {})
        # A page crawled signed in may show the account's own text: its controls are not sent.
        controls = page_controls(store.page_dir(folder)) if folder and not report.get("identity") else []
        return {"pages": pages[:EXAMPLES], "total": len(pages), "controls": controls}

    for number, batch in enumerate(batches, 1):
        # Names that stay: every type's but this call's and the later calls' (the model renames those).
        later = set(todo[todo.index(batch[0]):])
        taken = {entry.get("name") for key, entry in types.items()
                 if key not in later and isinstance(entry, dict) and entry.get("name")}
        try:
            answer = ask(type_prompt([shown(key) for key in batch], taken))
        except Exception as error:   # the model stopped (not running, a timeout): the code's names stay
            log(f"page type names: the model stopped at call {number} of {len(batches)} ({error}); code names kept")
            break
        if len(answer) != len(batch):
            log(f"  call {number}: {len(answer)} names for {len(batch)} types: the code's names kept for them")
            continue
        given = {}
        for key, said in zip(batch, answer):
            name, why = checked_type_name(said, app)
            if name is None:
                types[key]["model_rejected"] = {"answer": str(said)[:80], "why": why}
                log(f"  {key}: model answer {said!r} rejected ({why}): '{types[key].get('name')}' kept")
            else:
                given[key] = name
        given = told_apart(given, taken, shown, ask, app, log)
        for key, name in given.items():
            # A name that still clashes gets a word, never a number (types given one name share a page resource).
            others = {other.get("name") for other_key, other in types.items() if other_key != key}
            path = urlparse(str(types[key].get("example") or "")).path
            name = crawl_scans.distinct_name(name, others, [crawl_scans.code_type_name(segment, evidence=seen)
                                                            for segment in reversed(path.split("/")) if segment])
            types[key].pop("model_rejected", None)
            types[key].update(name=name, model_name=name)
            log(f"  {key}: {name}")
        _write_types(out_dir, types, removed=stale)
    return {key: entry.get("name") for key, entry in types.items()}


def told_apart(given, taken, shown, ask, app="", log=print):
    """
    given ({type: the model's name}) with the types that share a name, or
    have one another type has, asked once more - each group together, told
    the name they were given and the names taken - to be told apart. A
    group whose answer does not tell them apart keeps the names given.
    """

    groups = {}
    for key, name in given.items():
        groups.setdefault(name.lower(), []).append(key)
    taken_lower = {str(name).lower() for name in taken}
    out = dict(given)
    for name, keys in groups.items():
        if len(keys) < 2 and name not in taken_lower:
            continue
        others = set(taken) | {given[key] for key in given if key not in keys}
        try:
            answer = ask(type_prompt([shown(key) for key in keys], others, clash=given[keys[0]]))
        except Exception as error:
            log(f"  {', '.join(keys)}: asked again to tell them apart, the model stopped ({error})")
            continue
        names = [checked_type_name(said, app)[0] for said in answer] if len(answer) == len(keys) else []
        lower = [n.lower() for n in names if n]
        if len(lower) != len(keys) or len(set(lower)) != len(keys) or set(lower) & {o.lower() for o in others}:
            log(f"  {', '.join(keys)}: asked again, still not told apart: a word added")
            continue
        out.update(zip(keys, names))
    return out


# ============================================================
# Page names (the model, after the crawl: PAGE_BATCH pages a call)
# ============================================================

def site_title(title, affixes):
    """A title without the part the whole site shares ('Blue Desk Lamp | Example' -> 'Blue Desk Lamp'); its other parts kept."""

    parts = title_parts(title)
    if len(parts) > 1 and (affixes or {}).get("suffix") == parts[-1].lower():
        parts = parts[:-1]
    if len(parts) > 1 and (affixes or {}).get("prefix") == parts[0].lower():
        parts = parts[1:]
    return " | ".join(parts)


def pages_to_ask(out_dir, plan):
    """
    The planned pages the model names: [{"folder", "title", "path",
    "controls"}]. Not asked: a page crawled with its popups kept or
    reached through a flow (named after its page), a journey's checkpoint
    (named after the journey in the config), a page that failed (its URL
    names it). controls: for a page whose title does not name it (weak),
    unless it was crawled signed in (an identity: its account's own text).
    """

    out_dir = Path(out_dir)
    pages = {page["folder"]: page for page in pages_of(out_dir)}
    asked = []
    seen = segments_seen(page["url"] for page in pages.values())
    for entry in plan["pages"]:
        page = pages.get(entry["old"])
        if not page or page["variant"] or page["journey"] or not page["report"].get("finished"):
            continue
        if entry.get("kept"):
            continue            # the name an earlier crawl gave it (remembered_name)
        # A page crawled signed in may show the account's own text: its controls are not sent.
        show = entry["weak"] and not page["report"].get("identity")
        asked.append({"folder": entry["old"], "title": site_title(page["title"], plan["affixes"]),
                      "path": "/" + "/".join(path_segments(page["url"], evidence=seen)) + plain_query(page["url"]),
                      "controls": page_controls(CrawlStore(out_dir).page_dir(entry["old"]))[:WEAK_CONTROLS]
                      if show else []})
    return asked


def plain_query(url):
    """
    The URL's query as the model sees it: only parts whose name and value
    are plain words ("?form=register"), MAX_QUERY_PARTS at most; an email,
    id, token, number or anything long is left out. "" when none is left.
    """

    parts = [f"{name}={value}" if value else name
             for name, value in parse_qsl(urlparse(url).query, keep_blank_values=True)
             if QUERY_NAME.match(name) and (not value or QUERY_WORDS.match(value))]
    return "?" + "&".join(parts[:MAX_QUERY_PARTS]) if parts else ""


def page_prompt(batch):
    lines = [
        "You name the pages of a web application for a test automation page map.",
        "Each line: the page's number, its browser title (without the part the whole site shares) and its URL",
        "path (with its query's plain words); a page whose title does not say what it is also shows what it has",
        "outside its header and footer.",
        "",
    ]
    for number, page in enumerate(batch, 1):
        lines.append(f'{number}. "{page["title"]}"  {page["path"]}')
        if page["controls"]:
            lines.append("   shows: " + "; ".join(page["controls"]))
    lines += [
        "",
        f"Give each page a short name, 1 to {MAX_PAGE_WORDS - 2} words in Title Case, that a tester would call it:",
        "what the page is, from its title; when the title does not say (a title many pages share, a placeholder),",
        "from its URL path and what it shows. Pages that share a title get names that tell them apart.",
        "When the title and the URL disagree (the home page's title on another path, a title many pages",
        "share), the URL says what the page is. A name is one kind of page, never two joined (not",
        "'Login Home Page': the URL's Login, or its query's form=register, names it).",
        "Keep item and article names as the title has them; no quotes, no numbers in front.",
        f'Answer JSON: {{"names": [...]}} with exactly {len(batch)} names, in the order of the numbers.',
    ]
    return private_text("\n".join(lines))


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
LONG_NUMBER_RE = re.compile(r"\d{5,}")


def private_text(text):
    """
    What is sent to a model about pages, without what may be private: e-mail addresses, long numbers (an
    account, an order, a customer id: 5 digits or more) and the application's known secret values. Page titles
    in enterprise applications often carry a customer's or a record's name and number.
    """

    import secret_values
    text = secret_values.redact_text(text)
    text = EMAIL_RE.sub("<email>", text)
    return LONG_NUMBER_RE.sub("<number>", text)


def checked_page_name(answer):
    """(name, None) when the model's name for a page is usable, else (None, why)."""

    name = re.sub(r"\s+", " ", str(answer or "")).strip().strip('"\'')
    if not re.search(r"[A-Za-z0-9]", name):
        return None, "no name"
    if len(name.split()) > MAX_PAGE_WORDS:
        return None, f"more than {MAX_PAGE_WORDS} words"
    if len(name) > MAX_PAGE_CHARS:
        return None, f"longer than {MAX_PAGE_CHARS} characters"
    if re.search(r"[\x00-\x1f<>{}\[\]\\]", name):
        return None, "characters a page name has no use for"
    if re.search(r"\d", name):
        return None, "a number (page names have none)"
    if not without_numbers(name):
        return None, "a record's ID (page names have none)"
    return name, None


def ask_page_names(prompt):
    import model_backend
    import model_usage

    result = model_backend.generate(prompt, NAMES_SCHEMA, PAGE_ACTIVITY)
    model_usage.record(result, "crawler", "page names")
    names = json.loads(result.get("response") or "{}").get("names")
    return names if isinstance(names, list) else []


def model_page_names(out_dir, plan, ask=None, batch_size=PAGE_BATCH, log=print):
    """
    {folder: name} for the planned pages, by the model (model_config.json
    activity "page_names"), batch_size pages a call. A batch whose answer
    does not have one name per page keeps the code's names; so does a page
    whose name fails checked_page_name. The model stopping (not running, a
    timeout) keeps the code's names for the pages not asked yet.
    """

    asked = pages_to_ask(out_dir, plan)
    if not asked:
        return {}
    if ask is None:
        why = model_running(PAGE_ACTIVITY)
        if why:
            log(f"page names: by code ({why})")
            return {}
        ask = ask_page_names
    batches = [asked[start:start + batch_size] for start in range(0, len(asked), batch_size)]
    log(f"page names: asking the model for {len(asked)} pages in {len(batches)} call(s) of up to {batch_size}")
    names = {}
    for number, batch in enumerate(batches, 1):
        try:
            answer = ask(page_prompt(batch))
        except Exception as error:   # the model stopped: the code's names stay for the rest
            log(f"page names: the model stopped at call {number} of {len(batches)} ({error}); code names kept")
            break
        if len(answer) != len(batch):
            log(f"  call {number}: {len(answer)} names for {len(batch)} pages: the code's names kept for them")
            continue
        rejected = 0
        for page, given in zip(batch, answer):
            name, _ = checked_page_name(given)
            if name:
                names[page["folder"]] = name
            else:
                rejected += 1
        log(f"  [{number}/{len(batches)}] {len(batch) - rejected} names"
            + (f", {rejected} rejected (code names kept)" if rejected else ""))
    return names


# ============================================================
# After a crawl
# ============================================================

def name_crawl(out_dir, config=None, only=None, log=print, again=False):
    """
    What crawler.py runs when a crawl ends: names restamped where the
    crawl wrote URL-made ones; new pages (only: these folders) named after
    their titles by code, then by the model when configured (page_names
    "names": "model"), their folders renamed; then the page types named.
    again (--force): the pages and types the model or the code named are
    named again; a person's names stay.
    """

    chosen = settings(config)
    out_dir = Path(out_dir)
    if not CrawlStore(out_dir).exists(SITE) and not CrawlStore(out_dir).page_folders():
        return []
    restamp(out_dir)
    renamed = []
    if chosen.get("folders", True):
        popups = popup_folders_plan(out_dir)
        if popups:
            apply_names(out_dir, {"affixes": (CrawlStore(out_dir).read_json(NAMES_FILE, {}) or {}).get("affixes") or [],
                                  "app": None, "pages": popups}, log=log)
        app = _slug((config or {}).get("app"), "app") if (config or {}).get("app") else None
        plan = plan_names(out_dir, only=only, app=app, again=again)
        if chosen.get("names", "model") == "model" and plan["pages"]:
            given = model_page_names(out_dir, plan, log=log)
            if given:
                plan = plan_names(out_dir, only=only, app=app, names=given, again=again)
        renamed = apply_names(out_dir, plan, log=log)
    name_types(out_dir, use_model=chosen.get("type_names", "model") == "model", force=again, log=log)
    return renamed


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Name a crawl output's page folders and page types.")
    parser.add_argument("crawl", type=Path, help="a crawl output folder (crawler.py --out)")
    parser.add_argument("--config", help="its crawl config (agent/crawl_configs/*.json): its app and page_names")
    parser.add_argument("--dry-run", action="store_true", help="print the new folder names; change nothing")
    parser.add_argument("--no-model", action="store_true", help="page and page type names by code only")
    parser.add_argument("--prompt", action="store_true",
                        help="print the first model call's prompt and how many calls naming would make; change nothing")
    parser.add_argument("--types-only", action="store_true", help="name the page types only")
    parser.add_argument("--force", action="store_true",
                        help="the pages and types the model or the code named are named again (a person's stay)")
    args = parser.parse_args(argv)

    config = _read(args.config, {}) if args.config else {}
    if not args.crawl.is_dir():
        parser.error(f"no crawl output at {args.crawl}")
    if args.types_only:
        name_types(args.crawl, use_model=not args.no_model, force=args.force)
        return 0
    if args.prompt:
        plan = plan_names(args.crawl, app=_slug(config["app"]) if config.get("app") else None, again=args.force)
        asked = pages_to_ask(args.crawl, plan)
        calls = -(-len(asked) // PAGE_BATCH)
        print(page_prompt(asked[:PAGE_BATCH]) if asked else "(no page to name)")
        print(f"\n{len(asked)} of {len(plan['pages'])} pages would be asked, in {calls} call(s) of up to "
              f"{PAGE_BATCH} (activity '{PAGE_ACTIVITY}'); nothing sent, nothing changed")
        return 0
    if args.dry_run:
        plan = plan_names(args.crawl, app=_slug(config["app"]) if config.get("app") else None, again=args.force)
        moving = [page for page in plan["pages"] if page["old"] != page["folder"]]
        print(f"site title parts: {plan['affixes']}; label prefix: {plan['app'] or '(none)'}")
        for page in plan["pages"]:
            print(f"  {page['old']}  ->  {page['folder']}   \"{page['name']}\""
                  + (f"   ({page['clash']})" if page.get("clash") else ""))
        print(f"{len(moving)} of {len(plan['pages'])} folders would be renamed (dry run: nothing changed)")
        return 0
    if config:
        config = {**config, "page_names": {**settings(config),
                                           **({"names": "code", "type_names": "code"} if args.no_model else {})}}
    else:
        config = {"page_names": {"names": "code" if args.no_model else "model",
                                 "type_names": "code" if args.no_model else "model"}}
    name_crawl(args.crawl, config, again=args.force)
    print("Tests built before the rename name the old pages: build them again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
