// Jobs: the crawl, build and run screens (a start form above the history; a job's own page). The parts are in
// jobshared.js (stages, verdicts, results), jobforms.js (start forms), joblists.js (histories), jobdetail.js (a
// job's live page), buildreview.js (what a build means, compare, timeline) and buildtrend.js; the names other
// screens use are exported from here too.

import { esc, toast, errorText, approvalsHome, $, storage } from "../ui.js";
import { renderJobDetail } from "./jobdetail.js";
import { startForm, submitJob, gateStart } from "./jobforms.js";
import { buildHistory, jobHistory } from "./joblists.js";
import { KIND_ROUTE } from "./jobshared.js";
import { live, refreshLive } from "../live.js";
export { buildTimeline, buildCompare } from "./buildreview.js";
export { buildTrend } from "./buildtrend.js";
export { renderJobDetail, supervisorCard, failureCard, buildNotes } from "./jobdetail.js";
export { startForm, submitJob, gateStart } from "./jobforms.js";
export { jobsTable, JOB_COLUMNS } from "./joblists.js";
export { KIND_ROUTE, KIND_WORD, jobLink, setJobKinds, jobResult, jobPill, verdictChip } from "./jobshared.js";

// Jobs list + start form page used by crawl, build and run sections.
export async function jobsPage(page, kind, ctx, { title, sub, rest, links = "", list }) {
  if (rest) {
    page.innerHTML = `<p class="noprint"><a href="${KIND_ROUTE[kind]}">← All ${esc(kind)} jobs</a></p><div data-detail></div>`;
    const stop = renderJobDetail($("[data-detail]", page), rest);
    return stop;
  }
  const PERM = { crawl: "disc.crawl", build: "build.run", run: "exec.run" };
  const perm = PERM[kind] ? ` data-perm="${PERM[kind]}"` : "";
  page.innerHTML = `<div class="toolbar"><h1 style="margin:0">${esc(title)}</h1>${links ? `<span class="small noprint">${links}</span>` : ""}
      <button${perm} class="btn primary right noprint" data-new aria-expanded="false" aria-controls="startcard">New ${esc(kind)}</button></div><p class="sub">${esc(sub)}</p>
    <div class="card noprint" id="startcard" data-startcard hidden><div class="toolbar"><h2 style="margin:0">New ${esc(kind)}</h2>
      <button class="btn sm right" data-hide>Close</button></div><div data-form style="margin-top:12px"><span class="spin"></span></div>
    <div class="toolbar" style="margin-top:10px"><button${perm} class="btn primary" data-start>Start ${esc(kind)}</button></div></div>
    <div class="card"><div class="toolbar"><h2 style="margin:0">History</h2><button class="btn sm right" data-refresh>Refresh</button></div><div data-list style="margin-top:8px"><span class="spin"></span></div></div>`;
  const formBox = $("[data-form]", page);
  const card = $("[data-startcard]", page), newBtn = $("[data-new]", page);
  const show = (open) => {
    card.hidden = !open; newBtn.hidden = open; newBtn.setAttribute("aria-expanded", String(open));
    storage(`qeip.${kind}.start`, open ? "1" : "");
    if (open) card.scrollIntoView({ block: "nearest" });
  };
  newBtn.addEventListener("click", () => show(true));
  $("[data-hide]", page).addEventListener("click", () => { show(false); newBtn.focus(); });
  if (storage(`qeip.${kind}.start`)) show(true);
  const form = await startForm(kind, ctx);
  formBox.innerHTML = form.html;
  form.bind(formBox);
  // a build or run starts with at least one test ticked (NEW-120)
  const startBtn = $("[data-start]", page);
  gateStart(form, formBox, startBtn, true);
  $("[data-start]", page).addEventListener("click", async () => {
    try {
      const body = form.collect(formBox);
      if (form.confirm && !(await form.confirm())) return;
      const ids = await submitJob(kind, body);
      location.hash = ids.length ? `${KIND_ROUTE[kind]}/${ids[0]}` : approvalsHome();
    } catch (e) { toast(errorText(e), "bad"); }
  });
  const load = kind === "build" ? buildHistory($("[data-list]", page)) : jobHistory($("[data-list]", page), kind, list);
  $("[data-refresh]", page).addEventListener("click", load);
  await load();
  // the shared refresh (live.js, ARC-73): not while the tab is hidden; while the live stream is on, only when it
  // tells a job moved (ARC-25), else every 5 s
  return refreshLive(load, 5000);
}
