/*
 * selfheal's Playwright Test reporter, in the runner's own process: the run's
 * report, as the Robot listener writes it at the end of a run. Before the
 * tests, an earlier run's records are moved to the output folder's history
 * (each run's report is its own); after them, the report is written from
 * what every worker recorded (register.js), and where it is is printed.
 *
 *   npx playwright test --reporter=list,<selfheal>/adapters/playwright/js/reporter.js
 *   (or in playwright.config: reporter: [["list"], ["<selfheal>/adapters/playwright/js/reporter.js"]])
 *
 * Environment: SELFHEAL_ENGINE or SELFHEAL_PYTHON, SELFHEAL_OUTPUT, SELFHEAL_CONFIG (as register.js).
 */

"use strict";

const childProcess = require("child_process");
const path = require("path");

function selfheal(args) {
  const [command, full] = require("./engine.js").engineCommand(args);
  const run = childProcess.spawnSync(command, full, {
    encoding: "utf-8", env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" }, windowsHide: true,
  });
  if (run.error) return { ok: false, text: run.error.message };
  return { ok: run.status === 0, text: `${run.stdout || ""}${run.stderr || ""}`.trim() };
}

class SelfhealReporter {
  constructor(options) {
    this.output = path.resolve((options && options.output) || process.env.SELFHEAL_OUTPUT || "selfheal-output");
  }

  printsToStdio() {
    return false;
  }

  onBegin() {
    const moved = selfheal(["archive", this.output]);
    if (!moved.ok) process.stderr.write(`[selfheal] the earlier run's records could not be moved: ${moved.text}\n`);
  }

  async onEnd() {
    const written = selfheal(["report", this.output]);
    if (written.ok && /report/i.test(written.text)) {
      process.stdout.write(`[selfheal] report: ${written.text.split(/\r?\n/).pop()}\n`);
    } else if (!written.ok && !/No such file|no records/i.test(written.text)) {
      process.stderr.write(`[selfheal] the report could not be written: ${written.text.slice(-500)}\n`);
    }
  }
}

module.exports = SelfhealReporter;
