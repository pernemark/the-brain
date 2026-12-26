// The credentials that a request asks for (`docs/work/M13-30.md` decisions 2 and 3): one write-only
// field for each, and "Store". A value goes one way: typed, sent once, and out of its field in the
// same step. Storing confirms no request.

import { Failure, storeAsked } from "./api.js";
import { CredentialField } from "./credential_field.js";
import { button, make, setOff, setText, within } from "./dom.js";
import { valueProblem } from "./references.js";
import { askedOf, storeBody } from "./request_offer.js";
import { SINCE, STORED_NOW } from "./request_text.js";

const WHERE = "The client that asked never gets these values. They are stored for this source and "
  + "sent to the addresses above.";
const CONFIRMS = "Storing a credential also confirms these settings: from then on only a person can "
  + "change them, also when you reject the request.";

/** Put `children` in `parent`, which touches nothing when they are there: a field keeps the focus. */
function put(parent, children) {
  const there = [...parent.children];
  if (there.length === children.length && children.every((each, at) => each === there[at])) return;
  parent.replaceChildren(...children);
}

/** The settings of a `Detail`, and the state of the source in which it shows them, as one text. */
const viewOf = (detail) => JSON.stringify([detail?.settings_digest, detail?.source_state]);
const stateOf = (request) => viewOf(request.source_detail);

/** Which ones were stored: "Credentials 1 and 3 of 3 are stored. ". */
function told(places, count) {
  if (places.length === 0) return "";
  if (count === 1) return "The credential is stored. ";
  if (places.length === 1) return `Credential ${places[0]} of ${count} is stored. `;
  return `Credentials ${places.slice(0, -1).join(", ")} and ${places.at(-1)} of ${count} are `
    + "stored. ";
}

/** `typed()` runs when a field gets or loses text, `store()` when the person presses "Store". */
export function requestCredentials(typed, store) {
  const element = make("section", "card stack request-fields");
  const list = make("div", "stack");
  const confirms = make("p", "hint", CONFIRMS);
  const press = button("primary", "Store", () => { if (!off) store(); });
  const entry = [make("h2", "", "Enter the credentials"), list, make("p", "hint", WHERE),
    within(make("div", "actions"), press, confirms)];
  let fields = []; // those on the screen: `{field, about, name}`
  let shown = ""; // the settings that they are for, and the state in which their source was shown
  const stored = new Map(); // by name: since when each value is stored that this view stored
  let last = ""; // the settings and the state in the last answer to a value of this view
  let off = false;

  let some = false; // whether a field has text
  function edited() {
    const now = fields.some(({ field }) => field.filled);
    if (now === some) return;
    some = now;
    typed();
  }

  /** Whether this view stored it: while the time and the state are those of its own answer. */
  const mine = (each) => stored.has(each.name) && stored.get(each.name) === each.stored_at
    && last === shown;

  function fieldOf(each) {
    const field = new CredentialField(each.field, false, edited, true);
    const about = make("p");
    field.input.before(about);
    return { field, about, name: each.name };
  }

  /** The field of the credential `each`, and what is known of what is stored. */
  function tell({ field, about }, each, place, count) {
    field.number(place + 1, count);
    field.setStored(each.stored === true, true, each.stored_at);
    const since = SINCE.get(each.settings_since);
    const own = mine(each);
    about.hidden = each.stored !== true;
    setText(about, own ? STORED_NOW : since.text);
    about.className = !own && since.warns ? "is-warning has-sign" : "hint";
  }

  const clear = () => {
    const had = fields.some(({ field }) => field.filled);
    for (const { field } of fields) { field.clear(); field.error.clear(); }
    some = false;
    return had;
  };

  /** Take the settings of `request` for `mine`, before anything of it is on the screen. */
  function learn(request) {
    shown = stateOf(request);
  }

  return {
    element,
    mine,
    learn,
    /** Whether the source of `request` is as in the last answer to a value of this view. */
    left: (request) => last !== "" && stateOf(request) === last,
    typed() {
      some = fields.some(({ field }) => field.filled);
      return some;
    },
    /** Empty every field. True when one had text. */
    clear,
    /** Another look at the request is on the screen from now on; `offered` says whether it has the
     *  fields. With `same` it differs in what is stored alone, and a field keeps its text. */
    take(request, offered, same) {
      const asked = offered ? askedOf(request) : [];
      learn(request);
      const before = same ? fields : [];
      fields = asked.map((each) => before.find(({ name }) => name === each.name) ?? fieldOf(each));
      put(list, fields.map(({ field }) => field.element));
      asked.forEach((each, place) => tell(fields[place], each, place, asked.length));
      confirms.hidden = request.source_detail?.unconfirmed !== true;
      element.style.removeProperty("min-height");
      put(element, entry);
      element.hidden = !offered;
    },
    /** The fields go. True when one had text. */
    hide() {
      element.hidden = true;
      return clear();
    },
    /** The fields go and their place stays, with these words: what stands below does not move. */
    leave(words) {
      if (element.hidden || !list.isConnected) return;
      element.style.setProperty("min-height", `${element.getBoundingClientRect().height}px`);
      element.replaceChildren(make("p", "", words));
    },
    setOff(now) {
      off = now;
      setOff(press, now);
      for (const { field } of fields) field.input.readOnly = now;
    },
    /** What is wrong with what was typed is said at its field, and nothing is sent then. */
    check() {
      const filled = fields.filter(({ field }) => field.filled);
      for (const { field } of filled.length > 0 ? filled : fields.slice(0, 1)) {
        const wrong = valueProblem(field.input.value);
        if (wrong !== null) { field.error.show(wrong); return false; }
      }
      return true;
    },
    /** Send each value that was typed, one after the other, for the settings of `request`, which is
     *  the one on the screen, and give the words for it. Each is sent with the state of the source
     *  in the answer to the one before (`docs/work/M13-41.md` decision 6). Stops with a
     *  `Failure` at the first that is not taken: `before` has the words for what was stored until
     *  then, and for which one it is. */
    async send(which, request) {
      const { id, settings_digest: digest } = request.source_detail;
      let state = request.source_state;
      if (last !== stateOf(request)) stored.clear(); // somebody else came between
      const count = fields.length;
      const done = [];
      for (const [place, { field, name }] of fields.entries()) {
        if (!field.filled) continue;
        stored.delete(name); // from here on nobody knows which value is there
        const sent = storeAsked(which, id, field.field, storeBody(request, field.input.value, state));
        field.clear();
        try {
          const { source } = await sent;
          if (source.id !== id || source.settings_digest !== digest) {
            // It counts as `changed`, but it was an answer to say that something was stored.
            throw Object.assign(new Failure("", { status: 409, code: "changed" }), { unsure: true });
          }
          state = source.source_state;
          last = viewOf(source);
          stored.set(name, source.references.find((each) => each.name === name)?.stored_at);
        } catch (error) {
          if (count > 1) error.before = `${told(done, count)}Credential ${place + 1} of ${count}: `;
          throw error;
        }
        done.push(place + 1);
      }
      return told(done, count).trim();
    },
  };
}
