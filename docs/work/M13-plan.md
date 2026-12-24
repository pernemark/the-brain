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

Added 2026-12-24. The owner decided that The Brain has an MCP server and that everything one can do with The Brain can be done over MCP, reading and writing; whatever can be done on the command line is included. Spec: the amendment of 2026-12-24. Architecture: ADR 0005. This part is the design; the work files M13-15 to M13-24 bind the items. Written against main at 043dbbc.

## What it is

- The reading MCP server (M10-7) stays as it is: `search`, `read` and `related` for callers.
- A second endpoint, for operators, at `/mcp` of the console's listener. It has the console's operations and those of the commands as tools.
- "Write" is what an operator does to The Brain. Nothing is written into a source system.

**How it goes.** "Add our wiki, space X, every hour." The client adds the source, switched off, and asks for its setting up. It answers: "Request 42 waits in the console." The person opens the console, sees under Requests what will be done and to which address, types the token of the wiki into the field there, and confirms. The platform approves, tests and switches on. The client reads the result and tells it.

## The three kinds of action

| Kind | Over MCP | Which |
|---|---|---|
| R, reading | at once | everything that changes nothing |
| D, direct | at once | adding a source (switched off), changing one that is off, changing schedules; syncing or testing one that is on; switching off, taking an approval away, retiring a collection; reindexing one source; counting what a purge or a bucket check would do |
| P, with a person | a request, confirmed in the console | the eleven below |

| The eleven | Why |
|---|---|
| enter a credential | it must not pass through the model |
| approve credentials | sends them to the address in the settings: with a changed address, to somebody else's machine |
| test a source that is not on | makes the platform connect to an address nobody has confirmed; an address can also carry text out of the model's memory |
| switch a source on | the same, and its content becomes findable |
| change the settings of a source that is on | the same; some settings say who may see the content |
| remove a source | its credentials are deleted and its name is gone for good |
| reinstate a retired collection | its content is visible again |
| rebuild the whole index | every text is embedded again; new content is not findable until it ends |
| purge | deletes stored copies for good |
| repair the bucket's records | the next purge can delete, for good, what it takes in |
| add, enable or disable an operator identity | it decides who may do all of this, and can lock the person out |

A person who works in the console does all of this at once, as today. For a request the console asks nobody a second time.

## What hostile text can still do

A client that obeys a text it has read can do everything of the kinds R and D with the endpoint's token, within the limits:

- tell its other tools what it read here: names, settings and addresses of sources, names of collections, counts. No tool here gives content of a source, but for the names of its collections;
- add drafts, whose names are then taken for good; change a draft; switch sources off and retire collections. A person puts that back;
- queue syncs and reindexing that nobody needs;
- ask for things and hope that a person confirms without reading. The page shows no text that the client wrote but the settings and names themselves, and marks those as such.

It cannot send a credential anywhere, make anything visible, read from a new address, delete, or confirm.

**Limits,** constants of the code, for the endpoint as a whole: 120 calls a minute, 4 at once, 10 writes a minute, 30 added sources an hour, 20 waiting requests, a body of 320 KiB. Over them a tool error `rate_limited <seconds>` or `too_many_requests`. Switching a source off is not counted.

## Every command, action and tool

`P`, `D` and `R` as above. "Item" is the one that brings the tool. Options become arguments of the same meaning; `--json` is not needed, since every answer is JSON.

### The console

| Action (route) | Tool | Kind | Item |
|---|---|---|---|
| list of sources (`GET /api/sources`) | `list_sources` | R | M13-15 |
| one source with its runs (`GET /api/sources/{id}`) | `get_source` | R | M13-15 |
| add (`POST /api/sources`) | `add_source` | D | M13-17 |
| change (`PUT /api/sources/{id}`) | `edit_source` | D for a source that is off, or for schedules alone; else P | M13-17, M13-18 |
| enter a credential (`PUT .../credentials/{field}`) | `set_up_source`, step `credentials` | P; typed in the console | M13-18, M13-19 |
| approve (`POST .../approve`) | `set_up_source`, step `approve` | P | M13-18 |
| test (`POST .../test`) | `test_source` for a source that is on; `set_up_source`, step `test` | D; P | M13-18 |
| switch on (`POST .../enable`) | `set_up_source`, step `enable` | P | M13-18 |
| switch off (`POST .../disable`) | `disable_source` | D | M13-17 |
| sync now (`POST .../sync`) | `sync_source` | D | M13-17 |
| remove (`DELETE /api/sources/{id}`) | `remove_source` | P | M13-18 |
| the numbers for monitoring (`GET /metrics`) | `get_metrics` | R | M13-15 |
| the list of requests, one of them, take one's own back | `list_requests`, `get_request`, `withdraw_request` | R, R, D | M13-18 |
| confirm or reject a request | none | **exception 1** | M13-18, M13-19 |

One `set_up_source` holds all the steps that a new source needs, in the order credentials, approve, test, enable, so that a person confirms once for each source.

### The commands

| Command | Tool | Kind | Item |
|---|---|---|---|
| `brain.worker.onboard check FILE` | `check_source` | R | M13-17 |
| `... add FILE` | `add_source` | D | M13-17 |
| `... update NAME FILE` | `edit_source` | D or P, as above | M13-17, M13-18 |
| `... show NAME` | `get_source` | R | M13-15 |
| `... bind NAME --digest --secret` | `set_up_source`, step `approve` | P | M13-18 |
| `... unbind NAME` | `unapprove_source` | D | M13-17 |
| `... dry-run NAME --sample --timeout` | `test_source`; `set_up_source`, step `test`; with both options | D; P | M13-18 |
| `... enable NAME` | `set_up_source`, step `enable` | P | M13-18 |
| `brain.operations.gaps [SOURCE] --only-gaps --timeout-seconds` | `list_gaps` | R | M13-20 |
| `brain.operations.retire list SOURCE --after --limit` | `list_collections` | R | M13-20 |
| `... show SOURCE COLLECTION` | `get_collection` | R | M13-20 |
| `... retire SOURCE COLLECTION` | `retire_collection` | D | M13-20 |
| `... reinstate SOURCE COLLECTION` | `reinstate_collection` | P | M13-20 |
| `brain.operations.operator_identity show NAME` | `get_operator` | R | M13-20 |
| `... add NAME`, `enable NAME`, `disable NAME` | `change_operator` | P; one case is **exception 2** | M13-20 |
| `brain.operations.database_roles check --prefix` | `check_database_roles` | R | M13-20 |
| `... apply --prefix` | none | **exception 3** | - |
| `brain.worker.reindex --source` | `reindex_source` | D | M13-21 |
| `brain.worker.rebuild_index check` | `check_index` | D | M13-21 |
| `... rebuild --lock-wait-seconds --grace-seconds` | `rebuild_index` | P | M13-21 |
| `brain.operations.purge --dry-run` | `count_purge` | D | M13-22 |
| `brain.operations.purge` | `purge` | P | M13-22 |
| `brain.core.content_check --dry-run` | `check_content_store` | D | M13-22 |
| `brain.core.content_check --allow-missing --allow-unknown` | `repair_content_store` | P | M13-22 |
| `brain.core.migrate upgrade --dir` | none | **exception 3** | - |
| `brain.core.s3_content_store ensure-bucket` | none | **exception 4** | - |
| `brain.evaluation.embedding_main SET_DIR OUT_DIR` | none | **exception 5** | - |
| `brain.api`, `brain.mcp`, `brain.worker`, `brain.worker.console`, `brain.operations`, the request runner | none | **exception 6** | - |

`brain.extraction.docling_child` is started by the worker, never by a person. `scripts/` is for building the product, not for running it.

### Reading content

| Route of the read API | Tool of the reading server |
|---|---|
| `GET /search`, `GET /read/{id}`, `GET /related/{id}` | `search`, `read`, `related` (M10-7) |

It refuses every call until the owner has chosen how callers sign in ("Caller authentication", `docs/status.md`). Nothing of this part waits for that, and nothing of this part changes it.

### The exceptions

| | Not over MCP | Why | The other way |
|---|---|---|---|
| 1 | the click that confirms, and the text of a credential | they are what protects against a client that obeys hostile text | the console, Requests: one page, one click for a source. A credential can also be a file that the deployment mounts; the client then gives its name |
| 2 | disabling the identity with which one confirms | nobody could undo it without a shell | `operator_identity disable operator` on the command line, or taking the token file away |
| 3 | `migrate upgrade`, `database_roles apply` | they need the password of the owner of all tables. A server that held it would make every limit between the processes worthless. A running server also has only the migrations that are applied already | both run by themselves with each installation and update (`migrate` in Compose, the job `migrate` in Kubernetes). `check_database_roles` tells over MCP when something differs |
| 4 | making the bucket | without the bucket no process gets ready, so there is no server to ask | it runs by itself with each installation (`s3-init`, `prepare-store`) |
| 5 | the evaluation of an embedding model | it reads a directory with a test set and writes a report beside it, on the machine of whoever compares models, with the settings of a model that the platform does not use yet | the command, on that machine |
| 6 | starting and stopping the processes | the endpoint is in one of them | Compose or Kubernetes |

Settings (`BRAIN_*`) and the platform's own secrets are the deployment's, not commands. No tool changes them.

**The test that keeps this true** (M13-15): it finds every module under `src/brain` that can be run, every subcommand and option of it, and every route of the operator app and of the read API, and looks each up in the table of the code (`operator_tools_policy.py`). Something that is in neither the table nor served, or in the table and not served, is red. Until M13-24 a line may say `planned` with its item; M13-24 takes that word out of the code.

## Which process does what, with which rights

| Work | Process | Database role | New rights |
|---|---|---|---|
| all of kind R but the index, purge and bucket counts; all direct work on sources, collections and identities | console | `brain_console` | `operator_requests`: read, add, and the columns of its state. `collections`: read, change `retired_at`. The coverage and extraction columns that the gap report reads. `service_identities`: add, change `enabled`. Nothing for `check_database_roles` (tried on 2026-12-24: as a member of `brain_console` it finds the same differences as the owner) |
| the connection test | console, as today | `brain_console` | none |
| reindex, check and rebuild of the index | worker, as a job | `brain_worker` | `operator_requests`: read, and the columns of its state, without those of a confirmation |
| purge and bucket check, and their counts | the request runner: one new process, with the role, the secrets and the volumes that the scheduled purge has | `brain_purge` | the same as the worker's |

- The console gets no right on the search index or the store, no password for either, no new volume, and no right to delete.
- A purge on request deletes what the scheduled one would delete: the same command's functions, the same retention window, the same lock. Without a window it is refused, as on the command line.
- Worker and runner cannot confirm a request, and none of the three processes can change what a request says.
- The reading server and the read API get nothing.

## Requests

- A row of `operator_requests` (M13-16): the steps, at most four, with their arguments; the source and the digest of its settings; who asked and over what; until when; the state; who confirmed; the result. The steps never change.
- **States:** `waiting` (for a person, 24 hours), `queued`, `running`, `done`, `failed` (with a fixed code), `rejected`, `withdrawn`. Shown as `expired` when the time is over, and as `lost` when the process that ran it has gone.
- **Routes** beside `/api/sources`, on the same listener with the same check: `GET /api/requests`, `GET /api/requests/{number}`, `POST /api/requests/{number}/confirm`, `/reject` and `/withdraw`. The rest of the contract is in the work file of M13-18, for the page in M13-19.
- **Confirming** checks, under the row lock of the source, that its settings are those of the request, else `changed`. Then the steps run in order by the console's own operations; the first that is refused ends the request, and the result says which steps were done.
- The page shows the settings as the server holds them, for a change also the lines that change; the address a credential goes to; and what cannot be undone. Text that a client or a source supplied is shown as text and marked.
- Everything that takes long is a request too, also without a person: `test_source`, `reindex_source` and the counts answer with a number, and `get_request` gives the result. So no client waits minutes for one answer.

## Records

Each tool call leaves one record: the tool, the outcome, `channel: mcp`, the source id and the request's number. The records of the console's writes get `channel` too (`console` or `mcp`), and `request` when there is one. As before none holds a name, a setting, an argument or a digest.

## Deployment

- **Off until it is wanted:** without the file `operator_mcp_token` and the enabled identity `operator-mcp` the endpoint refuses everything.
- Compose: the token's secret, the identity in `BRAIN_OPERATOR_IDENTITIES`, a one-shot that makes it as `operator-identity` does, and the runner. Kubernetes: the same, the runner as one replica with the purge's network rules and no way in. A proxy in front must not log bodies.
- Connections: a tool call holds one of the console's pool at a time. The runner holds two at most.
- Memory: the MCP library comes into the console's process; M13-15 measures it against the 384 MiB.

## Items

| Key | Issue | What | Security-critical | Waits for |
|---|---|---|---|---|
| M13-15 | #628 | operations: the endpoint, its token and identity, the reading tools, the table and its test | yes | M10-8, M13-13 |
| M13-16 | #629 | core: the table of requests and its states | yes | M12-36 |
| M13-17 | #630 | operations: the tools that write at once, the limits, the records | yes | M13-15, M12-62 |
| M13-18 | #631 | operations: requests, their routes and the tools that make them | yes | M13-16, M13-17 |
| M13-19 | #632 | console: the page of requests | yes | M13-18 |
| M13-20 | #633 | operations: collections, gaps, identities, role check | yes | M13-18 |
| M13-21 | #634 | worker: reindex, index check, rebuild | - | M13-18 |
| M13-22 | #635 | operations: the runner, purge, bucket check | yes | M13-18 |
| M13-23 | #636 | operations: Compose and Kubernetes | yes | M13-19, M13-22 |
| M13-24 | #637 | infra: end to end, hostile text, leaks, no `planned` left | yes | M13-20, M13-21, M13-23 |

M13-15 and M13-16 wait for nothing that is not merged. They are in different lanes and can be built at the same time. After M13-18, the items 19, 20 (or 22) and 21 can run side by side.

## Evidence for part two

| Part of the "done when" | Item |
|---|---|
| a real MCP client adds, asks for setting up and removal, and sees the sync and the gaps; a person confirms in Chrome | M13-24, in the running stack |
| a client that follows hostile text does no action that needs a person | M13-24: a scripted client that sends whatever the hostile text says, the confirming routes included |
| neither server takes the other's credential | M13-15, M13-24 |
| no source name or count reaches a caller | M13-24, with the leak suites of M10-6 and M10-8 beside it |
| the parity test names no open entry | M13-24 |
