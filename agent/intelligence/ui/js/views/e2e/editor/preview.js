// Scenario editor: The Plan preview tab (GAP-65): the saved scenario's plan to read before it runs, as a tree: the steps in
// the order the run takes them, branches with what runs when the condition holds and when it does not, loops with the
// steps they repeat, and for each step when it runs (set-up, clean-up, left out) and the environment it runs against:
// its own when it names one, else the run's, and, from the planner a run uses, the data row values each step takes and its
// errors and warnings (GET .../preview?row=N). Read-only; nothing is run.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions.

import { api, esc, errorText, $ } from "../../../ui.js";
import { API, enc, kindBadge } from "../shared.js";

const STAGE = { setup: "set-up", cleanup: "clean-up" };

export function installPreview(E) {
  const { name, H } = E;

  // what the planner a run uses found for the step: the data row values it takes, then its errors and warnings
  function planned(s) {
    if (!s.columns) return "";
    const values = s.columns.length ? `<table class="tbl small" data-pvalues><tbody>${s.columns.map((c) => `<tr><th>${esc(c.name)}</th><td>${c.secret ? "hidden" : esc(c.value)}</td>
      <td class="muted">${esc(c.source)}</td></tr>`).join("")}</tbody></table>` : "";
    return `${values}${s.errors.map((m) => `<div class="note bad small" data-perror>${esc(m)}</div>`).join("")}${s.warnings.map((m) => `<div class="note small" data-pwarning>${esc(m)}</div>`).join("")}`;
  }

  function stepHtml(s) {
    const where = s.environment ? `<span class="small ${s.environment_own ? "" : "muted"}" data-env>${s.environment_own ? "runs in" : "the run's environment:"} <b>${esc(s.environment)}</b>${s.environment_own ? " (its own)" : ""}</span>` : "";
    return `<li class="pstep ${s.disabled ? "off" : ""}" data-pstep="${esc(s.id)}"><span class="no">${s.no}</span> <b>${esc(s.title)}</b> ${kindBadge(s.kind_label)}
      ${STAGE[s.stage] ? `<span class="badge">${STAGE[s.stage]}</span>` : ""}${s.disabled ? ' <span class="badge">left out</span>' : ""}${s.retry ? ' <span class="badge">tried again on failure</span>' : ""}${s.until ? ' <span class="badge">runs until a condition holds</span>' : ""}
      ${s.framework ? `<span class="small muted">${esc(s.framework)}</span>` : ""} ${where}${planned(s)}</li>`;
  }

  function nodes(list) {
    return `<ul class="plantree">${list.map((n) => {
      if (n.type === "step") return stepHtml(n);
      if (n.type === "loop") return `<li class="ploop" data-ploop><b>${esc(n.words)}</b>${nodes(n.children)}</li>`;
      return `<li class="pif" data-pif><b>${esc(n.words)}</b>
        <div class="small muted">then</div>${nodes(n.then)}${n.else.length ? `<div class="small muted">otherwise</div>${nodes(n.else)}` : ""}</li>`;
    }).join("")}</ul>`;
  }

  async function renderPlan(box) {
    box.innerHTML = '<div class="card" style="margin-top:12px"><span class="spin"></span></div>';
    const draw = async () => {
      const environment = $("[data-planenv]", box).value, row = Number($("[data-planrow]", box).value) || 1;
      let d;
      try { d = await api(`${API}/scenarios/${enc(name)}/preview?row=${row}${environment ? `&environment=${enc(environment)}` : ""}`); }
      catch (e) { $("[data-plan]", box).innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; return; }
      const sum = d.problem ? `<div class="note bad" data-pproblem>${esc(d.problem)}</div>`
        : `<p class="small" data-psummary>Data row ${d.row} of ${d.rows}${d.data ? ` (${esc(d.data.split(/[\\/]/).pop())})` : ""}: ${d.errors} error${d.errors === 1 ? "" : "s"}, ${d.warnings} warning${d.warnings === 1 ? "" : "s"}${d.left_out && d.left_out.length ? `; left out of the run: ${d.left_out.map(esc).join(", ")}` : ""}.</p>`;
      $("[data-plan]", box).innerHTML = d.steps.length ? sum + nodes(d.steps) : `<div class="empty">${esc(d.message || "No steps yet.")}</div>`;
    };
    box.innerHTML = `<div class="card" style="margin-top:12px"><${H} style="margin-top:0">Plan preview</${H}>
      <p class="small muted">The saved scenario in the order a run takes it: what each step is, when it runs and which environment it runs against.
        Nothing is run. Choose an environment to see what a run in it would do to the steps that name none of their own.</p>
      <div class="toolbar"><label class="small">If the run is in <select data-planenv><option value="">no environment chosen</option></select></label>
        <label class="small">with data row <input data-planrow type="number" min="1" value="1" size="3" style="width:4.5em"></label></div>
      <div data-plan><span class="spin"></span></div></div>`;
    const select = $("[data-planenv]", box);
    api(`${API}/environments`).then((d) => {
      select.insertAdjacentHTML("beforeend", d.environments.map((e) => `<option>${esc(e.name)}</option>`).join(""));
    }).catch(() => { /* the plan is shown without a choice */ });
    select.addEventListener("change", draw);
    $("[data-planrow]", box).addEventListener("change", draw);
    draw();
  }

  Object.assign(E, { renderPlan });
}
