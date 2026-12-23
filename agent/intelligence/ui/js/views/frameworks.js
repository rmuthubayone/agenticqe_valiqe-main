// Administration › Frameworks (4.7.7) and Execution › Suite runs (4.5.8): one workspace, several Robot
// and Playwright frameworks.

import { jobPill } from "./jobshared.js";
import { api, esc, pill, ago, when, duration, table, toast, confirmDialog, errorText, storage, urlState, approvalsHome, $, $$, forApp } from "../ui.js";
import { renderJobDetail } from "./jobs.js";
import { documentList } from "./exec.js";
import { whenAnyJobMoves } from "../live.js";

const enc = encodeURIComponent;
// what the screens say of a framework (its wording, runner, argument files, report links) comes with it from its
// family map (NEW-194): the screen never asks a framework's name or kind
const said = (f) => (f && f.screen) || {};

// ---------------- administration ----------------

// What a run the server starts does to its fresh copy of a git framework before the tests (none by default).
function setupCell(f) {
  const s = f.setup;
  if (!s) return '<span class="small muted" title="A folder framework is used in place: nothing is installed or changed">not used</span>';
  const manual = (s.manual || []).length
    ? `<details class="small"><summary>Steps to do by hand on the server</summary><ol>${s.manual.map((m) => `<li>${esc(m)}</li>`).join("")}</ol></details>` : "";
  return `<div data-setup="${esc(f.name)}" style="min-width:230px">
    <select data-setup-mode aria-label="Setup of ${esc(f.name)}">
      <option value="none" ${s.mode === "none" ? "selected" : ""}>None: I prepare the server by hand</option>
      <option value="standard" ${s.mode === "standard" ? "selected" : ""} ${s.standard ? "" : "disabled"}>VALIQE's standard setup</option>
      <option value="script" ${s.mode === "script" ? "selected" : ""}>The framework's own script</option></select>
    <input data-setup-script placeholder="path of the script in the repository" value="${esc(s.script)}" style="width:100%;${s.mode === "script" ? "" : "display:none"}">
    <button class="btn sm" data-setup-save>Save</button>
    <p class="small muted" style="margin:4px 0">Runs on the server only; your own copy is never touched.${s.mode === "none" ? " Nothing is installed in the copy." : ""}</p>${s.mode === "none" ? manual : ""}</div>`;
}

export async function frameworksAdmin(page) {
  page.innerHTML = `<h1>Frameworks</h1><p class="sub">The test frameworks the platform works with</p><span class="spin"></span>`;
  let d;
  try { d = await api("/api/frameworks?all=1"); }
  catch (e) { page.innerHTML = `<h1>Frameworks</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  render(d);

  function render(d) {
    const fams = d.families || [];
    page.innerHTML = `<h1>Frameworks</h1>
      <p class="sub">The workspace folder can hold more than one framework: each is found by ${esc(fams.map((x) => x.found_by).join(" or "))}, or added here by hand</p>
      <div class="card"><div class="toolbar"><div><div class="small muted">Workspace</div><code style="word-break:break-all">${esc(d.workspace)}</code></div>
        <a class="btn sm" href="#/admin/settings">Change in Settings › Frameworks</a><button class="btn sm right" data-rescan>Look again</button></div></div>
      <div class="card">${table([
        { label: "Framework", html: (f) => `<b>${esc(f.name)}</b>${f.active ? ' <span class="badge over">active</span>' : ""}${f.hidden ? ' <span class="badge">hidden</span>' : ""}${f.exists ? "" : ' <span class="badge bad">folder missing</span>'}` },
        { label: "Kind", value: (f) => said(f).label || "—" },
        { label: "Folder", html: (f) => `<span class="small" style="word-break:break-all">${esc(f.rel)}</span>` },
        { label: "Found", value: (f) => f.source === "found" ? "in the workspace" : "added by hand" },
        { label: "Runs with", html: (f) => `<span class="small">${esc(said(f).runs_with || "—")}</span>` },
        { label: "Projects", html: (f) => (f.projects || []).length ? `<span class="small">${esc(f.projects.join(", "))}</span>` : '<span class="small muted">none</span>' },
        { label: "Setup of a server run", html: (f) => setupCell(f) },
        { label: "", html: (f) => `${f.active ? "" : `<button class="btn sm primary" data-act="${esc(f.name)}" ${f.exists ? "" : "disabled"}>Make active</button>`}
            ${(f.in_use || []).length && !(f.hidden && f.source !== "added")
              ? `<button class="btn sm" disabled title="${esc(`${f.name} is ${f.in_use.join(" and ")}: make another framework active, or give the project another main framework, first`)}">${f.source === "added" ? "Remove" : "Hide"}</button>`
              : `<button class="btn sm" data-rm="${esc(f.name)}">${f.source === "added" ? "Remove" : f.hidden ? "Show" : "Hide"}</button>`}
            <a class="btn sm" href="#/exec/suites" data-runs="${esc(f.name)}">Runs</a>` }],
        d.frameworks, { empty: "No framework found in the workspace. Add a folder below, or change the workspace." })}</div>
      <div class="card"><h2>Add a framework folder</h2><div class="toolbar">
        <label style="flex:1 1 360px" title="A path on the VALIQE server's machine, not on your computer (ARC-05)">Folder on the VALIQE server<input data-root placeholder="C:\\path\\to\\framework or a folder below the repository" style="width:100%"></label>
        <label style="flex:1 1 360px" title="The framework's git address: the server keeps a read-only copy pulled from it and never writes to it">or its git address<input data-git placeholder="https://host/team/framework.git" style="width:100%"></label>
        <label>Branch<input data-branch placeholder="the default branch" size="16"></label>
        <label>Name<input data-name placeholder="the folder's name" size="18"></label>
        <button class="btn primary" data-add>Add</button></div>
        <p class="small muted">Any folder ${esc(fams.map((x) => `${x.folder_rule} (${x.label})`).join(", or "))}. Nothing in it is changed: the platform reads its suites and keywords, and runs write their results into the platform's own data folder. A framework given by git address is read from a copy the server pulls from git (it never pushes); each run you start on the server takes a fresh copy, deleted after the job.</p></div>
      <p class="small muted">The <b>active</b> framework is the one the keyword catalog and the scenario builder work on, in projects that name no main framework of their own (Administration › Projects); Suite runs and the quality screens (flakiness, telemetry, reports) cover every framework.
        A framework is ${esc(fams.map((x) => x.layout).join("; or "))}. Folders below one are not searched.
        Builds publish into the active framework. ${esc(fams.map((x) => x.publish_note).filter(Boolean).join(" "))}</p>`;
    $("[data-rescan]", page).addEventListener("click", async () => render(await api("/api/frameworks?all=1&refresh=1")));
    $$("[data-act]", page).forEach((b) => b.addEventListener("click", async () => {
      try { render(await api(`/api/frameworks/${enc(b.dataset.act)}/activate?all=1`, { method: "POST", body: {} })); toast(`${b.dataset.act} is active`, "ok"); }
      catch (e) { toast(errorText(e), "bad"); }
    }));
    // Remove and Hide ask first (Show does not: it only brings a framework back)
    $$("[data-rm]", page).forEach((b) => b.addEventListener("click", async () => {
      const f = d.frameworks.find((x) => x.name === b.dataset.rm) || {};
      const ask = f.source === "added"
        ? [`Remove ${f.name} from VALIQE? Nothing in its folder is changed; you can add the folder again later.`, "Remove"]
        : f.hidden ? null
          : [`Hide ${f.name}? It is left out of suite runs, of the lists that offer a framework and of the Scenario Builder (scenarios that already use it say so); Show brings it back. Nothing in its folder is changed.`, "Hide"];
      if (ask && !(await confirmDialog(ask[0], ask[1], { danger: true, cancelLabel: "Keep it" }))) return;
      try {
        render(await api(`/api/frameworks/${enc(b.dataset.rm)}/remove?all=1`, { method: "POST", body: {} }));
        toast(ask ? `${f.name}: ${ask[1] === "Remove" ? "removed" : "hidden"}` : `${f.name} is shown again`, "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    }));
    $$("[data-setup]", page).forEach((box) => {
      const mode = $("[data-setup-mode]", box), script = $("[data-setup-script]", box);
      mode.addEventListener("change", () => { script.style.display = mode.value === "script" ? "" : "none"; });
      $("[data-setup-save]", box).addEventListener("click", async () => {
        try {
          render(await api(`/api/frameworks/${enc(box.dataset.setup)}/setup?all=1`, { method: "POST", body: { mode: mode.value, script: script.value.trim() } }));
          toast(`${box.dataset.setup}: setup saved`, "ok");
        } catch (e) { toast(errorText(e), "bad"); }
      });
    });
    $$("[data-runs]", page).forEach((a) => a.addEventListener("click", () => storage("qeip.suites.fw", a.dataset.runs)));
    $("[data-add]", page).addEventListener("click", async () => {
      try {
        render(await api("/api/frameworks?all=1", { method: "POST", body: { root: $("[data-root]", page).value.trim(), git_url: $("[data-git]", page).value.trim() || null, branch: $("[data-branch]", page).value.trim() || null, name: $("[data-name]", page).value.trim() || null } }));
        toast("Framework added", "ok");
      } catch (e) { toast(errorText(e), "bad"); }
    });
  }
}

// ---------------- suite runs ----------------

function results(job) {
  const s = job.summary || {};
  const tests = s.tests || [];
  const errors = (s.errors || []).length ? `<div class="note bad">${s.errors.map(esc).join("<br>")}</div>` : "";
  if (!tests.length) return `${errors}<p class="small muted">${esc(s.note || "No test results yet.")}</p>`;
  const files = `/api/suite-runs/${enc(job.id)}/files/`;
  // the report links of its framework family's map (NEW-194), sent with the job
  const links = (s.reports || []).map((r) => `<a class="btn sm" href="${files}${esc(r.path)}" target="_blank" rel="noopener">${esc(r.label)}</a>`).join(" ");
  return `${errors}<div class="toolbar" style="margin:8px 0">${links}
      ${(s.excluded || []).length ? `<span class="small muted">left out (quarantine): ${s.excluded.map(esc).join(", ")}</span>` : ""}</div>
    <div data-docs></div>
    ${table([
      { label: "Test", html: (t) => `${esc(t.name)}<div class="small muted">${esc(t.suite)}</div>` },
      { label: "Result", html: (t) => `${pill(t.run)}${t.attempts > 1 ? ` <span class="small muted">after ${t.attempts} tries</span>` : ""}` },
      { label: "Time", value: (t) => `${t.seconds}s` },
      { label: "Application", value: (t) => t.app || "—" },
      { label: "Message", html: (t) => `<span class="small" style="word-break:break-word">${esc(t.message || "")}</span>` }], tests)}`;
}

export async function suiteRuns(page, ctx, rest) {
  if (rest && rest.startsWith("job/")) {
    const id = rest.slice(4);
    page.innerHTML = `<p class="noprint"><a href="#/exec/suites">← Suite runs</a></p><div data-d></div><div class="card" data-res><h2>Results</h2><span class="spin"></span></div>`;
    const showResults = async () => {
      try {
        $("[data-res]", page).innerHTML = `<h2>Results</h2>${results(await api(`/api/jobs/${enc(id)}`))}`;
        const box = $("[data-docs]", page);
        if (box) { const d = await api(`/api/suite-runs/${enc(id)}/documents`).catch(() => null); if (d) box.innerHTML = documentList(d.documents, d.files_url); }
      }
      catch (e) { $("[data-res]", page).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
    };
    const stop = renderJobDetail($("[data-d]", page), id, { onDone: showResults });
    showResults();
    return stop;
  }
  page.innerHTML = `<h1>Suite runs</h1><p class="sub">Run the suites of any framework in the workspace</p><span class="spin"></span>`;
  let fws;
  try { fws = (await api("/api/frameworks")).frameworks.filter((f) => !f.hidden && f.exists); }
  catch (e) { page.innerHTML = `<h1>Suite runs</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  if (!fws.length) { page.innerHTML = `<h1>Suite runs</h1><div class="empty">No framework yet: <a href="#/admin/frameworks">Administration › Frameworks</a>.</div>`; return; }
  // the framework and the search are kept in the address (Back, a shared link); the framework also for the next visit
  const { state: st, save } = urlState({ fw: "", q: "" });
  let fw = st.fw || storage("qeip.suites.fw");
  if (!fws.some((f) => f.name === fw)) fw = (fws.find((f) => f.active) || fws[0]).name;
  const picked = new Set();
  let suites = null, timer = null;
  let waitMove = () => {};

  page.innerHTML = `<h1>Suite runs</h1>
    <p class="sub">Run the suites of any framework in the workspace; results go into the platform's data folder and into flakiness, telemetry and reports</p>
    <div class="card"><div class="toolbar">
      <label>Framework<select data-fw>${fws.map((f) => `<option ${f.name === fw ? "selected" : ""}>${esc(f.name)}</option>`).join("")}</select></label>
      <label>Argument file<select data-args><option value="">none</option></select></label>
      <label>Mode<select data-mode><option value="live">Live</option><option value="dry">Dry run</option></select></label>
      <label>Application<select data-app><option value="">from the test's folder</option>${ctx.apps.map((a) => `<option>${esc(a.app)}</option>`).join("")}</select></label></div>
      <div class="toolbar" style="margin-top:8px">
      <label>Include tags<input data-inc placeholder="smoke, p1" size="16"></label>
      <label>Exclude tags<input data-exc placeholder="wip" size="12"></label>
      <label>Test names<input data-test placeholder="Login*" size="14"></label>
      <label style="flex:1 1 220px">Variables (one NAME:value per line)<textarea data-vars rows="1" style="width:100%"></textarea></label>
      <label class="check small"><input type="checkbox" data-incq> Include tests in quarantine</label></div></div>
    <div class="card"><div class="toolbar"><h2 style="margin:0">Suites</h2>
      <input type="search" data-q placeholder="Search suite or test…" aria-label="Search suites" style="flex:1 1 200px" value="${esc(st.q)}"><span class="small muted" data-count></span>
      <button class="btn primary" data-run disabled>Run</button></div><div data-tree style="margin-top:8px"><span class="spin"></span></div></div>
    <div class="card"><h2>Recent suite runs</h2><div data-jobs><span class="spin"></span></div></div>`;

  async function loadSuites() {
    picked.clear(); sync();
    $("[data-tree]", page).innerHTML = '<span class="spin"></span>';
    try { suites = await api(`/api/frameworks/${enc(fw)}/suites`); }
    catch (e) { $("[data-tree]", page).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    $("[data-args]", page).innerHTML = `<option value="">none</option>${suites.args.map((a) => `<option>${esc(a)}</option>`).join("")}`;
    $("[data-args]", page).disabled = !said(suites.framework).argument_files;
    $("[data-vars]", page).placeholder = said(suites.framework).variables || "";
    tree();
  }

  function tree() {
    const q = $("[data-q]", page).value.trim().toLowerCase();
    const rows = suites.suites.filter((s) => !q || s.file.toLowerCase().includes(q) || s.tests.some((t) => t.toLowerCase().includes(q)));
    const folders = {};
    rows.forEach((s) => (folders[s.folder] = folders[s.folder] || []).push(s));
    $("[data-count]", page).textContent = `${rows.length} suite(s), ${rows.reduce((a, s) => a + s.tests.length, 0)} test(s)`;
    $("[data-tree]", page).innerHTML = Object.keys(folders).sort().map((f) => `<div style="margin-bottom:6px">
        <label class="check"><input type="checkbox" data-pick="${esc(f)}" ${picked.has(f) ? "checked" : ""}> <b>${esc(f === "." ? "(top folder)" : f)}</b></label>
        <div style="margin-left:22px">${folders[f].map((s) => `<label class="check small" style="display:block">
          <input type="checkbox" data-pick="${esc(s.file)}" ${picked.has(s.file) ? "checked" : ""}> ${esc(s.file.split("/").pop())}
          <span class="muted">${s.error ? `— <span style="color:var(--bad-text)">${esc(s.error)}</span>` : `— ${s.tests.length} test(s): ${esc(s.tests.slice(0, 4).join(", "))}${s.tests.length > 4 ? "…" : ""}`}</span></label>`).join("")}</div></div>`).join("")
      || '<div class="empty">No suite matches.</div>';
    $$("[data-pick]", page).forEach((c) => c.addEventListener("change", () => { c.checked ? picked.add(c.dataset.pick) : picked.delete(c.dataset.pick); sync(); }));
  }

  function sync() {
    const b = $("[data-run]", page);
    b.disabled = !picked.size;
    b.textContent = picked.size ? `Run ${picked.size} selection(s)` : "Run";
  }

  async function loadJobs() {
    // a hidden tab asks nothing: it looks again each second, and refreshes once it shows (ARC-25)
    waitMove();
    if (document.hidden) { clearTimeout(timer); timer = setTimeout(loadJobs, 1000); return; }
    try {
      const jobs = await api(forApp("/api/jobs?kind=suite&unassigned=1&limit=20"));
      $("[data-jobs]", page).innerHTML = table([
        { label: "Started", value: (j) => when(j.started_at || j.created_at) },
        { label: "Run", html: (j) => `<a href="#/exec/suites/job/${esc(j.id)}">${esc(j.title)}</a>` },
        { label: "Status", html: (j) => jobPill(j) },
        { label: "Tests", html: (j) => Object.entries((j.summary || {}).totals || {}).map(([k, n]) => `${pill(k)} ${n}`).join(" ") || "—" },
        { label: "Took", value: (j) => j.started_at ? duration(j.started_at, j.ended_at || Date.now() / 1000) : "—" }], jobs,
        { empty: "No suite run yet.", sortParam: "sort" });
      clearTimeout(timer);
      // the live stream tells when a suite run moves; without it, asked again in a few seconds (FEA-14)
      if (jobs.some((j) => j.status === "RUNNING" || j.status === "QUEUED")) waitMove = whenAnyJobMoves(loadJobs, (ctx.poll || 2) * 1000);
    } catch (e) { $("[data-jobs]", page).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
  }

  const list = (sel) => $(sel, page).value.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
  const keep = () => { st.fw = fw; st.q = $("[data-q]", page).value; save(); };
  $("[data-fw]", page).addEventListener("change", (e) => { fw = e.target.value; storage("qeip.suites.fw", fw); keep(); loadSuites(); });
  $("[data-q]", page).addEventListener("input", () => { keep(); tree(); });
  $("[data-run]", page).addEventListener("click", async () => {
    const body = { framework: fw, suites: [...picked], dryrun: $("[data-mode]", page).value === "dry",
      include: list("[data-inc]"), exclude: list("[data-exc]"), test: list("[data-test]"),
      variables: $("[data-vars]", page).value.split("\n").map((x) => x.trim()).filter(Boolean),
      include_quarantined: $("[data-incq]", page).checked };
    if ($("[data-args]", page).value) body.argumentfile = $("[data-args]", page).value;
    if ($("[data-app]", page).value) body.app = $("[data-app]", page).value;
    try {
      const r = await api("/api/suite-runs", { method: "POST", body });
      if (r.approval) { toast(r.message, "ok"); location.hash = approvalsHome(); return; }
      toast("Suite run queued", "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      location.hash = `#/exec/suites/job/${r.jobs[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
  loadSuites();
  loadJobs();
  return () => { clearTimeout(timer); waitMove(); };
}
