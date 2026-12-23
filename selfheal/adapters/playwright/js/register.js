/*
 * selfheal for Playwright Test (TypeScript / JavaScript), with no change to
 * the tests: loaded into every worker by Node's --require.
 *
 *   NODE_OPTIONS=--require <selfheal>/adapters/playwright/js/register.js npx playwright test
 *   npx playwright test --reporter=list,<selfheal>/adapters/playwright/js/reporter.js   (the run's report)
 *
 * In each worker it wraps Playwright's Locator actions (click, fill, ... -
 * config playwright.actions) and the locator assertions behind
 * expect(locator) (Locator._expect): before each one runs, selfheal's
 * engine checks its selector and heals it (python -m selfheal
 * serve-playwright, one per worker, spoken to over its stdin / stdout -
 * remote.py). A healed action runs on the element found; one with nothing
 * to heal fails fast. A locator inside a frame, a call while no test runs,
 * or any selfheal error: the call runs as written.
 *
 * The Locator class is not exported: it is wrapped from the first page a
 * worker opens (BrowserType.launch / connect / launchPersistentContext ->
 * newContext -> newPage), on the playwright-core the tests use.
 *
 * Environment:
 *   SELFHEAL_ENGINE     a packaged engine (no Python needed: scripts/build_engine.py; or engine/ beside this file)
 *   SELFHEAL_PYTHON     else the Python with selfheal (default: python)
 *   SELFHEAL_OUTPUT     the run's records and report (default: selfheal-output in the folder the run starts in)
 *   SELFHEAL_CONFIG     selfheal's settings (default: selfheal.json there)
 *   SELFHEAL_MODE       off, learn, report or heal
 *   SELFHEAL_DEBUG=1    the pipe's messages on stderr
 */

"use strict";

const childProcess = require("child_process");
const path = require("path");
const readline = require("readline");

const TAG = "[selfheal]";
const FRAME_HOP = "internal:control=enter-frame";
// The argument holding an action's options ({ timeout }): the first unless the method takes a value first.
const OPTIONS_AT = {
  fill: 1, type: 1, pressSequentially: 1, press: 1, selectOption: 1, setChecked: 1, getAttribute: 1,
  setInputFiles: 1, dragTo: 1,
};
// Locator methods selfheal's own page calls use, unwrapped.
const OWN = ["count", "waitFor", "evaluate", "click", "fill", "selectOption", "press", "check", "uncheck", "hover"];

const state = {
  link: null, linkFailed: false, actions: null, original: {}, patched: false, pages: new Map(), nextPage: 1,
  test: null, testInfo: null, busy: false, warned: new Set(), require: null,
};

function warnOnce(key, message) {
  if (!state.warned.has(key)) {
    state.warned.add(key);
    process.stderr.write(`${TAG} ${message}\n`);
  }
}

function debug(message) {
  // SELFHEAL_DEBUG=1: on stderr; a file's path: appended there (a worker's stderr may not be shown).
  const where = process.env.SELFHEAL_DEBUG;
  if (!where) return;
  const line = `${TAG} ${process.pid} ${message}\n`;
  if (where === "1") process.stderr.write(line);
  else require("fs").appendFileSync(where, line);
}

// ============================================================
// The project's Playwright
// ============================================================

/** require() from the project the tests run in (its @playwright/test and playwright-core), not from here. */
function projectRequire() {
  if (state.require) return state.require;
  const { createRequire } = require("module");
  let from = createRequire(path.join(process.cwd(), "noop.js"));
  for (const name of ["@playwright/test", "playwright"]) {
    try {
      from = createRequire(from.resolve(`${name}/package.json`));
    } catch (error) { /* not there: the next */ }
  }
  state.require = from;
  return from;
}

function currentTestInfo() {
  if (state.provider) return state.provider();      // another runner's test (cucumber.js), not Playwright Test's
  try {
    return projectRequire()("@playwright/test").test.info();
  } catch (error) {
    try {
      return require(require.resolve("@playwright/test", { paths: [process.cwd()] })).test.info();
    } catch (again) {
      return null;
    }
  }
}

// ============================================================
// The pipe to the engine
// ============================================================

class Link {
  constructor() {
    const [command, args] = require("./engine.js").engineCommand(["serve-playwright"]);
    this.child = childProcess.spawn(command, args, {
      stdio: ["pipe", "pipe", "inherit"],
      env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      windowsHide: true,
    });
    this.next = 1;
    this.waiting = new Map();
    this.dead = null;
    this.child.on("error", (error) => this.fail(error));
    this.child.on("exit", (code) => this.fail(new Error(`selfheal's engine ended (exit ${code})`)));
    readline.createInterface({ input: this.child.stdout }).on("line", (line) => this.received(line));
  }

  fail(error) {
    this.dead = this.dead || error;
    for (const { reject } of this.waiting.values()) reject(this.dead);
    this.waiting.clear();
  }

  write(message) {
    debug(`-> ${JSON.stringify(message).slice(0, 300)}`);
    this.child.stdin.write(JSON.stringify(message) + "\n");
  }

  request(method, params) {
    if (this.dead) return Promise.reject(this.dead);
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.waiting.set(id, { resolve, reject });
      this.write({ id, method, params });
    });
  }

  async received(line) {
    debug(`<- ${line.slice(0, 300)}`);
    let message;
    try {
      message = JSON.parse(line);
    } catch (error) {
      return;
    }
    if (message.call !== undefined) {
      // The engine asks the page while it answers a request.
      let reply;
      try {
        reply = { reply: message.call, result: await pageCall(message.page, message.op, message.params || {}) };
      } catch (error) {
        reply = { reply: message.call, error: String((error && error.message) || error).slice(0, 500) };
      }
      this.write(reply);
      return;
    }
    const waiting = this.waiting.get(message.id);
    if (!waiting) return;
    this.waiting.delete(message.id);
    if (message.error) waiting.reject(new Error(message.error));
    else waiting.resolve(message.result);
  }

  close() {
    try {
      this.child.stdin.end();
    } catch (error) { /* gone */ }
  }
}

async function link() {
  if (state.linkFailed) return null;
  if (state.link) return state.link;
  try {
    const opened = new Link();
    const result = await opened.request("open", {
      output_dir: path.resolve(process.env.SELFHEAL_OUTPUT || "selfheal-output"), root: process.cwd(),
      mode: process.env.SELFHEAL_MODE || null,
    });
    state.actions = new Set(result.actions || []);
    state.link = opened;
    if (result.mode === "off") state.linkFailed = true;
    return state.link;
  } catch (error) {
    state.linkFailed = true;
    warnOnce("link", `the engine could not start (${error.message}): tests run as written. ` +
      "Set SELFHEAL_ENGINE to a packaged engine, or SELFHEAL_PYTHON to the Python with selfheal.");
    return null;
  }
}

// ============================================================
// The page, as the engine asks it
// ============================================================

function pageId(page) {
  for (const [id, known] of state.pages) if (known === page) return id;
  const id = state.nextPage++;
  state.pages.set(id, page);
  watchErrors(page);
  return id;
}

/** The page's script errors and console errors, kept for the engine's facts (classify.py). */
const pageErrors = new WeakMap();
function watchErrors(page) {
  if (pageErrors.has(page)) return;
  const kept = [];
  pageErrors.set(page, kept);
  const keep = (text) => {
    kept.push(String(text).replace(/\s+/g, " ").slice(0, 300));
    if (kept.length > 20) kept.splice(0, kept.length - 20);
  };
  try {
    page.on("pageerror", (error) => keep(`${error.name || "Error"}: ${error.message}`));
    page.on("console", (message) => { if (message.type() === "error") keep(`console: ${message.text()}`); });
  } catch (error) { /* a page that cannot be watched: no facts from it */ }
}

const compiled = new Map();
function compile(script) {
  if (!compiled.has(script)) compiled.set(script, new Function(`return (${script});`)());
  return compiled.get(script);
}

async function hidden(page, fn) {
  // selfheal's own calls are not steps of the test (its report, its trace).
  if (typeof page._wrapApiCall === "function") return page._wrapApiCall(fn, { internal: true });
  return fn();
}

async function pageCall(id, op, params) {
  const page = state.pages.get(id);
  if (!page) throw new Error("the page is closed");
  const O = state.original;
  return hidden(page, async () => {
    if (op === "count") return await O.count.call(page.locator(params.selector));
    if (op === "wait") {
      try {
        await O.waitFor.call(page.locator(params.selector).first(), { state: "attached", timeout: params.ms });
        return true;
      } catch (error) {
        return false;
      }
    }
    if (op === "evaluate") {
      const fn = compile(params.script);
      if (params.selector) return await O.evaluate.call(page.locator(params.selector).first(), fn, params.arg);
      return await page.evaluate(fn, params.arg);
    }
    if (op === "screenshot") {
      await page.screenshot({ path: params.path });
      return true;
    }
    if (op === "settle") {
      try {
        await page.waitForLoadState("load", { timeout: params.ms });
        return true;
      } catch (error) {
        return false;
      }
    }
    if (op === "act") {
      const step = params.step || {};
      const target = page.locator(step.selector);
      try {
        if (step.action === "click") await O.click.call(target);
        else if (step.action === "fill") await O.fill.call(target, step.value || "");
        else if (step.action === "select") await O.selectOption.call(target, step.value || "");
        else if (step.action === "press") await O.press.call(target, step.key || "Enter");
        else if (["check", "uncheck", "hover"].includes(step.action)) await O[step.action].call(target);
        else return `no action ${step.action}`;
        return true;
      } catch (error) {
        return String(error.message || error).slice(0, 400);
      }
    }
    if (op === "errors") return pageErrors.get(page) || [];
    if (op === "pages") return page.context().pages().length;
    if (op === "tabs") return page.context().pages().map(pageId);         // a flow change's tabs (SH-19)
    if (op === "in_frame") {
      for (const frame of page.frames().slice(1, 11)) {
        try {
          if (await O.count.call(frame.locator(params.selector)) > 0) return frame.name() || frame.url() || "an iframe";
        } catch (error) { /* a frame that went away */ }
      }
      return null;
    }
    throw new Error(`no page call ${op}`);
  });
}

// ============================================================
// Tests
// ============================================================

function testKey(info) {
  return `${info.testId}#${info.retry}`;
}

/** The test now running started in the engine; the one before it ended first (its result is known by now). */
async function ensureTest(engine, info) {
  if (state.test === testKey(info)) return;
  await endTest(engine);
  const root = (info.config && info.config.rootDir) || process.cwd();
  const suite = path.relative(root, info.file).split(path.sep).join("/");
  const title = info.titlePath.filter((part) => part && part !== suite && !info.file.endsWith(part)).join(" > ");
  // attempt: Playwright's own retries (retries in playwright.config) - selfheal records them, never adds one.
  await engine.request("start_test", { suite, test: `${suite} > ${title}`, source: info.file,
                                       attempt: (info.retry || 0) + 1 });
  state.test = testKey(info);
  state.testInfo = info;
}

async function endTest(engine) {
  const info = state.testInfo;
  if (!info) return;
  state.test = null;
  state.testInfo = null;
  const failed = info.status !== undefined && info.status !== info.expectedStatus && info.status !== "skipped";
  const message = failed && info.error ? String(info.error.message || "").slice(0, 2000) : "";
  try {
    await engine.request("end_test", { failed, message });
  } catch (error) { /* the engine is gone: nothing to record */ }
}

/** The worker's last test ended and the engine closed: when its browser closes (the worker's teardown). */
async function finish() {
  if (!state.link) return;
  const engine = state.link;
  await endTest(engine);
  try {
    await engine.request("close", { write_report: false });
  } catch (error) { /* gone */ }
  engine.close();
  state.link = null;
  state.linkFailed = true;
}

// ============================================================
// Wrapped calls
// ============================================================

function functionsOf(stack) {
  // [names] of the test code's functions the call came through, closest first.
  const found = [];
  const files = [];
  for (const line of String(stack || "").split("\n").slice(1)) {
    const match = /at (?:async )?(.*?) \((.*):(\d+):\d+\)$/.exec(line.trim()) || /at (?:async )?()(.*):(\d+):\d+$/.exec(line.trim());
    if (!match) continue;
    const file = match[2];
    if (/node_modules|[\\/]selfheal[\\/]|^node:|internal[\\/]/.test(file)) continue;
    files.push({ file, line: Number(match[3]) });
    if (match[1]) found.push(match[1]);
  }
  return { functions: found, source: files[0] || null };
}

// ============================================================
// Playwright's internals - each read here only, each guarded (SH-16)
// ============================================================
//
// Public API is used where there is one: locator.page(), page.mainFrame(), page.locator(), the project's
// use.actionTimeout. What has none: a locator's selector (_selector) and frame (_frame), the page's timeout
// (_timeoutSettings: setDefaultTimeout), expect(locator)'s entry (_expect), selfheal's calls kept out of the
// test's steps (_wrapApiCall), a reused context (_newContextForReuse). One that a Playwright version lacks is
// said once; what needs it runs as written.

const internals = {
  selector(locator) {
    const found = locator && locator._selector;
    if (typeof found === "string") return found;
    missing("_selector", "locator calls run as written: nothing is healed");
    return null;
  },
  inMainFrame(locator, page) {
    if (!("_frame" in Object(locator))) {
      missing("_frame", "a locator's frame is taken as the page's");
      return true;
    }
    return locator._frame === page.mainFrame();
  },
  pageTimeoutMs(page) {
    // setDefaultTimeout / actionTimeout as the page has it; 1.63: { signal, timeout }, earlier a number.
    try {
      const found = page._timeoutSettings.timeout({});
      const ms = typeof found === "number" ? found : found && found.timeout;
      if (ms > 0) return ms;
    } catch (error) {
      missing("_timeoutSettings", "the step's wait is the project's actionTimeout");
    }
    return null;
  },
};

function missing(name, effect) {
  warnOnce(`internal:${name}`, `Playwright ${playwrightVersion()} has no ${name}: ${effect}`);
}

function playwrightVersion() {
  try {
    return projectRequire()("playwright-core/package.json").version;
  } catch (error) {
    return "(unknown version)";
  }
}

function eligible(locator) {
  if (state.busy || state.linkFailed) return null;
  const selector = internals.selector(locator);
  if (!selector) return null;           // a frameLocator's (FRAME_HOP) too: the engine heals inside the frame
  let page;
  try {
    page = locator.page();
    if (!internals.inMainFrame(locator, page)) return null;
  } catch (error) {
    return null;
  }
  const info = currentTestInfo();
  if (!info) return null;
  return { selector, page, info };
}

function pageTimeout(page, info) {
  const ms = internals.pageTimeoutMs(page);
  if (ms) return ms / 1000;
  const configured = info && info.project && info.project.use && info.project.use.actionTimeout;   // public
  return configured > 0 ? configured / 1000 : 30;
}

/** The call checked and healed, run with the selector to use, its result given to the engine. */
async function step(locator, call, run) {
  const found = eligible(locator);
  if (!found) return run(locator, null);
  const engine = await link();
  if (!engine || (state.actions && !state.actions.has(call.method))) return run(locator, null);
  const { functions, source } = functionsOf(new Error().stack);
  let decided;
  state.busy = true;
  try {
    await ensureTest(engine, found.info);
    decided = await engine.request("before", {
      page: pageId(found.page), method: call.method, selector: found.selector, state: call.state || null,
      assertion: call.assertion || null, negated: !!call.negated,
      timeout_s: call.timeout_ms ? call.timeout_ms / 1000 : pageTimeout(found.page, found.info),
      functions, source: source && source.file, line: source && source.line,
      gherkin: found.info.gherkin || null,
    });
  } catch (error) {
    warnOnce("before", `${error.message}: steps run as written`);
    return run(locator, null);
  } finally {
    state.busy = false;
  }
  annotate(found.info, decided.note);
  // The page's own locator (public): a main frame's locator, its selector whole (a frameLocator's included).
  const target = decided.used !== found.selector ? found.page.locator(decided.used) : locator;
  let result;
  try {
    result = await run(target, decided.fail_fast_ms);
  } catch (error) {
    if (decided.token) await engine.request("after", { token: decided.token, passed: false,
      message: String(error.message || error).slice(0, 1000) }).then((r) => annotate(found.info, r && r.note),
      () => {});
    throw error;
  }
  if (decided.token) {
    const passed = call.passed ? call.passed(result) : true;
    await engine.request("after", { token: decided.token, passed,
      message: passed ? "" : call.message(result) }).catch(() => {});
  }
  return result;
}

/** What selfheal did or found in the test, shown in Playwright's own report (an annotation "selfheal"). */
function annotate(info, note) {
  if (!note || !info || !Array.isArray(info.annotations)) return;
  try {
    info.annotations.push({ type: "selfheal", description: String(note).slice(0, 500) });
  } catch (error) { /* a test that has ended: nothing to add */ }
}

function withTimeout(args, at, timeout) {
  if (!timeout) return args;
  const copy = args.slice();
  while (copy.length <= at) copy.push(undefined);
  copy[at] = { ...(copy[at] || {}), timeout };
  return copy;
}

function wrapAction(proto, name) {
  const original = proto[name];
  if (typeof original !== "function" || original.__selfheal__) return;
  state.original[name] = state.original[name] || original;
  const at = OPTIONS_AT[name] || 0;
  const wrapped = function (...args) {
    const options = args[at] && typeof args[at] === "object" && !Array.isArray(args[at]) ? args[at] : {};
    return step(this, { method: name, state: name === "waitFor" ? options.state : null, timeout_ms: options.timeout },
      (target, failFast) => original.apply(target, withTimeout(args, at, failFast)));
  };
  wrapped.__selfheal__ = true;
  proto[name] = wrapped;
}

function wrapExpect(proto) {
  const original = proto._expect;
  if (typeof original !== "function") {
    missing("Locator._expect", "expect(locator) assertions run as written (actions are still healed)");
    return;
  }
  if (original.__selfheal__) return;
  const wrapped = function (expression, options) {
    options = options || {};
    return step(this, {
      method: "expect", assertion: expression, negated: !!options.isNot, timeout_ms: options.timeout,
      // An assertion that does not hold returns { matches } (the matcher throws later): its result says.
      passed: (result) => !result || result.matches !== !!options.isNot,
      message: (result) => [].concat((result && result.log) || []).join(" ").slice(0, 1000) ||
        `expect ${expression} did not hold`,
    }, (target, failFast) => original.call(target, expression, failFast ? { ...options, timeout: failFast } : options));
  };
  wrapped.__selfheal__ = true;
  proto._expect = wrapped;
}

function patchLocators(page) {
  if (state.patched) return;
  const proto = Object.getPrototypeOf(page.locator("html"));
  for (const name of OWN) state.original[name] = proto[name];
  const actions = ["click", "dblclick", "tap", "hover", "focus", "check", "uncheck", "setChecked", "fill", "clear",
    "type", "pressSequentially", "press", "selectOption", "selectText", "setInputFiles", "textContent", "innerText",
    "innerHTML", "inputValue", "getAttribute", "isChecked", "scrollIntoViewIfNeeded", "dragTo", "waitFor"];
  for (const name of actions) wrapAction(proto, name);
  wrapExpect(proto);
  state.patched = true;
  debug("Locator wrapped");
}

// ============================================================
// From the browser the worker launches to its first page
// ============================================================

function wrapResult(owner, name, then) {
  const original = owner[name];
  if (typeof original !== "function" || original.__selfheal__) return;
  const wrapped = async function (...args) {
    const result = await original.apply(this, args);
    debug(`${name}: watching what it made`);
    try {
      then(result);
    } catch (error) {
      warnOnce("wrap", `${name}: ${error.message}`);
    }
    return result;
  };
  wrapped.__selfheal__ = true;
  owner[name] = wrapped;
}

function watchContext(context) {
  const proto = Object.getPrototypeOf(context);
  wrapResult(proto, "newPage", (page) => patchLocators(page));
  for (const page of context.pages()) patchLocators(page);
}

function watchBrowser(browser) {
  const proto = Object.getPrototypeOf(browser);
  wrapResult(proto, "newContext", watchContext);
  wrapResult(proto, "_newContextForReuse", watchContext);
  wrapResult(proto, "newPage", (page) => patchLocators(page));
  const close = proto.close;
  if (typeof close === "function" && !close.__selfheal__) {
    const wrapped = async function (...args) {
      await finish();
      return close.apply(this, args);
    };
    wrapped.__selfheal__ = true;
    proto.close = wrapped;
  }
}

function isWorker() {
  // A Playwright Test worker's main thread, known by its entry script (TEST_WORKER_INDEX is set only after this
  // file is loaded): worker/workerProcessEntry.js in recent versions; common/process.js in older ones (1.55), which
  // start every child process with it, the test loader's too (wrapped as well: it opens no browser, so nothing
  // happens there). Never the thread Node runs ESM loader hooks in (module.register: 1.55's TypeScript loader):
  // it has modules of its own that the tests never see.
  if (!require("worker_threads").isMainThread) return false;
  return !!process.env.TEST_WORKER_INDEX ||
    /workerProcessEntry|[\\/]worker[\\/]|[\\/]lib[\\/]common[\\/]process\.js$/.test(String(process.argv[1] || ""));
}

/** A playwright-core (or a package re-exporting it) watched: its browsers' launch and connect wrapped, once. */
function watchCore(core) {
  if (!core || !core.chromium) return false;
  const proto = Object.getPrototypeOf(core.chromium);
  if (!proto || (proto.launch && proto.launch.__selfheal__)) return true;
  wrapResult(proto, "launch", watchBrowser);
  wrapResult(proto, "connect", watchBrowser);
  wrapResult(proto, "connectOverCDP", watchBrowser);
  wrapResult(proto, "launchPersistentContext", watchContext);
  debug(`watching playwright-core ${core.chromium.constructor.name}`);
  return true;
}

function install(force) {
  if (!force && !isWorker()) return;               // the runner's own process: nothing to wrap there
  if (state.installed) return;
  state.installed = true;
  if (process.env.SELFHEAL_MODE !== "off") {        // said at the start, not only when a locator fails
    const problem = require("./engine.js").engineProblem();
    if (problem) warnOnce("engine", `selfheal off: ${problem}: tests run as written. ` +
      "Set SELFHEAL_ENGINE to a packaged engine, or SELFHEAL_PYTHON to the Python with selfheal.");
  }
  // Each playwright-core the process loads is watched as it is loaded: the tests may load another copy than the
  // one found from the project (a bundle, a nested node_modules) - Node's Module._load, stable since 0.x.
  const Module = require("module");
  const load = Module._load;
  if (typeof load === "function" && !load.__selfheal__) {
    const watching = function (request) {
      const result = load.apply(this, arguments);
      // Any module handing out Playwright's browser types, whatever it was asked by (a path, a bundle).
      if (result && (typeof result === "object" || typeof result === "function") && result.chromium &&
          typeof result.chromium.launch === "function") {
        try {
          watchCore(result);
        } catch (error) {
          warnOnce("wrap", `playwright-core: ${error.message}`);
        }
      }
      return result;
    };
    watching.__selfheal__ = true;
    Module._load = watching;
  }
  let core = null;
  try {
    core = projectRequire()("playwright-core");
  } catch (error) { /* not loaded from the project now: watched when the tests load it */ }
  if (core) watchCore(core);
  process.on("exit", () => state.link && state.link.close());
}

install();

/** Which of Playwright's internals selfheal uses this Playwright has: {name: true | false} (tests, check). */
function internalsOf(page) {
  const locator = page.locator("html");
  const proto = Object.getPrototypeOf(locator);
  let timeout = false;
  try {
    timeout = !!page._timeoutSettings && typeof page._timeoutSettings.timeout === "function";
  } catch (error) { /* none */ }
  return {
    _selector: typeof locator._selector === "string", _frame: "_frame" in locator, _timeoutSettings: timeout,
    _expect: typeof proto._expect === "function" || typeof (proto._expect || {}).__selfheal__ !== "undefined",
    _wrapApiCall: typeof page._wrapApiCall === "function",
  };
}

module.exports = {
  functionsOf, OPTIONS_AT, internalsOf,
  // For another test runner (cucumber.js): its own test as Playwright Test's testInfo, selfheal installed in its
  // process, and the test ended when the runner says so.
  install, useTestInfo: (provider) => { state.provider = provider; },
  endTest: async () => { if (state.link) await endTest(state.link); },
  finish,
};
