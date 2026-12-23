"""
Iterative Locator Agent.

For every test step, find the element it acts on / verifies in the
merged scan pool (agent/src/scan_merger.py), and the page state (scan)
the step runs in.

    Prefilter per step: only elements passing the evidence gate
              (right kind, shows the value, names the target)
    Rounds    per step, while its pool > FINAL_POOL_SIZE: batches of
              whole elements packed to the token budget (at most
              MAX_BATCH_SIZE) -> up to KEEP_PER_BATCH per batch
              (stops after MAX_ROUNDS)
    Decide    per step: Qwen picks one candidate or NO_MATCH;
              the pick must pass the evidence gate and the page-state
              timeline, otherwise it is removed and Qwen decides again
    Fallback  no accepted element: Qwen searches the rest of the pool;
              its pick is recorded as unverified_candidate for review
              (never accepted), with the closest near_misses
    Claude    agent/model_config.json "locator" (model_backend.py):
              use: claude - Claude instead of Qwen for every call;
              escalate_to: claude - a step Qwen found no accepted
              element for is decided again by Claude among the same
              gate-passing candidates (its pick passes the same gate
              and timeline); escalate_fallback: true - Claude also
              does the fallback search

Files (ARC-60): this file is the entry point (main, the command line below) and re-exports every name of the
locator_*.py parts, so `locator_agent.<name>` still works for the build and the tests:
    locator_settings    the model, limits, schemas and the values the platform may override
    locator_actions / locator_states / locator_steps    what a step means: actions, states, entered values
    locator_evidence / locator_prompts / locator_batches / locator_client    evidence, prompts, batches, model calls
    locator_gate / locator_read / locator_gate_actions    the evidence gate
    locator_scans / locator_timeline / locator_pool / locator_pages    scan states, timeline, candidate pool, page checks
    locator_decide / locator_reveal / locator_run / locator_diagnose    deciding a step, all steps, diagnoses

Usage:
    python agent\\src\\locator_agent.py <merged_elements.json> [<step_plan.json>]
        [--test-case generated\\test_case.json]
        [--capability-plan generated\\capability_plan.json]
"""

import argparse
import contextlib
import difflib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

from qe_common import (
    PLACE_PATTERN,
    QUOTED_PATTERN,
    STATEMENT_WORDS,
    STOPWORDS,
    TARGET_COVERAGE,
    build_step_capability_map,
    element_context_tokens,
    element_evidence_tokens,
    element_text_tokens,
    evaluate_located_target,
    evaluate_step_evidence,
    extract_expected_value,
    extract_quoted_phrases,
    extract_target,
    extract_test_steps,
    get_dom_name,
    get_dom_selector,
    get_dom_text,
    has_value_words,
    is_clickable,
    is_list_control,
    is_number_word,
    meaningful_tokens,
    normalize_text,
    place_matches,
    quoted_phrase,
    read_reference,
    shows_value,
    split_identifier,
    extended,
    settings_extension,
    split_place,
    tokenize_text,
    value_words,
    element_shown_text,
    first_field,
    ollama_post,
    ollama_request,
    prompt_overflow,
    retry_options,
)
from qe_common import LANGUAGE_WORDS, overrides_for, language_list, language_words
import learning_store
import prompts
import paging_steps
import step_reuse
import table_rows
import verify_checks
import model_backend
from model_usage import record as record_model_usage
from workspace import interim_file
import framework_words
import untrusted_text
from locator_settings import (_SET, _SET2, CHARS_PER_TOKEN_ESTIMATE, CHARS_PER_TOKEN_ESTIMATE,
                              DECIDE_OUTPUT_TOKENS, DECIDE_OUTPUT_TOKENS, DECIDE_SCHEMA, EVIDENCE_FIELDS,
                              FALLBACK_POOL, FILTER_OUTPUT_TOKENS, FILTER_OUTPUT_TOKENS, FILTER_SCHEMA,
                              FINAL_POOL_SIZE, FINAL_POOL_SIZE, KEEP_PER_BATCH, KEEP_PER_BATCH, MAX_ATTEMPTS,
                              MAX_ATTEMPTS, MAX_BATCH_SIZE, MAX_BATCH_SIZE, MAX_EVIDENCE_TEXT, MAX_EVIDENCE_TEXT,
                              MAX_ROUNDS, MAX_ROUNDS, MAX_SECTION_TEXT, MAX_SECTION_TEXT, MAX_SEEN_ON, MAX_SEEN_ON,
                              MIN_PAGE_COVERAGE, MIN_PAGE_COVERAGE, MIN_TYPO_LENGTH, MIN_TYPO_LENGTH, MODEL, MODEL,
                              NAMED_COVERAGE, NAMED_COVERAGE, NEAR_MISS_COUNT, NEAR_MISS_COUNT, NUM_CTX, NUM_CTX,
                              OLLAMA_URL, OLLAMA_URL, READ_PLACE_COVERAGE, READ_PLACE_COVERAGE,
                              REQUEST_TIMEOUT, REQUEST_TIMEOUT, RETRY_TEMPERATURE, RETRY_TEMPERATURE,
                              TYPO_SIMILARITY, TYPO_SIMILARITY, UNLOAD_EVERY_CALL, UNLOAD_EVERY_CALL)
from locator_actions import (ACTION_CATALOG, ACTION_SYNONYMS, CHECKABLE_ROLES, CLOSE_CONTROLS,
                             COMPARISON_WORDS, EDITABLE_ROLES, ELEMENT_KIND_WORDS, ENTERED_VALUE_ACTIONS,
                             GATE_DELEGATED_ACTIONS, load_action_catalog, LOAD_WORDS, NO_ELEMENT_ACTIONS, NO_MATCH,
                             NO_VALUE_ACTIONS, NON_TEXT_INPUT_TYPES, OBSERVING_ACTIONS, OPTIONAL_ELEMENT_ACTIONS,
                             PAGE_CHECK_ACTIONS, PAGE_CONTEXT_WORDS, PAGE_KIND_WORDS, PAGE_PROPERTY_WORDS,
                             PAGE_STATE, PAGE_TEXT, READ_ACTIONS, READ_WORDS, REFERENCE_ACTIONS, RULE_LINK_LANDING,
                             RULE_NAMED_PLACE, RULE_VALUE_CELL, RULE_WORD_STEM, step_target_words,
                             TARGET_NOISE_WORDS, TEXT_CHECK_ACTIONS, TYPED_VALUES, UNKNOWN_ACTION,
                             UNSUPPORTED_ACTIONS, VERIFY_PHRASES)
from locator_states import (ACTION_RULE_ALIASES, ACTION_RULE_LINES, BROWSER_CHECK_ACTIONS, CHECK_KINDS,
                            CLAUSE_BREAK_PATTERN, CLAUSE_NEGATION_PATTERN, NEGATED_VALUE, NEGATION_PATTERN,
                            read_state, says_negation, SHOWN_VALUE_ACTIONS, STATE_KINDS, STATE_OF_VERB,
                            STATE_OF_WORD, STATE_PATTERN, statement_span, STEP_WORDS, subject_negation,
                            subject_negation_match, SUBJECT_NEGATION_PATTERN, value_negation, value_span,
                            verify_state, VERIFY_STATES, VISIBILITY_PATTERN, VISIBILITY_WORDS, without_state_phrase,
                            words_pattern)
from locator_prompts import (build_choose_prompt, build_decide_prompt, build_filter_prompt, build_reveal_prompt,
                             CHOOSE_PROMPT, choose_schema, data, DECIDE_PROMPT, FILTER_PROMPT, load_json, NL, noted,
                             REVEAL_PROMPT, with_learned)
from locator_steps import (_ends_with_word, _starts_with_word, build_step_contexts, classify_action, described_value,
                           drag_parts, extract_entered_value, field_labels, has_words, is_visibility_check,
                           quoted_parts, refined_action, unquoted_value, wait_seconds)
from locator_evidence import (action_rules_for, build_element_evidence, build_step_evidence, compact_text,
                              frame_label, is_close_step, is_state_check, rule_key, to_json_lines, values_rule_for)
from locator_batches import (element_line_length, estimate_tokens, filter_batch, filter_schema, fits_one_decide_call,
                             narrow_step_pool, pack_batches, round_summary, run_filter_round)
from locator_client import QwenClient
from locator_gate import (blocked_in_state, ELEMENT_KIND_CHECKS, element_label, element_states, enabled_by_filling,
                          evaluate_data_evidence, evaluate_layout_place, evaluate_list_control_evidence,
                          evaluate_operability, evaluate_visibility_evidence, FILLED_FORMS, form_keys,
                          gate_target_tokens, is_checkable, is_editable, is_file_input, is_placed, KEY_ACTIONS,
                          list_control_names, LIST_KIND_WORDS, mask_numbers, MAX_PLACE_GAP, names_list_option,
                          NEARBY_LABEL_ACTIONS, OPERATING_ACTIONS, OPTION_KIND_WORDS, PLACE_ELEMENTS, place_relation,
                          PLACE_SLACK, RELATIONS, target_coverage, target_tokens, TYPING_ACTIONS)
from locator_read import (_kind_words, ANCHOR_PATTERN, ANCHORED_KINDS, closed_thing_tokens, evaluate_close_evidence,
                          evaluate_named_field, evaluate_read_evidence, evaluate_value_cell, IDENTITY_ATTRIBUTES,
                          identity_names, is_label_tag, item_anchor, item_kind_words, LABEL_TAGS, label_text,
                          MIN_STEM_LENGTH, named_words, names_its_own_place, names_whole_text, on_same_page,
                          place_tokens, quoted_label_not_shown, READ_NOISE_WORDS, read_target, read_tokens,
                          read_words, shows_a_value, shows_only_a_value, stems, value_cell_of, without_reference,
                          WORD_ENDINGS, WORD_LETTERS, word_stem)
from locator_gate_actions import (CONTAINER_PLACE_WORDS, COPULA_WORDS, evaluate_action_evidence, in_table,
                                  is_page_text_check, LINKING_WORDS, LIST_PLACE_WORDS, named_place_words,
                                  outside_named_section, outside_named_table, QUOTED_TEXT, STRUCTURAL_PLACE_WORDS,
                                  TABLE_CLASS_WORDS, TABLE_PLACE_WORDS, TABLE_ROLES, TABLE_TAGS)
from locator_scans import (assign_scan, check_timeline, evidence_context, EVIDENCE_LOCK, link_landing,
                           MAX_STATE_WALK, on_the_way, page_address, same_page_scans, SCAN_FILE, SCAN_PAGES,
                           SCAN_STATES, SCAN_URLS, set_scan_pages)
from locator_timeline import (apply_timeline_bound, find_aria_openers, from_now_on, GO_BACK_KINDS, GO_BACK_NAMES,
                              GO_BACK_PATTERN, GO_BACK_WORDS, goes_back, latest_scan, NAVIGATING_ACTIONS,
                              option_element, option_text, present_in, present_without_reveal, reachable_scans,
                              route_drops_best, section_heading, state_by_selector, timeline_upper_bounds,
                              unexplained_changes, unscanned_option)
from locator_pool import (closeness, closest_by_code, DIALOG_ROLES, in_dialog, named_value, names_element_exactly,
                          names_popup, naming_tokens, near_misses, place_score, POPUP_WORDS, prefilter_pool,
                          rank_pool, step_tokens, step_words)
from locator_decide import (choose_among, decide_step, escalated_decision, fallback_search, INVALID_KEY_NOTE,
                            model_decision, retry_round_one_alone)
from locator_reveal import (crawl_reveal, crawl_reveal_action, find_reveal_action, find_reveal_actions,
                            REVEAL_EDGE_ACTIONS, used_controls)
from locator_pages import (blocked_target, check_binding, entered_value_evidence, page_reference, page_state_check,
                           page_text_evidence, page_text_label, page_vocabulary, quoted_target_words, recorded_pages)
from locator_run import (check_not_generated, locate_steps, negated_not_generated, not_generated_state,
                         state_check_generated)
from locator_diagnose import (add_diagnoses, add_recorded_pages, closest_element, describe_element, diagnose_closest,
                              diagnose_quoted_text, diagnose_step, FIX_PIPELINE, FIX_SCAN, FIX_TEST_CASE,
                              make_diagnosis, page_part, ScanVocabulary, shown_text, WRONG_KIND_REASONS)


def main(argv=None):

    parser = argparse.ArgumentParser(description="Iterative locator agent")
    parser.add_argument("merged_elements", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--test-case", type=Path)
    parser.add_argument(
        "--capability-plan",
        type=Path,
    )
    # Per-step reuse (step_reuse, GAP-08): the record of the last build's found steps, and the key of the build's
    # finding settings (code, settings, learned examples) it must have been made with.
    parser.add_argument("--reuse-file", type=Path, default=None)
    parser.add_argument("--reuse-key", default=None)
    # NEW-133: the steps a live run proved (run_repair.proven_for_search), given their element before any search.
    parser.add_argument("--proven-file", type=Path, default=None)
    args = parser.parse_args(argv)
    args.output = args.output or interim_file("step_plan", __file__)
    args.test_case = args.test_case or interim_file("test_case", __file__)
    args.capability_plan = args.capability_plan or interim_file("capability_plan", __file__)

    print("=" * 70)
    print("ITERATIVE LOCATOR AGENT")
    print("=" * 70)

    test_case = load_json(args.test_case)
    steps = build_step_contexts(
        test_case,
        load_json(args.capability_plan),
    )
    merged = load_json(args.merged_elements)
    elements = merged.get("elements", [])
    sources = merged.get("metadata", {}).get("sources", [])

    print(f"Steps    : {len(steps)}")
    print(f"Elements : {len(elements)}")
    print()

    locator_model = model_backend.activity("locator")
    client = QwenClient(locator_model["use"])
    escalate = QwenClient(model_backend.CLAUDE) if locator_model["escalate_to"] else None
    print(f"Model    : {locator_model['use']}"
          + (f", then {locator_model['escalate_to']} for a step with no accepted element" if escalate else ""))
    started = time.time()

    # Per-step reuse (GAP-08): with the build's finding settings as the key, a step found last time with the
    # same text and page scans keeps its element.
    proven = load_json(args.proven_file) if args.proven_file and args.proven_file.exists() else {}
    reuse = (step_reuse.Reuse(args.reuse_file, step_reuse.finding_key(args.reuse_key), proven)
             if args.reuse_file and args.reuse_key else None)

    try:
        crawl_edges = {int(scan): edge for scan, edge in (test_case.get("crawl_edges") or {}).items()}
        results = locate_steps(client, steps, elements, sources, crawl_edges, escalate,
                               bool(locator_model.get("escalate_fallback")), reuse=reuse)
    finally:
        client.close()

        if escalate is not None:
            escalate.close()

    add_recorded_pages(results, sources, test_case)
    add_diagnoses(results, steps, elements, sources)

    elapsed = round(time.time() - started, 1)

    output = {
        "metadata": {
            "model": MODEL,
            "source": str(args.merged_elements),
            "test_case": str(args.test_case),
            "capability_plan": str(args.capability_plan),
            "element_count": len(elements),
            "max_batch_size": MAX_BATCH_SIZE,
            "keep_per_batch": KEEP_PER_BATCH,
            "final_pool_size": FINAL_POOL_SIZE,
            "max_rounds": MAX_ROUNDS,
            "num_ctx": NUM_CTX,
            "backend": client.backend,
            "model_calls": client.calls,
            "failed_model_calls": client.failures,
            "escalated_to": escalate.backend if escalate is not None else None,
            "escalated_calls": escalate.calls if escalate is not None else 0,
            "escalated_steps": [r["step"] for r in results if r.get("escalated")],
            "steps_reused": list(reuse.reused) if reuse is not None else [],
            "steps_proven": list(reuse.restored) if reuse is not None else [],
            "seconds": elapsed,
        },
        "steps": results,
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)

    with open(args.output, "w", encoding="utf-8") as file:
        json.dump(output, file, indent=4, ensure_ascii=False)

    if reuse is not None:
        reuse.save(args.reuse_file)

    print()
    print(f"Model calls: {client.calls}, {elapsed}s")
    if reuse is not None:
        print(f"Steps reused (unchanged since the last build): {len(reuse.reused)} of {len(results)}")
        if reuse.restored:
            print(f"Steps kept as a live run proved them (no search): {len(reuse.restored)}")
    print(f"Step plan written to: {args.output.resolve()}")


if __name__ == "__main__":
    main()
