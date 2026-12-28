"""Callers with a token of their own, through the real read API and the real MCP server over
PostgreSQL (``docs/work/M10-19.md`` criteria 4 to 9). Scripted engines, synthetic data only."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import secrets
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from brain.api.run_identity import RunIdentityConfig, install
from brain.config import Settings
from brain.core import caller_tokens
from brain.core import service_identities as si
from brain.core.caller_tokens import CallerTokenAuthenticator
from brain.core.identity import AuthenticationFailed, authenticate
from brain.core.log import JsonFormatter
from brain.core.operator_token import OPERATOR_MCP_TOKEN_SECRET, OperatorTokenAuthenticator
from brain.mcp.server import create_mcp_app
from tests.api.run_support import (
    FORBIDDEN_BODY,
    UNAUTHORIZED_BODY,
    UNAVAILABLE_BODY,
    new_service,
)
from tests.api.search_support import SEARCH, Item, SearchWorld, assets_of, search_world
from tests.api.test_read_end_to_end import Library
from tests.mcp.support import Mcp, mcp_over, told
from tests.mcp.test_end_to_end import library, opened
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

__all__ = ["library"]  # the real engines and store of the end-to-end test

NEEDLE = {"query": "needle"}
WHO = ("canary-one", "canary-two", "canary-off", "canary-ghost")
TOKENS = {name: f"{name}-{secrets.token_hex(32)}" for name in WHO}
WRONG = "w" * 40


def line(name: str) -> str:
    return f"{hashlib.sha256(TOKENS[name].encode()).hexdigest()} {name}\n"


def bearer(token: str) -> list[tuple[str, str]]:
    return [("Authorization", f"Bearer {token}")]


@dataclass
class World:
    search: SearchWorld
    mcp: Mcp
    first: UUID
    one: Item
    two: Item
    file: Path
    authenticator: CallerTokenAuthenticator

    def configure(self, **changes: Any) -> None:
        app = self.search.reads.app
        config = app.state.run_identity
        assert type(config) is RunIdentityConfig
        install(app, dataclasses.replace(config, **changes))

    async def ask(
        self, token: str, path: str = SEARCH, client: str = "198.51.100.7"
    ) -> httpx.Response:
        """The read API itself."""
        transport = httpx.ASGITransport(self.search.reads.app, client=(client, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            params = NEEDLE if path == SEARCH else {}
            headers = [*bearer(token), ("X-Request-ID", "fixed")]
            return await http.get(path, headers=headers, params=params)

    async def found(self, token: str) -> list[str]:
        response = await self.ask(token)
        assert response.status_code == 200, response.text
        return assets_of(response.json())

    def outcomes(self) -> dict[str, float]:
        metrics = self.search.reads.app.state.run_identity.metrics
        return {
            labels[0][1]: value
            for name, labels, value in metrics.samples()
            if name == "brain_api_authentications_total"
        }


@pytest.fixture
async def w(tmp_path: Path) -> AsyncIterator[World]:
    """Two sources with a page each, and a service identity for each; a third that is switched off,
    and a token for a name that has no identity."""
    async with search_world(api_run_timeout_seconds=120) as made:
        first, second = await made.source(), await made.source()
        one, two = await made.page(first, "one.md"), await made.page(second, "two.md")
        async with made.world.connect() as conn:
            await new_service(conn, "canary-one", [first], (ALICE,))
            await new_service(conn, "canary-two", [second], (ALICE,))
            await new_service(conn, "canary-off", [first], (ALICE,), enabled=False)
        file = tmp_path / "caller_tokens"
        file.write_text("".join(line(name) for name in TOKENS))
        authenticator = CallerTokenAuthenticator(Settings(secrets_dir=tmp_path))
        reads = made.reads
        async with mcp_over(reads.app, reads.fake, reads.authenticator) as mcp:
            world = World(made, mcp, first, one, two, file, authenticator)
            world.configure(authenticator=authenticator)
            yield world


async def test_each_identity_searches_and_reads_its_own_scope(
    library: Library, tmp_path: Path, mode: str
) -> None:
    """Real engines and a real store: nothing is scripted."""
    sources = [await library.world.source(), await library.world.source()]
    for number, source in enumerate(sources):
        await library.add(source, f"page-{number}", "text/markdown", b"Prune the quince.\n")
        await library.index(source)
    async with library.world.connect() as conn:
        await new_service(conn, "canary-one", [sources[0]], (ALICE,))
        await new_service(conn, "canary-two", [sources[1]], (ALICE,))
    (tmp_path / "caller_tokens").write_text("".join(line(name) for name in TOKENS))
    settings, reads = opened(library)
    config = reads.app.state.run_identity
    checking = CallerTokenAuthenticator(Settings(secrets_dir=tmp_path))
    install(reads.app, dataclasses.replace(config, authenticator=checking))
    app = create_mcp_app(settings, reads.app)
    one, two = bearer(TOKENS["canary-one"]), bearer(TOKENS["canary-two"])
    async with app.lifespan_context(app):
        mcp = Mcp(reads.app, app, reads.fake, reads.authenticator)
        found = await asyncio.gather(
            *(mcp.direct(SEARCH, own, query="quince") for own in (one, two, one, two))
        )
        assets = [assets_of(response.json()) for response in found]
        (first,), (second,) = assets[0], assets[1]
        assert first != second
        assert assets == [[first], [second]] * 2
        assert (await mcp.direct(f"/read/{first}", one)).status_code == 200
        assert (await mcp.direct(f"/read/{second}", one)).status_code == 404
        answer = await mcp.call("search", {"query": "quince"}, two, mode=mode)
        assert [each["asset"] for each in json.loads(answer.text)["results"]] == [second]
        assert not (await mcp.call("read", {"asset": second}, two, mode=mode)).error
        assert (await mcp.call("read", {"asset": first}, two, mode=mode)).error


@pytest.mark.parametrize("name", ["canary-off", "canary-ghost"])
async def test_an_unknown_or_disabled_identity(w: World, mode: str, name: str) -> None:
    direct = await w.ask(TOKENS[name])
    assert (direct.status_code, direct.content) == (403, FORBIDDEN_BODY)
    through = await w.mcp.raw_call("search", NEEDLE, bearer(TOKENS[name]), mode=mode)
    assert (through.status_code, through.content) == (403, FORBIDDEN_BODY)


async def test_without_the_file_everybody_is_refused(w: World, mode: str) -> None:
    w.file.unlink()
    for token in TOKENS.values():
        direct = await w.ask(token)
        assert (direct.status_code, direct.content) == (401, UNAUTHORIZED_BODY)
    through = await w.mcp.raw_call("search", NEEDLE, bearer(TOKENS["canary-one"]), mode=mode)
    assert (through.status_code, through.content) == (401, UNAUTHORIZED_BODY)
    assert not w.search.requests


class Held:
    """The path of the file; its reads wait in their thread, after the file is opened."""

    def __init__(self, file: Path) -> None:
        self.file = file
        self.opened = 0
        self.entered, self.free = threading.Event(), threading.Event()
        self.error: Exception | None = None

    def open(self, mode: str) -> Any:
        self.opened += 1
        found = self.file.open(mode)
        self.entered.set()
        assert self.free.wait(30)
        if self.error is not None:
            found.close()
            raise self.error
        return found


def hold(w: World, monkeypatch: pytest.MonkeyPatch) -> Held:
    path = Held(w.file)
    monkeypatch.setattr(w.authenticator, "_path", path)
    return path


async def test_a_withdrawn_token_with_a_read_of_the_old_file_under_way(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = TOKENS["canary-one"]
    assert await w.found(token)
    path = hold(w, monkeypatch)
    before = asyncio.create_task(w.ask(token))
    try:
        assert await asyncio.to_thread(path.entered.wait, 20)
        # In the place of the old file, which the held read has open.
        new = w.file.with_name("new")
        new.write_text(line("canary-two"))
        new.replace(w.file)
        after = asyncio.create_task(w.ask(token))
        await asyncio.sleep(0.2)
        assert not after.done()
    finally:
        path.free.set()
    assert (await before).status_code == 200  # it asked while the line was there
    assert (await after).status_code == 401
    assert (await w.ask(token)).status_code == 401
    assert (await w.ask(TOKENS["canary-two"])).status_code == 200


async def test_a_switched_off_identity_at_the_next_request(w: World) -> None:
    token = TOKENS["canary-one"]
    assert await w.found(token)
    async with w.search.world.connect() as conn:
        await si.set_enabled(conn, "canary-one", False)
    response = await w.ask(token)
    assert (response.status_code, response.content) == (403, FORBIDDEN_BODY)


@pytest.mark.parametrize("how", ["slow", "error", "guard"])
async def test_undecided_is_503_and_costs_no_failure_token(
    w: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    caplog.set_level(logging.DEBUG)
    config = w.search.reads.app.state.run_identity
    limits = dataclasses.replace(config.limiter.limits, failure_rate=0.001, failure_burst=3)
    w.configure(limiter=type(config.limiter)(limits))
    path = hold(w, monkeypatch)
    if how == "slow":
        monkeypatch.setattr(caller_tokens, "read_timeout_seconds", 0.05)
    elif how == "guard":
        w.configure(authentication_timeout=0.05)
    else:
        path.error = RuntimeError(TOKENS["canary-one"])
        path.free.set()
    answers: list[httpx.Response] = []
    try:
        for token in [TOKENS["canary-one"], WRONG] * 5:  # ten, of a bucket of three
            answers.append(await w.ask(token))
        tools = [
            await w.mcp.raw_call("search", NEEDLE, bearer(token))
            for token in (TOKENS["canary-one"], WRONG)
        ]
    finally:
        path.free.set()
    assert {(a.status_code, a.content) for a in answers} == {(503, UNAVAILABLE_BODY)}
    assert len({tuple(a.headers.raw) for a in answers}) == 1
    assert "www-authenticate" not in answers[0].headers
    assert tools[0].content == tools[1].content
    answered = told(tools[0])
    assert (answered.error, answered.text) == (True, "unavailable")
    assert w.outcomes() == {("timeout" if how == "guard" else "undecided"): 12}
    nothing_told(caplog, *answers, *tools)
    # The bucket is full: three wrong tokens are judged, and only then comes the 429.
    monkeypatch.undo()
    w.configure(authentication_timeout=5)
    statuses = [(await w.ask(WRONG)).status_code for _ in range(4)]
    assert statuses == [401, 401, 401, 429]


async def test_a_flood_with_the_read_held(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    path = hold(w, monkeypatch)
    waiting = 0
    real = w.authenticator.authenticate

    async def counted(credentials: str) -> Any:
        nonlocal waiting
        waiting += 1
        return await real(credentials)

    monkeypatch.setattr(w.authenticator, "authenticate", counted)
    w.configure(authentication_timeout=60)
    monkeypatch.setattr(caller_tokens, "read_timeout_seconds", 60)
    flood = [
        asyncio.create_task(w.ask(WRONG, client=f"203.0.113.{number}")) for number in range(200)
    ]
    try:
        async with asyncio.timeout(30):
            while waiting < 200:
                await asyncio.sleep(0.01)
        assert path.opened == 1
        good = asyncio.create_task(w.ask(TOKENS["canary-one"]))
        while waiting < 201:
            await asyncio.sleep(0.01)
    finally:
        path.free.set()
    assert {response.status_code for response in await asyncio.gather(*flood)} == {401}
    assert (await good).status_code == 200
    assert path.opened == 2  # the one under way, and one for all who came meanwhile


def nothing_told(caplog: pytest.LogCaptureFixture, *responses: httpx.Response) -> None:
    texts = [JsonFormatter().format(record) for record in caplog.records]
    texts += [repr(record.__dict__) for record in caplog.records]
    texts += [f"{response.headers} {response.text}" for response in responses]
    for text in texts:
        for name, token in TOKENS.items():
            assert token not in text
            assert hashlib.sha256(token.encode()).hexdigest() not in text
            # The run's own log may name the identity it loads; the authenticator's may not.
            assert name not in text


async def test_nothing_is_told(w: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    answers = [await w.ask(WRONG), await w.ask(TOKENS["canary-ghost"])]
    w.file.write_text(line("canary-one") * 2)
    answers.append(await w.ask(TOKENS["canary-one"]))
    assert [a.status_code for a in answers] == [401, 403, 401]
    nothing_told(caplog, *answers)
    metrics = w.search.reads.app.state.run_identity.metrics
    assert "canary" not in repr(metrics.samples())


@pytest.mark.parametrize("name", ["operator_token", OPERATOR_MCP_TOKEN_SECRET])
async def test_an_operators_token_is_no_callers(w: World, mode: str, name: str) -> None:
    token = secrets.token_hex(32)
    (w.file.parent / name).write_text(token)
    direct = await w.ask(token)
    through = await w.mcp.raw_call("search", NEEDLE, bearer(token), mode=mode)
    assert (direct.status_code, through.status_code) == (401, 401)


@pytest.mark.parametrize("name", ["operator_token", OPERATOR_MCP_TOKEN_SECRET])
async def test_a_callers_token_is_no_operators(tmp_path: Path, name: str) -> None:
    (tmp_path / "caller_tokens").write_text(line("canary-one"))
    (tmp_path / name).write_text(secrets.token_hex(32))
    door = OperatorTokenAuthenticator(Settings(secrets_dir=tmp_path), secret=name)
    with pytest.raises(AuthenticationFailed):
        await authenticate(door, TOKENS["canary-one"])
