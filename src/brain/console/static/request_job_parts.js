// What the page says of a request for the index, the purge, earlier revisions or the bucket
// (`docs/work/M13-33.md` decisions 3 and 4, `docs/work/M12-111.md` decision 5): the last count or check that stands under a request
// that waits, and the reports, as a name and a value for each line. One table has the words.

import { unknown } from "./client_text.js";
import { make, within } from "./dom.js";
import { instant, stamp } from "./format.js";
import { card, facts, has, isCount, isRecord, isText, line, orNull, span,
} from "./request_blocks.js";
import { boxed } from "./review_box.js";

const DAY = 24 * 60 * 60 * 1000;

// --- the words of the reports --------------------------------------------------------------------

// A form gives what stands as the value, or null for a value that this page does not know.
const number = (value) => (isCount(value) ? [String(value)] : null);
const text = (value) => (isText(value) ? [boxed(value)] : null);
const index = (value) => (value === null ? ["None"] : text(value));
const lasting = (value) => (isCount(value) ? [span(value)] : null);

const FOUND = new Map([
  ["ok", "The index has what is stored"],
  ["no_index", "There is no index"],
  ["stale", "The index was built for an older version"],
  ["pending", "Some of what is stored is not in the index yet"],
  ["count", "The index has another number of entries than is stored"],
]);
const found = (value) => (FOUND.has(value) ? [FOUND.get(value)] : null);

const REFUSED = new Map([
  ["too_many_missing", "Too much is missing"],
  ["too_many_unknown", "Too much is unknown"],
]);
const refused = (value) => (Array.isArray(value) && value.every((each) => REFUSED.has(each))
  ? [value.length === 0 ? "Nothing" : value.map((each) => REFUSED.get(each)).join(". ")] : null);

const STOPPED = { step: isText, state: isText, error_type: isText, source_id: orNull(isText) };
function stopped(value) {
  if (!Array.isArray(value) || !value.every((each) => has(each, STOPPED)
    && Object.keys(each).length === Object.keys(STOPPED).length)) return null;
  if (value.length === 0) return ["None"];
  return [within(make("ul", "places"), ...value.map((each) => within(make("li", "place"),
    boxed(each.step), " ", boxed(each.state), " ", boxed(each.error_type),
    ...(each.source_id === null ? [] : [" ", boxed(each.source_id)]))))];
}

const REVISION = {
  id: isText, source_revision: isText, fetched_at: isText, size: orNull(isCount), shared: isCount,
  state: (value) => ["fetched", "removing", "removed"].includes(value),
};
const STANDS = { fetched: "Stored", removing: "Removed in part", removed: "Removed" };
const isRevision = (each) => has(each, REVISION)
  && Object.keys(each).length === Object.keys(REVISION).length;

function revision({ id, source_revision: at, fetched_at: time, size, shared, state }) {
  return within(make("li", "place"), line("", `${STANDS[state]}, fetched ${stamp(time)} UTC. `,
    size === null ? "" : `${size} bytes. `, `Other places with the same bytes: ${shared}.`),
  line("", "Source revision: ", boxed(at)), line("", "Revision: ", boxed(id)));
}

const listOf = (items) => within(make("ul", "places"), ...items);
const revisions = (value) => {
  if (!Array.isArray(value) || !value.every(isRevision)) return null;
  return value.length === 0 ? ["None"] : [listOf(value.map(revision))];
};
const ids = (value) => {
  if (!Array.isArray(value) || !value.every(isText)) return null;
  return value.length === 0 ? ["None"]
    : [listOf(value.map((each) => within(make("li", "place"), boxed(each))))];
};
const until = (value) => (value === null ? ["Nothing"]
  : isText(value) ? [`${stamp(value)} UTC`] : null);

const job = (value) => (value === null ? ["None"] : text(value));

const ITEMS = {
  removed: ["Items of removed sources", number],
  retired: ["Items of retired collections", number],
  deleted: ["Deleted items", number],
};
const COUNTS = {
  objects: ["Objects in the bucket", number],
  rows: ["Records in the database", number],
  adopted: ["Objects without a record", number],
  lost_results: ["Records without an object, which can be made again", number],
  lost_sources: ["Records without an object, which cannot be made again", number],
  lost_unused: ["Records without an object, which nothing used", number],
  foreign: ["Other files in the bucket", number],
};
const CHECKED = { counts: COUNTS, refused: ["Refused", refused] };

/** For each action the lines of its report: `[name, form]` for a key, or the lines of a key that
 *  holds several. */
export const REPORTS = {
  reindex: { job_id: ["The job that does it", text] },
  check_index: {
    state: ["What was found", found],
    index: ["Index", index],
    documents: ["Entries stored for it", number],
    indexed: ["Entries in the index", number],
    pending: ["Still to be indexed", number],
  },
  rebuild_index: {
    index: ["New index", text],
    replaced: ["Older indexes replaced", number],
    sources: ["Sources", number],
    items: ["Items", number],
    documents: ["Entries", number],
    catch_up_failed: ["Sources whose latest changes are not in it", number],
  },
  count_purge: { window_seconds: ["Retention window", lasting], due: ITEMS },
  purge: {
    window_seconds: ["Retention window", lasting],
    totals: {
      indexes: ["Unused indexes", number],
      ...ITEMS,
      collections: ["Collections", number],
      relationships: ["Relationships", number],
      repositories: ["Repositories", number],
      waiting: ["Repositories that wait for the indexer", number],
      mirrors: ["Mirrors", number],
      records: ["Records", number],
      blobs: ["Stored copies in the bucket", number],
    },
    stopped: ["Steps that did not finish", stopped],
    stopped_more: ["More steps that did not finish", number],
  },
  count_revisions: {
    source: ["Source", text],
    item: ["Item", text],
    revisions: ["Earlier revisions", revisions],
    more: ["More revisions that are not listed", number],
    digest: ["Digest of this list", text],
  },
  remove_revisions: {
    source: ["Source", text],
    item: ["Item", text],
    removed: ["Removed", ids],
    unfinished: ["Nobody can read them, but their stored bytes are still there", ids],
    held_elsewhere: ["Revisions that hold the same bytes and stay readable", number],
    waits_until: ["What is left can go after", until],
    waits_for: ["Before what is left can go, the worker has to run this job to its end", job],
  },
  check_content_store: CHECKED,
  repair_content_store: CHECKED,
  ensure_bucket: {},
};

function walk(table, report, rows, strange) {
  for (const [key, value] of Object.entries(report)) {
    const entry = Object.hasOwn(table, key) ? table[key] : undefined;
    const shown = Array.isArray(entry) ? entry[1](value) : null;
    if (shown !== null) rows.push([entry[0], shown]);
    else if (entry !== undefined && !Array.isArray(entry) && isRecord(value)) {
      walk(entry, value, rows, strange);
    } else strange.push([key, value]);
  }
}

/** `{rows, strange}` of the report of a step, or null when the action is none of this table.
 *  `strange` are the keys, with their values, that this page has no words for. */
export function jobReport(action, report) {
  if (!Object.hasOwn(REPORTS, action) || !isRecord(report)) return null;
  const rows = [];
  const strange = [];
  walk(REPORTS[action], report, rows, strange);
  return { rows, strange };
}

const strangeLines = (strange) => strange.map(([key, value]) =>
  unknown("part of a report", boxed(key), ": ", boxed(value)));

/** The report as nodes. */
export const reportParts = ({ rows, strange }) =>
  [...(rows.length > 0 ? [facts(rows)] : []), ...strangeLines(strange)];

// --- what stands under a request that waits ------------------------------------------------------

const LAST = { finished_at: isText, report: isRecord };
export const JOB_FORMS = [
  ["purge", (value) => has(value, {
    window_seconds: orNull(isCount), last_count: orNull((each) => has(each, LAST)),
  })],
  ["repair", (value) => has(value, { last_check: orNull((each) => has(each, LAST)) })],
  ["revisions", (value) => has(value, {
    source_name: orNull(isText), last_count: orNull((each) => has(each, LAST)),
    revisions: (each) => has(each, {
      source: isText, item: isText, expected_digest: isText,
      revisions: orNull((list) => Array.isArray(list) && list.every(isText)),
    }),
  })],
];

/** Whether a purge says what it would remove: without that nobody can confirm it. */
export const isCounted = (value) => isCount(value.last_count?.report.window_seconds);

/** Whether the count is of the list that the removal expects. */
export const isListed = (value) =>
  value.last_count?.report.digest === value.revisions.expected_digest;

const PROPOSED = {
  purge: ["last_count", "count_purge"],
  repair_content_store: ["last_check", "check_content_store"],
  remove_revisions: ["last_count", "count_revisions"],
};

/** What this page does not know in the count or the check that is proposed. */
export function proposedStrange({ actions, proposed }) {
  const [action] = actions;
  if (!Object.hasOwn(PROPOSED, action)) return [];
  const [key, of] = PROPOSED[action];
  const last = proposed?.[key];
  if (!isRecord(last?.report)) return [];
  return strangeLines(jobReport(of, last.report).strange);
}

const isOld = (now, time) => !(instant(now) - instant(time) <= DAY);
const otherWindow = (seconds) => "This console has another retention window than the process that "
  + `deletes: ${span(seconds)}. Look at the deployment's settings.`;

function purgePart(proposed) {
  const part = card("What the last count found");
  const last = proposed.last_count;
  if (last === null) {
    part.append(line("is-alarm", "Nobody has counted what this would remove."));
    return part;
  }
  part.append(line("", `Counted at ${stamp(last.finished_at)} UTC.`),
    ...reportParts(jobReport("count_purge", last.report)));
  const window = last.report.window_seconds;
  if (isCount(window) && window !== proposed.window_seconds) {
    part.append(line("is-warning has-sign", otherWindow(window)));
  }
  return part;
}

function repairPart(proposed, now) {
  const part = card("What the last check found");
  const last = proposed.last_check;
  if (last === null) {
    part.append(line("", "Nobody has checked the bucket. The limits of the repair hold all the "
      + "same, unless an option above lifts them."));
    return part;
  }
  part.append(line("", `Checked at ${stamp(last.finished_at)} UTC.`),
    ...reportParts(jobReport("check_content_store", last.report)));
  if (isOld(now, last.finished_at)) part.append(line("is-warning has-sign", "This is old."));
  return part;
}

const NOT_REACHED = "It does not reach the source and its history, the Git mirror until it is made "
  + "anew, clones, backups and old versions of the bucket, or whoever has already read it. A "
  + "password that was in a file must be changed: removing the copy is no cure.";
const NOT_A_BAN = "If the source reports a removed revision as current again, it is fetched and "
  + "stored as new.";

function revisionsPart(proposed) {
  const part = card("What would be removed");
  const { source_name: name, last_count: last, revisions: asked } = proposed;
  part.append(line("", "Source: ", boxed(name ?? asked.source)),
    line("", "Item: ", boxed(asked.item)));
  if (last === null || !isListed(proposed) || !Array.isArray(last.report.revisions)) {
    part.append(line("is-alarm", "Nobody has counted this list of revisions of the item."));
    return part;
  }
  const taken = last.report.revisions.filter((each) => (asked.revisions === null
    ? each.state !== "removed" : asked.revisions.includes(each.id)));
  const shown = revisions(taken);
  part.append(line("", `Revisions: ${taken.length}. Counted at ${stamp(last.finished_at)} UTC.`),
    ...(shown === null ? [unknown("revision", boxed(taken))] : shown),
    line("is-warning has-sign", "This cannot be undone."), line("", NOT_REACHED),
    line("", NOT_A_BAN));
  return part;
}

/** The card of a deletion that waits, from what is proposed. */
export function jobPart(form, proposed, now) {
  if (form === "revisions") return revisionsPart(proposed);
  return form === "purge" ? purgePart(proposed) : repairPart(proposed, now);
}
