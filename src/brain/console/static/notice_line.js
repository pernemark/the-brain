// The line above a view that says what has changed under it. Its place is always kept, so nothing
// moves when it comes.

import { button, make, setText, within } from "./dom.js";

/** `{element, button, say(text, action)}`; `action` is `[text, run]` for a button, or none. */
export function noticeLine() {
  const text = make("p", "notice-text");
  text.setAttribute("role", "status");
  let run = () => {};
  const go = button("secondary", "", () => run());
  go.hidden = true;
  const element = within(make("div", "notice"), text, go);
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
