// Jobs: the start forms of a crawl, a build and a run (with quick picks and known risks), and starting the job.

import { api, esc, pill, when, toast, confirmDialog, forApp } from "../ui.js";
import { rangeAttrs } from "./completeness.js";
import { KIND_ROUTE, STEPS, stepName, stepOf } from "./jobshared.js";
import { headedControls, serverScreenOnly } from "./atserver.js";

// ---------------- start forms ----------------

// One list of tests for the Build and the Run form (NEW-120): every test with its own checkbox, a search above it,
// "Select all" for the tests the search shows, and "n of m selected". The form always sends the ticked names.
function testPicker(tests, name, empty) {
  if (!tests.length) return `<div class="empty">${empty || "No test cases found in the tests folder."}</div>`;
  return `<div class="toolbar" style="margin-bottom:6px">
      <input type="search" data-pick-q placeholder="Search tests…" size="24" aria-label="Search tests">
      <label class="check"><input type="checkbox" data-pick-all> Select all</label>
      <span class="muted small" data-pick-count role="status" aria-live="polite"></span></div>
    <div class="tw" data-picklist role="group" aria-label="Tests" style="max-height:220px;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:6px 10px">
    ${tests.map((t) => {
      const last = (t.last_report || {}).result;
      return `<label class="check" data-pick-row="${esc(t.name.toLowerCase())}" style="display:flex;gap:8px;padding:3px 0">
      <input type="checkbox" value="${esc(t.name)}"> <span>${esc(t.name)}
      ${t.published ? '<span class="badge file">built</span>' : '<span class="badge">not built</span>'}
      ${last ? `${pill(last)} <span class="small muted">last run</span>` : ""}</span></label>`;
    }).join("")}
    <div class="empty small" data-pick-none hidden>No test matches the search.</div></div>`;
}

// The names ticked, in the list's order (never "all": the job takes exactly what is ticked).
function readTests(root) {
  return [...root.querySelectorAll("[data-picklist] input:checked")].map((i) => i.value);
}

// A change in the picker (a tick, Select all, a quick pick): what the forms look at again.
const pickerChange = (e) => e.target.matches("[data-picklist] input, [data-pick-all]");

// Tick exactly these names (the quick picks, and the Build / Run buttons of the test cases lists).
export function setPicked(root, names) {
  const boxes = [...root.querySelectorAll("[data-picklist] input")];
  boxes.forEach((i) => { i.checked = names.includes(i.value); });
  if (boxes.length) boxes[0].dispatchEvent(new Event("change", { bubbles: true }));
}

// Start gating, written once: the button is enabled while the form says it can start (NEW-120).
export function gateStart(form, box, btn, hint = false) {
  const ready = () => {
    const ok = !form.startable || !!form.startable(box);
    btn.disabled = !ok;
    if (hint) btn.title = ok ? "" : "Tick at least one test first";
  };
  box.addEventListener("change", ready);
  ready();
}

function bindPicker(root) {
  const q = root.querySelector("[data-pick-q]"), all = root.querySelector("[data-pick-all]");
  if (!q || !all) return;
  const rows = () => [...root.querySelectorAll("[data-pick-row]")];
  const shown = () => rows().filter((r) => !r.hidden).map((r) => r.querySelector("input"));
  const paint = () => {
    const list = shown();
    all.checked = !!list.length && list.every((i) => i.checked);
    all.indeterminate = !all.checked && list.some((i) => i.checked);
    all.disabled = !list.length;
    root.querySelector("[data-pick-count]").textContent = `${readTests(root).length} of ${rows().length} selected`;
    root.querySelector("[data-pick-none]").hidden = !!list.length;
  };
  q.addEventListener("input", () => {
    const words = q.value.trim().toLowerCase();
    rows().forEach((row) => { row.hidden = !!words && !row.dataset.pickRow.includes(words); });
    paint();
  });
  all.addEventListener("change", () => { const on = all.checked; shown().forEach((i) => { i.checked = on; }); paint(); });
  root.addEventListener("change", (e) => { if (e.target.matches("[data-picklist] input")) paint(); });
  paint();
}

// What a build's Start at / End at skip: the stages before Start at reuse what the last build of
// the test made; after End at nothing is published or run.
const STAGE_WORDS = { expand: "the added checks and data marks",
  route: "the identified pages and elements (route.json, the element pool)",
  plan: "the keywords, located elements and page keywords", generate: "the generated suite" };

function stageNote(start, end) {
  start = stepOf(start); end = stepOf(end);
  const from = STEPS.indexOf(start), to = STEPS.indexOf(end);
  const reused = STEPS.slice(0, from).map((s) => STAGE_WORDS[s]).filter(Boolean);
  const head = reused.length ? `Starts at ${stepName(start)}: reuses ${reused.join(", ")} of the test's last build. ` : "Runs every stage. ";
  if (end === "run") return head + "Publishes the tests, then a run runs them — only if the build succeeds.";
  if (end === "publish") return head + "Publishes the tests; nothing runs.";
  return head + `Stops after ${stepName(end)}: ${STEPS.slice(to + 1, -1).map(stepName).join(", ")} and the run are skipped; nothing new is published.`;
}

// The supervisor's mode per stage (Agent configuration › Supervisor): what the build will cost in Claude calls.
function supervisorLine(sup) {
  const stages = Object.entries(sup || {}).filter(([k]) => k.startsWith("SUPERVISE_"))
    .map(([k, v]) => [k.slice(10).toLowerCase(), String(v || "off")]);
  const fix = stages.filter(([, v]) => v === "fix").map(([s]) => s);
  const report = stages.filter(([, v]) => v === "report").map(([s]) => s);
  if (!fix.length && !report.length) return "Supervisor (Claude): off — no Claude calls.";
  return `Supervisor (Claude): ${fix.length ? `fixes ${fix.join(", ")}` : ""}${fix.length && report.length ? "; " : ""}${report.length ? `reports on ${report.join(", ")}` : ""}`
    + ` — about one Claude call per checked stage, up to ${esc(sup.MAX_FIX_ROUNDS ?? "?")} fix round(s). <a href="#/admin/agents/supervisor">Change</a>`;
}

// Quick picks of the build form (GET /api/build/picks): tests whose latest run failed, tests not
// built, tests a page change flagged since their build - one click picks them.
async function quickPicks(root) {
  const box = root.querySelector("[data-picks]");
  let pk;
  try { pk = await api(forApp("/api/build/picks")); } catch (e) { return; }
  const flagged = Object.entries(pk.flagged || {});
  const groups = [
    ["Last run failed", pk.run_failed, "their latest run failed"],
    ["Not built", pk.not_built, "never built"],
    ["Flagged by the crawl", flagged.map(([t]) => t), "a page on their route changed since their build: "
      + flagged.map(([t, ch]) => `${t} (${[...new Set(ch.map((c) => c.page))].join(", ")})`).join("; ")],
  ].filter(([, list]) => list.length);
  if (!groups.length) return;
  box.innerHTML = `<span class="muted">Quick pick:</span>` + groups.map(([label, list, why], i) =>
    `<button class="btn sm" type="button" data-pick="${i}" title="${esc(`${list.join(", ")} — ${why}`)}">${esc(label)} (${list.length})</button>`).join("");
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-pick]");
    if (!b) return;
    const list = groups[Number(b.dataset.pick)][1];
    setPicked(root, list);
  });
}

// Before a build or run starts (GET /api/build/preflight): the scans a build would use and
// the risks the latest build of each picked test found - a run of it is likely to fail there.
async function preflight(root, ctx, tests, { scans = false } = {}) {
  const box = root.querySelector("[data-preflight]");
  if (!box) return null;
  const picked = tests;
  let d;
  try {
    d = await api(forApp(`/api/build/preflight?tests=${encodeURIComponent(picked.join(","))}`));
  } catch (e) { box.innerHTML = ""; return null; }
  const s = d.scans;
  const pick = root.querySelector('[data-f="scans_src"]');
  if (pick && !pick.dataset.filled) {
    pick.dataset.filled = "1";
    pick.innerHTML = (d.crawls || []).map((c, i) => `<option value="crawl:${esc(c.id)}" data-folder="${esc(c.folder)}">${i ? "Crawl" : "Latest crawl"} · ${esc(when(c.at))}${c.states != null ? ` · ${esc(c.states)} states` : ""}</option>`).join("")
      + `<option value="setting" data-folder="${esc(d.setting_folder)}">Settings scans folder (${esc(d.setting_folder.split(/[\\/]/).slice(-3).join("/"))})</option>`
      + `<option value="typed">Another folder…</option>`;
  }
  const scansHtml = !scans ? "" : s.source === "crawl" ? ""
    : `<div class="note ${s.warning ? "warn" : ""}">${s.warning ? esc(s.warning) : `Scans: ${esc(s.folder)} (Settings › Scans folder; ${esc(ctx.app || "this application")} has no crawl).`}</div>`;
  const risky = Object.entries(d.risks || {}).filter(([, r]) => (r.risks || []).length);
  box.innerHTML = scansHtml + (risky.length ? `<div class="note warn"><b>Known risks</b> — the latest build of
    ${risky.map(([t]) => esc(t)).join(", ")} warned where a run is likely to fail:
    <ul class="small" style="margin:6px 0 0">${risky.map(([t, r]) => r.risks.map((x) => `<li><b>${esc(t)}</b>: ${esc(x.text)}
      <a href="${KIND_ROUTE.build}/${esc(r.build)}">build</a></li>`).join("")).join("")}</ul></div>` : "");
  return risky;
}

async function confirmRisks(risky, what) {
  if (!risky || !risky.length) return true;
  const n = risky.reduce((sum, [, r]) => sum + r.risks.length, 0);
  return confirmDialog(`The latest build of ${risky.map(([t]) => t).join(", ")} found ${n} risk(s) where a run is likely to fail `
    + `(listed on the form). Start the ${what} anyway?`, `Start the ${what}`);
}

// A start form: a visible browser opens on the VALIQE server's screen, so it is offered only to a person there (ARC-05).
export async function startForm(kind, ctx) {
  const form = await formOf(kind, ctx);
  const bind = form.bind;
  form.bind = function (root) {
    if (bind) bind.call(this, root);
    serverScreenOnly("headed", headedControls(root), root);
  };
  return form;
}

// NEW-326: the crawl form's sign-in identities are their names from the project's application list (/api/context,
// read by anyone in the project, names only): the full identity details stay with those who may see sign-in
// secrets. An application whose crawl config cannot be read says so in plain words (not its file or error text).
function identityOptions(ctx, app) {
  const row = ctx.apps.find((a) => a.app === app);
  return `<option value="">guest</option>` + ((row && row.identities) || []).map((n) => `<option>${esc(n)}</option>`).join("");
}

function identityNote(ctx, app) {
  const row = ctx.apps.find((a) => a.app === app);
  return row && row.error ? `<span class="note bad">The sign-in identities of ${esc(app)} could not be read: its crawl configuration has an error. Only guest can be chosen until it is fixed.</span>` : "";
}

async function formOf(kind, ctx) {
  const agentsReply = await api("/api/agents");
  const agents = agentsReply.agents;
  const healDefault = agentsReply.selfheal_default !== false;       // the setting selfheal.enabled: the tick's starting state
  const vals = (id) => Object.fromEntries(agents.find((a) => a.id === id).params.map((p) => [p.key, p.value]));
  const spec = (id, key) => agents.find((a) => a.id === id).params.find((p) => p.key === key);
  if (kind === "crawl") {
    const v = vals("crawler");
    const app = ctx.app;
    const envs = (ctx.environments[app] || []).map((e) => e.name);
    return {
      html: `<div class="toolbar">
        <label>Application<select data-f="app">${ctx.apps.map((a) => `<option ${a.app === app ? "selected" : ""}>${esc(a.app)}</option>`).join("")}</select></label>
        <label>Environment<select data-f="env">${envs.map((e) => `<option ${e === ctx.env ? "selected" : ""}>${esc(e)}</option>`).join("")}</select></label>
        <label>Mode<select data-f="mode"><option value="site">Site (discover pages)</option><option value="pages">Pages in the config</option><option value="page">One page or journey</option></select></label>
        <label>Page / journey<input data-f="page" placeholder="name" size="14"></label>
        <label>Identity<select data-f="identity">${identityOptions(ctx, app)}</select></label><span class="small" data-ident-note>${identityNote(ctx, app)}</span>
        <label>Workers<input data-f="workers" value="${esc(v.workers || "")}" placeholder="config" size="5"></label>
        <label>Max hours<input data-f="max_hours" type="number" step="any" value="${esc(v.max_hours ?? "")}" placeholder="config" style="width:90px"></label>
        <label>Rounds<input data-f="rounds" type="number" value="${esc(v.rounds ?? "")}" placeholder="config" style="width:80px"></label>
        <label title="Actions in from a page as opened, for this run only (the crawl config is not changed)">Max depth<input data-f="max_depth" type="number" ${rangeAttrs(spec("crawler", "max_depth"))} value="${esc(v.max_depth ?? "")}" placeholder="config" style="width:80px"></label>
        <label title="Time a page is crawled, for this run only (the crawl config is not changed)">Minutes per page<input data-f="max_minutes_per_page" type="number" ${rangeAttrs(spec("crawler", "max_minutes_per_page"))} value="${esc(v.max_minutes_per_page ?? "")}" placeholder="config" style="width:90px"></label>
        <label title="States recorded on a page, for this run only (the crawl config is not changed)">States per page<input data-f="max_states_per_page" type="number" ${rangeAttrs(spec("crawler", "max_states_per_page"))} value="${esc(v.max_states_per_page ?? "")}" placeholder="config" style="width:80px"></label>
        <label class="check"><input type="checkbox" data-f="headed" ${v.headed ? "checked" : ""}> Show browser</label>
        </div>`,
      bind(root) {
        const g = (k) => root.querySelector(`[data-f="${k}"]`);
        g("app").addEventListener("change", () => {
          const a = g("app").value;
          g("env").innerHTML = (ctx.environments[a] || []).map((e) => `<option>${esc(e.name)}</option>`).join("");
          g("identity").innerHTML = identityOptions(ctx, a);
          root.querySelector("[data-ident-note]").innerHTML = identityNote(ctx, a);
        });
      },
      collect(root) {
        const g = (k) => root.querySelector(`[data-f="${k}"]`);
        const body = { app: g("app").value, env: g("env").value, mode: g("mode").value, headed: g("headed").checked };
        if (g("page").value.trim()) body.page = g("page").value.trim();
        if (g("identity").value) body.identity = g("identity").value;
        if (g("workers").value.trim()) body.workers = g("workers").value.trim();
        if (g("max_hours").value) body.max_hours = Number(g("max_hours").value);
        if (g("rounds").value) body.rounds = Number(g("rounds").value);
        if (g("max_depth").value !== "") body.max_depth = Number(g("max_depth").value);
        if (g("max_minutes_per_page").value !== "") body.max_minutes_per_page = Number(g("max_minutes_per_page").value);
        if (g("max_states_per_page").value !== "") body.max_states_per_page = Number(g("max_states_per_page").value);
        return body;
      },
    };
  }
  const tests = await api(forApp("/api/tests"));
  if (kind === "build") {
    const v = vals("orchestrator");
    const sup = vals("supervisor");
    const r = vals("runner");
    const endLabel = (s) => (s === "run" ? "Run test (a run follows)" : stepName(s));
    let targets = [];
    try { targets = (await api("/api/build/targets")).frameworks; } catch (e) { /* the active framework */ }
    return {
      html: `${testPicker(tests, "b")}<div class="toolbar small" data-picks style="margin-top:6px"></div>
        <div class="toolbar" style="margin-top:8px">
        <label title="The framework the build writes its pages, tests and data into, and the run after it runs from">Publish into<select data-f="publish_framework">${targets.map((t) => `<option value="${esc(t.name)}" ${t.active ? "selected" : ""}>${esc(t.name)}${t.active ? " (active)" : ""}</option>`).join("")}</select></label>
        <span class="muted small" data-publish-note></span>
        </div>
        <div class="toolbar" style="margin-top:8px">
        <label>Start at<select data-f="start_at">${STEPS.slice(0, -1).map((s) => `<option value="${s}" ${s === stepOf(v.start_at) ? "selected" : ""}>${stepName(s)}</option>`).join("")}</select></label>
        <label>End at<select data-f="end_at">${STEPS.map((s) => `<option value="${s}" ${s === stepOf(v.end_at || "run") ? "selected" : ""}>${endLabel(s)}</option>`).join("")}</select></label>
        </div><p class="muted small" data-end-note></p>
        <details class="more"${v.fresh || v.discard_edits || v.reset_data ? " open" : ""}><summary class="small">More options: scans, tests at once, the model, hand edits, the run</summary>
        <div class="toolbar" style="margin-top:8px">
        <label title="The crawl whose pages the build locates the steps on">Scans<select data-f="scans_src"><option value="">the latest crawl</option></select></label>
        <label data-typed hidden>Folder<input data-f="scans_dir" placeholder="a folder of scans" size="28"></label>
        <label>Tests at once<input data-f="overlap" type="number" min="1" max="8" value="${esc(v.overlap)}" style="width:80px"></label>
        <label class="check" title="The model works out the steps again instead of reusing its last answer"><input type="checkbox" data-f="fresh" ${v.fresh ? "checked" : ""}> Ask the model again</label>
        <label class="check" title="Publish the generated pages and tests only: edits made by hand to them are not kept. The test data sheet keeps its values."><input type="checkbox" data-f="discard_edits" ${v.discard_edits ? "checked" : ""}> Discard edits made by hand</label>
        <label class="check" title="Replaces the testers' values in the test data files with the test case's. The old files are kept aside."><input type="checkbox" data-f="reset_data" ${v.reset_data ? "checked" : ""}> Reset testers' data files</label>
        </div>
        <p class="muted small">Reset testers' data files: the testers' values are replaced by the test case's; the old files are kept aside. Leave it off to keep the testers' values.</p>
        <div class="toolbar" data-run-opts style="margin-top:8px">
        <label>Run mode<select data-f="mode"><option value="live" ${r.mode === "live" ? "selected" : ""}>Live</option><option value="dry" ${r.mode === "dry" ? "selected" : ""}>Dry run</option></select></label>
        <label>Browser<select data-f="browser"><option ${r.browser === "headless" ? "selected" : ""}>headless</option><option ${r.browser === "headed" ? "selected" : ""}>headed</option></select></label>
        <label>Run timeout (s)<input data-f="run_timeout" type="number" min="0" value="${esc(r.run_timeout)}" style="width:100px"></label>
        <label class="check" title="As on the Run form. Each discovery round runs the test again from its first step. Ticked: once a step that does what the application's deny actions name (send, delete, confirm ...) has run, no further round is made, so it is not done twice. Unticked: the rounds go on regardless - for a test system where repeating is harmless."><input type="checkbox" data-f="discover_deny"> Respect deny actions in discovery</label>
        </div></details><p class="muted small" data-supervisor>${supervisorLine(sup)}</p><div data-preflight></div>`,
      risky: null,
      bind(root) {
        this.root = root;
        bindPicker(root);
        const g = (k) => root.querySelector(`[data-f="${k}"]`);
        const typed = () => g("scans_src").value === "typed";
        const check = async () => { this.risky = await preflight(root, ctx, readTests(root), { scans: !typed() || !g("scans_dir").value.trim() }); };
        root.addEventListener("change", (e) => { if (pickerChange(e)) check(); });
        g("scans_src").addEventListener("change", () => { root.querySelector("[data-typed]").hidden = !typed(); check(); });
        g("scans_dir").addEventListener("change", check);
        check();
        quickPicks(root);
        const paint = () => {
          const run = g("end_at").value === "run";
          root.querySelector("[data-run-opts]").style.display = run ? "" : "none";
          root.querySelector("[data-end-note]").textContent = stageNote(g("start_at").value, g("end_at").value);
        };
        g("end_at").addEventListener("change", paint);
        g("start_at").addEventListener("change", paint);
        paint();
        const where = () => {
          const t = targets.find((x) => x.name === g("publish_framework").value);
          root.querySelector("[data-publish-note]").textContent = !t ? "" : `tests go to ${t.tests}`
            + (t.tests_exist ? "" : " (a new folder: the framework's .agent/publish.json can name its own)");
        };
        g("publish_framework").addEventListener("change", where);
        where();
      },
      startable: (root) => readTests(root).length > 0,
      collect(root) {
        const g = (k) => root.querySelector(`[data-f="${k}"]`);
        const body = { tests: readTests(root), start_at: g("start_at").value, end_at: g("end_at").value,
          overlap: Number(g("overlap").value), fresh: g("fresh").checked, discard_edits: g("discard_edits").checked, reset_data: g("reset_data").checked, app: ctx.app, env: ctx.env };
        if (body.end_at === "run") {
          Object.assign(body, { mode: g("mode").value, browser: g("browser").value, run_timeout: Number(g("run_timeout").value) });
          if (!g("discover_deny").checked) body.discover_deny = false;    // as the Run form sends it
        }
        if (g("publish_framework").value) body.publish_framework = g("publish_framework").value;
        // The latest crawl is the default (nothing sent); another crawl or the Settings folder is sent as a folder.
        const src = g("scans_src");
        const opt = src.selectedOptions[0];
        if (src.value === "typed") {
          if (!g("scans_dir").value.trim()) throw new Error("type the folder of scans, or pick a crawl");
          body.scans_dir = g("scans_dir").value.trim();
        } else if (opt && src.selectedIndex > 0 && opt.dataset.folder) body.scans_dir = opt.dataset.folder;
        return body;
      },
      async confirm() {
        if (!(await confirmRisks(this.risky, "build"))) return false;
        const discard = this.root && this.root.querySelector('[data-f="discard_edits"]');
        const reset = this.root && this.root.querySelector('[data-f="reset_data"]');
        if (reset && reset.checked && !(await confirmDialog("Reset the testers' data files? Their values are replaced by the test case's; "
          + "the old files are kept aside.", "Reset and build", { danger: true }))) return false;
        return !(discard && discard.checked) || confirmDialog("Discard the edits made by hand? The build publishes the generated pages "
          + "and tests only; edits made to them by hand are not kept (the test data sheet keeps its values).", "Discard and build", { danger: true });
      },
    };
  }
  const v = vals("runner");
  let held = {};
  try { held = await api(forApp("/api/quarantine")); } catch (e) { /* none */ }
  const heldNames = Object.keys(held);
  // A framework whose own runner runs its tests (its family map, NEW-194): the server names it in runs_with.
  const pw = tests.find((t) => t.runs_with);
  const built = tests.filter((t) => t.published);
  // NEW-75: the application's built API tests: run with the picked tests, or alone, by the framework's own runner
  let apiInfo = null;
  try { apiInfo = ctx.app ? await api(`/api/api-tests/${encodeURIComponent(ctx.app)}`) : null; } catch (e) { /* none */ }
  const apiBuilt = !!(apiInfo && apiInfo.suite);
  const empty = !tests.length ? "" : `None of this application's ${tests.length} test case(s) is built${pw ? ` for ${esc(pw.framework)}` : ""} yet: build them in <a href="#/build/builds">Builds</a> first.`;
  return {
    html: `${apiBuilt ? `<p class="toolbar"><label title="The application's API tests are run by ${esc(apiInfo.framework || "the framework")}'s own runner against this environment's API address. They have no page, so nothing heals them.">API tests of ${esc(ctx.app)}
        <select data-f="api_tests"><option value="">Not run</option><option value="with">Run with the tests picked below</option><option value="only">Run alone</option></select></label></p>` : ""}
      ${testPicker(built, "r", empty)}
      ${pw ? `<p class="note small">These tests run with ${esc(pw.runs_with_label)} in ${esc(pw.framework)}. With discovery rounds, each round runs the test's own script: where a step fails on a page the crawl lacks, the page is captured and the test built again, which writes its script again. When the rounds end with the test passing, that is the run; when they end without it, the framework's own run of the published test follows. Both use the test data in the framework (Apps/&lt;app&gt;/Data/&lt;test&gt;.xlsx); a build keeps what you put there. To run other spec files, use <a href="#/exec/suites">Suite runs</a>.</p>` : ""}
      <div class="toolbar" style="margin-top:8px">
      <label>Mode<select data-f="mode"><option value="live" ${v.mode === "live" ? "selected" : ""}>Live</option><option value="dry" ${v.mode === "dry" ? "selected" : ""}>Dry run</option></select></label>
      <label>Browser<select data-f="browser"><option ${v.browser === "headless" ? "selected" : ""}>headless</option><option ${v.browser === "headed" ? "selected" : ""}>headed</option></select></label>
      <label>Parallel<input data-f="parallel" type="number" min="1" max="16" value="${esc(v.parallel)}" style="width:80px"></label>
      <label>Timeout (s)<input data-f="run_timeout" type="number" min="0" value="${esc(v.run_timeout)}" style="width:100px"></label>
      <label class="check" title="Live: a step whose locator no longer matches is healed while the test runs by the standalone selfheal, and the change is proposed on the run's page (Accept writes a patch). Ticked at the start unless Administration › Settings › Self-healing turns that off. Where self-healing is not installed on this server, the run is refused with the message saying how to install it. Not with discovery rounds${pw ? " (the rounds' own run; the framework's run still heals)" : ""} or a parallel run of all tests."><input type="checkbox" data-f="selfheal" ${healDefault ? "checked" : ""}> Self-healing</label>
      <label title="Live, Parallel 1: where a step fails because its page was not crawled, the page is captured into the crawl and the test built again, at most this many rounds (0: off)${pw ? `; then the ${esc(pw.runs_with_label)} run` : ""}">Discovery rounds<input data-f="discover" type="number" min="0" max="10" value="${esc(v.discover ?? 0)}" style="width:80px"></label>
      <label class="check" title="Each discovery round runs the test again from its first step. Ticked: once a step that does what the application's deny actions name (send, delete, update ...) has run, no further round is made, so it is not done twice. Unticked: the rounds go on regardless - for a test system where repeating is harmless."><input type="checkbox" data-f="discover_deny"> Respect deny actions in discovery</label>
      </div><p class="muted small">Runs the published suites. Only built tests are listed.</p>
      ${heldNames.length ? `<p class="small"><label class="check"><input type="checkbox" data-f="include_quarantined"> Include tests in quarantine</label>
        <span class="muted">— a run of all tests leaves out ${heldNames.map(esc).join(", ")} (<a href="#/exec/flaky">Flakiness &amp; quarantine</a>)</span></p>` : ""}
      <div data-preflight></div>`,
    risky: null,
    bind(root) {
      bindPicker(root);
      const check = async () => { this.risky = await preflight(root, ctx, readTests(root)); };
      root.addEventListener("change", (e) => { if (pickerChange(e)) check(); });
      check();
      // Where a run cannot heal the tick is off and says why (the server leaves it out the same way).
      const g = (k) => root.querySelector(`[data-f="${k}"]`);
      const heal = g("selfheal"), label = heal.closest("label"), asked = label.title;
      let wanted = heal.checked;
      heal.addEventListener("change", () => { if (!heal.disabled) wanted = heal.checked; });
      const sync = () => {
        const why = (g("api_tests") && g("api_tests").value === "only") ? "API tests have no page"
          : g("mode").value !== "live" ? "a dry run opens no page"
          : (!pw && Number(g("discover").value || 0) > 0) ? "discovery rounds heal with the run's own capture"
          : "";
        heal.disabled = !!why;
        heal.checked = why ? false : wanted;
        label.title = why ? `Off: ${why}. ${asked}` : asked;
      };
      root.addEventListener("change", sync);
      root.addEventListener("input", sync);
      sync();
    },
    confirm() { return confirmRisks(this.risky, "run"); },
    // at least one test ticked (or only the API tests, which need none)
    startable: (root) => readTests(root).length > 0 || (root.querySelector('[data-f="api_tests"]') || {}).value === "only",
    collect(root) {
      const g = (k) => root.querySelector(`[data-f="${k}"]`);
      const body = { tests: readTests(root), mode: g("mode").value, browser: g("browser").value,
        parallel: Number(g("parallel").value), run_timeout: Number(g("run_timeout").value),
        discover: Number(g("discover").value || 0), app: ctx.app, env: ctx.env };
      if (g("api_tests") && g("api_tests").value) body.api_tests = g("api_tests").value;
      if (body.api_tests === "only") body.tests = "all";          // the picks are not used: only the API tests run
      if (g("include_quarantined") && g("include_quarantined").checked) body.include_quarantined = true;
      if (!g("discover_deny").checked) body.discover_deny = false;
      // (a box off because the run cannot heal says nothing: the server gives the reason on the run's page)
      if (!g("selfheal").disabled) body.selfheal = g("selfheal").checked;       // the tick decides for this run; its starting state is the setting
      return body;
    },
  };
}

const ENDPOINT = { crawl: "/api/crawl", build: "/api/build", run: "/api/run" };

export async function submitJob(kind, body) {
  if (Array.isArray(body.tests) && !body.tests.length) throw new Error("pick at least one test");
  const res = await api(ENDPOINT[kind], { method: "POST", body });
  if (res.approval) {        // its environment needs approval (GAP-22): the request waits on Execution › Approvals
    toast(res.message, "ok");
    return [];
  }
  toast(`${res.jobs.length} ${kind} job(s) queued`, "ok");
  document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
  return res.jobs;
}
