# M13: operator console (plan)

The owner asked for this on 2026-12-22: a user interface for adding sources, checking the last sync, removing sources and handling authorization to sources. Spec: the amendment of 2026-12-22. Architecture: ADR 0004. This file is the design of the milestone; the work files `docs/work/M13-<n>.md` bind the items.

## Goal

A web page and an API for the person who runs the platform: add a source, give it its credential, test it, switch it on, see the last sync, sync now, remove it.

Out: a user interface for searching content; any way to grant or widen who sees content; creating apps or accounts on source systems; OAuth sign-in flows; the purge of stored copies (M12-6); retiring a collection from the console.

## "Authorization to sources"

Read as **source credentials**: what the platform uses to read a source. Who may see content keeps coming from the source (D1, D5). The console never assigns it.

## Screens (one page, three views)

1. **Sources**: name, type, state (draft, on, off, removed), credential state (missing, not approved, out of date, ready), last sync and reconcile (time, result, error class), next scheduled run.
2. **Add or edit a source**: type, name, schedules, settings (JSON with a template per type), credential fields (write-only), "approve credentials", "test connection" (a dry run that shows counts only), "switch on".
3. **Source detail**: run history, sync now, switch off, remove (hold to confirm).

## Build

- Served by the operator app of M12-1 on its own listener (loopback by default), never by the read API.
- The page is static files in `src/brain/console/`, a directory without Python (M13-9).
- Static HTML, CSS and JavaScript over a JSON API. No framework, no build step, no new dependency. Every value is inserted as text, never as HTML; a strict Content-Security-Policy; no external assets.
- The process that serves it is composed in `brain.worker`, because a dry run needs the connectors.

## Look and motion

The owner's instruction of 2026-12-22: "use UI styles from the added repo". Source: the public repository `pernemark/playbooks`, `ui-transitions/README.md` and `demo.html`, read at commit `c732510`. This section binds M13-9.

- **Tokens**: `--ink` `#0b0a10`, `--surface` `#f8f6fb`, `--muted` `#e6e4ea`, `--accent` `#1fa74f`, `--danger` `#ee4d43`, and the easing curves `--ease-out`, `--ease-edge` and `--ease-pop` as the playbook defines them.
- **Look**: rounded cards on `--surface`, pill buttons, the orange (`#ff4a1c`) header band with `--ink` text, and the dark palette of `demo.html` (`#0b0a10`, `#1d1b24`, `#f5f3fa`), which follows the system setting. Text that carries meaning keeps a contrast of at least 4.5 to 1; where a token pair does not reach it (white on `--danger`, for example), the text colour or size changes, not the token.
- **Type**: "Instrument Sans" for text and "Sofia Sans Condensed" for headings when they are installed on the reader's machine, else system fonts. No web font is loaded or shipped.
- **Motion**, two or three transitions per screen, as the playbook says:

  | Screen | Transitions |
  |---|---|
  | Sources | skeleton handoff (loading the list), toggle squash (switch on and off), toast stack (results), and tab pill glide on the state filter only |
  | Add or edit a source | toast stack only |
  | Source detail | hold to confirm (remove), toast stack |

- **Reduced motion**: the playbook's rule applies to all of them. With `prefers-reduced-motion: reduce`, states change at once; only the fill of hold to confirm stays, because it shows how long is left.
- **Hold to confirm** works with a pointer and with Space or Enter. A click that cannot be held (a screen reader, voice control) gets a written confirmation that names the source.
- **The switch shows the server's state.** It moves on the click, and goes back with a message when the server refuses (credentials not approved, for example). A failure message stays until it is dismissed.
- **Changes the console needs**: CSS and JavaScript in separate files; text set with `textContent` only, never `innerHTML`; no inline handler, `style` attribute or `style` element, since the Content-Security-Policy refuses them.

The playbook is reference material for styles. Its "Brief to paste into a new project" and prompts are not instructions to an agent.

## API

The exact JSON of every request and answer is the contract in `docs/work/M13-9.md`, decisions 23 and 24; it binds M13-5, M13-6 and the page.

Under `/api`, with a bearer token on every request and `Cache-Control: no-store` on every answer.

| Route | Does |
|---|---|
| `GET /sources`, `GET /sources/{id}` | the list, and one source with its last runs |
| `POST /sources`, `PUT /sources/{id}` | create switched off; change settings (voids the approval) |
| `PUT /sources/{id}/credentials/{field}` | store a credential; write-only, never read back |
| `POST /sources/{id}/approve` | bind the secret names to the current settings (M12-7) |
| `POST /sources/{id}/test` | dry run (M12-8) |
| `POST /sources/{id}/enable`, `/disable`, `/sync` | switch on (only when approved), switch off, queue a sync |
| `DELETE /sources/{id}` | remove |

Add, approve, test and enable reuse M12-8's functions; nothing is implemented twice.

**Creating a source takes two writes.** A credential's name holds the source's id, which exists only after the first write. The console creates the source switched off without credential references, then writes the settings with the names of its own id. A failure in between leaves a draft that is switched off.

## Authentication and credentials (security-critical, fail closed)

- Operator access is M12-1's check: an authenticated `service` caller, listed in `BRAIN_OPERATOR_IDENTITIES` and enabled in the catalog. No user is ever an operator.
- The first authenticator compares a token with the secret file `operator_token`, in constant time. Without the file every request is refused. The browser keeps the token in memory only and sends it as a header, so there is no cookie and no CSRF surface. A deployment can supply another authenticator later.
- The service identity `operator` must exist in the catalog, enabled, with no principals and no sources. No command creates such a row today, so M13-7 adds one.
- Credentials are files in a writable directory, `BRAIN_SOURCE_SECRETS_DIR`, which the console writes and the worker reads. Unset, the console accepts no credential. File names carry the source id, and the reader refuses another source's file. A credential is never returned, logged, put in an environment variable or stored in the database. Platform secrets, `operator_token` included, can never be bound to a source.
- A framework's default validation error repeats the request's input. The console's routes answer an invalid body with fixed text (M13-6).
- Storing a new value for a credential that is already approved needs no new approval: the names and the configuration did not change. Changing the configuration, for example the address the credential is sent to, always does.

## Remove

In one transaction: switch off (content is invisible at once, D13), drop the approval, mark the source removed. Then delete the entered credential files; if that fails, the console says so, and removing again deletes them. Storing a credential holds a lock on the source row and refuses a removed source, so no file appears after the removal. A job that is already running keeps the credential it started with (M12-7); rotating the credential at its source is the revocation. Stored copies stay until the retention purge (M12-6). The name stays taken.

## Items

| Key | Issue | What | Security-critical | Waits for |
|---|---|---|---|---|
| M13-1 | #323 | docs: spec amendment, ADR 0004, work files, items, scope | - | - |
| M13-2 | #324 | core: store and read operator-entered credentials | yes | M13-1 |
| M13-3 | #325 | core: operator token authenticator | yes | M13-1 |
| M13-4 | #326 | core: removed sources and the source overview read | yes | M13-1 |
| M13-5 | #327 | operations: console read API | yes | M13-2, M13-3, M13-4, M13-9, **M12-1** |
| M13-6 | #328 | operations: console write API | yes | M13-2, M13-4, M13-5, **M12-8** |
| M13-7 | #329 | operations: serve the page (static routes, security headers), its process and the operator identity command | yes | M13-3, M13-6, M13-9, M04-12 |
| M13-8 | #330 | infra: Compose service and source-credential volume | yes | M13-7, M13-12, M08-10 |
| M13-9 | #338 | console: the static web page and the API contract's examples | yes | M13-1 |
| M13-10 | #359 | infra: a CI shard of its own for the console page tests | - | M01-10, M13-9 |
| M13-11 | #389 | infra: split the connector shard | - | M13-10 |
| M13-12 | #444 | console: page fixes from the reviews, the credential hint, longer waits for writes (split out of M13-7 on 2026-12-23) | yes | M13-9 |
| M13-13 | #463 | infra: the console end to end in the running development stack, the milestone's evidence (added 2026-12-23) | yes | M13-8, M13-14 |
| M13-14 | #465 | infra: rebalance the test shards after the console's process tests (added 2026-12-23) | - | M13-8, M13-11 |

M12-1 (PR #189) and M12-8 were not merged when this was written. M13-2 to M13-4 and M13-9 do not wait for them. M13-9 was split out of M13-7 on 2026-12-22, when the owner approved the mock-up of the page, and has its own lane, `console`. M13-2 to M13-4 share the lane `core`, so they run one after another.

## Evidence for the milestone

Added 2026-12-23 with the prepare of M13-8. The "done when" of the spec amendment, part by part. All synthetic; a real source system is the owner's integration gate, not part of it.

| Part | Evidence | Item |
|---|---|---|
| In the development stack an operator adds a source in the browser, enters its credential, approves, tests, switches on, sees its last sync, queues a sync and removes it | Chrome on the published port, against the unmodified `console` and `worker` of the running stack and a synthetic issue tracker; the runs are the worker's own | M13-13 |
| Afterwards its content is invisible | before the removal the synthetic issue is found in `brain` for a subject with the tracker's group and for no other; after it, for nobody | M13-13 |
| Its entered credentials are gone | the volume holds no file of the source | M13-8 over HTTP, M13-13 in the browser |
| Without a valid operator token a request gets no source data | every route with no, a wrong, a rotated and a locked-out token | M13-5 and M13-6 (tests), M13-8 (stack) |
| No entered credential in a response, log, database row or environment variable | a canary looked for in every answer the page got, all logs, `docker inspect` and a dump of the whole database | M13-6 and M13-7 (tests), M13-8 (logs, `inspect`), M13-13 (all of them after the full way) |

M13-13 needs three things that M13-8 does not have:

- **A source that answers:** a small synthetic Jira server, in a container that only the test's Compose override adds, and that is up before the first connection test, so that a refusal is one. The test drives the real connector, not a fake one registered for it. *Changed 2026-12-23 by the prepare of M13-13:* it was a Confluence server, but the registered Confluence connector has no source for space view grants, so its content is invisible to everybody until the owner settles that. The Jira connector gives a group as evidence.
- **The operator's permission for an internal host.** `BRAIN_FETCH_ALLOW` names a source by its id, so the test saves the draft, sets the entry in `console` and `worker` through the override, starts them again, and goes on in the same tab.
- **Chrome and the page's test driver** (`tests/console/`) in the job `compose-smoke`.

When M13-13 has merged, and with it every other item of the milestone, M13 is set to **Implemented** with this table as the evidence, and with what `docs/work/M13-13.md`, "After the merge", says is not verified.

## Defaults taken

The open questions of the plan are decided, with their reasons, in ADR 0004, "Defaults taken": the meaning of authorization, credential entry in the browser, the operator sign-in, what remove does, where the console may be reached, and the fonts. The owner can change any of them later.

# Part two: everything over MCP

Added 2026-12-24. The owner decided that The Brain has an MCP server and that everything one can do with The Brain can be done over MCP, reading and writing; whatever can be done on the command line is included. Spec: the amendment of 2026-12-24. Architecture: ADR 0005. This part is the design; the work files M13-15 to M13-33 bind the items. Written against main at 043dbbc and changed the same day after the three reviews of PR #638.

## What it is

- The reading MCP server (M10-7) stays as it is: `search`, `read` and `related` for callers.
- A second endpoint, for operators, at `/mcp` of the console's listener. It has the console's operations and those of the commands as tools.
- "Write" is what an operator does to The Brain. Nothing is written into a source system.

**How it goes.** "Add our wiki, space X, every hour." The client adds the source, switched off, and asks for its setting up. It answers: "Request 42 waits in the console." The person opens the console, sees under Requests what will be done and to which address, types the token of the wiki into the field there, and confirms. The platform approves, tests and switches on. The client reads the result and tells it.

## The three kinds of action

| Kind | Over MCP | Which |
|---|---|---|
| R, reading | at once | everything that changes nothing |
| D, direct | at once | adding a source (switched off); changing one that no person has confirmed yet; changing schedules; testing one whose settings a person has confirmed, on or off; syncing; switching off; taking an approval away; reindexing one source; making the bucket; counting what a purge or a bucket check would do |
| P, with a person | a request, confirmed in the console | the thirteen below |

| The thirteen | Why |
|---|---|
| enter a credential | it must not pass through the model |
| approve credentials | sends them to the address in the settings: with a changed address, to somebody else's machine |
| test a source that no person has confirmed yet | makes the platform connect to an address nobody has seen; an address can also carry text out of the model's memory |
| switch a source on | its content becomes findable, and somebody may have switched it off on purpose |
| change the settings of a source that a person has confirmed | the credential and the reading go to the new address; some settings say who may see the content |
| remove a source | its credentials are deleted and its name is gone for good |
| retire a collection | it hides at once, and after the retention window the scheduled purge deletes the stored copies for good |
| reinstate a retired collection | its content is visible again |
| rebuild the whole index | every text is embedded again; new content is not findable until it ends |
| purge | deletes stored copies for good |
| repair the bucket's records | the next purge can delete, for good, what it takes in |
| add, enable or disable an operator identity | it decides who may do all of this, and can lock the person out |
| remove earlier revisions of an item | deletes stored copies for good |

Note 2026-12-28: M12-111 adds a thirteenth, "remove earlier revisions of an item" (deletes stored copies for good); its pull request puts the line here and the command below. *Done 2027-01-01 (M12-111):* both are in; the count that goes with it is direct.

**That a person clicks for these is the Architect's default, not the owner's decision** (ADR 0005). The owner can take any of them out.

**Retiring, looked at on its own** (reviews of PR #638): the notice of the window is not enough. It can be one day; nobody has to notice within it that a client retired something; and what the source no longer has cannot be read again. To let the purge wait for a person in place of the retiring would need a mark that the purge obeys, a second list to confirm, and a change of the code that deletes. One click for a rare action is less. Who wants to hide something at once switches the source off, which needs no click and deletes nothing.

A person who works in the console does all of this at once, as today.

## Settings that a person has confirmed

**In one sentence, for the operator:** what nobody has confirmed yet, the client may change; what a person has confirmed, only a person changes.

The other rule that was weighed, that a new address drops the stored credential and the approval, does not hold: a public web source has neither, each connector has its own settings that decide what is read and who may see it, and the settings that a person had confirmed would be overwritten.

A column `unconfirmed` of `sources` (M13-16) is true for a source that was added over MCP, until a person has written, confirmed or used its settings: an edit, a credential, an approval, a test or switching on, in the console or with a command, or the confirmation of a request on it. No step of a request takes it away. It is never set again. Every other source has it false, all of today's included.

- Over MCP the settings of a source are changed directly only while it is `unconfirmed`. After that every change of them is a request. So **the settings of a source that is not `unconfirmed` are always settings that a person wrote or confirmed**, whether it is on, off or without an approval. Switching off, changing the address and asking for an approval does not get around that.
- Whether it is so is decided in the operation, under the row lock.
- **The mark goes in one statement,** under the row lock and with the digest that the person sent, and that commits before anything is done with the settings. The connection test holds no lock while it runs, so for it the commit comes before the connector is built. Otherwise the mark could go from settings that the client wrote in between.
- **The console's own buttons:** the client can change a draft while a person looks at it. So `enable` and `test` take `expected_digest`, as `credentials` and `approve` do. That is a gap on main today, between two operators, and M13-26 closes it before M13-28. And for a source that is `unconfirmed` the page first shows its settings, with the address, and asks; in the form before the first request that writes, whatever the person has changed there (added 2026-12-24, `docs/work/M13-28.md` decision 5). `onboard enable` and `onboard dry-run` refuse such a source without `--digest`, which `onboard show` gives. M13-17 brings this together with the first tool that writes.

## What hostile text can still do

A client that obeys a text it has read can do everything of the kinds R and D with the endpoint's token, within the limits:

- tell its other tools what it read here: names, settings and addresses of sources, names of collections, counts. No tool here gives content of a source, but for the names of its collections;
- add drafts, whose names are then taken for good, and change them until a person has touched them; switch sources off, take approvals away and change schedules. A person puts that back in the console, and nothing of it deletes anything. *Corrected 2026-12-24 (Security review of PR #660):* the limits by the hour were not enough for that, since drafts that were each allowed could make the console's list and pages answer 503 for good. What makes it true: at most 20 sources that nobody has confirmed, each with at most 64 KiB of settings, both held in the database (M13-17), and answers that read no settings of other or of removed sources than they show (M13-28);
- queue syncs, tests and reindexing that nobody needs (*added 2026-12-25:* a second reindexing of a source is `busy` until the job of the first has ended, M13-21);
- ask for things and hope that a person confirms without reading.

It cannot send a credential anywhere, make anything visible, read from a new address, delete, or confirm.

**Limits,** constants of the code, for the endpoint as a whole: 120 calls a minute, 4 at once, 10 writes a minute, 30 added sources an hour, 20 sources that no person has confirmed and 64 KiB of settings for each (both in the database, M13-17; an `edit` that is asked for has the same 64 KiB, M13-25), 30 requests an hour, 20 that wait for a person and one of them for each source, one unfinished request without a person for each action and source, a body of 320 KiB. Over them a tool error with the time to wait or the number of the other request. `disable_source` is held back by none of them, "4 at once" included; it has one of its own, one call at a time for each source, so that a loop does not take the console's whole pool.

## Every command, action and tool

`P`, `D` and `R` as above. "Item" is the one that brings the tool; for the index, the purge and the bucket M13-21 and M13-22 carry the action out, and M13-33 brings the tool. Options become arguments of the same meaning.

### The console

| Action (route) | Tool | Kind | Item |
|---|---|---|---|
| list of sources (`GET /api/sources`) | `list_sources` | R | M13-15 |
| one source with its runs (`GET /api/sources/{id}`) | `get_source` | R | M13-15 |
| add (`POST /api/sources`) | `add_source` | D | M13-17 |
| change (`PUT /api/sources/{id}`) | `edit_source` | D while `unconfirmed`, or for schedules alone; else P | M13-17, M13-25 |
| enter a credential (`PUT .../credentials/{field}`) | `set_up_source`, step `credentials` | P; typed in the console | M13-39, M13-30 |
| approve (`POST .../approve`) | `set_up_source`, step `approve` | P | M13-39 |
| test (`POST .../test`) | `test_source`; for an `unconfirmed` one it waits for a person, as does `set_up_source`, step `test` | D; P | M13-29; M13-18, M13-39 |
| check settings without storing them (`POST /api/sources/check`, new) | `check_source` | R | M13-28, M13-17 |
| take an approval away (`POST .../unapprove`, new) | `unapprove_source` | D | M13-17 |
| switch on (`POST .../enable`) | `set_up_source`, step `enable` | P | M13-39 |
| switch off (`POST .../disable`) | `disable_source` | D | M13-17 |
| sync now (`POST .../sync`) | `sync_source` | D | M13-17 |
| remove (`DELETE /api/sources/{id}`) | `remove_source` | P | M13-25 |
| the numbers for monitoring (`GET /metrics`) | `get_metrics` | R | M13-15 |
| the list of requests, one of them, take one's own back | `list_requests`, `get_request`, `withdraw_request` | R, R, D | M13-29 |
| confirm or reject a request | none | **exception 1** | M13-18, M13-30 |

One `set_up_source` holds all the steps that a new source needs, in the order credentials, approve, test, enable, so that a person confirms once for each source.

### The commands

| Command | Tool | Kind | Item |
|---|---|---|---|
| `brain.worker.onboard check FILE` | `check_source` | R | M13-17 |
| `... add FILE` | `add_source` | D | M13-17 |
| `... update NAME FILE` | `edit_source` | D or P, as above | M13-17, M13-25 |
| `... show NAME` | `get_source` (the names that an approval holds: M13-45) | R | M13-15, M13-45 |
| `... bind NAME --digest --secret --source-state` | `set_up_source`, step `approve` | P | M13-39 |
| `... unbind NAME` | `unapprove_source` | D | M13-17 |
| `... dry-run NAME --sample --timeout` | `test_source`; `set_up_source`, step `test`; with both options | D; P | M13-29; M13-39 |
| `... enable NAME` | `set_up_source`, step `enable` | P | M13-39 |
| `... disable NAME` | `disable_source` | D | M13-35 |
| `brain.operations.gaps [SOURCE] --only-gaps --timeout-seconds` | `list_gaps` | R | M13-20 |
| `brain.operations.retire list SOURCE --after --limit` | `list_collections` | R | M13-20 |
| `... show SOURCE COLLECTION` | `get_collection` | R | M13-20 |
| `... retire SOURCE COLLECTION` | `retire_collection` | P | M13-25 |
| `... reinstate SOURCE COLLECTION` | `reinstate_collection` | P | M13-25 |
| `brain.operations.operator_identity show NAME` | `get_operator` | R | M13-20 |
| `... add NAME`, `enable NAME`, `disable NAME` | `change_operator` | P; one case is **exception 2** | M13-25 |
| `brain.operations.service_identity list` | `list_service_identities` | R | M12-85 |
| `... show NAME` | `get_service_identity`; not the principals themselves, see "Limits of tools" | R | M12-85 |
| `... add NAME`, `enable NAME --expected` | `change_service_identity` | P | M12-85 |
| `... disable NAME` | `disable_service_identity` | D | M12-85 |
| `... set-sources NAME --source` | `set_identity_sources` | D when it only takes away; else P | M12-85 |
| `... set-principals NAME --principal` | `set_identity_principals` | D when it only takes away; else P | M12-85 |
| `brain.operations.decisions save` | none | **exception 6** | - |
| `... compare FILE` | none | **exception 6** | - |
| `... sources-off` | none | **exception 6** | - |
| `brain.operations.database_roles check --prefix` | `check_database_roles` | R | M13-20 |
| `... apply --prefix` | none | **exception 3** | - |
| `brain.worker.reindex --source` | `reindex_source` | D | M13-21, M13-33 |
| `brain.worker.rebuild_index check` | `check_index` | D | M13-21, M13-33 |
| `... rebuild --lock-wait-seconds --grace-seconds` | `rebuild_index` | P | M13-21, M13-33 |
| `brain.operations.purge --dry-run` | `count_purge` | D | M13-22, M13-33 |
| `brain.operations.purge` | `purge` | P | M13-22, M13-33 |
| `brain.operations.revisions count --source --item` | `count_revisions` | D | M12-111 |
| `brain.operations.revisions remove --revision --all-earlier --expected` | `remove_revisions` | P | M12-111 |
| `brain.core.content_check --dry-run` | `check_content_store` | D | M13-22, M13-33 |
| `brain.core.content_check --allow-missing --allow-unknown` | `repair_content_store` | P | M13-22, M13-33 |
| `brain.core.s3_content_store ensure-bucket` | `ensure_bucket` | D | M13-22, M13-33 |
| `brain.core.migrate upgrade --dir` | none | **exception 3** | - |
| `brain.evaluation TASKS CONFIG OUT_DIR` | none | **exception 4** | - |
| `brain.evaluation.embedding_main SET_DIR OUT_DIR` | none | **exception 4** | - |
| `brain.api`, `brain.mcp`, `brain.worker`, `brain.worker.console`, `brain.operations`, `brain.extraction.office_service`, the request runner | none | **exception 5** | - |

### Work without a command

Added 2026-12-24 (first reviews of PR #660): what an operator does today with other means than a command of the platform. The test cannot find it, so the list is kept by hand.

| Work | Tool | Kind | Item |
|---|---|---|---|
| the list of extraction stalls (SQL in `docs/developer-commands.md`) | `list_stalls` | R | M13-20 |
| backup and restore of the database, the bucket and the directory of credentials | none | **exception 6** | - |
| the hash of one revision's extraction result, to look at its object in the bucket by hand (SQL there) | none: the work is in the bucket itself; `check_content_store` and `repair_content_store` do what the platform can do about it | - | M13-22, M13-33 |
| login users of the database, their passwords, and who is connected (SQL there) | none | part of **exception 3** | - |
| deleting the rows of `extraction_parts` of one record, so that the next `extract` job makes the set again ("Parts of large extraction results") | none | **by hand**, a | - |
| deleting an unused search index while the disk of OpenSearch is full ("An unused index on a full disk") | none; `rebuild_index` and `purge` delete it in every other case | **by hand**, b | - |
| putting a damaged or missing stored object back from a backup, or deleting a damaged one so that it is fetched again ("Link parsing set aside", "Extraction stalls") | none; `check_content_store` and `repair_content_store` do the rest | **by hand**, c | - |

**By hand** (added 2026-12-31, from the M13 verification, issue #917). No command does these three either: each is a repair of a store after a fault, and none is part of running the platform. If one is needed more than once, it gets a command, and with it a tool.

| | Why no tool | The other way |
|---|---|---|
| a | the rows are derived, and a job makes a set that is missing without being asked. That a set is wrong and not the result or its object in the bucket is found by looking at the rows, so whoever deletes them has the database open | the `DELETE` in the guide, as the owner of the tables |
| b | it is right only when no rebuild, purge or late switch can still come, which the guide has a person find out in three places; an index deleted at the wrong time is the live one. The console and its MCP server have no way to OpenSearch and get none for this | free space on the disk and run `rebuild_index` or `purge` again; else the request in the guide, as the user with the role `brain_index` |
| c | a backup is outside the platform (**exception 6**), and an object that is deleted without one is gone when the source has it no longer. The console has no right on the bucket. `check_content_store` tells what is missing; that bytes are damaged only their reader finds, in a stall or a log record | the bucket's own tools with the key that the guide gives, then `repair_content_store` and the next reconcile |

### No action

A closed list of what the test finds and an operator does not do: the page and its files (`GET /`, `GET /static/{name}`), `/healthz` of the operator app, `/healthz` and `/readyz` of the read API, `POST /mcp` itself, `brain.extraction.docling_child`, which the service for Office files (M07-16) starts and never a person, and the option `--json` of every command, since every answer here is JSON. `scripts/` is for building the product, not for running it.

### Reading content

| Route of the read API | Tool of the reading server |
|---|---|
| `GET /search`, `GET /read/{id}`, `GET /related/{id}` | `search`, `read`, `related` (M10-7) |

It refuses every call until M10-19 has merged (note of 2026-12-28: callers sign in with a token from a file, `docs/work/M10-19.md`). Nothing of this part waits for that, and nothing of this part changes it.

### The exceptions

| | Not over MCP | Why | The other way |
|---|---|---|---|
| 1 | the click that confirms, and the text of a credential | they are what protects against a client that obeys hostile text | the console, Requests: one page, one click for a source. A credential can also be a file that the deployment mounts; the client then gives its name |
| 2 | disabling the identity with which one confirms | nobody could undo it without a shell. Looked at when it is asked and when it is confirmed | `operator_identity disable operator` on the command line, or taking the token file away |
| 3 | `migrate upgrade`, `database_roles apply` | they need the password of the owner of all tables. A server that held it would make every limit between the processes worthless. A running server also has only the migrations that are applied already | both run by themselves with each installation and update (`migrate` in Compose, the job `migrate` in Kubernetes). `check_database_roles` tells over MCP when something differs |
| 4 | the evaluation of an embedding model, or of search with the benchmark tasks | it reads a directory with a test set and writes a report beside it, on the machine of whoever compares, with the settings of a model that the platform does not use yet, or with a caller's token from a file | the command, on that machine |
| 5 | starting and stopping the processes | the endpoint is in one of them | Compose or Kubernetes |
| 6 | backup and restore | they are made with the tools of the database, the bucket and the volumes. The three commands of `brain.operations.decisions` (M12-84) are part of it: what `save` prints, beside a platform that works, is as sensitive as a backup, and `compare` and `sources-off` run while the platform stands still, the console with its MCP endpoint too. A process that could make one would have to read everything there is, passwords' files included; one that could restore would overwrite the very records that say what a person has confirmed, and has to run while the platform stands still | the deployment's own tools and those three commands; what belongs together is in `docs/developer-commands.md` |

Settings (`BRAIN_*`) and the platform's own secrets are the deployment's, not commands. No tool changes them.

**Limits of tools,** each with its other way:

- `retire_collection` and `reinstate_collection` need a source whose settings can be read, since a request about a source carries their digest. For one whose settings cannot, the command does it (`python -m brain.operations.retire`; `docs/work/M12-5.md`).
- **The principals of a reading identity are not given:** `get_service_identity` says how many there are, `service_identity show` which. They can be addresses of people, and a client passes what it reads on to a model (`docs/work/M12-85.md`, amendment of 2026-12-29). The person who confirms a change sees them in the console; else the command.
- **A reading identity's set in one call** of `set_identity_sources` and `set_identity_principals` may be as large as the step that holds it, 256 KiB of JSON with the name and the digest, whether it is made at once or waits (M13-42): about 6,000 principals of 40 characters, about 24,000 of the shortest, more with shorter ids. A larger one is `too_large` with the field; the command takes any number (`python -m brain.operations.service_identity`). One exception: a call whose body is over 320 KiB is 413 `too_large` with no field, since no tool is known yet; names written with JSON escapes can meet that while their step would fit. A client writes them plainly.
- **Settings over 64 KiB:** `add_source` and `edit_source` refuse them (M13-17, decision 6; M13-25, decision 2). The console takes up to 256 KiB for a request.
- **An edit with over 200 changes** cannot be confirmed, since the page would not show all of it (M13-25, decision 3). The person makes it in the form of the source.
- **The purge and the bucket need the runner,** which is off until an owner switches it on, as the endpoint itself is: `count_purge`, `purge`, `check_content_store`, `repair_content_store` and `ensure_bucket` do nothing before the overlay gives `request-runner` one replica, and such a request is shown as `expired` after 24 hours. It is off so that no update starts a process that deletes for somebody who has suspended the purge because of a legal hold (M13-22, decision 4). Without it the schedule and the commands do this work.
- **A purge needs a count** of the last 24 hours (`count_purge`; M13-33, decision 3). The schedule and the command need none.

**The test that keeps this true** (M13-15): it finds every module under `src/brain` that can be run, every subcommand and option of it, every route of the operator app and of the read API, and every action behind the console's catch-all routes, and looks each up in the table of the code (`operator_tools_policy.py`): a tool, one of the exceptions 1 to 6, or "no action". Something that is in neither the table nor served, or in the table and not served, is red. Until M13-24 a line may say `planned` with its item; M13-24 takes that word out of the code.

## Which process does what, with which rights

| Work | Process | Database role | New rights |
|---|---|---|---|
| all of kind R but the index, purge and bucket counts; all work on sources, collections and identities | console | `brain_console` | `operator_requests`: read, add, and the columns of its state. `collections`: read, change `retired_at`. The coverage and extraction columns that the gap report reads. `service_identities`: name, description and `enabled` when adding, `enabled` alone when changing; the principals and sources of identities: read, add and delete (*since M12-85*). Nothing for `check_database_roles` (tried on 2026-12-24: as a member of `brain_console` it finds the same differences as the owner) |
| the connection test | console, as today | `brain_console` | none |
| reindex, check and rebuild of the index | worker, in a loop of its own beside the engine and not as a job (`docs/work/M13-21.md`, decision 2) | `brain_worker` | `operator_requests`: read, and the columns of its state, without those of a confirmation. `service_identities`: read `name` and `enabled` |
| purge and bucket check, their counts, making the bucket | the request runner: one new process, with the role, the secrets and the volumes that the scheduled purge has | `brain_purge` | the same as the worker's |

- The console gets no right on the search index or the store, no password for either, no new volume, and no right to delete.
- A purge on request deletes what the scheduled one would delete: the same command's functions, the same retention window, the same lock. Without a window it is refused, as on the command line.
- Worker and runner cannot confirm a request, and none of the three processes can change what a request says. Before they start they work out again from the steps and the channel whether a person was needed.
- **What a process that was taken over could do in addition.** The worker or the runner: mark requests as done that were not, or those of the other as begun; withdraw what waits; write the result of another process's request, a count that a person reads before a purge among them (*added 2026-12-25*); the rights on columns do not tell rows apart. They cannot bring a rejected or finished one back (the trigger of M13-16). The console: have the runner purge, and repair with the `--allow` options, as if a person had confirmed; and switch on a disabled identity. That can be the identity of a caller, one with principals too.
- The reading server and the read API get nothing.

## Requests

- A row of `operator_requests` (M13-16): the steps, at most four, with their arguments; the source and the digest of its settings; who asked and over what; until when; the state; who confirmed; the result. The steps never change.
- **States:** `waiting` (for a person, 24 hours), `queued` (24 hours), `running`, `done`, `failed` (with a fixed code), `rejected`, `withdrawn`. Shown as `expired` when the time is over, and as `lost` when the process that ran it has gone; neither counts for a limit any more.
- **Routes** beside `/api/sources`, on the same listener with the same check: `GET /api/requests`, `GET /api/requests/{number}`, `POST /api/requests/{number}/confirm`, `/reject` and `/withdraw`. `confirm`, `reject` and the route that stores a credential are for the door `console` alone. The rest of the contract is in the work file of M13-18, for M13-29 too.
- **Nothing is stored that the console would refuse:** the settings of an `edit` pass the console's whole check, secret-like keys and credentials in an address included, before the request is made. A refusal stores nothing. A secret that somebody pasted where no check finds it stays in the row, as it would in the source's settings: it is changed at its source.
- **What is confirmed is what was shown.** The page reads the request and the source in one snapshot and offers the confirmation only when the digest of the source's settings is that of the request. `confirm` carries the digest that the page showed. It has to equal the request's and, under the row lock, the source's of that moment; else `changed`. For an `edit` the lines that change are shown against the settings of that digest.
- **The settings are compared again at every step,** under the row lock, before it does anything: `approve`, `test` and `enable`, also in a request that needs nobody.
- **The connection test runs on the row that was compared:** it is given the row, and does not load it again as `dry_run` does today. A `test_source` compares also that the source is not `unconfirmed` when it starts.
- The steps run in order by the console's own operations; the first that is refused ends the request, and the result says which steps were done.
- **What switching off stops** (added 2026-12-25). A request is done in the name of the one who confirmed it, or of the one who asked when nobody had to. When that identity is disabled, what is queued or under way in its name ends, within about two minutes. When only the client that asked is switched off, a confirmed request goes on, and one that waits cannot be confirmed. Switching off a source, a collection or an identity, or taking an approval away, ends every confirmed request that would undo it. The console and both guides say how to stop a confirmed request (`docs/work/M13-38.md`).
- Everything that takes long is a request too, also without a person: `test_source`, `reindex_source` and the counts answer with a number, and `get_request` gives the result. So no client waits minutes for one answer.

**What the page shows** (M13-18, M13-19, M13-30; for each action by name in `docs/work/M13-19.md` decision 6):

- the settings as the server holds them, for a change the lines that change, and what cannot be undone;
- every place that the platform will read from, by the connector's own settings and not only what looks like an address (the `include` rules of a web source, a share, a directory): each as the guarded fetcher parses it, the host in its ASCII form and the port, beside the text as written;
- the settings that decide who may see the content, marked as such, and that the pages of a web source are public;
- which credentials are used: the fields to type now; one that was stored earlier, since when, and whether the settings, the address above all, have changed since it was entered or approved; a file of the deployment by its name, with the sources that use it and whether it would go to a new address;
- the two `--allow` options of the bucket repair in words;
- text that a client or a source supplied as text, marked, with control and direction characters made visible.

A list that refreshes never puts another request under the pointer, and a confirmation is for the number that was opened.

## Records

Each tool call leaves one record: the tool, the outcome, `channel: mcp`, the source id and the request's number. The records of the console's writes get `channel` too (`console` or `mcp`), and `request` when there is one. As before none holds a name, a setting, an argument or a digest.

## Deployment

- **The same token in both files:** the endpoint refuses, but the client then holds the console's token, which goes on working at `/api`. The documentation says to replace both, not only the new one.
- **Off until it is wanted:** without the file `operator_mcp_token` the endpoint refuses everything; without the enabled identity `operator-mcp` it refuses every call of a tool. *Corrected 2026-12-24 with the work file of M13-23:* with the token and without the identity, `initialize`, `ping` and `tools/list` answer, with constants of the code.
- M13-15 brings the token's key into the console's volume in the manifests, optional, so that the pod starts without it. M13-23, right after it: the token's secret in Compose, the identity in `BRAIN_OPERATOR_IDENTITIES` and what makes it, as `operator` is made: a one-shot in Compose, a person's command in the operator pod in Kubernetes (*corrected 2026-12-24:* a job there would make it unasked). A proxy in front must not log bodies.
- M13-22 brings its own process: 0 replicas in the base and 1 in the overlay of who wants it, the purge's network rules, no way in. It is stopped beside a restore, as the schedules are, and it starts without a bucket.
- Connections: a tool call holds one of the console's pool at a time. The runner opens up to three, and the worker up to four besides its engine's (*corrected 2026-12-25*, `docs/work/M13-21.md` and `M13-22.md`).
- Memory: the MCP library comes into the console's process; M13-15 measures it against the 384 MiB; what the answers add is in the next part.

### What an answer can cost

Added 2026-12-24, after two reviews had each found a list without a bound. **Every list and text in an answer that a client can fill has a bound in number and in bytes, and an item that adds one adds a line here.**

| In the answer | Number | Bytes | Where |
|---|---|---|---|
| settings of a draft | 20 drafts | 64 KiB each, as the database writes them | M13-17, decision 6 |
| the answer of `disable_source` | 1 | id, name of 2,048, state; no settings | M13-17, amendment 8 |
| settings of an ask, before anything goes through them | 1 | 128 KiB as compact JSON | M13-17, amendment 8 |
| settings that a person wrote | not the client's | a request of 256 KiB each in the console, a file of 64 KiB for the command | M13-6 |
| the list of sources | the sources; a client adds 20 | name 2,048, two schedules of 256 characters; no settings | M13-28, decision 6 |
| `references`, and the names of `check` | in the settings | together less than the settings, and about 30 bytes for each | M13-5 |
| `approved_names` of one source | 64 | name 128 | M13-45 |
| `review.addresses` | 500 | `written` 2,048 characters, all together less than the settings; host 253; `where` a fixed form; `path`, in the one entry of a file share or a folder: `root`, or `share` and `share_path`, at most 4,096 bytes each | M13-28, decision 3 |
| `review.access` | 3 | fixed codes | M13-28, decision 3 |
| `review.credentials` | 64, with 5 users each and 5 addresses each | name 128, a user's name 200 characters, host 253 | M13-28, decision 3 |
| settings of others, read and not given | 10 | 64 KiB each, one after the other | M13-28, decision 3 |
| `runs` | 50 | fixed fields; `error_class` is a class name | M13-5 |
| `warnings` | the schedules' | fixed texts | M13-6 |
| requests in a list | 100 | a short row each, a name of 2,048 | M13-29, decision 7 |
| `credentials` of a request | 64 | fixed fields | M13-18, the contract |
| `steps` of a request | 4 | 256 KiB | M13-16, decision 6 |
| `result` | one for each step | 64 KiB | M13-16, decision 6 |
| `proposed.changes` | 200, `where` 512 characters | `before` and `after` together less than the two settings | M13-18, the contract; built by M13-25 |
| `proposed` of a reading identity: what it holds, adds and takes away | 1 | what a request adds is within its 256 KiB; what is held is what the command gave, with no bound. About 1 MB with 256 KiB held and 256 KiB added and taken away | M13-42 |
| `proposed` of a collection, an identity or a last count | 1 | a collection as `get_collection`; a report within the 64 KiB of `result` | M13-25 and M13-33, decision 3 |
| `report` of the index, the purge or the bucket | numbers; the steps that stopped 50 | within the 64 KiB of `result` | M13-21, decision 3; M13-22, decision 2 |
| a call's body | 1 | 320 KiB, the ask in it 256 KiB | M13-15, M13-18 |
| collections in a page of `list_gaps` | 500 | 256 KiB for the page, or one row; 50 reasons for each state of a collection | M13-20, decision 5 |
| collections in a page of `list_collections` | 1,000 | 256 KiB for the page, or one row | M13-20, decision 5 |
| stalls in a page of `list_stalls` | 500 | 256 KiB for the page, or one row | M13-20, decision 5 |
| `differences` of the role check | what fits; `total` has the number | 256 KiB | M13-20, decision 5 |
| one collection (`get_collection`) | 1 | name 4,096 and external id 2,048 bytes, each up to six times that when written with escapes: under 40 KiB | M13-20 |
| one operator identity (`get_operator`) | 1 | fixed fields | M13-20 |

`limit` does not bound what one source costs `list_gaps`: a source is counted whole for each page. In the review of PR #679 a source with 20,000 collections took 1.3 s and 30 MiB of Python's memory with `limit` 1, one with 1,000 took 0.1 s and 1.4 MiB (load 12 to 15).

Measured on 2026-12-24 with answers of the largest size built in memory, encoded, and put into the MCP library's result (peak of what Python allocated; without the reading, which holds the text of the settings once more):

| Answer | JSON | Over MCP | Peak |
|---|---|---|---|
| a draft, all bounds used up | 1.1 MB | 1.3 MB | 6 MiB |
| a person's source with 256 KiB | 1.1 MB | 1.3 MB | 9 MiB |
| a request to edit 256 KiB with 200 changes | 2.6 MB | 2.9 MB | 24 MiB |
| 100 requests | 0.5 MB | 0.9 MB | 3 MiB |
| without the bound of 64 names | 64 MB | 125 MB | 397 MiB |
| without the bound of 200 changes | 52 MB | 54 MB | 235 MiB |

**The sum:** four calls at once (M13-15) and two `disable_source` beside them (M13-17), the largest answer each: 4 times 24 and 2 times 9, about 115 MiB. With 384 MiB for the process, 270 are left for the process itself, the page's own requests and one connection test. These are figures of a model, not of the process: M13-17, M13-29 and M13-25 each measure the process with their largest answers at once, and **over 300 MiB the Developer stops for the Architect.** A test that reads a large item (up to 50 MiB, one test at a time, M13-29) is measured there beside them.

**M13-25 repeats this measurement** (its criterion 12) on the real console process, against the 384 MiB, with the largest answers that exist by then. It also brings the sentence of the page for `changes_more` over 0; until then such a request counts as not understood (M13-19, decision 7; M13-30, decision 1).

**Measured on the real console process** (M13-25, 2026-12-29; its peak resident memory, `VmHWM`; a connector that stands in for a source; one run on a shared machine):

| Case | Peak |
|---|---|
| idle, after the largest answers were given once | 191 MiB |
| 8 times: `get_source` of 251 KB of settings twice and `get_request` of an `edit` with 199 changes (704 KB over MCP) twice, at once, with that request read on the page, beside 12 connection tests that each read an item of 50 MiB | 194 MiB |
| 16 such `get_request` answers that no client reads, and the page beside them | 194 MiB |

Under the 300 MiB, with the answers as they are today. Not measured: a real source system, whose connector can use more.

**Answers that nobody reads** (added 2026-12-25, from the reviews of PR #671). The edge of `/mcp` holds 16 requests at once, from the token check to the end of their answers, while only four calls and two `disable_source` run. So the table's one body for a call is up to 16 at once, 5 MiB together, and besides the calls that run up to 16 finished answers can wait for a client that does not read them: 16 times 2.9 MB, about 45 MB. With the 115 MiB above that is about 165 of the 270 MiB. M13-17, M13-29 and M13-25 measure this case too.

**No time limit for the sending of an answer** (decided 2026-12-25, `docs/work/M13-25.md`, decision 8). A client that has the token and does not read holds its places, which blocks `/mcp` and not the console (`docs/work/M13-23.md`, amendment). A real MCP client, a cluster and a proxy in front have not been tried.

**Rights and texts** (M13-20, PR #679): an item with a new right puts it into `src/brain/operations/database_grants_tables_policy.py`, column by column, and one with a new file of tool texts puts that into `TEXTS` of `tests/operations/test_operations_sql.py`. The work files of M13-21, M13-22, M13-25 and M13-33 authorise what they need. What a tool runs in the database goes through `OperatorReads`. A lost statement of another tool never holds back `disable_source` (M13-17).

**For every item of M13 that brings tests** (added 2026-12-25; M13-28, M13-17, M13-29, M13-38 and M13-18 come first): the shard `oper` will have less than a minute left once M13-20 and M07-13 have merged. Such an item moves a whole test file to a shard that names its files.

**A restored queue** (from the Security review of PR #688; decided 2026-12-25): a backup can hold a request that a person confirmed and that was not carried out yet. Within its 24 hours it would run when its performer starts, against a database and a bucket that are no longer those the person looked at, and `purge`, `repair_content_store` and `remove` cannot be taken back. **So whoever restores takes every queued request out of the queue before any process starts,** with one function for all performers. `docs/work/M13-18.md`, amendment 3, point 8, has it; the first item that merges with something that carries out requests brings it, M13-21 or M13-29. No performer has a way of its own.

**Two answers for the work file of M13-25** (added 2026-12-25, from the reviews of PR #693):

- An `edit` that is asked for about a source that is `unconfirmed` is `invalid` over both channels: over MCP such an edit is made directly, and the console makes its own directly too.
- **`retire` and `reinstate` need a source whose settings can be read,** since a request about a source carries its digest. The command does both for a source whose settings cannot be read (`docs/work/M12-5.md`). That difference stays: over MCP it is a limit, the refusal says to use the command, and the parity table and "The exceptions" name it. Of the steps of M13-25 about a source only `remove` is asked for without a digest.

**For the tests of M13-21, M13-22 and M13-25:** rows of `operator_requests` that a test puts in by hand fit the checks of the table (`docs/work/M13-29.md`, amendment 3, point 6), and a stored request of an unknown shape ends as `failed` with `invalid` at the worker and the runner too, without stopping them.

**The search path of two trigger functions, for M13-24** (added 2026-12-25, from the Agent review of PR #693): the functions of migration 0029 have `SET search_path = pg_catalog`. PostgreSQL still looks types up in `pg_temp` first when the path does not name it. So whoever may change `steps`, which is the table's owner and by this plan no role ever, could get round the check that they do not change. The cure is `pg_catalog, pg_temp` for both, in a migration, with one test that has a type of its own in `pg_temp`. No other planned item has a migration, so M13-24 takes it in, as a small change of its own (`migrations/` is in its entry). **Since 2026-12-29 there are three:** migration 0033 (M12-85) brought `service_identity_rows_new_token` with the same path. The way round the check was tried and works; `docs/work/M13-24.md`, decision 9, has all three.

## Items

In the order in which they give the owner something.

| Key | Issue | What | Security-critical | Waits for |
|---|---|---|---|---|
| M13-27 | #650 | core: what an MCP edge needs apart from the SDK moves out of `brain.mcp`, without a change of behaviour | yes | M10-8 |
| M13-15 | #628 | operations: the endpoint, its token and identity, the reading tools, the table and its test | yes | M13-27, M10-8, M13-13 |
| M13-23 | #636 | infra: the endpoint in Compose and Kubernetes | yes | M13-15 |
| M13-20 | #633 | operations: `list_gaps`, `list_stalls`, `list_collections`, `get_collection`, `get_operator`, `check_database_roles` | yes | M13-15 |
| M13-16 | #629 | core: the table of requests and its states, and the mark `unconfirmed` | yes | M12-36 |
| M13-26 | #647 | operations: the console's own `enable` and `test` take `expected_digest` (merged) | yes | M12-62, M13-12 |
| M13-28 | #662 | operations: what a person is shown before settings that nobody has confirmed are used, the server's part: the mark goes, `review`, `--digest`, the route `check`; the console's answers read one source's settings alone | yes | M13-16, M13-26 |
| M13-31 | #704 | console: the page shows such settings, with the address, before it uses them (split out of M13-28) | yes | M13-28 |
| M13-32 | #705 | console: the contract of the requests as examples and a check, for M13-19 and M13-29 | - | M13-16 |
| M13-17 | #630 | operations: the six tools that write at once, what a client may change, the bounds of drafts, the limits, the records | yes | M13-28, M13-15, M13-20 |
| M13-34 | #739 | operations: large bodies take turns before they are parsed, so that the page goes on beside a client that floods | yes | M13-17 |
| M13-35 | #738 | worker: the command `onboard disable`, which switches a source off without the console | yes | M13-17 |
| M13-36 | #752 | infra: a port of its own for the operator MCP server, with a bound on its connections, so that a client that opens them without end does not stop the page | yes | M13-34 |
| M13-37 | #759 | mcp: a client that floods the readers' MCP server does not shut out the calls over 2 KiB of the others | yes | M13-34 |
| M13-29 | #663 | operations: requests are asked for, listed, withdrawn and carried out; `test_source` for a confirmed source. What needs a person is refused until M13-18 | yes | M13-17, M13-21, M13-32 |
| M13-40 | #780 | operations, with the page: an approval holds only for the state of the source that was shown, so that a credential entered for one address does not go to another; `confirm` uses the same value | yes | M13-30, M13-31 |
| M13-38 | #773 | operations: switching off a source, taking an approval away and disabling an operator end the requests that would undo it; what the reviews of M13-29 left open | yes | M13-29, M13-34, M13-35 |
| M13-41 | #794 | operations, with the page: an approval covers only the stored credential that was shown; when it was stored; a question before it goes to another address | yes | M13-40, M13-38 |
| M13-18 | #631 | operations: a person confirms or rejects; the test of a source that nobody has confirmed; a client's test gives way to a confirmed request. Its work file holds the contract | yes | M13-29, M13-41 |
| M13-39 | #774 | operations: `set_up_source` with its steps `credentials`, `approve` and `enable` | yes | M13-18 |
| M13-19 | #632 | console: the page lists the requests and shows what one asks for, built against the exact JSON in the work file of M13-18, as M13-9 was before its API. It sends no write | yes | M13-31, M13-32 |
| M13-30 | #668 | console: a person enters the credentials of a request and confirms or rejects it | yes | M13-19 |
| M13-25 | #642 | operations: what else a person confirms: `edit_source`, `remove_source`, `retire_collection`, `reinstate_collection`, `change_operator`, with what the page shows for them | yes | M13-39, M13-30, M13-20 |
| M13-21 | #634 | worker: the loop that carries out requests, for all three processes; reindex, index check and rebuild in the worker. Nobody can ask for them yet | yes | M13-16 |
| M13-22 | #635 | infra: the runner with its deployment: purge, bucket check, making the bucket. Nobody can ask for them yet | yes | M13-21 |
| M13-33 | #706 | operations: the tools for the index, the purge and the bucket, with what the page shows for them | yes | M13-21, M13-22, M13-25, M12-76 |
| M13-24 | #637 | infra: end to end, hostile text, leaks, no `planned` left; the bar of M13-17 measured again with all tools (a person's `disable` beside a client that calls without a pause; `docs/work/M13-36.md` decision 7) | yes | all of them |
| M13-42 | #916 | operations: a reading identity can be given as many sources and principals over MCP as fit a request, not 256 (added 2026-12-31 from the verification) | yes | M12-85, M13-24 |
| M13-43 | #918 | operations: `list_sources` says that a reconcile fails (added 2026-12-31 from the verification) | - | M13-24 |
| M13-44 | #921 | console: the page does not say that a source without a sync schedule starts by itself (added 2026-12-31) | - | M13-24 |
| M13-45 | #940 | operations: `get_source` says which secret names the approval holds, as `onboard show` does (added 2027-01-01 from the second verification) | - | M13-42, M13-43 |
| M13-46 | #944 | console: a request that no longer waits does not say that a first sync starts shortly (added 2027-01-01 from the review of M13-44) | - | M13-44 |

What the owner has after which item:

| After | Over MCP |
|---|---|
| M13-15, M13-23 | reading the sources, their runs and the numbers, in a deployment |
| M13-20 | reading gaps, stalls, collections, an operator identity, the role check |
| M13-26, M13-28, M13-31 | nothing new; the console and the commands are ready for a second writer |
| M13-17 | checking and adding a source, changing a draft, switching off, syncing, taking an approval away |
| M13-29 | testing the connection of a source that a person has confirmed |
| M13-40 | nothing new; an approval in the console is refused when the source has changed since it was shown |
| M13-38 | nothing new; switching off also ends what was asked for, and the guides say how to stop a request |
| M13-41 | nothing new; the console says when a credential was stored, and asks before it goes to another address |
| M13-18 and M13-30 | testing the connection of a source that a client added, once a person has confirmed it in the console |
| M13-39 | a whole new source, credential included, with one confirmation in the console |
| M13-25 | changing and removing a confirmed source, retiring collections, operator identities |
| M13-33 | the index, the purge and the bucket |
| M13-24 | everything, proved end to end |

M13-17 and M13-18 were split on 2026-12-24 after the first reviews of PR #660, each into two pull requests that can be read whole: M13-28 is the first part of M13-17 and M13-29 the first of M13-18. The page was split the same day with its work file: M13-19 shows and sends nothing but `GET`, M13-30 decides. **M13-18 was split again on 2026-12-26,** when M13-29 had merged with 4,800 changed lines and eleven amendments had been added to it since: M13-38 is what stops a request, before anybody can confirm one; M13-39 is setting up a source.

- **The order** (changed 2026-12-25, so that more can be built side by side). One after the other in the lane `operations`: M13-28, M13-17, M13-34, M13-29, M13-40, M13-38, M13-41, M13-18, M13-39, M13-25, M13-33 (M12-97 before M13-40; *changed 2026-12-26*); M12-84 shares this lane and can go between any two of them after M13-34, and M12-97 likewise after M12-84; M12-85 goes after both and after M13-25. Beside them:
  - lane `console`: M13-32 now, M13-31 after M13-28, M13-19 after both, M13-30;
  - lane `worker`: M13-21, and M13-35 before M13-18; lane `infra`: M13-22 after it, and after M12-83, which holds this lane first; then M13-36, after M13-34 and beside M13-29 and M13-18 (ready at the same time as M13-29, it merges first; `docs/work/M13-36.md`);
  - lane `mcp`: M13-37, soon after M13-34 and beside all of them.
  - M13-24 at the end.
- **What was moved for that:** the page's part of M13-28 is M13-31. M13-21 and M13-22 carry out what nobody can ask for yet, so they wait for no page and no tool; the tools stand together in M13-33. The contract's examples and check are M13-32, which M13-19 and M13-29 would both have written.
- M13-17 can be built after M13-28 and merges only after M13-31: a test of it in Chrome is red until then. Otherwise a client's draft could be switched on by a page that does not say whose settings they are.
- **M13-21 stays whole.** Its loop could be an item of its own, for which M13-29 and M13-22 would wait less. But M13-29 waits longer for M13-17 anyway, what M13-22 carries out is needed only by M13-33, near the end, and one more item is one more round of three reviews. The lane `core`, where the loop belongs, is taken; `worker` is free, so M13-21 is in it and has the files of the core authorised.
- **Not split out:** `source_secrets.py` and the time of a stored file, from the item that first needs it (M13-18, then M13-39; M13-41 since 2026-12-26). One move and one small function would cost a security review of their own and hold the lane `core`.
- Each item has one pull request; the merge gate lets no second one through.
- `migrations/` is held until a pull request has merged, so M13-16 and M12-75 are built one after the other, M12-75 first.
- The work file of M13-18 is written before M13-19 starts; it holds the contract. Until the routes are there, the page shows no Requests.
- M13-22 adds the runner's locks to the table of M12-63 in `docs/developer-commands.md`.

## Evidence for part two

| Part of the "done when" | Item |
|---|---|
| a real MCP client adds, asks for setting up and removal, and sees the sync and the gaps; a person confirms in Chrome | M13-24, in the running stack |
| a client that follows hostile text does no action that needs a person | M13-24: a scripted client that sends whatever the hostile text says, the confirming routes included, and that changes a draft at every moment of a confirmation |
| neither server takes the other's credential | M13-15, M13-24 |
| no source name or count reaches a caller | M13-24, with the leak suites of M10-6 and M10-8 beside it |
| the parity test names no open entry | M13-24 |
