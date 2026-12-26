// What the page offers for a request, how it is confirmed, and what is sent (`docs/work/M13-30.md`
// decisions 1, 3 and 4). Pure: all of it follows from the answer on the screen and from what the
// open view knows. Nothing else in the page decides it.
//
// `known` is what the view knows:
//   outdated  the server has said something else since;
//   refused   this identity may not decide (403);
//   entryOff  the server cannot store or read credentials now;
//   typed     a field holds text that was not sent;
//   waits     something was sent, and nothing was read since.

import { NOT_OPERATOR } from "./api.js";
import { entryOf } from "./request_actions.js";
import { problemsIn } from "./request_problems.js";
import { WHY_NOT } from "./request_text.js";
import { needsHold } from "./review_box.js";

const NOT_KNOWN = "This page does not know all of this request, so it cannot be confirmed here.";
const OUTDATED = "This request or its source has changed since you opened it. Go to the top of this "
  + "page and choose 'Show it as it is now'.";
const UNSENT = "A field holds a value that is not stored. Store it or empty the field first.";
const MISSING = "Store the credentials first.";
const ENTRY_OFF = "This server cannot store or read credentials now. Open this request again to try "
  + "once more.";
const NOTHING = Object.freeze({
  reject: false, fields: false, confirm: false, on: false, clear: false, why: null,
});

/** The credentials that a person has to enter for it. */
export const askedOf = (request) => request.credentials.filter((each) => each.asked);

/** Why the request as it stands on the screen cannot be confirmed, or null. */
function standing(request, known) {
  if (!request.confirmable) {
    return WHY_NOT.get(request.why_not) ?? "This request cannot be confirmed.";
  }
  if (problemsIn(request).length > 0) return NOT_KNOWN;
  return known.entryOff && askedOf(request).length > 0 ? ENTRY_OFF : null;
}

/** `{reject, fields, confirm}`, each whether it is offered; `on`, whether what is offered can be
 *  used now; `clear`, whether the request on the screen can be confirmed at all; and `why`, the
 *  sentence in the place of "Confirm" when that is not offered. */
export function offerOf(request, known) {
  if (request.state !== "waiting") return NOTHING;
  if (known.refused) return { ...NOTHING, why: NOT_OPERATOR };
  const asked = askedOf(request);
  const stands = standing(request, known);
  let why = stands;
  if (why === null && known.outdated) why = OUTDATED;
  const fields = why === null && asked.length > 0 && request.source_detail !== null;
  if (why === null && known.typed) why = UNSENT;
  if (why === null && !asked.every((each) => each.stored === true)) why = MISSING;
  return { reject: true, fields, confirm: why === null, on: !known.waits, clear: stands === null,
    why };
}

/** How it is confirmed: `hold` when a click is not enough, `elsewhere` when that is because a
 *  credential may go to an address that nobody has approved it for, `first` when one would be used
 *  that no other source uses. `mine(credential)` says whether this view stored it for the settings
 *  on the screen. */
export function wayOf(request, mine) {
  const { steps, credentials, source_detail: detail } = request;
  const approves = steps.some((step) => step?.action === "approve");
  const elsewhere = approves && (needsHold(detail?.review) || credentials.some((each) =>
    each.field !== null && each.stored === true && each.settings_since !== "same" && !mine(each)));
  return {
    hold: elsewhere || steps.some((step) => entryOf(step)?.confirm !== "click"),
    elsewhere,
    first: approves && detail?.review.credentials.some((each) => each.use === "first"),
  };
}

/** What the click lets happen, in the page's words alone. */
export function doesSentence({ steps }) {
  const actions = steps.map((step) => step.action);
  const parts = steps.map((step, at) => entryOf(step).does(actions.slice(0, at)));
  const last = parts.pop();
  return `This ${parts.length > 0 ? `${parts.join(", ")} and ` : ""}${last}.`;
}

/** What is sent with a confirmation: which request was on the screen, for which settings, and in
 *  which state its source was shown; both null only without a source. The digest is that of the
 *  settings that were shown, and never the one that the request itself has. */
export const confirmBody = (request) => ({
  shown_digest: request.source_detail?.settings_digest ?? null,
  shown_state: request.source_state,
  asked_at: request.asked_at,
});

/** What is sent with a value that a person has typed: the settings that he was shown, in which state
 *  of the source, and that he was told when nobody had confirmed them. */
export const storeBody = (request, value) => ({
  expected_digest: request.source_detail.settings_digest,
  shown_state: request.source_state,
  unconfirmed_shown: true,
  value,
});
