/*
 * selfheal for Cypress, in the browser: loaded with the project's support
 * file (plugin.js's withSelfheal does it; or import this file there). It
 * wraps cy.get (Cypress.Commands.overwriteQuery):
 *
 *   - its selector matches: the engine is told the step passed (it learns
 *     the element) before the query yields - once per cy.get
 *   - it matches nothing until the query would time out (Cypress has waited
 *     its own timeout): the engine is asked for a heal. Healed: the query
 *     yields the healed selector's elements, Cypress's log says so. Not
 *     healed: the query fails now, the failure classified and recorded.
 *   - an alias (@name), a query followed by an assertion that may expect no
 *     element (should("not.exist"), "not.be.visible", "be.hidden",
 *     "have.length"): as written
 *
 * While the engine works, the query is held: Cypress's retry of it is not
 * let time out (cy.retry). The engine's questions about the page (count,
 * evaluate a scan script, act ...) are answered here on the application's
 * window; the requests go to the plugin's address (plugin.js), one at a
 * time. Each test ends in the engine in an afterEach. Without the plugin,
 * or with any selfheal error: cy.get runs as written.
 */

(function () {
  "use strict";

  const TAG = "[selfheal]";
  const BUSY_STEP_MS = 1000;            // how much longer a held query may retry each time it is retried
  const HOLD_MAX_MS = 300000;           // a query is never held longer
  const ABSENCE = /^(?:not\.|be\.hidden$|have\.length$)/;
  const ACTIONS = ["click", "dblclick", "rightclick", "type", "clear", "check", "uncheck", "select", "selectFile",
    "trigger", "focus", "blur", "scrollIntoView", "submit", "invoke", "its"];

  const url = address();
  if (!url) return;

  const queries = new WeakMap();        // a cy.get command -> its state
  const warned = new Set();
  let chain = Promise.resolve();        // one request at a time
  let touched = null;                   // the test that asked the engine something (its key)
  const healedBefore = new Set();       // selectors healed earlier in the spec: asked again at once, not after a wait

  function address() {
    try {
      if (typeof Cypress.expose === "function" && Cypress.expose("selfheal")) return Cypress.expose("selfheal");
    } catch (error) { /* none */ }
    try {
      return Cypress.env("selfheal") || null;          // before Cypress 16
    } catch (error) {
      return null;
    }
  }

  function warnOnce(key, message) {
    if (warned.has(key)) return;
    warned.add(key);
    try {
      Cypress.log({ name: "selfheal", message });
    } catch (error) { /* no command to log under */ }
    console.warn(`${TAG} ${message}`);
  }

  // ============================================================
  // Requests to the plugin
  // ============================================================

  async function post(body) {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "text/plain" }, body: JSON.stringify(body) });
    return response.json();
  }

  function testOf() {
    const current = Cypress.currentTest || {};
    const title = current.titlePath || [current.title || ""];
    const retry = Cypress.currentRetry || 0;
    const suite = String((Cypress.spec && Cypress.spec.relative) || "").split("\\").join("/");
    return { key: `${suite}::${title.join(" > ")}#${retry}`, suite, title, test: `${suite} > ${title.join(" > ")}`,
             source: Cypress.spec && Cypress.spec.absolute, attempt: retry + 1 };
  }

  /** The engine's answer to a request; its questions about the page answered here meanwhile. */
  function ask(method, params) {
    const test = testOf();
    touched = test.key;
    const run = async () => {
      let answer = await post({ request: { method, params, test } });
      while (answer && answer.call !== undefined) {
        let reply;
        try {
          reply = { reply: answer.call, result: await pageCall(answer.op, answer.params || {}) };
          JSON.stringify(reply);
        } catch (error) {
          reply = { reply: answer.call, error: String((error && error.message) || error).slice(0, 500) };
        }
        answer = await post({ reply });
      }
      if (!answer || answer.error) throw new Error((answer && answer.error) || "no answer");
      return answer.result;
    };
    const result = chain.then(run, run);
    chain = result.catch(() => {});
    return result;
  }

  // ============================================================
  // The page, as the engine asks it (selfheal/page.py: an adapter's calls)
  // ============================================================

  // Compiled in the page's own realm, once per document: the window of the application's frame stays the same
  // object from page to page, a function compiled on an earlier page would run on that page's globals.
  const compiled = new WeakMap();
  function compile(win, script) {
    const doc = cy.state("document");
    if (!compiled.has(doc)) compiled.set(doc, new Map());
    const known = compiled.get(doc);
    if (!known.has(script)) known.set(script, win.eval(`(${script})`));
    return known.get(script);
  }

  function find(selector) {
    return Cypress.$(selector, cy.state("document"));
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  async function until(check, ms) {
    const deadline = Date.now() + ms;
    for (;;) {
      try {
        if (check()) return true;
      } catch (error) { /* the page is changing: asked again */ }
      if (Date.now() >= deadline) return false;
      await sleep(50);
    }
  }

  function setValue(win, element, value) {
    const proto = element.tagName === "TEXTAREA" ? win.HTMLTextAreaElement.prototype :
      element.tagName === "SELECT" ? win.HTMLSelectElement.prototype : win.HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, "value");
    if (setter && setter.set) setter.set.call(element, value);           // as a person types (React sees it)
    else element.value = value;
    element.dispatchEvent(new win.Event("input", { bubbles: true }));
    element.dispatchEvent(new win.Event("change", { bubbles: true }));
  }

  function act(step) {
    const win = cy.state("window");
    const element = find(step.selector)[0];
    if (!element) return `no element matches ${step.selector}`;
    const action = step.action;
    if (action === "click") element.click();
    else if (action === "fill" || action === "select") setValue(win, element, step.value || "");
    else if (action === "press") {
      const key = step.key || "Enter";
      for (const type of ["keydown", "keyup"]) element.dispatchEvent(new win.KeyboardEvent(type, { key, bubbles: true }));
      if (key === "Enter" && element.form && element.form.requestSubmit) element.form.requestSubmit();
    } else if (action === "check" || action === "uncheck") {
      if (element.checked !== (action === "check")) element.click();
    } else if (action === "hover") {
      for (const type of ["mouseover", "mouseenter"]) element.dispatchEvent(new win.MouseEvent(type, { bubbles: true }));
    } else return `no action ${action}`;
    return true;
  }

  async function pageCall(op, params) {
    const win = cy.state("window");
    if (op === "count") return find(params.selector).length;
    if (op === "wait") return until(() => find(params.selector).length > 0, params.ms || 0);
    if (op === "evaluate") {
      const fn = compile(win, params.script);
      let result;
      if (params.selector) {
        const element = find(params.selector)[0];
        if (!element) throw new Error(`no element matches ${params.selector}`);
        result = await fn(element, params.arg);
      } else {
        result = await fn(params.arg);
      }
      return result === undefined ? null : JSON.parse(JSON.stringify(result));
    }
    if (op === "screenshot") return false;                // Cypress takes its own (screenshotOnRunFailure)
    if (op === "settle") return until(() => cy.state("document").readyState === "complete", params.ms || 0);
    if (op === "act") return act(params.step || {});
    if (op === "errors") return pageErrors.slice();
    if (op === "pages") return 1;
    if (op === "in_frame") {
      for (const frame of Array.from(cy.state("document").querySelectorAll("iframe")).slice(0, 10)) {
        try {
          if (Cypress.$(params.selector, frame.contentDocument).length) {
            return frame.getAttribute("name") || frame.getAttribute("src") || "an iframe";
          }
        } catch (error) { /* another origin's frame */ }
      }
      return null;
    }
    throw new Error(`no page call ${op}`);
  }

  /** The page's script errors and console errors, kept for the engine's facts (classify.py); each page its own. */
  const pageErrors = [];
  Cypress.on("window:before:load", (win) => {
    pageErrors.length = 0;
    const keep = (text) => {
      pageErrors.push(String(text).replace(/\s+/g, " ").slice(0, 300));
      if (pageErrors.length > 20) pageErrors.splice(0, pageErrors.length - 20);
    };
    try {
      win.addEventListener("error", (event) => keep(`${(event.error && event.error.name) || "Error"}: ${event.message}`));
      const error = win.console.error;
      win.console.error = function (...args) {
        keep(`console: ${args.map(String).join(" ")}`);
        return error.apply(this, args);
      };
    } catch (error) { /* a window that cannot be watched: no facts from it */ }
  });

  // ============================================================
  // cy.get
  // ============================================================

  /** What follows the query in its chain: {method, assertion, absence} (the commands Cypress has queued). */
  function stepOf(command) {
    const all = (cy.queue && typeof cy.queue.get === "function" && cy.queue.get()) || [];
    const assertions = [];
    let action = null;
    for (const next of all.slice(all.indexOf(command) + 1)) {
      if (next.get("chainerId") !== command.get("chainerId")) break;
      if (next.is("utility")) continue;
      if (next.is("assertion")) {
        assertions.push((next.get("args") || [])[0]);
        continue;
      }
      action = next.get("name");
      break;
    }
    const named = assertions.filter((chainer) => typeof chainer === "string");
    const method = ACTIONS.includes(action) ? action : named.length ? "expect" : "get";
    return { method, assertion: method === "expect" ? named[0] : null,
             absence: named.some((chainer) => ABSENCE.test(chainer)) };
  }

  /**
   * Where the cy.get is written, from Cypress's stack of the call: {functions: the spec's functions it was called
   * through, closest first; source, line: the first frame in the project's code}. The stack is of the bundled spec:
   * mapped to the project's files by Cypress's own source maps (Cypress.stackUtils) where it has them, else only
   * the functions are read (the source is the spec's file).
   */
  function whereOf(stack) {
    const own = /^(?:Context|Object|Function|Generator|Suite|Test|Hook|Runnable)\.|^eval$|^<anonymous>$/;
    const theirs = /__cypress[\\/]runner|cypress_runner|[\\/]selfheal[\\/]|node_modules|^cypress:/;
    let frames = null;
    try {
      const root = Cypress.config("projectRoot");
      frames = Cypress.stackUtils.getSourceStack(String(stack || ""), root).parsed
        .filter((frame) => frame && frame.fileUrl)
        .map((frame) => ({ name: frame.function, file: frame.absoluteFile || frame.originalFile || frame.fileUrl,
                           line: frame.absoluteFile ? frame.line : null }));
    } catch (error) {
      frames = null;
    }
    if (!frames) {
      frames = [];
      for (const line of String(stack || "").split("\n")) {
        const match = /^\s*at (?:async )?(.+?) \((.*)\)$/.exec(line);
        if (match) frames.push({ name: match[1], file: match[2], line: null });
      }
    }
    const found = { functions: [], source: null, line: null };
    for (const frame of frames) {
      if (!frame.file || theirs.test(frame.file)) continue;
      if (!found.source && frame.line) Object.assign(found, { source: frame.file, line: frame.line });
      const name = String(frame.name || "").replace(/^(?:new |Proxy\.|async )/, "");
      if (name && !own.test(name)) found.functions.push(name);
    }
    return found;
  }

  function notFound(q) {
    const error = new Error(`Timed out retrying after ${q.timeoutMs}ms: Expected to find element: \`${q.selector}\`, ` +
      "but never found it. (selfheal found no element like it)");
    error.name = "AssertionError";
    error.retry = false;              // Cypress fails the query now
    return error;
  }

  /** The engine asked once for the query: a heal when nothing matched, else what it learns of the element. */
  async function check(q) {
    q.phase = "asking";
    q.busy = true;
    let phase = "done";
    try {
      const decided = await ask("before", {
        page: 1, method: q.step.method, selector: q.selector, state: null, assertion: q.step.assertion,
        negated: false, timeout_s: 0, functions: q.where.functions,
        source: q.where.source || (Cypress.spec && Cypress.spec.absolute) || null, line: q.where.line, gherkin: null,
      });
      if (decided && decided.token) {
        if (decided.note) Cypress.log({ name: "selfheal", message: decided.note });
        let passed = true;
        let message = "";
        if (decided.used && decided.used !== q.selector) {
          q.used = decided.used;
          q.until = Date.now() + q.timeoutMs;          // the healed selector's elements get the query's own wait
          phase = "healed";
          healedBefore.add(q.selector);
          const log = q.command.get("_log");
          if (log) log.set({ message: `${q.used} (selfheal: was ${q.selector})` });
        } else if (decided.fail_fast_ms) {
          q.error = notFound(q);
          passed = false;
          message = q.error.message;
          phase = "failed";
        }
        const after = await ask("after", { token: decided.token, passed, message });
        if (after && after.note) Cypress.log({ name: "selfheal", message: after.note });
      }
    } catch (error) {
      warnOnce("before", `${error.message}: cy.get runs as written`);
      phase = "done";
    } finally {
      q.phase = phase;
      q.busy = false;
    }
  }

  function holding(q) {
    const error = new Error(`selfheal is checking \`${q.selector}\``);
    error.name = "AssertionError";
    return error;
  }

  function run(q, subject) {
    if (q.phase === "healed") {
      if (!q.healed) q.healed = q.original.call(q.command, q.used, { ...q.options, _log: q.command.get("_log") });
      return q.healed(subject);
    }
    if (q.phase === "failed") throw q.error;
    const $el = q.inner(subject);
    if (q.phase === "done" || q.step.absence) return $el;
    if (q.started === null) q.started = Date.now();
    q.missing = !$el.length;
    // Found: the engine learns it before the query yields. Healed before: the engine's heal is used at once.
    if (q.phase === "new" && ($el.length || healedBefore.has(q.selector))) check(q);
    if (q.busy) throw holding(q);
    return $el;
  }

  Cypress.Commands.overwriteQuery("get", function (original, selector, options) {
    const inner = original.call(this, selector, options);
    if (typeof selector !== "string" || selector.startsWith("@")) return inner;
    try {
      const stack = this.get("userInvocationStack");
      const q = {
        selector, options: options || {}, command: this, inner, original, phase: "new", busy: false, started: null,
        missing: false, until: null, step: stepOf(this), where: whereOf(stack),
        timeoutMs: (options && options.timeout) != null ? options.timeout : Cypress.config("defaultCommandTimeout"),
      };
      queries.set(this, q);
      return (subject) => run(q, subject);
    } catch (error) {
      warnOnce("wrap", `cy.get: ${error.message}`);
      return inner;
    }
  });

  // Cypress's retry of a held query is not let time out; a query about to time out with nothing found is healed.
  function watchRetry() {
    const retry = cy.retry;
    if (typeof retry !== "function" || retry.__selfheal__) return;
    const wrapped = function (fn, options, log) {
      try {
        const q = queries.get(cy.state("current"));
        if (q && options && options._runnableTimeout != null) {
          const started = options._start ? Number(options._start) : q.started || Date.now();
          const interval = options.interval != null ? options.interval : options._interval || 16;
          const total = Date.now() - started;
          if (q.phase === "new" && q.missing && total + interval * 2 >= options._runnableTimeout) check(q);
          if (q.busy && total < HOLD_MAX_MS) {
            options._runnableTimeout = Math.max(options._runnableTimeout, total + interval + BUSY_STEP_MS);
          }
          if (q.until) options._runnableTimeout = Math.max(options._runnableTimeout, q.until - started);
        }
      } catch (error) { /* never in Cypress's way */ }
      return retry.call(this, fn, options, log);
    };
    wrapped.__selfheal__ = true;
    cy.retry = wrapped;
  }
  watchRetry();
  beforeEach(watchRetry);

  // Each test ended in the engine: whether it failed, while its page is still there (facts for its failure).
  afterEach(function () {
    const test = this.currentTest;
    if (!test || touched !== testOf().key) return null;
    touched = null;
    const failed = test.state === "failed";
    return ask("end_test", { failed, message: failed && test.err ? String(test.err.message || "").slice(0, 2000) : "" })
      .catch(() => null);
  });
})();
