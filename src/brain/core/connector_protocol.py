"""The ``Connector`` protocol (spec 5, D2): one contract for every source type."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from brain.core.connector_evidence import PermissionEvidence
from brain.core.connector_evidence_group import EvidenceBatch
from brain.core.connector_source import Source
from brain.core.connector_values import ChangeBatch, Checkpoint, Discovery, FetchedItem, ItemRef


class Connector(Protocol):
    """A source type's adapter. Every connector passes ``brain.testing.connector_contract``.

    ``principal_namespaces`` are the namespaces of the principals this connector may report
    (besides ``public``); the reserved ``service`` and ``user`` are never among them. Methods
    raise ``ItemDenied``, ``ItemGone``, ``PermissionUnknown``, ``RateLimited`` or
    ``ConnectorError``; a connector that cannot establish an item's evidence raises
    ``PermissionUnknown``, never returns a default.

    A limit on the source as a whole that ends any of the four calls leaves it as a bare
    ``RateLimited``: never another error, an ``ExceptionGroup``, ``PermissionUnknown``,
    ``ItemGone``, a shorter listing or a partial result. That also holds for a read made only to
    explain an earlier error. Clean-up the call owes is still done first. The one exception is the
    optional fifth call, ``permissions_of`` (:class:`GroupEvidence`).
    """

    @property
    def connector_type(self) -> str: ...

    @property
    def principal_namespaces(self) -> frozenset[str]: ...

    async def discover(self, source: Source) -> Discovery:
        """The collections and items the source offers, with coverage status."""
        ...

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        """Changes since ``checkpoint`` (from the beginning when None) and the next checkpoint."""
        ...

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        """The item's content and metadata at its current revision."""
        ...

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        """The item's effective permission as principals, with the time it was read."""
        ...


class GroupEvidence(Protocol):
    """The optional call of a connector that can read the evidence of several items for less than
    the calls for each (``docs/work/M12-72.md``). A connector without it is asked item by item.
    """

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        """What ``permissions`` gives for each of ``refs``: 1 to ``MAX_EVIDENCE_GROUP`` different
        items, in any order.

        Each answer names its item and holds that item's own evidence, with the time of its own
        read, or why there is none. An item left out, or answered twice, counts as ``unknown``. An
        error raised here answers for nobody: the core then asks for each item by itself.

        **A rate limit of the source is the one exception to "never a partial result":** what was
        read before it is returned, with the ``RateLimited`` in ``EvidenceBatch.limit``. An item
        that was not reached because of the limit gets no answer, never ``unknown`` or ``failed``.
        When nothing was read, the ``RateLimited`` is raised as from the four calls.
        """
        ...


ConnectorFactory = Callable[[], Connector]
