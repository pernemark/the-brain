"""The ``Connector`` protocol (spec 5, D2): one contract for every source type."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from brain.core.connector_evidence import PermissionEvidence
from brain.core.connector_source import Source
from brain.core.connector_values import ChangeBatch, Checkpoint, Discovery, FetchedItem, ItemRef


class Connector(Protocol):
    """A source type's adapter. Every connector passes ``brain.testing.connector_contract``.

    ``principal_namespaces`` are the namespaces of the principals this connector may report
    (besides ``public``); the reserved ``service`` and ``user`` are never among them. Methods
    raise ``ItemDenied``, ``ItemGone``, ``PermissionUnknown`` or ``ConnectorError``; a connector
    that cannot establish an item's evidence raises ``PermissionUnknown``, never returns a
    default.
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


ConnectorFactory = Callable[[], Connector]
