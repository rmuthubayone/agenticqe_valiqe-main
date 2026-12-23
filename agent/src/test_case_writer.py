"""
Test case writer: a manual test case as people write it (a text or
Markdown file, a Word document, an Excel sheet) turned into the test
case JSON the pipeline reads (test_case_format.py), by the model
agent/model_config.json names for "test_case" (Claude by default).

The steps stay the author's words. The model only finds them: it splits
the text into the objective, preconditions, steps and expected results
and leaves out step numbers, bullets and table columns. Code checks
every step it gives is in the source as written (case, spaces and quote
styles aside); an answer with a reworded or invented step is refused
and asked again with what was wrong, then (escalate_to) asked of Claude.

What would make a step buildable but is not the author's - a step with
no action word, a value that could be test data (||value||) - is in the
review file next to the test case as a suggestion, never applied:
the test case is the author's, changed by the author only.

An existing test case file is never overwritten.

Usage:
    python agent\\src\\test_case_writer.py <manual test case file> [<test case .json>]
        default output: agent\\input\\test_cases\\<name>\\<name>.json,
        with <name>.review.json beside it
"""

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ElementTree
import zipfile
from pathlib import Path

import model_backend
import untrusted_text
import test_case_format
from model_usage import record as record_model_usage
from workspace import input_dir


# ============================================================
# Configuration
# ============================================================

TEXT_SUFFIXES = {".txt", ".md", ".text", ".feature", ".csv"}
MAX_ATTEMPTS = 2           # the configured backend, then once more with the problems
MAX_SOURCE_CHARS = 60000

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "objective": {"type": "string"},
        "objective_written_by_model": {"type": "boolean"},
        "preconditions": {"type": "array", "items": {"type": "string"}},
        "steps": {"type": "array", "items": {"type": "string"}},
        "expected_results": {"type": "array", "items": {"type": "string"}},
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"step": {"type": "integer"}, "suggestion": {"type": "string"},
                               "why": {"type": "string"}},
                "required": ["step", "suggestion", "why"],
            },
        },
        "unclear": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["objective", "objective_written_by_model", "preconditions", "steps", "expected_results",
                 "suggestions", "unclear"],
}

WORD_NAMESPACE = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
SHEET_NAMESPACE = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


# ============================================================
# Reading the manual test case
# ============================================================

def docx_text(path):
    """The paragraphs of a Word document, a table row as its cells joined by " | "."""

    with zipfile.ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))

    def text_of(node):
        return "".join(t.text or "" for t in node.iter(f"{WORD_NAMESPACE}t")).strip()

    lines = []
    body = root.find(f"{WORD_NAMESPACE}body")

    for block in list(body) if body is not None else []:
        if block.tag == f"{WORD_NAMESPACE}p":
            lines.append(text_of(block))
        elif block.tag == f"{WORD_NAMESPACE}tbl":
            for row in block.iter(f"{WORD_NAMESPACE}tr"):
                cells = [text_of(cell) for cell in row.iter(f"{WORD_NAMESPACE}tc")]
                lines.append(" | ".join(cells))

    return "\n".join(line for line in lines if line.strip())


def xlsx_text(path):
    """Each sheet's rows, the cells joined by " | ", under the sheet's name."""

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared = []

        if "xl/sharedStrings.xml" in names:
            for item in ElementTree.fromstring(archive.read("xl/sharedStrings.xml")).iter(f"{SHEET_NAMESPACE}si"):
                shared.append("".join(t.text or "" for t in item.iter(f"{SHEET_NAMESPACE}t")))

        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        titles = [sheet.get("name") for sheet in workbook.iter(f"{SHEET_NAMESPACE}sheet")]
        sheets = sorted((n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
                        key=lambda n: int(re.search(r"(\d+)", n).group(1)))
        lines = []

        for index, name in enumerate(sheets):
            lines.append(f"# Sheet: {titles[index] if index < len(titles) else name}")

            for row in ElementTree.fromstring(archive.read(name)).iter(f"{SHEET_NAMESPACE}row"):
                cells = []

                for cell in row.iter(f"{SHEET_NAMESPACE}c"):
                    value = cell.find(f"{SHEET_NAMESPACE}v")
                    inline = cell.find(f"{SHEET_NAMESPACE}is")

                    if cell.get("t") == "s" and value is not None:
                        cells.append(shared[int(value.text)])
                    elif inline is not None:
                        cells.append("".join(t.text or "" for t in inline.iter(f"{SHEET_NAMESPACE}t")))
                    else:
                        cells.append(value.text if value is not None and value.text else "")

                if any(c.strip() for c in cells):
                    lines.append(" | ".join(c.strip() for c in cells))

    return "\n".join(lines)


def read_source(path):
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix == ".docx":
        return docx_text(path)
    if suffix == ".xlsx":
        return xlsx_text(path)
    if suffix in TEXT_SUFFIXES or not suffix:
        return path.read_text(encoding="utf-8-sig")

    raise ValueError(f"{path.name}: a manual test case is read from {', '.join(sorted(TEXT_SUFFIXES))}, "
                     ".docx or .xlsx")


# ============================================================
# The model's answer and its checks
# ============================================================

def action_words():
    catalog = test_case_format.load_catalog()

    return sorted({word for word, _ in catalog["words"]}, key=str.lower)


def build_prompt(source, problems_before=()):
    marker_open, marker_close = test_case_format.data_markers()
    lines = [
        "Below is a manual test case as a tester wrote it. Turn it into this JSON:",
        "- objective: the test's objective, title or summary as written. When it has none, write one sentence "
        "of what the steps verify and set objective_written_by_model to true.",
        "- preconditions: the preconditions as written ([] when none).",
        "- steps: the steps in order, one sentence each, COPIED EXACTLY in the author's words. Do not reword, "
        "correct, merge, split or add steps. Leave out only step numbers, bullets and table separators (|). "
        "When a table row has the action and its expected result in different columns, the step is the action "
        "column's text and the expected result goes to expected_results.",
        "- expected_results: the expected results as written, in order.",
        "- suggestions: for a step the pipeline may not understand, a suggested sentence (the step stays as "
        "written; a person decides). Suggest when a step has none of these action words: "
        + ", ".join(action_words())
        + f"; or when a value the step types or selects could be test data, written {marker_open}value{marker_close}. "
        "step is the step's number (1 = first).",
        "- unclear: text you could not place (a note, a row that is neither a step nor a result).",
    ]

    if problems_before:
        lines += ["", "Your previous answer was refused for these reasons; answer again without them:"]
        lines += [f"- {problem}" for problem in problems_before]

    lines += ["", untrusted_text.NOTE, "", "Manual test case:", untrusted_text.wrap("test case", source[:MAX_SOURCE_CHARS])]

    return "\n".join(lines)


QUOTES = {"“": '"', "”": '"', "‘": "'", "’": "'", " ": " "}


def comparable(text):
    """Lower case, one space, straight quotes, no table bars: how a step is looked for in its source."""

    text = "".join(QUOTES.get(ch, ch) for ch in str(text or ""))
    text = text.replace("|", " ")

    return " ".join(text.lower().split())


def leading_number(text):
    return re.sub(r"^\s*(?:step\s*)?(?:\d+[.):\-]?|[-*•])\s+", "", str(text or ""), flags=re.I)


def answer_problems(answer, source):
    """Why an answer cannot be the test case ([] when it can)."""

    problems = []
    where = comparable(source)
    steps = answer.get("steps") or []

    if not steps:
        problems.append("there are no steps")

    for number, step in enumerate(steps, start=1):
        text = comparable(leading_number(step)).rstrip(".")

        if not text:
            problems.append(f"step {number} is empty")
        elif text not in where:
            problems.append(f"step {number} is not in the test case as written: {step!r}")

    if not str(answer.get("objective") or "").strip():
        problems.append("the objective is empty")

    return problems


def test_case_of(answer):
    test_case = {"objective": " ".join(str(answer["objective"]).split())}

    if answer.get("preconditions"):
        test_case["preconditions"] = [str(p).strip() for p in answer["preconditions"] if str(p).strip()]

    test_case["steps"] = [leading_number(step).strip() for step in answer["steps"]]
    test_case["expected_results"] = [str(e).strip() for e in answer.get("expected_results") or [] if str(e).strip()]

    return test_case


def ask(source, ask_model=None):
    """
    (answer, tries): the first answer passing answer_problems, or None.
    ask_model(prompt, schema, attempt) -> Ollama-shaped result; default:
    the "test_case" backend, the last attempt escalated.
    """

    if ask_model is None:
        def ask_model(prompt, schema, attempt):
            return model_backend.generate(prompt, schema, "test_case", escalated=attempt == MAX_ATTEMPTS)

    tries = []
    problems = []

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = ask_model(build_prompt(source, problems), ANSWER_SCHEMA, attempt)
            record_model_usage(result, "test_case", "test case", attempt=attempt)
            answer = json.loads(result.get("response") or "{}")
        except (ValueError, OSError) as error:
            tries.append({"attempt": attempt, "error": str(error)})
            problems = []
            continue

        problems = answer_problems(answer, source)
        tries.append({"attempt": attempt, "model": result.get("model"), "backend": result.get("backend") or "local",
                      "problems": problems})

        if not problems:
            return answer, tries

    return None, tries


# ============================================================
# Entry
# ============================================================

def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "test_case"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Turn a manual test case into the pipeline's test case JSON.")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args(argv)

    name = slug(args.source.stem)
    output = args.output or input_dir("test_cases", __file__) / name / f"{name}.json"
    review_file = output.with_name(f"{output.stem}.review.json")

    if output.exists():
        print(f"ERROR: {output} exists already; a test case is never overwritten (give another output path)")
        return 1

    source = read_source(args.source)
    entry = model_backend.activity("test_case")
    print(f"Source : {args.source} ({len(source)} characters)")
    print(f"Model  : {entry['use']}" + (f", then {entry['escalate_to']}" if entry["escalate_to"] else ""))

    answer, tries = ask(source)

    for attempt in tries:
        print(f"  attempt {attempt['attempt']} ({attempt.get('model') or '-'}): "
              + ("; ".join(attempt.get("problems") or []) or attempt.get("error") or "accepted"))

    if answer is None:
        print("ERROR: no answer kept the steps as written; nothing written")
        return 1

    test_case = test_case_of(answer)
    review = {
        "source": str(args.source),
        "test_case": str(output),
        "tries": tries,
        "objective_written_by_model": bool(answer.get("objective_written_by_model")),
        "problems": test_case_format.problems(test_case),
        "suggestions": answer.get("suggestions") or [],
        "unclear": answer.get("unclear") or [],
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(test_case, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    review_file.write_text(json.dumps(review, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"Test case : {output} ({len(test_case['steps'])} steps)")
    print(f"Review    : {review_file}")

    for problem in review["problems"]:
        print(f"  PROBLEM: {problem}")
    for suggestion in review["suggestions"]:
        print(f"  SUGGESTION step {suggestion.get('step')}: {suggestion.get('suggestion')} ({suggestion.get('why')})")
    if review["objective_written_by_model"]:
        print("  NOTE: the source has no objective; the model wrote one - review it")

    return 0


if __name__ == "__main__":
    sys.exit(main())
