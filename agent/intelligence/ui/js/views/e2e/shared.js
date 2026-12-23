// Scenario Builder screens: what they share (the builder's addresses, the frameworks known, the words of a step).

import { api, esc, can, confirmDialog, dialog, $ } from "../../ui.js";
import { editor, scenarios } from "./scenarios.js";

export const enc = encodeURIComponent;

// Export, Copy and Delete of a scenario (its list's row, its page): for those who keep scenarios - not a persona's
// user (they run their applications' scenarios) nor a role that may not change scenarios (Executor: runs only)
export const managesScenarios = (persona) => !persona && can("asb.scenario");
// ... and, of those, the ones whose role may also take a scenario out, copy it or delete it (asb.manage): the three
// buttons are not drawn at all for a role without it
export const movesScenarios = (persona) => managesScenarios(persona) && can("asb.manage");

// Where the builder's screens are: inside full VALIQE's menus (#/asb/...) or on the Scenario Builder edition's page
// (e2e/page, standalone()). The API is the same in both editions (/api/e2e, ARC-26).
export const API = "/api/e2e";
export let ALONE = false;          // the Scenario Builder edition: VALIQE's other screens (Platform settings) are not there
export const ROUTE = { scenario: "#/asb/scenario", runs: "#/asb/runs", fields: "#/asb/fields", dupscen: "#/asb/dupscen" };
export function standalone() {
  ALONE = true;
  Object.assign(ROUTE, { scenario: "#/scenarios", runs: "#/runs", fields: "#/fields", dupscen: "#/duplicates" });
}
// A live run refused because tests it runs passed before and failed on a later run (422 with detail.not_ready, the
// platform's words in the message): the person is told which and why and may start it anyway - this one run, the
// answer is never kept. The names to send as run_anyway; null when they chose not to; undefined when the error
// is no such refusal (the caller shows it as it does any other).
// The starter's own steps in a run (their persona's, set by the project's administrators): each Manual (the run
// waits at it, then asks for the data it produced and Continue) or Auto (run as an automated step). Their last choice
// comes ticked (the server remembers what a run is asked with). groups: [{scenario, by_hand: {persona, list, auto}}].
// {scenario: [step ids to run automatically]}, or null when the person closed it: nothing runs.
export function chooseHandSteps(groups) {
  return new Promise((resolve) => {
    let answered = false;
    const d = dialog(`<h3 style="margin-top:0">Manual or Auto in this run</h3>
      <p class="small">For each step, choose <b>Manual</b>: the run waits there, you do the step in the real system, then give the data it produced and press Continue;
        or <b>Auto</b>: the run does the step itself, as an automated step.</p>
      ${groups.map((g, k) => `${groups.length > 1 ? `<h4 style="margin:10px 0 4px">${esc(g.scenario)}</h4>` : ""}
        <table class="handchoice"><tbody>${g.by_hand.list.map((s, i) => {
          const auto = (g.by_hand.auto || []).includes(s.id);
          return `<tr><td title="Step ${esc(s.no)}">✋ <b>${esc(stepName(s))}</b></td>
            <td class="nowrap"><label class="check small"><input type="radio" name="hand-${k}-${i}" value="manual" ${auto ? "" : "checked"}> Manual</label>
            <label class="check small"><input type="radio" name="hand-${k}-${i}" value="auto" data-auto="${k}|${i}" ${auto ? "checked" : ""}> Auto</label></td></tr>`;
        }).join("")}</tbody></table>`).join("")}
      <div class="toolbar" style="margin-top:12px"><button class="btn primary" data-ok>▶ Run</button><button class="btn" data-close>Cancel</button></div>`,
      { wide: true, onClose: () => { if (!answered) resolve(null); } });
    d.el.querySelector("[data-ok]").addEventListener("click", () => {
      const out = {};
      groups.forEach((g, k) => {
        out[g.scenario] = g.by_hand.list.filter((s, i) => d.el.querySelector(`[data-auto="${k}|${i}"]`).checked).map((s) => s.id);
        g.by_hand.auto = out[g.scenario];         // ticked so next time on this screen too
      });
      answered = true;
      resolve(out);
      d.close();
    });
  });
}

// A step of the person's own as the screens name it: its name, else its number
export const stepName = (s) => s.title || "Step " + s.no;
// The person's own steps on the scenario's Run tab: which they do by hand and which run automatically (their last
// choice), with what Manual and Auto do
const handLine = (h) => `✋ ${h.list.map((s) => `${esc(stepName(s))}: ${(h.auto || []).includes(s.id) ? "Auto" : "Manual"}`).join(", ")}`;
export const handNoteHtml = (h) => `<b>${handLine(h)}</b>. When you press Run you choose for each: Manual (the run waits there;
  you do it in the real system, give the data it produced and press Continue on the run's page) or Auto (the run does it itself).`;

export async function askRunAnyway(e) {
  const held = e && e.detail && Array.isArray(e.detail.not_ready) ? e.detail.not_ready : null;
  if (!held || !held.length) return undefined;
  const ok = await confirmDialog(`${e.message} Start it anyway? This confirms this one run only.`, "Run anyway", { cancelLabel: "Do not run" });
  return ok ? held.map((t) => t.test) : null;
}

// the API and the screens' addresses, for the builder's other views (the dashboard)
export const links = () => ({ api: API, ...ROUTE });

// A screen of the builder, or how to set the scenario project when there is none (setting scenario.project).
export async function withProject(page, show) {
  try { return await show(); }
  catch (e) {
    if (e.status !== 409 || !(e.detail && e.detail.project)) throw e;
    if (e.detail.project === "frameworks") {
      // a new folder: no frameworks yet (BUG-46) - the first thing to do, and who does it
      page.innerHTML = `<h1>Scenarios</h1>
        <p class="sub">End-to-end scenarios built from the tests of your automation frameworks</p>
        <div class="card"><div class="empty"><b>No automation frameworks yet.</b><br>
          A scenario chains the tests of one or more automation frameworks, so the first step is to name them.
          <br>${ALONE ? (can("platform") ? '<a class="btn primary" style="margin-top:10px" href="#/frameworks">Add a framework</a>' : "Ask an administrator to add them on Frameworks.")
            : 'A platform administrator sets them in <a href="#/admin/settings">Platform settings</a> › Automation Scenario Builder.'}</div></div>`;
      return undefined;
    }
    page.innerHTML = `<h1>Scenarios</h1>
      <p class="sub">End-to-end scenarios built from the tests of several automation frameworks</p>
      <div class="card"><div class="empty">${e.detail.project === "invalid" ? esc(e.message)
        : "No scenario project yet: a folder with a <code>frameworks.json</code> naming the automation frameworks the scenarios use, and a <code>Scenarios</code> folder (<code>Test Data</code> and <code>Results</code> are made when needed)."}
        <br>${ALONE ? "Start the builder in such a folder (E2E_PROJECT)." : 'Set it in <a href="#/admin/settings">Platform settings</a> › Automation Scenario Builder › Scenario project folder, or put such a folder in the frameworks workspace.'}</div></div>`;
  }
}
export const MODE_KEY = "e2e.scenario.mode";
export const TABS = [["steps", "Steps"], ["flow", "Values between steps"], ["data", "Test data"], ["plan", "Plan preview"], ["run", "Run"],
  ["history", "Versions and links"], ["manual", "Done by hand"]];
// tabs only some people see: the steps a persona does by hand are set by the project's administrators
export const TAB_PERM = { manual: "project.manage" };
export const FLOW = "Values between steps";      // the tab's name, where other screens point to it
export const MATCH_LABEL = { identical: "Identical", "same steps": "Same steps", contains: "Holds all its steps",
  contained: "Inside it", similar: "Similar" };
export const SEP = " :: ";
export const uid = () => Math.random().toString(16).slice(2, 12);
export const draftKey = (name) => `e2e.scenario.draft.${name}`;
// agent/src/secret_values.py's rule, secret_words.json's words (a test checks they agree): whole secret words of a column name, split at
// camelCase, _ - . and spaces - "Password", "CardNumber" are secrets; "Passenger Name", "Passport Number" are not
const SECRET_WORDS = /\b(?:pass|password|passwd|passphrase|passcode|pwd|secret|token|csrf|xsrf|api ?key|pin ?code|pin|otp|totp|cvv|cvc|security ?code|card ?number|card ?no|card ?num|ssn|social ?security)s?\b/;
export const isSecretColumn = (name) => SECRET_WORDS.test(String(name ?? "").replace(/([a-z0-9])([A-Z])/g, "$1 $2")
  .replace(/([A-Z])([A-Z][a-z])/g, "$1 $2").replace(/([A-Za-z])([0-9])/g, "$1 $2").replace(/([0-9])([A-Za-z])/g, "$1 $2")
  .replace(/[^A-Za-z0-9]+/g, " ").trim().toLowerCase());

// a business tester's words for the data's technical names and kinds
const COLUMN_LABEL = { Identifier: "Data set" };       // the row of each framework's common data the steps use
export const columnLabel = (name) => COLUMN_LABEL[name] || name;
export const KIND_LABEL = { data: "test data", argument: "input", variable: "test setting", output: "a value it keeps" };
// where a value comes from now (e2e/workbook.py, e2e/refs.py sources), in words; d: the steps (Step N), or null
export function fromText(d, from) {
  const step = (id) => (d && d.steps ? ((d.steps.find((x) => x["Step ID"] === id) || {}).No ? `Step ${d.steps.find((x) => x["Step ID"] === id).No}` : id) : id);
  const one = (text) => {
    let m;
    if (!text) return "";
    if (text === "MISSING") return "not set yet";
    if (/^common data/.test(text)) return "the framework's common data";
    if (text === "test data sheet") return "the test's own data sheet";
    if (text === "frameworks.json") return "the framework's settings";
    if (text === "step") return "set on this step";
    if (text === "output") return "produced by this step";
    if (text === "fixed value") return "a fixed value";
    if (text === "run number") return "the run's number";
    if (text === "secret") return "a secret";
    if ((m = /^step data(?: \((.*)\))?$/.exec(text))) return m[1] ? `set on this step: ${m[1].split(", ").map(one).join(", ")}` : "set on this step";
    if ((m = /^from step (\S+)(?: \(as (.+)\))?$/.exec(text))) return `${step(m[1])}${m[2] ? ` (as ${m[2]})` : ""}`;
    if ((m = /^step (\S+)'s data$/.exec(text))) return `${step(m[1])}'s data`;
    if ((m = /^scenario data(?: \(as (.+)\))?$/.exec(text))) return `the scenario's test data${m[1] ? ` (as ${m[1]})` : ""}`;
    if ((m = /^shared (.+?): not given yet$/.exec(text))) return `one value for every step (${m[1]}), not given yet`;
    if ((m = /^shared (.+?): /.exec(text))) return `one value for every step (${m[1]})`;
    if ((m = /^from (.+)$/.exec(text))) {
      return m[1].split(", ").map((p) => p.replace(/^step (\S+): /, (_, id) => `${step(id)}: `)
        .replace(/^scenario data: /, "test data: ").replace(/^latest /, "the latest ").replace(/^secret /, "secret ")).join(", ");
    }
    return text;
  };
  return /^(shared|from |step data)/.test(from || "") ? one(from) : String(from || "").split(", ").map(one).join(", ");
}

export let fwIndex = {};
export let fwHidden = new Set();   // frameworks hidden on Administration › Frameworks: no new steps, existing ones say so
export const fwBadge = (fw) => fwHidden.has(fw)
  ? `<span class="fwbadge f${fwIndex[fw] ?? 5}" title="This framework is hidden on Frameworks: the step stays in the scenario, but no new step can use it">${esc(fw)} (hidden)</span>`
  : `<span class="fwbadge f${fwIndex[fw] ?? 5}">${esc(fw)}</span>`;
const KIND_BADGE = { Test: "test", API: "API call", Wait: "wait", Checkpoint: "checkpoint", Database: "database query", Keyword: "keyword" };
// a step kind of the registry (e2e/step_kinds.py) the page has no word for is shown by its own name
export const kindBadge = (t) => `<span class="kindbadge">${esc(KIND_BADGE[t] || String(t || "keyword").toLowerCase())}</span>`;
// a condition of a scenario (e2e/conditions.py) in words
const condWords = (c) => !c ? "" : c.all ? c.all.map(condWords).join(" and ") : c.any ? c.any.map(condWords).join(" or ")
  : c.not ? `not (${condWords(c.not)})` : `${c.value} ${c.is || "equals"}${c.to !== undefined ? ` ${c.to}` : ""}`;
// the branches and loops a step is in (the scenario's "flow", GAP-27), in words
export const flowWords = (flow, id) => (flow || []).map((b) => {
  if (b.if !== undefined && (b.then || []).includes(id)) return `Runs only when ${condWords(b.if)}.`;
  if (b.if !== undefined && (b.else || []).includes(id)) return `Runs only when not (${condWords(b.if)}).`;
  if (!(b.repeat || []).includes(id)) return "";
  return b.while !== undefined ? `Repeated with ${b.repeat.join(", ")} while ${condWords(b.while)} (at most ${b.max_rounds || 10} rounds).`
    : `Repeated with ${b.repeat.join(", ")}, ${b.times} times.`;
}).filter(Boolean).join(" ");
// a step's run rules (GAP-27) in words: tried again, runs again until something holds
export const rulesWords = (r) => {
  if (!r) return "";
  const out = [];
  if (r.retry) { const t = typeof r.retry === "number" ? { times: r.retry } : r.retry;
    out.push(`When it fails, it is tried again up to ${t.times} time${t.times === 1 ? "" : "s"}${t.pause ? `, ${t.pause} s apart` : ""}.`); }
  if (r.until) out.push(`It runs again every ${r.until.every ?? 10} s until ${condWords(r.until.condition)}, for at most ${r.until.within ?? 300} s.`);
  if (r.stage === "setup") out.push("Set-up: it runs before the other steps; when it fails they do not run.");
  if (r.stage === "cleanup") out.push("Clean-up: it runs after the other steps, always (after a failure or a stop too).");
  if (r.checkpoint) out.unshift(`Stops the run until a person confirms: "${r.checkpoint.message}" (${r.checkpoint.within} s at most; when no one answers it ${r.checkpoint.on_timeout === "pass" ? "passes" : "fails"}).`);
  if (r.wait) out.unshift(`Waits ${r.wait} second${r.wait === 1 ? "" : "s"}, then the next step runs.`);
  if (r.api) {
    const keep = Object.keys(r.api.keep || {}), expect = Object.keys(r.api.expect || {});
    out.unshift(`Calls ${(r.api.method || "GET").toUpperCase()} ${r.api.url}${r.api.status ? `; passes with status ${[].concat(r.api.status).join(" or ")}` : ""}`
      + `${expect.length ? `; checks ${expect.join(", ")}` : ""}${keep.length ? `; keeps ${keep.join(", ")} for the later steps` : ""}.`);
  }
  if (r.database) {
    const keep = Object.keys(r.database.keep || {});
    out.unshift(`Asks the database connection ${r.database.connection} (read-only)${r.database.expect_rows !== undefined ? `; expects ${r.database.expect_rows} row(s)` : ""}${keep.length ? `; keeps ${keep.join(", ")} for the later steps` : ""}.`);
  }
  return out.join(" ");
};

// "Tests/Orders/Order Until Delivery :: Show The Order" -> ["Show The Order", "Order Until Delivery"]
export function testParts(name) {
  const [suite, test] = name.split(SEP);
  const file = (suite || "").split("/").pop();
  return [!test || test === "*" ? `${file} (every test)` : test, file];
}
export const shortName = (it) => (it.type === "Test" ? testParts(it.name)[0] : it.name);
export const fileName = (path) => (path || "").split("/").pop();

// one line of a test, with a tick box (ticked: kept) and the data it reads and writes
export function lineRow(c, on, attr, extra = "") {
  const tags = [...c.reads.map((r) => `<span class="rd" title="uses this value">${esc(r)}</span>`),
    ...c.writes.map((w) => `<span class="wr" title="produces this value">${esc(w)}</span>`)].join("");
  return `<li class="${on ? "" : "off"}" value="${c.no}"><label><input type="checkbox" ${attr} ${on ? "checked" : ""} aria-label="Keep line ${c.no}"> <code>${esc(c.text)}</code></label>${tags}${extra}</li>`;
}

// ============================================================
// Scenarios
// ============================================================

// The scenario list.
export const LISTS = {
  scenarios: { title: "Scenarios", query: "", home: () => ROUTE.scenario, newLabel: "+ New scenario",
    sub: "End-to-end scenarios built from the tests of your automation frameworks; one scenario runs across several of them",
    empty: "No scenarios yet. Start one with New scenario: it chains tests of any of your automation frameworks." },
};
export const setHidden = (set) => { fwHidden = set; };
export const setIndex = (index) => { fwIndex = index; };
