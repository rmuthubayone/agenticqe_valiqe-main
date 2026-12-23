"use strict";
/*
 * Playwright Test settings of the generated tests (Apps/<app>/playwright-js/), from the framework's config.json
 * (support/settings.js): BROWSER, BROWSER_CHANNEL, HEADLESS, VIEWPORT / MAXIMIZED_SIZE, TIMEOUT,
 * SCREENSHOT_ON_FAILURE / DISABLE_SCREENSHOTS, EXECUTION_REPORT, BROWSERS, WORKERS, FULLY_PARALLEL,
 * RETRIES / CI_RETRIES - a screenshot of a failed test under results/,
 * the execution report in results/report.
 *
 * Run: npm install, then npx playwright test (one test: npx playwright test tests/<test>.spec.js).
 *
 * The JavaScript form of agent/src/script_support/ts/playwright.config.ts: a change to one is made to the other
 * (agent/tests/test_build_languages.py checks that both give the same names).
 * Written by agent/src/framework_publisher.py from agent/src/script_support/js/
 * - do not edit the published copy by hand.
 */
const { defineConfig } = require("@playwright/test");
const { browsers, channelOf, failureScreenshot, fullyParallel, headless, launchArgs, retries, timeoutMs, viewport, workers } = require("./support/settings");
module.exports = defineConfig({
    testDir: "tests",
    outputDir: "results",
    timeout: 15 * 60 * 1000,
    // test files side by side (WORKERS), a file's tests in order unless FULLY_PARALLEL; a failed test run again
    // RETRIES times (CI_RETRIES in a CI pipeline)
    workers: workers(),
    fullyParallel: fullyParallel(),
    retries: retries(),
    // the execution report: a page per test with its data, checks and screenshots (support/executionReport.js)
    reporter: [["list"], ["./support/executionReport.js", { outputFolder: "results/report" }]],
    use: {
        headless: headless(),
        viewport: viewport(),
        launchOptions: { args: launchArgs() },
        actionTimeout: timeoutMs(),
        navigationTimeout: timeoutMs(),
        screenshot: failureScreenshot(),
    },
    // a project per browser the tests run in (BROWSERS, else BROWSER)
    projects: browsers().map((name) => ({ name, use: { browserName: name, channel: channelOf(name) } })),
});
