"""Page signatures and fingerprints: what makes two pages the same type."""

import hashlib
import time
from pathlib import Path
from crawl_store import REPORT, SITE, STATES, CrawlStore, PageFiles, scan_name
from page_types import DEFAULT_PARTS, DEFAULT_SIMILARITY, STRUCTURE_PARTS, TypeRules, carried_groups, decide_in_order, structure_digest
from crawl_common import _flatten, _name
from crawl_compare import _collapse, _normalize_numbers, _region, structural_signature
from crawl_run_state import SHARED_REGIONS
from crawl_dialogs import _form_submit
from crawl_forms import _is_form_field


# Roles / tags that make up what a page lets the user do.
_CONTROL_ROLES = {"button", "checkbox", "radio", "textbox", "searchbox", "combobox", "listbox", "tab",
                  "switch", "slider", "spinbutton", "menuitem", "option"}
_CONTROL_TAGS = {"input", "select", "textarea", "button"}


def _control_kind(flat, parts, words=None):
    """A control's kind as page signatures write it: its parts joined by '|' (page_types.PARTS). words: the call's
    word lists (crawl_words.call_words of its config) its name's prices and counts are found by; None:
    crawl_words.json's alone, never this process's (NEW-202)."""

    values = []
    for part in parts:
        if part == "role":
            values.append((flat.get("role") or "").lower())
        elif part == "tag":
            values.append((flat.get("tag") or "").lower())
        elif part == "parent":
            values.append(((flat.get("parent") or {}).get("tag") or "").lower())
        elif part == "region":
            values.append(_region(flat) or "")
        elif part == "name":
            values.append(_collapse(_normalize_numbers(_name(flat) or "", words)).lower()[:40])
        elif part == "type":
            values.append(str((flat.get("attributes") or {}).get("type") or "").lower())
    return "|".join(values)


def _page_controls(scan):
    """The controls of a page outside its header / navigation / footer (flattened)."""

    for entry in scan.get("elements", []):
        flat = _flatten(entry)
        if _region(flat) in SHARED_REGIONS:
            continue
        role, tag = (flat.get("role") or "").lower(), (flat.get("tag") or "").lower()
        if role not in _CONTROL_ROLES and tag not in _CONTROL_TAGS:
            continue
        yield flat


def page_signature(scan, parts=DEFAULT_PARTS, words=None):
    """
    The kinds of controls on a page, outside its header / navigation /
    footer: role | tag | parent tag (parts: what a kind is made of, the
    config's site.page_types.signature). Pages of one type (product
    listing, product detail, article, help page) share most of them
    whatever their content; comparing them is how look-alike pages are found.
    words: the word lists of the call's config (_control_kind).
    """

    return sorted({_control_kind(flat, parts, words) for flat in _page_controls(scan)})


def corrected_pages(out_dir, rules, template_of, words=None):
    """{URL template: {"sig", "structure"}} of an earlier crawl's pages at the templates the corrections name
    (rules.apart / together): what page_types.learn_look weighs them on. {} without corrections. words: the
    crawl config's (NEW-202), as the crawl's own signatures use."""

    wanted = set().union(*(rules.apart | rules.together)) if rules.apart or rules.together else set()
    found, store = {}, CrawlStore(out_dir)
    # a page's template as the crawl grouped it: its site.json entry's (a flow's page: flow:<path>, NEW-232)
    listed = {entry["folder"]: entry.get("template") for entry in (store.read_json(SITE, []) or []) if wanted
              and isinstance(entry, dict) and entry.get("folder") and entry.get("template")}
    for folder in (store.pages_named("*") if wanted else ()):
        report = PageFiles(folder).read(REPORT) if folder.is_dir() else None
        if not isinstance(report, dict) or report.get("journey") or report.get("captured"):
            continue
        template = listed.get(folder.name) or template_of(report.get("entry_url") or "")
        if template in wanted and template not in found:
            found[template] = {"sig": signature_of(folder, report, rules.parts, words=words),
                               "structure": report.get("page_structure")}
    return found


def signature_parts(config):
    """What a control's kind is made of in a crawl's page signatures: its config's site.page_types.signature
    (page_types.TypeRules), the default parts without one."""

    return TypeRules.from_config(config or {}).parts


def report_parts(report):
    """The parts a report's page_signature was made with: its page_signature_parts, else the default ones
    (reports made with them carry none - every report written before the parts could be set)."""

    return tuple((report or {}).get("page_signature_parts") or DEFAULT_PARTS)


def signature_parts_field(parts):
    """A report's page_signature_parts: {} for the default parts (reports stay as they were), else the parts."""

    parts = tuple(parts)
    return {} if parts == DEFAULT_PARTS else {"page_signature_parts": list(parts)}


def set_signature(report, scan, parts, words=None):
    """A report's page_signature made again from its first state's scan, with `parts` (and their field) and the
    call's word lists (words)."""

    report["page_signature"] = page_signature(scan, parts, words)
    report.pop("page_signature_parts", None)
    report.pop("page_form", None)        # its first state's: form_of makes it again from the new scan
    report.update(signature_parts_field(parts))
    return report


def signature_of(folder, report, parts, states=None, words=None):
    """
    A page's signature made with `parts` (signatures are compared only
    like with like): its report's when the report's were made with them;
    else made again from its first state's scan (states: its states.json,
    read when not given; else scans/1.scan.json); None when there is none.
    words: the word lists of the crawl the page is in (its config's: crawl_words.call_words; read later:
    crawl_words.crawl_words of its crawl folder).
    """

    report = report or {}
    if report_parts(report) == tuple(parts):
        return report.get("page_signature")
    scan = _first_scan(folder, states)
    return page_signature(scan, parts, words) if isinstance(scan, dict) else None


def _first_scan(folder, states=None):
    """A page's first state's scan (states: its states.json, read when not given; else scans/1.scan.json)."""

    folder = Path(folder)
    if states is None:
        states = PageFiles(folder).read(STATES, []) or []
    first = next((s.get("scan") for s in states if isinstance(s, dict) and s.get("scan")), None) \
        if isinstance(states, list) else None
    return PageFiles(folder).read(first or scan_name(1))


FORM_PARTS = ("name",)     # what tells a form's fields and submit actions apart: their names


def page_form(scan, words=None):
    """
    A page's form, outside its header / navigation / footer: {"fields": the names of its fields, "submits": the
    names of the controls that send it (crawl_dialogs._form_submit)}, as short digests; None for a page without
    one (no named field, or nothing that sends it). Two forms that differ in both are never one page type on
    their likeness alone (page_types.different_forms, NEW-90). words: the call's word lists (_control_kind).
    """

    fields, submits = set(), set()
    for flat in _page_controls(scan):
        name = _control_kind(flat, FORM_PARTS, words)
        if not name:
            continue
        if _form_submit(flat):
            submits.add(name)
        elif _is_form_field(flat):
            fields.add(name)
    if not fields or not submits:
        return None
    return {"fields": structure_digest(fields), "submits": structure_digest(submits)}


def form_of(folder, report, states=None, words=None):
    """A page's form (page_form): its report's page_form when it has one (None there: no form), else made from its
    first state's scan (a report written before forms were kept; states as signature_of reads them). words: the
    word lists of the crawl the page is in."""

    report = report or {}
    if "page_form" in report:
        return report["page_form"]
    scan = _first_scan(folder, states)
    return page_form(scan, words) if isinstance(scan, dict) else None


def page_structure(scan, words=None):
    """A finer look at a page than its signature (controls with their region and names), as short digests:
    the run summary flags a page type whose pages differ in it (page_types.type_summary). words: the call's word
    lists (_control_kind)."""

    return structure_digest(_control_kind(flat, STRUCTURE_PARTS, words) for flat in _page_controls(scan))


def _jaccard(a, b):
    return len(a & b) / len(a | b) if a | b else 1.0


def closest_type(signature, types, apart=(), similarity=0.0):
    """
    (page type, similarity rounded to 3 places) of the type whose signature is most like a page signature: types
    {page type: signature} in the caller's order (the first of equals wins), leaving out the types `apart`; the type
    is None when none is alike at all or less than `similarity` alike. The one comparison of a page with types
    (NEW-230): a page crawled again or found from a page (crawl_history) and a page typed after the crawl
    (crawl_scans._alike_type) use it.
    """

    best, score = None, 0.0
    signature = set(signature or [])
    for kind, other in types.items():
        if kind in apart:
            continue
        value = _jaccard(signature, set(other or []))
        if value > score:
            best, score = kind, value
    return (best if score >= similarity else None), round(score, 3)


FINGERPRINT_PARTS = ("role", "tag", "region", "name")


def page_fingerprint(scan, volatile=frozenset(), words=None):
    """
    A page's stable fingerprint (a re-check of known pages, ARC-21): its
    controls outside header / navigation / footer, each with its role,
    tag, region and words (prices and counts as '#'), counted - a control
    renamed, or one more of a kind the page has, changes it - leaving out
    the elements that change between two loads of the page (volatile:
    the page's volatile_signatures). A sha256 hex digest. words: the call's
    word lists (_control_kind).
    """

    items = sorted(_control_kind(flat, FINGERPRINT_PARTS, words) for flat in _page_controls(scan)
                   if structural_signature(flat) not in volatile)
    return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest()


def known_fingerprint(folder, report, words=None):
    """The fingerprint of a crawled page: its report's, else made from its first state's scan (a page crawled
    before fingerprints were kept), with the word lists of its crawl (words). None when neither can be read."""

    if report.get("page_fingerprint"):
        return report["page_fingerprint"]
    scan = PageFiles(Path(folder)).read(scan_name(1))
    if not isinstance(scan, dict):
        return None
    return page_fingerprint(scan, frozenset(report.get("volatile_signatures") or []), words)


def page_type_decision(order, registry, similarity=DEFAULT_SIMILARITY, full_pages=2, rules=None):
    """
    Whether page number `order` (dispatch order of the run) gets a full
    crawl, and its type: pages are grouped in order, each joining the most
    similar earlier group (signature Jaccard >= similarity, an empty
    signature only with empty ones); the first `full_pages` pages of a
    group are full, the others light. registry: order -> {"sig", "name",
    "template"} (sig None: the page failed before its scan - no type).
    Depends only on the pages before it, in order, so the same with any
    number of workers. rules (page_types.TypeRules) replaces similarity and
    full_pages (and may group by URL template).
    """

    rules = rules or TypeRules(similarity=float(similarity), full_pages=int(full_pages))
    full, name, _ = decide_in_order(order, registry, rules)
    return full, name


class PageTypeJob:
    """
    A page's place in the run's page-type registry (picklable: the
    registry is a dict or a multiprocessing manager dict). decide() records
    the page's signature, waits until every earlier page has recorded its
    own (they start earlier: dispatch is in order), then decides. An
    earlier page that has not recorded its signature after wait_s (stuck
    opening, a long back-off) is left out: the page decides without it,
    and marks it late in the registry ("late:<order>") - later pages do
    not wait on it again (one stuck page held each later one wait_s).
    """

    WAIT_S = 120   # site.page_types.wait_s

    def __init__(self, registry, order, similarity=DEFAULT_SIMILARITY, full_pages=2, always_full=False, wait_s=None, rules=None,
                 template=None):
        self.registry, self.order = registry, order
        self.rules = rules or TypeRules(similarity=float(similarity), full_pages=int(full_pages))
        self.similarity, self.full_pages = self.rules.similarity, self.rules.full_pages
        self.always_full = always_full   # a page listed in the config: crawled fully whatever its type
        self.wait_s = float(self.WAIT_S if wait_s is None else wait_s)
        self.template = template         # the page's URL template (site.page_types.same_template)
        self.choice = None               # what the grouping decided, and why (the page's crawl report)

    def record(self, signature, name, structure=None, form=None):
        record = {"sig": signature, "name": name}
        if self.template is not None:
            record["template"] = self.template
        if structure:
            record["structure"] = list(structure)     # the finer look (page_types: when the corrections chose it)
        if form:
            record["form"] = form                     # its form (page_types.different_forms)
        return record

    def decide(self, signature, name, structure=None, form=None):
        retried = self.order in self.registry
        self.registry[self.order] = self.record(signature, name, structure, form)
        if retried:
            # Decided before (a page retried): every process builds its groups again (CarriedGroups). Raised
            # after the new record is written: a worker that sees the new generation rebuilds with it (raised
            # first, a worker could rebuild with the old record and keep it as fresh).
            self.registry["generation"] = self.registry.get("generation", 0) + 1
        if signature is None:
            return True, None
        # The run's groups as this process has them, carried from its last page (ARC-19): only the pages since
        # are added. Gone past this page already (a retry): the pages before it, from the first (_replayed).
        deadline = time.monotonic() + self.wait_s
        carried = carried_groups(self.registry, self.rules)
        while carried.next <= self.order and not carried.advance(self.order):
            if time.monotonic() >= deadline:
                carried.advance(self.order, give_up=True)
                break
            time.sleep(0.5)
            carried = carried_groups(self.registry, self.rules)
        if carried.next <= self.order:
            return self._decided(carried.decide(self.order))
        return self._replayed(deadline)

    def _replayed(self, deadline):
        """The decision from the registry as it is, every page from the first (the former way)."""

        while time.monotonic() < deadline:
            known = dict(self.registry)
            if all(index in known or f"late:{index}" in known for index in range(self.order)):
                return self._decided(decide_in_order(self.order, known, self.rules))
            time.sleep(0.5)
        known = dict(self.registry)
        for index in range(self.order):
            if index not in known:
                self.registry[f"late:{index}"] = True
        return self._decided(decide_in_order(self.order, known, self.rules))

    def _decided(self, decision):
        full, name, choice = decision
        if choice is not None:
            self.choice = {**choice, **({"crawled_fully": "listed in the config"} if self.always_full else {})}
        return (True if self.always_full else full), name
