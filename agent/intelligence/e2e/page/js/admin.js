// The Scenario Builder edition's administration: the frameworks the scenarios use (frameworks.json), the folder's
// settings (config.json, e2e/folder_admin.py), VALIQE's audit log and notification channels. Administrators only;
// the server checks it again.

import { api, esc, when, table, toast, dialog, confirmDialog, errorText, $, $$ } from "/shared/js/ui.js";
import { renderForm, formActions } from "/shared/js/forms.js";
import { notificationChannels } from "/shared/js/views/notifications.js";

const lines = (v) => (Array.isArray(v) ? v : v ? [v] : []).join("\n");
const listOf = (text) => text.split("\n").map((s) => s.trim()).filter(Boolean);
// A setup / teardown is a keyword, [keyword, args...] or [[...], [...]]: plain text, or JSON for the lists.
const stepText = (v) => (v == null ? "" : typeof v === "string" ? v : JSON.stringify(v));
function stepValue(text) {
  const t = text.trim();
  if (!t) return null;
  if (t.startsWith("[")) {
    try { return JSON.parse(t); } catch (e) { throw new Error(`not a list: ${t.slice(0, 40)}…`); }
  }
  return t;
}

// ---------------- Frameworks ----------------

export async function frameworksPage(page) {
  page.innerHTML = `<h1>Frameworks</h1><span class="spin"></span>`;
  let d;
  try { d = await api("/api/e2e/admin/frameworks"); }
  catch (e) { page.innerHTML = `<h1>Frameworks</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  // the frameworks being edited: {name: entry}, saved together
  let rows = d.frameworks.map((f) => ({ ...f }));
  // the families whose steps take extra run options, in their maps' words (NEW-207)
  const optionSteps = `${(d.families || []).filter((x) => x.run_options).map((x) => x.label).join(" and ")} steps`;
  // what a framework's family says of a field, in its map's words (NEW-220): "" when its family has none, so the
  // column, field or section is not shown; a framework whose family is not known yet is offered every family's
  const says = (f, key) => f && f.kind ? ((d.families || []).find((x) => x.id === f.kind) || {})[key] || ""
    : (d.families || []).map((x) => x[key]).find(Boolean) || "";
  const anySays = (key) => rows.some((f) => says(f, key));
  const wordOf = (key) => (d.families || []).map((x) => x[key]).find(Boolean) || "";
  let ignore = d.ignore.slice();
  let dirty = false;
  render();

  function render() {
    page.innerHTML = `<h1>Frameworks</h1>
      <p class="sub">The automation frameworks this folder's scenarios use (<span class="mono">frameworks.json</span>):
        each step runs in one of them. Paths are relative to this folder.</p>
      <div class="card">${table([
        { label: "Framework", html: (f) => `<b>${esc(f.name)}</b>` },
        { label: "Folder", html: (f) => `<span class="mono small">${esc(f.path || "")}</span> ${f.found === false ? '<span class="badge bad">not found</span>' : f.found ? '<span class="badge ok">found</span>' : '<span class="badge">new</span>'}` },
        ...(anySays("python") ? [{ label: wordOf("python_label"), value: (f) => !says(f, "python") ? ""
          : f.python || (f.own_python ? says(f, "python_own") : says(f, "python_default")) }] : []),
        ...(anySays("keyword_steps") ? [{ label: wordOf("keyword_steps_label"), html: (f) => {
          if (!says(f, "keyword_steps")) return "";
          const k = f.keyword_steps || {};
          return `<span class="small">${(k.resources || []).length} resource(s)${k.suite_setup ? " · suite setup" : ""}${k.test_teardown ? " · test teardown" : ""}</span>`; } }] : []),
        { label: "Extra run options", title: `Added to the command line of every step of this framework (${optionSteps})`, value: (f) => (f.robot_options || []).join(" ") },
        { label: "", html: (f) => `<button class="btn sm" data-edit="${rows.indexOf(f)}">Edit</button> <button class="btn sm danger" data-rm="${rows.indexOf(f)}">Remove</button>` },
      ], rows, { empty: "No framework yet: add one below." })}
      <label style="display:block;margin-top:12px">Files left out of the step lists, for every framework (one per line: a file name or a path / pattern)
        <textarea data-ignore rows="3" style="width:100%">${esc(lines(ignore))}</textarea></label>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-save ${dirty ? "" : "disabled"}>Save frameworks.json</button>
        <button class="btn" data-discard ${dirty ? "" : "disabled"}>Discard</button>
        <span class="small muted">${dirty ? "Not saved yet. Saving checks the file as the builder reads it; the old file is kept in VALIQE's backups." : ""}</span></div></div>
      <div class="card"><h2>Add a framework</h2>
        ${d.found.length ? `<p class="small">Framework folders next to this one, not used yet:</p>
          <div class="toolbar">${d.found.map((f, i) => `<button class="btn sm" data-found="${i}" title="${esc(f.root)}">+ ${esc(f.name)} <span class="muted">${esc(f.path)}</span></button>`).join("")}</div>` : ""}
        <div class="toolbar" style="margin-top:8px"><label>Name<input data-new-name size="16"></label>
          <label style="flex:1">Folder (relative to this one)<input data-new-path placeholder="../My-Framework" style="width:100%"></label>
          <button class="btn" data-add>Add</button></div></div>`;

    const touch = () => { dirty = true; render(); };
    $("[data-ignore]", page).addEventListener("input", (e) => { ignore = listOf(e.target.value); if (!dirty) { dirty = true; $("[data-save]", page).disabled = $("[data-discard]", page).disabled = false; } });
    $$("[data-edit]", page).forEach((b) => b.addEventListener("click", () => edit(Number(b.dataset.edit))));
    $$("[data-rm]", page).forEach((b) => b.addEventListener("click", async () => {
      const f = rows[Number(b.dataset.rm)];
      if (!(await confirmDialog(`Remove ${f.name}? Scenarios with its steps can no longer run them.`, "Remove"))) return;
      rows.splice(Number(b.dataset.rm), 1); touch();
    }));
    $$("[data-found]", page).forEach((b) => b.addEventListener("click", () => {
      const f = d.found[Number(b.dataset.found)];
      $("[data-new-name]", page).value = f.name; $("[data-new-path]", page).value = f.path;
    }));
    $("[data-add]", page).addEventListener("click", () => {
      const name = $("[data-new-name]", page).value.trim(), path = $("[data-new-path]", page).value.trim();
      if (!name || !path) { toast("Name the framework and its folder", "bad"); return; }
      if (rows.some((r) => r.name === name)) { toast(`${name} is listed already`, "bad"); return; }
      rows.push({ name, path, found: undefined }); touch(); edit(rows.length - 1);
    });
    $("[data-discard]", page).addEventListener("click", () => frameworksPage(page));
    $("[data-save]", page).addEventListener("click", async () => {
      const frameworks = Object.fromEntries(rows.map((r) => [r.name, { path: r.path, python: r.python, robot_options: r.robot_options,
        environment: r.environment, identifier: r.identifier, keyword_steps: r.keyword_steps, ignore: r.ignore }]));
      try {
        d = await api("/api/e2e/admin/frameworks", { method: "PUT", body: { ignore, frameworks, version: d.version } });
        rows = d.frameworks.map((f) => ({ ...f })); ignore = d.ignore.slice(); dirty = false;
        toast("frameworks.json saved: the step lists read it again", "ok"); render();
        document.dispatchEvent(new CustomEvent("e2e:frameworks-changed"));
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }

  function edit(i) {
    const f = rows[i];
    const k = f.keyword_steps || {};
    const dlg = dialog(`<style>.fwform label{display:flex;flex-direction:column;gap:4px}.fwform input,.fwform textarea{width:100%}</style>
      <h2>${esc(f.name)}</h2>
      <div class="fields fwform" style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <label>Name<input data-k="name" value="${esc(f.name)}"></label>
        <label>Folder<input data-k="path" value="${esc(f.path || "")}"></label>
        ${says(f, "python") ? `<label>${esc(says(f, "python_label"))} <span class="small muted">(${esc(says(f, "python"))})</span><input data-k="python" value="${esc(f.python || "")}"></label>` : ""}
        <label>Environment <span class="small muted">(default for its steps)</span><input data-k="environment" value="${esc(f.environment || "")}"></label>
        <label>Data set <span class="small muted">(the row of its common data its steps use by default)</span><input data-k="identifier" value="${esc(f.identifier || "")}"></label>
        <label>Extra run options <span class="small muted">(${esc(optionSteps)}; one per line)</span><textarea data-k="robot_options" rows="2">${esc(lines(f.robot_options))}</textarea></label>
      </div>
      ${says(f, "keyword_steps") ? `<h3>${esc(says(f, "keyword_steps_label"))}</h3><p class="small muted">${esc(says(f, "keyword_steps"))}: a keyword, or a JSON list
        <span class="mono">["Keyword", "arg"]</span> / <span class="mono">[["A"], ["B", "x"]]</span>; {{...}} values allowed.</p>
      <div class="fields fwform" style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <label>Resources <span class="small muted">(one per line)</span><textarea data-s="resources" rows="2">${esc(lines(k.resources))}</textarea></label>
        ${["suite_setup", "suite_teardown", "test_setup", "test_teardown"].map((s) =>
          `<label>${esc(s.replace("_", " "))}<input data-s="${s}" value="${esc(stepText(k[s]))}"></label>`).join("")}
      </div>` : ""}
      <label style="display:block;margin-top:8px">Files left out of its step lists <span class="small muted">(one per line)</span>
        <textarea data-k="ignore" rows="2" style="width:100%">${esc(lines(f.ignore))}</textarea></label>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>Keep</button><button class="btn" data-close>Cancel</button></div>`, { wide: true });
    $("[data-ok]", dlg.el).addEventListener("click", () => {
      try {
        const g = (key) => { const el = $(`[data-k="${key}"]`, dlg.el); return el ? el.value.trim() : (f[key] || ""); };
        let steps = f.keyword_steps;                    // a family without the section keeps what the file holds
        if ($('[data-s="resources"]', dlg.el)) {
          steps = { resources: listOf($('[data-s="resources"]', dlg.el).value) };
          ["suite_setup", "suite_teardown", "test_setup", "test_teardown"].forEach((s) => {
            const v = stepValue($(`[data-s="${s}"]`, dlg.el).value); if (v != null) steps[s] = v;
          });
          if (!steps.resources.length) delete steps.resources;
        }
        const name = g("name");
        if (!name) throw new Error("name the framework");
        if (name !== f.name && rows.some((r) => r.name === name)) throw new Error(`${name} is listed already`);
        rows[i] = { ...f, name, path: g("path"), python: g("python"), environment: g("environment"), identifier: g("identifier"),
          robot_options: listOf($('[data-k="robot_options"]', dlg.el).value), ignore: listOf($('[data-k="ignore"]', dlg.el).value),
          keyword_steps: steps };
        dlg.close(); dirty = true; render();
      } catch (e) { toast(e.message, "bad"); }
    });
  }
}

// ---------------- Folder settings ----------------

export async function settingsPage(page) {
  page.innerHTML = `<h1>Folder settings</h1><span class="spin"></span>`;
  let d;
  try { d = await api("/api/e2e/admin/settings"); }
  catch (e) { page.innerHTML = `<h1>Folder settings</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  page.innerHTML = `<h1>Folder settings</h1>
    <p class="sub">This folder's <span class="mono">config.json</span>: its scenario data, run reports and sign-in rules.</p>
    <div class="card"><div data-form></div><div class="form-actions" data-actions></div></div>`;
  let refresh = () => {};
  const form = renderForm($("[data-form]", page), d.fields, d.values, { allowReset: true, onChange: (dirty) => refresh(dirty) });
  refresh = formActions($("[data-actions]", page), form, async (changes) => {
    try { await api("/api/e2e/admin/settings", { method: "PUT", body: { changes } }); toast("Settings saved", "ok"); settingsPage(page); }
    catch (e) { if (e.detail) form.showErrors(e.detail); toast(errorText(e), "bad"); }
  });
}

// ---------------- Projects (FEA-15) ----------------
// Each project has its own scenario folder (Scenarios, Test Data, Results), unseen by the others' members; people
// switch between their projects in the top bar. The Default project works in the folder the builder started in.

export async function projectsPage(page) {
  page.innerHTML = `<h1>Projects</h1><span class="spin"></span>`;
  const d = await api("/api/projects");
  const projects = d.projects.filter((p) => !p.archived);
  page.innerHTML = `<h1>Projects</h1>
    <p class="sub">Each project has its own folder of scenarios, test data and results; its members see only theirs and switch between projects at the top.</p>
    <div class="card">${table([
      { label: "Project", value: (p) => p.name },
      { label: "Scenario folder", html: (p) => `<input data-folder="${esc(p.id)}" style="width:100%" aria-label="Scenario folder of ${esc(p.name)}"
          value="${esc((p.settings || {})["scenario.project"] || "")}" placeholder="${p.id === "default" ? "the folder the Scenario Builder started in" : "a folder with frameworks.json and Scenarios"}">` },
      { label: "", html: (p) => `<button class="btn sm" data-save="${esc(p.id)}">Save</button>` }], projects)}
      <div class="toolbar" style="margin-top:12px"><input data-new placeholder="New project's name" aria-label="New project's name">
        <button class="btn sm primary" data-add>Add project</button></div></div>`;
  $$("[data-save]", page).forEach((b) => b.addEventListener("click", async () => {
    const p = projects.find((x) => x.id === b.dataset.save);
    const folder = $(`[data-folder="${CSS.escape(p.id)}"]`, page).value.trim();
    try {
      await api(`/api/projects/${encodeURIComponent(p.id)}`, { method: "PUT", body: { settings: { ...(p.settings || {}), "scenario.project": folder } } });
      toast(`${p.name}: scenario folder saved`, "ok"); projectsPage(page);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  $("[data-add]", page).addEventListener("click", async () => {
    try {
      await api("/api/projects", { method: "POST", body: { name: $("[data-new]", page).value.trim(), workspace: false } });
      toast("Project added: set its scenario folder, then add its members on Users", "ok"); projectsPage(page);
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// ---------------- Audit log ----------------

export async function auditPage(page) {
  page.innerHTML = `<h1>Audit log</h1><p class="sub">Who changed what in this folder: sign-ins, users, roles, scenarios, test data, frameworks and settings</p>
    <div class="card"><div class="toolbar"><label>Person<select data-actor><option value="">Everyone</option></select></label>
      <label>Search<input data-q size="24"></label><button class="btn" data-go style="align-self:flex-end">Apply</button></div></div>
    <div class="card" data-rows><span class="spin"></span></div>`;
  let first = true;
  const load = async () => {
    const actor = $("[data-actor]", page).value, q = $("[data-q]", page).value.trim();
    // VALIQE's audit trail, its changes: one trail for both editions
    const rows = await api(`/api/audit?kind=config&limit=500${actor ? `&actor=${encodeURIComponent(actor)}` : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}`);
    const d = { rows };
    if (first) {
      const actors = [...new Set(rows.map((r) => r.actor).filter(Boolean))].sort();
      $("[data-actor]", page).insertAdjacentHTML("beforeend", actors.map((a) => `<option>${esc(a)}</option>`).join(""));
      first = false;
    }
    $("[data-rows]", page).innerHTML = table([
      { label: "When", cls: "nowrap", value: (r) => when(r.ts) },
      { label: "What", html: (r) => `${esc(r.action)} <b>${esc(r.target || "")}</b>` },
      { label: "Detail", html: (r) => r.before || r.after ? `<details><summary class="small">changes</summary><pre class="small" style="white-space:pre-wrap">${esc(JSON.stringify({ before: r.before, after: r.after }, null, 1))}</pre></details>` : "" },
      { label: "By", value: (r) => r.actor || "" }], d.rows, { empty: "Nothing recorded yet." });
  };
  $("[data-go]", page).addEventListener("click", load);
  await load();
}

// Notifications: VALIQE's Teams / Slack / Zoom channels, sent a message when a scenario run ends (qeip/notifications.py)
export async function notificationsPage(page) {
  page.innerHTML = `<h1>Notifications</h1><p class="sub">Scenario run results to Microsoft Teams, Slack and Zoom</p><div class="card" data-notify></div>`;
  return notificationChannels(page.querySelector("[data-notify]"), { base: "/api/notifications", perm: "platform", linkBase: "the builder",
    intro: "The scenario runs of this folder." });
}
