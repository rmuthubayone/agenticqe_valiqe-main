// Execution: run jobs (4.5.1), run results (4.5.2), failure triage (4.5.3), readiness (4.5.4).

import { api, esc, pill, when, secs, table, toast, errorText, kvlist, rawLink, fileLink, $, forApp } from "../ui.js";
import { isFailedResult } from "../failedwords.js";
import { jobsPage, jobLink } from "./jobs.js";
import { notChecked, olderBuild } from "./jobshared.js";

export function runs(page, ctx, rest) {
  return jobsPage(page, "run", ctx, {
    title: "Runs",
    sub: "Run the built tests in your project's framework; every step's result is recorded.",
    rest,
    list: "runs=1",        // every run, whatever runs it (the pipeline or the framework's own runner: NEW-328)
  });
}

// ---------------- results ----------------

export async function results(page, ctx, rest) {
  // RUN-D: #/exec/results/<test>/job/<run job id> opens that run job's own result, not the test's latest
  const own = /^(.*)\/job\/([^/]+)$/.exec(rest || "");
  const jobId = own ? own[2] : null;
  if (own) rest = own[1];
  page.innerHTML = `<h1>Results</h1><p class="sub">The latest live result of each test, from every run of the project</p>
    <div class="grid g12"><div class="card" data-list><span class="spin"></span></div><div class="card" data-detail><div class="empty">Pick a test.</div></div></div>`;
  // RES-E: the project's run history (runs, framework runs, scenario runs, runs from a tester's own program)
  const runs = await api(forApp("/api/results"));
  const WHERE = { run: "Run", suite: "Suite run", scenario: "Scenario run" };
  $("[data-list]", page).innerHTML = table([
    { label: "Test", html: (r) => r.kind === "run"
      ? `<a href="#/exec/results/${encodeURIComponent(r.test)}">${esc(r.test)}</a>`
      : `<a href="${esc(jobLink(r.kind, r.job))}" title="Open the run">${esc(r.test)}</a>` },
    { label: "Result", html: (r) => pill(r.result || "—") + notChecked({ ran_of: r.ran_of, result: r.result }) },
    { label: "Run", value: (r) => WHERE[r.kind] || r.kind },
    { label: "When", cls: "nowrap", value: (r) => when(r.at) },
  ], runs, { empty: "No test has a result yet." });
  const first = runs.find((r) => r.kind === "run");
  const name = rest ? rest : (first && first.test);
  if (!name) return;
  const box = $("[data-detail]", page);
  try {
    const r = await api(`/api/results/${encodeURIComponent(name)}${jobId ? `?job=${encodeURIComponent(jobId)}` : ""}`);
    const f = r.failure;
    box.innerHTML = `<div class="toolbar"><h2 style="margin:0">${esc(name)}</h2>${jobId ? `<span class="badge">run ${esc(jobId)}</span>` : ""}${pill(r.result)}${notChecked({ ran_of: r.ran_of, result: r.result })}${olderBuild(r)}<span class="muted small">${esc(r.mode || r.run || "")} · ${esc(when(r.at))} · ${secs(r.seconds)}</span></div>
      ${failureBlock(r, `${r.error ? `<div class="note bad" style="margin-top:10px">${esc(r.error)}</div>` : ""}
      ${f ? `<div class="note bad" style="margin-top:10px">${kvlist([
        ["Failed at", esc(`step ${f.label || f.step || "?"} (${f.at || "keyword"})`)], ["Keyword", esc(f.keyword || "—")],
        ["Message", esc(f.message || "—")], f.located ? ["Locate said", esc(typeof f.located === "object" ? JSON.stringify(f.located) : f.located)] : null,
        f.diagnosis ? ["Diagnosis", esc(typeof f.diagnosis === "object" ? JSON.stringify(f.diagnosis) : f.diagnosis)] : null])}</div>` : ""}`)}
      ${resultLinks(r)}
      <p class="small">Counts: ${r.step_counts ? Object.entries(r.step_counts).map(([k, n]) => `${pill(k)} ${n}`).join(" ") : "—"}</p>
      ${table([
        { label: "#", value: (s) => s.label ?? s.step },
        { label: "Capability", value: (s) => s.capability || "—" },
        { label: "Page", value: (s) => s.page || "—" },
        { label: "Locate", html: (s) => pill(s.locate) },
        { label: "Run", html: (s) => pill(s.run) },
        { label: "Message", value: (s) => s.message || "" },
      ], r.steps)}`;
  } catch (e) { box.innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; }
}

// Robot's detailed log and report (opened from the results folder, so their screenshots show).
// The evidence documents a framework wrote into the run's results folder (Word, PDF, HTML): Word and PDF download.
export function documentList(docs, base) {
  if (!docs || !docs.length || !base) return "";
  const size = (n) => n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
  return `<h3>Evidence documents (${docs.length})</h3><ul class="small" style="margin:6px 0 10px;padding-left:18px">${docs.map((d) =>
    `<li><a href="${esc(base + d.path.split("/").map(encodeURIComponent).join("/"))}" ${d.kind === "HTML" ? 'target="_blank" rel="noopener"' : "download"}>${esc(d.path)}</a>
      <span class="muted">${esc(d.kind)} · ${size(d.size)} · ${esc(when(d.at))}${d.kind === "HTML" ? "" : " · download"}</span></li>`).join("")}</ul>`;
}

function resultLinks(r) {
  // the report files the run wrote, as the server read them from the framework maps (NEW-207): no file name here
  const url = (rel) => r.files_url + rel.split("/").map(encodeURIComponent).join("/");
  const buttons = (r.report_links || []).map((l) => l.as === "file" ? fileLink(l.path, l.label)
    : r.files_url ? `<a class="btn sm" href="${esc(url(l.file))}" target="_blank" rel="noopener">${esc(l.label)} ↗</a>` : "")
    .filter(Boolean).join(" ");
  return `<div class="toolbar" style="margin:10px 0">${buttons || '<span class="muted small">No report files written.</span>'}</div>
    ${documentList(r.documents, r.files_url)}`;
}

// NEW-157: a failed result shows its one failure screenshot (the run's newest picture) beside the failure message; no
// list of every screenshot (the report opened from the result has them all).
// The words that mean a test did not pass: the server's one list, read once from /api/session (failedwords.js).
export function isFailed(r) {
  return isFailedResult(r.result) || !!r.error || !!r.failure;
}

function failureBlock(r, message) {
  const failed = isFailed(r);
  const shot = failed && r.files_url && (r.screenshots || [])[0];
  if (!shot || !message.trim()) return message;
  const src = r.files_url + shot.path.split("/").map(encodeURIComponent).join("/");
  return `<div class="toolbar" data-failure style="align-items:flex-start;margin-top:10px"><div style="flex:1;min-width:240px">${message}</div>
    <a data-failshot href="${esc(src)}" target="_blank" rel="noopener" title="The failure screenshot: open it full size">
      <img src="${esc(src)}" alt="The failure screenshot" loading="lazy" style="width:260px;max-height:180px;object-fit:cover;object-position:top;border:1px solid var(--line);border-radius:6px;display:block"></a></div>`;
}

// ---------------- triage ----------------

const TRIAGE_SUB = "Why the tests of a run failed: each failure down to the keyword that failed, grouped by cause. Rules classify first; the local model explains what no rule does. Every finding shows its evidence.";

function triageShot(source, src, shot) {
  if (!source || /^[a-z]+:\/\//i.test(shot)) return null;
  if (source.id.startsWith("file:")) return `/api/triage/file?source=${encodeURIComponent(source.id)}&path=${encodeURIComponent(shot)}`;
  if (source.kind === "suite" && src.job) return `/api/suite-runs/${encodeURIComponent(src.job.id)}/files/${encodeURIComponent(shot)}`;
  if (source.kind === "run" && src.job) return `/api/suite-runs/${encodeURIComponent(src.job.id)}/files/${shot.split("/").map(encodeURIComponent).join("/")}`;    // a run's kept copy: <test>/results/<image>
  if (source.kind === "e2e" && shot.startsWith("/api/e2e/results/")) return shot;    // a scenario run's screenshot
  return null;
}

export async function triage(page, ctx, rest) {
  page.innerHTML = `<h1>Failure triage</h1><p class="sub">${esc(TRIAGE_SUB)}</p><span class="spin"></span>`;
  const source = rest || "";
  const [{ sources }, data] = await Promise.all([api("/api/triage/sources"),
    api(`/api/triage${source ? `?source=${encodeURIComponent(source.includes(":") ? source : `job:${source}`)}` : ""}`)]);
  const src = data.source;
  const jobs = sources.filter((s) => s.kind !== "file"), files = sources.filter((s) => s.kind === "file");
  const opt = (s) => `<option value="${esc(s.id)}" ${src && src.id === s.id ? "selected" : ""}>${esc(when(s.at))} · ${esc(s.label)}${s.status ? ` · ${esc(s.status)}` : ""}</option>`;
  const finding = (g) => {
    const i = g.items[0] || {}, e = g.explanation;
    const shots = (i.screenshots || []).map((s) => [s, triageShot(src, data, s)]).filter(([, u]) => u);
    return `<div class="card"><h2>${esc(g.final_category)} <span class="muted">(${g.count} failure${g.count === 1 ? "" : "s"})</span></h2>
      ${kvlist([
        ["Tests", g.tests.filter(Boolean).join(", ") || "—"],
        ["Failed keyword", [g.keyword, (i.args || []).join(" | ")].filter(Boolean).join("    ") || "—"],
        ["Keyword chain", (i.chain || []).join(" › ") || "—"],
        ["Message", g.message || "—"],
        ["Rule", g.category === "Unclassified" ? "no rule matched" : `${g.why || ""} (rule ${g.rule + 1})`]])}
      ${e ? `<div class="card" style="background:var(--soft,#f6f8fa);margin-top:8px"><b>Likely cause</b> <span class="muted small">(${esc(e.model || "model")}, ${esc(e.confidence)} confidence${g.category !== "Unclassified" && e.category !== g.category ? `, the model would say ${esc(e.category)}` : ""})</span>
        <p style="margin:4px 0">${esc(e.cause)}</p><b>Next step</b><p style="margin:4px 0">${esc(e.next_step)}</p></div>` : ""}
      ${(i.log || []).length ? `<details><summary class="small">Log before the failure (${i.log.length})</summary><pre class="code small">${esc(i.log.join("\n"))}</pre></details>` : ""}
      ${shots.length ? `<div class="toolbar" style="align-items:flex-start;margin-top:8px">${shots.map(([s, u]) =>
        `<a href="${esc(u)}" target="_blank" rel="noopener" title="${esc(s)}"><img src="${esc(u)}" alt="${esc(s)}" loading="lazy" style="width:220px;max-height:150px;object-fit:cover;object-position:top;border:1px solid var(--line);border-radius:6px"></a>`).join("")}</div>` : ""}
      ${g.count > 1 ? `<details><summary class="small">Each failure (${g.count})</summary>${table([
        { label: "Test", value: (x) => x.test }, { label: "Step", value: (x) => x.step ?? "—" },
        { label: "Result", html: (x) => pill(x.result) }, { label: "Message", value: (x) => x.message || "" }], g.items)}</details>` : ""}</div>`;
  };
  page.innerHTML = `<h1>Failure triage</h1><p class="sub">${esc(TRIAGE_SUB)}</p>
    <div class="card noprint"><div class="toolbar"><label>Run<select data-run>
      ${jobs.length ? `<optgroup label="Platform runs">${jobs.map(opt).join("")}</optgroup>` : ""}
      ${files.length ? `<optgroup label="Framework results">${files.map(opt).join("")}</optgroup>` : ""}
      ${!sources.length ? "<option>No finished runs or result files</option>" : ""}</select></label>
      ${data.job ? `<a class="right" href="${esc(jobLink(data.job.kind, data.job.id))}">Open the job →</a>` : ""}
      ${src && src.path ? `<span class="right muted small">${esc(src.path)}</span>` : ""}</div>
      ${data.pending ? `<div class="toolbar" style="margin-top:8px"><button data-perm="exec.triage" class="btn primary" data-explain>Explain with the local model</button>
        <span class="muted small">${data.pending} finding(s) no rule explains · ${esc(data.model || "")} · one call each, kept for next time</span></div>` : ""}</div>
    ${!src ? `<div class="empty">No finished run yet: start one from <a href="#/exec/runs">Runs</a> or a framework, or run tests so a framework folder has a result file.</div>` :
      !data.groups.length ? `<div class="card"><div class="empty">Nothing to triage: no failed or not-built steps in this run.</div></div>` : `
    <div class="grid g4" style="margin-bottom:12px">${Object.entries(data.counts).map(([k, n]) => `<div class="card kpi"><div class="l">${esc(k)}</div><div class="v">${n}</div></div>`).join("")}</div>
    ${data.groups.map(finding).join("")}`}
    <div class="card"><details><summary><b>Classification rules</b> <span class="muted small">(first match wins; rule packs such as SAP GUI are part of the list)</span></summary>
      <p class="muted small">Edit as JSON: each rule has a category, a reason ("why") and conditions on result, locate, at, or a regular expression on the message or the failed keyword.</p>
      <textarea class="code" data-rules rows="16">${esc(JSON.stringify(data.rules, null, 2))}</textarea>
      <div class="toolbar"><button data-perm="platform" class="btn primary" data-save>Save rules</button></div></details></div>`;
  const sel = $("[data-run]", page);
  if (sel) sel.addEventListener("change", () => { location.hash = `#/exec/triage/${encodeURIComponent(sel.value)}`; });
  const explain = $("[data-explain]", page);
  if (explain) explain.addEventListener("click", async () => {
    explain.disabled = true;
    explain.textContent = "Asking the model… (a CPU model takes a while per finding)";
    try {
      await api("/api/triage/explain", { method: "POST", body: { source: src.id } });
      toast("Findings explained", "ok");
    } catch (e) { toast(errorText(e), "bad"); }
    triage(page, ctx, encodeURIComponent(src.id));
  });
  $("[data-save]", page).addEventListener("click", async () => {
    try {
      const rules = JSON.parse($("[data-rules]", page).value);
      await api("/api/triage/rules", { method: "PUT", body: { rules } });
      toast("Triage rules saved", "ok");
      triage(page, ctx, rest);
    } catch (e) { toast(errorText(e), "bad"); }
  });
}

// ---------------- readiness ----------------

export async function readiness(page, ctx) {
  // RDY-B: opening shows what was last found and when; only "Check again" looks at the application
  const draw = (r) => {
    const title = (g) => ((r.groups || {})[g] || {}).title || g;      // the group names are the server's (readiness.GROUPS)
    const group = (g) => {
      const info = (r.groups || {})[g] || {};
      const rows = (r.checks || []).filter((c) => c.group === g);
      return `<div class="card"><div class="toolbar"><h2 style="margin:0">${esc(info.title || g)}</h2>${info.status ? pill(info.status) : ""}</div>
        ${rows.length ? table([
          { label: "Check", value: (c) => c.name },
          { label: "Status", html: (c) => pill(c.status) },
          { label: "Detail", value: (c) => c.detail },
        ], rows) : `<div class="empty">Not checked yet.</div>`}</div>`;
    };
    page.innerHTML = `<h1>Local readiness</h1><p class="sub">${esc(r.app)} · ${esc(r.env)} · ${r.checked_at ? `last checked ${esc(when(r.checked_at))}` : "never checked"}</p>
      <div class="card"><div class="toolbar"><h2 style="margin:0">Overall</h2>${r.status ? pill(r.status) : ""}<button class="btn right noprint" data-again>Check again</button></div>
        <p class="muted small">The overall status is that of the ${esc(title("run").toLowerCase())}. The ${esc(title("build").toLowerCase())} are shown apart: they do not change it.</p></div>
      ${group("run")}${group("build")}
      <p class="muted small">Credentials are reported as present or missing only; their values are never shown or sent to the browser.</p>`;
    $("[data-again]", page).addEventListener("click", again);
  };
  const again = async () => {
    page.innerHTML = `<h1>Local readiness</h1><p class="sub">${esc(ctx.app || "No application")} · ${esc(ctx.env)}</p><div class="card"><span class="spin"></span> Checking…</div>`;
    try { draw(await api(`/api/readiness/check?app=${encodeURIComponent(ctx.app)}&env=${encodeURIComponent(ctx.env)}`, { method: "POST", body: {} })); }
    catch (e) { page.innerHTML += `<div class="note bad">${esc(errorText(e))}</div>`; }
  };
  if (!ctx.app) { page.innerHTML = `<h1>Local readiness</h1><div class="empty">Add an application first.</div>`; return; }
  try { draw(await api(`/api/readiness?app=${encodeURIComponent(ctx.app)}&env=${encodeURIComponent(ctx.env)}`)); }
  catch (e) { page.innerHTML = `<h1>Local readiness</h1><div class="note bad">${esc(errorText(e))}</div>`; }
}
