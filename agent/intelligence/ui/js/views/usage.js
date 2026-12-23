// Keyword usage identifier (4.9.9): which keywords each test case uses, and which test cases use each keyword -
// directly (a line of the test, or its suite's setup / teardown) or through other keywords.

import { api, esc, fileLink, table, urlState, $, $$, scope } from "../ui.js";
import { keywordTabs } from "./keywords.js";

const KIND_LABEL = { shared: "Shared", app: "Application", flow: "Flow", page: "Page", test: "Test suite", other: "Other" };
const KEY = "qeip.usage.filters";
const enc = encodeURIComponent;
const short = (f) => (f || "").split(/[\\/]/).pop();

function caseLink(c) {
  return c.kind === "scenario" ? `<a href="#/asb/scenario/${enc(c.id)}">${esc(c.name)}</a> <span class="badge">scenario</span>`
    : `${fileLink(c.file, c.name)} <span class="small muted">${esc(short(c.file))}:${c.line}</span>`;
}

function howText(u) {
  return u.how === "through" ? `through ${u.via}` : u.how === "direct" ? "direct" : u.how;
}

// The selected application's keywords and test cases, with the shared keywords; another application's stay out.
function ownUsage(d) {
  const own = d.apps.find((a) => a.toLowerCase() === String(scope.app || "").toLowerCase());
  const keywords = d.keywords.filter((k) => !k.app || k.app === own);
  const cases = d.cases.filter((c) => c.kind === "scenario" || c.app === own);
  return { ...d, apps: own ? [own] : [], keywords, cases,
    counts: { ...d.counts, keywords: keywords.length, tests: cases.filter((c) => c.kind !== "scenario").length,
      unused: keywords.filter((k) => !(k.uses || []).length).length } };
}

// The keyword table: sorted by a click on a heading (the sort kept in the address).
const KEYWORD_COLUMNS = [
  { id: "keyword", label: "Keyword", sort: (k) => k.name, html: (k) => `<a href="#/asb/keywords/${enc(k.id)}">${esc(k.name)}</a>${k.app ? ` <span class="badge">${esc(k.app)}</span>` : ""}` },
  { id: "file", label: "File", cls: "small", sort: (k) => k.file_name, html: (k) => `${esc(k.file_name)} <span class="muted">${esc(KIND_LABEL[k.kind] || k.kind)}</span>` },
  { id: "direct", label: "Direct", cls: "num", value: (k) => k.direct },
  { id: "through", label: "Through keywords", cls: "num", value: (k) => k.uses.length - k.direct },
  { id: "cases", label: "Test cases", sort: (k) => k.uses.length, html: (k) => k.uses.length ? `<details><summary class="small">${k.uses.length} test case${k.uses.length === 1 ? "" : "s"}</summary><ul class="small usagelist">${k.uses.map((u) => `<li>${caseLink(u)} <span class="${u.depth ? "muted" : ""}">${esc(howText(u))}</span></li>`).join("")}</ul></details>` : '<span class="badge warn">not used</span>' },
];

export async function usage(page) {
  // what is shown (by keyword or by test case), the filters and the search are kept in the address (Back, a shared
  // link); all but the search also for the next visit
  const { state: f, save } = urlState({ show: "keyword", app: "", kind: "", usage: "", scenarios: "1", q: "" }, KEY,
    { remember: ["show", "app", "kind", "usage", "scenarios"] });
  if (f.show !== "case") f.show = "keyword";
  page.innerHTML = `<h1>Keywords</h1>${keywordTabs("usage")}<p class="sub">Which keywords each test case uses, and which test cases use each keyword</p><span class="spin"></span>`;
  let d = ownUsage(await api(`/api/keyword-usage?scenarios=${f.scenarios === "1" ? 1 : 0}`));

  function shell() {
    page.innerHTML = `<h1>Keywords</h1>${keywordTabs("usage")}
      <p class="sub">${d.counts.keywords} keywords, ${d.counts.tests} tests${d.counts.scenarios ? ` and ${d.counts.scenarios} scenarios` : ""}; ${d.counts.unused} keywords used by none</p>
      <div class="card"><div class="toolbar kwfilters">
        <label class="small">Show <select data-f="show"><option value="keyword">By keyword</option><option value="case">By test case</option></select></label>
        <label class="small">Application <select data-f="app"><option value="">All</option><option value="_shared">Shared</option>${d.apps.map((a) => `<option>${esc(a)}</option>`).join("")}</select></label>
        <label class="small" data-only="keyword">Type <select data-f="kind"><option value="">All</option>${d.kinds.map((k) => `<option value="${k}">${KIND_LABEL[k] || k}</option>`).join("")}</select></label>
        <label class="small" data-only="keyword">Used <select data-f="usage"><option value="">All</option><option value="direct">Directly by a test case</option><option value="any">By a test case, directly or through keywords</option><option value="none">By no test case</option></select></label>
        <label class="check small"><input type="checkbox" data-f="scenarios"> Include scenarios</label>
        <input type="search" data-f="q" placeholder="Search keyword, test case, file…" aria-label="Search" style="flex:1 1 240px" value="${esc(f.q)}">
        <span class="small muted" data-count></span>
        <a class="btn sm" data-csv href="#">Download CSV</a></div></div>
      <div data-list style="margin-top:12px"></div>`;
    for (const k of ["show", "app", "kind", "usage"]) {
      const sel = $(`[data-f="${k}"]`, page);
      if (![...sel.options].some((o) => o.value === f[k])) f[k] = sel.options[0].value;      // an old link's value
      sel.value = f[k];
    }
    $('[data-f="scenarios"]', page).checked = f.scenarios === "1";
    $$("select[data-f]", page).forEach((s) => s.addEventListener("change", () => { f[s.dataset.f] = s.value; save(); tabs(); render(); }));
    $('[data-f="q"]', page).addEventListener("input", (e) => { f.q = e.target.value; save(); render(); });
    $('[data-f="scenarios"]', page).addEventListener("change", async (e) => {
      f.scenarios = e.target.checked ? "1" : ""; save();
      d = ownUsage(await api(`/api/keyword-usage?scenarios=${f.scenarios === "1" ? 1 : 0}`)); shell();
    });
    $("[data-csv]", page).addEventListener("click", (e) => { e.preventDefault(); location.href = `/api/keyword-usage.csv?scenarios=${f.scenarios === "1" ? 1 : 0}`; });
    tabs(); render();
  }

  function tabs() {
    $$("[data-only]", page).forEach((el) => { el.style.display = el.dataset.only === f.show ? "" : "none"; });
  }

  const appOk = (app) => !f.app || (f.app === "_shared" ? !app : app === f.app);

  function render() {
    const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    const box = $("[data-list]", page);
    if (f.show === "keyword") {
      const rows = d.keywords.filter((k) => appOk(k.app) && (!f.kind || k.kind === f.kind)
        && (!f.usage || (f.usage === "direct" ? k.direct > 0 : f.usage === "any" ? k.uses.length > 0 : !k.uses.length))
        && (!words.length || words.every((w) => `${k.name} ${k.file} ${k.uses.map((u) => u.name).join(" ")}`.toLowerCase().includes(w))));
      $("[data-count]", page).textContent = `${rows.length} of ${d.keywords.length} keywords`;
      box.innerHTML = `<div class="card">${table(KEYWORD_COLUMNS, rows, { empty: "No keyword matches.", sortParam: "sort" })}</div>`;
    } else {
      const cases = d.cases.filter((c) => (c.kind === "scenario" || appOk(c.app))
        && (!words.length || words.every((w) => `${c.name} ${c.file || ""} ${c.keywords.map((k) => k.name).join(" ")}`.toLowerCase().includes(w))));
      $("[data-count]", page).textContent = `${cases.length} of ${d.cases.length} test cases`;
      box.innerHTML = cases.length ? cases.map((c) => `<div class="card usagecase"><h2 style="margin-top:0">${caseLink(c)}</h2>
          <div class="small muted">${c.direct} keyword${c.direct === 1 ? "" : "s"} called directly, ${c.through} more through them</div>
          <div class="tw"><table><thead><tr><th>Keyword</th><th>File</th><th>How</th></tr></thead><tbody>
          ${c.keywords.map((k) => `<tr class="${k.depth ? "through" : ""}"><td style="padding-left:${8 + Math.min(k.depth, 4) * 14}px"><a href="#/asb/keywords/${enc(k.id)}">${esc(k.name)}</a></td>
            <td class="small">${esc(short(k.file))}</td><td class="small">${esc(howText(k))}</td></tr>`).join("")}</tbody></table></div></div>`).join("")
        : '<div class="card"><div class="empty">No test case matches.</div></div>';
    }
  }

  shell();
}
