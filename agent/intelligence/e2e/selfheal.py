"""
The standalone selfheal in a Scenario Builder run's framework steps (NEW-74).

A scenario run started with the Self-healing tick ticked heals the steps that run a framework's tests (a Robot
suite, a Playwright spec) as a Run job does, with the same pieces: the platform tells this process what to use
(qeip/e2e_bridge.py puts it in QE_E2E_SELFHEAL, from commands.selfheal / selfheal_env / selfheal_state) and each
step loads selfheal the way its framework's own map says: the family's "selfheal_map" (e2e/framework_maps) names the
framework map whose runtime.selfheal is the ONE declaration every loader reads (agent/src/selfheal_loading.py):

    "listener"  a Robot run: selfheal's listener (as the build's run stage loads it)
    "require" / "reporter"  a Node run: selfheal's adapter (qeip/frameworks.playwright_selfheal, as a Run job's)

A family without one, or whose map names no adapter, runs without selfheal and says "off - this framework has no
self-healing adapter" in the run's console and (when every framework used lacks it) on the run's page.

A step of no framework (API, database, wait, checkpoint) never comes here, and a dry run opens no page. A step
whose Python cannot import selfheal runs without it, said in the run's console. Records go to one folder per step
under the run's own selfheal folder (data/selfheal_runs/<time>/<step>) next to a note of the memory folder that
step uses (decisions are made against the same one); selfheal's memory is the platform's per project and framework
(DEC-35), never the tester's framework folder.

Usage (an adapter's run_step):
    from e2e import selfheal
    command, env = selfheal.apply(runner, plan, step_dir, command, env)
"""
import json
import os
from pathlib import Path

ENV = "QE_E2E_SELFHEAL"       # JSON: {"folder", "python", "output", "env", "states": {framework: memory folder}}
STATE_NOTE = "valiqe-state.json"       # in each step's records folder: {"framework", "state"}


def asked():
    """What the platform asked for this run (see ENV), or None: a run without the tick."""
    try:
        value = json.loads(os.environ.get(ENV) or "null")
    except ValueError:
        return None
    return value if isinstance(value, dict) and value.get("folder") and value.get("output") else None


def records_folder(output, step_dir):
    """The folder of this step's records inside the run's selfheal folder: the step's own name, with its data row's
    folder before it where another row's step already has it."""
    step_dir = Path(step_dir)
    name = step_dir.name
    if (Path(output) / name).exists():
        name = f"{step_dir.parent.name} {name}"
    return Path(output) / name


def spec_of(family):
    """The family's selfheal declaration (selfheal_loading.spec_of of its "selfheal_map"), {} for none."""
    from qeip.frameworks import selfheal_loading
    return selfheal_loading().spec_of(family.get("selfheal_map") or "")


def lacking(families):
    """The plain reason when none of these framework families can load selfheal (the run's page says it), else None."""
    from qeip.frameworks import selfheal_loading
    return None if any(spec_of(f) for f in families) else selfheal_loading().NO_ADAPTER


def apply(runner, plan, step_dir, command, env):
    """(command, env) of a framework step, with selfheal loaded when the run asked for it and the step can take it."""
    heal = asked()
    if not heal or runner.dryrun:
        return command, env
    fw = plan.framework
    from qeip.frameworks import playwright_selfheal, selfheal_loading
    loading = selfheal_loading()
    spec = spec_of(fw.family)
    if not spec:
        runner.say(f"    selfheal: off - {loading.NO_ADAPTER}")
        return command, env
    folder = heal["folder"]
    here = records_folder(heal["output"], step_dir)
    state = (heal.get("states") or {}).get(fw.name)
    env = {**env, **{k: v for k, v in (heal.get("env") or {}).items() if k != "PYTHONPATH"},
           **({"SELFHEAL_STATE_DIR": state} if state else {})}
    if spec.get("listener"):
        why = loading.unusable(fw.python, folder)
        if why:
            runner.say(f"    selfheal: off - {why}")
            return command, env
        command = command[:-1] + loading.listener_options(spec, folder, here) + command[-1:]   # the suite is last
    else:
        command, env, done = playwright_selfheal(command, env, {"mode": "live", "results": str(here)},
                                                 {"folder": folder, "python": heal["python"]}, here,
                                                 heal.get("env") or {}, state, fw.family["selfheal_map"])
        if not (done.get("selfheal") or {}).get("output"):
            runner.say(f"    selfheal: off - {(done.get('selfheal') or {}).get('off') or loading.NO_ADAPTER}")
            return command, env
        env["SELFHEAL_OUTPUT"] = str(here)                          # the run's own folder for this step's records
    here.mkdir(parents=True, exist_ok=True)
    (here / STATE_NOTE).write_text(json.dumps({"framework": fw.name, "state": state}) + "\n", encoding="utf-8")
    runner.say(f"    selfheal: on (its records: {here})")
    return command, env
