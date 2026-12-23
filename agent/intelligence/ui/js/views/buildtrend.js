// Build trend: builds over time - faster, cheaper, better?

import { api, esc, day, secs, table, toast, errorText, $, forApp, storage } from "../ui.js";
import { lineChart, barChart } from "../charts.js";
import { KIND_ROUTE, stageName } from "./jobshared.js";
import { drawLearning } from "./learning.js";

// ---------------- build trend ----------------

const pct = (v) => (v == null ? "—" : `${v}%`);

const dayLabel = (iso, by) => {
  const s = String(day(new Date(`${iso}T00:00:00`)));
  return by === "week" ? `wk ${s}` : s;
};

// Builds over time (GET /api/build/trend): are they getting faster, cheaper, better?
export async function buildTrend(page) {
  const by = storage("qeip.build.trend.by") || "day";
  const days = storage("qeip.build.trend.days") || "0";
  page.innerHTML = `<p><a href="${KIND_ROUTE.build}">← All builds</a></p>
    <div class="toolbar"><h1 style="margin:0">Build trend</h1>
      <label class="right">Per<select data-by><option value="day">day</option><option value="week">week</option></select></label>
      <label>Period<select data-days><option value="0">all builds</option><option value="14">last 14 days</option><option value="30">last 30 days</option><option value="90">last 90 days</option></select></label></div>
    <p class="sub">One row per test built. Each build is judged by the run that was started after that build, and only by that one. Steps found, model use and time are shown per stage, for the local model and for Claude.</p>
    <div data-tr><span class="spin"></span></div>
    <div class="card" data-learning><span class="spin"></span></div>`;
  $("[data-by]", page).value = by;
  $("[data-days]", page).value = days;
  const draw = async () => {
    const b = $("[data-by]", page).value, n = $("[data-days]", page).value;
    storage("qeip.build.trend.by", b);
    storage("qeip.build.trend.days", n);
    const d = await api(forApp(`/api/build/trend?by=${b}&days=${n}`));
    const box = $("[data-tr]", page);
    drawLearning($("[data-learning]", page), b, n).catch((err) => { $("[data-learning]", page).innerHTML = `<p class="small muted">The learning measure could not be read: ${esc(errorText(err))}</p>`; });
    const ps = d.periods, t = d.total;
    if (!ps.length) { box.innerHTML = '<div class="empty">No finished builds in this period.</div>'; return; }
    const labels = ps.map((p) => dayLabel(p.start, b));
    const other = (p) => Object.entries(p.stage_median).filter(([s]) => s !== "plan" && s !== "locate").reduce((a, [, v]) => a + (v || 0), 0);
    const maxCalls = Math.max(1, ...ps.map((p) => Math.max(p.local_calls || 0, p.claude_calls || 0)));
    const reasons = Object.entries(t.plan_reasons).sort((x, y) => y[1] - x[1]);
    box.innerHTML = `<div class="grid g4">
        <div class="kpi"><div class="l">Test builds</div><div class="v">${t.builds}</div><div class="small muted">${t.failed} failed to build</div></div>
        <div class="kpi"><div class="l">Passed the run after them</div><div class="v">${t.pass_share == null ? "—" : `${t.pass_share}%`}</div><div class="small muted">${t.passed} of ${t.with_run} that ran</div></div>
        <div class="kpi"><div class="l">Median build time</div><div class="v">${t.median_seconds == null ? "—" : esc(secs(t.median_seconds))}</div><div class="small muted">Plan steps ${t.stage_median.plan == null ? "—" : esc(secs(t.stage_median.plan))} of it</div></div>
        <div class="kpi"><div class="l">Steps found on the page</div><div class="v">${pct(t.steps_located_share)}</div><div class="small muted">${esc(t.steps_located)} of ${esc(t.steps_need)} steps that need an element</div></div>
        <div class="kpi"><div class="l">Model calls</div><div class="v">${esc(t.model_totals.calls)}</div><div class="small muted">${esc(t.model_totals.failed)} failed · ${esc(t.model_totals.tokens)} tokens · ${esc(secs(t.model_totals.seconds))}</div></div>
        <div class="kpi"><div class="l">Plan steps reused</div><div class="v">${t.plan_ran + t.plan_reused ? `${Math.round(100 * t.plan_reused / (t.plan_ran + t.plan_reused))}%` : "—"}</div><div class="small muted">${t.plan_reused} of ${t.plan_ran + t.plan_reused} builds</div></div></div>
      <div class="grid g2">
        <div class="card"><h2>Test builds by verdict</h2>${barChart(labels, [
          { name: "Passed", color: "var(--ok)", values: ps.map((p) => p.passed) },
          { name: "Run failed", color: "var(--bad)", values: ps.map((p) => p.run_failed) },
          { name: "Build failed", color: "var(--warn)", values: ps.map((p) => p.failed) },
          { name: "Other", color: "var(--idle)", values: ps.map((p) => p.builds - p.passed - p.run_failed - p.failed) }], { title: "Test builds by verdict" })}</div>
        <div class="card"><h2>Passed the run after them</h2>${lineChart(labels, [
          { name: "Passed, of builds that ran", color: "var(--ok)", values: ps.map((p) => p.pass_share) }], { title: "Passed after build" })}</div>
        <div class="card"><h2>Median time by stage</h2>${barChart(labels, [
          { name: "Plan steps", color: "var(--accent)", values: ps.map((p) => p.stage_median.plan || 0) },
          { name: "Find elements", color: "var(--purple)", values: ps.map((p) => p.stage_median.locate || 0) },
          { name: "other stages", color: "var(--idle)", values: ps.map((p) => Math.round(other(p) * 10) / 10) }], { unit: "s", title: "Median time by stage" })}</div>
        <div class="card"><h2>Model calls per build</h2>${lineChart(labels, [
          { name: "Local model", color: "var(--accent)", values: ps.map((p) => p.local_calls) },
          { name: "Claude", color: "var(--purple)", values: ps.map((p) => p.claude_calls) }], { max: Math.ceil(maxCalls * 1.1), unit: "", title: "Model calls per build" })}</div></div>
      <div class="grid g2">
        <div class="card"><h2>Steps found on the page</h2>${lineChart(labels, [
          { name: "Found, of steps that need an element", color: "var(--ok)", values: ps.map((p) => p.steps_located_share) }], { title: "Steps found" })}</div>
        <div class="card"><h2>Model use per stage</h2>${table([
          { label: "Stage", value: (r) => stageName(r.stage) },
          { label: "Model", value: (r) => (r.backend === "claude" ? "Claude" : "Local model") },
          { label: "Calls", cls: "num", value: (r) => r.calls }, { label: "Failed", cls: "num", value: (r) => r.failed },
          { label: "Tokens", cls: "num", value: (r) => r.tokens }, { label: "Seconds", cls: "num", value: (r) => r.seconds },
        ], t.model, { empty: "No model use was recorded for these builds." })}
          <p class="small muted">The figures of the Usage screen, for these builds.</p></div></div>
      <div class="card"><h2>Why Plan steps ran again</h2>${reasons.length ? table([
          { label: "Reason", value: ([r]) => r }, { label: "Builds", cls: "num", value: ([, n]) => n }], reasons)
        : `<p class="small muted">${t.plan_ran ? "Builds before 26 Oct do not record why the plan ran again." : "The plan was reused every time."}</p>`}</div>
      <div class="card"><h2>Per ${b}</h2>${table([
        { label: b === "week" ? "Week of" : "Day", cls: "nowrap", value: (p) => dayLabel(p.start, b).replace(/^wk /, "") },
        { label: "Test builds", cls: "num", value: (p) => p.builds },
        { label: "Passed / ran", cls: "num", value: (p) => `${p.passed} / ${p.with_run}` },
        { label: "Median time", cls: "nowrap", value: (p) => p.median_seconds == null ? "—" : secs(p.median_seconds) },
        { label: "Plan steps", cls: "nowrap", value: (p) => p.stage_median.plan == null ? "—" : secs(p.stage_median.plan) },
        { label: "Plan steps ran / reused", cls: "num", value: (p) => `${p.plan_ran} / ${p.plan_reused}` },
        { label: "Local calls", cls: "num", value: (p) => p.local_calls ?? "—" },
        { label: "Claude calls", cls: "num", value: (p) => p.claude_calls ?? "—" },
        { label: "Steps found", cls: "num", value: (p) => pct(p.steps_located_share) },
        { label: "Model calls (failed)", cls: "num", value: (p) => `${esc(p.model_totals.calls)} (${esc(p.model_totals.failed)})` },
        { label: "Tokens", cls: "num", value: (p) => p.model_totals.tokens },
        { label: "Model seconds", cls: "num", value: (p) => p.model_totals.seconds },
      ], [...ps].reverse())}</div>`;
  };
  const change = (e) => { if (e.target.matches("[data-by], [data-days]")) draw().catch((err) => toast(errorText(err), "bad")); };
  page.addEventListener("change", change);
  await draw();
  return () => page.removeEventListener("change", change);   // #page stays: the next screen must not get it
}
