# One Scenario Builder for both editions (ARC-26, ARC-08)

Technical note. The owner's decision (23 Nov): one Scenario Builder, the same one inside VALIQE and as a separate
instance. Stages 1, 2 and 3 are built here (stage 3: one scenario model, the Single-framework scripts are
Scenario Builder scenarios).

## What is shared

One installation, one server code, one set of services. Both editions are the VALIQE platform
(`qeip/platform.py`) behind the same router and web server (`qeip/web.py`):

| Service | The one implementation | Used by the builder through |
|---|---|---|
| Sign-in, users, sessions | `qeip/auth.py`, `qeip/access_api.py` | `/api/login`, `/api/session`, `/api/users` |
| Roles, permissions | `qeip/roles.py`, `qeip/permissions.py`, `qeip/projects.py` | the platform's guard: one rule table for both editions |
| Audit | `qeip/store.py` (`audit` table, chained) | every builder write is audited by the bridge, `/api/audit` |
| Notifications | `qeip/notifications.py` (notify package) | finish hook of job kind `e2e`, `/api/notifications` |
| Run queue | `qeip/jobs.py` (`JobRunner`, lane `scenario`) | `POST /api/e2e/scenarios/{name}/run`, `/api/e2e/jobs/{id}` |
| Web server | `qeip/web.py` (with mounts for `/shared/`) | both pages |

The scenario screens (`ui/js/views/e2e.js`), the builder's API (`e2e/server.py` register, under `/api/e2e`), the
scenario folder's administration (`e2e/folder_admin.py`: its `frameworks.json` and `config.json`), the dashboard
(`e2e/metrics.py`) and the run engine (`python -m e2e run`) are the builder's own code, used by both editions
through the bridge (`qeip/e2e_bridge.py`).

## What was removed

- `e2e/access.py` (the standalone's own sign-in wiring, its own store `access.sqlite`, its own audit and its own
  route guard). Its scenario-folder screens moved to `e2e/folder_admin.py`, served by the bridge.
- `e2e/notifications.py` (the standalone's own notification setup). `scenario_steps` moved to `qeip/notifications.py`.
- The standalone's own job system: `Studio.run`, `Studio.job`, `Studio.stop`, its run threads, the one-run lock file
  and the process watching in `e2e/jobstate.py`. `e2e/jobstate.py` keeps only the record a finished run leaves in
  its folder (`job.json`, written by the bridge's finish hook when the runner wrote no `run.json`), which the runs
  list and the dashboard read.
- `e2e/web.py` (a second copy of the web server). The builder raises `qeip.web.ApiError`.
- The bridge's one lock around every call (ARC-08): the scenario folder of a request is held per request
  (`e2e.config.within_project`, a context variable), so calls of different people and projects go on side by side;
  runs wait in the shared queue's `scenario` lane.

## How the edition setting works

`config/editions.json` (data) names each edition: the API routes it serves, the screens it shows, its page and
its default port. Code reads it in `qeip/editions.py`.

- `valiqe` (default): every route; the VALIQE page (`ui/`), the builder inside its menus.
- `scenario_builder`: only the routes the six screens use (sign-in, users, roles, notifications, audit, `/api/e2e`,
  `/api/edition`); every other route is not registered (404). The scheduler and the background catalog reading do
  not start. The page is `e2e/page` with the shared screens under `/shared/`; its menu is the edition's six
  screens (dashboard, scenarios, scenario runs, duplicate scenario checker, same fields, administration).

Start options:

- `run_platform.py --edition scenario_builder [--data DIR] [--port N]` starts the same installation as the
  Scenario Builder edition.
- `python -m e2e serve [--port 8780]` (and `Build Scenarios.cmd`) keeps working as today: it starts the platform in
  the Scenario Builder edition for the scenario folder it is started in (setting `scenario.project`), with the
  folder's `.access` as its data folder, on port 8780.

`GET /api/edition` tells a page which edition it is on and which screens to show.

## How users are carried over

`qeip/editions.py import_standalone(folder, platform)` reads the old standalone's `.access` folder (`users.json`,
`roles.json`, `projects.json`, `notifications.json`, `access.sqlite`, and `SIGN_IN` in the folder's `config.json`)
into the platform's data folder:

- users: added when the name is not there yet (password hash, administrator flag, project roles kept); a name
  already there is left as it is (never overwritten);
- custom roles: added when the id is not there yet;
- memberships of the folder's project: added to the platform's Default project when the person has none there;
- audit entries: copied with their time, actor, action, target, before and after, each marked
  `imported_from`; an entry already imported (same time, actor, action and target) is not copied again;
- notification channels: added to the default channels when a channel with that name is not there;
- sign-in rules: `SIGN_IN.*` becomes `auth.*` where the platform has no value of its own.

Nothing in `.access` is changed or deleted, so the import can run again at any time: it adds only what is
missing. The Scenario Builder edition runs it at every start; `run_platform.py --import-builder FOLDER` runs it
for a full VALIQE installation.

## Checks (tests/test_one_builder.py)

- the same scenario gives the same result started from either edition;
- a person's rights are the same in both (one rule table, the same refusals);
- one audit trail holds both editions' actions;
- the Scenario Builder edition starts with the other modules off and shows exactly the six screens;
- standalone users still sign in after the import, and a second import adds nothing;
- no service exists twice: the `e2e` package imports no sign-in, audit, notification or queue code of its own.

## Stage 3: one scenario model (ARC-26, SEC-47)

**Removed 29 Nov 2026 (owner):** the Single-framework scripts screen is gone from the portal: no menu item, no
`#/asb/onefw` route, no `?one_framework=1` filter, no keyword picker in the editor. Carried-over scripts are
scenarios on Scenarios; an old script run opens under `#/asb/scenario/job/<id>`. The text below is history.

The Single-framework scripts screen has no scenario model of its own any more. A single-framework script is a
Scenario Builder scenario whose steps all use one framework: it lives in the project's scenario folder
(`Scenarios/<name>.json`), and is edited, given test data, checked and run as every scenario (the run queue's
`scenario` lane, job kind `e2e`).

- The screen (`#/asb/onefw`, name unchanged) is the Scenarios list and editor of `ui/js/views/e2e.js` filtered:
  `GET /api/e2e/scenarios?one_framework=1` lists the scenarios of the request's project's folder whose steps use
  exactly one framework (a scenario with no steps yet, or with steps of two frameworks, is on Scenarios only).
  Opened from this screen, the editor's list offers the framework's keywords as well as its tests, and refuses a
  step of a second framework (that makes it a scenario across frameworks).
- Project separation stays as SEC-43 / SEC-47 made it: each project has its own scenario folder, so another
  project's scripts are never listed or opened.
- Keyword usage (`Include scenarios`) reads the keyword steps of the project's scenarios (bridge `keyword_steps`),
  matched by keyword name in the platform's framework.

### Carrying the old scripts over

`qeip/scripts_carry_over.py carry_over(platform)` runs at every start (`qeip/editions.start`). The old scripts
(`data/scenarios/<id>.json`) go into the scenario folder of each project they belong to (the project they were
made in; an older one: the projects whose frameworks hold its framework; one naming no framework: Default only):

- the framework: the folder's `frameworks.json` entry with the script's framework folder;
- the keyword steps, one under the other: one keyword step (one test, one login, as the script ran); a fixed value
  is the argument; an argument with none reads the column named after it (`{{Name}}`); a step in words takes the
  keywords built for it, and one not built yet is kept as a step turned off holding its words;
- the data row: the scenario's data (Environment and Identifier: each step's); a secret-looking column's value is
  not written into the folder, its argument reads the secret (`{{secret:Name}}`) and the record names it;
- the name stays; when the folder has a scenario of that name, the import is "<name> (single-framework script)"
  (no numbers); when both are taken the script waits.

Nothing is lost or overwritten: the old files are kept as they are, no scenario is overwritten, each carried
script is recorded in `data/scenarios/carried_over.json` (script id and folder) and audited
(`scenario_created`, `carried_over_from`), so a second start adds nothing. A script that cannot go yet (no
scenario folder for its project, its framework not in `frameworks.json`, both names taken) waits and is tried
at the next start; an event says how many were carried and how many wait.

### What was removed

`qeip/scenarios.py` (the screen's store), `qeip/scenario_build.py` (steps in words built by the pipeline),
`qeip/scenario_data.py` (bindings, template, upload), `qeip/scenario_output.py` (the written `.robot` suite, its
run), `qeip/scenario_checks.py` (missed-step suggestions: moved into the builder, below), their platform wiring and finish hooks, the
`/api/scenarios*` routes and their permission rules (and the `asb.script` permission), the settings only they
read (`scenario.duplicate_threshold`, `data_format`, `test_case_format`, `suite_dir`, `data_dir`,
`common_data_file`, `test_case_dir`, `results_dir`, `robot_options`, `suite_setup`, `suite_teardown`,
`test_teardown`, `get_data_keyword`, `get_secret_keyword`, `check_words`) and `ui/js/views/scenarios.js`.
`Platform.script_tools` became `framework_catalog` (the Keywords screen's catalog of a chosen framework).

What the old screen did that the Scenario Builder does not: building steps in words with the pipeline, a suite
setup learned from the framework's tests (the builder uses the framework's keyword-step setup in `frameworks.json`)
and writing the script into the framework as a `.robot` file (the owner's decision, 24 Nov: Build covers them).

### Missed-step validation (ARC-26c)

The old missed-step suggestions came back as validation of a scenario (`e2e/step_checks.py`, moved from
`qeip/scenario_checks.py`; the crawl graph part to `qeip/crawl_graphs.py`). They run in the backend when a scenario is
saved (`PUT`) and in the check before a run (`GET .../check`); `GET /api/e2e/scenarios/{name}/validation` gives them,
`POST .../validation/dismiss` keeps a dismissed id in the scenario (`dismissed`), `POST .../validation/add` adds a
message's known keyword call to its step. Rules: a session call the framework's own tests of an application start
with, missing from a step on it (each step runs as a test of its own); a column a step reads with no value; the crawl
checks (continuity, page check, reveal). Each message names its evidence; nothing is guessed, no model is asked; they
do not stop a run. Framework differences are the family adapter's `evidence(fw)` and the map's `checks`. Checks:
`tests/test_step_checks.py` (Robot and Playwright frameworks, save and run time, dismiss, add, both editions, two
projects).

### Checks (tests/test_scenario_scripts.py)

- one scenario model: no second store, reader or route of scripts remains (OneModelTests);
- an old script is carried over, and its plan and run pass in the Scenario Builder; a second carry-over adds
  nothing; a scenario of the same name is not overwritten (CarriedOverTests);
- the screen's list holds only one-framework scenarios (CarriedOverTests, and test_projects for a project's
  member over HTTP);
- another project's scripts stay invisible: a script goes only into its own project's folder (ProjectsTests).

## The project's frameworks and My frameworks (FEA-15)

A scenario names a framework, never a folder, so one scenario runs for each person against their own copy.

- The project's frameworks (name and kind) are its `frameworks.json` entries. A project administrator
  (`project.manage`) names them on My frameworks › The project's frameworks (`PUT /api/e2e/project-frameworks`,
  `e2e/folder_admin.py save_project_frameworks`): a new entry is `{"type": kind}`, with no folder of the project's;
  what else an entry holds is kept; a framework a scenario's step uses is not removed. An older entry with a `path`
  keeps working as the project's folder of that framework.
- My frameworks (every member, `GET/PUT /api/e2e/my-frameworks...`): where the person keeps their copy, a kind of
  place from `e2e/framework_places.json` (a folder on this computer, a shared folder on the server, a network path;
  data, so a later kind such as git or a pipeline is a new entry with its own reach in `e2e/places.py`). Saving
  checks the place: its path rule, the folders an administrator allows (`scenario.framework_places`, platform
  setting, also on the edition's Folder settings), the folder can be reached, and its family's `detect` signs show
  that kind of framework. Kept per project and person in the data folder (`qeip/my_frameworks.py`).
- Reading: every request of the builder works with the person's places (`e2e.config.with_places`, set by the bridge
  next to `within_project`); a run gets them in `E2E_FRAMEWORK_PLACES`. `load_frameworks` takes the person's place,
  else the entry's `path`; one with neither is in the answer's `unset`, and the context lists it as "missing".
- Before a run (`Studio.refuse_unchecked`, dry runs too): a step's framework the person has not set up refuses the
  run (409, `not_set_up`), saying where to set it up; the check (`load_scenario`, `NotSetUp`) says the same.
- Checks: `tests/test_my_frameworks.py`.

## Resume, environments, export and import (GAP-26)

- Rerun from the failure (`POST /api/e2e/runs/{folder}/rerun`, `asb.run`; bridge `rerun`): a failed run of the
  request's project starts again from its first failed step (`--from`), with that step's data row, the run's browser,
  environment and own values. A run's own values are kept only in memory (they may be secret; the job keeps their
  names, `value_names`): after a restart the rerun is refused (409 `values`) and the person starts it from the Run
  tab, giving them again. Values made by the steps before come from the last run that passed them, as with Start from.
- Environment of a run: a choice on the Run tab among the project's environments (`GET /api/e2e/environments`: the
  Environment values of its frameworks' common data). The run gets `--environment`; the planner gives it to every step
  that names no environment of its own, over frameworks.json's, the test data's and the scenario data's (an older
  scenario's Environment column still works when nothing is chosen). `run.json` records it.
- Export and import: `GET /api/e2e/scenarios/{name}/export` gives the scenario as a file (`kind`
  `VALIQE scenario`; its test data sheet stays in the folder); `POST /api/e2e/scenarios/import` puts it into the
  request's project's folder only. A name taken is 409 `clash`: the screen asks for another name or to replace (the
  one replaced is kept in `Results/Deleted Scenarios`). A step of a framework the project does not have is refused.
- Checks: `tests/test_run_resume.py`.

## Plan preview, a step's own environment and the matrix run (GAP-65)

- Plan preview (Plan preview tab, `GET /api/e2e/scenarios/{name}/preview?environment=&row=`): read-only. The tree of the
  saved scenario (order, branches, loops, set-up and clean-up, steps left out) with, for each step, the environment it
  runs in (its own, else the run's) and, from the same planner a run uses (`e2e.planning.plan_scenario`, as `plan --json`),
  the data row values it takes (secret values hidden), its errors and warnings. A data row the sheet does not have is
  said in the answer, not an error. Same permission as viewing the scenario.
- A step's own environment: the step's `environment` (API, database and the other kinds that take one) wins over the
  run's. Saving and starting a run refuse an environment the project does not have (422, naming the step and the
  environments there are); while the project lists no environments there is nothing to compare to and none is refused.
- Matrix run (Run tab, "Run in several environments (matrix)"): the same scenario over the chosen environments and/or
  data rows (`environments`, `matrix_rows` in the run request), each combination a run of its own through the ordinary
  run path (its approval, check, record, job and result folder). The folder's setting `MATRIX_MAX_RUNS` (Settings,
  default 25) caps the combinations; more is refused before any starts. The answer lists each combination
  (`environment`, `row`, `job`); the screen shows an environment x row grid, each cell the run's result linking to it.
  Same permission as running the scenario.
- Checks: `tests/test_scenario_plan_matrix.py`, `tests/test_e2e_flow.py` (a step's own environment at run).
