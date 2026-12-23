// Jobs: the history lists - the build history (filtered and paged by the server) and the crawl and run histories
// (sorted, filtered and paged in the page; older jobs on request).

import { textMatch, listBlock } from "../list.js";
import { api, esc, pill, when, day, duration, table, toast, errorText, $, forApp, pageSize, pager,
  urlState } from "../ui.js";
import { jobLink, jobPill, jobStatus, VERDICT, jobResult, judged, verdictChip } from "./jobshared.js";

// ---------------- lists ----------------

// sort: a list that sorts and pages its rows itself (sortRows with JOB_COLUMNS) says how they are sorted;
// false: a page of a list the server orders.
const jobColumns = (link) => [
  { id: "started", label: "Started", cls: "nowrap", value: (j) => when(j.started_at || j.created_at) },
  { id: "job", label: "Job", sort: (j) => j.title || j.kind, html: (j) => link ? `<a href="${esc(jobLink(j.kind, j.id))}">${esc(j.title || j.kind)}</a>` : esc(j.title || j.kind) },
  { id: "env", label: "Env", value: (j) => j.env || "—" },
  { id: "status", label: "Status", sort: (j) => (judged(j) ? j.review.state : jobStatus(j)), html: (j) => (judged(j) ? verdictChip(j.review.state) : jobPill(j)) },
  { id: "result", label: "Result", html: (j) => jobResult(j) },
  { id: "took", label: "Took", cls: "nowrap", value: (j) => duration(j.started_at, j.ended_at) },
];
export const JOB_COLUMNS = jobColumns(true);

// columns: the storage key of the table's column chooser (a history list), none for a short list.
export function jobsTable(jobs, { link = true, sort, empty = "No jobs yet.", columns = null } = {}) {
  return table(jobColumns(link), jobs, { empty, sort, columns });
}

// The build history (GET /api/build/history): by test, verdict, status and date, searched and paged by the
// server. The filter and the page are kept in the address (Back, a shared link); the filter also for the next visit.
const HISTORY_KEY = "qeip.build.history";
const HISTORY_FILTER = ["test", "verdict", "status", "from", "to", "q"];

export function buildHistory(box) {
  const { state: f, save } = urlState({ test: "", verdict: "", status: "", from: "", to: "", q: "", page: "1" }, HISTORY_KEY,
    { remember: HISTORY_FILTER });
  const size = () => pageSize(`${HISTORY_KEY}.size`);
  let offset = Math.max(0, (Number(f.page) || 1) - 1) * size();
  let typing = null;
  box.innerHTML = `<div class="toolbar noprint">
      <label>Test<select data-k="test"><option value="">All tests</option></select></label>
      <label>Verdict<select data-k="verdict"><option value="">All verdicts</option></select></label>
      <label>Status<select data-k="status"><option value="">Any</option>${["DONE", "FAILED", "CANCELLED", "RUNNING", "QUEUED"].map((s) => `<option>${s}</option>`).join("")}</select></label>
      <label>From<input type="date" data-k="from"></label>
      <label>To<input type="date" data-k="to"></label>
      <label>Search<input type="search" data-k="q" placeholder="id, title, verdict…" size="18"></label>
      <button class="btn sm" type="button" data-clear>Clear</button></div>
    <div data-hl style="margin-top:8px"><span class="spin"></span></div>`;
  const el = (k) => box.querySelector(`[data-k="${k}"]`);
  const fill = () => HISTORY_FILTER.forEach((k) => { if (el(k) !== document.activeElement || k !== "q") el(k).value = f[k] || ""; });
  // A date input's day, as seconds since 1970 (local midnight; "to" includes its day).
  const dayStart = (s, next) => {
    if (!s) return "";
    const d = new Date(`${s}T00:00:00`);
    if (next) d.setDate(d.getDate() + 1);
    return String(d.getTime() / 1000);
  };
  const options = (sel, html) => { if (sel.dataset.html !== html) { sel.innerHTML = html; sel.dataset.html = html; } };

  async function load() {
    const n = size();
    const qs = new URLSearchParams({ offset, limit: n });
    for (const k of ["test", "verdict", "status", "q"]) if (f[k]) qs.set(k, f[k]);
    if (f.from) qs.set("since", dayStart(f.from));
    if (f.to) qs.set("until", dayStart(f.to, true));
    const d = await api(forApp(`/api/build/history?${qs}`));
    if (!box.isConnected) return;
    const all = Object.values(d.counts).reduce((a, b) => a + b, 0);
    options(el("test"), `<option value="">All tests</option>` + d.tests.map((t) => `<option>${esc(t)}</option>`).join(""));
    options(el("verdict"), `<option value="">All verdicts (${all})</option>` + Object.keys(VERDICT)
      .filter((v) => d.counts[v] || v === f.verdict).map((v) => `<option value="${v}">${esc(VERDICT[v])} (${d.counts[v] || 0})</option>`).join(""));
    fill();
    const pg = pager({ total: d.total, offset, count: d.jobs.length, key: `${HISTORY_KEY}.size`,
      draw: (at) => { offset = at; f.page = String(Math.floor(at / size()) + 1); save(); load(); } });
    $("[data-hl]", box).innerHTML = jobsTable(d.jobs, { sort: false, columns: "build.history", empty: HISTORY_FILTER.some((k) => f[k]) ? "No build matches this filter." : "No jobs yet." })
      + (pg.html ? `<div class="toolbar small noprint" style="margin-top:6px">${pg.html}</div>` : "");
    pg.wire(box);
  }

  const set = () => {
    HISTORY_FILTER.forEach((k) => { f[k] = el(k).value.trim(); });
    f.page = "1";
    offset = 0;
    save();
    load().catch((e) => toast(errorText(e), "bad"));
  };
  box.querySelector(".toolbar").addEventListener("change", (e) => { if (e.target.dataset.k && e.target.dataset.k !== "q") set(); });
  el("q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(set, 300); });
  $("[data-clear]", box).addEventListener("click", () => { HISTORY_FILTER.forEach((k) => { f[k] = ""; }); fill(); set(); });
  fill();
  return load;
}

// The crawl and run histories: the newest jobs, sorted, filtered and paged in the page; "Load older" asks the
// server for more - a longer list of the newest jobs up to the most it lists at once (MOST_JOBS), then, page by page,
// the jobs created at or before the oldest one shown (before=<its time>; those shown are left out) until there are
// none: the whole history can be reached. A server that does not page by time answers with newer jobs: the list
// says it ends there.
// Sort, filter and page are kept in the address. which: the jobs it lists (the server's query), the kind's own by
// default; the Runs history lists every kind of run (runs=1, NEW-328).
const MOST_JOBS = 500;

export function jobHistory(box, kind, which = `kind=${kind}`) {
  const key = `qeip.${kind}.history`;
  const { state: f, save } = urlState({ q: "", status: "", sort: "", page: "1" }, key, { remember: ["sort"] });
  let limit = 100, jobs = [], more = false;
  let older = [], olderMore = false, cutOff = false;         // the jobs before the newest MOST_JOBS, asked page by page
  let offset = Math.max(0, (Number(f.page) || 1) - 1) * pageSize(`${key}.size`);
  box.innerHTML = `<div class="toolbar noprint">
      <label>Search<input type="search" data-q placeholder="title, environment…" size="20" value="${esc(f.q)}"></label>
      <label>Status<select data-status><option value="">Any</option>${["DONE", "FAILED", "CANCELLED", "RUNNING", "QUEUED"].map((s) =>
        `<option ${s === f.status ? "selected" : ""}>${s}</option>`).join("")}</select></label></div>
    <div data-hl style="margin-top:8px"><span class="spin"></span></div>`;
  const shown = () => {
    const seen = new Set(jobs.map((j) => j.id));
    return jobs.concat(older.filter((j) => !seen.has(j.id))).filter((j) => (!f.status || j.status === f.status)
      && textMatch(f.q, `${j.title || ""} ${j.kind} ${j.env || ""} ${j.id}`));
  };
  const block = listBlock($("[data-hl]", box), {
    key: `${key}.size`, columns: JOB_COLUMNS, filter: shown, sort: f.sort, offset,
    onState: (st) => { offset = st.offset; f.sort = st.sort; f.page = String(Math.floor(offset / pageSize(`${key}.size`)) + 1); save(); },
    getMore: () => more ? () => { limit = Math.min(MOST_JOBS, limit + 100); load(); } : olderMore ? () => loadOlder().catch((e) => toast(errorText(e), "bad")) : null,
    empty: () => (f.q || f.status) && jobs.length ? "No job matches this filter." : "No jobs yet.",
    render: (page, { sort, empty }) => jobsTable(page, { sort, columns: `${kind}.history`, empty }),
    footer: (rows, at) => cutOff && at + pageSize(`${key}.size`) >= rows.length
      ? `<p class="small muted noprint" data-history-end>Older jobs are not listed: the server gives only the newest ${MOST_JOBS}.</p>` : "",
  });
  const draw = (at) => block.redraw(at);
  $("[data-q]", box).addEventListener("input", (e) => { f.q = e.target.value; f.page = "1"; save(); draw(0); });
  $("[data-status]", box).addEventListener("change", (e) => { f.status = e.target.value; f.page = "1"; save(); draw(0); });
  async function load() {
    let got;
    try { got = await api(forApp(`/api/jobs?${which}&limit=${limit}`)); }
    catch (e) { if (box.isConnected) block.fail(e, load); return; }       // the list's error state, with Try again
    if (!box.isConnected) return;
    jobs = got;
    more = got.length >= limit && limit < MOST_JOBS;
    if (!older.length && !cutOff) olderMore = !more && got.length >= MOST_JOBS;
    draw();
  }
  // The jobs created at or before the oldest one shown (two jobs of the same instant are both reached), the most
  // the server lists at once.
  async function loadOlder() {
    const list = older.length ? older : jobs;
    const oldest = Math.min(...list.map((j) => j.created_at || Infinity));
    const got = await api(forApp(`/api/jobs?${which}&limit=${MOST_JOBS}&before=${encodeURIComponent(oldest)}`));
    if (!box.isConnected) return;
    const known = new Set([...jobs, ...older].map((j) => j.id));
    const fresh = got.filter((j) => (j.created_at || 0) <= oldest && !known.has(j.id));
    older = older.concat(fresh);
    olderMore = got.length >= MOST_JOBS && fresh.length > 0;
    cutOff = !fresh.length && got.some((j) => (j.created_at || 0) > oldest);     // newer jobs: no paging by time
    draw();
  }
  return load;
}
