"""The actions to try on a page: candidate actions, paging, repeated groups."""

import re
from urllib.parse import parse_qsl, urljoin, urlparse
from page_identity import STATE_URL, hash_route, is_paging, page_identity
from crawl_common import _flatten, _name, CLICK_ROLES, TEXT_INPUT_TYPES, TEXT_ROLES
from crawl_compare import _CSS_STEP_NTH_RE, COLLECTION_MIN, css_steps, structural_signature
from crawl_guards import _allowed, is_download
from crawl_words import call_words, generated_value, words_of
from crawl_perform import _with_inputs, element_selector
from crawl_act import _path_of
from crawl_waits import _css_target
from crawl_dialogs import (_denied, _input_value, dialog_confirm_allowed, dialog_confirms, dialog_questions,
                           dialog_words, in_dialog)
from crawl_routes import hash_routes


# ------------------------------------------------------------
# Paging and "Load more" (GAP-10): the words are crawl_words.json's
# "paging_params", "next_page", "previous_page" and "show_more" (a
# config's "words" adds its own: words_of(config), passed to each).
# ------------------------------------------------------------

MAX_PAGING_LINKS = 20     # page links of a list a crawl report keeps


def _paging_param(url, names):
    """(name, number) of the paging parameter url carries (?page=3 -> ("page", "3")), or (None, None)."""

    for key, value in parse_qsl(urlparse(url or "").query, keep_blank_values=True):
        if is_paging(key, value, names):
            return key, value.strip()
    return None, None


def paging_of(scan, page_url, words=None):
    """
    The other pages of the list a page shows, from its scan's links: links
    to the same address with another number for a paging parameter
    (?page=3; crawl_words.json "paging_params"). None when there are none.
    {"param": "page", "current": "1" or None (the first page),
     "pages": ["1", "2", "3"], "next": link or None, "previous": link or None,
     "links": [{"kind": "page" | "next" | "previous", "name", "value", "url", "selector"}]}
    A test can then go to the next page (its "next" link) or to page 3
    (the link of value "3", or the address with param=3).
    """

    words = words or call_words(None)        # the call's words; none given: crawl_words.json's (NEW-192)
    names = tuple(words.get("paging_params") or ())
    if not names or not page_url:
        return None
    # Broad names (start, skip, offset ...) page a list only when the page also shows paging controls (below).
    broad = {str(w).lower() for w in words.get("paging_params_broad") or ()}
    rules = STATE_URL.but(paging=names)
    base = page_identity(page_url, rules)
    param, current = _paging_param(page_url, names)
    nexts = {_plain(w) for w in words.get("next_page") or []}
    previous = {_plain(w) for w in words.get("previous_page") or []}
    links, seen = [], set()
    for entry in scan.get("elements", []):
        flat = _flatten(entry)
        if flat.get("textPass"):
            continue
        attributes = flat.get("attributes") or {}
        href = str(attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:")):
            continue
        url = _link_url(urljoin(page_url, href))
        if page_identity(url, rules) != base:
            continue
        name, value = _paging_param(url, names)
        text = _plain(_name(flat))
        if name is None:
            if not text.isdigit():
                continue          # the list's own address under another name (a heading link): not a page of it
            value = text          # "1": the first page, at the address without the parameter
        param = param or name
        rel = str(attributes.get("rel") or "").lower().split()
        kind = ("next" if "next" in rel or text in nexts
                else "previous" if "prev" in rel or "previous" in rel or text in previous else "page")
        selector = element_selector({"key": entry.get("key"), **(entry.get("element") or flat)})
        if (kind, value, selector) in seen:
            continue
        seen.add((kind, value, selector))
        links.append({"kind": kind, "name": _name(flat).strip(), "value": value, "url": url, "selector": selector,
                      "_broad": bool(name) and name.lower() in broad,
                      **({"frame": (entry.get("element") or flat).get("frame")}
                         if (entry.get("element") or flat).get("frame") else {})})
    # A link whose parameter has a broad name counts when the page shows a paging control besides: a Next or
    # Previous link, a link to a page number (a digit link or a plain paging parameter).
    if any(link["_broad"] for link in links) and not any(
            not link["_broad"] or link["kind"] != "page" for link in links):
        links = [link for link in links if not link["_broad"]]
    for link in links:
        link.pop("_broad", None)
    if not links:
        return None
    values = sorted({int(link["value"]) for link in links})
    after = int(current) if current is not None else 1
    by_kind = {kind: next((link for link in links if link["kind"] == kind), None) for kind in ("next", "previous")}
    if by_kind["next"] is None:
        # No link named Next: the page after this one, by its number.
        following = [v for v in values if v > after]
        by_kind["next"] = next((link for link in links if link["kind"] == "page" and following
                                and int(link["value"]) == following[0]), None)
    return {"param": param, "current": current, "pages": [str(v) for v in values],
            "next": by_kind["next"], "previous": by_kind["previous"], "links": links[:MAX_PAGING_LINKS]}


def reveal_more(transitions, words=None):
    """The clicks on a "Load more" (is_show_more) that added items to the page: [{"from_state", "to_state",
    "control", "selector", "added"}] - a way to reveal more items of the same list."""

    found = []
    for t in transitions or []:
        action, effects = t.get("action") or {}, t.get("effects") or {}
        if (action.get("type") == "click" and t.get("status") == "ok" and effects.get("added")
                and not effects.get("left_page") and is_show_more(action.get("name"), words)):
            found.append({"from_state": t.get("from_state"), "to_state": t.get("to_state"),
                          "control": action.get("name"), "selector": action.get("selector"),
                          "added": len(effects["added"]),
                          **({"frame": action["frame"]} if action.get("frame") else {})})
    return found[:MAX_PAGING_LINKS]


def is_show_more(name, words=None):
    """Whether a control's name reveals more items of the same list ("Load more", "Show more results":
    a name starting with a crawl_words.json "show_more" phrase)."""

    text = _plain(name)
    if not text or len(text) > 60:
        return False
    return any(text == phrase or text.startswith(phrase + " ")
               for phrase in (_plain(w) for w in (words or call_words(None)).get("show_more") or []) if phrase)


def candidate_actions(scan, config, page_url, volatile=frozenset(), sample=0, focus=None, unseen=None):
    """
    The actions to try in a state, from its own scan, in scan order:
    [(action, decision)] with decision one of
        "act"        perform it
        "link"       a link to another page: recorded with its URL, not clicked
        "skip:<why>" not performed (denied, external, disabled, no input value,
                     volatile content, repeated control beyond `sample`, ...)
    sample: of each group of alike controls, act on this many (0: all).
    focus: keys of the elements in the popup in front (popup_focus), or
    None: the others are "skip:behind a popup" (links still recorded).
    unseen: keys of the elements no person sees in this state (a site
    script's helper, screen-reader text: measure_visibility): "skip:not
    seen by a person" (links still recorded).
    """

    inputs = config.get("inputs") or {}
    candidates, seen = [], set()
    routes = hash_routes(config)     # '#/' routes are pages of their own: a link to another route is a page link
    anchors = learned_anchors(config)   # '#' fragments the crawl saw only scroll to an element: never a page
    # The dialogs open in this state and what they ask: their controls are judged with their words (_denied).
    dialogs = dialog_questions(scan)
    confirms = dialog_confirms(scan, config, dialogs)    # the dialogs' confirming buttons: never clicked (NEW-100)
    # The other pages of a list (?page=3) are recorded, not each crawled (GAP-10): on the list's first page its
    # next page is opened once; every other page link, and any on a page after the first, is not clicked.
    paging = paging_of(scan, page_url, words_of(config))
    paging_selectors = {link["selector"] for link in (paging or {}).get("links") or []}
    open_once = None
    if paging and paging["current"] is None:
        open_once = (paging["next"] or paging["links"][0])["selector"]

    for entry in scan.get("elements", []):
        flat = _flatten(entry)
        if flat.get("textPass"):
            continue   # plain text read for checks, not a control
        role = (flat.get("role") or "").lower()
        tag = (flat.get("tag") or "").lower()
        attributes = flat.get("attributes") or {}
        target = {"element": {"key": entry.get("key"), **entry.get("element", {})}}
        action = None

        if role == "link" or (tag == "a" and attributes.get("href")):
            action = {"type": "click", "target": target}
        elif tag == "select":
            action = {"type": "select_other", "target": target}
        elif (role in TEXT_ROLES or tag == "textarea" or (
                tag == "input" and str(attributes.get("type", "")).lower() in TEXT_INPUT_TYPES)) \
                and ("readonly" in attributes or str((flat.get("aria") or {}).get("readonly")).lower() == "true"):
            # Read-only until opened (a header search: clicking it opens
            # an editable field - its own state, where the typing happens).
            action = {"type": "click", "target": target}
        elif role in TEXT_ROLES or tag == "textarea" or (
                tag == "input" and str(attributes.get("type", "")).lower() in TEXT_INPUT_TYPES):
            key = _input_value(flat, inputs)
            action = {"type": "fill", "target": target, "value": f"${{{key}}}" if key else None,
                      "submit": role == "searchbox" or str(attributes.get("type", "")).lower() == "search"}
            if action["submit"] and not dialog_confirm_allowed(config) and in_dialog(flat, dialogs):
                action["submit"] = False      # Enter in a dialog may confirm it (NEW-100): typed only
            if key is None and config.get("fill_unknown_fields", True):
                kind, value = generated_value(flat, config)
                if kind is None:
                    action["empty_because"] = value
                else:
                    action.update(value=value, generated=kind)
        elif role in CLICK_ROLES or tag in ("button", "summary") or (
                tag == "input" and str(attributes.get("type", "")).lower() in ("checkbox", "radio", "submit", "button")):
            action = {"type": "click", "target": target}

        if action is None:
            continue

        selector = element_selector(target["element"])
        identity = (action["type"], selector)
        if not selector or identity in seen:
            continue
        seen.add(identity)

        aria = flat.get("aria") or {}
        href = attributes.get("href")
        web_link = bool(href and action["type"] == "click" and not href.startswith(("#", "javascript:")))
        # Behind a popup / not seen: not acted on; a link is still recorded below (a link to
        # this same page would be clicked: it is skipped too, after the link checks).
        blocked = ("skip:behind a popup" if focus is not None and entry.get("key") not in focus
                   else "skip:not seen by a person" if unseen and entry.get("key") in unseen else None)
        decision = "act"
        denied = _denied(flat, config, dialog_words(flat, dialogs), confirms)
        if volatile and structural_signature(flat) in volatile:
            decision = "skip:volatile content"
        elif denied:
            decision = f"skip:denied ({denied})"
        elif aria.get("disabled") or "disabled" in attributes:
            decision = "skip:disabled"
        elif blocked and not web_link:
            decision = blocked
        elif action["type"] == "fill" and action["value"] is None:
            decision = f"skip:no input value ({action.pop('empty_because')})" if action.get("empty_because") \
                else "skip:no input value"
        elif href and action["type"] == "click" and is_download(href, attributes, config):
            decision = "skip:download"       # a file, not a page: never opened, never queued
        elif (href and action["type"] == "click" and href.startswith("#") and len(href) > 1
              and (not hash_route(href, routes or True) or href[1:] in anchors)):
            # "Skip to main content": an anchor on this page only scrolls
            # (and is often hidden until focused). "#" alone and "#/route" act (a learned bare '#orders' route too).
            decision = "skip:in-page anchor"
        elif href and action["type"] == "click":
            absolute = urljoin(page_url, href)
            scheme = urlparse(absolute).scheme
            if scheme not in ("http", "https"):
                decision = "skip:not a web link" if not href.startswith(("#", "javascript:")) else "act"
            elif not _allowed(absolute, config):
                decision = "skip:external"
            elif _path_of(absolute) != _path_of(page_url):
                decision = "link"
                action["url"] = _link_url(absolute, routes)
            elif (routes and hash_route(absolute, routes) and hash_route(absolute, routes) != hash_route(page_url, routes)
                  and urlparse(absolute).fragment not in anchors):
                decision = "link"            # another route of this application: a page of its own
                action["url"] = _link_url(absolute, routes)
        if blocked and decision == "act":
            decision = blocked     # a link to this same page, behind a popup or not seen: not clicked
        if decision == "act" and href and selector in paging_selectors and selector != open_once:
            decision = "skip:another page of the list (recorded)"

        candidates.append((action, decision))

    # Controls showing a value the config names (inputs: a country, a
    # size) are tried first, and kept when their group is sampled.
    prefer = {_plain(value) for value in inputs.values() if isinstance(value, str) and value.strip()}
    if prefer:
        first = {i for i, (action, decision) in enumerate(candidates)
                 if decision == "act" and _plain(_name((action.get("target") or {}).get("element") or {})) in prefer}
        candidates = [candidates[i] for i in sorted(first)] + [c for i, c in enumerate(candidates) if i not in first]
    if sample:
        candidates = _sample_repeated(candidates, sample, prefer)
    return candidates


def _link_url(absolute, routes=False):
    """A page link as a crawl records it: without its #fragment - unless '#/' routes are pages (hash_routes)
    and it names one ('app.html#/orders/1')."""

    page, _, _ = absolute.partition("#")
    route = hash_route(absolute, routes) if routes else ""
    return f"{page}#{urlparse(absolute).fragment}" if route else page


def _plain(text):
    """Text compared case- and spacing-insensitively."""

    return " ".join(str(text or "").split()).lower()


# ------------------------------------------------------------
# Repeated controls (filter options, sizes, swatches, gallery thumbnails)
# ------------------------------------------------------------

def _repeat_group(action):
    """
    The group a control repeats in, or None: controls of one role and tag
    whose CSS paths differ only in position indexes. Returns (shape,
    indexes) - the path without indexes, and the index at each step.
    """

    element = (action.get("target") or {}).get("element") or {}
    flat = _flatten(element)
    css = flat.get("cssPath")
    if not css or ":nth-" not in css:
        return None
    shape, indexes = css_steps(css)
    return (action["type"], (flat.get("role") or "").lower(), (flat.get("tag") or "").lower(), shape), indexes


def _prioritized(candidates):
    """
    The actions to try in the order that covers most: the first of each
    kind of control before the second of any (the 2nd / 3rd carousel dot,
    the next product tile go last), otherwise in scan order. Links and
    skips keep their place (they cost nothing).
    """

    acting = [(i, c) for i, c in enumerate(candidates) if c[1] == "act"]
    seen = {}
    ranked = []
    for i, (action, decision) in acting:
        group = _repeat_group(action)
        key = group[0] if group else ("single", i)
        rank = seen.get(key, 0)
        seen[key] = rank + 1
        ranked.append((rank, i, (action, decision)))
    return [c for c in candidates if c[1] != "act"] + [c for _, _, c in sorted(ranked, key=lambda r: r[:2])]


def _action_identity(described):
    """An action as recorded (describe_action): the same control and value, the same action."""

    return (described.get("type"), described.get("selector"), str(described.get("value")),
            described.get("frame"), described.get("key"))


def _opens(action, transition):
    """
    Whether the action opened something to explore right away: a field
    clicked open (a search box), a control with a popup / disclosure
    (aria-haspopup, aria-expanded: a menu, a dropdown), a dialog.
    """

    if (transition.get("effects") or {}).get("dialog_opened"):
        return True
    flat = _flatten(((action.get("target") or {}).get("element")) or {})
    attributes = flat.get("attributes") or {}
    aria = flat.get("aria") or {}
    if action.get("type") == "click" and ((flat.get("tag") or "").lower() in ("input", "textarea")
                                          or (flat.get("role") or "").lower() in ("combobox", "textbox", "searchbox")):
        return True
    return any(name in attributes for name in ("aria-haspopup", "aria-expanded")) or \
        any(name in aria for name in ("haspopup", "expanded"))


def _sample_repeated(candidates, sample, prefer=frozenset()):
    """
    Of each group of COLLECTION_MIN or more alike controls (same shape;
    the group is split at the deepest step whose index varies, so each
    filter facet is its own group), the first `sample` are acted on; the
    others are recorded as "skip:repeated (n of m tried)". A listing page
    then spends its actions on every filter group, not all on the first.
    """

    shapes = {}
    for position, (action, decision) in enumerate(candidates):
        group = _repeat_group(action) if decision == "act" else None
        if group:
            shapes.setdefault(group[0], []).append((position, group[1]))

    skip = {}
    for members in shapes.values():
        if len(members) < COLLECTION_MIN:
            continue
        # The deepest step whose index differs between members is the item level.
        varying = [step for step in range(len(members[0][1]))
                   if len({indexes[step] for _, indexes in members if step < len(indexes)}) > 1]
        if not varying:
            continue
        item_step = varying[-1]
        groups = {}
        for position, indexes in members:
            groups.setdefault(tuple(indexes[:item_step] + indexes[item_step + 1:]), []).append(position)
        for positions in groups.values():
            if len(positions) < COLLECTION_MIN or len(positions) <= sample:
                continue
            # A control showing a value the config names is always kept.
            positions = sorted(positions, key=lambda position: _plain(_name(
                (candidates[position][0].get("target") or {}).get("element") or {})) not in prefer)
            for position in positions[sample:]:
                skip[position] = f"skip:repeated ({sample} of {len(positions)} tried)"

    return [(action, skip.get(position, decision)) for position, (action, decision) in enumerate(candidates)]


def _replayable(action, inputs=None):
    """An action as stored in a state's path: a CSS-selector target instead of the profile."""

    stored = {key: value for key, value in action.items() if key not in ("target", "url")}
    target = action.get("target") or {}
    stored["target"] = _css_target(target["element"]) if "element" in target else target
    if "value" in stored:
        stored["value"] = _with_inputs(stored["value"], inputs)
    return stored


def learned_anchors(config):
    """The '#' fragments route learning found only scroll to an element of the page (never routes)."""

    return frozenset((config.get("_hash_routes") or {}).get("anchors") or ())
