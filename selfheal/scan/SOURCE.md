# Page-scan code (copied)

The page scan selfheal runs inside the browser page. These files are copied **unchanged** from the scan code the
agents project uses (its `agent/src/scan_page/`), which itself copies them from the recorder project, version 2.11.2.

| File | Copy |
|---|---|
| `playwright-aria.js` | unchanged (Playwright code, Apache 2.0) |
| `LICENSE`, `NOTICE` | unchanged; required by the Apache 2.0 licence of `playwright-aria.js` |
| `playwright-aria.version.json` | unchanged |
| `profile.js` | unchanged (`scanPage`, `describe`, element profiles, selectors) |
| `scan_file.js` | unchanged (`buildScan`, element naming) |

## Rules
- Do not edit these files. Fix scan behaviour at its source and copy the files again.
- `python -m selfheal.scan.parity <folder of the source copy>` reports a file that differs (a developer check;
  selfheal never needs the source at run time).
