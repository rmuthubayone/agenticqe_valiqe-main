// Scenario editor: The Test data tab.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, table, toast, confirmDialog, errorText, can, $, $$ } from "../../../ui.js";
import { API, columnLabel, enc } from "../shared.js";
import { gridHtml, missingFields, valueNow, uploadSheet, downloadSheet } from "../testdata.js";

export function installData(E) {
  const { name, home, st, scenarioBody, H } = E;
  const renderHeader = (...a) => E.renderHeader(...a);
  const bindCheck = (...a) => E.bindCheck(...a);
  const unsaved = (...a) => E.unsaved(...a);
  const stepLabel = (...a) => E.stepLabel(...a);

  // ---------------- test data ----------------

  async function renderData(box) {
    box.innerHTML = '<div class="card"><span class="spin"></span></div>';
    let d, flow;
    try {
      [d, flow] = await Promise.all([api(`${API}/scenarios/${enc(name)}/testdata`),
        api(`${API}/state`, { method: "POST", body: { scenario: scenarioBody() } }).catch(() => null)]);
    } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    if (d.empty) {        // a new scenario: no steps saved yet, so no data to give yet (BUG-46)
      box.innerHTML = `<div class="card" style="margin-top:12px"><div class="empty">${st.items.length
        ? "<b>Save the scenario first.</b><br>The test data then lists the values its steps need from outside, one row per run."
        : `<b>No steps yet.</b><br>The test data lists the values the tests on <a href="${home}/${enc(name)}" data-gotab="steps">Steps</a> need from outside, one row per run; this scenario has none yet.`}</div></div>`;
      bindCheck(box);
      return;
    }
    // changes not saved yet come back when the tab is opened again
    if (st.dataDraft) d.columns = st.dataDraft.columns;
    let rows = st.dataDraft ? st.dataDraft.rows : d.rows.map((r) => ({ ...r }));
    let dirty = !!st.dataDraft;
    // a change: the header's Save is on, and saves the grid
    const markData = () => { dirty = true; st.dataDraft = { rows, columns: d.columns }; st.saveData = saveRows; renderHeader(); };
    // one Save: the header's saves the grid too; the grid has its own only for a person who may edit
    // the test data but not the scenario (the header's Save is the scenario's)
    const ownSave = !can("asb.scenario");
    const filled = (c) => rows.filter((r) => String(r[c] ?? "").trim()).length;
    const saveRows = async () => {
      const r = await api(`${API}/scenarios/${enc(name)}/testdata`, { method: "PUT", body: { rows, version: d.version } });
      dirty = false; d.exists = true; d.file = r.file; d.version = r.version;
      st.saveData = null; st.dataDraft = null; renderHeader();
      return r;
    };
    const needList = () => {
      const needed = d.columns.filter((c) => c.needed);
      return needed.length ? `<div class="tw"><table class="needlist"><thead><tr><th>Column</th><th>Needed by</th><th>Filled in</th></tr></thead><tbody>
            ${needed.map((c) => { const n = filled(c.name); return `<tr class="${n < rows.length ? "MISSING" : ""}"><td><b title="${esc(c.name)}">${esc(columnLabel(c.name))}</b></td><td class="small">${c.needed_by.map(esc).join("<br>")}</td>
              <td>${n === rows.length ? `<span class="badge ok">all ${rows.length} row(s)</span>` : `<span class="badge ${n ? "warn" : "bad"}">${n} of ${rows.length} row(s)</span>`}</td></tr>`; }).join("")}</tbody></table></div>`
            : '<div class="empty">The steps need no data from outside: every value comes from the steps and their frameworks.</div>';
    };
    // NEW-150: the values the steps read that are not a column of this sheet yet, each with the step that reads it: one
    // button adds them all, one adds that column (a column here goes before the test's own sheet and the common data)
    const used = () => {
      if (!can("asb.testdata")) return "";           // a viewer is shown no add buttons
      const missing = missingFields(flow, d.columns);
      if (!missing.size) return "";
      return `<div data-usedbox style="margin-top:10px"><p class="small" style="margin:6px 0"><button data-perm="asb.testdata" class="btn sm" data-addall>Add them all to this sheet</button>
          <span class="muted">with the values they have now: one sheet then gives every step its data (a column here goes before the test's own sheet and the common data)</span></p>
        <ul class="small" style="margin:0;padding-left:18px;list-style:none">${[...missing].map(([item, needs]) => `<li data-missing="${esc(item)}" style="margin:3px 0"><b title="${esc(item)}">${esc(columnLabel(item))}</b>
          <span class="muted">read by ${needs.map((n) => esc(stepLabel(flow, n["Step ID"]))).join(", ")}</span>
          <button data-perm="asb.testdata" class="btn xs" data-addcol="${esc(item)}" data-by="${esc(needs[0]["Step ID"])}" title="Give this value in this sheet instead">+ column</button></li>`).join("")}</ul></div>`;
    };
    const draw = () => {
      box.innerHTML = `<div class="card" style="margin-top:12px"><${H} style="margin-top:0">What the scenario needs <span class="small muted">the values no step gives: they come from this sheet</span></${H}>
          <div data-needlist>${needList()}</div>${used()}</div>
        <div class="card"><${H} style="margin-top:0">Test data <span class="small muted">${esc(d.file)} in Test Data · one row per run of the scenario</span></${H}>
        ${gridHtml(d, rows)}
        <div class="toolbar" style="margin-top:12px">${ownSave ? `<button data-perm="asb.testdata" class="btn primary" data-savedata ${d.columns.length ? "" : "disabled"}>Save test data</button>` : ""}
          <button data-perm="asb.testdata" class="btn" data-addrow ${d.columns.length ? "" : "disabled"}>+ Row</button>
          <span class="sepbar"></span>
          <button class="btn" data-download="excel" ${d.columns.length ? "" : "disabled"}>Download Excel to fill in</button>
          <button class="btn sm" data-download="json" ${d.columns.length ? "" : "disabled"}>Download JSON</button>
          <label data-perm="asb.testdata" class="btn">Upload filled sheet<input type="file" data-upload accept=".xlsx,.json" hidden></label>
          <span class="small" data-datastate>${dirty ? '<b class="warn-text">unsaved changes</b>' : ""}</span></div>
        <p class="small muted">Fill it in here, or download it, fill it in Excel and upload it: the uploaded rows replace these. Each row is one run of the scenario.
          Passwords never go here (the sheet is saved as a file): they are kept as secrets on the machine that runs the scenario.</p>
        <details class="adv"><summary class="small">Advanced</summary><p class="small muted" style="margin:6px 0 0">The sheet is saved as ${d.format === "excel" ? "Excel" : "JSON"} (TEST_DATA_FORMAT in config.json, or the format of the sheet that exists).
          A password reaches the step that needs it as <span class="mono">{{secret:Name}}</span> in its settings or inputs (an environment variable or the framework's .env file).
          A value the application accepts only once (a username, an ID number): add <span class="mono">{{run.number}}</span>, new on every run (<span class="mono">user{{run.number}}</span>), or its last digits for a fixed length (<span class="mono">9{{run.number:8}}</span>).</p></details></div>`;
      $$("[data-r]", box).forEach((inp) => inp.addEventListener("input", () => {
        rows[+inp.dataset.r][inp.dataset.c] = inp.value;
        if (!dirty || !st.saveData) { markData(); $("[data-datastate]", box).innerHTML = '<b class="warn-text">unsaved changes</b>'; }
      }));
      $$("[data-r]", box).forEach((inp) => inp.addEventListener("change", () => { $("[data-needlist]", box).innerHTML = needList(); }));
      $("[data-addrow]", box).addEventListener("click", () => { rows.push({ ...rows[rows.length - 1] }); markData(); draw(); });
      const addAll = $("[data-addall]", box);
      if (addAll) addAll.addEventListener("click", () => {
        for (const [item, needs] of missingFields(flow, d.columns)) {
          d.columns.push({ name: item, needed: false, needed_by: [needs[0]["Step ID"]] });
          const now = valueNow(needs[0]);          // today's value (not a hidden one, nor one a step gives during the run)
          if (now) rows.forEach((r) => { if (!r[item]) r[item] = now; });
        }
        markData(); draw();
        toast("Columns added: check the values and Save test data", "ok");
      });
      $$("[data-addcol]", box).forEach((b) => b.addEventListener("click", () => {
        d.columns.push({ name: b.dataset.addcol, needed: false, needed_by: [b.dataset.by] });
        const n = flow.needs.find((x) => x.Kind === "data" && x.Item === b.dataset.addcol && x["Step ID"] === b.dataset.by);
        const now = valueNow(n);
        if (now) rows.forEach((r) => { if (!r[b.dataset.addcol]) r[b.dataset.addcol] = now; });
        markData(); draw();
        const first = $(`[data-r="0"][data-c="${CSS.escape(b.dataset.addcol)}"]`, box);
        if (first) first.focus();
      }));
      $$("[data-rmrow]", box).forEach((b) => b.addEventListener("click", () => { rows.splice(+b.dataset.rmrow, 1); markData(); draw(); }));
      if (ownSave) $("[data-savedata]", box).addEventListener("click", async () => {
        try { const r = await saveRows(); toast(`Saved ${r.file} (${r.rows} row(s))`, "ok"); draw(); }
        catch (e) { toast(errorText(e), "bad"); }
      });
      $$("[data-download]", box).forEach((b) => b.addEventListener("click", async () => {
        try { if (dirty) await saveRows(); }
        catch (e) { toast(errorText(e), "bad"); return; }
        downloadSheet(name, b.dataset.download);
        draw();
      }));
      $("[data-upload]", box).addEventListener("change", async (e) => {
        const file = e.target.files[0];
        if (!file) return;
        if (dirty && !(await confirmDialog("The rows of the file replace the unsaved changes here. Go on?", "Upload"))) return;
        try {
          await uploadSheet(name, file);
          st.dataDraft = null; st.saveData = null; renderHeader();
          renderData(box);
        } catch (err) { toast(errorText(err), "bad"); }
      });
    };
    draw();
  }

  Object.assign(E, { renderData });
}
