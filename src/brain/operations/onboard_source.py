"""How onboarding refuses, and how it reaches the one source a command names
(``docs/work/M12-8.md`` decisions 7, 8 and 12).

A source is named by its exact name (the command) or its id (the console, M13-6). :func:`locked`
takes the row lock every write of onboarding holds. :func:`load` reads a source and its binding in
one snapshot, as ``engine_source.load_source`` does for a job, but for a disabled source too.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.catalog import secret_bindings, sources
from brain.core.catalog.errors import InvalidInput, SourceConflict, SourceRemoved
from brain.core.catalog.sources import Source
from brain.core.engine_source import Loaded

Conn = psycopg.AsyncConnection[Any]
Ref = str | UUID

INVALID: Final = "invalid"
NOT_FOUND: Final = "not_found"
NAME_TAKEN: Final = "name_taken"
OTHER_TYPE: Final = "other_type"
REMOVED: Final = "removed"
NOT_READY: Final = "not_ready"
UNCONFIRMED: Final = "unconfirmed"  # only a command gives it: the console always sends the digest

_SNAPSHOT: Final = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


class Refused(Exception):
    """The operation was refused and nothing was written.

    ``code`` is one of the fixed codes above. ``str()`` is fixed text for the operator; it may
    hold a key path of the configuration, or a secret *name* the operator wrote, so it goes to the
    operator only, never to a log. ``field`` is the part of the definition that is wrong (``name``,
    ``connector_type``, ``schedule``, ``reconcile_schedule``, ``config``) or None.
    """

    def __init__(
        self, code: str, text: str, *, field: str | None = None, source_id: UUID | None = None
    ) -> None:
        super().__init__(text)
        self.code = code
        self.field = field
        self.source_id = source_id


@contextmanager
def catalog_refusals(source_id: UUID | None = None, field: str | None = None) -> Iterator[None]:
    """The catalog's own refusals (fixed text, unchanged) as :class:`Refused`."""
    try:
        yield
    except SourceRemoved as error:
        raise Refused(REMOVED, str(error), source_id=source_id) from None
    except SourceConflict as error:
        raise Refused(OTHER_TYPE, str(error), field="connector_type", source_id=source_id) from None
    except InvalidInput as error:
        raise Refused(INVALID, str(error), field=field, source_id=source_id) from None


async def find(conn: Conn, ref: Ref) -> Source:
    """The source ``ref`` names, a removed one too, or :class:`Refused` (``not_found``)."""
    if isinstance(ref, UUID):
        row = await sources.get(conn, ref)
    else:
        row = await sources.get_by_name(conn, ref)
    if row is None:
        raise Refused(NOT_FOUND, "unknown source")
    return row


def live(row: Source) -> Source:
    """``row``, or :class:`Refused` (``removed``): nothing changes or reads a removed source."""
    if row.removed_at is not None:
        raise Refused(REMOVED, "the source was removed", source_id=row.id)
    return row


async def locked(conn: Conn, ref: Ref) -> Source:
    """The live source ``ref`` names, its row locked until the caller's transaction ends and read
    under that lock (``sources.lock_live``). A row keeps its id and its name for good."""
    row = await find(conn, ref)
    with catalog_refusals(row.id):
        return await sources.lock_live(conn, row.id)


@asynccontextmanager
async def snapshot(conn: Conn, ref: Ref) -> AsyncIterator[Loaded]:
    """The source ``ref`` names and its binding, in one read-only snapshot, which lasts as long as
    the block: the binding is the one stored with this configuration. ``conn`` must not be in a
    transaction."""
    async with conn.transaction():
        await conn.execute(_SNAPSHOT)
        row = await find(conn, ref)
        yield Loaded(row, await secret_bindings.get(conn, row.id))


async def load(conn: Conn, ref: Ref) -> Loaded:
    """The source and its binding from a :func:`snapshot` of their own."""
    async with snapshot(conn, ref) as loaded:
        return loaded
