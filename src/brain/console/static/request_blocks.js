// What the cards of the requests are built from: the checks of a form, and a card with its facts.

import { make, within } from "./dom.js";

export const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const isText = (value) => typeof value === "string";
export const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
export const orNull = (check) => (value) => value === null || check(value);
export const has = (value, checks) => isRecord(value)
  && Object.entries(checks).every(([key, check]) => Object.hasOwn(value, key) && check(value[key]));

export const line = (className, ...parts) => within(make("p", className), ...parts);
export const card = (title, ...parts) => within(make("section", "card stack-small"), make("h2", "", title),
  ...parts);
export function facts(rows) {
  const list = make("dl", "facts");
  for (const [name, value] of rows) {
    within(list, make("dt", "", name), within(make("dd"), ...value));
  }
  return list;
}

export const count = (n, unit) => `${n} ${unit}${n === 1 ? "" : "s"}`;
/** A time span, in the largest unit that says it exactly. */
export function span(seconds) {
  for (const [size, unit] of [[86400, "day"], [3600, "hour"], [60, "minute"]]) {
    if (seconds > 0 && seconds % size === 0) return count(seconds / size, unit);
  }
  return count(seconds, "second");
}
