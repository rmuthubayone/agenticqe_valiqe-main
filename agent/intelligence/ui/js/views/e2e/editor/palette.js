// Scenario editor: The palette and the picker of tests and keywords to add.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { esc, can, $, $$ } from "../../../ui.js";
import { fileName, fwBadge, lineRow, shortName } from "../shared.js";

export function installPalette(E) {
  const { page, name, st } = E;
  const addItem = (...a) => E.addItem(...a);

  function matches(filter) {
    const words = (filter.q || "").toLowerCase().split(/\s+/).filter(Boolean);
    return E.lib.items.filter((k) => !k.hidden && (!filter.fw || k.framework === filter.fw) && (!filter.fws || filter.fws.has(k.framework))
      && (!filter.kind || k.type === filter.kind)
      && (!words.length || words.every((w) => `${k.name} ${k.doc} ${k.file} ${k.reads.join(" ")} ${k.writes.join(" ")} ${k.args.map((a) => a.name).join(" ")} ${(k.components || []).map((c) => c.text).join(" ")}`.toLowerCase().includes(w))));
  }

  const drag = (el) => el.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/plain", JSON.stringify({ kid: el.dataset.kid })); e.dataTransfer.effectAllowed = "copy"; });
  // a test's box: its name and documentation (what it uses and produces is the Values between steps tab's)
  const docLine = (k) => (k.doc ? `<div class="small muted clamp2" title="${esc(k.doc)}">${esc(k.doc)}</div>` : "");

  function renderPicker() {
    const box = $("[data-pick]", page);
    $("[data-pickhelp]", page).innerHTML = "+ adds the whole test, after the selected step. Open Lines to untick lines the test should leave out.";
    const found = matches({ ...st.pick, kind: "Test" });
    const files = new Map();
    for (const k of found.slice(0, 600)) {
      const key = `${k.framework}|${k.file}`;
      if (!files.has(key)) files.set(key, { fw: k.framework, file: k.file, kws: [] });
      files.get(key).kws.push(k);
    }
    box.innerHTML = [...files.values()].map((f) => `<details class="pickfile" ${st.pick.q || files.size <= 4 ? "open" : ""}><summary>${fwBadge(f.fw)} <b>${esc(fileName(f.file))}</b> <span class="small muted">${f.kws.length} test${f.kws.length === 1 ? "" : "s"} · ${esc(f.file)}</span></summary>
      ${f.kws.map((k) => `<div class="pickrow" draggable="true" data-kid="${esc(k.id)}"><button class="btn sm" data-add="${esc(k.id)}" title="Add the test (without the unticked lines)" aria-label="Add ${esc(shortName(k))}">+</button>
        <div class="grow">${esc(shortName(k))}${docLine(k)}
        ${k.components && k.components.length ? linesPicker(k) : ""}</div></div>`).join("")}</details>`).join("")
      || '<div class="empty">No test matches.</div>';
    $$("[data-add]", box).forEach((b) => b.addEventListener("click", () => addItem(b.dataset.add, undefined, dropped(b.dataset.add))));
    $$(".pickrow", box).forEach(drag);
    $$("[data-keep]", box).forEach((c) => c.addEventListener("change", () => {
      const kid = c.closest("[data-lines]").dataset.lines;
      const set = st.keep[kid] || (st.keep[kid] = new Set());
      c.checked ? set.delete(+c.dataset.keep) : set.add(+c.dataset.keep);
      updateLines(c.closest("[data-lines]"));
    }));
    $$("[data-addtest]", box).forEach((b) => b.addEventListener("click", () => addItem(b.dataset.addtest, undefined, dropped(b.dataset.addtest))));
  }

  const dropped = (kid) => st.keep[kid] || new Set();

  // a test's lines in the picker: ticked lines are kept; the test can be added without the others
  function linesPicker(k) {
    const off = dropped(k.id);
    return `<details class="lines" data-lines="${esc(k.id)}" ${off.size ? "open" : ""}><summary class="small">Lines (${k.components.length})<span data-linecount>${off.size ? `: ${off.size} left out` : ""}</span></summary>
      <ol class="complist">${k.components.map((c) => lineRow(c, !off.has(c.no), `data-keep="${c.no}"`)).join("")}</ol>
      <div class="toolbar"><button class="btn sm" data-addtest="${esc(k.id)}">Add the test without the unticked lines</button></div></details>`;
  }

  function updateLines(box) {
    const n = dropped(box.dataset.lines).size;
    $("[data-linecount]", box).textContent = n ? `: ${n} left out` : "";
  }

  function renderPalette() {
    const box = $("[data-palette]", page);
    // the steps with no framework come from the registry (kinds.js): drawn in a box of their own above the tests
    const waitCard = '<div class="palgroup" data-kindpalette></div>';
    const bindWait = () => E.renderKindPalette($("[data-kindpalette]", box));
    if (!st.guided.size) { box.innerHTML = waitCard + '<div class="empty">Choose a framework in step 1.</div>'; bindWait(); return; }
    const found = matches({ fws: st.guided, q: st.pick.gq, kind: "Test" });
    const byFw = new Map();
    for (const k of found.slice(0, 400)) { if (!byFw.has(k.framework)) byFw.set(k.framework, []); byFw.get(k.framework).push(k); }
    const cards = (kws) => kws.map((k) => `<div class="palcard" draggable="true" data-kid="${esc(k.id)}" tabindex="0" role="button" aria-label="Add ${esc(shortName(k))}">
        <div class="pname">${esc(shortName(k))}</div>${docLine(k)}</div>`).join("");
    box.innerHTML = waitCard + [...byFw.entries()].map(([fw, kws]) => `<div class="palgroup"><div class="palhead">${fwBadge(fw)}</div>
        <div class="palkind">Tests <span class="muted">(whole tests; untick lines in the scenario to leave them out)</span></div><div class="palcards">${cards(kws)}</div></div>`).join("")
      || '<div class="empty">No test matches.</div>';
    bindWait();
    $$(".palcard", box).forEach((c) => {
      drag(c);
      c.addEventListener("click", () => addItem(c.dataset.kid));
      c.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); addItem(c.dataset.kid); } });
    });
  }

  Object.assign(E, { matches, renderPicker, linesPicker, updateLines, renderPalette, drag, docLine, dropped });
}
