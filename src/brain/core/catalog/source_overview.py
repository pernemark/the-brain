"""Every source with its state and latest runs, for operator code (``docs/work/M13-4.md``).

This shows the names and state of all sources, whatever the caller may see, so only the operator's
path imports it (``brain.operations``, and ``brain.testing``; an architecture rule enforces it).
It returns no configuration, unless the caller's own function gives it back (:data:`Derive`), no
count, nothing of a job or a checkpoint, and nothing about assets. A ``repr`` shows a source id at
most.

All functions run on the caller's connection and write nothing. The caller supplies one
``REPEATABLE READ`` transaction: :func:`overview` makes several queries, and only a snapshot makes
their answers agree.

A row whose settings Python cannot represent (a number of over 4 300 digits, or one that becomes
infinity), which only SQL can write, is contained (``docs/work/M13-7.md`` decision 12): the settings
are read as text and parsed row by row, and such a source is listed as ``unreadable``.

**What is read** (``docs/work/M13-28.md`` decision 6): of all sources, the settings of those that
are not removed, each parsed once and let go before the next; of one source asked for by its id,
its own alone. :func:`states`, for who needs no more than the state, does not read them at all.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.secret_bindings import Bound, approved_at, get_bound, list_bound
from brain.core.catalog.source_run_calc import Latest, Run, newest, run_of
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import (
    OUTDATED,
    binding_state,
    config_digest,
    effective_names,
)

__all__ = [
    "Run",
    "SourceOverview",
    "SourceState",
    "last_runs",
    "overview",
    "recent_runs",
    "states",
]

DRAFT = "draft"
ON = "on"
OFF = "off"
REMOVED = "removed"
SYNC_KINDS = ("backfill", "incremental")
RECONCILE_KINDS = ("reconcile",)
MAX_RUNS = 100

Derive = Callable[[str, dict[str, Any], str | None, str | None], Any]
"""What a caller makes of a source's type, parsed settings and two schedules (:func:`overview`)."""

# The one source with the id, or every one.
_WANTED = "(%(removed)s OR s.removed_at IS NULL) AND (%(id)s::uuid IS NULL OR s.id = %(id)s::uuid)"
# The settings of a removed source are not read for a list: null.
_SOURCES = (
    "SELECT s.id, s.name, s.connector_type, s.schedule, s.reconcile_schedule, s.enabled, "
    "s.removed_at, s.unconfirmed, s.updated_at, CASE WHEN s.removed_at IS NULL "
    "OR %(id)s::uuid IS NOT NULL THEN s.config::text END "
    f"FROM sources AS s WHERE {_WANTED} ORDER BY s.name"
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
    f"WHERE {_WANTED}"
)
# In the order of `_SOURCES`. The settings are not named: they can be large, or unreadable.
_STATES = (
    "SELECT s.id, s.name, s.enabled, s.removed_at, "
    "EXISTS (SELECT 1 FROM sync_runs AS r WHERE r.source_id = s.id) FROM sources AS s "
    f"WHERE {_WANTED} ORDER BY s.name"
)
_RECENT = (
    "SELECT kind, status, started_at, finished_at, counts->>'error_class' FROM sync_runs "
    "WHERE source_id = %s ORDER BY started_at DESC, id DESC LIMIT %s"
)


@dataclass(frozen=True, repr=False)
class SourceOverview:
    """One source. ``binding_state`` is ``none``, ``outdated``, ``partial`` or None (every secret
    name the configuration references is usable, or it references none). "Latest" is by start.

    ``unreadable``: the stored settings cannot be parsed or have no digest. Which secrets they name
    is then not known: ``secret_names`` is empty and ``binding_state`` is ``outdated``. A reader
    must not take that for a source that needs no secret. A removed source of a list, whose settings
    are not read, has the same two values and is not ``unreadable``. ``derived`` is what the
    caller's own function made of the settings; None when it was not called. ``unconfirmed``: no
    person has confirmed the settings yet (``source_confirmation``). ``updated_at`` and
    ``approved_at`` (``secret_bindings.approved_at``) are what ``source_state`` is made of
    (``docs/work/M13-40.md`` decision 1). ``approved_names``: the names that the stored approval
    holds, sorted, whether or not it is for the settings of now (``docs/work/M13-45.md``)."""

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
    updated_at: datetime
    approved_at: datetime | None
    approved_names: tuple[str, ...]
    unconfirmed: bool = False
    unreadable: bool = False
    derived: Any = None

    def __repr__(self) -> str:
        return f"<SourceOverview {self.id}>"


def state_of(enabled: bool, removed_at: datetime | None, has_run: bool) -> str:
    """The state that the operator sees, from the row and whether it has a run."""
    if removed_at is not None:
        return REMOVED
    if enabled:
        return ON
    return OFF if has_run else DRAFT


def _told(
    row: tuple[Any, ...], bound: Bound | None, settings_named: str | None, derive: Derive | None
) -> dict[str, Any]:
    """The fields of :class:`SourceOverview` that come from the settings, as PostgreSQL writes
    them. Any failure is that of this one row, and its text could hold a value: it ends here."""
    unknown = {
        "secret_names": (),
        "binding_state": OUTDATED,
        "approved_at": approved_at(bound, None),
        "approved_names": () if bound is None else tuple(sorted(bound.binding.names)),
    }
    _, _, connector_type, schedule, reconcile, *_, stored = row
    if stored is None:  # not read
        return unknown
    try:
        config = json.loads(stored)
        names = referenced_secrets(config)
        digest = config_digest(connector_type, config)
        binding = None if bound is None else bound.binding
        effective = effective_names(names, binding, digest, settings_named)
        return {
            **unknown,
            "secret_names": tuple(sorted(names)),
            "binding_state": binding_state(names, binding, digest, effective),
            "approved_at": approved_at(bound, digest),
            "derived": derive and derive(connector_type, config, schedule, reconcile),
        }
    except Exception:
        return {**unknown, "unreadable": True}


async def _bindings(
    conn: psycopg.AsyncConnection[Any], source_id: UUID | None
) -> Mapping[UUID, Bound]:
    if source_id is None:
        return await list_bound(conn)
    found = await get_bound(conn, source_id)
    return {} if found is None else {source_id: found}


async def _latest_runs(
    conn: psycopg.AsyncConnection[Any], wanted: Mapping[str, object]
) -> dict[tuple[UUID, str], Latest]:
    cursor = await conn.execute(_LATEST, wanted)
    return {
        (row[0], row[1]): Latest(run_of(*row[1:6]), None if row[6] is None else (row[6], row[7]))
        for row in await cursor.fetchall()
    }


def _of_kinds(
    latest: Mapping[tuple[UUID, str], Latest], source_id: UUID, kinds: tuple[str, ...]
) -> tuple[Run | None, datetime | None]:
    return newest(latest[source_id, kind] for kind in kinds if (source_id, kind) in latest)


async def last_runs(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> tuple[Run | None, Run | None]:
    """The latest sync and the latest reconcile of one source, as :func:`overview` has them. One
    statement, which reads no settings."""
    latest = await _latest_runs(conn, {"removed": True, "id": source_id})
    sync, _ = _of_kinds(latest, source_id, SYNC_KINDS)
    check, _ = _of_kinds(latest, source_id, RECONCILE_KINDS)
    return sync, check


async def overview(
    conn: psycopg.AsyncConnection[Any],
    *,
    settings_named: str | None,
    include_removed: bool = False,
    source_id: UUID | None = None,
    derive: Derive | None = None,
) -> list[SourceOverview]:
    """Every source by name, the removed ones only when asked for; or the one with ``source_id``,
    for which nothing of any other source is read.

    ``settings_named`` is the platform secret a setting names (``BRAIN_EMBEDDINGS_CREDENTIAL_REF``),
    which no source may read; it has no default, so a caller states it. The state is ``removed``;
    else ``on`` when enabled; else ``draft`` when the source has no run; else ``off``. ``derive`` is
    called once for each source whose settings were read, and its result is ``derived``; when it
    fails, that source is ``unreadable``.
    """
    wanted = {"removed": include_removed, "id": source_id}
    cursor = await conn.execute(_SOURCES, wanted)
    rows = await cursor.fetchall()
    bindings = await _bindings(conn, source_id)
    latest = await _latest_runs(conn, wanted)
    found: list[SourceOverview] = []
    for row in rows:
        each, name, connector_type, schedule, reconcile, enabled, removed_at, *marks, _ = row
        unconfirmed, updated_at = marks
        sync, sync_success = _of_kinds(latest, each, SYNC_KINDS)
        check, check_success = _of_kinds(latest, each, RECONCILE_KINDS)
        found.append(
            SourceOverview(
                id=each,
                name=name,
                connector_type=connector_type,
                schedule=schedule,
                reconcile_schedule=reconcile,
                state=state_of(enabled, removed_at, sync is not None or check is not None),
                removed_at=removed_at,
                last_sync=sync,
                last_reconcile=check,
                last_sync_success_at=sync_success,
                last_reconcile_success_at=check_success,
                updated_at=updated_at,
                unconfirmed=unconfirmed,
                **_told(row, bindings.get(each), settings_named, derive),
            )
        )
    return found


@dataclass(frozen=True, repr=False)
class SourceState:
    """A source with nothing but its name and state, as :class:`SourceOverview` has them."""

    id: UUID
    name: str
    state: str

    def __repr__(self) -> str:
        return f"<SourceState {self.id}>"


async def states(
    conn: psycopg.AsyncConnection[Any],
    *,
    source_id: UUID | None = None,
    include_removed: bool = False,
) -> list[SourceState]:
    """Every source, or the one with the id, in the order of :func:`overview`, the removed ones
    only when asked for. One statement, which reads no settings."""
    cursor = await conn.execute(_STATES, {"removed": include_removed, "id": source_id})
    return [
        SourceState(row[0], row[1], state_of(row[2], row[3], row[4]))
        for row in await cursor.fetchall()
    ]


async def recent_runs(conn: psycopg.AsyncConnection[Any], source_id: UUID, limit: int) -> list[Run]:
    """The newest ``limit`` (1 to 100) runs of the source, newest start first; empty for an unknown
    id."""
    if type(limit) is not int or not 1 <= limit <= MAX_RUNS:
        raise InvalidInput("the number of runs must be from 1 to 100")
    cursor = await conn.execute(_RECENT, (source_id, limit))
    return [run_of(*row) for row in await cursor.fetchall()]
