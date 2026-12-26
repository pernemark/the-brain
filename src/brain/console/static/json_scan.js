// What `JSON.parse` would drop or change without a word. Pure.
//
// A key that is twice in one object keeps only its last value, and a number can lose digits, become
// infinite or become zero. The form refuses these, so that what is sent is what the text says.

export const LOSSY = "These settings hold a number or a key that this page would change. Change this "
  + "source with the command-line tool.";

const STRING = /"(?:[^"\\]+|\\.)*"/y;
const NUMBER = /-?(\d+)(?:\.(\d+))?(?:[eE][+-]?\d+)?/y;
const DIGITS = 15;

function numberProblem(found) {
  const value = Number(found[0]);
  const digits = `${found[1]}${found[2] ?? ""}`.replace(/^0+/, "");
  if (!Number.isFinite(value) || (value === 0 && digits !== "") || digits.length > DIGITS) {
    return `The number ${found[0].slice(0, 40)} would be changed. Use at most ${DIGITS} digits.`;
  }
  return null;
}

/** The first problem of `text`, which must be valid JSON; null when it parses unchanged. */
export function lossy(text) {
  const keys = []; // one entry for each open object (its keys) or list (null)
  let expectKey = false;
  let at = 0;
  while (at < text.length) {
    const character = text[at];
    if (character === '"') {
      STRING.lastIndex = at;
      const found = STRING.exec(text)[0];
      if (expectKey) {
        const key = JSON.parse(found);
        const known = keys[keys.length - 1];
        if (known.has(key)) return `The key "${key.slice(0, 60)}" is twice in one object.`;
        known.add(key);
        expectKey = false;
      }
      at += found.length;
      continue;
    }
    if (character === "-" || (character >= "0" && character <= "9")) {
      NUMBER.lastIndex = at;
      const found = NUMBER.exec(text);
      const problem = numberProblem(found);
      if (problem !== null) return problem;
      at += found[0].length;
      continue;
    }
    if (character === "{") {
      keys.push(new Set());
      expectKey = true;
    } else if (character === "[") {
      keys.push(null);
      expectKey = false;
    } else if (character === "}" || character === "]") {
      keys.pop();
      expectKey = false;
    } else if (character === ",") {
      expectKey = keys[keys.length - 1] !== null;
    }
    at += 1;
  }
  return null;
}

/** `{value}` for the text of one JSON object, with a `problem` when it does not parse unchanged;
 *  only a `problem` for any other text. */
export function readObject(text) {
  let value;
  try {
    value = JSON.parse(text);
  } catch {
    return { problem: "The settings are not valid JSON." };
  }
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return { problem: "The settings must be one JSON object, in { }." };
  }
  const problem = lossy(text);
  return problem === null ? { value } : { value, problem };
}
