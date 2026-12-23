"""
Match: the element on the page a failing step meant.

Evidence for the step (what it acted on when it passed):
    the baseline's fingerprint, when a passing run recorded one
    the existing selector (selectors.evidence: id, classes, test id, role
    and name, text, tag, attributes) - the script passed with it before
    the words of the keywords calling it and of its variable
    ("Click Checkout" > Click ${CHECKOUT_BUTTON}: checkout)

Candidates: the scan's elements on the page, those of the action's kind
first (a click: buttons and links; a fill: text fields ...).

    code      each candidate scored 0..1 on the evidence there is (names,
              words, id, test id, attributes, classes, tag and role,
              nearby text and section, the action's kind); the best one
              is taken when it scores at least match.min_score and is
              match.min_margin ahead of the next
    models    otherwise the providers of the chain in order (config
              "chain": code -> ollama -> claude -> claude_mcp, each on
              or off), shown the step and the best candidates; the first
              that names a candidate decides. A key not shown is not
              taken; Claude is asked at most providers.claude.max_calls_per_run
              times a run. A model's pick is used only when it can do the
              step's action, scores at least match.model_min_score and is
              named like the step's element (a word in common, one of
              match.same_words, or match.model_min_name alike) - else
              "no confident match"
    claude_mcp  the last layer (on by default): Claude through selfheal's
              tools (models/claude_mcp.py) - it starts with what the layers
              before tried and why each pick was rejected, searches all the
              page's elements and proposes one, checked on the live page

A step that names a value (values_of: a token holding a digit in the
selector's name, text or test id - a record reference, a number, a
code) acts on that value: only elements carrying the same value are
candidates (carrying), whatever an element showing another value
scores - a heal never changes which record a step acts on. When none
carries it, the decision says the value is not on the page
(decision["missing_value"]: {"value", "url"}) and no layer is asked.

The element is used by its best selector (selectors.best). Each layer's
pick is checked (find's check: one match on the live page); a
pick with no usable selector, or one the check rejects, is kept in
"rejected" and the next layer is asked - only when no layer's pick works
is there no match. A layer's limits (providers.<name>: max_calls_per_run,
max_calls_per_test, max_tokens_per_run) skip it with the reason. Every
decision is returned with its evidence for the report.

Usage:
    matcher = Matcher(config); matcher.new_test()    (at each test: max_calls_per_test)
    decision = matcher.find(step, scan, baseline, page, check)
    decision -> {"key", "selector", "score", "by", "reason", "candidates", "asked", "usage", "rejected", "trail"}
                (+ "missing_value" when the step's value is on no element)
"""

import json
import math
import re
from difflib import SequenceMatcher

from selfheal import config as settings
from selfheal.models import ModelError, provider
from selfheal.selectors import best, evidence, words


# ============================================================
# Configuration
# ============================================================

NO_MATCH = "NO_MATCH"
STOP_WORDS = {
    "click", "fill", "type", "text", "get", "set", "select", "check", "uncheck", "button", "btn", "input", "field",
    "link", "the", "a", "an", "on", "to", "of", "and", "in", "page", "element", "locator", "value", "enter",
    "press", "keys", "hover", "selector", "option", "options", "by", "with", "wait", "for", "verify", "should",
    "be", "is", "secret", "clear", "focus", "tap", "id", "css", "xpath", "role", "name", "my", "your", "as",
}
KINDS = {
    "clickable": ({"button", "a", "summary", "option", "label"},
                  {"button", "link", "checkbox", "radio", "tab", "menuitem", "menuitemcheckbox", "option",
                   "switch", "treeitem", "combobox"},
                  {"submit", "button", "reset", "checkbox", "radio", "image"}),
    "editable": ({"textarea", "input"}, {"textbox", "searchbox", "combobox", "spinbutton"}, None),
    "selectable": ({"select"}, {"combobox", "listbox"}, None),
    "checkable": (set(), {"checkbox", "radio", "switch"}, {"checkbox", "radio"}),
}
WEIGHTS = {"names": 0.35, "words": 0.25, "id": 0.25, "testid": 0.25, "attributes": 0.15, "classes": 0.1,
           "tag": 0.1, "context": 0.1, "kind": 0.15}
NAME_FIELDS = ("accessibleName", "text", "label", "placeholder", "title", "alt")
ATTRIBUTE_FIELDS = ("name", "type", "placeholder", "href", "aria-label", "title", "alt", "for", "value")
TEST_ID_ATTRIBUTES = ("data-testid", "data-test-id", "data-test", "data-qa", "data-cy", "data-automation-id")
VALUE_PART = re.compile(r"[^\W_]*\d[^\W_]*")     # a run of letters and digits holding a digit: 48213, a1b2, v2
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"selected_key": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["selected_key", "reason"],
}


# ============================================================
# Evidence and candidates
# ============================================================

def norm(text):
    return " ".join(str(text or "").lower().split())


def similar(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def gherkin_words(gherkin):
    """A BDD step's text without its keyword ("When the user pays" -> "the user pays"): evidence, as a name is."""

    text = str((gherkin or {}).get("text") or "")
    return re.sub(r"^\s*(?:Given|When|Then|And|But|\*)\s+", "", text, flags=re.I)


def step_evidence(step, baseline=None):
    """What the step acted on when it passed (see the module docstring)."""

    old = evidence(step.get("inner") or step.get("value") or "")
    known = (baseline or {}).get("fingerprint") or {}
    attributes = dict(old.get("attributes") or {})
    attributes.update({k: v for k, v in (known.get("attributes") or {}).items() if k in ATTRIBUTE_FIELDS})
    testid = old.get("testid") or next((known.get("attributes", {}).get(name) for name in TEST_ID_ATTRIBUTES
                                        if (known.get("attributes") or {}).get(name)), None)
    names = [known.get(field) for field in NAME_FIELDS if known.get(field)]
    names += [old.get(field) for field in ("name", "text") if old.get(field)]
    # Each name the step is known by, its own words: the variable's, and the keyword calling the wrapper(s)
    # with it (step["naming"]) - not the wrappers ("Click As User") nor the test's flow above it.
    sources = list(dict.fromkeys([step.get("variable") or "", step.get("naming") or "",
                                  step.get("locator_name") or ""]))
    word_sets = [list(dict.fromkeys(w for w in words(source) if w not in STOP_WORDS and len(w) > 1))
                 for source in sources]
    section = known.get("section") or {}
    return {
        "names": list(dict.fromkeys(n for n in names if n)),
        "words": [found for found in word_sets if found],
        # A BDD step's sentence ("the user goes to Checkout"): its own set, of which only the words some element on
        # the page holds count (ranked) - a sentence's other words ("user", "goes") tell no element apart.
        "gherkin": [w for w in dict.fromkeys(words(gherkin_words(step.get("gherkin"))))
                    if w not in STOP_WORDS and len(w) > 1],
        "id": known.get("id") or old.get("id"),
        "testid": testid,
        "attributes": {k: v for k, v in attributes.items() if k in ATTRIBUTE_FIELDS and v},
        "classes": known.get("classes") or old.get("classes") or [],
        "tag": known.get("tag") or old.get("tag"),
        "role": known.get("role") or old.get("role"),
        "context": [c for c in (known.get("nearbyText"), section.get("heading"), section.get("label")) if c],
        "kind": step.get("kind") or "any",
    }


def values_of(*texts):
    """
    The values texts carry: each run of letters and digits holding a digit
    ("R-48213" -> {"48213"}, "row a1b2" -> {"a1b2"}), lower-case. Recognised by
    shape alone, so any application's references, numbers and codes are values.
    """

    return {part.lower() for text in texts if text for part in VALUE_PART.findall(str(text))}


def step_values(step):
    """The values the step's own selector names (its name, text or test id as this run wrote them, not a baseline)."""

    old = evidence(step.get("inner") or step.get("value") or "")
    return values_of(old.get("name"), old.get("text"), old.get("testid"))


def carrying(values, profile):
    """True when the element shows or holds every one of the values (its names, id, test id or attributes)."""

    if not values:
        return True
    attributes = profile.get("attributes") or {}
    held = values_of(*(profile.get(field) for field in NAME_FIELDS), profile.get("id"), *attributes.values())
    return values <= held


def kind_of(profile):
    """The kinds an element is: {"clickable", "editable", "selectable", "checkable"}."""

    tag, role = (profile.get("tag") or "").lower(), (profile.get("role") or "").lower()
    input_type = (profile.get("type") or (profile.get("attributes") or {}).get("type") or "text").lower()
    found = set()
    for kind, (tags, roles, input_types) in KINDS.items():
        if tag == "input" and input_types is not None:
            if input_type in input_types:
                found.add(kind)
            continue
        if tag == "input" and kind == "editable" and input_type in KINDS["clickable"][2]:
            continue
        if tag in tags or role in roles:
            found.add(kind)
    return found


def candidates(scan):
    """The scan's elements with something to act on: [{"key", "profile", "selectors"}]."""

    found = []
    for entry in (scan or {}).get("elements") or []:
        profile = entry.get("element") or {}
        rect = profile.get("rect") or {}
        if rect and (not rect.get("width") or not rect.get("height")):
            continue
        found.append({"key": entry.get("key"), "profile": profile,
                      "selectors": entry.get("selectors") or profile.get("selectors") or []})
    return found


# ============================================================
# Code
# ============================================================

def candidate_words(profile):
    attributes = profile.get("attributes") or {}
    return set(words(*(profile.get(field) for field in NAME_FIELDS), profile.get("id"),
                     *(profile.get("classes") or []), *attributes.values()))


def word_weights(evidence_, pool):
    """
    {word: weight} of the evidence words: a word most candidates hold
    (a class every header link has) tells them apart little, one few
    hold tells much (log of how rare it is among the candidates).
    """

    total = len(pool)
    found = {}
    for word in {w for words_ in evidence_["words"] for w in words_}:
        holding = sum(1 for candidate in pool if word in candidate["words"])
        found[word] = math.log((total + 1) / (holding + 1)) if total else 1.0
    return found


def score(evidence_, profile, weights=None, mine=None):
    """(0..1, {feature: 0..1}) of a candidate against the evidence; features with no evidence left out."""

    parts = {}
    names = [profile.get(field) for field in NAME_FIELDS if profile.get(field)]
    if evidence_["names"]:
        parts["names"] = max((similar(e, n) for e in evidence_["names"] for n in names), default=0.0)
    if evidence_["words"]:
        mine = candidate_words(profile) if mine is None else mine
        weights = weights or {}
        fractions = []
        for found in evidence_["words"]:
            weight = sum(weights.get(w, 1.0) for w in found)
            if weight > 0:
                fractions.append(sum(weights.get(w, 1.0) for w in found if w in mine) / weight)
        if fractions:
            parts["words"] = max(fractions)
    attributes = profile.get("attributes") or {}
    if evidence_["id"]:
        own = profile.get("id") or attributes.get("id")
        parts["id"] = 1.0 if own == evidence_["id"] else 0.8 * similar(own, evidence_["id"])
    if evidence_["testid"]:
        own = next((attributes.get(name) for name in TEST_ID_ATTRIBUTES if attributes.get(name)), None)
        parts["testid"] = 1.0 if own == evidence_["testid"] else 0.8 * similar(own, evidence_["testid"])
    if evidence_["attributes"]:
        same = sum(1 for k, v in evidence_["attributes"].items() if norm(attributes.get(k)) == norm(v))
        parts["attributes"] = same / len(evidence_["attributes"])
    if evidence_["classes"]:
        mine, theirs = set(profile.get("classes") or []), set(evidence_["classes"])
        parts["classes"] = len(mine & theirs) / len(mine | theirs) if mine | theirs else 0.0
    if evidence_["tag"] or evidence_["role"]:
        parts["tag"] = 1.0 if ((evidence_["tag"] and evidence_["tag"] == (profile.get("tag") or "").lower())
                               or (evidence_["role"] and evidence_["role"] == (profile.get("role") or "").lower())) \
            else 0.0
    if evidence_["context"]:
        section = profile.get("section") or {}
        theirs = [profile.get("nearbyText"), section.get("heading"), section.get("label")]
        parts["context"] = max((similar(e, t) for e in evidence_["context"] for t in theirs if t), default=0.0)
    parts["kind"] = 1.0 if evidence_["kind"] == "any" or evidence_["kind"] in kind_of(profile) else 0.0

    total = sum(WEIGHTS[name] for name in parts)
    return (sum(WEIGHTS[name] * value for name, value in parts.items()) / total if total else 0.0), parts


def ranked(step, scan, baseline=None):
    """The candidates scored by code, best first: [{"key", "score", "parts", "profile", "selectors"}]."""

    evidence_ = step_evidence(step, baseline)
    pool = [{**candidate, "words": candidate_words(candidate["profile"])} for candidate in candidates(scan)]
    held = [w for w in evidence_.pop("gherkin", None) or [] if any(w in candidate["words"] for candidate in pool)]
    if held:
        evidence_["words"] = evidence_["words"] + [held]
    weights = word_weights(evidence_, pool)
    found = []
    for candidate in pool:
        value, parts = score(evidence_, candidate["profile"], weights, candidate.pop("words"))
        found.append({**candidate, "score": round(value, 3), "parts": parts})
    return sorted(found, key=lambda c: -c["score"]), evidence_


# ============================================================
# Models
# ============================================================

def name_terms(*texts):
    """The words that name an element (no keyword or markup words, no numbers)."""

    return {w for w in words(*texts) if w not in STOP_WORDS and len(w) > 1 and not w.isdigit()}


def unconfident(evidence_, candidate, match_settings):
    """
    Why a model's pick is not used (None: it is): it cannot do the step's
    action, scores under match.model_min_score, or its name does not agree
    with what the step knows of its element (match.model_min_name,
    match.same_words). A model is never the only judge of which element.
    """

    profile = candidate["profile"]
    if candidate["parts"].get("kind") != 1.0:
        what = profile.get("role") or profile.get("tag") or "element"
        return f"cannot be the step's {evidence_.get('kind')} element (it is a {what})"
    floor = float(match_settings.get("model_min_score", 0.0))
    if candidate["score"] < floor:
        return f"scored {candidate['score']} (needs {floor})"
    attributes = profile.get("attributes") or {}
    testid = next((attributes.get(n) for n in TEST_ID_ATTRIBUTES if attributes.get(n)), None)
    step_terms = name_terms(*evidence_.get("names") or [], *(w for found in evidence_.get("words") or []
                                                              for w in found),
                            evidence_.get("id"), evidence_.get("testid"))
    if not step_terms:
        return "has nothing to be checked against: the step tells no name of its element"
    for group in match_settings.get("same_words") or []:
        group = {str(w).lower() for w in group}
        if group & step_terms:
            step_terms |= group
    names = [profile.get(field) for field in NAME_FIELDS if profile.get(field)]
    mine = name_terms(*names, profile.get("id"), testid, attributes.get("aria-label"), attributes.get("title"),
                      attributes.get("name"))
    if step_terms & mine:
        return None
    alike = max((similar(e, n) for e in evidence_.get("names") or [] for n in names), default=0.0)
    if alike >= float(match_settings.get("model_min_name", 0.5)):
        return None
    shown_name = (profile.get("accessibleName") or profile.get("text") or profile.get("id") or "")[:40]
    return (f"is named '{shown_name}', which shares no word with what the step names "
            f"({', '.join(sorted(step_terms)[:6])})")


def shown(candidate):
    """A candidate as a model sees it."""

    profile = candidate["profile"]
    attributes = profile.get("attributes") or {}
    section = profile.get("section") or {}
    return {key: value for key, value in {
        "key": candidate["key"], "tag": profile.get("tag"), "role": profile.get("role"),
        "name": profile.get("accessibleName"), "text": (profile.get("text") or "")[:80] or None,
        "id": profile.get("id"), "testid": next((attributes.get(n) for n in TEST_ID_ATTRIBUTES if attributes.get(n)),
                                                None),
        "classes": profile.get("classes") or None, "placeholder": profile.get("placeholder"),
        "nearby": profile.get("nearbyText"), "section": section.get("heading") or section.get("label"),
    }.items() if value not in (None, "", [])}


def prompt_for(step, evidence_, shown_candidates, page):
    from selfheal.models.mcp_tools import page_data

    known = {k: v for k, v in evidence_.items() if v not in (None, "", [], {}) and k != "kind"}
    return (
        "A test step's element is no longer found by its selector. The step passed before with it.\n"
        "Pick the element on the page the step means, or NO_MATCH when none of them is that element.\n\n"
        "Step (from the test script):\n" + json.dumps({
            "keywords": step.get("keywords"), "action": step.get("keyword"),
            "selector": step.get("inner") or step.get("value"), "variable": step.get("variable"),
        }, ensure_ascii=False, indent=1)
        + ("\n\nWhat it acted on when it passed:\n" + page_data(known) if known else "")
        + "\n\nPage:\n" + page_data(page or {})
        + "\n\nElements on the page:\n" + page_data(shown_candidates, lines=True)
        + "\n\nAnswer: {\"selected_key\": one key above or \"NO_MATCH\", \"reason\": a short reason}."
    )


def mcp_case(step, evidence_, ranking, decision, page):
    """What Claude MCP starts with and searches (models/claude_mcp.py, models/mcp_tools.py)."""

    elements = case_elements(ranking)
    return {
        "step": {"keywords": step.get("keywords"), "action": step.get("keyword"),
                 "selector": step.get("inner") or step.get("value"),
                 "variable": step.get("variable"), "kind": evidence_.get("kind"), "what it acted on when it passed": {
                     k: v for k, v in evidence_.items() if v not in (None, "", [], {}) and k != "kind"}},
        "page": page or {}, "tried": list(decision["asked"]), "rejected": list(decision["rejected"]),
        "last_reason": decision["reason"], "elements": elements,
        "top": [{**e["shown"], "score": e["score"]} for e in elements[:5]],
    }


def case_elements(ranking):
    """The ranked candidates as the MCP tools see them (find_elements, element_details)."""

    elements = []
    for candidate in ranking:
        profile = candidate["profile"]
        section = profile.get("section") or {}
        elements.append({
            "key": candidate["key"], "score": candidate["score"], "shown": shown(candidate),
            "kinds": sorted(kind_of(profile)), "selector": best(candidate["selectors"]),
            "details": {key: value for key, value in {
                "label": profile.get("label"), "title": profile.get("title"), "alt": profile.get("alt"),
                "type": profile.get("type"), "attributes": profile.get("attributes") or None,
                "section": section or None, "size": {k: (profile.get("rect") or {}).get(k) for k in ("width", "height")},
            }.items() if value not in (None, "", [], {})},
        })
    return elements


class Matcher:
    """One run's matcher: the chain's providers, and how many times each was asked (this run, this test)."""

    def __init__(self, config, providers=None):
        self.config = config
        self.calls = {}             # provider -> calls this run
        self.test_calls = {}        # provider -> calls this test (new_test)
        self.tokens = {}            # provider -> tokens this run
        self.providers = providers or {}
        self.skipped = {}           # provider -> why it cannot be used here (said once)

    def new_test(self):
        self.test_calls = {}

    def provider(self, name):
        if name not in self.providers:
            self.providers[name] = provider(name, self.config)
            why = self.providers[name].available()
            if why:
                self.skipped[name] = why
        return self.providers[name]

    def limit_reason(self, name):
        """None, or why the provider is not asked now: one of its limits is used."""

        limits = (self.config.get("providers") or {}).get(name) or {}
        if limits.get("max_calls_per_run") is not None and self.calls.get(name, 0) >= int(limits["max_calls_per_run"]):
            return "its limit of calls this run is used"
        if limits.get("max_calls_per_test") is not None and \
                self.test_calls.get(name, 0) >= int(limits["max_calls_per_test"]):
            return "its limit of calls in this test is used"
        if limits.get("max_tokens_per_run") and self.tokens.get(name, 0) >= int(limits["max_tokens_per_run"]):
            return f"its token budget for this run is used ({self.tokens[name]} tokens)"
        return None

    def counted(self, name, usage):
        self.calls[name] = self.calls.get(name, 0) + 1
        self.test_calls[name] = self.test_calls.get(name, 0) + 1
        if usage:
            self.tokens[name] = self.tokens.get(name, 0) + int(usage.get("prompt_tokens") or 0) \
                + int(usage.get("output_tokens") or 0)

    def find(self, step, scan, baseline=None, page=None, check=None):
        """The decision for the step (see the module docstring). check: selector -> None (it works) or why not."""

        match_settings = self.config["match"]
        ranking, evidence_ = ranked(step, scan, baseline)
        values = step_values(step)
        decision = {"key": None, "selector": None, "score": None, "by": None, "reason": "", "candidates": [],
                    "asked": [], "usage": [], "rejected": [], "trail": []}
        if values and ranking:
            ranking = [c for c in ranking if carrying(values, c["profile"])]
            if not ranking:
                value = ", ".join(sorted(values))
                url = (page or {}).get("url") or "the page"
                decision["missing_value"] = {"value": value, "url": (page or {}).get("url")}
                decision["reason"] = (f"the value '{value}' the step acts on is not on the page ({url}): an element "
                                      "showing another value is never used in its place")
                return decision
        top = [{"key": c["key"], "score": c["score"], "name": c["profile"].get("accessibleName")
                or (c["profile"].get("text") or "")[:60]} for c in ranking[:5]]
        decision["candidates"] = top
        if not ranking:
            decision["reason"] = "the page has no elements to choose from"
            return decision

        for name in settings.enabled_chain(self.config):
            if name == "code":
                first = ranking[0]
                margin = first["score"] - (ranking[1]["score"] if len(ranking) > 1 else 0.0)
                decision["asked"].append("code")
                named = first["parts"].get("names")
                if named is not None and named < float(match_settings["min_name"]):
                    decision["reason"] = (f"code: best {first['key']} has a name unlike the step's "
                                          f"({named:.2f} < {match_settings['min_name']})")
                    continue
                if first["score"] >= float(match_settings["min_score"]) and margin >= float(match_settings["min_margin"]):
                    found = self.decided(decision, first, "code", f"scored {first['score']} "
                                         f"({margin:.2f} ahead of the next)", check)
                    if found:
                        return found
                    continue
                decision["reason"] = (f"code: best {first['key']} scored {first['score']}, {margin:.2f} ahead "
                                      f"(needs {match_settings['min_score']} and {match_settings['min_margin']})")
                continue

            model = self.provider(name)
            if name in self.skipped:
                decision["asked"].append(f"{name} (skipped: {self.skipped[name]})")
                continue
            limited = self.limit_reason(name)
            if limited:
                decision["asked"].append(f"{name} (skipped: {limited})")
                continue
            if hasattr(model, "solve"):
                found = self.solved(name, model, step, evidence_, ranking, decision, page, check)
                if found:
                    return found
                continue
            shown_candidates = [shown(c) for c in ranking[:int(match_settings["max_candidates"])]]
            decision["asked"].append(name)
            try:
                answer, usage = model.ask(prompt_for(step, evidence_, shown_candidates, page), ANSWER_SCHEMA)
            except ModelError as error:
                self.counted(name, None)
                decision["reason"] = f"{name}: {error}"
                continue
            self.counted(name, usage)
            decision["usage"].append(usage)
            key = str(answer.get("selected_key") or "")
            chosen = next((c for c in ranking[:len(shown_candidates)] if c["key"] == key), None)
            if chosen is not None:
                found = self.decided(decision, chosen, name, str(answer.get("reason") or "")[:300], check,
                                     evidence_)
                if found:
                    return found
                continue
            decision["reason"] = (f"{name}: {key or NO_MATCH}" if key in ("", NO_MATCH)
                                  else f"{name} named {key!r}, not one of the elements shown")
        return decision

    def solved(self, name, model, step, evidence_, ranking, decision, page, check):
        """A layer that works through tools (claude_mcp): it may look at every candidate."""

        case = mcp_case(step, evidence_, ranking, decision, page)
        decision["asked"].append(name)
        result = model.solve(case, check)
        usage = result.get("usage") or {}
        self.counted(name, usage)
        decision["usage"].append(usage)
        decision["trail"] = result.get("trail") or []
        answer = result.get("answer") or {}
        key = str(answer.get("selected_key") or "")
        if not answer:
            decision["reason"] = f"{name}: {result.get('error') or 'no answer'}"
            return None
        if key in ("", NO_MATCH):
            decision["reason"] = f"{name}: {NO_MATCH} ({answer.get('kind') or 'not_on_page'}: " \
                                 f"{str(answer.get('reason') or '')[:200]})"
            return None
        chosen = next((c for c in ranking if c["key"] == key), None)
        if chosen is None:
            decision["reason"] = f"{name} named {key!r}, not an element of the page"
            return None
        return self.decided(decision, chosen, name, str(answer.get("reason") or "")[:300], check, evidence_)

    def decided(self, decision, candidate, by, reason, check=None, evidence_=None):
        """
        The decision with this candidate - or None when it does not work (kept in decision["rejected"]). A
        model's pick (evidence_ given) is checked first (unconfident): one that fails is no confident match.
        """

        selector = best(candidate["selectors"])
        if evidence_ is not None:
            doubt = unconfident(evidence_, candidate, self.config["match"])
            if doubt:
                decision["rejected"].append({"by": by, "key": candidate["key"], "selector": selector, "why": doubt})
                decision["reason"] = f"no confident match: {by} chose {candidate['key']}, which {doubt}"
                return None
        why = "has no usable unique selector" if not selector else (check(selector) if check else None)
        if why:
            decision["rejected"].append({"by": by, "key": candidate["key"], "selector": selector, "why": why})
            decision["reason"] = f"{by} chose {candidate['key']}, which {why}" if not selector else \
                f"{by} chose {candidate['key']}: its selector {selector} {why}"
            return None
        return {**decision, "key": candidate["key"], "selector": selector, "score": candidate["score"], "by": by,
                "reason": reason, "element": shown(candidate)}
