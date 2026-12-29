// What the page says of a request for the index, the purge or the bucket
// (`docs/work/M13-33.md` decisions 3 and 4): the last count or check that stands under a request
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
];

/** Whether a purge says what it would remove: without that nobody can confirm it. */
export const isCounted = (value) => isCount(value.last_count?.report.window_seconds);

/** What this page does not know in the count or the check that is proposed. */
export function proposedStrange({ actions, proposed }) {
  const [action] = actions;
  const [key, of] = action === "purge" ? ["last_count", "count_purge"]
    : ["last_check", "check_content_store"];
  const last = proposed?.[key];
  if (!["purge", "repair_content_store"].includes(action) || !isRecord(last?.report)) return [];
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

/** The card of a `purge` or a `repair_content_store` that waits, from what is proposed. */
export const jobPart = (form, proposed, now) =>
  (form === "purge" ? purgePart(proposed) : repairPart(proposed, now));
