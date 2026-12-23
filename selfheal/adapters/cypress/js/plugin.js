/*
 * selfheal for Cypress, in Cypress's Node process: one engine for the run
 * (python -m selfheal serve-cypress, or the packaged engine - spoken to over
 * its stdin / stdout as the Playwright adapter's: ../../playwright/remote.py)
 * and a small HTTP server on 127.0.0.1 that the browser side (support.js)
 * sends its requests to. While the engine answers one it asks the page
 * (count, evaluate, act ...): each question is the answer to the browser's
 * pending request, and the browser's reply comes back as its next request.
 *
 * One step in cypress.config.js:
 *
 *   const { withSelfheal } = require("<selfheal>/adapters/cypress/js/plugin.js");
 *   module.exports = withSelfheal(defineConfig({ e2e: { ... } }));
 *
 * withSelfheal keeps the project's own setupNodeEvents (its before:run,
 * after:spec and after:run handlers run too) and support file, and adds
 * selfheal's support file after it. By hand instead: setupNodeEvents(on,
 * config) { return setupSelfheal(on, config); } and import
 * "<selfheal>/adapters/cypress/js/support.js" in the support file.
 *
 * The run: the earlier run's records archived when the engine opens; each
 * test started and ended in the engine (its result from the browser, or
 * from Cypress's after:spec when the browser could not say); after:run
 * closes the engine and writes the report (selfheal report). A mode of off,
 * or an engine that cannot start: no address for the browser, cy.get runs
 * as written.
 *
 * Environment (as the Playwright adapter's register.js):
 *   SELFHEAL_ENGINE     a packaged engine (no Python needed); else SELFHEAL_PYTHON (default: python)
 *   SELFHEAL_OUTPUT     the run's records and report (default: selfheal-output in the project)
 *   SELFHEAL_CONFIG     selfheal's settings (default: selfheal.json there)
 *   SELFHEAL_MODE       off, learn, report or heal
 *   SELFHEAL_DEBUG=1    the pipe's messages on stderr (a file's path: appended there)
 */

"use strict";

const childProcess = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const http = require("http");
const os = require("os");
const path = require("path");
const readline = require("readline");

const { engineCommand } = require("../../playwright/js/engine.js");

const TAG = "[selfheal]";
const CALL_WAIT_MS = 180000;          // a page call the browser never answers (it moved on) is given up after this
const EVENTS = ["before:run", "before:spec", "after:spec", "after:run"];      // one handler each in Cypress: shared
const SUPPORT = path.join(__dirname, "support.js");
const DEFAULT_SUPPORT = ["e2e.js", "e2e.jsx", "e2e.ts", "e2e.tsx"].map((name) => path.join("cypress", "support", name));

function debug(message) {
  const where = process.env.SELFHEAL_DEBUG;
  if (!where) return;
  const line = `${TAG} ${message}\n`;
  if (where === "1") process.stderr.write(line);
  else fs.appendFileSync(where, line);
}

function env() {
  return { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" };
}

// ============================================================
// The pipe to the engine
// ============================================================

class Engine {
  constructor() {
    const [command, args] = engineCommand(["serve-cypress"]);
    this.child = childProcess.spawn(command, args, { stdio: ["pipe", "pipe", "inherit"], env: env(), windowsHide: true });
    this.next = 1;
    this.current = null;                // the request the engine is answering: {id, inbox, wake}
    this.queue = Promise.resolve();     // one request at a time
    this.dead = null;
    this.child.on("error", (error) => this.fail(error));
    this.child.on("exit", (code) => this.fail(new Error(`selfheal's engine ended (exit ${code})`)));
    readline.createInterface({ input: this.child.stdout }).on("line", (line) => this.received(line));
  }

  fail(error) {
    this.dead = this.dead || error;
    if (this.current) this.deliver({ error: this.dead.message });
  }

  write(message) {
    debug(`-> ${JSON.stringify(message).slice(0, 300)}`);
    if (!this.dead) this.child.stdin.write(JSON.stringify(message) + "\n");
  }

  received(line) {
    debug(`<- ${line.slice(0, 300)}`);
    let message;
    try {
      message = JSON.parse(line);
    } catch (error) {
      return;
    }
    if (message.call !== undefined || (this.current && message.id === this.current.id)) this.deliver(message);
  }

  deliver(message) {
    const current = this.current;
    if (!current) return;
    current.inbox.push(message);
    if (current.wake) current.wake();
  }

  take(current) {
    if (current.inbox.length) return Promise.resolve(current.inbox.shift());
    return new Promise((resolve) => {
      current.wake = () => {
        current.wake = null;
        resolve(current.inbox.shift());
      };
    });
  }

  /**
   * The engine's answer to one request. pageCall(call) answers each question it asks about the page meanwhile
   * ({op, params} -> result); none: each is answered "no page" (a request of the plugin's own, the browser gone).
   */
  request(method, params, pageCall) {
    const job = async () => {
      if (this.dead) throw this.dead;
      const current = { id: this.next++, inbox: [], wake: null };
      this.current = current;
      this.write({ id: current.id, method, params });
      try {
        for (;;) {
          const message = await this.take(current);
          if (message.call === undefined) {
            if (message.error) throw new Error(message.error);
            return message.result;
          }
          let reply;
          try {
            if (!pageCall) throw new Error("no page to ask now");
            reply = { reply: message.call, result: await pageCall(message) };
          } catch (error) {
            reply = { reply: message.call, error: String((error && error.message) || error).slice(0, 500) };
          }
          this.write(reply);
        }
      } finally {
        this.current = null;
      }
    };
    const run = this.queue.then(job, job);
    this.queue = run.catch(() => {});
    return run;
  }

  close() {
    try {
      this.child.stdin.end();
    } catch (error) { /* gone */ }
  }
}

// ============================================================
// The browser's side: its requests over HTTP
// ============================================================

/** The browser's request now being answered: the engine's questions go out as answers to its HTTP calls. */
class Exchange {
  constructor(response) {
    this.response = response;          // the browser's HTTP call waiting for what comes next
    this.waiting = null;               // {resolve, reject, timer} of the question the browser is answering
    this.ended = false;
  }

  send(message) {
    const response = this.response;
    this.response = null;
    if (response) respond(response, message);
  }

  /** A question about the page: sent to the browser, its reply awaited. */
  ask(message) {
    this.send({ call: message.call, op: message.op, params: message.params || {} });
    return new Promise((resolve, reject) => {
      const ms = CALL_WAIT_MS + Number((message.params || {}).ms || 0);
      const timer = setTimeout(() => this.drop("the browser did not answer"), ms);
      this.waiting = { resolve, reject, timer };
    });
  }

  replied(reply, response) {
    this.response = response;
    const waiting = this.waiting;
    this.waiting = null;
    if (!waiting) return this.send({ error: "nothing was asked" });
    clearTimeout(waiting.timer);
    if (reply.error) waiting.reject(new Error(reply.error));
    else waiting.resolve(reply.result === undefined ? null : reply.result);
  }

  /** The browser moved on (a new request, no answer): the question is answered with an error. */
  drop(why) {
    this.ended = true;
    const waiting = this.waiting;
    this.waiting = null;
    if (waiting) {
      clearTimeout(waiting.timer);
      waiting.reject(new Error(why));
    }
    if (this.response) this.send({ error: why });
  }
}

function respond(response, message) {
  const body = JSON.stringify(message === undefined ? null : message);
  response.writeHead(200, {
    "Content-Type": "application/json; charset=utf-8", "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store",
  });
  response.end(body);
}

function readBody(request) {
  return new Promise((resolve, reject) => {
    const parts = [];
    request.on("data", (part) => parts.push(part));
    request.on("end", () => resolve(Buffer.concat(parts).toString("utf-8")));
    request.on("error", reject);
  });
}

// ============================================================
// The run
// ============================================================

class Run {
  constructor(config) {
    this.root = config.projectRoot || process.cwd();
    this.output = path.resolve(this.root, process.env.SELFHEAL_OUTPUT || "selfheal-output");
    this.engine = null;
    this.mode = null;
    this.test = null;                  // the test started in the engine: {key, title}
    this.exchange = null;
    this.server = null;
    this.url = null;
    this.closed = false;
  }

  async open() {
    try {
      this.engine = new Engine();
      const opened = await this.engine.request("open", {
        output_dir: this.output, root: this.root, mode: process.env.SELFHEAL_MODE || null,
      });
      this.mode = opened.mode;
    } catch (error) {
      process.stderr.write(`${TAG} the engine could not start (${error.message}): tests run as written. ` +
        "Set SELFHEAL_ENGINE to a packaged engine, or SELFHEAL_PYTHON to the Python with selfheal.\n");
      this.mode = "off";
    }
    if (this.mode === "off") {
      if (this.engine) this.engine.close();
      this.engine = null;
      return null;
    }
    const token = crypto.randomBytes(12).toString("hex");
    this.server = http.createServer((request, response) => this.handle(request, response, token));
    await new Promise((resolve, reject) => {
      this.server.once("error", reject);
      this.server.listen(0, "127.0.0.1", resolve);
    });
    this.server.unref();
    this.url = `http://127.0.0.1:${this.server.address().port}/${token}`;
    debug(`listening at ${this.url}`);
    return this.url;
  }

  async handle(request, response, token) {
    if (request.method === "OPTIONS") {
      response.writeHead(204, { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "POST",
                                "Access-Control-Allow-Headers": "Content-Type" });
      return response.end();
    }
    if (request.method !== "POST" || request.url !== `/${token}`) {
      response.writeHead(404);
      return response.end();
    }
    let message;
    try {
      message = JSON.parse(await readBody(request));
    } catch (error) {
      return respond(response, { error: "not JSON" });
    }
    if (message.reply && this.exchange && !this.exchange.ended) return this.exchange.replied(message.reply, response);
    if (message.reply) return respond(response, { error: "nothing was asked" });
    if (!message.request) return respond(response, { error: "no request" });
    if (this.exchange && !this.exchange.ended) this.exchange.drop("the browser moved on");
    const exchange = new Exchange(response);
    this.exchange = exchange;
    try {
      const result = await this.browserRequest(message.request, exchange);
      exchange.send({ result: result === undefined ? null : result });
    } catch (error) {
      exchange.send({ error: String((error && error.message) || error) });
    } finally {
      exchange.ended = true;
      if (this.exchange === exchange) this.exchange = null;
    }
  }

  /** A request from the browser: its test started first (the one before it ended), the engine's questions sent back. */
  async browserRequest(request, exchange) {
    if (!this.engine || this.closed) return null;
    const pageCall = (call) => (exchange.ended ? Promise.reject(new Error("the browser moved on")) : exchange.ask(call));
    const test = request.test || {};
    if (request.method === "end_test") {
      if (!this.test || this.test.key !== test.key) return null;
      this.test = null;
      return this.engine.request("end_test", request.params || {}, pageCall);
    }
    if (request.method !== "before" && request.method !== "after") throw new Error(`no request ${request.method}`);
    if (request.method === "before" && test.key && (!this.test || this.test.key !== test.key)) {
      await this.endTest(false, "");
      await this.engine.request("start_test", { suite: test.suite, test: test.test, source: test.source,
                                                attempt: test.attempt || 1 });
      this.test = { key: test.key, title: test.title || [] };
    }
    return this.engine.request(request.method, request.params || {}, pageCall);
  }

  async endTest(failed, message) {
    if (!this.test || !this.engine) return;
    this.test = null;
    try {
      await this.engine.request("end_test", { failed: !!failed, message: String(message || "").slice(0, 2000) });
    } catch (error) { /* the engine is gone: nothing to record */ }
  }

  /** after:spec - a test the browser could not end (its spec closed first): its result from Cypress's. */
  async afterSpec(results) {
    this.dropBrowser("the spec ended");
    if (!this.test) return;
    const wanted = this.test.title.join(" > ");
    const found = ((results && results.tests) || []).find((test) => (test.title || []).join(" > ") === wanted);
    const failed = !!found && found.state === "failed";
    await this.endTest(failed, failed ? found.displayError || "" : "");
  }

  /** A question the browser can no longer answer (its spec ended) answered with an error: the engine goes on. */
  dropBrowser(why) {
    if (this.exchange && !this.exchange.ended) this.exchange.drop(why);
  }

  /** after:run - the engine closed and the run's report written. */
  async close() {
    if (this.closed) return;
    this.closed = true;
    this.dropBrowser("the run ended");
    if (this.engine) {
      await this.endTest(false, "");
      try {
        await this.engine.request("close", { write_report: false });
      } catch (error) { /* gone */ }
      this.engine.close();
      await new Promise((resolve) => {
        if (this.engine.child.exitCode !== null) return resolve();
        this.engine.child.once("exit", resolve);
        setTimeout(resolve, 30000).unref();
      });
      this.engine = null;
      report(this.output);
    }
    if (this.server) this.server.close();
  }
}

function report(output) {
  const [command, args] = engineCommand(["report", output]);
  const run = childProcess.spawnSync(command, args, { encoding: "utf-8", env: env(), windowsHide: true });
  const text = `${run.stdout || ""}${run.stderr || ""}`.trim();
  if (run.error) process.stderr.write(`${TAG} the report could not be written: ${run.error.message}\n`);
  else if (run.status === 0 && /report/i.test(text)) process.stdout.write(`${TAG} report: ${text.split(/\r?\n/).pop()}\n`);
  else if (run.status !== 0 && !/No such file|no records/i.test(text)) {
    process.stderr.write(`${TAG} the report could not be written: ${text.slice(-500)}\n`);
  }
}

// ============================================================
// Plugging in
// ============================================================

/** Where the browser side finds the run: Cypress.expose (Cypress 15.10 and later) or Cypress.env (earlier). */
function tellBrowser(config, url) {
  const major = parseInt(String(config.version || "0"), 10);
  if (config.expose !== undefined || major >= 16) config.expose = { ...(config.expose || {}), selfheal: url };
  if (major < 16) config.env = { ...(config.env || {}), selfheal: url };
  return config;
}

/**
 * setupNodeEvents's part: the engine opened, the browser told where it is, the run's events handled.
 * handlers: the project's own handlers of the same events (withSelfheal), called first.
 */
async function setupSelfheal(on, config, handlers) {
  const run = new Run(config);
  const url = await run.open();
  handlers = handlers || {};
  const theirs = async (event, args) => {
    let result;
    for (const handler of handlers[event] || []) result = await handler(...args);
    return result;
  };
  on("before:run", (...args) => theirs("before:run", args));
  on("before:spec", (...args) => theirs("before:spec", args));
  on("after:spec", async (...args) => {
    await run.afterSpec(args[1]);
    return theirs("after:spec", args);
  });
  on("after:run", async (...args) => {
    await run.close();
    return theirs("after:run", args);
  });
  process.once("exit", () => run.engine && run.engine.close());
  return url ? tellBrowser(config, url) : config;
}

/** The support file Cypress loads: the project's own, then selfheal's (a file written for it), or selfheal's alone. */
function supportFile(own, root) {
  if (own === false) return SUPPORT;
  let theirs = null;
  if (typeof own === "string" && !/[{*]/.test(own)) theirs = path.resolve(root, own);
  else theirs = DEFAULT_SUPPORT.map((name) => path.join(root, name)).find((file) => fs.existsSync(file)) || null;
  if (!theirs || !fs.existsSync(theirs)) return SUPPORT;
  const folder = path.join(os.tmpdir(), "selfheal-cypress", crypto.createHash("sha1").update(root).digest("hex").slice(0, 12));
  fs.mkdirSync(folder, { recursive: true });
  const file = path.join(folder, "e2e.js");
  const slash = (name) => JSON.stringify(name.split(path.sep).join("/"));
  fs.writeFileSync(file, "// Written by selfheal (withSelfheal): the project's support file, then selfheal's.\n" +
    `import ${slash(theirs)};\nimport ${slash(SUPPORT)};\n`, "utf-8");
  return file;
}

/**
 * The project's Cypress config with selfheal plugged in (its e2e testing type): its setupNodeEvents kept - the
 * events Cypress keeps one handler of (before:run, after:spec, after:run ...) call the project's and selfheal's -
 * and its support file loaded before selfheal's.
 */
function withSelfheal(config) {
  config = config || {};
  const e2e = config.e2e = { ...(config.e2e || {}) };
  const root = process.cwd();
  const own = e2e.setupNodeEvents;
  e2e.supportFile = supportFile(e2e.supportFile !== undefined ? e2e.supportFile : config.supportFile, root);
  e2e.setupNodeEvents = async (on, cypressConfig) => {
    const handlers = {};
    const shared = (event, handler) => {
      if (EVENTS.includes(event)) (handlers[event] = handlers[event] || []).push(handler);
      else on(event, handler);
    };
    const changed = own ? await own(shared, cypressConfig) : null;
    return setupSelfheal(on, changed || cypressConfig, handlers);
  };
  return config;
}

module.exports = { withSelfheal, setupSelfheal, supportFile };
