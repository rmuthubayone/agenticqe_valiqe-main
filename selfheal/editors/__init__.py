"""
Editors: Accept's change to a framework's script - one locator value,
nothing else. One editor per way a framework writes its selectors
(robot.py: Robot Framework files; files.py: a value in a locator file or
the code - Playwright TypeScript, JavaScript, Python; selenium_locator.py:
a By locator in plain Selenium's Python code); each finds where
the value is written (locate) and changes only it (apply), with a backup
to undo (common.py). A record's "adapter" says which: Robot's records
(and those written before there was a field) are Robot's.

Usage:
    target = locate(record, config)
    change = apply(adapter_of(record), target, new_value, state_dir, config, suite=..., root=...)
    undo(change["id"], state_dir)
"""

ROBOT = "robot"
SELENIUM_PY = "selenium-py"                                 # plain Selenium in Python (adapters/selenium_py)
FILE_KINDS = ("json", "yaml", "properties", "literal")      # a value the files editor changes (selfheal.locators)


def adapter_of(record):
    return (record or {}).get("adapter") or ROBOT


def locate(record, config=None):
    """Where the record's selector is written: {"file", "line", ...} or {"error"}."""

    if adapter_of(record) == SELENIUM_PY:
        from selfheal.editors import selenium_locator
        return selenium_locator.locate(record, config)
    if adapter_of(record) == ROBOT:
        from selfheal.editors import robot
        found = robot.locate(record)
        if "error" not in found or not record.get("old"):
            return found
        # A Robot framework that keeps its selectors outside its Robot files - locator files (Resolve Locator
        # <Page>.<key>: the keyword gets ${selector}), a Python or YAML variable file: the value is changed
        # where it is written, as for Playwright.
        from selfheal.editors import files
        in_files = files.locate(record, config)
        return in_files if "error" not in in_files else found
    from selfheal.editors import files
    found = files.locate(record, config)
    if "error" in found:
        # Not written as one string: a locator built in the code (getByRole(...)) - the call itself is changed.
        from selfheal.editors import code_locator
        in_code = code_locator.locate(record, config)
        if "error" not in in_code:
            return in_code
    return found


def apply(adapter, target, new_value, state_dir, config=None, suite=None, root=None, record_id=None):
    if adapter == SELENIUM_PY:
        from selfheal.editors import selenium_locator
        return selenium_locator.apply(target, new_value, state_dir, config=config, root=root, record_id=record_id)
    if (target or {}).get("kind") == "call":
        from selfheal.editors import code_locator
        return code_locator.apply(target, new_value, state_dir, config=config, root=root, record_id=record_id)
    if adapter == ROBOT and (target or {}).get("kind") not in FILE_KINDS:
        from selfheal.editors import robot
        return robot.apply(target, new_value, state_dir, suite=suite, record_id=record_id)
    from selfheal.editors import files
    return files.apply(target, new_value, state_dir, config=config, root=root, record_id=record_id)


def undo(change_id, state_dir):
    from selfheal.editors import common
    return common.undo(change_id, state_dir)
