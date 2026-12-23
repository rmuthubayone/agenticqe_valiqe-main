// Scenario editor: the scenario's branches and loops (its "flow" blocks): add, change and remove them under the steps.
// A block is checked by the server when the scenario is saved (the same check as before: no rule lives here); the page
// keeps what it does not edit in a block (a field a newer version wrote) as it was.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions.

import { esc, $, $$ } from "../../../ui.js";
import { shortName } from "../shared.js";

const OWN = ["if", "then", "else", "while", "repeat", "max_rounds", "times"];     // the keys the page sets; any other stays
const kindOf = (b) => ("if" in b ? "if" : "while" in b ? "while" : "times" in b ? "times" : "if");
const simple = (c) => (c && typeof c === "object" && c.value !== undefined && !c.all && !c.any && !c.not ? c : null);

export function installBlocks(E) {
  const { page, st, H } = E;
  const clone = (v) => JSON.parse(JSON.stringify(v));
  st.blocks = clone(Array.isArray(E.sc.flow) ? E.sc.flow.filter((b) => b && typeof b === "object") : []);
  st.blocksEdited = false;

  const stepsOf = () => E.groups().map((g, n) => ({ id: g.id, label: `Step ${n + 1}: ${shortName(g.items[0][0])}` }));

  function condition(b, i, key) {
    const old = b[key], c = simple(old), ops = (E.kinds && E.kinds.operators) || [];
    if (old !== undefined && !c) return `<div class="small muted">Its condition is made of several (all / any / not): VALIQE keeps it as it is.</div>`;
    return `<div class="grid g2">
      <label class="field small">Value<input data-bf="${i}:value" value="${esc(c ? c.value : "")}" placeholder="{{step.Status}}"></label>
      <label class="field small">Is<select data-bf="${i}:is">${ops.map((o) => `<option ${(c ? c.is || "equals" : "equals") === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>
      <label class="field small">To<input data-bf="${i}:to" value="${esc(c && c.to !== undefined ? c.to : "")}"></label></div>`;
  }

  function picks(b, i, key, label, steps) {
    const on = new Set(Array.isArray(b[key]) ? b[key] : []);
    return `<fieldset class="small"><legend>${esc(label)}</legend>${steps.map((s) => `<label class="check small"><input type="checkbox" data-bf="${i}:${key}:${esc(s.id)}" data-key="${key}" value="${esc(s.id)}" ${on.has(s.id) ? "checked" : ""}> ${esc(s.label)}</label>`).join("") || '<span class="muted">No steps yet.</span>'}</fieldset>`;
  }

  function blockHtml(b, i, steps) {
    const kind = kindOf(b);
    return `<div class="card" data-block="${i}"><div class="grid g2">
      <label class="field small">Block ${i + 1} is<select data-bf="${i}:kind"><option value="if" ${kind === "if" ? "selected" : ""}>A branch: steps run only when a condition holds</option>
        <option value="while" ${kind === "while" ? "selected" : ""}>A loop: steps run again while a condition holds</option>
        <option value="times" ${kind === "times" ? "selected" : ""}>A loop: steps run a number of times</option></select></label>
      <div><button class="btn sm" data-block-drop="${i}" aria-label="Remove block ${i + 1}">Remove</button></div></div>
      ${kind === "times" ? "" : condition(b, i, kind)}
      ${kind === "if" ? picks(b, i, "then", "Steps that run when it holds", steps) + picks(b, i, "else", "Steps that run when it does not hold", steps)
        : picks(b, i, "repeat", "Steps repeated (one after the other)", steps)}
      ${kind === "if" ? "" : `<label class="field small">${kind === "times" ? "Times" : "At most (rounds)"}<input data-bf="${i}:rounds" type="number" min="1" max="100" value="${esc(kind === "times" ? b.times ?? "" : b.max_rounds ?? 10)}"></label>`}</div>`;
  }

  function read(i) {
    const box = $(`[data-block="${i}"]`, page), g = (n) => $(`[data-bf="${i}:${n}"]`, box);
    const old = st.blocks[i], kind = g("kind").value, same = kind === kindOf(old);
    const next = {};
    for (const [k, v] of Object.entries(old)) if (!OWN.includes(k)) next[k] = v;           // a newer version's fields stay
    const order = stepsOf().map((s) => s.id);
    const ids = (key) => $$(`[data-key="${key}"]:checked`, box).map((c) => c.value).sort((a, b) => order.indexOf(a) - order.indexOf(b));
    if (kind !== "times") {
      const none = (E.kinds.no_operand || []).includes(g("is") ? g("is").value : "");
      next[kind] = g("value") ? { value: g("value").value, is: g("is").value, ...(none ? {} : { to: g("to").value }) }
        : same ? old[kind] : { value: "", is: "equals", to: "" };
    }
    const carried = same ? null : (old.then || old.repeat || []);          // a change of kind keeps the steps chosen
    if (kind === "if") { next.then = carried || ids("then"); const other = same ? ids("else") : []; if (other.length || (same && "else" in old)) next.else = other; }
    else {
      next.repeat = carried || ids("repeat");
      const n = g("rounds") && g("rounds").value.trim() !== "" ? Number(g("rounds").value) : undefined;
      next[kind === "times" ? "times" : "max_rounds"] = n === undefined ? (kind === "times" ? 2 : 10) : n;
    }
    return next;
  }

  function renderBlocks() {
    const steps = $("[data-steps]", page);
    if (!steps || st.keepBlocks) return;          // a value typed in a block: the block stays as it is, so the focus does
    let box = $("[data-blocks]", page);
    if (!box) { box = document.createElement("div"); box.setAttribute("data-blocks", ""); steps.parentNode.insertBefore(box, steps.nextSibling); }
    const list = stepsOf();
    box.innerHTML = `<${H} style="margin-top:12px">Branches and loops</${H}>
      <p class="small muted">A branch runs some steps only when a condition holds; a loop runs steps again. They are checked when the scenario is saved.</p>
      ${st.blocks.map((b, i) => blockHtml(b, i, list)).join("") || '<div class="small muted">None.</div>'}
      <button class="btn sm" data-block-add ${list.length ? "" : "disabled"}>Add a branch or a loop</button>`;
    $("[data-block-add]", box).addEventListener("click", () => {
      st.blocks.push({ if: { value: "", is: "equals", to: "" }, then: list.length ? [list[0].id] : [] });
      edited(`${st.blocks.length - 1}:kind`);
    });
    $$("[data-block-drop]", box).forEach((b) => b.addEventListener("click", () => { st.blocks.splice(+b.dataset.blockDrop, 1); edited("add"); }));
    $$("[data-block]", box).forEach((el) => {
      const i = +el.dataset.block;
      $$("[data-bf]", el).forEach((f) => f.addEventListener("change", () => {
        st.blocks[i] = read(i);
        edited(f.getAttribute("data-bf"), f.getAttribute("data-bf").endsWith(":kind"));       // only a change of kind draws the block again
      }));
    });
  }

  // the steps are drawn again (the words under each step change), then the blocks, and the focus goes back to where it was
  function edited(focusKey, structural = true) {
    st.blocksEdited = true;
    st.keepBlocks = !structural;
    try { E.changed(); } finally { st.keepBlocks = false; }
    if (!structural) return;
    const f = $(`[data-bf="${CSS.escape(focusKey)}"]`, page) || $("[data-block-add]", page);
    if (f) f.focus();
  }

  Object.assign(E, { renderBlocks, blocksBody: () => (st.blocksEdited ? { flow: st.blocks } : {}) });
}
