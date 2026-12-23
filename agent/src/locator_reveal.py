"""Elements revealed by an earlier action: finding the action that shows a control."""

from qe_common import is_clickable
from locator_settings import FINAL_POOL_SIZE, FINAL_POOL_SIZE, KEEP_PER_BATCH, KEEP_PER_BATCH
from locator_prompts import build_reveal_prompt
from locator_batches import fits_one_decide_call, narrow_step_pool, round_summary, run_filter_round
from locator_gate import element_label
from locator_scans import on_the_way, SCAN_PAGES, SCAN_STATES
from locator_timeline import find_aria_openers, present_in, section_heading
from locator_decide import decide_step


# The crawl's actions that reveal an element, as the pre-action that repeats them: a hover reveals what shows on
# hover (a sub-menu), a click everything else.
REVEAL_EDGE_ACTIONS = {"click": "Click", "hover": "Hover"}


def crawl_reveal_action(to_scan, crawl_edges):
    """The pre-action ("Click" or "Hover") repeating the crawl's action that reached to_scan: a click when the crawl
    shows nothing else."""

    return REVEAL_EDGE_ACTIONS.get(((crawl_edges or {}).get(to_scan) or {}).get("type"), "Click")


def crawl_reveal(target, elements, from_scan, to_scan, crawl_edges):
    """
    The element the crawl clicked (or hovered: a menu shown on hover) in
    from_scan to reach to_scan, when that action added `target`
    (crawl_edges: the action's recorded effects); else None. A state the
    crawl reached with an action that did not add the target (content
    that arrived anyway) is no evidence. The edge's "type" says which
    action it was (crawl_reveal_action).
    """

    edge = (crawl_edges or {}).get(to_scan)

    if not edge or edge.get("from_scan") != from_scan or edge.get("type") not in REVEAL_EDGE_ACTIONS:
        return None

    opener = next((e for e in elements if e["key"] == edge.get("key")), None)
    shown = {o.get("key") for o in target.get("occurrences") or [] if o.get("scan") == to_scan}

    if opener is None or not present_in(opener, from_scan) or (edge.get("type") == "click" and not is_clickable(opener)):
        return None

    return opener if shown & set(edge.get("added") or []) else None


def find_reveal_action(client, step, target, elements, from_scan, to_scan, crawl_edges=None, used=frozenset()):
    """
    The click that turns page state from_scan into to_scan, revealing
    `target`: the crawl's own click when it added the target, else ARIA
    evidence, else the model. A control an earlier step already acts on
    (`used`: the country dropdown of step 5) is not one. Returns
    (pre_action or None, warning or None).
    """

    pre_action = {"action": "Click", "scan": from_scan}

    # 0. The crawl clicked it and the target appeared.
    opener = crawl_reveal(target, elements, from_scan, to_scan, crawl_edges)

    if opener is not None and opener["key"] not in used:
        action = crawl_reveal_action(to_scan, crawl_edges)
        pre_action.update({
            "action": action,
            "key": opener["key"],
            "method": "crawl",
            "reason": (
                f"the crawl {'hovered' if action == 'Hover' else 'clicked'} '{element_label(opener)}' "
                f"in scan {from_scan} "
                f"and '{element_label(target)}' appeared (scan {to_scan})"
            ),
        })
        return pre_action, None

    # 1. ARIA evidence.
    openers = [e for e in find_aria_openers(elements, from_scan, to_scan) if e["key"] not in used]

    if len(openers) > 1 and section_heading(target):
        same_section = [
            e for e in openers
            if section_heading(e) == section_heading(target)
        ]
        openers = same_section or openers

    if len(openers) == 1:
        pre_action.update({
            "key": openers[0]["key"],
            "method": "aria-expanded",
            "reason": (
                f"aria-expanded false -> true between scan {from_scan} "
                f"and scan {to_scan}"
            ),
        })
        return pre_action, None

    # Two states of different recordings (SCAN_STATES): the change
    # between them is the flow moving on, not a click on the page that
    # reveals something - no evidence for the model to guess from.
    start, end = SCAN_STATES.get(from_scan), SCAN_STATES.get(to_scan)

    if start and end and start[0] != end[0]:
        return None, None

    # 2. Model, over ARIA candidates or clickable elements present in
    #    both page states (same section as the target when known).
    candidates = openers or [
        e for e in elements
        if is_clickable(e)
        and e["key"] not in used
        and present_in(e, from_scan)
        and present_in(e, to_scan)
        and (
            not section_heading(target)
            or section_heading(e) == section_heading(target)
        )
    ]

    if not candidates:
        return None, (
            f"'{element_label(target)}' first appears in scan {to_scan}; "
            f"no element in scan {from_scan} was found that reveals it"
        )

    reveal_step = {
        "step": step["step"],
        "action": "Click",
        "action_type": "CLICK",
        "description": (
            f'Click the element that must be clicked to make '
            f'"{element_label(target)}" appear (for example the control '
            f"that opens the list or menu containing it)."
        ),
        "arguments": {},
        "expected_value": "",
    }

    def validate(element):
        if not is_clickable(element):
            return False, "element is not clickable"

        if not present_in(element, from_scan):
            return False, f"not present in scan {from_scan}"

        return True, "clickable and present before the reveal"

    history = []
    pool = candidates

    if len(pool) > FINAL_POOL_SIZE or not fits_one_decide_call(reveal_step, pool):
        pools, failed = run_filter_round(client, [reveal_step], pool, KEEP_PER_BATCH)
        history.append(
            round_summary(1, len(pool), pools[step["step"]], KEEP_PER_BATCH, failed)
        )
        pool = narrow_step_pool(client, reveal_step, pools[step["step"]], history)

    opener, reason, decisions = decide_step(
        client,
        reveal_step,
        pool,
        from_scan,
        validate=validate,
        prompt_builder=lambda controls: build_reveal_prompt(target, controls),
    )

    if opener is None:
        return None, (
            f"'{element_label(target)}' first appears in scan {to_scan}; "
            f"could not determine what reveals it ({reason})"
        )

    pre_action.update({
        "key": opener["key"],
        "method": "model",
        "reason": reason,
        "rounds": history,
        "decisions": decisions,
    })

    return pre_action, None


def used_controls(results):
    """The elements the steps so far act on, their reveals included: no later step's reveal."""

    return frozenset(
        [r["selected_key"] for r in results if r.get("selected_key")]
        + [p["key"] for r in results for p in r.get("pre_actions") or [] if p.get("key")]
    )


def find_reveal_actions(client, step, target, scan, elements,
                        previous_scan, explained, crawl_edges=None, used=frozenset()):
    """
    Pre-actions for every page-state change the previous steps do
    not explain. `explained` = state-changing steps since the step
    that set previous_scan (each can explain one change). A step that
    leaves the page (Enter in the search field, a link) explains the
    page it leads to: only changes between states of the target's own
    page are looked at, and a reveal is a control on that page an
    earlier step does not act on (`used`).
    """

    if scan is None:
        return [], []

    if previous_scan is None:
        # Nothing ran yet; the application opens in the first scan.
        chain = list(range(1, scan + 1))
    else:
        # The states on the way (on_the_way); the first `explained`
        # changes are the earlier steps' own.
        chain = [previous_scan] + [
            between for between in range(previous_scan + 1, scan + 1)
            if on_the_way(between, previous_scan, scan)
        ]
        page = SCAN_PAGES.get(scan)

        if explained and page and SCAN_PAGES.get(previous_scan) not in (None, page):
            # Left the page: the arrival is the leaving step's own.
            chain = [between for between in chain if SCAN_PAGES.get(between) == page]
            explained -= 1

        chain = chain[explained:]

    # A state of another page reveals nothing on this one.
    page = SCAN_PAGES.get(scan)
    chain = [between for between in chain if not page or SCAN_PAGES.get(between, page) == page]

    pre_actions = []
    warnings = []

    for from_scan, to_scan in zip(chain, chain[1:]):

        pre_action, warning = find_reveal_action(
            client,
            step,
            target,
            elements,
            from_scan,
            to_scan,
            crawl_edges,
            used,
        )

        if pre_action:
            pre_actions.append(pre_action)

        if warning:
            warnings.append(warning)

    return pre_actions, warnings
