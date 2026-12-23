// Builds: what a build means (its verdict per test, risks, quality), a build compared with the
// previous one of its test, and a test's build timeline.

import { api, esc, pill, when, duration, secs, table, kvlist, toast, errorText, confirmDialog, $, $$, forApp } from "../ui.js";
import { KIND_ROUTE, stageName, verdictChip } from "./jobshared.js";

const RISK_WORD = { no_element: "No element fits", not_crawled: "Not crawled",
  kept_method_gone: "Your method is no longer generated", edit_clash: "Your lines kept over a change",
  renamed_both: "Renamed method: both kept", renamed_value: "A value's name changed",
  callers_look: "Other tests may need an update" };

// What the build did to each file a person had edited: the methods kept as edited, those updated, new ones (plain words).
function methodEdits(list) {
  const row = (label, names) => (names || []).length ? `<div><b>${label}</b> ${names.map((n) => `<code>${esc(n)}</code>`).join(", ")}</div>` : "";
  return (list || []).length ? `<div class="note"><b>Your edits and the build</b> — each method you edited is kept as you wrote it; the others are updated:
    ${list.map((f) => `<div class="small" style="margin-top:6px"><code>${esc(f.file)}</code>
      ${row("Kept as you edited them:", f.kept)}${row("Kept, added by you:", f.added)}${row("Renamed by you:", f.renamed)}${row("Removed by you, written again:", f.restored)}${row("Updated:", f.updated)}${row("New:", f.new)}
      ${f.outside ? "<div>Your changes outside the methods (imports, header, closing lines) are kept.</div>" : ""}</div>`).join("")}</div>` : "";
}
// NEW-279: what the build's publish wrote - only the test's own files and methods - and what it did to other tests'
// calls of a method it changed: brought to the new form, or listed for a look.
function publishSummary(p) {
  if (!p) return "";
  const list = (items) => `<ul class="small" style="margin:6px 0 0">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
  return `<div class="note"><b>What the publish wrote</b> — only this test's files and the methods it uses:
    ${(p.written || []).length ? `<div class="small">${p.written.map((f) => `<code>${esc(f)}</code>`).join(", ")}</div>` : `<div class="small">Nothing: every file was already as this build makes it.</div>`}
    ${(p.callers || []).length ? `<div style="margin-top:6px"><b>Other tests' calls brought to a changed method</b>${list(p.callers)}</div>` : ""}
    ${(p.look || []).length ? `<div style="margin-top:6px"><b>Tests that may need an update</b>${list(p.look)}</div>` : ""}</div>`;
}
// NEW-244: the scenarios that take a value by a name a build changed (the portal lists them after the build), each with
// Re-link: the scenario's references take the value's name now - only when the person confirms it.
function renamedValues(rows) {
  return (rows || []).length ? `<div class="note warn"><b>Scenarios that take a value by its old name</b> — a test hands a value on under another name now; these stop before they run until they are re-linked:
    <ul class="small" style="margin:6px 0 0">${rows.map((r) => `<li><a href="${esc(r.href)}">${esc(r.scenario)}</a>, step ${esc(r.step)}: ${esc(r.evidence)}
      <button data-perm="asb.scenario" class="btn sm" data-relink="${esc(r.id)}" data-scenario="${esc(r.scenario)}">Re-link</button></li>`).join("")}</ul></div>` : "";
}
// "plan 2m 54s (ran again: the test case changed) · locate reused": the model stages, the slow part of a build.
function modelStages(stages) {
  return ["plan", "locate"].filter((s) => (stages || {})[s]).map((s) => {
    const x = stages[s];
    if (x.reused) return `${s} reused`;
    return `${s} ${x.seconds != null ? secs(x.seconds) : ""}${x.rerun ? ` (ran again: ${x.rerun.join("; ")})` : ""}`;
  }).join(" · ");
}

// The build's review card: per test what the build means (its run), its risks and its quality.
export function reviewCard(job) {
  const r = job.review;
  if (!r) return "";
  const per = r.tests.map((t) => {
    const q = t.quality || {};
    const m = q.model;
    const stages = Object.entries(q.fixes_by_stage || {});
    const model = modelStages(q.stages);
    return `<div class="review-test">
      <div class="toolbar">${verdictChip(t.state)}<b>${esc(t.test || "")}</b><span class="vline">${esc(t.text)}</span>
        ${t.test ? `<span class="right small"><a href="${KIND_ROUTE.build}/compare/${esc(job.id)}/${encodeURIComponent(t.test)}">Compare with the previous build →</a>
          · <a href="${KIND_ROUTE.build}/timeline/${encodeURIComponent(t.test)}">All builds of ${esc(t.test)} →</a></span>` : ""}</div>
      ${(t.risks || []).length ? `<div class="note warn"><b>Risks the build found</b> — a run is likely to fail here:
        <ul class="small" style="margin:6px 0 0">${t.risks.map((x) => `<li><b>${esc(RISK_WORD[x.kind] || x.kind)}</b> (${esc(stageName(x.stage))}): ${esc(x.text)}</li>`).join("")}</ul></div>` : ""}
      ${publishSummary(t.publish)}
      ${methodEdits(t.method_edits)}
      ${renamedValues(t.renamed_values)}
      ${t.test && job.status === "DONE" ? `<div class="small"><button type="button" class="linkbtn" data-values="${esc(t.test)}">Values ${esc(t.test)} hands on to scenarios</button><div data-values-panel="${esc(t.test)}"></div></div>` : ""}
      ${m || q.findings != null || model ? `<div class="quality small">
        ${model ? `<span><b>Model stages</b> ${esc(model)}</span>` : ""}
        ${m ? `<span><b>Local model</b> ${esc(m.calls)} calls · ~${esc(m.total_tokens)} tokens${m.by_stage ? ` (${Object.entries(m.by_stage).map(([s, n]) => `${esc(stageName(s))} ${esc(n)}`).join(", ")})` : ""}</span>` : ""}
        ${q.claude_calls ? `<span><b>Claude</b> ${esc(q.claude_calls)} calls · ~${esc(q.claude_tokens)} tokens</span>` : ""}
        ${q.findings != null ? `<span><b>Supervisor</b> ${esc(q.findings)} found · ${esc(q.fixed)} fixed${stages.length ? ` (${stages.map(([s, x]) => `${esc(stageName(s))} ${esc(x.fixed)}/${esc(x.found)}`).join(", ")})` : ""}
          — mistakes of the local pipeline Claude corrected before publishing</span>` : ""}</div>` : ""}
    </div>`;
  }).join("");
  const f = r.failure;
  return `<div class="card"><h2>What this build means</h2>${per}
    ${f && !(job.summary && (job.summary.tests || []).some((t) => t.failure)) ? `<div class="note bad"><b>${f.stage ? `Stopped at ${esc(stageName(f.stage))}` : "Stopped"}:</b> ${esc(f.text)}
      ${f.lines.length ? `<ul class="small" style="margin:6px 0 0">${f.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}</div>` : ""}
    ${r.run ? `<p class="small muted">Its run: <a href="${KIND_ROUTE.run}/${esc(r.run.id)}">${esc(r.run.id)}</a> ${pill(r.run.status)}</p>` : ""}</div>`;
}

// The review card's actions (NEW-244): Re-link a scenario that takes a value by its old name, and the values a test
// hands on with Rename (POST /api/build/<id>/rename-value: kept for the test, which is published again; its report
// then lists the scenarios that take the old name). Each asks the person first.
export function wireReview(box, job) {
  $$("[data-relink]", box).forEach((b) => b.addEventListener("click", async () => {
    const name = b.dataset.scenario;
    if (!(await confirmDialog(`Re-link ${name}? Its steps take the values by the names they have now; nothing else changes.`, "Re-link"))) return;
    try {
      await api(`/api/e2e/scenarios/${encodeURIComponent(name)}/validation/add`, { method: "POST", body: { id: b.dataset.relink } });
      toast(`${name} takes the values by their names now`, "ok");
      b.disabled = true; b.textContent = "Re-linked";
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  $$("[data-values]", box).forEach((b) => b.addEventListener("click", () => valuesPanel($(`[data-values-panel="${CSS.escape(b.dataset.values)}"]`, box), job.id, b.dataset.values)));
}

async function valuesPanel(panel, jobId, test) {
  const base = `/api/build/${encodeURIComponent(jobId)}`;
  panel.innerHTML = '<span class="spin"></span>';
  let d;
  try { d = await api(`${base}/values?test=${encodeURIComponent(test)}`); }
  catch (e) { panel.innerHTML = `<div class="note warn">${esc(errorText(e))}</div>`; return; }
  panel.innerHTML = `<p class="small muted">A scenario takes these values by these names. A rebuild keeps them; rename one only on purpose: the test is published again and its build lists the scenarios that take the old name, each with Re-link.</p>
    ${d.can_rename ? "" : `<div class="note warn">${esc(d.why)}</div>`}
    ${table([
      { label: "#", value: (v) => v.step },
      { label: "Handed on as", html: (v) => `<code>${esc(v.label)}</code>${v.asked ? ` <span class="small">(next: <code>${esc(v.asked)}</code>)</span>` : ""}` },
      { label: "Variable", html: (v) => `<code>${esc(v.variable)}</code>` },
      { label: "", html: (v, i) => d.can_rename ? `<input class="sm" data-name="${esc(i)}" placeholder="New name" maxlength="60"> <button data-perm="build.assets" class="btn sm" data-rename="${esc(i)}">Rename</button>` : "" },
    ], d.values, { empty: "This test hands no value on." })}`;
  $$("[data-rename]", panel).forEach((b) => b.addEventListener("click", async () => {
    const v = d.values[Number(b.dataset.rename)];
    const name = ($(`[data-name="${b.dataset.rename}"]`, panel).value || "").trim();
    if (!name) return;
    if (!(await confirmDialog(`Hand step ${v.step}'s value on as ${name}? The test is published again; scenarios that take ${v.label} are listed with Re-link.`, "Rename"))) return;
    try {
      const r = await api(`${base}/rename-value`, { method: "POST", body: { test, step: v.step, name } });
      toast(r.note ? `Step ${v.step}: ${r.note}` : r.approval ? `Step ${v.step}: renamed to ${r.to}; the test waits for approval before it is published`
        : `Step ${v.step}: renamed to ${r.to}; the test is being published again`, "ok");
      valuesPanel(panel, jobId, test);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
}

// ---------------- choose another element ----------------

// A build's steps with the element each acts on, and "Choose another element" per step (GET /api/build/<id>/elements,
// POST /api/build/<id>/choose-element): a person picks one of the selectors the build found for the element or types
// one. It is written into that build's output, the test is published again, and the choice is learned. A selector is
// text: it is shown escaped and sent as data.
async function stepElementsCard(box, jobId, test) {
  const base = `/api/build/${encodeURIComponent(jobId)}`;
  box.innerHTML = `<div class="card"><h2>Elements of the steps</h2><span class="spin"></span></div>`;
  let d;
  try { d = await api(`${base}/elements?test=${encodeURIComponent(test)}`); }
  catch (e) { box.innerHTML = `<div class="card"><h2>Elements of the steps</h2><p class="small muted">${esc(errorText(e))}</p></div>`; return; }
  box.innerHTML = `<div class="card"><h2>Elements of the steps</h2>
    <p class="small muted">The element each step acts on. Choose another one when the build picked the wrong one: it is written into this build, the test is published again, and VALIQE learns from your choice.
      A locator is shared by every step that uses it: choosing another element changes it for all of them.</p>
    ${d.can_choose ? "" : `<div class="note warn">${esc(d.why)}</div>`}
    ${table([
      { label: "#", value: (s) => s.step },
      { label: "Step", value: (s) => s.keyword || "" },
      { label: "Element", value: (s) => s.element || s.name },
      { label: "Selector", html: (s) => `<code>${esc(s.selector)}</code>` },
      { label: "", html: (s, i) => (s.template ? '<span class="small muted">data template</span>'
        : !d.can_choose ? ""
        : `<button data-perm="build.assets" class="btn sm" data-choose="${esc(i)}">Choose another element</button>`) },
    ], d.steps, { empty: "No step of this build acts on an element." })}
    <div data-panel></div></div>`;
  const panel = $("[data-panel]", box);
  const use = async (s, selector) => {
    if (!selector || !selector.trim()) return;
    if (!(await confirmDialog(`Use ${selector} for step ${s.step}? The test will be published again.`, "Use it"))) return;
    try {
      const r = await api(`${base}/choose-element`, { method: "POST", body: { test, step: s.step, key: s.key, selector, was: s.selector } });
      toast(r.waiting
        ? `Step ${s.step}: the selector is saved. The test waits for approval before it is published; VALIQE learns from your choice once it is published.`
        : `Step ${s.step}: ${r.manual ? "your selector" : "the selector"} is saved${r.jobs && r.jobs.length ? " and the test is being published again" : ""}`, "ok");
      stepElementsCard(box, jobId, test);
    } catch (e) { toast(errorText(e), "bad"); }
  };
  $$("[data-choose]", box).forEach((b) => b.addEventListener("click", async () => {
    const s = d.steps[Number(b.dataset.choose)];
    panel.innerHTML = '<span class="spin"></span>';
    let c;
    try { c = await api(`${base}/elements?test=${encodeURIComponent(test)}&step=${encodeURIComponent(s.step)}&key=${encodeURIComponent(s.key)}`); }
    catch (e) { panel.innerHTML = `<div class="note warn">${esc(errorText(e))}</div>`; return; }
    panel.innerHTML = `<h3>Another element for step ${esc(s.step)}</h3>
      <p class="small">Today: <code>${esc(c.current)}</code></p>
      ${c.note ? `<div class="note warn">${esc(c.note)}</div>` : ""}
      ${table([
        { label: "Selector", html: (x) => `<code>${esc(x.selector)}</code>${x.selector === c.recommended ? ' <span class="badge file">recommended</span>' : ""}` },
        { label: "Kind", value: (x) => x.kind + (x.fragile ? " (fragile)" : "") },
        { label: "Unique", cls: "num", value: (x) => x.unique },
        { label: "Ambiguous", cls: "num", value: (x) => x.ambiguous },
        { label: "", html: (x, i) => `<button data-perm="build.assets" class="btn sm" data-pick="${esc(i)}">Choose</button>` },
      ], c.candidates, { empty: "The build found no other selector for this element: type one below." })}
      <div class="toolbar"><input data-typed class="mono" style="flex:1;min-width:280px" spellcheck="false" placeholder="or type a selector">
        <button data-perm="build.assets" class="btn primary" data-use-typed>Use this selector</button></div>`;
    $$("[data-pick]", panel).forEach((p) => p.addEventListener("click", () => use(s, c.candidates[Number(p.dataset.pick)].selector)));
    $("[data-use-typed]", panel).addEventListener("click", () => use(s, $("[data-typed]", panel).value));
  }));
}

// ---------------- compare ----------------

// A build against the previous build of its test (GET /api/build/<id>/compare): what a rebuild changed.
export async function buildCompare(page, jobId, test) {
  page.innerHTML = `<p><a href="${KIND_ROUTE.build}/${esc(jobId)}">← The build</a></p><div data-cmp><span class="spin"></span></div>`;
  const d = await api(`/api/build/${encodeURIComponent(jobId)}/compare?test=${encodeURIComponent(test)}`);
  const box = $("[data-cmp]", page);
  const head = (s) => `<a href="${KIND_ROUTE.build}/${esc(s.id)}">${esc(when(s.at))}</a> ${s.state ? verdictChip(s.state) : ""} <span class="small">${esc(s.text || "")}</span>`;
  if (!d.previous) {
    box.innerHTML = `<h1>Compare builds of ${esc(test)}</h1><div class="card"><p>${head(d.this)}</p><div class="empty">This is the first finished build of ${esc(test)}: nothing to compare with.</div></div><div data-elements></div>`;
    stepElementsCard($("[data-elements]", box), jobId, test);
    return;
  }
  const list = (x, empty) => (x.added.length || x.gone.length)
    ? `<ul class="small">${x.added.map((t) => `<li class="diff add">+ ${esc(t)}</li>`).join("")}${x.gone.map((t) => `<li class="diff del">− ${esc(t)}</li>`).join("")}</ul>`
    : `<p class="small muted">${esc(empty)}</p>`;
  const val = (v) => (v == null ? "—" : v);
  const stepCell = (s) => s ? `${pill(s.locate || "—")} <span class="small">${esc(s.keyword || "")}${s.element ? ` · ${esc(s.element)}` : ""}</span>` : '<span class="muted">—</span>';
  box.innerHTML = `<h1>What changed since the previous build of ${esc(test)}</h1>
    <div class="card">${kvlist([["This build", head(d.this)], ["Previous build", head(d.previous)]])}</div>
    <div class="grid g2">
      <div class="card"><h2>Numbers</h2>${table([
        { label: "", value: (n) => n.name },
        { label: "Previous", cls: "num", value: (n) => val(n.previous) },
        { label: "This", cls: "num", html: (n) => `<b style="${n.this !== n.previous ? "color:var(--accent)" : ""}">${esc(val(n.this))}</b>` },
      ], d.numbers)}</div>
      <div class="card"><h2>Risks</h2>${list(d.risks, "The same risks.")}
        <h3>Supervisor findings</h3>${list(d.findings, "The same findings.")}</div></div>
    <div class="card"><h2>Steps that changed · ${d.steps.length}</h2>${table([
      { label: "#", value: (s) => s.label },
      { label: "Step", value: (s) => (s.this || s.previous).text || "" },
      { label: "Change", value: (s) => s.change },
      { label: "Previous", html: (s) => stepCell(s.previous) },
      { label: "This", html: (s) => stepCell(s.this) },
    ], d.steps, { empty: "Every step was located the same way." })}</div>
    <div data-elements></div>`;
  stepElementsCard($("[data-elements]", box), jobId, test);
}

// A test's builds, newest first, each with what its run did (GET /api/build/timeline).
export async function buildTimeline(page, ctx, test) {
  const tests = await api(forApp("/api/tests"));
  page.innerHTML = `<p><a href="${KIND_ROUTE.build}">← All builds</a></p>
    <div class="toolbar"><h1 style="margin:0">Build timeline</h1>
      <label class="right">Test<select data-test>${tests.map((t) => `<option ${t.name === test ? "selected" : ""}>${esc(t.name)}</option>`).join("")}</select></label></div>
    <p class="sub">Every build of the test and what its run did — the build → run → fix → build again loop in one place.</p>
    <div data-tl><span class="spin"></span></div>`;
  $("[data-test]", page).addEventListener("change", (e) => { location.hash = `${KIND_ROUTE.build}/timeline/${encodeURIComponent(e.target.value)}`; });
  const name = test || (tests[0] || {}).name;
  if (!name) { $("[data-tl]", page).innerHTML = '<div class="empty">No tests.</div>'; return; }
  const d = await api(forApp(`/api/build/timeline?test=${encodeURIComponent(name)}`));
  const first = d.builds.length ? d.builds[d.builds.length - 1] : null;
  const firstPass = [...d.builds].reverse().find((b) => b.state === "passed");
  $("[data-tl]", page).innerHTML = `<div class="grid g4">
      <div class="kpi"><div class="l">Builds</div><div class="v">${d.builds.length}</div></div>
      <div class="kpi"><div class="l">Passed their run</div><div class="v" style="color:${d.passed ? "var(--ok)" : "inherit"}">${d.passed}</div></div>
      <div class="kpi"><div class="l">Runs failed</div><div class="v" style="color:${d.run_failed ? "var(--bad)" : "inherit"}">${d.run_failed}</div></div>
      <div class="kpi"><div class="l">First build → first pass</div><div class="v">${firstPass && first ? esc(duration(first.at, firstPass.at)) : "—"}</div></div></div>
    <div class="card">${table([
      { label: "Started", cls: "nowrap", html: (b) => `<a href="${KIND_ROUTE.build}/${esc(b.build)}">${esc(when(b.at))}</a>` },
      { label: "Verdict", html: (b) => `${verdictChip(b.state)} <span class="small">${esc(b.text)}</span>` },
      { label: "Located", cls: "nowrap", value: (b) => b.steps != null ? `${b.located} / ${b.steps}` : "—" },
      { label: "Risks", html: (b) => (b.risks || []).length ? `<span class="badge risk" title="${esc(b.risks.map((x) => x.text).join("\n"))}">⚠ ${b.risks.length}</span>` : "" },
      { label: "Fixed by Claude", cls: "num", value: (b) => ((b.quality || {}).fixed ?? "") },
      { label: "Build time", cls: "nowrap", value: (b) => b.seconds != null ? secs(b.seconds) : "—" },
      { label: "Plan", html: (b) => {
        const x = ((b.quality || {}).stages || {}).plan;
        if (!x) return "—";
        if (x.reused) return '<span class="muted">reused</span>';
        return `<span class="nowrap">${esc(x.seconds != null ? secs(x.seconds) : "ran")}</span>${x.rerun ? `<div class="small muted">${esc(x.rerun.join("; "))}</div>` : ""}`;
      } },
      { label: "Run", html: (b) => b.run ? `<a href="${KIND_ROUTE.run}/${esc(b.run.id)}">${pill(b.run.status)}</a>` : "—" },
    ], d.builds, { empty: "No builds of this test yet." })}</div>`;
}
