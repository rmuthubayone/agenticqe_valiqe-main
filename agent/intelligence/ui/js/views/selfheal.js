// The standalone selfheal in a Run job (qeip/selfheal_runs.py): what it healed while the tests ran and what it
// proposes to change in the framework - Accept (selfheal edits the file where the locator or the new steps are
// written and checks it), Reject, Undo. A flow change shows its steps and the code Accept writes; a step with
// nothing like it on the page can be described in words for the next run. The runs a build queues have no
// selfheal: a build has its own repair (SH-07).

import { api, esc, pill, table, toast, errorText, confirmDialog } from "../ui.js";

const ACTION = { locator: "Locator", flow: "New steps", review: "To look at" };
const DECISION = { accepted: "accepted", rejected: "rejected", undone: "undone" };

const short = (s, n = 90) => { s = String(s ?? ""); return s.length > n ? `${s.slice(0, n - 1)}…` : s; };

function proposalRow(p) {
  const step = p.step || {};
  const where = p.where ? `${p.where.file}${p.where.line ? `:${p.where.line}` : ""}${p.where.name ? ` (${p.where.name})` : ""}` : "";
  return { ...p, stepText: [step.test, step.keyword].filter(Boolean).join(" · "), whereText: where };
}

function flowCell(p) {
  const f = p.flow || {};
  if (f.answer === "not_needed") return `<span class="small">Remove the call: <span class="mono">${esc(short(f.remove || "the failing call"))}</span></span>`;
  const steps = (f.steps || []).map((s) => s.action === "tab" ? `<li class="small muted">${s.to === "new" ? "then in the new tab it opened" : "back to the first tab"}</li>` : `<li class="small"><b>${esc(s.action)}</b> ${esc(s.name || "")}${s.value ? ` = <span class="mono">${esc(short(s.value, 40))}</span>` : ""}${s.key ? ` <span class="mono">${esc(s.key)}</span>` : ""}${s.optional ? ' <span class="muted">(when it shows)</span>' : ""}<div class="mono small muted">${esc(short(s.selector, 70))}</div></li>`).join("");
  const code = (p.code || []).length ? `<details class="small"><summary>The code Accept writes</summary><pre class="mono small" style="white-space:pre-wrap">${esc(p.code.join("\n"))}</pre></details>` : "";
  const moved = f.move_after ? `<div class="small">These are the test's own next steps: Accept moves <span class="mono">${esc(short(f.call || "the failing call", 60))}</span> after line ${esc(f.move_after)}.</div>` : "";
  return `${f.text ? `<div class="small">${esc(f.text)}</div>` : ""}${moved}<ol style="margin:4px 0 4px 18px;padding:0">${steps}</ol>${code}`;
}

function describeCell(p, report) {
  const d = p.describe || {};
  const ref = `data-report="${esc(report)}" data-proposal="${esc(p.id)}"`;
  return `<div class="small">${esc(p.advice || p.kind_name || "")}</div>
    <div class="small muted" style="margin-top:6px">If a step is missing before it, say what a person does on the page; the next run of the test does it and proposes the code here.</div>
    <div style="display:flex;gap:6px;margin-top:4px;flex-wrap:wrap"><input class="small" style="flex:1 1 220px;min-width:0" maxlength="2000" data-describe-text ${ref} value="${esc(d.text || "")}" placeholder="e.g. Click Accept cookies, then tick I agree" aria-label="The missing step">
      <button class="btn small" data-perm="exec.run" data-decide="describe" ${ref}>Save</button></div>
    ${d.error ? `<div class="small bad-text">The last try: ${esc(d.error)}</div>` : ""}`;
}

function changeCell(p, report) {
  if (p.action === "flow") return flowCell(p);
  if (p.action === "review" && p.describe) return describeCell(p, report);
  if (p.action === "locator") {
    return `<div class="mono small" title="${esc(p.old || "")}">${esc(short(p.old))}</div>
      <div class="mono small">→ ${esc(short(p.new))}</div>
      ${p.by ? `<span class="small muted">found by ${esc(p.by)}${p.healed ? " · healed in this run" : " · suggested"}</span>` : ""}`;
  }
  if (p.action === "review") return `<span class="small">${esc(p.advice || p.kind_name || "")}</span>`;
  return `<span class="small">${esc(p.kind_name || "")}</span>`;
}

function whereCell(p) {
  if (p.whereText) return `<span class="mono small">${esc(p.whereText)}</span>`;
  return p.why ? `<span class="small muted">${esc(p.why)}</span>` : "—";
}

function actionCell(p, report) {
  const ref = `data-report="${esc(report)}" data-proposal="${esc(p.id)}"`;
  if (p.decision === "accepted") {
    return `${pill("accepted")} <button class="btn small" data-perm="exec.run" data-decide="undo" ${ref}>Undo</button>`;
  }
  if (p.decision && p.decision !== "described") return pill(DECISION[p.decision] || p.decision);
  if (p.action === "review") return p.decision === "described" ? pill("described") : "—";
  const left = p.left ? `<div class="small muted" title="${esc(p.left)}">left for a person: ${esc(short(p.left, 60))}</div>` : "";
  return `${left}${p.editable ? `<button class="btn small primary" data-perm="exec.run" data-decide="accept" ${ref}>Accept</button> ` : ""}
    <button class="btn small" data-perm="exec.run" data-decide="reject" ${ref}>Reject</button>`;
}

function summaryLine(s) {
  const kinds = Object.entries(s.kinds || {}).map(([k, n]) => `${esc(k)} ${esc(n)}`).join(" · ");
  const layers = Object.entries(s.by_layer || {}).map(([k, n]) => `${esc(k)} ${esc(n)}`).join(", ");
  return `${esc(s.healed || 0)} step(s) healed, ${esc(s.records || 0)} looked at in ${esc(s.tests || 0)} test(s)` +
    `${kinds ? ` · ${kinds}` : ""}${layers ? ` · found by ${layers}` : ""}`;
}

// "Self-healing: 2 steps healed, 1 change proposed" / "nothing healed"; a change still waiting for a decision is said too
export function foldSummary(reports) {
  const healed = reports.reduce((n, r) => n + ((r.summary || {}).healed || 0), 0);
  const changes = reports.flatMap((r) => (r.proposals || []).filter((p) => p.action === "locator" || p.action === "flow"));
  const waiting = changes.filter((p) => !p.decision).length;
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const parts = [healed ? `${plural(healed, "step", "steps")} healed` : "nothing healed"];
  if (changes.length) parts.push(`${plural(changes.length, "change", "changes")} proposed`);
  if (waiting) parts.push(`${waiting} waiting for your decision`);
  return `Self-healing: ${parts.join(", ")}`;
}

function reportCard(r, many) {
  if (!r.written) return `<p class="small muted">${many ? `<b>${esc(r.name)}</b>: ` : ""}no report yet (it is written when the run ends).</p>`;
  const rows = (r.proposals || []).map(proposalRow);
  return `${many ? `<h3>${esc(r.name)}</h3>` : ""}<p class="small">${summaryLine(r.summary || {})}</p>
    ${rows.length ? table([
      { label: "Kind", html: (p) => `${esc(ACTION[p.action] || p.action)}${p.seen > 1 ? ` <span class="small muted">×${esc(p.seen)}</span>` : ""}` },
      { label: "Step", html: (p) => `<span class="small">${esc(p.stepText || (p.tests || []).join(", "))}</span>${p.step && p.step.message ? `<div class="small muted" title="${esc(p.step.message)}">${esc(short(p.step.message, 120))}</div>` : ""}` },
      { label: "Change", html: (p) => changeCell(p, r.name) },
      { label: "Written in", html: whereCell },
      { label: "", cls: "nowrap", html: (p) => actionCell(p, r.name) },
    ], rows) : '<p class="small muted">Nothing to change: every step ran as written.</p>'}
    ${r.review ? `<details class="small"><summary>selfheal's full report (screenshots, describe a missing step)</summary>
      <p>In PowerShell on the platform's computer:</p><pre class="mono small" style="white-space:pre-wrap">${esc(r.review)}</pre></details>` : ""}`;
}

// The card on a run job's page; box: an element the card is written into. base: where the job's heals are read and
// decided (a Run job's /api/jobs/<id>; a scenario run's /api/e2e/jobs/<id>, the same answers).
// fold: the card is one collapsed section whose summary line says what it holds (a scenario's Run tab, NEW-149); it
// stays as the person left it when it is drawn again after a decision.
export async function selfhealCard(box, job, base = `/api/jobs/${encodeURIComponent(job.id)}`, { fold = false } = {}) {
  const wasOpen = !!(box.querySelector("details[data-selfheal-fold]") || {}).open;
  const p = job.params || {};
  if (!p.selfheal) { box.innerHTML = ""; return; }
  if (p.selfheal.off) {
    box.innerHTML = `<div class="card"><h2>Self-healing</h2><p class="small muted">Self-healing: off - ${esc(p.selfheal.off)}.</p></div>`;
    return;
  }
  let d;
  try { d = await api(`${base}/selfheal`); }
  catch (e) { box.innerHTML = `<div class="card"><h2>Self-healing</h2><div class="note bad">${esc(errorText(e))}</div></div>`; return; }
  const many = d.reports.length > 1;
  const body = `<p class="small muted">selfheal healed the steps below while the tests ran. Accept writes a proposed locator, or the
      new steps shown, into the framework's file where it is written (and checks it); Undo puts the file back. A later
      build writes its own files again: what a build owns is fixed by building again.</p>
    ${d.reports.length ? d.reports.map((r) => reportCard(r, many)).join("") : '<p class="small muted">No records: selfheal had nothing to do in this run.</p>'}`;
  box.innerHTML = fold
    ? `<details class="card" data-selfheal-fold${wasOpen ? " open" : ""}><summary><b data-selfheal-summary>${esc(foldSummary(d.reports))}</b></summary>${body}</details>`
    : `<div class="card"><h2>Self-healing</h2>
    ${body}
</div>`;
  box.querySelectorAll("[data-decide]").forEach((b) => b.addEventListener("click", async () => {
    const decision = b.dataset.decide;
    const flow = b.closest("tr") && b.closest("tr").querySelector("ol");
    if (decision === "accept" && !(await confirmDialog(flow
      ? "Accept these steps? selfheal writes the code shown into the framework's file before the failing call and checks it; Undo puts it back."
      : "Accept this change? selfheal edits the framework's file where the locator is written; Undo puts it back.", "Accept"))) return;
    const body = { report: b.dataset.report, proposal: b.dataset.proposal, decision };
    if (decision === "describe") {
      const input = box.querySelector(`[data-describe-text][data-report="${CSS.escape(b.dataset.report)}"][data-proposal="${CSS.escape(b.dataset.proposal)}"]`);
      body.text = input ? input.value.trim() : "";
    }
    b.disabled = true;
    try {
      const res = await api(`${base}/selfheal/decide`, { method: "POST", body });
      toast(res.message || (res.ok ? "Done" : "Not done"), res.ok ? "ok" : "bad");
    } catch (e) { toast(errorText(e), "bad"); }
    selfhealCard(box, job, base, { fold });
  }));
}
