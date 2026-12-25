// The one dialog that can be open over a view, and the written confirmation of a removal, for a
// click that cannot be held.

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

/** Ask whether to remove the source `name`; `confirmed` runs only for its own button. */
export function askRemoval(name, confirmed) {
  const dialog = make("dialog", "card dialog");
  const heading = make("h2", "", `Remove ${inSentence(name)}?`);
  dialog.setAttribute("aria-labelledby", identify(heading));
  const cancel = button("secondary", "Cancel", closeDialog);
  const remove = button("danger", `Remove ${inSentence(name)}`, () => {
    closeDialog();
    confirmed();
  });
  within(dialog, heading,
    make("p", "", "Its content is hidden at once and its stored credential is deleted."),
    within(make("div", "actions"), remove, cancel));
  showDialog(dialog, cancel);
}
