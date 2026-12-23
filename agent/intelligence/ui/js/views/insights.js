// Insights: application KPIs (4.6.1), the intelligence feed (4.6.2) (solution measures are on Build > Build trend). Every number opens the rows behind it.

import { api, esc, pill, ago, when, table, errorText, $, $$ } from "../ui.js";
import { refreshLive } from "../live.js";

const TABS = [["summary", "Summary"], ["flows", "Flows"], ["coverage", "Coverage"], ["tests", "Tests"]];
const HEALTH = [["passing", "Passing", "var(--ok)"], ["flaky", "Flaky", "var(--warn)"], ["failing", "Failing", "var(--bad)"], ["untested", "Untested", "var(--idle)"]];
const pctText = (v) => (v == null ? "—" : `${v}%`);

function delta(v, unit = "", goodUp = true) {
  if (v == null || v === 0) return "";
  const up = v > 0;
  return `<div class="d ${(up === goodUp) ? "up" : "down"}">${up ? "+" : "−"}${Math.abs(v)}${unit} since the last change</div>`;
}

function feedList(items, { compact = false } = {}) {
  if (!items.length) return `<div class="empty">Nothing yet: events appear as crawls, builds, runs, scans and recordings finish.</div>`;
  return `<div class="feed">${items.map((i) => `<div class="item"><span class="sev ${esc(i.severity)}" title="${esc(i.severity)}"></span>
    <div>${i.link ? `<a href="${esc(i.link)}">${esc(i.title)}</a>` : esc(i.title)}${i.count > 1 ? ` <span class="badge" title="The same line, ${i.count} times">&times;${i.count}</span>` : ""}
      ${i.detail && !compact ? `<div class="small muted">${esc(i.detail)}</div>` : ""}
      ${!compact && i.app ? `<span class="badge">${esc(i.app)}</span>` : ""}</div>
    <span class="when" title="${esc(when(i.ts))}">${esc(ago(i.ts))}</span></div>`).join("")}</div>`;
}

// ---------------- application KPIs (4.6.1) ----------------

export async function appKpis(page, ctx, rest) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  const tab = TABS.some(([t]) => t === rest) ? rest : "summary";
  page.innerHTML = `<h1>Application KPIs</h1><p class="sub">${esc(app)}: from its crawl, its tests' latest runs and the ledger</p><span class="spin"></span>`;
  let k;
  try { k = await api(`/api/kpis/${encodeURIComponent(app)}`); }
  catch (e) { page.innerHTML += `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const v = k.values, d = k.delta, r = k.rows, ev = k.evidence;
  const tabs = `<div class="tabs">${TABS.map(([t, l]) => `<a href="#/ins/appkpi/${t}" class="${t === tab ? "on" : ""}">${esc(l)}</a>`).join("")}</div>`;
  const crawlFresh = ev.crawl.source ? `crawl ${esc(ev.crawl.source)} · ${esc(ago(ev.crawl.at))}` : "no crawl yet";
  const runFresh = ev.runs_at ? `latest runs · ${esc(ago(ev.runs_at))}${ev.run_modes.includes("dry") ? " (dry runs included)" : ""}` : "no runs yet";
  const rebuild = Object.keys(k.rebuild || {});
  let body = "";

  if (tab === "summary") {
    const total = HEALTH.reduce((n, [key]) => n + (v[key] || 0), 0);
    let at = 0;
    const stops = HEALTH.map(([key, , color]) => {
      const share = total ? (100 * (v[key] || 0)) / total : 0;
      const seg = `${color} ${at}% ${at + share}%`;
      at += share;
      return seg;
    }).join(", ");
    const feed = await api(`/api/feed?app=${encodeURIComponent(app)}&limit=8`).catch(() => ({ items: [] }));
    body = `<div class="grid g4">
        ${ev.crawl.source ? `<a class="card kpi" href="#/disc/map"><div class="l">States discovered</div><div class="v">${v.states ?? "—"}</div>${delta(d.states)}
          <div class="small muted">${v.pages ?? "—"} pages</div><div class="f">${crawlFresh}</div></a>`
        : `<a class="card kpi" data-no-crawl href="#/disc/crawl"><div class="l">States discovered</div><div class="v small">Not crawled yet</div>
          <div class="small muted">Nothing is known about this application's pages.</div><div class="f"><b>Crawl this application</b></div></a>`}
        ${v.flows ? `<a class="card kpi" href="#/ins/appkpi/flows"><div class="l">Flows</div><div class="v">${v.flows}</div>${delta(d.flows)}
          <div class="small muted">journeys the crawler follows</div><div class="f">crawl config and recordings</div></a>`
        : `<a class="card kpi" data-no-journeys href="#/disc/recorder"><div class="l">Flows</div><div class="v small">No journeys defined</div>
          <div class="small muted">A journey is a path the crawler follows.</div><div class="f"><b>Record a journey</b></div></a>`}
        <a class="card kpi" href="#/ins/appkpi/tests"><div class="l">Tests passed (latest run of each)</div><div class="v">${v.tests_run ? `${v.tests_passed} of ${v.tests_run}` : "—"}</div>
          <div class="small">Step rate ${pctText(v.pass_rate)}${delta(d.pass_rate, " pts")}${v.not_run_steps ? ` · ${v.not_run_steps} steps NOT RUN${v.stopped_early ? ` (${v.stopped_early} ${v.stopped_early === 1 ? "test" : "tests"} stopped early)` : ""}` : ""}</div>
          <div class="small muted">${esc(k.run_basis)}; step rate = PASS steps / executed steps</div><div class="f">${runFresh}</div></a>
        ${ev.crawl.source ? `<a class="card kpi" href="#/ins/appkpi/coverage"><div class="l">Automation coverage</div><div class="v">${pctText(v.coverage)}</div>${delta(d.coverage, " pts")}
          <div class="small muted">states on a built test's route</div><div class="f">${crawlFresh}</div></a>`
        : `<a class="card kpi" data-no-crawl href="#/disc/crawl"><div class="l">Automation coverage</div><div class="v small">Not crawled yet</div>
          <div class="small muted">Coverage is measured against the crawl.</div><div class="f"><b>Crawl this application</b></div></a>`}
      </div>
      ${k.routes_older_crawl && k.routes_older_crawl.note ? `<div class="note warn" style="margin-top:12px">${esc(k.routes_older_crawl.note)}: ${k.routes_older_crawl.tests.map((t) => esc(t)).join(", ")}.</div>` : ""}
      ${rebuild.length ? `<div class="note warn" style="margin-top:12px">Needs rebuild: ${rebuild.map((t) => esc(t)).join(", ")}: a page on their route changed since their build (<a href="#/disc/scan">Scan one page</a>).</div>` : ""}
      <div class="grid g2" style="margin-top:12px">
        <div class="card"><h2>Top flows by coverage</h2>
          ${r.flows.length ? r.flows.slice(0, 6).map((f) => `<div class="frow"><a href="#/ins/appkpi/flows" title="${esc(f.source)}">${esc(f.flow)}</a>
            <div class="bar"><i style="width:${f.coverage || 0}%"></i></div><b>${pctText(f.coverage)}</b></div>`).join("")
            : '<div class="empty">No journeys: add one to the crawl config, or record a flow (Discovery › Recorder).</div>'}
          <p class="small muted">Coverage = the flow's crawled pages that a built test's route passes through.</p></div>
        <div class="card"><h2>Test health</h2><div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">
          <div class="donut" style="background:${total ? `conic-gradient(${stops})` : "var(--line)"}"><div>${total ? `${Math.round((100 * v.passing) / total)}%` : "—"}</div></div>
          <div class="legend">${HEALTH.map(([key, label, color]) => `<a href="#/ins/appkpi/tests"><i class="dot" style="background:${color}"></i>${label}: ${v[key]}</a>`).join("")}</div></div>
          <p class="small muted">Flaky = a pass and a failure among its last 5 runs since its last build.</p>
          <h3 style="margin-top:14px">Intelligence feed</h3>${feedList(feed.items, { compact: true })}
          <p class="small"><a href="#/ins/feed">All events →</a></p></div>
      </div>
      ${k.trend.length > 1 ? `<div class="card" style="margin-top:12px"><h2>How the numbers moved</h2>${table([
        { label: "When", cls: "nowrap", value: (h) => when(h.at) }, { label: "States", value: (h) => h.states ?? "—" },
        { label: "Pass rate", value: (h) => pctText(h.pass_rate) }, { label: "Coverage", value: (h) => pctText(h.coverage) },
        { label: "Passing", value: (h) => h.passing ?? "—" }, { label: "Failing", value: (h) => h.failing ?? "—" },
      ], [...k.trend].reverse().slice(0, 10))}</div>` : ""}`;
  } else if (tab === "flows") {
    body = `<div class="card">${table([
      { label: "Flow", html: (f) => `<b>${esc(f.flow)}</b><div class="small muted">${esc(f.source)}</div>` },
      { label: "Checkpoints", value: (f) => f.checkpoints ?? "—" },
      { label: "Pages crawled", value: (f) => f.pages_crawled },
      { label: "On test routes", value: (f) => f.pages_on_test_routes },
      { label: "Coverage", html: (f) => `<div class="frow" style="grid-template-columns:140px 52px"><div class="bar"><i style="width:${f.coverage || 0}%"></i></div><b>${pctText(f.coverage)}</b></div>` },
      { label: "Pages", html: (f) => f.pages.map((p) => `<a href="#/disc/map/${encodeURIComponent(p.folder)}">${esc(p.folder)}</a>${p.tests.length ? ` <span class="small muted">(${p.tests.map(esc).join(", ")})</span>` : ""}`).join("<br>") || '<span class="muted small">not crawled yet</span>' },
    ], r.flows, { empty: "No journeys yet." })}
      <p class="small muted">A flow is a journey the crawler follows: the journeys of the crawl configuration and each recording. Its pages are the checkpoints it crawled.</p></div>`;
  } else if (tab === "coverage") {
    body = `<div class="card"><h2>By page type</h2>${table([
      { label: "Page type", value: (t) => t.type }, { label: "Pages", value: (t) => t.pages },
      { label: "States", value: (t) => t.states }, { label: "States on test routes", value: (t) => t.covered },
      { label: "Pages with tests", value: (t) => t.pages_with_tests }, { label: "Coverage", value: (t) => pctText(t.coverage) },
    ], r.page_types.slice(0, 60), { empty: "No crawl yet." })}
      ${r.page_types.length > 60 ? `<p class="small muted">${r.page_types.length - 60} more page types, all without tests.</p>` : ""}</div>
      <div class="card"><h2>States on test routes (${r.covered.length})</h2>${table([
        { label: "Page", html: (c) => `<a href="#/disc/map/${encodeURIComponent(c.page)}">${esc(c.page)}</a>${c.snapshot ? ' <span class="badge">test-run snapshot</span>' : c.in_crawl ? "" : ' <span class="badge">not in this crawl</span>'}${c.carried_from ? ' <span class="badge">carried over (page renamed)</span>' : ""}` },
        { label: "State", value: (c) => c.state }, { label: "Tests", html: (c) => c.tests.map((t) => `<a href="#/exec/results/${encodeURIComponent(t)}">${esc(t)}</a>`).join(", ") },
      ], r.covered, { empty: "No built test has a route through the crawl yet." })}
      <p class="small muted">Coverage counts the states a test's route passes through (run_report.json crawl_route): evidence of what the tests touch, not of what they verify.</p></div>`;
  } else {
    body = `<div class="card"><h2>Health</h2>${table([
      { label: "Test", html: (t) => `<a href="#/exec/results/${encodeURIComponent(t.test)}">${esc(t.test)}</a>` },
      { label: "Health", html: (t) => `<i class="dot" style="background:${(HEALTH.find(([h]) => h === t.state) || [])[2]}"></i>${esc(t.state)}` },
      { label: "Latest result", html: (t) => t.result ? `${pill(t.result)} <span class="small muted">${esc(t.mode || "")} · ${esc(ago(t.at))}</span>` : "—" },
      { label: "Built", html: (t) => t.built ? pill("BUILT") : '<span class="badge">no</span>' },
      { label: "Runs since its last build (ledger)", html: (t) => t.recent.length ? t.recent.map((x) => `<a href="#/exec/runs/${esc(x.job)}" title="${esc(when(x.at))}">${pill(x.status)}</a>`).join(" ") : '<span class="muted small">none in the platform</span>' },
    ], r.health, { empty: "No test names this application's URL." })}</div>
      <div class="card"><h2>Tests passed: ${v.tests_run ? `${v.tests_passed} of ${v.tests_run}` : "—"} · step rate ${pctText(v.pass_rate)}</h2>${table([
        { label: "Test", value: (t) => t.test }, { label: "Result", html: (t) => pill(t.result) },
        { label: "PASS steps", value: (t) => t.passed }, { label: "Executed steps", value: (t) => t.executed }, { label: "NOT RUN steps", value: (t) => t.not_run ? `${t.not_run} (stopped early)` : "—" },
        { label: "Mode", value: (t) => t.mode || "—" }, { label: "When", value: (t) => when(t.at) },
      ], r.pass_rate, { empty: "No runs yet." })}
      <p class="small muted">Steps: ${Object.entries(r.steps).map(([s, n]) => `${pill(s)} ${n}`).join(" ") || "—"} (executed = PASS, FAIL, WARN).</p></div>`;
  }
  page.innerHTML = `<h1>Application KPIs</h1><p class="sub">${esc(app)}: from its crawl, its tests' latest runs and the ledger · computed ${esc(ago(k.at))}</p>${tabs}${body}`;
}

// ---------------- intelligence feed (4.6.2) ----------------

export async function feedPage(page, ctx) {
  const state = { scope: ctx.app ? "app" : "all", severity: "", kind: "", items: [], more: false };
  page.innerHTML = `<h1>Intelligence feed</h1><p class="sub">What happened across crawls, builds, runs, scans and recordings, and what changed because of it</p>
    <div class="card noprint"><div class="toolbar">
      <label>Applications<select data-scope><option value="app">${esc(ctx.app || "active application")}</option><option value="all">all</option></select></label>
      <label>At least<select data-sev><option value="">info</option><option value="warn">warning</option><option value="error">error</option></select></label>
      <label>Kind<select data-kind><option value="">all</option></select></label>
      <button class="btn sm right" data-refresh>Refresh</button></div></div>
    <div class="card"><div data-list><span class="spin"></span></div>
      <div class="toolbar" style="margin-top:8px"><button class="btn" data-more hidden>Older events</button></div></div>
    <p class="small muted">Derived items: a test that broke (passed in the run before, fails now) or passes again, a crawl that found more or fewer states than the one before into the same output, a KPI that moved by 1 point or more, tests whose route passes through a page changed since their build.</p>`;
  $("[data-scope]", page).value = state.scope;

  async function load(append = false) {
    const q = new URLSearchParams({ limit: 50 });
    if (state.scope === "app" && ctx.app) q.set("app", ctx.app);
    if (state.severity) q.set("severity", state.severity);
    if (state.kind) q.set("kind", state.kind);
    if (append && state.items.length) q.set("before", state.items[state.items.length - 1].ts);
    const d = await api(`/api/feed?${q}`);
    state.items = append ? state.items.concat(d.items) : d.items;
    $("[data-list]", page).innerHTML = feedList(state.items);
    $("[data-more]", page).hidden = !d.more;
    const kinds = $("[data-kind]", page);
    if (!append && !state.kind) kinds.innerHTML = `<option value="">all</option>${d.kinds.map((k) => `<option value="${esc(k)}">${esc((d.kind_words || {})[k] || k)}</option>`).join("")}`;
  }
  $("[data-scope]", page).addEventListener("change", (e) => { state.scope = e.target.value; state.kind = ""; load(); });
  $("[data-sev]", page).addEventListener("change", (e) => { state.severity = e.target.value; load(); });
  $("[data-kind]", page).addEventListener("change", (e) => { state.kind = e.target.value; load(); });
  $("[data-refresh]", page).addEventListener("click", () => load());
  $("[data-more]", page).addEventListener("click", () => load(true));
  await load();
  // the live stream tells of new feed events; every 15 s without it; not while the person reads further down (FEA-14)
  return refreshLive(() => load(), 15000, { jobs: false, notices: true, when: () => !state.items.length || window.scrollY < 200 });
}
