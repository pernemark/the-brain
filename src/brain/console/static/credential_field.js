// The write-only field for one credential. Its value goes to the server once and is never shown.

import { identify, make, setText, within } from "./dom.js";
import { FieldError } from "./field_error.js";
import { nameOf } from "./references.js";
import { boxed } from "./review_box.js";

const ALOUD = "A screen reader may read this value aloud.";
const CHOSEN = "Whoever wrote the settings chose this name. Never enter the token of this console.";

function labelOf(field) {
  if (field === "token") return "Access token";
  const text = field.replaceAll("_", " ");
  const label = `${text[0].toUpperCase()}${text.slice(1)}`;
  return label === "Access token" ? field : label;
}

export class CredentialField {
  /** `field` is the checked name after `console:`; `changed` is called when the text changes. With
   *  `numbered` a client may have chosen the name: then the label is a number (`number`), and the
   *  name stands in a box of its own, so that it asks for nothing in the page's words. */
  constructor(field, stored, changed, numbered = false) {
    this.field = field;
    this.element = make("div", "field");
    const label = make("label", "", numbered ? "" : labelOf(field));
    this.label = label;
    const input = make("textarea", "secret");
    input.setAttribute("autocomplete", "off");
    input.setAttribute("spellcheck", "false");
    input.setAttribute("autocapitalize", "off");
    input.setAttribute("autocorrect", "off");
    input.setAttribute("writingsuggestions", "false");
    label.htmlFor = identify(input);
    for (const kind of ["copy", "cut", "dragstart"]) {
      input.addEventListener(kind, (event) => event.preventDefault());
    }
    input.addEventListener("input", () => {
      this.#mark();
      this.error.clear();
      changed();
    });
    this.input = input;
    this.entered = make("span", "entered");
    this.hint = make("p", "hint");
    const aloud = make("p", "hint", ALOUD);
    const hints = [this.hint, aloud];
    const line = within(make("div", "label-line"), label);
    const name = [];
    if (numbered) {
      line.append(boxed(nameOf(field)));
      line.classList.add("is-numbered");
      name.push(make("p", "hint", CHOSEN));
      hints.unshift(...name);
    }
    this.error = new FieldError(input, hints.map(identify).join(" "));
    within(this.element, within(line, this.entered), ...name, input, this.hint, aloud,
      this.error.element);
    this.setStored(stored);
  }

  /** The label of a numbered field: "Credential 1 of 2". */
  number(place, count) {
    setText(this.label, `Credential ${place} of ${count}`);
  }

  #mark() {
    setText(this.entered, this.input.value === "" ? "" : "Entered");
  }

  setStored(stored) {
    this.stored = stored;
    setText(this.hint, stored ? "Stored. Enter a value to replace it."
      : "Nothing is stored yet. Enter the value.");
  }

  get filled() {
    return this.input.value !== "";
  }

  clear() {
    this.input.value = "";
    this.#mark();
  }
}
