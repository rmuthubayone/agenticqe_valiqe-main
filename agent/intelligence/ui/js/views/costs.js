// Administration › Model use: a project's model calls, tokens, time and estimated cost by day and by stage (local
// model and Claude apart), and its monthly limits (GAP-24, usage.py). A project's administrators see their project;
// a platform administrator picks any project, sets its limits and lifts a limit that is reached.

import { api, esc, table, toast, errorText, access, can, confirmDialog, $ } from "../ui.js";

const enc = encodeURIComponent;
const num = (n) => (n == null ? "-" : Number(n).toLocaleString());
const usd = (n) => `$${Number(n || 0).toFixed(n >= 1 ? 2 : 4)}`;
const STATE = { ok: "ok", warning: "warn", reached: "bad" };
const STATE_TEXT = { ok: "within the limit", warning: "warning", reached: "limit reached" };

function money(t) {
  const left = t.unpriced_calls ? ` <span class="small muted" title="Calls without a price or without a token count">+ ${t.unpriced_calls} not costed</span>` : "";
  return `${usd(t.cost)}${left}`;
}

function measureLine(m) {
  return `<div class="small"><b>${m.measure === "calls" ? "Claude calls" : "Claude tokens"}</b> ${num(m.used)} of ${num(m.limit)} (${m.percent}%)
    <span class="badge ${STATE[m.state]}">${STATE_TEXT[m.state]}</span></div>`;
}

function limitInput(q, key, label, extra = "") {
  const own = q.limits.own.includes(key);
  return `<label class="small">${label} <input name="${key}" type="number" min="0" ${extra} value="${own ? q.limits[key] : ""}" placeholder="${q.limits[key] || "none"}"></label>`;
}

function quotaBox(q, admin) {
  const lead = q.measures.length ? q.measures.map(measureLine).join("") : `<div class="small muted">No monthly limit is set for this project.</div>`;
  let state = "";
  if (q.refused) state = `<div class="note bad">Limit reached: builds, failure questions and healing runs that use the model are refused until ${esc(q.month)} ends${admin ? " or the limit is lifted" : "; ask a platform administrator to lift it"}.</div>`;
  else if (q.lifted) state = `<div class="note">The limit is lifted for ${esc(q.month)} (by ${esc(q.lifted.by)}).</div>`;
  else if (q.state === "warning") state = `<div class="note">This project has used ${q.limits.warn_percent}% or more of a monthly limit.</div>`;
  const edit = admin ? `<form class="toolbar" data-quota style="margin-top:8px">
      ${limitInput(q, "calls", "Calls a month")}${limitInput(q, "tokens", "Tokens a month")}${limitInput(q, "warn_percent", "Warn at %", 'max="100"')}
      <button class="btn sm" type="submit">Save limits</button>
      ${q.state === "reached" && !q.lifted ? `<button class="btn sm" type="button" data-lift>Lift the limit this month</button>` : ""}
      ${q.lifted ? `<button class="btn sm" type="button" data-unlift>Restore the limit</button>` : ""}
      <span class="small muted">Empty: the platform's value (Platform settings, Usage); 0: no limit. A limit counts Claude only: the local model's use is shown but never counts</span></form>` : "";
  return `<h3>This month (${esc(q.month)})</h3>${lead}${state}${edit}`;
}

function tables(u) {
  const t = u.total;
  const sum = table([{ label: "Model", value: (r) => r.name }, { label: "Calls", cls: "num", value: (r) => num(r.t.calls) },
    { label: "Tokens in", cls: "num", value: (r) => num(r.t.prompt_tokens) }, { label: "Tokens out", cls: "num", value: (r) => num(r.t.output_tokens) },
    { label: "Seconds", cls: "num", value: (r) => num(r.t.seconds) }, { label: "Estimated cost", cls: "num", html: (r) => money(r.t) }],
  [{ name: "Local model", t: t.local }, { name: "Claude", t: t.claude }, { name: "Together", t: t.all }], { sort: false });
  const byDay = table([{ label: "Day", value: (r) => r.day },
    { label: "Local calls", cls: "num", value: (r) => num(r.local.calls) }, { label: "Local tokens", cls: "num", value: (r) => num(r.local.tokens) },
    { label: "Claude calls", cls: "num", value: (r) => num(r.claude.calls) }, { label: "Claude tokens", cls: "num", value: (r) => num(r.claude.tokens) },
    { label: "Estimated cost", cls: "num", html: (r) => usd(r.local.cost + r.claude.cost) }], u.by_day, { empty: "No model calls in this period.", sort: false });
  const byStage = table([{ label: "Stage", value: (r) => r.stage }, { label: "Model", value: (r) => (r.backend === "claude" ? "Claude" : "Local model") },
    { label: "Calls", cls: "num", value: (r) => num(r.calls) }, { label: "Tokens in", cls: "num", value: (r) => num(r.prompt_tokens) },
    { label: "Tokens out", cls: "num", value: (r) => num(r.output_tokens) }, { label: "Seconds", cls: "num", value: (r) => num(r.seconds) },
    { label: "Estimated cost", cls: "num", html: (r) => money(r) }], u.by_stage, { empty: "No model calls in this period.", sort: false });
  return { sum, byDay, byStage };
}

export async function costs(page) {
  const admin = can("platform");
  let pid = access.project || "default";
  let days = 30;
  let projects = [];
  if (admin) { try { projects = (await api("/api/projects")).projects || []; } catch (e) { projects = []; } }
  const draw = async () => {
    const body = $("[data-body]", page);
    let u;
    try { u = await api(`/api/projects/${enc(pid)}/usage?days=${days}`); }
    catch (e) { body.innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; return; }
    const t = tables(u);
    body.innerHTML = `${quotaBox(u.quota, admin)}<h3>${days ? `Last ${days} days` : "All time"}</h3>${t.sum}
      <h3>By day</h3>${t.byDay}<h3>By stage</h3>${t.byStage}
      <p class="small muted">Costs are estimates from the price table in Platform settings (${Object.keys(u.prices).map(esc).join(", ") || "no prices set"});
      a call without a token count is counted but not costed.</p>`;
    const form = $("[data-quota]", page);
    if (!form) return;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const changes = {};
      for (const k of ["calls", "tokens", "warn_percent"]) { const v = form.elements[k].value.trim(); changes[k] = v === "" ? null : Number(v); }
      try { await api(`/api/projects/${enc(pid)}/quota`, { method: "PUT", body: changes }); toast("Limits saved", "ok"); draw(); }
      catch (e) { toast(errorText(e), "bad"); }
    });
    const post = (what) => async () => {
      if (what === "lift" && !(await confirmDialog("Lift the limit until the month ends? Builds that use the model will run again."))) return;
      try { await api(`/api/projects/${enc(pid)}/quota/${what}`, { method: "POST", body: {} }); draw(); }
      catch (e) { toast(errorText(e), "bad"); }
    };
    const lift = $("[data-lift]", page), unlift = $("[data-unlift]", page);
    if (lift) lift.addEventListener("click", post("lift"));
    if (unlift) unlift.addEventListener("click", post("unlift"));
  };
  const periods = [[7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "All"]];
  page.innerHTML = `<h1>Model use</h1><div class="toolbar">
    ${admin ? `<label class="small">Project <select data-proj>${projects.map((p) => `<option value="${esc(p.id)}"${p.id === pid ? " selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>` : ""}
    <label class="small">Period <select data-days>${periods.map(([d, l]) => `<option value="${d}"${d === days ? " selected" : ""}>${l}</option>`).join("")}</select></label></div>
    <div data-body></div>`;
  const sel = $("[data-proj]", page);
  if (sel) sel.addEventListener("change", () => { pid = sel.value; draw(); });
  $("[data-days]", page).addEventListener("change", (e) => { days = Number(e.target.value); draw(); });
  await draw();
}
