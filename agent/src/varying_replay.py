r"""
Replaying past builds for NEW-247: how many of each build's locators hold a value that varies between recordings of
its page (a record's number, a person's name, a day), before and after the rule that whatever differs between two
recordings of one page is data (dated_values: the one rule; build_scans.other_recordings: the other recordings).

Read only: a build folder's own files (step_plan.json, merged_elements.json, page_types.json, route.json,
run_report.json, captures/) and its crawl's scans are read, nothing is written anywhere, no model is asked and
nothing runs against an application.

Per build, for each step with an element (a step found from its data, by a template of its value, aside), its locators (the primary and the fallbacks, as model_builder ranks them)
are made three ways:
    published   as the build made them then (the step plan's element as it is: dates only)
    round 81    with the record values the build could learn then (its own scans compared, the values the step
                reads, types or was given: valueless_steps without other recordings)
    NEW-247     with the other recordings of its pages compared too (dated_values.compared)
("learned": the pool's controls with a record value learned from its own scans / with the other recordings too),
and each is counted when it holds a varying value: one the NEW-247 comparison learned for the step's control, a
value the step reads, types or was given, or a date (dated_values.holds_value with them).

    python agent\src\varying_replay.py <build folder or folder of build folders> ...
"""

import argparse
import copy
import sys
from pathlib import Path

import build_scans
import dated_values
from build_common import load

STEP_PLAN, MERGED, PAGE_TYPES, ROUTE, REPORT, CAPTURES = (
    "step_plan.json", "merged_elements.json", "page_types.json", "route.json", "run_report.json", "captures")
WAYS = ("published", "round 81", "NEW-247")


def _json(path, default=None):
    try:
        return load(path)
    except (OSError, ValueError):
        return default


def build_folders(paths):
    """The build folders among the paths: a folder holding a step plan and a pool, or the folders below one."""

    found = []
    for path in map(Path, paths):
        if (path / STEP_PLAN).exists() and (path / MERGED).exists():
            found.append(path)
        elif path.is_dir():
            found += sorted(p for p in path.iterdir() if (p / STEP_PLAN).exists() and (p / MERGED).exists())
    return found


def _locators(element):
    import model_builder
    primary = model_builder.get_dom_selector(element)
    return primary, ([primary] if primary else []) + list(model_builder.fallback_selectors([element], primary))


def measure(folder):
    """{"build", "steps", "recordings", "learned", way: {"primary", "locators"}} of one build folder (see the
    docstring)."""

    import model_builder
    folder = Path(folder)
    plan, merged = _json(folder / STEP_PLAN, {}), _json(folder / MERGED, {})
    report, route = _json(folder / REPORT, {}), _json(folder / ROUTE, {})
    types = _json(folder / PAGE_TYPES, {})
    metadata = dict(merged.get("metadata") or {})
    metadata.pop(dated_values.VARYING, None)            # as the build had it then
    then = {**merged, "metadata": metadata}
    others = build_scans.other_recordings(metadata.get("sources"), report.get("scans") or route.get("scans") or [],
                                          route.get("library"), types if isinstance(types, dict) else {},
                                          folder / CAPTURES)
    entry = dated_values.compared(then, *others)
    now = {**merged, "metadata": {**metadata, dated_values.VARYING: entry}}
    # A step whose element is found from its data (model_builder.templated) is located by a template of its value:
    # its recorded locators are not the ones built, it is not counted.
    steps = [s for s in plan.get("steps") or [] if isinstance(s.get("element"), dict) and not model_builder.templated(s)]
    result = {"build": folder.name, "steps": len(steps), "recordings": entry["recordings"],
              "learned": [len(dated_values.learned_values(then)[0]), len(entry["values"])],
              **{way: {"primary": 0, "locators": 0} for way in WAYS}}
    rebuilt = {"published": copy.deepcopy(steps)}
    rebuilt["round 81"] = dated_values.valueless_steps(copy.deepcopy(steps), then, model_builder.READ_ACTIONS,
                                                       model_builder.templated)[0]
    rebuilt["NEW-247"] = dated_values.valueless_steps(copy.deepcopy(steps), now, model_builder.READ_ACTIONS,
                                                      model_builder.templated)[0]
    for at, step in enumerate(steps):
        values = list(entry["values"].get(step["element"].get("key")) or []) + dated_values.step_values(
            step, model_builder.READ_ACTIONS)
        for way in WAYS:
            primary, locators = _locators(rebuilt[way][at]["element"])
            result[way]["primary"] += bool(primary) and dated_values.holds_value(primary, values)
            result[way]["locators"] += sum(1 for s in locators if dated_values.holds_value(s, values))
    return result


def lines(results):
    out = [f"{'build':<44} {'steps':>5} {'recs':>5} {'learned':>9}  " + "  ".join(f"{way + ' (primary/all)':>24}" for way in WAYS)]
    totals = {way: [0, 0] for way in WAYS}
    for r in results:
        learned = f"{r['learned'][0]} / {r['learned'][1]}"
        out.append(f"{r['build'][:44]:<44} {r['steps']:>5} {r['recordings']:>5} {learned:>9}  " + "  ".join(
            f"{str(r[way]['primary']) + ' / ' + str(r[way]['locators']):>24}" for way in WAYS))
        for way in WAYS:
            totals[way][0] += r[way]["primary"]
            totals[way][1] += r[way]["locators"]
    learned = f"{sum(r['learned'][0] for r in results)} / {sum(r['learned'][1] for r in results)}"
    out.append(f"{'total':<44} {sum(r['steps'] for r in results):>5} {'':>5} {learned:>9}  " + "  ".join(
        f"{str(totals[way][0]) + ' / ' + str(totals[way][1]):>24}" for way in WAYS))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("folders", nargs="+", help="build folders, or folders of build folders (read only)")
    args = parser.parse_args(argv)
    folders = build_folders(args.folders)
    if not folders:
        print("no build folder (a step_plan.json with a merged_elements.json) found")
        return 2
    print("\n".join(lines([measure(folder) for folder in folders])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
