// The link map's small helpers: an element, a count with its word, a legend dot, and the map's styles.

export const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};
export const plural = (v, word) => `${Number(v).toLocaleString()} ${word}${v === 1 ? "" : "s"}`;
export const dot = (token) => { const d = el("span", "lm-dot"); d.style.background = `var(${token})`; d.setAttribute("aria-hidden", "true"); return d; };

// The map's own styles (linkmap.css), when the page did not load them.
export function styles(onLoad) {
  if (document.querySelector('link[href$="css/linkmap.css"]')) return;
  const l = document.createElement("link");
  l.rel = "stylesheet"; l.href = "/css/linkmap.css";
  l.addEventListener("load", onLoad);
  document.head.append(l);
}
