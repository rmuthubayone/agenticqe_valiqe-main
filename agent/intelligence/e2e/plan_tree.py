"""The plan of a scenario as a tree, for a person to read before anything runs (GAP-65): its steps in the order the run
takes them, a branch with what runs when its condition holds and when it does not, a loop with the steps it repeats,
and for each step what it is, when it runs (set-up, clean-up, left out) and the environment it runs against: its own
when it names one, else the run's. Nothing is run, planned or read from a framework: it is the scenario's own file.

    plan_tree.tree(scenario, environment=None, planned=None)    # {"scenario", "environment", "steps": [node], "environments": [...]}

planned: plan_json(...)["steps"] of the planner a run uses (e2e.planning): each step then also has "columns" (the data
row values it takes: name, value, source), "errors", "warnings" and "produces".

A node is one of
    {"type": "step", "no", "id", "title", "kind", "framework", "stage", "disabled", "environment", "environment_own"}
    {"type": "loop", "kind": "times" | "while", "words", "children": [node]}
    {"type": "if", "words", "then": [node], "else": [node]}
"""
from e2e import conditions
from e2e import step_kinds


def _step(scenario, index, run_environment, planned=None):
    step = scenario.steps[index]
    kind = step_kinds.of_step(step)
    own = step.environment or None
    return {"type": "step", "no": index + 1, "id": step.id, "title": step.title, "kind": step.kind,
            "kind_label": kind.label if kind else ("Keyword" if step.kind == "keyword" else "Test"),
            "framework": step.framework, "stage": step.stage, "disabled": bool(step.disabled),
            "retry": bool(step.retry), "until": bool(step.until),
            "environment": own or run_environment or "", "environment_own": bool(own),
            **_planned(planned, step.id)}


def _planned(planned, step_id):
    """What the planner found for the step (plan_json's entry): the data values it takes, errors and warnings."""
    found = next((p for p in planned or [] if p["id"] == step_id), None)
    if not found:
        return {}
    return {"columns": found["columns"], "errors": found["errors"], "warnings": found["warnings"],
            "produces": found["produces"]}


def tree(scenario, environment=None, planned=None):
    steps, flow = scenario.steps, list(getattr(scenario, "flow", None) or [])
    loops = [b for b in flow if b["kind"] != "if"]
    branches = [b for b in flow if b["kind"] == "if"]
    in_branch = {i for b in branches for i in b["steps"]}
    run_environment = environment or None

    def one(index):
        return _step(scenario, index, run_environment, planned)

    def walk(first, last, loops_here):
        out = []
        index = first
        while index <= last:
            loop = next((b for b in loops_here if b["first"] == index), None)
            if loop:
                words = (f"Repeat {loop['rounds']} time{'' if loop['rounds'] == 1 else 's'}" if loop["kind"] == "times"
                         else f"Repeat while {conditions.words(loop['condition'])} (at most {loop['rounds']} rounds)")
                out.append({"type": "loop", "kind": loop["kind"], "words": words,
                            "children": walk(loop["first"], loop["last"], [])})
                index = loop["last"] + 1
                continue
            branch = next((b for b in branches if b["first"] == index), None)
            if branch:
                out.append({"type": "if", "words": f"If {conditions.words(branch['condition'])}",
                            "then": [one(i) for i in branch["then"]], "else": [one(i) for i in branch["otherwise"]]})
            if index not in in_branch:          # a step of a branch is shown inside it, where the branch starts
                out.append(one(index))
            index += 1
        return out

    envs = sorted({s["environment"] for s in _flat(walk(0, len(steps) - 1, loops)) if s["environment"]})
    return {"scenario": scenario.name, "environment": run_environment or "", "steps": walk(0, len(steps) - 1, loops),
            "environments": envs, "count": len(steps)}


def _flat(nodes):
    for node in nodes:
        if node["type"] == "step":
            yield node
        else:
            yield from _flat(node.get("children", []) + node.get("then", []) + node.get("else", []))
