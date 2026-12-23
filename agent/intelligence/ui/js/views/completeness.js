// Crawl completeness (Application map › Crawl completeness): what the last crawl of a folder left
// (its coverage.json) - pages by what was done, states by depth, pages by link level, the pages
// with gaps and the failed ones - and Continue the crawl. A one-line strip of it sits on the map
// and on a crawl job's page. Below it, the gaps the tests found: the steps their last builds' routes
// found no crawled state for, by the state they start after (one recording or a deeper crawl there covers them).

import { listBlock } from "../list.js";
import { api, esc, pill, ago, table, fileLink, toast, errorText, dialog, storage, $, $$ } from "../ui.js";

// min / max / step of a number input from an agent parameter (Agent configuration), so every crawl form takes
// the same range as the crawl config's limits.
export function rangeAttrs(spec) {
  if (!spec) return "";
  return [spec.min != null ? `min="${spec.min}"` : "", spec.max != null ? `max="${spec.max}"` : "",
    spec.type === "float" ? 'step="any"' : ""].filter(Boolean).join(" ");
}

const n = (v) => Number(v || 0).toLocaleString();
const plural = (v, one, many = `${one}s`) => `${n(v)} ${Number(v) === 1 ? one : many}`;
const LIMITS = { max_minutes_per_page: "time per page", max_actions_per_page: "actions per page", max_states_per_page: "states per page",
  max_actions_per_state: "actions per state", max_depth: "depth", value_variants_share: "Share of the states for typed values" };
// A limit the crawler reports for one state reads "<limit> in state N": named like the limit, with the state.
const limitName = (k) => {
  const m = /^([a-z_]+) in state (\d+)$/.exec(k);
  if (m) return `${LIMITS[m[1]] || m[1].replace(/_/g, " ")} (state ${m[2]})`;
  return LIMITS[k] || k.replace(/_/g, " ");
};
const sourceKey = (app) => `qeip.mapsource.${app}`;      // the crawl the Application map shows (appmap.js)
const PAGE_KEY = "qeip.coverage.list";

// Segment kinds: a status color each (app.css --viz-*); "pending" also hatched, so it is not color alone.
const PAGE_KINDS = [
  ["gaps", "Crawled, with gaps", "pending", "a rerun continues it"],
  ["retry", "Failed, retried on a rerun", "pending", "it may work on another try"],
  ["complete", "Crawled completely", "done", "nothing left"],
  ["scan_only", "Scan only", "scan", "like others of its type: kept as its scan and links"],
  ["site_broken", "Failed, the site breaks it", "broken", "no such page, a redirect off the site: a retry fails again"],
];
const STATE_KINDS = [
  ["explored", "Explored", "done", "its actions tried"],
  ["left_page", "Left the page", "scan", "it opened another page: crawled as a page of its own"],
  ["open", "Not explored yet", "pending", "a rerun continues it"],
  ["next_run", "Explored on the next run", "next", "stopped at the depth limit it was crawled with; the config's max_depth is higher now: a rerun continues the page"],
  ["depth_limit", "At the depth limit", "limit", "as many actions in as the page's max_depth: not explored, by the config"],
  ["beyond_share", "Form values beyond their share", "limit", "differs from another state only in the values typed into the same form, beyond the config's value_variants_share: recorded, not explored, by the config"],
  ["given_up", "Given up", "broken", "replays reach another state"],
];
const LEVEL_KINDS = [
  ["full", "Crawled fully", "done", "its controls tried"],
  ["scan", "Scan only", "scan", "like others of its type"],
  ["failed", "Failed", "broken", "see Failed pages below"],
];

async function load(app, source) {
  return api(`/api/appmap/${encodeURIComponent(app)}/completeness${source ? `?source=${encodeURIComponent(source)}` : ""}`);
}

function verdictText(d) {
  return d.verdict === "complete" ? `${pill("OK")} <b>Complete</b>` : `${pill("WARN")} <b>${plural(d.pending, "thing")} pending</b>`;
}

function pendingParts(d) {
  return [d.gaps.length ? `${plural(d.gaps.length, "page")} with gaps (${plural(d.actions_not_tried, "action")} not tried)` : "",
    d.deeper ? `${plural(d.deeper, "page")} to continue at the raised depth` : "",
    d.retry ? `${plural(d.retry, "failed page")} to retry` : "",
    d.left_by_time ? `${plural(d.left_by_time, "page")} the run time limit left` : ""].filter(Boolean);
}

// ---------------- the strip (map, crawl job) ----------------

// box: where the strip goes; source: the crawl folder id (null: the newest); job: the crawl job whose page shows it.
export async function completenessStrip(box, app, { source = null, job = null } = {}) {
  let d;
  try { d = await load(app, source); }
  catch (e) { box.innerHTML = e.status === 404 ? "" : `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  if (!d.has_coverage) { box.innerHTML = ""; return; }
  const later = job && d.last_job && d.last_job.id !== job;
  const st = d.states && d.states.total;
  box.innerHTML = `<div class="card"><div class="toolbar">
      <h2 style="margin:0">Crawl completeness</h2><span>${verdictText(d)}</span>
      <span class="small">${esc(pendingParts(d).join(" · ") || "a rerun has nothing left to crawl")}${st && st.states ? ` · ${Math.round(((st.explored + st.left_page) / st.states) * 100)}% of states explored` : ""}</span>
      <span class="right"><a class="btn" href="#/disc/coverage${source ? `?source=${encodeURIComponent(source)}` : ""}">Open crawl completeness →</a></span></div>
    ${later ? `<p class="muted small" style="margin:6px 0 0">The folder's coverage was written by a later crawl (<a href="#/disc/crawl/${esc(d.last_job.id)}">job</a>), not this one.</p>` : ""}</div>`;
}

// ---------------- charts ----------------

// A legend: a swatch and a name a kind, the kind's meaning on hover.
// A gap's kind (app_data.GAP_KINDS): its name and what covers it.
const GAP_KINDS = {
  start: ["Where the test starts", "The state the test starts in is not crawled (a first visit: a ship-to country, a cookie banner). A recrawl of the start page crawls it as a first visit when the config has pre_actions; else record the flow from the start."],
  unreached: ["Not reached from here", "Crawled, but no crawled link or action leads there from this state: crawl deeper from it, or record the flow from it."],
  not_crawled: ["Not crawled", "No crawled state shows it: record the flow from this state (one that needs earlier input: signed in, a bag, a checkout), or crawl deeper."],
};

function testGapsCard(gaps) {
  const state = (s) => (s ? `<a href="#/disc/map/${encodeURIComponent(s.page)}">${esc(s.page)}</a> state ${esc(s.n)}` : "the test's start");
  const steps = (list) => `${list.length === 1 ? "step" : "steps"} ${list.map(esc).join(", ")}`;
  const tests = gaps.reduce((all, g) => all.concat(g.tests.map((t) => t.test)), []);
  return `<div class="card" style="margin-top:16px"><h2>Gaps the tests found</h2>
    <p class="muted small">Steps the last build of a test found no crawled state for, by the state they start after: one recording, or a deeper crawl, from there covers every test in its row.
      ${gaps.length ? `${plural(gaps.length, "gap")} in ${plural(new Set(tests).size, "test")}.` : ""}</p>
    ${table([
      { label: "Starts after", html: (g) => state(g.from) },
      { label: "Kind", html: (g) => `<span title="${esc(GAP_KINDS[g.kind][1])}">${esc(GAP_KINDS[g.kind][0])}</span>` },
      { label: "Tests", html: (g) => g.tests.map((t) => `<div><a href="#/build/cases/${encodeURIComponent(t.test)}">${esc(t.test)}</a>: ${steps(t.steps)}${t.first ? ` <span class="muted">(${esc(t.first)})</span>` : ""}${t.shown_on.length ? `<div class="small muted">crawled on ${t.shown_on.map(state).join(", ")}</div>` : ""}</div>`).join("") },
      { label: "What covers it", html: (g) => `<span class="small">${esc(GAP_KINDS[g.kind][1])}</span>` },
    ], gaps, { empty: "No gaps: every step of the tests' last builds is in a crawled state." })}</div>`;
}

function legend(kinds, present) {
  return `<div class="vlegend">${kinds.filter(([k]) => present.has(k)).map(([, label, cls, about]) =>
    `<span title="${esc(about)}"><i class="vsw ${cls}"></i>${esc(label)}</span>`).join("")}</div>`;
}

// Stacked horizontal bars on one scale: rows [{label, total, ...counts}], segments by kinds.
function stackedBars(rows, kinds, { labelOf, unit }) {
  const max = Math.max(1, ...rows.map((r) => kinds.reduce((s, [k]) => s + (r[k] || 0), 0)));
  return `<div class="vbars">${rows.map((r) => {
    const total = kinds.reduce((s, [k]) => s + (r[k] || 0), 0);
    const segs = kinds.filter(([k]) => r[k]).map(([k, label, cls]) =>
      `<span class="vseg ${cls}" style="flex:${r[k]} 0 0" data-tip="${esc(`${labelOf(r)} · ${label}: ${n(r[k])} ${unit}${r[k] === 1 ? "" : "s"} (${Math.round((r[k] / Math.max(total, 1)) * 100)}%)`)}"></span>`).join("");
    return `<div class="vrow"><span class="vlab">${esc(labelOf(r))}</span>
      <span class="vtrack"><span class="vfill" style="width:${((total / max) * 100).toFixed(2)}%">${segs}</span></span>
      <span class="vnum">${n(total)}</span></div>`;
  }).join("")}</div>`;
}

// The pages by group (crawled fully / failed / scan only), each bar its group's split (100%):
// the groups are far apart in size (a few dozen against thousands), so each row is read on its own.
function groupBars(d) {
  const kinds = Object.fromEntries(PAGE_KINDS.map((k) => [k[0], k]));
  const counts = { gaps: d.gaps.length, retry: d.retry, complete: d.complete, scan_only: d.scan_only, site_broken: d.site_broken };
  const groups = [["Crawled fully", ["complete", "gaps"]], ["Failed", ["retry", "site_broken"]], ["Scan only", ["scan_only"]]];
  return `<div class="vbars">${groups.map(([name, keys]) => {
    const total = keys.reduce((s, k) => s + counts[k], 0);
    const segs = keys.filter((k) => counts[k]).map((k) => {
      const [, label, cls, about] = kinds[k];
      return `<span class="vseg ${cls}" style="flex:${counts[k]} 0 0" data-tip="${esc(`${label}: ${plural(counts[k], "page")} (${Math.round((counts[k] / Math.max(total, 1)) * 100)}%) - ${about}`)}"></span>`;
    }).join("");
    const short = { complete: "complete", gaps: "with gaps", retry: "to retry", site_broken: "site broken", scan_only: "kept as scan + links" };
    const parts = keys.length > 1 ? keys.map((k) => `${n(counts[k])} ${short[k]}`).join(" · ") : short[keys[0]];
    return `<div class="vrow vgroup"><span class="vlab"><b>${esc(name)}</b> <span class="muted">${n(total)}</span></span>
      <span class="vtrack"><span class="vfill" style="width:${total ? 100 : 0}%">${segs}</span></span>
      <span class="small muted vparts">${esc(parts)}</span></div>`;
  }).join("")}</div>`;
}

// The hover tooltip of a chart's segments (data-tip).
function wireTips(root) {
  const tip = document.createElement("div");
  tip.className = "vtip";
  tip.hidden = true;
  root.appendChild(tip);
  $$("[data-tip]", root).forEach((el) => {
    el.addEventListener("mouseenter", () => { tip.textContent = el.dataset.tip; tip.hidden = false; });
    el.addEventListener("mousemove", (e) => {
      const box = root.getBoundingClientRect();
      tip.style.left = `${Math.min(e.clientX - box.left + 12, box.width - tip.offsetWidth - 4)}px`;
      tip.style.top = `${e.clientY - box.top + 14}px`;
    });
    el.addEventListener("mouseleave", () => { tip.hidden = true; });
  });
}

function tableToggle(id, html) {
  return `<details class="vtable"><summary class="small">Show as a table</summary>${html}</details>`;
}

// ---------------- the page ----------------

export async function completenessPage(page, ctx) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  const asked = new URLSearchParams((location.hash.split("?")[1]) || "").get("source");
  let source = asked || storage(sourceKey(app)) || "";
  page.innerHTML = `<p class="noprint"><a href="#/disc/map">← Application map</a></p><h1>Crawl completeness</h1><span class="spin"></span>`;
  let d;
  try { d = await load(app, source); }
  catch (e) {
    if (e.status === 404 && source) { storage(sourceKey(app), ""); return completenessPage(page, ctx); }
    page.innerHTML += `<div class="note bad">${esc(errorText(e))}</div>`; return;
  }
  const head = `<p class="noprint"><a href="#/disc/map">← Application map</a></p>
    <div class="toolbar"><h1 style="margin:0">Crawl completeness</h1>${d.has_coverage ? `<span>${verdictText(d)}</span>` : ""}
      <span class="right noprint">${(d.sources || []).length > 1 ? `<label>Crawl<select data-source>${d.sources.map((x) => `<option value="${esc(x.id)}" ${x.id === d.source.id ? "selected" : ""}>${esc(x.id)} · ${esc(ago(x.at))}</option>`).join("")}</select></label>` : ""}</span></div>`;
  if (!d.has_coverage) {
    page.innerHTML = `${head}<div class="card"><div class="empty">${esc(d.source ? d.source.id : app)} has no coverage.json: a site crawl writes it when it ends.</div></div>${testGapsCard(d.test_gaps || [])}`;
    bindSource(page, app, ctx);
    return;
  }
  const st = d.states || { pages: 0, total: {}, by_depth: [] };
  const done = st.total.states ? Math.round(((st.total.explored + st.total.left_page) / st.total.states) * 100) : null;
  const ll = d.link_levels;
  const linked = ll ? ll.levels.filter((r) => r.level != null) : [];
  const unlinked = ll ? ll.levels.find((r) => r.level == null) : null;
  const pagesFound = d.gaps.length + d.retry + d.complete + d.scan_only + d.site_broken;
  const notCrawled = Object.entries(d.not_crawled || {});
  const canContinue = d.verdict === "pending" && d.last_job && !d.running;

  page.innerHTML = `${head}
    <p class="sub">${esc(app)}: what the crawl of ${esc(d.source.id)} left, from its ${fileLink(d.file, "coverage.json")} (written ${esc(ago(d.at))}${d.last_job ? ` by <a href="#/disc/crawl/${esc(d.last_job.id)}">its last crawl</a>` : ""}).</p>
    <div class="grid g4">
      <div class="card kpi"><div class="l">Pending</div><div class="v">${n(d.pending)}</div>
        <div class="small muted">${esc(pendingParts(d).join(" · ") || "a rerun has nothing left to crawl")}</div>
        <div style="margin-top:10px" class="noprint">${d.running ? `<a class="btn" href="#/disc/crawl/${esc(d.running)}">A crawl is running →</a>`
          : canContinue ? '<button data-perm="disc.crawl" class="btn primary" data-continue>Continue the crawl</button>' : ""}</div></div>
      <div class="card kpi"><div class="l">Pages crawled</div><div class="v">${n(pagesFound)}</div>
        <div class="small muted">${n(d.complete + d.gaps.length)} fully (${n(d.complete)} with nothing left) · ${n(d.scan_only)} scan only · ${n(d.failed.length)} failed</div></div>
      <div class="card kpi"><div class="l">States explored</div><div class="v">${done == null ? "—" : `${done}%`}</div>
        <div class="small muted">${st.total.states ? `${n(st.total.explored + st.total.left_page)} of ${n(st.total.states)} states of the ${plural(st.pages, "page")} crawled fully` : "no page crawled fully"}</div></div>
      <div class="card kpi"><div class="l">Link levels</div><div class="v">${linked.length ? linked[linked.length - 1].level : "—"}</div>
        <div class="small muted">${ll && ll.start ? `deepest click level from ${esc(ll.start.name)}` : "no link data"}${unlinked ? ` · ${n(unlinked.pages)} pages not linked from a crawled page` : ""}</div></div>
    </div>

    <div class="grid g2" style="margin-top:16px">
      <div class="card vchart"><h2>Pages</h2>
        <p class="muted small">Every page the crawl reached, in three groups; each bar shows how its group splits. Hover a part for its meaning.</p>
        ${legend(PAGE_KINDS, new Set(PAGE_KINDS.map(([k]) => k).filter((k) => ({ gaps: d.gaps.length, retry: d.retry, complete: d.complete, scan_only: d.scan_only, site_broken: d.site_broken })[k])))}
        ${groupBars(d)}
        ${notCrawled.length ? `<p class="small" style="margin-top:12px">Not crawled, by the config: ${notCrawled.map(([k, c]) => `<b>${n(c)}</b> ${esc(k)}`).join(" · ")}.
          <span class="muted">Not pending: <a href="#/disc/config">Crawl configuration</a> decides it.</span></p>` : ""}
        ${d.left_by_time ? `<p class="small"><b>${n(d.left_by_time)}</b> pages found were not started before the run time limit: a rerun crawls them.</p>` : ""}
      </div>
      <div class="card vchart"><h2>States by depth</h2>
        <p class="muted small">The states of the ${plural(st.pages, "page")} crawled fully. Depth: actions from the page as opened (0: the page itself).</p>
        ${st.by_depth.length ? `${legend(STATE_KINDS, new Set(STATE_KINDS.map(([k]) => k).filter((k) => st.total[k])))}
          ${stackedBars(st.by_depth, STATE_KINDS, { labelOf: (r) => `Depth ${r.depth}`, unit: "state" })}
          ${Object.keys(st.actions_not_tried_why || {}).length ? `<p class="small" style="margin-top:12px">Actions not tried: ${Object.entries(st.actions_not_tried_why).map(([k, c]) => `<b>${n(c)}</b> stopped by ${esc(limitName(k))}`).join(" · ")}.
            Limits hit: ${Object.entries(st.limits_hit).map(([k, c]) => `${esc(limitName(k))} on ${plural(c, "page")}`).join(" · ")}.</p>` : ""}
          ${tableToggle("states", table([
            { label: "Depth", cls: "num", value: (r) => r.depth },
            { label: "States", cls: "num", value: (r) => n(r.states) },
            ...STATE_KINDS.filter(([k]) => st.total[k]).map(([k, label, , about]) => ({ label, cls: "num", title: about, value: (r) => n(r[k]) })),
          ], st.by_depth.concat([{ depth: "All", ...st.total }])))}` : '<div class="empty">No page was crawled fully.</div>'}
      </div>
    </div>

    ${ll ? `<div class="card vchart" style="margin-top:16px"><h2>Pages by link level</h2>
      <p class="muted small">The fewest clicks from ${esc(ll.start ? ll.start.name : "the start page")} along the links the crawled pages have. "Not linked": no crawled page links to it (found in the sitemap or the config's list).</p>
      ${legend(LEVEL_KINDS, new Set(LEVEL_KINDS.map(([k]) => k).filter((k) => ll.levels.some((r) => r[k]))))}
      ${stackedBars(ll.levels, LEVEL_KINDS, { labelOf: (r) => (r.level == null ? "Not linked" : `Level ${r.level}`), unit: "page" })}
      ${tableToggle("levels", table([
        { label: "Level", value: (r) => (r.level == null ? "not linked" : r.level) },
        { label: "Pages", cls: "num", value: (r) => n(r.pages) },
        ...LEVEL_KINDS.map(([k, label]) => ({ label, cls: "num", value: (r) => n(r[k]) })),
      ], ll.levels))}</div>` : ""}

    <div class="card" style="margin-top:16px">
      <div class="toolbar"><h2 style="margin:0">What is left</h2>
        <div class="seg"><button data-list="gaps" class="on">Pages with gaps (${n(d.gaps.length)})</button><button data-list="failed">Failed pages (${n(d.failed.length)})</button></div></div>
      <div class="toolbar" data-lpager-bar hidden><span class="right" data-lpager></span></div>
      <div data-listbox style="margin-top:8px"></div>
      ${d.next_run ? `<p class="small" style="margin-top:12px"><b>The crawler's advice:</b> ${esc(d.next_run)}</p>` : ""}
    </div>
    ${testGapsCard(d.test_gaps || [])}`;

  $$(".vchart", page).forEach(wireTips);
  bindSource(page, app, ctx);
  const pageLink = (x) => x.folder ? `<a href="#/disc/map/${encodeURIComponent(x.folder)}">${esc(x.name || x.folder)}</a>` : esc(x.name || "—");
  const lists = {
    gaps: { rows: d.gaps, empty: "No page has gaps.", cols: [
      { label: "Page", html: pageLink },
      { label: "Actions not tried", cls: "num", value: (g) => n(g.actions_not_tried) },
      { label: "States not explored", cls: "num", value: (g) => n(g.states_not_explored) },
      { label: "Stopped by", value: (g) => Object.entries(g.why || {}).map(([k, c]) => `${limitName(k)} (${n(c)})`).join(", ") || "—" },
      { label: "Passes", cls: "num", value: (g) => g.passes ?? "—" },
    ] },
    failed: { rows: d.failed, empty: "No page failed.", cols: [
      { label: "Page", html: pageLink },
      { label: "Why", html: (f) => `<span title="${esc(f.error || "")}">${esc(f.error_text || f.error || "—")}</span>` },
      { label: "On a rerun", html: (f) => f.site_broken ? '<span class="vkey"><i class="vsw broken"></i>fails again</span>' : '<span class="vkey"><i class="vsw pending"></i>retried</span>' },
    ] },
  };
  let current = "gaps";
  // one list at a time (gaps or failed pages), its pages and its empty words from the shared list block
  const block = listBlock($("[data-listbox]", page), {
    key: PAGE_KEY, columns: () => lists[current].cols, pagerSlot: $("[data-lpager]", page),
    empty: () => lists[current].empty,
    onState: (st) => { $("[data-lpager-bar]", page).hidden = !st.rows.length; },
  });
  $$("[data-list]", page).forEach((b) => b.addEventListener("click", () => {
    current = b.dataset.list;
    $$("[data-list]", page).forEach((x) => x.classList.toggle("on", x === b));
    block.setRows(lists[current].rows, 0);
  }));
  block.setRows(lists[current].rows, 0);

  const btn = $("[data-continue]", page);
  if (btn) btn.addEventListener("click", () => continueCrawl(btn, app, d));
}

function bindSource(page, app, ctx) {
  const sel = $("[data-source]", page);
  if (sel) sel.addEventListener("change", () => { storage(sourceKey(app), sel.value); location.hash = "#/disc/coverage"; completenessPage(page, ctx); });
}

async function continueCrawl(btn, app, d) {
  const last = d.last_job;
  const o = last.options || {};
  const parts = [d.gaps.length ? `continues the ${plural(d.gaps.length, "page")} with gaps` : "",
    d.deeper ? `continues ${plural(d.deeper, "page")} to the raised max_depth` : "",
    d.failed.length ? `crawls the ${plural(d.failed.length, "failed page")} again` : "",
    d.left_by_time ? `crawls the ${plural(d.left_by_time, "page")} the time limit left` : ""].filter(Boolean);
  // Max depth and minutes per page for this run: the last crawl's, changeable here (empty: the crawl config).
  let specs = {};
  try { specs = Object.fromEntries((await api("/api/agents")).agents.find((a) => a.id === "crawler").params.map((p) => [p.key, p])); }
  catch (e) { /* the inputs keep no range */ }
  const limits = await new Promise((resolve) => {
    const dlg = dialog(`<h2>Continue the crawl</h2>
      <p>Continue the crawl of ${esc(d.source.id)}? It reuses the pages already crawled, ${esc(parts.join(", ") || "and crawls what is left")}.
        Same settings as the last crawl (${esc(last.mode || "site")}${last.env ? `, ${esc(last.env)}` : ""}${o.workers ? `, ${esc(o.workers)} workers` : ""}${o.max_hours ? `, at most ${esc(o.max_hours)} h` : ""}).</p>
      <div class="toolbar">
        <label title="Actions in from a page as opened. A higher value continues finished pages whose states below it are not explored">Max depth
          <input data-depth type="number" ${rangeAttrs(specs.max_depth)} value="${esc(o.max_depth ?? "")}" placeholder="config" style="width:80px"></label>
        <label title="Time a page is crawled">Minutes per page
          <input data-minutes type="number" ${rangeAttrs(specs.max_minutes_per_page)} value="${esc(o.max_minutes_per_page ?? "")}" placeholder="config" style="width:90px"></label>
        <label title="States recorded on a page. A higher value continues pages that stopped at the states limit">States per page
          <input data-states type="number" ${rangeAttrs(specs.max_states_per_page)} value="${esc(o.max_states_per_page ?? "")}" placeholder="config" style="width:80px"></label></div>
      <p class="muted small">For this run only: the crawl config (Crawl configuration) is not changed. Empty uses the config.</p>
      <div class="toolbar"><button class="btn primary" data-ok>Continue the crawl</button><button class="btn" data-close>Cancel</button></div>`);
    $("[data-ok]", dlg.el).addEventListener("click", () => {
      const value = (sel) => $(sel, dlg.el).value.trim();
      dlg.close();
      resolve({ max_depth: value("[data-depth]"), max_minutes_per_page: value("[data-minutes]"), max_states_per_page: value("[data-states]") });
    });
    $$("[data-close]", dlg.el).forEach((b) => b.addEventListener("click", () => resolve(null)));
  });
  if (!limits) return;
  const body = { app, env: last.env, mode: last.mode || "site", headed: !!o.headed };
  if (limits.max_depth !== "") body.max_depth = Number(limits.max_depth);
  if (limits.max_minutes_per_page !== "") body.max_minutes_per_page = Number(limits.max_minutes_per_page);
  if (limits.max_states_per_page !== "") body.max_states_per_page = Number(limits.max_states_per_page);
  if (last.page) body.page = last.page;
  if (last.identity) body.identity = last.identity;
  if (o.workers) body.workers = String(o.workers);
  if (o.max_hours) body.max_hours = Number(o.max_hours);
  if (o.rounds) body.rounds = Number(o.rounds);
  btn.disabled = true;
  try {
    const res = await api("/api/crawl", { method: "POST", body });
    toast("Crawl queued: it continues where the last one stopped", "ok");
    document.dispatchEvent(new CustomEvent("qeip:jobs-changed"));
    location.hash = `#/disc/crawl/${res.jobs[0]}`;
  } catch (e) { btn.disabled = false; toast(errorText(e), "bad"); }
}
