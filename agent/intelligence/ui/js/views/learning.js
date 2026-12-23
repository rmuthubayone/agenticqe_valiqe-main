// Build trend > Learning (NEW-77): what the project's verified fixes are worth - the latest measure, its trend, the store,
// the builds since, and "Measure learning" (a job that builds past tests twice, learning off then on).

import { api, esc, when, table, toast, errorText, dialog, $, $$, forApp } from "../ui.js";
import { lineChart } from "../charts.js";
import { jobLink } from "./jobshared.js";

const NOT_RECORDED = "not recorded";
const val = (v) => (v == null ? NOT_RECORDED : esc(v));
const pair = (c, key = "per_test") => (c ? `${esc(c[`${key}_off`])} → ${esc(c[`${key}_on`])}` : NOT_RECORDED);

// the numbers of a measure, each opening the rows behind it (data-open)
const FIGURES = [
  ["corrections_held", "Corrections held", "Of the verified fixes of the tests measured, how many a build now decides as corrected (learning on)"],
  ["mistakes_repeated", "Mistakes repeated", "Of those fixes, how many a build still decides as the stage first answered (learning on)"],
  ["claude_calls", "Claude calls per built test", "Learning off → on"],
  ["claude_tokens", "Claude tokens per built test", "Learning off → on"],
];

// Which stages a total was added over: only those both builds recorded; the others are named, not counted.
const comparedOver = (c) => (c && c.stages && c.stages.length
  ? `<div class="small muted">compared over ${c.stages.map(esc).join(", ")}${c.left_out.length ? `; ${c.left_out.map(esc).join("; ")}` : ""}</div>` : "");

function kpi(measure, [key, label, note]) {
  const c = measure.headline[key];
  const shown = key === "corrections_held" || key === "mistakes_repeated"
    ? (c ? `${esc(c.on)}` : NOT_RECORDED) : pair(c);
  const small = key === "corrections_held" || key === "mistakes_repeated"
    ? `${c ? `learning off: ${esc(c.off)} · over ${esc(c.tests)} test(s)` : "no test had a verified fix of its own"}` : note;
  return `<div class="kpi"><div class="l">${esc(label)}</div>
    <div class="v"><button class="linkbtn" data-open="${key}" aria-expanded="false">${shown}</button></div>
    <div class="small muted">${small}</div>${comparedOver(c)}</div>`;
}

const rowsTable = (stored, keys) => table([
  { label: "Test", value: (r) => r.test },
  ...keys.flatMap(([key, label]) => [
    { label: `${label}, off`, cls: "num", html: (r) => val(r.sums[key].off) },
    { label: `${label}, on`, cls: "num", html: (r) => val(r.sums[key].on) }]),
], Object.entries(stored.body.per_test_sums).map(([test, sums]) => ({ test, sums })),
  { empty: "No test was compared." });

// Opens the rows behind a number in the panel under the numbers.
async function open(panel, key, data, cache) {
  const latest = data.latest;
  if (key === "fixes") {
    const d = await api(forApp("/api/build/learning/fixes"));
    panel.innerHTML = `<h3>Verified fixes in the store</h3>${d.fixes == null ? `<p class="small muted">${NOT_RECORDED}: the store could not be read.</p>`
      : table([{ label: "Test", value: (r) => r.test || "—" }, { label: "Stage", value: (r) => r.stage || "—" },
        { label: "First answered", value: (r) => r.answer || "—" }, { label: "Corrected to", value: (r) => r.corrected || "—" },
        { label: "By", value: (r) => r.by || "—" }], d.fixes, { empty: "The store holds no verified fix." })}`;
    return;
  }
  if (key === "since") {
    panel.innerHTML = `<h3>Builds since the last measure</h3>${data.since.not_recorded ? `<p class="small muted">${esc(data.since.not_recorded)} build(s) were made before builds recorded the examples they were shown: ${NOT_RECORDED}.</p>` : ""}${table([
      { label: "Build", html: (r) => `<a href="#/build/builds/${encodeURIComponent(r.build)}">${esc(r.build)}</a>` },
      { label: "Started", cls: "nowrap", value: (r) => when(r.at) },
      { label: "Tests", value: (r) => r.tests.join(", ") },
      { label: "Shown examples", value: (r) => (r.recorded ? (r.shown.join(", ") || "none") : NOT_RECORDED) },
    ], data.since.rows, { empty: "No build since the last measure." })}`;
    return;
  }
  const id = key.startsWith("measure:") ? Number(key.slice(8)) : latest.id;
  if (!cache[id]) cache[id] = await api(forApp(`/api/build/learning/measures/${id}`));
  const stored = cache[id];
  const keys = key.startsWith("measure:") ? [["corrections_held", "Held"], ["mistakes_repeated", "Repeated"],
    ["claude_calls", "Claude calls"], ["claude_tokens", "Claude tokens"], ["local_calls", "Local calls"]]
    : [[key, FIGURES.find((f) => f[0] === key)[1]]];
  const skipped = stored.body.skipped.length ? `<p class="small muted">Skipped: ${stored.body.skipped.map((s) => `${esc(s.test)} (${esc(s.why)})`).join("; ")}</p>` : "";
  const warn = stored.body.warnings.length ? `<p class="small" style="color:var(--warn-text)">${stored.body.warnings.map(esc).join("; ")}</p>` : "";
  panel.innerHTML = `<h3>Measure of ${esc(when(stored.at))}: the tests behind it</h3>${warn}${rowsTable(stored, keys)}${skipped}
    <p class="small muted">${NOT_RECORDED}: the build did not record that figure (it is never counted as 0).</p>`;
}

function trend(measures, by) {
  const labels = measures.map((m) => m.day);
  const series = (key, side) => measures.map((m) => { const c = m.headline[key]; return c ? c[side] : null; });
  const per = (key, side) => measures.map((m) => { const c = m.headline[key]; return c ? c[`per_test_${side}`] : null; });
  const top = (...lists) => Math.max(1, ...lists.flat().filter((v) => v != null));
  const a = [series("corrections_held", "on"), series("mistakes_repeated", "on")];
  const b = [per("claude_calls", "off"), per("claude_calls", "on")];
  const c = [per("claude_tokens", "off"), per("claude_tokens", "on")];
  return `<div class="grid g2">
    <div class="card"><h3>Corrections held and mistakes repeated</h3>${lineChart(labels, [
      { name: "Corrections held", color: "var(--ok)", values: a[0] },
      { name: "Mistakes repeated", color: "var(--bad)", values: a[1] }], { max: Math.ceil(top(...a) * 1.1), unit: "", title: "Corrections held and mistakes repeated" })}</div>
    <div class="card"><h3>Claude calls per built test</h3>${lineChart(labels, [
      { name: "Learning off", color: "var(--idle)", values: b[0] },
      { name: "Learning on", color: "var(--purple)", values: b[1] }], { max: Math.ceil(top(...b) * 1.1), unit: "", title: "Claude calls per built test" })}</div>
    <div class="card"><h3>Claude tokens per built test</h3>${lineChart(labels, [
      { name: "Learning off", color: "var(--idle)", values: c[0] },
      { name: "Learning on", color: "var(--purple)", values: c[1] }], { max: Math.ceil(top(...c) * 1.1), unit: "", title: "Claude tokens per built test" })}</div></div>`;
}

export function learningHtml(d) {
  const m = d.latest, s = d.schedule;
  const fixes = d.store.verified == null ? NOT_RECORDED : esc(d.store.verified);
  const note = `<p class="small">The store holds <button class="linkbtn" data-open="fixes">${fixes}</button> verified fix(es).
      Builds since the last measure: <button class="linkbtn" data-open="since">${esc(d.since.builds)}</button>:
      ${esc(d.since.shown)} were shown verified fixes, ${esc(d.since.recorded - d.since.shown)} were not,
      ${esc(d.since.not_recorded)} ${NOT_RECORDED} (made before builds recorded it).</p>${d.store.unassigned ? `
    <p class="small muted">${esc(d.store.unassigned)} verified fix(es) are not assigned to an application: no build is shown them until an owner assigns them.</p>` : ""}
    <p class="small muted">${s.on ? `Measured every ${esc(s.every_days)} day(s) on the last ${esc(s.tests)} built tests.`
      : "The scheduled measure is off (Settings > Learning)."}
      ${s.refused ? `<span style="color:var(--warn-text)">Last scheduled start refused (${esc(when(s.refused.at))}): ${esc(s.refused.why)}</span>` : ""}
      ${d.running ? `A measure is running: <a href="${jobLink("learning", d.running)}">${esc(d.running)}</a>.` : ""}</p>`;
  if (!m) return `${note}<div class="empty">No learning measure yet. "Measure learning" builds past tests twice, learning off then on, and keeps the difference.</div>`;
  const few = d.baseline.too_few ? `<p class="small" style="color:var(--warn-text)"><strong>${esc(d.baseline.message)}</strong>
      (${esc(d.baseline.tests)} test case(s) measured; ${esc(d.baseline.threshold)} are needed).</p>` : "";
  const same = m.compared === false ? `<p class="small" style="color:var(--warn-text)">The two builds were not built with the same settings: nothing is compared.</p>` : "";
  return `${note}<h3>Latest measure: ${esc(when(m.at))}, ${esc(m.tests)} test(s)${m.skipped ? `, ${esc(m.skipped)} skipped` : ""}</h3>${few}${same}
    <div class="grid g4">${FIGURES.map((f) => kpi(m, f)).join("")}</div>
    <div data-lrows class="card" hidden style="margin-top:8px"></div>
    ${d.measures.length > 1 ? trend(d.measures) : '<p class="small muted">The trend shows from the second measure on.</p>'}
    ${table([
      { label: "When", cls: "nowrap", html: (r) => `<button class="linkbtn" data-open="measure:${esc(r.id)}">${esc(when(r.at))}</button>` },
      { label: "Tests", cls: "num", value: (r) => r.tests },
      { label: "Verified fixes then", cls: "num", html: (r) => val(r.fixes) },
      { label: "Held", cls: "num", html: (r) => val(r.headline.corrections_held && r.headline.corrections_held.on) },
      { label: "Repeated", cls: "num", html: (r) => val(r.headline.mistakes_repeated && r.headline.mistakes_repeated.on) },
      { label: "Claude calls / test (off → on)", cls: "nowrap", html: (r) => pair(r.headline.claude_calls) },
      { label: "Claude tokens / test (off → on)", cls: "nowrap", html: (r) => pair(r.headline.claude_tokens) },
      { label: "Baseline", value: (r) => (r.tests < d.baseline.threshold ? "too few test cases" : "") },
    ], [...d.measures].reverse(), { empty: "No measure." })}`;
}

// "Measure learning": which tests, what it costs, and the start.
export async function measureDialog() {
  let found;
  try { found = await api(forApp("/api/build/learning/cases?last=200")); } catch (e) { toast(errorText(e), "bad"); return; }
  const skipped = found.skipped.length ? `<p class="small muted">Left out: ${found.skipped.map((s) => `${esc(s.test)} (${esc(s.why)})`).join("; ")}</p>` : "";
  const d = dialog(`<h2>Measure learning</h2>
    <p>The chosen tests are built twice from their crawls with the same settings: first without the project's verified fixes shown to the model, then with them. Each test is never shown its own fixes, so the measure is of what carries to other tests.</p>
    <p class="small"><strong>Nothing touches the application</strong> (build only, no run), and nothing is written to your framework or test cases.<br>
    <strong>Cost:</strong> the local model is asked for every step of both builds, so about twice a normal build of these tests. Supervision is off for both builds, so Claude is not asked to check or fix; Claude is used only where this installation's model settings send a stage to it. The project's model limit applies.</p>
    <fieldset><legend>Which tests</legend>
      <label><input type="radio" name="how" value="last" checked> The last <input type="number" data-last min="1" max="200" value="${Math.min(10, Math.max(1, found.eligible.length))}" style="width:5em"> built tests</label><br>
      <label><input type="radio" name="how" value="pick"> These test cases</label>
      <div data-pick style="max-height:12em;overflow:auto;margin-left:1.5em">${found.eligible.map((c) =>
        `<label style="display:block"><input type="checkbox" data-test value="${esc(c.test)}"> ${esc(c.test)} <span class="muted small">${esc(c.app)}</span></label>`).join("") || '<span class="muted small">No built test has a crawl.</span>'}</div>
    </fieldset>${skipped}
    <div class="toolbar"><button class="btn primary" data-go>Measure learning</button><button class="btn" data-close>Cancel</button></div>`, { wide: true });
  $("[data-go]", d.el).addEventListener("click", async () => {
    const how = $("input[name=how]:checked", d.el).value;
    const body = how === "last" ? { last: Number($("[data-last]", d.el).value) } : { tests: $$("[data-test]:checked", d.el).map((c) => c.value) };
    if (how === "pick" && !body.tests.length) { toast("pick at least one test", "bad"); return; }
    try {
      const res = await api("/api/build/learning/measure", { method: "POST", body });
      toast("Learning measure queued", "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      d.close();
      location.hash = jobLink("learning", res.jobs[0]);
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// The section inside Build trend: draws into box and wires its numbers; returns nothing.
export async function drawLearning(holder, by, days) {
  const d = await api(forApp(`/api/build/learning?by=${by}&days=${days}`));
  const box = document.createElement("div");       // a fresh box each time: its click listener goes with it
  holder.replaceChildren(box);
  box.innerHTML = `<div class="toolbar"><h2 style="margin:0">Learning</h2>
      <button class="btn primary right" data-perm="build.run" data-measure>Measure learning</button></div>
    <p class="sub">Do the project's verified fixes make builds better and cheaper? Each measure builds past tests twice, learning off then on.</p>${learningHtml(d)}`;
  const cache = {};
  box.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-open]");
    if (b) {
      const panel = $("[data-lrows]", box) || (() => { const p = document.createElement("div"); p.className = "card"; p.setAttribute("data-lrows", ""); box.appendChild(p); return p; })();
      panel.hidden = false;
      try { await open(panel, b.dataset.open, d, cache); } catch (err) { toast(errorText(err), "bad"); }
      return;
    }
    if (e.target.closest("[data-measure]")) measureDialog();
  });
}
