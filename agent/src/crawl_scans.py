"""
Crawl scans: a test's scans chosen from a crawler output folder by
following the test's steps through the crawl's state graph - no "page"
fields needed in the test case, no model.

A crawl output folder (crawler.py --out) holds one folder per crawled
page: crawl_report.json, states.json, transitions.json and
scans/<n>.scan.json (one scan per page state). The folder given may be
the crawl output itself or hold crawl outputs one level down.

Route (select_for_test), step by step from the application's entry page
(the URL in the test's objective / steps, else the crawl's first page):

    Open                    the entry page: of the pages crawled at the
                            entry URL, the first one showing the next
                            step's evidence (its first state)
    no target               (a page-load wait, a key press) stays; so does
                            a Read step (it reads where the test is)
    otherwise, the step's evidence - its quoted text, else its value
    (Select / Verify), else its target words - decides where it runs:
      1. a transition the crawl performed from the current state on an
         element showing the evidence (a click, a selected option):
         the state it led to (the scan after the step; for an action
         that changed only content - a currency, a count - the scan the
         crawl kept after it)
      1b. the element is read-only / disabled here: a state where the
         crawl performed the action on it elsewhere on this page (or on
         another crawl of its URL) and it opened (a search box that
         becomes editable when clicked)
      2. the current state shows the evidence: stay; a Click on a link
         to a crawled page then goes to that page
      3. else the nearest state showing it: one reached from the
         current state, another state of the same page (from its
         first state), another crawl of the page the test is on (a
         journey's checkpoint at its URL: a checkout with an item in
         the bag), a page linked from the current state (or, before
         the first step, an entry page), any crawled state; a Click on a
         link there goes on to the page it opens - one not crawled (a
         product of a listing): the page a look-alike link of the same
         list opens stands in for it
    Each move adds the states on the way (the crawl's own path), so the
    scans are in the order the test sees them - the page-state timeline
    the locator agent relies on.

A step whose evidence is in no crawled state is reported (the locator
agent will not find it either: crawl the page / state it needs).

What each state shows comes from the crawl's application index
(app_index.py: the crawler keeps <crawl output>/app_index.sqlite; a
build reads it into memory and brings it up to date there when pages
changed, never writing into the crawl - NEW-191) instead of parsing every scan:
it names the states that can show a step's words, and only those are
checked - exactly as without it, so the route is the same, only faster.
QE_APP_INDEX=0 reads the scans themselves.

Test data (test_data.py): a step with a data value (a product, a size)
needs a state showing that value, else - the value need not have been
crawled - one showing an item of its kind (a product tile, a size
button); that item is bound as the step's example. A quoted value no
step rule decided is data when the crawl shows it as one of several
similar items in the page content, else a label. A Type step's quoted
text is what it types, not evidence of its element.

Usage (prints the route and the scans):
    python agent\\src\\crawl_scans.py <crawl output folder> <test_case.json>
"""

import argparse
import contextlib
import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

import dom_pruner
import framework_index
import page_names
from page_types import DEFAULT_SIMILARITY
import type_corrections
from record_ids import segments_seen, without_id_letters

from crawl_store import (PAGE_TYPES, PAGE_TYPES_CACHE, REPORT, SCANS, SCREENSHOTS, SITE, STATES, TRANSITIONS,
                         CrawlStore, PageFiles, is_page, scan_name, shot_name)
from page_identity import ROUTE_PAGE, page_parts
from app_index import ITEM_ROLES, ITEM_TAGS, live_records, open_index, page_record, release, scan_records

from locator_agent import (
    DIALOG_ROLES,
    ELEMENT_KIND_WORDS,
    ENTERED_VALUE_ACTIONS,
    LOAD_WORDS,
    NO_ELEMENT_ACTIONS,
    PAGE_KIND_WORDS,
    READ_ACTIONS,
    TARGET_NOISE_WORDS,
    VISIBILITY_WORDS,
    classify_action,
    extract_entered_value,
    field_labels,
    mask_numbers,
    names_popup,
    read_target,
)
from qe_common import (
    STATEMENT_WORDS,
    extract_expected_value,
    extract_quoted_phrases,
    extract_target,
    extract_test_steps,
    custom_control,
    is_clickable,
    meaningful_tokens,
    normalize_text,
    read_reference,
    tokenize_text,
)
from test_case_format import normalize_test_case
from test_data import (
    canonical_kind,
    is_chrome,
    load_config,
    matches_kind,
    settle,
    text_decisions,
    unmarked_test_case,
)


# ============================================================
# Configuration
# ============================================================

# Share of a step's target words an element must show.
MIN_TARGET_COVERAGE = 0.6

# An element (or a crawled action) is bound to a step only when its
# wording has at most this many words beyond the step's.
MAX_EXTRA_WORDS = 3

# Transitions in which the crawl performed the action.
PERFORMED = ("ok", "restyled")

# Actions that act on an element and may lead to another state.
ACTING_ACTIONS = {"CLICK", "SELECT", "CHECK", "UNCHECK", "INPUT", "HOVER", "PRESS"}

# Actions with no element of their own (the catalog's: Open, Go back, a wait of a time ...).
NO_TARGET_ACTIONS = NO_ELEMENT_ACTIONS

# How a step is found on a crawled page that nothing on the route leads
# to (no link or action of the state the test is in): the test cannot get
# there, so the step is a gap in the crawl, not a place to move the route.
UNREACHED = "other crawled page"
# A step no reached state shows, placed in a crawled state a model picked
# (select_for_test chooser) among those showing its element (gap_options).
GAP_CHOSEN = "chosen for a gap"
MAX_ELEMENT_TRIES = 4          # elements the route's check may reject for one step before leaving it to Find elements
# Linked pages at different URLs showing a step as closely (_next_state
# Tie): the chooser picks one, else the code's first is taken.
TIE_CHOSEN = "chosen among tied pages"
GAP_OPTIONS = 5                # crawled states offered for one gap
GAP_CONTEXT = 3                # steps before it shown with it
MAX_SHOWN = 80                 # characters of an element's words in an option

# A page a discovery run captured where a test's step failed
# (orchestrator.py --discover, run_capture.py): a page folder of the crawl,
# "captured-<page name>" (named as the crawler names its pages: no numbers,
# NEW-105; its key "captured-<test>-<step>" kept as its crawl_name), whose
# crawl report says for which step text it was captured and after which
# state ("captured": {"text", "after"}). The route places that step there
# when it comes from that state and the page shows it; the page is a linked
# page of that state for the later steps.
CAPTURED_PREFIX = "captured-"
CAPTURED = "captured in a run"


def captured_key(test, label):
    """The key a test's step's capture is saved and found again by (save_captured): captured-<test>-<step>."""

    return (f"{CAPTURED_PREFIX}{re.sub(r'[^a-z0-9]+', '-', str(test).lower()).strip('-')}-"
            f"{re.sub(r'[^0-9a-z]+', '-', str(label))}")

URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", flags=re.IGNORECASE)

# Tags / roles of items a data step can act on (a tile's link, a size button).

# Words that say nothing about which element a step means.
# The application index (app_index.py) answers what states show.
INDEX_SWITCH = "QE_APP_INDEX"

FILLER_WORDS = TARGET_NOISE_WORDS | ELEMENT_KIND_WORDS | STATEMENT_WORDS | {
    "button", "overlay", "displayed", "changes", "change", "next", "below", "above",
}


# ============================================================
# The crawl
# ============================================================

def is_crawl_output(folder):
    """True when the folder holds crawled pages (here or one level down)."""

    return bool(crawl_roots(folder))


def crawl_roots(folder):
    """Crawl output folders: the folder itself, or its sub-folders that are one."""

    folder = Path(folder)
    if not folder.is_dir():
        return []
    if any(child.is_dir() and is_page(child) for child in folder.iterdir()):
        return [folder]
    return [child for child in sorted(folder.iterdir())
            if child.is_dir() and any(is_page(grand) for grand in child.iterdir() if grand.is_dir())]


def page_url(url):
    """A URL as a page: (host, path), no query / fragment / trailing slash, lower case (page_identity.ROUTE_PAGE).
    A pair, not the text identity: a scheme-less 'host/path' stays apart from 'http://host/path'."""

    parts = page_parts(url, ROUTE_PAGE)
    return parts.host, parts.path


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _site_order(root):
    """Page folder names in the order the site crawl took them (site.json), when there is one."""

    store = CrawlStore(root)
    if not store.exists(SITE):
        return []
    return [entry["folder"] for entry in store.load_json(SITE) if entry.get("folder")]


def load_crawl(folder):
    """
    The crawled pages: [{"name", "folder", "label", "entry_url", "states",
    "transitions"}], each state {"state_id", "n", "url", "scan" (path),
    "depth", "reached_by", "parent"}; pages in crawl order.
    """

    pages = []
    for root in crawl_roots(folder):
        index = open_index(root) if os.environ.get(INDEX_SWITCH, "1") != "0" else None
        order = _site_order(root)
        store = CrawlStore(root)
        folders = [store.page_dir(name) for name in order if store.page(name).exists(REPORT)]
        folders += [child for child in sorted(root.iterdir())
                    if child.is_dir() and is_page(child) and child not in folders]
        for page_folder in folders:
            current = index is not None and index.is_current(page_folder)
            page = _load_page(page_folder, index if current else None)
            if page is not None:
                page["crawl"] = str(root)
                if current:
                    for state in page["states"]:
                        state["index"] = index
                pages.append(page)
    return pages


class _Page(dict):
    """A page record whose transitions are read when the route first needs them (from the index)."""

    def __missing__(self, key):
        if key == "transitions" and "_transitions" in self:
            self["transitions"] = self.pop("_transitions")()
            return self["transitions"]
        raise KeyError(key)


def _load_page(folder, index=None):
    """The page record (app_index.page_record): from the index when it is current, else from the files."""

    stored = index.page(folder.name) if index is not None else None
    if stored is not None:
        record, transitions = stored
        page = _Page(record, _transitions=transitions)
    else:
        loaded = page_record(folder)
        if loaded is None:
            return None
        record, transitions = loaded
        page = _Page(record, transitions=transitions)
    for state in page["states"]:
        state["scan"] = PageFiles(folder).path(state["scan"])
    page.update(name=folder.name, folder=folder)
    return page


# ------------------------------------------------------------
# What a state shows
# ------------------------------------------------------------

_texts = {}


def state_texts(state):
    """Normalized texts of a state's elements (name, text, value, placeholder ...), read once."""

    key = str(state["scan"])
    if key not in _texts:
        texts = state["index"].elements(state["scan"], state.get("url")) if state.get("index") else None
        if texts is None:
            try:
                elements = _read(state["scan"]).get("elements", [])
            except (OSError, ValueError):
                elements = []
            # The same records the index keeps (app_index.scan_records).
            texts = live_records(json.loads(json.dumps(scan_records(elements))), state.get("url"))
        _texts[key] = texts
    return _texts[key]


# ============================================================
# Steps
# ============================================================

def step_evidence(step, data=None, config=None):
    """
    What a step's element must show: {"action", "quoted", "value",
    "target", "data"} - quoted phrases, the Select / Verify value, the
    target's words; data (a decision of test_data.py): {"value", "kind"}
    of the step's data value, which then is no quoted phrase. None when
    the step needs no element (open, a page-load wait).
    """

    description = step.get("description", "")
    action = classify_action(step.get("action"), description)
    if action in NO_TARGET_ACTIONS:
        return {"action": action}
    # Read: where the test is; what it reads is often named by meaning,
    # not by on-screen text ("the price": $36.00), so its words only move
    # the route when they are on a state ("Order Number: 2500022733" on
    # the page a Place Order opened, which the crawl has no transition to).
    read = action in READ_ACTIONS
    reference = read_reference(description)
    if reference:
        # A value read in an earlier step is not on the page in the crawl.
        description = description.replace(reference["phrase"], " ")
    words = set(tokenize_text(description))
    page_words = words & PAGE_KIND_WORDS
    quoted = [normalize_text(phrase) for phrase in extract_quoted_phrases(description)]
    if action in ("WAIT", "VERIFY") and page_words and words & LOAD_WORDS and not quoted:
        return None   # "Wait for the Home page to load": the page itself
    value = normalize_text(extract_expected_value(description, action)) if action in ("SELECT", "VERIFY") else ""
    if set(tokenize_text(value)) <= set(VISIBILITY_WORDS) | LOAD_WORDS:
        value = ""   # "... is displayed": how it shows, not a value
    entered = set()
    if action in ENTERED_VALUE_ACTIONS:
        # Typed text is not on the element: "Type "Desk Lamp" in the search";
        # a quoted label naming the field is (Type 7219 in the "Pin" field) -
        # read as Find elements reads it (locator_agent.quoted_parts).
        labels = [normalize_text(label) for label in field_labels(description)]
        typed = [phrase for phrase in quoted if phrase not in labels]
        entered = {token for phrase in typed for token in tokenize_text(phrase)}
        entered |= set(tokenize_text(extract_entered_value(description, action, {})))
        quoted = labels
    evidence_data = None
    if data and action not in ENTERED_VALUE_ACTIONS and action not in ("SELECT", "VERIFY"):
        evidence_data = {"value": normalize_text(data["value"]), "kind": data.get("kind"), "config": config}
        quoted = [phrase for phrase in quoted if phrase != evidence_data["value"]]
        entered |= set(tokenize_text(data["value"]))
        if data.get("kind") and config:
            entered |= config["kinds"].get(canonical_kind(data["kind"]), {}).get("step_words", set())
    target = meaningful_tokens(extract_target(description, action)) - FILLER_WORDS - set(tokenize_text(value)) - entered
    if read:
        # The words naming what is read, as the locator takes them (read_target): no action word.
        target, _ = read_target({**step, "description": description, "action": step.get("action") or "Read"})
        quoted = [phrase for phrase in quoted if set(tokenize_text(phrase)) <= target]
    if not quoted and not value and not target and not evidence_data:
        return None
    return {"action": action, "quoted": quoted, "value": value, "target": target, "data": evidence_data,
            **({"read": True} if read else {})}


def _element_matches(item, evidence):
    if evidence["value"] and not set(tokenize_text(evidence["value"])) <= item["tokens"]:
        return False
    if evidence["target"] and not evidence["value"] and not evidence["quoted"]:
        shown = len(evidence["target"] & item["tokens"]) / len(evidence["target"])
        return shown >= MIN_TARGET_COVERAGE
    return True


def shows(state, evidence):
    """
    The state's elements showing the step's evidence (_shows), less those
    the route's element check rejected for this step (evidence
    "rejected": {(scan, key)}).
    """

    items = _shows(state, evidence)
    rejected = evidence.get("rejected")
    if rejected:
        items = [item for item in items if (str(state["scan"]), item["key"]) not in rejected]
    if evidence.get("popup"):
        items = [item for item in items if in_dialog_record(item)]
    return items


def in_dialog_record(item):
    """Whether an element record sits in a dialog (its section's role)."""

    return str(((item.get("element") or {}).get("section") or {}).get("role") or "").lower() in DIALOG_ROLES


def popup_evidence(graph, step, evidence):
    """
    A step whose place names a popup ("in the confirmation dialog") is placed where its element is in a dialog,
    when some crawled state shows it there: the page behind the dialog shows the same words (the form button
    the dialog confirms). Without such a state (a popup the page does not mark as a dialog) nothing changes.
    """

    if not names_popup(step):
        return evidence
    if any(in_dialog_record(item) for page in graph.pages for state in page["states"] for item in _shows(state, evidence)):
        return {**evidence, "popup": True}
    return evidence


def _shows(state, evidence):
    """The state's elements showing the step's evidence (all quoted phrases on the state, the value / target on one)."""

    index = state.get("index")
    if index is not None:
        # Only a state the index names can show it (app_index.may_show).
        possible = index.may_show(evidence)
        if possible is not None and index.key(state["scan"]) not in possible:
            return []
    texts = state_texts(state)
    if evidence.get("data"):
        return data_items(texts, evidence)
    if not evidence["quoted"]:
        matched = [item for item in texts if _element_matches(item, evidence)]
    elif not all(any(phrase in item["text"] for item in texts) for phrase in evidence["quoted"]):
        return []
    else:
        matched = [item for item in texts if any(phrase in item["text"] for phrase in evidence["quoted"])]
    # Closest wording first: all the step's words before most of them,
    # then "Lamps" before "Lamps for the Desk"; of two as close, the
    # one a published keyword acts on (framework_index).
    wanted = evidence["target"] | set(tokenize_text(evidence["value"])) | {
        token for phrase in evidence["quoted"] for token in tokenize_text(phrase)}
    published = framework_index.load_index()
    return sorted(matched, key=lambda item: (_missing_words(item, evidence), len(item["tokens"] - wanted),
                                             not framework_index.is_published(state["scan"], item["key"], published)))


def data_items(texts, evidence):
    """
    For a data step: the elements showing its value; else (the value was
    not crawled) the items of its kind - similar items in the page
    content whose classes / ids name the kind - the first one being the
    step's example. Quoted labels of the step must be on the state too.
    """

    data = evidence["data"]
    config = data.get("config")
    if evidence["quoted"] and not all(any(phrase in item["text"] for item in texts) for phrase in evidence["quoted"]):
        return []
    of_kind = [item for item in texts
               if data.get("kind") and config is not None and item["similar"] >= 2 and _is_item(item)
               and item["name"] and matches_kind(item["words"], data["kind"], config)
               and not is_chrome(item["element"], config)]
    # The value as whole words ("1 k", not inside "21 kids"); of its kind
    # first when the step names one.
    whole = re.compile(r"(?<![a-z0-9])" + re.escape(data["value"]) + r"(?![a-z0-9])") if data["value"] else None
    exact = [item for item in texts if whole is not None and whole.search(item["text"])]
    if data.get("kind"):
        # Of its kind first; else the value itself where it shows whole
        # (an address suggestion the page built of plain divs).
        exact = [item for item in exact if item in of_kind] or [item for item in exact if item["text"] == data["value"]]
    if exact:
        return sorted(exact, key=lambda item: (item["name"] != data["value"], len(item["tokens"])))
    if not data.get("kind"):
        # A value with numbers no state shows ("Send $15,000.00"): the control worded the same with other
        # numbers ("Send $100.00") stands for it; the generated keyword puts the value in its place.
        alike = [item for item in texts if worded_alike(item, data["value"]) and _is_item(item)]
        if alike:
            return alike
    # The largest list of the kind first (the product grid, not a single teaser).
    return sorted(of_kind, key=lambda item: -item["similar"])


def worded_alike(item, value):
    """Whether an element's name is a value with numbers worded the same with other numbers."""

    value = normalize_text(value or "")
    return bool(item.get("name") and any(ch.isdigit() for ch in value)
                and mask_numbers(item["name"]) == mask_numbers(value))


def _is_item(item):
    return item["tag"] in ITEM_TAGS or item["role"] in ITEM_ROLES


def crawl_decision(item, config):
    """Data or label for a quoted value the step rules left open, from the crawled element showing it."""

    if item["similar"] >= config["min_repeated_items"] and _is_item(item) and not is_chrome(item["element"], config):
        return True, f"the crawl shows it as one of {item['similar']} similar items"
    if item["similar"] > 1 and is_chrome(item["element"], config):
        return False, f"the crawl shows it in site navigation ({item['similar']} similar links): a label"
    return False, "the crawl shows it as a single element: a label"


def _action_item(transition):
    action = transition.get("action") or {}
    name = normalize_text(" ".join(str(part) for part in (action.get("name"), action.get("value")) if part))
    return {"text": name, "tokens": set(tokenize_text(name))}


def _action_matches(transition, evidence):
    item = _action_item(transition)
    name = item["text"]
    if not name:
        return False
    if evidence.get("data"):
        # Only an action the crawl performed on this very value.
        return bool(evidence["data"]["value"]) and evidence["data"]["value"] == name
    if evidence["quoted"]:
        return any(phrase in name for phrase in evidence["quoted"])
    if evidence["value"]:
        return set(tokenize_text(evidence["value"])) <= item["tokens"]
    return _element_matches(item, evidence)


# ============================================================
# Route
# ============================================================

class Graph:
    """The crawled pages with lookups by state and by URL."""

    def __init__(self, pages, identity=None):
        # A test with no user type uses the pages crawled with none; one
        # with a user type its pages first, then the pages crawled with none.
        self.identity = identity
        self.pages = [page for page in pages if page.get("identity") in (None, identity)]
        if identity is not None:
            self.pages.sort(key=lambda page: page.get("identity") != identity)
        pages = self.pages
        self.home = None   # the crawl the test's route started in: its pages come first
        # Pages discovery runs captured: {name: [{"text", "after": {"page", "state_id"} or None}]}, a step each.
        self.captured = {}
        for page in pages:
            if page["name"].startswith(CAPTURED_PREFIX) and page.get("folder") is not None:
                try:
                    self.captured[page["name"]] = captured_steps(PageFiles(Path(page["folder"])).load(REPORT))
                except (OSError, ValueError, AttributeError):
                    pass
        self.by_state = {}
        self.by_url = {}
        for page in pages:
            for state in page["states"]:
                self.by_state[(page["name"], state["state_id"])] = state
            # Found by the URL asked for, by the one it redirected to, and by
            # where its first state is (a journey's checkpoint or a flow is
            # asked for at the start URL and reached by steps: the checkout).
            first = page["states"][0].get("url") if page["states"] else None
            if page["name"].startswith(CAPTURED_PREFIX):
                continue        # a moment of a test's run, not its URL's page: reached as captured only
            for url in dict.fromkeys(filter(None, (page["entry_url"], page.get("landed"), first))):
                self.by_url.setdefault(page_url(url), []).append(page)

    def state_of_scan(self, scan):
        """The state whose scan this is, or None (the scan kept after an action)."""

        if not hasattr(self, "_by_scan"):
            self._by_scan = {str(state["scan"]): state for page in self.pages for state in page["states"]}
        return self._by_scan.get(str(scan))

    def root(self, page):
        return page["states"][0]

    def state(self, page, state_id):
        return self.by_state.get((page["name"], state_id))

    def chain(self, page, state):
        """The states from the page's first state to `state`, in order."""

        chain, seen = [], set()
        while state is not None and state["state_id"] not in seen:
            seen.add(state["state_id"])
            chain.append(state)
            state = self.state(page, state["parent"]) if state.get("parent") else None
        return list(reversed(chain))

    def descendants(self, page, state):
        """States reached from `state` (breadth first), each with the chain after `state`."""

        children = {}
        for other in page["states"]:
            if other.get("parent"):
                children.setdefault(other["parent"], []).append(other)
        found, queue = [], [(state, [])]
        seen = {state["state_id"]}
        while queue:
            current, chain = queue.pop(0)
            for child in children.get(current["state_id"], []):
                if child["state_id"] not in seen:
                    seen.add(child["state_id"])
                    found.append((child, chain + [child]))
                    queue.append((child, chain + [child]))
        return found

    def at(self, url, near=None):
        """
        The crawled pages at a URL (several crawls may cover a page):
        those of the crawl the route started in first, then `near`'s;
        within a crawl, pages crawled in full before scan-only ones (a
        page like another, a flow's end), and pages crawled at the URL
        before pages that only redirected to it (a login wall), reached
        it by steps (a journey's checkpoint) or were asked for there and
        sent elsewhere (a checkout without a cart: the empty cart).
        """

        wanted = page_url(url)

        def elsewhere(other):
            landed = other.get("landed")
            return page_url(other["entry_url"]) != wanted or bool(landed and page_url(landed) != wanted)

        pages = self.by_url.get(wanted, [])
        return sorted(pages, key=lambda other: (other.get("identity") != self.identity,
                                               other["crawl"] != self.home,
                                               near is not None and other["crawl"] != near["crawl"],
                                               other.get("light", False),
                                               elsewhere(other)))

    def same_url(self, page):
        """The other pages crawled at this page's URL (one keeps its popups), in `at` order."""

        return [other for other in self.at(page["entry_url"], page)
                if other is not page and page_url(other["entry_url"]) == page_url(page["entry_url"])]

    def captured_for(self, text, current):
        """The page a discovery run captured for a step of this text coming from `current` ((page, state)), or None."""

        after = {"page": current[0]["name"], "state_id": current[1]["state_id"]} if current else None
        wanted = _step_words(text)
        for page in self.pages:
            if any(info.get("after") == after and _step_words(info.get("text")) == wanted
                   for info in self.captured.get(page["name"]) or ()):
                return page
        return None

    def linked_pages(self, page, state):
        """
        Crawled pages the state links to (its links, and actions that left
        the page), in page order; then the pages discovery runs captured
        after it.
        """

        urls = []
        for transition in page["transitions"]:
            effects = transition.get("effects") or {}
            if transition.get("from_state") == state["state_id"] and effects.get("url") and (
                    transition.get("status") == "link" or effects.get("left_page")):
                urls.append(effects["url"])
        pages = []
        for url in urls:
            for linked in self.at(url, page):
                if linked is not page and linked not in pages:
                    pages.append(linked)
        after = {"page": page["name"], "state_id": state["state_id"]}
        pages += [other for other in self.pages if other not in pages
                  and any(info.get("after") == after for info in self.captured.get(other["name"]) or ())]
        return pages


def _step_words(text):
    """A step's text compared: test data markers, case and spacing aside."""

    return " ".join(re.sub(r"\|\|", " ", str(text or "")).lower().split())


def captured_steps(report):
    """The steps a captured page is the page of: its "captured" step, then the steps that joined it."""

    first = (report or {}).get("captured")
    steps = [first] if isinstance(first, dict) else []
    return steps + [step for step in (report or {}).get("captured_steps") or [] if isinstance(step, dict)]


def _captured_state(folder, report):
    """A captured page's state identity (crawler.state_id of its scan, with its crawl's words): kept in its report,
    else read."""

    if report.get("state_key"):
        return report["state_key"]
    import crawler      # here, not at the top: crawler.py is large and needs no route code
    try:
        return crawler.state_id(PageFiles(Path(folder)).load(scan_name(1)), words=_crawl_words_of(folder))
    except (OSError, ValueError, AttributeError):
        return None


def _captured_pages(root):
    """[(folder, report)] of the crawl root's captured pages."""

    found = []
    for folder in CrawlStore(root).pages_named(f"{CAPTURED_PREFIX}*"):
        try:
            report = PageFiles(folder).load(REPORT)
        except (OSError, ValueError):
            continue
        if isinstance(report, dict):
            found.append((folder, report))
    return found


def _keep_popups(report, closed):
    """The popups a step closed added to a captured page's popups_closed (each once). Returns that list."""

    kept = [popup for popup in report.get("popups_closed") or [] if isinstance(popup, dict)]
    for popup in closed or []:
        if isinstance(popup, dict) and not any((p.get("popup"), p.get("control")) == (popup.get("popup"),
                                                                                       popup.get("control"))
                                               for p in kept):
            kept.append(popup)
    report["popups_closed"] = kept
    return kept


def _crawl_words_of(page_folder):
    """The word lists of the crawl a page folder is in (its config's own words kept beside it: crawl_words): what
    its state ids and signatures are made with, never this process's lists (NEW-202)."""

    import crawler      # here, not at the top: crawler.py is large and needs no route code
    return crawler.crawl_words(Path(page_folder).parent)


def capture_scan(capture):
    """A run's capture's scan (the folder's scan.json) with password fields blanked and known secrets hidden (a
    capture written before this rule had them)."""

    import secret_values
    return secret_values.clean_scan(_read(Path(capture) / "scan.json"))


def saved_state(crawl, scan):
    """
    NEW-114: the page of the crawl (any root) that already holds the state of `scan` (the crawler's state rule,
    crawler.state_id with that root's crawl words, never the URL alone): (folder, None) of a crawled page with that
    state ("state_id" in its states.json), else (folder, report) of a captured page of any test, else None.
    """

    import crawler      # here, not at the top: crawler.py is large and needs no route code
    captured = None
    for root in crawl_roots(crawl):
        state_key = crawler.state_id(scan, words=crawler.crawl_words(root))
        for folder in sorted(path for path in Path(root).iterdir() if path.is_dir()):
            if folder.name.startswith(CAPTURED_PREFIX):
                if captured is None:
                    try:
                        report = PageFiles(folder).load(REPORT)
                    except (OSError, ValueError):
                        continue
                    if isinstance(report, dict) and _captured_state(folder, report) == state_key:
                        captured = (folder, report)
                continue
            try:
                states = PageFiles(folder).load(STATES)
            except (OSError, ValueError):
                continue
            if any(isinstance(state, dict) and state.get("state_id") == state_key for state in states or []):
                return folder, None
    return captured


def captured_scan(folder, capture):
    """The scan of the page save_captured answered with that is the state captured in `capture`: on a crawled page
    (NEW-114: the state was saved already) its state with the capture's state identity, else the captured page's
    one scan."""

    folder = Path(folder)
    try:
        states = PageFiles(folder).load(STATES) or []
    except (OSError, ValueError):
        states = []
    if any(isinstance(state, dict) and state.get("state_id") != "captured" for state in states):
        import crawler      # here, not at the top: crawler.py is large and needs no route code
        key = crawler.state_id(capture_scan(capture), words=_crawl_words_of(folder))
        state = next((s for s in states if isinstance(s, dict) and s.get("state_id") == key and s.get("scan")), None)
        if state:
            return folder / state["scan"]
    return PageFiles(folder).path(scan_name(1))


def _keep_saved(folder, report, closed, scan=None, capture=None):
    """A saved page used as it is (NEW-114): its report written again only for a popup the step newly closed, its
    scan only when the saved one was made with text pass settings that record less (_refresh_saved)."""

    before = list(report.get("popups_closed") or [])
    if _keep_popups(report, closed) != before:
        PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
    _refresh_saved(folder, scan, capture)


def _join_saved(folder, report, name, step, closed):
    """NEW-134: a step that uses another capture's page records itself in that page's captured_steps (written once:
    a step listed already leaves the report as it is, only a popup it newly closed is added)."""

    steps = report.get("captured_steps") or []
    if (report.get("captured") or {}).get("name") == name or any(joined.get("name") == name for joined in steps):
        _keep_saved(folder, report, closed)
        return
    report["captured_steps"] = steps + [{**step, "name": name}]
    _keep_popups(report, closed)
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2))


def _leave_own(folder, report, name):
    """
    NEW-134: the step's own capture of a state it no longer reaches, now that another saved page holds the state
    it reaches: no copy of the old state stays as the step's. Removed, or, when other steps joined it, kept as
    theirs - the first of them its captured step (its key the page's crawl_name; the folder renamed to that key
    while it was named by this step's key).
    """

    others = [joined for joined in report.get("captured_steps") or []
              if isinstance(joined, dict) and joined.get("name") and joined.get("name") != name]
    if not others:
        shutil.rmtree(folder, ignore_errors=True)
        return
    report.update(captured=others[0], captured_steps=others[1:], crawl_name=others[0]["name"])
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
    target = Path(folder).parent / others[0]["name"]
    if Path(folder).name == name and not target.exists():
        Path(folder).rename(target)


def _refresh_saved(folder, scan, capture=None):
    """
    NEW-125: a captured page of the state `scan` (a run's capture) whose
    scan was made with text pass settings that record less (an older
    rule, a lower text_pass_max: crawl_perform.recorded_less) gets this
    scan, and the capture's screenshot, in place; its report and name
    stay, with the settings it now has in its report ("text_pass"), so the
    crawl counts as changed (stages_identify.crawl_fingerprint reads the
    reports) and the next build reads the page. A page whose settings
    record as much is left as it is. Returns whether it was refreshed.
    """

    if scan is None:
        return False
    from crawl_perform import recorded_less
    try:
        saved = PageFiles(Path(folder)).load(scan_name(1))
    except (OSError, ValueError):
        saved = None
    if not recorded_less(saved, scan):
        return False
    PageFiles(folder).write(scan_name(1), json.dumps(scan, ensure_ascii=False))
    shot = Path(capture) / "screenshot.png" if capture else None
    if shot is not None and shot.exists():
        PageFiles(folder).make_dir(SCREENSHOTS, exist_ok=True, parents=False)
        shutil.copyfile(shot, PageFiles(folder).path(shot_name(1, ".png")))
    dom_pruner.clean_scans(PageFiles(folder).path(SCANS))      # cleaned again: the cleaned file follows its scan
    try:
        report = PageFiles(folder).load(REPORT)
    except (OSError, ValueError):
        report = None
    if isinstance(report, dict):
        report["text_pass"] = scan["meta"]["textPassSettings"]
        PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
    return True


def save_captured(crawl, name, capture, info, identity=None):
    """
    A discovery run's capture (run_capture.py: scan.json, screenshot.png,
    capture.json in the folder `capture`) as a page folder of the crawl -
    <crawl root>/<name>, the root holding info["after"]'s page, else the
    first - in the crawler's format: one state, no transitions, its report
    saying for which step it was captured ("captured": info, with the URL,
    the failing keyword and its message). info["popups_closed"]: the popup
    that covered the step's element and the control that closes it
    ([{"popup", "control", "by"}]), kept as a crawl keeps the popups it
    closed, so a generated click closes it (popup_controls,
    captured_popups). The URL and message are written with known secret
    values hidden, as the scan is.

    One page per state: the folder that holds this step's capture (also
    once page_names gave it a name: its report's "crawl_name") is replaced
    in place; a capture of a state another step of the same test (same
    user type) was captured on joins that page ("captured_steps") instead
    of writing a new one, and the crawl is not typed again for it; the
    popups that step closed are added to that page's popups_closed. A new
    page is typed alone (link_captured), not the whole crawl. Returns the
    folder.

    NEW-114: a state already saved locally is used as it is - nothing is
    written, so the crawl does not count as changed: the step's own
    capture or the page it joined (only a popup it newly closed is added),
    a crawled page with that state, or another test's capture of it
    (saved_state). The same test's capture of another step is joined as
    before. captured_scan gives the scan of the state in the folder.
    NEW-125: a captured page made with text pass settings that recorded
    less (an older rule, a lower text_pass_max) gets the step's scan in
    place (_refresh_saved), so the crawl counts as changed; a crawled
    page is refreshed by its next crawl.
    """

    import secret_values
    info = dict(info)
    closed = info.pop("popups_closed", None) or []
    # Hidden as the crawl hides them: a capture written before the secrets were known still has them.
    record = secret_values.redact(_read(Path(capture) / "capture.json"))
    info = secret_values.redact(info)
    roots = [Path(root) for root in crawl_roots(crawl)]
    after = (info.get("after") or {}).get("page")
    root = next((r for r in roots if after and (r / after).is_dir()), roots[0])
    # Password fields blanked and known secrets hidden (a capture written before this rule had them).
    scan = capture_scan(capture)
    import crawler      # here, not at the top: crawler.py is large and needs no route code
    state_key = crawler.state_id(scan, words=crawler.crawl_words(root))    # the crawl's words (NEW-202)
    step = {**info, "url": record.get("url"), "keyword": record.get("keyword"),
            "message": record.get("message"), "at": record.get("at")}

    own, earlier = None, {}
    for folder, report in _captured_pages(root):
        if folder.name == name or report.get("crawl_name") == name:
            own, earlier = folder, report
        elif any(joined.get("name") == name for joined in report.get("captured_steps") or []):
            # This step joined another page before: it is that page's again when its state is (its own state, when
            # it joined the page of its name as one more state: page_names._join_page), else it leaves it.
            states = {_captured_state(folder, report)} | {joined.get("state_key") for joined in report["captured_steps"]
                                                         if joined.get("name") == name and joined.get("state_key")}
            if state_key in states and own is None:
                _keep_saved(folder, report, closed, scan, capture)
                return folder
            report["captured_steps"] = [joined for joined in report["captured_steps"] if joined.get("name") != name]
            PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
    if own is not None and _captured_state(own, earlier) == state_key:
        _keep_saved(own, earlier, closed, scan, capture)
        return own
    saved = saved_state(crawl, scan)
    if saved is not None and own is not None:
        _leave_own(own, earlier, name)                   # NEW-134: its own capture of another state is outdated
    if saved is not None and saved[1] is None:
        return saved[0]                                  # a crawled page already holds the state
    if own is None:
        for folder, report in _captured_pages(root):
            first = report.get("captured") or {}
            if first.get("test") == info.get("test") and report.get("identity") == identity \
                    and _captured_state(folder, report) == state_key:
                report["captured_steps"] = [joined for joined in report.get("captured_steps") or []
                                            if joined.get("name") != name] + [{**step, "name": name}]
                _keep_popups(report, closed)
                PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
                return folder
    if saved is not None:
        _join_saved(saved[0], saved[1], name, step, closed)
        _refresh_saved(saved[0], scan, capture)
        return saved[0]                                  # another test's capture already holds the state
    folder = own if own is not None else CrawlStore(root).page_dir(name)
    shutil.rmtree(folder, ignore_errors=True)
    PageFiles(folder).make_dir(SCANS, exist_ok=False)
    PageFiles(folder).write(scan_name(1), json.dumps(scan, ensure_ascii=False))

    state = {"state_id": "captured", "n": 1, "url": record.get("url"), "scan": scan_name(1), "depth": 0,
             "reached_by": None}
    title = (scan.get("meta") or {}).get("title")
    if title:
        state["title"] = title
    shot = Path(capture) / "screenshot.png"
    if shot.exists():
        PageFiles(folder).make_dir(SCREENSHOTS, exist_ok=False, parents=False)
        shutil.copyfile(shot, PageFiles(folder).path(shot_name(1, ".png")))
        state["screenshot"] = shot_name(1, ".png")

    PageFiles(folder).write(STATES, json.dumps([state], indent=2))
    PageFiles(folder).write(TRANSITIONS, "[]")
    report = {"label": earlier.get("label") or name, "page": folder.name, "entry_url": record.get("url"),
              "finished": True, "identity": identity, "captured": step, "popups_closed": closed,
              "page_signature": captured_signature(folder),    # the type it is like (page_types)
              "state_key": state_key}
    # A page named after its title (page_names) keeps its name; the steps that joined it stay while it is their state.
    report.update({key: earlier[key] for key in ("display_name", "crawl_name") if earlier.get(key)})
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2))
    dom_pruner.clean_scans(PageFiles(folder).path(SCANS))      # cleaned as the crawler cleans its pages
    try:
        link_captured(folder)
    except Exception as error:      # the map's links are extra: the discovery round goes on without them
        print(f"[ WARN ] captured page {folder.name} not added to the crawl's links: {error}")
    return captured_named(root, folder) if own is None else folder


def captured_named(root, folder):
    """
    NEW-105: a page saved during a run named as the crawler names its
    pages (page_names: its title, else its URL path, with a word of its
    URL, title or headings - else a clash word - when the name is taken;
    never a number), keeping the captured- prefix; its step key stays its
    crawl_name, by which save_captured finds it again. The page's type is
    the crawled one it joined (link_captured). Returns its folder, renamed
    or not (a crawl that cannot be named keeps the key).
    """

    try:
        plan = page_names.plan_names(root, only={folder.name})
        if plan["pages"]:
            page_names.apply_names(root, plan, log=lambda *_: None)
            return Path(root) / plan["pages"][0]["folder"]
    except (OSError, ValueError) as error:
        print(f"[ WARN ] captured page {folder.name} keeps its folder name: {error}")
    return folder


def link_captured(page_folder):
    """
    A captured page (save_captured) made part of the application map's
    links, as a crawled page is: its page type (the type it is like, else
    its own, page_types), the links its scan shows (crawl_report "links"),
    and its entry in the crawl's page_summary.json - with the page the test
    was on before it ("reached_from"). Returns its page type.
    """

    import crawler      # here, not at the top: crawler.py is large and needs no route code
    from crawl_words import kept_config
    folder = Path(page_folder)
    page = PageFiles(folder)
    report = page.load(REPORT)
    scan = page.load(scan_name(1))
    report["links"] = crawler.scan_links(scan, report.get("entry_url") or (scan.get("meta") or {}).get("url"),
                                         config=kept_config(folder.parent))
    report.pop("page_type", None)            # typed again: the crawl may have a type like it by now
    page.write(REPORT, json.dumps(report, indent=2))
    ids = {}
    page_types(folder.parent, ids, only={report.get("label")}, keep=True)     # this page alone: the crawl is typed already
    report["page_type"] = ids.get(report.get("label"))
    page.write(REPORT, json.dumps(report, indent=2))
    crawler.update_page_summary(folder.parent, [folder.name])
    crawler.refresh_site_entry(folder.parent, folder.name)     # listed already: the site summary shows its type
    return report["page_type"]


def link_captured_pages(crawl):
    """link_captured for every captured page of a crawl output (pages captured before it existed); their count."""

    pages = [page for root in crawl_roots(crawl) for page in CrawlStore(root).pages_named(f"{CAPTURED_PREFIX}*")
             if PageFiles(page).is_file(REPORT) and PageFiles(page).is_file(scan_name(1))]
    for page in pages:
        link_captured(page)
    return len(pages)


def entry_url(test_case, pages):
    """The application URL: in the objective or a step, else the first crawled page's."""

    texts = [test_case.get("objective") or ""] + [step.get("description", "") for step in test_case.get("steps", [])]
    for text in texts:
        match = URL_PATTERN.search(str(text))
        if match:
            return match.group(0).rstrip(".,)")
    return pages[0]["entry_url"] if pages else None


def select_for_test(test_case, folder, config=None, corrections=None, identity=None, step_states=None,
                    edges=None, chooser=None, checker=None, login=None):
    """
    The test's scans from the crawl in `folder`, in the order the test
    sees them. Returns (scans, route, unmatched, bindings, decisions):
    route = one line per step that chose a state; unmatched = steps no
    crawled state shows, or only a state of a page nothing on the route
    leads to (the route stays where it is); bindings = [{"step", "scan", "key"}]: the
    element a step acts on / checks, as the scan it is in and its key
    there; decisions = the test data decisions (test_data.py), a data
    value with its "example" ({"text", "key", "scan"}) when bound to one.
    test_case: as written (data markers included). identity: the
    user type the test runs as (test_identity), None: no user type.
    step_states: a list to fill with the state each step runs in -
    {"step", "page", "state_id", "n", "scan", "how", "element_scan"}:
    element_scan is the scan its element was found in (for a click that
    opened another state or page: the scan before it); a step no state
    shows gets {"step", "closest": [{"page", "n", "scan", "words"}]} -
    the states holding most of its words (run_report.json) - and, when
    only a page nothing on the route leads to shows it, "unreached":
    {"page", "n", "scan"} of that state.
    edges: a dict to fill with the crawl's action between two scans of
    the route - {scan: {"from": scan before, "key", "type", "added"}}:
    the element the crawl acted on in the scan before ("click",
    "select" ...) and the element keys the action added.
    chooser: for a step in no state the route reaches, a model's pick
    among the crawled states that show its element (gap_options; see
    GAP_CHOSEN) - chooser(step text, where the test is, the steps
    before, [option summaries]) -> (option index or None, by, why); the
    step is placed in the state picked ("chosen": {"by", "why",
    "options"} in its step_states entry) and the route goes on from it.
    checker: the element check of the step a state shows -
    checker(step, scan, key) -> (passed, why); an element that fails is
    replaced by the next one passing it (another element of the state,
    else the next state code finds), else the step keeps its state with
    no element, left to Find elements (_checked).
    login: login_of(crawl config, identity) - the button that submits the user type's login and its
    landing URL: a click on it the crawl recorded no result for goes on to the landing page.
    """

    try:
        return _select_for_test(test_case, folder, config, corrections, identity, step_states, edges, chooser,
                                checker, login)
    finally:
        release()        # the index file is not kept open between routes


def _select_for_test(test_case, folder, config, corrections, identity, step_states, edges, chooser=None,
                     checker=None, login=None):
    config = config or load_config()
    # An added check (an expected result, expected_results.py): its values are the result's words, not data.
    added = {str(step.get("step")) for step in test_case.get("steps") or []
             if isinstance(step, dict) and step.get("derived_from")}
    decisions = [d for d in text_decisions(test_case, config, corrections) if str(d["step"]) not in added]
    test_case = unmarked_test_case(test_case, config)
    graph = Graph(load_crawl(folder), identity)
    if not graph.pages:
        return [], [], [], [], settle(decisions)
    start_url = entry_url(test_case, graph.pages)
    entries = graph.at(start_url) or [graph.pages[0]]

    selected, route, unmatched, bindings = [], [], [], []
    current = None     # (page, state)

    def record(step, page, state, how, element_scan=None):
        if step_states is not None and step.get("step") != "-":
            step_states.append({"step": step["step"], "page": page["name"], "label": page.get("label"),
                                "state_id": state["state_id"],
                                "n": state["n"], "scan": str(state["scan"]), "how": how,
                                "element_scan": str(element_scan) if element_scan else None})

    def edge(page, state):
        """The crawl's action that led to `state` from the route's last scan, recorded in `edges`."""
        if edges is None or not selected:
            return
        # The states on the way may be another page's (a listing's,
        # before the product page its link opens).
        if not any(other is state for other in page["states"]):
            page = next((other for other in graph.pages if any(s is state for s in other["states"])), page)
        transition = state.get("via") or next(
            (t for t in page["transitions"] if state.get("reached_by") is not None
             and t.get("id") == state["reached_by"]), None)
        before = graph.state(page, (transition or {}).get("from_state"))
        if transition is None or before is None or before["scan"] != selected[-1]:
            return
        action = transition.get("action") or {}
        edges[str(state["scan"])] = {"from": str(before["scan"]), "key": action.get("element_key"),
                                     "type": action.get("type"),
                                     "added": list((transition.get("effects") or {}).get("added") or [])}

    def visit(page, states, step, how, element_scan=None):
        nonlocal current
        if graph.home is None:
            graph.home = page["crawl"]
        for state in states:
            if state["scan"] not in selected:
                edge(page, state)
                selected.append(state["scan"])
        current = (page, states[-1])
        route.append(f"step {step['step']}: {page['name']} state {states[-1]['n']} ({how})")
        record(step, page, states[-1], how, element_scan)

    before = []      # the steps already read (a chooser's context)
    steps = list(extract_test_steps(test_case))
    for position, step in enumerate(steps):
        before.append(str(step.get("description") or ""))
        mine = [d for d in decisions if str(d["step"]) == str(step["step"])]
        data = next((d for d in mine if d["data"] and d["source"] != "value"), None)
        evidence = step_evidence(step, data, config)
        if evidence is None:
            continue
        evidence = popup_evidence(graph, step, evidence)
        if evidence["action"] == "OPEN":
            # The entry page is chosen by the next step: of the pages
            # crawled at the entry URL (one may keep its popups), the
            # one showing what the test does first.
            current = None
            route.append(f"step {step['step']}: entry page")
            continue
        if evidence["action"] in NO_TARGET_ACTIONS:
            continue
        found = _captured(graph, current, step, evidence) or _next_state(graph, current, entries, evidence)
        if login is not None and not isinstance(found, Tie):
            following = next((e for e in (step_evidence(s, None, config) for s in steps[position + 1:])
                              if e is not None and e["action"] not in NO_TARGET_ACTIONS), None)
            found = _login_landing(graph, current, found, evidence, login, following) or found
        chosen = None
        if isinstance(found, Tie):
            found, chosen = _tied(graph, found, step, evidence, current, before, chooser)
        unreached = found if found is not None and found[2].startswith(UNREACHED) else None
        if unreached is not None:
            found = None
        if step.get("derived_from"):
            # An added check runs where the test already is: placed when the current state
            # shows it, never moving the route (its placing after a step is by words only).
            if found is not None and not found[1] and current is not None:
                route.append(f"step {step['step']}: {found[0]['name']} state {current[1]['n']} (added check, "
                             f"current state)")
                record(step, found[0], current[1], "added check, current state")
            continue
        if evidence.get("read"):
            item = found[3][2] if found is not None and found[3] is not None and len(found[3]) > 2 else None
            if item is None or _missing_words(item, evidence):
                continue   # read where the test is: its words on no element of a state
        if found is None and chooser is not None:
            options = gap_options(graph, evidence, unreached)
            if options:
                where = current[0].get("label") or current[0]["name"] if current is not None else "the entry page"
                pick, by, why = chooser(step.get("description") or "", where, before[-1 - GAP_CONTEXT:-1],
                                        [option["summary"] for option in options])
                chosen = {"by": by, "why": why, "options": [option["summary"] for option in options]}
                if pick is not None and 0 <= pick < len(options):
                    option = options[pick]
                    found = _arrive(graph, option["page"], option["state"], option["item"], evidence,
                                    f"{GAP_CHOSEN} by {by}")
                    chosen["picked"] = option["summary"]
        if found is None:
            unmatched.append(step["step"])
            gap = {"step": step["step"]}
            if chosen is not None:
                gap["chosen"] = chosen
            if unreached is not None:
                page, states = unreached[0], unreached[1] or [graph.root(unreached[0])]
                gap["unreached"] = {"page": page["name"], "n": states[-1]["n"], "scan": str(states[-1]["scan"])}
                route.append(f"step {step['step']}: in no state the route reaches - shown on {page['name']} "
                             f"state {states[-1]['n']}, which no crawled link or action of the state before leads to")
            else:
                route.append(f"step {step['step']}: not in any crawled state")
            if chosen is not None:
                route[-1] += f" - no state fits ({chosen['by']}: {chosen['why'] or 'none of the options'})"
            if data is not None and not data.get("kind") and unreached is None:
                route[-1] += (f" - data {data['value']!r} was not crawled: name its kind in the step "
                              f"(\"the record ...\", \"the option ...\") so an item of that kind stands for it")
            near = closest_states(graph, evidence)
            if near:
                route[-1] += "; closest: " + ", ".join(
                    f"{n['page']} state {n['n']} ({' '.join(n['words'])})" for n in near)
            if step_states is not None:
                step_states.append({**gap, "closest": near})
            continue
        checked = ""
        if checker is not None and not step.get("derived_from"):
            found, checked = _checked(graph, current, entries, step, evidence, found, checker, data)
        page, states, how, bound = found
        element_scan = bound[0] if bound is not None else None
        if states:
            visit(page, states, step, how, element_scan)
        else:
            route.append(f"step {step['step']}: {page['name']} state {current[1]['n']} ({how})")
            record(step, page, current[1], how, element_scan)
        then = getattr(found, "then", None)
        if then is not None and then[1]:
            # The page the click opens: the next steps start there (ClickedHere).
            for state in then[1]:
                if state["scan"] not in selected:
                    edge(then[0], state)
                    selected.append(state["scan"])
            current = (then[0], then[1][-1])
            if step_states is not None and step_states and step_states[-1].get("step") == step["step"]:
                # where the next steps start: a discovery run's capture of one is made after it (placed_before)
                step_states[-1]["opens"] = {"page": then[0]["name"], "state_id": then[1][-1]["state_id"]}
        if checked:
            route[-1] += f" - {checked}"
        if chosen is not None:
            route[-1] += f" - {chosen['why']}" if chosen["why"] else ""
            if step_states is not None and step_states and step_states[-1].get("step") == step["step"]:
                step_states[-1]["chosen"] = chosen
        if bound is not None and bound[1]:
            bindings.append({"step": step["step"], "scan": bound[0], "key": bound[1],
                             "name": bound[2]["name"] if len(bound) > 2 else None,
                             "element": tie_summary(bound[2]) if len(bound) > 2 else None})
            _decide_from_crawl(mine, data, bound, config)
            if data is not None and data.get("example"):
                shown = data["example"]["text"]
                route[-1] += (f" - data {data['value']!r}" if shown == normalize_text(data["value"])
                              else f" - data {data['value']!r}, example {shown!r}")
        elif bound is not None:
            route[-1] += " - no close element: left to the locator"

    if not selected:
        visit(entries[0], [graph.root(entries[0])], {"step": "-"}, "entry page")
    return selected, route, unmatched, bindings, settle(decisions)


LOGIN_LANDING = "after the login: the user type's landing page"


def _selector_form(selector):
    """A selector written one way (quotes, spaces) so two spellings of it compare equal."""

    return re.sub(r"\s+", "", str(selector or "").replace("'", '"'))


def login_of(config, identity):
    """
    {"submit": [selectors], "landing_url"} of a user type's login in its crawl config: the target of
    the last click of its login steps (the button that submits the form) and the start URL (where a
    signed-in user lands). None when the config has no login steps for the user type.
    """

    steps = (((config or {}).get("identities") or {}).get(identity) or {}).get("login") or []
    clicks = [(step.get("target") or {}).get("css") for step in steps if step.get("type") == "click"]
    submit = [_selector_form(css) for css in clicks[-1:] if css]
    landing = (config or {}).get("start_url")
    return {"submit": submit, "landing_url": landing} if submit and landing else None


def _submits_login(state, item, login):
    """Whether the element is the button the user type's login submits with (one of its recorded selectors)."""

    try:
        elements = _read(state["scan"]).get("elements", [])
    except (OSError, ValueError):
        return False
    element = next((e for e in elements if e.get("key") == item.get("key")), None) or {}
    forms = {_selector_form(entry.get("selector")) for entry in (element.get("element") or element).get("selectors") or []}
    attributes = (element.get("element") or element).get("attributes") or {}
    if attributes.get("data-testid"):
        forms.add(_selector_form(f'[data-testid="{attributes["data-testid"]}"]'))
    return bool(forms & set(login["submit"]))


def _login_landing(graph, current, found, evidence, login, following):
    """
    (page, states, how, bound) for a click that submits the user type's login when the crawl recorded no
    action of it that led anywhere: the page its signed-in user lands on (the crawl config's start URL),
    else None. Never when the crawl recorded the click's result, nor when the step after it is shown on
    the login state but not on the landing page (a wrong password and its error). following: the evidence of that next step.
    """

    if login is None or current is None or graph.identity is None or evidence["action"] != "CLICK":
        return None
    if found is not None and (found[1] or found[2] != "current state"):
        return None          # the crawl's transition, or a page the action opened, decided it
    page, state = current
    matched = [item for item in shows(state, evidence) if _submits_login(state, item, login)]
    if not matched:
        return None
    landing = [other for other in graph.at(login["landing_url"], page) if other.get("identity") == graph.identity]
    if not landing:
        return None
    if following is not None and shows(state, following) and not shows(graph.root(landing[0]), following):
        return None          # only the login state shows it (an error after a wrong password): stay
    return landing[0], [graph.root(landing[0])], LOGIN_LANDING, _bind(state["scan"], matched[0], evidence)


def _checked(graph, current, entries, step, evidence, found, checker, data=None):
    """
    (found, note) with the element that passes the check: the one found,
    else the next element of the same state showing the step, else the
    next state code finds (one the route reaches, at most
    MAX_ELEMENT_TRIES elements in all); when none passes, the first
    placement with no element (Find elements searches its state). A
    data step's element is checked as the example of its value (the
    item standing for it), as Find elements checks it.
    """

    page, states, how, bound = found
    rejected = []
    while bound is not None and len(bound) > 1 and bound[1]:
        item = bound[2] if len(bound) > 2 else None
        example = (item["name"] or item["text"]) if data is not None and item else None
        passed, why = checker(step, bound[0], bound[1], example)
        if passed:
            break
        rejected.append(f"{bound[1]} ({why})")
        evidence.setdefault("rejected", set()).add((str(bound[0]), bound[1]))
        if len(rejected) >= MAX_ELEMENT_TRIES:
            bound = None
            break
        state = graph.state_of_scan(bound[0])
        others = shows(state, evidence) if state is not None else []
        if others:
            bound = _bind(bound[0], others[0], evidence)
            continue
        if _clickable_here(current, evidence):
            # NEW-137: a Click on a custom control the scan marks clickable in this state (the check takes only links
            # and controls by tag or role): made here, as NEW-112's link - never on the page it opens.
            bound = None
            break
        again = _next_state(graph, current, entries, evidence)
        if again is None or isinstance(again, Tie) or again[2].startswith(UNREACHED):
            bound = None
            break
        if isinstance(again, ClickedHere):
            # A click here on the link to the page showing the step (its element left to Find elements): kept whole,
            # its `then` is the page the click opens, where the route goes on from (NEW-174).
            return again, f"checked: rejected {'; '.join(rejected)}"
        page, states, how, bound = again
    if not rejected:
        return found, ""
    if bound is None or len(bound) < 2 or not bound[1]:
        first = found[3]
        return (found[0], found[1], found[2], (first[0], None) if first else None), (
            f"no element passes the check (rejected {'; '.join(rejected)}): left to Find elements")
    return (page, states, how, bound), f"checked: rejected {'; '.join(rejected)}"


def gap_options(graph, evidence, unreached=None, k=None):
    """
    The crawled states a step in no reached state could be placed in: the
    one only an unreached page shows it on, then the states holding most
    of its words (closest_states) - only those whose elements show the
    step's evidence (shows: the code check a model's pick cannot skip).
    [{"page", "state", "item", "summary"}], at most GAP_OPTIONS.
    """

    found, seen = [], set()
    candidates = []
    if unreached is not None:
        page, states = unreached[0], unreached[1] or [graph.root(unreached[0])]
        candidates.append((page, states[-1]))
    by_scan = {str(state["scan"]): (page, state) for page in graph.pages for state in page["states"]}
    for near in closest_states(graph, evidence, k or GAP_OPTIONS):
        if near["scan"] in by_scan:
            candidates.append(by_scan[near["scan"]])
    for page, state in candidates:
        if str(state["scan"]) in seen or len(found) >= (k or GAP_OPTIONS):
            continue
        seen.add(str(state["scan"]))
        items = shows(state, evidence)
        if items:
            found.append(_option(page, state, items))
    return found


def _option(page, state, items):
    """A state offered to the chooser: {"page", "state", "item", "summary"} (the summary is what a model reads)."""

    summary = {"page": page.get("label") or page["name"], "url": state.get("url"), "state": state["n"],
               "shows": shown_words(state, items[:3])}
    return {"page": page, "state": state, "item": items[0], "summary": summary}


def _tied(graph, tie, step, evidence, current, before, chooser):
    """
    (found, chosen) for a Tie: the state the chooser picks among the tied
    linked pages, else - no chooser, or none picked - the code's first;
    chosen: {"by", "why", "options", "tie": True, "picked"?} or None.
    """

    options = [_option(page, state, shows(state, evidence) or [item]) for page, state, item in tie]
    for option, (_, _, item) in zip(options, tie):
        option["item"] = item
    pick, chosen = None, None
    if chooser is not None:
        where = current[0].get("label") or current[0]["name"] if current is not None else "the entry page"
        pick, by, why = chooser(step.get("description") or "", where, before[-1 - GAP_CONTEXT:-1],
                                [option["summary"] for option in options], tie=True)
        chosen = {"by": by, "why": why, "options": [option["summary"] for option in options], "tie": True}
    if pick is not None and 0 <= pick < len(options):
        how = f"{TIE_CHOSEN} by {chosen['by']}"
        chosen["picked"] = options[pick]["summary"]
    else:
        pick = 0
        how = f"linked page (tied with {len(options) - 1} other: the first taken"
        how += f"; {chosen['by']} picked none)" if chosen is not None else ")"
    option = options[pick]
    return _arrive(graph, option["page"], option["state"], option["item"], evidence, how), chosen


def shown_words(state, items):
    """The elements' words as the page shows them (their accessible names, from the scan), else as the route reads them."""

    try:
        by_key = {entry.get("key"): entry.get("element") or {} for entry in _read(state["scan"]).get("elements", [])}
    except (OSError, ValueError):
        by_key = {}
    words = []
    for item in items:
        element = by_key.get(item.get("key")) or {}
        words.append(str(element.get("accessibleName") or element.get("text") or item.get("name") or item.get("text")
                         or "")[:MAX_SHOWN])
    return words


def tie_summary(item):
    """What a tied element shows, for a person or the supervisor: its tag, role, text and section."""

    section = (item.get("element") or {}).get("section") or {}
    return {"tag": item.get("tag"), "role": item.get("role"), "text": (item.get("text") or "")[:80],
            "section": {k: section.get(k) for k in ("role", "label", "heading") if section.get(k)}}


def closest_states(graph, evidence, k=3):
    """
    For a step no crawled state shows: [{"page", "n", "scan", "words"}] of
    the states holding most of its words (application index), so the
    report says where they nearly are - a wording to fix in the test, or
    a state the crawl is missing. [] without an index.
    """

    words = set(evidence["target"]) | set(tokenize_text(evidence["value"])) | {
        token for phrase in evidence["quoted"] for token in tokenize_text(phrase)}
    if evidence.get("data"):
        words |= set(tokenize_text(evidence["data"]["value"]))
    index = next((state["index"] for page in graph.pages for state in page["states"] if state.get("index")), None)
    if index is None or not words:
        return []
    by_key = {index.key(state["scan"]): (page, state) for page in graph.pages for state in page["states"]}
    near = []
    for key, found in index.closest(words, k * 3):
        if key in by_key and len(near) < k:
            page, state = by_key[key]
            near.append({"page": page["name"], "n": state["n"], "scan": str(state["scan"]), "words": found})
    return near


def stands_for(item, data, config):
    """A route item can be a data value's example: it shows the value whole, or is an item of the value's kind."""

    value = normalize_text(data.get("value") or "")
    if value and re.search(r"(?<![a-z0-9])" + re.escape(value) + r"(?![a-z0-9])", item.get("text") or ""):
        return True
    if not data.get("kind") and worded_alike(item, value):
        return True
    kind = data.get("kind")
    return bool(kind and config and item.get("element") is not None
                and matches_kind(item.get("words") or set(), kind, config)
                and not is_chrome(item["element"], config))


def _decide_from_crawl(decisions, data, bound, config):
    """
    The step's bound element decides its open quoted values (rule 5 of
    test_data.py) and is the data value's example.
    """

    item = bound[2] if len(bound) > 2 else None
    if item is None:
        return
    example = {"text": item["name"] or item["text"], "key": item["key"], "scan": str(bound[0])}
    if data is not None:
        # Only an element showing the value, or an item of its kind, stands
        # for it: a link the route takes toward the value's page does not.
        if stands_for(item, data, config):
            data["example"] = example
        return
    for decision in decisions:
        if decision["data"] is None and normalize_text(decision["value"]) in item["text"]:
            is_data, reason = crawl_decision(item, config)
            decision.update(data=is_data, source="crawl", reason=reason)
            if is_data:
                decision["example"] = example
            return


def _captured(graph, current, step, evidence):
    """The step's state from a discovery run's capture (Graph.captured_for) when it shows the step, else None."""

    page = graph.captured_for(step.get("description"), current)
    if page is None:
        return None
    root = graph.root(page)
    shown = shows(root, evidence)
    return _arrive(graph, page, root, shown[0], evidence, CAPTURED) if shown else None


def _next_state(graph, current, entries, evidence):
    """
    (page, states to add, how, bound) for the next step, or None when
    no crawled state shows its evidence; bound = (scan, element key) of
    the element the step works on.
    """

    if current is not None:
        page, state = current
        # 1. The crawl performed this action here: the state it led to.
        if evidence["action"] in ACTING_ACTIONS:
            performed = [t for t in page["transitions"]
                         if t.get("from_state") == state["state_id"] and t.get("status") in PERFORMED
                         and _action_matches(t, evidence)
                         and _extra_words(_action_item(t), evidence) <= MAX_EXTRA_WORDS]
            # The closest wording first ("7" the size before "Quantity 7").
            for transition in sorted(performed, key=lambda t: _extra_words(_action_item(t), evidence)):
                after = graph.state(page, transition.get("to_state"))
                if after is not None and transition.get("scan"):
                    # Same state, other content (a currency changed): the
                    # scan the crawl kept after this action.
                    after = {**after, "n": f"after action {transition.get('id')}",
                             "scan": page["folder"] / transition["scan"], "via": transition}
                acted = (transition.get("action") or {}).get("element_key")
                item = next((i for i in state_texts(state) if i["key"] == acted), None)
                bound = (state["scan"], acted, item) if item is not None else (state["scan"], acted)
                if after is not None:
                    return page, [after], "the crawl's transition", bound
                url = (transition.get("effects") or {}).get("url")
                for linked in graph.at(url, page):
                    return linked, [graph.root(linked)], "page the action opened", bound
        # 1b. The element is read-only / disabled here and the crawl
        # performed the action on it elsewhere on this page (another
        # state, another crawl of its URL): the state that opened (a
        # search box that becomes editable when clicked).
        matched = shows(state, evidence)
        if evidence["action"] in ACTING_ACTIONS and matched and blocked(matched[0]):
            opened = _opened_elsewhere(graph, page, evidence)
            if opened is not None:
                return opened
        # 3a. A state reached from here; 3b. another state of this page
        # (a click on a link there: on to the page it opens).
        reached = [(after, chain, "state reached from here") for after, chain in graph.descendants(page, state)]
        reached += [(other, graph.chain(page, other), "state of this page") for other in page["states"]
                    if other is not state]

        def go(after, chain, how, items):
            opened, link, note = _link_target(graph, page, after, evidence)
            if opened is not None:
                return (opened, chain + [graph.root(opened)], how + ", then the page its link opens" + note,
                        _bind(after["scan"], link, evidence))
            return page, chain, how, _bind(after["scan"], items[0], evidence)

        # 2. Shown here: stay (a click on a link goes to that page) -
        # unless it shows only part of the step's words ("Weekly Report"
        # for "Team Weekly Report") and another state of the
        # page shows them all.
        if matched:
            if _missing_words(matched[0], evidence):
                for after, chain, how in reached:
                    whole = shows(after, evidence)
                    if whole and not _missing_words(whole[0], evidence):
                        return go(after, chain, how + " (all the step's words)", whole)
            opened, link, note = _link_target(graph, page, state, evidence)
            if opened is not None:
                return opened, [graph.root(opened)], "linked page" + note, _bind(state["scan"], link, evidence)
            return page, [], "current state", _bind(state["scan"], matched[0], evidence)
        for after, chain, how in reached:
            matched = shows(after, evidence)
            if matched:
                return go(after, chain, how, matched)
        # 3b'. Another crawl of the page the test is on: its states at the
        # URL of this state (a journey's checkpoint: the checkout with an
        # item in the bag, where the page crawled from its URL shows
        # another one). A journey only passing through it does not count.
        here = page_url(state.get("url"))
        for same in graph.at(state.get("url"), page):
            if same is page:
                continue
            for other in same["states"]:
                matched = page_url(other.get("url")) == here and shows(other, evidence)
                if matched:
                    return _arrive(graph, same, other, matched[0], evidence, "another crawl of this page")
        candidates = graph.linked_pages(page, state)
    else:
        candidates = list(entries)

    def ranked(pages):
        """The pages showing the step: the closest wording first (an exact "Annual Report" over
        "Annual Summary Report"), then the nearest (page order)."""
        found = []
        for rank, linked in enumerate(pages):
            for other in linked["states"]:
                matched = shows(other, evidence)
                if matched:
                    found.append((_missing_words(matched[0], evidence), _extra_words(matched[0], evidence), rank,
                                  linked, other, matched[0]))
                    break
        return sorted(found, key=lambda entry: entry[:3])

    # 3c. A linked page (an entry page before the first step): any one
    # showing the step comes before a page nothing here leads to.
    found = ranked(candidates)
    if found:
        best = found[0]
        # Pages at other URLs showing it as closely: which one is the model's pick (Tie).
        tied, urls = [best], {page_url(best[4].get("url"))}
        for entry in found[1:]:
            if entry[:2] == best[:2] and page_url(entry[4].get("url")) not in urls:
                urls.add(page_url(entry[4].get("url")))
                tied.append(entry)
        if current is not None and _clicked_before(graph, tied, evidence):
            # NEW-112: a click whose words are only plain text on the pages it could open (the record's own page
            # showing its number) is a click here, on the link that opens one: its element is in this state. The
            # steps after it go on from the page it opens.
            *_, linked, other, item = best
            return ClickedHere(page, state, linked, graph.chain(linked, other))
        if current is not None and len(tied) > 1:
            return Tie((linked, other, item) for *_, linked, other, item in tied[:GAP_OPTIONS])
        *_, linked, other, item = best
        return _arrive(graph, linked, other, item, evidence, "linked page")
    # 3d. Anywhere else: the test cannot get there - a gap (UNREACHED).
    rest = sorted((p for p in graph.pages if p not in candidates), key=lambda other: other["crawl"] != graph.home)
    found = ranked(rest)
    if not found:
        return None
    *_, linked, other, item = found[0]
    return _arrive(graph, linked, other, item, evidence, UNREACHED)


def _clicked_before(graph, found, evidence):
    """
    True when a Click's words show on the linked pages `found` (ranked entries: ..., page, state, item) only as
    an element nothing clicks (a heading, a text: not a link, a button, a tab) that opens no other page: the
    element clicked is in the state before, the link to one of them - never the page the link leads to.
    """

    if evidence["action"] != "CLICK":
        return False
    for *_, linked, other, item in found:
        if item.get("href") or is_clickable({"tag": item.get("tag"), "role": item.get("role")}):
            return False
        if _link_target(graph, linked, other, evidence)[0] is not None:
            return False
    return True


def _clickable_here(current, evidence):
    """True when a Click's element the route's check rejected (evidence "rejected") is in the current state and
    is a custom control the scan marks clickable (custom_control): the element is where it is before the click,
    as a link is (NEW-112, NEW-137) - the route does not look for it on the page it opens."""

    if evidence["action"] != "CLICK" or current is None:
        return False
    scan = str(current[1]["scan"])
    keys = {key for at, key in evidence.get("rejected") or () if at == scan}
    if not keys:
        return False
    try:
        elements = _read(scan).get("elements") or []
    except (OSError, ValueError):
        return False
    return any(entry.get("key") in keys and custom_control(entry.get("element")) for entry in elements)


class ClickedHere(tuple):
    """
    _next_state's answer for a click made in the current state on the link to a page (_clicked_before):
    (page, [], how, (scan, None)) - placed here, its element left to Find elements in this state - with
    `then`: (the page it opens, its states up to the one showing the step), where the route goes on from.
    """

    def __new__(cls, page, state, linked, chain):
        placed = super().__new__(cls, (page, [], f"current state, a link to {linked['name']} (the step's words "
                                                 f"show there)", (state["scan"], None)))
        placed.then = (linked, chain)
        return placed


class Tie(list):
    """
    _next_state's answer when linked pages at different URLs show the
    step as closely as each other: [(page, state, item)], the code's
    order first. The route asks the chooser, else takes the first.
    """


def _arrive(graph, linked, other, item, evidence, how):
    """(page, states to add, how, bound) for a state of another page showing the step's element."""

    chain = graph.chain(linked, other)
    # A click on a link there: on to the page it opens.
    opened, link, note = _link_target(graph, linked, other, evidence)
    if opened is not None:
        return (opened, chain + [graph.root(opened)], how + ", then the page its link opens" + note,
                _bind(other["scan"], link, evidence))
    return linked, chain, how, _bind(other["scan"], item, evidence)


def blocked(item):
    """True when the element is read-only or disabled in its scan."""

    attributes = item["element"].get("attributes") or {}
    return ("readonly" in attributes or "disabled" in attributes
            or str(attributes.get("aria-disabled")).lower() == "true"
            or str(attributes.get("aria-readonly")).lower() == "true")


def _opened_elsewhere(graph, page, evidence):
    """
    (page, [state], how, bound) for an action the crawl performed on the
    step's element in another state of `page` or of another page crawled
    at its URL, that led to a state where the element is not blocked;
    else None.
    """

    for other in [page] + graph.same_url(page):
        for transition in other["transitions"]:
            if (transition.get("status") not in PERFORMED or not _action_matches(transition, evidence)
                    or transition.get("to_state") in (None, transition.get("from_state"))):
                continue
            before = graph.state(other, transition.get("from_state"))
            after = graph.state(other, transition.get("to_state"))
            if before is None or after is None or not any(not blocked(item) for item in shows(after, evidence)):
                continue
            acted = (transition.get("action") or {}).get("element_key")
            item = next((i for i in state_texts(before) if i["key"] == acted), None)
            bound = (before["scan"], acted, item) if item is not None else (before["scan"], acted)
            return other, [after], "the crawl's transition from another state of this page", bound
    return None


def _bind(scan, item, evidence):
    """
    (scan, element key, item) when the element's wording is close to the
    step's - or it stands for the step's data value - else (scan, None).
    """

    if evidence.get("data") or _extra_words(item, evidence) <= MAX_EXTRA_WORDS:
        return scan, item["key"], item
    return scan, None


def _extra_words(item, evidence):
    """Words of an element beyond what the step names (0: the same wording)."""

    wanted = evidence["target"] | set(tokenize_text(evidence["value"])) | {
        token for phrase in evidence["quoted"] for token in tokenize_text(phrase)}
    return len(item["tokens"] - wanted)


def _missing_words(item, evidence):
    """The step's target words the element does not show (a step matched by most of its words)."""

    if evidence.get("data") or evidence["quoted"] or evidence["value"]:
        return 0
    return len(evidence["target"] - item["tokens"])


def _link_target(graph, page, state, evidence):
    """
    For a Click, (crawled page, link element, note) of the state's
    matching link to another crawled page (closest wording first). When
    the closest link's page was not crawled (one product of a listing),
    the page a look-alike link of the same list opens stands in for it -
    a page of the same kind, whose elements the next steps are found in
    (note says so). (None, None, "") when the step is no click on a
    link, or neither page was crawled.
    """

    if evidence["action"] != "CLICK":
        return None, None, ""
    links = [item for item in shows(state, evidence) if item["href"]]
    # Only links showing as many of the step's words as the closest one.
    links = [item for item in links if _missing_words(item, evidence) == _missing_words(links[0], evidence)]
    for item in links:
        for linked in graph.at(item["href"], page):
            if linked is not page:
                return linked, item, ""
    if not links or links[0]["similar"] < 2:
        return None, None, ""
    link = links[0]
    shape = link["signature"]
    for other in state_texts(state):
        if other["signature"] != shape or not other["href"] or page_url(other["href"]) == page_url(link["href"]):
            continue
        for linked in graph.at(other["href"], page):
            if linked is not page:
                return linked, link, (f" ({link['href']} was not crawled: {linked['name']}, which a look-alike link "
                                      f"opens, stands in for it)")
    return None, None, ""


# ============================================================
# Command line
# ============================================================

# ============================================================
# Page types: the pages the generated keywords go to
# ============================================================
#
# The crawl groups look-alike pages into page types (crawl_report
# "page_type": every product page is one type, named after the first one
# crawled). The generated page resources follow the types, not the crawl
# folders, so a test on one product and a test on another share one page.
# The types' names are in <crawl output>/page_types.json, written with
# names made by code ("Blue Desk Lamp W Foo", told apart by a word when
# two would be alike; also its "code_name") and kept once edited ("Product Detail"); a
# type crawled later is added. Types given the same name in the file share
# one page. After a crawl, page_names.py has the local model name the
# types the code named ("model_name").
#
# A page name has no numbers ("Captured Detailed 9" is no page name): two
# types the code would name alike are told apart by a word of the page's
# URL path, else by CLASH_WORDS; a name made with a number before is
# made again. A page a discovery run captured joins the type it is like
# (its controls, else its URL path); like none, it is named after its
# title, else its URL path, else CAPTURED_NAME. A name a person wrote is kept.

PAGE_TYPES_FILE = PAGE_TYPES       # crawl_store's names
CAPTURED_NAME = "Captured Page"
CLASH_WORDS = tuple(page_names.word_lists()["clash_words"])     # crawl_words.json: "Other", "Alternate", ...
POPUPS_SUFFIX = "-popups"     # crawler.py site mode: a page crawled again with its popups kept
FIRST_VISIT_SUFFIX = "-first-visit"   # ... and again as a new visitor meets it (no pre_actions)


REPORT_FIELDS = ("label", "page_type", "entry_url", "identity", "session_file", "page_signature", "journey",
                 "page_signature_parts", "page_form", "page_type_choice")

# A page crawled without a type (a journey's checkpoint, crawler.py
# --page) joins the type of the page most like it, as the site crawl
# groups pages (crawler.page_type_decision: control signatures, Jaccard).

# How the crawler closed a popup when no control did: not a control a test clicks.
POPUP_FALLBACKS = {"escape", "backdrop"}


# report_index's memory: {crawl root: {page folder: what its report says}} - a build reads the crawl, never writes it.
_REPORT_INDEX = {}


def report_index(root, keep=False):
    """
    {page folder: what its crawl_report says (REPORT_FIELDS)} of one crawl
    root, each kept by its report's modification time (reading 1,500 reports
    takes a minute on a synced drive): in memory, read from PAGE_TYPES_CACHE
    when the crawl kept one. keep: the crawler's own call (it names, types
    or captures pages): PAGE_TYPES_CACHE is written too. A build never
    writes into the crawl (NEW-135).
    """

    store = CrawlStore(root)
    key = str(Path(root).resolve())
    cache = _REPORT_INDEX.get(key)
    if cache is None:
        try:
            cache = store.load_json(PAGE_TYPES_CACHE) if store.exists(PAGE_TYPES_CACHE) else {}
        except (OSError, ValueError):
            cache = {}
    fresh = {}
    for page_folder in sorted(Path(root).iterdir()):
        report_file = PageFiles(page_folder).path(REPORT)
        if not page_folder.is_dir() or not report_file.exists():
            continue
        mtime = report_file.stat().st_mtime
        known = cache.get(page_folder.name)
        if not known or known.get("mtime") != mtime or any(field not in known for field in REPORT_FIELDS):
            try:
                report = _read(report_file)
            except (OSError, ValueError):
                continue
            known = {"mtime": mtime, **{field: report.get(field) for field in REPORT_FIELDS}}
        fresh[page_folder.name] = known
    _REPORT_INDEX[key] = fresh
    if keep:
        try:
            kept = store.load_json(PAGE_TYPES_CACHE) if store.exists(PAGE_TYPES_CACHE) else None
        except (OSError, ValueError):
            kept = None
        if fresh != kept:
            with store.locked(PAGE_TYPES_CACHE):
                store.write_text(PAGE_TYPES_CACHE, json.dumps(fresh))
    return fresh


def forget_report_index(root):
    """Drop report_index's memory of a crawl root: its pages were renamed (page_names.apply_names)."""

    _REPORT_INDEX.pop(str(Path(root).resolve()), None)


def crawl_identities(folder):
    """{user type: its session file (None when the crawl did not say)} of the pages crawled as one (crawler.py identities)."""

    identities = {}
    for root in crawl_roots(folder):
        for known in report_index(root).values():
            if known.get("identity"):
                identities[known["identity"]] = identities.get(known["identity"]) or known.get("session_file")
    return identities


def crawled_without_user_type(folder):
    """Whether some page of the crawl was crawled with no user type (no session)."""

    return any(not known.get("identity") for root in crawl_roots(folder) for known in report_index(root).values())


# ------------------------------------------------------------
# The user type a test runs as: chosen, never guessed
# ------------------------------------------------------------

NO_USER_TYPE = "none"      # a test case's "identity" (or the app's default) for a test that runs with none


class UserTypeQuestion(ValueError):
    """Which user type a test runs as is not known: a person names it (the build stops at Identify pages)."""


def test_identity(test_case, identities, default=None, without=True):
    """
    (user type, why) the test runs as - None: no user type. The test
    case's "identity" field, else the application's default (its crawl
    config's "identity"), else the crawl's only choice (its one user type
    when no page was crawled with none - without=False - or none when it
    has no user type); "none" names no user type. Raises UserTypeQuestion
    when the crawl offers several and nothing names one, or what is named
    was never crawled. The steps and the objective are not read.
    """

    known = ", ".join(sorted(identities)) or "none"

    def chosen(name, source):
        if name.lower() == NO_USER_TYPE:
            return None, f"{source}: no user type"
        if name not in identities:
            raise UserTypeQuestion(f"{source} is user type {name!r}, which the crawl does not have "
                                   f"(its user types: {known})")
        return name, f"{source}: {name!r}"

    named = str(test_case.get("identity") or "").strip()
    if named:
        return chosen(named, "the test case's identity")
    if not identities:
        return None, "the crawl has no user types"
    if str(default or "").strip():
        return chosen(str(default).strip(), "the application's default user type")
    if len(identities) == 1 and not without:
        name = next(iter(identities))
        return name, f"the crawl's only user type: {name!r}"
    raise UserTypeQuestion(
        f"the crawl has user types ({known}){' and pages crawled with none' if without else ''}, and nothing "
        f"names the one this test runs as: set the test case's \"identity\" field (\"{NO_USER_TYPE}\": no user "
        f"type), or the application's default user type (its crawl config's \"identity\")")


def code_type_name(type_id, prefix="", evidence=None):
    """'shop_blue_desk_lamp_w_foo-html' -> 'Blue Desk Lamp W Foo'."""

    name = type_id[len(prefix):] if prefix and type_id.startswith(prefix) else type_id
    name = re.sub(r"[-_]html?$", "", page_names.without_uuids(name))
    words = [word for word in re.split(r"[-_\s]+", name) if word and not page_names.is_record_id(word, evidence)]
    words = without_id_letters(words, evidence)       # a folder an ID's letters named before ('ede-f-c-d-ae-a-a-e-aa'): no name
    return " ".join(word[:1].upper() + word[1:] for word in words) or type_id


def is_raw_name(name):
    """A page folder or label kept as a name ('shop_checkout-begin-2'): no spaces, words joined by - or _."""

    name = str(name or "")
    return bool(name) and " " not in name and bool(re.search(r"[-_]", name))


def url_type_name(url, evidence=None):
    """'https://example.com/app/en_US/Request-Review?stage=2' -> 'Request Review' (its last path segment)."""

    segments = page_names.path_segments(url, evidence=evidence)       # a record's ID names no type
    return code_type_name(segments[-1], evidence=evidence) if segments else ""


without_numbers = page_names.without_numbers      # one rule for every name (numbers, record IDs, letter suffixes)


def distinct_name(base, taken, hints=()):
    """
    base when no other type has it, else base with a word that tells it
    apart - a hint first (a word of its URL path), else CLASH_WORDS -
    never a number.
    """

    base = without_numbers(base) or CAPTURED_NAME
    if base not in taken:
        return base
    for word in [without_numbers(hint) for hint in hints] + list(CLASH_WORDS):
        name = f"{base} {word}"
        if word and word.lower() not in base.lower() and name not in taken:
            return name
    name = base
    while name in taken:
        name = f"{name} {CLASH_WORDS[0]}"
    return name


def captured_signature(page_folder, parts=()):
    """A captured page's page_signature, from its scan (save_captured pages written before it kept one).
    parts: what its control kinds are made of (a crawl's site.page_types.signature); () the default ones."""

    import crawler      # here, not at the top: crawler.py is large and needs no route code
    try:
        return crawler.page_signature(PageFiles(Path(page_folder)).load(scan_name(1)),
                                      tuple(parts) or crawler.DEFAULT_PARTS, _crawl_words_of(page_folder))
    except (OSError, ValueError):
        return None


def _alike_type(folder, known, captured, starters, made_with, apart=()):
    """
    The type an untyped page is like (crawl_signatures.closest_type), its signature
    compared like with like: with each group of type starters made with
    one set of signature parts (made_with: {starter: parts}, () the
    default ones), the page's signature made with those parts - its
    report's when made with them, else from its first scan. Its own parts'
    group first, then the others in order; the first that has a type like it.
    apart: starters whose form differs from the page's (_forms_apart), or a person split it from (_corrections_said):
    never like it.
    """

    from crawl_signatures import closest_type
    own = tuple(known.get("page_signature_parts") or ())
    for parts in sorted(set(made_with.values()), key=lambda group: (group != own, group)) or [own]:
        group = {label: signature for label, signature in starters.items()
                 if made_with[label] == parts and label not in apart}
        if parts == own:
            signature = known.get("page_signature") or (captured_signature(folder, parts) if captured else None)
        else:
            import crawler      # a page whose report's signature is of other parts: made again from its scan
            signature = crawler.signature_of(folder, known, tuple(parts) or crawler.DEFAULT_PARTS,
                                             words=_crawl_words_of(folder))
        # the type (its first page) whose controls are most like these, at least DEFAULT_SIMILARITY alike, the first
        # by label of equals (crawl_signatures.closest_type, the one comparison)
        kind = closest_type(signature, dict(sorted(group.items())), similarity=DEFAULT_SIMILARITY)[0] \
            if signature else None
        if kind:
            return kind
    return None


def _forms_apart(root, index, starters):
    """
    fn(page folder, its report index entry) -> the type starters (labels) whose form differs from the page's as the
    crawl keeps two forms apart (page_types.different_forms, NEW-90): with the rules each starter's crawl recorded
    (its page_type_choice; a crawl from before the rule: none). A page's form is its report's page_form, else made
    from its first scan, read only when a starter's rules keep forms apart.
    """

    from crawl_signatures import form_of
    from page_types import different_forms, rules_described

    folders = {known["label"]: folder_name for folder_name, known in index.items() if known.get("label")}
    rules = {label: rules_described(((index[folders[label]].get("page_type_choice") or {}).get("rules")))
             for label in starters}
    rules = {label: kept for label, kept in rules.items() if kept is not None and kept.forms_apart}
    forms = {}

    def form(folder_name, known):
        if folder_name not in forms:
            page = Path(root) / folder_name
            forms[folder_name] = known.get("page_form") or form_of(page, {}, words=_crawl_words_of(page))
        return forms[folder_name]

    def apart(folder_name, known):
        if not rules or not form(folder_name, known):
            return set()
        return {label for label, kept in rules.items()
                if different_forms(form(folder_name, known), form(folders[label], index[folders[label]]), kept)}

    return apart


def _corrections_said(root, index, untyped, rules, kept):
    """
    {untyped page label: (apart, joined)} - what a person's corrections (site.page_types.not_one_type / one_type)
    say of each page typed here and the crawl's types (page_types.TypeRules.verdicts, as every way in reads them,
    NEW-226). The corrections: `rules` given (type_corrections.retype's), else those kept for this crawl with its
    corrected types (type_corrections.kept_rules: an older file's pairs derived, NEW-232), else those its pages
    recorded (their page_type_choice). A page's URL template is its site.json entry's, as the crawl grouped it, else
    made from its URL; {} when no correction is set.
    """

    from page_types import recorded_corrections

    if not untyped:
        return {}
    entries = {entry["folder"]: entry for entry in CrawlStore(root).read_json(SITE, []) or []
               if isinstance(entry, dict) and entry.get("folder")}
    template_of = type_corrections._template_of(root, {})       # the routes the crawl learned
    templates = {folder_name: (entries.get(folder_name) or {}).get("template")
                 or template_of((entries.get(folder_name) or {}).get("url") or known.get("entry_url") or "")
                 for folder_name, known in index.items()}
    if rules is None and kept:
        rules = type_corrections.kept_rules(        # the crawl's pages with their corrected types (index)
            kept, {folder_name: template for folder_name, template in templates.items()
                   if not folder_name.startswith(CAPTURED_PREFIX)},
            {folder_name: known.get("page_type") for folder_name, known in index.items()})
    elif rules is None:
        rules = recorded_corrections((known.get("page_type_choice") or {}).get("rules") for known in index.values())
    if rules is None or not (rules.apart or rules.together):
        return {}
    types = {}
    for folder_name, known in index.items():
        if known.get("page_type"):
            types.setdefault(known["page_type"], set()).add(templates[folder_name])
    return {label: rules.verdicts(templates[folder_name], types) for label, (folder_name, _) in untyped.items()}


def _first_url(root, folder_name, report):
    """The URL a page's first state shows: its entry URL, a journey page's from its states (its entry URL is
    where the journey started)."""

    if not report.get("journey"):
        return report.get("entry_url")
    try:
        states = PageFiles(Path(root) / folder_name).load(STATES)
    except (OSError, ValueError):
        return None
    return (states[0] or {}).get("url") if isinstance(states, list) and states else None


def _captured_matches(root, index, reports, captured, named_kinds=False):
    """
    {captured label: the page type it takes} for the untyped captured pages with a URL (captured: {label: its
    report}): the type of the crawled page it is (page_match.crawled_page), else of another captured page at its URL
    (two snapshots of one page not crawled share one type: the first one's), else its own (its label). named_kinds:
    the crawl's kinds carry the controls' names (site.page_types.signature): a page at a URL the crawl does not have
    is then left out here, compared by its controls (_alike_type) - names tell screens apart, kinds alone do not.
    """

    from page_match import crawled_page       # here: only a crawl with captured pages needs it
    folders = {known["label"]: folder_name for folder_name, known in index.items() if known.get("label")}
    crawled, snapshots, out = [], [], {}
    for label, known in reports.items():
        if not known.get("page_type") or label in captured:
            continue
        page = {"key": label, "url": _first_url(root, folders.get(label, label), known),
                "signature": known.get("page_signature")}
        (snapshots if label.startswith(CAPTURED_PREFIX) else crawled).append(page)
    for label in sorted(captured):
        known = captured[label]
        url, signature = known.get("entry_url"), known.get("page_signature")
        if not url:
            continue          # no URL to match: compared by its controls (_alike_type)
        match = crawled_page(url, signature, crawled, routes=True)
        if match:
            out[label] = reports[match].get("page_type") or match
            continue
        match = crawled_page(url, signature, snapshots, routes=True)
        if match:
            out[label] = reports[match].get("page_type") or match
        elif not named_kinds:
            out[label] = label    # a few kinds without names say nothing of which screen it is: a type of its own
            snapshots.append({"key": label, "url": url, "signature": signature})
    return out


def captured_name(page_folder):
    """
    A captured page like no type: its title's own part (without the part the site's titles share: the crawl's
    page_names.json affixes - 'Example - Online Store' is no page's name), else its URL path's, else CAPTURED_NAME.
    """

    try:
        meta = PageFiles(Path(page_folder)).load(scan_name(1)).get("meta") or {}
    except (OSError, ValueError, AttributeError):
        meta = {}
    try:
        affixes = (CrawlStore(Path(page_folder).parent).read_json(page_names.NAMES_FILE, {}) or {}).get("affixes")
    except (OSError, ValueError, AttributeError):
        affixes = None
    title = page_names.without_affixes(str(meta.get("title") or "").strip(), affixes)
    for name in (title, url_type_name(meta.get("url"))):
        name = without_numbers(name)
        if name and not is_raw_name(name):
            return name
    return CAPTURED_NAME


def first_state_path(page_folder):
    """The URL path of a crawled page's first state (states.json), or None."""

    try:
        states = PageFiles(Path(page_folder)).load(STATES)
    except (OSError, ValueError):
        return None
    url = (states[0] or {}).get("url") if isinstance(states, list) and states else None
    return urlparse(url).path.rstrip("/") or "/" if url else None


def popup_controls(scans):
    """
    The controls the crawl closed popups with (crawl_report
    "popups_closed") on the pages these scans are of, most used first: a
    generated click closes a popup covering its element with one of them.
    """

    counts = {}
    for page_folder in dict.fromkeys(Path(scan).parent.parent for scan in scans):
        report_file = PageFiles(page_folder).path(REPORT)
        try:
            closed = PageFiles(page_folder).load(REPORT).get("popups_closed") or [] \
                if report_file.exists() else []
        except (OSError, ValueError):
            continue
        for popup in closed:
            control = str(popup.get("control") or "").strip().lower()
            if control and control not in POPUP_FALLBACKS:
                counts[control] = counts.get(control, 0) + 1
    return sorted(counts, key=lambda control: -counts[control])


def captured_popups(crawl):
    """
    The controls discovery runs found closing a popup that covered a step
    (the "popups_closed" of the crawl's captured pages, save_captured): a
    popup a test met that the crawl did not; most found first.
    """

    pages = [PageFiles(page).path(scan_name(1)) for root in crawl_roots(crawl)
             for page in CrawlStore(root).pages_named(f"{CAPTURED_PREFIX}*") if page.is_dir()]
    return popup_controls(pages)


def page_types(folder, ids=None, only=None, keep=False, corrected=None, rules=None):
    """
    {page label: page type name} for a crawl output. A "-popups" or
    "-first-visit" page is its page's type.
    ids: a dict given, filled with {page label: page type id} (the key in page_types.json).
    only: page labels to type (a page just added: a capture); the other pages are not typed again,
    and only these labels are returned. keep: the crawler's own call: each crawl root's page_types.json
    is written / updated and report_index keeps its cache file. A build reads the crawl, never
    writes into it: its types are made in memory (NEW-173, as NEW-135 for the report index).
    corrected: {page folder: type id, or None: typed again} over what the reports say (type_corrections.retype);
    None: the corrected types kept for this crawl (type_corrections.load: a person's corrections, NEW-217), with
    their names - never in the crawler's own call that types its whole crawl (keep without only), which types it
    with the corrections itself; a page typed alone (a capture, link_captured) takes the corrected type of the
    crawled page it is (NEW-226), as a build reads it.
    rules: the page-type rules with a person's corrections (type_corrections.retype's); None: those kept with the
    corrected types, else those the crawl's pages recorded. Every page typed here (one the crawl left untyped, a
    capture) reads them (_corrections_said): it never joins a type a person split it from, and joins the one they
    joined it to whatever its controls (NEW-226).
    """

    only = set(only) if only is not None else None
    labels = {}
    for root in crawl_roots(folder):
        index = report_index(root, keep=keep)
        kept = type_corrections.load(root) if corrected is None and (only is not None or not keep) else None
        fixed, fixed_names = (corrected or {}, {}) if kept is None else (kept["types"], kept.get("names") or {})
        index = type_corrections.with_types(index, fixed)
        reports = {known["label"]: known for known in index.values() if known.get("label")}
        if not reports:
            continue
        # The app's part of the labels: a captured page's label has none.
        prefix = os.path.commonprefix([label for label in reports if not label.startswith(CAPTURED_PREFIX)]
                                      or list(reports))
        prefix = prefix[:prefix.rfind("_") + 1] if "_" in prefix else ""

        # The pages that started a type: what an untyped page is compared with.
        starters = {label: set(known["page_signature"]) for label, known in reports.items()
                    if known.get("page_type") == label and known.get("page_signature")}
        # An untyped page: the type its controls are like, else the type of
        # another untyped page at its URL path (a bag opened on a product
        # page is that product page, its extra controls notwithstanding).
        untyped = {known["label"]: (folder_name, known) for folder_name, known in index.items()
                   if known.get("label") and not known.get("page_type") and (only is None or known["label"] in only)}
        captured = {label for label, (folder_name, _) in untyped.items() if folder_name.startswith(CAPTURED_PREFIX)}
        # Signatures are compared like with like: made with the same parts (site.page_types.signature).
        made_with = {label: tuple(reports[label].get("page_signature_parts") or ()) for label in starters}
        # A captured page (a snapshot) is the crawled page of its URL (page_match: its identity, else its URL
        # template; the closest state among several) and takes that page's type (NEW-201); at a URL no crawled
        # page has, a type of its own (named after its title or URL path) - never a look-alike of another URL.
        matched = _captured_matches(root, index, reports, {label: untyped[label][1] for label in captured},
                                    any("name" in parts for parts in made_with.values()))   # () : the default kinds
        apart = _forms_apart(root, index, starters)
        said = _corrections_said(root, index, untyped, rules, kept)
        away = lambda label: said[label][0] if label in said else set()     # types a person split it from

        def placed(label, folder_name, known):
            if label in said and said[label][1]:
                return said[label][1][0]        # a person joined it to that type: whatever its controls
            if label in matched:
                return matched[label] if matched[label] not in away(label) else None
            return _alike_type(Path(root) / folder_name, known, label in captured, starters, made_with,
                               apart(folder_name, known) | away(label))

        alike = {label: placed(label, folder_name, known) for label, (folder_name, known) in untyped.items()}
        paths = {label: first_state_path(Path(root) / folder_name) for label, (folder_name, _) in untyped.items()}
        for label in untyped:
            if not alike[label] and paths[label]:
                alike[label] = next((alike[other] for other in sorted(untyped)
                                     if alike[other] and paths[other] == paths[label]
                                     and alike[other] not in away(label)), None)
        # A captured page at a typed page's URL path is that page (a search
        # run again, a listing reached by another link).
        index_folders = {known["label"]: folder_name for folder_name, known in index.items() if known.get("label")}
        starter_paths = {}

        def starter_path(label):
            if label not in starter_paths:      # read when needed: a crawl has many types
                starter_paths[label] = first_state_path(Path(root) / index_folders[label])
            return starter_paths[label]

        for label in captured:
            if not alike[label] and paths[label]:
                alike[label] = next((starter for starter in sorted(starters)
                                     if starter not in away(label) and starter_path(starter) == paths[label]), None)

        def type_of(label):
            for suffix in (POPUPS_SUFFIX, FIRST_VISIT_SUFFIX):
                if label.endswith(suffix) and label[:-len(suffix)] in reports:
                    label = label[:-len(suffix)]
            known = reports[label]
            if known.get("page_type"):
                return known["page_type"]
            return alike.get(label) or label

        store = CrawlStore(root)
        # page_names and a page typed alone write it too (ARC-23); a build only reads it (written whole by a rename)
        with store.locked(PAGE_TYPES) if keep else contextlib.nullcontext():
            names = store.load_json(PAGE_TYPES) if store.exists(PAGE_TYPES) else {}
            changed = not store.exists(PAGE_TYPES)
            seen = segments_seen([known.get("entry_url") for known in reports.values()]
                                 + [entry.get("example") for entry in names.values() if isinstance(entry, dict)])
            folders = {known["label"]: folder_name for folder_name, known in index.items() if known.get("label")}

            def type_path(type_id):
                # The URL path a type's first page shows (a journey page's
                # entry URL is where its journey started, not the page).
                path = first_state_path(Path(root) / folders[type_id]) if type_id in folders else None
                if not path and (names.get(type_id) or {}).get("example"):
                    path = urlparse(names[type_id]["example"]).path.rstrip("/") or "/"
                return path

            for label, report in reports.items():
                if only is not None and label not in only:
                    continue
                type_id = type_of(label)
                entry = names.setdefault(type_id, {})
                checkpoint = (report.get("journey") or {}).get("checkpoint") if type_id == label else None
                if checkpoint and entry.get("name") == code_type_name(type_id, prefix, seen):
                    entry.pop("name")    # the name by code before journey pages were named after their checkpoint
                if is_raw_name(entry.get("name")):
                    entry.pop("name")    # a page folder kept as its name (a page scanned alone): named by code
                if re.search(r"\d", str(entry.get("name") or "")) and entry["name"] in (entry.get("code_name"),
                                                                                      entry.get("model_name")):
                    entry.pop("name")    # a name with a number, by code or the model: made again without
                    entry.pop("model_name", None)
                if entry.get("name") and entry["name"] in (entry.get("code_name"), entry.get("model_name")) and \
                        without_id_letters(str(entry["name"]).split(), seen) != str(entry["name"]).split():
                    entry.pop("name")    # named from an ID's letters before ('A aa Bde e bd f', NEW-201): made again
                    entry.pop("model_name", None)
                if not entry.get("name"):
                    # Two types never get one name by code, unless they show
                    # one URL path (the same page reached two ways: a journey
                    # and the site crawl) - a name given twice in the file is
                    # meant: those types share a page. A journey's page like
                    # no other is named after its checkpoint; a page named
                    # after a long URL, after the URL's last path segment.
                    base = code_type_name(checkpoint, evidence=seen) if checkpoint else code_type_name(type_id, prefix, seen)
                    if not checkpoint and (len(base.split()) > 5 or base == type_id):     # long, or no words of its own
                        base = url_type_name(entry.get("example") or report.get("entry_url"), seen) or base
                    if type_id in captured:
                        base = captured_name(Path(root) / folders[type_id])
                    path = type_path(type_id)
                    owners = {}
                    for key, other in names.items():
                        if key != type_id and isinstance(other, dict) and other.get("name"):
                            owners.setdefault(other["name"], []).append(key)
                    taken = {name for name, keys in owners.items()
                             if not (path and all(type_path(key) == path for key in keys))}
                    hints = [code_type_name(segment, evidence=seen) for segment in reversed((path or "").split("/")) if segment]
                    name = distinct_name(base, taken, hints)
                    entry["name"] = entry["code_name"] = name    # code_name: a person's later edit is told apart
                    changed = True
                if label == type_id and not entry.get("example"):
                    entry["example"] = report.get("entry_url")
                    changed = True
            # A captured page that joined a type (or is gone) leaves no type of its own.
            used = {type_of(label) for label in reports}
            for key in [key for key, entry in names.items() if key.startswith(CAPTURED_PREFIX) and key not in used
                        and isinstance(entry, dict) and entry.get("name") in (entry.get("code_name"), None)]:
                names.pop(key)
                changed = True
            if changed and keep:
                store.write_json(PAGE_TYPES, names)
        typed = [label for label in reports if only is None or label in only]
        named = lambda label: fixed_names.get(type_of(label)) or names[type_of(label)]["name"]
        labels.update({label: named(label) for label in typed})
        if ids is not None:
            ids.update({label: type_of(label) for label in typed})
        # A page scanned alone (a browser tab, crawler --url) names its
        # scans' page by its folder, not its label: that name too.
        for label, folder_name in folders.items():
            if folder_name != label and folder_name not in reports and (only is None or label in only):
                labels.setdefault(folder_name, named(label))
    return labels


def main(argv=None):
    parser = argparse.ArgumentParser(description="Choose a test's scans from a crawl output folder.")
    parser.add_argument("crawl")
    parser.add_argument("test_case", nargs="?")
    parser.add_argument("--link-captured", action="store_true",
                        help="add the crawl's captured pages (discovery runs) to its links and page types; no test")
    args = parser.parse_args(argv)
    if args.link_captured:
        print(f"{link_captured_pages(args.crawl)} captured page(s) added to the links of {args.crawl}")
        return 0
    if not args.test_case:
        parser.error("test_case is needed (or --link-captured)")

    test_case = normalize_test_case(_read(args.test_case))
    scans, route, unmatched, bindings, decisions = select_for_test(test_case, args.crawl)
    for line in route:
        print(line)
    for binding in bindings:
        print(f"step {binding['step']}: element {binding['key']} in {binding['scan']}")
    for decision in decisions:
        kind = f" ({decision['kind']})" if decision.get("kind") else ""
        print(f"step {decision['step']}: {'DATA ' if decision['data'] else 'label'} "
              f"{decision['value']!r}{kind} - {decision['reason']}")
    print(f"{len(scans)} scans:")
    for scan in scans:
        print(f"  {scan}")
    if unmatched:
        print(f"WARNING steps in no crawled state: {unmatched}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
