// What the server proposes for a request that waits (`docs/work/M13-25.md` decision 3): the changes
// of an `edit` with the review of the proposed settings, a collection, an operator identity or a service
// identity; and
// the words for what became of such a step. Every value of a client or of a source is in a box.

import { person, scheduleParts } from "./client_text.js";
import { make, within } from "./dom.js";
import { settingsShown, stamp } from "./format.js";
import { accessPart, boxed, credentialsPart, placesPart, settingsPart } from "./review_box.js";

const TOO_MANY = "This request changes more than this page shows. Reject it, and make the change "
  + "in the form of the source.";
const NOT_COVERED = "The approval of the source does not cover the new settings. It has to be "
  + "approved again.";
const AFTER = "After that it cannot be undone.";
const KINDS = new Map([["added", "Added"], ["removed", "Removed"], ["changed", "Changed"]]);
const STATES = new Map([["enabled", "Enabled"], ["disabled", "Disabled"],
  ["absent", "There is no identity of this name"]]);

const SOURCE_STATES = new Map([["on", "on"], ["off", "switched off"], ["removed", "removed"]]);

const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const isText = (value) => typeof value === "string";
const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
const orNull = (check) => (value) => value === null || check(value);
const has = (value, checks) => isRecord(value)
  && Object.entries(checks).every(([key, check]) => Object.hasOwn(value, key) && check(value[key]));

const CHANGE = { where: isText, kind: isText, before: () => true, after: () => true };
const EDIT = {
  settings: isRecord, schedule: orNull(isText), reconcile_schedule: orNull(isText),
  review: isRecord, changes: (value) => Array.isArray(value) && value.every((each) =>
    has(each, CHANGE)), changes_more: isCount,
};
const COLLECTION = {
  external_id: isText, name: isText, state: (value) => value === "live" || value === "retired",
  retired_since: orNull(isText), items: isCount,
};
const IDENTITY = {
  name: isText, state: (value) => STATES.has(value), principals: isCount, sources: isCount,
  listed: (value) => typeof value === "boolean",
};
const isTexts = (value) => Array.isArray(value) && value.every(isText);
const SOURCE = { name: isText, state: (value) => SOURCE_STATES.has(value) };
const SIDE = { sources: isTexts, principals: isTexts };
// The principals are for a person here: a form without them is not whole.
const READING = {
  name: isText, state: (value) => STATES.has(value), current: (value) => typeof value === "boolean",
  principals: isTexts, principal_count: isCount,
  sources: (value) => Array.isArray(value) && value.every((each) => has(each, SOURCE)),
  adds: (value) => has(value, SIDE), takes: (value) => has(value, SIDE),
};

/** The forms of `proposed`, by the `shows.proposed` of an action. */
export const FORMS = new Map([
  ["edit", (value) => has(value, EDIT) && value.changes.every((each) => KINDS.has(each.kind))],
  ["collection", (value) => has(value, {
    collection: orNull((each) => has(each, COLLECTION)), window_seconds: orNull(isCount),
  })],
  ["operator", (value) => has(value, { identity: (each) => has(each, IDENTITY) })],
  ["reading", (value) => has(value, { reading: (each) => has(each, READING) })],
]);

/** True when what is proposed is there, and whole. */
export const isWhole = (form, value) => value !== null && FORMS.get(form)(value)
  && !(value.changes_more > 0) && !(form === "collection" && value.collection === null)
  && !(form === "reading" && !value.reading.current);

const line = (className, ...parts) => within(make("p", className), ...parts);
const card = (title, ...parts) => within(make("section", "card stack-small"), make("h2", "", title),
  ...parts);
function facts(rows) {
  const list = make("dl", "facts");
  for (const [name, value] of rows) {
    within(list, make("dt", "", name), within(make("dd"), ...value));
  }
  return list;
}

const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;
/** A time span, in the largest unit that says it exactly. */
function span(seconds) {
  for (const [size, unit] of [[86400, "day"], [3600, "hour"], [60, "minute"]]) {
    if (seconds > 0 && seconds % size === 0) return count(seconds / size, unit);
  }
  return count(seconds, "second");
}

const windowWords = (seconds) => (seconds === null
  ? "The purge deletes its stored copies for good when this deployment's retention window is over. "
    + "This console does not know that window, so it can be short."
  : `The purge deletes its stored copies for good after ${span(seconds)}. Until then it can be `
    + "taken back.");

// --- the changes of an edit ----------------------------------------------------------------------

function changeOf({ where, kind, before, after }) {
  const item = make("li", "place");
  within(item, line("", KINDS.get(kind) ?? "Changed", ": ", boxed(where)));
  if (kind !== "added") item.append(line("", "Before: ", boxed(before)));
  if (kind !== "removed") item.append(line("", "After: ", boxed(after)));
  return item;
}

/** The cards of an `edit`: what changes, and the review of the settings as they are proposed. */
export function editParts(type, proposed) {
  const changes = card("What changes");
  if (proposed.changes_more > 0) changes.append(line("is-alarm", TOO_MANY));
  changes.append(proposed.changes.length === 0 ? line("", "Nothing differs.")
    : within(make("ul", "places"), ...proposed.changes.map(changeOf)));
  changes.append(line("is-warning", NOT_COVERED));
  const { review, settings } = proposed;
  return [changes,
    card("Where the platform would read", placesPart(type, review)),
    card("Who could see it", accessPart(review)),
    card("Credentials it would use", credentialsPart(review)),
    card("All settings as proposed", facts([["Sync schedule", scheduleParts(proposed.schedule)],
      ["Reconcile schedule", scheduleParts(proposed.reconcile_schedule)]]),
    settingsPart(settings, settingsShown))];
}

// --- a collection and an operator identity -------------------------------------------------------

/** The card of `retire` or `reinstate`: the id in full, and what can be taken back. */
export function collectionPart(action, step, proposed) {
  const rows = [["Id of the collection", [boxed(step.collection)]]];
  const found = proposed?.collection ?? null;
  if (found !== null) {
    rows.push(["Name", [boxed(found.name)]],
      ["State", [found.state === "retired"
        ? `Retired since ${stamp(found.retired_since)} UTC` : "Not retired"]],
      ["Items", [String(found.items)]]);
  }
  const part = card("The collection", facts(rows));
  if (proposed !== null && found === null) {
    part.append(line("is-alarm", "This collection is not there any more."));
  }
  if (action === "retire" && proposed !== null) {
    part.append(line("is-warning", windowWords(proposed.window_seconds), " ", AFTER));
  }
  return part;
}

/** The card of an operator request: the name, and what stands stored of the identity. */
export function operatorPart(action, step, proposed) {
  const rows = [["Name", [person(step.name)]]];
  const found = proposed?.identity ?? null;
  if (found !== null) {
    rows.push(["State now", [STATES.get(found.state) ?? boxed(found.state)]],
      ["Holds", [`${count(found.principals, "principal")} and ${count(found.sources, "source")}`]],
      ["On this console's list of operators", [found.listed ? "Yes" : "No"]]);
  }
  const part = card("The operator identity", facts(rows));
  if (action === "operator_disable") {
    part.append(line("is-alarm", "This also ends every request that is queued or under way in the "
      + "name of ", person(step.name), ", whatever it is about."));
  }
  return part;
}

// --- a service identity --------------------------------------------------------------------------

const STALE = "This request no longer fits what the identity holds, or the identity may hold "
  + "nothing. Nobody can confirm it here. Reject it, and ask again.";
const SIGN_IN = "A caller signs in as this identity only with a line for it in the caller tokens "
  + "file of the deployment.";

const listed = (rows) => (rows.length === 0 ? line("", "None.")
  : within(make("ul", "places"), ...rows.map((each) => within(make("li", "place"), ...each))));
const sourceRows = (sources) => sources.map(({ name, state }) =>
  [boxed(name), state === "on" ? "" : ` (${SOURCE_STATES.get(state) ?? "unknown"})`]);
const boxedRows = (values) => values.map((value) => [boxed(value)]);

/** What one side of a set gives or takes, or nothing when the step changes no set of that kind. */
function side(title, { sources, principals }) {
  const rows = [...sources.map((each) => ["Source ", boxed(each)]),
    ...(principals ?? []).map((each) => ["Principal ", boxed(each)])];
  return rows.length === 0 ? [] : [make("h3", "", title), listed(rows)];
}

/** The card of a change of a service identity: what it holds, what is added and taken away. */
export function readingPart(action, step, proposed) {
  const found = proposed?.reading ?? null;
  const rows = [["Name", [person(step.name)]]];
  if (found !== null) {
    rows.push(["State now", [STATES.get(found.state) ?? boxed(found.state)]]);
  }
  const part = card("The service identity", facts(rows));
  if (found === null) return part;
  if (!found.current) part.append(line("is-alarm", STALE));
  part.append(make("h3", "", "Sources it holds now"), listed(sourceRows(found.sources)),
    make("h3", "", "Principals it holds now"),
    found.principals === null ? line("", `${count(found.principal_count, "principal")}.`)
      : listed(boxedRows(found.principals)));
  if (action.startsWith("identity_set_")) {
    const sides = [...side("This adds", found.adds), ...side("This takes away", found.takes)];
    part.append(...(sides.length > 0 ? sides : [line("", "Nothing differs.")]));
  }
  if (action === "identity_add" || action === "identity_enable") {
    part.append(line("secondary", SIGN_IN));
  }
  return part;
}

// --- what became of it ----------------------------------------------------------------------------

const REFUSALS = new Map([
  ["not_listed", "This console does not list this name as an operator."],
  ["unknown", "There is no identity of this name."],
  ["disabled", "An identity of this name is disabled."],
  ["not_empty", "The identity holds principals or sources."],
]);
const READING_REFUSALS = new Map([
  ["unknown", "There is no identity of this name."],
  ["operator", "This name is an operator's. It is given nothing to read."],
  ["exists", "An identity of this name is there, switched on or holding something."],
  ["changed", "What the identity holds was changed after the request."],
  ["removed", "A source of the request was removed."],
  ["no_source", "There is no source of one of these names."],
  ["invalid", "What was asked for does not fit a service identity."],
]);

/** The words for the report of a step of one of these actions, or null when it has none. */
export function reportOf(action, report) {
  if (!isRecord(report)) return null;
  if (action === "remove" && report.credentials_left === true) {
    return "A stored credential could not be deleted.";
  }
  if (action.startsWith("operator_") && REFUSALS.has(report.refused)) {
    return REFUSALS.get(report.refused);
  }
  if (action.startsWith("identity_") && READING_REFUSALS.has(report.refused)) {
    return READING_REFUSALS.get(report.refused);
  }
  if (typeof report.changed !== "boolean") return null;
  if (report.changed) return "It was changed.";
  return "It was like that already. Nothing was changed.";
}
