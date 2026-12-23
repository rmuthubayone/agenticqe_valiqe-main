"""
Template check (application index, phase 5): is each generated locator
unique on every crawled page of its page type, not only in the scan it
was chosen from? A product page's "Add to Bag" selector must find one
element on every product page the test may meet; a selector the crawl
saw match several elements on another page of the type would fail
there (strict mode) or click the wrong one.

For each locator of a test's suite (generated_test.parts.json: name,
selector, pages), the pages of the same page type (crawl_report.json
page_type, crawl_scans.report_index) are read - up to MAX_SCANS scans -
and every recorded element whose selectors hold the locator's selector
is counted:

    unique      the recorder found it unique there
    ambiguous   it matched several elements there (recorded unique: false)
    absent      no element there has it (the page has no such element,
                or it is found another way - not an error)

A locator holding test data (a product, a size: role=link[name="${size}"s])
is the step's template: on every page of the type, the recorded elements
whose selector it fits, with the value they would take ("5.5", "6" ...):

    values      scans where it fits elements
    fits        elements it fits on a scan (the median): a broad template
                (any link by its name) needs a value no other link has
    absent      scans where it fits none
    data_value  the test's value (the suite's data), and data_found: the
                scans where the template takes it (0: the value was not
                crawled there - the route's example stood in for it)

A data template fitting no element on any page of its type cannot find
a value at run time: a warning. Iframe elements (a >>> b) are not
checked (their selector differs per frame). Nothing is changed; the
result is a report (run_report.json "template_check") and a warning per
ambiguous locator and per data template fitting nothing.

Usage:
    python agent\\src\\template_check.py <parts.json> <crawl output>
"""

import argparse
import json
import re
from pathlib import Path

from crawl_scans import PAGE_TYPES_FILE, crawl_roots, report_index
from stable_selectors import count_matches
import type_corrections


# Scans read per locator at most (pages of a type can be hundreds).
MAX_SCANS = 40
SKIPPED = re.compile(r">>>")
PARAMETER = re.compile(r"(?:\$\{|\{\{)(\w+)\}\}?")     # a value it takes: ${name} (Robot) or {{name}} (the model)
PICK = re.compile(r"(\s*>>\s*(visible=true|nth=-?\d+))+\s*$")   # which of the matches: not the element
# Where it is looked for (robot_generator.DIALOG_SCOPE: the open dialog of a popup step): not the element either.
SCOPE = re.compile(r'^css=\[role="dialog"\], \[role="alertdialog"\], dialog\[open\]\s*>>\s*')
# A template matching the value inside a longer name (robot_generator.PATTERN_SUFFIX:
# role=link[name=/${product_pattern}/i]) takes the value of ${product}, as part of the name.
PATTERN_SUFFIX = "_pattern"


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pages_by_label(folder):
    """
    {page label or page type name: (page type, [page folders of that type])}
    of a crawl output. A generated page is named after its type
    (page_types.json "name"; types given one name share the page): the
    folders of all those types.
    """

    folders_of_type, label_type, types_named = {}, {}, {}
    for root in crawl_roots(folder):
        kept = type_corrections.load(root) or {}       # a person's corrections (NEW-217), as crawl_scans.page_types
        for name, report in type_corrections.with_types(report_index(root), kept.get("types")).items():
            page_type = report.get("page_type")
            folders_of_type.setdefault(page_type, []).append(Path(root) / name)
            if report.get("label"):
                label_type[report["label"]] = page_type
        names_file = Path(root) / PAGE_TYPES_FILE
        names = _read(names_file) if names_file.exists() else {}
        names = {**names, **{type_id: {"name": name} for type_id, name in (kept.get("names") or {}).items()}}
        for type_id, entry in names.items():
            if isinstance(entry, dict) and entry.get("name"):
                types_named.setdefault(entry["name"], []).append(type_id)
    pages = {label: (page_type, folders_of_type.get(page_type, [])) for label, page_type in label_type.items()}
    for name, type_ids in types_named.items():
        pages.setdefault(name, (name, [f for type_id in type_ids for f in folders_of_type.get(type_id, [])]))
    return pages


def scan_matches(scan, selector):
    """'unique', 'ambiguous' or 'absent': how the scan's recorded elements carry the selector."""

    def listed(entry):
        # The recorded selectors and the ones the crawler checked live (stable_selectors.check_live).
        element = entry.get("element") or {}
        return (element.get("selectors") or []) + (element.get("derivedSelectors") or [])

    found = [entry for entry in scan.get("elements", [])
             for item in listed(entry)
             if isinstance(item, dict) and item.get("selector") == selector]
    if not found:
        # A selector derived from a scan (stable_selectors.py) is not recorded: counted on the elements.
        count = count_matches(selector, scan.get("elements", []))
        return "absent" if not count else "unique" if count == 1 else "ambiguous"
    return "ambiguous" if any(item.get("unique") is False for entry in found
                               for item in listed(entry)
                               if isinstance(item, dict) and item.get("selector") == selector) else "unique"


def template_pattern(selector):
    """
    role=link[name="${size}"s] -> a regex fitting role=link[name="<value>"s],
    the values as its groups. Which match is taken (">> visible=true >>
    nth=0": a product's first link that shows) is no part of the element.
    """

    parts = PARAMETER.split(SCOPE.sub("", PICK.sub("", selector)))
    return re.compile("^" + "".join(re.escape(part) if index % 2 == 0 else "(.+?)"
                                    for index, part in enumerate(parts)) + "$")


def scan_values(scan, pattern):
    """The values a data template takes on the scan's recorded elements (one per element)."""

    values = []
    for entry in scan.get("elements", []):
        for item in (entry.get("element") or {}).get("selectors") or []:
            match = pattern.match(item.get("selector") or "") if isinstance(item, dict) else None
            if match:
                values.append(" ".join(match.groups()))
                break
    return values


# What the warning about a selector that fits no element starts with: the build review tells it by this mark
# (qeip/ingest.classify_warning), never by its words.
NO_ELEMENT_MARK = "No element fits: "


def data_value(selector, data):
    """The suite's value for the template's parameter (${size} -> data "SIZE"), or None."""

    names = [name[: -len(PATTERN_SUFFIX)] if name.endswith(PATTERN_SUFFIX) else name
             for name in PARAMETER.findall(selector)]
    wanted = {re.sub(r"[_\s]", "", key).lower(): value for key, value in (data or {}).items()}
    return wanted.get(re.sub(r"_", "", names[0]).lower()) if len(names) == 1 else None


def check_locators(locators, folder, max_scans=MAX_SCANS, data=None):
    """
    {locator name: {"type", "pages", "scans", "unique", "ambiguous": [scan],
    "absent"}} for the checkable locators - a data template: {"type",
    "pages", "scans", "values": scans it fits, "fits", "absent",
    "data_value", "data_found"} - and warnings. data: the suite's test data.
    """

    by_label = pages_by_label(folder)
    results, warnings, cache = {}, [], {}
    for locator in locators:
        selector = locator.get("selector") or ""
        if not selector or SKIPPED.search(selector):
            continue
        labels = [p for p in locator.get("pages") or [] if p in by_label]
        if not labels:
            continue
        page_type, folders = by_label[labels[0]]
        scans = [scan for folder_ in folders for scan in sorted(folder_.glob("scans/*.scan.json"))][:max_scans]
        for scan in scans:
            if scan not in cache:
                try:
                    cache[scan] = _read(scan)
                except (OSError, ValueError):
                    cache[scan] = {}
        if PARAMETER.search(selector):
            pattern, counts, found = template_pattern(selector), [], 0
            value = data_value(selector, data)
            inside = f"{PATTERN_SUFFIX}}}" in selector       # the value as part of a name
            for scan in scans:
                values = scan_values(cache[scan], pattern)
                counts.append(len(values))
                found += value is not None and (
                    any(str(value).lower() in v.lower() for v in values) if inside else value in values)
            fitted = sum(1 for count in counts if count)
            results[locator["name"]] = {"type": page_type, "pages": len(folders), "scans": len(scans),
                                        "values": fitted, "fits": sorted(counts)[len(counts) // 2] if counts else 0,
                                        "absent": len(scans) - fitted}
            if value is not None:
                results[locator["name"]].update(data_value=value, data_found=found)
            if scans and not fitted:
                warnings.append(
                    f"{NO_ELEMENT_MARK}{locator['name']} ({selector}) fits no element on the {len(scans)} scans of its page type "
                    f"{page_type!r}: no value of the test data can be found with it")
            continue
        counts = {"unique": 0, "ambiguous": [], "absent": 0}
        for scan in scans:
            kind = scan_matches(cache[scan], selector)
            if kind == "ambiguous":
                counts["ambiguous"].append(f"{scan.parent.parent.name}/{scan.name}")
            else:
                counts[kind] += 1
        results[locator["name"]] = {"type": page_type, "pages": len(folders), "scans": len(scans), **counts}
        if counts["ambiguous"]:
            warnings.append(
                f"{locator['name']} ({selector}) matches several elements on {len(counts['ambiguous'])} "
                f"of {len(scans)} scans of its page type {page_type!r} (e.g. {counts['ambiguous'][0]}): "
                f"not unique on every page of the type")
    return results, warnings


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generated locators against every page of their page type")
    parser.add_argument("parts", type=Path, help="a suite's .parts.json (robot_generator.py)")
    parser.add_argument("crawl", type=Path, help="the crawl output the test was routed through")
    args = parser.parse_args(argv)

    parts = _read(args.parts)
    results, warnings = check_locators(parts.get("locators", []), args.crawl, data=parts.get("data"))
    print(json.dumps(results, indent=2))
    for warning in warnings:
        print(f"WARNING: {warning}")


if __name__ == "__main__":
    main()
