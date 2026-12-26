// The three cards of the form, as elements. What they do is in form_view.js.

import { typeLabel } from "./format.js";
import { button, identify, make, within } from "./dom.js";
import { FieldError } from "./field_error.js";
import { reportBox } from "./test_report.js";

/** A labelled control with its hint and the place of its error. */
function field(label, control, hint = "") {
  const element = make("div", "field");
  const title = make("label", "", label);
  title.htmlFor = identify(control);
  const note = make("p", "hint", hint);
  const error = new FieldError(control, hint === "" ? "" : identify(note));
  within(element, title, control);
  if (hint !== "") element.append(note);
  element.append(error.element);
  return { element, control, error, note };
}

function textInput() {
  const input = make("input");
  input.type = "text";
  input.setAttribute("autocomplete", "off");
  input.setAttribute("spellcheck", "false");
  return input;
}

function settingsInput() {
  const area = make("textarea", "code");
  area.rows = 13;
  area.setAttribute("autocomplete", "off");
  area.setAttribute("spellcheck", "false");
  return area;
}

/** Say at its field why an act failed; `credential` is the field of the value that was in hand. */
export function showFailure(fields, failure, credential) {
  let place = failure.field === "references" ? "settings" : failure.field;
  if (failure.code === "name_taken") place = "name";
  if (place === "value" || (place === null && credential !== null && failure.code !== "changed")) {
    credential?.error.show(place === null ? "Enter the value again." : failure.message);
  } else if (place !== null) {
    fields[place].error.show(failure.message);
  }
}

/** Card 1. `types` are the registered types of a new source, or null when editing. */
export function sourceCard(types) {
  const type = types === null ? textInput() : make("select");
  for (const each of types ?? []) {
    const option = make("option", "", typeLabel(each));
    option.value = String(each);
    type.append(option);
  }
  const fields = {
    name: field("Name", textInput()),
    connector_type: field("Type", type),
    schedule: field("Sync schedule", textInput(), "Cron, in UTC. Empty: no schedule."),
    reconcile_schedule: field("Reconcile schedule", textInput(),
      "Cron, in UTC. Empty: no schedule."),
    settings: field("Settings", settingsInput(), "One JSON object. A credential is named, not "
      + "written here: \"console:token\" means the field Access token below."),
  };
  const typeHint = make("p", "hint");
  fields.settings.element.append(typeHint);
  const set = within(make("fieldset", "plain stack"),
    ...Object.values(fields).map((each) => each.element));
  const element = within(make("section", "card stack"), make("h2", "", "1. Source"), set);
  return { element, set, fields, typeHint };
}

/** Card 2: the credential fields come and go with the settings. */
export function credentialCard() {
  const set = make("fieldset", "plain stack");
  const text = make("p", "secondary");
  const placed = make("ul", "names");
  const element = within(make("section", "card stack"), make("h2", "", "2. Credential"), set,
    placed, text);
  return { element, set, text, placed };
}

/** Card 3: what will be approved, the main button and the test's result. */
export function approveCard({ next, anyway, reload }) {
  const names = make("ul", "names");
  const listed = within(make("div"), make("p", "secondary", "Approval covers:"), names);
  const main = button("primary", "Save", next);
  const skip = button("secondary", "Switch on anyway", anyway);
  const load = button("secondary", "Load the current settings", reload);
  const report = reportBox();
  const element = within(make("section", "card stack"),
    make("h2", "", "3. Approve, test, switch on"),
    make("p", "secondary", "Approval lets this source read this credential for these settings "
      + "only. Changing the settings asks again."),
    listed, within(make("div", "actions"), main, skip, load), report.element);
  skip.hidden = true;
  load.hidden = true;
  return { element, listed, names, main, skip, load, report };
}
