// The line above a view that says what has changed under it. Its place is always kept, so nothing
// moves when it comes: a line of 48 pixels, or, where it needs more in a narrow window, the place of
// the longest text with its button.

import { button, make, setText, within } from "./dom.js";

/** `longest` and `label` are the text and the button to keep the place for.
 *  `{element, button, say(text, action)}`; `action` is `[text, run]` for a button, or none. */
export function noticeLine(longest = null, label = "") {
  const text = make("p", "notice-text");
  text.setAttribute("role", "status");
  let run = () => {};
  const go = button("secondary", label, () => run());
  go.hidden = true;
  const element = within(make("div", "notice"), text, go);
  if (longest !== null) {
    element.classList.add("is-kept");
    const place = make("div", "notice-place");
    place.dataset.longest = longest;
    text.before(place); // the style sheet lays the text over it
    place.append(text);
  }
  return {
    element,
    button: go,
    say(words, action = null) {
      setText(text, words);
      go.hidden = action === null;
      if (action !== null) {
        setText(go, action[0]);
        run = action[1];
      }
    },
  };
}
