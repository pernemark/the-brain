// The message of a refusal at the field it is about.

import { identify, make } from "./dom.js";

export class FieldError {
  /** `hintIds` names the field's standing descriptions, if it has any, with a blank between. */
  constructor(input, hintIds = "") {
    this.input = input;
    this.hintIds = hintIds;
    this.element = make("p", "field-error");
    this.id = identify(this.element);
    this.clear();
  }

  show(text) {
    this.element.textContent = text;
    this.element.hidden = false;
    this.input.setAttribute("aria-invalid", "true");
    this.input.setAttribute("aria-describedby", `${this.id} ${this.hintIds}`.trim());
    this.input.focus();
  }

  clear() {
    this.element.textContent = "";
    this.element.hidden = true;
    this.input.removeAttribute("aria-invalid");
    if (this.hintIds !== "") this.input.setAttribute("aria-describedby", this.hintIds);
    else this.input.removeAttribute("aria-describedby");
  }
}
