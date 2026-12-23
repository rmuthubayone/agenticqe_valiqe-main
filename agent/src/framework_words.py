"""
The framework's words in the model prompts (RUL-22): every prompt names the project's own framework and what its
reusable steps are called (a Robot keyword, a Playwright page method) from the framework's map ("prompt" block of
framework_maps/<framework>.json), never another framework's words.

The build (orchestrator.py) names the framework its test is built in through FRAMEWORK_ENV, so every stage it starts
(the plan, locate, generate and supervisor scripts) reads the same words; none named: the publisher's default.

    words()                {framework, code, unit, units, Unit, Units} of the build's framework
    fill(text)             text with each {fw:<word>} replaced by that word
"""

import os
import re

import script_language

FRAMEWORK_ENV = "QE_BUILD_FRAMEWORK"
TOKEN = re.compile(r"\{fw:(\w+)\}")


def current():
    """The framework the build's test is built in (FRAMEWORK_ENV); none named: "" (no framework is a default)."""

    named = os.environ.get(FRAMEWORK_ENV, "").strip()
    return script_language.canonical(named) if named else ""


def words(framework=None):
    """The framework's prompt words (its map's "prompt" block); a map without one: its title, "step" and "steps".
    No framework named or chosen: the neutral words alone (no title)."""

    chosen = framework or current()
    amap = script_language.load(chosen) if chosen else {}
    block = {k: v for k, v in (amap.get("prompt") or {}).items() if k != "//"}
    title = amap.get("title") or amap.get("framework") or ""
    defaults = {"framework": title, "code": title, "unit": "step", "units": "steps", "Unit": "Step", "Units": "Steps"}
    return {**defaults, **block}


def fill(text, framework=None):
    """The text with each {fw:<word>} replaced by the framework's word (an unknown word is left as it is)."""

    known = words(framework)
    return TOKEN.sub(lambda m: known.get(m.group(1), m.group(0)), text)
