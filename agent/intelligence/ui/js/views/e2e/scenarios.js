// Scenarios (Automation Scenario Builder): end-to-end scenarios across frameworks, made of the frameworks'
// whole tests (e2e/ and qeip/e2e_bridge.py, API under /api/e2e). One scenario, two editors: a compact list
// (automation testers) and a guided drag-and-drop (manual testers). A test can leave lines out; a test built from
// keywords of one framework is a scenario too. The "Values between steps" tab (route .../flow) gives each step
// its values from the steps before it; Test data and Run use the saved scenario. (A keyword step in an older scenario
// still shows and runs.) The words on these screens are a business tester's: the technical forms ({{step.Column}},
// Robot syntax, run options) stay behind an "Advanced" fold.

import { leaveGuard, access, api, esc, pill, table, toast, dialog, confirmDialog, errorText, storage, gate, $, $$ } from "../../ui.js";
import { API, LISTS, MODE_KEY, ROUTE, SEP, TABS, askRunAnyway, draftKey, enc, fwHidden, managesScenarios, movesScenarios, stepName, uid, setHidden, setIndex } from "./shared.js";
import { followRun, personTurn, runningJob } from "./runs.js";
import { testDataPanel } from "./testdata.js";
import { installModel } from "./editor/model.js";
import { installHeader } from "./editor/header.js";
import { installSave } from "./editor/save.js";
import { installTabs } from "./editor/tabs.js";
import { installPalette } from "./editor/palette.js";
import { installCards } from "./editor/cards.js";
import { installFlow } from "./editor/flow.js";
import { installDatalinks } from "./editor/datalinks.js";
import { installCopy } from "./editor/copy.js";
import { installNeeds } from "./editor/needs.js";
import { installData } from "./editor/data.js";
import { installRuntab } from "./editor/runtab.js";
import { installKinds } from "./editor/kinds.js";
import { installBlocks } from "./editor/blocks.js";
import { installPreview } from "./editor/preview.js";
export async function scenarios(page, ctx, rest, parts = []) {
  if (rest) return editor(page, ctx, parts[0], parts[1]);
  return scenarioList(page, ctx, LISTS.scenarios);
}

async function scenarioList(page, ctx, view) {
  const home = view.home();
  page.innerHTML = `<h1>${esc(view.title)}</h1><p class="sub">${esc(view.sub)}</p><span class="spin"></span>`;
  const d = await api(`${API}/scenarios${view.query}`);
  setHidden(new Set(d.scenarios.flatMap((s) => s.hidden_frameworks || [])));
  const last = await latestRuns();
  const manage = managesScenarios(d.persona);
  page.innerHTML = `<h1>${esc(view.title)}</h1>
    <p class="sub">${esc(view.sub)}</p>
    ${d.persona ? `<div class="note small" data-persona-note>Your persona is <b>${esc(d.persona.name)}</b>: you see the scenarios with a step in its applications.</div>` : ""}
    <div class="toolbar" style="margin-bottom:12px">${manage ? `<button data-perm="asb.scenario" class="btn primary" data-new>${esc(view.newLabel)}</button>
      <button data-perm="asb.scenario" class="btn" data-import title="A scenario exported from this or another project, into this project">Import…</button>
      <input type="file" accept=".json,application/json" data-import-file hidden>` : ""}
      ${manage ? `<a class="small" href="${ROUTE.dupscen}">Duplicate scenario checker →</a>` : ""}<a class="small" href="${ROUTE.runs}">Scenario runs →</a>
      ${d.scenarios.length ? `<button data-perm="asb.run" class="btn primary" data-runpicked disabled style="margin-left:auto" title="Runs the ticked scenarios one after the other, as one batch: the next starts when the one before ends">▶ Run selected</button>` : ""}</div>
    <div data-runbox></div>
    <div class="card">${table([
      { label: "", html: (s) => `<input type="checkbox" data-pick="${esc(s.name)}" aria-label="Choose ${esc(s.name)} for a batch run">` },
      { label: "Scenario", html: (s) => `<a href="${home}/${enc(s.name)}"><b>${esc(s.name)}</b></a>${s.description ? `<div class="small muted">${esc(s.description)}</div>` : ""}${s.by_hand ? `<div class="small handnote" data-handline="${esc(s.name)}">${handSwitches(s.name, s.by_hand)}</div>` : ""}` },
      // Test data (owner, 10 Dec): opens the scenario's sheet as a grid below the list (testdata.js)
      { label: "Test Data", cls: "nowrap", html: (s) => `<button class="btn sm" data-testdata="${esc(s.name)}" aria-expanded="false" title="The values to give this scenario, a row per run: opens below the list">Test data</button>` },
      { label: "Steps", cls: "num", value: (s) => s.steps },
      { label: "Status", cls: "nowrap", html: (s) => `<span data-status>${statusHtml(last[s.name])}</span>` },
      { label: "Last run", cls: "nowrap", html: (s) => `<span data-when>${lastRunHtml(last[s.name])}</span>` },
      { label: "Run", cls: "nowrap", html: (s) => `<button data-perm="asb.run" class="btn sm" data-runone="${esc(s.name)}" title="Runs the saved scenario with its test data; its status, time and report show on its row">▶ Run</button>` },
      { label: "Report", cls: "nowrap", html: (s) => `<span data-report>${reportHtml(last[s.name])}</span>` },
      // no Duplicates column: the Duplicate scenarios page and the editor's card show them
      ...(movesScenarios(d.persona) ? [{ label: "", html: (s) => `<button data-perm="asb.manage" class="btn sm" data-export="${esc(s.name)}" title="Save the scenario as a file, to import into another project">Export</button> <button data-perm="asb.manage" class="btn sm" data-copy="${esc(s.name)}">Copy</button> <button data-perm="asb.manage" class="btn sm danger" data-del="${esc(s.name)}">Delete</button>` }] : []),
    ], d.scenarios, { empty: view.empty, rowAttr: (s) => `data-scenario="${esc(s.name)}"` })}</div>
    <div data-databox></div>`;
  // Select all: in the head of the ticks' column, before Scenario (the table's labels are words only)
  const tickHead = $(".card thead th", page);
  if (tickHead) tickHead.innerHTML = '<input type="checkbox" data-pickall title="Select all" aria-label="Select all scenarios">';
  const newButton = $("[data-new]", page);        // left out for those who may not keep scenarios (Executor, a persona)
  if (newButton) newButton.addEventListener("click", () => newScenario(home));
  $$("[data-export]", page).forEach((b) => b.addEventListener("click", async () => {
    try {
      const file = await api(`${API}/scenarios/${enc(b.dataset.export)}/export`);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(file, null, 2)], { type: "application/json" }));
      a.download = `${b.dataset.export}.scenario.json`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  const picker = $("[data-import-file]", page);
  if (picker) {
    $("[data-import]", page).addEventListener("click", () => picker.click());
    picker.addEventListener("change", async () => {
      const chosen = picker.files[0];
      picker.value = "";
      if (chosen) importScenario(await chosen.text(), home, () => scenarioList(page, ctx, view));
    });
  }
  $$("[data-copy]", page).forEach((b) => b.addEventListener("click", async () => {
    try { const c = await api(`${API}/scenarios/${enc(b.dataset.copy)}/copy`, { method: "POST", body: {} }); location.hash = `${home}/${enc(c.name)}`; }
    catch (e) { toast(errorText(e), "bad"); }
  }));
  $$("[data-del]", page).forEach((b) => b.addEventListener("click", async () => {
    if (!(await confirmDialog(`Delete the scenario "${b.dataset.del}"? A copy is kept in Results\\Deleted Scenarios.`, "Delete", { danger: true }))) return;
    try { await api(`${API}/scenarios/${enc(b.dataset.del)}/delete`, { method: "POST", body: {} }); toast("Scenario deleted", "ok"); scenarioList(page, ctx, view); }
    catch (e) { toast(errorText(e), "bad"); }
  }));
  bindListRuns(page, home, d.scenarios);
  bindHandSwitches(page, Object.fromEntries(d.scenarios.map((s) => [s.name, s])));
  return bindTestData(page, home);
}

// A row's Test data: the scenario's sheet as a grid below the list, one scenario at a time (its button again closes
// it; unsaved changes are asked about first). Returns what to do when the screen is left.
function bindTestData(page, home) {
  const box = $("[data-databox]", page);
  let panel = null;
  const mark = () => $$("[data-testdata]", page).forEach((b) => {
    const open = !!panel && panel.name === b.dataset.testdata;
    b.setAttribute("aria-expanded", String(open));
    b.classList.toggle("primary", open);
  });
  $$("[data-testdata]", page).forEach((b) => b.addEventListener("click", async () => {
    const again = panel && panel.name === b.dataset.testdata;
    if (panel && panel.dirty() && !(await confirmDialog("The test data of \"" + panel.name + "\" has unsaved changes. Close it without saving?", "Close"))) return;
    if (panel) panel.close();
    if (!again) panel = testDataPanel(box, b.dataset.testdata, { home, onClose: () => { panel = null; mark(); } });
    mark();
  }));
  return () => { leaveGuard.check = null; };
}

// each scenario's latest run (the runs come newest first); {} when they cannot be read (the cells stay empty)
async function latestRuns() {
  const last = {};
  try { for (const r of (await api(`${API}/runs?latest=1`)).runs) if (r.scenario && !last[r.scenario]) last[r.scenario] = r; }
  catch (e) { /* the Status and Last run columns stay empty */ }
  return last;
}
// The person's own steps of a scenario (their persona's) on its row: Manual or Auto for each, changed right here
// and kept for their next runs (PUT .../my-steps); the row's Run and a batch use it as it stands. Each step by its
// name, one to a line (its number when it has no name)
function handSwitches(scenario, h) {
  return h.list.map((s) => {
    const auto = (h.auto || []).includes(s.id);
    const group = ["hand", scenario, s.id].join("|");      // one pair of radios per step
    return `<div title="Step ${esc(s.no)}${h.persona ? `, done as ${esc(h.persona)}` : ""}">✋ ${esc(stepName(s))}
      <label class="check small"><input type="radio" data-perm="asb.run" name="${esc(group)}" value="manual" ${auto ? "" : "checked"}> Manual</label>
      <label class="check small"><input type="radio" data-perm="asb.run" name="${esc(group)}" value="auto" data-handauto="${esc(s.id)}" ${auto ? "checked" : ""}> Auto</label></div>`;
  }).join("");
}
function bindHandSwitches(page, byName) {
  $$("[data-handline]", page).forEach((line) => line.addEventListener("change", async () => {
    const s = byName[line.dataset.handline];
    const auto = $$("[data-handauto]", line).filter((r) => r.checked).map((r) => r.dataset.handauto);
    $$("input", line).forEach((r) => { r.disabled = true; });
    try {
      const saved = await api(`${API}/scenarios/${enc(s.name)}/my-steps`, { method: "PUT", body: { auto_steps: auto } });
      s.by_hand = saved || s.by_hand;
      toast("Saved: your next runs use this choice", "ok");
    } catch (e) { toast(errorText(e), "bad"); }
    line.innerHTML = handSwitches(s.name, s.by_hand);   // as kept (unchanged when the save failed)
    gate(line);
  }));
}

// a scenario's latest run: its result, and its report once it has one
const statusHtml = (r) => (r ? pill(r.status) : '<span class="small muted">not run</span>');
const reportHtml = (r) => {
  const report = r && (r.execution || r.report);
  return report ? `<a class="small" href="${esc(report)}" target="_blank" rel="noopener">report</a>` : '<span class="small muted">—</span>';
};
const lastRunHtml = (r) => (r ? `<span class="small">${esc((r.started || "").replace("T", " "))}</span>` : '<span class="small muted">—</span>');

// Run on a row, and the ticked rows one after the other (one job, POST /api/e2e/runs/batch): what the check finds
// missing stops a run before it starts (the scenario's Run tab lists it); the run is followed in the box above the
// list, and the rows' Status and Last run show each result as it comes
function bindListRuns(page, home, scenarios) {
  const byName = Object.fromEntries(scenarios.map((s) => [s.name, s]));
  const box = $("[data-runbox]", page);
  const picks = $$("[data-pick]", page);
  const runPicked = $("[data-runpicked]", page);
  const pickAll = $("[data-pickall]", page);
  let stopFollow = null, refresh = null;
  const chosen = () => picks.filter((c) => c.checked).map((c) => c.dataset.pick);
  const showPicked = () => {
    if (!runPicked) return;
    const n = chosen().length;
    runPicked.textContent = n ? `▶ Run selected (${n})` : "▶ Run selected";
    runPicked.disabled = !n;
    gate(runPicked);                      // still disabled for a role that may not run
    pickAll.checked = n > 0 && n === picks.length;
    pickAll.indeterminate = n > 0 && n < picks.length;
  };
  picks.forEach((c) => c.addEventListener("change", showPicked));
  if (pickAll) pickAll.addEventListener("change", () => { picks.forEach((c) => { c.checked = pickAll.checked; }); showPicked(); });

  // the rows' Status and Last run from the latest runs; again every few seconds while a run started here goes on
  async function paint() {
    const last = await latestRuns();
    $$("tr[data-scenario]", page).forEach((tr) => {
      const r = last[tr.dataset.scenario];
      if (!r) return;
      $("[data-status]", tr).innerHTML = statusHtml(r);
      $("[data-when]", tr).innerHTML = lastRunHtml(r);
      $("[data-report]", tr).innerHTML = reportHtml(r);
    });
  }
  function watch(names) {
    clearInterval(refresh);
    names.forEach((n) => { const at = $(`tr[data-scenario="${CSS.escape(n)}"] [data-status]`, page); if (at) at.innerHTML = pill("RUNNING"); });
    refresh = setInterval(() => { if (!page.isConnected) { clearInterval(refresh); return; } paint(); }, 5000);
  }
  function follow(job, names) {
    if (stopFollow) stopFollow();
    watch(names);
    const done = () => { clearInterval(refresh); refresh = null; paint(); $$("[data-runone]", page).forEach((b) => { b.disabled = false; gate(b); }); };
    if (names.length === 1) {
      stopFollow = followRun(box, job, { console: false, onDone: done });
      return;
    }
    // a batch: each row's Status shows its scenario's result as it ends; this box says the batch goes on and stops it
    box.innerHTML = `<div class="card runprogress" style="margin-top:12px" data-batch><div class="toolbar"><span data-st>${pill("RUNNING")}</span>
      <span class="small">Batch of ${esc(names.length)} scenarios, one after the other: ${esc(names.join(", "))}</span>
      <button data-perm="asb.run" class="btn sm danger" data-stop style="margin-left:auto" title="Ends the scenario running; the scenarios after it are not run">■ Stop</button></div>
      <div data-manual style="margin-top:8px"></div></div>`;
    gate(box);
    const turn = personTurn($("[data-manual]", box), job, { named: true });   // a step of the batch done by hand (Continue) or a Checkpoint: here too
    $("[data-stop]", box).addEventListener("click", async (e) => {
      e.target.disabled = true;
      try { await api(`${API}/jobs/${enc(job)}/stop`, { method: "POST", body: {} }); toast("Stopping the batch", "ok"); }
      catch (err) { e.target.disabled = false; toast(errorText(err), "bad"); }
    });
    let ended = false;
    const tick = async () => {
      if (ended || !page.isConnected) return;
      try {
        const j = await api(`${API}/jobs/${enc(job)}?since=1000000`);
        $("[data-st]", box).innerHTML = pill(j.status);
        if (j.status !== "RUNNING") { ended = true; $("[data-stop]", box).hidden = true; turn.clear(); done(); return; }
        await turn.show();
      } catch (e) { /* asked again below */ }
      setTimeout(tick, 4000);
    };
    tick();
    stopFollow = () => { ended = true; };
  }

  // the check before a live run (as the Run tab's): every data row planned, nothing run. The names ready to run,
  // or null when one is not (said, with the way to its Run tab) or the person chose not to run several rows
  async function ready(names, auto) {
    const rows = [];
    for (const name of names) {
      let c;
      // the person's steps chosen Auto are checked as automated steps ("," then their ids: see the check's route)
      const chosen = auto && auto[name] ? `&auto=${enc(`,${auto[name].join(",")}`)}` : "";
      try { c = await api(`${API}/scenarios/${enc(name)}/check?rows=&from=&until=&environment=${chosen}`); }
      catch (e) { toast(`${name}: ${errorText(e)}`, "bad"); return null; }
      if (c.empty || !c.ok) {
        box.innerHTML = `<div class="note bad" style="margin-top:12px" data-notready><b>Not started:</b> "${esc(name)}" ${c.empty ? "has no steps yet"
          : `has ${esc(c.problems.length)} thing${c.problems.length === 1 ? "" : "s"} to fix first`}. <a href="${home}/${enc(name)}/run">Open its Run tab</a> to see ${c.empty ? "it" : "them"}.${names.length > 1 ? " Nothing in the batch was run." : ""}</div>`;
        return null;
      }
      if (c.rows.length > 1) rows.push(`"${name}": ${c.rows.length} data rows`);
    }
    if (rows.length && !(await confirmDialog(`${rows.join("; ")}. Each row is a full run in the applications, one after another. Run ${names.length > 1 ? "them" : "it"}?`, "Run"))) return null;
    return names;
  }
  // true when the run started
  async function start(names) {
    // the person's own steps (their persona's): Manual or Auto as their rows show them (chosen there)
    const mine = names.map((n) => byName[n]).filter((s) => s && s.by_hand);
    const auto = mine.length ? Object.fromEntries(mine.map((s) => [s.name, s.by_hand.auto || []])) : null;
    if (!(await ready(names, auto))) return false;
    const choice = auto ? { auto_steps: names.length === 1 ? auto[names[0]] || [] : auto } : {};
    const post = (extra) => (names.length === 1
      ? api(`${API}/scenarios/${enc(names[0])}/run`, { method: "POST", body: { mode: "run", ...choice, ...extra } })
      : api(`${API}/runs/batch`, { method: "POST", body: { scenarios: names, mode: "run", ...choice, ...extra } }));
    let res;
    try {
      try { res = await post(); }
      catch (e) {
        const held = await askRunAnyway(e);          // tests held back after a later failure (NEW-258): the person decides
        if (held === undefined) throw e;
        if (!held) { toast("Not started", "ok"); return false; }
        res = await post({ run_anyway: held });
      }
    } catch (e) { toast(errorText(e), "bad"); return false; }
    if (res && res.approval) { toast(`Not started yet: ${res.message}`, "ok"); return false; }   // its environment needs approval (GAP-22)
    if (!res || !res.job) return false;
    box.innerHTML = "";
    toast(names.length === 1 ? `Run of ${names[0]} started` : `Batch of ${names.length} scenarios started`, "ok");
    follow(res.job, names);
    return true;
  }
  $$("[data-runone]", page).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;                    // until its run ends (or it did not start)
    if (!(await start([b.dataset.runone]))) { b.disabled = false; gate(b); }
  }));
  if (runPicked) runPicked.addEventListener("click", async () => {
    const names = chosen();
    runPicked.disabled = true;
    await start(names);
    showPicked();
  });
  // a run in progress when the list opens (the screen was left while it ran, or it was started on the scenario's
  // page): followed again here, with its Continue; the person's own run first
  latestRuns().then(async (last) => {
    const me = access.user && access.user.name;
    const found = await runningJob(Object.values(last).sort((a, b) => (b.by === me) - (a.by === me)));
    if (!found || stopFollow || !page.isConnected) return;
    const names = found.names.filter((n) => byName[n]);       // those on the person's list
    if (!names.length) return;
    names.forEach((n) => { const b = $(`[data-runone="${CSS.escape(n)}"]`, page); if (b) b.disabled = true; });
    follow(found.job, found.names.length > 1 ? found.names : names);
    paint();          // a batch: its scenarios already over show their result, not RUNNING
  });
}

// An exported scenario into the project chosen (GAP-26): a name already there asks to rename the import or replace.
async function importScenario(text, home, reload, extra = {}) {
  try {
    const out = await api(`${API}/scenarios/import`, { method: "POST", body: { file: text, ...extra } });
    toast(`Scenario ${out.name} imported${out.replaced ? " (the one there is kept in Results\\Deleted Scenarios)" : ""}`, "ok");
    location.hash = `${home}/${enc(out.name)}`;
    reload();
  } catch (e) {
    if (!(e.status === 409 && e.detail && e.detail.clash)) { toast(errorText(e), "bad"); return; }
    if (e.detail.test_data) {            // the test data sheet of that name is there (any extension): asked, as for the scenario (ARC-43)
      const dd = dialog(`<h3 style="margin-top:0">Test data "${esc(e.detail.test_data.join(", "))}" is already in this project</h3>
        <p class="small muted">The file brings test data of its own. Replacing keeps the old data in Results\\Deleted Scenarios.</p>
        <div class="toolbar"><button class="btn danger" data-replace-data>Replace the test data</button>
          <button class="btn" data-keep-data>Keep the test data there</button><button class="btn" data-close>Cancel</button></div>`);
      $("[data-replace-data]", dd.el).addEventListener("click", () => { dd.close(); importScenario(text, home, reload, { ...extra, name: e.detail.clash, replace_data: true }); });
      $("[data-keep-data]", dd.el).addEventListener("click", () => { dd.close(); importScenario(text, home, reload, { ...extra, name: e.detail.clash, keep_data: true }); });
      return;
    }
    const d = dialog(`<h3 style="margin-top:0">A scenario "${esc(e.detail.clash)}" is already in this project</h3>
      <label class="field">Import it under another name<input data-name maxlength="120" value="${esc(e.detail.clash)} (imported)"></label>
      <div class="toolbar"><button class="btn primary" data-rename>Import with this name</button>
        <button class="btn danger" data-replace>Replace the one there</button><button class="btn" data-close>Cancel</button></div>`);
    $("[data-rename]", d.el).addEventListener("click", () => { d.close(); importScenario(text, home, reload, { name: $("[data-name]", d.el).value.trim() }); });
    $("[data-replace]", d.el).addEventListener("click", () => { d.close(); importScenario(text, home, reload, { name: e.detail.clash, replace: true }); });
  }
}

function newScenario(home) {
  const d = dialog(`<h3 style="margin-top:0">New scenario</h3>
    <label class="field">Name<input data-name maxlength="120" placeholder="Order to warehouse"></label>
    <label class="field">What it covers (optional)<textarea data-desc rows="3"></textarea></label>
    <div class="small bad-text" data-err></div>
    <div class="toolbar"><button class="btn primary" data-ok>Create</button><button class="btn" data-close>Cancel</button></div>`);
  const name = $("[data-name]", d.el);
  name.focus();
  const go = async () => {
    try {
      const sc = await api(`${API}/scenarios`, { method: "POST", body: { name: name.value.trim(), description: $("[data-desc]", d.el).value } });
      d.close(); location.hash = `${home}/${enc(sc.name)}`;
    } catch (e) { $("[data-err]", d.el).textContent = errorText(e); }
  };
  $("[data-ok]", d.el).addEventListener("click", go);
  name.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
}

// ============================================================
// Editor
// ============================================================

export async function editor(page, ctx, name, tab) {
  const home = ROUTE.scenario;
  page.innerHTML = `<p class="noprint"><a href="${home}">← All scenarios</a></p><span class="spin"></span>`;
  let sc, lib, kinds = { kinds: [], operators: [] };
  try {
    [sc, lib] = await Promise.all([api(`${API}/scenarios/${enc(name)}`), api(`${API}/library`)]);
    kinds = await api(`${API}/step-kinds`);       // the steps with no framework: their forms are built from this (ARC-58)
  }
  catch (e) {
    page.innerHTML = `<p><a href="${home}">← All scenarios</a></p><div class="card"><div class="empty">${e.status === 404 ? "This scenario does not exist (it may have been deleted or renamed)." : esc(errorText(e))}</div></div>`;
    return;
  }
  const E = { page, ctx, name, home, sc, lib, kinds };
  setHidden(new Set(E.lib.hidden_frameworks || []));
  setIndex(Object.fromEntries([...E.lib.frameworks, ...fwHidden].map((f, i) => [f, i])));
  const byId = new Map(E.lib.items.map((k) => [k.id, k]));
  // the list's entry of an item; a whole suite (" :: *") is its first test's entry
  const libOf = (it) => byId.get(`${it.framework}|${it.type}|${it.name}`)
    || (it.type === "Test" && it.name.endsWith(`${SEP}*`)
      ? E.lib.items.find((k) => k.framework === it.framework && k.type === "Test" && k.name.startsWith(it.name.slice(0, -1)))
      : undefined);
  const st = {
    name: E.sc.name, description: E.sc.description, items: E.sc.items.map((i) => ({ ...i, uid: uid() })), dirty: false,
    selected: null, mode: storage(MODE_KEY) === "guided" ? "guided" : "list",
    pick: { fw: "", kind: "Test", q: "", gq: "" }, keep: {}, open: new Set(), guided: new Set(E.sc.items.map((i) => i.framework)),
    tab: TABS.some(([t]) => t === tab) ? tab : "steps", flow: null, flowError: null, shared: { ...(E.sc.shared || {}) }, dataDraft: null,
    typed: new Map(),        // values typed on Values between steps, not set yet: need key -> {need, value}
    saveData: null,          // the Test data grid's save, while it has changes
    headed: false,           // the Run tab's Headed: the browser of every run started on this page, from any button
    validation: null,        // the saved scenario's validation messages (steps that may be missing)
  };
  if (!st.guided.size && E.lib.frameworks.length) st.guided.add(E.lib.frameworks[0]);

  let draft = null;
  try { draft = JSON.parse(storage(draftKey(name)) || "null"); } catch (e) { draft = null; }
  if (draft && draft.base !== E.sc.updated) { storage(draftKey(name), ""); draft = null; }

  const onUnload = (e) => { if (st.dirty || st.typed.size || st.saveData) { e.preventDefault(); e.returnValue = ""; } };
  window.addEventListener("beforeunload", onUnload);

  const scenarioBody = () => ({ name: st.name, description: st.description, tags: E.sc.tags, stop_on_failure: E.sc.stop_on_failure,
    data: E.sc.data, shared: st.shared, items: st.items.map(({ uid: _u, ...it }) => it), ...(E.blocksBody ? E.blocksBody() : {}) });

  Object.assign(E, { st, byId, libOf, scenarioBody });
  // ---------------- skeleton ----------------

  // the page's heading is the scenario (its name is an input, so the h1 is for screen readers); sections are h2
  const H = "h2";
  E.H = H;
  page.innerHTML = `<p class="noprint"><a href="${home}">← All scenarios</a></p><h1 class="sr-only">Scenario ${esc(name)}</h1>
    <div data-head></div><div class="tabs" data-tabs></div><div data-draft></div><div data-body></div>
    <div class="card" style="margin-top:12px" data-dupcard><${H} style="margin-top:0">Duplicate scenarios</${H}>
      <p class="small muted">These steps compared, in order, with the saved scenarios.</p><div data-dupes></div></div>
    <div class="card" style="margin-top:12px" data-valcard><${H} style="margin-top:0">Validation</${H}>
      <p class="small muted">Steps that may be missing, checked when the scenario is saved and before it runs: each message names its evidence (the framework's own tests, the test data, the application's crawl).</p><div data-val></div></div>`;

  // SCN-G: a scenario of a framework that is gone is read-only; the tabs, the mode switch and Delete stay usable
  if ((E.sc.missing_frameworks || []).length) {
    const lock = () => page.querySelectorAll("input, textarea, select, button").forEach((c) => {
      if (!c.disabled && !c.closest("[data-tabs]") && !c.matches("[data-mode], [data-del]")) c.disabled = true;
    });
    lock();
    new MutationObserver(lock).observe(page, { childList: true, subtree: true });
  }

  installModel(E);
  installKinds(E);
  installBlocks(E);
  installHeader(E);
  installSave(E);
  installTabs(E);
  installPalette(E);
  installCards(E);
  installFlow(E);
  installDatalinks(E);
  installCopy(E);
  installNeeds(E);
  installData(E);
  installRuntab(E);
  installPreview(E);
  const { renderHeader, renderTabs, renderBody, changed, scheduleDupes, showValidation } = E;

  if (draft) {
    $("[data-draft]", page).innerHTML = `<div class="note warn">This scenario has unsaved changes from earlier (${draft.items.length} rows).
      <button class="btn sm" data-restore>Restore them</button> <button class="btn sm" data-drop>Discard</button></div>`;
    $("[data-restore]", page).addEventListener("click", () => {
      st.name = draft.name; st.description = draft.description; st.items = draft.items.map((i) => ({ ...i, uid: uid() }));
      if (draft.shared) st.shared = draft.shared;
      if (Array.isArray(draft.blocks)) { st.blocks = draft.blocks; st.blocksEdited = true; }
      $("[data-draft]", page).innerHTML = ""; $("[data-head]", page).innerHTML = ""; renderHeader(); renderBody(); changed();
    });
    $("[data-drop]", page).addEventListener("click", () => { storage(draftKey(name), ""); $("[data-draft]", page).innerHTML = ""; });
  }

  renderHeader();
  renderTabs();
  renderBody();
  scheduleDupes();
  showValidation();
  api(`${API}/scenarios/${enc(name)}/validation`).then((r) => showValidation(r.validation)).catch(() => { /* shown at the next save */ });
  return () => { window.removeEventListener("beforeunload", onUnload); clearTimeout(st.dupTimer); clearTimeout(st.flowTimer); if (st.stopRun) st.stopRun(); };
}
