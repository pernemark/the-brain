// What a person has to look at before settings are used: `review` of the contract
// (`docs/work/M13-28.md` decision 3) and the settings themselves, as elements. The dialog
// (review_dialog.js) and the page of requests (M13-19) show them by these functions.
//
// Much of it was written by a client. Its text is only in boxes of their own (`boxed`), never in a
// sentence, a heading or a button. What the page does not know is never left out: it is shown, and
// `problemsOf` says that nobody can confirm these settings here.

import { identify, make, within } from "./dom.js";
import { escaped, knownType, settingsText } from "./format.js";

const SCHEMES = new Set(["http", "https", "smb", "file", null]);
const HOST = /^[!-~]{1,253}$/;
const LONG = 300;
const ACCESS = new Map([
  ["all_public", "Every reader can find what is read from this source."],
  ["anonymous_public", "Every reader can find what the public repositories of this host hold: the "
    + "settings say that it shows them to everybody."],
  ["share_access", "The settings say who may open the share at all. Compare them with the share "
    + "itself."],
  ["principal_host", "The settings say whose users and groups the permissions of the files mean."],
]);
const REDIRECTS = "A site in this list can redirect to another public address, which the list "
  + "cannot show. Private addresses are refused at each step, a credential goes to its own address "
  + "alone, and pages outside the scope are not taken in.";

/** Text of a client or of a source, in a box of its own that it cannot leave. */
export function boxed(value) {
  const text = escaped(value);
  const box = make("span", "client-text", text);
  if (text.length > LONG) {
    box.classList.add("is-long");
    box.tabIndex = 0;
  }
  return box;
}

const line = (className, ...parts) => within(make("p", className), ...parts);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Items as one sentence: "a, b and c". */
function joined(items) {
  return items.flatMap((item, at) => {
    if (at === 0) return item;
    return [at === items.length - 1 ? " and " : ", ", ...item];
  });
}

// --- the form of a review ------------------------------------------------------------------------

const isCount = (value) => Number.isInteger(value) && value >= 0;
const isPort = (value) => value === null || (Number.isInteger(value) && value > 0);

/** An address that the page can say in words: a host, or a directory of the deployment. */
const isPlace = (place) => SCHEMES.has(place.scheme) && isPort(place.port)
  && typeof place.subdomains === "boolean"
  && (place.host === null ? place.scheme === "file" : HOST.test(place.host));
export const isUnderstood = (each) => each.understood === true && isPlace(each);
const isUser = (user) => user !== null && typeof user === "object"
  && [true, false, null].includes(user.current)
  && Array.isArray(user.addresses) && user.addresses.every(isPlace) && isCount(user.addresses_more);
const isRecord = (value) => value !== null && typeof value === "object";

/** Whether this is a review at all; one that is not is not shown, and nobody can go on. */
export function isReview(review) {
  return isRecord(review) && isCount(review.more) && isCount(review.credentials_more)
    && [review.addresses, review.access, review.credentials]
      .every((list) => Array.isArray(list) && list.every(isRecord))
    && review.credentials.every((each) => isCount(each.more) && Array.isArray(each.used_by)
      && each.used_by.every(isUser));
}

// --- where the platform reads --------------------------------------------------------------------

/** An address in the page's one form: scheme, host, port, and in words what the host alone does
 *  not say. */
export function placeOf(place) {
  if (place.host === null) return ["a directory of this deployment"];
  const host = make("strong", "host", place.host); // an IPv6 address comes in its brackets
  const origin = within(make("span", "origin"), place.scheme === null ? "" : `${place.scheme}://`,
    host, place.port === null ? "" : `:${place.port}`);
  const rest = [
    place.subdomains ? " and all its subdomains" : "",
    place.scheme === null ? " by http and https" : "",
    place.port !== null ? "" : place.scheme === null ? ", at the usual port of each"
      : ", at its usual port",
  ].join("");
  return [origin, rest];
}

/** The `read` addresses of a review, each origin once. */
function targets(review) {
  const found = new Map();
  for (const each of review.addresses) {
    if (each.use !== "link" && isUnderstood(each)) {
      found.set(JSON.stringify([each.scheme, each.host, each.port, each.subdomains]), each);
    }
  }
  const places = [...found.values()];
  return places.length > 10 ? [`each of the ${places.length} addresses under 'Where the platform reads'`]
    : joined(places.map(placeOf));
}

function entry(each) {
  const item = make("li", "place");
  if (isUnderstood(each)) {
    item.append(line("place-line", ...placeOf(each)));
  } else {
    item.append(line("place-line is-alarm", "This address cannot be read."));
  }
  if (typeof each.path === "string") {
    item.append(line("secondary",
      each.scheme === "smb" ? "Share and directory: " : "Directory: ", boxed(each.path)));
  }
  const written = each.written === "" ? ["Nothing is written"] : ["As written: ", boxed(each.written)];
  if (each.written_cut !== false) written.push(" (cut after 2,048 characters)");
  written.push(" at ", boxed(each.where));
  if (each.count > 1) written.push(` and in ${plural(each.count - 1, "more place", "more places")}`);
  return within(item, line("secondary", ...written));
}

/** "Where the platform reads": every address, the links apart. */
export function placesPart(type, review) {
  const part = make("div", "stack-small");
  if (!isReview(review)) return part;
  const list = (each) => within(make("ul", "places"), ...each.map(entry));
  const links = review.addresses.filter((each) => each.use === "link");
  part.append(list(review.addresses.filter((each) => each.use !== "link")));
  if (review.more > 0) part.append(line("is-alarm", `${review.more} more addresses are not shown.`));
  if (type === "web") part.append(line("secondary", REDIRECTS));
  if (links.length > 0) {
    within(part, line("", "Only a link: shown to readers, never read from."), list(links));
  }
  return part;
}

/** "Who can see it". */
export function accessPart(review) {
  const part = make("div", "stack-small");
  if (!isReview(review)) return part;
  for (const { code } of review.access) {
    if (ACCESS.has(code)) part.append(line("", ACCESS.get(code)));
  }
  if (review.access.length === 0) {
    part.append(line("", "Those who may see it at the source. The settings say nothing else."));
  }
  return part;
}

// --- where the credentials go --------------------------------------------------------------------

/** Another source that uses the credential, by its name in a box. */
function userOf(user) {
  const parts = [boxed(user.name)];
  if (user.name_cut !== false) parts.push(" (cut)");
  if (user.state === "removed") parts.push(", which was removed");
  else if (user.current === false) parts.push(", not approved for it now");
  else if (user.current === null) parts.push(", its addresses were not looked at");
  return parts;
}

const moreUsers = (credential) => (credential.more === 0 ? []
  : [`and ${plural(credential.more, "more source", "more sources")}`]);

function usedBy(credential) {
  const lines = credential.used_by.map((user) => {
    const parts = ["Used by ", ...userOf(user)];
    if (user.addresses.length > 0) parts.push(" at ", ...joined(user.addresses.map(placeOf)));
    if (user.addresses_more > 0) {
      parts.push(` and ${plural(user.addresses_more, "more address", "more addresses")}`);
    }
    return line("", ...parts, ".");
  });
  if (credential.more > 0) {
    lines.push(line("", `Used by ${plural(credential.more, "more source", "more sources")}, not `
      + "named here."));
  }
  return lines;
}

/** The beginning of the warning: how sure it is depends on whether every other source was looked
 *  at and is approved for the addresses that stand there. */
function elsewhere({ used_by: users, more }) {
  if (users.length === 0) return "This source is not approved for it. Here it would go to ";
  const sure = more === 0 && users.every((user) => user.current === true);
  return `Here it ${sure ? "would" : "may"} go to an address that none of them is approved for: `;
}

const USES = new Map([
  ["own", () => [line("", "Entered in this console, for this source alone.")]],
  ["approved", () => [line("", "Approved for exactly these settings.")]],
  ["known", (credential) => [line("", "Also used by ",
    ...joined([...credential.used_by.map(userOf), ...moreUsers(credential).map((each) => [each])]),
    ", at the same address. Nobody has approved it for this source.")]],
  ["first", (credential, review) => [line("is-warning",
    "No other source uses it. It would go to ", ...targets(review), ".")]],
  ["changed", (credential, review) => [
    line("is-alarm", "It was approved for other settings of this source. It is not known whether "
      + "the address was another one. ",
    within(make("strong"), "Here it would go to ", ...targets(review), ".")),
    ...usedBy(credential)]],
  ["new", (credential, review) => [...usedBy(credential),
    line("is-alarm", within(make("strong"), elsewhere(credential), ...targets(review), "."))]],
]);

/** The words for one credential of a review, by its `use`; none for a use that is not known. */
export const credentialWords = (each, review) =>
  (isReview(review) && USES.get(each.use)?.(each, review)) || [];

/** "Where the credentials go": one entry for each name in the settings. */
export function credentialsPart(review) {
  const part = make("div", "stack-small");
  if (!isReview(review)) return part;
  if (review.credentials.length === 0) part.append(line("", "The settings name no credential."));
  const list = make("ul", "places");
  for (const each of review.credentials) {
    list.append(within(make("li", "place"), line("", "Credential: ", boxed(each.name)),
      ...credentialWords(each, review)));
  }
  part.append(list);
  if (review.credentials_more > 0) {
    part.append(line("is-alarm", `${review.credentials_more} more credentials are not shown.`));
  }
  return part;
}

/** A credential would go to an address for which nobody has approved it: a click is not enough. */
export const needsHold = (review) =>
  !isReview(review) || review.credentials.some((each) => each.use === "new" || each.use === "changed");

// --- the settings --------------------------------------------------------------------------------

/** All settings as JSON, whole, in a box with its own scroll bar. `written` makes the text. */
export function settingsPart(settings, written = settingsText) {
  const text = written(settings);
  const count = plural(text.split("\n").length, "line", "lines");
  const label = line("secondary", `As JSON, ${count}.`);
  const box = make("pre", "client-text settings-text", text);
  box.tabIndex = 0;
  box.setAttribute("role", "region");
  box.setAttribute("aria-label", `All settings, ${count}`);
  box.setAttribute("aria-describedby", identify(label));
  return within(make("div", "stack-small"), label, box);
}

/** A whole number that `JSON.parse` may have changed: the page would show another one. */
function inexact(settings) {
  const open = [settings];
  while (open.length > 0) {
    const value = open.pop();
    if (typeof value === "number" && Math.abs(value) > Number.MAX_SAFE_INTEGER) return true;
    if (isRecord(value)) for (const part of Object.values(value)) open.push(part);
  }
  return false;
}

/** Why nobody can confirm these settings here, one paragraph for each reason; none when a person
 *  has everything before him. */
export function problemsOf(type, settings, review) {
  const found = [];
  const unknown = (what, value) => found.push(line("", `This page does not know this ${what}: `,
    boxed(value), ". Use the page that came with the server."));
  if (!knownType(type)) unknown("type of source", type);
  if (inexact(settings)) {
    found.push(line("", "The settings hold a number that this page cannot show exactly."));
  }
  if (!isReview(review)) {
    found.push(line("", "The server's answer about these settings could not be read."));
    return found;
  }
  const { addresses, access, credentials } = review;
  const first = (list, fits) => list.find(fits);
  if (addresses.some((each) => each.understood !== true)) {
    found.push(line("", "An address cannot be read, so it is not known where the platform would "
      + "go."));
  }
  const use = first(addresses, (each) => each.use !== "read" && each.use !== "link");
  if (use) unknown("use of an address", use.use);
  const place = first(addresses, (each) => each.understood === true && !isPlace(each));
  if (place) unknown("kind of address", place.scheme);
  if (!addresses.some((each) => each.use === "read")) {
    found.push(line("", "The server names no address that the platform would read from."));
  }
  const code = first(access, (each) => !ACCESS.has(each.code));
  if (code) unknown("setting of who can see it", code.code);
  const credential = first(credentials, (each) => !USES.has(each.use));
  if (credential) unknown("use of a credential", credential.use);
  if (review.more > 0) found.push(line("", "There are more addresses than are shown."));
  if (review.credentials_more > 0) {
    found.push(line("", "There are more credentials than are shown."));
  }
  return found;
}
