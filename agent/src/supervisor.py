"""
Supervisor: Claude checks what a stage made - route, plan, locate,
pages, generate, run - and fixes it where the pipeline's evidence allows.

Claude runs through the Claude Code CLI on the user's Claude plan
(model_backend.py, activity "supervisor"): plan-based usage, no API key.
One call per stage per build; a stage whose output is unchanged since its
last check reuses that verdict (no call). Every call is logged with its
tokens (model_usage.py) and listed in the build's claude_usage.json.

What it may fix (mode "fix"); every fix is checked by code before it is
applied, and one that fails the check is reported, not applied:

    route     identify pages: a step placed on a page or state where it
              cannot happen, or behind the test - its state and tie are
              dropped (unplace), so the locator searches without them; a
              step tied to the wrong element - the tie is dropped (unbind),
              so the locator searches the step's state; a step the route
              should have placed is reported
    plan      a keyword named for something else (rename), or a step mapped
              to another existing keyword of the same action and
              arguments (use_capability)
    locate    another element for a step, only one of the candidates that
              passed the evidence check (choose); no element (no_match);
              an open-first click that cannot reveal the element
              (drop_pre_action)
    pages     a keyword on a page its steps do not run on: moved to the page
              they do, one of the plan's pages (move_keyword)
    generate  a keyword that does not do what its step says: the plan,
              locate or pages fix it needs (rename, no_match,
              drop_pre_action, move_keyword); the build runs again from
              that stage
    run       a failed run: its cause, and the fix it needs (unbind,
              unplace, choose, no_match, drop_pre_action); the build runs again
              from that stage, then runs the test again

It never writes a selector, never changes the test case and never marks
a step passed. Modes per stage (SUPERVISE_<STAGE>): "fix", "report"
(findings only) or "off" - off by default (a command-line build or a test
calls no Claude), set in the platform's Agent settings (QE_AGENT_OVERRIDES).
The orchestrator re-runs from a stage at most MAX_FIX_ROUNDS times per build.

Claude not found or not logged in: the check is skipped with a WARNING and the
build goes on unsupervised. Over the plan's usage limit: the call waits for the
reset and asks again (DEC-04, model_backend.claude_generate); only a reset
further away than claude.limit_max_wait_s, or a limit still there after four
waits, skips the check with that WARNING.

Files (generated/<test>/supervisor/):
    <stage>.json      this check: findings, fixes applied / rejected, the call
    corrections.json  this build's applied fixes, applied again when a
                      stage runs again in the same build
    cache.json        verdicts by the stage output's hash (the latest MAX_CACHED)
    undone.json       the fixes the user undid (--undo): never applied again
Every finding is also appended to agent/output/supervisor_findings.jsonl
(--repeats). An applied fix is kept in the project's learning store
(learning_store.py) as a correction - what the stage got, what it decided,
what the fix made it; once a live run of the test passes with it in place
(verify_fixes) it is verified, and the local model is shown it for similar
steps. A kind that repeats is learned this way, never written as a rule in
code (the owner's rule: learn, don't hardcode).

Usage:
    python agent\\src\\supervisor.py <stage> --out generated\\<test> [--suite generated_test]
                                     [--build ID] [--fresh]
    python agent\\src\\supervisor.py --repeats      the findings seen most often, by kind
    python agent\\src\\supervisor.py [<stage>] --out generated\\<test> --undo <step>
                                     undo a step's fixes: never applied again, and the
                                     next build makes the fixed stage again; their learned
                                     corrections are rejected in the application and project
                                     the build kept in its report [--app APP] [--project ID]
"""

import argparse
import hashlib
import copy
import json
import prompts
import os
import re
import sys
import time
from pathlib import Path

import model_backend
import model_usage
from qe_common import overrides_for, first_field
from secret_values import HIDDEN, known_values, mask_whole
from workspace import output_dir
import framework_words
import plugin_script
from plugin_robot import robot_parts


# ============================================================
# Configuration
# ============================================================

# "fix", "report" (findings only) or "off". Off here: a command-line build or
# a test calls no Claude; the platform's Agent settings turn it on.
SUPERVISE_ROUTE = "off"
SUPERVISE_PLAN = "off"
SUPERVISE_LOCATE = "off"
SUPERVISE_PAGES = "off"
SUPERVISE_GENERATE = "off"
SUPERVISE_RUN = "off"
MAX_FIX_ROUNDS = 2             # the orchestrator re-runs from a stage at most this often per build
MAX_CANDIDATES = 6             # candidates listed per step (locate)
MAX_LINES = 12                 # keyword lines listed per step (generate, run)
MAX_TEXT = 70                  # characters of an element's label
MAX_CACHED = 40                # verdicts kept per test (the latest)

_SET = overrides_for("supervisor.py", {"SUPERVISE_ROUTE": SUPERVISE_ROUTE, "SUPERVISE_PLAN": SUPERVISE_PLAN,
    "SUPERVISE_LOCATE": SUPERVISE_LOCATE, "SUPERVISE_PAGES": SUPERVISE_PAGES,
    "SUPERVISE_GENERATE": SUPERVISE_GENERATE, "SUPERVISE_RUN": SUPERVISE_RUN, "MAX_FIX_ROUNDS": MAX_FIX_ROUNDS,
    "MAX_CANDIDATES": MAX_CANDIDATES, "MAX_LINES": MAX_LINES, "MAX_TEXT": MAX_TEXT, "MAX_CACHED": MAX_CACHED})
SUPERVISE_ROUTE = _SET["SUPERVISE_ROUTE"]
SUPERVISE_PLAN = _SET["SUPERVISE_PLAN"]
SUPERVISE_LOCATE = _SET["SUPERVISE_LOCATE"]
SUPERVISE_PAGES = _SET["SUPERVISE_PAGES"]
SUPERVISE_GENERATE = _SET["SUPERVISE_GENERATE"]
SUPERVISE_RUN = _SET["SUPERVISE_RUN"]
MAX_FIX_ROUNDS = _SET["MAX_FIX_ROUNDS"]
MAX_CANDIDATES = _SET["MAX_CANDIDATES"]
MAX_LINES = _SET["MAX_LINES"]
MAX_TEXT = _SET["MAX_TEXT"]
MAX_CACHED = _SET["MAX_CACHED"]

STAGES = ("route", "plan", "locate", "pages", "generate", "run")
LEGACY_CHECKS = ("expand",)    # checks of earlier builds (the route's ties were checked after expand): undo reads them
MODES = ("fix", "report", "off")
ACTIVITY = "supervisor"

CODE_DIR = Path(__file__).resolve().parent
FINDINGS_LOG = None     # a file to log findings in instead (tests); None: the workspace's output/supervisor_findings.jsonl


def findings_log():
    """The findings log, found when called (the home's workspace with a home)."""
    return Path(FINDINGS_LOG) if FINDINGS_LOG else output_dir(__file__) / "supervisor_findings.jsonl"
FOLDER = "supervisor"
UNDO_FILE = "undone.json"      # supervisor/: the fixes the user undid, never applied again
# The stage output an undo makes the next build make again (a reused one keeps the fix).
REBUILT = {"route": "route", "plan": "plan", "locate": "step_plan"}

# What a prompt shows in place of a secret value (secret_values.HIDDEN, the learning store's too).
MASK = HIDDEN

# The fixes each stage's check may propose, and the stage each one changes: data (prompts/fix_types.json).
FIXES = {stage: tuple(types) for stage, types in prompts.fix_types()["stages"].items()}
FIX_STAGE = dict(prompts.fix_types()["changes"])
# A fixed stage's output is read again from: the route's by merge (it binds the route's ties for locate),
# plan's by locate, locate's by pages, pages' by generate.
RERUN_FROM = {"route": "merge", "plan": "locate", "locate": "pages", "pages": "generate"}

SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "step": {"type": "string"},
                    "kind": {"type": "string"},
                    "problem": {"type": "string"},
                    "fix": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},    # an enum per stage (schema_for)
                            "key": {"type": "string"},
                            "capability": {"type": "string"},
                            "name": {"type": "string"},
                        },
                        "required": ["type"],
                    },
                },
                "required": ["step", "kind", "problem", "fix"],
            },
        },
    },
    "required": ["findings"],
}


def mode(stage):
    value = str(globals().get(f"SUPERVISE_{stage.upper()}", "off")).lower()
    return value if value in MODES else "off"


# ============================================================
# Files
# ============================================================

def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def paths(out, suite):
    out = Path(out)
    return {
        "route": out / "route.json",
        "data": out / "test_case.data.json",
        "bound": out / "test_case.bound.json",
        "expanded": out / "test_case.expanded.json",
        "plan": out / "capability_plan.json",
        "step_plan": out / "step_plan.json",
        "merged": out / "merged_elements.json",
        "parts": out / f"{suite}.parts.json",
        "page_types": out / "page_types.json",
        "run": out / FOLDER / "run_result.json",
        "folder": out / FOLDER,
    }


def stage_output(stage, files):
    """The file a stage's check reads (and its fixes change)."""

    return {"route": files["route"], "plan": files["plan"], "locate": files["step_plan"],
            "pages": files["plan"], "generate": files["parts"], "run": files["run"]}[stage]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else None


def code_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


def cache_key(stage, prompt, config=None):
    """What a cached verdict was made with: this code, the stage, the prompt (its registry version, ARC-52, and its
    text) and the model that checked it - a verdict of another prompt version or model is not reused."""

    model = model_backend.activity(ACTIVITY, config).get("model")
    return hashlib.sha256(
        f"{code_digest()} {stage} {ACTIVITY}@{prompts.version('supervisor_rules')} {model} {prompt}".encode("utf-8")
    ).hexdigest()


# ============================================================
# What Claude is shown
# ============================================================

def secret_values(steps, data=None):
    """
    The secret values a prompt, a finding and the learning store hide: the one rule (secret_values.known_values,
    NEW-169) - the registry's (credentials and secrets files), the test's data columns named as secret, and what a
    step types into a password-type field (its element), also when the value is written in the step's words. Never
    a value picked by a step's words: a checked text such as "Passcode sent" is no secret.
    """

    return known_values(data, steps)


def redact(text, secrets):
    return redact_data(str(text), secrets)


def redact_data(data, secrets):
    return mask_whole(data, secrets, MASK)


def clip(text, limit=MAX_TEXT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


class Elements:
    """The merged elements by key, and the page of each scan."""

    def __init__(self, merged_file):
        merged = load(merged_file) if Path(merged_file).exists() else {}
        self.items = merged.get("elements") or []
        self.by_key = {element["key"]: element for element in self.items}
        self.sources = (merged.get("metadata") or {}).get("sources") or []
        self.page = {int(source["scan"]): source.get("page") or "" for source in self.sources
                     if source.get("scan") is not None}

    def describe(self, key, element=None):
        element = element or self.by_key.get(key)

        if not element:
            return f"{key}: (not in the scans)"

        section = element.get("section") or {}
        where = " ".join(filter(None, (section.get("role"), repr(section.get("label") or section.get("heading") or "")
                                       if section.get("label") or section.get("heading") else "")))
        label = first_field(element, ("text", "accessible_name", "placeholder"))
        kind = " ".join(dict.fromkeys(filter(None, (element.get("tag"), element.get("role"), element.get("type")))))
        scans = element.get("scans") or []
        pages = list(dict.fromkeys(self.page.get(scan, "?") for scan in scans))
        pages = pages[:3] + ([f"{len(pages) - 3} more"] if len(pages) > 3 else [])
        blocked = {(o.get("state") or {}).get("disabled") for o in element.get("occurrences") or []}

        return (f"{key}: {kind} '{clip(label)}'" + (f" in {where}" if where else "")
                + f"; page {', '.join(pages)} states {scans}"
                + ("; disabled when recorded" if blocked == {"disabled"} else ""))


# ============================================================
# Prompts
# ============================================================

RULES = prompts.text("supervisor_rules")


def data_note(step):
    """The note of a step acting on test data: its value, its kind and the recorded example."""

    value = step.get("data_value") or step.get("data")
    example = step.get("data_example")

    if not value:
        return ""

    kind = step.get("data_kind") or "item"

    return (f"; test data '{value}' ({kind})" + (f", the recorded example '{clip(example, 40)}' stands for it"
                                                 if example and str(example) != str(value) else ""))


def route_prompt(route, steps, secrets):
    """
    Identify pages: each step with the page state the route placed it
    in (its place among the route's states, and the step before's), the
    element it tied the step to, or the closest states of a step no
    crawled state shows; and the route's states in order.
    """

    order = {str(scan): n for n, scan in enumerate(route.get("scans") or [], start=1)}
    states = {str(state.get("step")): state for state in route.get("step_states") or []}
    ties = {str(tie.get("step")): tie for tie in route.get("crawl_bindings") or []}
    lines, previous = [], None

    for step in steps:
        label = str(step.get("label", step.get("step")))
        state = states.get(label) or {}
        line = f"step {label} [{step.get('action')}] {step.get('description')}{data_note(step)}"
        if step.get("derived_from"):
            line += " (an added check of an expected result: placed only where the test already is)"

        if state.get("scan"):
            n = order.get(str(state["scan"]))
            line += (f"\n    placed   route state {n}: page {state.get('label') or state.get('page')} "
                     f"(its state {state.get('n')}), by {state.get('how')}")
            if previous:
                line += f"; the step before is in route state {previous}"
            previous = n or previous
        elif state.get("closest") is not None:
            near = ", ".join(f"{c.get('page')} state {c.get('n')} ({' '.join(c.get('words') or [])})"
                             for c in state["closest"])
            unreached = state.get("unreached")
            if unreached:
                line += (f"\n    placed   in no state the route reaches; shown only on page {unreached.get('page')} "
                         f"(its state {unreached.get('n')}), which nothing the step before is on leads to")
            else:
                line += "\n    placed   in no crawled state"
            line += f"; closest: {near}" if near else ""
        elif state.get("unplaced"):
            line += "\n    placed   none (its state was dropped)"
        else:
            line += "\n    placed   none: it runs where the test is (opens the application, waits, reads or presses a key)"

        tie = ties.get(label)
        if tie:
            element = tie.get("element") or {}
            section = element.get("section") or {}
            where = " ".join(filter(None, (section.get("role"), repr(section.get("label") or section.get("heading"))
                                           if section.get("label") or section.get("heading") else "")))
            kind = " ".join(dict.fromkeys(filter(None, (element.get("tag"), element.get("role")))))
            line += (f"\n    tied to  {tie.get('key')}: {kind} '{clip(element.get('text') or tie.get('name'))}'"
                     + (f" in {where}" if where else "") + f"; in route state {order.get(str(tie.get('scan')))}")

        lines.append(line)

    route_states = ", ".join(f"{n} {Path(scan).parent.parent.name} {Path(scan).name.split('.')[0]}"
                             for scan, n in order.items())

    return redact(prompts.fill("supervisor_route", RULES=RULES, states=route_states, lines="\n".join(lines)), secrets)


def plan_prompt(steps, plan, secrets):
    text = {str(step.get("step")): step for step in steps}
    capabilities = {}

    for page in plan.get("pages") or []:
        for component in page.get("components") or []:
            for capability in component.get("capabilities") or []:
                capabilities[capability["name"]] = capability

    lines = []

    for mapping in plan.get("test_mapping") or []:
        step = text.get(str(mapping.get("source_step"))) or {}
        arguments = ", ".join(mapping.get("arguments") or {})
        lines.append(f"step {step.get('label', mapping.get('source_step'))} [{mapping.get('action_type')}] "
                     f"{step.get('description', '')} -> {{fw:unit}} '{mapping.get('capability')}'"
                     + (f" ({arguments})" if arguments else ""))

    return redact(prompts.fill("supervisor_plan", RULES=RULES, lines="\n".join(lines)), secrets)


def candidate_keys(entry):
    """The candidates of a step that passed the evidence check (not a fallback round's)."""

    keys = []

    for round_ in entry.get("rounds") or []:
        if str(round_.get("round", "")).startswith("fallback"):
            continue
        keys += [key for key in round_.get("candidates") or [] if key not in keys]

    return keys


def locate_prompt(step_plan, elements, secrets):
    lines = []
    previous = None

    for entry in step_plan.get("steps") or []:
        label = entry.get("label", entry.get("step"))
        chosen = entry.get("selected_key")
        head = (f"step {label} [{entry.get('action')}] {entry.get('description')}: {entry.get('status')}"
                f"{data_note(entry)}")

        if chosen:
            head += f"\n    chosen   {elements.describe(chosen, entry.get('element'))}; used in state {entry.get('scan')}"
            if previous:
                head += f" (the step before: state {previous})"
        elif candidate_keys(entry):
            head += "\n    chosen   none: the generated {fw:unit} only fails"

        for pre in entry.get("pre_actions") or []:
            head += (f"\n    opens first ({pre.get('method')}) {elements.describe(pre.get('key'))}"
                     f"; clicked in state {pre.get('scan')}")

        others = [key for key in candidate_keys(entry) if key != chosen][:MAX_CANDIDATES]

        for key in others:
            head += f"\n    other    {elements.describe(key)}"

        lines.append(head)
        previous = entry.get("scan") or previous

    return redact(prompts.fill("supervisor_locate", RULES=RULES, lines="\n\n".join(lines)), secrets)


def page_type(label, page_types):
    """The page type of a recorded page label (page_types.json), the label itself when it has none."""

    if not label:
        return None

    return page_types.get(label) or next((kind for name, kind in page_types.items()
                                          if name.endswith(f"_{label}") or label.endswith(f"_{name}")), label)


def pages_prompt(plan, step_plan, page_types, secrets):
    entries = {}

    for entry in step_plan.get("steps") or []:
        entries.setdefault(entry.get("capability"), []).append(entry)

    lines = []

    for page in plan.get("pages") or []:
        lines.append(f"page '{page['name']}'")

        for component in page.get("components") or []:
            for capability in component.get("capabilities") or []:
                lines.append(f"  {{fw:unit}} '{capability['name']}' (section {component.get('name')})")

                for entry in entries.get(capability["name"], []):
                    recorded = page_type(entry.get("page"), page_types)
                    where = f"its element is on a '{recorded}' page" if recorded else "not located"
                    lines.append(f"    step {entry.get('label', entry.get('step'))} [{entry.get('action')}] "
                                 f"{entry.get('description')}: {where}")

    return redact(prompts.fill("supervisor_pages", RULES=RULES, lines="\n".join(lines)), secrets)


def keyword_lines(parts, name):
    keyword = next((k for k in parts.get("keywords") or [] if k.get("name") == name), None)
    return [line.strip() for line in (keyword or {}).get("lines") or []][:MAX_LINES]


def generate_prompt(parts, step_plan, elements, secrets):
    plan_steps = {entry.get("step"): entry for entry in step_plan.get("steps") or []}
    locators = {loc["name"]: loc["selector"] for loc in parts.get("locators") or []}
    lines = []

    for step in parts.get("steps") or []:
        entry = plan_steps.get(step.get("step")) or {}
        body = keyword_lines(parts, step.get("keyword"))
        others = [] if entry.get("selected_key") else candidate_keys(entry)[:MAX_CANDIDATES]
        used = sorted(name for name in locators if any(re.search(rf"\b{re.escape(name)}\b", line) for line in body))
        lines.append(f"step {entry.get('label', step.get('step'))} [{step.get('action')}] "
                     f"{entry.get('description', '')}\n    calls {step.get('keyword')} (page {step.get('page')}) "
                     f"{' '.join(step.get('arguments') or [])}\n"
                     + "\n".join(f"      {line}" for line in body)
                     + "".join(f"\n      {name} = {locators[name]}" for name in used)
                     + "".join(f"\n    other    {elements.describe(key)}" for key in others))

    return redact(prompts.fill("supervisor_generate", RULES=RULES, lines="\n\n".join(lines)), secrets)


def run_prompt(result, step_plan, parts, elements, secrets):
    plan_steps = step_plan.get("steps") or []
    failing = next((s for s in result.get("steps") or [] if s.get("status") == "FAIL" and not s.get("in")),
                   next((s for s in result.get("steps") or [] if s.get("status") == "FAIL"), None))
    number = failing.get("step") if failing else None
    at = next((i for i, entry in enumerate(plan_steps) if entry.get("step") == number), None)
    context = plan_steps[max(0, at - 3):at + 1] if at is not None else plan_steps[-3:]
    keyword = (failing or {}).get("call") or next((s.get("keyword") for s in parts.get("steps") or []
                                                   if s.get("step") == number), None)
    lines = []

    for entry in context:
        line = (f"step {entry.get('label', entry.get('step'))} [{entry.get('action')}] "
                f"{entry.get('description')}: {entry.get('status')}{data_note(entry)} "
                f"{elements.describe(entry['selected_key'], entry.get('element')) if entry.get('selected_key') else ''}")
        for pre in entry.get("pre_actions") or []:
            line += f"\n    opens first ({pre.get('method')}) {elements.describe(pre.get('key'))}"
        if entry.get("step") == number:
            for key in [k for k in candidate_keys(entry) if k != entry.get("selected_key")][:MAX_CANDIDATES]:
                line += f"\n    other    {elements.describe(key)}"
        lines.append(line)

    failure = clip((result.get("failure") or {}).get("message") or (failing or {}).get("message") or "", 600)
    body = "\n".join(f"      {line}" for line in keyword_lines(parts, keyword)) + "\n\n" + "\n\n".join(lines)
    return redact(prompts.fill("supervisor_run", RULES=RULES, failure=failure, number=number, keyword=keyword,
                               lines=body), secrets)


# ============================================================
# Fixes (checked by code, then applied)
# ============================================================

def by_label(steps):
    return {str(step.get("label", step.get("step"))): step for step in steps}


def route_tie_dropped(files, label):
    """Drops the route's tie of a step (route.json); True when there was one."""

    if not files["route"].exists():
        return False
    route = load(files["route"])
    ties = route.get("crawl_bindings") or []
    kept = [tie for tie in ties if str(tie.get("step")) != str(label)]
    if len(kept) == len(ties):
        return False
    route["crawl_bindings"] = kept
    save(files["route"], route)
    return True


def bound_step_cleared(files, label, fields):
    """Clears fields of a step in the test case locate reads (test_case.bound.json); True when one was set."""

    if not files["bound"].exists():
        return False
    bound = load(files["bound"])
    step = by_label(bound.get("steps") or []).get(str(label))
    if step is None or not any(step.get(field) for field in fields):
        return False
    for field in fields:
        step.pop(field, None)
    save(files["bound"], bound)
    return True


def fix_unbind(finding, files, elements):
    """The route's tie of the step is dropped (route.json, and the bound test case when locate has read it)."""

    label = str(finding["step"])
    route = load(files["route"]) if files["route"].exists() else {}
    known = any(str(s.get("step")) == label for s in route.get("step_states") or []) or any(
        str(t.get("step")) == label for t in route.get("crawl_bindings") or [])
    dropped = route_tie_dropped(files, label)
    cleared = bound_step_cleared(files, label, ("element",))

    if dropped or cleared:
        return True, "the crawl route's tie dropped"
    if known or (files["bound"].exists() and by_label(load(files["bound"]).get("steps") or []).get(label)):
        return True, "already unbound"
    return False, "no such step"


def fix_unplace(finding, files, elements):
    """The route's page state of the step and its tie are dropped: the locator searches without them."""

    label = str(finding["step"])

    if not files["route"].exists():
        return False, "no route"

    route = load(files["route"])
    states = route.get("step_states") or []
    state = next((s for s in states if str(s.get("step")) == label), None)

    if state is None:
        return False, "the route placed no such step"

    if state.get("scan"):
        kept = {field: state.get(field) for field in ("page", "label", "n", "scan", "how")}
        route["step_states"] = [{"step": s["step"], "unplaced": kept} if s is state else s for s in states]
        save(files["route"], route)
        route_tie_dropped(files, label)
        bound_step_cleared(files, label, ("element", "route_scan"))
        return True, "the step's page state and tie dropped"

    return True, "already in no state"


def capabilities_of(plan):
    for page in plan.get("pages") or []:
        for component in page.get("components") or []:
            for capability in component.get("capabilities") or []:
                yield capability


def fix_rename(finding, files, elements):
    plan = load(files["plan"])
    old, new = finding["fix"].get("capability"), " ".join(str(finding["fix"].get("name") or "").split())
    names = {capability["name"] for capability in capabilities_of(plan)}

    if new in names and old not in names:
        return True, "already renamed"
    if old not in names:
        return False, f"no keyword '{old}'"
    if not re.fullmatch(r"[A-Za-z0-9&'$-]+(?: [A-Za-z0-9&'$-]+){1,5}", new):
        return False, f"'{new}' is not a keyword name of 2-6 words"
    if new in names:
        return False, f"'{new}' is another keyword"

    for capability in capabilities_of(plan):
        if capability["name"] == old:
            capability["name"] = new
    for mapping in plan.get("test_mapping") or []:
        if mapping.get("capability") == old:
            mapping["capability"] = new
    save(files["plan"], plan)

    return True, f"renamed to '{new}'"


def fix_use_capability(finding, files, elements):
    plan = load(files["plan"])
    steps = by_label(load(files["expanded"]).get("steps") or []) if files["expanded"].exists() else {}
    number = (steps.get(str(finding["step"])) or {}).get("step")
    mapping = next((m for m in plan.get("test_mapping") or [] if m.get("source_step") == number), None)
    target = finding["fix"].get("capability")
    other = next((m for m in plan.get("test_mapping") or [] if m.get("capability") == target), None)

    if mapping is None:
        return False, "the step is not in the plan"
    if mapping.get("capability") == target:
        return True, "already that keyword"
    if other is None:
        return False, f"no step uses '{target}'"
    if other.get("action_type") != mapping.get("action_type") or set(other.get("arguments") or {}) != set(
            mapping.get("arguments") or {}):
        return False, f"'{target}' takes another action or other arguments"

    mapping["capability"] = target
    save(files["plan"], plan)

    return True, f"uses '{target}'"


def fix_move_keyword(finding, files, elements):
    plan = load(files["plan"])
    name, target = finding["fix"].get("capability"), finding["fix"].get("name")
    pages = {page["name"]: page for page in plan.get("pages") or []}

    if target not in pages:
        return False, f"'{target}' is not one of the plan's pages"

    found = None

    for page in plan.get("pages") or []:
        for component in page.get("components") or []:
            for capability in component.get("capabilities") or []:
                if capability["name"] == name:
                    found = (page, component, capability)

    if found is None:
        return False, f"no keyword '{name}'"
    if found[0]["name"] == target:
        return True, f"already on '{target}'"

    page, component, capability = found
    component["capabilities"].remove(capability)
    if not component["capabilities"]:
        page["components"].remove(component)
    if not page["components"]:
        plan["pages"].remove(page)

    components = pages[target].setdefault("components", [])
    home = next((c for c in components if c.get("name") == target), None)
    if home is None:
        home = {"name": target, "capabilities": []}
        components.append(home)
    home["capabilities"].append(capability)
    save(files["plan"], plan)

    return True, f"moved from '{page['name']}' to '{target}'"


def locator_context(entry, step_plan, elements):
    """The locator's element-check state for the step - its page states and the forms the steps before it filled -
    held while the block runs (locator_agent.evidence_context: never another test's, BUG-84)."""

    import locator_agent

    filled = set()
    for before in step_plan.get("steps") or []:
        if before is entry:
            break
        if before.get("action_type") in locator_agent.TYPING_ACTIONS and before.get("element"):
            filled.update(locator_agent.form_keys(before["element"]))

    return locator_agent.evidence_context(elements.sources, elements.items, filled)


def fix_choose(finding, files, elements):
    import locator_agent

    step_plan = load(files["step_plan"])
    entry = by_label(step_plan.get("steps") or []).get(str(finding["step"]))
    key = finding["fix"].get("key")

    if entry is None:
        return False, "no such step"
    if not locator_agent.state_check_generated(entry):
        # Any element chosen would be checked only for being shown or for the value, passing whatever its state
        # or exactly when the value is wrongly shown (BUG-02).
        return False, f"{locator_agent.check_not_generated(entry)} is not generated yet"
    if entry.get("selected_key") == key:
        return True, "already chosen"
    if key not in candidate_keys(entry) or key not in elements.by_key:
        return False, f"{key} is not one of the step's candidates"

    element = elements.by_key[key]
    steps = step_plan["steps"]
    previous = next((s.get("scan") for s in reversed(steps[:steps.index(entry)]) if s.get("scan")), None)

    with locator_context(entry, step_plan, elements):
        accepted, why = locator_agent.evaluate_action_evidence(entry, element)
        if not accepted:
            return False, f"{key} fails the evidence check ({why})"
        in_time, late = locator_agent.check_timeline(element, previous)
        if not in_time:
            return False, f"{key} is {late}"
        scan = locator_agent.assign_scan(element, previous)
        reads = entry.get("action_type") in locator_agent.READ_ACTIONS and entry.get("data_value")
        anchor = locator_agent.item_anchor(element, entry) if reads else None

    entry.update({"status": "MATCH", "selected_key": key, "element": element, "scan": scan,
                  "reason": f"chosen by the supervisor: {finding['problem']}"})
    entry.pop("pre_actions", None)       # the earlier element's
    entry.pop("bound", None)

    if reads:
        entry["item_anchor"] = anchor
    entry.setdefault("warnings", []).append(f"supervisor: {finding['problem']} - {key} chosen")
    save(files["step_plan"], step_plan)

    return True, f"{key} chosen ({why})"


def fix_no_match(finding, files, elements):
    step_plan = load(files["step_plan"])
    entry = by_label(step_plan.get("steps") or []).get(str(finding["step"]))

    if entry is None:
        return False, "no such step"
    if entry.get("status") != "MATCH" or not entry.get("selected_key"):
        return True, f"already without an element ({entry.get('status')})"

    for field in ("selected_key", "element", "scan", "pre_actions", "bound"):
        entry.pop(field, None)
    entry.update({"status": "NO_MATCH", "reason": f"the supervisor: {finding['problem']}"})
    save(files["step_plan"], step_plan)

    return True, "no element"


def fix_drop_pre_action(finding, files, elements):
    step_plan = load(files["step_plan"])
    entry = by_label(step_plan.get("steps") or []).get(str(finding["step"]))
    key = finding["fix"].get("key")

    if entry is None:
        return False, "no such step"

    kept = [pre for pre in entry.get("pre_actions") or [] if pre.get("key") != key]

    if len(kept) == len(entry.get("pre_actions") or []):
        return True, f"no open-first click of {key}"

    if kept:
        entry["pre_actions"] = kept
    else:
        entry.pop("pre_actions", None)
    entry.setdefault("warnings", []).append(f"supervisor: open-first click {key} dropped - {finding['problem']}")
    save(files["step_plan"], step_plan)

    return True, f"open-first click {key} dropped"


APPLY = {"unbind": fix_unbind, "unplace": fix_unplace, "rename": fix_rename, "use_capability": fix_use_capability,
         "choose": fix_choose, "no_match": fix_no_match, "drop_pre_action": fix_drop_pre_action,
         "move_keyword": fix_move_keyword}


# ============================================================
# Learning: each applied fix is kept as a correction, verified by a live run that passes
# ============================================================
#
# learning_store.py keeps what the fixed stage got, what it decided and what the fix made it. A
# correction is shown to the local model (as a worked example for similar steps) only once a live
# run of the test passed with it in place (verify_fixes); an undone fix is never shown. Learning never
# stops a check: a store that cannot be written is a line on stderr.

def element_summary(element):
    """An element as an example shows it: its kind, label and section - no key, page or state (they are one
    build's)."""

    if not element:
        return "no element"
    kind = " ".join(dict.fromkeys(filter(None, (element.get("tag"), element.get("role"), element.get("type")))))
    label = first_field(element, ("text", "accessible_name", "placeholder"))
    section = element.get("section") or {}
    named = section.get("label") or section.get("heading") or ""
    where = (f" in {section.get('role') or 'section'} '{clip(named, 40)}'" if named
             else f" in {section['role']}" if section.get("role") else "")
    return f"{kind} '{clip(label)}'{where}"


def step_of(stage, finding, files):
    """The step a fix is about, as the fixed stage read it (the step plan's for locate, else the test case's)."""

    label = str(finding.get("step"))
    sources = (files["step_plan"], files["expanded"], files["bound"]) if stage == "locate" else (
        files["expanded"], files["bound"], files["data"])
    for source in sources:
        if source.exists():
            step = by_label(load(source).get("steps") or []).get(label)
            if step is not None:
                return step
    return None


def decision(stage, finding, files, elements):
    """What the stage decided for the fix's step, as a sentence (before a fix: the answer; after: the
    correction), or None when the step or its decision is not found."""

    fix = finding.get("fix") or {}
    label = str(finding.get("step"))

    if stage == "locate":
        if not files["step_plan"].exists():
            return None
        entry = by_label(load(files["step_plan"]).get("steps") or []).get(label)
        if entry is None:
            return None
        if entry.get("status") == "MATCH" and entry.get("selected_key"):
            text = element_summary(entry.get("element") or elements.by_key.get(entry["selected_key"]))
        else:
            text = f"no element ({entry.get('status')})"
        opened = [element_summary(elements.by_key.get(pre.get("key"))) for pre in entry.get("pre_actions") or []]
        return text + (f"; opened first by {', '.join(opened)}" if opened else "")

    if stage == "plan":
        step = step_of(stage, finding, files) or {}
        if not files["plan"].exists():
            return None
        mapping = next((m for m in load(files["plan"]).get("test_mapping") or []
                        if m.get("source_step") == step.get("step")), None)
        return f"keyword '{mapping.get('capability')}'" if mapping else None

    if stage == "pages":
        if not files["plan"].exists():
            return None
        for page in load(files["plan"]).get("pages") or []:
            for component in page.get("components") or []:
                if any(c.get("name") == fix.get("capability") for c in component.get("capabilities") or []):
                    return f"keyword '{fix.get('capability')}' on page '{page.get('name')}'"
        return None

    if stage == "route":
        route = load(files["route"]) if files["route"].exists() else {}
        state = next((s for s in route.get("step_states") or [] if str(s.get("step")) == label), None) or {}
        tie = next((t for t in route.get("crawl_bindings") or [] if str(t.get("step")) == label), None)
        text = f"page state of page '{state['page']}'" if state.get("scan") else "no page state"
        return text + (f"; tied to {element_summary(tie.get('element'))}" if tie else "; no tie")

    return None


def step_secrets(files):
    """The secret values of the test's steps and data (what a prompt hides), hidden from the store too."""

    steps = []
    for source in (files["expanded"], files["step_plan"]):
        if source.exists():
            steps += load(source).get("steps") or []
    data = (load(files["parts"]).get("data") if files["parts"].exists() else None) or {}
    return secret_values(steps, data)


def situation(stage, finding, files, elements):
    """(what the stage got, who decided): the step's text and action - a test-data value shown as its kind - and,
    for an element, the candidates it had."""

    step = step_of(stage, finding, files) or {}
    text = str(step.get("description") or "")
    value = step.get("data_value")
    if value and str(value) in text:
        text = text.replace(str(value), f"<{step.get('data_kind') or 'value'}>")
    got = {"step": text, "action": step.get("action")}
    decider = "code"
    if stage == "locate":
        got["candidates"] = [element_summary(elements.by_key.get(key)) for key in candidate_keys(step)][:MAX_CANDIDATES]
        decider = "model" if step.get("decisions") else "code"
    elif stage == "plan":
        decider = "model"
    return got, decider


def learn(stage, finding, files, elements, answered, out, build):
    """Keeps an applied fix as a provisional correction (learning_store.record_fix). Returns its id, or None."""

    try:
        import learning_store

        corrected = decision(stage, finding, files, elements)
        if not corrected or not answered or corrected == answered:
            return None
        got, decider = situation(stage, finding, files, elements)
        return learning_store.record_correction(
            Path(out).name, fix_id(finding), stage, got, answered, corrected, by="supervisor", decider=decider,
            reason=finding.get("problem") or "", build=build, secrets=step_secrets(files))
    except Exception as error:      # noqa: BLE001 - learning never stops a check
        print(f"  (the fix of step {finding.get('step')} is not kept for learning: {error})", file=sys.stderr)
        return None


def verify_fixes(out, proof, suite="generated_test", folder=None, step_results=None, inferred=(), published=None,
                 app=None, project=None):
    """
    After a live run of the test: each correction still in place in its outputs (the fixed stage decides now what
    the correction says) whose step passed is marked verified with the proof (learning_store.verify_run).
    step_results: {step label: result} of the run, whichever framework ran it; None: the whole run passed and
    nothing finer is known, so every correction in place counts. inferred: the labels whose result was read from
    their task's call, not observed (they do not verify). published: the application's folder the build published
    into (a rename is in place when its file carries the new name). app, project: the scope the run is of (its
    --framework APP; else the job's, learning_store.current_app / current_project): only that scope's corrections are
    looked at and verified. Returns the ids verified.
    """

    import learning_store

    files = paths(out, suite)
    found = []
    file = files["folder"] / "corrections.json"
    if file.exists():
        found += load(file).get("fixes") or []
    for check_file in sorted(files["folder"].glob("*.json")):
        if check_file.stem in STAGES:
            found += load(check_file).get("applied") or []

    known = learning_store.records(folder)
    elements = Elements(files["merged"])
    secrets = step_secrets(files)
    test, skip, in_place = Path(out).name, undone(files), {}
    for finding in found:
        fixed = FIX_STAGE.get(str((finding.get("fix") or {}).get("type")))
        rid = learning_store.find_id(test, fix_id(finding), folder, app, project)
        record = known.get(rid) or {}
        if not fixed or fix_id(finding) in skip or record.get("status") != "provisional" or rid in in_place:
            continue
        now = decision(fixed, finding, files, elements)
        if now and learning_store.hidden(now, secrets) == record.get("corrected"):
            in_place[rid] = finding.get("step")
    # A person's choices of an element (locator health, self-healing accepted): still written in the outputs.
    parts = load(files["parts"]) if files["parts"].exists() else {}
    for rid, record in known.items():
        if (record.get("by") == "person" and record.get("test") == test and record.get("status") == "provisional"
                and learning_store.of_scope(record, app, project)
                and record.get("place") and rid not in in_place
                and learning_store.in_place(record, parts, published)):
            in_place[rid] = learning_store.place_step(record, parts)
    return learning_store.verify_run(in_place, step_results, proof, folder, inferred, app, project)[0]


def fix_id(finding):
    """What identifies a fix for an undo: its step, type and key / names."""

    fix = finding.get("fix") or {}
    return "|".join(str(part or "") for part in (finding.get("step"), fix.get("type"), fix.get("key"),
                                                 fix.get("capability"), fix.get("name")))


def undone(files):
    file = files["folder"] / UNDO_FILE
    return {entry["fix"] for entry in (load(file).get("undone") or [])} if file.exists() else set()


def apply_finding(stage, finding, files, elements):
    """(applied, why) of one finding's fix."""

    kind = str((finding.get("fix") or {}).get("type") or "none")

    if kind == "none":
        return False, "no fix proposed"
    if fix_id(finding) in undone(files):
        return False, "undone by you (supervisor.py --undo): not applied again"
    if kind not in FIXES[stage]:
        known = "a known fix type" if kind in FIX_STAGE else "not a known fix type"
        return False, (f"fix type '{kind}' is {known}, but not one the {stage} check may propose "
                       f"({', '.join([*FIXES[stage], 'none'])}); nothing applied")

    try:
        return APPLY[kind](finding, files, elements)
    except (OSError, ValueError, KeyError) as error:
        return False, f"not applied: {error}"


# ============================================================
# One check
# ============================================================

def code_parts(model, framework=None):
    """
    A copy of the model with each reusable step's code lines ("lines") in the build's framework (framework_words):
    Robot's keyword lines from its publisher's parts (plugin_robot.robot_parts) for a framework its map has a writer
    of its own for, else the script framework's method body (plugin_script, its map's language).
    """

    import publish_engine
    framework = framework or framework_words.current()
    if publish_engine.writer_of(framework) == "RobotWriter":
        return robot_parts(model)
    import script_language
    amap = script_language.load(framework)
    parts = json.loads(json.dumps(model))
    kinds = {loc["name"]: loc.get("kind") for loc in parts.get("locators") or []}
    entries = {loc["name"]: (loc["name"], ()) for loc in parts.get("locators") or []}
    for keyword in parts.get("keywords") or []:
        if "ops" in keyword:
            try:
                keyword["lines"] = plugin_script.emit_keyword(keyword.get("params") or [], keyword["ops"], entries,
                                                              (), amap, kinds)[0]
            except (KeyError, LookupError, ValueError):
                keyword["lines"] = []           # shown without its body: the check still reads its step
    return parts


def prompt_for(stage, files, elements):
    """The stage's prompt in the build's framework's words (framework_words), or None when there is nothing to
    check."""

    prompt = stage_prompt(stage, files, elements)
    return prompts.sent(f"supervisor_{stage}", framework_words.fill(prompt)) if prompt else prompt


def stage_prompt(stage, files, elements):
    """The stage's prompt, or None when there is nothing to check."""

    expanded = load(files["expanded"]) if files["expanded"].exists() else {}
    # The test model with its code lines in the project's own framework (code_parts): what Claude reads of them.
    parts = code_parts(load(files["parts"])) if files["parts"].exists() else {}
    step_plan = load(files["step_plan"]) if files["step_plan"].exists() else {}
    secrets = secret_values((expanded.get("steps") or []) + (step_plan.get("steps") or []), parts.get("data"))

    if stage == "route":
        route = load(files["route"]) if files["route"].exists() else {}
        if not (route.get("step_states") or route.get("crawl_bindings")):
            return None
        # The test with its added checks (the route places those too), else as written.
        steps = next((load(file).get("steps") for file in (files["expanded"], files["data"]) if file.exists()), None) or []
        return route_prompt(route, steps, secrets | secret_values(steps))

    if stage == "plan":
        return plan_prompt(expanded.get("steps") or [], load(files["plan"]), secrets) if files["plan"].exists() else None

    if stage == "locate":
        return locate_prompt(step_plan, elements, secrets) if step_plan else None

    if stage == "pages":
        if not files["plan"].exists() or not step_plan:
            return None
        page_types = load(files["page_types"]) if files["page_types"].exists() else {}
        return pages_prompt(load(files["plan"]), step_plan, page_types, secrets)

    if stage == "generate":
        return generate_prompt(parts, step_plan, elements, secrets) if parts else None

    if stage == "run":
        result = load(files["run"]) if files["run"].exists() else {}
        if result.get("result") != "FAIL":
            return None
        return run_prompt(result, step_plan, parts, elements, secrets)

    return None


def schema_for(stage):
    """SCHEMA with the fix type limited to the types the stage may propose (prompts/fix_types.json) and "none"."""

    schema = copy.deepcopy(SCHEMA)
    kind = schema["properties"]["findings"]["items"]["properties"]["fix"]["properties"]["type"]
    kind["enum"] = [*FIXES.get(stage, ()), "none"]
    return schema


def ask(prompt, stage=None):
    """Claude's findings and the call's usage (model_backend raises ClaudeError)."""

    result = model_backend.claude_generate(prompt, schema_for(stage) if stage in FIXES else SCHEMA, ACTIVITY)
    model_usage.record(result, "supervisor", purpose=os.environ.get(model_usage.STAGE_ENV))
    answer = json.loads(result["response"])

    return answer.get("findings") or [], {
        "model": result.get("model"),
        "prompt_tokens": result.get("prompt_eval_count"),
        "output_tokens": result.get("eval_count"),
        "seconds": round((result.get("total_duration") or 0) / 1e9, 1),
    }


def step_label(value):
    """A finding's step as the pipeline labels it: "step 7" / "Step 7:" -> "7"."""

    return re.sub(r"^(?:step\s*)?", "", str(value or "").strip(), flags=re.I).strip(" :.")


def corrections(folder, build):
    file = Path(folder) / "corrections.json"
    data = load(file) if file.exists() else {}
    return data if data.get("build") == build else {"build": build, "fixes": []}


def safe_decision(stage, finding, files, elements):
    """decision(), or None when the stage's output cannot tell it."""

    try:
        return decision(stage, finding, files, elements) if stage else None
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return None


def undoes(earlier, finding, stage, before, after):
    """
    NEW-143: the last earlier fix of this build for the same step and stage output when this fix changes the step's
    decision back - that fix changed it from `after` to `before` - else None. A fix without both decisions known
    undoes nothing.
    """

    if before is None or after is None or before == after:
        return None
    prior = next((f for f in reversed(earlier or []) if str(f.get("step")) == str(finding.get("step"))
                  and FIX_STAGE.get((f.get("fix") or {}).get("type")) == stage), None)
    return prior if prior and prior.get("decided") == after and prior.get("now") == before else None


def check(stage, out, suite="generated_test", build=None, fresh=False, asker=None):
    """
    One stage's check: {"stage", "mode", "status", "findings", "applied",
    "rejected", "rerun_from", "call", "warning"} - also written to
    supervisor/<stage>.json.
    """

    files = paths(out, suite)
    result = {"stage": stage, "mode": mode(stage), "status": "off", "findings": [], "applied": [],
              "rejected": [], "rerun_from": None, "call": None, "warning": None, "not_reapplied": []}

    if result["mode"] == "off":
        return finish(result, files)

    elements = Elements(files["merged"])
    fixes = corrections(files["folder"], build)

    # This build's earlier fixes of this stage's output (the stage ran again). One that cannot be applied
    # again is reported (the stage's output then lacks it), never passed over in silence.
    for finding in fixes["fixes"]:
        if FIX_STAGE.get(finding["fix"]["type"]) == stage and fix_id(finding) not in undone(files):
            try:
                applied, why = APPLY[finding["fix"]["type"]](finding, files, elements)
            except (OSError, ValueError, KeyError) as error:
                applied, why = False, f"{type(error).__name__}: {error}"
            if not applied:
                result["not_reapplied"].append({**finding, "result": why})


    prompt = prompt_for(stage, files, elements)

    if prompt is None:
        result["status"] = "nothing to check"
        return finish(result, files)

    cache_file = files["folder"] / "cache.json"
    cache = load(cache_file) if cache_file.exists() else {}
    key = cache_key(stage, prompt)

    if key in cache and not fresh:
        findings, result["status"] = cache[key], "reused"
    else:
        config = model_backend.load_config()
        if model_backend.activity(ACTIVITY, config)["use"] != model_backend.CLAUDE:
            result.update(status="skipped", warning=f"the {ACTIVITY} activity is not set to Claude in "
                                                    f"{model_backend.config_file().name}: the stage is not supervised")
            return finish(result, files)
        if not model_backend.find_claude(config["claude"].get("command") or ""):
            result.update(status="skipped", warning="Claude Code CLI not found: the stage is not supervised")
            return finish(result, files)
        try:
            findings, result["call"] = (asker or (lambda text: ask(text, stage)))(prompt)
        except (model_backend.ClaudeError, ValueError) as error:
            result.update(status="skipped", warning=f"Claude did not check this stage: {error}")
            return finish(result, files)
        result["status"] = "checked"
        cache[key] = findings
        save(cache_file, latest(cache))

    for finding in findings:
        finding = {"step": step_label(finding.get("step")), "kind": clip(finding.get("kind"), 60),
                   "problem": clip(finding.get("problem"), 300), "fix": finding.get("fix") or {"type": "none"}}
        result["findings"].append(finding)

        if result["mode"] != "fix":
            continue

        fixed = FIX_STAGE.get(str(finding["fix"].get("type")))
        target = stage_output(fixed, files) if fixed else None
        before = digest(target) if target else None
        # What the stage decided before the fix: the "answered" of the correction the learning store keeps.
        decided = safe_decision(fixed, finding, files, elements)
        kept = Path(target).read_bytes() if target and Path(target).exists() else None
        applied, why = apply_finding(stage, finding, files, elements)
        changed = applied and digest(target) != before
        now = safe_decision(fixed, finding, files, elements) if changed else None
        prior = undoes(fixes["fixes"], finding, fixed, decided, now) if changed and kept is not None else None
        if prior:
            # NEW-143: it changes the step back to what an earlier round's fix changed it from - the output is put
            # back as it was, and the step is unsettled (the build report lists it as proposed, not applied)
            Path(target).write_bytes(kept)
            applied = changed = False
            why = (f"not applied: it undoes the fix of an earlier round for step {finding['step']} "
                   f"({prior.get('problem')}: {decided} -> {now}); the step is unsettled")
        (result["applied"] if applied else result["rejected"]).append(
            {**finding, "result": why, **({"unsettled": True} if prior else {})})

        if changed:
            fixes["fixes"].append({**finding, "decided": decided, "now": now})
            learn(fixed, finding, files, elements, decided, out, build)
            if stage in ("generate", "run"):
                # Its output is made from the fixed stage's: the build runs again from there.
                rerun = RERUN_FROM[fixed]
                if result["rerun_from"] is None or STAGE_ORDER.index(rerun) < STAGE_ORDER.index(result["rerun_from"]):
                    result["rerun_from"] = rerun

    if result["applied"]:
        save(files["folder"] / "corrections.json", fixes)
        # The verdict is the output's before its fixes: the fixed output is not cached with it, so a later build
        # with the fixed output has it checked (then reused), never the old problems reported again (BUG-75).

    if result["status"] == "checked":
        log_findings(result, out, build)
    return finish(result, files)


def latest(cache):
    """The cache's latest MAX_CACHED verdicts (a dict keeps its insertion order)."""

    return dict(list(cache.items())[-MAX_CACHED:])


STAGE_ORDER = ("expand", "route", "prune", "merge", "plan", "locate", "pages", "generate", "publish", "run")


def finish(result, files):
    # NEW-169: what is kept and shown of a check hides the test's secret values as its prompt did (a finding that
    # quotes one, a fix's result)
    try:
        secrets = step_secrets(files)
    except (OSError, ValueError, AttributeError):
        secrets = known_values()
    result.update(redact_data(result, secrets))
    missed = result.get("not_reapplied")
    if missed:
        # Said beside any other warning of the check (a skipped check still lacks the fix).
        text = (f"{len(missed)} earlier fix(es) of this stage could not be applied again: "
                + "; ".join(f"step {f.get('step')} {f['fix'].get('type')}: {f['result']}" for f in missed))
        result["warning"] = f"{result['warning']}; {text}" if result.get("warning") else text
    save(files["folder"] / f"{result['stage']}.json", result)
    return result


def log_findings(result, out, build):
    """Every finding, across builds (--repeats). A kind that repeats is not a rule to write in code: its applied
    fixes are kept as corrections (learn) and, once a passing run verifies them, shown to the local model."""

    try:
        log = findings_log()
        log.parent.mkdir(parents=True, exist_ok=True)
        applied = {(f["step"], f["kind"]) for f in result["applied"]}
        with open(log, "a", encoding="utf-8") as file:
            for finding in result["findings"]:
                file.write(json.dumps({
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "test": Path(out).name, "build": build,
                    "stage": result["stage"], "step": finding["step"], "kind": finding["kind"],
                    "problem": finding["problem"], "fix": finding["fix"].get("type"),
                    "applied": (finding["step"], finding["kind"]) in applied,
                }, ensure_ascii=False) + "\n")
    except OSError as error:
        print(f"  (supervisor findings not logged: {error})", file=sys.stderr)


def undo(out, step, suite="generated_test", stage=None, app=None, project=None):
    """
    Undoes the fixes of a step (of one stage's checks, or all): never
    applied again to this test, and the fixed stage's output is made
    again by the next build (its reuse is cleared); their learned
    corrections are rejected in the scope of the build that made out
    (build_common.kept_learning_scope: the application and project its
    report keeps), never another scope's. app, project: a person's own
    choice instead (--app, --project); outputs of a build that kept no
    scope fall back to the process's (QE_LEARNING_APP / QE_LEARNING_PROJECT,
    learning_store.current_app). Returns the fixes undone.
    """

    files = paths(out, suite)
    found = []

    for check_file in sorted(files["folder"].glob("*.json")):
        if check_file.stem not in STAGES + LEGACY_CHECKS or (stage and check_file.stem != stage):
            continue
        for finding in load(check_file).get("applied") or []:
            if str(finding.get("step")) == str(step):
                found.append(finding)

    if not found:
        return []

    file = files["folder"] / UNDO_FILE
    data = load(file) if file.exists() else {"undone": []}
    data["undone"] += [{"fix": fix_id(f), "stage": FIX_STAGE.get(f["fix"]["type"]), "problem": f.get("problem"),
                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")} for f in found]
    save(file, data)

    try:
        # An undone fix is never learned from: its correction is rejected in the learning store.
        import learning_store
        from build_common import kept_learning_scope
        kept = kept_learning_scope(out) or {}
        hint = "" if kept or app is not None else " (the build of these outputs kept none: name it with --app)"
        app = kept.get("app") if app is None else app
        project = kept.get("project") if project is None else project
        known = learning_store.records()
        ids = [rid for rid in (learning_store.find_id(Path(out).name, fix_id(f), None, app, project) for f in found)
               if rid in known]
        if ids:
            learning_store.reject(ids, "undone by a person (supervisor.py --undo)", None, app, project)
        else:
            print(f"no learned correction of these fixes in application "
                  f"'{learning_store.current_app(app) or '(none)'}' of project "
                  f"'{learning_store.current_project(project) or '(none)'}': the learning store is unchanged{hint}")
    except Exception as error:      # noqa: BLE001 - the undo itself is done
        print(f"  (the undone fixes are not marked in the learning store: {error})", file=sys.stderr)

    for fixed in {FIX_STAGE.get(f["fix"]["type"]) for f in found}:
        output = files.get(REBUILT.get(fixed) or "")
        if output is not None and output.exists():
            made = load(output)
            (made.get("metadata") or {}).pop("built_from", None)
            save(output, made)

    return found


def repeats(path=None):
    """[(count, stage, kind, example problem)] of the findings, most frequent first."""

    counts = {}

    for line in model_usage.read(path or findings_log()):
        entry = counts.setdefault((line.get("stage"), str(line.get("kind")).lower()), [0, line.get("problem")])
        entry[0] += 1

    return sorted(((n, stage, kind, example) for (stage, kind), (n, example) in counts.items()), reverse=True)


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Claude checks a stage's output and fixes it where allowed")
    parser.add_argument("stage", nargs="?", choices=STAGES)
    parser.add_argument("--out", type=Path, help="the test's generated folder")
    parser.add_argument("--suite", default="generated_test")
    parser.add_argument("--build")
    parser.add_argument("--fresh", action="store_true", help="ask again even when the stage's output is unchanged")
    parser.add_argument("--repeats", action="store_true", help="the findings seen most often, by kind")
    parser.add_argument("--undo", metavar="STEP", help="undo the fixes of this step (with --out; the stage optional)")
    parser.add_argument("--app", help="--undo: the application whose learned corrections are rejected (default: the "
                                      "one the build of --out kept)")
    parser.add_argument("--project", help="--undo: the project whose learned corrections are rejected (default: the "
                                          "one the build of --out kept)")
    args = parser.parse_args(argv)

    if args.undo:
        if not args.out:
            parser.error("--undo needs --out")
        found = undo(args.out, args.undo, args.suite, args.stage, args.app, args.project)
        for finding in found:
            print(f"undone: step {finding['step']} {finding['fix'].get('type')} - {finding.get('problem')}")
        print("the next build makes the fixed stage again without them" if found else "no applied fix of that step")
        return 0

    if args.repeats:
        for count, stage, kind, example in repeats():
            print(f"{count:>4}  {stage:<9} {kind:<36} e.g. {example}")
        return 0

    if not args.stage or not args.out:
        parser.error("a stage and --out are needed")

    result = check(args.stage, args.out, args.suite, args.build, args.fresh)
    print(json.dumps({k: result[k] for k in ("stage", "mode", "status", "warning")}, ensure_ascii=False))

    return 0


if __name__ == "__main__":
    sys.exit(main())
