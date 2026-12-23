"""
A crawl's page types worked out again with a person's corrections, without a new crawl (NEW-217).

A person who finds two screens of one page type that are not alike (or two screens of two types that are one) says
so on the Application map, or enters the pair on the crawl settings: site.page_types.not_one_type / one_type, the one
store of corrections (page_types.TypeRules). The crawl that is there is then grouped again from what it stored - each
page's control signature and structure, in crawl order - with the rules those corrections make, the look they choose
too (page_types.learn_look), as the next crawl groups its pages. A test run's snapshot takes the type of the crawled
page at its address again (crawl_scans.page_types), and the types are named as a build names them.

Nothing is written into the crawl (a crawl is read-only for everything but the crawler). The caller keeps the result
(the portal keeps it in its own data, as it keeps the map's summaries) and reads it back with load(): the portal's map
and a build (crawl_scans.page_types; the file named by QE_CORRECTED_TYPES) read it the same way. It holds only for the
crawl it was made from while what that crawl's types are worked out from is unchanged (crawl_stamp: its crawled pages
and their controls, not their names - a test run's capture or a page named again keeps it, NEW-229). When the crawl
changes for a real reason (a page crawled, its folders named again, a page crawled differently) the types are worked
out again from the corrections kept with them (NEW-234: their rule set, the pairs of URL templates - not page
folders, so a folder named again keeps them): in memory in a build (load), by the portal into its own file (rework).

Usage:
    from type_corrections import retype, load, rework
    result = retype(crawl_folder, config)    # {"crawl", "stamp", "types": {page folder: type id}, "names", "moved"}
    kept = load(crawl_folder, file)          # the result kept in `file` (worked out again when the crawl changed),
                                             # None when not this crawl's
    result = rework(crawl_folder, file)      # the kept result worked out again for the crawl as it is now
"""

import hashlib
import json
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path

from crawl_store import HASH_ROUTES, PAGE_TYPES, REPORT, SITE, CrawlStore, PageFiles
from page_types import NAMED_PATTERNS

ENV = "QE_CORRECTED_TYPES"      # a build's file of corrected types (set by the portal for the crawl it builds from)


# What a page's grouping reads of its report (_grouped, crawl_scans.page_types, corrected_pages): its address, its
# controls and look as its scans gave them, the type it was given - not its names (display_name, crawl_name, label).
TYPED_BY = ("entry_url", "page_signature", "page_signature_parts", "page_structure", "page_form", "page_type",
            "journey")
_STAMPS = {}    # {crawl folder: (site.json's stat, its crawled pages' folders, their reports' stats, stamp)}
_REWORKED = {}  # {(crawl folder, kept file): (the crawl's stamp, the file's stat, the result worked out again)}


def _stat(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def crawl_stamp(root):
    """
    What a kept result is valid for: a digest of what the crawl's page types are worked out from - each crawled page
    of site.json in crawl order (its folder, URL, URL template) and what its report says of its controls, look and
    type (TYPED_BY) - None without a site.json. A rewrite that changes names only (page_names.apply_names after a
    test run's capture, restamp, a page named by a person) or adds a test run's snapshot leaves it as it was
    (NEW-229); a page added, removed, moved to another folder, crawled again with other controls or typed otherwise
    changes it. Worked out again only when site.json or one of those reports is written.
    """

    root = Path(root)
    site_stat = _stat(root / SITE)
    if site_stat is None:
        return None
    key = str(root.resolve())
    known = _STAMPS.get(key)
    if known and known[0] == site_stat:
        folders = known[1]
    else:
        site = CrawlStore(root).read_json(SITE, []) or []
        folders = tuple((entry["folder"], entry.get("url"), entry.get("template")) for entry in site
                        if isinstance(entry, dict) and entry.get("folder") and entry.get("status") == "crawled"
                        and not entry.get("captured"))
    stats = tuple(_stat(PageFiles(root / folder).path(REPORT)) for folder, _, _ in folders)
    if known and known[0] == site_stat and known[2] == stats:
        return known[3]
    rows = []
    for folder, url, template in folders:
        report = PageFiles(root / folder).read(REPORT, None)
        report = report if isinstance(report, dict) else {}
        if report.get("captured"):
            continue        # a test run's snapshot: typed after the crawl, as the crawled page at its address
        rows.append([folder, url, template, {field: report[field] for field in TYPED_BY
                                             if report.get(field) is not None}])
    stamp = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    _STAMPS[key] = (site_stat, folders, stats, stamp)
    return stamp


def _stamp_holds(kept, root):
    """Whether a kept result's stamp is the crawl's as it is now. A result kept before NEW-229 has [modified ns, size]
    of site.json: it holds while that file is as it was."""

    if isinstance(kept, list):
        return kept == list(_stat(Path(root) / SITE) or ()) and bool(kept)
    return kept is not None and kept == crawl_stamp(root)


def _same_folder(one, other):
    try:
        return os.path.normcase(str(Path(one).resolve())) == os.path.normcase(str(Path(other).resolve()))
    except (OSError, TypeError, ValueError):
        return False


def _kept(root, file):
    """The result kept in `file` (default: the file QE_CORRECTED_TYPES names) when it was made from the crawl at
    `root`, as it is now or before; None: no file, not read, or another crawl's."""

    file = file or os.environ.get(ENV)
    if not file:
        return None
    try:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("types"), dict):
        return None
    return data if _same_folder(data.get("crawl") or "", root) else None


def load(root, file=None, again=True):
    """
    The corrected types kept in `file` (default: the file QE_CORRECTED_TYPES names) for the crawl at `root` as it is
    now: as kept while the crawl is unchanged; when it changed since (crawl_stamp), worked out again from the
    corrections kept with them (rework, in memory: nothing is written) - again False: None then (the portal works
    them out in a process of its own, PageTypeFixes.kept). None: no file, or another crawl's.
    """

    data = _kept(root, file)
    if data is not None and not _stamp_holds(data.get("stamp"), root):
        data = rework(root, file) if again else None
    return data


def reworkable(root, file=None):
    """Whether `file` keeps corrected types of the crawl at `root` that no longer hold for it as it is now: rework
    works them out again."""

    data = _kept(root, file)
    return data is not None and not _stamp_holds(data.get("stamp"), root)


def _rule_set(rules, config):
    """The one rule set a result was worked out with, kept with it (TypeRules.describe, with what it leaves out: the
    look as set - before the corrections chose one - and the line the finer look draws) and the '#' routes setting
    its URL templates were made with: what rework works the types out again from."""

    site = config.get("site") if isinstance(config.get("site"), dict) else {}
    return {**rules.describe(), "finer_look": rules.finer_look, "flag_below": rules.flag_below,
            "hash_routes": site.get("hash_routes")}


def _rules_kept(described):
    """The TypeRules of a kept rule set (_rule_set; a result kept before NEW-234: its "rules", TypeRules.describe)."""

    from page_types import DEFAULT_FLAG_BELOW, DEFAULT_FULL_PAGES, DEFAULT_PARTS, PARTS, rules_described

    rules = rules_described(described)
    if rules is None:
        return None
    finer = described.get("finer_look")
    return replace(rules, full_pages=int(described.get("full_pages_per_type", DEFAULT_FULL_PAGES)),
                   parts=tuple(p for p in described.get("signature") or () if p in PARTS) or DEFAULT_PARTS,
                   same_template=bool(described.get("same_template", False)),
                   flag_below=float(described.get("flag_below", DEFAULT_FLAG_BELOW)),
                   finer_look=None if finer is None else bool(finer))


def rework(root, file=None):
    """
    The corrected types kept in `file` worked out again for the crawl at `root` as it is now (NEW-234): a page
    crawled since, its folders named again, a page crawled differently. retype with the rule set kept with them -
    a person's corrections as pairs of URL templates, never page folders - so a new page is typed by the same rules
    and a correction the person removed (saving that retyped the crawl and kept the set without it) stays gone. A
    result kept before its rule set was (NEW-234) has its rules read from what it described; one kept before its
    pairs were listed (round 75), derived from the pages its corrections moved (kept_rules). Read-only; held for the
    crawl's stamp in memory. The kept result as it is while it holds; None: no file, or another crawl's.
    """

    data = _kept(root, file)
    if data is None:
        return None
    if _stamp_holds(data.get("stamp"), root):
        return data
    root = Path(root)
    key = (str(root.resolve()), str(Path(file or os.environ.get(ENV)).resolve()))
    stamp, stat = crawl_stamp(root), _stat(Path(key[1]))
    known = _REWORKED.get(key)
    if known and known[:2] == (stamp, stat):
        return known[2]
    described = data.get("rule_set") if isinstance(data.get("rule_set"), dict) else data.get("rules")
    if "rule_set" not in data and isinstance(described, dict):
        # what it described is the look the corrections chose, not the one set: they choose it again
        described = {key: value for key, value in described.items() if key != "finer_look"}
    rules = _rules_kept(described)
    if rules is None:
        result = None
    else:
        if "rule_set" not in data and not ("apart" in described or "together" in described):
            from crawl_scans import CAPTURED_PREFIX, report_index
            templates = {e["folder"]: e.get("template") for e in CrawlStore(root).read_json(SITE, []) or []
                         if isinstance(e, dict) and e.get("folder") and not e["folder"].startswith(CAPTURED_PREFIX)}
            index = with_types(report_index(root), data.get("types"))
            derived = kept_rules(data, templates, {folder: known.get("page_type") for folder, known in index.items()})
            rules = replace(rules, apart=derived.apart, together=derived.together)
        result = retype(root, {"site": {"hash_routes": described.get("hash_routes")}}, rules=rules)
    _REWORKED[key] = (stamp, stat, result)
    return result


def with_types(index, types):
    """A crawl's report index ({page folder: its report's fields}) with the corrected page types (types: {page folder:
    type id, or None: typed again}) over what the reports say; the index itself is not changed."""

    if not types:
        return index
    return {folder: dict(known, page_type=types[folder]) if folder in types else known
            for folder, known in index.items()}


def kept_rules(kept, templates, types):
    """
    The page-type rules of the corrections kept with a crawl's corrected types (kept "rules", TypeRules.describe):
    what a page typed after the crawl reads (crawl_scans.page_types). templates: {page folder: URL template} of the
    crawl's crawled pages; types: {page folder: its type, corrected}. A result kept before the pairs of URL
    templates were listed (round 75: "corrections" counted, no "apart" / "together") has them derived here, from
    the pages its corrections moved ("moved": a page left its type and joined another): not one type with the pages
    of the type it left, one type with the pages of the type it joined - the types the crawl's pages now have, so a
    page typed later at a moved page's address is placed as that page was. Nothing is written (no second store).
    None without rules.
    """

    from page_types import TypeRules, rules_described

    described = kept.get("rules") if isinstance(kept, dict) else None
    rules = rules_described(described)
    if rules is None or "apart" in described or "together" in described or not described.get("corrections"):
        return rules
    apart, together = set(), set()
    for move in kept.get("moved") or []:
        folder = move.get("folder") if isinstance(move, dict) else None
        template = templates.get(folder)
        if not template:
            continue            # a test run's snapshot: typed as the crawled page at its address
        for other, kind in types.items():
            pair = frozenset((template, templates.get(other)))
            if other == folder or not kind or len(pair) != 2 or None in pair:
                continue
            if move.get("before") and kind == move["before"]:
                apart.add(pair)
            elif kind == move.get("after"):
                together.add(pair)
    return TypeRules(similarity=rules.similarity, forms_apart=rules.forms_apart,
                     apart=frozenset(apart), together=frozenset(together - apart))


def digest(root, file=None):
    """A short hash of the corrected types that hold for the crawl at `root` ("" none): a build's crawl input."""

    data = load(root, file)
    if not data:
        return ""
    return hashlib.sha256(json.dumps(data["types"], sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _template_of(root, config):
    """fn(url) -> its URL template, as the crawl made them: the config's '#' routes, else those it learned."""

    from crawl_common import page_template
    from crawl_routes import hash_routes
    from page_identity import routes_setting

    learned = CrawlStore(root).read_json(HASH_ROUTES, None) if routes_setting(config) is None else None
    routes = hash_routes({**config, "_hash_routes": learned} if isinstance(learned, dict) else config)
    return lambda url: page_template(url, routes)


def correction_word(entry):
    """The word a correction names a crawled page by (its site.json entry): its URL - or, for a page the crawl
    reached by steps, not at its own URL (a journey's page, a flow's), the URL template the crawl gave it
    (page_types.NAMED_PATTERNS), which no URL makes. One rule for every page: the word is the address pattern the
    crawl grouped the page by (page_types.correction_template reads it back; NEW-232)."""

    template = str(entry.get("template") or "")
    return template if template.startswith(NAMED_PATTERNS) else entry.get("url")


def _grouped(root, site, rules, template_of, words):
    """{page folder: type id} of the crawled pages in crawl order (site.json), each once, grouped as the crawl groups
    them (page_types.TypeGroups). A journey's checkpoint and a test run's snapshot are left to crawl_scans.page_types,
    as a build types them."""

    from crawl_scans import CAPTURED_PREFIX
    from crawl_signatures import form_of, signature_of
    from page_types import TypeGroups

    groups, out, seen = TypeGroups(rules), {}, set()
    for entry in site:
        folder = entry.get("folder") if isinstance(entry, dict) else None
        if not folder or folder in seen or entry.get("status") != "crawled" or folder.startswith(CAPTURED_PREFIX):
            continue
        seen.add(folder)
        report = PageFiles(root / folder).read(REPORT, None)
        if not isinstance(report, dict) or report.get("captured") or report.get("journey"):
            continue
        choice = groups.add({"sig": signature_of(root / folder, report, rules.parts, words=words),
                             "name": report.get("label"),
                             "template": entry.get("template") or template_of(entry.get("url") or ""),
                             "structure": report.get("page_structure"),
                             "form": form_of(root / folder, report, words=words)})
        if choice:
            out[folder] = choice["type"]
    return out


def retype(root, config, rules=None):
    """
    The page types of the crawl at `root` grouped again with the corrections in `config` (its site.page_types), or
    with `rules` given (TypeRules with the corrections, before the look they choose: a kept rule set, rework; the
    config then gives the '#' routes setting only). Read-only. -> {"crawl", "stamp", "types": {page folder: type
    id}, "names": {type id: name}, "moved": [{"folder", "before", "after"}], "types_before", "types_after", "rules":
    what the grouping used (TypeRules.describe), "rule_set": what rework works them out again from (_rule_set)}.
    """

    from crawl_scans import CAPTURED_PREFIX, page_types, report_index
    from crawl_signatures import corrected_pages
    from crawl_words import crawl_words
    from page_types import TypeRules, learn_look

    root = Path(root)
    store = CrawlStore(root)
    config = config if isinstance(config, dict) else {}
    template_of = _template_of(root, config)
    words = crawl_words(root)                  # the words the crawl's own signatures were made with (NEW-202)
    base = rules if rules is not None else TypeRules.from_config(config, template_of)
    rules = learn_look(base, corrected_pages(root, base, template_of, words=words))

    # The crawled pages grouped again twice, as the crawl groups them: with the rules without the corrections and
    # with them. Only a page the corrections place otherwise changes type; every other page keeps the type the crawl
    # gave it (an older crawl's pages may be grouped otherwise today: that is not the person's correction).
    site = store.read_json(SITE, []) or []
    plain = _grouped(root, site, replace(base, apart=frozenset(), together=frozenset()), template_of, words)
    fixed = _grouped(root, site, rules, template_of, words)
    index = report_index(root)
    # A page the crawl did not group (a journey's page) that a correction names by its template is typed again
    # with the corrections, as a page typed after the crawl is (crawl_scans.page_types; NEW-232).
    named = set().union(*(rules.apart | rules.together)) if rules.apart or rules.together else set()
    again = {entry["folder"] for entry in site if isinstance(entry, dict) and entry.get("folder") in index
             and entry["folder"] not in fixed and not entry["folder"].startswith(CAPTURED_PREFIX)
             and entry.get("template") in named}
    before = {folder: known.get("page_type") for folder, known in index.items()}
    votes = {}
    for folder, kind in plain.items():
        votes.setdefault(kind, Counter())[before.get(folder)] += 1
    own = {kind: counter.most_common(1)[0][0] for kind, counter in votes.items()}    # a group's type in the crawl
    grouped = {folder: own.get(kind) or kind for folder, kind in fixed.items() if plain.get(folder) != kind}

    # A snapshot of a type whose crawled pages changed is typed again (None): the crawled page at its address may
    # have another type now. Other snapshots keep the type they were given.
    changed = {kind for folder, after in grouped.items() if before.get(folder) != after
               for kind in (before.get(folder), after)}
    corrected = {**{folder: None for folder in index
                    if folder.startswith(CAPTURED_PREFIX) and before.get(folder) in changed},
                 **{folder: None for folder in again}, **grouped}
    ids = {}
    labels = page_types(root, ids=ids, corrected=corrected, rules=rules)    # its pages typed after: these too
    folder_of = {known.get("label"): folder for folder, known in index.items() if known.get("label")}
    types = {folder_of[label]: type_id for label, type_id in ids.items()
             if folder_of.get(label) in corrected and type_id != before.get(folder_of[label])}
    named = {type_id: labels[label] for label, type_id in ids.items() if label in labels}

    # A type that lost most of its pages keeps a person's name; a name the model gave it for its earlier pages is
    # replaced by the one code made from its first page (a type named for many forms, left with one of them, is
    # named after that one form).
    kept = store.read_json(PAGE_TYPES, {}) if store.exists(PAGE_TYPES) else {}
    kept = kept if isinstance(kept, dict) else {}
    after = {**before, **types}
    members = {}
    for side, table in (("before", before), ("after", after)):
        for folder, type_id in table.items():
            if type_id:
                members.setdefault(type_id, {"before": set(), "after": set()})[side].add(folder)
    renamed = set()
    for type_id, sides in members.items():
        entry = kept.get(type_id) if isinstance(kept.get(type_id), dict) else {}
        lost_most = 2 * len(sides["before"] & sides["after"]) < len(sides["before"])
        if lost_most and named.get(type_id) and entry.get("model_name") and named[type_id] == entry["model_name"] \
                and entry.get("code_name"):
            named[type_id] = entry["code_name"]
            renamed.add(type_id)
    names = {type_id: named[type_id] for type_id in set(types.values()) | renamed if named.get(type_id)}

    moved = [{"folder": folder, "before": before.get(folder), "after": types[folder]} for folder in sorted(types)]
    return {"crawl": str(root.resolve()), "stamp": crawl_stamp(root), "types": types, "names": names,
            "moved": moved, "types_before": len({t for t in before.values() if t}),
            "types_after": len({t for t in after.values() if t}), "rules": rules.describe(),
            "rule_set": _rule_set(base, config)}
