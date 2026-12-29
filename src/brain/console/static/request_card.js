// The card in which a person decides (`docs/work/M13-30.md` decision 4). Every word in it is the
// page's own: nothing that a client or a source gave is in it, but for the number.

import { askFirst } from "./confirm_dialog.js";
import { isOff, make, setOff, setText, within } from "./dom.js";
import { holdToConfirm } from "./motion.js";
import { entryOf } from "./request_actions.js";
import { doesSentence } from "./request_offer.js";

const QUIET = 1000;
const CONFIRMS = "It also confirms its settings.";
const IN_YOUR_NAME = "Once you confirm, it is carried out in your name, also when the client that "
  + "asked is switched off meanwhile.";
const ELSEWHERE = "One of these credentials may go to an address that nobody has approved it for. "
  + "Look at 'Credentials' above before you confirm.";
const FIRST = "A credential of this deployment would be used that no other source uses.";
const HOLD = "To confirm, hold the button until it is full.";

/** A button that takes only a press which began while it could be used: not the end of one that was
 *  on its way before the view changed, and not a key that is held down. */
function press(className, text, run) {
  const control = make("button", className, text);
  control.type = "button";
  const fits = { pointer: null, key: null }; // whether the press under way with each may count
  control.addEventListener("pointerdown", () => { fits.pointer = !isOff(control); });
  control.addEventListener("keydown", (event) => {
    if (event.key !== " " && event.key !== "Enter") return;
    if (event.repeat) event.preventDefault();
    else fits.key = !isOff(control);
  });
  control.addEventListener("click", (event) => {
    const by = event.detail > 0 ? "pointer" : "key"; // a screen reader's has neither before it
    const now = fits[by] !== false && !isOff(control);
    fits[by] = null;
    if (now) run();
  });
  return {
    control,
    stop() {
      for (const by of Object.keys(fits)) if (fits[by] !== null) fits[by] = false;
    },
  };
}

/** "Confirm" and "Reject" for the request `number`. `confirm` and `reject` run for the act of a
 *  person alone. */
export function decisionCard(number, { confirm, reject }) {
  const label = `Confirm request ${number}`;
  const lines = make("div", "stack-small");
  const why = make("p", "decide-why");
  why.tabIndex = -1;
  const no = press("secondary", `Reject request ${number}`, reject);
  const click = press("primary", label, confirm);
  const held = make("button", "hold fx");
  held.type = "button";
  held.append(make("span", "", label));
  let said = []; // the texts of the lines, for the dialog too
  const hold = { control: held, ...holdToConfirm(held, confirm,
    () => askFirst({ title: `${label}?`, lines: said, act: label }, () => {
      if (!isOff(held)) confirm();
    })) };
  const row = within(make("div", "actions decide-actions"), no.control);
  const element = within(make("section", "card stack-small request-decision"),
    make("h2", "", "Your decision"), lines, row);
  let shape = "";
  let usable = false; // by the offer; the second below comes on top of it
  let timer = 0;

  const each = [no, click, hold];
  const letGo = () => { for (const one of each) one.stop(); };
  const set = () => {
    for (const one of each) setOff(one.control, !usable || timer !== 0);
  };

  /** Nothing can be pressed for a second: what was on its way to something else hits nothing. */
  function pause() {
    letGo();
    clearTimeout(timer);
    timer = setTimeout(() => { timer = 0; set(); }, QUIET);
  }

  /** The lines, each touched only when it is another one. */
  function tell(request, way) {
    const texts = way === null ? [] : [
      ["", doesSentence(request)],
      request.source_detail?.unconfirmed === true
        && !request.steps.some((step) => entryOf(step)?.keeps) ? ["", CONFIRMS] : null,
      ["", IN_YOUR_NAME],
      way.first ? ["is-warning", FIRST] : null,
      way.elsewhere ? ["is-alarm", ELSEWHERE] : null,
      way.hold ? ["", HOLD] : null,
    ].filter((line) => line !== null);
    said = texts.map(([, text]) => text).filter((text) => text !== HOLD);
    if (JSON.stringify(texts) === lines.dataset.said) return;
    lines.dataset.said = JSON.stringify(texts);
    lines.replaceChildren(...texts.map(([className, text]) => make("p", className, text)));
  }

  return {
    element,
    why,
    letGo,
    /** Show what `offer` has, confirmed the way `way` says (request_offer.js); `way` is null when
     *  the request cannot be confirmed. `anew` when the view was filled or has changed. */
    show(request, offer, way, anew) {
      element.hidden = !offer.reject && offer.why === null;
      no.control.hidden = !offer.reject;
      tell(request, way);
      const confirming = way?.hold ? hold : click;
      setText(why, offer.why ?? "");
      const place = offer.confirm ? confirming.control : why;
      if (place.parentElement !== row) {
        for (const other of [why, click.control, held]) if (other !== place) other.remove();
        row.append(place);
      }
      const now = JSON.stringify([offer.reject, offer.confirm, way, offer.on]);
      const changed = now !== shape;
      shape = now;
      if (offer.on && !usable) hold.reset();
      usable = offer.on;
      if (anew || changed) pause();
      set();
    },
    close() { clearTimeout(timer); },
  };
}
