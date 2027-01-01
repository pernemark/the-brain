"""The connector registry, and the checks the core applies to every connector it hands out.

``register(connector_type, factory)`` builds one instance to read its declared type and
``principal_namespaces`` (a factory must be cheap and do no I/O: sources arrive per call), and
refuses a type registered twice, a type the instance does not report, namespaces that are not
valid names or are reserved (``public``, ``service``, ``user``), and a namespace another type
already claims (each namespace has one owning type, so no type can speak for another's
principals). ``get(connector_type)`` returns a
factory whose connectors are wrapped in :class:`CheckedConnector`, so the core never trusts a
connector's output on its word: evidence outside the registered namespaces, a fetch that returns
another item or a forged content hash, a result of the wrong type, or a result that does not
survive being built again from its fields (``brain.core.connector_rebuild``) is a
:class:`ContractViolation`; content over ``max_item_bytes`` is :class:`ItemTooLarge`; a
:class:`RateLimited` is replaced by the core's own, holding only its number; and any other
exception becomes a :class:`ConnectorError` with fixed text. Every result handed on is a new
instance, never the connector's own; the name beside a refused size too
(``brain.core.connector_seen``). Nothing here turns a failure into evidence: every error path
raises.

``changes`` and ``discover`` return the core's own :class:`CheckedBatch` and
:class:`CheckedDiscovery` (``brain.core.connector_refusals``): the valid entries, and separately
the entries whose text the one predicate refused, so one bad entry never refuses the whole result
(``docs/work/M02-15.md`` criterion 4). The optional ``permissions_of`` returns the core's own
:class:`CheckedEvidence`, one answer for each item (``docs/work/M12-72.md``). The optional
``still_gives`` returns the core's own set of ids, and nobody for any error but ``RateLimited``
and a cancellation (``docs/work/M12-99.md``). A
:class:`CheckedConnector` is therefore not itself a ``Connector``: nothing hands it to code that
expects one.

What is read of a connector when it is built (the factory, its declared values and its optional
calls) is read inside the guard of ``brain.core.connector_probe``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TypeVar, cast

from brain.core import (
    connector_evidence_check,
    connector_rebuild,
    connector_seen,
    connector_still_gives,
    guard_exceptions,
)
from brain.core.connector_errors import (
    ConnectorError,
    ContractViolation,
    ItemTooLarge,
    RateLimited,
    RegistryError,
)
from brain.core.connector_evidence import PermissionEvidence, check_namespaces
from brain.core.connector_evidence_check import CheckedEvidence
from brain.core.connector_evidence_group import MAX_EVIDENCE_GROUP, EvidenceBatch
from brain.core.connector_probe import (
    checked_namespaces,
    declared_values,
    guarded,
    optional_call,
    same_type,
)
from brain.core.connector_protocol import Connector, ConnectorFactory
from brain.core.connector_refusals import CheckedBatch, CheckedDiscovery
from brain.core.connector_source import Source
from brain.core.connector_values import ChangeBatch, Checkpoint, Discovery, FetchedItem, ItemRef
from brain.core.principals import is_name

T = TypeVar("T")
GroupCall = Callable[[Source, tuple[ItemRef, ...]], Awaitable[EvidenceBatch]]
GivesCall = Callable[[Source, tuple[ItemRef, ...]], Awaitable[frozenset[str]]]
logger = logging.getLogger(__name__)
TOO_LARGE = "the item is larger than the source's item size limit"
FACTORY_FAILED = "the connector factory failed"
NOT_CALLABLE = "the connector's permissions_of cannot be called"
GIVES_NOT_CALLABLE = "the connector's still_gives cannot be called"


def _too_large_outside(error: ItemTooLarge) -> ConnectorError:
    """``ItemTooLarge`` is the answer of ``fetch`` only; elsewhere it is a contract violation."""
    return ContractViolation("the connector raised ItemTooLarge outside fetch")


class CheckedConnector:
    """A registered connector, with every result checked against the contract. It is given copies of
    the refs: one that it alters is not the ref the engine goes on with."""

    def __init__(self, inner: Connector, connector_type: str, namespaces: frozenset[str]) -> None:
        declared_type, declared = declared_values(inner)
        if not same_type(declared_type, connector_type):
            raise RegistryError("the factory built a connector of another type")
        if checked_namespaces(declared) != namespaces:
            raise RegistryError("the factory built a connector with other namespaces")
        self._inner = inner
        self._group = cast(GroupCall | None, optional_call(inner, "permissions_of", NOT_CALLABLE))
        found = optional_call(inner, "still_gives", GIVES_NOT_CALLABLE)
        self._gives = cast(GivesCall | None, found)
        self._type = connector_type
        self._namespaces = namespaces

    @property
    def connector_type(self) -> str:
        return self._type

    @property
    def principal_namespaces(self) -> frozenset[str]:
        return self._namespaces

    @property
    def answers_groups(self) -> bool:
        """Whether the connector has the optional call ``permissions_of``."""
        return self._group is not None

    @property
    def answers_still_gives(self) -> bool:
        """Whether the connector has the optional call ``still_gives``."""
        return self._gives is not None

    async def _guard(
        self,
        call: Callable[[], Awaitable[T]],
        too_large: Callable[[ItemTooLarge], ConnectorError],
    ) -> T:
        """``await call()``; ``ConnectorError`` passes, ``ItemTooLarge`` becomes what ``too_large``
        makes of it, and
        ``RateLimited``, subclasses included, a new one of exactly the core's class that holds only
        the connector's ``retry_after``, checked again (it may have been altered).

        Any other ``Exception`` becomes a fixed-text ``ConnectorError``: the original text may carry
        principals, paths or secrets, so it is raised outside the ``except`` block and is neither
        the cause nor the context of what the core sees. A ``BaseException`` that is not an
        ``Exception`` is decided by :func:`brain.core.guard_exceptions.propagates`: cancellation
        and interpreter exits propagate unchanged; anything else (a custom subclass,
        ``GeneratorExit``, a group) becomes the same ``ConnectorError`` unless the surrounding task
        is being cancelled. This guard has no time-out of its own. Because ``GeneratorExit`` is
        converted, ``close()`` on a guard coroutine suspended in the connector raises that
        ``ConnectorError`` instead of closing quietly; nothing in the core closes one that way.
        """
        replacement: ConnectorError
        limit: RateLimited | None = None
        large: ItemTooLarge | None = None
        try:
            return await call()
        except RateLimited as error:
            limit = error
        except ItemTooLarge as error:
            large = error  # its message may carry a size or another value
        except ConnectorError:
            raise
        except BaseException as error:
            if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
                raise
            replacement = ConnectorError("the connector failed")
        if limit is not None:  # read outside the ``except`` block, so nothing is the context
            replacement = connector_rebuild.rate_limited(limit)
            limit = None  # the raised error's traceback keeps this frame, not the connector's error
        elif large is not None:
            replacement = too_large(large)
            large = None
        raise replacement from None

    def _check_source(self, source: Source) -> None:
        if type(source) is not Source or source.connector_type != self._type:
            raise ContractViolation("the source is not of this connector's type")

    async def discover(self, source: Source) -> CheckedDiscovery:
        self._check_source(source)
        result = await self._guard(lambda: self._inner.discover(source), _too_large_outside)
        if type(result) is not Discovery:
            raise ContractViolation("discover returned something other than a Discovery")
        return await connector_rebuild.discovery(result)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> CheckedBatch:
        self._check_source(source)
        result = await self._guard(
            lambda: self._inner.changes(source, checkpoint), _too_large_outside
        )
        if type(result) is not ChangeBatch:
            raise ContractViolation("changes returned something other than a ChangeBatch")
        return connector_rebuild.change_batch(result)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self._check_source(source)
        given, most = replace(item_ref), source.limits.max_item_bytes
        # A connector may raise ItemTooLarge before reading it all; the core raises its own, with
        # the name the connector read, built again (``brain.core.connector_seen``).
        result = await self._guard(
            lambda: self._inner.fetch(source, given),
            lambda error: ItemTooLarge(
                TOO_LARGE, seen=connector_seen.seen(error, item_ref.external_id)
            ),
        )
        if type(result) is not FetchedItem:
            raise ContractViolation("fetch returned something other than a FetchedItem")
        # Built again from its fields: every construction rule runs, the hash is recomputed.
        item = connector_rebuild.fetched(result)
        if item.ref.external_id != item_ref.external_id:
            raise ContractViolation("fetch returned another item")
        if len(item.content) > most:
            raise ItemTooLarge(TOO_LARGE, seen=connector_seen.of_item(item))
        return item

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        self._check_source(source)
        given = replace(item_ref)
        result = await self._guard(
            lambda: self._inner.permissions(source, given), _too_large_outside
        )
        if type(result) is not PermissionEvidence:
            raise ContractViolation("permissions returned something other than evidence")
        # Built again from its fields, so every construction rule runs on what is returned.
        evidence = connector_rebuild.evidence(result)
        check_namespaces(evidence, self._namespaces)
        return evidence

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> CheckedEvidence:
        """The evidence of 1 to ``MAX_EVIDENCE_GROUP`` different items, each checked by itself
        (``brain.core.connector_evidence_check``). An error of the call answers for no item."""
        self._check_source(source)
        call, ids = self._group, tuple(ref.external_id for ref in refs)
        if call is None or not 1 <= len(ids) <= MAX_EVIDENCE_GROUP or len(set(ids)) < len(ids):
            raise ValueError("permissions_of is asked only by its rules")
        given, source_id = tuple(replace(ref) for ref in refs), source.id
        result = await self._guard(lambda: call(source, given), _too_large_outside)
        if type(result) is not EvidenceBatch:
            raise ContractViolation("permissions_of returned something other than a batch")
        return await connector_evidence_check.checked(result, ids, self._namespaces, source_id)

    async def still_gives(self, source: Source, refs: tuple[ItemRef, ...]) -> frozenset[str]:
        """The ids of ``refs`` that the source still gives (``brain.core.connector_protocol``),
        checked (``brain.core.connector_still_gives``). Every error of the connector, and an answer
        that is not one, gives nobody, as ``NoAnswer``; only ``RateLimited`` and a cancellation come
        out."""
        self._check_source(source)
        call = self._gives
        if call is None:
            raise ValueError(connector_still_gives.NOT_BY_RULES)
        ids = connector_still_gives.asked_ids(refs)
        given = tuple(replace(ref) for ref in refs)
        try:
            answer = await self._guard(lambda: call(source, given), _too_large_outside)
            return connector_still_gives.checked(answer, ids)
        except RateLimited:
            raise
        except ConnectorError:
            fields = {"source_id": str(source.id), "count": len(ids)}  # never an id or a text
        logger.warning("the call still_gives failed; nobody is given", extra={"fields": fields})
        return connector_still_gives.NoAnswer()


class Registry:
    """Connector types and their factories. The module-level ``register``/``get`` use one."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[ConnectorFactory, frozenset[str]]] = {}
        self._owners: dict[str, str] = {}  # principal namespace -> the connector type owning it

    def register(self, connector_type: str, factory: ConnectorFactory) -> None:
        if not is_name(connector_type):
            raise RegistryError("a connector type must match [a-z][a-z0-9-]{0,31}")
        if connector_type in self._entries:
            raise RegistryError("this connector type is already registered")
        probe = guarded(factory, FACTORY_FAILED)
        declared_type, declared = declared_values(probe)
        if not same_type(declared_type, connector_type):
            raise RegistryError("the factory builds a connector of another type")
        namespaces = checked_namespaces(declared)
        if any(namespace in self._owners for namespace in namespaces):
            # Two types sharing a namespace could each speak for the other's principals.
            raise RegistryError("a principal namespace is already claimed by another type")
        self._entries[connector_type] = (factory, namespaces)
        self._owners.update(dict.fromkeys(namespaces, connector_type))

    def get(self, connector_type: str) -> Callable[[], CheckedConnector]:
        entry = self._entries.get(connector_type)
        if entry is None:
            raise RegistryError("unknown connector type")
        factory, namespaces = entry

        def build() -> CheckedConnector:
            return CheckedConnector(guarded(factory, FACTORY_FAILED), connector_type, namespaces)

        return build

    def types(self) -> frozenset[str]:
        return frozenset(self._entries)


_DEFAULT = Registry()
register = _DEFAULT.register
get = _DEFAULT.get
types = _DEFAULT.types
