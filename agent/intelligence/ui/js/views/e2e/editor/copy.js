// Scenario editor: Copy the values of another scenario, and the values scenarios share.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, table, toast, $, $$ } from "../../../ui.js";
import { API, ROUTE, enc, links, shortName } from "../shared.js";

export function installCopy(E) {
  const { page, name, st, H } = E;
  const changed = (...a) => E.changed(...a);
  const renderFlow = (...a) => E.renderFlow(...a);
  const stepLabel = (...a) => E.stepLabel(...a);

  // the longest run, in order, of the same tests and keywords in both: [[index here, index there]]
  const itemKey = (it) => `${it.framework}|${it.type}|${it.name}`;
  function alignItems(a, b) {
    const n = a.length, m = b.length;
    const L = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) {
      L[i][j] = itemKey(a[i]) === itemKey(b[j]) ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    }
    const pairs = [];
    for (let i = 0, j = 0; i < n && j < m;) {
      if (itemKey(a[i]) === itemKey(b[j])) { pairs.push([i, j]); i++; j++; }
      else if (L[i + 1][j] >= L[i][j + 1]) i++; else j++;
    }
    return pairs;
  }

  // what copying `other` would change: [{apply, label}] and the values left behind (their step has no match here).
  // A value already set here stays, unless replace.
  function copyPlan(other, replace) {
    const pairs = alignItems(st.items, other.items);
    const ids = {};
    for (const [i, j] of pairs) if (!(other.items[j].id in ids)) ids[other.items[j].id] = st.items[i].id;
    const remap = (v) => {
      let ok = true;
      const out = String(v).replace(/\{\{\s*([^.}]+?)\.([^}]+?)\s*\}\}/g, (m, id, col) =>
        (id === "scenario" || id === "run" ? m : ids[id] ? `{{${ids[id]}.${col}}}` : ((ok = false), m)));
      return ok ? out : null;
    };
    const changes = [], left = [];
    const take = (label, value, now, apply) => {
      if (value === "" || value == null || value === now || (now && !replace)) return;
      const r = remap(value);
      if (r === null) left.push(label); else if (r !== now) changes.push({ label, apply: () => apply(r) });
    };
    for (const [i, j] of pairs) {
      const to = st.items[i], from = other.items[j], where = `${shortName(to)}`;
      (from.args || []).forEach((v, k) => take(`${where}: argument ${k + 1}`, v, (to.args || [])[k], (r) => {
        const args = [...(to.args || [])];
        while (args.length <= k) args.push("");
        args[k] = r; to.args = args;
      }));
      for (const key of ["data", "variables"]) {
        for (const [c, v] of Object.entries(from[key] || {})) {
          take(`${where}: ${c}`, v, (to[key] || {})[c], (r) => { to[key] = { ...(to[key] || {}), [c]: r }; });
        }
      }
      for (const [c, v] of Object.entries(from.capture || {})) {
        take(`${where}: passes on ${c}`, v, (to.capture || {})[c], (r) => { to.capture = { ...(to.capture || {}), [c]: r }; });
      }
      take(`${where}: its result as`, from.assign, to.assign, (r) => { to.assign = r; });
    }
    for (const [k, v] of Object.entries(other.shared || {})) {
      take(`one value for every step: ${k}`, v, st.shared[k], (r) => { st.shared = { ...st.shared, [k]: r }; });
    }
    return { pairs, changes, left };
  }

  // the saved scenarios, read once when Values between steps first needs them
  async function loadOthers() {
    if (st.others) return;
    st.others = [];
    try {
      const list = (await api(`${API}/scenarios`)).scenarios.filter((s) => s.name !== name && s.steps);
      st.others = (await Promise.all(list.map((s) => api(`${API}/scenarios/${enc(s.name)}`).catch(() => null)))).filter(Boolean);
    } catch (e) { st.others = []; }
    if (st.tab === "flow" && st.flow) renderFlow($("[data-body]", page));
  }

  function copyCard() {
    if (!st.others) { loadOthers(); return ""; }
    const options = st.others.map((o) => ({ o, plan: copyPlan(o, false) }))
      .filter((x) => x.plan.pairs.length && copyPlan(x.o, true).changes.length)       // something it could give here
      .sort((a, b) => b.plan.pairs.length - a.plan.pairs.length);
    if (!options.length) return "";
    return `<div class="card"><${H} style="margin-top:0">Copy data links from another scenario <span class="small muted">its steps that are the same, in the same order, give theirs to these</span></${H}>
      <div class="toolbar"><select data-cpfrom aria-label="Scenario to copy from">${options.map(({ o, plan }) =>
        `<option value="${esc(o.name)}">${esc(o.name)}: ${plan.pairs.length} of ${st.items.length} step lines the same, ${plan.changes.length} value(s) to copy</option>`).join("")}</select>
        <label class="check small"><input type="checkbox" data-cprepl> also replace values set here</label>
        <button class="btn sm primary" data-cpgo>Copy</button></div>
      <div class="small muted" data-cpnote style="margin-top:6px"></div></div>`;
  }

  function bindCopy(box) {
    const from = $("[data-cpfrom]", box);
    if (!from) return;
    const plan = () => copyPlan(st.others.find((o) => o.name === from.value), $("[data-cprepl]", box).checked);
    const note = () => {
      const p = plan();
      $("[data-cpnote]", box).innerHTML = (p.changes.length ? `Copies: ${p.changes.map((c) => esc(c.label)).join(", ")}.` : "Nothing to copy: the same steps already have these values (tick replace to overwrite them).")
        + (p.left.length ? ` <span class="warn-text">Not copied (they come from a step with no match here): ${p.left.map(esc).join(", ")}.</span>` : "");
    };
    from.addEventListener("change", note);
    $("[data-cprepl]", box).addEventListener("change", note);
    note();
    $("[data-cpgo]", box).addEventListener("click", () => {
      const p = plan();
      if (!p.changes.length) { toast("Nothing to copy", ""); return; }
      p.changes.forEach((c) => c.apply());
      changed();
      toast(`${p.changes.length} value(s) copied from ${from.value}${p.left.length ? `; ${p.left.length} not copied` : ""}. Save to keep them.`, "ok");
    });
  }

  // ---- one value for every step (the scenario's "shared"): a field given once, read by every step that reads it

  function share(column) {
    if (!st.shared[column]) st.shared = { ...st.shared, [column]: `{{scenario.${column}}}` };
    changed();
    toast(`${column}: one value for every step, from the test data sheet (change where it comes from at the top)`, "ok");
  }

  function sharedCard(d) {
    const keys = Object.keys(st.shared);
    const columns = [...new Set(d.needs.filter((n) => n.Kind === "data").map((n) => n.Item))].sort((a, b) => a.localeCompare(b));
    const users = (key) => d.needs.filter((n) => (n.From || "").startsWith(`shared ${key}:`)).map((n) => `${stepLabel(d, n["Step ID"])}: ${n.Item}`);
    const choices = (key) => {
      const value = st.shared[key];
      const opts = [[`test data column ${key}`, `{{scenario.${key}}}`]];
      for (const s of d.steps) {
        opts.push([`${stepLabel(d, s["Step ID"])} (${s["Step ID"]}): its ${key}`, `{{${s["Step ID"]}.${key}}}`]);
        for (const g of (s.Produces || "").split(", ").filter((x) => x && x !== key)) opts.push([`${stepLabel(d, s["Step ID"])} (${s["Step ID"]}): ${g}`, `{{${s["Step ID"]}.${g}}}`]);
      }
      const typed = !opts.some(([, v]) => v === value);
      return `<select data-shsel="${esc(key)}" aria-label="Where ${esc(key)} comes from">${opts.map(([l, v]) => `<option value="${esc(v)}" ${v === value ? "selected" : ""}>${esc(l)}</option>`).join("")}
          <option value="__fixed" ${typed ? "selected" : ""}>a value I type…</option></select>
        <input data-shval="${esc(key)}" value="${esc(typed ? value : "")}" placeholder="the value" ${typed ? "" : "hidden"} aria-label="${esc(key)} value" size="14">`;
    };
    return `<div class="card"><${H} style="margin-top:0">One value for every step <span class="small muted">a field given once: every step that uses it (under this name or a same field) gets this value</span></${H}>
      ${keys.length ? `<div class="tw"><table class="needs"><thead><tr><th>Field</th><th>Comes from</th><th>Steps that get it</th><th></th></tr></thead><tbody>
        ${keys.map((k) => { const u = users(k); return `<tr><td><b>${esc(k)}</b></td><td><div class="val">${choices(k)}</div></td>
          <td class="small">${u.length ? u.map(esc).join("<br>") : '<span class="muted">no step reads it (yet)</span>'}</td>
          <td><button class="btn sm" data-shrm="${esc(k)}" aria-label="Stop sharing ${esc(k)}">✕</button></td></tr>`; }).join("")}</tbody></table></div>` : ""}
      <datalist id="sharecols">${columns.map((c) => `<option value="${esc(c)}">`).join("")}</datalist>
      <div class="toolbar" style="margin-top:8px"><input list="sharecols" data-shnew placeholder="Quantity" aria-label="Field to share" size="22"><button class="btn sm" data-shadd>+ One value for every step</button>
        <span class="small muted">Taken from a step: that step and the ones before it keep their own. Other names of a field: <a href="${ROUTE.fields}">Same fields</a>.</span></div></div>`;
  }

  function bindShared(box) {
    $$("[data-shsel]", box).forEach((sel) => sel.addEventListener("change", () => {
      const key = sel.dataset.shsel;
      if (sel.value === "__fixed") { const inp = $(`[data-shval="${CSS.escape(key)}"]`, box); inp.hidden = false; inp.focus(); return; }
      st.shared = { ...st.shared, [key]: sel.value }; changed();
    }));
    $$("[data-shval]", box).forEach((inp) => inp.addEventListener("change", () => {
      if (!inp.value.trim()) return;
      st.shared = { ...st.shared, [inp.dataset.shval]: inp.value.trim() }; changed();
    }));
    $$("[data-shrm]", box).forEach((b) => b.addEventListener("click", () => {
      const rest = { ...st.shared }; delete rest[b.dataset.shrm]; st.shared = rest; changed();
    }));
    const add = () => { const v = $("[data-shnew]", box).value.trim(); if (v) share(v); };
    $("[data-shadd]", box).addEventListener("click", add);
    $("[data-shnew]", box).addEventListener("keydown", (e) => { if (e.key === "Enter") add(); });
  }

  Object.assign(E, { alignItems, copyPlan, loadOthers, copyCard, bindCopy, share, sharedCard, bindShared, itemKey });
}
