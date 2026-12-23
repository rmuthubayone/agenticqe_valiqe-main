// Scenario editor: The Values between steps tab: loading and drawing the data flow.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, table, toast, errorText, $, $$ } from "../../../ui.js";
import { API } from "../shared.js";

export function installFlow(E) {
  const { page, st, scenarioBody, H } = E;
  const changed = (...a) => E.changed(...a);
  const move = (...a) => E.move(...a);
  const bindTake = (...a) => E.bindTake(...a);
  const copyCard = (...a) => E.copyCard(...a);
  const bindCopy = (...a) => E.bindCopy(...a);
  const share = (...a) => E.share(...a);
  const connections = (...a) => E.connections(...a);
  const flowStep = (...a) => E.flowStep(...a);

  // ---------------- data flow ----------------

  st.flowTimer = null; st.flowToken = 0;
  function scheduleFlow() {
    clearTimeout(st.flowTimer);
    st.flowTimer = setTimeout(loadFlow, 400);
  }

  async function loadFlow() {
    const token = ++st.flowToken;
    try {
      const d = await api(`${API}/state`, { method: "POST", body: { scenario: scenarioBody() } });
      if (token !== st.flowToken) return;
      st.flow = d; st.flowError = null;
    } catch (e) { st.flow = null; st.flowError = errorText(e); }
    if (st.tab === "flow") renderFlow($("[data-body]", page));
  }

  // the value of a need written into the scenario's items (as the workbook's E2EForm.SetNeed does)
  function setNeed(need, value) {
    const it = st.items[need.Row];
    if (!it) return;
    if (need.Kind === "argument") {
      const args = [...it.args];
      while (args.length < need.Arg) args.push("");
      args[need.Arg - 1] = value;
      while (args.length && !args[args.length - 1]) args.pop();
      it.args = args;
    } else if (need.Kind === "data" || need.Kind === "variable") {
      const key = need.Kind === "data" ? "data" : "variables";
      it[key] = { ...(it[key] || {}) };
      if (value) it[key][need.Item] = value; else delete it[key][need.Item];
    } else if (need.Kind === "output") {
      if (need.Item.startsWith("${")) {
        it.capture = Object.fromEntries(Object.entries(it.capture || {}).filter(([, v]) => v !== need.Item));
        if (value) it.capture[value] = need.Item;
      } else { it.assign = value; }
    }
    changed();
  }

  function renderFlow(box) {
    if (!st.items.length) { box.innerHTML = '<div class="card"><div class="empty">No steps yet: there is nothing a step uses or produces to show.</div></div>'; return; }
    if (st.flowError) { box.innerHTML = `<div class="card"><div class="note bad">${esc(st.flowError)}</div></div>`; return; }
    if (!st.flow) { box.innerHTML = '<div class="card"><span class="spin"></span> Working out what each step needs…</div>'; loadFlow(); return; }
    const d = st.flow;
    const links = connections(d);
    const general = d.messages.filter((m) => !d.steps.some((s) => s["Step ID"] === m.where));
    const missing = d.needs.filter((n) => n.Level === "MISSING").length;
    // only the steps that use or produce a value are drawn; what is not set yet (and any general problem) stays visible
    const stepNeeds = (s) => d.needs.filter((n) => n["Step No"] === s.No);
    const withData = d.steps.filter((s) => stepNeeds(s).length || (s.Produces || "").trim());
    box.innerHTML = `${missing || general.length ? `<div class="card" style="margin-top:12px">
        ${missing ? `<div class="note warn">${missing} value${missing === 1 ? " is" : "s are"} not set yet.</div>` : ""}
        ${general.map((m) => `<div class="note ${m.level === "ERROR" ? "bad" : "warn"}">${esc(m.where)}: ${esc(m.message)}</div>`).join("")}</div>` : ""}
      ${copyCard()}
      ${withData.length ? withData.map((s) => flowStep(s, stepNeeds(s), d.messages.filter((m) => m.where === s["Step ID"]), links)).join("")
        : '<div class="card"><div class="empty">No step uses or produces a value yet.</div></div>'}`;
    bindCopy(box);
    // a step's folded values stay open when the flow is drawn again (a value linked or set redraws it)
    $$("[data-more]", box).forEach((m) => m.addEventListener("toggle", () => {
      const key = `more:${m.dataset.more}`;
      if (m.open) st.open.add(key); else st.open.delete(key);
    }));
    $$("[data-take]", box).forEach((row) => bindTake(row, d.needs[+row.dataset.take], d));
    $$("[data-need]", box).forEach((row) => {
      const need = d.needs[+row.dataset.need];
      const sel = $("select", row), inp = $("input[type=text]", row);
      if (sel) sel.addEventListener("change", () => {
        if (sel.value === "__fixed") { inp.hidden = false; $("[data-set]", row).hidden = false; inp.focus(); return; }
        if (sel.value === "__default") return setNeed(need, "");
        if (sel.value === "__share") return share(need.Item.split(": ").pop());
        if (sel.value) setNeed(need, sel.value);
      });
      const apply = async (value) => {
        if ($("[data-remember]", row) && $("[data-remember]", row).checked) {
          const m = /^\{\{\s*(?:[^.}]+\.)?([^}]+?)\s*\}\}$/.exec(value);
          if (m && m[1] !== need.Item && !/^(scenario|secret)/.test(value.slice(2))) {
            try { await api(`${API}/aliases`, { method: "POST", body: { name: need.Item, alias: m[1] } }); toast(`Remembered: ${need.Item} = ${m[1]}`, "ok"); }
            catch (e) { toast(errorText(e), "bad"); }
          }
        }
        setNeed(need, value);
      };
      $("[data-set]", row).addEventListener("click", () => apply(inp.value.trim()));
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") apply(inp.value.trim()); });
      const use = $("[data-use]", row);
      if (use) use.addEventListener("click", () => apply(need.Suggested));
    });
  }

  // ---- what a step uses: a value typed (into the test data) or a value an earlier step produces, one list

  Object.assign(E, { scheduleFlow, loadFlow, setNeed, renderFlow });
}
