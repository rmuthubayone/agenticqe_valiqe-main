"""
Secret columns: the one rule that says a data column (or variable) holds a secret, so its value is hidden in
the run console, the run summary, the copies kept in Results, the data-flow view and the execution report.

A name is split into words first (camelCase, snake_case, kebab-case and spaces alike), then a whole secret word
must appear: "Password", "user_password", "ClientSecret", "API Key", "CardNumber" are secrets; "Passenger Name",
"Passport Number", "Bypass Code" are not.

The rule and its words are agent/src's (secret_values.is_secret_field, secret_words.json): every generator,
runtime and report of BayOne VALIQE reads the same one. It is written out in two places that cannot import it:
e2e/robot/ExecutionReport.py (runs inside a framework's own Python) and ui/js/views/e2e.js (the page).
tests/test_e2e_security.py checks that all of them agree.

Usage:
    from e2e.secret_columns import is_secret, masked
    is_secret("Login Password")      # True
    masked("Login Password", "x")    # "***"
"""

import json
import re


def shared():
    """agent/src/secret_values.py, the one secret rule (its words: agent/src/secret_words.json), loaded once for the
    Scenario Builder, the portal and the run (e2e.agent_source; the portal imports it from here: it needs no portal)."""
    from e2e import agent_source
    return agent_source.load("secret_values")


MASK = "***"
SECRET_WORDS = re.compile(shared().secret_pattern())


def words(name):
    """The name as lower-case words: "loginPassword" -> "login password", "API_Key" -> "api key"."""
    return shared().field_words(name)


def is_secret(name):
    return bool(SECRET_WORDS.search(words(name)))


REFERENCE = re.compile(r"^\s*\{\{[^{}]+\}\}\s*$")        # {{secret:Name}}, {{Column}}: a name for a value, not the value


def masked(column, value):
    """The value as it may be shown or kept: hidden when the column is a secret one (empty stays empty); a
    reference ({{secret:Name}}) is no value and stays, so a person sees what a secret is read from."""
    if is_secret(column) and value not in (None, "") and not REFERENCE.match(str(value)):
        return MASK
    return value


def masked_row(row):
    """A data row (dict) with its secret columns hidden."""
    return {k: masked(k, v) for k, v in row.items()}


def argument_name(spec):
    """The name a keyword's argument spec declares: "${password}=x" -> "password"."""
    return re.sub(r"^[$@&]\{([^}]+)\}", r"\1", str(spec)).partition("=")[0]


def masked_args(args, declared=()):
    """A keyword call's arguments with a secret one hidden: by the name the keyword declares at its place, or by its
    own name when written as a named argument (password=...). A reference ({{secret:Name}}) stays."""
    out = []
    for i, value in enumerate(args or []):
        key, eq, typed = value.partition("=") if isinstance(value, str) else ("", "", "")
        if eq and is_secret(key) and typed and not REFERENCE.match(typed):
            out.append(f"{key}={MASK}")
        else:
            out.append(masked(argument_name(declared[i]), value) if i < len(declared) else value)
    return out


def _calls(step):
    """The keyword calls of a scenario step (its "keywords" list, or the step itself)."""
    if isinstance(step.get("keywords"), list):
        return [c for c in step["keywords"] if isinstance(c, dict)]
    return [step] if step.get("keyword") else []


def masked_scenario(content, declared=None):
    """SCN-C: a copy of a scenario (its JSON content) with the secrets typed into it hidden, for whoever may not see
    them and for the audit: scenario data and each step's data and variables by their names, a keyword's arguments
    by the names it declares (declared(framework, keyword): its argument specs) or their own. kept_secrets puts the
    stored values back when such a copy is saved."""
    if not isinstance(content, dict):
        return content
    out = json.loads(json.dumps(content))
    for key in ("data", "shared"):
        if isinstance(out.get(key), dict):
            out[key] = masked_row(out[key])
    for step in out.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for key in ("data", "variables"):
            if isinstance(step.get(key), dict):
                step[key] = masked_row(step[key])
        for call in _calls(step):
            if isinstance(call.get("args"), list):
                call["args"] = masked_args(call["args"], (declared(step.get("framework"), call.get("keyword"))
                                                          if declared else None) or ())
    return out


def kept_secrets(new, old):
    """A scenario saved by someone who saw it masked (masked_scenario): each place sent back hidden keeps the value
    stored there (by step id, call and argument place), so hiding never overwrites a secret."""
    if not isinstance(new, dict) or not isinstance(old, dict):
        return new

    def keep(now, was):
        was = was if isinstance(was, dict) else {}
        return {k: (was.get(k, "") if v == MASK else v) for k, v in now.items()}

    for key in ("data", "shared"):
        if isinstance(new.get(key), dict):
            new[key] = keep(new[key], old.get(key))
    olds = {s.get("id"): s for s in old.get("steps") or [] if isinstance(s, dict) and s.get("id")}
    for step in new.get("steps") or []:
        if not isinstance(step, dict):
            continue
        was = olds.get(step.get("id")) or {}
        for key in ("data", "variables"):
            if isinstance(step.get(key), dict):
                step[key] = keep(step[key], was.get(key))
        before = _calls(was)
        for n, call in enumerate(_calls(step)):
            prior = (before[n].get("args") if n < len(before) else None) or []
            if isinstance(call.get("args"), list):
                call["args"] = [(prior[i] if i < len(prior) else "")
                                if isinstance(a, str) and (a == MASK or a.endswith("=" + MASK)) else a
                                for i, a in enumerate(call["args"])]
    return new
