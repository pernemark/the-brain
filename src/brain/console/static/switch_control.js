// The on/off switch of one source. It moves on the click, does nothing while it waits for the
// answer, and then shows the state the server answered.

import { Dropped, Failure, readSource, switchSource, task, validId, writeMark } from "./api.js";
import { identify, isWaiting, make, setText, setWaiting, within } from "./dom.js";
import { inSentence } from "./format.js";
import { READY, stateLabel, switchable, switched } from "./source_text.js";
import { say, warn } from "./toasts.js";

/** The server has other settings than the page shows: read the source again, once, for
 *  `answered(source, now)`. Nothing is sent again: the person looks first. An answer that may be
 *  older than a write of this page is not used, and a reading that does not work has no message of
 *  its own, since the 30-second refresh says so. */
export async function readAgain(id, answered) {
  const mark = writeMark();
  try {
    const answer = await readSource(task(), id);
    if (writeMark() === mark) answered(answer.source, answer.now);
  } catch (error) {
    if (!(error instanceof Dropped || error instanceof Failure)) throw error;
  }
}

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
      const answer = await switchSource(task(), source.id, on, source.settings_digest);
      setWaiting(input, false);
      answered(answer.source, answer.now);
      say(switched(name, answer.source, answer.now));
    } catch (error) {
      setWaiting(input, false);
      show();
      if (error instanceof Dropped) return;
      if (!(error instanceof Failure)) throw error;
      warn(error.message);
      if (error.code === "changed") await readAgain(source.id, answered);
    }
  });

  return { element, update(next) { source = next; if (!isWaiting(input)) show(); } };
}
