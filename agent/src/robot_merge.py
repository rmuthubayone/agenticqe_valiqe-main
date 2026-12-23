"""
Robot files read by what they hold: sections, keyword and test blocks, variables - as the Robot file readers need them
(robot_check.py checks a published suite before a run; framework_index.py reads a framework's keywords and variables).

    sections(lines)        [{"kind", "header", "body"}]
    blocks(body)           (lead lines, [(name, lines)]) of a keyword or test section
    variables(body)        [{"key", "name", "value", "lines"}] of a variable section
    variable_values(text)  {variable key: value} of a file
    keyword_blocks(text)   {keyword key: (name, its lines after the name)} of a file

(The three-way merge of a person's edits, and the renames found by body, belonged to the retired Robot-only publisher;
the shared publish engine keeps a hand-edited file whole.)
"""

import re


SECTION = re.compile(r"^\*{3}\s*(.*?)\s*\*{3}\s*$")
VARIABLE_LINE = re.compile(r"^([$@&%]\{[^}]+\})(\s*=)?(\s{2,}|\t|$)(.*)$")
VARIABLE_USE = re.compile(r"(?<!\\)\$\{([^{}]+)\}")
CELL_SPLIT = re.compile(r"\s{2,}|\t")
BLOCK_SECTIONS = ("keywords", "test cases", "tasks")


def lines_of(text):
    return str(text or "").splitlines()


def key(name):
    """A Robot name as Robot compares it: case, spaces and underscores ignored."""

    return re.sub(r"[\s_]", "", str(name or "")).lower()


def bare(variable):
    """'${NAME}' -> 'NAME'."""

    return variable[2:-1] if len(variable) > 3 else variable


# ============================================================
# Sections, blocks, variables
# ============================================================

def sections(lines):
    """
    [{"kind", "header", "body"}]: the lines before the first header
    (kind ""), then each section; a body without its trailing blank lines.
    """

    found = [{"kind": "", "header": None, "body": []}]

    for line in lines:
        match = SECTION.match(line)
        if match:
            found.append({"kind": match.group(1).strip().lower(), "header": line, "body": []})
        else:
            found[-1]["body"].append(line)

    for section in found:
        while section["body"] and not section["body"][-1].strip():
            section["body"].pop()

    return found


def blocks(body):
    """(lines before the first block, [(name, lines)]) of a keyword or test section."""

    lead, found = [], []

    for line in body:
        if line.strip() and not line[0].isspace() and not line.startswith("#"):
            found.append((line.strip(), [line]))
        elif found:
            found[-1][1].append(line)
        else:
            lead.append(line)

    for _, lines in found:
        while lines and not lines[-1].strip():
            lines.pop()

    return lead, found


def variables(body):
    """
    [{"key", "name", "value", "lines"}] of a variable section: lines -
    the comments before it, its line and its continuation lines; the
    section's other lines are an entry with key None.
    """

    found, waiting = [], []

    for line in body:
        match = VARIABLE_LINE.match(line)
        if match:
            found.append({"key": key(bare(match.group(1))), "name": match.group(1),
                          "value": match.group(4).strip(), "lines": waiting + [line]})
            waiting = []
        elif line.strip().startswith("...") and found and not waiting:
            found[-1]["lines"].append(line)
            found[-1]["value"] += " " + line.strip()[3:].strip()
        elif line.strip():
            waiting.append(line)

    if waiting:
        found.append({"key": None, "name": None, "value": None, "lines": waiting})

    return found


def variable_values(text):
    """{variable key: value} of a file's variable sections."""

    return {entry["key"]: entry["value"]
            for section in sections(lines_of(text)) if section["kind"] == "variables"
            for entry in variables(section["body"]) if entry["key"]}


def keyword_blocks(text):
    """{keyword key: (name, its lines after the name)} of a file's keyword sections."""

    return {key(name): (name, lines[1:])
            for section in sections(lines_of(text)) if section["kind"] == "keywords"
            for name, lines in blocks(section["body"])[1]}
