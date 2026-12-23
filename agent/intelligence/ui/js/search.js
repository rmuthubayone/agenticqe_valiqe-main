// The header's search: one box over screens, applications, test cases and jobs. A combobox with a list of
// matches (ARIA 1.2): Up / Down choose, Enter opens, Esc closes; "/" or Ctrl+K from anywhere puts the focus in it.
// The caller says what can be found: items(query) gives { group, label, detail, href | run } entries.

import { esc, $ } from "./ui.js";

const MOST_A_GROUP = 6;

// Words of the query, each found somewhere in the label or detail ("build cart" finds "Cart build, Run 4").
export function matches(entry, query) {
  if (entry.exact) return true;          // the server already matched it (by name, address or type)
  const text = `${entry.label} ${entry.detail || ""}`.toLowerCase();
  return query.toLowerCase().split(/\s+/).filter(Boolean).every((w) => text.includes(w));
}

// Best first: a label that starts with the query, then one that has it, then the rest; at most a few a group.
export function rank(entries, query) {
  const q = query.trim().toLowerCase();
  const score = (e) => (e.label.toLowerCase().startsWith(q) ? 0 : e.label.toLowerCase().includes(q) ? 1 : 2);
  const groups = new Map();
  entries.filter((e) => matches(e, q)).map((e, i) => [score(e), i, e]).sort((a, b) => a[0] - b[0] || a[1] - b[1])
    .forEach(([, , e]) => {
      const list = groups.get(e.group) || [];
      if (list.length < MOST_A_GROUP) list.push(e);
      groups.set(e.group, list);
    });
  return [...groups.entries()];
}

export function initSearch({ box, items, groupOrder = [] }) {
  const input = $("input", box);
  const list = $("[role=listbox]", box);
  let shown = [];          // the options, in their order on screen
  let active = -1;
  let asked = 0;

  const open = (yes) => {
    list.hidden = !yes;
    input.setAttribute("aria-expanded", String(yes));
    if (!yes) { active = -1; input.removeAttribute("aria-activedescendant"); }
  };

  const choose = (i) => {
    active = i;
    list.querySelectorAll("[role=option]").forEach((o, k) => o.setAttribute("aria-selected", String(k === i)));
    const el = list.querySelector(`#gs-opt-${i}`);
    if (el) { input.setAttribute("aria-activedescendant", el.id); el.scrollIntoView({ block: "nearest" }); }
    else input.removeAttribute("aria-activedescendant");
  };

  const go = (entry) => {
    open(false);
    input.value = "";
    if (entry.run) entry.run();
    else if (entry.href) location.hash = entry.href.replace(/^#/, "");
  };

  async function draw() {
    const q = input.value.trim();
    if (!q) { open(false); return; }
    const mine = ++asked;
    const all = await items(q);
    if (mine !== asked) return;              // a newer keystroke asked since
    const groups = rank(all, q).sort((a, b) => {
      const ia = groupOrder.indexOf(a[0]), ib = groupOrder.indexOf(b[0]);
      return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    });
    shown = groups.flatMap(([, entries]) => entries);
    let n = -1;
    list.innerHTML = groups.length ? groups.map(([group, entries]) => `<li role="presentation" class="gs-group">${esc(group)}</li>`
      + entries.map((e) => { n += 1; return `<li role="option" id="gs-opt-${n}" data-i="${n}" aria-selected="false">
        <span class="gs-label">${esc(e.label)}</span>${e.detail ? `<span class="gs-detail">${esc(e.detail)}</span>` : ""}</li>`; }).join("")).join("")
      : `<li role="presentation" class="gs-none">Nothing found for “${esc(q)}”</li>`;
    open(true);
    choose(shown.length ? 0 : -1);
  }

  input.addEventListener("input", draw);
  input.addEventListener("focus", () => { if (input.value.trim()) draw(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (list.hidden) { draw(); e.preventDefault(); return; }
      if (!shown.length) return;
      e.preventDefault();
      choose((active + (e.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length);
    } else if (e.key === "Enter") {
      if (!list.hidden && shown[active]) { e.preventDefault(); go(shown[active]); }
    } else if (e.key === "Escape") {
      if (!list.hidden) { e.preventDefault(); open(false); }
      else if (input.value) { e.preventDefault(); input.value = ""; }
    }
  });
  // a click on an option opens it (mousedown: before the box loses the focus and closes the list)
  list.addEventListener("mousedown", (e) => {
    const o = e.target.closest("[role=option]");
    if (!o) return;
    e.preventDefault();
    go(shown[Number(o.dataset.i)]);
  });
  input.addEventListener("blur", () => setTimeout(() => { if (!box.contains(document.activeElement)) open(false); }, 0));

  // "/" (not while typing in a field) or Ctrl+K / Cmd+K: to the search box
  document.addEventListener("keydown", (e) => {
    const typing = e.target.closest && e.target.closest("input, textarea, select, [contenteditable=true]");
    const slash = e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey;
    const k = (e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k";
    if (!slash && !k) return;
    if (document.querySelector(".backdrop")) return;         // a dialog is open: the page behind is not reachable
    e.preventDefault();
    input.focus();
    input.select();
  });
  open(false);
}
