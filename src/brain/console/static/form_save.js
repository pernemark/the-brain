// The steps of "Save and approve", in order, stopping at the first that fails.
//
// The approval is for what the form shows. `form.digest` is taken from two places only: the answer
// that filled the form, and the answer to the page's own POST or PUT of these settings. Storing a
// credential and approving send that digest, and an answer that carries another one stops here.

import { Failure, approve, createSource, storeCredential, updateSource } from "./api.js";
import { nameOf } from "./references.js";

const NEEDS_APPROVAL = new Set(["unapproved", "outdated"]);
export const CHANGED = "These settings were changed somewhere else since this form was filled. "
  + "Nothing was approved.";

const changed = () => new Failure(CHANGED, { status: 409, code: "changed" });

/** The part of the form that an update sends; equal text means nothing to update. */
export const fingerprint = (values) =>
  JSON.stringify([values.schedule, values.reconcile_schedule, values.settings]);

/** What every answer says about the source, apart from the digest. */
function take(form, answer) {
  form.now = answer.now;
  form.state = answer.source.state;
  form.credentialState = answer.source.credential_state;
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
      expected_digest: form.digest, schedule, reconcile_schedule, settings,
    });
    adopt(form, answer, fingerprint(values));
  }
  for (const field of fields.filter((each) => each.filled)) {
    at(field);
    const request = storeCredential(which, form.id, field.field, {
      expected_digest: form.digest, value: field.input.value,
    });
    field.clear();
    const answer = await request;
    if (answer.source.settings_digest !== form.digest) throw changed();
    take(form, answer);
    field.setStored(form.stored.has(nameOf(field.field)));
  }
  at(null);
  if (NEEDS_APPROVAL.has(form.credentialState)) {
    const answer = await approve(which, form.id, {
      expected_digest: form.digest, references: names,
    });
    if (answer.source.settings_digest !== form.digest) throw changed();
    take(form, answer);
  }
}
