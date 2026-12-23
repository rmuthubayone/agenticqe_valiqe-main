// Links out to the project's defect tracker and test-management tool (GAP-18). The project only keeps addresses
// (Administration > Project settings); the browser opens them with the text filled in. Nothing is sent from the
// portal, and no secret is kept.

import { api } from "../ui.js";

let cached = null;

// {defect_create, defect_view, test_view}: "" for one the project has not set. Asked once a page load.
export async function outboundLinks() {
  if (!cached) cached = api("/api/links", { background: true }).catch(() => ({}));
  return cached;
}
export function forgetLinks() { cached = null; }

// The address with each {name} replaced by the value, written for an address (never the markup of the page).
// An address that is not http or https is refused ("").
export function fillLink(template, values) {
  const text = String(template || "").trim();
  if (!/^https?:\/\//i.test(text)) return "";
  return text.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(String(values[name] ?? "")));
}

// What a person files for a run that failed: a title, and the run's facts and what failed in it.
export function defectText(job, failures, origin) {
  const p = job.params || {};
  const what = job.title || job.kind;
  const lines = [`Run: ${what}`, `Job: ${job.id}`, job.app ? `Application: ${job.app}` : "", job.env ? `Environment: ${job.env}` : "",
    p.test ? `Test: ${p.test}` : "", p.scenario ? `Scenario: ${p.scenario}` : "", `Result: ${job.status}`,
    ...failures.map((f) => `Failed: ${f}`), origin ? `Details: ${origin}` : ""].filter(Boolean);
  return { title: `${what} failed`, description: lines.join("\n") };
}

export function defectHref(links, job, failures, origin) {
  if (!links || !links.defect_create) return "";
  const { title, description } = defectText(job, failures, origin);
  const p = job.params || {};
  return fillLink(links.defect_create, { title, description, run: job.id, test: p.test || p.scenario || "", app: job.app || "" });
}

export const testHref = (links, test) => (links && links.test_view ? fillLink(links.test_view, { key: test }) : "");
export const defectViewHref = (links, key) => (links && links.defect_view && String(key || "").trim() ? fillLink(links.defect_view, { key: String(key).trim() }) : "");
