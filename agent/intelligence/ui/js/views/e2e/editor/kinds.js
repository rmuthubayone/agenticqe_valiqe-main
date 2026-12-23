// Scenario editor: The steps with no framework (wait, checkpoint, API call, database query, and any kind added to
// the registry, e2e/step_kinds.py): the palette that adds them, and the panel that edits them, are both built from
// the registry's schema (GET /api/e2e/step-kinds), so a new kind needs no page code (ARC-58, UX-32). Also the run
// rules any step may have (stage, tried again, runs again until a condition holds, with its light check).
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions.

import { api, esc, toast, errorText, $, $$ } from "../../../ui.js";
import { API, uid } from "../shared.js";

// ---------------- the form of a schema ----------------

const lines = (obj) => Object.entries(obj || {}).map(([k, v]) => `${k} = ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n");
const toLines = (text) => Object.fromEntries(String(text || "").split("\n").map((l) => l.trim()).filter(Boolean).map((l) => {
  const at = l.indexOf("=");
  return at < 0 ? [l, ""] : [l.slice(0, at).trim(), l.slice(at + 1).trim()];
}));

// the input of one field: its name goes in data-f, so the form is read back whatever the kind
export function fieldHtml(f, value, prefix = "") {
  const id = `${prefix}${f.name}`;
  const attr = `data-f="${esc(f.name)}" id="${esc(id)}"`;
  let input;
  if (f.type === "select") {
    input = `<select ${attr}>${(f.choices || []).map((c) => `<option ${String(value ?? f.default ?? "") === String(c) ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
  } else if (f.type === "textarea" || f.type === "lines" || f.type === "list" || f.type === "json") {
    const text = f.type === "lines" ? lines(value) : f.type === "list" ? (value || []).join("\n")
      : f.type === "json" ? (value === undefined || value === null ? "" : typeof value === "string" ? value : JSON.stringify(value)) : (value ?? "");
    input = `<textarea ${attr} rows="${f.type === "textarea" ? 3 : 2}">${esc(text)}</textarea>`;
  } else if (f.type === "number") {
    input = `<input ${attr} type="number" step="any" ${f.min !== undefined ? `min="${f.min}"` : ""} ${f.max !== undefined ? `max="${f.max}"` : ""} value="${esc(value ?? f.default ?? "")}">`;
  } else {
    input = `<input ${attr} value="${esc(value ?? f.default ?? "")}" ${f.max_length ? `maxlength="${f.max_length}"` : ""}>`;
  }
  return `<label class="field small" for="${esc(id)}">${esc(f.label)}${f.required ? " *" : ""}${input}${f.help ? `<span class="muted">${esc(f.help)}</span>` : ""}</label>`;
}

// the values typed in the form: {field: value}, a value left empty is left out
export function readFields(box, fields, prefix = "") {
  const out = {};
  for (const f of fields) {
    const el = box.querySelector(`[id="${CSS.escape(`${prefix}${f.name}`)}"]`);
    if (!el) continue;
    const text = el.value;
    if (f.type === "number") { if (text.trim() !== "") out[f.name] = Number(text); }
    else if (f.type === "lines") { const o = toLines(text); if (Object.keys(o).length) out[f.name] = o; }
    else if (f.type === "list") { const l = text.split("\n").map((s) => s.trim()).filter(Boolean); if (l.length) out[f.name] = l; }
    else if (f.type === "json") { if (text.trim()) { try { out[f.name] = JSON.parse(text); } catch (e) { out[f.name] = text; } } }
    else if (text.trim() !== "") out[f.name] = text;
  }
  return out;
}

// what is wrong with the values, by the schema (the server checks the rest: POST .../step-kinds/{name}/check)
export function problems(fields, values) {
  const out = [];
  for (const f of fields) {
    const v = values[f.name];
    if (v === undefined) { if (f.required) out.push(`${f.label}: give a value`); continue; }
    if (f.type === "number") {
      if (!Number.isFinite(v)) out.push(`${f.label}: a number`);
      else if (f.min !== undefined && (f.exclusive_min ? v <= f.min : v < f.min)) out.push(`${f.label}: ${f.exclusive_min ? "above" : "at least"} ${f.min}`);
      else if (f.max !== undefined && v > f.max) out.push(`${f.label}: at most ${f.max}`);
    } else if (f.type === "select" && !(f.choices || []).includes(v)) out.push(`${f.label}: one of ${(f.choices || []).join(", ")}`);
    else if (f.max_length && String(v).length > f.max_length) out.push(`${f.label}: at most ${f.max_length} characters`);
  }
  return out;
}

// the settings of a step from the form: a kind whose value is one field (wait) takes that; the others keep the
// settings the form does not show (a field it has no input for) as they were
export const toSettings = (kind, values, base) => (kind.scalar ? values[kind.scalar]
  : { ...Object.fromEntries(Object.entries(base || {}).filter(([k]) => !kind.fields.some((f) => f.name === k))), ...values });
export const fromSettings = (kind, settings) => (kind.scalar ? { [kind.scalar]: settings } : settings || {});

export function installKinds(E) {
  const { page, st } = E;
  const changed = (...a) => E.changed(...a);
  const kinds = () => (E.kinds && E.kinds.kinds || []).filter((k) => !k.needs_framework);
  const kindOf = (it) => kinds().find((k) => k.label === it.type);
  const say = (box, text) => { const m = $("[data-kerr]", box); if (m) { m.textContent = text || ""; m.hidden = !text; } };

  // the settings checked: [settings, title] or null (the problem said in box)
  async function check(name, settings, box, schema, values) {
    const found = schema ? problems(schema, values) : [];
    if (found.length) { say(box, found.join(". ") + "."); return null; }
    try {
      const r = await api(`${API}/step-kinds/${encodeURIComponent(name)}/check`, { method: "POST", body: { settings } });
      if (!r.ok) { say(box, r.message); return null; }
      say(box, "");
      if (r.note) toast(r.note, "");
      return r;
    } catch (e) { say(box, errorText(e)); return null; }
  }

  // ---------------- the palette: add a step of any kind after the chosen step ----------------

  function renderKindPalette(box) {
    if (!box) return;
    box.innerHTML = kinds().map((k) => `<details class="palgroup kindbox" data-kindbox="${esc(k.name)}">
        <summary class="palkind"><b>${esc(k.label)}</b> <span class="small muted">${esc(k.description || "")}</span></summary>
        ${k.fields.map((f) => fieldHtml(f, undefined, `new-${k.name}-`)).join("")}
        ${k.uses_environment ? fieldHtml({ name: "environment", label: "Environment", type: "text", help: "Empty: the environment of the run" }, "", `new-${k.name}-`) : ""}
        <div class="small bad-text" data-kerr role="alert" hidden></div>
        <div class="toolbar"><button class="btn sm" data-addkind="${esc(k.name)}">Add the ${esc(k.label.toLowerCase())} after the chosen step</button></div></details>`).join("");
    $$("[data-addkind]", box).forEach((b) => b.addEventListener("click", async () => {
      const k = kinds().find((x) => x.name === b.dataset.addkind), at = b.closest("[data-kindbox]");
      const values = readFields(at, k.fields, `new-${k.name}-`);
      const settings = toSettings(k, values, {});
      const r = await check(k.name, settings, at, k.fields, values);
      if (!r) return;
      const env = k.uses_environment ? (readFields(at, [{ name: "environment", type: "text" }], `new-${k.name}-`).environment || "") : "";
      E.addKind(k, r.settings, r.title, env);
      toast(`${k.label} added`, "ok");
    }));
  }

  function addKind(k, settings, title, environment = "") {
    const it = { uid: uid(), id: E.nextId(k.name), framework: "", type: k.label, name: title, args: [], assign: "", data: {}, variables: {},
      capture: {}, environment, identifier: "", notes: "", rules: { [k.key]: settings, title: "" } };
    st.items.splice(E.insertAt(), 0, it);
    st.selected = it.uid;
    E.normalizeIds();
    changed();
  }

  // ---------------- the panel of a chosen step: its settings, and its run rules ----------------

  const cond = (c) => (c && c.value !== undefined && !c.all && !c.any && !c.not ? c : null);

  function kindPanel(it) {
    const k = kindOf(it);
    const rules = it.rules || {};
    const own = k ? `<div class="kindpanel" data-kpanel>
        <b class="small">${esc(k.label)} settings</b>
        <label class="field small">Name on the page<input data-ktitle value="${esc(rules.title || "")}" placeholder="${esc(it.name)}"></label>
        ${k.fields.map((f) => fieldHtml(f, fromSettings(k, rules[k.key])[f.name], `edit-${it.uid}-`)).join("")}
        ${k.uses_environment ? fieldHtml({ name: "environment", label: "Environment", type: "text", help: "Empty: the environment of the run" }, it.environment, `edit-${it.uid}-`) : ""}
        <div class="small bad-text" data-kerr role="alert" hidden></div></div>` : "";
    return `<div data-panel="${esc(it.uid)}" class="steppanel">${own}${rulesPanel(it)}</div>`;
  }

  function rulesPanel(it) {
    const r = it.rules || {}, until = r.until, retry = typeof r.retry === "number" ? { times: r.retry } : r.retry || {};
    const c = until ? cond(until.condition) : null;
    const ops = (E.kinds && E.kinds.operators) || [];
    const apiKind = kinds().find((x) => x.name === "api");
    const own = kindOf(it), more = !own || (own.extra_keys || []).includes("retry");      // a wait or checkpoint is not tried again
    return `<details class="rulespanel" data-rules-panel ${r.retry || r.until || (r.stage && r.stage !== "main") ? "open" : ""}><summary class="small">Run rules: set-up or clean-up, tried again, wait until</summary>
      <div class="grid g2">
        <label class="field small">When it runs<select data-r="stage"><option value="main">With the other steps</option><option value="setup" ${r.stage === "setup" ? "selected" : ""}>Set-up: before the others</option><option value="cleanup" ${r.stage === "cleanup" ? "selected" : ""}>Clean-up: after the others, always</option></select></label>
        ${own ? "" : `<label class="field small">Environment of this step<input data-r="env" value="${esc(it.environment || "")}" placeholder="the run's environment"></label>`}
        ${more ? `<label class="field small">Tried again when it fails (times, 0: not)<input data-r="retry-times" type="number" min="0" max="10" value="${esc(retry.times ?? "")}"></label>
        <label class="field small">Seconds between the tries<input data-r="retry-pause" type="number" min="0" max="3600" value="${esc(retry.pause ?? "")}"></label>` : ""}</div>
      ${more ? `<label class="check small"><input type="checkbox" data-r="until-on" ${until ? "checked" : ""}> Run it again until a condition holds</label>
      ${until && !c ? `<div class="small muted">Its condition is made of several (all / any / not): VALIQE keeps it as it is.</div>` : ""}
      <div class="grid g2" data-r-until ${until ? "" : "hidden"}>
        ${c || !until ? `<label class="field small">Value<input data-r="c-value" value="${esc(c ? c.value : "")}" placeholder="{{step.Status}}"></label>
        <label class="field small">Is<select data-r="c-is">${ops.map((o) => `<option ${(c ? c.is : "equals") === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>
        <label class="field small">To<input data-r="c-to" value="${esc(c && c.to !== undefined ? c.to : "")}"></label>` : ""}
        <label class="field small">For at most (seconds)<input data-r="within" type="number" min="1" value="${esc(until ? until.within ?? 300 : 300)}"></label>
        <label class="field small">Every (seconds)<input data-r="every" type="number" min="0" value="${esc(until ? until.every ?? 10 : 10)}"></label></div>
      ${apiKind ? `<details data-r-check ${until && until.check ? "open" : ""} ${until ? "" : "hidden"}><summary class="small">Light check: an API call each time, instead of running the whole step again</summary>
        ${apiKind.fields.filter((f) => ["method", "url", "status", "keep"].includes(f.name)).map((f) => fieldHtml(f, (until && until.check || {})[f.name], `check-${it.uid}-`)).join("")}</details>` : ""}` : ""}
      <div class="small bad-text" data-kerr role="alert" hidden></div></details>`;
  }

  // the run rules typed in the panel, as the step's rules
  function readRules(panel, it) {
    const g = (n) => $(`[data-r="${n}"]`, panel);
    const out = { stage: g("stage").value };
    const times = g("retry-times") ? g("retry-times").value.trim() : "";
    if (times && Number(times) > 0) out.retry = { times: Number(times), pause: Number(g("retry-pause").value || 0) };
    if (g("until-on") && g("until-on").checked) {
      const old = (it.rules || {}).until || {};
      const condition = cond(old.condition) || !old.condition
        ? { value: g("c-value") ? g("c-value").value : "", is: g("c-is") ? g("c-is").value : "equals", ...((g("c-is") ? g("c-is").value : "") && (E.kinds.no_operand || []).includes(g("c-is").value) ? {} : { to: g("c-to").value }) }
        : old.condition;
      out.until = { condition, within: Number(g("within").value || 300), every: Number(g("every").value || 10) };
      const api = kinds().find((x) => x.name === "api");
      const values = api ? readFields(panel, api.fields.filter((f) => ["method", "url", "status", "keep"].includes(f.name)), `check-${it.uid}-`) : {};
      if (values.url) out.until.check = { ...(old.check || {}), ...values };
    }
    return out;
  }

  function bindPanels(box) {
    $$("[data-panel]", box).forEach((panel) => {
      const it = st.items.find((x) => x.uid === panel.dataset.panel);
      if (!it) return;
      const k = kindOf(it);
      const kp = $("[data-kpanel]", panel);
      if (kp && k) {
        const apply = async () => {
          const values = readFields(kp, k.fields, `edit-${it.uid}-`);
          const settings = toSettings(k, values, (it.rules || {})[k.key]);
          const r = await check(k.name, settings, kp, k.fields, values);
          if (!r) return;
          const title = $("[data-ktitle]", kp).value.trim();
          it.rules = { ...(it.rules || {}), [k.key]: r.settings, title };
          if (k.uses_environment) it.environment = readFields(kp, [{ name: "environment", type: "text" }], `edit-${it.uid}-`).environment || "";
          it.name = title || r.title;
          changed({ card: it });
        };
        $$("input,select,textarea", kp).forEach((el) => el.addEventListener("change", apply));
      }
      const rp = $("[data-rules-panel]", panel);
      if (rp) {
        const show = () => {
          const on = $('[data-r="until-on"]', rp).checked;
          $$("[data-r-until],[data-r-check]", rp).forEach((e) => { e.hidden = !on; });
        };
        if ($('[data-r="until-on"]', rp)) $('[data-r="until-on"]', rp).addEventListener("change", show);
        const apply = async () => {
          const rules = readRules(rp, it);
          const r = await check("rules", rules, rp, null, null);
          if (!r) return;
          const next = { ...(it.rules || {}) };
          for (const key of ["retry", "until", "stage"]) delete next[key];
          if (r.settings.stage !== "main") next.stage = r.settings.stage;
          if (r.settings.retry) next.retry = r.settings.retry;
          if (r.settings.until) next.until = r.settings.until;
          it.rules = next;
          if ($('[data-r="env"]', rp)) it.environment = $('[data-r="env"]', rp).value.trim();
          changed({ card: it });
        };
        $$("input,select,textarea", rp).forEach((el) => el.addEventListener("change", apply));
      }
    });
  }

  Object.assign(E, { kindOf, kindsList: kinds, renderKindPalette, addKind, kindPanel, rulesPanel, bindPanels });
}
