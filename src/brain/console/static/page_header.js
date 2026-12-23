// The orange band: the way back, the view's heading and line, and the actions of every view.

import { button, link, make, setText, within } from "./dom.js";
import { inSentence } from "./format.js";

const PRODUCT = "The Brain";

export class PageHeader {
  constructor(element, signOut) {
    this.element = element;
    this.signOut = signOut;
  }

  /** Start the header of a view. `back` links to the list; `add` shows the button "Add source";
   *  `signedIn` shows "Sign out". */
  open({ back = false, add = false, signedIn = true }) {
    this.heading = make("h1");
    this.heading.tabIndex = -1;
    this.line = make("p", "band-line");
    const text = make("div", "band-text");
    if (back) text.append(link("back", "← All sources", "#/"));
    within(text, this.heading, this.line);
    const actions = make("div", "band-actions");
    if (add) actions.append(link("primary", "Add source", "#/add"));
    if (signedIn) actions.append(button("band-button", "Sign out", this.signOut));
    this.element.replaceChildren(text, actions);
  }

  set(heading, line, title) {
    setText(this.heading, heading);
    setText(this.line, line);
    this.line.hidden = line === "";
    const name = `${inSentence(title)} · ${PRODUCT}`;
    if (document.title !== name) document.title = name;
  }
}
