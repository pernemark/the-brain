"""The content store of ``read`` in the app's process, its failures and the bound on reads
(M10-4 criteria 11 and 12). Real PostgreSQL; the store is the real S3 stand-in, a loopback server
that fails, or a recorder a test holds. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.api import read_store
from brain.api.app import create_app
from brain.api.read_store import MAX_READ_BYTES, READS_MAX, ReadOnlyStore, StoreSlot
from brain.config import Settings
from brain.core.content_store import ContentStoreUnavailable
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import Document, Element, SheetAnchor, encode, excerpts, records
from brain.extraction.result import ExtractionResult
from brain.testing.fake_identity import FakeMappingProvider
from tests.api.item_support import (
    FAKE,
    OTHERS,
    READERS,
    Item,
    ItemWorld,
    checked,
    fake,
    item_world,
)
from tests.api.read_support import NOT_FOUND_BODY, Reads, pool_settings, reads_app
from tests.api.run_support import UNAVAILABLE_BODY, raw
from tests.core.conftest import S3Env
from tests.core.content_store_support import provider
from tests.extraction.adapter_support import Turns

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).parents[2]
HOLD_BOUND = 60.0  # seconds, of the tests that move the clock on
MARGIN = 3.0  # seconds a loaded machine may take beyond a wait


# ---- the client the app opens --------------------------------------------------------------------


def app_of(url: str, tmp_path: Path, s3_env: S3Env, **settings: Any) -> Reads:
    """``create_app`` with its own pool of one connection and its own store client."""
    for file in s3_env.secrets_dir.iterdir():
        (tmp_path / file.name).write_text(file.read_text())
    values = {
        "content_store_endpoint": s3_env.endpoint,
        "content_store_bucket": s3_env.settings.content_store_bucket,
        "content_store_region": "us-east-1",
        **settings,
    }
    mapping = FakeMappingProvider(direct={"alice": [READERS]})
    return reads_app(pool_settings(url, tmp_path, **values), mapping=mapping)


@pytest.fixture
async def item(db_url: str, s3_env: S3Env) -> AsyncIterator[Item]:
    async with item_world(db_url, S3ContentStore(s3_env.settings, provider(db_url))) as made:
        yield await made.item(content=b"one\ntwo\n")


async def ask(reads: Reads, item: Item, operation: str = "read") -> httpx.Response:
    return await reads.get(f"/{operation}/{item.asset}", reads.token("user", "alice"))


async def test_the_app_opens_its_client_at_start_up_and_drops_it(
    db_url: str, s3_env: S3Env, tmp_path: Path, item: Item
) -> None:
    reads = app_of(db_url, tmp_path, s3_env)
    before = await ask(reads, item)
    assert (before.status_code, before.content) == (503, UNAVAILABLE_BODY)
    async with reads.app.router.lifespan_context(reads.app):
        body = checked(await ask(reads, item))
        assert body["results"][0]["content"] == "one\ntwo\n"
    assert raw(await ask(reads, item)) == raw(before)


async def test_without_credentials_only_read_is_unavailable(
    db_url: str, s3_env: S3Env, tmp_path: Path, item: Item, caplog: pytest.LogCaptureFixture
) -> None:
    reads = app_of(db_url, tmp_path, s3_env)
    (tmp_path / "content_store_secret_key").unlink()
    with caplog.at_level(logging.DEBUG):
        async with reads.app.router.lifespan_context(reads.app):
            refused = await ask(reads, item)
            related = await ask(reads, item, "related")
    assert (refused.status_code, refused.content) == (503, UNAVAILABLE_BODY)
    assert related.status_code == 200
    lines = [one for one in caplog.records if one.name == "brain.api.read_store"]
    assert [(one.getMessage(), one.__dict__["fields"], one.exc_info) for one in lines] == [
        ("content store unavailable", {"error": "MissingSecret"}, None)
    ]


def test_building_the_app_makes_no_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a client was built")

    monkeypatch.setattr(read_store, "S3ContentStore", refuse)
    create_app(Settings(secrets_dir=tmp_path), {})  # no secret file is there to read


async def test_a_given_store_is_wrapped_and_stays() -> None:
    class Given:
        async def get(self, key: str, /) -> bytes:
            return key.encode()

    slot = StoreSlot(Settings(), Given())
    for _ in range(2):
        store = slot.current()
        assert store is not None
        assert await store.get("k") == b"k"
        assert not any(hasattr(store, name) for name in ("put", "delete", "exists"))
        async with slot.lifespan():
            assert slot.current() is store
    assert (repr(slot), repr(store)) == ("<StoreSlot>", "<ReadOnlyStore>")
    assert StoreSlot(Settings(), None).current() is None


@asynccontextmanager
async def failing(answer: bytes | None) -> AsyncIterator[str]:
    """A loopback server that gives every request ``answer``, or none at all; its URL."""
    open_ones: set[asyncio.StreamWriter] = set()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        open_ones.add(writer)
        try:
            await reader.readuntil(b"\r\n\r\n")
            if answer is not None:
                writer.write(answer)
                await writer.drain()
            else:
                await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()
        for writer in list(open_ones):
            writer.close()


REFUSAL = b"<Error><Code>InternalError</Code><Message>LEAKCANARY</Message></Error>"
ERROR = (
    b"HTTP/1.1 500 LEAKCANARY\r\nContent-Type: application/xml\r\nConnection: close\r\n"
    b"Content-Length: %d\r\n\r\n%s" % (len(REFUSAL), REFUSAL)
)


@pytest.mark.parametrize("how", ["refused", "silent", "error 500"])
async def test_a_store_that_fails_is_the_fixed_503(
    db_url: str,
    s3_env: S3Env,
    tmp_path: Path,
    item: Item,
    how: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """11: the pool of one connection serves the next run at once."""
    async with failing(ERROR if how == "error 500" else None) as url:
        endpoint = "http://127.0.0.1:1" if how == "refused" else url
        reads = app_of(
            db_url, tmp_path, s3_env, content_store_endpoint=endpoint, api_run_timeout_seconds=12
        )
        if how == "silent":
            reads.configure(run_timeout=1.0)
        async with reads.app.router.lifespan_context(reads.app):
            with caplog.at_level(logging.DEBUG):
                response = await ask(reads, item)
            related = await ask(reads, item, "related")
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert response.headers["Cache-Control"] == "no-store"
    assert related.status_code == 200
    errors = [one.__dict__["fields"] for one in caplog.records if one.name == "brain.api.run_reads"]
    expected = "TimeoutError" if how == "silent" else "ContentStoreUnavailable"
    assert errors == [{"error": expected}]
    logged = "".join(f"{one.getMessage()} {one.args}" for one in caplog.records)
    assert "LEAKCANARY" not in logged
    assert item.key not in logged


# ---- the bound -----------------------------------------------------------------------------------


@asynccontextmanager
async def held(url: str, **settings: Any) -> AsyncIterator[tuple[ItemWorld, Item]]:
    """A world whose store answers nothing until its gate is opened."""
    async with item_world(url, **settings) as w:
        item = await w.item(content=b"one\n")
        w.store.gate = asyncio.Event()
        try:
            yield w, item
        finally:
            w.store.gate.set()
            await until(lambda: w.store.inside == 0)


async def until(condition: Any) -> None:
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0)


class Clock:
    """The running loop's own clock, which a test can move on. So a hold bound passes when the
    reads are where the test wants them, not when a slow machine lets it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ahead = 0.0
        loop = asyncio.get_running_loop()
        real = loop.time
        monkeypatch.setattr(loop, "time", lambda: real() + self.ahead)

    def pass_hold_bound(self) -> None:
        self.ahead += HOLD_BOUND + 1


async def test_two_reads_at_a_time_hold_a_connection_and_a_third_does_not(db_url: str) -> None:
    async with held(db_url, api_run_timeout_seconds=8) as (w, item):
        assert w.store.gate is not None
        running = [asyncio.create_task(w.get(item.asset)) for _ in range(READS_MAX)]
        await until(lambda: w.store.inside == READS_MAX)
        borrowed = w.factory.borrowed
        started = time.monotonic()
        third = await w.get(item.asset)
        waited = time.monotonic() - started
        assert (third.status_code, third.content) == (503, UNAVAILABLE_BODY)
        assert 1.9 <= waited < 2 + MARGIN  # a quarter of the hold bound
        assert w.factory.borrowed == borrowed
        assert w.factory.open == READS_MAX
        related = await w.reads.get(f"/related/{item.asset}", w.reads.token("user", "alice"))
        assert related.status_code == 200
        w.store.gate.set()
        assert [one.status_code for one in await asyncio.gather(*running)] == [200, 200]
        assert w.factory.open == 0
        more = await asyncio.gather(*(w.get(item.asset) for _ in range(6)))
        assert [one.status_code for one in more] == [200] * 6
        assert w.store.peak == READS_MAX


async def test_requests_left_behind_still_count(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """7: a run that ends at its hold bound gives its connection back; its request to the store
    holds a thread until it has ended, and no more than two do."""
    async with held(db_url, api_run_timeout_seconds=HOLD_BOUND) as (w, item):
        assert w.store.gate is not None
        clock = Clock(monkeypatch)
        asked: list[str] = []
        get = ReadOnlyStore.get

        async def noted(self: ReadOnlyStore, key: str, /) -> bytes:
            asked.append(key)
            return await get(self, key)

        monkeypatch.setattr(ReadOnlyStore, "get", noted)
        for turn in range(1, 4):
            running = [asyncio.create_task(w.get(item.asset)) for _ in range(READS_MAX)]
            reached = turn * READS_MAX
            await until(lambda want=reached: len(asked) == want and w.store.inside == READS_MAX)
            clock.pass_hold_bound()
            answers = await asyncio.gather(*running)
            assert [one.status_code for one in answers] == [503] * READS_MAX
            assert w.factory.open == 0
            assert (w.store.inside, len(w.store.gets)) == (READS_MAX, READS_MAX)
        w.store.gate.set()
        assert (await w.body(item))["status"] == "ok"
        assert w.store.peak == READS_MAX


async def test_a_failure_nobody_waits_for_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    class Failing:
        gate = asyncio.Event()

        async def get(self, key: str, /) -> bytes:
            await self.gate.wait()
            raise ContentStoreUnavailable

    inner = Failing()
    store = ReadOnlyStore(inner)
    with caplog.at_level(logging.DEBUG):
        for _ in range(READS_MAX + 1):
            inner.gate.clear()
            waiting = asyncio.create_task(store.get("k"))
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            inner.gate.set()
            for _ in range(5):
                await asyncio.sleep(0)
    assert [one for one in caplog.records if one.levelno >= logging.WARNING] == []


class Decoding:
    """The decoding of documents and of source texts, each held in its thread until ``release``.
    The wait is bounded, so a decoding on the event loop fails the test instead of hanging it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.release = threading.Event()
        self.started = self.inside = self.peak = 0
        self.lock = threading.Lock()
        for name in ("_stored_excerpt", "_source_excerpt"):
            monkeypatch.setattr(excerpts, name, self.holding(getattr(excerpts, name)))

    def holding(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def held(*args: Any, **kwargs: Any) -> Any:
            with self.lock:
                self.started += 1
                self.inside += 1
                self.peak = max(self.peak, self.inside)
            try:
                self.release.wait(20)
                return real(*args, **kwargs)
            finally:
                with self.lock:
                    self.inside -= 1

        return held


async def one_document(w: ItemWorld) -> Item:
    return await w.item("doc", fake("layout lines", "at lines=1", "text one"), FAKE, extract=True)


@pytest.mark.parametrize("first", ["document", "text"])
@pytest.mark.parametrize("second", ["document", "text"])
async def test_no_two_are_ever_decoded_at_once(
    db_url: str, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    """The amendment: both blobs are fetched at once, both reads answer, a source text waits for
    its turn as a document does."""
    async with item_world(db_url) as w:
        items = {"document": await one_document(w), "text": await w.item("plain")}
        decoding = Decoding(monkeypatch)
        running = [asyncio.create_task(w.body(items[first]))]
        try:
            await until(lambda: decoding.started == 1)
            running.append(asyncio.create_task(w.body(items[second])))
            await until(lambda: len(w.store.gets) == 2 and w.store.inside == 0)
            await asyncio.sleep(0.2)
            assert decoding.started == 1
        finally:
            decoding.release.set()
        assert [body["status"] for body in await asyncio.gather(*running)] == ["ok", "ok"]
        assert (decoding.started, decoding.peak) == (2, 1)


async def test_a_read_that_left_keeps_its_turn_until_its_thread_ends(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with item_world(db_url) as w:
        item = await one_document(w)
        decoding = Decoding(monkeypatch)
        gone = asyncio.create_task(w.get(item.asset))
        try:
            await until(lambda: decoding.started == 1)
            gone.cancel()
            with pytest.raises(asyncio.CancelledError):
                await gone
            assert (decoding.inside, w.factory.open) == (1, 0)
            following = asyncio.create_task(w.body(item))
            await until(lambda: len(w.store.gets) == 2)
            await asyncio.sleep(0.2)
            assert decoding.started == 1
        finally:
            decoding.release.set()
        assert (await following)["status"] == "ok"
        assert (decoding.started, decoding.peak) == (2, 1)


async def test_a_wait_for_the_turn_ends_at_the_hold_bound(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with item_world(db_url, api_run_timeout_seconds=HOLD_BOUND) as w:
        item = await one_document(w)
        decoding = Decoding(monkeypatch)
        clock = Clock(monkeypatch)
        running = [asyncio.create_task(w.get(item.asset)) for _ in range(2)]
        try:
            await until(lambda: decoding.started == 1 and len(w.store.gets) == 2)
            await until(lambda: w.store.inside == 0)  # one decodes, the other waits for its turn
            clock.pass_hold_bound()
            for response in await asyncio.gather(*running):
                assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
            assert (decoding.started, decoding.inside, w.factory.open) == (1, 1, 0)
        finally:
            decoding.release.set()
        assert (await w.body(item))["status"] == "ok"
        assert (decoding.started, decoding.peak) == (2, 1)


async def test_a_revocation_during_a_read_shows_in_the_next(db_url: str) -> None:
    """12: one run, one snapshot."""
    async with held(db_url) as (w, item):
        assert w.store.gate is not None
        running = asyncio.create_task(w.get(item.asset))
        await until(lambda: w.store.inside == 1)
        await w.grant(item.asset, OTHERS)
        w.store.gate.set()
        assert checked(await running)["status"] == "ok"
        asked = len(w.store.gets)
        after = await w.get(item.asset)
        assert (after.status_code, after.content) == (404, NOT_FOUND_BODY)
        assert len(w.store.gets) == asked


async def test_the_loop_stays_free_while_a_document_at_the_bound_is_decoded(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12: a stored result just under ``MAX_READ_BYTES``, of many small elements."""
    async with item_world(db_url) as w:
        element = "text one small element of a large document"
        item = await w.item("big", fake("layout lines", "at lines=1", *[element] * 7_500), FAKE)
        await w.extract()
        [(size,)] = await w.extraction.rows(
            "SELECT c.size FROM revision_extractions l JOIN extractions e "
            "ON e.id = l.extraction_id JOIN content_objects c ON c.content_hash = e.result_hash "
            "WHERE l.revision_id = %s",
            item.revision_id,
        )
        assert MAX_READ_BYTES * 0.7 < size <= MAX_READ_BYTES
        turns = Turns()
        taken = turns.during(monkeypatch, records, "decode")
        async with turns.ticking():
            body = await w.body(item)
        assert body["status"] == "ok"
        assert len(taken) == 1
        assert taken[0] >= 20


def blank_sheet(rows: int) -> bytes:
    """A stored result of one column of blank cells: of all documents, the one that needs most
    memory for each byte. One character outside the Basic Multilingual Plane widens its text."""
    cells = (("\U0001f333",), *((("",),) * (rows - 1)))
    sheet = Element("sheet", SheetAnchor("S", 1, 1, rows, 1), None, "", rows=cells)
    result = ExtractionResult("0" * 64, FAKE, "fake", "1", Document("sheets", (sheet,)))
    return encode(result)


def test_reads_at_the_bound_stay_in_the_memory_budget(tmp_path: Path) -> None:
    """The amendment, points 5 and 7: ten pairs of the dearest document and a wide text, in a
    process of their own. It goes red when ``MAX_READ_BYTES`` alone is raised."""
    overhead = len(blank_sheet(2)) - 5  # each blank row is stored in five bytes: [""],
    sheet = blank_sheet((MAX_READ_BYTES - overhead) // 5)
    text = "\U0001f333\n".encode() + b"word word\n" * (MAX_READ_BYTES // 10 - 1)
    for blob in (sheet, text):
        assert MAX_READ_BYTES * 0.99 < len(blob) <= MAX_READ_BYTES
    (tmp_path / "sheet").write_bytes(sheet)
    (tmp_path / "text").write_bytes(text)

    done = subprocess.run(
        [sys.executable, "-m", "tests.api.read_memory", "sheet", "text", "10"],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert done.returncode == 0, done.stderr
    assert float(done.stdout) <= 128
