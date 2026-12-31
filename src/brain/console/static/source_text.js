// What the page says about a source: its credential, its last runs, its switch. Pure.

import { ago, ahead, schedule, text, typeLabel } from "./format.js";

const CREDENTIALS = new Map([
  ["ready", ["Credential ready", "ok"]],
  ["not_needed", ["No credential needed", "neutral"]],
  ["unapproved", ["Needs approval", "warn"]],
  ["outdated", ["Needs approval", "warn"]],
  ["missing", ["Credential missing", "bad"]],
]);
const ATTENTION = new Map([
  ["missing", "Add the credential, then approve it"],
  ["outdated", "Settings changed: approve again"],
  ["unapproved", "Approve the credential"],
]);
export const UNCONFIRMED = "Added over MCP. Nobody has confirmed its settings yet.";
const STATES = new Map([["on", "On"], ["off", "Off"], ["draft", "Draft"], ["removed", "Removed"]]);
export const READY = new Set(["ready", "not_needed"]);

/** `[text, tone]`; an unknown state is its own text in the neutral tone. */
export const credential = (state) => CREDENTIALS.get(state) ?? [text(state), "neutral"];
/** What the operator must do about the credential, or "". */
export const attention = (source) => ATTENTION.get(source.credential_state) ?? "";
export const knownState = (state) => STATES.has(state);
export const stateLabel = (state) => STATES.get(state) ?? text(state);

/** The switch can be used: a source that is on can go off; one that is off or a draft can go on
 *  only when its credential is known to be ready. An unknown state changes nothing. */
export const switchable = (source) => source.state === "on"
  || ((source.state === "off" || source.state === "draft") && READY.has(source.credential_state));

const failed = (run) => run !== null && run !== undefined && run.status === "failed";
export const failing = (source) => failed(source.last_sync) || failed(source.last_reconcile);

const classOf = (run) => (run.error_class ? text(run.error_class) : "");
const ended = (run) => run.finished_at ?? run.started_at;

/** The last sync: `{text, bad}`. */
export function syncLine(source, now) {
  const run = source.last_sync;
  const success = source.last_sync_success_at;
  if (run === null || run === undefined) {
    return { text: success ? `Synced ${ago(now, success)}` : "Never synced", bad: false };
  }
  if (run.status === "running") return { text: "Syncing now", bad: false };
  if (run.status === "failed") return { text: `Last sync failed ${ago(now, ended(run))}`, bad: true };
  if (run.status === "succeeded") {
    return { text: `Synced ${ago(now, success ?? ended(run))}`, bad: false };
  }
  return { text: `Last sync: ${text(run.status)}`, bad: false };
}

/** The last reconcile: `{text, bad}`. */
export function reconcileLine(source, now) {
  const run = source.last_reconcile;
  if (failed(run)) {
    const name = classOf(run);
    const when = `Last reconcile failed ${ago(now, ended(run))}`;
    return { text: name ? `${when} · ${name}` : when, bad: true };
  }
  const success = source.last_reconcile_success_at;
  return { text: success ? `Reconciled ${ago(now, success)}` : "Not reconciled yet", bad: false };
}

/** The second line of a card: the first thing that applies. */
export function noteLine(source, now) {
  const needed = attention(source);
  if (needed !== "") return { text: needed, bad: false };
  if (failed(source.last_sync)) {
    const success = source.last_sync_success_at;
    const last = success ? `last success ${ago(now, success)}` : "never succeeded";
    const name = classOf(source.last_sync);
    return { text: name ? `${name} · ${last}` : `${last[0].toUpperCase()}${last.slice(1)}`,
      bad: false };
  }
  return reconcileLine(source, now);
}

export const listLine = (source) =>
  `${typeLabel(source.connector_type)} · ${schedule(source.schedule)}`;

const named = (what, expression) => (expression === null || expression === undefined
  ? `${what}: no schedule` : `${what} ${schedule(expression)}`);
export const detailLine = (source) => [typeLabel(source.connector_type),
  named("sync", source.schedule), named("reconcile", source.reconcile_schedule)].join(" · ");

const absent = (value) => value === null || value === undefined;

/** A source that is on. The scheduler takes the latest due time that has passed, so a source that
 *  never synced, or missed a time while it was off, is synced at once. The page does not evaluate
 *  the schedule, so it cannot know whether a time was missed. Without a sync schedule nothing
 *  starts by itself. */
function switchedOn(name, source, now) {
  const on = `${name} is on.`;
  if (absent(source.schedule)) return `${on} It has no sync schedule: press "Sync now" to read it.`;
  if (absent(source.next_sync_at)) return on;
  if (absent(source.last_sync) && absent(source.last_sync_success_at)) {
    return `${on} Its first sync starts shortly.`;
  }
  return `${on} The next scheduled sync is ${ahead(now, source.next_sync_at)}; `
    + "one missed while it was off starts shortly.";
}

/** The message after a switch, from the state the server answered. */
export function switched(name, source, now) {
  if (source.state === "on") return switchedOn(name, source, now);
  if (source.state === "off" || source.state === "draft") {
    return `${name} is off. Its content is hidden now.`;
  }
  return `${name}: ${stateLabel(source.state)}`;
}
