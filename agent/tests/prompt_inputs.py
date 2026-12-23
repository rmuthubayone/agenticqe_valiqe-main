"""Fixed inputs for the prompts built inside functions (ARC-52): built_prompts() returns {name: built text}.
test_prompts.py holds the sha256 of each, computed on the code before the fixed text moved into src/prompts/."""

import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


class FakeElements:
    def describe(self, key, element=None):
        return f"{key}: button 'Label {key}'" + (" (given)" if element else "")


def supervisor_inputs():
    elements, secrets = FakeElements(), {"s3cret"}
    steps = [
        {"step": 1, "label": "1", "action": "click", "description": "Click Save s3cret", "data_value": "v1",
         "data_kind": "item", "data_example": "example"},
        {"step": 2, "label": "2", "action": "type", "description": "Type name", "derived_from": 1},
        {"step": 3, "label": "3", "action": "verify", "description": "See the total"},
        {"step": 4, "label": "4", "action": "open", "description": "Open the page"},
    ]
    route = {
        "scans": ["C:/x/run/scans/1.json", "C:/x/run/scans/2.json"],
        "step_states": [
            {"step": "1", "scan": "C:/x/run/scans/1.json", "label": "Home", "n": 1, "how": "click"},
            {"step": "2", "scan": "C:/x/run/scans/2.json", "page": "Form", "n": 2, "how": "type"},
            {"step": "3", "closest": [{"page": "Home", "n": 1, "words": ["total", "sum"]}],
             "unreached": {"page": "Cart", "n": 4}},
            {"step": "4", "unplaced": True},
        ],
        "crawl_bindings": [{"step": "1", "key": "k1", "scan": "C:/x/run/scans/1.json", "name": "Save",
                            "element": {"tag": "button", "role": "button", "text": "Save",
                                        "section": {"role": "dialog", "label": "Edit"}}}],
    }
    plan = {"pages": [{"name": "Home", "components": [{"name": "Main", "capabilities": [
        {"name": "Save Item"}, {"name": "Enter Name"}]}]}],
            "test_mapping": [{"source_step": 1, "action_type": "click", "capability": "Save Item",
                              "arguments": {"a": 1, "b": 2}},
                             {"source_step": 2, "action_type": "type", "capability": "Enter Name"}]}
    step_plan = {"steps": [
        {"step": 1, "label": "1", "action": "click", "description": "Click Save", "status": "ok",
         "capability": "Save Item", "selected_key": "k1", "scan": 1, "element": {"x": 1}, "page": "home",
         "rounds": [{"round": 1, "candidates": ["k1", "k2", "k3"]}, {"round": "fallback 1", "candidates": ["k9"]}],
         "pre_actions": [{"method": "click", "key": "k5", "scan": 2}]},
        {"step": 2, "label": "2", "action": "type", "description": "Type name", "status": "no element",
         "capability": "Enter Name", "scan": 2, "page": "form", "rounds": [{"round": 1, "candidates": ["k4", "k6"]}]},
    ]}
    parts = {"steps": [{"step": 1, "action": "click", "keyword": "Save Item", "page": "Home", "arguments": ["a"]},
                       {"step": 2, "action": "type", "keyword": "Enter Name", "page": "Home", "arguments": []}],
             "keywords": [{"name": "Save Item", "lines": ["Click  save_btn", "Wait 1"]},
                          {"name": "Enter Name", "lines": ["Fill name_input"]}],
             "locators": [{"name": "save_btn", "selector": "#save"}, {"name": "name_input", "selector": "#n"}]}
    result = {"result": "FAIL", "failure": {"message": "boom s3cret  failed"},
              "steps": [{"step": 1, "status": "PASS"}, {"step": 2, "status": "FAIL", "call": "Enter Name"}]}
    return elements, secrets, steps, route, plan, step_plan, parts, result


def supervisor_prompts():
    import supervisor
    elements, secrets, steps, route, plan, step_plan, parts, result = supervisor_inputs()
    return {
        "supervisor_route": supervisor.route_prompt(route, steps, secrets),
        "supervisor_plan": supervisor.plan_prompt(steps, plan, secrets),
        "supervisor_locate": supervisor.locate_prompt(step_plan, elements, secrets),
        "supervisor_pages": supervisor.pages_prompt(plan, step_plan, {"home": "Home Page"}, secrets),
        "supervisor_generate": supervisor.generate_prompt(parts, step_plan, elements, secrets),
        "supervisor_run": supervisor.run_prompt(result, step_plan, parts, elements, secrets),
    }


def concrete_prompts():
    import concrete_steps
    crawl = concrete_steps.Crawl.__new__(concrete_steps.Crawl)
    crawl.pages = {"home": {"states": [{"n": 1, "scan": "s1", "url": "http://x/", "state_id": "a"},
                                       {"n": 2, "scan": "s2", "url": "http://x/2", "state_id": "b", "parent": "a"}],
                            "transitions": []},
                   "form": {"states": [{"n": 1, "scan": "s3", "url": "http://x/f", "state_id": "c"}],
                            "transitions": []}}
    crawl.type = {"home": "Home", "form": "Form"}
    crawl.journey = {"form": {"name": "Order", "steps": 2}}
    crawl.captured = {"home": "Click Go"}
    crawl._controls = {
        "s1": {"k1": {"tag": "a", "text": "Orders", "role": "link"}, "k2": {"tag": "button", "text": "Go"}},
        "s2": {"k1": {"tag": "a", "text": "Orders", "role": "link"},
               "k3": {"tag": "input", "text": "Email", "nearby_text": "Your email"}},
        "s3": {"k4": {"tag": "button", "text": "Submit"}}}
    case = {"objective": "Order an item", "steps": ["Go to Orders", "Enter ||x|| in email"]}
    names = ["home", "form"]
    prompt = concrete_steps.steps_prompt(case, crawl, names, {"size": {}, "color": {}})
    return {
        "concrete_pages": concrete_steps.pages_prompt(case, crawl),
        "concrete_steps": prompt,
        "concrete_steps_default_kinds": concrete_steps.steps_prompt(case, crawl, names),
        "concrete_repair": concrete_steps.repair_prompt(prompt, [{"index": 1, "proposed": ["Click A", "Click B"],
                                                                "problems": ["no such key", "wrong page"]}]),
    }


def api_prompts():
    import api_requirements
    part = {"document": "d.md", "sections": ["Login", "Logout"], "text": "Login\nA user signs in."}
    settings = {"max_cases_per_call": 3, "environment_values_shown": True}
    env = {"base": "http://h", "user": "u"}
    case = {"name": "API-1 Sign in", "status": "x", "steps": [{"n": 1}], "_rows": [{"a": 1}], "_k": 1}
    problems = [{"level": "error", "step": 1, "message": "bad path"}, {"level": "warning", "message": "odd"}]
    return {
        "api_build": api_requirements.build_prompt(part, "GET /x", env, settings, [], ""),
        "api_build_shared": api_requirements.build_prompt(
            part, "GET /x", env, {**settings, "environment_values_shown": False}, ["Earlier"],
            "Users\nu1" + api_requirements.CONTEXT_SEPARATOR + "Data\nd1"),
        "api_fix": api_requirements.build_fix_prompt(case, problems, "GET /x", env, settings, ""),
        "api_fix_context": api_requirements.build_fix_prompt(case, problems, "GET /x", env, settings, "Users\nu1"),
    }


def triage_prompts():
    root = str(Path(__file__).resolve().parent.parent / "intelligence")
    if root not in sys.path:
        sys.path.insert(0, root)
    from qeip.triage_agent import prompt_for
    categories = {"product": "a defect", "environment": "the environment", "unclassified": "no cause shown"}
    item = {"step_text": "Click Save", "chain": ["Test", "Flow"], "keyword": "Click", "args": ["a", "b"],
            "message": "boom", "log": ["l1", "l2"]}
    group = {"items": [item], "count": 2, "tests": ["t1", "t2"], "category": "product", "why": "a rule"}
    plain = {"items": [{"message": "x"}], "count": 1, "tests": [None], "category": "unclassified"}
    return {"triage": prompt_for(group, categories), "triage_plain": prompt_for(plain, categories)}


def built_prompts():
    return {**supervisor_prompts(), **concrete_prompts(), **api_prompts(), **triage_prompts()}
