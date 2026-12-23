"""
The folders a pipeline run reads and writes.

A project with a workspace of its own (the platform's projects.py) keeps its
test cases, page scans, crawl configs, interim files and results in that
folder: the platform passes it to every job it starts as QE_WORKSPACE. Without
it (a project sharing the agent's folders, or a stage run by hand), the folders
are agent/ itself, as before.

    <workspace>/input/test_cases   input/pages   input/Recording
    <workspace>/crawl_configs      generated     output

With the installation home in use (state_home.py: QEIP_HOME, or the operating system's default), "agent/" above is
<home>/workspace and the crawl configs are <home>/crawl_configs; the code folder is only read.

The shared crawl defaults (defaults.json) and the new-application templates
stay in agent/crawl_configs for every workspace.
"""

import os
from pathlib import Path

import state_home

AGENT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_ENV = "QE_WORKSPACE"


def workspace_dir(caller=None):
    """The run's workspace folder: QE_WORKSPACE when set, else agent/ - the one holding caller (a module's
    __file__: its own copy of the pipeline, whichever copy of this module was imported first)."""

    chosen = os.environ.get(WORKSPACE_ENV, "").strip()
    if chosen:
        return Path(chosen).resolve()
    # DEC-41: with the installation home in use, input/, output/, generated/ and learning/ live in <home>/workspace
    return state_home.workspace_folder(Path(caller).resolve().parents[1] if caller else AGENT_DIR)


def input_dir(kind, caller=None):
    """input/<kind> of the run's workspace (test_cases, pages, Recording), found when called: a home or QE_WORKSPACE
    set after the module was imported counts."""
    return workspace_dir(caller) / "input" / kind


def generated_dir(caller=None):
    """The workspace's interim files folder, found when called."""
    return workspace_dir(caller) / "generated"


# The interim files the stages hand to each other, in generated/ (one place for their names).
INTERIM_FILES = {"test_case": "test_case.json", "capability_plan": "capability_plan.json",
                 "step_plan": "step_plan.json", "suite": "generated_test.robot"}


def interim_file(kind, caller=None):
    """The interim file of a kind (INTERIM_FILES), found when called."""
    return generated_dir(caller) / INTERIM_FILES[kind]


def output_dir(caller=None):
    """The workspace's output folder (crawl output, sessions, final files), found when called."""
    return workspace_dir(caller) / "output"


def crawl_configs_dir(caller=None):
    """The applications' crawl configs: the project's own workspace's (QE_WORKSPACE), else the installation's shared
    folder (the home's copy when a home is in use, else agent/crawl_configs)."""
    chosen = os.environ.get(WORKSPACE_ENV, "").strip()
    if chosen:
        return Path(chosen).resolve() / "crawl_configs"
    return state_home.crawl_configs((Path(caller).resolve().parents[1] if caller else AGENT_DIR) / "crawl_configs")
