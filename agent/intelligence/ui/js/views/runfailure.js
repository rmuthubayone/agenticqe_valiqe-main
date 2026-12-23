// RUN-B: a run that failed in setup or clean-up, outside the test's steps, shows every step passed. The test's
// run_failure (the keyword and message the framework reported) is then shown as its own line under the steps.
// Pure: no page, no framework words beyond the shared failed-result words (failedwords.js).

import { isFailedResult } from "../failedwords.js";

// The failure to show as "failed outside the steps": the test's run_failure when it has one, the run did not pass,
// and no step row is failed. Otherwise null (a failed step row already says where).
export function outsideSteps(rows, test) {
  const failure = test && test.run_failure;
  if (!failure || (!failure.keyword && !failure.message)) return null;
  const result = String(test.run || test.status || "").toUpperCase();
  if (result === "PASS") return null;
  if ((rows || []).some((r) => isFailedResult(r.result))) return null;
  return failure;
}

// Plain words for the failure; the caller escapes them.
export function outsideStepsText(failure) {
  const where = failure.keyword ? ` in ${failure.keyword}` : "";
  return `Failed outside the steps${where}${failure.message ? `: ${failure.message}` : ""}`;
}
