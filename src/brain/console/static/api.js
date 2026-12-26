// The only module that calls the API and the only one that holds the operator token.
//
// The token lives in `token` below, in memory, and is never exported. A sign-in is a session: an
// opaque object that carries nothing. Every request belongs to a task (a session and the view that
// asked), and an answer whose session or view is over is dropped unread (`Dropped`).

import { isDecided, isDetail, isList } from "./request_shape.js";

const LIMIT = 30_000;
const WRITE_LIMIT = 60_000;
const TEST_LIMIT = 150_000;
const TOKEN = /^[A-Za-z0-9._~+/-]+=*$/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const FIELD = /^[a-z][a-z0-9_]{0,63}$/;
const CODES = new Set([
  "404 not_found", "409 expired", "409 already_decided", "409 asker_off", "409 name_taken",
  "409 changed", "409 removed", "409 not_ready", "409 not_on",
  "409 credential_entry_off", "413 too_large", "422 invalid",
]);
const FIELDS = new Set([
  "name", "connector_type", "schedule", "reconcile_schedule", "settings", "value", "references",
  "shown_digest", "shown_state", "asked_at",
]);
export const NOT_OPERATOR = "This token is valid but its identity is not an enabled operator.";

let token = "";
let session = null;
let writes = 0;
let onExpired = () => {};
const open = new Map(); // what ends each open request, and whether somebody waits for its answer

/** The answer belongs to a session or a view that is over. Nothing of it is used. */
export class Dropped extends Error {}

/** A request that did not succeed. `message` is text for the operator. */
export class Failure extends Error {
  constructor(message, { status = 0, code = "", field = null } = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.field = field;
  }
}

export const validId = (id) => typeof id === "string" && UUID.test(id);
export const validField = (field) => typeof field === "string" && FIELD.test(field);
export const tokenFormOk = (text) =>
  text.length >= 32 && text.length <= 4096 && TOKEN.test(text);
export const currentSession = () => session;
/** True while any request is open whose answer the open view waits for. */
export const busy = () => [...open.values()].includes(true);
/** Changes when a write starts and when it ends: a read that spans a change may be out of date. */
export const writeMark = () => writes;
export const whenExpired = (callback) => { onExpired = callback; };

/** The task of one action: the session of this moment, and an owner whose `closed` ends it. */
export const task = (owner = {}) => Object.freeze({ session, owner });
const live = (which) =>
  which.session !== null && which.session === session && which.owner.closed !== true;

function forget() {
  token = "";
  session = null;
  for (const controller of open.keys()) controller.abort();
  open.clear();
}

/** End the session, or without one a sign-in that is under way. */
export const signOut = forget;

function refusal(status, body) {
  const error = body !== null && typeof body === "object" ? body.error : null;
  if (error !== null && typeof error === "object" && typeof error.message === "string"
      && error.message !== "" && CODES.has(`${status} ${error.code}`)) {
    const field = FIELDS.has(error.field) ? error.field : null;
    return new Failure(error.message, { status, code: error.code, field });
  }
  if (status === 403) return new Failure(NOT_OPERATOR, { status });
  if (status === 503) {
    return new Failure("The service is not ready. Try again in a moment.", { status });
  }
  if (status >= 500) {
    return new Failure("The server had an error. Check the source's state before you try again.",
      { status });
  }
  return new Failure("The server refused the request.", { status });
}

function parsed(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/** One exchange with `bearer`; `alive` says whether its answer may still be used, `awaited` whether
 *  the open view waits for it. */
async function exchange(bearer, method, path, body, limit, alive, awaited = true) {
  const controller = new AbortController();
  let late = false;
  const timer = setTimeout(() => { late = true; controller.abort(); }, limit);
  open.set(controller, awaited);
  try {
    const headers = { Authorization: `Bearer ${bearer}`, Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit",
      cache: "no-store",
      redirect: "error",
      referrerPolicy: "no-referrer",
      signal: controller.signal,
    });
    if (!alive()) throw new Dropped();
    if (response.status === 401) return { status: 401, text: "" };
    const text = await response.text();
    if (!alive()) throw new Dropped();
    return { status: response.status, text };
  } catch (error) {
    if (error instanceof Dropped || !alive()) throw new Dropped();
    throw new Failure(late
      ? "No answer came in time. The action may still have happened: check the source's state."
      : "The connection was lost. The action may still have happened: check the source's state.");
  } finally {
    clearTimeout(timer);
    open.delete(controller);
  }
}

async function request(which, method, path, body, longer = 0, awaited = true) {
  if (!live(which)) throw new Dropped();
  const write = method !== "GET";
  const limit = longer || (write ? WRITE_LIMIT : LIMIT);
  if (write) writes += 1;
  try {
    const answer = await exchange(token, method, path, body, limit, () => live(which), awaited);
    if (answer.status === 401) {
      forget();
      onExpired();
      throw new Dropped();
    }
    const value = parsed(answer.text);
    if (answer.status < 200 || answer.status > 299) throw refusal(answer.status, value);
    if (value === null || typeof value !== "object") throw unreadable();
    return { value, text: answer.text };
  } finally {
    if (write) writes += 1;
  }
}

const unreadable = () =>
  new Failure("The server's answer could not be read. Check the source's state.");

/** Try a token. True when it was accepted, else a `Failure`; `Dropped` when `owner` is closed. */
export async function signIn(value, owner) {
  if (!tokenFormOk(value)) throw new Failure("That is not an operator token.");
  const { status, text } = await exchange(
    value, "GET", "api/sources", undefined, LIMIT, () => owner.closed !== true && session === null);
  if (status === 401) throw new Failure("That token was not accepted.", { status });
  const body = parsed(text);
  if (status !== 200) throw refusal(status, body);
  if (body === null || !Array.isArray(body.sources)) throw unreadable();
  token = value;
  session = Object.freeze({});
}

const base = (id) => {
  if (!validId(id)) throw new Failure("This source has no valid id.");
  return `api/sources/${id}`;
};

async function detail(which, method, path, body, id) {
  const { value, text } = await request(which, method, path, body);
  const source = value.source;
  if (source === null || typeof source !== "object" || !validId(source.id)
      || (id !== undefined && source.id !== id)) throw unreadable();
  return { answer: value, text };
}
const answerOf = async (...args) => (await detail(...args)).answer;

export async function listSources(which) {
  const { value } = await request(which, "GET", "api/sources");
  if (!Array.isArray(value.sources) || !Array.isArray(value.connector_types)) throw unreadable();
  return value;
}
export const readSource = async (which, id) => answerOf(which, "GET", base(id), undefined, id);
/** `{answer, text}`: the form also checks that the text parses without a change. */
export const readForForm = async (which, id) => detail(which, "GET", base(id), undefined, id);
export const createSource = async (which, body) => answerOf(which, "POST", "api/sources", body);
export const updateSource = async (which, id, body) => answerOf(which, "PUT", base(id), body, id);
export const removeSource = async (which, id) => answerOf(which, "DELETE", base(id), undefined, id);
export const approve = async (which, id, body) =>
  answerOf(which, "POST", `${base(id)}/approve`, body, id);
/** What adding or changing a source to `body` would mean. Nothing is stored. */
export const checkSource = async (which, body) =>
  (await request(which, "POST", "api/sources/check", body)).value;
/** Switch on the settings of `confirmation` (review_dialog.js), else `changed`. Switching off needs
 *  none. */
export const switchSource = async (which, id, on, confirmation) => (on
  ? answerOf(which, "POST", `${base(id)}/enable`, confirmation, id)
  : answerOf(which, "POST", `${base(id)}/disable`, {}, id));

export async function storeCredential(which, id, field, body) {
  if (!validField(field)) throw new Failure("This credential has no valid name.");
  return answerOf(which, "PUT", `${base(id)}/credentials/${field}`, body, id);
}
/** Store a value that a request asks for. The caller compares the source and the digest of the
 *  answer: another one is a change, and not an answer that cannot be read. */
export async function storeAsked(which, id, field, body) {
  if (!validField(field)) throw new Failure("This credential has no valid name.");
  return answerOf(which, "PUT", `${base(id)}/credentials/${field}`, body);
}
export async function queueSync(which, id) {
  return (await request(which, "POST", `${base(id)}/sync`, {})).value.queued === true;
}
/** Test the settings of `confirmation` (review_dialog.js), else `changed`. */
export async function testSource(which, id, confirmation) {
  const { value } = await request(which, "POST", `${base(id)}/test`, confirmation, TEST_LIMIT);
  if (value.report === null || typeof value.report !== "object") throw unreadable();
  return value.report;
}

async function requests(which, query, awaited = true) {
  const { value } = await request(which, "GET", `api/requests?${query}`, undefined, 0, awaited);
  if (!isList(value)) throw unreadable();
  return value;
}
/** How many requests wait for a person. No view waits for the answer. */
export const countRequests = async (which) =>
  (await requests(which, "state=waiting&limit=1", false)).waiting;
/** 50 requests, newest first: those that wait or all, from the number `before` on. */
export const listRequests = async (which, waiting, before = null) => requests(which,
  `${waiting ? "state=waiting&" : ""}${before === null ? "" : `before=${before}&`}limit=50`);
export async function readRequest(which, number) {
  const { value } = await request(which, "GET", `api/requests/${number}`);
  if (!isDetail(value, number)) throw unreadable();
  return value;
}
async function decide(which, number, verb, body) {
  const { value } = await request(which, "POST", `api/requests/${number}/${verb}`, body);
  if (!isDecided(value, number)) throw unreadable();
}
/** Let what the request `number` asks for happen. `body` says which one was shown
 *  (request_offer.js). Nothing here sends it again. */
export const confirmRequest = (which, number, body) => decide(which, number, "confirm", body);
export const rejectRequest = (which, number) => decide(which, number, "reject", {});
/** The answer for a path that this deployment does not have: it has no requests. */
export const isAbsent = (error) =>
  error instanceof Failure && error.status === 404 && error.code === "";
