// The named transitions of the console, adapted from the playbook in ADR 0004 decision 8: tab pill
// glide, skeleton handoff and hold to confirm. The rest is in motion.css.

import { isOff, make, within } from "./dom.js";

const SKELETON_AFTER = 200;
const HANDOFF = 700;
const HOLD = 1400;

/** Keep the one pill of `group` (radio buttons in labels) behind the checked one. */
export function pillTabs(group) {
  let last = 0;
  const move = (animate) => {
    const tab = group.querySelector("input:checked").parentElement;
    if (animate) group.dataset.dir = tab.offsetLeft > last ? "right" : "left";
    else delete group.dataset.dir;
    last = tab.offsetLeft;
    group.style.setProperty("--l", `${last}px`);
    group.style.setProperty("--r", `${group.clientWidth - last - tab.offsetWidth}px`);
  };
  group.addEventListener("change", () => move(true));
  const sizes = new ResizeObserver(() => move(false));
  sizes.observe(group);
  return () => sizes.disconnect();
}

/** Show a skeleton in `box` when its content takes longer than 200 ms. Returns `done(ready)`,
 *  which removes it; when `ready`, its last pass wipes the content in. */
export function handoff(box, rows) {
  let skeleton = null;
  box.setAttribute("aria-busy", "true");
  const timer = setTimeout(() => {
    skeleton = make("div", "skeleton");
    skeleton.setAttribute("aria-hidden", "true");
    for (let row = 0; row < rows; row += 1) {
      within(skeleton, within(make("div", "skeleton-card"), make("i", "is-short"), make("i")));
    }
    box.classList.add("is-loading");
    box.append(skeleton);
  }, SKELETON_AFTER);
  return (ready) => {
    clearTimeout(timer);
    box.setAttribute("aria-busy", "false");
    if (skeleton === null) return;
    box.classList.remove("is-loading");
    const clear = () => { skeleton.remove(); box.classList.remove("is-arriving"); };
    if (!ready) return clear();
    box.classList.add("is-arriving");
    setTimeout(clear, HANDOFF);
  };
}

/** Hold `control` for 1.4 seconds, with a pointer, Space or Enter, to call `confirmed` once. A
 *  click that no hold can precede (assistive technology) calls `ask`. While the control is
 *  `aria-disabled` neither begins. */
export function holdToConfirm(control, confirmed, ask) {
  let timer = 0;
  let keyed = false;
  let over = false;
  control.style.setProperty("--hold", `${HOLD}ms`);
  const stop = () => {
    clearTimeout(timer);
    timer = 0;
    control.classList.remove("is-holding");
  };
  const start = () => {
    if (timer !== 0 || over || isOff(control)) return;
    control.classList.add("is-holding");
    timer = setTimeout(() => {
      stop();
      over = true;
      control.classList.add("is-done");
      confirmed();
    }, HOLD);
  };
  const isKey = (event) => event.key === " " || event.key === "Enter";
  control.addEventListener("pointerdown", (event) => { if (event.button === 0) start(); });
  for (const kind of ["pointerup", "pointerleave", "pointercancel", "blur"]) {
    control.addEventListener(kind, stop);
  }
  control.addEventListener("blur", () => { keyed = false; });
  control.addEventListener("keydown", (event) => {
    if (!isKey(event)) return;
    event.preventDefault();
    if (event.repeat) return;
    keyed = true;
    start();
  });
  control.addEventListener("keyup", (event) => {
    if (!isKey(event)) return;
    event.preventDefault();
    stop();
    setTimeout(() => { keyed = false; });
  });
  control.addEventListener("click", (event) => {
    if (event.detail === 0 && !keyed && !over && !isOff(control)) ask();
  });
  return {
    stop,
    held: () => timer !== 0,
    /** Ready again after a removal that did not succeed. */
    reset() { over = false; control.classList.remove("is-done"); },
  };
}
