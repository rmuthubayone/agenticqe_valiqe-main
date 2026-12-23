"use strict";
/*
 * The platform's run capture, for a Playwright (JavaScript) test (the Playwright form of agent/src/run_capture.py):
 * each step of a generated test runs inside step(), and when the platform runs the test with discovery
 * (QE_CAPTURE_DIR set) the page where a step fails is scanned and written down as the crawl writes a page -
 * scan.json, screenshot.png, capture.json - for the next build. The scripts that scan come from the platform
 * (QE_CAPTURE_DIR/scripts.json); a test run any other way (npx playwright test) captures nothing, and step()
 * only names the step in the report.
 *
 * Nothing on the page is clicked or typed: the capture reads the page as the test left it.
 *
 * The JavaScript form of agent/src/script_support/ts/capture.ts: a change to one is made to the other
 * (agent/tests/test_build_languages.py checks that both give the same names).
 * Written by agent/src/framework_publisher.py from agent/src/script_support/js/
 * - do not edit the published copy by hand.
 */
exports.step = step;
exports.captureEnd = captureEnd;
exports.screenshot = screenshot;
exports.healWait = healWait;
exports.healSelector = healSelector;
const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");
const { test } = require("@playwright/test");
const { inStep } = require("./executionReport");
const { screenshotsDisabled } = require("./settings");
const FOLDER = process.env.QE_CAPTURE_DIR || "";
const COVERED = /intercepts pointer events/i;
// A step that failed at once (a step not built, a check of an element that is not there) has its page captured
// once the page has had this long since the step began: a page still updating itself (a status it polls)
// shows what it settles on, as a check that waits would have seen it.
const CAPTURE_SETTLE_MS = 5000;
// A value a step read, as the run's results keep it (longer is cut).
const MAX_VALUE = 1000;
// A function from its source (a string would be evaluated, not called).
const fn = (source) => new Function("return " + source)();
// Where the test is: the calls of its body, counted from 0 (run_capture's "call").
const state = new WeakMap();
function stateOf(page) {
    let found = state.get(page);
    if (!found) {
        found = { call: -1, captured: false, failed: false };
        state.set(page, found);
    }
    return found;
}
function scripts() {
    try {
        return JSON.parse(fs.readFileSync(path.join(FOLDER, "scripts.json"), "utf-8"));
    }
    catch {
        return {};
    }
}
function clean(message) {
    return String(message ?? "").replace(/\x1b\[[0-9;]*[A-Za-z]/g, "").split(/\s+/).join(" ").slice(0, 500);
}
/**
 * Scans the page and writes the capture. failure: the failing step's keyword and message; null for the page a
 * passing test ended on ("at_end"). What cannot be read is said in capture.json ("error"), never thrown: the
 * test's own failure is the result.
 */
async function capture(page, call, failure) {
    fs.mkdirSync(FOLDER, { recursive: true });
    const record = failure
        ? { keyword: failure.keyword, call, message: failure.message }
        : { keyword: null, call, message: "", at_end: true };
    record.at = new Date().toISOString().replace("T", " ").slice(0, 19);
    try {
        const code = scripts();
        record.url = page.url();
        fs.writeFileSync(path.join(FOLDER, "scan.raw.json"), String(await page.evaluate(fn(code.scan))));
        if (code.text_pass) {
            try {
                const entries = await page.evaluate(fn(code.text_pass), code.text_pass_args);
                fs.writeFileSync(path.join(FOLDER, "text.raw.json"), typeof entries === "string" ? entries : JSON.stringify(entries ?? []));
            }
            catch {
                // the scan is what counts
            }
        }
        try {
            await page.screenshot({ path: path.join(FOLDER, "screenshot.png"), fullPage: true });
        }
        catch (error) {
            record.screenshot_error = clean(error).slice(0, 200);
        }
        if (failure && COVERED.test(failure.message) && code.popup) {
            try {
                const found = await page.evaluate(fn(code.popup), code.popup_args);
                const named = found && found.token ? await page.evaluate(fn(code.controls), found.token) : null;
                record.covered = { found: found || null, named };
            }
            catch (error) {
                record.covered = { error: clean(error).slice(0, 200) };
            }
        }
    }
    catch (error) {
        record.error = `${error?.name || "Error"}: ${clean(error).slice(0, 300)}`;
    }
    fs.writeFileSync(path.join(FOLDER, "capture.json"), JSON.stringify(record, null, 2));
}
// A run that heals (the platform's discovery run, agent/src/run_heal.py): the command that finds an element again
// (a JSON list: the program and its first arguments), the scan script's file and how long an element may take to
// show before its step is healed. Unset: nothing is healed.
const HEAL_COMMAND = process.env.QE_HEAL_COMMAND || "";
const HEAL_SCRIPTS = process.env.QE_HEAL_SCRIPTS || "";
let current = ""; // the keyword of the step running (a heal names it)
function healWait() {
    return HEAL_COMMAND && HEAL_SCRIPTS ? Number(process.env.QE_HEAL_WAIT_MS) || 8000 : null;
}
function healCall(args) {
    const [program, ...first] = JSON.parse(HEAL_COMMAND);
    const done = spawnSync(program, [...first, ...args], { encoding: "utf-8", env: { ...process.env, PYTHONIOENCODING: "utf-8" } });
    try {
        return JSON.parse(String(done.stdout || "").trim().split("\n").pop() || "{}") || {};
    }
    catch {
        return {};
    }
}
/**
 * A selector whose element no longer shows, healed: the live page scanned and the step's element found again by
 * the platform (run_heal.py, which records the heal for the build). The new selector when an element of it shows,
 * else null: the step fails as before. Never throws.
 */
async function healSelector(page, selector) {
    if (healWait() === null)
        return null;
    const scanFile = path.join(path.dirname(HEAL_SCRIPTS), `scan.${process.pid}.json`);
    try {
        const code = JSON.parse(fs.readFileSync(HEAL_SCRIPTS, "utf-8"));
        fs.writeFileSync(scanFile, String(await page.evaluate(fn(code.scan))));
        const answer = healCall(["heal", selector, scanFile, current, page.url()]);
        if (!answer.new)
            return null;
        if (answer.folder)
            await page.screenshot({ path: path.join(answer.folder, "screenshot.png"), fullPage: true }).catch(() => undefined);
        if ((await page.locator(answer.new).count()) > 0)
            return answer.new;
        healCall(["unshown", selector, answer.new]);
    }
    catch {
        // not healed: the step fails as before
    }
    finally {
        fs.rmSync(scanFile, { force: true });
    }
    return null;
}
/** A step's value (a text, number or yes/no it read) for a scenario's next steps: QE_VALUES_FILE, when set. */
function keepValue(id, keyword, value) {
    const file = process.env.QE_VALUES_FILE;
    if (!file || !["string", "number", "boolean"].includes(typeof value))
        return;
    const line = { test: test.info().title, step: String(id), keyword, value: String(value) };
    fs.appendFileSync(file, JSON.stringify(line) + "\n", "utf-8");
}
/**
 * What a step read (a Read step's call returns it), in the run's results: an annotation "value" of the test,
 * {"step", "value"} - the run's step results carry it (playwright_runner.read). A step that returns nothing
 * records nothing.
 */
function recordValue(id, value) {
    if (value === undefined || value === null || typeof value === "object" || typeof value === "function")
        return;
    try {
        test.info().annotations.push({ type: "value", description: JSON.stringify({ step: String(id), value: String(value).slice(0, MAX_VALUE) }) });
    }
    catch {
        // outside a test: nothing to record in
    }
}
/**
 * One step of the test: named in the report ("step <id>: <keyword>"), and - in a capturing run - the first
 * step that fails has its page captured before the error goes on. The value a step returns is kept for a
 * scenario's next steps when a scenario runs the test (QE_VALUES_FILE).
 */
async function step(page, id, keyword, body) {
    const here = stateOf(page);
    here.call += 1;
    const call = here.call;
    current = keyword;
    const title = `step ${id}: ${keyword}`;
    return test.step(title, () => inStep(title, async () => {
        const started = Date.now();
        try {
            const value = await body();
            recordValue(id, value);
            keepValue(id, keyword, value);
            return value;
        }
        catch (error) {
            here.failed = true;
            if (FOLDER && !here.captured) {
                here.captured = true;
                const left = CAPTURE_SETTLE_MS - (Date.now() - started);
                if (left > 0)
                    await page.waitForTimeout(left).catch(() => undefined);
                await capture(page, call, { keyword, message: clean(error?.message ?? error) });
            }
            throw error;
        }
    }));
}
/** The test's end: the page a passing body ended on is captured once (a partial build's test ends on the page its next step needs). */
async function captureEnd(page) {
    const here = stateOf(page);
    if (FOLDER && !here.captured && !here.failed) {
        here.captured = true;
        await capture(page, here.call, null);
    }
}
/**
 * A screenshot of the whole page, attached to the report under the step that took it (and saved in the test's
 * results folder): the generated test takes one after each check passes. A screenshot that cannot be taken is
 * skipped: it never fails the test. None when config.json says DISABLE_SCREENSHOTS.
 */
async function screenshot(page, name) {
    if (screenshotsDisabled())
        return;
    try {
        const file = test.info().outputPath(name.replace(/[^\w-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 80) + ".png");
        await page.screenshot({ path: file, fullPage: true });
        await test.info().attach(name, { path: file, contentType: "image/png" });
    }
    catch {
        // the test's own result is what counts
    }
}
