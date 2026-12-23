"""Deciding one step: the model's pick, choosing among candidates, fallback and escalation."""

from qe_common import element_evidence_tokens
import model_backend
from locator_settings import (DECIDE_OUTPUT_TOKENS, DECIDE_OUTPUT_TOKENS, DECIDE_SCHEMA, FALLBACK_POOL,
                              KEEP_PER_BATCH, KEEP_PER_BATCH, MAX_SECTION_TEXT, MAX_SECTION_TEXT)
from locator_actions import NO_MATCH
from locator_prompts import build_choose_prompt, build_decide_prompt, choose_schema
from locator_evidence import compact_text
from locator_batches import narrow_step_pool, round_summary, run_filter_round
from locator_gate import element_label
from locator_gate_actions import evaluate_action_evidence
from locator_scans import check_timeline
from locator_pool import step_tokens


def decide_step(client, step, pool, previous_scan, validate=None,
                prompt_builder=None):
    """
    Qwen picks; the evidence gate and the timeline verify (or the
    supplied validate(element) -> (accepted, reason)). A rejected
    pick is removed and Qwen decides again.

    prompt_builder(remaining) overrides the step decide prompt.

    An answer that is no candidate's key is asked again with a line
    saying so (INVALID_KEY_NOTE); a prompt already asked is never sent
    again unchanged (it would get the same answer).

    Returns (element or None, reason, decisions).
    """

    decisions = []
    remaining = list(pool)
    attempts_left = len(pool) + 1
    asked = set()
    note = ""

    while remaining and attempts_left > 0:

        attempts_left -= 1

        prompt = (
            prompt_builder(remaining)
            if prompt_builder is not None
            else build_decide_prompt(step, remaining)
        ) + note

        if prompt in asked:
            break

        asked.add(prompt)
        response = client.ask(prompt, DECIDE_SCHEMA, DECIDE_OUTPUT_TOKENS, purpose="decide", steps=[step["step"]])

        key = str(response.get("selected_key") or "").strip()
        reason = str(response.get("reason") or "").strip()

        if key == NO_MATCH:
            decisions.append({
                "key": NO_MATCH,
                "no_match": True,
                "reason": reason,
            })
            return None, f"model: {reason}", decisions

        element = next((e for e in remaining if e["key"] == key), None)

        if element is None:
            decisions.append({
                "key": key,
                "rejected": "key is not one of the candidates",
            })
            note = INVALID_KEY_NOTE.format(key=key or "(no key)", no_match=NO_MATCH)
            continue

        note = ""

        if validate is not None:
            accepted, gate_reason = validate(element)
        else:
            accepted, gate_reason = evaluate_action_evidence(step, element)

            if accepted:
                accepted, gate_reason = check_timeline(element, previous_scan)

        if accepted:
            decisions.append({"key": key, "reason": reason, "accepted": True})
            return element, reason, decisions

        decisions.append({"key": key, "reason": reason, "rejected": gate_reason})
        remaining.remove(element)

    if not decisions:
        return None, "no candidates", decisions

    return None, "all candidates rejected", decisions


INVALID_KEY_NOTE = (
    '\nYour previous answer "{key}" is not one of the keys listed above. Answer with one of those keys, '
    'exactly as written, or "{no_match}".\n'
)


def choose_among(client, step, candidates, previous_scan):
    """
    Forced choice among gate-passing candidates (no NO_MATCH option).
    The pick must still pass the gate and the timeline; a rejected
    pick is removed and the model chooses again.

    Returns (element or None, reason, decisions).
    """

    decisions = []
    remaining = list(candidates)

    while remaining:

        response = client.ask(
            build_choose_prompt(step, remaining),
            choose_schema(remaining),
            DECIDE_OUTPUT_TOKENS,
            purpose="choose",
            steps=[step["step"]],
        )

        key = str(response.get("selected_key") or "").strip()
        reason = str(response.get("reason") or "").strip()

        element = next((e for e in remaining if e["key"] == key), None)

        if element is None:
            decisions.append({
                "key": key,
                "forced_choice": True,
                "rejected": "key is not one of the candidates",
            })
            break

        accepted, gate_reason = evaluate_action_evidence(step, element)

        if accepted:
            accepted, gate_reason = check_timeline(element, previous_scan)

        if accepted:
            decisions.append({
                "key": key,
                "forced_choice": True,
                "reason": reason,
                "accepted": True,
            })
            return element, reason, decisions

        decisions.append({
            "key": key,
            "forced_choice": True,
            "reason": reason,
            "rejected": gate_reason,
        })
        remaining.remove(element)

    return None, "all candidates rejected", decisions


# ============================================================
# Pipeline
# ============================================================

def retry_round_one_alone(client, step, elements, history, label="1-single-step"):
    """
    Model-only filter round for one step over `elements` (no evidence
    gate). Used by the fallback search.
    """

    pools, failed = run_filter_round(
        client,
        [step],
        elements,
        KEEP_PER_BATCH,
    )
    pool = pools[step["step"]]

    summary = round_summary(1, len(elements), pool, KEEP_PER_BATCH, failed)
    summary["round"] = label
    history.append(summary)

    return pool


def fallback_search(client, step, elements, exclude_keys, previous_scan, history):
    """
    Model-only search over the elements the prefilter did not offer.
    Returns the model's pick (to review) or None. The pick failed the
    evidence gate by construction, so it is never accepted here.
    """

    # Only elements sharing a word with the step, the most shared first
    # (near_misses' measure): the model reads a few batches, not the whole
    # crawl, and a step no crawled page shows (sharing no word) costs no call.
    tokens = step_tokens(step)
    scored = [(len(tokens & element_evidence_tokens(e)), e) for e in elements if e["key"] not in exclude_keys]
    remaining = [e for overlap, e in sorted(scored, key=lambda item: -item[0]) if overlap][:FALLBACK_POOL]

    if not remaining:
        history.append({"round": "fallback-1", "pool_in": 0, "candidates": [],
                        "note": "no element outside the evidence check shares a word with the step: no model call"})
        return None

    pool = retry_round_one_alone(
        client, step, remaining, history, label="fallback-1",
    )
    pool = narrow_step_pool(client, step, pool, history)

    if not pool:
        return None

    pick, reason, _ = decide_step(
        client,
        step,
        pool,
        previous_scan,
        validate=lambda element: check_timeline(element, previous_scan),
    )

    if pick is None:
        return None

    return {
        "key": pick["key"],
        "text": compact_text(element_label(pick), MAX_SECTION_TEXT),
        "model_reason": reason,
        "gate": evaluate_action_evidence(step, pick)[1],
    }


# ============================================================
# Pipeline
# ============================================================

def model_decision(client, step, pool, previous_scan, history, result):
    """
    The model's element among a step's gate-passing candidates: narrowed,
    decided, and - when the model vetoed candidates that all passed the
    gate - chosen among them (the objection kept as model_doubt).
    Returns (element or None, reason, decisions, the narrowed pool).
    """

    pool = narrow_step_pool(client, step, pool, history)

    element, reason, decisions = decide_step(
        client,
        step,
        pool,
        previous_scan,
    )

    # Model vetoed candidates that all passed the gate:
    # choose among them instead, keep the objection.
    vetoed = decisions and decisions[-1].get("no_match")
    rejected = {d["key"] for d in decisions if d.get("rejected")}
    remaining = [e for e in pool if e["key"] not in rejected]

    if element is None and vetoed and remaining:
        result["model_doubt"] = decisions[-1].get("reason", "")

        element, reason, forced = choose_among(
            client,
            step,
            remaining,
            previous_scan,
        )
        decisions = decisions + forced

    return element, reason, decisions, pool


def escalated_decision(escalate, step, gated, decisions, previous_scan, history, result):
    """
    Claude decides a step the local model found no accepted element for,
    among the same gate-passing candidates less those the gate or the
    timeline already rejected. Its pick passes the same checks; its
    decisions are marked "by": "claude".
    Returns (element or None, reason, decisions, the narrowed pool or None).
    """

    rejected = {d["key"] for d in decisions if d.get("rejected")}
    candidates = [e for e in gated if e["key"] not in rejected]

    if not candidates:
        return None, None, [], None

    history.append({"round": "escalated to claude", "pool_in": len(candidates),
                    "candidates": [e["key"] for e in candidates]})
    element, reason, more, narrowed = model_decision(escalate, step, candidates, previous_scan, history, result)

    for decision in more:
        decision["by"] = model_backend.CLAUDE

    result["escalated"] = {"to": model_backend.CLAUDE, "accepted": element is not None}

    return element, reason, more, narrowed
