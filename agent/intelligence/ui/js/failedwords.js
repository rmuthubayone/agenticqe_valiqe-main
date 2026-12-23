// The words that mean a test or a step did not pass: the server's one list (qeip/job_result.py FAILED_RUNS), sent once
// in /api/session (failed_results). Every screen asks isFailedResult(word); none keeps a list of its own. Pure.

let words = [];

export const setFailedResults = (list) => { words = Array.isArray(list) ? list.map((w) => String(w).toUpperCase()) : []; };
export const isFailedResult = (word) => words.includes(String(word || "").toUpperCase());
