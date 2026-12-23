"""
API test generation, layer 1 (AI): requirement documents to API test cases
(the api_cases.py format), which api_test_generator.py (layer 2, code) turns
into tests.

    1. read     the documents (.docx with its tables in order, .md, .txt, .pdf when pypdf is
                installed) as text with their headings; split at headings into parts of up to
                max_chars_per_call
    2. ask      per part, the model (the config's activity in agent/model_config.json) for the
                API test cases the part's requirements need, given the API's operations
                (the OpenAPI summary, api_cases.OpenApi) and the environment file's names
    3. check    every case in code (api_cases.check_case): the shape, every {{value}} known,
                every request an operation of the API. A case with errors goes back to the
                model with them (fix_rounds); still wrong after: written with status
                NEEDS_REVIEW and its problems, and layer 2 does not generate it
    4. write    <cases_dir>/<group>/<Case>.json (+ <Case>.data.json for data rows) and
                <cases_dir>/cases_report.json (cases, requirements the model found untestable
                through the API, problems, model calls and tokens)

The model only proposes; the code decides what is accepted. Nothing in the API
summary is invented: a request outside it is a NO_MATCH error.

Settings (NEW-75): the application's API section (api_app_settings.py: OpenAPI file, requirement documents, the
API address of an environment); the model settings are the "requirements_model" block of the installation's
"defaults" (agent/api_test_config.json), over which the application's own "requirements_model" applies. The cases are written to the project's test cases folder, under the
application: <workspace>/input/test_cases/api/<application>/.

Usage (from agent/src):
    python api_requirements.py --project <project> --app <application>             every document, every part
    python api_requirements.py --project <project> --app <application> --parts 2 --dry-run   no model call
    python api_requirements.py --project <project> --app <application> --doc spec.docx --replace

Keeping a case you have checked or edited: after reading it, mark it reviewed
    python api_cases.py --mark-reviewed <case file or folder>       (--unmark-reviewed takes the mark off)
A reviewed case stays as it is when --replace writes the cases again, and the run says which were kept. To replace
those too, add --replace-reviewed. The earlier set is always copied to .agent/removed in the project's API cases folder (housekeeping ages it out).
"""

import argparse
import json
import prompts
import re
import shutil
import sys
import time
from pathlib import Path

import api_app_settings
import api_cases
import environment_values
from name_words import with_word
from api_test_generator import camel_file, credential_fallbacks, project_settings, secrets_source_variables, snake


# ============================================================
# Settings
# ============================================================

REQUIREMENT_DEFAULTS = {
    "activity": "api_cases",
    "max_chars_per_call": 30000,
    "fix_rounds": 1,
    "max_cases_per_call": 20,
    "case_id_prefix": "API",
    "environment_values_shown": False,
}
REPORT_FILE = "cases_report.json"
READY, NEEDS_REVIEW = "READY", "NEEDS_REVIEW"
REVIEWED = "REVIEWED"     # a person sets a case file's "status" to this once they have checked or edited it


def requirement_settings(settings):
    """The built-in defaults, the installation's "requirements_model", then the application's own (NEW-290: its API
    section's, as app_requirements_model): the application's wins, another application never sees them."""
    return {**REQUIREMENT_DEFAULTS, **{k: v for k, v in (settings.get("requirements_model") or {}).items()
                                       if not k.startswith("_")},
            **(settings.get("app_requirements_model") or {})}


# ============================================================
# 1. Reading documents
# ============================================================

def read_document(path):
    """[(heading level 0-6, text)]: level 0 for body text; headings keep their own level."""

    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _read_docx(path)
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as error:
            raise SystemExit(f"{path.name}: reading PDF needs pypdf (pip install pypdf), or save it as .docx") from error
        text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
        return [(0, line) for line in text.splitlines() if line.strip()]
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = []
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        blocks.append((len(heading.group(1)), heading.group(2).strip()) if heading else (0, line))
    return blocks


def _read_docx(path):
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(str(path))
    blocks = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if not text:
                continue
            style = paragraph.style.name if paragraph.style is not None else ""
            level = re.match(r"Heading (\d)", style)
            if level:
                blocks.append((int(level.group(1)), text))
            elif style == "Title":
                blocks.append((1, text))
            else:
                blocks.append((0, ("- " if "List" in style else "") + text))
        elif tag == "tbl":
            for row in Table(child, document).rows:
                cells, seen = [], set()
                for cell in row.cells:                     # merged cells repeat: once each
                    if id(cell._tc) not in seen:
                        seen.add(id(cell._tc))
                        cells.append(" ".join(cell.text.split()))
                blocks.append((0, "| " + " | ".join(cells) + " |"))
    return blocks


def split_parts(blocks, limit, document):
    """[{"document", "section", "text"}]: whole sections (at the deepest heading that fits) up to limit chars."""

    sections, heads = [], []
    current = None
    for level, text in blocks:
        if level:
            heads = heads[:level - 1] + [text]
            current = {"document": document, "section": " > ".join(heads), "lines": ["#" * level + " " + text],
                       "level": level}
            sections.append(current)
        else:
            if current is None:
                current = {"document": document, "section": "(start)", "lines": [], "level": 0}
                sections.append(current)
            current["lines"].append(text)
    parts, part = [], None
    for section in sections:
        text = "\n".join(section["lines"])
        while len(text) > limit:                         # one section longer than a part: cut at lines
            cut = text.rfind("\n", 0, limit)
            cut = cut if cut > 0 else limit
            parts.append({"document": document, "section": section["section"], "text": text[:cut]})
            text = text[cut:].lstrip("\n")
        if part and len(part["text"]) + len(text) + 2 <= limit:
            part["text"] += "\n\n" + text
            part["sections"].append(section["section"])
        else:
            part = {"document": document, "section": section["section"], "sections": [section["section"]],
                    "text": text}
            parts.append(part)
    for part in parts:
        part.setdefault("sections", [part["section"]])
    return [p for p in parts if p["text"].strip()]


# ============================================================
# 2. Asking the model
# ============================================================

STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "step": {"type": "integer"},
        "description": {"type": "string"},
        "request": {"type": "object", "properties": {
            "method": {"type": "string"}, "path": {"type": "string"},
            "headers": {"type": "object"}, "body": {}}, "required": ["method", "path"]},
        "expect": {"type": "object", "properties": {
            "status": {}, "body": {"type": "object"}, "bodyExcludes": {"type": "array", "items": {"type": "string"}}},
            "required": ["status"]},
        "save": {"type": "object"},
        "poll": {"type": "object", "properties": {"until": {"type": "object"}, "timeoutSeconds": {"type": "number"}}},
        "waitSeconds": {"type": "number"},
    },
    "required": ["step", "description", "request", "expect"],
}
CASE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "objective": {"type": "string"},
        "requirement": {"type": "string"},
        "process": {"type": "string"},
        "priority": {"type": "string", "enum": ["P1", "P2", "P3"]},
        "preconditions": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": STEP_SCHEMA},
        "expected_results": {"type": "array", "items": {"type": "string"}},
        "data": {"type": "array", "items": {"type": "object"}},
    },
    "required": ["title", "objective", "requirement", "priority", "steps", "expected_results"],
}
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "cases": {"type": "array", "items": CASE_SCHEMA},
        "not_testable": {"type": "array", "items": {"type": "object", "properties": {
            "requirement": {"type": "string"}, "reason": {"type": "string"}}, "required": ["requirement", "reason"]}},
    },
    "required": ["cases", "not_testable"],
}
FIX_SCHEMA = {"type": "object", "properties": {"case": CASE_SCHEMA}, "required": ["case"]}

FORMAT_RULES = prompts.text("api_case_format")


def environment_lines(environment, show_values, names=()):
    """The environment's values as the prompt shows them; names: the extra {{names}} its test data and credentials
    answer to (names only, never their values: NEW-271)."""
    extra = [n for n in names if n not in environment]
    if show_values:
        return "\n".join([f"{k} = {json.dumps(v)}" for k, v in environment.items()]
                         + [f"{n} (set by the environment)" for n in extra])
    return ", ".join([*environment, *extra]) or "(none)"


def environment_sources(settings):
    """(credentials, test data) of the chosen environment as the variable sets the build reads (names are the point)."""
    return secrets_source_variables(settings), environment_values.data_variables(settings.get("test_data"))


def check_new_case(case, environment, openapi, sources):
    """api_cases.check_case with the names the environment's credentials and test data supply (NEW-17: the same
    credential_fallbacks rule the API tests are built with), so a {{customer_id}} it can fill is not an error."""
    return api_cases.check_case(case, environment, openapi, fallback=credential_fallbacks(case, environment, *sources))


CONTEXT_SEPARATOR = "\n\n\f\n\n"         # between shared sections: a part leaves out the ones it holds


def context_text(blocks, names):
    """The sections whose heading contains one of names (with their subsections), CONTEXT_SEPARATOR between."""

    wanted = [str(n).lower() for n in names or [] if str(n).strip()]
    sections, keep_below = [], None
    for level, text in blocks:
        if level:
            if keep_below is not None and level <= keep_below:
                keep_below = None
            if keep_below is None and any(n in text.lower() for n in wanted):
                keep_below = level
                sections.append([])
            if keep_below is not None:
                sections[-1].append("#" * level + " " + text)
        elif keep_below is not None:
            sections[-1].append(text)
    return CONTEXT_SEPARATOR.join("\n".join(lines) for lines in sections)


def build_prompt(part, operations, environment, settings, done_titles, context="", names=()):
    shared = [s for s in context.split(CONTEXT_SEPARATOR) if s.strip() and s.strip().splitlines()[0]
              not in part["text"].splitlines()] if context else []
    return prompts.sent("api_case_new", prompts.fill(
        "api_case_new", rules=FORMAT_RULES.replace("{max_cases}", str(settings["max_cases_per_call"])),
        operations=operations, environment=environment_lines(environment, settings["environment_values_shown"], names),
        shared=prompts.fill("api_case_new_shared", sections="\n\n".join(shared)) if shared else "",
        done=prompts.fill("api_case_new_done", titles="".join(f"\n- {t}" for t in done_titles)) if done_titles else "",
        document=part["document"], sections="; ".join(part["sections"]), text=part["text"]))


def build_fix_prompt(case, problems, operations, environment, settings, context="", names=()):
    shown = {k: v for k, v in case.items() if not k.startswith("_") and k not in ("status", "problems", "name")}
    shown = {"title": re.sub(r"^[A-Za-z]+-\d+\s*", "", case.get("name") or ""), **shown}
    if case.get("_rows"):
        shown["data"] = case["_rows"]
    return prompts.sent("api_case_fix", prompts.fill(
        "api_case_fix", rules=FORMAT_RULES.replace("{max_cases}", "1"), operations=operations,
        environment=environment_lines(environment, settings["environment_values_shown"], names),
        shared=prompts.fill("api_case_fix_shared", context=context) if context else "",
        errors="".join(f"\n- {api_cases.describe(p)}" for p in problems),
        case=json.dumps(shown, indent=1, ensure_ascii=False)))


def ask(prompt, schema, settings, purpose, usage):
    """The model's JSON answer (dict); the call's tokens added to usage."""

    import model_backend
    import model_usage

    started = time.time()
    result = model_backend.generate(prompt, schema, settings["activity"])
    model_usage.record(result, settings["activity"], purpose=purpose)
    usage["calls"] += 1
    usage["input_tokens"] += int(result.get("prompt_eval_count") or 0)
    usage["output_tokens"] += int(result.get("eval_count") or 0)
    usage["seconds"] += round(time.time() - started, 1)
    if result.get("cost_usd") is not None:
        usage["cost_usd"] = round(usage.get("cost_usd", 0) + float(result["cost_usd"]), 4)
    if result.get("backend") == "claude":          # the part of the use that was Claude's (a monthly limit counts only it)
        mine = usage.setdefault("claude", {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0})
        mine["calls"] += 1
        mine["input_tokens"] += int(result.get("prompt_eval_count") or 0)
        mine["output_tokens"] += int(result.get("eval_count") or 0)
        mine["seconds"] += round(time.time() - started, 1)
    return json.loads(result["response"])


# ============================================================
# 3. Checking and fixing; 4. writing
# ============================================================

def as_case(proposed, number, prefix, part):
    case = {"name": f"{prefix}-{number:02d} {' '.join(str(proposed.get('title') or 'Untitled').split())}",
            "objective": proposed.get("objective"), "type": "API",
            "process": proposed.get("process") or part["section"], "priority": proposed.get("priority") or "P2",
            "requirement": proposed.get("requirement"),
            "source": {"document": part["document"], "section": part["section"]},
            "preconditions": proposed.get("preconditions") or [], "steps": proposed.get("steps") or [],
            "expected_results": proposed.get("expected_results") or []}
    for index, step in enumerate(case["steps"], 1):
        if isinstance(step, dict):
            step["step"] = index
    if proposed.get("data"):
        case["_rows"] = [row for row in proposed["data"] if isinstance(row, dict)]
    return case


def write_case(case, cases_dir, used):
    group = snake(case.get("process") or "general", 40)
    stem = camel_file(re.sub(r"^[A-Za-z]+-\d+\s*", "", case["name"]))[:70] or "Case"
    key = (group, stem.lower())
    stem = with_word(stem, lambda c: (group, c.lower()) in used, sep="_")
    key = (group, stem.lower())
    used.add(key)
    folder = Path(cases_dir) / group
    folder.mkdir(parents=True, exist_ok=True)
    rows = case.pop("_rows", None)
    path = folder / f"{stem}.json"
    path.write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if rows:
        (folder / f"{stem}{api_cases.DATA_SUFFIX}").write_text(
            json.dumps({"Data": rows}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def reviewed_cases(cases_dir):
    """The case files a person marked reviewed ("status": "REVIEWED"), as paths relative to cases_dir."""
    cases_dir = Path(cases_dir)
    found = []
    for path in api_cases.find_cases(cases_dir):
        try:
            status = json.loads(path.read_text(encoding="utf-8")).get("status")
        except (OSError, ValueError):
            continue
        if str(status).strip().upper() == REVIEWED:
            found.append(path.relative_to(cases_dir))
    return found


def run(settings, documents=None, parts_limit=None, dry_run=False, replace=False, log=print, replace_reviewed=False):
    model = requirement_settings(settings)
    cases_dir = Path(settings["cases_dir"])
    documents = [Path(d) for d in (documents or settings.get("requirements") or [])]
    if not documents:
        raise SystemExit("no requirement documents: give --doc, or set requirements in the config")
    if not settings.get("openapi"):
        raise SystemExit("no OpenAPI document (openapi in the config): the model needs the API's operations")
    environment = api_cases.load_environment(settings.get("environment"))
    openapi = api_cases.OpenApi.load(settings["openapi"], str(environment.get("baseUrl") or ""))
    operations = openapi.summary()
    sources = environment_sources(settings)
    names = environment_values.variable_names(*sources)

    parts, contexts = [], []
    for document in documents:
        blocks = read_document(document)
        parts += split_parts(blocks, int(model["max_chars_per_call"]), document.name)
        contexts.append(context_text(blocks, model.get("context_sections")))
    context = CONTEXT_SEPARATOR.join(c for c in contexts if c.strip())
    if parts_limit:
        parts = parts[:parts_limit]
    log(f"{len(documents)} documents, {len(parts)} parts, {len(openapi.operations)} API operations, "
        f"shared context {len(context)} chars")
    if dry_run:
        for part in parts:
            prompt = build_prompt(part, operations, environment, model, [], context, names)
            log(f"  part {part['section'][:70]!r}: {len(part['text'])} chars, prompt {len(prompt)} chars "
                f"(~{len(prompt) // 4} tokens)")
        return None

    used = set()
    if cases_dir.exists() and api_cases.find_cases(cases_dir):
        if not replace:
            raise SystemExit(f"{cases_dir} already has cases: --replace to write them again (the old ones are kept "
                             "under .agent/removed beside it)")
        protected = [] if replace_reviewed else reviewed_cases(cases_dir)
        kept = api_cases.keep_copy(cases_dir)
        log(f"the earlier cases are kept in {kept}")
        for rel in protected:                         # reviewed cases stay in place, with their data file
            for name in (rel, rel.with_name(rel.stem + api_cases.DATA_SUFFIX)):
                if (kept / name).is_file():
                    (cases_dir / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(kept / name, cases_dir / name)
            used.add((rel.parent.name, rel.stem.lower()))
        if protected:
            log(f"{len(protected)} reviewed cases kept as they are (--replace-reviewed replaces them too): "
                + ", ".join(p.as_posix() for p in protected))
    cases_dir.mkdir(parents=True, exist_ok=True)

    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    report = {"project": settings.get("name"), "documents": [str(d) for d in documents], "cases": [],
              "not_testable": [], "failed_parts": [], "usage": usage, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    titles, number = [], 0
    for index, part in enumerate(parts, 1):
        log(f"[{index}/{len(parts)}] {part['section'][:80]} ({len(part['text'])} chars)")
        try:
            answer = ask(build_prompt(part, operations, environment, model, titles, context, names), ANSWER_SCHEMA, model,
                         "api test cases", usage)
        except Exception as error:                      # one part failing leaves the others
            log(f"  model call failed: {error}")
            report["failed_parts"].append({"section": part["section"], "error": str(error)[:500]})
            continue
        for item in answer.get("not_testable") or []:
            report["not_testable"].append({**item, "section": part["section"]})
        for proposed in answer.get("cases") or []:
            number += 1
            case = as_case(proposed, number, model["case_id_prefix"], part)
            problems = check_new_case(case, environment, openapi, sources)
            first_errors = [api_cases.describe(p) for p in api_cases.errors(problems)]
            rounds = 0
            while api_cases.errors(problems) and rounds < int(model["fix_rounds"]):
                rounds += 1
                try:
                    fixed = ask(build_fix_prompt(case, api_cases.errors(problems), operations, environment, model,
                                                 context, names), FIX_SCHEMA, model, "api test case fix", usage)["case"]
                except Exception as error:
                    log(f"  fix failed: {error}")
                    break
                if not [s for s in fixed.get("steps") or [] if isinstance(s, dict)]:
                    log("  the fix had no steps: the case is kept as it was")
                    break
                case = as_case(fixed, number, model["case_id_prefix"], part)
                problems = check_new_case(case, environment, openapi, sources)
            case["status"] = NEEDS_REVIEW if api_cases.errors(problems) else READY
            if problems:
                case["problems"] = [api_cases.describe(p) for p in problems]
            path = write_case(case, cases_dir, used)
            titles.append(case["name"])
            report["cases"].append({"case": case["name"], "file": str(path.relative_to(cases_dir)),
                                    "status": case["status"], "fix_rounds": rounds, "first_errors": first_errors,
                                    "errors": len(api_cases.errors(problems)),
                                    "warnings": len(problems) - len(api_cases.errors(problems))})
            log(f"  {case['status']:12} {case['name']}" + (f" ({rounds} fix)" if rounds else ""))
    (cases_dir / REPORT_FILE).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    ready = sum(1 for c in report["cases"] if c["status"] == READY)
    log(f"cases: {len(report['cases'])} ({ready} ready, {len(report['cases']) - ready} need review), "
        f"not testable through the API: {len(report['not_testable'])}, model: {usage['calls']} calls, "
        f"{usage['input_tokens']} in / {usage['output_tokens']} out tokens"
        + (f", ${usage['cost_usd']}" if usage.get("cost_usd") is not None else "") + f" -> {cases_dir}")
    return report


# ============================================================
# Entry
# ============================================================

def main(argv=None):
    parser = argparse.ArgumentParser(description="Write API test cases from requirement documents (AI), checked in code.")
    parser.add_argument("--project", required=True, help="the VALIQE project")
    parser.add_argument("--app", help="the application whose API section is read")
    parser.add_argument("--env", help="the environment whose API address is used (default: the first with one)")
    parser.add_argument("--doc", action="append", help="a requirement document (default: the application's); repeatable")
    parser.add_argument("--parts", type=int, help="only the first N parts (a trial run)")
    parser.add_argument("--dry-run", action="store_true", help="show the parts and prompt sizes; no model call")
    parser.add_argument("--replace", action="store_true", help="replace the cases already in cases_dir")
    parser.add_argument("--replace-reviewed", action="store_true",
                        help="with --replace: also replace the cases marked reviewed (status REVIEWED), kept otherwise")
    parser.add_argument("--generate", action="store_true", help="then generate the tests (layer 2) from the ready cases")
    args = parser.parse_args(argv)
    if not args.app:
        raise SystemExit(f"--app is missing. {api_app_settings.OLD_FORM}")
    settings = project_settings(args.project, args.app, args.env)
    report = run(settings, args.doc, args.parts, args.dry_run, args.replace,
                    replace_reviewed=args.replace_reviewed)
    if args.generate and report is not None:
        import api_test_generator
        api_test_generator.generate(settings)
    return 0 if report is None or not report["failed_parts"] else 3


if __name__ == "__main__":
    sys.exit(main())
