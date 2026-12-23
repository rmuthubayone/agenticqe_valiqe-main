// A job's own page, live while it runs: its head, stage strip, what needs attention, its summary (supervisor
// findings, what failed, results per test and step) and its log.

import { api, esc, pill, when, duration, secs, table, toast, errorText, kvlist, fileLink, confirmDialog, dialog, $, forApp,
  storage, can, approvalsHome } from "../ui.js";
import { completenessStrip } from "./completeness.js";
import { selfhealCard } from "./selfheal.js";
import { reviewCard, wireReview } from "./buildreview.js";
import { deliveryLine } from "./delivery.js";
import { KIND_ROUTE, jobLink, jobPill, STAGES, STEPS, judged, lastStage, notChecked, stageName, stepName, stepOf, verdictChip } from "./jobshared.js";
import { whenJobsMove } from "../live.js";
import { watchJob } from "../jobnotice.js";
import { outboundLinks, defectHref, defectViewHref } from "./links.js";
import { isFailedResult } from "../failedwords.js";
import { outsideSteps, outsideStepsText } from "./runfailure.js";
import { nextActionCard, rerunQuestion } from "./nextaction.js";

// ---------------- detail ----------------

const fileName = (path) => String(path).split(/[\/]/).pop();

// The supervisor's checks of one test (summary "supervisor"): each finding,
// the stage that made it, the fix proposed and what came of it; its warnings.
export function supervisorCard(t) {
  const sup = t.supervisor;
  if (!sup || (!sup.list.length && !sup.warnings.length)) return "";
  const rounds = sup.rounds ? ` · ${esc(sup.rounds)} of ${esc(sup.max_rounds)} fix round(s)` : "";
  return `<div class="card">
    <h2>Supervisor (Claude) · ${esc(t.test)}</h2>
    <p class="small muted">${esc(sup.checks)} check(s) · ${esc(sup.findings)} finding(s) · ${esc(sup.fixed)} fixed${rounds}.
      Undo: the fix is never applied again, and the next build makes its stage again without it.</p>
    ${sup.warnings.map((w) => `<div class="note warn">${esc(w)}</div>`).join("")}
    ${sup.list.length ? table([
      { label: "Stage", value: (f) => stageName(f.stage) },
      { label: "Step", value: (f) => f.step },
      { label: "Finding", html: (f) => `<b>${esc(f.kind)}</b>: ${esc(f.problem)}` },
      { label: "Fix", value: (f) => f.fix || "—" },
      { label: "Outcome", html: (f) => `<span data-outcome="${esc(f.id)}">${f.outcome === "fixed" ? pill("FIXED") : esc(f.outcome)}</span>` },
      { label: "", html: (f) => f.outcome === "fixed" ? `<button data-perm="build.assets" class="btn sm" data-undo="${esc(f.id)}" data-undo-test="${esc(t.test)}" data-undo-step="${esc(f.step)}" data-undo-stage="${esc(f.stage)}">Undo</button>` : "" },
    ], sup.list) : ""}
  </div>`;
}

// The Undo buttons of the Supervisor cards in `root`: fixes undone already are
// marked (GET /api/supervisor/undone), a click undoes a step's fix.
async function wireUndo(root, tests) {
  const mark = (id) => root.querySelectorAll(`[data-outcome="${CSS.escape(id)}"]`).forEach((el) => {
    el.innerHTML = pill("UNDONE");
    const button = root.querySelector(`[data-undo="${CSS.escape(id)}"]`);
    if (button) button.remove();
  });
  for (const t of tests.filter((x) => x.supervisor && x.supervisor.fixed)) {
    try {
      const res = await api(`/api/supervisor/undone?test=${encodeURIComponent(t.test)}`);
      (res.undone || []).forEach(mark);
    } catch (e) { /* the test's folder is gone: nothing to mark */ }
  }
  root.querySelectorAll("[data-undo]").forEach((button) => button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const res = await api("/api/supervisor/undo", { method: "POST",
        body: { test: button.dataset.undoTest, step: button.dataset.undoStep, stage: button.dataset.undoStage } });
      res.undone.forEach((fix) => mark(fix.fix));
      toast(`Step ${button.dataset.undoStep}: the fix is undone - the next build makes its stage again without it`, "ok");
    } catch (e) {
      button.disabled = false;
      toast(errorText(e), "bad");
    }
  }));
}

// A failed build of one test (summary "failure", "partial"): the stage, each
// failing step with its text, the problem and the fix, and the partial script.
export function failureCard(t) {
  const f = t.failure;
  if (!f) return "";
  const p = t.partial;
  const where = f.stage_number ? `stage ${esc(f.stage_number)} of ${esc(f.stages)}, <b>${esc(stageName(f.stage))}</b>` : `<b>${esc(stageName(f.stage))}</b>`;
  const steps = f.steps || [];
  const notCrawled = f.steps_not_crawled || [];
  return `<div class="card" style="border-left:4px solid var(--bad)">
    <h2>What failed · ${esc(t.test)}</h2>
    <p>${f.first_step ? `Step <b>${esc(f.first_step)}</b> stopped the build at ${where}.` : `The build stopped at ${where}.`}</p>
    ${steps.length ? table([
      { label: "Step", cls: "nowrap", html: (x) => `<b>${esc(x.step)}</b>${x.blocking ? ` ${pill("BLOCKING")}` : ""}` },
      { label: "Step as written", value: (x) => x.text || "—" },
      { label: "Problem", html: (x) => `${esc(x.cause || "—")}${x.not_crawled ? '<div class="small" style="color:var(--warn-text)">Its page is in no crawled state: nothing real to name or locate it by.</div>' : ""}` },
      { label: "Failed attempts", cls: "nowrap", value: (x) => x.attempts || "—" },
      { label: "Fix in", value: (x) => x.fix_in || "—" },
      { label: "Suggestion", value: (x) => x.suggestion || "—" },
      { label: "Details", html: (x) => (x.errors || []).length ? `<details><summary class="small">${x.errors.length} rejected answer(s)</summary><ul class="small">${x.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></details>` : "—" },
    ], steps) : `<div class="note bad">${esc(f.message || "")}</div>${(f.log_tail || []).length && !plainJobView() ? `<pre class="log">${esc(f.log_tail.join("\n"))}</pre>` : ""}`}
    ${notCrawled.length ? `<div class="note">Steps in no crawled page: <b>${notCrawled.map(esc).join(", ")}</b>. Crawl the page they run on (a journey through it), then build again.</div>` : ""}
    ${p ? `<div class="note ${p.suite ? "" : "bad"}">${p.suite
      ? `Partial script built: steps 1–${esc(p.until_step)} of ${esc(p.of)}, published as ${fileLink(p.suite, fileName(p.suite))}${p.run ? ` · run ${pill(p.run)}` : ""}. Steps ${esc(p.failed_step)}–${esc(p.of)} are left out until this is fixed.`
      : `The partial script (steps 1–${esc(p.until_step)}) could not be built: ${esc(p.error || "")}`}</div>` : ""}
    ${f.log && !plainJobView() ? `<p class="small muted">Stage log: ${fileLink(f.log, fileName(f.log))}</p>` : ""}
  </div>`;
}

// NEW-124: the next action's buttons - the portal's own rerun of this job (only this test) and build of the test.
function wireNext(box, job, next) {
  box.querySelectorAll("[data-next-rerun]").forEach((b) => b.addEventListener("click", async () => {
    const test = b.dataset.nextRerun;
    const question = rerunQuestion(next[test]);
    if (question && !(await confirmDialog(question, "Run it again", { cancelLabel: "Not now" }))) return;
    b.disabled = true;
    try {
      const r = await api(`/api/jobs/${encodeURIComponent(job.id)}/rerun`, { method: "POST", body: { failed: true, tests: [test] } });
      if (r.approval) { toast(r.message, "ok"); location.hash = approvalsHome(); return; }
      toast(`Running ${test} again${r.note ? `. ${r.note}` : ""}`, "ok");
      location.hash = jobLink(job.kind, r.jobs[0]);
    } catch (e) { toast(errorText(e), "bad"); b.disabled = false; }
  }));
  box.querySelectorAll("[data-next-rebuild]").forEach((b) => b.addEventListener("click", async () => {
    const test = b.dataset.nextRebuild;
    b.disabled = true;
    try {
      const r = await api("/api/build", { method: "POST", body: { tests: [test], app: job.app } });
      toast(`Build of ${test} queued`, "ok");
      if ((r.jobs || [])[0]) location.hash = jobLink("build", r.jobs[0]);
    } catch (e) { toast(errorText(e), "bad"); b.disabled = false; }
  }));
}

// Build again (POST /api/build/<id>/again): the same tests and options, the run after it with its
// options; only where it starts can change.
function buildAgain(job) {
  const p = job.params || {};
  const o = p.options || {};
  const tests = Array.isArray(p.tests) ? p.tests.join(", ") : "all tests";
  const opts = [o.end_at && o.end_at !== "run" ? `ends at ${o.end_at}` : "then a run", o.fresh ? "asks the model again (--fresh)" : "",
    o.discard_edits ? "discards hand edits" : "", o.reset_data ? "resets the testers' data files" : "", p.scans_typed ? `scans ${p.scans_dir}` : "scans: the latest crawl"].filter(Boolean);
  const d = dialog(`<h2>Build again</h2><p><b>${esc(tests)}</b> — ${esc(opts.join(", "))}.</p>
    <label>Start at<select data-sa>${STEPS.slice(0, -1).map((s) => `<option value="${s}" ${s === stepOf(o.start_at || STEPS[0]) ? "selected" : ""}>${stepName(s)}</option>`).join("")}</select></label>
    <p class="small muted">A later start reuses what the stages before it made. Plan and locate are reused anyway when nothing they depend on changed; when they run again, the build says why.</p>
    <div class="toolbar"><button class="btn primary" data-ok>Build again</button><button class="btn" data-close>Cancel</button></div>`);
  const ok = d.el.querySelector("[data-ok]");
  ok.addEventListener("click", async () => {
    ok.disabled = true;
    try {
      const r = await api(`/api/build/${encodeURIComponent(job.id)}/again`, { method: "POST", body: { start_at: d.el.querySelector("[data-sa]").value } });
      d.close();
      toast(`${r.jobs.length} job(s) queued`, "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      location.hash = `${KIND_ROUTE.build}/${r.jobs[0]}`;
    } catch (e) { ok.disabled = false; toast(errorText(e), "bad"); }
  });
}

// ---------------- stage strip ----------------

// A build's stages from its log: "[1/2] <test>" opens a test; "  [plan] ..." starts a stage and
// " ok (173.9s)", " ok (inputs unchanged, …)", " FAILED …", " skipped" end it; "  [plan] runs again: <why>".
const STAGE_LINE_RE = /^ {2}\[(\w+)\] (\.\.\.|runs again:)\s*(.*)$/;

function stageProgress(text) {
  const tests = [];
  let cur = null;
  for (const line of text.split(/\r?\n/)) {
    const sec = line.match(/^\[(\d+)\/(\d+)\] (.+?)\s*$/);
    if (sec) { cur = { test: sec[3], stages: {} }; tests.push(cur); continue; }
    const m = line.match(STAGE_LINE_RE);
    if (!m || !STAGES.includes(m[1])) continue;
    if (!cur) { cur = { test: null, stages: {} }; tests.push(cur); }
    const s = cur.stages[m[1]] = cur.stages[m[1]] || {};
    if (m[2] === "runs again:") { s.why = m[3]; continue; }
    const rest = m[3];
    const done = rest.match(/^ok \(([\d.]+)s\)/);
    if (done) Object.assign(s, { state: "done", seconds: Number(done[1]) });
    else if (/^ok/.test(rest)) Object.assign(s, { state: "reused", note: rest.replace(/^ok \(|\)\s*$/g, "") });
    else if (/FAILED/.test(rest)) s.state = "failed";
    else if (/skipped/.test(rest)) s.state = "skipped";
    else s.state = "running";
  }
  return tests;
}

let stageMedians = null;

// One strip per test: each stage done / running / waiting with its time, and an estimate of what is left
// from the median stage times of earlier builds (Build trend).
async function stageStrip(box, job, text) {
  if (stageMedians === null) {
    stageMedians = {};
    try { stageMedians = (await api(forApp("/api/build/trend"))).total.stage_median || {}; } catch (e) { /* none */ }
  }
  const o = (job.params || {}).options || {};
  // An older build's first stage is the first one its log names (prune before the route was a stage).
  const first = STAGES.indexOf(o.start_at || STAGES.find((s) => text.includes(`[${s}]`)) || STAGES[0]), last = Math.min(STAGES.indexOf(lastStage(o.end_at || "run")), STAGES.length - 2);
  const active = job.status === "QUEUED" || job.status === "RUNNING";
  const tests = stageProgress(text);
  if (!tests.length) { box.innerHTML = active ? '<p class="small muted">Waiting for the first stage…</p>' : ""; return; }
  const now = Date.now() / 1000;
  box.innerHTML = tests.map((t, ti) => {
    let left = 0, spent = 0;
    const chips = STAGES.slice(0, -1).map((s, i) => {
      const x = t.stages[s] || {};
      let state = x.state || (i < first || i > last ? "skip" : "wait");
      if (state === "running" && !active) state = "failed";
      const med = stageMedians[s];
      if (x.state === "done") spent += x.seconds;
      if (active && ti === tests.length - 1) {
        if (state === "wait" && med) left += med;
        if (state === "running" && med) left += Math.max(0, med - (now - (job.started_at || now) - spent));
      }
      const time = x.state === "done" ? secs(x.seconds) : state === "reused" ? "reused" : state === "running" ? "…" : "";
      const tip = [`${stageName(s)} (${s})`, x.note, x.why ? `ran again: ${x.why}` : "", med ? `usually ${secs(med)}` : ""].filter(Boolean).join(" · ");
      return `<span class="st st-${state}" title="${esc(tip)}">${esc(stageName(s))}<small>${esc(time)}</small></span>`;
    }).join("");
    const est = active && ti === tests.length - 1 && left ? `<span class="small muted">about ${esc(secs(left))} left</span>` : "";
    return `<div class="stagestrip">${t.test && tests.length > 1 ? `<b class="small">${esc(t.test)}</b>` : ""}${chips}${ti === tests.length - 1 ? runChip(job, o, active) : ""}${est}</div>`;
  }).join("");
}

// The run after a build, as the strip's last stage: its verdict once it has run (a run job is DONE when its tests fail too).
const RUN_STAGE = { QUEUED: "wait", RUNNING: "running", DONE: "done", FAILED: "failed", CANCELLED: "skip" };
function runChip(job, o, active) {
  if ((o.end_at || "run") !== "run") return "";
  const run = (job.then || []).find((t) => t.kind === "run") || (job.review && job.review.run);
  const verdict = job.review && job.review.state;
  const state = verdict === "passed" ? "done" : verdict === "run_failed" ? "failed"
    : run ? RUN_STAGE[run.status] || "wait" : active ? "wait" : "skip";
  const label = run ? (state === "done" ? "passed" : state === "failed" ? "failed" : state === "running" ? "…" : String(run.status).toLowerCase()) : "";
  const tip = run ? `Run test: run ${run.id} · ${run.status}` : "Run test: the run after the build";
  return `<span class="st st-${state}" title="${esc(tip)}">${esc(stageName("run"))}<small>${esc(label)}</small></span>`;
}

// ---------------- plain page for run-only roles (FEA-12) ----------------

// A person without "See job commands, exit codes and technical logs" (exec.logs: authoring and admin roles hold it
// by default; read from the permissions, never from a role's name) sees the job in plain words: status, steps,
// results and what went wrong - not the command, the exit code or the raw log. The server gives them no more
// (SEC-58): the job without those fields, and of its log only the lines written for people.
export function plainJobView() {
  return !can("exec.logs");
}

// What went wrong, in one plain sentence a line: the job's failed items without their evidence.
export function plainErrorHtml(job, text) {
  if (!["FAILED", "CANCELLED"].includes(job.status)) return "";
  const items = attentionItems(text || "").filter((i) => i.kind === "failed");
  const lines = items.map((i) => `<li>${esc(i.where)}: ${esc(i.text.split(/\s*(?:What to do|Evidence:)/)[0])}</li>`).join("");
  const say = job.status === "CANCELLED" ? "The job was stopped before it finished." : "The job ended with an error.";
  return `<div class="card attn" data-plain-error><h2>What went wrong</h2><p class="small" style="margin:0 0 6px">${say}${lines ? "" : " Someone who builds tests can see the details."}</p>${lines ? `<ul class="attn-list">${lines}</ul>` : ""}</div>`;
}

// ---------------- needs attention ----------------

// What a person should look at, from the build's "!! <kind> [<stage>] <text>" lines (plain_log.py): failed,
// needs a look, fixed by the supervisor or healed. A test built again in the same job ("» Building <test>",
// a discovery round) replaces its own failed / needs-a-look items; what was fixed stays.
const ATTENTION_RE = /^!! (failed|warning|fixed) \[([^\]]*)\] (.*)$/;
const TEST_START_RE = /^» (?:Building|Running) (.+?)\s*$/;
const ATTENTION_GROUPS = [
  { kind: "failed", title: "Failed", cls: "bad" },
  { kind: "warning", title: "Needs a look", cls: "warn" },
  { kind: "fixed", title: "Corrected automatically", cls: "info" },
];
const FIXED_SHOWN = 5;          // more corrections than this: their group starts folded

function attentionItems(text) {
  let items = [], test = null;
  for (const line of text.split(/\r?\n/)) {
    const start = line.match(TEST_START_RE);
    if (start) {
      test = start[1];
      items = items.filter((i) => i.kind === "fixed" || i.test !== test);
      continue;
    }
    const m = line.match(ATTENTION_RE);
    if (m) items.push({ kind: m[1], where: m[2], text: m[3], test });
  }
  const seen = new Set();
  return items.filter((i) => {
    const key = `${i.test}|${i.kind}|${i.where}|${i.text}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function attentionText(text) {
  return esc(text).replace(/(What to do(?: \(in the [^)]*\))?:|Evidence:)/g, "<b>$1</b>");
}

function renderAttention(box, job, text) {
  const items = attentionItems(text);
  const active = job.status === "QUEUED" || job.status === "RUNNING";
  if (!items.length) {
    // An ended build or run that wrote plain lines and nothing to look at says so.
    box.innerHTML = !active && /^» /m.test(text)
      ? '<div class="card attn"><h2>Needs attention</h2><p class="small muted" style="margin:0">Nothing needs attention.</p></div>' : "";
    return;
  }
  const tests = new Set(items.map((i) => i.test).filter(Boolean));
  const groups = ATTENTION_GROUPS.map((g) => {
    const list = items.filter((i) => i.kind === g.kind);
    if (!list.length) return "";
    const open = g.kind !== "fixed" || list.length <= FIXED_SHOWN;
    return `<details class="attn-group" ${open ? "open" : ""}><summary>${esc(g.title)} (${list.length})</summary>
      <ul class="attn-list">${list.map((i) => `<li class="attn-item ${g.cls}"><span class="attn-where">${esc(i.where)}${tests.size > 1 && i.test ? ` · ${esc(i.test)}` : ""}</span>${attentionText(i.text)}</li>`).join("")}</ul></details>`;
  }).join("");
  box.innerHTML = `<div class="card attn"><h2>Needs attention</h2>${groups}</div>`;
}

// A step's build notes (step_outcomes detail, from the build report): "not automated: <why>" and its notes, one
// line each - what the generated script no longer carries as comments (RUL-11).
export function buildNotes(detail) {
  const lines = [];
  if (detail.not_automated) lines.push(`<div class="small"><b>Not automated:</b> ${esc(detail.not_automated)}</div>`);
  for (const n of detail.notes || []) lines.push(`<div class="small">${esc(n)}</div>`);
  // A supervisor decision the build did not write into the code (NEW-122): proposed, never the step's state.
  const p = detail.proposed;
  // An unsettled step (NEW-143) keeps one element and had another proposed: both are named (NEW-177).
  const named = (e) => (e ? `element ${e}` : "no element");
  if (p && p.unsettled && (p.proposed_elements || []).length) lines.push(`<div class="small"><b>Proposed, not applied:</b> proposed: ${esc(p.proposed_elements.map(named).join(", "))}; kept: ${esc(named(p.element))}${p.reason ? ` (${esc(p.reason)})` : ""}</div>`);
  else if (p) lines.push(`<div class="small"><b>Proposed, not applied:</b> ${esc(named(p.element))}${p.reason ? ` (${esc(p.reason)})` : ""}</div>`);
  return lines.join("") || "—";
}

export function renderJobDetail(root, jobId, { onDone } = {}) {
  let offset = 0;
  let timer = null;
  let waitMove = null;        // waiting for the live stream to tell the job moved (ARC-25)
  let lastStatus = null;
  let lastSummary = null;     // the summary the result card was drawn from (NEW-110: drawn again when it changes)
  let stopped = false;
  const plainPage = plainJobView();             // a run-only role: no command, exit code or raw log (FEA-12)
  const unwatch = watchJob(jobId);          // its end is told on another screen, not here (FEA-11)
  root.innerHTML = `<div class="sr-only" role="status" data-announce></div><div class="card"><div data-head><span class="spin"></span></div><div data-strip></div></div>
    <div data-defect></div><div data-attention></div><div class="jobsum" data-summary></div><div data-selfheal></div>
    ${plainPage ? "<div data-plainerr></div>" : `<div class="card joblog"><details class="logbox" data-logd open><summary><h2>Log</h2></summary>
    <div class="toolbar"><span class="small">Show</span>
      <label class="check"><input type="radio" name="logview" value="simple" checked> Simple</label>
      <label class="check"><input type="radio" name="logview" value="full"> Full (technical)</label>
      <span class="small muted" data-logwhy></span>
      <label class="check right"><input type="checkbox" data-follow checked> Follow</label></div>
    <pre class="log" data-log style="margin-top:8px"></pre></details></div>`}`;
  const logEl = $("[data-log]", root) || document.createElement("pre");   // a plain page keeps no log on screen
  // The log as the job wrote it; Simple shows only the lines the pipeline wrote in plain words (they start with "» ").
  let rawLog = "";
  const PLAIN_PREFIX = "» ";
  try { const saved = localStorage.getItem("qeip.logview"); if (saved === "full" && !plainPage) $("input[name=logview][value=full]", root).checked = true; } catch (e) { /* no storage */ }
  function showLog() {
    if (plainPage) return;
    const simple = $("input[name=logview]:checked", root).value === "simple";
    const plain = rawLog.split(/\r?\n/).filter((l) => l.startsWith(PLAIN_PREFIX));
    logEl.textContent = simple && plain.length ? plain.join("\n") + "\n" : rawLog;
    $("[data-logwhy]", root).textContent = simple && !plain.length && rawLog ? "(this job has no plain lines yet: showing everything)" : "";
    if ($("[data-follow]", root).checked) logEl.scrollTop = logEl.scrollHeight;
  }
  root.querySelectorAll("input[name=logview]").forEach((r) => r.addEventListener("change", () => {
    try { localStorage.setItem("qeip.logview", r.value); } catch (e) { /* no storage */ }
    showLog();
  }));

  async function tick() {
    if (stopped) return;
    // a hidden tab asks nothing: it looks again each second, and refreshes once it shows (ARC-25)
    if (document.hidden) { timer = setTimeout(tick, 1000); return; }
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
      renderHead(job);
      const log = await api(`/api/jobs/${encodeURIComponent(jobId)}/log?offset=${offset}`);
      if (offset === 0 && log.start > 0) rawLog = `… (${log.start} earlier bytes not shown)\n`;
      if (log.text) rawLog += log.text;
      if (log.text || offset === 0) showLog();
      offset = log.offset;
      if (job.kind === "build") await stageStrip($("[data-strip]", root), job, rawLog);
      if (plainPage) {
        $("[data-attention]", root).innerHTML = "";
        $("[data-plainerr]", root).innerHTML = plainErrorHtml(job, rawLog);
      } else renderAttention($("[data-attention]", root), job, rawLog);
      logRead = true;
      renderDefect(job);          // the failures the log names are in the defect's text now
      const active = job.status === "QUEUED" || job.status === "RUNNING";
      if (lastStatus === null && !active && !plainPage) $("[data-logd]", root).open = false;       // opened when it had ended: the log folds
      // A build ending at "run": its run job comes after it - the page follows on to it.
      const next = (job.then || []).find((t) => t.status === "QUEUED" || t.status === "RUNNING");
      // NEW-110: an ended job whose results are not in yet (job.finishing) is not drawn: the card would say that
      // nothing was ingested. It is drawn once they are, and again whenever its summary changes.
      const finishing = !active && !!job.finishing;
      const summaryNow = JSON.stringify(job.summary || null);
      const statusChanged = lastStatus !== job.status;
      if (!active && !finishing && (statusChanged || summaryNow !== lastSummary)) {
        lastSummary = summaryNow;
        await renderSummary(job);
        await selfhealCard($("[data-selfheal]", root), job);
      }
      if (!active && !finishing && statusChanged) {
        if (lastStatus) document.dispatchEvent(new CustomEvent("qeip:context-changed"));
        if (onDone) onDone(job);
        if (lastStatus && next && job.status === "DONE" && root.isConnected && location.hash.endsWith(`/${jobId}`)) {
          toast(`Build done: the run continues in job ${next.id}`, "ok");
          location.hash = jobLink(next.kind, next.id);
          return;
        }
      }
      // said once when the status changes, not at each refresh (UX-36)
      if (lastStatus !== null && lastStatus !== job.status) $("[data-announce]", root).textContent = `${job.title || job.kind}: ${String(job.status).toLowerCase()}`;
      if (!finishing) lastStatus = job.status;
      // the live stream tells when the job (or the run after it) moves; without it, asked again in 2 s (ARC-25)
      if (finishing && !stopped) timer = setTimeout(tick, 1000);       // its results are being read: look again
      else if ((active || next) && !stopped) waitMove = whenJobsMove([jobId, ...(next ? [next.id] : [])], tick, 2000);
    } catch (e) {
      // the server restarting or the network gone a moment: said, and tried again (BUG-30)
      $("[data-head]", root).innerHTML = `<div class="note bad">${esc(errorText(e))} · trying again</div>`;
      if (!stopped) timer = setTimeout(tick, 5000);
    }
  }

  // GAP-18: a failed run offers Raise a defect (the tracker opens with the run and what failed filled in) and a box to
  // open a defect by its key. Drawn again only when what it holds changed (a key being typed is kept).
  // NEW-224: the link is drawn only once the log has been read, so it never opens without the failure line.
  let links = {}, headJob = null, defectSig = "", logRead = false;
  outboundLinks().then((l) => { links = l || {}; if (headJob) renderDefect(headJob); });
  function renderDefect(job) {
    const box = $("[data-defect]", root);
    if (!box || !logRead) return;
    const failed = job.status === "FAILED" && ["run", "suite", "build", "e2e"].includes(job.kind);
    const failures = failed ? attentionItems(rawLog || "").filter((i) => i.kind === "failed")
      .map((i) => `${i.where}: ${i.text.split(/\s*(?:What to do|Evidence:)/)[0]}`) : [];
    const origin = `${location.origin}${location.pathname}#/exec/runs/${job.id}`;
    const raise = failed ? defectHref(links, job, failures, origin) : "";
    const sig = JSON.stringify([raise, failed && links.defect_view]);
    if (sig === defectSig) return;
    defectSig = sig;
    if (!raise && !(failed && links.defect_view)) { box.innerHTML = ""; return; }
    box.innerHTML = `<div class="card toolbar noprint" style="margin-top:10px">
      ${raise ? `<a class="btn primary" data-raise href="${esc(raise)}" target="_blank" rel="noopener noreferrer" title="Opens your defect tracker with this failure filled in">Raise a defect</a>` : ""}
      ${links.defect_view ? `<label class="small">Defect already raised? <input data-dkey size="14" placeholder="its key"></label>
        <a class="btn sm" data-dopen href="#" target="_blank" rel="noopener noreferrer" hidden>Open it</a>` : ""}
    </div>`;
    const key = $("[data-dkey]", box);
    if (key) key.addEventListener("input", () => {
      const a = $("[data-dopen]", box), href = defectViewHref(links, key.value);
      a.hidden = !href; if (href) a.href = href;
    });
  }

  function renderHead(job) {
    headJob = job;
    renderDefect(job);
    const active = job.status === "QUEUED" || job.status === "RUNNING";
    const p = job.params || {};
    // a build that has ended is shown by its verdict; when its run did not pass, Build again is the one action
    const verdict = judged(job) ? job.review.state : null;
    const techOpen = !!($("[data-tech]", root) || {}).open;          // drawn again every few seconds: stays open
    $("[data-head]", root).innerHTML = `<div class="toolbar"><h1 style="margin:0">${esc(job.title || job.kind)}</h1>${verdict ? verdictChip(verdict) : jobPill(job)}
      ${job.kind === "build" && !active && !p.scenario ? `<button data-perm="build.run" class="btn ${verdict && verdict !== "passed" ? "primary " : ""}right" data-again title="The same tests and options; choose where it starts">Build again</button>` : ""}
      ${active && job.kind === "record" && job.status === "RUNNING" ? `<button data-perm="disc.record" class="btn primary right" data-stoprec>Stop and save</button>` : ""}
      ${!active && ["run", "suite"].includes(job.kind) ? `<button data-perm="exec.run" class="btn" data-rerun title="The same request again, with the same filters">Run again</button>
        ${(job.summary && job.summary.tests || []).some((t) => isFailedResult(t.run || t.status)) ? `<button data-perm="exec.run" class="btn" data-rerun-failed title="Only the tests that failed in this run">Run the failed tests again</button>` : ""}
        <a class="btn" href="#/exec/triage/job:${esc(encodeURIComponent(job.id))}" title="Why the tests failed, grouped">Triage this run</a>` : ""}
      ${active ? `<button class="btn danger ${job.kind === "record" && job.status === "RUNNING" ? "" : "right"}" data-cancel>Stop</button>` : ""}</div>
      ${kvlist([
        ["Job", `<span class="mono">${esc(job.id)}</span>${verdict ? ` · build ${pill(job.status)}` : ""}`],
        ["Queued", esc(when(job.created_at))],
        ["Ran", esc(job.started_at ? `${when(job.started_at)} · ${duration(job.started_at, job.ended_at)}` : "waiting")],
        job.env ? ["Environment", esc(job.env)] : null,
        p.fresh ? ["Fresh", esc(p.fresh_reason || "yes")] : null,
        p.url ? ["Address", `<span style="word-break:break-all">${esc(p.url)}</span>`] : null,
        p.depth != null && job.kind === "crawl" ? ["Levels of links", esc(p.depth)] : null,
        job.kind === "crawl" && p.options && (p.options.max_depth || p.options.max_minutes_per_page || p.options.max_states_per_page)
          ? ["This run's limits", esc([p.options.max_depth ? `max depth ${p.options.max_depth}` : "", p.options.max_minutes_per_page
            ? `${p.options.max_minutes_per_page} min per page` : "", p.options.max_states_per_page ? `${p.options.max_states_per_page} states per page` : ""]
            .filter(Boolean).join(", ")) + ' <span class="muted small">(the crawl config is not changed)</span>'] : null,
        p.scenario ? ["Scenario", esc(p.scenario)] : null,
        job.kind === "build" && p.publish_to ? ["Published into", `${p.publish_framework ? esc(p.publish_framework) + " · " : ""}<span class="mono small">${esc(p.publish_to)}</span>`] : null,
        job.kind === "run" && p.framework ? ["Ran from", `${p.publish_framework ? esc(p.publish_framework) + " · " : ""}<span class="mono small">${esc(p.framework)}</span>`] : null,
        (job.then || []).length ? ["Then", job.then.map((t) => `<a href="${esc(jobLink(t.kind, t.id))}">${esc(t.title || t.id)}</a> ${pill(t.status)}`).join("<br>")
          + (active ? '<div class="small muted">starts when this build succeeds; this page follows on to it</div>' : "")] : null,
        p.filters_hidden ? ["Not repeated", esc(`${Number(p.filters_hidden)} variable${Number(p.filters_hidden) === 1 ? " was" : "s were"} hidden and not repeated when this run is run again: add ${Number(p.filters_hidden) === 1 ? "it" : "them"} again`)] : null,
        (p.not_rerun || []).length ? ["Not run again", esc(`${p.not_rerun.length} test${p.not_rerun.length === 1 ? "" : "s"} could not be run again: ${[...new Set(p.not_rerun.map((r) => r.why))].join("; ")} (${p.not_rerun.map((r) => r.name).join(", ")})`)] : null,
        (p.quarantine_not_applied || []).length ? ["Quarantine not applied", esc(p.quarantine_not_applied.map((r) => `${r.id} (${r.why})`).join("; "))] : null,
        p.selfheal ? ["Self-healing", p.selfheal.off ? `off - ${esc(p.selfheal.off)}` : "selfheal (healed steps and proposed changes below)"] : null,
        p.after_build ? ["After build", `<a href="${KIND_ROUTE.build}/${esc(p.after_build)}">${esc(p.after_build)}</a> (runs only when it succeeds)`] : null,
        p.after_discovery ? ["After discovery run", `<a href="${jobLink("run", p.after_discovery)}">${esc(p.after_discovery)}</a> (queued when its rounds ended without the tests passing)`] : null,
        job.kind === "build" && p.options && p.options.end_at && p.options.end_at !== "run" ? ["Ends at", esc(p.options.end_at)] : null,
        job.claude_wait ? ["Waiting", `<b>${esc(job.claude_wait.message)}</b> <span class="small muted">The job goes on by itself from where it stopped.</span>`] : null,
        job.summary && job.summary.note && job.status === "CANCELLED" ? ["Note", esc(job.summary.note)] : null,
        p.follow_up && p.follow_up.note ? ["After this run", esc(p.follow_up.note)] : null,
      ])}
      ${plainPage ? "" : `<details class="more" data-tech><summary class="small">Technical details</summary>${kvlist([
        job.exit_code != null ? ["Exit code", `${esc(job.exit_code)} <span class="small muted">${job.exit_code === 0 ? "(ended normally)" : "(ended with an error)"}</span>`] : null,
        ["Command", `<code style="white-space:pre-wrap">${esc((job.command || []).join(" "))}</code>`],
      ])}</details>`}`;
    if (techOpen) $("[data-tech]", root).open = true;
    const sr = $("[data-stoprec]", root);
    if (sr) sr.addEventListener("click", async () => {
      sr.disabled = true;
      try { await api(`/api/record/${encodeURIComponent(jobId)}/stop`, { method: "POST" }); toast("Stopping: the recording is saved…"); } catch (e) { toast(errorText(e), "bad"); }
    });
    const again = $("[data-again]", root);
    if (again) again.addEventListener("click", () => buildAgain(job));
    for (const [selector, failed] of [["[data-rerun]", false], ["[data-rerun-failed]", true]]) {   // FWR-D, RUN-E
      const b = $(selector, root);
      if (b) b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          const r = await api(`/api/jobs/${encodeURIComponent(jobId)}/rerun`, { method: "POST", body: { failed } });
          if (r.approval) { toast(r.message, "ok"); location.hash = approvalsHome(); return; }
          toast((failed ? "Running the failed tests again" : "Running again") + (r.note ? `. ${r.note}` : ""), "ok");
          location.hash = jobLink(job.kind, r.jobs[0]);
        } catch (e) { toast(errorText(e), "bad"); b.disabled = false; }
      });
    }
    const c = $("[data-cancel]", root);
    if (c) c.addEventListener("click", async () => {
      if (!(await confirmDialog(`Stop ${job.title || "this job"}? What it has done so far is kept; it does not go on.`, "Stop the job",
        { danger: true, cancelLabel: "Keep it running" }))) return;
      c.disabled = true;
      try { await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }); toast("Stopping…"); } catch (e) { toast(errorText(e), "bad"); }
    });
  }

  async function renderSummary(job) {
    const box = $("[data-summary]", root);
    const s = job.summary || {};
    if (job.kind === "crawl" && s.pages_written) {
      const flagged = Object.entries(s.tests_to_rebuild || {});
      box.innerHTML = `<div class="card"><h2>Pages written</h2>${table([
        { label: "Page", html: (x) => `<a href="#/disc/map/${encodeURIComponent(x.folder)}">${esc(x.folder)}</a>` },
        { label: "Status", html: (x) => pill(x.status) }, { label: "States", value: (x) => x.states },
      ], s.pages_written, { empty: "No page was written." })}
        ${flagged.length ? `<div class="note">Tests to rebuild (their route passes through these pages): ${flagged.map(([f, ts]) => `${esc(f)}: ${ts.map(esc).join(", ")}`).join("; ")}</div>` : ""}
        <p class="small muted">Earlier results of each page are kept in its history (Application map › page).</p></div>`;
      return;
    }
    if (job.kind === "record") {
      box.innerHTML = `<div class="card"><h2>Recording</h2>${s.recording !== undefined ? kvlist([
        ["Recording", s.recording ? fileLink(s.recording, s.recording.split(/[\/]/).pop()) : "nothing was saved"],
        ["Events", esc(s.events ?? "—")], ["Actions", esc(s.actions ?? "—")],
        ["Page scans", `${s.page_scans_saved ? `${esc(s.page_scans_saved)} saved as new pages, ` : ""}${esc((s.page_scans ?? 0) - (s.page_scans_saved || 0))} <a href="#/disc/scan">in the scan inbox →</a>`],
        (s.page_scans_left || []).length ? ["Waiting", s.page_scans_left.map((l) => `${esc(l.url || l.id)}: ${esc(l.why)}`).join("<br>")] : null,
        (s.scans_failed || []).length ? ["Not scanned", s.scans_failed.map((f) => `${esc(f.url)}: ${esc(f.error)}`).join("<br>")] : null,
      ]) : '<div class="empty">No summary.</div>'}<p><a href="#/disc/recorder">Recordings and their journeys →</a></p></div>`;
      return;
    }
    if (job.kind === "scan") {
      box.innerHTML = `<div class="card"><p>${job.status === "DONE" ? 'The scan is in the <a href="#/disc/scan">scan inbox</a>: compare it with the crawl, then save or discard it.' : "The page could not be scanned: see the log."}</p></div>`;
      return;
    }
    if (job.kind === "crawl") {
      box.innerHTML = `<div class="card"><h2>Crawl result</h2>${s.pages != null ? kvlist([
        ["Pages", esc(`${s.pages} (${s.pages_finished ?? "?"} finished)`)], ["States", esc(s.states ?? "—")],
        ["Actions", esc(s.actions_performed ?? "—")], ["Minutes", esc(s.wall_minutes ?? "—")],
        ["Output", fileLink(s.out ? `${s.out}/run_summary.json` : null, s.out)],
      ]) : `<div class="empty">${esc(s.note || "No crawl summary.")}</div>`}</div><div data-complete></div>`;
      if (s.out && job.app) completenessStrip($("[data-complete]", box), job.app, { source: String(s.out).replace(/\\/g, "/"), job: job.id });
      return;
    }
    if (job.kind === "check") {
      box.innerHTML = `<div class="card"><h2>Result</h2><code>${esc(JSON.stringify(s))}</code></div>`;
      return;
    }
    const tests = s.tests || [];
    const review = job.kind === "build" ? reviewCard(job) + await deliveryLine(job) : "";
    if (!tests.length) { box.innerHTML = review || `<div class="card"><div class="empty">${esc(s.note || "No results were ingested.")}</div></div>`; wireReview(box, job); return; }
    const stages = await api(`/api/jobs/${encodeURIComponent(job.id)}/stages`);
    const byTest = {};
    stages.forEach((r) => { (byTest[r.test] = byTest[r.test] || []).push(r); });
    const next = job.next_actions || {};       // NEW-124: what each failed test should do next
    box.innerHTML = `${review}${tests.map((t) => nextActionCard(t.test, next[t.test])).join("")}${tests.map(failureCard).join("")}<div class="card"><h2>${job.kind === "build" ? "Build result" : "Run result"} · ${tests.length} test(s)</h2>
      ${table([
        { label: "Test", html: (t) => `<button type="button" class="linkbtn" data-test="${esc(t.test)}" title="Show its steps below">${esc(t.test)}</button>` },
        { label: "Stages", html: (t) => `<div class="chips">${(byTest[t.test] || []).map((r) => `<span class="chip ${esc(r.status)}" title="${esc(stageName(r.stage))}: ${esc(r.status)} ${r.duration_s != null ? secs(r.duration_s) : ""}">${esc(stageName(r.stage))}</span>`).join("")}</div>` },
        { label: "Located", cls: "nowrap", value: (t) => `${t.located} / ${t.steps}` },
        { label: job.kind === "run" ? "Steps" : "Run", html: (t) => t.step_counts ? Object.entries(t.step_counts).map(([k, n]) => `${pill(k)} ${n}`).join(" ") : esc(t.run || "—") },
        { label: "Result", html: (t) => `${pill(t.status)}${notChecked(t)}${t.failure ? ` <span class="small">${t.failure.first_step ? `step ${esc(t.failure.first_step)} · ` : ""}${esc(stageName(t.failure.stage))}</span>` : ""}${t.partial && t.partial.suite ? ` <span class="small muted">partial 1–${esc(t.partial.until_step)}</span>` : ""}` },
        { label: "Supervisor", cls: "nowrap", html: (t) => t.supervisor ? `${esc(t.supervisor.findings)} found · ${esc(t.supervisor.fixed)} fixed${t.supervisor.warnings.length ? ` <span class="small" title="${esc(t.supervisor.warnings.join("\n"))}">⚠ ${t.supervisor.warnings.length}</span>` : ""}` : "—" },
        { label: "Claude", cls: "nowrap", html: (t) => t.claude ? `${esc(t.claude.calls)} call(s) · ~${esc(t.claude.total_tokens)} tokens <span class="small muted">plan usage</span>` : "—" },
        { label: "Time", cls: "nowrap", value: (t) => secs(t.seconds) },
        job.kind === "run" ? { label: "", html: (t) => t.own_result
          ? `<a href="#/exec/results/${encodeURIComponent(t.test)}/job/${encodeURIComponent(job.id)}">Open result →</a>`
          : `<a href="#/exec/results/${encodeURIComponent(t.test)}" title="This run's own result was not kept (a run from before results were kept per run, or cleaned up): the link shows the test's latest result, which may be another run's">Latest result →</a>` } : null,
      ].filter(Boolean), tests)}
      ${job.kind === "run" ? '<p class="small muted">Open result: every step, the framework\'s detailed log and the failure screenshots.</p>' : ""}
      <div data-steps style="margin-top:12px"></div></div>${tests.map(supervisorCard).join("")}`;
    wireUndo(box, tests);
    wireNext(box, job, next);
    wireReview(box, job);
    box.querySelectorAll("[data-test]").forEach((a) => a.addEventListener("click", async (e) => {
      e.preventDefault();
      const test = a.dataset.test;
      const steps = await api(`/api/jobs/${encodeURIComponent(job.id)}/steps?test=${encodeURIComponent(test)}`);
      const found = tests.find((t) => t.test === test);
      const err = found.error;
      const outside = outsideSteps(steps, found);
      $("[data-steps]", box).innerHTML = `<h3>${esc(test)}: steps</h3>${err ? `<div class="note bad">${esc(err)}</div>` : ""}${table([
        { label: "#", value: (r) => (r.detail || {}).label || r.step_no },
        { label: "Capability", value: (r) => r.step_text || "—" },
        { label: "Locate", html: (r) => pill(r.locate) },
        { label: "Keyword", value: (r) => r.keyword || "—" },
        { label: "Run", html: (r) => r.result ? pill(r.result.replace(/_/g, " ")) : "—" },
        { label: "Message / reason", value: (r) => r.message || "" },
        // the build's notes of the step (never in the generated script, RUL-11)
        { label: "Build notes", html: (r) => buildNotes(r.detail || {}) },
      ], steps, { empty: "No step records." })}
      ${outside ? `<div class="note bad" data-outside-steps>${esc(outsideStepsText(outside))}</div>` : ""}
      ${job.kind === "run" ? `<p><a href="#/exec/results/${encodeURIComponent(test)}">Open the latest result of ${esc(test)} →</a></p>` : ""}`;
    }));
  }

  tick();
  return () => { stopped = true; clearTimeout(timer); if (waitMove) waitMove(); unwatch(); };
}
