// Elements, seen from two sides (one service, qeip/elements.py):
//   Application Discovery › Element catalog (4.3.4) - what the crawl recorded per page, and which tests use it
//   Application Discovery › Crawl health and locators, Locators tab (4.4.4) - the tests' locators, their issues and proposed fixes

import { textMatch, listBlock } from "../list.js";
import { api, esc, pill, when, table, toast, errorText, confirmDialog, dialog, storage, urlState, pageOffset,
  pageNumber, $, $$, forApp } from "../ui.js";
import { jobLink } from "./jobs.js";

const enc = encodeURIComponent;
const RUNS_SHOWN = 3;      // run results shown per locator, here and in the element catalog
const STATUS = { failing: "FAIL", ambiguous: "WARN", not_located: "FAIL", data_template: "WARN", fragile: "WARN", healthy: "OK", no_evidence: "SKIP" };
const statusPill = (s, labels) => `<span title="${esc(labels[s] || s)}">${pill(STATUS[s] || s)}</span> <span class="small">${esc(labels[s] || (s === "healthy" ? "Healthy" : s === "no_evidence" ? "No evidence" : s))}</span>`;
const MARKS = { PASS: ["P", "passed"], FAIL: ["F", "failed"], ERROR: ["E", "error"], TIMEOUT: ["T", "timed out"],
  NOT_RUN: ["NR", "NOT RUN: the run stopped before this step"], NOT_BUILT: ["NB", "NOT BUILT: the step could not be built into the script"], SKIP: ["S", "skipped"] };
const HISTORY_LEGEND = "One mark per job, its worst result, newest first. P passed, F failed, NR NOT RUN (the run stopped before the step), NB NOT BUILT (the step was never built into the script).";
const history = (h) => h.length ? h.slice(0, RUNS_SHOWN).map((r) => { const m = MARKS[r.result] || [String(r.result)[0], String(r.result)];
  return `<span title="${esc(m[1])} · ${esc(r.test)} · ${esc(when(r.at))}" class="st ${esc(r.result)}" style="padding:0 5px">${esc(m[0])}</span>`; }).join(" ") : '<span class="muted small">no runs</span>';

// ---------------- 4.4.4 locator health ----------------

export async function health(page, ctx, rest) {
  page.innerHTML = `<h2>Locators</h2><p class="sub">The built tests' locators: what breaks, why, and a fix from the crawl</p><span class="spin"></span>`;
  let d = await api(forApp("/api/elements/locators"));
  render();

  // Approve or Save: a selector a person wrote by hand in the published file is replaced only after asking.
  async function writeFix(body, loc) {
    try { return await api(forApp("/api/elements/fixes"), { method: "POST", body }); }
    catch (e) {
      if (!(e && e.status === 409 && e.detail && e.detail.hand_edited)) throw e;
      if (!(await confirmDialog(`The published file for ${loc.name} on page ${loc.page} has a selector written by hand: ${e.detail.running}. Replace it with ${body.selector}? Revert puts yours back.`, "Replace"))) return null;
      return await api(forApp("/api/elements/fixes"), { method: "POST", body: { ...body, replace_hand_edit: true } });
    }
  }

  function render() {
    const c = d.counts;
    const shown = d.locators;
    page.innerHTML = `<h2>Locators</h2><p class="sub">The built tests' locators: what breaks, why, and a fix from the crawl</p>
      <div class="grid g4">
        <div class="card kpi"><div class="l">Failing at run time</div><div class="v">${c.failing || 0}</div><div class="small muted">${c.not_located || 0} not located at build</div></div>
        <div class="card kpi"><div class="l">Not unique on their page type</div><div class="v">${c.ambiguous || 0}</div><div class="small muted">${c.data_template || 0} data templates fit nothing</div></div>
        <div class="card kpi"><div class="l">Fragile selectors</div><div class="v">${c.fragile || 0}</div><div class="small muted">position-based (css path, xpath)</div></div>
        <div class="card kpi"><div class="l">Healthy</div><div class="v">${c.healthy || 0}</div><div class="small muted">of ${d.locators.length} locators; ${c.no_evidence || 0} with no evidence</div></div>
      </div>
      <p class="small muted" data-evidence>${d.crawl ? `Evidence: the latest crawl of this application, <b>${esc(d.crawl.id)}</b>, ${when(d.crawl.at)}.` : "Evidence: the page-type check of each build and run results (pick an application to check against its latest crawl)."} A locator never checked against a crawl or run shows “No evidence”, not “Healthy”.</p>
      ${d.fixes.length ? `<div class="card" style="margin-top:12px"><h2 style="margin-top:0">Approved fixes (${d.fixes.length})</h2>${table([
        { label: "Locator", html: (f) => `<span class="mono">${esc(f.page)} › ${esc(f.name)}</span>` },
        { label: "Was", html: (f) => `<code>${esc(f.before || f.was)}</code>${f.hand_edit_replaced ? ' <span class="badge">edited by hand</span>' : ""}` },
        { label: "Now", html: (f) => `<code>${esc(f.selector)}</code>${f.manual ? ' <span class="badge">edited by hand</span>' : ""}` },
        { label: "Approved", cls: "nowrap", value: (f) => when(f.approved_at) },
        { label: "", html: (f) => `<button data-perm="build.assets" class="btn sm" data-revert="${esc(f.key)}">Revert</button>` }], d.fixes)}
        <p class="muted small">Written into the published page resource (where builds publish) and again after every build, until a build chooses another selector itself.</p></div>` : ""}
      <div class="card" style="margin-top:12px">${table([
        { label: "Locator", html: (r) => `<a href="#" data-key="${esc(r.key)}"><span class="mono">${esc(r.page)} › ${esc(r.name)}</span></a>${r.fix ? ' <span class="badge file">fixed</span>' : ""}` },
        { label: "Selector", html: (r) => `<code class="small">${esc(r.selector)}</code>${r.kind ? ` <span class="muted small">${esc(r.kind)}</span>` : ""}${r.hand_edited ? ` <span class="badge" title="${esc("The published file holds this selector, written by hand; the build chose " + r.build_selector)}">edited by hand</span>` : ""}${r.running_error ? ` <span class="muted small" title="${esc(r.running_error)}">(file not read)</span>` : ""}` },
        { label: "Health", html: (r) => statusPill(r.status, d.labels) },
        { label: "Tests", value: (r) => r.tests.join(", ") },
        { label: `Runs (last ${RUNS_SHOWN})`, title: HISTORY_LEGEND, html: (r) => history(r.history) },
        { label: "Page type check", html: (r) => r.check ? (r.template
          ? `<span class="small">fits on ${r.check.values}/${r.check.scans} scans</span>`
          : `<span class="small">unique ${r.check.unique}/${r.check.scans}${r.check.ambiguous && r.check.ambiguous.length ? `, ambiguous ${r.check.ambiguous.length}` : ""}</span>`) : "—" },
      ], shown, { sortParam: "sort", columns: "locators" })}
      <p class="muted small">Health comes from the last build and run of each test: a run failure that names the locator, the page-type check of the build
      (is the selector unique on every crawled page of its type?), NO_MATCH at build, and position-based selectors.</p></div>
      <div data-detail></div>`;
    $$("[data-key]", page).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); detail(a.dataset.key); }));
    $$("[data-revert]", page).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog("Put the build's selector back?", "Revert"))) return;
      try { d = await api(forApp("/api/elements/fixes/revert"), { method: "POST", body: { key: b.dataset.revert } }); toast("Reverted", "ok"); render(); }
      catch (e) { toast(errorText(e), "bad"); }
    }));
    const wanted = rest || null;
    if (wanted) { rest = null; detail(wanted); }
  }

  async function detail(key) {
    const box = $("[data-detail]", page);
    box.innerHTML = `<div class="card"><span class="spin"></span> Counting the candidates on every crawled page of the locator's type…</div>`;
    box.scrollIntoView({ behavior: "smooth" });
    let p;
    try { p = await api(forApp(`/api/elements/proposals?key=${enc(key)}`)); }
    catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    const loc = p.locator;
    const cur = p.current;
    box.innerHTML = `<div class="card"><h2 style="margin-top:0"><span class="mono">${esc(loc.page)} › ${esc(loc.name)}</span></h2>
      <p>${statusPill(loc.status, d.labels)}</p>
      ${loc.issues.length ? `<ul>${loc.issues.map((i) => `<li><b>${esc(d.labels[i.kind] || i.kind)}:</b> ${esc(i.detail)}${i.job && i.job_kind ? ` <a href="${esc(jobLink(i.job_kind, i.job))}">Open the run</a>` : ""}</li>`).join("")}</ul>` : ""}
      ${p.element ? `<p class="small">Element recorded by the crawl: <b>${esc(p.element.role || p.element.tag || "")}</b> “${esc(p.element.name)}”
        ${p.element.section ? `in ${esc(p.element.section)}` : ""} <span class="muted">(${esc(p.element.key)}${p.scan ? `, ${esc(p.scan)}` : ""})</span></p>` : ""}
      <p class="small">Used by: ${loc.uses.map((u) => `${esc(u.test)} step ${esc(u.label)} (${esc(u.keyword)}) ${u.run ? pill(u.run) : ""}`).join(" · ")}</p>
      ${p.note ? `<div class="note warn">${esc(p.note)}</div>` : ""}
      ${cur ? `<h3>Proposed selectors</h3><p class="small muted">Each one counted on ${cur.scans} crawled scans of page type “${esc(cur.type || "?")}”.
        Today's selector: unique on ${cur.unique}, ambiguous on ${cur.ambiguous}, absent on ${cur.absent}.</p>
      ${table([
        { label: "Selector", html: (c) => `<code>${esc(c.selector)}</code>${c.selector === p.recommended ? ' <span class="badge file">recommended</span>' : ""}` },
        { label: "Kind", value: (c) => c.kind + (c.fragile ? " (fragile)" : "") },
        { label: "Unique", cls: "num", value: (c) => c.unique },
        { label: "Ambiguous", cls: "num", value: (c) => c.ambiguous },
        { label: "Absent", cls: "num", value: (c) => c.absent },
        { label: "", html: (c) => `<button data-perm="build.assets" class="btn sm ${c.selector === p.recommended ? "primary" : ""}" data-approve="${esc(c.selector)}">Approve</button>` }],
        p.candidates, { empty: "No other recorded selector for this element." })}
      <p class="muted small">Unique: the selector finds exactly this one element there. Ambiguous: several elements. Absent: the page type's page has no such element (often normal).
      Approving writes the selector into the published resource; the next run uses it, and it is kept after rebuilds.</p>` : ""}
      ${loc.template ? "" : `<h3>Edit the selector yourself</h3>
      <p class="small muted">Type any selector the framework's browser steps take (e.g. <code>#save</code>, <code>role=button[name="Save"]</code>, <code>text=Save</code>, <code>css=…</code>, <code>xpath=…</code>).
        Check counts it on the crawled pages of this page type, as the proposals are; Save writes it like an approved fix (Revert puts the build's selector back).</p>
      <div class="toolbar"><input data-manual value="${esc((d.fixes.find((f) => f.key === key) || {}).selector || loc.selector)}" style="flex:1;min-width:280px" class="mono" spellcheck="false">
        <button class="btn" data-manual-check>Check</button><button data-perm="build.assets" class="btn primary" data-manual-save>Save</button></div>
      <div data-manual-result class="small" style="margin-top:6px"></div>`}</div>`;
    const manualCheck = async () => {
      const out = $("[data-manual-result]", box);
      out.innerHTML = `<span class="spin"></span> Counting on the crawled pages…`;
      try {
        const c = await api("/api/elements/check-selector", { method: "POST", body: { key, selector: $("[data-manual]", box).value } });
        const verdict = c.ambiguous ? '<span class="bad-text">matches several elements on some pages</span>'
          : c.unique ? '<span style="color:var(--ok-text)">finds exactly one element where it is present</span>' : '<span class="bad-text">found on no crawled page of this type</span>';
        out.innerHTML = `Unique on ${c.unique}, ambiguous on ${c.ambiguous}, absent on ${c.absent} of ${c.scans} crawled scans of “${esc(c.type || "?")}”: ${verdict}${c.fragile ? " · position-based (fragile)" : ""}.`;
        return c;
      } catch (e) { out.innerHTML = `<span class="bad-text">${esc(errorText(e))}</span>`; return null; }
    };
    if (!loc.template) {
      $("[data-manual-check]", box).addEventListener("click", manualCheck);
      $("[data-manual-save]", box).addEventListener("click", async () => {
        const c = await manualCheck();
        if (!c) return;
        const warn = c.ambiguous || !c.unique ? " The check found a problem (above): the step may act on the wrong element or none." : "";
        if (!(await confirmDialog(`Use ${c.selector} for ${loc.name} on page ${loc.page}?${warn}`, "Save"))) return;
        try {
          const got = await writeFix({ key, selector: c.selector, manual: true }, loc);
          if (!got) return;
          d = got;
          toast(`${loc.name}: selector saved`, "ok");
          render();
        } catch (e) { toast(errorText(e), "bad"); }
      });
    }
    $$("[data-approve]", box).forEach((b) => b.addEventListener("click", async () => {
      if (!(await confirmDialog(`Use ${b.dataset.approve} for ${loc.name} on page ${loc.page}?`, "Approve"))) return;
      try {
        const got = await writeFix({ key, selector: b.dataset.approve }, loc);
        if (!got) return;
        d = got;
        toast(`${loc.name}: fix approved`, "ok");
        render();
      } catch (e) { toast(errorText(e), "bad"); }
    }));
  }
}

// ---------------- 4.3.4 element catalog ----------------

const STEPS_SHOWN = 3;
const SHOWN = { load: "on load", scroll: "after scrolling", late: "late" };
const SHOWN_TIP = "When the element appeared: on load (in the page as it loaded), after scrolling (loaded as the page " +
  "scrolled), late (a while after load). State: the crawled states it is in (the numbers in the application map).";
const FRAGILE_TIP = "Its best selector depends on the page layout (a css path or xpath): it breaks when the page changes.";

// The best selector's stability: fragile on a control (a test acting on it breaks) or on content (text, an image).
const stability = (i) => `${!i.fragile ? "" : i.control
  ? `<span class="badge" title="${esc(FRAGILE_TIP)}">fragile</span> `
  : `<span class="badge muted" title="${esc(FRAGILE_TIP)} Text or an image: tests seldom act on it.">fragile · content</span> `}<span class="small">${i.unique_selectors}/${i.selectors} unique</span>`;

// What a person sees of an element (agent/src/element_visibility.py); "visible" is not labelled.
const VISIBILITY_TIP = {
  small: "Under 10 px, but a real control or text (a carousel dot, an icon button, a superscript)",
  "not displayed": "0 px in every crawled state: in the page but not shown, such as a link of a menu the crawler did not open",
  "on focus": "An in-page link shown only when tabbed to (a skip link)",
  "screen reader": "Text for screen readers only (clipped to a pixel, or a live region): left out unless a test uses it",
  helper: "A site script's element no person uses (tiny, no visible text): left out unless a test uses it",
};
const visibility = (i) => VISIBILITY_TIP[i.visibility]
  ? ` <span class="muted small" title="${esc(VISIBILITY_TIP[i.visibility])}">${esc(i.visibility)}</span>` : "";

const elementName = (i) => `<b>${esc(i.role || i.tag || "")}</b> ${esc((i.name || "").slice(0, 120))}`;

// The element outlined on the state's full-page screenshot, scrolled to it.
function outline(i) {
  const b = i.box;
  const d = dialog(`<h2 style="margin-top:0">${elementName(i)}</h2>
    <p class="small muted">State ${esc(b.state)} of the crawl · ${b.w}×${b.h} px at ${b.x}, ${b.y}
      <span title="The scan measured it in the window; a scrolled state is placed on the whole page by the scroll found from the other elements">(placed from the scan)</span></p>
    <div data-shotbox style="position:relative;max-height:68vh;overflow:auto;border:1px solid var(--line);border-radius:8px">
      <img data-shotimg src="/api/image?path=${enc(b.shot)}&v=2" alt="state ${esc(b.state)}" style="display:block">
      <div data-ring style="position:absolute;border:3px solid #e5484d;border-radius:4px;box-shadow:0 0 0 9999px rgba(0,0,0,.28);pointer-events:none"></div></div>
    <div class="toolbar" style="margin-top:10px"><button class="btn" data-close>Close</button></div>`, { wide: true });
  const box = $("[data-shotbox]", d.el), img = $("[data-shotimg]", d.el), ring = $("[data-ring]", d.el);
  const place = () => {
    const scale = Math.min(1, box.clientWidth / img.naturalWidth);
    img.style.width = `${img.naturalWidth * scale}px`;
    Object.assign(ring.style, { left: `${b.x * scale - 4}px`, top: `${b.y * scale - 4}px`,
      width: `${b.w * scale + 8}px`, height: `${b.h * scale + 8}px` });
    box.scrollTop = Math.max(0, b.y * scale - box.clientHeight / 2);
    box.scrollLeft = Math.max(0, b.x * scale - box.clientWidth / 2);
  };
  if (img.complete && img.naturalWidth) place(); else img.addEventListener("load", place);
}

// The first STEPS_SHOWN steps, "+n more" (all of them in its tooltip).
function steps(list) {
  const more = list.length - STEPS_SHOWN;
  return `${esc(list.slice(0, STEPS_SHOWN).join(", "))}${more > 0 ? ` <span class="muted small" title="${esc(list.join(", "))}">+${more} more</span>` : ""}`;
}

const testOptions = (tests, chosen) => `<option value="">all tests</option>${tests.map((t) =>
  `<option value="${esc(t)}" ${t === chosen ? "selected" : ""}>${esc(t)}</option>`).join("")}`;

// A selector's stability as a number to sort by: fragile controls first, then fragile content, then by unique share.
const stable = (i) => (i.fragile ? (i.control ? 0 : 1) : 2) + (i.selectors ? i.unique_selectors / i.selectors / 10 : 0);

// The Show / Test / Role / Find filters of a tab, set from its state (kept in the address) and drawing it again.
function bindFilters(box, f, draw) {
  const pick = (sel, k) => {
    const el = $(sel, box);
    if (![...el.options].some((o) => o.value === f[k])) f[k] = el.options[0].value;      // an old link's value
    el.value = f[k];
    el.addEventListener("change", (e) => { f[k] = e.target.value; draw(0); });
  };
  pick("[data-filter]", "show");
  pick("[data-ftest]", "test");
  pick("[data-frole]", "role");
  let wait;
  $("[data-fq]", box).addEventListener("input", (e) => { clearTimeout(wait); wait = setTimeout(() => { f.q = e.target.value.trim(); draw(0); }, 200); });
}

// What a used element is, in plain words: a selector built from the step's value is a data template; else the crawled
// element's type (the server names it from its role, tag and input type); empty when no crawl recorded it.
const kindWords = (r) => (r.template ? "data template" : r.element_type || "");

// The columns of "Used by tests": the steps and runs of the chosen test only (test: "" for every test).
const usedColumns = (d, test) => [
  { label: "Page", cls: "c-sm", value: (r) => r.page },
  { label: "Element", cls: "c-m", sort: (r) => r.name, html: (r) => `<span class="mono small">${esc(r.name)}</span>` },
  { label: "Selector", cls: "c-l", sort: (r) => r.selector, html: (r) => `<code class="small">${esc(r.selector)}</code>` },
  { label: "Kind", cls: "c-xs", sort: (r) => kindWords(r), html: (r) => r.template || r.element_type ? esc(kindWords(r))
    : '<span class="muted" title="No crawl recorded this element, so its type is not known">-</span>' },
  { label: "Tests", cls: "c-s", value: (r) => r.tests.join(", ") },
  { label: "Steps", cls: "c-s", html: (r) => steps(r.uses.filter((u) => !test || u.test === test).map((u) => `${u.test}:${u.label}`)) },
  { label: "Health", cls: "c-ms", sort: (r) => r.status, title: "From the page-type check of each build and the run history of the steps that use the locator; open a status for the evidence and proposed fixes", html: (r) => `<a href="#/disc/health/locators/${enc(r.key)}">${statusPill(r.status, d.labels)}</a>` },
  { label: `Runs (last ${RUNS_SHOWN})`, cls: "c-s", title: HISTORY_LEGEND, html: (r) => history(r.history.filter((h) => !test || (h.tests || [h.test]).includes(test)).slice(0, RUNS_SHOWN)) }];

export async function catalog(page, ctx, rest) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  const source = storage(`qeip.mapsource.${app}`) || "";
  page.innerHTML = `<h1>Element catalog</h1><p class="sub">${esc(app)}: the elements the crawler recorded, and the ones the tests use</p>
    <div class="tabs"><a data-tab="used" class="${rest ? "" : "on"}">Used by tests</a><a data-tab="page" class="${rest ? "on" : ""}">Per crawled page</a><a data-tab="site">Across pages</a></div>
    <div data-pane="used" ${rest ? "hidden" : ""}><span class="spin"></span></div>
    <div data-pane="site" hidden></div>
    <div data-pane="page" ${rest ? "" : "hidden"}>
      <div class="toolbar noprint"><input data-q placeholder="search pages" size="28" aria-label="Search pages">
        <span class="muted small">or open one from the <a href="#/disc/map">application map</a></span></div>
      <div data-hits></div><div data-elements></div></div>`;
  $$(".tabs a[data-tab]", page).forEach((a) => a.addEventListener("click", () => {
    $$(".tabs a[data-tab]", page).forEach((x) => x.classList.toggle("on", x === a));
    $$("[data-pane]", page).forEach((p) => { p.hidden = p.dataset.pane !== a.dataset.tab; });
    if (a.dataset.tab === "site") showSite();
  }));

  // Used by tests: the same locators as Locator health, from the element side.
  {
    const pane = $("[data-pane='used']", page);
    const key = "qeip.catalog.rows.used";
    const { state: f, save } = urlState({ test: "", sort: "", page: "1" }, null, { prefix: "used." });
    let d = null;
    pane.innerHTML = `<div class="card fit"><div class="toolbar noprint"><label>Test<select data-test>${testOptions([], f.test)}</select></label><span data-pager></span></div>
      <div data-table></div></div>`;
    const list = listBlock($("[data-table]", pane), {
      key, columns: () => usedColumns(d, f.test), sort: f.sort, offset: pageOffset(f, key),
      load: async () => {
        d = await api(forApp("/api/elements/locators"));
        $("[data-test]", pane).innerHTML = testOptions([...new Set(d.locators.flatMap((r) => r.tests))].sort(), f.test);
        return d.locators;
      },
      onState: (st) => { f.sort = st.sort; f.page = pageNumber(st.offset, key); save(); },
      filter: (rows) => rows.filter((r) => !f.test || r.tests.includes(f.test)),
      empty: () => d.locators.length ? "No locator of this test." : "No built test yet.",
      tableOptions: { columns: "catalog.used" }, pagerSlot: $("[data-pager]", pane),
    });
    $("[data-test]", pane).addEventListener("change", (e) => { f.test = e.target.value; list.redraw(0); });
    list.reload();
  }

  let timer;
  $("[data-q]", page).addEventListener("input", (e) => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const q = e.target.value.trim();
      if (!q) { $("[data-hits]", page).innerHTML = ""; return; }
      const r = await api(`/api/elements/pages/${enc(app)}?${new URLSearchParams({ q, limit: 12, ...(source ? { source } : {}) })}`);
      $("[data-hits]", page).innerHTML = r.pages.length ? `<div class="toolbar" style="margin-top:8px">${r.pages.map((p) =>
        `<a class="btn sm" href="#/disc/elements/${enc(p.folder)}" title="${esc(p.type_name || "")}">${esc(p.display_name || p.name)}</a>`).join("")}${
        r.total > r.pages.length ? `<span class="small muted">${r.pages.length} of ${r.total}: type more to narrow</span>` : ""}</div>`
        : '<p class="muted small">No page matches.</p>';
    }, 250);
  });
  if (rest) showPage(rest);

  async function showPage(folder) {
    const box = $("[data-elements]", page);
    box.innerHTML = '<span class="spin"></span>';
    let d;
    try { d = await api(`/api/elements/page/${enc(app)}/${enc(folder)}${source ? `?source=${enc(source)}` : ""}`); }
    catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    const s = d.summary;
    const key = "qeip.catalog.rows.page";
    const { state: f, save } = urlState({ show: "all", test: "", role: "", q: "", unseen: "", nofragile: "", sort: "", page: "1" }, null,
      { prefix: "page." });
    const usedBy = (i) => i.used_by.map((u) => u.here
      ? `<a href="#/disc/health/locators/${enc(u.key)}">${esc(u.name)}</a> <span class="muted small">(${esc(u.tests.join(", "))})</span>`
      : `<span class="muted small" title="A locator of page ${esc(u.page)} with the same selector: no step of its tests was bound to this page">same selector as
         <a href="#/disc/health/locators/${enc(u.key)}">${esc(u.page)} › ${esc(u.name)}</a></span>`).join("<br>") || '<span class="muted small">unused</span>';
    const columns = [
      { label: "Element", cls: "c-l", sort: (i) => i.name, html: (i) => `${elementName(i)}${visibility(i)}${
        i.box ? ` <a href="#" class="small noprint" data-box="${esc(i.key)}" title="Outline it on the screenshot of state ${esc(i.box.state)}">show</a>` : ""}` },
      { label: "Best selector", cls: "c-l", sort: (i) => i.best || "", html: (i) => i.best ? `<code class="small">${esc(i.best)}</code> <span class="muted small">${esc(i.best_kind || "")}</span>` : '<span class="muted small">none usable</span>' },
      { label: "Stability", cls: "c-s", sort: stable, html: stability },
      { label: "Shown", cls: "c-ms", title: SHOWN_TIP, value: (i) => `${SHOWN[i.reason] || i.rendering || "—"}${i.states.length ? ` · state ${i.states.slice(0, 6).join(", ")}${i.states.length > 6 ? "…" : ""}` : ""}` },
      { label: "Used by", cls: "c-l", sort: (i) => i.used_by.length, html: usedBy },
    ];
    let list;
    const draw = (at = 0) => list.redraw(at);
    box.innerHTML = `<p style="margin:8px 0"><b style="font-size:16px">${esc(d.display_name || folder)}</b>
        ${d.display_name ? `<span class="muted small mono">${esc(folder)}</span>` : ""}
        <a class="small" href="#/disc/map/${enc(folder)}">screenshots in the map →</a><br>
      <span class="small"><b>${s.elements}</b> elements over ${s.states} states ·
        <b>${s.used}</b> used by tests${s.same_selector_elsewhere ? ` <span class="muted">(${s.same_selector_elsewhere} more with a selector another page's locator has)</span>` : ""} ·
        fragile best selector on <b>${s.fragile_controls}</b> controls and <b>${s.fragile_content}</b> text or images ·
        <b>${s.no_unique_selector}</b> with no unique selector${s.hidden ? ` · <span class="muted">left out: ${s.hidden} no person sees (helpers, screen-reader text)</span>` : ""}</span></p>
      <div class="card fit"><div class="toolbar noprint">
        <label>Show<select data-filter>
          <option value="all">all</option><option value="used">used by tests</option><option value="elsewhere" title="A selector another page's locator has">same selector elsewhere</option>
          <option value="unused">unused</option><option value="fragile">fragile controls</option><option value="content">fragile text or images</option></select></label>
        <label class="check small" title="Leave out the elements whose best selector is position-based (a css path or an xpath): the ones a change of the page breaks"><input type="checkbox" data-fnofragile> Hide fragile locators <span class="muted" data-fnote></span></label>
        <label>Test<select data-ftest>${testOptions(d.tests || [], f.test)}</select></label>
        <label>Role<select data-frole><option value="">all roles</option>${(d.roles || []).map((r) => `<option>${esc(r)}</option>`).join("")}</select></label>
        <label>Find<input data-fq placeholder="name or selector" size="22" value="${esc(f.q)}"></label>
        ${s.hidden ? `<label class="small" title="Elements no person sees that no test uses: a site script's helpers and text for screen readers only"><input type="checkbox" data-funseen> not seen (${s.hidden})</label>` : ""}<span data-pager></span></div>
      <div data-table></div></div>`;
    bindFilters(box, f, draw);
    $("[data-fnofragile]", box).checked = f.nofragile === "1";
    $("[data-fnofragile]", box).addEventListener("change", (e) => { f.nofragile = e.target.checked ? "1" : ""; draw(0); });
    if (s.hidden) {
      $("[data-funseen]", box).checked = f.unseen === "1";
      $("[data-funseen]", box).addEventListener("change", (e) => { f.unseen = e.target.checked ? "1" : ""; draw(0); });
    }
    // every choice but "Hide fragile locators", which combines with each of them
    const matches = (i) => (f.unseen === "1" || !i.hidden)
      && (f.show === "all" || (f.show === "used" ? i.used_here : f.show === "fragile" ? i.fragile && i.control
        : f.show === "content" ? i.fragile && !i.control
        : f.show === "elsewhere" ? i.used_by.length && !i.used_here : !i.used_by.length))
      && (!f.test || i.used_by.some((u) => u.tests.includes(f.test)))
      && (!f.role || (i.role || i.tag) === f.role)
      && textMatch(f.q, `${i.name} ${i.best || ""}`);
    list = listBlock($("[data-table]", box), {
      key, rows: d.elements, columns, sort: f.sort, offset: pageOffset(f, key), pagerSlot: $("[data-pager]", box),
      onState: (st) => { f.sort = st.sort; f.page = pageNumber(st.offset, key); save(); },
      filter: (rows) => rows.filter((i) => matches(i) && !(f.nofragile === "1" && i.fragile)),
      empty: "No element matches the filter.", tableOptions: { columns: "catalog.page" },
      after: (target, rows, shown) => {
        // the count line: how many the tick leaves out (those the other choices let through with a position-based best selector)
        $("[data-fnote]", box).textContent = f.nofragile === "1" ? `(${d.elements.filter((i) => matches(i) && i.fragile).length} hidden)` : "";
        $$("[data-box]", target).forEach((a) => a.addEventListener("click", (e) => {
          e.preventDefault();
          outline(shown.find((i) => i.key === a.dataset.box));
        }));
      },
    });
  }

  // Across pages: an element several pages have (a header, a footer, a menu) once, with its pages.
  let siteLoaded = false;
  async function showSite() {
    if (siteLoaded) return;
    siteLoaded = true;
    const pane = $("[data-pane='site']", page);
    pane.innerHTML = '<p class="muted small"><span class="spin"></span> Reading every crawled page (the first time takes a few seconds)…</p>';
    let d;
    try { d = await api(`/api/elements/site/${enc(app)}${source ? `?source=${enc(source)}` : ""}`); }
    catch (e) { siteLoaded = false; pane.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return; }
    const s = d.summary;
    const key = "qeip.catalog.rows.site";
    const { state: f, save } = urlState({ show: "shared", test: "", role: "", q: "", sort: "", page: "1" }, null, { prefix: "site." });
    const pages = (i) => `<b>${i.page_count === s.pages ? "every page" : `${i.page_count} page${i.page_count > 1 ? "s" : ""}`}</b>
      <span class="small">${i.pages.slice(0, 2).map((x) => `<a href="#/disc/elements/${enc(x.folder)}">${esc(x.name)}</a>`).join(", ")}${i.page_count > 2
        ? ` <span class="muted" title="${esc(i.pages.slice(2).map((x) => x.name).join(", "))}${i.page_count > i.pages.length ? ", …" : ""}">+${i.page_count - 2} more</span>` : ""}</span>`;
    const usedBy = (i) => i.used_by.map((u) => `<a href="#/disc/health/locators/${enc(u.key)}">${esc(u.page)} › ${esc(u.name)}</a> <span class="muted small">(${esc(u.tests.join(", "))})</span>`).join("<br>")
      || '<span class="muted small">unused</span>';
    const columns = [
      { label: "Element", cls: "c-m", sort: (i) => i.name, html: elementName },
      { label: "Best selector", cls: "c-l", sort: (i) => i.best || "", html: (i) => `<code class="small">${esc(i.best)}</code> <span class="muted small">${esc(i.best_kind || "")}</span>` },
      { label: "Stability", cls: "c-s", sort: stable, html: stability },
      { label: "On", cls: "c-l", sort: (i) => i.page_count, title: "The crawled pages that have this element (same role, name and best selector)", html: pages },
      { label: "Used by", cls: "c-m", sort: (i) => i.used_by.length, html: usedBy },
    ];
    let list;
    const draw = (at = 0) => list.redraw(at);
    pane.innerHTML = `<p class="small" style="margin:8px 0" title="${s.elements} distinct elements in all (the same role, name and best selector counted once); helpers and screen-reader texts left out">
        <b>${s.shared}</b> elements on more than one of the ${s.pages} crawled pages (<b>${s.on_every_page}</b> on every page) ·
        <b>${s.used}</b> used by tests · <b>${s.fragile_controls}</b> shared controls with a fragile best selector</p>
      <div class="card fit"><div class="toolbar noprint">
        <label>Show<select data-filter><option value="shared">on 2 or more pages</option><option value="every">on every page</option>
          <option value="used">used by tests</option><option value="fragile">fragile shared controls</option><option value="all">all</option></select></label>
        <label>Test<select data-ftest>${testOptions(d.tests || [], f.test)}</select></label>
        <label>Role<select data-frole><option value="">all roles</option>${(d.roles || []).map((r) => `<option>${esc(r)}</option>`).join("")}</select></label>
        <label>Find<input data-fq placeholder="name or selector" size="22" value="${esc(f.q)}"></label><span data-pager></span></div>
      <div data-table></div></div>`;
    bindFilters(pane, f, draw);
    list = listBlock($("[data-table]", pane), {
      key, rows: d.elements, columns, sort: f.sort, offset: pageOffset(f, key), pagerSlot: $("[data-pager]", pane),
      onState: (st) => { f.sort = st.sort; f.page = pageNumber(st.offset, key); save(); },
      filter: (rows) => rows.filter((i) =>
        (f.show === "all" || (f.show === "shared" ? i.page_count > 1 : f.show === "every" ? i.page_count === s.pages
          : f.show === "used" ? i.used_by.length : i.fragile && i.control && i.page_count > 1))
        && (!f.test || i.used_by.some((u) => u.tests.includes(f.test)))
        && (!f.role || (i.role || i.tag) === f.role)
        && textMatch(f.q, `${i.name} ${i.best || ""}`)),
      empty: "No element matches the filter.", tableOptions: { columns: "catalog.site" },
    });
  }
}
