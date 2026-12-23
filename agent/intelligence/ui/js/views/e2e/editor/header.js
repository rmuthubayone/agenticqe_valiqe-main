// Scenario editor: The header (name, buttons), the check before a run and starting a run.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, ago, toast, confirmDialog, errorText, storage, can, $, $$ } from "../../../ui.js";
import { API, FLOW, MODE_KEY, askRunAnyway, chooseHandSteps, draftKey, enc, fwHidden, handNoteHtml, links, movesScenarios } from "../shared.js";
import { stopJob } from "../runs.js";

export function installHeader(E) {
  const { page, name, home, st } = E;
  const groups = (...a) => E.groups(...a);
  const changed = (...a) => E.changed(...a);
  const save = (...a) => E.save(...a);
  const showValidation = (...a) => E.showValidation(...a);
  const unsaved = (...a) => E.unsaved(...a);
  const renderTabs = (...a) => E.renderTabs(...a);
  const renderBody = (...a) => E.renderBody(...a);

  function renderHeader() {
    const head = $("[data-head]", page);
    if (!head.firstChild) {
      const manage = movesScenarios(E.sc.persona);
      head.innerHTML = `<div class="sceditor-head">
          <input class="scname" data-name maxlength="120" aria-label="Scenario name">
          <div class="seg" role="tablist" aria-label="Editor"><button data-mode="list" role="tab">List</button><button data-mode="guided" role="tab">Guided</button></div>
          <span class="small" data-state role="status" aria-live="polite"></span>
          <button data-perm="asb.scenario" class="btn primary" data-save>Save</button>
          <button data-perm="asb.run" class="btn" data-hrun title="Save, then run the scenario">▶ Run</button><button data-perm="asb.run" class="btn danger" data-hstop hidden>■ Stop</button>
          ${manage ? '<button data-perm="asb.manage" class="btn sm" data-copy>Copy</button><button data-perm="asb.manage" class="btn sm danger" data-del>Delete</button>' : ""}</div>
        <textarea class="scdesc" data-desc rows="2" placeholder="What the scenario covers" aria-label="Description"></textarea>
        ${fwHidden.size && st.items.some((i) => fwHidden.has(i.framework)) ? `<div class="note warn small">This scenario uses ${[...fwHidden].filter((f) => st.items.some((i) => i.framework === f)).map(esc).join(", ")}, hidden on Frameworks: its steps stay and run as before, but no new step can use it.</div>` : ""}
        ${(E.sc.missing_frameworks || []).length ? `<div class="note bad small" data-readonly="framework">Read-only: this scenario uses ${E.sc.missing_frameworks.map(esc).join(", ")}, which is no longer in the framework list. Its steps are kept as they are, so none is bound to another framework's keyword of the same name. Add the framework again to change the scenario.</div>` : ""}
        ${can("asb.scenario") ? "" : `<div class="note small" data-readonly>Read-only: your role does not change scenarios. You may look at it${can("asb.run") ? " and run it as saved" : ""}.</div>`}`;
      $("[data-name]", head).value = st.name;
      $("[data-desc]", head).value = st.description;
      $("[data-name]", head).addEventListener("input", (e) => { st.name = e.target.value; changed(); });
      $("[data-desc]", head).addEventListener("input", (e) => { st.description = e.target.value; changed(); });
      $$("[data-mode]", head).forEach((b) => b.addEventListener("click", () => { st.mode = b.dataset.mode; storage(MODE_KEY, st.mode); renderHeader(); renderBody(); }));
      $("[data-save]", head).addEventListener("click", () => save());
      $("[data-hrun]", head).addEventListener("click", () => startRun({}));
      $("[data-hstop]", head).addEventListener("click", () => stopJob(st.runJob));
      if (manage) $("[data-copy]", head).addEventListener("click", async () => {
        if (st.dirty && !(await confirmDialog("Copy the saved scenario? Your unsaved changes stay here.", "Copy"))) return;
        try { const c = await api(`${API}/scenarios/${enc(name)}/copy`, { method: "POST", body: {} }); location.hash = `${home}/${enc(c.name)}`; }
        catch (e) { toast(errorText(e), "bad"); }
      });
      if (manage) $("[data-del]", head).addEventListener("click", async () => {
        if (!(await confirmDialog(`Delete the scenario "${name}"? A copy is kept in Results\\Deleted Scenarios.`, "Delete", { danger: true }))) return;
        try { await api(`${API}/scenarios/${enc(name)}/delete`, { method: "POST", body: {} }); st.dirty = false; storage(draftKey(name), ""); location.hash = home; }
        catch (e) { toast(errorText(e), "bad"); }
      });
    }
    $$("[data-mode]", head).forEach((b) => { b.classList.toggle("on", b.dataset.mode === st.mode); b.setAttribute("aria-selected", b.dataset.mode === st.mode); });
    const fws = [...new Set(st.items.map((s) => s.framework))];
    const steps = groups().length;
    const pending = unsaved();
    $("[data-state]", head).innerHTML = `${steps} step${steps === 1 ? "" : "s"}${fws.length ? ` · ${fws.map(esc).join(", ")}` : ""} · ${pending ? '<b class="warn-text">unsaved changes</b>' : `saved ${esc(ago(E.sc.updated))}`}`;
    $("[data-save]", head).disabled = !pending;
    $("[data-hrun]", head).hidden = !!st.running;
    $("[data-hstop]", head).hidden = !st.running;
  }

  // a run of the saved scenario (saved first), followed on the Run tab; opts: {mode, rows, options, from, until}. Its
  // browser is the Run tab's Headed (not ticked: headless), as for the Run tab's own button - without one, each
  // Playwright test would take its framework's HEADLESS setting. A live run is checked first (launch)
  async function startRun(opts) {
    if (st.running) { toast("A run is in progress: stop it first", "bad"); return; }
    if (unsaved() && !(await save())) return;
    const r = await launch(opts);
    if (!r) return;
    st.runJob = r.job; st.running = true;
    st.tab = "run"; history.replaceState(null, "", `${home}/${enc(name)}/run`);
    renderHeader(); renderTabs(); renderBody();
  }

  // ---------------- the check before a run ----------------

  // every step of every chosen data row planned, nothing run (GET .../check): files, frameworks, values, secrets,
  // links to earlier steps
  // auto_steps: the person's own steps chosen Auto for this run ("," then their ids: see the check's route)
  const checkRun = (opts) => api(`${API}/scenarios/${enc(name)}/check?${new URLSearchParams({
    rows: (opts.rows || []).join(","), from: opts.from || "", until: opts.until || "", environment: opts.environment || "",
    ...(Array.isArray(opts.auto_steps) ? { auto: `,${opts.auto_steps.join(",")}` } : {}) })}`);

  // where a problem is: Step 3 · Ship (Beta), rows 1, 2
  const checkWhere = (p, rows) => [p.no ? `Step ${p.no}${p.title ? ` · ${p.title}` : ""}` : "", p.framework ? `(${p.framework})` : "",
    p.rows && p.rows.length && rows > 1 ? `row${p.rows.length > 1 ? "s" : ""} ${p.rows.join(", ")}` : ""].filter(Boolean).join(" ");

  // what the check found: ready, or the list of what to fix first
  function checkHtml(c) {
    if (!c) return "";
    if (c.empty) {        // a scenario without steps: nothing to check or run yet (BUG-46)
      return `<div class="runcheck" data-check><div class="note warn"><b>Nothing to run yet:</b> this scenario has no steps.
        Add them on <a href="${home}/${enc(name)}" data-gotab="steps">Steps</a> and save.</div></div>`;
    }
    const rows = c.rows.length;
    const head = c.ok
      ? `<div class="note ok">Ready to run: ${c.steps} step${c.steps === 1 ? "" : "s"}${rows > 1 ? ` × ${rows} data rows` : ""} checked${c.environments.length ? ` · environment${c.environments.length > 1 ? "s" : ""} ${esc(c.environments.join(", "))}` : ""}. Nothing is missing.</div>`
      : `<div class="note bad"><b>Not ready to run: ${c.problems.length} thing${c.problems.length === 1 ? "" : "s"} to fix first.</b> Nothing was run.</div>`;
    return `<div class="runcheck" data-check>${head}
      ${c.problems.length ? `<ol class="checklist">${c.problems.map((p) => `<li>${checkWhere(p, rows) ? `<b>${esc(checkWhere(p, rows))}</b>: ` : ""}${esc(p.message)}</li>`).join("")}</ol>` : ""}
      ${c.warnings.length ? `<details class="more"><summary class="small">${c.warnings.length} note${c.warnings.length === 1 ? "" : "s"} (the run can go ahead)</summary><ul class="checklist small">${c.warnings.map((w) => `<li>${checkWhere(w, rows) ? `${esc(checkWhere(w, rows))}: ` : ""}${esc(w.message)}</li>`).join("")}</ul></details>` : ""}
      ${c.ok ? "" : `<p class="small muted" style="margin:6px 0 0">${c.problems.length === 1 ? "Fix it" : "Fix them"} (a value: on <a href="${home}/${enc(name)}/flow" data-gotab="flow">${FLOW}</a> or <a href="${home}/${enc(name)}/data" data-gotab="data">Test data</a>; a secret: on the machine that runs the scenario), then Check again.</p>`}</div>`;
  }

  function bindCheck(box) {
    $$("[data-gotab]", box).forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault(); st.tab = a.dataset.gotab; history.replaceState(null, "", a.getAttribute("href")); renderTabs(); renderBody();
    }));
  }

  // the check's result on the Run tab (opened when another tab asked for the run)
  function showCheck() {
    const box = st.tab === "run" ? $("[data-plan-box]", page) : null;
    if (box) { box.innerHTML = checkHtml(st.check); bindCheck(box); box.scrollIntoView({ block: "nearest" }); return; }
    st.tab = "run"; history.replaceState(null, "", `${home}/${enc(name)}/run`); renderTabs(); renderBody();
  }

  // a run started: a live run only when the check finds nothing missing (else the list, nothing run), and with
  // several data rows only once confirmed (how many, which environment); a dry run goes ahead. The run, or null
  async function launch(opts) {
    // the tick decides this run's healing; never sent before the Run tab chose (the platform's setting decides then)
    const body = { mode: "run", browser: st.headed ? "headed" : "headless", ...(st.heal === undefined ? {} : { selfheal: st.heal }), ...opts };
    // the person's own steps (their persona's): Manual or Auto for each, before a live run
    if (body.mode !== "dry" && E.sc.by_hand && !Array.isArray(body.auto_steps)) {
      const chosen = await chooseHandSteps([{ scenario: name, by_hand: E.sc.by_hand }]);
      if (!chosen) return null;
      body.auto_steps = chosen[name];
      const note = $("[data-handnote]", page);
      if (note) note.innerHTML = handNoteHtml(E.sc.by_hand);
    }
    // a matrix run (GAP-65): the same scenario in each chosen environment, one run each (the server checks each one)
    const byEnvironment = Array.isArray(body.environments) && body.environments.length > 0;
    const matrix = byEnvironment || (Array.isArray(body.matrix_rows) && body.matrix_rows.length > 0);   // environments x data rows
    if (byEnvironment) body.environment = undefined; else body.environments = undefined;
    if (!matrix) body.matrix_rows = undefined;
    if (body.mode !== "dry" && !matrix) {
      let c;
      try { c = await checkRun(body); } catch (e) { toast(errorText(e), "bad"); return null; }
      st.check = c;
      showValidation(c.validation);
      if (!c.ok) { showCheck(); toast(c.hosts_message || `Not started: ${c.problems.length} thing${c.problems.length === 1 ? "" : "s"} to fix first`, "bad"); return null; }
      if (c.rows.length > 1) {
        const env = body.environment ? `in the environment ${body.environment}` : c.environments.length ? `in ${c.environments.length > 1 ? "the environments" : "the environment"} ${c.environments.join(", ")}`
          : "in each step's own environment";
        const ok = await confirmDialog(`Run "${name}" for ${c.rows.length} data rows (rows ${c.rows.join(", ")}) ${env}? Each row is a full run in the applications, one after another.`,
          `Run ${c.rows.length} rows`);
        if (!ok) return null;
      }
    }
    const post = (extra) => api(`${API}/scenarios/${enc(name)}/run`, { method: "POST", body: { ...body, ...extra } });
    try {
      let res;
      try { res = await post(); }
      catch (e) {
        // tests this run uses passed before and failed on a later run (NEW-258): start it anyway only when the person says so
        const names = await askRunAnyway(e);
        if (names === undefined) throw e;
        if (!names) { toast("Not started", "ok"); return null; }
        res = await post({ run_anyway: names });
      }
      if (res && res.matrix && !res.job) {      // every combination refused for the same held-back tests
        const held = res.matrix.filter((m) => m.not_ready);
        const names = held.length === res.matrix.length ? await askRunAnyway({ message: held[0].error, detail: { not_ready: held.flatMap((m) => m.not_ready) } }) : undefined;
        if (names === null) { toast("Not started", "ok"); return null; }
        if (names) res = await post({ run_anyway: [...new Set(names)] });
      }
      // its environment needs approval (GAP-22): the run starts when someone allowed to approve runs approves it
      if (res && res.approval) { toast(`Not started yet: ${res.message}`, "ok"); return null; }
      if (res && res.matrix) {
        st.matrix = res.matrix;
        const started = res.matrix.filter((e) => e.job).length;
        toast(`${started} of ${res.matrix.length} runs started${started < res.matrix.length ? ": see the list on the Run tab" : ""}`, started ? "ok" : "bad");
        if (!res.job) return null;
      }
      return res;
    }
    catch (e) {
      if (e.detail && e.detail.check) { st.check = e.detail.check; showCheck(); toast(e.message, "bad"); return null; }
      toast(errorText(e), "bad");
      return null;
    }
  }

  Object.assign(E, { renderHeader, startRun, checkHtml, bindCheck, showCheck, launch, checkRun, checkWhere });
}
