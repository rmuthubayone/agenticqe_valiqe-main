"""
Plain log: the build's and run's log in words a test lead reads. The
orchestrator prints these lines beside its own technical ones; the
platform's job page shows them, and nothing here changes what the
pipeline does.

Two kinds of line:

    "» "   PLAIN: what a stage found or decided, in test terms ("Find
           elements: elements found for 9 of 21 steps; 12 not found yet").
           A stage with nothing to say writes none: its chip on the job
           page already shows that it ran and how long it took, so time,
           model tokens and file names are not repeated here. At the end
           of a test: one summary line (result, steps, corrections, model
           use, time, output).
    "!! "  ATTENTION: one thing a person should look at, as
           "!! <kind> [<stage title>] <text>", kind one of
               failed   the build or run stopped / failed: why, what to do
               warning  needs a look: a step without its element, a finding
                        the supervisor could not fix, a publish warning
               fixed    corrected by the supervisor or healed in the run
           The job page lists them in "Needs attention", above the log; a
           test's warning and failed items are replaced when the test is
           built again in the same job ("» Building <test>").

    stage_line(titles, stage, entry, facts, again)   one stage's line, or None
    stage_facts(stage, report, paths, ...)           what the stage found (text) or None
    supervisor_items(result, titles)                 a supervisor check's attention lines
    test_lines(report, titles, name)                 the end of a test: summary + attention
    discovery_line(round)                            one discovery round
"""

import json
import re
from pathlib import Path

import run_outcome
from run_results import run_entry


# ============================================================
# Configuration
# ============================================================

PLAIN = "» "                  # starts every plain line; the job page's Simple log keeps these
ATTENTION = "!! "             # starts every attention line; the job page's "Needs attention" lists these
KINDS = ("failed", "warning", "fixed")
MAX_TEXT = 220                # characters of a reason or a message in a line
MAX_ATTENTION = 300           # characters of the advice in an attention item ("What to do: ...")
MAX_ATTENTION_LINE = 800      # characters of a whole attention item (what, evidence, what to do)
MAX_NAMES = 6                 # page names listed in a line before "…"
LOCATED = ("MATCH", "PAGE_TEXT", "PAGE_STATE")      # a step with its element (NOT_REQUIRED: needs none)
NOT_AUTOMATED = "not automated"                     # the comment robot_generator writes for a step without an element


# ============================================================
# Small helpers
# ============================================================

def clip(text, limit=MAX_TEXT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def tokens(count):
    """12345 -> '12.3k tokens'; small numbers as they are."""

    count = int(count or 0)
    return f"{count / 1000:.1f}k tokens" if count >= 10000 else f"{count:,} tokens"


def duration(seconds):
    seconds = float(seconds or 0)
    if seconds < 60:
        return f"{seconds:.1f}s" if seconds < 10 else f"{seconds:.0f}s"
    return f"{int(seconds // 60)}m {int(seconds % 60):02d}s"


def plural(count, word, many=None):
    return f"{count} {word if count == 1 else many or word + 's'}"


def step_list(labels):
    """[12, 14, 15, 16, '18.1'] -> 'steps 12, 14–16, 18.1'; one -> 'step 12'."""

    labels = [str(label) for label in labels]
    if not labels:
        return ""
    numbers = [int(label) for label in labels if label.isdigit()]
    others = [label for label in labels if not label.isdigit()]
    runs, start, previous = [], None, None
    for number in sorted(set(numbers)):
        if start is None:
            start = previous = number
            continue
        if number == previous + 1:
            previous = number
            continue
        runs.append((start, previous))
        start = previous = number
    if start is not None:
        runs.append((start, previous))
    parts = [f"{a}" if a == b else f"{a}, {b}" if b == a + 1 else f"{a}–{b}" for a, b in runs] + others
    return ("step " if len(labels) == 1 else "steps ") + ", ".join(parts)


def page_name(name):
    """'shop_retail_login-page' / 'login-page' -> 'login page' (a crawl folder or page type, readable)."""

    name = str(name or "")
    name = re.sub(r"^[a-z0-9]+(?:_[a-z0-9]+)*_(?=[a-z0-9-]+$)", "", name) if "_" in name and "-" in name else name
    return name.replace("-", " ").replace("_", " ").strip()


def names(items):
    items = list(items)
    shown = ", ".join(items[:MAX_NAMES])
    return shown + (", …" if len(items) > MAX_NAMES else "")


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) if path and Path(path).exists() else None
    except (OSError, ValueError):
        return None


def attention(kind, where, text):
    """An attention line: '!! warning [Find elements] steps 14–16: ...'."""

    return f"{ATTENTION}{kind} [{str(where or '').replace(']', ')')}] {clip(text, MAX_ATTENTION_LINE)}"


def usage_text(claude, local):
    """'Claude 6.4k tokens · local model 1,353 tokens' - what a model was asked for; '' when neither was used."""

    parts = []
    if claude and claude.get("calls"):
        parts.append(f"Claude {tokens(claude['total_tokens'])}")
    if local and local.get("calls"):
        parts.append(f"local model {tokens(local['total_tokens'])}")
    return " · ".join(parts)


# ============================================================
# One stage
# ============================================================

def stage_line(titles, stage, entry, facts=None, again=False):
    """
    The line after a stage: "» Find elements: elements found for 9 of 21 steps; 12 not found yet",
    or None when the stage has nothing to say (its chip shows that it ran, was reused, and its time).
    """

    title = titles.get(stage, stage)
    entry = entry or {}
    if entry.get("status") in ("FAILED", "TIMEOUT"):
        return f"{PLAIN}{title} failed"
    if entry.get("note") == "reused" or not facts:
        return None
    return f"{PLAIN}{title}{' (again, after a correction)' if again else ''}: {facts}"


def stage_facts(stage, report, paths, logs=None, language=None):
    """What the stage found or decided, in test terms; None when it has nothing to say."""

    paths = paths or {}
    maker = FACTS.get(stage)
    return maker(report or {}, paths, logs, language) if maker else None


def expand_facts(report, paths, logs, language):
    checks = load(paths.get("checks")) or {}
    added = [c for c in checks.get("expected_result_checks") or [] if c.get("added")]
    if not added:
        return None
    where = step_list([c.get("label") for c in added if c.get("label")])
    return f"{plural(len(added), 'check')} added from the expected results" + (f" ({where})" if where else "")


def route_facts(report, paths, logs, language):
    pages = []
    for state in report.get("step_states") or []:
        name = page_name(state.get("page"))
        if name and name not in pages:
            pages.append(name)
    if pages:
        text = f"the test goes through {plural(len(pages), 'crawled page')}: {names(pages)}"
    elif report.get("scans"):
        text = f"{plural(len(report['scans']), 'page scan')} to build from"
    else:
        return None
    missing = report.get("steps_not_crawled") or []
    if missing:
        text += f"; {step_list(missing)} {'is' if len(missing) == 1 else 'are'} on no crawled page"
    return text


def merge_facts(report, paths, logs, language):
    merged = load(paths.get("merged")) or {}
    elements = merged.get("elements") or []
    if not elements:
        return None
    sources = (merged.get("metadata") or {}).get("sources") or []
    text = f"{plural(len(elements), 'element')}" + (f" from {plural(len(sources), 'page state')}" if sources else "")
    bound = report.get("crawl_bound") or []
    if bound:
        text += f"; {plural(len(bound), 'step')} already tied to {'its' if len(bound) == 1 else 'their'} element by the crawl"
    return text


def plan_facts(report, paths, logs, language):
    plan = load(paths.get("plan")) or {}
    mapping = plan.get("test_mapping") or []
    if not mapping:
        return None
    methods = {m.get("capability") for m in mapping if m.get("capability")}
    return f"{plural(len(mapping), 'step')} planned as {plural(len(methods), 'page method')}"


def locate_facts(report, paths, logs, language):
    steps = (load(paths.get("step_plan")) or {}).get("steps") or []
    need = [s for s in steps if s.get("status") != "NOT_REQUIRED"]
    if not need:
        return None
    found = [s for s in need if s.get("status") in LOCATED]
    reused = ((report.get("stages") or {}).get("locate") or {}).get("steps_reused") or 0
    # GAP-08: steps unchanged since the last build keep their element.
    again = f" ({reused} reused from the last build, unchanged)" if reused else ""
    if len(found) == len(need):
        return f"elements found for all {plural(len(need), 'step')} that act on one{again}"
    return (f"elements found for {len(found)} of {plural(len(need), 'step')}; {len(need) - len(found)} not found "
            f"yet{again}")


def pages_facts(report, paths, logs, language):
    plan = load(paths.get("plan")) or {}
    counts = []
    for page in plan.get("pages") or []:
        count = sum(len(c.get("capabilities") or []) for c in page.get("components") or [])
        if count:
            counts.append(f"{page.get('name')} {count}")
    if not counts:
        return None
    return f"methods on {plural(len(counts), 'page')}: {names(counts)}"


def generate_facts(report, paths, logs, language):
    suite = paths.get("suite")
    parts = load(Path(suite).with_suffix(".parts.json")) if suite else None
    if not parts:
        return None
    steps = parts.get("steps") or []
    keywords = parts.get("keywords") or []
    pages = {k.get("page") for k in keywords if k.get("page")}
    waiting = sum(1 for step in steps if any(
        str(((op.get("args") or [{}])[0] or {}).get("text", "")).startswith(NOT_AUTOMATED)
        for op in step.get("ops") or [] if op.get("op") == "comment"))
    text = (f"{f'written in {language}: ' if language else ''}{plural(len(steps), 'step')} calling "
            f"{plural(len(keywords), 'method')} on {plural(len(pages), 'page')}")
    if waiting:
        text += f"; {plural(waiting, 'step')} left as {'a placeholder' if waiting == 1 else 'placeholders'} until " \
                f"{'its' if waiting == 1 else 'their'} element is found"
    return text


def published_files(logs):
    """(files the framework publisher wrote, its warnings) from <logs>/publish.log."""

    log = Path(logs) / "publish.log" if logs else None
    if not log or not log.exists():
        return [], []
    files, warnings = [], []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("WARNING:"):
            warnings.append(line[len("WARNING:"):].strip())
        elif line.startswith("  ") and re.search(r"[\\/]", line) and "." in line.rsplit("\\", 1)[-1]:
            files.append(line.strip())
    return files, warnings


def publish_facts(report, paths, logs, language):
    files, _ = published_files(logs)
    final = paths.get("final_suite")
    if not files:
        return f"published {Path(str(final)).name}" if final else None
    kinds = {"test": 0, "page file": 0, "locator file": 0}
    for file in files:
        low = file.replace("\\", "/").lower()
        if "/locators/" in low or low.endswith(".locators.json"):
            kinds["locator file"] += 1
        elif "/tests/" in low or low.endswith((".spec.ts", ".robot")):
            kinds["test"] += 1
        elif "/pages/" in low:
            kinds["page file"] += 1
    counts = [plural(n, kind) for kind, n in kinds.items() if n]
    return f"{', '.join(counts) or plural(len(files), 'file')} written" \
        + (f" (the test: {Path(str(final)).name})" if final else "")


def run_facts(report, paths, logs, language):
    robot = run_entry(report)
    if not robot.get("result"):
        return None
    if robot["result"] == "PASS":
        counts = robot.get("step_counts") or {}
        return "passed" + (f": {plural(sum(counts.values()), 'step')} ran" if counts else "")
    failure = robot.get("failure") or {}
    if failure.get("label"):
        return f"failed at step {failure['label']}" + (f" ({failure['keyword']})" if failure.get("keyword") else "")
    return robot["result"].lower()


FACTS = {"expand": expand_facts, "route": route_facts, "merge": merge_facts, "plan": plan_facts,
         "locate": locate_facts, "pages": pages_facts, "generate": generate_facts, "publish": publish_facts,
         "run": run_facts}


# ============================================================
# The supervisor's checks
# ============================================================

def supervisor_items(result, titles):
    """A supervisor check's attention lines: each finding fixed, or left for a person (a check's own warning
    is in the build's supervisor warnings, said once from there)."""

    where = titles.get(result.get("stage"), result.get("stage"))
    fixed = {(f.get("step"), f.get("kind")): f.get("result") for f in result.get("applied") or []}
    lines = []
    for finding in result.get("findings") or []:
        key = (finding.get("step"), finding.get("kind"))
        problem = clip(finding.get("problem"), 300)
        if key in fixed:
            lines.append(attention("fixed", where, f"step {finding.get('step')}: {problem} → {fixed[key]}"))
        else:
            lines.append(attention("warning", where, f"step {finding.get('step')}: {problem} (the supervisor "
                                                     "could not fix it)"))
    return lines


# ============================================================
# The end of a test
# ============================================================

def result_sentence(report, titles):
    """The test's result in a few words."""

    robot = run_entry(report)
    partial = report.get("partial") or {}
    failure = report.get("failure") or {}

    kept = report.get("published_kept") or {}
    if report.get("error") and kept:
        return (f"FAILED at step {kept['failed_step']} - the published script was kept (it runs steps "
                f"1-{kept['runs_until']} of {kept['of']}); nothing new was published")
    if report.get("error") and partial.get("suite"):
        ran = f", which ran: {partial['run']}" if partial.get("run") else ""
        return (f"STOPPED - steps 1-{partial['until_step']} of {partial['of']} were built and published{ran}; "
                f"step {partial['failed_step']} and later were left out")
    if report.get("error"):
        stage = titles.get(failure.get("stage"), failure.get("stage") or "the build")
        return f"FAILED in '{stage}'"
    if robot.get("result") == "PASS":
        # An added check (an expected result) no element shows is left as a comment: nothing ran for it, so
        # the pass does not cover it - said here, not only in the step counts.
        left = [str(x.get("label") or x.get("step")) for x in robot.get("steps") or []
                if str(x.get("status") or "").upper().replace("_", " ") in ("NOT BUILT", "NOT RUN")]
        if left:
            return f"PASSED, but {plural(len(left), 'step')} not checked ({', '.join(left[:5])})"
        return "PASSED"
    if robot.get("result"):
        failed = robot.get("failure") or {}
        result = {"FAIL": "FAILED"}.get(robot["result"], robot["result"])
        return result + (f" at step {failed['label']}" if failed.get("label") else "")
    return "BUILT - not run"


def steps_text(report):
    """'23 steps: 9 with their element, 12 not found, 2 need none'; '' without a step summary."""

    steps = report.get("steps") or []
    if not steps:
        return ""
    found = sum(1 for s in steps if s.get("status") in LOCATED)
    none = sum(1 for s in steps if s.get("status") == "NOT_REQUIRED")
    missing = len(steps) - found - none
    parts = [f"{found} with {'its' if found == 1 else 'their'} element"]
    if missing:
        parts.append(f"{missing} not found")
    if none:
        parts.append(f"{none} need{'s' if none == 1 else ''} none")
    return f"{plural(len(steps), 'step')}: " + ", ".join(parts)


def summary_line(report, titles, name):
    """The one line closing a test."""

    parts = [steps_text(report)]
    supervision = report.get("supervisor") or {}
    fixed = sum(len(check.get("applied") or []) for check in supervision.get("checks") or [])
    if fixed:
        parts.append(f"{plural(fixed, 'correction')} by the supervisor")
    # ARC-54 (3): no accepted-fix rule here. These are run_heal's heals (the build's own repair): a person never
    # accepts them as a learning record (nothing on this path calls learning_store.record_chosen_element; they are
    # written into the build, which is then built again), so none can be a step that passes with an accepted fix.
    heals = (report.get("heals") or {}).get("heals") or []
    if heals:
        parts.append(f"{plural(len(heals), 'step')} healed in the run")
    claude = report.get("claude_usage") or {}
    local = ((report.get("model_usage") or {}).get("by_backend") or {}).get("local") or {}
    parts.append(usage_text(claude, local) or "no model asked")
    if report.get("seconds"):
        parts.append(duration(report["seconds"]))
    outputs = report.get("outputs") or {}
    suite = (report.get("partial") or {}).get("suite") or (outputs.get("final_suite") if not report.get("error") else None)
    if suite:
        parts.append(f"output {Path(str(suite)).name}")
    return f"{PLAIN}{name or Path(str(report.get('out') or '')).name}: {result_sentence(report, titles)} - " \
           + " · ".join(p for p in parts if p)


def reason_and_next(report):
    """(why it stopped, what to do) in plain words, or (None, None) when it did not stop."""

    failure = report.get("failure") or {}
    step = next((s for s in failure.get("steps") or [] if s.get("blocking")), None) or \
        next(iter(failure.get("steps") or []), None)

    if step and step.get("cause"):
        return clip(step["cause"]), clip(step.get("suggestion"))
    if report.get("error"):
        return clip(report["error"]), None

    robot_failure = run_entry(report).get("failure") or {}
    if robot_failure.get("message"):
        return clip(robot_failure["message"]), None
    return None, None


def failure_item(report, titles):
    """The attention line of a failed build or run: what failed, why, what to do; None when it did not fail."""

    robot = run_entry(report)
    if not report.get("error") and robot.get("result") in (None, "PASS"):
        return None
    stage = (report.get("failure") or {}).get("stage") if report.get("error") else "run"
    where = titles.get(stage, stage or "Build")
    continued = (report.get("partial") or {}).get("suite") and (report.get("partial") or {}).get("run") == "PASS"
    kind = report.get("failure_type")
    if kind:
        then = kind.get("next")
        if kind.get("type") == "page" and continued:
            # The built steps ran: a discovery run (the Runner's rounds) can capture the page the left-out step needs.
            then = "if a discovery run follows, let it capture the next page; otherwise crawl or record that page"
        nxt = run_outcome.action_words(report.get("next_action")) if not report.get("error") else ""
        if nxt:
            # NEW-124: a failed run's one outcome - Rebuild, Rerun, Find and fix - and its reason (run_outcomes.json);
            # a report written before NEW-129 stored its kind's next step instead
            then = nxt
        # The advice is never cut: the explanation and the evidence are shortened instead.
        text = f"{kind['title']}" + (f" at step {kind['step']}" if kind.get("step") else "") + f": {clip(kind['what'], 200)}"
        if kind.get("evidence"):
            text += f" Evidence: {clip(kind['evidence'], 160)}."
        if then:
            text += f" What to do: {clip(then, MAX_ATTENTION)}"
        return attention("failed", where, text)
    why, then = reason_and_next(report)
    if not why:
        return None
    if then and continued:
        then = f"if a discovery run follows, let it capture the next page; otherwise {then[0].lower()}{then[1:]}"
    return attention("failed", where, why + (f" What to do: {then}" if then else ""))


TEST_CASE = "test case"        # a diagnosis's fix_in (locator_diagnose.FIX_TEST_CASE)


def missing_step_items(report, titles):
    """The steps without their element, grouped by the same cause: one warning per cause."""

    groups = {}
    for step in report.get("steps") or []:
        if step.get("status") in LOCATED or step.get("status") == "NOT_REQUIRED":
            continue
        diagnosis = step.get("diagnosis") or {}
        cause = diagnosis.get("cause") or step.get("reason") or "no element found"
        key = (diagnosis.get("fix_in"), cause, diagnosis.get("suggestion"))
        groups.setdefault(key, []).append(step)
    lines = []
    for (fix_in, cause, suggestion), steps in groups.items():
        text = f"{step_list([s.get('label', s.get('step')) for s in steps])}: no element - {clip(cause, 200)}"
        evidence = (steps[0].get("diagnosis") or {}).get("evidence")
        if len(steps) == 1 and evidence:
            text += f" ({clip(evidence, 160)})"
        if fix_in == TEST_CASE:
            # NEW-129: never advice to change the test case - the outcome table's next step for a step the build
            # cannot read (what the diagnosis stores too; a report written before it kept a writing hint)
            text += f". What to do: {run_outcome.failure_next('wording')}"
        elif suggestion:
            text += f". What to do{f' (in the {fix_in})' if fix_in else ''}: {suggestion}"
        lines.append(attention("warning", titles.get("locate", "Find elements"), text))
    return lines


def test_lines(report, titles, name=None):
    """The lines closing a test: its summary line, then what needs a person's attention."""

    lines = [summary_line(report, titles, name)]
    failed = failure_item(report, titles)
    if failed:
        lines.append(failed)
    lines += missing_step_items(report, titles)
    for failed_step in (report.get("stages") or {}).get("plan", {}).get("failed_steps") or []:
        if not failed_step.get("blocking"):
            lines.append(attention("warning", titles.get("plan", "plan"),
                                   f"step {failed_step['step']}: {failed_step.get('cause')}"
                                   + (f" What to do: {failed_step['suggestion']}" if failed_step.get("suggestion") else "")))
    robot = run_entry(report)
    for warning in robot.get("warnings") or []:
        lines.append(attention("warning", titles.get("run", "run"), warning))
    # ARC-54 (3): run_heal heals have no accepted fix to settle (see summary_line); the portal self-healing path does.
    heals = report.get("heals") or {}
    for heal in heals.get("heals") or []:
        lines.append(attention("fixed", titles.get("run", "run"),
                               f"step {heal.get('label')} healed in the run: {heal.get('old')} → {heal.get('new')}"
                               + (f" ({heal['why']})" if heal.get("why") else "")))
    for miss in heals.get("failed") or []:
        lines.append(attention("warning", titles.get("run", "run"),
                               f"step {miss.get('label')} could not be healed: {miss.get('why')}"))
    return lines


# ============================================================
# Discovery
# ============================================================

def next_line(action):
    """A failed run's next action (NEW-124): "» What to do next: Rebuild - <reason>"; "" for none."""

    if not isinstance(action, dict) or not action.get("title"):
        return ""
    return f"{PLAIN}What to do next: {action['title']} - {clip(action.get('reason'), MAX_ATTENTION)}"


def discovery_line(decision):
    """One discovery round: "» Discovery round 2 - step 6 failed: ... (building again)"."""

    number = decision.get("round")
    where = f"step {decision['label']} " if decision.get("label") else ""
    state = {"PASS": "passed", "FAIL": "failed"}.get(decision.get("result"), str(decision.get("result") or "ended").lower())
    action = "building again" if decision.get("next") else "stopped"
    return f"{PLAIN}Discovery round {number} - {where}{state}: {clip(decision.get('why'))} ({action})"
