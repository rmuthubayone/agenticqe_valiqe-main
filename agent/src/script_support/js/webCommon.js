"use strict";
/*
 * Shared by the generated Playwright (JavaScript) tests of one application
 * of the framework, Apps/<app>/playwright-js/ - the JavaScript form of
 * web_common.py:
 *
 *   the application's settings    Apps/<app>/app.json
 *   its elements                  Apps/<app>/Pages/locators/*.locators.json - the same files
 *                                 the Robot tests use; {{parameters}} filled in as
 *                                 Resolve Locator fills them
 *   test data                     Apps/<app>/Data/<test>.xlsx, sheet "Data" - or <test>.json,
 *                                 {"Data": [row, ...]} (config.json TEST_DATA_FORMAT says which first)
 *   checks                        shouldContain (retried until the timeout, as a
 *                                 Browser assertion is), soft checks
 *   the execution report          the data read and the checks made, recorded for
 *                                 support/executionReport.js
 *
 * The framework's settings - its config.json: browser, headless, viewport,
 * timeout, screenshots, test data format - are read by support/settings.js.
 *
 * Environment variables: QE_BROWSER (headed / headless), QE_BROWSER_CHANNEL and
 * QE_TIMEOUT_MS (one run's choice, over config.json), QE_ENV (the app.json
 * "baseUrl" entry, else "default"), <APP>_BASE_URL, QE_DATA_ROW (data set,
 * default 1). A scenario of the Scenario Builder sets QE_DATA_FILE (the step's
 * own data sheet, read instead of Data/<test>.xlsx) and QE_VALUES_FILE (where
 * setData and the steps' values go, for the scenario's next steps).
 *
 * The JavaScript form of agent/src/script_support/ts/webCommon.ts: a change to one is made to the other
 * (agent/tests/test_build_languages.py checks that both give the same names).
 * Written by agent/src/framework_publisher.py from agent/src/script_support/js/
 * - do not edit the published copy by hand.
 */
exports.POLL_MS = exports.TIMEOUT_MS = exports.APP = exports.PROJECT_ROOT = exports.APP_DIR = exports.HERE = exports.headless = exports.frameworkSettings = void 0;
exports.envName = envName;
exports.appSettings = appSettings;
exports.overlayControls = overlayControls;
exports.appUrl = appUrl;
exports.startPath = startPath;
exports.waitUntil = waitUntil;
exports.sessionPath = sessionPath;
exports.locatorEntry = locatorEntry;
exports.placeholderPlaces = placeholderPlaces;
exports.environmentValue = environmentValue;
exports.withEnvironment = withEnvironment;
exports.environmentKey = environmentKey;
exports.requireSecrets = requireSecrets;
exports.withheldData = withheldData;
exports.secretEntry = secretEntry;
exports.recordTypedSecret = recordTypedSecret;
exports.escapeValue = escapeValue;
exports.fill = fill;
exports.selectorChain = selectorChain;
exports.fallbackSelectors = fallbackSelectors;
exports.splitFrames = splitFrames;
exports.regexEscape = regexEscape;
exports.valueOnly = valueOnly;
exports.dataFile = dataFile;
exports.data = data;
exports.missingColumn = missingColumn;
exports.setData = setData;
exports.retry = retry;
exports.shouldContain = shouldContain;
exports.shouldBe = shouldBe;
exports.shouldNotContain = shouldNotContain;
exports.numberIn = numberIn;
exports.compares = compares;
exports.shouldCompare = shouldCompare;
exports.soft = soft;
const fs = require("fs");
const path = require("path");
const { test } = require("@playwright/test");
const { isSecret, reportCheck, reportInput } = require("./executionReport");
const { dataDelimiter, testDataFormat, timeoutMs } = require("./settings");
// The framework's settings, given on (support/settings.js).
exports.frameworkSettings = require("./settings").frameworkSettings;
exports.headless = require("./settings").headless;
exports.HERE = path.resolve(__dirname, ".."); // Apps/<app>/playwright-js
exports.APP_DIR = path.resolve(exports.HERE, ".."); // Apps/<app>
exports.PROJECT_ROOT = path.resolve(exports.APP_DIR, "..", "..");
exports.APP = path.basename(exports.APP_DIR);
exports.TIMEOUT_MS = timeoutMs();
exports.POLL_MS = 250;
const DATA_SHEET = "Data";
const COMMON_DATA = path.join(exports.PROJECT_ROOT, "Test Data", "Common Test Data"); // .xlsx or .json
const PLACEHOLDER = /\{\{\s*([A-Za-z_]\w*)\s*\}\}/g;
// Robot's iframe hop between selectors (Browser library).
const FRAME_HOP = ">>>";
// ============================================================
// Application
// ============================================================
function envName(...parts) {
    return parts.join("_").toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}
function appSettings() {
    return JSON.parse(fs.readFileSync(path.join(exports.APP_DIR, "app.json"), "utf-8"));
}
/** The controls the crawl closed popups with (Apps/<app>/popup_controls.json): a click closes one covering it. */
function overlayControls() {
    const file = path.join(exports.APP_DIR, "popup_controls.json");
    return fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, "utf-8")).controls || [] : [];
}
/** The application's address for `path` (as WebApps.get_app_url). */
function appUrl(pagePath = "/") {
    const settings = appSettings();
    let base = process.env[envName(exports.APP, "BASE_URL")];
    if (!base) {
        const configured = settings.baseUrl;
        if (configured && typeof configured === "object") {
            const env = (process.env.QE_ENV || "").trim().toLowerCase();
            base = configured[env] || configured.default;
        }
        else {
            base = configured;
        }
    }
    if (!base) {
        throw new Error(`Apps/${exports.APP}/app.json has no "baseUrl" (or set ${envName(exports.APP, "BASE_URL")})`);
    }
    return base.replace(/\/+$/, "") + "/" + String(pagePath).replace(/^\/+/, "");
}
function startPath() {
    return appSettings().loginPath || "/";
}
function waitUntil() {
    return appSettings().waitUntil || "load";
}
/** A saved browser session (crawler.py --sign-in): relative to the repository, or absolute. */
function sessionPath(session) {
    if (!session)
        return undefined;
    return path.isAbsolute(session) ? session : path.join(exports.PROJECT_ROOT, session);
}
// ============================================================
// Locator files
// ============================================================
const pages = {};
function locatorEntry(page, key) {
    if (!(page in pages)) {
        // Pages/locators/<page>.locators.json (the publish layout), else Pages/<page>.locators.json (an older one).
        const own = path.join(exports.APP_DIR, "Pages", "locators", `${page}.locators.json`);
        const file = fs.existsSync(own) ? own : path.join(exports.APP_DIR, "Pages", `${page}.locators.json`);
        pages[page] = JSON.parse(fs.readFileSync(file, "utf-8"));
    }
    const entry = pages[page][key];
    if (entry === undefined)
        throw new Error(`'${key}' is not in Apps/${exports.APP}/Pages/locators/${page}.locators.json`);
    return entry;
}
/** Where each {{parameter}} sits: 'regex' (inside /.../), 'quote' (inside "..."), else 'plain'. */
function placeholderPlaces(selector) {
    const places = {};
    let inQuote = false, inRegex = false, i = 0;
    while (i < selector.length) {
        if (selector.startsWith("{{", i)) {
            const match = /^\{\{\s*([A-Za-z_]\w*)\s*\}\}/.exec(selector.slice(i));
            if (match) {
                if (!(match[1] in places))
                    places[match[1]] = inRegex ? "regex" : inQuote ? "quote" : "plain";
                i += match[0].length;
                continue;
            }
        }
        const c = selector[i];
        if (c === "\\") {
            i += 2;
            continue;
        }
        if (!inRegex && c === '"')
            inQuote = !inQuote;
        else if (!inQuote && !inRegex && c === "/" && i > 0 && selector[i - 1] === "=")
            inRegex = true;
        else if (inRegex && c === "/")
            inRegex = false;
        i += 1;
    }
    return places;
}
function escapeValue(value, place) {
    const text = String(value);
    if (place === "regex")
        return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\//g, "\\/");
    if (place === "quote")
        return JSON.stringify(text).slice(1, -1);
    return text.replace(/([^\p{L}\p{N}_-])/gu, "\\$1");
}
function fill(selector, params) {
    const places = placeholderPlaces(selector);
    const missing = Object.keys(places).filter((p) => !(p in params));
    if (missing.length)
        throw new Error(`${selector} needs the parameter(s) ${missing.join(", ")}`);
    return selector.replace(PLACEHOLDER, (_, name) => escapeValue(params[name], places[name]));
}
/** [iframe selectors, selector] of `<page>.<key>`, parameters filled in. */
function selectorChain(page, key, params = {}) {
    const entry = locatorEntry(page, key);
    const frames = (entry.frame || []).map((hop) => fill(hop.primary, params));
    return [frames, fill(entry.primary, params)];
}
/** The entry's fallback selectors (in the same iframes as its primary), parameters filled in. */
function fallbackSelectors(page, key, params = {}) {
    return (locatorEntry(page, key).fallbacks || []).map((selector) => fill(selector, params));
}
/** A raw selector with Robot iframe hops (a >>> b) -> [[a], b]. */
function splitFrames(selector) {
    const parts = selector.split(FRAME_HOP).map((part) => part.trim());
    return [parts.slice(0, -1), parts[parts.length - 1]];
}
// ============================================================
// Values (the Robot keywords' Evaluate lines)
// ============================================================
/**
 * A value for a {{parameter}} inside a regular expression selector. fill() escapes a parameter where it sits
 * ('regex' places escape it as literal text, '/' too), so the value is passed on as it is: escaping it here as
 * well would escape it twice ("Standard\\ Basic" matches a backslash, never the text).
 */
function regexEscape(value) {
    return String(value);
}
/** The value of a labelled text: 'Order: 123 · Paid' -> '123'. */
function valueOnly(text) {
    const whole = String(text);
    const colon = whole.indexOf(":");
    const rest = (colon >= 0 ? whole.slice(colon + 1) : whole).trim();
    return rest.split(/ +[·|•] +/)[0].trim();
}
// ============================================================
// Test data
// ============================================================
/** A cell as text: a date as YYYY-MM-DD (with its time when it has one), as framework_data.py reads it. */
function cellText(value) {
    if (value === null || value === undefined)
        return "";
    if (value instanceof Date) {
        // Excel keeps no time zone: ExcelJS gives the cell's date and time as UTC.
        const text = value.toISOString();
        return text.endsWith("T00:00:00.000Z") ? text.slice(0, 10) : text.slice(0, 19).replace("T", " ");
    }
    if (typeof value === "object" && "result" in value)
        return cellText(value.result); // a formula
    if (typeof value === "object" && "richText" in value)
        return value.richText.map((r) => r.text).join("");
    return String(value).trim();
}
/** A JSON field as the cell text Excel would give: a list joined with DATA_DELIMITER, null as empty. */
function jsonText(value, where) {
    if (Array.isArray(value))
        return value.map((item) => (item === null ? "" : jsonText(item, where))).join(dataDelimiter());
    if (value !== null && typeof value === "object")
        throw new Error(`${where}: an object is not a value (use a list or a delimited text)`);
    if (value === null || value === undefined)
        return "";
    return String(value).trim();
}
/**
 * A file to upload, as the test's data names it: a path as it is; a bare name from the application's Data folder
 * (Apps/<app>/Data/<name>), else the project's Test Data folder, else as given.
 */
function uploadPath(file) {
    const name = String(file ?? "");
    if (!name || path.isAbsolute(name))
        return name;
    for (const folder of [path.join(exports.APP_DIR, "Data"), path.join(exports.PROJECT_ROOT, "Test Data")]) {
        const found = path.join(folder, name);
        if (fs.existsSync(found))
            return found;
    }
    return name;
}
exports.uploadPath = uploadPath;
/** The data file extensions a test looks for, in order: the TEST_DATA_FORMAT one first, else the other. */
function dataExtensions() {
    return testDataFormat() === "json" ? [".json", ".xlsx"] : [".xlsx", ".json"];
}
/** The data file of a name ("Data/<test>", no extension), in dataExtensions() order. */
function dataFile(stem) {
    return dataExtensions().map((extension) => stem + extension).find((file) => fs.existsSync(file));
}
async function rows(file) {
    if (path.extname(file).toLowerCase() === ".json") {
        const content = JSON.parse(fs.readFileSync(file, "utf-8"));
        const list = content && content[DATA_SHEET];
        if (!Array.isArray(list) || !list.every((row) => row && typeof row === "object" && !Array.isArray(row))) {
            throw new Error(`${path.basename(file)} has no "${DATA_SHEET}" list of rows ({"${DATA_SHEET}": [{...}, ...]})`);
        }
        // Every row has every column of the file (a field one row leaves out is an empty cell there), as in Excel.
        const columns = [...new Set(list.flatMap((row) => Object.keys(row)))];
        return list.map((row) => Object.fromEntries(columns.map((column) => [column, jsonText(row[column], `${path.basename(file)} ${column}`)])))
            .filter((row) => Object.values(row).some((v) => v));
    }
    const ExcelJS = require("exceljs");
    const workbook = new ExcelJS.Workbook();
    await workbook.xlsx.readFile(file);
    const sheet = workbook.getWorksheet(DATA_SHEET);
    if (!sheet)
        throw new Error(`${path.basename(file)} has no sheet '${DATA_SHEET}'`);
    const values = [];
    sheet.eachRow({ includeEmpty: false }, (row) => {
        values.push(row.values.slice(1).map(cellText));
    });
    const headers = values[0] || [];
    return values.slice(1).filter((row) => row.some((v) => v)).map((row) => {
        const out = {};
        headers.forEach((header, i) => { if (header)
            out[header] = row[i] || ""; });
        return out;
    });
}
/**
 * The run's environment's value for a data column: QE_DATA_<COLUMN> (a test data override) or QE_SECRET_<COLUMN> (a
 * credential), which VALIQE sets for a run on an application's environment (COLUMN: the column's name in capitals,
 * any other character an underscore). undefined when neither is set: the data file's value stays. NEW-17: the test
 * case's own value (own, when it has one) comes first - a credential is only the fallback for an empty column.
 */
function environmentValue(column, own) {
    const key = environmentKey(column);
    if (!key)
        return undefined;
    for (const [prefix, secret] of [["QE_DATA_", false], ["QE_SECRET_", true]]) {
        if (secret && own !== undefined && own !== null && own !== "")
            continue;
        const name = prefix + key;
        if (name === "QE_DATA_ROW" || name === "QE_DATA_FILE")
            continue;
        const value = process.env[name];
        if (value !== undefined)
            return { value, secret };
    }
    return undefined;
}
/** A data column's name as the environment writes it (User name: USER_NAME): QE_DATA_<KEY>, QE_SECRET_<KEY>. */
function environmentKey(column) {
    return String(column).replace(/[^A-Za-z0-9]+/g, "_").replace(/^_+|_+$/g, "").toUpperCase();
}
/**
 * [the row with the environment's values, the row as the report shows it (a credential masked, and a column the
 * publish left out as a secret: withheld, NEW-320)].
 */
function withEnvironment(row, withheld = []) {
    const out = { ...row };
    const shown = { ...row };
    for (const column of Object.keys(row)) {
        const found = environmentValue(column, row[column]);
        if (found) {
            out[column] = found.value;
            shown[column] = found.secret ? "********" : found.value;
        }
        if (withheld.includes(column) && out[column])
            shown[column] = "********";
    }
    return [out, shown];
}
const SECRET_DATA_SUFFIX = ".secrets.json"; // NEW-320: Data/<test>.secrets.json (git-ignored), as the publish writes it
exports.SECRET_DATA_SUFFIX = SECRET_DATA_SUFFIX;
const DATA_RECORD = ".generated-data.json"; // the publish's record: per data file, the secret columns it left out
function jsonFile(file) {
    try {
        return JSON.parse(fs.readFileSync(file, "utf-8"));
    }
    catch {
        return undefined;
    }
}
const DATA_SET_COLUMN = "Data Set"; // a data-driven test's row name: its secret values' identity (secretEntry)
/**
 * NEW-320: the secret data file's entry for data row index (from 1) of rows: the one its Data Set names, in any
 * order; else, for the only row of a one-row file, the file's only unnamed entry; undefined when none is that row's
 * (a row testers moved, removed or added never gets another row's value). The publish's rule:
 * publish_data.secret_entry.
 */
function secretEntry(entries, dataRows, index) {
    const name = (row) => (row && typeof row === "object" ? String(row[DATA_SET_COLUMN] ?? "").trim() : "");
    const list = Array.isArray(entries) ? entries.filter((e) => e && typeof e === "object" && !Array.isArray(e)) : [];
    const own = index >= 1 && index <= dataRows.length ? name(dataRows[index - 1]) : "";
    if (own)
        return list.find((e) => name(e) === own);
    return dataRows.length === 1 && list.length === 1 && !name(list[0]) ? list[0] : undefined;
}
/**
 * NEW-320: [{column: value} of data row index of dataRows the publish left out of the data file - its own git-ignored
 * <test>.secrets.json beside it (secretEntry), {} when it has none for the row -, the columns it left out: its
 * record's "withheld"].
 */
function withheldData(file, dataRows, index) {
    const stem = path.basename(file, path.extname(file));
    const content = jsonFile(path.join(path.dirname(file), stem + SECRET_DATA_SUFFIX));
    const row = secretEntry(content && content[DATA_SHEET], dataRows, index);
    const relative = path.relative(exports.APP_DIR, path.resolve(file)).split(path.sep).join("/");
    const entry = (jsonFile(path.join(exports.APP_DIR, DATA_RECORD)) || {})[relative];
    const withheld = entry && Array.isArray(entry.withheld) ? entry.withheld.map(String) : [];
    const values = row && typeof row === "object" && !Array.isArray(row)
        ? Object.fromEntries(Object.entries(row).filter(([k]) => k !== DATA_SET_COLUMN)
            .map(([k, v]) => [k, jsonText(v, `${stem}${SECRET_DATA_SUFFIX} ${k}`)]))
        : {};
    return [values, withheld];
}
/**
 * NEW-320: a secret column of the test's data file (by its name, or one the publish left out: withheld) still
 * empty, that its secret data file does not give (given: even empty, as the test case says) and the run's
 * environment sets nothing for (environmentValue), stops the test with a plain message - an empty password is
 * never typed silently.
 */
function requireSecrets(columns, values, withheld = [], given = {}, file = "") {
    for (const column of columns) {
        if (!(isSecret(column) || withheld.includes(column)) || column in given || String(values[column] ?? "") !== ""
            || environmentValue(column) !== undefined)
            continue;
        const where = file ? `Data/${path.basename(file, path.extname(file))}${SECRET_DATA_SUFFIX}`
          : `its${SECRET_DATA_SUFFIX} file`;
        throw new Error(`The secret value of data column '${column}' is not given: set QE_SECRET_${environmentKey(column)} ` +
            `for the run (the application environment's credentials), or publish the test on this machine (it writes ` +
            `${where}, kept out of git)`);
    }
}
const TYPED_SECRETS_FILE = ".typed-secrets.jsonl"; // one name in the three runtimes and the portal
exports.TYPED_SECRETS_FILE = TYPED_SECRETS_FILE;
const TYPED_SECRETS_DIR_VARIABLE = "QE_TYPED_SECRETS_DIR"; // the portal gives a run its results folder here
const TYPED_SECRETS_FOLDER = ""; // filled in when published: the runs' results folder
const RECORDED = new Set();
/**
 * DEC-32: a value typed into a password / secret field goes to a git-ignored file in the run's results folder
 * ({"field": name, "value": value} per line): the portal reads it, adds the values to the run's masked set and
 * deletes it. Never printed, never in the report.
 */
function recordTypedSecret(field, value) {
    const text = value === undefined || value === null ? "" : String(value);
    const place = process.env[TYPED_SECRETS_DIR_VARIABLE] || (TYPED_SECRETS_FOLDER ? path.join(exports.PROJECT_ROOT, TYPED_SECRETS_FOLDER) : "");
    if (!text || RECORDED.has(text) || !place)
        return;
    RECORDED.add(text);
    try {
        const folder = place;
        fs.mkdirSync(folder, { recursive: true });
        const ignore = path.join(folder, ".gitignore");
        if (!fs.existsSync(ignore))
            fs.writeFileSync(ignore, TYPED_SECRETS_FILE + "\n");
        fs.appendFileSync(path.join(folder, TYPED_SECRETS_FILE), JSON.stringify({ field: String(field).slice(0, 80), value: text }) + "\n");
    }
    catch {
        // the run goes on: the portal's other masks still apply
    }
}
/** The values of a data row's secret columns (named like a secret, or masked in the report) for the portal to mask. */
function recordSecretColumns(row, shown) {
    for (const column of Object.keys(row)) {
        if (isSecret(column) || shown[column] !== row[column])
            recordTypedSecret(column, row[column]);
    }
}
/** The data files the test's row came from (data()), for missingColumn's message; found false: there was none. */
let dataSource = { files: [], found: true };
/**
 * Fails the test for a column it reads that its data row does not have (the generated test reads a column as
 * values["Column"] ?? missingColumn("Column")): a renamed or deleted column, or no data file at all, is an error
 * naming it, never an empty value. A cell left empty on purpose is a column the row has: it reads as "".
 */
function missingColumn(column) {
    const [file, ...others] = dataSource.files.length ? dataSource.files : ["the test's data file"];
    if (!dataSource.found) {
        throw new Error(`The test's data file ${file} was not found: the test reads column '${column}' from it`);
    }
    const where = others.length ? `${file} or ${others.join(" or ")}` : file;
    throw new Error(`Column '${column}' is not in ${where}: the test reads it (add the column, or rebuild the test)`);
}
/**
 * Data set QE_DATA_ROW (default 1) of Apps/<app>/Data/<test>.xlsx - or of QE_DATA_FILE, the data
 * sheet a scenario step gives the test; empty cells from the common data row; a column the run's
 * environment sets (environmentValue) has the environment's value. dataSet: the row a
 * data-driven test's test reads (its data set), which wins. No data file: an empty row, and a
 * column the test reads from it fails (missingColumn). The row holds only its columns: nothing
 * inherited (toString, constructor) reads as a column, so such a name fails as missing too.
 */
async function data(testName, dataSet) {
    return Object.assign(Object.create(null), await dataValues(testName, dataSet));
}
async function dataValues(testName, dataSet) {
    const file = process.env.QE_DATA_FILE || dataFile(path.join(exports.APP_DIR, "Data", testName));
    if (!file || !fs.existsSync(file)) {
        const expected = file || path.join(exports.APP_DIR, "Data", testName) + dataExtensions()[0];
        dataSource = { files: [path.relative(exports.PROJECT_ROOT, expected).split(path.sep).join("/")], found: false };
        return {};
    }
    dataSource = { files: [path.basename(file)], found: true };
    const all = await rows(file);
    const index = dataSet || Number(process.env.QE_DATA_ROW || "1");
    if (index < 1 || index > all.length) {
        throw new Error(`${path.basename(file)} has ${all.length} data row(s); row ${index} was asked for`);
    }
    let row = all[index - 1];
    // NEW-320: the test case's own secret values, left out of the data file, for an empty cell (a value there wins)
    const [secret, withheld] = withheldData(file, all, index);
    row = { ...row, ...Object.fromEntries(Object.entries(secret).filter(([k]) => k in row && !row[k])) };
    const name = row.Identifier || `Row ${index}`;
    const env = (process.env.QE_ENV || "").trim() || row.Environment || "";
    const commonFile = dataFile(COMMON_DATA);
    if ((env || row.Identifier) && commonFile) {
        const common = (await rows(commonFile)).find((r) => (r.Environment || "") === env && (r.Identifier || "") === (row.Identifier || ""));
        if (!common) {
            throw new Error(`${path.basename(commonFile)} has no row for Environment '${env}' and Identifier '${row.Identifier || ""}'`);
        }
        const own = Object.fromEntries(Object.entries(row).filter(([, v]) => v));
        dataSource.files.push(path.basename(commonFile));
        // A cell left empty that the common row has no column for stays a column of the row (empty), as in Robot.
        const [merged, shown] = withEnvironment({ ...row, ...common, ...own }, withheld);
        await reportInput(Object.fromEntries(Object.keys(own).map((k) => [k, shown[k]])), path.basename(file), name);
        await reportInput(Object.fromEntries(Object.keys(common).filter((k) => !(k in own)).map((k) => [k, shown[k]])), path.basename(commonFile), name);
        requireSecrets(Object.keys(row), merged, withheld, secret, file);
        recordSecretColumns(merged, shown);
        return merged;
    }
    const [merged, shown] = withEnvironment(row, withheld);
    await reportInput(shown, path.basename(file), name);
    requireSecrets(Object.keys(row), merged, withheld, secret, file);
    recordSecretColumns(merged, shown);
    return merged;
}
/**
 * A value the test gives the scenario's next steps (Robot: Set Data), under a column name. Written
 * to QE_VALUES_FILE when a scenario runs the test; nothing otherwise.
 */
function setData(column, value) {
    const file = process.env.QE_VALUES_FILE;
    if (!file)
        return;
    const line = { test: test.info().title, column, value: value === undefined || value === null ? "" : String(value) };
    fs.appendFileSync(file, JSON.stringify(line) + "\n", "utf-8");
}
// ============================================================
// Checks
// ============================================================
/** The last value read; read() again until check(value) or the timeout. */
async function retry(read, check, timeoutMs = exports.TIMEOUT_MS) {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
        const value = await read();
        if (check(value) || Date.now() >= deadline)
            return value;
        await new Promise((resolve) => setTimeout(resolve, exports.POLL_MS));
    }
}
/** Fails unless the value read() gives contains `expected` within the timeout. */
async function shouldContain(read, expected, what) {
    const value = await retry(read, (v) => String(v).includes(String(expected)));
    const passed = String(value).includes(String(expected));
    if (!probing)
        await reportCheck(what, `contains '${expected}'`, value, passed);
    if (!passed) {
        throw new Error(`${what} '${value}' does not contain '${expected}'`);
    }
    return value;
}
async function shouldBe(read, expected, what) {
    const value = await retry(read, (v) => String(v) === String(expected));
    if (!probing)
        await reportCheck(what, expected, value, String(value) === String(expected));
    if (String(value) !== String(expected))
        throw new Error(`${what} '${value}' is not '${expected}'`);
    return value;
}
/** Fails while the value read() gives contains `expected`, until the timeout (a value said not to be shown). */
async function shouldNotContain(read, expected, what) {
    const value = await retry(read, (v) => !String(v).includes(String(expected)));
    const passed = !String(value).includes(String(expected));
    if (!probing)
        await reportCheck(what, `does not contain '${expected}'`, value, passed);
    if (!passed)
        throw new Error(`${what} '${value}' contains '${expected}'`);
    return value;
}
/** The first number a text shows ("Total: $1,250.50" -> 1250.5), NaN for none. */
function numberIn(text) {
    const found = String(text ?? "").match(/-?\d[\d,]*(?:\.\d+)?/);
    return found ? Number(found[0].replace(/,/g, "")) : NaN;
}
/** Whether a number compares as `how` (">", ">=", "<", "<=", "==") with the expected one. */
function compares(value, how, expected) {
    const wanted = numberIn(expected);
    if (Number.isNaN(value) || Number.isNaN(wanted))
        return false;
    return how === ">" ? value > wanted : how === ">=" ? value >= wanted : how === "<" ? value < wanted
        : how === "<=" ? value <= wanted : value === wanted;
}
/** Fails unless the number read() gives compares as `how` with `expected` within the timeout. */
async function shouldCompare(read, how, expected, what) {
    const value = await retry(read, (v) => compares(v, how, expected));
    const passed = compares(value, how, expected);
    if (!probing)
        await reportCheck(what, `${how} ${expected}`, value, passed);
    if (!passed)
        throw new Error(`${what} ${value} is not ${how} ${expected}`);
    return value;
}
/** A soft check (Robot: Run Keyword And Warn On Failure): a failure is a warning; the test goes on. */
let probing = 0; // inside soft(): a probe, not a validation point of the report (Robot's report too)
async function soft(check) {
    probing++;
    try {
        return await check();
    }
    catch (error) {
        const message = `WARN: ${error instanceof Error ? error.message : String(error)}`;
        console.log(message);
        test.info().annotations.push({ type: "warning", description: message });
        return undefined;
    }
    finally {
        probing--;
    }
}
