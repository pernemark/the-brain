"""The rebuild of the document index on real services (M08-9 criteria 3 to 7 and 9 to 11)."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.permissions import collection_states, index_terms_policy
from brain.search import index_job, index_locks
from brain.search import index_mapping_policy as mapping
from brain.search.search_errors import (
    EmbeddingsUnavailable,
    IndexBusy,
    IndexRejected,
    IndexStale,
    IndexUnavailable,
    RebuildBusy,
    RebuildIncomplete,
)
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import rebuild_support as support
from tests.search.support import Recording, World, bodies, lines

pytestmark = pytest.mark.anyio


async def _indexed(world: World, embedder: Any = None, sources: int = 1) -> list[UUID]:
    made = [await world.source() for _ in range(sources)]
    for number, source in enumerate(sorted(made)):
        await world.add(source, "a.md", lines(f"alpha words {number}"), title="One")
        await world.add(source, "b.md", lines("beta words"))
        await world.run(source, embedder)
    return sorted(made)


def _reads(requests: list[str]) -> list[str]:
    return [r for r in requests if "_search" in r or "_mget" in r or "/_doc" in r]


# --- criterion 3: from nothing ------------------------------------------------------------------


async def test_a_lost_index_is_rebuilt_from_the_catalog(world: World) -> None:
    await _indexed(world, FakeEmbedder(8), sources=2)
    first = await world.documents()
    entries = await world.entries()
    await world.call("DELETE", f"/{await world.index()}")
    transport = Recording()
    report = await support.rebuild(world, FakeEmbedder(8), transport)
    assert await world.documents() == first
    assert _reads(transport.requests) == []
    assert (report.replaced, report.sources, report.items, report.documents) == ((), 2, 4, 4)
    assert await world.index() == report.index
    after = await world.entries()
    assert set(after) == set(entries)
    assert {entry["index_name"] for entry in after.values()} == {report.index}


# --- criterion 4: a stale index -----------------------------------------------------------------


@pytest.mark.parametrize("how", ["dimension", "no-vectors", "terms-version"])
async def test_a_stale_index_is_replaced(
    world: World, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    old_embedder = FakeEmbedder(8) if how == "dimension" else None
    (source,) = await _indexed(world, old_embedder)
    embedder: FakeEmbedder | None = None
    if how == "terms-version":
        monkeypatch.setattr(index_terms_policy, "TERMS_VERSION", 2)
    else:
        embedder = FakeEmbedder(16)
    with pytest.raises(IndexStale):
        await world.run(source, embedder)
    old = await world.index()

    report = await support.rebuild(world, embedder)

    assert report.replaced == (old,)
    assert await world.indexes() == [report.index]
    space_key = None if embedder is None else embedder.space.key
    assert mapping.is_current_index(world.alias, space_key, report.index)
    query: dict[str, Any] = {"term": {"perm_version": 2}}
    if embedder is not None:
        vector = (await embedder.embed_batch(("alpha words 0",), "query"))[0]
        query = {"knn": {"vector": {"vector": list(vector), "k": 5}}}
    found = await world.call("POST", f"/{world.alias}/_search", {"query": query})
    assert found.json()["hits"]["total"]["value"] == 2
    transport = Recording()
    await world.run(source, embedder, transport)
    sent = [request for request in transport.requests if not request.startswith("GET ")]
    assert sent == await world.counted()


# --- criterion 5: what it holds -----------------------------------------------------------------


async def test_what_the_rebuilt_index_holds(world: World) -> None:
    embedder = FakeEmbedder(8)
    source, disabled = await world.source(), await world.source()
    collection = await world.collection(source)
    kept = await world.add(source, "kept", lines("kept words"))
    await world.add(source, "deleted")
    await world.add(source, "unfetched")
    await world.add(source, "retired", collection=collection)
    unknown = await world.add(source, "unknown")
    rejected = await world.add(source, "rejected", lines("REJECT these"))
    off = await world.add(disabled, "off")
    await world.run(source, embedder)
    await world.run(disabled, embedder)
    await world.grant(unknown, (), "unknown")
    await world.delete(source, "deleted")
    await world.add(source, "unfetched", status="denied", kind="changed", principals=None)
    async with world.connect() as conn:
        await collection_states.retire(conn, collection)
    await world.execute("UPDATE sources SET enabled = false WHERE id = %s", disabled)
    old = await world.index()
    orphan = {"asset_id": str(off), "chunk": 7, "body": "orphan words"}
    await world.call("PUT", f"/{old}/_doc/orphan?refresh=true", orphan)
    await world.execute("DELETE FROM search_index_entries WHERE asset_id = %s", rejected)

    class Rejects(FakeEmbedder):
        async def embed_batch(
            self, texts: tuple[str, ...], purpose: str
        ) -> tuple[tuple[float, ...], ...]:
            if any("REJECT" in text for text in texts):
                self.fail_next("rejected")
            return await super().embed_batch(texts, purpose)

    report = await support.rebuild(world, Rejects(8))

    documents = await world.documents()
    assert {d["asset_id"] for d in documents.values()} == {str(kept), str(unknown), str(rejected)}
    assert "orphan" not in documents
    (empty,) = await world.of(unknown)
    assert (empty["perm_terms"], empty["perm_evidence"] == "") == ([], False)
    assert "vector" not in (await world.of(rejected))[0]
    assert "vector" in (await world.of(kept))[0]
    entries = await world.entries()
    assert set(entries) == {kept, unknown, rejected}
    assert entries[rejected]["reason"] == "rejected"
    assert {entry["index_name"] for entry in entries.values()} == {report.index}
    assert (report.sources, report.items, report.documents) == (1, 3, 3)


# --- criterion 6: the count ---------------------------------------------------------------------


async def test_a_lost_write_stops_the_switch(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await _indexed(world)
    old = await world.index()
    real = httpx.AsyncHTTPTransport()
    dropped: list[int] = []

    async def drop_one(request: httpx.Request) -> httpx.Response | None:
        if request.url.path != "/_bulk" or dropped or b'"index"' not in request.content:
            return None
        parts = request.content.decode().splitlines()
        assert "index" in json.loads(parts[0])
        dropped.append(1)
        item = {"index": {"status": 201}}
        if len(parts) == 2:
            return httpx.Response(200, json={"errors": False, "items": [item]})
        sent = httpx.Request(
            "POST",
            request.url,
            headers={"Content-Type": "application/x-ndjson"},
            content="\n".join(parts[2:]) + "\n",
        )
        answer = await real.handle_async_request(sent)
        found = json.loads(await answer.aread())
        found["items"].insert(0, item)
        return httpx.Response(200, json=found)

    caplog.set_level(logging.INFO)
    with pytest.raises(RebuildIncomplete):
        await support.rebuild(world, None, support.Hooked(drop_one))
    await real.aclose()
    assert await world.index() == old
    assert await world.indexes() == [old]
    # The catch-up ran: every entry names the old index again.
    assert {entry["index_name"] for entry in (await world.entries()).values()} == {old}
    assert any(r.getMessage() == "index_rebuild_failed" for r in caplog.records)


# --- criterion 7: the alias ---------------------------------------------------------------------


def _taken(world: World, index: str) -> dict[str, Any]:
    return {"remove": {"index": index, "alias": world.alias, "must_exist": True}}


def _given(world: World, index: str) -> dict[str, Any]:
    return {"add": {"index": index, "alias": world.alias, "is_write_index": True}}


def _alias_requests(transport: support.Hooked) -> list[Any]:
    """The actions of each request that changes an alias."""
    return [
        json.loads(body)["actions"]
        for request, body in zip(transport.requests, transport.sent, strict=True)
        if request == "POST /_aliases"
    ]


async def test_the_alias_moves_in_one_request(world: World) -> None:
    await _indexed(world)
    old = await world.index()
    base = mapping.index_name(world.alias, None)
    abandoned = [base, base + "-g20000101000000000000", f"{world.alias}-m2-kw"]
    others = [f"{world.alias}x-m1-kw", f"{world.alias}-m1-kw-m1-kw", f"{world.alias}-m1-kw-else"]
    others.append(f"{world.alias}-unrelated")
    for name in abandoned + others:
        await world.call("PUT", f"/{name}", mapping.index_body(None, 0))
    transport = support.Hooked(_nothing)

    report = await support.rebuild(world, None, transport)

    *deletions, switch = _alias_requests(transport)
    assert switch == [_taken(world, old), _given(world, report.index)]
    # Each beside the live index, in one request that is refused once the alias has moved on.
    assert deletions == [
        [_taken(world, old), _given(world, old), {"remove_index": {"index": name}}]
        for name in sorted(set(abandoned))
    ]
    assert not any("/_alias/" in r and r.startswith("PUT") for r in transport.requests)
    _assert_no_pattern_is_written(transport)
    assert await world.index() == report.index
    assert report.replaced == (old,)
    left = await world.call("GET", f"/_cat/indices/{world.alias}*?format=json")
    assert sorted(row["index"] for row in left.json()) == sorted([*others, report.index])


async def _nothing(request: httpx.Request) -> None:
    del request


def _assert_no_pattern_is_written(transport: support.Hooked) -> None:
    for request, body in zip(transport.requests, transport.sent, strict=True):
        if not request.startswith("GET "):
            assert "*" not in request
            assert request != "POST /_aliases" or b"*" not in body


async def test_an_alias_on_two_indexes_loses_both_by_name(world: World) -> None:
    await _indexed(world)
    old = await world.index()
    other = f"{world.alias}-unrelated"
    await world.call("PUT", f"/{other}", mapping.index_body(None, 0))
    await world.call("PUT", f"/{other}/_alias/{world.alias}")
    transport = support.Hooked(_nothing)

    report = await support.rebuild(world, None, transport)

    (switch,) = _alias_requests(transport)
    removed = [_taken(world, name) for name in sorted([old, other])]
    assert switch == [*removed, _given(world, report.index)]
    _assert_no_pattern_is_written(transport)
    assert await world.index() == report.index
    assert sorted(await world.indexes()) == sorted([report.index, other])


async def test_an_index_named_like_the_alias_is_left_alone(world: World) -> None:
    await world.call("PUT", f"/{world.alias}", mapping.index_body(None, 0))
    source = await world.source()
    await world.add(source, "a")
    with pytest.raises(IndexRejected):
        await support.rebuild(world)
    answer = await world.call("GET", f"/{world.alias}/_mapping")
    assert list(answer.json()) == [world.alias]
    assert await world.indexes() == [world.alias]  # none left by the rebuild or its catch-up


# --- criteria 8 and 9: locks and the catch-up ---------------------------------------------------


async def test_running_jobs_make_the_rebuild_give_up(world: World) -> None:
    (source,) = await _indexed(world)
    old = await world.index()
    added = await world.add(source, "late")
    transport = Recording()
    async with world.connect() as conn, index_locks.shared_index_lock(conn):
        with pytest.raises(IndexBusy):
            await support.rebuild(world, None, transport, lock_wait=1)
    assert await world.indexes() == [old]
    assert "POST /_aliases" not in transport.requests
    assert added in await world.entries()  # the catch-up ran


async def test_one_rebuild_at_a_time(world: World) -> None:
    transport = Recording()
    async with world.connect() as conn, index_locks.rebuild_lock(conn):
        with pytest.raises(RebuildBusy):
            await support.rebuild(world, None, transport)
        with pytest.raises(RebuildBusy):
            await support.check(world, None, transport)
    assert transport.requests == []


@pytest.mark.parametrize("change", ["revision", "revocation", "deletion"])
async def test_a_change_during_the_rebuild_is_caught_up(world: World, change: str) -> None:
    first, _ = await _indexed(world, sources=2)
    asset = (
        await world.rows(
            "SELECT id FROM assets WHERE source_id = %s AND external_id = 'a.md'", first
        )
    )[0][0]
    done: list[str] = []

    async def after_first_source(request: httpx.Request) -> None:
        written = [r for r in transport.requests if r == "POST /_bulk"]
        # The second bulk request is the second source's: the first one has been written.
        if len(written) != 2 or done:
            return
        done.append(change)
        if change == "revision":
            await world.add(first, "a.md", lines("changed text"), kind="changed")
        elif change == "revocation":
            await world.grant(asset, (), "known")
        else:
            await world.delete(first, "a.md")

    transport = support.Hooked(after_first_source)
    await support.rebuild(world, None, transport)
    assert done == [change]
    documents = await world.of(asset)
    if change == "revision":
        assert bodies(documents) == ["changed text"]
    elif change == "revocation":
        assert [d["perm_terms"] for d in documents] == [[]]
    else:
        assert documents == []


# --- criterion 10: the grace --------------------------------------------------------------------


@pytest.mark.parametrize(("grace", "passed", "expected"), [(120, 50, 70), (10, 50, 0)])
async def test_the_old_index_lasts_for_the_grace(
    world: World, monkeypatch: pytest.MonkeyPatch, grace: int, passed: int, expected: int
) -> None:
    await _indexed(world)
    old = await world.index()
    slept: list[float] = []
    real = index_job.index_source

    async def takes_a_while(env: Any, embedder: Any, client: Any, source_id: UUID) -> None:
        world.skew = timedelta(seconds=passed)  # the time the catch-up takes, after the switch
        await real(env, embedder, client, source_id)

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        found = await world.call("POST", f"/{old}/_search")
        assert found.status_code == 200

    monkeypatch.setattr(index_job, "index_source", takes_a_while)
    await support.rebuild(world, grace=grace, sleep=sleep)
    assert slept == [pytest.approx(expected, abs=5)]
    assert old not in await world.indexes()


async def test_no_grace_means_no_wait(world: World) -> None:
    await _indexed(world)
    old = await world.index()
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    await support.rebuild(world, grace=0, sleep=sleep)
    assert slept == []
    assert old not in await world.indexes()


# --- criterion 11: failure ----------------------------------------------------------------------


async def test_a_failed_rebuild_leaves_the_old_index_serving(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    first, _ = await _indexed(world, FakeEmbedder(8), sources=2)
    old, documents = await world.index(), await world.documents()

    class FailsSecond(FakeEmbedder):
        async def embed_batch(
            self, texts: tuple[str, ...], purpose: str
        ) -> tuple[tuple[float, ...], ...]:
            # The first source holds two assets: the third call is the second source's.
            if len(self.calls) == 2:
                self.fail_next("unavailable")
            return await super().embed_batch(texts, purpose)

    with pytest.raises(EmbeddingsUnavailable):
        await support.rebuild(world, FailsSecond(8))
    assert await world.index() == old
    assert await world.indexes() == [old]
    assert await world.documents() == documents
    entries = await world.entries()
    assert {e["index_name"] for e in entries.values() if e["source_id"] == first} == {old}


async def test_a_failed_catch_up_is_counted_and_the_others_run(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    first, second = await _indexed(world, sources=2)
    real = index_job.index_source
    ran: list[UUID] = []

    async def failing(env: Any, embedder: Any, client: Any, source_id: UUID) -> None:
        ran.append(source_id)
        if source_id == first:
            raise IndexRejected
        await real(env, embedder, client, source_id)

    monkeypatch.setattr(index_job, "index_source", failing)
    report = await support.rebuild(world)
    assert (report.catch_up_failed, ran) == (1, [first, second])
    (failed,) = [r for r in caplog.records if r.getMessage() == "index_rebuild_catch_up_failed"]
    assert failed.__dict__["fields"] == {"error_type": "IndexRejected", "source_id": str(first)}


async def test_a_switch_whose_answer_is_lost_keeps_the_new_index(world: World) -> None:
    await _indexed(world)
    real = httpx.AsyncHTTPTransport()
    named: list[str] = []

    async def lose(request: httpx.Request) -> None:
        if request.url.path == "/_aliases" and not named:  # the switch, not the deletion after it
            named.extend(a["add"]["index"] for a in json.loads(request.content)["actions"][1:])
            await (await real.handle_async_request(request)).aread()
            raise httpx.ReadTimeout("synthetic")

    with pytest.raises(IndexUnavailable):
        await support.rebuild(world, None, support.Hooked(lose))
    await real.aclose()
    assert await world.index() == named[0]
    assert len(await world.documents()) == 2


async def test_an_alias_that_reads_back_otherwise_is_refused(world: World) -> None:
    await _indexed(world)
    old = await world.index()
    answered: list[str] = []

    async def another_too(request: httpx.Request) -> httpx.Response | None:
        switched = "POST /_aliases" in transport.requests
        if request.url.path != f"/{world.alias}/_alias/{world.alias}" or not switched or answered:
            return None
        answered.append(request.url.path)
        return httpx.Response(200, json={await world.index(): {}, "another": {}})

    transport = support.Hooked(another_too)
    with pytest.raises(IndexRejected):
        await support.rebuild(world, None, transport)
    assert await world.index() != old
    assert old in await world.indexes()  # nothing was deleted on an unconfirmed switch


async def test_a_replaced_index_that_is_not_owned_is_kept(world: World) -> None:
    await _indexed(world)
    index, other = await world.index(), f"{world.alias}-other"
    await world.call("PUT", f"/{other}", mapping.index_body(None, 0))
    swap = [
        {"remove": {"index": index, "alias": world.alias}},
        {"add": {"index": other, "alias": world.alias}},
    ]
    await world.call("POST", "/_aliases", {"actions": swap})

    report = await support.rebuild(world)

    assert report.replaced == (other,)
    assert await world.index() == report.index
    assert other in await world.indexes()


async def test_a_new_name_that_exists_is_refused(world: World) -> None:
    await _indexed(world)
    old = await world.index()

    async def takes_the_name(request: httpx.Request) -> None:
        if request.method == "PUT" and request.url.path.startswith(f"/{world.alias}-m2-"):
            await world.call("PUT", request.url.path, mapping.index_body(None, 0))

    with pytest.raises(IndexRejected):
        await support.rebuild(world, None, support.Hooked(takes_the_name))
    assert await world.index() == old
    assert len(await world.indexes()) == 2  # the other one is not this run's to delete
