"""
Stable selectors derived from a scan, for an element whose recorded
selectors are all fragile (a css path, an xpath, a class other elements
share) or unusable (an accessible name holding an icon font's glyph, a
Playwright-internal text selector).

The scan already holds what a stable selector needs - the element's role,
accessible name, text, classes and attributes, and every other element
of the page - so no model is asked. Each candidate is checked against
the scan's elements and kept only when exactly one element fits it:

    role      role=button[name="Add to cart"]            the name without
              icon glyphs; matched as Playwright does without "exact"
              (case-insensitive, a part of the name)
    data      button[data-testid="buy"]                  a data-* attribute
              with a plain value (no path, no spaces, no generated marks)
    class     button.add-to-cart                         a class no other
              element of that tag has
    class-text li.address-item:has-text("12 Main Street")
              a shared class narrowed by the element's own text (a text
              item, no role)
    anchored  #shipping-form >> li.address-item:has-text("...")
              one of these inside the element's nearest ancestor with a
              plain id (its css path starts there) - when none of the
              above is unique by itself (the same item in two forms)
    ... >> nth=0  the first of several when which one is acted on does
              not matter: identical copies (every element the selector
              fits has the element's text and its place on the page, a
              widget rendered twice) or links to the same place (every
              one has the element's href, a menu's link repeated in the
              footer)

Not stable (GAP-14): a value that looks like data - a date, a time, an
email, a long number or amount, an id, long hex (crawl_words.json
"data_values", rules a config's words may add to) - in a role name or a
data attribute: it changes with the data. An item's text holding one (a
saved address) still tells the item apart: kept, marked "holds_data" and
ranked after every other candidate. A selector
that depends on the element's text (role, class-text) is marked with
the page's language ("depends_on_text", "language"); a selector that does
not is preferred when equally stable.

In a frame: the element is matched among the elements of its own frame
(element.frame, the frame path "iframe#a >>> iframe#b"); a pruned element
whose selectors carry the frame path gets it on its derived ones too, a
raw scan element keeps them without it (dom_pruner adds it). In an open
shadow root: Playwright's css and role selectors (and the Browser
library's) pierce open shadow roots, so the same forms find it from the
page; the element has no xpath, so it is derived offline only.

Checked on every state of the page (check_states, by the crawler when a
page is crawled): a derived selector is dropped from an element when, in
any state of the page that has the element (same key), it does not find
exactly that element; kept ones say on how many states they held
("states").

Checked on the live page (check_live, by the crawler after each scan):
the scan records the page's controls and headings, not every element of
the DOM, so a class or text selector unique among them could still fit
an element the scan left out. While the page is open each candidate is
counted with Playwright and kept only when it finds exactly this element
(or, for the first of several, copies or links to the same place). A
candidate shared with other elements is also tried inside the element's
region - its nearest header, nav, main, footer, aside, form, dialog or
section - as "region >> selector". The result is stored on the scan
element as "derivedSelectors" (an empty list when none holds); the
pruner takes those instead of deriving again.

Usage:
    from stable_selectors import add_derived, derive, count_matches, check_live
    add_derived(elements)            # dom_pruner: the scan's normalized elements, in place
    derive(element, scan_elements)   # candidates for one element (offline)
    derived_for(element, scan_elements)  # the live-checked ones when the crawler stored them, else derive()
    check_live(page, scan)           # crawler: candidates checked on the open page, stored on the scan
    check_states(scans)              # crawler: a page's scans; derived selectors that fail in a state dropped
    count_matches(selector, scan_elements)   # None: not a derived selector
"""

import functools
import re
import time

import dated_values
from qe_common import PRIVATE_USE_PATTERN, SELECTOR_KIND_PRIORITY, GENERATED_MARKS, selector_kind_rank


# ============================================================
# Configuration
# ============================================================

MAX_DERIVED = 4                      # candidates added to one element
MAX_TEXT = 60                        # characters of text in a class-text selector
FRAGILE_FROM = SELECTOR_KIND_PRIORITY["class"]   # an element whose best rank is this or worse gets candidates
FRAME_HOP = ">>>"
FIRST = dated_values.pick_form("first")   # the maps' form of the first match
PLAIN_VALUE = re.compile(r"^[\w\-:.]{1,60}$")
CSS_IDENT = re.compile(r"^-?[A-Za-z_][\w\-]*$")
TAG = re.compile(r"^[a-z][a-z0-9\-]*$")

LIVE_FIELD = "derivedSelectors"      # on a scan element: the candidates check_live found holding
LIVE_BUDGET_MS = 3000                # live checks of one scan; elements left over are derived offline
LIVE_MAX_MATCHES = 50                # matches of one candidate looked at
MAX_SCOPES = 3                       # regions around an element tried
MAX_SCOPED = 3                       # shared candidates tried inside each region

ROLE_SELECTOR = re.compile(r'^role=([\w\-]+)\[name="((?:[^"\\]|\\.)*)"\]$')
ATTR_SELECTOR = re.compile(r'^([a-z][a-z0-9\-]*)\[([\w\-:]+)="((?:[^"\\]|\\.)*)"\]$')
CLASS_SELECTOR = re.compile(r"^([a-z][a-z0-9\-]*)\.(-?[A-Za-z_][\w\-]*)$")
ANCHORED_SELECTOR = re.compile(r"^#(-?[A-Za-z_][\w\-]*) >> (.+)$")
ANCHOR_IDS = re.compile(r"#(-?[A-Za-z_][\w\-]*)")
CLASS_TEXT_SELECTOR = re.compile(r'^([a-z][a-z0-9\-]*)\.(-?[A-Za-z_][\w\-]*):has-text\("((?:[^"\\]|\\.)*)"\)$')
TEXT_KINDS = ("role", "class-text", "anchored-role")     # selectors that hold the element's text


@functools.lru_cache(maxsize=8)
def _compiled_rules(extra=None):
    """
    (one pattern of the data-value rules or None, notes): crawl_words.json "data_values" and extra, a JSON of a
    config's own. A rule that is not a valid pattern is skipped with a note (GAP-37): the others still apply.
    """

    import json
    from page_names import word_lists
    rules = word_lists({"words": {"data_values": json.loads(extra)}} if extra else None).get("data_values") or {}
    patterns, notes = [], []
    for name, rule in (rules.items() if isinstance(rules, dict) else ()):
        if not rule:
            continue
        try:
            re.compile(f"(?:{rule})", re.IGNORECASE)
        except (re.error, TypeError) as error:
            notes.append(f"the data-value rule '{name}' is not a valid pattern ({error}): skipped, the other "
                         "rules still apply")
            continue
        patterns.append(str(rule))
    pattern = re.compile("|".join(f"(?:{p})" for p in patterns), re.IGNORECASE) if patterns else None
    return pattern, tuple(notes)


def _rules_key(rules):
    import json
    return json.dumps(rules, sort_keys=True, default=str) if rules else None


def _data_rules(extra=None):
    """The data-value rules (crawl_words.json "data_values"), one pattern; extra: a JSON of a config's own."""

    return _compiled_rules(extra)[0]


def data_rule_notes(rules=None):
    """Notes on the data-value rules skipped as not valid patterns (rules: {name: regex} a config adds)."""

    return list(_compiled_rules(_rules_key(rules))[1])


def holds_data(value, rules=None):
    """Whether a value looks like data (a date, an email, a long number, an id, long hex): not a lasting name.
    rules: {name: regex} a config adds to the shipped ones."""

    pattern = _data_rules(_rules_key(rules))
    return bool(pattern and value and pattern.search(str(value)))


# ============================================================
# Element facts (a raw scan element or a dom_pruner one)
# ============================================================

def clean_text(value):
    """Text without icon glyphs, whitespace collapsed."""

    return " ".join(PRIVATE_USE_PATTERN.sub(" ", str(value or "")).split())


def facts(entry):
    """{tag, role, name, text, classes, attributes, href, framed, ...} of a scan element in either format."""

    element = entry.get("element") if isinstance(entry.get("element"), dict) else {}
    merged = {**entry, **element}
    attributes = merged.get("attributes") if isinstance(merged.get("attributes"), dict) else {}
    classes = merged.get("classes") if isinstance(merged.get("classes"), list) else \
        str(attributes.get("class") or "").split()
    selectors = merged.get("selectors") if isinstance(merged.get("selectors"), list) else []
    frame = str(merged.get("frame") or "")
    prefixed = bool(frame) and any(isinstance(s, dict) and str(s.get("selector") or "").startswith(frame + " " + FRAME_HOP)
                                   for s in selectors)
    if not frame:
        hops = [str(s.get("selector")).rsplit(FRAME_HOP, 1)[0].strip() for s in selectors
                if isinstance(s, dict) and FRAME_HOP in str(s.get("selector") or "")]
        frame, prefixed = (hops[0], True) if hops else ("", False)
    css_path = str(merged.get("cssPath") or merged.get("css_path") or "")
    return {
        "key": entry.get("key"),
        # The frame path the element is in ("" on the page itself); prefixed: its selectors start with it.
        "frame": frame, "prefixed": prefixed, "shadow": bool(merged.get("inShadowDom")),
        "ids": ANCHOR_IDS.findall(css_path),
        "rect": tuple((merged.get("rect") or {}).get(k) for k in ("x", "y", "width", "height"))
        if isinstance(merged.get("rect"), dict) else None,
        "tag": str(merged.get("tag") or "").lower(),
        "role": str(merged.get("role") or "").lower(),
        "name": clean_text(merged.get("accessibleName") or merged.get("accessible_name")),
        "text": clean_text(merged.get("text")),
        "href": str(merged.get("href") or attributes.get("href") or ""),
        "xpath": str(merged.get("xpath") or ""),
        "classes": [c for c in classes if isinstance(c, str)],
        "attributes": attributes,
        "selectors": selectors,
        # Checked on the live page by the crawler (check_live): not derived again.
        "live": LIVE_FIELD in merged or bool(merged.get("derived_live")),
    }


def _quote(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _unquote(value):
    return re.sub(r"\\(.)", r"\1", value)


def _real_href(href):
    """A link's href that names a place: not empty, not a jump inside the page, not a script."""

    return bool(href) and not href.startswith("#") and not href.lower().startswith("javascript:")


# ============================================================
# Matching (offline, on the scan's elements)
# ============================================================

def _fits(selector, f):
    """Whether a derived selector fits one element's facts; None: not a derived selector."""

    m = ANCHORED_SELECTOR.match(selector)
    if m:
        inner = _fits(m.group(2), f)
        return None if inner is None else inner and m.group(1) in f.get("ids", [])
    m = ROLE_SELECTOR.match(selector)
    if m:
        return f["role"] == m.group(1).lower() and _unquote(m.group(2)).lower() in f["name"].lower()
    m = CLASS_TEXT_SELECTOR.match(selector)
    if m:
        return f["tag"] == m.group(1) and m.group(2) in f["classes"] \
            and clean_text(_unquote(m.group(3))).lower() in (f["text"] or f["name"]).lower()
    m = ATTR_SELECTOR.match(selector)
    if m:
        return f["tag"] == m.group(1) and str(f["attributes"].get(m.group(2))) == _unquote(m.group(3))
    m = CLASS_SELECTOR.match(selector)
    if m:
        return f["tag"] == m.group(1) and m.group(2) in f["classes"]
    return None


def count_matches(selector, elements):
    """How many of the scan's elements fit a derived selector; None when it is not one."""

    if isinstance(selector, str) and selector.endswith(FIRST):       # the first of several: one, when any
        count = count_matches(selector[:-len(FIRST)], elements)
        return None if count is None else min(count, 1)
    frame, selector = _split_frame(selector) if isinstance(selector, str) else ("", selector)
    if not isinstance(selector, str) or _fits(selector, {"tag": "", "role": "", "name": "", "text": "", "ids": [],
                                                         "classes": [], "attributes": {}}) is None:
        return None
    pool = [facts(e) for e in elements if isinstance(e, dict)]
    return sum(1 for f in pool if f["frame"] == frame and _fits(selector, f))


def _split_frame(selector):
    """'iframe#a >>> iframe#b >>> button.x' -> ('iframe#a >>> iframe#b', 'button.x'); no frame: ('', selector)."""

    if FRAME_HOP not in selector:
        return "", selector
    frame, inner = selector.rsplit(FRAME_HOP, 1)
    return " ".join(frame.split()), inner.strip()


# ============================================================
# Deriving
# ============================================================

def best_rank(f):
    ranks = [selector_kind_rank(s) for s in f["selectors"] if isinstance(s, dict)]
    ranks = [r for r in ranks if r is not None]
    return min(ranks) if ranks else None


def needs_derived(entry):
    """An element whose recorded selectors are all fragile (or none is usable), not checked live already."""

    f = facts(entry)
    rank = best_rank(f)
    return not f["live"] and (rank is None or rank >= FRAGILE_FROM)


def _candidates(f, rules=None):
    tag = f["tag"]
    if not TAG.match(tag):
        return
    if f["role"] and f["name"] and not holds_data(f["name"], rules):
        yield "role", f'role={f["role"]}[name="{_quote(f["name"])}"]'
    for attr, value in f["attributes"].items():
        if str(attr).startswith("data-") and isinstance(value, str) and PLAIN_VALUE.match(value) \
                and not GENERATED_MARKS.search(value) and not holds_data(value, rules):
            yield "data", f'{tag}[{attr}="{_quote(value)}"]'
    # The most specific classes first; one repeating the tag name says nothing.
    classes = sorted((c for c in f["classes"] if CSS_IDENT.match(c) and not GENERATED_MARKS.search(c)
                      and c.lower() != tag), key=lambda c: -len(c))
    for cls in classes:
        yield "class", f"{tag}.{cls}"
    text = f["text"] or f["name"]
    if not f["role"] and text:
        short = text[:MAX_TEXT].rsplit(" ", 1)[0] if len(text) > MAX_TEXT else text
        for cls in classes:
            yield "class-text", f'{tag}.{cls}:has-text("{_quote(short)}")'


def _entry(selector, kind, **extra):
    return {"selector": selector, "kind": kind, "unique": True, "derived": True, **extra}


def _text_bound(entry, language=None):
    """The entry marked when it holds the element's text: it works in that language only."""

    if entry["kind"] in TEXT_KINDS or ":has-text(" in entry["selector"]:
        entry["depends_on_text"] = True
        if language:
            entry["language"] = language
    return entry


def _ranked(entries):
    """The most stable kinds first; of equally stable ones, those that do not hold the element's text; an item's
    text holding data last of all."""

    return sorted(entries, key=lambda s: (bool(s.get("holds_data")),
                                          SELECTOR_KIND_PRIORITY.get(s["kind"], len(SELECTOR_KIND_PRIORITY)),
                                          bool(s.get("depends_on_text"))))


def _data_bound(entry, rules=None):
    """An item's text selector (class-text) whose text holds data (an address, an order number): kept - the item is
    told apart by it - but marked, and ranked after every other."""

    selector = entry["selector"][:-len(FIRST)] if entry["selector"].endswith(FIRST) else entry["selector"]
    m = CLASS_TEXT_SELECTOR.match(selector.split(" >> ")[-1])
    if m and holds_data(_unquote(m.group(3)), rules):
        entry["holds_data"] = True
    return entry


def _derive(f, pool, rules=None, language=None):
    """(derived entries, the candidates fitting the element and others too) for one element's facts."""

    recorded = {s.get("selector") for s in f["selectors"] if isinstance(s, dict)}
    out, seen, shared = [], set(), []
    pool = [other for other in pool if other["frame"] == f["frame"]]     # its own frame's elements

    def fitting(selector):
        return [other for other in pool if _fits(selector, other)]

    for kind, selector in _candidates(f, rules):
        if selector in seen or selector in recorded:
            continue
        seen.add(selector)
        if not _fits(selector, f):
            continue
        if len(fitting(selector)) == 1:
            out.append(_entry(selector, kind))
        else:
            shared.append((kind, selector))
    if not out:
        # None unique by itself: inside the nearest ancestor with a plain id.
        anchor = next((i for i in f["ids"] if not GENERATED_MARKS.search(i)), None)
        for kind, selector in shared if anchor else []:
            anchored = f"#{anchor} >> {selector}"
            if _fits(anchored, f) and len(fitting(anchored)) == 1:
                out.append(_entry(anchored, "anchored-role" if kind == "role" else "anchored"))
    if not out:
        # Still none: the first of several, when which one is acted on does not matter.
        for kind, selector in shared:
            fits = fitting(selector)
            if len(fits) < 2:
                continue
            if f["rect"] and all(o["rect"] == f["rect"] and (o["text"] or o["name"]) == (f["text"] or f["name"])
                                 for o in fits):
                out.append(_entry(selector + FIRST, kind, copies=len(fits)))      # one widget drawn twice
                break
            if _real_href(f["href"]) and all(o["href"] == f["href"] for o in fits):
                out.append(_entry(selector + FIRST, kind, same_target=len(fits)))  # links to the same place
                break
    out = _ranked([_data_bound(_text_bound(entry, language), rules) for entry in out])
    if f["prefixed"]:
        # A pruned element's selectors find it from the page through its frames: so do the derived ones.
        out = [{**entry, "selector": f"{f['frame']} {FRAME_HOP} {entry['selector']}"} for entry in out]
    return out[:MAX_DERIVED], shared


def derive(entry, elements, rules=None, language=None):
    """
    Selector entries {"selector", "kind", "unique": True, "derived": True}
    for one element, each fitting exactly one element of the scan (of its
    own frame), at most MAX_DERIVED, the most stable kinds first; one that
    holds the element's text is marked (depends_on_text, language).
    """

    return _derive(facts(entry), [facts(e) for e in elements if isinstance(e, dict)], rules, language)[0]


def derived_for(entry, elements):
    """The element's live-checked candidates when the crawler stored them, else derive()."""

    element = entry.get("element") if isinstance(entry.get("element"), dict) else entry
    if isinstance(element.get(LIVE_FIELD), list):
        return [s for s in element[LIVE_FIELD] if isinstance(s, dict) and s.get("selector")]
    return derive(entry, elements)


def add_derived(elements, rules=None, language=None):
    """The scan's elements whose selectors are all fragile get derived ones (in place). Returns how many did."""

    pool = [facts(e) for e in elements if isinstance(e, dict)]
    changed = 0
    for entry in elements:
        if isinstance(entry, dict) and needs_derived(entry):
            extra = _derive(facts(entry), pool, rules, language)[0]
            if extra:
                target = entry["element"] if isinstance(entry.get("element"), dict) else entry
                target["selectors"] = list(target.get("selectors") or []) + extra
                changed += 1
    return changed


# ============================================================
# Checked on the live page (crawler)
# ============================================================

# Run on a candidate's matches: is the element (found by its recorded
# xpath) among them, their hrefs, texts and places, and the element's
# regions.
_LIVE_SCRIPT = r"""(els, [xpath, maxMatches, maxScopes]) => {
  const me = document.evaluate(xpath, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const TAGS = new Set(['header', 'nav', 'main', 'footer', 'aside', 'form', 'dialog', 'section']);
  const ROLES = new Set(['banner', 'navigation', 'main', 'contentinfo', 'complementary', 'form', 'search', 'dialog',
                         'region', 'menu', 'menubar', 'tablist', 'toolbar', 'listbox']);
  const plain = (v) => /^[A-Za-z][\w-]{0,40}$/.test(v) && !/\d/.test(v);
  const label = (v) => v && v.length <= 40 && !/["\\\n]/.test(v);
  const scopes = [];
  for (let n = me && me.parentElement; n && n !== document.body && scopes.length < maxScopes; n = n.parentElement) {
    const tag = n.tagName.toLowerCase(), role = n.getAttribute('role') || '', aria = n.getAttribute('aria-label') || '';
    if (!TAGS.has(tag) && !ROLES.has(role)) continue;
    if (n.id && plain(n.id)) scopes.push('#' + n.id);
    else if (label(aria)) scopes.push(`${tag}[aria-label="${aria}"]`);
    else if (ROLES.has(role)) scopes.push(`${tag}[role="${role}"]`);
    else scopes.push(tag);
  }
  const place = (e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round).join(','); };
  return { found: !!me, count: els.length, scopes,
           matches: els.slice(0, maxMatches).map((e) => ({ ours: e === me, href: e.getAttribute('href') || '',
                                                           text: norm(e.textContent), place: place(e) })) };
}"""


def _probe(page, selector, xpath, frame=""):
    """What the open page says about a candidate (inside the element's frame path), or None (an invalid
    selector, a page gone)."""

    try:
        for hop in frame.split(FRAME_HOP) if frame else ():
            page = page.frame_locator(hop.strip())
        return page.locator(selector).evaluate_all(_LIVE_SCRIPT, [xpath, LIVE_MAX_MATCHES, MAX_SCOPES])
    except Exception:
        return None


def _holds(probe, f, first_of=False):
    """
    Whether a probed candidate finds the element: exactly it, or (first_of)
    the first of several that are copies of it or links to its place.
    Returns the entry extras for a first-of candidate, True, or False.
    """

    if not probe or not probe.get("found") or not any(m["ours"] for m in probe["matches"]):
        return False
    if probe["count"] == 1:
        return not first_of
    if not first_of or probe["count"] > len(probe["matches"]):
        return False
    if _real_href(f["href"]) and all(m["href"] == f["href"] for m in probe["matches"]):
        return {"same_target": probe["count"]}
    # Copies: the same text in the same place (not the same button of several products).
    if len({(m["text"], m["place"]) for m in probe["matches"]}) == 1:
        return {"copies": probe["count"]}
    return False


def _live_for(page, f, pool, deadline, rules=None, language=None):
    """The candidates of one element that hold on the open page (at most MAX_DERIVED)."""

    offline, shared = _derive(f, pool, rules, language)
    kept, scopes = [], []

    def probe(selector):
        result = _probe(page, selector, f["xpath"], f["frame"])
        if result and result.get("scopes") and not scopes:
            scopes.extend(result["scopes"])
        return result

    for entry in offline:
        if time.monotonic() > deadline:
            return kept
        first_of = entry["selector"].endswith(FIRST)
        base = entry["selector"][:-len(FIRST)] if first_of else entry["selector"]
        held = _holds(probe(base), f, first_of)
        if held:
            extra = held if isinstance(held, dict) else {}
            kept.append({**{k: v for k, v in entry.items() if k not in ("copies", "same_target")}, **extra, "live": True})
        elif not first_of and not ANCHORED_SELECTOR.match(base):
            shared.append((entry["kind"], base))        # more than this element on the page: tried in its region
    if kept or not shared:
        return kept[:MAX_DERIVED]
    if not scopes:
        probe(shared[0][1])
    # Inside the element's region (its nav, its form, its dialog).
    for scope in scopes:
        for kind, selector in shared[:MAX_SCOPED]:
            if time.monotonic() > deadline:
                return kept
            scoped = f"{scope} >> {selector}"
            if _holds(probe(scoped), f):
                kept.append(_text_bound(_entry(scoped, "anchored-role" if kind == "role" else "anchored", live=True),
                                        language))
                return kept
    # The first of several: copies of it, or links to the same place.
    for kind, selector in shared:
        if time.monotonic() > deadline:
            return kept
        held = _holds(probe(selector), f, first_of=True)
        if held:
            kept.append(_text_bound(_entry(selector + FIRST, kind, **held, live=True), language))
            break
    return kept


def check_live(page, scan, budget_ms=LIVE_BUDGET_MS, rules=None):
    """
    Each scan element with only fragile selectors gets "derivedSelectors":
    the candidates that find it on the open page (possibly none); an
    element in a frame is checked inside its frame. Elements in a shadow
    root or otherwise without a recorded xpath, or left when the budget
    runs out, get none (the pruner derives theirs offline). A text-bound
    candidate is marked with the page's language (scan meta.lang).
    rules: a config's own data-value rules. Returns {"elements",
    "checked", "with_selectors", "ms", "complete"}.
    """

    language = ((scan.get("meta") or {}).get("lang") or None) if isinstance(scan, dict) else None
    elements = scan.get("elements") if isinstance(scan, dict) else None
    started = time.monotonic()
    deadline = started + budget_ms / 1000
    stats = {"elements": 0, "checked": 0, "with_selectors": 0, "ms": 0, "complete": True}
    if not isinstance(elements, list):
        return stats
    pool = [facts(e) for e in elements if isinstance(e, dict)]
    for entry in elements:
        if not isinstance(entry, dict) or not needs_derived(entry):
            continue
        stats["elements"] += 1
        f = facts(entry)
        if not f["xpath"].startswith("/"):
            continue
        if time.monotonic() > deadline:
            stats["complete"] = False
            continue
        kept = _live_for(page, f, pool, deadline, rules, language)
        if time.monotonic() > deadline and not kept:
            stats["complete"] = False
            continue                                   # not finished: left to the offline derivation
        target = entry["element"] if isinstance(entry.get("element"), dict) else entry
        target[LIVE_FIELD] = kept
        stats["checked"] += 1
        stats["with_selectors"] += bool(kept)
    stats["ms"] = round((time.monotonic() - started) * 1000)
    if isinstance(scan.get("meta"), dict):
        scan["meta"]["derivedSelectors"] = stats
    return stats


# ============================================================
# Checked on every state of the page (crawler)
# ============================================================

def check_states(scans):
    """
    A page's scans (its states), each {"elements": [...]}: every derived
    selector an element carries (derivedSelectors, or a derived entry in
    its selectors) is checked on every state that has the same element
    (same key), its own too: kept only when it finds exactly that element
    in each (the first of several: when the element is among those it finds);
    its entry says on how many states it held ("states"). A selector that
    cannot be matched offline (a region-scoped one) is left as it is.
    In place; returns {"checked", "dropped": [{"key", "selector", "state"}]}.
    """

    pools = [[facts(e) for e in (scan or {}).get("elements") or [] if isinstance(e, dict)] for scan in scans]
    by_key = [{f["key"]: f for f in pool if f["key"]} for pool in pools]
    stats = {"checked": 0, "dropped": []}
    for n, scan in enumerate(scans):
        for entry in (scan or {}).get("elements") or []:
            target = entry.get("element") if isinstance(entry.get("element"), dict) else entry
            key = entry.get("key")
            others = [m for m in range(len(scans)) if key in by_key[m]]      # this state too (offline)
            if not key or len(others) < 2:
                continue
            for field in (LIVE_FIELD, "selectors"):
                listed = target.get(field)
                if not isinstance(listed, list):
                    continue
                kept = []
                for sel in listed:
                    if not (isinstance(sel, dict) and (field == LIVE_FIELD or sel.get("derived"))):
                        kept.append(sel)
                        continue
                    failed = next((m for m in others if _holds_in(sel["selector"], key, pools[m]) is False), None)
                    stats["checked"] += 1
                    if failed is None:
                        kept.append({**sel, "states": len(others)})
                    else:
                        stats["dropped"].append({"key": key, "selector": sel["selector"], "state": failed})
                target[field] = kept
    return stats


def _holds_in(selector, key, pool):
    """Whether a derived selector finds the element `key` in one state's elements; None: not matchable offline."""

    first_of = selector.endswith(FIRST)
    frame, inner = _split_frame(selector[:-len(FIRST)] if first_of else selector)
    me = next((f for f in pool if f["key"] == key), None)
    if me is None:
        return None
    if _fits(inner, me) is None:
        return None
    fits = [f for f in pool if f["frame"] == (frame or me["frame"]) and _fits(inner, f)]
    return any(f["key"] == key for f in fits) and (first_of or len(fits) == 1)
