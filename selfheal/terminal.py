"""
A run's proposals decided from a terminal (PowerShell, cmd, a shell),
with no review page and no git: selfheal run on its own (SH-07).

    proposals   each proposal of the run: its id, what it changes (a
                locator's old and new value, or the steps and the code a
                flow change writes), where, its decision, and whether the
                accept settings allow it without a person (and why not).
    accept      every change the accept settings allow accepted (auto, as
                accept.auto would at the end of a run, on or off), or every
                change that can be written (all); --dry-run says which
                and changes nothing.

    python -m selfheal proposals <output> [--json]
    python -m selfheal accept <output> [--all] [--dry-run]
    python -m selfheal decide <output> accept|reject|undo <id>
    python -m selfheal decide <output> describe <id> --text "Click Accept cookies"

Each decision is the review page's own (review.Review): the same undo,
the same decisions.json, the report updated.
"""

from selfheal.review import Review

ACTIONS = ("locator", "flow")


def code_lines(code):
    """What a flow change writes (report.code_of), as the lines a person reads."""

    if not code:
        return []
    if code.get("move"):
        return [f"moved after line {code.get('after_line')}:", f"  {code.get('after') or ''}".rstrip(),
                f"  {code.get('call')}"]
    if code.get("bdd"):
        return ([f"{code.get('feature')}: {code['step'].strip()}", f"  before: {code['before'].strip()}", ""]
                + code["definition"].splitlines())
    lines = code["keyword"].splitlines()
    if not code.get("inline"):
        lines += ["", "called before the failing call:"] + code["call"].splitlines()
    return lines


def where_of(proposal):
    target = proposal.get("target") or {}
    if not target.get("file"):
        return ""
    line = target.get("line") or target.get("feature_line")
    return f"{target['file']}:{line}" if line else str(target["file"])


def change_of(proposal):
    if proposal["action"] == "locator":
        return f"{proposal.get('old')} -> {proposal.get('new')}"
    if proposal["action"] == "flow":
        answer = proposal.get("answer") or {}
        if answer.get("answer") == "not_needed":
            return f"remove {(proposal.get('target') or {}).get('call') or 'the failing call'}"
        steps = [step for step in answer.get("steps") or [] if step.get("action") != "tab"]
        after = (answer.get("reorder") or {}).get("after")
        if after:
            return (f"move {(proposal.get('target') or {}).get('call') or 'the failing call'} after line {after}: "
                    f"its {len(steps)} next call(s) come first now")
        return f"{len(steps)} new step(s): {answer.get('text') or answer.get('name') or ''}".strip()
    return proposal.get("advice") or ""


def listing(output_dir, config=None):
    """Each proposal of the run as a dict (also what --json prints)."""

    review = Review(output_dir, config)
    from selfheal.records import read_tests

    tests = read_tests(review.output_dir)
    found = []
    for proposal in review.report["proposals"]:
        decision = proposal.get("decision") or {}
        if decision.get("decision") == "left":              # accept.auto left it for a person: not decided
            decision = {}
        entry = {"id": proposal["id"], "action": proposal["action"], "kind": proposal.get("kind"),
                 "kind_name": proposal.get("kind_name"), "change": change_of(proposal), "where": where_of(proposal),
                 "tests": proposal.get("tests") or [], "decision": decision.get("decision"),
                 "auto": bool(decision.get("auto")), "text": decision.get("text")}
        if proposal["action"] in ACTIONS:
            entry["editable"] = bool(proposal.get("editable"))
            entry["why_not_auto"] = review.auto_reason(proposal, tests)
            entry["code"] = code_lines(proposal.get("code"))
        elif proposal.get("describe"):
            entry["describe"] = True            # a missing step a person can describe (decide ... describe)
        found.append(entry)
    return found


def listing_text(found, output_dir):
    if not found:
        return "Nothing to heal or review."
    lines = []
    for entry in found:
        head = f"{entry['id']}  {entry['action']:7}  {entry.get('kind') or ''} {entry.get('kind_name') or ''}".rstrip()
        lines.append(head)
        lines.append(f"    {entry['change']}")
        if entry["where"]:
            lines.append(f"    in {entry['where']}")
        if entry["tests"]:
            lines.append(f"    tests: {', '.join(entry['tests'])}")
        for line in entry.get("code") or []:
            lines.append(f"      | {line}")
        if entry["decision"] == "described":
            lines.append(f"    described: {entry['text']}" if entry["text"] else "    description cleared")
        elif entry["decision"]:
            lines.append(f"    decided: {entry['decision']}" + (" (automatically)" if entry["auto"] else ""))
        elif entry["action"] in ACTIONS:
            if not entry["editable"]:
                lines.append(f"    by hand: {entry['why_not_auto']}")
            else:
                lines.append("    the settings allow it: python -m selfheal accept" if entry["why_not_auto"] is None
                             else f"    a person decides: {entry['why_not_auto']}")
                lines.append(f"    python -m selfheal decide {output_dir} accept {entry['id']}")
        elif entry.get("describe"):
            lines.append(f"    describe the missing step: python -m selfheal decide {output_dir} describe "
                         f"{entry['id']} --text \"...\"")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def accept(output_dir, config=None, every=False, dry_run=False):
    """
    The run's changes accepted without git: those the accept settings allow,
    or (every) each one that can be written. Returns {"accepted", "left",
    "lines"}; with dry_run what would be accepted, nothing changed.
    """

    from selfheal.ci import accept_all
    from selfheal.records import read_tests

    review = Review(output_dir, config)
    if dry_run:
        tests = read_tests(review.output_dir)
        decided = review.decisions()
        would, left = [], []
        for proposal in review.report["proposals"]:
            if proposal["action"] not in ACTIONS:
                continue
            if (decided.get(proposal["id"]) or {}).get("decision") in ("accepted", "rejected"):
                continue
            why = (None if proposal.get("editable") else proposal.get("why") or "where it is written is not known") \
                if every else review.auto_reason(proposal, tests)
            (would if why is None else left).append({"id": proposal["id"], "change": change_of(proposal),
                                                     "why": why})
        lines = [f"would accept {w['id']}: {w['change']}" for w in would]
        lines += [f"would leave {w['id']}: {w['why']}" for w in left]
        return {"accepted": would, "left": left, "lines": lines or ["nothing to accept"]}
    accepted = accept_all(review, "all" if every else "auto")
    lines = [f"accepted {a['id']}: {a['message'][len('Accepted: '):] if a['message'].startswith('Accepted: ') else a['message']}"
             for a in accepted]
    open_ones = [p for p in review.report["proposals"] if p["action"] in ACTIONS
                 and not (review.decisions().get(p["id"]) or {}).get("decision") in ("accepted", "rejected")]
    if open_ones:
        lines.append(f"{len(open_ones)} change(s) left for a person (python -m selfheal proposals {output_dir})")
    return {"accepted": accepted, "left": [p["id"] for p in open_ones], "lines": lines or ["nothing to accept"]}
