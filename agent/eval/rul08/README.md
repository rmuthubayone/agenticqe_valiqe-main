# RUL-08 replay: hand-written rule blocks, each switched off against all on

How it was run (`agent/src/replay_builds.py rules`, same settings for every build):

- Baseline: every recorded test case that can be rebuilt offline from its recorded crawl: 29 tests from five
  crawls, copied into a temporary folder (nothing written to the recorded crawls or test cases, nothing published
  to a framework).
- Local model only (qwen2.5-coder:3b on Ollama), supervisor off, Claude not available to the build, learning store
  empty. No application was opened.
- `summary.md`: the decision per block with its evidence, then each block's quality and cost on -> off in total,
  the tests that lose and the tests that are better with it off. A proven step that leaves an element a passing
  live run proved wrong is no loss; one newly located on such an element is no gain.
- `rules.json` (each block's full evaluation against all on: per test and stage, quality, model calls, tokens and
  seconds of the local model and Claude, the settings compared) and `on_measures.json` (the all-rules-on builds' own
  quality and cost per test and stage, and in total): 3.7 MB of raw figures, taken out of the repository on
  10 Dec 2026 and kept in the owner's artifacts folder; everything the decisions rest on is in `summary.md`.
- `changed_steps.json`: per block, every step decided otherwise (wording, status, element and page on and off, and
  the element a passing live run proved, if any).
- `seed_examples.jsonl`: neutral examples, in the learning store's record format, of what the blocks kept for the
  owner know (provisional: never shown until a passing run verifies them).

Limits of the baseline:

- With the local model alone, 18 of the 29 builds stop at a plan step the model cannot map (the supervisor fixed
  those in the recorded builds). Their steps after that point never reach the element finder, so the rules are
  measured on the steps that reach it.
- Only the bank's tests have steps proven by a passing live run (locate `correct`); for the other applications a
  changed decision is counted, not judged.
- The local model stalled three times during the "on" builds (one call waiting from 1.4 to 22 hours). A stalled
  plan answer is the same input to the "on" and "off" builds of that test, so the element finder's comparison
  stays like with like; the stage seconds of those tests are not comparable.
