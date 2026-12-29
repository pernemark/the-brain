// One request (`docs/work/M13-19.md` decisions 3 and 4): everything that a person has to know
// before he decides, the decision (request_decide.js), and what became of it.
//
// What stands here is one answer. A later one never changes it under the reader: when it says
// something else the view counts as outdated until he asks for the new one. Only another state of
// the request is shown at once, and what the person's own act has changed.

import { Dropped, isAbsent, readRequest, task } from "./api.js";
import { isWaiting, make, setWaiting, within } from "./dom.js";
import { load, refresh } from "./load.js";
import { noticeLine } from "./notice_line.js";
import { decisionPart } from "./request_decide.js";
import { requestParts } from "./request_parts.js";
import { shownBesides, shownOf } from "./request_shape.js";
import { warn } from "./toasts.js";

const FOLLOW = 5000;
const CHANGED = "This request or its source has changed since you opened it.";
const SHOW_NOW = "Show it as it is now";
const OTHER_STATE = "The state of this request has changed.";

export function openRequest(shell, number) {
  const box = make("div", "handoff fx");
  const content = make("div", "content stack");
  const notice = noticeLine(CHANGED, SHOW_NOW);
  let shown = null; // the request on the screen
  let parts = null;
  let outdated = false;
  let sent = 0; // readings are counted when they are sent: an answer to an earlier one than that on
  let newest = 0; // the screen is not used
  let reading = false;
  let timer = 0;

  const view = {
    closed: false,
    stale: false,
    now: "",
    blocked: () => decide.sending(),
    async refresh() {
      if (reading || shown === null) return; // a first answer that failed has its own button
      reading = true;
      try {
        await refresh(view, read, take);
      } finally {
        reading = false;
      }
    },
    expire() { decide.expire(); },
    resume() { decide.resume(); },
    close() { view.closed = true; clearInterval(timer); decide.close(); },
  };
  const decide = decisionPart(number, view, {
    read: async (which) => take(await read(which)),
    leave: () => shell.go("#/requests"),
  });
  const whole = within(make("div", "stack"), notice.element, box, decide.element);

  async function read(which) {
    sent += 1;
    const order = sent;
    try {
      return { answer: await readRequest(which, number), order };
    } catch (error) {
      if (!isAbsent(error)) throw error;
      shell.noRequests();
      throw new Dropped();
    }
  }

  /** While it is carried out it is read every five seconds, as long as somebody can see it. */
  function follow() {
    const active = shown.state === "queued" || shown.state === "running";
    if (active === (timer !== 0)) return;
    clearInterval(timer);
    timer = active ? setInterval(() => {
      if (!document.hidden) view.refresh();
    }, FOLLOW) : 0;
  }

  /** Show this answer; `words` say above it why it is another one. With `same` it differs from the
   *  one before in what is stored alone. */
  function fill({ answer, order }, words = "", same = false) {
    if (!content.isConnected) box.append(content);
    const held = box.contains(document.activeElement)
      || notice.element.contains(document.activeElement);
    // The decision comes last: when the parts cannot be made it is closed, and stays so.
    const made = requestParts(answer.request, decide.prepare(answer.request),
      answer.now);
    made.update(answer);
    content.replaceChildren(...made.elements);
    parts = made;
    notice.say(words);
    newest = order;
    outdated = false;
    view.stale = false;
    shown = answer.request;
    view.now = answer.now;
    decide.take(shown, same, words === "" ? shell.header.heading : notice.text);
    if (held) shell.header.heading.focus(); // what had it is gone
    follow();
  }

  /** The answer to a reading that nobody asked for by a click. */
  function take(reading_) {
    const { answer, order } = reading_;
    if (order < newest) return;
    const { acted, all, own } = decide.awaited();
    const next = answer.request;
    if (shown === null || next.state !== shown.state) {
      fill(reading_, shown === null || acted ? "" : OTHER_STATE);
      return;
    }
    if (all) { fill(reading_); return; }
    // After "Store" also when nothing differs: whose value is stored is said anew.
    // The state that its own values have left is that of the screen, too.
    const before = decide.left(next) ? { ...shown, source_state: next.source_state } : shown;
    if (own && shownBesides(next) === shownBesides(before)) { fill(reading_, "", true); return; }
    newest = order;
    if (!outdated && shownOf(next) !== shownOf(shown)) {
      outdated = true;
      notice.say(CHANGED, [SHOW_NOW, showNow]);
      decide.outdate();
      return;
    }
    decide.same();
    if (outdated) return;
    view.now = answer.now;
    parts.update(answer);
  }

  async function showNow() {
    if (isWaiting(notice.button) || decide.sending()) return;
    setWaiting(notice.button, true);
    decide.pause(true);
    try {
      let now = await read(task(view));
      // A reading that was sent after this one may have come before it.
      while (outdated && now.order < newest) now = await read(task(view));
      if (outdated) fill(now); // else another state came first
    } catch (error) {
      if (error instanceof Dropped) return;
      if (error.status === undefined) throw error;
      warn(error.message);
    } finally {
      setWaiting(notice.button, false);
      decide.pause(false);
    }
  }

  shell.header.open({ back: "requests" });
  shell.header.set(`Request ${number}`, "", `Request ${number}`);
  shell.main.replaceChildren(whole);
  load(view, box, 3, read, take);
  return view;
}
