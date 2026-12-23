"""
Keyword groups: a test's steps as business tasks, and keyword names
without test data in them.

One keyword per step reads like a recording ("Type First Name", "Type
Last Name", ... "Click Submit Shipping"). A person writes one task
("Enter Shipping Address    ${FIRST_NAME}    ..."). This module finds
those tasks in a step plan, by code:

    - consecutive steps on one page, located on the page (or needing no
      element), that enter data (type, select, check, press) - waits
      and clicks between them join them
    - a click on a button or a link ends the task (Continue, Save,
      Submit): it is the task's last step
    - a click on anything else (an address suggestion) joins only while
      its form is the task's form (the first id in its XPath; a field in
      a frame is in the form around the frame)
    - checks, reads, failing steps and steps whose pre-actions the test
      writes before their call stay steps of their own: the test shows them

A task's keyword holds its steps' lines (robot_generator.py): no
one-line keyword per step on the page. A step keyword the test also
calls outside a task stays.

A task's name: the local model's (--name, cached in group_names.json
next to the step plan), checked by code (2-5 words, a verb first, no
test data); else by code from its data ("Enter Email") or its form
("Enter Shipping Details").

Keyword names lose test data written into them: "Wait 47w County Road
432 Gulliver Mi 49840 Be" -> "Wait For Text" (clean_keyword_name).

Usage (model names for the tasks of a step plan):
    python agent\\src\\keyword_groups.py --step-plan generated\\<test>\\step_plan.json
        --capability-plan generated\\<test>\\capability_plan.json
        [--names generated\\<test>\\group_names.json] [--no-model]
"""

import argparse
import json
import prompts
import re
from pathlib import Path

import model_backend
from model_usage import record as record_model_usage
from qe_common import overrides_for, load_json, split_identifier
import framework_words


OLLAMA_URL = model_backend.local_url()   # the local model's address and name: model_config.json (model_backend)
MODEL = model_backend.local_model()
NUM_CTX = 8192

NAMES_FILE = "group_names.json"

LOCATED = "MATCH"
NO_ELEMENT = "NOT_REQUIRED"

# Steps that enter data: a task has one at least.
ENTRY_ACTIONS = {"INPUT", "SELECT", "CHECK", "UNCHECK", "PRESS", "CLEAR"}
# Steps a task may hold besides them.
JOIN_ACTIONS = ENTRY_ACTIONS | {"WAIT", "CLICK", "FOCUS", "HOVER", "SCROLL"}

# A click on one of these ends a task (it submits, moves on).
SUBMIT_TAGS = {"button", "a"}
SUBMIT_ROLES = {"button", "link"}
SUBMIT_INPUT_TYPES = {"submit", "button", "image"}

# Words of a form's id that name no task (HTML and layout words).
LAYOUT_WORDS = {
    "container", "wrapper", "main", "form", "div", "section", "content", "contents",
    "holder", "field", "fields", "group", "block", "box", "panel", "body", "inner",
    "outer", "area", "region", "page", "app", "root", "js", "id", "frm",
}

# Words a name does not end with.
FILLER_WORDS = {"be", "the", "a", "an", "on", "in", "to", "for", "of", "is", "are", "and", "or", "with"}

# A task's name: verbs it may start with.
NAME_VERBS = {
    "enter", "fill", "add", "set", "search", "select", "choose", "submit", "create",
    "update", "edit", "complete", "provide", "apply", "change", "pay", "sign", "log",
    "register", "save", "place", "book", "check", "confirm", "find", "subscribe", "start",
}

# Values set in the QE platform (QE_AGENT_OVERRIDES), if any, replace
# the ones above.
_SET = overrides_for("keyword_groups.py", {"OLLAMA_URL": OLLAMA_URL, "MODEL": MODEL, "NUM_CTX": NUM_CTX,
    "NAMES_FILE": NAMES_FILE})
OLLAMA_URL = _SET["OLLAMA_URL"]
MODEL = _SET["MODEL"]
NUM_CTX = _SET["NUM_CTX"]
NAMES_FILE = _SET["NAMES_FILE"]


# ============================================================
# Names
# ============================================================

def words_of(text):
    """
    Lower-case words of a text, letters of any script and digits ('47W
    County Road 432, MI' -> ['47w', 'county', 'road', '432', 'mi']; 'Prénom' -> ['prénom']).
    """

    return re.findall(r"[^\W_]+", str(text or "").lower())


def title_words(words):
    return " ".join(word[:1].upper() + word[1:] for word in words)


def quoted_values(text):
    """
    The values a step's text quotes that look like test data - a
    digit, an @, 4 words or more: 'Wait for "47W County Road 432"' ->
    ['47W County Road 432']; a quoted label ('Read the "Order Number"')
    is not one.
    """

    quoted = [a or b for a, b in re.findall(r"\"([^\"]+)\"|'([^']+)'", str(text or ""))]

    return [value for value in quoted if re.search(r"[0-9@]", value) or len(value.split()) >= 4]


def drop_value(words, value_words):
    """The name's words without the value's (the value as a whole, in order); unchanged when absent."""

    size = len(value_words)

    if not size:
        return words

    for start in range(len(words) - size + 1):
        if [word.lower() for word in words[start:start + size]] == value_words:
            return words[:start] + words[start + size:]

    return words


def clean_keyword_name(name, values, action_type=""):
    """
    A keyword name without test data written into it: each value (a
    quoted value of its step, its data) taken out as a whole, filler
    words at its end dropped. A name left with its verb only gets an
    object ("Wait For Text"). A name without values is kept as it is.
    """

    words = str(name or "").replace(".", " ").split()
    original = list(words)

    for value in sorted({str(value) for value in values if value}, key=len, reverse=True):
        value_words = words_of(value)

        # One short word ("6", "Go") may be the name's own word.
        if len(value_words) > 1 or (value_words and len(value_words[0]) > 3):
            words = drop_value(words, value_words)

    if words == original:
        return str(name or "")

    while len(words) > 1 and words[-1].lower() in FILLER_WORDS:
        words.pop()

    if len(words) == 1:
        words += ["For", "Text"] if action_type in ("WAIT", "VERIFY") else ["Value"]

    return " ".join(words)


def group_name_by_code(group, arguments):
    """
    A task's name by code: "Enter" (or "Set" when it only checks boxes)
    and its data's names when it has one or two ("Enter Email"), else
    the words of its form's id ("Enter Shipping Details").
    """

    verb = "Enter" if any(step.get("action_type") in ("INPUT", "SELECT", "CLEAR", "PRESS") for step in group) else "Set"
    names = [title_words(words_of(argument.replace("_", " "))) for argument in arguments]
    names = [name for name in names if name]

    if 0 < len(names) <= 2:
        return f"{verb} {' And '.join(names)}"

    # The form its data goes into: its first field's (its button may be outside it).
    key = next((form_key(step.get("element")) for step in group
                if step.get("action_type") in ENTRY_ACTIONS and form_key(step.get("element"))), "")
    topic = [word for word in split_identifier(key).split() if is_word(word) and word.lower() not in LAYOUT_WORDS]

    if topic:
        return f"{verb} {title_words(word.lower() for word in topic)} Details"

    return f"{verb} {names[0]} Details" if names else f"{verb} Details"


def is_word(word):
    """A word a person says: letters with a vowel ('dwfrm' and 'x2' are not)."""

    return bool(re.fullmatch(r"[A-Za-z]+", word)) and bool(re.search(r"[aeiouy]", word, re.I)) and len(word) > 1


def valid_group_name(name, values):
    """
    Why a task name (the model's) is not usable, or "" when it is: 2-5
    words, letters only, a verb first, no test data in it.
    """

    words = str(name or "").split()

    if not 2 <= len(words) <= 5:
        return "not 2-5 words"

    if not all(re.fullmatch(r"[A-Za-z&]+", word) for word in words):
        return "not words only"

    if words[0].lower() not in NAME_VERBS:
        return f"does not start with a verb ({words[0]!r})"

    lowered = [word.lower() for word in words]

    for value in values:
        value_words = words_of(value)

        if len(value_words) > 0 and drop_value(lowered, value_words) != lowered and len("".join(value_words)) > 3:
            return f"holds the test data {value!r}"

    return ""


# ============================================================
# Groups
# ============================================================

def form_key(element):
    """
    The form an element is in: the first id of its XPath
    ('//*[@id="dwfrm_shipping"]/div[1]/...' -> 'dwfrm_shipping'); None
    without one (an element in a frame, an XPath from the root).
    """

    element = element or {}

    if element.get("frame"):
        return None

    match = re.match(r'//\*\[@id="([^"]+)"\]', str(element.get("xpath") or ""))

    return match.group(1) if match else None


def is_submit(element):
    """A button or a link: a click on it ends a task."""

    element = element or {}
    tag = str(element.get("tag") or "").lower()
    role = str(element.get("role") or "").lower()
    kind = str(element.get("type") or "").lower()

    return tag in SUBMIT_TAGS or role in SUBMIT_ROLES or (tag == "input" and kind in SUBMIT_INPUT_TYPES)


def inline_pre_action_steps(steps):
    """
    The steps whose pre-actions the test writes before their call (as
    robot_generator.py does): a capability's located steps needing
    different pre-actions. Other pre-actions are inside the step's keyword.
    """

    signatures = {}

    for step in steps:
        if step.get("status") == LOCATED:
            signature = tuple(p.get("key") for p in step.get("pre_actions", []))
            signatures.setdefault(step.get("capability"), set()).add(signature)

    return {
        step["step"] for step in steps
        if step.get("status") == LOCATED and step.get("pre_actions")
        and len(signatures.get(step.get("capability"), ())) > 1
    }


def groupable(step, inline=()):
    """A step a task may hold."""

    return (
        step.get("status") in (LOCATED, NO_ELEMENT)
        and step.get("action_type") in JOIN_ACTIONS
        and step["step"] not in inline
        and not step.get("derived_from")
        and not step.get("read_reference")
    )


def find_groups(steps, page_of):
    """
    The tasks of a test: lists of consecutive steps (2 at least, one
    entering data), in test order. page_of(step) is the step's page.
    """

    groups = []
    current = []
    key = None
    inline = inline_pre_action_steps(steps)

    def close():
        nonlocal current, key

        if len(current) > 1 and any(step.get("action_type") in ENTRY_ACTIONS for step in current):
            groups.append(current)

        current, key = [], None

    for step in steps:
        if not groupable(step, inline):
            close()
            continue

        element = step.get("element") or {}
        step_key = form_key(element)
        click = step.get("action_type") == "CLICK"
        submit = click and is_submit(element)

        if current and page_of(step) != page_of(current[-1]):
            close()

        # Another form ends the task - but its button may end it (a
        # payment form's fields are in frames, its button outside).
        if current and key and step_key and step_key != key and not submit:
            close()

        current.append(step)
        key = key or step_key

        if submit:
            close()

    close()

    return groups


def group_signature(group):
    """What a task is, for its cached name: its steps' capabilities."""

    return " | ".join(str(step.get("capability") or step.get("step")) for step in group)


# ============================================================
# Model names
# ============================================================

def group_prompt(group, arguments, page):
    steps = chr(10).join(f"- {step.get('description')}" for step in group)
    template = framework_words.fill(prompts.text("keyword_group_name"))

    return prompts.sent("keyword_group_name", template.format(
        page=page, steps=steps, arguments=", ".join(arguments) or "none"))


NAME_SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}


def ask_model(prompt):
    """A task's name from the local model, or from Claude when agent/model_config.json says so for "task_names"."""

    if model_backend.backend_for("task_names") == model_backend.CLAUDE:
        result = model_backend.claude_generate(prompt, NAME_SCHEMA, "task_names")
        record_model_usage(result, "generator", "task name")
        return str(json.loads(result.get("response") or "{}").get("name") or "").strip()

    import requests

    # The shared local call (model_backend.ollama_call): the model config's time limit and retries, a failed call
    # recorded in the model usage log as every other stage's is.
    result = model_backend.ollama_call(requests.post, OLLAMA_URL, {
        "model": MODEL,
        "prompt": prompt,
        "stream": False,
        "format": NAME_SCHEMA,
        "keep_alive": model_backend.keep_alive(),
        "options": {"temperature": 0, "seed": 0, "num_ctx": NUM_CTX},
    }, "generator")
    record_model_usage(result, "generator", "task name")

    return str(json.loads(result.get("response") or "{}").get("name") or "").strip()


def name_groups(step_plan, capability_plan, names_file, use_model=True, ask=ask_model):
    """
    The model's names of the step plan's tasks, kept in names_file
    ({signature: {"name", "by"}}): a task named before is not asked
    again; an answer failing valid_group_name is recorded with why,
    and the code's name is used. Returns the file's content.
    """

    from model_builder import capability_pages, step_arguments

    names_file = Path(names_file)
    known = load_json(names_file) if names_file.exists() else {}
    page_of = capability_pages(capability_plan)
    steps = step_plan.get("steps", [])
    result = {}

    for group in find_groups(steps, lambda step: page_of.get(str(step.get("capability") or "").lower())):
        signature = group_signature(group)
        arguments = [argument for step in group for argument in step_arguments(step, capability_plan)]
        values = [value for step in group for value in quoted_values(step.get("description"))]
        values += [value for step in group for value in step_arguments(step, capability_plan).values()]

        if signature in known and known[signature].get("by") in ("model", "person"):
            result[signature] = known[signature]
            continue

        entry = {"name": group_name_by_code(group, arguments), "by": "code"}

        if use_model:
            page = page_of.get(str(group[0].get("capability") or "").lower()) or ""
            try:
                # 'EnterSearchTerm', 'enter_search_term' -> 'Enter Search Term'.
                answer = title_words(split_identifier(str(ask(group_prompt(group, arguments, page)))).split())
            except Exception as error:  # the model is optional: no Ollama, a timeout
                entry["model_error"] = str(error)[:200]
            else:
                why = valid_group_name(answer, values)

                if why:
                    entry["rejected"] = {"name": answer, "why": why}
                else:
                    entry = {"name": answer, "by": "model"}

        result[signature] = entry

    names_file.parent.mkdir(parents=True, exist_ok=True)
    names_file.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    return result


def main(argv=None):

    parser = argparse.ArgumentParser(description="Names of a test's keyword groups (tasks)")
    parser.add_argument("--step-plan", type=Path, required=True)
    parser.add_argument("--capability-plan", type=Path, required=True)
    parser.add_argument("--names", type=Path, help=f"default: {NAMES_FILE} next to the step plan")
    parser.add_argument("--no-model", action="store_true", help="names by code only")
    args = parser.parse_args(argv)

    names_file = args.names or args.step_plan.parent / NAMES_FILE
    names = name_groups(load_json(args.step_plan), load_json(args.capability_plan), names_file, not args.no_model)

    print("Keyword Groups")
    print("=" * 40)

    for signature, entry in names.items():
        print(f"  {entry['name']:32} ({entry['by']}) <- {signature}")

        if entry.get("rejected"):
            print(f"WARNING: model name {entry['rejected']['name']!r} rejected: {entry['rejected']['why']}")

        if entry.get("model_error"):
            print(f"WARNING: no model name: {entry['model_error']}")

    print(f"Names: {names_file}")


if __name__ == "__main__":
    main()
