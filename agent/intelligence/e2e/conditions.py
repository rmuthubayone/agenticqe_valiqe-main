"""Conditions of a scenario (GAP-27): when a step waits until something holds, when a branch runs, while a loop goes
on. A condition is data in the scenario, never code:

    {"value": "{{check.Status}}", "is": "equals", "to": "Done"}
    {"all": [<condition>, ...]}   {"any": [<condition>, ...]}   {"not": <condition>}

"value" is a text with {{references}} (e2e/refs.py: a value an earlier step produced, the scenario data, the run);
"is" one of OPERATORS; "to" what it is compared with (references too). A value nothing gives yet makes the condition
not hold (it says so); an unknown operator or a badly formed condition is refused when the scenario is read.

Usage:
    conditions.parse(value, where)                 # the condition checked, or ConfigError
    conditions.check(condition, context, after)    # (holds, in words); after: the step it is checked after
    conditions.words(condition)                    # the condition in words, for the page and the console
"""
import re

from e2e.refs import RefError

OPERATORS = ("equals", "not equals", "contains", "not contains", "matches", "empty", "not empty",
             "more than", "less than", "at least", "at most")
NO_OPERAND = ("empty", "not empty")
NUMBERS = ("more than", "less than", "at least", "at most")
PATTERN_MOST = 500          # the longest pattern "matches" takes (a pattern can come from data: BUG-78)


class ConditionError(ValueError):
    pass


def parse(value, where):
    """The condition as given, checked: a ConditionError names what is wrong."""
    if not isinstance(value, dict) or not value:
        raise ConditionError(f"{where}: a condition is {{\"value\": \"{{{{step.Column}}}}\", \"is\": \"equals\", "
                             f"\"to\": \"...\"}}, or {{\"all\" / \"any\": [...]}}, or {{\"not\": ...}}")
    for key in ("all", "any"):
        if key in value:
            if set(value) != {key} or not isinstance(value[key], list) or not value[key]:
                raise ConditionError(f"{where}: \"{key}\" is a list of conditions, alone")
            return {key: [parse(c, f"{where}, {key} {i}") for i, c in enumerate(value[key], 1)]}
    if "not" in value:
        if set(value) != {"not"}:
            raise ConditionError(f"{where}: \"not\" is one condition, alone")
        return {"not": parse(value["not"], f"{where}, not")}
    unknown = set(value) - {"value", "is", "to"}
    if unknown:
        raise ConditionError(f"{where}: unknown field(s) {', '.join(sorted(unknown))} (value, is, to)")
    if not isinstance(value.get("value"), str) or not value["value"].strip():
        raise ConditionError(f"{where}: \"value\" is the text checked, e.g. \"{{{{step.Status}}}}\"")
    operator = " ".join(str(value.get("is") or "equals").lower().split())
    if operator not in OPERATORS:
        raise ConditionError(f"{where}: \"is\" is one of {', '.join(OPERATORS)}")
    if operator not in NO_OPERAND and "to" not in value:
        raise ConditionError(f"{where}: \"is\": \"{operator}\" needs \"to\"")
    if operator == "matches":
        try:
            pattern(str(value["to"]))           # as written; checked again with its references' values in a run
        except ConditionError as error:
            raise ConditionError(f"{where}: \"to\": {error}") from None
    out = {"value": value["value"], "is": operator}
    if operator not in NO_OPERAND:
        out["to"] = value["to"] if isinstance(value["to"], str) else str(value["to"])
    return out


def words(condition):
    """The condition in words."""
    if "all" in condition:
        return " and ".join(f"({words(c)})" for c in condition["all"])
    if "any" in condition:
        return " or ".join(f"({words(c)})" for c in condition["any"])
    if "not" in condition:
        return f"not ({words(condition['not'])})"
    return f"{condition['value']} {condition['is']}" + (f" {condition['to']}" if "to" in condition else "")


def _number(text):
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return None


def pattern(to):
    """The pattern of "matches", compiled with the value it has in the run (references resolved); a
    ConditionError when it is too long or not a pattern (BUG-78)."""
    if len(to) > PATTERN_MOST:
        raise ConditionError(f"the pattern is {len(to)} characters long: at most {PATTERN_MOST}")
    try:
        return re.compile(to)
    except re.error as error:
        raise ConditionError(f"'{to[:80]}' is not a pattern: {error}") from None


def compare(value, operator, to):
    """Whether value <operator> to holds; a ConditionError when it cannot be told (a bad pattern)."""
    text = "" if value is None else str(value)
    if operator == "empty":
        return text.strip() == ""
    if operator == "not empty":
        return text.strip() != ""
    if operator == "equals":
        return text == to
    if operator == "not equals":
        return text != to
    if operator == "contains":
        return to in text
    if operator == "not contains":
        return to not in text
    if operator == "matches":
        return pattern(to).search(text) is not None
    a, b = _number(text), _number(to)
    if a is None or b is None:
        return False
    return {"more than": a > b, "less than": a < b, "at least": a >= b, "at most": a <= b}[operator]


def check(condition, context, after=None):
    """(holds, in words) of a condition in a run (context: e2e/refs.Context), checked after the step `after` (its
    own values count), or before every step when None... A value nothing gives yet: it does not hold."""
    if "all" in condition or "any" in condition:
        key = "all" if "all" in condition else "any"
        results = [check(c, context, after) for c in condition[key]]
        holds = all(r[0] for r in results) if key == "all" else any(r[0] for r in results)
        return holds, f" {'and' if key == 'all' else 'or'} ".join(f"({r[1]})" for r in results)
    if "not" in condition:
        holds, said = check(condition["not"], context, after)
        return not holds, f"not ({said})"
    try:
        value, _ = context.resolve(condition["value"], after, secret=None, after=True)
        to, _ = context.resolve(condition.get("to", ""), after, secret=None, after=True)
    except RefError as error:
        return False, f"{condition['value']}: {error}"
    holds = compare(value, condition["is"], "" if to is None else str(to))
    shown = "" if value is None else str(value)
    return holds, f"'{shown[:80]}' {condition['is']}" + (f" '{to}'" if "to" in condition else "") + \
        (" (holds)" if holds else " (does not hold)")
