# Learning in the pipeline: what is built, and what is not

The aim: a stage that keeps needing the same correction is shown the verified corrections of similar steps, instead
of the rule being written into code. Learn, do not hardcode. Replaying past builds with learning on and off
(replay_builds) measures whether it helps.

## What is built

**Corrections** (agent/src/learning_store.py). One JSON line per change in the project's learning folder
(fixes.jsonl, append only, behind a lock so builds can run at the same time; the latest line of an id wins).
A correction holds: the stage, what the stage got (the step, and for an element the candidates it had), what the
stage answered, what it should have answered, who corrected it and why. Secret values are hidden before a line is
written.

**One application's corrections.** A correction also holds the application it was learned in: the application the
build publishes into (its --framework APP), which the build gives its stages; a person's choice in the portal takes
the application of the build or run it was made in. It holds the project too (the portal gives every job its
project): projects from before workspaces share one store, and one installation-wide setting can give their builds
the same application name. A prompt is shown only its own project's application's corrections; a correction of no
application (one kept before corrections held it) is shown to none until an owner names its application
(`learning_store.py --assign-app APP --project ID --tests ... | --all`), and a correction of an application is never
moved to another. The same test and fix in two applications or projects are two corrections: each is verified
by a passing run of its own application and project, and undone only there. Build trend's Learning section lists
and counts the corrections the project's builds are shown; those of no application are counted apart ("not
assigned to an application"). A learning replay names its application (and `--project`) and measures only those
corrections.

**Who writes corrections.** Both go through one API, `record_correction`:

- the supervisor's applied fixes (supervisor.py `learn`), by "supervisor";
- a person's edits of published files, by "person", stage "publish": what was generated and what the person made of
  it. The shared publish engine keeps a hand-edited file whole and records each changed step or method (not
  whitespace-only changes, secrets hidden, once per distinct edit) for every framework (publish_engine
  hand_edit_learner -> learning_store.record_hand_edits). No prompt shows stage "publish" examples yet.

- a person's rename of a page method, flow or keyword in a hand edit (learning_store.renames): the same body under
  another name, its calls renamed with it - how a name is declared is the framework map's "declaration". Kept as a
  "plan" correction (old name -> new name, with its file and the step in its body), and the file is not also
  recorded as a text edit. Names are kept as words ("Save All" for saveAll, save_all, Save All), so the naming stage,
  which writes words, is shown the person's name for a like step. Verified when the build names it so, or the published
  file carries the new name (in_place), and its step - the step comment turned into the step's label by
  `step_label` - passes in a build's live run. A body that changed, a name still called by its old name, two alike bodies, a file rewritten:
  not a rename. A call renamed in another file is recorded there as a text edit (one file at a time).

- a hand edit that changes the selector of an element in a page's elements file (learning_store.locator_changes):
  kept as a person's choice of another element through `record_chosen_element` (via "hand edit"), not as a text
  edit, so it is retrieved for locating like the other choices. It is tied to no one step: it is verified by a live
  run in which every step that ran passed, with the published file keeping the person's selector.

- a person's choice of another element, by "person", stage "locate" (`record_chosen_element`): a selector approved
  or typed in the locator health list (one correction per step that uses the locator, verified when that step
  passes in a later build whose outputs hold the chosen selector; reverting the fix rejects it), and a self-healing
  proposal accepted on the Run job page (recorded provisional; verified quietly by a later run whose step passes
  with that fix: selfheal_settle.settle, shown as a plain pass), and a step's element
  chosen in a build's review ("Choose another element" per step on the build compare page: one of the build's
  candidates for the element or a typed selector). That one is written into the build's test model, the test is
  published again by a publish-only build through the shared publish engine, and only that step's correction is
  recorded (via "build review"); it needs the right to fix locators in the build's own project and is audited.
  It is refused while the build runs or when a newer build of the test exists (the test's files are the newest
  build's); two choices at once are made one after the other (a lock per test) and a choice made on a stale view is
  refused; the publish-only build is never fresh and never discards hand edits; a publish that waits for an
  environment approval learns the choice only when it starts. A locator is shared by every step that uses it.

**Status.** A correction starts "provisional" and is never shown. It becomes "verified" (`verify`, `verify_run`) when
a live run of the test passes the correction's own step with the correction still in place: the proof keeps the
build, the time, the step and its result. The run result is read through the build report whichever framework ran
the test (the run entry and each step's `run`), so a correction is tied to the step that passed, not to the whole
run. A person undoing a fix marks it "rejected" (`reject`): never shown, never verified again.

**Retrieval.** For one stage and one step: the verified corrections of that stage whose step shares the most
(weighted) words, at most three, within a character budget, none below a minimum similarity. They are put into the
plan and locator prompts. Beside the words, the local model server's embedding model (model_config.json
`local.embed_model`) scores the meaning of the two steps: an example counts when it shares enough words or its
embedding is close enough, and is ranked by both scores. Each text's vector is computed once and kept beside the store
(vectors.jsonl, keyed by the hash of the model and the text). No embedding model, or the server down: the words alone,
with one log line. To measure it, run replay_builds `learning` twice on the same cases, once with the setting
`learning_store.py MEANING` "off" in the agent settings, and compare. With learning off every prompt is exactly what it was without a store. A replay can hold
a test out so it is never shown its own corrections.

**Reuse.** A stage's earlier answer is not reused once the corrections shown to it changed (`reuse_input`).

## Not built

- Decision records for every decision point, not only corrected ones; lessons written from many corrections.
- A promotion rule: promote a correction (or a rule drawn from several) only when a replay shows it helps.
- Learning for stages that are code only.
- Seed examples shown before any correction is verified (the few provisional seeds are never shown).
