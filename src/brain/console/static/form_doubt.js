// Whether "Save and approve" would send a stored credential to an address for which it may not have
// been entered (`docs/work/M13-41.md` decision 5). Nothing here writes, and none of it is a check:
// the server refuses what was not shown, and cannot know what somebody meant.
//
// `form.meant` has, by name, what the form knows of each stored credential: since when it is
// stored, the settings for which it is approved or was stored by this form, and their addresses.
// One that is stored and not approved when the form is filled has no entry: nobody can say for
// which address it was entered.

import { knownType, moment } from "./format.js";
import { nameOf } from "./references.js";
import { boxed, isReview, isUnderstood, placeOf } from "./review_box.js";
import { READY } from "./source_text.js";

const MOST = 3; // addresses in the sentence
const PARTS = ["use", "scheme", "host", "port", "subdomains", "path", "written"];
const printOf = (settings) => JSON.stringify(settings);
const reads = (review) => review.addresses.filter((each) => each.use !== "link");

/** The addresses from which `review` says that the platform reads, as one text; null when it does
 *  not say all of them: then they are the same as no others. `where` and `count` are no part of an
 *  address. The host alone is not one either: two applications can share it. */
export function addressesOf(type, review) {
  if (!knownType(type) || !isReview(review) || review.more > 0) return null;
  const each = reads(review);
  const whole = each.length > 0 && each.every((one) => one.use === "read" && isUnderstood(one)
    && one.written_cut === false);
  return whole ? JSON.stringify(each.map((one) => JSON.stringify(PARTS.map((key) => one[key])))
    .sort()) : null;
}

/** After an answer to a request of the form: with `own`, the field that it stored; else what the
 *  approval says, when it fits the settings of the answer. */
export function learn(form, source, own = null) {
  const now = { print: printOf(source.settings), places: addressesOf(source.connector_type,
    source.review) };
  form.last = { print: now.print, review: source.review };
  const known = new Map();
  for (const [name, at] of form.stored) {
    const before = form.meant.get(name);
    if (READY.has(form.credentialState) || name === own) known.set(name, { ...now, at });
    else if (before?.at === at) known.set(name, before);
  }
  form.meant = known;
}

/** The names of the stored credentials that stay as they are, and are not known to be for just
 *  these settings. */
function open(form, settings, fields) {
  const print = printOf(settings);
  return fields.filter((each) => !each.filled).map((each) => nameOf(each.field))
    .filter((name) => form.stored.has(name) && form.meant.get(name)?.print !== print);
}

/** Whether the addresses of `settings` have to be known before they are saved. */
export const isOpen = (form, settings, fields) => open(form, settings, fields).length > 0;

/** The review of `settings` in the last answer, or null when it had others. */
export const reviewOf = (form, settings) =>
  (form.last?.print === printOf(settings) ? form.last.review : null);

function dates(times) {
  const found = [...new Set(times)].sort().map(moment);
  return found.length < 2 ? found.join("") : `${found.slice(0, -1).join(", ")} and ${found.at(-1)}`;
}

/** One address in the page's words, and in a box what the host does not say. */
function address(each) {
  if (!isUnderstood(each)) return ["an address that this page cannot read, ", boxed(each.written)];
  const [path, cut] = typeof each.path === "string" ? [each.path, false]
    : [each.written, each.written_cut !== false];
  return [...placeOf(each), " (", boxed(path), cut ? ", cut)" : ")"];
}

function whereTo(review) {
  const each = isReview(review) ? reads(review) : [];
  if (each.length === 0) return ["an address that this page cannot read"];
  const more = Math.max(0, each.length - MOST) + review.more;
  return each.slice(0, MOST).flatMap((one, at) => (at === 0 ? address(one)
    : [", and to ", ...address(one)]))
    .concat(more > 0 ? [`, and to ${more} more`] : []);
}

/** What to say before `settings` are saved, whose review is `review`: a function that makes the
 *  sentence with its end, for the text and for a dialog. Null when each credential goes where it
 *  went. */
export function doubt(form, settings, fields, review) {
  const places = addressesOf(form.type, review);
  const asked = open(form, settings, fields)
    .filter((name) => places === null || form.meant.get(name)?.places !== places);
  if (asked.length === 0) return null;
  const one = asked.length === 1;
  const times = asked.map((name) => form.stored.get(name)).filter((at) => typeof at === "string");
  const since = times.length === asked.length ? `stored on ${dates(times)}` : "stored earlier";
  return (end) => [
    one ? `The credential that was ${since} goes to ` : `The credentials that were ${since} go to `,
    ...whereTo(review),
    ` now. ${one ? "It" : "They"} may have been entered for another address. `,
    end(one ? "it" : "them"),
  ];
}
