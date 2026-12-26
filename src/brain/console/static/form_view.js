// Add or edit a source: its settings, its credential, then approve, test and switch on.

import { Dropped, Failure, listSources, readForForm, switchSource, task, testSource }
  from "./api.js";
import { closeDialog } from "./confirm_dialog.js";
import { isWaiting, make, setText, setWaiting } from "./dom.js";
import { ENTRY_OFF, FormCredentials } from "./form_credentials.js";
import { approveCard, credentialCard, showFailure, sourceCard } from "./form_fields.js";
import { holdInstead } from "./form_hold.js";
import { CHANGED, adopt, fingerprint, isApproved, mayGoOn, pinned, saveAndApprove, take, tested,
  writes } from "./form_save.js";
import { inSentence, settingsText, typeLabel } from "./format.js";
import { LOSSY, lossy, readObject } from "./json_scan.js";
import { load } from "./load.js";
import { references } from "./references.js";
import { ACTS } from "./review_dialog.js";
import { READY, switched } from "./source_text.js";
import { hint, template } from "./templates.js";
import { say, warn } from "./toasts.js";

const [SAVE, TEST, SWITCH, DONE] = [0, 1, 2, 3];

/** `id` is null for a new source. */
export function openForm(shell, id) {
  const box = make("div", "handoff fx");
  const content = make("div", "content stack");
  const form = { id: null, name: "", digest: "", sourceState: "", saved: null, state: "draft", now: "",
    credentialState: "", nextSync: null, stored: new Map(), meant: new Map(), last: null, type: "",
    unconfirmed: false, shown: null };
  const filled = {}; // each schedule as the server has it, and as its field shows it
  let proposed = "";
  let step = SAVE;
  let stale = false; // the settings changed elsewhere: only "Load the current settings" goes on
  let unsafe = false; // the stored settings do not survive JSON.parse
  let [first, second, third, credentials] = [null, null, null, null];
  let takeBack = () => {}; // the button that has to be held, when it is there

  const view = {
    closed: false,
    blocked: () => true,
    refresh: null,
    expire() { closeDialog(); takeBack(); credentials?.clear(); },
    close() { view.closed = true; takeBack(); credentials?.clear(); },
  };

  const inputOf = (name) => first.fields[name].control;
  const parsed = () => readObject(inputOf("settings").value);

  function setStep(next) {
    step = next;
    showStep();
  }

  function showStep() {
    const read = parsed();
    const none = read.value !== undefined && references(read.value).names.length === 0;
    setText(third.main, [none ? "Save" : "Save and approve credential", "Test connection",
      "Switch on", "Back to the source"][step]);
    third.skip.hidden = true;
    third.load.hidden = !stale;
  }

  /** A field changed: back to the first step. */
  function edited() {
    takeBack();
    if (step !== SAVE) third.report.clear();
    setStep(SAVE);
  }

  /** The checked values of the form, or null after showing what is wrong at its field. */
  function checked() {
    const refuse = (name, text) => { first.fields[name].error.show(text); return null; };
    // A field of one line drops a line break: the name of a source that exists is the server's.
    const name = form.id === null ? inputOf("name").value : form.name;
    if (form.id === null && name.trim() === "") return refuse("name", "Enter a name.");
    if (form.type === "") return refuse("connector_type", "Choose a type.");
    if (unsafe) return refuse("settings", LOSSY);
    const { value, problem } = parsed();
    if (problem !== undefined) return refuse("settings", problem);
    const found = references(value);
    if (found.problem !== null) return refuse("settings", found.problem);
    if (!credentials.entry && found.fields.length > 0) return refuse("settings", ENTRY_OFF);
    if (!credentials.check()) return null;
    const cron = (each) => (inputOf(each).value === filled[each]?.shown ? filled[each].value
      : inputOf(each).value.trim() || null);
    return { names: found.names, values: { name, connector_type: form.type, settings: value,
      schedule: cron("schedule"), reconcile_schedule: cron("reconcile_schedule") } };
  }

  function clearErrors() {
    for (const each of Object.values(first.fields)) each.error.clear();
    credentials.clearErrors();
  }

  /** Run `action` with the form locked, and show where and why it failed. */
  async function run(action) {
    if (isWaiting(third.main)) return;
    let credential = null;
    let failure = null;
    for (const each of [third.main, third.skip, third.load]) setWaiting(each, true);
    first.set.disabled = true;
    second.set.disabled = true;
    try {
      await action(task(view), (field) => { credential = field; });
    } catch (error) {
      if (!(error instanceof Dropped)) failure = error;
    }
    for (const each of [third.main, third.skip, third.load]) setWaiting(each, false);
    first.set.disabled = false;
    second.set.disabled = false;
    if (view.closed || failure === null) return;
    if (!(failure instanceof Failure)) throw failure;
    if (failure.code === "changed") { stale = true; setStep(SAVE); }
    warn(failure.code === "changed" ? CHANGED : failure.message);
    showFailure(first.fields, failure, credential);
  }

  /** The button is held, and says why; each change of the form takes it back. */
  function hold({ words, print }) {
    const stop = holdInstead(third.main, words, () => { takeBack = () => {}; save(print); });
    takeBack = () => { takeBack = () => {}; stop(); };
  }

  /** `agreed`: the values of which a person has just said that a stored credential goes with them. */
  async function save(agreed = null) {
    takeBack();
    clearErrors();
    const ready = checked();
    if (ready === null) return;
    let asked = null;
    await run(async (which, at) => {
      const act = ready.names.length === 0 ? ACTS.save : ACTS.approve;
      const fields = credentials.fields();
      if (writes(form, ready.values, fields)) {
        const may = await mayGoOn(which, form, ready.values, act, fields, agreed);
        if (!may.on) { asked = may; return; }
      }
      await saveAndApprove(which, form, ready.values, ready.names, fields,
        { created: becomeEdit, at });
      if (!READY.has(form.credentialState)) {
        throw new Failure("The credential is not ready yet. Check that every one is stored.");
      }
      say(ready.names.length === 0 ? `${inSentence(form.name)} is saved.`
        : `${inSentence(form.name)} is saved and its credential is approved.`);
      setStep(TEST);
    });
    if (asked?.words && !view.closed) hold(asked);
  }

  /** Run `action` on the settings that the server has. Those that nobody has confirmed are the ones
   *  in the fields: a change of a field goes back to the first step. */
  async function onStored(act, action) {
    if (!form.unconfirmed) { await run(action); return; }
    clearErrors();
    const ready = checked();
    if (ready === null) return;
    await run(async (which) => {
      if ((await mayGoOn(which, form, ready.values, act)).on) await action(which);
    });
  }

  const test = () => onStored(ACTS.test, async (which) => {
    third.skip.hidden = true;
    third.report.running();
    try {
      const report = await testSource(which, form.id, tested(form));
      form.unconfirmed = false; // the person confirmed them by it
      third.report.show(report);
      if (report.passed === true) setStep(form.state === "on" ? DONE : SWITCH);
      else third.skip.hidden = form.state === "on";
    } catch (error) {
      third.report.clear();
      throw error;
    }
  });

  const switchOn = () => onStored(ACTS.enable, async (which) => {
    const answer = await switchSource(which, form.id, true, pinned(form));
    take(form, answer);
    say(switched(inSentence(form.name), answer.source, answer.now));
    if (form.state === "on") setStep(DONE);
  });

  function next() {
    if (stale) {
      warn("Load the current settings first. The text you typed stays until then.");
    } else if (step === SAVE) save();
    else if (step === TEST) test();
    else if (step === SWITCH) switchOn();
    else shell.go(`#/sources/${form.id}`);
  }

  /** The new source exists: from here on this is its edit form, and nothing creates it again. */
  function becomeEdit() {
    shell.renamed(`#/sources/${form.id}/edit`);
    inputOf("name").readOnly = true;
    const type = first.fields.connector_type;
    const input = make("input");
    input.type = "text";
    input.value = typeLabel(form.type);
    input.readOnly = true;
    input.id = type.control.id;
    type.control.replaceWith(input);
    type.control = input;
    type.error.input = input;
    heading();
  }

  function heading() {
    const text = form.id === null ? "Add a source" : `Edit ${inSentence(form.name)}`;
    shell.header.set(text, "", text);
  }

  /** What the settings refer to. Text that is not JSON yet changes nothing, so that a half-typed
   *  setting does not lose a typed credential. */
  function showReferences() {
    const { value } = parsed();
    if (value !== undefined) credentials.show(references(value), form.stored, isApproved(form));
  }

  function build(types, entry, unconfirmed) {
    credentials?.clear();
    takeBack();
    form.meant = new Map();
    first = sourceCard(types);
    second = credentialCard();
    third = approveCard({ next, anyway: switchOn, reload });
    credentials = new FormCredentials(second, third, entry, edited, unconfirmed);
    for (const [name, each] of Object.entries(first.fields)) {
      each.control.addEventListener("input", () => {
        each.error.clear();
        if (name === "settings") showReferences();
        edited();
      });
    }
    content.replaceChildren(first.element, second.element, third.element);
    if (!content.isConnected) box.append(content);
  }

  function choose(type) {
    const settings = inputOf("settings");
    form.type = type;
    if (settings.value === proposed) settings.value = template(type);
    proposed = template(type);
    setText(first.typeHint, hint(type));
    first.typeHint.hidden = first.typeHint.textContent === "";
    showReferences();
  }

  function showNew(answer) {
    build(answer.connector_types, answer.credential_entry === true, false);
    const type = inputOf("connector_type");
    type.addEventListener("change", () => { choose(type.value); showStep(); });
    choose(answer.connector_types.length > 0 ? type.value : "");
    setStep(SAVE);
  }

  /** Fill the form from the source as the server has it: its digest is now the form's. */
  function showExisting({ answer, text }) {
    const source = answer.source;
    if (source.state === "removed") throw new Failure("This source is removed.");
    build(null, answer.credential_entry === true, Boolean(source.unconfirmed));
    form.type = source.connector_type;
    const settings = source.settings;
    form.shown = null;
    adopt(form, answer, fingerprint({ schedule: source.schedule,
      reconcile_schedule: source.reconcile_schedule, settings }));
    inputOf("name").value = source.name;
    inputOf("connector_type").value = typeLabel(source.connector_type);
    for (const name of ["name", "connector_type"]) inputOf(name).readOnly = true;
    for (const name of ["schedule", "reconcile_schedule"]) {
      inputOf(name).value = source[name] ?? "";
      filled[name] = { value: source[name], shown: inputOf(name).value };
    }
    inputOf("settings").value = settingsText(settings);
    setText(first.typeHint, hint(form.type));
    first.typeHint.hidden = first.typeHint.textContent === "";
    unsafe = lossy(text) !== null;
    stale = false;
    heading();
    showReferences();
    setStep(READY.has(form.credentialState) ? TEST : SAVE);
  }

  const reload = () => run(async (which) => {
    showExisting(await readForForm(which, form.id));
    third.main.focus();
  });

  shell.header.open({ back: "sources" });
  heading();
  if (id !== null) shell.header.set("Edit source", "", "Edit source");
  shell.main.replaceChildren(box);
  if (id === null) load(view, box, 2, listSources, showNew);
  else load(view, box, 2, (which) => readForForm(which, id), showExisting);
  return view;
}
