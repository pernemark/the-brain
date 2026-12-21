"""Raw permission evidence, as a connector reported it (spec D5, ADR 0003 rule 2).

This is the only module in ``brain.core`` that names the evidence table. It stores what it is
given and moves ``assets.current_evidence_id``; it never interprets a principal. Who may see content
is decided only in ``brain.permissions``, from this evidence. Unknown evidence means no access:
a NULL ``current_evidence_id``, a status of ``unknown`` or ``error``, and a ``known`` status with no
principals all read as no access. Nothing here grants anything.

Nothing in this module logs, and no error message carries a principal or a database row.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import CatalogError, InvalidInput, UnknownAsset
from brain.core.exact_types import is_exactly
from brain.core.principals import RESERVED_NAMESPACES, InvalidPrincipal, parse_principal
from brain.core.utc_times import to_utc

STATUSES = ("known", "unknown", "error")


@dataclass(frozen=True)
class RecordedEvidence:
    """``is_current`` is False when a newer read of the asset's evidence already applies."""

    id: UUID
    is_current: bool


def validated_principals(principals: Collection[str]) -> list[str]:
    """The single hook for the principal rules (``brain.core.principals.parse_principal``).

    Every principal must parse; one that does not raises :class:`InvalidInput` (fixed text, the
    ``InvalidPrincipal`` dropped with ``from None``) and nothing is written. A principal in a
    platform namespace (``service``, ``user``) is refused too: evidence comes from connectors,
    which may never report one. Nothing is rewritten or interpreted: the strings are stored as
    given, and a valid principal is already in its canonical form.
    """
    # Exactly a frozenset, set, tuple or list, by identity (never an ABC `isinstance`, never a
    # subclass): the object is iterated here, so its own `__iter__` must not be code of a caller.
    if not is_exactly(principals, frozenset, set, tuple, list):
        raise InvalidInput("principals must be a collection of strings")
    checked: list[str] = []
    for value in principals:
        try:
            principal = parse_principal(value)
        except InvalidPrincipal:
            raise InvalidInput("a principal is invalid") from None
        if principal.namespace in RESERVED_NAMESPACES and not principal.is_public:
            raise InvalidInput("a principal is in a reserved namespace")
        checked.append(principal.value)
    return checked


def _checked_read_at(read_at: datetime) -> datetime:
    # A new stdlib UTC datetime (`to_utc`): never the caller's tzinfo, whose code could raise or
    # shift the time after this check, and a `datetime` subclass could fake the comparison.
    normalised = to_utc(read_at)
    if normalised is None:
        raise InvalidInput("read_at must be timezone-aware")
    if normalised > datetime.now(UTC):
        raise InvalidInput("read_at must not be in the future")
    return normalised


async def record(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    status: str,
    principals: Collection[str],
    read_at: datetime,
) -> RecordedEvidence:
    """Store one read of an asset's permissions and make it the asset's current evidence.

    The row and the pointer change in one transaction. A read older than the one already current
    is stored but does not become current, so a late, stale report cannot undo a newer one
    (for example a revocation). Principals other than ``known`` evidence must be empty.
    """
    if type(status) is not str or status not in STATUSES:  # exact str: no foreign __eq__
        raise InvalidInput("unknown evidence status")
    stored = validated_principals(principals)
    if status != "known" and stored:
        raise InvalidInput("principals are only stored with status known")
    read_at = _checked_read_at(read_at)
    try:
        async with conn.transaction():
            # Lock the asset first, then read the current evidence in a second statement: a join
            # under FOR UPDATE would keep the evidence row from before a concurrent writer's commit.
            cursor = await conn.execute(
                "SELECT current_evidence_id FROM assets WHERE id = %s FOR UPDATE", (asset_id,)
            )
            locked = await cursor.fetchone()
            if locked is None:
                raise UnknownAsset("unknown asset")
            current_read_at = None
            if locked[0] is not None:
                cursor = await conn.execute(
                    "SELECT read_at FROM permission_evidence WHERE id = %s", (locked[0],)
                )
                current = await cursor.fetchone()
                current_read_at = None if current is None else current[0]
            cursor = await conn.execute(
                "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (asset_id, status, stored, read_at),
            )
            row = await cursor.fetchone()
            assert row is not None
            evidence_id = UUID(str(row[0]))
            is_current = current_read_at is None or read_at >= current_read_at
            if is_current:
                await conn.execute(
                    "UPDATE assets SET current_evidence_id = %s WHERE id = %s",
                    (evidence_id, asset_id),
                )
    except psycopg.errors.IntegrityError:
        # The driver's text echoes the failing row, principals included: say nothing of it.
        raise CatalogError("the database rejected the evidence") from None
    return RecordedEvidence(evidence_id, is_current)
