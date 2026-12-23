// The link map's data and layout: the page types packed, their pages in a sunflower, the links between them.
// No drawing here: buildModel(g) is what the map draws and answers questions from.

export const S = 6;                        // world units between neighbour dots of a type
export const HUES = 8;                     // the largest page types get a colour each (fixed order); the rest share one grey

// Circles packed around the first (largest) one, each placed at the first free spot on a spiral.
function pack(items, gap) {
  const placed = [];
  for (const c of items.slice().sort((a, b) => b.r - a.r)) {
    c.x = 0; c.y = 0;
    if (placed.length) {
      for (let k = 1; k < 400000; k++) {
        const a = k * 0.21, d = k * 0.35, x = d * Math.cos(a), y = d * Math.sin(a);
        if (placed.every((p) => Math.hypot(p.x - x, p.y - y) >= p.r + c.r + gap)) { c.x = x; c.y = y; break; }
      }
    }
    placed.push(c);
  }
}

// g: GET /api/appmap/{app}/linkmap. opts.pageHref(folder): the page's detail link. opts.view: the map's view, kept

// g: GET /api/appmap/{app}/linkmap. Returns the page types, pages, links, bounds and the lists the map uses.
export function buildModel(g) {
  let hue = 0;
  const types = g.types.map((t) => ({ ...t, nodes: [], token: t.type && hue < HUES ? `--lm-${++hue}` : "--lm-other" }));
  // NEW-200: a node's screen (the crawled pages of one URL pattern and page type, and the test runs' snapshots that
  // join it) and the snapshots its dot shows (snaps); captured: a screen only a test run reached (no crawled page)
  const nodes = g.nodes.map((v, i) => ({ i, folder: v.f, name: v.n || v.f, url: v.u || "", type: types[v.t], captured: v.c || null, tests: v.k || 0,
    screen: v.s ?? i, snaps: v.r || [], out: [], into: [], from: [], x: 0, y: 0, sx: 0, sy: 0 }));
  nodes.forEach((n) => n.type.nodes.push(n));
  const screens = (g.screens || g.nodes.map((v) => ({ k: v.k }))).map((s, i) => ({ i, tests: s.k || 0, unmatched: !!s.x, nodes: [] }));
  nodes.forEach((n) => { n.screen = screens[n.screen] || screens[n.i]; n.screen.nodes.push(n); });
  const byFolder = new Map(nodes.map((n) => [n.folder, n]));
  const siteSet = new Set(g.site);
  const runSet = new Set();
  for (let j = 0; j < g.run.length; j += 2) {
    runSet.add(g.run[j] * nodes.length + g.run[j + 1]);
    nodes[g.run[j + 1]].from.push(nodes[g.run[j]]);
  }
  const edges = [];
  for (let j = 0; j < g.links.length; j += 2) {
    const a = nodes[g.links[j]], b = nodes[g.links[j + 1]];
    if (!a || !b || a === b) continue;
    a.out.push(b); b.into.push(a);
    edges.push({ a, b, run: runSet.has(a.i * nodes.length + b.i), site: siteSet.has(b.i) });
  }
  const pageEdges = edges.filter((e) => !e.site);
  const ranked = nodes.slice().sort((a, b) => b.into.length - a.into.length || a.name.localeCompare(b.name));

  // ---------------- layout: page types packed, their pages in a sunflower ----------------
  for (const t of types) t.r = S * Math.sqrt(t.nodes.length) + S * 1.6;
  pack(types, 10);
  for (const t of types) {
    t.cx = t.x; t.cy = t.y;
    t.nodes.forEach((n, j) => {
      const rr = t.nodes.length > 1 ? S * Math.sqrt(j + 0.5) : 0, a = j * 2.399963;
      n.x = t.cx + rr * Math.cos(a); n.y = t.cy + rr * Math.sin(a);
    });
  }
  const bounds = { x0: Math.min(...types.map((t) => t.cx - t.r)) - 30, x1: Math.max(...types.map((t) => t.cx + t.r)) + 30,
    y0: Math.min(...types.map((t) => t.cy - t.r)) - 30, y1: Math.max(...types.map((t) => t.cy + t.r)) + 30 };
  // zoomed out: how many pages of one type link to another (the header and footer left out); twice: with the pages
  // found in test runs, and without them (their links hidden with them)
  const typeLinksOf = (withRun) => {
    const m = new Map();
    for (const e of pageEdges) {
      if (e.a.type === e.b.type || (!withRun && (e.a.captured || e.b.captured))) continue;
      const key = `${e.a.type.type}>${e.b.type.type}`;
      const v = m.get(key) || { a: e.a.type, b: e.b.type, pages: new Set(), n: 0, run: 0 };
      v.pages.add(e.a.i); v.n++; v.run += e.run ? 1 : 0; m.set(key, v);
    }
    return [...m.values()];
  };
  const typeLinks = { true: typeLinksOf(true), false: typeLinksOf(false) };
  // the page list's order: page types as the legend has them, their pages by name
  const listed = types.flatMap((t) => t.nodes.slice().sort((a, b) => a.name.localeCompare(b.name)));
  return { types, nodes, screens, byFolder, siteSet, runSet, edges, pageEdges, ranked, bounds, typeLinks, listed };
}
