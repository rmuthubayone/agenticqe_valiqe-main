"""locate_steps: every step of a test case, with reuse of unchanged steps."""

import requests
import secret_values
import paging_steps
import step_reuse
import table_rows
from locator_settings import FINAL_POOL_SIZE, FINAL_POOL_SIZE
from locator_actions import (NO_ELEMENT_ACTIONS, NO_MATCH, OBSERVING_ACTIONS, OPTIONAL_ELEMENT_ACTIONS, PAGE_TEXT,
                             READ_ACTIONS, UNSUPPORTED_ACTIONS)
from locator_states import NEGATED_VALUE, STATE_KINDS, STEP_WORDS, value_negation, VERIFY_STATES
from locator_batches import narrow_step_pool
from locator_gate import element_label, FILLED_FORMS, form_keys, TYPING_ACTIONS
from locator_read import item_anchor
from locator_gate_actions import is_page_text_check
from locator_scans import assign_scan, evidence_context, link_landing
from locator_timeline import (apply_timeline_bound, from_now_on, option_element, present_without_reveal,
                              route_drops_best, timeline_upper_bounds, unexplained_changes, unscanned_option)
from locator_pool import near_misses, prefilter_pool, rank_pool
from locator_decide import decide_step, escalated_decision, fallback_search, model_decision
from locator_pages import (blocked_target, check_binding, entered_value_evidence, page_reference, page_state_check,
                           page_text_evidence, page_text_label)
from locator_reveal import find_reveal_actions, used_controls


def locate_steps(client, steps, elements, sources=(), crawl_edges=None, escalate=None,
                 escalate_fallback=False, reuse=None):
    """The step plan (see _locate_steps). The element checks' module state (its scans, element pool, filled
    forms) is held under the process's evidence lock while the steps are located and put back as it was when
    they are done: a build overlapping another's run repair or supervisor check never sees, or leaves, a
    half state (NEW-51)."""

    with evidence_context(sources, elements):
        return _locate_steps(client, steps, elements, sources, crawl_edges, escalate, escalate_fallback, reuse)


def _locate_steps(client, steps, elements, sources=(), crawl_edges=None, escalate=None,
                  escalate_fallback=False, reuse=None):
    """
    The step plan: each step's element, found by code and the model.
    crawl_edges: {scan: {"from_scan", "key", "type", "added"}} - the
    crawl's action between two scans of the test's crawl route
    (orchestrator.py), the evidence of a reveal action.
    escalate: a second client (Claude) for the steps the first found no
    accepted element for (escalated_decision); escalate_fallback: it
    also does their fallback search.
    reuse: a step_reuse.Reuse - a step whose text and page scans are as
    when it was found last time takes that element (GAP-08); what each
    found step depended on is kept in it for the next build.
    """

    # The scans' pages, the element pool and the filled forms are set by locate_steps (evidence_context).

    # Steps about the page itself (its title, URL, or a named page that
    # is recorded) need no element search.
    page_steps = {}

    for step in steps:
        # A page's state ("the login page is not shown") or a negated value is no page check (BUG-02).
        reference = (page_reference(step)
                     if step.get("verify_kind") not in STATE_KINDS and step.get("verify_kind") != NEGATED_VALUE
                     else None)

        if reference and page_state_check(step, reference, sources, None):
            page_steps[step["step"]] = reference

    # Step-specific pruning for every step up front: the pools also
    # bound the timeline of the steps before them.
    pools = {
        step["step"]: prefilter_pool(step, elements)
        for step in steps
        if step["action_type"] not in NO_ELEMENT_ACTIONS | UNSUPPORTED_ACTIONS
        and step["step"] not in page_steps and not negated_not_generated(step)
    }
    upper_bounds = timeline_upper_bounds(steps, pools)

    results = []
    previous_scan = None
    prints = step_reuse.scan_prints(elements, sources) if reuse is not None else {}
    by_key = {element["key"]: element for element in elements} if reuse is not None else {}
    by_identity = ({step_reuse.identity_of(element): element for element in elements}
                   if reuse is not None and reuse.proven else {})
    befores = []

    # State-changing steps since the step that set previous_scan.
    # Every test step (matched or not) happens in the real flow, so
    # each one can explain one page-state change.
    explained = 0

    for position, step in enumerate(steps):

        changes_state = step["action_type"] not in OBSERVING_ACTIONS
        explained_before_step = explained
        scan_before_step = previous_scan
        befores.append(scan_before_step)

        # Default for unmatched / not-required steps; a match resets it.
        explained += 1 if changes_state else 0

        earlier = reuse.take(step, scan_before_step, prints, by_key) if reuse is not None else None
        # NEW-133: a step a live run proved takes its element back before any search while the pool has it.
        if earlier is None and reuse is not None and reuse.proven:
            earlier = reuse.take_proven(step, prints, by_key, by_identity)

        if earlier is not None:
            # The step, the scans its element is in and the state it goes on from are as when it was found last
            # time (step_reuse, GAP-08), or a run proved its element: that element, with no search and no model call.
            previous_scan = earlier["lands_in"] if earlier.get("lands_in") is not None else earlier["scan"]
            explained = 1 if changes_state else 0
            if step["action_type"] in TYPING_ACTIONS:
                FILLED_FORMS.update(form_keys(earlier["element"]))
            why = ("kept: a live run proved it" if step["step"] in reuse.restored
                   else "reused: the step and its page scans are unchanged")
            print(f"Step {step['step']}: {earlier['element']['key']} (scan {earlier['scan']}, {why})")
            results.append(earlier)
            continue

        result = {
            "step": step["step"],
            "action": step["action"],
            "action_type": step["action_type"],
            "description": step["description"],
            "capability": step.get("capability", ""),
            "arguments": step.get("arguments", {}),
            "expected_value": step.get("expected_value", ""),
        }

        if step.get("entered_value"):
            result["entered_value"] = step["entered_value"]

        for field in ("data_value", "data_kind", "data_example"):
            if step.get(field):
                result[field] = step[field]

        for field in ("label", "derived_from", "read_reference", "verify_check"):
            if step.get(field):
                result[field] = step[field]

        if step.get("verify_kind"):
            result["verify_kind"] = step["verify_kind"]

        if step.get("wait_until"):
            result["wait_until"] = step["wait_until"]

        # A move through a list the crawl recorded the paging of ("go to the next page", "go to page 3", "load
        # more"): the link or control the crawl saw (paging_steps.py), clicked - whatever action word the step has.
        move, move_note, _, move_warning = paging_steps.paging_binding(step, sources, STEP_WORDS,
                                                                        on_scan=scan_before_step)
        if move is not None:
            step = {**step, "action_type": "CLICK"}
            result["action_type"] = "CLICK"
            pools.setdefault(step["step"], [])
            if move_warning:
                result.setdefault("warnings", []).append(move_warning)
                print(f"Step {step['step']}: WARNING {move_warning}")
        elif move_note:
            result.setdefault("warnings", []).append(move_note)

        if step["action_type"] in NO_ELEMENT_ACTIONS:
            result["status"] = "NOT_REQUIRED"
            results.append(result)
            print(f"Step {step['step']}: {step['action']} (no element)")
            continue

        if step["action_type"] in UNSUPPORTED_ACTIONS:
            result["status"] = "UNSUPPORTED"
            result["reason"] = (
                f"action type {step['action_type']} is not supported yet"
            )
            results.append(result)
            print(f"Step {step['step']}: UNSUPPORTED ({result['reason']})")
            continue

        if negated_not_generated(step):
            # No element is searched: a check of the value it names would pass exactly when the application is
            # wrong, and the value is one the page should not show (BUG-02).
            result["status"] = "UNSUPPORTED"
            result["reason"] = (f"{check_not_generated(step)} is not generated yet (a check that the value is shown "
                                "could pass exactly when the application is wrong)")
            results.append(result)
            print(f"Step {step['step']}: UNSUPPORTED ({result['reason']})")
            continue

        if FILLED_FORMS and step["action_type"] == "CLICK" and step["step"] in pools:
            # A form filled since the pools were made: its submit button is enabled now.
            pools[step["step"]] = prefilter_pool(step, elements)

        binding, binding_note = (move, move_note) if move is not None else (
            check_binding(step, elements, previous_scan, pools.get(step["step"]) or []))
        unscanned = unscanned_option(step, elements, pools.get(step["step"]) or [])

        if unscanned is not None:
            # The step names an option of a list no scan shows as an
            # element of its own: what shares some of its words (a price
            # "20,400.00" for "$20 (400 points)") is not it. The option
            # is the list control's entry of that text, opened first.
            binding = option_element(step, unscanned, elements)
            binding_note = (
                f"an option of the list control {unscanned['key']}, by its text: the scans record "
                "the list's options only as the control's text"
                if binding is not None else
                f"the step names an option of the list control {unscanned['key']}, "
                "in no scan; scan the page with the list open"
            )
            pools[step["step"]] = []

        if binding is None:
            # A table row the step names by a cell's value ("in the row where Name is Ann, click Edit"): the row
            # of the crawled page's table with that column, and the control in it (table_rows.py).
            row, row_note = table_rows.row_binding(step, elements)
            if row is not None or row_note:
                binding, binding_note = row, row_note
                pools[step["step"]] = [] if row is not None else pools.get(step["step"]) or []

        if binding_note and binding is None:
            result.setdefault("warnings", []).append(binding_note)
            print(f"Step {step['step']}: WARNING {binding_note}")

        if step["step"] in page_steps:
            result.update(page_state_check(
                step, page_steps[step["step"]], sources, previous_scan,
            ))
            results.append(result)
            print(f"Step {step['step']}: PAGE_STATE ({result['reason']})")
            continue

        # Step-specific pruning (computed above).
        pool = pools[step["step"]]
        prefiltered_keys = {e["key"] for e in pool}

        history = [{
            "round": "prefilter",
            "pool_in": len(elements),
            "candidates": [e["key"] for e in pool],
        }]
        result["rounds"] = history

        bound = upper_bounds.get(step["step"])
        # The crawl route ran the step in this scan's state: its element
        # is in it or before it (application index design 5.2).
        route_scan = step.get("route_scan")

        if (
            route_scan and (bound is None or route_scan < bound)
            and not (previous_scan and route_scan < previous_scan and from_now_on(pool, previous_scan))
            and not route_drops_best(step, pool, previous_scan, route_scan)
        ):
            bound = route_scan

        bounded = apply_timeline_bound(pool, previous_scan, bound)

        if len(bounded) < len(pool):
            history.append({
                "round": "timeline",
                "pool_in": len(pool),
                "upper_bound_scan": bound,
                **({"route_scan": route_scan} if bound == route_scan else {}),
                "candidates": [e["key"] for e in bounded],
            })
            pool = bounded

        current = from_now_on(pool, previous_scan, step)

        if current and len(current) < len(pool):
            # The current state or a later one first; an earlier state
            # of the page only when none has it (warned below).
            history.append({"round": "current state first", "pool_in": len(pool),
                            "candidates": [e["key"] for e in current]})
            pool = current

        ranked = rank_pool(step, pool)

        if ranked != pool:
            history.append({"round": "rank", "pool_in": len(pool), "candidates": [e["key"] for e in ranked]})
            pool = ranked

        element = None
        decisions = []
        reason = "no element passes the evidence check"
        unverified = None
        gated = pool    # every element passing the gate and the timeline, before narrowing

        # A verified binding needs no search (pre-actions are still found).
        if binding is not None:
            element, reason = binding, binding_note
            result["bound"] = True
            pool = []

        # Of several candidates the model decides (RUL-08: the replay of 29 past builds with the code's closest-
        # wording choice off decided every step alike, at 6% more locate calls; the choice is no longer made here).
        local_error = None

        try:
            if pool:
                try:
                    element, reason, decisions, pool = model_decision(
                        client, step, pool, previous_scan, history, result,
                    )
                except (requests.RequestException, ValueError, KeyError) as error:
                    if escalate is None:
                        raise
                    # The local model failed: Claude decides among the same candidates (BUG-15).
                    local_error = error
                    history.append({"round": "local model failed", "pool_in": len(pool), "error": str(error)})
                    result.setdefault("warnings", []).append(
                        f"the local model failed ({error}); Claude was asked instead")
                    print(f"Step {step['step']}: local model failed ({error})")

            if element is None and escalate is not None and pool:
                print(f"Step {step['step']}: no accepted element; asking Claude")
                found, why, more, narrowed = escalated_decision(
                    escalate, step, gated, decisions, previous_scan, history, result,
                )
                decisions = decisions + more

                if found is not None:
                    element, reason, pool = found, why, narrowed
                    result.pop("model_doubt", None)

            if (
                element is None
                and step["action_type"] not in OPTIONAL_ELEMENT_ACTIONS
            ):
                unverified = fallback_search(
                    escalate if escalate is not None and (escalate_fallback or local_error is not None) else client,
                    step,
                    elements,
                    prefiltered_keys,
                    previous_scan,
                    history,
                )

        except (requests.RequestException, ValueError, KeyError) as error:
            # One failing step must not lose the rest of the plan.
            result["status"] = "ERROR"
            result["reason"] = f"model call failed: {error}" + (
                f" (after the local model failed: {local_error})" if local_error is not None else "")
            results.append(result)
            print(f"Step {step['step']}: ERROR ({error})")
            continue

        result["decisions"] = decisions

        if element is None:
            result["near_misses"] = near_misses(
                step,
                elements,
                {d["key"] for d in decisions if d.get("accepted")},
            )

            if unverified:
                result["unverified_candidate"] = unverified

        failed_batches = sum(r.get("failed_batches", 0) for r in history)

        if element is None and failed_batches:
            # Part of the elements was never examined, so absence of
            # a match is not evidence of NO_MATCH.
            result["status"] = "ERROR"
            result["reason"] = (
                f"no accepted match, and {failed_batches} filter "
                f"batch(es) failed; the target may be in them ({reason})"
            )
            results.append(result)
            print(f"Step {step['step']}: ERROR ({result['reason']})")
            continue

        blocked = blocked_target(step, elements, result.get("near_misses", []))

        if element is None and blocked:
            # The step names an element that exists but is disabled /
            # readonly: acting on the page instead would hit whatever
            # has focus.
            result["status"] = NO_MATCH
            result["reason"] = f"{blocked['key']}: {blocked['reason']}"
            results.append(result)
            print(f"Step {step['step']}: NO_MATCH ({result['reason']})")
            continue

        if element is None and step["action_type"] in OPTIONAL_ELEMENT_ACTIONS:
            result["status"] = "NOT_REQUIRED"
            result["reason"] = (
                f"no specific element ({reason}); the action applies "
                "to the page / focused element"
            )
            results.append(result)
            print(f"Step {step['step']}: {step['action']} (page level)")
            continue

        if (element is None and step["action_type"] == "VERIFY" and step.get("expected_value")
                and step.get("verify_kind") in (NEGATED_VALUE, "hidden") and state_check_generated(step)):
            # A value said not to be shown ("the status is not \"Pending\"", "the text \"Error\" is absent") is on
            # no recorded page when the application is right: it is checked as shown nowhere on the page (GAP-02).
            result.update({
                "status": PAGE_TEXT,
                "absent": True,
                "reason": (f"no element located ({reason}); '{step['expected_value']}' is checked as not shown "
                           "anywhere on the page"),
                "page_label": [],
            })
            results.append(result)
            print(f"Step {step['step']}: PAGE_TEXT ('{step['expected_value']}' not shown)")
            continue

        reference = (page_reference(step, implicit=True)
                     if element is None and step.get("verify_kind") not in STATE_KINDS else None)

        if reference:
            check = page_state_check(step, reference, sources, previous_scan)

            if check:
                result.update(check)
                results.append(result)
                print(f"Step {step['step']}: PAGE_STATE ({result['reason']})")
                continue

            # A named page in no recorded scan: no check without evidence.
            result["page_reference"] = sorted(reference[1])

        seen = (page_text_evidence(step["expected_value"], elements)
                if element is None and is_page_text_check(step) and not reference else [])
        # A value the test itself enters in an earlier step is evidence too: the recorded pages show other data.
        entered = (entered_value_evidence(step["expected_value"], steps[:position])
                   if element is None and is_page_text_check(step) and not reference and not seen else [])

        if element is None and entered:
            result.update({
                "status": PAGE_TEXT,
                "reason": (
                    f"no element located ({reason}); '{step['expected_value']}' has the value the test enters in "
                    f"step {entered[0]['step']} ('{entered[0]['value']}'): it is checked as visible text"
                    + (f" in one place with '{' '.join(page_text_label(step))}'" if page_text_label(step)
                       else " anywhere on the page")
                ),
                "entered_in": entered,
                "page_label": page_text_label(step),
            })
            results.append(result)
            print(f"Step {step['step']}: PAGE_TEXT ('{step['expected_value']}', entered in step {entered[0]['step']})")
            continue

        if element is None and is_page_text_check(step) and not reference and not seen:
            # The value is on no recorded page: a page-wide text check would pass or fail by accident. The step
            # is not automated, with the reason (BUG-03).
            reason = (f"{reason}; '{step['expected_value']}' is on no recorded page: no check is generated "
                      "without evidence (scan a page showing it, or name its element)")
            # its diagnosis: a page not recorded yet, not the test case's wording (locator_diagnose, NEW-104)
            result["unrecorded_value"] = step["expected_value"]

        if element is None and seen:
            # A value to verify but no element: the value is checked
            # as visible text (robot_generator) - in one place with the
            # words naming it when the step names it, else anywhere.
            label = page_text_label(step)
            result.update({
                "status": PAGE_TEXT,
                "reason": (
                    f"no element located ({reason}); '{step['expected_value']}' "
                    + (f"is checked as visible text in one place with '{' '.join(label)}'" if label
                       else "is checked as visible text anywhere on the page")
                ),
                "seen_on": seen,
                "page_label": label,
            })

            later = [s["scan"] for s in seen if previous_scan is None or s["scan"] >= previous_scan]
            result["scan"] = min(later or [s["scan"] for s in seen])

            results.append(result)
            print(f"Step {step['step']}: PAGE_TEXT ('{step['expected_value']}', seen on {[s['key'] for s in seen]})")
            continue

        if element is None and step.get("expected_value") and not state_check_generated(step):
            # A value said to be hidden ("the text \"Error\" is absent") is on no page when the application is
            # right: the step is not automated for its check, not for the element missing (BUG-02).
            result["status"] = "UNSUPPORTED"
            result["reason"] = (f"{check_not_generated(step)} is not generated yet; no recorded element shows "
                                f"'{step['expected_value']}' ({reason})")
            print(f"Step {step['step']}: UNSUPPORTED ({result['reason']})")
        elif element is None:
            result["status"] = NO_MATCH
            result["reason"] = reason
            print(f"Step {step['step']}: NO_MATCH ({reason})")

            if unverified:
                print(
                    f"Step {step['step']}: REVIEW unverified candidate "
                    f"{unverified['key']} ({unverified['gate']})"
                )
        else:
            def reveal(target):
                at = assign_scan(target, previous_scan, step.get("route_scan"))

                try:
                    found, notes = find_reveal_actions(
                        client,
                        step,
                        target,
                        at,
                        elements,
                        previous_scan,
                        explained_before_step,
                        crawl_edges,
                        used_controls(results),
                    )
                except (requests.RequestException, ValueError, KeyError) as error:
                    found, notes = [], [f"reveal search failed: {error}"]

                return at, found, notes

            scan, pre_actions, warnings = reveal(element)

            # An acting step's element that appears only after a page
            # change no step makes (a hidden close icon labelled like
            # the step): another candidate already on the page is
            # preferred - from the narrowed pool, else from every
            # element that passed the gate (narrowing may have dropped
            # it); without one, the element is kept as before.
            if (
                changes_state
                and not result.get("bound")
                and unexplained_changes(scan, previous_scan, explained_before_step, pre_actions) > 0
            ):
                def already_on_page(candidates):
                    return [
                        e for e in candidates
                        if e["key"] != element["key"]
                        and present_without_reveal(e, previous_scan, explained_before_step)
                    ]

                try:
                    on_page = already_on_page(pool) or already_on_page(gated)

                    if len(on_page) > FINAL_POOL_SIZE:
                        on_page = narrow_step_pool(client, step, on_page, history)

                    other, other_reason, other_decisions = (
                        decide_step(client, step, on_page, previous_scan)
                        if on_page else (None, "", [])
                    )
                except (requests.RequestException, ValueError, KeyError):
                    other = None

                if other is not None:
                    note = (
                        f"'{element_label(element)}' ({element['key']}) appears only after a page "
                        f"change no step makes (scans {element.get('scans')}); "
                        f"'{element_label(other)}' ({other['key']}), already on the page, chosen instead"
                    )
                    decisions = decisions + other_decisions
                    result["decisions"] = decisions
                    element, reason = other, other_reason
                    scan, pre_actions, warnings = reveal(element)
                    warnings = [note] + warnings

            if element.get("option_of"):
                # Its list is opened by clicking the control - only while
                # the option is not shown (robot_generator REVEAL_KEYWORD).
                pre_actions = [{
                    "action": "Click", "scan": scan, "key": element["option_of"], "method": "list-control",
                    "reason": f"the list control {element['option_of']} opens the list the option is in",
                }]
                warnings = [binding_note] + warnings

            if pre_actions:
                result["pre_actions"] = pre_actions

            if previous_scan and scan is not None and scan < previous_scan:
                warnings = warnings + [
                    f"uses state {scan} of the page, recorded before the previous step's state "
                    f"{previous_scan}: the flow comes back to an earlier state of the same page"
                ]

            if warnings:
                result["warnings"] = warnings

            for pre_action in pre_actions:
                print(
                    f"Step {step['step']}: pre-action Click "
                    f"{pre_action['key']} (scan {pre_action['scan']}, "
                    f"{pre_action['method']})"
                )

            for warning in warnings:
                print(f"Step {step['step']}: WARNING {warning}")

            previous_scan = scan
            explained = 1 if changes_state else 0
            landing = link_landing(element, scan) if step["action_type"] == "CLICK" and scan else None

            if landing is not None:
                # The link goes back to a page recorded only before this state: the next step goes on from it.
                result["lands_in"] = landing
                previous_scan = landing
                print(f"Step {step['step']}: the link leads to a page recorded before state {scan}; "
                      f"the next step goes on from its state {landing}")

            result.update({
                "status": "MATCH",
                "selected_key": element["key"],
                "scan": scan,
                "reason": reason,
                "element": element,
            })

            if step["action_type"] in TYPING_ACTIONS:
                FILLED_FORMS.update(form_keys(element))
                # NEW-169: a value typed into a password-type field is secret in every later prompt of this process
                secret_values.remember_step_secrets(step, element)

            if step["action_type"] in READ_ACTIONS and step.get("data_value"):
                # The selector part naming the item: the generator puts
                # the step's item in its place (robot_generator.py).
                result["item_anchor"] = item_anchor(element, step)

            print(
                f"Step {step['step']}: {element['key']} "
                f"(scan {scan}, scans {element.get('scans')})"
            )

            if not state_check_generated(step):
                # The generator has no check of this state yet: a visibility or text check in its place would pass
                # whatever the state. The step is not automated; the element found is kept as evidence (BUG-02).
                not_generated_state(result)
                previous_scan, explained = scan_before_step, explained_before_step
                print(f"Step {step['step']}: UNSUPPORTED ({result['reason']})")

        results.append(result)

    if reuse is not None and len(results) == len(steps):
        for step, result, before in zip(steps, results, befores):
            reuse.keep(step, result, before, prints)

    return results


def state_check_generated(step):
    """
    Whether the generator builds the check a Verify step asks for: of
    the state it checks, or that a value is not shown (catalog
    verify_states generated).
    """

    kind = step.get("verify_kind")

    if kind not in STATE_KINDS and kind != NEGATED_VALUE:
        return True

    if kind not in VERIFY_STATES["generated"]:
        return False

    if kind == NEGATED_VALUE:
        # A value given as data in a step saying a negation elsewhere: the negation may be about something else, and
        # a check that the value is not shown would pass when the application is wrong.
        negation = value_negation(step.get("description"), step.get("expected_value"))
        return not (negation and not negation[1])

    return True


def check_not_generated(step):
    """The check of a Verify step the generator does not build yet ("a check that the element is hidden"), else None."""

    if state_check_generated(step):
        return None

    if step["verify_kind"] == NEGATED_VALUE:
        negation = value_negation(step.get("description"), step.get("expected_value"))
        if negation and not negation[1]:
            # The value is not in the description: the negation may be about something else.
            return f"a check of '{step.get('expected_value')}' in a step that says '{negation[0]}', which may negate it"
        return f"a check that '{step.get('expected_value')}' is not shown"

    return f"a check that the element is {step['verify_kind']}"


def negated_not_generated(step):
    """A negated value check (NEGATED_VALUE) whose check the generator does not build yet."""

    return step.get("verify_kind") == NEGATED_VALUE and not state_check_generated(step)


def not_generated_state(result):
    """A located state check whose state has no generated check: reported as not automated, with the element found."""

    element = result.pop("element")
    found = {"key": element["key"], "scan": result.pop("scan", None), "text": element_label(element)}
    pre_actions = result.pop("pre_actions", None)

    if pre_actions:
        found["pre_actions"] = pre_actions

    result.pop("selected_key", None)
    result.pop("item_anchor", None)
    result.pop("lands_in", None)
    result.update({
        "status": "UNSUPPORTED",
        "state_element": found,
        "reason": (f"a check that the element is {result['verify_kind']} is not generated yet (only its visibility "
                   f"or text could be checked, which passes whatever its state); the element is {element['key']} "
                   f"\"{found['text']}\" ({result.get('reason', '')})"),
    })
