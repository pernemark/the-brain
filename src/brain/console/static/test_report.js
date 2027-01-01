// The result of a connection test: counts and fixed sentences only.

import { make, setText } from "./dom.js";
import { inSentence, text } from "./format.js";

const CAUSES = new Map([
  ["timeout", "The source did not answer in time."],
  ["secret-unavailable", "The credential could not be read. Check that it is stored and approved."],
  ["fetch-refused", "The platform's network rules do not allow this address."],
  ["contract-violation", "The connector gave an answer that the platform does not accept."],
  ["connector-error", "The connector could not read the source. Check the settings and the "
    + "credential."],
  ["root-refused", "This deployment does not allow this folder: BRAIN_LOCAL_ROOTS."],
]);

/** The sentence of a code. The refused setting's name stands only where the report has one. */
function causeOf({ failed_code: code, failed_setting: setting }) {
  if (code === null || code === undefined) return "Some sampled items could not be read.";
  if (code !== "settings-refused") return CAUSES.get(code) ?? text(code);
  const named = typeof setting === "string" && setting !== "";
  return "The connector refuses the settings of this source"
    + (named ? `: look at ${inSentence(setting)}.` : ".");
}

const MOST = 5;

const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;

/** Highest count first, then by name in code-point order. */
function byCount([a, m], [b, n]) {
  if (m !== n) return n - m;
  const [left, right] = [a, b].map((name) => Array.from(name, (each) => each.codePointAt(0)));
  const place = left.findIndex((point, at) => point !== right[at]);
  return place < 0 ? left.length - right.length : left[place] - (right[place] ?? -1);
}

/** What a passed test says about refused entries, or "". The counts are per field, and an entry
 *  with two bad fields is in two of them: their sum is no number of entries. */
function refusedText(refused) {
  if (refused === null || typeof refused !== "object" || Array.isArray(refused)) return "";
  const counts = Object.entries(refused).filter(([, n]) => Number.isInteger(n) && n > 0)
    .sort(byCount).slice(0, MOST).map(([name, n]) => `${inSentence(name)} ${n}`);
  return counts.length === 0 ? ""
    : ` Some entries were refused and would not be synced (${counts.join(", ")}).`;
}

/** `{className, text}` of a report. */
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
    const refused = refusedText(report.refused);
    return { className: refused === "" ? "report is-ok" : "report is-neutral",
      text: `Test passed${parts.length ? `: ${parts.join(", ")}` : ""}.${refused}`
        + " Nothing was stored." };
  }
  return { className: "report is-bad", text: `Test failed. ${causeOf(report)}` };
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
      put(result.text, result.className);
    },
  };
}
