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
