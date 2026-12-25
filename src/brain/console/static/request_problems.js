// What this page does not know of a request, or cannot show whole (`docs/work/M13-19.md`
// decision 7). With one of these a request counts as not understood: a person must not confirm it
// here (M13-30).

import { person, unknown } from "./client_text.js";
import { make } from "./dom.js";
import { ACTIONS, entryOf, strangeKeys } from "./request_actions.js";
import { CODES, OUTCOMES, SINCE, STATES, WHY_NOT } from "./request_text.js";
import { boxed, problemsOf } from "./review_box.js";

const CHANNELS = new Map([["mcp", "over MCP"], ["console", "in the console"]]);
const line = (text) => make("p", "", text);

/** Who asked, over which channel. */
export const asked = (request) => ["Asked ",
  ...(CHANNELS.has(request.channel) ? [CHANNELS.get(request.channel)]
    : ["over ", boxed(request.channel)]),
  " by ", person(request.asked_by)];

function ofSteps(steps) {
  const found = [];
  if (steps.length === 0) found.push(line("The request names nothing that it asks for."));
  for (const step of steps) {
    const action = step?.action;
    if (!ACTIONS.has(action)) found.push(unknown("action", boxed(action ?? step)));
    else if (entryOf(step) === undefined) found.push(unknown("form of a step", boxed(step)));
    else for (const key of strangeKeys(step)) found.push(unknown("part of a step", boxed(key)));
  }
  return found;
}

function ofResult(result) {
  const found = [];
  for (const step of result?.steps ?? []) {
    if (!OUTCOMES.has(step.outcome)) found.push(unknown("outcome", boxed(step.outcome)));
    if (step.code !== null && !CODES.has(step.code)) {
      found.push(unknown("reason of a step", boxed(step.code)));
    }
  }
  return found;
}

/** The credentials say the same as `review`: the same names, and which ones are of the console. */
const fits = ({ credentials, source_detail: { review } }) => Array.isArray(review.credentials)
  && review.credentials.length === credentials.length
  && credentials.every((each, at) => each.name === review.credentials[at]?.name
    && (each.field !== null) === (review.credentials[at].use === "own")
    && (each.field !== null) === (each.stored !== null));

function ofSource(request) {
  const { source, source_detail: detail, why_not: why } = request;
  if (request.state !== "waiting" || source === null) return [];
  if (detail === null) {
    return source.state === "removed" || why === "unreadable" || why === "asker_off" ? []
      : [line("The server gave no settings for a request that waits.")];
  }
  const found = request.credentials.filter((each) => !SINCE.has(each.settings_since))
    .map((each) => unknown("approval of a credential", boxed(each.settings_since)));
  if (!fits(request)) {
    found.push(line("The server's answer about the credentials could not be read."));
  }
  return [...found, ...problemsOf(detail.connector_type, detail.settings, detail.review)];
}

/** One paragraph for each thing that is not known or not shown; none when a person has everything
 *  before him. */
export function problemsIn(request) {
  const { state, channel, why_not: why, failed_code: code, proposed } = request;
  const found = [];
  if (!STATES.has(state)) found.push(unknown("state", boxed(state)));
  if (!CHANNELS.has(channel)) found.push(unknown("way to ask", boxed(channel)));
  if (state === "failed" && !CODES.has(code)) {
    found.push(unknown("reason why it did not work", boxed(code)));
  }
  if (state === "waiting" && why !== null && !WHY_NOT.has(why)) {
    found.push(unknown("reason why it cannot be confirmed", boxed(why)));
  }
  if (request.confirmable !== (why === null)) {
    found.push(line("The server does not say clearly whether this can be confirmed."));
  }
  if (Object.hasOwn(proposed ?? {}, "changes_more") && proposed.changes_more !== 0) {
    found.push(line("There are more changes than are shown."));
  }
  return [...found, ...ofSteps(request.steps), ...ofResult(request.result), ...ofSource(request)];
}
