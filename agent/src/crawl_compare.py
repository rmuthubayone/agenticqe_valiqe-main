"""Comparing two scans of a page: normalised numbers, state signatures, what changed."""

import json
import re
from page_identity import STATE_URL, page_identity
from crawl_common import _flatten, _name, _number_patterns, _PARENTHESISED_COUNT_RE, _role_name, _usable_selectors
from crawl_forms import _control_state
from crawl_words import call_words


def _normalize_numbers(text, words=None):
    """
    Replace prices and counts with '#', keep every other number:
    "View Cart (3)" -> "View Cart (#)"; "$19.99" -> "#";
    "1,989 Items" -> "# Items"; "Model 2 Lamp" stays "Model 2 Lamp".
    words: the call's word lists (crawl_words.call_words of its config) - their currency codes and count words;
    None: crawl_words.json's alone, never this process's (NEW-202).
    """

    if not text:
        return ""

    price, count = _number_patterns(words or call_words(None))
    text = price.sub("#", text)
    text = _PARENTHESISED_COUNT_RE.sub("(#)", text)
    text = count.sub("#", text)
    text = re.sub(r"\s+", " ", text).strip()

    return text


def _collapse(text):
    """Whitespace-collapsed, stripped text for comparison."""

    if not text:
        return ""

    return re.sub(r"\s+", " ", str(text)).strip()


def _state_signature(elem):
    """
    Comparable state of a matched element: text, aria states, value,
    checked, every aria-* attribute and the live form value (formValue,
    see add_form_values). The class attribute is not part
    of it (see _class_signature): on real pages classes change all the
    time (animations, carousels, focus). rect / perf / timing are
    intentionally ignored.
    """

    flat = _flatten(elem)
    attributes = flat.get("attributes") or {}

    aria_attributes = sorted(
        (name, _collapse(value))
        for name, value in attributes.items()
        if name.startswith("aria-") and value is not None
    )

    return (
        _collapse(flat.get("text")),
        json.dumps(flat.get("aria"), sort_keys=True, default=str),
        _collapse(attributes.get("value")),
        _collapse(attributes.get("checked")),
        json.dumps(aria_attributes),
        _collapse(flat.get("formValue")),
    )


def _class_signature(elem):
    """The element's classes, order-insensitive."""

    classes = (_flatten(elem).get("attributes") or {}).get("class") or ""
    return tuple(sorted(str(classes).split()))


# ============================================================
# compare_scans
# ============================================================

def _match_pass(before, after, key_of, matched):
    """
    One greedy one-to-one matching pass. key_of(elem) returns one or more
    hashable values for an element; two elements match when they share a
    value that is unique on both sides among the elements not matched
    yet. `matched` ({before index: after index}) holds the earlier
    passes' pairs; the result is a new dict with this pass's pairs added.
    """

    matched = dict(matched)
    a_used = set(matched.values())

    def groups(elements, used):
        found = {}
        for index, elem in enumerate(elements):
            if index in used:
                continue
            for key in key_of(elem):
                found.setdefault(key, []).append(index)
        return found

    b_groups = groups(before, set(matched))
    a_groups = groups(after, a_used)

    for key, b_list in b_groups.items():
        a_list = a_groups.get(key)

        if len(b_list) == 1 and a_list and len(a_list) == 1:
            bi, aj = b_list[0], a_list[0]

            if bi not in matched and aj not in a_used:
                matched[bi] = aj
                a_used.add(aj)

    return matched


def compare_scans(before, after):
    """
    Diff two recorder scans.

    Elements are matched one-to-one across three identity passes (in
    order), a match being kept only when it is unique on both sides:

      1. same role + accessibleName
      2. same unique non-positional selector
      3. same key

    Effects returned:
      added       keys only in `after`
      removed     keys only in `before`
      changed     keys present in both but with different text, aria
                  states, value, checked or aria-* attributes
      restyled    keys present in both whose only difference is the
                  class attribute (often animation / focus noise, but
                  sometimes a real state such as "selected")
      dialog_opened    a new visible element with role dialog/alertdialog
      dialog_closed    a removed element had role dialog/alertdialog

    rect, perf and timing fields are ignored.
    """

    b = [_flatten(elem) for elem in before.get("elements", [])]
    a = [_flatten(elem) for elem in after.get("elements", [])]

    matched = {}
    # Pass 1: role + accessibleName
    matched = _match_pass(b, a, lambda e: [_role_name(e)], matched)
    # Pass 2: shared unique non-positional selector
    matched = _match_pass(b, a, _usable_selectors, matched)
    # Pass 3: key
    matched = _match_pass(b, a, lambda e: [e.get("key") or ""], matched)

    dialog_roles = {"dialog", "alertdialog"}
    a_matched = set(matched.values())

    added = [elem.get("key") for j, elem in enumerate(a) if j not in a_matched]
    removed = [elem.get("key") for i, elem in enumerate(b) if i not in matched]

    changed = []
    restyled = []
    for bi, aj in sorted(matched.items()):
        if _state_signature(b[bi]) != _state_signature(a[aj]):
            changed.append(b[bi].get("key"))
        elif _class_signature(b[bi]) != _class_signature(a[aj]):
            restyled.append(b[bi].get("key"))

    dialog_opened = any(
        (a[j].get("role") or "").lower() in dialog_roles
        for j in range(len(a)) if j not in a_matched
    )
    dialog_closed = any(
        (b[i].get("role") or "").lower() in dialog_roles
        for i in range(len(b)) if i not in matched
    )

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "restyled": restyled,
        "dialog_opened": dialog_opened,
        "dialog_closed": dialog_closed,
    }


# ============================================================
# state_id
# ============================================================

def _ignore_params(page, ignore_query_params):
    """Collect query-param names to drop, including utm_* and trackers."""

    ignore = set(ignore_query_params or [])

    if isinstance(page, dict):
        extra = page.get("ignore_query_params")

        if isinstance(extra, list):
            ignore |= {str(p) for p in extra}

    return ignore


def _scan_url(scan, page):
    """Resolve the URL for state identity: live page if given, else scan meta."""

    if page is not None and hasattr(page, "url"):
        try:
            url = page.url
        except Exception:
            url = None

        if url:
            return url

    return (scan.get("meta") or {}).get("url", "")


def _url_signature(url, page, ignore_query_params):
    """
    scheme + host + path + query params sorted by key, minus tracking
    params (utm_*, gclid, fbclid, ...). Deterministic for two runs.
    The address part of a state's identity (page_identity.STATE_URL).
    """

    return page_identity(url, STATE_URL.but(ignore=tuple(_ignore_params(page, ignore_query_params))))


# ------------------------------------------------------------
# Structural identity tokens
# ------------------------------------------------------------

# Elements sharing role + CSS-path shape at least this often form a
# repeated collection (product tiles, result rows, carousel slides).
COLLECTION_MIN = 3

# The landmark whose links are page content rather than page structure.
CONTENT_REGION = "main"

_CSS_ATTRIBUTE_RE = re.compile(r"\[\s*([\w:-]+)[^\]]*\]")
_CSS_NTH_RE = re.compile(r":nth-(?:of-type|child)\(\d+\)")
_CSS_ID_RE = re.compile(r"#[\w-]+")


def _css_shape(css_path):
    """
    The CSS path with attribute values, ids and nth indexes removed, so
    every item of a repeated structure has the same shape:
    '[data-master-id="X"] > div > a:nth-of-type(1)' -> '[data-master-id] > div > a'.
    """

    shape = _CSS_ATTRIBUTE_RE.sub(r"[\1]", css_path or "")
    shape = _CSS_NTH_RE.sub("", shape)
    shape = _CSS_ID_RE.sub("#id", shape)
    return re.sub(r"\s+", " ", shape).strip()


_CSS_STEP_NTH_RE = re.compile(r":nth-(?:of-type|child)\((\d+)\)")


def css_steps(css_path):
    """
    A CSS path's shape by steps - the path without position indexes - and
    the index at each step (0: none): 'ul > li:nth-of-type(3) > a' ->
    ('ul > li > a', [0, 3, 0]).
    """

    steps = [step.strip() for step in (css_path or "").split(">")]
    indexes = [int(m.group(1)) if (m := _CSS_STEP_NTH_RE.search(step)) else 0 for step in steps]
    return " > ".join(_CSS_STEP_NTH_RE.sub("", step) for step in steps), indexes


def collection_key(flat):
    """
    The repeated-collection rule's group of an element (flattened): its
    role and CSS-path shape. COLLECTION_MIN or more elements of one group
    are a repeated collection (product tiles, result rows, table cells).
    """

    return ((flat.get("role") or "").lower(), _css_shape(flat.get("cssPath")))


def collection_columns(flats):
    """
    Of elements (flattened), the repeated collections' members by column:
    {index in `flats`: (collection_key, column)} for each element of a
    collection (collection_key, COLLECTION_MIN or more alike). The column
    is the position below the collection's item step - the shallowest step
    whose index differs between members (a table's row, a list's item):
    a table's cells of one column, a list's items, share one column.
    """

    groups = {}
    for i, flat in enumerate(flats):
        groups.setdefault(collection_key(flat), []).append(i)
    columns = {}
    for key, members in groups.items():
        if len(members) < COLLECTION_MIN:
            continue
        indexes = {i: css_steps(flats[i].get("cssPath"))[1] for i in members}
        depth = min(len(found) for found in indexes.values())
        varying = [step for step in range(depth) if len({found[step] for found in indexes.values()}) > 1]
        item = varying[0] if varying else depth
        for i in members:
            columns[i] = (key, tuple(indexes[i][item + 1:]))
    return columns


def _region(elem):
    """Landmark role the element sits in (main, navigation, banner, ...)."""

    return ((_flatten(elem).get("section") or {}).get("role") or "").lower()


def structural_signature(element):
    """
    What kind of element this is, independent of its text: role, tag and
    its parent's tag and classes. Content that changes between page loads
    (ads, recommendations) keeps its signature while its text changes.
    """

    flat = _flatten(element)
    parent = flat.get("parent") or {}
    return "|".join((
        (flat.get("role") or "").lower(), (flat.get("tag") or "").lower(),
        (parent.get("tag") or "").lower(), " ".join(sorted(parent.get("classes") or [])),
    ))


def volatile_signatures(first, second):
    """
    Signatures of the elements that differ between two scans of the same
    state (two loads of a page): what is in one scan and not the other.
    """

    effects = compare_scans(first, second)
    by_key = {e.get("key"): e for scan in (first, second) for e in scan.get("elements", [])}
    return frozenset(
        structural_signature(by_key[key])
        for field in ("added", "removed")
        for key in effects[field] if key in by_key
    )


def _identity_tokens(elements, volatile=frozenset(), words=None, values=True):
    """
    The tokens a state id is built from, as a sorted list of unique
    strings (see state_id for the rules). words: the call's word lists
    (_normalize_numbers). values=False: without the values entered in
    form fields (_control_state).
    """

    if volatile:
        elements = [flat for flat in elements if structural_signature(flat) not in volatile]

    counts = {}
    for flat in elements:
        key = collection_key(flat)
        counts[key] = counts.get(key, 0) + 1

    tokens = set()
    named = []
    for flat in elements:
        role = (flat.get("role") or "").lower()

        if counts[collection_key(flat)] >= COLLECTION_MIN:
            tokens.add(f"collection|{role}|{_region(flat)}")
        elif role == "link" and _region(flat) == CONTENT_REGION:
            continue
        else:
            named.append((f"{role}|{_normalize_numbers(_name(flat), words)}", _control_state(flat, values)))

    # Controls that look alike (two unnamed checkboxes) are told apart by
    # their order on the page, so "first ticked" and "second ticked" are
    # different states.
    totals = {}
    for base, _ in named:
        totals[base] = totals.get(base, 0) + 1
    seen = {}
    for base, control in named:
        index = seen.get(base, 0)
        seen[base] = index + 1
        tokens.add(f"{base}{'#' + str(index) if totals[base] > 1 else ''}{control}")

    return sorted(tokens)
