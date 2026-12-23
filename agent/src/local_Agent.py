import argparse
import requests
import json
import prompts
import re
from pathlib import Path

from workspace import interim_file

import framework_index
import framework_words
import learning_store
import model_backend
from name_words import with_word
import untrusted_text
from model_usage import record as record_model_usage

# Shared with the locator agent so both read the test case the same way
# (shared helpers live in qe_common.py).
from locator_actions import Lazy
from locator_agent import (
    ACTION_SYNONYMS,
    LOAD_WORDS,
    OBSERVING_ACTIONS,
    READ_ACTIONS,
    READ_WORDS,
    TARGET_NOISE_WORDS,
    UNKNOWN_ACTION,
    VISIBILITY_WORDS,
    build_step_contexts,
    step_target_words,
)
from qe_common import (
    STATEMENT_WORDS,
    overrides_for,
    language_words,
    meaningful_tokens,
    ollama_post,
    ollama_request,
    prompt_overflow,
    retry_options,
    split_identifier,
    tokenize_text,
)


OLLAMA_URL = model_backend.local_url()   # the local model's address and name: model_config.json (model_backend)
MODEL = model_backend.local_model()


# Same context as the locator agent (a different num_ctx makes Ollama
# reload the model). Ollama's default (2048) would silently cut a
# longer test case.
NUM_CTX = 8192
MIN_OUTPUT_TOKENS = 1024     # room the answer needs in the context

# A rejected answer (invalid JSON, failed validation, request error)
# is asked again. Temperature 0 always gives the same answer (the
# seed has no effect), so retries sample at RETRY_TEMPERATURE with a
# fixed seed per attempt: different answers, still reproducible.
MAX_ATTEMPTS = 3
RETRY_TEMPERATURE = 0.7

# The model maps at most this many steps per call: on a longer list a
# 3B model shifted its names by a step (14 steps, 2026-10-07). Each
# batch is asked, validated and retried on its own, with the keywords
# of the batches before it.
BATCH_STEPS = 6

# The model copies each step's text into its answer (step_text); an
# answer whose text is another step's, by at least this word overlap,
# is moved to that step (a shifted number).
MIN_STEP_TEXT_OVERLAP = 0.6
REQUEST_TIMEOUT = 600

# Actions whose value is part of the operation ("Press Enter"), not
# test data: not parameterized; the locator agent reads the key from
# the step text.
UNPARAMETERIZED_ACTIONS = {"PRESS"}

# Page (and component) of a capability not yet placed from the recorder
# scans (before the pages stage, or a step that was not located).
UNPLACED_PAGE = "Application"

# Sections whose heading names them as a part of the page: a dialog, a
# form, a section of the main content. A navigation menu's, header's or
# footer's heading is only one column of it (LANDMARK_COMPONENTS).
HEADED_SECTION_ROLES = {"dialog", "alertdialog", "form", "region", "group", "main", ""}

# Landmarks named by their role when they have no label of their own.
LANDMARK_COMPONENTS = {
    "navigation": "Navigation", "search": "Search", "banner": "Header",
    "contentinfo": "Footer", "complementary": "Sidebar",
}

# "Verify Currency(currency)" -> name "Verify Currency", argument "currency".
SIGNATURE_PATTERN = re.compile(r"^([^(]*?)\s*\((.*)\)\s*$")

# A web address in a step ("Open https://shop.example.com/") is where
# the step goes, not what a keyword name must repeat.
WEB_ADDRESS_PATTERN = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)

# Linking words skipped when an argument is named after the
# capability's object ("Type Into Search Box" -> search_box).
ARGUMENT_SKIP_WORDS = language_words("argument_skip")

# Verbs a verification may be written with; the keyword is named
# "Verify ..." ("Check" also means ticking a checkbox).
VERIFY_VERBS = language_words("verify_verbs")

# Names made by code (step_name): joining words between two target
# words are kept ("Keyword Or Item No"), within the prompt's 5 words.
JOINING_WORDS = language_words("joining")
MAX_CODE_NAME_WORDS = 5

# First words of every action word in the catalog ("click", "type",
# "select" ...): a Read keyword named with one of them was misnamed.
ACTION_VERBS = Lazy(lambda catalog: {word.split()[0] for word in catalog["synonyms"]})

# Steps sharing a capability must name the same target: at least this
# share of the smaller step's target words in common.
MIN_TARGET_OVERLAP = 0.5

# Shortest word compared by prefix ("display" ~ "displayed").
MIN_STEM_LENGTH = 4

# Placeholder words from the prompt's own examples. The model copies
# them as argument names; they say nothing about the value.
PLACEHOLDER_ARGUMENTS = {
    "argument", "data", "input", "thing", "value",
    "what_the_value_is",
}

# Values set in the QE platform (QE_AGENT_OVERRIDES), if any, replace
# the constants above; without it nothing changes.
_SET = overrides_for("local_Agent.py", {"MODEL": MODEL, "OLLAMA_URL": OLLAMA_URL, "NUM_CTX": NUM_CTX,
    "MIN_OUTPUT_TOKENS": MIN_OUTPUT_TOKENS, "REQUEST_TIMEOUT": REQUEST_TIMEOUT, "MAX_ATTEMPTS": MAX_ATTEMPTS,
    "RETRY_TEMPERATURE": RETRY_TEMPERATURE, "BATCH_STEPS": BATCH_STEPS,
    "MIN_STEP_TEXT_OVERLAP": MIN_STEP_TEXT_OVERLAP, "MIN_TARGET_OVERLAP": MIN_TARGET_OVERLAP,
    "MAX_CODE_NAME_WORDS": MAX_CODE_NAME_WORDS, "MIN_STEM_LENGTH": MIN_STEM_LENGTH,
    "UNPLACED_PAGE": UNPLACED_PAGE})
MODEL = _SET["MODEL"]
OLLAMA_URL = _SET["OLLAMA_URL"]
NUM_CTX = _SET["NUM_CTX"]
MIN_OUTPUT_TOKENS = _SET["MIN_OUTPUT_TOKENS"]
REQUEST_TIMEOUT = _SET["REQUEST_TIMEOUT"]
MAX_ATTEMPTS = _SET["MAX_ATTEMPTS"]
RETRY_TEMPERATURE = _SET["RETRY_TEMPERATURE"]
BATCH_STEPS = _SET["BATCH_STEPS"]
MIN_STEP_TEXT_OVERLAP = _SET["MIN_STEP_TEXT_OVERLAP"]
MIN_TARGET_OVERLAP = _SET["MIN_TARGET_OVERLAP"]
MAX_CODE_NAME_WORDS = _SET["MAX_CODE_NAME_WORDS"]
MIN_STEM_LENGTH = _SET["MIN_STEM_LENGTH"]
UNPLACED_PAGE = _SET["UNPLACED_PAGE"]


PROMPT_HEADINGS = {"earlier": "ALREADY NAMED FOR EARLIER STEPS", "framework": "ALREADY IN THE FRAMEWORK"}


def prompt_heading(which):
    """The heading of a list in the plan prompt (a key of PROMPT_HEADINGS), in the framework's word for its units:
    the one place that builds it, so a test and the prompt cannot drift apart."""
    return f"{framework_words.words()['Units'].upper()} {PROMPT_HEADINGS[which]}"


def load_test_case(file_path):
    """
    Load the test case from a JSON file.
    """

    with open(file_path, "r", encoding="utf-8") as json_file:
        return json.load(json_file)


# No application-specific examples: a 3B model copies examples, so
# every name must come from the test case itself.
agent_instructions = prompts.text("plan_instructions")


def build_prompt(test_case, numbers=None, known=None, existing=None, learned=True):
    """
    Build the prompt from the test case steps - those numbered in
    `numbers` (one batch), else all. The objective and expected results
    are left out: the model took names from them instead of from the
    steps, and mapped steps to the objective's flow.

    learned: the verified corrections of steps like these
    (learning_store.py) are shown before the steps; none when the store
    has none or learning is off - the prompt is then as without a store.

    known: [(capability, action type, step description)] named for the
    batches before, so a step doing the same thing reuses the name.
    existing: [{"name", "action_type", "page"}] - keywords the framework
    already has on these steps' pages (framework_index.offered_for), so
    a step doing the same thing reuses the framework's name.
    """

    steps = [
        step for step in test_case.get("steps", [])
        if numbers is None or int(step["step"]) in numbers
    ]
    words = framework_words.words()
    earlier = ""

    if known:
        lines = "\n".join(
            f"- {name} ({action_type.lower()}; for: {description})"
            for name, action_type, description in known
        )
        earlier = f"""
==================================================
{prompt_heading('earlier')}
==================================================

Reuse one of these names only for a step doing the same thing to the
same element (rule 5); otherwise name a new capability.

{lines}
"""

    published = ""

    if existing:
        lines = "\n".join(
            f"- {entry['name']} ({entry['action_type'].lower()}; page {entry['page']})"
            for entry in existing
        )
        published = f"""
==================================================
{prompt_heading('framework')}
==================================================

These {words['units']} exist on the pages of these steps. When a step does the
same action to the same element as one of them, use its name exactly;
otherwise name a new capability (rule 2).

{lines}
"""

    corrections = learning_store.prompt_block("plan", steps) if learned else ""

    return prompts.sent("plan_instructions", f"""
{framework_words.fill(agent_instructions)}
{earlier}{published}{corrections}
==================================================
TEST CASE STEPS
==================================================

{untrusted_text.NOTE}

{untrusted_text.wrap("test case steps", json.dumps({"steps": steps}, indent=4, ensure_ascii=False))}
""")


def step_batches(facts):
    """The step numbers in order, in batches of at most BATCH_STEPS (the last ones evened out)."""

    numbers = list(facts)
    count = -(-len(numbers) // BATCH_STEPS) or 1
    size = -(-len(numbers) // count)

    return [numbers[i:i + size] for i in range(0, len(numbers), size)]


def plan_schema(facts):
    """
    JSON schema of the answer (Ollama "format"): the output structure,
    step numbers limited to the test case's, one mapping per step.

    The pages / components the model writes are not used (the pages
    stage places capabilities from the recorder scans), but asking for
    them stays: without the definitions list a 3B model put test
    values into names and lost reuse (tried 2026-10-04).
    """

    steps = len(facts)
    names = {"type": "string"}

    capability = {
        "type": "object",
        "properties": {
            "name": names,
            "purpose": {"type": "string"},
            "arguments": {"type": "array", "items": {"type": "string"}},
            "validations": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["name", "purpose", "arguments", "validations"],
    }

    component = {
        "type": "object",
        "properties": {
            "name": names,
            "purpose": {"type": "string"},
            "capabilities": {
                "type": "array", "items": capability,
                "minItems": 1, "maxItems": steps,
            },
        },
        "required": ["name", "purpose", "capabilities"],
    }

    page = {
        "type": "object",
        "properties": {
            "name": names,
            "components": {
                "type": "array", "items": component,
                "minItems": 1, "maxItems": steps,
            },
        },
        "required": ["name", "components"],
    }

    mapping = {
        "type": "object",
        "properties": {
            "source_step": {"type": "integer", "enum": list(facts)},
            "step_text": {"type": "string"},
            "capability": names,
            "arguments": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            },
        },
        "required": ["source_step", "step_text", "capability", "arguments"],
    }

    return {
        "type": "object",
        "properties": {
            "pages": {
                "type": "array", "items": page,
                "minItems": 1, "maxItems": steps,
            },
            "test_mapping": {
                "type": "array", "items": mapping,
                "minItems": steps, "maxItems": steps,
            },
        },
        "required": ["pages", "test_mapping"],
    }


class PromptTooLongError(Exception):
    """The prompt does not fit the context; asking again cannot help."""


class PlanRejected(ValueError):
    """The model's plan failed validation; errors lists every reason."""

    def __init__(self, errors, answer=None):
        super().__init__(
            "capability plan rejected:\n"
            + "\n".join(f"    - {error}" for error in errors)
        )
        self.errors = errors
        self.answer = answer    # the model's answer (realigned), for name_by_code


# ============================================================
# Plan failure diagnosis
# ============================================================
#
# Which step blocked the plan, and what to fix: the test case (its
# wording) or the pipeline (the model's answer). Every validation
# error names its step(s) first ("step 7: ...", "steps 2 and 5 ...").

# Errors about a keyword's name only: the step can be named by code.
NAMING_ERRORS = (
    "contains the test value",
    "does not name what the step acts on",
    "is the step text copied",
)

STEP_ERROR_PATTERN = re.compile(r"^(?:source_)?steps? (\d+)(?: and (\d+))?\b")

# Two steps given one keyword (check_reuse's errors all say it): a clash a misnamed step makes, gone when that step
# is named by code (misnamed_steps).
SHARED_KEYWORD = "share capability"

FIX_PIPELINE = "pipeline"

# A naming error's next step: the step is fine, its keyword is named by code (NAMING_ERRORS).
NAMED_BY_CODE = "none for the step: its keyword is named by code"

# (error text, fix in, cause, suggestion); first match wins. All are the model's to answer, never advice to change
# the step or the test case (NEW-129): a step the build cannot read has the outcome table's next step
# (run_outcome.failure_next("wording")).
PLAN_ERROR_CAUSES = (
    (
        "contains the test value", FIX_PIPELINE,
        "the model put the step's test value in the keyword name",
        NAMED_BY_CODE,
    ),
    (
        "is the step text copied", FIX_PIPELINE,
        "the check is only 'Verify + element', so the model's keyword name copies it",
        NAMED_BY_CODE,
    ),
    (
        "does not name what the step acts on", FIX_PIPELINE,
        "the model's keyword name shares no word with the step's element "
        "(a wrong or shifted mapping)",
        "rerun; if it repeats, its keyword is named by code",
    ),
    (
        "share capability", FIX_PIPELINE,
        "the model gave two different operations one keyword",
        "rerun; a clash a misnamed step makes is gone when that step is named by code",
    ),
    (
        "not mapped", FIX_PIPELINE,
        "the model left the step out of its answer",
        "rerun",
    ),
)


def explain_plan_error(message):
    """
    {"fix_in", "cause", "suggestion"} for one validation error.
    """

    for text, fix_in, cause, suggestion in PLAN_ERROR_CAUSES:
        if text in message:
            return {"fix_in": fix_in, "cause": cause, "suggestion": suggestion}

    return {
        "fix_in": FIX_PIPELINE,
        "cause": "the model's answer is malformed",
        "suggestion": "rerun",
    }


def plan_failure_report(failures, attempts):
    """
    The failed attempts grouped by step: {"attempts", "steps": [...],
    "other_errors": [...]}. A step failing in every attempt is what
    blocked the plan.
    """

    by_step = {}
    other = []

    for attempt, errors in failures:
        for message in errors:
            match = STEP_ERROR_PATTERN.match(message)

            if not match:
                other.append(f"attempt {attempt}: {message}")
                continue

            for number in {int(n) for n in match.groups() if n}:
                entry = by_step.setdefault(number, {
                    "step": number,
                    "failed_in_attempts": [],
                    "errors": [],
                })

                if attempt not in entry["failed_in_attempts"]:
                    entry["failed_in_attempts"].append(attempt)

                if message not in entry["errors"]:
                    entry["errors"].append(message)

    steps = []

    for number in sorted(by_step):
        entry = by_step[number]
        entry["blocking"] = len(entry["failed_in_attempts"]) == attempts
        # The cause of the error seen in most attempts.
        counts = {
            message: sum(
                message in errors for _, errors in failures
            )
            for message in entry["errors"]
        }
        entry.update(explain_plan_error(max(counts, key=counts.get)))

        # Valid in another attempt: the wording works, the model varied.
        if not entry["blocking"]:
            entry.update({
                "fix_in": FIX_PIPELINE,
                "cause": f"the model's answer varies ({entry['cause']})",
                "suggestion": "none for the step: other attempts mapped it validly",
            })

        steps.append(entry)

    return {"attempts": attempts, "steps": steps, "other_errors": other}


UNLOADED = False       # this process has unloaded what another client left (once: not before every call)


def unload_model():
    """
    Unloads the model if another client left it loaded: the cache it
    holds from other prompts (e.g. the locator agent's) changed this
    agent's answers even at temperature 0. Once per process: after
    that, each call's keep_alive (the model config's local.keep_alive,
    0: unloaded after the call) keeps the model free of the earlier
    prompts' cache.
    """

    global UNLOADED

    if not UNLOADED:
        model_backend.local_unload(requests.post, OLLAMA_URL, MODEL)
        UNLOADED = True


def call_llm(prompt, schema=None, attempt=1, steps=None):
    """
    One plan call: the local model, or Claude when agent/model_config.json
    says so for "plan" (use: claude; or escalate_to: claude for the last
    attempt, after the local model's answers were rejected).
    """

    if model_backend.backend_for("plan", escalated=attempt == MAX_ATTEMPTS) == model_backend.CLAUDE:
        result = model_backend.claude_generate(prompt, schema, "plan")
        record_model_usage(result, "plan", "plan batch", steps, attempt)
        print(f"  (attempt {attempt} asked {result['model']})")
        return result

    unload_model()

    temperature, seed = retry_options(attempt, RETRY_TEMPERATURE)
    # Unload after the call (keep_alive 0, the default of the model config's
    # local.keep_alive): a cached prompt prefix from the previous request
    # changes the arithmetic, and a 3B model's answer with it, even at
    # temperature 0. A fresh load makes the answer depend on this prompt only.
    result = model_backend.ollama_call(requests.post, OLLAMA_URL, ollama_request(
        MODEL, prompt, schema or "json", temperature, seed, NUM_CTX, keep_alive=model_backend.keep_alive(),
    ), "plan")
    # Its tokens, also when the answer is rejected below (model_usage.py).
    record_model_usage(result, "plan", "plan batch", steps, attempt)

    # Ollama silently drops the start of a prompt longer than num_ctx,
    # and silently stops an answer that runs out of room.
    evaluated = prompt_overflow(result, NUM_CTX, MIN_OUTPUT_TOKENS)

    if evaluated:
        raise PromptTooLongError(
            f"prompt too long: {evaluated} tokens evaluated, "
            f"num_ctx={NUM_CTX} leaves under {MIN_OUTPUT_TOKENS} "
            "tokens for the answer"
        )

    if result.get("done_reason") == "length":
        raise ValueError(
            f"answer cut off at the context limit (num_ctx={NUM_CTX})"
        )

    return result


def ask_for_plan(prompt, facts, attempt=1, batch=None, accepted=None, answers=None):
    """
    One model call, parsed and validated - for the steps in `batch`
    (default: all), together with the answers `accepted` for earlier
    batches ({"pages", "test_mapping"}, as the model gave them), so
    reuse across batches is checked too. answers: a list the model's
    raw answer is added to ({"steps", "attempt", "response"}) before it
    is checked.
    Returns (plan, warnings, answer); raises ValueError.
    """

    batch = list(facts) if batch is None else batch
    accepted = accepted or {"pages": [], "test_mapping": []}
    result = call_llm(prompt, plan_schema({n: facts[n] for n in batch}), attempt, steps=batch)

    if answers is not None:
        answers.append({"steps": [batch[0], batch[-1]], "attempt": attempt, "response": result["response"]})

    response_text = clean_response(result["response"])

    try:

        generated = json.loads(response_text)

    except json.JSONDecodeError as e:

        raise ValueError(
            f"model did not return valid JSON ({e}): "
            f"{result['response'][:300]!r}"
        )

    if not isinstance(generated, dict):
        raise ValueError("model did not return a JSON object")

    answer = {
        "pages": list(generated.get("pages") or []),
        "test_mapping": [
            item for item in generated.get("test_mapping") or []
            if isinstance(item, dict)
        ],
    }
    moved = realign_steps(answer["test_mapping"], {n: facts[n] for n in batch})
    merged = {
        "pages": accepted["pages"] + answer["pages"],
        "test_mapping": accepted["test_mapping"] + answer["test_mapping"],
    }
    asked = {item.get("source_step") for item in accepted["test_mapping"]} | set(batch)
    plan, errors, warnings = build_capability_plan(
        merged, {n: fact for n, fact in facts.items() if n in asked},
    )

    if errors:
        raise PlanRejected(errors, answer)

    return plan, moved + warnings, answer


def realign_steps(items, facts):
    """
    Moves each answer to the step whose description its step_text is,
    when that is another step than its source_step (the model shifted
    the numbers). Returns the warnings.
    """

    warnings = []
    texts = {number: set(tokenize_text(fact["description"])) for number, fact in facts.items()}

    for item in items:
        words = set(tokenize_text(item.get("step_text") or ""))

        try:
            number = int(item.get("source_step"))
        except (TypeError, ValueError):
            continue

        if not words:
            continue

        overlap = {
            other: len(words & step_words) / len(words | step_words)
            for other, step_words in texts.items() if step_words
        }
        best = max(overlap, key=overlap.get, default=None)

        if (best is not None and best != number
                and overlap[best] >= MIN_STEP_TEXT_OVERLAP
                and overlap[best] > overlap.get(number, 0)
                and list(overlap.values()).count(overlap[best]) == 1):
            warnings.append(
                f"step {best}: answer given as step {number} moved to "
                f"step {best} (its step_text is step {best}'s)"
            )
            item["source_step"] = best

    return warnings


def clean_response(response_text):

    response_text = response_text.strip()

    # Remove Markdown fences if the model returns:
    #
    # ```json
    # {
    #   ...
    # }
    # ```

    if response_text.startswith("```"):

        lines = response_text.splitlines()

        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        response_text = "\n".join(lines).strip()

    return response_text


# ============================================================
# Step facts (code, not the model)
# ============================================================

def build_step_facts(test_case):
    """
    {step number: facts} extracted in code with the locator agent's
    logic: action type (agent/src/action_catalog.json) and the step's
    value (expected value for SELECT / VERIFY, entered value for
    INPUT / UPLOAD, the data a Click acts on - a product, a size,
    test_data.py; none for visibility checks and key presses).
    """

    facts = {}

    for context in build_step_contexts(test_case, {}):

        # A value read in an earlier step ("the price read in step 4") is
        # the keyword's argument too: the generator passes its variable.
        reference = (context.get("read_reference") or {}).get("phrase")
        value = (context.get("expected_value") or context.get("entered_value") or context.get("data_value")
                 or reference)
        operation_value = ""

        if context["action_type"] in UNPARAMETERIZED_ACTIONS:
            value, operation_value = "", value

        facts[context["step"]] = {
            "step": context["step"],
            "action": context["action"],
            "action_type": context["action_type"],
            "description": context["description"],
            "value": value or "",
            # Part of the operation (a key): may appear in the name.
            "operation_value": operation_value or "",
        }

    return facts


# ============================================================
# Name helpers
# ============================================================

def clean_name(value):
    """
    Title Case words separated by single spaces ("OpenApplication",
    "open_application", "Click Change Shipping country" ->
    "Open Application", "Open Application",
    "Click Change Shipping Country"). Words already written with
    capitals inside ("USA", "iPhone") are kept as they are: a single
    small letter before a capital starts a name ("iPhone", "eBay"), not
    a word of its own, so the name is not split there. Only that camel
    case boundary joins: a one-letter word before a separator stays a
    word ("a_new_tab" -> "A New Tab").
    """

    words = []

    for raw in str(value or "").split():
        for segment in re.split(r"[_\-]+", raw):
            parts = split_identifier(segment).split()

            if len(parts) > 1 and re.match(r"[a-z][A-Z]", segment):
                parts[:2] = [parts[0] + parts[1]]

            words += parts

    return " ".join(
        word if any(c.isupper() for c in word[1:]) else word[:1].upper() + word[1:]
        for word in words
    )


def step_verb(fact):
    """The verb a keyword of the step starts with: the step's own action word, else its action's first word."""

    own = (tokenize_text(fact["action"]) or [""])[0]

    if ACTION_SYNONYMS.get(own) == fact["action_type"]:
        return own.capitalize()

    words = [word for word, action in ACTION_SYNONYMS.items() if action == fact["action_type"] and " " not in word]

    return words[0].capitalize() if words else None


def tidy_capability(name, fact):
    """
    A verification keyword starts with "Verify". A Read keyword starts
    with a read word ("Read", "Get" ...): another action's verb
    ("Verify Currency" for "Read the displayed currency") becomes
    "Read", and a name with no verb gets "Read" in front. Any other
    keyword starting with another action's verb ("Select Product Women"
    for "Click on Women") gets the step's own verb ("Click Product
    Women"): the name says what the keyword does.
    """

    words = name.split()

    if (
        words
        and fact["action_type"] not in {"VERIFY"} | READ_ACTIONS
        and ACTION_SYNONYMS.get(words[0].lower()) not in (None, fact["action_type"])
        and step_verb(fact)
    ):
        words[0] = step_verb(fact)

    if (
        fact["action_type"] == "VERIFY"
        and words
        and words[0].lower() in VERIFY_VERBS
    ):
        words[0] = "Verify"

    if fact["action_type"] in READ_ACTIONS and words and words[0].lower() not in READ_WORDS:
        if words[0].lower() in VERIFY_VERBS | ACTION_VERBS:
            words[0] = "Read"
        else:
            words.insert(0, "Read")

    return " ".join(words)


def clean_argument(value):
    """An argument name: lower-case letters (of any script) and digits joined by '_' ("Prénom" -> "prénom")."""

    text = str(value or "").strip().lower()
    text = re.sub(r"[\W_]+", "_", text)

    return text.strip("_")


def split_signature(name):
    """
    "Verify Currency(currency)" -> ("Verify Currency", ["currency"]).
    """

    name = clean_name(name)
    match = SIGNATURE_PATTERN.match(name)

    if not match:
        return name, []

    arguments = [
        clean_argument(part)
        for part in match.group(2).split(",")
        if clean_argument(part)
    ]

    return clean_name(match.group(1)), arguments


def argument_name(capability):
    """
    The capability's object, without its leading verb and generic
    control kinds: "Verify Currency" -> currency, "Enter Email Field"
    -> email, "Type Search Box" -> search.
    """

    words = [
        word for word in tokenize_text(capability)[1:]
        if word not in ARGUMENT_SKIP_WORDS
    ]
    specific = [word for word in words if word not in TARGET_NOISE_WORDS]

    return "_".join(specific or words) or "value"


def normalize(value):
    return " ".join(tokenize_text(value))


def remove_phrase(text, phrase):
    return re.sub(re.escape(phrase), " ", text, flags=re.IGNORECASE)


def remove_value(text, value):
    """
    The step text without its value, once: the quoted value if quoted
    ('Enter "search" in the search box' keeps the box's "search"),
    else its first occurrence.
    """

    for form in (f'"{value}"', f"“{value}”", f"'{value}'", f"‘{value}’", value):
        if form.lower() in text.lower():
            return re.sub(re.escape(form), " ", text, count=1, flags=re.IGNORECASE)

    return text


def value_in_name(name, fact):
    """
    True when the step's value is written into a name. A value word
    that also names the target elsewhere in the step (e.g. "search"
    in 'Enter "search" in the search box') does not count.
    """

    value_tokens = set(tokenize_text(fact["value"]))

    if not value_tokens or not value_tokens <= set(tokenize_text(name)):
        return False

    rest = set(tokenize_text(remove_value(fact["description"], fact["value"])))

    return not value_tokens <= rest


def strip_value(name, fact):
    """
    The name without the step's value ("Verify INDIA/INR Text" ->
    "Verify Text"): the value is the keyword's argument, not part of
    its name. None when only the verb would remain.
    """

    value_tokens = set(tokenize_text(fact["value"]))
    text = remove_phrase(name, fact["value"])
    words = [
        word for word in text.split()
        if not set(tokenize_text(word)) <= value_tokens
    ]

    return " ".join(words) if len(words) >= 2 else None


def target_words(fact):
    """
    Words naming what the step acts on: the step text without its
    value, its action word, generic control kinds and filler; plus an
    operation value such as the key of a key press.
    """

    text = fact["description"]

    if fact["value"]:
        text = remove_value(text, fact["value"])

    text = WEB_ADDRESS_PATTERN.sub(" ", text)

    # One reading with the locate stage's (locator_agent.step_target_words).
    return step_target_words(
        text,
        without=(VISIBILITY_WORDS, STATEMENT_WORDS, tokenize_text(fact["action"])),
        adding=(fact["operation_value"],),
    )


def same_word(first, second):
    if first == second:
        return True

    shorter, longer = sorted((first, second), key=len)

    return len(shorter) >= MIN_STEM_LENGTH and longer.startswith(shorter)


def shared_words(first, second):
    return {
        word for word in first
        if any(same_word(word, other) for other in second)
    }


def same_target(fact, other):

    words, other_words = target_words(fact), target_words(other)

    if not words or not other_words:
        return not words and not other_words

    shared = len(shared_words(words, other_words))

    return shared / min(len(words), len(other_words)) >= MIN_TARGET_OVERLAP


# ============================================================
# Validation and assembly
# ============================================================

def read_definitions(data):
    """
    Capabilities the model defined: {lower name: {name, arguments}}.
    Only the name and argument names are used; the model's pages and
    components are not (see plan_schema). Tolerates missing keys.
    """

    definitions = {}

    for page in data.get("pages") or []:

        if not isinstance(page, dict):
            continue

        for component in page.get("components") or []:

            if not isinstance(component, dict):
                continue

            for capability in component.get("capabilities") or []:

                if not isinstance(capability, dict):
                    continue

                name, signature_arguments = split_signature(capability.get("name"))

                if not name or name.lower() in definitions:
                    continue

                declared = [
                    clean_argument(argument)
                    for argument in capability.get("arguments") or []
                    if clean_argument(argument)
                ]

                definitions[name.lower()] = {
                    "name": name,
                    "arguments": declared or signature_arguments,
                }

    return definitions


def read_mapping(data, facts, errors, warnings):
    """
    {step number: (capability name, model arguments)}; every step must
    be mapped exactly once.
    """

    mapping = {}

    for item in data.get("test_mapping") or []:

        if not isinstance(item, dict):
            continue

        try:
            number = int(item.get("source_step"))
        except (TypeError, ValueError):
            errors.append(f"mapping entry without a valid source_step: {item}")
            continue

        if number not in facts:
            errors.append(f"source_step {number} is not a step of the test case")
            continue

        if number in mapping:
            errors.append(f"step {number} is mapped more than once")
            continue

        raw_name = clean_name(item.get("capability"))
        name, signature_arguments = split_signature(raw_name)

        if not name:
            errors.append(f"step {number} has no capability")
            continue

        if name != raw_name:
            warnings.append(
                f"step {number}: parameters removed from capability "
                f"name \"{raw_name}\""
            )

        arguments = item.get("arguments")

        if not isinstance(arguments, dict):
            arguments = {argument: None for argument in signature_arguments}

        mapping[number] = (name, arguments)

    for number in facts:
        if number not in mapping:
            errors.append(f"step {number} is not mapped to any capability")

    return mapping


def echoes_step(value, fact):
    """True when a value's words (without generic kind words) are all in the step's text."""

    words = meaningful_tokens(value) - TARGET_NOISE_WORDS

    return bool(words) and words <= set(tokenize_text(fact["description"]))


def resolve_arguments(number, name, model_arguments, definition, fact, warnings):
    """
    The step's arguments, checked against the step text. The value
    comes from code; the argument name from the model when it gave a
    usable one (mapping or capability definition), else from the
    capability's object.
    """

    given = {
        argument: value for argument, value in model_arguments.items()
        if value not in (None, "")
    }

    if not fact["value"]:
        # A value made of the step's own words ("Add to Bag Button" for
        # "Click on Add to Bag") is the model naming the element: no
        # news. Other values are reported (the raw answers are saved).
        invented = {
            argument: value for argument, value in given.items()
            if not echoes_step(value, fact)
        }
        if invented:
            warnings.append(
                f"step {number}: arguments {invented} dropped "
                "(the step has no test value)"
            )
        return {}

    for argument, value in given.items():
        if normalize(value) != normalize(fact["value"]):
            warnings.append(
                f"step {number}: argument {argument}={value!r} replaced "
                f"by the step's value {fact['value']!r}"
            )

    # A name that is the value itself ("inr") or a prompt placeholder
    # ("thing") is not a name.
    value_tokens = set(tokenize_text(fact["value"]))
    candidates = list(model_arguments) + (
        definition["arguments"] if definition else []
    )

    names = [
        clean_argument(argument) for argument in candidates
        if clean_argument(argument)
        and not set(clean_argument(argument).split("_")) <= value_tokens
        and clean_argument(argument) not in PLACEHOLDER_ARGUMENTS
    ]

    if names:
        return {names[0]: fact["value"]}

    argument = argument_name(name)
    warnings.append(
        f"step {number}: argument name \"{argument}\" derived from the "
        "capability name (the model gave none)"
    )

    return {argument: fact["value"]}


def describe_step(fact, arguments):
    """
    The step text with its test value replaced by the argument
    placeholder: "Verify that the displayed currency is <currency>."
    """

    description = fact["description"]

    if fact["value"] and arguments:
        description = re.sub(
            r"([\"']?)" + re.escape(fact["value"]) + r"\1",
            f"<{next(iter(arguments))}>",
            description,
            count=1,
            flags=re.IGNORECASE,
        )

    return description


def checks_something(fact):
    """Whether the step is a check (a Verify), or its action is not known: the copied-name rule's steps."""

    action_type = fact.get("action_type")
    return action_type in (None, "", "VERIFY") or str(fact.get("action") or "").lower() in VERIFY_VERBS


def check_names(number, entry, fact, errors):

    if value_in_name(entry["capability"], fact):
        errors.append(
            f"step {number}: capability \"{entry['capability']}\" contains "
            f"the test value \"{fact['value']}\""
        )

    # Rule 2.6 is about checks: "Verify X popup" copied hides what is checked. A step that acts on one
    # control ('Click "Sign in"', as a person or Make concrete writes it) is named "<verb> <element>"
    # (step_name), which is its text: a reusable name, not a copied one.
    if normalize(entry["capability"]) == normalize(fact["description"]) and checks_something(fact):
        errors.append(
            f"step {number}: capability \"{entry['capability']}\" is the "
            "step text copied, not a reusable keyword name"
        )

    # A capability sharing no word with the step's target is a wrong
    # or shifted mapping ("Select Country" for "Verify ... currency").
    words = target_words(fact)
    name_words = set(tokenize_text(entry["capability"])) - ARGUMENT_SKIP_WORDS

    # A framework keyword offered for the step names its element in the
    # framework's words, not necessarily the step's.
    if words and not shared_words(name_words, words) and entry["capability"] not in fact.get("offered", ()):
        errors.append(
            f"step {number}: capability \"{entry['capability']}\" does "
            "not name what the step acts on ("
            + ", ".join(sorted(words)) + ")"
        )


def check_reuse(entries, facts, errors):
    """
    Steps sharing a capability must be the same operation: same action
    type, both with or both without a value, and the same target. They
    also get the same argument name.
    """

    first_step = {}

    for number in sorted(entries):

        key = entries[number]["capability"].lower()

        if key not in first_step:
            first_step[key] = number
            continue

        first = first_step[key]
        fact, other = facts[number], facts[first]
        capability = entries[number]["capability"]

        if fact["action_type"] != other["action_type"]:
            errors.append(
                f"steps {first} and {number} share capability "
                f"\"{capability}\" but have different action types "
                f"({other['action_type']}, {fact['action_type']})"
            )

        elif bool(fact["value"]) != bool(other["value"]):
            errors.append(
                f"steps {first} and {number} share capability "
                f"\"{capability}\" but only one of them has a test value"
            )

        elif not same_target(fact, other):
            errors.append(
                f"steps {first} and {number} act on different elements "
                f"({', '.join(sorted(target_words(other)))} / "
                f"{', '.join(sorted(target_words(fact)))}) but share "
                f"capability \"{capability}\""
            )

        elif fact["value"]:
            argument = next(iter(entries[first]["arguments"]))
            entries[number]["arguments"] = {argument: fact["value"]}


def build_capability_plan(data, facts):
    """
    Validated capability plan built from the model's answer.

    The capability list is rebuilt from the mapping, so every mapped
    capability is defined exactly once and nothing unmapped is kept.
    Returns (plan, errors, warnings).
    """

    errors = []
    warnings = []

    definitions = read_definitions(data)
    mapping = read_mapping(data, facts, errors, warnings)

    entries = {}

    for number in sorted(mapping):

        name, model_arguments = mapping[number]
        definition = definitions.get(name.lower())
        fact = facts[number]

        # Page and component are placeholders until the pages stage
        # places the capability from the recorder scans. A capability
        # the model mapped but did not define needs nothing more.
        written = definition["name"] if definition else name
        capability = tidy_capability(written, fact)

        if fact["action_type"] not in {"VERIFY"} | READ_ACTIONS and capability.split()[:1] != written.split()[:1]:
            warnings.append(
                f"step {number}: capability \"{written}\" starts with another action's verb; "
                f"named \"{capability}\" (the step is a {fact['action_type'].lower()})"
            )

        # The model often writes the value into the name; the value is
        # the argument, so code takes it out instead of rejecting the
        # plan. Before the arguments: one may be named after the name.
        if value_in_name(capability, fact):
            stripped = strip_value(capability, fact)

            if stripped:
                warnings.append(
                    f"step {number}: test value removed from capability name "
                    f"\"{capability}\" -> \"{stripped}\""
                )
                capability = name = stripped

        entry = {
            "capability": capability,
            "page": UNPLACED_PAGE,
            "component": UNPLACED_PAGE,
            "arguments": resolve_arguments(
                number, name, model_arguments, definition, fact, warnings,
            ),
        }

        check_names(number, entry, fact, errors)
        entries[number] = entry

    check_reuse(entries, facts, errors)

    # Names as the model wrote them (before tidy_capability renames).
    used = {mapping[number][0].lower() for number in entries}

    for key in sorted(set(definitions) - used):
        warnings.append(
            f"capability \"{definitions[key]['name']}\" is not used by "
            "any step; removed"
        )

    pages = {}
    defined = set()
    test_mapping = []

    for number in sorted(entries):

        entry = entries[number]
        fact = facts[number]
        key = entry["capability"].lower()

        if key not in defined:

            # Purpose and validations come from the step itself: the
            # model's own ones invented behaviour ("search results
            # are displayed") and leaked test values.
            purpose = describe_step(fact, entry["arguments"])

            components = pages.setdefault(entry["page"], {})
            components.setdefault(entry["component"], []).append({
                "name": entry["capability"],
                "action_type": fact["action_type"],
                "purpose": purpose,
                "arguments": list(entry["arguments"]),
                "validations": (
                    [purpose]
                    if fact["action_type"] in OBSERVING_ACTIONS
                    else []
                ),
            })
            defined.add(key)

        test_mapping.append({
            "source_step": number,
            "action_type": fact["action_type"],
            "capability": entry["capability"],
            "arguments": entry["arguments"],
        })

    plan = {
        "pages": [
            {
                "name": page,
                "components": [
                    {"name": component, "capabilities": capabilities}
                    for component, capabilities in components.items()
                ],
            }
            for page, components in pages.items()
        ],
        "test_mapping": test_mapping,
    }

    return plan, errors, warnings


# ============================================================
# Checks added from expected results (expected_results.py)
# ============================================================
#
# The model sees only the test's own steps, numbered as written: added
# steps made a 3B model shift its whole mapping (tried 2026-10-04).
# Added checks are named by code, reusing a keyword of the same check.

def model_view(test_case):
    """
    (the test case as the user wrote it, {original number: expanded
    number}) - identity for a test case that was not expanded.
    """

    steps = test_case.get("steps", [])

    if not any(isinstance(s, dict) and s.get("derived_from") for s in steps):
        return test_case, None

    original = []
    numbers = {}

    for step in steps:
        if not isinstance(step, dict) or step.get("derived_from"):
            continue

        number = int(step.get("label") or step["step"])
        numbers[number] = step["step"]
        original.append({
            key: value for key, value in step.items()
            if key not in ("label", "derived_from")
        } | {"step": number})

    view = {
        key: value for key, value in test_case.items()
        if key not in ("expanded_from", "expected_result_checks")
    }
    view["steps"] = original

    return view, numbers


def check_name(fact):
    """
    "Verify <the step's target words, in the step's order>".
    """

    words = target_words(fact) - LOAD_WORDS
    ordered = [w for w in dict.fromkeys(tokenize_text(fact["description"])) if w in words]

    return clean_name("verify " + " ".join(ordered or ["page"]))


def step_name(fact):
    """
    A keyword name made by code: "<the step's verb> <its target words,
    in the step's order>" ("Type Keyword Item No"); "Verify ..." for a
    verification; "<verb> Item" when the step names only its data value.
    """

    if fact["action_type"] == "VERIFY" or fact["action"].lower() in VERIFY_VERBS:
        return check_name(fact)

    words = target_words(fact) - LOAD_WORDS
    ordered = [w for w in dict.fromkeys(tokenize_text(fact["description"])) if w in words]
    verb = (tokenize_text(fact["action"]) or [fact["action_type"].lower()])[0]
    phrase = label_phrase(tokenize_text(fact["description"]), words)

    if ordered and len(phrase) > len(ordered) and len(phrase) + 1 <= MAX_CODE_NAME_WORDS:
        ordered = phrase      # "Type Keyword Or Item No": the label as it reads

    return clean_name(" ".join([verb] + (ordered or ["item" if fact["value"] else "page"])))


def element_name(fact):
    """
    A keyword name from the element the crawl route bound the step to
    (fact "element_name": its label on screen, application index design
    6.2): "<the step's verb> <the element's words>" ("Click View Bag
    Checkout"), when the label names the step's target (a word shared),
    carries no test value and fits a keyword name; else None. A label of
    one word ("7", "Save") says less than the step: not used.
    """

    label = fact.get("element_name")

    if not label or fact["action_type"] == "VERIFY" or fact["action"].lower() in VERIFY_VERBS:
        return None

    words = [w for w in dict.fromkeys(tokenize_text(label)) if w not in TARGET_NOISE_WORDS]
    verb = (tokenize_text(fact["action"]) or [fact["action_type"].lower()])[0]
    name = clean_name(" ".join([verb] + words))

    if (len(words) < 2 or len(words) + 1 > MAX_CODE_NAME_WORDS or value_in_name(name, fact)
            or not shared_words(set(words), target_words(fact))):
        return None

    return name


def label_phrase(tokens, words):
    """
    The target words as the step reads them: each once, in order, with
    the joining words between two of them kept ("keyword or item no",
    "add to bag").
    """

    phrase, seen = [], set()

    for index, token in enumerate(tokens):
        if token in words and token not in seen:
            phrase.append(token)
            seen.add(token)
        elif (token in JOINING_WORDS and phrase and phrase[-1] in words
              and index + 1 < len(tokens) and tokens[index + 1] in words - seen):
            phrase.append(token)

    return phrase


def misnamed_steps(messages):
    """
    The steps a rejected attempt named wrongly (NAMING_ERRORS), when that is all that is wrong with it: every other
    error is two steps sharing one keyword where one of them is a misnamed step - the clash its wrong name made
    (the password step given the 'Decision note' field's keyword). None when another error is there, or no step
    is misnamed.
    """

    def numbers(message):
        match = STEP_ERROR_PATTERN.match(message)
        return {int(group) for group in match.groups() if group} if match else set()

    misnamed = set()
    for message in messages:
        if any(text in message for text in NAMING_ERRORS):
            misnamed |= numbers(message)
    for message in messages:
        if any(text in message for text in NAMING_ERRORS):
            continue
        if SHARED_KEYWORD not in message or not numbers(message) & misnamed:
            return None
    return misnamed or None


def name_by_code(tries, facts, batch, accepted):
    """
    After every attempt of a batch failed: when an attempt failed only
    on keyword names (a test value in the name, a name not naming the
    step's element, the step text copied - and the keyword clashes those
    names made, misnamed_steps), the one with the fewest such steps, its
    misnamed steps named by code (step_name).
    tries: [(attempt, errors, answer)] of the batch's rejected attempts.
    Returns (plan, warnings, answer) when that plan is valid, else None.
    """

    candidates = []

    for attempt, messages, answer in tries:
        steps = misnamed_steps(messages)
        if answer is None or not steps:
            continue
        candidates.append((len(steps), attempt, steps, answer))

    for _, attempt, steps, answer in sorted(candidates, key=lambda c: c[:2]):
        answer = json.loads(json.dumps(answer))
        warnings = []

        for item in answer["test_mapping"]:
            if item.get("source_step") in steps:
                fact = facts[item["source_step"]]
                name = element_name(fact) or step_name(fact)
                warnings.append(
                    f"step {item['source_step']}: named by code \"{name}\" "
                    f"(attempt {attempt}: the model's \"{item.get('capability')}\" "
                    "was rejected in every attempt)"
                )
                item["capability"] = name

        merged = {
            "pages": accepted["pages"] + answer["pages"],
            "test_mapping": accepted["test_mapping"] + answer["test_mapping"],
        }
        asked = {item.get("source_step") for item in accepted["test_mapping"]} | set(batch)
        plan, errors, more = build_capability_plan(
            merged, {n: fact for n, fact in facts.items() if n in asked},
        )

        if not errors:
            return plan, warnings + more, answer

    return None


def add_derived_checks(plan, facts, numbers, warnings):
    """
    Renumbers the model's plan to the expanded steps and maps every
    added check: to the keyword of a step doing the same check, else to
    a keyword named by check_name.
    """

    for mapping in plan["test_mapping"]:
        mapping["source_step"] = numbers[mapping["source_step"]]

    mapped = {m["source_step"]: m for m in plan["test_mapping"]}
    names = {m["capability"].lower(): m for m in plan["test_mapping"]}
    capabilities = plan["pages"][0]["components"][0]["capabilities"] if plan["pages"] else []

    original = dict(mapped)

    for number in sorted(set(facts) - set(mapped)):
        fact = facts[number]

        # Only a keyword of the user's own steps is reused: two added
        # checks may name alike but locate different elements.
        same = next(
            (
                m for n, m in sorted(original.items())
                if facts[n]["action_type"] == fact["action_type"]
                and bool(facts[n]["value"]) == bool(fact["value"])
                and same_target(fact, facts[n])
            ),
            None,
        )

        if same:
            name = same["capability"]
            argument = next(iter(same["arguments"]), None)
        else:
            name = check_name(fact)
            name = with_word(name, lambda candidate: candidate.lower() in names)

            argument = argument_name(name)

        arguments = {argument: fact["value"]} if fact["value"] and argument else {}
        mapping = {
            "source_step": number,
            "action_type": fact["action_type"],
            "capability": name,
            "arguments": arguments,
        }
        mapped[number] = mapping
        warnings.append(
            f"step {number}: added check named by code \"{name}\""
            + (" (same check as an earlier step)" if same else "")
        )

        if name.lower() not in names:
            names[name.lower()] = mapping
            capabilities.append({
                "name": name,
                "action_type": fact["action_type"],
                "purpose": describe_step(fact, arguments),
                "arguments": list(arguments),
                "validations": [describe_step(fact, arguments)],
            })

    if not plan["pages"]:
        plan["pages"] = [{"name": UNPLACED_PAGE, "components": [
            {"name": UNPLACED_PAGE, "capabilities": capabilities},
        ]}]

    plan["test_mapping"] = [mapped[n] for n in sorted(mapped)]


# ============================================================
# Pages from the recorder (after the locator agent)
# ============================================================

def split_page_label(label):
    """
    Recorder page label -> (page, component):
    "Home / Country selector" -> ("Home", "Country selector"),
    "Home" -> ("Home", "").
    """

    page, _, component = str(label or "").partition("/")

    return page.strip(), component.strip()


def element_component(element):
    """
    Component name from the recorded element: the labelled region it
    sits in (its section's label; a dialog's or form's heading, e.g. a
    dialog "Country Selector"), else the landmark it is in by its role
    (a navigation menu's heading names one column of it, not the menu),
    else its nearest container with a stable id ("promoPopupWrapper"
    -> "Promo Popup Wrapper"), else "" (the page itself).
    """

    section = element.get("section") or {}
    role = str(section.get("role") or "").lower()
    named = section.get("label") or (section.get("heading") if role in HEADED_SECTION_ROLES else "")

    if named:
        return clean_name(re.sub(r"[^\w\s&'-]+", " ", str(named)))

    if role in LANDMARK_COMPONENTS:
        return LANDMARK_COMPONENTS[role]

    for container in ("parent", "grandparent"):
        info = element.get(container) or {}

        if info.get("id") and info.get("idStable"):
            return clean_name(info["id"])

    return ""


def one_method_one_page(plan, step_plan):
    """
    A page method is one element on one page (NEW-123): the steps of one
    capability that may not share it - on another page, a check of
    another text on another element, a step on another element than a
    step a run proved, a step not located - get a capability of their own
    by the one rule the model builder keeps too (model_builder.
    split_unshared), named from what they check or where they are, never
    a number. The new capability is the old one's definition under the new
    name; the plan's mapping and the step plan's steps take it (each step's
    capability is the plan's). Returns warnings.
    """

    import model_builder

    mapping = {item["source_step"]: item for item in plan.get("test_mapping", [])}
    steps = [step for step in step_plan.get("steps", []) if step.get("step") in mapping and step.get("status")]
    for step in steps:
        step["capability"] = mapping[step["step"]]["capability"]
    before = {step["step"]: step["capability"] for step in steps}

    model_builder.split_unshared(
        steps, model_builder.capability_arguments(plan), {}, [],
        page_of_step=lambda step: split_page_label(step.get("page"))[0] if step.get("page") else "",
    )

    definitions = {}
    for page in plan.get("pages", []):
        for component in page.get("components", []):
            for capability in component.get("capabilities", []):
                definitions.setdefault(capability["name"].lower(), (component, capability))

    warnings = []
    for step in steps:
        old, new = before[step["step"]], step["capability"]
        if old == new:
            continue
        mapping[step["step"]]["capability"] = new
        if new.lower() not in definitions and old.lower() in definitions:
            component, capability = definitions[old.lower()]
            copy = json.loads(json.dumps(capability))
            copy["name"] = new
            component["capabilities"].append(copy)
            definitions[new.lower()] = (component, copy)
        warnings.append(f"step {step['step']}: capability \"{old}\" is used on another element or page too; "
                        f"this step has its own: \"{new}\"")
    return warnings


def assign_pages(plan, step_plan):
    """
    Regroups the capabilities under the recorded pages: a capability
    goes to the page of the scan its first located step ran in
    (step_plan "page", from the recorder's scan metadata).

    Component: the label's part after "/" ("Home / Country selector"),
    else the region the element was recorded in (element_component),
    else the page itself (a page-level capability).

    An Open step is never located; it goes to the first recorded page
    (inferred: opening the application lands there). Other
    capabilities without a located step (and no crawl-route page) go to
    the catch-all page UNPLACED_PAGE: the plan file is reused between
    builds, so the page they had is an earlier build's.

    Steps of one capability on two pages, or checking different texts on
    different elements, first get a capability each (one_method_one_page):
    a page method is one element on one page.

    Returns warnings.
    """

    warnings = one_method_one_page(plan, step_plan)

    step_pages = {
        step["step"]: step["page"]
        for step in step_plan.get("steps", [])
        if step.get("page")
    }
    step_elements = {
        step["step"]: step.get("element") or {}
        for step in step_plan.get("steps", [])
    }
    first_page = next(
        (
            step["page"] for step in step_plan.get("steps", [])
            if step.get("page")
        ),
        "",
    )

    labels = {}
    unlocated = {}

    for mapping in plan.get("test_mapping", []):

        key = mapping["capability"].lower()
        label = step_pages.get(mapping["source_step"])

        if not label:
            unlocated.setdefault(key, []).append(mapping["source_step"])
            continue

        if key not in labels:
            labels[key] = (label, mapping["source_step"])

        elif split_page_label(label)[0] != split_page_label(labels[key][0])[0]:
            warnings.append(
                f"capability \"{mapping['capability']}\" is used on page "
                f"'{split_page_label(labels[key][0])[0]}' (step "
                f"{labels[key][1]}) and '{split_page_label(label)[0]}' "
                f"(step {mapping['source_step']}); kept on the first"
            )

    pages = {}

    for page in plan.get("pages", []):
        for component in page.get("components", []):
            for capability in component.get("capabilities", []):

                key = capability["name"].lower()

                if key in labels:
                    label, step_number = labels[key]
                    page_name, component_name = split_page_label(label)
                    component_name = (
                        component_name
                        or element_component(step_elements.get(step_number, {}))
                        or page_name
                    )
                elif capability.get("action_type") == "OPEN" and first_page:
                    page_name = split_page_label(first_page)[0]
                    component_name = page_name
                    warnings.append(
                        f"capability \"{capability['name']}\" placed on "
                        f"'{page_name}' (inferred: the first recorded page)"
                    )
                else:
                    page_name = component_name = UNPLACED_PAGE
                    warnings.append(
                        f"capability \"{capability['name']}\" has no "
                        f"recorded page (step(s) {unlocated.get(key, [])} "
                        f"not located); put on '{page_name}'"
                    )

                pages.setdefault(page_name, {}).setdefault(
                    component_name, []
                ).append(capability)

    plan["pages"] = [
        {
            "name": page,
            "components": [
                {"name": component, "capabilities": capabilities}
                for component, capabilities in components.items()
            ],
        }
        for page, components in pages.items()
    ]

    return warnings


def page_types_of(step_plan, page_types):
    """
    The step plan with each step's recorded page renamed to its page type
    ({page label: type name}, crawl_scans.page_types): look-alike pages
    (every product page) give one page. The component part stays.
    """

    for step in step_plan.get("steps", []):
        page, component = split_page_label(step.get("page"))

        if page in page_types:
            step["recorded_page"] = step["page"]
            step["page"] = page_types[page] + (f" / {component}" if component else "")

    return step_plan


def route_pages_of(step_plan, route_pages):
    """
    A step the locator did not locate gets the page the crawl route ran
    it on ({step: page label}, run_report step_states): placed on its
    page instead of being kept on its current one. Returns notes.
    """

    notes = []

    for step in step_plan.get("steps", []):
        if step.get("page") or step.get("derived_from"):
            continue
        label = route_pages.get(str(step.get("label", step.get("step"))))
        if label:
            step["page"] = label
            step["page_from"] = "crawl route"
            notes.append(f"step {step.get('label', step.get('step'))} not located: page '{label}' "
                         f"from the crawl route")

    return notes


def flow_pages_of(step_plan):
    """
    A step with neither a located element nor a crawl-route page takes the page of the flow it is in: the nearest
    earlier step with a page, as long as nothing in between moves to another page (an Open ends the flow; a click
    may change the page). After a click the next step with a page is the check: the same page gives the page,
    another page leaves the step unplaced. page_from: "flow". Returns notes.
    """

    steps = step_plan.get("steps", [])
    notes = []

    def page_of(step):
        return split_page_label(step.get("page"))[0]

    for index, step in enumerate(steps):
        if step.get("page") or step.get("derived_from"):
            continue

        anchor = next((i for i in range(index - 1, -1, -1) if steps[i].get("page")), None)
        if anchor is None:
            continue
        between = steps[anchor:index]

        if any(s.get("action_type") == "OPEN" for s in between[1:]):
            continue

        if any(s.get("action_type") in ("CLICK", "OPEN") for s in between):
            following = next((s for s in steps[index + 1:] if s.get("page")), None)
            if following is None or page_of(following) != page_of(steps[anchor]):
                continue

        step["page"] = page_of(steps[anchor])
        step["page_from"] = "flow"
        notes.append(f"step {step.get('label', step.get('step'))} not located: page '{step['page']}' "
                     f"from the flow around it")

    return notes


def save_step_capabilities(step_plan_file, step_plan):
    """The step plan file's steps take the capability the pages stage gave them (one_method_one_page) and the one it
    was split from ("split_from": the build keeps the words that tell a check apart in its name, NEW-141); nothing
    else of it changes (the page types and route pages stay this stage's own view)."""

    given = {step.get("step"): (step.get("capability"), step.get("split_from"))
             for step in step_plan.get("steps", []) if "capability" in step}
    with open(step_plan_file, "r", encoding="utf-8") as json_file:
        saved = json.load(json_file)
    changed = False
    for step in saved.get("steps", []):
        capability, split_from = given.get(step.get("step"), (None, None))
        if step.get("step") in given and (step.get("capability"), step.get("split_from")) != (capability, split_from):
            step["capability"] = capability
            step.pop("split_from", None)
            step.update({"split_from": split_from} if split_from else {})
            changed = True
    if changed:
        with open(step_plan_file, "w", encoding="utf-8") as json_file:
            json.dump(saved, json_file, indent=4, ensure_ascii=False)


def update_pages(plan_file, step_plan_file, page_types_file=None, route_pages_file=None):

    print("Capability Agent - pages from the recorder")
    print("=" * 40)

    with open(plan_file, "r", encoding="utf-8") as json_file:
        plan = json.load(json_file)

    with open(step_plan_file, "r", encoding="utf-8") as json_file:
        step_plan = json.load(json_file)

    notes = []
    if route_pages_file:
        with open(route_pages_file, "r", encoding="utf-8") as json_file:
            notes = route_pages_of(step_plan, json.load(json_file))
    notes += flow_pages_of(step_plan)

    if page_types_file:
        with open(page_types_file, "r", encoding="utf-8") as json_file:
            page_types_of(step_plan, json.load(json_file))

    warnings = assign_pages(plan, step_plan)
    for note in notes:
        print(f"NOTE: {note}")
    save_step_capabilities(step_plan_file, step_plan)

    metadata = plan.setdefault("metadata", {})
    metadata["pages_from"] = str(step_plan_file)
    if page_types_file:
        metadata["page_types_from"] = str(page_types_file)
    metadata["page_warnings"] = warnings
    metadata["route_pages"] = notes

    with open(plan_file, "w", encoding="utf-8") as json_file:
        json.dump(plan, json_file, indent=4, ensure_ascii=False)

    for page in plan["pages"]:
        print(f"Page: {page['name']}")

        for component in page["components"]:
            names = ", ".join(c["name"] for c in component["capabilities"])
            print(f"  {component['name']}: {names}")

    for warning in warnings:
        print(f"WARNING: {warning}")

    print(f"Output: {plan_file}")


def kept_plan(keep, facts):
    """
    The earlier plan of the steps whose wording and page did not change (the orchestrator's --keep file: that
    plan's answer, {"pages", "test_mapping"}, numbered as the steps are now), checked as a model's answer is.
    Returns (accepted, known, kept step numbers, plan) - nothing kept when it no longer passes the checks:
    every step is asked then.
    """

    nothing = {"pages": [], "test_mapping": []}, [], set(), None
    answer = {
        "pages": [page for page in keep.get("pages") or [] if isinstance(page, dict)],
        "test_mapping": [item for item in keep.get("test_mapping") or []
                         if isinstance(item, dict) and item.get("source_step") in facts],
    }
    steps = {item["source_step"] for item in answer["test_mapping"]}
    if not steps:
        return nothing
    plan, errors, _ = build_capability_plan(answer, {n: facts[n] for n in steps})
    if errors:
        print(f"WARNING: the earlier plan of the unchanged steps no longer passes its checks ({errors[0]}): "
              "every step is planned")
        return nothing
    known = [(m["capability"], m["action_type"], facts[m["source_step"]]["description"]) for m in plan["test_mapping"]]
    return answer, known, steps, plan


def save_answers(answers_file, answers, batch, rejections):
    """
    The model's raw answers so far (capability_plan.answers.json); the
    batch's rejected ones with why ("rejected").
    """

    reasons = dict(rejections)

    for answer in answers:
        if answer["steps"] == [batch[0], batch[-1]] and answer["attempt"] in reasons:
            answer["rejected"] = reasons[answer["attempt"]]

    answers_file.parent.mkdir(parents=True, exist_ok=True)
    answers_file.write_text(json.dumps({"model": MODEL, "answers": answers}, indent=2, ensure_ascii=False),
                            encoding="utf-8")


def write_plan_failure(report, errors_file, plan_file):
    """
    Prints and saves which steps blocked the plan. A plan file from an
    earlier run is removed: later stages must not use it.
    """

    print()
    print("Steps that failed validation:")

    for entry in report["steps"]:
        attempts = entry["failed_in_attempts"]
        blocking = "BLOCKING " if entry["blocking"] else ""
        print(
            f"  {blocking}step {entry['step']} "
            f"(failed in {len(attempts)}/{report['attempts']} attempts) - "
            f"fix in {entry['fix_in']}: {entry['cause']}"
        )
        print(f"    suggestion: {entry['suggestion']}")

        for message in entry["errors"]:
            print(f"    - {message}")

    for message in report["other_errors"]:
        print(f"  not tied to a step: {message}")

    errors_file.parent.mkdir(parents=True, exist_ok=True)

    with open(errors_file, "w", encoding="utf-8") as json_file:
        json.dump(report, json_file, indent=4, ensure_ascii=False)

    if plan_file.exists():
        plan_file.unlink()
        print(f"Removed the earlier plan: {plan_file}")

    print(f"Failure report: {errors_file}")


def main(argv=None):

    parser = argparse.ArgumentParser(
        description="Capability agent",
        epilog=(
            "After the locator agent: --pages-from <step_plan.json> "
            "--plan <capability_plan.json> regroups that capability plan "
            "under the recorded pages, without calling the model."
        ),
    )
    parser.add_argument("test_case", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--pages-from", type=Path, metavar="STEP_PLAN")
    parser.add_argument("--plan", type=Path, metavar="CAPABILITY_PLAN")
    parser.add_argument("--page-types", type=Path, metavar="PAGE_TYPES",
                        help="with --pages-from: {page label: page type name} - pages go by type")
    parser.add_argument("--route-pages", type=Path, metavar="ROUTE_PAGES",
                        help="with --pages-from: {step: page label} of the crawl route - the page of a step "
                             "the locator did not locate")
    parser.add_argument("--framework-keywords", type=Path, metavar="OFFERED",
                        help="{step: [keyword]} the framework already has on each step's page "
                             "(framework_index.offered_keywords) - shown to the model to reuse")
    parser.add_argument("--element-names", type=Path, metavar="ROUTE_ELEMENTS",
                        help="{step: element label} of the crawl route - the name of a keyword the model "
                             "could not name")
    parser.add_argument("--keep", type=Path, metavar="KEEP",
                        help="{\"pages\", \"test_mapping\"}: the earlier plan of the steps whose wording and page "
                             "did not change (the orchestrator's) - kept; only the other steps are asked")
    args = parser.parse_args(argv)

    if args.pages_from:
        if args.test_case or args.output or not args.plan:
            parser.error("use: --pages-from <step_plan.json> --plan <capability_plan.json>")

        update_pages(args.plan, args.pages_from, args.page_types, args.route_pages)
        return

    if args.plan:
        parser.error("--plan is only used with --pages-from")

    args.test_case = args.test_case or interim_file("test_case", __file__)
    args.output = args.output or interim_file("capability_plan", __file__)

    print("Capability Agent")
    print("=" * 40)

    # ---------------------------------------------------------
    # Load test case and extract step facts
    # ---------------------------------------------------------

    print(f"Test case file: {args.test_case}")

    test_case = load_test_case(args.test_case)
    facts = build_step_facts(test_case)

    # The model sees the steps as written; added checks are mapped after.
    model_case, numbers = model_view(test_case)
    model_facts = build_step_facts(model_case) if numbers else facts

    if args.element_names and args.element_names.exists():
        # Not shown to the model: used only to name a step by code.
        for step, label in json.loads(args.element_names.read_text(encoding="utf-8")).items():
            if step.isdigit() and int(step) in model_facts and label:
                model_facts[int(step)]["element_name"] = label

    offered = {}

    if args.framework_keywords and args.framework_keywords.exists():
        offered = json.loads(args.framework_keywords.read_text(encoding="utf-8"))
        for number, fact in model_facts.items():
            fact["offered"] = {entry["name"] for entry in offered.get(str(number)) or []}

    print("Test case loaded successfully.")

    for fact in facts.values():

        value = f"  value: {fact['value']}" if fact["value"] else ""
        print(f"  {fact['step']}: {fact['action_type']}{value}")

        if fact["action_type"] == UNKNOWN_ACTION:
            print(
                f"  WARNING: action \"{fact['action']}\" is not in "
                "agent/src/action_catalog.json"
            )

    # ---------------------------------------------------------
    # Build prompt and call local LLM
    # ---------------------------------------------------------

    # The steps unchanged since the last plan keep it: the batches seeing them as earlier batches' answers,
    # only the other steps are asked.
    accepted, known, kept, plan = {"pages": [], "test_mapping": []}, [], set(), None
    if args.keep and args.keep.exists():
        accepted, known, kept, plan = kept_plan(json.loads(args.keep.read_text(encoding="utf-8")), model_facts)
        if kept:
            print(f"Steps kept from the earlier plan (wording and page unchanged): "
                  f"{', '.join(str(n) for n in sorted(kept))}")

    batches = step_batches({n: fact for n, fact in model_facts.items() if n not in kept}) \
        if len(kept) < len(model_facts) else []

    print("Calling local LLM..." if batches else "No step to plan: every step keeps its earlier plan.")
    print(f"Model: {MODEL}, num_ctx {NUM_CTX}, {len(batches)} batch(es) of steps: "
          + ", ".join(f"{batch[0]}-{batch[-1]}" for batch in batches))

    # ---------------------------------------------------------
    # Per batch: ask, parse, validate (with the batches before);
    # ask again (sampling) on failure.
    # ---------------------------------------------------------

    failures = []
    errors_file = args.output.with_name(f"{args.output.stem}.errors.json")
    # Every answer the model gave, accepted or rejected: what a failed
    # plan is diagnosed from (written after each batch).
    answers_file = args.output.with_name(f"{args.output.stem}.answers.json")
    answers = []
    attempts = []
    notes = []      # warnings of every batch

    # A failure report from an earlier run no longer applies.
    errors_file.unlink(missing_ok=True)

    for batch in batches:

        prompt = build_prompt(model_case, set(batch), known, framework_index.offered_for(offered, batch))
        rejections = []
        tries = []

        for attempt in range(1, MAX_ATTEMPTS + 1):

            try:
                plan, warnings, answer = ask_for_plan(
                    prompt, model_facts, attempt, batch, accepted, answers,
                )
                break

            except PromptTooLongError as error:
                print(f"ERROR: {error}")
                raise SystemExit(1)

            except (requests.RequestException, ValueError, KeyError) as error:
                failures.append(f"steps {batch[0]}-{batch[-1]}, attempt {attempt}: {error}")
                rejections.append(
                    (attempt, getattr(error, "errors", None) or [str(error)])
                )
                tries.append((attempt, rejections[-1][1], getattr(error, "answer", None)))
                print(f"Steps {batch[0]}-{batch[-1]}, attempt {attempt} failed: {error}")

        else:
            save_answers(answers_file, answers, batch, rejections)

            # Rejected only for keyword names: those steps named by code.
            named = name_by_code(tries, model_facts, batch, accepted)

            if named is None:
                print(f"ERROR: no valid capability plan for steps {batch[0]}-{batch[-1]} "
                      f"after {MAX_ATTEMPTS} attempts.")
                write_plan_failure(
                    plan_failure_report(rejections, MAX_ATTEMPTS),
                    errors_file,
                    args.output,
                )
                raise SystemExit(1)

            plan, warnings, answer = named
            print(f"Steps {batch[0]}-{batch[-1]}: rejected only for keyword names; "
                  "those steps named by code.")

        save_answers(answers_file, answers, batch, rejections)
        print(f"Steps {batch[0]}-{batch[-1]} validated (attempt {attempt}).")
        attempts.append(attempt)
        notes += warnings
        accepted["pages"] += answer["pages"]
        accepted["test_mapping"] += answer["test_mapping"]
        known = [
            (m["capability"], m["action_type"], model_facts[m["source_step"]]["description"])
            for m in plan["test_mapping"]
        ]

    print("Capability mapping validated.")
    warnings = list(dict.fromkeys(notes))

    if numbers:
        add_derived_checks(plan, facts, numbers, warnings)

    for warning in warnings:
        print(f"  WARNING: {warning}")

    plan["metadata"] = {
        "model": MODEL,
        "test_case": str(args.test_case),
        "attempts": max(attempts, default=0),
        "kept_steps": sorted(kept),
        "batches": [
            {"steps": [batch[0], batch[-1]], "attempts": tries}
            for batch, tries in zip(batches, attempts)
        ],
        "failed_attempts": failures,
        "warnings": warnings,
    }

    # ---------------------------------------------------------
    # Save capability plan
    # ---------------------------------------------------------

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with open(
        args.output,
        "w",
        encoding="utf-8"
    ) as json_file:

        json.dump(
            plan,
            json_file,
            indent=4,
            ensure_ascii=False
        )

    print()
    print("Capability plan generated successfully.")

    for mapping in plan["test_mapping"]:
        print(
            f"  {mapping['source_step']}: {mapping['capability']} "
            f"{mapping['arguments'] or ''}".rstrip()
        )

    print(f"Output: {args.output}")


if __name__ == "__main__":
    main()