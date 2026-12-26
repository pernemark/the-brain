"""Embedding and index failures, crashes, concurrency and leaks (M08-3 criteria 10 to 13)."""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from brain.core import jobs, worker
from brain.core.embeddings import FAILURE_REASONS, EmbeddingBatch, EmbeddingSpace, embed
from brain.search import index_content, index_job, index_ledger, index_locks, opensearch_client
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import (
    EmbeddingsUnavailable,
    IndexBusy,
    IndexRejected,
    IndexStale,
    IndexUnavailable,
)
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import Recording, World, job, lines

RECORDED = ("rejected", "invalid_response")
CANARY = "zz-canary-7731"


@pytest.mark.anyio
@pytest.mark.parametrize("reason", FAILURE_REASONS)
async def test_embedding_failures(world: World, reason: str) -> None:
    source = await world.source()
    asset = await world.add(source, "a")
    embedder = FakeEmbedder(8)
    embedder.fail_next(reason)
    if reason not in RECORDED:
        with pytest.raises(EmbeddingsUnavailable):
            await world.run(source, embedder)
        assert await world.entries() == {}
        assert await world.documents() == {}
        await world.run(source, embedder)
        assert (await world.entries())[asset]["reason"] is None
        return
    await world.run(source, embedder)
    assert (await world.entries())[asset]["reason"] == reason
    (document,) = await world.of(asset)
    assert "vector" not in document
    calls = len(embedder.calls)
    await world.run(source, embedder)
    assert len(embedder.calls) == calls


@pytest.mark.anyio
async def test_a_vector_of_another_space_is_stale(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")
    real = embed

    async def moved(embedder: Any, texts: Any, purpose: str, *, timeout: float) -> Any:
        batch = await real(embedder, texts, purpose, timeout=timeout)
        other = EmbeddingSpace("other-model", "1", 8, "", "")
        return EmbeddingBatch(other, batch.vectors)

    monkeypatch.setattr(index_content, "embed", moved)
    with pytest.raises(IndexStale):
        await world.run(source, FakeEmbedder(8))
    assert await world.entries() == {}


class Faulty(Recording):
    """The real node, except where ``answer`` returns a response or raises."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response | None]) -> None:
        super().__init__()
        self.answer = answer

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        found = self.answer(request)
        if found is None:
            return await super().handle_async_request(request)
        self.requests.append(f"{request.method} {request.url.path}")
        return found


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(CANARY, request=request)


def _on_bulk(answer: Callable[[], httpx.Response]) -> Callable[[httpx.Request], Any]:
    return lambda request: answer() if request.url.path == "/_bulk" else None


def _item_error() -> httpx.Response:
    error = {"type": "mapper_parsing_exception", "reason": CANARY}
    return httpx.Response(
        200, json={"errors": True, "items": [{"index": {"status": 400, "error": error}}]}
    )


def _status(status: int) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(
        status, json={"error": {"reason": CANARY}}, headers={"Location": "http://127.0.0.1:1/x"}
    )


FAULTS = {
    "connection": (_refuse, IndexUnavailable),
    "503": (_on_bulk(_status(503)), IndexUnavailable),
    "400": (_on_bulk(_status(400)), IndexRejected),
    "item": (_on_bulk(_item_error), IndexRejected),
    "not-json": (_on_bulk(lambda: httpx.Response(200, content=CANARY.encode())), IndexRejected),
    "short": (_on_bulk(lambda: httpx.Response(200, json={"items": []})), IndexRejected),
    "redirect": (_on_bulk(_status(302)), IndexRejected),
}


@pytest.mark.anyio
@pytest.mark.parametrize("fault", sorted(FAULTS))
async def test_index_errors_write_no_entry(world: World, fault: str) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    await world.add(source, "b")
    before = await world.entries()
    answer, error = FAULTS[fault]
    transport = Faulty(answer)
    with pytest.raises(error) as caught:
        await world.run(source, transport=transport)
    shown = "".join(traceback.format_exception(caught.value))
    assert CANARY not in shown
    assert await world.entries() == before
    if fault == "redirect":
        assert transport.requests.count("POST /_bulk") == 1
        assert transport.requests[-1] == "POST /_bulk"


@pytest.mark.anyio
async def test_a_response_over_the_bound_is_rejected(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    monkeypatch.setattr(opensearch_client, "MAX_RESPONSE_BYTES", 20)
    with pytest.raises(IndexRejected):
        await world.run(source)


@pytest.mark.anyio
async def test_the_client_uses_no_proxy_and_follows_no_redirect(world: World) -> None:
    client = OpenSearchClient(world.settings)
    try:
        assert client._client.follow_redirects is False
        assert client._client.trust_env is False
        assert client._client.timeout.read == world.settings.search_timeout_seconds
    finally:
        await client.aclose()


@pytest.mark.anyio
async def test_a_crash_before_the_ledger_leaves_the_asset_pending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("words"))

    async def crash(*args: object) -> None:
        raise RuntimeError("crash")

    with monkeypatch.context() as patched:
        patched.setattr(index_ledger, "save", crash)
        with pytest.raises(RuntimeError):
            await world.run(source)
    assert await world.entries() == {}
    assert len(await world.of(asset)) == 1
    await world.run(source)
    assert set(await world.entries()) == {asset}
    assert [d["body"] for d in await world.of(asset)] == ["words"]


class Gated(FakeEmbedder):
    def __init__(self) -> None:
        super().__init__(8)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        self.entered.set()
        await self.release.wait()
        return await super().embed_batch(texts, purpose)


@pytest.mark.anyio
async def test_two_jobs_of_one_source_do_not_interleave(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("words"))
    first, second = Gated(), Gated()
    second.release.set()
    one = asyncio.create_task(world.run(source, first))
    await asyncio.wait_for(first.entered.wait(), 20)
    two = asyncio.create_task(world.run(source, second))
    await asyncio.sleep(0.5)
    assert not two.done()
    assert not second.entered.is_set()
    first.release.set()
    await asyncio.wait_for(asyncio.gather(one, two), 30)
    assert second.calls == []
    assert set(await world.entries()) == {asset}
    assert len(await world.documents()) == 1


@pytest.mark.anyio
async def test_a_held_lock_is_index_busy_and_is_released_after(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_locks, "LOCK_TIMEOUT_SECONDS", 0.1)
    source = await world.source()
    await world.add(source, "a")
    async with world.connect() as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (index_locks.lock_key(source),))
        await conn.commit()
        with pytest.raises(IndexBusy):
            await world.run(source)
    await world.run(source)
    assert len(await world.entries()) == 1
    held = await world.rows(
        "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
        "WHERE l.locktype = 'advisory' AND d.datname = current_database()"
    )
    assert held == [(0,)]


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["embeddings", "rejected-request", "item-error", "unreachable"])
async def test_no_text_reaches_errors_logs_or_the_job_row(
    world: World, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    caplog.set_level(logging.DEBUG)
    source = await world.source()
    await world.add(
        source,
        f"{CANARY}-path",
        lines(f"{CANARY} body"),
        title=f"{CANARY} title",
        principals=(f"github:user/{CANARY}",),
    )
    embedder = FakeEmbedder(8)
    answers: dict[str, Callable[[httpx.Request], Any]] = {
        "rejected-request": _on_bulk(_status(400)),
        "item-error": _on_bulk(_item_error),
        "unreachable": _refuse,
    }
    if failure == "embeddings":
        embedder.fail_next("unavailable")
    client = OpenSearchClient(
        world.settings, Faulty(answers[failure]) if failure in answers else None
    )
    handler = index_job.build_handler(world.env, embedder, client)
    raised: list[BaseException] = []

    async def recording(found: Any) -> None:
        try:
            await handler(found)
        except Exception as error:
            raised.append(error)
            raise

    body = job(source).payload
    async with world.connect() as conn:
        await jobs.enqueue(conn, "index", body, "leak-test", max_attempts=1)
    stop = asyncio.Event()
    task = asyncio.create_task(
        worker.run(world.connect, {"index": recording}, stop, kinds=["index"], poll_seconds=0.05)
    )
    try:
        for _ in range(400):
            state = await world.rows("SELECT state, last_error FROM jobs")
            if state[0][0] == "dead":
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await task
        await client.aclose()
    assert state[0][0] == "dead"
    assert state[0][1] in {"EmbeddingsUnavailable", "IndexRejected", "IndexUnavailable"}
    shown = "".join("".join(traceback.format_exception(error)) for error in raised)
    logged = "".join(
        f"{record.getMessage()} {record.exc_text} {record.__dict__}" for record in caplog.records
    )
    assert raised
    assert CANARY not in shown + logged + json.dumps([list(row) for row in state])
