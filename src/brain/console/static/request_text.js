// The sentences about a request: its state and result, why it cannot be confirmed, and how it is
// stopped (`docs/work/M13-19.md` decisions 3, 6 and 8, amendments 1, 3 and 4). Pure: a sentence is
// a list of texts and of `{ person }`, the name of an operator identity.

import { ago, ahead, instant, stamp } from "./format.js";
import { isConsoles } from "./request_actions.js";

/** The states: the word for each, its tone, and whether nothing changes any more. */
export const STATES = new Map([
  ["waiting", { name: "Waiting", tone: "is-warn" }],
  ["queued", { name: "Queued", tone: "is-neutral" }],
  ["running", { name: "Running", tone: "is-neutral" }],
  ["done", { name: "Done", tone: "is-ok", over: true }],
  ["failed", { name: "Failed", tone: "is-bad", over: true }],
  ["rejected", { name: "Rejected", tone: "is-neutral", over: true }],
  ["withdrawn", { name: "Withdrawn", tone: "is-neutral", over: true }],
  ["expired", { name: "Expired", tone: "is-neutral", over: true }],
  // Its process can still say how it ended.
  ["lost", { name: "Lost", tone: "is-warn" }],
]);

const ENDED = "somebody switched off or took away what it was about, or switched off the operator "
  + "in whose name it was done.";
export const CODES = new Map([
  ["changed", "The source's settings were changed after the request."],
  ["removed", "The source was removed."],
  ["not_ready", "The source was not ready for this step: a credential is missing or not approved."],
  ["credential_entry_off", "This deployment takes no credential in the browser."],
  ["invalid", "What was asked for does not fit the source."],
  ["test_failed", "The connection test did not pass."],
  ["changed_since", "The source was switched off or changed after the confirmation."],
  ["busy", "Something else of the same kind was at work: a connection test, a purge or a rebuild "
    + "of the index. Ask again later."],
  ["gave_way", "A person started a connection test or confirmed a request, and that goes first."],
  ["not_allowed", "The operator that it was carried out for is not allowed any more."],
  ["not_confirmed", "It needs a person, and nobody had confirmed it."],
  ["stopped", `It was stopped before it was done: the server was stopped, or ${ENDED}`],
  ["unavailable", "The server lost the database, the search or the store on the way."],
  ["error", "The platform made a mistake while it did this. Its log has the class of the error."],
  ["source_off", "The source is switched off."],
  ["no_window", "No retention window is set, so nothing is removed."],
  ["clocks_differ", "The clocks of the platform and its database differ by more than five minutes. "
    + "Nothing was done."],
  ["refused", "Too much is missing or unknown, and the request did not allow that. Nothing was "
    + "changed. Check the settings of the bucket and the database first."],
  ["not_counted", "Nobody had counted what this would remove. Nothing was done."],
  ["window_changed", "The process that deletes has another retention window now than the one that "
    + "was counted with. Nothing was done."],
  ["current_revision", "One of the named revisions is the current one. Nothing was removed."],
  ["list_changed", "The earlier revisions of the item changed after they were counted. Nothing "
    + "was removed. Count again."],
  ["too_young", "A stored copy was put less than 24 hours ago. Nothing was removed. Ask again "
    + "later."],
  ["index_behind", "The search index has not yet taken the current revision. Nothing was removed. "
    + "Ask again when it has."],
  ["too_many", "More than 100 revisions. Nothing was removed. Name at most 100."],
  ["incomplete", "It was not done to its end. What was done stays done. Ask for it again."],
]);

/** Why a request that waits cannot be confirmed. */
export const WHY_NOT = new Map([
  ["asker_off", "The client that asked for this is switched off. This request cannot be confirmed "
    + "while it is."],
  ["removed", "The source was removed. This request cannot be confirmed."],
  ["unreadable", "The source's settings cannot be read, so they cannot be shown. This request "
    + "cannot be confirmed."],
  ["changed", "The source has other settings now than those the client asked for. You see the ones "
    + "of now. This request cannot be confirmed."],
  ["invalid", "What was asked for is not there any more, or cannot be done from here. This request "
    + "cannot be confirmed."],
  ["not_counted", "Nobody has counted in the last 24 hours what this would remove. Ask for a count "
    + "first."],
]);

export const OUTCOMES = new Map([
  ["done", "done"], ["failed", "did not work"], ["not_started", "not started"],
  ["unknown", "not known whether it was done"],
]);

/** What is said of a credential that was stored in the console: `warns` for one that nobody
 *  approved for these settings. */
export const SINCE = new Map([
  ["same", { text: "Approved for exactly these settings." }],
  ["changed", { warns: true,
    text: "Stored earlier, and the settings have changed since it was approved." }],
  ["unknown", { warns: true, text: "Stored earlier. Nobody has approved it for these settings, and "
    + "it is not known for which address it was entered." }],
]);

/** What is said in place of it for one that the open view has stored itself. */
export const STORED_NOW = "Stored just now, for these settings.";

const by = (name) => ({ person: name });

function expired(request) {
  if (!request.needs_person) return ["Not carried out in time. Nothing was done."];
  if (request.decided_by === null) return ["Nobody decided in time. Nothing was done."];
  return ["Confirmed by ", by(request.decided_by),
    ", but not carried out in time. Nothing was done."];
}

const SENTENCES = {
  waiting: (request) => [`Waits for a person until ${stamp(request.expires_at)} UTC.`],
  queued: (request) => (request.decided_by === null ? ["It is carried out next."]
    : ["Confirmed by ", by(request.decided_by), ". It is carried out next."]),
  running: (request) => [`It is being carried out since ${stamp(request.started_at)} UTC.`],
  done: () => ["Done."],
  failed: (request) => [CODES.get(request.failed_code) ?? "It did not work."],
  rejected: (request) => ["Rejected by ", by(request.decided_by), ". Nothing was done."],
  withdrawn: () => ["The client took it back. Nothing was done."],
  expired,
  lost: (request) => [`It was ended before it was done: its process has gone, or ${ENDED} What was `
    + `done is not known.${request.source === null ? "" : " Look at the source."}`],
};

/** The sentence of the state, or null for one that this page does not know. */
export const stateSentence = (request) => (Object.hasOwn(SENTENCES, request.state)
  ? SENTENCES[request.state](request) : null);

/** How far away the time in that sentence is; "" when it has none. */
export function distance(request, now) {
  if (request.state === "waiting" && instant(request.expires_at) !== null) {
    return ` That is ${ahead(now, request.expires_at)}.`;
  }
  if (request.state === "running" && instant(request.started_at) !== null) {
    return ` That was ${ago(now, request.started_at)}.`;
  }
  return "";
}

const active = (request) => request.state === "queued" || request.state === "running";
const confirmed = (request) => active(request) && request.decided_by !== null;

/** What a client that may not act any more means for a request that is not over, or null. */
export function askerSentence(request) {
  if (!request.asker_off || !active(request)) return null;
  if (confirmed(request)) {
    return ["The client that asked for this may not act any more. That alone does not stop it, "
      + "because ", by(request.decided_by), " confirmed it."];
  }
  if (!isConsoles(request)) {
    return ["The client that asked for this is switched off, or was taken off the list of "
      + "operators. If it is switched off, this ends within about two minutes. Taking it off the "
      + "list alone does not stop it."];
  }
  return [`The client that asked for this may not act any more, so it ${request.state === "queued"
    ? "will not be carried out" : "ends within about two minutes"}.`];
}

/** What stops every request that a person has confirmed and that is not over, or null. */
export const stopSentence = (request) => (confirmed(request)
  ? ["Disable the operator that confirmed it (", by(request.decided_by), "), and enable it again. "
    + "How is in the guide, 'How to stop a confirmed request'. What is done by then stays done."]
  : null);

/** What stays behind although nothing was done, or null. */
export const leftBehind = (request) => (["rejected", "withdrawn", "expired"].includes(request.state)
  && request.actions.includes("credentials")
  ? "A credential that was entered for it stays stored until it is replaced or the source is "
    + "removed."
  : null);
