// The dialog before a person's act on settings that nobody has confirmed (`docs/work/M13-28.md`
// decision 5). Nothing of the act is sent before the person has gone on in it.

import { scheduleParts } from "./client_text.js";
import { closeDialog, showDialog } from "./confirm_dialog.js";
import { button, identify, make, within } from "./dom.js";
import { typeLabel } from "./format.js";
import { holdToConfirm } from "./motion.js";
import { accessPart, boxed, credentialsPart, needsHold, placesPart, problemsOf, settingsPart }
  from "./review_box.js";

const INTRO = "This source was added over MCP. No person has confirmed its settings. Look at them "
  + "before they are used: when you go on, you confirm them.";
const ELSEWHERE = "A credential would go to an address for which it may not be approved.";
/** What each act is called on its button. */
export const ACTS = Object.freeze({
  enable: "switch on", test: "test", save: "save", approve: "save, and approve the credential",
});

function facts(source) {
  const list = make("dl", "facts");
  for (const [name, value] of [
    ["Name", [boxed(source.name)]],
    ["Type", [typeLabel(source.connector_type)]],
    ["Sync schedule", scheduleParts(source.schedule)],
    ["Reconcile schedule", scheduleParts(source.reconcile_schedule)],
  ]) within(list, make("dt", "", name), within(make("dd"), ...value));
  return list;
}

/** The buttons for settings that can be confirmed. `goOn` runs once, for the person's own act.
 *  `reasons` make the sentences for which a click is not enough, with their end; none: it is. */
function decision(actions, cancel, act, reasons, goOn) {
  if (reasons.length === 0) {
    // The second click of a double click on what opened the dialog is no answer to it.
    const go = button("primary", `Confirm and ${act}`,
      (event) => { if (event.detail < 2) goOn(); });
    within(actions, go, cancel);
    return null;
  }
  const control = make("button", "hold fx");
  control.type = "button";
  control.append(make("span", "", `Hold to confirm and ${act}`));
  const said = (end) => within(make("div", "is-alarm stack-small"),
    ...reasons.map((words, at) => within(make("p"),
      ...words(at === reasons.length - 1 ? end : () => ""))));
  within(actions, said(() => "Hold the button to go on."), control, cancel);
  return holdToConfirm(control, goOn, () => {
    const asked = said(() => "Do you want to go on?");
    actions.replaceChildren(asked, cancel, button("danger", "Go on", goOn));
    cancel.setAttribute("aria-describedby", identify(asked));
    cancel.focus();
  });
}

/** Show `source`: its name, type, schedules, `settings`, and the `review` of exactly these. True
 *  when the person goes on, false for everything else that ends the dialog. `doubt` makes one more
 *  sentence for which a click is not enough (form_doubt.js). */
export function askSettings(source, act, doubt = null) {
  return new Promise((done) => {
    let agreed = false;
    let hold = null;
    const { connector_type: type, settings, review } = source;
    const heading = make("h2", "", "Settings that nobody has confirmed");
    const intro = make("p", "", INTRO);
    const dialog = make("dialog", "card dialog review-dialog");
    dialog.setAttribute("aria-labelledby", identify(heading));
    dialog.setAttribute("aria-describedby", identify(intro));
    const body = make("div", "review-body");
    body.tabIndex = 0;
    body.setAttribute("role", "region");
    body.setAttribute("aria-label", "What to look at");
    within(body, heading, intro);
    for (const [title, part] of [
      ["Where the platform reads", placesPart(type, review)],
      ["Who can see it", accessPart(review)],
      ["Where the credentials go", credentialsPart(review)],
      ["The source", facts(source)], // after what matters more: a client can make a name long
      ["All settings", settingsPart(settings)],
    ]) within(body, within(make("section", "stack-small"), make("h3", "", title), part));

    const actions = make("div", "actions review-actions");
    const cancel = button("secondary", "Cancel", closeDialog);
    const problems = problemsOf(type, settings, review);
    if (problems.length > 0) {
      const reasons = within(make("div", "is-alarm stack-small"), ...problems,
        make("p", "", "So these settings cannot be confirmed here. Change them in the form."));
      within(actions, reasons, cancel);
      cancel.setAttribute("aria-describedby", identify(reasons));
    } else {
      const reasons = [needsHold(review) ? (end) => [`${ELSEWHERE} ${end()}`] : null, doubt]
        .filter((words) => words !== null);
      hold = decision(actions, cancel, act, reasons, () => {
        agreed = true;
        closeDialog();
      });
    }
    within(dialog, body, actions);
    const shown = showDialog(dialog, cancel, () => { hold?.stop(); done(agreed); });
    if (!shown) done(false); // another dialog is open
  });
}

/** The digest, whether the person was shown that nobody has confirmed the settings, and for `enable`
 *  the state of the source in the same answer: a test has no key for it, since its answer has none. */
const said = (source, act, shown) => ({
  expected_digest: source.settings_digest, unconfirmed_shown: shown,
  ...(act === ACTS.enable ? { shown_state: source.source_state } : {}),
});

/** What a request about the settings of `source` says of them, or null when it must not be sent.
 *  `read` gives the source with its settings, from one answer. */
export async function confirmation(source, act, read) {
  if (!source.unconfirmed) return said(source, act, false);
  const whole = await read();
  // Somebody confirmed it since; the mark never comes back.
  if (!whole.unconfirmed) return said(source, act, false);
  return await askSettings(whole, act) ? said(whole, act, true) : null;
}
