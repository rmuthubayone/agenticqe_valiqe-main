// Scenario Builder: a run in progress (steps, console, stop) and the runs table.

import { api, can, esc, pill, secs, table, toast, confirmDialog, errorText, gate, $, $$ } from "../../ui.js";
import { whenJobsMove } from "../../live.js";
import { watchJob } from "../../jobnotice.js";
import { selfhealCard } from "../selfheal.js";
import { ALONE, API, ROUTE, askRunAnyway, enc, links } from "./shared.js";


// ============================================================
// A run in progress: one chip per step (per data row), as the Build job shows its stages
// ============================================================

// The runner's console (e2e/runner.py): "=== <scenario>: data row 2" opens a row, "--- 02 order1 [Orders] <title>" starts
// a step, "--- 02 order1 [Orders]: not run (...)" skips it, "    PASS  (12.3 s)  <folder>" / "    FAIL  (...)" ends it,
// "    ERROR    <why>" stops it before Robot runs, "    FAILED   <keyword: message>" says why a step failed.
function runSteps(lines, state) {
  for (const line of lines) {
    let m = /^=== .*: data row (\d+)\s*$/.exec(line);
    if (m) { state.row = +m[1]; if (!state.rows.includes(state.row)) state.rows.push(state.row); continue; }
    m = /^--- (\d+) (\S+) \[[^\]]*\](:?)\s*(.*)$/.exec(line);
    if (m) {
      const key = `${state.row}|${+m[1]}`;
      state.cur = key;
      state.steps[key] = m[3] ? { state: "skip", note: m[4] } : { state: "running", since: Date.now() / 1000 };
      continue;
    }
    const s = state.cur && state.steps[state.cur];
    if (!s) continue;
    m = /^ {4}(PASS|FAIL|STOPPED) {2}\(([\d.]+) s\)/.exec(line);
    if (m) { Object.assign(s, { state: m[1] === "PASS" ? "done" : "failed", seconds: +m[2], ...(m[1] === "STOPPED" ? { note: "stopped" } : {}) }); continue; }
    if (/^ {4}ERROR /.test(line)) { s.state = "failed"; s.note = line.trim().replace(/^ERROR\s+/, ""); }
    if (/^ {4}FAILED /.test(line)) s.why = line.trim().replace(/^FAILED\s+/, "");
  }
}

// Follows a scenario run (POST .../run gave its job id) in box: status, the steps, where Robot is now, about how long
// is left (each step's usual time, from earlier runs), and the console. Returns a function that stops following.
export function followRun(box, jobId, { onDone, console: showConsole = true, selfheal: below = null } = {}) {
  let since = 0, timer = null, stopped = false, info = null, waitMove = () => {};
  let hand = null;          // the steps the run's starter does by hand ({steps, persona}): marked, and lit while it waits
  const unwatch = watchJob(jobId);          // its end is told on another screen, not here (FEA-11)
  const state = { row: 1, rows: [1], steps: {}, cur: null };
  box.innerHTML = `<div class="card runprogress" style="margin-top:12px">
      <div class="toolbar"><span data-st>${pill("RUNNING")}</span><span class="small" data-what></span><span class="small muted" data-left></span>
        <button data-perm="asb.run" class="btn sm danger" data-stop style="margin-left:auto" title="Ends the step running; the next steps are not run. The log and reports are written.">■ Stop</button></div>
      <div data-strip></div><div class="small" data-now style="margin-top:6px"></div>
      <div data-manual style="margin-top:8px"></div>
      <div data-selfheal style="margin-top:8px"></div>
      ${showConsole ? '<details class="more" style="margin-top:8px" open><summary class="small">Console</summary><pre class="console" data-console></pre></details>' : ""}</div>`;

  // NEW-149: the self-healing card may sit elsewhere (below the Run tab's boxes), as one collapsed section
  const healBox = below || $("[data-selfheal]", box);
  if (below) below.innerHTML = "";

  function render(j) {
    const steps = (info && info.steps) || [];
    const usual = (info && info.usual) || {};
    const active = j.status === "RUNNING";
    const now = Date.now() / 1000;
    let left = 0;
    const byHand = new Set((hand && hand.steps) || []);
    const strips = state.rows.map((row) => {
      const chips = steps.map((s, i) => {
        const x = state.steps[`${row}|${i + 1}`] || {};
        let cls = x.state || (active ? "wait" : "skip");
        if (cls === "running" && !active) cls = j.status === "PASS" ? "done" : "failed";
        const mine = byHand.has(s.id);
        if (mine) cls += cls === "running" && manualAsked ? " st-hand st-yourturn" : " st-hand";
        const med = usual[s.id];
        if (active && cls === "wait" && med) left += med;
        if (active && cls === "running" && med) left += Math.max(0, med - (now - x.since));
        const time = x.seconds != null ? secs(x.seconds) : cls === "running" ? `${secs(now - x.since)}…` : x.note ? "not run" : "";
        const handWords = mine ? `done by hand${hand.persona ? ` (${hand.persona})` : ""}` : "";
        const tip = [s.title, `${s.framework} · ${s.id}`, handWords, x.why || x.note, med ? `usually ${secs(med)}` : ""].filter(Boolean).join(" · ");
        const handMark = mine ? '<b class="handmark">✋ by hand</b>' : "";
        // the step says what it is (its test), its framework and time below; a step done by hand says so
        return s.title
          ? `<span class="st st-${cls}" title="${esc(tip)}">${i + 1}. ${esc(s.title)}<small>${esc(s.framework)}${time ? ` · ${esc(time)}` : ""}</small>${handMark}</span>`
          : `<span class="st st-${cls}" title="${esc(tip)}">${i + 1}. ${esc(s.framework)}<small>${esc(time)}</small>${handMark}</span>`;
      }).join("");
      return `<div class="stagestrip">${state.rows.length > 1 ? `<b class="small">Row ${row}</b>` : ""}${chips}</div>`;
    }).join("");
    $("[data-strip]", box).innerHTML = steps.length ? strips : '<p class="small muted">Waiting for the first step…</p>';
    $("[data-left]", box).textContent = active && left ? `about ${secs(left)} left` : "";
    const p = j.progress;
    const cur = state.cur && state.steps[state.cur];
    const no = cur ? +state.cur.split("|")[1] : 0;
    const curStep = steps[no - 1];
    // when it ended: the first step that failed and why (the failing action and its message)
    const failedKey = active ? null : Object.keys(state.steps).find((k) => state.steps[k].state === "failed" && (state.steps[k].why || state.steps[k].note));
    const failedNo = failedKey ? +failedKey.split("|")[1] : 0;
    $("[data-now]", box).innerHTML = active && cur && cur.state === "running" && curStep && manualAsked && byHand.has(curStep.id)
      ? `<span class="handnow">✋ <b>Step ${no}</b> ${esc(curStep.title || curStep.framework)} <span class="muted">(${esc(curStep.id)})</span>: <b>do this step by hand</b>, then press Continue below</span>`
      : active && cur && cur.state === "running" && curStep && checkpointAsked
      ? `<span class="handnow"><b>Step ${no}</b> ${esc(curStep.title || curStep.framework)}: <b>waiting for a person to confirm or reject</b>, below</span>`
      : active && cur && cur.state === "running" && curStep
      ? `<b>Step ${no}</b> ${esc(curStep.title)} <span class="muted">(${esc(curStep.framework)})</span>`
        + (p && p.folder && p.folder.endsWith(` ${curStep.id}`) && p.test
          ? ` · test ${p.test_no} of ${p.tests}: ${esc(p.test)}${p.line ? ` · line ${p.line} of ${p.lines}: <span class="mono">${esc(p.keyword || "")}</span>` : ""}` : "")
      : failedKey ? `<span class="bad-text"><b>Step ${failedNo}${steps[failedNo - 1] ? ` ${esc(steps[failedNo - 1].title)}` : ""} failed</b>${state.rows.length > 1 ? ` (row ${esc(failedKey.split("|")[0])})` : ""}: ${esc(state.steps[failedKey].why || state.steps[failedKey].note)}</span>`
      : "";
  }

  async function tick() {
    if (stopped) return;
    // a hidden tab asks nothing: it looks again each second, and refreshes once it shows (ARC-25)
    if (document.hidden) { timer = setTimeout(tick, 1000); return; }
    try {
      const j = await api(`${API}/jobs/${enc(jobId)}?since=${since}`);
      if (stopped) return;
      if (j.steps) info = { steps: j.steps, usual: j.usual || {} };
      if (j.by_hand) hand = j.by_hand;
      if (!since) $("[data-what]", box).innerHTML = `${j.mode === "dry" ? "Dry run" : "Run"} of <b>${esc(j.scenario || "")}</b>${j.results ? ` · <span class="mono small">${esc(j.results)}</span>` : ""}`;
      runSteps(j.lines, state);
      const con = $("[data-console]", box);
      if (con && j.lines.length) { con.textContent += j.lines.join("\n") + "\n"; con.scrollTop = con.scrollHeight; }
      since = j.count;
      $("[data-st]", box).innerHTML = pill(j.status);
      if (j.status !== "RUNNING") $("[data-stop]", box).hidden = true;
      // waiting for a step done by hand, or for the answer to a Checkpoint: as the last line about it says (a run
      // may wait more than once; a run followed again reads every line at once); the step's end ends the wait
      for (const l of j.lines) {
        if (/^ {4}MANUAL {3}waiting/.test(l)) manualAsked = true;
        else if (/^ {4}CHECKPOINT {2}waiting/.test(l)) checkpointAsked = true;
        else if (/^ {4}MANUAL {3}done/.test(l) || /^ {4}STOPPED /.test(l)) manualAsked = checkpointAsked = false;
        else if (/^ {4}(PASS|FAIL) {2}\(/.test(l)) checkpointAsked = false;
      }
      render(j);
      if (j.status === "RUNNING" && (manualAsked || checkpointAsked)) await turn.show();
      else turn.clear();
      // the live stream tells when the run moves or its log grows; without it, asked again each second (FEA-14)
      if (j.status === "RUNNING") { waitMove = whenJobsMove([jobId], tick, 1000); return; }
      // ended: what selfheal healed and proposes (the card of a Run job, decided on the scenario run's own route)
      if (j.selfheal) selfhealCard(healBox, { id: jobId, params: { selfheal: j.selfheal } }, `${API}/jobs/${enc(jobId)}`, { fold: !!below });
      if (onDone) onDone(j.status);
    } catch (e) {
      $("[data-now]", box).innerHTML = `<span class="bad-text">${esc(errorText(e))}</span>`;
      // a run the builder no longer knows (BUG-44): said once, not asked for again; its result is on Scenario runs
      if (e.status === 404) {
        $("[data-st]", box).innerHTML = pill("UNKNOWN");
        $("[data-stop]", box).hidden = true;
        $("[data-now]", box).innerHTML = `<span class="muted">This run is not known to the builder any more. Its result, when it has one, is on <a href="${ROUTE.runs}">Scenario runs</a>.</span>`;
        if (onDone) onDone("UNKNOWN");
        return;
      }
      timer = setTimeout(tick, 3000);
    }
  }
  let manualAsked = false, checkpointAsked = false;
  const turn = personTurn($("[data-manual]", box), jobId, { steps: () => (info && info.steps) || [],
    onAnswer: (kind) => { if (kind === "manual") manualAsked = false; else checkpointAsked = false; } });

  $("[data-stop]", box).addEventListener("click", async (e) => {
    if (await stopJob(jobId)) { e.target.disabled = true; e.target.textContent = "Stopping…"; }
  });
  tick();
  return () => { stopped = true; clearTimeout(timer); waitMove(); unwatch(); };
}

// What a run (job) in progress waits for a person to do, in panel: the steps their persona does by hand (what to do,
// the values to give, Continue: e2e/manual_steps.py) and the Checkpoints to confirm or reject (what is asked, how long
// the run waits, what happens then: e2e/checkpoint_steps.py). One piece for a run's progress box and the list's
// batch box. show(): asks the server and draws one block per waiting step (a batch: of any of its scenarios, named
// when named is true); a block already on screen stays as it is, with what the person typed. clear(): empties it.
// steps(): the scenario's steps, for their numbers and names. onAnswer(kind): after a Continue ("manual") or an
// answer to a Checkpoint ("checkpoint").
export function personTurn(panel, jobId, { steps = () => [], onAnswer = () => {}, named = false } = {}) {
  let shown = new Map();                    // block key -> its element on screen
  const clear = () => { panel.innerHTML = ""; shown = new Map(); };
  const drop = (key) => { const el = shown.get(key); if (el) el.remove(); shown.delete(key); };
  const stepName = (id, title) => {
    const all = steps(), n = all.findIndex((x) => x.id === id), at = all[n];
    return `${n >= 0 ? `<b>Step ${n + 1}</b> ` : ""}${esc(title || (at && (at.title || at.framework)) || id)} <span class="muted">(${esc(id)})</span>`;
  };
  const until = (w) => (w.asked_at && w.within ? new Date((w.asked_at + w.within) * 1000).toLocaleTimeString() : "");
  const of = (w) => (named && w.scenario ? ` <span class="muted">· ${esc(w.scenario)}</span>` : "");
  const draw = {
    manual: (w) => `<div class="note warn" data-manual-panel>
      <b>Your turn: do these steps by hand${w.persona ? ` (${esc(w.persona)})` : ""}</b>${of(w)}
      <ul class="small" style="margin:6px 0">${w.steps.map((s) => `<li>${stepName(s.id, s.title)}</li>`).join("")}</ul>
      <p class="small">Do them in the real system, then press Continue: the run goes on with the next step.${until(w) ? ` The run waits until ${esc(until(w))}, then stops.` : ""}</p>
      ${w.values.length ? `<div class="toolbar" style="flex-wrap:wrap">${w.values.map((v) => `<label>${esc(v.name)}${v.required ? " *" : ""}
        <input data-manual-value="${esc(v.name)}" ${v.required ? "required" : ""} autocomplete="off"></label>`).join("")}</div>
        <p class="small muted">The values these steps produced: the later steps use them. * must be given.</p>` : ""}
      <button data-perm="asb.run" class="btn primary" data-continue>Continue</button></div>`,
    // a Checkpoint: who may run scenarios answers it; anyone else reads what waits
    checkpoint: (w) => `<div class="note warn" data-checkpoint-panel>
      <b>Checkpoint: waiting for a person to confirm or reject</b>${of(w)}
      <div class="small" style="margin:6px 0">${stepName(w.step, w.title)}</div>
      <p data-asked><b>${esc(w.message || "")}</b></p>
      <p class="small" data-timeout>The run waits${until(w) ? ` until ${esc(until(w))}` : ""}${w.within ? ` (at most ${secs(w.within)})` : ""}. With no answer by then, ${w.on_timeout === "pass" ? "the step passes and the run goes on" : "the step fails"}.</p>
      ${can("asb.run") ? `<div class="toolbar"><input data-checkpoint-note placeholder="Note (optional)" maxlength="500" autocomplete="off" style="min-width:260px">
        <button class="btn primary" data-confirm>Confirm</button><button class="btn danger" data-reject>Reject</button></div>
        <p class="small muted">Confirm: the step passes and the run goes on. Reject: the step fails. Your name is kept with the answer.</p>`
        : `<p class="small muted" data-readonly>Someone allowed to run scenarios confirms or rejects it: your role does not answer Checkpoints.</p>`}</div>`,
  };
  const bind = {
    manual: (el, w, key) => $("[data-continue]", el).addEventListener("click", async (e) => {
      const values = Object.fromEntries($$("[data-manual-value]", el).map((i) => [i.dataset.manualValue, i.value.trim()]));
      const missing = w.values.filter((v) => v.required && !values[v.name]).map((v) => v.name);
      if (missing.length) { toast(`Give ${missing.join(", ")}`, "bad"); return; }
      e.target.disabled = true;
      try {
        await api(`${API}/jobs/${enc(jobId)}/continue`, { method: "POST", body: { step: w.step, run: w.run, values } });
        toast("Continuing with the next step", "ok");
        drop(key); onAnswer("manual");
      } catch (err) { e.target.disabled = false; toast(errorText(err), "bad"); }
    }),
    checkpoint: (el, w, key) => $$("[data-confirm], [data-reject]", el).forEach((b) => b.addEventListener("click", async () => {
      const decision = b.matches("[data-confirm]") ? "confirm" : "reject";
      $$("button", el).forEach((x) => { x.disabled = true; });
      try {
        await api(`${API}/jobs/${enc(jobId)}/checkpoint`, { method: "POST", body: { step: w.step, run: w.run, decision, note: $("[data-checkpoint-note]", el).value.trim() } });
        toast(decision === "confirm" ? "Confirmed: the run goes on" : "Rejected: the step fails", "ok");
        drop(key); onAnswer("checkpoint");
      } catch (err) {
        toast(errorText(err), "bad");
        if (err.status === 409) drop(key);              // answered by someone else, or its time is up: not asked again
        else $$("button", el).forEach((x) => { x.disabled = false; });
      }
    })),
  };
  async function show() {
    const ask = (what) => api(`${API}/jobs/${enc(jobId)}/${what}`).then((r) => r.waiting || [], () => null);
    const [hand, checks] = await Promise.all([ask("manual"), ask("checkpoints")]);
    if (hand === null && checks === null) return;      // not read this time: what is on screen stays
    const items = [...(hand || []).map((w) => ["manual", w]), ...(checks || []).map((w) => ["checkpoint", w])];
    const keyOf = (kind, w) => `${kind}|${w.run || ""}|${w.step}|${w.asked_at}`;
    const keys = new Set(items.map(([kind, w]) => keyOf(kind, w)));
    [...shown.keys()].filter((key) => !keys.has(key)).forEach(drop);
    for (const [kind, w] of items) {
      const key = keyOf(kind, w);
      if (shown.has(key)) continue;          // already on screen: what the person typed stays
      const holder = document.createElement("div");
      holder.innerHTML = draw[kind](w);
      const el = holder.firstElementChild;
      el.dataset.step = w.step;
      panel.appendChild(el);
      shown.set(key, el);
      bind[kind](el, w, key);
      gate(el);
    }
  }
  return { show, clear };
}

// The run in progress to follow again when a screen opens (owner, 10 Dec: Continue was gone after leaving the
// screen): the job of a run that is RUNNING, with the scenarios it runs (a batch: several); null when it has ended
// or cannot be read. runs: runs as the server lists them (each with its job).
export async function runningJob(runs) {
  const run = runs.find((r) => r && r.status === "RUNNING" && r.job);
  if (!run) return null;
  try {
    const j = await api(`${API}/jobs/${enc(run.job)}?since=1000000`);
    return j.status === "RUNNING" ? { job: run.job, names: j.scenarios && j.scenarios.length ? j.scenarios : [j.scenario || run.scenario] } : null;
  } catch (e) { return null; }
}

// Asks a scenario run to stop: the step running is ended, the next ones are not run; true when asked
export async function stopJob(jobId) {
  if (!jobId || !(await confirmDialog("Stop the run? The step running now is ended and the next steps are not run. The log and reports are still written.", "Stop", { danger: true }))) return false;
  try {
    const r = await api(`${API}/jobs/${enc(jobId)}/stop`, { method: "POST", body: {} });
    toast(r.stopping ? "Stopping the run…" : `The run has already ended (${r.status})`, "");
    return r.stopping;
  } catch (e) { toast(errorText(e), "bad"); return false; }
}

// what a run's steps came to, in a sentence; a failed step by its number, test, why (the failing action and its
// message) and the screenshot of the failure
function runComments(r) {
  // a run going on, or one that ended before it finished (BUG-44): no steps on record yet
  if (r.status === "RUNNING" && !r.detail.length) return '<div class="small muted">Running now</div>';
  if (r.interrupted) return `<div class="small failwhy"><span class="why">${esc((r.first_failure || {}).reason || "The run ended before it finished")}</span></div>`;
  // the run stopped on an error of its own (not a step's): said in words
  const own = r.first_failure && !r.first_failure.no && r.first_failure.reason
    ? `<div class="small failwhy"><span class="why">${esc(r.first_failure.reason)}</span></div>` : "";
  const failed = r.detail.filter((s) => s.status === "FAIL");
  const rows = new Set(r.detail.map((s) => s.row || 1)).size;
  const notes = [`${r.steps - r.failed} of ${r.steps} steps passed`, r.skipped ? `${r.skipped} skipped` : "",
    r.started_from ? `started from step ${r.started_from}` : "", r.ended_at ? `ran until step ${r.ended_at}` : ""].filter(Boolean).join(" · ");
  // GAP-67: values a skipped step took from an earlier run: where and when they were made, so no one takes them for fresh
  const reused = r.detail.filter((s) => s.values_from).map((s) => `<div class="small reused" data-reused="${esc(s.step)}">Step ${s.no}${s.title ? `: ${esc(s.title)}` : ""}
    <span class="muted">did not run; its values are reused from ${s.values_report ? `<a href="${esc(s.values_report)}" target="_blank" rel="noopener">run ${esc(s.values_from)}</a>` : `run ${esc(s.values_from)}`}${s.values_at ? `, made ${esc(String(s.values_at).replace("T", " "))}` : ", time not recorded"}${Object.keys(s.produced || {}).length ? ` (${esc(Object.entries(s.produced).map(([k, v]) => `${k}: ${v}`).join(", "))})` : ""}</span></div>`).join("");
  // the steps a persona did by hand: who pressed Continue, when, and the names of the values given
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "");
  const manual = r.detail.filter((s) => s.manual && !s.manual.timed_out).map((s) => `<div class="small manual" data-manual="${esc(s.step)}">Step ${s.no}${s.title ? `: ${esc(s.title)}` : ""}
    <span class="muted">done by hand${s.manual.by ? ` by ${esc(s.manual.by)}` : ""}${s.manual.at ? ` at ${esc(when(s.manual.at))}` : ""}${(s.manual.values || []).length ? ` (values: ${esc(s.manual.values.join(", "))})` : ""}</span></div>`).join("");
  // the Checkpoints a person answered: how, who, when and their note; or that no one answered and what that did
  const answer = (a) => (a.status === "timed out" ? `no one answered within ${secs(a.within)}: it ${a.on_timeout === "pass" ? "passed, as set for no answer" : "failed"}`
    : a.status === "ended" ? "the run ended before anyone answered"
    : `${esc(a.status)}${a.by ? ` by ${esc(a.by)}` : ""}${a.decided_at ? ` at ${esc(when(a.decided_at))}` : ""}${a.note ? `: “${esc(a.note)}”` : ""}`);
  const answered = r.detail.filter((s) => s.answer && s.answer.status).map((s) => `<div class="small manual" data-answer="${esc(s.step)}">Step ${s.no}${s.title ? `: ${esc(s.title)}` : ""}
    <span class="muted">Checkpoint ${answer(s.answer)}</span></div>`).join("");
  const stopped = r.stopped_because ? `<div class="small failwhy"><span class="why">Stopped: ${esc(r.stopped_because)}</span></div>` : "";
  return `<div class="small">${esc(notes)}</div>${stopped}${manual}${answered}${reused}${failed.map((s) => `<div class="small failwhy"><b>Step ${s.no}${s.title ? `: ${esc(s.title)}` : ""}</b>
    <span class="muted">(${esc(s.framework)}${rows > 1 ? `, row ${esc(s.row)}` : ""})</span>${s.reason ? ` <span class="why">${esc(s.reason)}</span>` : ""}
    ${s.screenshot ? ` <a href="${esc(s.screenshot)}" target="_blank" rel="noopener">screenshot</a>` : ""}${s.trace ? ` <a href="${esc(s.trace)}" download>trace</a>` : ""}</div>`).join("")}${own}`;
}

// a failed run again from its failed step, with the run's data row, environment and values (GAP-26)
const rerunButton = (r) => (r.status === "FAIL" && r.first_failure && r.first_failure.no && r.folder && !r.interrupted
  ? `<button data-perm="asb.run" class="btn sm" data-rerun="${esc(r.folder)}" title="Run again from step ${esc(r.first_failure.no)}, the step that failed, with this run's data row, environment and values">Rerun from the failure</button>` : "")
  // its failures by likely cause, as for every other run (GAP-27): in full VALIQE, where Failure triage is
  + (r.status === "FAIL" && r.job && !ALONE ? ` <a class="btn sm" data-perm="exec.triage" href="#/exec/triage/${encodeURIComponent(`job:${r.job}`)}" title="Why it failed: its failures grouped by likely cause">Failure triage</a>` : "");

export function bindRerun(box, started) {
  $$("[data-rerun]", box).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      const post = (extra) => api(`${API}/runs/${b.dataset.rerun}/rerun`, { method: "POST", body: { ...extra } });
      let r;
      try { r = await post(); }
      catch (e) {
        const names = await askRunAnyway(e);        // tests held back after a later failure (NEW-258): the person decides
        if (names === undefined) throw e;
        if (!names) { toast("Not started", "ok"); b.disabled = false; return; }
        r = await post({ run_anyway: names });
      }
      toast(`Started again from step ${r.from}`, "ok");
      started(r);
    } catch (e) { toast(errorText(e), "bad"); b.disabled = false; }
  }));
}

// a run's report, log and console links
const runLinks = (r) => [r.execution && `<a href="${r.execution}" target="_blank" rel="noopener">execution report</a>`, r.report && `<a href="${r.report}" target="_blank" rel="noopener">report</a>`, r.log && `<a href="${r.log}" target="_blank" rel="noopener">log</a>`,
  r.console && `<a href="${r.console}" target="_blank" rel="noopener">console</a>`].filter(Boolean).join(" · ");

// the Run tab's latest run, in a few lines (a table is too wide beside the run's options): status, when, what its
// steps came to and why a step failed, its reports
export function latestRun(r) {
  return `<div class="latestrun"><div class="toolbar">${pill(r.status)}${r.dry ? ' <span class="badge">dry run</span>' : ""}
      <span class="small muted">${esc((r.started || "").replace("T", " "))}${r.by ? ` · ${esc(r.by)}` : ""}</span></div>
    <div style="margin-top:6px">${runComments(r)}</div>
    ${runLinks(r) ? `<div class="small" style="margin-top:6px">${runLinks(r)}</div>` : ""}
    ${rerunButton(r) ? `<div style="margin-top:6px">${rerunButton(r)}</div>` : ""}</div>`;
}

// a run: its status, and in Comments what its steps came to (the failed steps by number, test and why)
export function runsTable(runs) {
  return table([
    { label: "Started", cls: "nowrap", value: (r) => (r.started || "").replace("T", " ") },
    { label: "Scenario", html: (r) => `<a href="${ROUTE.scenario}/${enc(r.scenario || "")}">${esc(r.scenario || "")}</a>` },
    { label: "By", value: (r) => r.by || "—", title: "Who started the run (runs started outside the portal: —)" },
    { label: "Status", cls: "nowrap", html: (r) => pill(r.status) },
    { label: "Comments", html: runComments },
    { label: "", cls: "nowrap", html: (r) => [runLinks(r), rerunButton(r)].filter(Boolean).join(" ") },
  ], runs, { empty: "No runs yet." });
}

// ============================================================
