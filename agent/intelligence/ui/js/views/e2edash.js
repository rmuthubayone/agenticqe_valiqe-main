// The Scenario Builder's Dashboard, in both editions (full VALIQE: Automation Scenario Builder › Scenario dashboard;
// the Scenario Builder edition: Dashboard): execution metrics of the scenario folder's runs, from
// GET /api/e2e/dashboard (e2e/metrics.py). Filters: period, scenario, live or dry runs (kept in this browser).

import { api, esc, table, secs, storage } from "../ui.js";
import { lineChart, barChart } from "../charts.js";
import { links } from "./e2e.js";

const enc = encodeURIComponent;
const PERIODS = [["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last 12 months"], ["0", "Every run"]];
const MODES = [["live", "Live runs"], ["dry", "Dry runs"], ["all", "Live and dry"]];
const RESULT = { PASS: ["ok", "Passed"], FAIL: ["bad", "Failed"], STOPPED: ["", "Stopped"] };
const COLOR = { PASS: "var(--ok)", FAIL: "var(--bad)", STOPPED: "var(--idle)" };
const pct = (v) => (v == null ? "—" : `${v}%`);
const day = (iso, weekly) => {
  const d = new Date(`${iso}T00:00:00`);
  const text = d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  return weekly ? `w/c ${text}` : text;
};
const nowrap = (text) => `<span style="white-space:nowrap">${esc(text)}</span>`;
const at = (iso) => new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
const badge = (status) => `<span class="badge ${RESULT[status] ? RESULT[status][0] : ""}">${esc(RESULT[status] ? RESULT[status][1] : status)}</span>`;
const scenarioLink = (name) => `<a href="${links().scenario}/${enc(name)}">${esc(name)}</a>`;
// a file of the Results folder (a run's screenshot): its link, each part of the path encoded
const resultLink = (path, text) => (path ? `<a href="${links().api}/results/${path.split("/").map(enc).join("/")}" target="_blank" rel="noopener">${esc(text)}</a>` : "");

// the change since the period before: better is green, worse red (for run time, lower is better)
// (none when the period before had no run; the number of runs is neither better nor worse)
function change(now, before, days, { unit = "", lowerIsBetter = false, points = false, neutral = false } = {}) {
  if (now == null || before == null || !days) return "";
  const since = `the ${days} days before`;
  const diff = Math.round((now - before) * 10) / 10;
  if (!diff) return `<div class="d">same as ${since}</div>`;
  const better = lowerIsBetter ? diff < 0 : diff > 0;
  const text = points ? `${Math.abs(diff)} pts` : unit === "s" ? secs(Math.abs(diff)) : `${Math.abs(diff)}${unit}`;
  return `<div class="d ${neutral ? "" : better ? "up" : "down"}">${diff > 0 ? "▲" : "▼"} ${text} vs ${since}</div>`;
}

// the last runs of a scenario, oldest first: a square each (the colour has its result in the tooltip and the table)
function strip(items, name) {
  return `<a href="#/asb/runs/scenario/${enc(name)}" class="strip" aria-label="Run history of ${esc(name)}">${items.map((r) =>
    `<span style="display:inline-block;width:10px;height:14px;border-radius:2px;margin-right:2px;background:${COLOR[r.result] || "var(--idle)"}"
      title="${esc(`${RESULT[r.result] ? RESULT[r.result][1] : r.result} · ${at(r.at)}${r.seconds != null ? ` · ${secs(r.seconds)}` : ""}`)}"></span>`).join("")}</a>`;
}

function meter(rate) {
  if (rate == null) return "—";
  return `<span style="display:inline-flex;align-items:center;gap:8px"><span class="bar" style="width:90px;display:inline-block">
    <i style="width:${rate}%;background:var(--ok)"></i></span>${pct(rate)}</span>`;
}

function filters(d, f) {
  const opt = (pairs, value) => pairs.map(([v, l]) => `<option value="${esc(v)}"${String(v) === String(value) ? " selected" : ""}>${esc(l)}</option>`).join("");
  return `<div class="card noprint"><div class="toolbar">
    <label class="small">Period <select data-f="days">${opt(PERIODS, f.days)}</select></label>
    <label class="small">Scenario <select data-f="scenario">${opt([["", "Every scenario"], ...d.scenario_names.map((n) => [n, n])], f.scenario)}</select></label>
    <label class="small">Runs <select data-f="mode">${opt(MODES, f.mode)}</select></label></div></div>`;
}

function kpis(d) {
  const t = d.totals, b = d.before && d.before.runs ? d.before : null, days = d.period.days;
  return `<div class="grid g4">
    <div class="card kpi"><div class="l">Runs</div><div class="v">${t.runs}</div>
      <div class="small muted">${t.passed} passed · ${t.failed} failed${t.stopped ? ` · ${t.stopped} stopped` : ""}</div>${change(t.runs, b && b.runs, days, { neutral: true })}</div>
    <div class="card kpi"><div class="l">Runs passed</div><div class="v">${pct(t.pass_rate)}</div>
      <div class="small muted">every step it ran passed</div>${change(t.pass_rate, b && b.pass_rate, days, { points: true })}</div>
    <div class="card kpi"><div class="l">Steps passed</div><div class="v">${pct(t.step_pass_rate)}</div>
      <div class="small muted">${t.steps_passed} of ${t.steps} steps run</div>${change(t.step_pass_rate, b && b.step_pass_rate, days, { points: true })}</div>
    <div class="card kpi"><div class="l">Average run time</div><div class="v">${secs(t.avg_s)}</div>
      <div class="small muted">${secs(t.total_s)} in all · ${t.scenarios} scenario${t.scenarios === 1 ? "" : "s"}</div>${change(t.avg_s, b && b.avg_s, days, { unit: "s", lowerIsBetter: true })}</div></div>`;
}

function charts(d) {
  const weekly = d.period.weekly;
  const labels = d.trend.map((x) => day(x.day, weekly));
  const minutes = d.trend.map((x) => (x.avg_s == null ? null : Math.round(x.avg_s / 6) / 10));
  const top = Math.max(1, ...minutes.filter((v) => v != null));
  const per = weekly ? "week" : "day";
  return `<div class="grid g2">
    <div class="card"><h2>Runs per ${per}</h2>${barChart(labels, [
      { name: "Passed", color: COLOR.PASS, values: d.trend.map((x) => x.passed) },
      { name: "Failed", color: COLOR.FAIL, values: d.trend.map((x) => x.failed) },
      { name: "Stopped", color: COLOR.STOPPED, values: d.trend.map((x) => x.stopped) }], { title: `Runs per ${per}` })}</div>
    <div class="card"><h2>Average run time per ${per}</h2>${lineChart(labels, [
      { name: "Minutes per run", color: "var(--purple)", values: minutes }],
      { max: Math.ceil(top * 1.1), unit: " min", title: `Average run time per ${per}` })}</div></div>`;
}

function tables(d) {
  const scenarios = table([
    { label: "Scenario", html: (r) => scenarioLink(r.scenario) },
    { label: "Last runs", html: (r) => strip(r.strip, r.scenario) },
    { label: "Runs", value: (r) => r.runs },
    { label: "Passed", html: (r) => meter(r.pass_rate) },
    { label: "Average time", value: (r) => secs(r.avg_s) },
    { label: "Last run", html: (r) => `${badge(r.last_status)} <span class="small muted" style="white-space:nowrap">${esc(at(r.last_at))} · ${esc(secs(r.last_s))}</span>` }],
  d.scenarios);
  const frameworks = table([
    { label: "Framework", value: (r) => r.framework },
    { label: "Steps run", value: (r) => r.steps },
    { label: "Failed", value: (r) => r.failed },
    { label: "Passed", html: (r) => meter(r.pass_rate) },
    { label: "Average step", value: (r) => secs(r.avg_s) }], d.frameworks, { empty: "No step ran in this period." });
  // a step by its name, not its id (owner, 9 Dec); the id only for a step with no name
  const step = (r) => `${esc(r.title || r.step)}
    <div class="small muted">${esc(r.scenario)} · ${esc(r.framework)}</div>`;
  const failing = table([
    { label: "Step", html: step },
    { label: "Failed", html: (r) => nowrap(`${r.failures} of ${r.runs}`) },
    { label: "Last reason", html: (r) => `<span class="small" style="word-break:break-word">${esc(r.last_reason || "—")}</span>
      <div class="small muted">${esc(at(r.last_at))}${r.last_screenshot ? ` · ${resultLink(r.last_screenshot, "screenshot")}` : ""}</div>` }], d.failing, { empty: "No step failed in this period." });
  const slowest = table([
    { label: "Step", html: step },
    { label: "Average", value: (r) => secs(r.avg_s) },
    { label: "Longest", value: (r) => secs(r.max_s) },
    { label: "Runs", value: (r) => r.runs }], d.slowest, { empty: "No step times in this period." });
  const recent = table([
    { label: "Started", html: (r) => nowrap(at(r.started)) },
    { label: "Scenario", html: (r) => scenarioLink(r.scenario) + (r.dry ? ' <span class="badge">dry run</span>' : "") },
    { label: "Result", html: (r) => badge(r.status) + (r.failure ? `<div class="small" style="word-break:break-word;max-width:420px">${r.failure.title || r.failure.step ? `${esc(r.failure.title || r.failure.step)}: ` : ""}${esc(r.failure.reason || "")}${r.failure.screenshot ? ` · ${resultLink(r.failure.screenshot, "screenshot")}` : ""}</div>` : "") },
    { label: "Steps run", value: (r) => r.steps },
    { label: "Failed", value: (r) => r.failed },
    { label: "Time", html: (r) => nowrap(secs(r.seconds)) }], d.recent);
  return `<div class="card"><h2>Scenarios</h2>${scenarios}</div>
    <div class="card"><h2>Frameworks</h2>${frameworks}</div>
    <div class="grid g2">
      <div class="card"><h2>Steps that fail most</h2>${failing}</div>
      <div class="card"><h2>Slowest steps</h2>${slowest}</div></div>
    <div class="card"><h2>Last runs</h2>${recent}<p class="small" style="margin-bottom:0"><a href="#/runs">Open Scenario runs</a></p></div>`;
}

export async function dashboardPage(page) {
  const f = { days: storage("e2e.dash.days") || "30", scenario: storage("e2e.dash.scenario") || "", mode: storage("e2e.dash.mode") || "live" };
  page.innerHTML = '<h1>Dashboard</h1><p class="sub">Execution metrics of this folder\'s scenario runs</p><span class="spin"></span>';
  async function load() {
    const d = await api(`${links().api}/dashboard?days=${enc(f.days)}&scenario=${enc(f.scenario)}&mode=${enc(f.mode)}`);
    if (f.scenario && !d.scenario_names.includes(f.scenario)) {      // a scenario renamed or deleted since
      f.scenario = "";
      storage("e2e.dash.scenario", "");
      return load();
    }
    const p = d.period;
    const span = p.days ? `${day(p.from)} – ${day(p.to)}` : `every run since ${day(p.from)}`;
    page.innerHTML = `<h1>Dashboard</h1>
      <p class="sub">Execution metrics of ${f.scenario ? esc(f.scenario) : "this folder's scenario runs"}, ${esc(span)}</p>
      ${filters(d, f)}
      ${d.totals.runs ? `<div class="grid">${kpis(d) + charts(d) + tables(d)}</div>`
        : `<div class="card"><div class="empty">No ${f.mode === "all" ? "" : f.mode === "dry" ? "dry " : "live "}runs in this period.
            Run a scenario from its Run tab, or choose a longer period.</div></div>`}
      <p class="small muted">From the runs in the Results folder. A run passed when every step it ran passed; steps left out
        (left out of the runs, or before the step a run started from) and steps not run after a failure count in neither rate.
        ${p.days ? "The change is against the same number of days before." : ""}</p>`;
    for (const sel of page.querySelectorAll("[data-f]")) {
      sel.addEventListener("change", () => {
        f[sel.dataset.f] = sel.value;
        storage(`e2e.dash.${sel.dataset.f}`, sel.value);
        load().catch(fail);
      });
    }
  }
  const fail = (e) => { page.innerHTML = `<h1>Dashboard</h1><div class="card"><div class="note bad">${esc(e.message || e)}</div></div>`; };
  await load().catch(fail);
}
