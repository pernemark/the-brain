// The sign-in card. The token goes from the field to the API module and stays nowhere else.

import { Dropped, signIn } from "./api.js";
import { identify, isWaiting, make, setWaiting, within } from "./dom.js";
import { FieldError } from "./field_error.js";

/** `{element, input, close}`; `accepted` runs when the server took the token. `text` says why the
 *  card is there. */
export function signInCard(text, accepted) {
  const owner = { closed: false };
  const input = make("input");
  input.type = "password";
  input.setAttribute("autocomplete", "off");
  const label = make("label", "", "Operator token");
  label.htmlFor = identify(input);
  const error = new FieldError(input);
  const submit = make("button", "primary", "Sign in");
  submit.type = "submit";
  const heading = make("h2", "", "Sign in");
  const element = within(make("form", "card stack sign-in"), heading, make("p", "secondary", text),
    within(make("div", "field"), label, input, error.element),
    within(make("div", "actions"), submit));
  element.setAttribute("aria-labelledby", identify(heading));
  element.noValidate = true;
  element.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (isWaiting(submit)) return;
    error.clear();
    setWaiting(submit, true);
    const attempt = signIn(input.value, owner);
    input.value = "";
    try {
      await attempt;
      owner.closed = true;
      accepted();
    } catch (failure) {
      if (failure instanceof Dropped) return;
      if (failure.status === undefined) throw failure;
      error.show(failure.message);
    } finally {
      setWaiting(submit, false);
    }
  });
  return { element, input, close() { owner.closed = true; input.value = ""; } };
}
