// The credential fields of the form, and the lists of what its settings refer to.

import { CredentialField } from "./credential_field.js";
import { make, setText } from "./dom.js";
import { inSentence } from "./format.js";
import { nameOf, valueProblem } from "./references.js";

export const ENTRY_OFF = "This deployment takes no credential in the browser. It reads secret "
  + "files that its operator placed: name one in the settings.";

function fill(list, entries) {
  list.replaceChildren(...entries.map((name) => make("li", "", name)));
  list.hidden = entries.length === 0;
}

function explain(found, entry) {
  if (found.names.length === 0) return "No credential needed.";
  if (!entry) return ENTRY_OFF;
  if (found.fields.length === 0) return "Nothing to enter here.";
  return "Write-only. It is stored as a file and never shown again.";
}

export class FormCredentials {
  #fields = new Map();

  /** `second` and `third` are the form's cards; `entry` says whether the deployment takes
   *  credentials here; `changed` runs when the operator types in a field; `numbered` says that the
   *  source is unconfirmed, for as long as the form is not filled anew: then `token` has a number
   *  too. Every other name always has one: whoever wrote the settings chose it. */
  constructor(second, third, entry, changed, numbered) {
    this.second = second;
    this.third = third;
    this.entry = entry;
    this.changed = changed;
    this.numbered = numbered;
  }

  fields() {
    return [...this.#fields.values()];
  }

  clear() {
    for (const field of this.fields()) field.clear();
  }

  clearErrors() {
    for (const field of this.fields()) field.error.clear();
  }

  /** True when every field is stored or filled in with a value that can be stored. */
  check() {
    for (const field of this.fields()) {
      const wrong = !field.filled && field.stored ? null : valueProblem(field.input.value);
      if (wrong !== null) { field.error.show(wrong); return false; }
    }
    return true;
  }

  /** One field for each `console:` name of `found`; the ones that stay keep their text. `stored`
   *  has the names that are stored, each with its time. */
  show(found, stored, approved) {
    const wanted = this.entry ? found.fields : [];
    for (const [name, field] of this.#fields) {
      if (wanted.includes(name)) continue;
      field.clear();
      field.element.remove();
      this.#fields.delete(name);
    }
    const before = this.#fields;
    this.#fields = new Map(wanted.map((name) => [name, before.get(name)
      ?? new CredentialField(name, stored.has(nameOf(name)), this.changed,
        this.numbered || name !== "token", approved, stored.get(nameOf(name)) ?? null)]));
    this.fields().forEach((field, place) => {
      if (field.numbered) field.number(place + 1, wanted.length);
      const there = this.second.set.children[place];
      if (there !== field.element) this.second.set.insertBefore(field.element, there ?? null);
    });
    this.second.set.hidden = wanted.length === 0;
    fill(this.second.placed, found.names.filter((name) => !name.startsWith("console:"))
      .map((name) => `${inSentence(name)}: a file placed by the operator`));
    setText(this.second.text, explain(found, this.entry));
    fill(this.third.names, found.names.map(inSentence));
    this.third.listed.hidden = found.names.length === 0;
  }
}
