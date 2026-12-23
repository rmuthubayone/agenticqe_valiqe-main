"""
Page types of a site crawl: which pages are one type (the first pages of a type are crawled fully, the others get
their scan and links only), what the grouping decided for each page, and how much each type absorbed.

What makes two pages one type is the crawl config's (site.page_types), the defaults as before:
    enabled              true       group pages at all
    similarity           0.7        Jaccard similarity of two pages' control signatures that makes them one type
    full_pages_per_type  2          pages of a type crawled fully; later ones get their scan and links only
    wait_s               120        how long a page waits for the signatures of the pages before it
    signature            ["role", "tag", "parent"]
                                    what a control's kind is made of: role, tag, parent tag, and optionally
                                    "region" (the landmark it is in), "name" (its words, prices and counts
                                    as '#') and "type" (an input's type). Pages of an application built on one
                                    component library share their kinds; "name" tells them apart.
                                    Every page signature of the crawl is made with them (a crawled page, a
                                    page saved from a scan or a tab, a first state replaced or removed); a
                                    report made with other parts says so (page_signature_parts; none: the
                                    default ones) and signatures are compared only like with like (a captured
                                    page's, made with the default parts, is made again from its scan).
    same_template        false      true: only pages of one URL template (/orders/*) are one type
    flag_below           0.5        a page of a type whose structure (its controls with their names and
                                    regions) is less alike than this to the type's first page is listed under
                                    the type's "different" in the run summary: the grouping may be too coarse
    not_one_type         []         a person's verified corrections, what the grouping learns from (NEW-201),
    one_type             []         entered on the Crawl configuration screen, or said of two screens on the
                                    Application map (NEW-217: the crawl there is typed again at once from its
                                    stored scans, type_corrections.py): each line two pages a person
                                    checked, their URLs or URL paths separated by a space ("/a/b /c/d"), that
                                    (a page the crawl reached by steps, not at its own URL - a journey's page,
                                    a flow's - is named by the address pattern the crawl gave it, as the map
                                    shows it: reach:<name>, flow:<path>; NEW-232),
                                    are not one type (not_one_type) or are (one_type). Each is kept (pages of
                                    those URL templates are never / always one type), and together they choose
                                    the look (learn_look): when they say the control kinds alone join pages
                                    that are not alike - or keep apart pages that are -, and the finer look
                                    agrees with them, a page joins a type only when its structure is alike too.
                                    A line that is not two addresses is left out and named in the crawl report
    finer_look           (learned)  true / false: set that choice by hand instead
    forms_apart          (shipped)  {"fields_below": f, "submits_below": s}: two pages that both have a form are
                                    never one type on their likeness alone when their form fields are less alike
                                    than f AND their submit actions (the controls that send the form) less alike
                                    than s - each gets a type of its own and a full crawl (NEW-90). The values
                                    are data: crawl_configs/defaults.json page_type_defaults.forms_apart (every
                                    config gets them); a config's own site.page_types.forms_apart wins, false or
                                    null turns it off. Without either (a config with use_defaults false) it is
                                    off. A person's one_type correction still joins the pages

Why kinds alone join unlike screens (NEW-201): a signature is the SET of control kinds outside the header and
footer. An application built on one component library has few kinds (a form 5 to 7, a page that shows data and
offers only its navigation 1 or 2), so a list, a profile and a dashboard share one signature (1.0) and a form shares
most of another form's (5 of 7: 0.71). No threshold fits every application - the finer look (names too) splits
look-alike forms well but splits a shop's product pages, whose control names carry each product's name - so the
choice is learned from a person's corrections, not set in code.

Why two forms are kept apart (NEW-90): two forms built from one component library share most kinds (a select,
a number field, a submit button), so one form is "alike" to another with different fields and another purpose,
and got only its snapshot. Their fields' names and their submit actions tell them apart; the same form met twice
(same fields, same submit) still shares its type.

Grouping is in crawl order (a page joins the most similar earlier type), so the types of a site depend on the
order its pages were met; the same order gives the same types with any number of workers.

TypeGroups carries the groups forward page by page: each page is compared with the types, never replayed from
the first page (ARC-19: the former replay grew with the square of the pages).

Usage:
    from page_types import TypeRules, TypeGroups, decide_in_order, type_summary
    rules = TypeRules.from_config(config)
    groups = TypeGroups(rules)
    choice = groups.add({"sig": [...], "name": "shop_list", "template": "/list/*"})
        -> {"full": True, "type": "shop_list", "similarity": 1.0, "new_type": True, ...}
"""

import hashlib
from dataclasses import dataclass, field, replace

DEFAULT_PARTS = ("role", "tag", "parent")
CORRECTION_WORDS = 2      # a correction line: two pages' URLs or URL paths (the portal checks the same count)
# The URL templates the crawl gives a page it reached by steps, not at its own URL (crawl_site: a journey's page
# reach:<name>, a flow's page flow:<path>): a correction names such a page by its template, taken as it is.
NAMED_PATTERNS = ("flow:", "reach:")


def at_own_url(entry):
    """True when a crawl entry is a page reached at its own URL: not a flow's or a journey's page, a page's
    #popups checkpoint, or a page the crawl named by steps (NAMED_PATTERNS). One rule for every reader of a crawl's
    pages (NEW-233)."""

    template = str(entry.get("template") or "")
    return not (entry.get("flow") or entry.get("journey") or template.endswith("#popups")
                or template.startswith(NAMED_PATTERNS))

PARTS = ("role", "tag", "parent", "region", "name", "type")
STRUCTURE_PARTS = ("role", "tag", "parent", "region", "name")   # the finer look the flags compare
DEFAULT_SIMILARITY = 0.7
DEFAULT_FULL_PAGES = 2
DEFAULT_FLAG_BELOW = 0.5


# ============================================================
# Rules
# ============================================================

@dataclass(frozen=True)
class TypeRules:
    similarity: float = DEFAULT_SIMILARITY
    full_pages: int = DEFAULT_FULL_PAGES
    parts: tuple = DEFAULT_PARTS
    same_template: bool = False
    flag_below: float = DEFAULT_FLAG_BELOW
    apart: frozenset = frozenset()       # {frozenset({template, template})}: never one type (corrections)
    together: frozenset = frozenset()    # {frozenset({template, template})}: one type (corrections)
    finer_look: bool = None              # a page joins a type only when its structure is alike too; None: not set
    unread: tuple = ()                   # correction lines that are not two pages (named in the crawl report)
    forms_apart: tuple = None            # (fields_below, submits_below): two forms that differ are never one type

    @classmethod
    def from_config(cls, config, template_of=None):
        """The rules of a crawl config's site.page_types (unknown signature parts are left out). template_of: a
        URL's template (crawl_common.page_template), what the corrections' URL paths are compared by."""

        types = ((config or {}).get("site") or {}).get("page_types") or {}
        parts = tuple(p for p in (types.get("signature") or DEFAULT_PARTS) if p in PARTS) or DEFAULT_PARTS
        template_of = template_of or (lambda path: path)
        pairs, unread = {True: set(), False: set()}, []
        for same, key in ((False, "not_one_type"), (True, "one_type")):
            lines = types.get(key) or []
            for line in lines if isinstance(lines, list) else [lines]:
                pages = str(line).split()
                pair = frozenset(correction_template(page, template_of) for page in pages) \
                    if len(pages) == CORRECTION_WORDS else ()
                if len(pair) == 2:
                    pairs[same].add(pair)
                elif str(line).strip():
                    unread.append(str(line))
        finer = types.get("finer_look")
        forms = types["forms_apart"] if "forms_apart" in types else \
            ((config or {}).get("page_type_defaults") or {}).get("forms_apart")
        return cls(similarity=float(types.get("similarity", DEFAULT_SIMILARITY)),
                   full_pages=int(types.get("full_pages_per_type", DEFAULT_FULL_PAGES)),
                   parts=parts, same_template=bool(types.get("same_template", False)),
                   flag_below=float(types.get("flag_below", DEFAULT_FLAG_BELOW)),
                   apart=frozenset(pairs[False]), together=frozenset(pairs[True]),
                   finer_look=None if finer is None else bool(finer), unread=tuple(unread),
                   forms_apart=_forms_apart(forms))

    def said(self, template, others):
        """
        What a person's corrections say of a page at the URL template `template` and a type whose pages are at the
        templates `others`: False - not one type (not_one_type names it with one of them), True - one type
        (one_type), None - nothing. Not one type wins when both are said. Every way a page gets its type reads
        the corrections here: TypeGroups (a crawl, a crawl typed again), crawl_history.type_verdicts (a page
        crawled again, scanned alone or found by a re-crawl from a page) and crawl_scans.page_types (a page typed
        after the crawl: one the crawl left untyped, a test run's capture), through verdicts.
        """

        pairs = {frozenset((template, other)) for other in others or ()}
        if pairs & self.apart:
            return False
        if pairs & self.together:
            return True
        return None

    def verdicts(self, template, types):
        """
        (apart, joined): what the corrections say (said) of a page at `template` and each type of `types` ({page
        type: its pages' URL templates}, in crawl order). apart: the types a person said it is not one type with;
        joined: those they said it is one type with and not also apart, in order (the first is the one it joins).
        """

        said = {kind: self.said(template, others) for kind, others in types.items()}
        return {kind for kind, verdict in said.items() if verdict is False}, \
            [kind for kind, verdict in said.items() if verdict]

    def describe(self):
        """The rules as a crawl report shows them (what the corrections set, only when they set something)."""

        out = {"similarity": self.similarity, "full_pages_per_type": self.full_pages, "signature": list(self.parts),
               "same_template": self.same_template}
        if self.apart or self.together:
            out["corrections"] = len(self.apart) + len(self.together)
        # The pairs of URL templates themselves: a page typed after the crawl reads them (rules_described, NEW-226).
        for key, pairs in (("apart", self.apart), ("together", self.together)):
            if pairs:
                out[key] = sorted(sorted(pair) for pair in pairs)
        if self.finer_look:
            out["finer_look"] = True
        if self.unread:
            out["corrections_not_read"] = list(self.unread)
        if self.forms_apart:
            out["forms_apart"] = dict(zip(FORMS_APART_KEYS, self.forms_apart))
        return out


FORMS_APART_KEYS = ("fields_below", "submits_below")


def correction_template(word, template_of=None):
    """The URL template a correction's word names: a page's URL or URL path made into its template (template_of),
    a template the crawl gave a page it reached by steps (NAMED_PATTERNS) as it is - one rule for every page: a
    correction names the address pattern the crawl grouped the page by (NEW-232)."""

    if word.startswith(NAMED_PATTERNS):
        return word
    return (template_of or (lambda path: path))(word)


def _forms_apart(setting):
    """(fields_below, submits_below) of a forms_apart setting; None (off) for false, null or one not read."""

    if not isinstance(setting, dict):
        return None
    try:
        return tuple(float(setting[key]) for key in FORMS_APART_KEYS)
    except (KeyError, TypeError, ValueError):
        return None


def rules_described(described):
    """The TypeRules a page's page_type_choice "rules" (TypeRules.describe) carry, as far as a build needs them
    (forms_apart and a person's corrections: the crawl's own, so a page typed later is kept apart or joined as the
    crawl kept it); None without."""

    if not isinstance(described, dict):
        return None
    return TypeRules(similarity=float(described.get("similarity", DEFAULT_SIMILARITY)),
                     forms_apart=_forms_apart(described.get("forms_apart")),
                     apart=_pairs_described(described.get("apart")),
                     together=_pairs_described(described.get("together")))


def _pairs_described(pairs):
    """The pairs of URL templates a described rule lists (TypeRules.describe "apart" / "together")."""

    out = set()
    for pair in pairs if isinstance(pairs, list) else ():
        both = frozenset(str(template) for template in pair) if isinstance(pair, list) else frozenset()
        if len(both) == 2:
            out.add(both)
    return frozenset(out)


def recorded_corrections(described):
    """TypeRules with the corrections a crawl's pages recorded (each one's page_type_choice "rules", described):
    every pair any of them names - what a page typed after the crawl reads, as the crawl read them (NEW-226)."""

    kept = [rules for rules in map(rules_described, described) if rules is not None]
    return TypeRules(apart=frozenset().union(*(rules.apart for rules in kept)),
                     together=frozenset().union(*(rules.together for rules in kept)))


def different_forms(first, second, rules):
    """
    Whether two pages' forms (page_form: {"fields", "submits"}, None for a page without a form) are two different
    forms the rules keep apart (rules.forms_apart): both pages have one, their fields are less alike than
    fields_below and their submit actions less alike than submits_below. False when the rule is off.
    """

    if not rules or not rules.forms_apart or not first or not second:
        return False
    fields_below, submits_below = rules.forms_apart
    return jaccard(set(first.get("fields") or ()), set(second.get("fields") or ())) < fields_below \
        and jaccard(set(first.get("submits") or ()), set(second.get("submits") or ())) < submits_below


def unlike(rules, form, structure, other_form, other_structure):
    """
    Whether a page (its page_form and page_structure) never joins a type whose first page has the other ones on
    their control kinds alone: two different forms (different_forms), or, when the rules take the finer look the
    corrections chose (learn_look) or a person set, structures less alike than flag_below. What a person said of
    the two pages (TypeRules.said) is read before: a page they joined to the type joins it all the same.
    """

    if different_forms(form, other_form, rules):
        return True
    return bool(rules.finer_look and structure and other_structure
                and jaccard(set(structure), set(other_structure)) < rules.flag_below)


def learn_look(rules, pages):
    """
    The rules with the look the corrections choose (rules.finer_look None: not set by hand): for each corrected
    pair whose pages the earlier crawl has (pages: {URL template: {"sig", "structure"}}), whether the control kinds
    alone (jaccard >= similarity) and the finer look too (structure >= flag_below) decide it as the person did.
    The finer look is taken when it decides more of them right than the kinds alone; else the rules as they are.
    """

    if rules.finer_look is not None or not (rules.apart or rules.together):
        return rules
    right = {False: 0, True: 0}
    for pairs, same in ((rules.apart, False), (rules.together, True)):
        for pair in pairs:
            first, second = (pages.get(template) or {} for template in sorted(pair))
            if first.get("sig") is None or second.get("sig") is None:
                continue
            kinds = jaccard(set(first["sig"]), set(second["sig"])) >= rules.similarity
            finer = kinds and (not first.get("structure") or not second.get("structure")
                               or jaccard(set(first["structure"]), set(second["structure"])) >= rules.flag_below)
            right[False] += kinds == same
            right[True] += finer == same
    return replace(rules, finer_look=right[True] > right[False])


def jaccard(a, b):
    return len(a & b) / len(a | b) if a | b else 1.0


def structure_digest(items):
    """A page's structure (control kinds with names) as short digests: compact in its report, comparable."""

    return sorted({hashlib.sha1(item.encode("utf-8")).hexdigest()[:10] for item in items})


# ============================================================
# Grouping, page by page
# ============================================================

@dataclass
class _Group:
    signature: set
    name: str
    template: str = None
    structure: set = None
    form: dict = None
    full: int = 0
    pages: int = 0
    templates: set = field(default_factory=set)     # its pages' URL templates: what a correction names (said)


@dataclass
class TypeGroups:
    """
    The page types so far, in crawl order. add(record) puts the next page
    in (record: {"sig": its control signature or None, "name": its name,
    "template": its URL template, "structure": its page_structure, "form": its
    page_form, optional})
    and returns the decision for it, or None for a page without a signature
    (it failed before its scan: no type).
    """

    rules: TypeRules = field(default_factory=TypeRules)
    groups: list = field(default_factory=list)

    def add(self, record):
        record = record or {}
        if record.get("sig") is None:
            return None
        signature = set(record["sig"])
        template = record.get("template")
        structure = set(record["structure"]) if record.get("structure") else None
        form = record.get("form")
        best, best_score, best_said = None, -1.0, False
        for group in self.groups:
            if self.rules.same_template and group.template != template:
                continue
            said = self.rules.said(template, group.templates)
            if said is False:
                continue        # a person said this page and one of the type's pages are not one type
            if not said and unlike(self.rules, form, structure, group.form, group.structure):
                continue        # two different forms, or alike in kinds but not in the finer look the corrections
                                # chose: not one type (a person may still join them)
            score = 1.0 if said else jaccard(group.signature, signature)
            if (bool(said), score) > (best_said, best_score):     # the type a person joined it to first
                best, best_score, best_said = group, score, bool(said)
        new = best is None or best_score < self.rules.similarity
        if new:
            best = _Group(signature, record.get("name"), template, structure, form)
            self.groups.append(best)
        best.templates.add(template)
        full = best.full < self.rules.full_pages
        if full:
            best.full += 1
        best.pages += 1
        return {"full": full, "type": best.name, "new_type": new,
                "similarity": 1.0 if new else round(best_score, 3),
                "closest": None if not new or best_score < 0 else round(best_score, 3),
                "page_of_type": best.pages, "rules": self.rules.describe()}


def decide_in_order(order, registry, rules):
    """
    The decision for page number `order` from a registry {order: record}
    holding the pages before it: every page from the first, in order (a
    page whose record is missing is left out). (full, type, decision).
    """

    groups = TypeGroups(rules)
    for index in range(order + 1):
        record = registry.get(index) or {}
        if record.get("sig") is None:
            if index == order:
                return True, None, None
            continue
        choice = groups.add(record)
        if index == order:
            return choice["full"], choice["type"], choice
    return True, None, None


class CarriedGroups:
    """
    One run's page types as this process has built them so far, carried
    from page to page (ARC-19): a page's decision adds only the pages
    since the last one this process decided, never replays the run from
    its first page. The registry is the run's {order: record} (a dict, or a
    manager dict shared by worker processes; its "run" names the run).

    The decisions are the ones decide_in_order gives on the same records:
    a page left out because it was late (stuck; "late:<order>") that turns
    up after all, or a record written again (a page retried: the
    registry's "generation" grows), makes this process build its groups
    again from the first page.
    """

    def __init__(self, registry, rules):
        self.registry, self.rules = registry, rules
        self.run = registry.get("run")
        self.generation = registry.get("generation", 0)
        self.groups = TypeGroups(rules)
        self.next = 0          # the first page not added yet
        self.skipped = []      # pages left out (no record: late)

    def fresh(self):
        """Whether the groups still hold for the registry (no page left out has turned up, nothing retried)."""

        return self.registry.get("generation", 0) == self.generation \
            and not any(index in self.registry for index in self.skipped)

    def advance(self, order, give_up=False):
        """Adds the pages before `order`, in order. Stops (False) at one without its record yet, unless it is
        late or give_up (it is then marked late and left out)."""

        while self.next < order:
            record = self.registry.get(self.next)
            if record is None:
                late = f"late:{self.next}"
                if not give_up and not self.registry.get(late):
                    return False
                if not self.registry.get(late):
                    self.registry[late] = True
                self.skipped.append(self.next)
            else:
                self.groups.add(record)
            self.next += 1
        return True

    def decide(self, order):
        """The decision for page `order` (its record written, the pages before it added): (full, type, choice)."""

        choice = self.groups.add(self.registry.get(order))
        self.next = order + 1
        if choice is None:
            return True, None, None
        return choice["full"], choice["type"], choice


_CARRIED = []   # this process's CarriedGroups of the run it works for (one run at a time)


def carried_groups(registry, rules):
    """This process's CarriedGroups for a run's registry and rules: the one it has, when it still holds, else a
    new one. A registry without a "run" name is told apart by the object itself (a dict in this process)."""

    run = registry.get("run")
    for carried in _CARRIED:
        same = carried.registry is registry if run is None else carried.run == run
        if same and carried.rules == rules and carried.fresh():
            carried.registry = registry      # a worker gets a new handle on the same shared registry per page
            return carried
    _CARRIED[:] = [CarriedGroups(registry, rules)]
    return _CARRIED[0]


# ============================================================
# The run summary
# ============================================================

def type_summary(reports, template_of, flag_below=DEFAULT_FLAG_BELOW):
    """
    The site's page types (site mode): per type its pages - the fully
    crawled ones (the type's representatives for test generation) and the
    light ones (scan and links only) - with their entry URLs, most pages
    first; "absorbed": the pages it took in that got no crawl of their own
    (the light ones); "templates": the URL templates of its pages;
    "different": pages whose structure is less alike than flag_below to
    the type's first page (reports with "page_structure"), "flagged" when
    there are some. Pages without a type are left out.
    """

    types = {}
    for report in reports:
        name = report.get("page_type")
        if not name:
            continue
        kind = types.setdefault(name, {"type": name, "pages": 0, "full": [], "light": [], "_reports": []})
        kind["pages"] += 1
        kind["_reports"].append(report)
        page = {"page": report.get("label"), "url": report.get("entry_url"), "finished": report.get("finished")}
        if report.get("light"):
            kind["light"].append(page)
        else:
            kind["full"].append({**page, "states": report.get("states")})
    for kind in types.values():
        members = kind.pop("_reports")
        kind["absorbed"] = len(kind["light"])
        kind["templates"] = sorted({template_of(r.get("entry_url") or "") for r in members})
        first = next((r for r in members if r.get("label") == kind["type"] and r.get("page_structure")), None) \
            or next((r for r in members if not r.get("light") and r.get("page_structure")), None)
        different = []
        if first is not None:
            reference = set(first["page_structure"])
            for report in members:
                if report is first or not report.get("page_structure"):
                    continue
                score = jaccard(reference, set(report["page_structure"]))
                if score < flag_below:
                    different.append({"page": report.get("label"), "url": report.get("entry_url"),
                                      "structure_similarity": round(score, 3)})
        kind["different"] = sorted(different, key=lambda d: d["structure_similarity"])
        kind["flagged"] = bool(different)
    return sorted(types.values(), key=lambda kind: (-kind["pages"], kind["type"]))
