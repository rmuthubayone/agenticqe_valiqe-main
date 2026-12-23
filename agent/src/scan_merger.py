import json
import sys
from pathlib import Path


from qe_common import get_dom_selector


# ============================================================
# Configuration
# ============================================================

# Usage (scan numbers follow argument order = page-state timeline):
#   python agent\src\scan_merger.py <merged.json> <pruned_1.json> <pruned_2.json> ...

# Fields that define what an element IS / SHOWS. Together with the
# best stable selector they form the cross-scan identity.
#
# Recorder keys are deliberately NOT part of the identity: the
# recorder derives keys from current text, so the same element gets
# different keys in different page states (e.g. currencyInrButton /
# usdButton).
IDENTITY_FIELDS = (
    "tag",
    "role",
    "text",
    "accessible_name",
    "title",
    "placeholder",
)

# State attributes recorded per occurrence. They are NOT part of the
# identity (an opened dropdown is the same element). ARIA expanded /
# selected / checked / pressed changes between scans show which
# element revealed new content; disabled / readonly show whether the
# element can be operated in that page state (it may be enabled in a
# later one).
STATE_ATTRIBUTES = (
    "aria-expanded",
    "aria-selected",
    "aria-checked",
    "aria-pressed",
    "aria-disabled",
    "aria-readonly",
    "disabled",
    "readonly",
)

# Recorder scan metadata kept per scan (dom_pruner passes it through
# as metadata.scan_meta). "page" names the page state for later steps.
SCAN_META_FIELDS = ("page", "url", "title")


# ============================================================
# Identity
# ============================================================

def normalize_value(value):
    return " ".join(str(value or "").split())


def element_place(element):
    """
    Where an element is, besides what it shows: its form field name (the
    name attribute) and the section of the page it is in (its role, label
    or heading). Two fields showing the same - a newsletter's Email box in
    the footer, the Email field of a sign-in dialog - are told apart by it.
    """

    attributes = element.get("attributes")
    section = element.get("section")
    name = attributes.get("name") if isinstance(attributes, dict) else None

    if not isinstance(section, dict):
        section = {}

    return (
        normalize_value(name),
        normalize_value(section.get("role")),
        normalize_value(section.get("label") or section.get("heading")),
    )


def element_test_id(element):
    """
    The element's test id selector ([data-testid="..."]: a selector of
    kind "testid" the recorder found unique), "" when it has none.
    """

    for entry in element.get("selectors") or []:
        if isinstance(entry, dict) and entry.get("kind") == "testid" and entry.get("unique") is not False:
            return normalize_value(entry.get("selector"))

    return ""


def base_identity(element):
    """What the element shows, its best stable selector and its place (element_identity without the test id)."""

    return tuple(
        normalize_value(element.get(field))
        for field in IDENTITY_FIELDS
    ) + (get_dom_selector(element),) + element_place(element)


def element_identity(element):
    """
    Two elements are the same only when they show the same content,
    resolve to the same stable selector, are in the same place and have
    the same test id.

    - Different text => different page state => kept separately
      (e.g. the currency control showing INR vs USD).
    - Same text, different selector => different elements
      (e.g. header vs footer link with the same label).
    - Same text and selector, another field name or section => different
      elements (element_place: the same role selector matches both).
    - Same text, selector and place, another test id => different elements:
      two fields with one label seen in different page states (an
      "Gift message" field under each of two products), which the label
      alone would merge into one.
    """

    return base_identity(element) + (element_test_id(element),)


def unshare_selectors(merged):
    """
    Elements told apart only by their test ids (element_identity) share
    their other selectors - the label's role selector fits each of them -
    so a selector they share is marked not unique on each ("unique": false,
    "shared_with": the other keys), and each is located by its own test id
    (qe_common.choose_stable_selector skips a selector that is not unique).
    Returns the number of selectors marked.
    """

    groups = {}
    for entry in merged:
        groups.setdefault(base_identity(entry), []).append(entry)

    marked = 0
    for group in groups.values():
        if len({element_test_id(entry) for entry in group}) < 2:
            continue

        for entry in group:
            others = [other for other in group if other is not entry]
            shared = {normalize_value(s.get("selector")) for other in others
                      for s in other.get("selectors") or [] if isinstance(s, dict)}
            selectors = []
            for s in entry.get("selectors") or []:
                if (isinstance(s, dict) and s.get("kind") != "testid" and s.get("unique") is not False
                        and normalize_value(s.get("selector")) in shared):
                    s = dict(s, unique=False, shared_with=[other["key"] for other in others])
                    marked += 1
                selectors.append(s)
            entry["selectors"] = selectors

    return marked


def element_state(element):
    """
    The element's ARIA state in one scan, e.g. {"aria-expanded": "true"}.
    """

    attributes = element.get("attributes")

    if not isinstance(attributes, dict):
        return {}

    return {
        name: str(attributes[name]).strip().lower()
        for name in STATE_ATTRIBUTES
        if attributes.get(name) is not None
    }


# ============================================================
# Merge
# ============================================================

def merge_scans(scans):
    """
    scans: list of (scan_number, source, elements) in timeline order.

    Returns (merged_elements, statistics).

    Each merged element is the first occurrence (all pruned fields
    kept) plus:
        key          unique within the merged pool
        scans        scan numbers the element appears in
        occurrences  [{"scan", "key", "source", "state"?}] per
                     appearance; "state" holds the ARIA state
                     attributes in that scan (when present)
    """

    by_identity = {}
    merged = []
    used_keys = set()
    total = 0

    for scan_number, source, elements in scans:

        for element in elements:

            total += 1
            identity = element_identity(element)
            original_key = str(element.get("key") or "")

            occurrence = {
                "scan": scan_number,
                "key": original_key,
                "source": source,
            }

            state = element_state(element)

            if state:
                occurrence["state"] = state

            existing = by_identity.get(identity)

            if existing is not None:
                if scan_number not in existing["scans"]:
                    existing["scans"].append(scan_number)

                existing["occurrences"].append(occurrence)
                continue

            key = original_key or f"element@{scan_number}"

            if key in used_keys:
                key = f"{key}@{scan_number}"

            suffix = 2

            while key in used_keys:
                key = f"{original_key}@{scan_number}.{suffix}"
                suffix += 1

            used_keys.add(key)

            entry = dict(element)
            entry["key"] = key
            entry["scans"] = [scan_number]
            entry["occurrences"] = [occurrence]

            by_identity[identity] = entry
            merged.append(entry)

    statistics = {
        "input_element_count": total,
        "merged_element_count": len(merged),
        "duplicates_merged": total - len(merged),
        "selectors_unshared": unshare_selectors(merged),
    }

    return merged, statistics


# ============================================================
# I/O
# ============================================================

def load_pruned_scan(path):
    """
    Returns (elements, scan metadata).
    """

    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)

    elements = data.get("elements", []) if isinstance(data, dict) else data

    if not isinstance(elements, list):
        raise ValueError(f"No element list in {path}")

    metadata = data.get("metadata") if isinstance(data, dict) else None
    scan_meta = (metadata or {}).get("scan_meta") or {}

    meta = {
        field: scan_meta[field]
        for field in SCAN_META_FIELDS
        if scan_meta.get(field)
    }

    return [element for element in elements if isinstance(element, dict)], meta


def merge_files(paths):
    """
    paths in timeline order; scan numbers are 1-based positions.
    """

    loaded = [
        (number, str(path), *load_pruned_scan(path))
        for number, path in enumerate(paths, start=1)
    ]

    scans = [(number, source, elements) for number, source, elements, _ in loaded]

    merged, statistics = merge_scans(scans)

    return {
        "metadata": {
            "sources": [
                {
                    "scan": number,
                    "source": source,
                    "element_count": len(elements),
                    **meta,
                }
                for number, source, elements, meta in loaded
            ],
            "identity_fields": list(IDENTITY_FIELDS) + ["stable_selector", "name", "section"],
            **statistics,
        },
        "elements": merged,
    }


def main(argv=None):

    argv = sys.argv[1:] if argv is None else argv

    if len(argv) < 2:
        raise ValueError(
            "Usage: python agent\\src\\scan_merger.py <merged.json> "
            "<pruned_1.json> [<pruned_2.json> ...]"
        )

    output_file = Path(argv[0])
    input_files = [Path(path) for path in argv[1:]]

    output = merge_files(input_files)

    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w", encoding="utf-8") as file:
        json.dump(output, file, indent=4, ensure_ascii=False)

    metadata = output["metadata"]

    print("=" * 70)
    print("SCAN MERGER")
    print("=" * 70)

    for source in metadata["sources"]:
        print(
            f"Scan {source['scan']}: {source['element_count']:5} "
            f"elements  {source['source']}  "
            f"page: {source.get('page', '(none)')}"
        )

    print("-" * 70)
    print(f"Input elements    : {metadata['input_element_count']}")
    print(f"Duplicates merged : {metadata['duplicates_merged']}")
    print(f"Merged elements   : {metadata['merged_element_count']}")
    print()
    print(f"Output written to: {output_file.resolve()}")


if __name__ == "__main__":
    main()
