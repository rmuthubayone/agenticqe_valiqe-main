// Administration › Projects: the workspaces people are given, each with its applications, frameworks
// (and main framework), scenario folder, members and its own settings (projects.py).

import { api, esc, table, toast, confirmDialog, errorText, access, bytes, $, $$ } from "../ui.js";
import { renderForm, formActions } from "../forms.js";
import { notificationChannels, notificationEvents } from "./notifications.js";
import { projectSchedules } from "./schedules.js";

const enc = encodeURIComponent;
const TABS = [["general", "General"], ["apps", "Applications"], ["frameworks", "Frameworks"],
  ["scenarios", "Scenario folder"], ["members", "Members"], ["personas", "Personas"], ["settings", "Settings"], ["notifications", "Notifications"],
  ["schedules", "Schedules"]];
// Settings with a tab of their own, not in the Settings tab.
const OWN_TAB = ["frameworks.active", "scenario.project"];

// Administration › Project settings: a project's administrators manage its members and settings.
export async function projectSettings(page, ctx, rest) {
  if (!access.project) { page.innerHTML = `<h1>Project settings</h1><div class="note">Choose a project first (top right).</div>`; return; }
  return detail(page, ctx, access.project, (rest || "members").split("/")[0], true);
}

export async function projectsAdmin(page, ctx, rest, parts = []) {
  const [pid, tab] = parts;
  if (pid) return detail(page, ctx, pid, tab || "general");
  page.innerHTML = `<h1>Projects</h1><p class="sub">The workspaces people are given access to</p><span class="spin"></span>`;
  let d;
  try { d = await api("/api/projects"); }
  catch (e) { page.innerHTML = `<h1>Projects</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  const all = (v, word) => v === null ? `<span class="muted">every ${word}</span>` : v.length ? esc(v.join(", ")) : `<span class="muted">none yet</span>`;
  page.innerHTML = `<h1>Projects</h1>
    <p class="sub">A project holds its applications, frameworks, scenario folder and settings. People see only the projects they are members of, and do there what their role allows.</p>
    <div class="card">${table([
      { label: "Project", html: (p) => `<a href="#/admin/projects/${enc(p.id)}"><b>${esc(p.name)}</b></a>${p.archived ? ' <span class="badge warn">archived</span>' : ""}
          ${p.description ? `<div class="small muted">${esc(p.description)}</div>` : ""}` },
      { label: "Workspace", html: (p) => p.workspace ? "own" : `<span class="muted">shared</span>` },
      { label: "Applications", html: (p) => all(p.apps, "application") },
      { label: "Frameworks", html: (p) => all(p.frameworks, "framework") },
      { label: "Members", value: (p) => Object.keys(p.members || {}).length }], d.projects)}</div>
    <div class="card"><h2>New project</h2>
      <p class="small">A new project starts empty: add its applications, choose its frameworks and scenario folder, then add its members.</p>
      <div class="toolbar"><label>Name<input data-name size="24" autocomplete="off"></label>
        <label>Description<input data-desc size="40" autocomplete="off"></label>
        <label class="check" title="Its test cases, applications, page scans and results are kept apart from every other project's"><input type="checkbox" data-own checked> Own workspace</label>
        <button class="btn primary" data-create>Create</button></div>
      <p class="small muted">Without its own workspace, the project shares the folders of the projects set up before workspaces, and its applications are chosen from theirs.</p></div>`;
  $("[data-create]", page).addEventListener("click", async () => {
    try {
      const p = await api("/api/projects", { method: "POST", body: { name: $("[data-name]", page).value.trim(),
        description: $("[data-desc]", page).value.trim(), workspace: $("[data-own]", page).checked } });
      toast("Project created", "ok");
      location.hash = `#/admin/projects/${enc(p.id)}/${p.workspace ? "frameworks" : "apps"}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// own: Project settings of the person's own project (its members and settings only).
async function detail(page, ctx, pid, tab, own = false) {
  const base = own ? "#/admin/project" : `#/admin/projects/${enc(pid)}`;
  const tabs = own ? TABS.filter(([id]) => ["members", "personas", "settings", "notifications", "schedules"].includes(id)) : TABS;
  if (!tabs.some(([id]) => id === tab)) tab = tabs[0][0];
  const back = own ? "" : `<p class="noprint"><a href="#/admin/projects">← Projects</a></p>`;
  page.innerHTML = `${back}<span class="spin"></span>`;
  let p;
  try { p = await api(`/api/projects/${enc(pid)}`); }
  catch (e) { page.innerHTML = `${back}<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const o = p.options;
  page.innerHTML = `${back}${own ? `<p class="sub">Project settings</p>` : ""}
    <h1>${esc(p.name)}${p.archived ? ' <span class="badge warn">archived</span>' : ""}</h1>
    <p class="sub">${esc(p.description || "")}</p>
    <div class="toolbar tabs" role="tablist">${tabs.map(([id, label]) =>
      `<a class="btn ${id === tab ? "primary" : ""}" role="tab" href="${base}/${id}">${esc(label)}</a>`).join("")}</div>
    <div class="card" data-body></div>`;
  const body = $("[data-body]", page);
  const save = async (changes, done = "Saved") => {
    try {
      await api(`/api/projects/${enc(pid)}`, { method: "PUT", body: changes });
      toast(done, "ok");
      detail(page, ctx, pid, tab, own);
    } catch (e) { toast(errorText(e), "bad"); }
  };
  const withSetting = (key, value) => {
    const s = { ...p.settings };
    if (value === null || value === "") delete s[key]; else s[key] = value;
    return s;
  };

  if (tab === "general") {
    body.innerHTML = `<h2>General</h2>
      <div class="toolbar" style="flex-wrap:wrap"><label>Name<input data-name size="28" value="${esc(p.name)}"></label>
        <label>Description<input data-desc size="50" value="${esc(p.description || "")}"></label>
        <button class="btn primary" data-save>Save</button></div>
      <p class="small">${p.workspace ? `Workspace: its own (<code>${esc(p.workspace_folder || p.workspace)}</code>). Its test cases, applications, page scans and results are kept apart from every other project's.`
        : "Workspace: shared with the projects set up before workspaces."}</p>
      ${!p.workspace && p.id !== "default" && p.apps !== null ? `<div data-move>
        <p class="small">Moving it into a workspace of its own moves its applications, their page scans and their test cases (with their build files and records) out of the shared folders. Look at what would move first; nothing changes until you move.</p>
        <button class="btn" data-preview>Preview the move</button><div data-plan style="margin-top:12px"></div></div>` : ""}
      ${p.id === "default" ? `<p class="small muted">Default holds everything set up before projects existed; it cannot be archived.</p>`
        : `<p class="small">${p.archived ? "Archived: no one opens it; its data is kept." : "Archiving closes the project for everyone; its data is kept and it can be restored."}</p>
           <button class="btn" data-archive>${p.archived ? "Restore" : "Archive"}</button>`}`;
    $("[data-save]", body).addEventListener("click", () => save({ name: $("[data-name]", body).value.trim(), description: $("[data-desc]", body).value.trim() }));
    const preview = $("[data-preview]", body);
    if (preview) preview.addEventListener("click", () => movePreview($("[data-plan]", body), pid,
      () => detail(page, ctx, pid, tab, own)));
    const arch = $("[data-archive]", body);
    if (arch) arch.addEventListener("click", async () => {
      if (!p.archived && !(await confirmDialog(`Archive ${p.name}? Its members can no longer open it.`, "Archive"))) return;
      save({ archived: !p.archived }, p.archived ? "Project restored" : "Project archived");
    });
  }

  if (tab === "apps" || tab === "frameworks") {
    const key = tab;
    const word = key === "apps" ? "application" : "framework";
    const choices = key === "apps" ? o.apps.map((a) => ({ name: a, note: "" }))
      : o.frameworks.map((f) => ({ name: f.name, note: f.rel + (f.exists ? "" : " (missing)") }));
    const chosen = p[key];
    const main = p.settings["frameworks.active"] || "";
    body.innerHTML = `<h2>${key === "apps" ? "Applications" : "Frameworks"}</h2>
      ${key === "apps" && p.workspace ? `<p class="small">The applications in this project's own workspace. Add one under Applications while working in this project.</p>` : ""}
      <label class="check"><input type="radio" name="mode" value="all" ${chosen === null ? "checked" : ""}> Every ${word}, also those added later</label><br>
      <label class="check"><input type="radio" name="mode" value="some" ${chosen !== null ? "checked" : ""}> These ${word}s:</label>
      <div data-list style="margin:6px 0 0 24px">${choices.map((c) => `<label class="check" style="display:block">
        <input type="checkbox" value="${esc(c.name)}" ${chosen && chosen.includes(c.name) ? "checked" : ""}> ${esc(c.name)}
        ${c.note ? `<span class="small muted">${esc(c.note)}</span>` : ""}</label>`).join("") || `<span class="muted">The platform has none yet.</span>`}</div>
      ${key === "frameworks" ? `<p><label>Main framework (builds publish into it; the keyword catalog uses it)
          <select data-main><option value="">— the platform's active framework —</option>${o.frameworks.map((f) =>
            `<option ${f.name === main ? "selected" : ""}>${esc(f.name)}</option>`).join("")}</select></label></p>` : ""}
      <p class="small muted">${key === "apps"
        ? "Members see and work on these applications only: their crawls, tests, builds, runs and reports. An application may be in several projects."
        : "Members see these frameworks only: their keywords, suites and scenario steps. A framework may be in several projects."}</p>
      <button class="btn primary" data-save>Save</button>`;
    const sync = () => { const some = $("input[name=mode]:checked", body).value === "some"; $$("[data-list] input", body).forEach((c) => { c.disabled = !some; }); };
    $$("input[name=mode]", body).forEach((r) => r.addEventListener("change", sync));
    sync();
    $("[data-save]", body).addEventListener("click", () => {
      const some = $("input[name=mode]:checked", body).value === "some";
      const list = some ? $$("[data-list] input:checked", body).map((c) => c.value) : null;
      const changes = { [key]: list };
      if (key === "frameworks") changes.settings = withSetting("frameworks.active", $("[data-main]", body).value);
      save(changes);
    });
  }

  if (tab === "scenarios") {
    const folder = p.settings["scenario.project"] || "";
    body.innerHTML = `<h2>Scenario folder</h2>
      <p class="small">Where the project's end-to-end scenarios, their test data and their run results are kept: a folder with
        <span class="mono">frameworks.json</span> (naming the frameworks its steps use) and a <span class="mono">Scenarios</span> folder.</p>
      <div class="toolbar"><label style="flex:1" title="A path on the VALIQE server's machine, not on your computer (ARC-05)">Folder on the VALIQE server<input data-folder value="${esc(folder)}" style="width:100%" placeholder="C:\\Projects\\Scenarios"></label>
        <button class="btn primary" data-save>Save</button></div>
      <p>${folder ? (o.scenario_folder_ok ? '<span class="badge ok">a scenario folder</span>' : '<span class="badge bad">not a scenario folder</span>')
        : `<span class="muted">${p.id === "default" ? "Empty: the platform's setting, else the first scenario folder in the frameworks workspace." : "Empty: the project has no scenarios yet."}</span>`}</p>`;
    $("[data-save]", body).addEventListener("click", () => save({ settings: withSetting("scenario.project", $("[data-folder]", body).value.trim()) }));
  }

  if (tab === "notifications") {
    body.innerHTML = '<div data-chat></div><div data-events style="margin-top:28px"></div>';
    notificationEvents($("[data-events]", body), { base: `/api/projects/${enc(pid)}/notifications/events`, perm: "project.manage" });
    notificationChannels($("[data-chat]", body), { base: `/api/projects/${enc(pid)}/notifications`, perm: "project.manage",
      intro: "This project's runs: its scenario runs, suite runs and test runs." });
  }

  if (tab === "schedules") projectSchedules(body, pid);

  if (tab === "members") {
    const members = Object.entries(p.members).filter(([user]) => o.users.includes(user)).map(([user, role]) => ({ user, role }));   // archived people stay out of the list (GAP-90)
    const roleOptions = (sel) => o.roles.map((r) => `<option value="${esc(r.id)}" ${r.id === sel ? "selected" : ""}>${esc(r.name)}</option>`).join("");
    const others = o.users.filter((u) => !(u in p.members));
    const personas = Object.entries(p.personas || {});
    const held = p.member_personas || {};
    const personaOptions = (sel) => `<option value="">— none (sees everything) —</option>` + personas.map(([id, x]) =>
      `<option value="${esc(id)}" ${id === sel ? "selected" : ""}>${esc(x.name)}</option>`).join("");
    body.innerHTML = `<h2>Members</h2>
      ${table([{ label: "Person", value: (m) => m.user },
               { label: "Role", html: (m) => `<select data-role="${esc(m.user)}">${roleOptions(m.role)}</select>` },
               ...(personas.length ? [{ label: "Persona", html: (m) => `<select data-persona="${esc(m.user)}">${personaOptions(held[m.user])}</select>` }] : []),
               { label: "", html: (m) => `<button class="btn sm" data-remove="${esc(m.user)}">Remove</button>` }], members, { empty: "No members yet." })}
      <div class="toolbar" style="margin-top:10px">
        <label>Person<select data-new-user>${others.map((u) => `<option>${esc(u)}</option>`).join("") || "<option value=''>everyone is a member</option>"}</select></label>
        <label>Role<select data-new-role>${roleOptions("test_engineer")}</select></label>
        <button class="btn primary" data-add ${others.length ? "" : "disabled"}>Add</button></div>
      <p class="small muted">Platform administrators open every project without being members. People are created in Administration › Users.</p>`;
    const member = async (user, role) => {
      try {
        if (role) await api(`/api/projects/${enc(pid)}/members/${enc(user)}`, { method: "PUT", body: { role } });
        else await api(`/api/projects/${enc(pid)}/members/${enc(user)}/remove`, { method: "POST", body: {} });
        toast(role ? "Role saved" : "Member removed", "ok");
        detail(page, ctx, pid, tab, own);
      } catch (e) { toast(errorText(e), "bad"); }
    };
    $$("[data-role]", body).forEach((s) => s.addEventListener("change", () => member(s.dataset.role, s.value)));
    $$("[data-persona]", body).forEach((s) => s.addEventListener("change", async () => {
      try {
        await api(`/api/projects/${enc(pid)}/members/${enc(s.dataset.persona)}/persona`, { method: "PUT", body: { persona: s.value || null } });
        toast("Persona saved", "ok");
        detail(page, ctx, pid, tab, own);
      } catch (e) { toast(errorText(e), "bad"); }
    }));
    $$("[data-remove]", body).forEach((b) => b.addEventListener("click", async () => {
      if (await confirmDialog(`Remove ${b.dataset.remove} from ${p.name}?`, "Remove", { danger: true })) member(b.dataset.remove, null);
    }));
    $("[data-add]", body).addEventListener("click", () => member($("[data-new-user]", body).value, $("[data-new-role]", body).value));
  }

  if (tab === "personas") {
    const personas = Object.entries(p.personas || {}).map(([id, x]) => ({ id, ...x,
      holders: Object.entries(p.member_personas || {}).filter(([, v]) => v === id).map(([u]) => u) }));
    const appChecks = (chosen, attr) => (o.persona_apps || o.apps).map((a) => `<label class="check" style="display:inline-block;margin-right:12px">
      <input type="checkbox" ${attr} value="${esc(a)}" ${chosen.includes(a) ? "checked" : ""}> ${esc(a)}</label>`).join("")
      || `<span class="muted">The project has no applications yet.</span>`;
    body.innerHTML = `<h2>Personas</h2>
      <p class="small">A persona is the part of the business a member works in. A member holds at most one persona (set on the Members tab).
        A member with a persona sees only the scenarios with a step in one of its applications (a scenario with no such step yet is seen by everyone); a member without one sees every scenario.
        The applications offered are the project's and those its scenario steps work in (each framework's application folders, else the framework itself).</p>
      ${table([{ label: "Persona", html: (x) => `<input data-pname="${esc(x.id)}" value="${esc(x.name)}" size="22">` },
               { label: "Applications", html: (x) => appChecks(x.apps, `data-papp="${esc(x.id)}"`) },
               { label: "Members", value: (x) => x.holders.join(", ") || "—" },
               { label: "", html: (x) => `<button class="btn sm" data-psave="${esc(x.id)}">Save</button>
                   <button class="btn sm" data-pdelete="${esc(x.id)}">Delete</button>` }], personas, { empty: "No personas yet." })}
      <h3 style="margin-top:18px">New persona</h3>
      <div class="toolbar"><label>Name<input data-new-name size="24" autocomplete="off" placeholder="Warehouse user"></label></div>
      <div style="margin:6px 0">${appChecks([], "data-new-app")}</div>
      <button class="btn primary" data-pcreate>Create</button>`;
    const call = async (url, method, payload, done) => {
      try { await api(url, { method, body: payload }); toast(done, "ok"); detail(page, ctx, pid, tab, own); }
      catch (e) { toast(errorText(e), "bad"); }
    };
    $("[data-pcreate]", body).addEventListener("click", () => call(`/api/projects/${enc(pid)}/personas`, "POST",
      { name: $("[data-new-name]", body).value.trim(), apps: $$("[data-new-app]:checked", body).map((c) => c.value) }, "Persona created"));
    $$("[data-psave]", body).forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.psave;
      call(`/api/projects/${enc(pid)}/personas/${enc(id)}`, "PUT", {
        name: $(`[data-pname="${CSS.escape(id)}"]`, body).value.trim(),
        apps: $$(`[data-papp="${CSS.escape(id)}"]:checked`, body).map((c) => c.value) }, "Persona saved");
    }));
    $$("[data-pdelete]", body).forEach((b) => b.addEventListener("click", async () => {
      const x = personas.find((y) => y.id === b.dataset.pdelete);
      if (await confirmDialog(`Delete the persona ${x.name}?`, "Delete", { danger: true }))
        call(`/api/projects/${enc(pid)}/personas/${enc(x.id)}/delete`, "POST", {}, "Persona deleted");
    }));
  }

  if (tab === "settings") {
    // The platform's value is each setting's default here: "reset" goes back to inheriting it.
    const fields = o.fields.filter((f) => !OWN_TAB.includes(f.key))
      .map((f) => ({ ...f, default: f.platform }));
    const shown = new Set(fields.map((f) => f.key));
    const own = Object.keys(p.settings).filter((k) => shown.has(k)).length;
    body.innerHTML = `<h2>Settings</h2>
      <p class="small">Values set for this project; every other setting is the platform's (Administration › Platform settings).
        Under each setting, “default” is the platform's value: resetting a setting goes back to it.
        ${own ? `${own} set for this project.` : "None set for this project yet."}</p>
      <div data-form></div><div class="form-actions" data-actions></div>`;
    const values = Object.fromEntries(fields.map((f) => [f.key, f.key in p.settings ? p.settings[f.key] : null]));
    let refresh = () => {};
    const form = renderForm($("[data-form]", body), fields, values, { allowReset: true, project: pid, onChange: (dirty) => refresh(dirty) });
    refresh = formActions($("[data-actions]", body), form, async (changes) => {
      const s = { ...p.settings };
      Object.entries(changes).forEach(([k, v]) => { if (v === null) delete s[k]; else s[k] = v; });
      try {
        await api(own ? `/api/projects/${enc(pid)}/settings` : `/api/projects/${enc(pid)}`, { method: "PUT", body: { settings: s } });
        toast("Settings saved", "ok"); detail(page, ctx, pid, tab, own);
      }
      catch (e) {
        if (e.detail) form.showErrors(Object.fromEntries(Object.entries(e.detail).map(([k, v]) => [k.replace(/^settings\./, ""), v])));
        toast(errorText(e), "bad");
      }
    });
  }
}

// ARC-01 stage 2: what moving a project from before workspaces into its own would move, then the move.
async function movePreview(box, pid, done) {
  box.innerHTML = `<span class="spin"></span>`;
  let plan;
  try { plan = await api(`/api/projects/${enc(pid)}/workspace-move`); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const kinds = {};
  for (const i of plan.items) {
    const k = kinds[i.kind] || (kinds[i.kind] = { items: 0, files: 0, bytes: 0, copied: 0 });
    k.items += 1; k.files += i.files; k.bytes += i.bytes; if (i.op === "copy") k.copied += 1;
  }
  const rows = Object.entries(kinds).map(([kind, k]) => `<tr><td>${esc(kind)}</td><td class="num">${k.items}</td>
    <td class="num">${k.files}</td><td class="num">${esc(bytes(k.bytes))}</td>
    <td class="small muted">${k.copied ? `${k.copied} copied, not moved` : ""}</td></tr>`).join("");
  const records = Object.entries(plan.records || {}).map(([f, keys]) => `${esc(f)}: ${keys.length}`).join(", ");
  box.innerHTML = `<h3>What would move</h3>
    <p class="small">Into <code>${esc(plan.target)}</code>: ${plan.apps.length} application(s) (${esc(plan.apps.join(", ") || "none")}),
      ${plan.tests.length} test case(s), ${plan.files} files, ${esc(bytes(plan.bytes))}.${records ? ` Records: ${records}.` : ""}</p>
    ${rows ? `<div class="scroll"><table><thead><tr><th>Kind</th><th class="num">Items</th><th class="num">Files</th><th class="num">Size</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}
    <details><summary class="small">Every item (${plan.items.length})</summary><div class="scroll"><table class="small"><thead><tr><th>Kind</th><th>From</th><th>To</th></tr></thead><tbody>
      ${plan.items.map((i) => `<tr><td>${esc(i.kind)}${i.op === "copy" ? " (copy)" : ""}</td><td><code>${esc(i.from)}</code></td><td><code>${esc(i.to)}</code></td></tr>`).join("")}
    </tbody></table></div></details>
    ${plan.blocked.length ? `<div class="note bad"><b>Blocked</b><ul>${plan.blocked.map((b) => `<li>${esc(b)}</li>`).join("")}</ul></div>` : ""}
    ${plan.notes.length ? `<div class="note"><b>To know</b><ul>${plan.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>` : ""}
    ${plan.blocked.length ? "" : `<p class="small">Each original is kept in a backup folder in the platform's data, with a list of where each one came from.</p>
      <button class="btn primary" data-go>Move into its own workspace</button>`}`;
  const go = $("[data-go]", box);
  if (!go) return;
  go.addEventListener("click", async () => {
    if (!(await confirmDialog(`Move ${plan.name}'s ${plan.files} files into its own workspace? Jobs cannot run while it moves.`, "Move"))) return;
    go.disabled = true;
    try {
      const r = await api(`/api/projects/${enc(pid)}/workspace-move`, { method: "POST", body: { fingerprint: plan.fingerprint } });
      toast(`Moved ${r.moved} items; backup in ${r.backup}`, "ok");
      done();
    } catch (e) {
      go.disabled = false;
      toast(errorText(e), "bad");
      if (e.status === 409) movePreview(box, pid, done);
    }
  });
}
