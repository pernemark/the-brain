// The parts of the view of one request, in the order in which a person has to read them
// (`docs/work/M13-19.md` decisions 3, 6 and 8). Every part is there; an empty one says so.

import { validId } from "./api.js";
import { measured, person, scheduleParts, unknown } from "./client_text.js";
import { link, make, setText, within } from "./dom.js";
import { knownType, settingsShown, stamp, typeLabel } from "./format.js";
import { ACTIONS, entryOf, stopOf, strangeKeys } from "./request_actions.js";
import { jobPart, jobReport, reportParts } from "./request_job_parts.js";
import { asked, problemsIn, proposalOf } from "./request_problems.js";
import {
  collectionPart, editParts, operatorPart, readingPart, reportOf,
} from "./request_proposed.js";
import { CODES, OUTCOMES, SINCE, STORED_NOW, WHY_NOT, askerSentence, distance, leftBehind,
  stateSentence, stopSentence } from "./request_text.js";
import { accessPart, boxed, credentialWords, placesPart, settingsPart } from "./review_box.js";
import { knownState, stateLabel } from "./source_text.js";
import { reportText } from "./test_report.js";

const WAITS_ONLY = "The settings are shown only while a request waits.";
const NO_SOURCE = "This request concerns no source.";
const UNCONFIRMED = "No person has confirmed these settings yet.";

const WARNING = "is-warning has-sign";

const line = (className, ...parts) => within(make("p", className), ...parts);
/** A sentence of request_text.js as nodes. */
const said = (parts) =>
  parts.map((part) => (typeof part === "string" ? part : person(part.person)));
const card = (title, ...parts) => within(make("section", "card stack-small"), make("h2", "", title),
  ...parts);
const sourceLink = (source) => (validId(source.id)
  ? link("source-link", "Open the source", `#/sources/${source.id}`) : "");

function facts(rows) {
  const list = make("dl", "facts");
  for (const [name, value] of rows) {
    within(list, make("dt", "", name), within(make("dd"), ...value));
  }
  return list;
}
const schedules = (detail) => [["Sync schedule", scheduleParts(detail.schedule)],
  ["Reconcile schedule", scheduleParts(detail.reconcile_schedule)]];

// --- what is asked for ---------------------------------------------------------------------------

/** What the review says of the use of a credential. A use that the page does not know stands above
 *  everything (request_problems.js); here it says that something is missing. */
function useOf(each, review) {
  const words = credentialWords(each, review);
  return words.length > 0 ? words : [line(WARNING, "This page cannot say how it is used.")];
}

function whoSees(review) {
  const part = accessPart(review);
  if (part.childElementCount === 0) part.append(line(WARNING, "This page cannot say who it is."));
  return part;
}

/** What a step names; for a file of the deployment, where it would go. */
function names(step, key, uses, review) {
  const list = make("ul", "places");
  for (const name of step[key]) {
    const item = within(make("li", "place"), line("", "Credential: ", boxed(name)));
    if (uses && review !== undefined) {
      const found = review.credentials?.find?.((each) => each?.name === name);
      if (found === undefined) item.append(line(WARNING, "It is not among the credentials below."));
      else if (found.use !== "own") item.append(...useOf(found, review));
    }
    list.append(item);
  }
  return list;
}

/** A sentence of request_jobs.js as nodes. */
const nodes = (sentence) => [sentence].flat().map((part) =>
  (typeof part === "string" ? part : make("strong", "", part.strong)));

function stepOf(step, detail, proposed) {
  const item = make("li", "step");
  const entry = entryOf(step);
  if (entry === undefined) {
    if (!ACTIONS.has(step?.action)) item.append(unknown("action", boxed(step?.action ?? step)));
    return within(item, line("", "As it was asked: ", boxed(step)));
  }
  const { names: key, uses, schedules: times, access } = entry.shows;
  within(item, make("h3", "", entry.name), line("", ...nodes(entry.sentence(step, proposed, detail))));
  if (key !== undefined) item.append(names(step, key, uses, detail?.review));
  if (times && detail !== null) item.append(facts(schedules(detail)));
  if (access && detail !== null) item.append(whoSees(detail.review));
  for (const strange of strangeKeys(step)) {
    item.append(unknown("part of a step", boxed(strange), ": ", boxed(step[strange])));
  }
  return item;
}

function whatPart(request) {
  const { source, source_detail: detail, steps } = request;
  const proposed = proposalOf(request);
  const list = within(make("ol", "steps"),
    ...steps.map((step) => stepOf(step, detail, proposed)));
  const part = card("What is asked for", list);
  if (steps.length > 1) {
    part.append(line("", "These steps are done one after the other. The first that does not work "
      + "ends the request, and what was done before it stays done."));
  }
  const rows = [["Asked", [...asked(request).slice(1), ` at ${stamp(request.asked_at)} UTC`]]];
  if (source !== null) {
    const type = source.connector_type;
    rows.unshift(["Name", [boxed(source.name)]],
      ["Type", knownType(type) ? [typeLabel(type)] : [boxed(type)]]);
  }
  if (detail !== null) {
    rows.splice(2, 0, ["State of the source",
      [knownState(source.state) ? stateLabel(source.state) : boxed(source.state)]]);
  }
  if (detail !== null && !steps.some((step) => entryOf(step)?.shows.schedules)) {
    rows.push(...schedules(detail));
  }
  return within(part, facts(rows));
}

// --- the source ----------------------------------------------------------------------------------

function credentialOf(each, review, mine) {
  const words = [];
  const say = (className, text) => words.push(line(className, text));
  const own = each.stored === true && mine(each);
  if (each.field === null) say("", "A credential that this deployment already has.");
  else if (own) say("", STORED_NOW);
  else if (each.stored === true) say("", `Stored since ${stamp(each.stored_at)} UTC.`);
  else if (each.asked) say("", "To be entered.");
  else say(WARNING, "Not stored, and this request does not ask for it.");
  if (each.field !== null && each.stored === true && !own) {
    const since = SINCE.get(each.settings_since);
    if (since) say(since.warns ? WARNING : "", since.text);
  }
  if (!SINCE.has(each.settings_since)) {
    words.push(unknown("approval of a credential", boxed(each.settings_since)));
  }
  const use = review.credentials?.find?.((other) => other?.name === each.name);
  if (use && use.use !== "own") words.push(...useOf(use, review));
  return within(make("li", "place"), line("", "Credential: ", boxed(each.name)), ...words);
}

function credentialsPart({ credentials, source_detail: { review } }, mine) {
  if (credentials.length === 0) return line("", "The settings name no credential.");
  const list = within(make("ul", "places"),
    ...credentials.map((each) => credentialOf(each, review, mine)));
  return review.credentials_more > 0 ? within(make("div", "stack-small"), list,
    line("is-alarm", `${review.credentials_more} more credentials are not shown.`)) : list;
}

/** Why there is nothing of the source to see, or null when there is. */
function withoutSettings({ state, source, source_detail: detail, why_not: why }) {
  if (source === null) return NO_SOURCE;
  if (state !== "waiting") return WAITS_ONLY;
  if (source.state === "removed") return WHY_NOT.get("removed");
  if (detail !== null) return null;
  // A removal of such a source can be confirmed all the same.
  return why === null ? "The source's settings cannot be read, so they cannot be shown."
    : WHY_NOT.get("unreadable");
}

/** The card of a collection or an identity, or none. */
function targetParts(request, now) {
  const [step] = request.steps;
  const form = entryOf(step)?.shows.proposed;
  if (["purge", "repair", "revisions"].includes(form)) {
    const proposed = proposalOf(request);
    return proposed === null ? [] : [jobPart(form, proposed, now)];
  }
  if (form === "collection") return [collectionPart(step.action, step, proposalOf(request))];
  if (form === "operator") return [operatorPart(step.action, step, proposalOf(request))];
  return form === "reading" ? [readingPart(step.action, step, proposalOf(request))] : [];
}

function sourceParts(request, mine, now) {
  const { source, source_detail: detail } = request;
  const target = targetParts(request, now);
  const none = withoutSettings(request);
  if (none !== null) {
    return [...target,
      card("The source", line("", none, " ", source === null ? "" : sourceLink(source)))];
  }
  const { connector_type: type, review, settings } = detail;
  const proposed = proposalOf(request);
  if (entryOf(request.steps[0])?.shows.proposed === "edit" && proposed !== null) {
    return editParts(type, proposed);
  }
  if (target.length > 0) return target;
  const where = card("Where the platform reads", placesPart(type, review));
  if (detail.unconfirmed) where.prepend(make("p", "unconfirmed", UNCONFIRMED));
  return [where, card("Who can see it", whoSees(review)),
    card("Credentials", credentialsPart(request, mine)),
    card("All settings", settingsPart(settings, settingsShown))];
}

// --- the state -----------------------------------------------------------------------------------

function outcomes(request) {
  const steps = request.result?.steps ?? [];
  if (steps.length === 0) return [];
  const list = make("ol", "outcomes");
  for (const { action, outcome, code, report } of steps) {
    const name = ACTIONS.has(action) ? ACTIONS.get(action).name : boxed(action);
    const item = make("li");
    if (OUTCOMES.has(outcome)) {
      item.append(line(outcome === "unknown" ? WARNING : "", name, `: ${OUTCOMES.get(outcome)}`,
        outcome === "unknown" && request.source !== null ? ". Look at the source." : "."));
    } else {
      item.append(line("", name), unknown("outcome", boxed(outcome)));
    }
    if (code !== null && !CODES.has(code)) item.append(unknown("reason of a step", boxed(code)));
    else if (code !== null && code !== request.failed_code) item.append(line("", CODES.get(code)));
    if (report !== null && action === "test" && code !== "error") {
      const result = reportText(report);
      item.append(line(result.className, result.text));
    } else if (report !== null) {
      const job = code === "error" ? null : jobReport(action, report);
      const said = code === "error" || job !== null ? null : reportOf(action, report);
      if (job !== null) item.append(...reportParts(job));
      else item.append(said === null ? line("", "Report: ", boxed(report)) : line("", said));
    }
    list.append(item);
  }
  const some = request.state !== "done" && steps.some((step) => step.outcome === "done");
  return some ? [list, line("", "What was done before stays done.")] : [list];
}

function stopParts(request) {
  const always = stopSentence(request);
  if (always === null) return [];
  const own = stopOf(request);
  const parts = own === null ? []
    : [`${own.text} `, ...(own.link ? [sourceLink(request.source), " "] : [])];
  const besides = request.steps.map((step) => entryOf(step)?.besides).filter(Boolean);
  return [line("", "To stop it: ", ...parts, ...said(always)),
    ...besides.map((text) => line("", text))];
}

/** The state, with `update(answer)` for what changes while the state is the same: how far away a
 *  time is, and how to stop it, which hangs on the state of the source. */
function statePart(request) {
  const away = make("span");
  const sentence = stateSentence(request);
  const part = card("State", sentence === null ? unknown("state", boxed(request.state))
    : line("sync-line", ...said(sentence), away));
  if (request.state === "failed" && !CODES.has(request.failed_code)) {
    part.append(unknown("reason why it did not work", boxed(request.failed_code)));
  }
  part.append(...outcomes(request));
  const left = leftBehind(request);
  if (left !== null) part.append(line("", left));
  const off = askerSentence(request);
  if (off !== null) part.append(line("is-warning", ...said(off)));
  const stop = make("div", "stack-small");
  part.append(stop);
  if (request.source !== null) part.append(line("", sourceLink(request.source)));
  let state = null;
  return {
    element: part,
    update(answer) {
      setText(away, distance(answer.request, answer.now));
      const now = answer.request.source?.state ?? "";
      if (now === state) return;
      state = now;
      stop.replaceChildren(...stopParts(answer.request));
      measured(stop);
    },
  };
}

/** What stands above everything: why it cannot be confirmed, and what the page does not know. */
function abovePart(request) {
  const waits = request.state === "waiting";
  const why = waits ? WHY_NOT.get(request.why_not) : undefined;
  const problems = problemsIn(request);
  if (why === undefined && problems.length === 0) return [];
  const part = make("section", "card stack-small request-above");
  if (why !== undefined) part.append(line("is-alarm", why));
  if (problems.length > 0) {
    part.append(within(make("div", "is-alarm stack-small not-understood"), ...problems,
      waits ? make("p", "", "So this request cannot be confirmed here.") : ""));
  }
  return [part];
}

/** `{elements, update(answer)}` of a request. `now` is the time of the answer. `mine(credential)` says whether the open view stored
 *  it itself for these settings: the server cannot know for which ones it was entered. */
export function requestParts(request, mine, now) {
  const state = statePart(request);
  return {
    elements: [...abovePart(request), whatPart(request), ...sourceParts(request, mine, now),
      state.element]
      .map(measured),
    update: state.update,
  };
}
