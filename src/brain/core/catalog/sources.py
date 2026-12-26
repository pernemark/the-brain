"""Sources and their collections (spec D1: every item names its source instance).

``config`` holds no secrets: what its keys may be is ``source_config_policy``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from brain.core import text_policy
from brain.core.catalog import source_config_policy, text_checks
from brain.core.catalog.errors import CatalogError, InvalidInput, SourceConflict, SourceRemoved
from brain.core.principals import is_name

_COLUMNS = (
    "id, connector_type, name, config, schedule, reconcile_schedule, "
    "enabled, created_at, updated_at, removed_at, unconfirmed"
)
# Each change has a later time than the one before, also two in one transaction, two that began in
# the other order, and one after the clock was put back: ``source_state``, which a person was shown,
# tells two changes apart by it (``docs/work/M13-41.md`` decision 8).
LATER = "greatest(now(), sources.updated_at + interval '1 microsecond')"


@dataclass(frozen=True)
class Source:
    id: UUID
    connector_type: str
    name: str
    config: dict[str, Any]
    schedule: str | None
    reconcile_schedule: str | None
    enabled: bool
    created_at: datetime
    updated_at: datetime
    removed_at: datetime | None = None  # set: disabled, and never revived (`source_removal`)
    unconfirmed: bool = False  # true: no person has confirmed the settings (`source_confirmation`)

    def __repr__(self) -> str:
        return f"<Source {self.id}>"  # config and name stay out of logs


@dataclass(frozen=True)
class SourceState:
    """A source without its settings and its name (:func:`lock_state`)."""

    id: UUID
    connector_type: str
    enabled: bool
    removed_at: datetime | None


@dataclass(frozen=True)
class Scheduled:
    """What the scheduler reads of a source (:func:`list_scheduled`)."""

    id: UUID
    connector_type: str
    schedule: str | None
    reconcile_schedule: str | None


@dataclass(frozen=True)
class Collection:
    id: UUID
    source_id: UUID
    external_id: str
    name: str


def _source(row: tuple[Any, ...]) -> Source:
    return Source(*row)


async def upsert(
    conn: psycopg.AsyncConnection[Any],
    *,
    name: str,
    connector_type: str,
    config: dict[str, Any] | None = None,
    schedule: str | None = None,
    reconcile_schedule: str | None = None,
    enabled: bool = True,
    unconfirmed: bool = False,
) -> Source:
    """Create the source named ``name``, or update its settings; the connector type is fixed.

    Applying the same call again changes nothing but ``updated_at``. A different connector type for
    an existing name raises :class:`SourceConflict`, and the name of a removed source
    :class:`SourceRemoved` (with any connector type); both change nothing.

    ``unconfirmed`` is for a new source that no person adds (``docs/work/M13-17.md`` decision 4).
    A row that is there keeps its mark, whatever is given. With it a row whose settings a person has
    confirmed is not written: :class:`SourceConflict`.
    """
    if not name.strip():
        raise InvalidInput("source name must not be blank")
    # The grammar of the connector registry and of `BRAIN_PERMISSION_FRESHNESS__<type>`: a source
    # stored as `Wiki` or ` wiki` could never match its type's freshness override and would
    # silently get the default window (M03-2 Security note 5).
    if not is_name(connector_type):
        raise InvalidInput("connector type must match [a-z][a-z0-9-]{0,31}")
    stored = {} if config is None else config
    source_config_policy.check_config(stored)
    async with conn.transaction():
        cursor = await conn.execute(
            f"INSERT INTO sources (name, connector_type, config, schedule, reconcile_schedule, "
            f"enabled, unconfirmed) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            f"ON CONFLICT (name) DO UPDATE SET config = EXCLUDED.config, "
            f"schedule = EXCLUDED.schedule, reconcile_schedule = EXCLUDED.reconcile_schedule, "
            f"enabled = EXCLUDED.enabled, updated_at = {LATER} "
            f"WHERE sources.connector_type = EXCLUDED.connector_type "
            f"AND sources.removed_at IS NULL "
            f"AND (sources.unconfirmed OR NOT EXCLUDED.unconfirmed) RETURNING {_COLUMNS}",
            (
                name,
                connector_type,
                Jsonb(stored),
                schedule,
                reconcile_schedule,
                enabled,
                unconfirmed,
            ),
        )
        row = await cursor.fetchone()
        if row is None:  # refused, and the row is locked until the end: which refusal it was
            held = await get_by_name(conn, name)
            if held is not None and held.removed_at is not None:
                raise SourceRemoved("the source with this name was removed")
            if held is not None and held.connector_type == connector_type:
                raise SourceConflict("a person has confirmed the source with this name")
    if row is None:
        raise SourceConflict("a source with this name has another connector type")
    return _source(row)


async def get(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> Source | None:
    cursor = await conn.execute(f"SELECT {_COLUMNS} FROM sources WHERE id = %s", (source_id,))
    row = await cursor.fetchone()
    return None if row is None else _source(row)


async def get_by_name(conn: psycopg.AsyncConnection[Any], name: str) -> Source | None:
    cursor = await conn.execute(f"SELECT {_COLUMNS} FROM sources WHERE name = %s", (name,))
    row = await cursor.fetchone()
    return None if row is None else _source(row)


async def id_by_name(conn: psycopg.AsyncConnection[Any], name: str) -> UUID | None:
    """The id alone, of a removed source too: a source whose settings cannot be read is found by
    its name like any other (``docs/work/M13-35.md`` decision 2)."""
    cursor = await conn.execute("SELECT id FROM sources WHERE name = %s", (name,))
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def lock_live(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> Source:
    """The source, its row locked (``FOR NO KEY UPDATE``) until the caller's transaction ends.

    While it is held, no removal, ``upsert`` or ``bind`` of the source proceeds, so what the caller
    writes for a live source (a credential file) is never written after its removal. Outside a
    transaction the lock would end at once: that is an error. :class:`InvalidInput` for an unknown
    id, :class:`SourceRemoved` for a removed source.
    """
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CatalogError("a source is locked only inside a transaction")
    cursor = await conn.execute(
        f"SELECT {_COLUMNS} FROM sources WHERE id = %s FOR NO KEY UPDATE", (source_id,)
    )
    row = await cursor.fetchone()
    if row is None:
        raise InvalidInput("the source does not exist")
    source = _source(row)
    if source.removed_at is not None:
        raise SourceRemoved("the source was removed")
    return source


async def lock_state(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> SourceState | None:
    """The source, its row locked as by :func:`lock_live`; a removed one too, and None for an
    unknown id. ``config`` is not selected: a row whose settings cannot be read, which only SQL can
    write, is locked and switched off like any other (``docs/work/M13-7.md`` decision 12)."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CatalogError("a source is locked only inside a transaction")
    cursor = await conn.execute(
        "SELECT id, connector_type, enabled, removed_at FROM sources WHERE id = %s "
        "FOR NO KEY UPDATE",
        (source_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else SourceState(*row)


async def disable(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Switch a live source off; True when it was on. The stored settings are neither read nor
    checked, so a source whose row the writer would refuse can be switched off too. False, writing
    nothing, for a source that is off or removed and for an unknown id."""
    cursor = await conn.execute(
        f"UPDATE sources SET enabled = false, updated_at = {LATER} "
        "WHERE id = %s AND enabled AND removed_at IS NULL",
        (source_id,),
    )
    return cursor.rowcount == 1


async def disable_every(conn: psycopg.AsyncConnection[Any]) -> list[tuple[str, SourceState]]:
    """Switch every source off, for a database that a restore brought back
    (``docs/work/M12-84.md`` decision 3): the name and the state, before, of each that was on, in
    the order of the ids. The rows are locked in that order, and no settings are read. **Each row
    gets a new ``updated_at``,** one that is off or removed too: a request that was confirmed before
    then finds the source changed since."""
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise CatalogError("a source is locked only inside a transaction")
    cursor = await conn.execute(
        "SELECT name, id, connector_type, enabled, removed_at FROM sources ORDER BY id "
        "FOR NO KEY UPDATE"
    )
    held = [(row[0], SourceState(*row[1:])) for row in await cursor.fetchall()]
    await conn.execute(f"UPDATE sources SET enabled = false, updated_at = {LATER}")
    return [(name, state) for name, state in held if state.enabled]


async def list_scheduled(conn: psycopg.AsyncConnection[Any]) -> list[Scheduled]:
    """Every enabled source, by name; no settings or times, so an unreadable one fails nothing."""
    cursor = await conn.execute(
        "SELECT id, connector_type, schedule, reconcile_schedule FROM sources "
        "WHERE enabled ORDER BY name"
    )
    return [Scheduled(*row) for row in await cursor.fetchall()]


async def upsert_collection(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    name: str | None = None,
) -> Collection:
    """Create the collection ``(source_id, external_id)`` or update its name; idempotent.

    ``name=None`` keeps a stored name and names a new collection by its external id (a sync's
    change carries the collection's id but not its name; ``discover`` reports the name).
    """
    text_checks.check(
        (external_id, text_policy.MAX_KEY_BYTES, False),
        (name, text_policy.MAX_TITLE_BYTES, True),
    )
    if not external_id.strip():
        raise InvalidInput("collection external id must not be blank")
    async with conn.transaction():
        cursor = await conn.execute(
            "INSERT INTO collections (source_id, external_id, name) VALUES (%s, %s, %s) "
            "ON CONFLICT (source_id, external_id) DO UPDATE SET "
            "name = coalesce(%s, collections.name) "
            "RETURNING id, source_id, external_id, name",
            (source_id, external_id, external_id if name is None else name, name),
        )
        row = await cursor.fetchone()
    assert row is not None  # an upsert always returns its row
    return Collection(*row)
