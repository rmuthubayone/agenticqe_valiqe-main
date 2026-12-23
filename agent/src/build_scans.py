"""
The scans of a test: finding them, their pages and recording times, choosing and ordering them, the cleaned
file of each; the crawl configs the crawl came from.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

import re
from pathlib import Path

import state_home
from workspace import crawl_configs_dir
from crawl_scans import crawl_roots
from build_common import load, save

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = (
    "AGENT_DIR",
    "SCAN_PATTERN",
)


# ============================================================
# Scans
# ============================================================

def find_scans(folder):
    """
    <n>.scan.json files in the folder, in number order (the page-state
    timeline).
    """

    folder = Path(folder)

    if not folder.is_dir():
        return []

    scans = [
        (int(match.group(1)), path)
        for path in folder.iterdir()
        if (match := SCAN_PATTERN.match(path.name))
    ]

    return [path for _, path in sorted(scans)]


def page_part(label):
    """
    "Home / Country selector" -> "home".
    """

    return str(label or "").split("/")[0].strip().lower()


def scan_page(scan):
    """
    The page of a scan's recorder label, or "" without page metadata.
    """

    try:
        meta = load(scan).get("meta") or {}
    except (OSError, ValueError, AttributeError):
        return ""

    return page_part(meta.get("page"))


def scan_time(scan):
    """
    When the scan was recorded (recorder meta.scannedAt, ISO time), or "".
    """

    try:
        return str((load(scan).get("meta") or {}).get("scannedAt") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def find_library_scans(folder):
    """
    Scans of a scan library: <n>.scan.json in the folder itself, then
    in each page sub-folder (<library>/<Page>/<n>.scan.json), each in
    number order. select_scans orders them across sub-folders.
    """

    folder = Path(folder)

    if not folder.is_dir():
        return []

    scans = find_scans(folder)

    for sub_folder in sorted(path for path in folder.iterdir() if path.is_dir()):
        scans += find_scans(sub_folder)

    return scans


def select_scans(test_case, scans, library=None):
    """
    Deterministic scan selection: when steps name their page ("page"
    field), keep only the scans recorded on those pages; otherwise
    keep all. library: the scan library folder the scans came from
    (its sub-folders are pages). Returns (scans, note).

    Order (the page-state timeline the locator agent relies on): scans
    from one folder keep their number order. Scans from page
    sub-folders are ordered by the page's first appearance in the
    steps, then by number - so a flow that comes back to an earlier
    page cannot be expressed this way (use one numbered folder).
    """

    steps = [step for step in test_case.get("steps", []) if isinstance(step, dict)]
    page_order = []

    for step in steps:
        page = page_part(step.get("page"))

        if page and page not in page_order:
            page_order.append(page)

    recorded = {scan: scan_page(scan) for scan in scans}
    notes = []

    # A scan in a page sub-folder carrying another page label was
    # probably saved in the wrong folder (the label decides).
    folders = {scan.parent for scan in scans}
    misfiled = {}

    for scan in scans:
        in_page_folder = library is not None and scan.parent != Path(library)

        if in_page_folder and recorded[scan] and recorded[scan] != page_part(scan.parent.name):
            misfiled.setdefault(scan.parent.name, []).append(
                f"{scan.name} '{recorded[scan]}'"
            )

    for folder, labels in sorted(misfiled.items()):
        notes.append(
            f"WARNING folder {folder} holds scans labelled for another "
            f"page in the recorder: {', '.join(labels)}"
        )

    if not page_order:
        notes.insert(0, "all scans (steps name no page)")

        if len(folders) > 1:
            # No page order from the steps: the order the scans were
            # recorded in (recorder meta.scannedAt); stable, so scans
            # without a time keep their folder / number order.
            scans = sorted(scans, key=lambda scan: scan_time(scan) or "")
            notes[0] += " in recording order"

        return scans, "; ".join(notes)

    selected = [scan for scan in scans if recorded[scan] in page_order]
    missing = [page for page in page_order if page not in recorded.values()]

    if not selected:
        notes.insert(0, f"no scan recorded on pages {page_order}; using all scans")
        return scans, "; ".join(notes)

    if len({scan.parent for scan in selected}) > 1:
        # Stable sort: number order within each page is kept.
        selected.sort(key=lambda scan: page_order.index(recorded[scan]))
        notes.insert(0, f"scans of pages {[p for p in page_order if p not in missing]} (in step order)")
    else:
        notes.insert(0, f"scans of pages {[p for p in page_order if p not in missing]}")

    if missing:
        notes.append(f"WARNING no scan recorded on pages {missing}")

    return selected, "; ".join(notes)


def crawl_page_label(scan):
    """
    The crawl page a scan is a state of now: its page folder's report
    label, else None (not a crawl's scan). A scan records the page it was
    taken on, which goes stale when the crawl's pages are renamed, and a
    page scan added from a browser tab records none.
    """

    return page_folder_label(Path(scan).parent.parent)


def page_folder_label(folder):
    """A crawl page folder's report label, else None (not a crawl's page)."""

    try:
        return load(Path(folder) / "crawl_report.json").get("label") or None
    except (OSError, ValueError, AttributeError):
        return None


def stamp_page(pruned, label):
    """The cleaned file names the crawl page its scan is a state of (scan_meta.page; what it recorded: scanned_page)."""

    data = load(pruned)
    meta = data.setdefault("metadata", {}).setdefault("scan_meta", {})
    if meta.get("page") != label:
        meta["scanned_page"], meta["page"] = meta.get("page"), label
        save(pruned, data)


def app_configs(library):
    """The crawl configs the crawl came from (named like its folder, or its "app")."""

    configs = []
    for root in crawl_roots(library):
        name = Path(root).name.lower()
        for path in sorted(crawl_configs_dir(__file__).glob("*.json")):
            try:
                config = load(path)
            except (OSError, ValueError):
                continue
            app = str(config.get("app") or path.stem).lower()
            if (name in (path.stem.lower(), app) or name.startswith(f"{path.stem.lower()}_")) \
                    and config not in configs:
                configs.append(config)
    return configs


def deny_phrases(library):
    """The deny_actions of the crawl configs the crawl came from."""

    phrases = [str(p).lower() for config in app_configs(library) for p in config.get("deny_actions") or []]
    return list(dict.fromkeys(phrases))


def never_repeat_phrases(library):
    """Actions a discovery round never repeats, whatever "Respect deny actions" says: the never_repeat_actions of
    crawl_configs/defaults.json and of the crawl configs the crawl came from (money moved, approvals given,
    orders placed: a second round would do them again on a shared application)."""
    try:
        from crawl_pages import shared_defaults     # the one reader of defaults.json: fills what the installation's copy lacks
        defaults = shared_defaults(state_home.crawl_configs(AGENT_DIR / "crawl_configs") / "defaults.json", True)
    except (OSError, ValueError):
        defaults = {}
    phrases = [str(p).lower() for config in [defaults] + app_configs(library)
               for p in config.get("never_repeat_actions") or []]
    return list(dict.fromkeys(phrases))


# ============================================================
# The scans of one test
# ============================================================

def add_closest_states(scans, step_states):
    """
    A step no crawled state shows by its words ("Click on Apply below
    the Pin field") still runs on the page the step before it is on:
    the states of that page holding most of its words (the route's
    "closest") are merged too, after the state the step before runs
    in - a state recorded on its own (the gift card's Apply enabled
    once the PIN is typed) is the locator's evidence. Returns the
    scans added, in place in `scans`.
    """

    added = []
    previous = None

    for state in step_states:
        if state.get("scan"):
            previous = state
            continue

        if previous is None:
            continue

        at = next((i for i, scan in enumerate(scans) if str(scan) == str(previous["scan"])), None)

        for near in state.get("closest") or []:
            if near.get("page") != previous.get("page") or at is None:
                continue

            scan = next((s for s in scans if str(s) == near["scan"]), None)

            if scan is None:
                scan = type(scans[at])(near["scan"]) if scans else near["scan"]
                at += 1
                scans.insert(at, scan)
                added.append(scan)

    return added


def pruned_file(scan, library, out):
    """
    Where a scan's pruned file goes: a library scan's is shared by all
    tests (generated/pages/<Page>/<n>.pruned.json, next to the test
    folders); a test's own scan's stays in the test folder.
    """

    name = re.sub(r"\.scan\.json$", "", scan.name, flags=re.IGNORECASE) + ".pruned.json"

    if library is not None:
        try:
            relative = scan.resolve().relative_to(Path(library).resolve())
            return out.parent / "pages" / relative.parent / name
        except ValueError:
            pass

    return out / "pruned" / name


# ============================================================
# Other recordings of the test's pages (NEW-247)
# ============================================================

OTHER_RECORDINGS_PER_PAGE = 40      # the newest other recordings of one crawl page folder compared
OTHER_RECORDINGS_PER_TYPE = 40      # and of one page type, over all its pages: a record's page has one page per record
CAPTURED_SCAN = "scan.json"          # a run's capture of the page it reached (run_capture.SCAN_FILE)
CAPTURED_INFO = "capture.json"       # its url (run_capture.CAPTURE_FILE)


def _recording(path):
    """(elements, url) of a recording: a cleaned scan as it is, a raw one cleaned in memory (never written: a build
    never writes into the crawl), else None."""

    import dom_pruner
    try:
        data = load(path)
        if not str(path).lower().endswith(dom_pruner.PRUNED_SUFFIX):
            data = dom_pruner.clean_scan(data, path)[0]
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    meta = (data.get("metadata") or {}).get("scan_meta") or {}
    elements = [e for e in data.get("elements") or [] if isinstance(e, dict)]
    return (elements, meta.get("url")) if elements else None


def _page_recordings(folder, own):
    """A crawl page folder's recordings but the pool's own (own: resolved paths): its cleaned scans, a raw scan the
    crawler left uncleaned, the newest first (OTHER_RECORDINGS_PER_PAGE)."""

    import dom_pruner
    scans = Path(folder) / "scans"
    if not scans.is_dir():
        return []
    found = {}
    for path in scans.iterdir():
        name = path.name.lower()
        if name.endswith(dom_pruner.PRUNED_SUFFIX):
            found[name[:-len(dom_pruner.PRUNED_SUFFIX)]] = path
        elif name.endswith(dom_pruner.SCAN_SUFFIX):
            found.setdefault(name[:-len(dom_pruner.SCAN_SUFFIX)], path)
    paths = [path for path in found.values()
             if path.resolve() not in own and dom_pruner.cleaned_file(path).resolve() not in own
             and path.with_name(path.name.replace(dom_pruner.PRUNED_SUFFIX, dom_pruner.SCAN_SUFFIX)).resolve()
             not in own]
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[:OTHER_RECORDINGS_PER_PAGE]


def _newest(path):
    try:
        return path.stat().st_mtime, str(path)
    except OSError:
        return 0, str(path)


def other_recordings(sources, scans, library=None, types=None, captures=None):
    """
    The other recordings of the test's pages the build compares its pool with (dated_values.compared): what differs
    between two recordings of one page is data, never an exact locator (NEW-247). For the pool's sources
    (scan_merger's metadata, in the order of scans, the test's scan files):
        the other scans and states of each scan's crawl page (its folder)
        the scans of the crawl's other pages of the same page type (types: page_types.json {label: type}), in each
        crawl of the library - a record's page has one page per record crawled
        a run's capture of the page it reached (captures: <out>/captures/<run>/scan.json, capture.json's url): the
        test's own earlier run, on other records
    Read only. Returns (elements, {scan: url}, {scan: [pool page labels]}): each element a copy with "scans" its
    recording's own id ("other:<n>").
    """

    sources = [s for s in sources or [] if isinstance(s, dict)]
    scans = [Path(scan) for scan in scans or []]
    types = types or {}
    import dom_pruner
    own = {path.resolve() for scan in scans for path in (scan, dom_pruner.cleaned_file(scan))}
    labels = {}                         # page folder -> the pool page labels it is a recording of
    for scan, source in zip(scans, sources):
        if source.get("page"):
            labels.setdefault(scan.parent.parent.resolve(), set()).add(source["page"])
    by_type = {}
    for label in {source.get("page") for source in sources if source.get("page")}:
        if types.get(label):
            by_type.setdefault(types[label], set()).add(label)
    if by_type and library:
        for root in crawl_roots(library):
            for folder in Path(root).iterdir():
                label = page_folder_label(folder) if folder.is_dir() else None
                if label and types.get(label) in by_type:
                    labels.setdefault(folder.resolve(), set()).update(by_type[types[label]])
    found = []
    for pool in sorted({tuple(sorted(pool)) for pool in labels.values()}):       # one page type (or page): one cap
        group = [path for folder, labelled in sorted(labels.items()) if tuple(sorted(labelled)) == pool
                 for path in _page_recordings(folder, own)]
        found += [(path, list(pool)) for path in sorted(group, key=_newest, reverse=True)[:OTHER_RECORDINGS_PER_TYPE]]
    if captures and Path(captures).is_dir():
        from dated_values import page_shape
        for run in sorted(Path(captures).iterdir()):
            try:
                url = load(run / CAPTURED_INFO).get("url")
            except (OSError, ValueError, AttributeError):
                continue
            pool = sorted({s["page"] for s in sources if s.get("page") and page_shape(s.get("url")) == page_shape(url)})
            if pool and (run / CAPTURED_SCAN).exists():
                found.append((run / CAPTURED_SCAN, pool))
    elements, pages, pages_of = [], {}, {}
    for number, (path, pool) in enumerate(found, start=1):
        recording = _recording(path)
        if recording is None:
            continue
        scan = f"other:{number}"
        pages[scan], pages_of[scan] = recording[1], pool
        elements += [dict(element, scans=[scan]) for element in recording[0]]
    return elements, pages, pages_of
