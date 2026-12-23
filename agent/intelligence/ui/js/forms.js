// Forms: render editable fields from field specs (qeip/schema.py) and collect changes.
//
//   const form = renderForm(root, fields, values, { meta, allowReset, onChange });
//   form.changes()      -> {key: value | null}  (null = reset to default)
//   form.showErrors({key: message}); form.hasChanges()
//
// Field types: str, int, float, bool, enum, list, map, objmap, json.
// meta[key] may carry {route, applied, overridden, default} for agent parameters.

import { api as call, esc, zoneNote } from "./ui.js";

// The live lists a select offers instead of free text (a field's choices_from: apps, environments, models; the
// server's /api/choices). One fetch shared by every form and the schedule editor, kept for a few seconds so a
// screen with several forms asks once. project: a platform administrator looking at another project's settings.
const listCache = {};
export function liveLists(project = "") {
  const hit = listCache[project];
  if (hit && Date.now() - hit.at < 5000) return hit.promise;
  const promise = call(`/api/choices${project ? `?project=${encodeURIComponent(project)}` : ""}`)
    .catch(() => ({ apps: [], environments: {}, models: [] }));     // no list: the field stays a text box
  listCache[project] = { at: Date.now(), promise };
  return promise;
}
// The environments to offer: the application's own, else every application's (each name once).
export function envChoices(lists, app) {
  const all = lists.environments || {};
  return app && all[app] ? all[app] : [...new Set(Object.values(all).flat())].sort();
}

const openMemory = {};          // form id -> the names of the groups left open
const same = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const clone = (v) => (v == null ? v : JSON.parse(JSON.stringify(v)));

function shown(v) {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.length ? v.join(", ") : "(none)";
  if (typeof v === "object") {
    const text = JSON.stringify(v);
    if (text.length <= 160) return text;
    // A long default (the crawler's popup words): its size, not the whole of it.
    const keys = Object.keys(v);
    return `${keys.length} entries (${keys.slice(0, 4).join(", ")}${keys.length > 4 ? ", …" : ""}), ${text.length} characters`;
  }
  return String(v);
}

export function renderForm(root, fields, values, opts = {}) {
  const meta = opts.meta || {};
  const allowReset = opts.allowReset !== false;
  const initial = {};
  const current = {};
  fields.forEach((f) => { initial[f.key] = clone(values[f.key] ?? null); current[f.key] = clone(initial[f.key]); });

  const groups = [];
  fields.forEach((f) => {
    const g = f.group || "Settings";
    let grp = groups.find((x) => x.name === g);
    if (!grp) { grp = { name: g, fields: [] }; groups.push(grp); }
    grp.fields.push(f);
  });

  // SET-D: more than one group: each group expands and collapses (the groups the fields already carry), a list of
  // them at the top jumps to each, and "changed from default" shows only what differs, with its count.
  // A single group (a form for one section) is drawn flat, as before. opts.id keeps which groups are open
  // across a redraw of the same form (a save draws the screen again).
  const many = groups.length > 1;
  const formId = opts.id || root.dataset.formId || location.hash.split("?")[0] || "form";
  const remembered = (openMemory[formId] = openMemory[formId] || new Set(many ? [groups[0].name] : []));
  const groupBox = (g) => `<${many ? "details" : "section"} class="form-group" data-group="${esc(g.name)}" ${many && remembered.has(g.name) ? "open" : ""}>
      ${many ? `<summary><h2>${esc(g.name)}</h2><span class="badge over" data-gcount hidden></span></summary>` : `<h2>${esc(g.name)}</h2>`}
      <div class="fields">${g.fields.map((f) => fieldShell(f)).join("")}</div>
    </${many ? "details" : "section"}>`;
  const chrome = many ? `<div class="form-nav" role="navigation" aria-label="Setting groups">
      <span class="small muted">Jump to</span>${groups.map((g) => `<a href="#" class="chip toggle" data-jump="${esc(g.name)}">${esc(g.name)}</a>`).join("")}
      <label class="check small right" title="Show only the settings whose value is not the default"><input type="checkbox" data-onlychanged> Changed from default (<span data-changedcount>0</span>)</label>
      <a href="#" class="small" data-expandall>Expand all</a><a href="#" class="small" data-collapseall>Collapse all</a></div>` : "";
  root.innerHTML = chrome + groups.map(groupBox).join("");

  // choices_from fields turn into selects once the live lists have come (a text box until then, and when no list)
  let lists = opts.lists || null;
  if (!lists && fields.some((f) => f.choices_from)) {
    liveLists(opts.project || "").then((l) => {
      if (!root.isConnected) return;
      lists = l;
      fields.filter((f) => f.choices_from).forEach((f) => renderControl(f));
    });
  }
  const choicesOf = (f) => {
    if (!f.choices_from || !lists) return null;
    const list = f.choices_from === "environments"
      ? envChoices(lists, f.env_of ? (current[f.env_of] ?? defaultOf(fields.find((x) => x.key === f.env_of) || {})) : "")
      : lists[f.choices_from] || [];
    return list.length ? list : null;
  };

  fields.forEach((f) => renderControl(f));

  // Each field's name is tied to its control(s), so a screen reader announces it (UX-35): the name is the label's
  // aria-labelledby when the field has one control, else each control (a row's name and value) gets the field's
  // name and its own placeholder. Controls drawn later (a row added) are named as they appear.
  let labelled = 0;
  function nameControls() {
    root.querySelectorAll(".field").forEach((box) => {
      const lab = box.querySelector(".lab > span");
      if (!lab) return;
      if (!lab.id) lab.id = `flab-${labelled++}-${Math.random().toString(36).slice(2, 7)}`;
      const ctls = [...box.querySelectorAll(".ctl input, .ctl select, .ctl textarea")]
        .filter((c) => !c.hasAttribute("aria-label") && !c.hasAttribute("aria-labelledby"));
      const rows = box.querySelectorAll(".ctl input, .ctl select, .ctl textarea").length;
      ctls.forEach((c) => {
        if (rows <= 1) c.setAttribute("aria-labelledby", lab.id);
        else c.setAttribute("aria-label", `${lab.textContent}: ${c.getAttribute("placeholder") || c.type || "value"}`);
      });
    });
  }
  nameControls();
  // one observer per form root: a form rendered again into the same root drops the earlier one, and one whose root
  // has left the page disconnects itself (NEW-32)
  if (root._nameWatch) root._nameWatch.disconnect();
  const watch = new MutationObserver(() => {
    if (!root.isConnected) { watch.disconnect(); return; }
    nameControls();
  });
  root._nameWatch = watch;
  watch.observe(root, { childList: true, subtree: true });

  function defaultOf(f) {
    return meta[f.key] && "default" in meta[f.key] ? meta[f.key].default : f.default;
  }

  function fieldShell(f) {
    const m = meta[f.key] || {};
    const wide = ["list", "map", "objmap", "json"].includes(f.type);
    // in plain words: a value the agent does not read yet says so; how a value reaches the agent (an option of its
    // command, a setting of its environment, a file) is the screen's Details, not a badge on every field (UX-03)
    const pending = m.route === "module" && !m.applied;
    const route = pending ? `<span class="badge module" title="Saved: the agent does not use this value yet">saved – not used yet</span>` : "";
    const over = m.overridden ? `<span class="badge over" title="Not the default value">changed</span>` : "";
    const clock = f.clock ? `<span class="badge zone" title="The server's own clock and time zone">${esc(zoneNote())}</span>` : "";
    const ro = f.readonly ? `<span class="badge">read-only</span>` : "";
    return `<div class="field ${wide ? "wide" : ""}" data-key="${esc(f.key)}">
      <div class="lab"><span>${esc(f.label || f.key)}</span>${route}${over}${ro}${clock}</div>
      <div class="ctl"></div>
      ${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}
      <div class="def"></div><div class="err" hidden></div></div>`;
  }

  function el(f) { return root.querySelector(`.field[data-key="${CSS.escape(f.key)}"]`); }

  function updateState(f) {
    const box = el(f);
    const changed = !same(current[f.key], initial[f.key]);
    box.classList.toggle("changed", changed);
    const def = defaultOf(f);
    const defBox = box.querySelector(".def");
    const parts = [];
    if (def != null && f.type !== "objmap") parts.push(`default: ${esc(shown(def))}`);
    if (allowReset && !f.readonly && !f.required && current[f.key] != null && f.type !== "objmap" && !(meta[f.key] && meta[f.key].route === "file")) {
      parts.push(`<a href="#" data-reset>reset to default</a>`);
    }
    defBox.innerHTML = parts.join(" · ");
    const reset = defBox.querySelector("[data-reset]");
    if (reset) reset.addEventListener("click", (e) => {
      e.preventDefault(); current[f.key] = null; renderControl(f); changedHook();
    });
  }

  function changedHook() { refreshGroups(); if (opts.onChange) opts.onChange(api.hasChanges()); }

  function set(f, v) {
    current[f.key] = v; updateState(f); changedHook();
    // an environment list follows the application chosen beside it
    fields.filter((x) => x.env_of === f.key && x.choices_from).forEach((x) => renderControl(x));
  }

  function renderControl(f) {
    const box = el(f).querySelector(".ctl");
    const v = current[f.key];
    const def = defaultOf(f);
    const dis = f.readonly ? "disabled" : "";
    const t = f.type;
    const picks = t === "str" && !f.readonly ? choicesOf(f) : null;
    if (picks) {
      // a live list: the saved value stays selectable even when it is no longer in the list (it is then marked)
      const odd = v != null && v !== "" && !picks.includes(v) ? `<option value="${esc(v)}" selected>${esc(v)} (not in the list)</option>` : "";
      const blank = v == null || v === "" ? `<option value="" selected>${allowReset ? `(default${def ? `: ${esc(def)}` : ""})` : ""}</option>` : (allowReset ? "" : `<option value=""></option>`);
      box.innerHTML = `<select>${blank}${odd}${picks.map((c) => `<option value="${esc(c)}" ${v === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
      const sel = box.firstElementChild;
      sel.addEventListener("change", () => set(f, sel.value === "" ? (initial[f.key] == null ? null : "") : sel.value));
    } else if (t === "str" || t === "int" || t === "float") {
      const type = t === "str" ? "text" : "number";
      const step = t === "float" ? 'step="any"' : 'step="1"';
      box.innerHTML = `<input type="${type}" ${t !== "str" ? step : ""} ${dis}
        ${f.min != null ? `min="${f.min}"` : ""} ${f.max != null ? `max="${f.max}"` : ""}
        value="${esc(v ?? "")}" placeholder="${esc(def ?? "")}">`;
      const input = box.firstElementChild;
      input.addEventListener("input", () => {
        const raw = input.value;
        if (raw === "") set(f, initial[f.key] == null ? null : (t === "str" ? "" : null));
        else set(f, t === "str" ? raw : Number(raw));
      });
    } else if (t === "bool") {
      const on = v == null ? !!def : !!v;
      box.innerHTML = `<label class="switch"><input type="checkbox" ${on ? "checked" : ""} ${dis}><span>${on ? "On" : "Off"}</span></label>`;
      const input = box.querySelector("input");
      input.addEventListener("change", () => {
        box.querySelector("span").textContent = input.checked ? "On" : "Off";
        set(f, input.checked);
      });
    } else if (t === "enum") {
      const choices = f.choices || [];
      const blank = allowReset && v == null ? `<option value="" selected>(default${def != null ? `: ${esc(def)}` : ""})</option>` : "";
      box.innerHTML = `<select ${dis}>${blank}${choices.map((c) =>
        `<option value="${esc(c)}" ${v === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
      const sel = box.firstElementChild;
      sel.addEventListener("change", () => set(f, sel.value === "" ? null : sel.value));
    } else if (t === "list") {
      const list = Array.isArray(v) ? v : [];
      box.innerHTML = `<textarea rows="${Math.min(10, Math.max(3, list.length + 1))}" ${dis}
        placeholder="One per line${def && def.length ? " (default: " + esc(shown(def)) + ")" : ""}">${esc(list.join("\n"))}</textarea>`;
      const ta = box.firstElementChild;
      ta.addEventListener("input", () => {
        const items = ta.value.split("\n").map((s) => s.trim()).filter(Boolean);
        set(f, items.length || initial[f.key] != null ? items : null);
      });
    } else if (t === "map") {
      renderMap(f, box);
    } else if (t === "objmap") {
      renderObjmap(f, box);
    } else if (t === "json") {
      const text = v == null ? "" : JSON.stringify(v, null, 2);
      box.innerHTML = `<textarea class="code" rows="${Math.min(24, Math.max(6, text.split("\n").length + 1))}" ${dis}
        placeholder="${f.json_type === "list" ? "[ ]" : "{ }"}">${esc(text)}</textarea>`;
      const ta = box.firstElementChild;
      ta.addEventListener("input", () => {
        const errBox = el(f).querySelector(".err");
        if (ta.value.trim() === "") { errBox.hidden = true; set(f, null); return; }
        try {
          const parsed = JSON.parse(ta.value);
          errBox.hidden = true; el(f).classList.remove("invalid");
          set(f, parsed);
        } catch (e) {
          errBox.textContent = `Invalid JSON: ${e.message}`; errBox.hidden = false; el(f).classList.add("invalid");
        }
      });
    }
    updateState(f);
  }

  function renderMap(f, box) {
    const obj = current[f.key] && typeof current[f.key] === "object" ? current[f.key] : {};
    const rows = Object.entries(obj);
    box.innerHTML = `<div class="kv">${rows.map(([k, val], i) => `
      <div class="kvrow" data-i="${i}"><input value="${esc(k)}" placeholder="name" data-k>
      <input value="${esc(val)}" placeholder="value" data-v>
      <button class="btn sm" data-del title="Remove">✕</button></div>`).join("")}
      <div><button class="btn sm" data-add>+ Add</button></div></div>`;
    const collect = () => {
      const out = {};
      box.querySelectorAll(".kvrow").forEach((r) => {
        const k = r.querySelector("[data-k]").value.trim();
        if (k) out[k] = r.querySelector("[data-v]").value;
      });
      set(f, Object.keys(out).length || initial[f.key] != null ? out : null);
    };
    box.querySelectorAll("input").forEach((i) => i.addEventListener("input", collect));
    box.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", (e) => {
      e.preventDefault(); b.closest(".kvrow").remove(); collect();
    }));
    box.querySelector("[data-add]").addEventListener("click", (e) => {
      e.preventDefault();
      const o = { ...(current[f.key] || {}) }; let n = 1;
      while (`name${n}` in o) n++;
      o[`name${n}`] = ""; current[f.key] = o; renderMap(f, box); updateState(f); changedHook();
    });
  }

  function renderObjmap(f, box) {
    const obj = current[f.key] && typeof current[f.key] === "object" ? current[f.key] : {};
    const entries = Object.entries(obj).filter(([k]) => !k.startsWith("//"));
    box.innerHTML = `<div class="objmap">${entries.map(([k, entry]) => `
      <details data-entry="${esc(k)}"><summary>${esc(k)}
        ${typeof entry === "object" && entry && "supported" in entry ? (entry.supported ? "" : ' <span class="badge">not supported</span>') : ""}</summary>
        <div class="fields">${(f.item || []).map((sub) => subField(k, sub, entry ? entry[sub.key] : null)).join("")}</div>
        ${f.fixed_keys ? "" : `<button class="btn sm danger" data-remove>Remove ${esc(k)}</button>`}
      </details>`).join("")}
      ${f.fixed_keys ? "" : `<div class="toolbar"><input placeholder="new entry name" data-newname><button class="btn sm" data-addentry>+ Add</button></div>`}
    </div>`;
    box.querySelectorAll("[data-sub]").forEach((input) => {
      const evt = input.type === "checkbox" || input.tagName === "SELECT" ? "change" : "input";
      input.addEventListener(evt, () => {
        const [entryKey, subKey] = JSON.parse(input.dataset.sub);
        const sub = f.item.find((s) => s.key === subKey);
        let val;
        if (sub.type === "bool") val = input.checked;
        else if (sub.type === "list") val = input.value.split("\n").map((s) => s.trim()).filter(Boolean);
        else val = input.value;
        const o = clone(current[f.key]) || {};
        o[entryKey] = { ...(o[entryKey] || {}), [subKey]: val };
        set(f, o);
      });
    });
    box.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", (e) => {
      e.preventDefault();
      const k = b.closest("details").dataset.entry;
      const o = clone(current[f.key]) || {}; delete o[k];
      current[f.key] = o; renderObjmap(f, box); updateState(f); changedHook();
    }));
    const add = box.querySelector("[data-addentry]");
    if (add) add.addEventListener("click", (e) => {
      e.preventDefault();
      const name = box.querySelector("[data-newname]").value.trim();
      if (!name || name.startsWith("//")) return;
      const o = clone(current[f.key]) || {};
      if (!(name in o)) o[name] = Object.fromEntries((f.item || []).map((s) => [s.key, s.type === "list" ? [] : s.type === "bool" ? false : ""]));
      current[f.key] = o; renderObjmap(f, box); updateState(f); changedHook();
      const d = box.querySelector(`details[data-entry="${CSS.escape(name)}"]`); if (d) d.open = true;
    });
  }

  function subField(entryKey, sub, value) {
    const data = esc(JSON.stringify([entryKey, sub.key]));
    let ctl;
    if (sub.type === "bool") ctl = `<label class="switch"><input type="checkbox" data-sub="${data}" ${value ? "checked" : ""}><span></span></label>`;
    else if (sub.type === "list") ctl = `<textarea rows="3" data-sub="${data}" placeholder="One per line">${esc((value || []).join("\n"))}</textarea>`;
    else if (sub.type === "enum") ctl = `<select data-sub="${data}">${(sub.choices || []).map((c) => `<option ${c === value ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
    else ctl = `<input data-sub="${data}" value="${esc(value ?? "")}">`;
    return `<div class="field ${sub.type === "list" || sub.key === "example" ? "wide" : ""}"><div class="lab">${esc(sub.label || sub.key)}</div>${ctl}</div>`;
  }

  // changed from default: a value is set and is not the default (the agent screens' own "overridden" counts too)
  const isChanged = (f) => {
    const m = meta[f.key];
    const v = current[f.key];
    if (m && "overridden" in m) return v != null && (!!m.overridden || !same(v, initial[f.key]));
    if (v == null) return false;
    const def = defaultOf(f);
    return !same(v, def == null ? null : def) && !(def == null && (v === "" || (Array.isArray(v) && !v.length)));
  };
  const only = root.querySelector("[data-onlychanged]");
  function refreshGroups(applyFilter = false) {
    if (!many) return;
    const filtering = only.checked;
    let total = 0;
    groups.forEach((g) => {
      const gbox = root.querySelector(`[data-group="${CSS.escape(g.name)}"]`);
      const n = g.fields.filter(isChanged).length;
      total += n;
      const badge = gbox.querySelector("[data-gcount]");
      badge.hidden = !n; badge.textContent = `${n} changed`;
      if (applyFilter) {
        g.fields.forEach((f) => { el(f).hidden = filtering && !isChanged(f); });
        gbox.hidden = filtering && !n;
        if (filtering && n) { gbox.open = true; remembered.add(g.name); }
      }
    });
    root.querySelector("[data-changedcount]").textContent = total;
  }
  if (many) {
    root.querySelectorAll("details.form-group").forEach((d) => d.addEventListener("toggle", () => {
      if (d.open) remembered.add(d.dataset.group); else remembered.delete(d.dataset.group);
    }));
    root.querySelectorAll("[data-jump]").forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      if (only.checked) { only.checked = false; refreshGroups(true); }      // a group hidden by the filter comes back
      const d = root.querySelector(`details[data-group="${CSS.escape(a.dataset.jump)}"]`);
      d.open = true; d.scrollIntoView({ block: "start", behavior: "smooth" });
    }));
    const all = (open) => root.querySelectorAll("details.form-group").forEach((d) => { d.open = open; });
    root.querySelector("[data-expandall]").addEventListener("click", (e) => { e.preventDefault(); all(true); });
    root.querySelector("[data-collapseall]").addEventListener("click", (e) => { e.preventDefault(); all(false); });
    only.addEventListener("change", () => refreshGroups(true));
    refreshGroups();
  }

  const api = {
    changes() {
      const out = {};
      fields.forEach((f) => { if (!f.readonly && !same(current[f.key], initial[f.key])) out[f.key] = current[f.key]; });
      return out;
    },
    hasChanges() { return Object.keys(api.changes()).length > 0; },
    showErrors(errors) {
      root.querySelectorAll(".field").forEach((b) => { b.classList.remove("invalid"); const e = b.querySelector(":scope > .err"); if (e) e.hidden = true; });
      Object.entries(errors || {}).forEach(([key, msg]) => {
        const base = key.split(".").reduce((acc, part, i, arr) => acc || fields.find((f) => f.key === arr.slice(0, arr.length - i).join(".")), null);
        const f = fields.find((x) => x.key === key) || base;
        if (!f) return;
        const b = el(f); b.classList.add("invalid");
        b.hidden = false;
        const gd = b.closest("details.form-group");           // a refused value is never inside a closed or filtered-out group
        if (gd) { gd.hidden = false; gd.open = true; }
        const e = b.querySelector(":scope > .err"); e.textContent = msg; e.hidden = false;
        b.scrollIntoView({ block: "center", behavior: "smooth" });
      });
    },
    reset() { fields.forEach((f) => { current[f.key] = clone(initial[f.key]); renderControl(f); }); changedHook(); },
  };
  return api;
}

// A Save / Discard bar bound to a form; save(changes) must return a promise.
export function formActions(root, form, save, { label = "Save" } = {}) {
  root.innerHTML = `<button class="btn primary" data-save disabled>${esc(label)}</button>
    <button class="btn" data-discard disabled>Discard changes</button><span class="muted small" data-state></span>`;
  const btnSave = root.querySelector("[data-save]");
  const btnDiscard = root.querySelector("[data-discard]");
  const state = root.querySelector("[data-state]");
  const refresh = (dirty) => { btnSave.disabled = !dirty; btnDiscard.disabled = !dirty; state.textContent = dirty ? `${Object.keys(form.changes()).length} unsaved change(s)` : ""; };
  btnDiscard.addEventListener("click", () => form.reset());
  btnSave.addEventListener("click", async () => {
    btnSave.disabled = true; state.textContent = "Saving…";
    try { await save(form.changes()); } finally { refresh(form.hasChanges()); }
  });
  return refresh;
}
