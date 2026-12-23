# Project rules for coding agents (read before every task)

These rules apply to every coding agent working in this repository. Claude Code reads them through `CLAUDE.md`, which
adds the product owner's rules.

## Environment
- Windows 11, PowerShell. Python is the project venv: `.venv\Scripts\python.exe`. Never use the global python or pip.
- Playwright for Python is already installed in the venv, with Chromium. Do not install other browser tools.
- Tests use the standard-library `unittest`; write them that way (pytest is in the venv only for the generated pytest
  projects). Run only the tests your change touches, from the repository root, for example
  `.venv\Scripts\python.exe -m unittest agent.tests.test_packaging -v`. The full suites:
  `.venv\Scripts\python.exe tools\run_tests.py --fast` (or `--all`, which adds the browser tests).
- No GPU. The local model runs on CPU through Ollama; which model is set in `agent\model_config.json`. The crawler must
  not need a model.

## Code
- Pipeline code lives in `agent\src\`; tests in `agent\tests\`; crawl configs in `agent\crawl_configs\` (an installation copies them once to its home, `QEIP_HOME`). Match the style of the existing files (`agent\src\dom_pruner.py`, `agent\src\orchestrator.py`): module docstring with usage, small functions, section banners, plain Python standard library plus Playwright.
- Do not edit `agent\src\locator_agent.py`, `agent\src\local_Agent.py`, `agent\src\robot_generator.py` or anything in `agent\reference\` unless the task says so.
- Do not hardcode application-specific text, URLs or selectors in Python code (for example a button label, the application's name, or an id such as "#regionDropdown"). Application specifics belong in JSON config files under `agent\crawl_configs\`.
- The page scan is done by `agent\src\page_scanner.py` with the code in `agent\src\scan_page\` (copied from the recorder). Use it; never edit those files. Do not use the recorder project itself.
- Never edit these supervision files: `AGENTS.md`, `agent\CRAWLER_TASK.md`, `agent\src\verify_crawler.py`. If one of them is wrong, say so in your final message.
- When the page gives no evidence for something, record that (for example `"status": "NO_MATCH"`) instead of guessing.

## Working
- Read large files in parts. Do not read whole scan JSON files (they are thousands of lines); sample them with a short Python one-liner instead.
- Work step by step. After each step, run the tests it touches (and any acceptance commands the task names) and paste the real output. Do not claim a step is done without that output.
- Never weaken, skip or delete a test to make it pass. Fix the code, or explain why the test is wrong.
- Never commit secrets. Never print API keys.
- Work in your own git worktree and branch: several agents work on this repository at once. Commit after each passing
  step with a short message. Never push, reset or rebase; merging into a shared branch is the owner's decision.
- If you are blocked (missing information, a rule that prevents progress, a failure you cannot fix after 3 attempts), say what blocks you and stop.
