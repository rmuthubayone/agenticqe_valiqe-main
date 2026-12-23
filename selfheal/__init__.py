"""
selfheal: self-healing for existing test frameworks.

    robot --listener selfheal.Listener Tests/                    Robot Framework + Browser or SeleniumLibrary
    NODE_OPTIONS=--require .../adapters/playwright/js/register.js  Playwright Test (TypeScript / JavaScript)
    pytest -p selfheal.playwright tests/                          Playwright for Python
    pytest -p selfheal.selenium tests/                            Selenium for Python (pytest, unittest)

The core (engine, config, selectors, classify, baseline, match, models,
records, report, editors) has no framework imports; each adapter
(selfheal/adapters/) plugs it into one framework.
"""

__version__ = "0.1.0"


def __getattr__(name):
    # The Robot listener only when asked for: the core stays free of Robot imports.
    if name == "Listener":
        from selfheal.adapters.robot_browser.listener import Listener
        return Listener
    raise AttributeError(name)
