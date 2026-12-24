"""Sources and their collections (spec D1: every item names its source instance).

``config`` holds no secrets: a credential is a ``credential_ref`` naming a secret file. The checks
below are defence in depth, a heuristic denylist, not enforcement; the rule is ``*_ref`` plus
review. At any depth, a key is refused when:

- it is not ASCII ``[A-Za-z0-9_.-]+`` (so Unicode look-alikes such as a Cyrillic letter or
  fullwidth letters cannot slip past the words below);
- it does not end in ``_ref`` and either contains one of the M02-1 substrings (``password``,
  ``secret``, ``token``, ...), or, split into words on ``_``, ``-``, ``.`` and case changes, has a
  word in :data:`SECRET_WORDS` or the adjacent words ``api key``, ``private key`` or ``access key``
  (``author`` stays allowed, ``authToken`` and ``Authorization`` do not);
- it ends in ``_ref`` and its value is not a secret name (``brain.core.secret_refs``), so a secret
  value pasted under a ``*_ref`` key is refused (defence in depth only: a token of letters, digits
  and ``_`` still looks like a name);
- it ends in ``_REF`` or any other case of ``_ref``: only lower-case ``_ref`` names a secret.

Messages are fixed text: they never carry a key's value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from brain.core import text_policy
from brain.core.catalog import text_checks
from brain.core.catalog.errors import CatalogError, InvalidInput, SourceConflict, SourceRemoved
from brain.core.principals import is_name
from brain.core.secret_names_policy import is_secret_name

_SECRET_KEY = re.compile(r"password|passwd|secret|token|api[_-]?key|private[_-]?key|credential")
_KEY_CHARS = re.compile(r"[A-Za-z0-9_.-]+")
_WORD_BREAKS = (re.compile(r"([a-z0-9])([A-Z])"), re.compile(r"([A-Z]+)([A-Z][a-z])"))
SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "passphrase",
        "pwd",
        "secret",
        "token",
        "bearer",
        "auth",
        "authorization",
        "credential",
        "credentials",
        "apikey",
    }
)
SECRET_PAIRS = frozenset({("api", "key"), ("private", "key"), ("access", "key")})
REF_SUFFIX = "_ref"
_COLUMNS = (
    "id, connector_type, name, config, schedule, reconcile_schedule, "
    "enabled, created_at, updated_at, removed_at"
)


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


def _words(key: str) -> list[str]:
    for pattern in _WORD_BREAKS:
        key = pattern.sub(r"\1_\2", key)
    return [word for word in re.split(r"[_.-]+", key.lower()) if word]


def _looks_secret(key: str) -> bool:
    if _SECRET_KEY.search(key.lower()):
        return True
    words = _words(key)
    return any(word in SECRET_WORDS for word in words) or any(
        pair in SECRET_PAIRS for pair in pairwise(words)
    )


def check_config_key(key: object, value: object) -> None:
    """:class:`InvalidInput` for a key, with its value, that no source's ``config`` may hold."""
    if type(key) is not str:
        raise InvalidInput("config keys must be strings")
    if _KEY_CHARS.fullmatch(key) is None:
        raise InvalidInput("config keys must be ASCII letters, digits, '_', '.' or '-'")
    if key.lower().endswith(REF_SUFFIX) and not key.endswith(REF_SUFFIX):
        # `Source.secret` reads only a lower-case `_ref` suffix: refuse other cases at write.
        raise InvalidInput("a *_ref config key must end in lower-case _ref")
    if key.endswith(REF_SUFFIX):
        if not is_secret_name(value):
            raise InvalidInput("a *_ref config key must hold a secret name, not a secret")
    elif _looks_secret(key):
        raise InvalidInput("config must not hold secrets: use a credential_ref")


def _check_config(value: object) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            check_config_key(key, inner)
            _check_config(inner)
    elif isinstance(value, list):
        for inner in value:
            _check_config(inner)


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
) -> Source:
    """Create the source named ``name``, or update its settings; the connector type is fixed.

    Applying the same call again changes nothing but ``updated_at``. A different connector type for
    an existing name raises :class:`SourceConflict`, and the name of a removed source
    :class:`SourceRemoved` (with any connector type); both change nothing.
    """
    if not name.strip():
        raise InvalidInput("source name must not be blank")
    # The grammar of the connector registry and of `BRAIN_PERMISSION_FRESHNESS__<type>`: a source
    # stored as `Wiki` or ` wiki` could never match its type's freshness override and would
    # silently get the default window (M03-2 Security note 5).
    if not is_name(connector_type):
        raise InvalidInput("connector type must match [a-z][a-z0-9-]{0,31}")
    stored = {} if config is None else config
    _check_config(stored)
    async with conn.transaction():
        cursor = await conn.execute(
            f"INSERT INTO sources (name, connector_type, config, schedule, reconcile_schedule, "
            f"enabled) VALUES (%s, %s, %s, %s, %s, %s) "
            f"ON CONFLICT (name) DO UPDATE SET config = EXCLUDED.config, "
            f"schedule = EXCLUDED.schedule, reconcile_schedule = EXCLUDED.reconcile_schedule, "
            f"enabled = EXCLUDED.enabled, updated_at = now() "
            f"WHERE sources.connector_type = EXCLUDED.connector_type "
            f"AND sources.removed_at IS NULL RETURNING {_COLUMNS}",
            (name, connector_type, Jsonb(stored), schedule, reconcile_schedule, enabled),
        )
        row = await cursor.fetchone()
        if row is None:  # refused, and the row is locked until the end: which refusal it was
            held = await get_by_name(conn, name)
            if held is not None and held.removed_at is not None:
                raise SourceRemoved("the source with this name was removed")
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
        "UPDATE sources SET enabled = false, updated_at = now() "
        "WHERE id = %s AND enabled AND removed_at IS NULL",
        (source_id,),
    )
    return cursor.rowcount == 1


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
