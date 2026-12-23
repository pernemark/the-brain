// The message stack at the lower right. Its list is in the page from the start, as a live region.
//
// A success leaves after six seconds, and time stops while the pile has the pointer or the focus. A
// failure is an alert and stays until its own button dismisses it.

import { button, make, within } from "./dom.js";

const LIFE = 6000;
const TICK = 250;
const LEAVE = 260;
const list = document.getElementById("toasts");
const clocks = new Set();
let sizes = null;

const attended = () => list.matches(":hover, :focus-within");

/** The height a toast takes when it is open, whatever the pile does to it now. */
const heightOf = (item) =>
  Math.max(52, 20 + Math.max(...[...item.children].map((part) => part.offsetHeight)));

/** Each toast's place in the pile (`--n`), its distance in the open list (`--y`) and the height of
 *  the front one, all numbers of the page's own. */
function arrange() {
  let above = 0;
  [...list.children].forEach((item, place) => {
    item.style.setProperty("--n", String(place));
    item.style.setProperty("--y", `${-above}px`);
    above += heightOf(item) + 8;
  });
  const front = list.firstElementChild;
  if (front !== null) list.style.setProperty("--front", `${heightOf(front)}px`);
}

function remove(item) {
  if (item.isConnected) item.remove();
  arrange();
}

function dismiss(item) {
  const next = item.nextElementSibling ?? item.previousElementSibling;
  remove(item);
  const target = next?.querySelector("button") ?? document.querySelector("#main h1, #band h1");
  target?.focus();
}

function add(text, className) {
  const item = make("li", className);
  item.append(make("span", "toast-text", text));
  if (sizes === null) {
    sizes = new ResizeObserver(arrange);
    sizes.observe(list);
  }
  return item;
}

function put(item) {
  list.prepend(item);
  arrange();
  // A toast that flies in under the pointer is not a hover.
  setTimeout(() => item.classList.add("is-here"), 450);
}

export function say(text) {
  const item = add(text, "toast");
  put(item);
  let left = LIFE;
  const clock = setInterval(() => {
    if (attended()) return;
    left -= TICK;
    if (left > 0) return;
    clearInterval(clock);
    clocks.delete(clock);
    item.classList.add("is-leaving");
    setTimeout(() => remove(item), LEAVE);
  }, TICK);
  clocks.add(clock);
}

export function warn(text) {
  const item = add(text, "toast is-failure");
  item.setAttribute("role", "alert");
  within(item, button("dismiss", "Dismiss", () => dismiss(item)));
  put(item);
}

export function clearToasts() {
  for (const clock of clocks) clearInterval(clock);
  clocks.clear();
  list.replaceChildren();
}
