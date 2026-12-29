# The Brain: specification

**Status: frozen.** Changes are dated amendments at the end. Decisions are numbered D1 to D13; milestones M01 to M12.

## 1. Outcome

Give a planner (a person or an agent) one place to discover and verify the knowledge needed to plan a software change. A work item should be enough to find relevant product rules, design decisions, interfaces, code, tests and owners across every connected source.

The Brain is a **generic product**. Sources are plugins. You point it at a GitHub organisation, a web site, a wiki, a file share or an issue tracker, give it a schedule, and it keeps its copy current, follows links where the source type has them, and answers questions with citations that can be checked against the original.

Nothing in the product, its tests or its fixtures names a particular company. Anything company-specific is configuration or an adapter supplied at deployment.

## 2. Principles

- **D1. Sources own content and permissions.** The platform holds approved copies, extracted representations and rebuildable indexes. Every item records its source identifier and revision, so a result can be checked against the original.
- **D2. One connector contract.** Every source implements the same interface (section 5). Adding a source type adds a package, never a change to the core.
- **D3. Schedules, not webhooks, by default.** Each source has a schedule (cron) and incremental checkpoints, plus periodic full reconciliation. Webhooks are an optional speed-up, never required, because a deployment may not be reachable from the source.
- **D4. Every result is verifiable.** Each result carries a source link, revision, anchor (section, page, slide, line range or sheet range) and applicable warnings: `stale`, `inferred`, `scope_incomplete`, `permission_unverified`. Code is pinned to a commit. Documents are cited by version plus anchor. A mutable path is cited with the captured revision and timestamp.
- **D5. Fail closed.** Effective permissions are resolved from the source, including inherited rights and groups. Unknown permission evidence, or evidence older than its approved freshness window, means the item is invisible. This covers titles, snippets, counts, graph endpoints and cached responses.
- **D6. Rebuildable indexes.** The catalog (PostgreSQL) and the content store are the source of truth inside the platform. Search indexes can be dropped and rebuilt from them.
- **D7. Adapters for everything external.** Storage, embeddings, identity and each source system are behind an adapter with a fake and a contract test.
- **D8. Idempotent ingestion.** A backfill can be restarted without duplicate records. New versions, renames, deletions and permission changes reach the searchable view.
- **D9. Coverage is visible.** For every source collection the platform records discovered, indexed, stale, denied, skipped and failed items, with the reason.
- **D10. Relationships carry evidence.** A relationship stores subject, predicate, object, source revision, anchor, extraction method and review status. Inferred relationships are candidates with evidence, and conflicting evidence stays visible.
- **D11. Fetched content is evidence, not instructions.** Content returned to an agent is marked as untrusted evidence.
- **D12. Public by construction.** The repository is public. No private or company content enters it (`CLAUDE.md`).
- **D13. Deletion and revocation take effect when observed.** An item deleted at its source, or whose access is revoked, becomes invisible as soon as the platform observes it (a sync, a reconciliation or a permission read), in the same transaction that records it. Until it is observed, the permission freshness window (D5) bounds the exposure. Physical purge of stored copies, renders and index entries follows a retention policy the owner sets.

## 3. Source types

| Type | Reads | Permissions | Stand-in for development |
|---|---|---|---|
| Web crawler | Seed URLs, scope rules, robots.txt, sitemaps, change detection, de-duplication | `public` | Any public site, or a local static server |
| GitHub | Repositories through a GitHub App (token first), default branch, commits, files, PR and issue text | Repository and team access | Public repositories, recorded API fixtures |
| File share | Directory tree, change detection by mtime and hash | POSIX ACLs and SMB-style ACLs mapped to principals | Local directory, Samba in a container |
| Confluence (Data Center API) | Spaces, pages, versions, attachments | Space and page restrictions, groups | Confluence container with a developer licence, public wikis |
| Jira (Data Center API) | Projects, issues, comments, links | Project roles and issue security | Jira container, public trackers |

The Data Center and Cloud APIs differ. Each is its own connector.

## 4. Architecture

| Component | Stack | Responsibility |
|---|---|---|
| Service and workers | Python 3.12+, FastAPI | Read API, connector workers, extraction, indexing, reconciliation |
| Catalog and jobs | PostgreSQL | Asset identities, revisions, permissions, relations, sync cursors, durable jobs (`FOR UPDATE SKIP LOCKED`) |
| Content | S3-compatible storage; bare Git mirrors | Original copies where permitted, normalised document structure, renders, Git objects |
| Documents | Docling, with Tika as fallback; OCR where needed | Headings, pages, slides, tables, sheet ranges, speaker notes, with anchors; extraction failures recorded |
| Document search | OpenSearch, keyword plus multilingual vector search | Find by identifier or by meaning. Embeddings evaluated on English and Nordic text. |
| Embeddings | Self-hosted multilingual model behind one HTTP interface, with a fake (D7) | Vectors for document search and candidate relationships. Which model is deployment configuration. |
| Code search | Zoekt, with SCIP for chosen Java/Maven repositories | Exact identifiers across repositories; definitions and references where impact analysis needs them |
| Agent access | The read API and an MCP server over it | Scoped retrieval; source credentials stay in the platform |

Python is the implementation language. The speed that matters comes from the engines it calls, not from the glue (ADR 0001).

Deployment target: containers on Kubernetes or OpenShift (non-root, arbitrary user ID, read-only root filesystem). Local development uses Docker Compose.

## 5. Contracts

**Connector interface** (`brain.core.connector_api`):

- `discover(source)`: the collections and items the source offers, with coverage status.
- `changes(source, checkpoint)`: items added, changed, renamed or deleted since the checkpoint, and the next checkpoint.
- `fetch(source, item_ref)`: the item's content and metadata at a revision.
- `permissions(source, item_ref)`: the item's effective permission as normalised principals, with the time it was read.
- Every connector passes the shared contract test kit with a fake backend.

**Asset and revision.** An item is identified by source instance and stable source ID. A revision records content hash, owner where known, effective permission reference, canonical link and crawl status.

**Principals** are normalised and namespaced (`github:team/x`, `confluence:group/y`, `fs:gid/1000`, `public`). A mapping provider turns directory identities into principals. Deployment supplies the real provider.

**Read API.** `search(query, filters, limit)`, `related(asset_id, types, depth)`, `read(ref, range)`. The read API authenticates callers through an adapter (token or OIDC, with a fake in tests); the mechanism is deployment configuration. The run identity comes from the caller. For unattended runs the identity is an explicit service identity plus source scope. For user-initiated lookup the run scope is intersected with the caller's entitlement.

## 6. Delivery sequence

| Milestone | Work | Done when |
|---|---|---|
| **M01 Foundations** | Python project, CI, service skeleton, database layer and test harness, container image, dev Compose stack | `docker compose up` gives a healthy service with PostgreSQL, OpenSearch and an S3-compatible store; CI runs lint, types and tests against real services |
| **M02 Catalog and ingestion engine** | Catalog schema, connector interface and contract test kit, content store, durable job queue, scheduler with checkpoints and reconciliation, coverage inventory | A fake connector backfills, restarts without duplicates, and shows new versions, renames and deletions; coverage counts are exact |
| **M03 Permissions** | Principal model, mapping provider interface, effective-permission evaluation with freshness, run identity and scope intersection, the leak test suite harness | The leak suite proves no leak for revoked, unknown or stale permissions across the surfaces that exist at M03: effective-permission evaluation (unknown, stale and revoked evidence), run identity and scope intersection, catalog queries and cached decisions, and coverage counts. The M08, M09 and M10 rows extend the suite to titles, snippets, counts, graph edges and cached responses |
| **M04 Web and file connectors** | Web crawler; file share connector | Both sync on schedule against local stand-ins, including renames, deletes and permission changes |
| **M05 GitHub connector** | GitHub connector with token, then GitHub App; Git mirrors; default-branch indexing; revision-pinned reads | A public organisation syncs from recorded fixtures; reads resolve at a SHA or are labelled unavailable |
| **M06 Atlassian connectors** | Confluence and Jira Data Center connectors with page restrictions and issue security | Both pass the contract kit against recorded fixtures and the container stand-ins |
| **M07 Extraction** | Docling and Tika pipeline, OCR, anchors, failure records | A scanned PDF and a slide deck return verifiable page or slide excerpts |
| **M08 Search** | OpenSearch hybrid indexes, Zoekt code search, ranking, permission filtering in every query path | A query retrieves relevant evidence from every source type with no unauthorised results; the leak suite is extended to titles, snippets, counts, graph edges and cached responses on this surface |
| **M09 Relationships** | Typed links from explicit references, Maven, OpenAPI, SQL migrations and document references; candidate inference with evidence | `related` follows links across sources and shows conflicting evidence; the leak suite is extended to titles, snippets, counts, graph edges and cached responses on this surface |
| **M10 Knowledge API and MCP** | The three read operations, MCP server, warnings, run identity | An MCP client plans against the public corpus and cites sources that resolve; the leak suite is extended to titles, snippets, counts, graph edges and cached responses on this surface |
| **M11 Evaluation** | Public benchmark corpus, 20 replayable tasks, scorecard harness | Scorecard (section 7) runs in CI against the public corpus |
| **M12 Operations** | Metrics, lag and cost tracking, reindex and retire tools, source onboarding, Kubernetes manifests | Operators can find gaps, reindex a source and retire a collection |

## 7. Scorecard

- **Retrieval quality.** At least 80% of reviewer-marked essential sources in the first ten hits across the benchmark, reported per source type.
- **Responsiveness.** Warm-index search p95 under two seconds. Ingestion lag measured per connector, including revocations and deletes.
- **Access.** Zero unauthorised disclosures in the dedicated suite: titles, snippets, graph edges, counts, stale permissions, cached results.

## 8. Public benchmark corpus

The development benchmark is built only from public material: an open-source Java/Maven project with its public design documents and tracker, and public regulatory texts in English and Nordic languages. It is recorded as fixtures. Real deployments bring their own benchmark.

## 9. Definition of done

- Tested against real PostgreSQL, OpenSearch, an S3-compatible store and the filesystem, in containers.
- Source systems and identity providers are faked or stood in locally.
- Tests never reach the network.
- Agents set **Implemented** only. **Integration verified** and **Production ready** belong to the owner.

## Amendments

### 2026-12-22: operator console (M13)

The owner asked for a user interface to add sources, check their last sync, remove them and handle the authorization to them. The sections above stand; this amendment adds to them. Milestones now run from M01 to M13.

**Section 4, a new component:**

| Component | Stack | Responsibility |
|---|---|---|
| Operator console | A static page and a JSON API, part of the service image, on the operator listener | Add, configure, test, switch, sync and remove sources; enter source credentials; show the last runs. For operators only. |

- It is served on its own listener, never by the read API or the MCP server. It adds no external service and no runtime dependency.
- "Authorization to sources" means the credentials the platform reads a source with. Who may see content still comes from the source alone (D1, D5): the console neither grants nor widens it.
- Credentials an operator enters are stored as files in a writable source-credential directory (`BRAIN_SOURCE_SECRETS_DIR`), apart from the read-only platform secrets. They are never shown again, are readable only for the source they were entered for, and only after the operator approved them for its current configuration. Without the directory the console accepts none.
- Removing a source switches it off, so its content is invisible at once (D13), drops its approval and deletes its entered credentials. Stored copies stay until the retention purge (D13). The name of a removed source is not reused.

**Section 6, a new row:**

| Milestone | Work | Done when |
|---|---|---|
| **M13 Operator console** | Source-credential store, operator token authentication, removed sources and the source overview, console API, web page, Compose service | In the development stack an operator adds a source in the browser, enters its credential, approves and tests it, switches it on, sees its last sync, queues a sync and removes it, after which its content is invisible and its entered credentials are gone; a request without a valid operator token gets no source data; no entered credential appears in a response, log, database row or environment variable |

The design is ADR 0004.

### 2026-12-24: operating the platform over MCP (M13, part two)

The owner decided on 2026-12-24 that The Brain has an MCP server and that everything one can do with The Brain can be done over MCP, reading and writing; and the same day that this covers whatever can be done on the command line. The sections above stand; this amendment adds to them.

**What "write" means here.** Everything an operator can do in the console or with a command: add, check, configure, test, approve, switch on and off, sync and remove sources, enter their credentials, see runs and gaps, retire and reinstate collections, rebuild indexes, purge, and handle the operator identities. It does not mean changing content in a source system. The platform stays read-only towards its sources (D1): no connector writes, over MCP or otherwise. That is the reading taken of the owner's words, and only the owner changes it.

**Section 4, two new components:**

| Component | Stack | Responsibility |
|---|---|---|
| Operator MCP server | Part of the operator console's process, on the operator listener | The console's and the commands' operations as MCP tools. For operators only. |
| Request runner | A process of the service image without a listener, with the rights of the scheduled purge | Carries out the purge and the work on the bucket when an operator has asked for it |

- **Two MCP servers, never one.** The MCP server of section 4 reads content for callers. It has no writing tool and no way to one, whatever identity calls it. The operator MCP server is an endpoint of its own with a credential of its own.
- **The amendment of 2026-12-22** says that the console is served "on its own listener, never by the read API or the MCP server". That sentence stands for the MCP server of section 4. The operator MCP server is served beside the console on the operator listener, and nowhere else.
- **One set of rules.** A tool asks the operations that the console and the commands use. Its checks, locks, refusals and records are theirs.
- **Text is never an authorization (D11).** A client of an MCP server is a language model that may have read text which somebody else controls. So an action that sends a credential to an address, widens what somebody can see, makes the platform read from a new address, cannot be undone or leads to a deletion, or holds up the platform for long is only *asked for* over MCP. It is carried out when a person who is signed in to the console confirms exactly that request. The credential of the operator MCP server cannot confirm. This confirmation by a person, and which actions need it, is a default taken by the Architect (ADR 0005), not part of the owner's decision; the owner can change it.
- **A credential of a source never passes through an MCP client.** It is typed in the console, at the request that asks for it, or placed as a file by the deployment and named.
- **Heavy work** is queued. The worker does index rebuilds; the request runner does the purge and the bucket check, with the rights the scheduled purge has. The console's process gets none of these rights.
- **Parity is kept by a test.** Every command and console action has a tool or a named exception with its reason and the other way to the same result. The exceptions are in `docs/work/M13-plan.md`, part two.
- No external service and no new library is added.

**Section 6, addition to the row M13:** the work of part two is the operator MCP server, requests that a person confirms, and the process that carries out the purge on request. Part two is done when, in the development stack, an MCP client adds a source, asks for its credential, approval, test and switching on, which a person confirms in the console, sees its sync and its gaps, and asks for its removal, which a person confirms; a client that follows hostile text cannot do any action that needs a person; the credential of a caller and that of the operator MCP server open nothing of each other's; no source name or count of the operator tools reaches a caller; and the parity test names no open entry.

The design is ADR 0005.

### 2026-12-24: evidence for several items in one call

Taken by the Architect. The sections above stand; this amendment adds to them.

**Section 5, the connector interface, one optional call:**

- `permissions_of(source, item_refs)`: for several items at once what `permissions` gives for one, that is, for each item its effective permission as normalised principals and the time at which this was read.

What follows from it, and what stays:

- **D2.** The four calls of section 5 stay the interface that every source implements. The fifth is an optional speed-up. A connector without it is asked item by item with `permissions`, and nothing else differs. Adding a source type still never changes the core.
- **Who sees what.** Nobody sees an item because a connector has the call, and with a connector that passes the kit nobody loses one. It gathers evidence and decides nothing. Each answer counts for the item it names alone. An item without a usable answer counts as one whose permission could not be read, so nobody sees it (D5). When the whole call fails, none of its answers counts and each item is asked by itself.
- **A rate limit of the source is the one exception.** The answers read before it count. An item without one is not reached: it is not marked as unread, keeps the evidence it has with that evidence's own time (D5), and is asked in a later run. The four calls still give no partial result there.
- **The contract test kit** holds both ways to the same answers.
- No component, external service, dependency or setting is added.

The reason is cost: over SMB most requests for one file's permission are about its directories, which many files share (issue #553). The design is in `docs/work/M12-72.md`.

### 2026-12-25: a listener of its own for the operator MCP server

Taken by the Architect. The sections above stand; this amendment changes one sentence of "2026-12-24: operating the platform over MCP" and the row "Operator MCP server" of its table.

- **The operator MCP server has a listener of its own in the console's process.** "Beside the console on the operator listener, and nowhere else" becomes: beside the console in the console's process, on a port of its own, and nowhere else. The console's port no longer serves it, and its port serves nothing else.
- **What stays:** it is for operators only, with a credential of its own (D11 and the rest of that amendment). It is reached from the same places as the console, on loopback or an internal network, never the internet. A deployment that names no port for it has none.
- No component, process, service, dependency or external service is added.

The reason: whoever reaches the endpoint, also without a credential, could stop the console by opening connections without end, and so keep a person from switching a source off. With a port of its own the number of connections can be bounded without shutting out that person. The design and the figures are in `docs/work/M13-36.md`.

### 2026-12-26: an older revision is read by those who could read it

Taken by the Architect. The sections above stand; this amendment adds to them.

D4 has results cited by revision, and D5 decides who may see an item. Neither says who may read an older revision that the platform still holds. Until now the evidence of today decided for it, so somebody who is let in today could read what the item said before.

- **D5, added: an older revision is given only to somebody who may see the item now and was named by the last known permission evidence that was recorded for that revision, while it was the current one and the item was not deleted.** For everybody else it is unavailable, in the words used for a revision that does not exist. Where none was recorded, that is everybody.
- **It holds for every source,** also for one that shows its readers a history: the platform does not know whether that history still has this text. Whether readers want more there is a question for the owner in `docs/status.md`.
- The current revision is decided as before. A right that was withdrawn opens nothing, neither the item nor an older revision (D13).

No component, external service, dependency or setting is added. The design is in `docs/work/M10-17.md`.

### 2026-12-26: evidence counts for the content it was read with

Taken by the Architect. The sections above stand; this amendment adds to them.

An item's content and its permissions come from different requests, so there is a moment between them. D5 says what unknown or old evidence means, and D13 what an observed deletion or withdrawal means. Neither says for which content evidence counts when the item changed in that moment.

- **D5, added: a permission read counts for the content that an item has now only if the source gave that content before the read and still after it.** Where the content and its permissions come from one and the same answer of the source, that answer is enough. Somebody whom a read names that was not confirmed this way is not known to have had access to the content that is held, so the read does not make it visible to them.
- **Those whom both name,** such a read and the evidence that the held content had before, keep it (`public` names everybody, so with it on one side they are those of the other): they had access to it and still have access to the item. Everybody else loses it at once, as with every withdrawal (D13).
- **New content that was not confirmed** is not shown. It may be read once more, and counts by the same rule. Until it is confirmed the item keeps the content it had, for those whom both name and marked `stale`. An item that had none is not there yet.
- **A deletion or a denial** that a source states in any of these answers takes effect at once, as D13 has it.
- **What the source gives** is meant as the source means it: where the readers of a repository may read its history, an older text that is part of the history still counts as given when the content is confirmed.

**Section 5, the connector interface, one more optional call:**

- `still_gives(source, item_refs)`: which of several items the source, asked now, still gives in the named revision to whoever may read the item, or gave in one answer with its permissions.

What follows from it, and what stays:

- **D2.** The four calls stay the interface that every source implements. A connector without this call is asked with `fetch`, which must then answer from the source and not from a copy.
- **Who sees what** is still decided from the evidence alone. The call grants nothing: without an answer less is recorded, never more.
- The contract test kit holds both ways. No component, external service, dependency or setting is added.

The reason: an item that is cleaned of something confidential and then opened to more people could be shown to them here as it was before. The design is in `docs/work/M12-99.md` and `docs/work/M12-100.md`. Older revisions that are read by name have the amendment before this one.

### 2026-12-26: rights that were true at one moment

Taken by the Architect. The sections above stand; this amendment adds to them.

A source can ask for more than one right before it shows an item: the space and the page, the project and the security level, every directory and the file. A connector then puts the permission evidence together from several requests. If one of these rights is taken away and another is given while it reads, the evidence can name somebody who never had all of them. Tried with the stand-ins of Confluence, Jira, GitHub and the file share: such a person saw the item until the next reconcile.

- **D5, added: evidence lets somebody in only if he had every right at one and the same moment.** It is known where one answer of the source says all of it, where the connector confirmed what it read first after what it read last, or where two reads in a row both name him. Whoever is named otherwise is not known to have access.
- **A withdrawal** that either of two reads shows takes effect at once (D13).
- **Accepted:** a right that is taken away and given again between two reads of it, within the seconds that they take, is not noticed, and nor is a mixture that comes from an item being moved within them. And somebody who had lost an item before it was read, and whom such a mixed read names once more, can keep the content that he had for one more period of the reconcile. New content he does not get.

**Section 5, the connector interface:** permission evidence may say that it was true at one moment. Evidence that does not say so is read twice where it would let somebody in. No component, external service, dependency or setting is added.

The design is in `docs/work/M12-104.md`, `docs/work/M05-24.md` and `docs/work/M12-105.md`.

### 2026-12-26: the link of an older revision

Taken by the Architect. The sections above stand; this amendment adds to them.

D4 asks for a source link with every result, and for a mutable path cited with the captured revision and time. It does not say which link an older revision has when the item has moved since.

- **D4, added: a link names the place where the item is now, whatever revision is cited.** The place where the text was captured can be one that the reader was never let into, and often there is nothing any more. The revision and the time of capture say which text it was.
- **Code stays pinned to a commit:** the link names the repository and the path of now, and the commit of the cited text.

No component, external service, dependency or setting is added. The design is in `docs/work/M10-18.md`.

### 2026-12-26: a link into a history that was rewritten

Taken by the Architect. The sections above stand; this amendment adds to them.

D4 pins code to a commit. It does not say what a citation does when the history of the branch is rewritten and that commit is taken out of it, often to remove something, while the cited text is still there. Tried with the stand-in of GitHub: the citation kept the commit that was gone, also for somebody who was let in later.

- **D4, added: the link of a current text names a commit that the branch still has,** once the reconcile that a rewrite asks for has reached the item. The exception is a file whose link is or was too long to be given: there the link can name the commit of now, and the revision and the time of capture say which text is cited.
- **D4 and D5, added: an older revision gives its own commit id only while the platform knows that the history it was captured in is still the listed one.** Otherwise, and where that is not known, it is cited with the link of now, its own revision and its time of capture.
- **D13, added: what a rewrite took out of the branch is a deleted item,** a commit as well as a file. A sync that finds a new history asks for a reconcile at once, at most one an hour for a source, since only the whole listing knows all that is gone.

**Section 5, the connector interface:** a listed item may say its link of now, and a source may name the history that a collection's links belong to. A connector that says neither stays as it is. The catalog gets three columns for it. No component, external service, dependency or setting is added.

The design is in `docs/work/M12-106.md` (since 2026-12-28 with what was M12-107), `docs/work/M12-108.md` and `docs/work/M05-26.md`.

### 2026-12-28: extraction in a container of its own

Taken by the Architect. The sections above stand; this amendment adds to them. **The owner was not asked about this point: it stood as an open question in `docs/status.md` since 2026-12-24, without an answer. This is not the owner's approval, and the owner can revisit it at any time.** It is taken now because it is the safer of the two ways and has to be there before the first real source.

Word, PowerPoint and Excel files are read by Docling in a child process in the worker's container. Code that a crafted file started there, through a fault in one of the native libraries, would have the worker's rights: all indexed content, who may see it, and every source credential. No such fault is known in the pinned versions, and nobody has looked for one here. Tika reads the other formats in a container of its own already, but in Compose that container reaches the database, the store, the code index and the internet.

- **Section 4, one component added:** a service for Office files, started from the platform's own image. It takes one file and gives back its text. It has no secret, no volume and no way out. No product, licence or external service is added.
- **It and Tika are in a closed network** that only the worker reaches, in Compose and in the manifests.
- **The rule that follows from it: no process that has a source credential or a right on the catalog parses an Office file.** The worker checks the answer as something that a stranger wrote.
- **What it costs:** up to 768 MiB of memory more while a file is read, and one more container to run.
- **What remains:** code that survives in one of the two services can read the files that come after, and write what it read into the text of a file that the attacker may open. It reaches no password, database or source. The item closes this for the Office service if it can be done at a bearable speed; if not, it says so and this sentence stands.

The design is in `docs/work/M07-16.md` and `docs/work/M07-17.md`.

### 2026-12-29: Jira and Confluence, self-hosted and in Atlassian Cloud

Decided by the owner in chat on 2026-12-29 (UTC): both forms are supported, the self-hosted one and Atlassian Cloud. The sections above stand; this amendment adds to them. How it is done was chosen by the Architect.

- **Section 3, two sources added:** Jira Cloud and Confluence Cloud, each a connector of its own beside the one for the self-hosted edition, as section 3 has it, with a type and principals of its own (`jiracloud`, `confluencecloud`). They synchronise what the self-hosted ones do.
- **Who may see it (D1, D5):** the rights are read from the documented Cloud interface. People are known by their account id and groups by their group id, never by a name or an e-mail address. What the vendor does not document counts as unknown, and unknown means no access: projects managed by their team, service projects, and a Confluence site that is changing over to space roles are hidden. Nothing becomes public.
- **Limits:** the wait that the vendor asks for is kept (D13 and the limits of the other connectors).
- **D12:** both are tested on synthetic answers in the documented shapes. There is no container for a Cloud service and no test reaches one. **A check on a real site belongs to the owner's gate for Integration verified,** and to nothing before it.
- **Section 6, M06, added to "done when":** the Cloud connectors pass the contract kit on those answers.
- **Older self-hosted editions** use the same connectors as Data Center. The connectors sign in with an access token, which exists from Jira 8.14 and Confluence 7.9 on. For older ones a user name with a password is added, over https alone. The rights in Confluence are documented from version 9.1 on; with an older one its content stays hidden.

Atlassian Cloud is an external service that the operator adds as a source; nothing is sent there but the requests that read it. No component, dependency, contract change or setting of the platform is added.

The design is in `docs/work/M06-11.md` to `docs/work/M06-20.md`.

### 2026-12-29: evidence counts for the name it was read with

Taken by the Architect. The sections above stand; this amendment adds to "evidence counts for the content it was read with" of 2026-12-26.

An item can be without text here: it is larger than the limit, or it could not be fetched. Its path, title and link are shown to those who may read it (D9). They come from the source before the permissions are read. If the item is renamed and then opened to more people in between, those people would see a name that the source never gave them.

- **D5, added: for an item without text, a permission read lets somebody in only if the source still gave the shown path, title and link after that read.** Evidence that was true at one moment is no exception, since it says nothing about the name. Where the source is asked by path and revision alone, these two must settle the title and the link: such a connector gives another title or link only with another path or revision.
- **Without that answer** nobody new sees the item, and nobody at all where the name that is shown has changed. A withdrawal counts at once (D13).
- **Accepted:** an item that cannot be asked for opens to nobody new. It stays in the counts of coverage (D9), which the operator sees.

**Section 5, the connector interface:** the refusal of an item's size may say which path, title, link and revision the source gave with it. It grants nothing; without it less is recorded. A connector with `still_gives` keeps to the rule above on the title and the link, and the contract test kit holds it to it, but for a connector that gives the name and the permissions in one and the same answer. No component, external service, dependency or setting is added.

The design is in `docs/work/M12-117.md` and `docs/work/M12-118.md`.
