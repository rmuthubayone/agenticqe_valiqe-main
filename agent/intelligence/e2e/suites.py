"""The suite a step runs, written in the step's folder of the results, never in the framework:

    test step      a copy of the framework's suite file, its imports made absolute (Resource, Library, Variables
                   relative to the suite, and ${CURDIR}), so it runs exactly as in the framework but reads the step's
                   data sheet; the lines the step leaves out ("skip") are taken out of the copy
    keyword step   a suite generated from the plan: the framework's resources, its fixtures (keyword_steps in
                   frameworks.json), one test calling the keywords; keyword calls taken out of a test bring that
                   suite's imports, variables and keywords along

The step folder holds app.json, so the frameworks' data rule (Libraries/DataSource.py: a suite inside a folder with
app.json has its data in <folder>/Data) reads the step's sheet from <step folder>/Data/<suite file name>.<ext>. The
framework's common data (Test Data/Common Test Data) is read as always.
"""
import ast
import json
from pathlib import Path

from e2e import datasheet
from e2e.catalog import components, resolve_import

IMPORTS = ("ResourceImport", "LibraryImport", "VariablesImport")
PATH_SUFFIXES = (".resource", ".robot", ".txt", ".tsv", ".rst", ".py", ".json", ".yaml", ".yml")


def robot_path(path):
    """A path as Robot data: forward slashes (a backslash is Robot's escape character)."""
    return Path(path).as_posix()


def absolute(source):
    """The suite's model, its imports and ${CURDIR} pointing at the original's folder."""
    from robot.api.parsing import Token, get_model          # a Robot step's suite only: never at import
    source = Path(source)
    model = get_model(str(source))
    original = robot_path(source.parent)
    for node in ast.walk(model):
        tokens = getattr(node, "tokens", None)
        if not tokens:
            continue
        if type(node).__name__ in IMPORTS:
            token = node.get_token(Token.NAME)
            if token is not None and token.value:
                value = token.value
                looks_like_path = value.lower().endswith(PATH_SUFFIXES) or "/" in value or "\\" in value
                resolved = resolve_import(value, source.parent) if looks_like_path else None
                if resolved is not None:
                    token.value = robot_path(resolved)
        for token in node.tokens:
            if "${CURDIR}" in token.value:
                token.value = token.value.replace("${CURDIR}", original)
    return model


def copy_test_suite(source, folder, skip=None):
    """The suite file copied into folder with its imports and ${CURDIR} pointing at the original's folder; skip:
    {test: component numbers} taken out of the tests."""
    source = Path(source)
    model = absolute(source)
    for node in ast.walk(model):
        if type(node).__name__ == "TestCase" and node.name in (skip or {}):
            dropped = [c for n, c in enumerate(components(node), 1) if n in skip[node.name]]
            node.body = [item for item in node.body if not any(item is d for d in dropped)]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / source.name
    model.save(str(target))
    return target


def text_of(node):
    """A model node as it is written: its tokens in order."""
    if hasattr(node, "tokens"):
        return "".join(t.value for t in node.tokens)
    out = []
    for name in node._fields:
        value = getattr(node, name, None)
        for child in value if isinstance(value, list) else [value] if value is not None else []:
            out.append(text_of(child))
    return "".join(out)


def borrowed(suites):
    """What a keyword step takes along from the test suites its calls came from: (import lines, variable lines,
    keyword blocks), the first of a name kept."""
    imports, variables, keywords, names = [], [], [], set()
    for source in suites:
        model = absolute(source)
        for section in model.sections:
            kind = type(section).__name__
            for node in section.body:
                node_kind = type(node).__name__
                if kind == "SettingSection" and node_kind in ("LibraryImport", "VariablesImport"):
                    imports.append(text_of(node).rstrip())
                elif kind == "VariableSection" and node_kind == "Variable" and node.name not in names:
                    names.add(node.name)
                    variables.append(text_of(node).rstrip())
                elif kind == "KeywordSection" and node_kind == "Keyword" and node.name.lower() not in names:
                    names.add(node.name.lower())
                    keywords.append(text_of(node).rstrip())
    return list(dict.fromkeys(imports)), variables, keywords


def keyword_suite(plan, scenario, folder, stem):
    """The generated suite of a keyword step."""
    step = plan.step
    lines = ["*** Settings ***",
             f"Documentation    E2E scenario '{scenario.name}', step {step.id} ({plan.framework.name}): generated by",
             f"...              the VALIQE Scenario Builder from {scenario.file.name}; do not edit (it is written again each run)."]
    lines += [f"Resource         {robot_path(r)}" for r in plan.resources]
    imports, variables, keywords = borrowed(plan.borrowed)
    lines += imports
    names = {"suite_setup": "Suite Setup", "suite_teardown": "Suite Teardown", "test_setup": "Test Setup",
             "test_teardown": "Test Teardown"}
    lines += [""] + [f"{names[key]:<17}E2E {names[key]}" for key in names if key in plan.fixtures]
    tags = list(dict.fromkeys(["e2e", f"step:{step.id}", f"framework:{plan.framework.name}"] + list(scenario.tags)))
    lines += ["", "Test Tags        " + "    ".join(tags), ""]
    if variables:
        lines += ["", "*** Variables ***"] + variables + [""]
    lines += ["", "*** Test Cases ***", step.title]
    lines += [f"    {line}" for line in plan.body]
    if plan.fixtures or keywords:
        lines += ["", "", "*** Keywords ***"]
        for key in names:
            if key in plan.fixtures:
                lines += [f"E2E {names[key]}"] + [f"    {line}" for line in plan.fixtures[key]] + [""]
        for block in keywords:
            lines += [block, ""]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}.robot"
    target.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return target


def prepare(plan, scenario, folder):
    """Writes the step's suite, app.json and data sheet into folder; returns (suite file, data sheet)."""
    folder.mkdir(parents=True, exist_ok=True)
    if plan.kind == "test":
        suite = copy_test_suite(plan.suite_source, folder, plan.skip)
    else:
        suite = keyword_suite(plan, scenario, folder, f"{plan.step.id} - {plan.framework.name}")
    (folder / "app.json").write_text(json.dumps({"e2e": "the folder of an E2E step: its data is in Data/"}) + "\n",
                                     encoding="utf-8")
    sheet = folder / "Data" / f"{suite.stem}{plan.framework.extension}"
    datasheet.write_sheet(sheet, [plan.sheet], plan.columns)
    return suite, sheet
