// The list of requests (`docs/work/M13-19.md` decision 2). Each row leads to its request; nothing
// is decided here.
//
// Nothing moves under the pointer: a later answer changes rows where they are, and new requests
// come in only when somebody asks for them.

import { Dropped, listRequests, task } from "./api.js";
import { button, isWaiting, make, setWaiting, within } from "./dom.js";
import { filterGroup } from "./filter_tabs.js";
import { stamp } from "./format.js";
import { load, refresh } from "./load.js";
import { pillTabs } from "./motion.js";
import { noticeLine } from "./notice_line.js";
import { requestRow } from "./request_row.js";
import { rowOf } from "./request_shape.js";
import { warn } from "./toasts.js";

const FILTERS = [["Waiting", true], ["All", false]];
const NONE = new Map([[true, "No request waits for a person."], [false, "No requests yet."]]);

const news = (n, atLeast) =>
  `${atLeast ? "At least " : ""}${n} new request${n === 1 ? "" : "s"}`;

/** One filling of the list: what was asked for once, and how later answers change it. */
class Filling {
  constructor(waiting, notice, again) {
    this.waiting = waiting;
    this.notice = notice;
    this.again = again;
    this.closed = false;
    this.stale = false;
    this.now = "";
    this.next = null;
    this.rows = new Map();
    this.box = make("div", "handoff fx");
    this.list = make("ul", "requests");
    this.none = make("p", "nothing", NONE.get(waiting));
    this.older = button("secondary", "Older", () => this.showOlder());
    this.content = within(make("div", "content stack"), this.none, this.list, this.older);
  }

  blocked() { return false; }

  add(answer) {
    this.next = answer.next;
    for (const line of answer.requests) {
      const row = requestRow(line, answer.now);
      this.rows.set(rowOf(line), row);
      this.list.append(row.element);
    }
    this.none.hidden = this.rows.size > 0;
    this.list.hidden = this.rows.size === 0;
    this.older.hidden = this.next === null;
  }

  fill(answer) {
    this.now = answer.now;
    this.add(answer);
    this.box.append(this.content);
  }

  /** A later answer: every row stays where it is. */
  change(answer) {
    const { next, requests } = answer;
    const found = new Map(requests.map((line) => [rowOf(line), line]));
    for (const [key, row] of this.rows) {
      const line = found.get(key);
      // Under "Waiting" a request that is not in the answer does not wait, unless the answer
      // ends before it.
      if (line !== undefined) row.update(line, answer.now);
      else if (this.waiting && (next === null || row.number >= next)) row.gone();
      else row.unread();
    }
    // What stands behind the end of the first page is not new.
    const fresh = requests.filter((line) =>
      !this.rows.has(rowOf(line)) && (this.next === null || line.number > this.next));
    this.now = answer.now;
    this.none.hidden = this.rows.size > 0 || fresh.length > 0;
    if (fresh.length === 0) this.notice.say("");
    else {
      this.notice.say(news(fresh.length, next !== null && fresh.length === requests.length),
        ["Show them", this.again]);
    }
  }

  async showOlder() {
    if (isWaiting(this.older)) return;
    setWaiting(this.older, true);
    try {
      const answer = await listRequests(task(this), this.waiting, this.next);
      this.done = true; // from now on the rows are of more than one answer: no refresh
      this.notice.say(`Read at ${stamp(this.now)} UTC.`, ["Read again", this.again]);
      const last = this.list.lastElementChild;
      this.add(answer);
      if (this.older.hidden) (last?.nextElementSibling ?? last)?.querySelector("a").focus();
    } catch (error) {
      if (error instanceof Dropped) return;
      if (error.status === undefined) throw error;
      warn(error.message);
    } finally {
      setWaiting(this.older, false);
    }
  }
}

export function openRequests(shell) {
  const notice = noticeLine();
  const whole = make("div", "stack");
  let waiting = FILTERS[0][1];
  let filling = null;

  async function read(which) {
    try {
      return await listRequests(which, filling.waiting);
    } catch (error) {
      if (error.status !== 404) throw error;
      shell.noRequests();
      throw new Dropped();
    }
  }

  function begin() {
    const held = notice.element.contains(document.activeElement);
    const old = filling;
    if (old !== null) old.closed = true;
    filling = new Filling(waiting, notice, begin);
    if (old === null) whole.append(filling.box);
    else old.box.replaceWith(filling.box);
    notice.say("");
    if (held) shell.header.heading.focus(); // the button that was used is gone
    const now = filling;
    load(now, now.box, 3, read, (answer) => now.fill(answer));
  }

  const group = filterGroup(FILTERS, (next) => { waiting = next; begin(); });
  const view = {
    closed: false,
    blocked: () => false,
    refresh() {
      const now = filling;
      if (now.done || !now.content.isConnected) return undefined;
      return refresh(now, read, (answer) => { if (!now.done) now.change(answer); });
    },
    expire() {},
    close() { view.closed = true; filling.closed = true; stopTabs(); },
  };

  shell.header.open({ back: "sources" });
  shell.header.set("Requests", "", "Requests");
  within(whole, group, notice.element);
  shell.main.replaceChildren(whole);
  const stopTabs = pillTabs(group);
  begin();
  return view;
}
