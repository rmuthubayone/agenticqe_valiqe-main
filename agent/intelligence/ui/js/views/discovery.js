// Application Discovery: recorder (4.3.7) and scan one page (4.3.8).

import { api, esc, pill, ago, when, toast, dialog, confirmDialog, errorText, table, kvlist, fileLink, can, $, $$ } from "../ui.js";
import { jobResult, renderJobDetail, submitJob } from "./jobs.js";
import { serverScreenOnly } from "./atserver.js";
import { refreshLive } from "../live.js";

const SHOT = 'style="width:100%;aspect-ratio:16/10;object-fit:cover;object-position:top;border:1px solid var(--line);border-radius:6px;cursor:zoom-in"';
const scanImg = (path, alt) => path
  ? `<img class="shot" ${SHOT} src="/api/scans/image?path=${encodeURIComponent(path)}&v=2" alt="${esc(alt)}">` : `<div class="noshot">no screenshot</div>`;
const crawlImg = (path, alt) => path
  ? `<img class="shot" ${SHOT} src="/api/image?path=${encodeURIComponent(path)}&v=2" alt="${esc(alt)}">` : `<div class="noshot">no screenshot</div>`;

const DEPTHS = [[0, "this page only"], [1, "this page and its links (1 level)"], [2, "2 levels of links"], [3, "3 levels of links"]];
const depthSelect = (name = "depth") => `<select data-${name}>${DEPTHS.map(([v, l]) => `<option value="${v}">${esc(l)}</option>`).join("")}</select>`;

function jobBack(page, rest, back, label) {
  page.innerHTML = `<p class="noprint"><a href="${back}">← ${esc(label)}</a></p><div data-d></div>`;
  return renderJobDetail($("[data-d]", page), rest.slice(4));
}

/** Asks whether to crawl a page now (after a scan was saved, or from the map). Resolves to the job id or null. */
export function askRecrawl(ctx, url, { item = null, title = "Crawl this page?", text = "" } = {}) {
  return new Promise((resolve) => {
    const d = dialog(`<h2>${esc(title)}</h2><p>${text}</p>
      <p class="small" style="word-break:break-all">${esc(url)}</p>
      <label>What to crawl ${depthSelect()}</label>
      <p class="small muted">Levels of links: each linked page is scanned first; a new page of a new type, or a known page whose controls changed, is crawled fully; a new page like a known type is kept as its scan; an unchanged page is left as it is. Earlier results of every page go to its history.</p>
      <div class="toolbar"><button class="btn primary" data-go>Crawl now</button><button class="btn" data-close>Not now</button></div>`);
    d.el.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => resolve(null)));
    $("[data-go]", d.el).addEventListener("click", async () => {
      const depth = Number($("[data-depth]", d.el).value);
      try {
        const res = item
          ? await api(`/api/scans/${encodeURIComponent(item)}/recrawl`, { method: "POST", body: { depth } })
          : await api("/api/recrawl", { method: "POST", body: { app: ctx.app, env: ctx.env, url, depth } });
        toast("Crawl job queued", "ok");
        document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
        d.close();
        resolve(res.jobs[0]);
      } catch (e) { toast(errorText(e), "bad"); }
    });
  });
}

// ---------------- recorder (4.3.7) ----------------

export async function recorder(page, ctx, rest) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  if (rest && rest.startsWith("job/")) return jobBack(page, rest, "#/disc/recorder", "Recorder");
  if (rest && rest.startsWith("rec/")) return recordingDetail(page, ctx, rest.slice(4));
  page.innerHTML = `<h1>Recorder</h1>
    <p class="sub">${esc(app)} (${esc(ctx.env || "default")}): record a flow in a browser window. The recording becomes a crawler journey (the deep pages to crawl, the flow to drive with data), and every page you open gets a page scan.</p>
    <div class="card noprint"><h2>Record</h2>
      <div class="toolbar">
        <label>Scenario<input data-scenario placeholder="TC010 - Buy boots" size="30" list="rec-tests" autocomplete="off"></label>
        <datalist id="rec-tests"></datalist>
        <label>Description<input data-desc placeholder="what the flow does (names the journey)" size="40"></label>
        <label>Start address<input data-url placeholder="the environment's start URL" size="40"></label>
      </div>
      <div class="small" data-name-note style="margin-top:6px"></div>
      <div class="toolbar" style="margin-top:10px"><button data-perm="disc.record" class="btn primary" data-start>Open recorder window</button><button data-perm="disc.record" class="btn right" data-forget-signin title="Deletes the sign-in and cookies the recorder window kept for ${esc(app)}">Forget saved sign-in</button></div>
      <ul class="small muted">
        <li>A Chromium window opens on the VALIQE server's screen. No automatic sign-in: sign in yourself; the window keeps its cookies for the next recording of ${esc(app)}.</li>
        <li>Clicks, typing, choices, keys, drags and uploads are recorded; passwords and card fields are masked, never saved.</li>
        <li>Finish with <b>Stop and save</b> on the job (or close the window). One window at a time; at most the longest recording set in Platform settings.</li>
      </ul></div>
    <div class="card"><div class="toolbar"><h2 style="margin:0">Recording sessions</h2><button class="btn sm right" data-refresh>Refresh</button></div><div data-jobs style="margin-top:8px"><span class="spin"></span></div></div>
    <div class="card"><h2>Recordings of ${esc(app)}</h2><div data-recs><span class="spin"></span></div></div>`;

  // Names: the application's test cases are offered (picking one fills the description from its objective);
  // a name another recording has is pointed out, so two recordings do not look the same in the list.
  let tests = [], usedNames = new Set();
  api(`/api/tests?app=${encodeURIComponent(app)}`).then((rows) => {
    tests = Array.isArray(rows) ? rows : [];
    $("#rec-tests", page).innerHTML = tests.map((t) => `<option value="${esc(t.name)}">${esc(t.objective || "")}</option>`).join("");
  }).catch(() => { /* no suggestions: names are still typed */ });
  const nameInput = $("[data-scenario]", page), descInput = $("[data-desc]", page);
  function nameNote() {
    const name = nameInput.value.trim();
    const test = tests.find((t) => t.name === name);
    if (test && !descInput.value.trim() && test.objective) descInput.value = test.objective;
    $("[data-name-note]", page).innerHTML = name && usedNames.has(name.toLowerCase())
      ? `<span style="color:var(--warn-text)">Another recording of ${esc(app)} is named ${esc(name)}: a name of its own tells them apart in the list.</span>`
      : (test ? `<span class="muted">The test case ${esc(test.name)}.</span>` : "");
  }
  nameInput.addEventListener("input", nameNote);
  // the window opens on the server's screen: from another computer the button is off and says why (ARC-05)
  serverScreenOnly("record", [$("[data-start]", page)], $("[data-start]", page).closest(".card"));

  $("[data-start]", page).addEventListener("click", async () => {
    const body = { app, env: ctx.env, scenario: $("[data-scenario]", page).value.trim(),
      description: $("[data-desc]", page).value.trim() || undefined, url: $("[data-url]", page).value.trim() || undefined };
    if (!body.scenario) { toast("Name the scenario first", "bad"); return; }
    if (usedNames.has(body.scenario.toLowerCase())
        && !(await confirmDialog(`Another recording is named ${body.scenario}. Record with this name anyway?`, "Record"))) return;
    try {
      const res = await api("/api/record", { method: "POST", body });
      toast("The recorder window is opening…", "ok");
      document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
      location.hash = `#/disc/recorder/job/${res.jobs[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });

  $("[data-forget-signin]", page).addEventListener("click", async () => {
    if (!(await confirmDialog(`Forget the sign-in the recorder window kept for ${app}? The next recording asks you to sign in again.`, "Forget it", { danger: true }))) return;
    try {
      await api("/api/recordings/profile/delete", { method: "POST", body: { app } });
      toast("The saved sign-in is forgotten", "ok");
    } catch (e) { toast(errorText(e), "bad"); }
  });

  async function loadJobs() {
    const jobs = await api(`/api/jobs?kind=record&app=${encodeURIComponent(app)}&limit=50`);
    $("[data-jobs]", page).innerHTML = table([
      { label: "Started", cls: "nowrap", value: (j) => when(j.started_at || j.created_at) },
      { label: "Session", html: (j) => `<a href="#/disc/recorder/job/${esc(j.id)}">${esc(j.title || j.kind)}</a>` },
      { label: "Status", html: (j) => `${pill(j.status)}${j.status === "RUNNING" || j.status === "QUEUED"
        ? ` <button data-perm="disc.record" class="btn sm" data-stop="${esc(j.id)}" title="Saves what was recorded so far and closes the window">Stop and save</button>` : ""}` },
      { label: "Recorded", html: (j) => jobResult(j) },
      // The pages it opened, each scanned: in the scan inbox, this session's only.
      { label: "Page scans", html: (j) => (j.summary || {}).page_scans
        ? (j.summary.page_scans_saved ? `${esc(j.summary.page_scans_saved)} saved as new pages · ` : "")
          + `<a href="#/disc/scan?job=${encodeURIComponent(j.id)}">${esc(j.summary.page_scans - (j.summary.page_scans_saved || 0))} in the scan inbox →</a>`
          + ((j.summary.scans_failed || []).length ? ` <span class="small muted">${esc(j.summary.scans_failed.length)} failed</span>` : "")
        : '<span class="muted">—</span>' },
    ], jobs, { empty: "No recording sessions yet." });
    $$("[data-stop]", page).forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await api(`/api/record/${encodeURIComponent(b.dataset.stop)}/stop`, { method: "POST", body: {} });
        toast("Stopping: the recording is saved when the window closes", "ok");
        setTimeout(loadJobs, 1500);
      } catch (e) { b.disabled = false; toast(errorText(e), "bad"); }
    }));
  }
  async function loadRecordings() {
    const box = $("[data-recs]", page);
    try {
      const d = await api(`/api/recordings?app=${encodeURIComponent(app)}&env=${encodeURIComponent(ctx.env || "default")}`);
      usedNames = new Set(d.recordings.map((r) => String(r.scenario || "").toLowerCase()).filter(Boolean));
      nameNote();
      const byName = Object.fromEntries(d.recordings.filter((r) => r.journey).map((r) => [r.journey.name, r.journey]));
      box.innerHTML = `${table([
        { label: "Recorded", cls: "nowrap", value: (r) => when(r.recorded_at) },
        { label: "Scenario", html: (r) => `<a href="#/disc/recorder/rec/${encodeURIComponent(r.file)}"><b>${esc(r.scenario || r.file)}</b></a><div class="small muted">${esc(r.description || "")}</div>` },
        { label: "Actions", value: (r) => r.actions },
        { label: "Crawler journey", html: (r) => r.journey
          ? `<span class="mono">${esc(r.journey.name)}</span>: ${r.journey.steps} steps, ${r.journey.checkpoints.length} checkpoint(s)${journeyFlags(r.journey)}`
          : r.on_site === false ? `<span class="muted small">none: it starts on ${esc(r.start_host)}, outside ${esc(app)}'s domains</span>`
          : '<span class="muted small">none: it reaches no other page</span>' },
        { label: "Last crawl · last try", html: (r) => r.journey ? `${crawlCell(r.journey)}<br>${tryCell(r.journey.last_try)}` : "—" },
        { label: "", cls: "nowrap", html: (r) => `${r.journey ? `<button data-perm="disc.record" class="btn sm" data-try="${esc(r.journey.name)}">Try</button> <button data-perm="disc.crawl" class="btn sm" data-crawl="${esc(r.journey.name)}">Crawl journey</button> ` : ""}${fileLink(r.path, "file")}` },
      ], d.recordings, { empty: "No recordings yet." })}
      <p class="small muted">${esc(d.note || "")} Folder: ${esc(d.folder || "—")}.</p>`;
      $$("[data-crawl]", box).forEach((b) => b.addEventListener("click", async () => {
        try {
          const ids = await submitJob("crawl", { app, env: ctx.env, mode: "page", page: b.dataset.crawl });
          location.hash = `#/disc/crawl/${ids[0]}`;
        } catch (e) { toast(errorText(e), "bad"); }
      }));
      $$("[data-try]", box).forEach((b) => b.addEventListener("click", () => tryJourney(ctx, byName[b.dataset.try], b)));
    } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
  }
  $("[data-refresh]", page).addEventListener("click", () => { loadJobs(); loadRecordings(); });
  await Promise.all([loadJobs(), loadRecordings()]);
  // told by the live stream when a job moves; every 5 s without it; never while the tab is hidden (FEA-14)
  return refreshLive(loadJobs, 5000);
}

// What to look at before a journey is crawled: fragile steps, secrets not set, nothing new reached.
function journeyFlags(j) {
  const flags = [];
  if (j.fragile_steps) flags.push(`<span class="badge warn" title="Only the element's place on the page names these steps: a layout change breaks them">${esc(j.fragile_steps)} fragile step(s)</span>`);
  if ((j.env_missing || []).length) flags.push(`<span class="badge bad" title="The journey stops before the step that needs it">${esc(j.env_missing.join(", "))} not set</span>`);
  if (j.start_page_only) flags.push('<span class="badge" title="Its checkpoints are all its start page, which the crawl reaches anyway">only its start page</span>');
  if ((j.notes || []).length) flags.push(`<span class="small muted">${esc(j.notes.length)} note(s)</span>`);
  return flags.length ? `<div class="chips" style="margin-top:4px">${flags.join(" ")}</div>` : "";
}

function crawlCell(j) {
  const rows = Object.values(j.last_crawl || {});
  if (!rows.length) return '<span class="small muted">not crawled</span>';
  const ok = rows.filter((r) => r.status === "crawled").length;
  const failed = rows.find((r) => r.status !== "crawled");
  return `<span class="small">${esc(ok)} of ${esc(j.checkpoints.length)} checkpoint(s) crawled</span>${failed && failed.reason ? `<div class="small muted ell" style="max-width:280px" title="${esc(failed.reason)}">${esc(failed.reason)}</div>` : ""}`;
}

function tryCell(t) {
  if (!t) return '<span class="small muted">not tried</span>';
  const head = t.reached ? `${pill("DONE")} every step done` : `${pill("FAILED")} ${t.broke_at_step ? `broke at step ${esc(t.broke_at_step)}` : "stopped"}`;
  return `<span class="small">${head} · ${esc(ago(t.at))}${t.job ? ` · <a href="#/disc/recorder/job/${esc(t.job)}">job</a>` : ""}</span>`;
}

async function tryJourney(ctx, j, button) {
  const warnings = [];
  if ((j.personal_unreplaced || []).length) {
    warnings.push(`It types ${j.personal_unreplaced.map((v) => `<b>${esc(v)}</b>`).join(", ")} as recorded: a try types it on the site.
      Replace it under <b>Values it types</b> on the recording's page (a test value, or \${unique} for a fresh one).`);
  }
  if ((j.env_missing || []).length) {
    warnings.push(`It stops before step ${esc(j.env_missing_step || "?")}: ${j.env_missing.map((n) => `<span class="mono">${esc(n)}</span>`).join(", ")}
      ${j.env_missing.length === 1 ? "is" : "are"} not set in the platform's environment. The steps before it are still tried.`);
  }
  if (warnings.length) {
    const ok = await new Promise((resolve) => {
      const d = dialog(`<h2>Try ${esc(j.name)}?</h2><ul>${warnings.map((w) => `<li style="margin-bottom:6px">${w}</li>`).join("")}</ul>
        <div class="toolbar"><button class="btn primary" data-go>Try anyway</button><button class="btn" data-close>Cancel</button></div>`);
      d.el.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => resolve(false)));
      $("[data-go]", d.el).addEventListener("click", () => { d.close(); resolve(true); });
    });
    if (!ok) return;
  }
  if (button) button.disabled = true;
  try {
    const res = await api("/api/recordings/try", { method: "POST", body: { app: ctx.app, env: ctx.env, journey: j.name } });
    toast("Trying the journey: its steps run in a browser, nothing is crawled", "ok");
    document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
    location.hash = `#/disc/recorder/job/${res.jobs[0]}`;
  } catch (e) { if (button) button.disabled = false; toast(errorText(e), "bad"); }
}

// A recording as a test case: the draft (agent/src/recording_steps.py) to edit, the secrets it never kept,
// what to review; saved as a new test case (never over an existing one), then opened in the editor.
async function makeTestCase(ctx, file, rec) {
  let d;
  try { d = await api(`/api/recordings/${encodeURIComponent(file)}/test-case?app=${encodeURIComponent(ctx.app)}&env=${encodeURIComponent(ctx.env || "default")}`); }
  catch (e) { toast(errorText(e), "bad"); return; }
  const tc = d.test_case;
  const review = d.review.map((r) => `<li>${r.step ? `<b>step ${esc(r.step)}</b>: ` : ""}${esc(r.why)}</li>`).join("");
  const secrets = d.secrets.map((s, i) => `<label class="small" style="display:block">Step ${esc(s.step)}: ${esc(s.field)}
      <input type="password" data-secret="${i}" autocomplete="new-password" placeholder="leave empty to type it later" style="width:100%"></label>`).join("");
  const dlg = dialog(`<h2>Make a test case</h2>
    <p class="small muted">From the recording ${esc(file)}. Its steps, one per line, each starting with its action word; Save makes them a new test case, built like any other.</p>
    <label class="small">Name <input data-name value="${esc(d.taken ? `${d.name}_recorded` : d.name)}" style="width:100%"></label>
    <label class="small">Objective <input data-objective value="${esc(tc.objective)}" style="width:100%"></label>
    <label class="small">Application <select data-app><option value="">none (set it later)</option>${(ctx.apps || []).map((a) => `<option ${a.app === ctx.app && rec.on_site !== false ? "selected" : ""}>${esc(a.app)}</option>`).join("")}</select></label>
    ${rec.on_site === false ? `<p class="small" style="color:var(--warn-text)">It starts on ${esc(d.start_host)}: no application has that domain yet. A build needs one (its crawl or page scans give the locators).</p>` : ""}
    <label class="small">Steps <textarea data-steps rows="14" style="width:100%;font-family:var(--mono, monospace)">${esc(tc.steps.join("\n"))}</textarea></label>
    <label class="small">Expected results <textarea data-expected rows="3" style="width:100%" placeholder="one per line"></textarea></label>
    ${secrets ? `<div class="card" style="margin:8px 0"><b class="small">Secrets the recording never kept</b>${secrets}<p class="small muted">A value given here is written in the step (the test case file keeps it in plain text, as a typed password is).</p></div>` : ""}
    ${review ? `<details open><summary class="small"><b>Check before saving</b> (${d.review.length})</summary><ul class="small">${review}</ul></details>` : ""}
    <div class="toolbar"><button class="btn primary" data-ok>Save the test case</button><button class="btn" data-close>Cancel</button><span class="small" data-state role="status" aria-live="polite"></span></div>`, { wide: true });
  $$("[data-close]", dlg.el).forEach((b) => b.addEventListener("click", () => dlg.close()));
  $("[data-ok]", dlg.el).addEventListener("click", async (e) => {
    const lines = $("[data-steps]", dlg.el).value.split("\n").map((l) => l.trim()).filter(Boolean);
    // A secret's value goes into its step while the step still reads as drafted.
    d.secrets.forEach((s, i) => {
      const v = $(`[data-secret="${i}"]`, dlg.el).value;
      const at = lines.indexOf(tc.steps[s.step - 1]);
      if (v && at >= 0) lines[at] = s.with_value.replace("{value}", v);
    });
    const body = { name: $("[data-name]", dlg.el).value.trim(), objective: $("[data-objective]", dlg.el).value.trim(),
      steps: lines, expected_results: $("[data-expected]", dlg.el).value.split("\n").map((l) => l.trim()).filter(Boolean),
      app: $("[data-app]", dlg.el).value || null };
    e.target.disabled = true;
    try {
      const res = await api("/api/testcases", { method: "POST", body });
      dlg.close();
      toast(`Test case ${res.name || body.name} saved`, "ok");
      location.hash = `#/build/cases/${encodeURIComponent(res.name || body.name)}`;
    } catch (err) { $("[data-state]", dlg.el).textContent = errorText(err); e.target.disabled = false; }
  });
}

async function recordingDetail(page, ctx, file) {
  const app = ctx.app, env = ctx.env || "default";
  page.innerHTML = '<span class="spin"></span>';
  let d;
  try { d = await api(`/api/recordings/${encodeURIComponent(file)}?app=${encodeURIComponent(app)}&env=${encodeURIComponent(env)}`); }
  catch (e) { page.innerHTML = `<p><a href="#/disc/recorder">← Recorder</a></p><div class="note bad">${esc(errorText(e))}</div>`; return; }
  const j = d.journey;
  const head = `<p class="noprint"><a href="#/disc/recorder">← Recorder</a></p>
    <div class="toolbar" style="justify-content:space-between"><h1 style="margin:0">${esc(d.scenario || d.file)}</h1>
      <button data-perm="build.cases" class="btn primary" data-make-test title="Its steps as a test case to review and save: the build turns it into a script">Make a test case</button></div>
    <p class="sub">${esc(d.description || "")}${d.recorded_at ? ` · recorded ${esc(when(d.recorded_at))}` : ""} · ${fileLink(d.path, d.file)}</p>`;
  const wireMake = () => $("[data-make-test]", page).addEventListener("click", () => makeTestCase(ctx, file, d));
  if (!j) {
    page.innerHTML = `${head}<div class="card"><div class="empty">${d.on_site === false
      ? `It starts on ${esc(d.start_host)}, outside ${esc(app)}'s domains: it gives no crawler journey. It can still become a test case.${d.site_app
        ? `<div class="toolbar" style="margin-top:8px;justify-content:center"><button data-perm="disc.record" class="btn" data-move-rec="${esc(d.site_app)}">Move to ${esc(d.site_app)}</button></div><div class="small muted">${esc(d.site_app)} is the application of ${esc(d.start_host)}: the recording and its page scans not saved go there.</div>`
        : `<div class="small muted" style="margin-top:6px">No application has ${esc(d.start_host)} yet: set one up (Administration › Applications), then move the recording there.</div>`}`
      : "This recording gives no journey: nothing in it reaches another page."}</div></div>`;
    wireMake();
    const mv = $("[data-move-rec]", page);
    if (mv) mv.addEventListener("click", async () => {
      mv.disabled = true;
      try {
        const r = await api(`/api/recordings/${encodeURIComponent(file)}/move`, { method: "POST", body: { app, env, to: mv.dataset.moveRec } });
        toast(`Moved to ${r.to} with ${r.scans.length} page scan(s), ${(r.saved || []).length} saved as new pages: switch to ${r.to} to see it`, "ok");
        location.hash = "#/disc/recorder";
      } catch (e) { toast(errorText(e), "bad"); mv.disabled = false; }
    });
    return;
  }
  const t = j.last_try;
  const brokeAt = t && !t.reached ? t.broke_at_step : null;
  const crawled = j.last_crawl || {};
  page.innerHTML = `${head}
    <div class="card"><div class="toolbar" style="justify-content:space-between"><h2 style="margin:0">Journey <span class="mono">${esc(j.name)}</span></h2>
        <span><button data-perm="disc.record" class="btn sm primary" data-try>Try the journey</button> <button data-perm="disc.crawl" class="btn sm" data-crawl>Crawl journey</button></span></div>
      ${journeyFlags(j)}
      <p class="small muted">Try: its steps run in a browser the crawler's way (the start page opened as the crawl does), nothing is crawled; the result says which checkpoints it reached and the step that broke. Crawl journey crawls its checkpoints.</p>
      ${t ? `<div class="note ${t.reached ? "ok" : "warn"}"><b>Last try</b> ${esc(ago(t.at))}: ${t.reached ? `every step done, ${esc((t.checkpoints_reached || []).length)} checkpoint(s) reached` : `${esc(t.error || "stopped")}${t.checkpoints_reached ? ` · reached: ${esc(t.checkpoints_reached.join(", ") || "none")}` : ""}`}${t.job ? ` · <a href="#/disc/recorder/job/${esc(t.job)}">job</a>` : ""}</div>` : ""}
      ${j.start_page_only ? '<div class="note">Every checkpoint of this journey is its start page: the crawl reaches that page anyway, so the journey adds a page only through what its steps leave on it (a filled form, an open dialog).</div>' : ""}
      ${j.notes.length ? `<p class="small" style="margin-bottom:2px"><b>Notes</b> <span class="muted">(their step numbers are the recording's events, not the steps below)</span></p><ul class="small">${j.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}</div>
    ${j.env_vars.length ? `<div class="card"><h2>Secrets it needs</h2>${table([
      { label: "Environment variable", html: (x) => `<span class="mono">${esc(x.name)}</span>` },
      { label: "In the platform's environment", html: (x) => x.set ? `${pill("OK")} set` : `${pill("FAILED")} not set: the journey stops before step ${esc(x.steps[0])}` },
      { label: "Steps", value: (x) => x.steps.join(", ") }], j.env_vars)}
      <p class="small muted">Never read from the recording. Crawls and tries get the platform's environment: set the variable before the platform starts (its value is never shown here).</p></div>` : ""}
    <div class="card"><h2>Values it types</h2><div data-values></div></div>
    <div class="card"><h2>Steps</h2>${table([
      { label: "#", value: (s) => s.n },
      { label: "Step", html: (s) => stepText(s) },
      { label: "", html: (s) => s.kind === "checkpoint" ? checkpointCell(crawled[s.checkpoint], t, s.checkpoint)
        : `${s.fragile ? '<span class="badge warn" title="Only its place on the page names this element: a layout change breaks the step">fragile</span> ' : ""}${s.optional ? '<span class="badge" title="A click on no control: the journey goes on when it is not found">optional</span> ' : ""}${brokeAt === s.n ? '<span class="badge bad">broke here (last try)</span>' : ""}` }],
      j.steps)}</div>`;

  function stepText(s) {
    if (s.kind === "checkpoint") return `<b>checkpoint ${esc(s.checkpoint)}</b>${s.stop ? ' <span class="small muted">(stop: the journey ends here)</span>' : ""}`;
    if (s.kind === "expect") return `<span class="small muted">expect ${esc(JSON.stringify(s.expect))}</span>`;
    const target = s.target ? `<span class="mono small" style="word-break:break-all">${esc(s.target)}</span>` : "";
    const fallback = s.fallbacks.length ? `<details><summary class="small muted">${esc(s.fallbacks.length)} fallback(s)</summary>${s.fallbacks.map((f) => `<div class="mono small" style="word-break:break-all">${esc(f)}</div>`).join("")}</details>` : "";
    const value = s.value != null && s.value !== "" ? ` = <b>${esc(s.value)}</b>` : "";
    return `${esc(s.kind)}${s.key ? ` ${esc(s.key)}` : ""}${s.url ? ` ${esc(s.url)}` : ""} ${target}${value}${s.frame ? ` <span class="small muted">in frame ${esc(s.frame)}</span>` : ""}${fallback}`;
  }
  function checkpointCell(row, t, cp) {
    const bits = [];
    if (row) bits.push(row.status === "crawled" ? `${pill("DONE")} crawled` : `${pill("FAILED")} <span class="small">${esc(row.reason || row.status)}</span>`);
    else bits.push('<span class="small muted">not crawled</span>');
    if (t && t.checkpoints_reached) bits.push(t.checkpoints_reached.includes(cp) ? '<span class="small">reached in the last try</span>' : '<span class="small muted">not reached in the last try</span>');
    return bits.join("<br>");
  }

  // Values it types: the ones that look like a person's are pointed out; each can be replaced (journey_values).
  const canEdit = can("disc.config");
  function renderValues() {
    const box = $("[data-values]", page);
    if (!j.values.length) { box.innerHTML = '<p class="small muted">It types no value.</p>'; return; }
    box.innerHTML = `${table([
      { label: "Typed in the recording", html: (v) => `<b>${esc(v.value)}</b>${v.looks_like ? ` <span class="badge warn" title="A crawl of the journey types it at every run">looks like ${esc(v.looks_like === "email" ? "an email address" : "a phone number")}</span>` : ""}` },
      { label: "Steps", value: (v) => v.steps.join(", ") },
      { label: "The journey types", html: (v) => canEdit
        ? `<input data-replace="${esc(v.value)}" value="${esc(v.replaced_by || "")}" placeholder="the recorded value" style="width:100%">`
        : (v.replaced_by ? esc(v.replaced_by) : '<span class="muted">the recorded value</span>') }], j.values)}
      ${canEdit ? `<div class="toolbar" style="margin-top:8px"><button class="btn primary" data-save-values disabled>Save</button><button class="btn" data-cancel-values disabled>Cancel</button><span class="small muted" data-values-state></span></div>` : ""}
      <p class="small muted">A replacement goes to the crawl config's "journey_values" (every journey and recording that types the value). <span class="mono">\${unique}</span> is new each time the steps run (a sign-up with a fresh address: <span class="mono">qa+\${unique}@example.com</span>), <span class="mono">\${run}</span> the crawl's start time. Empty: the recorded value.</p>`;
    if (!canEdit) return;
    const inputs = $$("[data-replace]", box), save = $("[data-save-values]", box), cancel = $("[data-cancel-values]", box), state = $("[data-values-state]", box);
    const changed = () => inputs.filter((i) => i.value.trim() !== (j.values.find((v) => v.value === i.dataset.replace).replaced_by || ""));
    const refresh = () => { const n = changed().length; save.disabled = cancel.disabled = !n; state.textContent = n ? `${n} unsaved change(s)` : ""; };
    inputs.forEach((i) => i.addEventListener("input", refresh));
    cancel.addEventListener("click", renderValues);
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        const form = await api(`/api/apps/${encodeURIComponent(app)}/config`);
        const map = { ...(form.values.journey_values || {}) };
        changed().forEach((i) => { const v = i.value.trim(); if (v) map[i.dataset.replace] = v; else delete map[i.dataset.replace]; });
        await api(`/api/apps/${encodeURIComponent(app)}/config`, { method: "PUT", body: { changes: { journey_values: Object.keys(map).length ? map : null } } });
        toast("Journey values saved", "ok");
        recordingDetail(page, ctx, file);
      } catch (e) { toast(errorText(e), "bad"); refresh(); }
    });
  }
  renderValues();
  wireMake();
  $("[data-try]", page).addEventListener("click", (e) => tryJourney(ctx, j, e.target));
  $("[data-crawl]", page).addEventListener("click", async () => {
    try {
      const ids = await submitJob("crawl", { app, env: ctx.env, mode: "page", page: j.name });
      location.hash = `#/disc/crawl/${ids[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// ---------------- scan one page (4.3.8) ----------------

// A save just made: shown once on the inbox it returns to (per tab, sessionStorage).
const SAVED_KEY = "qeip.scanSaved";
function rememberSaved(i, saved) {
  try { sessionStorage.setItem(SAVED_KEY, JSON.stringify({ title: i.title || i.url, ...saved })); } catch (e) { /* storage off: the toast says it */ }
}
function takeSaved() {
  try { const v = JSON.parse(sessionStorage.getItem(SAVED_KEY) || "null"); sessionStorage.removeItem(SAVED_KEY); return v; } catch (e) { return null; }
}

function compareCell(i) {
  const m = i.match || {};
  if (i.status !== "pending") {
    if (!i.saved) return "—";
    if (i.saved.removed) return `<span class="small muted">saved as ${esc(i.saved.folder)}; ${esc(i.saved.removed)}: not moved</span>`;
    if (i.saved_gone) return `<span class="small muted" title="Saved into ${esc(i.saved.source || "")}; that page is no longer in it">saved as ${esc(i.saved.folder)}, in a crawl output since cleared or replaced</span>`;
    return `saved as <a href="#/disc/map/${encodeURIComponent(i.saved.folder)}">${esc(i.saved.folder)}</a>`;
  }
  if (i.on_site === false) return `${pill("WARN")} another site (${esc(i.host)})${i.site_app ? `: <b>${esc(i.site_app)}</b>'s` : ": no application's"}`;
  if (m.redirected_to) return `${pill("WARN")} ended on another address`;
  if (m.kind === "known") return `<a href="#/disc/map/${encodeURIComponent(m.folder)}">${esc(m.folder)}</a> ${pill(m.verdict === "same" ? "SAME" : m.verdict === "controls changed" ? "CHANGED" : "CONTENT")}`;
  if (m.kind === "new") return `new page${m.like_type ? `, like <span class="mono">${esc(m.like_type)}</span>` : ", a new type"}`;
  return `<span class="muted small">${esc(m.note || m.error || m.kind || "—")}</span>`;
}

export async function scans(page, ctx, rest) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  if (rest && rest.startsWith("job/")) return jobBack(page, rest, "#/disc/scan", "Scan one page");
  if (rest) return scanDetail(page, ctx, rest);
  let status = new URLSearchParams(location.hash.split("?")[1] || "").get("job") ? "" : "pending";
  const saved = takeSaved();
  const job = new URLSearchParams(location.hash.split("?")[1] || "").get("job");
  page.innerHTML = `<h1>Scan one page</h1>
    ${saved ? `<div class="note ok"><b>Saved</b> ${esc(when(saved.at))}: ${esc(saved.title)} is now ${saved.mode === "add_state" || saved.mode === "replace_state" ? `state ${esc(saved.state)} of` : saved.new_page ? "a new page" : "the results of"} <a href="#/disc/map/${encodeURIComponent(saved.folder)}">${esc(saved.folder)}</a>.${saved.mode === "add_state" || saved.mode === "replace_state" ? " Its other states are kept." : saved.new_page ? "" : " Its earlier results are in the page's history."}${(saved.tests || []).length ? ` Tests to rebuild: ${saved.tests.map(esc).join(", ")}.` : ""}</div>` : ""}
    <p class="sub">${esc(app)}: when one page changed, capture it from Chrome instead of crawling the site again. Compare the scan with the crawl, then save it (the page's earlier results go to its history) and crawl it for its transitions if you want.</p>
    <div class="card noprint"><div class="toolbar"><h2 style="margin:0">A page open in Chrome</h2>
      <button data-perm="disc.record" class="btn right" data-open-browser>Open Chrome</button><span class="small muted" title="The list follows Chrome every few seconds">updated by itself</span></div>
      <p class="small muted">For a page no address reaches by itself: a checkout step, a page after a search, a form half filled, a dialog open. Open Chrome here, go to the page as a user would (sign in, add to bag, fill a step), then scan its tab. The tab is scanned as it is: nothing is opened, clicked or closed in it.</p>
      <div data-tabs><span class="spin"></span></div></div>
    <div data-rebuild></div><div data-gone></div>
    ${job ? `<div class="note">The page scans of one recording session (<a href="#/disc/recorder/job/${esc(job)}">its job</a>). <a href="#/disc/scan">Show the whole inbox</a></div>` : ""}
    <div class="card"><div class="toolbar"><h2 style="margin:0">Scan inbox</h2>
      <label class="right">Show<select data-status><option value="pending">waiting for a decision</option><option value="">all</option><option value="saved">saved</option><option value="discarded">discarded</option><option value="failed">failed</option><option value="scanning">scanning</option></select></label>
      <button data-perm="disc.record" class="btn sm" data-clear-failed title="Removes the failed and cancelled scans of this application">Clear failed</button>
      <button class="btn sm" data-refresh>Refresh</button></div><div data-list style="margin-top:8px"><span class="spin"></span></div></div>`;

  // The tab list follows Chrome (every few seconds; redrawn only when something changed, so a note being
  // typed stays): each tab with its note and what its last scan said.
  const notes = {};
  let tabsKey = "";
  async function loadTabs() {
    const box = $("[data-tabs]", page);
    let d, inbox;
    try {
      [d, inbox] = await Promise.all([api("/api/scan-browser"), api(`/api/scans?app=${encodeURIComponent(app)}&light=1`)]);
    } catch (e) { tabsKey = ""; box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    const waiting = new Set(inbox.items.filter((i) => i.status === "pending" || i.status === "scanning").map((i) => i.url));
    const last = {};                      // tab id -> its newest scan (the inbox is newest first)
    inbox.items.forEach((i) => { if (i.tab && !(i.tab in last)) last[i.tab] = i; });
    const key = JSON.stringify([d.open, d.tabs, [...waiting], Object.entries(last).map(([t, i]) => [t, i.status, i.error])]);
    if (key === tabsKey) return;
    tabsKey = key;
    $$("[data-note]", box).forEach((i) => { notes[i.dataset.note] = i.value; });
    if (!d.open) {
      box.innerHTML = `<div class="empty">No scan browser is open (port ${esc(d.port)}). <b>Open Chrome</b> starts one, with an empty tab and a profile of its own for ${esc(app)}: sign-ins made there are kept for next time. Your everyday Chrome cannot be read: Chrome allows it only for a browser started this way.</div>`;
      return;
    }
    const said = (t) => {
      const l = last[t.id];
      if (l && l.status === "failed" && /does not answer/i.test(l.error || "")) {
        return `<div class="small" style="color:var(--warn-text)">The last scan of this tab got no answer from it: reload it in Chrome (F5), then scan again.</div>`;
      }
      if (l && l.status === "failed") return `<div class="small" style="color:var(--warn-text)" title="${esc(l.error || "")}">The last scan of this tab failed: ${esc((l.error || "").slice(0, 160))}</div>`;
      if (waiting.has(t.url)) return '<div class="small muted">A scan of this address is waiting in the inbox below.</div>';
      return "";
    };
    box.innerHTML = table([
      { label: "Tab", html: (t) => `<b>${esc(t.title || "(no title)")}</b><div class="small muted ell" title="${esc(t.url)}">${esc(t.url)}</div>${said(t)}` },
      { label: "Note (optional)", html: (t) => `<input data-note="${esc(t.id)}" value="${esc(notes[t.id] || "")}" maxlength="200" placeholder="what it is: shipping step, address filled" style="width:100%;min-width:220px">` },
      { label: "", cls: "nowrap", html: (t) => `<button data-perm="disc.record" class="btn sm primary" data-scan-tab="${esc(t.id)}">Scan this tab</button>` },
    ], d.tabs, { empty: "No web page is open in the scan browser: open one there, it shows here in a few seconds." });
    box.querySelectorAll("[data-scan-tab]").forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      const note = ($(`[data-note="${CSS.escape(b.dataset.scanTab)}"]`, box) || {}).value || "";
      try {
        const res = await api("/api/scans", { method: "POST", body: { app, env: ctx.env, tab: b.dataset.scanTab, note: note.trim() || undefined } });
        delete notes[b.dataset.scanTab];
        toast("Tab scan queued", "ok");
        document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
        location.hash = `#/disc/scan/job/${res.jobs[0]}`;
      } catch (e) { b.disabled = false; toast(errorText(e), "bad"); loadTabs(); }
    }));
  }
  // Chrome opens on the server's screen: from another computer the button is off and says why (ARC-05)
  serverScreenOnly("scan_browser", [$("[data-open-browser]", page)], $("[data-open-browser]", page).closest(".card"));
  $("[data-open-browser]", page).addEventListener("click", async (e) => {
    e.target.disabled = true;
    try {
      const r = await api("/api/scan-browser/open", { method: "POST", body: { app, env: ctx.env } });
      toast(r.started ? "Chrome is opening with an empty tab: go to the page there, its tab shows here" : "A new empty tab is open in the scan browser", "ok");
      setTimeout(loadTabs, r.started ? 2500 : 0);
    } catch (err) { toast(errorText(err), "bad"); } finally { e.target.disabled = false; }
  });
  loadTabs();
  const tabTimer = setInterval(() => { if (!document.hidden) loadTabs(); }, 4000);

  // Saved scans whose crawl was replaced since (a new crawl into another folder): moved into the current one.
  let goneKey = "";
  async function loadGone() {
    const box = $("[data-gone]", page);
    let all;
    try { all = await api(`/api/scans?app=${encodeURIComponent(app)}&status=saved`); } catch (e) { return; }   // not light: it checks the saved pages
    const gone = all.items.filter((i) => i.saved_gone && !i.saved.removed);
    const key = gone.map((i) => i.id).join(",");
    if (key === goneKey) return;
    goneKey = key;
    box.innerHTML = gone.length ? `<div class="note"><div class="toolbar" style="margin:0"><span><b>${gone.length} saved capture${gone.length === 1 ? " is" : "s are"} not on the Application map:</b>
      the crawl they were saved into was replaced. Move them into the current crawl: each one becomes a state of the page the crawl has for its address, or a new page.</span>
      <button data-perm="disc.record" class="btn sm right" data-move-saved>Move them…</button></div></div>` : "";
    const b = $("[data-move-saved]", box);
    if (b) b.addEventListener("click", () => moveSaved(b));
  }
  async function moveSaved(b, oldFolder) {
    b.disabled = true;
    try {
      const body = { app, dry: true, ...(oldFolder ? { old_folder: oldFolder } : {}) };
      const plan = await api("/api/scans/move-saved", { method: "POST", body });
      const verb = (m) => (m.action === "new page" ? "a new page" : m.action === "with its page" ? `with its page (${m.folder})` : `a state of ${m.folder}`);
      const dlg = dialog(`<h2>Move ${plan.moved.length} saved capture${plan.moved.length === 1 ? "" : "s"} into ${esc(plan.source)}</h2>
        ${plan.moved.length ? table([
          { label: "Capture", html: (m) => `<span class="small ell" title="${esc(m.url)}" style="display:block;max-width:420px">${esc(m.url)}</span>` },
          { label: "Becomes", value: verb },
        ], plan.moved) : '<div class="empty">Nothing can be moved.</div>'}
        ${plan.skipped.length ? `<div class="note bad" style="margin-top:8px"><b>${plan.skipped.length} cannot be moved:</b> ${plan.skipped.map((s) => esc(s.why)).filter((v, i, a) => a.indexOf(v) === i).join("; ")}.</div>` : ""}
        ${plan.needs_old_folder ? `<label style="margin-top:8px;display:block">Where that crawl output is now (a backup folder, relative to the repository)
          <input data-old-folder style="width:100%" placeholder="agent/input/crawl_backups/2026-10-25/shop" value="${esc(oldFolder || "")}"></label>
          <button class="btn sm" data-retry style="margin-top:6px">Look there</button>` : ""}
        <p class="small muted">The current crawl keeps all its results; a page gets the captures as states (its earlier version goes to its history). Tests on their routes are flagged for a rebuild.</p>
        <div class="toolbar"><button class="btn primary" data-go ${plan.moved.length ? "" : "disabled"}>Move ${plan.moved.length}</button><button class="btn" data-close>Cancel</button></div>`, { wide: true });
      const retry = $("[data-retry]", dlg.el);
      if (retry) retry.addEventListener("click", () => { const v = $("[data-old-folder]", dlg.el).value.trim(); dlg.close(); moveSaved(b, v); });
      $("[data-go]", dlg.el).addEventListener("click", async (e) => {
        e.target.disabled = true;
        try {
          const r = await api("/api/scans/move-saved", { method: "POST", body: { ...body, dry: false } });
          dlg.close();
          toast(`${r.moved.length} capture(s) moved into ${r.source}`, "ok");
          goneKey = "";
          load(); loadGone();
        } catch (err) { e.target.disabled = false; toast(errorText(err), "bad"); }
      });
    } catch (e) { toast(errorText(e), "bad"); } finally { b.disabled = false; }
  }

  async function load() {
    loadGone();
    const d = await api(`/api/scans?app=${encodeURIComponent(app)}${status ? `&status=${status}` : ""}${job ? `&job=${encodeURIComponent(job)}` : ""}`);
    const flagged = Object.entries(d.rebuild || {});
    $("[data-rebuild]", page).innerHTML = flagged.length ? `<div class="note">Tests to rebuild: their route passes through a page saved or re-crawled since their last build.
      ${flagged.map(([t, pages]) => `<a href="#/build/builds">${esc(t)}</a> (${pages.map((x) => esc(x.page)).join(", ")})`).join(" · ")}</div>` : "";
    $("[data-list]", page).innerHTML = table([
      { label: "Scanned", cls: "nowrap", value: (i) => when(i.created_at) },
      { label: "From", value: (i) => i.origin === "recording" ? `recording ${i.recording || ""}` : i.origin === "tab" ? "Chrome tab" : "scan" },
      { label: "Page", html: (i) => `<div style="max-width:340px">${i.status === "scanning" ? `<b>${esc(i.title || "")}</b>` : `<a href="#/disc/scan/${encodeURIComponent(i.id)}"><b>${esc(i.title || i.url)}</b></a>`}<div class="small muted ell" title="${esc(i.url)}">${esc(i.url)}</div>${i.note ? `<div class="small">Note: <b>${esc(i.note)}</b></div>` : ""}${i.status === "failed" && i.error ? `<div class="small" style="color:var(--warn-text)">${esc(i.error.slice(0, 200))}</div>` : ""}${i.status === "scanning" ? "" : `<div class="toolbar" style="margin-top:4px;gap:6px"><a class="btn sm" href="#/disc/scan/${encodeURIComponent(i.id)}">Open</a>${i.status === "pending" ? `<button data-perm="disc.record" class="btn sm danger" data-discard-item="${esc(i.id)}" data-title="${esc(i.title || i.url)}">Discard</button>` : ""}</div>`}</div>` },
      { label: "Compared with the crawl", html: compareCell },
      { label: "Tests on its route", value: (i) => ((i.match || {}).tests || []).length || "—" },
      { label: "Status", html: (i) => pill(i.status) },
    ], d.items, { empty: status === "pending" ? "Nothing waiting: capture a tab from Chrome, or record a flow." : "No scans." });
    $$("[data-discard-item]", page).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog(`Discard the scan of ${b.dataset.title}? The crawl is not changed.`, "Discard",
        { danger: true, cancelLabel: "Keep it" }))) return;
      b.disabled = true;
      try {
        await api(`/api/scans/${encodeURIComponent(b.dataset.discardItem)}/discard`, { method: "POST", body: {} });
        toast("Discarded", "ok");
        load();
      } catch (e) { b.disabled = false; toast(errorText(e), "bad"); }
    }));
  }
  $("[data-status]", page).value = status;
  $("[data-status]", page).addEventListener("change", (e) => { status = e.target.value; load(); });
  $("[data-refresh]", page).addEventListener("click", load);
  $("[data-clear-failed]", page).addEventListener("click", async (e) => {
    if (!(await confirmDialog(`Remove the failed and cancelled scans of ${app} from the inbox? Nothing in the crawl changes.`, "Clear failed", { danger: true }))) return;
    e.target.disabled = true;
    try {
      const r = await api("/api/scans/clear-failed", { method: "POST", body: { app } });
      toast(`${r.removed} failed scan(s) removed`, "ok");
      tabsKey = "";
      load(); loadTabs();
    } catch (err) { toast(errorText(err), "bad"); } finally { e.target.disabled = false; }
  });
  await load();
  // the inbox's scans are jobs: told by the live stream when one moves; every 6 s without it (FEA-14). The tabs open
  // in the scan browser are not the portal's: still asked for every few seconds.
  const stopLive = refreshLive(load, 6000);
  return () => { stopLive(); clearInterval(tabTimer); };
}

async function scanDetail(page, ctx, id) {
  let i;
  try { i = await api(`/api/scans/${encodeURIComponent(id)}`); }
  catch (e) {
    if (e.status !== 404) throw e;
    page.innerHTML = `<h1>Page scan</h1><div class="card"><div class="empty">This scan is no longer kept: decided scans are deleted after the days set in Administration › Settings › Retention.
      <a href="#/scan">Back to the inbox</a></div></div>`;
    return;
  }
  const m = i.match || {};
  const known = m.kind === "known";
  const tab = i.origin === "tab";
  const states = (known && m.states) || [];
  const stateLabel = (s) => `State ${s.n}${s.title ? ` · ${s.title}` : ""}${s.origin ? ` (${s.origin} scan)` : s.reached_by == null ? "" : " (crawled)"}${s.same ? " = this scan" : ""}`;
  // Offered first: the state this scan is (scanned again), else the last one.
  const pick = states.find((s) => s.same) || states[states.length - 1] || {};
  const diffList = (k) => {
    const x = (m.diff || {})[k];
    if (!x || !x.count) return "none";
    const first = x.names.slice(0, 10).map(esc).join(", ");
    const more = x.names.slice(10);
    return `${x.count}<div class="small">${first}${more.length ? `<details><summary>${x.count - 10} more</summary>${more.map(esc).join(", ")}${x.count > x.names.length ? ", …" : ""}</details>` : ""}</div>`;
  };
  page.innerHTML = `<p class="noprint"><a href="#/disc/scan">← Scan one page</a></p>
    <h1>${esc(i.title || i.url)}</h1><p class="sub" style="word-break:break-all">${esc(i.url)} · ${pill(i.status)} · scanned ${esc(ago(i.created_at))}${i.origin === "recording" ? ` from recording ${esc(i.recording || "")}` : i.origin === "tab" ? " from a Chrome tab (as it was: its address alone may not reach this state)" : ""}${i.note ? `<br>Note: <b>${esc(i.note)}</b> <span class="muted">(kept on the state when saved)</span>` : ""}</p>
    ${i.saved ? `<div class="note ok"><b>Saved</b> ${esc(when(i.saved.at))}: this scan is now ${i.saved.mode === "add_state" || i.saved.mode === "replace_state" ? `state ${esc(i.saved.state)} of` : i.saved.new_page ? "a new page" : "the results of"} <a href="#/disc/map/${encodeURIComponent(i.saved.folder)}">${esc(i.saved.folder)}</a> in ${esc(i.saved.source)}.${i.saved.mode === "add_state" || i.saved.mode === "replace_state" ? " Its other states are kept." : i.saved.new_page ? "" : " The page's earlier results are in its history (Application map › the page › History)."}${(i.saved.tests || []).length ? ` Tests to rebuild: ${i.saved.tests.map(esc).join(", ")}.` : ""}</div>` : ""}
    ${i.error ? `<div class="note bad">${esc(i.error)}</div>` : ""}
    ${m.redirected_to ? `<div class="note bad">The scan ended on another address: <span style="word-break:break-all">${esc(m.redirected_to)}</span>. The page sent the browser elsewhere (a redirect, or a popup's control that navigates), so this scan shows another page and cannot be saved for this address. Discard it, or scan the address it ended on.</div>` : ""}
    <div class="card">${kvlist([
      ["Compared with", esc(m.source || "—")],
      known ? ["Page", `<a href="#/disc/map/${encodeURIComponent(m.folder)}">${esc(m.folder)}</a> (${esc(m.page_type || "no type")})`] : ["Page", m.kind === "new" ? `a new page: it would be saved as <span class="mono">${esc(m.folder)}</span>` : esc(m.note || m.kind || "—")],
      known ? ["Result", `${pill(m.verdict === "same" ? "SAME" : m.verdict === "controls changed" ? "CHANGED" : "CONTENT")} ${esc(m.verdict)}${m.same_state ? " (same state id)" : ""}`] : null,
      known ? ["Kinds of controls", `${m.kinds_added.length ? `added: <span class="mono">${m.kinds_added.map(esc).join(", ")}</span><br>` : ""}${m.kinds_removed.length ? `removed: <span class="mono">${m.kinds_removed.map(esc).join(", ")}</span><br>` : ""}similarity ${esc(m.similarity)} (same page type from ${esc(m.type_threshold)})`] : null,
      known && m.diff ? ["Elements added", diffList("added")] : null,
      known && m.diff ? ["Elements removed", diffList("removed")] : null,
      known && m.diff ? ["Elements changed", diffList("changed")] : null,
      known ? ["Now in the crawl", `${esc(m.current.states)} states, ${esc(m.current.transitions)} transitions${m.current.scan_only ? " (scan only)" : ""} · ${esc(m.history)} earlier version(s) in its history`] : null,
      m.kind === "new" ? ["Looks like", m.closest_type ? `<span class="mono">${esc(m.closest_type)}</span>${m.closest_name ? ` (${esc(m.closest_name)})` : ""}: similarity ${esc(m.similarity)}${m.like_type ? "" : ` (below ${esc(m.type_threshold)}: a new page type)`}` : "no page type yet"] : null,
      ["Tests on its route", (m.tests || []).length ? m.tests.map((t) => `<a href="#/exec/results/${encodeURIComponent(t)}">${esc(t)}</a>`).join(", ") + '<div class="small muted">flagged "needs rebuild" when the scan is saved</div>' : "none"],
      i.saved ? ["Saved", `${esc(when(i.saved.at))} as <a href="#/disc/map/${encodeURIComponent(i.saved.folder)}">${esc(i.saved.folder)}</a> in ${esc(i.saved.source)}`] : null,
    ])}
    ${i.on_site === false && (i.status === "pending" || i.status === "failed") ? `<div class="note warn" style="margin-top:10px"><b>Another site.</b> ${esc(i.host)} is not on ${esc(i.app)}'s domains: saved here, a page of another application would join ${esc(i.app)}'s map, so it is not saved here.
      ${i.site_app ? `<div class="toolbar" style="margin-top:6px"><button data-perm="disc.record" class="btn primary" data-move="${esc(i.site_app)}">Move to ${esc(i.site_app)}</button><button data-perm="disc.record" class="btn danger" data-discard>Discard</button></div>` : `<div class="small">No application has this domain: set up its application (Administration › Applications), or add the domain to ${esc(i.app)} if it is part of it. Or discard it.</div><div class="toolbar" style="margin-top:6px"><button data-perm="disc.record" class="btn danger" data-discard>Discard</button></div>`}</div>` : ""}
    ${i.status === "pending" && i.on_site !== false ? `<div class="toolbar noprint" style="margin-top:10px">
      ${known ? `<button data-perm="disc.record" class="btn primary" data-save data-mode="add_state" ${m.redirected_to ? "disabled" : ""}>Add as a state of this page</button>` : ""}
      ${known && states.length ? `<span style="display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap"><select data-state aria-label="State to replace">${states.map((s) => `<option value="${esc(s.n)}" ${s.n === pick.n ? "selected" : ""}>${esc(stateLabel(s))}</option>`).join("")}</select>
        <button data-perm="disc.record" class="btn" data-save data-mode="replace_state" ${m.redirected_to ? "disabled" : ""}>Replace this state</button></span>` : ""}
      <button data-perm="disc.record" class="btn ${known ? "" : "primary"}" data-save data-mode="replace" ${m.redirected_to ? "disabled" : ""}>${known ? "Replace the page's results" : "Save as a new page"}</button>
      ${tab ? "" : `<button data-perm="disc.crawl" class="btn" data-crawl>${known ? "Crawl the page again instead" : "Crawl it for its transitions instead"}</button>`}
      <button data-perm="disc.record" class="btn danger" data-discard>Discard</button></div>
      <div data-saving></div>
      <p class="small muted">${known ? "<b>Add as a state</b>: the page keeps its states and transitions and gets this scan as one more state (a popup open in one, closed in the other). <b>Replace this state</b>: the chosen state gets this scan; it keeps its number and its transitions, the page's other states are kept. <b>Replace the page's results</b>: this scan becomes the page's only results; the crawled results move to its history, used for failure analysis only, never to find locators." : "Saving adds the page with this scan only; crawl it to learn its states and transitions."}${tab ? " A crawl starts from the page's address, which alone does not reach the state this tab was in (a checkout step needs a bag and the steps before it): to scan it again, go back to the page in Chrome and scan its tab." : ""}</p>` : ""}</div>
    <div class="grid g2">
      ${known ? `<div class="card"><h2>In the crawl now${states.length > 1 ? `: <span data-state-title>${esc(stateLabel(pick))}</span>` : ""}</h2><div data-state-shot>${crawlImg(states.length ? pick.screenshot : m.current.screenshot, "current")}</div></div>` : ""}
      <div class="card"><h2>This scan</h2>${scanImg(i.screenshot, "scan")}<div class="small muted">${esc(i.controls ?? "?")} kinds of controls</div></div>
    </div>`;
  const reload = () => scanDetail(page, ctx, id);
  const move = $("[data-move]", page);
  if (move) move.addEventListener("click", async () => {
    move.disabled = true;
    try {
      await api(`/api/scans/${encodeURIComponent(id)}/move`, { method: "POST", body: { app: move.dataset.move } });
      toast(`Moved to ${move.dataset.move}: switch to that application to save it`, "ok");
      location.hash = "#/disc/scan";
    } catch (e) { toast(errorText(e), "bad"); move.disabled = false; }
  });
  $$("[data-save]", page).forEach((save) => save.addEventListener("click", async () => {
    const mode = save.dataset.mode;
    const chosen = mode === "replace_state" ? Number($("[data-state]", page).value) : null;
    const buttons = $$("[data-save], [data-crawl], [data-discard]", page);
    const label = save.innerHTML;
    buttons.forEach((b) => { b.disabled = true; });
    save.innerHTML = '<span class="spin"></span> Saving…';
    $("[data-saving]", page).innerHTML = `<div class="note"><span class="spin"></span> Saving: ${mode === "add_state" ? "a copy of the page's results goes to its history, then this scan is added as one more state" : mode === "replace_state" ? `a copy of the page's results goes to its history, then this scan replaces state ${chosen}` : `${known ? "the page's current results move to its history, then " : ""}this scan is written into the crawl`}. On a synced folder (OneDrive) this can take a minute: keep this page open.</div>`;
    try {
      const r = await api(`/api/scans/${encodeURIComponent(id)}/save`, { method: "POST", body: chosen ? { mode, state: chosen } : { mode } });
      toast(`Saved: ${r.saved.folder}`, "ok");
      rememberSaved(i, r.saved);
      // A tab's address does not reach its state: nothing to crawl from it.
      const job = tab || mode !== "replace" ? null : await askRecrawl(ctx, i.url, known
        ? { title: "Re-crawl from this page?", text: "The page now has this scan only. Crawl it again to capture its states and transitions." }
        : { title: "Crawl the new page?", text: "Crawl it to find its states and transitions." });
      location.hash = job ? `#/disc/crawl/${job}` : "#/disc/scan";      // back to the inbox, the saved note on top
    } catch (e) {
      buttons.forEach((b) => { b.disabled = false; });
      save.innerHTML = label;
      $("[data-saving]", page).innerHTML = `<div class="note bad">Not saved: ${esc(errorText(e))}</div>`;
      toast(errorText(e), "bad");
    }
  }));
  const picker = $("[data-state]", page);
  if (picker) picker.addEventListener("change", () => {
    const s = states.find((x) => String(x.n) === picker.value) || {};
    const title = $("[data-state-title]", page);
    if (title) title.textContent = stateLabel(s);
    $("[data-state-shot]", page).innerHTML = crawlImg(s.screenshot, `state ${s.n}`);
  });
  const crawl = $("[data-crawl]", page);
  if (crawl) crawl.addEventListener("click", async () => {
    const job = await askRecrawl(ctx, i.url, { item: id, title: known ? "Crawl the page again" : "Crawl the new page",
      text: "The crawl replaces this scan (its earlier results go to its history)." });
    if (job) location.hash = `#/disc/crawl/${job}`;
  });
  // Discard asks first, as it does in the inbox (the page may show two Discard buttons: another site, pending)
  $$("[data-discard]", page).forEach((discard) => discard.addEventListener("click", async () => {
    if (!(await confirmDialog(`Discard the scan of ${i.title || i.url}? The crawl is not changed.`, "Discard",
      { danger: true, cancelLabel: "Keep it" }))) return;
    try { await api(`/api/scans/${encodeURIComponent(id)}/discard`, { method: "POST", body: {} }); toast("Discarded", "ok"); reload(); }
    catch (e) { toast(errorText(e), "bad"); }
  }));
  $$("img.shot", page).forEach((im) => im.addEventListener("click", () => dialog(`<img style="width:100%" src="${im.src}" alt=""><div class="toolbar"><button class="btn" data-close>Close</button></div>`, { wide: true })));
}

// ---------------- page history and actions on the application map ----------------

export async function pageActions(box, ctx, d, folder) {
  box.innerHTML = `<div class="toolbar noprint">
      <button data-perm="disc.record" class="btn" data-rescan>Rescan this page</button>
      <button data-perm="disc.crawl" class="btn" data-recrawl>Re-crawl…</button></div>
    <div data-history style="margin-top:10px"><span class="spin"></span></div>`;
  $("[data-rescan]", box).addEventListener("click", async () => {
    try {
      const res = await api("/api/scans", { method: "POST", body: { app: ctx.app, env: ctx.env, url: d.entry_url } });
      toast("Scan queued: compare it in the scan inbox", "ok");
      location.hash = `#/disc/scan/job/${res.jobs[0]}`;
    } catch (e) { toast(errorText(e), "bad"); }
  });
  $("[data-recrawl]", box).addEventListener("click", async () => {
    const job = await askRecrawl(ctx, d.entry_url, { title: "Re-crawl this page", text: "Its current results go to its history first." });
    if (job) location.hash = `#/disc/crawl/${job}`;
  });
  try {
    const h = await api(`/api/appmap/${encodeURIComponent(ctx.app)}/page/${encodeURIComponent(folder)}/history?source=${encodeURIComponent(d.source.id)}`);
    $("[data-history]", box).innerHTML = `<h3>History</h3>${table([
      { label: "Replaced", cls: "nowrap", value: (v) => v.archived_at ? when(Date.parse(v.archived_at) / 1000) : v.version },
      { label: "Why", html: (v) => `${esc(v.reason || "—")}${v.scan_id ? ` · <a href="#/disc/scan/${encodeURIComponent(v.scan_id)}">the ${v.scan_source === "tab" ? "tab " : ""}scan</a>` : ""}` },
      { label: "States", value: (v) => `${v.states ?? "?"}${v.scan_only ? " (scan only)" : ""}` },
      { label: "Recorded transitions", value: (v) => v.transitions ?? "—" },
      { label: "Page type", value: (v) => v.type_name || v.page_type || "—" },
      { label: "", html: (v) => `${v.screenshot ? `<a href="/api/scans/image?path=${encodeURIComponent(v.screenshot)}&v=2" target="_blank" rel="noopener">screenshot</a> · ` : ""}${fileLink(v.report, "report")}` },
    ], h.versions, { empty: "No earlier versions: the page was not rescanned or re-crawled." })}
    <p class="small muted">${esc(h.note)} The last ${esc(h.keep)} versions are kept.</p>`;
  } catch (e) { $("[data-history]", box).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
}
