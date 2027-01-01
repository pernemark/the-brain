"""The clients of ``search`` in the app's process (M10-3 criteria 8 and 9). The app opens them from
its settings; the slow services are loopback stand-ins. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.api import search_engines
from brain.api.app import create_app
from brain.api.search_engines import EngineSlot
from brain.config import Settings
from brain.core.http_embedder import HttpEmbedder
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_credential import SEARCH_PASSWORD_SECRET
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.fake_embedder import FakeEmbedder
from tests.api.read_support import Reads, pool_settings, reads_app
from tests.api.run_support import UNAVAILABLE_BODY
from tests.api.search_support import SEARCH, people
from tests.search import query_support as q
from tests.search.support import World, lines

pytestmark = pytest.mark.anyio

EMBEDDINGS = {
    "embeddings_model": "fake-hash",
    "embeddings_model_version": "1",
    "embeddings_dimension": 8,
}


@pytest.fixture
async def world(db_url: str) -> AsyncIterator[World]:
    made = World(db_url)
    try:
        yield made
    finally:
        await made.drop_indexes()


@asynccontextmanager
async def running(world: World, tmp_path: Path, **settings: Any) -> AsyncIterator[Reads]:
    """``create_app`` with engines of its own settings, between startup and shutdown."""
    values: dict[str, Any] = {"search_url": world.url, "search_index": world.alias, **settings}
    reads = reads_app(pool_settings(world.connect.url, tmp_path, **values), mapping=people())
    async with reads.app.router.lifespan_context(reads.app):
        yield reads


async def get(reads: Reads, path: str = SEARCH + "?query=needle") -> Any:
    return await reads.get(path, reads.token("user", "alice"))


async def page(world: World, text: str = "a needle") -> str:
    source = await world.source()
    asset = await world.add(source, "page.md", lines(text))
    await world.execute(
        "UPDATE assets SET canonical_url = 'https://example.test/page' WHERE id = %s", asset
    )
    return str(source)


class Silent:
    """A loopback server that reads requests and answers none of them until :attr:`answers`, and
    then 404 to every one, on a new connection."""

    def __init__(self) -> None:
        self.answers = False
        self.paths: list[str] = []
        self.url = ""
        self._open: set[asyncio.StreamWriter] = set()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._open.add(writer)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            self.paths.append(head.split(b" ")[1].decode())
            if self.answers:
                writer.write(
                    b"HTTP/1.1 404 Synthetic\r\nContent-Type: application/json\r\n"
                    b"Connection: close\r\nContent-Length: 2\r\n\r\n{}"
                )
                await writer.drain()
                writer.close()
            else:
                await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


@asynccontextmanager
async def silent() -> AsyncIterator[Silent]:
    found = Silent()
    server = await asyncio.start_server(found.serve, "127.0.0.1", 0)
    found.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    try:
        yield found
    finally:
        server.close()
        for writer in list(found._open):
            writer.close()


# ---- 8: slow services ---------------------------------------------------------------------------


async def test_a_silent_embeddings_service_leaves_the_keyword_hits(
    world: World, tmp_path: Path
) -> None:
    source = await world.source()
    asset = await world.add(source, "page.md", lines("a needle"))
    await world.execute(
        "UPDATE assets SET canonical_url = 'https://example.test/page' WHERE id = %s", asset
    )
    embedder = FakeEmbedder(8)
    await world.run(source, embedder)
    await q.publish(world, embedder.space)
    async with (
        silent() as embeddings,
        running(
            world,
            tmp_path,
            api_run_timeout_seconds=20,  # what is left after the embedder's 0.5 s
            embeddings_timeout_seconds=0.5,
            embeddings_endpoint=embeddings.url,
            **EMBEDDINGS,
        ) as reads,
    ):
        response = await get(reads)
        assert response.status_code == 200, response.text
        assert [r["asset"] for r in response.json()["results"]] == [str(asset)]
        assert len(embeddings.paths) == 1  # asked once, and not again


async def test_a_silent_index_ends_with_the_run_and_frees_the_connection(
    world: World, tmp_path: Path
) -> None:
    await page(world)
    async with (
        silent() as node,
        running(world, tmp_path, api_run_timeout_seconds=2, search_url=node.url) as reads,
    ):
        started = time.monotonic()
        response = await get(reads)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert time.monotonic() - started < 4
        node.answers = True  # the alias has no index
        reads.configure(run_timeout=30.0)  # only the run above is to end at its bound
        again = await get(reads)  # the pool holds one connection
        assert again.status_code == 200, again.text
        assert again.json()["results"] == []


# ---- 9: the clients -----------------------------------------------------------------------------


@asynccontextmanager
async def opened(**settings: Any) -> AsyncIterator[search_engines.SearchEngines | None]:
    slot = EngineSlot(Settings(**settings), None)
    assert slot.current() is None
    async with slot.lifespan():
        yield slot.current()
    assert slot.current() is None


async def test_without_an_endpoint_there_is_no_embedder() -> None:
    async with opened(search_index="some-alias") as engines:
        assert engines is not None
        assert engines.embedder is None
        assert engines.alias == "some-alias"
        assert not engines.code.configured
        assert repr(engines) == "<SearchEngines>"


@pytest.mark.parametrize(("run", "setting", "expected"), [(10, 30, 2.5), (2, 30, 0.5), (100, 4, 4)])
async def test_the_embedder_tries_once_within_a_quarter_of_the_run(
    run: int, setting: float, expected: float
) -> None:
    async with opened(
        api_run_timeout_seconds=run,
        embeddings_timeout_seconds=setting,
        embeddings_max_attempts=5,
        embeddings_endpoint="http://127.0.0.1:1",
        **EMBEDDINGS,
    ) as engines:
        assert engines is not None
        embedder = engines.embedder
        assert isinstance(embedder, HttpEmbedder)
        assert (embedder._attempts, embedder._timeout) == (1, expected)


def test_building_the_app_makes_no_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a client was built")

    for name in ("OpenSearchClient", "ZoektClient", "HttpEmbedder"):
        monkeypatch.setattr(search_engines, name, refuse)
    settings = Settings(
        secrets_dir=tmp_path, search_url="https://127.0.0.1:1", search_username="nobody"
    )
    create_app(settings, {})  # no secret file is there to read


def record(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every client the app builds from here on."""
    made: list[Any] = []
    for base in (OpenSearchClient, ZoektClient, HttpEmbedder):

        def init(self: Any, *args: Any, _base: Any = base, **kwargs: Any) -> None:
            _base.__init__(self, *args, **kwargs)
            made.append(self)

        recorded = type(base.__name__, (base,), {"__init__": init})
        monkeypatch.setattr(search_engines, base.__name__, recorded)
    return made


def closed(client: Any) -> bool:
    return client._client is None or bool(client._client.is_closed)


BROKEN = {
    "no password file": ("MissingSecret", {"search_username": "nobody"}),
    "no certificate": ("SSLError", {"search_ca_file": "not-a-certificate"}),
    "the last client": (
        "EmbeddingsConfigError",
        {
            "embeddings_endpoint": "http://127.0.0.1:1",
            "embeddings_credential_ref": "absent_secret",
            **EMBEDDINGS,
        },
    ),
}


@pytest.mark.parametrize(("error", "settings"), BROKEN.values(), ids=BROKEN.keys())
async def test_a_client_that_cannot_be_built_stops_only_search(
    world: World,
    tmp_path: Path,
    error: str,
    settings: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    values = {**settings}
    if "search_ca_file" in values:
        path = tmp_path / f"ca-{uuid4().hex}.pem"
        path.write_text("synthetic, not a certificate\n")
        values["search_ca_file"] = path
    if "search_ca_file" in values or "search_username" in values:
        values["search_url"] = "https://127.0.0.1:1"
    assert not (tmp_path / SEARCH_PASSWORD_SECRET).exists()
    await page(world)
    made = record(monkeypatch)
    caplog.set_level(logging.ERROR, logger="brain.api.search_engines")
    async with running(world, tmp_path, **values) as reads:
        response = await get(reads)
        assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
        assert all(closed(client) for client in made)  # closed at once
        other = await get(reads, f"/related/{uuid4()}")
        assert other.status_code == 404  # the run works
    (logged,) = [r for r in caplog.records if r.name == "brain.api.search_engines"]
    assert logged.getMessage() == "search engines unavailable"
    assert logged.__dict__["fields"] == {"error": error}
    assert str(tmp_path) not in json.dumps(logged.__dict__, default=str).replace(__file__, "")


async def test_every_client_is_closed_at_shutdown_and_there_is_no_search_outside(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await page(world)
    made = record(monkeypatch)
    settings = pool_settings(
        world.connect.url,
        tmp_path,
        search_url=world.url,
        search_index=world.alias,
        zoekt_url=services.require(services.ZOEKT_URL),
        embeddings_endpoint="http://127.0.0.1:1",
        **EMBEDDINGS,
    )
    reads = reads_app(settings, mapping=people())
    assert not made
    assert (await get(reads)).content == UNAVAILABLE_BODY
    async with reads.app.router.lifespan_context(reads.app):
        assert (await get(reads)).status_code == 200
        assert len(made) == 3
        assert not any(closed(client) for client in made)
    assert all(closed(client) for client in made)
    assert (await get(reads)).content == UNAVAILABLE_BODY
