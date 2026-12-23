// The written confirmation of a removal, for a click that cannot be held.

import { button, identify, make, within } from "./dom.js";
import { inSentence } from "./format.js";

let open = null;

export const dialogOpen = () => open !== null;

export function closeDialog() {
  if (open === null) return;
  const dialog = open;
  open = null;
  dialog.close();
  dialog.remove();
}

/** Ask whether to remove the source `name`; `confirmed` runs only for its own button. */
export function askRemoval(name, confirmed) {
  if (open !== null) return;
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
  dialog.addEventListener("close", closeDialog);
  document.body.append(dialog);
  open = dialog;
  dialog.showModal();
  cancel.focus();
}
