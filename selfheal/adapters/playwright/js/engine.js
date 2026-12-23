/*
 * How the JavaScript side starts selfheal's engine (SH-22): a packaged engine needs no Python on the machine.
 *
 *   SELFHEAL_ENGINE          a packaged engine (selfheal-engine[.exe], built by scripts/build_engine.py)
 *   <this folder>/engine/    one shipped beside these files (the npm package's)
 *   SELFHEAL_PYTHON          else the Python with selfheal installed (default: python): python -m selfheal
 */

"use strict";

const fs = require("fs");
const path = require("path");

const NAME = process.platform === "win32" ? "selfheal-engine.exe" : "selfheal-engine";

/** [command, args] that runs `selfheal <args>`. */
function engineCommand(args) {
  const given = process.env.SELFHEAL_ENGINE;
  if (given) return [given, args];
  const shipped = path.join(__dirname, "engine", NAME);
  if (fs.existsSync(shipped)) return [shipped, args];
  return [process.env.SELFHEAL_PYTHON || "python", ["-m", "selfheal", ...args]];
}

/** Why selfheal cannot start its engine here (a plain sentence), or null when it can: a named engine that is
 * not there, or no shipped engine and no Python with selfheal installed. */
function engineProblem() {
  const given = process.env.SELFHEAL_ENGINE;
  if (given) return fs.existsSync(given) ? null : `SELFHEAL_ENGINE points at ${given}, which is not there`;
  if (fs.existsSync(path.join(__dirname, "engine", NAME))) return null;
  const python = process.env.SELFHEAL_PYTHON || "python";
  const probe = require("child_process").spawnSync(python, ["-c", "import selfheal"], { stdio: "ignore", timeout: 15000 });
  return probe.status === 0 ? null : `no engine was found (no packaged engine, and ${python} has no selfheal)`;
}

module.exports = { engineCommand, engineProblem };
