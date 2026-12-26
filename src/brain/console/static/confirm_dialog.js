// The one dialog that can be open over a view, and the written confirmation of an act, for a click
// that cannot be held.

import { button, identify, make, within } from "./dom.js";
import { inSentence } from "./format.js";

let open = null; // the dialog, and what to do once it is gone

export const dialogOpen = () => open !== null;

export function closeDialog() {
  if (open === null) return;
  const { dialog, closed } = open;
  open = null;
  dialog.close();
  dialog.remove();
  closed();
}

/** Open `dialog` with the focus on `first`; `closed` runs once, however it ends. False when another
 *  one is open: then nothing happens. */
export function showDialog(dialog, first, closed = () => {}) {
  if (open !== null) return false;
  // The event comes late: by then another dialog can be open.
  dialog.addEventListener("close", () => { if (open?.dialog === dialog) closeDialog(); });
  document.body.append(dialog);
  open = { dialog, closed };
  dialog.showModal();
  first.focus({ preventScroll: true });
  return true;
}

/** Ask once more before an act of the person, for a click that cannot be held. `title` is a
 *  question, `lines` say what it means, each a text or a list of parts, `act` is the name of its button; `confirmed` runs only for
 *  that button. */
export function askFirst({ title, lines, act }, confirmed) {
  const dialog = make("dialog", "card dialog");
  const heading = make("h2", "", title);
  dialog.setAttribute("aria-labelledby", identify(heading));
  const cancel = button("secondary", "Cancel", closeDialog);
  const go = button("danger", act, () => {
    closeDialog();
    confirmed();
  });
  within(dialog, heading, ...lines.map((line) => within(make("p"), ...[line].flat())),
    within(make("div", "actions"), go, cancel));
  showDialog(dialog, cancel);
}

/** Ask whether to remove the source `name`. */
export const askRemoval = (name, confirmed) => askFirst({
  title: `Remove ${inSentence(name)}?`,
  lines: ["Its content is hidden at once and its stored credential is deleted."],
  act: `Remove ${inSentence(name)}`,
}, confirmed);
