// Scenarios (Automation Scenario Builder), split into modules under ./e2e/ (ARC-62): shared.js (addresses, frameworks,
// the words of a step), scenarios.js (the list and the editor), runs.js (a run in progress, the runs table) and
// pages.js (runs, duplicates, help, fields, frameworks). This file keeps the names the rest of the portal imports.
export { standalone, links, withProject, isSecretColumn, columnLabel, fromText } from "./e2e/shared.js";
export { scenarios } from "./e2e/scenarios.js";
export { followRun, stopJob } from "./e2e/runs.js";
export { runsPage, duplicatesPage, helpPage, fieldsPage, myFrameworksPage } from "./e2e/pages.js";
