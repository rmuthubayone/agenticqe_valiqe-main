"""
Script plug-in: a test model's page keyword (test_model.py) written as a method of a page class, in the language of a
script framework - Playwright TypeScript, JavaScript or Python - from that framework's map alone
(framework_maps/<framework>.json). Which method does each action is the map's "actions", by the kind of the element
the action is on (action_map.py); how values, elements, variables, statements and comments are written is the map's
"language" (script_language.py). Nothing here names a language: a framework of another language is a map.

It reads ops and writes the method's lines; it reads no Robot line, imports nothing of Robot and needs nothing of it.

    emit_keyword(params, ops, entries, notes, amap, kinds, methods, defaults)
        -> (method body lines, parameters, unsupported ops)

Usage:
    body, params, unsupported = emit_keyword(["email"], ops, entries, amap=script_language.load("playwright-py"))
"""

import json
import re

import action_map
import script_language

OPEN_PATH = "open_path"
# A placeholder of an action map's template: {0} a value, {0:target} the element, {by}, {open_path}.
PLACEHOLDER = re.compile(r"\{(\d+|by|open_path)(?::(\w+))?\}")


def operand_kind(operand):
    from test_model import operand_kind as kind
    return kind(operand)


def value(operand, names, lang):
    """A value operand as an expression of the language."""

    kind = operand_kind(operand)
    if kind == "text":
        return json.dumps(operand["text"], ensure_ascii=False)
    if kind == "var":
        name = operand["var"]
        return lang.specials[name] if name in lang.specials else names.get(name) or lang.var(name)
    if kind == "special":
        return lang.specials[operand["special"]]
    if kind == "raw":
        parts = [lang.xpath_literal(value({"var": part["var"]}, names, lang)) if part.get("quote") == "xpath"
                 else value(part, names, lang) for part in operand["raw"]]
        return parts[0] if len(parts) == 1 else lang.concat(parts)
    raise ValueError(f"not a value: {operand}")


def emit_keyword(params, ops, entries, notes=(), amap=None, kinds=None, methods=None, defaults=None):
    """
    (lines of the method body, its parameters, unsupported ops) of one page keyword. entries: {locator name:
    (key, parameters)} of the page's locator file; notes: the keyword's build notes (the build report's, never
    written into the method: RUL-11); amap: the framework's map; kinds: {locator name: element kind}; methods:
    {page keyword name: its method} (a flow calls its page's methods); defaults: {parameter: default} (a flow's
    switches, off unless the test sets them).
    """

    if amap is None:
        raise ValueError("emit_keyword needs the framework's map")
    lang = script_language.language(amap)
    kinds = kinds or {}
    parameters, body, unsupported = [], [], []
    aliases, names, declared = {}, {}, set()
    opens = any(entry["op"] == "open" for entry in ops)

    for name in params:
        if opens and name == "url":
            continue
        names[name] = lang.var(name)
        declared.add(names[name])
        parameters.append(lang.param(names[name], (defaults or {}).get(name)))

    def target(operand):
        kind = operand_kind(operand)
        if kind == "var" and operand["var"] in aliases:
            operand = {"loc": aliases[operand["var"]]}
            kind = "loc"
        if kind == "loc" and operand["loc"] in entries:
            key, needed = entries[operand["loc"]]
            return lang.locate(key, [(p, names.get(p) or lang.var(p)) for p in needed])
        if kind == "loc":
            return lang.raw(value({"var": operand["loc"]}, names, lang))
        return lang.raw(value(operand, names, lang))

    def fill(template, entry):
        args = entry.get("args") or []

        def one(found):
            key, style = found.group(1), found.group(2)
            if key == "by":
                return json.dumps("value" if entry.get("by") == "value" else "label")
            if key == "open_path":
                return lang.var(OPEN_PATH)
            index = int(key)
            if index >= len(args):
                raise LookupError(index)
            return target(args[index]) if style == "target" else value(args[index], names, lang)

        return PLACEHOLDER.sub(one, template)

    for entry in ops:
        name, args = entry["op"], entry.get("args") or []
        if name == "comment":
            body.append(lang.comment(args[0]["text"]))
            continue
        if name == "resolve":
            aliases[entry["assign"]] = args[0]["loc"]
            continue
        if name == "call":
            # A flow's call of a method of its own page (publish level 2).
            method = (methods or {}).get(args[0]["text"]) or lang.method(snake(args[0]["text"]))
            statement = lang.self_call(method, [value(arg, names, lang) for arg in args[1:]])
            body.append(lang.when(names.get(entry["when"]) or lang.var(entry["when"]), statement)
                        if entry.get("when") else statement)
            continue
        if name == "return":
            body.append(lang.returns(value(args[0], names, lang) if args else lang.specials["NONE"]))
            continue
        assign = None
        if entry.get("assign"):
            assign = lang.var(entry["assign"])
            names[entry["assign"]] = assign
        form = None if name == "unsupported" or entry.get("incomplete") else \
            action_map.template(amap, action_map.action_of(amap, entry), action_map.kind_of(entry, kinds, aliases))
        statement = None
        if form is not None:
            try:
                statement = fill(form, entry)
            except LookupError:
                statement = None
        if statement is None:
            what = (args[0]["text"] if name == "unsupported" and args else
                    f"{name} without the value it acts with" if entry.get("incomplete") else
                    f"the action {name} (no form in the framework map)")
            unsupported.append(what)
            if assign and assign not in declared:
                declared.add(assign)
                body.append(lang.declare_empty(assign))
            body.append(lang.unsupported(f"No {lang.title} form for: {what}"))
            continue
        line = lang.statement(assign, statement, declared)
        body.append(lang.comment(line) if entry.get("disabled") else line)

    if opens:
        # Last, with a default: the test passes its path (open_path) when not the site's root.
        parameters.append(lang.param(lang.var(OPEN_PATH), lang.specials["NONE"]))
    return body, parameters, unsupported


def snake(text):
    from script_publisher import snake as name
    return name(text)
