"""
Selenium for Python (no Robot): selfheal for a pytest or unittest suite
that uses selenium's WebDriver directly. hooks.py wraps
WebDriver.find_element and WebDriverWait.until in the test's own process,
page.py is selfheal's page on the driver (its By locators as "id:pay",
"css:#pay" ...). The pytest plugin is selfheal/selenium.py; Accept's
editor is selfheal/editors/selenium_locator.py.
"""
