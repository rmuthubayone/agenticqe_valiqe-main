// Scenario editor: The needs of a step, drawn: connections, folds and the need table.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { esc, table, $ } from "../../../ui.js";
import { KIND_LABEL, SEP, columnLabel, fwBadge, links, testParts } from "../shared.js";
import { isCommonNeed } from "../testdata.js";

export function installNeeds(E) {
  const { name, st, H } = E;
  const takeRow = (...a) => E.takeRow(...a);

  const stepLabel = (d, id) => { const s = d.steps.find((x) => x["Step ID"] === id); return s ? `Step ${s.No}` : id; };

  // which value goes where: linked here ({{step.Column}}), by its name (an earlier step produces what a step uses),
  // or from the test data sheet
  function connections(d) {
    const ids = new Set(d.steps.map((s) => s["Step ID"]));
    const out = [];
    for (const n of d.needs) {
      if (n.Kind === "output") continue;
      const input = columnLabel(n.Item);
      let found = false;
      for (const m of String(n.Now || "").matchAll(/\{\{\s*([^.}]+?)\.([^}]+?)\s*\}\}/g)) {
        if (ids.has(m[1])) { out.push({ from: m[1], out: m[2], to: n["Step ID"], input, how: "linked here" }); found = true; }
        else if (m[1] === "scenario") { out.push({ from: "test data", out: m[2], to: n["Step ID"], input, how: "linked here" }); found = true; }
        else if (m[1] === "run") found = true;      // the run's own number: from no step
      }
      if (found) continue;
      const from = n.From || "", shared = /^shared (.+?): /.exec(from);
      const by = /step ([A-Za-z0-9_-]+)(?:'s data)?(?: \(as ([^)]+)\))?/.exec(from);
      const sheet = /scenario data(?: \(as ([^)]+)\))?/.exec(from);
      const how = shared ? `one value for every step (${shared[1]})` : null;
      if (by) out.push({ from: by[1], out: by[2] || (shared ? shared[1] : input), to: n["Step ID"], input, how: how || (by[2] ? "same field" : "same name") });
      else if (sheet) out.push({ from: "test data", out: sheet[1] || (shared ? shared[1] : input), to: n["Step ID"], input, how: how || (sheet[1] ? "same field" : "same name") });
      else if (shared) out.push({ from: "test data", out: "a typed value", to: n["Step ID"], input, how });
      else if (n.Level === "MISSING") out.push({ from: "test data", out: input, to: n["Step ID"], input, how: "to fill in (not set yet)" });
    }
    return out;
  }

  // a value a test keeps, by its plain name: ${local_total} -> local total
  const keptName = (item) => String(item || "").replace(/^[$@&]\{(.+)\}$/, "$1").replace(/_/g, " ");

  function flowStep(s, needs, messages, links) {
    const all = st.flow.needs;
    const statusCls = s.Status === "OK" ? "OK" : s.Status.startsWith("ERROR") ? "ERROR" : "WARN";
    const uses = needs.filter((n) => n.Kind !== "output" && !isCommon(n));
    const common = needs.filter(isCommon);
    const passOn = needs.filter((n) => n.Kind === "output");
    const produces = (s.Produces || "").split(", ").filter(Boolean);
    const usedBy = (column) => links.filter((l) => l.from === s["Step ID"] && l.out === column).map((l) => `${stepLabel(st.flow, l.to)}: ${l.input}`);
    const status = statusCls === "OK" ? "OK" : statusCls === "ERROR" ? "Problem" : s.Status.replace(/value\(s\) missing/, "not set yet");
    return `<div class="card flowstep"><${H}>${fwBadge(s.Framework)} Step ${s.No}: ${esc(s.What.split(" -> ").map((w) => (w.includes(SEP) ? testParts(w)[0] : w)).join(" → "))}
        <span class="badge ${statusCls === "OK" ? "ok" : statusCls === "ERROR" ? "bad" : "warn"}">${esc(status)}</span></${H}>
      ${s.Status.startsWith("ERROR") ? `<div class="note bad">${esc(s.Status.replace(/^ERROR: /, ""))}</div>` : ""}
      ${messages.filter((m) => m.level !== "ERROR").map((m) => `<div class="note warn small">${esc(m.message)}</div>`).join("")}
      <div class="flowcols"><div><h4>Uses</h4>
        ${uses.length ? needTable(uses.filter(important), all)
          + (uses.some((n) => !important(n)) ? `<details class="more" data-more="${esc(s["Step ID"])}" ${st.open.has(`more:${s["Step ID"]}`) ? "open" : ""}><summary class="small">${uses.filter((n) => !important(n)).length} more value(s) from the test's own data sheet: open to change one</summary>
            ${needTable(uses.filter((n) => !important(n)), all)}</details>` : "")
          : '<div class="small muted">Nothing.</div>'}${commonFold(s, common, all)}</div>
      <div><h4>Produces</h4>
        ${produces.length ? `<table class="needs gives"><thead><tr><th>Value</th><th>Used by</th></tr></thead><tbody>${produces.map((g) => {
          const users = usedBy(g);
          return `<tr><td><b>${esc(columnLabel(g))}</b></td><td class="small">${users.length ? users.map(esc).join("<br>") : '<span class="muted">no later step yet</span>'}</td></tr>`;
        }).join("")}</tbody></table>` : '<div class="small muted">Nothing yet.</div>'}
        ${passOn.length ? `<p class="small muted" style="margin:8px 0 4px">Values it keeps, passed on under the name a later step uses:</p>${needTable(passOn, all)}` : ""}</div></div>
      <details class="adv"><summary class="small">Advanced</summary><div class="small muted">Step id <span class="mono">${esc(s["Step ID"])}</span>: a later step takes a value of this step as <span class="mono">{{${esc(s["Step ID"])}.Name}}</span>.</div></details></div>`;
  }

  // a value of the framework's common data (its environment: URL, system, user...): not listed, named in one line
  const isCommon = isCommonNeed;
  // folded away under their names: set one only to give this scenario another value
  function commonFold(s, common, all) {
    if (!common.length) return "";
    const key = `common:${s["Step ID"]}`;
    return `<details class="more" data-more="${esc(key)}" ${st.open.has(`more:${key}`) ? "open" : ""}><summary class="small">From the framework's common data: ${common.map((n) => esc(columnLabel(n.Item))).join(", ")}</summary>
      ${needTable(common, all)}</details>`;
  }

  // shown at once: what is not set yet, what moves between steps, inputs, settings and values to pass on;
  // the rest (values of the test's own data sheet) folded away
  function important(n) {
    return n.Level === "MISSING" || n.Kind !== "data" || /^(step data|from step|scenario data|shared)/.test(n.From || "");
  }

  // what a step uses (one row each: takeRow), or the values a test keeps, each passed on under a name or not
  function needTable(needs, all) {
    if (!needs.length) return "";
    if (needs[0].Kind !== "output") {
      return `<div class="tw"><table class="needs"><thead><tr><th>Uses</th><th>Comes from</th></tr></thead><tbody>
        ${needs.map((n) => takeRow(n, all.indexOf(n), st.flow)).join("")}</tbody></table></div>`;
    }
    return `<div class="tw"><table class="needs"><thead><tr><th>Value</th><th>Pass on as</th></tr></thead><tbody>
        ${needs.map((n) => {
          const idx = all.indexOf(n);
          const labels = (n["Option Labels"] || "").split("|").filter(Boolean), values = (n["Option Values"] || "").split("|").filter(Boolean);
          const sugg = n.Suggested || "";
          const options = labels.map((l, i) => [l, values[i]]);
          const opt = ([l, v]) => `<option value="${esc(v)}" ${v === n.Now ? "selected" : ""}>${esc(l)}</option>`;
          const select = `<select aria-label="Pass ${esc(keptName(n.Item))} on as"><option value="">${n.Now ? `passed on as ${esc(n.Now)}` : "not passed on: pass it on as…"}</option>${options.map(opt).join("")}<option value="__fixed">another name…</option>${n.Now ? '<option value="__default">do not pass it on</option>' : ""}</select>`;
          const typed = n.Now && !options.some(([, v]) => v === n.Now);
          return `<tr class="${esc(n.Level || "")} output" data-need="${idx}">
            <td><span title="${esc(n.Item)}">${esc(keptName(n.Item))}</span><div class="small muted">${esc(KIND_LABEL[n.Kind] || n.Kind)}</div></td>
            <td><div class="val">${select}
              <input type="text" value="${esc(typed ? n.Now : "")}" placeholder="e.g. Order Number" aria-label="Pass on as" ${typed ? "" : "hidden"}>
              <button data-perm="asb.testdata" class="btn sm primary" data-set ${typed ? "" : "hidden"}>Set</button></div>
              ${sugg && !n.Now ? `<div class="suggest">Suggested: ${esc(labels[values.indexOf(sugg)] || sugg)} <button class="btn xs" data-use>Use it</button></div>` : ""}</td></tr>`;
        }).join("")}</tbody></table></div>`;
  }

  Object.assign(E, { connections, flowStep, isCommon, commonFold, important, needTable, stepLabel, keptName });
}
