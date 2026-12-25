"""Connectors with ``permissions_of`` for the tests of M12-72 (``docs/work/M12-72.md``).

SYNTHETIC FIXTURES. :class:`Grouped` is the rig's scripted fake with the call: it answers with what
its own ``permissions`` gives, so a hook, a failure, a time or a limit set for an item holds for
both calls. :func:`asked` puts a batch written by a test through the core's check, without a
database.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from brain.core.connector_api import (
    CheckedConnector,
    EvidenceAnswer,
    EvidenceBatch,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    RateLimited,
    Source,
)
from brain.core.connector_evidence_check import CheckedEvidence
from brain.testing.fake_connector import (
    FakeBackend,
    FakeConnector,
    GroupedFakeConnector,
    make_source,
)
from tests.core.text_support import Scripted

NAMESPACES = frozenset({"fake"})
READ_AT = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


class Grouped(GroupedFakeConnector, Scripted):
    """``calls`` holds every call of the engine: ``("fetch", id)``, ``("permissions", id)`` and
    ``("group", id, id, ...)``; what the group reads itself is no call. The batch passes through
    ``edit_batch``, then the hook ``group_read``; ``fail_group`` raises after everything is read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[tuple[str, ...]] = []
        self.edit_batch: Callable[[EvidenceBatch], Any] | None = None
        self.fail_group: BaseException | None = None
        self._inside = False

    @property
    def groups(self) -> list[list[str]]:
        return [list(ids) for kind, *ids in self.calls if kind == "group"]

    @property
    def singles(self) -> list[str]:
        return [call[1] for call in self.calls if call[0] == "permissions"]

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        self.calls.append(("fetch", item_ref.external_id))
        return await super().fetch(source, item_ref)

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if not self._inside:
            self.calls.append(("permissions", item_ref.external_id))
        return await super().permissions(source, item_ref)

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        self.calls.append(("group", *(ref.external_id for ref in refs)))
        self._inside = True
        try:
            batch = await super().permissions_of(source, refs)
        finally:
            self._inside = False
        if self.edit_batch is not None:
            batch = self.edit_batch(batch)
        await self._hook("group_read")
        if self.fail_group is not None:
            raise self.fail_group
        return batch


def connector_of(rig: Any) -> Grouped:
    connector = rig.connector
    assert isinstance(connector, Grouped)
    return connector


class Answering(FakeConnector):
    """``permissions_of`` returns ``batch``, whatever is asked. ``beside`` runs in a task of the
    connector's own, first in the first turn of the check."""

    def __init__(self, batch: object, beside: Callable[[], Awaitable[None]] | None = None) -> None:
        super().__init__(FakeBackend())
        self.batch = batch
        self.beside = beside
        self.task: asyncio.Task[None] | None = None

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> Any:
        if self.beside is not None:
            self.task = asyncio.ensure_future(self.beside())
        return self.batch


def refs(count: int) -> tuple[ItemRef, ...]:
    return tuple(ItemRef(f"i{n}") for n in range(count))


async def asked(
    batch: object, count: int, beside: Callable[[], Awaitable[None]] | None = None
) -> CheckedEvidence:
    """``batch`` as the answer for ``i0`` to ``i<count - 1>``, through ``CheckedConnector``."""
    connector = CheckedConnector(Answering(batch, beside), "fake", NAMESPACES)
    return await connector.permissions_of(make_source(), refs(count))


def group_of(number: int) -> str:
    return f"fake:group/g{number}"


def read_at(number: int) -> datetime:
    return READ_AT + timedelta(seconds=number)


def answer(number: int, **changed: Any) -> EvidenceAnswer:
    """The true answer of ``i<number>``: its own group and its own time. ``changed`` replaces
    fields of its evidence past their checks."""
    evidence = PermissionEvidence([group_of(number)], read_at(number))
    for name, value in changed.items():
        object.__setattr__(evidence, name, value)
    return EvidenceAnswer(f"i{number}", evidence)


def altered(given: EvidenceAnswer, **changed: Any) -> EvidenceAnswer:
    """``given`` with fields set past its own checks."""
    for name, value in changed.items():
        object.__setattr__(given, name, value)
    return given


def batch(answers: Sequence[Any], limit: RateLimited | None = None) -> EvidenceBatch:
    """A batch of ``answers`` past the checks of its constructor."""
    made = EvidenceBatch((), limit)
    object.__setattr__(made, "answers", tuple(answers))
    return made
