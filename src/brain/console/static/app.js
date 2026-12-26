// Start, sign-in and sign-out, the routes in the hash, and the 30-second refresh.

import { busy, currentSession, signOut, validId, whenExpired } from "./api.js";
import { closeDialog, dialogOpen } from "./confirm_dialog.js";
import { openDetail } from "./detail_view.js";
import { make, within } from "./dom.js";
import { openForm } from "./form_view.js";
import { PageHeader } from "./page_header.js";
import { numberOf } from "./request_shape.js";
import { openRequest } from "./request_view.js";
import { RequestsCount } from "./requests_count.js";
import { openRequests } from "./requests_view.js";
import { signInCard } from "./sign_in.js";
import { openSources } from "./sources_view.js";
import { clearToasts } from "./toasts.js";

const REFRESH = 30_000;
const app = document.getElementById("app");
const main = document.getElementById("main");
const count = new RequestsCount(() => { if (isRequests(shown)) route(); });
const header = new PageHeader(document.getElementById("band"), count.entry, leave);
let view = null;
let shown = ""; // the hash of the view that is open
let card = null; // the sign-in card, when it is shown
let modal = null; // the dialog around it, over a view whose session ended

const shell = {
  header,
  main,
  go(hash) {
    if (window.location.hash === hash) route();
    else window.location.hash = hash;
  },
  /** The open view is now the one of `hash`: the address changes and the view stays. */
  renamed(hash) {
    shown = hash;
    window.history.replaceState(null, "", hash);
  },
  /** This deployment has no requests: an address of theirs shows the sources. */
  noRequests: () => count.absent(),
};

const isRequests = (hash) => /^#\/requests(\/|$)/.test(hash);

function viewOf(hash) {
  if (hash === "#/add") return openForm(shell, null);
  if (isRequests(hash) && !count.none) {
    const number = numberOf(hash.slice("#/requests/".length));
    return number === null ? openRequests(shell) : openRequest(shell, number);
  }
  const [start, area, id, action, ...more] = hash.split("/");
  if (start === "#" && area === "sources" && validId(id) && more.length === 0) {
    if (action === undefined) return openDetail(shell, id);
    if (action === "edit") return openForm(shell, id);
  }
  return openSources(shell);
}

function route() {
  if (currentSession() === null) return;
  view?.close();
  closeDialog();
  shown = window.location.hash;
  view = viewOf(shown);
  window.scrollTo(0, 0);
  header.heading.focus();
}

/** The first card, with nothing else in the page. */
function askToSignIn() {
  header.open({ signedIn: false });
  header.set("The Brain", "Operator console", "Sign in");
  card = signInCard("The token is kept in memory only. Reloading the page asks for it again.",
    () => { card = null; route(); count.start(); });
  main.replaceChildren(card.element);
  card.input.focus();
}

/** "Sign out": end the session, then take everything it loaded out of the page. */
function leave() {
  signOut();
  count.end();
  view?.close();
  view = null;
  shown = "";
  closeDialog();
  clearToasts();
  window.history.replaceState(null, "", "#/");
  askToSignIn();
}

/** The server ended the session: ask again over the view, which keeps its text and stays inert. */
function expired() {
  view?.expire();
  count.unknown();
  clearToasts();
  if (modal !== null) return;
  const before = document.activeElement;
  const dialog = make("dialog", "dialog sign-in-dialog");
  dialog.setAttribute("closedby", "none");
  dialog.setAttribute("aria-label", "Sign in");
  card = signInCard("Your sign-in ended. Nothing that was under way is repeated.", () => {
    card = null;
    modal = null;
    app.inert = false;
    dialog.close();
    dialog.remove();
    if (shown !== window.location.hash) route();
    else {
      if (before?.isConnected) before.focus();
      view.resume?.(); // a view that has to be read again before anything in it can be used
    }
    count.start();
  });
  modal = dialog;
  dialog.addEventListener("cancel", (event) => event.preventDefault());
  dialog.addEventListener("close", () => { if (modal === dialog) dialog.showModal(); });
  document.body.append(within(dialog, card.element));
  app.inert = true;
  dialog.showModal();
  card.input.focus();
}

function tick() {
  if (document.hidden || currentSession() === null || view === null) return;
  if (busy()) return; // a 401 to one of these would end the session, and with it a write under way
  if (view.refresh !== null && !dialogOpen() && !view.blocked()) view.refresh();
  count.ask();
}

whenExpired(expired);
window.addEventListener("hashchange", () => { if (window.location.hash !== shown) route(); });
// A page kept by the browser for "Back" would keep the token with it, a typed one too. The sign-in
// card stays usable for when the page comes back.
window.addEventListener("pagehide", () => {
  if (currentSession() !== null) { leave(); return; }
  card?.clear();
  signOut();
});
setInterval(tick, REFRESH);
// What a hidden tab shows can be old: when somebody looks at it again it is read at once.
document.addEventListener("visibilitychange", tick);
askToSignIn();
