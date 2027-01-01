"""What each database role may do with each table and view (``docs/work/M12-36.md`` decisions 1 to
3; moved here by ``docs/work/M13-20.md``). Pure data, which imports nothing of the platform.
``database_grants_policy`` takes it from here for everybody else and has sequences and functions.

Every table and view of the platform's schema has a row here; a role without an entry has no right.

A right names its columns, or :data:`EVERY` one. The two roles that serve or measure without writing
(``api``, ``metrics``) have columns throughout, so that a column nobody reads stays closed.
``SELECT ... FOR UPDATE`` and its like need ``UPDATE`` on one column: where a process locks a row
and never changes it, that is a column that says nothing about access.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final


class Role(StrEnum):
    """The kinds of process. A database role is ``<prefix>_<role>``."""

    API = "api"  # the read API and the MCP server
    WORKER = "worker"
    CONSOLE = "console"
    METRICS = "metrics"  # the operator metrics listener without the console
    OPERATOR = "operator"  # the commands a person runs
    PURGE = "purge"  # the purge and the bucket check, on a schedule and on request


SELECT: Final = "SELECT"
INSERT: Final = "INSERT"
UPDATE: Final = "UPDATE"
DELETE: Final = "DELETE"
EVERY: Final = ("*",)  # the right on the table itself, so on every column

Columns = tuple[str, ...]
Rights = Mapping[str, Columns]  # by privilege
API, WORKER, CONSOLE, METRICS, OPERATOR, PURGE = Role


def _on(*privileges: str) -> dict[str, Columns]:
    return dict.fromkeys(privileges, EVERY)


def _read(*columns: str) -> dict[str, Columns]:
    return {SELECT: columns}


_CHANGED: Final = (SELECT, INSERT, UPDATE, DELETE)
_RETIRES: Final = {UPDATE: ("retired_at",)}  # the console's: confirmed requests (M13-25)
_NAMED: Final = ("name", "history", "history_listed")  # the worker's: never ``retired_at``
_LOCK: Final = {UPDATE: ("updated_at",)}  # to lock a row, on a column that decides nothing
# Who carries requests out: never who confirmed one.
_ENDS: Final = ("state", "started_at", "lease_until", "finished_at", "result", "failed_code")
_CARRIES_OUT: Final[Rights] = {**_on(SELECT), UPDATE: _ENDS}
# What the removal of an earlier revision empties (M12-111), by column.
_EMPTIES: Final = ("crawl_status", "content_hash", "media_type", "owner", "canonical_url", "reason")


def _held(column: str) -> dict[Role, Rights]:  # a reading identity's set; the console: M12-85
    seen = {**_read("name", column, "token"), INSERT: ("name", column), DELETE: EVERY}  # 0033
    return {**dict.fromkeys((API, METRICS), _read("name", column)), CONSOLE: seen, OPERATOR: seen}


TABLES: Final[Mapping[str, Mapping[Role, Rights]]] = {
    # --- the catalog ------------------------------------------------------------------------------
    "sources": {
        API: _read("id", "connector_type", "enabled"),
        WORKER: {**_on(SELECT), **_LOCK},
        CONSOLE: _on(SELECT, INSERT, UPDATE),
        METRICS: _read("id", "connector_type", "enabled", "removed_at"),
        OPERATOR: _on(SELECT, INSERT, UPDATE),
        PURGE: _on(SELECT),
    },
    "collections": {
        API: _read("id", "source_id", "retired_at", "history"),
        WORKER: {**_on(SELECT), INSERT: ("source_id", "external_id", *_NAMED), UPDATE: _NAMED},
        CONSOLE: {**_read("id", "source_id", "external_id", "name", "retired_at"), **_RETIRES},
        OPERATOR: {**_on(SELECT), **_RETIRES},
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("name",)},  # a lock
    },
    "assets": {
        API: _read(
            *("id", "source_id", "collection_id", "path", "title", "canonical_url"),
            *("current_revision_id", "current_evidence_id", "deleted_at"),
        ),
        WORKER: _on(SELECT, INSERT, UPDATE),
        CONSOLE: _read(
            *("id", "source_id", "collection_id", "external_id", "path", "deleted_at"),
            *("current_revision_id", "current_evidence_id"),
        ),
        OPERATOR: _on(SELECT),
        PURGE: {
            **_on(SELECT, DELETE),
            UPDATE: (
                *("path", "title", "canonical_url", "deleted_at"),
                *("current_revision_id", "current_evidence_id"),
            ),
        },
    },
    "asset_revisions": {
        API: _read(
            *("id", "asset_id", "source_revision", "canonical_url", "crawl_status", "fetched_at"),
            *("media_type", "content_hash", "link_history"),
        ),
        WORKER: {
            **_on(SELECT, INSERT),
            UPDATE: (
                *("crawl_status", "content_hash", "media_type", "owner", "canonical_url"),
                *("fetched_at", "reason", "link_history"),
            ),
        },
        CONSOLE: _read("id", "asset_id", "source_revision", "crawl_status"),
        OPERATOR: _on(SELECT),
        PURGE: {**_on(SELECT, DELETE), UPDATE: _EMPTIES},
    },
    "asset_changes": {
        WORKER: _on(SELECT, INSERT),
        CONSOLE: _read("asset_id", "kind", "change_key", "seq"),
        OPERATOR: _read("asset_id", "kind", "change_key", "seq"),
        PURGE: _on(SELECT, INSERT, DELETE),
    },
    "permission_evidence": {
        API: _read("id", "asset_id", "status", "principals", "read_at", "revision_id"),
        WORKER: _on(SELECT, INSERT),
        CONSOLE: _read("id", "asset_id", "status", "principals"),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "coverage_items": {
        API: _read("asset_id", "state"),
        WORKER: _on(*_CHANGED),
        CONSOLE: _read("asset_id", "state", "reason"),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "coverage_counts": {
        CONSOLE: _read(
            *("source_id", "collection_id", "discovered", "indexed", "stale", "denied"),
            *("skipped", "failed", "total"),
        ),
        OPERATOR: _on(SELECT),
    },
    "coverage_sources": {
        API: _read("source_id", "partial"),
        WORKER: _on(SELECT, INSERT, UPDATE),
        CONSOLE: _read("source_id", "finished_at", "partial"),
        OPERATOR: _on(SELECT),
    },
    # --- identities and credentials ---------------------------------------------------------------
    "service_identities": {
        **dict.fromkeys((API, METRICS), _read("name", "enabled")),
        CONSOLE: {  # for a confirmed request (M13-25); never a DELETE
            **{SELECT: ("name", "enabled"), INSERT: ("name", "description", "enabled")},
            UPDATE: ("enabled",),
        },
        # Whether the one for whom they do something still may.
        **dict.fromkeys((WORKER, PURGE), _read("name", "enabled")),
        OPERATOR: {**_on(SELECT, INSERT), UPDATE: ("enabled",)},
    },
    "service_identity_principals": _held("principal"),
    "service_identity_sources": _held("source_id"),
    "source_secret_bindings": {
        WORKER: _on(SELECT),
        CONSOLE: _on(*_CHANGED),
        OPERATOR: _on(*_CHANGED),
    },
    # --- jobs and runs ----------------------------------------------------------------------------
    "jobs": {
        WORKER: _on(*_CHANGED),
        CONSOLE: _on(SELECT, INSERT),
        METRICS: _read("kind", "payload", "idempotency_key", "state", "run_after", "updated_at"),
        OPERATOR: _on(SELECT, INSERT),
        PURGE: _read("kind", "state", "payload"),  # a removal waits for a running job (M12-130)
    },
    "job_costs": {
        WORKER: _on(SELECT, INSERT, UPDATE),
        **dict.fromkeys(
            (CONSOLE, METRICS), _read("source_id", "kind", "outcome", "attempts", "seconds")
        ),
    },
    "sync_checkpoints": {
        WORKER: _on(SELECT, INSERT, UPDATE),
        PURGE: {**_on(SELECT, INSERT), **_LOCK},
    },
    "sync_runs": {
        WORKER: _on(SELECT, INSERT, UPDATE),
        CONSOLE: _on(SELECT),
        METRICS: _read(
            *("id", "source_id", "kind", "started_at", "finished_at", "status", "counts"),
            "fetched_bytes",
        ),
        OPERATOR: _on(SELECT),
    },
    "purge_record": {
        **dict.fromkeys(
            (CONSOLE, METRICS),
            _read(
                *("last_success_at", "finished_at", "failed_steps"),
                *("due_deleted", "due_retired", "due_removed"),
                *("left_deleted", "left_retired", "left_removed"),
            ),
        ),
        PURGE: _on(SELECT, INSERT, UPDATE),
    },
    "operator_requests": {
        # It asks too, for the client of the operator MCP server, and writes what a person decided.
        CONSOLE: {**_CARRIES_OUT, INSERT: EVERY, UPDATE: (*_ENDS, "decided_by", "decided_at")},
        WORKER: _CARRIES_OUT,
        PURGE: _CARRIES_OUT,
        # To empty a queue that a restore brought back, and to end the requests that would undo what
        # a command switches off (M13-38). It never sees how one ended.
        OPERATOR: {
            **_read(
                *("number", "state", "steps", "source_id", "asked_by", "asked_at"),
                *("decided_by", "decided_at", "started_at", "lease_until"),
            ),
            UPDATE: ("state", "started_at", "lease_until"),
        },
    },
    # --- content and what is made of it -----------------------------------------------------------
    "content_objects": {
        API: _read("content_hash", "size"),
        # ``size``: a ``put`` corrects the one that the bucket check took from a cut object.
        WORKER: {**_on(SELECT, INSERT), UPDATE: ("stored_at", "size")},
        PURGE: {**_on(SELECT, INSERT, DELETE), UPDATE: ("media_type",)},  # a lock
    },
    "extractions": {
        API: _read("id", "reason", "extractor", "extractor_version", "result_hash"),
        WORKER: _on(SELECT, INSERT),
        CONSOLE: _read("id", "reason", "pages_without_text"),
        OPERATOR: _on(SELECT),
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("created_at",)},  # a lock
    },
    "revision_extractions": {
        API: _read("revision_id", "outcome", "extraction_id"),
        WORKER: _on(SELECT, INSERT, UPDATE),
        CONSOLE: _read("revision_id", "outcome", "extraction_id"),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "extraction_stalls": {
        WORKER: _on(*_CHANGED),
        PURGE: _on(SELECT, DELETE),
        CONSOLE: _read(
            *("asset_id", "revision_id", "reason", "extractor", "attempts", "first_at", "last_at"),
        ),
    },
    "extraction_parts": {
        # Every column there is, named one by one: a later one is not read without a decision.
        API: _read("extraction_id", "kind", "position", "format", "part_hash"),
        WORKER: _on(SELECT, INSERT, DELETE),
        PURGE: _on(SELECT),  # a row goes with its record, by the database
    },
    "relationships": {
        API: _read("id", "subject_asset_id", "predicate", "object_key", "object_asset_id"),
        WORKER: _on(*_CHANGED),
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("created_at",)},  # a lock
    },
    "relationship_evidence": {
        API: _read(
            *("id", "relationship_id", "evidence_asset_id", "evidence_revision_id", "anchor"),
            *("method", "review_status", "qualifier", "score"),
        ),
        WORKER: {**_on(SELECT, INSERT, DELETE), UPDATE: ("score",)},
        PURGE: _on(SELECT, DELETE),
    },
    "relationship_inferences": {WORKER: _on(*_CHANGED), PURGE: _on(SELECT, DELETE)},
    "relationship_vectors": {WORKER: _on(*_CHANGED), PURGE: _on(SELECT, DELETE)},
    "relationship_links": {WORKER: _on(*_CHANGED), PURGE: _on(SELECT, DELETE)},
    "search_index_entries": {
        WORKER: _on(*_CHANGED),
        CONSOLE: _read("asset_id", "revision_id", "reason"),
        OPERATOR: _on(*_CHANGED),
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("index_name",)},  # the mark before a bulk call
    },
    "code_index_snapshots": {
        API: _read("source_id", "repo_key", "snapshot", "files"),
        WORKER: {**_on(SELECT, INSERT, DELETE), UPDATE: ("created_at", "unserved", "waited")},
        **dict.fromkeys(  # the gap report
            (CONSOLE, OPERATOR),
            _read("source_id", "repo_key", "snapshot", "created_at", "unserved", "waited"),
        ),
        PURGE: _on(SELECT, DELETE),
    },
    "code_index_files": {
        API: _read("source_id", "repo_key", "snapshot", "path", "asset_id", "revision_id"),
        WORKER: _on(SELECT, INSERT, DELETE),
        **dict.fromkeys(  # the gap report: never ``path``
            (CONSOLE, OPERATOR),
            _read("source_id", "repo_key", "snapshot", "asset_id", "revision_id"),
        ),
        # A row goes with its manifest or its asset, or with its revision's removal (M12-111).
        PURGE: _on(SELECT, DELETE),
    },
    # --- the owner's alone ------------------------------------------------------------------------
    "brain_instance": {},
    "schema_migrations": {},
}
