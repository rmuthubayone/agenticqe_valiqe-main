"""A scan as one more state of a known page: adopt, add, replace and remove states."""

import json
import shutil
from pathlib import Path
from crawl_store import (PAGE_SUMMARY, REPORT, SCANS, SCREENSHOTS, SITE, STATES, TRANSITIONS, CrawlStore, PageFiles,
                         History, scan_name, file_renumbered, shot_name)
from crawl_common import _now_iso, _read_json, _site_entry, _slug
from crawl_frames import state_id
from crawl_words import call_words
from crawl_run_state import clean_page_scans
from crawl_signatures import set_signature, signature_parts
from crawl_history import (archive_page, find_page, history_folder, HISTORY_KEEP, known_pages, new_page_folder,
                           settle_page_type)
from crawl_report import _merge_entries, flush_summaries, site_list, write_coverage


def adopt_scan(out_dir, staged_folder, config, url=None, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    A scan-only page folder taken elsewhere (crawl_url --scan-only into a
    staging folder, the recorder's page scans) made the crawl's current
    results for its URL: the known page's results move to its history
    first; a new URL becomes a new page. Returns its site entry.
    """

    out_dir, staged = Path(out_dir), Path(staged_folder)
    report = PageFiles(staged).read(REPORT)
    if report is None:
        raise FileNotFoundError(f"no crawl_report.json in {staged}")
    url = url or report.get("entry_url")
    entries = known_pages(out_dir)
    known = find_page(out_dir, url, config, entries)
    title = next((s.get("title") for s in PageFiles(staged).read(STATES, []) or [] if isinstance(s, dict)), None)
    display = None
    if known:
        folder = CrawlStore(out_dir).page_dir(known["folder"])
    elif title:
        from page_names import new_page_name, page_headings, record_name
        folder_name, display = new_page_name(out_dir, url, title, page_headings(staged))
        folder = CrawlStore(out_dir).page_dir(folder_name)
        if folder.is_dir():
            # No word of its address, title or headings left to tell it from the page of its name: it joins that
            # page as one more state (that page's results stay; their copy before is in its history).
            return join_scan(out_dir, staged, folder, config, url, history_dir, keep, reason)
        record_name(out_dir, folder_name, display)
    else:
        folder = CrawlStore(out_dir).page_dir(new_page_folder(out_dir, url))
        if folder.is_dir():      # no word of its address tells it from that page (and no title): it joins it
            return join_scan(out_dir, staged, folder, config, url, history_dir, keep, reason)
    previous = PageFiles(folder).read(REPORT)
    archive_page(folder, history_dir, keep, reason=reason or "replaced by a scan")
    folder.mkdir(parents=True, exist_ok=True)
    for item in list(staged.iterdir()):
        shutil.move(str(item), str(PageFiles(folder).path(item.name)))
    name = (known or {}).get("name") or (previous or {}).get("page") or folder.name
    report = PageFiles(folder).read(REPORT, {})
    report.update({"page": name, "label": (previous or {}).get("label") or f"{_slug(config.get('app'), 'app')}_{_slug(name)}",
                   "entry_url": url, "adopted_at": _now_iso()})
    if display:
        report["display_name"] = display
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    report["page_type"] = settle_page_type(out_dir, folder, previous, config, entries)
    entry = _site_entry(url, folder, report, known, via="scan")
    _merge_entries(out_dir, [entry])
    return entry


def join_scan(out_dir, staged, folder, config, url, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """A scan of a page not known by its URL that joins the page `folder` (new_page_name: no word left to tell them
    apart) as one more state (add_state), its URL one more of that page's. Returns its site entry."""

    new = staged_state(staged, config)
    add_state(folder, staged, new, history_dir, keep,
              reason or f"joined the page of its name: nothing tells {url} apart from it", more={"joined_from": {"url": url}})
    report = PageFiles(folder).read(REPORT, {}) or {}
    entry = _site_entry(url, folder, report, None, via="scan state")
    _merge_entries(out_dir, [entry])
    shutil.rmtree(staged, ignore_errors=True)     # taken, as adopt_scan takes a staged scan's files: the folder stays
    Path(staged).mkdir(parents=True, exist_ok=True)
    return entry


def copy_to_history(folder, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    A copy of a page folder's current results in its history (as
    archive_page, the folder left as it is): the version before a change
    that keeps them (add_scan_state). Returns the version folder.
    """

    folder = Path(folder)
    report = PageFiles(folder).read(REPORT)
    if report is None:
        return None
    history = History(history_dir or history_folder(folder.parent))
    target = history.next_version(folder.name)
    shutil.copytree(folder, target)
    info = {"page": folder.name, "archived_at": _now_iso(), "reason": reason,
            "entry_url": report.get("entry_url"), "states": report.get("states"),
            "transitions": report.get("transitions"), "page_type": report.get("page_type"),
            "scan_only": bool((report.get("coverage") or {}).get("scan_only")),
            "page_signature": report.get("page_signature")}
    history.write_info(target, json.dumps(info, indent=2, ensure_ascii=False))
    history.keep_last(folder.name, keep)
    return target


def staged_state(staged, config):
    """
    The state of a scan-only page folder (a page scan, a tab scan), its
    state id made again from its scan with this crawler's rules: a scan
    taken before a rule changed (a field's validation message is state)
    is compared as a scan taken now would be.
    """

    staged_states = PageFiles(Path(staged)).read(STATES)
    if not staged_states:
        raise FileNotFoundError(f"no states.json in {staged}")
    new = dict(staged_states[0])
    scan = _read_json(Path(staged) / new.get("scan", ""), None) if new.get("scan") else None
    if isinstance(scan, dict):
        new["state_id"] = state_id(scan, ignore_query_params=list((config or {}).get("ignore_query_params") or []),
                                   words=call_words(config))
    return new


def add_scan_state(out_dir, staged_folder, config, url=None, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    A scan-only page folder (a page scan, a tab scan) added to the crawl's
    page for its URL as one more state - the page keeps its states and
    transitions (a popup open in one state, closed in another). The new
    state has no transition into it (nothing says how it was reached):
    reached_by None, "added_by" the scan. A state the page has already
    (same state id) is not added. The page's results before are copied to
    its history. Returns {"entry", "added", "n", "state_id", "same_as"}.
    """

    out_dir, staged = Path(out_dir), Path(staged_folder)
    new = staged_state(staged, config)
    url = url or new.get("url")
    entries = known_pages(out_dir)
    known = find_page(out_dir, url, config, entries)
    if not known:
        raise ValueError(f"the crawl has no page for {url}: save the scan as a new page")
    folder = CrawlStore(out_dir).page_dir(known["folder"])
    n, same, report = add_state(folder, staged, new, history_dir, keep, reason or "a state added from a scan")
    if same is not None:
        return {"entry": known, "added": False, "n": None, "state_id": new.get("state_id"), "same_as": same}
    entry = _site_entry(url, folder, report, known, via="scan state")
    _merge_entries(out_dir, [entry])
    return {"entry": entry, "added": True, "n": n, "state_id": new.get("state_id"), "same_as": None}


def add_state(folder, staged, new, history_dir=None, keep=HISTORY_KEEP, reason=None, more=None):
    """
    The state `new` of a scan-only page folder `staged` (its scan and
    screenshot) added to the page `folder` as one more state, with no
    transition into it (reached_by None, "added_by" the scan; more: what
    else the state records). A state the page has already (same state id)
    is not added. The page's results before are copied to its history.
    Returns (n, the n of the same state or None, the page's report). The
    one way a scan becomes a state of a page: a scan added to its page
    (add_scan_state), a page that joins another (adopt_scan, page_names).
    """

    folder, staged = Path(folder), Path(staged)
    states = PageFiles(folder).read(STATES, []) or []
    same = next((s for s in states if s.get("state_id") and s.get("state_id") == new.get("state_id")), None)
    if same:
        return None, same.get("n"), PageFiles(folder).read(REPORT, {}) or {}
    copy_to_history(folder, history_dir, keep, reason=reason)
    n = max((int(s.get("n") or 0) for s in states), default=0) + 1
    page, staged_page = PageFiles(folder), PageFiles(staged)
    page.make_dir(SCANS, parents=False)
    shutil.copy2(staged_page.path(new["scan"]), page.path(scan_name(n)))
    shot = None
    if new.get("screenshot") and staged_page.exists(new["screenshot"]):
        page.make_dir(SCREENSHOTS, parents=False)
        shot = shot_name(n, Path(new["screenshot"]).suffix)
        shutil.copy2(staged_page.path(new["screenshot"]), page.path(shot))
    staged_report = PageFiles(staged).read(REPORT, {}) or {}
    states.append({**new, "n": n, "depth": 0, "reached_by": None, "left_page": False,
                   "scan": scan_name(n), "screenshot": shot, "path": [],
                   "added_by": {"source": staged_report.get("source") or "scan", "at": _now_iso(), "reason": reason},
                   **(more or {})})
    PageFiles(folder).write(STATES, json.dumps(states, indent=2, ensure_ascii=False))
    report = PageFiles(folder).read(REPORT, {}) or {}
    report["states"] = len(states)
    report.setdefault("added_states", []).append({"n": n, "state_id": new.get("state_id"),
                                                  "source": staged_report.get("source") or "scan", "at": _now_iso()})
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    return n, None, report


def _with_state_id(value, old, new):
    """value with every string equal to the state id `old` made `new` (transitions, paths)."""

    if isinstance(value, dict):
        return {k: _with_state_id(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_with_state_id(v, old, new) for v in value]
    return new if value == old else value


def replace_scan_state(out_dir, staged_folder, config, n, url=None, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    One state of the crawl's page for a URL replaced by a scan-only page
    folder (a page scan, a tab scan): the state keeps its number, depth,
    how it was reached and its transitions (they name the state by its
    new state id); the page's other states stay as they are. A scan of
    another state the page has (same state id) replaces nothing. The
    page's results before are copied to its history. Returns {"entry",
    "replaced", "n", "state_id", "same_as"}.
    """

    out_dir, staged = Path(out_dir), Path(staged_folder)
    new = staged_state(staged, config)
    url = url or new.get("url")
    entries = known_pages(out_dir)
    known = find_page(out_dir, url, config, entries)
    if not known:
        raise ValueError(f"the crawl has no page for {url}: save the scan as a new page")
    folder = CrawlStore(out_dir).page_dir(known["folder"])
    states = PageFiles(folder).read(STATES, []) or []
    old = next((s for s in states if int(s.get("n") or 0) == int(n)), None)
    if old is None:
        raise ValueError(f"the page has no state {n} (states {', '.join(str(s.get('n')) for s in states)})")
    same = next((s for s in states if s.get("state_id") == new.get("state_id") and s is not old), None)
    if same:
        return {"entry": known, "replaced": False, "n": n, "state_id": new.get("state_id"), "same_as": same.get("n")}

    copy_to_history(folder, history_dir, keep, reason=reason or f"state {n} replaced by a scan")
    page, staged_page = PageFiles(folder), PageFiles(staged)
    scan = old.get("scan") or scan_name(n)
    page.path(scan).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(staged_page.path(new["scan"]), page.path(scan))
    shot = old.get("screenshot")
    if new.get("screenshot") and staged_page.exists(new["screenshot"]):
        suffix = Path(new["screenshot"]).suffix
        if shot and Path(shot).suffix != suffix:          # a PNG state replaced by a JPEG scan
            page.path(shot).unlink(missing_ok=True)
            shot = None
        shot = shot or shot_name(n, suffix)
        page.path(shot).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(staged_page.path(new["screenshot"]), page.path(shot))
    elif shot and page.exists(shot):
        page.path(shot).unlink()            # the old state's picture would show what is no longer there
        shot = None
    staged_report = PageFiles(staged).read(REPORT, {}) or {}
    stamp = {"source": staged_report.get("source") or "scan", "at": _now_iso(), "reason": reason}
    old_id, new_id = old.get("state_id"), new.get("state_id")
    states = [s if s is not old else
              {**old, "state_id": new_id, "url": new.get("url") or old.get("url"),
               "title": new.get("title") or old.get("title"), "scan": scan, "screenshot": shot, "replaced_by": stamp}
              for s in states]
    if old_id and new_id and old_id != new_id:
        states = [{**s, "path": _with_state_id(s.get("path"), old_id, new_id)} for s in states]
        transitions = PageFiles(folder).read(TRANSITIONS)
        if transitions is not None:
            PageFiles(folder).write(TRANSITIONS, 
                         json.dumps(_with_state_id(transitions, old_id, new_id), indent=2, ensure_ascii=False))
    PageFiles(folder).write(STATES, json.dumps(states, indent=2, ensure_ascii=False))
    report = PageFiles(folder).read(REPORT, {}) or {}
    if int(n) == 1:                         # the page's signature is its first state's, of the config's parts
        set_signature(report, PageFiles(folder).read(scan, {}) or {}, signature_parts(config), call_words(config))
    report.setdefault("replaced_states", []).append({"n": int(n), "state_id": new_id, "was": old_id, **stamp})
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    clean_page_scans(folder)
    entry = _site_entry(url, folder, report, known, via="scan state")
    _merge_entries(out_dir, [entry])
    return {"entry": entry, "replaced": True, "n": int(n), "state_id": new_id, "same_as": None}


def _renamed(rel, old, new):
    """A state's file (scans/3.scan.json, screenshots/3.jpg) named for its new number."""

    path = Path(rel)
    prefix = f"{old}."
    return (path.parent / (f"{new}." + path.name[len(prefix):])).as_posix() if path.name.startswith(prefix) else rel


def remove_states(out_dir, folder_name, ns, config=None, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    States of a crawl's page removed by hand (one recorded by mistake: a
    sign-in screen a crawl with no session was sent to). Their scans and
    screenshots go, and so do the transitions tried in them; a transition
    that led to one keeps its action with no state reached (to_state None,
    "to_removed"). The states left are numbered again from 1 in their order,
    their files renamed with them. A page keeps one state at least. The
    page's results before are copied to its history. Returns {"entry",
    "removed", "renumbered": {old: new}, "states"}.
    """

    out_dir = Path(out_dir)
    folder = CrawlStore(out_dir).page_dir(folder_name)
    states = PageFiles(folder).read(STATES)
    if not isinstance(states, list):
        raise FileNotFoundError(f"no states.json in {folder}")
    drop = {int(n) for n in ns}
    missing = sorted(drop - {int(s.get("n") or 0) for s in states})
    if missing:
        raise ValueError(f"the page has no state {', '.join(map(str, missing))} "
                         f"(states {', '.join(str(s.get('n')) for s in states)})")
    kept = [s for s in states if int(s.get("n") or 0) not in drop]
    if not kept:
        raise ValueError("a page keeps one state at least: discard the page instead")
    entries = known_pages(out_dir)
    known = next((e for e in entries if e.get("folder") == folder_name), None)
    previous = PageFiles(folder).read(REPORT, {}) or {}
    copy_to_history(folder, history_dir, keep, reason=reason or f"states {', '.join(map(str, sorted(drop)))} removed")

    for n in drop:
        for f in PageFiles(folder).state_files(n):
            f.unlink()
    gone = {s.get("state_id") for s in states if int(s.get("n") or 0) in drop} - {None}
    transitions = PageFiles(folder).read(TRANSITIONS)
    if isinstance(transitions, list):
        transitions = [t if t.get("to_state") not in gone else {**t, "to_state": None, "to_removed": t["to_state"]}
                       for t in transitions if t.get("from_state") not in gone]
        PageFiles(folder).write(TRANSITIONS, json.dumps(transitions, indent=2, ensure_ascii=False))
    left_ids = {t.get("id") for t in transitions} if isinstance(transitions, list) else None

    # Numbered again from 1: the files move through a temporary folder (3 -> 2 while 2 is still there).
    renumbered, moves = {}, []
    for i, s in enumerate(kept, 1):
        old = int(s.get("n") or 0)
        if old != i:
            renumbered[old] = i
            for f in PageFiles(folder).state_files(old):
                moves.append((f, file_renumbered(f, old, i)))
    temp = PageFiles(folder).path(".renumber")
    temp.mkdir(exist_ok=True)
    for k, (src, _) in enumerate(moves):
        shutil.move(str(src), str(temp / f"{k}"))
    for k, (_, dst) in enumerate(moves):
        shutil.move(str(temp / f"{k}"), str(dst))
    temp.rmdir()
    states = []
    for i, s in enumerate(kept, 1):
        old = int(s.get("n") or 0)
        s = {**s, "n": i}
        for key in ("scan", "screenshot"):
            if s.get(key):
                s[key] = _renamed(s[key], old, i)
        if left_ids is not None and s.get("reached_by") is not None and s["reached_by"] not in left_ids:
            s["reached_by"] = None        # tried in a state removed
        states.append(s)
    PageFiles(folder).write(STATES, json.dumps(states, indent=2, ensure_ascii=False))
    report = dict(previous)
    report["states"] = len(states)
    if isinstance(transitions, list):
        report["transitions"] = len(transitions)
    report.setdefault("removed_states", []).append({"n": sorted(drop), "state_ids": sorted(gone), "at": _now_iso(),
                                                    "reason": reason})
    first_changed = 1 in drop
    if first_changed:                       # the page's signature is its first state's, of the config's parts
        set_signature(report, (PageFiles(folder).read(states[0]["scan"], {}) or {}) if states[0].get("scan") else {},
                      signature_parts(config), call_words(config))
    PageFiles(folder).write(REPORT, json.dumps(report, indent=2, ensure_ascii=False))
    if first_changed:
        report["page_type"] = settle_page_type(out_dir, folder, previous, config or {}, entries)
    else:
        clean_page_scans(folder)
    entry = _site_entry((known or {}).get("url") or report.get("entry_url"), folder, report, known, via="states removed")
    _merge_entries(out_dir, [entry])
    return {"entry": entry, "removed": sorted(drop), "renumbered": renumbered, "states": len(states)}


def remove_page(out_dir, folder_name, history_dir=None, keep=HISTORY_KEEP, reason=None):
    """
    A page of a crawl removed by hand (one recorded by mistake: a sign-in
    page of another product): its results move to its history
    (archive_page), its folder goes, site.json, the coverage and the page
    summary (other pages' links to it too) lose it. A later site crawl can
    find it again. Returns {"removed", "url", "states", "history"}.
    """

    out_dir = Path(out_dir)
    folder = CrawlStore(out_dir).page_dir(folder_name)
    if not folder.is_dir() or folder.resolve().parent != out_dir.resolve():
        raise FileNotFoundError(f"no page folder {folder_name} in {out_dir}")
    report = PageFiles(folder).read(REPORT, {}) or {}
    flush_summaries(out_dir)      # a save of this page waiting (ARC-19) is written before it goes
    known = next((e for e in known_pages(out_dir) if e.get("folder") == folder_name), None)
    version = archive_page(folder, history_dir, keep, reason=reason or "page removed")
    shutil.rmtree(folder, ignore_errors=True)
    store = CrawlStore(out_dir)
    if store.exists(SITE):
        with store.locked(SITE):
            site = [e for e in site_list(out_dir) if e.get("folder") != folder_name]   # cut off: from the folders
            store.write_json(SITE, site)
    write_coverage(out_dir, known_pages(out_dir))
    if store.exists(PAGE_SUMMARY):
        with store.locked(PAGE_SUMMARY):
            pages = store.read_json(PAGE_SUMMARY, {}) or {}
            pages.pop(folder_name, None)
            for page in pages.values():
                if isinstance(page, dict) and folder_name in (page.get("links_to") or []):
                    page["links_to"] = [f for f in page["links_to"] if f != folder_name]
            store.write_json(PAGE_SUMMARY, pages, indent=None)
    return {"removed": folder_name, "url": (known or {}).get("url") or report.get("entry_url"),
            "states": report.get("states"), "history": str(version) if version else None}
