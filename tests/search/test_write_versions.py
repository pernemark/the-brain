"""Ordinary work is never refused by the versions of the writes, and a restored database is
(M12-75 criteria 5, 6 and 8). Real PostgreSQL and OpenSearch, synthetic data."""

from __future__ import annotations

import logging
import traceback
from typing import Any

import httpx
import psycopg
import pytest

from brain.search import index_job, index_ledger
from brain.search.bulk_calc import Action
from brain.search.index_writer import Writer
from brain.search.search_errors import IndexOvertaken, IndexUnavailable
from tests.search import late_support as late
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search import reindex_support as s
from tests.search.support import ALICE, Recording, World, lines

pytestmark = pytest.mark.anyio

STEP = 1_048_576
CANARY = "zz-canary-7575"


async def number(world: World) -> int:
    ((value,),) = await world.rows("SELECT last_value FROM search_index_writes_seq")
    return int(value)


async def set_number(world: World, value: int) -> None:
    await world.rows("SELECT setval('search_index_writes_seq', %s, false)", value)


async def test_each_call_has_a_number_of_its_own(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("a"))
    await world.run(source)
    assert set((await late.versions(world)).values()) == {STEP}
    for turn in range(2, 5):
        await late.set_title(world, asset, f"title {turn}")
        await world.run(source)
        assert set((await late.versions(world)).values()) == {turn * STEP}


async def test_the_number_is_not_taken_in_an_open_transaction(world: World) -> None:
    async with world.connect() as conn, conn.transaction():
        with pytest.raises(psycopg.ProgrammingError):
            await index_ledger.next_version(conn, [])


@pytest.mark.parametrize("verb", ["index", "delete"])
def test_no_whole_write_goes_without_a_version(verb: Any) -> None:
    with pytest.raises(ValueError, match="has a version"):
        Action(verb, "a:0")
    with pytest.raises(ValueError, match="has a version"):
        Action("update", "a:0", {}, 5)


async def test_over_documents_that_were_written_without_a_version(world: World) -> None:
    """Mutation: a sequence with its default start."""
    source = await world.source()
    asset = await world.add(source, "a", lines("a"))
    gone = await world.add(source, "gone", lines("b"))
    for turn in range(5):  # each write adds one
        await late.set_title(world, asset, f"title {turn}")
        await late.set_title(world, gone, f"title {turn}")
        await world.run(source, None, late.AsMain())
    assert set((await late.versions(world)).values()) == {5}
    await world.execute("ALTER SEQUENCE search_index_writes_seq RESTART")  # at its own start
    await late.set_title(world, asset, "after")
    await world.delete(source, "gone")
    await world.run(source)
    assert {d["title"] for d in (await world.documents()).values()} == {"after"}


async def test_a_call_that_is_repeated_after_a_time_out(world: World) -> None:
    """The first call was carried out, but its answer never came."""
    source = await world.source()
    asset = await world.add(source, "a", lines("a"))
    await world.run(source)
    await late.set_title(world, asset, "after")

    class Unanswered(Recording):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            answer = await super().handle_async_request(request)
            if late.is_bulk(request):
                await answer.aread()
                raise httpx.ReadTimeout("synthetic", request=request)
            return answer

    with pytest.raises(IndexUnavailable):
        await world.run(source, None, Unanswered())
    assert await s.marked(world, source) == 1
    await world.run(source)
    assert [document["title"] for document in await world.of(asset)] == ["after"]
    assert (await r.check(world)).state == "ok"


async def test_in_a_rebuild_with_its_catch_up(world: World) -> None:
    source = await world.source()
    for item in range(3):
        await world.add(source, f"a-{item}", lines(f"text {item}"))
    await world.run(source)
    await world.delete(source, "a-0")

    async def changes(request: httpx.Request) -> None:
        if request.url.path == "/_aliases":  # the switch: what changed is the catch-up's
            await world.delete(source, "a-1")
            await late.bring_back(world, source, "a-0")

    report = await r.rebuild(world, None, r.Hooked(changes))
    assert report.catch_up_failed == 0
    assert (await r.check(world)).state == "ok"
    assert {d["path"] for d in (await world.documents()).values()} == {"a-0", "a-2"}


async def test_an_item_that_was_deleted_and_is_back_at_once(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("text"))
    await world.run(source)
    before = await world.documents()
    for _ in range(3):
        await world.delete(source, "a")
        await world.run(source)
        assert await world.documents() == {}
        await late.bring_back(world, source, "a")
        await world.run(source)
        assert await world.documents() == before
    await late.purge(world, source, asset)
    assert await world.documents() == {}
    await world.run(source)
    assert await world.documents() == before


async def test_an_item_that_comes_back_during_the_job_that_removed_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutation: one number for the whole job."""
    source = await world.source()
    await world.add(source, "a", lines("text"))
    await world.run(source)
    before = await world.documents()
    await world.delete(source, "a")
    removed = index_job._remove_departed

    async def and_back(writer: Writer) -> None:
        await removed(writer)
        assert await world.documents() == {}
        await late.bring_back(world, source, "a")

    monkeypatch.setattr(index_job, "_remove_departed", and_back)
    await world.run(source)
    assert await world.documents() == before


async def test_a_job_that_finds_nothing_counts_and_sweeps_nothing(world: World) -> None:
    source = await world.source()
    await world.add(source, "a", lines("text"))
    await world.run(source)
    transport = Recording()
    await world.run(source, None, transport)
    assert transport.requests == [
        f"GET /{world.alias}/_alias/{world.alias}",
        f"GET /{await world.index()}/_mapping",
        *await world.counted(),
    ]


async def test_the_count_is_of_the_source_alone(world: World) -> None:
    one, other = await world.source(), await world.source()
    await world.add(one, "a", lines("text"))
    await world.add(other, "a", lines("text"))
    await world.run(one)
    await world.run(other)
    orphan = dict(next(iter((await world.documents()).values())))
    orphan["perm_source"], orphan["chunk"] = str(other), 7
    await q.put(world, await world.index(), {"orphan": orphan})
    transport = Recording()
    await world.run(one, None, transport)
    assert not [request for request in transport.requests if request.endswith("/_search")]
    assert len(await world.documents()) == 3
    await world.run(other)
    assert len(await world.documents()) == 2


# --- a restored database -------------------------------------------------------------------------


async def test_a_sequence_that_is_behind_the_index(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("text"))
    await world.run(source)
    await world.run(source)
    await set_number(world, STEP)
    await late.set_title(world, asset, "after")
    before = await world.documents()
    with pytest.raises(IndexOvertaken):
        await world.run(source)
    assert await world.documents() == before
    assert (await r.check(world)).state == "pending"
    await r.rebuild(world)
    assert [document["title"] for document in await world.of(asset)] == ["after"]
    assert (await r.check(world)).state == "ok"


async def test_a_catalog_that_was_set_back_together_with_its_entries(world: World) -> None:
    """Nothing is pending, so no error comes, and the newer document stays until a rebuild."""
    source = await world.source()
    asset = await world.add(source, "a", lines("text"), title="older")
    await world.run(source)
    ((digest, evidence, at),) = await world.rows(
        "SELECT meta_digest, evidence_id, indexed_at FROM search_index_entries"
    )
    restored = await number(world)
    await late.set_title(world, asset, "newerword")
    await world.run(source)
    await late.set_title(world, asset, "older")
    await world.execute(
        "UPDATE search_index_entries SET meta_digest = %s, evidence_id = %s, indexed_at = %s",
        *(digest, evidence, at),
    )
    await set_number(world, restored + STEP)
    await world.run(source)
    assert [document["title"] for document in await world.of(asset)] == ["newerword"]
    assert len((await q.find(world, "newerword", source)).hits) == 1
    assert (await r.check(world)).state == "ok"
    await r.rebuild(world)
    assert [document["title"] for document in await world.of(asset)] == ["older"]
    assert (await q.find(world, "newerword", source)).hits == ()


# --- nothing of a document in an error or a log line ---------------------------------------------


async def test_an_overtaken_or_a_mending_job_tells_nothing(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    asset = await world.add(
        source,
        f"{CANARY}-path",
        lines(f"{CANARY} body"),
        title=f"{CANARY} title",
        principals=(ALICE,),
    )
    await world.run(source, None, late.AsMain())
    await world.execute("UPDATE search_index_entries SET compared = false")
    documents = await world.documents()
    wrong = {id_: {**document, "title": f"{CANARY} old"} for id_, document in documents.items()}
    await q.put(world, await world.index(), wrong)
    caplog.set_level(logging.DEBUG)
    await world.run(source)
    assert "index_compared" in [record.getMessage() for record in caplog.records]
    await set_number(world, STEP)
    await late.set_title(world, asset, f"{CANARY} after")
    with pytest.raises(IndexOvertaken) as caught:
        await world.run(source)
    shown = "".join(traceback.format_exception(caught.value))
    ours = [record for record in caplog.records if record.name.startswith("brain")]
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in ours)
    assert str(asset) not in shown + logged
    everything = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert CANARY not in shown + everything
