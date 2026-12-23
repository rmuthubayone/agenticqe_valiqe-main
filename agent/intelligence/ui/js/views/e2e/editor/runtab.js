// Scenario editor: The Run tab.
// One piece of the editor: installX(E) adds its functions to E, the editor's shared state and functions
// (st: the scenario being edited; E.sc, E.lib: what the server gave), and calls the other pieces through E.

import { api, esc, toast, errorText, $, $$ } from "../../../ui.js";
import { serverScreenOnly } from "../../atserver.js";
import { API, ROUTE, enc, handNoteHtml, shortName } from "../shared.js";
import { bindRerun, followRun, latestRun, runningJob } from "../runs.js";

export function installRuntab(E) {
  const { page, name, home, st, H } = E;
  const groups = (...a) => E.groups(...a);
  const renderHeader = (...a) => E.renderHeader(...a);
  const checkHtml = (...a) => E.checkHtml(...a);
  const bindCheck = (...a) => E.bindCheck(...a);
  const launch = (...a) => E.launch(...a);
  const checkRun = (...a) => E.checkRun(...a);
  const save = (...a) => E.save(...a);

  // ---------------- run ----------------

  st.stopRun = null;
  // the runs of a matrix run (the same scenario in several environments): one result each, or why one did not start
  // the grid: an environment on each line, a data row in each column, in each cell the result of that run, linking to it
  const cellHtml = (e) => (e.job ? `<a href="${ROUTE.runs}/${enc(e.job)}" data-cell-link>${esc(st.cells && st.cells[e.job] || "running")}</a>`
    : `<span class="small" title="${esc(e.error || e.message || "")}">not started</span>`);
  const matrixHtml = (matrix) => {
    if (!matrix || !matrix.length) return "";
    const rows = [...new Set(matrix.map((e) => e.row || 0))], envs = [...new Set(matrix.map((e) => e.environment))];
    const cell = (env, row) => { const e = matrix.find((m) => m.environment === env && (m.row || 0) === row); return e ? cellHtml(e) : ""; };
    return `<div class="card" style="margin-top:12px" data-matrix-list><${H} style="margin-top:0">Matrix run: the result of each environment and data row</${H}>
      <table class="tbl" data-matrix-grid><thead><tr><th>Environment</th>${rows.map((r) => `<th>${r ? `Row ${r}` : "Rows as chosen"}</th>`).join("")}</tr></thead>
      <tbody>${envs.map((env) => `<tr><th>${esc(env || "the step's own")}</th>${rows.map((r) => `<td data-cell="${esc(env)}|${r}">${cell(env, r)}</td>`).join("")}</tr>`).join("")}</tbody></table>
      ${matrix.filter((e) => !e.job).map((e) => `<div class="note bad small">${esc(e.environment || "step's own")}${e.row ? `, row ${e.row}` : ""}: ${esc(e.error || e.message || "not started")}</div>`).join("")}</div>`;
  };
  // each started cell's result as its run ends
  function followCells(box) {
    const open = (st.matrix || []).filter((e) => e.job && !(st.cells && st.cells[e.job]));
    if (!open.length) return;
    clearTimeout(st.cellTimer);
    st.cellTimer = setTimeout(async () => {
      for (const e of open) {
        try { const j = await api(`${API}/jobs/${enc(e.job)}`); if (j.status && j.status !== "RUNNING") { st.cells = { ...(st.cells || {}), [e.job]: j.status }; } }
        catch (err) { /* asked again */ }
      }
      const target = $("[data-matrix-results]", box);
      if (!target || !target.isConnected) return;
      target.innerHTML = matrixHtml(st.matrix);
      followCells(box);
    }, 1500);
  }
  async function renderRun(box) {
    if (!groups().length) {     // a scenario without steps: nothing to choose or run yet (BUG-46)
      box.innerHTML = `<div class="card" style="margin-top:12px"><div class="empty"><b>Nothing to run yet.</b><br>
        This scenario has no steps on <a href="${home}/${enc(name)}" data-gotab="steps">Steps</a> yet, so there is nothing to check or run. Run checks every step and runs them one after another.</div></div>`;
      bindCheck(box);
      return;
    }
    // what each family of the folder's frameworks does with the browser and the extra options (the family maps')
    const fams = (E.lib && E.lib.families) || [], optionFams = fams.filter((f) => f.run_options);
    const browserTitle = `Ticked: every step shows its browser. Not ticked: ${fams.map((f) => `${f.label} steps ${f.without_browser}`).join("; ") || "each step's own setting"}`;
    const stepOption = (g, n, last) => `step ${n + 1}: ${esc(shortName(g.items[0][0]))}${g.items[0][0].disabled ? " (left out)" : ""}${last ? " (the last)" : ""}`;
    // the person's own steps (their persona's): said before the run starts, each Manual or Auto as last chosen
    const handNote = E.sc.by_hand ? `<div class="note warn small handnote" data-handnote>${handNoteHtml(E.sc.by_hand)}</div>` : "";
    box.innerHTML = `<div data-job></div><div data-matrix-results>${matrixHtml(st.matrix)}</div><div class="grid g2 scgrid e2e" style="margin-top:12px">
      <div class="card"><${H} style="margin-top:0">Run</${H}>
        <p class="small muted" style="margin-top:0">Each step runs in its own framework, one after another. <b>Check</b> goes through every step of every chosen data row and runs nothing;
          <b>Run</b> checks first and starts only when nothing is missing. A <b>dry run</b> goes through the steps without doing anything in the applications.</p>
        ${handNote}
        <div class="toolbar runopts"><label class="small">Data rows <input data-rows placeholder="all, or 1,3" size="8" value="${esc(st.runRows || "")}"></label>
          <label class="small">Start from <select data-from>${groups().map((g, n) => `<option value="${n ? esc(g.id) : ""}">${stepOption(g, n, false)}</option>`).join("")}</select></label>
          <label class="small" title="The environment every step runs in, unless a step names its own. Each step's own: as the scenario and its test data say (older scenarios)">Environment <select data-env><option value="">each step's own</option></select></label>
          <label class="small">Run until <select data-until>${groups().map((g, n, all) => `<option value="${n < all.length - 1 ? esc(g.id) : ""}" ${n < all.length - 1 ? "" : "selected"}>${stepOption(g, n, n === all.length - 1)}</option>`).join("")}</select></label>
          <label class="small check" title="${esc(browserTitle)}"><input type="checkbox" data-headed ${st.headed ? "checked" : ""}> Show the browser</label>
          <label class="small check" data-heal-label title="Live runs: a step of a framework's test whose element no longer matches is healed by the standalone selfheal while it runs, and the change is proposed on the run's page (Accept writes a patch; your scenario and the framework's files are not edited). Ticked at the start unless the platform's setting Heal runs with selfheal is off. Where self-healing is not installed on this server, the run is refused with the message saying how to install it. Not with a dry run; steps without a framework (API, database, wait, checkpoint) are not healed."><input type="checkbox" data-heal> Self-healing</label></div>
        <details class="adv" data-matrix-box><summary class="small">Run in several environments (matrix)</summary>
          <div class="small muted">Tick two or more environments, and/or name data rows: Run then starts the same scenario once for each combination, one run and one result each, shown in a grid. Nothing chosen: one run, as above. A matrix may start at most the number of runs the folder's settings allow (MATRIX_MAX_RUNS, 25 unless changed).</div>
          <div class="chips" data-matrix-envs><span class="small muted">The project's environments load here.</span></div>
          <label class="small">Data rows <input data-matrix-rows placeholder="1,2,3" size="10" value="${esc(st.matrixRows || "")}"></label></details>
        <details class="adv" ${optionFams.length ? "" : "hidden"}><summary class="small">Advanced</summary>
          <label class="small">Extra options for ${esc(optionFams.map((f) => f.label).join(" and "))} steps <input data-opts placeholder="${esc(optionFams.length ? optionFams[0].run_options : "")}" size="22"></label>
          <div class="small muted">Added to the command line of every such step, as typed. HEADLESS here decides for every step whether it shows the browser, in place of Show the browser.</div></details>
        <div class="toolbar" style="margin-top:8px"><button class="btn" data-check-run title="Go through every step of every chosen data row: files, frameworks, values, secrets. Nothing is run.">Check</button>
          <button data-perm="asb.run" class="btn" data-run="dry">Dry run</button><button data-perm="asb.run" class="btn primary" data-run="run">Run</button></div>
        <div data-plan-box style="margin-top:10px">${checkHtml(st.check)}</div></div>
      <div class="card"><${H} style="margin-top:0">Latest run</${H}><div data-runs><span class="spin"></span></div></div></div>
      <div data-heal-card style="margin-top:12px"></div>`;
    bindCheck($("[data-plan-box]", box));
    // the latest run only; the others are on the scenario's run history page
    const loadRuns = async () => {
      try {
        const r = await api(`${API}/runs?scenario=${enc(name)}`);
        $("[data-runs]", box).innerHTML = (r.runs.length ? latestRun(r.runs[0]) : '<div class="empty">Not run yet.</div>')
          + (r.runs.length > 1 ? `<p class="small" style="margin:8px 0 0"><a href="${ROUTE.runs}/scenario/${enc(name)}">Run history: all ${r.runs.length} runs →</a></p>` : "");
        bindRerun($("[data-runs]", box), (started) => { st.runJob = started.job; follow(started.job); });
        // its run in progress (started before the page was left, or on the Scenarios list): followed again, with
        // its Continue; a batch's is followed on the list, where the whole batch shows
        const found = st.running ? null : await runningJob(r.runs.slice(0, 1));
        if (found && !st.running) {
          if (found.names.length > 1) $("[data-job]", box).innerHTML = `<div class="note" style="margin-top:12px" data-inbatch>This scenario is running in a batch of ${esc(found.names.length)} scenarios: <a href="${home}">Scenarios</a> shows the batch, its Stop and its Continue.</div>`;
          else { st.runJob = found.job; follow(found.job); }
        }
      }
      catch (e) { $("[data-runs]", box).innerHTML = `<div class="empty">${esc(errorText(e))}</div>`; }
    };
    loadRuns();
    // a run ends at the step it starts from or after it: the steps before the start cannot be its end
    const fromSel = $("[data-from]", box), untilSel = $("[data-until]", box);
    // the browser of a run: Show the browser ticked or not decides every step (each family's own way: its map's
    // without_browser); options typed with HEADLESS decide instead
    const runBrowser = () => /HEADLESS\s*:/i.test($("[data-opts]", box).value) ? undefined
      : st.headed ? "headed" : "headless";
    $("[data-headed]", box).addEventListener("change", (e) => { st.headed = e.target.checked; });
    // Self-healing: ticked at the start from the platform's setting (selfheal.enabled), then the person's choice
    const healBox = $("[data-heal]", box);
    if (st.heal === undefined) {
      healBox.checked = true;
      api(`${API}/self-healing`).then((d) => { if (st.heal === undefined) healBox.checked = d.default !== false; }).catch(() => { /* ticked */ });
    } else healBox.checked = st.heal;
    healBox.addEventListener("change", (e) => { st.heal = e.target.checked; });
    // a visible browser opens on the VALIQE server's screen: offered only to a person there (ARC-05)
    serverScreenOnly("headed", [$("[data-headed]", box)], $(".runopts", box).parentElement);
    $("[data-rows]", box).addEventListener("input", (e) => { st.runRows = e.target.value; });
    const limitUntil = () => {
      const first = fromSel.selectedIndex;
      [...untilSel.options].forEach((o, n) => { o.disabled = n < first; });
      if (untilSel.selectedIndex < first) untilSel.selectedIndex = untilSel.options.length - 1;
    };
    fromSel.addEventListener("change", limitUntil);
    const envSel = $("[data-env]", box);
    // the project's environments (those its frameworks' common data has), a choice for the run (GAP-26)
    api(`${API}/environments`).then((d) => {
      envSel.insertAdjacentHTML("beforeend", d.environments.map((e) => `<option value="${esc(e.name)}" ${e.name === st.runEnv ? "selected" : ""}
        title="${esc(e.frameworks.join(", "))}">${esc(e.name)}</option>`).join(""));
      $("[data-matrix-envs]", box).innerHTML = d.environments.map((e) => `<label class="small check"><input type="checkbox" data-matrix="${esc(e.name)}"> ${esc(e.name)}</label>`).join("")
        || '<span class="small muted">The project has no environments to choose from.</span>';
    }).catch(() => { /* each step's own, as before */ });
    envSel.addEventListener("change", (e) => { st.runEnv = e.target.value; });
    const matrixEnvs = () => $$("[data-matrix]", box).filter((c) => c.checked).map((c) => c.dataset.matrix);
    $("[data-matrix-rows]", box).addEventListener("input", (e) => { st.matrixRows = e.target.value; });
    const matrixRows = () => ($("[data-matrix-rows]", box).value.match(/\d+/g) || []).map(Number).filter((n) => n > 0);
    const chosen = () => ({ matrix_rows: matrixRows().length ? matrixRows() : undefined, environments: matrixEnvs().length > 1 ? matrixEnvs() : undefined, rows: ($("[data-rows]", box).value.match(/\d+/g) || []).map(Number), from: fromSel.value, until: untilSel.value,
      environment: matrixEnvs().length === 1 ? matrixEnvs()[0] : envSel.value || undefined });
    $("[data-check-run]", box).addEventListener("click", async (e) => {
      const planBox = $("[data-plan-box]", box);
      e.target.disabled = true;
      planBox.innerHTML = '<span class="spin"></span> Checking every step…';
      try { st.check = await checkRun(chosen()); planBox.innerHTML = checkHtml(st.check); bindCheck(planBox); }
      catch (err) { planBox.innerHTML = `<div class="note bad">${esc(errorText(err))}</div>`; }
      e.target.disabled = false;
    });
    // the run in progress (or the last one) is followed again when the tab opens again
    const follow = (job) => {
      if (st.stopRun) st.stopRun();
      $$("[data-run]", box).forEach((x) => { x.disabled = true; });
      st.running = true; renderHeader();
      st.stopRun = followRun($("[data-job]", box), job, {
        selfheal: $("[data-heal-card]", box),
        onDone: (status) => {
          $$("[data-run]", box).forEach((x) => { x.disabled = false; });
          st.running = false; renderHeader();
          toast(`${name}: ${{ PASS: "passed", STOPPED: "stopped" }[status] || "failed"}`, status === "PASS" ? "ok" : status === "STOPPED" ? "" : "bad");
          loadRuns();
        },
      });
    };
    if (st.runJob) follow(st.runJob);
    $$("[data-run]", box).forEach((b) => b.addEventListener("click", async () => {
      $$("[data-run]", box).forEach((x) => { x.disabled = true; });
      const r = await launch({ mode: b.dataset.run, ...chosen(), options: $("[data-opts]", box).value, browser: runBrowser() });
      st.cells = {};
      $("[data-matrix-results]", box).innerHTML = matrixHtml(st.matrix);
      followCells(box);
      if (!r) { $$("[data-run]", box).forEach((x) => { x.disabled = false; }); return; }
      st.runJob = r.job;
      follow(r.job);
    }));
  }

  Object.assign(E, { renderRun });
}
