// The filter over a list: one pill behind the choice that holds (`pillTabs` of motion.js).

import { make, within } from "./dom.js";

/** `filters` are pairs of a text and what it stands for; the first one holds at the beginning.
 *  `changed` gets what the new one stands for. */
export function filterGroup(filters, changed) {
  const group = make("fieldset", "tabs fx");
  group.append(make("legend", "", "Show"));
  filters.forEach(([text, chosen], place) => {
    const input = make("input");
    input.type = "radio";
    input.name = "filter";
    input.checked = place === 0;
    input.addEventListener("change", () => changed(chosen));
    group.append(within(make("label"), input, text));
  });
  return group;
}
