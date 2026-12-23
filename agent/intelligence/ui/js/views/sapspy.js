// SAP Automation (4.3.10, the SAP object spy): the SAP GUI sessions open on this machine as an object tree, every property of
// the chosen element, the SapGuiLibrary keywords that act on it, its data (table, grid, tree, combo box), and
// Spy: picks the element under the mouse in SAP GUI (a click, kept from SAP GUI, or a tap of Ctrl) and opens it
// here. Record: what the user does in SAP GUI becomes the steps of a recorded script (SAP GUI's own recording
// events, on the server). Both until Stop; Pause lets clicks reach SAP GUI / records nothing. The mini toolbar (a
// Document Picture-in-Picture window, Chrome / Edge) floats over SAP GUI with them.
// Three tabs: Spy (the tree and the element), Recorded script, Saved recordings (each with its last build and Run).
// The script being recorded is kept in the browser and on the platform (a draft): another browser gets it back.

import { api, esc, toast, errorText, storage, dialog, confirmDialog, when, $, $$ } from "../ui.js";
import { serverScreenOnly } from "./atserver.js";

const enc = encodeURIComponent;
const TAB_KEY = "qeip.sapspy.tab";
const SCRIPT_KEY = "qeip.sapspy.script";
const VIEW_KEY = "qeip.sapspy.view";
const CHECK_KINDS = [["value", "Value equals"], ["contains", "Value contains"], ["present", "Exists"], ["read", "Read into variable"]];
const checkOptions = (kind) => CHECK_KINDS.map(([k, l]) => `<option value="${k}" ${k === kind ? "selected" : ""}>${l}</option>`).join("");

function loadScript() {
  try { return JSON.parse(storage(SCRIPT_KEY) || "[]"); } catch (e) { return []; }
}

// One statement in a box of its own, with its own Copy button.
const stmt = (text, extra = "") => `<div class="stmt">${extra}<pre>${esc(text)}</pre><button class="btn sm" data-copy="${esc(text)}">Copy</button></div>`;

export async function sapSpy(page) {
  const s = { selected: null, detail: null, tab: storage(TAB_KEY) || "props", highlight: true, matches: [], match: 0, query: "", spyTimer: null, since: 0, rsince: 0, run: 0, script: loadScript(), on: false, mode: null, paused: false, hover: null, pip: null, validate: null, checkKind: storage("qeip.sapspy.check") || "value" };

  page.innerHTML = `<h1>SAP Automation</h1>
    <p class="sub">The SAP GUI sessions open on the VALIQE server's machine:each element's properties, the keywords that act on it, and its data</p>
    <div class="card"><div class="toolbar">
      <button class="btn" data-refresh>↻ Refresh</button>
      <button class="btn primary" data-spy title="Click an element in SAP GUI (or hover it and tap Ctrl) to see it here">◎ Spy</button>
      <button class="btn primary" data-record title="Work in SAP GUI: each action becomes a step of the recorded script">● Record</button>
      <button class="btn" data-pause hidden>⏸ Pause</button>
      <span class="toolbar" data-checkbar hidden style="gap:6px"><select data-check-kind aria-label="Validation">${checkOptions(storage("qeip.sapspy.check") || "value")}</select>
        <button class="btn" data-validate title="Your next click in SAP GUI is a validation of that element (not passed to SAP); Esc cancels">✓ Validate</button></span>
      <button class="btn" data-mini title="${"documentPictureInPicture" in window ? "A small always-on-top window over SAP GUI: Pause / Resume, Stop" : "Needs Chrome or Edge"}" ${"documentPictureInPicture" in window ? "" : "disabled"}>⧉ Mini toolbar</button>
      <label class="check"><input type="checkbox" data-hl checked> Highlight in SAP</label>
      <input type="search" data-q placeholder="Find in this window: id, name, text, tooltip…" aria-label="Find" style="flex:1 1 260px">
      <button class="btn" data-find>Find next</button>
      <button class="btn" data-export title="The window's whole element tree as JSON">Export window</button>
      <span class="small muted" data-status role="status" aria-live="polite"></span>
    </div></div>
    <div class="tabs" data-views style="margin-top:12px">
      <a href="#" data-view="spy">Spy</a><a href="#" data-view="record">Recorded script <span data-count-script></span></a>
      <a href="#" data-view="recs">Saved recordings <span data-count-recs></span></a></div>
    <div data-pane-view="record"><div class="card" data-script></div></div>
    <div data-pane-view="recs"><div class="card" data-recs><span class="spin"></span></div></div>
    <div data-pane-view="spy"><div class="sapspy">
      <div class="card sapspy-tree" data-tree><span class="spin"></span></div>
      <div class="card sapspy-detail" data-detail><div class="empty">Choose an element in the tree, or Spy and hover it in SAP GUI.</div></div>
    </div></div>`;

  // ---------------- tabs ----------------

  function view(name) {
    s.view = name;
    storage(VIEW_KEY, name);
    $$("[data-view]", page).forEach((a) => a.classList.toggle("on", a.dataset.view === name));
    $$("[data-pane-view]", page).forEach((d) => { d.hidden = d.dataset.paneView !== name; });
    if (name === "recs") renderRecordings();
  }
  $("[data-views]", page).addEventListener("click", (e) => {
    const a = e.target.closest("[data-view]");
    if (a) { e.preventDefault(); view(a.dataset.view); }
  });

  const status = (text) => { $("[data-status]", page).textContent = text || ""; };

  // ---------------- tree ----------------

  function nodeHtml(n) {
    const kids = n.nodes ? n.nodes.map(nodeHtml).join("") : "";
    return `<li data-id="${esc(n.id)}" class="${n.children ? "has" : ""} ${n.nodes ? "open" : ""}">
      <div class="row">${n.children ? `<button class="tg" aria-label="Expand">${n.nodes ? "▾" : "▸"}</button>` : `<span class="tg"></span>`}
      <a href="#" class="nm"><span class="badge">${esc(n.type)}</span> ${esc(n.label)}</a></div>
      ${n.children ? `<ul>${kids}</ul>` : ""}</li>`;
  }

  async function loadTree() {
    const box = $("[data-tree]", page);
    box.innerHTML = `<span class="spin"></span>`;
    const d = await api("/api/sap-spy/tree");
    if (!d.available) {
      const checks = d.checks || [];
      box.innerHTML = checks.length ? `<h3 style="margin-top:0">SAP GUI cannot be reached</h3><ul class="sapspy-checks">${checks.map((c) =>
        `<li>${c.ok ? '<span class="badge ok">✓</span>' : '<span class="badge bad">✕</span>'} ${esc(c.check)}${c.detail ? `<div class="small muted">${esc(c.detail)}</div>` : ""}</li>`).join("")}</ul>
        <p class="small muted">Fix the first failing check, then Refresh.</p>` : `<div class="empty">${esc(d.message)}</div>`;
      return false;
    }
    box.innerHTML = d.nodes.length ? `<ul class="otree">${d.nodes.map(nodeHtml).join("")}</ul>` : `<div class="empty">No SAP connection is open.</div>`;
    return true;
  }

  async function expand(li) {
    const ul = $(":scope > ul", li);
    if (!li.dataset.loaded && !ul.children.length) {
      ul.innerHTML = `<li><span class="spin"></span></li>`;
      try {
        const d = await api(`/api/sap-spy/tree?id=${enc(li.dataset.id)}`);
        ul.innerHTML = d.nodes.map(nodeHtml).join("");
      } catch (e) { ul.innerHTML = ""; toast(errorText(e), "bad"); return; }
    }
    li.dataset.loaded = "1";
    li.classList.add("open");
    $(":scope > .row .tg", li).textContent = "▾";
  }

  function collapse(li) {
    li.classList.remove("open");
    $(":scope > .row .tg", li).textContent = "▸";
  }

  // Expands the tree down to id (each level loaded as needed) and selects it.
  async function reveal(id) {
    const parts = id.split("/").filter(Boolean);
    for (let i = 2; i < parts.length; i++) {
      const li = $(`li[data-id="${CSS.escape("/" + parts.slice(0, i).join("/"))}"]`, page);
      if (li && li.classList.contains("has") && !li.classList.contains("open")) await expand(li);
    }
    const li = $(`li[data-id="${CSS.escape(id)}"]`, page);
    if (li) li.scrollIntoView({ block: "nearest" });
    await select(id);
  }

  $("[data-tree]", page).addEventListener("click", async (e) => {
    const li = e.target.closest("li[data-id]");
    if (!li) return;
    e.preventDefault();
    if (e.target.closest(".tg")) { li.classList.contains("open") ? collapse(li) : await expand(li); return; }
    if (e.target.closest(".nm")) await select(li.dataset.id);
  });

  // ---------------- detail ----------------

  async function select(id) {
    s.selected = id;
    $$("li[data-id] > .row", page).forEach((r) => r.classList.toggle("sel", r.parentElement.dataset.id === id));
    const box = $("[data-detail]", page);
    box.innerHTML = `<span class="spin"></span>`;
    try {
      s.detail = await api(`/api/sap-spy/element?id=${enc(id)}`);
    } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    renderDetail();
    if (s.highlight) api("/api/sap-spy/highlight", { method: "POST", body: { id } }).catch(() => {});
  }

  function renderDetail() {
    const d = s.detail;
    const tabs = [["props", `Properties (${d.properties.length})`], ["keywords", "Keywords"]];
    if (d.data) tabs.push(["data", `Data (${d.data.total ?? d.data.rows.length} rows)`]);
    if (d.session.length) tabs.push(["session", "Session"]);
    if (!tabs.some(([k]) => k === s.tab)) s.tab = "props";
    $("[data-detail]", page).innerHTML = `
      <div class="toolbar" style="margin-bottom:8px"><span class="badge">${esc(d.type)}</span>
        <code class="sapspy-id">${esc(d.relative_id)}</code><button class="btn sm" data-copy="${esc(d.relative_id)}">Copy Id</button></div>
      <div class="tabs">${tabs.map(([k, l]) => `<a href="#" data-tab="${k}" class="${k === s.tab ? "on" : ""}">${esc(l)}</a>`).join("")}</div>
      <div data-pane>${pane(d)}</div>`;
  }

  function kvTable(rows, heads) {
    return `<div class="tw"><table><thead><tr><th scope="col">${heads[0]}</th><th scope="col">${heads[1]}</th></tr></thead><tbody>
      ${rows.map(([k, v]) => `<tr class="click" data-copy="${esc(v)}" title="Click to copy the value"><td class="small">${esc(k)}</td><td class="mono"><button type="button" class="copyval" data-copy="${esc(v)}">${esc(v)}</button></td></tr>`).join("")}</tbody></table></div>`;
  }

  function pane(d) {
    if (s.tab === "props") return kvTable(d.properties, ["Property", "Value"]);
    if (s.tab === "session") return kvTable(d.session, ["Session info", "Value"]);
    if (s.tab === "data") {
      const t = d.data;
      const more = t.total > t.rows.length ? `<p class="small muted">The first ${t.rows.length} of ${t.total}.</p>` : "";
      return `${more}<div class="tw sapspy-data"><table><thead><tr>${t.headings.map((h) => `<th scope="col">${esc(h)}</th>`).join("")}</tr></thead><tbody>
        ${t.rows.map((r) => `<tr>${r.map((c) => `<td class="mono click" data-copy="${esc(c)}"><button type="button" class="copyval" data-copy="${esc(c)}">${esc(c)}</button></td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    }
    if (!d.robot.length) return `<div class="empty">Keywords are for the elements of a window; choose one below a window.</div>`;
    return `<div class="toolbar" style="margin-bottom:8px"><button class="btn sm" data-copy="${esc(d.robot.join("\n"))}">Copy all</button>
        <span class="small muted">The SAP GUI library's keywords, the primary locator first. \${value} and the like are yours to fill.</span></div>
      ${d.locator_note ? `<p class="note small">${esc(d.locator_note)}</p>` : ""}
      ${d.robot.map((line) => stmt(line)).join("")}
      <p class="small muted" style="margin:10px 0 4px">Outside the framework</p>
      ${stmt(`session.findById("${d.relative_id}")`, '<span class="badge">VBScript</span>')}
      ${stmt(`session.findById(r"${d.relative_id}")`, '<span class="badge">Python</span>')}
      ${d.first_session ? "" : `<p class="note small" style="margin-top:8px">Connect To Session uses the first session (con[0]/ses[0]); this element is in another one.</p>`}`;
  }

  $("[data-detail]", page).addEventListener("click", async (e) => {
    const tab = e.target.closest("[data-tab]");
    if (tab) { e.preventDefault(); s.tab = tab.dataset.tab; storage(TAB_KEY, s.tab); renderDetail(); }
  });

  page.addEventListener("click", async (e) => {
    const copy = e.target.closest("[data-copy]");
    if (!copy) return;
    try { await navigator.clipboard.writeText(copy.dataset.copy); toast("Copied"); }
    catch (err) { toast("The browser did not allow copying", "bad"); }
  });

  // ---------------- toolbar ----------------

  $("[data-refresh]", page).addEventListener("click", async () => {
    const keep = s.selected;
    if (await loadTree() && keep) await reveal(keep).catch(() => {});
  });

  $("[data-hl]", page).addEventListener("change", (e) => {
    s.highlight = e.target.checked;
    api("/api/sap-spy/highlight", { method: "POST", body: { id: s.highlight ? s.selected : null } }).catch(() => {});
  });

  async function find() {
    const q = $("[data-q]", page).value.trim();
    if (!q) return;
    if (!s.selected) { toast("Choose an element of the SAP window to search first"); return; }
    if (q !== s.query) {
      status("Searching…");
      try { s.matches = (await api(`/api/sap-spy/find?q=${enc(q)}&scope=${enc(s.selected)}`)).matches; }
      catch (e) { status(""); toast(errorText(e), "bad"); return; }
      s.query = q; s.match = 0;
    }
    if (!s.matches.length) { status(`Nothing matches "${q}" in this window.`); return; }
    const m = s.matches[s.match % s.matches.length];
    status(`Match ${s.match % s.matches.length + 1} of ${s.matches.length}: ${m.relative_id}`);
    s.match++;
    await reveal(m.id);
  }
  $("[data-find]", page).addEventListener("click", find);
  $("[data-q]", page).addEventListener("keydown", (e) => { if (e.key === "Enter") find(); });
  $("[data-q]", page).addEventListener("input", () => { s.query = ""; });

  $("[data-export]", page).addEventListener("click", () => {
    if (!s.selected || !/\/wnd\[\d+\]/.test(s.selected)) { toast("Choose an element of an SAP window first"); return; }
    location.href = `/api/sap-spy/export?id=${enc(s.selected)}`;
  });

  // ---------------- recorded script ----------------

  const chosen = (step) => step.robot[step.choice] ?? step.robot[0];
  const scriptText = () => s.script.map(chosen).join("\n");
  const asTest = () => `*** Settings ***
Documentation    Recorded with VALIQE SAP Automation.
Resource         ../../Resources/SAP/SAP.resource

Suite Setup      SAP Suite Setup
Test Teardown    SAP Test Teardown


*** Test Cases ***
Recorded SAP Steps
${s.script.map((step) => `    ${chosen(step)}`).join("\n")}
`;

  // Kept in the browser at once and on the platform a moment later (a draft another browser gets back).
  let draftTimer = null;
  function saveScript() {
    storage(SCRIPT_KEY, JSON.stringify(s.script));
    clearTimeout(draftTimer);
    draftTimer = setTimeout(() => {
      api("/api/sap-spy/draft", { method: "PUT", body: { steps: s.script } }).catch(() => { /* kept in the browser */ });
    }, 800);
  }

  function renderScript() {
    const box = $("[data-script]", page);
    renderPip();
    $("[data-count-script]", page).textContent = s.script.length ? `(${s.script.length})` : "";
    box.innerHTML = `<div class="toolbar" style="margin-bottom:8px"><h3 style="margin:0">Recorded script</h3>
        <span class="small muted">${s.script.length} step${s.script.length === 1 ? "" : "s"}${s.on && s.mode === "record" ? (s.paused ? " · paused: nothing is recorded" : " · recording: each action in SAP GUI adds one") : ""}</span>
        <span style="flex:1"></span>
        <button class="btn sm" data-copy="${esc(scriptText())}" ${s.script.length ? "" : "disabled"}>Copy script</button>
        <button class="btn sm" data-copy="${esc(asTest())}" ${s.script.length ? "" : "disabled"} title="A test case file for the Tests/SAP folder of the SAP framework">Copy as test case</button>
        <button class="btn sm" data-save-rec ${s.script.length ? "" : "disabled"} title="Keep this script on the platform (Saved recordings)">Save…</button>
        <button class="btn sm primary" data-build ${s.script.length ? "" : "disabled"} title="Save, then turn it into a test and a data file of the SAP framework, its own keywords where the steps match them">Build test…</button>
        <button class="btn sm" data-recordings title="Recordings saved on the platform">Saved recordings →</button>
        <button class="btn sm" data-clear ${s.script.length ? "" : "disabled"}>Clear</button>
        <button class="btn sm ghost" data-events title="What SAP GUI reported while recording, and what each event became">Event log</button></div>
      ${s.script.length ? s.script.map((step, i) => `<div class="stmt step" data-step="${i}">
          <span class="num">${i + 1}${step.check ? '<br><span class="badge ok" title="Validation">✓</span>' : ""}</span>
          <div class="body"><div class="small muted"><span class="badge">${esc(step.type)}</span> ${esc(step.label)}</div>
            ${step.robot.length > 1 ? `<select data-choice aria-label="Statement">${step.robot.map((line, k) => `<option value="${k}" ${k === step.choice ? "selected" : ""}>${esc(line.split("    ").slice(0, 1).join(""))}${line.startsWith("$") ? " " + esc(line.split("    ")[1]) : ""}</option>`).join("")}</select>` : ""}
            <pre>${esc(chosen(step))}</pre>${step.note ? `<span class="small muted">${step.pending ? '<span class="spin"></span> ' : ""}${esc(step.note)}</span>` : ""}</div>
          <div class="acts"><button class="btn sm" data-copy="${esc(chosen(step))}">Copy</button>
            <button class="btn sm" data-move="-1" ${i ? "" : "disabled"} aria-label="Move up">↑</button>
            <button class="btn sm" data-move="1" ${i < s.script.length - 1 ? "" : "disabled"} aria-label="Move down">↓</button>
            <button class="btn sm" data-remove aria-label="Remove">✕</button></div></div>`).join("")
        : `<div class="empty">${s.on && s.mode === "record" ? "Work in SAP GUI: type, press buttons, choose tabs, press Enter; each action adds a step here. Click a read-only field, label or the status bar (or tap Ctrl on any element) to read its value."
          : "No recorded steps. Press <b>● Record</b> and work in SAP GUI, or load a saved recording."}</div>`}`;
  }

  $("[data-script]", page).addEventListener("click", (e) => {
    const stepEl = e.target.closest("[data-step]");
    const i = stepEl ? Number(stepEl.dataset.step) : -1;
    if (e.target.closest("[data-events]")) { showEvents(); return; }
    if (e.target.closest("[data-save-rec]")) { saveRecording(false); return; }
    if (e.target.closest("[data-build]")) { saveRecording(true); return; }
    if (e.target.closest("[data-recordings]")) { view("recs"); return; }
    if (e.target.closest("[data-clear]")) { s.script = []; }
    else if (e.target.closest("[data-remove]")) { s.script.splice(i, 1); }
    else if (e.target.closest("[data-move]")) {
      const j = i + Number(e.target.closest("[data-move]").dataset.move);
      [s.script[i], s.script[j]] = [s.script[j], s.script[i]];
    } else if (stepEl && !e.target.closest("[data-copy],select")) { view("spy"); reveal(s.script[i].id).catch(() => {}); return; }
    else return;
    saveScript(); renderScript();
  });

  // ---------------- saved recordings and building a test ----------------

  async function saveRecording(thenBuild) {
    const d = dialog(`<h3 style="margin-top:0">${thenBuild ? "Build a test from this recording" : "Save the recording"}</h3>
      <p class="small muted">${thenBuild ? "The recording is saved under this name, which is also the test's and its data file's name." : "The same name replaces a saved recording."}</p>
      <label>Name<input data-name value="${esc(s.recName || "")}" placeholder="e.g. Display sales order"></label>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-ok>${thenBuild ? "Save and preview" : "Save"}</button><button class="btn" data-close>Cancel</button></div>`);
    $("[data-ok]", d.el).addEventListener("click", async () => {
      const name = $("[data-name]", d.el).value.trim();
      if (!name) { toast("Give the recording a name"); return; }
      try {
        const rec = await api("/api/sap-spy/recordings", { method: "POST", body: { name, steps: s.script } });
        s.recName = rec.name;
        d.close();
        toast(`Recording saved: ${rec.name}`, "ok");
        if (thenBuild) buildPreview(rec.slug, rec.name);
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }

  function lastBuild(b) {
    if (!b) return '<span class="small muted">not built</span>';
    return `<div class="small"><code>${esc(b.suite || "")}</code></div><div class="small">${b.dry_run_ok ? '<span class="badge ok">dry run passed</span>' : '<span class="badge bad">dry run failed</span>'} ${esc(when(b.at))}${b.framework ? ` · ${esc(b.framework)}` : ""}</div>`;
  }

  async function renderRecordings() {
    const box = $("[data-recs]", page);
    let found;
    try { found = await api("/api/sap-spy/recordings"); } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    s.recordings = found.recordings;
    $("[data-count-recs]", page).textContent = found.recordings.length ? `(${found.recordings.length})` : "";
    box.innerHTML = `<div class="toolbar" style="margin-bottom:8px"><h3 style="margin:0">Saved recordings</h3>
        <span class="small muted">Load one into the script, build it into a test of the SAP framework, run the test it became.</span></div>
      ${found.recordings.length ? `<div class="tw"><table><thead><tr><th>Name</th><th>Steps</th><th>Saved</th><th>Last build</th><th></th></tr></thead><tbody>
        ${found.recordings.map((r) => `<tr data-slug="${esc(r.slug)}" data-rname="${esc(r.name)}"><td><b>${esc(r.name)}</b></td><td>${r.steps}</td><td class="small">${esc(when(r.saved_at))}</td>
          <td>${lastBuild(r.last_build)}</td>
          <td class="toolbar"><button class="btn sm" data-load>Load</button><button class="btn sm primary" data-b>Build test…</button>
            ${r.last_build ? '<button class="btn sm" data-run title="Run the test it became (Execution › Suites)">▶ Run</button>' : ""}
            <button class="btn sm danger" data-del>Delete</button></td></tr>`).join("")}</tbody></table></div>`
        : '<div class="empty">No saved recordings yet: record, then Save.</div>'}`;
  }

  $("[data-recs]", page).addEventListener("click", async (e) => {
    const row = e.target.closest("[data-slug]");
    if (!row) return;
    const slug = row.dataset.slug;
    const rec = (s.recordings || []).find((r) => r.slug === slug) || {};
    try {
      if (e.target.closest("[data-load]")) {
        const full = await api(`/api/sap-spy/recordings/${enc(slug)}`);
        if (s.script.length && !(await confirmDialog(`Replace the ${s.script.length} recorded step(s) with ${full.name}?`, "Load"))) return;
        s.run += 1;
        s.script = full.steps.map((st, i) => ({ run: s.run, seq: i + 1, pending: false, picked: true, choice: 0, ...st }));
        s.recName = full.name;
        saveScript(); renderScript(); view("record");
        toast(`Loaded: ${full.name}`, "ok");
      } else if (e.target.closest("[data-b]")) { buildPreview(slug, row.dataset.rname); }
      else if (e.target.closest("[data-run]")) { runTest(rec.last_build.framework, rec.last_build.suite); }
      else if (e.target.closest("[data-del]")) {
        if (!(await confirmDialog(`Delete the saved recording ${row.dataset.rname}? A test built from it stays in the framework.`, "Delete", { danger: true }))) return;
        await api(`/api/sap-spy/recordings/${enc(slug)}/delete`, { method: "POST", body: {} });
        renderRecordings();
      }
    } catch (err) { toast(errorText(err), "bad"); }
  });

  async function runTest(framework, suite) {
    try {
      const res = await api("/api/suite-runs", { method: "POST", body: { framework, suites: [suite] } });
      toast("The test is running (Execution › Suites)", "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      location.hash = `#/exec/suites/job/${res.jobs[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  }

  async function buildPreview(slug, name, options = {}) {
    let out;
    try { out = await api(`/api/sap-spy/recordings/${enc(slug)}/build`, { method: "POST", body: { write: false, ...options } }); }
    catch (e) { toast(errorText(e), "bad"); return; }
    const cols = out.data.columns;
    const suiteFile = out.files.find((f) => f.kind === "suite") || out.files[0];
    const here = suiteFile.path.replace(/\\/g, "/").split("/Tests/")[1] || "";
    const folderNow = here.includes("/") ? here.slice(0, here.lastIndexOf("/")) : "";
    const none = "No run of steps matched one of the framework's keywords: the steps stay SAP GUI library keywords.";
    const d = dialog(`<h3 style="margin-top:0">Test from “${esc(name)}”</h3>
      <p class="small muted">Into ${out.files.map((f) => `<code>${esc(f.path)}</code>`).join(" and ")} (${esc(out.format)} data).</p>
      ${out.mapped.length ? `<p><b>Framework keywords used</b></p><ul>${out.mapped.map((m) => `<li><code>${esc(m.keyword)}</code> (${esc(m.resource)}) for steps ${m.steps.join(", ")}</li>`).join("")}</ul>`
        : `<p class="small muted">${esc(none)}</p>`}
      ${out.problems.length ? `<p><b>To finish by hand (${out.problems.length})</b></p><ul>${out.problems.map((x) => `<li class="small">${esc(x)}</li>`).join("")}</ul>` : ""}
      <div class="toolbar"><label>Test name<input data-test-name value="${esc(out.name)}" style="width:260px"></label>
        <label>Folder under Tests<input data-folder value="${esc(folderNow)}" list="sap-folders" placeholder="SAP" style="width:200px"></label>
        <datalist id="sap-folders">${(out.folders || []).map((f) => `<option value="${esc(f)}">`).join("")}</datalist></div>
      <p><b>Data file</b> <span class="small muted">(one row: the values the test runs with; change the recorded ones here)</span></p>
      <div class="tw"><table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
        <tbody><tr>${cols.map((c) => `<td><input data-col="${esc(c)}" value="${esc(out.data.row[c] ?? "")}" style="min-width:110px;width:100%"></td>`).join("")}</tr></tbody></table></div>
      <div class="toolbar" style="margin-top:6px"><button class="btn sm" data-refresh-preview>Update the preview</button>
        <span class="small muted">The name, the folder and the values go into the files written.</span></div>
      <p><b>Test</b></p><pre class="code small" style="max-height:40vh;overflow:auto">${esc(out.suite)}</pre>
      <div class="toolbar" style="margin-top:10px"><button class="btn primary" data-write>Write the files</button>
        <button class="btn" data-copy="${esc(out.suite)}">Copy the test</button><button class="btn" data-close>Close</button></div>`, { wide: true });
    $("[data-copy]", d.el).addEventListener("click", async (e) => {      // the dialog is outside the page
      try { await navigator.clipboard.writeText(e.target.dataset.copy); toast("Copied"); }
      catch (err) { toast("The browser did not allow copying", "bad"); }
    });
    const choices = () => {
      const values = {};
      $$("[data-col]", d.el).forEach((i) => { values[i.dataset.col] = i.value; });
      return { test_name: $("[data-test-name]", d.el).value.trim() || undefined, folder: $("[data-folder]", d.el).value.trim() || undefined, values };
    };
    $("[data-refresh-preview]", d.el).addEventListener("click", () => { const o = choices(); d.close(); buildPreview(slug, name, o); });
    const write = $("[data-write]", d.el);
    write.addEventListener("click", async () => {
      write.disabled = true;
      write.textContent = "Writing, then a dry run…";
      const o = choices();
      try {
        let res = await api(`/api/sap-spy/recordings/${enc(slug)}/build`, { method: "POST", body: { write: true, ...o } });
        if (res.conflicts && res.conflicts.length) {
          if (!(await confirmDialog(`These files exist already: ${res.conflicts.join(", ")}. Overwrite them?`, "Overwrite",
            { danger: true, cancelLabel: "Keep them" }))) {
            write.disabled = false; write.textContent = "Write the files"; return;
          }
          res = await api(`/api/sap-spy/recordings/${enc(slug)}/build`, { method: "POST", body: { write: true, force: true, ...o } });
        }
        d.close();
        const dr = res.dry_run || {};
        const done = dialog(`<h3 style="margin-top:0">Test written</h3><ul>${res.written.map((f) => `<li><code>${esc(f)}</code></li>`).join("")}</ul>
          <p><b>Dry run:</b> ${dr.ok ? '<span class="badge ok">passed</span>' : '<span class="badge bad">failed</span>'}</p>
          <pre class="code small" style="max-height:30vh;overflow:auto">${esc(dr.output || "")}</pre>
          <div class="toolbar"><button class="btn primary" data-run-now ${dr.ok ? "" : 'title="The dry run failed: the run will most likely fail too"'}>▶ Run the test</button><button class="btn" data-close>Close</button></div>`, { wide: true });
        $("[data-run-now]", done.el).addEventListener("click", () => { done.close(); runTest(res.framework, res.suite_path); });
        renderRecordings();
      } catch (err) { toast(errorText(err), "bad"); write.disabled = false; write.textContent = "Write the files"; }
    });
  }

  async function showEvents() {
    let d;
    try { d = await api("/api/sap-spy/events"); } catch (e) { toast(errorText(e), "bad"); return; }
    const rows = d.events.slice().reverse();
    dialog(`<h3 style="margin-top:0">Recorder event log</h3>
      <p class="small muted">What SAP GUI reported while recording (newest first, the last ${rows.length}), and what each event became.</p>
      ${rows.length ? `<div class="tw" style="max-height:60vh;overflow:auto"><table><thead><tr><th>Time</th><th>Element</th><th>SAP GUI command</th><th>Became</th></tr></thead><tbody>
        ${rows.map((r) => `<tr><td class="small">${esc(when(r.at))}</td><td class="small mono">${esc(r.type)} ${esc(r.id)}</td>
          <td class="small mono">${esc(r.commands.map((c) => c.join(" ")).join("; "))}</td><td class="small">${esc(r.outcome)}</td></tr>`).join("")}</tbody></table></div>`
        : '<div class="empty">No events yet: record something first.</div>'}
      <div class="toolbar" style="margin-top:10px"><button class="btn" data-close>Close</button></div>`, { wide: true });
  }

  $("[data-script]", page).addEventListener("change", (e) => {
    const sel = e.target.closest("[data-choice]");
    if (!sel) return;
    Object.assign(s.script[Number(sel.closest("[data-step]").dataset.step)], { choice: Number(sel.value), picked: true });
    saveScript(); renderScript();
  });

  // ---------------- spy / recorder ----------------

  const spyButton = $("[data-spy]", page);
  const recordButton = $("[data-record]", page);
  const pauseButton = $("[data-pause]", page);
  const MODE = { spy: "Spy", record: "Recorder" };
  // the spy, the recorder and the highlight act on SAP GUI on the server's screen: from another computer they are
  // off and say why (ARC-05)
  serverScreenOnly("sap_spy", [spyButton, recordButton, $("[data-hl]", page)], page.querySelector(".card"));

  function spyUi() {
    spyButton.textContent = s.on && s.mode === "spy" ? "■ Stop spy" : "◎ Spy";
    recordButton.textContent = s.on && s.mode === "record" ? "■ Stop recording" : "● Record";
    spyButton.classList.toggle("primary", !s.on);
    recordButton.classList.toggle("primary", !s.on);
    spyButton.disabled = (s.on && s.mode !== "spy") || !!spyButton.dataset.serverOnly;          // ARC-05
    recordButton.disabled = (s.on && s.mode !== "record") || !!recordButton.dataset.serverOnly;
    pauseButton.hidden = !s.on;
    $("[data-checkbar]", page).hidden = !(s.on && s.mode === "record");
    $("[data-validate]", page).textContent = s.validate ? "✕ Cancel validation" : "✓ Validate";
    pauseButton.textContent = s.paused ? "▶ Resume" : "⏸ Pause";
    renderScript();
  }

  // Recorder: a step is recorded at once, its tooltip checked after (on the server): new steps are added, a finished
  // check updates its step (this run's capture number), keeping the statement the user picked when it is still there.
  // Spy: a capture is an element to show.
  function merge(captures) {
    let added = null;
    for (const c of captures) {
      if (c.kind === "object") { if (c.seq > s.since) added = c; s.since = Math.max(s.since, c.seq); continue; }
      const fields = { robot: c.robot, note: c.locator_note, pending: c.pending };
      const step = s.script.find((x) => x.run === s.run && x.seq === c.seq);
      if (step) {
        const line = chosen(step);
        Object.assign(step, fields);
        step.choice = step.picked ? Math.max(0, step.robot.indexOf(line)) : 0;
      } else if (c.seq > s.since) {
        s.script.push({ run: s.run, seq: c.seq, id: c.id, type: c.type, label: c.label, relative_id: c.relative_id, check: !!c.check, field: c.field || null, ...fields, choice: 0 });
      }
      s.since = Math.max(s.since, c.seq);
    }
    return added;
  }

  const hint = () => s.validate ? "Validation: click the element to check in SAP GUI (red frame); the click is not passed to SAP. Esc cancels."
    : s.paused
    ? (s.mode === "record" ? "Paused: nothing is recorded. Resume to go on." : "Paused: clicks go to SAP GUI, nothing is captured. Resume to go on.")
    : s.mode === "record" ? "Recording: work in SAP GUI; each action becomes a step. A click on a read-only element (or a tap of Ctrl on any) reads its value. Stop recording to end."
      : s.hover ? `Hover: ${s.hover.type}  ${s.hover.relative_id}  (click it, or tap Ctrl, to see it here)`
        : "Spy on: in SAP GUI, click an element (the click is not passed to SAP) or hover it and tap Ctrl.";

  async function poll() {
    let st;
    try { st = await api(`/api/sap-spy/spy?since=${s.since}&rsince=${s.rsince}`); } catch (e) { stopped(); return; }
    if (st.error) toast(st.error, "bad");
    const shown = merge(st.captures);
    s.rsince = st.rseq;
    if (st.captures.some((c) => c.kind !== "object")) saveScript();
    if (shown) { if (s.view !== "spy") view("spy"); reveal(shown.id).catch(() => {}); }
    if (!st.on) {
      if (s.on) { const was = MODE[s.mode]; stopped(); status(st.error ? "" : `${was} stopped.`); } else if (st.captures.length) renderScript();
      if (st.pending) s.spyTimer = setTimeout(poll, 500);          // the last tooltip checks
      return;
    }
    s.hover = st.hover;
    if (st.validate !== s.validate) { s.validate = st.validate; spyUi(); }
    if (st.paused !== s.paused || st.captures.length) { s.paused = st.paused; spyUi(); } else renderPip();
    status(hint());
    s.spyTimer = setTimeout(poll, 350);
  }

  function stopped() { s.on = false; s.paused = false; s.hover = null; s.validate = null; spyUi(); }

  async function start(mode) {
    try {
      const st = await api("/api/sap-spy/spy", { method: "POST", body: { on: true, mode } });
      if (st.mode !== mode) { toast(`The ${MODE[st.mode].toLowerCase()} is already running; stop it first.`, "bad"); }
      s.since = st.seq; s.rsince = st.rseq; s.run = Date.now(); s.on = true; s.mode = st.mode; s.paused = false;
      view(st.mode === "record" ? "record" : "spy");
      spyUi();
      status(hint());
      clearTimeout(s.spyTimer);
      s.spyTimer = setTimeout(poll, 350);
    } catch (e) { toast(errorText(e), "bad"); }
  }

  async function stop() {
    const was = MODE[s.mode] || "Spy";
    stopped();
    await api("/api/sap-spy/spy", { method: "POST", body: { on: false } }).catch(() => {});
    status(`${was} stopped.`);
    clearTimeout(s.spyTimer);
    s.spyTimer = setTimeout(poll, 300);          // steps still in their tooltip check arrive after Stop
  }

  async function togglePause() {
    if (!s.on) return;
    try {
      const st = await api("/api/sap-spy/spy", { method: "POST", body: { on: true, paused: !s.paused, mode: s.mode } });
      s.paused = st.paused; s.hover = null;
      spyUi();
      status(hint());
    } catch (e) { toast(errorText(e), "bad"); }
  }

  // Spy and Record also open the mini toolbar: the browser allows it only from the click itself, so it is asked first.
  for (const [button, mode] of [[spyButton, "spy"], [recordButton, "record"]]) {
    button.addEventListener("click", () => {
      if (s.on) { stop(); return; }
      if (!s.pip) openMini();
      start(mode);
    });
  }
  pauseButton.addEventListener("click", togglePause);

  async function toggleValidate(kind) {
    if (!s.on || s.mode !== "record") return;
    if (kind) { s.checkKind = kind; storage("qeip.sapspy.check", kind); }
    try {
      const st = await api("/api/sap-spy/validate", { method: "POST", body: { kind: s.validate ? null : s.checkKind } });
      s.validate = st.validate;
      spyUi();
      status(hint());
    } catch (e) { toast(errorText(e), "bad"); }
  }
  $("[data-validate]", page).addEventListener("click", () => toggleValidate($("[data-check-kind]", page).value));
  $("[data-check-kind]", page).addEventListener("change", (e) => { s.checkKind = e.target.value; storage("qeip.sapspy.check", s.checkKind); renderPip(); });

  // ---------------- mini toolbar (Document Picture-in-Picture) ----------------

  function renderPip() {
    if (!s.pip) return;
    const d = s.pip.document;
    const rec = s.on && s.mode === "record";
    const state = !s.on ? "Off" : s.validate ? "Validation" : `${rec ? "Recording" : "Spying"}${s.paused ? " · paused" : ""}`;
    d.body.dataset.state = !s.on ? "off" : s.validate ? "check" : s.paused ? "paused" : "on";
    $("[data-p-state]", d).textContent = state;
    $("[data-p-count]", d).textContent = `${s.script.length} step${s.script.length === 1 ? "" : "s"}`;
    $("[data-p-start]", d).hidden = s.on;
    $("[data-p-record]", d).hidden = s.on;
    $("[data-p-pause]", d).hidden = !s.on;
    $("[data-p-stop]", d).hidden = !s.on;
    $("[data-p-pause]", d).textContent = s.paused ? "▶ Resume" : "⏸ Pause";
    $("[data-p-checkbar]", d).hidden = !rec;
    $("[data-p-validate]", d).textContent = s.validate ? "✕ Cancel" : "✓ Validate";
    $("[data-p-kind]", d).value = s.checkKind;
    $("[data-p-line]", d).textContent = !s.on ? "Spy: see an element. Record: record your steps."
      : s.validate ? "Click the element to check (red frame). Esc cancels."
      : s.paused ? (rec ? "Nothing is recorded." : "Clicks go to SAP GUI; nothing is captured.")
      : rec ? "Work in SAP GUI; each action becomes a step."
        : s.hover ? `Hover: ${s.hover.type} ${s.hover.relative_id}` : "Click an element in SAP GUI, or hover it and tap Ctrl.";
    const recent = s.script.slice(-3);
    $("[data-p-steps]", d).innerHTML = recent.length
      ? recent.map((step, k) => `<div class="pip-step${step.check ? " check" : ""}"><span class="n">${s.script.length - recent.length + k + 1}</span><code>${esc(chosen(step))}</code>${step.pending ? '<span class="spin"></span>' : ""}</div>`).join("")
      : `<div class="small muted">The last 3 steps show here.</div>`;
  }

  async function openMini() {
    if (!("documentPictureInPicture" in window)) {
      toast("The mini toolbar needs Chrome or Edge (Document Picture-in-Picture); the spy runs without it.");
      return;
    }
    let pip;
    try { pip = await window.documentPictureInPicture.requestWindow({ width: 520, height: 250 }); }
    catch (e) { toast(`The browser did not open the mini toolbar: ${errorText(e)}`, "bad"); return; }
    for (const link of document.querySelectorAll('link[rel="stylesheet"]')) pip.document.head.appendChild(link.cloneNode());
    if (document.documentElement.dataset.theme) pip.document.documentElement.dataset.theme = document.documentElement.dataset.theme;
    pip.document.title = "SAP Automation";
    pip.document.body.className = "sapspy-pip";
    pip.document.body.innerHTML = `<div class="pip-head"><span class="dot"></span><b data-p-state></b><span class="small muted" data-p-count></span></div>
      <div class="toolbar"><button class="btn primary" data-p-start>◎ Spy</button><button class="btn primary" data-p-record>● Record</button><button class="btn" data-p-pause>⏸ Pause</button>
        <button class="btn" data-p-stop>■ Stop</button><button class="btn ghost" data-p-copy title="Copy the recorded script">Copy script</button></div>
      <div class="toolbar" data-p-checkbar><select data-p-kind aria-label="Validation">${checkOptions(s.checkKind)}</select><button class="btn" data-p-validate>✓ Validate</button></div>
      <div class="small muted pip-line" data-p-line></div>
      <div class="pip-steps" data-p-steps></div>`;
    $("[data-p-start]", pip.document).addEventListener("click", () => start("spy"));
    $("[data-p-record]", pip.document).addEventListener("click", () => start("record"));
    $("[data-p-pause]", pip.document).addEventListener("click", togglePause);
    $("[data-p-stop]", pip.document).addEventListener("click", stop);
    $("[data-p-validate]", pip.document).addEventListener("click", () => toggleValidate($("[data-p-kind]", pip.document).value));
    $("[data-p-kind]", pip.document).addEventListener("change", (e) => {
      s.checkKind = e.target.value; storage("qeip.sapspy.check", s.checkKind); $("[data-check-kind]", page).value = s.checkKind;
    });
    $("[data-p-copy]", pip.document).addEventListener("click", async () => {
      try { await pip.navigator.clipboard.writeText(scriptText()); $("[data-p-line]", pip.document).textContent = "Script copied."; }
      catch (e) { toast("The browser did not allow copying", "bad"); }
    });
    pip.addEventListener("pagehide", () => { s.pip = null; });
    s.pip = pip;
    renderPip();
  }

  $("[data-mini]", page).addEventListener("click", () => {
    if (s.pip) { s.pip.focus(); return; }
    openMini();
  });

  view(storage(VIEW_KEY) || "spy");
  renderScript();
  renderRecordings();
  if (!s.script.length) {
    try {
      const draft = await api("/api/sap-spy/draft");
      if ((draft.steps || []).length) {
        s.script = draft.steps;
        storage(SCRIPT_KEY, JSON.stringify(s.script));
        renderScript();
        toast(`The recorded script in progress is back (${draft.steps.length} step(s), kept on the platform)`, "ok");
      }
    } catch (e) { /* no draft */ }
  }
  await loadTree();

  return () => {
    clearTimeout(s.spyTimer);
    if (s.pip) s.pip.close();
    if (s.on) api("/api/sap-spy/spy", { method: "POST", body: { on: false } }).catch(() => {});
    api("/api/sap-spy/highlight", { method: "POST", body: { id: null } }).catch(() => {});
  };
}
