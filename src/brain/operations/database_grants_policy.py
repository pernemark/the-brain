"""What each database role may do (``docs/work/M12-36.md`` decisions 1 to 3): the one table that the
command ``brain.operations.database_roles`` applies and checks. Pure data.

Every table, view, sequence and function of the platform's schema has a row here, also one that no
role needs: a migration that adds an object adds its row, or ``apply`` refuses. A role without an
entry has no right. ``USAGE`` on the schema goes to all six; nobody has ``CREATE``, ``TRUNCATE``,
``REFERENCES``, ``TRIGGER`` or a grant option.

A right names its columns, or :data:`EVERY` one. The two roles that serve or measure without writing
(``api``, ``metrics``) have columns throughout, so that a column nobody reads stays closed.
``SELECT ... FOR UPDATE`` and its like need ``UPDATE`` on one column: where a process locks a row
and never changes it, that is a column that says nothing about access.

The rights were found by running the processes (``docs/developer-commands.md``, "Database roles");
``tests/operations/test_role_minimum.py`` shows that none is superfluous. A process that needs more
than decision 3's bounds is a question for the Architect, not a reason to add a right.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Role(StrEnum):
    """The kinds of process. A database role is ``<prefix>_<role>``."""

    API = "api"  # the read API and the MCP server
    WORKER = "worker"
    CONSOLE = "console"
    METRICS = "metrics"  # the operator metrics listener without the console
    OPERATOR = "operator"  # the commands a person runs
    PURGE = "purge"  # the purge and the bucket check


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
_LOCK: Final = {UPDATE: ("updated_at",)}  # to lock a row, on a column that decides nothing

TABLES: Final[Mapping[str, Mapping[Role, Rights]]] = {
    # --- the catalog ------------------------------------------------------------------------------
    "sources": {
        API: _read("id", "connector_type", "enabled"),
        WORKER: {**_on(SELECT), **_LOCK},
        CONSOLE: _on(SELECT, INSERT, UPDATE),
        METRICS: _read("id", "connector_type", "enabled", "removed_at"),
        OPERATOR: _on(SELECT, INSERT, UPDATE),
        PURGE: {**_on(SELECT), **_LOCK},
    },
    "collections": {
        API: _read("id", "source_id", "retired_at"),
        # Not ``retired_at``: the worker brings no retired collection back.
        WORKER: {**_on(SELECT), INSERT: ("source_id", "external_id", "name"), UPDATE: ("name",)},
        OPERATOR: {**_on(SELECT), UPDATE: ("retired_at",)},
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("name",)},  # a lock
    },
    "assets": {
        API: _read(
            *("id", "source_id", "collection_id", "path", "title", "canonical_url"),
            *("current_revision_id", "current_evidence_id", "deleted_at"),
        ),
        WORKER: _on(SELECT, INSERT, UPDATE),
        CONSOLE: _read(
            *("id", "source_id", "external_id", "path", "deleted_at"),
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
            *("media_type", "content_hash"),
        ),
        WORKER: {
            **_on(SELECT, INSERT),
            UPDATE: (
                *("crawl_status", "content_hash", "media_type", "owner", "canonical_url"),
                *("fetched_at", "reason"),
            ),
        },
        CONSOLE: _read("id", "asset_id", "source_revision"),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "asset_changes": {
        WORKER: _on(SELECT, INSERT),
        CONSOLE: _read("asset_id", "kind", "change_key", "seq"),
        OPERATOR: _read("asset_id", "kind", "change_key", "seq"),
        PURGE: _on(SELECT, INSERT, DELETE),
    },
    "permission_evidence": {
        API: _read("id", "asset_id", "status", "principals", "read_at"),
        WORKER: _on(SELECT, INSERT),
        CONSOLE: _read("id", "asset_id", "status", "principals"),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "coverage_items": {
        API: _read("asset_id", "state"),
        WORKER: _on(*_CHANGED),
        OPERATOR: _on(SELECT),
        PURGE: _on(SELECT, DELETE),
    },
    "coverage_counts": {OPERATOR: _on(SELECT)},
    "coverage_sources": {
        API: _read("source_id", "partial"),
        WORKER: _on(SELECT, INSERT, UPDATE),
        OPERATOR: _on(SELECT),
    },
    # --- identities and credentials ---------------------------------------------------------------
    "service_identities": {
        **dict.fromkeys((API, CONSOLE, METRICS), _read("name", "enabled")),
        OPERATOR: {**_on(SELECT, INSERT), UPDATE: ("enabled",)},
    },
    "service_identity_principals": {
        **dict.fromkeys((API, CONSOLE, METRICS), _read("name", "principal")),
        OPERATOR: _read("name"),  # counted
    },
    "service_identity_sources": {
        **dict.fromkeys((API, CONSOLE, METRICS), _read("name", "source_id")),
        OPERATOR: _read("name"),  # counted
    },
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
    # --- content and what is made of it -----------------------------------------------------------
    "content_objects": {
        API: _read("content_hash", "size"),
        WORKER: {**_on(SELECT, INSERT), UPDATE: ("stored_at",)},
        PURGE: {**_on(SELECT, INSERT, DELETE), UPDATE: ("media_type",)},  # a lock
    },
    "extractions": {
        API: _read("id", "reason", "extractor", "extractor_version", "result_hash"),
        WORKER: _on(SELECT, INSERT),
        OPERATOR: _on(SELECT),
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("created_at",)},  # a lock
    },
    "revision_extractions": {
        API: _read("revision_id", "outcome", "extraction_id"),
        WORKER: _on(SELECT, INSERT, UPDATE),
        OPERATOR: _on(SELECT),
    },
    "extraction_stalls": {WORKER: _on(*_CHANGED)},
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
    "relationship_inferences": {WORKER: _on(*_CHANGED)},
    "relationship_vectors": {WORKER: _on(*_CHANGED)},
    "relationship_links": {WORKER: _on(*_CHANGED)},
    "search_index_entries": {
        WORKER: _on(*_CHANGED),
        OPERATOR: _on(*_CHANGED),
        PURGE: {**_on(SELECT, DELETE), UPDATE: ("index_name",)},  # the mark before a bulk call
    },
    "code_index_snapshots": {
        API: _read("source_id", "repo_key", "snapshot", "files"),
        WORKER: {**_on(SELECT, INSERT, DELETE), UPDATE: ("created_at",)},
        PURGE: {**_on(SELECT, INSERT, DELETE), UPDATE: ("created_at",)},
    },
    "code_index_files": {
        API: _read("source_id", "repo_key", "snapshot", "path", "asset_id", "revision_id"),
        WORKER: _on(SELECT, INSERT, DELETE),
        PURGE: _on(SELECT, INSERT, DELETE),
    },
    # --- the owner's alone ------------------------------------------------------------------------
    "brain_instance": {},
    "schema_migrations": {},
}
# ``USAGE`` allows the next number; nobody may set one back.
SEQUENCES: Final[Mapping[str, tuple[Role, ...]]] = {
    "asset_changes_seq_seq": (),  # an identity column needs no right on it
    "search_index_writes_seq": (WORKER, OPERATOR, PURGE),
}
# The first two are called by the constraints of a credential's binding, as the role that writes it.
FUNCTIONS: Final[Mapping[str, tuple[Role, ...]]] = {
    "secret_names_are_names(text[])": (CONSOLE, OPERATOR),
    "secret_names_are_distinct(text[])": (CONSOLE, OPERATOR),
    "permission_evidence_refuse_update()": (),  # a trigger's: nobody calls it
}
NAMES: Final[Mapping[str, frozenset[str]]] = {
    "table": frozenset(TABLES),
    "sequence": frozenset(SEQUENCES),
    "function": frozenset(FUNCTIONS),
}


@dataclass(frozen=True)
class Right:
    """One right on the schema (``kind`` ``schema``, no name) or an object in it."""

    kind: str
    name: str
    column: str | None
    privilege: str

    def __str__(self) -> str:
        column = "" if self.column is None else f" ({self.column})"
        return f"{self.privilege}{column} on {self.kind} {self.name}".rstrip()


def rights(role: Role) -> frozenset[Right]:
    """Every right of ``role``, one for each column that is named."""
    found = {Right("schema", "", None, "USAGE")}
    for table, held in TABLES.items():
        for privilege, columns in held.get(role, {}).items():
            named = [None] if columns == EVERY else columns
            found |= {Right("table", table, column, privilege) for column in named}
    for sequence, roles in SEQUENCES.items():
        if role in roles:
            found.add(Right("sequence", sequence, None, "USAGE"))
    for function, roles in FUNCTIONS.items():
        if role in roles:
            found.add(Right("function", function, None, "EXECUTE"))
    return frozenset(found)
