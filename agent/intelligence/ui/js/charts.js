// Small inline SVG charts (no library): a line chart for rates, bars for counts, a result strip.
// Colours come from the theme's CSS variables, so light and dark both work.

import { esc, when } from "./ui.js";
import { isFailedResult } from "./failedwords.js";

const W = 640, H = 180, PAD = { l: 36, r: 10, t: 12, b: 26 };

// an x label every step, and the last one (the one before it left out when the two would overlap)
const shown = (i, n, step) => i === n - 1 || (i % step === 0 && n - 1 - i >= step / 2);

function frame(max, unit, n, labels) {
  const ih = H - PAD.t - PAD.b;
  const ticks = [0, 0.5, 1].map((f) => {
    const y = PAD.t + ih - f * ih;
    return `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y}" y2="${y}" stroke="var(--line)" stroke-width="1"/>
      <text x="${PAD.l - 4}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${esc(Math.round(max * f))}${esc(unit)}</text>`;
  }).join("");
  const step = Math.max(1, Math.ceil(n / 8));
  const iw = W - PAD.l - PAD.r;
  const xs = labels.map((l, i) => (shown(i, n, step))
    ? `<text x="${PAD.l + (n === 1 ? iw / 2 : (i * iw) / (n - 1))}" y="${H - 8}" text-anchor="middle" font-size="10" fill="var(--muted)">${esc(l)}</text>` : "").join("");
  return ticks + xs;
}

// series: [{name, color, values: [number|null]}]; labels: x labels
export function lineChart(labels, series, { max = 100, unit = "%", title = "" } = {}) {
  const n = labels.length;
  if (!n) return '<div class="empty">No data in this period.</div>';
  const ih = H - PAD.t - PAD.b, iw = W - PAD.l - PAD.r;
  const x = (i) => PAD.l + (n === 1 ? iw / 2 : (i * iw) / (n - 1));
  const y = (v) => PAD.t + ih - (Math.min(v, max) / max) * ih;
  const lines = series.map((s) => {
    const pts = s.values.map((v, i) => (v == null ? null : [x(i), y(v), v, i]));
    const path = pts.filter(Boolean).map((p, i) => `${i ? "L" : "M"}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ");
    const dots = pts.filter(Boolean).map((p) => `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="3" fill="${s.color}"><title>${esc(labels[p[3]])}: ${esc(p[2])}${esc(unit)}</title></circle>`).join("");
    return `<path d="${path}" fill="none" stroke="${s.color}" stroke-width="2"/>${dots}`;
  }).join("");
  const legend = series.map((s) => `<span class="small" style="margin-right:12px"><span style="display:inline-block;width:10px;height:3px;background:${s.color};vertical-align:middle;margin-right:4px"></span>${esc(s.name)}</span>`).join("");
  return `<div>${legend}</div><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}" style="width:100%;height:auto;max-height:240px">${frame(max, unit, n, labels)}${lines}</svg>`;
}

// stacked bars: series [{name, color, values}]
export function barChart(labels, series, { unit = "", title = "" } = {}) {
  const n = labels.length;
  if (!n) return '<div class="empty">No data in this period.</div>';
  const totals = labels.map((_, i) => series.reduce((a, s) => a + (s.values[i] || 0), 0));
  const max = Math.max(1, ...totals);
  const ih = H - PAD.t - PAD.b, iw = W - PAD.l - PAD.r;
  const slot = iw / n, bw = Math.max(3, Math.min(28, slot * 0.6));
  let bars = "";
  labels.forEach((l, i) => {
    let base = PAD.t + ih;
    series.forEach((s) => {
      const v = s.values[i] || 0;
      if (!v) return;
      const h = (v / max) * ih;
      base -= h;
      bars += `<rect x="${(PAD.l + slot * i + (slot - bw) / 2).toFixed(1)}" y="${base.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${s.color}"><title>${esc(l)} · ${esc(s.name)}: ${esc(v)}${esc(unit)}</title></rect>`;
    });
  });
  const xs = labels.map((l, i) => shown(i, n, Math.max(1, Math.ceil(n / 8)))
    ? `<text x="${PAD.l + slot * i + slot / 2}" y="${H - 8}" text-anchor="middle" font-size="10" fill="var(--muted)">${esc(l)}</text>` : "").join("");
  const ticks = [0, 0.5, 1].map((f) => {
    const y = PAD.t + ih - f * ih;
    return `<line x1="${PAD.l}" x2="${W - PAD.r}" y1="${y}" y2="${y}" stroke="var(--line)"/><text x="${PAD.l - 4}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--muted)">${esc(Math.round(max * f))}</text>`;
  }).join("");
  const legend = series.map((s) => `<span class="small" style="margin-right:12px"><span style="display:inline-block;width:10px;height:10px;background:${s.color};vertical-align:middle;margin-right:4px"></span>${esc(s.name)}</span>`).join("");
  return `<div>${legend}</div><svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}" style="width:100%;height:auto;max-height:240px">${ticks}${xs}${bars}</svg>`;
}

// one square per run: PASS green, failures red, others grey
export function resultStrip(items, link) {
  return `<span class="strip">${items.map((r) => {
    const c = r.result === "PASS" ? "var(--ok)" : isFailedResult(r.result) ? "var(--bad)" : "var(--idle)";
    const t = `${r.result}${r.at ? " · " + when(r.at) : ""}${r.seconds ? ` · ${r.seconds}s` : ""}`;
    const sq = `<span style="display:inline-block;width:10px;height:14px;border-radius:2px;margin-right:2px;background:${c}" title="${esc(t)}"></span>`;
    return link && r.job ? `<a href="${link}${esc(r.job)}">${sq}</a>` : sq;
  }).join("")}</span>`;
}
