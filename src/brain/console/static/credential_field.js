// The write-only field for one credential. Its value goes to the server once and is never shown.

import { identify, make, setText, within } from "./dom.js";
import { FieldError } from "./field_error.js";

const ALOUD = "A screen reader may read this value aloud.";

function labelOf(field) {
  if (field === "token") return "Access token";
  const text = field.replaceAll("_", " ");
  const label = `${text[0].toUpperCase()}${text.slice(1)}`;
  return label === "Access token" ? field : label;
}

export class CredentialField {
  /** `field` is the checked name after `console:`; `changed` is called when the text changes. */
  constructor(field, stored, changed) {
    this.field = field;
    this.element = make("div", "field");
    const label = make("label", "", labelOf(field));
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
    this.error = new FieldError(input, `${identify(this.hint)} ${identify(aloud)}`);
    within(this.element, within(make("div", "label-line"), label, this.entered), input, this.hint,
      aloud, this.error.element);
    this.setStored(stored);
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
