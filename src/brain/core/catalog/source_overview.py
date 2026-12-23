"""Every source with its state and latest runs, for operator code (``docs/work/M13-4.md``).

This shows the names and state of all sources, whatever the caller may see, so only the operator's
path imports it (``brain.operations``, and ``brain.testing``; an architecture rule enforces it).
It returns no configuration, no count, nothing of a job or a checkpoint, and nothing about assets.
A ``repr`` shows a source id at most.

Both functions run on the caller's connection and write nothing. The caller supplies one
``REPEATABLE READ`` transaction: :func:`overview` makes several queries, and only a snapshot makes
their answers agree.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.secret_bindings import list_all
from brain.core.connector_source import referenced_secrets
from brain.core.engine_reasons import is_class_name
from brain.core.secret_binding_policy import (
    Binding,
    binding_state,
    config_digest,
    effective_names,
)

__all__ = ["Run", "SourceOverview", "overview", "recent_runs"]

DRAFT = "draft"
ON = "on"
OFF = "off"
REMOVED = "removed"
SYNC_KINDS = ("backfill", "incremental")
RECONCILE_KINDS = ("reconcile",)
MAX_RUNS = 100
UNNAMED_ERROR = "Exception"  # as `engine_counts.class_name`

_SOURCES = (
    "SELECT id, name, connector_type, schedule, reconcile_schedule, enabled, removed_at, config "
    "FROM sources WHERE %s OR removed_at IS NULL ORDER BY name"
)
# One row per source and kind that has a run: the latest run, and the latest successful one. Each is
# a backward read of `sync_runs_source_kind_idx` (source_id, kind, started_at): the first stops at
# one entry, the second at the first success, so it reads every run of a kind that never succeeded.
_LATEST = (
    "SELECT s.id, latest.kind, latest.status, latest.started_at, latest.finished_at, "
    "latest.error_class, good.started_at, good.finished_at "
    "FROM sources AS s "
    "CROSS JOIN (VALUES ('backfill'), ('incremental'), ('reconcile')) AS k (kind) "
    "CROSS JOIN LATERAL (SELECT r.kind, r.status, r.started_at, r.finished_at, "
    "r.counts->>'error_class' AS error_class FROM sync_runs AS r "
    "WHERE r.source_id = s.id AND r.kind = k.kind ORDER BY r.started_at DESC LIMIT 1) AS latest "
    "LEFT JOIN LATERAL (SELECT r.started_at, r.finished_at FROM sync_runs AS r "
    "WHERE r.source_id = s.id AND r.kind = k.kind AND r.status = 'succeeded' "
    "ORDER BY r.started_at DESC LIMIT 1) AS good ON true "
    "WHERE %s OR s.removed_at IS NULL"
)
_RECENT = (
    "SELECT kind, status, started_at, finished_at, counts->>'error_class' FROM sync_runs "
    "WHERE source_id = %s ORDER BY started_at DESC, id DESC LIMIT %s"
)


@dataclass(frozen=True, repr=False)
class Run:
    """One sync or reconcile run: how it went, and the class name of its failure."""

    kind: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    error_class: str | None

    def __repr__(self) -> str:
        return "<Run>"


@dataclass(frozen=True, repr=False)
class SourceOverview:
    """One source. ``binding_state`` is ``none``, ``outdated``, ``partial`` or None (every secret
    name the configuration references is usable, or it references none). "Latest" is by start."""

    id: UUID
    name: str
    connector_type: str
    schedule: str | None
    reconcile_schedule: str | None
    state: str
    removed_at: datetime | None
    secret_names: tuple[str, ...]
    binding_state: str | None
    last_sync: Run | None
    last_reconcile: Run | None
    last_sync_success_at: datetime | None
    last_reconcile_success_at: datetime | None

    def __repr__(self) -> str:
        return f"<SourceOverview {self.id}>"


@dataclass(frozen=True, repr=False)
class _Latest:
    """The latest run of one source and kind, and when its latest successful one started, ended."""

    run: Run
    success: tuple[datetime, datetime] | None


def _run(kind: str, status: str, started: datetime, finished: datetime | None, error: Any) -> Run:
    """The stored error class is checked again: the table may hold what no engine wrote."""
    shown = error if error is None or is_class_name(error) else UNNAMED_ERROR
    return Run(kind, status, started, finished, shown)


def _newest(found: Iterable[_Latest]) -> tuple[Run | None, datetime | None]:
    """The newest run, and the end of the newest successful run, over several kinds."""
    listed = list(found)
    run = max((each.run for each in listed), key=lambda each: each.started_at, default=None)
    success = max((each.success for each in listed if each.success is not None), default=None)
    return run, None if success is None else success[1]


def _state(enabled: bool, removed_at: datetime | None, has_run: bool) -> str:
    if removed_at is not None:
        return REMOVED
    if enabled:
        return ON
    return OFF if has_run else DRAFT


def _binding_state(
    connector_type: str,
    config: dict[str, Any],
    referenced: frozenset[str],
    binding: Binding | None,
    settings_named: str | None,
) -> str | None:
    digest = config_digest(connector_type, config)
    effective = effective_names(referenced, binding, digest, settings_named)
    return binding_state(referenced, binding, digest, effective)


async def _latest_runs(
    conn: psycopg.AsyncConnection[Any], include_removed: bool
) -> dict[tuple[UUID, str], _Latest]:
    cursor = await conn.execute(_LATEST, (include_removed,))
    return {
        (row[0], row[1]): _Latest(_run(*row[1:6]), None if row[6] is None else (row[6], row[7]))
        for row in await cursor.fetchall()
    }


async def overview(
    conn: psycopg.AsyncConnection[Any],
    *,
    settings_named: str | None,
    include_removed: bool = False,
) -> list[SourceOverview]:
    """Every source by name, the removed ones only when asked for.

    ``settings_named`` is the platform secret a setting names (``BRAIN_EMBEDDINGS_CREDENTIAL_REF``),
    which no source may read; it has no default, so a caller states it. The state is ``removed``;
    else ``on`` when enabled; else ``draft`` when the source has no run; else ``off``.
    """
    cursor = await conn.execute(_SOURCES, (include_removed,))
    rows = await cursor.fetchall()
    bindings = await list_all(conn)
    latest = await _latest_runs(conn, include_removed)
    found: list[SourceOverview] = []
    for source_id, name, connector_type, schedule, reconcile, enabled, removed_at, config in rows:
        sync, sync_success = _newest(
            latest[source_id, kind] for kind in SYNC_KINDS if (source_id, kind) in latest
        )
        check, check_success = _newest(
            latest[source_id, kind] for kind in RECONCILE_KINDS if (source_id, kind) in latest
        )
        names = referenced_secrets(config)
        binding = bindings.get(source_id)
        found.append(
            SourceOverview(
                id=source_id,
                name=name,
                connector_type=connector_type,
                schedule=schedule,
                reconcile_schedule=reconcile,
                state=_state(enabled, removed_at, sync is not None or check is not None),
                removed_at=removed_at,
                secret_names=tuple(sorted(names)),
                binding_state=_binding_state(
                    connector_type, config, names, binding, settings_named
                ),
                last_sync=sync,
                last_reconcile=check,
                last_sync_success_at=sync_success,
                last_reconcile_success_at=check_success,
            )
        )
    return found


async def recent_runs(conn: psycopg.AsyncConnection[Any], source_id: UUID, limit: int) -> list[Run]:
    """The newest ``limit`` (1 to 100) runs of the source, newest start first; empty for an unknown
    id."""
    if type(limit) is not int or not 1 <= limit <= MAX_RUNS:
        raise InvalidInput("the number of runs must be from 1 to 100")
    cursor = await conn.execute(_RECENT, (source_id, limit))
    return [_run(*row) for row in await cursor.fetchall()]
