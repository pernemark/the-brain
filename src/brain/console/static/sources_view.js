// The list of sources, with its filter and the removed ones at the end.

import { listSources, readSource, task } from "./api.js";
import { closeDialog } from "./confirm_dialog.js";
import { link, make, setText, within } from "./dom.js";
import { stamp } from "./format.js";
import { load, refresh } from "./load.js";
import { pillTabs } from "./motion.js";
import { removedEntry, sourceCard } from "./source_card.js";
import { failing } from "./source_text.js";

const FILTERS = [
  ["All", () => true],
  ["On", (source) => source.state === "on"],
  ["Off", (source) => source.state === "off" || source.state === "draft"],
  ["Failing", failing],
];

function filterGroup(changed) {
  const group = make("fieldset", "tabs fx");
  group.append(make("legend", "", "Show"));
  for (const [text, matches] of FILTERS) {
    const input = make("input");
    input.type = "radio";
    input.name = "filter";
    input.checked = text === "All";
    input.addEventListener("change", () => changed(matches));
    group.append(within(make("label"), input, text));
  }
  return group;
}

export function openSources(shell) {
  const cards = new Map();
  const list = make("ul", "cards");
  const none = make("p", "nothing");
  const empty = within(make("section", "card empty"), make("p", "", "No sources yet."),
    link("primary", "Add source", "#/add"));
  const removedCount = make("summary");
  const removedList = make("ul", "removed-list");
  const removed = within(make("details", "card removed"), removedCount, removedList);
  let matches = FILTERS[0][1];
  let stopTabs = () => {};
  let removedText = "";

  const group = filterGroup((next) => { matches = next; applyFilter(); });
  const box = make("div", "handoff fx");
  const content = make("div", "content stack");

  const view = {
    closed: false,
    stale: false,
    now: "",
    blocked: () => false,
    refresh: () => refresh(view, listSources, show),
    expire() { closeDialog(); },
    close() { view.closed = true; stopTabs(); },
  };

  /** A card that has the focus stays until the next look, even when it no longer matches. */
  function applyFilter() {
    let shown = 0;
    for (const card of cards.values()) {
      const visible = matches(card.source) || card.element.contains(document.activeElement);
      card.element.hidden = !visible;
      if (visible) shown += 1;
    }
    none.hidden = shown > 0 || cards.size === 0;
  }

  function showRemoved(sources) {
    const text = JSON.stringify(sources.map((source) => [source.id, source.name, source.removed_at]));
    removed.hidden = sources.length === 0;
    if (text === removedText) return;
    removedText = text;
    setText(removedCount, `Removed (${sources.length})`);
    removedList.replaceChildren(...sources.map((source) =>
      removedEntry(source, `${stamp(source.removed_at)} UTC`)));
  }

  function show(answer) {
    if (!content.isConnected) {
      box.append(content);
      within(content, group, none, list, empty, removed);
      setText(none, "No source matches this filter.");
      stopTabs = pillTabs(group);
    }
    view.now = answer.now;
    const kept = answer.sources.filter((source) => source.state !== "removed");
    const ids = new Set(kept.map((source) => source.id));
    for (const [id, card] of cards) {
      if (!ids.has(id)) { card.element.remove(); cards.delete(id); }
    }
    kept.forEach((source, place) => {
      if (!cards.has(source.id)) {
        const card = sourceCard((next, now) => { card.update(next, now); applyFilter(); },
          async ({ id }) => (await readSource(task(view), id)).source);
        cards.set(source.id, card);
      }
      const card = cards.get(source.id);
      card.update(source, answer.now);
      const there = list.children[place];
      if (there !== card.element) list.insertBefore(card.element, there ?? null);
    });
    group.hidden = list.hidden = cards.size === 0;
    empty.hidden = cards.size > 0;
    showRemoved(answer.sources.filter((source) => source.state === "removed"));
    applyFilter();
  }

  shell.header.open({ add: true });
  shell.header.set("The Brain", "Operator console", "Sources");
  shell.main.replaceChildren(box);
  load(view, box, 3, listSources, show);
  return view;
}
