"""Service identities and their source scope (spec 5 "Read API", M03-1).

An unattended run acts as an explicit service identity plus a source scope. A service identity has
a name (a principal name, so its own principal ``service:name/<name>`` parses), the principals it
holds besides its own, and the set of sources it may run over. :func:`load` returns them for an
enabled identity; a disabled or unknown name raises :class:`UnknownServiceIdentity`, with the same
message, so a caller cannot tell the two apart. An empty source set means no sources, never all.

Principals are validated with ``parse_principal`` before anything is written, and again when
loaded: ``public`` and platform principals (``service:``, ``user:``) are refused, nothing is
normalised, and a stored value that no longer parses fails the load (fail closed) rather than
being skipped. Whether the identity may see an item is decided only in ``brain.permissions``.
Messages are fixed text: they never carry a name, a principal or a database row.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from brain.core.exact_types import is_exactly
from brain.core.principals import (
    RESERVED_NAMESPACES,
    InvalidPrincipal,
    Principal,
    Subject,
    is_name,
    parse_principal,
)


class ServiceIdentityError(Exception):
    """Base of service identity errors. Messages are fixed text."""


class UnknownServiceIdentity(ServiceIdentityError):
    """No enabled service identity has this name."""


class InvalidServiceIdentity(ServiceIdentityError):
    """A value given for, or stored for, a service identity is not valid."""


@dataclass(frozen=True)
class ServiceIdentity:
    """An enabled service identity: its stored principals and its source scope."""

    name: str
    principals: frozenset[Principal]
    sources: frozenset[UUID]

    def subject(self) -> Subject:
        """The :class:`Subject` for this identity; its own principal is added, never ``public``."""
        return Subject("service", self.name, self.principals)

    def __repr__(self) -> str:
        return f"<ServiceIdentity {len(self.principals)} principals {len(self.sources)} sources>"


@dataclass(frozen=True)
class IdentityState:
    """What an operator may ask of any identity, a disabled one too: its flag and how much it
    holds. No principal and no source id."""

    enabled: bool
    principals: int
    sources: int

    @property
    def empty(self) -> bool:
        return self.principals == 0 and self.sources == 0


@dataclass(frozen=True, repr=False)
class HeldIdentity:
    """An identity as it is stored, a disabled one too (:func:`every`)."""

    name: str
    enabled: bool
    principals: frozenset[str]
    sources: frozenset[UUID]
    digest: str = ""  # only ``service_identity_held.held`` makes it; "" is no identity's digest


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not is_name(name):
        raise InvalidServiceIdentity("a service identity name must be [a-z][a-z0-9-]{0,31}")
    return name


def validated_principals(principals: Collection[str]) -> list[str]:
    """Each principal parsed with ``parse_principal``; ``public`` and platform ones refused."""
    if not is_exactly(principals, frozenset, set, tuple, list):
        raise InvalidServiceIdentity("principals must be a collection of strings")
    checked: set[str] = set()
    for value in principals:
        try:
            principal = parse_principal(value)
        except InvalidPrincipal:
            raise InvalidServiceIdentity("a principal is invalid") from None
        if principal.namespace in RESERVED_NAMESPACES:
            raise InvalidServiceIdentity("a service identity never holds a reserved principal")
        checked.add(principal.value)
    return sorted(checked)


def _source_ids(source_ids: Collection[UUID]) -> list[UUID]:
    if not is_exactly(source_ids, frozenset, set, tuple, list):
        raise InvalidServiceIdentity("sources must be a collection of UUIDs")
    checked = set(source_ids)
    if any(type(value) is not UUID for value in checked):
        raise InvalidServiceIdentity("sources must be a collection of UUIDs")
    return sorted(checked)


async def upsert(
    conn: psycopg.AsyncConnection[Any], name: str, *, description: str = "", enabled: bool = True
) -> None:
    """Create the service identity ``name`` or update its description and enabled flag."""
    _check_name(name)
    if type(enabled) is not bool or type(description) is not str:
        raise InvalidServiceIdentity("enabled must be a bool and description a string")
    await conn.execute(
        "INSERT INTO service_identities (name, description, enabled) VALUES (%s, %s, %s) "
        "ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description, "
        "enabled = EXCLUDED.enabled",
        (name, description, enabled),
    )


async def add(
    conn: psycopg.AsyncConnection[Any], name: str, *, description: str = "", enabled: bool = True
) -> bool:
    """Store an empty identity ``name`` only when there is none; True when it was stored. An
    existing one, disabled or not, is left as it is."""
    _check_name(name)
    if type(enabled) is not bool:
        raise InvalidServiceIdentity("enabled must be a bool")
    cursor = await conn.execute(
        "INSERT INTO service_identities (name, description, enabled) VALUES (%s, %s, %s) "
        "ON CONFLICT (name) DO NOTHING",
        (name, description, enabled),
    )
    return cursor.rowcount == 1


async def state(
    conn: psycopg.AsyncConnection[Any], name: str, *, lock: bool = False
) -> IdentityState | None:
    """The state of the identity ``name``, a disabled one too; None when there is none.

    ``lock`` takes the row lock that :func:`set_principals` and :func:`set_sources` take, until the
    caller's transaction ends. The state is read by a second statement, after the lock: at READ
    COMMITTED it then holds what a writer that was waited for has committed."""
    if not is_name(name):
        return None
    if lock:
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise ServiceIdentityError("an identity is locked only inside a transaction")
        await conn.execute("SELECT 1 FROM service_identities WHERE name = %s FOR UPDATE", (name,))
    cursor = await conn.execute(
        "SELECT enabled, "
        "(SELECT count(*) FROM service_identity_principals AS p WHERE p.name = s.name), "
        "(SELECT count(*) FROM service_identity_sources AS r WHERE r.name = s.name) "
        "FROM service_identities AS s WHERE s.name = %s",
        (name,),
    )
    row = await cursor.fetchone()
    return None if row is None else IdentityState(row[0], row[1], row[2])


async def every(conn: psycopg.AsyncConnection[Any]) -> list[HeldIdentity]:
    """Every identity with all that it holds, the disabled ones too, by name, for the operator who
    looks at what is stored (``docs/work/M12-84.md``). One statement, so one snapshot. A stored
    principal is given as it is, also one that :func:`load` would refuse: nobody runs by this."""
    cursor = await conn.execute(
        "SELECT s.name, s.enabled, "
        "ARRAY(SELECT p.principal FROM service_identity_principals AS p WHERE p.name = s.name), "
        "ARRAY(SELECT r.source_id FROM service_identity_sources AS r WHERE r.name = s.name) "
        "FROM service_identities AS s ORDER BY s.name"
    )
    return [
        HeldIdentity(row[0], row[1], frozenset(row[2]), frozenset(row[3]))
        for row in await cursor.fetchall()
    ]


async def is_enabled(conn: psycopg.AsyncConnection[Any], name: str) -> bool:
    """Whether there is an enabled identity ``name``. It reads the flag alone, so a process that may
    not see what an identity holds can ask."""
    cursor = await conn.execute("SELECT enabled FROM service_identities WHERE name = %s", (name,))
    row = await cursor.fetchone()
    return row is not None and row[0] is True


async def set_enabled(conn: psycopg.AsyncConnection[Any], name: str, enabled: bool) -> bool:
    """Set the flag of ``name`` and nothing else; True when it was the other one. False for an
    unknown name: :func:`state` tells the two apart."""
    _check_name(name)
    if type(enabled) is not bool:
        raise InvalidServiceIdentity("enabled must be a bool")
    cursor = await conn.execute(
        "UPDATE service_identities SET enabled = %s WHERE name = %s AND enabled <> %s",
        (enabled, name, enabled),
    )
    return cursor.rowcount == 1


async def _require(conn: psycopg.AsyncConnection[Any], name: str) -> None:
    cursor = await conn.execute(
        "SELECT 1 FROM service_identities WHERE name = %s FOR UPDATE", (name,)
    )
    if await cursor.fetchone() is None:
        raise UnknownServiceIdentity("unknown or disabled service identity")


async def set_principals(
    conn: psycopg.AsyncConnection[Any], name: str, principals: Collection[str]
) -> None:
    """Replace the identity's principals. All are validated before anything is written."""
    _check_name(name)
    stored = validated_principals(principals)
    try:
        async with conn.transaction():
            await _require(conn, name)
            await conn.execute("DELETE FROM service_identity_principals WHERE name = %s", (name,))
            for principal in stored:
                await conn.execute(
                    "INSERT INTO service_identity_principals (name, principal) VALUES (%s, %s)",
                    (name, principal),
                )
    except psycopg.errors.IntegrityError:
        # The driver's text echoes the failing row: say nothing of it.
        raise InvalidServiceIdentity("the database rejected a principal") from None


async def set_sources(
    conn: psycopg.AsyncConnection[Any], name: str, source_ids: Collection[UUID]
) -> None:
    """Replace the identity's source scope. An empty collection means no sources, never all."""
    _check_name(name)
    stored = _source_ids(source_ids)
    try:
        async with conn.transaction():
            await _require(conn, name)
            await conn.execute("DELETE FROM service_identity_sources WHERE name = %s", (name,))
            for source_id in stored:
                await conn.execute(
                    "INSERT INTO service_identity_sources (name, source_id) VALUES (%s, %s)",
                    (name, source_id),
                )
    except psycopg.errors.IntegrityError:
        raise InvalidServiceIdentity("the database rejected a source") from None


async def load(conn: psycopg.AsyncConnection[Any], name: str) -> ServiceIdentity:
    """The enabled identity ``name``; :class:`UnknownServiceIdentity` if unknown or disabled.

    One statement reads the identity, its principals and its sources, so they come from one
    snapshot. A stored principal that does not parse, or is ``public`` or a platform principal,
    raises :class:`InvalidServiceIdentity`: the identity is unusable, never loaded with less.
    """
    if not isinstance(name, str) or not is_name(name):
        raise UnknownServiceIdentity("unknown or disabled service identity")
    cursor = await conn.execute(
        "SELECT ARRAY(SELECT principal FROM service_identity_principals WHERE name = s.name), "
        "ARRAY(SELECT source_id FROM service_identity_sources WHERE name = s.name) "
        "FROM service_identities s WHERE s.name = %s AND s.enabled",
        (name,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise UnknownServiceIdentity("unknown or disabled service identity")
    principals = frozenset(parse_principal(value) for value in validated_principals(row[0]))
    sources = frozenset(UUID(str(value)) for value in row[1])
    return ServiceIdentity(name, principals, sources)
