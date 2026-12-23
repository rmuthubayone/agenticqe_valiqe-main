// Automation Build: test cases (4.4.6) - the list (filtered, sorted, paged; build, run, export and adopt the
// picked ones). Its other screens: caseeditor.js (editor with versions), caseform.js (the step form and its
// suggestions), concrete.js (concrete steps), caseupload.js (CSV / Excel upload), duplicates.js (duplicate tests).
// Steps are plain sentences; each step's action is the action word it uses (agent/src/test_case_format.py).

import { textMatch, listBlock } from "../list.js";
import { isFailedResult } from "../failedwords.js";
import { api, esc, pill, when, ago, table, pageSize, pageNumber, urlState, toast, dialog, errorText, fileLink, $, $$,
  forApp, approvalsHome } from "../ui.js";
import { renderJobDetail, startForm, submitJob, KIND_ROUTE } from "./jobs.js";
import { setPicked, gateStart } from "./jobforms.js";
import { editor } from "./caseeditor.js";
import { upload } from "./caseupload.js";
import { concrete } from "./concrete.js";
export { duplicates } from "./duplicates.js";

const enc = encodeURIComponent;

export async function testCases(page, ctx, rest) {
  if (rest === "new") return editor(page, null);
  if (rest === "upload") return upload(page);
  if (rest && rest.startsWith("job/")) {
    page.innerHTML = `<p class="noprint"><a href="#/build/cases">← Test cases</a></p><div data-d></div>`;
    return renderJobDetail($("[data-d]", page), rest.slice("job/".length));
  }
  if (rest && rest.endsWith("/concrete")) return concrete(page, rest.slice(0, -"/concrete".length));
  if (rest) return editor(page, rest);
  page.innerHTML = `<h1>Test cases</h1><p class="sub">Write, upload and version the test cases that builds turn into automated tests</p><span class="spin"></span>`;
  const [list, bin, loose] = await Promise.all([api(forApp("/api/testcases")), api(forApp("/api/deleted-testcases")).catch(() => []),
    api("/api/unassigned-testcases").catch(() => [])]);
  // NEW-75: the application's API test cases are listed with the UI ones (shaped like them: nothing built or run)
  const apiRow = (c) => ({ ...c, published: c.published || false, last_report: c.last_report || null, warnings: [], rel: c.file, file: c.path });
  const tests = [...list.tests, ...(list.api_cases || []).map(apiRow)];
  const noFramework = list.scoped && !list.framework;       // NEW-151: the project has no framework chosen
  const picked = new Set();
  // search, status, sort and page: in the address (Back, a shared link); search and status also for the next visit
  const { state: filter, save: keep } = urlState({ q: "", status: "all", kind: "all", sort: "", page: "1" }, "qeip.testcases.filter", { remember: ["q", "status", "kind"] });
  if (!SHOW[filter.status]) filter.status = "all";
  if (!KINDS[filter.kind]) filter.kind = "all";
  const SIZE_KEY = "qeip.testcases.rows";
  let offset = Math.max(0, (Number(filter.page) || 1) - 1) * pageSize(SIZE_KEY);
  page.innerHTML = `<h1>Test cases</h1><p class="sub">Write, upload and version the test cases that builds turn into automated tests</p>
    <div class="card noprint"><div class="toolbar">
      <a data-perm="build.cases" class="btn primary" href="#/build/cases/new">New test case</a>
      <a data-perm="build.cases" class="btn" href="#/build/cases/upload">Upload CSV / Excel</a>
      ${ctx.app ? `<button data-perm="build.cases" class="btn" data-gen-api>Generate API test cases…</button>
      <button data-perm="build.run" class="btn" data-build-api>Build API tests…</button>` : ""}
      <span class="muted small">Template:</span>
      <a class="btn sm" href="/api/testcases/template?format=xlsx">Excel</a>
      <a class="btn sm" href="/api/testcases/template?format=csv">CSV</a></div>
      <p class="muted small" style="margin:8px 0 0">Write each step as a sentence that uses one action word: Open, Click, Enter / Type, Select, Check / Uncheck,
      Press, Hover, Scroll to, Upload, Wait, Verify, Read, Go back, Reload. Mark a value that is test data with ||value||.</p></div>
    ${list.errors.length ? `<div class="note bad"><b>Some test cases cannot be read</b> - a build of all tests stops on these:
      <ul style="margin:6px 0 0">${list.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>` : ""}
    <div class="card">${tests.length ? `<div class="toolbar noprint" style="margin-bottom:8px">
        <label class="check"><input type="checkbox" data-all> All</label>
        <span class="muted small" data-count>None selected</span>
        <button data-perm="build.run" class="btn sm" data-job="build" disabled>Build…</button>
        <button data-perm="exec.run" class="btn sm" data-job="run" disabled title="Runs the selected test cases that are built">Run…</button>
        <button class="btn sm" data-tc-export="xlsx" disabled>Export Excel</button>
        <button class="btn sm" data-tc-export="csv" disabled>Export CSV</button>
        <span class="right toolbar" style="gap:8px">
          <input type="search" data-q placeholder="Search name or objective" aria-label="Search name or objective" value="${esc(filter.q)}" style="min-width:220px">
          <select data-kind aria-label="Type">${Object.entries(KINDS).map(([k, label]) =>
            `<option value="${k}" ${k === filter.kind ? "selected" : ""}>${esc(label)} (${tests.filter((t) => k === "all" || t.kind === k).length})</option>`).join("")}</select>
          <select data-status aria-label="Show">${Object.entries(SHOW).map(([k, s]) =>
            `<option value="${k}" ${k === filter.status ? "selected" : ""}>${esc(s.label)} (${tests.filter(s.test).length})</option>`).join("")}</select></span></div>` : ""}
      <div data-table></div></div>
    ${loose.length && ctx.app ? `<div class="card"><h2>Test cases of no application (${loose.length})</h2>
      <p class="muted small" style="margin-top:-6px">Found in the tests folder without an application. Each application sees only its own test cases.</p>
      <div class="toolbar">${loose.map((n) => `<span class="chip">${esc(n)}</span>
        <button data-perm="build.cases" class="btn sm" data-adopt="${esc(n)}">Add to ${esc(ctx.app)}</button>`).join("")}</div></div>` : ""}
    ${bin.length ? `<details class="card"><summary><b>Deleted test cases (${bin.length})</b>
      <span class="muted small">kept in agent/intelligence/data/deleted/test_cases until you remove them there</span></summary>${table([
      { label: "Test case", value: (t) => t.name },
      { label: "Objective", value: (t) => (t.objective || "").slice(0, 140) },
      { label: "Steps", cls: "num", value: (t) => t.steps },
      { label: "Was in", value: (t) => t.original },
      { label: "Deleted", value: (t) => ago(t.at) },
      { label: "", html: (t) => `<button data-perm="build.cases" class="btn sm" data-undelete="${esc(t.id)}">Restore</button>` }], bin)}</details>` : ""}`;
  // The rows the search and the status choice leave; the selection keeps only rows shown.
  const shown = () => {
    return tests.filter((t) => (filter.kind === "all" || t.kind === filter.kind) && inStatus(t)
      && textMatch(filter.q, t.name, t.objective, t.app));
  };
  // an API case is built and run in the framework later: only "All" and "Needs fixing" apply to it
  const inStatus = (t) => SHOW[filter.status].test(t);
  const columns = [
    { label: "", cls: "noprint", html: (t) => t.kind === "api" ? "" : `<input type="checkbox" data-pick="${esc(t.name)}" aria-label="Select ${esc(t.name)}" ${picked.has(t.name) ? "checked" : ""}>` },
    { id: "name", label: "Test case", sort: (t) => t.name, html: (t) => t.kind === "api" ? `${esc(t.name)} <span class="badge">API</span>` : `<a href="#/build/cases/${enc(t.name)}">${esc(t.name)}</a>` },
    { id: "app", label: "Application", sort: (t) => t.app || "", value: (t) => t.app || "—" },
    { id: "objective", label: "Objective", value: (t) => (t.objective || "").slice(0, 140) },
    { id: "steps", label: "Steps", cls: "num", value: (t) => t.steps },
    { id: "fix", label: "Needs fixing", sort: (t) => t.problems.length + t.warnings.length || null, html: needsFixing },
    { id: "built", label: "Built", sort: (t) => t.published ? t.built_at || 1 : null, html: (t) => t.published ? `${pill("BUILT")} <span class="muted small nowrap">${esc(ago(t.built_at))}</span>`
      : noFramework && t.kind !== "api" ? '<span class="badge" data-no-framework title="Choose the framework of this project in Settings › Frameworks">no framework chosen</span>' : '<span class="badge">not built</span>' },
    { id: "run", label: "Last run", sort: (t) => (t.last_report ? t.last_report.result || "ERROR" : null), html: lastRun },
    { id: "file", label: "File", sort: (t) => t.file.split(/[\\/]/).pop(), html: (t) => fileLink(t.file, t.file.split(/[\\/]/).pop()) }];
  // the rows shown, sorted (every row, not only the page), and a page of them; the selection keeps only rows shown
  const block = listBlock($("[data-table]", page), {
    key: SIZE_KEY, columns, filter: shown, sort: filter.sort, offset,
    empty: () => tests.length ? `No test case matches: ${esc(SHOW[filter.status].label.toLowerCase())}${filter.q.trim() ? `, "${esc(filter.q.trim())}"` : ""}.`
      : `No test cases for ${esc(ctx.app || "this application")} yet: write one or upload a file.`,
    tableOptions: { columns: "testcases" },
    onState: (s) => {
      const names = new Set(s.rows.filter(isUi).map((t) => t.name));      // only UI cases are ever picked
      picked.forEach((n) => { if (!names.has(n)) picked.delete(n); });
      filter.sort = s.sort; filter.page = pageNumber(s.offset, SIZE_KEY); keep();
    },
    after: () => {
      $$("[data-pick]", page).forEach((c) => c.addEventListener("change", () => {
        if (c.checked) picked.add(c.dataset.pick); else picked.delete(c.dataset.pick);
        paintPicked();
      }));
      if (tests.length) paintPicked();
    },
  });
  const draw = (at = 0) => block.redraw(at);
  const paintPicked = () => {
    const rows = shown().filter(isUi);
    const built = tests.filter((t) => isUi(t) && picked.has(t.name) && t.published).length;
    $("[data-count]", page).textContent = picked.size
      ? `${picked.size} selected${picked.size > built ? ` (${picked.size - built} not built)` : ""}` : "None selected";
    $$("[data-job],[data-tc-export]", page).forEach((b) => { b.disabled = !picked.size; });
    $('[data-job="run"]', page).disabled = !built;
    $("[data-all]", page).checked = rows.length > 0 && rows.every((t) => picked.has(t.name));
  };
  block.setRows(tests, offset);
  if (tests.length) {
    $("[data-q]", page).addEventListener("input", (e) => { filter.q = e.target.value; filter.page = "1"; keep(); draw(0); });
    $("[data-status]", page).addEventListener("change", (e) => { filter.status = e.target.value; filter.page = "1"; keep(); draw(0); });
    $("[data-kind]", page).addEventListener("change", (e) => { filter.kind = e.target.value; filter.page = "1"; keep(); draw(0); });
    // All: every test case the search and status leave, on every page
    $("[data-all]", page).addEventListener("change", (e) => {
      shown().filter(isUi).forEach((t) => { if (e.target.checked) picked.add(t.name); else picked.delete(t.name); });
      $$("[data-pick]", page).forEach((c) => { c.checked = picked.has(c.dataset.pick); });
      paintPicked();
    });
    $$("[data-job]", page).forEach((b) => b.addEventListener("click", () => jobDialog(b.dataset.job, ctx, [...picked], tests.filter(isUi))));
    $$("[data-tc-export]", page).forEach((b) => b.addEventListener("click", () => {
      location.href = forApp(`/api/testcases/export?format=${b.dataset.tcExport}&${[...picked].map((n) => `test=${enc(n)}`).join("&")}`);
    }));
  }
  const gen = $("[data-gen-api]", page);
  if (gen) gen.addEventListener("click", () => generateApi(ctx.app));
  const buildApi = $("[data-build-api]", page);
  if (buildApi) buildApi.addEventListener("click", () => buildApiTests(ctx.app));
  $$("[data-adopt]", page).forEach((b) => b.addEventListener("click", async () => {
    try {
      await api(`/api/testcases/${enc(b.dataset.adopt)}/app`, { method: "POST", body: { app: ctx.app } });
      toast(`${b.dataset.adopt}: added to ${ctx.app}`, "ok");
      testCases(page, ctx);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  $$("[data-undelete]", page).forEach((b) => b.addEventListener("click", async () => {
    try {
      const res = await api(`/api/deleted-testcases/${enc(b.dataset.undelete)}/restore`, { method: "POST", body: {} });
      toast(`${res.name}: restored`, "ok");
      testCases(page, ctx);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
}

// The list's status choices: each one's label and which test cases it shows.
const failed = (t) => !!t.last_report && (isFailedResult(t.last_report.result) || (!t.last_report.result && !!t.last_report.error));
const SHOW = {
  all: { label: "All", test: () => true },
  needs: { label: "Needs fixing", test: (t) => t.problems.length > 0 || t.warnings.length > 0 },
  not_built: { label: "Not built", test: (t) => !t.published },
  built: { label: "Built", test: (t) => !!t.published },
  failing: { label: "Last run failed", test: failed },
  passing: { label: "Last run passed", test: (t) => !!t.last_report && t.last_report.result === "PASS" },
  not_run: { label: "Not run", test: (t) => !t.last_report },
};

// The search and status choice this viewer left the list with (kept in the browser only).
// An API case has no pick box: the "All" box, the counts and the export take UI cases only (an API case may share a UI case's name).
const isUi = (t) => t.kind !== "api";
const KINDS = { all: "All types", ui: "UI", api: "API" };

// "Generate API test cases": the application's requirement documents, the AI proposes cases.
async function generateApi(app) {
  const info = await api(`/api/api-cases/${enc(app)}/documents`).catch((e) => ({ error: errorText(e) }));
  const problem = info.error || (!info.openapi ? "Set the API description file (OpenAPI) in Administration > Applications & environments > API first."
    : !info.documents.length ? "Set the requirement documents in the application's API settings first."
    : !info.environments.length ? "Give an environment an API address (Administration > Applications & environments) first." : "");
  const d = dialog(`<h2>Generate API test cases: ${esc(app)}</h2>
    ${problem ? `<div class="note bad">${esc(problem)}</div>` : `<p class="muted small">The AI reads the documents you pick and the API description, and proposes test cases. Nothing is run. A case the AI finds problems in is not built; its problems are listed when you build.</p>
    <div>${info.documents.map((x) => `<label class="check" style="display:block"><input type="checkbox" data-doc value="${esc(x.name)}" checked ${x.exists ? "" : "disabled"}> ${esc(x.name)}${x.exists ? "" : " (missing)"}</label>`).join("")}</div>
    <p><label>API address of <select data-env>${info.environments.map((e) => `<option>${esc(e)}</option>`).join("")}</select></label></p>
    ${info.cases ? `<label class="check"><input type="checkbox" data-replace> This application has ${info.cases} API test cases: generate again, replacing them (a copy is kept)</label>` : ""}`}
    <div class="toolbar" style="margin-top:12px">${problem ? "" : '<button class="btn primary" data-go>Generate</button>'}<button class="btn" data-close>Close</button></div>`);
  const go = $("[data-go]", d.el);
  if (go) go.addEventListener("click", async () => {
    try {
      const r = await api(`/api/api-cases/${enc(app)}/generate`, { method: "POST", body: {
        documents: $$("[data-doc]:checked", d.el).map((c) => c.value), env: $("[data-env]", d.el).value,
        replace: !!($("[data-replace]", d.el) || {}).checked } });
      d.close();
      location.hash = `#/build/cases/job/${r.job_id}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// The cases left out of the build, each with its problems: nothing with problems is built silently.
function leftOut(info) {
  const rows = info.left_out || [];
  if (!rows.length) return "";
  return `<div class="note bad" data-left-out><b>${rows.length} API test case${rows.length === 1 ? " is" : "s are"} left out because the AI found problems in ${rows.length === 1 ? "it" : "them"}.</b> Generate again or fix the requirement.
    <ul>${rows.map((c) => `<li data-left-out-case>${esc(c.name)}: ${c.problems.length ? c.problems.map(esc).join("; ") : "problems not recorded"}</li>`).join("")}</ul></div>`;
}

// "Build API tests": the application's API test cases (those the AI found no problems in) written into the project's
// framework, under the application, in its language; a method edited by hand is kept.
async function buildApiTests(app) {
  const info = await api(`/api/api-tests/${enc(app)}`).catch((e) => ({ error: errorText(e) }));
  const problem = info.error || (!info.cases ? "There are no API test cases yet: generate them first."
    : !info.buildable ? "Every API test case has problems, so none can be built: generate them again or fix the requirement."
    : !info.environments.length ? "Give an environment an API address (Administration > Applications & environments) first."
    : !info.framework ? "Choose the project's framework first (Settings > Frameworks)." : "");
  const d = dialog(`<h2>Build API tests: ${esc(app)}</h2>
    ${problem ? `<div class="note bad">${esc(problem)}</div>` : `<p class="muted small">${esc(String(info.buildable))} of ${esc(String(info.cases))} API test cases are built into ${esc(info.framework)}, under ${esc(app)}, in its own language. A test you edited by hand is kept; the others are updated.</p>
    <p><label>Environment <select data-env>${info.environments.map((e) => `<option value="${esc(e.name)}">${esc(e.name)}${e.writes ? "" : " (API tests may not change data)"}</option>`).join("")}</select></label></p>
    <p class="muted small">A case that creates, changes or deletes data is built skipped, with the reason, for an environment that does not let API tests change data.</p>
    ${leftOut(info)}
    <label class="check"><input type="checkbox" data-discard> Discard edits made by hand (write every test again)</label>`}
    <div class="toolbar" style="margin-top:12px">${problem ? "" : '<button class="btn primary" data-go>Build</button>'}<button class="btn" data-close>Close</button></div>`);
  const go = $("[data-go]", d.el);
  if (go) go.addEventListener("click", async () => {
    try {
      const r = await api(`/api/api-tests/${enc(app)}/build`, { method: "POST", body: {
        env: $("[data-env]", d.el).value, discard_edits: !!($("[data-discard]", d.el) || {}).checked } });
      d.close();
      location.hash = `#/build/cases/job/${r.job_id}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// What a test case needs before it builds well: steps without an action word, a secret in a step.
function needsFixing(t) {
  const out = [];
  if (t.problems.length) out.push(`<span class="badge" style="color:var(--bad-text);border-color:var(--bad)" title="${esc(t.problems.join("\n"))}">${t.kind === "api" ? `${t.problems.length} problem${t.problems.length === 1 ? "" : "s"}` : `${t.problems.length} step${t.problems.length === 1 ? "" : "s"} without an action`}</span>`);
  if (t.warnings.length) out.push(`<span class="badge" style="color:var(--warn-text);border-color:var(--warn)" title="${esc(t.warnings.join("\n"))}">secret in a step</span>`);
  return out.join(" ") || '<span class="muted small">—</span>';
}

// The last run of a test: its result (to its run result), the steps located, the mode and when.
function lastRun(t) {
  const r = t.last_report;
  if (!r) return '<span class="muted small">not run</span>';
  return `<a href="${t.kind === "api" && r.href ? esc(r.href) : `#/exec/results/${enc(t.name)}`}">${pill(r.result || (r.error ? "ERROR" : "NO RESULT"))}</a>
    <span class="muted small nowrap">${r.steps ? `${r.located}/${r.steps} located · ` : ""}${esc(r.run || "")} · ${esc(ago(r.at))}</span>`;
}

// Build or run the selected test cases: the Build / Runs' own start form, with those tests ticked.
async function jobDialog(kind, ctx, names, tests) {
  const built = new Set(tests.filter((t) => t.published).map((t) => t.name));
  const left = kind === "run" ? names.filter((n) => !built.has(n)) : [];
  const d = dialog(`<h2>${kind === "build" ? "Build" : "Run"} ${names.length - left.length} test case${names.length - left.length === 1 ? "" : "s"}</h2>
    ${left.length ? `<div class="note warn">Not built, so not run: ${esc(left.join(", "))}</div>` : ""}
    <div data-f><span class="spin"></span></div>
    <div class="toolbar" style="margin-top:12px"><button class="btn primary" data-go>Start</button><button class="btn" data-close>Cancel</button></div>`, { wide: true });
  try {
    const form = await startForm(kind, ctx);
    const box = $("[data-f]", d.el);
    box.innerHTML = form.html;
    form.bind(box);
    setPicked(box, names);
    const go = $("[data-go]", d.el);
    gateStart(form, box, go);
    $("[data-go]", d.el).addEventListener("click", async () => {
      try {
        const ids = await submitJob(kind, form.collect(box));
        d.close();
        location.hash = ids.length ? `${KIND_ROUTE[kind]}/${ids[0]}` : approvalsHome();
      } catch (e) { toast(errorText(e), "bad"); }
    });
  } catch (e) { $("[data-f]", d.el).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
}
