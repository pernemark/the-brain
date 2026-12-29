"""Helpers for the tests of ``permissions_of`` (``docs/work/M12-73.md``): what a call answered, what
``permissions`` gives for each file by itself, a clock that counts requests, and a watcher of the
event loop's turns. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import weakref
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, permission_group, permission_read
from brain.core.connector_api import (
    EvidenceAnswer,
    EvidenceBatch,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Source,
)
from tests.connectors.files.smb_support import Wires

Outcome = frozenset[str] | str


def outcome(answer: EvidenceAnswer) -> Outcome:
    if answer.evidence is None:
        assert answer.outcome is not None
        return answer.outcome
    assert answer.outcome is None
    return frozenset(answer.evidence.principal_strings())


async def together(src: Source, refs: Iterable[ItemRef]) -> dict[str, Outcome]:
    """What one call answers, exactly once for each ref."""
    asked = tuple(refs)
    batch = await FileShareConnector().permissions_of(src, asked)
    assert type(batch) is EvidenceBatch
    assert batch.limit is None
    assert sorted(a.external_id for a in batch.answers) == sorted(r.external_id for r in asked)
    return {answer.external_id: outcome(answer) for answer in batch.answers}


async def alone(src: Source, refs: Iterable[ItemRef]) -> dict[str, Outcome]:
    found: dict[str, Outcome] = {}
    for ref in refs:
        try:
            evidence = await FileShareConnector().permissions(src, ref)
        except PermissionUnknown:
            found[ref.external_id] = "unknown"
        else:
            found[ref.external_id] = frozenset(evidence.principal_strings())
    return found


def times(batch: EvidenceBatch) -> dict[str, datetime]:
    return {a.external_id: a.evidence.read_at for a in batch.answers if a.evidence is not None}


class RequestClock:
    """The platform's clock of ``permissions_of``, a second later with each request to the server:
    a ``read_at`` tells how many requests were made before it (:meth:`at`)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wires: Wires) -> None:
        self.start = datetime.now(UTC) - timedelta(days=30)
        self.wires = wires
        monkeypatch.setattr(permission_group, "_clock", self.now)

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.wires.total())

    def at(self, read_at: datetime) -> int:
        return int((read_at - self.start).total_seconds())


class Built:
    """Each evidence as it is built: in which turn of the event loop, and whether it lives."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.turns = 0
        self.at: list[int] = []
        self.alive_before: list[int] = []  # when each was built, how many of the earlier ones
        self._made: list[weakref.ref[PermissionEvidence]] = []
        build = permission_read.evidence_of

        def evidence_of(principals: frozenset[str], read_at: datetime, word: bool) -> Any:
            self.alive_before.append(sum(1 for made in self._made if made() is not None))
            evidence = build(principals, read_at, word)
            self.at.append(self.turns)
            if evidence is not None:
                self._made.append(weakref.ref(evidence))
            return evidence

        monkeypatch.setattr(permission_read, "evidence_of", evidence_of)

    async def watched(self, src: Source, refs: Sequence[ItemRef]) -> dict[str, Outcome]:
        """:func:`together` while a task asks for a turn again and again."""

        async def watch() -> None:
            while True:
                self.turns += 1
                await asyncio.sleep(0)

        watcher = asyncio.create_task(watch())
        try:
            return await together(src, refs)
        finally:
            watcher.cancel()

    def most_in_a_turn(self) -> int:
        return max(Counter(self.at).values())
