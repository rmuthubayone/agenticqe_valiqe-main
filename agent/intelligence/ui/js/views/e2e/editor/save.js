// Scenario editor: Saving the scenario, its validation messages and the duplicate check.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, table, toast, errorText, storage, $, $$ } from "../../../ui.js";
import { API, FLOW, MATCH_LABEL, ROUTE, draftKey, enc, uid } from "../shared.js";

export function installSave(E) {
  const { page, name, home, st, scenarioBody } = E;
  const renderHeader = (...a) => E.renderHeader(...a);
  const renderBody = (...a) => E.renderBody(...a);
  const scheduleFlow = (...a) => E.scheduleFlow(...a);
  const applyValue = (...a) => E.applyValue(...a);

  const unsaved = () => st.dirty || st.typed.size > 0 || !!st.saveData;

  // Save: the values typed on Values between steps (into the data sheet or the step), the Test data grid, then the scenario
  async function save() {
    try {
      for (const { need, value } of [...st.typed.values()]) await applyValue(need, value, true);
      if (st.saveData) { await st.saveData(); st.saveData = null; }
    } catch (e) {
      toast(errorText(e), "bad");
      renderHeader();
      return false;
    }
    if (!st.dirty) {
      renderHeader(); toast("Saved", "ok");
      st.flow = null;
      if (st.tab === "flow") scheduleFlow(); else if (st.tab === "data") renderBody();
      return true;
    }
    try {
      const r = await api(`${API}/scenarios/${enc(name)}`, { method: "PUT", body: { scenario: scenarioBody(), updated: E.sc.updated } });
      st.dirty = false; storage(draftKey(name), "");
      const problems = r.messages.filter((m) => m.level === "ERROR");
      toast(problems.length ? `Saved, with ${problems.length} problem(s): see ${FLOW}` : "Scenario saved", problems.length ? "" : "ok");
      if (r.duplicates.length) toast(`It repeats ${r.duplicates.map((d) => `${d.Match} (${d.Kind})`).join(", ")}`, "");
      showValidation(r.validation);
      if (r.name !== name) { location.hash = `${home}/${enc(r.name)}`; return true; }
      E.sc = await api(`${API}/scenarios/${enc(name)}`);
      st.blocks = JSON.parse(JSON.stringify(E.sc.flow || [])); st.blocksEdited = false;
      renderHeader();
      if (st.tab === "data" || st.tab === "run") renderBody();      // they showed "save it first"
      return true;
    } catch (e) {
      toast(errorText(e), "bad");
      return false;
    }
  }

  // ---------------- validation: steps that may be missing (saved scenario; GET .../validation) ----------------

  const SEVERITY = { error: ["bad", "Missing"], warn: ["warn", "Check"], info: ["", "Note"] };

  function showValidation(found) {
    if (found) st.validation = found;
    const box = $("[data-val]", page);
    if (!box) return;
    const v = st.validation;
    if (!v) { box.innerHTML = '<div class="empty">Save the scenario to validate it.</div>'; return; }
    const item = (m) => `<li data-vid="${esc(m.id)}"><span class="badge ${SEVERITY[m.severity][0]}">${SEVERITY[m.severity][1]}</span>
      <b>Step ${m.step}: ${esc(m.title)}</b><div class="small muted">${esc(m.evidence)}</div>
      <div>${m.fix && !m.dismissed ? `<button class="btn sm" data-perm="asb.scenario" data-vadd>${m.fix.relink ? `Re-link to ${esc(m.fix.relink.to)}` : "Add the step"}</button> ` : ""}<button class="btn sm" data-perm="asb.scenario" data-vdis>${m.dismissed ? "Show again" : "Dismiss"}</button></div></li>`;
    const open = v.filter((m) => !m.dismissed), gone = v.filter((m) => m.dismissed);
    box.innerHTML = !v.length ? '<div class="empty">No step looks missing: nothing in the framework\'s tests, the test data or the crawl points to one.</div>'
      : `${open.length ? `<ul class="checklist">${open.map(item).join("")}</ul>` : '<div class="empty">Every message is dismissed.</div>'}
        ${gone.length ? `<details class="more"><summary class="small">${gone.length} dismissed</summary><ul class="checklist">${gone.map(item).join("")}</ul></details>` : ""}`;
    $$("[data-vid]", box).forEach((li) => {
      const m = v.find((x) => x.id === li.dataset.vid);
      const post = (what, body) => api(`${API}/scenarios/${enc(name)}/validation/${what}`, { method: "POST", body });
      const dis = $("[data-vdis]", li);
      if (dis) dis.addEventListener("click", async () => {
        try { const r = await post("dismiss", { id: m.id, dismissed: !m.dismissed }); E.sc.updated = r.updated; showValidation(r.validation); }
        catch (e) { toast(errorText(e), "bad"); }
      });
      const add = $("[data-vadd]", li);
      if (add) add.addEventListener("click", async () => {
        if (unsaved()) { toast(`Save the scenario first: the ${m.fix.relink ? "value is re-linked in" : "step is added to"} the saved scenario`, "bad"); return; }
        try {
          const r = await post("add", { id: m.id });
          E.sc = await api(`${API}/scenarios/${enc(name)}`);
          st.items = E.sc.items.map((i) => ({ ...i, uid: uid() }));
          renderHeader(); renderBody(); showValidation(r.validation);
          toast(m.fix.relink && m.fix.relink.giver ? `The scenario takes the values of step ${m.fix.step + 1} by the names they have now`
            : m.fix.relink ? `Step ${m.step} now gives ${m.fix.relink.to} instead of ${m.fix.relink.from}`
            : `Added ${m.fix.call.keyword} to step ${m.step}`, "ok");
        } catch (e) { toast(errorText(e), "bad"); }
      });
    });
  }

  // ---------------- duplicates ----------------

  st.dupTimer = null; st.dupToken = 0;
  function scheduleDupes() {
    clearTimeout(st.dupTimer);
    st.dupTimer = setTimeout(async () => {
      const token = ++st.dupToken;
      try {
        const d = await api(`${API}/duplicates`, { method: "POST", body: { scenario: { ...scenarioBody(), name } } });
        if (token !== st.dupToken) return;
        $("[data-dupes]", page).innerHTML = !st.items.length ? '<div class="empty">No steps yet: there is nothing to compare with the saved scenarios.</div>'
          : d.matches.length ? table([
            { label: "Match", html: (m) => `<span class="badge ${m.Kind === "identical" ? "bad" : "warn"}">${esc(MATCH_LABEL[m.Kind] || m.Kind)}</span>` },
            { label: "Scenario", html: (m) => `<a href="${ROUTE.scenario}/${enc(m.Match)}">${esc(m.Match)}</a>` },
            { label: "", value: (m) => m.Detail }], d.matches) : '<div class="empty">No saved scenario repeats these steps.</div>';
      } catch (e) { $("[data-dupes]", page).innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; }
    }, 600);
  }

  Object.assign(E, { save, showValidation, scheduleDupes, unsaved, SEVERITY });
}
