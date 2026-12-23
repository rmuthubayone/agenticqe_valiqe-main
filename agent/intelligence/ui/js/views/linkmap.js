// Application map > Links > Map: every page a dot, packed by page type, joined by its links; zoom like a map.
// Zoomed out: page types (their areas labelled, grey lines = how many pages of one link to another);
// zoomed in: each page's links; further in: page names. Hover a dot for its name, click it for its links.
// The keyboard and screen readers go through the page list under the map (arrow keys, Enter for a page's links);
// the legend's page types highlight a type on the map and narrow the list.
// Drawing: the map (links, dots, names) is drawn once per view into a layer; a hover or a pick only draws its
// highlight over that layer. A frame is asked for only when something changed (none while the map is idle or
// hidden), and everything stops when the map leaves the screen.

import { COV, covBand, coverageLegend } from "./linkmap_coverage.js";
import { S, HUES, buildModel } from "./linkmap/model.js";
import { el, plural, dot, styles } from "./linkmap/helpers.js";


const LEVELS = [12, 44];            // on-screen spacing of dots (px) where pages, then page names, show
const DIM = 0.16;                   // a page type left out of the legend's highlight
const TOKENS = ["--lm-bg", "--text", "--muted", "--lm-link", "--lm-link-agg", "--lm-out", "--lm-in", "--lm-run",
  "--accent", "--lm-halo", "--panel", "--lm-other", ...Array.from({ length: HUES }, (_, i) => `--lm-${i + 1}`), ...COV.map((b) => b.token)];
const MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");
let seq = 0;


// g: GET /api/appmap/{app}/linkmap. opts.pageHref(folder): the page's detail link. opts.view: the map's view, kept
// by the caller across screens and written here ({x, y, k, page, types, run, site, list}; page alone: open on it).
// opts.onPage(folder or null): the picked page changed (the caller puts it in the address).
// a picture (PNG data address) of a canvas as it is now; with a background colour the picture is filled with it first
// (the canvas itself is transparent), else it is the canvas as it stands. Used by the HTML export and the picture download.
export function canvasPng(c, background) {
  if (!background) return c.toDataURL("image/png");
  const out = document.createElement("canvas");
  out.width = c.width; out.height = c.height;
  const x = out.getContext("2d");
  x.fillStyle = background; x.fillRect(0, 0, out.width, out.height); x.drawImage(c, 0, 0);
  return out.toDataURL("image/png");
}

export function linkMap(box, g, opts = {}) {
  box.innerHTML = "";
  if (!g.has_page_summary || !g.nodes.length) {
    box.append(el("div", "note", "The link map needs a crawl that counted the pages' links (see the note above)."));
    return;
  }
  const uid = `lm${++seq}`;
  const view = opts.view || {};

  // ---------------- data and layout (linkmap/model.js) ----------------
  const { types, nodes, screens, byFolder, siteSet, runSet, edges, pageEdges, ranked, bounds, typeLinks, listed } = buildModel(g);

  // ---------------- DOM ----------------
  const bar = el("div", "toolbar lm-bar");
  const search = el("div", "lm-search");
  const q = el("input"); q.type = "search"; q.placeholder = "name, type or URL"; q.autocomplete = "off";
  const results = el("div", "lm-results"); results.hidden = true; results.id = `${uid}-results`;
  results.setAttribute("role", "listbox"); results.setAttribute("aria-label", "Pages found");
  q.setAttribute("role", "combobox"); q.setAttribute("aria-label", "Find a page"); q.setAttribute("aria-expanded", "false");
  q.setAttribute("aria-autocomplete", "list"); q.setAttribute("aria-controls", results.id);
  const qLabel = el("label", null, "Find a page"); qLabel.append(q);
  search.append(qLabel, results);
  const check = (text, on) => {
    const l = el("label", "check"), c = el("input"); c.type = "checkbox"; c.checked = on;
    l.append(c, ` ${text}`); return [l, c];
  };
  const [runLabel, runBox] = check("Test-run snapshots", view.run !== false);
  const [siteLabel, siteBox] = check("Header and footer links", !!view.site);
  const [covLabel, covBox] = check("Colour by test coverage", !!view.cov);         // FEA-02
  const fitBtn = el("button", "btn", "Show everything"); fitBtn.type = "button";
  const count = el("span", "muted small right", `${plural(nodes.length, "page")} · ${plural(pageEdges.length, "link")}`
    + (siteSet.size ? ` (+ ${plural(edges.length - pageEdges.length, "header and footer link")})` : ""));
  const fullBtn = el("button", "btn", "Full page"); fullBtn.type = "button";
  fullBtn.setAttribute("aria-pressed", "false"); fullBtn.title = "The map fills the window (Esc to leave)";
  bar.append(search, runLabel, siteLabel, covLabel, fitBtn, fullBtn, count);
  const status = el("div", "sr-only"); status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite");

  const card = el("div", "card lm-card");
  const map = el("div", "lm-map");
  const cv = el("canvas", "lm-main"); cv.tabIndex = 0; cv.setAttribute("role", "img");
  cv.setAttribute("aria-label", `Map of the crawl's ${nodes.length} pages as dots grouped by page type, joined by their links. `
    + "The page list after the map has every page and its links.");
  // the level chips: each a button that zooms to its level (the page list is the keyboard's way to every page)
  const levels = el("div", "lm-level");
  const lv = ["Page types", "Pages", "Page names"].map((t) => { const b = el("button", null, t); b.type = "button"; b.title = `Zoom to the ${t.toLowerCase()} level`; return b; });
  levels.append(...lv);
  const mini = el("canvas", "lm-mini"); mini.setAttribute("aria-hidden", "true"); mini.title = "Overview of the whole map: click to move there";
  const zoom = el("div", "lm-zoom");
  const zin = el("button", null, "+"), zout = el("button", null, "−");
  zin.type = zout.type = "button"; zin.setAttribute("aria-label", "Zoom in"); zout.setAttribute("aria-label", "Zoom out");
  zoom.append(zin, zout);
  const tip = el("div", "lm-tip"); tip.hidden = true;
  const hint = el("div", "lm-hint", MAC ? "Hold ⌘ and scroll to zoom, or click the map first" : "Hold Ctrl and scroll to zoom, or click the map first");
  hint.setAttribute("aria-hidden", "true");
  const panel = el("aside", "lm-panel"); panel.hidden = true; panel.setAttribute("aria-label", "Selected page");
  map.append(cv, levels, mini, zoom, tip, hint, panel);

  // the legend: each coloured page type a button (highlight it), the others behind one button; coloured by test
  // coverage, the coverage bands take the page types' place at the top (NEW-199)
  const legend = el("div", "lm-legend");
  const typeRow = el("div", "lm-types");
  const typeBtns = new Map();
  const typeButton = (t) => {
    const b = el("button", "lm-type"); b.type = "button"; b.setAttribute("aria-pressed", "false");
    b.append(dot(t.token), `${t.name} · ${t.nodes.length.toLocaleString()}`);
    b.title = `Show only the ${t.name} pages: highlight them on the map and in the page list, and zoom to them`;
    b.addEventListener("click", () => pickType(t));
    typeBtns.set(t, b); return b;
  };
  for (const t of types.filter((t) => t.token !== "--lm-other")) typeRow.append(typeButton(t));
  const others = types.filter((t) => t.token === "--lm-other");
  const otherRow = el("div", "lm-others"); otherRow.hidden = true; otherRow.id = `${uid}-others`;
  if (others.length) {
    const more = el("button", "lm-more"); more.type = "button";
    more.setAttribute("aria-expanded", "false"); more.setAttribute("aria-controls", otherRow.id);
    more.append(dot("--lm-other"), `${plural(others.length, "other page type")} · ${others.reduce((s, t) => s + t.nodes.length, 0).toLocaleString()}`);
    more.addEventListener("click", () => {
      otherRow.hidden = !otherRow.hidden; more.setAttribute("aria-expanded", String(!otherRow.hidden));
    });
    others.forEach((t) => otherRow.append(typeButton(t)));
    typeRow.append(more);
  }
  const clearBtn = el("button", "btn sm lm-clear", "Show every page type"); clearBtn.type = "button"; clearBtn.hidden = true;
  clearBtn.addEventListener("click", () => { setPicked([]); fit(true); });
  const keys = el("span", "lm-sep");
  typeRow.append(clearBtn, otherRow);
  legend.append(typeRow, keys);
  const snapped = nodes.some((n) => n.captured || n.snaps.length);
  if (g.run.length || snapped) { const it = el("span", "item"), r = el("span", "lm-ring"); it.append(r, "A test run saved it"); legend.append(it); }
  for (const [cls, text] of [["lm-ln", "Links from the picked page"], ["lm-ln in", "Links to it"]]) {
    const it = el("span", "item"); it.append(el("span", cls), text); legend.append(it);
  }
  const { row: covRow, buttons: bandBtns } = coverageLegend(el, dot, plural, screens, g.coverage || { tests: 0, touched: 0 }, pickBand);
  covRow.hidden = !covBox.checked; typeRow.hidden = covBox.checked; legend.prepend(covRow);

  // the page list: a listbox, one stop for Tab, the arrow keys move through it
  const list = el("details", "lm-list");
  const summary = el("summary");
  const listbox = el("div", "lm-listbox"); listbox.tabIndex = 0; listbox.id = `${uid}-list`;
  listbox.setAttribute("role", "listbox"); listbox.setAttribute("aria-label", "Pages on the map, by page type");
  const listHint = el("p", "muted small lm-listhint", "Up and down arrows move between pages (Home, End, Page up and down too); "
    + "Enter shows the page's links beside the map; Esc closes them. Typing a name's first letters jumps to it.");
  list.append(summary, listHint, listbox);
  card.append(map, legend, list);
  const help = el("p", "muted small", `Pinch, or hold ${MAC ? "⌘" : "Ctrl"} and scroll, to zoom; after a click on the map the wheel zooms too. `
    + "Drag to move (or the arrow keys, + and −, 0 for everything). Zoomed out, each area is a page type "
    + "and the grey lines show how many pages of one type link to another. Zoom in for each page, its links and the names that fit (the most linked-to first); zoom further for more names. "
    + "Hover a dot for its name; click it for every page it links to and from. Click a page type in the legend, or its name on the map, to show only it; “Show every page type” brings the rest back. "
    + "Header and footer links (pages most pages link to) are hidden unless you ask for them.");
  help.id = `${uid}-help`; cv.setAttribute("aria-describedby", help.id);
  box.append(bar, status, card, help);
  if (!g.run.length && !snapped) runLabel.hidden = true;
  if (!siteSet.size) siteLabel.hidden = true;
  if (!g.coverage) covLabel.hidden = true;

  // ---------------- view ----------------
  const ctx = cv.getContext("2d"), mctx = mini.getContext("2d");
  const layer = document.createElement("canvas"), lctx = layer.getContext("2d");
  let W = 0, H = 0, dpr = 1, k = 1, tx = 0, ty = 0, k0 = 1, colors = {}, font = "sans-serif";
  let hover = null, selected = null, cursor = null, listFocused = false, showRun = runBox.checked, showSite = siteBox.checked;
  let covMode = covBox.checked;                                     // colour by test coverage
  // the coverage bands the legend shows alone (none: every screen); an older view's "only pages no test touches"
  const bands = new Set(view.gaps ? [COV[0]] : (view.bands || []).map((j) => COV[j]).filter(Boolean));
  let staticDirty = true, dirty = true, miniImage = null, anim = null, pending = 0, stopped = false;
  let ptr = null;                    // where the mouse is over the map (its tooltip follows a zoom)
  let lk = 0, ltx = 0, lty = 0, lastMove = 0, restTimer = null;   // the view the layer was drawn at; a drag's last move
  const picked = new Set((view.types || []).map((id) => types.find((t) => t.type === id)).filter(Boolean));
  const widths = new Map();

  const schedule = () => { if (!pending && !stopped) pending = requestAnimationFrame(frame); };
  const invalidate = () => { staticDirty = true; dirty = true; schedule(); };   // the view or what it shows changed
  const repaint = () => { dirty = true; schedule(); };                         // only a highlight changed
  function readColors() {
    const cs = getComputedStyle(box);
    for (const name of TOKENS) colors[name] = cs.getPropertyValue(name).trim() || "#888";
    font = cs.fontFamily || font;
    widths.clear(); miniImage = null; invalidate();
  }
  let ready = false, lastZoom = null;
  function keepView() {
    if (!W) return;
    const x = (W / 2 - tx) / k, y = (H / 2 - ty) / k;
    Object.assign(view, { x, y, k, run: showRun, site: showSite, cov: covMode, bands: [...bands].map((b) => COV.indexOf(b)),
      list: list.open, types: [...picked].map((t) => t.type), page: selected ? selected.folder : null });
    delete view.fly; delete view.gaps;
    // the zoom against "everything", told to the screen for the address (FEA-06): a shared link reopens at it
    if (ready && opts.onZoom) {
      const z = Number((k / k0).toFixed(2));
      if (z !== lastZoom) { lastZoom = z; opts.onZoom(z); }
    }
    // the view as the map's attributes: its zoom against "everything", its centre across the map (0 to 1 each way)
    map.dataset.zoom = (k / k0).toFixed(3);
    map.dataset.centre = `${((x - bounds.x0) / (bounds.x1 - bounds.x0)).toFixed(3)},${((y - bounds.y0) / (bounds.y1 - bounds.y0)).toFixed(3)}`;
  }
  // the map is not moved away from its pages: the middle of the view stays within a quarter view of the map
  function clampPan() {
    const cx = (W / 2 - tx) / k, cy = (H / 2 - ty) / k, mx = W / 4 / k, my = H / 4 / k;
    const x = Math.max(bounds.x0 - mx, Math.min(bounds.x1 + mx, cx)), y = Math.max(bounds.y0 - my, Math.min(bounds.y1 + my, cy));
    if (x !== cx) tx = W / 2 - x * k;
    if (y !== cy) ty = H / 2 - y * k;
  }
  // a screen of another pixel density (the window moved to another monitor, a browser zoom): drawn sharp again
  let dprQuery = null;
  function watchDpr() {
    if (dprQuery) dprQuery.removeEventListener("change", onDpr);
    dprQuery = matchMedia(`(resolution: ${window.devicePixelRatio || 1}dppx)`);
    dprQuery.addEventListener("change", onDpr);
  }
  function onDpr() { if (!alive()) return; watchDpr(); resize(); }
  function resize() {
    if (!alive()) return;
    const r = map.getBoundingClientRect();
    if (!r.width || !r.height) return;
    dpr = window.devicePixelRatio || 1;
    const first = !W, cx = (W / 2 - tx) / k, cy = (H / 2 - ty) / k;    // the world point at the centre stays there
    W = r.width; H = r.height;
    if (!first) { tx = W / 2 - cx * k; ty = H / 2 - cy * k; }
    cv.width = layer.width = Math.round(W * dpr); cv.height = layer.height = Math.round(H * dpr);
    mini.width = Math.round(mini.clientWidth * dpr); mini.height = Math.round(mini.clientHeight * dpr); miniImage = null;
    k0 = Math.min(W / (bounds.x1 - bounds.x0), H / (bounds.y1 - bounds.y0));
    if (first) start();
    invalidate();
  }
  // the first view: as it was left (switching views keeps it), on the page the address names, else everything
  function start() {
    const n = view.page ? byFolder.get(view.page) : null;
    const kept = view.k && !view.fly;
    const asked = opts.zoom > 0 ? Math.min(40, Math.max(0.6, opts.zoom)) : 0;     // the address's zoom, against everything
    if (kept) go(view.x, view.y, view.k, false);
    else fit(false);
    if (n && (showRun || !n.captured)) {
      select(n, false);
      // opened on it (the address named it), or kept but now outside the view or under the panel: moved to it
      if (!kept) go(n.x, n.y, asked ? k0 * asked : LEVELS[1] / S * 0.7, false, freeCentre());
      else if (hidden(n)) go(n.x, n.y, k, false, freeCentre());
    } else {
      if (view.page) { view.page = null; if (opts.onPage) opts.onPage(null); }
      if (asked && !kept) go((bounds.x0 + bounds.x1) / 2, (bounds.y0 + bounds.y1) / 2, k0 * asked, false);
    }
    ready = true;
    keepView();
  }
  // where a picked page goes on the screen: the middle of the map the panel leaves free (beside it on a wide
  // screen, above it on a narrow one)
  function freeCentre() {
    let px = W / 2, py = H / 2;
    if (!panel.hidden) {
      const m = map.getBoundingClientRect(), p = panel.getBoundingClientRect();
      const left = p.left - m.left, top = p.top - m.top;
      if (left > W * 0.35) px = left / 2;
      else if (top > H * 0.25) py = top / 2;
    }
    return { px, py };
  }
  // a page off the screen or under the panel
  function hidden(n) {
    const sx = n.x * k + tx, sy = n.y * k + ty;
    if (sx < 24 || sx > W - 24 || sy < 24 || sy > H - 24) return true;
    if (panel.hidden) return false;
    const m = map.getBoundingClientRect(), p = panel.getBoundingClientRect();
    return sx > p.left - m.left - 12 && sx < p.right - m.left + 12 && sy > p.top - m.top - 12 && sy < p.bottom - m.top + 12;
  }
  // zoom to the page types in list (all of them when empty)
  function fitTypes(list, animate) {
    if (!list.length) { fit(animate); return; }
    const x0 = Math.min(...list.map((t) => t.cx - t.r)) - 12, x1 = Math.max(...list.map((t) => t.cx + t.r)) + 12;
    const y0 = Math.min(...list.map((t) => t.cy - t.r)) - 12, y1 = Math.max(...list.map((t) => t.cy + t.r)) + 12;
    go((x0 + x1) / 2, (y0 + y1) / 2, Math.min(W / (x1 - x0), H / (y1 - y0)), animate);
  }
  // zoom to a level's detail (0 page types, 1 pages, 2 page names), keeping the middle of the screen
  function toLevel(j) {
    const kk = j === 0 ? Math.min(k, LEVELS[0] * 0.8 / S) : j === 1 ? LEVELS[0] * 1.5 / S : LEVELS[1] * 1.15 / S;
    go((W / 2 - tx) / k, (H / 2 - ty) / k, kk, true);
  }
  function fit(animate) { go((bounds.x0 + bounds.x1) / 2, (bounds.y0 + bounds.y1) / 2, k0, animate); }
  const clampK = (v) => Math.max(k0 * 0.6, Math.min(Math.max(k0 * 40, 120 / S), v));
  // move to world point (x, y) at zoom kk, the point landing at screen point at (default: the middle)
  function go(x, y, kk, animate, at = null) {
    kk = clampK(kk);
    const ax = at ? at.px : W / 2, ay = at ? at.py : H / 2;
    const target = { k: kk, tx: ax - x * kk, ty: ay - y * kk };
    if (!animate || matchMedia("(prefers-reduced-motion: reduce)").matches) { anim = null; k = target.k; tx = target.tx; ty = target.ty; invalidate(); return; }
    const from = { k }, t0 = performance.now(), dur = 520;
    const fc = { x: (W / 2 - tx) / k, y: (H / 2 - ty) / k };       // a map's fly-to: zoom on the log scale, the centre moving
    anim = (now) => {
      const p = Math.min(1, (now - t0) / dur), e = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      const kk2 = Math.exp(Math.log(from.k) + (Math.log(target.k) - Math.log(from.k)) * e);
      const cx = fc.x + (x - fc.x) * e, cy = fc.y + (y - fc.y) * e;
      const sx = W / 2 + (ax - W / 2) * e, sy = H / 2 + (ay - H / 2) * e;
      k = kk2; tx = sx - cx * kk2; ty = sy - cy * kk2; invalidate();
      if (p >= 1) anim = null;
    };
    schedule();
  }
  function zoomAt(px, py, factor) {
    anim = null;                     // a zoom of the person's own stops a fly-to on the way
    const nk = clampK(k * factor), f = nk / k;
    tx = px - (px - tx) * f; ty = py - (py - ty) * f; k = nk; invalidate();
  }
  function panBy(dx, dy) { anim = null; tx += dx; ty += dy; invalidate(); }
  const level = () => (S * k < LEVELS[0] ? 0 : S * k < LEVELS[1] ? 1 : 2);
  const visible = (n) => (showRun || !n.captured) && !(covMode && bands.size && !bands.has(covBand(n)));
  const fillOf = (n) => colors[covMode ? covBand(n).token : n.type.token];
  const lit = (t) => !picked.size || picked.has(t);                      // a page type the legend's highlight keeps
  const dotR = () => Math.max(1.3, Math.min(6.5, 0.35 * S * k));
  const shownLink = (m, focus) => visible(m) && (showSite || !siteSet.has(m.i) || siteSet.has(focus.i));
  const inView = (n, m = 40) => n.sx > -m && n.sx < W + m && n.sy > -m && n.sy < H + m;

  // labels: where two would collide only the first shows, as on a map (a grid of cells keeps the check short)
  const CELL = 64;
  let taken = new Map(), room = 0, lastFont = "";
  function free(x, y, w, h) {
    const c0 = Math.floor(x / CELL), c1 = Math.floor((x + w) / CELL), r0 = Math.floor(y / CELL), r1 = Math.floor((y + h) / CELL);
    for (let i = c0; i <= c1; i++) {
      for (let j = r0; j <= r1; j++) {
        const cell = taken.get(i * 100003 + j);
        if (cell) for (const b of cell) if (x < b[0] + b[2] && x + w > b[0] && y < b[1] + b[3] && y + h > b[1]) return false;
      }
    }
    const b = [x, y, w, h];
    for (let i = c0; i <= c1; i++) for (let j = r0; j <= r1; j++) {
      const key = i * 100003 + j, cell = taken.get(key);
      if (cell) cell.push(b); else taken.set(key, [b]);
    }
    return true;
  }
  function width(c, text, f) {
    let m = widths.get(f);
    if (!m) widths.set(f, (m = new Map()));
    let w = m.get(text);
    if (w == null) { if (lastFont !== f) { c.font = f; lastFont = f; } w = c.measureText(text).width; m.set(text, w); }
    return w;
  }
  function label(c, text, x, y, f, color, center) {
    const w = width(c, text, f), lx = center ? x - w / 2 : x;
    if (!free(lx - 3 - room, y - 8 - room, w + 6 + 2 * room, 16 + 2 * room)) return;
    if (lastFont !== f) { c.font = f; lastFont = f; }
    c.strokeStyle = colors["--lm-halo"]; c.lineWidth = 4; c.strokeText(text, lx, y);
    c.fillStyle = color; c.fillText(text, lx, y);
  }

  // the map itself, into the layer: drawn again only when the view, the filters or the theme change
  function drawStatic() {
    const c = lctx, lvl = level(), r = dotR(), dim = picked.size > 0;
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.globalAlpha = 1;
    c.fillStyle = colors["--lm-bg"]; c.fillRect(0, 0, W, H);
    clampPan();
    for (const n of nodes) { n.sx = n.x * k + tx; n.sy = n.y * k + ty; }

    c.lineCap = "round";
    if (lvl === 0) {
      for (const v of typeLinks[showRun]) {
        c.strokeStyle = colors["--lm-link-agg"];
        c.globalAlpha = Math.min(0.75, 0.18 + Math.log2(v.pages.size + 1) * 0.07) * (lit(v.a) || lit(v.b) ? 1 : DIM);
        c.lineWidth = Math.max(0.6, Math.min(5, Math.log2(v.pages.size + 1) * 0.7));
        c.setLineDash(v.run === v.n ? [5, 4] : []);
        c.beginPath(); c.moveTo(v.a.cx * k + tx, v.a.cy * k + ty); c.lineTo(v.b.cx * k + tx, v.b.cy * k + ty); c.stroke();
      }
      c.setLineDash([]);
    } else {
      const base = lvl === 1 ? 0.09 : 0.2;
      for (const on of dim ? [false, true] : [true]) {      // highlighted: the other types' links faint, under
        c.globalAlpha = on ? base : base * DIM; c.strokeStyle = colors["--lm-link"]; c.lineWidth = 1; c.beginPath();
        for (const e of pageEdges) {
          if (e.run || !visible(e.a) || !visible(e.b) || (dim && (lit(e.a.type) || lit(e.b.type)) !== on)
            || !(inView(e.a, 0) || inView(e.b, 0))) continue;
          c.moveTo(e.a.sx, e.a.sy); c.lineTo(e.b.sx, e.b.sy);
        }
        c.stroke();
      }
      if (showRun) {
        c.globalAlpha = 0.9; c.strokeStyle = colors["--lm-run"]; c.lineWidth = 1.5; c.setLineDash([5, 4]); c.beginPath();
        for (const e of pageEdges) if (e.run && (inView(e.a, 0) || inView(e.b, 0))) { c.moveTo(e.a.sx, e.a.sy); c.lineTo(e.b.sx, e.b.sy); }
        c.stroke(); c.setLineDash([]);
      }
    }
    c.globalAlpha = 1;

    // dots: one fill a colour (the page type's; with coverage on, the band's), a surface ring between neighbours
    // a screen no test reaches: a hollow dot (its colour a thick ring), so colour is never the only cue (NEW-199)
    for (const [t, band] of types.flatMap((t) => (covMode ? COV.map((b) => [t, b]) : [[t, null]]))) {
      c.globalAlpha = lit(t) ? 1 : DIM;
      const ring = band && band.hollow && r >= 2.5 ? Math.max(1.5, r * 0.55) : 0, rr = r - ring / 2;
      c.fillStyle = colors[ring ? "--lm-bg" : band ? band.token : t.token]; c.beginPath();
      for (const n of t.nodes) {
        if (!visible(n) || !inView(n, 8) || (band && covBand(n) !== band)) continue;
        c.moveTo(n.sx + rr, n.sy); c.arc(n.sx, n.sy, rr, 0, Math.PI * 2);
      }
      c.fill();
      if (ring) { c.strokeStyle = colors[band.token]; c.lineWidth = ring; c.stroke(); }
      else if (r >= 3) { c.strokeStyle = colors["--lm-bg"]; c.lineWidth = 1; c.stroke(); }
    }
    c.globalAlpha = 1;
    if (showRun) {
      c.strokeStyle = colors["--lm-run"]; c.lineWidth = 1.6; c.setLineDash([2.5, 2]); c.beginPath();
      for (const n of nodes) if ((n.captured || n.snaps.length) && visible(n) && lit(n.type) && inView(n, 8)) { const rr = r + 3; c.moveTo(n.sx + rr, n.sy); c.arc(n.sx, n.sy, rr, 0, Math.PI * 2); }
      c.stroke(); c.setLineDash([]);
    }

    // labels: page types zoomed out, page names zoomed in
    c.textBaseline = "middle"; c.lineJoin = "round";
    taken = new Map(); lastFont = "";
    room = 0;
    const mr = map.getBoundingClientRect();         // no name under the level chips, the overview or the zoom buttons
    for (const o of [levels, mini, zoom]) {
      const r = o.getBoundingClientRect();
      if (r.width) free(r.left - mr.left - 4, r.top - mr.top - 4, r.width + 8, r.height + 8);
    }
    if (lvl < 2) {
      for (const t of types) {
        const sx = t.cx * k + tx, sy = t.cy * k + ty, rr = t.r * k;
        if (sx < -100 || sx > W + 100 || sy < -40 || sy > H + 40) continue;
        if (!showRun && t.nodes.every((n) => n.captured)) continue;
        if (lvl === 0 && rr < 9 && t.nodes.length < 20 && !picked.has(t)) continue;
        label(c, t.name, sx, lvl === 0 ? sy : sy - rr - 10, `700 ${lvl === 0 ? 12.5 : 13}px ${font}`, colors[lit(t) ? "--text" : "--muted"], true);
      }
    }
    if (lvl >= 1) {        // page names wherever they fit, the most linked-to pages first: zooming in shows more
      room = lvl === 1 ? 7 : 0;      // fewer names at the Pages level: each keeps some space around it
      let shown = 0;
      const f = `${lvl === 1 ? 11.5 : 12}px ${font}`;
      for (const n of ranked) {
        if (!visible(n) || !lit(n.type) || !inView(n, -4)) continue;
        if (++shown > 900) break;
        label(c, n.name.length > 28 ? `${n.name.slice(0, 27)}…` : n.name, n.sx + r + 5, n.sy, f, colors["--muted"], false);
      }
    }
    lv.forEach((s, j) => s.classList.toggle("on", j === lvl));
    lk = k; ltx = tx; lty = ty;
    drawMini();
  }

  // the highlight over the layer: the hovered or picked page's links and neighbours, the page list's page
  function draw() {
    const c = ctx, r = dotR(), focus = selected || hover;
    c.setTransform(1, 0, 0, 1, 0, 0); c.globalAlpha = 1;
    const ox = Math.round((tx - ltx) * dpr), oy = Math.round((ty - lty) * dpr);
    if (ox || oy) { c.fillStyle = colors["--lm-bg"]; c.fillRect(0, 0, cv.width, cv.height); }     // a drag: the map moved
    c.drawImage(layer, ox, oy);
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.lineCap = "round";
    if (focus) {            // its links: solid out, dashed in; its neighbours drawn again over them
      c.lineWidth = 1.6;
      c.strokeStyle = colors["--lm-in"]; c.setLineDash([4, 4]); c.globalAlpha = 0.85; c.beginPath();
      for (const m of focus.into) if (shownLink(m, focus)) { c.moveTo(m.sx, m.sy); c.lineTo(focus.sx, focus.sy); }
      c.stroke(); c.setLineDash([]);
      c.strokeStyle = colors["--lm-out"]; c.globalAlpha = 0.9; c.beginPath();
      for (const m of focus.out) if (shownLink(m, focus)) { c.moveTo(focus.sx, focus.sy); c.lineTo(m.sx, m.sy); }
      c.stroke(); c.globalAlpha = 1;
      const near = [...new Set([...focus.out, ...focus.into])].filter((m) => shownLink(m, focus) && inView(m, 8));
      for (const m of [...near, focus]) {
        c.fillStyle = fillOf(m); c.beginPath(); c.arc(m.sx, m.sy, r, 0, Math.PI * 2); c.fill();
      }
      c.strokeStyle = colors["--text"]; c.lineWidth = 1.2; c.beginPath();
      for (const m of near) { c.moveTo(m.sx + r + 1.5, m.sy); c.arc(m.sx, m.sy, r + 1.5, 0, Math.PI * 2); }
      c.stroke();
      c.strokeStyle = colors["--accent"]; c.lineWidth = 3; c.beginPath(); c.arc(focus.sx, focus.sy, r + 4, 0, Math.PI * 2); c.stroke();
    }
    const at = listFocused && cursor && cursor !== focus ? cursor : null;
    if (at) {               // the page list's page: a dashed ring
      c.fillStyle = fillOf(at); c.beginPath(); c.arc(at.sx, at.sy, r, 0, Math.PI * 2); c.fill();
      c.strokeStyle = colors["--accent"]; c.lineWidth = 2.5; c.setLineDash([4, 3]);
      c.beginPath(); c.arc(at.sx, at.sy, r + 5, 0, Math.PI * 2); c.stroke(); c.setLineDash([]);
    }
    c.textBaseline = "middle"; c.lineJoin = "round";
    for (const n of [focus, at]) {     // its name on a plate over the names under it
      if (!n) continue;
      const f = `700 13px ${font}`; c.font = f;
      const w = c.measureText(n.name).width, lx = n.sx + r + 8;
      c.fillStyle = colors["--lm-halo"]; c.beginPath(); c.roundRect ? c.roundRect(lx - 4, n.sy - 10, w + 8, 20, 4) : c.rect(lx - 4, n.sy - 10, w + 8, 20); c.fill();
      c.fillStyle = colors["--text"]; c.fillText(n.name, lx, n.sy);
    }
  }

  function drawMini() {
    const mw = mini.width, mh = mini.height;
    if (!mw || !mh) return;
    const s = Math.min(mw / (bounds.x1 - bounds.x0), mh / (bounds.y1 - bounds.y0));
    const ox = (mw - (bounds.x1 - bounds.x0) * s) / 2 - bounds.x0 * s, oy = (mh - (bounds.y1 - bounds.y0) * s) / 2 - bounds.y0 * s;
    if (!miniImage) {
      const off = document.createElement("canvas"); off.width = mw; off.height = mh; const o = off.getContext("2d");
      o.fillStyle = colors["--panel"]; o.fillRect(0, 0, mw, mh);
      const d = Math.max(1, dpr * Math.min(3, s * S * 0.6));
      for (const n of nodes) { if (visible(n)) { o.fillStyle = fillOf(n); o.fillRect(n.x * s + ox, n.y * s + oy, d, d); } }
      miniImage = off;
    }
    mctx.setTransform(1, 0, 0, 1, 0, 0); mctx.drawImage(miniImage, 0, 0);
    mctx.strokeStyle = colors["--accent"]; mctx.lineWidth = 2 * dpr;
    mctx.strokeRect((-tx / k) * s + ox, (-ty / k) * s + oy, (W / k) * s, (H / k) * s);
    Object.assign(mini.dataset, { s, ox, oy });
  }

  // ---------------- lifecycle: stops when the view is left ----------------
  const media = matchMedia("(prefers-color-scheme: dark)");
  const themeWatch = new MutationObserver(readColors);
  const ro = new ResizeObserver(resize);
  const outside = (e) => { if (alive() && !e.target.closest(".lm-search")) closeResults(); };
  // the map left the screen (another screen drawn over it): every watcher and listener goes with it
  function alive() {
    if (box.isConnected && card.isConnected) return true;
    if (!stopped) {
      stopped = true; anim = null;
      ro.disconnect(); themeWatch.disconnect(); media.removeEventListener("change", readColors);
      if (dprQuery) dprQuery.removeEventListener("change", onDpr);
      document.removeEventListener("click", outside); document.removeEventListener("keydown", keys2);
      document.removeEventListener("click", beforeExport, true);
      fullPage(false);
    }
    return false;
  }
  function frame(now) {
    pending = 0;
    if (!alive()) return;
    if (anim) anim(now);
    if (!W || !map.clientWidth) return;          // hidden (the other view shown): drawn when it shows again
    if ((window.devicePixelRatio || 1) !== dpr) { watchDpr(); resize(); }    // a density change no event told
    if (staticDirty && drag && moved && !pinch && k === lk && now - lastMove < 150) {
      // a drag moves the map as drawn (its links and names drawn afresh once the drag rests or ends)
      staticDirty = false; clampPan();
      for (const n of nodes) { n.sx = n.x * k + tx; n.sy = n.y * k + ty; }
      dirty = true; drawMini(); keepView();
      clearTimeout(restTimer); restTimer = setTimeout(invalidate, 160);
    } else if (staticDirty) {
      staticDirty = false; drawStatic(); keepView();
      if (ptr && !drag && !pinch) {                // the tooltip follows a zoom: the page now under the mouse
        const n = nodeAt(ptr.x, ptr.y);
        if (n !== hover) { hover = n; dirty = true; cv.style.cursor = n ? "pointer" : ""; }
        if (!tip.hidden || n) showTip(n, ptr.x, ptr.y);
      }
    }
    if (dirty) { dirty = false; draw(); }
    if (anim) schedule();
  }

  // "This view as HTML" (the top bar's Export) copies the screen's markup, where a canvas is empty: for the
  // moment of the export, a picture of the map (and of its overview) lies under each canvas, which the copy shows
  function beforeExport(e) {
    if (!e.target.closest || !e.target.closest('[data-export="html"]') || !alive() || !W || !map.clientWidth) return;
    if (dirty || staticDirty) { if (staticDirty) { staticDirty = false; drawStatic(); keepView(); } dirty = false; draw(); }
    map.querySelectorAll(".lm-snap").forEach((s) => s.remove());
    const snaps = [cv, mini].filter((c) => c.width && c.offsetWidth).map((c) => {
      const img = document.createElement("img");
      img.className = "lm-snap"; img.alt = c === cv ? "The link map as shown" : ""; img.src = canvasPng(c);
      img.style.cssText = `position:absolute;left:${c.offsetLeft}px;top:${c.offsetTop}px;width:${c.offsetWidth}px;`
        + `height:${c.offsetHeight}px;pointer-events:none;border-radius:${getComputedStyle(c).borderRadius}`;
      c.before(img); return img;
    });
    setTimeout(() => snaps.forEach((s) => s.remove()), 5000);
  }

  // ---------------- announcements (screen readers) ----------------
  let sayTimer = null;
  function say(text, wait = 0) {
    clearTimeout(sayTimer);
    sayTimer = setTimeout(() => { status.textContent = ""; setTimeout(() => { status.textContent = text; }, 30); }, wait);
  }

  // ---------------- full page: the search bar, map, legend and list fill the window; Tab stays in it ----------------
  let inerted = [];
  const FOCUSABLE = 'button, [href], input, select, textarea, summary, [tabindex]:not([tabindex="-1"])';
  const tabStops = () => [...box.querySelectorAll(FOCUSABLE)].filter((e) => !e.disabled && !e.closest("[hidden]")
    && !(e.closest("details:not([open])") && e.tagName !== "SUMMARY") && e.getClientRects().length);
  function fullPage(on) {
    if (box.classList.contains("lm-full") === on) return;
    box.classList.toggle("lm-full", on);
    document.body.classList.toggle("lm-noscroll", on);
    fullBtn.textContent = on ? "Exit full page" : "Full page";
    fullBtn.setAttribute("aria-pressed", String(on));
    if (on) {               // the rest of the screen (menu, top bar, jobs list) out of reach while the map fills the window;
      // the messages that are read out (a live region) stay
      for (let n = box; n.parentElement && n !== document.body; n = n.parentElement) {
        for (const s of n.parentElement.children) {
          if (s === n || s.inert || ["SCRIPT", "STYLE", "LINK", "TEMPLATE"].includes(s.tagName) || s.matches("[aria-live]")) continue;
          s.inert = true; inerted.push(s);
        }
      }
      cv.focus({ preventScroll: true });
    } else { inerted.forEach((s) => { s.inert = false; }); inerted = []; }
  }

  // Esc anywhere in the map view: the search results, then the picked page's panel, then full page.
  // Tab in full page goes round the map view's controls.
  function keys2(e) {
    if (!alive()) return;
    const full = box.classList.contains("lm-full");
    if (!full && !box.contains(document.activeElement)) return;
    if (e.key === "Tab" && full) {
      const stops = tabStops();
      if (!stops.length) return;
      const i = stops.indexOf(document.activeElement);
      if (i < 0) { (e.shiftKey ? stops[stops.length - 1] : stops[0]).focus(); e.preventDefault(); }
      else if (!e.shiftKey && i === stops.length - 1) { stops[0].focus(); e.preventDefault(); }
      else if (e.shiftKey && i === 0) { stops[stops.length - 1].focus(); e.preventDefault(); }
      return;
    }
    if (e.key !== "Escape" || e.defaultPrevented) return;
    if (!results.hidden) closeResults();
    else if (selected) select(null);
    else if (full) { fullPage(false); fullBtn.focus(); }
    else return;
    e.preventDefault();
  }

  // ---------------- pointer, wheel, keys ----------------
  function nodeAt(px, py) {
    let best = null, bd = Math.max(10, dotR() + 6);
    for (const n of nodes) { if (!visible(n)) continue; const d = Math.hypot(n.sx - px, n.sy - py); if (d < bd) { bd = d; best = n; } }
    return best;
  }
  const linkCount = (n) => {
    const out = n.out.filter((m) => !siteSet.has(m.i)).length, site = n.out.length - out;
    return `Links to ${plural(out, "page")}${site ? ` (+ ${site} header and footer)` : ""} · linked from ${plural(n.into.length, "page")}`;
  };
  function showTip(n, px, py) {
    if (!n) { tip.hidden = true; return; }
    tip.innerHTML = "";
    tip.append(el("b", null, n.name), el("div", "meta", n.type.name));
    if (covMode) tip.append(el("div", "meta", `Tests that reach this screen: ${n.tests} (${covBand(n).name.toLowerCase()})`));
    if (n.url) tip.append(el("div", "url", n.url));
    tip.append(el("div", "meta", siteSet.has(n.i) ? `In the header or footer: linked from ${plural(n.into.length, "page")}` : linkCount(n)));
    if (n.captured) tip.append(el("span", "lm-chip", "Only a test run reached it"));
    else if (n.snaps.length && showRun) tip.append(el("span", "lm-chip", plural(n.snaps.length, "test-run snapshot")));
    tip.hidden = false;
    const tw = tip.offsetWidth, th = tip.offsetHeight;
    tip.style.left = `${Math.max(8, Math.min(W - tw - 8, px + 14))}px`; tip.style.top = `${Math.max(8, Math.min(H - th - 8, py + 14))}px`;
  }

  // the page type whose area is under a point, zoomed out or part-way in (where its name is on the map)
  function typeAt(px, py) {
    if (level() > 1) return null;
    for (const t of types) {
      if (!showRun && t.nodes.every((n) => n.captured)) continue;
      if (Math.hypot(t.cx * k + tx - px, t.cy * k + ty - py) <= Math.max(14, t.r * k)) return t;
    }
    return null;
  }
  const pointers = new Map(); let drag = null, pinch = null, moved = false;
  cv.addEventListener("pointerdown", (e) => {
    try { cv.setPointerCapture(e.pointerId); } catch (err) { /* a pointer already gone */ }
    pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY }); moved = false;
    anim = null;                     // a hand on the map stops a fly-to on the way
    if (pointers.size === 1) drag = { x: e.offsetX, y: e.offsetY, tx, ty };
    if (pointers.size === 2) { const [a, b] = [...pointers.values()]; pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), k }; drag = null; }
  });
  cv.addEventListener("pointermove", (e) => {
    if (e.pointerType === "mouse") ptr = { x: e.offsetX, y: e.offsetY };
    if (pointers.has(e.pointerId)) pointers.set(e.pointerId, { x: e.offsetX, y: e.offsetY });
    if (pinch && pointers.size === 2) {
      const [a, b] = [...pointers.values()], d = Math.hypot(a.x - b.x, a.y - b.y);
      zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, (pinch.k * d / pinch.d) / k); moved = true; return;
    }
    if (drag) {
      const dx = e.offsetX - drag.x, dy = e.offsetY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) { moved = true; cv.classList.add("dragging"); }
      if (moved) { tx = drag.tx + dx; ty = drag.ty + dy; lastMove = performance.now(); invalidate(); showTip(null); return; }
    }
    const n = nodeAt(e.offsetX, e.offsetY);
    if (n !== hover) { hover = n; repaint(); }
    showTip(n, e.offsetX, e.offsetY);
    cv.style.cursor = n ? "pointer" : "";
  });
  function end(e) {
    pointers.delete(e.pointerId); cv.classList.remove("dragging");
    if (pointers.size < 2) pinch = null;
    if (drag && !moved) {
      const n = nodeAt(e.offsetX, e.offsetY), t = n ? null : typeAt(e.offsetX, e.offsetY);
      if (t) pickType(t, true); else select(n, false);
    }
    drag = null;
    if (tx !== ltx || ty !== lty || k !== lk) invalidate();       // the map moved as drawn: drawn afresh
  }
  // a cancelled touch (the browser took it over, a call came in) is no click: the picked page stays
  function cancel(e) {
    pointers.delete(e.pointerId); cv.classList.remove("dragging");
    if (pointers.size < 2) pinch = null;
    drag = null;
    if (tx !== ltx || ty !== lty || k !== lk) invalidate();
  }
  cv.addEventListener("pointerup", end); cv.addEventListener("pointercancel", cancel);
  cv.addEventListener("pointerleave", () => { ptr = null; if (!drag) { hover = null; showTip(null); repaint(); } });
  // The wheel: a pinch (Ctrl + wheel to the browser) or Ctrl / Cmd + wheel zooms; a plain wheel scrolls the page
  // until the map is clicked or focused (in full page it always zooms).
  let hintTimer = null;
  cv.addEventListener("wheel", (e) => {
    const engaged = document.activeElement === cv || box.classList.contains("lm-full");
    if (!(e.ctrlKey || e.metaKey) && !engaged) {
      hint.classList.add("on"); clearTimeout(hintTimer); hintTimer = setTimeout(() => hint.classList.remove("on"), 1400);
      return;
    }
    e.preventDefault();
    hint.classList.remove("on");
    const dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? H : 1);
    const rate = e.ctrlKey && Math.abs(dy) < 40 ? 0.012 : 0.0018;      // a pinch sends many small steps
    zoomAt(e.offsetX, e.offsetY, Math.exp(Math.max(-0.5, Math.min(0.5, -dy * rate))));
  }, { passive: false });
  cv.addEventListener("keydown", (e) => {
    const step = 60;
    if (e.key === "+" || e.key === "=") zoomAt(W / 2, H / 2, 1.4);
    else if (e.key === "-") zoomAt(W / 2, H / 2, 1 / 1.4);
    else if (e.key === "ArrowLeft") panBy(step, 0); else if (e.key === "ArrowRight") panBy(-step, 0);
    else if (e.key === "ArrowUp") panBy(0, step); else if (e.key === "ArrowDown") panBy(0, -step);
    else if (e.key === "0") fit(true);
    else return;
    e.preventDefault();
  });
  lv.forEach((b, j) => b.addEventListener("click", () => toLevel(j)));
  zin.addEventListener("click", () => zoomAt(W / 2, H / 2, 1.6));
  zout.addEventListener("click", () => zoomAt(W / 2, H / 2, 1 / 1.6));
  fitBtn.addEventListener("click", () => { select(null); fit(true); });
  mini.addEventListener("click", (e) => {
    const s = +mini.dataset.s, ox = +mini.dataset.ox, oy = +mini.dataset.oy;
    go((e.offsetX * dpr - ox) / s, (e.offsetY * dpr - oy) / s, k, true);
  });
  runBox.addEventListener("change", () => {
    showRun = runBox.checked; if (selected && !visible(selected)) select(null);
    if (hover && !visible(hover)) { hover = null; showTip(null); }
    miniImage = null; invalidate(); renderList();
  });
  siteBox.addEventListener("change", () => { showSite = siteBox.checked; invalidate(); if (selected) renderPanel(selected); });
  covBox.addEventListener("change", () => {
    covMode = covBox.checked; covRow.hidden = !covMode; typeRow.hidden = covMode;
    if (covMode && picked.size) setPicked([]);           // the page types' highlight is not on screen while coloured
    if (!covMode) bands.clear();
    showBands();
  });

  // ---------------- the coverage bands (NEW-199): a band shows only its screens ----------------
  function pickBand(b) {
    if (bands.has(b)) bands.delete(b); else bands.add(b);
    showBands();
    const shown = screens.filter((s) => s.nodes.some(visible)).length;
    say(bands.size ? `${plural(shown, "screen")} shown: ${[...bands].map((x) => x.name).join(", ")}.` : `Every screen shown: ${plural(shown, "screen")}.`);
  }
  function showBands() {
    for (const [b, bt] of bandBtns) bt.setAttribute("aria-pressed", String(bands.has(b)));
    if (selected && !visible(selected)) select(null);
    if (hover && !visible(hover)) { hover = null; showTip(null); }
    miniImage = null; invalidate(); renderList(); keepView();
  }

  // ---------------- the legend's highlight ----------------
  function setPicked(list) {
    picked.clear(); list.forEach((t) => picked.add(t));
    for (const [t, b] of typeBtns) b.setAttribute("aria-pressed", String(picked.has(t)));
    clearBtn.hidden = !picked.size;
    invalidate(); renderList();
    const pages = listed.filter((n) => visible(n) && lit(n.type)).length;
    say(picked.size ? `Highlighted: ${[...picked].map((t) => t.name).join(", ")}. ${plural(pages, "page")} in the page list.`
      : `Every page type shown: ${plural(pages, "page")}.`);
  }
  function pickType(t, fromMap = false) {
    const next = new Set(picked);
    if (next.has(t) && !(fromMap && next.size > 1)) next.delete(t); else next.add(t);
    setPicked([...next]); fitTypes([...next], true);
  }

  // ---------------- the picked page ----------------
  let opener = null;
  // fly: move the map to it; focus: the panel takes the focus (a keyboard pick; Esc gives it back)
  function select(n, fly, focus = false) {
    const was = selected;
    if (n && !was) opener = document.activeElement;
    selected = n; repaint(); keepView();
    if (opts.onPage && (n ? n.folder : null) !== (was ? was.folder : null)) opts.onPage(n ? n.folder : null);
    if (!n) {
      const inPanel = panel.contains(document.activeElement);
      panel.hidden = true;
      if (inPanel || document.activeElement === document.body) {
        const back = opener && opener.isConnected && !opener.closest("[hidden]") ? opener : cv;
        back.focus({ preventScroll: true });
      }
      opener = null;
      return;
    }
    renderPanel(n);
    if (fly) go(n.x, n.y, Math.max(k, LEVELS[1] / S * 0.7), true, freeCentre());
    if (optionOf.has(n)) setCursor(n, false);
    if (focus) panel.querySelector("h2").focus({ preventScroll: true });
  }
  function pageButton(m) {
    const li = el("li"), bt = el("button"); bt.type = "button";
    bt.append(dot(m.type.token), el("span", null, m.name), el("span", "n", m.captured ? "only a test run reached it" : m.type.name));
    bt.addEventListener("click", () => select(m, true, true)); li.append(bt); return li;
  }
  function listOf(title, items, extra) {
    const wrap = el("div");
    wrap.append(el("div", "k", `${title} (${items.length.toLocaleString()}${extra ? ` + ${extra}` : ""})`));
    const ul = el("ul"), byType = new Map();
    for (const m of items) byType.set(m.type, [...(byType.get(m.type) || []), m]);
    [...byType.entries()].sort((a, b) => b[1].length - a[1].length).forEach(([t, ms]) => {
      ms.slice(0, ms.length > 3 ? 2 : 3).forEach((m) => ul.append(pageButton(m)));
      if (ms.length > 3) {           // opens the rest of that type in place (BUG-35: every linked page is listed)
        const li = el("li", "more"), b = el("button", "linkbtn", `and ${(ms.length - 2).toLocaleString()} more: ${t.name}`);
        b.type = "button";
        b.addEventListener("click", () => {
          const rest = ms.slice(2).map(pageButton);
          li.replaceWith(...rest);
          rest[0].querySelector("button").focus();
        });
        li.append(b); ul.append(li);
      }
    });
    if (!items.length) ul.append(el("li", "more", "none"));
    wrap.append(ul); return wrap;
  }
  function renderPanel(n) {
    panel.innerHTML = ""; panel.hidden = false;
    const head = el("header"), d = dot(n.type.token); d.style.marginTop = "7px";
    const tt = el("div"); tt.style.minWidth = "0";
    const h = el("h2", null, n.name); h.tabIndex = -1;
    tt.append(h, el("div", "muted", n.type.name));
    if (g.coverage) tt.append(el("div", "small", `Tests that reach this screen: ${n.tests} (${covBand(n).name.toLowerCase()})`
      + (n.screen.nodes.length > 1 ? `; ${plural(n.screen.nodes.length - 1, "other page")} of the same screen` : "")));
    if (n.url) tt.append(el("div", "url", n.url));
    const x = el("button", "close", "×"); x.type = "button"; x.setAttribute("aria-label", "Close");
    x.title = "Close (Esc)";
    x.addEventListener("click", () => select(null));
    head.append(d, tt, x); panel.append(head);
    const body = el("div", "body");
    if (n.captured) {
      const c = el("div");
      c.append(el("span", "lm-chip", "Only a test run reached it"));
      c.append(el("div", "small", `Saved by test "${n.captured.test}", step ${n.captured.step}: no crawled page matches it, a screen only a test run reached.`
        + (n.from.length ? " The test came from:" : "")));
      const ul = el("ul"); n.from.forEach((m) => ul.append(pageButton(m))); c.append(ul);
      body.append(c);
    }
    if (n.snaps.length) {           // NEW-200: the snapshots test runs saved of this screen, shown on its dot
      const c = el("div", "lm-snaps");
      c.append(el("span", "lm-chip", plural(n.snaps.length, "test-run snapshot")),
        el("div", "small", "Test runs saved this screen: their tests count for it."));
      const ul = el("ul");
      n.snaps.forEach((s) => ul.append(el("li", "small", `Test "${s.test}", step ${s.step}`)));
      c.append(ul); body.append(c);
    }
    const site = siteSet.has(n.i);
    const outs = n.out.filter((m) => shownLink(m, n));
    const hiddenSite = showSite || site ? 0 : n.out.filter((m) => siteSet.has(m.i)).length;
    body.append(listOf("Links to", outs, hiddenSite ? `${hiddenSite} header and footer` : ""));
    body.append(listOf("Linked from", n.into.filter(visible)));
    const row = el("div", "toolbar");
    const z = el("button", "btn", "Zoom to it"); z.type = "button";
    z.addEventListener("click", () => go(n.x, n.y, Math.max(k, LEVELS[1] / S * 1.3), true, freeCentre()));
    row.append(z);
    if (opts.pageHref) { const a = el("a", "btn", "Open the page"); a.href = opts.pageHref(n.folder); row.append(a); }
    body.append(row);
    if (opts.pageTests) { const t = el("div"); body.append(t); opts.pageTests(t, n.folder); }       // FEA-03
    panel.append(body);
  }

  // ---------------- the page list ----------------
  let flat = [], optionOf = new Map(), typed = "", typedAt = 0;
  function renderList() {
    flat = listed.filter((n) => visible(n) && lit(n.type));
    summary.textContent = "";
    summary.append(picked.size ? "Pages of the highlighted types as a list " : "Pages as a list ",
      el("span", "muted", `(${flat.length.toLocaleString()}: for the keyboard and screen readers)`));
    if (!list.open) { optionOf = new Map(); listbox.replaceChildren(); return; }
    const frag = document.createDocumentFragment();
    optionOf = new Map();
    let group = null, type = null;
    for (const n of flat) {
      if (n.type !== type) {
        type = n.type;
        group = el("div", "lm-group"); group.setAttribute("role", "group");
        group.setAttribute("aria-label", `${type.name}: ${plural(type.nodes.filter(visible).length, "page")}`);
        const gh = el("div", "lm-gh"); gh.setAttribute("aria-hidden", "true");
        gh.append(dot(type.token), `${type.name} · ${type.nodes.filter(visible).length.toLocaleString()}`);
        group.append(gh); frag.append(group);
      }
      const o = el("div"); o.setAttribute("role", "option"); o.id = `${uid}-o${n.i}`; o.setAttribute("aria-selected", "false");
      const meta = n.captured ? "only a test run reached it" : siteSet.has(n.i) ? "header or footer" : `linked from ${n.into.length.toLocaleString()}`;
      o.append(dot(n.type.token), el("span", null, n.name), el("span", "n", meta));
      o.dataset.i = n.i;
      group.append(o); optionOf.set(n, o);
    }
    if (!flat.length) frag.append(el("div", "lm-empty", "No page to list."));
    listbox.replaceChildren(frag);
    const keep = cursor && optionOf.has(cursor) ? cursor : selected && optionOf.has(selected) ? selected : null;
    cursor = null; listbox.removeAttribute("aria-activedescendant");
    if (keep) setCursor(keep, false);
  }
  // the list's current page: marked in the list (aria-activedescendant) and ringed on the map, moved into view
  function setCursor(n, pan) {
    if (cursor && optionOf.has(cursor)) optionOf.get(cursor).setAttribute("aria-selected", "false");
    cursor = n;
    const o = optionOf.get(n);
    if (!o) return;
    o.setAttribute("aria-selected", "true"); listbox.setAttribute("aria-activedescendant", o.id);
    o.scrollIntoView({ block: "nearest" });
    repaint();
    if (pan && W && (hidden(n) || level() === 0)) go(n.x, n.y, Math.max(k, LEVELS[0] / S * 1.6), true, freeCentre());
  }
  list.addEventListener("toggle", () => { renderList(); keepView(); });
  listbox.addEventListener("focus", () => {
    listFocused = true;
    if (!cursor && flat.length) setCursor(selected && optionOf.has(selected) ? selected : flat[0], true);
    repaint();
  });
  listbox.addEventListener("blur", () => { listFocused = false; repaint(); });
  listbox.addEventListener("click", (e) => {
    const o = e.target.closest('[role="option"]');
    if (!o) return;
    const n = nodes[Number(o.dataset.i)];
    listbox.focus({ preventScroll: true }); setCursor(n, false); select(n, true, true);
  });
  listbox.addEventListener("keydown", (e) => {
    if (!flat.length) return;
    const i = Math.max(0, flat.indexOf(cursor));
    const to = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: flat.length - 1, PageDown: i + 10, PageUp: i - 10 }[e.key];
    if (to != null) { setCursor(flat[Math.max(0, Math.min(flat.length - 1, to))], true); e.preventDefault(); return; }
    if ((e.key === "Enter" || e.key === " ") && cursor) { select(cursor, true, true); e.preventDefault(); return; }
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {     // type-ahead: the next page whose name starts so
      const now = performance.now();
      typed = (now - typedAt > 800 ? "" : typed) + e.key.toLowerCase(); typedAt = now;
      const from = typed.length > 1 ? i : i + 1;
      for (let j = 0; j < flat.length; j++) {
        const n = flat[(from + j) % flat.length];
        if (n.name.toLowerCase().startsWith(typed)) { setCursor(n, true); break; }
      }
      e.preventDefault();
    }
  });

  // ---------------- search ----------------
  let hits = [], at = -1;
  function closeResults() {
    results.hidden = true; q.setAttribute("aria-expanded", "false"); q.removeAttribute("aria-activedescendant");
  }
  function find() {
    const s = q.value.trim().toLowerCase();
    results.innerHTML = ""; hits = []; at = -1; q.removeAttribute("aria-activedescendant");
    if (s.length < 2) { closeResults(); return; }
    // the best matches first (BUG-36): a name that starts with it, a name holding it, an address or folder holding
    // it, then pages of a type named like it; then the most linked-to
    const rank = (n) => {
      const name = n.name.toLowerCase();
      if (name.startsWith(s)) return 0;
      if (name.includes(s)) return 1;
      if (n.url.toLowerCase().includes(s) || n.folder.toLowerCase().includes(s)) return 2;
      return n.type.name.toLowerCase().includes(s) ? 3 : -1;
    };
    const all = nodes.filter(visible).map((n) => [rank(n), n]).filter(([r]) => r >= 0)
      .sort((a, b) => a[0] - b[0] || b[1].into.length - a[1].into.length);
    hits = all.slice(0, 8).map(([, n]) => n);
    hits.forEach((n, j) => {
      const b = el("button", "lm-result"); b.type = "button"; b.setAttribute("role", "option"); b.id = `${uid}-hit${j}`;
      b.setAttribute("aria-selected", "false"); b.tabIndex = -1;
      b.append(dot(n.type.token), el("span", null, n.name), el("small", null, n.type.name));
      b.addEventListener("click", () => choose(n)); results.append(b);
    });
    if (!hits.length) {
      const none = el("div", "lm-result muted", "No page matches"); none.setAttribute("role", "option"); none.setAttribute("aria-disabled", "true");
      results.append(none);
    }
    results.hidden = false; q.setAttribute("aria-expanded", "true");
    say(!all.length ? "No page matches" : `${plural(all.length, "page")} found${all.length > hits.length ? `, the first ${hits.length} listed` : ""}: `
      + `${hits[0].name} first. Down arrow to choose, Enter to open.`, 400);
  }
  function choose(n) { closeResults(); select(n, true, true); }
  q.addEventListener("input", find);
  q.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && hits.length) at = Math.min(hits.length - 1, at + 1);
    else if (e.key === "ArrowUp" && hits.length) at = Math.max(0, at - 1);
    else if (e.key === "Enter") { if (hits.length && !results.hidden) choose(hits[Math.max(0, at)]); e.preventDefault(); return; }
    else if (e.key === "Escape") { if (results.hidden) return; closeResults(); e.preventDefault(); return; } else return;
    e.preventDefault();
    [...results.children].forEach((c, j) => c.setAttribute("aria-selected", String(j === at)));
    if (at >= 0) q.setAttribute("aria-activedescendant", `${uid}-hit${at}`);
  });

  // ---------------- start ----------------
  styles(readColors);
  readColors();
  media.addEventListener("change", readColors);
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  document.addEventListener("click", outside);
  document.addEventListener("click", beforeExport, true);
  document.addEventListener("keydown", keys2);
  watchDpr();
  fullBtn.addEventListener("click", () => fullPage(!box.classList.contains("lm-full")));
  for (const [t, b] of typeBtns) b.setAttribute("aria-pressed", String(picked.has(t)));
  clearBtn.hidden = !picked.size;
  for (const [b, bt] of bandBtns) bt.setAttribute("aria-pressed", String(bands.has(b)));
  if (picked.size && others.some((t) => picked.has(t))) { otherRow.hidden = false; legend.querySelector(".lm-more").setAttribute("aria-expanded", "true"); }
  list.open = !!view.list;
  renderList();
  ro.observe(map);
  resize();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (alive()) readColors(); });
  schedule();
}
