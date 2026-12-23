// Application Discovery: crawl health findings (4.3.5) and the crawl configuration, edited by section (4.3.6).

import { api, esc, ago, when, table, toast, errorText, confirmDialog, storage, fileLink, urlState, pageOffset, pageNumber,
  can, hashQuery, $, $$ } from "../ui.js";
import { listBlock } from "../list.js";
import { renderJobDetail } from "./jobs.js";
import { whenAnyJobMoves } from "../live.js";
import { renderForm } from "../forms.js";
import { health as locatorHealth } from "./elements.js";

const SEV_LABEL = { error: "Error", warn: "Warning", info: "Info" };
const enc = encodeURIComponent;

// ---------------- crawl health and locators (4.3.5, 4.4.4) ----------------

// One screen, two tabs (NEW-155): the crawl's findings, and the Locators tab (the built tests' locators with their
// health and the self-healing fixes together). A job of a health check opens as before (health/job/<id>); the
// address health/locators[/<locator>] or ?tab=locators opens the Locators tab, so old links to it still work.
export async function crawlHealth(page, ctx, rest) {
  if (rest && rest.startsWith("job/")) return health(page, ctx, rest);
  const first = rest === "locators" || (rest || "").startsWith("locators/") || hashQuery().get("tab") === "locators" ? "locators" : "findings";
  page.innerHTML = `<h1>Crawl health and locators</h1>
    <div class="tabs"><a data-tab="findings" class="${first === "findings" ? "on" : ""}">Crawl findings</a><a data-tab="locators" class="${first === "locators" ? "on" : ""}">Locators</a></div>
    <div data-pane="findings" ${first === "findings" ? "" : "hidden"}></div><div data-pane="locators" ${first === "locators" ? "" : "hidden"}></div>`;
  const draw = { findings: () => health($('[data-pane="findings"]', page), ctx, null),
    locators: () => locatorHealth($('[data-pane="locators"]', page), ctx, rest && rest.startsWith("locators/") ? rest.slice("locators/".length) : null) };
  const stops = {};
  const started = new Set();
  async function open(tab) {
    $$("[data-pane]", page).forEach((p) => { p.hidden = p.dataset.pane !== tab; });
    $$(".tabs a[data-tab]", page).forEach((x) => x.classList.toggle("on", x.dataset.tab === tab));
    if (started.has(tab)) return;
    started.add(tab);
    stops[tab] = await draw[tab]();
  }
  $$(".tabs a[data-tab]", page).forEach((a) => a.addEventListener("click", () => open(a.dataset.tab)));
  await open(first);
  return () => Object.values(stops).forEach((stop) => typeof stop === "function" && stop());
}

// ---------------- crawl health findings (4.3.5) ----------------

export async function health(page, ctx, rest) {
  if (rest && rest.startsWith("job/")) {
    page.innerHTML = `<p class="noprint"><a href="#/disc/health">← Crawl health findings</a></p><div data-d></div>`;
    return renderJobDetail($("[data-d]", page), rest.slice(4));
  }
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  // the filter, the search, "known" and the page are kept in the address (Back, a shared link); the filter also for
  // the next visit
  const ROWS = "qeip.health.rows";
  const { state: f, save } = urlState({ severity: "", source: "", kind: "", q: "", known: "", page: "1" }, "qeip.health",
    { remember: ["severity", "source", "kind"] });
  let d = null, check = null, timer = null, offset = pageOffset(f, ROWS);
  let waitMove = () => {};
  const open = new Set();
  page.innerHTML = `<h2>Crawl health findings</h2><p class="sub">${esc(app)}</p><span class="spin"></span>`;

  async function load() {
    // a hidden tab asks nothing: it looks again each second, and refreshes once it shows (ARC-25)
    waitMove();
    if (document.hidden) { clearTimeout(timer); timer = setTimeout(load, 1000); return; }
    try { d = await api(`/api/crawl-health/${enc(app)}${check ? `?check=${enc(check)}` : ""}`); }
    catch (e) { page.innerHTML = `<h2>Crawl health findings</h2><div class="note bad">${esc(errorText(e))}</div>`; return; }
    render();
    clearTimeout(timer);
    const running = d.checks.some((c) => c.status === "RUNNING" || c.status === "QUEUED");
    // the live stream tells when a check or the crawl moves; without it, asked again in a few seconds (FEA-14)
    if (d.crawl.state === "preparing" || running) waitMove = whenAnyJobMoves(load, running ? 5000 : 4000);
    else if (d.crawl.running) waitMove = whenAnyJobMoves(load, 60000);        // a crawl running: its findings grow
  }

  function shown() {
    const q = f.q.trim().toLowerCase();
    return d.findings.filter((x) => (f.known === "1" || !x.known) && (!f.severity || x.severity === f.severity) && (!f.source || x.source === f.source)
      && (!f.kind || x.kind === f.kind)
      && (!q || x.title.toLowerCase().includes(q) || x.pages.some((p) => `${p.page} ${p.url} ${p.page_type}`.toLowerCase().includes(q))));
  }

  function render() {
    const c = d.check;
    const running = d.checks.find((x) => x.status === "RUNNING" || x.status === "QUEUED");
    const n = (sev) => d.findings.filter((x) => x.severity === sev && !x.known).length;
    const fresh = d.findings.filter((x) => x.new && !x.known).length;
    const crawlRun = d.crawl.running ? `<a href="#/disc/crawl/${esc(d.crawl.running)}">running</a>` : "";
    page.innerHTML = `<h2>Crawl health findings</h2>
      <p class="sub">${esc(app)}: problems on the application's pages, from its crawl and from health checks</p>
      <div class="grid g4">
        <div class="kpi"><div class="l">Errors</div><div class="v" style="color:${n("error") ? "var(--bad)" : "inherit"}">${n("error")}</div>
          <div class="small muted">${fresh ? `${fresh} new since the previous ${d.check ? "crawl or check" : "crawl"}` : d.crawl.compared_with || (d.gone || []).length ? "nothing new" : ""}</div></div>
        <div class="kpi"><div class="l">Warnings</div><div class="v">${n("warn")}</div>
          <div class="small muted">${d.known ? `${d.known} known, left out` : ""}</div></div>
        <div class="kpi"><div class="l">Crawl</div><div class="v" style="font-size:15px">${crawlRun ? crawlRun : d.crawl.source ? esc(ago(d.crawl.at)) : "none"}</div>
          <div class="small muted" style="word-break:break-all">${crawlRun ? "findings so far; more as it goes" : esc(d.crawl.source || "no crawl of this application yet")}</div></div>
        <div class="kpi"><div class="l">Health check</div><div class="v" style="font-size:15px">${c ? esc(ago(c.ended_at || c.at)) : "not run"}</div>
          <div class="small muted">${c ? `${c.pages} of ${c.planned} page(s)${c.job ? ` · <a href="#/disc/health/job/${esc(c.job)}">job</a>` : ""}` : "console errors, HTTP errors and slow pages need one"}</div></div></div>
      ${d.crawl.state === "preparing" ? `<div class="note">Reading the crawl for broken links and the pages that link to them (about a minute for a large crawl)…</div>` : ""}
      ${c && c.older_than_crawl ? `<div class="note warn">This health check (${esc(when(c.at))}) was made before the last crawl ended: the pages may have changed since. Run a new check.</div>` : ""}
      <div class="card noprint"><h2>Health check</h2>
        <p class="small muted" style="margin-top:0">Opens crawled pages in a headless browser, one after the other, and records console errors, page errors,
          requests answered 4xx / 5xx, failed requests and the load time, a few browsers at once (Settings › Crawl health). With "Open pages as the crawl does"
          (Settings) the start page is opened first the crawler's way (popups closed, the crawl config's pre_actions such as a ship-to country) and every page starts from there.
          Pages reached only through a journey or a flow are opened the crawler's way when \"Also pages reached through steps\" is ticked; those whose steps type an email,
          a password or a card number (a sign-up, an order) are left out unless asked.
          ${d.candidates} page(s) can be opened by their address; a page slower than ${esc(d.slow_load_s)} s is listed as slow (Settings › Crawl health).</p>
        ${running ? `<div class="note">A health check is ${running.status === "QUEUED" ? "queued" : "running"}: <a href="#/disc/health/job/${esc(running.job)}">follow it</a>. Findings refresh when it ends.</div>` : `
        <div class="toolbar"><label class="small">Pages <input type="number" min="1" max="20000" data-limit style="width:90px"></label>
          <label class="small" title="At most this many pages of each page type (empty: no limit per type)">Per type <input type="number" min="1" max="1000" data-per-type style="width:70px" placeholder="all"></label>
          <label class="small">Page type <select data-type><option value="">All (one of each type first)</option></select></label>
          <label class="check small" title="Journey checkpoints and flows: reached with the crawler's own steps (slower)"><input type="checkbox" data-reached> Also pages reached through steps</label>
          <label class="check small" data-with-data-box hidden title="Steps that type an email, a password or a card number make an account or an order on the site at every check"><input type="checkbox" data-with-data> including steps that create data</label>
          <span class="small muted" data-plan></span><span data-plan-warn></span>
          <button data-perm="disc.crawl" class="btn primary" data-run ${d.candidates ? "" : "disabled"}>Run a health check</button></div>`}
        ${d.checks.length ? `<div class="toolbar" style="margin-top:8px"><label class="small">Showing the check of <select data-check>${d.checks.map((x) =>
          `<option value="${esc(x.id)}" ${c && c.id === x.id ? "selected" : ""}>${esc(when(x.at))} · ${x.pages}/${x.planned} pages${x.status && x.status !== "DONE" ? ` · ${x.status.toLowerCase()}` : ""}</option>`).join("")}</select></label></div>` : ""}</div>
      <div class="card"><div class="toolbar">
        <label class="small">Severity <select data-f="severity"><option value="">All</option><option value="error">Errors</option><option value="warn">Warnings</option><option value="info">Info</option></select></label>
        <label class="small">From <select data-f="source"><option value="">Crawl and check</option><option value="crawl">Crawl</option><option value="check">Health check</option></select></label>
        <label class="small">Kind <select data-f="kind"><option value="">All</option>${d.counts.map((k) => `<option value="${esc(k.kind)}">${esc(k.label)} (${k.error + k.warn + k.info})</option>`).join("")}</select></label>
        <input type="search" data-q placeholder="Search message, page, address…" aria-label="Search" style="flex:1 1 220px" value="${esc(f.q)}">
        ${d.known ? `<label class="check small" title="Findings marked as known (accepted, such as a third-party script's noise)"><input type="checkbox" data-known ${f.known === "1" ? "checked" : ""}> known (${d.known})</label>` : ""}
        <span class="small muted" data-count></span><span data-pager></span></div>
        <div data-list style="margin-top:8px"></div></div>
      <p class="small muted">Crawl: pages that answered 4xx (broken links, with the crawled pages linking to them) or 5xx, empty pages, pages whose scripts froze,
        and pages the crawl could not reach (info: usually a journey or a click on the way). Health check: the same problem on many pages is one finding with its pages.
        Third-party requests and scripts (hosts outside the allowed domains) are warnings, never errors; HTTP 429 (the site throttling) is info.
        <b>New</b>: not in the previous crawl or check. <b>Mark known</b> leaves a finding out of the counts and the list (it keeps its id from crawl to crawl).</p>
      ${(d.gone || []).length ? `<details class="card"><summary><h2 style="display:inline">Gone since the previous crawl or check (${(d.gone || []).length})</h2></summary>
        <div class="feed">${(d.gone || []).map((x) => `<div class="item"><span class="sev ${esc(x.severity)}"></span><div style="flex:1;min-width:0">
          <span style="text-decoration:line-through" class="muted">${esc(x.title)}</span>
          <div><span class="badge">${esc(x.label)}</span> <span class="badge">${x.source === "crawl" ? "crawl" : "health check"}</span></div></div></div>`).join("")}</div></details>` : ""}`;
    for (const k of ["severity", "source", "kind"]) {
      const sel = $(`[data-f="${k}"]`, page);
      if (![...sel.options].some((o) => o.value === f[k])) f[k] = "";          // an old link's kind
      sel.value = f[k];
    }
    $$("select[data-f]", page).forEach((s) => s.addEventListener("change", () => { f[s.dataset.f] = s.value; list(0); }));
    $("[data-q]", page).addEventListener("input", (e) => { f.q = e.target.value; list(0); });
    const knownBox = $("[data-known]", page);
    if (knownBox) knownBox.addEventListener("change", () => { f.known = knownBox.checked ? "1" : ""; list(0); });
    const sel = $("[data-check]", page);
    if (sel) sel.addEventListener("change", () => { check = sel.value; load(); });
    if (!running && $("[data-run]", page)) checkForm();
    findingsList();
  }

  async function checkForm() {
    const limit = $("[data-limit]", page), type = $("[data-type]", page), note = $("[data-plan]", page), reached = $("[data-reached]", page);
    const perType = $("[data-per-type]", page), withData = $("[data-with-data]", page), withDataBox = $("[data-with-data-box]", page);
    reached.checked = storage("qeip.health.reached") === "1";
    limit.value = storage("qeip.health.limit") || "";
    perType.value = storage("qeip.health.per_type") || "";
    async function plan() {
      const q = new URLSearchParams();
      if (limit.value) q.set("limit", limit.value);
      if (type.value) q.set("page_type", type.value);
      if (reached.checked) q.set("reached", "1");
      if (perType.value) q.set("per_type", perType.value);
      if (reached.checked && withData.checked) q.set("with_data", "1");
      withDataBox.hidden = !reached.checked;
      try {
        const p = await api(`/api/crawl-health/${enc(app)}/plan?${q}`);
        if (!limit.value) limit.placeholder = String(p.pages);
        if (type.options.length === 1) type.innerHTML += p.page_types.map((t) => `<option>${esc(t)}</option>`).join("");
        // About: the pace limit, or the pages each browser takes (6 s a page; reached pages a minute) when slower.
        const byAddress = p.pages - p.reached;
        const minutes = Math.max(p.pages / p.pages_per_minute, (byAddress * 6 + p.reached * 60) / 60 / Math.max(1, p.workers || 1));
        const left = (p.left_out_creating_data || []).length;
        note.textContent = `${p.pages} page(s)${p.reached ? `, ${p.reached} reached through steps` : ""}${p.creating_data ? ` (${p.creating_data} creating data)` : ""}, `
          + `about ${Math.max(1, Math.ceil(minutes))} min with ${p.workers || 1} browser(s), at most ${p.pages_per_minute} a minute`
          + `${p.setup ? ", opened as the crawl does" : ""}${left ? ` · ${left} reached page(s) left out: their steps create data` : ""}`;
        $("[data-plan-warn]", page).innerHTML = p.crawl_running ? ` <span class="badge warn" title="Both load the site at once: it may throttle them (HTTP 429). Better after the crawl ends.">a crawl of ${esc(app)} is running</span>` : "";
      } catch (e) { note.textContent = errorText(e); }
    }
    limit.addEventListener("change", () => { storage("qeip.health.limit", limit.value); plan(); });
    perType.addEventListener("change", () => { storage("qeip.health.per_type", perType.value); plan(); });
    withData.addEventListener("change", plan);
    type.addEventListener("change", plan);
    reached.addEventListener("change", () => { storage("qeip.health.reached", reached.checked ? "1" : "0"); plan(); });
    $("[data-run]", page).addEventListener("click", async () => {
      const body = {};
      if (limit.value) body.limit = Number(limit.value);
      if (type.value) body.page_type = type.value;
      if (reached.checked) body.reached = true;
      if (perType.value) body.per_type = Number(perType.value);
      if (reached.checked && withData.checked) {
        if (!(await confirmDialog("Pages reached through steps that type an email, a password or a card number make an account or an order on the site at every check. Include them?", "Include"))) return;
        body.with_data = true;
      }
      try {
        const r = await api(`/api/crawl-health/${enc(app)}/check`, { method: "POST", body });
        toast("Health check queued", "ok");
        document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
        check = null;
        location.hash = `#/disc/health/job/${r.jobs[0]}`;
      } catch (e) { toast(errorText(e), "bad"); }
    });
    plan();
  }

  let block = null;
  const list = (at) => block.redraw(at === undefined ? block.state().offset : at);
  // the findings of the filters: one page of them, with the shared list block's pages and its empty state
  function findingsList() {
    block = listBlock($("[data-list]", page), {
      key: ROWS, rows: d.findings, filter: shown, offset, pagerSlot: $("[data-pager]", page),
      onState: (st) => {
        offset = st.offset; f.page = pageNumber(offset, ROWS); save();
        $("[data-count]", page).textContent = st.rows.length ? "" : `0 of ${d.findings.length}`;
      },
      empty: () => d.findings.length ? "No finding matches the filters." : d.crawl.state === "preparing" ? "Reading the crawl…"
        : d.crawl.running ? "No findings yet: the crawl is running." : "No findings.",
      render: (visible) => `<div class="feed">${visible.map((x) => `<div class="item"${x.known ? ' style="opacity:.6"' : ""}>
        <span class="sev ${esc(x.severity)}" title="${esc(SEV_LABEL[x.severity])}"></span>
        <div style="flex:1;min-width:0"><a href="#" data-open="${esc(x.id)}" style="word-break:break-word">${esc(x.title)}</a>
          <div>${x.new ? '<span class="badge bad" title="Not in the previous crawl or check">new</span> ' : ""}<span class="badge ${x.severity === "error" ? "bad" : x.severity === "warn" ? "warn" : ""}">${esc(x.label)}</span>
            <span class="badge">${x.source === "crawl" ? "crawl" : "health check"}</span>${x.known ? ' <span class="badge">known</span>' : ""}
            <span class="small muted">${x.count} page${x.count === 1 ? "" : "s"}${x.linked_from_count != null ? ` · linked from ${x.linked_from_count} crawled page(s)` : ""}${x.in_sitemap ? " · in the sitemap" : ""}${x.third_party ? " · third party" : ""}</span>
            <button data-perm="disc.config" class="btn sm noprint" style="margin-left:6px" data-known-id="${esc(x.id)}" data-known-to="${x.known ? "0" : "1"}">${x.known ? "Not known" : "Mark known"}</button></div>
          ${open.has(x.id) ? detail(x) : ""}</div></div>`).join("")}</div>`,
      after: () => {
        $$("[data-known-id]", page).forEach((b) => b.addEventListener("click", async () => {
          const x = d.findings.find((y) => y.id === b.dataset.knownId);
          try {
            d = await api(`/api/crawl-health/${enc(app)}/known`, { method: "POST",
              body: { id: b.dataset.knownId, known: b.dataset.knownTo === "1", title: x ? x.title : "", check } });
            toast(b.dataset.knownTo === "1" ? "Marked as known: left out of the counts" : "No longer known", "ok");
            render();
          } catch (e) { toast(errorText(e), "bad"); }
        }));
        $$("[data-open]", page).forEach((a) => a.addEventListener("click", (e) => {
          e.preventDefault(); open.has(a.dataset.open) ? open.delete(a.dataset.open) : open.add(a.dataset.open); list();
        }));
      },
    });
  }

  function detail(x) {
    const pageLink = (p) => p.page ? `<a href="#/disc/map/${enc(p.page)}">${esc(p.page)}</a>` : "—";
    return `<div style="margin-top:6px">${table([
        { label: "Page", html: pageLink },
        { label: "Page type", value: (p) => p.page_type || "—" },
        { label: "Address", html: (p) => p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener" style="word-break:break-all">${esc(p.url)}</a>` : "—" },
        { label: "Detail", html: (p) => `<span class="small" style="word-break:break-word">${esc(p.detail || "")}</span>` }], x.pages.slice(0, 100))}
      ${x.pages.length > 100 ? `<p class="small muted">and ${x.pages.length - 100} more</p>` : ""}
      ${x.linked_from && x.linked_from.length ? `<p class="small" style="margin:6px 0 0"><b>Linked from:</b> ${x.linked_from.map((p) => `<a href="#/disc/map/${enc(p)}">${esc(p)}</a>`).join(", ")}${x.linked_from_count > x.linked_from.length ? " …" : ""}</p>` : ""}</div>`;
  }

  await load();
  return () => { clearTimeout(timer); waitMove(); };
}

// ---------------- crawl configuration, read-only (4.3.6) ----------------

const SOURCE_NOTE = {
  config: "set in the application's crawl config",
  environment: "the environment's value (a derived config is written for the crawl)",
  "defaults.json": "the shared defaults (crawl_configs/defaults.json)",
  "config + defaults.json": "the config's list joined with the shared defaults",
  "crawler default": "not set: the crawler's own default",
};

// "4 kinds, 62 values": an object of lists by its size.
function brief(v) {
  const keys = Object.keys(v);
  const values = keys.reduce((n, k) => n + (Array.isArray(v[k]) ? v[k].length : 1), 0);
  return `${keys.length} ${keys.length === 1 ? "entry" : "entries"} (${keys.slice(0, 4).join(", ")}${keys.length > 4 ? ", …" : ""}), ${values} value(s)`;
}

function valueHtml(v, type) {
  if (v === null || v === undefined || v === "") return '<span class="muted">—</span>';
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (Array.isArray(v)) return v.length ? `<div class="chips">${v.map((x) => `<span class="chip" style="white-space:normal;word-break:break-all">${esc(typeof x === "object" ? JSON.stringify(x) : x)}</span>`).join("")}</div>` : '<span class="muted">none</span>';
  if (typeof v === "object") {
    const keys = Object.keys(v);
    if (!keys.length) return '<span class="muted">none</span>';
    const full = JSON.stringify(v, null, 1);
    if (full.length > 300) {
      // A long value (the crawler's popup words): its size, the whole of it on demand.
      return `<details><summary class="small">${esc(brief(v))}</summary><pre class="small" style="margin:0;white-space:pre-wrap;word-break:break-all">${esc(full)}</pre></details>`;
    }
    if (type === "map") return keys.map((k) => `<div class="small"><b>${esc(k)}</b> = ${esc(typeof v[k] === "object" ? JSON.stringify(v[k]) : v[k])}</div>`).join("");
    return `<pre class="small" style="margin:0;white-space:pre-wrap;word-break:break-all">${esc(JSON.stringify(v, null, 1))}</pre>`;
  }
  return `<span style="word-break:break-all">${esc(v)}</span>`;
}

export async function crawlConfig(page, ctx) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  const env = ctx.env || "default";
  page.innerHTML = `<h1>Crawl configuration</h1><p class="sub">${esc(app)} · ${esc(env)}</p><span class="spin"></span>`;
  let v;
  try { v = await api(`/api/crawl-config/${enc(app)}?env=${enc(env)}`); }
  catch (e) { page.innerHTML = `<h1>Crawl configuration</h1><div class="note bad">${esc(errorText(e))}</div>`; return; }
  const f = { q: "", own: storage("qeip.cfgview.own") === "1" };
  const groups = [...new Set(v.settings.map((s) => s.group))];
  const file = v.file;
  // The write-calls option: shown in plain words with a warning, wherever the settings list carries it.
  const WRITE_KEY = "allow_write_requests";
  const writeRow = v.settings.find((s) => s.key === WRITE_KEY) || v.other.find((o) => o.key === WRITE_KEY);
  const writeAllowed = !!(writeRow && (writeRow.value === true || writeRow.value === "true"));
  const others = v.other.filter((o) => o.key !== WRITE_KEY);
  const writeCard = `<div class="card" data-write-calls><h2>Changes made while exploring</h2>
    <p>Allow write calls while exploring: <b>${writeAllowed ? "Yes" : "No"}</b>${writeRow && writeRow.source ? ` <span class="small muted">(from ${esc(writeRow.source)})</span>` : ' <span class="small muted">(the default)</span>'}
      <span class="small muted">· setting <code>${WRITE_KEY}</code> in the config file</span></p>
    <p class="small muted">No: the crawl only looks. Any request that would create, change or delete data in the application is stopped, so exploring cannot alter anything.
      Yes: those requests go through.</p>
    <div class="note warn">Warning: switch this on only for an application or environment made for testing. A crawl that clicks around can submit forms, place orders or move money, and it can not be undone. While it is off the browser also keeps no cache, so a crawl may take a little longer.</div></div>`;
  const canEdit = can("disc.config");      // editing crawl configuration is a permission (permissions.py)
  page.innerHTML = `<p class="noprint"><a href="#/disc/crawl">← Crawl jobs</a></p><h1>Crawl configuration</h1>
    <p class="sub">What a crawl of ${esc(app)} in ${esc(env)} uses, setting by setting, and where each value comes from.
      ${canEdit ? "Edit a section here, or" : "Administrators edit it here or in"} <a href="#/admin/apps/${enc(app)}">Administration › Applications &amp; environments</a>.</p>
    ${v.about ? `<div class="note">${esc(v.about)}</div>` : ""}
    <div class="card">${table([{ label: "", value: (r) => r[0] }, { label: "", html: (r) => r[1] }], [
      ["Config file", `${fileLink(file.path)} · changed ${esc(ago(file.modified_at))}`],
      ["Start URL", esc(v.environment.start_url || "")],
      ["Last crawl", file.last_crawl_at ? `${esc(ago(file.last_crawl_at))}${file.crawl_source ? ` · ${esc(file.crawl_source)}` : ""}${file.last_crawl_job ? ` · <a href="#/disc/crawl/${esc(file.last_crawl_job)}">job</a>` : ""}` : "none yet"],
      ["Shared defaults", v.defaults_used ? "used (defaults.json)" : "not used"],
    ])}
    ${file.changed_since_crawl ? `<div class="note warn" style="margin-top:8px">The config changed after the last crawl (${esc(when(file.modified_at))}): the crawl output may not reflect these settings.</div>` : ""}</div>
    <div class="card noprint"><div class="toolbar">
      <input type="search" data-q placeholder="Search setting, value, note…" aria-label="Search" style="flex:1 1 240px">
      <label class="check small"><input type="checkbox" data-own> Only values set in the config</label>
      <span class="small muted" data-count></span></div></div>
    <div data-groups></div>
    ${writeCard}
    ${section("Limits each page gets", `${table([{ label: "Limit", value: (k) => k.label },
      ...v.limits_by_page.pages.map((c) => ({ label: c.name, html: (k) => {
        const x = c.values[k.key];
        return x ? `${esc(x.value)} <span class="small muted">${esc(x.from)}</span>` : '<span class="muted">—</span>';
      } }))], v.limits_by_page.keys)}
      <p class="small muted">A page's own limits over the config's Limits; in site mode the Site-mode page limits over both, and the popups page the crawler's popups-page limits with the Popup page limits over all. Pages scanned only (page types) are not acted on.</p>`)}
    ${section("Sign-in identities", v.identities.length ? table([
      { label: "Name", html: (i) => `${esc(i.name)}${i.default ? ' <span class="badge over">default</span>' : ""}` },
      { label: "Sign-in page", html: (i) => esc(i.login_url || "—") },
      { label: "Sign-in steps", html: (i) => i.steps.map((s) => `<div class="small">${esc(s)}</div>`).join("") || "—" },
      { label: "Secrets used", html: (i) => i.secrets.map(esc).join("<br>") || "—" }], v.identities)
      : '<p class="small muted">None: the crawl runs as a guest.</p>')}
    ${section(`Journeys (${v.journeys.length} in the config, ${v.recordings.count} recording(s))`, `
      ${v.journeys.length ? table([{ label: "Journey", value: (j) => j.name }, { label: "Steps", value: (j) => j.steps.length },
        { label: "Crawled checkpoints", value: (j) => j.checkpoints },
        { label: "First steps", html: (j) => j.steps.slice(0, 4).map((s) => `<div class="small">${esc(s)}</div>`).join("") }], v.journeys) : ""}
      <p class="small muted">Recordings in ${esc(v.recordings.folder || "—")} are read as journeys too (<a href="#/disc/recorder">Recorder</a>)${v.recordings.names.length ? `: ${v.recordings.names.map(esc).join(", ")}` : "."}</p>
      ${v.journey_pre_actions.length ? `<p class="small" style="margin-bottom:2px"><b>Before each journey</b>${v.journey_pre_actions_note ? ` <span class="muted">— ${esc(v.journey_pre_actions_note)}</span>` : ""}</p>${v.journey_pre_actions.map((s) => `<div class="small">${esc(s)}</div>`).join("")}` : ""}`)}
    ${section(`Pages (${v.pages.length})`, v.pages.length ? table([{ label: "Page", value: (p) => p.name }, { label: "Address", value: (p) => p.url || "—" },
      { label: "Reach steps", html: (p) => p.reach.map((s) => `<div class="small">${esc(s)}</div>`).join("") || "—" }], v.pages)
      : '<p class="small muted">None: site mode discovers the pages.</p>')}
    ${v.pre_actions.length ? section("Pre-actions (once after opening)", v.pre_actions.map((s) => `<div class="small">${esc(s)}</div>`).join("")) : ""}
    ${others.length ? section("Other settings (no setting above names them)", table([{ label: "Key", value: (o) => o.key }, { label: "Value", html: (o) => valueHtml(o.value) },
      { label: "From", html: (o) => `<span class="badge ${o.source === "config" ? "over" : ""}">${esc(o.source)}</span>` },
      { label: "Note", value: (o) => o.note || "" }], others)) : ""}
    <details class="card" data-effective><summary><h2 style="display:inline">What the crawler gets</h2></summary>
      <p class="small muted">The config as the crawler's own load_config reads it: the shared defaults joined, the journeys and recordings added as pages; comments left out, secrets masked.</p>
      <div data-effective-body><span class="spin"></span></div></details>
    ${section(`Changes made in the platform (${v.history.length})`, v.history.length ? table([
      { label: "When", value: (h) => when(h.at) }, { label: "By", value: (h) => h.actor || "—" },
      { label: "Changes", html: (h) => h.changes.map((c) => `<div class="small"><b>${esc(c.key)}</b>: ${esc(JSON.stringify(c.before) ?? "—")} → ${esc(JSON.stringify(c.after) ?? "—")}</div>`).join("") }], v.history)
      : '<p class="small muted">No saves from the platform (edits made in the file directly are not listed).</p>')}
    <p class="small muted">Secret values never reach this page: inputs and values under secret-looking names are masked; \${secret:…} and \${env:…} references are names, shown as they are.</p>`;

  function section(title, body) {
    return `<details class="card" open><summary><h2 style="display:inline">${esc(title)}</h2></summary>${body}</details>`;
  }

  // One card per section; a section being edited keeps its form while the others follow the search.
  const editing = new Set();
  const box = $("[data-groups]", page);
  const cards = {};
  groups.forEach((g) => {
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.group = g;
    box.appendChild(card);
    cards[g] = card;
  });
  box.insertAdjacentHTML("beforeend", '<div class="empty" data-none hidden>No setting matches.</div>');

  function head(g, extra = "") {
    return `<div class="toolbar" style="justify-content:space-between"><h2 style="margin:0">${esc(g)}</h2>${extra}</div>`;
  }

  function renderGroups() {
    const q = f.q.trim().toLowerCase();
    let shown = 0;
    groups.forEach((g) => {
      const rows = v.settings.filter((s) => s.group === g && (!f.own || s.source === "config" || s.source === "config + defaults.json")
        && (!q || `${s.label} ${s.key} ${JSON.stringify(s.value)} ${s.note || ""} ${s.help || ""}`.toLowerCase().includes(q)));
      shown += rows.length;
      const card = cards[g];
      if (editing.has(g)) { card.hidden = false; return; }
      card.hidden = !rows.length;
      card.innerHTML = rows.length ? `${head(g, canEdit ? '<button class="btn sm" data-edit>Edit</button>' : "")}${table([
        { label: "Setting", html: (s) => `${esc(s.label)}<div class="small muted">${esc(s.key)}</div>` },
        { label: "Value", html: (s) => valueHtml(s.value, s.type) },
        { label: "From", html: (s) => s.source ? `<span class="badge ${s.source === "config" ? "over" : s.source === "environment" ? "env" : ""}" title="${esc(SOURCE_NOTE[s.source] || "")}">${esc(s.source)}</span>` : '<span class="muted small">not set</span>' },
        { label: "Note", html: (s) => `<span class="small">${esc(s.note || "")}${s.note && s.help ? "<br>" : ""}<span class="muted">${esc(s.help || "")}</span></span>` }], rows)}` : "";
      const btn = $("[data-edit]", card);
      if (btn) btn.addEventListener("click", () => edit(g));
    });
    $("[data-none]", page).hidden = shown > 0 || editing.size > 0;
    $("[data-count]", page).textContent = `${shown} of ${v.settings.length} settings`;
  }

  // Edit one section: the application's own file (Administration's form and its save, audited, a backup kept).
  async function edit(g) {
    const card = cards[g];
    let form;
    try { form = await api(`/api/apps/${enc(app)}/config`); }
    catch (e) { toast(errorText(e), "bad"); return; }
    // Another environment: its own start URL and domains (Environments tab); the app's file is not what it crawls.
    const envKeys = new Set(v.settings.filter((s) => s.source === "environment").map((s) => s.key));
    if (env !== "default") ["start_url", "allowed_domains"].forEach((k) => envKeys.add(k));
    const fields = form.fields.filter((x) => x.group === g).map((x) => envKeys.has(x.key)
      ? { ...x, readonly: true, help: `The ${env} environment's own value is used: change it under Environments (Administration › Applications & environments).` } : x);
    editing.add(g);
    card.innerHTML = `${head(g, `<span class="small muted">Editing ${fileLink(form.path)}${env !== "default"
        ? ` (the application's own file: the ${esc(env)} environment keeps its start URL and domains)` : ""}. Empty: the default; a running crawl keeps the settings it started with.</span>`)}
      <div data-form></div>
      <div class="form-actions"><button class="btn primary" data-save disabled>Save</button>
        <button class="btn" data-cancel>Cancel</button><span class="small muted" data-state role="status" aria-live="polite"></span></div>`;
    const save = $("[data-save]", card), state = $("[data-state]", card);
    const fm = renderForm($("[data-form]", card), fields, form.values, { allowReset: true, onChange: (dirty) => {
      save.disabled = !dirty;
      state.textContent = dirty ? `${Object.keys(fm.changes()).length} unsaved change(s)` : "";
    } });
    $$(".form-group > h2", card).forEach((h) => h.remove());       // the card's heading names the section
    $("[data-cancel]", card).addEventListener("click", async () => {
      if (fm.hasChanges() && !(await confirmDialog(`Discard the unsaved changes to ${g}?`, "Discard", { danger: true }))) return;
      editing.delete(g);
      renderGroups();
    });
    save.addEventListener("click", async () => {
      save.disabled = true;
      state.textContent = "Saving…";
      try {
        await api(`/api/apps/${enc(app)}/config`, { method: "PUT", body: { changes: fm.changes() } });
      } catch (e) {
        if (e.detail) fm.showErrors(e.detail);
        toast(errorText(e), "bad");
        save.disabled = !fm.hasChanges();
        state.textContent = "";
        return;
      }
      toast(`${g} saved`, "ok");
      if (editing.size > 1) {
        // Other sections still open: keep them, refresh this one's values.
        v = await api(`/api/crawl-config/${enc(app)}?env=${enc(env)}`);
        editing.delete(g);
        renderGroups();
        return;
      }
      await crawlConfig(page, ctx);         // every part follows the new values (limits by page, history ...)
      const again = $(`[data-group="${CSS.escape(g)}"]`, page);
      if (again) again.scrollIntoView({ block: "start" });
    });
  }
  $("[data-q]", page).addEventListener("input", (e) => { f.q = e.target.value; renderGroups(); });
  const own = $("[data-own]", page);
  own.checked = f.own;
  own.addEventListener("change", () => { f.own = own.checked; storage("qeip.cfgview.own", f.own ? "1" : "0"); renderGroups(); });
  renderGroups();

  // The merged config: read when opened (the crawler runs its load_config).
  const effective = $("[data-effective]", page);
  let loaded = false;
  effective.addEventListener("toggle", async () => {
    if (!effective.open || loaded) return;
    loaded = true;
    const body = $("[data-effective-body]", effective);
    try {
      const e = await api(`/api/crawl-config/${enc(app)}/effective?env=${enc(env)}`);
      if (e.error) { body.innerHTML = `<div class="note bad">${esc(e.error)}</div>`; loaded = false; return; }
      const text = JSON.stringify(e.config, null, 2);
      body.innerHTML = `<div class="toolbar"><span class="small muted">${fileLink(e.path)} · ${e.pages} page(s) listed</span>
          <button class="btn sm" data-copy>Copy</button></div>
        <pre class="small" style="max-height:520px;overflow:auto;white-space:pre-wrap;word-break:break-all">${esc(text)}</pre>`;
      $("[data-copy]", body).addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(text); toast("Copied"); } catch (err) { toast("Copy failed: " + errorText(err), "bad"); }
      });
    } catch (err) { body.innerHTML = `<div class="note bad">${esc(errorText(err))}</div>`; loaded = false; }
  });
}
