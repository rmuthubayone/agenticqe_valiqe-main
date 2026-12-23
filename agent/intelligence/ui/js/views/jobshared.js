// Jobs, shared by their screens: the build's stages and steps, where each kind of job is shown, a job's result in a
// list and a build's verdict.

import { esc, pill } from "../ui.js";

export const STAGES = ["expand", "route", "prune", "merge", "plan", "locate", "pages", "generate", "publish", "run"];
// What each stage does (orchestrator.STAGE_TITLES); the ids above are the log's [stage].
const STAGE_TITLES = { expand: "Enrich test cases", plan: "Plan steps", route: "Identify pages",
  prune: "Clean the states", merge: "Build element pool", locate: "Find elements", pages: "Assign pages",
  generate: "Write code", publish: "Publish", run: "Run test" };
export const stageName = (s) => STAGE_TITLES[s] || s;
// The build's steps a person picks (orchestrator.STAGE_GROUPS), each by its first stage's id: Start at / End at.
export const STEPS = ["expand", "route", "plan", "generate", "publish", "run"];
const STEP_TITLES = { expand: "Enrich Test Cases", route: "Identify pages and elements",
  plan: "Plan steps, elements and pages", generate: "Write code", publish: "Publish", run: "Run test" };
const STEP_STAGES = { route: ["route", "prune", "merge"], plan: ["plan", "locate", "pages"] };
export const stepName = (s) => STEP_TITLES[s] || stageName(s);
export const stepOf = (stage) => Object.keys(STEP_STAGES).find((k) => STEP_STAGES[k].includes(stage)) || stage;
export const lastStage = (step) => (STEP_STAGES[step] || [step]).slice(-1)[0];
// ACT-A / FEED-B: the kinds of job, their words and screens are the server's one table (qeip/job_kinds.py), read from the
// session when the portal opens; nothing here lists them. An unlisted kind has no KIND_ROUTE entry: jobLink gives the fallback.
export const KIND_ROUTE = {};
export const KIND_WORD = {};
let KIND_FALLBACK = "#/";
export function setJobKinds(table) {
  for (const [kind, v] of Object.entries((table && table.kinds) || {})) { KIND_ROUTE[kind] = v.route; KIND_WORD[kind] = v.word; }
  if (table && table.fallback) KIND_FALLBACK = table.fallback;
}

// NEW-156: a run of tests ends as Pass / Fail / Error / Stopped (the server's job.result, qeip/job_result.py), every
// other job as Done / Failed. The one place that says what a job's status reads: lists, cards, notices and its page.
export const jobStatus = (j) => (j.result && j.result.word) || j.status;
export const jobPill = (j) => pill(jobStatus(j)) + (j.result && j.result.detail ? ` <span class="small muted">${esc(j.result.detail)}</span>` : "");

export const jobLink = (kind, id) => (KIND_ROUTE[kind] ? `${KIND_ROUTE[kind]}/${encodeURIComponent(id)}` : KIND_FALLBACK);

// A build with a review that has ended: its verdict (judged by its run) stands for it, not DONE.
// A passed test whose added checks (expected results no element shows) were left as comments: nothing ran for them.
// RUN-C: the partial state is worked out once by the server (the test's "ran_of": {ran, total}); every screen only shows it.
export const ranOfText = (p) => p ? `(${p.ran} of ${p.total} ran)` : "";
export const notChecked = (t) => t && t.ran_of && String(t.status || t.run || t.result).toUpperCase() === "PASS"
  ? ` <span class="small" style="color:var(--warn,#b26a00)" title="Some steps did not run: they were NOT RUN or NOT BUILT, or left as a comment because no element on the page shows the expected result">${esc(ranOfText(t.ran_of))}</span>` : "";
// RES-B: the server says when the suite was rebuilt after the result's run
export const olderBuild = (t) => t && t.older_than_build
  ? ` <span class="small" style="color:var(--warn,#b26a00)" title="The suite was rebuilt after this run, so the result may not describe the current suite">older than the current build</span>` : "";
export const judged = (j) => j.kind === "build" && j.review && j.status !== "QUEUED" && j.status !== "RUNNING";

export function jobResult(j) {
  const s = j.summary || {};
  if (j.kind === "crawl") {
    if (s.pages_written) return esc(s.pages_written.map((x) => `${x.folder} (${x.states} states)`).join(", ") || "no page written");
    if (s.pages != null) return esc(`${s.pages} pages, ${s.states ?? "?"} states`) + (s.pages_failed
      ? ` · <a href="#/disc/health" style="color:var(--warn-text)" title="Pages the crawl could not crawl (a 404, a redirect off the site): see Crawl health findings">${esc(s.pages_failed)} failed</a>` : "");
    return s.note ? `<span class="muted small">${esc(s.note)}</span>` : "—";
  }
  if (j.kind === "check") return s.ok ? esc(`${s.seconds}s`) : (s.error ? esc(s.error) : "—");
  if (j.kind === "record") return s.events != null ? esc(`${s.actions} actions, ${s.page_scans} page scans`) : (s.recording === null ? "nothing saved" : "—");
  if (j.kind === "health") return s.pages != null ? `${esc(s.pages)} page(s): ${s.errors ? `<span style="color:var(--bad-text)">${esc(s.errors)} error(s)</span>` : "no errors"}, ${esc(s.warnings)} warning(s)` : (s.note ? `<span class="muted small">${esc(s.note)}</span>` : "—");
  if (j.kind === "journey_try") return s.journey ? (s.reached ? `every step done (${esc(s.checkpoints_reached.length)} checkpoint(s))`
    : `<span style="color:var(--warn-text)">${s.broke_at_step ? `broke at step ${esc(s.broke_at_step)}` : "stopped"}</span>${s.checkpoints_reached ? `, ${esc(s.checkpoints_reached.length)} of ${esc(s.checkpoints.length)} checkpoint(s) reached` : ""}`) : "—";
  if (j.kind === "scan") return j.status === "DONE" ? '<a href="#/disc/scan">in the scan inbox →</a>' : "—";
  if (j.kind === "build" && j.review) return verdictCell(j.review, { chip: !judged(j) });
  const totals = s.totals || {};
  const parts = Object.entries(totals).map(([k, n]) => `${pill(k)} ${n}`);
  return parts.length ? parts.join(" ") : (s.note ? `<span class="muted small">${esc(s.note)}</span>` : "—");
}

// ---------------- build review ----------------

export const VERDICT = { passed: "Passed", run_failed: "Run failed", partial: "Partial", built: "Built", failed: "Failed",
  cancelled: "Cancelled", running: "Running" };

export function verdictChip(state) {
  return `<span class="verdict v-${esc(state)}">${esc(VERDICT[state] || state)}</span>`;
}

// One build in the history: its worst test's verdict, the text of each test, its risks and fixes.
function verdictCell(r, { chip = true } = {}) {
  const risks = r.tests.reduce((n, t) => n + (t.risks || []).length, 0);
  const fixed = r.tests.reduce((n, t) => n + ((t.quality || {}).fixed || 0), 0);
  const lines = r.tests.map((t) => `${r.tests.length > 1 ? `<b>${esc(t.test)}</b> ` : ""}${esc(t.text)}`);
  return `<div class="vcell">${chip ? verdictChip(r.state) : ""}<span class="vtext" title="${esc(r.tests.map((t) => t.text).join("\n"))}">${lines.join("<br>")}</span>
    ${risks ? `<span class="badge risk" title="${esc(r.tests.flatMap((t) => (t.risks || []).map((x) => x.text)).join("\n"))}">⚠ ${risks} risk${risks > 1 ? "s" : ""}</span>` : ""}
    ${fixed ? `<span class="badge" title="Mistakes of the local pipeline the supervisor (Claude) fixed in this build">${fixed} fixed by Claude</span>` : ""}</div>`;
}
