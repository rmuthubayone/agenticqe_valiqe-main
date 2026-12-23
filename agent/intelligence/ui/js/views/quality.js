// Execution › Flakiness & quarantine (4.5.5); Insights › Execution telemetry (4.6.5) and Reports (4.6.6).

import { api, esc, ago, when, table, toast, dialog, errorText, storage, $, $$ } from "../ui.js";
import { lineChart, barChart, resultStrip } from "../charts.js";

const enc = encodeURIComponent;
const STATE_BADGE = { flaky: "warn", failing: "bad", stable: "", partial: "warn", "too few": "" };
const pct = (v) => (v == null ? "—" : `${v}%`);

function scopeSelect(ctx) {
  return `<label class="small">Tests of <select data-scope><option value="app">${esc(ctx.app || "the active application")}</option><option value="all">all applications of this project</option></select></label>`;
}

// ---------------- flakiness & quarantine (4.5.5) ----------------

export async function flaky(page, ctx) {
  let scope = (ctx.app && storage("qeip.flaky.scope")) || (ctx.app ? "app" : "all");
  const open = new Set();
  let d = null;
  page.innerHTML = `<h1>Flakiness &amp; quarantine</h1><p class="sub">Tests whose result changes while the test does not</p><span class="spin"></span>`;

  async function load() {
    try { d = await api(`/api/flaky${scope === "app" && ctx.app ? `?app=${enc(ctx.app)}` : ""}`); }
    catch (e) { page.innerHTML = `<h1>Flakiness &amp; quarantine</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
    render();
  }

  function render() {
    const c = d.counts;
    page.innerHTML = `<h1>Flakiness &amp; quarantine</h1>
      <p class="sub">Each test's latest ${d.window} live runs since its last successful build (a rebuild starts again, so a fix is not taken for flakiness)</p>
      <div class="grid g4">
        <div class="kpi"><div class="l">Flaky</div><div class="v" style="color:${c.flaky ? "var(--warn)" : "inherit"}">${c.flaky}</div><div class="small muted">passed and failed</div></div>
        <div class="kpi"><div class="l">Failing</div><div class="v" style="color:${c.failing ? "var(--bad)" : "inherit"}">${c.failing}</div><div class="small muted">every run failed</div></div>
        <div class="kpi"><div class="l">Stable</div><div class="v">${c.stable}</div><div class="small muted">every run passed in full${c.partial ? ` · ${esc(c.partial)} passed only some steps` : ""}</div></div>
        <div class="kpi"><div class="l">In quarantine</div><div class="v">${c.quarantined}</div></div>
        ${d.too_few && d.too_few.tests ? `<div class="kpi"><div class="l">Too few runs</div><div class="v">${esc(d.too_few.tests)}</div><div class="small muted">fewer than ${esc(d.min_runs)} live runs: run ${esc(d.too_few.more_runs)} more time${d.too_few.more_runs === 1 ? "" : "s"}</div></div>` : ""}</div>
      <div class="card noprint"><div class="toolbar">${ctx.app ? scopeSelect(ctx) : ""}<button class="btn sm right" data-refresh>Refresh</button></div></div>
      <div class="card">${table([
        { label: "Test", html: (r) => `<a href="#" data-open="${esc(r.test)}">${esc(r.test)}</a>${r.quarantine ? ' <span class="badge warn">quarantined</span>' : ""}` },
        { label: "State", html: (r) => `<span class="badge ${STATE_BADGE[r.state]}">${esc(r.state)}</span>` },
        { label: "Runs (oldest → newest)", html: (r) => r.results.length ? resultStrip(r.results, "#/exec/runs/") : '<span class="muted small">no live run since its build</span>' },
        { label: "Flakiness", html: (r) => r.score == null ? "—" : `${r.score}%<div class="small muted">${r.flips} change(s)</div>` },
        { label: "Failed", value: (r) => r.runs ? `${r.fails} of ${r.runs}` : "—" },
        { label: "Pattern", html: (r) => `<span class="small">${esc(r.pattern || "")}</span>` },
        { label: "", html: (r) => r.quarantine
            ? `<button data-perm="exec.quarantine" class="btn sm ${r.suggest === "release" ? "primary" : ""}" data-release="${esc(r.test)}">Release</button>${r.suggest === "release" ? `<div class="small muted">last ${d.release_after} runs passed</div>` : ""}`
            : `<button data-perm="exec.quarantine" class="btn sm ${r.suggest === "quarantine" ? "primary" : ""}" data-quarantine="${esc(r.test)}">Quarantine</button>${r.suggest === "quarantine" ? `<div class="small muted">suggested (≥ ${d.quarantine_score}%)</div>` : ""}` },
      ], d.tests, { empty: "No tests.", rowAttr: (r) => `data-row="${esc(r.test)}"` })}</div>
      <div data-details></div>
      ${d.orphans && d.orphans.length ? `<div class="note">In quarantine but no longer a test case: ${d.orphans.map((t) => `${esc(t)} <button data-perm="exec.quarantine" class="btn sm" data-release="${esc(t)}">Release</button>`).join(" ")}</div>` : ""}
      <p class="small muted">Flakiness = result changes between consecutive runs / (runs − 1). Only live runs count; dry runs say nothing about the application.
        A quarantined test is left out of a run of all tests (the run form can include it) and does not count as a failure.
        Thresholds: Settings › Flakiness &amp; quarantine.</p>`;
    const sc = $("[data-scope]", page);
    if (sc) { sc.value = scope; sc.addEventListener("change", () => { scope = sc.value; storage("qeip.flaky.scope", scope); load(); }); }
    $("[data-refresh]", page).addEventListener("click", load);
    $$("[data-open]", page).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); open.has(a.dataset.open) ? open.delete(a.dataset.open) : open.add(a.dataset.open); details(); }));
    $$("[data-quarantine]", page).forEach((b) => b.addEventListener("click", () => quarantine(b.dataset.quarantine)));
    $$("[data-release]", page).forEach((b) => b.addEventListener("click", () => release(b.dataset.release)));
    details();
  }

  function details() {
    const rows = d.tests.filter((r) => open.has(r.test));
    $("[data-details]", page).innerHTML = rows.map((r) => `<div class="card"><h2>${esc(r.test)}</h2>
      ${r.quarantine ? `<div class="note warn">In quarantine since ${esc(when(r.quarantine.at))} (${esc(r.quarantine.by || "")}): ${esc(r.quarantine.reason)}</div>` : ""}
      <p class="small muted">${r.all_runs} live run(s) since its last build${r.since_build ? ` (${esc(when(r.since_build))})` : ""}; the latest ${r.runs} are judged.</p>
      ${r.failures.length ? table([
        { label: "When", html: (f) => `<a href="#/exec/runs/${esc(f.job)}">${esc(when(f.at))}</a>` },
        { label: "Step", value: (f) => f.step ?? "—" },
        { label: "Page", value: (f) => f.page || "—" },
        { label: "Cause", value: (f) => f.category || "—" },
        { label: "Message", html: (f) => `<span class="small" style="word-break:break-word">${esc(f.message)}</span>` }], r.failures)
        : '<p class="small muted">No failure in the judged runs.</p>'}
      <p class="small"><a href="#/exec/results/${enc(r.test)}">Latest result →</a></p></div>`).join("");
  }

  function quarantine(test) {
    const dlg = dialog(`<h2>Quarantine ${esc(test)}</h2>
      <p class="small muted">It will be left out of runs of all tests until it is released.</p>
      <label style="display:block">Why<textarea data-reason rows="3" style="width:100%" placeholder="e.g. times out on the size list one run in three; ticket QE-123"></textarea></label>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>Quarantine</button><button class="btn" data-cancel>Cancel</button></div>`);
    const root = dlg.el;
    $("[data-cancel]", root).addEventListener("click", () => dlg.close());
    $("[data-ok]", root).addEventListener("click", async () => {
      try {
        await api(`/api/flaky/${enc(test)}/quarantine`, { method: "POST", body: { reason: $("[data-reason]", root).value } });
        dlg.close(); toast(`${test} is in quarantine`, "ok"); load();
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }

  async function release(test) {
    try { await api(`/api/flaky/${enc(test)}/release`, { method: "POST", body: {} }); toast(`${test} released`, "ok"); load(); }
    catch (e) { toast(errorText(e), "bad"); }
  }

  await load();
}

// ---------------- execution telemetry (4.6.5) ----------------

const PERIODS = [["7", "7 days"], ["30", "30 days"], ["90", "90 days"], ["0", "All time"]];

export async function telemetry(page, ctx) {
  let f;
  try { f = { scope: ctx.app ? "app" : "all", days: "30", mode: "live", ...JSON.parse(storage("qeip.telemetry") || "{}") }; }
  catch (e) { f = { scope: ctx.app ? "app" : "all", days: "30", mode: "live" }; }
  if (!ctx.app) f.scope = "all";
  page.innerHTML = `<h1>Execution telemetry</h1><p class="sub">How test execution develops over time</p><span class="spin"></span>`;

  async function load() {
    const q = new URLSearchParams({ days: f.days, mode: f.mode });
    if (f.scope === "app" && ctx.app) q.set("app", ctx.app);
    let t;
    try { t = await api(`/api/telemetry?${q}`); }
    catch (e) { page.innerHTML = `<h1>Execution telemetry</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
    render(t);
  }

  function render(t) {
    const tt = t.totals, days = t.days_rows, labels = days.map((d) => d.day.slice(5));
    const maxS = Math.max(10, ...days.map((d) => d.avg_test_s || 0));
    const group = (title, rows, first, extra = []) => `<div class="card"><h2>${esc(title)}</h2>${table([
      { label: first, html: (r) => esc(r.key) + (r.page_type ? `<div class="small muted">${esc(r.page_type)}</div>` : "") },
      { label: "Failed", value: (r) => r.failures },
      { label: "Not built", value: (r) => r.not_ran },
      { label: "Runs", value: (r) => r.jobs },
      ...extra,
      { label: "Tests", html: (r) => `<span class="small">${r.tests.map((x) => `<a href="#/exec/results/${enc(x)}">${esc(x)}</a>`).join(", ")}</span>` }], rows,
      { empty: "No failed step in this period." })}</div>`;
    page.innerHTML = `<h1>Execution telemetry</h1>
      <p class="sub">${tt.tests} test run(s) in ${tt.jobs} run(s)${tt.first ? `, ${esc(when(tt.first))} – ${esc(when(tt.last))}` : ""}</p>
      <div class="card noprint"><div class="toolbar">
        ${ctx.app ? scopeSelect(ctx) : ""}
        <label class="small">Period <select data-f="days">${PERIODS.map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
        <label class="small">Runs <select data-f="mode"><option value="live">Live</option><option value="dry">Dry runs</option><option value="all">Live and dry</option></select></label></div></div>
      <div class="grid g4">
        <div class="kpi"><div class="l">Tests passed</div><div class="v">${pct(tt.pass_rate)}</div><div class="small muted">${tt.passed} of ${tt.tests} test runs</div></div>
        <div class="kpi"><div class="l">Steps passed</div><div class="v">${pct(tt.step_pass_rate)}</div><div class="small muted">of executed steps</div></div>
        <div class="kpi"><div class="l">Failed steps</div><div class="v">${tt.failed_steps}</div><div class="small muted">failed · ${tt.not_ran_steps} not built · ${t.causes.length} cause(s)</div></div>
        <div class="kpi"><div class="l">Average test time</div><div class="v">${tt.avg_test_s == null ? "—" : `${tt.avg_test_s}s`}</div></div></div>
      ${days.length ? `<div class="grid g2">
        <div class="card"><h2>Pass rate per day</h2>${lineChart(labels, [
          { name: "Tests passed", color: "var(--ok)", values: days.map((d) => d.pass_rate) },
          { name: "Steps passed", color: "var(--accent)", values: days.map((d) => d.step_pass_rate) }], { title: "Pass rate per day" })}</div>
        <div class="card"><h2>Test runs per day</h2>${barChart(labels, [
          { name: "Passed", color: "var(--ok)", values: days.map((d) => d.passed) },
          { name: "Failed", color: "var(--bad)", values: days.map((d) => d.failed) },
          { name: "Other", color: "var(--idle)", values: days.map((d) => d.tests - d.passed - d.failed) }], { title: "Test runs per day" })}</div>
        <div class="card"><h2>Average test time per day</h2>${lineChart(labels, [
          { name: "Seconds per test", color: "var(--purple)", values: days.map((d) => d.avg_test_s) }], { max: Math.ceil(maxS * 1.1), unit: "s", title: "Average test time" })}</div>
        <div class="card"><h2>Failure causes</h2>${t.causes.length ? table([
          { label: "Cause", value: (r) => r.key }, { label: "Failed", value: (r) => r.failures },
          { label: "Not built", value: (r) => r.not_ran },
          { label: "Tests", value: (r) => r.tests.join(", ") }], t.causes) : '<div class="empty">No failed step in this period.</div>'}</div></div>`
        : `<div class="empty">No ${f.mode === "all" ? "" : f.mode + " "}runs in this period.</div>`}
      ${t.tests.length ? `<div class="card"><h2>Tests</h2>${table([
        { label: "Test", html: (r) => `<a href="#/exec/results/${enc(r.test)}">${esc(r.test)}</a>` },
        { label: "Runs", html: (r) => resultStrip(r.strip, "#/exec/runs/") },
        { label: "Pass rate", value: (r) => pct(r.pass_rate) },
        { label: "Average", value: (r) => r.avg_s == null ? "—" : `${r.avg_s}s` },
        { label: "Last", html: (r) => r.last_s == null ? "—" : `${r.last_s}s${r.slower_pct != null && Math.abs(r.slower_pct) >= 20 ? ` <span class="small" style="color:${r.slower_pct > 0 ? "var(--bad)" : "var(--ok)"}">${r.slower_pct > 0 ? "+" : ""}${r.slower_pct}%</span>` : ""}` },
        { label: "Last run", value: (r) => ago(r.last_at) }], t.tests)}</div>` : ""}
      ${t.steps.length ? `<div class="card"><h2>Steps that fail most</h2>${table([
        { label: "Test · step", html: (r) => `<a href="#/exec/results/${enc(r.test)}">${esc(r.key)}</a><div class="small muted">${esc(r.step_text || "")}</div>` },
        { label: "Result", value: (r) => (r.result || "FAIL").replace(/_/g, " ") },
        { label: "Failed", value: (r) => r.failures },
        { label: "Not built", value: (r) => r.not_ran },
        { label: "Page", value: (r) => r.page || "—" },
        { label: "Last message", html: (r) => `<span class="small" style="word-break:break-word">${esc(r.message)}</span>${r.at ? `<div class="small muted">${esc(ago(r.at))}</div>` : ""}` }], t.steps)}</div>` : ""}
      ${tt.failed_steps || tt.not_ran_steps ? `<div class="grid g2">${group("Failures per page type", t.page_types, "Page type")}${group("Failures per flow", t.flows, "Flow")}</div>
        ${group("Failures per page", t.pages, "Page")}` : ""}
      <p class="small muted">From the runs in the ledger: a test run is one test in one run. Step pass rate = PASS / executed steps (PASS, FAIL, WARN).
        Pages are the crawled pages the failed steps were on; flows are the crawl config's journeys and the recordings whose pages include that page.
        Causes come from the triage rules (Execution › Failure triage).</p>`;
    const sc = $("[data-scope]", page);
    if (sc) { sc.value = f.scope; sc.addEventListener("change", () => { f.scope = sc.value; save(); load(); }); }
    for (const k of ["days", "mode"]) {
      const s = $(`[data-f="${k}"]`, page);
      s.value = f[k];
      s.addEventListener("change", () => { f[k] = s.value; save(); load(); });
    }
  }
  const save = () => storage("qeip.telemetry", JSON.stringify(f));
  await load();
}

// ---------------- reports (4.6.6) ----------------

export async function reports(page, ctx) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  const env = ctx.env || "default";
  page.innerHTML = `<h1>Reports</h1><p class="sub">${esc(app)} · ${esc(env)}</p><span class="spin"></span>`;
  let files;
  try { files = await api(`/api/reports?app=${enc(app)}`); }
  catch (e) { page.innerHTML = `<h1>Reports</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  const mine = files.filter((x) => x.name.startsWith(`release-${app}-${env}-`));
  page.innerHTML = `<h1>Reports</h1>
    <p class="sub">The written reports of ${esc(app)} in ${esc(env)}.</p>
    <div class="toolbar noprint"><button data-perm="ins.view" class="btn primary" data-write>Write report</button></div>
    <div class="card"><h2>Reports</h2>${mine.length ? table([
      { label: "Written", value: (x) => when(x.at) },
      { label: "", html: (x) => `<a href="/api/reports/${enc(x.name)}" target="_blank" rel="noopener">Open</a> · <a href="/api/reports/${enc(x.name)}?download=1">HTML</a>${x.pdf ? ` · <a href="/api/reports/${enc(x.pdf)}?download=1">PDF</a>` : ""}` }], mine.slice(0, 20))
      : '<div class="empty">No report written yet.</div>'}
      <p class="small muted">A report is one HTML file, with the same as a PDF: live execution of the last days (Settings › Reports), failure causes and test stability.
        To write one on a schedule, add a schedule of kind "report" for ${esc(app)} in <a href="#/admin/settings">Settings › Schedules</a>.</p></div>`;
  $("[data-write]", page).addEventListener("click", async () => {
    try {
      const r = await api("/api/reports", { method: "POST", body: { app, env } });
      toast("Report written", "ok");
      window.open(`/api/reports/${enc(r.name)}`, "_blank", "noopener");
      reports(page, ctx);
    } catch (e) { toast(errorText(e), "bad"); }
  });
}
