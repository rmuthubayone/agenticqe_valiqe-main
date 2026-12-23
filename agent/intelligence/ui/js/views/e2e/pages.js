// Scenario Builder: runs, duplicates, help, fields and frameworks screens.

import { api, esc, table, toast, errorText, can, $, $$ } from "../../ui.js";
import { API, FLOW, MATCH_LABEL, ROUTE, enc, links } from "./shared.js";
import { scenarios } from "./scenarios.js";
import { bindRerun, followRun, runsTable } from "./runs.js";

// Runs, duplicates, help
// ============================================================

// rest "scenario/<name>": that scenario's run history (linked from its Run tab)
export async function runsPage(page, rest) {
  if (rest && !rest.startsWith("scenario/")) {          // one run (#/runs/<job id>), as the notice of its end links to it (FEA-11)
    page.innerHTML = `<p class="noprint"><a href="${ROUTE.runs}">← Scenario runs</a></p><h1>Scenario run</h1><div data-p></div>`;
    return followRun($("[data-p]", page), rest.replace(/^job\//, ""), { console: false });
  }
  const name = rest && rest.startsWith("scenario/") ? rest.slice(9) : null;
  if (name) {
    page.innerHTML = `<p class="noprint"><a href="${ROUTE.scenario}/${enc(name)}/run">← ${esc(name)}</a></p><h1>Run history</h1><span class="spin"></span>`;
    const r = await api(`${API}/runs?scenario=${enc(name)}`);
    page.innerHTML = `<p class="noprint"><a href="${ROUTE.scenario}/${enc(name)}/run">← ${esc(name)}</a></p>
      <h1>Run history: ${esc(name)}</h1><p class="sub">The runs of this scenario in the Results folder, newest first (the last 30)</p>
      <div class="card">${runsTable(r.runs)}</div>`;
    bindRerun(page, () => runsPage(page, rest));
    return;
  }
  page.innerHTML = '<h1>Scenario runs</h1><p class="sub">The last scenario runs in the Results folder</p><span class="spin"></span>';
  const r = await api(`${API}/runs`);
  page.innerHTML = `<h1>Scenario runs</h1><p class="sub">The last scenario runs in the Results folder, newest first</p><div class="card">${runsTable(r.runs)}</div>`;
  bindRerun(page, () => runsPage(page, rest));
}

export async function duplicatesPage(page) {
  page.innerHTML = '<h1>Duplicate scenario checker</h1><span class="spin"></span>';
  const d = await api(`${API}/duplicates`);
  page.innerHTML = `<h1>Duplicate scenario checker</h1>
    <p class="sub">Every saved scenario compared with the others</p>
    <div class="card"><p class="small" style="margin-top:0"><b>Identical</b>: the same steps with the same data. <b>Same steps</b>: the same tests in the same order, other data.
      <b>Holds all its steps</b> / <b>Inside it</b>: one has all the other's steps, in order. <b>Similar</b>: most steps match.</p>
    ${table([
      { label: "Scenario", html: (m) => `<a href="${ROUTE.scenario}/${enc(m.Scenario)}">${esc(m.Scenario)}</a>` },
      { label: "Match", html: (m) => `<span class="badge ${m.Kind === "identical" ? "bad" : "warn"}">${esc(MATCH_LABEL[m.Kind] || m.Kind)}</span>` },
      { label: "Scenario", html: (m) => `<a href="${ROUTE.scenario}/${enc(m.Match)}">${esc(m.Match)}</a>` },
      { label: "", value: (m) => m.Detail }], d.pairs, { empty: "No scenario repeats another." })}</div>`;
}

export function helpPage(page) {
  page.innerHTML = `<h1>Help</h1><p class="sub">Building an end-to-end scenario across your automation frameworks</p>
    <div class="card"><ol class="howto">
      <li><b>New scenario</b> (Scenarios), give it a name.</li>
      <li><b>Steps</b>: the frameworks' <b>tests</b>, whole, whatever framework each is in. Search them (name, the data they use, a line of the test, the file) and add with + or by dragging.
        A test opens to its <b>Lines</b>: untick lines to add the test without them. A test already in the scenario has the same tick boxes.
        <i>List</i> is compact; <i>Guided</i> shows cards per framework.</li>
      <li><b>${FLOW}</b>: what each step <b>uses</b> and <b>produces</b>. For each value a step uses, choose where it comes from in one list: <i>a value I type</i> (Set saves it in the scenario's test data)
        or a value an earlier step produces (each earlier step lists its values); the likeliest is suggested.
        A value <b>not set yet</b> is chosen, typed, or left to the test data sheet. <i>Pass on</i> a value a step keeps under the name the next steps use.
        Only the steps that use or produce a value are listed.</li>
      <li><b>Same fields</b> (the menu): names that are one field across the frameworks, for every scenario: one framework's <i>Article</i> is another's <i>SKU</i>. A value given under one name reaches a step that uses the other.</li>
      <li><b>Save</b>. Duplicates of saved scenarios are shown under the steps.</li>
      <li><b>Test data</b>: what the scenario needs from outside, and all the data the steps use with where it comes from now (any of it can be given in this sheet instead).
        Fill it in on the page, or download it as Excel, fill it in and upload it. One row per run.</li>
      <li><b>Run</b>: <i>Check</i> goes through every step of every chosen data row and lists what is missing (a file, a framework, a value, a secret); nothing runs.
        <i>Run</i> checks first and starts only when nothing is missing; with several data rows it asks first. A <i>dry run</i> does nothing in the applications.
        When a step fails, the runs list shows what failed (the action and its message) and the screenshot of the failure.</li>
    </ol>
    <p class="small muted">The page saves Scenarios\\&lt;name&gt;.json and Test Data\\&lt;name&gt;.json/.xlsx, as the project's workbook and run.ps1 do: all three work on the same scenarios.
      The frameworks are in frameworks.json; files in its "ignore" are not listed.</p></div>`;
}

// ============================================================
// Same fields (fields.json): names that are one field across the frameworks
// ============================================================

export async function fieldsPage(page) {
  page.innerHTML = '<h1>Same fields</h1><span class="spin"></span>';
  const d = await api(`${API}/fields`);
  let groups = d.groups.map((g) => ({ name: g.name, fields: [...g.fields] }));
  let dirty = false;
  const bare = [...new Set(d.columns.map((c) => c.split(": ").slice(1).join(": ")))].sort((a, b) => a.localeCompare(b));
  const draw = () => {
    page.innerHTML = `<h1>Same fields</h1>
      <p class="sub">Names that are one field across the frameworks, for every scenario: one framework's Article is another's SKU</p>
      <div class="card"><p class="small" style="margin-top:0">A value one step produces under one of these names (or a column of the scenario's test data)
        reaches a later step that uses another of them, without a link in each scenario. <b>Framework: Column</b> is that framework's column only; a name alone is the column in any framework.
        A value linked in a scenario still goes first.</p>
        <datalist id="fieldnames">${d.columns.map((c) => `<option value="${esc(c)}">`).join("")}${bare.map((c) => `<option value="${esc(c)}">`).join("")}</datalist>
        ${groups.length ? `<div class="tw"><table class="fieldgroups"><thead><tr><th>Field</th><th>Its names</th><th></th></tr></thead><tbody>
          ${groups.map((g, i) => `<tr><td><input data-gname="${i}" value="${esc(g.name)}" aria-label="Field name" size="16"></td>
            <td><div class="chips">${g.fields.map((f, j) => `<span class="chip">${esc(f)} <button data-perm="asb.fields" class="btn xs ghost" data-rmf="${i}" data-j="${j}" aria-label="Remove ${esc(f)}">✕</button></span>`).join("")}</div>
              <div class="toolbar" style="margin-top:6px"><input list="fieldnames" data-addf="${i}" placeholder="Framework: Column, or a name" aria-label="Add a name" size="28"><button data-perm="asb.fields" class="btn sm" data-addfb="${i}">Add</button></div>
              ${g.fields.length < 2 ? '<div class="small warn-text">Give it two names or more.</div>' : ""}</td>
            <td><button data-perm="asb.fields" class="btn sm danger" data-rmg="${i}" aria-label="Delete the field ${esc(g.name)}">Delete</button></td></tr>`).join("")}</tbody></table></div>`
          : '<div class="empty">No same fields yet.</div>'}
        <div class="toolbar" style="margin-top:12px"><button data-perm="asb.fields" class="btn" data-newg>+ New field</button>
          <button data-perm="asb.fields" class="btn primary" data-saveg ${dirty ? "" : "disabled"}>Save</button>
          <span class="small">${dirty ? '<b class="warn-text">unsaved changes</b>' : "saved in fields.json"}</span></div></div>`;
    const touch = () => { dirty = true; draw(); };
    $$("[data-gname]", page).forEach((inp) => inp.addEventListener("change", () => { groups[+inp.dataset.gname].name = inp.value.trim(); touch(); }));
    $$("[data-rmf]", page).forEach((b) => b.addEventListener("click", () => { groups[+b.dataset.rmf].fields.splice(+b.dataset.j, 1); touch(); }));
    $$("[data-rmg]", page).forEach((b) => b.addEventListener("click", () => { groups.splice(+b.dataset.rmg, 1); touch(); }));
    const add = (i) => {
      const inp = $(`[data-addf="${i}"]`, page), v = inp.value.trim();
      if (!v) return;
      if (!groups[i].fields.some((f) => f.toLowerCase() === v.toLowerCase())) groups[i].fields.push(v);
      if (!groups[i].name) groups[i].name = v.split(": ").pop();
      touch();
      const again = $(`[data-addf="${i}"]`, page); if (again) again.focus();
    };
    $$("[data-addfb]", page).forEach((b) => b.addEventListener("click", () => add(+b.dataset.addfb)));
    $$("[data-addf]", page).forEach((inp) => inp.addEventListener("keydown", (e) => { if (e.key === "Enter") add(+inp.dataset.addf); }));
    $("[data-newg]", page).addEventListener("click", () => { groups.push({ name: "", fields: [] }); touch(); const last = $$("[data-addf]", page).pop(); if (last) last.focus(); });
    $("[data-saveg]", page).addEventListener("click", async () => {
      try {
        const r = await api(`${API}/fields`, { method: "PUT", body: { groups, version: d.version } });
        d.version = r.version;
        groups = r.groups.map((g) => ({ name: g.name, fields: [...g.fields] })); dirty = false; draw();
        toast(`Saved ${groups.length} field(s)`, "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    });
  };
  draw();
}

// ============================================================
// Frameworks (FEA-15): the project's frameworks (name and kind, its administrators) and My frameworks (where each
// person keeps their own copy). A scenario names a framework, never a folder: each person's runs read their copy.
// ============================================================

const USES = { mine: ["ok", "Your copy"], project: ["", "The project's folder"], missing: ["bad", "Not set up"] };

export async function myFrameworksPage(page) {
  page.innerHTML = '<h1>My frameworks</h1><span class="spin"></span>';
  const d = await api(`${API}/my-frameworks`);
  const placeOptions = (sel) => d.places.map((p) => `<option value="${esc(p.id)}" ${p.id === sel ? "selected" : ""} title="${esc(p.help)}">${esc(p.label)}</option>`).join("");
  const hint = (id) => (d.places.find((p) => p.id === id) || d.places[0] || {}).hint || "";
  page.innerHTML = `<h1>My frameworks</h1>
    <p class="sub">Where your own copy of each of the project's frameworks is. Scenarios name a framework, never a folder: your runs use your copy.</p>
    ${d.allowed.length ? `<div class="note">Your administrator lets frameworks be kept only in: ${d.allowed.map((a) => `<code>${esc(a)}</code>`).join(", ")}</div>` : ""}
    <div class="card">${d.frameworks.length ? d.frameworks.map((f, i) => `<div class="fwrow" data-i="${i}" style="border-bottom:1px solid var(--line);padding:10px 0">
        <div class="toolbar" style="justify-content:space-between"><div><b>${esc(f.name)}</b> <span class="small muted">${esc(f.kind_label)}</span></div>
          <span class="badge ${USES[f.uses][0]}">${USES[f.uses][1]}</span></div>
        ${f.uses === "missing"
    ? '<div class="small muted">Not set up: your runs of scenarios with this framework will not start until you say where your copy is.</div>'
    : `<div class="toolbar" data-shown style="margin-top:4px"><span class="small muted">${f.uses === "mine" ? "Your copy" : "The project's folder, until you give your own"}</span>
          <code data-where>${esc(f.uses === "mine" ? f.mine.path : f.project_path)}</code><button class="btn sm" data-edit>Edit</button></div>`}
        <div class="toolbar" data-form ${f.uses === "missing" ? "" : "hidden"} style="margin-top:6px;flex-wrap:wrap">
          <label class="small">Where it is <select data-place>${placeOptions(f.mine ? f.mine.place : d.places[0] && d.places[0].id)}</select></label>
          <input data-path style="flex:1;min-width:220px" aria-label="Folder of your copy of ${esc(f.name)}" placeholder="${esc(hint(f.mine ? f.mine.place : null))}" value="${esc(f.mine ? f.mine.path : "")}">
          <button class="btn sm" data-check>Check</button><button class="btn sm primary" data-save>Save</button>
          ${f.uses === "missing" ? "" : '<button class="btn sm ghost" data-cancel>Cancel</button>'}
          ${f.mine ? `<button class="btn sm ghost" data-forget title="Use the project's folder again (or none)">Forget mine</button>` : ""}
        </div><div class="small" data-said></div></div>`).join("")
      : '<div class="empty">The project has no frameworks yet.</div>'}</div>
    <div data-project></div>`;
  $$(".fwrow", page).forEach((row) => {
    const f = d.frameworks[Number(row.dataset.i)];
    const said = $("[data-said]", row);
    const body = () => ({ name: f.name, place: $("[data-place]", row).value, path: $("[data-path]", row).value.trim() });
    // Edit opens the form; Cancel closes it with what was there, nothing saved
    const form = $("[data-form]", row);
    const edit = $("[data-edit]", row);
    if (edit) edit.addEventListener("click", () => { form.hidden = false; edit.hidden = true; $("[data-path]", row).focus(); });
    const cancel = $("[data-cancel]", row);
    if (cancel) cancel.addEventListener("click", () => {
      const first = d.places[0] && d.places[0].id;
      $("[data-place]", row).value = f.mine ? f.mine.place : first;
      $("[data-path]", row).value = f.mine ? f.mine.path : "";
      $("[data-path]", row).placeholder = hint(f.mine ? f.mine.place : null);
      said.innerHTML = "";
      form.hidden = true; edit.hidden = false;
    });
    $("[data-place]", row).addEventListener("change", (e) => { $("[data-path]", row).placeholder = hint(e.target.value); });
    $("[data-check]", row).addEventListener("click", async () => {
      try {
        const c = await api(`${API}/my-frameworks/check`, { method: "POST", body: body() });
        said.innerHTML = `<span class="${c.ok ? "" : "bad-text"}">${esc(c.message)}</span>`;
      } catch (e) { said.innerHTML = `<span class="bad-text">${esc(errorText(e))}</span>`; }
    });
    $("[data-save]", row).addEventListener("click", async () => {
      try {
        await api(`${API}/my-frameworks/${enc(f.name)}`, { method: "PUT", body: body() });
        toast(`Your copy of ${f.name} is set`);
        document.dispatchEvent(new CustomEvent("e2e:frameworks-changed"));
        myFrameworksPage(page);
      } catch (e) { said.innerHTML = `<span class="bad-text">${esc(errorText(e))}</span>`; }
    });
    const forget = $("[data-forget]", row);
    if (forget) forget.addEventListener("click", async () => {
      try {
        await api(`${API}/my-frameworks/${enc(f.name)}/remove`, { method: "POST", body: {} });
        document.dispatchEvent(new CustomEvent("e2e:frameworks-changed"));
        myFrameworksPage(page);
      } catch (e) { toast(errorText(e), "bad"); }
    });
  });
  if (can("project.manage")) projectFrameworks($("[data-project]", page), d, () => myFrameworksPage(page));
}

// The project's frameworks by name and kind (project administrators): a new one has no folder of the project's;
// each member then says where their copy is.
function projectFrameworks(box, d, reload) {
  const rows = d.frameworks.map((f) => ({ name: f.name, kind: f.kind, saved: true }));
  const kinds = (sel) => d.kinds.map((k) => `<option value="${esc(k.id)}" ${k.id === sel ? "selected" : ""}>${esc(k.label)}</option>`).join("");
  const draw = () => {
    box.innerHTML = `<h2>The project's frameworks</h2>
      <div class="card"><p class="small" style="margin-top:0">The frameworks this project's scenarios use, by name and kind. Each member says where their own copy is, above.</p>
      ${rows.map((r, i) => `<div class="toolbar" data-r="${i}" style="margin-bottom:6px">
        <input data-name value="${esc(r.name)}" aria-label="Framework name" ${r.saved ? "readonly" : ""}>
        <select data-kind aria-label="Kind">${kinds(r.kind)}</select><button class="btn sm ghost" data-drop>Remove</button></div>`).join("")}
      <div class="toolbar"><button class="btn sm" data-add>+ Framework</button><button class="btn sm primary" data-save>Save the project's frameworks</button></div></div>`;
    $$("[data-r]", box).forEach((el) => {
      const r = rows[Number(el.dataset.r)];
      $("[data-name]", el).addEventListener("input", (e) => { r.name = e.target.value.trim(); });
      $("[data-kind]", el).addEventListener("change", (e) => { r.kind = e.target.value; });
      $("[data-drop]", el).addEventListener("click", () => { rows.splice(rows.indexOf(r), 1); draw(); });
    });
    $("[data-add]", box).addEventListener("click", () => { rows.push({ name: "", kind: (d.kinds[0] || {}).id }); draw(); });
    $("[data-save]", box).addEventListener("click", async () => {
      try {
        await api(`${API}/project-frameworks`, { method: "PUT", body: { frameworks: rows.map((r) => ({ name: r.name, kind: r.kind })) } });
        toast("The project's frameworks are saved");
        document.dispatchEvent(new CustomEvent("e2e:frameworks-changed"));
        reload();
      } catch (e) { toast(errorText(e), "bad"); }
    });
  };
  draw();
}
