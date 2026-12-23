// At the server (ARC-05): features that open a window on the VALIQE server's screen (the recorder, the scan
// browser, signing in by hand, the SAP spy, a visible browser) work only for a person sitting at that machine
// (qeip/at_server.py decides, GET /api/where). From another computer the screen says so beforehand: the control
// is turned off, with what the person gets instead; the server refuses the request anyway.
import { api, esc } from "../ui.js";

let asked = null;

// {at_server, features: {name: {title, needs, instead, message}}}; not answered (an older server): at the server.
export function whereAmI() {
  if (!asked) asked = api("/api/where", { background: true }).catch(() => ({ at_server: true, features: {} }));
  return asked;
}

// The controls of a form that ask for a visible browser: a "headed" box, the "headed" choice of a Browser list.
export function headedControls(root) {
  return [...root.querySelectorAll('[data-f="headed"], [data-headed]'),
    ...[...root.querySelectorAll('select[data-f="browser"] option')].filter((o) => (o.value || o.textContent).trim() === "headed")];
}

// Away from the server: each control turned off with the reason as its title (a ticked box unticked, a chosen
// "headed" moved to the next choice), and the feature's note put in note (an element), once. Resolves true when
// the person is at the server.
export async function serverScreenOnly(feature, controls, note) {
  const w = await whereAmI();
  if (w.at_server) return true;
  const f = (w.features || {})[feature] || {};
  const text = f.message || "This works only at the VALIQE server's machine.";
  for (const c of controls.filter(Boolean)) {
    if (c.tagName === "OPTION" && c.selected) {
      const other = [...c.parentElement.options].find((o) => o !== c && !o.disabled);
      if (other) { other.selected = true; c.parentElement.dispatchEvent(new Event("change", { bubbles: true })); }
    }
    if (c.type === "checkbox" && c.checked) { c.checked = false; c.dispatchEvent(new Event("change", { bubbles: true })); }
    c.disabled = true;
    c.title = text;
    c.dataset.serverOnly = feature;
  }
  if (note && !note.querySelector(`[data-server-note="${feature}"]`)) {
    note.insertAdjacentHTML("beforeend", `<div class="note warn small" data-server-note="${esc(feature)}"><b>On the VALIQE server only.</b> ${esc(f.title || "")} ${esc(f.needs || "")}, which you cannot see from your computer. ${esc(f.instead || "")}</div>`);
  }
  return false;
}
