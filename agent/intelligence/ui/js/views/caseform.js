// Test cases: the step form of the editor and the upload review - objective, pre-conditions, steps with their
// actions, expected results - and the suggestions offered while a step is typed.

import { api, esc, errorText, $, $$, forApp, scope } from "../ui.js";

const enc = encodeURIComponent;

// ---------------- step editor (editor and upload review) ----------------

// A test case form: objective, pre-conditions, steps with their actions, expected results.
// onChange(problems) after every check. Returns { value(), check() }.
export function caseForm(root, initial, { onChange } = {}) {
  const state = {
    objective: initial.objective || "", preconditions: initial.preconditions || "",
    steps: (initial.steps || []).map((s) => (typeof s === "string" ? s : s.text)),
    expected: [...(initial.expected_results || [])],
  };
  let actions = (initial.steps || []).map((s) => (typeof s === "string" ? null : s));
  let timer = null;
  let words = null;        // step suggestions (stepWords), once loaded
  let wordsNote = "";

  function render() {
    root.innerHTML = `
      <div class="field"><label>Objective</label><textarea data-f="objective" rows="2">${esc(state.objective)}</textarea></div>
      <div class="field"><label>Pre-conditions <span class="muted small">(optional)</span></label><textarea data-f="preconditions" rows="1" style="min-height:38px">${esc(state.preconditions)}</textarea></div>
      <h2>Steps</h2>
      <p class="muted small" data-words-note style="margin-top:-6px">${esc(wordsNote)}</p>
      <div data-steps>${state.steps.map((s, i) => stepRow(s, i)).join("")}</div>
      <button class="btn sm" data-add-step>+ Add step</button>
      <h2>Expected results</h2>
      <div data-expected>${state.expected.map((e, i) => `<div class="toolbar" style="margin-bottom:6px;flex-wrap:nowrap">
        <span class="muted small" style="width:22px">${i + 1}.</span>
        <input data-exp="${i}" value="${esc(e)}" style="flex:1">
        <button class="btn ghost sm" data-exp-del="${i}" title="Remove">✕</button></div>`).join("")}</div>
      <button class="btn sm" data-add-exp>+ Add expected result</button>
      <div data-problems style="margin-top:12px"></div>`;
    bind();
    paintActions();
  }

  function stepRow(text, i) {
    return `<div class="toolbar" style="margin-bottom:6px;flex-wrap:nowrap;align-items:flex-start" data-row="${i}">
      <span class="muted small" style="width:22px;padding-top:6px">${i + 1}.</span>
      <span data-act="${i}" style="width:96px;padding-top:4px"></span>
      <div class="step-box"><textarea data-step="${i}" rows="1" style="min-height:34px;width:100%" autocomplete="off">${esc(text)}</textarea>
        <div class="suggest" data-sug="${i}" hidden></div></div>
      <span style="white-space:nowrap">
        <button class="btn ghost sm" data-up="${i}" title="Move up" ${i === 0 ? "disabled" : ""}>↑</button>
        <button class="btn ghost sm" data-down="${i}" title="Move down" ${i === state.steps.length - 1 ? "disabled" : ""}>↓</button>
        <button class="btn ghost sm" data-ins="${i}" title="Insert a step below">+</button>
        <button class="btn ghost sm" data-del="${i}" title="Remove">✕</button></span></div>`;
  }

  function paintActions() {
    state.steps.forEach((_, i) => {
      const box = $(`[data-act="${i}"]`, root);
      if (!box) return;
      const a = actions[i];
      box.innerHTML = !a ? '<span class="muted small">…</span>'
        : a.action ? `<span class="badge file" title="${esc(a.action_type || "")}">${esc(a.action)}</span>`
          : '<span class="badge" style="color:var(--bad-text);border-color:var(--bad)">no action</span>';
    });
  }

  function bind() {
    $$("[data-f]", root).forEach((el) => el.addEventListener("input", () => { state[el.dataset.f] = el.value; schedule(); }));
    $$("[data-step]", root).forEach((el) => {
      el.addEventListener("input", () => { state.steps[+el.dataset.step] = el.value; actions[+el.dataset.step] = null; paintActions(); schedule(); });
      suggestions(el, $(`[data-sug="${el.dataset.step}"]`, root), () => words);
    });
    $$("[data-exp]", root).forEach((el) => el.addEventListener("input", () => { state.expected[+el.dataset.exp] = el.value; schedule(); }));
    const move = (i, j) => { [state.steps[i], state.steps[j]] = [state.steps[j], state.steps[i]]; [actions[i], actions[j]] = [actions[j], actions[i]]; render(); schedule(); };
    $$("[data-up]", root).forEach((b) => b.addEventListener("click", () => move(+b.dataset.up, +b.dataset.up - 1)));
    $$("[data-down]", root).forEach((b) => b.addEventListener("click", () => move(+b.dataset.down, +b.dataset.down + 1)));
    $$("[data-ins]", root).forEach((b) => b.addEventListener("click", () => { const i = +b.dataset.ins + 1; state.steps.splice(i, 0, ""); actions.splice(i, 0, null); render(); $(`[data-step="${i}"]`, root).focus(); }));
    $$("[data-del]", root).forEach((b) => b.addEventListener("click", () => { const i = +b.dataset.del; state.steps.splice(i, 1); actions.splice(i, 1); render(); schedule(); }));
    $("[data-add-step]", root).addEventListener("click", () => { state.steps.push(""); actions.push(null); render(); $(`[data-step="${state.steps.length - 1}"]`, root).focus(); });
    $$("[data-exp-del]", root).forEach((b) => b.addEventListener("click", () => { state.expected.splice(+b.dataset.expDel, 1); render(); schedule(); }));
    $("[data-add-exp]", root).addEventListener("click", () => { state.expected.push(""); render(); $(`[data-exp="${state.expected.length - 1}"]`, root).focus(); });
  }

  function value() {
    return { objective: state.objective, preconditions: state.preconditions,
      steps: state.steps.filter((s) => s.trim()), expected_results: state.expected.filter((e) => e.trim()) };
  }

  function schedule() { clearTimeout(timer); timer = setTimeout(check, 350); }

  async function check() {
    let res;
    try { res = await api("/api/testcases/check", { method: "POST", body: value() }); }
    catch (e) { $("[data-problems]", root).innerHTML = `<div class="note bad">${esc(errorText(e))}</div>`; return ["check failed"]; }
    // The check sees only non-empty steps: map its rows back onto the rows shown.
    let k = 0;
    actions = state.steps.map((s) => (s.trim() ? res.steps[k++] : { action: null }));
    paintActions();
    const warnings = res.warnings || [];
    $("[data-problems]", root).innerHTML = (res.problems.length
      ? `<div class="note bad"><b>Fix before saving</b><ul style="margin:6px 0 0">${res.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul></div>`
      : '<div class="note">Every step has an action.</div>') + (warnings.length
      ? `<div class="note warn"><b>Check before saving</b> (saving is not blocked)<ul style="margin:6px 0 0">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>
        <div class="small" style="margin-top:6px">The test case file keeps the value as written, and so does the built test's data file. A test that runs signed in can
        leave signing in to the identity the crawl signed in with: say "logged in" in the objective and leave the sign-in steps out.</div></div>` : "");
    if (onChange) onChange(res.problems);
    return res.problems;
  }

  // Suggestions while a step is typed: the action words, then the controls and pages of the latest crawl.
  stepWords().then((w) => {
    words = w;
    wordsNote = w.status === "ready" ? `Suggestions while you type: action words, and the ${w.controls.length.toLocaleString()} controls and ${w.pages.length.toLocaleString()} pages of the latest crawl.`
      : w.status === "building" ? "Suggestions while you type: action words. The controls of the latest crawl are being read for suggestions (a few minutes the first time); open the editor again later."
        : "Suggestions while you type: action words (this application has no crawl to suggest controls from).";
    const note = $("[data-words-note]", root);
    if (note) note.textContent = wordsNote;
  }).catch(() => {});

  render();
  check();
  return { value, check };
}

// ---------------- step suggestions ----------------

// The step words of the selected application (/api/testcases/words), asked again while they are being read.
const wordsCache = {};
function stepWords() {
  const key = scope.app || "";
  const hit = wordsCache[key];
  if (hit && (hit.data.status !== "building" || Date.now() - hit.at < 30000)) return Promise.resolve(hit.data);
  return api(forApp("/api/testcases/words")).then((data) => { wordsCache[key] = { data, at: Date.now() }; return data; });
}

// Roles of the controls an action takes (the action catalog's types); other actions take any control but a text field.
const TEXT_ROLES = ["textbox", "searchbox", "combobox", "spinbutton", "input", "textarea"];
const ROLES_FOR = {
  INPUT: TEXT_ROLES, CLEAR: TEXT_ROLES,
  SELECT: ["combobox", "listbox", "option", "radio", "select", "tab", "menuitem", "menuitemradio"],
  CHECK: ["checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"],
  UNCHECK: ["checkbox", "switch", "menuitemcheckbox"],
  UPLOAD: ["input", "button"],
};
const PAGE_ACTIONS = new Set(["OPEN", "VERIFY", "READ", "WAIT"]);
const FILLER = /^(on|the|in|into|to|at|a|an|from|that|for|of|with|and|is|are|should|be|button|link|field)$/i;
const MAX_SUGGESTIONS = 8;
const VALUE_MARK = /"[^"]*"?|“[^”]*”?|\|\|.*?(\|\||$)/g;

// The first action word of the text (the pipeline's rule: the earliest, then the longest), or null.
function firstAction(text, actions) {
  const searched = text.replace(VALUE_MARK, (m) => " ".repeat(m.length)).toLowerCase();
  let best = null;
  for (const a of actions) {
    const word = a.word.toLowerCase().split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
    const m = new RegExp(`(^|[^\\w])(${word})(s|es|d|ed|ing)?(?![\\w])`).exec(searched);
    if (!m) continue;
    const start = m.index + m[1].length;
    const end = start + m[2].length + (m[3] || "").length;
    if (!best || start < best.start || (start === best.start && end > best.end)) best = { type: a.type, start, end };
  }
  return best;
}

// What to suggest for the text before the caret: [{insert, from, label, role, where}] (from: where the typed part starts).
function suggestFor(before, w) {
  const typed = /[^\s"“|]+$/.exec(before);
  const action = firstAction(before, w.actions);
  if (!action) {
    // No action yet: the action words starting with the word being typed (at the start of the step).
    const word = /(^|\s)([A-Za-z][\w ]{0,14})$/.exec(before);
    if (!word || before.trim().split(/\s+/).length > 3) return [];
    const part = word[2].toLowerCase();
    return w.actions.filter((a) => a.word.toLowerCase().startsWith(part) && a.word.toLowerCase() !== part).slice(0, MAX_SUGGESTIONS)
      .map((a) => ({ insert: a.word + " ", from: before.length - word[2].length, label: a.word, role: a.type.toLowerCase(), where: "action" }));
  }
  if (!typed) return [];
  // The words typed after the action (up to 5, not a filler word first): the longest that names something wins.
  const tail = [...before.slice(action.end).matchAll(/\S+/g)].map((m) => ({ text: m[0], at: action.end + m.index }));
  const roles = ROLES_FOR[action.type];
  const pool = (action.type === "OPEN" ? [] : w.controls.filter((c) => (roles ? roles.includes(c.role) : !TEXT_ROLES.includes(c.role) || PAGE_ACTIONS.has(action.type))))
    .concat(PAGE_ACTIONS.has(action.type) ? w.pages.map((p) => ({ name: p.name, role: "page", pages: 1, page: p.type || "" })) : []);
  for (let k = Math.min(5, tail.length); k >= 1; k--) {
    const words = tail.slice(-k).map((x) => x.text);
    if (FILLER.test(words[0]) || words.some((x) => /["“|]/.test(x))) continue;
    const from = tail[tail.length - k].at;
    const query = before.slice(from).toLowerCase();
    if (query.length < 2) continue;
    const hits = pool.filter((c) => c.name.toLowerCase().includes(query) && c.name.toLowerCase() !== query);
    if (!hits.length) continue;
    hits.sort((a, b) => (b.name.toLowerCase().startsWith(query) - a.name.toLowerCase().startsWith(query)) || (b.pages - a.pages));
    return hits.slice(0, MAX_SUGGESTIONS).map((c) => ({ insert: c.name, from, label: c.name, role: c.role,
      where: c.role === "page" ? (c.page ? `page · ${c.page}` : "page") : c.pages > 1 ? `on ${c.pages.toLocaleString()} pages` : `on ${c.page}` }));
  }
  return [];
}

// Suggestions under one step box: ↑ ↓ to move, Enter or Tab to take one, Escape to close.
function suggestions(el, box, getWords) {
  let items = [];
  let on = 0;
  const close = () => { box.hidden = true; items = []; };
  const paint = () => {
    box.innerHTML = items.map((s, i) => `<div class="opt ${i === on ? "on" : ""}" data-i="${i}"><span>${esc(s.label)}</span>
      <span class="badge">${esc(s.role)}</span><span class="muted small">${esc(s.where)}</span></div>`).join("");
    box.hidden = !items.length;
    $$("[data-i]", box).forEach((o) => o.addEventListener("mousedown", (e) => { e.preventDefault(); take(+o.dataset.i); }));
  };
  const take = (i) => {
    const s = items[i];
    const caret = el.selectionStart;
    el.value = el.value.slice(0, s.from) + s.insert + el.value.slice(caret);
    const at = s.from + s.insert.length;
    el.setSelectionRange(at, at);
    close();
    el.dispatchEvent(new Event("input"));
    if (s.where === "action") update();
    else close();
  };
  const update = () => {
    const w = getWords();
    if (!w || el.selectionStart !== el.selectionEnd || !el.value.trim()) { close(); return; }
    items = suggestFor(el.value.slice(0, el.selectionStart), w);
    on = 0;
    paint();
  };
  el.addEventListener("input", (e) => { if (e.isTrusted) update(); });
  el.addEventListener("keydown", (e) => {
    if (box.hidden || !items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      on = (on + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
      paint();
    } else if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); take(on); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
  });
  el.addEventListener("blur", () => setTimeout(close, 120));
}
