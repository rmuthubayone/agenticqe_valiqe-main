"""
Schema: field specs shared by the server (validation) and the UI (forms).

A field spec is a dict:
    key        dotted path inside the edited object ("limits.max_depth")
    label      UI label
    type       str | int | float | bool | enum | list | map | objmap | json
    help       one line shown under the field
    default    value used when the field is not set (None: "pipeline default")
    min / max  numeric range;  choices: enum values
    regex      list: every item is a regular expression (checked on save)
    item       objmap: list of field specs for each entry's value
    fixed_keys objmap: entries cannot be added or removed
    readonly   shown, never written
    group      form section

Usage:
    value, error = validate(spec, raw)
    get_path(obj, "limits.max_depth"); set_path(obj, "limits.max_depth", 3)
"""

import json
import re


class _SecretWords:
    """
    The one rule for what looks secret: a name (USER_PASSWORD, cardNumber, "Security Code")
    or a step's text ("Enter the PIN '7219'"). Words are split first (snake_case, camelCase),
    so PIN is a word and shipping is not. Used like a compiled pattern: SECRET_KEY.search(text).
    The rule and its words are agent/src's (secret_values.is_secret_field, secret_words.json), read by
    every generator, runtime, report and model prompt alike.
    """

    def __init__(self):
        self._rule = None

    def rule(self):
        if self._rule is None:
            from e2e.secret_columns import shared      # the one loader of agent/src/secret_values.py
            self._rule = shared()
        return self._rule

    def search(self, text):
        rule = self.rule()
        return re.search(rule.secret_pattern(), rule.field_words(text))


SECRET_KEY = _SecretWords()
MASK = "••••••"


# ============================================================
# Dotted paths
# ============================================================

_MISSING = object()


def get_path(obj, path, default=None):
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_path(obj, path, value):
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        if not isinstance(cur.get(part), dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = value


def del_path(obj, path):
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None:
            return
    if isinstance(cur, dict):
        cur.pop(parts[-1], None)
    # drop parents left empty
    if len(parts) > 1:
        parent = get_path(obj, ".".join(parts[:-1]))
        if parent == {}:
            del_path(obj, ".".join(parts[:-1]))


# ============================================================
# Validation
# ============================================================

def _num(spec, value, cast):
    if isinstance(value, bool):
        raise ValueError("expected a number")
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            raise ValueError("a value is required")
    try:
        number = cast(value)
    except (TypeError, ValueError):
        raise ValueError("expected a number")
    if cast is int and isinstance(value, float) and value != int(value):
        raise ValueError("expected a whole number")
    if spec.get("min") is not None and number < spec["min"]:
        raise ValueError(f"must be at least {spec['min']}")
    if spec.get("max") is not None and number > spec["max"]:
        raise ValueError(f"must be at most {spec['max']}")
    return number


def _strings(value):
    if isinstance(value, str):
        value = [line for line in value.splitlines()]
    if not isinstance(value, list):
        raise ValueError("expected a list")
    out = []
    for item in value:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            raise ValueError("list items must be text")
        item = str(item).strip()
        if item:
            out.append(item)
    return out


def validate(spec, value):
    """(clean value, None) or (None, error message)."""
    kind = spec.get("type", "str")
    try:
        if kind == "str":
            if not isinstance(value, (str, int, float)) or isinstance(value, bool):
                raise ValueError("expected text")
            value = str(value)
            if spec.get("pattern") and not re.fullmatch(spec["pattern"], value):
                raise ValueError(spec.get("pattern_help") or "invalid format")
            if spec.get("required") and not value.strip():
                raise ValueError("a value is required")
            return value, None
        if kind == "int":
            return _num(spec, value, int), None
        if kind == "float":
            return _num(spec, value, float), None
        if kind == "bool":
            if not isinstance(value, bool):
                raise ValueError("expected true or false")
            return value, None
        if kind == "enum":
            if value not in spec.get("choices", []):
                raise ValueError(f"must be one of {', '.join(map(str, spec.get('choices', [])))}")
            return value, None
        if kind == "list":
            items = _strings(value)
            if spec.get("regex"):
                for n, item in enumerate(items, start=1):
                    try:
                        re.compile(item)
                    except re.error as exc:
                        raise ValueError(f"line {n} is not a regular expression ({exc}): {item}")
            words = spec.get("words_per_line")
            for n, item in enumerate(items, start=1):
                if words and len(item.split()) != words:
                    raise ValueError(f"line {n} is not {spec.get('words_help') or f'{words} words'}: {item}")
            return items, None
        if kind == "map":
            if not isinstance(value, dict):
                raise ValueError("expected name / value pairs")
            out = {}
            for k, v in value.items():
                k = str(k).strip()
                if not k:
                    raise ValueError("a name is empty")
                if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                    raise ValueError(f"{k}: value must be text")
                out[k] = str(v)
            return out, None
        if kind == "objmap":
            if not isinstance(value, dict):
                raise ValueError("expected entries")
            out = {}
            for k, entry in value.items():
                if str(k).startswith("//"):               # comments in pipeline JSON files
                    out[str(k)] = entry
                    continue
                if not isinstance(entry, dict):
                    raise ValueError(f"{k}: expected fields")
                clean = dict(entry)                       # keep fields the form does not show
                for sub in spec.get("item", []):
                    if sub["key"] in entry:
                        v, err = validate(sub, entry[sub["key"]])
                        if err:
                            raise ValueError(f"{k}.{sub['key']}: {err}")
                        clean[sub["key"]] = v
                out[str(k)] = clean
            return out, None
        if kind == "json":
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError as exc:
                    raise ValueError(f"invalid JSON: {exc}")
            want = spec.get("json_type")
            if want == "list" and not isinstance(value, list):
                raise ValueError("expected a JSON list")
            if want == "object" and not isinstance(value, dict):
                raise ValueError("expected a JSON object")
            return value, None
        raise ValueError(f"unknown field type {kind}")
    except ValueError as exc:
        return None, str(exc)


def validate_changes(specs, changes):
    """changes: {key: value or None (reset)}. Returns (clean, errors)."""
    by_key = {s["key"]: s for s in specs}
    clean, errors = {}, {}
    for key, value in changes.items():
        spec = by_key.get(key)
        if spec is None:
            errors[key] = "unknown field"
            continue
        if spec.get("readonly"):
            errors[key] = "read-only"
            continue
        if value is None:
            if spec.get("required"):
                errors[key] = "required: it cannot be reset"
                continue
            clean[key] = None
            continue
        v, err = validate(spec, value)
        if err:
            errors[key] = err
        else:
            clean[key] = v
    return clean, errors


# ============================================================
# Secrets
# ============================================================

def secret_cells(value):
    """[(name, value)] of every secret-named field that holds a plain value, anywhere in a data file (the one walk
    the secret values to hide and the secret columns still empty are both taken from)."""
    out = []
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                out += secret_cells(v)
            elif SECRET_KEY.search(str(k)):
                out.append((str(k), v))
    elif isinstance(value, list):
        for v in value:
            out += secret_cells(v)
    return out


def mask_map(values):
    """Copy of a {name: value} map with secret-looking names masked."""
    if not isinstance(values, dict):
        return values
    return {k: (MASK if SECRET_KEY.search(str(k)) and v not in (None, "")
                and not str(v).startswith("${") else v)
            for k, v in values.items()}


def unmask_map(new, old):
    """Masked values sent back by the UI keep their stored value."""
    if not isinstance(new, dict):
        return new
    old = old if isinstance(old, dict) else {}
    return {k: (old.get(k, "") if v == MASK else v) for k, v in new.items()}


def _secret_action(d):
    """An action typing a literal value into a secret-looking field (a password)."""
    v, about = d.get("value"), d.get("field") or d.get("target") or ""
    return isinstance(v, str) and v and not v.startswith("${") and bool(SECRET_KEY.search(
        about if isinstance(about, str) else json.dumps(about)))


def mask_deep(value, key=""):
    """A copy with values under secret-looking keys masked, and the literal value an action types
    into a secret-looking field (${secret:...} / ${env:...} references kept: they are names)."""
    if isinstance(value, dict):
        out = {k: mask_deep(v, k) for k, v in value.items()}
        if _secret_action(value):
            out["value"] = MASK
        return out
    if isinstance(value, list):
        return [mask_deep(v, key) for v in value]
    if isinstance(value, str) and key and SECRET_KEY.search(key) and value and not value.startswith("${"):
        return MASK
    return value


def _masked_values(value, out):
    """{(masked dict without the key, key): stored value} for every value mask_deep hides."""
    if isinstance(value, dict):
        masked = mask_deep(value)
        for k, v in value.items():
            if masked.get(k) == MASK and v != MASK:
                rest = {x: y for x, y in masked.items() if x != k}
                out.setdefault((json.dumps(rest, sort_keys=True), k), v)
        for v in value.values():
            _masked_values(v, out)
    elif isinstance(value, list):
        for v in value:
            _masked_values(v, out)
    return out


def unmask_deep(new, old):
    """A value edited from mask_deep(old): each masked value sent back keeps the stored value of the
    same entry (the same other fields, wherever it moved). ValueError when there is none to keep."""
    stored = _masked_values(old, {})

    def walk(v):
        if isinstance(v, dict):
            out = {k: walk(x) for k, x in v.items()}
            for k, x in v.items():
                if x == MASK:
                    rest = {a: b for a, b in v.items() if a != k}
                    key = (json.dumps(rest, sort_keys=True), k)
                    if key not in stored:
                        raise ValueError(f"a hidden value ({k}) has no stored value to keep: type it again")
                    out[k] = stored[key]
            return out
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v

    return walk(new)
