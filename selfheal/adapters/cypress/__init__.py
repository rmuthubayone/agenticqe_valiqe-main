"""
Cypress: selfheal for Cypress suites. A support file (js/support.js) wraps
cy.get in the browser; a plugin in setupNodeEvents (js/plugin.js) holds
the pipe to selfheal's engine (python -m selfheal serve-cypress: remote.py)
and passes the engine's questions about the page to the browser and its
answers back. A step is a cy.get and what is done with it (click, type,
should ...), turned into the engine's step as Playwright's actions are
(adapters/playwright/driver.py).
"""
