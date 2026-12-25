// One source of the list: name, credential, last sync, switch.

import { validId } from "./api.js";
import { identify, link, make, setText, within } from "./dom.js";
import { UNCONFIRMED, credential, listLine, noteLine, syncLine } from "./source_text.js";
import { sourceSwitch } from "./switch_control.js";

const TONES = new Map([["ok", "badge is-ok"], ["neutral", "badge is-neutral"],
  ["warn", "badge is-warn"], ["bad", "badge is-bad"]]);

export function showBadge(badge, state) {
  const [text, tone] = credential(state);
  setText(badge, text);
  badge.className = TONES.get(tone);
}

/** `whole(source)` gives the source with its settings, for the switch. */
export function sourceCard(answered, whole) {
  const name = make("a", "source-name");
  const line = make("p", "secondary");
  const unconfirmed = make("p", "unconfirmed", UNCONFIRMED);
  const badge = make("span");
  const sync = make("p", "sync-line");
  const note = make("p", "note-line");
  const toggle = sourceSwitch(identify(name), identify(note), answered, whole);
  const element = within(make("li", "card source-card"),
    within(make("div", "source-title"), within(make("h2"), name), line, unconfirmed),
    within(make("div", "source-credential"), badge),
    within(make("div", "source-sync"), sync, note),
    toggle.element);
  const card = {
    element,
    source: null,
    update(source, now) {
      card.source = source;
      setText(name, source.name);
      if (validId(source.id)) name.href = `#/sources/${source.id}`;
      setText(line, listLine(source));
      unconfirmed.hidden = !source.unconfirmed;
      showBadge(badge, source.credential_state);
      const last = syncLine(source, now);
      setText(sync, last.text);
      sync.classList.toggle("is-failed", last.bad);
      const second = noteLine(source, now);
      setText(note, second.text);
      note.classList.toggle("is-failed", second.bad);
      toggle.update(source);
    },
  };
  return card;
}

/** The entry of a removed source: its name, when it was removed, a link to its detail. */
export function removedEntry(source, when) {
  const name = validId(source.id)
    ? link("removed-name", source.name, `#/sources/${source.id}`)
    : make("span", "removed-name", source.name);
  return within(make("li", "removed-entry"), name, make("span", "secondary", `Removed ${when}`));
}
