# Work files

One file per work item, `docs/work/<key>.md` (for example `M02-3.md`), written by the Architect before the item starts: scope, acceptance criteria, decisions implemented, lane, shared files. A Developer reads only its own file and what it names.

## Standing rules

Added 2026-12-20 (M01-9). They bind every work item, including those whose work files are written later; a work file may repeat them but never relaxes them.

1. Database tests: a test or `brain.testing` helper connects to PostgreSQL only with a URL from the test fixtures or from `brain.testing.services.database_url()`, which refuses non-loopback hosts before libpq connects. Never a connection string built by hand: the socket guard cannot see libpq. (A rule in `tests/test_architecture.py` for this needs its own work item; see "Follow-ups" in `docs/status.md`.)
2. Deleted assets and tombstones: every read, search, `related`, count and index path selects only `assets.deleted_at IS NULL`. A tombstone (an asset created already deleted, with no revision and no evidence) or a deleted asset never surfaces, is never indexed and is never counted; its null `current_revision_id` and `current_evidence_id` mean no content and no access. The current revision may also be one that was not fetched: readers check its `crawl_status`.
3. Evidence: decisions use only `assets.current_evidence_id`, in `brain.permissions`. Code outside `brain/permissions/` and `brain/core/catalog/evidence.py` never contains the string `permission_evidence` (name such values `evidence`).
