"""The prompts sent to the model: filter, decide, choose and reveal."""

import json
import learning_store
import prompts
import framework_words
import untrusted_text
from locator_actions import NO_MATCH
from locator_evidence import (action_rules_for, build_element_evidence, build_step_evidence, to_json_lines,
                              values_rule_for)


# Rules + steps come first and are identical for every batch of a
# round, so Ollama can reuse the processed prefix across calls
# (within one run; see UNLOAD_EVERY_CALL).
FILTER_PROMPT = prompts.text("locator_filter")

DECIDE_PROMPT = prompts.text("locator_decide")


# Used when the model answered NO_MATCH although every candidate
# already passed the evidence gate (right kind, shows the value, names
# the target). The 3B model's veto proved unreliable there (e.g.
# "none show USD" for an element whose text is "USD"), so it is asked
# to choose; its objection is kept as model_doubt for review. The
# answer is constrained to the candidate keys by the JSON schema.
CHOOSE_PROMPT = prompts.text("locator_choose")


# Used only when ARIA state does not identify the control that
# revealed an element. Asks the actual question instead of reusing the
# step prompt (whose "matching the step's target" rule made the model
# reject every control whose label differs from the hidden element).
REVEAL_PROMPT = prompts.text("locator_reveal")


# ============================================================
# Loading
# ============================================================

def load_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


NL = chr(10)


def noted(prompt):
    """The prompt with the line that tells the model what is between the untrusted-data delimiters (SEC-79)."""
    return prompt + NL * 2 + untrusted_text.NOTE + NL


def data(label, text):
    return untrusted_text.wrap(label, text)


def build_filter_prompt(steps, batch, keep):
    return prompts.sent("locator_filter", noted(FILTER_PROMPT.format(
        framework=framework_words.words()["framework"],
        keep=keep,
        action_rules=action_rules_for(steps),
        values_rule=values_rule_for(
            steps,
            "For Select and Verify, prefer elements showing them.",
        ),
        steps=data("steps", to_json_lines(build_step_evidence(step) for step in steps)),
        elements=data("page elements", to_json_lines(build_element_evidence(e) for e in batch)),
    )))


def with_learned(prompt, step):
    """
    The prompt with the verified corrections of steps like this one
    before its STEP (learning_store.py: what this stage answered for
    them, and what held when the test ran). Unchanged when the store
    has none or learning is off.
    """

    block = learning_store.prompt_block("locate", [step])

    return prompt.replace("\nSTEP:", block + "\nSTEP:", 1) if block else prompt


def build_decide_prompt(step, candidates):
    return prompts.sent("locator_decide", with_learned(noted(DECIDE_PROMPT.format(
        framework=framework_words.words()["framework"],
        no_match=NO_MATCH,
        action_rules=action_rules_for([step]),
        values_rule=values_rule_for(
            [step],
            "The element must show them when the step selects or\n"
            "   verifies a value.",
        ),
        step=data("step", json.dumps(build_step_evidence(step), ensure_ascii=False)),
        elements=data("page elements", to_json_lines(build_element_evidence(e) for e in candidates)),
    )), step))


def build_choose_prompt(step, candidates):
    return prompts.sent("locator_choose", with_learned(noted(CHOOSE_PROMPT.format(
        framework=framework_words.words()["framework"],
        action_rules=action_rules_for([step]),
        values_rule=values_rule_for(
            [step],
            "The element must show them when the step selects or\n"
            "   verifies a value.",
        ),
        step=data("step", json.dumps(build_step_evidence(step), ensure_ascii=False)),
        elements=data("page elements", to_json_lines(build_element_evidence(e) for e in candidates)),
    )), step))


def choose_schema(candidates):
    return {
        "type": "object",
        "properties": {
            "selected_key": {
                "type": "string",
                "enum": [element["key"] for element in candidates],
            },
            "reason": {"type": "string"},
        },
        "required": ["selected_key", "reason"],
    }


def build_reveal_prompt(target, controls):
    return prompts.sent("locator_reveal", noted(REVEAL_PROMPT.format(
        no_match=NO_MATCH,
        target=data("target element", json.dumps(build_element_evidence(target), ensure_ascii=False)),
        controls=data("page controls", to_json_lines(build_element_evidence(e) for e in controls)),
    )))
