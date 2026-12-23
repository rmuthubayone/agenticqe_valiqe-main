"""
Robot Framework generator: a Robot build's own suite, written from the test's model.

The model is the model builder's (model_builder.py: the test in no framework's language); this module writes it as
one Robot Framework (Browser library) suite through the Robot plug-in (plugin_robot.suite_text) and the Robot
runtime keywords (robot_runtime.py). A build in another framework never runs or imports it: its files are written
from the same model by its own plug-in (framework_maps/<framework>.json, publish_engine.py).

Output:
    <output>.robot        suite: one keyword per task - steps that fill
                          one form, called once, holding their lines
                          (keyword_groups.py; its name from
                          group_names.json when the model named it) -
                          and one per capability the test calls itself
With --model the suite is written from that model (<suite>.parts.json, the generate stage of a Robot build, after
model_builder.py); without it the model is built first (model_builder.build_files: <output>.parts.json and
<output>.json), then its suite.

The names the model builder, the runtime scripts and the Robot runtime define are this module's too, for the
callers that read them here.

Usage:
    python agent\\src\\robot_generator.py --model generated\\<test>\\generated_test.parts.json
        [--output generated\\<test>\\generated_test.robot]
    python agent\\src\\robot_generator.py [--test-case ...] [--capability-plan ...]
        [--step-plan ...] [--elements ...] [--output generated\\generated_test.robot]
        [--group-names generated\\<test>\\group_names.json]
"""

import sys
from pathlib import Path

if __name__ == "__main__":
    # Run as a script, this module is also "robot_generator" for the callers that read its names.
    sys.modules.setdefault("robot_generator", sys.modules["__main__"])

import model_builder
import plugin_robot
import test_model
# explicit imports (ARC-61): the names these modules used to hand over through `import *`, read here by older callers
import argparse  # noqa: F401
import clash_words  # noqa: F401
import json  # noqa: F401
import re  # noqa: F401
import verify_checks  # noqa: F401
from pathlib import Path  # noqa: F401
from model_builder import (  # noqa: F401
    element_kind, GROUP_NAMES_FILE, clean_keyword_name, find_groups, group_name_by_code, group_signature,
    quoted_values, framed, get_dom_name, get_dom_role, chosen_selector, scoped_in, get_dom_text, load_json,
    SELECTOR_KIND_PRIORITY, normalize_text, selector_kind_rank, split_identifier, tokenize_text,
    URL_PATTERN, LOCATED, NO_ELEMENT,
    PAGE_TEXT, PAGE_STATE, UNPLACED_PAGE, ITEM_FIRST, DIALOG_SCOPE, in_popup, READ_ACTIONS, CHECKABLE_ROLES,
    READ_PREFIX, SUITE_VARIABLES, EVIDENCED_PRE_ACTIONS, variable_name, application_url, capability_pages,
    capability_arguments, step_arguments, ensure_action_types, Locators, get_dom_selector, usable_selectors,
    STRUCTURE_KINDS, VISIBLE_ONLY, only_visible, MAX_FALLBACKS, WEAKEST_FALLBACK_KIND, fallback_selectors,
    EXACT_ROLE_NAME, CONTAINS_ROLE_NAME, exact_role_name, contains_role_name, whole_name_twin,
    common_selectors, POSITION_KINDS, selector_shared, templated, split_unshared, shared_selector,
    LABELLED_VALUE, value_label, read_variable, name_key, PATTERN_SUFFIX, is_choice_box, value_template,
    row_template, row_parts, item_ops, data_template, built_with_evidence, step_title, keyword_names, ITEM,
    OPTION, PAGE_OPS, BROWSER_OPS, BROWSER_CHECK_OPS, CHECK_TYPES, page_state_ops, read_ops, armed_ops,
    drop_selector, pre_action_ops, pre_action_notes, filled_first, pattern_ops, LOWER, XPATH, xpath_literal,
    literal_value, STATE_OPS, CHECK_OPS_KINDS,
    check_ops, keyword_ops, task_ops, task_call_ops, build_model, build_files, read_inputs, arguments,
    report, main,
)
from runtime_scripts import (  # noqa: F401
    overrides_for, DEFAULT_TIMEOUT, DEFAULT_BROWSER_CHANNEL, SPOT_SCRIPT, COVER_CHECKS, COVER_PAUSE,
    SETTLE_QUIET_MS, SETTLE_NETWORK_MS, SETTLE_MAX_MS, TEST_COMMENTS, MARK_SCRIPT, settle_script,
    UNCOVER_SCRIPT,
)
from robot_runtime import (  # noqa: F401
    COVER_CHECKS, COVER_PAUSE, MARK_SCRIPT, SETTLE_MAX_MS, SETTLE_NETWORK_MS, SETTLE_QUIET_MS, SPOT_SCRIPT,
    UNCOVER_SCRIPT, settle_script, SOFT_CHECK, CLICK_KEYWORD, CHECK_KEYWORD, UNCHECK_KEYWORD,
    ELEMENT_KEYWORDS, OVERLAY_VARIABLE, SETTLE_KEYWORD, REVEAL_KEYWORD, REVEAL_WAIT, DATA_FOLDERS_VARIABLE,
    DATA_FILE_KEYWORD, UPLOAD_KEYWORD, CLICK_AS_USER, UPLOAD_FROM_DATA, calls_upload, shared_keywords,
    data_folders_variable, overlay_variable, PAGE_KEYWORDS, OPEN_BROWSER_SESSION, robot_path,
    robot_escape, comment, VALUE_ONLY, call_line,
)
from model_builder import name_key as robot_key  # noqa: F401  (Robot compares variable names this way)
from qe_common import POPUPS_FILE, load_json  # noqa: F401
from robot_runtime import REVEAL_KEYWORD


# ============================================================
# Robot lines of the model's ops (the Robot plug-in's)
# ============================================================

def robot_lines(ops, locators=None):
    """Ops as Robot lines (plugin_robot.py): the only writer of Robot lines; locators: the kinds of their elements."""

    kinds = {name: locators.kinds.get(selector) for selector, name in locators.by_selector.items()} if locators else {}
    return plugin_robot.emit_keyword([], ops, kinds)[0]


def page_state_lines(check, argument):
    """Robot lines of a page check (model_builder.page_state_ops, written by the Robot plug-in). argument: the
    keyword's argument as a Robot cell ("${url}"), "" for none."""

    return robot_lines(model_builder.page_state_ops(check, argument[2:-1] if argument else ""))


def read_lines(element, target, description=""):
    """Robot lines of a Read keyword (model_builder.read_ops, written by the Robot plug-in). target: the element's
    locator as a Robot cell ("${PRICE}")."""

    return robot_lines(model_builder.read_ops(element, test_model.loc(target[2:-1]), description))


def item_first(lines, pre_count, assignment):
    """
    The keyword's lines with the data value's locator (${item}) made
    before its pre-actions, which check that locator - the one clicked
    (Reveal For ... ${item}), not the recorded item's own.
    """

    reveal = f"    {REVEAL_KEYWORD}    "
    pre = [
        line.rsplit("    ", 1)[0] + "    ${item}" if line.startswith(reveal) else line
        for line in lines[:pre_count]
    ]
    assignment = assignment if isinstance(assignment, list) else [assignment]

    return (assignment if pre_count else []) + pre + lines[pre_count:] + ([] if pre_count else assignment)


def pattern_lines(template, arguments):
    """The line escaping the argument for a template that matches it inside a name (model_builder.pattern_ops)."""

    return robot_lines(model_builder.pattern_ops(template, arguments))


def keyword_body(action_type, steps, arguments, locators, pre_action_lines):
    """
    Robot lines of one capability keyword, from its located steps: its ops (model_builder.keyword_ops) written by
    the Robot plug-in. pre_action_lines: Robot lines put first. Returns (lines, notes).
    """

    ops, notes = model_builder.keyword_ops(action_type, steps, arguments, locators, [])
    return list(pre_action_lines) + robot_lines(ops, locators), notes


def pre_action_lines(step, elements_by_key, locators):
    """Robot lines of the step's pre-actions (model_builder.pre_action_ops, written by the Robot plug-in)."""

    return robot_lines(model_builder.pre_action_ops(step, elements_by_key, locators), locators)


def task_lines(task, bodies):
    """Robot lines of a task keyword holding its steps' ops (model_builder.task_ops, written by the Robot plug-in)."""

    params, ops = model_builder.task_ops(task, bodies)
    return plugin_robot.emit_keyword(params, ops, {})[0]


# ============================================================
# The suite
# ============================================================

def build_suite(test_case, capability_plan, step_plan, elements_data, data_file, group_names=None, robot_suite=True):
    """
    Returns (robot text, test data, notes, parts). parts: the test model (model_builder.build_model); the Robot text
    is the Robot plug-in's, written from it (plugin_robot.suite_text) - None with robot_suite=False.
    """

    data, notes, parts = model_builder.build_model(test_case, capability_plan, step_plan, elements_data, group_names)
    suite = plugin_robot.suite_text(parts, Path(data_file).name) if robot_suite else None
    return suite, data, notes, parts


def suite_from_model(model_file, output):
    """Writes the Robot suite of a test model file (<suite>.parts.json) at output; returns the suite's text."""

    model = load_json(model_file)
    model.pop("data", None)                 # the test data: <suite>.json, the suite's variable file
    suite = plugin_robot.suite_text(model, Path(output).with_suffix(".json").name)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(suite, encoding="utf-8")
    return suite


def main(argv=None):

    parser = model_builder.arguments("Robot Framework generator")
    parser.add_argument(
        "--model", type=Path,
        help="write the Robot suite from this test model (<suite>.parts.json, model_builder.py); without it the "
             "model is built first from the plans",
    )
    args = model_builder.read_arguments(parser, argv)

    if args.model:
        suite_from_model(args.model, args.output)
        print(f"Robot Framework Generator: {args.output} from {args.model}")
        return

    test_case, capability_plan, step_plan, elements, group_names = model_builder.read_inputs(args)
    _, notes, _ = model_builder.build_files(test_case, capability_plan, step_plan, elements, args.output,
                                            group_names)
    suite_from_model(args.output.with_suffix(".parts.json"), args.output)
    model_builder.report("Robot Framework Generator", step_plan, notes,
                         [("Suite", args.output), ("Data", args.output.with_suffix(".json")),
                          ("Parts", args.output.with_suffix(".parts.json"))])


if __name__ == "__main__":
    main()
