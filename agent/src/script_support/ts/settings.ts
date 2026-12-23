/*
 * The framework's settings for the generated Playwright (TypeScript) tests: config.json in the framework's root
 * folder - the same file and the same names as its Robot frameworks:
 *
 *   TEST_DATA_FORMAT       excel or json: the data file a test looks for first (Data/<test>.xlsx or .json)
 *   DATA_DELIMITER         separates several values in one field; a JSON list is read as one such text (",")
 *   SCREENSHOT_ON_FAILURE  a screenshot of a failed test (true)
 *   DISABLE_SCREENSHOTS    no screenshots at all: not of the checks, not of a failure (false)
 *   EXECUTION_REPORT       the execution report's formats, html and / or pdf (["html"])
 *   BROWSER                chromium, firefox or webkit (chromium)
 *   BROWSER_CHANNEL        a browser channel: chrome, msedge, chromium ... (none: Playwright's own)
 *   HEADLESS               true / false (true)
 *   VIEWPORT               "maximized" (the window; headless: MAXIMIZED_SIZE), or {"width": .., "height": ..}
 *                          ({"width": 1366, "height": 768})
 *   MAXIMIZED_SIZE         the window of a maximized headless browser ({"width": 1920, "height": 1080})
 *   TIMEOUT                how long an action or a check waits, as Robot writes it: "30s", "1 min", "500ms" ("20s")
 *   BROWSERS               the browsers every test runs in, a project each: ["chromium", "firefox", "webkit"]
 *                          (none: BROWSER alone)
 *   WORKERS                how many test files run side by side: a number or "50%" (1: the application under
 *                          test is shared, so tests run side by side only when this says so)
 *   FULLY_PARALLEL         the tests of one file (a data-driven test's data sets) side by side too (false)
 *   RETRIES                how often a failed test is run again on this machine (0)
 *   CI_RETRIES             ... and in a CI pipeline (the CI environment variable set) (2)
 *
 * One run can say otherwise with an environment variable, which wins: QE_BROWSER (headed / headless),
 * QE_BROWSER_CHANNEL, QE_TIMEOUT_MS. A framework without config.json gets the defaults.
 *
 * Written by agent/src/framework_publisher.py from agent/src/script_support/ts/
 * - do not edit the published copy by hand.
 */

import * as fs from "fs";
import * as path from "path";

// support/ -> playwright-ts -> Apps/<app> -> Apps -> the framework's root folder
export const FRAMEWORK_ROOT = path.resolve(__dirname, "..", "..", "..", "..");
export const CONFIG_FILE = path.join(FRAMEWORK_ROOT, "config.json");

const DEFAULT_VIEWPORT = { width: 1366, height: 768 };
const DEFAULT_MAXIMIZED = { width: 1920, height: 1080 };
const DEFAULT_TIMEOUT_MS = 20000;
const BROWSERS = ["chromium", "firefox", "webkit"];

let cached: any;

/** config.json of the framework, {} when it has none. */
export function frameworkSettings(): any {
  if (cached === undefined) {
    cached = {};
    if (fs.existsSync(CONFIG_FILE)) {
      try {
        cached = JSON.parse(fs.readFileSync(CONFIG_FILE, "utf-8")) || {};
      } catch (error) {
        throw new Error(`${CONFIG_FILE} is not valid JSON: ${(error as Error).message}`);
      }
    }
  }
  return cached;
}

function setting(name: string): any {
  const value = frameworkSettings()[name];
  return value === null || value === "" ? undefined : value;
}

/** true / false from a setting (true, "True", "yes", "1"), else `otherwise`. */
function flag(name: string, otherwise: boolean): boolean {
  const value = setting(name);
  if (value === undefined) return otherwise;
  return ["true", "yes", "1", "on"].includes(String(value).trim().toLowerCase());
}

/** Headless unless headed: QE_BROWSER (one run's choice), else HEADLESS, else headless. */
export function headless(): boolean {
  const choice = (process.env.QE_BROWSER || "").trim().toLowerCase();
  if (choice) {
    if (choice !== "headed" && choice !== "headless") {
      throw new Error(`QE_BROWSER=${choice}: use 'headed' or 'headless'`);
    }
    return choice === "headless";
  }
  return flag("HEADLESS", true);
}

/** A time as Robot writes it ("30s", "1 min 30 s", "500 ms", "1.5"; a number alone is seconds) in milliseconds. */
export function timeMs(value: unknown): number | undefined {
  const text = String(value ?? "").trim().toLowerCase();
  if (!text) return undefined;
  const units: Record<string, number> = { ms: 1, millisecond: 1, milliseconds: 1, s: 1000, sec: 1000, second: 1000,
    seconds: 1000, m: 60000, min: 60000, mins: 60000, minute: 60000, minutes: 60000, h: 3600000, hour: 3600000,
    hours: 3600000 };
  const wrong = new Error(`TIMEOUT '${value}': use a time such as 30s, 1 min or 500ms`);
  if (!/^(\s*\d+(\.\d+)?\s*[a-z]*)+\s*$/.test(text)) throw wrong;
  let total = 0;
  for (const [, number, unit] of text.matchAll(/(\d+(?:\.\d+)?)\s*([a-z]*)/g)) {
    const factor = unit ? units[unit] : 1000;
    if (factor === undefined) throw wrong;
    total += Number(number) * factor;
  }
  return Math.round(total);
}

/** How long an action or a check waits: QE_TIMEOUT_MS, else TIMEOUT, else 20 s. */
export function timeoutMs(): number {
  if (process.env.QE_TIMEOUT_MS) return Number(process.env.QE_TIMEOUT_MS);
  return timeMs(setting("TIMEOUT")) ?? DEFAULT_TIMEOUT_MS;
}

/** chromium, firefox or webkit (BROWSER). */
export function browserName(): "chromium" | "firefox" | "webkit" {
  const name = String(setting("BROWSER") ?? "chromium").trim().toLowerCase();
  if (!BROWSERS.includes(name)) throw new Error(`BROWSER '${name}' in config.json: use ${BROWSERS.join(", ")}`);
  return name as "chromium" | "firefox" | "webkit";
}

/** The browser channel: QE_BROWSER_CHANNEL, else BROWSER_CHANNEL (a Chromium browser's only), else none. */
export function browserChannel(): string | undefined {
  const channel = (process.env.QE_BROWSER_CHANNEL || String(setting("BROWSER_CHANNEL") ?? "")).trim();
  return channel && browserName() === "chromium" ? channel : undefined;
}

function size(value: any, otherwise: { width: number; height: number }): { width: number; height: number } {
  return value && Number(value.width) > 0 && Number(value.height) > 0
    ? { width: Number(value.width), height: Number(value.height) } : otherwise;
}

/** Whether VIEWPORT is "maximized". */
export function maximized(): boolean {
  return String(setting("VIEWPORT") ?? "").trim().toLowerCase() === "maximized";
}

/**
 * The page's size: VIEWPORT {"width", "height"}; maximized - null, the page is the window (Chromium), else the
 * MAXIMIZED_SIZE; none - 1366 x 768.
 */
export function viewport(): { width: number; height: number } | null {
  if (maximized()) return browserName() === "chromium" ? null : size(setting("MAXIMIZED_SIZE"), DEFAULT_MAXIMIZED);
  return size(setting("VIEWPORT"), DEFAULT_VIEWPORT);
}

/** The browser's arguments: a maximized Chromium window (headless, which has no screen: a MAXIMIZED_SIZE one). */
export function launchArgs(): string[] {
  if (!maximized() || browserName() !== "chromium") return [];
  if (!headless()) return ["--start-maximized"];
  const window = size(setting("MAXIMIZED_SIZE"), DEFAULT_MAXIMIZED);
  return [`--window-size=${window.width},${window.height}`];
}

/** The browsers every test runs in, a Playwright project each: BROWSERS, else BROWSER alone. */
export function browsers(): ("chromium" | "firefox" | "webkit")[] {
  const listed = setting("BROWSERS");
  if (listed === undefined) return [browserName()];
  const names = (Array.isArray(listed) ? listed : String(listed).split(","))
    .map((name: unknown) => String(name).trim().toLowerCase()).filter((name: string) => name);
  const wrong = names.filter((name: string) => !BROWSERS.includes(name));
  if (wrong.length || !names.length) {
    throw new Error(`BROWSERS '${listed}' in config.json: use a list of ${BROWSERS.join(", ")}`);
  }
  return [...new Set(names)] as ("chromium" | "firefox" | "webkit")[];
}

/** A browser's channel: QE_BROWSER_CHANNEL, else BROWSER_CHANNEL - a Chromium browser's only. */
export function channelOf(name: string): string | undefined {
  const channel = (process.env.QE_BROWSER_CHANNEL || String(setting("BROWSER_CHANNEL") ?? "")).trim();
  return channel && name === "chromium" ? channel : undefined;
}

/** How many test files run side by side: QE_WORKERS, else WORKERS (a number or "50%"), else 1 - the application
 * under test is shared, so tests run side by side only when a setting says so. */
export function workers(): number | string {
  const value = String(process.env.QE_WORKERS || (setting("WORKERS") ?? "")).trim();
  if (!value) return 1;
  if (/^\d+%$/.test(value)) return value;
  if (/^\d+$/.test(value) && Number(value) > 0) return Number(value);
  throw new Error(`WORKERS '${value}' in config.json: use a number or a share such as 50%`);
}

/** The tests of one file side by side too (FULLY_PARALLEL). */
export function fullyParallel(): boolean {
  return flag("FULLY_PARALLEL", false);
}

/** How often a failed test runs again: CI_RETRIES in a CI pipeline (2), else RETRIES (0). */
export function retries(): number {
  const ci = Boolean(process.env.CI);
  const value = setting(ci ? "CI_RETRIES" : "RETRIES");
  if (value === undefined) return ci ? 2 : 0;
  const count = Number(value);
  if (!Number.isInteger(count) || count < 0) {
    throw new Error(`${ci ? "CI_RETRIES" : "RETRIES"} '${value}' in config.json: use a whole number`);
  }
  return count;
}

/** No screenshots at all (DISABLE_SCREENSHOTS). */
export function screenshotsDisabled(): boolean {
  return flag("DISABLE_SCREENSHOTS", false);
}

/** Playwright's screenshot of a failed test: the whole page, scrolled (SCREENSHOT_ON_FAILURE) unless screenshots are disabled. */
export function failureScreenshot(): { mode: "only-on-failure"; fullPage: true } | "off" {
  return flag("SCREENSHOT_ON_FAILURE", true) && !screenshotsDisabled() ? { mode: "only-on-failure", fullPage: true } : "off";
}

/** The data file format a test looks for first: "json" or "excel" (TEST_DATA_FORMAT). */
export function testDataFormat(): "json" | "excel" {
  return String(setting("TEST_DATA_FORMAT") ?? "excel").trim().toLowerCase() === "json" ? "json" : "excel";
}

/** What separates several values in one field (DATA_DELIMITER). */
export function dataDelimiter(): string {
  const value = frameworkSettings().DATA_DELIMITER;
  return typeof value === "string" && value ? value : ",";
}
