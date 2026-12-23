import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

from workspace import generated_dir

import dated_values
from dated_values import undated_elements
from stable_selectors import add_derived


# ============================================================
# Configuration
# ============================================================

# Defaults; override with:
#   python agent\src\dom_pruner.py <scan.json> <pruned.json>
def default_files():
    """(input, output) when none is given: in the workspace's generated folder, found when called."""
    return generated_dir(__file__) / "5.scan.json", generated_dir(__file__) / "pruned_elements_5.json"

# Maximum amount of visible text we consider meaningful.
# Very large aggregated container text is usually not useful
# to the Locator Agent.
MAX_TEXT_LENGTH = 300

# Between an iframe's selector and the selector of an element inside it
# (Browser library; framework_publisher.py splits it into "frame" hops).
FRAME_HOP = ">>>"


# ============================================================
# Element classification
# ============================================================

INTERACTIVE_TAGS = frozenset({
    "a", "button", "input", "select", "textarea", "option",
})

INTERACTIVE_ROLES = frozenset({
    "button", "link", "checkbox", "combobox", "listbox", "menuitem",
    "menuitemcheckbox", "menuitemradio", "option", "radio", "searchbox",
    "slider", "spinbutton", "switch", "tab", "textbox",
})

SEMANTIC_TAGS = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6", "label", "legend", "caption",
})

SEMANTIC_ROLES = frozenset({
    "alert", "alertdialog", "dialog", "heading", "status",
})

# Dialog-like containers are kept even when their text is aggregated.
CONTAINER_ROLES = frozenset({"dialog", "alertdialog", "alert"})

FORM_SEMANTIC_TAGS = frozenset({"label", "legend"})

# These are structural containers.
# We don't automatically remove their descendants.
# We only remove the structural element itself when it has
# no useful semantic information.
STRUCTURAL_TAGS = frozenset({
    "html", "body", "div", "span", "section", "article", "main",
    "header", "footer", "nav", "aside", "ul", "ol", "li", "dl", "dt",
    "dd", "form",
})

# Visibility evidence.
VISIBILITY_KEYS = (
    "visible", "isVisible", "is_visible", "displayed", "isDisplayed",
)
VISIBILITY_CONTAINERS = ("element", "metadata", "state")
HIDDEN_VISIBILITY_VALUES = frozenset({"false", "hidden", "none"})
HIDDEN_ATTRIBUTE_VALUES = frozenset({"true", "hidden"})

# Recorder layouts.
ELEMENT_LIST_KEYS = (
    "elements", "recordedElements", "domElements", "nodes", "items",
)
SCAN_LIST_KEYS = ("scan", "scans", "pages", "results", "snapshots")


# ============================================================
# Utility functions
# ============================================================

def clean(value):
    """
    Convert recorder values into safe strings.
    """
    if value is None:
        return ""

    return str(value).strip()


def get_nested(element, *keys):
    """
    Safely retrieve nested dictionary values.
    """
    value = element

    for key in keys:
        if not isinstance(value, dict):
            return None

        value = value.get(key)

    return value


def first_non_empty(*values):
    """
    Return the first non-empty value, cleaned.
    """
    for value in values:
        value = clean(value)

        if value:
            return value

    return ""


def first_not_none(*values):
    """
    Return the first value that is not None (empty values count).
    """
    for value in values:
        if value is not None:
            return value

    return None


def is_reasonable_text(text):
    """
    Prevent huge descendant-aggregated text from causing
    structural containers to survive pruning.
    """
    text = clean(text)

    return bool(text) and len(text) <= MAX_TEXT_LENGTH


# ============================================================
# Visibility
# ============================================================

def has_hidden_flag(container):
    """
    True when a visibility field explicitly says hidden.
    """
    for key in VISIBILITY_KEYS:
        if key not in container:
            continue

        value = container[key]

        if value is False:
            return True

        if (
            isinstance(value, str)
            and value.lower().strip() in HIDDEN_VISIBILITY_VALUES
        ):
            return True

    return False


def is_visible(element):
    """
    Try to determine whether the recorder considers an element
    visible.

    IMPORTANT:
    The recorder schema may not have an explicit "visible"
    field. Therefore we only reject an element when there is
    explicit evidence that it is hidden.

    We do NOT assume missing visibility information means hidden.
    """

    # Direct visibility fields
    if has_hidden_flag(element):
        return False

    # Nested visibility information
    for container_key in VISIBILITY_CONTAINERS:
        container = element.get(container_key)

        if isinstance(container, dict) and has_hidden_flag(container):
            return False

    # If explicit hidden attribute exists
    attributes = element.get("attributes")

    if isinstance(attributes, dict):
        hidden = attributes.get("hidden")

        if hidden is True:
            return False

        if (
            isinstance(hidden, str)
            and hidden.lower().strip() in HIDDEN_ATTRIBUTE_VALUES
        ):
            return False

        aria_hidden = attributes.get("aria-hidden")

        if (
            isinstance(aria_hidden, str)
            and aria_hidden.lower().strip() == "true"
        ):
            return False

    return True


# ============================================================
# Normalization
# ============================================================

def normalize_elements(raw_elements):
    """
    A scan's elements normalized (normalize_element), in page order, with every test id or data value holding a
    date matched by its stable part and the newest row picked (dated_values.undated_elements): what every reader of
    a scan for the build uses.
    """

    return undated_elements([normalize_element(raw) for raw in raw_elements if isinstance(raw, dict)])


def normalize_element(raw):
    """
    Normalize the recorder's different naming conventions
    into one generic structure.

    No application-specific knowledge is used here.
    """

    # Some recorder formats wrap the actual DOM element under
    # an "element" property. Preserve top-level metadata while
    # preferring nested element properties.
    if isinstance(raw.get("element"), dict):
        raw = {**raw, **raw["element"]}

    def from_raw_or_attribute(name):
        return first_non_empty(
            raw.get(name),
            get_nested(raw, "attributes", name),
        )

    selectors = raw.get("selectors", [])

    # Keep selector information, but IMPORTANT:
    # selectors are evidence and NOT a reason to retain an element.
    if not isinstance(selectors, list):
        selectors = []

    # Stable selectors the crawler derived and checked on the live page
    # (stable_selectors.check_live): kept, and not derived again offline.
    live = raw.get("derivedSelectors")
    if isinstance(live, list):
        selectors = selectors + [selector for selector in live if isinstance(selector, dict)]

    # An element inside an iframe (crawler.py frame scans): its selectors
    # find it from the page through the iframe (Browser's "iframe >>> el").
    frame = clean(raw.get("frame"))
    if frame:
        selectors = [
            {**selector, "selector": f"{frame} {FRAME_HOP} {selector['selector']}"}
            if isinstance(selector, dict) and isinstance(selector.get("selector"), str)
            and FRAME_HOP not in selector["selector"] else selector
            for selector in selectors
        ]

    return {
        "key": clean(raw.get("key")),
        "tag": first_non_empty(
            raw.get("tag"),
            raw.get("elementTag"),
        ).lower(),
        "role": first_non_empty(
            raw.get("role"),
            raw.get("elementRole"),
        ).lower(),
        "text": first_non_empty(
            raw.get("text"),
            raw.get("visibleText"),
            raw.get("innerText"),
        ),
        "accessible_name": first_non_empty(
            raw.get("accessibleName"),
            raw.get("accessible_name"),
            raw.get("ariaLabel"),
            raw.get("aria-label"),
        ),
        "placeholder": from_raw_or_attribute("placeholder"),
        "title": from_raw_or_attribute("title"),
        "nearby_text": first_non_empty(
            raw.get("nearbyText"),
            raw.get("nearby_text"),
        ),
        "type": from_raw_or_attribute("type").lower(),
        "href": from_raw_or_attribute("href"),
        "attributes": raw.get("attributes", {}),
        "parent": raw.get("parent"),
        "grandparent": raw.get("grandparent"),
        "section": raw.get("section"),
        "selectors": [
            selector
            for selector in selectors
            if isinstance(selector, dict)
        ],
        # Also preserve direct selector fields when available.
        "css_path": first_non_empty(
            raw.get("cssPath"),
            raw.get("css_path"),
        ),
        "xpath": clean(raw.get("xpath")),
        "get_by_role": first_not_none(
            raw.get("getByRole"),
            raw.get("get_by_role"),
        ),
        "get_by": first_not_none(
            raw.get("getBy"),
            raw.get("get_by"),
        ),
        "rect": raw.get("rect"),
        "rendering_type": raw.get("renderingType"),
        "rendering_reason": raw.get("renderingReason"),
        "scroll": raw.get("scroll"),
        # Plain text the crawler's text pass added (not a control).
        **({"text_pass": True} if raw.get("textPass") else {}),
        **({"derived_live": True} if isinstance(live, list) else {}),
        # The iframe it is in (its selectors already go through it).
        **({"frame": frame, "frame_url": clean(raw.get("frameUrl"))} if frame else {}),
        # In an open shadow root (GAP-06): css and role selectors pierce it; an xpath does not.
        **({"shadow": True} if raw.get("inShadowDom") else {}),
        # Visibility fields a recorder wrote (is_visible / should_keep read them); none: nothing added.
        **{key: raw[key] for key in VISIBILITY_KEYS if key in raw},
        **{key: raw[key] for key in VISIBILITY_CONTAINERS if key != "element" and isinstance(raw.get(key), dict)},
    }


# ============================================================
# Semantic checks
# ============================================================

def has_user_facing_text(element):
    """
    Determine whether the element has useful semantic content.
    """

    return bool(
        is_reasonable_text(element["text"])
        or element["accessible_name"]
        or element["placeholder"]
        or element["title"]
    )


# ============================================================
# Pruning decision
# ============================================================

def should_keep(element):
    """
    Aggressive generic semantic pruning.

    IMPORTANT:

    This function deliberately does NOT use:
        - selector existence
        - CSS path existence
        - XPath existence
        - data-* attributes
        - IDs
        - class names

    Those are locator evidence.

    They are NOT semantic evidence.

    No application-specific terminology appears here.

    Returns (keep, reason). The order of the checks matters:
    the first matching rule supplies the reason.
    """

    # 1. Explicitly hidden elements
    if not is_visible(element):
        return False, "invisible"

    tag = element["tag"]
    role = element["role"]

    # 2. Interactive elements
    if tag in INTERACTIVE_TAGS:
        return True, "interactive_tag"

    if role in INTERACTIVE_ROLES:
        return True, "interactive_role"

    # 3. Semantic validation elements
    user_facing = has_user_facing_text(element)

    if tag in SEMANTIC_TAGS and user_facing:
        return True, "semantic_tag"

    if role in SEMANTIC_ROLES and user_facing:
        return True, "semantic_role"

    if role in CONTAINER_ROLES:
        return True, "semantic_container"

    # 4. Form-related semantic elements (any text length)
    if tag in FORM_SEMANTIC_TAGS and (
        element["text"] or element["accessible_name"]
    ):
        return True, "form_semantic"

    # 5. Generic elements with short meaningful text, e.g.
    #    <span>$</span>, <span>USD</span>, <div>Success</div>.
    #    Huge containers with aggregated descendant text are
    #    not retained.
    if is_reasonable_text(element["text"]):
        return True, "visible_text"

    # 6-8. Accessible name / placeholder / title without text
    for field in ("accessible_name", "placeholder", "title"):
        if element[field]:
            return True, field

    # 9. Everything else is noise for the Locator Agent
    if tag in STRUCTURAL_TAGS:
        return False, "empty_structural_container"

    return False, "no_semantic_information"


# ============================================================
# Duplicate handling
# ============================================================

SIGNATURE_FIELDS = (
    "tag", "role", "text", "accessible_name", "placeholder", "title",
)


def make_semantic_signature(element):
    """
    Deduplicate only when the semantic identity is genuinely
    identical AND it is the same DOM element.

    The element's DOM path (css_path, else xpath) is part of the
    signature: two elements with the same text at different places
    (e.g. a header and a footer link) are different elements, and a
    test may target either. Locator selectors are still not used.
    """

    # The frame it is in (GAP-06): a frame's css path starts at its own document, so a frame's "Pay" button and the
    # page's have one path ("html > body > button") and are still two elements.
    return tuple(element.get(field, "") for field in SIGNATURE_FIELDS) + (
        element.get("css_path") or element.get("xpath") or "", element.get("frame") or "",
    )


def deduplicate(elements):
    """
    Remove exact semantic duplicates while preserving order.
    """

    seen = set()
    unique = []
    duplicates = []

    for element in elements:
        signature = make_semantic_signature(element)

        # Don't deduplicate completely empty semantic signatures.
        # Such elements should normally already have been removed.
        if any(signature) and signature in seen:
            duplicates.append(element)
            continue

        if any(signature):
            seen.add(signature)

        unique.append(element)

    return unique, duplicates


# ============================================================
# Recorder extraction
# ============================================================

def first_list(container, keys):
    """
    First value under keys that is a list, else None.
    """
    for key in keys:
        value = container.get(key)

        if isinstance(value, list):
            return value

    return None


def extract_elements(data):
    """
    Extract recorder elements without making assumptions about
    application structure.

    Supports several common recorder layouts.
    """

    # Direct list
    if isinstance(data, list):
        return data

    if not isinstance(data, dict):
        return []

    elements = first_list(data, ELEMENT_LIST_KEYS)

    if elements is not None:
        return elements

    # Some recorder formats store elements inside scans.
    for key in SCAN_LIST_KEYS:
        value = data.get(key)

        if not isinstance(value, list):
            continue

        collected = [
            element
            for item in value
            if isinstance(item, dict)
            for element_key in ELEMENT_LIST_KEYS
            if isinstance(item.get(element_key), list)
            for element in item[element_key]
        ]

        if collected:
            return collected

    return []


# ============================================================
# Pruning pipeline
# ============================================================

def prune(elements):
    """
    Returns (retained, removed, retention_reasons, removal_reasons).
    Retained elements get a "retention_reason" field.
    """

    retained = []
    removed = []

    retention_reasons = Counter()
    removal_reasons = Counter()

    for element in elements:
        keep, reason = should_keep(element)

        if keep:
            element["retention_reason"] = reason
            retained.append(element)
            retention_reasons[reason] += 1
        else:
            removed.append(element)
            removal_reasons[reason] += 1

    return retained, removed, retention_reasons, removal_reasons


# ============================================================
# Diagnostic output
# ============================================================

def print_banner(title):
    print()
    print("=" * 70)
    print(title)
    print("=" * 70)


def print_sample(elements, title, count=20):
    print_banner(title)

    for index, element in enumerate(elements[:count], start=1):
        print(
            f"{index:03d}. "
            f"tag={element.get('tag')!r} | "
            f"role={element.get('role')!r} | "
            f"text={element.get('text')!r} | "
            f"accessible={element.get('accessible_name')!r} | "
            f"placeholder={element.get('placeholder')!r}"
        )


def print_reasons(title, label, reasons, empty_message):
    print()
    print(title)
    print("-" * 70)

    if not reasons:
        print(empty_message)
        return

    for reason, count in reasons.most_common():
        print(f"{label:<8}{reason:<30} {count}")


# ============================================================
# Cleaning a scan (the crawler, the build)
# ============================================================
#
# The crawler cleans each page's scans when it has written them
# (clean_scans: <n>.pruned.json next to <n>.scan.json); the build reuses
# a crawl's cleaned file while the scan and this code are unchanged, else
# cleans the scan itself. Offline, after a change to this code:
#     python agent\src\dom_pruner.py --clean-crawl <crawl output folder>

CODE_DIR = Path(__file__).resolve().parent
# The code a cleaned file depends on: a change to any cleans every scan again.
PRUNER_FILES = ("dom_pruner.py", "stable_selectors.py", "dated_values.py")
SCAN_SUFFIX = ".scan.json"
PRUNED_SUFFIX = ".pruned.json"


def pruner_fingerprint():
    """The cleaning code's hash (each of PRUNER_FILES' sha256, joined): the build compares it too."""

    code = "".join(hashlib.sha256((CODE_DIR / name).read_bytes()).hexdigest() for name in PRUNER_FILES)
    # What the cleaning reads from the framework maps: only their pick forms, not the rest of a map.
    return code + hashlib.sha256("|".join(dated_values.pick_form(w) for w in ("first", "last")).encode()).hexdigest()


def clean_scan(recorder, source):
    """
    A scan cleaned: (the cleaned file {"metadata", "elements"}, details
    {"elements", "retained", "removed", "duplicates", "retention_reasons",
    "removal_reasons", "derived"}). Raises ValueError for a file with no
    element list (an empty list - a page scanned while loading - is a
    scan with nothing to keep).
    """

    raw_elements = extract_elements(recorder)
    scan_meta = recorder.get("meta") if isinstance(recorder, dict) else None
    scan_meta = scan_meta if isinstance(scan_meta, dict) else {}
    empty_scan = isinstance(recorder, dict) and isinstance(recorder.get("elements"), list)
    if not raw_elements and not empty_scan:
        raise ValueError(f"No recorder elements were found. Check the structure of {Path(source).name}.")

    elements = normalize_elements(raw_elements)
    # Elements whose recorded selectors are all fragile get stable ones
    # derived from the scan (each unique among the scan's elements).
    derived = add_derived(elements, language=scan_meta.get("lang") or None)
    retained, removed, retention_reasons, removal_reasons = prune(elements)
    unique_retained, duplicates = deduplicate(retained)

    output = {
        "metadata": {
            "source": str(source),
            "original_element_count": len(elements),
            "retained_before_deduplication": len(retained),
            "duplicates_removed": len(duplicates),
            "retained_after_deduplication": len(unique_retained),
            "removed": len(removed),
            "max_text_length": MAX_TEXT_LENGTH,
            "scan_meta": scan_meta,
        },
        "elements": unique_retained,
    }
    return output, {"raw": raw_elements, "elements": elements, "retained": retained, "removed": removed,
                    "duplicates": duplicates, "unique": unique_retained, "derived": derived,
                    "retention_reasons": retention_reasons, "removal_reasons": removal_reasons,
                    "scan_meta": scan_meta, "empty_scan": empty_scan}


def cleaned_file(scan):
    """<n>.pruned.json next to <n>.scan.json."""

    scan = Path(scan)
    return scan.with_name(scan.name[:-len(SCAN_SUFFIX)] + PRUNED_SUFFIX)


def clean_inputs(scan, fingerprint=None):
    """What a scan's cleaned file is made from (its metadata "built_from"): the scan's and the code's hashes."""

    return {"scan_sha256": hashlib.sha256(Path(scan).read_bytes()).hexdigest(),
            "pruner_sha256": fingerprint or pruner_fingerprint()}


def clean_scans(folder, fingerprint=None):
    """
    Each <n>.scan.json of the folder cleaned into <n>.pruned.json, unless
    its cleaned file was made from this scan by this code. Returns
    (cleaned, kept, failed) counts; a scan that cannot be cleaned is
    left to the build (it cleans it, or says why).
    """

    fingerprint = fingerprint or pruner_fingerprint()
    cleaned = kept = failed = 0
    for scan in sorted(Path(folder).glob(f"*{SCAN_SUFFIX}")):
        target = cleaned_file(scan)
        try:
            inputs = clean_inputs(scan, fingerprint)
            if target.exists() and (json.loads(target.read_text(encoding="utf-8")).get("metadata") or {}).get(
                    "built_from") == inputs:
                kept += 1
                continue
            output, _ = clean_scan(json.loads(scan.read_text(encoding="utf-8")), scan)
        except (OSError, ValueError):
            failed += 1
            continue
        output["metadata"]["built_from"] = inputs
        target.write_text(json.dumps(output, ensure_ascii=False), encoding="utf-8")
        cleaned += 1
    return cleaned, kept, failed


def clean_crawl(crawl):
    """Every scans folder of a crawl output cleaned (clean_scans); returns the summed counts."""

    fingerprint = pruner_fingerprint()
    totals = [0, 0, 0]
    for folder in sorted({scan.parent for scan in Path(crawl).rglob(f"scans/*{SCAN_SUFFIX}")}):
        for n, count in enumerate(clean_scans(folder, fingerprint)):
            totals[n] += count
    return tuple(totals)


# ============================================================
# Main
# ============================================================

def main(argv=None):

    argv = sys.argv[1:] if argv is None else argv

    if argv[:1] == ["--clean-crawl"]:
        cleaned, kept, failed = clean_crawl(argv[1])
        print(f"{cleaned} scans cleaned, {kept} already clean, {failed} not cleanable (left to the build)")
        return

    default_input, default_output = default_files()
    input_file = Path(argv[0]) if len(argv) > 0 else default_input
    output_file = Path(argv[1]) if len(argv) > 1 else default_output

    print("=" * 70)
    print("GENERIC DOM PRUNER")
    print("=" * 70)

    for label, path in (
        ("Running file:", Path(__file__)),
        ("Input:", input_file),
        ("Output:", output_file),
    ):
        print()
        print(label)
        print(path.resolve())

    # --------------------------------------------------------
    # Load recorder
    # --------------------------------------------------------

    if not input_file.exists():
        raise FileNotFoundError(
            f"Recorder file not found: {input_file.resolve()}"
        )

    with open(input_file, "r", encoding="utf-8") as file:
        recorder = json.load(file)

    # Scan-level recorder metadata (page name, url, title ...) is
    # passed through: later steps name pages from it.
    output, details = clean_scan(recorder, input_file)
    raw_elements, scan_meta = details["raw"], details["scan_meta"]

    if str(scan_meta.get("truncated")).lower() == "true":
        print(
            f"WARNING: the recorder truncated this scan "
            f"({scan_meta.get('found')} found, "
            f"{scan_meta.get('elements')} kept)"
        )

    print()
    print(f"Recorder elements found: {len(raw_elements)}")

    # A scan whose element list is there but empty (taken while a page
    # was loading) gives an empty pruned file: a test's route may pass
    # through that state. No element list at all is a wrong file (clean raises).
    if not raw_elements:
        print(f"WARNING: {input_file.name} has no elements (a page scanned while loading)")

    elements, retained, removed = details["elements"], details["retained"], details["removed"]
    unique_retained, duplicates = details["unique"], details["duplicates"]
    retention_reasons, removal_reasons = details["retention_reasons"], details["removal_reasons"]

    print(f"Normalized elements: {len(elements)}")

    if details["derived"]:
        print(f"Stable selectors derived for {details['derived']} element(s) with only fragile ones")

    print_sample(elements, "SAMPLE NORMALIZED ELEMENTS", count=20)

    # --------------------------------------------------------
    # Save
    # --------------------------------------------------------

    output_file.parent.mkdir(parents=True, exist_ok=True)

    with open(output_file, "w", encoding="utf-8") as file:
        json.dump(output, file, indent=4, ensure_ascii=False)

    # --------------------------------------------------------
    # Summary
    # --------------------------------------------------------

    print_banner("PRUNING SUMMARY")

    print(f"Original elements       : {len(elements)}")
    print(f"Retained before dedup   : {len(retained)}")
    print(f"Duplicates removed      : {len(duplicates)}")
    print(f"Retained after dedup    : {len(unique_retained)}")
    print(f"Removed                  : {len(removed)}")

    print_reasons(
        "RETENTION REASONS", "KEEP", retention_reasons,
        "No elements retained.",
    )

    print_reasons(
        "REMOVAL REASONS", "REMOVE", removal_reasons,
        "No elements removed.",
    )

    print_sample(unique_retained, "SAMPLE RETAINED ELEMENTS", count=30)
    print_sample(removed, "SAMPLE REMOVED ELEMENTS", count=20)

    print_banner("DONE")

    print()
    print("Output written to:")
    print(output_file.resolve())


if __name__ == "__main__":
    main()
