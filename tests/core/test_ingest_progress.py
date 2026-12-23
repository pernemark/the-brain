"""When a sync run ends for lack of progress (M12-17 criteria 1 to 4).

Real PostgreSQL through the real ``sync`` handler; the fake connector and store, with a scripted
``changes``. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import psycopg
import pytest

from brain.core.connector_api import Change, ChangeBatch, Checkpoint, Source
from brain.core.engine_errors import NoProgress
from brain.permissions import collection_states
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import HookedConnector, Rig, make_rig

pytestmark = pytest.mark.anyio

Script = Callable[[str, int], ChangeBatch]  # (checkpoint read, number of the call)


class Scripted(HookedConnector):
    """``changes`` returns ``script(checkpoint, call)`` once a script is set."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.script: Script | None = None
        self.calls: list[str] = []

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        if self.script is None:
            return await super().changes(source, checkpoint)
        assert checkpoint is not None  # every script starts from a saved checkpoint
        self.calls.append(checkpoint.value)
        await asyncio.sleep(0)  # a run without end stays cancellable
        return self.script(checkpoint.value, len(self.calls))


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Scripted) as made:
        yield made


def scripted(rig: Rig) -> Scripted:
    assert isinstance(rig.connector, Scripted)
    return rig.connector


def change(rig: Rig, ext: str, key: str, kind: str = "changed") -> Change:
    item = rig.backend.items[ext]
    if kind == "deleted":
        return Change("deleted", ext, key, item.path)
    revision = revision_of(item.content)
    return Change("changed", ext, key, item.path, revision, collection_id=item.collection)


def stand(at: str, *changes: Change, partial: bool = False) -> ChangeBatch:
    return ChangeBatch(list(changes), Checkpoint(at), False, partial=partial)


def move(to: str, *changes: Change, complete: bool = False) -> ChangeBatch:
    return ChangeBatch(list(changes), Checkpoint(to), complete)


async def seeded(rig: Rig, *items: str) -> None:
    """``items`` at the source and in the catalog, and a saved checkpoint."""
    for ext in items:
        rig.add(ext)
    await rig.sync()


async def run_row(rig: Rig) -> tuple[str, dict[str, Any]]:
    """The status and counts of the last run."""
    _, status, counts = (await rig.runs())[-1]
    return status, counts


async def ended_without_progress(rig: Rig) -> dict[str, Any]:
    with pytest.raises(NoProgress):
        await asyncio.wait_for(rig.sync(), 20)
    status, counts = await run_row(rig)
    assert status == "failed"
    assert "NoProgress" in counts.values()
    return counts


@pytest.mark.parametrize("case", ["same_keys", "new_keys", "refused", "retired", "empty"])
async def test_repeated_batch_ends_the_run(rig: Rig, case: str) -> None:
    if case == "retired":
        rig.backend.collection("A", "Collection A")
        rig.backend.add("a", "docs/a.txt", b"one", principals=["public"], collection="A")
        await rig.sync()
        name = await rig.one("SELECT name FROM sources WHERE id = %s", rig.source_id)
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            found = await collection_states.find(conn, name, "A")
            assert found is not None
            await collection_states.retire(conn, found.id)
    else:
        await seeded(rig, "a")

    def script(at: str, call: int) -> ChangeBatch:
        if case == "empty":
            return stand(at)
        if case == "refused":
            entry = change(rig, "a", "k")
            object.__setattr__(entry, "external_id", "refused\x00")
            return stand(at, entry)
        return stand(at, change(rig, "a", f"k{call}" if case == "new_keys" else "k"))

    before = await rig.checkpoint()
    scripted(rig).script = script
    counts = await ended_without_progress(rig)
    assert scripted(rig).calls == [before, before]
    assert await rig.checkpoint() == before
    expected = {
        "same_keys": {"changed": 1, "replayed": 1},
        "new_keys": {"changed": 2},
        "refused": {"refused": 2},
        "retired": {"retired": 2},
        "empty": {},
    }[case]
    for name, number in expected.items():
        assert counts.get(name) == number, (name, counts)


@pytest.mark.parametrize("first", ["empty", "items"])
async def test_one_standstill_goes_on(rig: Rig, first: str) -> None:
    await seeded(rig)
    rig.add("a")
    rig.add("b")
    prepared: list[bool] = []  # the connector's work, which the checkpoint does not show

    def script(at: str, call: int) -> ChangeBatch:
        if not prepared:
            prepared.append(True)
            return stand(at, *([change(rig, "a", "a1")] if first == "items" else []))
        rest = [change(rig, "b", "b1")]
        if first == "empty":
            rest.insert(0, change(rig, "a", "a1"))
        return move("done", *rest, complete=True)

    scripted(rig).script = script
    await asyncio.wait_for(rig.sync("sync:one-standstill"), 20)
    status, _ = await run_row(rig)
    assert status == "succeeded"
    assert len(scripted(rig).calls) == 2
    assert await rig.checkpoint() == "done"
    for ext in ("a", "b"):
        assert (await rig.asset(ext))[2] is False
        assert await rig.sees(ext)


@pytest.mark.parametrize("when", ["both", "second"])
async def test_standing_batch_is_committed(rig: Rig, when: str) -> None:
    """A deletion and a revocation in a batch that stands still are applied, though the run fails:
    in the batch that repeats, or only in the second one, which ends the run."""
    await seeded(rig, "a", "b", "c")
    assert await rig.sees("b")

    def script(at: str, call: int) -> ChangeBatch:
        if when == "second" and call == 1:
            return stand(at, change(rig, "c", "c1"))
        return stand(at, change(rig, "a", "a2", "deleted"), change(rig, "b", "b2"))

    rig.backend.items["b"].principals = (rig.principal("h"),)
    scripted(rig).script = script
    counts = await ended_without_progress(rig)
    assert len(scripted(rig).calls) == 2
    assert counts["deleted"] == 1
    assert counts.get("replayed", 0) == (2 if when == "both" else 0)
    assert (await rig.asset("a"))[2] is True
    assert not await rig.sees("b")
    assert await rig.sees("b", "h")


async def test_the_count_starts_again_after_a_move(rig: Rig) -> None:
    await seeded(rig)
    batches: list[Callable[[str], ChangeBatch]] = [
        stand,
        lambda at: move("one"),
        stand,
        lambda at: move("two"),
        stand,
        lambda at: move("end", complete=True),
    ]
    scripted(rig).script = lambda at, call: batches[call - 1](at)
    await asyncio.wait_for(rig.sync(), 20)
    assert (await run_row(rig))[0] == "succeeded"
    assert len(scripted(rig).calls) == len(batches)


async def test_a_complete_batch_at_an_unchanged_checkpoint_succeeds(rig: Rig) -> None:
    await seeded(rig)
    before = await rig.checkpoint()
    assert before is not None
    scripted(rig).script = lambda at, call: stand(at) if call == 1 else move(at, complete=True)
    await asyncio.wait_for(rig.sync(), 20)
    assert (await run_row(rig))[0] == "succeeded"
    assert await rig.checkpoint() == before


async def test_a_partial_pass_keeps_its_flag_across_a_standstill(rig: Rig) -> None:
    await seeded(rig)
    scripted(rig).script = lambda at, call: (
        stand(at, partial=True) if call == 1 else move("end", complete=True)
    )
    await asyncio.wait_for(rig.sync(), 20)
    query = "SELECT partial FROM coverage_sources WHERE source_id = %s"
    assert await rig.one(query, rig.source_id) is True
