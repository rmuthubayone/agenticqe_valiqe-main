// Execution › Approvals (GAP-22): runs, suite runs and builds asked for on an environment that needs approval.
// Someone allowed to approve runs approves (the job starts, as the person who asked) or refuses; nobody decides
// their own request while sign-in is on.

import { api, esc, toast, errorText, when, pill, can, confirmDialog, $, $$ } from "../ui.js";
import { jobLink } from "./jobs.js";
import { listBlock } from "../list.js";

export async function approvals(page) {
  const approver = can("exec.approve");
  // a run its asker confirmed to run anyway after earlier tests failed (NEW-265): the approver sees who and which tests
  const anyway = (a) => (a.request || {}).run_anyway
    ? `<div class="small">${esc((a.request || {}).confirmed_by || a.asked_by)} confirmed running anyway, with these tests held back after a failure: ${esc([].concat(a.request.run_anyway).join(", "))}</div>` : "";
  const what = (a) => `${esc(a.kind)} of ${esc(a.app)} on <b>${esc(a.env)}</b>${anyway(a)}`;
  page.innerHTML = `<h1>Approvals</h1>
    <p class="sub">A run, suite run or build on an environment marked “Runs need approval” (Applications › Environments) waits here.
      ${approver ? "Approving starts it as the person who asked; you cannot decide your own." : "Someone allowed to approve runs decides."}</p>
    <div class="card" data-list></div>`;
  const decide = async (id, decision) => {
    const a = list.rows().find((x) => x.id === id);
    if (decision === "refuse" && !(await confirmDialog(`Refuse the ${a.kind} on ${a.env}? It does not run.`, "Refuse", { danger: true }))) return;
    try {
      await api(`/api/approvals/${encodeURIComponent(id)}/${decision}`, { method: "POST", body: {} });
      toast(decision === "approve" ? "Approved: it starts" : "Refused", "ok");
      list.reload();
    } catch (e) { toast(errorText(e), "bad"); }
  };
  const list = listBlock($("[data-list]", page), {
    key: "qeip.approvals.size",
    load: async () => (await api("/api/approvals")).approvals,
    empty: "Nothing has asked for an approval yet.",
    columns: [
      { label: "Asked", value: (a) => when(a.asked_at) },
      { label: "What", html: what },
      { label: "Asked by", value: (a) => a.asked_by },
      { label: "Status", html: (a) => pill(a.status === "approved" ? "OK" : a.status === "waiting" ? "QUEUED" : "FAIL")
        + ` <span class="small">${esc(a.status === "not_started" ? "approved, not started" : a.status)}${a.decided_by ? ` by ${esc(a.decided_by)}` : ""}</span>`
        + (a.why ? `<div class="small">${esc(a.why)}</div>` : "") },
      { label: "", html: (a) => a.status === "waiting" && approver
        ? `<button class="btn sm primary" data-ok="${esc(a.id)}">Approve</button> <button class="btn sm" data-no="${esc(a.id)}">Refuse</button>`
        : (a.jobs || []).map((j) => `<a href="${esc(jobLink(a.kind, j))}">${esc(j)}</a>`).join(" ") }],
    after: (box) => {
      $$("[data-ok]", box).forEach((b) => b.addEventListener("click", () => decide(b.dataset.ok, "approve")));
      $$("[data-no]", box).forEach((b) => b.addEventListener("click", () => decide(b.dataset.no, "refuse")));
    },
  });
  list.reload();
}
