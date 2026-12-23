// Recorder action capture, without the extension: parts of the recorder's content.js (see SOURCE.md), injected by
// agent/src/page_recorder.py with Playwright. Recorded events go to the page binding window.__qeRecord (in place of
// chrome.runtime.sendMessage); page_recorder.py does what the extension's background did (order, tabs, navigations).
// Needs self.__pwAria and self.__recProfile (agent/src/scan_page/playwright-aria.js and profile.js) loaded first.
(() => {
  if (window.__Recorder || !self.__recProfile) return;
  window.__Recorder = true;

  // ---- adapter: what the excerpts use from the parts of content.js that are left out (toolbar, inspector,
  // validations, Find Object, screenshots, chrome.storage): nothing to show, nothing to block
  let host = null;
  const renderUi = () => undefined;
  const scheduleInspect = () => undefined;
  const hideInspect = () => undefined;
  const sendMsg = () => undefined;
  const validate = () => undefined;

  // ---- content.js lines 6-35
  const IS_TOP = window === window.top;
  // assertMode: false | 'text' | 'containsText' | 'value' | 'checked' | 'visible' | 'enabled' | 'count' | 'attribute:<name>'
  const state = { recording: false, assertMode: false };
  // element -> { profile, value }: the profile is taken at the first keystroke, while the element is still in the page
  const pendingFills = new Map();
  let lastLabelClick = { control: null, t: 0 };
  let lastEnter = { form: null, t: 0 }; // Enter in a form fires a synthetic click on its submit button
  let hoverEl = null; // element under the mouse (hover shortcut, validations on disabled elements)
  let hoverTrigger = null; // { el, expandedBefore, t }: last aria-haspopup element the mouse entered
  let pointerStart = null; // { el, x, y }: for mouse-based drag detection
  let html5Drag = null; // { profile }: source of a native (HTML5) drag
  let storageFailed = false; // the background could not save recent actions (shown on the page badge)
  let preState = null; // { el, aria }: ARIA state of the pressed element before the click changes it
  let pressed = null; // { el, profile, x, y, done }: press on a list option, described before the page can remove it
  let validateKind = 'text'; // what Alt+Shift+V validates (chosen in the popup)
  let validateAttr = '';
  let lastUserField = { el: null, t: 0 }; // form field the user last clicked or focused
  let lastUserEdit = { el: null, t: 0 }; // last trusted input / change (typing, choosing)
  let lastUserInput = 0; // time of the last trusted press or key
  let scriptBurst = { form: null, t: 0 }; // form a script-set value was just accepted in (password managers fill several)
  let pickerClicks = []; // clicks inside a date / time picker, held until the picker writes into its field
  let shortcutKeys = []; // e.g. ['Control+Shift+1'], as keyCombo() writes them
  let mouseInside = false; // the mouse is over this frame's document (shortcuts act in that frame only)

  // Element profiles and locators come from lib/profile.js (shared with the Find Object and the framework); role, name and
  // ARIA states from Playwright's own code (vendor/playwright-aria.js). Both are loaded before this file.
  const P = self.__recProfile;
  const A = self.__pwAria;
  const { norm, describe, ariaRole, ariaName, ariaStates, roleElements, descendants, anchorFor, classSelector, scan, cssCount,
    queryAll, labelled, withAttr, labelsOf, withAct, isTextLike, isSensitive, closestComposed, parentComposed } = P;

  // ---- content.js lines 37-42
  // ---------------------------------------------------------------- state
  // recording = started and not paused (while paused, nothing on the page is recorded); the Find Object (findMode) never
  // records, even during a recording
  const flags = { recording: false, paused: false };
  let findMode = false;
  const syncRecording = () => { state.recording = flags.recording && !flags.paused && !findMode; };

  // ---- adapter: recording from the start; page_recorder.py pauses / resumes every frame
  flags.recording = true;
  syncRecording();
  window.__qeRecorderPause = (paused) => {
    flags.paused = !!paused;
    syncRecording();
    if (!state.recording) pendingFills.clear();
  };

  // ---- content.js lines 95-116
  // All page listeners go through on(): document.open()/document.write() - used by classic rich-text editors to build
  // their iframe - removes every listener of the frame, ours included. A probe event detects that and re-installs them.
  const LISTENERS = [];
  function on(type, fn, capture = true) {
    const wrapped = (e) => {
      if (ownUi(e)) { if (e.type === 'mousemove') hideInspect(); return; } // the recorder's own toolbar: never recorded
      fn(e);
    };
    LISTENERS.push([type, wrapped, capture]);
    window.addEventListener(type, wrapped, capture);
  }
  const ownUi = (e) => !!host && typeof e.composedPath === 'function' && e.composedPath().includes(host);
  let listenersAlive = false;
  setInterval(() => {
    if (!state.recording) return;
    listenersAlive = false;
    window.dispatchEvent(new Event('__recorderProbe__'));
    if (listenersAlive) return;
    for (const [type, fn, capture] of LISTENERS) window.addEventListener(type, fn, capture);
    renderUi();
  }, 500);
  on('__recorderProbe__', () => { listenersAlive = true; });

  // ---- adapter: content.js send(), posting to the Playwright binding
  function send(event) {
    if (pickerClicks.length && !event.fromPicker) releasePickerClicks();
    const ts = Date.now();
    const post = (framePath) => {
      try {
        const p = window.__qeRecord({ ...event, ts, pageUrl: IS_TOP ? location.href : undefined, pageTitle: IS_TOP ? document.title : undefined, framePath });
        if (p && p.catch) p.catch(() => undefined);
      } catch { /* the binding is gone (the recording ended) */ }
    };
    if (IS_TOP) post(undefined);
    else getFramePath().then(post);
  }

  // ---- content.js lines 136-167
  // ---------------------------------------------------------------- frames
  // Each frame learns its path from the top page by asking its parent window (works across origins: the parent
  // matches event.source against its iframes' contentWindow). Path = [outermost iframe, ..., this frame's iframe].
  const FRAME_MSG = '__recorderFramePath__';
  let framePathPromise = null;
  function getFramePath() {
    if (IS_TOP) return Promise.resolve([]);
    if (!framePathPromise) {
      framePathPromise = new Promise((resolve) => {
        const id = Math.random().toString(36).slice(2);
        const onMessage = (ev) => {
          if (ev.source !== window.parent || !ev.data || ev.data[FRAME_MSG] !== 'path' || ev.data.id !== id) return;
          window.removeEventListener('message', onMessage);
          resolve(ev.data.path);
        };
        window.addEventListener('message', onMessage);
        try { window.parent.postMessage({ [FRAME_MSG]: 'probe', id }, '*'); } catch { resolve(null); }
        setTimeout(() => resolve(null), 2000); // parent without the recorder (e.g. restricted page): path unknown
      });
    }
    return framePathPromise;
  }
  on('message', (ev) => {
    if (!ev.data || ev.data[FRAME_MSG] !== 'probe' || !ev.source) return;
    const iframe = [...document.querySelectorAll('iframe, frame')].find((f) => f.contentWindow === ev.source);
    if (!iframe) return;
    getFramePath().then((own) => {
      // the iframe's full profile (locators + fingerprint), so the framework can heal the iframe itself first
      const entry = { ...describe(iframe), src: iframe.getAttribute('src') || undefined };
      ev.source.postMessage({ [FRAME_MSG]: 'path', id: ev.data.id, path: own ? [...own, entry] : null }, '*');
    });
  });

  // ---- content.js lines 169-297
  // ---------------------------------------------------------------- ARIA state before an action
  /** State before an action: the browser toggles checkboxes etc. before the click event, so it is taken on press. */
  function noteStateBefore(el) {
    const role = el && ariaRole(el);
    preState = role ? { el, aria: ariaStates(el, role) } : null;
  }
  /** profile.aria = state when the action started, profile.ariaAfter = state right after it (only when it changed). */
  function withStateBefore(el, profile) {
    if (preState && preState.el === el && profile.aria && JSON.stringify(preState.aria) !== JSON.stringify(profile.aria)) {
      profile.ariaAfter = profile.aria;
      profile.aria = preState.aria;
    }
    preState = null;
    return profile;
  }

  // ---------------------------------------------------------------- classification
  const { INTERACTIVE } = P; // one copy, in lib/profile.js
  // elements whose Enter/Space produce a click (the click is recorded, not the key)
  const ACTIVATABLE = 'a,button,summary,input[type=checkbox],input[type=radio],input[type=button],input[type=submit],input[type=reset],[role=button],[role=link],[role=checkbox],[role=radio],[role=switch],[role=menuitem],[role=tab],[role=option]';
  const rawTarget = (e) => (e.composedPath ? e.composedPath() : [e.target]).find((n) => n instanceof Element) || null;
  const hasPointerCursor = (el) => { try { return getComputedStyle(el).cursor === 'pointer'; } catch { return false; } };

  /**
   * The element the user meant to act on: the nearest interactive ancestor. Without one (a div/span with a script
   * click handler, typically around an icon) leave the SVG and climb to the outermost ancestor that still shows a
   * pointer cursor - that is normally where the page attached its handler.
   */
  function actionTarget(e) {
    const el = rawTarget(e);
    if (!el) return null;
    const interactive = closestComposed(el, INTERACTIVE);
    if (interactive) return interactive;
    let n = el;
    while (n.ownerSVGElement) n = n.ownerSVGElement; // <path>/<use> inside an icon -> the outermost <svg>
    if (hasPointerCursor(n)) {
      for (let depth = 0; depth < 6; depth++) {
        const p = parentComposed(n);
        if (!p || p === document.body || p === document.documentElement || !hasPointerCursor(p)) break;
        n = p;
      }
    } else if (n instanceof SVGElement && n.parentElement) {
      n = n.parentElement; // bare icon: its HTML container is the better target
    }
    return n;
  }

  const modifiersOf = (e) => [e.altKey && 'Alt', e.ctrlKey && 'Control', e.metaKey && 'Meta', e.shiftKey && 'Shift'].filter(Boolean);
  const isPageLevel = (el) => !el || el === document.body || el === document.documentElement;

  // ---------------------------------------------------------------- fills
  // The profile is taken at the first keystroke: frameworks (React, Angular) may replace the field while the user
  // types, and describing a detached element gives wrong selectors.
  function trackInput(el, via) {
    const value = el.isContentEditable ? el.innerText : el.value;
    const rec = pendingFills.get(el);
    if (rec) { rec.value = value; return; }
    const profile = describe(el);
    for (const [old, r] of pendingFills) { // a re-rendered copy of a field already being tracked: keep only the new one
      if (!old.isConnected && r.profile.cssPath === profile.cssPath) pendingFills.delete(old);
    }
    pendingFills.set(el, { profile, value, via });
  }
  function flush(el) {
    const rec = pendingFills.get(el);
    if (!rec) return;
    pendingFills.delete(el);
    const masked = isSensitive(el);
    send({ type: 'fill', element: rec.profile, value: masked ? null : rec.value, masked, via: rec.via });
  }
  const flushAll = () => [...pendingFills.keys()].forEach(flush);

  // ---------------------------------------------------------------- values set by scripts on the user's behalf
  // Page scripts also change fields as a reaction to the user (city from postcode, input masks, "same as billing"):
  // those are not recorded, the page does them again on replay. But password managers (other than Chrome's own) and
  // date / time pickers write the value the user chose with a script too. Accepted as the user's fill:
  //  - a script-set value in the field the user just clicked or focused (not while the user types in it: masks keep
  //    what was typed; not right after the user typed / chose in another field: that is a dependent field), and
  //  - other fields of the same form filled by script within a second of it (password managers fill user + password).
  // Read-only fields are left alone (they cannot be filled on replay; their picker clicks are recorded instead).
  function acceptScriptValue(el) {
    const now = Date.now();
    if (el.readOnly || el.disabled || pendingFills.has(el)) return false;
    // right after the user typed / chose in another field, with no press or key since: the page reacting to that edit
    if (lastUserEdit.el && lastUserEdit.el !== el && now - lastUserEdit.t < 500 && lastUserEdit.t >= lastUserInput) return false;
    const own = el === lastUserField.el && now - lastUserField.t < 15000;
    const burst = !!el.form && el.form === scriptBurst.form && now - scriptBurst.t < 1000;
    if (!own && !burst) return false;
    scriptBurst = { form: el.form || null, t: now };
    return true;
  }
  const isFormField = (el) => el && (isTextLike(el) || el.tagName === 'SELECT');
  on('focusin', (e) => { const el = rawTarget(e); if (state.recording && isFormField(el)) lastUserField = { el, t: Date.now() }; }, true);

  // Date / time pickers: calendars of the common libraries (and anything named like one). Clicks inside a picker opened
  // for an editable field (month arrows, the day) are held; when the picker then writes the date into the field, they
  // are dropped and the date is recorded as a fill (clicking "24" on replay would pick the 24th of another month).
  // If the field does not change, they are recorded as normal clicks before the next action.
  const PICKER = /(date|time)[-_]?picker|calendar|flatpickr|pikaday|sapUiCal|sapMDP|mat-datepicker|MuiPickers|MuiDateCalendar|react-datepicker|ui-datepicker|k-calendar|air-datepicker/i;
  function inPicker(el) {
    for (let n = el, depth = 0; n && depth < 12; n = parentComposed(n), depth++) {
      const cls = typeof n.className === 'string' ? n.className : (n.getAttribute && n.getAttribute('class')) || '';
      if (PICKER.test(cls + ' ' + (n.id || ''))) return true;
    }
    return false;
  }
  /** Holds a click event (already described) when it happened inside a picker opened for the field in use. */
  function holdPickerClick(el, event) {
    const field = lastUserField.el;
    if (!field || !isTextLike(field) || field.readOnly || !field.isConnected || Date.now() - lastUserField.t > 60000) return false;
    if (field === el || field.contains(el) || !inPicker(el)) return false;
    pickerClicks.push({ ...event, fromPicker: true });
    return true;
  }
  function releasePickerClicks() {
    const held = pickerClicks;
    pickerClicks = [];
    for (const ev of held) send(ev);
  }


  // ---------------------------------------------------------------- validations
  const inValidation = () => state.recording && !!state.assertMode;
  // The click that ends the same mouse press as a validation (committed on pointerup) must not reach the page, and
  // the click that ends a drag is not a user click. Both flags only cover that press: a new press or key clears them.
  let blockNextClick = false;
  let ignoreNextClick = false;

  const formControl = (el) => (el.tagName === 'LABEL' && el.control) || closestComposed(el, 'input,select,textarea') || el;

  // ---- content.js lines 391-534
  // ---------------------------------------------------------------- hover
  // Automatic: a menu trigger (aria-haspopup) opened by the mouse, followed by a click on something it revealed.
  // Manual: Alt+Shift+H records a hover on the element under the mouse (menus that open on CSS :hover).
  const HOVER_TRIGGER = '[aria-haspopup]:not([aria-haspopup="false"])';
  function maybeRecordHover(target) {
    const h = hoverTrigger;
    if (!h || h.done || !h.el.isConnected || Date.now() - h.t > 15000) return;
    if (target === h.el) { h.done = true; return; } // the trigger itself was clicked: the click opens it
    const expandedByHover = h.el.getAttribute('aria-expanded') === 'true' && h.expandedBefore !== 'true';
    const controlled = (h.el.getAttribute('aria-controls') || h.el.getAttribute('aria-owns') || '')
      .split(/\s+/).filter(Boolean).map((id) => document.getElementById(id)).filter(Boolean);
    const insideMenu = h.el.contains(target) || controlled.some((c) => c.contains(target));
    if (expandedByHover || insideMenu) {
      send({ type: 'hover', element: describe(h.el), auto: true });
      h.done = true;
    }
  }

  // ---------------------------------------------------------------- keys (rules follow Playwright codegen)
  const NON_KEYS = ['Shift', 'Control', 'Meta', 'Alt', 'AltGraph', 'Process', 'CapsLock', 'Dead', 'Unidentified'];
  function shouldRecordKey(e, el) {
    if (typeof e.key !== 'string' || NON_KEYS.includes(e.key)) return false;
    const mod = e.ctrlKey || e.altKey || e.metaKey;
    const editable = isTextLike(el);
    if (mod && e.key.toLowerCase() === 'v') return false; // paste: the resulting value is recorded as a fill
    if (e.key === 'Insert' && e.shiftKey) return false;
    if (editable && mod && /^[acxyz]$/i.test(e.key)) return false; // select-all / copy / cut / undo inside a field
    // keys that change a dropdown / slider value (arrows, Page Up/Down, Home/End, type-to-find in a list): the
    // resulting value is recorded as select / fill, not the keys
    const valueControl = el.tagName === 'SELECT' || (el.tagName === 'INPUT' && ['range', 'color'].includes((el.type || '').toLowerCase()));
    if (valueControl && !mod && (/^(Arrow(Up|Down|Left|Right)|Page(Up|Down)|Home|End)$/.test(e.key) || (el.tagName === 'SELECT' && e.key.length === 1))) return false;
    if (['Backspace', 'Delete'].includes(e.key)) return !editable; // inside fields they are part of typing
    if (e.key === 'Enter' && (el.tagName === 'TEXTAREA' || el.isContentEditable)) return false; // new line
    if ((e.key === 'Enter' || e.key === ' ') && !mod && closestComposed(el, ACTIVATABLE)) return false; // becomes a click
    if (e.key.length === 1 && !mod) return !editable; // typing is recorded as fill; shortcuts outside fields are kept
    return true;
  }
  const keyCombo = (e) => [...modifiersOf(e), e.key === ' ' ? 'Space' : e.key].join('+');

  // ---------------------------------------------------------------- listeners
  const block = (e) => { e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation(); };

  // Options of type-ahead / autocomplete lists and menus: many pick the option on mousedown and close the list at once,
  // so the click never reaches the option (it lands on what was underneath, or nowhere). The option is described on
  // the press and recorded when its click does not arrive.
  const OPTION_LIKE = '[role=option],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=treeitem],[role=listbox] *,[role=menu] *,' +
    '.ui-menu-item,.select2-results__option,.MuiAutocomplete-option,.tt-suggestion,.autocomplete-suggestion,.pac-item,.sapMSelectListItem,.sapMComboBoxItem';
  function recordPressedOption(p) {
    p.done = true;
    flushAll();
    const click = { type: 'click', element: p.profile, via: 'press' };
    if (!holdPickerClick(p.el, click)) send(click);
  }

  // Static / dynamic (lib/profile.js screen): the user's first press or key on a screen - also when not recording, so
  // the Find Object judges elements the same way. Validation clicks (blocked, the page never sees them) and the recorder's
  // shortcut keys don't count; the toolbar's events never get here (on()).
  on('pointerdown', (e) => { if (e.isTrusted && !inValidation() && !findMode) P.screen.markUserAction(); }, true);
  on('keydown', (e) => {
    if (!e.isTrusted || inValidation() || findMode || NON_KEYS.includes(e.key)) return;
    if (shortcutKeys.includes([...modifiersOf(e), (e.code || '').replace(/^(Key|Digit)/, '')].join('+'))) return;
    P.screen.markUserAction();
  }, true);
  // single-page apps change the URL with history.pushState, which a content script cannot see: poll while recording
  setInterval(() => { if (state.recording || findMode) P.screen.checkUrl(); }, 250);

  // ---------------------------------------------------------------- facts for suggested checks
  // Recorded as "observe" events (not actions: the import skips them); when the recording stops, the popup offers each
  // one as a check to add (shared.js suggestedChecks):
  //  - heading: the main heading of every new screen (URL path or #route changed), 1.5 s after it settled;
  //  - counter: a cart / bag / items count that changed after a click or Enter - compared 1.8 s later on the same page,
  //    or when the next page loads (the value before the action is kept in sessionStorage across the navigation).
  // Top frame only.
  const COUNTER_CANDIDATES = 'header *, nav *, [role="banner"] *, [class*="minicart" i], [class*="cart" i], [class*="bag" i], [class*="badge" i], [class*="count" i], [class*="qty" i]';
  const COUNTER_WORDS = /cart|bag|basket|minicart|item|count|qty|quantity|badge/i;
  const COUNTER_STORE = '__recorderCounters__';
  const visibleBox = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  /** Count-like elements now: key (stable description) -> { el, value } - a short text or label holding a number. */
  function counterSnapshot() {
    const out = new Map();
    let seen = 0;
    for (const el of document.querySelectorAll(COUNTER_CANDIDATES)) {
      if (++seen > 4000 || out.size >= 20) break;
      if (el.children.length > 2 || !visibleBox(el)) continue;
      const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
      const label = el.getAttribute('aria-label') || el.getAttribute('title') || '';
      const fromText = /\d/.test(text) && text.length <= 12;
      const value = fromText ? text : /\d/.test(label) && label.length <= 80 ? label : '';
      if (!value) continue;
      const attr = fromText ? undefined : el.getAttribute('aria-label') ? 'aria-label' : 'title'; // where the number is
      const cls = typeof el.className === 'string' ? el.className : '';
      if (!COUNTER_WORDS.test(`${cls} ${label} ${el.id} ${el.parentElement ? el.parentElement.className : ''}`)) continue;
      const key = `${el.tagName}|${el.id}|${cls.replace(/\d+/g, '')}|${label.replace(/\d+/g, '#')}`;
      if (!out.has(key)) out.set(key, { el, value, attr });
    }
    // a link around the number and the number itself are one counter: the innermost element is kept
    for (const [key, c] of [...out]) {
      if ([...out.values()].some((o) => o !== c && o.value === c.value && c.el.contains(o.el))) out.delete(key);
    }
    return out;
  }
  const storeCounters = (snap) => { try { sessionStorage.setItem(COUNTER_STORE, JSON.stringify([...snap].map(([k, v]) => [k, v.value]))); } catch { /* storage off */ } };
  function reportCounterChanges(before) {
    const now = counterSnapshot();
    for (const [key, { el, value, attr }] of now) {
      const old = before.get(key);
      if (old !== undefined && old !== value) send({ type: 'observe', kind: 'counter', element: describe(el), before: old, after: value, attr });
    }
    storeCounters(now);
  }
  function watchCounters() { // called on a click / Enter while recording
    if (!IS_TOP) return;
    const snap = counterSnapshot();
    storeCounters(snap);
    const before = new Map([...snap].map(([k, v]) => [k, v.value]));
    setTimeout(() => { if (state.recording) reportCounterChanges(before); }, 1800);
  }
  let headingFor = '';
  function observeHeading() {
    if (!IS_TOP || !state.recording) return;
    const screenKey = location.pathname + (/^#!?\//.test(location.hash) ? location.hash.split('?')[0] : '');
    if (screenKey === headingFor) return;
    const h = [...document.querySelectorAll('h1, [role="heading"][aria-level="1"]')].find(visibleBox);
    const text = h ? (h.innerText || '').replace(/\s+/g, ' ').trim() : '';
    if (!h || text.length < 2 || text.length > 80) return;
    headingFor = screenKey;
    send({ type: 'observe', kind: 'heading', element: describe(h), text });
  }
  if (IS_TOP) {
    setTimeout(() => { // a new page: its heading, and the counters against their values before the navigation
      if (!state.recording) return;
      observeHeading();
      let stored = null;
      try { stored = JSON.parse(sessionStorage.getItem(COUNTER_STORE) || 'null'); } catch { /* none */ }
      if (Array.isArray(stored)) reportCounterChanges(new Map(stored));
    }, 1500);
    let lastScreen = location.pathname + location.hash;
    setInterval(() => { // single-page apps: a new screen without a page load
      const now = location.pathname + location.hash;
      if (!state.recording || now === lastScreen) return;
      lastScreen = now;
      setTimeout(observeHeading, 1500);
    }, 500);
  }

  // ---- content.js lines 577-800
  on('pointerdown', (e) => {
    if (!state.recording || !e.isTrusted) return;
    lastUserInput = Date.now();
    if (inValidation()) { block(e); return; }
    if (e.button === 0) sendMsg({ type: 'preShot' }); // results document: the page before it reacts to the press
    blockNextClick = false;
    ignoreNextClick = false;
    pointerStart = e.button === 0 ? { el: rawTarget(e), x: e.clientX, y: e.clientY, profile: null } : null;
    noteStateBefore(actionTarget(e));
    if (pressed && pressed.up && !pressed.done) recordPressedOption(pressed); // released, no click yet, and a new press starts
    const raw = rawTarget(e);
    const target = e.button === 0 && raw && closestComposed(raw, OPTION_LIKE) ? actionTarget(e) : null;
    pressed = target && !isTextLike(target) ? { el: target, profile: describe(target), x: e.clientX, y: e.clientY, done: false } : null;
  }, true);
  for (const type of ['mousedown', 'mouseup']) {
    on(type, (e) => { if (inValidation()) block(e); }, true);
  }

  on('keydown', (e) => { // Enter submits forms: the page before it reacts (results document)
    if (state.recording && e.isTrusted && e.key === 'Enter' && !inValidation()) sendMsg({ type: 'preShot' });
  }, true);

  on('pointermove', (e) => {
    if (!state.recording || !e.isTrusted) return;
    hoverEl = rawTarget(e) || hoverEl;
    const s = pointerStart;
    // a possible drag: describe the source before drag libraries start moving it (they start at ~5px)
    if (s && !s.profile && s.el && (e.buttons & 1) && Math.hypot(e.clientX - s.x, e.clientY - s.y) > 3) {
      const src = closestComposed(s.el, INTERACTIVE) || s.el;
      if (!isTextLike(src) && !(src.tagName === 'INPUT' && ['range', 'color'].includes(src.type))) {
        s.src = src;
        s.profile = describe(src);
      }
    }
  }, true);

  on('pointerup', (e) => {
    if (!state.recording || !e.isTrusted) return;
    if (inValidation()) {
      // committed on pointerup, not click: browsers send no click to disabled controls
      block(e);
      const el = rawTarget(e) || hoverEl;
      if (el) validate(el);
      return;
    }
    const p = pressed;
    if (p && !p.done && e.button === 0) {
      if (Math.hypot(e.clientX - p.x, e.clientY - p.y) >= 10) pressed = null; // moved away: not a click on the option
      else {
        p.up = true;
        setTimeout(() => { if (!p.done) recordPressedOption(p); }, 300); // no click came
      }
    }
    const s = pointerStart;
    pointerStart = null;
    if (!s || !s.profile || e.button !== 0 || html5Drag) return;
    if (Math.hypot(e.clientX - s.x, e.clientY - s.y) < 10) return; // a click, not a drag
    if (String(window.getSelection() || '').trim()) return; // selecting text
    const dst = document.elementsFromPoint(e.clientX, e.clientY).find((x) => x !== s.src && !s.src.contains(x) && x !== document.documentElement);
    if (!dst) return;
    flushAll();
    send({ type: 'drag', element: s.profile, target: describe(closestComposed(dst, INTERACTIVE) || dst) });
    ignoreNextClick = true;
  }, true);

  // native (HTML5) drag and drop
  on('dragstart', (e) => {
    if (!state.recording || !e.isTrusted || inValidation()) return;
    const el = rawTarget(e);
    if (el) html5Drag = { profile: pointerStart && pointerStart.profile ? pointerStart.profile : describe(closestComposed(el, '[draggable="true"]') || el) };
  }, true);
  on('drop', (e) => {
    if (!state.recording || !html5Drag) return;
    const el = rawTarget(e);
    if (el) {
      flushAll();
      send({ type: 'drag', element: html5Drag.profile, target: describe(el) });
    }
    html5Drag = null;
    pointerStart = null;
    ignoreNextClick = true;
  }, true);
  on('dragend', () => { html5Drag = null; pointerStart = null; }, true);

  on('click', (e) => {
    // only real user clicks; the page's own scripts often call element.click() (e.g. re-submitting after a pop-up)
    if (!state.recording || !e.isTrusted) return;
    if (inValidation() || blockNextClick) { blockNextClick = false; block(e); return; }
    if (ignoreNextClick) { ignoreNextClick = false; return; } // end of a drag
    if (e.detail > 2) return; // triple click = text selection
    const el = actionTarget(e);
    const p = pressed;
    pressed = null;
    if (p && !p.done && el !== p.el && !(p.el.isConnected && el && p.el.contains(el))) {
      recordPressedOption(p); // the option closed on the press: this click landed on what was underneath
      return;
    }
    if (p) p.done = true;
    if (!el) return;
    flushAll();
    const tag = el.tagName.toLowerCase();
    // focus clicks / handled by change; a read-only field's click is kept (it opens its picker / dialog)
    if (tag === 'select' || tag === 'option' || (isTextLike(el) && !el.readOnly)) return;
    if (tag === 'input' && ['range', 'color'].includes(el.type)) return; // recorded as fill when the value changes
    if (tag === 'label' && el.control) {
      if (isTextLike(el.control)) return;
      lastLabelClick = { control: el.control, t: Date.now() };
    } else if (lastLabelClick.control === el && Date.now() - lastLabelClick.t < 500) {
      return; // synthetic click forwarded from a <label>
    } else if (lastEnter.form && el.form === lastEnter.form && e.detail === 0 && Date.now() - lastEnter.t < 500) {
      return; // implicit form submission after Enter - already recorded as the press
    }
    if (e.detail === 2) { // second click of a double click: the background replaces the first click
      send({ type: 'dblclick', element: withStateBefore(el, describe(el)) });
      return;
    }
    maybeRecordHover(el);
    const modifiers = modifiersOf(e);
    const click = { type: 'click', element: withStateBefore(el, describe(el)), modifiers: modifiers.length ? modifiers : undefined };
    if (!holdPickerClick(el, click)) send(click);
    watchCounters();
  }, true);

  on('contextmenu', (e) => {
    if (!state.recording || !e.isTrusted) return;
    if (inValidation()) { block(e); return; }
    const el = actionTarget(e);
    if (!el) return;
    flushAll();
    send({ type: 'click', button: 'right', element: describe(el) });
  }, true);

  on('mouseover', (e) => {
    if (!state.recording || !e.isTrusted) return;
    const el = rawTarget(e);
    const trigger = el && closestComposed(el, HOVER_TRIGGER);
    if (trigger && (!hoverTrigger || hoverTrigger.el !== trigger)) {
      hoverTrigger = { el: trigger, expandedBefore: trigger.getAttribute('aria-expanded'), t: Date.now(), done: false };
    }
  }, true);

  // input / change: only what the user did (typing, paste, browser autofill, picking an option). Values set by the page's
  // own scripts (dependent fields, input masks, custom dropdowns updating a hidden <select>) fire untrusted events: they
  // are the page's reaction to a recorded action and happen again on replay.
  on('input', (e) => {
    if (!state.recording || state.assertMode) return;
    let el = rawTarget(e);
    if (el && !isTextLike(el)) el = closestComposed(el, '[contenteditable=""],[contenteditable=true]');
    if (!el || !isTextLike(el)) return;
    if (e.isTrusted) { lastUserEdit = { el, t: Date.now() }; trackInput(el); return; }
    if (!acceptScriptValue(el)) return;
    const picked = pickerClicks.length > 0 && el === lastUserField.el;
    if (picked) pickerClicks = []; // the picker wrote the date: its clicks are replaced by the fill
    trackInput(el, picked ? 'picker' : 'script');
  }, true);

  on('change', (e) => {
    if (!state.recording) return;
    const el = rawTarget(e);
    if (!el) return;
    if (!e.isTrusted) {
      // script-set: only a dropdown filled on the user's behalf (password managers' address fill); script-set fields
      // were handled by the input event, and anything else is the page reacting to an action already recorded
      if (el.tagName !== 'SELECT' || !acceptScriptValue(el)) return;
    } else {
      lastUserEdit = { el, t: Date.now() };
    }
    if (el.tagName === 'SELECT') {
      flushAll();
      const value = el.multiple ? [...el.selectedOptions].map((o) => o.value) : el.value;
      // visible text (Playwright's selectOption({ label }) matches option.label): used by default, since values are often
      // internal codes; the value is used when the text does not identify one option (two options showing the same text)
      const text = (o) => norm(o.label || o.text);
      const labels = [...el.selectedOptions].map(text);
      const all = [...el.options].map(text);
      const byLabel = labels.length > 0 && labels.every((l) => l && all.filter((x) => x === l).length === 1);
      send({ type: 'select', element: describe(el), value, label: el.multiple ? labels : labels[0], by: byLabel ? 'label' : 'value', optionText: labels[0] });
    } else if (el.tagName === 'INPUT' && el.type === 'file') {
      flushAll();
      // only file names are visible to a web page; the test supplies the real paths
      send({ type: 'upload', element: describe(el), files: [...(el.files || [])].map((f) => f.name) });
    } else if (el.tagName === 'INPUT' && ['range', 'color'].includes(el.type)) {
      flushAll();
      send({ type: 'fill', element: describe(el), value: el.value }); // Playwright fill() sets range/color values
    } else if (isTextLike(el)) {
      flush(el);
    }
  }, true);

  on('keydown', (e) => {
    if (!state.recording || !e.isTrusted) return;
    lastUserInput = Date.now();
    // the recorder's own shortcuts, when a key reaches the page (compared by physical key: Shift+1 types "!")
    if (shortcutKeys.includes([...modifiersOf(e), (e.code || '').replace(/^(Key|Digit)/, '')].join('+'))) return;
    blockNextClick = false; // a keyboard-triggered click is a new action
    ignoreNextClick = false;
    if (inValidation()) {
      if (e.key === 'Escape') { // cancel the pending validation
        block(e);
        state.assertMode = false;
        chrome.storage.local.set({ assertMode: false });
        renderUi();
      }
      return;
    }
    const el = rawTarget(e) || document.body;
    if ((e.key === ' ' || e.key === 'Enter') && closestComposed(el, ACTIVATABLE)) noteStateBefore(closestComposed(el, INTERACTIVE)); // keyboard click
    if (!shouldRecordKey(e, el)) return;
    flushAll(); // the typed value must come before the key (Enter submits it, Tab leaves the field)
    if (e.key === 'Enter') lastEnter = { form: el.form || null, t: Date.now() };
    send({ type: 'press', key: keyCombo(e), element: isPageLevel(el) ? undefined : describe(el) });
    if (e.key === 'Enter') watchCounters();
  }, true);

  on('focusout', (e) => { if (state.recording) { const el = rawTarget(e); if (el) flush(el); } }, true);
  on('mouseout', (e) => { if (!e.relatedTarget) mouseInside = false; }, true); // left the document (or entered a frame)
  on('pagehide', () => { if (state.recording) { flushAll(); if (pickerClicks.length) releasePickerClicks(); } }, true);

  on('mousemove', (e) => {
    mouseInside = true;
    if (!state.recording && !findMode) return;
    hoverEl = rawTarget(e) || hoverEl;
    scheduleInspect();
  }, true);

  // ---- adapter: the recorder's Stop flushes what is still being typed (content.js toolbar 'stop')
  window.__qeRecorderFlush = () => { flushAll(); if (pickerClicks.length) releasePickerClicks(); };
})();
