// Times, schedules and labels as text. Pure: no document, no clock (relative times take the
// server's `now`).

const TIME = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z$/;
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const TYPES = new Map([
  ["github", "GitHub"], ["web", "Web"], ["files", "File share"], ["confluence", "Confluence"],
  ["confluencecloud", "Confluence Cloud"],
  ["jira", "Jira"], ["jiracloud", "Jira Cloud"],
]);

// Every character that shows nothing, or shows as a blank, and those that reorder what follows.
const UNSEEN = /[\p{Cc}\p{Cs}\p{Zs}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\u2800\ufff9-\ufffb]/gu;
const point = (character) =>
  `[U+${character.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`;

/** A server value inside a sentence of the page. What does not show, or would reorder the sentence,
 *  is written out, and so is a blank at either end or after another one. Text that has this very
 *  form already gets its first bracket written out: no two values give the same text. */
const words = (value) => (typeof value === "string" ? value : JSON.stringify(value) ?? "")
  .replace(/\[(?=U\+[0-9A-F]{4,6}\])/g, point)
  .replace(UNSEEN, (character) => (character === " " ? " " : point(character)))
  .replace(/^ | $|(?<= ) /g, point);

const unit = (code) => `\\u${code.toString(16).padStart(4, "0")}`;
const escape = (character) => character.split("").map((each) => unit(each.charCodeAt(0))).join("");
const unseen = (text) =>
  text.replace(UNSEEN, (character) => (character === " " ? " " : escape(character)));

/** A value that stands by itself, whole: what does not show is written as its JSON escape, and so
 *  is a blank at either end or after another one. The backslash of such an escape that the value
 *  has as text is written out too: no two values give the same text. */
export const escaped = (value) =>
  unseen(typeof value === "string" ? value.replace(/\\(?=u[0-9a-f]{4})/gi, escape)
    : JSON.stringify(value) ?? "")
    .replace(/^ | $|(?<= ) /g, escape);

/** Settings as JSON to read or to edit. An escape stands for its character, so the text parses to
 *  the same settings. */
export const settingsText = (settings) =>
  JSON.stringify(settings, null, 2).split("\n").map(unseen).join("\n");

/** The same to read: a blank after a blank inside a string is written out too. */
export const settingsShown = (settings) => settingsText(settings)
  .replace(/"(?:[^"\\]|\\.)*"/g, (string) => string.replace(/(?<= ) /g, escape));

export const knownType = (type) => TYPES.has(type);
export const typeLabel = (type) => TYPES.get(type) ?? words(type);

/** Milliseconds of a contract time, or null when it has another form. */
export function instant(text) {
  const found = typeof text === "string" ? TIME.exec(text) : null;
  if (found === null) return null;
  const value = Date.parse(`${found[1]}${(found[2] ?? "").slice(0, 4)}Z`);
  return Number.isNaN(value) ? null : value;
}

const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;

function span(ms) {
  if (ms < MINUTE) return "less than a minute";
  if (ms < HOUR) return count(Math.floor(ms / MINUTE), "minute");
  if (ms < DAY) return count(Math.floor(ms / HOUR), "hour");
  return count(Math.floor(ms / DAY), "day");
}

/** "6 minutes ago", counted from the server's `now`; an unreadable time shows as it is. */
export function ago(now, time) {
  const from = instant(time);
  const to = instant(now);
  return from === null || to === null ? words(time) : `${span(to - from)} ago`;
}

/** "in 12 minutes". */
export function ahead(now, time) {
  const from = instant(now);
  const to = instant(time);
  return from === null || to === null ? words(time) : `in ${span(to - from)}`;
}

/** "2026-12-22 14:30", UTC. */
export function stamp(time) {
  const value = instant(time);
  return value === null ? words(time)
    : new Date(value).toISOString().slice(0, 16).replace("T", " ");
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];

/** "24 December 2026, 09:05 UTC", for a sentence. */
export function moment(time) {
  const value = instant(time);
  if (value === null) return words(time);
  const date = new Date(value);
  return `${date.getUTCDate()} ${MONTHS[date.getUTCMonth()]} ${date.getUTCFullYear()}, `
    + `${date.toISOString().slice(-13, -8)} UTC`;
}

/** "41 s", "6 min 12 s", "1 h 5 min"; empty for a run that has not ended. */
export function duration(run) {
  const from = instant(run.started_at);
  const to = instant(run.finished_at);
  if (from === null || to === null) return "";
  const seconds = Math.max(0, Math.round((to - from) / 1000));
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const plain = (text, low, high) =>
  /^\d{1,2}$/.test(text) && Number(text) >= low && Number(text) <= high;

/** A schedule in words for the three plain forms; any other expression is shown unchanged. */
export function schedule(expression) {
  if (expression === null || expression === undefined) return "no schedule";
  const text = words(expression);
  const [minute, hour, ...rest] = text.split(" ");
  if (rest.length === 3 && rest.every((part) => part === "*")) {
    const step = /^\*\/(\d{1,2})$/.exec(minute);
    if (hour === "*" && step !== null && plain(step[1], 1, 59)) {
      return `every ${Number(step[1])} min`;
    }
    if (hour === "*" && plain(minute, 0, 59)) return "every hour";
    if (plain(minute, 0, 59) && plain(hour, 0, 23)) {
      return `daily at ${hour.padStart(2, "0")}:${minute.padStart(2, "0")} UTC`;
    }
  }
  return `cron ${text} (UTC)`;
}

export const text = words;
export const inSentence = words;
