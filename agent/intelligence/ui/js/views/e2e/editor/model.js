// Scenario editor: The steps of a scenario: their ids, groups, adding, dropping and moving.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { storage, $ } from "../../../ui.js";
import { draftKey, uid } from "../shared.js";

export function installModel(E) {
  const { name, st, byId, scenarioBody } = E;
  const renderHeader = (...a) => E.renderHeader(...a);
  const scheduleDupes = (...a) => E.scheduleDupes(...a);
  const dropped = (...a) => E.dropped(...a);
  const renderSteps = (...a) => E.renderSteps(...a);
  const scheduleFlow = (...a) => E.scheduleFlow(...a);

  // ---------------- step ids: rows with one id, one under the other, are one step ----------------

  function nextId(framework) {
    const base = framework.toLowerCase().replace(/[^a-z0-9]+/g, "") || "step";
    const used = new Set(st.items.map((i) => i.id));
    let n = 1;
    while (used.has(`${base}${n}`)) n += 1;
    return `${base}${n}`;
  }

  // an id used by two steps that are not one under the other gets a new id (after a move)
  function normalizeIds() {
    const done = new Set();
    st.items.forEach((it, i) => {
      const prev = st.items[i - 1];
      if (prev && prev.id === it.id && prev.framework === it.framework && prev.type === "Keyword" && it.type === "Keyword") return;
      if (prev && prev.id === it.id) { it.id = nextId(it.framework); }
      if (done.has(it.id)) it.id = nextId(it.framework);
      done.add(it.id);
    });
  }

  function groups() {
    const out = [];
    st.items.forEach((it, i) => {
      if (out.length && out[out.length - 1].id === it.id) out[out.length - 1].items.push([it, i]);
      else out.push({ id: it.id, items: [[it, i]] });
    });
    return out;
  }

  function itemFrom(k) {
    return { uid: uid(), id: nextId(k.framework), framework: k.framework, type: k.type, name: k.name,
      args: k.args.map(() => ""), assign: "", data: {}, variables: {}, capture: {}, environment: "", identifier: "", notes: "",
      ...(k.type === "Test" ? { skip: [] } : {}) };
  }

  // the lines of a test the picker leaves out (unticked): [{no, keyword}]
  const skipOf = (k, dropped) => k.components.filter((c) => dropped.has(c.no)).map((c) => ({ no: c.no, keyword: c.text }));

  // opts.card: the step whose panel was edited: only its line is drawn again, so what is being typed in the panel stays
  function changed(opts = {}) {
    st.dirty = true; st.flow = null; st.check = null;
    try { storage(draftKey(name), JSON.stringify({ base: E.sc.updated, name: st.name, description: st.description, shared: st.shared, items: scenarioBody().items, blocks: st.blocksEdited ? st.blocks : undefined })); } catch (e) { /* full */ }
    renderHeader(); if (opts.card) E.refreshCard(opts.card); else renderSteps(); scheduleDupes();
    if (st.tab === "flow") scheduleFlow();
  }

  function insertAt() {
    const i = st.items.findIndex((s) => s.uid === st.selected);
    return i < 0 ? st.items.length : i + 1;
  }

  // a step with no framework (wait, checkpoint, API call, database query...) is added by kinds.js, from the registry

  function addItem(kid, at, dropped) {
    const k = byId.get(kid);
    if (!k) return;
    const it = itemFrom(k);
    if (dropped && dropped.size) it.skip = skipOf(k, dropped);
    st.items.splice(at ?? insertAt(), 0, it);
    st.selected = it.uid;
    normalizeIds();
    changed();
  }

  function move(from, to) {
    if (from === to || from < 0 || to < 0 || from >= st.items.length) return;
    const [s] = st.items.splice(from, 1);
    st.items.splice(Math.min(to, st.items.length), 0, s);
    normalizeIds();
    changed();
  }

  Object.assign(E, { nextId, normalizeIds, groups, itemFrom, changed, insertAt, addItem, move, skipOf });
}
