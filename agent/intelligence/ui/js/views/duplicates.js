// Automation Build: duplicate tests (4.4.5) - pairs and groups of tests that do the same, to choose which to keep.

import { api, esc, pill, when, table, errorText, $, forApp } from "../ui.js";
import { KIND_ROUTE } from "./jobs.js";

const enc = encodeURIComponent;

// ---------------- duplicate tests (4.4.5) ----------------

const KIND = { exact: "Exact duplicate", same_flow: "Same flow, different data", near: "Near duplicate",
  same_intent: "Same intent", overlap: "Shared steps" };

// A test's build and latest run (GET /api/duplicates "status"), to choose which one to keep.
function testState(st) {
  if (!st) return "";
  const run = st.last_run;
  return `${st.published ? `<span class="badge file" title="built ${esc(when(st.built_at))}">built</span>` : '<span class="badge">not built</span>'}
    ${run ? `<a href="${KIND_ROUTE.run}/${esc(run.job)}" title="last run ${esc(when(run.at))}">${pill(run.result)}</a>` : '<span class="small muted">never run</span>'}`;
}

export async function duplicates(page) {
  page.innerHTML = `<h1>Duplicate tests</h1><p class="sub">Test cases that repeat or overlap each other, compared on their steps</p><span class="spin"></span>`;
  const d = await api(forApp("/api/duplicates"));
  const copied = d.objectives.reduce((n, g) => n + g.tests.filter((t) => t.copied).length, 0);
  page.innerHTML = `<h1>Duplicate tests</h1><p class="sub">Test cases that repeat or overlap each other, compared on their steps</p>
    <div class="grid g3">${Object.entries(KIND).map(([k, label]) => `<div class="card kpi"><div class="l">${esc(label)}</div><div class="v">${d.counts[k] || 0}</div></div>`).join("")}
      <div class="card kpi"><div class="l">Objective probably copied</div><div class="v">${copied}</div></div></div>
    <div class="card" style="margin-top:12px">${table([
      { label: "Tests", html: (p) => `<a href="#" data-pair="${d.pairs.indexOf(p)}">${esc(p.a)} ↔ ${esc(p.b)}</a>
        <div class="small" style="margin-top:4px">${esc(p.a)}: ${testState(d.status[p.a])}<br>${esc(p.b)}: ${testState(d.status[p.b])}</div>` },
      { label: "Finding", html: (p) => `<span class="badge ${p.kind === "overlap" ? "" : "file"}">${esc(KIND[p.kind])}</span>` },
      { label: "Why", value: (p) => p.why + (p.same_objective && p.kind !== "same_intent" ? " · same objective" : "") },
      { label: "Steps identical", cls: "num nowrap", value: (p) => `${p.shared_steps} of ${p.steps[0]} / ${p.steps[1]}` },
      { label: "Words alike", cls: "num", html: (p) => `${Math.round(p.score * 100)}%<div class="small muted" title="the share of the shorter test's words found in the other">${Math.round(p.contained * 100)}% contained</div>` },
      { label: "Suggestion", html: (p) => `${esc(p.suggestion)}<div><a href="#" class="small" data-pair="${d.pairs.indexOf(p)}">Compare side by side →</a></div>` }], d.pairs,
      { empty: `No duplicates among ${d.tests} test cases.` })}
      <p class="muted small">Exact: same steps and expected results. Same flow: same steps once ||data|| and quoted values are left out.
      Near: ${Math.round(d.near_threshold * 100)}% or more of the words alike (the workbook reader's rule).
      Same intent: ${Math.round(d.same_intent * 100)}% or more of the shorter test's words are in the other, and they share an objective or an expected result.
      Shared steps: the same first ${d.min_shared} steps, or ${d.min_shared}+ identical steps. Secret values in steps are masked.
      ${d.compared < d.all_pairs ? `Compared ${d.compared.toLocaleString()} of ${d.all_pairs.toLocaleString()} pairs: only those a rule could report.` : ""}
      ${d.no_steps.length ? `<br>${d.no_steps.length} test(s) have no steps and are not compared: ${d.no_steps.slice(0, 10).map(esc).join(", ")}${d.no_steps.length > 10 ? " …" : ""}.` : ""}</p></div>
    ${d.openings.length || d.common_steps.length ? `<div class="card"><h2>Shared by many tests</h2>
      <p class="small muted">An opening (the first ${d.min_shared} steps) more than ${d.opening_group} tests share is listed here once instead of as every pair of those tests;
        the steps more than ${d.step_cap} tests use are listed too. Shown once so they are easy to tell from real duplicates.</p>
      ${d.openings.map((o) => `<div style="margin-top:8px"><b>${o.tests.length} tests open the same way:</b> <span class="small">${o.steps.map(esc).join(" → ")}</span>
        <div class="small muted">${o.tests.slice(0, 12).map(esc).join(", ")}${o.tests.length > 12 ? ` and ${o.tests.length - 12} more` : ""}</div></div>`).join("")}
      ${d.common_steps.length ? `<div style="margin-top:8px">${table([{ label: "Step", value: (s) => s.step }, { label: "Tests", cls: "num", value: (s) => s.tests }], d.common_steps)}</div>` : ""}</div>` : ""}
    ${d.objectives.length ? `<div class="card"><h2>Tests sharing an objective</h2>
      <p class="small muted">An objective says what a test is for. A test whose steps are unlike the others' (under half their words alike) and use fewer of the objective's words than the others probably share an objective that was copied from another test; the steps show what each one covers.</p>
      ${d.objectives.map((g) => `<div style="margin-top:10px"><b>“${esc(g.objective)}”</b>
        <ul class="small" style="margin:4px 0 0">${g.tests.map((t) => `<li><a href="#/build/cases/${enc(t.name)}">${esc(t.name)}</a> ${testState(d.status[t.name])}
          <span class="muted">· ${Math.round(t.alike * 100)}% alike another · uses ${t.uses} of ${t.of} of its words</span>
          ${t.copied ? `<span class="badge" style="color:var(--warn-text)">objective probably copied</span> <span class="muted">a different journey that never mentions ${esc(t.missing.join(", "))}</span>` : ""}</li>`).join("")}</ul></div>`).join("")}</div>` : ""}
    <div data-detail></div>`;
  // A pair's steps are fetched when it is opened (GET /api/duplicates/pair): the list carries none.
  const open = async (e) => {
    const a = e.target.closest("[data-pair]");
    if (!a) return;
    e.preventDefault();
    const p = d.pairs[+a.dataset.pair];
    const box = $("[data-detail]", page);
    box.innerHTML = '<span class="spin"></span>';
    let s;
    try { s = await api(forApp(`/api/duplicates/pair?a=${enc(p.a)}&b=${enc(p.b)}`)); }
    catch (err) { box.innerHTML = `<div class="note bad">${esc(errorText(err))}</div>`; return; }
    const col = (name, steps) => `<div class="card"><h2><a href="#/build/cases/${enc(name)}">${esc(name)}</a></h2>
      <p class="small">${testState(d.status[name])} · <a href="#/build/cases/${enc(name)}">Open in Test cases →</a></p><ol style="padding-left:20px;margin:0">
      ${steps.map((x) => `<li style="margin-bottom:4px${x.shared ? ";background:var(--accent-soft);border-radius:4px;padding:1px 4px" : ""}">${esc(x.text)}</li>`).join("")}</ol></div>`;
    box.innerHTML = `<h2>${esc(p.a)} ↔ ${esc(p.b)}</h2><p class="small">${esc(KIND[p.kind])}: ${esc(p.why)}. Highlighted steps appear in both. ${esc(p.suggestion)}</p>
      <div class="grid g2">${col(p.a, s.steps_a)}${col(p.b, s.steps_b)}</div>`;
    box.scrollIntoView({ behavior: "smooth" });
  };
  page.addEventListener("click", open);
  return () => page.removeEventListener("click", open);     // #page stays: the next screen must not get it
}
