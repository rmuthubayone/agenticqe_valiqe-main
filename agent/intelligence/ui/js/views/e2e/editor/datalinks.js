// Scenario editor: What a need's step can take: sources, links and applying a value.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, toast, confirmDialog, errorText, $ } from "../../../ui.js";
import { API, KIND_LABEL, SEP, columnLabel, enc, fromText, isSecretColumn, links, testParts } from "../shared.js";

export function installDatalinks(E) {
  const { name, st } = E;
  const groups = (...a) => E.groups(...a);
  const changed = (...a) => E.changed(...a);
  const renderHeader = (...a) => E.renderHeader(...a);
  const scheduleFlow = (...a) => E.scheduleFlow(...a);
  const setNeed = (...a) => E.setNeed(...a);
  const stepLabel = (...a) => E.stepLabel(...a);

  // the steps above a need's step, and what each has: what it gives, then its own data columns
  const stepsAbove = (d, n) => d.steps.filter((s) => s.No < n["Step No"]);
  function columnsOf(d, s) {
    const gives = (s.Produces || "").split(", ").filter(Boolean);
    const own = d.needs.filter((x) => x["Step No"] === s.No && x.Kind === "data").map((x) => x.Item);
    return { gives, own: [...new Set(own)].filter((c) => !gives.includes(c)) };
  }
  // {{step.Column}} of a step above: [step id, column], else null
  function linkOf(d, n) {
    const m = /^\{\{\s*([^.}]+?)\.([^}]+?)\s*\}\}$/.exec(String(n.Now || ""));
    return m && stepsAbove(d, n).some((s) => s["Step ID"] === m[1]) ? [m[1], m[2]] : null;
  }
  // a link written on the step that is not a value of a step above ({{scenario.X}}, {{run.number}}...): kept, shown
  const linkedOther = (d, n) => !linkOf(d, n) && /\{\{/.test(String(n.Now || ""));
  // the value shown under Value: what the step gets now, but a link, a value a step gives during the run or a hidden one
  const shownValue = (n) => (/\{\{|^<.*>$|^\*+$/.test(String(n.Now || "")) ? "" : String(n.Now || ""));
  // a value that reaches the step by itself (an earlier step produces it under its name, a same field, the
  // framework's settings): the list opens on "As now", not on an empty "A value I type"
  const comesByItself = (d, n) => !linkOf(d, n) && !linkedOther(d, n) && n.Level !== "MISSING" && !shownValue(n)
    && !st.typed.has(needKey(n)) && !!n.From;

  const needKey = (n) => `${n["Step ID"]}|${n.Kind}|${n.Item}|${n.Arg || ""}`;

  // a value typed under Value: into the scenario's data sheet (a data column; its link on the step goes) or the
  // step (an argument, a variable). quiet: Save tells the result
  async function applyValue(n, value, quiet) {
    st.typed.delete(needKey(n));
    if (n.Kind !== "data") { setNeed(n, value); return; }
    const url = `${API}/scenarios/${enc(name)}/testdata/set`;
    let r;
    try {
      r = await api(url, { method: "POST", body: { column: n.Item, value } });
    } catch (e) {
      // the data rows hold different values in this column (one run per row): ask before making them all one
      if (e.status !== 409) throw e;
      const changing = e.detail?.changing ?? "several";
      const ok = await confirmDialog(`The ${e.detail?.rows ?? ""} data rows hold different values in ${n.Item}. ` +
        `Setting it changes ${changing} of them to "${value || "(empty)"}".`, `Change ${changing} row(s)`, { danger: true });
      if (!ok) { toast(`${n.Item}: not changed`); return; }
      r = await api(url, { method: "POST", body: { column: n.Item, value, all_rows: true } });
    }
    if (!quiet) toast(`${n.Item} = ${value || "(empty)"}: saved in ${r.file} (${r.rows} row(s))`, "ok");
    const it = st.items[n.Row];
    if (it && it.data && n.Item in it.data) setNeed(n, "");          // its link goes: the sheet's value is used
    else { st.flow = null; renderHeader(); if (!quiet) scheduleFlow(); }
  }

  // what a step uses, one row: where it comes from is ONE list - a value typed here, or a value an earlier step
  // produces (each step a group: what it produces, then its own data) - and the value typed, when it is typed
  function takeRow(n, idx, d) {
    const link = linkOf(d, n), other = linkedOther(d, n);
    const secret = isSecretColumn(n.Item);
    const where = n.Kind === "data" ? "saved in the scenario's test data: every step that uses it gets it"
      : n.Kind === "argument" ? "the step's input" : "the test's setting";
    const typedNow = st.typed.has(needKey(n)) ? st.typed.get(needKey(n)).value : shownValue(n);
    const auto = comesByItself(d, n);
    return `<tr class="${esc(n.Level || "")}" data-take="${idx}">
      <td><span title="${esc(n.Item)}">${esc(columnLabel(n.Item))}</span>${n.Level === "MISSING" ? ' <span class="badge bad">not set yet</span>' : ""}
        <div class="small muted">${esc(KIND_LABEL[n.Kind] || n.Kind)} · now: ${esc(fromText(d, n.From))}</div></td>
      <td><div class="val">
        <select data-source aria-label="Where ${esc(n.Item)} comes from">${sourceOptions(d, n, link)}</select>
        <span data-valuebox ${link || other || auto ? "hidden" : ""}><input data-v type="${secret ? "password" : "text"}" value="${esc(typedNow)}" placeholder="the value" aria-label="${esc(n.Item)} value" size="18">
          <button data-perm="asb.testdata" class="btn sm primary" data-set title="${esc(where)}">Set</button></span></div>
        ${n.Suggested && !n.Now ? `<div class="suggest">Suggested: ${esc(refLabel(d, n.Suggested))} <button class="btn xs" data-use>Use it</button></div>` : ""}
        ${n.Now && /\{\{/.test(String(n.Now)) ? `<details class="adv"><summary class="small">Advanced</summary><div class="small muted">Written in the scenario as <span class="mono">${esc(n.Now)}</span> (${esc(n.Kind)}).</div></details>` : ""}</td></tr>`;
  }

  // {{sap1.Delivery Number}} -> "Step 2: Delivery Number"; {{scenario.X}} -> "test data: X"
  function refLabel(d, text) {
    const secret = /^\{\{\s*secret:\s*(.+?)\s*\}\}$/.exec(text);
    if (secret) return `secret: ${secret[1]}`;
    const m = /^\{\{\s*([^.}]+?)\.([^}]+?)\s*\}\}$/.exec(text);
    if (!m) return text;
    if (m[1] === "scenario") return `test data: ${m[2]}`;
    if (m[1] === "run") return `the run's number${m[2].includes(":") ? ` (last ${m[2].split(":")[1]} digits)` : ""}`;
    return `${stepLabel(d, m[1])}: ${m[2]}`;
  }

  // a text with links in it, each link in words: "{{alpha1.Order Number}}-2" -> "Step 1: Order Number-2"
  const refText = (d, text) => String(text || "").replace(/\{\{[^}]*\}\}/g, (m) => refLabel(d, m));

  // a step's name in a list: Step 2 · Ship (Beta)
  const stepName = (s) => `Step ${s.No} · ${s.What.split(" -> ").map((w) => (w.includes(SEP) ? testParts(w)[0] : w)).join(" → ")} (${s.Framework})`;

  // the one list of where a value comes from: a value typed here, then per step above what it produces and its data
  function sourceOptions(d, n, link) {
    const opt = (value, label, on) => `<option value="${esc(value)}" ${on ? "selected" : ""}>${esc(label)}</option>`;
    let found = !link;
    const groups = stepsAbove(d, n).map((s) => {
      const { gives, own } = columnsOf(d, s);
      const id = s["Step ID"];
      const item = (c, note) => {
        const on = !!link && link[0] === id && link[1] === c;
        if (on) found = true;
        return opt(`{{${id}.${c}}}`, `${columnLabel(c)}${note}`, on);
      };
      const items = [...gives.map((c) => item(c, "")), ...own.map((c) => item(c, " (its data)"))];
      return items.length ? `<optgroup label="${esc(stepName(s))}">${items.join("")}</optgroup>` : "";
    }).join("");
    const other = linkedOther(d, n);
    const now = (link && !found) || other ? `<optgroup label="Linked now">${opt(n.Now, refLabel(d, n.Now), true)}</optgroup>` : "";
    const first = comesByItself(d, n)
      ? opt("", `As now: ${fromText(d, n.From)}`, true) + opt("__type", "A value I type", false)
      : opt("", "A value I type", !link && !other);
    return first + (groups ? `<optgroup label="── A value from an earlier step ──"></optgroup>${groups}` : "") + now;
  }

  function bindTake(row, n, d) {
    const valueBox = $("[data-valuebox]", row), source = $("[data-source]", row), v = $("[data-v]", row);
    // a value typed (Set saves it), or a value of an earlier step (linked at once); "As now": nothing to change
    const auto = comesByItself(d, n);
    source.addEventListener("change", () => {
      const typing = source.value === "__type" || (!source.value && !auto);
      valueBox.hidden = !typing;
      if (typing) { v.focus(); return; }
      if (source.value) setNeed(n, source.value);
    });
    const setValue = async () => {
      try { await applyValue(n, v.value); } catch (e) { toast(errorText(e), "bad"); }
    };
    const original = v.value;
    v.addEventListener("input", () => {                // typed, not set: Save is on, and Save sets it
      if (v.value === original) st.typed.delete(needKey(n)); else st.typed.set(needKey(n), { need: n, value: v.value });
      renderHeader();
    });
    $("[data-set]", row).addEventListener("click", setValue);
    v.addEventListener("keydown", (e) => { if (e.key === "Enter") setValue(); });
    const use = $("[data-use]", row);
    if (use) use.addEventListener("click", () => setNeed(n, n.Suggested));
  }

  // ---- the data links of another scenario with the same steps (in the same order), copied here

  Object.assign(E, { columnsOf, linkOf, applyValue, takeRow, refLabel, sourceOptions, bindTake, stepsAbove, linkedOther, shownValue, comesByItself, needKey, refText, stepName });
}
