// Element profile and locator candidates: pure DOM code shared by the recorder (content.js), the Find Object and the
// framework (capture hook, candidate profiles), so a fingerprint means the same thing whichever tool wrote it.
// No chrome.* APIs, no listeners, no recording state. Loaded after vendor/playwright-aria.js (self.__pwAria) and before
// content.js; the framework injects both into any frame and calls self.__recProfile.describe(el).
// In Node (require) only the pure helpers are exported: isDynamicId, stableIdSuffix, keySource.
(() => {
  const G = typeof self !== 'undefined' ? self : globalThis;
  if (G.__recProfile) return; // idempotent: the framework may inject it again
  const escapeRegExp = (s) => String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); // same as Playwright's escapeRegExp

  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const q = (s) => JSON.stringify(norm(s));

  // ---------------------------------------------------------------- element profile
  function randomPieces(id) {
    const parts = id.split(/[-_]+/);
    return parts.length >= 3 && parts.every((t) => t.length >= 5 && t.length <= 8 && /^[a-z0-9]+$/i.test(t)) &&
      parts.filter((t) => /\d/.test(t) && /[a-z]/i.test(t)).length >= 2;
  }

  function isDynamicId(id) {
    return /\d{4,}/.test(id) || /^:r\w*:$/.test(id) || /(autoid|uuid|guid|gwt-uid|ext-gen|ember\d)/i.test(id) ||
      /[0-9a-f]{8,}/i.test(id) || id.length > 40 ||
      // generated tokens mix cases and scatter digits between letters, e.g. CardInstancedCDieXTW1CFjRN07U7gacg,
      // tsuid_-q60ate4KvSrhvcPytCu6Ao_35 (a trailing digit like btnSaveOrder2 is not enough)
      id.split(/[-_.:]+/).some((t) => t.length >= 12 && /[a-z]/.test(t) && /[A-Z]/.test(t) &&
        (t.match(/[a-z](?=\d+[a-z])/gi) || []).length >= 2) ||
      // several short letter+digit pieces, e.g. te0pui-tjhw4p-uaib7x-bjd700 (a product id like amzn1.asin.B004YAVF8I has two)
      id.split(/[-_.:]+/).filter((t) => t.length >= 5 && /\d/.test(t) && /[a-z]/i.test(t)).length >= 3 ||
      // 3+ pieces of 5-8 letters/digits, 2+ of them mixing both, e.g. d3azme-9jwdzk-pqhfly-syqhyq (order-summary-button has none)
      randomPieces(id) ||
      // framework counters that depend on creation order: SAP UI5 __button3 / __xmlview0--x, JSF j_idt23,
      // ExtJS ext-comp-1012, jQuery UI ui-id-5, Angular Material mat-input-3, Dojo dijit_4, YUI yui_3
      /^__[a-z]+\d+/i.test(id) || /(^|[^a-z])j_idt?\d+/i.test(id) || /^ext-[a-z]+-?\d+/i.test(id) ||
      /^ui-id-\d+/.test(id) || /^mat-[a-z-]+-\d+$/.test(id) || /^(dijit|yui)_/.test(id);
  }

  /**
   * SAP UI5 / Fiori ids are "<generated prefix>--<stable local id>" (e.g. __xmlview0--saveBtn,
   * application-PurchaseOrder-manage-component---object--saveBtn): the part after the last "--" is stable.
   */
  function stableIdSuffix(id) {
    const i = id.lastIndexOf('--');
    if (i < 0) return '';
    const tail = id.slice(i + 2);
    return tail.length >= 3 && !isDynamicId(tail) ? tail : '';
  }

  // classes that reflect the element's current state, not what it is (they differ between recording and replay):
  // state words (also as a suffix: nav-active, tab--visited), any is-* class, and modifier-only classes (--visited)
  const STATE_CLASS = /^(is-|has-)?(active|selected|open|opened|closed|expanded|collapsed|focus|focused|focus-visible|hover|hovered|pressed|disabled|enabled|checked|current|visible|hidden|show|shown|in|fade|loading|loaded|error|invalid|valid|dirty|pristine|touched|untouched|highlighted|empty|filled|visited)$|^is-|^--/i;
  // styling utility classes (Tailwind, Bootstrap utilities) describe looks, not identity, and change with redesigns:
  // "<utility prefix>-<size | colour | keyword>" (mt-3, text-gray-500, col-md-6, d-flex), variants (md:flex, hover:x),
  // arbitrary values (w-[120px], w-1/2) and single-word utilities (flex, hidden, sr-only). "order-summary" is kept.
  const UTILITY_PREFIX = '-?(?:[mp][trblxyse]?|w|h|min-w|max-w|min-h|max-h|size|text|bg|border|border-[trblxy]|ring|shadow|rounded|' +
    'font|leading|tracking|gap|gap-x|gap-y|space-x|space-y|justify|justify-content|items|align-items|content|self|align-self|' +
    'place|order|col|row|z|top|left|right|bottom|inset|opacity|overflow|overflow-x|overflow-y|cursor|transition|duration|ease|' +
    'delay|animate|scale|rotate|translate-x|translate-y|origin|fill|stroke|object|align|whitespace|break|line-clamp|decoration|' +
    'outline|divide|grid-cols|grid-rows|col-span|row-span|basis|grow|shrink|flex|d|fs|fw|lh|g|gx|gy|float|position|offset|' +
    'mt|mb|ml|mr|mx|my|pt|pb|pl|pr|px|py|ms|me|ps|pe)';
  const UTILITY_VALUE = '(?:(?:sm|md|lg|xl|xxl|2xl)-)?(?:-?\\d+(?:\\.\\d+)?|px|auto|full|screen|min|max|fit|none|xs|sm|md|lg|xl|\\dxl|' +
    'tight|snug|normal|relaxed|loose|wide|wider|widest|thin|extralight|light|medium|semibold|bold|extrabold|black|center|' +
    'left|right|justify|start|end|between|around|evenly|stretch|baseline|hidden|visible|scroll|clip|wrap|nowrap|col|row|' +
    'col-reverse|row-reverse|block|inline|inline-block|inline-flex|flex|table|grid|contents|white|transparent|current|inherit|pointer|' +
    'default|(?:slate|gray|grey|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|' +
    'violet|purple|fuchsia|pink|rose|primary|secondary|success|danger|warning|info|light|dark|muted|body)(?:-\\d+)?)';
  const UTILITY_CLASS = new RegExp(`^${UTILITY_PREFIX}-${UTILITY_VALUE}$`);
  const UTILITY_WORD = /^(flex|grid|block|inline|inline-block|inline-flex|hidden|contents|static|fixed|absolute|relative|sticky|truncate|underline|uppercase|lowercase|capitalize|italic|sr-only|visually-hidden|container|container-fluid|clearfix|invisible|shadow|rounded|border|grow|shrink|row)$/;

  function stableClasses(el) {
    return [...el.classList].filter((c) => !/\d{3,}/.test(c) && !/^(css|sc|jsx|emotion|svelte)-/.test(c) && !/__[\w-]{5}$/.test(c) && c.length <= 30 &&
      !STATE_CLASS.test(c) && !/^ng-/.test(c) && // Angular form state: ng-valid, ng-dirty, ng-touched
      !/[-_](active|selected|open|opened|expanded|collapsed|focus|focused|hover|hovered|pressed|disabled|checked|current|visible|hidden|loading|error|invalid|visited)$/i.test(c) &&
      !/^(Mui|mat-mdc|mdc|sapM|sapUi)[\w-]*(Focus|Focused|Selected|Active|Disabled|Checked|Expanded|Hover|Pressed)\b/.test(c) &&
      !/[:[\]/]/.test(c) && !UTILITY_CLASS.test(c) && !UTILITY_WORD.test(c));
  }

  // Role, accessible name and ARIA states come from Playwright's own code (vendor/playwright-aria.js, loaded before
  // this file), so the recorded role + name are exactly what getByRole matches at run time.
  const A = G.__pwAria || {};
  const ariaRole = (el) => {
    const r = A.getAriaRole(el);
    return r && !['none', 'presentation', 'generic'].includes(r) ? r : '';
  };
  const ariaName = (el) => A.normalizeWhiteSpace(A.getElementAccessibleNameText(el, false));

  /** ARIA states Playwright's getByRole can filter on (only the ones that apply to the element's role). */
  function ariaStates(el, role) {
    const s = {};
    const description = A.getElementAccessibleDescription(el, false).text;
    if (description) s.description = description;
    if (A.kAriaCheckedRoles.includes(role)) s.checked = A.getAriaChecked(el);
    if (A.kAriaPressedRoles.includes(role)) s.pressed = A.getAriaPressed(el);
    const expanded = A.getAriaExpanded(el);
    if (expanded !== undefined) s.expanded = expanded;
    if (A.kAriaLevelRoles.includes(role) && A.getAriaLevel(el)) s.level = A.getAriaLevel(el);
    if (A.kAriaSelectedRoles.includes(role)) s.selected = A.getAriaSelected(el);
    if (A.getAriaDisabled(el)) s.disabled = true;
    return s;
  }

  // Tags that can have a role without a role attribute (Playwright's kImplicitRoleByTagName, roleUtils.ts). Any other
  // element can only get that role from its role attribute, so only [role] + these tags need their role computed.
  const IMPLICIT_ROLE_TAGS = {
    button: 'button,input', link: 'a,area', checkbox: 'input', radio: 'input', textbox: 'input,textarea',
    searchbox: 'input', spinbutton: 'input', slider: 'input', combobox: 'input,select', listbox: 'select,datalist',
    option: 'option', heading: 'h1,h2,h3,h4,h5,h6', img: 'img,svg', presentation: 'img', listitem: 'li', list: 'ul,ol,menu',
    cell: 'td', gridcell: 'td', columnheader: 'th', rowheader: 'th', row: 'tr', rowgroup: 'tbody,thead,tfoot',
    table: 'table', group: 'details,fieldset,optgroup', article: 'article', complementary: 'aside',
    blockquote: 'blockquote', caption: 'caption', code: 'code', definition: 'dd', deletion: 'del', term: 'dfn,dt',
    dialog: 'dialog', emphasis: 'em', figure: 'figure', contentinfo: 'footer', form: 'form', banner: 'header',
    separator: 'hr', document: 'html', insertion: 'ins', main: 'main', mark: 'mark', math: 'math', meter: 'meter',
    navigation: 'nav', paragraph: 'p', progressbar: 'progress', search: 'search', region: 'section', status: 'output',
    strong: 'strong', subscript: 'sub', superscript: 'sup', time: 'time',
  };

  /** Elements with this ARIA role in the page (document + open shadow roots), built once per recorded action. */
  function roleElements(role) {
    if (act.roles.has(role)) return act.roles.get(role);
    const { roots, elements } = scan();
    if (!elements) return null;
    const selector = IMPLICIT_ROLE_TAGS[role] ? `[role],${IMPLICIT_ROLE_TAGS[role]}` : '[role]';
    const list = [];
    for (const root of roots) {
      const found = root.querySelectorAll(selector);
      for (let i = 0; i < found.length; i++) {
        if ((i & 255) === 0 && overBudget()) return null;
        if (ariaRole(found[i]) === role) list.push(found[i]);
      }
    }
    act.roles.set(role, list);
    return list;
  }

  /** Descendants of scope, including those inside open shadow roots (scope itself excluded). */
  function descendants(scope) {
    const out = [];
    const visit = (root) => {
      for (const e of root.querySelectorAll('*')) { out.push(e); if (e.shadowRoot) visit(e.shadowRoot); }
    };
    visit(scope);
    if (scope.shadowRoot) visit(scope.shadowRoot);
    return out;
  }

  /**
   * How many elements getByRole(role, { name, exact }) would match inside scope (same rules as Playwright's
   * role engine: role, not hidden for ARIA, whitespace-normalised name; exact = case-sensitive equality,
   * otherwise case-insensitive substring). Only "none / one / more" matters, so it stops at the second match (2).
   * 0 = the target itself is not matched; null = not checked (time budget used up, or page too large).
   */
  function countRole(scope, role, name, exact, target) {
    act.checks++;
    const list = scope === document ? roleElements(role) : descendants(scope);
    if (!list) { act.skipped++; return null; }
    const want = exact ? name : name.toLowerCase();
    let count = 0;
    let hasTarget = false;
    for (let i = 0; i < list.length; i++) {
      if ((i & 63) === 0 && overBudget()) { act.skipped++; return null; }
      const e = list[i];
      if (scope !== document && ariaRole(e) !== role) continue;
      const n = ariaName(e);
      if (exact ? n !== want : !n.toLowerCase().includes(want)) continue;
      if (A.isElementHiddenForAria(e)) continue;
      if (e === target) hasTarget = true;
      if (++count > 1) return 2;
    }
    return hasTarget ? count : 0;
  }

  /**
   * Longest part of a name between standalone numbers, so counts don't end up in locators:
   * "Proceed to Buy (3 items)" -> "Proceed to Buy", "1-16 of over 30,000 results for x" -> "results for x".
   * Numbers glued to words (1st, 2Yrs) are kept.
   */
  function numberFreeText(name) {
    const parts = name.split(/(?:^|[\s([])\d[\d,.:/-]*(?=$|[\s)\],])/);
    if (parts.length < 2) return '';
    const longest = parts
      .map((s) => s.replace(/^[\s)\],.:;|–-]+|[\s([,.:;|–-]+$/g, ''))
      .filter((s) => s.length >= 6)
      .sort((a, b) => b.length - a.length)[0] || '';
    return longest.length > 80 ? longest.slice(0, 80).replace(/\s+\S*$/, '') : longest;
  }

  /** getByRole(role, { name, exact }) as a public Playwright selector string. */
  const roleSelector = (role, o) => (o.exact
    ? `role=${role}[name=${q(o.text)}s]`
    : `role=${role}[name=/${A.escapeRegExp(o.text).replace(/\//g, '\\/')}/i]`);

  /** A label's own text: a label wrapping its field would otherwise include the field's text (all options of a select). */
  function labelOwnText(l) {
    if (!l.querySelector('input,select,textarea,button')) return l.innerText;
    const c = l.cloneNode(true);
    c.querySelectorAll('input,select,textarea,button').forEach((n) => n.remove());
    return c.textContent;
  }

  function labelText(el) {
    if (el.labels && el.labels.length) return norm([...el.labels].map(labelOwnText).join(' '));
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const root = el.getRootNode();
      return norm(by.split(/\s+/).map((id) => {
        const n = root.getElementById ? root.getElementById(id) : document.getElementById(id);
        return n ? n.innerText : '';
      }).join(' '));
    }
    return '';
  }

  /** Closest short text before the element (its visual label), useful for fuzzy re-identification. */
  function nearbyText(el) {
    let n = el;
    for (let depth = 0; n && depth < 4; depth++, n = n.parentElement) {
      let s = n.previousElementSibling;
      for (let i = 0; s && i < 3; i++, s = s.previousElementSibling) {
        const t = norm(s.innerText);
        if (t && t.length <= 60) return t;
      }
    }
    return '';
  }

  // ---------------------------------------------------------------- stable attributes and anchors
  const TESTID_ATTRS = ['data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-cy', 'data-automation-id'];
  const SEMANTIC_DATA = /(^|-)(id|key|name|asin|sku|item|itemid|action|feature|selector|component|field|type|value|row|col|column|index)(-|$)/;
  /**
   * data-* attributes that describe the element's current state or an amount, never what the element is: a price, a
   * total, a quantity, stock / availability, a status. They change with the test data or with the user's own actions
   * (data-availability-status="NOT_AVAILABLE" until a size is picked), so they are never used in a locator.
   */
  const VOLATILE_DATA = /(^|-)(price|prices|total|totals|subtotal|amount|cost|qty|quantity|count|stock|inventory|availability|available|status|state|selected|checked|active|expanded|loading|rating|discount|tax|balance)(-|$)/;
  /** A money amount or decimal number ("41.97", "$201.45", "1,299.00"): test data, not identity. */
  const MONEY_VALUE = /^[-+]?(?:[$€£¥₹]\s?)?\d[\d,]*\.\d+$|^[$€£¥₹]\s?\d/;

  /** data-* attributes whose values look meaningful and stable (not tracking tokens, ids per session, markup). */
  function stableDataAttrs(el) {
    if (!act) return findDataAttrs(el);
    if (!act.dataAttrs.has(el)) act.dataAttrs.set(el, findDataAttrs(el));
    return act.dataAttrs.get(el);
  }
  function findDataAttrs(el) {
    return classifyDataAttrs(el).filter((a) => a.stable);
  }
  /**
   * data-* attributes usable in a locator. stable: meaningful name or wordy value, not generated-looking.
   * The others - generated-looking values (random tokens, long tracking ids) and values under names without meaning -
   * are kept as lowest-priority locators (lowDataAttrs): some are genuine, many change on every page load.
   * Never usable: empty, long (> 60), markup / URLs, booleans, 1-2 digit numbers, state / amount attributes
   * (VOLATILE_DATA) and money or decimal values (MONEY_VALUE).
   */
  function classifyDataAttrs(el) {
    const out = [];
    for (const a of el.attributes) {
      if (!a.name.startsWith('data-') || TESTID_ATTRS.includes(a.name)) continue;
      const v = a.value.trim();
      if (!v || v.length > 60 || /[<>{}]|:\/\//.test(v) || /^(true|false|\d{1,2})$/i.test(v)) continue;
      if (VOLATILE_DATA.test(a.name.slice(5)) || MONEY_VALUE.test(v)) continue;
      const random = /[A-Za-z0-9]{24,}/.test(v) || isDynamicId(v); // long unbroken tokens are tracking ids
      const semantic = SEMANTIC_DATA.test(a.name.slice(5));
      const wordy = /[-_ .]/.test(v) || /^[a-z]{3,}$/.test(v); // e.g. proceed-to-checkout-action, decrement
      out.push({ name: a.name, value: v, semantic, random, stable: !random && (semantic || wordy) });
    }
    return out.sort((x, y) => Number(y.semantic) - Number(x.semantic));
  }
  function lowDataAttrs(el) {
    if (!act) return classifyDataAttrs(el).filter((a) => !a.stable);
    if (!act.lowData.has(el)) act.lowData.set(el, classifyDataAttrs(el).filter((a) => !a.stable));
    return act.lowData.get(el);
  }
  /** Lowest-priority anchor: a generated-looking id or a non-stable data-* value that is unique in its root. */
  function lowAnchorFor(n, root) {
    const tries = [];
    if (n.id && isDynamicId(n.id)) tries.push('#' + CSS.escape(n.id));
    for (const a of lowDataAttrs(n)) tries.push(`[${a.name}=${q(a.value)}]`);
    for (const sel of tries) {
      try { if (root.querySelectorAll(sel).length === 1) return sel; } catch { /* next */ }
    }
    return null;
  }

  /** Selector that identifies an ancestor on its own: a stable id, or a data-* attribute unique in the document. */
  function anchorFor(n, root) {
    if (!act) return findAnchor(n, root);
    if (!act.anchors.has(n)) act.anchors.set(n, findAnchor(n, root)); // asked for by the CSS path, row anchor and role scope
    return act.anchors.get(n);
  }
  function findAnchor(n, root) {
    if (n.id && !isDynamicId(n.id)) return '#' + CSS.escape(n.id);
    if (n.id && stableIdSuffix(n.id)) {
      const sel = `[id$=${q('--' + stableIdSuffix(n.id))}]`;
      try { if (root.querySelectorAll(sel).length === 1) return sel; } catch { /* next */ }
    }
    for (const a of stableDataAttrs(n)) {
      const sel = `[${a.name}=${q(a.value)}]`;
      try { if (root.querySelectorAll(sel).length === 1) return sel; } catch { /* invalid selector */ }
    }
    return null;
  }

  function classSelector(el) {
    const cls = stableClasses(el).slice(0, 2);
    return cls.length ? el.tagName.toLowerCase() + cls.map((c) => '.' + CSS.escape(c)).join('') : '';
  }

  /** Nearest-anchor + short local selector, e.g. [data-asin="B0F6CXR97M"] [data-action="a-stepper-decrement"]. */
  function anchoredSelector(el, root, low = false) {
    const tag = el.tagName.toLowerCase();
    const locals = stableDataAttrs(el).map((a) => `[${a.name}=${q(a.value)}]`);
    const nameAttr = el.getAttribute('name');
    if (nameAttr && !isDynamicId(nameAttr)) locals.push(`${tag}[name=${q(nameAttr)}]`);
    if (classSelector(el)) locals.push(classSelector(el));
    if (el.parentElement && classSelector(el.parentElement)) locals.push(`${classSelector(el.parentElement)} > ${tag}`);
    locals.push(tag);
    for (let n = el.parentElement, depth = 0; n && depth < 10; n = n.parentElement, depth++) {
      if (overBudget()) { act.skipped++; return ''; }
      const anchor = low ? lowAnchorFor(n, root) : anchorFor(n, root);
      if (!anchor) continue;
      for (const local of locals) {
        const sel = `${anchor} ${local}`;
        try { if (root.querySelectorAll(sel).length === 1 && root.querySelector(sel) === el) return sel; } catch { /* next */ }
      }
    }
    return '';
  }

  /**
   * Text for name-based selectors that survives changing data: cut before the first standalone number
   * ("Proceed to Buy (3 items)" -> "Proceed to Buy") and limit to ~50 chars (Playwright role/has-text match substrings).
   * volatile = the name starts with a number, so it is kept only as a last resort.
   */
  function selectorName(name) {
    const full = norm(name);
    let s = full;
    let volatile = false;
    const m = s.match(/(^|[\s(])\(?\d[\d,.-]*(?=[\s)]|$)/);
    if (m) {
      const prefix = s.slice(0, m.index).replace(/[\s,:;(|-]+$/, '');
      if (prefix.length >= 3) s = prefix; else volatile = true;
    }
    if (s.length > 50) s = s.slice(0, 50).replace(/\s+\S*$/, '');
    return { name: s, partial: s !== full, volatile };
  }

  // ---------------------------------------------------------------- per-action work
  // Everything a recorded action needs from the page is computed once and shared by all its locator candidates: the
  // page scan, Playwright's text cache, ancestor anchors, data-* filters, selector counts and per-role element lists.
  // Uniqueness checks stop at the second match, and after BUDGET_MS the remaining checks are skipped so a huge page
  // never freezes the click: those candidates are kept as unverified (unique: null) and ranked after verified ones.
  // Each profile carries perf { ms, checks, skipped, elements } so slow pages show up in real recordings.
  const BUDGET_MS = 250;
  const MAX_SCAN = 200000; // elements; beyond this the role and getBy* checks are not attempted at all
  const MAX_TEXT_SCAN = 30000; // elements; beyond this getByText is not checked (about 0.3 s per check at 50,000)
  let act = null; // { deadline, checks, skipped, scan, anchors, dataAttrs, counts, roles, labelled, withAttr, labels }
  let textCache = null;
  const overBudget = () => performance.now() > act.deadline;

  // Playwright's CSS and getBy* engines pierce open shadow roots, so uniqueness is counted over the document and every
  // open shadow root.
  function scan() {
    if (act.scan) return act.scan;
    const roots = [document];
    const elements = [];
    let tooLarge = false;
    const visit = (root) => {
      for (const e of root.querySelectorAll('*')) {
        if (elements.length > MAX_SCAN) { tooLarge = true; return; }
        elements.push(e);
        if (e.shadowRoot) { roots.push(e.shadowRoot); visit(e.shadowRoot); }
      }
    };
    visit(document);
    act.scan = { roots, elements: tooLarge ? null : elements, size: elements.length };
    return act.scan;
  }

  /** Matches of a CSS selector as Playwright counts them (document + open shadow roots). */
  function cssCount(selector) {
    if (!act.counts.has(selector)) {
      act.checks++;
      act.counts.set(selector, selector.includes(' >> ') ? chainCount(selector) : scan().roots.reduce((n, r) => n + r.querySelectorAll(selector).length, 0));
    }
    return act.counts.get(selector);
  }

  /** Matches of "a >> b >> c" (each part searched inside the previous match, including its shadow root). */
  function chainCount(selector) {
    let scopes = null;
    for (const part of selector.split(' >> ')) {
      const next = [];
      if (!scopes) scan().roots.forEach((r) => next.push(...r.querySelectorAll(part)));
      else for (const s of scopes) next.push(...s.querySelectorAll(part), ...(s.shadowRoot ? s.shadowRoot.querySelectorAll(part) : []));
      scopes = next;
    }
    return scopes ? scopes.length : 0;
  }

  /**
   * How many elements a getBy* locator matches, following Playwright's engines (injectedScript.ts):
   *   text  - getByText: elements whose own text matches ("self"), lax matching skips inside non-matching ancestors
   *   label - getByLabel: elements whose labels / aria-labelledby / aria-label match
   *   attr  - getByPlaceholder / getByAltText / getByTitle: the attribute matches
   * exact: case-sensitive whole value; otherwise case-insensitive substring. Stops at the second match (2); 0 when
   * the target itself is not matched, null when not checked (time budget used up, or page too large).
   */
  function countGetBy(kind, attr, text, exact, target) {
    act.checks++;
    const all = scan().elements;
    // getByText first computes the text of the whole document in one go, which the time budget cannot interrupt
    if (!all || (kind === 'text' && all.length > MAX_TEXT_SCAN)) { act.skipped++; return null; }
    // label / attribute engines can only match elements that have labels / the attribute: only those are tested
    const elements = kind === 'label' ? labelled() : kind === 'attr' ? withAttr(attr) : all;
    let count = 0;
    let hasTarget = false;
    let test;
    if (kind === 'attr') {
      const matcher = A.createAttributeMatcher({ value: text, caseSensitive: exact });
      test = (e) => matcher(e.getAttribute(attr));
    } else {
      const { matcher, kind: matchKind } = A.createTextMatcher(A.escapeForTextSelector(text, exact), true);
      if (kind === 'label') {
        test = (e) => labelsOf(e).some((l) => matcher(l));
      } else {
        let lastNoMatch = null;
        test = (e) => {
          if (matchKind === 'lax' && lastNoMatch && lastNoMatch.contains(e)) return false;
          const m = A.elementMatchesText(textCache, e, matcher);
          if (m === 'none') lastNoMatch = e;
          return m === 'self';
        };
      }
    }
    for (let i = 0; i < elements.length; i++) {
      if ((i & 255) === 0 && overBudget()) { act.skipped++; return null; }
      if (!test(elements[i])) continue;
      if (elements[i] === target) hasTarget = true;
      if (++count > 1) return 2;
    }
    return hasTarget ? count : 0;
  }

  const queryAll = (selector) => scan().roots.flatMap((r) => [...r.querySelectorAll(selector)]);
  // Playwright's getElementLabels returns labels only for aria-labelledby / aria-label and these form elements
  const LABELLED = '[aria-labelledby],[aria-label],button,meter,output,progress,select,textarea,input';
  function labelled() {
    if (!act.labelled) act.labelled = queryAll(LABELLED);
    return act.labelled;
  }
  function withAttr(attr) {
    if (!act.withAttr.has(attr)) act.withAttr.set(attr, queryAll(`[${CSS.escape(attr)}]`));
    return act.withAttr.get(attr);
  }
  function labelsOf(e) {
    if (!act.labels.has(e)) act.labels.set(e, A.getElementLabels(textCache, e));
    return act.labels.get(e);
  }

  /** getBy* locators in Playwright's own selector syntax (what page.getByText(...) etc. produce). */
  const getBySelector = (kind, attr, o) => (kind === 'text' ? `internal:text=${A.escapeForTextSelector(o.text, o.exact)}`
    : kind === 'label' ? `internal:label=${A.escapeForTextSelector(o.text, o.exact)}`
      : `internal:attr=[${attr}=${A.escapeForAttributeSelector(o.text, o.exact)}]`);

  /** Exact value, codegen's text alternatives and our number-free alternative, cheapest (codegen score) first. */
  function textOptions(value, baseScore) {
    const options = [{ text: value, exact: true, score: baseScore + 5 },
      ...A.suitableTextAlternatives(value).map((a) => ({ text: a.text, exact: false, score: baseScore - a.scoreBonus }))];
    const numberFree = numberFreeText(value);
    if (numberFree && numberFree !== value) options.push({ text: numberFree, exact: false, score: baseScore - 3 });
    for (const o of options) o.score += Math.min(10, (o.text.length / 10) | 0);
    return options.sort((a, b) => a.score - b.score);
  }

  /**
   * getByLabel / getByPlaceholder / getByAltText / getByText / getByTitle candidates (codegen scores 140/120/160/180/200):
   * the best unique option of each kind is added, and recorded in p.getBy for the importer / healing.
   */
  function addGetByCandidates(el, p, add) {
    const kinds = [];
    const labels = A.getElementLabels(textCache, el).map((l) => l.normalized).filter(Boolean);
    if (labels.length) kinds.push({ kind: 'label', value: labels[0], score: 140, api: 'getByLabel' });
    if ((el.nodeName === 'INPUT' || el.nodeName === 'TEXTAREA') && el.placeholder) kinds.push({ kind: 'attr', attr: 'placeholder', value: el.placeholder, score: 120, api: 'getByPlaceholder' });
    if (['IMG', 'AREA', 'INPUT', 'APPLET'].includes(el.nodeName) && el.getAttribute('alt')) kinds.push({ kind: 'attr', attr: 'alt', value: el.getAttribute('alt'), score: 160, api: 'getByAltText' });
    // text: not for dropdowns (codegen skips them) nor fields (their text is the typed value)
    const text = el.nodeName === 'SELECT' || isTextLike(el) || isSensitive(el) ? '' : A.elementText(textCache, el).normalized;
    if (text && text.length <= 200) kinds.push({ kind: 'text', value: text, score: 180, api: 'getByText' });
    if (el.getAttribute('title')) kinds.push({ kind: 'attr', attr: 'title', value: el.getAttribute('title'), score: 200, api: 'getByTitle' });
    for (const k of kinds.sort((a, b) => a.score - b.score)) {
      const value = A.normalizeWhiteSpace(k.value);
      for (const o of textOptions(value, k.score)) {
        const n = countGetBy(k.kind, k.attr, o.text, o.exact, el);
        if (n !== 1 && n !== null) continue;
        add(getBySelector(k.kind, k.attr, o), k.api, () => (n === null ? null : true));
        p.getBy = { ...(p.getBy || {}), [k.api]: { text: o.text, exact: o.exact } };
        break;
      }
    }
  }

  // ---------------------------------------------------------------- field found by its visible label
  const FIELD_SEL = 'input,textarea,select,[role=textbox],[role=combobox],[contenteditable="true"],[contenteditable=""]';
  const LABEL_LIKE = 'label,legend,[class*="label" i]';

  /**
   * A form field without an id, a name or a label linked to it (<label for>, aria-labelledby, aria-label) is often
   * shown next to a label that only looks like one: <div class="oxd-input-group"><label>Employee Name</label> ...
   * <input placeholder="Type for hints..."></div>. The field is found through the smallest container (with a stable
   * class, up to 5 levels up) holding exactly one such label and this field:
   *   div.oxd-input-group:has(label:text-is("Employee Name")) input
   * Kept only when it matches this field alone (every container like it with that label text counted).
   */
  function addVisibleLabelCandidate(el, p, add) {
    if (!el.matches(FIELD_SEL) || (el.nodeName === 'INPUT' && ['hidden', 'button', 'submit', 'reset', 'image', 'checkbox', 'radio'].includes(el.type))) return;
    if (labelText(el) || el.getAttribute('aria-label') || (p.id && !isDynamicId(p.id)) || (p.name && !isDynamicId(p.name))) return;
    const root = el.getRootNode();
    if (root !== document) return; // inside shadow DOM: the CSS path chain covers it
    const tag = el.tagName.toLowerCase();
    for (let n = el.parentElement, depth = 0; n && n !== document.body && depth < 5; n = n.parentElement, depth++) {
      if (overBudget()) { act.skipped++; return; }
      let labels = [...n.querySelectorAll(LABEL_LIKE)].filter((l) => !l.contains(el) && !l.querySelector(FIELD_SEL));
      labels = labels.filter((l) => !labels.some((o) => o !== l && l.contains(o))); // the label, not its wrapper
      if (!labels.length) continue;
      const text = labels.length === 1 ? norm(labels[0].textContent) : '';
      if (!text || text.length > 60) return; // several labels in the smallest container: which one is this field's is unclear
      const container = classSelector(n);
      const labelSel = /^(LABEL|LEGEND)$/.test(labels[0].tagName) ? labels[0].tagName.toLowerCase() : classSelector(labels[0]);
      if (!container || !labelSel) continue;
      // the winning container/label/text combination, kept even if this candidate turns out not to be unique: nothing
      // else in the profile records this search (nearbyText is a different, weaker heuristic)
      p.labelNear = { text, container: { tag: n.tagName.toLowerCase(), classes: stableClasses(n) }, label: { tag: labels[0].tagName.toLowerCase(), classes: stableClasses(labels[0]) } };
      const selector = `${container}:has(${labelSel}:text-is(${JSON.stringify(text)})) ${tag}`;
      add(selector, 'label-near', () => {
        const found = new Set();
        const boxes = document.querySelectorAll(container);
        for (let i = 0; i < boxes.length; i++) {
          if ((i & 63) === 0 && overBudget()) return null;
          if (![...boxes[i].querySelectorAll(labelSel)].some((l) => norm(l.textContent) === text)) continue;
          for (const f of boxes[i].querySelectorAll(tag)) found.add(f);
          if (found.size > 1) return false;
        }
        return found.size === 1 && found.has(el);
      });
      return;
    }
  }

  /** Link target without query string and tracking segments, e.g. a[href*="/Some-Product/dp/B0F6CXR97M"]. */
  function hrefSelector(el) {
    const raw = el.getAttribute('href');
    if (!raw || /^(javascript:|#|mailto:|tel:)/i.test(raw)) return '';
    let p;
    try { p = new URL(raw, location.href).pathname; } catch { return ''; }
    p = p.replace(/\/ref=.*$/, '').replace(/\/+$/, '');
    return p.length >= 2 ? `a[href*=${q(p)}]` : '';
  }

  /** CSS path; inside shadow DOM it is chained from the host: "host-path >> path-inside-the-shadow-root". */
  function cssPath(el) {
    const root = el.getRootNode();
    const inner = cssPathIn(el, root);
    if (!(root instanceof ShadowRoot)) return inner;
    const host = root.host;
    return `${anchorFor(host, host.getRootNode()) || cssPath(host)} >> ${inner}`;
  }

  function cssPathIn(el, root) {
    const parts = [];
    let n = el;
    while (n && n.nodeType === 1) {
      if (n !== el) {
        const anchor = anchorFor(n, root);
        if (anchor) { parts.unshift(anchor); break; }
      }
      let part = n.tagName.toLowerCase();
      const parent = n.parentElement;
      if (parent) {
        const same = [...parent.children].filter((c) => c.tagName === n.tagName);
        if (same.length > 1) part += `:nth-of-type(${same.indexOf(n) + 1})`;
      }
      parts.unshift(part);
      n = parent;
    }
    return parts.join(' > ');
  }

  function xpath(el) {
    if (el.getRootNode() !== document) return ''; // xpath does not pierce shadow DOM
    const segs = [];
    let n = el;
    while (n && n.nodeType === 1) {
      if (n !== el && n.id && !isDynamicId(n.id) && !n.id.includes('"')) return `//*[@id="${n.id}"]/` + segs.join('/');
      const idx = n.parentElement ? [...n.parentElement.children].filter((c) => c.tagName === n.tagName).indexOf(n) + 1 : 1;
      segs.unshift(`${n.tagName.toLowerCase()}[${idx}]`);
      n = n.parentElement;
    }
    return '/' + segs.join('/');
  }

  /** Ordered Playwright selector candidates; CSS/XPath ones are checked for uniqueness. */
  function candidates(el, p) {
    const out = [];
    const late = []; // names that start with changing numbers: last resort only
    const root = el.getRootNode();
    const add = (selector, kind, check, list = out) => {
      if (!selector || out.some((o) => o.selector === selector) || late.some((o) => o.selector === selector)) return;
      let unique = null;
      try {
        if (typeof check === 'function') unique = check();
        if (check === 'css') unique = cssCount(selector) === 1;
        if (check === 'xpath') unique = document.evaluate(selector.slice(6), document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null).snapshotLength === 1;
      } catch { return; }
      if ((kind === 'data' || kind === 'data-low') && !unique) return; // non-unique data attributes are used as anchors instead
      list.push({ selector, kind, unique });
    };
    for (const a of TESTID_ATTRS) {
      if (el.hasAttribute(a)) add(`[${a}=${q(el.getAttribute(a))}]`, 'testid', 'css');
    }
    if (p.id && !isDynamicId(p.id)) add('#' + CSS.escape(p.id), 'id', 'css');
    else if (p.id && stableIdSuffix(p.id)) add(`[id$=${q('--' + stableIdSuffix(p.id))}]`, 'id-suffix', 'css');
    if (p.name && !isDynamicId(p.name)) add(`${p.tag}[name=${q(p.name)}]`, 'name', 'css');
    for (const a of stableDataAttrs(el).slice(0, 3)) add(`${p.tag}[${a.name}=${q(a.value)}]`, 'data', 'css');
    add(anchoredSelector(el, root), 'anchored', 'css');

    addRoleCandidates(el, p, add);
    addGetByCandidates(el, p, add); // getByLabel / Placeholder / AltText / Text / Title, matched like Playwright
    const aria = el.getAttribute('aria-label');
    if (aria) {
      const s = selectorName(aria);
      add(s.partial && !s.volatile ? `${p.tag}[aria-label^=${q(s.name)}]` : `${p.tag}[aria-label=${q(aria)}]`, 'aria-label', 'css', s.volatile ? late : out);
    }
    add(classSelector(el), 'class', 'css'); // the element's own stable classes, when they identify it
    if (p.tag === 'a') add(hrefSelector(el), 'href', 'css');
    addVisibleLabelCandidate(el, p, add); // a field next to a label that is not linked to it
    // Lowest priority (after every other locator, still available to self-healing): generated-looking ids, names and
    // data-* values - random tokens, framework counters (SAP UI5 __button3), tracking ids - and data-* values under
    // names without meaning. Some are genuine; many change on every page load.
    if (p.id && isDynamicId(p.id)) add('#' + CSS.escape(p.id), 'id-low', 'css', late);
    if (p.name && isDynamicId(p.name)) add(`${p.tag}[name=${q(p.name)}]`, 'name-low', 'css', late);
    for (const a of lowDataAttrs(el).slice(0, 3)) add(`${p.tag}[${a.name}=${q(a.value)}]`, 'data-low', 'css', late);
    add(anchoredSelector(el, root, true), 'anchored-low', 'css', late); // nearest ancestor with a generated-looking value
    // table rows: the row identified by a key cell (e.g. the PO number) + the element inside it - survives sorting and
    // rows added above; only needed when nothing stable identified the element so far (or in a virtualised grid)
    const virtual = !!(p.scroll && p.scroll.virtual);
    if (virtual || !out.some((o) => o.unique === true)) addRowCandidate(el, p, add);
    if (virtual) {
      // Rows are recycled while scrolling: positions point at whatever row is rendered there, and uniqueness among the
      // rendered rows says nothing about the rows not rendered. The row-key locator comes first; positional ones are
      // left out and the others are kept as unverified fallbacks.
      for (const o of [...out, ...late]) if (o.kind !== 'row' && o.unique === true) o.unique = null;
    } else {
      add(cssPath(el), 'css-path', 'css');
      const xp = xpath(el);
      if (xp) add('xpath=' + xp, 'xpath', 'xpath');
    }
    // verified unique first, then unverified (not checked in time: may match several elements), then last-resort
    // names, known-ambiguous last
    return [...out.filter((o) => o.unique === true), ...out.filter((o) => o.unique === null),
      ...late.filter((o) => o.unique !== false), ...[...out, ...late].filter((o) => o.unique === false)];
  }

  // ---------------------------------------------------------------- table rows and virtualised grids
  const ROW_SEL = 'tr,[role=row]';
  const CELL_SEL = 'td,th,[role=gridcell],[role=cell],[role=rowheader]';
  // scroll containers of grid libraries that render only the visible rows
  const VIRTUAL_MARKERS = '.sapUiTable,.ag-root,cdk-virtual-scroll-viewport,.MuiDataGrid-virtualScroller,.ReactVirtualized__Grid,' +
    '.ReactVirtualized__List,.k-virtual-scrollable-wrap,.k-grid-virtual,.wtHolder,.slick-viewport,.dx-datagrid-rowsview.dx-scrollable';

  /** The row (ARIA role row, as Playwright sees it) the element is in, or the element itself when it is a row. */
  function rowOf(el) {
    const row = closestComposed(el, ROW_SEL);
    return row && ariaRole(row) === 'row' ? row : null;
  }

  /** Candidate row keys: cell texts, document-number-like values (3+ digits) first, then the others in column order. */
  function rowKeys(row) {
    const texts = [];
    for (const c of row.querySelectorAll(CELL_SEL)) {
      const t = norm(c.innerText || c.textContent);
      if (t.length >= 2 && t.length <= 40 && !texts.includes(t)) texts.push(t);
    }
    return [...texts.filter((t) => /\d{3,}/.test(t)), ...texts.filter((t) => !/\d{3,}/.test(t))].slice(0, 6);
  }

  /** Regex source matching the key as a whole word/value inside the row's accessible name (4500000500, not 45000005001). */
  const keySource = (key) => `${/^\w/.test(key) ? '\\b' : ''}${escapeRegExp(key)}${/\w$/.test(key) ? '\\b' : ''}`;

  /**
   * Cheap pre-check before computing a row's accessible name: the name is built from the row's text and its
   * elements' labels / titles / alt texts / field values, so a row whose text and those attributes lack the key
   * cannot match (rows using aria-labelledby are always checked in full).
   */
  function rowMayContain(row, keyLower) {
    if (row.hasAttribute('aria-labelledby') || row.querySelector('[aria-labelledby]')) return true;
    if (row.textContent.toLowerCase().includes(keyLower)) return true;
    const attrs = [row, ...row.querySelectorAll('[aria-label],[title],[alt],input,textarea,select')]
      .map((e) => `${e.getAttribute('aria-label') || ''} ${e.getAttribute('title') || ''} ${e.getAttribute('alt') || ''} ${e.value || ''}`);
    return attrs.join(' ').toLowerCase().includes(keyLower);
  }

  /** Rows whose accessible name matches: 0 / 1 / 2 (= more), null when not checked in time. */
  function countRows(re, key, target) {
    act.checks++;
    const rows = roleElements('row');
    if (!rows) { act.skipped++; return null; }
    const keyLower = key.toLowerCase();
    let count = 0;
    let hasTarget = false;
    for (let i = 0; i < rows.length; i++) {
      if ((i & 31) === 0 && overBudget()) { act.skipped++; return null; }
      if (!rowMayContain(rows[i], keyLower)) continue;
      if (!re.test(ariaName(rows[i])) || A.isElementHiddenForAria(rows[i])) continue;
      if (rows[i] === target) hasTarget = true;
      if (++count > 1) return 2;
    }
    return hasTarget ? count : 0;
  }

  /** CSS path from the row down to the element (column position inside the row is stable). */
  function pathWithin(el, row) {
    const parts = [];
    for (let n = el; n && n !== row; n = n.parentElement) {
      let part = n.tagName.toLowerCase();
      const same = n.parentElement ? [...n.parentElement.children].filter((c) => c.tagName === n.tagName) : [];
      if (same.length > 1) part += `:nth-of-type(${same.indexOf(n) + 1})`;
      parts.unshift(part);
    }
    return parts.join(' > ');
  }

  /**
   * role=row[name=/\bKEY\b/i] >> <element inside the row>, where KEY is a cell value that identifies the row among the
   * rows on the page. Playwright: getByRole('row', { name: /\bKEY\b/i }).getByRole(...). Sets p.row = { key }.
   */
  function addRowCandidate(el, p, add) {
    const row = rowOf(el);
    if (!row) return;
    let rowSel = '';
    for (const key of rowKeys(row)) {
      if (overBudget()) { act.skipped++; return; }
      const source = keySource(key);
      const n = countRows(new RegExp(source, 'i'), key, row);
      if (n === null) return;
      if (n !== 1) continue;
      rowSel = `role=row[name=/${source.replace(/\//g, '\\/')}/i]`;
      p.row = { key };
      break;
    }
    if (!rowSel) return;
    if (row === el) { add(rowSel, 'row', () => true); return; }
    let inner = '';
    if (p.role && p.accessibleName && countRole(row, p.role, p.accessibleName, true, el) === 1) {
      inner = roleSelector(p.role, { text: p.accessibleName, exact: true });
    } else {
      const path = pathWithin(el, row);
      if (path && row.querySelectorAll(path).length === 1) { inner = path; p.row.path = path; } // no role+name to rebuild the inner selector from: keep the path
    }
    if (inner) add(`${rowSel} >> ${inner}`, 'row', () => true);
  }

  /**
   * Virtualised grid around the element: only the visible rows exist in the page, so replay has to scroll the grid
   * until the row is rendered. { virtual, container: selector of the scroll container, rowIndex } or undefined.
   */
  function scrollContext(el) {
    const row = rowOf(el);
    if (!row) return lazyContext(el);
    let virtual = !!closestComposed(row, VIRTUAL_MARKERS);
    const grid = closestComposed(row, '[role=grid],[role=treegrid],[role=table],table');
    const total = grid ? Number(grid.getAttribute('aria-rowcount')) : NaN;
    if (grid && (total === -1 || total > grid.querySelectorAll(ROW_SEL).length)) virtual = true; // aria-rowcount: rows in the data set
    if (!virtual) return lazyContext(el);
    let box = null;
    const ui5 = closestComposed(row, '.sapUiTable');
    if (ui5) box = ui5.querySelector('.sapUiTableVSb'); // SAP UI5 table: rows are re-bound when its own scrollbar moves
    for (let n = parentComposed(row); !box && n && n !== document.body && n !== document.documentElement; n = parentComposed(n)) {
      const s = getComputedStyle(n);
      if (/(auto|scroll|overlay)/.test(s.overflowY) && n.scrollHeight > n.clientHeight + 1) box = n;
    }
    if (!box) return undefined;
    // row position (1-based, header included) and grid size: replay jumps close to the row before paging through the grid
    const rowIndex = Number(row.getAttribute('aria-rowindex')) || undefined;
    return { virtual: true, container: containerSelector(box), rowIndex, rowCount: total > 0 ? total : undefined };
  }

  /** The repeated item (4+ siblings of the same tag and class) the element is in, up to 8 levels up, or null. */
  function repeatedItem(el) {
    for (let n = el, depth = 0; n && n.parentElement && depth < 8; n = n.parentElement, depth++) {
      const same = [...n.parentElement.children].filter((c) => c.tagName === n.tagName && c.className === n.className);
      if (same.length >= 4) return n;
    }
    return null;
  }

  /**
   * Lazy (infinite-scroll) lists load more items when scrolled to the end, so an item far down may not exist on
   * replay until the list is scrolled. An element in a repeated item (4+ siblings of the same kind) that sits below the
   * first screen of its scroll container - or of the page - gets { lazy, container }: replay scrolls until it exists
   * (no cost when it is already there).
   */
  function lazyContext(el) {
    const item = repeatedItem(el);
    if (!item) return undefined;
    let box = null;
    for (let n = item.parentElement; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
      const st = getComputedStyle(n);
      if (/(auto|scroll|overlay)/.test(st.overflowY) && n.scrollHeight > n.clientHeight + 1) { box = n; break; }
    }
    const top = item.getBoundingClientRect().top;
    if (box) {
      const below = top - box.getBoundingClientRect().top + box.scrollTop > box.clientHeight;
      return below ? { lazy: true, container: containerSelector(box) } : undefined;
    }
    const page = document.scrollingElement || document.documentElement;
    const below = page.scrollHeight > innerHeight + 1 && top + scrollY > innerHeight;
    return below ? { lazy: true, container: 'html' } : undefined;
  }

  function containerSelector(box) {
    const anchor = anchorFor(box, box.getRootNode());
    if (anchor) return anchor;
    const label = box.getAttribute('aria-label');
    if (label && cssCount(`[aria-label=${q(label)}]`) === 1) return `[aria-label=${q(label)}]`;
    const cls = classSelector(box);
    if (cls && cssCount(cls) === 1) return cls;
    return cssPath(box);
  }

  /**
   * getByRole candidates, built like Playwright codegen (selectorGenerator.buildTextCandidates): the exact name plus
   * "text alternatives" (leading/trailing numbers dropped, trimmed to 80/30 chars at a word boundary), cheapest
   * score first, each checked for uniqueness. Keeps the best two unique ones; if none is unique, scopes the best one
   * to the nearest anchor (codegen does the same with a parent locator). Also sets p.getByRole for the importer/healer.
   */
  function addRoleCandidates(el, p, add) {
    const name = p.accessibleName;
    if (!p.role || !name || /^\p{Co}+$/u.test(name) || p.type === 'password') return;
    const options = [{ text: name, exact: true, score: 105 },
      ...A.suitableTextAlternatives(name).map((a) => ({ text: a.text, exact: false, score: 100 - a.scoreBonus }))];
    // our addition to codegen: codegen only drops numbers at the start/end, so "Proceed to Buy (3 items)" keeps its count
    const numberFree = numberFreeText(name);
    if (numberFree && numberFree !== name) options.push({ text: numberFree, exact: false, score: 97 });
    for (const o of options) o.score += Math.min(10, (o.text.length / 10) | 0); // codegen's length penalty
    options.sort((a, b) => a.score - b.score);

    const unique = [];
    let best = null;
    let unverified = null;
    for (const o of options) {
      if (unique.some((u) => u.text === o.text && u.exact === o.exact)) continue;
      const n = countRole(document, p.role, o.text, o.exact, el);
      if (n === null) { unverified = unverified || o; continue; }
      if (n === 1) unique.push(o);
      else if (n > 1 && !best) best = o;
      if (unique.length === 2) break;
    }
    for (const o of unique) add(roleSelector(p.role, o), 'role', () => true);
    if (unique.length) {
      p.getByRole = { role: p.role, name: unique[0].text, exact: unique[0].exact };
      return;
    }
    if (unverified) {
      add(roleSelector(p.role, unverified), 'role', null);
      p.getByRole = { role: p.role, name: unverified.text, exact: unverified.exact };
      return;
    }
    if (!best) return;
    // ambiguous on the page: try it inside the nearest ancestor that has its own stable anchor
    for (let n = parentComposed(el), depth = 0; n && depth < 10; n = parentComposed(n), depth++) {
      const anchor = anchorFor(n, n.getRootNode());
      if (anchor && countRole(n, p.role, best.text, best.exact, el) === 1) {
        add(`${anchor} >> ${roleSelector(p.role, best)}`, 'anchored-role', () => true);
        p.getByRole = { within: anchor, role: p.role, name: best.text, exact: best.exact };
        return;
      }
    }
    add(roleSelector(p.role, best), 'role', () => false); // kept for information, never used as a locator
  }

  // ---------------------------------------------------------------- static / dynamic (renderingType)
  // Static = part of the screen as it loaded: the framework checks these in its pre-flight and waits for one of them to
  // decide that a page is ready. Dynamic = added later, while the user worked on the screen; checked only when a step
  // uses it. An element is dynamic when it or an ancestor was inserted after the user's first action on the current
  // screen. A screen starts at a page load and at a route change of a single-page app - URL path or hash; a query-only
  // change (filter, sort) is the same screen - and counts from when the page has been quiet for QUIET_MS (at most
  // SETTLE_MAX_MS: pages with a ticker never are). Nodes inserted before that belong to the screen. Nothing is stored
  // per element: whatever was not inserted later is part of the screen as it loaded. Only exception: elements that
  // replay has to scroll to (virtual grids, lazy lists) are dynamic.
  const QUIET_MS = 500;
  const SETTLE_MAX_MS = 5000;

  const screen = (() => {
    let lateNodes = new WeakSet();
    let armed = false; // the user acted on this screen: nodes inserted from now on are late
    let pendingArm = false; // the user acted while the screen was still settling: armed once it is quiet
    let settling = false;
    let quietTimer = null;
    let capTimer = null;
    let key = null;
    const observed = new WeakSet();
    const urlKey = () => { try { return location.pathname + location.hash; } catch { return ''; } };
    function settled() {
      clearTimeout(quietTimer);
      clearTimeout(capTimer);
      settling = false;
      if (pendingArm) { pendingArm = false; armed = true; }
    }
    function reset() {
      lateNodes = new WeakSet();
      armed = false;
      pendingArm = false;
      key = urlKey();
      settling = true;
      clearTimeout(quietTimer);
      clearTimeout(capTimer);
      quietTimer = setTimeout(settled, QUIET_MS);
      capTimer = setTimeout(settled, SETTLE_MAX_MS);
    }
    /** A new screen when the URL path or hash changed (the page's history.pushState cannot be seen directly). */
    function checkUrl() { if (urlKey() !== key) reset(); }
    function onMutations(records) {
      checkUrl(); // first: a route's new content arrives in the same batch as (or after) its URL change
      if (settling) { clearTimeout(quietTimer); quietTimer = setTimeout(settled, QUIET_MS); }
      if (!armed) return;
      for (const r of records) for (const n of r.addedNodes) if (n.nodeType === 1) lateNodes.add(n);
    }
    const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(onMutations);
    function observe(root) {
      if (!observer || !root || observed.has(root)) return;
      observed.add(root);
      observer.observe(root, { childList: true, subtree: true });
    }
    /** A trusted press or key of the user on the page (not on the recorder's toolbar or the Find Object panel). */
    function markUserAction() {
      if (armed) return;
      if (settling) pendingArm = true; else armed = true;
    }
    function elementIsLate(el) {
      for (let n = el; n; n = parentComposed(n)) {
        if (lateNodes.has(n)) return true;
        const root = n.getRootNode ? n.getRootNode() : null;
        if (root instanceof ShadowRoot) observe(root); // open shadow roots are watched from when they are first met
      }
      return false;
    }
    if (typeof document !== 'undefined') { observe(document); reset(); }
    return { markUserAction, elementIsLate, reset, checkUrl };
  })();

  /**
   * { renderingType, renderingReason } of a described element: static when it was there when the screen loaded.
   * Exception: an element in a virtual grid or a lazy (infinite-scroll) list (p.scroll) has to be scrolled to on replay
   * - grids recycle their row elements - so it can't be checked when the page loads.
   */
  function renderingOf(el, p) {
    if (screen.elementIsLate(el)) return { renderingType: 'dynamic', renderingReason: 'late' };
    if (p.scroll) return { renderingType: 'dynamic', renderingReason: 'scroll' };
    return { renderingType: 'static', renderingReason: 'load' };
  }

  /**
   * Runs fn with the per-action caches: Playwright's (role / name / visibility / text) and ours (page scan, anchors,
   * counts...). They live for one recorded action; a nested call shares the outer caches. fn(outer).
   */
  function withAct(fn, budgetMs = BUDGET_MS) {
    A.beginAriaCaches();
    const outer = !act;
    if (outer) {
      textCache = new Map();
      act = { deadline: performance.now() + budgetMs, checks: 0, skipped: 0, scan: null, anchors: new Map(), dataAttrs: new Map(), counts: new Map(),
        roles: new Map(), labelled: null, withAttr: new Map(), labels: new Map(), lowData: new Map() };
    }
    try {
      return fn(outer);
    } finally {
      A.endAriaCaches();
      if (outer) { textCache = null; act = null; }
    }
  }

  function describe(el, budgetMs) {
    const t0 = performance.now();
    return withAct((outer) => {
      const p = describeInner(el);
      if (outer) p.perf = { ms: Math.round(performance.now() - t0), checks: act.checks, skipped: act.skipped || undefined, elements: act.scan ? act.scan.size : undefined };
      return p;
    }, budgetMs);
  }

  // ---------------------------------------------------------------- context: ancestors, form, table / column, section
  /**
   * dataAttrs / idStable mirror what anchoredSelector() actually prefers on an ancestor (findAnchor(): a stable data-*
   * attribute before the id) - the recorder's own anchored / anchored-low locators are rebuilt from the live element,
   * but a consumer rebuilding an anchored locator from the stored profile alone needs this to make the same choice.
   */
  const ancestorInfo = (n) => {
    if (!n) return undefined;
    const dataAttrs = stableDataAttrs(n).slice(0, 3).map((a) => ({ name: a.name, value: a.value }));
    return { tag: n.tagName.toLowerCase(), id: n.id || undefined, idStable: !!n.id && !isDynamicId(n.id), classes: stableClasses(n), dataAttrs: dataAttrs.length ? dataAttrs : undefined };
  };

  /** The element's own name for a container: aria-label, aria-labelledby, or a caption / legend / heading child. */
  function containerLabel(n) {
    const by = n.getAttribute('aria-labelledby') ? labelText(n) : '';
    const own = by || n.getAttribute('aria-label') || '';
    if (own) return norm(own).slice(0, 60) || undefined;
    const c = n.querySelector(':scope > caption, :scope > legend, :scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > h6');
    return (c && norm(c.innerText || c.textContent).slice(0, 60)) || undefined;
  }

  /** The form the element is in: { id, name, label } (only what the form has), or undefined. */
  function formOf(el) {
    const f = closestComposed(el, 'form,[role=form]');
    if (!f) return undefined;
    const info = { id: f.id || undefined, name: f.getAttribute('name') || undefined, label: containerLabel(f) };
    return info.id || info.name || info.label ? info : { tag: f.tagName.toLowerCase() };
  }

  const TABLE_SEL = 'table,[role=grid],[role=table],[role=treegrid]';
  const HEADER_ROW_SEL = 'thead tr, tr:has(> th), [role=row]:has(> [role=columnheader])';
  const HEADER_CELL_SEL = 'th,td,[role=columnheader],[role=gridcell],[role=cell]';

  /** The table / grid the element is in: { id, label, column: { index (1-based), header } } (column only inside a cell). */
  function tableOf(el) {
    const table = closestComposed(el, TABLE_SEL);
    if (!table) return {};
    const t = { id: table.id || undefined, label: containerLabel(table) };
    const cell = closestComposed(el, CELL_SEL);
    if (!cell || !table.contains(cell)) return { table: t };
    const cells = [...cell.parentElement.children].filter((c) => c.matches(CELL_SEL));
    const pos = cells.indexOf(cell);
    const index = Number(cell.getAttribute('aria-colindex')) || pos + 1;
    let header;
    try {
      const hr = table.querySelector(HEADER_ROW_SEL);
      const h = hr && [...hr.children].filter((c) => c.matches(HEADER_CELL_SEL))[pos];
      header = h && h !== cell ? norm(h.innerText || h.textContent).slice(0, 40) || undefined : undefined;
    } catch { /* :has not supported: no header */ }
    return { table: t, column: { index, header } };
  }

  const LANDMARKS = new Set(['main', 'navigation', 'complementary', 'region', 'dialog', 'alertdialog', 'search', 'banner', 'contentinfo']);
  const isHeading = (n) => /^H[1-6]$/.test(n.tagName) || n.getAttribute('role') === 'heading';

  /** Last heading inside (or being) the node, its text cut to 60 characters. */
  function headingIn(n) {
    if (isHeading(n)) return norm(n.innerText || n.textContent).slice(0, 60);
    const hs = n.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]');
    const h = hs[hs.length - 1];
    return h ? norm(h.innerText || h.textContent).slice(0, 60) : '';
  }

  /**
   * The section the element is in: { role, label } of the nearest landmark / dialog / region ancestor, and
   * heading: the closest heading before the element (same search as nearbyText: previous siblings of the element and of its
   * ancestors, up to the landmark).
   */
  function sectionOf(el) {
    let landmark = null;
    let role = '';
    let n = el;
    for (let depth = 0; (n = parentComposed(n)) && depth < 40; depth++) {
      const r = ariaRole(n);
      if (r && LANDMARKS.has(r)) { landmark = n; role = r; break; }
    }
    let heading = '';
    for (let c = el, depth = 0; c && c !== landmark && depth < 6 && !heading; c = c.parentElement, depth++) {
      let s = c.previousElementSibling;
      for (let i = 0; s && i < 5 && !heading; i++, s = s.previousElementSibling) heading = headingIn(s);
    }
    if (!landmark && !heading) return undefined;
    return { role: role || undefined, label: landmark ? (ariaName(landmark) || containerLabel(landmark)) || undefined : undefined, heading: heading || undefined };
  }

  function describeInner(el) {
    const tag = el.tagName.toLowerCase();
    const role = ariaRole(el);
    const masked = isSensitive(el);
    const attributes = {};
    for (const a of [...el.attributes].slice(0, 40)) {
      if (a.name.startsWith('on') || a.name === 'style' || (a.name === 'value' && (masked || isTextLike(el)))) continue;
      if (a.value.length <= 200) attributes[a.name] = a.value;
    }
    const r = el.getBoundingClientRect();
    const parent = el.parentElement;
    const p = {
      tag,
      type: el.getAttribute('type') || undefined,
      id: el.id || undefined,
      name: el.getAttribute('name') || undefined,
      classes: stableClasses(el),
      role: role || undefined,
      accessibleName: (role && ariaName(el)) || undefined,
      aria: role ? ariaStates(el, role) : undefined,
      label: labelText(el) || undefined,
      placeholder: el.getAttribute('placeholder') || undefined,
      text: masked ? undefined : norm(el.innerText || '').slice(0, 120) || undefined,
      title: el.getAttribute('title') || undefined,
      alt: el.getAttribute('alt') || undefined,
      href: el.getAttribute('href') || undefined,
      attributes,
      nearbyText: nearbyText(el) || undefined,
      parent: ancestorInfo(parent),
      grandparent: ancestorInfo(parent && parent.parentElement),
      form: formOf(el),
      ...tableOf(el),
      section: sectionOf(el),
      cssPath: cssPath(el),
      xpath: xpath(el) || undefined,
      inShadowDom: el.getRootNode() !== document,
      rect: { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width), height: Math.round(r.height) },
      scroll: scrollContext(el),
    };
    p.selectors = candidates(el, p);
    Object.assign(p, renderingOf(el, p));
    return p;
  }

  // ---------------------------------------------------------------- classification
  const TEXT_TYPES = new Set(['', 'text', 'search', 'email', 'tel', 'url', 'password', 'number', 'date', 'datetime-local', 'month', 'time', 'week']);
  function isTextLike(el) {
    if (!(el instanceof Element)) return false;
    if (el.tagName === 'TEXTAREA' || el.isContentEditable) return true;
    return el.tagName === 'INPUT' && TEXT_TYPES.has((el.getAttribute('type') || '').toLowerCase());
  }
  function isSensitive(el) {
    if ((el.getAttribute('type') || '').toLowerCase() === 'password') return true;
    const hint = `${el.getAttribute('name') || ''} ${el.id || ''} ${el.getAttribute('autocomplete') || ''}`;
    return /(pass(word)?|pwd|cvv|cvc|cc-number|cc-csc|card.?num|ssn|\bpin\b|otp)/i.test(hint);
  }

  function closestComposed(el, sel) {
    for (let n = el; n;) {
      const c = n.closest ? n.closest(sel) : null;
      if (c) return c;
      const root = n.getRootNode();
      n = root instanceof ShadowRoot ? root.host : null;
    }
    return null;
  }
  const parentComposed = (n) => n.parentElement || (n.getRootNode() instanceof ShadowRoot ? n.getRootNode().host : null);

  // ---------------------------------------------------------------- page scan
  // Elements a user acts on (the recorder's click / inspector target), and the page scan: every visible control and
  // heading of the page (open shadow roots included, not iframes), profiled like a recorded element. Used by the
  // recorder's "Scan page" (release comparison, recorder-services/analysers/page-diff) and by the framework's healing
  // (whole-page capture when a heal lookup fails). No chrome.* here: the framework injects this file into test pages.
  const INTERACTIVE = 'a,button,input,select,textarea,summary,label,option,[role=button],[role=link],[role=tab],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=option],[role=checkbox],[role=radio],[role=switch],[role=combobox],[role=treeitem],[onclick],[tabindex="0"],[contenteditable=""],[contenteditable=true]';
  const SCAN_SELECTOR = INTERACTIVE.split(',').filter((s) => !['label', 'option', '[role=option]', '[onclick]'].includes(s))
    .concat(['h1', 'h2', 'h3', 'h4', 'h5', 'h6', '[role=heading]', '[role=dialog]', '[role=alert]']).join(',');
  /**
   * max: elements profiled; totalMs: time for the whole scan; perElementMs: uniqueness budget per element.
   * Returns { url, title, elements (profiles), found (visible matches), truncated, ms }.
   */
  function scanPage({ max = 400, totalMs = 20000, perElementMs = 150 } = {}) {
    const t0 = performance.now();
    const found = [];
    const walk = (root) => {
      for (const el of root.querySelectorAll(SCAN_SELECTOR)) found.push(el);
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
    };
    walk(document);
    const hidden = (el) => (typeof A.isElementHiddenForAria === 'function' ? A.isElementHiddenForAria(el) : false);
    const visible = found.filter((el) => el.getClientRects().length && !hidden(el) && !(el.tagName === 'INPUT' && el.type === 'hidden'));
    const elements = [];
    let truncated = visible.length > max;
    for (const el of visible.slice(0, max)) {
      if (performance.now() - t0 > totalMs) { truncated = true; break; }
      try { elements.push(describe(el, perElementMs)); } catch (e) { /* element gone meanwhile */ }
    }
    return { url: location.href, title: document.title, elements, found: visible.length, truncated, ms: Math.round(performance.now() - t0) };
  }

  G.__recProfile = {
    describe, // (el, budgetMs = BUDGET_MS) -> profile with ranked selectors and perf
    candidates, // (el, profile) -> ranked selector list
    isDynamicId, stableIdSuffix, stableClasses, keySource,
    screen, // { markUserAction(), elementIsLate(el), reset(), checkUrl() }: static / dynamic detection
    version: '2.10.0',
    scanPage, // ({ max, totalMs, perElementMs }) -> { url, title, elements, found, truncated, ms }: the page scan
    INTERACTIVE, SCAN_SELECTOR, // selectors of elements a user acts on / of the page scan
    // used by content.js: locator review (highlight / resolveSelector), validations, inspector
    norm, q, ariaRole, ariaName, ariaStates, roleElements, descendants, anchorFor, classSelector, scan, cssCount, queryAll,
    labelled, withAttr, labelsOf, withAct, isTextLike, isSensitive, closestComposed, parentComposed,
    textCache: () => textCache, // Playwright's text cache while withAct() runs
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = { isDynamicId, stableIdSuffix, keySource };
})();
