// Fetching what a view shows: the first time, and again every 30 seconds.

import { Dropped, task, writeMark } from "./api.js";
import { button, make, within } from "./dom.js";
import { stamp } from "./format.js";
import { handoff } from "./motion.js";
import { warn } from "./toasts.js";

/** Load into `box`: `read(task)` gives the answer that `show` puts in the page. When it fails, the
 *  box says why, with a button to try again. */
export async function load(view, box, rows, read, show) {
  const done = handoff(box, rows);
  try {
    const answer = await read(task(view));
    show(answer);
    done(true);
  } catch (error) {
    done(false);
    if (view.closed) return;
    const card = make("section", "card load-failure");
    const again = button("secondary", "Try again", () => {
      card.remove();
      load(view, box, rows, read, show);
    });
    const text = make("p", "",
      error instanceof Dropped ? "Not loaded: the sign-in ended." : error.message);
    text.setAttribute("role", "alert");
    within(box, within(card, text, again));
    if (!(error instanceof Dropped) && error.status === undefined) throw error;
  }
}

/** Fetch again and update in place. An answer that may be older than a write of this page is not
 *  used. The first failure in a row says from when the shown data is. */
export async function refresh(view, read, show) {
  const mark = writeMark();
  try {
    const answer = await read(task(view));
    if (writeMark() !== mark || view.blocked()) return;
    view.stale = false;
    show(answer);
  } catch (error) {
    if (error instanceof Dropped) return;
    if (error.status === undefined) throw error;
    if (view.stale) return;
    view.stale = true;
    warn(`Could not refresh. The data shown is from ${stamp(view.now)} UTC.`);
  }
}
