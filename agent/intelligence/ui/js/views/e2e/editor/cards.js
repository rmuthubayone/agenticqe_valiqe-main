// Scenario editor: The steps as a list and as cards (both modes).
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { esc, toast, $, $$ } from "../../../ui.js";
import { API, FLOW, SEP, fileName, flowWords, fwBadge, kindBadge, lineRow, rulesWords, shortName, testParts, uid } from "../shared.js";

export function installCards(E) {
  const { page, name, st, libOf } = E;
  const nextId = (...a) => E.nextId(...a);
  const normalizeIds = (...a) => E.normalizeIds(...a);
  const groups = (...a) => E.groups(...a);
  const changed = (...a) => E.changed(...a);
  const addItem = (...a) => E.addItem(...a);
  const move = (...a) => E.move(...a);
  const startRun = (...a) => E.startRun(...a);
  const drag = (...a) => E.drag(...a);
  const docLine = (...a) => E.docLine(...a);

  // ---------------- steps (both modes) ----------------

  function itemRow(it, i, first, stepNo) {
    const k = libOf(it);
    const prev = st.items[i - 1];
    const canJoin = it.type === "Keyword" && prev && prev.type === "Keyword" && prev.framework === it.framework;
    const joined = !first;
    const args = k ? k.args : it.args.map((_, n) => ({ name: `arg ${n + 1}`, default: null }));
    // not in the list: a file of "ignore" in frameworks.json, or a library keyword; Values between steps says when it is really missing
    // a row is chosen with the keyboard too (Enter or Space): "+" adds after the chosen row
    const pick = ` tabindex="0"${it.uid === st.selected ? ' aria-current="true"' : ""} title="Enter: + adds after this step"`;
    // a step the person's persona does by hand (the project's setting): the run pauses there for their Continue
    const hand = first && E.sc.by_hand && E.sc.by_hand.steps.includes(it.id) ? E.sc.by_hand : null;
    return `<div class="scstep ${it.uid === st.selected ? "sel" : ""} ${joined ? "joined" : ""} ${it.disabled ? "off" : ""} ${hand ? "byhand" : ""}" draggable="true" data-i="${i}" data-uid="${esc(it.uid)}"${pick}>
      <span class="grip" aria-hidden="true">⋮⋮</span><span class="no">${first ? stepNo : "↳"}</span>
      <div class="what">${kindBadge(it.type)} <b>${esc(shortName(it))}</b>${it.type === "Test" ? ` <span class="small muted">${esc(testParts(it.name)[1])}</span>` : ""}
        ${it.from ? `<div class="small muted">a line of the test ${esc(fileName(it.from))}: runs with that suite's imports, variables and keywords</div>` : ""}
        ${first && it.rules ? `<div class="small muted" data-rules>${esc(rulesWords(it.rules))}</div>` : ""}
        ${first && flowWords(st.blocks, it.id) ? `<div class="small muted" data-flow>${esc(flowWords(st.blocks, it.id))}</div>` : ""}
        ${hand ? `<div class="small handnote">✋ <b>You do this step by hand</b>${hand.persona ? ` (${esc(hand.persona)})` : ""}: the run pauses here until you press Continue on the run's page.</div>` : ""}
        ${it.disabled && first ? '<div class="small offnote">Left out of the runs: not run. What it produces comes from the last run that passed it.</div>' : ""}
        ${k ? docLine(k) : it.from || E.kindOf(it) ? "" : `<div class="small muted">Not in the list of tests (left out of the list, or a library keyword): ${FLOW} checks it.</div>`}
        ${it.type === "Test" && k && k.components && k.components.length && !it.name.endsWith(`${SEP}*`) ? stepLines(it, k, i) : ""}
        ${first && it.uid === st.selected ? E.kindPanel(it) : ""}
        ${canJoin ? `<label class="small"><input type="checkbox" data-join="${i}" ${joined ? "checked" : ""}> with the step above (one test, one login)</label>` : ""}
        ${st.mode === "list" && args.length ? `<details class="fixed" ${it.args.some((a) => a) ? "open" : ""}><summary class="small">Inputs${it.args.filter((a) => a).length ? ` (${it.args.filter((a) => a).length})` : ""}</summary>
          ${args.map((a, n) => `<label class="small argrow">${esc(a.name)}<input data-arg="${i}" data-n="${n}" value="${esc(it.args[n] || "")}" placeholder="${a.default !== null && a.default !== undefined ? `default ${esc(a.default)}` : "a value"}"></label>`).join("")}
          <div class="small muted">To use a value an earlier step produces, choose it on ${FLOW}.</div>
          <details class="adv"><summary class="small">Advanced</summary><div class="small muted">An input is written as the step's framework writes it, in its own syntax;
            <span class="mono">{{step.Column}}</span> takes the value Column of the step with that id.</div></details></details>` : ""}</div>
      ${fwBadge(it.framework)}
      <span class="acts">${first ? `<button class="btn sm" data-off="${i}" title="${it.disabled ? "Run this step again" : "Leave this step out of the runs (kept in the scenario)"}">${it.disabled ? "Include again" : "Leave out"}</button>
        <button data-perm="asb.run" class="btn sm" data-from="${esc(it.id)}" ${it.disabled ? "disabled" : ""} title="Run from this step: the steps above are not run; what they give comes from the last run that passed them">▶ From here</button>
        <button data-perm="asb.run" class="btn sm" data-untilhere="${esc(it.id)}" ${it.disabled ? "disabled" : ""} title="Run up to this step: the run ends after it; the steps below are not run">⏹ Until here</button>` : ""}
        <button class="btn sm" data-up="${i}" ${i === 0 ? "disabled" : ""} aria-label="Move up">↑</button><button class="btn sm" data-down="${i}" ${i === st.items.length - 1 ? "disabled" : ""} aria-label="Move down">↓</button>
        <button class="btn sm" data-rm="${i}" aria-label="Remove">✕</button></span></div>`;
  }

  // a test step's lines: untick to leave a line out of the run
  function stepLines(it, k, i) {
    const off = new Set((it.skip || []).map((s) => s.no));
    return `<details class="lines" data-open="${esc(it.uid)}" ${off.size || st.open.has(it.uid) ? "open" : ""}><summary class="small">Lines: ${k.components.length - off.size} of ${k.components.length} run${off.size ? `, <b>${off.size} left out</b>` : ""}</summary>
      <ol class="complist">${k.components.map((c) => lineRow(c, !off.has(c.no), `data-skipline="${i}" data-no="${c.no}"`)).join("")}</ol></details>`;
  }

  function renderSteps() {
    const box = $("[data-steps]", page);
    if (!box) return;
    const html = groups().map((g, n) => {
      const rows = g.items.map(([it, i], j) => itemRow(it, i, j === 0, n + 1)).join("");
      return g.items.length > 1 ? `<div class="scgroup"><div class="ghead"><b>Step ${n + 1}</b> ${g.items.length} keywords in one test (one login)</div>${rows}</div>` : rows;
    }).join("");
    box.innerHTML = `<div class="scsteps e2e" data-drop>${html || `<div class="empty dropzone">${st.mode === "guided" ? "Drag tests here, or click one." : "No steps yet. A test from the left is added here with + or by dragging it."}</div>`}</div>`;
    const list = $(".scsteps", box);
    $$(".scstep", box).forEach((el) => {
      el.addEventListener("click", (e) => { if (e.target.closest("button,a,input,details,select,textarea,label,[data-panel]")) return; st.selected = st.selected === el.dataset.uid ? null : el.dataset.uid; renderSteps(); });
      el.addEventListener("keydown", (e) => {
        if (e.target !== el || (e.key !== "Enter" && e.key !== " ")) return;
        e.preventDefault();
        st.selected = st.selected === el.dataset.uid ? null : el.dataset.uid;
        renderSteps();
        const again = $(`.scstep[data-uid="${CSS.escape(el.dataset.uid)}"]`, box);
        if (again) again.focus();
      });
      el.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/plain", JSON.stringify({ from: Number(el.dataset.i) })); e.dataTransfer.effectAllowed = "move"; });
    });
    E.bindPanels(box);
    if (E.renderBlocks) E.renderBlocks();
    $$("[data-arg]", box).forEach((inp) => inp.addEventListener("change", () => {
      const it = st.items[+inp.dataset.arg]; const args = [...it.args];
      while (args.length <= +inp.dataset.n) args.push("");
      args[+inp.dataset.n] = inp.value; it.args = args; changed();
    }));
    $$("[data-open]", box).forEach((d) => d.addEventListener("toggle", () => { d.open ? st.open.add(d.dataset.open) : st.open.delete(d.dataset.open); }));
    $$("[data-skipline]", box).forEach((c) => c.addEventListener("change", () => {
      const it = st.items[+c.dataset.skipline], k = libOf(it), no = +c.dataset.no;
      const rest = (it.skip || []).filter((s) => s.no !== no);
      const line = k.components.find((x) => x.no === no);
      it.skip = c.checked ? rest : [...rest, { no, keyword: line.text }].sort((a, b) => a.no - b.no);
      if (it.skip.length === k.components.length) { toast("A test needs at least one line, so its last line stays ticked", "bad"); it.skip = rest; }
      changed();
    }));
    $$("[data-join]", box).forEach((c) => c.addEventListener("change", () => {
      const i = +c.dataset.join; const it = st.items[i];
      it.id = c.checked ? st.items[i - 1].id : nextId(it.framework);
      if (!c.checked) for (let j = i + 1; j < st.items.length && st.items[j].id === st.items[i - 1].id; j++) st.items[j].id = it.id;
      normalizeIds(); changed();
    }));
    $$("[data-up]", box).forEach((b) => b.addEventListener("click", () => move(+b.dataset.up, +b.dataset.up - 1)));
    $$("[data-down]", box).forEach((b) => b.addEventListener("click", () => move(+b.dataset.down, +b.dataset.down + 1)));
    $$("[data-rm]", box).forEach((b) => b.addEventListener("click", () => { st.items.splice(+b.dataset.rm, 1); normalizeIds(); changed(); }));
    // a step left out of the runs ("disabled"): every row of it (one test, or keywords run as one)
    $$("[data-off]", box).forEach((b) => b.addEventListener("click", () => {
      const id = st.items[+b.dataset.off].id, off = !st.items[+b.dataset.off].disabled;
      st.items.forEach((it) => { if (it.id === id) it.disabled = off; });
      changed();
    }));
    $$("[data-from]", box).forEach((b) => b.addEventListener("click", () => startRun({ from: b.dataset.from })));
    $$("[data-untilhere]", box).forEach((b) => b.addEventListener("click", () => startRun({ until: b.dataset.untilhere })));
    const target = (e) => {
      const el = e.target.closest(".scstep");
      if (!el) return st.items.length;
      const r = el.getBoundingClientRect();
      return Number(el.dataset.i) + (e.clientY > r.top + r.height / 2 ? 1 : 0);
    };
    list.addEventListener("dragover", (e) => {
      e.preventDefault();
      $$(".scstep", list).forEach((x) => x.classList.remove("dropbefore", "dropafter"));
      const el = e.target.closest(".scstep");
      if (el) { const r = el.getBoundingClientRect(); el.classList.add(e.clientY > r.top + r.height / 2 ? "dropafter" : "dropbefore"); }
      list.classList.add("over");
    });
    list.addEventListener("dragleave", (e) => { if (!list.contains(e.relatedTarget)) { list.classList.remove("over"); $$(".scstep", list).forEach((x) => x.classList.remove("dropbefore", "dropafter")); } });
    list.addEventListener("drop", (e) => {
      e.preventDefault(); list.classList.remove("over");
      let data; try { data = JSON.parse(e.dataTransfer.getData("text/plain")); } catch (err) { return; }
      const at = target(e);
      if (data.kid) addItem(data.kid, at);
      else if (Number.isInteger(data.from)) move(data.from, data.from < at ? at - 1 : at);
    });
  }

  // a step's name and run rules in words, drawn again alone (its panel is being edited: the rest stays as typed)
  function refreshCard(it) {
    const el = $(`.scstep[data-uid="${CSS.escape(it.uid)}"]`, page);
    if (!el) { renderSteps(); return; }
    const b = $(".what > b", el);
    if (b) b.textContent = shortName(it);
    let line = $("[data-rules]", el);
    const words = it.rules ? rulesWords(it.rules) : "";
    if (!line && words) {
      line = document.createElement("div");
      line.className = "small muted";
      line.setAttribute("data-rules", "");
      const panel = $("[data-panel]", el);
      panel.parentNode.insertBefore(line, panel);
    }
    if (line) line.textContent = words;
  }

  Object.assign(E, { itemRow, stepLines, renderSteps, refreshCard });
}
