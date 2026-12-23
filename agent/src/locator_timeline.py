"""The page-state timeline: going back, bounds from earlier steps, options and openers."""

import re
from qe_common import (QUOTED_PATTERN, STOPWORDS, extract_quoted_phrases, extract_target, get_dom_selector,
                       get_dom_text, normalize_text, split_place, tokenize_text)
from locator_actions import ELEMENT_KIND_WORDS, Lazy, NO_ELEMENT_ACTIONS, OBSERVING_ACTIONS, TARGET_NOISE_WORDS
from locator_states import STEP_WORDS, words_pattern
from locator_steps import classify_action
from locator_evidence import is_close_step
from locator_gate import element_label, LIST_KIND_WORDS, names_list_option, OPTION_KIND_WORDS, target_coverage
from locator_scans import assign_scan, MAX_STATE_WALK, on_the_way


# ============================================================
# Timeline look-ahead
# ============================================================
#
# Steps move forward through page states. If a later step's valid
# targets exist only up to page state N, an earlier step cannot be
# placed after N: choosing such a candidate would make the later step
# impossible. The bound comes only from the evidence-gate pools of the
# later steps and the scan numbers - nothing test specific.

def latest_scan(pool):
    return max(
        (max(e.get("scans") or [0]) for e in pool),
        default=None,
    )


# What makes a step go back (catalog step_words): its action (Open, Go
# back, Reload), a phrase moving the flow ("go back to", "return to"),
# a target that is a menu or navigation ("the main menu", "in the nav
# bar"), or a target named only by a going-back word ("Click Back").
GO_BACK_WORDS = Lazy(lambda catalog: catalog["step_words"]["go_back_phrases"])
GO_BACK_KINDS = Lazy(lambda catalog: set(catalog["step_words"]["go_back_kinds"]))
GO_BACK_NAMES = Lazy(lambda catalog: set(catalog["step_words"]["go_back_names"]))
GO_BACK_PATTERN = Lazy(lambda catalog: re.compile(
    rf"\b(?:{words_pattern(catalog['step_words']['go_back_phrases']) or '(?!)'})\b", flags=re.IGNORECASE))
# Action types going to a page with no element (Open, Go back, Reload).
NAVIGATING_ACTIONS = Lazy(lambda catalog: catalog["no_element"] - catalog["observing"])


def goes_back(step):
    """
    Whether a step may take the flow to an earlier state: its action
    opens, navigates or goes back; its words say it goes somewhere
    ("go back to the list", "return to the cart"); or what it acts on is
    a menu or navigation (the element's kind word or its place), or is
    named only by a going-back word ("Click Back"). A word of a label is
    no navigation ("the Return policy link"; quoted text).
    """

    action_type = step.get("action_type") or classify_action(step.get("action"), step.get("description"))

    if action_type in NAVIGATING_ACTIONS:
        return True

    description = QUOTED_PATTERN.sub(" ", str(step.get("description") or ""))

    if GO_BACK_PATTERN.search(description):
        return True

    element_part, place_part = split_place(description)
    element_words = [word for word in tokenize_text(element_part) if word not in STOPWORDS - ELEMENT_KIND_WORDS]
    quoted = set(tokenize_text(" ".join(extract_quoted_phrases(step.get("description") or ""))))
    named = (set(element_words) - TARGET_NOISE_WORDS - ELEMENT_KIND_WORDS
             - set(tokenize_text(step.get("action")))) | quoted

    return bool(
        (element_words and element_words[-1] in GO_BACK_KINDS)
        or set(tokenize_text(place_part)) & GO_BACK_KINDS
        or (named and named <= GO_BACK_NAMES)
    )


def timeline_upper_bounds(steps, pools):
    """
    {step number: highest page state the step may use}, from the
    pools of the steps after it (steps with empty pools are ignored:
    they give no evidence about the timeline). A step that may go back
    (goes_back: the main menu, a navigation) starts the flow again: the
    steps after it do not bound the steps before it - a page the test
    reaches before going back to a list may be recorded after that list.
    """

    bounds = {}
    bound = None

    for step in reversed(steps):
        bounds[step["step"]] = bound
        if goes_back(step):
            bound = None
        pool = pools.get(step["step"])

        if pool:
            step_latest = latest_scan(pool)
            bound = step_latest if bound is None else min(bound, step_latest)

    return bounds


def apply_timeline_bound(pool, previous_scan, upper_bound):
    """
    Candidates that can be placed between previous_scan and
    upper_bound. Returns the original pool when none can (the bound
    only narrows, never empties).
    """

    if upper_bound is None:
        return pool

    within = [
        element for element in pool
        if (assign_scan(element, previous_scan) or 0) <= upper_bound
    ]

    return within or pool


def from_now_on(pool, previous_scan, step=None):
    """
    The candidates in the previous step's state or a later one (all of
    them before any step). For a close step, those in the previous
    step's state itself when there are: what it closes is on screen.
    """

    if not previous_scan:
        return list(pool)

    later = [element for element in pool if max(element.get("scans") or [0]) >= previous_scan]
    here = [element for element in later if previous_scan in (element.get("scans") or [])]

    return here if step is not None and is_close_step(step) and here else later


def route_drops_best(step, pool, previous_scan, route_scan):
    """
    True when the crawl route's scan would leave out every candidate
    showing the most of the step's words: the route placed the step by
    words too (a price "20,400.00" for "$20 (400 points)"), and a page
    scanned on its own is in no route - its state is not bounded by it.
    """

    if not pool:
        return False

    best = max(target_coverage(step, element) for element in pool)
    kept = apply_timeline_bound(pool, previous_scan, route_scan)

    return best > 0 and len(kept) < len(pool) and all(target_coverage(step, e) < best for e in kept)


def option_text(step, control):
    """
    The option a click step names, as written ("$20 (400 points)"):
    its data, else its target without the kind words and quotes; None
    when the control's text does not show it.
    """

    text = step.get("data_value") or " ".join(
        word for word in extract_target(step["description"], step.get("action", "")).split()
        if normalize_text(word.strip("\"'")) not in LIST_KIND_WORDS | OPTION_KIND_WORDS
    )
    text = str(text).strip().strip("\"'").strip()

    return text if text and normalize_text(text) in normalize_text(get_dom_text(control)) else None


def option_element(step, control, elements=()):
    """
    The option of a list control the step names, built from the control
    when the scanner recorded the open list only as the control's text
    (a page-built dropdown): found by its exact text inside the control
    (its text is where the scans show the options), or first in the list
    the control owns (aria-owns) when the scans recorded that list. None
    when its text is not the control's.
    """

    text = option_text(step, control)

    if text is None:
        return None

    quoted = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    owns = str((control.get("attributes") or {}).get("aria-owns") or "").split()
    scopes = [get_dom_selector(control)]

    if owns:
        recorded = any((e.get("attributes") or {}).get("id") == owns[0] for e in elements)
        scopes.insert(0 if recorded else 1, f'[id="{owns[0]}"]')

    return {
        **{field: control.get(field) for field in ("scans", "occurrences", "section", "parent", "grandparent", "rect",
                                                   "frame", "frame_url", "shadow")
           if field in control},
        "key": f"{control['key']}Option",
        "tag": "", "role": "", "text": text, "accessible_name": text,
        "placeholder": "", "title": "", "nearby_text": element_label(control), "type": "", "href": "",
        "attributes": {},
        # The element's whole text, exactly: an option's text split by its
        # markup ("<b>$20</b> (400 points)") is in no single text node,
        # which a quoted text= selector needs (a live run found none).
        "selectors": [{"selector": f"{scope} >> internal:text={quoted}s", "kind": "anchored", "unique": True}
                      for scope in scopes],
        "option_of": control["key"],
    }


def unscanned_option(step, elements, pool):
    """
    The list control (a closed dropdown) one of whose options the
    click step names, when no candidate shows all the step's words:
    the option itself is in no scan. None otherwise.
    """

    if step.get("action_type") != "CLICK" or any(target_coverage(step, e) >= 1 for e in pool):
        return None

    return next((e for e in elements if names_list_option(step, e)), None)


# ============================================================
# Reveal actions (missing steps between page states)
# ============================================================
#
# Verify / Wait steps do not change the page; Open / Click / Select /
# Save can each move it on by one page state. When a step's element
# first appears later than the steps explain (e.g. a dropdown option
# that only exists once the dropdown is open), the element that
# revealed it must be clicked first. It is found from the standard
# aria-expanded false -> true change between the two scans, or, when
# ARIA gives no single answer, by the model.

def state_by_selector(elements, scan, attribute):
    """
    {stable selector: (state value, element)} for one scan.
    Keyed by selector so an element whose text changes between scans
    (and is therefore a separate merged entry) is still matched.
    """

    states = {}

    for element in elements:

        selector = get_dom_selector(element)

        if not selector:
            continue

        for occurrence in element.get("occurrences") or []:
            if occurrence.get("scan") != scan:
                continue

            value = (occurrence.get("state") or {}).get(attribute)

            if value is not None:
                states.setdefault(selector, (value, element))

    return states


def find_aria_openers(elements, from_scan, to_scan):
    before = state_by_selector(elements, from_scan, "aria-expanded")
    after = state_by_selector(elements, to_scan, "aria-expanded")

    return [
        element
        for selector, (value, element) in before.items()
        if value == "false" and after.get(selector, (None,))[0] == "true"
    ]


def section_heading(element):
    section = element.get("section")

    return section.get("heading") if isinstance(section, dict) else None


def present_in(element, scan):
    return scan in (element.get("scans") or [])


def reachable_scans(previous_scan, explained):
    """
    The page states the test can be in at a step without a reveal: from
    the previous step's scan, one more per state-changing step since.
    """

    if not previous_scan:
        return [1]

    reachable = [previous_scan]
    scan = previous_scan

    while len(reachable) <= explained and scan < previous_scan + MAX_STATE_WALK:
        scan += 1

        if on_the_way(scan, previous_scan):
            reachable.append(scan)

    return reachable


def unexplained_changes(scan, previous_scan, explained, pre_actions):
    """
    Page-state changes before `scan` that neither the earlier steps nor
    a found reveal action (pre_actions) make: the scans on the way from
    the previous step's scan to it (on_the_way), less one per
    state-changing step since.
    """

    if scan is None:
        return 0

    if previous_scan is None:
        return max(0, scan - 1) - len(pre_actions)

    changes = sum(1 for between in range(previous_scan + 1, scan + 1) if on_the_way(between, previous_scan, scan))

    return max(0, changes - explained) - len(pre_actions)


def present_without_reveal(element, previous_scan, explained):
    return any(present_in(element, scan) for scan in reachable_scans(previous_scan, explained))
