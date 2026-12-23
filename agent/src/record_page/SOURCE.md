# Recorder action capture (parts copied from the recorder)

The capture used by `agent/src/page_recorder.py` (the QE platform's integrated recorder). Only the code that records what
a person does was taken from the recorder project. The recorder extension, its popup, toolbar, local service and
generators are not used, and the recorder is not needed at run time.

Source: `recorder` project, version 2.11.2, commit `6af50d6` (the same as `../scan_page/`; copied 2026-10-09).

| File here | Recorder file | Copy |
|---|---|---|
| `capture.js` | `recorder-extension/content.js` | these line ranges, unchanged, inside one function: 6-35 (state), 37-42 (recording flags), 95-116 (listeners that survive `document.open`), 136-167 (iframe paths), 169-297 (ARIA state before an action, the action target, fills, values set by scripts and date pickers, the validation flags the listeners read), 391-534 (menu hovers, keys, listeners, static / dynamic, headings and counters seen), 577-800 (pointer, drag, click, right click, input, change, key and focus listeners) |
| (none) | `recorder-extension/lib/profile.js`, `vendor/playwright-aria.js` | not copied again: `../scan_page/` has them, unchanged, from the same commit |

`capture.js` also has a small adapter, marked `---- adapter`, in place of what the copied lines used from the parts left
out:
- `send()` posts to the Playwright binding `window.__qeRecord`, not to `chrome.runtime.sendMessage` (content.js 118-134).
- The recording state comes from the start (recording), not from `chrome.storage`. `window.__qeRecorderPause` pauses and
  resumes. `window.__qeRecorderFlush` flushes the typing in progress, as the toolbar's Stop does.
- No-op stand-ins: `renderUi`, `scheduleInspect`, `hideInspect`, `sendMsg` (screenshots), `validate`, and `host` (no
  toolbar).

Left out of `content.js`: the `chrome.storage` / `chrome.runtime` listeners, validations and their shortcuts, Find
Object, the page-scan message, the review outlines and locator resolver, the toolbar and inspector. One unreachable
line of the copy still names `chrome.storage` (keydown, while a validation is pending; validations never start here).

The extension's background (`background.js`: event order, tabs, navigations, double click and upload merges) and the
export shape (`shared.js` `buildExport`) are written again in Python in `page_recorder.py` (class `Recorder`). That
code is not copied from the recorder.

## Rules
- Do not edit the copied lines. Fix capture behaviour in the recorder and copy the same ranges again (check that they
  still cover the same code), then rerun `agent/tests/test_crawl_url.py`.
- `RECORDER_VERSION` in `page_scanner.py` names the recorder release of both copies.
