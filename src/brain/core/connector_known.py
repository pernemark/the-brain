"""The known items of a source, as its connector may read them (``docs/work/M04-15.md``).

Re-exported by ``brain.core.connector_api``. A :class:`KnownItems` is a read-only view of what the
core itself recorded in the catalog for one source: external ids, paths, deletion marks, the
current source revision, the last change key and a digest of the evidence that grants
(``docs/work/M04-27.md``). It grants no access and computes no evidence, and it never touches the
source system. The core builds it (``brain.core.known_binding``, and the
contract kit); a connector never constructs one (architecture rule ``known-construct``) and reads
it through ``source.known``.

Fail closed: a view that cannot answer raises :class:`KnownItemsUnavailable`, which a connector
treats as "no knowledge": it reports no deletion from the view and gives no evidence from it. A
path from the view is not proof of identity; a connector that reads evidence by it checks the item
again (M04-8 decision 5).

Arguments are external ids a connector passes in, so they are bounded and text-checked here before
any read, and the engine binds them as query parameters.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol
from uuid import UUID

from brain.core import text_policy
from brain.core.connector_errors import InvalidValue, KnownItemsUnavailable
from brain.core.exact_types import is_exactly

MAX_KNOWN_LOOKUP = 1000
MAX_KNOWN_PAGE = 1000
_DIGEST_MARKER = "brain.evidence_digest.1"


def evidence_digest(principals: Collection[str]) -> str:
    """The digest of a set of principals, as :attr:`KnownItem.evidence_digest` holds it.

    SHA-256 in lower-case hex of a fixed marker and the principals, without duplicates and sorted,
    each part framed by its length in bytes (8 bytes, big-endian), so no two sets give one input.
    The only place that computes it: the core and the connectors both call it. It tells whether two
    sets are equal, decides no access, and confirms a guessed set, so it is never logged or shown.
    An empty set has a digest too; no known item carries it.
    """
    # Exact types, by identity: a caller's `__iter__` or `encode` never runs here.
    if not is_exactly(principals, frozenset, set, tuple, list):
        raise InvalidValue("principals must be a collection of strings")
    if any(type(value) is not str for value in principals):
        raise InvalidValue("principals must be a collection of strings")
    digest = hashlib.sha256()
    for part in (_DIGEST_MARKER, *sorted(set(principals))):
        data = part.encode("utf-8", "surrogatepass")  # never an error that quotes a principal
        digest.update(len(data).to_bytes(8, "big") + data)
    return digest.hexdigest()


@dataclass(frozen=True)
class KnownItem:
    """One asset the source's catalog holds. ``deleted`` marks a deleted item or a tombstone.

    ``source_revision`` is that of the current revision (whatever its crawl status), and
    ``change_key`` the key of the latest change that was not ``ignored``; either may be ``None``.

    ``evidence_digest`` is :func:`evidence_digest` of the principals of a live item's current
    ``known`` evidence. ``None`` means that the catalog grants nothing: the item is deleted, or its
    evidence is missing, ``unknown``, ``error`` or without principals. How old the evidence is does
    not matter. It is in no ``repr``: a digest of guessable principals confirms a guess.
    """

    external_id: str
    path: str
    deleted: bool
    source_revision: str | None
    change_key: str | None
    evidence_digest: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.external_id) is not str or type(self.path) is not str:
            raise InvalidValue("a known item's id and path must be strings")
        if type(self.deleted) is not bool:
            raise InvalidValue("a known item's deleted flag must be a bool")
        for value in (self.source_revision, self.change_key):
            if value is not None and type(value) is not str:
                raise InvalidValue("a known item's revision and key must be strings or None")
        if self.evidence_digest is not None and type(self.evidence_digest) is not str:
            raise InvalidValue("a known item's evidence digest must be a string or None")


class KnownReader(Protocol):
    """Where a view's answers come from. Arguments are already checked by :class:`KnownItems`."""

    async def lookup(self, external_ids: tuple[str, ...]) -> dict[str, KnownItem]: ...

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]: ...


def _external_id(value: object) -> str:
    if type(value) is not str or not text_policy.text_ok(value, text_policy.MAX_KEY_BYTES):
        raise InvalidValue("an external id is not valid text")
    return value


class KnownItems:
    """The view of one source. Without a reader it is unavailable: every read raises."""

    __slots__ = ("_reader", "_source_id")

    def __init__(self, source_id: UUID | None = None, reader: KnownReader | None = None) -> None:
        if source_id is not None and type(source_id) is not UUID:
            raise InvalidValue("source id must be a UUID")
        if source_id is None and reader is not None:
            raise InvalidValue("a view that reads must name its source")
        self._source_id = source_id
        self._reader = reader

    @property
    def source_id(self) -> UUID | None:
        return self._source_id

    @property
    def available(self) -> bool:
        return self._reader is not None

    async def lookup(self, external_ids: Sequence[str]) -> Mapping[str, KnownItem]:
        """One entry for each id the catalog holds, live or deleted; none for any other id.

        At most :data:`MAX_KNOWN_LOOKUP` ids, in a ``list`` or ``tuple``; duplicates count towards
        the bound and are read once.
        """
        if not is_exactly(external_ids, list, tuple):
            raise InvalidValue("external ids must be a list or a tuple")
        if len(external_ids) > MAX_KNOWN_LOOKUP:
            raise InvalidValue("too many external ids")
        wanted = tuple(dict.fromkeys(_external_id(value) for value in external_ids))
        if self._reader is None:
            raise KnownItemsUnavailable()
        return MappingProxyType(await self._reader.lookup(wanted))

    async def live_after(self, after: str | None, limit: int) -> tuple[KnownItem, ...]:
        """The live items whose id is after ``after``, in code-point order, at most ``limit``.
        An empty tuple means there are no more."""
        if after is not None:
            _external_id(after)
        if type(limit) is not int or not 1 <= limit <= MAX_KNOWN_PAGE:
            raise InvalidValue("limit is out of range")
        if self._reader is None:
            raise KnownItemsUnavailable()
        return await self._reader.live_after(after, limit)

    def __repr__(self) -> str:
        return f"<KnownItems {self._source_id}>"

    def __str__(self) -> str:
        return self.__repr__()


def no_known_items(source_id: UUID | None = None) -> KnownItems:
    """The unavailable view (``Source``'s default): every read raises."""
    return KnownItems(source_id)
