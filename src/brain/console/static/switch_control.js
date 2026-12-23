// The on/off switch of one source. It moves on the click, does nothing while it waits for the
// answer, and then shows the state the server answered.

import { Dropped, Failure, switchSource, task, validId } from "./api.js";
import { identify, isWaiting, make, setText, setWaiting, within } from "./dom.js";
import { inSentence } from "./format.js";
import { READY, stateLabel, switchable, switched } from "./source_text.js";
import { say, warn } from "./toasts.js";

/** `nameId` labels the switch and `reasonId` says why it is disabled; `answered(source, now)` gets
 *  the server's answer. */
export function sourceSwitch(nameId, reasonId, answered) {
  const input = make("input", "switch fx");
  input.type = "checkbox";
  input.setAttribute("role", "switch");
  const label = make("span", "switch-state");
  input.setAttribute("aria-labelledby", `${nameId} ${identify(label)}`);
  const element = within(make("label", "switch-line"), input, label);
  let source = null;

  const show = () => {
    input.checked = source.state === "on";
    input.disabled = !switchable(source) || !validId(source.id);
    setText(label, stateLabel(source.state));
    const reason = input.disabled && !READY.has(source.credential_state);
    if (reason) input.setAttribute("aria-describedby", reasonId);
    else input.removeAttribute("aria-describedby");
  };

  input.addEventListener("click", (event) => { if (isWaiting(input)) event.preventDefault(); });
  input.addEventListener("change", async () => {
    const on = input.checked;
    try {
      const name = inSentence(source.name);
      setText(label, on ? "On" : "Off");
      setWaiting(input, true);
      // The outcome is told even when the operator has gone to another view of this session.
      const answer = await switchSource(task(), source.id, on);
      setWaiting(input, false);
      answered(answer.source, answer.now);
      say(switched(name, answer.source, answer.now));
    } catch (error) {
      setWaiting(input, false);
      show();
      if (error instanceof Dropped) return;
      if (!(error instanceof Failure)) throw error;
      warn(error.message);
    }
  });

  return { element, update(next) { source = next; if (!isWaiting(input)) show(); } };
}
