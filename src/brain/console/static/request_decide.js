// The end of the view of one request: the credentials to enter, what became of the last act, and
// the decision (`docs/work/M13-30.md` decisions 1 to 5). What is offered is request_offer.js; here
// it is shown, sent once for one act of the person, and followed by a reading. Nothing is ever sent
// again by itself, and after an act nothing can be used before the server was read again.

import { Dropped, NOT_OPERATOR, confirmRequest, rejectRequest, task } from "./api.js";
import { closeDialog } from "./confirm_dialog.js";
import { isWaiting, make, setWaiting, within } from "./dom.js";
import { noticeLine } from "./notice_line.js";
import { requestCredentials } from "./request_credentials.js";
import { decisionCard } from "./request_card.js";
import { confirmBody, offerOf, wayOf } from "./request_offer.js";

const CLEARED = "What you typed was cleared.";
const NOT_READ = "The request could not be read again.";
const NO_REQUEST = "There is no such request.";
/** The end of what is said when the act was refused, and when nobody knows. */
const ENDS = {
  store: { refused: "This value was not stored.", unknown: "The value may have been stored." },
  confirm: { refused: "Nothing was confirmed.",
    unknown: "The request may have been confirmed." },
  reject: { refused: "Nothing was rejected.", unknown: "The request may have been rejected." },
};
/** The refusals by code: the words, and whether the view is filled anew by the next reading, with
 *  `all` whatever differs, with `own` when it is what is stored alone. */
const REFUSED = new Map([
  ["changed", { text: "This request or its source has changed.", ends: true, all: true }],
  ["removed", { text: "The source was removed.", ends: true, all: true }],
  ["asker_off", { text: "The client that asked for this is switched off.", ends: true, all: true }],
  ["expired", { text: "This request is too old. Nothing was done." }],
  ["already_decided", { text: "This request was decided already." }],
  ["not_ready", { text: "A credential is missing.", own: true }],
  ["not_counted", { text: "Nobody has counted in the last 24 hours what this would remove. Ask for "
    + "a count first.", ends: true, all: true }],
  ["not_found", { text: NO_REQUEST }],
]);

/** `credential_entry_off` says that no directory is set, that it cannot be read now, or that storing
 *  failed on the way, perhaps after the value was put in place: the words are true for each. */
const ENTRY_OFF = {
  store: "This server cannot store credentials now. The value may have been stored.",
  confirm: "This server cannot read its stored credentials now. Nothing was confirmed.",
};
const TRY_AGAIN = "Open this request again to try once more. If it stays so, ask whoever runs this "
  + "deployment.";
const LONGEST = "Credential 1 of 2 is stored. Credential 2 of 2: "
  + `${ENTRY_OFF.store} ${TRY_AGAIN}`;

/** What to say of an act that did not succeed, and what the next reading does. */
function outcome(kind, { status, code, unsure }) {
  const store = kind === "store";
  // No answer, one that cannot be read, or an error, whatever its code: it may have been done. A 503
  // of a write can come after its commit too.
  if (status === 0 || status >= 500) {
    const lost = status === 0 ? "No answer came." : "The server had an error.";
    return { text: `${lost} ${ENDS[kind].unknown}`, lost, own: store };
  }
  if (code === "credential_entry_off" && Object.hasOwn(ENTRY_OFF, kind)) {
    return { text: `${ENTRY_OFF[kind]} ${TRY_AGAIN}`, own: store };
  }
  let found = REFUSED.get(code) ?? { text: "The server refused the request." };
  if (status === 403) found = { text: NOT_OPERATOR };
  if (store && code === "not_found") found = { text: "There is no such source." };
  const text = store || found.ends ? `${found.text} ${ENDS[kind][unsure ? "unknown" : "refused"]}` : found.text;
  return { text, all: found.all, own: found.own || store };
}

/** `read(which)` reads the request and gives the answer to the view, which calls `take`, `same` or
 *  `outdate` here; `leave()` goes to the list; `view` is the open view. No reading that was sent
 *  before the end of an act is used after it: load.js drops one that spans a write, and while one
 *  is under way that this module or "Show it as it is now" sent, no act can begin. */
export function decisionPart(number, view, { read, leave }) {
  const line = noticeLine(LONGEST, "Read again");
  const credentials = requestCredentials(() => draw(), store);
  const card = decisionCard(number, { confirm, reject });
  const element = within(make("div", "stack decide"), credentials.element, line.element,
    card.element);
  element.hidden = true;
  const known = { outdated: false, refused: false, entryOff: false, waits: false };
  let request = null; // the one on the screen
  let offer = null;
  let paused = false; // the view is being shown as it is now
  let sending = ""; // the act that is under way
  let after = null; // what the next reading ends: `{text, cleared, acted, all, own, lost}`

  const hasFocus = () => element.contains(document.activeElement);
  /** Where the focus goes when what had it is not there any more. */
  function keepFocus(had, target) {
    if (had && !(hasFocus() && document.activeElement.checkVisibility())) {
      target.focus({ preventScroll: target === card.why });
    }
  }

  function draw(anew = false) {
    offer = offerOf(request,
      { ...known, waits: known.waits || paused, typed: credentials.typed() });
    credentials.setOff(!offer.on);
    card.show(request, offer, offer.clear ? wayOf(request, credentials.mine) : null, anew);
  }
  /** The fields go when they are not offered any more. True when one had text. */
  const drop = () => !offer.fields && !known.outdated && credentials.hide();
  const said = (text, cleared) =>
    [text, cleared ? CLEARED : ""].filter((part) => part !== "").join(" ");

  /** Read the request for the act that is over, and say so when that does not work. */
  async function readAfter() {
    if (isWaiting(line.button)) return;
    const { text, cleared } = after;
    setWaiting(line.button, true);
    try {
      await read(task(view));
    } catch (error) {
      if (error instanceof Dropped) return;
      if (error.status === undefined) throw error;
      if (after === null) return; // another reading worked meanwhile
      if (error.code === "not_found") line.say(NO_REQUEST, ["Show all requests", leave]);
      else line.say(`${said(text, cleared)} ${NOT_READ}`.trim(), ["Read again", readAfter]);
    } finally {
      setWaiting(line.button, false);
    }
  }

  /** One act: `send(which)` sends it and gives the words for when it was done. */
  async function act(kind, send) {
    if (sending !== "" || !offer.on) return;
    sending = kind;
    known.waits = true;
    after = null;
    closeDialog();
    line.say("");
    draw();
    try {
      after = { text: await send(task(view)), own: kind === "store", acted: true };
    } catch (error) {
      if (error instanceof Dropped) return; // the view or the session is over
      if (error.status === undefined) throw error;
      after = { ...outcome(kind, error), acted: true };
      after.text = `${error.before ?? ""}${after.text}`;
      known.refused ||= error.status === 403;
      known.entryOff ||= error.code === "credential_entry_off";
    } finally {
      sending = "";
    }
    const had = hasFocus();
    draw();
    after.cleared = drop();
    line.say(said(after.text, after.cleared));
    if (kind === "store" && had) line.text.focus();
    else keepFocus(had, line.text);
    await readAfter();
  }

  function store() {
    if (sending !== "" || !offer.fields || !offer.on || !credentials.check()) return;
    const shown = request;
    act("store", (which) => credentials.send(which, shown));
  }
  function confirm() {
    if (!offer.confirm) return;
    const body = confirmBody(request);
    act("confirm", async (which) => {
      await confirmRequest(which, number, body);
      return `Request ${number} is confirmed.`;
    });
  }
  function reject() {
    if (!offer.reject) return;
    act("reject", async (which) => {
      await rejectRequest(which, number);
      return `Request ${number} is rejected.`;
    });
  }
  /** What is said once the request was read after an act. */
  function settled(now) {
    let text = after?.text ?? "";
    const cleared = now || after?.cleared;
    if (after?.lost) {
      text = `${after.lost} ${request.state === "waiting" ? "It still waits."
        : "This is how the request stands now."}`;
    }
    after = null;
    line.say(said(text, cleared));
  }

  return {
    element,
    sending: () => sending !== "",
    /** What the next reading ends: `acted` when it is the one after an act of the person, `all`
     *  when it fills the view anew whatever it says, `own` when it does so for a difference in
     *  what is stored alone. */
    awaited: () => after ?? {},
    /** Whether only this view has changed the source of `next` since it was shown. */
    left: credentials.left,
    /** `next` is about to be drawn: nothing can be used until `take`. Gives `mine` of the
     *  credentials for its settings. */
    prepare(next) {
      if (request !== null) {
        known.waits = true;
        draw();
      }
      credentials.learn(next);
      return credentials.mine;
    },
    /** While the view is being shown as it is now nothing can be used. */
    pause(now) {
      paused = now;
      draw();
    },
    /** `next` is on the screen from now on. With `same` it differs in what is stored alone. The
     *  focus goes to `target` when what had it is gone and no act of the person did that. */
    take(next, same, target) {
      const { fields } = offerOf(next, { ...known, outdated: false, typed: false });
      const acted = after?.acted === true;
      const had = hasFocus();
      closeDialog();
      request = next;
      known.outdated = false;
      known.waits = false;
      const cleared = !same && credentials.clear();
      credentials.take(request, fields, same);
      element.hidden = false;
      draw(true);
      settled(cleared);
      keepFocus(had, acted ? line.text : target);
    },
    /** A reading said the same as the screen does. */
    same() {
      card.letGo();
      if (!known.waits) return;
      known.waits = false;
      draw();
      settled(false);
    },
    /** A reading said something else than the screen does. */
    outdate() {
      const had = hasFocus();
      closeDialog();
      if (after !== null) settled(false);
      known.outdated = true;
      known.waits = false;
      credentials.leave(credentials.clear() ? CLEARED : "");
      draw(true);
      keepFocus(had, card.why);
    },
    /** The session ended. Nothing can be used before the request was read again. What became of an
     *  act that is over is still to be said then. */
    expire() {
      if (request === null) return;
      closeDialog();
      card.letGo();
      known.waits = true;
      const cleared = credentials.clear() || after?.cleared === true;
      after = { ...(after ?? { text: "", own: sending === "store" }), cleared };
      line.say(said(after.text, cleared));
      draw();
    },
    /** There is a session again. */
    resume() {
      if (after !== null) readAfter();
    },
    close() {
      credentials.clear();
      card.letGo();
      card.close();
    },
  };
}
