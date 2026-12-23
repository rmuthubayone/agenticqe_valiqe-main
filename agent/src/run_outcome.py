"""
What a failed run should do next (NEW-124): Rebuild, Rerun or Find and fix, with a one-line reason from the run's own
evidence. The mapping is data, run_outcomes.json - one table the run, the portal and the report read; this module
only gathers the facts and picks the first rule whose evidence holds.

    Rebuild       the run learned something the code does not have: a page saved with no heal or repair, a step
                  healed in a failed run, pages on the test's route changed since its last build
    Rerun         the code is fine and the cause has passed: the run timed out, the application was down for a
                  moment, a test this one needs (its test case names it) has run since
    Find and fix  a person acts: the application answered differently, the data already changed (a disabled
                  control), the test data was refused, signing in or the setup failed - saying what to look at,
                  never "change the test case"; and any evidence that settles nothing

The facts come from the run's report (facts_of: the failure, its kind by the existing rules - run_repair.FAILURE_KINDS
and the discovery round's kind - the pages the run saved, its heals and repairs, the tests its test case names, what
a rerun would change); the portal adds what only it knows (ran_since: those named tests that passed after this run;
pages_changed: page_scans.pending_rebuilds) and decides again (decide). Standard library only at import: the portal
loads this module (commands.load_pipeline_module).

    next_action(report, out, test_case_file, library)  -> {"outcome", "title", "action", "reason", "evidence",
                                                           "step", "warn", "facts"} | None (the run did not fail)
    decide(facts, ran_since=(), pages_changed=())       -> the same, from stored facts
    action_words(action)                                -> "Rebuild - <reason>": the next step the report stores
    failure_next(kind)                                  -> the table's next step for a failure type ("wording" ...)
"""

import json
import re
from pathlib import Path

TABLE_FILE = Path(__file__).resolve().parent / "run_outcomes.json"
FAILED = ("FAIL", "ERROR", "TIMEOUT")
TIMEOUT = "TIMEOUT"

_TABLE = {}


def table():
    """run_outcomes.json without its notes (read once)."""

    if "rules" not in _TABLE:
        data = json.loads(TABLE_FILE.read_text(encoding="utf-8"))
        _TABLE.update({k: v for k, v in data.items() if not k.startswith("//")})
    return _TABLE


def failure_next(kind):
    """What to do about a failure of this kind (run_outcomes.json "failure_types"; an unknown kind: "other"). The one
    place a next step's words come from - a failure type's, and a build diagnosis whose cause is a step the build
    cannot read (NEW-129): none advises changing the step or the test case."""

    kinds = table()["failure_types"]
    return kinds.get(kind) or kinds["other"]


# ============================================================
# Facts of a run (the pipeline side)
# ============================================================

def plain_words(message, limit=None):
    """The run's message as words a reason quotes: one line, a build's "(fix in test case: ...)" left out (a reason
    never advises changing the test case), cut at the table's words_max."""

    limit = limit or int(table().get("words_max") or 160)
    text = re.sub(r"\(fix in test case[^)]*\)", "", " ".join(str(message or "").split()), flags=re.I).strip()
    text = re.sub(r"\s*Call log:.*$", "", text).strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def tests_named(test_case, names, own=None):
    """
    The tests of `names` the test case's own objective and preconditions name (never its steps): a test is named by
    its whole name (underscores read as spaces) or by its first word when that word holds a digit (an id such as a
    numbered flow). `own`: the test's own name, left out.
    """

    test_case = test_case if isinstance(test_case, dict) else {}
    parts = [test_case.get("objective")] + list(test_case.get("preconditions") or [])
    text = " ".join(str(p) for p in parts if p).lower()
    found = []
    for name in names or []:
        if not name or name == own:
            continue
        spaced = str(name).replace("_", " ").lower()
        first = re.split(r"[\s_]+", spaced, maxsplit=1)[0]
        keys = [spaced] + ([first] if re.search(r"\d", first) and first != spaced else [])
        if any(re.search(r"(?<![\w-])" + re.escape(key) + r"(?![\w-])", text) for key in keys):
            found.append(name)
    return found


def _sign_in(failure):
    words = [str(w).lower() for w in table().get("sign_in_words") or []]
    where = " ".join(str(failure.get(key) or "") for key in ("keyword", "in")).lower()
    return any(w in where for w in words)


def facts_of(report, out=None, test_case_file=None, library=None):
    """
    The facts of a failed run's report a rule can ask for, or None when the run did not fail. out: the test's build
    folder (what a rerun would change); test_case_file: its test case (the tests it names, its neighbours'
    names); library: the crawl (its deny / never-repeat phrases).
    """

    import run_repair                       # here: the portal never needs it (it decides from stored facts)
    from run_results import run_entry
    robot = run_entry(report)
    result = robot.get("result")
    if report.get("error") or result not in FAILED:
        return None
    failure = robot.get("failure") or {}
    message = str(failure.get("message") or "")
    discovery = report.get("discovery") or {}
    rounds = [r for r in discovery.get("rounds") or [] if r.get("label")]
    kind, words = run_repair.message_kind(message)
    # The discovery round's kind is the triage of record (NEW-104 / NEW-121 corrections) - except a disabled control,
    # which is the data's whichever step failed (NEW-118).
    if rounds and rounds[-1].get("kind") and kind != "state":
        kind = rounds[-1]["kind"]
    steps = [s for s in robot.get("steps") or [] if isinstance(s, dict)]
    failed_in = next((s.get("in") for s in steps if str(s.get("step")) == str(failure.get("step"))), None)
    read = json.dumps(report.get("scans") or [])
    saved = [Path(str(c)).name for c in discovery.get("captured") or []]
    heals = report.get("heals") or {}
    facts = {
        "step": str(failure.get("label") or failure.get("step") or "") or None,
        "result": result, "kind": kind,
        "words": plain_words(message) or (words or ""),
        "keyword": failure.get("keyword"),
        "setup": bool(failure) and not (failure.get("label") or failure.get("step")),
        "sign_in": _sign_in({**failure, "in": failed_in}),
        # pages the run saved that the build did not read, while no step was healed or repaired
        "pages_saved": [name for name in saved if name not in read],
        "healed": len(heals.get("applied") or []) if isinstance(heals.get("applied"), list) else int(heals.get("applied") or 0),
        "repaired": len(discovery.get("repairs") or []),
        "needs": [], "warn": None,
    }
    if kind == "state" and out:
        # NEW-136: a disabled control because the page refused a value an earlier step of this run filled
        refused = run_repair.refused_in_run(out, facts["step"])
        if refused:
            facts.update(refused=refused["label"], field=refused["field"])
    if test_case_file:
        try:
            test_case = json.loads(Path(test_case_file).read_text(encoding="utf-8"))
            names = [p.stem for p in Path(test_case_file).parent.glob("*.json")]
            facts["needs"] = tests_named(test_case, names, Path(test_case_file).stem)
        except (OSError, ValueError):
            pass
    if out and not library:
        try:                        # the crawl the build used (route.json, as a run job reads it)
            library = json.loads((Path(out) / "route.json").read_text(encoding="utf-8")).get("library")
        except (OSError, ValueError, AttributeError):
            library = None
    if out and library:
        try:
            import discovery_rounds
            change = discovery_rounds.rerun_change(out, library)
        except Exception:           # the warning is extra: a run's report never fails for it
            change = None
        if change:
            facts["warn"] = str(table().get("warn") or "").format(change=change)
    return facts


# ============================================================
# The decision (the run and the portal)
# ============================================================

def _holds(evidence, facts, ran_since, pages_changed):
    if evidence == "any":
        return True
    if evidence.startswith("kind:"):
        return facts.get("kind") == evidence[5:]
    if evidence == "timeout":
        return facts.get("result") == TIMEOUT
    if evidence == "ran_since":
        return facts.get("kind") == "app" and bool(ran_since)
    if evidence == "healed":
        return bool(facts.get("healed"))
    if evidence == "page_saved":
        return bool(facts.get("pages_saved")) and not facts.get("healed") and not facts.get("repaired")
    if evidence == "pages_changed":
        return bool(pages_changed)
    return bool(facts.get(evidence))


def _listed(names):
    names = [str(n) for n in names if n]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}" if names else ""


def decide(facts, ran_since=(), pages_changed=()):
    """The next action for a failed run's facts (facts_of), with what only the portal knows: ran_since (the tests
    of facts["needs"] that passed after this run) and pages_changed (pages on the test's route changed since its
    build). None for no facts (the run did not fail)."""

    if not facts:
        return None
    t = table()
    ran_since = [n for n in ran_since or [] if n in (facts.get("needs") or [])]
    pages_changed = list(pages_changed or [])
    rule = next(r for r in t["rules"] if _holds(r["evidence"], facts, ran_since, pages_changed))
    outcome = t["outcomes"][rule["outcome"]]
    needs = facts.get("needs") or []
    values = {
        "step": facts.get("step") or "?", "words": facts.get("words") or "no message",
        "at_step": f" at step {facts['step']}" if facts.get("step") else "",
        "pages": _listed(facts.get("pages_saved") if rule["evidence"] == "page_saved" else pages_changed),
        "needs": _listed(needs), "ran_since": _listed(ran_since),
        "needs_hint": "", "refused": facts.get("refused") or "", "field": facts.get("field") or "",
    }
    if needs:
        values["needs_hint"] = t["needs_hint"]["many" if len(needs) > 1 else "one"].format(**values)
    reason = rule["reason_many"] if len(ran_since) > 1 and rule.get("reason_many") else rule["reason"]
    return {"outcome": rule["outcome"], "title": outcome["title"], "action": outcome.get("action"),
            "reason": reason.format(**values), "evidence": rule["evidence"], "step": facts.get("step"),
            "warn": facts.get("warn") if outcome.get("action") == "rerun" else None,
            "ran_since": ran_since, "facts": facts}


def next_action(report, out=None, test_case_file=None, library=None):
    """The next action of a run's report as the run itself knows it (decide(facts_of(...))), or None. Never raises:
    a line of the report must not stop a run."""

    try:
        return decide(facts_of(report, out, test_case_file, library))
    except Exception as error:
        return {"outcome": "find_and_fix", "title": "Find and fix", "action": None, "evidence": "any",
                "reason": f"What to do next could not be worked out ({type(error).__name__}): look at the run's result.",
                "step": None, "warn": None, "ran_since": [], "facts": None}


def again(action, ran_since=(), pages_changed=()):
    """A stored next action decided again with what the portal knows now (decide on its facts); the stored one
    when it has no facts."""

    if not isinstance(action, dict) or not isinstance(action.get("facts"), dict):
        return action
    return decide(action["facts"], ran_since, pages_changed)


def action_words(action):
    """A next action as one line of words, "Rebuild - <reason>" ("" for none): what the report's failure type, the
    plain log and the build report say to do next (NEW-129)."""

    if not isinstance(action, dict) or not action.get("title"):
        return ""
    return f"{action['title']} - {action.get('reason') or ''}".rstrip(" -")


def notice_line(actions):
    """The job notice's words for its failed tests' next actions: "Next: Rebuild" or "Next: Rerun 2, Find and fix 1";
    "" for none."""

    titles = [a.get("title") for a in actions or [] if isinstance(a, dict) and a.get("title")]
    if not titles:
        return ""
    counts = {title: titles.count(title) for title in dict.fromkeys(titles)}
    if len(titles) == 1:
        return f"Next: {titles[0]}"
    return "Next: " + ", ".join(f"{title} {n}" for title, n in counts.items())
