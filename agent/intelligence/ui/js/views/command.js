// Command Center: cross-app alerts (4.1.2) and recent agent activity (4.1.3).

import { api, esc, ago, when, duration, table, toast, errorText, storage, $, $$, forApp } from "../ui.js";
import { jobResult, jobPill } from "./jobs.js";
import { refreshLive, whenAnyJobMoves } from "../live.js";

const DAY_CHOICES = [["1", "1 day"], ["7", "7 days"], ["30", "30 days"], ["90", "90 days"]];

function activate(ctx, app) {
  if (!app || app === ctx.app) return;
  storage("qeip.app", app); storage("qeip.env", "");
  ctx.app = app; ctx.env = null;
  document.dispatchEvent(new CustomEvent("qeip:context-changed"));
}

// ---------------- alerts (4.1.2) ----------------

export async function alerts(page, ctx) {
  let f;
  try { f = { days: "", severity: "", app: "", category: "", acked: false, ...JSON.parse(storage("qeip.alerts") || "{}") }; }
  catch (e) { f = { days: "", severity: "", app: "", category: "", acked: false }; }
  f.app = "";                     // the server sends the selected application's alerts only
  const save = () => storage("qeip.alerts", JSON.stringify(f));
  let d = null;
  const picked = new Set();
  page.innerHTML = `<h1>Application Alerts</h1><p class="sub">Warnings and errors of the selected application, newest first</p><span class="spin"></span>`;

  async function load() {
    const q = new URLSearchParams();
    if (f.days) q.set("days", f.days);
    if (f.severity) q.set("severity", f.severity);
    if (f.category) q.set("category", f.category);
    if (f.acked) q.set("acknowledged", "1");
    try { d = await api(forApp(`/api/alerts?${q}`)); }
    catch (e) { page.innerHTML = `<h1>Application Alerts</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
    if (!f.days) f.days = String(d.days);
    render();
  }

  function render() {
    const items = d.items.filter((i) => !f.app || (f.app === "_none" ? !i.app : i.app === f.app));
    const c = d.counts;
    page.innerHTML = `<h1>Application Alerts</h1>
      <p class="sub">Warnings and errors of the selected application in the last ${esc(d.days)} day(s): failed jobs, tests that broke, KPIs that dropped, crawl and health-check errors</p>
      <div class="grid g4">
        <div class="kpi"><div class="l">Errors</div><div class="v" style="color:${c.errors_shown ? "var(--bad)" : "inherit"}">${esc(c.errors_shown)}</div></div>
        <div class="kpi"><div class="l">Warnings</div><div class="v">${c.warn}</div></div>
        ${ctx.app ? "" : `<div class="kpi"><div class="l">Applications with alerts</div><div class="v">${d.apps.filter((a) => a.app).length}</div></div>`}
        <div class="kpi"><div class="l">Acknowledged</div><div class="v">${c.acknowledged}</div></div></div>
      ${d.apps.length && !ctx.app ? `<div class="card"><h2>By application</h2><div class="chips">
        <button class="chip toggle ${!f.app ? "on" : ""}" data-app="">All</button>
        ${d.apps.map((a) => `<button class="chip toggle ${f.app === (a.app || "_none") ? "on" : ""}" data-app="${esc(a.app || "_none")}">${esc(a.app || "platform")}
          ${a.error ? `<b style="color:${f.app === (a.app || "_none") ? "inherit" : "var(--bad)"}">${a.error} error${a.error > 1 ? "s" : ""}</b>` : ""} ${a.warn ? `${a.warn} warning${a.warn > 1 ? "s" : ""}` : ""}</button>`).join("")}</div></div>` : ""}
      <div class="card noprint"><div class="toolbar">
        <label class="small">Period <select data-f="days">${DAY_CHOICES.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
        <label class="small">Severity <select data-f="severity"><option value="">Warnings and errors</option><option value="error">Errors only</option></select></label>
        <label class="small">Category <select data-f="category"><option value="">All</option>${d.categories.map((x) => `<option value="${x.key}">${esc(x.label)} (${x.count})</option>`).join("")}</select></label>
        <label class="check small"><input type="checkbox" data-f="acked"> Show acknowledged</label>
        <button data-perm="cc.alerts" class="btn sm" data-ack disabled>Acknowledge selected</button>
        <button class="btn sm right" data-refresh>Refresh</button></div></div>
      ${d.preparing.length ? `<div class="note">Reading the crawl of ${esc(d.preparing.join(", "))} for broken links (about a minute for a large crawl); its crawl findings appear on the next refresh.</div>` : ""}
      <div class="card">${items.length ? `<div class="feed">${items.map(row).join("")}</div>`
        : `<div class="empty">No ${f.severity === "error" ? "errors" : "alerts"} ${f.app ? "for this application " : ""}in this period.${c.acknowledged && !f.acked ? " Acknowledged alerts are hidden." : ""}</div>`}</div>
      <p class="small muted">Alerts come from the <a href="#/ins/feed">intelligence feed</a> (its warnings and errors) and from each application's
        <a href="#/disc/health">crawl health findings</a>. Acknowledging hides an alert for everyone; it is written to the audit log. The period's default is a setting (Command Center).</p>`;
    $('[data-f="days"]', page).value = DAY_CHOICES.some(([v]) => v === f.days) ? f.days : "7";
    $('[data-f="severity"]', page).value = f.severity;
    $('[data-f="category"]', page).value = f.category;
    $('[data-f="acked"]', page).checked = f.acked;
    $$("select[data-f]", page).forEach((s) => s.addEventListener("change", () => { f[s.dataset.f] = s.value; save(); load(); }));
    $('[data-f="acked"]', page).addEventListener("change", (e) => { f.acked = e.target.checked; save(); load(); });
    $$("[data-app]", page).forEach((b) => b.addEventListener("click", () => { f.app = b.dataset.app; save(); render(); }));
    $("[data-refresh]", page).addEventListener("click", load);
    const ackBtn = $("[data-ack]", page);
    const sync = () => { ackBtn.disabled = !picked.size; ackBtn.textContent = picked.size ? `Acknowledge ${picked.size}` : "Acknowledge selected"; };
    $$("[data-pick]", page).forEach((b) => {
      b.checked = picked.has(b.dataset.pick);
      b.addEventListener("change", () => { b.checked ? picked.add(b.dataset.pick) : picked.delete(b.dataset.pick); sync(); });
    });
    sync();
    ackBtn.addEventListener("click", () => ack([...picked], false));
    $$("[data-one]", page).forEach((b) => b.addEventListener("click", () => ack([b.dataset.one], b.dataset.undo === "1")));
    $$("[data-go]", page).forEach((a) => a.addEventListener("click", () => activate(ctx, a.dataset.go)));
  }

  function row(i) {
    const done = i.ack || i.resolved;
    return `<div class="item" style="${done ? "opacity:.6" : ""}">
      ${done ? '<span style="width:16px"></span>' : `<input type="checkbox" data-pick="${esc(i.id)}" aria-label="Select">`}
      <span class="sev ${esc(i.severity)}" title="${esc(i.severity)}"></span>
      <div style="flex:1;min-width:0">${i.link ? `<a href="${esc(i.link)}" data-go="${esc(i.app || "")}">${esc(i.title)}</a>` : esc(i.title)}
        ${i.detail ? `<div class="small muted" style="word-break:break-word">${esc(i.detail)}</div>` : ""}
        <span class="badge">${esc(i.app || "platform")}</span> <span class="badge">${esc((d.categories.find((c) => c.key === i.category) || {}).label || i.category)}</span>
        ${i.ack ? `<span class="small muted">acknowledged ${esc(ago(i.ack.at))}</span>` : i.resolved ? '<span class="small muted">resolved: a later run passed these tests</span>' : ""}</div>
      <span class="when" title="${esc(when(i.ts))}">${esc(ago(i.ts))}</span>
      ${!i.ack && i.resolved ? "" : `<button data-perm="cc.alerts" class="btn sm" data-one="${esc(i.id)}" data-undo="${i.ack ? 1 : 0}">${i.ack ? "Restore" : "Acknowledge"}</button>`}</div>`;
  }

  async function ack(ids, undo) {
    try {
      await api("/api/alerts/ack", { method: "POST", body: { ids, undo } });
      ids.forEach((i) => picked.delete(i));
      toast(undo ? "Alert restored" : `${ids.length} alert(s) acknowledged`, "ok");
      load();
    } catch (e) { toast(errorText(e), "bad"); }
  }

  await load();
  // alerts come from the feed and the crawls: told by the live stream (a job moved, a feed event); every 30 s without
  // it; not while alerts are picked or the person reads further down (FEA-14)
  return refreshLive(load, 30000, { notices: true, when: () => !picked.size && window.scrollY < 200 });
}

// ---------------- recent agent activity (4.1.3) ----------------

export async function activity(page, ctx) {
  let f;
  try { f = { days: "7", kind: "", app: "", status: "", ...JSON.parse(storage("qeip.activity") || "{}") }; }
  catch (e) { f = { days: "7", kind: "", app: "", status: "" }; }
  const save = () => storage("qeip.activity", JSON.stringify(f));
  page.innerHTML = `<h1>Recent agent activity</h1><p class="sub">Crawls, builds, runs, scans, recordings and checks of the selected application</p><span class="spin"></span>`;
  let d = null;
  let timer = null;
  let waitMove = () => {};

  async function load() {
    // a hidden tab asks nothing: it looks again each second, and refreshes once it shows (ARC-25)
    waitMove();
    if (document.hidden) { clearTimeout(timer); timer = setTimeout(load, 1000); return; }
    const q = new URLSearchParams({ days: f.days, limit: 200 });
    for (const k of ["kind", "status"]) if (f[k]) q.set(k, f[k]);
    try { d = await api(forApp(`/api/activity?${q}`)); }
    catch (e) { page.innerHTML = `<h1>Recent agent activity</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
    render();
    clearTimeout(timer);
    // the live stream tells when a job moves; without it, asked again in a few seconds (FEA-14)
    waitMove = whenAnyJobMoves(load, d.running.length ? (ctx.poll || 2) * 1000 : 30000);
  }

  function render() {
    page.innerHTML = `<h1>Recent agent activity</h1>
      <p class="sub">${d.total} job(s) ${f.days === "0" ? "in all" : `in the last ${esc(f.days)} day(s)`}${ctx.app ? ` for ${esc(ctx.app)}` : ""}</p>
      <div class="grid g4">${d.kinds.length ? d.kinds.map((k) => `<a class="kpi" href="#" data-kind="${esc(k.kind)}">
          <div class="l">${esc(k.word)}</div><div class="v">${k.total}</div>
          <div class="small muted">${k.DONE} done${k.FAILED ? ` · <span style="color:var(--bad-text)">${k.FAILED} failed</span>` : ""}${k.CANCELLED ? ` · ${k.CANCELLED} cancelled` : ""}${k.RUNNING + k.QUEUED ? ` · ${k.RUNNING + k.QUEUED} active` : ""}</div>
          <div class="f">${k.avg_seconds == null ? "" : `average ${esc(duration(0, k.avg_seconds))}`}</div></a>`).join("")
        : '<div class="empty" style="grid-column:1/-1">No jobs in this period.</div>'}</div>
      ${d.running.length ? `<div class="card"><h2>Running now</h2>${jobs(d.running)}</div>` : ""}
      <div class="card noprint"><div class="toolbar">
        <label class="small">Period <select data-f="days">${DAY_CHOICES.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}<option value="0">All time</option></select></label>
        <label class="small">Kind <select data-f="kind"><option value="">All</option>${d.kinds.map((k) => `<option value="${esc(k.kind)}">${esc(k.word)}</option>`).join("")}</select></label>
        <label class="small">Status <select data-f="status"><option value="">All</option>${["RUNNING", "QUEUED", "DONE", "FAILED", "CANCELLED"].map((s) => `<option>${s}</option>`).join("")}</select></label>
        <button class="btn sm right" data-refresh>Refresh</button></div></div>
      <div class="card">${jobs(d.jobs)}${d.more ? '<p class="small muted">Only the newest 200 are listed; narrow the filters to see others.</p>' : ""}</div>
`;
    for (const k of ["days", "kind", "status"]) $(`[data-f="${k}"]`, page).value = f[k];
    $$("select[data-f]", page).forEach((s) => s.addEventListener("change", () => { f[s.dataset.f] = s.value; save(); load(); }));
    $$("[data-kind]", page).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); f.kind = f.kind === a.dataset.kind ? "" : a.dataset.kind; save(); load(); }));
    $("[data-refresh]", page).addEventListener("click", load);
  }

  function jobs(list) {
    return table([
      { label: "Started", cls: "nowrap", html: (j) => `<span title="${esc(when(j.started_at || j.created_at))}">${esc(ago(j.started_at || j.created_at))}</span>` },
      { label: "Kind", value: (j) => j.kind_word },
      { label: "Application", value: (j) => j.app || "—" },
      { label: "Job", html: (j) => `<a href="${esc(j.link)}">${esc(j.title || j.kind)}</a>` },
      { label: "Status", html: (j) => `${jobPill(j)}${j.warning ? ` <span class="small" style="color:var(--warn-text)" title="The crawl ended, but some of its pages did not finish: see Crawl health">${esc(j.warning)}</span>` : ""}` },
      { label: "Result", html: (j) => jobResult(j) },
      { label: "Took", cls: "nowrap", value: (j) => j.started_at ? duration(j.started_at, j.ended_at || Date.now() / 1000) : "—" },
      { label: "By", value: (j) => j.actor || (j.params && j.params.schedule ? "schedule" : "—") },
    ], list, { empty: "No jobs match." });
  }

  await load();
  return () => { clearTimeout(timer); waitMove(); };
}
