// The entry "Requests" in the band of every view, with how many wait for a person
// (`docs/work/M13-19.md` decision 1). It says nothing else: no message, and no view opens.

import { Dropped, countRequests, task } from "./api.js";
import { link, setText } from "./dom.js";

export class RequestsCount {
  /** `gone` runs when it turns out that this deployment has no requests. */
  constructor(gone) {
    this.gone = gone;
    this.entry = link("band-button", "Requests", "#/requests");
    this.end();
  }

  /** Nobody is signed in: nothing is known. */
  end() {
    this.none = false;
    this.asking = null;
    this.entry.hidden = true;
    this.unknown();
  }

  /** An old number would say that nothing new waits. */
  unknown() { setText(this.entry, "Requests"); }

  /** Somebody signed in: ask anew, also a deployment that had none before. */
  start() {
    this.none = false;
    this.asking = null;
    this.ask();
  }

  absent() {
    if (this.none) return;
    this.none = true;
    this.entry.hidden = true;
    this.gone();
  }

  async ask() {
    if (this.none || this.asking !== null) return;
    const asking = {};
    this.asking = asking;
    try {
      const waiting = await countRequests(task());
      if (this.none) return;
      setText(this.entry, `Requests (${waiting})`);
      this.entry.hidden = false;
    } catch (error) {
      if (error instanceof Dropped) return;
      if (error.status === undefined) throw error;
      if (error.status === 404) { this.absent(); return; }
      this.unknown();
      this.entry.hidden = this.none;
    } finally {
      if (this.asking === asking) this.asking = null;
    }
  }
}
