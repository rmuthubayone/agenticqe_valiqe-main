"""
Generate and publish: the generate and publish stages and the framework's language.

Part of the build (ARC-12): orchestrator.py is the entry point. It imports this module, then sets the names in
_ENTRY_NAMES - its settings and folders, and the functions defined in it or in a part imported after this one
- before any function here is called. Every name here is a name of orchestrator too.
"""

from pathlib import Path

import action_map
import framework_publisher
import run_repair
from build_common import StageError, agent, load, log_lines, reset_log, run_command
from stages_identify import pipeline_test_case
from qe_common import framework_dir
from run_stage import build_target, framework_chosen

# Set by orchestrator.py (wire_parts) from its own names.
_ENTRY_NAMES = ()


def stage_generate(context):
    paths = context["paths"]
    reset_log(context, "generate")
    # Steps an earlier run found optional (run_repair.py), while their text is the same.
    optional = run_repair.apply_optional(context["out"])
    if optional:
        print(f"  [generate] {optional} step(s) run only when shown (an earlier run's repair)")
    # The tasks' names (keyword_groups.py): the local model's, checked;
    # without the model, by code - the stage does not fail for it.
    run_command(
        context, "generate",
        agent("keyword_groups.py") + [
            "--step-plan", paths["step_plan"],
            "--capability-plan", paths["plan"],
        ],
        quiet=True, label="keyword_groups.py",
    )
    context["report"]["stages"]["generate"]["warnings"] = log_lines(
        context["logs"] / "generate.log", r"WARNING"
    )
    # The test model, in no framework's language (model_builder.py): every framework's files are written from it.
    run_command(
        context, "generate",
        agent("model_builder.py") + [
            "--test-case", pipeline_test_case(context),
            "--capability-plan", paths["plan"],
            "--step-plan", paths["step_plan"],
            "--elements", paths["merged"],
            "--output", paths["suite"],
        ],
    )
    # A framework whose map names a suite writer (Robot's own suite) gets it from the model; the others (Playwright)
    # get their files from the model at publish (the publish engine) - nothing written in another language first.
    for writer in suite_writers(build_targets(context["args"])):
        run_command(
            context, "generate",
            agent(writer) + ["--model", Path(paths["suite"]).with_suffix(".parts.json"), "--output", paths["suite"]],
        )
    check_templates(context)


def build_targets(args):
    """The frameworks the build writes its test in: --framework-targets (the chosen framework; none chosen: ValueError,
    run_stage.framework_chosen refuses such a build first)."""

    targets = [t.strip() for t in str(getattr(args, "framework_targets", "") or "").split(",") if t.strip()]
    if not targets:
        raise ValueError(framework_publisher.NO_FRAMEWORK)
    return targets


def suite_writers(targets):
    """The suite writers the targets' framework maps name ("suite_writer"), once each; a target with no map (a
    script target) or none named: none."""

    writers = []
    for target in targets:
        try:
            writer = action_map.load(target).get("suite_writer")
        except ValueError:
            continue
        if writer and writer not in writers:
            writers.append(writer)
    return writers


def check_templates(context):
    """
    A test routed through a crawl: each generated locator against every
    crawled page of its page type (template_check.py) - run_report.json
    "template_check", a warning for a locator not unique on all of them.
    """

    args, report = context["args"], context["report"]
    parts = Path(context["paths"]["suite"]).with_suffix(".parts.json")
    if not report.get("crawl_route") or not args.scans_dir or not parts.exists():
        return
    from template_check import check_locators

    suite = load(parts)
    results, warnings = check_locators(suite.get("locators", []), Path(args.scans_dir), data=suite.get("data"))
    report["template_check"] = results
    report["stages"].setdefault("generate", {}).setdefault("warnings", []).extend(warnings)
    for warning in warnings:
        print(f"  [generate] WARNING {warning}")


OLD_ROUTE_STATE = ".published.json"     # the manifest of the retired Robot-only publisher, in its output folder
OLD_ROUTE_NOTED = "old_route_noted.txt"  # <framework>/.agent/: the build report said once that its files stay


def apps_folder(args):
    """The folder of the framework's applications this build publishes into (--apps-dir, else the framework's Apps)."""

    return Path(args.apps_dir) if getattr(args, "apps_dir", None) else framework_dir() / "Apps"


def published_root(args):
    """The folder the publisher writes this build's application into (publish_framework's root)."""

    return apps_folder(args) / (getattr(args, "framework", "") or "")


def old_route_note(args):
    """
    The line for the build report when an earlier VALIQE (the retired Robot-only publisher) published into the
    output folder: its files stay where they are, never deleted, and this build does not write there. Said by the
    first build of a framework's application only (a note file in the framework's .agent folder); None otherwise.
    """

    output = Path(getattr(args, "output_dir", None) or "")
    found = [folder for folder in (output, output / ".agent") if (folder / OLD_ROUTE_STATE).is_file()] if output.name else []
    if not found:
        return None
    apps = apps_folder(args)
    noted = apps.resolve().parent / ".agent" / OLD_ROUTE_NOTED
    if noted.exists():
        return None
    text = (f"Files an earlier version published with the older Robot-only route were left in place in {output} "
            "(none is deleted or written again): this build publishes through the shared publish engine into the "
            f"framework's Apps/{args.framework}/ only.")
    try:
        noted.parent.mkdir(parents=True, exist_ok=True)
        noted.write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass                    # the note is said again by the next build
    return text


def stage_publish(context):
    """
    Publishes the build's test through the shared publish engine (framework_publisher.py) into the chosen framework's
    application (Apps/<app>/): its test and data, and its own methods, flows and locators in the shared page and
    locator files - every other test's files stay as they are (NEW-279).
    """

    reset_log(context, "publish")
    args = context["args"]
    problem = framework_chosen(args)
    if problem:
        raise StageError(problem)
    run_command(
        context, "publish",
        agent("framework_publisher.py") + [
            "--app", args.framework, "--generated", context["out"].parent, "--suite", args.suite,
            # The build's test: only its own files and methods are written (the others' models give the names).
            "--test", context["out"].name,
        ] + (["--discard-edits"] if getattr(args, "discard_edits", False) else [])
        # The testers' data files are written again only when asked by name (BUG-104), never by discard edits.
        + (["--reset-data"] if getattr(args, "reset_data", False) else [])
        + (["--apps", args.apps_dir] if getattr(args, "apps_dir", None) else [])
        + ["--targets", args.framework_targets],
        label="framework_publisher.py",
    )
    warnings = log_lines(context["logs"] / "publish.log", r"WARNING")
    note = old_route_note(args)
    if note:
        warnings.append(note)
        print(f"  [publish] {note}")
    context["report"]["stages"]["publish"]["warnings"] = warnings
    # NEW-279: what this publish wrote (its own files and methods; another test's calls brought to a new form - the
    # warnings say which, and the tests that may need a look).
    context["report"]["stages"]["publish"]["written"] = written_files(context["logs"] / "publish.log",
                                                                      published_root(args))


def written_files(log_file, root):
    """The files a publish wrote, as the publisher lists them under its heading, relative to the application's
    folder (root); a line that is not a file there is not one."""

    try:
        lines = Path(log_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    root, out = Path(root).resolve(), []
    for line in lines:
        if not line.startswith("  ") or not line.strip():
            continue
        try:
            out.append(Path(line.strip()).resolve().relative_to(root).as_posix())
        except (ValueError, OSError):
            continue
    return out


def framework_language(args):
    """The language the build writes its test in, for a person."""

    return action_map.load(build_target(args)).get("title") or ""
