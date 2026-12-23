"""
When a stage's earlier result is reused: the inputs it was built from, the code the model stages' answers
depend on (MODEL_STAGE_CODE, the plan's part of the locator) and why a stage runs again.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import ast
import hashlib
import json
import os
from pathlib import Path

import prompts
from build_common import code_parts, file_hash, load, save

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "CODE_DIR",
    "OVERRIDES_ENV",
)


# ============================================================
# Reuse of a stage's earlier result
# ============================================================

def built_from(path):
    """
    The inputs a generated file was built from (its metadata
    "built_from", written by this orchestrator), or None.
    """

    try:
        return (load(path).get("metadata") or {}).get("built_from")
    except (OSError, ValueError, AttributeError):
        return None


def record_built_from(path, inputs):
    data = load(path)
    data.setdefault("metadata", {})["built_from"] = inputs
    save(path, data)


# The modules the model stages start from, and the data they read. The rest of the code a stage's answer depends on
# is not listed by hand: it is every module of this folder these import, transitively (import_closure, read from the
# source), so a module a stage starts using joins the key by itself (ARC-56).
MODEL_STAGE_ROOTS = ("local_Agent.py", "locator_agent.py", "qe_common.py",
                     # the framework's keywords offered in the plan's prompt
                     "framework_index.py", "script_index.py")
MODEL_STAGE_DATA = ("action_catalog.json",)


def import_closure(roots, code_dir, stop=()):
    """
    The module files (names such as "x.py") of code_dir that roots import, transitively, with the roots, in order:
    read statically, the "import" and "from ... import" statements anywhere in each source (a lazy import in a
    function counts). An import by name (importlib, __import__, a module named in a string) is not followed: no
    model-stage module uses one. A module in stop is listed but its own imports are not followed.
    """

    code_dir = Path(code_dir)
    found, todo = [], list(roots)

    while todo:
        name = todo.pop(0)

        if name in found or not (code_dir / name).is_file():
            continue

        found.append(name)

        if name in stop:
            continue

        try:
            tree = ast.parse((code_dir / name).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imported = [node.module.split(".")[0]]
            else:
                continue

            todo += sorted(f"{module}.py" for module in imported if f"{module}.py" not in found)

    return found


# Modules a model stage reads only a table of, with the data file of that table: in the key with it, but not followed
# into their own imports (no answer of a model stage depends on those). The locator's diagnoses take their next step
# from the run outcome table (locator_diagnose: run_outcome.failure_next, NEW-129); the rest of run_outcome gathers a
# failed run's facts from the run's and the crawl's code, which the locate stage does not run.
MODEL_STAGE_TABLES = {"run_outcome.py": "run_outcomes.json"}

# Code a model stage's answer depends on (with the action catalog and the tables it reads): derived from the import
# graph.
MODEL_STAGE_CODE = (*import_closure(MODEL_STAGE_ROOTS, Path(__file__).parent, stop=tuple(MODEL_STAGE_TABLES)),
                    *MODEL_STAGE_DATA, *MODEL_STAGE_TABLES.values())


# Files that read steps into checks, counts and paging besides the model stages' code. Their hashes are recorded
# apart (FINDING_CODE_KEY): a build recorded without them is still reused, one recorded with them finds elements
# again when one of them changed (GAP-45).
STEP_READING_CODE = ("verify_checks.py", "table_rows.py", "paging_steps.py")
FINDING_CODE_KEY = "step_reading_code_sha256"

# The prompts a stage sends (their id, version and text) and the model that answers (ARC-52): an answer made with
# other prompts or another model is not reused. Held only against a build that recorded it, as FINDING_CODE_KEY.
PROMPT_MODEL_KEY = "prompt_model"
PLAN_PROMPTS = ("plan_instructions",)
LOCATE_PROMPTS = ("locator_filter", "locator_decide", "locator_choose", "locator_reveal")


def prompt_model_input(prompt_ids, model):
    """{PROMPT_MODEL_KEY: {"prompts": {id: "version:hash of the text"}, "model": name}} for these prompts."""

    marks = {prompt_id: f"{prompts.version(prompt_id)}:"
                        f"{hashlib.sha256(prompts.text(prompt_id).encode('utf-8')).hexdigest()[:12]}"
             for prompt_id in prompt_ids}
    return {PROMPT_MODEL_KEY: {"prompts": marks, "model": model}}


def prompt_model_changes(before, now):
    """Why the prompts or the model differ from a build that recorded them: [] when they are the same or it did
    not record them."""

    if not isinstance(before, dict) or not isinstance(now, dict):
        return []
    reasons = [f"the prompt {prompt_id} changed (version or text)"
               for prompt_id in sorted(set(now.get("prompts") or {}) & set(before.get("prompts") or {}))
               if (before.get("prompts") or {}).get(prompt_id) != now["prompts"][prompt_id]]
    if before.get("model") != now.get("model"):
        reasons.append(f"the local model changed ({before.get('model')} -> {now.get('model')})")
    return reasons


# The plan (local_Agent.py) uses a few of the locator's functions: only
# those, with what they use, are its input. A change elsewhere in the
# locator does not plan again.
PLAN_USES_PART_OF = {"locator_agent.py": "local_Agent.py"}

# What the plan depends on: the closure again, not following into a file it uses only part of.
_PLAN_MODULES = import_closure(MODEL_STAGE_ROOTS, Path(__file__).parent, stop=(*PLAN_USES_PART_OF, *MODEL_STAGE_TABLES))
PLAN_CODE = (*_PLAN_MODULES, *MODEL_STAGE_DATA,
             *(data for module, data in MODEL_STAGE_TABLES.items() if module in _PLAN_MODULES))

# Why a stage runs again, by the input that changed.
INPUT_NAMES = {
    "test_case_sha256": "the test case changed",
    "element_names_sha256": "the crawl route's element names changed",
    "mapping_sha256": "the plan's step mapping changed",
    "merged_sha256": "the merged scans changed",
    "corrections_sha256": "the data decisions (data_decisions.json) changed",
    "data_config_sha256": "the test data settings changed",
    "crawl_sha256": "the crawl changed",
    "gap_pages": "Pages for gaps was turned on",
    "framework_keywords_sha256": "the framework's keywords on the test's pages changed",
    "settings_sha256": "the agent settings of the stage changed",
    "learning_sha256": "the verified corrections shown to the model changed (learning_store.py)",
}


def settings_input(files):
    """{"settings_sha256": ...} of the agent settings (QE_AGENT_OVERRIDES) that change these files' constants, or {}
    when none does (BUG-06: a build with other settings reused the answers of the old ones). With no settings
    overridden nothing is added, so the builds made before keep being reused."""

    path = os.environ.get(OVERRIDES_ENV)
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    mine = {name: data[name] for name in sorted(files) if isinstance(data, dict) and data.get(name)}
    if not mine:
        return {}
    return {"settings_sha256": hashlib.sha256(json.dumps(mine, sort_keys=True, default=str).encode("utf-8")).hexdigest()}


def code_hashes():
    return {name: file_hash(CODE_DIR / name) for name in MODEL_STAGE_CODE}


def step_reading_hashes():
    """{file name: hash} of the step-reading files that exist; {} when none, so no key is recorded."""

    return {name: file_hash(CODE_DIR / name) for name in STEP_READING_CODE if (CODE_DIR / name).exists()}


def plan_code_hashes():
    hashes = {name: file_hash(CODE_DIR / name) for name in PLAN_CODE}

    for name, user in PLAN_USES_PART_OF.items():
        del hashes[name]
        hashes[f"{name}#plan"] = used_code_hash(CODE_DIR / name, CODE_DIR / user)

    return hashes


def used_definitions(module, user):
    """
    (the definitions of module that user imports, with the definitions they use in turn - {name: [nodes]} -, every
    top-level statement that is not a definition), or None when user imports all of module ("*").
    """

    body = [node for part in code_parts(module) for node in ast.parse(part.read_text(encoding="utf-8")).body]
    names = set()

    for node in ast.parse(Path(user).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ImportFrom) and node.module == Path(module).stem:
            names |= {alias.name for alias in node.names}

    if "*" in names:
        return None

    definitions = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Assign, ast.AnnAssign, ast.AugAssign)
    defined = {}
    always = []

    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.setdefault(node.name, []).append(node)
        elif isinstance(node, definitions):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]

            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name):
                        defined.setdefault(name.id, []).append(node)
        elif not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            always.append(node)

    used, todo = set(), sorted(names)

    while todo:
        name = todo.pop()

        if name in used or name not in defined:
            continue

        used.add(name)
        todo += [n.id for node in defined[name] for n in ast.walk(node) if isinstance(n, ast.Name)]

    return {name: defined[name] for name in sorted(used)}, always


def used_code_hash(module, user):
    """
    Hash of the code of module that user imports: the imported
    definitions, the definitions they use in turn, and every top-level
    statement that is not a definition (imports, setup). Compared as
    code: line numbers and comments change nothing.
    """

    found = used_definitions(module, user)

    if found is None:
        return file_hash(module)

    used, always = found
    parts = [ast.dump(node) for node in always]
    parts += [ast.dump(node) for name in sorted(used) for node in used[name]]

    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def plan_settings_input(files):
    """
    settings_input of the plan: of a file the plan uses only part of (PLAN_USES_PART_OF), only the settings of the
    names it uses - a setting of the locator's own steps (a rule switch of Find elements) plans nothing again, one
    the plan reads does.
    """

    path = os.environ.get(OVERRIDES_ENV)
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    mine = {}
    for name in sorted(files):
        entry = data.get(name)
        if not entry or name not in PLAN_CODE:
            continue
        if name in PLAN_USES_PART_OF and isinstance(entry, dict):
            found = used_definitions(CODE_DIR / name, CODE_DIR / PLAN_USES_PART_OF[name])
            if found is not None:
                entry = {key: value for key, value in entry.items() if key in found[0]}
                if not entry:
                    continue
        mine[name] = entry
    if not mine:
        return {}
    return {"settings_sha256": hashlib.sha256(json.dumps(mine, sort_keys=True, default=str).encode("utf-8")).hexdigest()}


def changed_inputs(before, inputs):
    """
    Why a file built from the inputs `before` cannot be reused now: []
    when nothing it depends on changed. A code hash recorded for a whole
    file still counts while that file is unchanged (plans made before
    the plan hashed only the locator code it uses).
    """

    if not before:
        return ["no earlier result"]

    reasons = [
        INPUT_NAMES.get(key, f"{key} changed")
        for key in sorted((set(before) | set(inputs)) - {"code_sha256", FINDING_CODE_KEY, PROMPT_MODEL_KEY})
        if before.get(key) != inputs.get(key)
    ]
    reasons += prompt_model_changes(before.get(PROMPT_MODEL_KEY), inputs.get(PROMPT_MODEL_KEY))
    # Only a build that recorded the step-reading files is held to them (one recorded before is reused).
    old_reading = before.get(FINDING_CODE_KEY)
    if isinstance(old_reading, dict):
        now = inputs.get(FINDING_CODE_KEY) or {}
        changed = [name for name in sorted(old_reading) if name in now and old_reading[name] != now[name]]
        if changed:
            reasons.append("code changed: " + ", ".join(changed))
    old_code = before.get("code_sha256") or {}
    code = []

    for name, digest in (inputs.get("code_sha256") or {}).items():
        whole = name.split("#")[0]

        if old_code.get(name) != digest and old_code.get(whole) != file_hash(CODE_DIR / whole):
            code.append(whole)

    if code:
        reasons.append("code changed: " + ", ".join(code))

    return reasons


def reused(context, stage, path, inputs):
    """
    True (and reported) when path was built from these inputs: the
    model stages answer the same at temperature 0, so asking again
    gives nothing new. --fresh asks again anyway. When the stage runs
    again, why is printed and kept in the report (stages.<stage>.rerun).
    """

    if context["args"].fresh:
        reasons = ["--fresh: asked to run it again"]
    else:
        reasons = changed_inputs(built_from(path), inputs)

    if reasons:
        context["report"]["stages"][stage] = {
            "seconds": 0, "log": str(context["logs"] / f"{stage}.log"), "rerun": reasons,
        }
        print(f"  [{stage}] runs again: {'; '.join(reasons)}")
        return False

    context["report"]["stages"][stage] = {"seconds": 0, "status": "OK", "note": "reused"}
    print(f"  [{stage}] ... ok (inputs unchanged, {Path(path).name} reused)")

    return True


def mapping_hash(plan_file):
    """
    Hash of the plan's step mapping (the pages stage rewrites the rest
    of the file).
    """

    mapping = load(plan_file).get("test_mapping", [])

    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode("utf-8")).hexdigest()


def plan_view_hash(path):
    """The test case as Plan steps reads it, hashed: without the crawl's examples and the session Identify pages adds."""

    case = load(path)
    case.pop("session", None)
    for step in case.get("steps") or []:
        if isinstance(step, dict):
            step.pop("data_example", None)
    return hashlib.sha256(json.dumps(case, sort_keys=True, default=str).encode("utf-8")).hexdigest()
