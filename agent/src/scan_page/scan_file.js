// Scan-file builder: the recorder's buildScan and the element-key naming it uses, copied unchanged from
// recorder/recorder-extension/shared.js (recorder 2.11.2, commit 6af50d6). Only these functions were taken; see SOURCE.md.
// Injected after playwright-aria.js and profile.js; exposes self.__agentScanFile.
(() => {
const VISIBLE_LABEL = Symbol.for('recorder.visibleLabel');
function visibleLabelOf(p) {
  if (!p || !(['input', 'textarea', 'select'].includes(p.tag) || ['textbox', 'combobox'].includes(p.role))) return '';
  const selectors = p.selectors || [];
  if (p.label || (p.attributes && p.attributes['aria-label']) || selectors.some((s) => s.kind === 'id' || s.kind === 'name')) return '';
  const near = selectors.find((s) => s.kind === 'label-near');
  const m = near && near.selector.match(/:text-is\(("(?:\\.|[^"\\])*")\)\)/);
  if (m) { try { return JSON.parse(m[1]); } catch (e) { /* none */ } }
  return typeof p[VISIBLE_LABEL] === 'string' ? p[VISIBLE_LABEL] : '';
}

/**
 * What a table row is a row of: the field its linked data value came from, without a trailing name / number / id word
 * ("Employee Name" -> "Employee", "PO number" -> "PO"); '' when unknown. Rows are named <entity>Row: employeeRow.
 */
function rowEntityOf(p) {
  const ref = (p.dataRefs || []).find((d) => d.field || d.paramName);
  const words = String((ref && (ref.paramName || ref.field)) || '').replace(/([a-z])([A-Z])/g, '$1 $2').split(/[^A-Za-z0-9]+/).filter(Boolean);
  while (words.length > 1 && /^(name|number|no|nr|id|code|key|title)$/i.test(words[words.length - 1])) words.pop();
  if (!words.length || (words.length === 1 && /^(search|filter|query|value|text|keyword)$/i.test(words[0]))) return ''; // says nothing about the rows
  return words.slice(0, 3).join(' ');
}

// ------------------------------------------------------------------ locator entries (Find Object "Copy entry")
// The same naming and entry rules as the importer (recorder-services/generators/playwright/entries.js: elementKey, elementBaseName,
// autoPageName, registerElement), so a copied entry equals what `npm run locators:add` writes for the same element.
const nameWords = (s) => String(s || '').replace(/([a-z])([A-Z])/g, '$1 $2').split(/[^A-Za-z0-9]+/).filter(Boolean);
const toPascal = (s) => nameWords(s).map((w) => w[0].toUpperCase() + w.slice(1).toLowerCase()).join('');
const toCamel = (s) => { const p = toPascal(s); return p ? p[0].toLowerCase() + p.slice(1) : ''; };
const toIdent = (s, fallback) => { const c = toCamel(s) || fallback; return /^\d/.test(c) ? '_' + c : c; };

function elementSuffixOf(p) {
  const type = String(p.type || '').toLowerCase();
  if (p.tag === 'select') return 'Select';
  if (p.tag === 'textarea' || (p.tag === 'input' && !['checkbox', 'radio', 'button', 'submit', 'reset', 'image'].includes(type))) return 'Input';
  if (type === 'checkbox' || p.role === 'checkbox') return 'Checkbox';
  if (type === 'radio' || p.role === 'radio') return 'Radio';
  if (p.role === 'link') return 'Link';
  if (p.role === 'button') return 'Button';
  if (p.role === 'heading') return 'Heading';
  if (p.role === 'row') return 'Row';
  if (p.tag === 'label') return 'Label';
  return '';
}
/**
 * Readable element name: label, aria-label, the visible label of a field without one (visibleLabelOf), placeholder,
 * accessible name... (numbers left out: usually data). A table row: what it is a row of (rowEntityOf).
 */
// words that say nothing about which element it is (framework / markup words), left out of context names
const NAME_GENERIC = new Set(['js', 'product', 'attribute', 'attr', 'item', 'items', 'btn', 'button', 'link', 'value', 'wrapper', 'container',
  'el', 'element', 'component', 'is', 'has', 'text', 'label', 'control', 'form', 'field', 'custom', 'check', 'input', 'ui', 'the', 'and', 'of', 'for']);
/**
 * Up to two words saying what a nameless or numeric element is about, from its id, data-* values, classes, or the
 * label-like text before it: product-size-attribute-7 -> "size", grand-total-sum -> "grand total", minicart-quantity
 * -> "minicart quantity". Words with digits and NAME_GENERIC words are left out.
 */
function contextWordsOf(p) {
  const meaningful = (s) => nameWords(s).map((w) => w.toLowerCase()).filter((w) => !/\d/.test(w) && w.length > 1 && !NAME_GENERIC.has(w));
  const dataValues = Object.entries(p.attributes || {})
    .filter(([k, v]) => k.startsWith('data-') && typeof v === 'string' && v.length <= 40 && !/^data-(datalayer|target|href|url|src|track)/.test(k))
    .map(([, v]) => v);
  for (const src of [p.id, ...dataValues, ...(p.classes || [])]) {
    const w = meaningful(src);
    if (w.length) return w.slice(0, 2);
  }
  if (typeof p.nearbyText === 'string' && p.nearbyText.length <= 40) return meaningful(p.nearbyText.replace(/\([^)]*\)/g, '')).slice(0, 2);
  return [];
}
/**
 * Element name: its label, aria-label, visible label, placeholder, accessible name, name, stable id or short text -
 * the first one there. Numbers are data, so they are left out; an element named only by a number (a size "7", a
 * count "1", a total "$201.45") is named by its context instead (size 7, minicart quantity, grand total), with the
 * number kept only when its id / data-* value holds it too (an option of a set). Without any of these: title, alt,
 * the first words of a long text, the first class, the tag.
 */
function elementNameOf(p) {
  if (p.customName) return p.customName;
  if (p.role === 'row' && rowEntityOf(p)) return rowEntityOf(p);
  const shortText = p.text && p.text.length <= 40 ? p.text : '';
  const stableId = (p.selectors || []).some((s) => s.kind === 'id') ? p.id : undefined;
  const noDigits = (raw) => nameWords(raw).filter((w) => !/^\d+$/.test(w)).slice(0, 4).join(' ');
  const first = p.label || (p.attributes && p.attributes['aria-label']) || visibleLabelOf(p) || p.placeholder || p.accessibleName || p.name || stableId || shortText;
  if (first) {
    const named = noDigits(first);
    if (named) return named;
    const ctx = contextWordsOf(p); // named by a number only
    if (ctx.length) {
      const num = (String(first).match(/\d+(?:[.,]\d+)?/) || [''])[0];
      const own = num && [p.id, ...Object.entries(p.attributes || {}).filter(([k]) => k.startsWith('data-')).map(([, v]) => v)]
        .some((v) => typeof v === 'string' && new RegExp(`(^|[^\\d])${num.replace('.', '\\.')}($|[^\\d])`).test(v));
      return [...ctx, own && num.length <= 4 ? num.replace(/[.,]/, ' ') : ''].filter(Boolean).join(' ');
    }
  }
  const longText = p.text && p.text.length > 40 ? noDigits(p.text) : '';
  return noDigits(p.title || p.alt || longText || (p.classes && p.classes[0]) || p.tag) || p.tag;
}
/** Locator key, e.g. searchInput, placeOrderButton. */
function elementKeyOf(p) {
  if (p.customName) return toIdent(p.customName, 'element');
  const base = elementNameOf(p);
  const suffix = elementSuffixOf(p);
  const already = suffix && (nameWords(base).pop() || '').toLowerCase() === suffix.toLowerCase();
  return toIdent(already ? base : `${base} ${suffix}`, 'element');
}
/** Page name from the URL: the last path segment that is not an id / number, in PascalCase ('' when none). */
function pageNameOf(url) {
  try {
    const segs = new URL(url).pathname.split('/').filter((s) => s && !/\d/.test(s) && s.length <= 40);
    return segs.length ? toPascal(segs[segs.length - 1]) : '';
  } catch { return ''; }
}


const pad2 = (n) => String(n).padStart(2, '0');
/** "2026-09-24 15:45:03 (UTC+05:30)" - local time with its offset. */
function localTime(iso) {
  const d = new Date(iso);
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? '+' : '-';
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}` +
    ` (UTC${sign}${pad2(Math.floor(Math.abs(off) / 60))}:${pad2(Math.abs(off) % 60)})`;
}
const fileStamp = (d) => `${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}-${pad2(d.getHours())}${pad2(d.getMinutes())}${pad2(d.getSeconds())}`;
const fileSlug = (text, fallback) => String(text || fallback).replace(/[^\w-]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase() || fallback;

function buildScan({ result, app, page, build, role, recorderVersion, now = new Date() }) {
  const taken = new Set();
  const elements = result.elements.map((p) => {
    let key = elementKeyOf(p);
    for (let i = 2; taken.has(key); i++) key = `${elementKeyOf(p)}${i}`;
    taken.add(key);
    return { key, element: p };
  });
  const pageName = page || pageNameOf(result.url) || 'Home';
  const scan = {
    '//': `Recorder ${recorderVersion} page scan - ${localTime(now.toISOString())}`,
    version: 1,
    tool: 'recorder-scan',
    meta: { app, page: pageName, build, role: role || undefined, url: result.url, title: result.title, scannedAt: now.toISOString(), recorderVersion,
      elements: elements.length, static: elements.filter((e) => e.element.renderingType === 'static').length, found: result.found,
      truncated: result.truncated || undefined, ms: result.ms },
    elements,
    '//end': `${elements.length} element(s)`,
  };
  const name = [fileSlug(pageName, 'page'), fileSlug(build, 'build'), role ? fileSlug(role, 'role') : ''].filter(Boolean).join('.') + '.scan.json';
  return { name, scan };
}

  self.__agentScanFile = { buildScan, elementKeyOf, elementNameOf, pageNameOf };
})();
