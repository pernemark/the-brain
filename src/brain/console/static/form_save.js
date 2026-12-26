// The steps of "Save and approve", in order, stopping at the first that fails.
//
// The approval is for what the form shows. `form.digest` is taken from two places only: the answer
// that filled the form, and the answer to the page's own POST or PUT of these settings. Storing a
// credential and approving send that digest, and an answer that carries another one stops here.
//
// `form.sourceState` says which state of the source the form knows: that of the answer that filled
// it, and then of each answer to a request of its own (`docs/work/M13-40.md` decision 4). Each of
// them was refused unless it named the one before, so what anybody else did in between is found, and
// a stored credential is never approved on a view from before it was entered for other settings.
//
// A form that was filled from settings that nobody has confirmed (`form.unconfirmed`) shows them in
// a dialog before its first request that writes: as they are in the form, with what the server says
// about exactly these. `form.shown` is what the person was shown and went on with.

import { Failure, approve, checkSource, createSource, storeCredential, updateSource }
  from "./api.js";
import { nameOf } from "./references.js";
import { askSettings } from "./review_dialog.js";
import { READY } from "./source_text.js";

const NEEDS_APPROVAL = new Set(["unapproved", "outdated"]);
/** True for each of the form's requests, and also when an approval was made and its answer lost. */
export const CHANGED = "This source has changed since this form was filled, or an answer was lost. "
  + "Load the current settings to see what is saved and approved. A stored credential may have been "
  + "entered for other settings: when you are not sure, enter it again.";

const changed = () => new Failure(CHANGED, { status: 409, code: "changed" });

/** The part of the form that an update sends; equal text means nothing to update. */
export const fingerprint = (values) =>
  JSON.stringify([values.schedule, values.reconcile_schedule, values.settings]);

/** What the answer to a request of the form says about the source, apart from the digest. */
export function take(form, answer) {
  form.now = answer.now;
  form.sourceState = answer.source.source_state;
  form.state = answer.source.state;
  form.credentialState = answer.source.credential_state;
  form.unconfirmed = Boolean(answer.source.unconfirmed);
  form.nextSync = answer.source.next_sync_at;
  form.stored = new Set((answer.source.references ?? [])
    .filter((entry) => entry.stored === true).map((entry) => entry.name));
}

/** Take over the answer that fills the form, or that of its own POST or PUT: digest included. */
export function adopt(form, answer, values) {
  form.id = answer.source.id;
  form.name = answer.source.name;
  form.digest = answer.source.settings_digest;
  form.saved = values;
  take(form, answer);
}

/** Whether the person was shown, before a request with `form.digest`, the settings of it. */
const wasShown = (form, print) => form.shown !== null && form.shown === print;
/** What a test of the settings that the server has says of them. */
export const tested = (form) =>
  ({ expected_digest: form.digest, unconfirmed_shown: wasShown(form, form.saved) });
/** What every other request about them says. */
export const pinned = (form) => ({ ...tested(form), shown_state: form.sourceState });
/** Whether what is stored is approved for the settings that the server has. Not known, while
 *  another credential is missing, counts as no. */
export const isApproved = (form) => READY.has(form.credentialState);

/** True when `act` may go on with `values`: a person has confirmed them, or does so now. */
export async function shownFirst(which, form, values, act) {
  const print = fingerprint(values);
  if (!form.unconfirmed || wasShown(form, print)) return true;
  const { review } = await checkSource(which, values);
  if (!(await askSettings({ ...values, review }, act))) return false;
  form.shown = print;
  return true;
}

/** Each field says whether its credential is stored, and approved for the saved settings. */
function tellStored(form, fields) {
  for (const field of fields) field.setStored(form.stored.has(nameOf(field.field)), isApproved(form));
}

/** Whether saving `values` sends anything at all. */
export const writes = (form, values, fields) => form.saved !== fingerprint(values)
  || fields.some((each) => each.filled) || NEEDS_APPROVAL.has(form.credentialState);

/** Save `values` and the entered credentials, then approve `names`. `fields` are the credential
 *  fields; `created` runs once the source exists. `at(field)` says which credential is in hand. */
export async function saveAndApprove(which, form, values, names, fields, { created, at }) {
  const { schedule, reconcile_schedule, settings } = values;
  if (form.id === null) {
    const answer = await createSource(which, {
      name: values.name, connector_type: values.connector_type, schedule, reconcile_schedule,
      settings,
    });
    adopt(form, answer, fingerprint(values));
    created();
  } else if (form.saved !== fingerprint(values)) {
    const answer = await updateSource(which, form.id, {
      expected_digest: form.digest, unconfirmed_shown: wasShown(form, fingerprint(values)),
      shown_state: form.sourceState, schedule, reconcile_schedule, settings,
    });
    adopt(form, answer, fingerprint(values));
  }
  tellStored(form, fields);
  for (const field of fields.filter((each) => each.filled)) {
    at(field);
    const request = storeCredential(which, form.id, field.field, {
      ...pinned(form), value: field.input.value,
    });
    field.clear();
    const answer = await request;
    if (answer.source.settings_digest !== form.digest) throw changed();
    take(form, answer);
    tellStored(form, fields);
  }
  at(null);
  if (NEEDS_APPROVAL.has(form.credentialState)) {
    const answer = await approve(which, form.id, { ...pinned(form), references: names });
    if (answer.source.settings_digest !== form.digest) throw changed();
    take(form, answer);
    tellStored(form, fields);
  }
}
