"""
Steps that move through a list: "Go to the next page", "Go to page 3", "Load more" (ARC-46).

The crawl records, per page, the paging it found (crawler.paging_of: a next link, previous link and links to page
numbers) and the "Load more" controls that added items (crawler.reveal_more). A step naming one of them is built
from that record - the link or control the crawl saw - not searched for among the page's elements by its name.
The words are data: the action catalog's step_words (next_page_words, previous_page_words, page_number_words,
load_more_words), which a project's settings extend in any language.
"""

import re
from pathlib import Path

from crawl_store import REPORT, PageFiles

# Steps read as a move through a list: a check or a read of a page is not one.
MOVING_ACTIONS = {"CLICK", "OPEN", "UNKNOWN"}


def _pattern(word):
    return r"(?<![\w-])" + r"\s+".join(map(re.escape, word.split())) + r"(?![\w-])"


def paging_request(step, words):
    """("next" | "previous" | "page" | "more", the page number or "") the step asks for, else (None, "")."""

    kind, number, _ = _request(step, words)
    return kind, number


def _request(step, words):
    """(kind, number, the step's text with the paging words taken out) - see paging_request."""

    if step.get("action_type") not in MOVING_ACTIONS:
        return None, "", ""
    text = " ".join(str(step.get("description") or "").lower().split())
    for kind, key in (("more", "load_more_words"), ("next", "next_page_words"), ("previous", "previous_page_words")):
        for word in sorted(words.get(key) or (), key=len, reverse=True):
            found = re.search(_pattern(word), text)
            if found:
                return kind, "", text[:found.start()] + " " + text[found.end():]
    names = "|".join(re.escape(w) for w in sorted(words.get("page_number_words") or (), key=len, reverse=True))
    found = re.search(rf"(?<![\w-])(?:{names})\s+(\d+)(?![\w.-])", text) if names else None
    if found:
        return "page", found.group(1), text[:found.start()] + " " + text[found.end():]
    return None, "", ""


def _stem(word):
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _words(text):
    return [_stem(w) for w in re.findall(r"[^\W_]+", str(text or "").lower())]


def named_words(step, rest, words):
    """
    The words of a paging step that name something besides the move ('Click See more on the Blue Shirt card':
    blue, shirt, card): what is left once the paging words, the step's action word and step_words paging_noise
    (articles, places like 'pagination', control kinds like 'button') are taken out. A quoted name counts.
    """

    noise = {w for word in (words.get("paging_noise") or ()) for w in _words(word)}
    noise |= set(_words(step.get("action")))
    return [w for w in _words(rest) if w not in noise and not w.isdigit()]


def recorded(sources):
    """
    The paging and "Load more" controls the crawl recorded for the pages the scans are states of (their report),
    in scan order, once per control: [{"scan", "page" (the crawl page's folder), "paging", "control"
    (a reveal_more entry or None)}].
    """

    found, seen = [], set()
    for source in sources or ():
        try:
            folder = Path(source["source"]).parent.parent
            report = PageFiles(folder).load(REPORT)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(report, dict) or str(folder) in seen:
            continue
        seen.add(str(folder))
        if report.get("paging"):
            found.append({"scan": source.get("scan"), "page": str(folder), "paging": report["paging"],
                          "control": None})
        selectors = set()
        for control in report.get("reveal_more") or ():
            if isinstance(control, dict) and control.get("selector") and control["selector"] not in selectors:
                selectors.add(control["selector"])
                found.append({"scan": source.get("scan"), "page": str(folder), "paging": None, "control": control})
    return found


def _page_of(scan, sources):
    """The crawl page folder of the scan the test is on, or None."""

    for source in sources or ():
        if scan is not None and source.get("scan") == scan:
            try:
                return str(Path(source["source"]).parent.parent)
            except (KeyError, TypeError):
                return None
    return None


def _element(name, selector, href, what, frame=None):
    """The element a paging step acts on; `frame` (the frame path the crawl recorded the control in) is kept so
    the published step finds it inside its frame (GAP-46)."""
    return {**({"frame": frame} if frame else {}),
        "key": "paging_" + "_".join(re.findall(r"[a-z0-9]+", what.lower())), "tag": "a" if href else "button",
        "role": "link" if href else "button", "text": name, "accessible_name": name, "placeholder": "",
        "title": "", "nearby_text": "", "type": "", "href": href or "", "attributes": {},
        "selectors": [{"selector": selector, "kind": "anchored", "unique": True}],
    }


def _candidates(kind, number, sources):
    """[(recorded entry, the link or control, its words)] that make the move the step asks for, in scan order."""

    found = []
    for entry in recorded(sources):
        if kind == "more":
            control = entry["control"]
            if control:
                found.append((entry, control, set(_words(control.get("control")))))
            continue
        paging = entry["paging"]
        if not paging:
            continue
        links = paging.get("links") or []
        link = (paging.get("next") if kind == "next" else paging.get("previous") if kind == "previous"
                else next((l for l in links if l.get("kind") == "page" and str(l.get("value")) == number), None))
        if link and link.get("selector"):
            names = set(_words(paging.get("param")))
            for other in links + [paging.get("next") or {}, paging.get("previous") or {}]:
                names |= set(_words(other.get("name")))
            found.append((entry, link, names))
    return found


def _label(found):
    return found.get("control") or found.get("name") or ""


def paging_binding(step, sources, words, on_scan=None):
    """
    (element, note, scan, warning) for a step moving through a list that the crawl recorded the paging of: the
    next or previous link, the link to the page number, the "Load more" control. (None, note, None, None) when the
    step asks for it and the crawl recorded none; (None, None, None, None) for any other step.

    A step is a move only when it names no other target (GAP-38): 'Click See more on the Blue Shirt card' or
    'Click Page 12 of the report' name something else, so normal element finding applies - unless what it names
    is the recorded control itself ('Click the Show more reviews button') or a list (step_words list_words:
    'the next page of results').
    With several recorded lists (GAP-39) the one on the step's own page (on_scan, the scan the test is on at that
    step) is chosen, then the one the step names, then the first in scan order; a choice still open is the warning
    (for the build report).
    """

    kind, number, rest = _request(step, words)
    if kind is None:
        return None, None, None, None
    named = named_words(step, rest, words)
    lists = {w for word in (words.get("list_words") or ()) for w in _words(word)}
    qualifiers = {w for w in named if w not in lists}
    candidates = _candidates(kind, number, sources)
    fitting = [c for c in candidates if qualifiers <= c[2]]
    if qualifiers and not fitting:
        if not any(w in lists for w in named):
            return None, None, None, None    # the step names another target: not a move through a list
        fitting = candidates                 # 'the next page of the search results': a list the crawl did not name
    wanted = {"next": "next page", "previous": "previous page", "more": "load more"}.get(kind, f"page {number}")
    if not fitting:
        return (None, f"the crawl recorded no '{wanted}' for this list: the step is searched among the page's "
                      "controls", None, None)
    own = _page_of(on_scan, sources)
    pool = [c for c in fitting if own is not None and c[0]["page"] == own] or fitting
    if qualifiers:
        best = max(len(qualifiers & c[2]) for c in pool)
        pool = [c for c in pool if len(qualifiers & c[2]) == best]
    entry, found, _ = pool[0]
    warning = None
    if len(pool) > 1:
        others = ", ".join(f"'{_label(c[1])}' (scan {c[0]['scan']})" for c in pool[1:])
        warning = (f"'{wanted}': {len(pool)} recorded lists fit the step; the first in scan order, "
                   f"'{_label(found)}' (scan {entry['scan']}), is used, not {others}: name the list in the step "
                   "to choose")
    if kind == "more":
        return (_element(found.get("control") or "Load more", found["selector"], "", "load more", found.get("frame")),
                f"'{found.get('control')}' revealed more items of the list in the crawl", entry["scan"], warning)
    return (_element(found.get("name") or wanted, found["selector"], found.get("url"), wanted, found.get("frame")),
            f"{wanted}: the link '{found.get('name')}' the crawl recorded", entry["scan"], warning)
