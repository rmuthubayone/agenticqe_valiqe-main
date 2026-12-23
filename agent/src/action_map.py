"""
Action map: which keyword or method of a framework does each action of the test model, by the kind of element it
acts on (element_kind.py). One JSON file per framework, framework_maps/<framework>.json - the only place a
framework's keyword names live: a customer's framework with its own keywords is supported by changing its map,
not the generators.

    load(framework_or_path)        the map ({"framework", "language", "selectors", "actions"})
    action_of(amap, op)            the op's action: "<action>_secret" when the map has one and the value is a secret
    pick(which)                    how a selector names its "first" or "last" match (every UI map's "pick")
    template(amap, action, kind)   the action's template for that element kind ("*" when the kind has none of its
                                   own), None when the map has no form for the action
    kind_of(op, kinds, aliases)    the element kind an op acts on: its first locator operand's ("*" when none)
    unmapped(amap, ops)            the actions of ops the map has no form for (named, never dropped)

A map's "actions": {action: {kind or "*": template}}; a template is a line (or a list of lines) of the framework's
language with placeholders the language's writer fills (plugin_robot.py, plugin_script.py).

Usage:
    amap = action_map.load("robot")
    action_map.template(amap, "click_as_user", "link")     # "Click As User    {0}"
"""

import json
from functools import lru_cache
from pathlib import Path

from test_model import operand_kind

MAPS_DIR = Path(__file__).resolve().parent / "framework_maps"
ANY = "*"


@lru_cache(maxsize=None)
def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def ui_names():
    """The names of the UI framework maps: a map with an "api" block and no UI "files" or "runner" (the API-only
    maps) is not one."""

    names = []
    for path in sorted(MAPS_DIR.glob("*.json")):
        amap = _read(str(path.resolve()))
        if amap.get("api") and not (amap.get("files") or amap.get("runner")):
            continue
        names.append(path.stem)
    return names


def load(framework):
    """A framework's map by name (framework_maps/<name>.json) or by the path of a map file."""

    path = Path(framework)
    if not path.suffix:
        path = MAPS_DIR / f"{framework}.json"
    if not path.is_file():
        raise ValueError(f"no action map for {framework!r} ({path})")
    amap = _read(str(path.resolve()))
    if not isinstance(amap.get("actions"), dict):
        raise ValueError(f"{path}: an action map needs \"actions\"")
    return amap


def pick(which):
    """How a selector names one of several matches ("first" or "last"): the form every UI map gives under "pick"
    (one locator file serves every framework of a project, so they must agree). ValueError when a map has none or
    two maps differ: data to fix in the maps, never a guess."""

    forms = {name: (load(name).get("pick") or {}).get(which) for name in ui_names()}
    if not forms or None in forms.values() or len(set(forms.values())) != 1:
        raise ValueError(f"the framework maps give no single \"pick\" form for {which!r}: {forms}")
    return next(iter(forms.values()))


def template(amap, action, kind=ANY):
    """The action's template for the element kind, else its "*" one; None when the map has no form for it."""

    forms = amap["actions"].get(action) or {}
    return forms.get(kind or ANY) or forms.get(ANY)


SECRET_SUFFIX = "_secret"


def action_of(amap, op):
    """The action an op is written as: its own, or "<action>_secret" when the map has that form and a value the op
    acts with (not its element) is a variable named as a secret (the one shared rule, secret_values): the form a
    framework fills a secret with so the run never logs it (Robot Browser: Fill Secret). Data in the map, not code."""

    name = op["op"]
    if name + SECRET_SUFFIX not in amap["actions"]:
        return name
    import secret_values
    for operand in (op.get("args") or [])[1:]:
        if operand_kind(operand) == "var" and secret_values.is_secret_field(operand["var"]):
            return name + SECRET_SUFFIX
    return name


def kind_of(op, kinds, aliases=None):
    """The kind of the element an op acts on: its first locator operand (a resolved alias counts), "*" without one."""

    aliases = aliases or {}
    for operand in op.get("args") or []:
        kind = operand_kind(operand)
        name = operand.get("loc") if kind == "loc" else aliases.get(operand.get("var")) if kind == "var" else None
        if name:
            return kinds.get(name) or ANY
    return ANY


def unmapped(amap, ops, language_forms=()):
    """The actions of the ops neither the map nor the language itself (language_forms) writes."""

    return sorted({op["op"] for op in ops if op["op"] not in amap["actions"] and op["op"] not in language_forms})
