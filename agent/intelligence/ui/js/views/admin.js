// Administration: applications & environments (4.7.1), agent configuration (4.7.2),
// models (4.7.3), audit log (4.7.4), platform settings (4.7.5).

import { api, esc, pill, when, ago, bytes, table, toast, errorText, kvlist, pager, pageSize, fileLink, confirmDialog, dialog, urlState, can, $, $$ } from "../ui.js";
import { renderForm, formActions, liveLists } from "../forms.js";
import { mountAgentForm, tabs } from "./build.js";
import { submitJob, jobsTable, KIND_ROUTE, jobLink } from "./jobs.js";
import { serverScreenOnly } from "./atserver.js";
import { scheduleTable } from "./schedules.js";

// ---------------- applications ----------------

// The latest crawl: when, finished / total pages, linked to its job when the platform ran it.
function lastCrawl(c) {
  if (!c) return "—";
  const pages = c.pages != null ? ` · ${c.pages.toLocaleString()} pages${c.failed ? `, ${c.failed.toLocaleString()} failed to load` : ""}` : "";
  const label = `${esc(ago(c.at))}${esc(pages)}`;
  return c.job ? `<a href="${KIND_ROUTE.crawl}/${esc(c.job.id)}" title="${esc(c.id)}">${label}</a> ${c.job.status !== "DONE" ? pill(c.job.status) : ""}`
    : `<span title="${esc(c.id)} (not started from the platform)">${label}</span>`;
}

export async function apps(page, ctx, rest) {
  if (rest) return appDetail(page, ctx, rest);
  const [list, archived] = await Promise.all([api("/api/apps"), api("/api/apps-archived")]);
  page.innerHTML = `<h1>Applications & environments</h1><p class="sub">Each application is a crawl config in agent/crawl_configs; environments and identities belong to it.</p>
    <div class="card">${table([
      { label: "Application", html: (a) => `<a href="#/admin/apps/${encodeURIComponent(a.app)}">${esc(a.title || a.app)}</a>`
          + (a.title && a.title !== a.app ? ` <span class="small muted">${esc(a.app)}</span>` : "") },
      { label: "Start URL", value: (a) => a.start_url || "—" },
      { label: "Environments", value: (a) => a.environments.join(", ") },
      { label: "Identities", value: (a) => a.identities.join(", ") || "—" },
      { label: "Configured pages / journeys", value: (a) => `${a.pages} / ${a.journeys}` },
      { label: "Crawled pages / states", cls: "num", value: (a) => a.last_crawl && a.last_crawl.pages != null
          ? `${a.last_crawl.pages.toLocaleString()} / ${(a.last_crawl.states || 0).toLocaleString()}` : "—" },
      { label: "Mode", value: (a) => a.site_mode ? "site" : "pages" },
      { label: "Last crawl", html: (a) => lastCrawl(a.last_crawl) },
      { label: "", html: (a) => (a.error ? `<span class="st FAIL" title="${esc(a.error)}">invalid</span> ` : "")
          + `<button class="btn sm" data-archive="${esc(a.app)}" title="Move its crawl config to agent/crawl_configs/Archieve">Archive</button>` },
    ], list, { empty: "No applications yet." })}
      <p class="muted small">Configured: the pages and journeys named in the crawl config. Crawled: the latest crawl, counted as the Application map counts it.</p></div>
    <div class="card"><h2>New application</h2><div class="toolbar">
      <label>Name<input data-n="app" placeholder="my_app" size="16"></label>
      <label>Start URL<input data-n="start_url" placeholder="https://…" size="40"></label>
      <label class="check" title="Find pages from the links of the start page (site mode). Off: only the start page and the pages you list"><input type="checkbox" data-n="site_mode" checked> Site mode</label>
      <button class="btn primary" data-create style="align-self:flex-end">Create</button></div>
      <p class="muted small">Starts from agent/crawl_configs/templates/new_application.json (limits, a deny list and site-mode limits). Edit the rest in the application's settings.</p></div>
    ${archived.length ? `<div class="card"><h2>Archived</h2>${table([
      { label: "Application", value: (a) => a.app },
      { label: "Archived", value: (a) => ago(a.at) },
      { label: "File", html: (a) => `<span class="small muted">${esc(a.path)}</span>` },
      { label: "", html: (a) => `<button class="btn sm" data-restore="${esc(a.app)}">Restore</button>` },
    ], archived)}<p class="muted small">Its crawls, tests and environments are kept: restoring brings the application back as it was.</p></div>` : ""}`;
  $$("[data-archive]", page).forEach((b) => b.addEventListener("click", async () => {
    const app = b.dataset.archive;
    if (!(await confirmDialog(`Archive ${app}? Its crawl config (and its ${app}.*.json files, such as credentials) move to agent/crawl_configs/Archieve. Its crawls, tests and environments stay; you can restore it here.`, "Archive"))) return;
    try {
      const r = await api(`/api/apps/${encodeURIComponent(app)}/archive`, { method: "POST", body: {} });
      toast(`${app} archived (${r.moved.join(", ")})`, "ok");
      document.dispatchEvent(new CustomEvent("qeip:context-changed"));
      apps(page, ctx);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  $$("[data-restore]", page).forEach((b) => b.addEventListener("click", async () => {
    const app = b.dataset.restore;
    try {
      await api(`/api/apps-archived/${encodeURIComponent(app)}/restore`, { method: "POST", body: {} });
      toast(`${app} restored`, "ok");
      document.dispatchEvent(new CustomEvent("qeip:context-changed"));
      apps(page, ctx);
    } catch (e) { toast(errorText(e), "bad"); }
  }));
  $("[data-create]", page).addEventListener("click", async () => {
    const body = { app: $('[data-n="app"]', page).value.trim(), start_url: $('[data-n="start_url"]', page).value.trim(),
      site_mode: $('[data-n="site_mode"]', page).checked };
    try {
      await api("/api/apps", { method: "POST", body });
      toast(`${body.app} created`, "ok");
      document.dispatchEvent(new CustomEvent("qeip:context-changed"));
      location.hash = `#/admin/apps/${encodeURIComponent(body.app)}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

async function appDetail(page, ctx, app) {
  page.innerHTML = `<p class="noprint"><a href="#/admin/apps">← Applications</a></p><h1>${esc(app)}</h1><p class="sub" data-path></p>
    <div class="tabs"><a data-tab="config" class="on">Crawl settings</a><a data-tab="envs">Environments</a><a data-tab="ids">Identities</a></div>
    <div data-pane="config"><div class="card"><div data-form><span class="spin"></span></div><div class="form-actions" data-actions></div></div></div>
    <div data-pane="envs" hidden><div class="card" data-envs><span class="spin"></span></div></div>
    <div data-pane="ids" hidden><div class="card" data-ids><span class="spin"></span></div></div>`;
  tabs(page);
  // crawl settings
  const loadForm = async () => {
    const f = await api(`/api/apps/${encodeURIComponent(app)}/config`);
    $("[data-path]", page).innerHTML = `Saved to ${fileLink(f.path)} (a backup is kept for every save).`;
    let refresh = () => {};
    const form = renderForm($("[data-form]", page), f.fields, f.values, { allowReset: true, onChange: (d) => refresh(d) });
    if (f.other_keys.length) $("[data-form]", page).insertAdjacentHTML("beforeend",
      `<p class="muted small">Also in the file, kept as they are: ${f.other_keys.map(esc).join(", ")}.</p>`);
    refresh = formActions($("[data-actions]", page), form, async (changes) => {
      try {
        await api(`/api/apps/${encodeURIComponent(app)}/config`, { method: "PUT", body: { changes } });
        toast("Crawl settings saved", "ok");
        await loadForm();
      } catch (e) { if (e.detail) form.showErrors(e.detail); toast(errorText(e), "bad"); }
    });
  };
  await loadForm();
  // API tests may change data: sent only when the person changed the box; a value stored before is kept as it is, and
  // a row that follows the installation's default stays following it (nothing is stored for it)
  const apiWrites = (tr) => {
    const box = $('[data-e="api_writes"]', tr);
    if (!box) return {};
    if (box.checked !== (box.dataset.was === "1")) return { api_writes: box.checked };
    return box.dataset.stored === "" ? {} : { api_writes: box.dataset.stored === "true" };
  };
  // environments
  const loadEnvs = async () => {
    const d = await api(`/api/apps/${encodeURIComponent(app)}/environments`);
    const box = $("[data-envs]", page);
    // default: an empty URL follows the crawl config; a URL other than the config's is flagged.
    const urlCell = (e) => e.name === "default" && e.follows_config
      ? `<input data-e="start_url" value="" placeholder="${esc(e.start_url || "")} (crawl config)" size="34">`
      : `<input data-e="start_url" value="${esc(e.start_url || "")}" size="34">${e.config_start_url
        ? `<div class="small bad-text">The crawl config starts at ${esc(e.config_start_url)}: empty this field to follow it</div>` : ""}`;
    // "Runs need approval" is shown to, and set by, those who may approve runs (administrators): NEW-167
    const approver = can("exec.approve");
    const row = (e) => `<tr><td><input data-e="name" value="${esc(e.name)}" size="10"></td><td>${urlCell(e)}</td>
      <td>${e.domains_follow_config
        ? `<input data-e="allowed_domains" value="" placeholder="${esc((e.allowed_domains || []).join(", ") || "host of the start URL")} (crawl config)" size="24">`
        : `<input data-e="allowed_domains" value="${esc((e.allowed_domains || []).join(", "))}" placeholder="host of the start URL" size="24">`}</td>
      <td><input data-e="api_url" value="${esc(e.api_url || "")}" size="26" placeholder="https://host/api (optional)" aria-label="API address" title="Where this environment's API is (API test cases). A key or token for it goes in Credentials"></td>
      <td><label class="switch" title="API tests that create, change or delete data may run here. Off for a system that must not be changed: those cases are generated skipped, with the reason"><input type="checkbox" data-e="api_writes" data-stored="${typeof e.api_writes === "boolean" ? e.api_writes : ""}" data-was="${(e.api_writes_effective ?? d.api_writes_default) ? "1" : "0"}" ${(e.api_writes_effective ?? d.api_writes_default) ? "checked" : ""} aria-label="API tests may change data"><span></span></label>${typeof e.api_writes === "boolean" || e.api_writes_inherited === false ? "" : '<div class="muted small">default</div>'}</td>
      <td><input data-e="notes" value="${esc(e.notes || "")}" size="18"></td>
      ${approver ? `<td><label class="switch" title="A run, suite run or build here starts once someone allowed to approve runs approves it (needs sign-in: someone else approves)"><input type="checkbox" data-e="approval" ${e.approval ? "checked" : ""} aria-label="Runs need approval"><span></span></label></td>` : ""}
      <td><input data-e="data" value="${esc(Object.entries(e.data || {}).map(([k, v]) => `${k}=${v}`).join("; "))}" size="22" placeholder="name=value; name=value" aria-label="Test data overrides" title="A run here gets each as QE_DATA_<NAME>; an API build fills a test case's {{name}} with it. Plain values only: secrets belong in the credentials"></td>
      <td>${e.name ? `<button class="btn sm" data-cred="${esc(e.name)}" title="This environment's own sign-in credentials (names shown, values never)">Credentials</button>` : ""}</td>
      <td><button class="btn sm" data-del>✕</button></td></tr>`;
    box.innerHTML = `<h3>Environments</h3><p class="muted small">The crawler knows no environments: a crawl of an environment whose URL differs uses a copy of the crawl config with this start URL and these domains (in the platform's data folder). The application's own file is not changed.
      <b>default</b> keeps only what you change: left empty, its start URL and domains follow the crawl config.
      Each environment may have its own credentials (its crawls and sign-ins use them, and its runs get them as QE_SECRET_&lt;NAME&gt;), test data overrides (QE_DATA_&lt;NAME&gt;)${approver ? ", and an approval before runs on it" : ""}.</p>
      <div class="tw"><table><thead><tr><th>Name</th><th>Start URL</th><th>Allowed domains</th><th>API address</th><th>API tests may change data</th><th>Notes</th>${approver ? "<th>Approval</th>" : ""}<th>Test data</th><th></th><th></th></tr></thead><tbody data-rows>${d.environments.map(row).join("")}</tbody></table></div>
      <div class="toolbar" style="margin-top:8px"><button class="btn sm" data-add>+ Add environment</button><button class="btn primary right" data-save>Save environments</button></div>`;
    const bindDel = () => $$("[data-del]", box).forEach((b) => { b.onclick = () => b.closest("tr").remove(); });
    bindDel();
    $$("[data-cred]", box).forEach((b) => b.addEventListener("click", () => envCredentials(app, b.dataset.cred)));
    $("[data-add]", box).addEventListener("click", () => { $("[data-rows]", box).insertAdjacentHTML("beforeend", row({ name: "", start_url: "" })); bindDel(); });
    $("[data-save]", box).addEventListener("click", async () => {
      const items = $$("[data-rows] tr", box).map((tr) => ({
        name: $('[data-e="name"]', tr).value.trim(), start_url: $('[data-e="start_url"]', tr).value.trim(),
        allowed_domains: $('[data-e="allowed_domains"]', tr).value.split(",").map((s) => s.trim()).filter(Boolean),
        api_url: $('[data-e="api_url"]', tr).value.trim(), ...apiWrites(tr),
        notes: $('[data-e="notes"]', tr).value.trim(), ...(approver ? { approval: $('[data-e="approval"]', tr).checked } : {}),
        data: Object.fromEntries($('[data-e="data"]', tr).value.split(";").map((x) => x.split("="))
          .filter((kv) => kv.length > 1 && kv[0].trim()).map(([k, ...v]) => [k.trim(), v.join("=").trim()])) }));
      try {
        await api(`/api/apps/${encodeURIComponent(app)}/environments`, { method: "PUT", body: { environments: items } });
        toast("Environments saved", "ok");
        document.dispatchEvent(new CustomEvent("qeip:context-changed"));
      } catch (e) { toast(errorText(e), "bad"); }
    });
  };
  await loadEnvs();
  // identities
  const d = await api(`/api/apps/${encodeURIComponent(app)}/identities`);
  const cred = d.credentials_file;
  $("[data-ids]", page).innerHTML = `<h3>Identities</h3>
    ${cred ? kvlist([["Credentials file", esc(cred.path)], ["Exists", cred.exists === true ? pill("OK") : pill("FAIL")],
      ["Ignored by git", cred.git_ignored ? pill("OK") : cred.git_ignored === false ? pill("FAIL") : "—"]]) : '<p class="muted small">No credentials file in this config.</p>'}
    ${table([
      { label: "Identity", value: (i) => i.name },
      { label: "Sign-in", value: (i) => i.manual_sign_in ? "by a person (browser opens)" : "login steps" },
      { label: "Credentials", html: (i) => [...i.secrets.map((s) => `${pill(s.present ? "OK" : "FAIL")} ${esc(s.key)}`), ...i.env_vars.map((v) => `${pill(v.present ? "OK" : "FAIL")} env ${esc(v.name)}`)].join("<br>") || "—" },
      { label: "Session", html: (i) => i.session.exists ? `${pill("OK")} ${esc(i.session.age_hours)} h old` : '<span class="badge">none</span>' },
      { label: "", html: (i) => `<button class="btn sm" data-signin="${esc(i.name)}"${i.manual_sign_in ? " data-by-hand" : ""}>Sign in</button>` },
    ], d.identities, { empty: "No identities. Add them under Crawl settings › Advanced › Identities." })}
    <p class="muted small">Credential values are never shown: only whether each referenced key is present.</p>`;
  // signing in by hand opens a browser on the server's screen: from another computer it is off and says why (ARC-05)
  serverScreenOnly("manual_sign_in", $$("[data-by-hand]", page), $("[data-ids]", page));
  $$("[data-signin]", page).forEach((b) => b.addEventListener("click", async () => {
    try {
      const res = await api("/api/sign-in", { method: "POST", body: { app, env: ctx.env, identity: b.dataset.signin } });
      toast("Sign-in job queued", "ok");
      location.hash = `${KIND_ROUTE.crawl}/${res.jobs[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  }));
}

// ---------------- agents ----------------

// The model an agent calls: "Claude (sonnet)", "local model (qwen…)", with its escalation.
function backendBadge(agent) {
  const b = agent.backend;
  if (!b) return agent.uses_model ? '<span class="badge">uses a model</span>' : "";
  if (b.use === "claude") return `<span class="badge">Claude (${esc(b.claude_model || "default")})</span>`;
  return `<span class="badge">local model (${esc(b.local_model || "?")})</span>${b.escalate_to === "claude"
    ? `<span class="badge" title="The local model's last try goes to Claude when its earlier tries failed">then Claude (${esc(b.claude_model || "default")}) when it fails</span>` : ""}`;
}

// How a setting reaches its agent, for the Details of Agent configuration (the field itself shows none of it).
const ROUTE_TECH = {
  cli: "an option of the agent's command", env: "a setting of the agent's environment", file: "a value in the agent's file",
  module: "a value the agent reads when it starts",
};

// Technical detail an administrator may want, folded: a summary "Details" and its rows.
const techDetails = (body) => `<details class="more" data-tech><summary class="small">Details</summary><div class="small">${body}</div></details>`;

// An activity's description without the program file it names at its end ("... (supervisor.py)"): the file is
// for the Details of the screen.
const FILE_AT_END = /\s*\(([\w./-]+\.(?:py|json|js|ts))\)\s*$/;
const plainAbout = (text) => String(text || "").replace(FILE_AT_END, "");

// One row per activity of agent/model_config.json: local model or Claude, escalation, and the models.
function routingTable(r, { installed = false, note = "" } = {}) {
  if (!r.file) return `<div class="note warn">The model settings could not be read.${r.error ? techDetails(esc(r.error)) : ""}</div>`;
  const cols = [
    { label: "Activity", html: (a) => `<b>${esc(a.activity)}</b><div class="small muted">${esc(plainAbout(a.about))}</div>` },
    { label: "Uses", html: (a) => `<span class="badge">${a.use === "claude" ? "Claude" : "local model"}</span>` },
    { label: "Then", value: (a) => a.escalate_to === "claude" ? "Claude when the local model fails" : "—" },
    { label: "Local model", html: (a) => a.local_model == null ? "—"
        : `${esc(a.local_model)}${a.note ? `<div class="small muted">${esc(a.note)}</div>` : ""}` },
    { label: "Claude model", value: (a) => a.claude_model || "—" },
  ];
  if (installed) cols.push({ label: "Installed", html: (a) => a.installed == null ? "—" : pill(a.installed ? "OK" : "FAIL") });
  return `${r.warnings.map((w) => `<div class="note warn">${esc(w)}</div>`).join("")}${table(cols, r.activities)}
    <p class="muted small">${r.exists ? "" : "No model settings yet: every activity uses the local model. "}Read only here: an administrator
      changes it in the model settings file on the server, and every job after reads it.</p>
    ${techDetails(`<p style="margin:6px 0">Model settings file: <span class="mono">${esc(r.file)}</span>${r.exists ? "" : " (missing)"}</p>
      ${note ? `<p style="margin:6px 0">${esc(note)}</p>` : ""}
      ${table([{ label: "Activity", value: (a) => a.activity },
        { label: "Program", cls: "mono", value: (a) => (FILE_AT_END.exec(a.about || "") || [])[1] || "—" },
        { label: "Local model from", cls: "mono", value: (a) => a.local_source || "—" }], r.activities)}`)}`;
}

// The technical side of an agent's settings, folded under Details: its file, and how each setting reaches it.
function agentDetails(agent, notApplied) {
  const rows = agent.params.filter((p) => p.route).map((p) => `<tr><td>${esc(p.label || p.key)}</td>
    <td>${esc(p.route === "module" && !p.applied ? "saved, not read by the agent yet" : ROUTE_TECH[p.route] || p.route)}</td>
    <td class="mono">${esc(p.target || "")}</td></tr>`).join("");
  return techDetails(`<p style="margin:6px 0">Agent file: <span class="mono">${esc(agent.file)}</span></p>
    ${notApplied.length ? `<p style="margin:6px 0">Not read yet by: <span class="mono">${esc([...new Set(notApplied.map((p) => (p.target || "").split(":")[0]))].join(", "))}</span>
      (it does not apply the platform's overrides).</p>` : ""}
    ${rows ? `<div class="tw"><table><thead><tr><th>Setting</th><th>Reaches the agent as</th><th>Name</th></tr></thead><tbody>${rows}</tbody></table></div>` : ""}`);
}

export async function agents(page, ctx, rest) {
  const data = await api("/api/agents");
  const list = data.agents;
  const tabsHtml = (on) => `<div class="tabs">${list.map((a) => `<a href="#/admin/agents/${a.id}" class="${a.id === on ? "on" : ""}">${esc(a.name)}</a>`).join("")}
    <a href="#/admin/agents/routing" class="${on === "routing" ? "on" : ""}">Model routing</a></div>`;
  const head = `<h1>Agent configuration</h1><p class="sub">Every setting of every pipeline agent. A change applies when the next job starts.</p>`;
  if (rest === "routing") {
    page.innerHTML = `${head}${tabsHtml("routing")}<div class="card"><h2 style="margin-top:0">Model routing</h2>
      <p class="muted">Which model each agent activity uses: the local model (Ollama) or Claude (through Claude Code, on your Claude plan), and Claude when the local model could not answer.</p>
      ${routingTable(data.routing)}</div>`;
    return;
  }
  const current = list.find((a) => a.id === rest) || list[0];
  const notApplied = current.params.filter((p) => !p.applied);
  page.innerHTML = `${head}${tabsHtml(current.id)}
    <div class="card"><div class="toolbar"><h2 style="margin:0">${esc(current.name)}</h2>${backendBadge(current)}</div>
      <p class="muted">${esc(current.about)}</p>
      ${current.warnings.map((w) => `<div class="note warn">${esc(w)}</div>`).join("")}
      ${notApplied.length ? `<div class="note warn"><b>${notApplied.length} setting${notApplied.length === 1 ? " is" : "s are"} saved but not used yet:</b>
        this agent does not read changes made here yet. Your values are kept and shown.</div>` : ""}
      <p class="small muted">A change applies when the next job starts${current.params.some((p) => p.route === "module" && p.applied && p.affects_cache)
          ? "; a change that alters the model's answers makes the next build ask the model again" : ""}.</p>
      <div data-form></div><div class="form-actions" data-actions></div>
      ${agentDetails(current, notApplied)}</div>`;
  mountAgentForm($("[data-form]", page), $("[data-actions]", page), current, () => agents(page, ctx, current.id));
}

// ---------------- models ----------------

function claudeCard(c) {
  if (!c) return `<div class="card kpi"><div class="l">Claude</div><div class="v">—</div><div class="small muted">Its settings could not be read</div></div>`;
  const billing = c.use_api_key ? (c.api_key_set ? "API key (billed to the key)" : "API key allowed, none set: your Claude plan")
    : `your Claude plan, no API key${c.api_key_set ? " (a key set on the server is not used)" : ""}`;
  return `<div class="card kpi"><div class="l">Claude</div><div class="v">${pill(c.found ? "OK" : "FAIL")} ${esc(c.model || "")}</div>
    <div class="small muted" title="${esc(c.cli || "")}">${c.found ? "Claude Code ready" : "Claude Code is not installed on the server"} · ${esc(billing)}</div></div>`;
}

export async function models(page) {
  page.innerHTML = `<h1>Models</h1><p class="sub">The local Ollama service, Claude, and the models the agents use</p><span class="spin"></span>`;
  const m = await api("/api/models");
  const o = m.ollama;
  page.innerHTML = `<h1>Models</h1><p class="sub">The local Ollama service, Claude, and the models the agents use</p>
    <div class="grid g4">${claudeCard(m.routing.claude)}
      <div class="card kpi"><div class="l">Ollama</div><div class="v">${o.reachable ? pill("OK") : pill("FAIL")}</div><div class="small muted">${esc(o.base)}${o.error ? ` · ${esc(o.error)}` : ""}</div></div>
      <div class="card kpi"><div class="l">Installed models</div><div class="v">${o.installed.length}</div></div>
      <div class="card kpi"><div class="l">Loaded now</div><div class="v">${o.running.length}</div><div class="small muted">${esc(o.running.map((r) => r.name).join(", ") || "none")}</div></div>
    </div>
    <div class="card"><h2>Used by the agents</h2>${routingTable(m.routing, { installed: true, note: m.note })}
      <p class="muted small">The planner's and locator's models are edited in <a href="#/admin/agents/planner">Agent configuration</a>; the triage model in <a href="#/admin/settings">Platform settings</a>.</p></div>
    <div class="card"><h2>Installed</h2>${table([
      { label: "Model", value: (r) => r.name },
      { label: "Family", value: (r) => r.family || "—" },
      { label: "Parameters", value: (r) => r.parameters || "—" },
      { label: "Quantization", value: (r) => r.quantization || "—" },
      { label: "Size", cls: "num", value: (r) => bytes(r.size) },
      { label: "", html: (r) => r.embedding ? '<span class="small muted" title="An embedding model does not generate text">embedding model</span>'
          : `<button class="btn sm" data-probe="${esc(r.name)}">Latency test</button>` },
    ], o.installed, { empty: "Ollama is not reachable or has no models." })}</div>
    <div class="card"><h2>Latency tests</h2><div data-probes>${jobsTable(m.probes)}</div></div>`;
  $$("[data-probe]", page).forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try {
      await api("/api/models/test", { method: "POST", body: { model: b.dataset.probe } });
      toast(`Latency test of ${b.dataset.probe} queued`, "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      setTimeout(() => models(page), 1500);
    } catch (e) { toast(errorText(e), "bad"); b.disabled = false; }
  }));
}

// ---------------- audit ----------------

export async function audit(page) {
  page.innerHTML = `<h1>Audit log</h1><p class="sub">Every change, job and platform event, newest first. A job is one row, from start to finish.</p>
    <div class="card noprint"><div class="toolbar">
      <label>Show<select data-kind><option value="">Everything</option></select></label>
      <label>Project<select data-project><option value="">Every project</option></select></label>
      <label>Person<select data-actor><option value="">Everyone</option></select></label>
      <label>From<input type="date" data-from></label>
      <label>To<input type="date" data-to></label>
      <label>Search<input data-q placeholder="text" size="24"></label>
      <button class="btn" data-go style="align-self:flex-end">Apply</button>
      <a class="btn" data-export href="/api/audit/export" download style="align-self:flex-end">Export (CSV)</a></div>
      <p class="small muted" style="margin:6px 0 0">A project or a person shows the changes and jobs they made; platform events name no person.
        The search looks through every record, not only the newest. The export holds what the filters show.
        <span data-intact></span></p></div>
    <div class="card" data-rows><span class="spin"></span></div>
    <div class="card"><h2>Outcome ledger</h2><div data-ledger><span class="spin"></span></div>
      <p class="muted small">Rows the platform has collected for the <a href="#/build/builds/trend">Build trend</a>.</p></div>`;
  try {
    const [pl, ul] = await Promise.all([api("/api/projects"), api("/api/users?archived=1")]);      // the filter keeps the names of archived people
    $("[data-project]", page).insertAdjacentHTML("beforeend", pl.projects.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join(""));
    $("[data-actor]", page).insertAdjacentHTML("beforeend", ["local", "scheduler", ...ul.users.map((u) => u.name)]
      .map((n) => `<option>${esc(n)}</option>`).join(""));
  } catch (e) { /* the filters stay at "every" */ }
  try {                                   // the groups are the server's: the screen lists what it names
    const groups = (await api("/api/audit?offset=0&limit=1")).groups;
    $("[data-kind]", page).insertAdjacentHTML("beforeend", Object.entries(groups).map(([id, name]) => `<option value="${esc(id)}">${esc(name)}</option>`).join(""));
  } catch (e) { /* only "Everything" */ }
  const projectName = (id) => (($(`[data-project] option[value="${CSS.escape(id || "")}"]`, page) || {}).textContent) || id || "";
  // the filter and the page are kept in the address (Back, a shared link); an unknown value shows as "every"
  const { state: f, save } = urlState({ kind: "", project: "", actor: "", q: "", from: "", to: "", page: "1" });
  const field = { kind: "[data-kind]", project: "[data-project]", actor: "[data-actor]", q: "[data-q]", from: "[data-from]", to: "[data-to]" };
  const SIZE_KEY = "qeip.audit.size";
  // the integrity check of the chain of records (the same check the platform runs for the audit): it reads every
  // record, so it runs when asked, not on every visit
  const intact = $("[data-intact]", page);
  intact.innerHTML = `<button class="btn sm" data-verify>Check the records are intact</button>`;
  $("[data-verify]", intact).addEventListener("click", () => {
    intact.innerHTML = `<span class="spin"></span> Checking every record…`;
    api("/api/audit/verify?full=1").then((v) => {
      intact.innerHTML = v.ok
        ? `<b style="color:var(--ok-text)">Records intact</b> (${esc(v.rows)} checked)`
        : `<b class="bad-text">Records not intact</b>: ${esc(v.why || "a record was changed")}${v.first_bad ? ` (first at record ${esc(v.first_bad)})` : ""}`;
      if (v.waiting) intact.innerHTML += `. <b class="bad-text">${esc(v.waiting)} records wait to be written</b>: the database refuses them`;
    }).catch(() => { intact.textContent = "The record check could not be run."; });
  });
  const dayTime = (v, end) => (v ? String(new Date(`${v}T00:00:00`).getTime() / 1000 + (end ? 86400 : 0)) : "");
  const query = () => {
    const qs = new URLSearchParams();
    for (const k of ["kind", "q", "project", "actor"]) if (f[k]) qs.set(k, f[k]);
    if (f.from) qs.set("since", dayTime(f.from));
    if (f.to) qs.set("until", dayTime(f.to, true));
    return qs;
  };
  const load = async () => {
    Object.entries(field).forEach(([k, sel]) => { f[k] = $(sel, page).value.trim(); });
    save();
    const size = pageSize(SIZE_KEY);
    const offset = Math.max(0, (Number(f.page) || 1) - 1) * size;
    const qs = query();
    $("[data-export]", page).href = `/api/audit/export?${qs}`;
    qs.set("offset", offset);
    qs.set("limit", size);
    const d = await api(`/api/audit?${qs}`);
    const filtered = f.kind || f.q || f.project || f.actor || f.from || f.to;
    const pg = pager({ total: d.total, offset, count: d.rows.length, key: SIZE_KEY,
      draw: (at) => { f.page = String(Math.floor(at / pageSize(SIZE_KEY)) + 1); save(); load(); } });
    $("[data-rows]", page).innerHTML = table([
      { label: "When", cls: "nowrap", html: (r) => r.type === "job" ? `${when(r.ts)}${r.ended_at ? ` &rarr; ${when(r.ended_at)}` : ""}` : when(r.ts) },
      { label: "Type", html: (r) => `<span class="badge">${esc(r.type)}</span>` },
      { label: "What", html: (r) => r.type === "job" ? `<a href="${esc(jobLink(r.action, r.target))}">${esc(r.message || r.target)}</a> ${pill(r.status)}`
          : `${esc(r.action)} <b>${esc(r.target || "")}</b>${r.severity && r.severity !== "info" ? ` ${pill(r.severity === "error" ? "FAIL" : "WARN")}` : ""}` },
      { label: "Detail", html: (r) => r.type === "audit" && (r.before || r.after) ? `<details><summary class="small">changes</summary>${changeTable(r.before, r.after)}</details>`
          : esc(r.message && r.type !== "job" ? r.message : "") },
      { label: "Project", value: (r) => r.type === "event" && !r.project ? "" : projectName(r.project) },
      { label: "By", value: (r) => r.actor || "" },
    ], d.rows, { empty: filtered ? "Nothing recorded matches this filter." : "Nothing recorded yet.", sort: false, columns: "audit" })
      + (pg.html ? `<div class="toolbar small noprint" style="margin-top:6px">${pg.html}</div>` : "");
    pg.wire($("[data-rows]", page));
  };
  Object.entries(field).forEach(([k, sel]) => {
    const el = $(sel, page);
    if (el.tagName === "SELECT" && f[k] && ![...el.options].some((o) => o.value === f[k])) el.insertAdjacentHTML("beforeend", `<option>${esc(f[k])}</option>`);
    el.value = f[k];
  });
  const apply = () => { f.page = "1"; load().catch((e) => toast(errorText(e), "bad")); };
  $("[data-go]", page).addEventListener("click", apply);
  $("[data-q]", page).addEventListener("keydown", (e) => { if (e.key === "Enter") apply(); });
  await load();
  const ledger = await api("/api/ledger");
  $("[data-ledger]", page).innerHTML = table([
    { label: "Record", value: (r) => r[0] }, { label: "Rows", cls: "num", value: (r) => r[1].count },
    { label: "Last written", value: (r) => when(r[1].last) }], Object.entries(ledger));
}

function changeTable(before, after) {
  const keys = [...new Set([...Object.keys(before || {}), ...Object.keys(after || {})])];
  const show = (v) => v == null ? "(default)" : typeof v === "object" ? JSON.stringify(v) : String(v);
  return `<table><tr><th>Key</th><th>Before</th><th>After</th></tr>${keys.map((k) =>
    `<tr><td>${esc(k)}</td><td class="mono small">${esc(show((before || {})[k]).slice(0, 400))}</td><td class="mono small">${esc(show((after || {})[k]).slice(0, 400))}</td></tr>`).join("")}</table>`;
}

// ---------------- settings ----------------

const AREA_LABEL = { logs: "Job logs", page_scans: "Page scan inbox", recordings: "Recording sessions", exports: "Exports",
  backups: "Config backups", recorder_profiles: "Recorder profiles (kept)", database: "Ledger database (kept)" };

function cleanText(r) {
  const parts = Object.entries(r.removed || {}).filter(([, n]) => n).map(([a, n]) => `${n} ${(AREA_LABEL[a] || a).toLowerCase()}`);
  return `${parts.length ? `removed ${parts.join(", ")}` : "nothing to remove"}, ${bytes(r.freed || 0)} freed`;
}

async function storagePanel(box, u) {
  try { u = u || await api("/api/storage"); }
  catch (e) { box.innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; return; }
  const last = u.last;
  box.innerHTML = table([
    { label: "What", value: (a) => AREA_LABEL[a.area] || a.area },
    { label: "Folder", html: (a) => `<span class="small muted">${esc(a.path)}</span>` },
    { label: "Files", cls: "num", value: (a) => (a.files == null ? "—" : a.files) },
    { label: "Size", cls: "num", value: (a) => bytes(a.bytes) },
  ], u.areas) + `<div class="toolbar" style="margin-top:8px"><span class="small muted">Total ${bytes(u.total)}.
      ${last ? `Last clean-up ${esc(ago(last.at))}: ${esc(cleanText(last))}${(last.errors || []).length ? `; <span class="bad-text">${last.errors.length} could not be deleted</span> (tried again next time)` : ""}.` : "Not cleaned yet."}</span>
    <button class="btn sm right" data-clean>Clean up now</button></div>`;
  $("[data-clean]", box).addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    try { const r = await api("/api/storage/clean", { method: "POST", body: {} }); toast(cleanText(r.report), "ok"); storagePanel(box, r); }
    catch (e) { toast(errorText(e), "bad"); ev.target.disabled = false; }
  });
}

// Backups (GAP-20): the database, settings files and pipeline folders in one archive; restore after typing the
// backup's name (a backup of the current state is made first); a project to a file and back.
async function backupsPanel(box, projects) {
  let d;
  try { d = await api("/api/backups"); }
  catch (e) { box.innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; return; }
  box.innerHTML = table([
    { label: "Backup", value: (b) => b.name },
    { label: "Made", html: (b) => `${when(b.created_at)} <span class="small muted">${esc(b.by || "")}${b.reason ? ` · ${esc(b.reason)}` : ""}</span>` },
    { label: "Secrets", html: (b) => (b.secrets ? `<b class="bad-text">included</b>` : `<span class="small muted">left out</span>`) },
    { label: "Size", cls: "num", value: (b) => bytes(b.size) },
    { label: "", html: (b) => `<a class="btn sm" href="/api/backups/${encodeURIComponent(b.name)}/download" download>Download</a> <button class="btn sm" data-restore="${esc(b.name)}">Restore…</button>` },
  ], d.backups, { empty: "No backups yet." }) + `<div class="toolbar" style="margin-top:8px">
      <label class="small"><input type="checkbox" data-secrets> Include secrets files (passwords, tokens)</label>
      <button class="btn sm" data-backup>Back up now</button>
      <label class="btn sm">Upload a backup… <input type="file" accept=".zip" data-upload hidden></label></div>
    <p class="muted small">A daily full backup and a second folder (a share) are set in Settings, group Backups. A backup on this disk is lost with the disk: download one, or set the second folder.</p>
    <h3>What a backup keeps</h3><p class="muted small">Backed up: put in every backup. Rebuildable: a crawl, build or run makes it again, so it is left out. Not kept: never in a backup.</p>` + table([
      { label: "Where", value: (r) => r.path },
      { label: "In a backup", html: (r) => (r["class"] === "backed up" ? "<b>backed up</b>" : `<span class="muted">${esc(r["class"])}</span>`) },
      { label: "What", value: (r) => r.why },
    ], d.scope || [], { empty: "" }) + `
    <h3>A project to a file and back</h3><div class="toolbar">
      <select data-proj aria-label="Project">${projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select>
      <a class="btn sm" data-export href="#">Export</a>
      <label class="btn sm">Import… <input type="file" accept=".zip" data-import hidden></label></div>`;
  const exp = $("[data-export]", box), sel = $("[data-proj]", box);
  const setHref = () => { exp.href = `/api/projects/${encodeURIComponent(sel.value)}/export`; };
  sel.addEventListener("change", setHref); setHref();
  $("[data-backup]", box).addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    try { const r = await api("/api/backups", { method: "POST", body: { secrets: $("[data-secrets]", box).checked } }); toast(r.message, "ok"); backupsPanel(box, projects); }
    catch (e) { toast(errorText(e), "bad"); ev.target.disabled = false; }
  });
  $$("[data-restore]", box).forEach((b) => b.addEventListener("click", () => {
    const name = b.dataset.restore;
    const dlg = dialog(`<h2 style="margin-top:0">Restore a backup</h2>
      <p>This puts back the database, settings files and pipeline folders as they were in <b>${esc(name)}</b>. A backup of the current state is made first. Type the backup's name to confirm.</p>
      <input data-typed style="width:100%" aria-label="Backup name"><div class="toolbar" style="margin-top:10px">
      <button class="btn danger" data-go>Restore</button><button class="btn" data-close>Cancel</button></div>`);
    $("[data-go]", dlg.el).addEventListener("click", async () => {
      try { const r = await api(`/api/backups/${encodeURIComponent(name)}/restore`, { method: "POST", body: { confirm: $("[data-typed]", dlg.el).value.trim() } }); dlg.close(); toast(r.message, "ok"); backupsPanel(box, projects); }
      catch (e) { toast(errorText(e), "bad"); }
    });
  }));
  $("[data-upload]", box).addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    const b64 = await new Promise((ok) => { const fr = new FileReader(); fr.onload = () => ok(String(fr.result).split(",")[1] || ""); fr.readAsDataURL(file); });
    try { const r = await api("/api/backups/upload", { method: "POST", body: { file: b64 } }); toast(r.message, "ok"); backupsPanel(box, projects); }
    catch (e) { toast(errorText(e), "bad"); }
    ev.target.value = "";
  });
  $("[data-import]", box).addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    const b64 = await new Promise((ok) => { const fr = new FileReader(); fr.onload = () => ok(String(fr.result).split(",")[1] || ""); fr.readAsDataURL(file); });
    // an exported file is named project-<id>-<time>.zip: a project of that id here is asked about first
    const clash = projects.find((p) => file.name.startsWith(`project-${p.id}-`));
    const replace = clash ? await confirmDialog(`A project ${clash.name} exists. Replace it with the file (its current folder is kept aside), or import the file as a new project?`, "Replace it", { danger: true, cancelLabel: "Import as new" }) : false;
    try { const r = await api("/api/projects/import", { method: "POST", body: { file: b64, replace } }); toast(r.message, "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
    ev.target.value = "";
  });
}

// An environment's own credentials (GAP-22): the names it holds; a value is typed in and never shown again.
async function envCredentials(app, env) {
  const base = `/api/apps/${encodeURIComponent(app)}/environments/${encodeURIComponent(env)}/credentials`;
  let d;
  try { d = await api(base); } catch (e) { toast(errorText(e), "bad"); return; }
  const box = dialog(`<h2>Credentials of ${esc(env)}</h2>
    <p class="small">Its crawls and sign-ins read these instead of the application's credentials file, by the same names (a dotted name is nested: <code>buyer.email</code>); its runs get each as QE_SECRET_&lt;NAME&gt;. Kept out of git; values are never shown.</p>
    <div data-list>${d.keys.length ? d.keys.map((k) => `<div class="toolbar"><code>${esc(k)}</code><button class="btn sm" data-rm="${esc(k)}">Remove</button></div>`).join("") : `<p class="muted small">None: the application's credentials file is used.</p>`}</div>
    <div class="toolbar"><label>Name<input data-n size="18" autocomplete="off"></label><label>Value<input data-v type="password" size="18" autocomplete="new-password"></label>
      <button class="btn primary" data-set>Save</button><button class="btn" data-close>Close</button></div>`);
  const save = async (values) => {
    try { await api(base, { method: "PUT", body: { values } }); toast("Credentials saved", "ok"); box.close(); envCredentials(app, env); }
    catch (e) { toast(errorText(e), "bad"); }
  };
  $$("[data-rm]", box.el).forEach((b) => b.addEventListener("click", () => save({ [b.dataset.rm]: null })));
  $("[data-set]", box.el).addEventListener("click", () => { const n = $("[data-n]", box.el).value.trim(); if (n) save({ [n]: $("[data-v]", box.el).value }); });
}

// The scenario folder's settings (config.json): the one field list and save of the Scenario Builder edition's
// Folder settings screen (/api/e2e/admin/settings, e2e/folder_admin.py), here under Platform settings.
async function folderSettingsPanel(box) {
  let d;
  try { d = await api("/api/e2e/admin/settings"); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(e.status === 403 ? "Only platform administrators can see and change the scenario folder's settings." : errorText(e))}</div>`; return; }
  box.innerHTML = `<div data-ffs-form></div><div class="form-actions" data-ffs-actions></div>`;
  const fields = d.fields.filter((f) => f.group !== "Sign-in" && f.group !== "Frameworks");
  let refresh = () => {};
  const form = renderForm($("[data-ffs-form]", box), fields, d.values, { allowReset: true, onChange: (dirty) => refresh(dirty) });
  refresh = formActions($("[data-ffs-actions]", box), form, async (changes) => {
    try { await api("/api/e2e/admin/settings", { method: "PUT", body: { changes } }); toast("Folder settings saved", "ok"); folderSettingsPanel(box); }
    catch (e) { if (e.detail) form.showErrors(e.detail); toast(errorText(e), "bad"); }
  });
}

// Request load: how many requests each person makes per minute, against the request limit above it. Every figure
// opens the person-minutes behind it (the highest few); counts only, never a path.
const LOAD_PERIODS = [[1, "Last day"], [7, "Last 7 days"], [30, "Last 30 days"]];

function loadRows(rows) {
  return table([
    { label: "Minute", value: (r) => when(r.minute) },
    { label: "Person", value: (r) => r.person },
    { label: "Own", cls: "num", value: (r) => r.own },
    { label: "Background", cls: "num", value: (r) => r.background },
    { label: "Refused (own)", cls: "num", value: (r) => r.refused_own },
    { label: "Refused (background)", cls: "num", value: (r) => r.refused_background },
  ], rows, { empty: "No minutes.", sort: false });
}

async function requestLoadPanel(box, days = 7) {
  let d;
  try { d = await api(`/api/request-load?days=${days}`); }
  catch (e) { box.innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; return; }
  const f = d.figures, ev = d.evidence || {};
  const figure = (key, label, value, note) => `<details data-figure="${esc(key)}" class="card kpi"><summary><div class="l">${esc(label)}</div>
    <div class="v">${esc(value)}</div>${note ? `<div class="small muted">${esc(note)}</div>` : ""}</summary>${loadRows(ev[key] || [])}${(d.limited || []).includes(key) ? `<div class="small muted">Only the highest ${(ev[key] || []).length} minutes are listed.</div>` : ""}</details>`;
  const limitText = d.limit > 0 ? `limit ${d.limit} a minute, ${d.background_limit} for background refreshes` : "no limit set";
  box.innerHTML = `<div class="toolbar"><select data-period>${LOAD_PERIODS.map(([n, l]) => `<option value="${n}"${n === d.days ? " selected" : ""}>${esc(l)}</option>`).join("")}</select>
      <span class="small muted">Current ${esc(limitText)}.</span></div>
    ${d.not_recorded > 0 ? `<div class="note warn" data-not-recorded>${esc(d.not_recorded)} minutes could not be recorded (the database was not taking writes); the figures below miss them.</div>` : ""}
    <p data-reading><b>${esc(d.reading)}</b>${d.too_little && f ? `<span class="small muted"> (figures below are from under a day of data)</span>` : ""}</p>
    ${f ? `<div class="grid g4">
      ${figure("busiest_own", "Busiest minute: own requests", f.busiest_own)}
      ${figure("busiest_background", "Busiest minute: background refreshes", f.busiest_background)}
      ${figure("p95_own", "95th percentile minute: own", f.p95_own, "minutes in which the person asked")}
      ${figure("p95_background", "95th percentile minute: background", f.p95_background)}
      ${figure("minutes_over_limit", "Minutes over the limit", f.minutes_over_limit == null ? "no limit set" : f.minutes_over_limit, "a person's minute above the limit")}
      ${figure("refused", "Requests refused", f.refused, `${f.refused_own} own, ${f.refused_background} background`)}
    </div>
    <h3 style="margin-top:12px">People with the highest peaks</h3>
    ${table([
      { label: "Person", value: (m) => m.person },
      { label: "Peak own", cls: "num", value: (m) => m.peak_own },
      { label: "Peak background", cls: "num", value: (m) => m.peak_background },
      { label: "Refused", cls: "num", value: (m) => m.refused },
      { label: "Minutes with requests", cls: "num", value: (m) => m.minutes },
    ], d.top_people, { sort: false })}` : ""}`;
  $("[data-period]", box).addEventListener("change", (ev2) => requestLoadPanel(box, Number(ev2.target.value)));
}

export async function settings(page, ctx) {
  const [s, plist] = await Promise.all([api("/api/settings"), api("/api/projects")]);
  const projects = plist.projects.filter((x) => !x.archived);
  page.innerHTML = `<h1>Platform settings</h1><p class="sub">Paths, defaults, retention and schedules</p>
    <div class="card"><div data-form></div><div class="form-actions" data-actions></div></div>
    <div class="card"><h2>Automation Scenario Builder › Folder settings</h2>
      <p class="muted small">The settings of the current project's scenario folder (its config.json): scenario data, run reports and timeouts, the servers API steps may call, database connections. The sign-in rules and framework folders of the Scenario Builder are the platform settings above. Only platform administrators change these; every change is in the audit log.</p>
      <div data-folder-settings><div class="empty">Loading…</div></div></div>
    <div class="card"><h2>Schedules</h2><p class="muted small">Every project's schedules (each project's administrators keep their own under Project settings › Schedules). A schedule starts its job at a time of day, on its days (none ticked: every day), or every few minutes or hours, and when its project's deployment pipeline says a deploy finished (“After deploy”). A run that came due while VALIQE was down runs once when it starts again, or is skipped. A "report" schedule writes the report of its application (Insights › Reports).</p>
      <div data-sched></div></div>
    <div class="card"><h2>Request load</h2><p class="muted small">How many requests each person made in a minute, set against the request limit under Server above, so the limit can be set from real use. Counts only: no page, address or content is kept, and everybody who is not signed in is counted together. The limit and the counts are per portal process (each process counts and limits on its own). Each figure opens the minutes behind it, the highest first.</p>
      <div data-request-load><div class="empty">Loading…</div></div></div>
    <div class="card"><h2>Storage</h2><p class="muted small">What the platform keeps in its data folder. Old items are cleaned when the platform starts and once a day, by the retention settings above.</p>
      <div data-storage><div class="empty">Loading…</div></div></div>
    <div class="card"><h2>Backups</h2><p class="muted small">One archive with the database (always: it holds password hashes and signed-in sessions), the settings files, the pipeline folders and the content people made (test data, test case history, scenarios, step words); things a crawl, build or run makes again are left out, and the list below says what is and is not included; secrets files (passwords, tokens) only if you include them. Treat every backup as sensitive and keep it where only administrators can read it. Kept in the data folder's backups.</p>
      <div data-backups><div class="empty">Loading…</div></div></div>
    <div class="card"><h2>Where things are</h2>${kvlist([["Repository", esc(s.paths.repo)], ["Platform", esc(s.paths.platform)], ["Data (database, logs, backups)", esc(s.paths.data)]])}</div>`;
  storagePanel($("[data-storage]", page));
  requestLoadPanel($("[data-request-load]", page));
  folderSettingsPanel($("[data-folder-settings]", page));
  backupsPanel($("[data-backups]", page), projects);
  let refresh = () => {};
  const form = renderForm($("[data-form]", page), s.fields, s.values, { allowReset: true, onChange: (d) => refresh(d) });
  refresh = formActions($("[data-actions]", page), form, async (changes) => {
    try { await api("/api/settings", { method: "PUT", body: { changes } }); toast("Settings saved", "ok"); settings(page, ctx); }
    catch (e) { if (e.detail) form.showErrors(e.detail); toast(errorText(e), "bad"); }
  });
  scheduleTable($("[data-sched]", page), s, { projects, lists: await liveLists(), save: async (items) => {
    await api("/api/settings", { method: "PUT", body: { schedules: items } });
    settings(page, ctx);
  } });
}
