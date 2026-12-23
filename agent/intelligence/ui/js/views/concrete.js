// Test cases: concrete steps - Claude's concrete steps for each abstract step, checked against the scans and
// approved step by step (agent/src/concrete_steps.py).

import { api, esc, table, toast, confirmDialog, errorText, $, $$ } from "../ui.js";
import { whenJobsMove } from "../live.js";

const enc = encodeURIComponent;

// ---------------- concrete steps (agent/src/concrete_steps.py) ----------------

// Claude's concrete steps for each abstract step of a test case, checked against the scans,
// approved step by step; the decisions are saved as a new test case (this one is never changed).
export async function concrete(page, name, { wasRunning = false } = {}) {
  const back = `<p class="noprint"><a href="#/build/cases/${enc(name)}">← ${esc(name)}</a></p>`;
  page.innerHTML = `${back}<span class="spin"></span>`;
  let d;
  try { d = await api(`/api/testcases/${enc(name)}/concrete`); }
  catch (e) { page.innerHTML = `${back}<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const running = d.job && ["QUEUED", "RUNNING"].includes(d.job.status);
  const p = d.proposals;
  const head = `${back}<h1>Concrete steps: ${esc(name)}</h1>
    <p class="sub">Claude rewrites each abstract step as concrete steps from the crawled pages; code checks every step
      against the scans. Accept, edit or reject each one, then save them as a new test case. ${esc(name)} is not changed.</p>`;
  const ask = `<button data-perm="build.cases" class="btn ${p ? "" : "primary"}" data-ask ${running ? "disabled" : ""}>${p ? "Ask Claude again" : "Ask Claude"}</button>`;
  const job = d.job ? `<span class="muted small">Last job <a href="#/build/cases/job/${esc(d.job.id)}">${esc(d.job.id)}</a>: ${esc(d.job.status)}</span>` : "";

  if (!p || running) {
    page.innerHTML = `${head}<div class="card"><div class="toolbar">${ask}${running ? '<span class="spin"></span> Claude is proposing the steps (about a minute)' : ""}${job}</div>
      <p class="muted small" style="margin:8px 0 0">Two calls on your Claude plan (plan-based usage): the crawled pages the test goes through, then the steps.
      Only crawled pages are used: a step they cannot answer comes back as a question.</p>
      ${d.job && d.job.status === "FAILED" ? `<div class="note bad" style="margin-top:8px">The last job failed: see its log.</div>` : ""}</div>`;
    bindAsk();
    // the live stream tells when the job moves; without it, looked at again in 3 s (FEA-14)
    const again = () => { if (location.hash.endsWith(`${enc(name)}/concrete`)) concrete(page, name, { wasRunning: true }); };
    if (running) { if (d.job) whenJobsMove([d.job.id], again, 3000); else setTimeout(again, 3000); }
    return;
  }

  const usage = claudeUsage(p.claude || []);
  const left = p.steps.filter((s) => !s.decision).length;
  if (wasRunning) toast(`Claude proposed the steps: ${usage.calls} call(s), ~${usage.total.toLocaleString()} tokens of plan-based usage`, "ok");
  page.innerHTML = `${head}
    <div class="card"><div class="toolbar">${ask}${job}</div>
      <p class="muted small" style="margin:8px 0 0">Proposed ${esc(p.made)} from ${esc(p.pages.join(", "))}${p.saved_as ? ` · saved as <a href="#/build/cases/${enc(p.saved_as)}">${esc(p.saved_as)}</a>` : ""}</p>
      ${usage.html}</div>
    ${p.steps.map(stepCard).join("")}
    <div class="card"><div class="toolbar">
      <input data-new-name value="${esc(p.saved_as ? "" : `${name}_concrete`)}" placeholder="new test case name" style="min-width:260px">
      <button data-perm="build.cases" class="btn primary" data-save-new ${left ? "disabled" : ""}>Save as new test case</button>
      <span class="muted small">${left ? `${left} step(s) to decide` : "Every step decided"}</span></div></div>`;
  bindAsk();

  $$("[data-decide]", page).forEach((b) => b.addEventListener("click", () => decide(+b.dataset.index, b.dataset.decide)));
  $$("[data-edit]", page).forEach((b) => b.addEventListener("click", () => {
    const i = +b.dataset.edit;
    const step = p.steps.find((s) => s.index === i);
    const box = $(`[data-editor="${i}"]`, page);
    const lines = step.final || (step.proposed.length ? step.proposed : [step.abstract]);
    box.innerHTML = `<textarea data-lines rows="${Math.max(3, lines.length + 1)}" style="width:100%">${esc(lines.join("\n"))}</textarea>
      <div class="toolbar"><button data-perm="build.cases" class="btn sm primary" data-edit-save>Use these steps</button><span class="muted small">One step per line</span></div>`;
    $("[data-edit-save]", box).addEventListener("click", () =>
      decide(i, "edit", $("[data-lines]", box).value.split("\n").map((l) => l.trim()).filter(Boolean)));
  }));
  $("[data-save-new]", page).addEventListener("click", async () => {
    try {
      const res = await api(`/api/testcases/${enc(name)}/concrete/save`, { method: "POST", body: { name: $("[data-new-name]", page).value.trim() } });
      toast(`${res.name}: saved`, "ok");
      location.hash = `#/build/cases/${enc(res.name)}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });

  async function decide(index, decision, steps) {
    try {
      await api(`/api/testcases/${enc(name)}/concrete/decide`, { method: "POST", body: { index, decision, steps } });
      concrete(page, name);
    } catch (e) { toast(errorText(e), "bad"); }
  }

  function bindAsk() {
    $("[data-ask]", page).addEventListener("click", async () => {
      if (p && !(await confirmDialog("Ask Claude again? The proposals and your decisions on this page are replaced.", "Ask again"))) return;
      try {
        await api(`/api/testcases/${enc(name)}/concrete`, { method: "POST", body: {} });
        concrete(page, name);
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }
}

// The Claude calls of a proposal: the total, then each call (its purpose, tokens and time).
function claudeUsage(calls) {
  const tokens = (c) => (c.prompt_tokens || 0) + (c.output_tokens || 0);
  const total = calls.reduce((n, c) => n + tokens(c), 0);
  const prompt = calls.reduce((n, c) => n + (c.prompt_tokens || 0), 0);
  const seconds = calls.reduce((n, c) => n + (c.seconds || 0), 0);
  const html = calls.length ? `<div class="note" style="margin:8px 0 0"><b>Claude: ${calls.length} call(s), ~${total.toLocaleString()} tokens of plan-based usage</b>
      (${prompt.toLocaleString()} prompt + ${(total - prompt).toLocaleString()} output${seconds ? `, ${Math.round(seconds)} s` : ""})
      ${table([
        { label: "Call", value: (c) => c.purpose === "pages" ? "Pages the test goes through" : c.purpose === "steps" ? "Concrete steps" : c.purpose },
        { label: "Model", value: (c) => c.model || "" },
        { label: "Prompt", cls: "num", value: (c) => (c.prompt_tokens || 0).toLocaleString() },
        { label: "Output", cls: "num", value: (c) => (c.output_tokens || 0).toLocaleString() },
        { label: "Tokens", cls: "num", value: (c) => tokens(c).toLocaleString() },
        { label: "Time", cls: "num", value: (c) => c.seconds ? `${c.seconds} s` : "" }], calls)}
      <p class="muted small" style="margin:6px 0 0">Approximate: as Claude Code reports them, its own instructions and cached context included. Plan-based usage, no API charge.</p></div>` : "";
  return { calls: calls.length, total, html };
}

const DECISION = { accept: "ACCEPTED", edit: "EDITED", reject: "KEPT AS WRITTEN" };

// One abstract step: Claude's steps (each with its page, state and control, and what the checks found),
// its question and note, the decision, and Accept / Edit / Reject.
function stepCard(s) {
  const flagged = s.problems.length || s.question;
  const decided = s.decision ? `<span class="badge">${esc(DECISION[s.decision])}</span>` : "";
  const rows = s.proposed.map((text, i) => {
    const ev = s.evidence[i] || {};
    const where = ev.page ? `${ev.page} state ${ev.state}${ev.control ? ` · ${ev.control}${ev.label ? ` '${ev.label}'` : ""}` : ""}` : "";
    return `<li>${esc(text)}<div class="muted small">${esc(where)}</div>
      ${(ev.problems || []).map((pr) => `<div class="small bad-text">${esc(pr)}</div>`).join("")}</li>`;
  }).join("");
  const own = s.problems.filter((pr) => !/^step \d+: /.test(pr));
  return `<div class="card">
    <div class="toolbar"><b>${esc(s.index)}. ${esc(s.abstract)}</b>${decided}${flagged && !s.decision ? '<span class="badge">TO LOOK AT</span>' : ""}</div>
    ${s.proposed.length ? `<ol style="margin:8px 0">${rows}</ol>` : ""}
    ${own.map((pr) => `<div class="note bad">${esc(pr)}</div>`).join("")}
    ${s.question ? `<div class="note warn"><b>Claude asks:</b> ${esc(s.question)}</div>` : ""}
    ${s.note ? `<p class="muted small">${esc(s.note)}</p>` : ""}
    ${s.decision && s.decision !== "accept" ? `<p class="small"><b>Will be saved as:</b></p><ol>${s.final.map((t) => `<li>${esc(t)}</li>`).join("")}</ol>` : ""}
    <div class="toolbar">
      <button data-perm="build.cases" class="btn sm ${s.decision === "accept" ? "primary" : ""}" data-decide="accept" data-index="${esc(s.index)}" ${s.proposed.length ? "" : "disabled"}>Accept</button>
      <button class="btn sm ${s.decision === "edit" ? "primary" : ""}" data-edit="${esc(s.index)}">Edit</button>
      <button data-perm="build.cases" class="btn sm ${s.decision === "reject" ? "primary" : ""}" data-decide="reject" data-index="${esc(s.index)}" title="Keep the abstract step as written">Reject</button></div>
    <div data-editor="${esc(s.index)}"></div></div>`;
}
