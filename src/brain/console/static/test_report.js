// The result of a connection test: counts and fixed sentences only.

import { make, setText } from "./dom.js";
import { text } from "./format.js";

const CAUSES = new Map([
  ["timeout", "The source did not answer in time."],
  ["secret-unavailable", "The credential could not be read. Check that it is stored and approved."],
  ["fetch-refused", "The platform's network rules do not allow this address."],
  ["contract-violation", "The connector gave an answer that the platform does not accept."],
  ["connector-error", "The connector could not read the source. Check the settings and the "
    + "credential."],
]);

const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;

/** `{passed, text}` of a report. */
export function reportText(report) {
  if (report.passed === true) {
    const parts = [];
    if (Number.isInteger(report.collections)) {
      parts.push(`${count(report.collections, "collection")} found`);
    }
    if (Number.isInteger(report.sampled)) {
      const outcomes = report.outcomes ?? {};
      const readable = [outcomes.evidence, outcomes["evidence-public"]]
        .filter(Number.isInteger).reduce((sum, n) => sum + n, 0);
      parts.push(`${readable} of ${count(report.sampled, "sample item")} readable`);
    }
    return { passed: true,
      text: `Test passed${parts.length ? `: ${parts.join(", ")}` : ""}. Nothing was stored.` };
  }
  const code = report.failed_code;
  const cause = code === null || code === undefined ? "Some sampled items could not be read."
    : CAUSES.get(code) ?? text(code);
  return { passed: false, text: `Test failed. ${cause}` };
}

/** The place where a test's progress and result show, as a live region. */
export function reportBox() {
  const element = make("p", "report");
  element.setAttribute("role", "status");
  const put = (text, className) => { element.className = className; setText(element, text); };
  put("", "report");
  return {
    element,
    clear: () => put("", "report"),
    running: () => put("Testing. This can take two minutes.", "report is-neutral"),
    show(report) {
      const result = reportText(report);
      put(result.text, result.passed ? "report is-ok" : "report is-bad");
    },
  };
}
