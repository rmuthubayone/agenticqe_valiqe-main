/*
 * selfheal for cucumber.js with Playwright (SH-13): a support file the
 * project's cucumber config requires next to its own steps. Each scenario is
 * a test, each Gherkin step running is the evidence of what its element is,
 * and what selfheal did is attached to the scenario's report.
 *
 *   // cucumber.js (the project's config)
 *   module.exports = { default: { require: ["<selfheal>/adapters/playwright/js/cucumber.js", "features/steps/*.js"] } };
 *
 * The project's own steps launch Playwright as they do today (chromium.launch(), newContext(), newPage()); the
 * browser must be closed in an AfterAll hook (selfheal ends its run then). Settings as for Playwright Test:
 * SELFHEAL_PYTHON, SELFHEAL_OUTPUT, SELFHEAL_CONFIG, SELFHEAL_MODE.
 */

"use strict";

const path = require("path");
const { createRequire } = require("module");
const register = require("./register.js");

// The project's cucumber (the one running its steps), not one found from here.
const cucumber = createRequire(path.join(process.cwd(), "noop.js"))("@cucumber/cucumber");
const { Before, After, BeforeStep, AfterStep, AfterAll } = cucumber;

let current = null;
register.useTestInfo(() => current);
register.install(true);

Before(function ({ pickle, gherkinDocument, testCaseStartedId }) {
  const feature = (gherkinDocument && gherkinDocument.feature && gherkinDocument.feature.name) || "";
  current = {
    testId: `${pickle.id}:${testCaseStartedId || ""}`, retry: 0, config: { rootDir: process.cwd() },
    file: path.resolve(pickle.uri), titlePath: [feature, pickle.name], annotations: [], status: undefined,
    expectedStatus: "passed", error: null, gherkin: null, steps: pickle.steps || [],
  };
});

/** The feature file's step a pickle step comes from: {keyword, line}. */
function astStep(gherkinDocument, id) {
  const look = (children) => {
    for (const child of children || []) {
      const block = child.scenario || child.background;
      for (const step of (block && block.steps) || []) if (step.id === id) return step;
      if (child.rule) {
        const found = look(child.rule.children);
        if (found) return found;
      }
    }
    return null;
  };
  return look(gherkinDocument && gherkinDocument.feature && gherkinDocument.feature.children);
}

BeforeStep(function ({ pickleStep, gherkinDocument }) {
  if (!current) return;
  const step = astStep(gherkinDocument, (pickleStep.astNodeIds || [])[0]);
  current.gherkin = { text: `${step ? step.keyword.trim() + " " : ""}${pickleStep.text}`,
                      keyword: step ? step.keyword.trim() : "", feature: current.file,
                      line: step && step.location ? step.location.line : null };
});

AfterStep(function () {
  if (current) current.gherkin = null;
});

After(async function ({ result }) {
  if (!current) return;
  const status = String((result && result.status) || "").toUpperCase();
  current.status = status === "PASSED" ? "passed" : status === "SKIPPED" ? "skipped" : "failed";
  current.error = result && result.message ? { message: result.message } : null;
  await register.endTest();
  const notes = current.annotations.filter((a) => a.type === "selfheal").map((a) => a.description);
  if (notes.length && typeof this.attach === "function") await this.attach(`selfheal:\n${notes.join("\n")}`, "text/plain");
  current = null;
});

AfterAll(async function () {
  await register.finish();
});
