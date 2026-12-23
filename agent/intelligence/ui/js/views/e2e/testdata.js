// Scenario Builder: a scenario's test data sheet as a grid. One piece for the two places that show it: the
// scenario's Test data tab (editor/data.js) and the Scenarios list's Test data panel (testDataPanel, below).

import { api, esc, toast, confirmDialog, errorText, can, gate, leaveGuard, $, $$ } from "../../ui.js";
import { icon } from "../../icons.js";
import { API, columnLabel, enc, isSecretColumn } from "./shared.js";

// the first columns of every data sheet (e2e/planning.py FIRST): each step's own are used when they are empty
export const SHEET_FIRST = ["Environment", "Identifier"];

// a value a step reads from its framework's common data (set in a scenario only to give it another value)
export const isCommonNeed = (n) => n.Kind === "data" && n.From === "common data";

// a value a step takes from another step: linked in the step's own data ({{step.Column}}) or passed on by its name
export const isLinkedNeed = (n) => /^(step data|from step)/.test(n.From || "") || /^(\{\{.+\}\}|<.+>)$/.test(n.Now || "");

// The values the steps read that are not a column of the sheet yet (flow: POST /state): Map column -> its needs.
// typed: only those a person gives: not linked from a step, not made by a step during the run, not a secret
// (secrets are kept on the machine that runs the scenario, never in a sheet).
export function missingFields(flow, columns, { typed = false } = {}) {
  const known = new Set(columns.map((c) => c.name));
  const missing = new Map();
  const made = new Set((flow ? flow.steps : []).flatMap((s) => (s.Produces || "").split(", ").filter(Boolean)));
  const given = (x) => !typed || (!isLinkedNeed(x) && !made.has(x.Item) && !isSecretColumn(x.Item));
  for (const n of (flow ? flow.needs : []).filter((x) => x.Kind === "data" && !isCommonNeed(x) && !known.has(x.Item) && given(x))) {
    if (!missing.has(n.Item)) missing.set(n.Item, []);
    missing.get(n.Item).push(n);
  }
  return missing;
}

// today's value of a need, but a hidden one (***) or one a step gives during the run (<step.Column>): ""
export function valueNow(need) {
  const now = (need && need.Now) || "";
  return now && !/^\*+$/.test(now) && !/^<.+>$/.test(now) ? now : "";
}

// The sheet as a grid: a row per run, an input per column (columns: those shown, each {name, needed, now?}).
// A person who may not edit the test data reads it only.
export function gridHtml(d, rows, columns = d.columns) {
  if (!columns.length) return "";
  const readOnly = can("asb.testdata") ? "" : "readonly";
  return `<div class="tw"><table class="datagrid"><thead><tr><th>Row</th>${columns.map((c) => `<th title="${esc(c.name === "Identifier" ? "Identifier: the row of each framework's common data the steps use" : c.name)}">${esc(columnLabel(c.name))} ${c.needed ? '<span class="badge warn">needed</span>' : ""}</th>`).join("")}<th></th></tr></thead><tbody>
    ${rows.map((r, i) => `<tr><td class="num">${i + 1}</td>${columns.map((c) => `<td><input data-r="${i}" data-c="${esc(c.name)}" value="${esc(r[c.name] ?? "")}" ${readOnly}
      type="${isSecretColumn(c.name) ? "password" : "text"}" placeholder="${esc(d.defaults[c.name] ?? c.now ?? "")}" aria-label="${esc(columnLabel(c.name))}, row ${i + 1}"></td>`).join("")}
      <td>${rows.length > 1 ? `<button data-perm="asb.testdata" class="btn sm" data-rmrow="${i}" aria-label="Remove row ${i + 1}">✕</button>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
}

// The filled sheet of a file, saved as the scenario's test data (its rows replace the sheet's); says what came of it
export async function uploadSheet(name, file) {
  const content = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",").pop());
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
  const r = await api(`${API}/scenarios/${enc(name)}/testdata/upload`, { method: "POST", body: { file: file.name, content } });
  toast(`${file.name}: ${r.rows} row(s) saved as ${r.file}${r.empty.length ? `; still empty: ${r.empty.join(", ")}` : ""}`, r.empty.length ? "" : "ok");
  if (r.unknown.length) toast(`Columns no step reads (kept): ${r.unknown.join(", ")}`, "");
  return r;
}

export function downloadSheet(name, format = "excel") {
  location.href = `${API}/scenarios/${enc(name)}/testdata/download?format=${format}`;
}

// The Scenarios list's Test data panel (owner, 10 Dec): the scenario's sheet as a grid below the list, without
// Environment and Identifier (the Test data tab has them); "Show more fields" adds the other values a person gives
// its steps (none linked from a step or made by one, no secret) as columns (a value typed there goes to the sheet; one left empty stays where it comes from today). Download,
// upload, a row more, Save. Returns { dirty(), close() }.
export function testDataPanel(box, name, { home, onClose = () => {} } = {}) {
  let d = null, flow = null, rows = [], dirty = false, more = false, closed = false;
  const extra = () => [...missingFields(flow, d.columns, { typed: true })].map(([item, needs]) => ({ name: item, needed: false, now: valueNow(needs[0]) }));
  const shown = () => [...d.columns.filter((c) => !SHEET_FIRST.includes(c.name)), ...(more ? extra() : [])];
  const guard = () => { leaveGuard.check = dirty ? async () => confirmDialog(`The test data of "${name}" has unsaved changes. Leave without saving?`, "Leave") : null; };
  const setDirty = (now) => { dirty = now; guard(); const s = $("[data-datastate]", box); if (s) s.innerHTML = dirty ? '<b class="warn-text">unsaved changes</b>' : ""; const b = $("[data-savedata]", box); if (b) { b.disabled = !dirty; gate(b); } };
  const save = async () => {
    // a field of "more fields" left empty in every row is no column of the sheet
    const empty = extra().map((c) => c.name).filter((c) => !rows.some((r) => String(r[c] ?? "").trim()));
    rows.forEach((r) => empty.forEach((c) => { delete r[c]; }));
    const r = await api(`${API}/scenarios/${enc(name)}/testdata`, { method: "PUT", body: { rows, version: d.version } });
    setDirty(false);
    return r;
  };
  const close = () => { closed = true; dirty = false; guard(); box.innerHTML = ""; onClose(); };

  async function load() {
    box.innerHTML = '<div class="card" style="margin-top:12px"><span class="spin"></span></div>';
    try { d = await api(`${API}/scenarios/${enc(name)}/testdata`); }
    catch (e) { box.innerHTML = `<div class="note bad" style="margin-top:12px">${esc(errorText(e))}</div>`; return; }
    // the other values the steps read (not a column yet): from the saved scenario's data flow; without it, no "more fields"
    try { flow = await api(`${API}/state`, { method: "POST", body: { scenario: await api(`${API}/scenarios/${enc(name)}`) } }); }
    catch (e) { flow = null; }
    if (closed) return;
    rows = d.rows.map((r) => ({ ...r }));
    // a sheet with no column of its own yet: the other fields are shown at once (there is nothing else to fill in)
    if (!d.empty && !d.columns.some((c) => !SHEET_FIRST.includes(c.name)) && extra().length) more = true;
    setDirty(false);
    draw();
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function draw() {
    const columns = d.empty ? [] : shown();
    const others = d.empty ? 0 : extra().length;
    box.innerHTML = `<div class="card" style="margin-top:12px" data-datapanel="${esc(name)}">
      <div class="toolbar"><b>Test data: ${esc(name)}</b><span class="small muted">${esc(d.file)} · one row per run of the scenario</span>
        <span style="margin-left:auto"></span>
        <button class="btn sm" data-download title="Download as Excel, to fill in" aria-label="Download as Excel" ${columns.length ? "" : "disabled"}>${icon("export")}</button>
        <label data-perm="asb.testdata" class="btn sm" title="Upload a filled sheet: its rows replace these" aria-label="Upload a filled sheet">${icon("upload")}<input type="file" data-upload accept=".xlsx,.json" hidden></label>
        <button data-perm="asb.testdata" class="btn sm" data-addrow title="One more run of the scenario, with the values of the last row" ${columns.length ? "" : "disabled"}>+ Row</button>
        <button data-perm="asb.testdata" class="btn sm primary" data-savedata ${dirty ? "" : "disabled"}>Save</button>
        <button class="btn sm" data-closedata title="Close" aria-label="Close the test data">${icon("close")}</button></div>
      ${d.empty ? '<div class="empty">This scenario has no steps yet, so it needs no test data.</div>'
        : columns.length ? gridHtml(d, rows, columns)
        : '<div class="empty">The steps need no data from outside: every value comes from the steps and their frameworks.</div>'}
      <div class="toolbar small" style="margin-top:8px">${others ? `<a href="#" data-morefields>${more ? "Hide the other fields" : "Show more fields (" + others + ")"}</a>
          <span class="muted">${more ? "a value typed there is used for this scenario; one left empty stays as it comes today (shown grey)" : "the other values the steps read, to give them here"}</span>` : ""}
        <span data-datastate style="margin-left:auto">${dirty ? '<b class="warn-text">unsaved changes</b>' : ""}</span>
        ${home ? `<a href="${home}/${enc(name)}/data">Open the Test data tab →</a>` : ""}</div></div>`;
    gate(box);
    $$("[data-r]", box).forEach((inp) => inp.addEventListener("input", () => { rows[+inp.dataset.r][inp.dataset.c] = inp.value; if (!dirty) setDirty(true); }));
    $$("[data-rmrow]", box).forEach((b) => b.addEventListener("click", () => { rows.splice(+b.dataset.rmrow, 1); setDirty(true); draw(); }));
    $("[data-addrow]", box).addEventListener("click", () => { rows.push({ ...rows[rows.length - 1] }); setDirty(true); draw(); });
    const moreLink = $("[data-morefields]", box);
    if (moreLink) moreLink.addEventListener("click", (e) => { e.preventDefault(); more = !more; draw(); });
    $("[data-savedata]", box).addEventListener("click", async () => {
      try { const r = await save(); toast(`Saved ${r.file} (${r.rows} row(s))`, "ok"); load(); }
      catch (e) { toast(errorText(e), "bad"); }
    });
    $("[data-download]", box).addEventListener("click", async () => {
      try { if (dirty) { await save(); await load(); } }
      catch (e) { toast(errorText(e), "bad"); return; }
      downloadSheet(name);
    });
    $("[data-upload]", box).addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      if (dirty && !(await confirmDialog("The rows of the file replace the unsaved changes here. Go on?", "Upload"))) return;
      try { await uploadSheet(name, file); load(); }
      catch (err) { toast(errorText(err), "bad"); }
    });
    $("[data-closedata]", box).addEventListener("click", async () => {
      if (dirty && !(await confirmDialog(`The test data of "${name}" has unsaved changes. Close without saving?`, "Close"))) return;
      close();
    });
  }

  load();
  return { name, dirty: () => dirty, close };
}
