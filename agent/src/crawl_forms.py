"""What a form holds: field state, the values filled in, the page's language."""

import re
from crawl_common import _flatten, _name
from crawl_words import call_words, field_kind


# UI states of a control that make a different page state: a ticked box,
# an open menu, a selected tab, a pressed toggle, a disabled control, a
# text field that is read-only until something opens it.
CONTROL_STATES = ("checked", "expanded", "selected", "pressed", "disabled")
VALUE_STATES = ("checked", "selected")   # of a form field: what a person entered in it, not the form's shape
FIELD_TAGS = ("input", "textarea", "select")
FIELD_ROLES = ("textbox", "searchbox", "combobox", "spinbutton", "listbox")
MAX_FIELD_MESSAGE = 80      # characters of a field's validation message in its state


def _is_form_field(flat):
    tag = (flat.get("tag") or "").lower()
    kind = str((flat.get("attributes") or {}).get("type") or "").lower()
    return (tag in FIELD_TAGS and kind not in ("submit", "button", "reset", "image", "hidden")) \
        or (flat.get("role") or "").lower() in FIELD_ROLES


def _control_state(flat, values=True):
    """
    The control's state in a state id's token ("|checked=true,filled=true"). values=False leaves out what a person
    entered in a form field (a ticked box, a chosen option, whether a text field is filled): the form's shape
    without its values, by which a state that differs from another only in the values typed into the same form is
    told (NEW-93, crawl_frames.state_id values=False). Validation messages stay: they are the form's state.
    """

    aria = flat.get("aria") or {}
    field = _is_form_field(flat)
    states = [f"{name}={str(aria[name]).lower()}" for name in CONTROL_STATES if name in aria
              and (values or not field or name not in VALUE_STATES)]
    if (flat.get("tag") or "").lower() in ("input", "textarea") and "readonly" in (flat.get("attributes") or {}):
        states.append("readonly")
    if field:
        # A field showing a validation message ("This field is required.",
        # read from aria-describedby) or marked invalid is another state
        # of the form than the same field without it. aria-invalid alone
        # is not enough: sites leave it "false" while the message shows.
        attributes = flat.get("attributes") or {}
        if str(aria.get("invalid", attributes.get("aria-invalid", ""))).lower() == "true":
            states.append("invalid")
        message = " ".join(str(aria.get("description") or "").split())
        if message:
            # Its numbers are data (an order number not found), not state.
            states.append(f"message={re.sub(r'[0-9][0-9,.]*', '#', message.lower())[:MAX_FIELD_MESSAGE]}")
    if "formValue" in flat and values:
        # The option chosen in a select is state; for a text field only
        # whether it is filled (the text itself is data).
        if (flat.get("tag") or "").lower() == "select":
            states.append(f"value={flat['formValue']}")
        else:
            states.append(f"filled={str(bool(flat['formValue'])).lower()}")
    return "|" + ",".join(states) if states else ""


# Live values of form fields (the scan records attributes, not what the
# user selected or typed). A scan keeps what a state needs (SEC-89): a
# select's chosen option and whether a box is ticked; a text field only
# whether it is filled (form_value). Only a select hands its value out of
# the page, and not a password one or one whose name, id or autocomplete
# starts a word with one of crawl_words.json "sensitive_fields" (`words`:
# the list sensitive_field reads, a config's own added): it says "filled".
#
# An element in an open shadow root has a css path through its host
# ("host >> inner", profile.js): each part is looked up inside the shadow
# root of the element before it. A closed shadow root cannot be read.
_FORM_VALUES_SCRIPT = """
({items, words}) => {
const cues = (words || []).map(w => String(w).toLowerCase()).filter(Boolean);
const startsWord = (text, cue) => {
  for (let at = text.indexOf(cue); at >= 0; at = text.indexOf(cue, at + 1))
    if (at === 0 || !/[a-z]/.test(text[at - 1])) return true;
  return false;
};
return items.map(([key, css]) => {
  let el = null;
  try {
    let scope = document;
    for (const part of css.split(' >> ')) {
      el = scope && scope.querySelector(part);
      if (!el) break;
      scope = el.shadowRoot || el;
    }
  } catch (e) { return [key, null]; }
  if (!el) return [key, null];
  const type = (el.getAttribute('type') || '').toLowerCase();
  if (type === 'checkbox' || type === 'radio') return [key, [el.checked ? 'on' : 'off', 'check']];
  const hint = `${el.getAttribute('name') || ''} ${el.id || ''} ${el.getAttribute('autocomplete') || ''}`.toLowerCase();
  if (el.tagName !== 'SELECT' || type === 'password' || cues.some(cue => startsWord(hint, cue)))
    return [key, [el.value ? 'filled' : '', 'text']];
  return [key, [el.value, 'select']];
});
}
"""

FILLED = "filled"     # what a scan says of a filled field whose value it does not keep


def sensitive_field(element, config=None):
    """Whether a field's value is private by its name, id, autocomplete or label (crawl_words.json
    "sensitive_fields", word starts: "pin" is not in "shipping"; the call's config's "words" adds its own:
    call_words, NEW-171), or a password or card field (field_kind)."""

    flat = _flatten(element)
    attributes = flat.get("attributes") or {}
    if field_kind(flat, config) in ("password", "card"):
        return True
    words = " ".join(str(part) for part in (attributes.get("name"), attributes.get("id"),
                                            attributes.get("autocomplete"), flat.get("label"), _name(flat))
                     if part).lower()
    return any(re.search(r"(?<![a-z])" + re.escape(str(cue).lower()), words)
               for cue in call_words(config).get("sensitive_fields") or [])


def form_value(element, value, kind, config=None):
    """The formValue a scan keeps of a field's live value (SEC-89): a box's 'on' / 'off', a select's chosen option
    unless the field is private (sensitive_field), else only whether it is filled ("filled" or "")."""

    if value is None:
        return None
    if kind == "check" or kind == "select" and not sensitive_field(element, config):
        return value
    return FILLED if value else ""


def add_form_values(page, scan, config=None):
    """Adds element.formValue (the field's live value) to the scan's form fields; private ones by the words of
    the crawl's config (sensitive_field). Returns the scan."""

    items = [
        [entry["key"], entry["element"].get("cssPath")]
        for entry in scan.get("elements", [])
        if (entry["element"].get("tag") or "").lower() in ("input", "select", "textarea")
        and entry["element"].get("cssPath") and not entry["element"].get("frame")
    ]
    if not items:
        return scan
    try:
        values = dict(page.evaluate(_FORM_VALUES_SCRIPT, {"items": items,
                                                          "words": list(call_words(config).get("sensitive_fields")
                                                                        or [])}))
    except Exception:
        return scan
    for entry in scan["elements"]:
        found = values.get(entry["key"])
        if found is not None:
            entry["element"]["formValue"] = form_value(entry["element"], *found, config)
    return scan


# The page's language (its lang attribute) and its closed shadow roots.
# A closed shadow root cannot be read, by a scan or by the page's scripts
# outside it: each browser context of a crawl counts the ones the page
# attaches (CLOSED_SHADOW_SCRIPT, run before the page's own scripts), a
# scan says how many are on the page (meta.closed_shadow_roots) and the
# page report names them - what is in them was not crawled.
CLOSED_SHADOW_SCRIPT = """(() => { try {
  const hosts = [], attach = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (init) {
    const root = attach.call(this, init);
    if (init && init.mode === 'closed') hosts.push(new WeakRef(this));
    return root;
  };
  Object.defineProperty(window, '__closedShadowHosts', {
    value: () => hosts.filter((ref) => { const el = ref.deref(); return el && el.isConnected; }).length });
} catch (e) {} })();"""
_PAGE_FACTS_SCRIPT = ("() => [document.documentElement.getAttribute('lang') || '', "
                      "typeof window.__closedShadowHosts === 'function' ? window.__closedShadowHosts() : 0]")


def add_page_language(page, scan):
    """Scan meta.lang: the page's lang attribute ('' when none); meta.closed_shadow_roots when there are any."""

    try:
        lang, closed = page.evaluate(_PAGE_FACTS_SCRIPT)
    except Exception:
        return scan
    meta = scan.setdefault("meta", {})
    meta["lang"] = str(lang or "").strip()
    if closed:
        meta["closed_shadow_roots"] = int(closed)
    return scan
