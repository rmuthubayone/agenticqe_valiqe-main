"""
BDD flow editor (SH-14): Accept of a flow change in a BDD suite writes it
as BDD - a new Gherkin step in the feature file, just before the step that
failed, and its step definition at the end of the step definitions file
the failing call is in:

    features/cart.feature                       features/steps/cart_steps.py
      When the user agrees to the new terms  +    @behave.when("the user agrees to the new terms")
      When the user pays                          def selfheal_the_user_agrees_to_the_new_terms(context):
                                                      context.page.locator("id=agree").click()

For pytest-bdd (@pytest_bdd.when, the page fixture), behave (@behave.when,
context) and cucumber.js (require("@cucumber/cucumber").When, this.page).
The new step takes the failing step's kind (Given / When / Then; an And
or But takes the kind of the step it follows); its words are the
person's description, else the name of the steps. The module the
decorator comes from is imported when the file has no import of it.

Used when the answer knows its Gherkin step (feature file and line) and
config flow.bdd is "step"; otherwise (or "inline") the steps are written
as Playwright calls in the step definition (code_flow). Both files get a
backup; Undo puts both back.
"""

import re
from pathlib import Path

from selfheal.editors import code_flow, common


# ============================================================
# Configuration
# ============================================================

KINDS = ("given", "when", "then")
PYTEST_BDD, BEHAVE, CUCUMBER = "pytest-bdd", "behave", "cucumber"


def framework_of(text, language):
    """The BDD framework a step definitions file is for, from its imports; None for none."""

    if language == code_flow.PYTHON:
        if re.search(r"^\s*(?:from|import)\s+pytest_bdd\b", text, re.M):
            return PYTEST_BDD
        if re.search(r"^\s*(?:from|import)\s+behave\b", text, re.M):
            return BEHAVE
        return None
    return CUCUMBER if "@cucumber/cucumber" in text else None


def kind_of(lines, index, keyword):
    """given / when / then of the step at lines[index]: its keyword's, or (And / But / *) the step's before it."""

    keyword = str(keyword or "").strip().lower()
    if keyword in KINDS:
        return keyword
    for line in reversed(lines[:index + 1]):
        first = (line.strip().split() or [""])[0].lower()
        if first in KINDS:
            return first
        if first in ("scenario:", "background:", "example:", "scenario", "background", "example"):
            break
    return "given"


def words_of(answer):
    text = " ".join(str(answer.get("text") or "").split()) or str(answer.get("name") or "the new steps")
    return text.rstrip(".").replace('"', "'")


def slug(text):
    return re.sub(r"\W+", "_", text.lower()).strip("_")[:60] or "steps"


# ============================================================
# Where
# ============================================================

def bdd_target(answer, config):
    """{"feature", "feature_line", "indent", "kind", "words", "framework", "steps_file", ...} or {"error"}."""

    gherkin = answer.get("gherkin") or {}
    if (config.get("flow") or {}).get("bdd", "step") != "step":
        return {"error": "flow.bdd is inline"}
    if answer.get("reorder"):
        return {"error": "the steps are the definition's own next calls: the call is moved there"}
    feature, line = gherkin.get("feature"), gherkin.get("line")
    if not feature or not line or not Path(feature).is_file() or not str(feature).endswith(".feature"):
        return {"error": "the Gherkin step's place is not known"}
    inner = code_flow.flow_target(answer, config)
    if "error" in inner:
        return inner
    steps_file = Path(inner["file"])
    framework = framework_of(steps_file.read_text(encoding="utf-8"), inner["language"])
    if framework is None:
        return {"error": f"{steps_file.name} is not a step definitions file (pytest-bdd, behave, cucumber.js)"}
    from selfheal.flows import ends_in_new_tab
    if framework == PYTEST_BDD and ends_in_new_tab(answer.get("steps")):
        # A new step's definition gets the page fixture: the next steps would not see the new tab.
        return {"error": "the steps end in a new tab: written in the failing step's definition (inline)"}
    lines = code_flow.read_lines(feature)
    index = int(line) - 1
    if not 0 <= index < len(lines):
        return {"error": f"no line {line} in {Path(feature).name}"}
    text = lines[index].rstrip("\r\n")
    return {**inner, "feature": str(Path(feature).resolve()), "feature_line": int(line), "step_text": text.strip(),
            "step_indent": text[:len(text) - len(text.lstrip())],
            "kind": kind_of([l.rstrip("\r\n") for l in lines], index, gherkin.get("keyword")),
            "framework": framework, "bdd": True}


# ============================================================
# The code
# ============================================================

def definition_text(answer, target, config):
    """The step definition appended to the steps file (its lines, no line ends)."""

    words = words_of(answer)
    kind, framework = target["kind"], target["framework"]
    body_target = {**target, "indent": "    " if framework != CUCUMBER else "  "}
    body = code_flow.code_text({**answer, "text": None}, body_target, config)[1:]     # the calls, no header comment
    if framework == CUCUMBER:
        head = [f'require("@cucumber/cucumber").{kind.capitalize()}({code_flow.literal(words)}, async function () {{']
        return [""] + head + body + ["});"]
    owner = target["page"].split(".")[0]                # page (a pytest fixture) or context (behave)
    module = "pytest_bdd" if framework == PYTEST_BDD else "behave"
    return ["", "", f"@{module}.{kind}({code_flow.literal(words)})", f"def selfheal_{slug(words)}({owner}):"] + body


def feature_line(answer, target):
    return f"{target['step_indent']}{target['kind'].capitalize()} {words_of(answer)}"


# ============================================================
# Apply
# ============================================================

def add_definition(path, target, lines_to_add):
    lines = code_flow.read_lines(path)
    before = "".join(lines)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    text = before if before.endswith(("\n", "\r\n")) or not before else before + newline
    module = {PYTEST_BDD: "pytest_bdd", BEHAVE: "behave"}.get(target["framework"])
    if module and not re.search(rf"^import {module}\b", text, re.M):
        lines = text.splitlines(True)
        lines.insert(code_flow.import_at(lines), f"import {module}{newline}")
        text = "".join(lines)
    if target["language"] == code_flow.PYTHON and any("os.environ[" in line for line in lines_to_add) \
            and not re.search(r"^import os\b", text, re.M):
        lines = text.splitlines(True)
        lines.insert(code_flow.import_at(lines), f"import os{newline}")
        text = "".join(lines)
    after = text + newline.join(lines_to_add) + newline
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(after)
    return before, after


def add_step(path, target, line):
    lines = code_flow.read_lines(path)
    before = "".join(lines)
    index = target["feature_line"] - 1
    if index >= len(lines) or lines[index].strip() != target["step_text"]:
        raise ValueError(f"{Path(path).name}:{target['feature_line']} changed since the run: nothing was changed")
    newline = "\r\n" if lines[index].endswith("\r\n") else "\n"
    lines.insert(index, line + newline)
    after = "".join(lines)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(after)
    return before, after


def apply_bdd(answer, state_dir, config, root=None, record_id=None, target=None):
    """The new Gherkin step and its definition written (see the module docstring); common.changed's result of the
    steps file with "also": [the feature file's change] and "files". Raises ValueError."""

    target = target or bdd_target(answer, config)
    if "error" in target:
        raise ValueError(target["error"])
    if answer.get("answer") != "steps" or not answer.get("steps"):
        raise ValueError("this answer has no steps to write as a Gherkin step")
    steps_file, feature = Path(target["file"]), Path(target["feature"])
    definition = definition_text(answer, target, config)
    line = feature_line(answer, target)
    first = common.changed(steps_file, target["line"], lambda p: add_definition(p, target, definition), state_dir,
                           lambda: code_flow.check(steps_file, target, config, root),
                           {"record": record_id, "name": words_of(answer), "old": None,
                            "new": "\n".join(definition).strip()})
    if not first["ok"]:
        return first
    try:
        second = common.changed(feature, target["feature_line"], lambda p: add_step(p, target, line), state_dir,
                                lambda: (True, ""), {"record": record_id, "name": words_of(answer),
                                                     "old": target["step_text"], "new": line.strip()})
    except Exception:
        common.undo(first["id"], state_dir)
        raise
    if not second["ok"]:
        common.undo(first["id"], state_dir)
        return second
    return {**first, "also": [second["id"]], "files": [str(steps_file), str(feature)],
            "patches": [p for p in (first.get("patch"), second.get("patch")) if p],
            "diff": (first.get("diff") or "") + (second.get("diff") or "")}
