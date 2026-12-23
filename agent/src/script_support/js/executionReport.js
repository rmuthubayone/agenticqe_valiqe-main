"use strict";
/*
 * Execution report of a Playwright run: one self-contained HTML page per test (and a PDF of it), and an index page
 * of the run: each test with its result, and a data summary of the values each test wrote. The Playwright form of
 * the Robot frameworks' Libraries/ExecutionReport.py: the same sections, the same look.
 *
 *   reporter: [["list"], ["./support/executionReport.js"]]            in playwright.config.js
 *   npx playwright test --reporter=list,./support/executionReport.js   (a --reporter replaces the config's reporters)
 *
 * Settings (environment first, then the reporter's options):
 *   EXECUTION_REPORT_DIR / outputFolder   the folder of the pages (default: report, next to the config's outputDir)
 *   EXECUTION_REPORT / formats            html and / or pdf ("html,pdf"); none: no report. Default: the
 *                                         framework's config.json EXECUTION_REPORT (the first config.json from the
 *                                         run's config folder up), else html.
 * config.json DISABLE_SCREENSHOTS: evidence() takes no screenshot.
 *   REPORT_TITLE / title                  the name in the page header (default: the project folder)
 * The PDF is printed by Playwright's own Chromium. A problem making the report is printed as a warning: it never
 * changes the run's result.
 *
 * Each page has five sections, each one collapsible:
 * 1. Execution summary: result, duration, steps passed, validations passed, screenshots, environment, data row,
 *    browser, tries, and the trace and video of a failed test.
 * 2. Input test data: the values the test read (reportInput). Secrets (passwords, keys, PINs, card and social
 *    security numbers) are masked in full, e-mail addresses and user names partly, everywhere in the report; so
 *    are a value typed into a field whose locator or source line names a secret (the shared rule: a plain
 *    page.fill('#password', ...)) and the run's QE_SECRET_* values. Screenshots are not masked, except password
 *    fields in evidence(): the page's footer says so.
 * 3. Output test data: the values the test wrote (reportOutput) and the step that wrote them.
 * 4. Validation points: every check, with the field checked, the value expected and the value found. A check is an
 *    expect() (soft ones too; of expect.poll / toPass only the outcome counts), a reportCheck, or a test.step named
 *    with Should, Validate or Verify that holds no other check. The field and the value expected are read from the
 *    expect's source line; a failed check's values from its error.
 * 5. Execution report: one card per step with its duration, result and screenshots. The steps are the test's own
 *    test.step blocks (when its body is one test.step, the steps inside it), else its Playwright calls; a fixture or
 *    hook of the framework (sign-in, beforeEach) is the first step, its clean-up the last.
 *
 * In a test (all optional; the report works without them):
 *   const { reportInput, reportOutput, reportCheck, evidence } = require("../support/executionReport");
 *   await reportInput(row, "checkout.json", "Cash on delivery");   values read (source file, data row)
 *   await reportOutput("Order number", orderNumber);                a value the test wrote or produced
 *   await reportCheck("Total", expected, actual, passed);           a check made without expect()
 *   await evidence(page, "Order confirmation");                     a screenshot with a caption
 * Values are masked before they are recorded, so Playwright's own HTML report shows them masked too.
 *
 * Pages go to <folder>/<spec> - <test>.html, with the screenshots in them, so a page can be mailed alone.
 *
 * The JavaScript form of agent/src/script_support/ts/executionReport.ts: a change to one is made to the other
 * (agent/tests/test_build_languages.py checks that both give the same names).
 */
exports.mask = mask;
exports.fieldWords = fieldWords;
exports.isSecret = isSecret;
exports.inStep = inStep;
exports.reportInput = reportInput;
exports.reportOutput = reportOutput;
exports.reportCheck = reportCheck;
exports.frameworkConfig = frameworkConfig;
exports.evidence = evidence;
const { AsyncLocalStorage } = require("async_hooks");
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");
// ============================================================
// Masking
// ============================================================
// The one secret rule (agent/src/secret_values.py): a field (or a step's code) is secret when one of these words,
// or a phrase of them, is among its words (fieldWords), or its plural. Published with the project's words
// (secret_words.json, extended by its config); a test checks this copy agrees.
const SECRET_WORDS = ["pass", "password", "passwd", "passphrase", "passcode", "pwd", "secret", "token", "csrf", "xsrf", "api key", "pin code", "pin", "otp", "totp", "cvv", "cvc", "security code", "card number", "card no", "card num", "ssn", "social security"];
const SECRET = new RegExp(`\\b(?:${SECRET_WORDS.map((word) => word.trim().toLowerCase().split(/\s+/)
    .map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join(" ?")).join("|")})s?\\b`);
/** A field's name (or any text) as lower-case words: "loginPassword" -> "login password". */
function fieldWords(name) {
    return String(name ?? "").replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/([A-Z])([A-Z][a-z])/g, "$1 $2")
        .replace(/([A-Za-z])([0-9])/g, "$1 $2").replace(/([0-9])([A-Za-z])/g, "$1 $2")
        .replace(/[^A-Za-z0-9]+/g, " ").trim().toLowerCase();
}
/** Whether a data field (or a step's code) names a secret: its value is never shown. */
function isSecret(name) {
    return SECRET.test(fieldWords(name));
}
const USER = /user/i;
const EMAIL = /^([^@\s]{1,2})[^@\s]*@([^@\s.])[^@\s]*(\.[^@\s.]+)$/;
const MASK = "••••••••";
const DATA = "execution-report-data";
/** The value as the report shows it, and whether it is masked. */
function mask(field, value) {
    const text = value === null || value === undefined ? "" : Array.isArray(value) ? value.join(",") : String(value);
    if (!text)
        return [text, false];
    if (isSecret(field))
        return [MASK, true];
    const email = EMAIL.exec(text);
    if (email)
        return [`${email[1]}••••@${email[2]}••••${email[3]}`, true];
    if (USER.test(field))
        return [text.slice(0, 2) + "••••", true];
    return [text, false];
}
const digest = (value) => crypto.createHash("sha256").update(value).digest("hex").slice(0, 32);
// ============================================================
// In a test: what the test read, wrote and checked
// ============================================================
function playwright(...from) {
    return require(require.resolve("@playwright/test", { paths: [...from, __dirname, process.cwd()] }));
}
// The step a record is made in: its title and which time a step of that title began in the test (Playwright's JSON
// report keeps attachments on the test, not on their step: agent/src/execution_report_data.py reads the record).
const recordStep = new AsyncLocalStorage();
const begun = { info: null, counts: new Map() };
/** Runs body as the test.step titled title: what it records names that step (support/capture.js's step()). */
async function inStep(title, body) {
    let info = null;
    try {
        info = playwright().test.info();
    }
    catch {
        return body(); // not inside a test: nothing is recorded
    }
    if (begun.info !== info) {
        begun.info = info;
        begun.counts.clear();
    }
    const occurrence = (begun.counts.get(title) || 0) + 1;
    begun.counts.set(title, occurrence);
    return recordStep.run({ step: title, occurrence }, body);
}
async function record(entry) {
    let info;
    try {
        info = playwright().test.info();
    }
    catch {
        return; // not inside a test: nothing to record
    }
    const where = recordStep.getStore();
    await info.attach(DATA, { body: JSON.stringify(where ? { ...entry, ...where } : entry), contentType: "application/json" });
}
/** Values the test read, from source (a data file), row: the data row's name. */
async function reportInput(values, source = "", row = "") {
    const shown = {};
    const masked = [];
    const secrets = [];
    for (const [field, value] of Object.entries(values || {})) {
        const [text, hidden] = mask(field, value);
        shown[field] = text;
        if (hidden) {
            masked.push(field);
            secrets.push(digest(String(value)));
        }
    }
    await record({ kind: "input", values: shown, masked, secrets, source, row });
}
/** A value the test wrote (to its data, or produced: an order number); before: its value before the run. */
async function reportOutput(field, value, before) {
    const [text, hidden] = mask(field, value);
    const old = before === undefined ? null : mask(field, before)[0];
    await record({ kind: "output", field, value: text, before: old, masked: hidden,
        secrets: hidden ? [digest(String(value))] : [] });
}
/** A check made without expect(): the field, the value expected, the value found, whether it passed. */
async function reportCheck(field, expected, actual, passed, message = "") {
    await record({ kind: "check", field, expected: mask(field, expected)[0], actual: mask(field, actual)[0],
        status: passed ? "PASS" : "FAIL", message });
}
/**
 * The framework's settings: the first config.json from `folder` up (the framework's root folder holds it, as its
 * Robot frameworks' does), {} when there is none or it cannot be read.
 */
function frameworkConfig(folder) {
    for (let dir = path.resolve(folder);; dir = path.dirname(dir)) {
        const file = path.join(dir, "config.json");
        if (fs.existsSync(file)) {
            try {
                return JSON.parse(fs.readFileSync(file, "utf-8")) || {};
            }
            catch {
                return {};
            }
        }
        if (path.dirname(dir) === dir)
            return {};
    }
}
/** A screenshot of the page in the report, with its caption (none when config.json says DISABLE_SCREENSHOTS). */
async function evidence(page, caption) {
    const configFile = playwright().test.info().config.configFile;
    const disabled = frameworkConfig(configFile ? path.dirname(configFile) : process.cwd()).DISABLE_SCREENSHOTS;
    if (["true", "yes", "1", "on"].includes(String(disabled ?? "").trim().toLowerCase()))
        return;
    // Password fields covered; nothing else on the page is masked (the report's footer says so).
    const body = await page.screenshot({ fullPage: true, mask: [page.locator("input[type=password]")] });
    await playwright().test.info().attach(caption, { body, contentType: "image/png" });
}
// ============================================================
// Source lines: what an expect() checked
// ============================================================
const sources = new Map();
function sourceLines(file) {
    if (!sources.has(file)) {
        try {
            sources.set(file, fs.readFileSync(file, "utf-8").split(/\r?\n/));
        }
        catch {
            sources.set(file, []);
        }
    }
    return sources.get(file);
}
const QUOTES = "'\"`";
const REGEX_BEFORE = "(,=:[!&|?{};";
/** The index after the string, template or regex literal starting at i. */
function skipLiteral(text, i) {
    const close = text[i];
    let inClass = false;
    for (let j = i + 1; j < text.length; j++) {
        if (text[j] === "\\") {
            j++;
            continue;
        }
        if (close === "/" && text[j] === "[")
            inClass = true;
        else if (close === "/" && text[j] === "]")
            inClass = false;
        else if (text[j] === close && !inClass)
            return j + 1;
        else if (text[j] === "\n" && close !== "`")
            return j;
    }
    return text.length;
}
function regexStart(text, i) {
    if (text[i] !== "/" || text[i + 1] === "/" || text[i + 1] === "*")
        return false;
    let k = i - 1;
    while (k >= 0 && /\s/.test(text[k]))
        k--;
    return k < 0 || REGEX_BEFORE.includes(text[k]);
}
/** The index of the bracket closing the one at open; -1 when it is not closed. */
function closing(text, open) {
    let depth = 0;
    for (let i = open; i < text.length;) {
        const c = text[i];
        if (QUOTES.includes(c) || regexStart(text, i)) {
            i = skipLiteral(text, i);
            continue;
        }
        if ("([{".includes(c))
            depth++;
        else if (")]}".includes(c) && --depth === 0)
            return i;
        i++;
    }
    return -1;
}
/** text split at its top-level commas. */
function splitArgs(text) {
    const out = [];
    let depth = 0, start = 0;
    for (let i = 0; i < text.length;) {
        const c = text[i];
        if (QUOTES.includes(c) || regexStart(text, i)) {
            i = skipLiteral(text, i);
            continue;
        }
        if ("([{".includes(c))
            depth++;
        else if (")]}".includes(c))
            depth--;
        else if (c === "," && depth === 0) {
            out.push(text.slice(start, i).trim());
            start = i + 1;
        }
        i++;
    }
    if (text.slice(start).trim())
        out.push(text.slice(start).trim());
    return out;
}
/** The statement at a step's location, on one line: its first line, chained lines, up to its end. */
function statementAt(location) {
    if (!location)
        return "";
    const lines = sourceLines(location.file);
    let first = location.line - 1;
    if (first < 0 || first >= lines.length)
        return "";
    while (first > 0 && /^\s*[.)]/.test(lines[first]))
        first--; // a chained call: its statement's start
    const text = lines.slice(first, first + 30).join("\n");
    let depth = 0, end = text.length;
    for (let i = 0; i < text.length;) {
        const c = text[i];
        if (QUOTES.includes(c) || regexStart(text, i)) {
            i = skipLiteral(text, i);
            continue;
        }
        if ("([{".includes(c))
            depth++;
        else if (")]}".includes(c))
            depth--;
        if (depth <= 0 && (c === ";" || c === "\n" && !/^\s*[.?:)]/.test(text.slice(i + 1)))) {
            end = i;
            break;
        }
        if (depth < 0) {
            end = i;
            break;
        }
        i++;
    }
    return text.slice(0, end).replace(/\s+/g, " ").trim().replace(/^(return\s+)?(await\s+)?/, "").trim();
}
/** A literal's value as text: [text, kind]; kind "expression" when it is not a literal. */
function literal(arg) {
    const a = (arg || "").trim();
    if (/^(['"])(.*)\1$/s.test(a))
        return [a.slice(1, -1).replace(/\\(.)/g, "$1"), "text"];
    if (/^`[^$]*`$/s.test(a))
        return [a.slice(1, -1), "text"];
    if (/^\/.+\/[a-z]*$/s.test(a))
        return [a, "regex"];
    if (/^-?\d[\d_.]*$|^(true|false|null|undefined)$/.test(a))
        return [a.replace(/_/g, ""), "text"];
    return [a, "expression"];
}
/** someName / some_name / this.someName -> Some name. */
function humanize(name) {
    const words = name.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_$]+/g, " ").trim().toLowerCase();
    return words.charAt(0).toUpperCase() + words.slice(1);
}
const EQUALITY = new Set(["toHaveText", "toBe", "toEqual", "toStrictEqual", "toHaveValue", "toHaveURL", "toHaveTitle",
    "toHaveAttribute", "toHaveCSS", "toHaveCount", "toHaveClass", "toHaveId", "toHaveAccessibleName",
    "toHaveAccessibleDescription", "toHaveRole", "toHaveJSProperty", "toHaveValues", "toHaveLength"]);
const CONTAINS = new Set(["toContainText", "toContain", "toContainEqual", "toContainClass"]);
const STATES = {
    toBeVisible: "visible", toBeHidden: "hidden", toBeEnabled: "enabled", toBeDisabled: "disabled",
    toBeChecked: "checked", toBeEditable: "editable", toBeEmpty: "empty", toBeFocused: "focused",
    toBeAttached: "attached", toBeInViewport: "in view", toBeTruthy: "true", toBeFalsy: "false",
    toBeDefined: "defined", toBeUndefined: "undefined", toBeNull: "null", toBeNaN: "not a number", toPass: "passes",
    toHaveScreenshot: "matches its screenshot", toMatchAriaSnapshot: "matches its snapshot"
};
const COMPARE = { toBeGreaterThan: "is more than", toBeGreaterThanOrEqual: "is at least",
    toBeLessThan: "is less than", toBeLessThanOrEqual: "is at most", toBeCloseTo: "is about" };
const NAMED_FIRST = new Set(["toHaveAttribute", "toHaveCSS", "toHaveJSProperty"]); // (name, value)
/** The field an expect's subject is: a page object's member by its name, a locator as written. */
function fieldOf(subject, matcher) {
    const s = subject.trim().replace(/^await\s+/, "");
    if (/^(this\.)?page$/.test(s))
        return matcher === "toHaveURL" ? "Page URL" : matcher === "toHaveTitle" ? "Page title" : "Page";
    if (/(getBy\w+|locator|frameLocator)\s*\(/.test(s))
        return s.replace(/^(this\.)?page\./, "").slice(0, 120);
    const member = /^[\w$]+(?:\.[\w$]+)*$/.test(s) ? s.split(".").pop() : null;
    if (member && member !== "page")
        return humanize(member);
    const call = /\.?([\w$]+)\s*\([^()]*\)\s*\)?$/.exec(s); // await cart.total() -> Total
    if (call && !/^(expect|String|Number)$/.test(call[1]))
        return humanize(call[1].replace(/^(get|read)(?=[A-Z])/, ""));
    return s.slice(0, 120);
}
function phrase(matcher, negated, value, kind) {
    if (kind === "regex")
        return `${negated ? "does not match" : "matches"} ${value}`;
    if (STATES[matcher])
        return negated ? `not ${STATES[matcher]}` : STATES[matcher];
    if (COMPARE[matcher])
        return `${negated ? "not " : ""}${COMPARE[matcher]} ${value}`;
    const quoted = kind === "text" ? `'${value}'` : value; // an expression as written
    if (CONTAINS.has(matcher))
        return `${negated ? "does not contain" : "contains"} ${quoted}`;
    if (matcher === "toMatch" || matcher === "toMatchObject")
        return `${negated ? "does not match" : "matches"} ${value}`;
    return negated ? `is not ${quoted}` : value;
}
const ANSI = /\x1b\[[0-9;]*[A-Za-z]/g;
const clean = (text) => String(text ?? "").replace(ANSI, "");
/** The value after "Expected...:" or "Received...:" in an expect's error. */
function errorValue(message, label) {
    const found = new RegExp(`^\\s*${label}(?: [\\w ]+)?:\\s*(.*)$`, "m").exec(message);
    if (!found)
        return null;
    return found[1].trim().replace(/^"(.*)"$/s, "$1").replace(/\\n/g, " / ");
}
function errorText(error) {
    const text = clean(error?.message ?? error?.value ?? "");
    return text.split(/\n\s*Call log:/)[0].replace(/\n{2,}/g, "\n").replace(/^Error: /, "").trim().slice(0, 1200);
}
/** An expect's error in one line: its custom message (expect(x, "message")) and what failed. */
function headline(message) {
    const lines = message.split("\n").map((l) => l.trim()).filter(Boolean);
    const failed = lines.findIndex((l) => /^expect(\.\w+)?\(.*\)\.\w+\(.*\) failed$|failed$/.test(l));
    return (failed > 0 ? lines.slice(0, failed + 1) : lines.slice(0, 1)).join(": ");
}
const BUILT_IN = new Set(["browser", "context", "page", "request", "playwright"]);
const CHECK_NAME = /\b(should|validate|verify)\b/i;
const GENERIC_FIELD = /^(text|title|url|value|values|attribute)$/i;
const BODY = new Set(["test.step", "pw:api", "expect", "test.attach"]);
const STEP_ID = /^step ([^:]+): (.*)$/s; // VALIQE's generated steps (support/capture.js)
const TYPED = /^(Fill|Type|Press sequentially) "/;
const TYPED_VALUE = /^(?:Fill|Type|Press sequentially) "(.*?)"(?= |$)/s;
/** The value a fill / type step typed into a field whose locator (in its title) or source line names a secret
 * (the shared rule), else "": a plain page.fill('#password', value) the test never recorded. */
function typedSecret(step) {
    const found = TYPED_VALUE.exec(step.title);
    if (!found || !found[1])
        return "";
    return isSecret(step.title.slice(found[0].length)) || isSecret(statementAt(step.location)) ? found[1] : "";
}
function* walk(steps) {
    for (const step of steps) {
        yield step;
        yield* walk(step.steps);
    }
}
function dataEntries(step) {
    const found = [];
    for (const attachment of step.attachments || []) {
        if (attachment.name !== DATA || !attachment.body)
            continue;
        try {
            found.push(JSON.parse(attachment.body.toString("utf-8")));
        }
        catch {
            // a broken record: left out
        }
    }
    return found;
}
/** The framework's own parts of a hook step (Before / After Hooks): its hooks, and fixtures that did something. */
function userParts(hooks) {
    return (hooks?.steps || []).filter((step) => {
        if (step.category === "hook")
            return step.steps.length > 0 || !!step.error;
        if (step.category !== "fixture")
            return BODY.has(step.category);
        const name = /^Fixture "(.+)"$/.exec(step.title)?.[1] || "";
        return !BUILT_IN.has(name) && !name.startsWith("_") && (step.steps.length > 0 || !!step.error);
    });
}
class TestReport {
    test;
    result;
    status;
    attempts;
    steps = [];
    inputs = new Map();
    outputs = [];
    secrets = new Set();
    sources = [];
    row = "";
    shown = new Set();
    constructor(test, result) {
        this.test = test;
        this.result = result;
        const outcome = test.outcome();
        this.status = !result || result.status === "skipped" ? "SKIP" : outcome === "unexpected" ? "FAIL" : "PASS";
        this.attempts = test.results.length;
        if (!result)
            return;
        const top = result.steps;
        for (const step of walk(top)) { // the secrets first: they mask everything
            for (const entry of dataEntries(step))
                for (const secret of entry.secrets || [])
                    this.secrets.add(secret);
            const typed = typedSecret(step);
            if (typed)
                this.secrets.add(digest(typed));
        }
        for (const [name, value] of Object.entries(process.env)) { // the run's credentials (QE_SECRET_*)
            if (name.startsWith("QE_SECRET_") && value)
                this.secrets.add(digest(value));
        }
        const before = top.find((s) => s.category === "hook" && /^Before Hooks$/i.test(s.title));
        const after = top.find((s) => s.category === "hook" && /^After Hooks$/i.test(s.title));
        let body = top.filter((s) => BODY.has(s.category));
        while (body.length === 1 && body[0].category === "test.step" && body[0].steps.some((s) => BODY.has(s.category))) {
            body = body[0].steps.filter((s) => BODY.has(s.category)); // one wrapper step: the steps inside it
        }
        let number = 0;
        const setup = userParts(before);
        if (before && (setup.length || before.error))
            this.add(++number, before, "Setup", setup);
        for (const step of body) {
            const images = this.images(step);
            if (step.category === "test.attach" && !images.length) {
                for (const entry of dataEntries(step))
                    this.data(entry, number);
                continue;
            }
            number++;
            for (const inner of walk([step]))
                for (const entry of dataEntries(inner))
                    this.data(entry, number);
            this.add(number, step);
        }
        const teardown = userParts(after);
        if (after && (teardown.length || after.error))
            this.add(number + 1, after, "Teardown", teardown);
        if (!this.inputs.size && !this.outputs.length) { // older Playwright: no attachments per step
            for (const attachment of result.attachments) {
                if (attachment.name === DATA && attachment.body)
                    this.data(JSON.parse(attachment.body.toString("utf-8")), 0);
            }
        }
        // screenshots no step shows (Playwright's own at failure): on the failed step, else the last
        const left = result.attachments.filter((a) => a.contentType.startsWith("image/") && !this.shown.has(this.key(a)));
        const target = this.steps.find((s) => s.status === "FAIL") || this.steps[this.steps.length - 1];
        for (const attachment of left) {
            if (target)
                target.shots.push({ caption: attachment.name === "screenshot" ? "Screenshot at failure" : attachment.name,
                    path: attachment.path, body: attachment.body, contentType: attachment.contentType });
        }
    }
    data(entry, step) {
        if (entry.kind === "input") {
            if (entry.source && !this.sources.includes(entry.source))
                this.sources.push(entry.source);
            if (entry.row && !this.row)
                this.row = String(entry.row);
            for (const [field, value] of Object.entries(entry.values || {})) {
                if (!this.inputs.has(field)) {
                    this.inputs.set(field, { value: String(value), masked: (entry.masked || []).includes(field),
                        source: entry.source || "" });
                }
            }
        }
        else if (entry.kind === "output") {
            const before = entry.before ?? this.inputs.get(entry.field)?.value ?? null;
            this.outputs.push({ field: entry.field, before, value: String(entry.value ?? ""), masked: !!entry.masked, step });
        }
    }
    key(a) {
        return a.path || `${a.name}:${a.body ? a.body.length : 0}`;
    }
    images(step) {
        const found = [];
        for (const inner of walk([step])) {
            for (const a of inner.attachments || []) {
                if (String(a.contentType || "").startsWith("image/") && !(a.name === "screenshot" && step.category === "hook")) {
                    found.push({ caption: a.name, path: a.path, body: a.body, contentType: a.contentType });
                }
            }
        }
        return found;
    }
    /** text with the secret values the test recorded masked (quoted values and words). */
    maskText(text) {
        if (!text || !this.secrets.size)
            return text;
        return text
            .replace(/(["'`])((?:\\.|(?!\1)[^\\]){1,200}?)\1/g, (all, quote, inner) => this.secrets.has(digest(inner)) ? `${quote}${MASK}${quote}` : all)
            .replace(/[^\s"'`,;()[\]{}]{3,}/g, (word) => (this.secrets.has(digest(word)) ? MASK : word));
    }
    /** [text, masked] of a value: masked by its field, or because it is a secret shown elsewhere. */
    value(field, value) {
        const [text, masked] = mask(field, value);
        if (!masked && text && this.secrets.has(digest(text)))
            return [MASK, true];
        return [this.maskText(text), masked];
    }
    add(number, step, label = "", parts = []) {
        let name = step.title, hint = "";
        const statement = statementAt(step.location);
        if (label) {
            name = parts.map((p) => /^Fixture "(.+)"$/.exec(p.title)?.[1] || p.title).join(", ") || step.title;
        }
        else if (step.category === "test.step") {
            const id = STEP_ID.exec(step.title);
            if (id)
                [name, hint] = [id[2], `Test case step ${id[1]}`];
        }
        else if (step.category === "expect") {
            name = statement.startsWith("expect") ? statement.slice(0, 160) : step.title;
        }
        else if (statement) {
            hint = `${path.basename(step.location?.file || "")}:${step.location?.line} · ${statement.slice(0, 160)}`;
        }
        if (TYPED.test(name) && isSecret(statement))
            name = name.replace(/"[^"]*"/, `"${MASK}"`);
        if (isSecret(statement))
            hint = hint.replace(/\.(fill|type|pressSequentially)\((['"`]).*?\2/, `.$1($2${MASK}$2`);
        const shots = this.images(step);
        for (const shot of shots)
            this.shown.add(this.key({ name: shot.caption, path: shot.path, body: shot.body }));
        this.steps.push({
            number, name: this.maskText(name), hint: this.maskText(hint), label, status: step.error ? "FAIL" : "PASS",
            seconds: step.duration / 1000, message: this.maskText(errorText(step.error)), shots,
            checks: label ? [] : this.checks(step),
        });
    }
    /** The validation points of a step (see the file's header), in order. */
    checks(step) {
        const found = [];
        const visit = (node, wrapper) => {
            let count = 0;
            for (const child of node.steps) {
                if (child.category === "expect") {
                    found.push(this.expectCheck(child, wrapper));
                    count++;
                    continue; // toPass / poll: its outcome, not its tries
                }
                if (child.category === "test.attach") {
                    for (const entry of dataEntries(child).filter((e) => e.kind === "check")) {
                        found.push(this.reported(entry, wrapper || node));
                        count++;
                    }
                    continue;
                }
                const inner = visit(child, child.category === "test.step" && CHECK_NAME.test(child.title) ? child : wrapper);
                if (!inner && child.category === "test.step" && CHECK_NAME.test(child.title)) {
                    found.push(this.namedCheck(child));
                    count++;
                }
                count += inner;
            }
            return count;
        };
        if (step.category === "expect")
            return [this.expectCheck(step, null)];
        if (step.category === "test.attach") {
            return dataEntries(step).filter((e) => e.kind === "check").map((e) => this.reported(e, step));
        }
        const inner = visit(step, step.category === "test.step" && CHECK_NAME.test(step.title) ? step : null);
        if (!inner && step.category === "test.step" && CHECK_NAME.test(step.title))
            found.push(this.namedCheck(step));
        return found;
    }
    where(wrapper) {
        if (!wrapper)
            return "";
        return STEP_ID.exec(wrapper.title)?.[2] || wrapper.title;
    }
    reported(entry, wrapper) {
        const where = this.where(wrapper);
        // a generic field (webCommon's Text, Title...) inside a Verify / Validate step: the field the step names
        // (Verify Size Label -> Size Label), as in Robot's report
        const field = String(entry.field ?? "");
        const named = CHECK_NAME.test(where) && GENERIC_FIELD.test(field)
            ? where.replace(/^\s*(validate|verify|check)\s+|\s+should\b.*$/gi, "").trim() : "";
        return { field: named && named !== where ? named : field, expected: String(entry.expected ?? ""), actual: String(entry.actual ?? ""),
            status: entry.status === "FAIL" ? "FAIL" : "PASS", message: this.maskText(String(entry.message ?? "")),
            check: where ? `${where} › check` : "check", expression: false };
    }
    namedCheck(step) {
        const name = this.where(step);
        const field = name.replace(/^\s*(validate|verify|check)\s+|\s+should\b.*$/gi, "").trim() || name;
        return { field, expected: "", actual: "", status: step.error ? "FAIL" : "PASS",
            message: this.maskText(errorText(step.error)), check: name, expression: false };
    }
    expectCheck(step, wrapper) {
        const statement = statementAt(step.location);
        const titled = /^Expect "(?:soft )?(?:poll )?(not )?(\w+)"/.exec(step.title);
        let matcher = titled?.[2] || "", negated = !!titled?.[1], subject = "", args = [];
        const call = /expect(?:\.soft|\.poll)?\s*\(/.exec(statement);
        if (call) {
            const open = call.index + call[0].length - 1;
            const close = closing(statement, open);
            if (close > 0) {
                // expect(subject, "message"); expect.poll(() => read(), options)
                subject = (splitArgs(statement.slice(open + 1, close))[0] || "").replace(/^async\s*/, "").replace(/^\(\)\s*=>\s*/, "");
                const tail = /^\s*(\.not)?\s*\.(\w+)\s*\(/.exec(statement.slice(close + 1));
                if (tail) {
                    negated = !!tail[1];
                    matcher = tail[2];
                    const argOpen = close + 1 + tail[0].length - 1;
                    const argClose = closing(statement, argOpen);
                    if (argClose > 0)
                        args = splitArgs(statement.slice(argOpen + 1, argClose));
                }
            }
        }
        let field = subject ? fieldOf(subject, matcher) : "";
        let valueArg = args[0];
        if (NAMED_FIRST.has(matcher)) {
            field += ` · ${literal(args[0] || "")[0]}`;
            valueArg = args[1];
        }
        const [value, kind] = literal(valueArg || "");
        const passed = !step.error;
        let expected = STATES[matcher] ? phrase(matcher, negated, "", "text")
            : valueArg === undefined || /^\{/.test(valueArg.trim()) ? "" : phrase(matcher, negated, value, kind);
        let actual = "";
        if (passed && !negated && kind === "text" && (EQUALITY.has(matcher)))
            actual = value; // it passed: the value found
        if (passed && STATES[matcher])
            actual = expected;
        const message = errorText(step.error);
        if (step.error) {
            const shown = { expected: errorValue(message, "Expected"), received: errorValue(message, "Received") };
            if (shown.expected !== null && (!expected || kind === "expression"))
                expected = shown.expected;
            if (shown.received !== null)
                actual = shown.received;
            if (!field)
                field = /^\s*Locator:\s*(.*)$/m.exec(message)?.[1]?.trim() || "";
        }
        const expression = valueArg !== undefined && !STATES[matcher] && kind === "expression" && !!value &&
            expected.includes(value) && !step.error;
        return { field: field || step.title, expected, actual: actual.slice(0, 300), status: passed ? "PASS" : "FAIL",
            message: this.maskText(headline(message)),
            check: (this.where(wrapper) ? `${this.where(wrapper)} › ` : "") + (statement.startsWith("expect") ? statement.slice(0, 140) : step.title),
            expression };
    }
}
// ============================================================
// Pages
// ============================================================
const e = (text) => String(text ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
function duration(seconds) {
    const s = Math.round(seconds);
    return s < 3600 ? `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, "0")}s`
        : `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m`;
}
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const two = (n) => String(n).padStart(2, "0");
function when(moment) {
    if (!moment || isNaN(moment.getTime()))
        return "";
    return `${two(moment.getDate())} ${MONTHS[moment.getMonth()]} ${moment.getFullYear()}, ` +
        `${two(moment.getHours())}:${two(moment.getMinutes())}:${two(moment.getSeconds())}`;
}
const generatedAt = () => when(new Date()).slice(0, -3);
const runId = (moment) => moment ? `${moment.getFullYear()}${two(moment.getMonth() + 1)}${two(moment.getDate())}-` +
    `${two(moment.getHours())}${two(moment.getMinutes())}${two(moment.getSeconds())}` : "";
const safe = (name) => name.replace(/[<>:"/\\|?*]+/g, "_").trim().slice(0, 120);
const pillOf = (status) => (status === "PASS" ? "pass" : status === "FAIL" ? "fail" : "skip");
const WORD = { PASS: "PASSED", FAIL: "FAILED", SKIP: "SKIPPED" };
function embed(shot) {
    if (shot.body)
        return `<img src="data:${e(shot.contentType)};base64,${shot.body.toString("base64")}" alt="${e(shot.caption)}">`;
    if (!shot.path || !fs.existsSync(shot.path))
        return `<p class="hint">Screenshot not found: ${e(shot.path || shot.caption)}</p>`;
    return `<img src="data:${e(shot.contentType)};base64,${fs.readFileSync(shot.path).toString("base64")}" alt="${e(path.basename(shot.path))}">`;
}
function browserOf(test) {
    const project = test.parent.project();
    const name = project?.name || "";
    const browser = project?.use?.browserName || project?.use?.defaultBrowserType || "";
    const channel = project?.use?.channel || "";
    return [name, browser && browser !== name ? browser : "", channel].filter(Boolean).join(" · ") || "chromium";
}
function render(report, ctx) {
    const { test, result } = report;
    const status = report.status;
    const steps = report.steps;
    const stepsPassed = steps.filter((s) => s.status === "PASS").length;
    const shotCount = steps.reduce((n, s) => n + s.shots.length, 0);
    const checks = steps.flatMap((s) => s.checks);
    const checksPassed = checks.filter((c) => c.status === "PASS").length;
    const failed = steps.find((s) => s.status === "FAIL");
    const started = result?.startTime;
    const ended = started ? new Date(started.getTime() + (result?.duration || 0)) : undefined;
    const file = path.relative(ctx.root, test.location.file).split(path.sep).join("/");
    const tags = test.tags.map((t) => `<span class="tag">${e(t)}</span> `).join("") || "—";
    const files = (result?.attachments || []).filter((a) => (a.name === "trace" || a.name === "video") && a.path);
    // 1. Summary
    const details = [
        ["Environment", e(ctx.environment || "—")], ["Data row", e(report.row || "—")],
        ["Started", e(when(started))], ["Ended", e(when(ended))], ["Spec file", e(file)], ["Tags", tags],
        ["Browser", e(browserOf(test))], ["Executed with", e(ctx.generator)],
    ];
    if (report.attempts > 1)
        details.push(["Tries", e(`${report.attempts} (${test.outcome() === "flaky" ? "passed on a retry" : "the last one is shown"})`)]);
    for (const a of files)
        details.push([a.name === "trace" ? "Trace" : "Video", `<span class="mono">${e(a.path)}</span>`]);
    const notes = [...test.annotations, ...(result?.annotations || [])]
        .filter((a) => a.type !== "tag" && a.description).map((a) => `${a.type}: ${report.maskText(a.description)}`);
    if (notes.length)
        details.push(["Notes", notes.map((n) => e(n)).join("<br>")]);
    const detailHtml = details.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("");
    let alert = "";
    if (status === "FAIL") {
        const where = failed ? `Step ${failed.number}, ${e(failed.name)}. ` : "";
        const message = failed?.message || report.maskText(errorText(result?.error || result?.errors?.[0]));
        alert = `<div class="alert"><b>Failed:</b> ${where}${e(message.split("\n").slice(0, 4).join(" "))}</div>`;
    }
    // 2. Input
    const sources = report.sources;
    const inputRow = (field, input) => {
        const [text, masked] = input.masked ? [input.value, true] : report.value(field, input.value);
        const tag = masked ? ' <span class="tag mask">masked</span>' : "";
        return `<tr><td>${e(field)}</td><td class="mono${masked ? " masked" : ""}">${e(text) || "—"}${tag}</td>` +
            `<td>${e(input.source || "—")}</td></tr>`;
    };
    const groups = new Map();
    for (const [field, input] of report.inputs) {
        const group = input.source || "Test data";
        if (!groups.has(group))
            groups.set(group, []);
        groups.get(group).push(inputRow(field, input));
    }
    const inputs = [...groups].map(([group, rows]) => (groups.size > 1 ? `<tr class="group"><td colspan="3">${e(group)}</td></tr>` : "") + rows.join("")).join("")
        || '<tr><td colspan="3" class="hint">The test recorded no test data it read.</td></tr>';
    // 3. Output
    const outputs = report.outputs.map((o) => {
        const after = o.masked ? o.value : report.value(o.field, o.value)[0];
        let state = '<span class="tag">written</span>';
        let before = '<span class="hint">not read</span>';
        if (o.before !== null) {
            before = e(report.value(o.field, o.before)[0]) || "—";
            state = String(o.before) === String(o.value) ? '<span class="tag">unchanged</span>' : '<span class="tag new">updated</span>';
        }
        const stepName = steps.find((s) => s.number === o.step)?.name || "";
        return `<tr><td>${e(o.field)}</td><td class="mono">${before}</td><td class="mono"><b>${e(after) || "—"}</b></td>` +
            `<td>${o.step} · ${e(stepName)}</td><td>${state}</td></tr>`;
    }).join("") || '<tr><td colspan="5" class="hint">The test wrote no data.</td></tr>';
    // 4. Validation points
    const checkRows = [];
    for (const step of steps) {
        step.checks.forEach((check, index) => {
            const first = index === 0 ? `<td rowspan="${step.checks.length}">${step.number} · ${e(step.name)}</td>` : "";
            const expected = check.expression ? `<span class="expr">${e(report.value(check.field, check.expected)[0])}</span>`
                : e(report.value(check.field, check.expected)[0]) || "—";
            const actual = e(report.value(check.field, check.actual)[0]) || "—";
            const pill = pillOf(check.status);
            const message = check.status === "FAIL" && check.message ? `<div class="msg">${e(check.message)}</div>` : "";
            checkRows.push(`<tr class="${pill}-row">${first}<td>${e(check.field)}<div class="hint mono">${e(report.maskText(check.check))}` +
                `</div>${message}</td><td class="mono">${expected}</td><td class="mono">${actual}</td>` +
                `<td><span class="pill ${pill}">${e(check.status)}</span></td></tr>`);
        });
    }
    const validations = checkRows.join("") || '<tr><td colspan="5" class="hint">The test ran no validations.</td></tr>';
    // 5. Steps
    const stepList = steps.map((step) => {
        const css = step.status === "FAIL" ? "fail" : step.label === "Teardown" ? "skip" : "";
        const title = step.label ? `${step.label}: ${step.name}` : step.name;
        let body = "";
        if (step.status === "FAIL" && step.message)
            body += `<div class="msg">${e(step.message)}</div>`;
        if (step.shots.length) {
            body += '<div class="shots">' + step.shots.map((shot) => `<figure>${embed(shot)}<figcaption>${e(shot.caption)}</figcaption></figure>`).join("") + "</div>";
        }
        const pill = pillOf(step.status);
        return `<li class="step ${css}"><div class="head"><span class="n">${step.number}</span>` +
            `<div class="title">${e(title)}${step.hint ? `<div class="hint mono">${e(step.hint)}</div>` : ""}</div>` +
            `<span class="dur">${duration(step.seconds)}</span><span class="pill ${pill}">${e(step.status)}</span></div>` +
            (body ? `<div class="body">${body}</div>` : "") + "</li>";
    }).join("") || '<li class="hint">The test ran no steps.</li>';
    const dataFiles = sources.length ? sources.map((s) => `<span class="mono">${e(s)}</span>`).join(" and ") : "the test data";
    return fill(PAGE, {
        style: STYLE, script: SCRIPT, project: e(ctx.project), title: e(test.title), suite: e(file),
        status: e(WORD[status] || status), status_class: pillOf(status), generated: generatedAt(), run_id: runId(started),
        result: status === "PASS" ? "Passed" : status === "FAIL" ? "Failed" : "Skipped",
        duration: duration((result?.duration || 0) / 1000), steps: `${stepsPassed} / ${steps.length}`, shots: String(shotCount),
        checks: `${checksPassed} / ${checks.length}`, checks_class: checksPassed < checks.length ? " fail" : "",
        details: detailHtml, alert, data_files: dataFiles, inputs, outputs, validations, step_list: stepList,
        generator: e(ctx.generator),
    });
}
function renderIndex(pages, ctx, status, seconds, started) {
    const reports = pages.map((p) => p.report);
    const count = (s) => reports.filter((r) => r.status === s).length;
    const rows = pages.map(({ report, page }) => {
        const checks = report.steps.flatMap((s) => s.checks);
        const ok = checks.filter((c) => c.status === "PASS").length;
        const pill = pillOf(report.status);
        const file = path.relative(ctx.root, report.test.location.file).split(path.sep).join("/");
        const message = report.status === "FAIL"
            ? (report.steps.find((s) => s.status === "FAIL")?.message || report.maskText(errorText(report.result?.error))).slice(0, 160) : "";
        return `<tr class="${pill}-row"><td class="test"><a href="${e(encodeURI(page))}">${e(report.test.title)}</a>` +
            `<div class="hint">${e(file)}${ctx.browsers ? ` · ${e(browserOf(report.test))}` : ""}</div></td>` +
            `<td class="nowrap"><span class="pill ${pill}">${e(report.status)}</span></td>` +
            `<td class="nowrap">${duration((report.result?.duration || 0) / 1000)}</td>` +
            `<td class="nowrap">${report.steps.filter((s) => s.status === "PASS").length} / ${report.steps.length}</td>` +
            `<td class="nowrap">${ok} / ${checks.length}</td><td class="hint">${e(message)}</td></tr>`;
    }).join("");
    const checks = reports.flatMap((r) => r.steps.flatMap((s) => s.checks));
    const data = pages.map(({ report }) => {
        const last = new Map();
        for (const o of report.outputs) {
            last.delete(o.field);
            last.set(o.field, o);
        }
        const pill = pillOf(report.status);
        const head = `<td class="test" rowspan="${Math.max(last.size, 1)}"><b>${e(report.test.title)}</b>` +
            `<div class="hint">${e(path.basename(report.test.location.file))}</div> <span class="pill ${pill}">${e(report.status)}</span></td>`;
        if (!last.size)
            return `<tr class="first">${head}<td colspan="3" class="hint">No values written.</td></tr>`;
        return [...last.values()].map((o, index) => {
            const [text, masked] = o.masked ? [o.value, true] : report.value(o.field, o.value);
            const stepName = report.steps.find((s) => s.number === o.step)?.name || "";
            return `<tr${index ? "" : ' class="first"'}>${index ? "" : head}<td>${e(o.field)}</td>` +
                `<td class="mono"><b><span class="${masked ? "masked" : ""}">${e(text) || "—"}</span></b></td>` +
                `<td class="hint">${o.step} · ${e(stepName)}</td></tr>`;
        }).join("");
    }).join("");
    return fill(INDEX, {
        style: STYLE, project: e(ctx.project), title: e(ctx.project), status_class: pillOf(status), status: e(WORD[status] || status),
        generated: generatedAt(), started: e(when(started)), tests: String(reports.length), passed: String(count("PASS")),
        failed: String(count("FAIL")), skipped: String(count("SKIP")), failed_class: count("FAIL") ? " fail" : "",
        duration: duration(seconds), checks: `${checks.filter((c) => c.status === "PASS").length} / ${checks.length}`,
        rows, data, generator: e(ctx.generator),
    });
}
function fill(template, values) {
    return template.replace(/\{(\w+)\}/g, (all, name) => (name in values ? values[name] : all));
}
const MANIFEST = ".execution-report.json";
function formatsOf(value) {
    const list = Array.isArray(value) ? value : String(value ?? "").split(",");
    return list.map((f) => String(f).trim().toLowerCase()).filter((f) => f === "html" || f === "pdf");
}
class ExecutionReport {
    options;
    config;
    suite;
    started = new Date();
    constructor(options = {}) {
        this.options = options;
    }
    printsToStdio() {
        return false;
    }
    onBegin(config, suite) {
        this.config = config;
        this.suite = suite;
        this.started = new Date();
    }
    async onEnd(result) {
        try {
            await this.write(result);
        }
        catch (error) {
            console.error(`[ WARN ] Execution report not made: ${error?.stack || error}`);
        }
    }
    configDir() {
        return this.config.configFile ? path.dirname(this.config.configFile) : this.config.rootDir;
    }
    folder() {
        const chosen = process.env.EXECUTION_REPORT_DIR || this.options.outputFolder;
        if (chosen)
            return path.resolve(this.configDir(), chosen);
        const outputDir = this.config.projects[0]?.outputDir || path.join(this.configDir(), "test-results");
        return path.join(path.dirname(outputDir), "report");
    }
    formats() {
        const env = process.env.EXECUTION_REPORT;
        if (env !== undefined)
            return formatsOf(env);
        if (this.options.formats !== undefined)
            return formatsOf(this.options.formats);
        const configured = frameworkConfig(this.configDir()).EXECUTION_REPORT;
        return configured === undefined || configured === null ? ["html"] : formatsOf(configured);
    }
    title() {
        const chosen = this.options.title || process.env.REPORT_TITLE;
        if (chosen)
            return chosen;
        let folder = this.configDir();
        if (/^playwright-js$/i.test(path.basename(folder)))
            folder = path.dirname(folder); // Apps/<app>/playwright-js
        const name = path.basename(folder);
        return name.replace(/[-_ ]?(playwright )?framework$/i, "") || name;
    }
    async write(result) {
        const formats = this.formats();
        if (!formats.length)
            return;
        const folder = this.folder();
        fs.mkdirSync(folder, { recursive: true });
        this.clearPrevious(folder);
        const tests = this.suite.allTests();
        const projects = new Set(tests.map((t) => t.parent.project()?.name || ""));
        const environment = process.env.QE_ENV || process.env.TEST_ENV || process.env.ENVIRONMENT || "";
        const ctx = {
            project: this.title(), generator: `Playwright ${this.config.version}`, root: this.config.rootDir,
            environment, browsers: projects.size > 1,
        };
        const pages = [];
        const names = new Set();
        const written = [];
        for (const test of tests) {
            const report = new TestReport(test, test.results[test.results.length - 1]);
            let name = `${safe(path.basename(test.location.file).replace(/\.(spec|test)\.[cm]?[jt]sx?$/i, ""))} - ${safe(test.title)}`;
            if (ctx.browsers && test.parent.project()?.name)
                name += ` (${safe(test.parent.project()?.name)})`;
            while (names.has(name.toLowerCase()))
                name += "+";
            names.add(name.toLowerCase());
            const page = `${name}.html`;
            // the environment: the run's, else the one in the test's data
            const env = environment || report.inputs.get("Environment")?.value || "";
            fs.writeFileSync(path.join(folder, page), render(report, { ...ctx, environment: env }), "utf-8");
            pages.push({ report, page });
        }
        const status = result.status !== "passed" || pages.some((p) => p.report.status === "FAIL") ? "FAIL" : "PASS";
        const index = "index.html";
        if (pages.length) {
            fs.writeFileSync(path.join(folder, index), renderIndex(pages, ctx, status, result.duration / 1000, result.startTime || this.started), "utf-8");
        }
        const html = pages.map((p) => p.page);
        if (formats.includes("pdf"))
            written.push(...await this.printPdfs(folder, html));
        if (formats.includes("html")) {
            if (pages.length)
                written.unshift(index);
            written.push(...html);
        }
        else {
            for (const page of [...html, index])
                fs.rmSync(path.join(folder, page), { force: true });
        }
        fs.writeFileSync(path.join(folder, MANIFEST), JSON.stringify({ files: written }, null, 2));
        if (written.length)
            console.log(`Execution report: ${path.join(folder, formats.includes("html") ? index : written[0])}`);
    }
    /** The pages the previous run wrote (the manifest names them): a test since removed leaves no page behind. */
    clearPrevious(folder) {
        try {
            const previous = JSON.parse(fs.readFileSync(path.join(folder, MANIFEST), "utf-8")).files || [];
            for (const file of previous) {
                if (typeof file === "string" && !file.includes("/") && !file.includes("\\"))
                    fs.rmSync(path.join(folder, file), { force: true });
            }
        }
        catch {
            // no previous report
        }
    }
    /** Each page printed to PDF by Playwright's Chromium (else Microsoft Edge); the PDFs written. */
    async printPdfs(folder, pages) {
        let browser;
        const { chromium } = playwright(this.configDir(), this.config.rootDir);
        for (const options of [{}, { channel: "msedge" }, { channel: "chrome" }]) {
            try {
                browser = await chromium.launch({ headless: true, ...options });
                break;
            }
            catch {
                // the next browser
            }
        }
        if (!browser) {
            console.error("[ WARN ] Execution report: no PDF, no Chromium, Microsoft Edge or Chrome could be started");
            return [];
        }
        const written = [];
        try {
            const tab = await browser.newPage();
            for (const page of pages) {
                const pdf = page.replace(/\.html$/, ".pdf");
                try {
                    await tab.goto("file:///" + path.join(folder, page).split(path.sep).join("/").replace(/^\/+/, ""));
                    await tab.evaluate(() => document.querySelectorAll("details").forEach((d) => { d.open = true; }));
                    await tab.pdf({ path: path.join(folder, pdf), printBackground: true, preferCSSPageSize: true });
                    written.push(pdf);
                }
                catch (error) {
                    console.error(`[ WARN ] Execution report: no PDF of ${page}: ${error?.message || error}`);
                }
            }
        }
        finally {
            await browser.close();
        }
        return written;
    }
}
exports.default = ExecutionReport;
// ============================================================
// The page (the look of the Robot frameworks' execution report)
// ============================================================
const STYLE = `
:root {
  --ink: #1d2733; --muted: #5b6878; --line: #dde3ea; --soft: #f4f6f9; --paper: #fff;
  --brand: #0a4f8a; --pass: #1a7f37; --pass-bg: #e7f5ec; --fail: #c62828; --fail-bg: #fdecec;
  --skip: #8a6d00; --skip-bg: #fff6d6; --mask: #6b4fbb; --mask-bg: #f1edfb;
}
* { box-sizing: border-box; }
body { margin: 0; background: #e9edf2; color: var(--ink); font: 14px/1.45 "Segoe UI", Arial, sans-serif; }
a { color: var(--brand); }
.page { max-width: 1040px; margin: 24px auto; background: var(--paper); box-shadow: 0 1px 4px rgba(0,0,0,.12); }
header.top { background: var(--brand); color: #fff; padding: 24px 32px; display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
header.top .kicker { font-size: 12px; letter-spacing: .08em; text-transform: uppercase; opacity: .8; }
header.top h1 { margin: 4px 0 2px; font-size: 24px; font-weight: 600; overflow-wrap: anywhere; }
header.top .sub { opacity: .85; }
header.top .meta { text-align: right; font-size: 12px; opacity: .9; }
.pill { display: inline-block; padding: 2px 10px; border-radius: 999px; font-weight: 600; font-size: 12px; letter-spacing: .03em; }
.pill.pass { background: var(--pass-bg); color: var(--pass); }
.pill.fail { background: var(--fail-bg); color: var(--fail); }
.pill.skip { background: var(--skip-bg); color: var(--skip); }
header.top .pill { font-size: 14px; padding: 4px 14px; margin-top: 8px; }
section { padding: 24px 32px; border-top: 1px solid var(--line); }
h2 { font-size: 17px; margin: 0; display: flex; align-items: center; gap: 10px; }
h2 .num { background: var(--brand); color: #fff; width: 24px; height: 24px; border-radius: 50%; display: inline-grid; place-items: center; font-size: 13px; }
summary { list-style: none; cursor: pointer; display: flex; align-items: center; justify-content: space-between; }
summary::-webkit-details-marker { display: none; }
summary::after { content: ""; width: 8px; height: 8px; border-right: 2px solid var(--muted); border-bottom: 2px solid var(--muted); transform: rotate(-45deg); transition: transform .15s; margin-right: 6px; }
details[open] > summary { margin-bottom: 14px; }
details[open] > summary::after { transform: rotate(45deg); }
summary:hover h2 { color: var(--brand); }
summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 4px; }
.toggle-all { display: flex; justify-content: flex-end; gap: 8px; padding: 10px 32px 0; }
.toggle-all button { font: inherit; font-size: 12px; color: var(--brand); background: none; border: 1px solid var(--line); border-radius: 4px; padding: 3px 10px; cursor: pointer; }
.toggle-all button:hover { background: var(--soft); }
.hint { color: var(--muted); font-size: 12px; }
p.hint { margin: 0 0 12px; }
.kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 16px; }
.kpi { border: 1px solid var(--line); border-radius: 6px; padding: 12px 14px; }
.kpi .label { color: var(--muted); font-size: 12px; }
.kpi .value { font-size: 22px; font-weight: 600; margin-top: 2px; }
.kpi.pass { border-color: #bfe3cb; background: var(--pass-bg); } .kpi.pass .value { color: var(--pass); }
.kpi.fail { border-color: #f3c1c1; background: var(--fail-bg); } .kpi.fail .value { color: var(--fail); }
.kpi.skip { border-color: #f0dc9a; background: var(--skip-bg); } .kpi.skip .value { color: var(--skip); }
.details { display: grid; grid-template-columns: repeat(2, 1fr); gap: 0 32px; margin: 0; }
.details div { display: flex; padding: 6px 0; border-bottom: 1px dashed var(--line); }
.details dt { width: 140px; color: var(--muted); flex: none; }
.details dd { margin: 0; overflow-wrap: anywhere; min-width: 0; }
.alert { margin-top: 16px; border-left: 4px solid var(--fail); background: var(--fail-bg); padding: 10px 14px; border-radius: 0 6px 6px 0; overflow-wrap: anywhere; }
.alert b { color: var(--fail); }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--line); vertical-align: top; overflow-wrap: anywhere; }
th { background: var(--soft); font-size: 12px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
.mono { font-family: Consolas, "Courier New", monospace; }
.masked { color: var(--mask); }
.expr { color: var(--muted); font-style: italic; }
.tag { display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 4px; background: var(--soft); color: var(--muted); border: 1px solid var(--line); font-family: "Segoe UI", Arial, sans-serif; }
.tag.mask { background: var(--mask-bg); color: var(--mask); border-color: #dcd3f3; }
.tag.new { background: var(--pass-bg); color: var(--pass); border-color: #bfe3cb; }
.group td { background: #fafbfc; font-weight: 600; color: var(--muted); font-size: 12px; }
table.checks td[rowspan] { border-right: 1px solid var(--line); font-weight: 600; }
table.checks .hint { font-size: 11px; }
td .msg { color: var(--fail); font-size: 12px; margin-top: 4px; }
tr.fail-row td { background: var(--fail-bg); }
.steps { list-style: none; margin: 0; padding: 0; }
.step { border: 1px solid var(--line); border-radius: 6px; margin-bottom: 12px; }
.step > .head { display: grid; grid-template-columns: 34px 1fr auto auto; gap: 12px; align-items: center; padding: 10px 14px; break-inside: avoid; }
.step .n { width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; font-weight: 600; font-size: 12px; background: var(--pass-bg); color: var(--pass); }
.step.fail { border-color: #f3c1c1; } .step.fail .n { background: var(--fail); color: #fff; }
.step.skip .n { background: var(--soft); color: var(--muted); }
.step .title { font-weight: 600; overflow-wrap: anywhere; min-width: 0; }
.step .title .hint { font-weight: 400; margin-top: 2px; }
.step .dur { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.step .body { padding: 0 14px 14px 60px; }
.step .msg { color: var(--fail); background: var(--fail-bg); padding: 8px 10px; border-radius: 4px; font-size: 13px; margin-bottom: 10px; overflow-wrap: anywhere; white-space: pre-wrap; }
.shots { display: grid; grid-template-columns: 1fr; gap: 14px; }
figure { margin: 0; break-inside: avoid; }
figure img { display: block; max-width: 100%; border: 1px solid var(--line); border-radius: 3px; }
figcaption { font-size: 12px; color: var(--muted); margin-top: 4px; }
footer { padding: 14px 32px; color: var(--muted); font-size: 12px; border-top: 1px solid var(--line); display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
table.runs th, .nowrap { white-space: nowrap; overflow-wrap: normal; }
table.runs td.test { min-width: 220px; }
table.data td.test { width: 30%; background: #fafbfc; border-right: 1px solid var(--line); }
table.data tr.first td { border-top: 2px solid var(--line); }
@media (max-width: 720px) {
  .kpis { grid-template-columns: repeat(2, 1fr); } .details { grid-template-columns: 1fr; }
  section, header.top, footer, .toggle-all { padding-left: 16px; padding-right: 16px; } .step .body { padding-left: 14px; }
  .page { margin: 0; } table { font-size: 12px; } header.top .meta { text-align: left; }
  .step > .head { grid-template-columns: 34px 1fr; }
}
@page { size: A4; margin: 14mm 12mm; }
@media print {
  body { background: #fff; } .page { box-shadow: none; margin: 0; max-width: none; }
  * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  section.execution { break-before: page; } tr { break-inside: avoid; }
  .toggle-all, summary::after { display: none; }
}
`;
const SCRIPT = `<script>
// Expand / collapse all sections; every section is printed open
document.querySelectorAll('.toggle-all button').forEach(function (button) {
  button.addEventListener('click', function () {
    document.querySelectorAll('section > details').forEach(function (d) { d.open = !!button.dataset.open; });
  });
});
window.addEventListener('beforeprint', function () {
  document.querySelectorAll('section > details').forEach(function (d) { d.open = true; });
});
</script>`;
const PAGE = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<div class="page">

<header class="top">
  <div>
    <div class="kicker">Test Execution Report · {project}</div>
    <h1>{title}</h1>
    <div class="sub">Spec: {suite}</div>
    <span class="pill {status_class}">{status}</span>
  </div>
  <div class="meta">Report generated<br><b>{generated}</b><br><br>Run ID<br><b>{run_id}</b></div>
</header>

<div class="toggle-all"><button type="button" data-open="1">Expand all</button><button type="button" data-open="">Collapse all</button></div>

<section><details open>
  <summary><h2><span class="num">1</span>Execution Summary</h2></summary>
  <div class="kpis">
    <div class="kpi {status_class}"><div class="label">Result</div><div class="value">{result}</div></div>
    <div class="kpi"><div class="label">Duration</div><div class="value">{duration}</div></div>
    <div class="kpi"><div class="label">Steps passed</div><div class="value">{steps}</div></div>
    <div class="kpi{checks_class}"><div class="label">Validations passed</div><div class="value">{checks}</div></div>
    <div class="kpi"><div class="label">Screenshots</div><div class="value">{shots}</div></div>
  </div>
  <dl class="details">{details}</dl>
  {alert}
</details></section>

<section><details open>
  <summary><h2><span class="num">2</span>Input Test Data</h2></summary>
  <p class="hint">Values the test read, from {data_files}. <span class="tag mask">masked</span> values are hidden: passwords, keys, PINs, card and social security numbers in full, e-mail addresses and user names partly.</p>
  <table>
    <thead><tr><th style="width:34%">Field</th><th>Value</th><th style="width:24%">Source</th></tr></thead>
    <tbody>{inputs}</tbody>
  </table>
</details></section>

<section><details open>
  <summary><h2><span class="num">3</span>Output Test Data</h2></summary>
  <p class="hint">Values the test wrote or produced. The value before the run is shown when the test read that field first.</p>
  <table>
    <thead><tr><th style="width:20%">Field</th><th>Before run</th><th>After run</th><th>Set in step</th><th style="width:11%">Status</th></tr></thead>
    <tbody>{outputs}</tbody>
  </table>
</details></section>

<section><details open>
  <summary><h2><span class="num">4</span>Validation Points</h2></summary>
  <p class="hint">Every check the test made, in order: the field checked, the value expected and the value found in the application. A value in <span class="expr">italics</span> is the expression the test compared with.</p>
  <table class="checks">
    <thead><tr><th style="width:24%">Step</th><th style="width:30%">Field</th><th>Expected</th><th>Actual</th><th style="width:9%">Result</th></tr></thead>
    <tbody>{validations}</tbody>
  </table>
</details></section>

<section class="execution"><details open>
  <summary><h2><span class="num">5</span>Execution Report</h2></summary>
  <p class="hint">One line per step of the test, with the screenshots it took. The values and validations are in sections 2 to 4.</p>
  <ol class="steps">{step_list}</ol>
</details></section>

<footer><span>{project} · {generator} · screenshots are not masked, password fields excepted · full details: Playwright's HTML report and trace</span><span>{title}</span></footer>
</div>
{script}
</body>
</html>
`;
const INDEX = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<div class="page">

<header class="top">
  <div>
    <div class="kicker">Test Execution Report · {project}</div>
    <h1>Run of {tests} test(s)</h1>
    <div class="sub">Started {started}</div>
    <span class="pill {status_class}">{status}</span>
  </div>
  <div class="meta">Report generated<br><b>{generated}</b></div>
</header>

<section>
  <div class="kpis">
    <div class="kpi"><div class="label">Tests</div><div class="value">{tests}</div></div>
    <div class="kpi pass"><div class="label">Passed</div><div class="value">{passed}</div></div>
    <div class="kpi{failed_class}"><div class="label">Failed</div><div class="value">{failed}</div></div>
    <div class="kpi"><div class="label">Duration</div><div class="value">{duration}</div></div>
    <div class="kpi"><div class="label">Validations passed</div><div class="value">{checks}</div></div>
  </div>
  <table class="runs">
    <thead><tr><th>Test</th><th>Result</th><th>Duration</th><th>Steps passed</th><th>Validations passed</th><th>Message</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
  <p class="hint" style="margin-top:12px">Each test's page has its data, validation points and screenshots. Skipped: {skipped}.</p>
</section>

<section>
  <h2>Data Summary</h2>
  <p class="hint" style="margin-top:8px">The values each test wrote: the last value of each field and the step that wrote it. <span class="tag mask">masked</span> values are hidden as on the test's page.</p>
  <table class="data">
    <thead><tr><th>Test</th><th style="width:24%">Field</th><th>Value</th><th style="width:28%">Set in step</th></tr></thead>
    <tbody>{data}</tbody>
  </table>
</section>

<footer><span>{project} · {generator} · full details: Playwright's HTML report and trace</span><span>{title}</span></footer>
</div>
</body>
</html>
`;
