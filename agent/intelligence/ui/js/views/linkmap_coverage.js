// The link map's test coverage (FEA-02): a page's colour by how many of the application's tests reach its screen (the
// API's node k: the screen's pages on its tests' routes in their latest builds, and the snapshots its tests' runs
// saved of it - NEW-200), with its legend: the bands count screens, never the snapshots as pages of their own.
// The colours are linkmap.css's --lm-cov-* tokens, four hues far apart; a band is never told by colour alone: it is
// named in the legend, the dot's tooltip and the page's panel, and a screen no test reaches is a hollow dot (NEW-199).

export const COV = [
  { token: "--lm-cov-0", name: "No test", hollow: true, has: (k) => !k },
  { token: "--lm-cov-1", name: "1 test", has: (k) => k === 1 },
  { token: "--lm-cov-2", name: "2 to 4 tests", has: (k) => k >= 2 && k <= 4 },
  { token: "--lm-cov-3", name: "5 tests or more", has: (k) => k >= 5 },
];

export const covBand = (n) => COV.find((b) => b.has(n.tests)) || COV[0];

// "Tests reach N of M screens", and what it is read from (the snapshots counted for their screen, not as pages).
export function coverageSummary(coverage, plural) {
  const total = coverage.screens ?? 0, reached = coverage.touched ?? 0;
  const snaps = coverage.snapshots ? ` The ${plural(coverage.snapshots, "snapshot")} test runs saved count for the screen they show`
    + (coverage.unmatched ? `; ${plural(coverage.unmatched, "screen")} only a test run reached.` : ".") : "";
  return [`Tests reach ${reached.toLocaleString()} of ${plural(total, "screen")}`,
    `${total ? Math.round((100 * reached) / total) : 0}% · from the latest builds of the application's ${plural(coverage.tests || 0, "test")}.${snaps}`];
}

// The legend's coverage row (NEW-199: at the top, in place of the page types, while the map is coloured by coverage):
// the summary, then each band a button with its count of screens that shows only those screens (onPick(band)).
// -> {row, buttons: Map(band -> button)}
export function coverageLegend(el, dot, plural, screens, coverage, onPick) {
  const row = el("div", "lm-cov");
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", "Test coverage");
  const [head, note] = coverageSummary(coverage, plural);
  const sum = el("div", "lm-covsum");
  sum.append(el("b", null, head), el("span", "muted small", ` · ${note}`));
  row.append(sum);
  const buttons = new Map();
  for (const b of COV) {
    const count = screens.filter((s) => covBand(s) === b).length;
    const bt = el("button", "lm-band"); bt.type = "button"; bt.setAttribute("aria-pressed", "false");
    const d = dot(b.token);
    if (b.hollow) { d.classList.add("hollow"); d.style.background = ""; d.style.borderColor = `var(${b.token})`; }
    bt.append(d, `${b.name} · ${plural(count, "screen")}`);
    bt.title = `Show only the screens with ${b.name.toLowerCase()}`;
    bt.addEventListener("click", () => onPick(b));
    buttons.set(b, bt); row.append(bt);
  }
  return { row, buttons };
}
