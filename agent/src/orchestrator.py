"""
Orchestrator: the Agentic QE pipeline end to end.

Pipeline per test (stage registry STAGES, in order; STAGE_TITLES name them;
STAGE_GROUPS are the build's steps as a person sees them - Identify pages and
elements runs route, prune and merge, Plan steps, elements and pages runs plan,
locate and pages):

    expand    expected_results.py enrich test cases: the test's expected results as added
                                  checks -> test_case.checks.json (the test case is only read),
                                  and the test data marked by its rules (test_data.py) ->
                                  test_case.data.json, test_case.expanded.json (what the later
                                  stages read). First, a test with abstract steps
                                  (concrete_steps.abstract_steps, code) is built from a copy
                                  with them made concrete by Claude (concrete_steps.py, once
                                  per version of the steps; a person's decisions on the Make
                                  concrete page first) -> test_case.concrete.json; an
                                  abstract step whose proposal failed a check, or that Claude
                                  asked about, stops the build until a person decides it
    route     crawl_scans.py      identify pages and elements: the page state each step runs
                                  in (an added check only where the test already is), the
                                  element it found checked by Find elements' own check on the
                                  step's words (the next one when it fails), the crawl's data
                                  decisions -> route.json and the data copies; routed again
                                  only when the test with its checks, its data decisions, the
                                  data settings, the crawl or the route's code changed; a
                                  stage after it, and a run job, read the saved route
    prune     dom_pruner.py       each scan cleaned -> generated/pages/<Page>/<n>.pruned.json,
                                  shared by all tests: the crawler's cleaned file when it was
                                  made from this scan by this code, else cleaned now
    merge     scan_merger.py      the test's cleaned scans -> merged_elements.json;
                                  merged again only when those changed; then the route's
                                  elements as merged elements -> test_case.bound.json (locate)
    plan      local_Agent.py      plan steps: test case, with the data the crawl settled
                                  -> capability_plan.json (model)
    locate    locator_agent.py    steps -> step_plan.json: the route's element when it passes
                                  the check, else searched (code, then the model)
              plan and locate are reused when their inputs (test case, plan
              mapping, merged scans, model-stage code - for the plan only the
              locator code it uses) are unchanged; --fresh asks the model
              again; a stage that runs again says why
    pages     local_Agent.py      capability plan regrouped under the recorded pages
    generate  model_builder.py    -> the test model <suite>.parts.json + .json (data), in no
                                  framework's language; then each build target's suite writer
                                  its framework map names (Robot: robot_generator.py ->
                                  <suite>.robot, from the model); Playwright: none
    publish   framework_publisher.py   the tests' models -> Apps/<app>/ in the chosen framework's language
                                  (the shared publish engine: pages, locators, tests, data); a build
                                  with no framework chosen (--framework, --framework-targets) is refused
    run       robot               the published test: dry run (default), live, or none;
                                  batch with --parallel N: all tests in one pabot run

Supervision (supervisor.py, after route, plan, locate, pages, generate and a
failed run, when its mode for the stage is fix or report - off by default, set in
the platform's Agent settings): Claude checks the stage's output on the
user's Claude plan and fixes it where the evidence allows; a generate or run
fix runs the build again from the fixed stage, at most MAX_FIX_ROUNDS times.
A check that cannot run is a WARNING. Every build's Claude calls, with their
tokens (plan-based usage): <out>/claude_usage.json, and every build's and
run's in <out>/logs/claude_usage/<build>.json.

Crawl (Phase 3, optional, before everything else): --crawl-config <file>
runs crawler.py on that config (--crawl-site: site mode) and uses its
output as --scans-dir. A --scans-dir holding a crawler output (pages
with states.json / transitions.json / scans/, here or one level down)
gives each test the states its steps go through, in order, by following
the steps through the crawl's state graph (crawl_scans.py): no "page"
fields needed. The merge stage binds each step to the element the
route matched (test_case.bound.json, read by the locate stage only; the
locator agent checks each binding).
run_report.json lists the route ("crawl_route", "crawl_bindings").

Test data (test_data.py): before the stages, each quoted value of a step
is decided to be data (a keyword argument: a product, a size) or a label
- marked ||like this|| (agent/src/test_data.json "marker"), a data kind
the step names, or the crawl's evidence. The pipeline then reads
test_case.data.json (the test case with marked values quoted and
"data" / "data_kind" / "data_example" on the steps with data); every
decision and its reason is in data_review.json, and a
data_decisions.json next to the test case corrects decisions.

Later phases plug into the same registry:
    Phase 4 "identify"  test case / functionality identifier, before plan

Folders (under agent/, all overridable):
    input/test_cases/**.json                 tests (--tests-dir: any JSON test case in it or its
                                             sub-folders; or one --test-case)
    input/pages/<Page>/<n>.scan.json          scan library (--scans-dir)
    generated/<test>/                         interim files per test (--out)
    output/                                   where an earlier version published (--output-dir): its files stay

Scans of a test: <n>.scan.json next to its test case, else the scan
library (<n>.scan.json in it, or one sub-folder per page), else --scans
<files>; filtered to the pages the test names (step "page" fields,
matched to the recorder's page label). Order: number order in one
folder; across page sub-folders, pages in the order the steps name them,
or recording time (meta.scannedAt) when the steps name no page.

Model stages always run one at a time (the local model is unloaded per
run for reproducible answers; parallel calls would share its cache).

Interim outputs per test (generated/<test>/): the stage files above,
logs/<stage>.log, the run's results (its map's files.results),
run_report.json; generated/
run_summary.json for the batch.

Run results per step: Robot's result is read back onto the test steps
(the suite's .parts.json says which calls of the test body - inline
pre-actions, then the keyword - belong to each step): every step gets
"run" PASS / FAIL / WARN (a soft check that failed) / NOT RUN / NOT
BUILT (an added check left as a comment) in run_report.json, shown as a
column of the step table; the failure names its step ("failed at: step
9"), whether its keyword or a pre-action failed, and what the locate
stage said about that step. The run stage shows the test's result
("[run] ... FAIL at step 9 (...)"), parallel runs included; the batch
summary counts the steps per result (run_summary.json "run_steps").

A failed build (run_report.json "failure"): the stage, and the steps it
failed at - text, blocking or not, attempts, cause, where to fix it, the
model's rejected answers, whether the crawl has the step's page - or the
stage log's last lines when no step explains it. When the failure is a
step's (the plan's blocking steps, a step without an action word), the
steps before it are built as the test (a partial build: its objective
says so; "partial" in the report, run_report.partial.json its own); the
failed attempt's logs and model answers are kept in generated/<test>/failed/.

Discovery (--discover N, with --run live, one test at a time): where a
step of the run fails because its page or element was not in the crawl,
the page is captured as the test reached it (run_capture.py) and joins the
crawl as a page "captured-<test>-<step>"; the step's element is found
again on it and the test built again from Assign pages (run_repair.py),
else built again from Identify pages, at most N rounds; report "discovery"
lists each round, its failure category and why the rounds stopped (see
run_with_discovery). Every report names its failure's category
("failure_category", run_repair.classify).

Heal (RUN_HEAL, discovery runs): a step whose element does not show is
first healed while the test runs (run_heal.py: the page scanned, the
element found again as a discovery round finds it, the run goes on and
can pass; a Playwright test heals in its runtime by the same code, as its
framework map's "runtime" "heal" says). After the run the heals are written back (apply_heals): every heal
takes its new element at once, with no approval, and the test is built
again from Assign pages up to publish; only a test a person edited by hand
waits (report "heals", --approve-heals, or build with --discard-edits). What
a heal cannot fix fails as before and the discovery rounds go on.

Code (ARC-12): this file is the entry point - settings, the stage registry, run_test,
main - and the build's other code is in parts by what it does:
    build_common.py       files, hashes, stage commands and logs, the models asked in turn
    build_scans.py        a test's scans and the crawl's configs
    stage_reuse.py        when a stage's earlier result is reused (MODEL_STAGE_CODE)
    run_results.py        a run's results per step
    build_report.py       a build's report, failure and partial build
    stages_identify.py    expand, route, prune, merge
    stages_plan.py        plan, locate, pages; the elements a live run proved
    run_stage.py          the run stage (Robot, Playwright)
    stages_publish.py     generate, publish
    build_supervision.py  Claude's checks of a stage
    heal_writeback.py     heals written back after a run
    discovery_rounds.py   discovery rounds
    batch_runs.py         a batch of tests, parallel runs, the crawl

Exit code: 0 all passed, 2 a test failed, 1 a pipeline stage failed.

Usage:
    python agent\\src\\orchestrator.py                  every test in input/test_cases
    python agent\\src\\orchestrator.py --test-case agent\\input\\test_cases\\<test>\\test_case.json
        [--tests-dir ...] [--scans-dir ...] [--scans ...] [--out ...]
        [--output-dir ...] [--run dry|live|none] [--headed | --headless] [--run-timeout S]
        [--parallel N] [--overlap N] [--framework APP --framework-targets T] [--apps-dir DIR]
        [--fresh] [--discard-edits] [--reset-data]
        [--start-at expand|route|prune|merge|plan|locate|pages|generate|publish|run]
        [--stop-after <stage>]
        [--crawl-config agent\\crawl_configs\\<app>.json [--crawl-site] [--crawl-out ...]]
"""

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import concrete_steps
import dom_pruner
import failure_type
import model_backend
import framework_data
import framework_index
import framework_publisher
import model_usage
import plain_log
import playwright_capture
import plugin_robot
import playwright_runner
import run_heal
import run_repair
import second_pass
import secret_values
import state_home
import step_reading
import supervisor
import type_corrections  # noqa: F401  (stages_identify's: the entry point has its parts' names)
import locator_agent
from locator_agent import OBSERVING_ACTIONS, classify_action
from test_case_format import (TEST_CASE_NAME, find_test_cases, is_test_case, normalize_test_case,  # noqa: F401
                              steps_without_action, test_name)
from crawl_scans import (
    CAPTURED_PREFIX,
    captured_popups, save_captured,
    UserTypeQuestion, crawl_identities, crawl_roots, crawled_without_user_type, is_crawl_output, page_types,
    login_of, popup_controls, select_for_test, test_identity,
)
from publish_paths import default_output, test_file
from robot_check import check_suite
from qe_common import OVERRIDES_ENV, POPUPS_FILE, overrides_for, framework_dir
import workspace
from workspace import crawl_configs_dir
from test_data import (
    CORRECTIONS_FILE,
    REVIEW_FILE,
    app_data_kinds,
    apply_to_test_case,
    load_config as load_data_config,
    load_corrections,
    review as data_review,
    settle as settle_data,
    text_decisions,
    unmarked_test_case,
)


CODE_DIR = Path(__file__).resolve().parent       # agent/src: the stage scripts
AGENT_DIR = CODE_DIR.parent                       # agent: the code and the shared crawl defaults

# Folder layout (all under the workspace, agent/ by default; the folders are found when used, workspace.py):
#   input/test_cases/<test>/test_case.json   the tests
#   input/pages/<Page>/<n>.scan.json          recorder scans, one folder per page
#   generated/<test>/                         interim files of each test's run
#   output/                                   final Robot files

SCAN_PATTERN = re.compile(r"^(\d+)\.scan\.json$", flags=re.IGNORECASE)

ROUTE_ELEMENTS_FILE = "route_elements.json"    # {step: element label} of the crawl route (names by code)
ROUTE_PAGES_FILE = "route_pages.json"    # {step: page label} of the crawl route (application index phase 3)
PAGE_TYPES_FILE = "page_types.json"      # a crawl run: {page label: page type name} (crawl_scans.page_types)
ROUTE_FILE = "route.json"                # the route stage's result: read by the later stages and by a run job
CHECKS_FILE = "test_case.checks.json"    # the expand stage's: the test case with its expected results as checks
CONCRETE_TEST_CASE = "test_case.concrete.json"   # the test with its abstract steps made concrete (concrete_steps.py)
CONCRETE_INFO = "concrete_build.json"            # what was converted, and the abstract steps still to decide
CONCRETE_TIMEOUT = 1200                          # s: Claude's two calls of a conversion
CAPTURE_DIR = "captures"                         # <out>/captures/: discovery runs' captures (run: the last run's)

# Live runs: a visible browser (--headed) or not (--headless); without
# either, the BROWSER_ENV environment variable decides ("headed" /
# "headless"), else headless. A run longer than --run-timeout (default
# RUN_TIMEOUT_S per test) is stopped, browser and all: the test's result
# is TIMEOUT and the batch goes on.
# Batch runs with --overlap N: up to N tests at once, so one test's route
# and preparation stages run while another's model stages do. What must
# stay one at a time has a lock: the model stages (one model, repeatable
# answers), the route through a crawl (its caches), publishing (it
# rebuilds the shared output) and the Robot run (one browser).
# These locks are process-wide on purpose (ARC-61): what they guard - the model, the crawl's caches in this process,
# the output folder, the browser - is shared by every build and batch in the process, so a lock held by one batch
# object would not stop a second batch of the same process from using the same thing. (The orchestrator runs one
# batch per process; the portal starts a process per job.)
MODEL_LOCK, ROUTE_LOCK, PUBLISH_LOCK, RUN_LOCK = (threading.Lock() for _ in range(4))
STAGE_LOCKS = {"plan": MODEL_LOCK, "locate": MODEL_LOCK, "publish": PUBLISH_LOCK, "run": RUN_LOCK}

BROWSER_ENV = "QE_BROWSER"
RUN_TIMEOUT_S = 900
# A model stage (plan, locate) running longer is stopped: the build fails there, with the stage named, instead of
# waiting for every call's own time limit times its tries - a hung model (0: no limit).
MODEL_STAGE_TIMEOUT_S = 2700
RUN_TIMEOUT = "TIMEOUT"

# Identify pages: a step in no state the route reaches is placed by a model's pick among the crawled
# states showing it (gap_chooser). Off here: a command-line build or a test calls no model for it.
GAP_PAGES = False

# Discovery runs heal a step whose element does not show while the test runs (run_heal.py: the locator's
# model and Claude may be asked). Off here: a command-line build or a test calls no model for it.
RUN_HEAL = False
# Discovery rounds run the test again from its first step: a step that does what the application's
# deny_actions name (send, delete ...) that already ran stops further rounds. --discover-allow-denied
# (the Run form's option) turns that check off for the run, for a test system where repeating is harmless.
DISCOVER_DENY = True
HEAL_REVIEW_DIR = "heal-review"                  # <out>/captures/heal-review/<label>: heals waiting for a person

_SET = overrides_for("orchestrator.py", {"MODEL_STAGE_TIMEOUT_S": MODEL_STAGE_TIMEOUT_S,
    "RUN_TIMEOUT_S": RUN_TIMEOUT_S, "GAP_PAGES": GAP_PAGES, "RUN_HEAL": RUN_HEAL,
    "DISCOVER_DENY": DISCOVER_DENY})
MODEL_STAGE_TIMEOUT_S = _SET["MODEL_STAGE_TIMEOUT_S"]
RUN_TIMEOUT_S = _SET["RUN_TIMEOUT_S"]
GAP_PAGES = _SET["GAP_PAGES"]
RUN_HEAL = _SET["RUN_HEAL"]
DISCOVER_DENY = _SET["DISCOVER_DENY"]


LOCATED_STATUSES = ("MATCH", "NOT_REQUIRED", "PAGE_TEXT", "PAGE_STATE")


import build_common  # noqa: E402
import build_scans  # noqa: E402
import stage_reuse  # noqa: E402
import run_results  # noqa: E402
import build_report  # noqa: E402
import stages_identify  # noqa: E402
import stages_plan  # noqa: E402
import framework_words  # noqa: E402
import run_stage  # noqa: E402
import stages_publish  # noqa: E402
import build_supervision  # noqa: E402
import heal_writeback  # noqa: E402
import discovery_rounds  # noqa: E402
import batch_runs  # noqa: E402
# explicit imports (ARC-61): the names the part modules used to hand over through `import *`
# stay available as orchestrator.X for callers and tests that use them.
import action_map  # noqa: E402,F401
import argparse  # noqa: E402,F401
import ast  # noqa: E402,F401
import concrete_steps  # noqa: E402,F401
import contextlib  # noqa: E402,F401
import dom_pruner  # noqa: E402,F401
import environment_values  # noqa: E402,F401
import failure_type  # noqa: E402,F401
import framework_data  # noqa: E402,F401
import framework_index  # noqa: E402,F401
import framework_publisher  # noqa: E402,F401
import hashlib  # noqa: E402,F401
import json  # noqa: E402,F401
import learning_store  # noqa: E402,F401
import locator_agent  # noqa: E402,F401
import model_backend  # noqa: E402,F401
import model_usage  # noqa: E402,F401
import os  # noqa: E402,F401
import plain_log  # noqa: E402,F401
import playwright_capture  # noqa: E402,F401
import playwright_runner  # noqa: E402,F401
import plugin_robot  # noqa: E402,F401
import prompts  # noqa: E402,F401
import python_choice  # noqa: E402,F401
import re  # noqa: E402,F401
import selfheal_loading  # noqa: E402,F401
import run_heal  # noqa: E402,F401
import run_outcome  # noqa: E402,F401
import run_repair  # noqa: E402,F401
import script_language  # noqa: E402,F401
import secret_values  # noqa: E402,F401
import shutil  # noqa: E402,F401
import step_reuse  # noqa: E402,F401
import subprocess  # noqa: E402,F401
import supervisor  # noqa: E402,F401
import sys  # noqa: E402,F401
import threading  # noqa: E402,F401
import time  # noqa: E402,F401
from pathlib import Path  # noqa: E402,F401
from concurrent.futures.thread import ThreadPoolExecutor  # noqa: E402,F401
from build_common import (  # noqa: E402,F401
    StageError, BuildSettings, build_settings, load, save, file_hash, agent, log_lines, child_env, KILL_GRACE_SECONDS, kill_tree, new_group_kwargs,
    run_process, run_logged, usage_env, model_stage, run_command, clean_log, reset_log, ask_models, usage_logged,
    learning_app, MODEL_USAGE_FILE, SHOWN_LOG_FILE, CLAUDE_USAGE_FILE, CLAUDE_USAGE_DIR, CODE_PARTS, code_parts,
    learning_scope, LEARNING_SCOPE, REPORT_FILE,
)
from build_scans import (  # noqa: E402,F401
    crawl_roots, load, save, find_scans, page_part, scan_page, scan_time, find_library_scans, select_scans,
    crawl_page_label, stamp_page, app_configs, deny_phrases, never_repeat_phrases, add_closest_states,
    pruned_file, page_folder_label, OTHER_RECORDINGS_PER_PAGE, OTHER_RECORDINGS_PER_TYPE, CAPTURED_SCAN, CAPTURED_INFO,
    other_recordings,
)
from stage_reuse import (  # noqa: E402,F401
    file_hash, load, save, built_from, record_built_from, MODEL_STAGE_CODE, STEP_READING_CODE,
    FINDING_CODE_KEY, PROMPT_MODEL_KEY, PLAN_PROMPTS, LOCATE_PROMPTS, prompt_model_input,
    prompt_model_changes, PLAN_USES_PART_OF, INPUT_NAMES, settings_input, code_hashes, step_reading_hashes,
    plan_code_hashes, used_definitions, used_code_hash, plan_settings_input, changed_inputs, reused,
    mapping_hash, plan_view_hash, MODEL_STAGE_ROOTS, MODEL_STAGE_DATA, MODEL_STAGE_TABLES, PLAN_CODE, import_closure,
)
from run_results import (  # noqa: E402,F401
    load, RUN_ENTRY, OLD_RUN_ENTRY, run_entry, run_warnings, RUN_PASS, RUN_FAIL, RUN_WARN, RUN_NOT_RUN,
    RUN_NOT_BUILT, call_result, STEP_COMMENT, ROBOT_BLOCKS, body_labels, part_label, step_calls,
    step_results, assigned_value, timeout_report, robot_report, add_run_results, suite_failure,
)
from build_report import (  # noqa: E402,F401
    CLAUDE_USAGE_DIR, CLAUDE_USAGE_FILE, load, save, run_entry, RUN_ENTRY, failure_type_of,
    print_plain_stage, FAILED_DIR, PARTIAL_TEST_CASE, PARTIAL_REPORT, FAILED_FILES, MAX_STEP_ERRORS,
    save_claude_usage, first_number, log_tail, failure_report, moved, keep_failed_attempt, published_runs,
    build_partial, add_step_summary, add_build_notes, print_test_summary, test_status, RUN_FRAMEWORK,
    published_states, unapplied_fixes, step_fixes, proposed_of, add_proposed_elements,
)
from stages_identify import (  # noqa: E402,F401
    captured_popups, UserTypeQuestion, crawl_identities, crawl_roots, crawled_without_user_type,
    is_crawl_output, page_types, login_of, popup_controls, select_for_test, test_identity,
    apply_to_test_case, data_review, settle_data, text_decisions, unmarked_test_case, MODEL_USAGE_FILE,
    StageError, agent, ask_models, file_hash, load, log_lines, reset_log, run_command, run_process, save,
    add_closest_states, app_configs, crawl_page_label, other_recordings, pruned_file, scan_time, select_scans,
    stamp_page, built_from, record_built_from, reused, settings_input, ROUTE_CODE, ROUTE_SETTINGS, CRAWL_FILES,
    crawl_fingerprint, stable, route_test_case, route_inputs, stage_route, GAP_ACTIVITY, GAP_SCHEMA,
    element_checker, gap_chooser, route_outputs_exist, login_of_identity, crawl_route, scans_route,
    save_data_copy, data_summary, ROUTE_REPORT_FIELDS, apply_route, saved_route, stage_prune, stage_merge,
    convert_abstract_steps, stage_expand, rule_decisions, GO_BACK_WORDS, goes_back, bind_crawled_elements,
    pipeline_test_case, locate_test_case,
    with_kept_pages, learn_varying,
)
from stages_plan import (  # noqa: E402,F401
    StageError, agent, file_hash, load, log_lines, model_stage, reset_log, run_command, save,
    MODEL_STAGE_CODE, FINDING_CODE_KEY, LOCATE_PROMPTS, PLAN_PROMPTS, PROMPT_MODEL_KEY, code_hashes,
    mapping_hash, plan_code_hashes, plan_settings_input, plan_view_hash, prompt_model_changes,
    prompt_model_input, record_built_from, reused, settings_input, step_reading_hashes, RUN_PASS, run_entry,
    locate_test_case, pipeline_test_case, learned_input, stage_plan, PLAN_KEEP_FILE, KEEP_PLAN_INPUTS,
    plan_step_views, kept_steps, keep_answer, keep_plan, reuse_published, stage_locate, PROOF_RUN,
    CORRECTING_REPAIRS, SUPERVISOR_CHOICE, record_proof, live_proof, corrected_after, keep_proven,
    withdraw_corrected, proven_for_search, stage_pages,
    proven_kept, points_back, pointed_back,
)
from run_stage import (  # noqa: E402,F401
    check_suite, framework_dir, StageError, load, reset_log, run_command, save, usage_logged, app_configs,
    deny_phrases, RUN_FAIL, robot_report, run_warnings, timeout_report, RUN_ENTRY,
    capture_config, script_target, playwright_target, playwright_spec, script_app_root, reuse_source,
    build_target, framework_chosen, build_files, engine_test, engine_robot_root, stage_run_playwright,
    refuse_unfit_script, PYTHON_LOAD_ONLY,
    PYTHON_RESULT, script_heal_env, heal_usage, script_heals, stage_run_python, python_steps, python_report,
    PYTHON_STEPS_FILE, STEP_RESULTS_ENV, stage_run, stage_run_robot, RUNNERS, browser_variables,
    SELFHEAL_ENV, SELFHEAL_OUTPUT_ENV, SELFHEAL_STATE_DIR, SELFHEAL_STATE_ENV, selfheal_listener, selfheal_on, PYTHON_SELFHEAL,
    script_selfheal, selfheal_summary, run_timeout, PROJECT_PYTHON_ENV, VENV_FOLDERS,
    project_python, selfheal_importable, selfheal_unusable, SELFHEAL_PROBES,
)
from stages_publish import (  # noqa: E402,F401
    StageError, agent, load, log_lines, reset_log, run_command, pipeline_test_case, build_target,
    stage_generate, build_targets, suite_writers, check_templates, stage_publish,
    framework_language, OLD_ROUTE_STATE, OLD_ROUTE_NOTED, old_route_note,
    apps_folder, published_root, written_files,
)
from build_supervision import (  # noqa: E402,F401
    agent, load, run_process, save, usage_env, RUN_FAIL, RUN_PASS, run_entry, apply_route, PROOF_RUN,
    SUPERVISOR_LOG, supervise, verify_learned, supervision_lines, record_unapplied, UNSETTLED,
)
from heal_writeback import (  # noqa: E402,F401
    save_captured, load, save, RUN_PASS, run_entry, RUN_ENTRY, write_heal, apply_heals,
    heals_written, approve_heals, HAND_EDITED_WHY, APPROVED_KEPT, hand_edited, framework_targets, step_held,
    captured_key, captured_scan,
)
from discovery_rounds import (  # noqa: E402,F401
    classify_action, save_captured, is_crawl_output, ask_models, load, save, usage_logged, deny_phrases,
    never_repeat_phrases, RUN_PASS, run_entry, RUN_ENTRY, heals_written, DISCOVERY_KINDS, TRIAGE_KINDS,
    DISCOVERY_SCHEMA, DISCOVERY_ACTIVITY, CHECK_STEP_ACTIONS, failure_kind, CLOSE_SCHEMA, close_control,
    step_texts, placed_before, discovery_round, round_decision, PAGE_DEPENDENT_VERDICT, state_inherited,
    repair_round, unbuilt_round, built_not_run, published_fixes, run_with_discovery, shows_only_the_label,
    VALUE_CHECK_FAILED,
    in_dialog, CLOSE_CONTROLS, POPUP_WORDS, is_button, language_list, split_place, tokenize_text, value_words, captured_key, captured_scan, SUBMITTING_ACTIONS, sends, CONFIRMATION_WORDS, confirms, changing_step, rerun_change, capture_shows_step,
)
from batch_runs import (  # noqa: E402,F401
    is_crawl_output, agent, child_env, load, run_process, save, find_library_scans, find_scans,
    add_run_results, robot_report, timeout_report, run_entry, RUN_ENTRY, test_status, browser_variables,
    engine_robot_root, run_timeout, run_with_discovery, scan_source_for, run_batch, crashed_report,
    ThreadPrefixedOutput, parallel_run, run_in_parallel, summary_entry, run_crawl,
)


# ============================================================
# Stages
# ============================================================
#
# Each stage: function(context); context holds the test, its scans,
# paths, arguments and report. A later phase's stage (Phase 3 "crawl",
# Phase 4 "identify") is one more function in STAGES at its position.

class QuotaStop(Exception):
    """The platform says this build's project is past its monthly model limit (GAP-68): the build stops."""


def quota_stop_reason():
    """The platform's reason (QE_QUOTA_FILE: it holds one while the project is past its monthly limit), or None.
    Read at each stage boundary, so a stage that has begun is finished first."""
    name = os.environ.get("QE_QUOTA_FILE")
    try:
        text = Path(name).read_text(encoding="utf-8").strip() if name else ""
    except OSError:
        return None
    return text or None


def run_stages(context, todo):
    """
    The stages in todo, each followed by its supervisor check; a check's
    fix of an earlier stage runs the build again from that stage, at most
    supervisor.MAX_FIX_ROUNDS times (in a run job too: its earlier stages'
    outputs are the last build's).
    """

    index, rounds = 0, 0
    todo = list(todo)

    while index < len(STAGES):
        name, stage = STAGES[index]

        if name not in todo:
            index += 1
            continue

        with STAGE_LOCKS.get(name) or nullcontext():
            stage(context)

        back = supervise(context, name)
        again = back in STAGE_NAMES and STAGE_NAMES.index(back) <= index

        if again and rounds >= supervisor.MAX_FIX_ROUNDS:
            again = False
            warning = (f"{name}: a fix needs the build to run again from {back}, but the "
                       f"{supervisor.MAX_FIX_ROUNDS} fix round(s) are used")
            context["report"]["supervisor"]["warnings"].append(warning)
            record_unapplied(context["report"], name, f"not in the code: the {supervisor.MAX_FIX_ROUNDS} fix round(s) "
                                                      f"are used, the build did not run again from {back}")
            print(f"  [supervise] WARNING {warning}")

        print_plain_stage(context, name)

        reason = quota_stop_reason()
        if reason and index + 1 < len(STAGES) and any(later in todo for later in STAGE_NAMES[index + 1:]):
            context["report"]["quota_stop"] = {"after": name, "reason": reason}
            raise QuotaStop(f"stopped after {STAGE_TITLES.get(name, name)}: {reason}")

        if again:
            rounds += 1
            # A run job (start at run): the stages from the fixed one on run too.
            todo += [later for later in STAGE_NAMES[STAGE_NAMES.index(back):index + 1] if later not in todo]
            context["report"]["supervisor"]["rounds"] = rounds
            print(f"  [supervise] fix round {rounds} of {supervisor.MAX_FIX_ROUNDS}: running again from {back}")
            index = STAGE_NAMES.index(back)
            continue

        index += 1


STAGES = (
    ("expand", stage_expand),
    ("route", stage_route),
    ("prune", stage_prune),
    ("merge", stage_merge),
    ("plan", stage_plan),
    ("locate", stage_locate),
    ("pages", stage_pages),
    ("generate", stage_generate),
    ("publish", stage_publish),
    ("run", stage_run),
)

STAGE_NAMES = tuple(name for name, _ in STAGES)

# What each stage does, for a person (logs, the platform); the names above stay the stages' ids.
STAGE_TITLES = {
    "expand": "Enrich test cases", "plan": "Plan steps", "route": "Identify pages",
    "prune": "Clean the states", "merge": "Build element pool", "locate": "Find elements", "pages": "Assign pages",
    "generate": "Write code", "publish": "Publish", "run": "Run test",
}
# The build's steps as a person sees them: a step may run several of the stages above in
# turn (each keeps its id, log and cache, and a restart point: a fix or a person's element
# choice builds again from Find elements without placing the steps or mapping them again).
# Identify pages and elements comes first so Plan steps reads the data the crawl settled.
# Assign pages is the page-object (POM) layout of the keywords: another layout would put its
# own stage there.
STAGE_GROUPS = (
    ("expand", "Enrich Test Cases", ("expand",)),
    ("route", "Identify pages and elements", ("route", "prune", "merge")),
    ("plan", "Plan steps, elements and pages", ("plan", "locate", "pages")),
    ("generate", "Write code", ("generate",)),
    ("publish", "Publish", ("publish",)),
    ("run", "Run test", ("run",)),
)


# ============================================================
# One test
# ============================================================

def run_test(test_case_file, out, scan_source, args, origin=None, report_name=REPORT_FILE):
    """
    Runs the pipeline for one test. Returns its report.

    A failure that belongs to a step (the plan's blocking steps, a step
    without an action word) gets report "failure" (failure_report) and
    the script of the steps before it (build_partial). origin: the
    user's test case file when test_case_file is that partial copy (its
    corrections and scans are the user's test's).
    """

    test_case_file = Path(test_case_file)
    source = Path(origin) if origin else test_case_file
    out.mkdir(parents=True, exist_ok=True)
    logs = out / "logs"
    logs.mkdir(exist_ok=True)

    if not origin:
        # An earlier build's failed attempt and partial copy are not this build's.
        shutil.rmtree(out / FAILED_DIR, ignore_errors=True)
        (out / PARTIAL_TEST_CASE).unlink(missing_ok=True)
        (out / PARTIAL_REPORT).unlink(missing_ok=True)

    report = {
        "test_case": str(test_case_file),
        "out": str(out),
        "start_at": args.start_at,
        "run": args.run,
        "stages": {},
    }

    started = time.time()
    # This build's model calls in the test's usage log, which keeps earlier builds' too.
    build = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{threading.get_ident()}"
    raw_test_case, test_case, no_action = None, None, []

    try:
        if not test_case_file.exists():
            raise StageError(f"test case not found: {test_case_file}")

        raw_test_case = load(test_case_file)
        candidates, library = scan_source(source)
        if not origin:
            # Abstract steps ("Log in") made concrete in a copy, which the build reads (Enrich test cases).
            converted = convert_abstract_steps(test_case_file, out, logs, library, build, report)
            if converted is not None:
                test_case_file, raw_test_case = converted
        # Steps as plain sentences: each step's action from its words (test_case_format.py).
        test_case = normalize_test_case(raw_test_case)
        undecided = (report.get("conversion") or {}).get("undecided") or []
        if undecided:
            report["stages"]["expand"] = {"status": "FAILED", "seconds": report["conversion"]["seconds"],
                                          "log": str(logs / "concrete.log")}
            # Claude's outcome "needs_data" is the test data's to give (failure category 3), else the step's (2).
            no_action = [{
                "step": item["at"],
                **({"fix_in": "test data", "needs_data": True} if item.get("outcome") == "needs_data"
                   else {"fix_in": "test case"}),
                "cause": f"abstract step {item['step']} of the test case ({item['why']}): "
                         + (f"Claude asks: {item['question']}" if item.get("question")
                            else "its proposal failed a check: " + "; ".join(item.get("problems") or [])),
                "suggestion": "decide it in Test cases > Make concrete",
            } for item in undecided]
            raise StageError("abstract steps need a person's decision: "
                             + ", ".join(str(item["step"]) for item in undecided)
                             + f" (Test cases > Make concrete; proposals in {report['conversion']['proposals']})")
        no_action = [s["step"] for s in test_case.get("steps") or [] if not s.get("action")]
        if no_action:
            raise StageError("test case: " + "; ".join(steps_without_action(test_case)))
        data_config = load_data_config(None, app_data_kinds(test_case, crawl_configs_dir(__file__)))
        # How each step is read, once (step_reading.py): a typing step that
        # describes its value ("Type the email ...") or a step done outside
        # the browser stops the build there - every such step asked about
        # together; the steps before the first are built.
        readings = step_reading.read_test_case(test_case, data_config)
        step_reading.save_reading(out, readings)
        report["readiness"] = {"summary": step_reading.summary(readings),
                               "questions": step_reading.questions(readings)}
        stopping = [r for r in readings if r["status"] in step_reading.STOPPING]
        if stopping:
            report["stages"]["expand"] = {"status": "FAILED", "seconds": 0}
            no_action = [{
                "step": r["step"], "needs_data": True,
                "fix_in": "test data" if r["status"] == step_reading.NEEDS_DATA else "test case",
                "cause": r["reason"],
                "suggestion": next(q["question"] for q in report["readiness"]["questions"] if q["step"] == r["step"]),
            } for r in stopping]
            raise StageError("test case: steps a person must answer first - " + "; ".join(
                f"step {r['step']}: {r['reason']}" for r in stopping))
        corrections_file = source.parent / CORRECTIONS_FILE
        corrections = load_corrections(corrections_file)

        paths = {
            "checks": out / CHECKS_FILE,
            "route": out / ROUTE_FILE,
            "pruned": [],
            "merged": out / "merged_elements.json",
            "expanded": out / "test_case.expanded.json",
            "bound": out / "test_case.bound.json",
            "plan": out / "capability_plan.json",
            "step_plan": out / "step_plan.json",
            # The build's suite (its test model's files are named from it) and the run's results, where the build's
            # framework map puts them (files.suite, files.results).
            "suite": out / build_files(args)["suite"].format(suite=args.suite),
            "data": out / f"{args.suite}.json",
            "results": out / build_files(args)["results"],
            "final_suite": test_file(args.output_dir, out.name),
        }
        framework_index.use(*reuse_source(args))
        if getattr(args, "framework", None):
            # The test the publish engine wrote into the framework's application: the one a run runs.
            paths["final_suite"] = engine_test({"args": args, "out": out})
        report["outputs"] = {k: str(v) for k, v in paths.items() if k != "pruned"}

        print(f"  Test  : {test_case_file}")
        print(f"  Output: {out}")
        if not origin:
            print(f"{plain_log.PLAIN}{'Running' if args.start_at == 'run' else 'Building'} {test_name(source)}")

        last = STAGE_NAMES.index(args.stop_after) if getattr(args, "stop_after", None) else len(STAGE_NAMES) - 1
        todo = STAGE_NAMES[STAGE_NAMES.index(args.start_at):last + 1]

        context = {
            "build": build,
            "args": args,
            "discovering": bool(getattr(args, "discovering", False)),
            "test_case_file": test_case_file,
            "test_case": test_case,
            # The test case the pipeline reads: data values marked (test_data.py), made by the route.
            "data_test_case": out / "test_case.data.json",
            "candidates": candidates,
            "library": library,
            "data_config": data_config,
            "corrections": corrections,
            "corrections_file": corrections_file,
            "out": out,
            "logs": logs,
            "scans": [],
            "paths": paths,
            "report": report,
            "todo": todo,
        }
        # The application and project the build learns in, kept once for a later undo of its fixes (NEW-322).
        report[LEARNING_SCOPE] = learning_scope(context)

        if "route" not in todo:
            saved_route(context)

        run_stages(context, todo)

        add_step_summary(report, paths["step_plan"], Path(paths["suite"]).with_suffix(".parts.json"))
        add_build_notes(report, Path(paths["suite"]).with_suffix(".parts.json"))
        add_run_results(report)
        # NEW-247: accepted only after two passes, the second a later run (second_pass.py)
        second_pass.record_pass(report, out / CAPTURE_DIR)

        record_proof(out, report, started)
        verify_learned(out, report, build, args.suite, published=published_root(args), app=learning_app(context))

    except StageError as error:
        report["error"] = str(error)
        report["failure"] = failure_report(report, test_case, str(error), no_action)

        if not origin and raw_test_case is not None and test_case is not None:
            build_partial(source, out, scan_source, args, report, raw_test_case, test_case)

    except QuotaStop as error:      # the monthly limit (GAP-68): a clean stop with the reason in the log and report
        report["error"] = f"quota: {error}"
        print(f"  [quota] {error}")

    except Exception as error:      # any other error: the build fails with its report, and a batch goes on (BUG-12)
        import traceback
        report["error"] = f"unexpected error: {type(error).__name__}: {error}"
        report["traceback"] = traceback.format_exc().splitlines()[-12:]
        print(f"  ERROR {secret_values.redact_report(report['error'], raw_test_case)}")

    # The models' tokens in this build, per stage, purpose and backend (model_usage.py).
    report["model_usage"] = model_usage.summarize(logs / MODEL_USAGE_FILE, build)
    # The verified fixes this build's prompts were shown (learning_store.py): a build before this key says nothing.
    report["learning_shown"] = learning_store.shown_summary(logs / SHOWN_LOG_FILE, build)
    # Every Claude call of this build (plan-based usage): <out>/claude_usage.json.
    report["claude_usage"] = model_usage.claude_usage(logs / MODEL_USAGE_FILE, build)
    save_claude_usage(out, logs, build, "run" if args.start_at == "run" else "build", report["claude_usage"])
    report["seconds"] = round(time.time() - started, 1)
    # Why it failed, as one of the categories (run_repair.py; a discovery round's is decided further).
    report["failure_category"] = run_repair.classify(report)
    report["failure_type"] = failure_type_of(report, out)
    # What to do next - Rebuild, Rerun, Find and fix - with its reason (NEW-124: run_outcomes.json).
    report["next_action"] = run_outcome.next_action(report, out, source)
    failure_type.follow(report)     # NEW-129: the stored next step is the next action's
    # Written and printed without secrets: an error, a traceback or a failure's cause can quote a typed value.
    report = secret_values.redact_report(report, raw_test_case)
    save(out / report_name, report)
    print_test_summary(report)

    if not origin:          # a partial build's own summary is inside its test's
        for line in plain_log.test_lines(report, STAGE_TITLES, test_name(source)):
            print(line)

    return report


# ============================================================
# Entry
# ============================================================

# test_name, is_test_case, find_test_cases: test_case_format's (the portal lists tests without the pipeline)


def main(argv=None):

    # agent/.env: secrets for the crawl and the live run (the stages inherit them).
    from qe_common import load_env_file
    load_env_file()

    # A console or redirected output in a code page without a character of
    # a page's text (a failure message with an icon): shown as "?", the run
    # goes on (it stopped a batch after its first test).
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    selfheal_loading.require()                  # NEW-83: self-healing is required; say so plainly, never crash on it
    parser = argparse.ArgumentParser(description="Agentic QE orchestrator")
    parser.add_argument(
        "--test-case",
        help="one test case file (default: every test in --tests-dir)",
    )
    parser.add_argument(
        "--tests-dir", default=str(workspace.input_dir("test_cases", __file__)),
        help="batch: run every JSON test case in this folder and its sub-folders (any file name) "
             "(default: agent/input/test_cases)",
    )
    parser.add_argument(
        "--exclude", nargs="+", metavar="NAME",
        help="batch: leave these tests (by name, as the batch lists them) out of --tests-dir",
    )
    parser.add_argument("--scans", nargs="+", help="scans in page-state order")
    parser.add_argument(
        "--scans-dir", default=str(workspace.input_dir("pages", __file__)),
        help="scan library for tests without their own scans "
             "(<n>.scan.json, or <Page>/<n>.scan.json sub-folders; "
             "default: agent/input/pages)",
    )
    parser.add_argument(
        "--out",
        help="interim files folder (default: agent/generated/<test>; "
             "batch: agent/generated)",
    )
    parser.add_argument(
        "--output-dir", default=str(default_output()),
        help="final Robot files (default: the framework agent/framework.json names, in its publish layout; "
             "else agent/output: pages/, tests/, data/)",
    )
    parser.add_argument("--suite", default="generated_test", help="interim suite file name")
    parser.add_argument("--run", choices=("dry", "live", "none"), default="dry")
    browser = parser.add_mutually_exclusive_group()
    browser.add_argument("--headed", dest="browser", action="store_const", const="headed",
                         help=f"live run with a visible browser (default: {BROWSER_ENV} env variable, else headless)")
    browser.add_argument("--headless", dest="browser", action="store_const", const="headless",
                         help="live run without a visible browser")
    parser.add_argument(
        "--run-timeout", type=int, default=RUN_TIMEOUT_S, metavar="S",
        help=f"stop a test's run after S seconds, browser and all (result TIMEOUT; default {RUN_TIMEOUT_S}; 0: no limit)",
    )
    parser.add_argument(
        "--discover", type=int, default=0, metavar="N",
        help="live runs: capture the page where a step fails, add it to the crawl and build again, at most N rounds",
    )
    parser.add_argument(
        "--discover-allow-denied", action="store_true",
        help="discovery rounds: repeat the test even when a step that does what the crawl config's deny_actions name "
             "(send, delete ...) already ran",
    )
    parser.add_argument("--start-at", choices=STAGE_NAMES, default=STAGE_NAMES[0])
    parser.add_argument(
        "--framework", metavar="APP",
        help="the project's framework application: the tests are written into Apps/<APP>/ (framework_publisher.py); "
             "required with --framework-targets (no framework is a default)",
    )
    parser.add_argument(
        "--overlap", type=int, default=1, metavar="N",
        help="batch: up to N tests at once - routes and the stages without the model overlap; the model "
             "stages, publishing and the Robot runs stay one at a time (default 1)",
    )
    parser.add_argument(
        "--parallel", type=int, default=1, metavar="N",
        help="batch: run the generated tests together in N parallel browser processes (pabot)",
    )
    parser.add_argument(
        "--fresh", action="store_true",
        help="ask the model again even when the plan / locate inputs are unchanged",
    )
    parser.add_argument(
        "--framework-targets", metavar="T,...",
        help="the project's framework, required: robot, playwright-ts, playwright-js or playwright-py "
             "(framework_publisher.py --targets; written from the test model through its framework map)",
    )
    parser.add_argument(
        "--apps-dir", type=Path,
        help="--framework: the framework's Apps folder (default: agent/framework.json's framework, its Apps)",
    )
    parser.add_argument(
        "--discard-edits", action="store_true",
        help="publish the generated files only: edits made to the published files by hand are not kept",
    )
    parser.add_argument(
        "--reset-data", action="store_true",
        help="--framework: write the tests' data files again from their test cases (default: the testers' files "
             "are kept); the earlier files are moved to <framework>/.agent/removed",
    )
    parser.add_argument("--stop-after", choices=STAGE_NAMES, help="last stage to run (default: all)")
    parser.add_argument(
        "--approve-heals", metavar="LABELS",
        help="with --test-case: the heals that wait for a person (run_heal.py; only a test edited by hand waits), \"all\" "
             "or a comma list of step labels, written into the build and the test built again up to publish. A test "
             "still edited by hand keeps its file (the record says so, with the old and new locator): build with "
             "--discard-edits to replace it",
    )
    parser.add_argument(
        "--crawl-config",
        help="crawl first with crawler.py and this config, then use its scans "
             "as the scan library (--scans-dir)",
    )
    parser.add_argument("--crawl-site", action="store_true", help="crawl in site mode (config 'site')")
    parser.add_argument(
        "--crawl-out",
        help="crawler output folder (default: agent/output/crawl/<config name>)",
    )
    args = parser.parse_args(argv)

    # No default framework: a build with none chosen is refused before anything runs.
    chosen = framework_chosen(args)
    if chosen:
        parser.error(chosen)
    if args.framework_targets:
        # A framework no longer offered (withdrawn_frameworks.json) or unknown: said plainly before anything runs.
        problem = framework_publisher.script_language.not_offered(args.framework_targets.split(","),
                                                                  framework_publisher.TARGETS)
        if problem:
            parser.error(problem)
    if args.discover and (args.run != "live" or args.parallel > 1):
        parser.error("--discover needs --run live and one test at a time (no --parallel)")
    # The build's switches, read once here (GAP_PAGES, RUN_HEAL and DISCOVER_DENY are only their defaults).
    args.build_settings = build_settings(args)
    # The framework the tests are built in, for every stage's prompts (framework_words.py): its own words only.
    os.environ[framework_words.FRAMEWORK_ENV] = build_target(args)

    if args.crawl_config:
        args.scans_dir = str(run_crawl(args))   # its crawl output: scans chosen per test

    source = scan_source_for(args)

    print("Agentic QE orchestrator")
    print("=" * 60)
    print(f"Stages: {' -> '.join(STAGE_NAMES)}")
    print(f"        ({' -> '.join(STAGE_TITLES[name] for name in STAGE_NAMES)})")
    print(f"Start at: {args.start_at}   Run: {args.run}")

    if not args.test_case:
        return run_batch(args, source)

    print("-" * 60)
    test_case = Path(args.test_case)
    out = Path(args.out) if args.out else workspace.generated_dir(__file__) / test_name(test_case)
    if args.approve_heals:
        report = approve_heals(test_case, out, source, args, args.approve_heals)
        return 0 if report else 2
    report = run_with_discovery(test_case, out, source, args)
    status = test_status(report)

    return 1 if status == "ERROR" else 2 if status in ("FAIL", RUN_TIMEOUT) else 0


# ============================================================
# The parts (ARC-12)
# ============================================================
#
# The build's code is in modules by what it does (PARTS, listed in the docstring); this file is their entry
# point: the settings above (the platform's agent settings change them), the stages in order, run_test and
# main. Every name of a part is a name of this module too, so code and tests that use orchestrator.<name> keep
# working. A part reads the names of this file it needs (its _ENTRY_NAMES) as its own: wire_parts sets them.
# A name set here later - a test's mock.patch.object(orchestrator, ...), main's --discover-allow-denied - is
# set in every part holding the same object too (share), so a moved function sees it as it did when all of
# this was one file.

PARTS = (build_common, build_scans, stage_reuse, run_results, build_report, stages_identify, stages_plan,
    run_stage, stages_publish, build_supervision, heal_writeback, discovery_rounds, batch_runs)
_MISSING = object()


def share(name, value):
    """Sets this module's name, and the same name in each part that reads it from here or holds the same object."""

    namespace = globals()
    old = namespace.get(name, _MISSING)
    namespace[name] = value
    for part in PARTS:
        names = vars(part)
        if name in part._ENTRY_NAMES or (old is not _MISSING and names.get(name, _MISSING) is old):
            names[name] = value


def unshare(name):
    """Removes this module's name, and the same name from each part holding the same object."""

    namespace = globals()
    old = namespace.pop(name)
    for part in PARTS:
        names = vars(part)
        if names.get(name, _MISSING) is old:
            del names[name]


class EntryModule(types.ModuleType):
    """This module: a name set or removed on it is set or removed in the parts too (share, unshare)."""

    def __setattr__(self, name, value):
        if name.startswith("__") or vars(self) is not globals():
            super().__setattr__(name, value)
        else:
            share(name, value)

    def __delattr__(self, name):
        if name.startswith("__") or vars(self) is not globals():
            super().__delattr__(name)
        else:
            unshare(name)


def wire_parts():
    """Each part's _ENTRY_NAMES set from this module's names."""

    namespace = globals()
    for part in PARTS:
        for name in part._ENTRY_NAMES:
            vars(part)[name] = namespace[name]


wire_parts()
if vars(sys.modules.get(__name__, types)) is globals():
    # Imported (or run) under its own name. A copy loaded from its file by path (the platform's) is wired the
    # same; only names set on it later stay its own.
    sys.modules[__name__].__class__ = EntryModule


if __name__ == "__main__":
    sys.exit(main())
