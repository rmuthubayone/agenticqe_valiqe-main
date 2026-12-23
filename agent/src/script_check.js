// The syntax check of TypeScript and JavaScript scripts a publish wrote, without running them (script_check.py, by
// the framework map's "syntax" command): each file is parsed by Node's own TypeScript reader. Prints
// "<file>\t<what is wrong>" for each file that does not parse; exit 0 when all parse, 1 when one does not, 3 when this
// Node cannot read TypeScript (the publish says the check was not run).
"use strict";
const fs = require("node:fs");
const { stripTypeScriptTypes } = require("node:module");

if (typeof stripTypeScriptTypes !== "function") {
  process.stderr.write("this Node cannot read TypeScript (Node 22.13 or later can)\n");
  process.exit(3);
}
process.removeAllListeners("warning");
let bad = 0;
for (const file of process.argv.slice(2)) {
  try {
    stripTypeScriptTypes(fs.readFileSync(file, "utf8"), { mode: "transform" });
  } catch (error) {
    bad = 1;
    process.stdout.write(file + "\t" + String(error && error.message || error).split("\n")[0] + "\n");
  }
}
process.exit(bad);
