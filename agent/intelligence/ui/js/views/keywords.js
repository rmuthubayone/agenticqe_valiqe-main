// Keyword catalog (4.9.1, first part of the Automation Scenario Builder): the Robot framework's keywords
// (Resources/, Apps/<app>/..., Tests/) listed by file; filters, then search; a keyword's details on the right.

import { api, esc, errorText, fileLink, urlState, hashQuery, $, $$ } from "../ui.js";

const KIND_LABEL = { shared: "Shared", app: "Application", flow: "Flow", page: "Page", test: "Test suite", other: "Other" };
const FILTER_KEY = "qeip.keywords.filters";

// The filters and the search, kept in the address (Back, a shared link: also with a keyword picked,
// #/asb/keywords/<keyword>?kind=page); the filters also for the next visit.
const loadFilters = () => urlState({ app: "", kind: "", usage: "", args: "", q: "" }, FILTER_KEY,
  { remember: ["app", "kind", "usage", "args"], within: "#/asb/keywords" });

// Robot documentation marks code with ``double backticks``
const docHtml = (text) => esc(text).replace(/``(.+?)``/g, "<code>$1</code>");
const argName = (a) => a.name.replace(/^[$@&]\{|\}$/g, "");
const sourceText = (s) => (!s ? "" : s.data ? `data: ${s.data}` : `from step: ${s.step}`);

function matches(kw, f, words) {
  if (f.usage === "used" && !kw.tests.length) return false;
  if (f.usage === "indirect" && !kw.tests.length && !kw.tests_indirect.length) return false;
  if (f.usage === "unused" && (kw.tests.length || kw.tests_indirect.length)) return false;
  if (f.args === "1" && !kw.args.length && !kw.embedded.length) return false;
  if (!words.length) return true;
  const hay = [kw.name, kw.doc, kw.file_name, kw.args.map((a) => a.name).join(" "), kw.returns.join(" "),
    kw.elements.map((e) => `${e.ref} ${e.name || ""}`).join(" "), kw.tags.join(" ")].join(" ").toLowerCase();
  return words.every((w) => hay.includes(w));
}

// The selected application's keywords (its Apps/<name>/ folder) and the shared ones; another
// application's stay out.
function ownKeywords(d, app) {
  const own = d.apps.find((a) => a.toLowerCase() === String(app || "").toLowerCase());
  const keep = (k) => !k.app || k.app === own;
  const files = d.files.map((file) => ({ ...file, keywords: file.keywords.filter(keep) }))
    .filter((file, i) => file.keywords.length || !d.files[i].keywords.length);
  return { ...d, apps: own ? [own] : [], files };
}

// The Keywords screen's two tabs: the catalog (#/asb/keywords) and the usage (#/asb/usage).
export const keywordTabs = (on) => `<div class="tabs">${[["keywords", "Catalog"], ["usage", "Usage"]]
  .map(([id, label]) => `<a href="#/asb/${id}" class="${id === on ? "on" : ""}">${label}</a>`).join("")}</div>`;

export async function catalog(page, ctx, rest) {
  page.innerHTML = `<h1>Keywords</h1>${keywordTabs("keywords")}<p class="sub">The framework's keywords, by file</p><span class="spin"></span>`;
  let d;
  try { d = ownKeywords(await api("/api/keywords"), ctx.app); }
  catch (e) { page.innerHTML += `<div class="note bad">${esc(errorText(e))}</div>`; return; }
  const { state: f, save } = loadFilters();
  if (f.app && f.app !== "_shared" && !d.apps.includes(f.app)) f.app = "";
  const byId = new Map(d.files.flatMap((file) => file.keywords.map((k) => [k.id, k])));
  let selected = rest || null;

  page.innerHTML = `<h1>Keywords</h1>${keywordTabs("keywords")}
    <p class="sub">${d.counts.keywords} keywords in ${d.counts.files} files · read from ${esc(d.dirs.resources.join(", "))} (resources) and ${esc(d.dirs.tests.join(", "))} (${d.counts.test_files} test suites, ${d.counts.tests} tests)</p>
    ${d.errors.length ? `<div class="note bad">Not read: ${d.errors.map((e) => `${esc(e.file)}: ${esc(e.error)}`).join("<br>")}</div>` : ""}
    ${d.unresolved_imports.length ? `<div class="note warn">Resource imports not found: ${d.unresolved_imports.map(esc).join(", ")}</div>` : ""}
    <div class="card"><div class="toolbar kwfilters">
      <label class="small">Application <select data-f="app"><option value="">All</option><option value="_shared">Shared (no application)</option>
        ${d.apps.map((a) => `<option value="${esc(a)}">${esc(a)}</option>`).join("")}</select></label>
      <label class="small">Type <select data-f="kind"><option value="">All</option>${d.kinds.map((k) => `<option value="${k}">${KIND_LABEL[k] || k}</option>`).join("")}</select></label>
      <label class="small">Used in tests <select data-f="usage"><option value="">All</option><option value="used">Directly</option>
        <option value="indirect">Directly or through keywords</option><option value="unused">Not used</option></select></label>
      <label class="check small"><input type="checkbox" data-f="args"> With arguments</label>
      <input type="search" data-f="q" placeholder="Search name, documentation, argument, element, file…" aria-label="Search keywords" class="grow" value="${esc(f.q)}">
      <span class="small muted" data-count></span>
      <button class="btn sm" data-reset>Clear filters</button>
    </div></div>
    <div class="grid g21 kwgrid" style="margin-top:12px"><div data-list></div><div><div class="card kwdetail" data-detail></div></div></div>`;

  for (const key of ["app", "kind", "usage"]) {
    const sel = $(`[data-f="${key}"]`, page);
    if (![...sel.options].some((o) => o.value === f[key])) f[key] = "";          // an old link's value
    sel.value = f[key];
  }
  $('[data-f="args"]', page).checked = f.args === "1";
  $$("select[data-f]", page).forEach((s) => s.addEventListener("change", () => { f[s.dataset.f] = s.value; save(); renderList(); }));
  $('[data-f="args"]', page).addEventListener("change", (e) => { f.args = e.target.checked ? "1" : ""; save(); renderList(); });
  $('[data-f="q"]', page).addEventListener("input", (e) => { f.q = e.target.value; save(); renderList(); });
  $("[data-reset]", page).addEventListener("click", () => {
    Object.assign(f, { app: "", kind: "", usage: "", args: "", q: "" }); save();
    for (const key of ["app", "kind", "usage", "q"]) $(`[data-f="${key}"]`, page).value = "";
    $('[data-f="args"]', page).checked = false; renderList();
  });

  function renderList() {
    const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    const groups = d.files.filter((file) => (!f.app || (f.app === "_shared" ? !file.app : file.app === f.app)) && (!f.kind || file.kind === f.kind))
      .map((file) => ({ file, kws: file.keywords.filter((k) => matches(k, f, words)) })).filter((g) => g.kws.length);
    const html = groups.map(({ file, kws }) => {
      shown += kws.length;
      return `<details class="card kwfile" open><summary><b>${esc(file.name)}</b>
          ${file.app ? `<span class="badge">${esc(file.app)}</span>` : ""}<span class="badge file">${esc(KIND_LABEL[file.kind] || file.kind)}</span>
          <span class="small muted">${kws.length}${kws.length !== file.keywords.length ? ` of ${file.keywords.length}` : ""} keyword${file.keywords.length === 1 ? "" : "s"}</span>
          <div class="small muted kwpath">${esc(file.file)}${file.doc ? ` · ${docHtml(file.doc)}` : ""}</div></summary>
        <div class="tw"><table><thead><tr><th>Keyword</th><th>Arguments</th><th>Returns</th><th class="num">Tests</th></tr></thead><tbody>
        ${kws.map((k) => `<tr data-id="${esc(k.id)}" class="${k.id === selected ? "sel" : ""}" tabindex="0">
          <td><a href="#/asb/keywords/${encodeURIComponent(k.id)}" data-pick>${esc(k.name)}</a>${k.doc_first ? `<div class="small muted">${docHtml(k.doc_first)}</div>` : ""}</td>
          <td><div class="chips">${k.args.map((a) => `<span class="chip" title="${esc(a.spec)}">${esc(argName(a))}${a.default !== null ? "=" + esc(a.default) : ""}</span>`).join("")}
            ${k.embedded.map((a) => `<span class="chip" title="in the keyword name">${esc(a)}</span>`).join("")}</div></td>
          <td class="small">${k.returns.map(esc).join(", ") || ""}</td>
          <td class="num" title="${esc([...k.tests, ...k.tests_indirect.map((t) => `${t} (through keywords)`)].join("\n"))}">${k.tests.length}${k.tests_indirect.length ? ` <span class="muted small">+${k.tests_indirect.length}</span>` : ""}</td></tr>`).join("")}
        </tbody></table></div></details>`;
    }).join("");
    $("[data-list]", page).innerHTML = html || `<div class="card"><div class="empty">No keyword matches the filters${f.q ? " and the search" : ""}.</div></div>`;
    $("[data-count]", page).textContent = `${shown} of ${d.counts.keywords} shown`;
    $$("[data-pick]", page).forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault(); pick(a.closest("tr").dataset.id, true);
    }));
  }

  function pick(id, push) {
    selected = id;
    $$("tr[data-id]", page).forEach((tr) => tr.classList.toggle("sel", tr.dataset.id === id));
    // the address names the keyword and keeps the filters' query
    const query = hashQuery().toString();
    if (push) history.replaceState(null, "", `#/asb/keywords/${encodeURIComponent(id)}${query ? `?${query}` : ""}`);
    renderDetail();
  }

  function link(id, label) {
    return byId.has(id) ? `<a href="#/asb/keywords/${encodeURIComponent(id)}" data-goto="${esc(id)}">${esc(label)}</a>` : esc(label);
  }

  function renderDetail() {
    const box = $("[data-detail]", page);
    const k = selected && byId.get(selected);
    if (!k) {
      box.innerHTML = `<div class="empty">Choose a keyword to see its arguments, what it calls, the elements it uses and the tests that call it.</div>`;
      return;
    }
    const sig = [k.kind === "test" ? k.name : `${k.resource}.${k.name}`, ...k.args.map((a) => (a.default !== null ? `${argName(a)}=${a.default}` : a.name))].join("    ");
    const seen = k.args.map((a, i) => {
      const vals = new Map();
      for (const u of k.used_in_tests) {
        const v = u.args[i]; if (v === undefined) continue;
        const label = sourceText(u.sources[i]) || v;
        vals.set(label, (vals.get(label) || 0) + 1);
      }
      return [...vals].map(([v, n]) => `<span class="chip" title="${n} call${n === 1 ? "" : "s"}">${esc(v)}</span>`).join("");
    });
    box.innerHTML = `<h3 style="margin-top:0">${esc(k.name)}</h3>
      <div class="small">${fileLink(k.file, `${k.file_name}:${k.line}`)} ${k.app ? `<span class="badge">${esc(k.app)}</span>` : ""}<span class="badge file">${esc(KIND_LABEL[k.kind] || k.kind)}</span></div>
      ${k.doc ? `<p class="small kwdoc">${docHtml(k.doc)}</p>` : '<p class="small muted">No documentation.</p>'}
      <h4>Call it as</h4><pre class="file kwsig">${esc(sig)}</pre>
      <h4>Arguments</h4>${k.args.length || k.embedded.length ? `<div class="tw"><table><thead><tr><th>Name</th><th>Default</th><th>Values in tests</th></tr></thead><tbody>
        ${k.args.map((a, i) => `<tr><td class="mono">${esc(a.name)}</td><td class="small">${a.default !== null ? esc(a.default) : '<span class="muted">required</span>'}</td><td><div class="chips">${seen[i] || '<span class="muted small">—</span>'}</div></td></tr>`).join("")}
        ${k.embedded.map((a) => `<tr><td class="mono">${esc(a)}</td><td class="small muted">in the name</td><td></td></tr>`).join("")}</tbody></table></div>` : '<p class="small muted">None.</p>'}
      <h4>Returns</h4><p class="small">${k.returns.length ? k.returns.map((r) => `<code>${esc(r)}</code>`).join(", ") : '<span class="muted">Nothing.</span>'}</p>
      ${k.elements.length ? `<h4>Elements</h4><div class="tw"><table><tbody>${k.elements.map((e) => `<tr><td class="mono small">${esc(e.ref)}</td><td class="small">${esc(e.role || "")} ${esc(e.name || "")}</td><td><code class="small">${esc(e.primary || "")}</code></td></tr>`).join("")}</tbody></table></div>` : ""}
      <h4>Calls</h4>${k.calls.length ? `<ol class="small kwcalls">${k.calls.map((c) => `<li>${c.assign.length ? `<code>${esc(c.assign.join(", "))}</code> = ` : ""}${c.resolved ? link(c.resolved, c.keyword) : `<span title="library keyword">${esc(c.keyword)}</span>`}${c.args.length ? ` <span class="muted">${esc(c.args.join("  ·  "))}</span>` : ""}</li>`).join("")}</ol>` : '<p class="small muted">Nothing.</p>'}
      <h4>Called by keywords</h4>${k.called_by.length ? `<ul class="small">${k.called_by.map((c) => `<li>${link(c.id, c.name)} <span class="muted">${esc(c.file)}:${c.line}</span></li>`).join("")}</ul>` : '<p class="small muted">None.</p>'}
      <h4>Used in tests</h4>${k.used_in_tests.length ? `<ul class="small">${k.used_in_tests.map((u) => `<li>${fileLink(u.file, u.file.split(/[\\/]/).pop())}${u.test ? ` › ${esc(u.test)}` : ` › ${esc(u.where || "")}`} <span class="muted">line ${u.line}</span>
          ${u.args.length ? `<div class="chips">${u.args.map((a, i) => `<span class="chip${u.sources[i] ? " from" : ""}" title="${esc(sourceText(u.sources[i]) || "a value written in the test")}">${esc(a)}${u.sources[i] ? ` ← ${esc(sourceText(u.sources[i]))}` : ""}</span>`).join("")}</div>` : ""}</li>`).join("")}</ul>` : '<p class="small muted">No test calls it directly.</p>'}
      ${k.tests_indirect.length ? `<p class="small">Through other keywords: ${k.tests_indirect.map((t) => fileLink(t, t.split(/[\\/]/).pop())).join(", ")}</p>` : ""}`;
    $$("[data-goto]", box).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); pick(a.dataset.goto, true); scrollToRow(a.dataset.goto); }));
  }

  function scrollToRow(id) {
    const row = $$("tr[data-id]", page).find((tr) => tr.dataset.id === id);
    if (row) row.scrollIntoView({ block: "nearest" });
  }

  renderList();
  renderDetail();
  if (selected) scrollToRow(selected);
}
