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
const STATES = new Map([["on", "On"], ["off", "Off"], ["draft", "Draft"], ["removed", "Removed"]]);
export const READY = new Set(["ready", "not_needed"]);

/** `[text, tone]`; an unknown state is its own text in the neutral tone. */
export const credential = (state) => CREDENTIALS.get(state) ?? [text(state), "neutral"];
/** What the operator must do about the credential, or "". */
export const attention = (source) => ATTENTION.get(source.credential_state) ?? "";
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

/** The message after a switch, from the state the server answered. */
export function switched(name, source, now) {
  if (source.state === "on") {
    return source.next_sync_at === null || source.next_sync_at === undefined
      ? `${name} is on.` : `${name} is on. Next sync ${ahead(now, source.next_sync_at)}.`;
  }
  if (source.state === "off" || source.state === "draft") {
    return `${name} is off. Its content is hidden now.`;
  }
  return `${name}: ${stateLabel(source.state)}`;
}
