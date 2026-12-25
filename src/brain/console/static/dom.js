// Building elements. Every value goes in as text; class names and ids are the page's own.

let last = 0;

/** A new element with the page's own class names and, when given, text. */
export function make(tag, className = "", text = undefined) {
  const element = document.createElement(tag);
  if (className !== "") element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

/** `element` with `children` appended. */
export function within(element, ...children) {
  element.append(...children);
  return element;
}

/** Give `element` a fresh id of the page and return the id. */
export function identify(element) {
  last += 1;
  element.id = `e${last}`;
  return element.id;
}

/** Set the text only when it differs, so that a refresh touches nothing else. */
export function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

export function button(className, text, action) {
  const element = make("button", className, text);
  element.type = "button";
  if (action) element.addEventListener("click", action);
  return element;
}

/** A link to a place in this page. */
export function link(className, text, hash) {
  const element = make("a", className, text);
  element.href = hash;
  return element;
}

/** While `waiting`, the control keeps its focus and place but does nothing. */
export function setWaiting(element, waiting) {
  if (waiting) element.setAttribute("aria-busy", "true");
  else element.removeAttribute("aria-busy");
}
/** The same for one that cannot be used now, for whatever reason. */
export function setOff(element, off) {
  element.setAttribute("aria-disabled", String(off));
}
export const isOff = (element) => element.getAttribute("aria-disabled") === "true";
export const isWaiting = (element) => element.getAttribute("aria-busy") === "true";
