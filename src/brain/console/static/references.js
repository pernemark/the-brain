// The credentials a source's settings refer to. Pure.
//
// `console:<field>` under a key that ends in `_ref` is a credential entered in this console. Any
// other text there is the name of a secret file that the operator placed.

const PREFIX = "console:";
const FIELD = /^[a-z][a-z0-9_]{0,63}$/;
const MAX_BYTES = 65_536;

/** `{names, fields, problem}`: the distinct names, sorted; the fields of the `console:` ones; and
 *  the text of the first malformed name, or null. Walks objects and lists at any depth. */
export function references(settings) {
  const names = new Set();
  const open = [settings];
  let problem = null;
  while (open.length > 0) {
    const value = open.pop();
    if (Array.isArray(value)) {
      for (const part of value) open.push(part);
    } else if (value !== null && typeof value === "object") {
      for (const key of Object.keys(value)) {
        const part = value[key];
        if (typeof part === "string" && key.endsWith("_ref")) {
          names.add(part);
          if (part.startsWith(PREFIX) && !FIELD.test(part.slice(PREFIX.length))) {
            problem ??= "A credential name is console: and then a to z, 0 to 9 or _, "
              + "starting with a letter, at most 64 characters.";
          }
        } else {
          open.push(part);
        }
      }
    }
  }
  const sorted = [...names].sort();
  const fields = sorted.filter((name) => name.startsWith(PREFIX))
    .map((name) => name.slice(PREFIX.length)).filter((field) => FIELD.test(field));
  return { names: sorted, fields, problem };
}

export const nameOf = (field) => `${PREFIX}${field}`;

/** Why a credential cannot be stored as typed, or null. The value itself is never in the text. */
export function valueProblem(value) {
  if (value === "") return "Enter a value.";
  if (value.trim() === "") return "This value is only blanks.";
  if (value.includes("\u0000")) return "This value holds a character that cannot be stored.";
  if (!value.isWellFormed()) return "This value holds a broken character.";
  if (new TextEncoder().encode(value).length > MAX_BYTES) {
    return "This value is too long: at most 65536 bytes.";
  }
  return null;
}
