# Work files

One file per work item, `docs/work/<key>.md` (for example `M02-3.md`), written by the Architect before the item starts: scope, acceptance criteria, decisions implemented, lane, shared files. A Developer reads only its own file and what it names.

## Standing rules

Added 2026-12-20 (M01-9). They bind every work item, including those whose work files are written later; a work file may repeat them but never relaxes them.

1. Database tests: a test or `brain.testing` helper connects to PostgreSQL only with a URL from the test fixtures or from `brain.testing.services.database_url()`, which refuses non-loopback hosts before libpq connects. Never a connection string built by hand: the socket guard cannot see libpq. (A rule in `tests/test_architecture.py` for this needs its own work item; see "Follow-ups" in `docs/status.md`.)
2. Deleted assets and tombstones: every read, search, `related`, count and index path selects only `assets.deleted_at IS NULL`. A tombstone (an asset created already deleted, with no revision and no evidence) or a deleted asset never surfaces, is never indexed and is never counted; its null `current_revision_id` and `current_evidence_id` mean no content and no access. A live asset whose `current_revision_id` is null or names a revision that is not `fetched` (for example one created by an M02-5 failure record for an item never fetched) has no content: it is not indexed, not cited and not read, and it is counted once by coverage (as `failed` for a failure record). Readers check `crawl_status`; they never treat a missing or non-fetched revision as content.
3. Evidence: decisions use only `assets.current_evidence_id`, in `brain.permissions`. Code outside `brain/permissions/` and `brain/core/catalog/evidence.py` never contains the string `permission_evidence` (name such values `evidence`).

## Connector items

Added 2026-12-21 (M02-8) from the M02-2 reviews (PR #33). They bind every connector item of M04 to M06 (and any later connector), whose work files are written later; each such work file repeats them and adds its own id shapes. Every connector item depends on M02-7 in `agents/work-items.toml`.

1. Paths: relative, `/`-separated, with no empty, `.` or `..` segment, no backslash, no look-alike slash and no drive-letter prefix (the `connector_api` value rules after M02-7). A location that ends in `/` (a web root, `docs/`) is mapped to a stable name of the connector's own (for example `index` or `docs`), never an empty segment; a title that holds `/` (a wiki page title, for example) is escaped by a documented, reversible rule, so it never forms extra segments.
2. File shares: the path grammar is a value contract, not a traversal guard. A file-share connector never builds a filesystem path from a source path or a configured value without its own containment check (resolve, then check it stays under the configured root, symlinks included), requires normalised separators from the share, and refuses or skips an entry that does not fit (recorded `skipped` with a reason by `discover`).
3. Canonical links: an absolute `http` or `https` URL with a host, a valid port and no credentials (the `connector_api` rules); never a `file:`, `javascript:` or internal link. Fetching any URL goes through the SSRF-guarded fetch layer of M04.
4. Configuration: keys are ASCII; repeated settings are lists of objects (for example `[{"url": ..., "branch": ...}]`), never maps keyed by a URL or a path; only secret names appear in configuration, under lower-case `*_ref` keys, read with `Source.secret(key)`; a git revision setting is named `branch` or `revision`, never a name that looks like a secret.
5. Values: `read_at` and `fetched_at` are taken from the platform's clock when the connector reads (never a timestamp the source reports, whose clock may be ahead or behind), are exactly `datetime` (no subclass) and timezone-aware; every `Change` that is not `deleted` sets `collection_id` where the source has collections, the same one `discover` gives (kit rule `collection-agree`).
6. Registration: `register(connector_type, factory)` with a cheap factory that does no I/O and reads no secret (the registry calls it to probe the type and namespaces); I/O starts in the four contract methods.
7. Errors: a connector's own `ConnectorError` subclasses carry fixed text only (no principal, path, URL, secret or content), because `CheckedConnector` passes a `ConnectorError` message through unchanged.
8. Principals: each connector type declares its own namespaces (no namespace shared between types, M02-2 registry) and ids unique across every instance of the type (`docs/work/M03-1.md`, amendment M02-8 2); no code normalises a principal id to make it match.
9. No private attribute access on core objects (`source.secrets._read` and the like); the architecture rule of M02-7 enforces it.
