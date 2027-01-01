// What a request can ask for: one entry for each action (`docs/work/M13-19.md` decision 6). Pure.
// An action without an entry is one that this page does not know, and so is a key of a step that
// its entry does not name.
//
// Each entry has:
//   name      what the list and the outcome call it;
//   keys      the further keys of its step, each with the check of its value;
//   sentence  what it does, from its step, in the page's words alone; `enable` also looks at the
//             sync schedule of the source on the screen;
//   shows     what stands under the sentence: `names` (a key of the step), the credentials'
//             `uses`, the `schedules`, who will see the content (`access`), and `proposed`, the
//             form of what the server proposes (request_proposed.js);
//   by        "console" when this process carries it out, which looks at the list of operators
//             and at the switch; the worker and the runner do not know the list;
//   source    true when it is about a source, so that a request without one makes no sense;
//   does      what a confirmation lets happen, as a part of the sentence "This ...", from the
//             actions before it;
//   besides   what is said of it beside how it is stopped, or nothing;
//   confirm   how a person confirms it: by a "click", or by a "hold" for what cannot be undone;
//             nothing for what nobody has to confirm;
//   keeps     true when a confirmation does not confirm the settings of the source;
//   stop      how it is stopped once a person has confirmed it, by the state of its source, or
//             null on purpose: `{ text, link }`, `link` for a link to the source.

import { JOBS } from "./request_jobs.js";

/** Names, each once. */
const isNames = (value) => Array.isArray(value) && value.length > 0
  && value.every((each) => typeof each === "string") && new Set(value).size === value.length;
const isPositive = (value) => Number.isSafeInteger(value) && value > 0;

const isText = (value) => typeof value === "string";

/** What reads the source. `schedule` is its sync schedule on the screen, null for none; undefined
 * when the page does not have it, as for a request that no longer waits: neither is claimed. */
function readBy(schedule) {
  if (schedule === undefined) {
    return "With a sync schedule it is read by that schedule; without one it is read only when "
      + "somebody starts a sync.";
  }
  if (schedule === null) {
    return "It has no sync schedule: it is read only when somebody starts a sync.";
  }
  return "If it was never read, its first sync starts shortly; from then on it is read by its "
    + "schedule.";
}
/** A whole set, each once. It may be empty: then nothing of the kind is left. */
const isSet = (value) => Array.isArray(value) && value.every(isText)
  && new Set(value).size === value.length;
const isScheduled = (value) => value === null || isText(value);
const isSettings = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const stops = (text, ...states) => Object.fromEntries(states.map((state) => [state, { text }]));
const OF_A_SOURCE = ["on", "off", "draft"];

const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;
const lasting = (seconds) => (seconds % 60 === 0 ? count(seconds / 60, "minute")
  : count(seconds, "second"));

const TAKE_AWAY = { text: "Take the approval of the source away. The guide has the command." };
const COMMAND = {
  text: "Run the command 'onboard disable' for this source. It is off already, but the command "
    + "ends the request too. The switch on this page can only switch it on.",
};

export const ACTIONS = new Map([
  ["credentials", {
    name: "Enter credentials",
    keys: { fields: isNames },
    sentence: () => "Use the credentials that you enter below.",
    shows: { names: "fields" },
    by: "console",
    source: true,
    does: () => "enters the credentials",
    confirm: "click",
    stop: null,
  }],
  ["approve", {
    name: "Approve credentials",
    keys: { references: isNames },
    sentence: () => "Let this source use these credentials, and send them to the addresses below:",
    shows: { names: "references", uses: true },
    by: "console",
    source: true,
    does: (before) => (before.includes("credentials") ? "lets the source use them"
      : "lets the source use its credentials"),
    confirm: "click",
    stop: { on: TAKE_AWAY, off: TAKE_AWAY, draft: TAKE_AWAY },
  }],
  ["test", {
    name: "Test the connection",
    keys: { sample: isPositive, timeout_seconds: isPositive },
    sentence: (step) => "Connect once to the addresses below with these credentials, for at most "
      + `${lasting(step.timeout_seconds)}, and look at up to ${count(step.sample, "item")}. `
      + "Nothing is stored.",
    shows: {},
    by: "console",
    source: true,
    does: () => "tests the connection",
    confirm: "click",
    stop: null,
  }],
  ["enable", {
    name: "Switch on",
    keys: {},
    sentence: (step, proposed, detail) => `Switch the source on. ${readBy(detail?.schedule)} `
      + "What is read can be found by everybody who may see it.",
    shows: { schedules: true, access: true },
    by: "console",
    source: true,
    does: (before) => (before.includes("approve") ? "switches it on" : "switches the source on"),
    confirm: "click",
    stop: { on: { text: "Switch the source off.", link: true }, off: COMMAND, draft: COMMAND },
  }],
  ["edit", {
    name: "Change settings",
    keys: { settings: isSettings, schedule: isScheduled, reconcile_schedule: isScheduled },
    sentence: () => "Change the settings of the source as shown below.",
    shows: { proposed: "edit" },
    by: "console",
    source: true,
    keeps: true,
    does: () => "changes the settings of the source",
    confirm: "click",
    stop: stops("Save other settings for the source yourself. The request then finds that they "
      + "have changed, and does nothing.", ...OF_A_SOURCE),
  }],
  ["remove", {
    name: "Remove a source",
    keys: {},
    sentence: () => "Remove the source. Its content is hidden at once and its stored credential is "
      + "deleted. Stored copies stay until the retention purge. The name stays taken. This cannot "
      + "be undone.",
    shows: {},
    by: "console",
    source: true,
    keeps: true,
    does: () => "removes the source for good",
    confirm: "hold",
    stop: null,
  }],
  ["retire", {
    name: "Retire a collection",
    keys: { collection: isText },
    sentence: () => "Retire this collection. Its content is hidden at once.",
    shows: { proposed: "collection" },
    by: "console",
    source: true,
    keeps: true,
    does: () => "retires the collection",
    confirm: "hold",
    stop: stops("It can be taken back: reinstate the collection, before the purge has deleted its "
      + "copies.", ...OF_A_SOURCE),
  }],
  ["reinstate", {
    name: "Take a collection back",
    keys: { collection: isText },
    sentence: () => "Take this collection back. Its content can be found again. What the purge has "
      + "deleted does not come back by it.",
    shows: { proposed: "collection" },
    by: "console",
    source: true,
    keeps: true,
    does: () => "takes the collection back",
    confirm: "click",
    stop: stops("Retire the collection.", ...OF_A_SOURCE),
  }],
  ["operator_add", {
    name: "Add an operator",
    keys: { name: isText },
    sentence: () => "Add an operator identity with this name. From then on it may act as an "
      + "operator of this platform. It reads nothing through the read API.",
    shows: { proposed: "operator" },
    by: "console",
    source: false,
    does: () => "adds the operator",
    confirm: "click",
    stop: stops("Disable that identity.", ""),
  }],
  ["operator_enable", {
    name: "Allow an operator",
    keys: { name: isText },
    sentence: () => "Allow this operator identity again. From then on it may act as an operator of "
      + "this platform.",
    shows: { proposed: "operator" },
    by: "console",
    source: false,
    does: () => "allows the operator",
    confirm: "click",
    stop: stops("Disable that identity.", ""),
  }],
  ["operator_disable", {
    name: "Block an operator",
    keys: { name: isText },
    sentence: () => "Block this operator identity. From then on it may do nothing as an operator.",
    shows: { proposed: "operator" },
    by: "console",
    source: false,
    does: () => "blocks the operator",
    confirm: "hold",
    stop: null,
  }],
]);

// The service identities that read content (`docs/work/M12-85.md`): what a person confirms stands
// in the card of the identity, with what it adds and takes away.
const reading = (entry) => ({
  shows: { proposed: "reading" },
  by: "console",
  source: false,
  confirm: "click",
  stop: stops("Disable that service identity.", ""),
  ...entry,
});
for (const [action, entry] of [
  ["identity_add", {
    name: "Add a service identity",
    keys: { name: isText },
    sentence: () => "Add a service identity, switched off and holding nothing. It reads nothing "
      + "until a person switches it on.",
    does: () => "adds the service identity",
  }],
  ["identity_enable", {
    name: "Switch a service identity on",
    keys: { name: isText, expected_digest: isText },
    sentence: () => "Switch this service identity on. From then on it reads what it holds below.",
    does: () => "switches the service identity on",
  }],
  ["identity_set_sources", {
    name: "Change the sources of a service identity",
    keys: { name: isText, expected_digest: isText, sources: isSet },
    sentence: () => "Let this service identity read the sources below, and no others.",
    does: () => "changes which sources the identity reads",
  }],
  ["identity_set_principals", {
    name: "Change the principals of a service identity",
    keys: { name: isText, expected_digest: isText, principals: isSet },
    sentence: () => "Let this service identity act as the principals below, and no others.",
    does: () => "changes which principals the identity holds",
  }],
]) ACTIONS.set(action, reading(entry));

// The index, the purge and the bucket (`docs/work/M13-33.md`).
for (const [action, entry] of JOBS) ACTIONS.set(action, entry);

/** The entry of a step whose action and values are known, else undefined. */
export function entryOf(step) {
  const entry = ACTIONS.get(step?.action);
  const fits = entry !== undefined
    && Object.entries(entry.keys).every(([key, check]) => check(step[key]));
  return fits ? entry : undefined;
}

/** The keys of a step with an entry that this page has no words for. */
export const strangeKeys = (step) => Object.keys(step).filter((key) =>
  key !== "action" && !Object.hasOwn(ACTIONS.get(step.action).keys, key));

const each = (request) => request.steps.map((step) => ACTIONS.get(step?.action));

/** How to stop what the last of the steps that can be stopped does, or null. */
export function stopOf(request) {
  const stop = each(request).findLast((entry) => entry?.stop)?.stop;
  const state = request.source === null ? "" : request.source.state; // "": about no source
  return stop !== undefined && Object.hasOwn(stop, state) ? stop[state] : null;
}

/** Whether the console itself carries out all of it. */
export const isConsoles = (request) => request.steps.length > 0
  && each(request).every((entry) => entry?.by === "console");
