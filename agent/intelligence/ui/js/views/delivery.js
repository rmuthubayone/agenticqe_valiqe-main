// A build's generated tests are fetched into the tester's own copy of the framework with the local program (DEC-41):
// a short line on the build's page that says so, and whether this person's copy has fetched them.

import { api, esc, when } from "../ui.js";

export const GET_COMMAND = "python agent/src/valiqe_local.py get";

export async function deliveryLine(job) {
  let rows = [], refused = null;
  try {
    const got = await api(`/api/local/deliveries?job=${encodeURIComponent(job.id)}&all=1`);
    rows = got.deliveries || [];
    refused = got.refused || null;
  } catch (e) { return ""; }
  const d = rows[0];
  if (!d && refused) return `<div class="card" data-delivery><h2>Get the generated tests</h2>
    <p class="small">The tests of this build could not be offered: ${esc(refused)}. Build again, or ask an administrator.</p></div>`;
  if (!d) return "";
  const state = d.fetched ? `Your copy fetched it ${esc(when(d.fetched))}.` : "Your copy has not fetched it yet.";
  return `<div class="card" data-delivery><h2>Get the generated tests</h2>
    <p class="small">${esc(d.files)} generated file(s) are ready. You get them in your own copy of the framework with the local program:
      <code>${esc(GET_COMMAND)}</code>. It never commits: you review the files and commit them yourself. ${state}</p></div>`;
}
