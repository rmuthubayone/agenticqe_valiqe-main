// NEW-124: what a failed run should do next - Rebuild, Rerun or Find and fix - with its one-line reason from the run's
// own evidence (agent/src/run_outcomes.json, the one table the run, the portal and the report read). The run result
// shows one card per failed test; Rerun and Rebuild come with a button that starts the portal's own rerun and build
// (their permissions: exec.run, build.run); a rerun of a test that changes data asks first. Pure HTML here: the job
// page wires the buttons.
import { esc } from "../ui.js";

const TONE = { rebuild: "warn", rerun: "ok", find_and_fix: "bad" };
const BUTTON = {
  rerun: (t) => `<button class="btn primary" data-perm="exec.run" data-next-rerun="${esc(t)}" title="Runs this test again">Rerun</button>`,
  rebuild: (t) => `<button class="btn primary" data-perm="build.run" data-next-rebuild="${esc(t)}" title="Builds this test again from the latest crawl">Rebuild</button>`,
};

// The card of one test's next action ({outcome, title, action, reason, warn}), "" for none.
export function nextActionCard(test, next) {
  if (!next || !next.title) return "";
  const button = BUTTON[next.action] ? BUTTON[next.action](test) : "";
  return `<div class="card" data-next="${esc(test)}" style="border-left:4px solid var(--${TONE[next.outcome] || "bad"})">
    <h2>What to do next · ${esc(test)}</h2>
    <p><b data-next-title>${esc(next.title)}</b> - <span data-next-reason>${esc(next.reason || "")}</span></p>
    ${next.warn && next.action === "rerun" ? `<p class="small muted">${esc(next.warn)}</p>` : ""}
    ${button ? `<div class="toolbar">${button}</div>` : ""}
  </div>`;
}

// The words a rerun asks before it starts, when the test changes data; null when it can just start.
export function rerunQuestion(next) {
  return next && next.action === "rerun" && next.warn ? `${next.warn} Run it again?` : null;
}
