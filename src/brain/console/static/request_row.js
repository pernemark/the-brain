// One request in the list. Its height never changes: the state has a place of its own of three
// lines, and everything else of a row stays as it was when the row was made.

import { cut, person, unknown } from "./client_text.js";
import { identify, make, setText, within } from "./dom.js";
import { knownType, stamp, typeLabel } from "./format.js";
import { ACTIONS } from "./request_actions.js";
import { asked } from "./request_problems.js";
import { STATES } from "./request_text.js";

const line = (className, ...parts) => within(make("p", className), ...parts);

function whatOf(actions) {
  if (actions.length === 0) {
    return [line("", "This page does not know what this asks for. Use the page that came with the "
      + "server.")];
  }
  const names = actions.filter((name) => ACTIONS.has(name)).map((name) => ACTIONS.get(name).name);
  const known = names.length > 0 ? [line("request-what", names.join(" · "))] : [];
  return [...known, ...actions.filter((name) => !ACTIONS.has(name))
    .map((name) => unknown("action", ...cut(name)))];
}

function sourceLine(source) {
  if (source === null) return line("secondary", "No source");
  const type = source.connector_type;
  return line("secondary", "Name ", ...cut(source.name), " Type ",
    ...(knownType(type) ? [typeLabel(type)] : cut(type)));
}

/** `{element, number, update(line, now), gone(), unread()}`. */
export function requestRow(first, now) {
  const link = make("a", "card request-row");
  link.href = `#/requests/${first.number}`;
  // The name of the link is the page's; what a client wrote is in its description.
  link.setAttribute("aria-label", `Request ${first.number}`);
  const badge = make("span", "badge");
  const until = line("request-line");
  const read = line("request-line");
  const what = within(make("div", "request-body"), make("strong", "", `Request ${first.number}`),
    ...whatOf(first.actions), sourceLine(first.source),
    line("secondary", ...asked(first), `, ${stamp(first.asked_at)} UTC`));
  const state = within(make("div", "request-state"), line("request-line", badge), until, read);
  link.setAttribute("aria-describedby", `${identify(what)} ${identify(state)}`);
  let last = { line: first, now };
  let over = false; // it does not wait any more: an answer that says nothing of it changes nothing

  function show(name, tone, untilText, readText) {
    setText(badge, name);
    badge.className = `badge ${tone}`;
    setText(until, untilText);
    setText(read, readText);
  }
  const row = {
    element: within(make("li"), within(link, what, state)),
    number: first.number,
    update(next, at) {
      over = false;
      last = { line: next, now: at };
      const known = STATES.get(next.state);
      if (known === undefined) {
        show("Not known to this page", "is-warn", "", "Use the page of the server.");
        until.replaceChildren(...cut(next.state));
        return;
      }
      show(known.name, known.tone,
        next.expires_at === null ? "" : `until ${stamp(next.expires_at)} UTC`, "");
    },
    /** It does not wait any more, and nothing else is known. */
    gone() {
      over = true;
      show("No longer waiting", "is-neutral", "", "");
    },
    /** It was not in the last answer: what stands here is as old as it says. */
    unread() {
      if (over) return;
      row.update(last.line, last.now);
      if (STATES.get(last.line.state)?.over) return;
      setText(read, `As read at ${stamp(last.now)} UTC`);
    },
  };
  row.update(first, now);
  return row;
}
