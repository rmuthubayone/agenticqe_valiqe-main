/*
 * Playwright (TypeScript) action layer of the generated tests in
 * Apps/<app>/playwright-ts/: the Web ... keywords of
 * Resources/Web/Web.resource, as playwright/support.py has them in Python
 * (the same methods, in camelCase). The selectors are the locator files'
 * own (Playwright selectors, iframes joined with >>>).
 *
 * Written by agent/src/framework_publisher.py from agent/src/script_support/ts/
 * - do not edit the published copy by hand.
 */

import { Download, Locator, Page } from "@playwright/test";
import {
  appUrl, fallbackSelectors, numberIn, overlayControls, regexEscape, selectorChain, shouldBe, shouldCompare,
  shouldContain, shouldNotContain, splitFrames,
  startPath, uploadPath, valueOnly, waitUntil, recordTypedSecret,
} from "./webCommon";
import { timeoutMs } from "./settings";
import { isSecret } from "./executionReport";
import { healSelector, healWait } from "./capture";

// A run that heals: each selector healed (or tried and not healed: "") once, for the rest of the run.
const HEALED = new Map<string, string>();

// Where the element's centre is and what is on top of it there
// (robot_generator.SPOT_SCRIPT): itself, a neighbour inside its own box, part (a spot of it that shows), other.
const SPOT_SCRIPT = "";            // filled in when published
const COVER_CHECKS = 20;
const COVER_PAUSE_MS = 500;
// A pre-action's element: how long it may take to show before its control is clicked.
const REVEAL_WAIT_MS = 1000;
// A list's options may load after it shows: how long to wait for the asked one, and how often to look.
const OPTION_WAIT_MS = 10000;
const OPTION_PAUSE_MS = 250;

/**
 * The option a user means by the text: its exact text, else the one option
 * that begins with it (a name followed by a rate or a note), else the one
 * that holds it - always as whole words. Returns the option's own text, or
 * why none is chosen (several options fit it, or none does).
 */
export function chooseOption(labels: string[], wanted: string): { label?: string; error: string; final: boolean } {
  const norm = (text: string) => text.replace(/\s+/g, " ").trim();
  const word = (ch: string | undefined) => ch !== undefined && /[\p{L}\p{N}]/u.test(ch);
  const asked = norm(wanted);
  const exact = labels.find((label) => norm(label) === asked);
  if (exact !== undefined) return { label: exact, error: "", final: true };
  const low = asked.toLowerCase();
  const at = (label: string, start: boolean) => {
    const text = norm(label).toLowerCase();
    for (let i = text.indexOf(low); i >= 0; i = text.indexOf(low, i + 1)) {
      if (start && i > 0) return false;
      if (!word(text[i - 1]) && !word(text[i + low.length])) return true;
    }
    return false;
  };
  const shown = labels.map(norm).filter(Boolean).map((label) => `'${label}'`).join(", ");
  if (!low) return { error: "no option text was given", final: true };
  const same = labels.filter((label) => norm(label).toLowerCase() === low);
  if (same.length === 1) return { label: same[0], error: "", final: true };
  for (const [start, how] of [[true, "begin with"], [false, "hold"]] as const) {
    const fits = labels.filter((label) => at(label, start));
    if (fits.length === 1) return { label: fits[0], error: "", final: true };
    if (fits.length > 1) {
      return { error: `${fits.length} options ${how} '${asked}': ${fits.map((l) => `'${norm(l)}'`).join(", ")}`, final: true };
    }
  }
  return { error: `no option is '${asked}' or begins with it; the options: ${shown || "none"}`, final: false };
}
// A popup on top that the crawl closed too is closed with that control
// (robot_generator.UNCOVER_SCRIPT); after a click the page settles as the
// crawler lets it (MARK_SCRIPT, SETTLE_SCRIPT).
const UNCOVER_SCRIPT = "";         // filled in when published
const MARK_SCRIPT = "";            // filled in when published
const SETTLE_SCRIPT = "";          // filled in when published

// A function from its source (a string would be evaluated, not called).
const fn = (source: string): any => new Function("return " + source)();

type Params = Record<string, unknown>;
type LoadState = "load" | "domcontentloaded" | "networkidle";

/**
 * What the browser itself shows a test, one record per browser context (every page class of the test shares it):
 * the tab the test is in and those it came from, the alert box made ready for the next step (accepted or
 * dismissed, its text kept), the download waited for.
 */
type DialogRecord = { action: string; message?: string; handled: boolean };
type Browsing = {
  current: Page;
  previous: Page[];
  dialog: DialogRecord | null;
  download: Promise<Download | null> | null;
};
const BROWSING = new WeakMap<object, Browsing>();

function browsing(start: Page): Browsing {
  const context = start.context();
  let state = BROWSING.get(context);
  if (!state) {
    state = { current: start, previous: [], dialog: null, download: null };
    BROWSING.set(context, state);
  }
  return state;
}

export class BasePage {
  /** The page's locator file: Pages/locators/<locators>.locators.json. */
  protected locators = "";

  private readonly startPage: Page;

  constructor(page: Page) {
    this.startPage = page;
  }

  /** The page of the tab the test is in (switchToNewTab / switchToPreviousTab change it for every page class). */
  get page(): Page {
    return browsing(this.startPage).current;
  }

  // ---------------------------------------------------- elements

  private locator(frames: string[], selector: string): Locator {
    let scope: any = this.page;
    for (const hop of frames) scope = scope.frameLocator(hop);
    return scope.locator(selector);
  }

  /** The selectors behind a locate(): its primary selector first, then its fallbacks. */
  private readonly parts = new WeakMap<Locator, Locator[]>();

  /**
   * The element by its primary selector or a fallback of its locator file
   * entry: whichever finds it. An action takes the first of them finding
   * exactly one element (resolve), so a fallback that also finds another
   * element does not make the primary ambiguous.
   */
  locate(key: string, params: Params = {}): Locator {
    const [frames, selector] = selectorChain(this.locators, key, params);
    const parts = [this.locator(frames, selector),
      ...fallbackSelectors(this.locators, key, params).map((fallback) => this.locator(frames, fallback))];
    const found = parts.slice(1).reduce((all, part) => all.or(part), parts[0]);
    if (parts.length > 1) this.parts.set(found, parts);
    this.picked.set(found, [frames, selector]);
    return found;
  }

  /** The frames and primary selector of a locate(): what a run that heals heals. */
  private readonly picked = new WeakMap<Locator, [string[], string]>();

  /**
   * In a run that heals (healWait): a locate()'s element when it shows within the wait, else the element of its
   * healed selector (capture.healSelector), else the element as it was - the action fails as before. An element
   * inside an iframe is not healed.
   */
  private async healed(target: Locator): Promise<Locator> {
    const picked = this.picked.get(target);
    const wait = healWait();
    if (!picked || wait === null || picked[0].length) return target;
    const [frames, selector] = picked;
    if (!HEALED.has(selector)) {
      try {
        await target.first().waitFor({ state: "attached", timeout: wait });
        return target;
      } catch {
        HEALED.set(selector, (await healSelector(this.page, selector)) || "");
      }
    }
    const healed = HEALED.get(selector);
    return healed ? this.locator(frames, healed) : target;
  }

  /**
   * The element an action takes: once any of its selectors finds something (wait), the primary when it finds
   * exactly one element, else the first fallback that does; else all of them, and Playwright's strict mode
   * reports what they find.
   */
  async resolve(target: Locator, wait: boolean = true): Promise<Locator> {
    if (wait) target = await this.healed(target);
    const parts = this.parts.get(target);
    if (!parts) return target;
    if (wait) await target.first().waitFor({ state: "attached" });
    for (const part of parts) {
      if ((await part.count()) === 1) return part;
    }
    return target;
  }

  /** A selector written in a keyword itself (a page-wide text check). */
  raw(selector: string): Locator {
    return this.locator(...splitFrames(selector));
  }

  /** A value as literal text inside a regular expression selector. */
  regexEscape(value: unknown): string { return regexEscape(value); }

  /** The value of a labelled text: 'Order: 123 · Paid' -> '123'. */
  valueOnly(text: unknown): string { return valueOnly(text); }

  // ---------------------------------------------------- page

  /** The application at `path`, else at app.json loginPath (where the test data's address pointed). */
  async open(path?: string) {
    await this.page.goto(appUrl(path || startPath()), { waitUntil: waitUntil() });
  }

  async waitForLoad(state: string = "load") {
    await this.page.waitForLoadState(state as LoadState);
  }

  async title() { return this.page.title(); }

  async url() { return this.page.url(); }

  async titleShouldContain(expected: unknown) { await shouldContain(() => this.page.title(), expected, "Title"); }

  async urlShouldContain(expected: unknown) { await shouldContain(async () => this.page.url(), expected, "URL"); }

  async pressKey(key: string) { await this.page.keyboard.press(key); }

  async goBack() { await this.page.goBack(); }

  async reload() { await this.page.reload(); }

  async fail(message: string): Promise<never> { throw new Error(message); }

  // ---------------------------------------------------- actions

  async click(target: Locator) { await (await this.resolve(target)).click(); }

  /** A click as a user clicks: at the element's spot when a neighbour inside its own box covers it. */
  async clickAsUser(target: Locator) {
    target = await this.resolve(target);
    await target.waitFor({ state: "visible" });
    let spot: any = { cover: "other" };
    const overlays = overlayControls();
    const tried = new Set<string>();   // each popup control once: one that did not uncover it is not clicked again
    for (let check = 0; check < COVER_CHECKS; check++) {
      try {
        spot = (await target.evaluate(fn(SPOT_SCRIPT))) || { cover: "other" };
      } catch {
        spot = { cover: "other" };
      }
      if (spot.cover === "self" || spot.cover === "neighbour") break;
      if (overlays.length) {
        let closed = "";
        try {
          closed = (await target.evaluate(fn(UNCOVER_SCRIPT), overlays)) || "";
        } catch {
          closed = "";
        }
        if (closed && !tried.has(closed)) {
          tried.add(closed);
          console.log(`closed '${closed}' on top of the element: a popup the crawl closes too`);
          continue;
        }
      }
      if (spot.cover === "part") break;   // part of it shows (a chat bubble over its end): clicked there
      await new Promise((resolve) => setTimeout(resolve, COVER_PAUSE_MS));
    }
    let mark: number | null = null;
    try {
      mark = await this.page.evaluate(fn(MARK_SCRIPT));
    } catch {
      mark = null;
    }
    if (spot.cover === "neighbour" || spot.cover === "part") await this.page.mouse.click(spot.x, spot.y);
    else await target.click();
    await this.waitUntilSettled(mark);
  }

  /** After an action, as the crawler waits: its fetch / XHR calls answered, then the page's elements quiet. */
  async waitUntilSettled(mark: number | null = null) {
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        await this.page.evaluate(fn(SETTLE_SCRIPT), mark);
        return;
      } catch {
        await this.page.waitForLoadState("domcontentloaded", { timeout: 10000 }).catch(() => undefined);
        mark = null;
      }
    }
  }

  async fill(target: Locator, value: unknown) {
    const element = await this.resolve(target);
    // a password / secret field: the value is recorded for the portal to mask in the run's results (DEC-32)
    if (isSecret(String(element)) || (await element.first().getAttribute("type", { timeout: 1000 }).catch(() => null)) === "password") {
      recordTypedSecret(String(element), value);
    }
    await element.fill(String(value));
  }

  async clear(target: Locator) { await (await this.resolve(target)).fill(""); }

  async check(target: Locator) { await (await this.resolve(target)).check(); }

  async uncheck(target: Locator) { await (await this.resolve(target)).uncheck(); }

  /** Checks the box as a user does: clicked only while not checked (its label may lie on top of it). */
  async checkAsUser(target: Locator) {
    target = await this.resolve(target);
    if (!(await target.isChecked())) await this.clickAsUser(target);
    if (!(await target.isChecked())) {
      // The click did not set it (the page's own handler on the label): Space on the box.
      await target.focus();
      await this.page.keyboard.press("Space");
    }
    if (!(await target.isChecked())) throw new Error("the checkbox is not checked after the click");
  }

  /** Unchecks the box as a user does: clicked only while checked (Space on it when the click did not take). */
  async uncheckAsUser(target: Locator) {
    target = await this.resolve(target);
    if (await target.isChecked()) await this.clickAsUser(target);
    if (await target.isChecked()) {
      await target.focus();
      await this.page.keyboard.press("Space");
    }
    if (await target.isChecked()) throw new Error("the checkbox is still checked after the click");
  }

  async hover(target: Locator) { await (await this.resolve(target)).hover(); }

  async focus(target: Locator) { await (await this.resolve(target)).focus(); }

  async scrollTo(target: Locator) { await (await this.resolve(target)).scrollIntoViewIfNeeded(); }

  async press(target: Locator, key: string) { await (await this.resolve(target)).press(key); }

  /** The file the test's data names (a bare name: from the Data folder, uploadPath). */
  async upload(target: Locator, file: string) { await (await this.resolve(target)).setInputFiles(uploadPath(file)); }

  /** The element dragged and dropped on the place. */
  async dragTo(source: Locator, place: Locator) {
    await (await this.resolve(source)).dragTo(await this.resolve(place));
  }

  // ---------------------------------------------------- what the browser shows: tabs, alert boxes, downloads

  /** The tab the application opened last (waited for when it has not opened yet) becomes the test's. */
  async switchToNewTab() {
    const state = browsing(this.startPage);
    const pages = state.current.context().pages();
    const later = pages.slice(pages.indexOf(state.current) + 1).filter((p) => !p.isClosed());
    const opened = later.length ? later[later.length - 1]
      : await state.current.context().waitForEvent("page", { timeout: timeoutMs() });
    state.previous.push(state.current);
    state.current = opened;
    await opened.waitForLoadState().catch(() => undefined);
    await opened.bringToFront();
  }

  /** The tab the test was in before it switched becomes the test's again. */
  async switchToPreviousTab() {
    const state = browsing(this.startPage);
    let back = state.previous.pop();
    while (back && back.isClosed()) back = state.previous.pop();
    if (!back) throw new Error("There is no earlier tab to switch back to");
    state.current = back;
    await back.bringToFront();
  }

  /** The browser's next alert, confirm or prompt box is accepted or dismissed, its text kept: made ready before
   * the step that opens it. */
  async dialogArm(action: string) {
    const record: DialogRecord = { action, handled: false };
    browsing(this.startPage).dialog = record;
    this.page.once("dialog", async (dialog) => {
      record.message = dialog.message();
      await (record.action === "dismiss" ? dialog.dismiss() : dialog.accept()).catch(() => undefined);
      record.handled = true;
    });
  }

  private async handledDialog(): Promise<DialogRecord> {
    const record = browsing(this.startPage).dialog;
    if (!record) throw new Error("No alert box was made ready for this step");
    const deadline = Date.now() + timeoutMs();
    while (!record.handled && Date.now() < deadline) await this.page.waitForTimeout(100);
    if (!record.handled) throw new Error("No alert box opened");
    return record;
  }

  /** The alert box came and was accepted or dismissed. */
  async dialogHandled() { await this.handledDialog(); }

  /** The alert box's text holds the value ("": any box). */
  async dialogTextShouldContain(expected: unknown) {
    const record = await this.handledDialog();
    if (!String(record.message ?? "").includes(String(expected ?? ""))) {
      throw new Error(`The alert box says '${record.message}', not '${expected}'`);
    }
  }

  /** The browser's next download is waited for: made ready before the step that starts it. */
  async downloadArm() {
    browsing(this.startPage).download = this.page.waitForEvent("download", { timeout: timeoutMs() })
      .catch(() => null);
  }

  /** A file was downloaded, its name holding the value ("": any file). */
  async downloadShouldExist(name: unknown) {
    const waiting = browsing(this.startPage).download;
    const download = waiting ? await waiting : null;
    if (!download) throw new Error("No file was downloaded");
    const file = download.suggestedFilename();
    if (!file.includes(String(name ?? ""))) throw new Error(`The file downloaded is '${file}', not '${name}'`);
    const failure = await download.failure();
    if (failure) throw new Error(`The download of '${file}' failed: ${failure}`);
  }

  /** Chooses the option as a user reads it (chooseOption); a value is chosen exactly. */
  async selectOption(target: Locator, option: unknown, by: "label" | "value" = "label") {
    target = await this.resolve(target);
    const wanted = String(option);
    if (by !== "label") {
      await target.selectOption({ [by]: wanted });
      return;
    }
    const deadline = Date.now() + OPTION_WAIT_MS;
    for (;;) {
      const labels: string[] | null = await target.evaluate((el: any) =>
        el.options ? Array.from(el.options as ArrayLike<any>).map((o: any) => String(o.label || o.text || "")) : null);
      if (labels === null) {
        // Not a list of options: Playwright's own choice.
        await target.selectOption({ label: wanted });
        return;
      }
      const choice = chooseOption(labels, wanted);
      if (choice.label !== undefined) {
        await target.selectOption({ label: choice.label });
        return;
      }
      if (choice.final || Date.now() >= deadline) throw new Error(choice.error);
      await new Promise((resolve) => setTimeout(resolve, OPTION_PAUSE_MS));
    }
  }

  // ---------------------------------------------------- reading and checks

  /** A pre-action: the control is clicked only while the element is not shown (Robot's Reveal For). */
  async revealFor(control: Locator, target: Locator) {
    try {
      await (await this.resolve(target, false)).waitFor({ state: "visible", timeout: REVEAL_WAIT_MS });
    } catch {
      await this.clickAsUser(control);
    }
  }

  async waitVisible(target: Locator) { await (await this.resolve(target)).waitFor({ state: "visible" }); }

  /** A check: the element is shown within the timeout; the report gets expected and found. */
  async shownShouldBe(target: Locator) { return this.shownState(target, "shown"); }

  /** A check: the element is gone or hidden within the timeout; the report gets expected and found. */
  async hiddenShouldBe(target: Locator) { return this.shownState(target, "hidden"); }

  private async shownState(target: Locator, wanted: string) {
    return shouldBe(async () => {
      const element = await this.resolve(target, false);
      return (await element.first().isVisible()) ? "shown" : "hidden";
    }, wanted, "Shown");
  }

  async waitHidden(target: Locator) { await (await this.resolve(target, false)).waitFor({ state: "hidden" }); }

  /** A time passes: the step names it in seconds ("Wait for 5 seconds"). */
  async waitTime(seconds: unknown) { await this.page.waitForTimeout(Number(seconds) * 1000); }

  /** The element's text; a field's value (as Browser's Get Text). */
  async getText(target: Locator): Promise<string> {
    target = await this.resolve(target);
    await target.waitFor({ state: "attached" });
    const field = await target.evaluate((e) => ["input", "textarea"].includes(e.tagName.toLowerCase()));
    return field ? target.inputValue() : target.innerText();
  }

  async textShouldContain(target: Locator, expected: unknown) {
    return shouldContain(() => this.getText(target), expected, "Text");
  }

  async textShouldBe(target: Locator, expected: unknown) {
    return shouldBe(() => this.getText(target), expected, "Text");
  }

  async selectedLabels(target: Locator): Promise<string> {
    target = await this.resolve(target);
    const labels = await target.evaluate((e: any) => Array.from(e.selectedOptions).map((o: any) => o.label));
    return (labels as string[]).join(", ");
  }

  async checkboxState(target: Locator): Promise<boolean> { return (await this.resolve(target)).isChecked(); }

  // Checks beyond shown and text: a state, a value not shown, a count, a number, an attribute.

  /** The element is enabled / disabled / checked / unchecked within the timeout. */
  async stateShouldBe(target: Locator, state: unknown) {
    const wanted = String(state);
    const byEnabled = wanted === "enabled" || wanted === "disabled";
    return shouldBe(async () => {
      const element = await this.resolve(target);
      if (byEnabled) return (await element.isEnabled()) ? "enabled" : "disabled";
      return (await element.isChecked()) ? "checked" : "unchecked";
    }, wanted, "State");
  }

  async textShouldNotContain(target: Locator, expected: unknown) {
    return shouldNotContain(() => this.getText(target), expected, "Text");
  }

  /** How many elements the locator finds compares as `how` with the number. */
  async countShouldBe(target: Locator, how: string, expected: unknown) {
    return shouldCompare(async () => (await this.resolve(target, false)).count(), how, expected, "Count");
  }

  /** The first number the element shows compares as `how` with the number. */
  async numberShouldBe(target: Locator, how: string, expected: unknown) {
    return shouldCompare(async () => numberIn(await this.getText(target)), how, expected, "Number");
  }

  async attributeShouldBe(target: Locator, name: string, expected: unknown) {
    return shouldBe(async () => (await (await this.resolve(target)).getAttribute(name)) ?? "", expected,
      `Attribute ${name}`);
  }

  async attributeShouldContain(target: Locator, name: string, expected: unknown) {
    return shouldContain(async () => (await (await this.resolve(target)).getAttribute(name)) ?? "", expected,
      `Attribute ${name}`);
  }
}
