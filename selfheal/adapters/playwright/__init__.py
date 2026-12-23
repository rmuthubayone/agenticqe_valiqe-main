"""
Playwright: selfheal for tests written with Playwright, in Python (the sync
API, in the test's own process: python_hooks.py, python_page.py; the
pytest plugin is selfheal/playwright.py) and in TypeScript / JavaScript
(@playwright/test: js/register.js wraps the locators in each worker and
sends each action to selfheal's engine over a pipe - remote.py). Both turn
a locator's action into the engine's step the same way (driver.py).
"""
