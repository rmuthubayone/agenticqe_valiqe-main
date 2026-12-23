"""Steps that check a page: page text, page state, bindings and fallback evidence."""

import re
from qe_common import (STATEMENT_WORDS, element_evidence_tokens, extract_quoted_phrases, has_value_words,
                       meaningful_tokens, normalize_text, split_place, tokenize_text, value_words, element_shown_text)
from locator_settings import (MAX_SECTION_TEXT, MAX_SECTION_TEXT, MAX_SEEN_ON, MAX_SEEN_ON, MIN_PAGE_COVERAGE,
                              MIN_PAGE_COVERAGE)
from locator_actions import (COMPARISON_WORDS, ELEMENT_KIND_WORDS, LOAD_WORDS, PAGE_CHECK_ACTIONS,
                             PAGE_CONTEXT_WORDS, PAGE_KIND_WORDS, PAGE_PROPERTY_WORDS, PAGE_STATE, READ_ACTIONS)
from locator_states import VISIBILITY_WORDS
from locator_evidence import compact_text, is_close_step
from locator_gate import element_label, evaluate_operability, target_coverage, target_tokens
from locator_read import named_words
from locator_gate_actions import evaluate_action_evidence, LINKING_WORDS
from locator_scans import check_timeline
from locator_timeline import from_now_on
from locator_pool import closeness, step_words


def page_text_label(step):
    """
    The words naming what a value check's value is, in the step's order ("Verify the Total to collect is
    $2,750.00": total, collect): its page text check needs them and the value in one place on the page, not the
    value anywhere. [] when the step names nothing but the value.
    """

    words = (target_tokens(step) - VISIBILITY_WORDS - LINKING_WORDS
             - set(tokenize_text(step.get("expected_value"))))
    return [word for word in dict.fromkeys(tokenize_text(step["description"])) if word in words]


def page_reference(step, implicit=False):
    """
    What a Wait / Verify step says about the page itself:
      ("title" | "url", set()) - a page property with a value;
      ("load", page words)     - a named page ("the Checkout page") or
                                 any page ("the page"); with implicit,
                                 also a Wait for something to load
                                 without a page word ("Wait for the
                                 dashboard to load");
      ("title" | "url", set()) for a Read step naming only the page
                                 property ("Read the page title");
    else None.
    """

    if step["action_type"] in READ_ACTIONS:
        words = named_words(step)
        properties = {PAGE_PROPERTY_WORDS[w] for w in words if w in PAGE_PROPERTY_WORDS}
        allowed = set(PAGE_PROPERTY_WORDS) | PAGE_CONTEXT_WORDS | PAGE_KIND_WORDS

        if len(properties) == 1 and words <= allowed:
            return properties.pop(), set()

        return None

    if step["action_type"] not in PAGE_CHECK_ACTIONS:
        return None

    element_part, _ = split_place(step["description"])
    tokens = tokenize_text(element_part)
    value = step.get("expected_value") or ""
    value_words = meaningful_tokens(value)
    words = named_words(step)

    if value:
        properties = {PAGE_PROPERTY_WORDS[w] for w in words if w in PAGE_PROPERTY_WORDS}
        allowed = set(PAGE_PROPERTY_WORDS) | PAGE_CONTEXT_WORDS | PAGE_KIND_WORDS | COMPARISON_WORDS

        if len(properties) == 1 and words <= allowed:
            return properties.pop(), set()

        # A value to find on the page (page text), unless the value
        # itself names a page ("is navigated to the checkout page").
        if not value_words & PAGE_KIND_WORDS:
            return None

    kinds = [index for index, token in enumerate(tokens) if token in PAGE_KIND_WORDS]
    page_words = (words | value_words) - LOAD_WORDS - PAGE_KIND_WORDS - STATEMENT_WORDS

    if kinds:
        if any(token in ELEMENT_KIND_WORDS for token in tokens[kinds[-1] + 1:]):
            return None

        return "load", page_words

    if implicit and step["action_type"] == "WAIT" and set(tokens) & LOAD_WORDS:
        return "load", page_words

    return None


def page_vocabulary(source):
    """
    Words of a recorded page: its recorder label, title and URL path.
    """

    url = str(source.get("url") or "")
    path = re.sub(r"^[a-z]+://[^/]+", "", url, flags=re.IGNORECASE)

    return {
        "label": set(tokenize_text(source.get("page"))),
        "title": set(tokenize_text(source.get("title"))),
        "url": set(tokenize_text(path)),
    }


def recorded_pages(words, sources):
    """
    Recorded scans whose page carries the named page's words:
    [(source, fields matched)], recording order.
    """

    found = []

    for source in sorted(sources, key=lambda s: s.get("scan") or 0):
        vocabulary = page_vocabulary(source)
        carried = set().union(*vocabulary.values())

        if words and len(words & carried) / len(words) >= MIN_PAGE_COVERAGE:
            found.append((source, {f for f, v in vocabulary.items() if words & v}))

    return found


def page_state_check(step, reference, sources, previous_scan):
    """
    The page check of a step ({"status": PAGE_STATE, ...} fields), or
    None when the named page is in no recorded scan.
    """

    kind, words = reference

    if kind in ("title", "url") and step["action_type"] in READ_ACTIONS:
        return {
            "status": PAGE_STATE,
            "page_check": {"kind": kind, "read": True},
            "reason": f"the page {kind} is read",
        }

    if kind in ("title", "url"):
        value = step["expected_value"]
        seen = [
            source for source in sources
            if normalize_text(value) in normalize_text(source.get(kind))
        ]
        result = {
            "status": PAGE_STATE,
            "page_check": {"kind": kind, "value": value},
            "reason": f"the page {kind} is checked to contain '{value}'",
        }

        if seen:
            later = [s for s in seen if previous_scan is None or s["scan"] >= previous_scan]
            result["scan"] = (later or seen)[0]["scan"]
        else:
            result["warnings"] = [
                f"'{value}' is in no recorded page {kind}; the check is generated without evidence"
            ]

        return result

    if not words:
        return {
            "status": PAGE_STATE,
            "page_check": {"kind": "load"},
            "reason": "the step names no page: the check waits for the page load only",
        }

    matches = recorded_pages(words, sources)

    if not matches:
        return None

    later = [m for m in matches if previous_scan is None or m[0]["scan"] >= previous_scan]
    source, fields = (later or matches)[0]
    check = {"kind": "load", "page": source.get("page", ""), "matched": sorted(fields)}

    # The title proves which page arrived; the URL path when there is
    # no title.
    if source.get("title"):
        check["title"] = source["title"]
    elif fields & {"url"}:
        check["url"] = re.sub(r"^[a-z]+://[^/]+", "", source.get("url", ""), flags=re.IGNORECASE)

    return {
        "status": PAGE_STATE,
        "scan": source["scan"],
        "page_check": check,
        "reason": (
            f"the step names a page ({', '.join(sorted(words))}): recorded scan "
            f"{source['scan']} ('{source.get('page', '')}', '{source.get('title', '')}') "
            f"matches its {', '.join(sorted(fields))}"
        ),
    }


def quoted_target_words(step):
    """The words of the step's quoted text (its target): "Blue Office Chair"."""

    words = set()

    for phrase in extract_quoted_phrases(step["description"]):
        words |= meaningful_tokens(phrase)

    return words


def check_binding(step, elements, previous_scan, pool=()):
    """
    (element, note) for a step bound to a recorded element ("element":
    key): the element when it exists and passes the evidence check and
    the timeline, and no candidate of the step's pool shows more of the
    step's words (the crawl route matches by words: "$20 (400 points)"
    to a price "20,400.00") - no model call; else (None, why the binding
    was not used, so the normal search runs). (None, "") for an unbound
    step.
    """

    key = step.get("element")

    if not key:
        return None, ""

    element = next((e for e in elements if e.get("key") == key), None)

    if element is None:
        return None, f"bound element {key} is not in the scans; searched instead"

    accepted, reason = evaluate_action_evidence(step, element)

    if not accepted:
        return None, f"bound element {key} fails the evidence check ({reason}); searched instead"

    in_time, reason = check_timeline(element, previous_scan)

    if not in_time:
        return None, f"bound element {key} is {reason}; searched instead"

    if previous_scan and max(element.get("scans") or [0]) < previous_scan:
        current = from_now_on(pool, previous_scan, step)

        if current:
            return None, (f"bound element {key} is only in states before the previous step's "
                          f"({previous_scan}), {current[0]['key']} is in it or later; searched instead")

    # The step's quoted text is its target: a bound element showing all of
    # it is not beaten by one showing more of the description's other words
    # ("the product" in a "... product details page" review link).
    quoted = quoted_target_words(step)
    shows_quoted = bool(quoted) and quoted <= element_evidence_tokens(element)
    bound_coverage = target_coverage(step, element)
    better = None if shows_quoted else next(
        (e for e in pool if target_coverage(step, e) > bound_coverage), None)

    if better is not None:
        return None, (f"bound element {key} shows fewer of the step's words than "
                      f"{better['key']}; searched instead")

    # As many of the step's words and fewer others: closer ("Card number"
    # for "Card Number field", not "Gift Card Number").
    wanted = quoted if shows_quoted else step_words(step)
    closer = next((e for e in pool if wanted and not is_close_step(step)
                   and closeness(wanted, e) < closeness(wanted, element)), None)

    if closer is not None:
        return None, (f"bound element {key} shows other words besides the step's; "
                      f"{closer['key']} is closer; searched instead")

    return element, f"bound element verified by code ({evaluate_action_evidence(step, element)[1]})"


def page_text_evidence(value, elements):
    """
    Recorded elements showing the value as one phrase (case
    insensitive): [{"key", "text", "scan"}], first scans first. The
    value's words stand whole, as shows_value compares them ("Paid" is
    not shown by "Unpaid", "$100.00" not by "$1,100.00"); a value of no
    words (a sign alone) is found as written.
    """

    phrase = normalize_text(value)
    wanted = value_words(value)
    seen = []

    for element in elements:
        shown = element_shown_text(element)

        if phrase and (has_value_words(wanted, value_words(shown)) if wanted else phrase in shown):
            scans = [o.get("scan") for o in element.get("occurrences") or [] if o.get("scan")]
            seen.append({
                "key": element["key"],
                "text": compact_text(element_label(element), MAX_SECTION_TEXT),
                "scan": min(scans) if scans else 0,
            })

    return sorted(seen, key=lambda item: item["scan"])[:MAX_SEEN_ON]


def entered_value_evidence(value, earlier_steps):
    """
    Earlier steps entering a value the checked value shows whole and in
    order ('Hello Jane' after Enter "Jane"): [{"step", "value"}], the
    latest first. The recorded pages show the crawl's data, not the
    test's, so such a value is on none of them.
    """

    shown = value_words(value)
    found = []

    for earlier in reversed(earlier_steps):
        wanted = value_words(earlier.get("entered_value"))

        if wanted and any(shown[start:start + len(wanted)] == wanted for start in range(len(shown) - len(wanted) + 1)):
            found.append({"step": earlier["step"], "value": earlier["entered_value"]})

    return found


def blocked_target(step, elements, misses):
    """
    The near miss the step most likely names (most shared words) when
    it was rejected only because it is disabled / readonly, as
    {"key", "reason"}; else None.
    """

    if not misses:
        return None

    best = max(miss["shared_words"] for miss in misses)
    by_key = {element["key"]: element for element in elements}

    for miss in misses:
        element = by_key.get(miss["key"])

        if miss["shared_words"] != best or element is None:
            continue

        operable, reason = evaluate_operability(step, element)

        if not operable:
            return {"key": miss["key"], "reason": reason}

    return None
