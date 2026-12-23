# Page-scan code (copied from the recorder)

The page scan used by `agent/src/page_scanner.py`. Only the scan code was taken from the recorder project; nothing else
of the recorder is used, and the recorder is not needed at run time.

Source: `recorder` project, version 2.11.2, commit `6af50d6` (copied 2026-10-04).

| File here | Recorder file | Copy |
|---|---|---|
| `playwright-aria.js` | `recorder-extension/vendor/playwright-aria.js` | unchanged (Playwright 1.63.0 code, Apache 2.0) |
| `LICENSE`, `NOTICE` | `recorder-extension/vendor/LICENSE`, `NOTICE` | unchanged; required by the Apache 2.0 licence of `playwright-aria.js` |
| `playwright-aria.version.json` | `recorder-extension/vendor/version.json` | unchanged |
| `profile.js` | `recorder-extension/lib/profile.js` | unchanged (`scanPage`, element profiles, locators, static / dynamic `screen`) |
| `scan_file.js` | `recorder-extension/shared.js` | only these parts, unchanged, wrapped in a function that exposes `self.__agentScanFile`: lines 18-39 (`VISIBLE_LABEL`, `visibleLabelOf`, `rowEntityOf`), 322-410 (element naming: `elementNameOf`, `elementKeyOf`, `pageNameOf` and helpers), 591-601 (`localTime`, `fileSlug`), 665-686 (`buildScan`) |

## Rules
- Do not edit these files. A change here makes this scan differ from the recorder's scan of the same page, and
  the pipeline compares and prunes both kinds. Fix scan behaviour in the recorder and copy it again.
- To refresh: copy the files above again from the recorder, rebuild `scan_file.js` from the same functions of
  `shared.js` (check that the line numbers still match those functions), update the version and commit in this file
  and `RECORDER_VERSION` in `agent/src/page_scanner.py`, then rerun the crawler tests.
