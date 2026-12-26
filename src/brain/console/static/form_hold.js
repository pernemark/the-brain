// The button of the form while a click is not enough: it is held, or a dialog asks when a click
// comes that no hold can precede (`docs/work/M13-41.md` decision 5).

import { askFirst } from "./confirm_dialog.js";
import { identify, make, within } from "./dom.js";
import { holdToConfirm } from "./motion.js";

const HOLD = (what) => `Hold the button to go on, or enter ${what} again.`;
const ASK = (what) => `Do you want to go on? Else enter ${what} again.`;

/** Put a button that has to be held in the place of `main`, with the sentence of `words` under it.
 *  `goOn` runs once, when the person has confirmed; `main` is there again before it. Gives the way
 *  to take it back. */
export function holdInstead(main, words, goOn) {
  const control = make("button", "hold fx");
  control.type = "button";
  control.append(make("span", "", "Hold to save and approve"));
  const text = within(make("p", "is-alarm"), ...words(HOLD));
  control.setAttribute("aria-describedby", identify(text));
  const stop = () => {
    const had = document.activeElement === control;
    hold.stop();
    control.remove();
    text.remove();
    main.hidden = false;
    if (had) main.focus({ preventScroll: true });
  };
  const confirmed = () => { stop(); goOn(); };
  const hold = holdToConfirm(control, confirmed, () => askFirst({
    title: "Approve the stored credential?", lines: [words(ASK)], act: "Go on",
  }, confirmed));
  const had = document.activeElement === main;
  main.before(control);
  main.hidden = true;
  main.parentElement.after(text);
  if (had) control.focus({ preventScroll: true });
  return stop;
}
