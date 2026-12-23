// The message of a refusal at the field it is about.

import { identify, make } from "./dom.js";

export class FieldError {
  /** `hintId` names the field's standing description, if it has one. */
  constructor(input, hintId = "") {
    this.input = input;
    this.hintId = hintId;
    this.element = make("p", "field-error");
    this.id = identify(this.element);
    this.clear();
  }

  show(text) {
    this.element.textContent = text;
    this.element.hidden = false;
    this.input.setAttribute("aria-invalid", "true");
    this.input.setAttribute("aria-describedby", `${this.id} ${this.hintId}`.trim());
    this.input.focus();
  }

  clear() {
    this.element.textContent = "";
    this.element.hidden = true;
    this.input.removeAttribute("aria-invalid");
    if (this.hintId !== "") this.input.setAttribute("aria-describedby", this.hintId);
    else this.input.removeAttribute("aria-describedby");
  }
}
