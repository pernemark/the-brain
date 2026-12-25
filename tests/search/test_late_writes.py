"""The late bulk request of a holder that has lost its session changes nothing (M12-75 criterion 1).

The first holder waits before its bulk request, its session is ended with ``pg_terminate_backend``,
the second does its whole work, and then the first goes on. Real PostgreSQL and OpenSearch,
synthetic data.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.search import index_ledger
from brain.search.index_writer import Writer
from tests.core.lost_lock_support import Gate
from tests.search import late_support as late
from tests.search import rebuild_support as r
from tests.search import reindex_support as s
from tests.search.support import ALICE, World, lines

pytestmark = pytest.mark.anyio

ITEM = "item"
WORDS = ("plainword", "firstword", "secondword", "shared")
Step = Callable[[World, UUID, UUID], Awaitable[None]]


async def _first_title(world: World, source: UUID, asset: UUID) -> None:
    await late.set_title(world, asset, "shared firstword")


async def _second_title(world: World, source: UUID, asset: UUID) -> None:
    await late.set_title(world, asset, "shared secondword")


async def _title_back(world: World, source: UUID, asset: UUID) -> None:
    await late.set_title(world, asset, "shared plainword")


async def _first_text(world: World, source: UUID, asset: UUID) -> None:
    await late.set_text(world, asset, "shared firstword")


async def _withdrawn(world: World, source: UUID, asset: UUID) -> None:
    await late.set_link(world, asset, "no_extractor", None)


async def _text_back(world: World, source: UUID, asset: UUID) -> None:
    ((earlier,),) = await world.rows(
        "SELECT id FROM extractions WHERE extractor_version = '1'",
    )
    await late.set_link(world, asset, "extracted", earlier)


async def _first_revision(world: World, source: UUID, asset: UUID) -> None:
    await world.add(source, ITEM, lines("shared firstword"), kind="changed", principals=None)


async def _second_revision(world: World, source: UUID, asset: UUID) -> None:
    await world.add(source, ITEM, lines("shared secondword"), kind="changed", principals=None)


async def _deleted(world: World, source: UUID, asset: UUID) -> None:
    await world.delete(source, ITEM)


async def _returned(world: World, source: UUID, asset: UUID) -> None:
    await late.bring_back(world, source, ITEM)


@dataclass(frozen=True)
class Case:
    before: Step  # what the first job has to write
    meanwhile: Step  # what the catalog holds when the second works


CASES = {
    "another title": Case(_first_title, _second_title),
    "the title is taken back": Case(_first_title, _title_back),
    "the text is withdrawn": Case(_first_text, _withdrawn),
    "the text is taken back": Case(_first_text, _text_back),
    "another revision": Case(_first_revision, _second_revision),
    "a deleted item is back": Case(_deleted, _returned),
}


async def one_item(world: World) -> tuple[UUID, UUID]:
    """An item that the index holds, and one beside it."""
    source = await world.source()
    asset = await world.add(source, ITEM, lines("shared"), title="shared plainword")
    await world.run(source)
    return source, asset


async def after_the_late_call(
    world: World, first: str, second: str, case: Case, *, evidence: bool = False
) -> None:
    source, asset = await one_item(world)
    await case.before(world, source, asset)
    held = late.Held()
    async with late.lost(
        world, source, late.work(world, first, source, asset, held), held.gate
    ) as task:
        await case.meanwhile(world, source, asset)
        if evidence:
            await world.grant(asset, (ALICE,))
        await late.work(world, second, source, asset)
        there = await late.state(world, source, *WORDS)
        if second != "purge":
            assert there["shared"], "the second job's work is found"
            assert there["entries"][asset]["index_name"] == await world.index()
    assert await late.state(world, source, *WORDS) == there
    assert held.bulks == 1
    assert late.ended_as(task) == "IndexOvertaken"
    assert await s.marked(world, source) == 0
    if second != "purge":
        assert (await r.check(world)).state == "ok"


@pytest.mark.parametrize("evidence", [False, True], ids=["", "with new evidence"])
@pytest.mark.parametrize("name", CASES)
async def test_a_late_index_job(world: World, name: str, evidence: bool) -> None:
    """Mutations: ``index`` without the version; ``delete`` without it; no mark in ``write`` or in
    ``remove``; a refused write taken for a success."""
    await after_the_late_call(world, "index", "index", CASES[name], evidence=evidence)


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize(
    ("first", "second"), [("reindex", "index"), ("index", "reindex"), ("reindex", "reindex")]
)
async def test_a_late_reindex_or_one_that_is_second(
    world: World, first: str, second: str, name: str
) -> None:
    await after_the_late_call(world, first, second, CASES[name])


@pytest.mark.parametrize("second", ["index", "reindex"])
async def test_a_late_purge_of_an_item_that_is_back(world: World, second: str) -> None:
    await after_the_late_call(world, "purge", second, CASES["a deleted item is back"])


@pytest.mark.parametrize("first", ["index", "reindex", "purge"])
async def test_the_documents_that_a_purge_took_stay_away(world: World, first: str) -> None:
    async def nothing(world: World, source: UUID, asset: UUID) -> None:
        return

    before = _deleted if first == "purge" else _first_text
    meanwhile = nothing if first == "purge" else _deleted
    await after_the_late_call(world, first, "purge", Case(before, meanwhile))
    assert await world.documents() == {}


@pytest.mark.parametrize("second", ["index", "reindex"])
async def test_a_late_sweep(world: World, second: str) -> None:
    """The sweep of a reindex found the documents of a deleted item without an entry, and the item
    came back. Mutation: the sweep's deletions without a version."""
    source, asset = await one_item(world)
    await orphaned(world, source, asset)
    held = late.Held()
    first = late.work(world, "reindex", source, asset, held)
    async with late.lost(world, source, first, held.gate) as task:
        await late.bring_back(world, source, ITEM)
        await late.work(world, second, source, asset)
        there = await late.state(world, source, *WORDS)
        assert there["shared"]
    assert await late.state(world, source, *WORDS) == there
    assert late.ended_as(task) == "IndexOvertaken"
    assert (await r.check(world)).state == "ok"


async def orphaned(world: World, source: UUID, asset: UUID) -> None:
    """The item is deleted, and its documents are there without an entry."""
    await world.execute("DELETE FROM search_index_entries WHERE asset_id = %s", asset)
    await world.delete(source, ITEM)


# --- the session ends before the number is taken -------------------------------------------------


async def nothing_is_sent(
    world: World, kind: str, case: Case, gate: Gate, source: UUID, asset: UUID
) -> None:
    """The first holder stands at ``gate``, before its number, and its session ends."""
    transport = r.Hooked(_unchanged)
    first = late.work(world, kind, source, asset, transport)
    async with late.lost(world, source, first, gate) as task:
        await case.meanwhile(world, source, asset)
        await late.work(world, "index", source, asset)
        there = await late.state(world, source, *WORDS)
    assert late.BULK not in transport.requests
    assert isinstance(task.exception(), psycopg.OperationalError)
    assert await late.state(world, source, *WORDS) == there


async def _unchanged(request: Any) -> None:
    del request


@pytest.mark.parametrize("name", [name for name in CASES if name != "a deleted item is back"])
async def test_a_write_whose_session_ended_after_the_terms_sends_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Mutation: the number is taken on another connection than the lock's."""
    source, asset = await one_item(world)
    await CASES[name].before(world, source, asset)
    gate, writing = Gate(), False
    write, terms = Writer.write, Writer.terms

    async def writes(writer: Writer, group: Any) -> None:
        nonlocal writing
        writing = bool(group)
        await write(writer, group)

    async def reads(writer: Writer, asset_ids: list[UUID]) -> Any:
        found = await terms(writer, asset_ids)
        if writing:
            await gate()
        return found

    monkeypatch.setattr(Writer, "write", writes)
    monkeypatch.setattr(Writer, "terms", reads)
    await nothing_is_sent(world, "index", CASES[name], gate, source, asset)


@pytest.mark.parametrize("first", ["index", "purge"])
async def test_a_removal_whose_session_ended_before_the_number_sends_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    source, asset = await one_item(world)
    case = CASES["a deleted item is back"]
    await case.before(world, source, asset)
    gate, remove = Gate(), Writer.remove

    async def removes(writer: Writer, entries: list[index_ledger.Indexed]) -> None:
        if entries:
            await gate()
        await remove(writer, entries)

    monkeypatch.setattr(Writer, "remove", removes)
    await nothing_is_sent(world, first, case, gate, source, asset)


async def test_a_sweep_whose_session_ended_after_the_counts_sends_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, asset = await one_item(world)
    await orphaned(world, source, asset)
    gate = Gate()
    monkeypatch.setattr(index_ledger, "chunk_counts", gate.after(index_ledger.chunk_counts))
    case = CASES["a deleted item is back"]
    await nothing_is_sent(world, "reindex", case, gate, source, asset)
