// The entries of `request_actions.js` for the index, the purge and the bucket
// (`docs/work/M13-33.md` decision 3). Pure. None of them is carried out by the console. A sentence
// is a text, or a list of texts and of `{ strong }`; it may use what the server proposes.

import { isCount, isText, orNull, span } from "./request_blocks.js";

const isFlag = (value) => typeof value === "boolean";
const RUNNER = "Stop the process 'request-runner'. ";

/** An action that nobody has to confirm: it has a name and one sentence. */
const direct = (by, name, sentence, source = false) => ({
  name, keys: {}, sentence: () => sentence, shows: {}, by, source, stop: null,
});

const rebuildSentence = ({ lock_wait_seconds: lock, grace_seconds: grace }) => "Build the search "
  + "index anew from what is stored. This can take hours; when the deployment uses an embedding "
  + "service, every text is embedded again. The search goes on with the old index; what is new or "
  + `changed is not found until it ends. It waits at most ${span(lock)} for index jobs that are `
  + `running, and keeps the old index for ${grace === null
    ? "four search time-outs of this deployment" : span(grace)} after the switch.`;

/** With the window of the last count, which is that of the process that deletes. */
function purgeSentence(step, proposed) {
  const window = proposed?.last_count?.report.window_seconds;
  return "Remove for good the stored copies of what was deleted, retired or removed longer ago than "
    + `${isCount(window) ? span(window) : "the retention window"}. This cannot be undone.`;
}

const ITEM = { source: isText, item: isText };
const isIds = (value) => Array.isArray(value) && value.every(isText);

const removalSentence = ({ revisions }) => "Remove for good the stored copies of "
  + `${revisions === null ? "all earlier revisions" : `named earlier revisions (${revisions.length})`}`
  + " of one item of a source. This cannot be undone.";

const many = { strong: "however many" };
const repairSentence = ({ allow_missing: missing, allow_unknown: unknown }) => [
  "Compare the records with the bucket, and change the records. ",
  ...(missing ? ["Delete the records of missing objects, ", many, " they are. "]
    : ["Change nothing when too many are missing. "]),
  ...(unknown ? ["Take in unknown objects, ", many, " they are. The next purge deletes for good "
    + "those that nothing refers to. "] : ["Change nothing when too many are unknown. "]),
  "What the next purge deletes cannot be brought back.",
];

export const JOBS = [
  ["reindex", direct("worker", "Index a source again",
    "Index the source anew from what is stored. Nothing is fetched.", true)],
  ["check_index", direct("worker", "Check the search index",
    "Compare the search index with what is stored. Nothing is changed.")],
  ["rebuild_index", {
    name: "Build the search index anew",
    keys: { lock_wait_seconds: (value) => isCount(value) && value > 0,
      grace_seconds: orNull(isCount) },
    sentence: rebuildSentence,
    shows: {},
    by: "worker",
    source: false,
    does: () => "builds the search index anew",
    confirm: "click",
    stop: null,
    besides: "The search goes on with the index that is in use.",
  }],
  ["count_purge", direct("runner", "Count what the purge would delete",
    "Count what a purge would remove for good now. Nothing is removed.")],
  ["purge", {
    name: "Purge deleted content",
    keys: {},
    sentence: purgeSentence,
    shows: { proposed: "purge" },
    by: "runner",
    source: false,
    does: () => "removes the stored copies for good",
    confirm: "hold",
    stop: { "": { text: `${RUNNER}What was deleted by then cannot be brought back.` } },
  }],
  ["count_revisions", {
    ...direct("runner", "Count earlier revisions",
      "List the earlier revisions of one item of a source. Nothing is removed."),
    keys: ITEM,
  }],
  ["remove_revisions", {
    name: "Remove earlier revisions",
    keys: { ...ITEM, revisions: orNull(isIds), expected_digest: isText },
    sentence: removalSentence,
    shows: { proposed: "revisions" },
    by: "runner",
    source: false,
    does: () => "removes the stored copies for good",
    confirm: "hold",
    stop: { "": { text: `${RUNNER}What was removed by then cannot be brought back.` } },
  }],
  ["check_content_store", direct("runner", "Check the content store",
    "Compare the records with the bucket. Nothing is changed.")],
  ["ensure_bucket", direct("runner", "Make the bucket",
    "Make the bucket of the content store, if it is not there.")],
  ["repair_content_store", {
    name: "Repair the content store",
    keys: { allow_missing: isFlag, allow_unknown: isFlag },
    sentence: repairSentence,
    shows: { proposed: "repair" },
    by: "runner",
    source: false,
    does: () => "changes the records of the content store",
    confirm: "hold",
    stop: { "": { text: `${RUNNER}What was changed by then stays changed.` } },
  }],
];
