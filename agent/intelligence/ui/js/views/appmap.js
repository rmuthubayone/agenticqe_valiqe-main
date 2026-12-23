// Application Discovery: application map (4.3.2) - crawled pages, their states, and how page types link.

import { api, esc, pill, ago, when, secs, dialog, confirmDialog, toast, errorText, kvlist, fileLink, storage, table,
  hashQuery, setHashQuery, $, $$ } from "../ui.js";
import { listBlock } from "../list.js";
import { pageActions } from "./discovery.js";
import { completenessStrip } from "./completeness.js";
import { linkMap } from "./linkmap.js";
import { testsOfPage, pathFinder, compareCrawls, mapDownloads } from "./maptools.js";

const PAGE_SIZE = 60;
const img = (path, alt, cls = "", light = false) => path
  ? `<img class="${cls}" loading="lazy" src="/api/image?path=${encodeURIComponent(path)}&v=2" alt="${esc(alt)}">`
  : `<div class="noshot">${light ? "scan only: no screenshots recorded" : "no screenshot"}</div>`;
const n = (v) => Number(v || 0).toLocaleString();
const iso = (text) => (text ? Date.parse(text) / 1000 : null);
const SORTS = [["tests", "on test routes"], ["states", "most states"], ["actions", "most actions"], ["linked", "most linked to"], ["name", "name"]];
const LINK_SORTS = [["pages", "most pages linking"], ["share", "largest share of its pages"], ["targets", "most pages linked"],
  ["from", "from type"], ["to", "to type"]];

function sourceKey(app) { return `qeip.mapsource.${app}`; }

// The link map's view (zoom, position, the picked page, the highlighted page types, the page list open) for each
// application and crawl: kept while the person moves between Pages and Links, Map and Table, and to a page's
// detail and back. The picked page is also in the address (#/disc/map?links=map&page=<folder>): Back, a reload
// and a shared link open the map on it.
const ROUTE = "#/disc/map";
const mapViews = new Map();
function mapView(app, source) {
  const key = `${app}\n${source}`;
  if (!mapViews.has(key)) mapViews.set(key, {});
  return mapViews.get(key);
}
const mapAddress = (folder) => `${ROUTE}?links=map&page=${encodeURIComponent(folder)}`;

// "12 worked · 27 failed" - what the crawl did on a page (links and skipped controls are not actions).
function actionsText(actions) {
  const a = actions || {};
  const parts = [a.ok ? `${n(a.ok)} worked` : "", a.restyled ? `${n(a.restyled)} restyled` : "",
    a.no_change ? `${n(a.no_change)} changed nothing` : "", a.failed ? `${n(a.failed)} failed` : ""].filter(Boolean);
  return parts.join(" · ");
}

function cardStats(p) {
  if (p.kind === "failed") return `${pill("FAIL")} ${esc(p.reason_text || "failed")}`;
  const links = p.links != null ? ` · ${n(p.links)} links` : "";
  if (p.captured) return `captured in a test run${links}`;
  if (p.kind === "scan") return `${n(p.states)} state${p.states === 1 ? "" : "s"} · ${p.source === "tab" ? "scanned from a tab" : "scan only"}${links}`;
  const tried = p.actions_tried != null ? ` · ${p.actions_tried ? actionsText(p.actions) : "no actions"}` : "";
  return `${n(p.states)} states${tried}${links}${p.complete === false ? ` ${pill("GAPS")}` : ""}`;
}

export async function appmap(page, ctx, rest) {
  const app = ctx.app;
  if (!app) { page.innerHTML = `<div class="empty">Choose an application first.</div>`; return; }
  if (rest) return pageDetail(page, ctx, rest);
  // the address may name the Links view (links=map or table) and a page picked on the map (page=<folder>)
  const asked = hashQuery();
  const askedPage = asked.get("page") || "";
  const askedZoom = Number(asked.get("zoom")) > 0 ? Number(asked.get("zoom")) : 0;      // the map's zoom against everything (FEA-06)
  const askedLinks = ["map", "table"].includes(asked.get("links")) ? asked.get("links") : askedPage ? "map" : "";
  const state = { q: "", status: "", type: "", tested: false, sort: "tests", offset: 0, picked: new Set(),
    view: askedLinks ? "nav" : storage("qeip.mapview") || "pages", links: askedLinks,
    source: storage(sourceKey(app)) || "" };
  page.innerHTML = `<h1>Application map</h1><p class="sub">${esc(app)}: the pages and states the crawler found</p><div data-body><span class="spin"></span></div>`;

  async function load(append = false) {
    const q = new URLSearchParams({ offset: state.offset, limit: PAGE_SIZE, sort: state.sort });
    if (state.source) q.set("source", state.source);
    if (state.q) q.set("q", state.q);
    if (state.status) q.set("status", state.status);
    if (state.type) q.set("type", state.type);
    if (state.tested) q.set("tested", "1");
    let d;
    try { d = await api(`/api/appmap/${encodeURIComponent(app)}?${q}`); }
    catch (e) {
      if (e.status === 404 && state.source) { state.source = ""; storage(sourceKey(app), ""); return load(append); }
      throw e;
    }
    if (!d.source) { $("[data-body]", page).innerHTML = emptyMap(app, d.how_to_crawl || {}); return; }
    // NEW-217: a crawled screen can be selected, to say what page type it is (a snapshot takes its page's type)
    const pick = (p) => (p.kind === "failed" || p.captured ? "" : `<label class="pick small noprint" data-perm="disc.config">
        <input type="checkbox" data-pick="${esc(p.folder)}" ${state.picked.has(p.folder) ? "checked" : ""}> Select</label>`);
    const cards = d.pages.map((p) => `<div class="pcardbox"><a class="pcard" href="#/disc/map/${encodeURIComponent(p.folder)}">
        ${img(p.thumb, p.display_name || p.name, "thumb", p.light)}
        <div class="pbody"><b>${esc(p.display_name || p.name)}</b>
        ${p.display_name ? `<div class="small muted ell mono" title="Page folder">${esc(p.folder)}</div>` : ""}
        <div class="small muted ell" title="${esc(p.url || "")}">${esc(p.url || "")}${p.other_urls ? ` (+${p.other_urls} URL${p.other_urls > 1 ? "s" : ""})` : ""}</div>
        <div class="small">${cardStats(p)}</div>
        <div class="small muted" data-typename title="${esc(p.page_type || "")}">${esc(p.type_name || p.page_type || "")}${p.type_corrected ? " (corrected)" : ""}${p.linked_from ? ` · linked from ${n(p.linked_from)}` : ""}</div>
        ${p.covered ? `<span class="badge over">${p.covered} state(s) on test routes</span>` : ""}</div></a>${pick(p)}</div>`).join("");
    if (append) {
      $("[data-grid]", page).insertAdjacentHTML("beforeend", cards);
    } else {
      const s = d.summary;
      const acts = s.actions || {};
      $("[data-body]", page).innerHTML = `
        <div class="grid g4">
          <div class="card kpi"><div class="l">Pages</div><div class="v">${n(s.pages)}</div>
            <div class="small muted">${n(s.full)} crawled fully · ${n(s.scan)} scan only · ${n(s.failed)} failed</div></div>
          <div class="card kpi"><div class="l">States</div><div class="v">${n(s.states)}</div>
            <div class="small muted">${s.has_page_summary ? `${n(acts.ok)} actions worked · ${n(acts.failed)} failed` : "action counts: see the note below"}</div></div>
          <div class="card kpi"><div class="l">Page types</div><div class="v">${d.page_types.length}</div>
            <div class="small muted">look-alike pages share one type</div></div>
          <div class="card kpi"><div class="l">Pages on test routes</div><div class="v">${n(s.pages_with_tests)}</div>
            <div class="small muted">${s.gaps ? `${n(s.gaps)} crawled pages with gaps` : "no crawled page has gaps"}</div></div>
        </div>
        <div data-complete style="margin-top:12px"></div>
        ${s.has_page_summary ? "" : `<div class="note" style="margin-top:12px">This crawl was made before crawls counted actions and links, so those counts and the link map are missing.
          A new crawl of the application has them; an administrator can also add them to this crawl.
          <div class="toolbar" style="margin-top:8px"><a class="btn" href="#/disc/crawl">Go to Crawl jobs</a></div></div>`}
        <div class="card noprint" style="margin-top:12px"><div class="toolbar">
          <div class="seg"><button class="${state.view === "pages" ? "on" : ""}" data-view="pages">Pages</button><button class="${state.view === "nav" ? "on" : ""}" data-view="nav">Links</button><button class="${state.view === "compare" ? "on" : ""}" data-view="compare">Compare crawls</button></div>
          <label>Crawl<select data-source>${d.sources.map((x) => `<option value="${esc(x.id)}" ${x.id === d.source.id ? "selected" : ""}>${esc(x.id)} · ${esc(ago(x.at))}</option>`).join("")}</select></label>
          <span data-pagefilters class="toolbar" style="margin:0;${state.view !== "pages" ? "display:none" : ""}">
          <label>Search<input data-q value="${esc(state.q)}" placeholder="name, URL or type" size="20"></label>
          <label>Show<select data-status><option value="">all pages</option>${[["full", "crawled fully"], ["scan", "scan only"], ["failed", "failed"], ["gaps", "crawled, with gaps"]].map(([v, l]) => `<option value="${v}" ${state.status === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <label>Page type<select data-type><option value="">all</option>${d.page_types.map(([t, c]) => `<option value="${esc(t)}" ${t === state.type ? "selected" : ""}>${esc((d.type_names || {})[t] || t)} (${c})</option>`).join("")}</select></label>
          <label>Sort<select data-sort>${SORTS.map(([v, l]) => `<option value="${v}" ${state.sort === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
          <label class="check"><input type="checkbox" data-tested ${state.tested ? "checked" : ""}> on test routes only</label>
          </span>
          <span class="muted small right" data-count></span></div></div>
        <div data-pagesview ${state.view !== "pages" ? "hidden" : ""}>
          <div class="card noprint" data-typefix style="margin-top:12px" hidden></div>
          <div class="pgrid" data-grid>${cards}</div>
          <div class="toolbar noprint" style="margin-top:12px"><button class="btn" data-more>Show more</button></div>
          <p class="muted small">"Crawled fully": the crawler tried the page's controls and recorded its states. "Scan only": a page like others of its type, kept as its scan and links. Links are what the page links to; the site crawl opens them as pages of their own. Source: ${fileLink(`${d.source.id}/run_summary.json`, d.source.id)}.</p>
        </div>
        <div data-navview ${state.view === "nav" ? "" : "hidden"}></div>
        <div data-compareview ${state.view === "compare" ? "" : "hidden"}></div>`;
      bind(d);
      completenessStrip($("[data-complete]", page), app, { source: d.source.id });
      if (state.view === "nav") navigation(d);
      if (state.view === "compare") compareCrawls($("[data-compareview]", page), app, d.sources);
    }
    $("[data-count]", page).textContent = state.view !== "pages" ? "" : `${Math.min(d.offset + d.pages.length, d.total)} of ${d.total} pages`;
    const more = $("[data-more]", page);
    more.hidden = d.offset + d.pages.length >= d.total;
  }

  // Links: the link map (every page a dot, zoom like a map) or the table of links between page types.
  async function navigation(d) {
    const box = $("[data-navview]", page);
    const shownAs = state.links || storage("qeip.maplinks.view") || "map";
    const view = mapView(app, d.source.id);
    if (askedPage && state.links) {         // the address names a page: the map opens on it (once, as asked)
      if (view.page !== askedPage) { view.page = askedPage; view.fly = true; }
    }
    const zoom = askedZoom && state.links === "map" ? askedZoom : 0;   // and at the zoom it names (once)
    if (zoom) view.fly = true;
    setHashQuery({ links: shownAs, page: shownAs === "map" ? view.page : null, zoom: shownAs === "map" && zoom ? zoom : null }, ROUTE);
    state.links = "";
    box.innerHTML = `<div class="toolbar noprint" style="margin-bottom:10px"><div class="seg" role="group" aria-label="Links shown as">
        <button class="${shownAs === "map" ? "on" : ""}" data-links-as="map">Map</button><button class="${shownAs === "table" ? "on" : ""}" data-links-as="table">Table</button></div></div>
      <div data-links><span class="spin"></span></div>
      <div class="toolbar noprint" data-mapdl style="margin-top:10px" hidden></div><div data-pathfinder style="margin-top:10px"></div>`;
    $$("[data-links-as]", box).forEach((b) => b.addEventListener("click", () => {
      storage("qeip.maplinks.view", b.dataset.linksAs); navigation(d);
    }));
    const into = $("[data-links]", box);
    const source = `source=${encodeURIComponent(d.source.id)}`;
    try {
      if (shownAs === "map") {
        const g = await api(`/api/appmap/${encodeURIComponent(app)}/linkmap?${source}`);
        if (into.isConnected) {
          pathFinder($("[data-pathfinder]", box), app, d.source.id, g);
          const dl = $("[data-mapdl]", box); dl.hidden = false; mapDownloads(dl, g, app);
          linkMap(into, g, { pageTests: (el, folder) => testsOfPage(el, app, folder, d.source.id), pageHref: (folder) => `#/disc/map/${encodeURIComponent(folder)}`, view, zoom,
            onPage: (folder) => setHashQuery({ links: "map", page: folder }, ROUTE),
            onZoom: (z) => setHashQuery({ zoom: z === 1 ? null : z }, ROUTE) });
        }
        return;
      }
      const g = await api(`/api/appmap/${encodeURIComponent(app)}/navigation?${source}`);
      if (into.isConnected) linkTable(into, g, (type) => {
        state.type = type; state.view = "pages"; storage("qeip.mapview", "pages"); state.offset = 0; load();
      });
    } catch (e) { into.innerHTML = `<div class="note bad">${esc(e.message || e)}</div>`; }
  }

  // NEW-217: what the person says of the screens they selected - saved to the crawl settings' page-type corrections,
  // and the crawl's page types worked out again at once (the next crawl learns from them too)
  function typeFix(d) {
    const box = $("[data-typefix]", page);
    const picked = [...state.picked];
    box.hidden = !picked.length;
    if (!picked.length) { box.innerHTML = ""; return; }
    const two = picked.length === 2, one = picked.length === 1;
    box.innerHTML = `<div class="toolbar" style="margin:0"><b>${esc(picked.length)} screen${one ? "" : "s"} selected</b>
        ${two ? `<button class="btn" data-perm="disc.config" data-say="apart">Not one type</button>
          <button class="btn" data-perm="disc.config" data-say="together">One type</button>` : ""}
        ${one ? `<button class="btn" data-perm="disc.config" data-say="own">Its own type</button>` : ""}
        <button class="btn" data-unpick>Clear</button></div>
      <p class="small muted" style="margin:6px 0 0">${two ? "Two screens that look alike but are different kinds of page: <b>Not one type</b>. Two kinds of page that are the same: <b>One type</b>."
        : one ? "A screen that is not like the other pages of its type: <b>Its own type</b>. Select a second screen to compare two."
        : "Select one or two screens."} It is saved to the crawl settings' page types; this crawl's types are worked out again now, and the next crawl learns from it.</p>`;
    $$("[data-say]", box).forEach((b) => b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        const r = await api(`/api/appmap/${encodeURIComponent(app)}/types`, { method: "POST",
          body: { source: d.source.id, pages: picked, say: b.dataset.say } });
        const t = r.retyped || {};
        toast(t.error ? `Saved to the crawl settings; the page types could not be worked out again: ${t.error}`
          : t.done ? `Saved. Page types now: ${n(t.types_after)} (were ${n(t.types_before)}), ${n(t.moved)} page${t.moved === 1 ? "" : "s"} moved`
          : "Saved. The page types are being worked out again: open the map again in a minute", t.error ? "bad" : "ok");
        state.picked.clear(); state.offset = 0; load();
      } catch (e) { b.disabled = false; toast(errorText(e), "bad"); }
    }));
    $("[data-unpick]", box).addEventListener("click", () => {
      state.picked.clear(); $$("[data-pick]", page).forEach((c) => { c.checked = false; }); typeFix(d);
    });
  }

  function bind(d) {
    $("[data-grid]", page).addEventListener("change", (e) => {
      const box = e.target.closest("[data-pick]");
      if (!box) return;
      if (box.checked) state.picked.add(box.dataset.pick); else state.picked.delete(box.dataset.pick);
      typeFix(d);
    });
    typeFix(d);
    let timer;
    $("[data-q]", page).addEventListener("input", (e) => {
      clearTimeout(timer);
      timer = setTimeout(() => { state.q = e.target.value.trim(); state.offset = 0; load(); }, 300);
    });
    $("[data-status]", page).addEventListener("change", (e) => { state.status = e.target.value; state.offset = 0; load(); });
    $("[data-type]", page).addEventListener("change", (e) => { state.type = e.target.value; state.offset = 0; load(); });
    $("[data-sort]", page).addEventListener("change", (e) => { state.sort = e.target.value; state.offset = 0; load(); });
    $("[data-tested]", page).addEventListener("change", (e) => { state.tested = e.target.checked; state.offset = 0; load(); });
    $("[data-source]", page).addEventListener("change", (e) => { state.source = e.target.value; storage(sourceKey(app), state.source); state.offset = 0; load(); });
    $("[data-more]", page).addEventListener("click", () => { state.offset += PAGE_SIZE; load(true); });
    $$("[data-view]", page).forEach((b) => b.addEventListener("click", () => {
      state.view = b.dataset.view; storage("qeip.mapview", state.view);
      $$("[data-view]", page).forEach((x) => x.classList.toggle("on", x === b));
      $("[data-pagesview]", page).hidden = state.view !== "pages";
      $("[data-pagefilters]", page).style.display = state.view !== "pages" ? "none" : "";
      $("[data-navview]", page).hidden = state.view !== "nav";
      $("[data-compareview]", page).hidden = state.view !== "compare";
      $("[data-count]", page).textContent = "";
      if (state.view === "compare") { setHashQuery({ links: null, page: null, zoom: null }, ROUTE); compareCrawls($("[data-compareview]", page), app, d.sources); }
      else if (state.view === "nav") navigation(d);
      else { setHashQuery({ links: null, page: null, zoom: null }, ROUTE); load(); }
    }));
  }

  await load();
}

function emptyMap(app, how) {
  const config = how.has_config
    ? `Its crawl config starts at <span class="mono">${esc(how.start_url || "?")}</span>${how.site_mode ? " and finds pages from the links (site mode)" : ""}.`
    : `It has no crawl config yet: add one under <a href="#/admin/apps">Applications</a> (its start URL and what to leave out).`;
  return `<div class="card"><h2>No pages for ${esc(app)} yet</h2>
    <p>${config}</p>
    <p>Pages get onto the map in three ways:</p>
    <ul>
      <li><a href="#/disc/crawl">Crawl jobs</a>: crawl the site, its pages found from the links (or the pages its config lists).</li>
      <li><a href="#/disc/scan">Scan a page</a>: scan one page open in a browser tab, a page a crawl cannot reach (a checkout step) included.</li>
      <li><a href="#/disc/recorder">Recorder</a>: record a test in the browser; the pages it goes through are scanned.</li>
    </ul></div>`;
}

// How page types link: one row a pair of types (pages of one link to pages of the other),
// filtered by a type, sorted; the types no other type links to; the header and footer pages.
export function linkTable(box, g, showType) {
  if (!g.has_page_summary) { box.innerHTML = `<div class="note">The link table needs a crawl that counted the pages' links (see the note above).</div>`; return; }
  const names = Object.fromEntries(g.nodes.map((v) => [v.type, v.name]));
  const st = { type: storage("qeip.maplinks.type") || "", dir: "both", sort: storage("qeip.maplinks.sort") || "pages", offset: 0 };
  if (st.type && !names[st.type]) st.type = "";
  const typeLink = (t) => `<a href="#" data-type-link="${esc(t)}">${esc(names[t] || t)}</a>`;
  const pageLink = (p) => `<a href="#/disc/map/${encodeURIComponent(p.folder)}">${esc(p.name)}</a>`;
  const share = (e) => e.pages / Math.max(e.of, 1);
  const pct = (e) => (share(e) < 0.01 ? "<1%" : `${Math.round(share(e) * 100)}%`);
  const by = {
    pages: (a, b) => b.pages - a.pages, share: (a, b) => share(b) - share(a) || b.pages - a.pages,
    targets: (a, b) => b.targets - a.targets,
    from: (a, b) => names[a.from].localeCompare(names[b.from]) || b.pages - a.pages,
    to: (a, b) => names[a.to].localeCompare(names[b.to]) || b.pages - a.pages,
  };
  const unlinked = g.nodes.filter((v) => !v.linked_from);
  box.innerHTML = `<div class="card">
      <div class="toolbar noprint">
        <label>Page type<select data-ltype><option value="">all</option>${g.nodes.map((v) => `<option value="${esc(v.type)}" ${v.type === st.type ? "selected" : ""}>${esc(v.name)} (${n(v.pages)})</option>`).join("")}</select></label>
        <label>Links<select data-ldir>${[["both", "from and to it"], ["out", "from it"], ["in", "to it"]].map(([v, l]) => `<option value="${v}">${l}</option>`).join("")}</select></label>
        <label>Sort<select data-lsort>${LINK_SORTS.map(([v, l]) => `<option value="${v}" ${v === st.sort ? "selected" : ""}>${l}</option>`).join("")}</select></label>
      </div>
      <div data-lrows></div>
      <p class="muted small">A row: pages of one type link to pages of another. "Pages linking": how many pages of the first type have such a link, of all its pages. "Pages linked": how many pages of the second type they reach. Links within a type and links to the header and footer pages (below) are left out. Click a type to list its pages.</p>
    </div>
    <div class="grid g2" style="margin-top:12px">
      <div class="card"><h2>Not linked from another type</h2>
        <p class="muted small">No page of another type links here (outside the header and footer): reached through the header or footer, the sitemap or its own type only.</p>
        ${table([{ label: "Page type", html: (v) => typeLink(v.type) }, { label: "Pages", cls: "num", value: (v) => n(v.pages) },
          { label: "Links to", cls: "num", title: "how many other types its pages link to", value: (v) => `${v.links_to} type${v.links_to === 1 ? "" : "s"}` }],
          unlinked, { empty: "Every page type is linked from another type." })}</div>
      <div class="card"><h2>Header and footer pages</h2>
        <p class="muted small">Linked from more than half of the ${n(g.pages)} pages: the site's own navigation, left out of the table above.</p>
        <div data-lsite></div></div>
    </div>`;

  const linkColumns = [
    { label: "From type", html: (e) => typeLink(e.from) },
    { label: "To type", html: (e) => typeLink(e.to) },
    { label: "Pages linking", cls: "num nowrap", html: (e) => `${n(e.pages)} <span class="muted">of ${n(e.of)} (${pct(e)})</span>` },
    { label: "Pages linked", cls: "num", value: (e) => n(e.targets) },
    { label: "Example", html: (e) => `${pageLink(e.example.from)} → ${pageLink(e.example.to)}${e.run ? ` <span class="badge" title="${n(e.run)} of these links only a test run found: the page it captured, reached from the page before">found in a run</span>` : ""}` },
  ];
  $("[data-lrows]", box).innerHTML = `<div class="toolbar" style="margin:8px 0"><span class="muted small" data-lcount></span><span class="right" data-lpager></span></div><div data-lbox></div>`;
  const lrows = listBlock($("[data-lbox]", box), {
    key: "qeip.maplinks.rows", rows: g.edges, columns: linkColumns, pagerSlot: $("[data-lpager]", box),
    // one row a pair of types, ordered by the Sort choice and filtered by the type
    filter: (all) => all.filter((e) => !st.type || (st.dir !== "in" && e.from === st.type) || (st.dir !== "out" && e.to === st.type)).sort(by[st.sort] || by.pages),
    onState: (s) => { st.offset = s.offset; $("[data-lcount]", box).textContent = `${n(s.rows.length)} link${s.rows.length === 1 ? "" : "s"} between page types`; },
    empty: () => st.type ? "No links for this page type." : "No links between page types in this crawl.",
    after: (el) => $$("[data-type-link]", el).forEach(bindType),
  });
  const draw = () => lrows.redraw(0);
  listBlock($("[data-lsite]", box), {
    key: "qeip.maplinks.site", rows: g.site_wide,
    columns: [{ label: "Page", html: pageLink }, { label: "Linked from", cls: "num", value: (p) => `${n(p.linked_from)} pages` }],
    empty: "No page is linked from most pages.",
  });
  function bindType(a) {
    a.addEventListener("click", (e) => { e.preventDefault(); showType(a.dataset.typeLink); });
  }
  $("[data-ltype]", box).addEventListener("change", (e) => { st.type = e.target.value; storage("qeip.maplinks.type", st.type); draw(); });
  $("[data-ldir]", box).addEventListener("change", (e) => { st.dir = e.target.value; draw(); });
  $("[data-lsort]", box).addEventListener("change", (e) => { st.sort = e.target.value; storage("qeip.maplinks.sort", st.sort); draw(); });
  $$("[data-type-link]", box).forEach(bindType);
}

async function pageDetail(page, ctx, folder) {
  const app = ctx.app;
  const source = storage(sourceKey(app)) || "";
  const d = await api(`/api/appmap/${encodeURIComponent(app)}/page/${encodeURIComponent(folder)}${source ? `?source=${encodeURIComponent(source)}` : ""}`);
  const cov = d.coverage || {};
  const tab = d.scan_source === "tab" && d.kind === "scan";    // a crawled page can have tab-scanned states too
  const cap = d.captured;
  const kind = cap ? `Captured in a test run: ${esc(cap.test || "a test")}, step ${esc(cap.step || "?")}${cap.reached_from.length
      ? `, reached from ${cap.reached_from.map((x) => `<a href="#/disc/map/${encodeURIComponent(x.folder)}">${esc(x.name)}</a>`).join(", ")}` : ""}`
    : d.kind === "failed" ? `${pill("FAIL")} ${esc(d.error_text || "the crawl failed")}`
    : d.kind === "scan" ? (tab ? `Scan only: scanned from a browser tab${d.adopted_at ? ` on ${esc(when(iso(d.adopted_at)))}` : ""}`
      : "Scan only: a page like others of its type, kept as its scan and links (no actions tried)")
    : "Crawled fully: its controls tried, its states recorded";
  const pagesList = (list, empty) => list.length
    ? `${list.slice(0, 12).map((x) => `<a href="#/disc/map/${encodeURIComponent(x.folder)}">${esc(x.name)}</a>`).join(", ")}${list.length > 12 ? ` <span class="muted">and ${list.length - 12} more</span>` : ""}`
    : `<span class="muted">${empty}</span>`;
  page.innerHTML = `<p class="noprint toolbar"><a href="#/disc/map">← Application map</a>${d.has_page_summary
      ? `<a class="btn sm" href="${mapAddress(folder)}" data-show-on-map>Show on the map</a>` : ""}</p>
    <h1>${esc(d.display_name || d.label || d.page)}</h1><p class="sub" style="word-break:break-all">${esc(d.entry_url || "")}${d.display_name ? ` · <span class="mono">${esc(d.page)}</span>` : ""}</p>
    ${d.error ? `<div class="note bad"><b>${esc(d.error_text || "Crawl error")}</b><div class="small mono" style="margin-top:4px;word-break:break-word">${esc(d.error)}</div></div>` : ""}
    <div class="card">${kvlist([
      ["Page type", d.type_name ? `${esc(d.type_name)} <span class="muted small mono">${esc(d.page_type)}</span>` : esc(d.page_type || "—")],
      ["What was done", kind],
      d.identity ? ["Signed in as", esc(d.identity)] : null,
      ["States", esc(d.states.length)],
      ["Actions tried", d.kind === "full" ? (actionsText(d.actions) || "none") : `none (${d.kind === "failed" ? "the page failed" : "scan only"})`],
      cap ? null : ["Links found", `${n(d.links)}${d.links ? ' <span class="muted small">(not actions here: the site crawl opens them as pages of their own)</span>' : ""}`],
      d.skipped ? ["Controls skipped", `${n(d.skipped)} <span class="muted small">${Object.entries(d.skipped_why || {}).map(([k, c]) => `${esc(k)} ${c}`).join(" · ")}</span>`] : null,
      d.kind === "full" ? ["Crawl complete", cov.complete == null ? "—" : (cov.complete ? pill("OK") : `${pill("WARN")} ${esc(cov.why || "")}`)] : null,
      cov.actions_not_tried ? ["Actions not tried", esc(cov.actions_not_tried)] : null,
      ["Crawl time", tab ? "— (scanned from a tab)" : esc(secs(d.duration_s))],
      d.has_page_summary ? ["Links to", pagesList(d.links_to, d.site_links.length ? "only the site-wide pages" : "no crawled page")] : null,
      d.has_page_summary && d.site_links.length ? ["Site-wide links", `${pagesList(d.site_links, "")} <span class="muted small">(in the header or footer of most pages)</span>`] : null,
      d.has_page_summary ? ["Linked from", pagesList(d.linked_from, "no crawled page links here")] : null,
      ["Report", fileLink(d.report, "crawl_report.json")],
      ["Elements", `<a href="#/disc/elements/${encodeURIComponent(folder)}">Element catalog of this page →</a>`],
    ])}<div class="toolbar" style="margin-top:10px"><div data-actions></div>
      <button data-perm="disc.config" class="btn danger noprint" data-delete-page>Delete this page</button></div></div>
    <div class="card" style="margin-top:12px" data-ptests></div>
    <h2>States</h2>
    <div class="sgrid">${d.states.map((s) => `<div class="card scard">
      <a href="#" data-shot="${esc(s.screenshot || "")}" data-title="${esc(`State ${s.n}: ${s.title || ""}`)}">${img(s.screenshot, `state ${s.n}`, "shot")}</a>
      <div class="toolbar" style="margin-top:6px"><b>State ${esc(s.n)}</b>${d.kind === "full" && s.depth != null && !(s.how || "").includes("scan") ? `<span class="badge" title="actions from the page as opened">${s.depth ? `${esc(s.depth)} action${s.depth > 1 ? "s" : ""} in` : "start"}</span>` : ""}${s.left_page ? '<span class="badge">left the page</span>' : ""}</div>
      <div class="small">${s.reached_by ? `Reached by: <b>${esc(s.reached_by)}</b>` : esc(s.how ? s.how[0].toUpperCase() + s.how.slice(1) : "")}</div>
      ${s.change ? `<div class="small">Changed: ${esc(s.change)}</div>` : ""}
      ${s.note ? `<div class="small">Note: <b>${esc(s.note)}</b></div>` : ""}
      ${s.other_title ? `<div class="small">Title: <b>${esc(s.title)}</b></div>` : ""}
      ${s.other_url ? `<div class="small ell" title="${esc(s.url)}">URL: <b>${esc(s.url)}</b></div>` : ""}
      ${s.tests.length ? `<div class="small">On the route of: ${s.tests.map((t) => `<a href="#/exec/results/${encodeURIComponent(t)}">${esc(t)}</a>`).join(", ")}</div>` : ""}
      <div class="small">${s.scan ? fileLink(s.scan, "scan") : ""} <span class="muted mono">${esc(s.state_id || "")}</span></div>
      ${d.states.length > 1 ? `<label class="small noprint" style="display:block;margin-top:6px"><input type="checkbox" data-pick="${esc(s.n)}"> Select to delete</label>` : ""}
    </div>`).join("") || '<div class="empty">No states recorded.</div>'}</div>
    ${d.states.length > 1 ? `<div class="toolbar noprint" style="margin-top:8px"><button data-perm="disc.config" class="btn danger" data-delete-states disabled>Delete selected states</button>
      <span class="muted small">A state recorded by mistake (a sign-in screen, a loading page). The states left are numbered again from 1; the page before is kept in its history.</span></div>
      <p class="muted small">A state shows its title or URL only where it differs from state 1.</p>` : ""}`;
  testsOfPage($("[data-ptests]", page), app, folder, source);
  const del = $("[data-delete-states]", page);
  const picked = () => $$("[data-pick]", page).filter((c) => c.checked).map((c) => Number(c.dataset.pick));
  $$("[data-pick]", page).forEach((c) => c.addEventListener("change", () => {
    const n = picked().length;
    del.disabled = !n;
    del.textContent = n === d.states.length ? "Delete the page (every state selected)" : `Delete ${n ? `${n} ` : ""}selected state${n === 1 ? "" : "s"}`;
  }));
  const pageTests = [...new Set(d.states.flatMap((s) => s.tests))];
  const deletePage = async () => {
    if (!(await confirmDialog(`Delete the page ${d.display_name || d.page} (${d.entry_url || folder}) from the map? `
      + `Its states, scans and screenshots go; they are kept in its history. A later site crawl can find it again.`
      + (pageTests.length ? ` On the route of ${pageTests.join(", ")}: build again after.` : ""), "Delete page"))) return false;
    try {
      const r = await api(`/api/appmap/${encodeURIComponent(app)}/page/${encodeURIComponent(folder)}/delete`,
        { method: "POST", body: { source: source || undefined } });
      toast(`Deleted the page ${d.display_name || d.page}${r.tests.length ? `: ${r.tests.length} test(s) to build again` : ""}`, "ok");
      location.hash = "#/disc/map";
      return true;
    } catch (e) { toast(errorText(e), "bad"); return false; }
  };
  $("[data-delete-page]", page).addEventListener("click", deletePage);
  if (del) del.addEventListener("click", async () => {
    const ns = picked();
    if (ns.length === d.states.length) {
      del.disabled = true;
      if (!(await deletePage())) del.disabled = false;
      return;
    }
    const tests = [...new Set(d.states.filter((s) => ns.includes(s.n)).flatMap((s) => s.tests))];
    if (!(await confirmDialog(`Delete state${ns.length > 1 ? "s" : ""} ${ns.join(", ")} of ${d.display_name || d.page}? `
      + `Their scans and screenshots go and the other states are numbered again from 1. The page as it is now is kept in its history.`
      + (tests.length ? ` On the route of ${tests.join(", ")}: build again after.` : ""), "Delete"))) return;
    del.disabled = true;
    try {
      const r = await api(`/api/appmap/${encodeURIComponent(app)}/page/${encodeURIComponent(folder)}/states/delete`,
        { method: "POST", body: { states: ns, source: source || undefined } });
      toast(`Deleted state${ns.length > 1 ? "s" : ""} ${r.removed.join(", ")}: ${r.states} left${r.tests.length ? `, ${r.tests.length} test(s) to build again` : ""}`, "ok");
      pageDetail(page, ctx, folder);
    } catch (e) { toast(errorText(e), "bad"); del.disabled = false; }
  });
  if (d.entry_url) pageActions($("[data-actions]", page), ctx, d, folder);
  $$("[data-shot]", page).forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    if (!a.dataset.shot) return;
    dialog(`<h2>${esc(a.dataset.title)}</h2><img style="width:100%;border:1px solid var(--line);border-radius:8px" src="/api/image?path=${encodeURIComponent(a.dataset.shot)}&v=2" alt="">
      <div class="toolbar" style="margin-top:10px"><button class="btn" data-close>Close</button></div>`, { wide: true });
  }));
}
