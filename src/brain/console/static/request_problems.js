// What this page does not know of a request, or cannot show whole (`docs/work/M13-19.md`
// decision 7). With one of these a request counts as not understood: a person must not confirm it
// here (M13-30).

import { validField, validId } from "./api.js";
import { person, unknown } from "./client_text.js";
import { make, within } from "./dom.js";
import { ACTIONS, entryOf, strangeKeys } from "./request_actions.js";
import { jobReport, proposedStrange, reportParts } from "./request_job_parts.js";
import { FORMS, isWhole } from "./request_proposed.js";
import { CODES, OUTCOMES, SINCE, STATES, WHY_NOT } from "./request_text.js";
import { boxed, problemsOf } from "./review_box.js";
import { knownState } from "./source_text.js";

const CHANNELS = new Map([["mcp", "over MCP"], ["console", "in the console"]]);
const UNREADABLE = "The server's answer about the credentials could not be read.";
const TOGETHER = ["credentials", "approve", "test", "enable"];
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
  // The actions that go together have one order, each once; every other one stands alone.
  const places = steps.map((step) => TOGETHER.indexOf(step?.action));
  if (steps.length > 1 && places.some((place, at) => place < 0 || place <= (places[at - 1] ?? -1))
      && steps.every((step) => ACTIONS.has(step?.action))) {
    found.push(line("The request names steps twice, or steps that do not go together in this "
      + "order."));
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
    const report = step.code === "error" ? null : jobReport(step.action, step.report);
    if (report !== null) found.push(...reportParts({ rows: [], strange: report.strange }));
  }
  return found;
}

const once = (values) => new Set(values).size === values.length;

/** The credentials say the same as `review`: the same names, each once, and which ones are of the
 *  console. */
const fits = ({ credentials, source_detail: { review } }) => Array.isArray(review.credentials)
  && review.credentials.length === credentials.length
  && once(credentials.map((each) => each.name))
  && once(credentials.map((each) => each.field).filter((field) => field !== null))
  && credentials.every((each, at) => each.name === review.credentials[at]?.name
    && (each.field !== null) === (review.credentials[at].use === "own")
    && (each.field !== null) === (each.stored !== null));

/** What the steps of this action name. */
const named = (steps, action, key) => steps
  .filter((step) => step?.action === action).flatMap((step) => step[key]);

/** The credentials that a step names and the settings do not have, and an `asked` that is not what
 *  the steps say. A step that is not known already counts, and then `asked` says nothing. */
function ofNames({ steps, credentials }) {
  const fields = named(steps, "credentials", "fields");
  const missing = [
    ...fields.filter((name) => !credentials.some((each) => each.field === name)),
    ...named(steps, "approve", "references")
      .filter((name) => !credentials.some((each) => each.name === name)),
  ].map((name) => within(make("p"),
    "The request names a credential that the settings do not have: ", boxed(name)));
  if (steps.some((step) => entryOf(step) === undefined)) return missing;
  return [...missing, ...credentials.filter((each) => each.asked !== fields.includes(each.field))
    .map((each) => within(make("p"),
      "The server does not say clearly whether this credential is to be entered: ",
      boxed(each.name)))];
}

/** `problemsOf` names the first unknown value of a kind. Nothing is left out here, so each entry of
 *  the review is asked about alone too, and what has a box, the value itself, is taken once. */
function ofReview({ connector_type: type, settings, review }) {
  const none = { addresses: [], access: [], credentials: [] };
  const alone = Object.keys(none).filter((key) => Array.isArray(review[key]))
    .flatMap((key) => review[key].map((each) => ({ ...review, ...none, [key]: [each] })));
  const found = problemsOf(type, settings, review);
  const told = new Set(found.map((each) => each.textContent));
  for (const each of alone.flatMap((one) => problemsOf(type, {}, one))) {
    if (each.querySelector(".client-text") !== null && !told.has(each.textContent)) {
      told.add(each.textContent);
      found.push(each);
    }
  }
  return found;
}

function ofSource(request) {
  const { source, source_detail: detail, why_not: why } = request;
  if (request.state !== "waiting" || source === null) return [];
  if (detail === null) {
    const unread = request.settings_digest === null && request.steps[0]?.action === "remove";
    return unread || source.state === "removed" || why === "unreadable" || why === "asker_off" ? []
      : [line("The server gave no settings for a request that waits.")];
  }
  const found = request.credentials.filter((each) => !SINCE.has(each.settings_since))
    .map((each) => unknown("approval of a credential", boxed(each.settings_since)));
  if (!knownState(source.state)) found.push(unknown("state of a source", boxed(source.state)));
  // What a credential is stored under: with another form nothing could be sent.
  if (!validId(source.id)) found.push(unknown("id of a source", boxed(source.id)));
  for (const { asked: wanted, field } of request.credentials) {
    if (wanted && !validField(field)) found.push(unknown("name of a credential", boxed(field)));
  }
  const proposed = proposalOf(request);
  if (proposed !== null && entryOf(request.steps[0])?.shows.proposed === "edit") {
    found.push(...ofReview({ ...detail, ...proposed }));
  }
  return [...found, ...(fits(request) ? ofNames(request) : [line(UNREADABLE)]),
    ...ofReview(detail)];
}

/** The form that `proposed` of this request has to have, or undefined when it has none. */
const formOf = ({ steps }) => (steps.length === 1 ? entryOf(steps[0])?.shows.proposed : undefined);

/** `proposed` when it has the form of its action, else null: nothing else is drawn from it. */
export function proposalOf(request) {
  const form = formOf(request);
  return form !== undefined && request.proposed !== null && FORMS.get(form)(request.proposed)
    ? request.proposed : null;
}

/** Whether the server says two things about whether this can be confirmed. It can only be when the
 *  source has the settings that the request is about: then both have the same digest, or none. */
function unclear(request) {
  const { state, source, steps, confirmable, why_not: why, asker_off: off } = request;
  if (confirmable !== (why === null)) return true;
  if (state !== "waiting") return confirmable;
  const digest = request.source_detail?.settings_digest ?? null;
  if (confirmable && (digest !== request.settings_digest || digest === "")) return true;
  // The state in which a source was shown goes with the confirmation: none only without a source.
  const { source_state: shown } = request;
  if (confirmable && ((source === null) !== (shown === null) || shown === "")) return true;
  const form = formOf(request);
  if (confirmable && form !== undefined && !isWhole(form, proposalOf(request))) return true;
  return off !== (why === "asker_off") || (confirmable && (source === null
    ? steps.some((step) => entryOf(step)?.source) : source.state === "removed"));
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
  if (unclear(request)) {
    found.push(line("The server does not say clearly whether this can be confirmed."));
  }
  // What the server proposes for an action that has no form here the page cannot explain.
  if (proposed !== null && proposalOf(request) === null) {
    found.push(unknown("change", boxed(proposed)));
  }
  if (Object.hasOwn(proposed ?? {}, "changes_more") && proposed.changes_more !== 0) {
    found.push(line("There are more changes than are shown."));
  }
  return [...found, ...proposedStrange(request), ...ofSteps(request.steps), ...ofResult(request.result), ...ofSource(request)];
}
