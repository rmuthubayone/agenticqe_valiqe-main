"""
Environment values: the credentials and test data of the environment a run is on (VALIQE GAP-22).

VALIQE starts a run, suite run or build on an application's environment with each of that environment's
credentials as QE_SECRET_<NAME> and each test data override as QE_DATA_<NAME> (NAME: the column's name in capitals,
every other character an underscore: "User name" -> USER_NAME). A test's value for a column is the environment's
when one is set (a test data override), else its data file's, else a credential of the environment (NEW-17: the portal's environment is the fallback), as before.
An API build fills a {{name}} its case does not carry the same way (credential_fallback, NEW-268): test data in plain,
a credential (or a secret-named value) as a reference the run fills in.

The framework runtimes read them the same way (script_support: web_common.data, webCommon data). A Robot test
published into a framework reads them after its data file with the framework map's environment read line
(framework_maps/robot-web.json "environment", written with logging off). A Robot run of the pipeline gets them
through this file as a variable file, so no value is on a command line or in a file:

    robot --variablefile environment_values.py:PASSWORD=QE_SECRET_PASSWORD ...

Usage:
    environment_value("User name")            # (value, is_secret) or None
    environment_names({"PASSWORD": "Password"})  # {"PASSWORD": "QE_SECRET_PASSWORD"} for the set ones
"""

import os
import re

PREFIXES = (("QE_DATA_", False), ("QE_SECRET_", True))
RESERVED = {"QE_DATA_ROW", "QE_DATA_FILE"}          # the data set and data sheet a run reads, not values


def key(name):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(name or "")).strip("_").upper()


def environment_variable(*names, environ=None, own=None):
    """The QE_DATA_ / QE_SECRET_ variable set for the first of names (a test data override first), else None.
    NEW-17 (the one rule: the test case's own value first): when own, the test case's value, is not empty, a
    credential (QE_SECRET_) is not looked at - the environment is only the fallback for what the case leaves out."""
    environ = os.environ if environ is None else environ
    for prefix, secret in PREFIXES:
        if secret and own not in (None, ""):
            continue
        for name in names:
            variable = prefix + key(name)
            if key(name) and variable not in RESERVED and variable in environ:
                return variable
    return None


def environment_value(*names, environ=None, own=None):
    """(value, is_secret) of the environment's value for a column (its names), else None. own: see environment_variable."""
    environ = os.environ if environ is None else environ
    variable = environment_variable(*names, environ=environ, own=own)
    return None if variable is None else (environ[variable], variable.startswith("QE_SECRET_"))


def environment_names(columns, environ=None, own=None):
    """{variable: QE_ variable} of the run's variables ({variable: column}) the environment sets (own: {variable: the
    test case's own value}, see environment_variable)."""
    out = {}
    for variable, column in columns.items():
        found = environment_variable(column, variable, environ=environ, own=(own or {}).get(variable))
        if found:
            out[variable] = found
    return out


def get_variables(*pairs):
    """Robot's variable file: VARIABLE=QE_VARIABLE pairs, each the environment's value (read here, never passed)."""
    out = {}
    for pair in pairs:
        variable, _, source = str(pair).partition("=")
        if variable and source in os.environ and source not in RESERVED and \
                source.startswith(tuple(p for p, _ in PREFIXES)):
            out[variable] = os.environ[source]
    return out


def data_variables(data):
    """{QE_DATA_<NAME>: value} of an environment's test data overrides (environments.json "data", {name: value}): THE
    names a run on the environment gets (qeip.environments.run_variables) and an API build reads (NEW-268)."""
    out = {}
    for name, value in (data or {}).items() if isinstance(data, dict) else ():
        variable = "QE_DATA_" + key(name)
        if key(name) and variable not in RESERVED and value is not None:
            out[variable] = str(value)
    return out


def variable_names(*variable_sets):
    """The names (lower case, as a {{name}} is written) the variables answer to: QE_SECRET_CUSTOMER_ID -> customer_id.
    Names only, never a value: the list a build's prompt shows the model and a check treats as known (NEW-271)."""
    found = set()
    for variables in variable_sets:
        for variable in variables or ():
            for prefix, _ in PREFIXES:
                if str(variable).startswith(prefix) and variable not in RESERVED:
                    found.add(str(variable)[len(prefix):].lower())
    return sorted(found)


def credential_fallback(name, carried, source, data=None):
    """
    THE rule of NEW-17 for a value a generated test needs under a name (a {{name}} of an API case, a column of a UI
    test's data): the test case's own value first; only when the case does not carry it, the environment's - its test
    data overrides and its credentials, matched by name as a run matches them (environment_variable).
    carried: the names (or {name: value}) the case carries; source: {QE_SECRET_<NAME>: value} of the environment's
    credentials (secret_values.source_variables); data: {QE_DATA_<NAME>: value} of its test data (data_variables).
    Which wins when both have the name (NEW-268): for a name the secret rule calls secret (secret_values.is_secret_field)
    the credential - secrets belong in the credentials; for any other name the test data override, as in a UI run
    (QE_DATA_ before QE_SECRET_): it is the value chosen for this environment and may be shown.
    Returns ("case", None), ("environment", QE_SECRET_ variable), ("data", QE_DATA_ variable) - the variable the
    generated file names or reads - or (None, None) when none has it. No value is read here: only its variable's name.
    """

    own = (carried or {}).get(name) if isinstance(carried, dict) else (name if name in (carried or ()) else None)
    if own not in (None, ""):
        return "case", None
    import secret_values                                  # the one secret rule (read lazily: this file is also a
    secret = secret_values.is_secret_field(name)          # Robot variable file)
    found = None
    for names in ((source, data) if secret else (data, source)):
        found = found or environment_variable(name, environ={v: "" for v in names or {}}, own=None)
    if found and found.startswith("QE_SECRET_"):
        return "environment", found
    if found and found.startswith("QE_DATA_"):
        return "data", found
    return None, None
