// The write-only field for one credential. Its value goes to the server once and is never shown.

import { identify, make, setText, within } from "./dom.js";
import { FieldError } from "./field_error.js";
import { moment } from "./format.js";
import { nameOf } from "./references.js";
import { boxed } from "./review_box.js";

const ALOUD = "A screen reader may read this value aloud.";
const UNAPPROVED = "Stored, not approved for these settings. If you do not know for which address it "
  + "was entered, enter it again.";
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
  constructor(field, stored, changed, numbered = false, approved = true, at = null) {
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
    this.setStored(stored, approved, at);
  }

  /** The label of a numbered field: "Credential 1 of 2". */
  number(place, count) {
    setText(this.label, `Credential ${place} of ${count}`);
  }

  #mark() {
    setText(this.entered, this.input.value === "" ? "" : "Entered");
  }

  /** `approved` is false when it is not approved for the settings: then nobody can say here for
   *  which address the stored value was entered (`docs/work/M13-40.md` decision 4). `at`, a time of the
   *  server, says since when it is stored. */
  setStored(stored, approved = true, at = null) {
    this.stored = stored;
    const on = at === null ? "" : ` on ${moment(at)}`;
    if (!stored) setText(this.hint, "Nothing is stored yet. Enter the value.");
    else if (approved) setText(this.hint, `Stored${on}. Enter a value to replace it.`);
    else setText(this.hint, `${UNAPPROVED}${on && ` It was stored${on}.`}`);
  }

  get filled() {
    return this.input.value !== "";
  }

  clear() {
    this.input.value = "";
    this.#mark();
  }
}
