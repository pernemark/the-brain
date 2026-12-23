// The recent runs of a source, newest first.

import { make, within } from "./dom.js";
import { duration, instant, stamp, text } from "./format.js";

const TONES = new Map([["succeeded", "result is-ok"], ["failed", "result is-failed"]]);
const HEADINGS = ["Started (UTC)", "Kind", "Result", "Duration", "Error class"];

function row(run) {
  const started = make("time", "", stamp(run.started_at));
  if (instant(run.started_at) !== null) started.setAttribute("datetime", run.started_at);
  return within(make("tr"),
    within(make("td"), started),
    make("td", "", text(run.kind)),
    make("td", TONES.get(run.status) ?? "result", text(run.status)),
    make("td", "", duration(run)),
    make("td", "", run.error_class ? text(run.error_class) : ""));
}

/** `{element, update(source)}`: the card "Recent runs". */
export function runsTable() {
  const none = make("p", "secondary", "No runs yet.");
  const body = make("tbody");
  const headings = make("tr");
  for (const heading of HEADINGS) {
    const cell = make("th", "", heading);
    cell.scope = "col";
    headings.append(cell);
  }
  const table = within(make("table"), within(make("thead"), headings), body);
  const frame = within(make("div", "table-frame"), table);
  frame.tabIndex = 0;
  frame.setAttribute("role", "region");
  frame.setAttribute("aria-label", "Recent runs");
  const limit = make("p", "secondary");
  const element = within(make("section", "card"), make("h2", "", "Recent runs"), none, frame, limit);
  let shown = null;
  return {
    element,
    update(source) {
      const runs = Array.isArray(source.runs) ? source.runs : [];
      const next = JSON.stringify(runs);
      if (next === shown) return;
      shown = next;
      body.replaceChildren(...runs.map(row));
      none.hidden = runs.length > 0;
      frame.hidden = runs.length === 0;
      limit.textContent = `Only the last ${runs.length} runs are listed.`;
      limit.hidden = !(runs.length > 0 && runs.length >= source.runs_limit);
    },
  };
}
