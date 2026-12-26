// The form of the answers about requests ("The contract" in `docs/work/M13-18.md`), and what two
// readings of one request are compared by. Pure. An answer of another form is not shown at all;
// a value that is only not known is `request_problems.js`.

const NUMBER = /^[1-9][0-9]{0,17}$/;

const isRecord = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const isText = (value) => typeof value === "string";
const isFlag = (value) => typeof value === "boolean";
const isNumber = (value) => Number.isSafeInteger(value) && value > 0;
const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
const orNull = (check) => (value) => value === null || check(value);
const listOf = (check) => (value) => Array.isArray(value) && value.every(check);
const recordOf = (checks) => (value) => isRecord(value)
  && Object.entries(checks).every(([key, check]) => Object.hasOwn(value, key) && check(value[key]));

const SOURCE = { id: isText, name: isText, connector_type: isText, state: isText };
const LINE = {
  number: isNumber, state: isText, channel: isText, asked_by: isText, asked_at: isText,
  expires_at: orNull(isText), needs_person: isFlag, decided_by: orNull(isText),
  decided_at: orNull(isText), started_at: orNull(isText), finished_at: orNull(isText),
  source: orNull(recordOf(SOURCE)), actions: listOf(isText), failed_code: orNull(isText),
};
const CREDENTIAL = {
  name: isText, field: orNull(isText), stored: orNull(isFlag), stored_at: orNull(isText),
  settings_since: isText, asked: isFlag,
};
const RESULT = {
  steps: listOf(recordOf({
    action: isText, outcome: isText, code: orNull(isText), report: orNull(isRecord),
  })),
};
const DETAIL = {
  ...LINE,
  steps: Array.isArray, settings_digest: orNull(isText), source_state: orNull(isText), confirmable: isFlag,
  why_not: orNull(isText), asker_off: isFlag, credentials: listOf(recordOf(CREDENTIAL)),
  source_detail: orNull(recordOf({
    ...SOURCE, settings: isRecord, settings_digest: isText, source_state: isText,
    unconfirmed: isFlag, schedule: orNull(isText), reconcile_schedule: orNull(isText), review: isRecord,
  })),
  proposed: orNull(isRecord), result: orNull(recordOf(RESULT)),
};

/** The number in an address, or null for any other text. */
export function numberOf(text) {
  const value = NUMBER.test(text) ? Number(text) : null;
  return Number.isSafeInteger(value) ? value : null;
}

export const isList = recordOf({
  now: isText, requests: listOf(recordOf(LINE)), next: orNull(isNumber), waiting: isCount,
});

/** Whether this is the answer to a decision about the request `number`. */
export const isDecided = (answer, number) =>
  recordOf({ now: isText, request: recordOf(LINE) })(answer) && answer.request.number === number;

/** Whether this answers for the request `number`, and shows the settings of its own source, in the
 *  one state that the request gives for it. */
export function isDetail(answer, number) {
  if (!recordOf({ now: isText, request: recordOf(DETAIL) })(answer)) return false;
  const { number: given, source, source_detail: detail, source_state: state } = answer.request;
  return given === number && (detail === null || (source !== null && detail.source_state === state
    && Object.keys(SOURCE).every((key) => detail[key] === source[key])));
}

const LINES = ["asked_at", "asked_by", "channel", "needs_person", "expires_at", "decided_by",
  "started_at", "failed_code", "steps", "settings_digest", "source_state", "confirmable", "why_not", "asker_off",
  "credentials", "proposed", "result"];
const DETAILS = ["state", "unconfirmed", "schedule", "reconcile_schedule", "settings", "review",
  "settings_digest"];
const picked = (value, keys) => keys.map((key) => value[key]);

/** Everything of a request that its view shows, but for its state, and the state of its source
 *  when that is all the view has of it: two readings with the same text show the same. The name
 *  and the type of `source_detail` are those of `source` (`isDetail`). */
export function shownOf(request) {
  const { source, source_detail: detail } = request;
  return JSON.stringify([picked(request, LINES),
    source && [source.id, source.name, source.connector_type],
    detail && picked(detail, DETAILS)]);
}

/** The same without what storing a credential changes: whether each one is stored, and the mark
 *  that nobody has confirmed the settings. */
export const shownBesides = (request) => shownOf({ ...request,
  credentials: [],
  source_detail: request.source_detail && { ...request.source_detail, unconfirmed: false } });

/** One request as the list shows it: a row with the same text is the same request. */
export const rowOf = (line) => JSON.stringify([line.number, line.asked_at, line.asked_by,
  line.channel, line.actions, line.source && [line.source.id, line.source.name,
    line.source.connector_type]]);
