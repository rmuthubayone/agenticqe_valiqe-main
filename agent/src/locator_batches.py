"""Packing elements into token-sized batches and the filter rounds that narrow a step's pool."""

import json
import requests
from locator_evidence import build_element_evidence
from locator_prompts import build_decide_prompt, build_filter_prompt
from locator_settings import (CHARS_PER_TOKEN_ESTIMATE, DECIDE_OUTPUT_TOKENS, FILTER_OUTPUT_TOKENS, FILTER_SCHEMA,
                              FINAL_POOL_SIZE, KEEP_PER_BATCH, MAX_BATCH_SIZE, MAX_ROUNDS, NUM_CTX)


# ============================================================
# Token budget (whole elements only)
# ============================================================

def estimate_tokens(text_length):
    return int(text_length / CHARS_PER_TOKEN_ESTIMATE) + 1


def element_line_length(element):
    # +1 for the newline that separates element lines.
    return len(
        json.dumps(build_element_evidence(element), ensure_ascii=False)
    ) + 1


def pack_batches(elements, base_prompt_length, output_tokens, max_items):
    """
    Split elements into batches of whole elements. Each batch holds
    as many elements as fit in NUM_CTX next to the fixed prompt text
    and the answer (the nearest lesser number when the next element
    would overflow), and at most max_items.
    """

    budget = NUM_CTX - output_tokens
    batch = []
    length = base_prompt_length

    for element in elements:

        line = element_line_length(element)

        if estimate_tokens(base_prompt_length + line) > budget:
            raise ValueError(
                f"Element {element.get('key')!r} alone does not fit in "
                f"NUM_CTX={NUM_CTX}."
            )

        if batch and (
            len(batch) >= max_items
            or estimate_tokens(length + line) > budget
        ):
            yield batch
            batch = []
            length = base_prompt_length

        batch.append(element)
        length += line

    if batch:
        yield batch


def fits_one_decide_call(step, candidates):
    return estimate_tokens(
        len(build_decide_prompt(step, candidates))
    ) <= NUM_CTX - DECIDE_OUTPUT_TOKENS


# ============================================================
# Filter rounds
# ============================================================

def filter_schema(keep):
    schema = json.loads(json.dumps(FILTER_SCHEMA))
    schema["properties"]["matches"]["items"]["properties"]["keys"]["maxItems"] = keep

    return schema


def filter_batch(client, steps, batch, keep):
    """
    One filter call. Returns {step_number: [keys]} restricted to keys
    present in the batch (invented keys are dropped), at most `keep`
    per step.
    """

    batch_keys = {element["key"] for element in batch}
    step_numbers = {step["step"] for step in steps}

    response = client.ask(
        build_filter_prompt(steps, batch, keep),
        filter_schema(keep),
        FILTER_OUTPUT_TOKENS,
        purpose="filter",
        steps=sorted(step_numbers, key=str),
    )

    result = {number: [] for number in step_numbers}

    for match in response.get("matches", []):

        number = match.get("step")

        if number not in result:
            continue

        for key in match.get("keys", []):
            if (
                key in batch_keys
                and key not in result[number]
                and len(result[number]) < keep
            ):
                result[number].append(key)

    return result


def run_filter_round(client, steps, elements, keep):
    """
    All `steps` over all `elements` in batches.

    Returns ({step_number: [elements]} in pool order, failed_batches).
    A batch whose model call fails (after the retry) is skipped and
    counted; the other batches still contribute candidates.
    """

    selected = {step["step"]: set() for step in steps}
    failed_batches = 0

    # Fixed prompt text (rules + steps) without any element.
    base_prompt_length = len(build_filter_prompt(steps, [], keep))

    for batch in pack_batches(
        elements,
        base_prompt_length,
        FILTER_OUTPUT_TOKENS,
        MAX_BATCH_SIZE,
    ):
        try:
            matches = filter_batch(client, steps, batch, keep)

        except (requests.RequestException, ValueError, KeyError) as error:
            failed_batches += 1
            print(f"  filter batch of {len(batch)} skipped: {error}")
            continue

        for number, keys in matches.items():
            selected[number].update(keys)

    pools = {
        number: [e for e in elements if e["key"] in keys]
        for number, keys in selected.items()
    }

    return pools, failed_batches


def narrow_step_pool(client, step, pool, history):
    """
    Round 2+ for one step, until the pool is small enough for the
    decision (and fits one decide call).
    """

    keep = KEEP_PER_BATCH

    for round_number in range(2, MAX_ROUNDS + 1):

        if (
            len(pool) <= FINAL_POOL_SIZE
            and fits_one_decide_call(step, pool)
        ):
            break

        pools, failed = run_filter_round(client, [step], pool, keep)
        narrowed = pools[step["step"]]

        history.append(
            round_summary(round_number, len(pool), narrowed, keep, failed)
        )

        if failed:
            # Narrowing with missing batches could drop the target;
            # keep the current pool instead.
            break

        if len(narrowed) >= len(pool):
            if keep == 1:
                break

            # No progress: tighten instead of looping.
            keep = 1
            continue

        if not narrowed:
            # Keep the last non-empty pool rather than losing all
            # candidates in a narrowing round.
            break

        pool = narrowed

    return pool


def round_summary(round_number, pool_in, candidates, keep, failed_batches=0):
    summary = {
        "round": round_number,
        "pool_in": pool_in,
        "keep_per_batch": keep,
        "candidates": [e["key"] for e in candidates],
    }

    if failed_batches:
        summary["failed_batches"] = failed_batches

    return summary
