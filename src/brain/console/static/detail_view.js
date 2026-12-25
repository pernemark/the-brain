// One source: its state, its runs, and what the operator can do with it.

import { Dropped, Failure, queueSync, readSource, removeSource, task, testSource }
  from "./api.js";
import { askRemoval, closeDialog, dialogOpen } from "./confirm_dialog.js";
import { button, identify, isWaiting, link, make, setText, setWaiting, within } from "./dom.js";
import { ago, inSentence } from "./format.js";
import { load, refresh } from "./load.js";
import { holdToConfirm } from "./motion.js";
import { ACTS, confirmation } from "./review_dialog.js";
import { runsTable } from "./runs_table.js";
import { showBadge } from "./source_card.js";
import { UNCONFIRMED, attention, detailLine, reconcileLine, syncLine } from "./source_text.js";
import { readAgain, sourceSwitch } from "./switch_control.js";
import { reportBox } from "./test_report.js";
import { say, warn } from "./toasts.js";

const REMOVAL = "Its content is hidden at once and its stored credential is deleted. Stored copies "
  + "stay until the retention purge. The name stays taken.";

/** Tell why an action failed. An error of the page itself is no message: it goes on. */
function told(error) {
  if (error instanceof Dropped) return;
  if (!(error instanceof Failure)) throw error;
  warn(error.message);
}

/** The status card of a source that is not removed. */
function statusCard(view, id, heading, answered) {
  const sync = make("p", "sync-line");
  const reconcile = make("p", "note-line");
  const badge = make("span");
  const success = make("span", "secondary");
  const needed = make("p", "note-line");
  const unconfirmed = make("p", "unconfirmed", UNCONFIRMED);
  const report = reportBox();
  // This view shows one answer with its settings: the dialog shows, and the request has, just that.
  const toggle = sourceSwitch(heading, identify(needed), answered, (shown) => shown);
  let source = null;

  const syncButton = button("primary", "Sync now", async () => {
    if (isWaiting(syncButton) || syncButton.textContent !== "Sync now") return;
    setWaiting(syncButton, true);
    try {
      const name = inSentence(source.name);
      const queued = await queueSync(task(), id);
      setText(syncButton, "Sync queued");
      say(queued ? `A sync of ${name} is queued.` : `A sync of ${name} was already waiting.`);
    } catch (error) {
      setText(syncButton, "Sync now");
      told(error);
    } finally {
      setWaiting(syncButton, false);
    }
  });
  const testButton = button("secondary", "Test connection", async () => {
    if (isWaiting(testButton)) return;
    setWaiting(testButton, true);
    let again = false;
    try {
      const shown = source;
      const confirmed = await confirmation(shown, ACTS.test, async () => shown);
      if (confirmed === null) return;
      again = confirmed.unconfirmed_shown; // the mark is gone, and a report does not say so
      report.running();
      report.show(await testSource(task(view), id, confirmed));
    } catch (error) {
      report.clear();
      told(error);
      again ||= error.code === "changed";
    } finally {
      setWaiting(testButton, false);
      if (again) readAgain(id, answered);
    }
  });

  const element = within(make("section", "card status-card"),
    within(make("div", "status-text"), unconfirmed, sync, reconcile,
      within(make("p", "status-credential"), badge, success), needed),
    toggle.element,
    within(make("div", "actions"), syncButton, testButton,
      link("secondary", "Edit", `#/sources/${id}/edit`)),
    report.element);
  return {
    element,
    /** `fresh` is false for the answer to a switch: "Sync queued" stays until the next refresh. */
    update(next, now, fresh) {
      source = next;
      unconfirmed.hidden = !source.unconfirmed;
      const last = syncLine(source, now);
      const error = last.bad && source.last_sync.error_class
        ? `: ${inSentence(source.last_sync.error_class)}` : "";
      setText(sync, last.text + error);
      sync.classList.toggle("is-failed", last.bad);
      const other = reconcileLine(source, now);
      setText(reconcile, other.text);
      reconcile.classList.toggle("is-failed", other.bad);
      showBadge(badge, source.credential_state);
      setText(success, source.last_sync_success_at
        ? `Last successful sync ${ago(now, source.last_sync_success_at)}`
        : "No successful sync yet");
      setText(needed, attention(source));
      needed.hidden = needed.textContent === "";
      syncButton.disabled = source.state !== "on";
      if (fresh && !isWaiting(syncButton)) setText(syncButton, "Sync now");
      toggle.update(source);
    },
  };
}

export function openDetail(shell, id) {
  const box = make("div", "handoff fx");
  const content = make("div", "content stack");
  const runs = runsTable();
  let source = null;
  let hold = null;
  let status = null;
  let removedLine = null;
  let removedShape = "";

  const view = {
    closed: false,
    stale: false,
    now: "",
    blocked: () => dialogOpen() || (hold !== null && hold.held()),
    refresh: () => refresh(view, read, show),
    expire() { hold?.stop(); closeDialog(); },
    close() { view.closed = true; hold?.stop(); closeDialog(); },
  };
  const read = (which) => readSource(which, id);

  async function remove(again) {
    try {
      const name = inSentence(source.name);
      const answer = await removeSource(task(), id);
      if (answer.source.state === "removed" && answer.source.credentials_left !== true) {
        if (!view.closed && !again) shell.go("#/");
        else if (!view.closed) show(answer);
        say(again ? `The stored credential of ${name} is deleted.`
          : `${name} is removed. Its content is hidden now.`);
        return;
      }
      if (!view.closed) show(answer);
      warn(answer.source.state === "removed"
        ? `${name} is removed, but a stored credential could not be deleted.`
        : `${name} was not removed.`);
      hold?.reset();
    } catch (error) {
      hold?.reset();
      told(error);
    }
  }

  function removeCard() {
    const control = make("button", "hold fx");
    control.type = "button";
    control.append(make("span", "", "Hold to remove"));
    hold = holdToConfirm(control, () => remove(false),
      () => askRemoval(source.name, () => remove(false)));
    return within(make("section", "card remove-card"),
      within(make("div", "remove-text"), make("h2", "", "Remove this source"),
        make("p", "secondary", REMOVAL)), control);
  }

  function showLive(now, fresh) {
    if (status === null) {
      removedShape = "";
      status = statusCard(view, id, identify(shell.header.heading), (next, at) => {
        // Removed while the switch waited, or the page shows another view by now.
        if (status !== null && !view.closed) show({ source: next, now: at }, false);
      });
      content.replaceChildren(status.element, runs.element, removeCard());
    }
    status.update(source, now, fresh);
  }

  function showRemoved(now) {
    const left = source.credentials_left === true;
    if (removedShape !== String(left)) {
      removedShape = String(left);
      hold?.stop();
      hold = null;
      status = null;
      removedLine = make("p", "sync-line");
      const card = within(make("section", "card stack"),
        within(make("p"), make("span", "badge is-removed", "Removed")), removedLine);
      if (left) {
        const again = button("secondary", "Delete it again", async () => {
          if (isWaiting(again)) return;
          setWaiting(again, true);
          try {
            await remove(true);
          } finally {
            setWaiting(again, false);
          }
        });
        within(card, make("p", "", "A stored credential could not be deleted."),
          within(make("div", "actions"), again));
      }
      content.replaceChildren(card, runs.element);
    }
    setText(removedLine, `Removed ${ago(now, source.removed_at)}`);
  }

  /** `fresh` is false for an answer that is no refresh. */
  function show(answer, fresh = true) {
    if (!content.isConnected) box.append(content);
    source = answer.source;
    view.now = answer.now;
    shell.header.set(source.name, detailLine(source), source.name);
    if (source.state === "removed") showRemoved(answer.now);
    else showLive(answer.now, fresh);
    runs.update(source);
  }

  shell.header.open({ back: "sources" });
  shell.header.set("Source", "", "Source");
  shell.main.replaceChildren(box);
  load(view, box, 2, read, show);
  return view;
}
