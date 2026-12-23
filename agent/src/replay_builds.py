r"""
Replay builds: the same test cases built again from a crawl, build only (no run, nothing against the application),
by one source tree, with the supervisor off or on - to compare what the pipeline decides by itself.

A step's decisions (page, element key, state) are read back from each build's step_plan.json; compare() lists the
steps two builds decide differently.

evaluate() measures two replays (before, after) for quality and cost, per test and stage and in total (owner rule:
evaluations measure quality and cost, not pass/fail, with the same settings for both runs):

    quality   how well the steps were understood (plan: a capability and an action), placed (locate: an element
              found; pages: a page), automated (generate) and reused (plan: published keywords taken; a stage whose
              inputs were unchanged)
    cost      per stage: model calls, failed calls, tokens and seconds - local model and Claude apart - and the
              stage's own seconds. The local model's failed calls are logged by builds made since ARC-16 (a marker file,
              LOGGED_MARK, is kept beside the replay); an older build's are "not recorded" unless its log holds a
              local failure.

Each figure is given before, after and the difference. A figure a build did not record (an older build, a stage
that did not run) is written "not recorded" - never 0 - and listed. The settings each replay was built with are
kept beside it (replay_settings.json); two replays whose settings differ, or whose settings are not recorded, are
not compared unless asked (--allow-different-settings), and then with a warning at the top and the bottom.

learning measures what the project's verified corrections (learning_store.py) do: the same test cases built twice
with the same settings, learning off (no example shown) then on, each test never shown its own corrections
(HOLD_OUT_TEST: the measure is of what carries to other tests), only the corrections of the application built for
(--framework, required) shown and measured, and the two evaluated - the learning switch is the
one setting allowed to differ. Besides the figures above, plan and locate get, per test, how many of its verified
corrections the build now decides as corrected (corrections_held) and as first answered (mistakes_repeated).
The store and its verified corrections are part of the settings: a store that changed between the two builds is
a difference.

rules measures what a hand-written rule block is worth (RUL-08): the test cases built with every rule on, then once
per block with that block's switch off (RULE_BLOCKS: a setting of locator_agent.py or qe_common.py), each the same
settings otherwise; each "off" build starts from a copy of the "on" build, so only the stages the switch changes run
again (a stage's reuse covers its settings), and a reused stage's cost is the "on" build's (its inputs are the
same). Each block is evaluated against "on". With --reference (a folder of earlier builds, <test>/proven_elements.json:
the element each step acted on in a live run that passed), locate also gets proven_steps and correct: how many of
the build's steps have a proven element, and how many of them it located on that same element.

The test cases and their crawls: --crawl for all of them, or --cases, a JSON list of {"test_case", "crawl"} (tests of
several applications in one replay). Each test's interim files go to <out>/<test>; nothing is written to the tree's
own generated folder.

Usage:
    python agent\src\replay_builds.py build --tree <repo root> --out <folder> --supervise off|fix
                                            [--learning off|on] [--store <folder>]  TEST_CASE.json ...
    python agent\src\replay_builds.py compare <folder A> <folder B>
    python agent\src\replay_builds.py evaluate <before folder> <after folder> [--json <file>]
                                               [--allow-different-settings] [--store <folder>]
    python agent\src\replay_builds.py learning --tree <repo root> --out <folder> --crawl <crawl>
                                               [--store <folder>] [--json <file>]  TEST_CASE.json ...
    (every command that builds also takes --framework <app> and --framework-target <the framework map>: the builds
     publish into <out>/Apps, never into the project's framework)
    python agent\src\replay_builds.py rules --tree <repo root> --out <folder> --cases <cases.json>
                                            [--blocks name,...] [--reference <builds folder>] [--json <file>]
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def tree_python(tree):
    """The tree's own virtual environment's Python (AGENTS.md: never the global one), else this one's."""
    for candidate in (Path(tree) / ".venv" / "Scripts" / "python.exe", Path(tree) / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


STAGES = ("ROUTE", "PLAN", "LOCATE", "PAGES", "GENERATE", "RUN")
# The build's stages, in order (orchestrator.STAGE_NAMES without the run: a replay never runs).
BUILD_STAGES = ("expand", "route", "prune", "merge", "plan", "locate", "pages", "generate", "publish")
BACKENDS = ("local", "claude")
SETTINGS_FILE = "replay_settings.json"
LOGGED_MARK = "local_failures_logged"      # beside a replay built when every failed local call was logged
NOT_RECORDED = "not recorded"
LOCATED_STATUSES = ("MATCH", "NOT_REQUIRED", "PAGE_TEXT", "PAGE_STATE")     # orchestrator.LOCATED_STATUSES
NO_PAGE = ("", "Application", "Unplaced")
# Environment settings that change what a build decides (models, limits, the supervisor); never their secret values.
SETTING_PREFIXES = ("QE_", "OLLAMA_", "CLAUDE_", "ANTHROPIC_")
NOT_SETTINGS = {"QE_MODEL_USAGE_LOG", "QE_STAGE", "QE_MODEL_BUILD", "QE_AGENT_OVERRIDES", "QE_LEARNING_TEST"}
ENV_SECRET_WORDS = ("key",)     # beside the shared rule's words: an environment variable named ..._KEY holds a key
APPS_FOLDER = "Apps"                    # <out>/Apps: where a replay's builds publish
LEARNING_FILE = "learning_store.py"     # its settings in the overrides file
LEARNING_MODES = ("off", "on")
LEARNING_SWITCH = (LEARNING_FILE, "LEARNING")      # the one setting a learning replay varies
LEARNED_STAGES = ("plan", "locate")     # the stages shown verified corrections
TEST_CASE_NAME = "test_case.json"       # orchestrator.TEST_CASE_NAME: a test named by its folder
# The hand-written rule blocks a rules replay switches off one at a time: {block: (settings file, switch)}. Each
# switch is on by default (the behaviour as it was); see the files' "Rules that decide in code" sections. The
# RUL-08 replay (agent/eval/rul08) removed closest_by_code: no step decided otherwise without it.
RULE_BLOCKS = {
    "named_place": ("locator_agent.py", "RULE_NAMED_PLACE"),
    "value_cell": ("locator_agent.py", "RULE_VALUE_CELL"),
    "link_landing": ("locator_agent.py", "RULE_LINK_LANDING"),
    "word_stem": ("locator_agent.py", "RULE_WORD_STEM"),
    "place_phrases": ("qe_common.py", "RULE_PLACE_PHRASES"),
    "step_phrases": ("qe_common.py", "RULE_STEP_PHRASES"),
}
RULES_ON = "rules-on"
COST_FIGURES = ("seconds",) + tuple(f"{b}_{k}" for b in BACKENDS for k in ("calls", "failed_calls", "tokens",
                                                                             "seconds"))


def _learning():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import learning_store
    return learning_store


def test_name(test_case):
    """A test's name as the orchestrator gives it: its folder for a test_case.json, else the file's name."""

    path = Path(test_case)
    return path.resolve().parent.name if path.name == TEST_CASE_NAME else path.stem


def build_command(tree, test_case, out, crawl, framework, framework_target=None):
    """The orchestrator's build of one test, never run against the application: its interim files in
    <out>/<test> (not the tree's own generated folder), its published files in <out>."""

    command = [str(tree_python(tree)), str(Path(tree) / "agent" / "src" / "orchestrator.py"), "--test-case", str(test_case),
               "--run", "none", "--out", str(Path(out) / test_name(test_case)), "--output-dir", str(out),
               "--scans-dir", str(crawl)]
    if framework:
        if not framework_target:      # no framework is a default: the map is named, never assumed from a name
            raise ValueError("a replay that publishes (--framework) names the framework map it builds for (--framework-target)")
        # the framework's Apps folder is the replay's own (never the project's framework: the orchestrator's default)
        command += ["--apps-dir", str(Path(out) / APPS_FOLDER),
                    "--framework", framework, "--framework-targets", framework_target]
    return command


def overrides_file(out, supervise, learning=None, switches=None):
    """The settings file of a replay's builds: the supervisor's modes, and - for a learning replay - the learning
    switch, each test never shown its own corrections; switches: {file: {name: value}} (a rules replay's rule
    switch)."""

    path = Path(out) / "overrides.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"supervisor.py": {f"SUPERVISE_{s}": supervise for s in STAGES}}
    if learning is not None:
        data[LEARNING_FILE] = {"LEARNING": learning, "HOLD_OUT_TEST": True}
    for file, names in (switches or {}).items():
        data.setdefault(file, {}).update(names)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def store_state(store=None, app=None, project=None):
    """The learning store a replay's builds read and the verified corrections of the application they are built for
    (app: the replay's --framework; project: its builds' QE_LEARNING_PROJECT; the only ones its builds can be shown,
    learning_store.examples), as a digest: both modes of a learning replay must read the same."""

    learning = _learning()
    verified = sorted(f"{r.get('id')} {r.get('stage')} {r.get('corrected')}"
                      for r in learning.app_records(app or "", store, project))
    return {"folder": str(learning.store_dir(store).resolve()), "verified": len(verified),
            "verified_sha256": hashlib.sha256("\n".join(verified).encode("utf-8")).hexdigest()}


def _secret_setting(name):
    """Whether an environment setting holds a secret: the one shared rule (secret_values.is_secret_field) over its
    name, with ENV_SECRET_WORDS."""

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import secret_values
    return secret_values.is_secret_field(name, secret_values.secret_words() + list(ENV_SECRET_WORDS))


def settings_of(supervise, crawl, framework, overrides, env=None, store=None, framework_target=None):
    """What a replay is built with: its options, the overrides it sets, the environment's model settings and the
    learning store it reads."""

    env = os.environ if env is None else env
    named = {}
    for name in sorted(env):
        if name.startswith(SETTING_PREFIXES) and name not in NOT_SETTINGS:
            named[name] = "(set)" if _secret_setting(name) else env[name]
    if isinstance(crawl, dict):
        crawl = {test: str(Path(path).resolve()) for test, path in sorted(crawl.items())}
    elif crawl:
        crawl = str(Path(crawl).resolve())
    settings = {"supervise": supervise, "crawl": crawl or None,
                "framework": framework or None, "overrides": overrides, "environment": named,
                "learning_store": store_state(store, framework, env.get(_learning().PROJECT_ENV, ""))}
    if framework_target:
        settings["framework_target"] = framework_target
    return settings


def crawl_of(crawl, test_case):
    """The crawl a test is built from: crawl itself, or its entry in a {test: crawl} mapping."""

    return crawl.get(test_name(test_case)) if isinstance(crawl, dict) else crawl


def build(tree, out, supervise, test_cases, crawl, framework, learning=None, store=None, switches=None,
          framework_target=None, project=None):
    """Builds each test case; returns {test: {"seconds", "code"}}. Its settings are kept in SETTINGS_FILE.
    crawl: one crawl, or {test: crawl}; learning: "off" / "on" for a learning replay (else the project's own
    setting); store: the learning store's folder (else the project's); switches: rule switches set
    ({file: {name: value}}); project: the project whose learning records the builds keep and are shown (the portal's
    project id, as QE_LEARNING_PROJECT; None - this process's)."""

    overrides = overrides_file(out, supervise, learning, switches)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", QE_AGENT_OVERRIDES=str(overrides))
    if store:
        env[_learning().DIR_ENV] = str(Path(store).resolve())
    if project is not None:
        env[_learning().PROJECT_ENV] = str(project).strip()
    settings = settings_of(supervise, crawl, framework, json.loads(overrides.read_text(encoding="utf-8")), env,
                           store, framework_target)
    (Path(out) / SETTINGS_FILE).write_text(json.dumps(settings, indent=2), encoding="utf-8")
    (Path(out) / LOGGED_MARK).write_text("every failed local model call is in the model usage log", encoding="utf-8")
    done = {}
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_common import run_logged
    for test_case in test_cases:
        name = test_name(test_case)
        started = time.time()
        log = Path(out) / f"{name}.build.log"
        code = run_logged(log, build_command(tree, test_case, out, crawl_of(crawl, test_case), framework, framework_target),
                          env=env, append=False)
        done[name] = {"seconds": round(time.time() - started, 1), "code": code, "models": model_calls(out, name)}
        calls = done[name]["models"] or {}
        print(f"{name}: exit {code}, {done[name]['seconds']} s, {calls.get('calls', 0)} model calls, "
              f"{calls.get('total_tokens', 0)} tokens", flush=True)
    (Path(out) / "replay_summary.json").write_text(json.dumps(done, indent=2), encoding="utf-8")
    return done


def model_calls(out, test):
    """The model calls of a test's build (its <test>/logs/model_usage.jsonl): calls, tokens and seconds, by stage
    and by backend (local model, Claude); failed calls are counted too. None without a call."""

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import model_usage

    logs = [p for p in Path(out).rglob("model_usage.jsonl") if p.parent.name == "logs" and p.parent.parent.name == test]
    lines = [line for log in logs for line in model_usage.read(log)]
    logged = (Path(out) / LOGGED_MARK).exists()
    if not lines:
        return None
    grouped = {}
    for key, of in (("by_stage", lambda line: line.get("stage") or "-"), ("by_backend", lambda line: line.get("backend") or "local")):
        groups = {}
        for line in lines:
            groups.setdefault(of(line), []).append(line)
        grouped[key] = {name: model_usage.totals(group) for name, group in groups.items()}
    failed = {backend: sum(1 for line in lines if (line.get("backend") or "local") == backend
                           and line.get("done_reason") == "error") if failures_logged(lines, backend, logged) else None
              for backend in BACKENDS}
    # failed_calls: the failed calls the log records (Claude's; the local model's only when it logs them)
    return {**model_usage.totals(lines), "failed_calls": sum(n for n in failed.values() if n),
            "failed_calls_by_backend": {b: shown(n) for b, n in failed.items()}, **grouped}


def decisions(folder):
    """{test: {step label: (page, element key, route state)}} of the step plans under a replay folder."""

    result = {}
    for plan in Path(folder).rglob("step_plan.json"):
        test = plan.parent.name
        steps = json.loads(plan.read_text(encoding="utf-8")).get("steps") or []
        result[test] = {str(s.get("label", s.get("step"))): (s.get("page"), (s.get("element") or {}).get("key"),
                                                             s.get("scan")) for s in steps}
    return result


def compare(a, b):
    """Lines: per test, the steps decided differently, and the steps on no page in each."""

    first, second = decisions(a), decisions(b)
    lines = []
    for test in sorted(set(first) & set(second)):
        left, right = first[test], second[test]
        changed = [(label, left[label], right[label]) for label in left if label in right and left[label] != right[label]]
        unplaced = lambda d: sum(1 for page, _, _ in d.values() if not page or page == "Application")   # noqa: E731
        lines.append(f"{test}: {len(left)} steps, {len(changed)} decided differently, "
                     f"no page {unplaced(left)} -> {unplaced(right)}")
        lines += [f"    step {label}: {old} -> {new}" for label, old, new in changed]
    return lines


# ============================================================
# Evaluation: quality and cost per stage, before and after
# ============================================================

def _json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data


def test_folders(folder):
    """{test: its build folder} of a replay: each folder holding a run_report.json or a step_plan.json."""

    found = {}
    for name in ("run_report.json", "step_plan.json"):
        for path in Path(folder).rglob(name):
            found.setdefault(path.parent.name, path.parent)
    return found


def usage_lines(folder, report):
    """The model calls of the test's build (its logs/model_usage.jsonl, the report's build only), or None when the
    build recorded no usage (no log and no "model_usage" in its report)."""

    log = Path(folder) / "logs" / "model_usage.jsonl"
    lines = []
    if log.exists():
        for raw in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                lines.append(line)
    elif not (report and "model_usage" in report):
        return None
    # The report's build, else the log's latest (a log appends: a build started from a copy of another - a rules
    # replay's "off" build - holds the copied build's lines first, which are not this build's cost).
    build = (report or {}).get("build") or next((line["build"] for line in reversed(lines) if line.get("build")),
                                                None)
    if build and any(line.get("build") for line in lines):
        lines = [line for line in lines if line.get("build") == build]
    return lines


def failures_logged(lines, backend, logged=False):
    """Whether a build's log records that backend's failed calls: Claude's are (model_backend.py logs each with
    done_reason "error"), and the local model's in a build made with LOGGED_MARK (logged); an older build's local
    failures count only when its log holds a local failure line."""

    return backend == "claude" or logged or any((line.get("backend") or "local") == backend
                                      and line.get("done_reason") == "error" for line in lines)


def cost(lines, stage, logged=False):
    """{backend_calls, backend_failed_calls, backend_tokens, backend_seconds} of one stage's model calls (lines:
    the build's whole log). Failed calls the log does not record are None (not recorded), never 0."""

    out = {}
    for backend in BACKENDS:
        mine = [line for line in lines if (line.get("stage") or "-") == stage
                and (line.get("backend") or "local") == backend]
        out[f"{backend}_calls"] = len(mine)
        out[f"{backend}_failed_calls"] = (sum(1 for line in mine if line.get("done_reason") == "error")
                                          if failures_logged(lines, backend, logged) else None)
        out[f"{backend}_tokens"] = sum(line.get("total_tokens") or 0 for line in mine)
        out[f"{backend}_seconds"] = round(sum(line.get("seconds") or 0 for line in mine), 1)
    return out


def quality(stage, plan_steps, report, parts):
    """The stage's quality figures (None: not recorded)."""

    steps = plan_steps
    if stage == "plan":
        stage_report = (report or {}).get("stages", {}).get("plan") or {}
        return {
            "steps": len(steps) if steps is not None else None,
            "understood": None if steps is None else sum(
                1 for s in steps if s.get("capability") and (s.get("action_type") or "UNKNOWN") != "UNKNOWN"),
            "reused_keywords": len(stage_report["framework_reuse"]) if "framework_reuse" in stage_report else None,
        }
    if stage == "locate":
        return {"located": None if steps is None else sum(1 for s in steps if s.get("status") in LOCATED_STATUSES)}
    if stage == "pages":
        return {"placed": None if steps is None else sum(1 for s in steps if (s.get("page") or "") not in NO_PAGE)}
    if stage == "generate":
        if parts is None:
            return {"automated": None}

        def automated(step):
            comments = [str(((op.get("args") or [{}])[0] or {}).get("text", "")) for op in step.get("ops") or []
                        if op.get("op") == "comment"]
            return step.get("keyword") or step.get("task") if not step.get("not_automated") and not any(
                c.startswith("not automated") or " - not automated: " in c for c in comments) else False

        return {"automated": sum(1 for s in parts.get("steps") or [] if automated(s))}
    return {}


def learned(folder, stage, corrections):
    """
    {"corrections_held", "mistakes_repeated"} of a test's build for one stage: of the test's verified corrections
    of that stage (learning_store records), how many the build now decides as corrected and how many as the stage
    first answered (supervisor.decision reads the build's decision for the corrected step). None: not recorded.
    """

    mine = [r for r in corrections if r.get("test") == Path(folder).name and r.get("stage") == stage]
    if not mine:
        return {"corrections_held": None, "mistakes_repeated": None}
    import supervisor

    files = supervisor.paths(folder, "generated_test")
    elements = supervisor.Elements(files["merged"])
    held = repeated = 0
    for record in mine:
        step, kind, key, capability, name = (str(record.get("fix") or "").split("|") + [""] * 5)[:5]
        finding = {"step": step, "fix": {"type": kind, "key": key, "capability": capability, "name": name}}
        try:
            now = supervisor.decision(stage, finding, files, elements)
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            now = None
        held += now is not None and now == record.get("corrected")
        repeated += now is not None and now == record.get("answer")
    return {"corrections_held": held, "mistakes_repeated": repeated}


PROVEN_FILE = "proven_elements.json"    # run_repair.PROVEN_FILE: a live run's proven element per step


def proven_verdicts(plan_steps, proven_file):
    """{label: "correct" | "wrong" | "not located"} of a build's steps that have a passing live run's proven element
    (proven_file, run_repair.record_proven; the same label and wording, as apply_proven matches them): located on
    that element, located on another one, or not located on an element. None: not recorded (no proof, no step plan)."""

    data = _json(proven_file) if proven_file else None
    steps = (data or {}).get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, dict) or plan_steps is None:
        return None
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import run_repair

    verdicts = {}
    for step in plan_steps:
        label = str(step.get("label", step.get("step")))
        known = steps.get(label)
        if not known or known.get("text") != step.get("description") or step.get("derived_from"):
            continue
        element = step.get("element")
        if step.get("status") == "MATCH" and element:
            verdicts[label] = "correct" if run_repair.identity_of(element) == known.get("identity") else "wrong"
        else:
            verdicts[label] = "not located"
    return verdicts


def proven(plan_steps, proven_file):
    """{"proven_steps", "correct", "wrong"} of a build's steps against a passing live run's proven elements
    (proven_verdicts): the steps with a proven element, those of them located on that element, and those located on
    another element. None: not recorded (no proof, no step plan)."""

    verdicts = proven_verdicts(plan_steps, proven_file)
    if verdicts is None:
        return {"proven_steps": None, "correct": None, "wrong": None}
    values = list(verdicts.values())
    return {"proven_steps": len(values), "correct": values.count("correct"), "wrong": values.count("wrong")}


def wrong_moves(before, after, proven_file):
    """{"left_wrong", "entered_wrong"}: the labels of the proven steps the first build located on another element
    than the proven one that the second no longer locates (not located, or no longer the same step) - a wrong
    element dropped, nothing lost - and of those the first did not locate that the second locates on another
    element than the proven one - located, but nothing gained. before, after: the two build folders of one test."""

    def plan(folder):
        data = _json(Path(folder) / "step_plan.json")
        return (data or {}).get("steps") if isinstance(data, dict) else None

    first, second = proven_verdicts(plan(before), proven_file), proven_verdicts(plan(after), proven_file)
    if first is None or second is None:
        return {"left_wrong": [], "entered_wrong": []}
    return {"left_wrong": [label for label, verdict in first.items()
                           if verdict == "wrong" and second.get(label, "not located") == "not located"],
            "entered_wrong": [label for label, verdict in first.items()
                              if verdict == "not located" and second.get(label) == "wrong"]}


def measures(folder, corrections=None, reference=None):
    """{stage: {figure: value or None}} of one test's build folder; with corrections (the learning store's verified
    records), what plan and locate decide of them too; with reference (a folder of earlier builds), how many steps
    locate placed on the element a passing live run proved (proven)."""

    folder = Path(folder)
    report = _json(folder / "run_report.json")
    plan = _json(folder / "step_plan.json")
    plan_steps = (plan or {}).get("steps") if isinstance(plan, dict) else None
    parts = _json(folder / "generated_test.parts.json")
    lines = usage_lines(folder, report)
    logged = (folder / LOGGED_MARK).exists() or (folder.parent / LOGGED_MARK).exists()
    stages = (report or {}).get("stages") or {}
    out = {}
    for stage in BUILD_STAGES:
        entry = stages.get(stage)
        figures = {"seconds": entry.get("seconds") if isinstance(entry, dict) else None,
                   "stage_reused": (entry.get("note") == "reused") if isinstance(entry, dict) else None}
        figures.update(quality(stage, plan_steps, report, parts))
        if corrections is not None and stage in LEARNED_STAGES:
            figures.update(learned(folder, stage, corrections))
        if reference is not None and stage == "locate":
            figures.update(proven(plan_steps, Path(reference) / folder.name / PROVEN_FILE))
        if lines is None:
            figures.update({f"{b}_{k}": None for b in BACKENDS for k in ("calls", "failed_calls", "tokens", "seconds")})
        else:
            figures.update(cost(lines, stage, logged))
        out[stage] = figures
    return out


def models_used(folder):
    """The (backend, model) pairs a replay's builds called."""

    used = set()
    for log in Path(folder).rglob("model_usage.jsonl"):
        for raw in log.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and line.get("model"):
                used.add(f"{line.get('backend') or 'local'}: {line['model']}")
    return sorted(used)


def without_varied(settings, varied):
    """A copy of a replay's settings without the overrides it was meant to vary ((file, name) pairs)."""

    settings = json.loads(json.dumps(settings))
    for file, name in varied:
        entry = (settings.get("overrides") or {}).get(file)
        if isinstance(entry, dict):
            entry.pop(name, None)
            if not entry:
                settings["overrides"].pop(file)     # a file set only for the varied switch
    return settings


def varied_values(before, after, varied):
    """["LEARNING: off -> on"]: the values the replays were meant to differ by."""

    first, second = _json(Path(before) / SETTINGS_FILE) or {}, _json(Path(after) / SETTINGS_FILE) or {}
    value = lambda s, f, n: ((s.get("overrides") or {}).get(f) or {}).get(n, NOT_RECORDED)   # noqa: E731
    return [f"{name}: {value(first, file, name)} -> {value(second, file, name)}" for file, name in varied]


def settings_differences(before, after, varied=()):
    """(differences, not recorded): the settings two replays were built with that differ - their options, overrides,
    environment, learning store and the models their builds called. varied: (file, name) overrides meant to
    differ (a learning replay's switch), not counted."""

    first, second = _json(Path(before) / SETTINGS_FILE), _json(Path(after) / SETTINGS_FILE)
    missing = [str(Path(f) / SETTINGS_FILE) for f, s in ((before, first), (after, second)) if not isinstance(s, dict)]
    differences = []
    if not missing:
        first, second = without_varied(first, varied), without_varied(second, varied)
        for key in sorted(set(first) | set(second)):
            if key == "environment":
                env_a, env_b = first.get(key) or {}, second.get(key) or {}
                differences += [f"{name}: {env_a.get(name, NOT_RECORDED)} -> {env_b.get(name, NOT_RECORDED)}"
                                for name in sorted(set(env_a) | set(env_b)) if env_a.get(name) != env_b.get(name)]
            elif key == "crawl":
                if first.get(key) != second.get(key):
                    differences.append(f"crawl: {first.get(key)} -> {second.get(key)}")
            elif first.get(key) != second.get(key):
                differences.append(f"{key}: {json.dumps(first.get(key))} -> {json.dumps(second.get(key))}")
    models_a, models_b = models_used(before), models_used(after)
    if models_a and models_b and models_a != models_b:
        differences.append(f"models called: {', '.join(models_a)} -> {', '.join(models_b)}")
    return differences, missing


def difference(before, after):
    if before is None or after is None:
        return NOT_RECORDED
    if isinstance(before, bool) or isinstance(after, bool):
        return "same" if before == after else f"{before} -> {after}"
    return round(after - before, 1) if isinstance(after, float) or isinstance(before, float) else after - before


def shown(value):
    return NOT_RECORDED if value is None else value


def evaluate(before, after, allow_different=False, varied=(), store=None, reference=None, reused_cost=False):
    """
    {"settings": {"differences", "not_recorded", "compared", "varied"}, "tests": {test: {stage: {figure: {"before",
    "after", "difference"}}}}, "total": {stage: {figure: ...}}, "not_recorded": [...]} - see the module's docstring.
    With settings that differ or are not recorded, and not allow_different, "compared" is False and no test is
    measured. varied: the (file, name) overrides the two replays are meant to differ by (a learning replay's
    switch). store: the learning store's folder - its verified corrections are measured too (plan, locate).
    reference: a folder of earlier builds with proven elements (locate: proven_steps, correct, wrong; and per test
    "left_wrong": the labels of the proven steps "before" located on a wrong element and "after" no longer locates -
    a wrong element dropped, not a step lost; "entered_wrong": those "before" did not locate and "after" locates on
    a wrong element - located, nothing gained). reused_cost: "after"
    started from a copy of "before" - a stage it reused (inputs unchanged) costs what it cost in "before" (listed
    in "reused_cost").
    """

    differences, missing = settings_differences(before, after, varied)
    result = {"settings": {"differences": differences, "not_recorded": missing,
                           "compared": allow_different or not (differences or missing),
                           "varied": varied_values(before, after, varied) if varied else []},
              "tests": {}, "total": {}, "not_recorded": [], "only_in_one": [], "reused_cost": [],
              "left_wrong": {}, "entered_wrong": {}}
    if not result["settings"]["compared"]:
        return result
    corrections = None
    if store is not None:        # the replay's project's application's (its --framework): the only ones its builds were shown
        settings = _json(Path(before) / SETTINGS_FILE) or {}
        project = (settings.get("environment") or {}).get(_learning().PROJECT_ENV, "")
        corrections = _learning().app_records(settings.get("framework") or "", store, project)
    first, second = test_folders(before), test_folders(after)
    result["only_in_one"] = sorted(set(first) ^ set(second))
    totals = {}
    for test in sorted(set(first) & set(second)):
        a, b = measures(first[test], corrections, reference), measures(second[test], corrections, reference)
        for stage in BUILD_STAGES if reused_cost else ():
            if b[stage].get("stage_reused") is True and a[stage].get("stage_reused") is False:
                b[stage].update({figure: a[stage].get(figure) for figure in COST_FIGURES})
                result["reused_cost"].append(f"{test} {stage}")
        rows = {}
        for stage in BUILD_STAGES:
            rows[stage] = {}
            for figure in a[stage]:
                old, new = a[stage][figure], b[stage].get(figure)
                rows[stage][figure] = {"before": shown(old), "after": shown(new), "difference": difference(old, new)}
                for side, value in (("before", old), ("after", new)):
                    if value is None:
                        result["not_recorded"].append(f"{test} {stage} {figure} ({side})")
                if old is not None and new is not None and not isinstance(old, bool):
                    total = totals.setdefault(stage, {}).setdefault(figure, {"before": 0, "after": 0, "tests": 0})
                    total["before"] += old
                    total["after"] += new
                    total["tests"] += 1
        result["tests"][test] = rows
        if reference is not None:
            for kind, labels in wrong_moves(first[test], second[test], Path(reference) / test / PROVEN_FILE).items():
                if labels:
                    result[kind][test] = labels
    for stage, figures in totals.items():
        result["total"][stage] = {
            figure: {"before": round(t["before"], 1), "after": round(t["after"], 1),
                     "difference": difference(round(t["before"], 1), round(t["after"], 1)), "tests": t["tests"]}
            for figure, t in figures.items()}
    return result


def evaluation_lines(result):
    """The evaluation as text: a warning first and last when the settings differ, then per test and in total."""

    settings = result["settings"]
    warning = []
    if settings["differences"] or settings["not_recorded"]:
        what = "; ".join(settings["differences"] + [f"{NOT_RECORDED}: {m}" for m in settings["not_recorded"]])
        warning = [f"WARNING: THE TWO REPLAYS WERE NOT BUILT WITH THE SAME SETTINGS - the figures do not compare "
                   f"like with like: {what}"]
    if not settings["compared"]:
        return warning + ["Not compared: build both replays with the same settings, or pass "
                          "--allow-different-settings to compare them anyway."]
    lines = list(warning)
    if settings.get("varied"):
        lines.append("Varied on purpose (the only setting allowed to differ): " + "; ".join(settings["varied"]))

    def block(title, stages):
        out = [title]
        for stage in BUILD_STAGES:
            figures = stages.get(stage) or {}
            if not figures:
                continue
            cells = [f"{figure} {v['before']} -> {v['after']} ({v['difference']})" for figure, v in figures.items()]
            out.append(f"  {stage}: " + "; ".join(cells))
        return out

    for test, stages in result["tests"].items():
        lines += block(f"{test} (before -> after (difference))", stages)
    lines += block("Total over the tests with the figure recorded in both", result["total"])
    if result["only_in_one"]:
        lines.append(f"In one replay only (not compared): {', '.join(result['only_in_one'])}")
    if result.get("reused_cost"):
        lines.append(f"Reused in the second build, its cost taken from the first (inputs unchanged) "
                     f"({len(result['reused_cost'])}): " + "; ".join(result["reused_cost"]))
    if result["not_recorded"]:
        lines.append(f"Not recorded ({len(result['not_recorded'])}): " + "; ".join(result["not_recorded"]))
    return lines + warning


def learning(tree, out, supervise, test_cases, crawl, framework, store=None, framework_target=None, project=None):
    """
    The measure of learning: the test cases built with learning off (<out>/learning-off), then on
    (<out>/learning-on), with the same settings and store, each test never shown its own corrections; returns the
    evaluation of off against on (evaluate, the learning switch varied, the store's corrections measured).
    framework: the application built for, whose corrections alone are shown and measured (learning_store.app_records);
    project: the project they were learned in (build).
    """

    if not str(framework or "").strip():     # no application: nothing is shown, so nothing would be measured
        raise ValueError("a learning replay names the application its corrections are of (--framework)")
    folders = {mode: Path(out) / f"learning-{mode}" for mode in LEARNING_MODES}
    for mode in LEARNING_MODES:
        print(f"Learning {mode}: {folders[mode]}", flush=True)
        build(tree, folders[mode], supervise, test_cases, crawl, framework, learning=mode, store=store,
              framework_target=framework_target, project=project)
    return evaluate(folders["off"], folders["on"], varied=(LEARNING_SWITCH,),
                    store=store if store else _learning().store_dir())


# ============================================================
# Rules: each hand-written rule block off, against all on (RUL-08)
# ============================================================

QUALITY_FIGURES = ("understood", "reused_keywords", "located", "proven_steps", "correct", "wrong", "placed",
                   "automated")
# Quality figures where more is worse: a step located on another element than the one a passing live run proved
# (it still counts as located, so only this shows it).
WORSE_WHEN_HIGHER = ("wrong",)


def read_cases(path):
    """(test case files, {test: crawl}) of a --cases file: a JSON list of {"test_case", "crawl"}."""

    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = [str(entry["test_case"]) for entry in entries]
    return cases, {test_name(entry["test_case"]): str(entry["crawl"]) for entry in entries}


def seed(source, target, test_cases):
    """target starts as a copy of source's builds of these tests: the stages whose inputs stay the same are
    reused, never asked again."""

    for test_case in test_cases:
        name = test_name(test_case)
        if (Path(source) / name).is_dir() and not (Path(target) / name).exists():
            shutil.copytree(Path(source) / name, Path(target) / name)


GROUP_JOIN = "+"     # "a+b": blocks a and b switched off together, in one build


def rule_blocks(names=None):
    """The blocks to switch off, in RULE_BLOCKS' order (names: a part of them). A name "a+b" is a group: its
    blocks are switched off together in one build (a first pass over many blocks; a group that loses nothing
    needs no build of its blocks one by one), kept in the order given."""

    unknown = [part for name in names or () for part in name.split(GROUP_JOIN) if part not in RULE_BLOCKS]
    if unknown:
        raise ValueError(f"unknown rule block(s): {', '.join(unknown)} (known: {', '.join(RULE_BLOCKS)})")
    groups = [name for name in names or () if GROUP_JOIN in name]
    return [name for name in RULE_BLOCKS if not names or name in names] + groups


def block_switches(block):
    """({file: {switch: False}}, ((file, switch), ...)) of a block or a group of blocks ("a+b")."""

    switches, varied = {}, []
    for part in block.split(GROUP_JOIN):
        file, switch = RULE_BLOCKS[part]
        switches.setdefault(file, {})[switch] = False
        varied.append((file, switch))
    return switches, tuple(varied)


# The figures that fall by one when a step is no longer located (the step is then not placed nor automated
# either): a fall that only drops an element a passing live run proved wrong is no loss.
FALL_WITH_AN_UNLOCATED_STEP = {("locate", "located"), ("pages", "placed"), ("generate", "automated")}


def block_summary(result, compared_steps):
    """The short reading of one block's evaluation: the quality figures in total, the tests where one is lower with
    the block off and those where one is better, the cost in total, and the steps decided otherwise. A proven step
    that leaves a wrong element (result["left_wrong"]: located on another element than the proven one with the
    block on, not located with it off) is no loss: 'wrong' falls with it, and 'located', 'placed' and 'automated'
    are lower only by the steps beyond those. Alike, a proven step newly located on a wrong element
    (result["entered_wrong"]) is no gain: 'wrong' rises (a loss), and 'located', 'placed' and 'automated' are
    better only by the steps beyond those."""

    total = result.get("total") or {}
    dropped_wrong = result.get("left_wrong") or {}
    entered_wrong = result.get("entered_wrong") or {}
    quality, cost, lower, better = {}, {}, {}, {}
    for stage, figures in total.items():
        for figure, value in figures.items():
            if figure in QUALITY_FIGURES:
                quality[f"{stage}.{figure}"] = [value["before"], value["after"]]
            elif figure in COST_FIGURES:
                cost[f"{stage}.{figure}"] = [value["before"], value["after"]]
    for test, stages in (result.get("tests") or {}).items():
        excused = len(dropped_wrong.get(test) or ())
        hollow = len(entered_wrong.get(test) or ())
        for stage, figures in stages.items():
            for figure in QUALITY_FIGURES:
                value = figures.get(figure)
                change = value.get("difference") if value else None
                if not isinstance(change, (int, float)) or isinstance(change, bool) or not change:
                    continue
                worse = change > 0 if figure in WORSE_WHEN_HIGHER else change < 0
                text = f"{stage}.{figure} {value['before']} -> {value['after']}"
                if worse and (stage, figure) in FALL_WITH_AN_UNLOCATED_STEP and excused:
                    if -change <= excused:
                        better.setdefault(test, []).append(f"{text} (a wrong element dropped)")
                    else:
                        lower.setdefault(test, []).append(f"{text} ({excused} of it a wrong element dropped)")
                elif worse:
                    lower.setdefault(test, []).append(text)
                elif (stage, figure) in FALL_WITH_AN_UNLOCATED_STEP and hollow:
                    if change > hollow:
                        better.setdefault(test, []).append(f"{text} ({hollow} of it onto a wrong element)")
                else:
                    better.setdefault(test, []).append(text)
    for test, labels in dropped_wrong.items():
        better.setdefault(test, []).append(f"locate: step(s) {', '.join(labels)} no longer on a wrong element")
    return {"quality_on_off": quality, "cost_on_off": cost, "lower_with_the_rule_off": lower,
            "better_with_the_rule_off": better, "steps_decided_otherwise": compared_steps,
            "quality_loss": bool(lower), "compared": result["settings"]["compared"]}


def rules(tree, out, supervise, test_cases, crawl, framework, blocks=None, reference=None, store=None,
          keep_on=False, framework_target=None, project=None):
    """
    The measure of the hand-written rule blocks: the test cases built with every rule on (<out>/rules-on), then,
    per block, with its switch off (<out>/rules-off-<block>, started from a copy of the "on" builds); each block
    evaluated against "on" (the switch the one setting varied, reused stages costing what they cost in "on").
    keep_on: the "on" builds already in <out>/rules-on (with their settings file) are taken as they are, not built
    again - a long replay goes on in parts; their settings are still compared with each block's.
    Returns {"on": folder, "blocks": {block: {"switch", "evaluation", "summary"}}}.
    """

    on = Path(out) / RULES_ON
    if keep_on and (on / SETTINGS_FILE).is_file():
        print(f"All rules on, kept as built: {on}", flush=True)
    else:
        print(f"All rules on: {on}", flush=True)
        build(tree, on, supervise, test_cases, crawl, framework, store=store, framework_target=framework_target,
              project=project)
    report = {"on": str(on), "blocks": {}}
    for block in rule_blocks(blocks):
        switches, varied = block_switches(block)
        named = ", ".join(f"{file} {switch}" for file, switch in varied)
        off = Path(out) / f"rules-off-{block}"
        print(f"Rule block {block} off ({named} = false): {off}", flush=True)
        off.mkdir(parents=True, exist_ok=True)
        seed(on, off, test_cases)
        build(tree, off, supervise, test_cases, crawl, framework, store=store, switches=switches,
              framework_target=framework_target, project=project)
        evaluation = evaluate(on, off, varied=varied, reference=reference, reused_cost=True)
        report["blocks"][block] = {"switch": named, "evaluation": evaluation,
                                   "summary": block_summary(evaluation, compare(on, off))}
    return report


def rules_lines(report):
    """The rules replay as text: per block, its quality and cost on -> off and the tests that lose."""

    lines = [f"All rules on: {report['on']}"]
    for block, entry in report["blocks"].items():
        summary = entry["summary"]
        lines.append(f"Block {block} ({entry['switch']} off): "
                     + ("QUALITY LOWER with it off" if summary["quality_loss"] else "no quality figure lower")
                     + ("" if summary["compared"] else " - NOT COMPARED (settings differ)"))
        lines += [f"  quality {name}: on {on} -> off {off}" for name, (on, off) in summary["quality_on_off"].items()]
        lines += [f"  cost {name}: on {on} -> off {off}" for name, (on, off) in summary["cost_on_off"].items()
                  if on or off]
        lines += [f"  lower in {test}: {'; '.join(items)}" for test, items in summary["lower_with_the_rule_off"].items()]
        lines += [f"  better in {test}: {'; '.join(items)}"
                  for test, items in (summary.get("better_with_the_rule_off") or {}).items()]
        changed = [line for line in summary["steps_decided_otherwise"] if line.startswith("    ")]
        lines.append(f"  steps decided otherwise: {len(changed)}")
    return lines


def cases_of(parser, args):
    """(test case files, crawl: one or {test: crawl}) of a command's --cases or --crawl and test cases."""

    if args.cases:
        cases, crawls = read_cases(args.cases)
        return cases + list(args.test_cases or ()), (crawls if not args.crawl else
                                                      {**{test_name(t): args.crawl for t in args.test_cases or ()},
                                                       **crawls})
    if not args.crawl or not args.test_cases:
        parser.error("give --cases, or --crawl and the test cases")
    return args.test_cases, args.crawl


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def builder(name):
        command = sub.add_parser(name)
        command.add_argument("--tree", required=True)
        command.add_argument("--out", required=True)
        command.add_argument("--supervise", default="off", choices=("off", "fix"))
        command.add_argument("--crawl", help="the crawl of every test case (else --cases)")
        command.add_argument("--cases", help='a JSON list of {"test_case", "crawl"}: each test with its own crawl')
        command.add_argument("--framework", default="")
        command.add_argument("--framework-target", default=None,
                             help="the framework map the builds publish to (required with --framework)")
        command.add_argument("--store", help="the learning store's folder (else the project's)")
        command.add_argument("--project", help="the project whose learning records the builds keep and are shown "
                                               "(the portal's project id; else QE_LEARNING_PROJECT)")
        command.add_argument("test_cases", nargs="*")
        return command

    one = builder("build")
    one.add_argument("--learning", choices=LEARNING_MODES,
                     help="the learning switch, each test never shown its own corrections (else the project's)")
    four = builder("learning")
    four.add_argument("--json", help="also write the evaluation as JSON to this file")
    five = builder("rules")
    five.add_argument("--blocks", help=f"comma list of the rule blocks to switch off (default all: "
                                       f"{', '.join(RULE_BLOCKS)})")
    five.add_argument("--reference", help="a folder of earlier builds whose <test>/proven_elements.json say which "
                                          "element each step acted on in a live run that passed")
    five.add_argument("--json", help="also write every block's evaluation and summary as JSON to this file")
    five.add_argument("--keep-on", action="store_true",
                      help="take the 'on' builds already in <out>/rules-on as they are (a replay going on in parts)")
    two = sub.add_parser("compare")
    two.add_argument("a")
    two.add_argument("b")
    three = sub.add_parser("evaluate")
    three.add_argument("before")
    three.add_argument("after")
    three.add_argument("--json", help="also write the evaluation as JSON to this file")
    three.add_argument("--allow-different-settings", action="store_true",
                       help="compare replays built with other settings (or settings not recorded), with a warning")
    three.add_argument("--store", help="also measure the verified corrections of this learning store")
    three.add_argument("--reference", help="a folder of earlier builds with proven elements (locate: correct)")
    args = parser.parse_args(argv)
    if getattr(args, "framework", None) and not args.framework_target:
        parser.error("--framework needs --framework-target: the framework map the builds publish to")
    if args.command == "learning" and not args.framework.strip():
        parser.error("learning needs --framework: the application whose corrections are shown and measured")
    if args.command == "build":
        cases, crawl = cases_of(parser, args)
        build(args.tree, args.out, args.supervise, cases, crawl, args.framework, args.learning, args.store,
              framework_target=args.framework_target, project=args.project)
    elif args.command == "compare":
        print("\n".join(compare(args.a, args.b)))
    elif args.command == "rules":
        cases, crawl = cases_of(parser, args)
        try:
            blocks = rule_blocks([b.strip() for b in args.blocks.split(",") if b.strip()] if args.blocks else None)
        except ValueError as error:
            parser.error(str(error))
        report = rules(args.tree, args.out, args.supervise, cases, crawl, args.framework, blocks, args.reference,
                       args.store, args.keep_on, args.framework_target, args.project)
        print("\n".join(rules_lines(report)))
        if args.json:
            Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 0 if all(entry["summary"]["compared"] for entry in report["blocks"].values()) else 2
    else:
        if args.command == "learning":
            cases, crawl = cases_of(parser, args)
            result = learning(args.tree, args.out, args.supervise, cases, crawl, args.framework, args.store,
                              args.framework_target, args.project)
        else:
            result = evaluate(args.before, args.after, args.allow_different_settings, store=args.store,
                              reference=args.reference)
        print("\n".join(evaluation_lines(result)))
        if args.json:
            Path(args.json).write_text(json.dumps(result, indent=2), encoding="utf-8")
        return 0 if result["settings"]["compared"] else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
