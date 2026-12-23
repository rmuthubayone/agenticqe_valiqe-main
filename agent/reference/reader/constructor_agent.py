"""
Constructor agent: new test cases for one crawled page, adapted from
the reference tests that match it.

Code proposes, the model chooses, code checks:
  1. code: the reference tests matching the page (reference_index page
     query, with the page filter), and for each test the page elements
     its words point to (at most MAX_ELEMENTS, each with a short id);
  2. model (one call per reference test, JSON schema): for every
     reference step only a choice - use it or skip it (another page /
     not on this page / not needed), the action word, the element id
     (or none) and the value copied from the step;
  3. code: writes the step text from the test-writing guide's templates
     (agent/TEST_CASE_GUIDE.md), binds the step to the chosen element,
     and checks every answer: the element can take the action; a value
     comes from the reference step or the page, never from the model
     alone; logins become placeholders; each Verify records where its
     expected result came from (observed: shown on the page / reference:
     only in the reference test). A test with no check, or nothing left
     on this page, is not written ("not applicable").

Output (never in agent/input - generated tests are new files):
    <out>/<page>/<reference id>/test_case.json   one per adapted test
    <out>/<page>/constructor_report.json         every decision and why

Not yet: tests for the page sections no reference covers (from the
crawler's transitions); the checker beyond these code checks.

Usage:
    python agent\\reference\\reader\\constructor_agent.py --tests agent\\reference\\index\\full\\tests.jsonl
        --scan agent\\input\\pages\\ariat\\help-center\\scans\\1.scan.json [--max-tests 3]
        [--out agent\\generated\\constructed]
"""

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import secret_values  # noqa: E402 - the one secret rule (agent/src/secret_values.py)
import reference_index  # noqa: E402
from workspace import workspace_dir  # noqa: E402
import local_model  # noqa: E402


REFERENCE_DIR = Path(__file__).resolve().parent.parent
AGENT_DIR = REFERENCE_DIR.parent
OUT_DIR = workspace_dir(AGENT_DIR / "src" / "x") / "generated" / "constructed"
CATALOG_FILE = AGENT_DIR / "src" / "action_catalog.json"

MODEL = local_model.model_name()          # the model config's local model (agent/model_config.json)
NUM_CTX = 8192
TOKENS_PER_STEP = 60

MAX_TESTS = 3
# Elements offered per reference test, and the longest test handled.
MAX_ELEMENTS = 40
MAX_STEPS = 12
MAX_STEP_CHARS = 200

NONE = "none"
USE = "use"
SKIPS = ["skip: other page", "skip: not on this page", "skip: not needed"]

# Action word in a generated step -> catalog action. The guide's 16
# words; Drag (unsupported) and Read are not offered.
ACTIONS = {
    "Open": "OPEN", "Go Back": "GO_BACK", "Reload": "RELOAD", "Click": "CLICK",
    "Enter": "INPUT", "Clear": "CLEAR", "Press": "PRESS", "Check": "CHECK",
    "Uncheck": "UNCHECK", "Select": "SELECT", "Hover": "HOVER", "Focus": "FOCUS",
    "Scroll": "SCROLL", "Upload": "UPLOAD", "Wait": "WAIT", "Verify": "VERIFY",
}
NO_ELEMENT = {"OPEN", "GO_BACK", "RELOAD"}
CHECKS = {"VERIFY", "WAIT"}
TYPED = {"INPUT", "CLEAR", "UPLOAD"}
VALUE_FROM_STEP = {"INPUT", "UPLOAD", "PRESS"}

# Element kinds each action can take (others: any element).
FIELD_KINDS = {"field", "search field"}
CHOICE_KINDS = {"dropdown", "list", "option"}
TICK_KINDS = {"checkbox", "radio", "switch"}
# Not operated by a click (the guide: "Click on a heading" cannot work).
STATIC_KINDS = {"heading", "text"}
OPERATED = {"CLICK", "CHECK", "UNCHECK", "SELECT", "INPUT", "CLEAR", "UPLOAD", "FOCUS"}

# Values that must not be copied into a generated test.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
COMPOUND = re.compile(r"(^|\s)2[.)]\s")

STOPWORDS = reference_index.STOPWORDS | {
    "verify", "click", "open", "user", "displayed", "page", "check", "step", "should",
    "proceed", "make", "sure", "button", "link", "field",
}


# ============================================================
# Page elements
# ============================================================

def words(text):
    return {
        w[:-1] if len(w) > 3 and w.endswith("s") else w
        for w in re.findall(r"[a-z0-9]+", str(text or "").lower())
        if w not in STOPWORDS and len(w) > 1
    }


def page_elements(elements):
    """
    [{"key", "label", "kind", "section", "words", "tag", "role"}]: the
    labelled elements of a page, each (label, kind) once, in page order.
    """

    found = []
    seen = set()

    for element in elements:
        label = reference_index.element_label(element).replace('"', "'")
        kind = reference_index.element_kind(element) or "text"

        if not label or (label.lower(), kind) in seen:
            continue

        seen.add((label.lower(), kind))
        found.append({
            "key": element.get("key"),
            "label": label,
            "kind": kind,
            "section": reference_index.section_name(element),
            "words": words(label),
            "tag": str(element.get("tag") or "").lower(),
            "role": str(element.get("role") or "").lower(),
        })

    return found


def reference_text(record):
    parts = [record.get("title"), record.get("description")]

    for step in record["steps"]:
        parts += [step.get("text"), step.get("expected"), step.get("data")]

    return " ".join(str(p or "") for p in parts)


def offered_elements(record, elements, limit=MAX_ELEMENTS):
    """
    The page elements the reference test's words point to, best first,
    each with an id (e1, e2 ...).
    """

    wanted = words(reference_text(record))
    scored = [(len(e["words"] & wanted), order, e) for order, e in enumerate(elements)]
    best = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))[:limit]
    best.sort(key=lambda s: s[1])

    return [dict(e, id=f"e{i + 1}") for i, (_, _, e) in enumerate(best)]


# ============================================================
# The model's choice
# ============================================================

PROMPT = """You adapt a manual test case to ONE page of a web application, using only the elements listed for that page.

Page: {title} ({url})
Elements on this page (id: kind "label" [section]):
{elements}

Reference test case: {test_title}
Steps (number. step | test data | expected result):
{steps}

For every reference step give one entry:
- decision: "use" when the step can be done on this page with a listed element, or needs no element (open the
  site, reload, go back, a check of text on the page); "skip: other page" when it happens on another page or in
  another system; "skip: not on this page" when its element is not listed; "skip: not needed" for steps such as
  "repeat on other sites" or set-up done outside the application.
- action: what the step does, one of: {actions}.
- element: the id of the listed element the step acts on or checks, or "{none}".
- value: the text to type, the key to press, the option to select or the text to verify, copied from the step or
  its test data; "" when there is none. Never make up a value.

Answer as JSON: {{"steps": [{{"step": 1, "decision": "...", "action": "...", "element": "...", "value": "..."}}]}}
One entry per reference step, in order.
"""


def short(text, limit=MAX_STEP_CHARS):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def prompt_for(record, offered, info):
    return PROMPT.format(
        title=info.get("title") or info.get("page") or "",
        url=info.get("url") or "",
        elements="\n".join(f'{e["id"]}: {e["kind"]} "{e["label"]}" [{e["section"]}]' for e in offered),
        test_title=short(record["title"]),
        steps="\n".join(
            f'{s["n"]}. {short(s["text"])} | {short(s.get("data"), 80)} | {short(s.get("expected"), 120)}'
            for s in record["steps"]
        ),
        actions=", ".join(ACTIONS),
        none=NONE,
    )


def schema_for(record, offered):
    numbers = [s["n"] for s in record["steps"]]

    return {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "minItems": len(numbers),
                "maxItems": len(numbers),
                "items": {
                    "type": "object",
                    "properties": {
                        "step": {"type": "integer", "enum": numbers},
                        "decision": {"type": "string", "enum": [USE] + SKIPS},
                        "action": {"type": "string", "enum": list(ACTIONS)},
                        "element": {"type": "string", "enum": [e["id"] for e in offered] + [NONE]},
                        "value": {"type": "string"},
                    },
                    "required": ["step", "decision", "action", "element", "value"],
                },
            },
        },
        "required": ["steps"],
    }


def ask_model(prompt, schema, steps, model=MODEL):
    result = local_model.generate({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": schema,
        "options": {
            "temperature": 0, "seed": 0, "num_ctx": NUM_CTX,
            "num_predict": TOKENS_PER_STEP * steps + 200,
        },
    }, "reference_constructor")

    if result.get("done_reason") == "length":
        raise ValueError("answer cut off")

    return json.loads(result["response"]).get("steps", [])


# ============================================================
# Building the test case (code)
# ============================================================

def fits(action, element):
    kind = element["kind"]

    if action in TYPED:
        return kind in FIELD_KINDS or element["tag"] in {"input", "textarea"}

    if action == "SELECT":
        return kind in CHOICE_KINDS or element["tag"] == "select"

    if action in {"CHECK", "UNCHECK"}:
        return kind in TICK_KINDS

    if action in OPERATED:
        return kind not in STATIC_KINDS

    return True


def contains(haystack, value):
    return bool(value) and " ".join(value.lower().split()) in " ".join(str(haystack or "").lower().split())


def description(action, element, value):
    """
    The step text, by the guide's templates: the element named as on
    screen plus its kind; one quoted thing per step.
    """

    if action == "OPEN":
        return "Open the application."

    if action == "GO_BACK":
        return "Go back to the previous page."

    if action == "RELOAD":
        return "Reload the page."

    if element is None:
        if action == "WAIT":
            return "Wait for the page to load."

        if action == "PRESS":
            return f'Press "{value}".'

        return f'Verify that the page shows "{value}".'

    label, kind = element["label"], element["kind"]
    quoted = f'the "{label}" {kind}'
    named = f"the {label} {kind}"

    return {
        "CLICK": f"Click {quoted}.",
        "HOVER": f"Hover over {quoted}.",
        "FOCUS": f"Focus {quoted}.",
        "SCROLL": f"Scroll to {quoted}.",
        "CHECK": f"Check {quoted}.",
        "UNCHECK": f"Uncheck {quoted}.",
        "CLEAR": f"Clear {quoted}.",
        "WAIT": f"Wait for {quoted} to appear.",
        "INPUT": f'Enter "{value}" in {named}.',
        "UPLOAD": f'Upload "{value}" to {named}.',
        "PRESS": f'Press "{value}" in {named}.',
        "SELECT": f'Select "{value}" from {named}.',
        # The value is the element's own label: the guide's quoted form.
        "VERIFY": (f"Verify that {quoted} is displayed." if value.lower() == label.lower()
                   else f'Verify that {named} shows "{value}".' if value else f"Verify that {named} is displayed."),
    }[action]


def safe_value(value, step):
    """
    (value, needs data): logins are not copied into generated tests.
    """

    if EMAIL.search(value):
        return "<EMAIL>", True

    if secret_values.is_secret_field(f"{step.get('text')} {step.get('data')}") and value:
        return "<PASSWORD>", True

    return value, False


def build_steps(record, offered, answers, page_text):
    """
    ([generated steps], [decisions]) from the model's answers, checked
    by code. page_text: all labels of the page (values shown on it).
    """

    by_id = {e["id"]: e for e in offered}
    by_number = {s["n"]: s for s in record["steps"]}
    steps = []
    decisions = []

    for answer in answers:
        number = answer.get("step")
        source = by_number.get(number)

        if source is None:
            continue

        decision = {"reference_step": number, "text": short(source["text"], 120), "model": answer,
                    # "1. ... 2. ...": several actions written as one step.
                    "compound": bool(COMPOUND.search(str(source["text"])))}
        decisions.append(decision)

        if answer.get("decision") != USE:
            decision["result"] = answer.get("decision")
            continue

        action = ACTIONS.get(answer.get("action"))
        element = by_id.get(answer.get("element"))
        value = " ".join(str(answer.get("value") or "").split())
        step_text = f"{source.get('text')} {source.get('data')} {source.get('expected')}"

        if action in NO_ELEMENT:
            element, value = None, ""

        if action not in NO_ELEMENT and action not in CHECKS and action != "PRESS" and element is None:
            decision["result"] = "dropped: the action needs an element and none was chosen"
            continue

        if element is not None and not fits(action, element):
            decision["result"] = f"dropped: a {element['kind']} cannot take '{answer.get('action')}'"
            continue

        # Values: from the reference step (typed data) or the page (shown).
        if action in VALUE_FROM_STEP or action == "SELECT":
            grounded = contains(step_text, value) or (action == "SELECT" and contains(page_text, value))

            if not value or not grounded:
                decision["result"] = "dropped: the value is not in the reference step" if value else "dropped: no value"
                continue

        expected_source = None

        if action == "VERIFY":
            if not value and element is None:
                decision["result"] = "dropped: a page check needs a value"
                continue

            if not value or contains(page_text, value):
                expected_source = "observed"
            elif contains(step_text, value):
                expected_source = "reference"
            elif element is not None:
                # A value the model made up: check that the element is shown instead.
                decision["note"] = f"value '{value}' is in neither the step nor the page; checked as displayed"
                value, expected_source = "", "observed"
            else:
                decision["result"] = "dropped: the value is in neither the step nor the page"
                continue

        if action == "WAIT":
            expected_source = "observed"

        value, needs_data = safe_value(value, source)
        step = {
            "action": answer["action"],
            "description": description(action, element, value),
            "source": {"reference": record.get("source_id") or record["id"], "step": number},
        }

        if element is not None and element.get("key"):
            step["element"] = element["key"]

        if expected_source:
            step["expected_source"] = expected_source

        if needs_data:
            step["needs_data"] = True

        steps.append(step)
        decision["result"] = "used"

    return steps, decisions


def finish(steps, info):
    """
    (steps numbered and starting on the page, why not applicable or "").
    """

    checks = [s for s in steps if ACTIONS[s["action"]] in CHECKS]
    acts = [s for s in steps if ACTIONS[s["action"]] not in NO_ELEMENT]

    if not acts:
        return [], "nothing in the reference test is on this page"

    if not checks:
        return [], "no check (Verify / Wait) on this page"

    if ACTIONS[steps[0]["action"]] != "OPEN":
        steps = [{"action": "Open", "description": "Open the application.",
                  "source": {"constructor": "the test starts on the page"}}] + steps

    page = info.get("page") or ""

    return [dict({"step": i + 1}, **step, **({"page": page} if page else {})) for i, step in enumerate(steps)], ""


def warnings_for(steps, decisions):
    """
    What a reviewer should look at in a written test.
    """

    found = []

    if ACTIONS[steps[-1]["action"]] not in CHECKS:
        found.append("does not end with a check (guide rule 7): the reference gives no check for its last steps")

    compound = [d["reference_step"] for d in decisions
                if d.get("result") == "used" and d.get("compound")]

    if compound:
        found.append(f"reference steps {compound} hold several numbered actions; only one was kept from each")

    skipped = [d["reference_step"] for d in decisions if str(d.get("result", "")).startswith(("skip", "dropped"))]

    if skipped:
        found.append(f"reference steps {skipped} were skipped or dropped (see decisions)")

    return found


def clean_title(title):
    return re.sub(r"^\s*\[[^\]]*\]\s*", "", str(title or "")).strip() or "Adapted test"


def construct(record, elements, info, page_text, model=MODEL, ask=ask_model):
    """
    {"status", "reason", "test_case", "decisions", "offered"} for one
    reference test.
    """

    result = {"reference": record.get("source_id") or record["id"], "title": record["title"]}

    if not record["steps"]:
        return dict(result, status="skipped", reason="the reference test has no steps")

    if len(record["steps"]) > MAX_STEPS:
        return dict(result, status="skipped", reason=f"more than {MAX_STEPS} steps (not handled yet)")

    offered = offered_elements(record, elements)

    if not offered:
        return dict(result, status="not applicable", reason="no page element shares a word with the test")

    answers = ask(prompt_for(record, offered, info), schema_for(record, offered), len(record["steps"]), model)
    steps, decisions = build_steps(record, offered, answers, page_text)
    steps, reason = finish(steps, info)
    result.update(decisions=decisions, offered=[{k: e[k] for k in ("id", "kind", "label")} for e in offered])

    if reason:
        return dict(result, status="not applicable", reason=reason)

    source = record.get("source") or {}
    test_case = {
        "name": clean_title(record["title"]),
        "objective": (
            f"Adapted from reference test {result['reference']} ({short(record['title'], 120)}) for the "
            f"{info.get('page') or info.get('title')} page. URL: {info.get('url')}"
        ),
        "steps": steps,
        "generated": {
            "by": "constructor_agent",
            "model": model,
            "reference": {"id": result["reference"], "file": source.get("file"),
                          "sheet": source.get("sheet"), "rows": source.get("rows")},
            "page": info,
            "needs_data": any(s.get("needs_data") for s in steps),
            "warnings": warnings_for(steps, decisions),
        },
    }

    return dict(result, status="written", test_case=test_case)


# ============================================================
# Entry
# ============================================================

def slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_")[:60] or "page"


def run(tests_file, scan, out_dir, max_tests, model, k):
    started = time.time()
    index = reference_index.ReferenceIndex.load(tests_file, use_embeddings=True)
    query = reference_index.query_page(index, scan, k)
    info, raw = reference_index.load_page_elements(scan)
    elements = page_elements(raw)
    page_text = " ".join(e["label"] for e in elements)
    by_id = {r["id"]: r for r in index.records}

    print(f"Page: {info}  ({len(elements)} labelled elements)")
    print(f"Matched reference tests: {len(query['tests'])}; adapting the best {max_tests}")

    page_dir = Path(out_dir) / slug(info.get("page") or info.get("title"))
    page_dir.mkdir(parents=True, exist_ok=True)
    results = []
    written = set()

    for match in query["tests"][:max_tests]:
        record = by_id[match["id"]]
        began = time.time()

        try:
            result = construct(record, elements, info, page_text, model)
        except ValueError as error:          # includes the model call's failures (model_backend.LocalError)
            result = {"reference": record.get("source_id"), "title": record["title"],
                      "status": "failed", "reason": str(error)}

        result["matched_sections"] = match["sections"]
        result["seconds"] = round(time.time() - began, 1)

        if result["status"] == "written":
            fingerprint = hashlib.sha256(json.dumps(
                [(s["action"], s["description"]) for s in result["test_case"]["steps"]]).encode()).hexdigest()

            if fingerprint in written:
                result["status"], result["reason"] = "duplicate", "same steps as a test already written"
            else:
                written.add(fingerprint)
                folder = page_dir / slug(result["reference"])
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "test_case.json").write_text(
                    json.dumps(result["test_case"], indent=4, ensure_ascii=False), encoding="utf-8")
                result["file"] = str(folder / "test_case.json")

        results.append(result)
        print(f"  {result['reference']}: {result['status']}"
              f"{' - ' + result['reason'] if result.get('reason') else ''} ({result['seconds']}s)")

    report = {
        "page": info,
        "scan": str(scan),
        "model": model,
        "matched_tests": len(query["tests"]),
        "page_filter": query.get("scan_pages"),
        "uncovered_sections": query["uncovered_sections"],
        "results": results,
        "seconds": round(time.time() - started, 1),
    }
    (page_dir / "constructor_report.json").write_text(json.dumps(report, indent=4, ensure_ascii=False), encoding="utf-8")
    print(f"Written: {sum(r['status'] == 'written' for r in results)} test case(s) in {page_dir}")
    print(f"Report: {page_dir / 'constructor_report.json'}")


def main(argv=None):

    parser = argparse.ArgumentParser(description="Constructor agent: test cases for a page from reference tests")
    parser.add_argument("--tests", type=Path, required=True)
    parser.add_argument("--scan", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--max-tests", type=int, default=MAX_TESTS)
    parser.add_argument("--k", type=int, default=reference_index.DEFAULT_K)
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args(argv)

    run(args.tests, args.scan, args.out, args.max_tests, args.model, args.k)


if __name__ == "__main__":
    main()
