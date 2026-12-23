"""
Expected results as checks: a test case's expected results become Verify
steps placed after the step they belong to. The test case file is only
read; the expanded copy is written for the pipeline.

Sources:
  - the test's "expected_results" list ("Step 3: ..." names its step);
  - a step's own "expected" field (e.g. an Excel "Expected Result"
    column), placed right after that step.

Placement of the list: each result goes to the step it shares the most
words with, keeping the list's order (an ordered alignment, so result 4
cannot land before result 3's step); of steps sharing as many, a check
step (Verify, Wait) wins. A result sharing no words is
placed by order: after the last step before the next placed result.

A result already checked by its step (a Verify / Wait step naming the
same things) adds nothing. Added steps are marked "derived_from"; the
generator runs them only when they are located (never failing a test
for a check it could not build).

Usage:
    python agent\\src\\expected_results.py <test_case.json> <expanded.json>
"""

import argparse
import json
import re
from pathlib import Path

from locator_agent import (
    ELEMENT_KIND_WORDS,
    LOAD_WORDS,
    TARGET_NOISE_WORDS,
    VISIBILITY_WORDS,
    classify_action,
)
from test_case_format import normalize_test_case
from qe_common import STATEMENT_WORDS, meaningful_tokens, tokenize_text


STEP_PREFIX = re.compile(r"^\s*step\s*(\d+)\s*[:.)\-]\s*", re.IGNORECASE)

CHECK_ACTIONS = {"VERIFY", "WAIT"}

# Words saying how, not what ("is displayed", "gets loaded").
GENERIC_WORDS = (
    VISIBILITY_WORDS | LOAD_WORDS | STATEMENT_WORDS
    | (TARGET_NOISE_WORDS - {"page"})
    | {"changed", "changes", "change", "successfully", "correctly", "properly"}
)

SUFFIXES = ("ing", "ed", "es", "s")


def stem(word):
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]

    return word


def words(text, action=""):
    return {
        stem(word)
        for word in meaningful_tokens(text) - GENERIC_WORDS - set(tokenize_text(action))
        if len(word) > 1
    }


def align(results, steps, checks=()):
    """
    {result index: step index} maximizing shared words with the
    results' order kept (several results may share a step). checks: the
    indexes of check steps (Verify, Wait); a result is an outcome, so of
    steps sharing as many words with it, a check wins over an action (the
    search results' check, not the typing of the search term). Shared
    words count double: the check's point only decides a tie.
    """

    m, n = len(results), len(steps)
    score = [[2 * len(results[i] & steps[j]) + (1 if j in checks and results[i] & steps[j] else 0)
              for j in range(n)] for i in range(m)]

    # best[i][j]: first i results, placed steps <= j - 1.
    best = [[0] * (n + 1) for _ in range(m + 1)]
    move = [[None] * (n + 1) for _ in range(m + 1)]

    for i in range(1, m + 1):
        for j in range(1, n + 1):
            options = [
                (best[i][j - 1], "left"),
                (best[i - 1][j], "skip"),
            ]

            if score[i - 1][j - 1]:
                options.append((best[i - 1][j] + score[i - 1][j - 1], "take"))

            # Ties go to the earlier step ("left").
            best[i][j], move[i][j] = max(
                options, key=lambda option: (option[0], {"left": 2, "take": 1, "skip": 0}[option[1]])
            )

    placed = {}
    i, j = m, n

    while i > 0 and j > 0:
        step = move[i][j]

        if step == "left":
            j -= 1
        elif step == "skip":
            i -= 1
        else:
            placed[i - 1] = j - 1
            i -= 1

    return placed


def expand(test_case):
    """
    (expanded test case, notes). Steps are renumbered 1..N in order;
    "label" keeps the original number ("7") or names an added check
    ("7.1": the first check after step 7).
    """

    steps = [s for s in test_case.get("steps", []) if isinstance(s, dict)]
    numbers = [s.get("step", index) for index, s in enumerate(steps, start=1)]
    step_words = [words(s.get("description", "")) for s in steps]
    after = {index: [] for index in range(len(steps))}
    notes = []

    # A step's own expected result: right after it.
    for index, step in enumerate(steps):
        if str(step.get("expected") or "").strip():
            after[index].append((str(step["expected"]).strip(), {"step_expected": numbers[index]}, "step"))

    texts = [str(t).strip() for t in test_case.get("expected_results") or [] if str(t).strip()]
    explicit = {}
    free = []

    for position, text in enumerate(texts, start=1):
        prefix = STEP_PREFIX.match(text)

        if prefix and int(prefix.group(1)) in numbers:
            explicit[position] = (numbers.index(int(prefix.group(1))), text[prefix.end():])
        else:
            free.append(position)

    result_words = {p: words(texts[p - 1]) for p in free}
    checks = {index for index, step in enumerate(steps)
              if classify_action(step.get("action", ""), step.get("description", "")) in CHECK_ACTIONS}
    placed = align([result_words[p] for p in free], step_words, checks)
    placement = {free[i]: index for i, index in placed.items()}
    placement_kind = {p: "matched" for p in placement}

    # Not matched: by order, after the last step before the next placed one.
    for k, position in enumerate(free):
        if position in placement:
            continue

        earlier = [placement[p] for p in free[:k] if p in placement]
        later = [placement[p] for p in free[k + 1:] if p in placement]
        index = max(earlier[-1] if earlier else 0, (later[0] - 1) if later else len(steps) - 1)
        placement[position] = index
        placement_kind[position] = "order"

    for position, (index, text) in explicit.items():
        placement[position] = index
        placement_kind[position] = "step prefix"

    for position in sorted(placement):
        index = placement[position]
        text = texts[position - 1]

        if position in explicit:
            text = explicit[position][1]

        after[index].append((text, {"expected_result": position}, placement_kind[position]))

    expanded = []

    for index, step in enumerate(steps):
        expanded.append({**step, "label": str(numbers[index])})
        action_type = classify_action(step.get("action", ""), step.get("description", ""))
        added = 0

        for text, source, how in after[index]:
            note = {**source, "text": text, "after_step": numbers[index], "placed": how}

            # Already checked by the step itself (a kind word more or
            # less - "popup" - is the same check).
            if (
                action_type in CHECK_ACTIONS
                and words(text)
                and words(text) - ELEMENT_KIND_WORDS <= step_words[index]
            ):
                notes.append({**note, "added": False, "reason": f"already checked by step {numbers[index]}"})
                continue

            added += 1
            label = f"{numbers[index]}.{added}"
            expanded.append({
                "action": "Verify",
                "description": text,
                "label": label,
                "derived_from": note,
            })
            notes.append({**note, "added": True, "label": label})

    for number, step in enumerate(expanded, start=1):
        step["step"] = number

    return {**test_case, "steps": expanded}, notes


def main(argv=None):

    parser = argparse.ArgumentParser(description="Expected results as checks")
    parser.add_argument("test_case", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)

    test_case = normalize_test_case(json.loads(args.test_case.read_text(encoding="utf-8")))
    expanded, notes = expand(test_case)
    expanded["expanded_from"] = str(args.test_case)
    expanded["expected_result_checks"] = notes

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(expanded, indent=4, ensure_ascii=False), encoding="utf-8")

    for note in notes:
        source = (
            f"expected result {note['expected_result']}" if "expected_result" in note
            else f"step {note['step_expected']} expected"
        )

        if note["added"]:
            print(f"  + step {note['label']} ({source}, {note['placed']}): {note['text']}")
        else:
            print(f"  - {source}: {note['reason']}: {note['text']}")

    print(f"Expanded test case: {args.output}")


if __name__ == "__main__":
    main()
