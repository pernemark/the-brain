"""The operator's per-source secret allow-list (``docs/work/M12-7.md``).

One row per source: the secret *names* the operator bound to it and the SHA-256 of the source's
configuration they were bound for (``secret_binding_policy.config_digest``). Never a value. The
row is keyed by the source id and goes with its source, so a source recreated under the same name
starts unbound.

Threat model: the author of a source's configuration may be less trusted than the operator, so the
configuration alone never decides which secret files its connector may read. Only the operator's
path writes here (:func:`bind`, :func:`unbind`: ``brain.operations``, and ``brain.testing``; the
removal of a source, ``source_removal``, unbinds it; an architecture rule enforces it); the engine
only reads (:func:`get`). A binding pins the
configuration: any change of it voids the binding until the operator binds again. What a connector
may read is referenced & bound - platform names (``secret_binding_policy.effective_names``), and
never a credential entered for another source (``docs/work/M13-2.md``). The engine reads the
binding at the start of each job, so an unbind or a configuration change takes effect at the next
job; a value already read stays read, and rotating the credential at its source is the real
revocation. This is no defence against hostile code in the worker process.

Errors are :class:`~brain.core.catalog.errors.InvalidInput` with fixed text: no secret name, no
digest.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import (
    MAX_BOUND_NAMES,
    Binding,
    config_digest,
    is_current,
    platform_secret_names,
)
from brain.core.secret_names_policy import is_secret_name
from brain.core.source_secret_names_policy import is_foreign

__all__ = [
    "Binding",
    "Bound",
    "approved_at",
    "bind",
    "bound_at",
    "get",
    "get_bound",
    "list_all",
    "list_bound",
    "unbind",
    "using",
]

_SELECT = "SELECT config_digest, secret_names FROM source_secret_bindings WHERE source_id = %s"
_SELECT_BOUND = (
    "SELECT source_id, config_digest, secret_names, bound_at FROM source_secret_bindings "
    "WHERE %(id)s::uuid IS NULL OR source_id = %(id)s::uuid"
)
_SELECT_USING = (
    "SELECT source_id, config_digest, secret_names, bound_at FROM source_secret_bindings "
    "WHERE secret_names && %s::text[]"
)
# FOR NO KEY UPDATE, as in `source_removal`: it excludes `upsert`, `lock_live`, a removal and
# another `bind`, and does not wait for a sync, whose inserts hold only the foreign keys' FOR KEY
# SHARE.
_LOCK_SOURCE = (
    "SELECT connector_type, config, removed_at IS NOT NULL FROM sources WHERE id = %s "
    "FOR NO KEY UPDATE"
)
_UPSERT = (
    "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
    "VALUES (%s, %s, %s) ON CONFLICT (source_id) DO UPDATE SET "
    "config_digest = EXCLUDED.config_digest, secret_names = EXCLUDED.secret_names, "
    "bound_at = now()"
)
_DELETE = "DELETE FROM source_secret_bindings WHERE source_id = %s"
_NAME_KINDS = (list, tuple, set, frozenset)


async def get(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> Binding | None:
    """The source's binding as stored (current or not), or None."""
    cursor = await conn.execute(_SELECT, (source_id,))
    row = await cursor.fetchone()
    if row is None:
        return None
    return Binding(source_id, frozenset(str(name) for name in row[1]), str(row[0]))


async def bound_at(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> datetime | None:
    """When the operator last bound the source, by the database's clock; None without a binding."""
    cursor = await conn.execute(
        "SELECT bound_at FROM source_secret_bindings WHERE source_id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


@dataclass(frozen=True, repr=False)
class Bound:
    """A binding, and when the operator made it."""

    binding: Binding
    bound_at: datetime

    def __repr__(self) -> str:
        return f"<Bound {self.binding}>"


def _bound(row: tuple[Any, ...]) -> Bound:
    source_id, digest, names, moment = row
    return Bound(Binding(source_id, frozenset(str(name) for name in names), str(digest)), moment)


async def get_bound(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> Bound | None:
    """The source's binding as stored (current or not) with its time, or None."""
    cursor = await conn.execute(_SELECT_BOUND, {"id": source_id})
    row = await cursor.fetchone()
    return None if row is None else _bound(row)


async def list_bound(conn: psycopg.AsyncConnection[Any]) -> dict[UUID, Bound]:
    """Every stored binding (current or not) with its time by source id, in one query."""
    cursor = await conn.execute(_SELECT_BOUND, {"id": None})
    return {row[0]: _bound(row) for row in await cursor.fetchall()}


async def list_all(conn: psycopg.AsyncConnection[Any]) -> dict[UUID, Binding]:
    """Every stored binding (current or not) by source id, in one query."""
    return {source_id: bound.binding for source_id, bound in (await list_bound(conn)).items()}


def approved_at(bound: Bound | None, digest: str | None) -> datetime | None:
    """When the settings with this ``config_digest`` were approved. A binding for other settings is
    no approval of them. Without a digest, for settings that cannot be read, a binding counts as it
    is (``docs/work/M13-40.md`` decision 1)."""
    if bound is None or (digest is not None and not is_current(bound.binding, digest)):
        return None
    return bound.bound_at


async def using(conn: psycopg.AsyncConnection[Any], names: Collection[str]) -> list[Bound]:
    """Every stored binding (current or not) that has one of the ``names``, in one query."""
    cursor = await conn.execute(_SELECT_USING, (list(names),))
    return [_bound(row) for row in await cursor.fetchall()]


def _checked_names(names: object, source_id: UUID, settings_named: str | None) -> list[str]:
    if type(names) not in _NAME_KINDS:
        raise InvalidInput("secret names must be a list of names")
    assert isinstance(names, Collection)  # for the type checker: exact already
    listed: list[object] = list(names)
    if not 1 <= len(listed) <= MAX_BOUND_NAMES:
        raise InvalidInput("a binding holds 1 to 64 secret names")
    if not all(is_secret_name(name) for name in listed):
        raise InvalidInput("a binding holds secret names only")
    checked = [str(name) for name in listed]
    if len(set(checked)) != len(checked):
        raise InvalidInput("a binding holds each secret name once")
    refused = platform_secret_names(settings_named)
    if any(name in refused for name in checked):
        raise InvalidInput("a platform secret cannot be bound to a source")
    if any(is_foreign(name, source_id) for name in checked):
        raise InvalidInput("a reserved name can be bound only to the source it belongs to")
    return checked


async def bind(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    names: Collection[str],
    *,
    expected_config_digest: str,
    settings_named: str | None,
) -> Binding:
    """Bind exactly ``names`` to the source's current configuration, replacing any binding.

    The source row is locked (``FOR NO KEY UPDATE``) for the check and the write, so a concurrent
    change of the configuration either waits (and then voids this binding) or comes first (and this
    call is refused). Refused with :class:`InvalidInput`, writing nothing, when the source does not
    exist or was removed (``source_removal``), ``expected_config_digest`` is not the current
    configuration's digest, ``names`` is empty, over 64, holds a duplicate, a non-name or a
    platform secret name (``settings_named``, the setting ``BRAIN_EMBEDDINGS_CREDENTIAL_REF``, is
    one too; it has no default, so a caller states it) or a reserved name (``ui.``) that is not
    this source's, or a name the current configuration does not reference under a ``*_ref`` key.
    """
    checked = _checked_names(names, source_id, settings_named)
    if type(expected_config_digest) is not str:
        raise InvalidInput("the expected configuration digest must be text")
    async with conn.transaction():
        cursor = await conn.execute(_LOCK_SOURCE, (source_id,))
        row = await cursor.fetchone()
        if row is None:
            raise InvalidInput("the source does not exist")
        if row[2]:
            raise InvalidInput("the source was removed")
        digest = config_digest(row[0], row[1])
        if expected_config_digest != digest:
            raise InvalidInput("the source's configuration is not the one stated")
        if not set(checked) <= referenced_secrets(row[1]):
            raise InvalidInput("a name is not referenced by the source's configuration")
        await conn.execute(_UPSERT, (source_id, digest, checked))
    return Binding(source_id, frozenset(checked), digest)


async def unbind(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Remove the source's binding; True when there was one."""
    async with conn.transaction():
        cursor = await conn.execute(_DELETE, (source_id,))
    return cursor.rowcount == 1
