// Test cases: the editor of one test case (new, edit, copy, rename, delete) with its versions.

import { api, esc, when, ago, toast, dialog, confirmDialog, errorText, fileLink, $, $$, scope, leaveGuard } from "../ui.js";
import { caseForm } from "./caseform.js";
import { outboundLinks, testHref } from "./links.js";

const enc = encodeURIComponent;

// The open editor's "has unsaved changes" check (null: no editor open); closing the tab asks too.
let editing = null;
window.addEventListener("beforeunload", (e) => { if (editing && editing()) { e.preventDefault(); e.returnValue = ""; } });

// ---------------- editor ----------------

export async function editor(page, name) {
  const isNew = name === null;
  page.innerHTML = `<p class="noprint"><a href="#/build/cases">← Test cases</a></p><span class="spin"></span>`;
  let d = null;
  if (!isNew) {
    try { d = await api(`/api/testcases/${enc(name)}`); }
    catch (e) { page.innerHTML += `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  }
  page.innerHTML = `<p class="noprint"><a href="#/build/cases">← Test cases</a></p>
    <h1>${isNew ? "New test case" : esc(name)}</h1>
    <p class="sub">${isNew ? "Saved as agent/input/test_cases/&lt;name&gt;/test_case.json" : `${fileLink(d.file)} · changed ${esc(ago(d.modified))}`}${isNew ? "" : ' <span data-tm></span>'}</p>
    ${d && d.format === "older" ? '<div class="note warn">This file uses the older step format (step numbers and actions). Saving writes the steps as plain sentences; the actions stay the same.</div>' : ""}
    <div class="grid" style="grid-template-columns:minmax(0,1fr) 280px;align-items:start">
      <div class="card">
        ${isNew ? `<div class="field"><label>Name</label><input data-name placeholder="e.g. change_shipping_country" style="width:100%"></div>` : ""}
        <div data-form></div>
        <div class="form-actions toolbar" style="margin-top:12px">
          <button data-perm="build.cases" class="btn primary" data-save disabled>Save</button>
          <button data-perm="build.cases" class="btn" data-save-build disabled>Save and build</button>
          <button class="btn ghost" data-json>Show JSON</button>
          ${isNew ? "" : `<a class="btn ghost" href="#/build/cases/${enc(name)}/concrete" title="Claude rewrites abstract steps (Log in, Go to checkout) as concrete steps from the crawled pages, for you to approve step by step">Make concrete</a>`}
          ${isNew ? "" : '<button data-perm="build.cases" class="btn ghost" data-copy title="A copy of the saved test case under a new name">Copy</button><button data-perm="build.cases" class="btn ghost" data-rename>Rename</button>'}
          ${isNew ? "" : '<button data-perm="build.cases" class="btn ghost right bad-text" data-delete title="Move this test case to the deleted test cases (it can be restored)">Delete</button>'}</div>
      </div>
      <div class="card" data-versions>${isNew ? '<div class="empty">Versions appear after the first change.</div>' : versionsHtml(d.versions)}</div>
    </div>`;
  if (!isNew) outboundLinks().then((l) => {          // GAP-18: the test in the project's test-management tool
    const href = testHref(l, name), slot = $("[data-tm]", page);
    if (href && slot) slot.innerHTML = `· <a data-tmlink href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open in the test-management tool</a>`;
  });
  let problems = ["not checked"];
  const form = caseForm($("[data-form]", page), d || { steps: ["Open the application."] }, {
    onChange: (p) => { problems = p; $("[data-save]", page).disabled = $("[data-save-build]", page).disabled = p.length > 0; },
  });
  let base = d ? d.modified : null;
  let baseline = JSON.stringify(form.value());
  const dirty = () => JSON.stringify(form.value()) !== baseline || (isNew && !!$("[data-name]", page).value.trim());
  const stopGuard = () => { editing = null; leaveGuard.check = null; };
  editing = dirty;
  leaveGuard.check = async () => !dirty() || confirmDialog("This test case has changes that are not saved. Leave without saving them?", "Leave without saving");

  async function save() {
    const body = form.value();
    try {
      let res;
      if (isNew) {
        body.name = $("[data-name]", page).value.trim();
        body.app = scope.app;
        res = await api("/api/testcases", { method: "POST", body });
      } else {
        res = await api(`/api/testcases/${enc(name)}`, { method: "PUT", body: { ...body, base_modified: base } });
      }
      base = res.modified;
      baseline = JSON.stringify(form.value());
      if (isNew) stopGuard();
      toast(`${res.name}: saved`, "ok");
      if (isNew) location.hash = `#/build/cases/${enc(res.name)}`;
      else $("[data-versions]", page).innerHTML = versionsHtml(res.versions), bindVersions();
      return res;
    } catch (e) { toast(errorText(e), "bad"); return null; }
  }

  $("[data-save]", page).addEventListener("click", save);
  if (!isNew) $("[data-delete]", page).addEventListener("click", async () => {
    if (!(await confirmDialog(`Delete the test case ${name}? It is moved to Deleted test cases (Test cases list), where Restore brings it back. ` +
      "Its built test and published files are not removed.", "Delete"))) return;
    try {
      await api(`/api/testcases/${enc(name)}/delete`, { method: "POST", body: {} });
      stopGuard();
      toast(`${name}: deleted`, "ok");
      location.hash = "#/build/cases";
    } catch (e) { toast(errorText(e), "bad"); }
  });
  $("[data-save-build]", page).addEventListener("click", async () => {
    const res = await save();
    if (!res) return;
    try {
      await api("/api/build", { method: "POST", body: { tests: [res.name], app: scope.app } });
      toast(`Build of ${res.name} queued`, "ok");
      location.hash = "#/build/builds";
    } catch (e) { toast(errorText(e), "bad"); }
  });
  // A new name, asked in a dialog: the name, or null when cancelled.
  const askName = (title, okLabel, value, note) => new Promise((resolve) => {
    const dlg = dialog(`<h2>${esc(title)}</h2><div class="field"><label>Name</label><input data-new value="${esc(value)}" style="width:100%"></div>
      <p class="muted small">${esc(note)}</p>
      <div class="toolbar"><button class="btn primary" data-ok>${esc(okLabel)}</button><button class="btn" data-close>Cancel</button></div>`);
    $("[data-ok]", dlg.el).addEventListener("click", () => { const v = $("[data-new]", dlg.el).value.trim(); dlg.close(); resolve(v || null); });
    $$("[data-close]", dlg.el).forEach((b) => b.addEventListener("click", () => resolve(null)));
  });
  const savedFirst = (what) => { if (!dirty()) return false; toast(`Save or undo your changes first: ${what}`, "bad"); return true; };
  if (!isNew) $("[data-copy]", page).addEventListener("click", async () => {
    if (savedFirst("the copy is made from the saved test case")) return;
    const to = await askName(`Copy ${name}`, "Copy", `${name}_copy`, "The copy belongs to the same application. Versions, test data edits and built files are not copied.");
    if (!to) return;
    try {
      const res = await api(`/api/testcases/${enc(name)}/copy`, { method: "POST", body: { name: to } });
      toast(`${res.name}: copied from ${name}`, "ok");
      location.hash = `#/build/cases/${enc(res.name)}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
  if (!isNew) $("[data-rename]", page).addEventListener("click", async () => {
    if (savedFirst("rename the saved test case")) return;
    const to = await askName(`Rename ${name}`, "Rename", name, "Its file or folder, versions and test data edits take the new name. A built test keeps its built files " +
      "and run results under the old name: build it again under the new name (the old built files are not removed, as with Delete).");
    if (!to || to === name) return;
    try {
      const res = await api(`/api/testcases/${enc(name)}/rename`, { method: "POST", body: { name: to } });
      stopGuard();
      toast(`${name} renamed to ${res.to}`, "ok");
      location.hash = `#/build/cases/${enc(res.to)}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
  $("[data-json]", page).addEventListener("click", () => {
    const v = form.value();
    const shown = { objective: v.objective, ...(v.preconditions ? { preconditions: v.preconditions } : {}), steps: v.steps, expected_results: v.expected_results };
    dialog(`<h2>As saved</h2><pre class="mono" style="white-space:pre-wrap;max-height:60vh;overflow:auto">${esc(JSON.stringify(shown, null, 4))}</pre>
      <div class="toolbar"><button class="btn" data-close>Close</button></div>`, { wide: true });
  });

  function bindVersions() {
    $$("[data-view]", page).forEach((b) => b.addEventListener("click", async (e) => {
      e.preventDefault();
      const v = await api(`/api/testcases/${enc(name)}/versions/${enc(b.dataset.view)}`);
      const dlg = dialog(`<h2>Version ${esc(v.id)}</h2><p><b>Objective:</b> ${esc(v.objective)}</p>
        <ol>${v.steps.map((s) => `<li>${s.action ? `<span class="badge file">${esc(s.action)}</span> ` : ""}${esc(s.text)}</li>`).join("")}</ol>
        ${v.expected_results.length ? `<p><b>Expected results</b></p><ol>${v.expected_results.map((e) => `<li>${esc(e)}</li>`).join("")}</ol>` : ""}
        <details open style="margin-bottom:12px"><summary><b>Changes from this version to the editor</b> <span class="muted small">− in this version only, + in the editor only</span></summary>
          ${versionChanges(v, form.value())}</details>
        <div class="toolbar"><button data-perm="build.cases" class="btn primary" data-restore>Restore this version</button><button class="btn" data-close>Close</button></div>`, { wide: true });
      $("[data-restore]", dlg.el).addEventListener("click", async () => {
        dlg.close();
        if (!(await confirmDialog("Restore this version? The current test case is kept as a version too.", "Restore"))) return;
        try {
          await api(`/api/testcases/${enc(name)}/versions/${enc(v.id)}/restore`, { method: "POST", body: {} });
          toast("Version restored", "ok");
          editor(page, name);
        } catch (e) { toast(errorText(e), "bad"); }
      });
    }));
  }
  if (!isNew) bindVersions();
  return stopGuard;
}

// What changes from a version to the editor's test case, part by part, line by line.
function versionChanges(v, now) {
  const norm = (list) => list.map((s) => String(s).split(/\s+/).join(" ").trim()).filter(Boolean);
  const part = (label, a, b) => {
    const rows = diffLines(norm(a), norm(b));
    if (rows.every((r) => r.op === " ")) return "";
    return `<p class="small" style="margin:10px 0 4px"><b>${esc(label)}</b></p><div class="mono">${rows.map((r) =>
      `<div class="diff ${r.op === "+" ? "add" : r.op === "-" ? "del" : ""}">${r.op === " " ? "&nbsp;" : r.op === "-" ? "−" : "+"} ${esc(r.text)}</div>`).join("")}</div>`;
  };
  const html = part("Objective", [v.objective || ""], [now.objective]) + part("Pre-conditions", [v.preconditions || ""], [now.preconditions])
    + part("Steps", v.steps.map((s) => s.text), now.steps) + part("Expected results", v.expected_results, now.expected_results);
  return html || '<p class="muted small">No change: the editor shows this version.</p>';
}

// Line diff by the longest common subsequence: [{op: " " | "-" | "+", text}].
export function diffLines(a, b) {
  const L = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) L[i][j] = a[i] === b[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  }
  const out = [];
  let i = 0, j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { out.push({ op: " ", text: a[i] }); i++; j++; }
    else if (L[i + 1][j] >= L[i][j + 1]) out.push({ op: "-", text: a[i++] });
    else out.push({ op: "+", text: b[j++] });
  }
  while (i < a.length) out.push({ op: "-", text: a[i++] });
  while (j < b.length) out.push({ op: "+", text: b[j++] });
  return out;
}


function versionsHtml(versions) {
  return `<h3 style="margin-top:0">Versions</h3><p class="muted small">Each save keeps the previous file (last 20).</p>
    ${versions.length ? `<ul style="padding-left:18px;margin:0">${versions.map((v) => `<li style="margin-bottom:4px">
      <a href="#" data-view="${esc(v.id)}">${esc(when(v.at))}</a> <span class="muted small">${v.steps} steps</span></li>`).join("")}</ul>`
      : '<div class="empty">No earlier versions.</div>'}`;
}
