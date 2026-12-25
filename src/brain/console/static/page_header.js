// The orange band: the way back, the view's heading and line, and the actions of every view.

import { button, link, make, setText, within } from "./dom.js";
import { inSentence } from "./format.js";

const PRODUCT = "The Brain";
const BACK = { sources: ["← All sources", "#/"], requests: ["← All requests", "#/requests"] };

export class PageHeader {
  /** `entry` is the link "Requests", which every view has. */
  constructor(element, entry, signOut) {
    this.element = element;
    this.entry = entry;
    this.signOut = signOut;
  }

  /** Start the header of a view. `back` names the list to link to; `add` shows the button
   *  "Add source"; `signedIn` shows "Requests" and "Sign out". */
  open({ back = null, add = false, signedIn = true }) {
    this.heading = make("h1");
    this.heading.tabIndex = -1;
    this.line = make("p", "band-line");
    const text = make("div", "band-text");
    if (back !== null) text.append(link("back", ...BACK[back]));
    within(text, this.heading, this.line);
    const actions = make("div", "band-actions");
    if (signedIn) actions.append(this.entry);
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
