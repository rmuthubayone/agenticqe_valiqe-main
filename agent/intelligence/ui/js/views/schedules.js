// Schedules (GAP-19): the table both Platform settings (every project's) and a project's Schedules tab (its own)
// show. A schedule starts its job at a time of day (on its days: none, every day), or every N minutes / hours,
// and/or when the project's deployment pipeline calls its webhook; a run missed while VALIQE was down runs once
// on start-up, or is skipped.

import { api, esc, toast, errorText, confirmDialog, zoneNote, $, $$ } from "../ui.js";
import { liveLists, envChoices } from "../forms.js";

const KINDS = ["crawl", "build", "run", "report", "scenarios"];

// box: where the table goes; s: {schedules, days}; projects: [{id, name}] (null: one project's own, no column);
// lists: the live lists (forms.liveLists) the application and its environment are chosen from (one source); save(items): saves the list (throws on a refusal).
export function scheduleTable(box, s, { projects = null, lists = null, save }) {
  const apps = (lists && lists.apps) || [];
  // the environment: chosen from the application's (else every application's) when the lists are known, else typed
  const envControl = (app, env) => {
    const known = lists && lists.environments && Object.keys(lists.environments).length ? envChoices(lists, app) : null;
    if (!known) return `<input data-s="env" value="${esc(env || "")}" size="7" placeholder="default" aria-label="Environment">`;
    const odd = env && !known.includes(env) ? `<option selected>${esc(env)}</option>` : "";
    return `<select data-s="env" aria-label="Environment"><option value="">default</option>${odd}${known.map((e) => `<option ${e === env ? "selected" : ""}>${esc(e)}</option>`).join("")}</select>`;
  };
  const repeat = (x) => x.every ? "every" : (x.time || !x.on_deploy) ? "time" : "deploy";
  const row = (x) => `<tr>
    <td><input data-s="name" value="${esc(x.name || "")}" size="12" aria-label="Name"></td>
    <td><select data-s="kind" aria-label="Job">${KINDS.map((k) => `<option ${k === x.kind ? "selected" : ""}>${k}</option>`).join("")}</select>
      <div data-scen><input data-s="scenarios" value="${esc((x.scenarios || []).join(", "))}" size="16" placeholder="Scenario, scenario…" aria-label="Scenarios to run" title="The scenarios across frameworks to run, by name">
        <label class="small" title="Scenarios marked independent run side by side, this many at a time">Side by side <input data-s="parallel" type="number" min="1" max="4" value="${esc(x.parallel || 1)}" style="width:3.5em"></label></div></td>
    ${projects ? `<td><select data-s="project" aria-label="Project" title="The job runs in this project: its applications, settings and main framework"><option value=""></option>${projects.map((pr) => `<option value="${esc(pr.id)}" ${pr.id === x.project ? "selected" : ""}>${esc(pr.name)}</option>`).join("")}</select></td>` : ""}
    <td><select data-s="app" aria-label="Application"><option value=""></option>${apps.map((a) => `<option ${a === x.app ? "selected" : ""}>${esc(a)}</option>`).join("")}</select></td>
    <td data-envcell>${envControl(x.app, x.env)}</td>
    <td><select data-s="repeat" aria-label="When">
        <option value="time" ${repeat(x) === "time" ? "selected" : ""}>At a time</option>
        <option value="every" ${repeat(x) === "every" ? "selected" : ""}>Every</option>
        <option value="deploy" ${repeat(x) === "deploy" ? "selected" : ""}>Only after a deploy</option></select>
      <input data-s="time" value="${esc(x.time || "02:00")}" size="5" aria-label="Time (HH:MM), ${esc(zoneNote())}" title="${esc(zoneNote())}">
      <input data-s="every" type="number" min="1" max="1440" value="${esc(x.every || 60)}" style="width:5em" aria-label="Every">
      <select data-s="unit" aria-label="Unit">${["minutes", "hours"].map((u) => `<option ${u === (x.unit || "minutes") ? "selected" : ""}>${u}</option>`).join("")}</select></td>
    <td>${s.days.map((d) => `<label class="check small" style="display:inline-flex;gap:2px;margin-right:4px"><input type="checkbox" data-day="${d}" ${(x.days || []).includes(d) ? "checked" : ""}>${d}</label>`).join("")}</td>
    <td><select data-s="missed" aria-label="A run missed while VALIQE was down" title="A run that came due while VALIQE was down">
      <option value="run_once" ${x.missed !== "skip" ? "selected" : ""}>Run once on start-up</option>
      <option value="skip" ${x.missed === "skip" ? "selected" : ""}>Skip it</option></select></td>
    <td><label class="switch" title="The project's deployment pipeline starts it (its webhook)"><input type="checkbox" data-s="on_deploy" ${x.on_deploy ? "checked" : ""} aria-label="After deploy"><span></span></label></td>
    <td><label class="switch"><input type="checkbox" data-s="enabled" ${x.enabled ? "checked" : ""} aria-label="On"><span></span></label></td>
    <td class="small muted">${esc(x.last_fired || "never")}</td><td><button class="btn sm" data-del aria-label="Remove">✕</button></td></tr>`;
  box.innerHTML = `<p class="small" data-zone-note>Times are ${esc(zoneNote())}: the clock of the machine VALIQE runs on.</p><div class="tw"><table><thead><tr><th>Name</th><th>Job</th>${projects ? "<th>Project</th>" : ""}<th>Application</th><th>Env</th><th>When <span class="small muted" data-zone>(${esc(zoneNote())})</span></th><th>Days</th><th>Missed run</th><th>After deploy</th><th>On</th><th>Last run <span class="small muted">(${esc(zoneNote())})</span></th><th></th></tr></thead>
    <tbody data-rows>${s.schedules.map(row).join("")}</tbody></table></div>
    <div class="toolbar" style="margin-top:8px"><button class="btn sm" data-add>+ Add schedule</button><button class="btn primary right" data-save-s>Save schedules</button></div>`;
  const bind = () => {
    $$("[data-del]", box).forEach((b) => { b.onclick = () => b.closest("tr").remove(); });
    $$("[data-rows] tr", box).forEach((tr) => {
      const sync = () => {
        const how = $('[data-s="repeat"]', tr).value;
        $('[data-s="time"]', tr).hidden = how !== "time";
        $('[data-s="every"]', tr).hidden = $('[data-s="unit"]', tr).hidden = how !== "every";
        if (how === "deploy") $('[data-s="on_deploy"]', tr).checked = true;
      };
      $('[data-s="repeat"]', tr).onchange = sync;
      $('[data-s="app"]', tr).onchange = () => {      // the environments follow the application chosen
        $("[data-envcell]", tr).innerHTML = envControl($('[data-s="app"]', tr).value, $('[data-s="env"]', tr).value);
      };
      const kind = () => { $("[data-scen]", tr).hidden = $('[data-s="kind"]', tr).value !== "scenarios"; };
      $('[data-s="kind"]', tr).onchange = kind;
      kind();
      sync();
    });
  };
  bind();
  $("[data-add]", box).addEventListener("click", () => { $("[data-rows]", box).insertAdjacentHTML("beforeend", row({ kind: "run", enabled: true })); bind(); });
  $("[data-save-s]", box).addEventListener("click", async () => {
    const items = $$("[data-rows] tr", box).map((tr) => {
      const g = (k) => $(`[data-s="${k}"]`, tr);
      const how = g("repeat").value;
      const item = { name: g("name").value.trim(), kind: g("kind").value,
        days: $$("[data-day]", tr).filter((c) => c.checked).map((c) => c.dataset.day), enabled: g("enabled").checked,
        missed: g("missed").value, on_deploy: g("on_deploy").checked || how === "deploy", params: {} };
      if (how === "time") item.time = g("time").value.trim();
      if (how === "every") { item.every = Number(g("every").value); item.unit = g("unit").value; }
      if (projects && g("project").value) item.project = g("project").value;
      if (g("app").value) item.app = g("app").value;
      if (g("env").value.trim()) item.env = g("env").value.trim();
      if (item.kind === "scenarios") {
        item.scenarios = g("scenarios").value.split(",").map((n) => n.trim()).filter(Boolean);
        item.parallel = Math.min(4, Math.max(1, Number(g("parallel").value) || 1));
      }
      const old = s.schedules.find((o) => o.name === item.name && (!projects || (o.project || "") === (item.project || "")));
      if (old) item.params = old.params || {};
      return item;
    });
    try { await save(items); toast("Schedules saved", "ok"); }
    catch (e) { toast(errorText(e), "bad"); }
  });
}

// A project's Schedules tab: its schedules and its deploy webhook token (shown once when made).
export async function projectSchedules(box, pid, fresh = "") {
  const lists = await liveLists(pid);
  const base = `/api/projects/${encodeURIComponent(pid)}/schedules`;
  let s;
  try { s = await api(base); }
  catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  box.innerHTML = `<h2>Schedules</h2>
    <p class="small">A schedule starts its job in this project at a time of day (on its days; none ticked: every day), or every few minutes or hours,
      and when the project's deployment pipeline says a deploy finished (“After deploy”). A run that came due while VALIQE was down runs once when it starts again, or is skipped.</p>
    <div data-table></div>
    <h3 style="margin-top:24px">After a deploy</h3>
    <p class="small">The deployment pipeline calls <code>${esc(location.origin)}${esc(s.deploy_hook.path)}</code> with POST and the token as a bearer token
      (“Authorization: Bearer …”). It starts the schedules with “After deploy” ticked; a body <code>{"schedule": "name"}</code> starts that one only.</p>
    ${fresh ? `<div class="note ok">The new token (copy it now: it is not shown again):<pre class="small" style="user-select:all">${esc(fresh)}</pre></div>` : ""}
    <div class="toolbar"><span class="small muted">${s.deploy_hook.token ? "A token is set." : "No token yet."}</span>
      <button class="btn" data-token>${s.deploy_hook.token ? "Make a new token" : "Make a token"}</button>
      ${s.deploy_hook.token ? `<button class="btn" data-untoken>Remove the token</button>` : ""}</div>`;
  scheduleTable($("[data-table]", box), s, { lists, save: async (items) => {
    await api(base, { method: "PUT", body: { schedules: items } });
    projectSchedules(box, pid);
  } });
  $("[data-token]", box).addEventListener("click", async () => {
    if (s.deploy_hook.token && !(await confirmDialog("Make a new token? The old one stops working.", "Make"))) return;
    try { const r = await api(`${base}/deploy-token`, { method: "POST", body: {} }); projectSchedules(box, pid, r.new_token); }
    catch (e) { toast(errorText(e), "bad"); }
  });
  const un = $("[data-untoken]", box);
  if (un) un.addEventListener("click", async () => {
    if (!(await confirmDialog("Remove the token? Deploys no longer start schedules.", "Remove", { danger: true }))) return;
    try { await api(`${base}/deploy-token/remove`, { method: "POST", body: {} }); projectSchedules(box, pid); }
    catch (e) { toast(errorText(e), "bad"); }
  });
}
