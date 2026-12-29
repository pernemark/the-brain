// What the server proposes for a request that waits (`docs/work/M13-25.md` decision 3): the changes
// of an `edit` with the review of the proposed settings, a collection, or an operator identity; and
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

/** The forms of `proposed`, by the `shows.proposed` of an action. */
export const FORMS = new Map([
  ["edit", (value) => has(value, EDIT) && value.changes.every((each) => KINDS.has(each.kind))],
  ["collection", (value) => has(value, {
    collection: orNull((each) => has(each, COLLECTION)), window_seconds: orNull(isCount),
  })],
  ["operator", (value) => has(value, { identity: (each) => has(each, IDENTITY) })],
]);

/** True when what is proposed is there, and whole. */
export const isWhole = (form, value) => value !== null && FORMS.get(form)(value)
  && !(value.changes_more > 0) && !(form === "collection" && value.collection === null);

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

// --- what became of it ----------------------------------------------------------------------------

const REFUSALS = new Map([
  ["not_listed", "This console does not list this name as an operator."],
  ["unknown", "There is no identity of this name."],
  ["disabled", "An identity of this name is disabled."],
  ["not_empty", "The identity holds principals or sources."],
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
  if (typeof report.changed !== "boolean") return null;
  if (report.changed) return "It was changed.";
  return "It was like that already. Nothing was changed.";
}
