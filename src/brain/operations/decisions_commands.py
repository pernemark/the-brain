"""The three subcommands of ``python -m brain.operations.decisions``, over a connection in
autocommit mode (``docs/work/M12-84.md`` decisions 1 to 3, ``docs/work/M12-97.md``).

:func:`read` reads all of it in one snapshot and writes nothing. The settings are those that the
console shows, without the values under a key that names a credential; one that somebody put where
no key says so is not found. A source whose settings cannot be
read is ``unreadable``, and the others are read all the same. Of a removed source the settings and
the approval are left out, since nothing but its removal is to be done again.

:func:`sources_off` is one transaction: first the rows of the sources, then the requests, the order
in which everybody else takes the two.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import psycopg

from brain.core import operator_requests, service_identities
from brain.core.catalog import secret_bindings, source_overview, sources
from brain.core.catalog.source_overview import SourceOverview
from brain.core.secret_binding_policy import Binding, config_digest
from brain.operations import decisions_calc, decisions_origin_calc
from brain.operations.console_settings_policy import shown_settings
from brain.operations.decisions_calc import (
    Approval,
    CollectionKey,
    Decisions,
    Difference,
    SavedIdentity,
    SavedSource,
)
from brain.operations.decisions_file_calc import too_deep
from brain.operations.decisions_origin_calc import Made
from brain.operations.onboard import audit
from brain.operations.read_snapshot import MAX_TIMEOUT_SECONDS, read_snapshot
from brain.operations.write_transaction import write_transaction
from brain.permissions import collection_states

Conn = psycopg.AsyncConnection[Any]

WAIT_SECONDS: Final = 30
"""For each statement of :func:`sources_off`, a wait for a lock included."""


_PLACE: Final = (
    b"SELECT d.oid, c.oid, c.relfilenode FROM pg_catalog.pg_database d, pg_catalog.pg_class c "
    b"WHERE d.datname = pg_catalog.current_database() AND c.oid = 'sources'::regclass"
)
_IDENTIFIER: Final = b"SELECT system_identifier::text FROM pg_catalog.pg_control_system()"
_RECOVERY: Final = b"SELECT pg_catalog.pg_is_in_recovery()"
_STARTED: Final = b"SELECT pg_catalog.pg_postmaster_start_time()"
# Its name begins with the timeline, in eight hexadecimal digits. The control file still has the old
# one until the first checkpoint after a promotion.
_WAL_FILE: Final = (
    b"SELECT pg_catalog.pg_walfile_name(pg_catalog.pg_current_wal_insert_lsn())"  # not in recovery
)


class StillInUse(Exception):
    """A lock did not come in time. Nothing was changed."""


@dataclass(frozen=True, repr=False)
class SwitchedOff:
    """The names of the sources that were on, and how many requests were taken out of the queue."""

    names: list[str]
    requests: int


def _derived(
    connector_type: str, config: dict[str, Any], schedule: str | None, reconcile: str | None
) -> tuple[str, dict[str, Any]]:
    """The digest and the settings; a failure makes this one source ``unreadable``."""
    del schedule, reconcile
    if too_deep(config):
        raise ValueError
    return config_digest(connector_type, config), config


def _saved(source: SourceOverview, binding: Binding | None) -> SavedSource:
    removed = source.state == source_overview.REMOVED
    state = decisions_calc.REMOVED if removed else decisions_calc.OFF
    if source.state == source_overview.ON:
        state = decisions_calc.ON
    digest, config = (None, None) if source.derived is None else source.derived
    approval = None
    if binding is not None and not removed:
        approval = Approval(tuple(binding.names), binding.config_digest)
    return SavedSource(
        id=source.id,
        name=source.name,
        connector_type=source.connector_type,
        state=state,
        schedule=source.schedule,
        reconcile_schedule=source.reconcile_schedule,
        approval=approval,
        unreadable=source.unreadable,
        digest=digest,
        settings=None if config is None else shown_settings(config, source.id),
    )


async def _collections(conn: Conn, source_name: str) -> list[collection_states.CollectionState]:
    found: list[collection_states.CollectionState] = []
    after = None
    while True:
        page = await collection_states.list_for_source(
            conn, source_name, after=after, limit=collection_states.MAX_LIMIT
        )
        found += page
        if len(page) < collection_states.MAX_LIMIT:
            return found
        after = page[-1].external_id


async def _asked(conn: Conn, query: bytes) -> tuple[Any, ...] | None:
    """The one row, or None when the server refuses: a right that was taken away, or a function
    that this platform does not have. The snapshot goes on."""
    try:
        async with conn.transaction():
            return await (await conn.execute(query)).fetchone()
    except psycopg.DatabaseError:
        if conn.closed:
            raise
        return None


async def _made(conn: Conn) -> Made:
    """Whether it follows another one is asked first: a replica that is promoted meanwhile was one
    when the snapshot was taken."""
    (in_recovery,) = await _asked(conn, _RECOVERY) or (None,)
    asked = await _asked(conn, _WAL_FILE) if in_recovery is False else None
    (wal_file,) = asked or (None,)
    (identifier,) = await _asked(conn, _IDENTIFIER) or (None,)
    (started,) = await _asked(conn, _STARTED) or (None,)
    database, table, table_file = await _asked(conn, _PLACE) or (None, None, None)
    row = await (await conn.execute(b"SELECT now()")).fetchone()
    assert row is not None
    return Made(
        at=row[0],
        identifier=identifier,
        timeline=None if wal_file is None else int(wal_file[:8], 16),
        database=database,
        table=table,
        table_file=table_file,
        in_recovery=in_recovery,
        started=started,
    )


async def read(conn: Conn) -> tuple[Decisions, frozenset[CollectionKey]]:
    """What people decided and where, and every collection there is, retired or not."""
    async with read_snapshot(conn, timeout_seconds=MAX_TIMEOUT_SECONDS):
        made = await _made(conn)
        listed = await source_overview.overview(
            conn, settings_named=None, include_removed=True, derive=_derived
        )
        bindings = await secret_bindings.list_all(conn)
        collections = [each for one in listed for each in await _collections(conn, one.name)]
        identities = await service_identities.every(conn)
    return Decisions(
        sources=[_saved(source, bindings.get(source.id)) for source in listed],
        retired=frozenset(
            (each.source_id, each.external_id) for each in collections if each.retired_at
        ),
        identities=[
            SavedIdentity(each.name, each.enabled, each.principals, each.sources)
            for each in identities
        ],
        made=made,
    ), frozenset((each.source_id, each.external_id) for each in collections)


async def compare(conn: Conn, was: Decisions) -> tuple[dict[str, str | None], list[Difference]]:
    """What the file counts for, and the differences."""
    now, there = await read(conn)
    assert now.made is not None
    first = decisions_origin_calc.row(was.made, now.made)
    return first, decisions_calc.compare(was, now, there)


async def sources_off(conn: Conn) -> SwitchedOff:
    """Switch every source off and take every queued request out of the queue. The settings are not
    read, so a source whose settings cannot be read is switched off too. :class:`StillInUse` when
    somebody holds a row for longer than :data:`WAIT_SECONDS`."""
    done = None
    try:
        async with write_transaction(conn, timeout_seconds=WAIT_SECONDS):
            were_on = await sources.disable_every(conn)
            requests = await operator_requests.abandon_queued(conn)
        done = SwitchedOff(sorted(name for name, _ in were_on), requests)
    except psycopg.errors.QueryCanceled:
        pass
    if done is None:
        raise StillInUse
    for _, state in were_on:
        audit("source disabled", state)
    return done
