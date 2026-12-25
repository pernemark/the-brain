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
instance, never the connector's own. Nothing here turns a failure into evidence: every error path
raises.

``changes`` and ``discover`` return the core's own :class:`CheckedBatch` and
:class:`CheckedDiscovery` (``brain.core.connector_refusals``): the valid entries, and separately
the entries whose text the one predicate refused, so one bad entry never refuses the whole result
(``docs/work/M02-15.md`` criterion 4). The optional ``permissions_of`` returns the core's own
:class:`CheckedEvidence`, one answer for each item (``docs/work/M12-72.md``). A
:class:`CheckedConnector` is therefore not itself a ``Connector``: nothing hands it to code that
expects one.

Every call into a connector's own code made here (the factory, and the reads of
``connector_type``, ``principal_namespaces`` and ``permissions_of``) runs inside a guard: any
exception becomes a :class:`RegistryError` with fixed text, raised outside the ``except`` block, and
a ``BaseException`` that is not an ``Exception`` is decided by
:func:`brain.core.guard_exceptions.propagates`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TypeVar, cast

from brain.core import connector_evidence_check, connector_rebuild, guard_exceptions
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
from brain.core.connector_protocol import Connector, ConnectorFactory
from brain.core.connector_refusals import CheckedBatch, CheckedDiscovery
from brain.core.connector_source import Source
from brain.core.connector_values import ChangeBatch, Checkpoint, Discovery, FetchedItem, ItemRef
from brain.core.principals import RESERVED_NAMESPACES, is_name

T = TypeVar("T")
GroupCall = Callable[[Source, tuple[ItemRef, ...]], Awaitable[EvidenceBatch]]
_ABSENT = object()
TOO_LARGE = "the item is larger than the source's item size limit"
FACTORY_FAILED = "the connector factory failed"
UNREADABLE = "the connector's declared type or namespaces could not be read"
NOT_CALLABLE = "the connector's permissions_of cannot be called"


def _too_large_outside() -> ConnectorError:
    """``ItemTooLarge`` is the answer of ``fetch`` only; elsewhere it is a contract violation."""
    return ContractViolation("the connector raised ItemTooLarge outside fetch")


def _same_type(declared: object, connector_type: str) -> bool:
    """Exactly a ``str`` equal to ``connector_type``: a subclass's ``__eq__`` is never asked."""
    return type(declared) is str and declared == connector_type


def _guarded[R](call: Callable[[], R], message: str) -> R:
    """``call()``, or :class:`RegistryError` with ``message`` for anything it raises.

    The connector's text never reaches the error: it is raised outside the ``except`` block, so
    the original is neither its cause nor its context. A ``BaseException`` that is not an
    ``Exception`` is decided by :func:`brain.core.guard_exceptions.propagates` (cancellation and
    interpreter exits propagate unchanged); this guard has no time-out of its own.
    """
    try:
        return call()
    except BaseException as error:
        if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
            raise
    raise RegistryError(message) from None


def _declared(connector: object) -> tuple[object, object]:
    """The connector's ``connector_type`` and ``principal_namespaces``, each read once, guarded."""
    return _guarded(
        lambda: (
            getattr(connector, "connector_type", None),
            getattr(connector, "principal_namespaces", None),
        ),
        UNREADABLE,
    )


def _group_call(connector: object) -> GroupCall | None:
    """The connector's optional call ``permissions_of``, looked up once, guarded; None without."""
    found = _guarded(lambda: getattr(connector, "permissions_of", _ABSENT), UNREADABLE)
    if found is _ABSENT:
        return None
    if not callable(found):
        raise RegistryError(NOT_CALLABLE)
    return cast(GroupCall, found)


def checked_namespaces(namespaces: object) -> frozenset[str]:
    """``namespaces`` if it is exactly a frozenset of valid, unreserved names; else
    :class:`RegistryError`. Only stdlib code runs on it: its type is checked first."""
    if type(namespaces) is not frozenset:
        raise RegistryError("principal_namespaces must be a frozenset")
    for namespace in namespaces:
        if not is_name(namespace):
            raise RegistryError("a principal namespace is not a valid name")
        if namespace in RESERVED_NAMESPACES:
            raise RegistryError("a connector may not claim a reserved principal namespace")
    return namespaces


class CheckedConnector:
    """A registered connector, with every result checked against the contract. It is given copies of
    the refs: one that it alters is not the ref the engine goes on with."""

    def __init__(self, inner: Connector, connector_type: str, namespaces: frozenset[str]) -> None:
        declared_type, declared = _declared(inner)
        if not _same_type(declared_type, connector_type):
            raise RegistryError("the factory built a connector of another type")
        if checked_namespaces(declared) != namespaces:
            raise RegistryError("the factory built a connector with other namespaces")
        self._inner = inner
        self._group = _group_call(inner)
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

    async def _guard(self, call: Callable[[], Awaitable[T]], too_large: ConnectorError) -> T:
        """``await call()``; ``ConnectorError`` passes, ``ItemTooLarge`` becomes ``too_large``, and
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
        try:
            return await call()
        except RateLimited as error:
            limit = error
        except ItemTooLarge:
            replacement = too_large  # its message may carry a size or another value
        except ConnectorError:
            raise
        except BaseException as error:
            if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
                raise
            replacement = ConnectorError("the connector failed")
        if limit is not None:  # read outside the ``except`` block, so nothing is the context
            replacement = connector_rebuild.rate_limited(limit)
            limit = None  # the raised error's traceback keeps this frame, not the connector's error
        raise replacement from None

    def _check_source(self, source: Source) -> None:
        if type(source) is not Source or source.connector_type != self._type:
            raise ContractViolation("the source is not of this connector's type")

    async def discover(self, source: Source) -> CheckedDiscovery:
        self._check_source(source)
        result = await self._guard(lambda: self._inner.discover(source), _too_large_outside())
        if type(result) is not Discovery:
            raise ContractViolation("discover returned something other than a Discovery")
        return await connector_rebuild.discovery(result)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> CheckedBatch:
        self._check_source(source)
        result = await self._guard(
            lambda: self._inner.changes(source, checkpoint), _too_large_outside()
        )
        if type(result) is not ChangeBatch:
            raise ContractViolation("changes returned something other than a ChangeBatch")
        return connector_rebuild.change_batch(result)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self._check_source(source)
        given, most = replace(item_ref), source.limits.max_item_bytes
        # A connector may raise ItemTooLarge before reading it all; the core raises its own.
        result = await self._guard(
            lambda: self._inner.fetch(source, given), ItemTooLarge(TOO_LARGE)
        )
        if type(result) is not FetchedItem:
            raise ContractViolation("fetch returned something other than a FetchedItem")
        # Built again from its fields: every construction rule runs, the hash is recomputed.
        item = connector_rebuild.fetched(result)
        if item.ref.external_id != item_ref.external_id:
            raise ContractViolation("fetch returned another item")
        if len(item.content) > most:
            raise ItemTooLarge(TOO_LARGE)
        return item

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        self._check_source(source)
        given = replace(item_ref)
        result = await self._guard(
            lambda: self._inner.permissions(source, given), _too_large_outside()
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
        result = await self._guard(lambda: call(source, given), _too_large_outside())
        if type(result) is not EvidenceBatch:
            raise ContractViolation("permissions_of returned something other than a batch")
        return await connector_evidence_check.checked(result, ids, self._namespaces, source_id)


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
        probe = _guarded(factory, FACTORY_FAILED)
        declared_type, declared = _declared(probe)
        if not _same_type(declared_type, connector_type):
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
            return CheckedConnector(_guarded(factory, FACTORY_FAILED), connector_type, namespaces)

        return build

    def types(self) -> frozenset[str]:
        return frozenset(self._entries)


_DEFAULT = Registry()
register = _DEFAULT.register
get = _DEFAULT.get
types = _DEFAULT.types
