// Tools on the application map: the tests that cover a page (FEA-03), the path between two pages (FEA-04), two
// crawls compared (FEA-05) and the map's pages and links as a file (FEA-07).

import { api, esc, ago, $, $$ } from "../ui.js";
import { listBlock, rowsToCsv, saveFile } from "../list.js";
import { canvasPng } from "./linkmap.js";

const base = (app) => `/api/appmap/${encodeURIComponent(app)}`;
const sourceQuery = (source) => (source ? `source=${encodeURIComponent(source)}` : "");

// ---------------- FEA-03: tests covering a page ----------------

// box: where the list goes. A test's steps that act on the page are named; a scenario is listed with the test it uses.
export function testsOfPage(box, app, folder, source) {
  box.innerHTML = `<div class="k">Tests covering this page</div><div data-tests></div>`;
  listBlock($("[data-tests]", box), {
    key: "maptests", empty: "No test acts on this page yet.",
    load: async () => {
      const d = await api(`${base(app)}/page/${encodeURIComponent(folder)}/tests?${sourceQuery(source)}`);
      return [...d.tests.map((t) => ({ kind: "Test", name: t.test, href: t.href,
        steps: t.steps.map((s) => s.description || `step ${s.step}`).concat(t.captured_at_step ? [`captured at step ${t.captured_at_step}`] : []).join("; ") })),
      ...d.scenarios.map((s) => ({ kind: "Scenario", name: s.name, href: s.href, steps: `uses ${s.via.join(", ")}` }))];
    },
    columns: [{ label: "Name", key: "name", html: (r) => `<a href="${esc(r.href)}">${esc(r.name)}</a>` },
      { label: "Kind", key: "kind" }, { label: "Steps on this page", key: "steps" }],
    download: `tests-of-${folder}`,
  }).reload();
}

// ---------------- FEA-04: the path between two pages ----------------

// g: the link map's data (its nodes name the pages). Two page boxes (a search over the names), a Find button.
export function pathFinder(box, app, source, g) {
  const options = g.nodes.map((n) => `<option value="${esc(n.n)}"></option>`).join("");
  box.innerHTML = `<details class="card noprint" style="margin-bottom:10px" data-path>
    <summary><b>Path between two pages</b> <span class="muted small">the fewest links to follow from one page to another</span></summary>
    <div class="toolbar" style="margin-top:8px">
      <label>From<input data-from list="pf-${esc(app)}" placeholder="page name" size="22"></label>
      <label>To<input data-to list="pf-${esc(app)}" placeholder="page name" size="22"></label>
      <button type="button" class="btn" data-find>Find the path</button></div>
    <datalist id="pf-${esc(app)}">${options}</datalist>
    <div data-result aria-live="polite"></div></details>`;
  const folderOf = (text) => {
    const t = text.trim().toLowerCase();
    const hit = g.nodes.find((n) => n.n.toLowerCase() === t || n.f.toLowerCase() === t);
    return hit ? hit.f : null;
  };
  const result = $("[data-result]", box);
  $("[data-find]", box).addEventListener("click", async () => {
    const from = folderOf($("[data-from]", box).value), to = folderOf($("[data-to]", box).value);
    if (!from || !to) { result.innerHTML = `<div class="note bad">Choose two pages from the list.</div>`; return; }
    result.innerHTML = `<span class="spin"></span>`;
    try {
      const q = new URLSearchParams({ from, to }); if (source) q.set("source", source);
      const d = await api(`${base(app)}/path?${q}`);
      if (!d.found) { result.innerHTML = `<div class="note">No route of links leads from the first page to the second in this crawl.</div>`; return; }
      if (!d.hops.length) { result.innerHTML = `<div class="note">The two pages are the same page.</div>`; return; }
      listBlock(result, { rows: d.hops.map((h, i) => ({ ...h, n: i + 1 })), key: "mappath", empty: "No hops.",
        columns: [{ label: "Hop", key: "n" }, { label: "Action", key: "action" },
          { label: "Page reached", key: "to_name", html: (h) => `<a href="#/disc/map/${encodeURIComponent(h.to)}">${esc(h.to_name)}</a>` },
          { label: "Address", key: "url" }],
        download: "path-between-pages" });
    } catch (e) { result.innerHTML = `<div class="note bad">${esc(e.message || e)}</div>`; }
  });
}

// ---------------- FEA-05: two crawls compared ----------------

export function compareCrawls(box, app, sources) {
  if (sources.length < 2) { box.innerHTML = `<div class="note">Comparing needs two crawls of ${esc(app)}; there is one so far.</div>`; return; }
  const opt = (s, i, pick) => `<option value="${esc(s.id)}" ${i === pick ? "selected" : ""}>${esc(s.id)} · ${esc(ago(s.at))}</option>`;
  box.innerHTML = `<div class="card noprint"><div class="toolbar">
      <label>Before<select data-before>${sources.map((s, i) => opt(s, i, 1)).join("")}</select></label>
      <label>After<select data-after>${sources.map((s, i) => opt(s, i, 0)).join("")}</select></label>
      <label>Show<select data-kind><option value="">added, removed and changed</option><option value="added">added</option>
        <option value="removed">removed</option><option value="changed">changed</option></select></label>
      <label>Search<input data-q placeholder="name or address" size="18"></label></div></div>
    <div data-summary class="small" style="margin:8px 0" aria-live="polite"></div><div data-list></div>`;
  const summary = $("[data-summary]", box);
  const kind = () => $("[data-kind]", box).value;
  const search = () => $("[data-q]", box).value.trim().toLowerCase();
  const list = listBlock($("[data-list]", box), {
    key: "mapcompare", empty: "No difference to show.",
    filter: (rows) => rows.filter((r) => (!kind() || r.kind === kind()) && (!search() || `${r.name} ${r.url}`.toLowerCase().includes(search()))),
    load: async () => {
      const b = $("[data-before]", box).value, a = $("[data-after]", box).value;
      if (a === b) { summary.textContent = "Choose two different crawls."; return []; }
      const d = await api(`${base(app)}/compare?before=${encodeURIComponent(b)}&after=${encodeURIComponent(a)}`);
      summary.textContent = `${d.counts.added} added, ${d.counts.removed} removed, ${d.counts.changed} changed, ${d.same} unchanged.`;
      return d.rows.map((r) => ({ ...r, change: r.what.map((w) => (w.field === "title" ? `title "${w.before}" to "${w.after}"`
        : `${w.field} ${w.before} to ${w.after}`)).join("; ") }));
    },
    columns: [{ label: "Change", key: "kind" }, { label: "Page", key: "name" }, { label: "Address", key: "url" },
      { label: "What changed", key: "change" }],
    download: `crawl-changes-${app}`,
  });
  list.reload();
  $$("[data-before],[data-after]", box).forEach((s) => s.addEventListener("change", () => list.reload()));
  $$("[data-kind],[data-q]", box).forEach((s) => s.addEventListener("input", () => list.redraw(0)));
}

// ---------------- FEA-07: the map's pages and links as a file ----------------

// What the map shows: a row a page (name, type, address, tests, links in and out) and a row a link. Built from the
// data the screen was given, so it holds what the screen holds (the same masking, the same permission).
export function mapRows(g) {
  const out = new Map(), into = new Map();
  for (let i = 0; i < g.links.length; i += 2) {
    out.set(g.links[i], (out.get(g.links[i]) || 0) + 1);
    into.set(g.links[i + 1], (into.get(g.links[i + 1]) || 0) + 1);
  }
  const pages = g.nodes.map((n, i) => ({ Folder: n.f, Name: n.n, "Page type": g.types[n.t].name, Address: n.u, Tests: n.k || 0,
    "Links out": out.get(i) || 0, "Links in": into.get(i) || 0 }));
  const links = [];
  for (let i = 0; i < g.links.length; i += 2) links.push({ From: g.nodes[g.links[i]].n, To: g.nodes[g.links[i + 1]].n });
  return { pages, links };
}

// the link map as it is shown now (zoom, pan, filters), on the map's own background, saved as a PNG file
function savePicture(app) {
  const c = document.querySelector("canvas.lm-main");
  if (!c || !c.width) return;
  const url = canvasPng(c, getComputedStyle(c.closest(".lm-map") || document.body).backgroundColor);
  const bytes = Uint8Array.from(atob(url.split(",")[1]), (ch) => ch.charCodeAt(0));       // not fetch(): the page's CSP refuses data: addresses
  saveFile(bytes, `link-map-${app}.png`, "image/png");
}

export function mapDownloads(box, g, app) {
  box.innerHTML = `<span class="muted small">Download</span>
    <button type="button" class="btn sm" data-md="pages-csv">Pages CSV</button><button type="button" class="btn sm" data-md="links-csv">Links CSV</button>
    <button type="button" class="btn sm" data-md="json">Pages and links JSON</button>
    <button type="button" class="btn sm" data-md="picture">Picture of this view (PNG)</button>`;
  const cols = (rows) => Object.keys(rows[0] || {}).map((k) => ({ label: k, key: k }));
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[data-md]");
    if (!b) return;
    if (b.dataset.md === "picture") return savePicture(app);
    const { pages, links } = mapRows(g);
    if (b.dataset.md === "json") saveFile(JSON.stringify({ pages, links }, null, 2), `link-map-${app}.json`, "application/json");
    else if (b.dataset.md === "pages-csv") saveFile(rowsToCsv(cols(pages), pages), `link-map-pages-${app}.csv`, "text/csv;charset=utf-8");
    else saveFile(rowsToCsv(cols(links), links), `link-map-links-${app}.csv`, "text/csv;charset=utf-8");
  });
}
