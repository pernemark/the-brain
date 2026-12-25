// Text of a client or of a source as the page of the requests shows it (`docs/work/M13-19.md`
// decision 5): whole or marked as cut, always in the box of review_box.js, never in a sentence.

import { make, within } from "./dom.js";
import { schedule } from "./format.js";
import { boxed } from "./review_box.js";

const MOST = 80;
const OPERATOR = /^[a-z][a-z0-9-]{0,31}$/;

/** Behind each box that scrolls stands how long it is: a scroll bar may not be drawn. The number is
 *  that of the characters in the box. */
export function measured(element) {
  for (const box of element.querySelectorAll(".client-text.is-long")) {
    box.after(` (${[...box.textContent].length} characters)`);
  }
  return element;
}

/** The first 80 characters of a value, for a row that is a link: nothing in it takes the focus. */
export function cut(value) {
  const all = [...value];
  const box = boxed(all.length > MOST ? all.slice(0, MOST).join("") : value);
  box.classList.remove("is-long");
  box.removeAttribute("tabindex");
  return all.length > MOST ? [box, " (cut)"] : [box];
}

/** The name of an operator identity. It is from the platform's records and stands in a sentence,
 *  as long as it has the form of such a name. */
export const person = (name) =>
  (typeof name === "string" && OPERATOR.test(name) ? name : boxed(name));

/** A schedule as written, and in words when it has one of the plain forms. */
export function scheduleParts(expression) {
  if (expression === null || expression === undefined) return ["no schedule"];
  const words = schedule(expression);
  return [boxed(expression), words.startsWith("cron ") ? "" : ` ${words}`];
}

/** Something that this page has no words for: it is shown, and says so. */
export const unknown = (what, ...parts) => within(make("p"),
  `This page does not know this ${what}: `, ...parts, ". Use the page that came with the server.");
