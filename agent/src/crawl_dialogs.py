"""Dialogs a click opens: their words, questions and the controls they show."""

import re
from crawl_common import _flatten, _name
from crawl_guards import UNNAMED_SUBMIT, system_action
from crawl_popups import _popup_words
from page_names import word_lists

# Why a dialog's confirming button is not clicked (NEW-100): a crawl's skip reason.
DIALOG_CONFIRM = "confirms a dialog"
DIALOG_ROLES = ("dialog", "alertdialog")
# A dialog one can decline (Cancel) with at most this many buttons that act (not closing it, not dialog_safe) asks
# a question: each of them confirms it (dialog_confirms).
MAX_CONFIRM_BUTTONS = 3


def _deny_phrase(text, config):
    """The deny_actions phrase the text has (any letter case, a no-break space is a space), or None."""

    text = " ".join(str(text or "").split()).lower()
    for phrase in config.get("deny_actions") or []:
        if " ".join(str(phrase).split()).lower() in text:
            return str(phrase)
    return None


def dialog_words(element, dialogs=()):
    """
    What the dialog an element is in asks ("Delete this order?"): what the
    live page showed (the element's "dialog", add_dialog_questions: the
    dialog's name, description and whole text, and the deny phrases found
    in it), its "section" when the scanner says that is a dialog, and the
    words of a dialog of `dialogs` (dialog_questions) the element is in -
    by the scan alone: its CSS path or XPath goes through the dialog's (its
    path, or its id: '#ask > button'), or its section is named as the
    dialog is. "" when it is in none.
    """

    flat = _flatten(element)
    parts = []
    own = flat.get("dialog")
    if isinstance(own, dict):
        parts += [own.get("name"), own.get("label"), own.get("heading"), own.get("text")]
        parts += list(own.get("deny") or [])
    section = flat.get("section")
    in_section = isinstance(section, dict) and str(section.get("role") or "").lower() in DIALOG_ROLES
    if in_section:
        parts += [section.get("label"), section.get("heading")]
    for dialog in dialogs:
        if _inside(flat, dialog, section if in_section else None):
            parts.append(dialog["words"])
    return " ".join(str(part) for part in parts if part)


def _is_dialog(flat):
    """Whether a scan element is a dialog itself: role dialog / alertdialog, aria-modal="true", an open <dialog>."""

    attributes = flat.get("attributes") or {}
    tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
    return (str(flat.get("role") or attributes.get("role") or "").lower() in DIALOG_ROLES
            or str(attributes.get("aria-modal") or "").lower() == "true"
            or (tag == "dialog" and "open" in attributes))


def in_dialog(flat, dialogs=()):
    """Whether a scan element is in a dialog (role dialog / alertdialog, aria-modal, an open <dialog>; a nested one
    too): _dialog_of."""

    return _dialog_of(flat, dialogs) is not None


def _dialog_of(flat, dialogs=()):
    """
    The dialog a scan element is in, as a key alike for every element of that
    dialog in one scan, or None: as the live page showed it (its "dialog" how
    "dialog", add_dialog_questions: the nearest dialog), else the innermost
    dialog of dialog_questions it is in, else its scanner section. Not the
    role-less boxes and layers add_dialog_questions also judges: they count
    when they ask a denied action (dialog_words). The key's first part is
    "alert" for an alertdialog.
    """

    own = flat.get("dialog")
    if isinstance(own, dict) and own.get("how") == "dialog":
        return ("dialog", str(own.get("name") or ""), str(own.get("text") or "")[:MAX_LAYER_TEXT])
    holding = [dialog for dialog in dialogs if _inside(flat, dialog)]
    if holding:
        inner = max(holding, key=lambda dialog: max((len(path) for path in dialog["css"] + dialog["xpath"]),
                                                    default=0))
        return ("alert" if inner.get("role") == "alertdialog" else "dialog", "path", tuple(inner["css"][:1]),
                tuple(inner["xpath"][:1]))
    section = flat.get("section")
    role = str(section.get("role") or "").lower() if isinstance(section, dict) else ""
    if role in DIALOG_ROLES:
        return ("alert" if role == "alertdialog" else "dialog", "section", str(section.get("label") or ""))
    return None


def _button(flat):
    """A button that acts when clicked (not a field, a link, a tab, a check box, nor a button that opens, shows
    or presses something in place: aria-expanded / aria-pressed / aria-haspopup / aria-checked)."""

    attributes = flat.get("attributes") or {}
    tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
    role = str(flat.get("role") or "").lower()
    kind = str(attributes.get("type") or flat.get("type") or "").lower()
    if any(attributes.get(name) is not None for name in ("aria-expanded", "aria-pressed", "aria-haspopup",
                                                         "aria-checked")):
        return False
    return role == "button" or (tag == "button" and role in ("", "button")) or (
        tag == "input" and kind in ("submit", "button", "image"))


def dialog_confirm_allowed(config):
    """Whether the crawl may confirm dialogs: its config sets "allow_dialog_confirm": true (NEW-100)."""

    return (config or {}).get("allow_dialog_confirm") is True


def _place(flat):
    return str(flat.get("cssPath") or flat.get("xpath") or "")


def dialog_confirms(scan, config, dialogs=None):
    """
    Where (CSS path, else XPath) the buttons of a scan that confirm what their dialog asks are (NEW-100): of a
    dialog's buttons that do not only close it (Cancel: _closes_only) and are not named by a crawl_words.json
    "dialog_safe" word (Next, Back), whatever else they are named ("Finish" with no deny phrase) - all of
    them in an alertdialog or in a dialog one can decline (a "dialog_decline" button: Cancel, No) with at most
    MAX_CONFIRM_BUTTONS such buttons (a question), else those beside its declining button and those sending its
    form. A dialog's single such button confirms it too (NEW-131): with no way to decline ("Finish" alone,
    or beside "Got it") it is the dialog's one way on - unless the dialog can be left by a closing control and that
    button opens a choice inside it (a "dialog_choose" word: "Change your shipping country" beside "Continue to
    shop", _opens_a_choice) while the dialog shows no choice yet (NEW-172: beside a list, options or a picker the
    same words commit the choice shown - "Switch plan" under the plans): a popup offering a choice, worked
    through. A consent popup's accept control ("Accept all" on a dialog about cookies: crawl_words.json popup
    "consent" / "accept", the words the popup closer clicks by - _consent_accept) confirms nothing (NEW-172). A
    notice moved on from ("Continue to shop", "Got it") with several such buttons asks nothing: they only move
    within it (a country and a language chooser). Never clicked, so the browser's write guard is a second line,
    not the only one - unless the config allows it (dialog_confirm_allowed). dialogs: dialog_questions of the scan
    (read when not given).
    """

    if dialog_confirm_allowed(config):
        return frozenset()
    if dialogs is None:
        dialogs = dialog_questions(scan)
    words = word_lists(config)
    popup = _popup_words(config)
    safe = {str(word).lower() for word in words.get("dialog_safe") or []}
    decline = {str(word).lower() for word in words.get("dialog_decline") or []}
    choose = [str(word).lower() for word in words.get("dialog_choose") or [] if str(word).strip()]
    groups, choosing = {}, set()
    for entry in (scan or {}).get("elements", []):
        flat = _flatten(entry)
        if flat.get("textPass"):
            continue
        if _shows_a_choice(flat):
            key = _dialog_of(flat, dialogs)
            if key is not None:
                choosing.add(key)
        if _button(flat) and _place(flat):
            key = _dialog_of(flat, dialogs)
            if key is not None:
                groups.setdefault(key, []).append(flat)
    found = set()
    for key, buttons in groups.items():
        closing = [flat for flat in buttons if _closes_only(flat, config)]
        declining = [flat for flat in closing if _button_name(flat) in decline
                     or str((flat.get("attributes") or {}).get("aria-label") or "").strip().lower() in decline]
        beside = {_place(flat).rsplit(" > ", 1)[0] for flat in declining}
        acting = [flat for flat in buttons if flat not in closing and _button_name(flat) not in safe]
        lone = len(acting) == 1 and not (closing and key not in choosing and _opens_a_choice(acting[0], choose))
        question = key[0] == "alert" or lone or (declining and len(acting) <= MAX_CONFIRM_BUTTONS)
        consent = key[0] != "alert" and _about_consent(key, dialogs, popup["consent"])
        found.update(_place(flat) for flat in acting
                     if (question or _place(flat).rsplit(" > ", 1)[0] in beside or _form_submit(flat))
                     and not (consent and _consent_accept(flat, popup)))
    return frozenset(found)


CHOICE_ROLES = ("listbox", "option", "radio", "radiogroup", "menu", "menuitemradio", "combobox", "tree", "grid")


def _shows_a_choice(flat):
    """Whether a scan element is a choice shown: a select, a radio button, a list box, its options, a menu."""

    attributes = flat.get("attributes") or {}
    tag = str(flat.get("tag") or flat.get("tagName") or "").lower()
    role = str(flat.get("role") or attributes.get("role") or "").lower()
    return tag == "select" or role in CHOICE_ROLES or (
        tag == "input" and str(attributes.get("type") or flat.get("type") or "").lower() == "radio")


def _opens_a_choice(flat, choose):
    """Whether a dialog's button opens a choice inside it: its name starts with a crawl_words.json "dialog_choose"
    word ("Change your shipping country"), a whole word. (dialog_confirms asks besides that its dialog shows no
    choice yet: a choose word beside one commits it.)"""

    name = _button_name(flat)
    return any(re.match(rf"{re.escape(' '.join(word.split()))}(?!\w)", name) for word in choose)


def _about_consent(key, dialogs, consent_words):
    """
    Whether a dialog (its dialog_confirms group key) is about cookies / consent, as the popup closer judges a popup
    (crawl_popups aboutConsent): crawl_words.json popup "consent" words in what names it - its accessible name or
    label, its id - or, with no name, its opening sentence; never any text in it (a sign-in dialog with a cookie
    footer is no consent banner, SEC-85).
    """

    if key[1] == "path":
        dialog = next((d for d in dialogs if tuple(d["css"][:1]) == key[2] and tuple(d["xpath"][:1]) == key[3]), {})
        name, text = dialog.get("name") or "", dialog.get("words") or ""
        ids = " ".join(path[1:] for path in dialog.get("css") or [] if path.startswith("#"))
    else:
        name, text, ids = key[1], (key[2] if len(key) > 2 and key[1] != "section" else ""), ""
        if key[1] == "section":
            name = key[2]
    lead = "" if name.strip() else re.split(r"(?<=[.!?])\s", str(text).strip(), maxsplit=1)[0][:300]
    names = " ".join((name, ids, lead)).lower()
    return any(str(word).lower() in names for word in consent_words or () if str(word).strip())


def _consent_accept(flat, popup):
    """A consent popup's accept control: its name is a popup "accept" word ("Accept all", "I agree") as the popup
    closer reads it, and no "avoid" word or deny phrase ("Accept and subscribe")."""

    name = _button_name(flat)

    def has(text, words):
        return any(text == w if len(w) <= 2 else (text == w or text.startswith(w + " ") or f" {w} " in f" {text} ")
                   for w in words if w)

    return (bool(name) and has(name, popup["accept"]) and not has(name, popup["avoid"])
            and not has(name, popup["deny"]))


def _button_name(flat):
    return " ".join(str(_name(flat) or flat.get("text") or (flat.get("attributes") or {}).get("aria-label")
                        or "").split()).lower()


def _inside(flat, dialog, section=None):
    """Whether a scan element is in a dialog of dialog_questions: its CSS path / XPath goes through the
    dialog's, or the scanner's section of the element (a dialog) has the dialog's name."""

    css, xpath = str(flat.get("cssPath") or ""), str(flat.get("xpath") or "")
    if any(css.startswith(anchor + " >") or css.startswith(anchor + " >>") for anchor in dialog["css"]):
        return True
    if any(xpath.startswith(anchor + "/") for anchor in dialog["xpath"]):
        return True
    label = " ".join(str((section or {}).get("label") or "").split()).lower()
    return bool(label) and label == dialog["name"].lower()


def dialog_questions(scan):
    """
    The dialogs (role dialog / alertdialog) a scan shows, each as {"css",
    "xpath": the paths an element inside starts with (its own, and '#id'
    / '//*[@id="id"]' when it has an id: the scanner anchors its controls'
    paths there), "name", "words": its accessible name and its text without
    the words of the controls inside it} - what the dialog asks, not its
    buttons' labels (an "Edit" dialog with a "Delete" button does not ask
    to delete). The scanner cuts a text at 120 characters and lists no
    <dialog> element: add_dialog_questions reads the live page for both.
    """

    flats = [_flatten(entry) for entry in (scan or {}).get("elements", [])]
    found = []
    for flat in flats:
        if not _is_dialog(flat):
            continue
        ident = str(flat.get("id") or (flat.get("attributes") or {}).get("id") or "")
        css = [p for p in (str(flat.get("cssPath") or ""),) if p]
        xpath = [p for p in (str(flat.get("xpath") or ""),) if p]
        if ident and re.fullmatch(r"[A-Za-z][\w-]*", ident):
            css.append(f"#{ident}")
            xpath.append(f'//*[@id="{ident}"]')
        text = " ".join(str(flat.get("text") or "").split())
        name = " ".join(str(flat.get("accessibleName") or "").split())
        dialog = {"css": css, "xpath": xpath, "name": name, "words": "",
                  "role": str(flat.get("role") or (flat.get("attributes") or {}).get("role") or "").lower()}
        for inner in flats:
            if inner is not flat and _is_control(inner) and _inside(inner, dialog):
                for words in {" ".join(str(inner.get(k) or "").split()) for k in ("text", "accessibleName")} - {""}:
                    text = re.sub(rf"(?<!\w){re.escape(words)}(?!\w)", " ", text)
                    name = "" if name == words else name
        dialog["words"] = " ".join(" ".join(part for part in (name, text) if part).split())
        found.append(dialog)
    return found


# The dialog each element of a scan is in, read on the live page, and what
# it asks: its name (aria-label, aria-labelledby, aria-describedby) and its
# shown text outside its controls, MAX_DIALOG_TEXT characters, with the
# deny phrases found in all of it (none is lost to the cut). The boxes a
# control is in are judged from the nearest outwards, and the first that
# asks a denied action decides:
#   dialog  role dialog / alertdialog, aria-modal, an open <dialog>: the
#           nearest one ends the search
#   layer   a role-less fixed layer of a third of the screen or more (the
#           popup closer's overlay)
#   box     any other box laid over the page: fixed or absolute - or
#           relative / sticky with its own z-index (stacked) - that lies
#           over other content at its middle (a small confirmation box
#           whose dimmed backdrop is a sibling element), or that the last
#           action showed with a few controls, none shown before (fresh)
#   new     the largest part around the control that holds only controls
#           the last action showed (mark_shown_controls), at most
#           MAX_NEW_PART_CONTROLS of them: a question shown inline
#   again   a part of a few controls whose words are those of a question
#           judged to ask a denied action in an earlier scan of the page
#           (add_dialog_questions `questions`): still the same question
#           when a later action, not the one that showed it, made the state
# A role-less one (layer, box, new) never holds the page's main part and
# has a short text (MAX_LAYER_TEXT): a question, not an application's frame.
# An application's frame - a landmark (header, footer, navigation, aside) or
# a bar along an edge of the screen (a fixed header, a sidebar) - is no layer
# or box while it was there before the last action (one of its controls was
# shown before it, or nothing is known of before: the first load, a page
# drawn anew) and holds no question remembered as asking a denied action: a
# drawer or a bottom sheet an action opens is judged as a layer or a box,
# however many controls it holds. "Shown by the last
# action" needs the action to have left the page in place (a control shown
# before it is still shown): a page drawn anew shows nothing "new".
MAX_DIALOG_TEXT = 2000
MAX_LAYER_TEXT = 1500
MAX_NEW_PART_CONTROLS = 6

# What counts as a control on the live page (the dialog script and mark_shown_controls).
_LIVE_CONTROLS = (
    "button, a[href], input, select, textarea, option, summary, [role=button], [role=link], "
    "[role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], [role=tab], [role=checkbox], [role=radio], "
    "[role=switch], [role=option], [role=combobox], [role=textbox], [role=searchbox]")

_MARK_SHOWN_SCRIPT = r"""
(controls) => {
  const shown = (el) => (typeof el.checkVisibility === "function")
    ? el.checkVisibility({ visibilityProperty: true }) : el.getClientRects().length > 0;
  window.__crawlShownBefore = [...document.querySelectorAll(controls)].filter(shown);
}
"""


def mark_shown_controls(page):
    """
    Notes on the live page the controls shown before an action, so the
    dialog script (add_dialog_questions, kind "new") can tell the controls
    the action showed - a question asked inline, in a box of no known
    shape. Read once by the next scan; gone with a page load.
    """

    try:
        page.evaluate(_MARK_SHOWN_SCRIPT, _LIVE_CONTROLS)
    except Exception:
        pass   # the scan still judges dialogs by their structure


_DIALOG_SCRIPT = r"""
(args) => {
  const norm = (t) => (t || "").replace(/\s+/g, " ").trim();
  const deny = (args.deny || []).map((d) => norm(d).toLowerCase()).filter(Boolean);
  const vw = innerWidth, vh = innerHeight, screen = vw * vh;
  const CONTROLS = args.controls;
  const marked = window.__crawlShownBefore;      // the controls shown before the last action, read once
  try { delete window.__crawlShownBefore; } catch (e) {}
  const parentOf = (n) => n.parentElement || (n.getRootNode() instanceof ShadowRoot ? n.getRootNode().host : null);
  const shown = (el) => (typeof el.checkVisibility === "function")
    ? el.checkVisibility({ visibilityProperty: true }) : el.getClientRects().length > 0;
  // Against them only when the action left the page in place: one of them is still shown.
  const before = Array.isArray(marked) && marked.some((c) => c.isConnected && shown(c)) ? new Set(marked) : null;
  const holdsMain = (el) => el.matches("main, [role=main]") || !!el.querySelector("main, [role=main]");
  const controlsIn = (n) => [...n.querySelectorAll(CONTROLS)].filter(shown);
  // Shown by the last action: a few controls, none of them shown before it.
  const fresh = (el) => {
    if (!before) return false;
    const inside = controlsIn(el);
    return inside.length > 0 && inside.length <= args.newControls && !inside.some((c) => before.has(c));
  };
  // An application's frame: a landmark, or a bar along an edge of the screen (a fixed header, a sidebar).
  const LANDMARKS = "header, footer, nav, aside, [role=banner], [role=navigation], [role=contentinfo], " +
                    "[role=complementary]";
  const EDGE = 2;
  const frame = (el, r) => {
    if (el.matches(LANDMARKS) || el.querySelector("nav, [role=navigation]")) return true;
    const wide = r.width >= 0.75 * vw && r.height < 0.5 * vh && (r.top <= EDGE || r.bottom >= vh - EDGE);
    const tall = r.height >= 0.75 * vh && r.width < 0.5 * vw && (r.left <= EDGE || r.right >= vw - EDGE);
    return wide || tall;
  };
  // The role-less questions asking a denied action judged now, and those judged in earlier scans of the page.
  const asking = new Set();
  const remembered = new Set(args.questions || []);
  // A frame is the application's while it was there before the last action - one of its controls shown
  // before it, or nothing known of before (the page's first load, a page drawn anew) - and it is no question
  // judged earlier to ask a denied action. A drawer or a sheet an action opens is no frame, however many
  // controls it holds.
  const existed = (el) => !before || controlsIn(el).some((c) => before.has(c));
  const ownFrame = (el, r) => frame(el, r) && existed(el) && !(remembered.size && remembered.has(textOf(el)));
  // Over other content at its middle: an element there is neither in the box nor around it.
  const overlaps = (el, r) => {
    const left = Math.max(r.left, 0), right = Math.min(r.right, vw);
    const top = Math.max(r.top, 0), bottom = Math.min(r.bottom, vh);
    if (right <= left || bottom <= top) return false;
    const under = document.elementsFromPoint((left + right) / 2, (top + bottom) / 2);
    return under.some((n) => n !== el && !el.contains(n) && !n.contains(el));
  };
  const byIds = (ids) => (ids || "").split(/\s+/).map((id) => id && document.getElementById(id))
    .filter(Boolean).map((n) => norm(n.textContent)).join(" ");
  const textOf = (dialog) => {
    const parts = [];
    const walker = document.createTreeWalker(dialog, NodeFilter.SHOW_TEXT);
    for (let t = walker.nextNode(); t; t = walker.nextNode()) {
      const p = t.parentElement;
      if (!p || p.closest("script, style, template, noscript")) continue;
      const control = p.closest(CONTROLS);
      if (control && control !== dialog && dialog.contains(control)) continue;
      if (!shown(p)) continue;
      const words = norm(t.textContent);
      if (words) parts.push(words);
    }
    return norm(parts.join(" "));
  };
  const kinds = new Map();
  const kind = (el) => {
    if (kinds.has(el)) return kinds.get(el);
    let found = null;
    const role = (el.getAttribute("role") || "").toLowerCase();
    if (role === "dialog" || role === "alertdialog" || el.getAttribute("aria-modal") === "true") found = "dialog";
    else if (el.tagName === "DIALOG") found = el.open ? "dialog" : null;
    else if (el !== document.body && el !== document.documentElement) {
      const s = getComputedStyle(el);
      const stacked = (s.position === "relative" || s.position === "sticky") && s.zIndex !== "auto";
      if ((s.position === "fixed" || s.position === "absolute" || stacked) && s.display !== "none" &&
          !holdsMain(el)) {
        const r = el.getBoundingClientRect();
        const area = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) *
                     Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
        if (s.position === "fixed" && area >= 0.3 * screen) found = ownFrame(el, r) ? null : "layer";
        else if ((overlaps(el, r) && !ownFrame(el, r)) || fresh(el)) found = "box";
      }
    }
    kinds.set(el, found);
    return found;
  };
  // The largest part around a control the last action showed that holds no control shown before it.
  const parts = new Map();
  const onlyNew = (n) => {
    if (parts.has(n)) return parts.get(n);
    let ok = n !== document.body && n !== document.documentElement && !holdsMain(n);
    if (ok) {
      const inside = controlsIn(n);
      ok = inside.length <= args.newControls && !inside.some((c) => before.has(c));
    }
    parts.set(n, ok);
    return ok;
  };
  const newPart = (el) => {
    if (!before || before.has(el) || !shown(el)) return null;
    let part = null;
    for (let n = parentOf(el), depth = 0; n && n.nodeType === 1 && depth < 80; n = parentOf(n), depth++) {
      if (!onlyNew(n)) break;
      part = n;
    }
    return part;
  };
  const asked = new Map();
  const ask = (dialog, how) => {
    if (asked.has(dialog)) return asked.get(dialog);
    const name = norm([dialog.getAttribute("aria-label"), byIds(dialog.getAttribute("aria-labelledby")),
                       byIds(dialog.getAttribute("aria-describedby"))].filter(Boolean).join(" "));
    const text = textOf(dialog);
    let out = null;
    if (how === "dialog" || text.length <= args.layerText) {
      const all = (name + " " + text).toLowerCase();
      const found = deny.filter((d) => all.includes(d));
      out = { name: name.slice(0, 300) || undefined, text: text.slice(0, args.maxText) || undefined,
              deny: found.length ? found : undefined, how };
      if (how !== "dialog" && found.length && text) asking.add(text);
    }
    asked.set(dialog, out);
    return out;
  };
  // The nearest part of a few controls around a control whose words are an earlier question's.
  const small = new Map();      // part -> its words when it holds a few controls, else null
  const again = (el) => {
    if (!remembered.size) return null;
    for (let n = parentOf(el), depth = 0; n && n.nodeType === 1 && depth < 80; n = parentOf(n), depth++) {
      if (!small.has(n)) {
        const few = n !== document.body && n !== document.documentElement && !holdsMain(n) &&
                    controlsIn(n).length <= args.newControls;
        small.set(n, few ? textOf(n) : null);
      }
      const words = small.get(n);
      if (words === null) break;
      if (remembered.has(words)) return n;
    }
    return null;
  };
  const items = args.items.map((css) => {
    let el = null;
    try { el = document.querySelector(css); } catch (e) { return null; }
    if (!el) return null;
    let first = null;
    for (let n = parentOf(el), depth = 0; n && n.nodeType === 1 && depth < 80; n = parentOf(n), depth++) {
      const how = kind(n);
      if (!how) continue;
      const out = ask(n, how);
      if (how === "dialog") return out;     // a dialog's text holds every box inside it
      if (!out) break;                      // a long text: an application's part, and so is all around it
      if (out.deny) return out;
      first = first || out;
    }
    const part = newPart(el);
    if (part) {
      const out = ask(part, "new");
      if (out && out.deny) return out;
      first = first || out;
    }
    const known = again(el);
    if (known) {
      const out = ask(known, "again");
      if (out && out.deny) return out;
    }
    return first;
  });
  return { items, asking: [...asking] };
}
"""


def add_dialog_questions(page, scan, config=None, questions=None):
    """
    Marks each scan element that is in a dialog on the live page with what
    the dialog asks ("dialog": {name, text, deny, how}; _DIALOG_SCRIPT):
    found by structure, not by the scanner's paths or its 120-character
    text, so a question in a paragraph under a "Confirm" title, an
    alertdialog, a <dialog> element and a long text all count when the
    controls are judged (dialog_words, _denied). Elements in a frame or a
    shadow root keep what the scan alone tells. Returns the scan.

    questions: a set the caller keeps over the scans of one page (PageCrawl)
    - the words of each role-less question found to ask a denied action
    are added to it, and a part of a few controls showing those words in a
    later scan is still that question ("again"): its OK stays denied
    whichever action made the later state (another popup opened, a section
    shown while the question stays open), not only the one that showed it.
    """

    entries = [entry for entry in (scan or {}).get("elements", [])
               if isinstance(entry, dict) and isinstance(entry.get("element"), dict)
               and entry["element"].get("cssPath") and not entry["element"].get("frame")
               and " >> " not in str(entry["element"]["cssPath"])]
    if not entries:
        return scan
    try:
        found = page.evaluate(_DIALOG_SCRIPT, {
            "items": [entry["element"]["cssPath"] for entry in entries],
            "deny": [str(phrase) for phrase in (config or {}).get("deny_actions") or []],
            "maxText": MAX_DIALOG_TEXT, "layerText": MAX_LAYER_TEXT,
            "newControls": MAX_NEW_PART_CONTROLS, "controls": _LIVE_CONTROLS,
            "questions": sorted(questions or ())})
    except Exception:
        return scan
    found = found if isinstance(found, dict) else {}
    if questions is not None:
        questions.update(text for text in found.get("asking") or () if isinstance(text, str) and text)
    for entry, asks in zip(entries, found.get("items") or []):
        if isinstance(asks, dict):
            entry["element"]["dialog"] = {key: value for key, value in asks.items() if value}
    return scan


def asked_questions(scan):
    """
    The words of the role-less questions asking a denied action that a
    saved scan's elements were judged in (their "dialog", how layer / box /
    new / again): what add_dialog_questions `questions` holds for a page
    continued from its saved states.
    """

    found = set()
    for entry in (scan or {}).get("elements", []):
        own = entry.get("element", {}).get("dialog") if isinstance(entry, dict) else None
        if isinstance(own, dict) and own.get("deny") and own.get("how") != "dialog" and own.get("text"):
            found.add(str(own["text"]))
    return found


def _is_control(flat):
    """A button, link or field: something a person acts on, not words a dialog asks."""

    tag = str(flat.get("tagName") or flat.get("tag") or "").lower()
    role = str(flat.get("role") or "").lower()
    return tag in ("button", "a", "input", "select", "textarea") or role in (
        "button", "link", "checkbox", "radio", "menuitem", "tab", "switch", "option", "textbox", "combobox")


def _closes_only(flat, config):
    """A control that only closes a dialog (Cancel, Close, No thanks: crawl_words.json popup "close")."""

    name = " ".join(str(_name(flat) or (flat.get("attributes") or {}).get("aria-label") or "").split()).lower()
    return bool(name) and name in _popup_words(config)["close"]


def _denied(element, config, dialog="", confirms=frozenset()):
    """
    The deny_actions phrase an element's name, text, value or link matches, or None. A form's submit control
    with no name and no text (an icon only) is denied too ("unnamed submit"): no deny phrase can name it, and it
    may send the form. dialog: the words of the dialog the element is in (dialog_words): when they have a deny
    phrase ("Delete this order?"), every control of the dialog but one that only closes it (Cancel) is denied
    by it - "OK" there confirms the denied action. A dialog's confirming button (where it is in confirms:
    dialog_confirms of its scan) is denied with no phrase at all (DIALOG_CONFIRM). An acting control naming an
    action on the system ("Inject this failure", a "Simulate an outage" switch) is denied by its
    crawl_words.json "system_actions" word (crawl_guards.system_action, NEW-132).
    """

    flat = _flatten(element)
    attributes = flat.get("attributes") or {}
    haystack = " ".join(
        str(part) for part in (
            _name(flat), flat.get("text"), attributes.get("value"), attributes.get("href"),
            attributes.get("title"), attributes.get("aria-label"),
        ) if part
    )
    phrase = _deny_phrase(haystack, config)
    if phrase:
        return phrase
    phrase = _deny_phrase(dialog, config) if dialog else None
    if phrase and not _closes_only(flat, config):
        return phrase
    if not haystack.strip() and _form_submit(flat):
        return UNNAMED_SUBMIT
    if confirms and _place(flat) in confirms:
        return DIALOG_CONFIRM
    return system_action(flat, config)


def _form_submit(flat):
    """Whether a control sends its form when clicked: a submit or image input, or a button in a form with type
    submit or no type (a button's default)."""

    attributes = flat.get("attributes") or {}
    tag = (flat.get("tag") or "").lower()
    kind = str(attributes.get("type") or flat.get("type") or "").lower()
    if tag == "input":
        return kind in ("submit", "image")
    return tag == "button" and bool(flat.get("form")) and kind in ("", "submit")


def _input_value(element, inputs):
    """The inputs entry whose name appears in the field's name / label / placeholder / id."""

    flat = _flatten(element)
    attributes = flat.get("attributes") or {}
    words = " ".join(
        str(part) for part in (
            _name(flat), flat.get("label"), flat.get("placeholder"), attributes.get("name"),
            attributes.get("id"), attributes.get("placeholder"), attributes.get("type"),
            attributes.get("autocomplete"),
        ) if part
    ).lower()
    for key in sorted(inputs or {}, key=len, reverse=True):
        if key.lower() in words:
            return key
    return None
