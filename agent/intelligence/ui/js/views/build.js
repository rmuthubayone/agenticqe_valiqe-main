// Automation Build: builds (4.4.1), test data (4.4.3).

import { textMatch } from "../list.js";
import { api, esc, pill, table, toast, confirmDialog, errorText, fileLink, $, $$, forApp, leaveGuard, can } from "../ui.js";
import { renderForm, formActions } from "../forms.js";
import { jobsPage, buildTimeline, buildTrend, buildCompare } from "./jobs.js";

export function builds(page, ctx, rest, parts = []) {
  // #/build/builds/timeline/<test>: every build of one test and what its run did
  if (rest && (rest === "timeline" || rest.startsWith("timeline/"))) return buildTimeline(page, ctx, rest.slice(9));
  // #/build/builds/trend: builds over time - time by stage, passed after build, model calls
  if (rest === "trend") return buildTrend(page);
  // #/build/builds/compare/<job>/<test>: what changed since the previous build of the test
  if (rest && rest.startsWith("compare/")) {
    return buildCompare(page, parts[1], parts[2] || "");
  }
  return jobsPage(page, "build", ctx, {
    title: "Builds",
    sub: "A build turns test cases into automated tests in your project's framework, then a run runs them. "
      + "Each build is judged by its run: a build is only as good as the run after it.",
    rest,
    links: '<a href="#/build/builds/timeline">Build timeline of a test →</a> · <a href="#/build/builds/trend">Build trend →</a>',
  });
}

export function tabs(root) {
  $$(".tabs a[data-tab]", root).forEach((a) => a.addEventListener("click", () => {
    $$(".tabs a[data-tab]", root).forEach((x) => x.classList.toggle("on", x === a));
    $$("[data-pane]", root).forEach((p) => { p.hidden = p.dataset.pane !== a.dataset.tab; });
  }));
}

// ---------------- test data ----------------

const enc = encodeURIComponent;

export async function testData(page, ctx, rest) {
  page.innerHTML = `<h1>Test data</h1><p class="sub">Data values per test, the common data and the rules that decide what is data</p>
    <div class="tabs"><a data-tab="tests" class="on">Per test</a><a data-tab="common">Common Test Data</a><a data-tab="rules">Data rules</a></div>
    <div data-pane="tests"><div class="card" data-list><span class="spin"></span></div><div class="card" data-detail style="margin-top:16px"><div class="empty">Pick a test above.</div></div></div>
    <div data-pane="common" hidden><div class="card" data-common><span class="spin"></span></div></div>
    <div data-pane="rules" hidden><div class="card"><div data-rules><span class="spin"></span></div><div class="form-actions" data-actions></div></div>
      <p class="muted small">Generated values for fields no test names (email, phone, postcode…) are set per application in
      <a href="#/admin/apps">Applications › Inputs</a>.</p></div>`;
  tabs(page);
  // Unsaved rows (the test's or the common data's) keep the person on the screen until they choose.
  const dirty = { test: false, common: false };
  leaveGuard.check = async () => !(dirty.test || dirty.common)
    || confirmDialog("The test data has changes that are not saved. Leave without saving them?", "Leave without saving");

  const tests = await api(forApp("/api/testdata-list"));
  const list = $("[data-list]", page);
  let query = "", onlyBuilt = true;
  const picked = rest || null;
  const drawList = () => {
    const rows = tests.filter((t) => (!onlyBuilt || t.built) && textMatch(query, t.name));
    $("[data-rows]", list).innerHTML = table([
      { label: "Test", html: (t) => `<a href="#/build/data/${enc(t.name)}">${esc(t.name)}</a>${t.error ? ` <span class="st FAIL" title="${esc(t.error)}">error</span>` : ""}` },
      { label: "Rows", cls: "num", html: (t) => t.built ? esc(t.rows) : '<span class="muted small">not built</span>' },
      { label: "Edited", cls: "num", html: (t) => t.edited ? `<span title="Cells that differ from what the last build generated">${t.edited}</span>` : "" },
      { label: "Secrets", html: (t) => t.plain_secrets.length ? `<span class="st WARN" title="Stored in plain text: ${esc(t.plain_secrets.join(", "))}">${t.plain_secrets.length} plain</span>` : "" },
      { label: "Copies", html: (t) => t.drift ? `<span class="st WARN" title="The JSON and Excel copies differ, or one is missing">differ</span>` : "" },
      { label: "Last run", html: (t) => t.last_run ? pill(t.last_run) : "" }], rows,
      { empty: onlyBuilt ? "No built test matches. Untick Only built to see every test." : "No test matches.",
        rowAttr: (t) => t.name === picked ? 'class="sel"' : "" });
  };
  list.innerHTML = `<div class="toolbar"><input data-q type="search" placeholder="Search tests" style="flex:1;max-width:420px">
      <label class="small" style="display:flex;flex-direction:row;gap:6px;align-items:center"><input type="checkbox" data-built checked> Only built</label></div><div data-rows></div>`;
  $("[data-q]", list).addEventListener("input", (e) => { query = e.target.value; drawList(); });
  $("[data-built]", list).addEventListener("change", (e) => { onlyBuilt = e.target.checked; drawList(); });
  drawList();
  if (rest) showTest(rest);

  async function showTest(name) {
    const box = $("[data-detail]", page);
    box.innerHTML = `<span class="spin"></span>`;
    try {
      const [d, v] = await Promise.all([api(`/api/testdata/${enc(name)}`), api(`/api/testdata/${enc(name)}/values`)]);
      box.innerHTML = `<h3>${esc(name)}</h3>${d.no_framework ? `<div class="note" data-no-framework>${esc(d.no_framework)}</div>` : ""}
        <h2>Data values</h2><div data-values></div>
        <h2>Data decisions</h2><p class="muted small">Why each quoted value of a step is data or a fixed label (data_review.json).
        ${d.corrections_file ? `Corrections: ${fileLink(d.corrections_file)}` : "Corrections go in data_decisions.json next to the test case."}</p>
        ${table([{ label: "Step", value: (r) => r.step }, { label: "Action", value: (r) => r.action || "" },
          { label: "Value", value: (r) => r.value }, { label: "Data?", html: (r) => r.data ? pill("DATA") : '<span class="badge">label</span>' },
          { label: "Source", value: (r) => r.source || "" }, { label: "Reason", value: (r) => r.reason || "" }],
          d.decisions || [], { empty: "No decisions recorded: build the test first." })}`;
      const url = `/api/testdata/${enc(name)}`;
      if (v.format === "sheet") {
        sheetEditor($("[data-values]", box), v, {
          save: (rows, version) => api(`${url}/values`, { method: "PUT", body: { rows, version } }),
          sync: (to) => api(`${url}/sync`, { method: "POST", body: { to } }),
          reload: () => api(`${url}/values`),
          onDirty: (x) => { dirty.test = x; },
          what: name,
        });
      } else valuesEditor($("[data-values]", box), name, v);
    } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
  }

  // Common Test Data: a row per Environment and Identifier (App URL ...), the same editor.
  const commonBox = $("[data-common]", page);
  try {
    const c = await api("/api/testdata-common");
    if (!c.format) commonBox.innerHTML = '<div class="empty">No Common Test Data file in the framework\'s test data folder.</div>';
    else sheetEditor(commonBox, c, {
      save: (rows, version) => api("/api/testdata-common", { method: "PUT", body: { rows, version } }),
      sync: (to) => api("/api/testdata-common/sync", { method: "POST", body: { to } }),
      reload: () => api("/api/testdata-common"),
      onDirty: (x) => { dirty.common = x; },
      // NEW-161: a column out of every row of both copies, after naming who reads it
      readers: (column) => api(`/api/testdata-common/readers?column=${enc(column)}`),
      deleteColumn: (column, version) => api("/api/testdata-common", { method: "PUT", body: { delete_column: column, version } }),
      what: "Common Test Data",
      intro: "Each test row's Environment and Identifier pick a row here; a value a test has no column for (App URL…) comes from it.",
    });
  } catch (e) { commonBox.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }

  const agents = (await api("/api/agents")).agents;
  mountAgentForm($("[data-rules]", page), $("[data-actions]", page), agents.find((a) => a.id === "test_data"));
  return () => { leaveGuard.check = null; };
}

// A data sheet ({"Data": [rows]} / sheet "Data"): a column per row, a line per field. Rows are added, copied
// and deleted; a cell differing from the last build's value can be reset; the run's own columns are read-only.
function sheetEditor(root, d, opts) {
  const columns = d.columns;
  const withBuilt = columns.some((c) => c.has_built);     // the common data has no build of its own
  const edited = new Set(d.edited.map(([i, c]) => `${i}\u0000${c}`));
  // The rows as they will be saved: from (the file's row, null: new) and the cells changed (null: the built value).
  let rows = d.rows.map((r, i) => ({ from: i, cells: {} }));
  let changed = false;
  const setDirty = (x) => {
    changed = x; opts.onDirty(x);
    ["[data-save]", "[data-undo]"].forEach((s) => { const b = $(s, root); if (b) b.disabled = !x; });
  };
  const anyChange = () => rows.length !== d.rows.length || rows.some((r, i) => r.from !== i || Object.keys(r.cells).length);
  // The value the file holds for a cell (a secret: "" - its input shows nothing until a new value is typed).
  const saved = (r, c) => c.secret ? "" : r.from === null ? shown({ from: null, cells: {} }, c) ?? "" : d.rows[r.from][c.name] ?? "";
  const fileName = (p) => (p || "").split(/[\\/]/).pop();
  const kind = (k) => k === "excel" ? "Excel" : "JSON";

  const shown = (r, c) => {
    if (c.name in r.cells) return r.cells[c.name] === null ? (c.secret ? "" : c.built) : r.cells[c.name];
    if (r.from === null) return c.row_key && d.rows.length ? d.rows[0][c.name] : "";
    return d.rows[r.from][c.name];
  };
  const isEdited = (r, c) => c.has_built && !c.output && (c.name in r.cells
    ? r.cells[c.name] !== null && String(r.cells[c.name]) !== String(c.built ?? "")
    : r.from !== null && edited.has(`${r.from}\u0000${c.name}`));

  function cellHtml(r, n, c) {
    const v = shown(r, c);
    if (c.output) return `<td><span class="out-value" title="The run writes this column (Set Data): read-only here">${esc(v ?? "") || "—"}</span></td>`;
    if (v !== null && typeof v === "object") return `<td><span class="muted small" title="A list or object: VALIQE keeps it as it is here">${esc(JSON.stringify(v))}</span></td>`;
    const ed = isEdited(r, c);
    const reset = ed && r.from !== null ? `<button data-perm="build.data" class="btn sm" data-reset="${n}" data-col="${esc(c.name)}" title="Back to the built value${c.secret ? "" : `: ${esc(c.built)}`}">↺</button>` : "";
    const unsaved = c.name in r.cells && r.cells[c.name] !== null && String(r.cells[c.name]) !== String(saved(r, c));
    const revert = `<button class="btn sm" data-revert="${n}" data-col="${esc(c.name)}" ${unsaved ? "" : "hidden"}
      title="Undo this change: back to the saved value${c.secret ? "" : `: ${esc(saved(r, c))}`}">Undo</button>`;
    const input = c.secret
      ? `<input type="password" data-cell="${n}" data-col="${esc(c.name)}" placeholder="${r.from === null && !(c.name in r.cells) ? "empty" : "unchanged"}" autocomplete="new-password">`
      : `<input data-cell="${n}" data-col="${esc(c.name)}" value="${esc(v ?? "")}">`;
    return `<td class="${ed ? "cell-edited" : ""}" ${ed && !c.secret ? `title="Built value: ${esc(c.built)}"` : ""}><div class="cellrow">${input}${revert}${reset}</div></td>`;
  }

  function driftHtml() {
    const other = d.edits === "json" ? "excel" : "json";
    const buttons = `<button data-perm="build.data" class="btn sm" data-sync="excel">JSON → Excel</button><button data-perm="build.data" class="btn sm" data-sync="json">Excel → JSON</button>`;
    if (d.missing) {
      return `<div class="note">There is no ${kind(d.missing)} copy. ${d.missing === "excel"
        ? '<button data-perm="build.data" class="btn sm" data-sync="excel">Create it from JSON</button>' : '<button data-perm="build.data" class="btn sm" data-sync="json">Create it from Excel</button>'}</div>`;
    }
    if (!d.drift) return `<p class="small muted">The JSON and Excel copies hold the same rows. ${buttons}</p>`;
    if (d.drift.error) return `<div class="note warn">The copies cannot be compared: ${esc(d.drift.error)} ${buttons}</div>`;
    const x = d.drift, parts = [];
    if (x.rows.json !== x.rows.excel) parts.push(`rows: JSON ${x.rows.json}, Excel ${x.rows.excel}`);
    if (x.only_json.length) parts.push(`only in JSON: ${x.only_json.map(esc).join(", ")}`);
    if (x.only_excel.length) parts.push(`only in Excel: ${x.only_excel.map(esc).join(", ")}`);
    if (x.cell_count) parts.push(`${x.cell_count} cell(s) differ`);
    return `<div class="note warn"><b>The JSON and Excel copies differ</b> (${parts.join("; ")}). The run reads ${kind(d.reads)};
      ${kind(x.newer)} was saved last. ${buttons}
      ${x.cells.length ? `<details class="small"><summary>Cells that differ</summary>${table([{ label: "Row", cls: "num", value: (r) => r.row },
        { label: "Column", value: (r) => r.column }, { label: "JSON", value: (r) => r.json ?? "" }, { label: "Excel", value: (r) => r.excel ?? "" }], x.cells)}</details>` : ""}
      <span class="small muted">The ${kind(other)} copy is not what this screen edits.</span></div>`;
  }

  function draw() {
    const head = rows.map((r, n) => `<th><div class="cellrow"><b>Row ${n + 1}</b>${r.from === null ? ' <span class="badge">new</span>' : ""}
      <button data-perm="build.data" class="btn sm" data-copy="${n}" title="Add a copy of this row">Copy</button>
      ${rows.length > 1 ? `<button data-perm="build.data" class="btn sm" data-del="${n}" title="Delete this row">✕</button>` : ""}</div></th>`).join("");
    const body = columns.map((c) => `<tr class="${c.output ? "run-output" : c.unused ? "unused" : ""}"><td class="fname"><span class="mono">${esc(c.name)}</span>
        ${c.unused ? ' <span class="badge" title="The test neither reads (Get Data) nor writes (Set Data) this column: an earlier build left it. Changing it changes nothing">not used by the test</span>' : ""}
        ${c.output ? ' <span class="badge out" title="The suite writes this column itself (Set Data): a run result, not an input">⟲ written by the run</span>' : ""}
        ${c.secret ? ' <span class="badge" title="Never shown here: type a new value to replace it">secret</span>' : ""}
        ${opts.deleteColumn && !c.row_key && can("build.data") ? `<button data-perm="build.data" class="btn sm" data-delcol="${esc(c.name)}" title="Delete this column from every row">✕</button>` : ""}</td>
      ${withBuilt ? `<td class="num">${c.step ?? ""}</td><td class="small muted">${c.has_built ? esc(c.built ?? "") : ""}</td>` : ""}
      ${rows.map((r, n) => cellHtml(r, n, c)).join("")}</tr>`).join("");
    root.innerHTML = `${opts.intro ? `<p class="small">${esc(opts.intro)}</p>` : ""}
      <p class="small">Editing ${fileLink(d.data_file)}. The run reads ${kind(d.reads)} (TEST_DATA_FORMAT in the framework's config.json);
        saved values are used by the next run without a rebuild, and a build keeps a value changed here.</p>
      ${d.reads_missing ? `<div class="note warn">The run reads ${kind(d.reads)}, but there is only a ${kind(d.edits)} copy: create the ${kind(d.reads)} copy below, or the run finds no data.</div>` : ""}
      ${d.plain_secrets.length ? `<div class="note warn">Stored in plain text in the data file (masked here): ${d.plain_secrets.map(esc).join(", ")}.</div>` : ""}
      ${driftHtml()}
      ${columns.some((c) => c.output) ? `<p class="small"><span class="legend-out"></span> Written by the run (Set Data): the suite records the value
        each run, so it is shown, not edited.</p>` : ""}
      ${columns.some((c) => c.unused) ? `<p class="small muted">Greyed out: not used by the test (${columns.filter((c) => c.unused).map((c) => esc(c.name)).join(", ")}) -
        the suite neither reads nor writes it; an earlier build left the column in the data file.</p>` : ""}
      <div class="sheet-wrap"><table class="sheet"><thead><tr><th>Field</th>${withBuilt ? `<th class="num" title="The test case step the value is from">Step</th>
        <th title="What the last build generated">Built value</th>` : ""}${head}</tr></thead><tbody>${body}</tbody></table></div>
      <div class="toolbar" style="margin-top:8px"><button data-perm="build.data" class="btn primary" data-save ${changed ? "" : "disabled"}>Save</button>
        <button data-perm="build.data" class="btn" data-add title="A new row: the first row's Environment and Identifier, the rest empty">Add row</button>
        <button data-perm="build.data" class="btn" data-undo ${changed ? "" : "disabled"} title="Undo every change not saved yet: edits, added, copied and deleted rows">Revert all</button>
        <span class="muted small">Secret values are never shown: type a new one to replace it. Undo puts back a cell's saved value; ↺ the built value.</span></div>`;
    $$("[data-cell]", root).forEach((el) => el.addEventListener("input", () => {
      const r = rows[+el.dataset.cell];
      const c = columns.find((x) => x.name === el.dataset.col);
      if (el.value === String(saved(r, c))) delete r.cells[c.name];      // typed back to the saved value
      else r.cells[c.name] = el.value;
      setDirty(anyChange());
      const td = el.closest("td");
      td.classList.toggle("cell-edited", isEdited(r, c));
      $("[data-revert]", td).hidden = !(c.name in r.cells);
    }));
    $$("[data-revert]", root).forEach((b) => b.addEventListener("click", () => {
      delete rows[+b.dataset.revert].cells[b.dataset.col]; setDirty(anyChange()); draw();
    }));
    $$("[data-reset]", root).forEach((b) => b.addEventListener("click", () => {
      rows[+b.dataset.reset].cells[b.dataset.col] = null; setDirty(anyChange()); draw();
    }));
    $$("[data-copy]", root).forEach((b) => b.addEventListener("click", () => {
      const r = rows[+b.dataset.copy];
      rows.splice(+b.dataset.copy + 1, 0, { from: r.from, cells: { ...r.cells } }); setDirty(true); draw();
    }));
    $$("[data-del]", root).forEach((b) => b.addEventListener("click", () => { rows.splice(+b.dataset.del, 1); setDirty(anyChange()); draw(); }));
    $("[data-add]", root).addEventListener("click", () => { rows.push({ from: null, cells: {} }); setDirty(true); draw(); });
    $("[data-undo]", root).addEventListener("click", () => { rows = d.rows.map((r, i) => ({ from: i, cells: {} })); setDirty(false); draw(); });
    $("[data-save]", root).addEventListener("click", save);
    $$("[data-sync]", root).forEach((b) => b.addEventListener("click", () => sync(b.dataset.sync)));
    $$("[data-delcol]", root).forEach((b) => b.addEventListener("click", () => deleteColumn(b.dataset.delcol)));
  }

  // NEW-161: before a column goes, the tests and scenario steps that read it are named (the scenario check's catalog)
  async function deleteColumn(name) {
    if (changed) { toast("Save or discard the changes first", "bad"); return; }
    let who;
    try { who = await opts.readers(name); } catch (e) { toast(errorText(e), "bad"); return; }
    const list = [...who.tests.map((t) => `test ${t}`), ...who.steps.map((st) => `scenario ${st}`)];
    const ok = await confirmDialog(`Delete the column ${name} from every row of ${opts.what}, in both the JSON and the Excel copy? `
      + (list.length ? `These read it and will get no value from ${opts.what}: ${list.join("; ")}.` : "No test or scenario step reads it."),
      "Delete column", { danger: true });
    if (!ok) return;
    try {
      const res = await opts.deleteColumn(name, d.version);
      toast(`${opts.what}: column ${name} deleted`, "ok");
      sheetEditor(root, res, opts);
    } catch (e) { toast(errorText(e), "bad"); }
  }

  async function save() {
    try {
      const res = await opts.save(rows, d.version);
      toast(`${opts.what}: test data saved`, "ok");
      setDirty(false);
      sheetEditor(root, res, opts);
    } catch (e) {
      if (e.status === 409) {
        const ok = await confirmDialog(`${errorText(e)}. Reload the file? Your changes here are dropped.`, "Reload");
        if (ok) { setDirty(false); sheetEditor(root, await opts.reload(), opts); }
      } else toast(errorText(e), "bad");
    }
  }

  async function sync(to) {
    if (changed) { toast("Save or discard the changes first", "bad"); return; }
    const from = to === "excel" ? "JSON" : "Excel", target = to === "excel" ? "Excel" : "JSON";
    const targetFile = fileName(d.files[to]) || `the new ${target} file`;
    const ok = await confirmDialog(`Copy the ${from} rows onto ${targetFile}? Its rows are replaced by the ${from} copy's `
      + `(the previous file is kept in the platform's backups).`, `${from} → ${target}`);
    if (!ok) return;
    try {
      const res = await opts.sync(to);
      toast(`${opts.what}: ${from} copied to ${target}`, "ok");
      sheetEditor(root, res, opts);
    } catch (e) { toast(errorText(e), "bad"); }
  }

  draw();
}

// A variable file ({"SEARCH_TERM": ...}): edit, save, or put back the built value.
function valuesEditor(root, name, v) {
  if (!v.values.length) { root.innerHTML = '<div class="empty">No published data file: build the test first.</div>'; return; }
  const changes = {};
  root.innerHTML = `${v.data_file ? `<p class="small">From ${fileLink(v.data_file)}. The next run uses saved values
      without a rebuild, and they are put back after every build of this test.</p>` : ""}
    ${v.stale.length ? `<div class="note warn">Edited values the last build no longer has: ${v.stale.map(esc).join(", ")}</div>` : ""}
    ${table([
    { label: "Name", html: (r) => `<span class="mono">${esc(r.key)}</span>` },
    { label: "Value", html: (r) => !r.editable ? `<span class="muted small">${esc(JSON.stringify(r.value))}</span>`
      : r.secret ? `<input type="password" data-key="${esc(r.key)}" placeholder="unchanged" autocomplete="new-password" style="width:100%">`
        : `<input data-key="${esc(r.key)}" value="${esc(r.value)}" style="width:100%">` },
    { label: "Step", cls: "num", value: (r) => r.step ?? "" },
    { label: "Built value", html: (r) => r.edited ? `<span class="small">${esc(r.built)}</span>` : '<span class="muted small">same</span>' },
    { label: "", html: (r) => r.edited ? `<button data-perm="build.data" class="btn sm" data-reset="${esc(r.key)}">Reset</button>` : "" }], v.values)}
    <div class="toolbar" style="margin-top:8px"><button data-perm="build.data" class="btn primary" data-save-values disabled>Save values</button>
    <span class="muted small">Secret values are never shown: type a new one to replace it.</span></div>`;
  const saveBtn = $("[data-save-values]", root);
  $$("[data-key]", root).forEach((el) => el.addEventListener("input", () => {
    changes[el.dataset.key] = el.value;
    saveBtn.disabled = false;
  }));
  const save = async (body) => {
    try {
      const res = await api(`/api/testdata/${enc(name)}/values`, { method: "PUT", body: { changes: body } });
      toast(`${name}: test data saved`, "ok");
      valuesEditor(root, name, res);
    } catch (e) { toast(errorText(e), "bad"); }
  };
  saveBtn.addEventListener("click", () => save(changes));
  $$("[data-reset]", root).forEach((b) => b.addEventListener("click", () => save({ [b.dataset.reset]: null })));
}

// Shared with Administration › Agent configuration.
export function mountAgentForm(formBox, actionsBox, agent, onSaved) {
  const meta = {};
  agent.params.forEach((p) => { meta[p.key] = { route: p.route, applied: p.applied, overridden: p.overridden, default: p.default }; });
  const values = Object.fromEntries(agent.params.map((p) => [p.key, p.route === "file" ? p.value : (p.overridden ? p.value : null)]));
  let refresh = () => {};
  const form = renderForm(formBox, agent.params, values, { meta, onChange: (d) => refresh(d) });
  refresh = formActions(actionsBox, form, async (changes) => {
    try {
      const res = await api(`/api/agents/${encodeURIComponent(agent.id)}`, { method: "PUT", body: { changes } });
      toast(`${agent.name}: saved`, "ok");
      if (onSaved) onSaved(res.agents);
    } catch (e) {
      if (e.detail) form.showErrors(e.detail);
      toast(errorText(e), "bad");
    }
  });
  return form;
}
