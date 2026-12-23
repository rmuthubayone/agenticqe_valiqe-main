"""
selfheal for behave (BDD in Python, with Playwright for Python): the
hooks a project's features/environment.py calls. Each scenario is a test;
each Gherkin step running is the evidence of what its element is (SH-13),
and a flow change can be written as a new Gherkin step (editors.bdd).

    # features/environment.py
    from selfheal import behave as selfheal

    def before_all(context):
        selfheal.before_all(context)            # settings: -D selfheal_config=..., selfheal_output=..., selfheal_mode=...
        ...                                     # the project's own: launch the browser, context.page = ...

    def before_scenario(context, scenario):
        selfheal.before_scenario(context, scenario)

    def before_step(context, step):
        selfheal.before_step(context, step)

    def after_step(context, step):
        selfheal.after_step(context, step)

    def after_scenario(context, scenario):
        selfheal.after_scenario(context, scenario)

    def after_all(context):
        selfheal.after_all(context)

(or, with no hooks of its own: from selfheal.behave import *)
"""

import os

from selfheal.adapters.playwright.python_hooks import State, close, install

__all__ = ["before_all", "before_scenario", "before_step", "after_step", "after_scenario", "after_all"]


def setting(context, name, default=None):
    try:
        found = context.config.userdata.get(name)
    except AttributeError:
        found = None
    return found or os.environ.get(name.upper()) or default


def before_all(context):
    install(setting(context, "selfheal_config"), setting(context, "selfheal_output", "selfheal-output"),
            setting(context, "selfheal_mode"))


def before_scenario(context, scenario):
    if State.driver is None:
        return
    feature = getattr(scenario, "feature", None)
    suite = str(getattr(feature, "filename", "") or getattr(scenario, "filename", "") or "features")
    State.driver.start_test(suite, f"{suite} > {scenario.name}", suite)


def before_step(context, step):
    if State.driver is not None:
        State.driver.engine.gherkin = {"text": f"{step.keyword} {step.name}", "keyword": step.keyword,
                                       "feature": str(getattr(step, "filename", "") or "") or None,
                                       "line": getattr(step, "line", None)}


def after_step(context, step):
    if State.driver is not None:
        State.driver.engine.gherkin = None


def after_scenario(context, scenario):
    driver = State.driver
    if driver is None or driver.current is None:
        return
    status = str(getattr(getattr(scenario, "status", None), "name", getattr(scenario, "status", ""))).lower()
    failed = status in ("failed", "error")
    message = ""
    if failed:
        for step in getattr(scenario, "steps", []) or []:
            if getattr(step, "error_message", None):
                message = str(step.error_message)[-2000:]
                break
    driver.end_test(failed, message)


def after_all(context):
    close(write_report=True)
